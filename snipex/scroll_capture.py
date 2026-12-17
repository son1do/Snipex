from __future__ import annotations

import threading
import time
from typing import Callable

import cv2
import numpy as np
from PIL import Image

from .capture_engine import capture_region
from .win32_utils import Rect, focus_window_at_point, send_mouse_wheel


def _pil_to_gray(img: Image.Image) -> np.ndarray:
    arr = np.asarray(img.convert("RGB"))
    return cv2.cvtColor(arr, cv2.COLOR_RGB2GRAY)


def find_vertical_overlap(prev_img: Image.Image, curr_img: Image.Image) -> int:
    """Estimate vertical overlap in pixels between bottom of prev_img and top of curr_img.

    Returns:
        overlap >= 0 if a match is found.
        Returns -1 if frames appear identical (reached scroll end).
        Returns 0 if no reliable overlap is detected.
    """
    prev_g = _pil_to_gray(prev_img)
    curr_g = _pil_to_gray(curr_img)

    h1, w1 = prev_g.shape
    h2, w2 = curr_g.shape
    w = min(w1, w2)
    h = min(h1, h2)
    if w < 20 or h < 40:
        return 0

    # Ignore scrollbar / border margins (left 5%, right 10%)
    x0 = int(w * 0.05)
    x1 = max(x0 + 16, int(w * 0.90))

    # Check if frames are practically identical (scroll reached bottom)
    top_skip = 0
    bottom_skip = min(20, int(h * 0.05))
    if h1 == h2:
        row_diff = np.mean(
            np.abs(prev_g[:, x0:x1].astype(np.float32) - curr_g[:, x0:x1].astype(np.float32)),
            axis=1,
        )
        if float(np.mean(row_diff)) < 1.2:
            return -1

        # Automatically exclude static sticky header / footer bands where rows didn't move
        max_header = int(h * 0.35)
        while top_skip < max_header and row_diff[top_skip] < 1.2:
            top_skip += 1

        max_footer = int(h * 0.35)
        dyn_bottom = 0
        while dyn_bottom < max_footer and row_diff[h1 - 1 - dyn_bottom] < 1.2:
            dyn_bottom += 1
        if dyn_bottom > bottom_skip and (h1 - top_skip - dyn_bottom) >= 48:
            bottom_skip = dyn_bottom

    # Take a template strip near the bottom of the scrolling content (excluding sticky footer)
    active_h = h1 - top_skip - bottom_skip
    if active_h < 32:
        top_skip = 0
        bottom_skip = min(20, int(h * 0.05))
        active_h = h1 - bottom_skip

    strip_h = max(24, min(90, int(active_h * 0.22)))
    tpl_y1 = h1 - bottom_skip
    tpl_y0 = max(top_skip, tpl_y1 - strip_h)
    template = prev_g[tpl_y0:tpl_y1, x0:x1]

    if template.shape[0] < 16 or template.shape[1] < 16:
        return 0

    # Search inside curr_img (from top_skip down to tpl_y1 so we only detect downward scroll)
    search_end = min(h2, max(top_skip + template.shape[0] + 1, h2 - bottom_skip))
    search_area = curr_g[top_skip:search_end, x0:x1]
    if search_area.shape[0] <= template.shape[0]:
        return 0

    res = cv2.matchTemplate(search_area, template, cv2.TM_CCOEFF_NORMED)
    _, max_val, _, max_loc = cv2.minMaxLoc(res)

    if max_val < 0.72:
        return 0

    match_y = top_skip + max_loc[1]
    # Shift = tpl_y0 - match_y (how many pixels scrolled down)
    shift = tpl_y0 - match_y
    if shift <= 2:
        return -1

    overlap = h1 - shift
    return max(0, min(h2 - 1, overlap))


def stitch_vertical_images(frames: list[Image.Image]) -> Image.Image:
    """Stitch a sequence of vertically scrolled screenshots into a single tall image."""
    if not frames:
        raise ValueError("No frames to stitch.")
    if len(frames) == 1:
        return frames[0].copy()

    width = frames[0].width
    chunks: list[np.ndarray] = [np.asarray(frames[0].convert("RGB"))]

    for i in range(1, len(frames)):
        prev_f = frames[i - 1]
        curr_f = frames[i]
        if curr_f.width != width:
            curr_f = curr_f.resize((width, curr_f.height), Image.Resampling.LANCZOS)

        overlap = find_vertical_overlap(prev_f, curr_f)
        if overlap == -1:
            # No movement; end of scroll
            break

        curr_arr = np.asarray(curr_f.convert("RGB"))
        if 0 < overlap < curr_arr.shape[0]:
            new_part = curr_arr[overlap:, :, :]
        else:
            new_part = curr_arr

        if new_part.shape[0] > 0:
            chunks.append(new_part)

    stitched = np.vstack(chunks)
    return Image.fromarray(stitched, mode="RGB")


def run_scroll_capture(
    region: Rect,
    max_pages: int = 25,
    delay_ms: int = 280,
    wheel_clicks: int = -5,
    stop_event: threading.Event | None = None,
    progress_cb: Callable[[int, int], None] | None = None,
    preview_cb: Callable[[Image.Image], None] | None = None,
    initial_delay_ms: int = 150,
    auto_focus: bool = True,
) -> Image.Image:
    """Automatically scroll inside `region` and stitch frames into a tall image."""
    if initial_delay_ms > 0:
        time.sleep(initial_delay_ms / 1000.0)

    def _emit_thumb(img: Image.Image) -> None:
        if not preview_cb:
            return
        try:
            thumb = img.copy()
            thumb.thumbnail((280, 96), Image.Resampling.BILINEAR)
            preview_cb(thumb)
        except Exception:
            pass

    frames: list[Image.Image] = []
    cx = region.x + region.w // 2
    cy = region.y + region.h // 2

    if auto_focus:
        focus_window_at_point(cx, cy)
        time.sleep(0.06)

    first = capture_region(region)
    frames.append(first)
    if progress_cb:
        progress_cb(1, max_pages)
    _emit_thumb(first)

    consecutive_same = 0
    for page in range(2, max_pages + 1):
        if stop_event and stop_event.is_set():
            break

        send_mouse_wheel(cx, cy, clicks=wheel_clicks)
        time.sleep(max(0.08, delay_ms / 1000.0))

        frame = capture_region(region)
        overlap = find_vertical_overlap(frames[-1], frame)
        if overlap == -1:
            consecutive_same += 1
            if consecutive_same >= 2:
                break
            continue

        consecutive_same = 0
        frames.append(frame)
        if progress_cb:
            progress_cb(len(frames), max_pages)
        _emit_thumb(frame)

    return stitch_vertical_images(frames)
