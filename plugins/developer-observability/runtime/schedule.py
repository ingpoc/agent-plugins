"""Install a twice-hourly no-LLM collect LaunchAgent for the plugin (macOS)."""
from __future__ import annotations

import os
from pathlib import Path
import plistlib
import shutil
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
LABEL = "com.ingpoc.developer-observability.collect"
PLIST_NAME = f"{LABEL}.plist"


def agents_dir(home: Path | None = None) -> Path:
    return Path(home or Path.home()) / "Library/LaunchAgents"


def log_dir(home: Path | None = None) -> Path:
    return Path(home or Path.home()) / ".local/share/developer-observability/logs"


def collect_command(plugin_root: Path | None = None) -> list[str]:
    root = Path(plugin_root or ROOT)
    launcher = root / "bin/developer-observability"
    if launcher.is_file():
        return ["/bin/sh", str(launcher), "collect", "--preserve-files"]
    python = shutil.which("python3") or sys.executable
    return [python, str(root / "runtime/collector/cli.py"), "--preserve-files"]


def plist_body(plugin_root: Path | None = None, home: Path | None = None,
               hour: int | None = None, minute: int = 10) -> dict:
    home = Path(home or Path.home())
    logs = log_dir(home)
    return {
        "Label": LABEL,
        "ProgramArguments": collect_command(plugin_root),
        "StartCalendarInterval": (
            [{"Minute": int(minute)}, {"Minute": (int(minute) + 30) % 60}]
            if hour is None else {"Hour": int(hour), "Minute": int(minute)}
        ),
        "RunAtLoad": False,
        "ProcessType": "Background",
        "StandardOutPath": str(logs / "collect.log"),
        "StandardErrorPath": str(logs / "collect.log"),
        "EnvironmentVariables": {
            "HOME": str(home),
            "PATH": "/usr/bin:/bin:/usr/sbin:/sbin",
        },
    }


def write_plist(plugin_root: Path | None = None, home: Path | None = None,
                hour: int | None = None, minute: int = 10) -> Path:
    home = Path(home or Path.home())
    destination = agents_dir(home) / PLIST_NAME
    destination.parent.mkdir(parents=True, exist_ok=True)
    log_dir(home).mkdir(parents=True, exist_ok=True, mode=0o700)
    destination.write_bytes(plistlib.dumps(plist_body(plugin_root, home, hour, minute)))
    return destination


def load_agent(plist: Path, home: Path | None = None) -> None:
    """Best-effort load for the current GUI session.

    Never touches launchctl when HOME is a temp sandbox (CI leak) or when
    DEVOBS_SKIP_LAUNCHCTL=1. See launchctl_guard.may_touch_launchctl.
    """
    try:
        from launchctl_guard import may_touch_launchctl
    except ImportError:
        sys.path.insert(0, str(Path(__file__).resolve().parent))
        from launchctl_guard import may_touch_launchctl
    if not may_touch_launchctl(home):
        return
    if not shutil.which("launchctl"):
        return
    uid = os.getuid()
    domain = f"gui/{uid}"
    # bootout first so reinstall replaces a prior schedule without duplicate jobs
    subprocess.run(["launchctl", "bootout", domain, str(plist)], check=False,
                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    subprocess.run(["launchctl", "bootstrap", domain, str(plist)], check=False,
                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def install(plugin_root: Path | None = None, home: Path | None = None,
            hour: int | None = None, minute: int = 10, load: bool = True) -> Path:
    path = write_plist(plugin_root, home, hour, minute)
    if load:
        load_agent(path, home)
    return path
