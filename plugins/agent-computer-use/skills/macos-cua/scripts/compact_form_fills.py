"""Native form-plan fills for compact act (compile_cua schema)."""
from __future__ import annotations

import re
from decimal import Decimal
from typing import Any

_FIELD_ROLES = {"AXTextField", "AXTextArea", "AXComboBox"}
_VERIFY_VALUE_ROLES = _FIELD_ROLES | {"AXPopUpButton", "AXCheckBox", "AXRadioButton", "AXButton"}


def _values_equal(actual: str, expected: str) -> bool:
    def number(value: str) -> Decimal | None:
        compact = value.replace(",", "").replace("\u2009", "").replace("\u202f", "").replace(" ", "")
        if not re.fullmatch(r"[+-]?(?:\d+(?:\.\d*)?|\.\d+)", compact):
            return None
        return Decimal(compact)

    actual_number, expected_number = number(actual), number(expected)
    if actual_number is not None and expected_number is not None:
        return actual_number == expected_number
    return actual == expected


def expectation_supports_value(expect: Any) -> bool:
    if not isinstance(expect, dict):
        return False
    value = expect.get("value")
    if not isinstance(value, dict):
        return False
    return bool(str(value.get("equals") or value.get("text") or "").strip())


def expectation_value_needle(expect: Any) -> str:
    """Legacy: plain equals string for callers that still scan tree text."""
    if not isinstance(expect, dict) or not isinstance(expect.get("value"), dict):
        return ""
    return str(expect["value"].get("equals") or expect["value"].get("text") or "")


def expectation_value_field_matches(expect: Any, after_state: Any) -> bool:
    """Resolve expect.value.label uniquely in after_state and compare value exactly."""
    if not isinstance(expect, dict) or not isinstance(expect.get("value"), dict):
        return False
    spec = expect["value"]
    label = str(spec.get("label") or "").strip()
    equals = str(spec.get("equals") if spec.get("equals") is not None else spec.get("text") or "")
    if not label:
        return False
    want = label.lower()
    matches = []
    for item in (after_state or {}).get("elements") or []:
        item_label = str(item.get("label") or "").strip().lower()
        role = str(item.get("role") or "")
        if item_label == want and (role in _VERIFY_VALUE_ROLES or "Text" in role) and item.get("value") is not None:
            matches.append(item)
    if len(matches) != 1:
        return False
    actual = str(matches[0].get("value") if matches[0].get("value") is not None else "")
    return _values_equal(actual, equals)


def match_set_value_indices(state: dict[str, Any], label: str) -> list[int]:
    """All field element_index values whose label matches exactly (case-insensitive)."""
    want = str(label).strip().lower()
    matches: list[int] = []
    for item in state.get("elements") or []:
        item_label = str(item.get("label") or "").strip().lower()
        role = str(item.get("role") or "")
        if item_label == want and (role in _FIELD_ROLES or "Text" in role):
            matches.append(int(item["element_index"]))
    return matches


def resolve_set_value_index(state: dict[str, Any], label: str) -> int | None:
    """Unique label → index. Ambiguous duplicates raise ValueError (Codex r9 #4)."""
    matches = match_set_value_indices(state, label)
    if len(matches) > 1:
        raise ValueError(
            f"ambiguous label {label!r}: {len(matches)} matching fields "
            f"(indices {matches}); refuse silent first-match"
        )
    if len(matches) == 1:
        return matches[0]
    return None


def fill_value_from_step(step: dict[str, Any]):
    if step.get("value") is not None:
        return step.get("value")
    return step.get("text")


def observed_window_id(state: Any) -> int | None:
    """Window the snapshot actually walked. 0 and missing mean unpinned."""
    if not isinstance(state, dict):
        return None
    raw = state.get("windowId")
    if raw is None:
        raw = state.get("window_id")
    try:
        wid = int(raw)
    except (TypeError, ValueError):
        return None
    return wid or None



