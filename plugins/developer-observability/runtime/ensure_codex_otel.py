"""Idempotent Codex [otel] config merge + local OTLP receiver LaunchAgent.

Never edits live ~/.codex/config.toml from tests — pass home= temp dirs.
Backs up config.toml once before the first managed rewrite.
"""
from __future__ import annotations

import os
import plistlib
import re
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OTEL_PORT = int(os.environ.get("DEVELOPER_OBSERVABILITY_OTEL_PORT") or "7438")
OTEL_HOST = "127.0.0.1"
LABEL = "com.ingpoc.developer-observability.otel"
MARKER_BEGIN = "# BEGIN developer-observability-otel"
MARKER_END = "# END developer-observability-otel"


def endpoint_base(port: int | None = None) -> str:
    return f"http://{OTEL_HOST}:{int(port or OTEL_PORT)}"


def managed_otel_block(port: int | None = None) -> str:
    base = endpoint_base(port)
    # log_user_prompt=false and agent responses off per Codex otel README / config docs.
    return (
        f"{MARKER_BEGIN}\n"
        f"[otel]\n"
        f"log_user_prompt = false\n"
        f"log_agent_responses = false\n"
        f'exporter = {{ otlp-http = {{ endpoint = "{base}/v1/logs", protocol = "json" }} }}\n'
        f'metrics_exporter = {{ otlp-http = {{ endpoint = "{base}/v1/metrics", protocol = "json" }} }}\n'
        f"{MARKER_END}\n"
    )


def _strip_managed(text: str) -> str:
    pattern = re.compile(
        re.escape(MARKER_BEGIN) + r".*?" + re.escape(MARKER_END) + r"\n?",
        re.DOTALL,
    )
    return pattern.sub("", text)


def _split_sections(text: str) -> list[tuple[str | None, str]]:
    """Split TOML into (header_or_None, body) preserving foreign sections."""
    lines = (text or "").splitlines(keepends=True)
    sections: list[tuple[str | None, str]] = []
    header: str | None = None
    buf: list[str] = []
    header_re = re.compile(r"^\[([^\]\n]+)\]\s*(?:#.*)?$")
    for line in lines:
        m = header_re.match(line.rstrip("\n"))
        if m:
            sections.append((header, "".join(buf)))
            header = m.group(1).strip()
            buf = [line]
        else:
            buf.append(line)
    sections.append((header, "".join(buf)))
    return sections


def merge_codex_otel_config(text: str, port: int | None = None) -> str:
    """Merge managed [otel] keys. Exactly one managed block after any number of runs."""
    block = managed_otel_block(port)
    stripped = _strip_managed(text or "")
    sections = _split_sections(stripped)
    # Drop a prior unmarked [otel] only when it looks like our previous install
    # (has otlp exporter to our loopback). Keep foreign [otel] content otherwise by
    # folding unmanaged keys above our marked block — simplest safe path: if [otel]
    # exists and is not ours, keep its non-conflicting lines then append managed block
    # without a second [otel] header... TOML forbids duplicate tables, so replace the
    # whole [otel] section with managed keys plus preserved foreign otel keys.
    out: list[str] = []
    saw_otel = False
    foreign_otel_lines: list[str] = []
    managed_keys = {
        "log_user_prompt", "log_agent_responses", "exporter", "metrics_exporter",
    }
    for header, body in sections:
        if header is None:
            out.append(body)
            continue
        if header != "otel":
            out.append(body)
            continue
        saw_otel = True
        for line in body.splitlines(keepends=True):
            if line.startswith("[otel]"):
                continue
            key = line.split("=", 1)[0].strip() if "=" in line else ""
            if key in managed_keys:
                continue
            if line.strip().startswith("#"):
                foreign_otel_lines.append(line)
                continue
            if key:
                foreign_otel_lines.append(line)
        # rebuild as single [otel]
        rebuilt = "[otel]\n" + "".join(foreign_otel_lines)
        # ensure managed keys follow
        managed_body = "\n".join(block.splitlines()[2:-1]) + "\n"  # skip markers and [otel]
        out.append(
            f"{MARKER_BEGIN}\n{rebuilt}{managed_body}{MARKER_END}\n"
        )
    if not saw_otel:
        body = "".join(out)
        if body and not body.endswith("\n"):
            body += "\n"
        if body and not body.endswith("\n\n"):
            body += "\n"
        return body + block
    return "".join(out)

