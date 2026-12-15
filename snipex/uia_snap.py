from __future__ import annotations

import ctypes
from ctypes import wintypes
import os
import time
from dataclasses import dataclass

from .win32_utils import Rect, get_virtual_screen_rect

user32 = ctypes.windll.user32


@dataclass(frozen=True)
class UIElementBox:
    rect: Rect
    name: str
    control_type: str
    depth: int


class UIElementSnapshot:
    """Pre-captured spatial index of visible windows and UI Automation elements.

    Collected right before showing the capture overlay so:
    - The overlay itself never blocks UIA hit-testing.
    - Hover snapping runs in <1ms per mouse move at 60fps+.
    - Tooltips / menus captured in delayed mode remain snappable.
    """

    def __init__(self, boxes: list[UIElementBox] | None = None) -> None:
        self.boxes: list[UIElementBox] = boxes or []

    def find_all_at(self, px: int, py: int) -> list[UIElementBox]:
        """Return matching UI element boxes at physical point (px, py), smallest first."""
        hits = [b for b in self.boxes if b.rect.contains(px, py)]
        # Deduplicate nearly identical rects
        hits.sort(key=lambda b: (b.rect.area, -b.depth))
        unique: list[UIElementBox] = []
        for h in hits:
            if not unique:
                unique.append(h)
                continue
            prev = unique[-1].rect
            if (
                abs(prev.x - h.rect.x) <= 2
                and abs(prev.y - h.rect.y) <= 2
                and abs(prev.w - h.rect.w) <= 2
                and abs(prev.h - h.rect.h) <= 2
            ):
                continue
            unique.append(h)
        return unique

    def find_best_at(self, px: int, py: int, level: int = 0) -> UIElementBox | None:
        hits = self.find_all_at(px, py)
        if not hits:
            return None
        idx = max(0, min(level, len(hits) - 1))
        return hits[idx]


def collect_ui_elements(max_time_sec: float = 0.45, max_elements: int = 450) -> UIElementSnapshot:
    """Collect visible Win32 windows/child controls + UI Automation elements."""
    vrect = get_virtual_screen_rect()
    my_pid = os.getpid()
    boxes: list[UIElementBox] = []
    seen: set[tuple[int, int, int, int]] = set()
    deadline = time.perf_counter() + max_time_sec

    def _add(x: int, y: int, w: int, h: int, name: str, ctype: str, depth: int) -> None:
        if w < 12 or h < 12:
            return
        # Clip to virtual desktop
        cx = max(vrect.x, x)
        cy = max(vrect.y, y)
        cr = min(vrect.right, x + w)
        cb = min(vrect.bottom, y + h)
        cw = cr - cx
        ch = cb - cy
        if cw < 12 or ch < 12:
            return
        key = (cx, cy, cw, ch)
        if key in seen:
            return
        seen.add(key)
        boxes.append(UIElementBox(Rect(cx, cy, cw, ch), name, ctype, depth))

    # 1. Fast Win32 EnumWindows + EnumChildWindows
    WNDENUMPROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    top_hwnds: list[int] = []

    def _enum_top(hwnd, _lp):
        if len(top_hwnds) >= 25:
            return False
        if not user32.IsWindowVisible(hwnd) or user32.IsIconic(hwnd):
            return True
        pid = wintypes.DWORD()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        if pid.value == my_pid:
            return True
        r = wintypes.RECT()
        if user32.GetWindowRect(hwnd, ctypes.byref(r)):
            w, h = r.right - r.left, r.bottom - r.top
            if w >= 40 and h >= 40:
                buf = ctypes.create_unicode_buffer(128)
                user32.GetWindowTextW(hwnd, buf, 128)
                _add(r.left, r.top, w, h, buf.value.strip(), "Window", 0)
                top_hwnds.append(hwnd)
        return True

    try:
        user32.EnumWindows(WNDENUMPROC(_enum_top), 0)
    except Exception:
        pass

    # Enumerate Win32 child controls for top 6 visible windows
    for hwnd in top_hwnds[:6]:
        if time.perf_counter() > deadline or len(boxes) >= max_elements:
            break

        def _enum_child(ch, _lp):
            if len(boxes) >= max_elements or time.perf_counter() > deadline:
                return False
            if not user32.IsWindowVisible(ch):
                return True
            r = wintypes.RECT()
            if user32.GetWindowRect(ch, ctypes.byref(r)):
                _add(r.left, r.top, r.right - r.left, r.bottom - r.top, "", "Control", 1)
            return True

        try:
            user32.EnumChildWindows(hwnd, WNDENUMPROC(_enum_child), 0)
        except Exception:
            pass

    # 2. UI Automation traversal on foreground + top visible windows (buttons, panels, dialogs, etc.)
    if time.perf_counter() < deadline and len(boxes) < max_elements:
        _collect_uia_elements(top_hwnds[:4], _add, deadline, max_elements, lambda: len(boxes))

    return UIElementSnapshot(boxes)


_UIA_CACHE: tuple | None = None


def _get_uia_instance():
    global _UIA_CACHE
    if _UIA_CACHE is not None:
        return _UIA_CACHE
    import comtypes
    import comtypes.client

    comtypes.CoInitialize()
    # Keep generated typelib in memory so PyInstaller onefile builds never fail on disk writes
    comtypes.client.gen_dir = None
    uia_mod = comtypes.client.GetModule("UIAutomationCore.dll")
    uia = comtypes.client.CreateObject(
        "{ff48dba4-60ef-4201-aa87-54103eef594e}",
        interface=uia_mod.IUIAutomation,
    )
    walker = uia.ControlViewWalker
    _UIA_CACHE = (uia, walker)
    return _UIA_CACHE


def _collect_uia_elements(
    hwnds: list[int],
    add_fn,
    deadline: float,
    max_elements: int,
    count_fn,
) -> None:
    try:
        uia, walker = _get_uia_instance()
    except Exception:
        return

    def _walk(elem, depth: int) -> None:
        if depth > 5 or time.perf_counter() > deadline or count_fn() >= max_elements:
            return
        try:
            br = elem.CurrentBoundingRectangle
            w = int(br.right - br.left)
            h = int(br.bottom - br.top)
            if w >= 12 and h >= 12:
                name = ""
                try:
                    name = elem.CurrentName or ""
                except Exception:
                    pass
                ctype = ""
                try:
                    ctype = elem.CurrentLocalizedControlType or "UIElement"
                except Exception:
                    ctype = "UIElement"
                add_fn(int(br.left), int(br.top), w, h, name[:60], ctype, depth)
        except Exception:
            return

        if depth >= 5:
            return
        try:
            child = walker.GetFirstChildElement(elem)
            siblings = 0
            while child and siblings < 30 and time.perf_counter() < deadline and count_fn() < max_elements:
                _walk(child, depth + 1)
                child = walker.GetNextSiblingElement(child)
                siblings += 1
        except Exception:
            pass

    fg = user32.GetForegroundWindow()
    ordered = []
    if fg:
        ordered.append(fg)
    for h in hwnds:
        if h not in ordered:
            ordered.append(h)

    for hwnd in ordered[:3]:
        if time.perf_counter() > deadline or count_fn() >= max_elements:
            break
        try:
            root = uia.ElementFromHandle(hwnd)
            if root:
                _walk(root, 1)
        except Exception:
            continue
