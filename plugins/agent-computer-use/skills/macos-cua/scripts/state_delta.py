#!/usr/bin/env python3
"""Render the small, action-local part of two AX markdown snapshots."""

from __future__ import annotations

from difflib import SequenceMatcher
import json
import re
from typing import Any


_NODE = re.compile(r"^(?P<indent>\s*)\[(?P<index>\d+)\]\s+(?P<body>\S.*?)(?:\s+\{[-\d.]+,[-\d.]+\s+[-\d.]+x[-\d.]+\})?$", re.DOTALL)
_WINDOW = re.compile(r'^Window:\s+"(?P<title>.*)"$')
_GEOMETRY = re.compile(r"\s+\{[-\d.]+,[-\d.]+\s+[-\d.]+x[-\d.]+\}$")


def _parse(text: str) -> tuple[str | None, list[tuple[str, str]]] | None:
    if not text.strip():
        return None
    lines = text.splitlines()
    window = None
    if lines and (match := _WINDOW.fullmatch(lines[0])):
        window = match.group("title")
        lines = lines[1:]
    if not lines:
        return None
    records: list[str] = []
    for line in lines:
        if _NODE.fullmatch(line):
            # A node-shaped continuation inside an open value is ambiguous.
            if records and not _valid_record(records[-1]):
                return None
            records.append(line)
        elif records and ' value="' in records[-1]:
            # Non-node lines continue the current value, including values that
            # contain quotes and therefore look closed on an intermediate line.
            # Node-shaped continuations stay fail-closed above.
            records[-1] += "\n" + line
        else:
            return None
    nodes: list[tuple[str, str]] = []
    for record in records:
        match = _NODE.fullmatch(record)
        if not match or not _valid_record(record):
            return None
        semantic = match.group("indent") + match.group("body")
        nodes.append((record, _GEOMETRY.sub("", semantic)))
    return window, nodes


def _valid_record(record: str) -> bool:
    body = _GEOMETRY.sub("", record)
    if ' value="' in body:
        prefix, _, value = body.partition(' value="')
        return (prefix.count('"') % 2 == 0
                and (value.endswith('"') or value.endswith('" [pressable]')))
    return "\n" not in body and body.count('"') % 2 == 0


def _text_value(semantic: str) -> tuple[str, str, str] | None:
    prefix, separator, remainder = semantic.partition(' value="')
    if not separator or not re.fullmatch(r'\s*AX(?:TextArea|TextField|SearchField)(?: "[^"\n]*")?', prefix):
        return None
    suffix = ' [pressable]' if remainder.endswith('" [pressable]') else ''
    return prefix, remainder[:-(len(suffix) + 1)], suffix


def _text_change(old: str, current: tuple[str, str]) -> str | None:
    previous = _text_value(old)
    updated = _text_value(current[1])
    if not previous or not updated or previous[::2] != updated[::2]:
        return None
    old_value, new_value = previous[1], updated[1]
    if max(len(old_value), len(new_value)) <= 240 and "\n" not in old_value + new_value:
        return None
    start = 0
    limit = min(len(old_value), len(new_value))
    while start < limit and old_value[start] == new_value[start]:
        start += 1
    suffix = 0
    while suffix < limit - start and old_value[-suffix - 1] == new_value[-suffix - 1]:
        suffix += 1
    old_end, new_end = len(old_value) - suffix, len(new_value) - suffix
    excerpt_start = max(0, start - 8)
    excerpt_end = min(len(new_value), excerpt_start + 24)
    excerpt = json.dumps(new_value[excerpt_start:excerpt_end], ensure_ascii=False)
    node = _NODE.fullmatch(current[0])
    return (f"~ [{node.group('index')}] {updated[0].strip()}: text changed; "
            f"new[{start}:{new_end}]; length {len(old_value)} -> {len(new_value)}; "
            f"excerpt={excerpt}")


def compact_ax_text(text: str, *, geometry: bool = False) -> str:
    """Drop trailing AX frames unless the caller asked for coordinates."""
    if geometry or not text:
        return text
    return "\n".join(_GEOMETRY.sub("", line) for line in text.splitlines())


def scroll_delta_text(
    direction: str,
    before_marker: Any = None,
    after_marker: Any = None,
) -> str:
    """Compact scroll reply. Never a full AX tree."""
    way = str(direction or "down").lower()
    parts = [f"scrolled {way}"]
    rows = _visible_rows(after_marker) or _visible_rows(before_marker)
    if rows:
        parts.append(f"visible rows {rows[0]}-{rows[1]}")
    before_value = _scroll_value(before_marker)
    after_value = _scroll_value(after_marker)
    if before_value is not None and after_value is not None:
        parts.append(f"scroll value {before_value} to {after_value}")
    elif after_value is not None:
        parts.append(f"scroll value {after_value}")
    return "; ".join(parts)


def _visible_rows(marker: Any) -> tuple[int, int] | None:
    if isinstance(marker, (list, tuple)) and marker and marker[0] == "range":
        start = int(marker[1])
        end = int(marker[2]) if len(marker) > 2 else start
        return start, end
    return None


def _scroll_value(marker: Any) -> str | None:
    if isinstance(marker, (list, tuple)) and marker and marker[0] == "bar":
        return f"{float(marker[1]):.2f}"
    if isinstance(marker, (list, tuple)) and marker and marker[0] == "range":
        return str(int(marker[1]))
    return None


def action_state_text(before: str, after: str) -> str:
    """Return an AX delta, falling back to the complete current snapshot."""
    parsed_before = _parse(before)
    parsed_after = _parse(after)
    if not parsed_before or not parsed_after:
        return after

    before_window, before_nodes = parsed_before
    after_window, after_nodes = parsed_after
    if before_window != after_window:
        return after
    if before_window is None and (before_nodes[0][1].startswith("AXWindow") or after_nodes[0][1].startswith("AXWindow")) and before_nodes[0][1] != after_nodes[0][1]:
        return after

    before_semantics = [semantic for _, semantic in before_nodes]
    after_semantics = [semantic for _, semantic in after_nodes]
    matcher = SequenceMatcher(None, before_semantics, after_semantics, autojunk=False)
    lines = ["Δ"]
    changed = False
    for tag, old_start, old_end, new_start, new_end in matcher.get_opcodes():
        if tag == "equal":
            continue
        changed = True
        if tag == "replace" and old_end - old_start == new_end - new_start == 1:
            summary = _text_change(before_semantics[old_start], after_nodes[new_start])
            if summary:
                lines.append(summary)
                continue
        if tag in {"delete", "replace"}:
            lines.extend(f"- {before_semantics[index]}" for index in range(old_start, old_end))
        if tag in {"insert", "replace"}:
            marker = "+" if tag == "insert" else "~"
            lines.extend(f"{marker} {after_nodes[index][0]}" for index in range(new_start, new_end))
    if not changed:
        return after
    delta = "\n".join(lines)
    return after if len(delta) > len(after) else delta
