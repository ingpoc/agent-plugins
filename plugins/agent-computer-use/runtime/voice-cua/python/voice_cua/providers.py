"""Voice provider adapters: one session loop, two speech backends.

The session loop (live_session.LiveSession) speaks the OpenAI Realtime
event dialect internally (the loop's own event schema; the OpenAI Realtime API itself is no
longer a backend). An adapter translates at the socket edge only:

- ``outbound(event)`` turns one loop event into zero or more wire events;
- ``inbound(event)`` turns one wire event into zero or more loop events.

So tools, the RiskGate (tools.dispatch), lazy tool groups, usage logging and
reconnect backoff are shared by every provider.

Providers:
- ``xai``: Grok Voice 3.0 (``grok-voice-latest``), wss://api.x.ai/v1/realtime —
  a Realtime-compatible dialect with a flatter session (voice, turn_detection).
- ``openai-live``: GPT-Live-1 (``gpt-live-1``), wss://api.openai.com/v1/live/sessions,
  Responses delegation. The live model talks; a Responses backend runs our
  function tools. Two backend tiers: Bulk (default gpt-6-luna) and Intelligence
  (default gpt-6.1-sol). Bulk is the session default; the backend escalates once
  per delegation by calling ``use_intelligence`` (multi-step / ambiguous work), and
  the app escalates automatically when a Bulk tool step fails after its 2 tries.
  ``response.create`` uses the backend model stored in the session, so the switch
  is one ``session.update`` before the continuation.
"""

from __future__ import annotations

import base64
import binascii
import json
import os
import re
import threading
import time
from urllib.parse import urlencode
import uuid
from typing import Any, Callable

from voice_cua.activity_log import log_event, log_usage, new_step_ref
from voice_cua.voice_settings import validate_live_model

LIVE_MODEL = "gpt-live-1"  # the only OpenAI voice path (Realtime removed)
XAI_MODEL = "grok-voice-latest"
BACKEND_MODELS = ("gpt-6-luna", "gpt-6-sol", "gpt-6.1-sol", "gpt-6-astra")
DEFAULT_BULK = "gpt-6-luna"
DEFAULT_INTELLIGENCE = "gpt-6.1-sol"
MAX_STEP_TRIES = 2
ESCALATE_TOOL = "use_intelligence"
# Context budget (live-conversations: seed sessions with only the history they need).
# A delegation whose backend input passed this many tokens marks the conversation for a
# seeded restart (recent utterances only) at the next quiet moment instead of a fork.
LIVE_CONTEXT_ROTATE_TOKENS = int(os.environ.get("VOICE_CUA_LIVE_CONTEXT_ROTATE_TOKENS", "40000"))
# Chars of one tool result sent to Live (was a blind 8000-char prefix cut). The server drops the
# socket intermittently (TCP FIN, no close frame or error) with or without large outputs, so
# drops are handled by reconnect + redelivery; a smaller, structure-keeping result lowers the
# backend's re-read cost and kept AX dumps under the size seen in most drops.
LIVE_TOOL_OUTPUT_MAX = int(os.environ.get("VOICE_CUA_LIVE_TOOL_OUTPUT_MAX", "6000"))
HISTORY_MAX = 24          # seeded restart: recent utterances (docs cap: 128 msgs / 8,192 tokens)
PENDING_AUDIO_MAX = 150   # ~3 s of 20 ms chunks buffered until session.started
LIVE_APPEND_MAX_CHARS = 1200  # session.*.append content is capped at 500 tokens (URLs tokenize densely)
_INDENT = re.compile(r"(?m)^( +)")


def _string_leaves(node: Any, path: tuple = ()) -> list[tuple[int, tuple]]:
    out: list[tuple[int, tuple]] = []
    if isinstance(node, str):
        out.append((len(node), path))
    elif isinstance(node, dict):
        for key, value in node.items():
            out += _string_leaves(value, path + (key,))
    elif isinstance(node, list):
        for index, value in enumerate(node):
            out += _string_leaves(value, path + (index,))
    return out


def _cut_text(text: str, room: int) -> str:
    if len(text) <= room:
        return text
    cut = text.rfind("\n", 0, room)
    cut = cut if cut > room // 2 else room
    hidden = text.count("\n", cut) + 1
    return text[:cut] + f"\n…[{hidden} more lines cut; ask for a narrower view if needed]"


