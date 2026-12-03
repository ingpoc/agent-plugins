"""Build a review brief from stored lane state. A re-review is only the delta."""
import json
from pathlib import Path

EXCERPT_CHARS = 240
FINDING_FIELDS = ("id", "title", "summary", "impact", "done_when", "recommendation", "observed")
VERDICT_PHASES = {"review", "plan_review"}


def token_count(text):
    """Count tokens with cl100k when tiktoken is installed, otherwise chars/4."""
    try:
        import tiktoken
        encoding = tiktoken.get_encoding("cl100k_base")
    except Exception:
        return max(1, (len(text) + 3) // 4) if text else 0, "approx-chars-div-4"
    return len(encoding.encode(text)), "cl100k_base"


def _jobs(group):
    codex = group.get("codex") if isinstance(group.get("codex"), dict) else {}
    history = [job for job in (codex.get("jobs") or []) if isinstance(job, dict)]
    current = codex.get("job") if isinstance(codex.get("job"), dict) else None
    if current and all(job.get("id") != current.get("id") for job in history):
        history.append(current)
    return sorted(history, key=lambda job: job.get("started_at") or job.get("finished_at") or "")


def _is_verdict(job):
    if job.get("phase") not in VERDICT_PHASES or "exit_code" not in job:
        return False
    return bool(job.get("finished_phase_status") or job.get("must_fix") or job.get("exit_code") == 0)


def _lane(document, ids):
    if not isinstance(ids, list) or not ids or len(ids) != len(set(ids)) or any(not isinstance(item, str) for item in ids):
        raise ValueError("review brief requires unique finding ids")
    plan = (document.get("tracking") or {}).get("plan") if isinstance(document, dict) else None
    groups = plan.get("groups") if isinstance(plan, dict) else None
    if not isinstance(groups, list):
        raise ValueError("review brief requires a current plan")
    matched = [group for group in groups if isinstance(group, dict) and set(ids) & set(group.get("finding_ids") or [])]
    if len(matched) != 1:
        raise ValueError("review brief requires ids from one lane")
    group = matched[0]
    covered = set(group.get("finding_ids") or [])
    if not set(ids) <= covered:
        raise ValueError("review brief ids must belong to that lane")
    findings = [item for item in (document.get("findings") or []) if isinstance(item, dict) and item.get("id") in ids]
    if len(findings) != len(ids):
        raise ValueError("review brief ids must be stored findings")
    order = {identifier: index for index, identifier in enumerate(ids)}
    findings.sort(key=lambda item: order[item["id"]])
    return group, findings


def _full_text(findings, group):
    lines = ["Review this lane from stored state."]
    for item in findings:
        for field in FINDING_FIELDS:
            value = item.get(field)
            if isinstance(value, str) and value.strip():
                lines.append(f"{field}: {value.strip()}")
    verify = group.get("verify") if isinstance(group.get("verify"), dict) else {}
    command = verify.get("command")
    if isinstance(command, str) and command.strip():
        lines.append(f"verify: {command.strip()}")
    return "\n".join(lines)


def _read_log(path):
    if not isinstance(path, str) or not path.strip():
        return ""
    file = Path(path)
    try:
        if not file.is_file():
            return ""
        return file.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""


def _excerpt(text):
    if not isinstance(text, str):
        return ""
    collapsed = " ".join(text.split())
    return collapsed[:EXCERPT_CHARS]


def _counts(before, after):
    before_tokens, encoding = token_count(before)
    after_tokens, after_encoding = token_count(after)
    return {"before": before_tokens, "after": after_tokens, "encoding": encoding if encoding == after_encoding else encoding}


def build(document, ids):
    """Full brief on the first review. Later reviews send the delta and both token counts."""
    group, findings = _lane(document, ids)
    jobs = _jobs(group)
    verdicts = [job for job in jobs if _is_verdict(job)]
    full = _full_text(findings, group)
    if not verdicts:
        raw = json.dumps({"lane": group, "findings": findings}, sort_keys=True, ensure_ascii=False)
        return {
            "kind": "full",
            "ids": list(ids),
            "lane": group.get("id"),
            "brief": full,
            "tokens": _counts(raw, full),
        }
    verdict = verdicts[-1]
    since = verdict.get("finished_at") or verdict.get("started_at") or ""
    changed = [job for job in jobs if job.get("id") != verdict.get("id") and (job.get("finished_at") or job.get("started_at") or "") > since]
    log_paths = []
    for job in changed:
        path = job.get("output_path")
        if isinstance(path, str) and path.strip() and path not in log_paths:
            log_paths.append(path)
    excerpt = ""
    for job in reversed(changed):
        excerpt = _excerpt(job.get("first_error_line"))
        if excerpt:
            break
    if not excerpt:
        excerpt = _excerpt(verdict.get("must_fix") or (group.get("codex") or {}).get("must_fix_note"))
    changed_rows = []
    for job in changed:
        row = {"phase": job.get("phase"), "job_id": job.get("id")}
        if isinstance(job.get("commit"), str) and job["commit"].strip():
            row["commit"] = job["commit"].strip()
        if isinstance(job.get("output_path"), str) and job["output_path"].strip():
            row["log_path"] = job["output_path"]
        changed_rows.append(row)
    delta_lines = [
        f"since: {verdict.get('id')} {verdict.get('finished_phase_status') or 'verdict'} {since}",
        "log_paths: " + (", ".join(log_paths) if log_paths else "none"),
        f"failing_excerpt: {excerpt}",
    ]
    for row in changed_rows:
        delta_lines.append("changed: " + " ".join(f"{key}={value}" for key, value in row.items() if value))
    delta = "\n".join(delta_lines)
    prior = []
    for job in verdicts:
        if isinstance(job.get("must_fix"), str):
            prior.append(job["must_fix"])
    log_bodies = [_read_log(path) for path in log_paths]
    for job in verdicts:
        logged = _read_log(job.get("output_path"))
        if logged:
            log_bodies.append(logged)
    before = "\n".join([full, *prior, *log_bodies])
    payload = {
        "kind": "delta",
        "ids": list(ids),
        "lane": group.get("id"),
        "since": {"job_id": verdict.get("id"), "verdict": verdict.get("finished_phase_status"), "at": since},
        "log_paths": log_paths,
        "failing_excerpt": excerpt,
        "changed": changed_rows,
        "tokens": _counts(before, delta),
    }
    return payload
