"""Refuse launchctl when HOME is not the real user home (CI/test leak guard).

Origin CI runs on the Mini with a real launchctl. A temp HOME still bootstraps
into gui/<uid>, so env-only skips are not enough — require HOME == passwd home
(or an explicit opt-in) before any launchctl touch.
"""
from __future__ import annotations

import os
import pwd
from pathlib import Path


def real_user_home() -> Path:
    """Login home from the passwd DB (ignores a sandboxed $HOME)."""
    override = os.environ.get("DEVOBS_REAL_HOME")
    if override:
        return Path(override).expanduser().resolve()
    return Path(pwd.getpwuid(os.getuid()).pw_dir).resolve()


def effective_home(home=None) -> Path:
    if home is not None:
        return Path(home).expanduser().resolve()
    return Path(os.environ.get("HOME") or Path.home()).expanduser().resolve()


def may_touch_launchctl(home=None) -> bool:
    """True only when HOME is the real user home (or DEVOBS_FORCE_LAUNCHCTL=1).

    DEVOBS_SKIP_LAUNCHCTL=1 always refuses. DEVOBS_ALLOW_LAUNCHCTL alone is not
    enough when HOME is a temp sandbox — that was the CI leak.
    """
    if os.environ.get("DEVOBS_SKIP_LAUNCHCTL") == "1":
        return False
    if os.environ.get("DEVOBS_FORCE_LAUNCHCTL") == "1":
        return True
    try:
        return effective_home(home) == real_user_home()
    except OSError:
        return False