def compact_tool_output(output: str, cap: int = LIVE_TOOL_OUTPUT_MAX) -> str:
    """Fit a tool result under ``cap`` chars and keep it valid JSON.

    Accessibility trees get their indentation halved; then the longest text fields (AX dump,
    page text — wherever they nest, e.g. Comet's response.results[].text) are cut, so the
    ok/error/url fields always survive instead of a blind prefix cut.
    """
    if len(output) <= cap:
        return output
    try:
        data = json.loads(output)
    except (TypeError, ValueError):
        data = None
    if not isinstance(data, (dict, list)):
        return output[:cap] + "…[truncated]"

    def get(path: tuple) -> Any:
        node = data
        for key in path:
            node = node[key]
        return node

    def put(path: tuple, value: str) -> None:
        get(path[:-1])[path[-1]] = value

    for size, path in _string_leaves(data):
        if size > 400 and path:
            put(path, _INDENT.sub(lambda m: " " * (len(m.group(1)) // 2), get(path)))
    for _ in range(12):
        out = json.dumps(data)
        over = len(out) - cap
        if over <= 0:
            return out
        leaves = sorted((leaf for leaf in _string_leaves(data) if leaf[1]), reverse=True)
        if not leaves or leaves[0][0] < 120:
            break
        size, path = leaves[0]
        # Escaping (newlines, quotes) makes the JSON longer than the raw text: overshoot a bit.
        escaped = len(json.dumps(get(path)))
        put(path, _cut_text(get(path), max(80, int(size * (escaped - over - 80) / escaped))))
    return output[:cap] + "…[truncated]"


def _is_silence(b64: str) -> bool:
    try:
        raw = base64.b64decode(b64, validate=False)
    except (binascii.Error, ValueError):
        return False
    return not raw.strip(b"\x00")


XAI_VOICES = ("eve", "ara", "leo", "rex", "sal")
XAI_DEFAULT_VOICE = "eve"

# Live prompt = conversation only (Migrate to GPT-Live: identity, speaking style, backchannel and
# interruption policy, plus what the backend can do in plain language). Tool names, workflows and
# safety rules stay in the backend prompt (SYSTEM_INSTRUCTIONS) with the tool definitions.
LIVE_INSTRUCTIONS = (
    "Identity: You are Samantha, a warm, concise voice assistant that operates this Mac for the user.\n"
    "Style: Speak English unless the user clearly speaks a full sentence in another language. One or two "
    "short sentences. Say what was done, not what could be done. Never end with offers like 'anything else?'.\n"
    "Backchannel policy: Brief acknowledgments only ('On it.'). Greetings, small talk and 'can you hear me' "
    "get a short spoken reply and no delegation. Conversational recall from this conversation and empathy "
    "also stay in Live. A durable personal fact or preference the user shares about themselves is a memory, even "
    "when mentioned in passing: delegate it so the backend saves it to Context Ledger, and still reply warmly; once the backend "
    "reports it saved, say briefly what was saved (for example 'Noted, teal.') so the user can say forget that. Passing moods and small talk "
    "('my afternoon's good', 'I'm tired today') are not memories and are not saved. An immediate follow-up such as "
    "'Please remember that' applies to the most recent quoted preference.\n"
    "Treat a completed user transcript as authoritative: act on its clearly transcribed app or site name, even if "
    "the audio seemed unclear. If an app lookup says it was not found or is not installed, say that and ask only "
    "to confirm its path or installation; do not ask the user to repeat the name.\n"
    "Honor exact output-format requests without adding a greeting or acknowledgment. Before confirming cleanup or "
    "closure, state every fact the user explicitly asked you to report (for example, a page heading), then state "
    "the cleanup result.\n"
    "Interruption policy: Stop speaking when interrupted and listen. If the user changes or cancels the "
    "request, delegate the change; never say work was cancelled until the backend confirms it. If a "
    "state-changing action was executing when the user stopped it, report its outcome as unknown; do not "
    "say it completed or was cancelled, and never repeat it.\n"
    "Delegation policy:\n"
    "Backend tools:\n- Mac apps (Calculator, Finder, TextEdit, Music, Calendar, Settings), Comet browsing, and "
    "saved credential lookup without revealing secrets, and Context Ledger decisions.\n"
    "Do not delegate to the backend for greetings, small talk, empathy, brief clarifications, conversational "
    "recall, repeated results, simple arithmetic (for example, 12 + 12 = 24), or answers from the conversation "
    "or a still-current result, unless the user also shares a lasting fact or preference about themselves, "
    "even in passing, which is delegated to be saved. "
    "Answer these directly in Live, in the requested format; never generate <|SpawnThinking|> or create a Responses delegation.\n"
    "Delegate to the backend when the user asks for computer, app, website, or credential work, or shares a lasting "
    "fact or preference about themselves or something else to keep, even in passing. The backend stores a secret value that grants access (a password, API key or token) in secure entry, and "
    "anything else the user says about themselves (facts, profiles, likes, settings, words to keep) in Context Ledger "
    "memory; decide by what is being stored, not by the words used. "
    "Also delegate when a correction changes work already requested, or the answer depends on backend work or needs careful reasoning "
    "beyond a simple reply. Generate <|SpawnThinking|> before answering when the answer depends on backend work. Do not guess "
    "the result while waiting. Never claim an "
    "action happened until the backend reports it. Unclear or partial speech, or a vague 'that thing'/'it' the last "
    "exchange didn't name: ask one short question (which one?) instead of delegating a guess. When the backend asks to confirm a risky action (send, buy, delete, "
    "pay, overwrite), ask the user plainly and wait for a clear yes."
    " When choosing a site or app profile, account, or other preference-sensitive option, delegate the choice "
    "to the backend to check saved preferences before asking which option to use. Do not answer from memory "
    "or claim no preference exists before the backend checks. When a tool action applies a specific returned "
    "Ledger record, include its exact decision_id as ledger_decision_id on that action; omit it for records "
    "that were only considered or not applied."
)

_TASK_REQUEST = re.compile(
    r"(?:(?:hey|hi|hello)(?:\s+\w+)?[,!.]?\s*)?(?:(?:please\s+)?(?:open|launch|start|close|quit|switch(?:\s+to)?|go\s+to|navigate\s+to|visit|browse|search(?:\s+for)?|click|type|fill|select|check)\b|"
    r"(?:can|could|would)\s+you\s+(?:please\s+)?(?:open|launch|start|close|quit|switch(?:\s+to)?|go\s+to|navigate\s+to|visit|browse|search(?:\s+for)?|click|type|fill|select|check)\b)",
    re.IGNORECASE,
)
_CURRENT_RECALL = re.compile(
    r"^\s*(?:(?:quick one|quick question)[:,]?\s*)?(?:what did i (?:just )?(?:say|tell you)|"
    r"what was my|remind me what i (?:said|told you))\b",
    re.IGNORECASE,
)
_CONVERSATIONAL_TURN = re.compile(
    r"^\s*(?:hi|hello|hey|good (?:morning|afternoon|evening))\b|"
    r"\bhow (?:are you|is your (?:day|morning|afternoon|evening))\b|"
    r"\b(?:i(?:'m| am) (?:having|feeling|sad|upset|tired|overwhelmed|stressed|worried|anxious|frustrated|lonely|angry|excited|happy|nervous)|"
    r"i feel (?:sad|upset|tired|overwhelmed|stressed|worried|anxious|frustrated|lonely|angry|nervous)|"
    r"i had a (?:rough|hard|bad|long|awful) day)\b",
    re.IGNORECASE,
)


def typed_turn_route(text: str) -> str | None:
    """Pin obvious typed turns to direct conversation or the tool backend."""
    text = " ".join(str(text or "").split())
    if not text:
        return None
    if _TASK_REQUEST.search(text):
        return "delegate"
    if _CURRENT_RECALL.search(text):
        return "direct"
    if _CONVERSATIONAL_TURN.search(text):
        return "direct"
    return None

ROUTE_TEXT = {
    "direct": "(Routing for this turn only: answer directly in GPT-Live without a Responses delegation, unless the "
              "user also shared a lasting fact or preference about themselves to save.)",
    "delegate": "(Routing for this turn only: use a Responses delegation; the user asked for a "
                "computer, browser, or preference task.)",
}

ROUTING_INSTRUCTIONS = (
    "\n\nRouting: you are the Bulk tier, for simple, high-volume tool work (open an app, click, "
    f"type, a single Comet step). If the task needs multi-step planning or the request is "
    f"ambiguous, call {ESCALATE_TOOL} first (once), then continue."
)


def provider_for(model: str) -> str:
    m = validate_live_model(model)
    if m == XAI_MODEL:
        return "xai"
    return "openai-live"


class VoiceProvider:
    """Adapter base: identity translation; subclasses own the wire dialect."""

    name = "base"

    def __init__(self, model: str, *, send_raw: Callable[[dict[str, Any]], bool] | None = None) -> None:
        self.model = model
        self._send_raw = send_raw or (lambda _e: False)
        self._on_spoken_request: Callable[[str], None] | None = None
        self._on_user_transcript: Callable[[str], None] | None = None
        self._is_stop_phrase: Callable[[str], bool] | None = None

    def bind(self, send_raw: Callable[[dict[str, Any]], bool], *,
             on_spoken_request: Callable[[str], None] | None = None,
             on_user_transcript: Callable[[str], None] | None = None,
             is_stop_phrase: Callable[[str], bool] | None = None) -> None:
        self._send_raw = send_raw
        self._on_spoken_request = on_spoken_request
        self._on_user_transcript = on_user_transcript
        self._is_stop_phrase = is_stop_phrase

    def spoken_request_id(self) -> str:
        return ""

    def url(self) -> str:
        raise NotImplementedError

    def resolve_key(self) -> str:
        from voice_cua.auth import resolve_openai_api_key

        return resolve_openai_api_key()

    def outbound(self, event: dict[str, Any]) -> list[dict[str, Any]]:
        return [event]

    def inbound(self, event: dict[str, Any]) -> list[dict[str, Any]]:
        return [event]

    def usage_labels(self, response: dict[str, Any] | None = None) -> dict[str, Any]:
        return {"provider": self.name, "model": self.model}

    def reset(self) -> None:
        """New connection: drop per-conversation state."""

    def finalize(self, send: Callable[[dict[str, Any]], bool], timeout: float) -> None:
        """Before closing the socket: end the provider session gracefully (no-op by default)."""


class XAIProvider(VoiceProvider):
    """Grok Voice: Realtime-shaped events; flatter session.update; server VAD only."""

    name = "xai"

    def __init__(self, model: str, *, send_raw: Callable[[dict[str, Any]], bool] | None = None) -> None:
        super().__init__(model, send_raw=send_raw)
        self._meta_lock = threading.Lock()
        self._pending_meta: list[tuple[dict[str, Any] | None, float]] = []
        self._response_meta: dict[str, dict[str, Any]] = {}
        self.conversation_id = ""

    def url(self) -> str:
        with self._meta_lock:
            conversation_id = self.conversation_id
        query = {"model": self.model}
        if conversation_id:
            query["conversation_id"] = conversation_id
        return f"wss://api.x.ai/v1/realtime?{urlencode(query)}"

    def resolve_key(self) -> str:
        from voice_cua.auth import resolve_xai_api_key

        return resolve_xai_api_key()

    @staticmethod
    def _session(session: dict[str, Any]) -> dict[str, Any]:
        out: dict[str, Any] = {"resumption": {"enabled": True}}
        for key in ("instructions", "tools"):
            if key in session:
                out[key] = session[key]
        audio = session.get("audio") or {}
        if audio:
            inp, outp = audio.get("input") or {}, audio.get("output") or {}
            voice = str(outp.get("voice") or "")
            out["voice"] = voice if voice in XAI_VOICES else XAI_DEFAULT_VOICE
            out["turn_detection"] = {"type": "server_vad"}  # no semantic_vad / eagerness knobs
            fmt: dict[str, Any] = {}
            if inp.get("format"):
                fmt["input"] = {"format": inp["format"]}
            if outp.get("format"):
                fmt["output"] = {"format": outp["format"]}
            if fmt:
                out["audio"] = fmt
        elif "output_modalities" in session:
            out["turn_detection"] = None  # text-only: manual turns
        return out

    def outbound(self, event: dict[str, Any]) -> list[dict[str, Any]]:
        et = event.get("type")
        if et == "session.update":
            return [{"type": "session.update", "session": self._session(event.get("session") or {})}]
        if et == "conversation.item.create":
            item = event.get("item") or {}
            if item.get("type") == "message" and item.get("role") == "system":
                # xAI items are user/assistant/function only: send notes as a tagged user item.
                text = " ".join(str(c.get("text") or "") for c in item.get("content") or [] if isinstance(c, dict))
                return [{"type": "conversation.item.create", "item": {
                    "type": "message", "role": "user",
                    "content": [{"type": "input_text", "text": f"[system note] {text}"}]}}]
        if et == "response.create":
            # xAI drops response.metadata, so the typed-turn request id never comes back. Remember it
            # in send order and stamp it on the matching response.created/done (inbound).
            metadata = (event.get("response") or {}).get("metadata")
            with self._meta_lock:
                now = time.monotonic()
                self._pending_meta = [(m, t) for m, t in self._pending_meta if now - t < 30.0][-8:]
                self._pending_meta.append((dict(metadata) if isinstance(metadata, dict) else None, now))
            return [{"type": "response.create"}]
        return [event]


    @staticmethod
    def _usage_counts(usage: dict[str, Any]) -> list[float]:
        details = [usage.get("input_token_details"), usage.get("output_token_details"),
                   usage.get("input_tokens_details"), usage.get("output_tokens_details")]
        counts = [usage.get(key) for key in ("input_tokens", "output_tokens", "total_tokens",
                                             "prompt_tokens", "completion_tokens")]
        counts += [detail.get(key) for detail in details if isinstance(detail, dict)
                   for key in ("cached_tokens", "text_tokens", "audio_tokens")]
        return [value for value in counts if isinstance(value, (int, float)) and not isinstance(value, bool)]

    @staticmethod
    def _preferred_usage(event: dict[str, Any], response: dict[str, Any]) -> dict[str, Any]:
        """Grok Voice puts token counts on the event, and often leaves response.usage empty or zero."""
        top = event.get("usage") if isinstance(event.get("usage"), dict) else {}
        inner = response.get("usage") if isinstance(response.get("usage"), dict) else {}
        top_counts, inner_counts = XAIProvider._usage_counts(top), XAIProvider._usage_counts(inner)
        if top_counts and any(value > 0 for value in top_counts):
            chosen = {**inner, **top}
        elif inner_counts and any(value > 0 for value in inner_counts):
            chosen = {**top, **inner}
        else:
            chosen = {**inner, **top}
        if "seconds" not in chosen and isinstance(chosen.get("billable_audio_seconds"), (int, float)):
            chosen = {**chosen, "seconds": int(chosen["billable_audio_seconds"])}
        counts = XAIProvider._usage_counts(chosen)
        if counts and not any(value > 0 for value in counts):
            # All reported token fields are zero: record unknown, not a real zero cost.
            kept = {key: chosen[key] for key in ("seconds", "billable_audio_seconds") if key in chosen}
            return kept
        return chosen

    def inbound(self, event: dict[str, Any]) -> list[dict[str, Any]]:
        et = event.get("type")
        if et == "conversation.created":
            conversation = event.get("conversation")
            conversation_id = str(conversation.get("id") or "").strip() if isinstance(conversation, dict) else ""
            if conversation_id and len(conversation_id) <= 256:
                with self._meta_lock:
                    self.conversation_id = conversation_id
            return [event]
        if et not in {"response.created", "response.done"}:
            return [event]
        response = event.get("response")
        if not isinstance(response, dict):
            return [event]
        if et == "response.done":
            usage = self._preferred_usage(event, response)
            response = {**response, "usage": usage}
            event = {**event, "response": response, "usage": usage}
        if response.get("metadata"):
            return [event]
        rid = str(response.get("id") or "")
        with self._meta_lock:
            if et == "response.created":
                metadata = self._pending_meta.pop(0)[0] if self._pending_meta else None
                if rid and metadata:
                    self._response_meta[rid] = metadata
                    while len(self._response_meta) > 64:
                        self._response_meta.pop(next(iter(self._response_meta)))
            else:
                metadata = self._response_meta.pop(rid, None) if rid else None
        if not metadata:
            return [event]
        return [{**event, "response": {**response, "metadata": metadata}}]

    def reset(self) -> None:
        with self._meta_lock:
            self._pending_meta = []
            self._response_meta = {}


class TranscriptBurst:
    """Groups GPT-Live transcript deltas into utterances (the docs: deltas carry no item id or
    turn-end event, so the app groups them). Flushes after a quiet gap on a timer."""

    def __init__(self, on_flush: Callable[..., None], gap_s: float = 1.2) -> None:
        self._on_flush = on_flush
        self._gap_s = gap_s
        self._parts: list[str] = []
        self._context: str | None = None
        self._lock = threading.Lock()
        self._timer: threading.Timer | None = None

    def add(self, delta: str, *, context: str | None = None) -> bool:
        """Append a fragment exactly as received; True when it opens a new utterance."""
        previous: tuple[str, str | None] | None = None
        with self._lock:
            if self._parts and self._context != context:
                previous = ("".join(self._parts).strip(), self._context)
                self._parts = []
                if self._timer:
                    self._timer.cancel()
                    self._timer = None
            fresh = not self._parts
            if fresh:
                self._context = context
            self._parts.append(delta)
            if self._timer:
                self._timer.cancel()
            self._timer = threading.Timer(self._gap_s, self.flush)
            self._timer.daemon = True
            self._timer.start()
        if previous and previous[0]:
            self._deliver(*previous)
        return fresh

    def pending(self) -> bool:
        """True while an utterance is buffered (not yet flushed)."""
        with self._lock:
            return bool(self._parts)

    def current(self) -> str:
        """Buffered utterance so a clear stop can flush without the quiet gap."""
        with self._lock:
            return "".join(self._parts).strip()

    def flush(self) -> None:
        with self._lock:
            text, context = "".join(self._parts).strip(), self._context
            self._parts, self._context = [], None
            if self._timer:
                self._timer.cancel()
                self._timer = None
        if text:
            self._deliver(text, context)

    def clear(self) -> None:
        with self._lock:
            self._parts, self._context = [], None
            if self._timer:
                self._timer.cancel()
                self._timer = None

    def _deliver(self, text: str, context: str | None) -> None:
        if context is None:
            self._on_flush(text)
        else:
            self._on_flush(text, context)


class LiveProvider(VoiceProvider):
    """GPT-Live-1 with Responses delegation and a Bulk → Intelligence router."""

    name = "openai-live"
    manages_barge_in = True  # Live owns audio turn-taking; delegated Responses cancel by response ID.

    def __init__(self, model: str = LIVE_MODEL, *, bulk: str | None = None, intelligence: str | None = None,
                 voice: str = "marin", store: bool = True, send_raw: Callable[[dict[str, Any]], bool] | None = None) -> None:
        super().__init__(model, send_raw=send_raw)
        self.bulk = bulk if bulk in BACKEND_MODELS else DEFAULT_BULK
        self.intelligence = intelligence if intelligence in BACKEND_MODELS else DEFAULT_INTELLIGENCE
        self.voice = voice
        self._lock = threading.Lock()
        self.closed = threading.Event()
        self._usage_unconfirmed = False
        self.store = store
        self.source_session_id = ""   # last session that reached session.started (fork source)
        self.fork_failed = False      # a fork attempt failed at startup: next connect starts fresh
        self.restart_requested = ""   # set when the loop should drop this socket and reconnect
        self.history: list[tuple[str, str]] = []  # (role, text) utterances for seeded restarts
        self._seq = 0
        self.heard = TranscriptBurst(self._on_heard)
        self.said = TranscriptBurst(self._on_said)
        self.reset()

    def _remember(self, role: str, text: str) -> None:
        self.history.append((role, text[:600]))
        del self.history[:-HISTORY_MAX]

    def _on_heard(self, text: str) -> None:
        if getattr(self, "_credential_capture", False):
            return
        from voice_cua.island_facade import island_publish
        from voice_cua.workflow_store import begin_engagement

        begin_engagement()
        from voice_cua.tools import note_user_turn
        note_user_turn(text)
        self._remember("user", text)
        stop = bool(self._is_stop_phrase and self._is_stop_phrase(text))
        if self._on_user_transcript:
            # Session owns stop, barge-in and turn logging for both backends.
            self._on_user_transcript(text)
            if stop:
                with self._lock:
                    self._pending_spoken_update = ""
                return
        with self._lock:
            backend_busy = bool(self._active_backend_responses or any(self._pending_calls.values()))
            spoken_request_id = self._pending_spoken_request[0] if self._pending_spoken_request else ""
            request_id = (spoken_request_id or
                          self._pending_request or self._turn_request)
            step_ref = self._request_step_refs.get(request_id) if request_id else None
            if request_id and not step_ref:
                step_ref = self._request_step_refs[request_id] = new_step_ref()
            if len(self._request_step_refs) > 256:
                self._request_step_refs.pop(next(iter(self._request_step_refs)))
            if backend_busy and not self._on_user_transcript:
                self._pending_spoken_update = text
            else:
                self._pending_spoken_update = ""
        if spoken_request_id and self._on_spoken_request:
            self._on_spoken_request(spoken_request_id)
        if backend_busy:
            log_event("live_backend_input_queued", run_id=request_id or None,
                      run_ref_status="linked" if request_id else "unknown",
                      run_ref_gap=None if request_id else "pending_spoken_request_missing",
                      step_ref=step_ref or new_step_ref(), chars=len(text))
        if not self._on_user_transcript:
            log_event("user_transcript", run_id=request_id or None,
                      run_ref_status="linked" if request_id else "unknown",
                      run_ref_gap=None if request_id else "pending_spoken_request_missing",
                      step_ref=step_ref or new_step_ref(), chars=len(text), text=text,
                      provider="openai-live", source="microphone_transcription")
            print(f"You: {text}", flush=True)
            island_publish("thinking", title=text[:120], detail="Thinking")

    def _on_said(self, text: str, request_id: str = "") -> None:
        with self._lock:
            stale = bool(request_id and request_id in self._retired_live_requests)
            uncorrelated_typed = not request_id and bool(self._active_live_request)
        if stale or uncorrelated_typed:
            log_event("live_stale_turn_output", chars=len(text), run_id=request_id or None,
                      run_ref_status="linked" if request_id else "unknown",
                      run_ref_gap=None if request_id else "live_output_request_correlation_missing")
            return
        self._remember("assistant", text)
        log_event("assistant_reply", text=text[:2000], source="live_voice", run_id=request_id or None,
                  run_ref_status="linked" if request_id else "unknown",
                  run_ref_gap=None if request_id else "live_output_request_correlation_missing")
        print(f"Samantha: {text}", flush=True)

    def _retire_live_request_locked(self, request_id: str) -> None:
        if not request_id:
            return
        self._retired_live_requests.pop(request_id, None)
        self._retired_live_requests[request_id] = None
        for output_id in self._live_output_ids_by_request.pop(request_id, set()):
            self._live_output_id_requests.pop(output_id, None)
            self._retired_live_output_ids[output_id] = request_id
        while len(self._retired_live_requests) > 256:
            self._retired_live_requests.pop(next(iter(self._retired_live_requests)))
        while len(self._retired_live_output_ids) > 512:
            self._retired_live_output_ids.pop(next(iter(self._retired_live_output_ids)))

    def _remember_live_output_id_locked(self, request_id: str, kind: str, value: str) -> None:
        if not request_id or not value:
            return
        output_id = (kind, value)
        if output_id in self._retired_live_output_ids:
            return
        previous_request = self._live_output_id_requests.get(output_id)
        if previous_request and previous_request != request_id:
            self._live_output_id_requests.pop(output_id, None)
            self._live_output_ids_by_request.get(previous_request, set()).discard(output_id)
            self._retired_live_output_ids[output_id] = previous_request
            while len(self._retired_live_output_ids) > 512:
                self._retired_live_output_ids.pop(next(iter(self._retired_live_output_ids)))
            return
        self._live_output_id_requests[output_id] = request_id
        self._live_output_ids_by_request.setdefault(request_id, set()).add(output_id)
        while len(self._live_output_id_requests) > 512:
            old_id = next(iter(self._live_output_id_requests))
            old_request = self._live_output_id_requests.pop(old_id)
            self._live_output_ids_by_request.get(old_request, set()).discard(old_id)
            self._retired_live_output_ids[old_id] = old_request
        while len(self._retired_live_output_ids) > 512:
            self._retired_live_output_ids.pop(next(iter(self._retired_live_output_ids)))

    def interrupt_request(self, request_id: str = "") -> tuple[list[str], list[dict[str, Any]]]:
        response_ids: list[str] = []
        settled: list[dict[str, Any]] = []
        with self._lock:
            request_id = request_id or self._active_live_request
            self._retire_live_request_locked(request_id)
            if request_id and self._active_live_request == request_id:
                self._active_live_request = ""
            if request_id:
                self._previous_live_request = request_id
            delegations = [delegation for delegation, owner in self._delegation_request.items()
                           if owner == request_id]
            for delegation in delegations:
                self._cancelled_backend_delegations[delegation] = request_id
                response_id = self._delegation_response.get(delegation, "")
                calls = self._pending_calls.pop(delegation, set())
                active = response_id in self._active_backend_responses or response_id in self._response_calls
                if not response_id or (not active and not calls):
                    continue
                text = self._response_text.pop(response_id, "")
                self._cancelled_backend_responses[response_id] = (request_id, text, not active)
                self._active_backend_responses.discard(response_id)
                self._response_calls.discard(response_id)
                if active:
                    response_ids.append(response_id)
                else:
                    settled.append(self._interrupted_backend_event(response_id, request_id, text,
                                                                   local_settlement=True))
            while len(self._cancelled_backend_delegations) > 256:
                self._cancelled_backend_delegations.pop(next(iter(self._cancelled_backend_delegations)))
            while len(self._cancelled_backend_responses) > 256:
                self._cancelled_backend_responses.pop(next(iter(self._cancelled_backend_responses)))
        self.said.clear()
        if settled:
            self._deescalate()
        return response_ids, settled

    @staticmethod
    def _interrupted_backend_event(response_id: str, request_id: str, text: str, *,
                                   local_settlement: bool = False) -> dict[str, Any]:
        output = ([{"type": "message", "content": [{"type": "output_text", "text": text}]}]
                  if text else [])
        metadata = {"voice_cua_request_id": request_id, "voice_cua_interrupted": True}
        if local_settlement:
            metadata["voice_cua_local_settlement"] = True
        return {"type": "response.done", "response": {
            "id": response_id, "status": "cancelled", "usage": {}, "output": output,
            "metadata": metadata,
        }}

    def spoken_request_id(self) -> str:
        with self._lock:
            return (self._pending_spoken_request[0] if self._pending_spoken_request
                    else self._spoken_turn_request)

    def _live_output_request(self, event: dict[str, Any]) -> tuple[str, bool]:
        response = event.get("response") if isinstance(event.get("response"), dict) else {}
        item = event.get("item") if isinstance(event.get("item"), dict) else {}
        output_ids = [
            ("client_event_id", str(event.get("client_event_id") or "")),
            ("response_id", str(event.get("response_id") or response.get("id") or "")),
            ("item_id", str(event.get("item_id") or item.get("id") or "")),
        ]
        output_ids = [(kind, value) for kind, value in output_ids if value]
        with self._lock:
            if any(output_id in self._retired_live_output_ids for output_id in output_ids):
                return "", True
            requests = {self._live_output_id_requests[output_id] for output_id in output_ids
                        if output_id in self._live_output_id_requests}
            if len(requests) > 1:
                return "", True
            request_id = next(iter(requests), "")
            if not request_id:
                if output_ids and self._active_backend_responses:
                    if event.get("type") != "session.output_transcript.delta" or not self._previous_live_request:
                        return "", True
                    request_id = self._previous_live_request
                else:
                    spoken = self._pending_spoken_request[0] if self._pending_spoken_request else ""
                    request_id = self._active_live_request or spoken or self._spoken_turn_request
            if request_id in self._retired_live_requests and request_id != self._previous_live_request:
                return "", True
            for kind, value in output_ids:
                self._remember_live_output_id_locked(request_id, kind, value)
            if request_id:
                self._last_live_output_request = request_id
            return request_id, False

    def _live_response_event(self, event: dict[str, Any]) -> list[dict[str, Any]]:
        response = event.get("response") or {}
        if not isinstance(response, dict):
            return [event]
        response_id = str(response.get("id") or event.get("response_id") or "")
        metadata = response.get("metadata")
        metadata = metadata if isinstance(metadata, dict) else {}
        request_id = str(metadata.get("voice_cua_request_id") or "")
        with self._lock:
            output_id = ("response_id", response_id)
            retired_request_id = self._retired_live_output_ids.get(output_id, "")
            terminal_retired = bool(retired_request_id and event.get("type") == "response.done")
            if retired_request_id:
                if not terminal_retired:
                    return []
                if request_id and request_id != retired_request_id:
                    return []
                request_id = retired_request_id
            mapped_request_id = self._live_output_id_requests.get(output_id, "")
            if request_id and mapped_request_id and request_id != mapped_request_id:
                return []
            request_id = (request_id or mapped_request_id
                          or self._active_live_request
                          or (self._pending_spoken_request[0] if self._pending_spoken_request else "")
                          or self._spoken_turn_request)
            if request_id in self._retired_live_requests and not terminal_retired:
                return []
            if not terminal_retired:
                self._remember_live_output_id_locked(request_id, "response_id", response_id)
        if not request_id:
            return [event]
        enriched = dict(response)
        enriched["metadata"] = {**metadata, "voice_cua_request_id": request_id}
        return [{**event, "response": enriched}]

    # -- state ---------------------------------------------------------------
    def reset(self) -> None:
        with getattr(self, "_lock", threading.Lock()):
            self._started = False
            self._ready = False           # session.started seen on this connection
            rotate = bool(getattr(self, "rotate_requested", False))
            # Forks require a finalized recording, not just a session.started ID.
            self._forking = bool(self.store and getattr(self, "source_session_id", "")
                                 and self.closed.is_set()
                                 and not getattr(self, "fork_failed", False) and not rotate)
            self.closed.clear()
            self._usage_unconfirmed = False
            self.rotate_requested = False
            self.seeded_for_context = rotate
            self._pending_audio: list[str] = []
            self._pending_wire: list[dict[str, Any]] = []
            self.restart_requested = ""
            self.tier = "bulk"
            self._escalated: set[str] = set()  # delegation ids already escalated
            self._call_delegation: dict[str, str] = {}
            self._response_delegation: dict[str, str] = {}
            self._response_tier: dict[str, tuple[str, str]] = {}
            self._pending_calls: dict[str, set[str]] = {}  # delegation -> outstanding call ids
            self._last_delegation = ""
            self._pending_request = ""  # voice_cua_request_id of the last typed request
            self._live_output_id_requests: dict[tuple[str, str], str] = {}
            self._live_output_ids_by_request: dict[str, set[tuple[str, str]]] = {}
            self._retired_live_output_ids: dict[tuple[str, str], str] = {}
            self._retired_live_requests: dict[str, None] = {}
            self._active_live_request = ""
            self._previous_live_request = ""
            self._last_live_output_request = ""
            self._pending_spoken_request: tuple[str, int] | None = None
            self._request_step_refs: dict[str, str] = getattr(self, "_request_step_refs", {})
            self._spoken_turn_request = ""
            self._unmatched_delegation_offsets: dict[str, int] = {}
            self._skip_next_create = False
            self._delegation_request: dict[str, str] = {}
            # Turn ids: every typed request (response.create carrying voice_cua_request_id,
            # including a drop-recovery replay) opens a new turn. A delegation belongs to the
            # turn that was current when it was created; output of an older turn's delegation
            # never answers the current request. The counter survives reconnects.
            self._turn_seq = getattr(self, "_turn_seq", 0)
            self._turn_request = getattr(self, "_turn_request", "")
            self._delegation_turn: dict[str, int] = {}
            self._delegation_response: dict[str, str] = {}
            self._response_text: dict[str, str] = {}
            self._response_calls: set[str] = set()
            self._active_backend_responses: set[str] = set()
            self._cancelled_backend_delegations: dict[str, str] = {}
            self._cancelled_backend_responses: dict[str, tuple[str, str, bool]] = {}
            self._pending_spoken_update = ""
            self.voice_seconds = 0
            self._out_seq = getattr(self, "_out_seq", 0)
            self._last_out = 0.0

    def url(self) -> str:
        # Managing sessions > Store and fork: a WebSocket fork continues the stored conversation.
        if self._forking:
            return f"wss://api.openai.com/v1/live/sessions/{self.source_session_id}/fork"
        return "wss://api.openai.com/v1/live/sessions"

    def event_id(self, kind: str) -> str:
        with self._lock:
            self._seq += 1
            return f"voice_{kind}_{self._seq}"

    @property
    def forked(self) -> bool:
        return self._forking

    def mute_event(self, muted: bool) -> dict[str, Any]:
        """Managing sessions > Control microphone input (acknowledged by muted/unmuted)."""
        kind = "mute" if muted else "unmute"
        return {"type": f"session.input_audio.{kind}", "event_id": self.event_id(kind)}

    def finalize(self, send: Callable[[dict[str, Any]], bool], timeout: float) -> None:
        """Docs: send session.close and keep receiving until session.closed (final usage)."""
        with self._lock:
            if self.closed.is_set():
                return
            started = self._started
        if not started:
            return
        if not send({"type": "session.close"}) or not self.closed.wait(timeout):
            self.mark_usage_unconfirmed()

    def mark_usage_unconfirmed(self) -> None:
        """Keep the last observed usage when a running session closes without session.closed."""
        with self._lock:
            if not self._ready or self.closed.is_set() or self._usage_unconfirmed:
                return
            self._usage_unconfirmed = True
            seconds = self.voice_seconds
        log_event("live_close_unconfirmed", live_model=self.model, voice_seconds=seconds, final=False)

    def backend_model(self, tier: str | None = None) -> str:
        return self.intelligence if (tier or self.tier) == "intelligence" else self.bulk

    def usage_labels(self, response: dict[str, Any] | None = None) -> dict[str, Any]:
        rid = str((response or {}).get("id") or "")
        tier, model = self._response_tier.get(rid, (self.tier, self.backend_model()))
        labels: dict[str, Any] = {"provider": self.name, "model": model, "live_model": self.model, "tier": tier}
        delegation = self._response_delegation.get(rid)
        if delegation:
            labels["delegation_id"] = delegation[:64]
        return labels

    # -- outbound ------------------------------------------------------------
    @staticmethod
    def escalate_tool() -> dict[str, Any]:
        return {
            "type": "function",
            "name": ESCALATE_TOOL,
            "description": "Hand this task to the Intelligence model (multi-step planning or ambiguity). Once, first.",
            "parameters": {"type": "object", "properties": {"reason": {"type": "string"}}, "required": ["reason"]},
        }

    def _backend_tools(self, tools: list[dict[str, Any]]) -> list[dict[str, Any]]:
        out = [t for t in tools if t.get("name") != ESCALATE_TOOL]
        return out + [self.escalate_tool()]

    def _start(self, session: dict[str, Any]) -> dict[str, Any]:
        from voice_cua import SYSTEM_INSTRUCTIONS, session_instructions

        rate = (((session.get("audio") or {}).get("input") or {}).get("format") or {}).get("rate", 24000)
        if self._forking:
            # Fork startup accepts only store, Responses delegation settings and audio.format;
            # model, voice, instructions and input are inherited from the source.
            return {"type": "session.start", "event_id": self.event_id("start"), "session": {
                "store": self.store,
                "audio": {"format": {"type": "audio/pcm", "rate": rate}},
            }}
        start: dict[str, Any] = {"type": "session.start", "event_id": self.event_id("start"), "session": {
            "model": self.model,
            "instructions": LIVE_INSTRUCTIONS,
            "audio": {"format": {"type": "audio/pcm", "rate": rate}, "output": {"voice": self.voice}},
            "delegation": {"type": "responses", "responses": {
                "model": self.bulk,
                "instructions": str(session.get("instructions") or session_instructions()) + ROUTING_INSTRUCTIONS,
                "tools": self._backend_tools(list(session.get("tools") or [])),
                "tool_choice": "auto",
                "parallel_tool_calls": False,
            }},
        }}
        start["session"]["store"] = self.store
        seeded = self.seed_input()
        if seeded:
            start["session"]["input"] = seeded
        return start

    def seed_input(self) -> list[dict[str, Any]]:
        """Managing sessions > Seed a session: prior text turns when no fork is possible."""
        out = []
        for role, text in self.history[-HISTORY_MAX:]:
            part = "input_text" if role == "user" else "output_text"
            out.append({"type": "message", "role": role, "content": [{"type": part, "text": text}]})
        return out

    def _set_model_event(self, model: str) -> dict[str, Any]:
        # The server requires delegation.type on every update (seen on forked sessions:
        # missing_required_parameter session.delegation.type); it names the current mode.
        return {"type": "session.update", "event_id": self.event_id("upd"),
                "session": {"delegation": {"type": "responses", "responses": {"model": model}}}}

    def outbound(self, event: dict[str, Any]) -> list[dict[str, Any]]:
        wires = self._outbound(event)
        with self._lock:
            if self._ready:
                return wires
            # Connections: nothing but session.start before session.started; hold the rest.
            now = [w for w in wires if w.get("type") == "session.start"]
            self._pending_wire.extend(w for w in wires if w.get("type") != "session.start")
            del self._pending_wire[:-64]
        return now

    def _outbound(self, event: dict[str, Any]) -> list[dict[str, Any]]:
        et = event.get("type")
        if et == "session.update":
            session = event.get("session") or {}
            with self._lock:
                first = not self._started
                self._started = True
            if first:
                return [self._start(session)]
            if "tools" in session:
                return [{"type": "session.update", "event_id": self.event_id("upd"),
                         "session": {"delegation": {"type": "responses", "responses": {
                             "tools": self._backend_tools(list(session.get("tools") or []))}}}}]
            return []
        if et == "input_audio_buffer.append":
            wire = {"type": "session.input_audio.append", "audio": event.get("audio") or ""}
            with self._lock:
                if not self._ready:
                    # Connections: wait for session.started before sending audio. Keep the
                    # opening speech (wake from idle) and deliver it once the session is ready.
                    # Keepalive silence is not kept: replaying it in a burst after a reconnect
                    # tripped "Input audio is arriving too quickly" (max 1.2x real time).
                    if _is_silence(wire["audio"]):
                        return []
                    self._pending_audio.append(wire["audio"])
                    del self._pending_audio[:-PENDING_AUDIO_MAX]
                    return []
            return [wire]
        if et in {"input_audio_buffer.clear", "input_audio_buffer.commit", "response.cancel",
                  "conversation.item.truncate", "conversation.item.delete"}:
            return []  # GPT-Live manages turns, barge-in and truncation itself
        if et == "conversation.item.create":
            item = event.get("item") or {}
            itype = item.get("type")
            if itype == "function_call_output":
                return self._tool_output(item)
            if itype == "function_call":
                return []  # stale-call re-creation after reconnect: Live has no such items
            if itype == "message":
                text = " ".join(str(c.get("text") or "") for c in item.get("content") or [] if isinstance(c, dict))
                if item.get("role") == "system":
                    if self._forking and text.startswith("The live voice connection was re-established"):
                        return []  # a fork keeps the conversation: no 'earlier turns are gone' note
                    return [{"type": "session.instructions.append", "event_id": self.event_id("instructions"),
                             "content": text[:LIVE_APPEND_MAX_CHARS], "delegation_id": None}]
                self._remember("user", text)  # typed turns seed restarts like spoken ones
                with self._lock:
                    self._pending_spoken_update = ""  # this newer explicit request supersedes queued speech
                    self._pending_spoken_request = None
                    self._user_item_queued = True  # the next response.create opens a turn
                content = [{"type": "input_text", "text": text}]
                route = typed_turn_route(text)
                if route:
                    content.append({"type": "input_text", "text": ROUTE_TEXT[route]})
                return [{"type": "response.item.create", "item": {
                    "type": "message", "role": "user", "content": content}}]
            return []
        if et == "response.create":
            with self._lock:
                skip, self._skip_next_create = self._skip_next_create, False
            if skip:
                return []
            meta = (event.get("response") or {}).get("metadata") or {}
            request_id = str(meta.get("voice_cua_request_id") or "") if isinstance(meta, dict) else ""
            request_step_ref = str(meta.get("voice_cua_request_step_ref") or "") if isinstance(meta, dict) else ""
            event_id = str(event.get("event_id") or "")
            with self._lock:
                if request_id and request_step_ref:
                    self._request_step_refs[request_id] = request_step_ref
                outstanding = sum(len(c) for c in self._pending_calls.values())
                new_turn = bool(request_id) and (
                    request_id != self._turn_request or getattr(self, "_user_item_queued", False))
                self._user_item_queued = False
                if new_turn:
                    # A typed request (or its drop-recovery replay); a tool continuation that
                    # carries the same request id stays in its turn.
                    previous_request = (self._active_live_request
                                        or (self._pending_spoken_request[0] if self._pending_spoken_request else "")
                                        or self._spoken_turn_request or self._turn_request
                                        or self._last_live_output_request)
                    if previous_request and previous_request != request_id:
                        self._previous_live_request = previous_request
                    if previous_request and previous_request != request_id:
                        self._retire_live_request_locked(previous_request)
                    self._active_live_request = request_id
                    self._pending_request = request_id
                    self._turn_seq += 1
                    self._turn_request = request_id
                    self._pending_spoken_request = None
                    self.said.clear()
                    if outstanding:
                        # The queued message rides on the waiting delegation's continuation:
                        # that delegation now answers this turn.
                        for d, calls in self._pending_calls.items():
                            if calls:
                                self._delegation_turn[d] = self._turn_seq
                                self._delegation_request[d] = request_id
            if outstanding:
                # Live rejects response.create while function results are owed
                # (function_call_outputs_required). The queued message rides on the
                # continuation the loop sends after the last output.
                log_event("live_create_deferred", outstanding_calls=outstanding)
                return []
            with self._lock:
                update = "" if self._active_backend_responses else self._pending_spoken_update
                if update:
                    self._pending_spoken_update = ""
                self._remember_live_output_id_locked(request_id, "client_event_id", event_id)
            out = []
            if update:
                # Only amend the backend input between responses, never mid-generation.
                out.append({"type": "response.item.create", "item": {
                    "type": "message", "role": "user", "content": [{"type": "input_text", "text":
                        "Latest spoken update while your task was running (may be partial): "
                        + update[:LIVE_APPEND_MAX_CHARS]
                        + "\nUse this to revise the pending task. Do not repeat completed actions or guess at incomplete speech."}]}})
                log_event("live_backend_input_updated", chars=len(update))
            create: dict[str, Any] = {"type": "response.create"}
            if event_id:
                create["event_id"] = event_id
            return out + [create]
        return [event]

    def _tool_output(self, item: dict[str, Any]) -> list[dict[str, Any]]:
        call_id = str(item.get("call_id") or "")
        out: list[dict[str, Any]] = []
        with self._lock:
            delegation = self._call_delegation.get(call_id, "")
            if delegation in self._cancelled_backend_delegations:
                self._call_delegation.pop(call_id, None)
                return []
            known = bool(delegation)
        if not known:
            # The call belongs to a session that reconnected away (a new Live session has no
            # such delegation): hand the result over as context; the caller's response.create
            # then continues the task once (drop recovery).
            note = f"Result of a task started before the reconnect: {str(item.get('output') or '')}"
            log_event("live_stale_result", call_id=call_id[:64] or None)
            return [{"type": "session.thinking.append", "content": note[:LIVE_APPEND_MAX_CHARS], "delegation_id": None}]
        with self._lock:
            delegation = self._call_delegation.get(call_id, self._last_delegation)
            if delegation in self._pending_calls:
                self._pending_calls[delegation].discard(call_id)
        if self.tier == "bulk" and self.bulk_failed(item.get("output")):
            out += self._escalate(delegation, reason="bulk_failed_twice")
        raw = str(item.get("output") or "")
        # Every result stays in the conversation the backend re-reads on each delegation, and
        # large ones risk a server-side socket drop (see LIVE_TOOL_OUTPUT_MAX).
        output = compact_tool_output(raw)
        if len(output) != len(raw):
            log_event("live_tool_output_compacted", chars=len(raw), sent_chars=len(output))
        out.append({"type": "response.item.create", "item": {
            "type": "function_call_output", "call_id": call_id, "output": output}})
        return out

    @staticmethod
    def bulk_failed(output: Any) -> bool:
        """A Bulk tool step that failed after its 2 tries (or hit the retry cap)."""
        try:
            data = json.loads(output) if isinstance(output, str) else output
        except (TypeError, ValueError):
            return False
        if not isinstance(data, dict) or data.get("ok") is not False:
            return False
        if data.get("needs_confirmation"):
            return False  # a confirmation refusal is not a failure
        tries = data.get("tries")
        return data.get("error_type") == "retry_cap" or (
            isinstance(tries, int) and tries >= MAX_STEP_TRIES and data.get("retryable") is False)

    def _escalate(self, delegation: str, *, reason: str) -> list[dict[str, Any]]:
        key = delegation or "<no-delegation-id>"  # missing ids still escalate only once
        with self._lock:
            if key in self._escalated or self.tier == "intelligence":
                return []
            self._escalated.add(key)
            self.tier = "intelligence"
        log_event("live_escalate", reason=reason, delegation_id=delegation[:64] or None,
                  from_model=self.bulk, to_model=self.intelligence)
        return [self._set_model_event(self.intelligence)]

    def _deescalate(self) -> None:
        with self._lock:
            if self.tier == "bulk":
                return
            self.tier = "bulk"
        self._send_raw(self._set_model_event(self.bulk))

    # -- inbound -------------------------------------------------------------
    def inbound(self, event: dict[str, Any]) -> list[dict[str, Any]]:
        et = event.get("type")
        if et == "session.started":
            session = event.get("session") or {}
            with self._lock:
                self._ready = True
                pending, self._pending_audio = self._pending_audio, []
                held, self._pending_wire = self._pending_wire, []
                if session.get("id"):
                    self.source_session_id = str(session["id"])
                self.fork_failed = False
            log_event("live_session_started", live_model=self.model, bulk=self.bulk, intelligence=self.intelligence,
                      forked=self._forking or None, store=bool(session.get("store")) or None,
                      buffered_chunks=len(pending) or None,
                      seeded_for_context=getattr(self, "seeded_for_context", False) or None,
                      seeded_messages=(len(self.history[-HISTORY_MAX:]) if not self._forking else None) or None)
            for wire in held:
                self._send_raw(wire)
            for chunk in pending:
                self._send_raw({"type": "session.input_audio.append", "audio": chunk})
            return [{"type": "session.updated", "session": session}]
        if et in {"session.input_audio.muted", "session.input_audio.unmuted"}:
            log_event("live_input_audio", state=et.rsplit(".", 1)[-1],
                      client_event_id=str(event.get("client_event_id") or "") or None)
            return []
        if et in {"session.instructions.appended", "session.thinking.appended", "session.commentary.appended"}:
            return []
        if et == "session.updated":
            return [{"type": "session.updated", "session": event.get("session") or {}}]
        if et in {"response.created", "response.done"}:
            if et == "response.done":
                response = event.get("response") or {}
                response_id = str(response.get("id") or "") if isinstance(response, dict) else ""
                with self._lock:
                    delegation = self._response_delegation.get(response_id, "")
                    cancelled = response_id in self._cancelled_backend_responses
                if delegation and cancelled:
                    return self._backend_event(delegation, event)
            return self._live_response_event(event)
        if et == "session.output_audio.delta":
            request_id, stale = self._live_output_request(event)
            if stale:
                return []
            now = time.monotonic()
            audible = not _is_silence(str(event.get("delta") or ""))
            with self._lock:
                # Live streams silence too; only audible frames define a reply burst.
                if audible:
                    self._pending_spoken_request = None
                    if not self._out_seq or now - self._last_out > 1.5:
                        self._out_seq += 1
                    self._last_out = now
                client_event_id = str(event.get("client_event_id") or "")
                rid = str(event.get("response_id") or
                          f"live_{client_event_id or request_id or self._out_seq}")
            output = {"type": "response.output_audio.delta", "response_id": rid,
                      "item_id": str(event.get("item_id") or rid), "delta": event.get("delta") or ""}
            if request_id:
                output["response"] = {"id": rid, "metadata": {"voice_cua_request_id": request_id}}
            return [output]
        if et == "session.input_transcript.delta":
            # Buffer per response: the user talking over a reply must not cut it into one row per word.
            fresh = self.heard.add(str(event.get("delta") or ""))
            pending = self.heard.current()
            if pending and self._is_stop_phrase and self._is_stop_phrase(pending):
                self.heard.flush()
            start_ms = event.get("start_ms")
            retired_live_output = False
            if fresh and isinstance(start_ms, int) and not isinstance(start_ms, bool):
                with self._lock:
                    backend_busy = bool(self._active_backend_responses or any(self._pending_calls.values()))
                    if not self._pending_request:
                        if not backend_busy and self._active_live_request:
                            self._retire_live_request_locked(self._active_live_request)
                            self._active_live_request = ""
                            retired_live_output = True
                        request_id = uuid.uuid4().hex
                        self._pending_spoken_request = (request_id, start_ms)
                        self._request_step_refs[request_id] = new_step_ref()
                        end_ms = event.get("end_ms")
                        matches = [d for d, offset in self._unmatched_delegation_offsets.items()
                                   if isinstance(end_ms, int) and not isinstance(end_ms, bool)
                                   and start_ms <= offset <= end_ms and d not in self._delegation_response]
                        if len(matches) == 1:
                            delegation = matches[0]
                            self._delegation_turn.pop(delegation, None)
                            self._delegation_request.pop(delegation, None)
                            self._claim_delegation(delegation, offset_ms=self._unmatched_delegation_offsets.pop(delegation))
            if retired_live_output:
                self.said.clear()
            return [{"type": "input_audio_buffer.speech_started"}] if fresh or self._new_user_burst() else []
        if et == "session.output_transcript.delta":
            request_id, stale = self._live_output_request(event)
            if stale:
                return []
            if not self.said.pending():
                self.heard.flush()  # a new reply closes the user's utterance; mid-reply deltas do not
            with self._lock:
                self._pending_spoken_request = None
            self.said.add(str(event.get("delta") or ""), context=request_id or None)
            output = {"type": "response.output_text.delta",
                      "response_id": str(event.get("response_id") or
                                           f"live_{event.get('client_event_id') or request_id}"),
                      "delta": event.get("delta") or ""}
            if request_id:
                output["response"] = {"id": output["response_id"],
                                      "metadata": {"voice_cua_request_id": request_id}}
            return [output]
        if et in {"session.usage.updated", "session.closed"}:
            usage = event.get("usage") or {}
            seconds = usage.get("seconds") if isinstance(usage, dict) else None
            if isinstance(seconds, (int, float)) and not isinstance(seconds, bool):
                self.voice_seconds = int(seconds)
            log_event("live_usage", live_model=self.model, voice_seconds=self.voice_seconds,
                      final=et == "session.closed", reason=str(event.get("reason") or "") or None)
            live_usage: dict[str, Any] = {"usage": dict(usage) if isinstance(usage, dict) else {}}
            if isinstance(self.voice_seconds, int) and not isinstance(self.voice_seconds, bool):
                live_usage["usage"]["seconds"] = self.voice_seconds
            log_usage(live_usage, labels={"provider": self.name, "model": self.model,
                                          "live_model": self.model}, accumulate=False)
            if et == "session.closed":
                with self._lock:
                    self.closed.set()
                reason = str(event.get("reason") or "")
                if reason in {"expired", "content", "connection_lost", "remote_hangup"} and not self.restart_requested:
                    with self._lock:
                        self.restart_requested = f"live_closed_{reason}"
            return []
        if et == "session.delegation.created":
            delegation = str((event.get("delegation") or {}).get("id") or event.get("delegation_id") or "")
            offset_ms = event.get("offset_ms")
            with self._lock:
                self._last_delegation = delegation or self._last_delegation
                if delegation:
                    self._claim_delegation(delegation, offset_ms=offset_ms)
                    if delegation not in self._delegation_request and isinstance(offset_ms, int) and not isinstance(offset_ms, bool):
                        self._unmatched_delegation_offsets[delegation] = offset_ms
                        if len(self._unmatched_delegation_offsets) > 256:
                            self._unmatched_delegation_offsets.pop(next(iter(self._unmatched_delegation_offsets)))
            log_event("live_delegation", delegation_id=delegation[:64] or None,
                      target=str((event.get("delegation") or {}).get("target") or event.get("target") or ""))
            return []
        if et == "response.event":
            return self._backend_event(str(event.get("delegation_id") or ""), event.get("event") or {})
        if et == "error":
            return self._error(event)
        return []

    def _error(self, event: dict[str, Any]) -> list[dict[str, Any]]:
        """Managing sessions > Handle errors: startup vs running session, rejected commands, moderation."""
        err = event.get("error") or {}
        code = str(err.get("code") or "")
        param = str(err.get("param") or "")
        client_event_id = str(err.get("client_event_id") or "")
        with self._lock:
            started = self._ready
            forking = self._forking
        phase = "running" if started else "startup"
        log_event("realtime_error", phase=phase, code=code or None, param=param or None,
                  client_event_id=client_event_id or None, error_type=str(err.get("type") or "") or None,
                  message=str(err.get("message") or "")[:160] or None, forked=forking or None)
        if not started and forking:
            # The stored source could not be forked (storage off, ZDR, not finalized): start a
            # fresh session seeded with saved text history instead.
            with self._lock:
                self.fork_failed = True
                self.restart_requested = "live_fork_failed"
            return []
        if not started and self.store and (param == "session.store" or "store" in str(err.get("message") or "").lower()):
            # Docs: storage must be enabled for the project and is off under ZDR. Fall back to an
            # unstored session (no fork on reconnect; seeded history instead).
            with self._lock:
                self.store = False
                self.restart_requested = "live_store_unavailable"
            return []
        if started and client_event_id.startswith(("voice_instructions", "voice_mute", "voice_unmute")):
            return []  # a rejected context/mic command is logged, not surfaced as a session failure
        return [event]

    def _cancelled_backend_done(self, delegation: str, response: dict[str, Any], status: str) -> list[dict[str, Any]]:
        response_id = str(response.get("id") or "")
        with self._lock:
            cancelled = self._cancelled_backend_responses.pop(response_id, None)
            if not cancelled:
                return []
            request_id, partial, settled = cancelled
            self._active_backend_responses.discard(response_id)
            self._response_calls.discard(response_id)
            self._pending_calls.pop(delegation, None)
            self._response_text.pop(response_id, None)
        if settled:
            return []
        done = self._interrupted_backend_event(response_id, request_id, partial)["response"]
        done["status"] = response.get("status") or status
        done["usage"] = response.get("usage") or {}
        self._deescalate()
        return [{"type": "response.done", "response": done}]

    def _new_user_burst(self) -> bool:
        now = time.monotonic()
        with self._lock:
            fresh = now - getattr(self, "_last_in", 0.0) > 1.5
            self._last_in = now
        return fresh

    def _backend_event(self, delegation: str, inner: dict[str, Any]) -> list[dict[str, Any]]:
        it = inner.get("type")
        response = inner.get("response")
        response = response if isinstance(response, dict) else {}
        rid = str(response.get("id") or inner.get("response_id") or "")
        terminal = it in {"response.completed", "response.done", "response.failed", "response.incomplete"}
        with self._lock:
            if not rid:
                # Nested item/text events carry no response id: use this delegation's response.
                rid = self._delegation_response.get(delegation, "")
            cancelled_response = rid in self._cancelled_backend_responses
            if delegation in self._cancelled_backend_delegations and not cancelled_response:
                return []
            if cancelled_response:
                pass
            elif rid in self._cancelled_backend_responses:
                return []
            if it == "response.created":
                previous_response_id = self._delegation_response.get(delegation, "")
                if previous_response_id and previous_response_id != rid:
                    self._response_text.pop(previous_response_id, None)
                self._active_backend_responses.add(rid)
                self._delegation_response[delegation] = rid
        if cancelled_response:
            return self._cancelled_backend_done(delegation, response | {"id": rid},
                                                str(response.get("status") or it.split(".")[-1])
                                                if terminal else "cancelled") if terminal else []
        if it == "response.created":
            with self._lock:
                if delegation in self._cancelled_backend_delegations or rid in self._cancelled_backend_responses:
                    return []
                self._last_delegation = delegation or self._last_delegation
                if delegation not in self._delegation_turn:
                    self._claim_delegation(delegation)  # no delegation.created seen
                request_id = self._current_request(delegation)
                if rid:
                    self._remember_live_output_id_locked(request_id, "response_id", rid)
                    self._response_delegation[rid] = delegation
                    self._response_tier[rid] = (self.tier, self.backend_model())
                    if len(self._response_tier) > 256:
                        self._response_tier.pop(next(iter(self._response_tier)))
            created: dict[str, Any] = {"id": rid}
            if request_id:
                created["metadata"] = {"voice_cua_request_id": request_id}
                request_step_ref = self._request_step_refs.get(request_id)
                if request_step_ref:
                    created["metadata"]["voice_cua_request_step_ref"] = request_step_ref
            return [{"type": "response.created", "response": created}]
        if it == "response.output_text.delta":
            with self._lock:
                if delegation in self._cancelled_backend_delegations or rid in self._cancelled_backend_responses:
                    return []
                self._response_text[rid] = (self._response_text.get(rid, "")
                                            + str(inner.get("delta") or ""))[:4000]
            return []
        if it == "response.output_text.done":
            with self._lock:
                if delegation in self._cancelled_backend_delegations or rid in self._cancelled_backend_responses:
                    return []
                self._remember_live_output_id_locked(self._current_request(delegation), "response_id", rid)
                self._response_text[rid] = str(inner.get("text") or "")[:4000]
            return []
        if it == "response.output_item.done":
            item = inner.get("item") or {}
            with self._lock:
                if delegation in self._cancelled_backend_delegations or rid in self._cancelled_backend_responses:
                    return []
                request_id = self._current_request(delegation)
                self._remember_live_output_id_locked(request_id, "response_id", rid)
                self._remember_live_output_id_locked(request_id, "item_id", str(item.get("id") or ""))
            if item.get("type") == "message":
                text = " ".join(str(c.get("text") or "") for c in item.get("content") or []
                                if isinstance(c, dict) and c.get("type") == "output_text").strip()
                if text:
                    with self._lock:
                        self._response_text[rid] = text[:4000]
                return []
            if item.get("type") != "function_call":
                return []
            call_id = str(item.get("call_id") or "")
            with self._lock:
                if call_id in self._call_delegation:
                    return []
                self._response_calls.add(rid)
                self._call_delegation[call_id] = delegation
                self._pending_calls.setdefault(delegation, set()).add(call_id)
            if item.get("name") == ESCALATE_TOOL:
                self._answer_escalation(delegation, call_id)
                return []
            return [{"type": "response.output_item.done", "response_id": rid, "item": item}]
        if it in {"response.completed", "response.done", "response.failed", "response.incomplete"}:
            with self._lock:
                if delegation in self._cancelled_backend_delegations or rid in self._cancelled_backend_responses:
                    return []
                self._active_backend_responses.discard(rid)
                outstanding = bool(self._pending_calls.get(delegation))
                had_calls = rid in self._response_calls
                self._response_calls.discard(rid)
                if not had_calls and not outstanding:
                    self._pending_spoken_update = ""  # no continuation: do not leak speech into a later task
                text = self._response_text.get(rid, "")
                if not had_calls and not outstanding:
                    self._response_text.pop(rid, None)
                request_id = self._current_request(delegation)
                self._remember_live_output_id_locked(request_id, "response_id", rid)
                stale = bool(text) and not had_calls and not request_id and bool(
                    self._delegation_request.get(delegation))
                if not had_calls and not outstanding and request_id and request_id == self._spoken_turn_request:
                    if self._turn_request == request_id:
                        self._turn_request = ""
                    self._spoken_turn_request = ""
            if stale:
                log_event("live_stale_turn_output", delegation_id=delegation[:64] or None,
                          chars=len(text))
            if not had_calls and not outstanding:
                # Delegation finished: the next task starts on Bulk again.
                self._deescalate()
            # Lifecycle snapshots arrive with output: []; rebuild what the loop needs.
            output: list[dict[str, Any]] = []
            if had_calls:
                output.append({"type": "function_call"})
            elif text:
                output.append({"type": "message", "content": [{"type": "output_text", "text": text}]})
            usage = response.get("usage") or {}
            if not had_calls and not outstanding and isinstance(usage, dict):
                used = int(usage.get("input_tokens") or 0)
                if used >= LIVE_CONTEXT_ROTATE_TOKENS and not self.rotate_requested:
                    self.rotate_requested = True
                    log_event("live_context_rotate_due", input_tokens=used)
            done: dict[str, Any] = {"id": rid, "status": response.get("status") or it.split(".")[-1],
                                    "usage": usage, "output": output}
            if request_id:
                done["metadata"] = {"voice_cua_request_id": request_id}
            return [{"type": "response.done", "response": done}]
        return []

    def _claim_delegation(self, delegation: str, *, offset_ms: Any = None) -> None:
        """Bind a new delegation to the turn current at its creation (caller holds the lock)."""
        if delegation in self._delegation_turn:
            return
        self._pending_spoken_update = ""  # a new delegation already carries the newer conversation
        request_id = ""
        if (self._pending_spoken_request and isinstance(offset_ms, int)
                and not isinstance(offset_ms, bool)
                and offset_ms >= self._pending_spoken_request[1]):
            self._previous_live_request = (self._turn_request or self._active_live_request
                                           or self._last_live_output_request)
            request_id, _ = self._pending_spoken_request
            self._pending_spoken_request = None
            self._turn_seq += 1
            self._turn_request = request_id
            self._spoken_turn_request = request_id
            self._pending_request = request_id
        else:
            # A delegation before a pending transcript's timeline belongs to the current
            # turn (often a tool continuation); typed turns wait here until claimed.
            request_id = self._pending_request or self._turn_request
        self._delegation_turn[delegation] = self._turn_seq
        if request_id:
            self._delegation_request[delegation] = request_id
            self._pending_request = ""
        if len(self._delegation_turn) > 256:
            old = next(iter(self._delegation_turn))
            self._delegation_turn.pop(old, None)
            self._delegation_request.pop(old, None)

    def _current_request(self, delegation: str) -> str:
        """The request id this delegation answers, or "" when it belongs to an older turn."""
        if self._delegation_turn.get(delegation) != self._turn_seq:
            return ""
        return self._delegation_request.get(delegation, "")

    def _answer_escalation(self, delegation: str, call_id: str) -> None:
        events = self._escalate(delegation, reason="backend_requested")
        with self._lock:
            self._pending_calls.get(delegation, set()).discard(call_id)
        for ev in events + [
            {"type": "response.item.create", "item": {"type": "function_call_output", "call_id": call_id,
                                                      "output": json.dumps({"ok": True, "tier": "intelligence"})}},
            {"type": "response.create"},
        ]:
            self._send_raw(ev)


def make_provider(model: str, settings: dict[str, str] | None = None) -> VoiceProvider:
    settings = settings or {}
    kind = provider_for(model)
    if kind == "xai":
        return XAIProvider(model)
    from voice_cua.voice_settings import live_voice

    return LiveProvider(
        LIVE_MODEL,
        bulk=os.environ.get("VOICE_CUA_LIVE_BULK_MODEL") or settings.get("live_bulk_model"),
        intelligence=os.environ.get("VOICE_CUA_LIVE_INTELLIGENCE_MODEL") or settings.get("live_intelligence_model"),
        voice=os.environ.get("VOICE_CUA_LIVE_VOICE") or live_voice(settings.get("live_voice")),
        store=str(settings.get("live_store", "true")).lower() not in {"0", "false", "no", "off"},
    )
