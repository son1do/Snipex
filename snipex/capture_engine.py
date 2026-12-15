from __future__ import annotations

import os
from dataclasses import dataclass

import mss
from PIL import Image

from .win32_utils import Rect, get_virtual_screen_rect, get_window_info_at_point


@dataclass
class VirtualCapture:
    image: Image.Image  # RGB full virtual desktop image
    virtual_rect: Rect  # Physical pixel bounding box (vx, vy, vw, vh)


def capture_virtual_screen() -> VirtualCapture:
    """Capture the entire virtual desktop across all monitors at native physical pixels."""
    vrect = get_virtual_screen_rect()
    with mss.mss() as sct:
        monitor = {
            "left": vrect.x,
            "top": vrect.y,
            "width": vrect.w,
            "height": vrect.h,
        }
        raw = sct.grab(monitor)
        img = Image.frombytes("RGB", raw.size, raw.bgra, "raw", "BGRX")
    return VirtualCapture(image=img, virtual_rect=vrect)


def capture_region(region: Rect) -> Image.Image:
    """Capture a specific physical-pixel rectangle directly from the screen."""
    w = max(1, int(region.w))
    h = max(1, int(region.h))
    with mss.mss() as sct:
        monitor = {
            "left": int(region.x),
            "top": int(region.y),
            "width": w,
            "height": h,
        }
        raw = sct.grab(monitor)
        return Image.frombytes("RGB", raw.size, raw.bgra, "raw", "BGRX")


def crop_from_virtual_capture(vcap: VirtualCapture, region: Rect) -> Image.Image:
    """Crop a physical-pixel Rect from a VirtualCapture without any DPI drift."""
    left = max(0, region.x - vcap.virtual_rect.x)
    top = max(0, region.y - vcap.virtual_rect.y)
    right = min(vcap.image.width, left + region.w)
    bottom = min(vcap.image.height, top + region.h)
    if right <= left or bottom <= top:
        raise ValueError("Selected region is empty or out of bounds.")
    return vcap.image.crop((left, top, right, bottom)).copy()


def detect_target_app_name(region: Rect) -> str:
    """Detect the window title / process name at the center of the captured region."""
    cx = region.x + region.w // 2
    cy = region.y + region.h // 2
    title, proc = get_window_info_at_point(cx, cy, exclude_pids={os.getpid()})
    if title:
        # Shorten common 'Page - AppName' titles to a clean identifier while keeping context
        parts = [p.strip() for p in title.split(" - ") if p.strip()]
        if len(parts) >= 2:
            return parts[-1]
        return title
    return proc or "Desktop"
