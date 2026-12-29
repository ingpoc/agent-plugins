"""Place bench and live-test fixture windows away from the owner's work."""
from __future__ import annotations

FIXTURE_SIZE = (360, 240)
MARGIN = 24


def fixture_frame(displays, front_window=None, size=FIXTURE_SIZE):
    """Return a small frame on a secondary display, else away from the front window.

    `displays` items use x, y, width, height, and optional main.
    `front_window` uses x, y, width, height when the caller knows it.
    """
    if not displays:
        raise ValueError("no displays")
    width, height = size
    secondary = [display for display in displays if not display.get("main")]
    target = secondary[0] if secondary else next(
        (display for display in displays if display.get("main")), displays[0]
    )
    if secondary or not front_window:
        x = target["x"] + MARGIN
        y = target["y"] + MARGIN
    else:
        # Opposite corner from the frontmost user window.
        front_mid_x = front_window["x"] + front_window["width"] / 2
        display_mid_x = target["x"] + target["width"] / 2
        if front_mid_x <= display_mid_x:
            x = target["x"] + target["width"] - width - MARGIN
        else:
            x = target["x"] + MARGIN
        front_mid_y = front_window["y"] + front_window["height"] / 2
        display_mid_y = target["y"] + target["height"] / 2
        if front_mid_y <= display_mid_y:
            y = target["y"] + target["height"] - height - MARGIN
        else:
            y = target["y"] + MARGIN
    x = min(max(x, target["x"] + MARGIN), target["x"] + target["width"] - width - MARGIN)
    y = min(max(y, target["y"] + MARGIN), target["y"] + target["height"] - height - MARGIN)
    return {
        "x": int(x),
        "y": int(y),
        "width": int(width),
        "height": int(height),
        "display_main": bool(target.get("main")),
        "used_secondary": bool(secondary),
    }


def screen_displays():
    """Live displays in Quartz coordinates. Empty when AppKit is unavailable."""
    try:
        from AppKit import NSScreen
    except ImportError:
        return []
    screens = list(NSScreen.screens() or [])
    if not screens:
        return []
    main = NSScreen.main()
    rows = []
    for screen in screens:
        frame = screen.frame()
        rows.append({
            "x": int(frame.origin.x),
            "y": int(frame.origin.y),
            "width": int(frame.size.width),
            "height": int(frame.size.height),
            "main": screen == main,
        })
    return rows


def front_window():
    try:
        from AppKit import NSWorkspace
        import Quartz
    except ImportError:
        return None
    app = NSWorkspace.sharedWorkspace().frontmostApplication()
    if app is None:
        return None
    pid = int(app.processIdentifier())
    windows = Quartz.CGWindowListCopyWindowInfo(
        Quartz.kCGWindowListOptionOnScreenOnly, Quartz.kCGNullWindowID
    ) or []
    for window in windows:
        if int(window.get("kCGWindowOwnerPID") or 0) != pid:
            continue
        bounds = window.get("kCGWindowBounds") or {}
        if float(bounds.get("Width") or 0) < 80:
            continue
        return {
            "x": int(bounds.get("X") or 0),
            "y": int(bounds.get("Y") or 0),
            "width": int(bounds.get("Width") or 0),
            "height": int(bounds.get("Height") or 0),
        }
    return None


def open_fixture_app(app_name, path):
    """Launch a fixture without bringing it over the owner's work."""
    import subprocess
    subprocess.run(["open", "-g", "-na", app_name, str(path)], check=True)


def place_fixture_window(pid):
    """Best-effort resize and move. Failure leaves the window where the app put it."""
    displays = screen_displays()
    if not displays:
        return None
    frame = fixture_frame(displays, front_window())
    script = (
        'tell application "System Events" to tell (first process whose unix id is %d) '
        'to tell window 1\n'
        'set size to {%d, %d}\n'
        'set position to {%d, %d}\n'
        'end tell' % (int(pid), frame["width"], frame["height"], frame["x"], frame["y"])
    )
    import subprocess
    subprocess.run(["osascript", "-e", script], check=False, capture_output=True)
    return frame


def close_fixture_app(pid):
    import os
    import signal
    if pid is None:
        return
    try:
        os.kill(int(pid), signal.SIGTERM)
    except ProcessLookupError:
        pass


def overlaps(frame, window):
    return not (
        frame["x"] + frame["width"] <= window["x"]
        or window["x"] + window["width"] <= frame["x"]
        or frame["y"] + frame["height"] <= window["y"]
        or window["y"] + window["height"] <= frame["y"]
    )