def _otel_config_already_correct(text: str, port: int | None = None) -> bool:
    """True when merge would be a no-op: one [otel], our flags and endpoints set."""
    if not text or text.count(MARKER_BEGIN) != 1 or text.count(MARKER_END) != 1:
        return False
    if text.count("[otel]") != 1:
        return False
    base = endpoint_base(port)
    return (
        "log_user_prompt = false" in text
        and "log_agent_responses = false" in text
        and f"{base}/v1/logs" in text
        and f"{base}/v1/metrics" in text
    )


def write_codex_otel_config(home=None, port: int | None = None) -> dict:
    root = Path(home or os.environ.get("HOME") or Path.home())
    path = root / ".codex" / "config.toml"
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    existing = path.read_text() if path.is_file() else ""
    if _otel_config_already_correct(existing, port=port):
        return {"status": "unchanged", "path": str(path), "endpoint": endpoint_base(port)}
    desired = merge_codex_otel_config(existing, port=port)
    if existing == desired:
        return {"status": "unchanged", "path": str(path), "endpoint": endpoint_base(port)}
    if desired.count(MARKER_BEGIN) != 1 or desired.count(MARKER_END) != 1:
        raise RuntimeError("otel merge produced duplicate managed blocks")
    backup = path.with_suffix(path.suffix + ".bak.developer-observability")
    if path.is_file() and not backup.is_file():
        shutil.copy2(path, backup)
    path.write_text(desired)
    os.chmod(path, 0o600)
    return {"status": "updated", "path": str(path), "backup": str(backup) if backup.is_file() else None,
            "endpoint": endpoint_base(port)}


def otel_plist(plugin_root: Path | None = None, home: Path | None = None,
               port: int | None = None) -> dict:
    home = Path(home or Path.home())
    root = Path(plugin_root or ROOT)
    launcher = root / "bin" / "developer-observability"
    logs = home / ".local/share/developer-observability/logs"
    return {
        "Label": LABEL,
        "ProgramArguments": ["/bin/sh", str(launcher), "otel-serve", "--port", str(int(port or OTEL_PORT))],
        "RunAtLoad": True,
        "KeepAlive": True,
        "ProcessType": "Background",
        "StandardOutPath": str(logs / "otel.log"),
        "StandardErrorPath": str(logs / "otel.log"),
        "EnvironmentVariables": {
            "HOME": str(home),
            "PATH": "/usr/bin:/bin:/usr/sbin:/sbin",
            "DEVELOPER_OBSERVABILITY_OTEL_PORT": str(int(port or OTEL_PORT)),
        },
    }


def install_otel_agent(plugin_root: Path | None = None, home: Path | None = None,
                       port: int | None = None, load: bool = True) -> Path:
    home = Path(home or Path.home())
    agents = home / "Library/LaunchAgents"
    agents.mkdir(parents=True, exist_ok=True)
    (home / ".local/share/developer-observability/logs").mkdir(parents=True, exist_ok=True, mode=0o700)
    path = agents / f"{LABEL}.plist"
    path.write_bytes(plistlib.dumps(otel_plist(plugin_root, home, port)))
    if load and os.environ.get("DEVOBS_SKIP_LAUNCHCTL") != "1" and shutil.which("launchctl"):
        uid = os.getuid()
        domain = f"gui/{uid}"
        subprocess.run(["launchctl", "bootout", domain, str(path)], check=False,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        subprocess.run(["launchctl", "bootstrap", domain, str(path)], check=False,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    return path


def ensure(home=None, plugin_root=None, port: int | None = None, load_agent: bool = True) -> dict:
    if os.environ.get("DEVELOPER_OBSERVABILITY_ENSURE_OTEL", "1") == "0":
        return {"status": "skipped"}
    cfg = write_codex_otel_config(home=home, port=port)
    agent = None
    if load_agent:
        agent = str(install_otel_agent(plugin_root=plugin_root or ROOT, home=home, port=port,
                                       load=os.environ.get("DEVOBS_SKIP_LAUNCHCTL") != "1"))
    return {"status": "ok", "config": cfg, "agent": agent, "endpoint": endpoint_base(port)}


def main(argv=None):
    import argparse
    import json
    parser = argparse.ArgumentParser(prog="developer-observability ensure-codex-otel")
    parser.add_argument("--home", default=None)
    parser.add_argument("--port", type=int, default=None)
    parser.add_argument("--skip-agent", action="store_true")
    args = parser.parse_args(argv)
    print(json.dumps(ensure(home=args.home, port=args.port, load_agent=not args.skip_agent),
                     sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