def compile_set_value_step(
    step: dict[str, Any],
    *,
    elements_state: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Compile set_value for native plans. Always emits element_index or compile_error.

    CUAService rejects label-only set_value; resolve label→index before execute_plan.
    """
    fill_value = fill_value_from_step(step)
    if fill_value is None:
        raise ValueError("compile_set_value_step requires a fill value")
    element = step.get("element")
    idx = int(element) if element is not None else None
    if idx is None and step.get("label"):
        try:
            idx = resolve_set_value_index(elements_state or {}, str(step["label"]))
        except ValueError as exc:
            return {
                "method": "set_value",
                "params": {"value": str(fill_value)},
                "compile_error": f"set_value: {exc}",
            }
    if idx is None:
        err = (
            f"set_value: field not found: {step.get('label')}"
            if step.get("label")
            else "set_value needs label or element"
        )
        return {
            "method": "set_value",
            "params": {"value": str(fill_value)},
            "compile_error": err,
        }
    # A caller-supplied element passes through unchanged; only a label-resolved index is ours.
    params: dict[str, Any] = {"element_index": element if element is not None else idx, "value": fill_value}
    wid = observed_window_id(elements_state)
    if wid is not None:
        params["windowId"] = wid
    return {"method": "set_value", "params": params}


def steps_need_label_state(steps: list) -> bool:
    return any(
        isinstance(s, dict)
        and str(s.get("action") or "").lower() == "set_value"
        and fill_value_from_step(s) is not None
        and s.get("element") is None
        and s.get("label")
        for s in steps
    )


def is_label_fill_step(step: dict[str, Any]) -> bool:
    return (
        str(step.get("action") or "").lower() == "set_value"
        and fill_value_from_step(step) is not None
        and step.get("element") is None
        and bool(step.get("label"))
    )


def step_mutates_layout(step: dict[str, Any]) -> bool:
    """True when the step can retarget later label→index mappings."""
    # wait, focus, and fills can show, hide, or reorder fields (Codex r11).
    if step.get("wait") is not None:
        return True
    action = str(step.get("action") or step.get("op") or "").lower()
    if action in {"focus", "raise", "activate", "set_checked", "clear"}:
        return True
    if step.get("key") is not None:
        return True
    if step.get("label") is not None or step.get("element") is not None:
        return True
    if step.get("text") is not None:  # type_text / free typing
        return True
    if action in {"open", "reveal", "scroll", "drag", "select_text"}:
        return True
    if step.get("x") is not None and step.get("y") is not None:
        return True
    if step.get("path") is not None or step.get("url") is not None:
        return True
    return False


def plan_must_be_sequential(steps: list) -> bool:
    """execute_plan cannot re-resolve labels or toggle a checkbox by boolean.

    Scroll runs the verified ladder in the MCP process, not the service plan.
    """
    if any(
        isinstance(step, dict)
        and "scroll" in (str(step.get("op") or "").lower(), str(step.get("action") or "").lower())
        for step in steps
    ):
        return True
    if any(
        isinstance(step, dict) and str(step.get("action") or "").lower() == "set_checked"
        for step in steps
    ):
        return True
    return steps_need_label_state(steps) and label_fill_follows_mutation(steps)


_CHECK_ROLES = {"AXCheckBox", "AXRadioButton"}


def _checkbox_bool(raw: Any) -> bool | None:
    if isinstance(raw, bool):
        return raw
    if raw in (1, "1", "true", "True"):
        return True
    if raw in (0, "0", "false", "False"):
        return False
    return None


def checkbox_click_decision(state: dict[str, Any], label: str, checked: bool) -> dict[str, Any]:
    """Click only when the unique checkbox's readable value differs."""
    want = str(label).strip().lower()
    matches = [
        item for item in (state.get("elements") or [])
        if str(item.get("label") or "").strip().lower() == want
        and str(item.get("role") or "") in _CHECK_ROLES
    ]
    if len(matches) != 1:
        err = (
            f"ambiguous checkbox {label!r}: {len(matches)} matches"
            if len(matches) > 1
            else f"checkbox not found: {label}"
        )
        return {"ok": False, "error": err}
    current = _checkbox_bool(matches[0].get("value"))
    if current is None:
        return {"ok": False, "error": f"checkbox value unreadable: {label}"}
    return {
        "ok": True,
        "click": current != checked,
        "element_index": int(matches[0]["element_index"]),
        "window_id": observed_window_id(state),
    }


def dispatch_labeled_set_value(client, app, step, element, fill_value, state_fn):
    """Resolve a label against the snapshot just taken and pin that window."""
    idx = int(element) if element is not None else None
    state = None
    if idx is None and step.get("label"):
        state = state_fn()
        try:
            idx = resolve_set_value_index(state, str(step["label"]))
        except ValueError as exc:
            return {"ok": False, "error": f"set_value: {exc}", "method": "set_value"}
    if idx is None:
        err = (
            f"set_value: field not found: {step.get('label')}"
            if step.get("label")
            else "set_value needs label or element"
        )
        return {"ok": False, "error": err, "method": "set_value"}
    wid = observed_window_id(state)
    if wid is None:
        return client.set_value(app, idx, str(fill_value))
    return client.set_value(app, idx, str(fill_value), window_id=wid)


def dispatch_set_checked(client, app, step, state_fn):
    """Honor the boolean: noop when already set, click when it differs, else fail."""
    checked = step.get("checked")
    if not isinstance(checked, bool):
        return {"ok": False, "error": "set_checked requires boolean checked", "method": "set_checked"}
    if not step.get("label"):
        return {"ok": False, "error": "set_checked needs label", "method": "set_checked"}
    label = str(step["label"])
    decision = checkbox_click_decision(state_fn(), label, checked)
    if decision.get("ok") is not True:
        return {"ok": False, "error": decision.get("error"), "method": "set_checked"}
    if not decision["click"]:
        return {"ok": True, "method": "set_checked", "checked": checked, "changed": False}
    kwargs: dict[str, Any] = {"element_index": decision["element_index"]}
    if decision.get("window_id") is not None:
        kwargs["window_id"] = decision["window_id"]
    result = client.click(app, **kwargs)
    if not isinstance(result, dict) or result.get("ok") is not True:
        return {
            "ok": False,
            "error": (result.get("error") if isinstance(result, dict) else None)
            or "set_checked click failed",
            "method": "set_checked",
        }
    # Post-click readback: radio/checkbox may ignore the click (Codex r11
    # confirm major 4). Refuse unless the observed value matches `checked`.
    after = checkbox_click_decision(state_fn(), label, checked)
    if after.get("ok") is not True:
        return {
            "ok": False,
            "error": after.get("error") or "set_checked readback failed",
            "method": "set_checked",
            "checked": checked,
        }
    if after["click"]:
        return {
            "ok": False,
            "error": "set_checked readback mismatch",
            "method": "set_checked",
            "checked": checked,
            "hint": "control still not at the requested boolean after click",
        }
    return {**result, "checked": checked, "changed": True, "readback": "matched"}


def label_fill_follows_mutation(steps: list) -> bool:
    """True when a label fill is preceded by a layout-mutating step (Codex r9 #3)."""
    seen_mut = False
    for step in steps:
        if not isinstance(step, dict):
            continue
        if is_label_fill_step(step) and seen_mut:
            return True
        if step_mutates_layout(step):
            seen_mut = True
    return False



def plan_newline_refusal(steps: list) -> dict[str, Any] | None:
    from runtime_accessibility import newline_refusal

    for index, step in enumerate(steps):
        if not isinstance(step, dict) or step.get("text") is None:
            continue
        refused = newline_refusal(step["text"] if isinstance(step["text"], str) else "", step.get("allow_newline") is True)
        if refused is None:
            continue
        probes = [step]
        # Sequential dispatch still types text when only action=focus/raise/activate.
        if not step.get("op") and str(step.get("action") or "").lower() in {
            "focus", "raise", "activate",
        }:
            probes.append({**step, "action": ""})
        for probe in probes:
            try:
                typed = compile_native_step(probe).get("method") == "type_text"
            except (KeyError, TypeError, ValueError):
                continue  # Preserve the compiler's existing error for malformed steps.
            if typed:
                return {
                    **refused,
                    "verified": False,
                    "dispatched": False,
                    "completion": "unverified",
                    "error_type": refused["error_code"],
                    "failure": {"completed_steps": 0, "failed_step": index + 1},  # 1-based, as elsewhere
                }
    return None


def compile_error_payload(err: str, expect: Any) -> dict[str, Any]:
    return {
        "ok": False, "verified": False, "dispatched": False,
        "completion": "unverified", "error": err, "method": "set_value",
        "results": [{"ok": False, "error": err, "method": "set_value"}],
        "expect": expect,
    }


def has_ui_effect(arguments: dict[str, Any]) -> bool:
    keys = (
        "label", "element", "action", "op", "text", "key", "x", "y",
        "path", "url", "direction", "from_x", "from_y", "to_x", "to_y",
    )
    steps = arguments.get("steps")
    candidates = steps if isinstance(steps, list) and steps else [arguments]
    return any(
        isinstance(step, dict)
        and any(step.get(key) is not None for key in keys)
        and str(step.get("op") or step.get("action") or "").lower()
        not in {"focus", "raise", "activate"}
        for step in candidates
    )


def is_app_open_step(step: Any) -> bool:
    """op=open naming only the app (no path/url): launch it or show its window."""
    if not isinstance(step, dict):
        return False
    op = str(step.get("op") or step.get("action") or "").lower()
    return op == "open" and step.get("path") is None and step.get("url") is None


NEW_DOCUMENT_KEYS = {"cmd+n", "command+n", "cmd+t", "command+t"}


def new_document_split(arguments: dict[str, Any]) -> tuple[list[dict[str, Any]], list[dict[str, Any]]] | None:
    """(steps through the first cmd+n/cmd+t, remaining steps) when something follows it."""
    steps = arguments.get("steps")
    if not isinstance(steps, list):
        return None
    for index, step in enumerate(steps):
        key = str(step.get("key") or "").lower().replace(" ", "") if isinstance(step, dict) else ""
        if key in NEW_DOCUMENT_KEYS and index + 1 < len(steps):
            return steps[: index + 1], steps[index + 1:]
    return None




def compile_native_step(step: dict[str, Any], *, after_new_document: bool = False,
                 elements_state: dict[str, Any] | None = None) -> dict[str, Any]:
    if step.get("wait") is not None:
        return {"method": "wait", "params": {"seconds": step["wait"]}}
    op = str(step.get("op") or "").lower()
    action = str(step.get("action") or "")
    if not op and action.lower() in {
        "open", "reveal", "scroll", "drag", "select_text", "focus", "raise", "activate",
    }:
        op = action.lower()
    if op in {"open", "reveal"}:
        params = {
            key: step[key] for key in ("path", "url") if step.get(key) is not None
        }
        if op == "reveal":
            params["reveal"] = True
        return {"method": "open_item", "params": params}
    if op in {"focus", "raise", "activate"}:
        return {"method": "get_app_state", "params": {"raiseForInput": True}}
    if op == "scroll":
        params = {
            "direction": "down" if step.get("direction") is None else step["direction"],
            "pages": 1 if step.get("pages") is None else step["pages"],
        }
        if step.get("element") is not None:
            params["element_index"] = step["element"]
        return {"method": "scroll", "params": params}
    if op == "drag":
        return {
            "method": "drag",
            "params": {
                key: step.get(key)
                for key in ("from_x", "from_y", "to_x", "to_y")
            },
        }
    if op == "select_text":
        params = {
            "element_index": step.get("element"),
            "text": "" if step.get("text") is None else step["text"],
        }
        params.update({
            key: step[key]
            for key in ("prefix", "suffix", "selection_type")
            if step.get(key) is not None
        })
        return {"method": "select_text", "params": params}
    if step.get("key"):
        return {"method": "press_key", "params": {"key": step["key"]}}
    element = step.get("element")
    action_l = str(action or "").lower()
    fill_value = fill_value_from_step(step)
    if action_l == "set_value" and fill_value is not None:
        return compile_set_value_step(step, elements_state=elements_state)
    if step.get("text") is not None and element is not None and not step.get("label"):
        return {
            "method": "set_value",
            "params": {"element_index": element, "value": step["text"]},
        }
    if step.get("text") is not None and not step.get("label"):
        return {
            "method": "type_text",
            "params": {
                "text": step["text"],
                "after_new_document": after_new_document,
            },
        }
    if action and element is not None and action_l not in {"click", "set_value", "type"}:
        return {
            "method": "perform_secondary_action",
            "params": {"element_index": element, "action": step.get("action")},
        }
    params: dict[str, Any] = {}
    if step.get("label"):
        params["label"] = step["label"]
    if element is not None:
        params["element_index"] = element
    # Fail closed: never attach coordinate fallback alongside a label target.
    if not step.get("label") and step.get("x") is not None and step.get("y") is not None:
        params.update({"x": step["x"], "y": step["y"]})
    return {"method": "click", "params": params}

