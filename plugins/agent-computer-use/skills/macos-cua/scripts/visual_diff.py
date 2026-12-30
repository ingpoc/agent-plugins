"""Opt-in before/after image change check for compact MCP act (expect.visual_change)."""
from __future__ import annotations

import os
from typing import Any
from urllib.parse import unquote, urlparse

# Compare on a grid whose long side is at most GRID_MAX px (box-averaged), so cost
# stays flat for Retina windows. A grid cell counts as changed when its luma moves
# by more than PIXEL_DELTA; the region counts as changed when at least
# MIN_CHANGED_RATIO of its cells changed.
GRID_MAX = 720
PIXEL_DELTA = 12
MIN_CHANGED_RATIO = 0.0005
NO_VISUAL_CHANGE = "no_visual_change"
VISUAL_CAPTURE_UNAVAILABLE = "visual_capture_unavailable"

# Tests inject a zero-arg capture returning a path or PIL image. None = production.
CAPTURE_SOURCE: Any = None


def visual_request(expect: Any) -> dict[str, Any] | None:
    """Return the predicate carrying visual_change: true, else None."""
    if isinstance(expect, dict):
        return expect if expect.get("visual_change") is True else None
    if isinstance(expect, list):
        for item in expect:
            found = visual_request(item)
            if found is not None:
                return found
    return None


def without_visual(expect: Any) -> Any:
    """The AX part of expect: visual keys dropped; None when nothing AX remains."""
    if isinstance(expect, list):
        rest = [item for item in (without_visual(i) for i in expect) if item is not None]
        return rest or None
    if isinstance(expect, dict) and "visual_change" in expect:
        rest = {k: v for k, v in expect.items() if k not in ("visual_change", "region")}
        return rest or None
    return expect


def region_error(request: dict[str, Any]) -> str | None:
    region = request.get("region")
    if region is None:
        return None
    if not isinstance(region, dict) or set(region) != {"x", "y", "w", "h"}:
        return "expect.region must be {x, y, w, h} in window points"
    for key in ("x", "y", "w", "h"):
        value = region[key]
        if isinstance(value, bool) or not isinstance(value, (int, float)) or value != value:
            return f"expect.region.{key} must be a number"
    if region["x"] < 0 or region["y"] < 0 or region["w"] <= 0 or region["h"] <= 0:
        return "expect.region needs x,y >= 0 and w,h > 0"
    return None


def _open(source: Any):
    from PIL import Image

    if hasattr(source, "convert"):
        return source
    path = str(source)
    if path.startswith("file://"):
        path = unquote(urlparse(path).path)
    with Image.open(path) as image:
        image.load()
        return image


