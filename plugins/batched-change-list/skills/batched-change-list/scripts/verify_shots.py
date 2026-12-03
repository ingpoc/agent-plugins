"""Hash-compare a verification screenshot pair against a finding's done-when."""
import base64
import hashlib
import re
from datetime import datetime, timezone
from pathlib import Path

IMAGE_SUFFIXES = {".png", ".jpg", ".jpeg", ".webp", ".gif"}
IDENTICAL = "screenshot is identical to an earlier one"
UNRELATED = "screenshot does not match the finding's done-when"
PAIR = "verification screenshots require a before and after pair"
BEFORE_EARLIER = "before screenshot must match an earlier one"
FIXED_NEEDS_PAIR = "fixed recheck needs a new before and after screenshot pair"


def digest(data):
    return hashlib.sha256(data).hexdigest()


def _normalize(text):
    return re.sub(r"\s+", " ", text).strip()


def _utc_now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def _data_uri_bytes(src):
    if not isinstance(src, str) or not src.startswith("data:image/") or "," not in src:
        return None
    try:
        return base64.b64decode(src.split(",", 1)[1], validate=False)
    except (ValueError, TypeError):
        return None


def _file_bytes(src, base):
    if not isinstance(src, str) or src.startswith("data:"):
        return None
    path = Path(src)
    if path.is_absolute() or path.suffix.lower() not in IMAGE_SUFFIXES:
        return None
    if base is None:
        return None
    file = Path(base) / path
    if not file.is_file():
        return None
    return file.read_bytes()


def shot_hashes(finding, base=None):
    """SHA-256 of screenshots already stored on this finding."""
    hashes = []
    if not isinstance(finding, dict):
        return hashes
    for key in ("verification_shots", "screenshots", "evidence"):
        rows = finding.get(key)
        if not isinstance(rows, list):
            continue
        for row in rows:
            if not isinstance(row, dict):
                continue
            recorded = row.get("sha256")
            if isinstance(recorded, str) and re.fullmatch(r"[0-9a-f]{64}", recorded):
                hashes.append(recorded)
            raw = _data_uri_bytes(row.get("src"))
            if raw:
                hashes.append(digest(raw))
                continue
            file_bytes = _file_bytes(row.get("src"), base)
            if file_bytes:
                hashes.append(digest(file_bytes))
    return hashes


def has_prior_screenshot(finding, base=None):
    return bool(shot_hashes(finding, base))


def _load_spec(spec, base):
    if isinstance(spec, (bytes, bytearray)):
        data = bytes(spec)
        if not data:
            raise ValueError("screenshot is empty")
        return data
    if isinstance(spec, dict):
        if isinstance(spec.get("base64"), str):
            try:
                data = base64.b64decode(spec["base64"], validate=False)
            except (ValueError, TypeError) as error:
                raise ValueError("screenshot base64 is invalid") from error
            if not data:
                raise ValueError("screenshot is empty")
            return data
        if isinstance(spec.get("path"), str):
            spec = spec["path"]
        else:
            raise ValueError(PAIR)
    if not isinstance(spec, str) or not spec.strip():
        raise ValueError(PAIR)
    path = Path(spec)
    if not path.is_absolute() and base is not None:
        path = Path(base) / path
    if path.suffix.lower() not in IMAGE_SUFFIXES:
        raise ValueError(f"screenshot must be png, jpeg, webp, or gif: {path.name}")
    if not path.is_file():
        raise ValueError(f"screenshot is missing: {path.name}")
    data = path.read_bytes()
    if not data:
        raise ValueError(f"screenshot is empty: {path.name}")
    return data


def _finding(document, finding_id):
    findings = document.get("findings") if isinstance(document, dict) else None
    if not isinstance(findings, list):
        raise ValueError("findings must be an array")
    item = next((row for row in findings if isinstance(row, dict) and row.get("id") == finding_id), None)
    if item is None:
        raise ValueError(f"finding {finding_id} was not found")
    return item


def judge(document, finding_id, screenshots, base=None):
    """Accept a before/after pair or raise. The after shot must be new and match done_when."""
    if not isinstance(screenshots, dict):
        raise ValueError(PAIR)
    if "before" not in screenshots or "after" not in screenshots:
        raise ValueError(PAIR)
    item = _finding(document, finding_id)
    done = item.get("done_when")
    if not isinstance(done, str) or not done.strip():
        raise ValueError(f"{finding_id} has no done_when to check the screenshot against")
    shows = screenshots.get("shows")
    if not isinstance(shows, str) or _normalize(shows) != _normalize(done):
        raise ValueError(UNRELATED)
    before, after = _load_spec(screenshots["before"], base), _load_spec(screenshots["after"], base)
    before_hash, after_hash = digest(before), digest(after)
    if before_hash == after_hash:
        raise ValueError(IDENTICAL)
    earlier = shot_hashes(item, base)
    if earlier and before_hash not in earlier:
        raise ValueError(BEFORE_EARLIER)
    if after_hash in earlier:
        raise ValueError(IDENTICAL)
    for other in document.get("findings") or []:
        if not isinstance(other, dict) or other.get("id") == finding_id:
            continue
        if after_hash in shot_hashes(other, base):
            raise ValueError(IDENTICAL)
    return {
        "id": finding_id,
        "done_when": done.strip(),
        "before": {"sha256": before_hash, "bytes": len(before)},
        "after": {"sha256": after_hash, "bytes": len(after)},
    }


def record(document, finding_id, screenshots, at=None, base=None):
    judged = judge(document, finding_id, screenshots, base)
    item = _finding(document, finding_id)
    stamp = at if isinstance(at, str) and at.strip() else _utc_now()
    shots = item.setdefault("verification_shots", [])
    if not isinstance(shots, list):
        raise ValueError(f"{finding_id}.verification_shots must be an array")
    shots.append({"role": "before", "sha256": judged["before"]["sha256"], "bytes": judged["before"]["bytes"], "at": stamp})
    shots.append({"role": "after", "sha256": judged["after"]["sha256"], "bytes": judged["after"]["bytes"],
                  "at": stamp, "done_when": judged["done_when"]})
    return judged


def enforce_finish(document, item, operation, base=None):
    """A passing recheck that already has a screenshot needs a new before/after pair."""
    shots = operation.get("screenshots") if isinstance(operation, dict) else None
    if operation.get("outcome") == "fixed" and has_prior_screenshot(item, base) and not shots:
        raise ValueError(FIXED_NEEDS_PAIR)
    if not shots:
        return None
    return record(document, item.get("id"), shots, at=operation.get("observed_at"), base=base)