def _grid(image, box: tuple[int, int, int, int] | None):
    gray = image.convert("L")
    if box is not None:
        gray = gray.crop(box)
    longest = max(gray.size)
    if longest > GRID_MAX:
        factor = -(-longest // GRID_MAX)  # ceil
        gray = gray.reduce(factor)
    return gray


def _region_box(region: dict[str, Any] | None, size: tuple[int, int], window: Any):
    """Region in window points -> pixel box, using the window size when known."""
    if region is None:
        return None
    width, height = size
    sx = sy = 1.0
    if isinstance(window, dict):
        try:
            ww, wh = float(window.get("windowWidth") or 0), float(window.get("windowHeight") or 0)
            if ww > 0 and wh > 0:
                sx, sy = width / ww, height / wh
        except (TypeError, ValueError):
            pass
    left = max(0, min(width - 1, int(region["x"] * sx)))
    top = max(0, min(height - 1, int(region["y"] * sy)))
    right = max(left + 1, min(width, int(round((region["x"] + region["w"]) * sx))))
    bottom = max(top + 1, min(height, int(round((region["y"] + region["h"]) * sy))))
    return left, top, right, bottom


def diff_images(
    before: Any,
    after: Any,
    region: dict[str, Any] | None = None,
    *,
    window_before: Any = None,
    window_after: Any = None,
    pixel_delta: int = PIXEL_DELTA,
    min_changed_ratio: float = MIN_CHANGED_RATIO,
) -> dict[str, Any]:
    """Changed-cell ratio and change bbox (full-image pixels) between two captures."""
    from PIL import Image, ImageChops

    a, b = _open(before), _open(after)
    size_changed = a.size != b.size
    if size_changed:
        b = b.resize(a.size, Image.BILINEAR)
    box = _region_box(region, a.size, window_before)
    ga, gb = _grid(a, box), _grid(b, box)
    mask = ImageChops.difference(ga, gb).point(lambda v: 255 if v > pixel_delta else 0)
    cells = max(1, ga.size[0] * ga.size[1])
    changed_cells = mask.histogram()[255]
    ratio = changed_cells / cells
    origin_x, origin_y = (box[0], box[1]) if box else (0, 0)
    crop_w = (box[2] - box[0]) if box else a.size[0]
    crop_h = (box[3] - box[1]) if box else a.size[1]
    bbox = None
    found = mask.getbbox()
    if found is not None:
        fx, fy = crop_w / ga.size[0], crop_h / ga.size[1]
        x0 = origin_x + int(found[0] * fx)
        y0 = origin_y + int(found[1] * fy)
        x1 = origin_x + min(crop_w, int(-(-found[2] * fx // 1)))
        y1 = origin_y + min(crop_h, int(-(-found[3] * fy // 1)))
        bbox = {"x": x0, "y": y0, "w": max(1, x1 - x0), "h": max(1, y1 - y0)}
    changed = ratio >= min_changed_ratio or (size_changed and region is None)
    result = {
        "changed": bool(changed),
        "changed_ratio": round(ratio, 6),
        "bbox": bbox,
        "compared": {"w": a.size[0], "h": a.size[1]},
    }
    if box is not None:
        result["region_px"] = {"x": box[0], "y": box[1], "w": box[2] - box[0], "h": box[3] - box[1]}
    if size_changed:
        result["size_changed"] = True
    return result


def _shot_path(state: Any) -> str | None:
    shot = state.get("screenshot") if isinstance(state, dict) else None
    if isinstance(shot, dict):
        shot = shot.get("url")
    if not isinstance(shot, str) or not shot:
        return None
    return unquote(urlparse(shot).path) if shot.startswith("file://") else shot


class VisualCheck:
    """Holds the before capture in memory; never writes images."""

    def __init__(self, request: dict[str, Any], keep_files: bool) -> None:
        self.region = request.get("region")
        self.keep_files = keep_files
        self.before = None
        self.window_before = None
        self.owned: list[str] = []
        self.error: str | None = None

    def _capture(self, fetch) -> tuple[Any, Any]:
        if CAPTURE_SOURCE is not None:
            return CAPTURE_SOURCE(), None
        state = fetch()
        path = _shot_path(state)
        if path is None:
            raise RuntimeError("screenshot missing")
        image = _open(path)
        image.load()
        if not self.keep_files:
            self.owned.append(path)
        return image, state

    def take_before(self, fetch) -> None:
        try:
            self.before, self.window_before = self._capture(fetch)
        except Exception as exc:  # noqa: BLE001 - reported as typed failure
            self.error = f"before capture failed: {exc}"[:200]

    def compare_after(self, fetch) -> dict[str, Any]:
        try:
            if self.error or self.before is None:
                raise RuntimeError(self.error or "before capture missing")
            after, window_after = self._capture(fetch)
            if isinstance(self.window_before, dict):
                before_id = self.window_before.get("windowId") or self.window_before.get("window_id")
                after_id = (window_after or {}).get("windowId") or (window_after or {}).get("window_id")
                if not before_id or before_id != after_id:
                    raise RuntimeError("before and after captures are not the same window")
            return diff_images(
                self.before, after, self.region,
                window_before=self.window_before, window_after=window_after,
            )
        except Exception as exc:  # noqa: BLE001
            return {"changed": None, "error": str(exc)[:200]}
        finally:
            self.before = None

    def cleanup(self) -> None:
        for path in self.owned:
            try:
                os.remove(path)
            except OSError:
                pass
        self.owned = []


def apply_visual_result(payload: dict[str, Any], visual: dict[str, Any], ax_ok: bool) -> dict[str, Any]:
    """Fold the image comparison into the act payload."""
    slim_visual = {key: visual[key] for key in ("changed", "changed_ratio", "bbox") if key in visual}
    payload["visual"] = slim_visual
    if visual.get("changed") is None:
        if payload.get("dispatched"):
            payload.update(ok=False, verified=False, completion="unverified",
                           error_type=VISUAL_CAPTURE_UNAVAILABLE,
                           error="visual_capture_unavailable: " + str(visual.get("error") or "capture failed"))
        return payload
    if not payload.get("dispatched"):
        return payload
    if not visual["changed"]:
        payload.update(ok=False, verified=False, completion="unverified",
                       error_type=NO_VISUAL_CHANGE,
                       error="no_visual_change: the target region looks the same before and after the action")
    elif ax_ok:
        payload.update(ok=True, verified=True, completion="verified", error=None, error_type=None)
    return payload
