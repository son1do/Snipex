from __future__ import annotations

from collections import deque
import ctypes
from ctypes import wintypes
import os
import time
from dataclasses import dataclass

from .win32_utils import Rect, get_virtual_screen_rect

user32 = ctypes.windll.user32
dwmapi = ctypes.windll.dwmapi

GWL_EXSTYLE = -20
WS_EX_LAYERED = 0x00080000
WS_EX_TRANSPARENT = 0x00000020
LWA_ALPHA = 0x00000002

DWMWA_EXTENDED_FRAME_BOUNDS = 9
DWMWA_CLOAKED = 14

_DESKTOP_CLASSES = frozenset({"Progman", "WorkerW", "Shell_SecondaryTrayWnd"})


@dataclass(frozen=True)
class UIElementBox:
    rect: Rect
    name: str
    control_type: str
    depth: int
    owner_hwnd: int = 0
    z_index: int = 0


class UIElementSnapshot:
    """Pre-captured spatial index of visible windows and UI Automation elements.

    Collected right before showing the capture overlay so:
    - The overlay itself never blocks UIA hit-testing.
    - Hover snapping runs in <1ms per mouse move at 60fps+.
    - Z-order occlusion ensures hidden windows behind the frontmost window never hijack snaps.
    """

    def __init__(self, boxes: list[UIElementBox] | None = None) -> None:
        self.boxes: list[UIElementBox] = boxes or []

    def find_all_at(self, px: int, py: int) -> list[UIElementBox]:
        """Return matching UI element boxes at physical point (px, py), smallest first.

        When boxes carry Z-order / owner_hwnd metadata, only elements belonging to
        the frontmost visible window at (px, py) are returned so occluded background
        windows never steal focus.
        """
        hits = [b for b in self.boxes if b.rect.contains(px, py)]
        if not hits:
            return []

        owned_hits = [b for b in hits if b.owner_hwnd != 0]
        if owned_hits:
            front_z = min(b.z_index for b in owned_hits)
            front_hwnd = next(b.owner_hwnd for b in owned_hits if b.z_index == front_z)
            hits = [b for b in owned_hits if b.owner_hwnd == front_hwnd]

        # Smallest element first; for identical area, deeper (more specific) element first
        hits.sort(key=lambda b: (b.rect.area, -b.depth))
        unique: list[UIElementBox] = []
        for h in hits:
            if not unique:
                unique.append(h)
                continue
            prev = unique[-1].rect
            if (
                abs(prev.x - h.rect.x) <= 3
                and abs(prev.y - h.rect.y) <= 3
                and abs(prev.w - h.rect.w) <= 3
                and abs(prev.h - h.rect.h) <= 3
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


def _is_window_cloaked(hwnd: int) -> bool:
    cloaked = wintypes.DWORD(0)
    try:
        hr = dwmapi.DwmGetWindowAttribute(
            wintypes.HWND(hwnd),
            wintypes.DWORD(DWMWA_CLOAKED),
            ctypes.byref(cloaked),
            ctypes.sizeof(cloaked),
        )
        return hr == 0 and cloaked.value != 0
    except Exception:
        return False


def _is_transparent_ghost_window(hwnd: int) -> bool:
    try:
        exstyle = user32.GetWindowLongW(wintypes.HWND(hwnd), GWL_EXSTYLE)
        if (exstyle & WS_EX_LAYERED) and (exstyle & WS_EX_TRANSPARENT):
            return True
        if exstyle & WS_EX_LAYERED:
            alpha = ctypes.c_ubyte(255)
            flags = wintypes.DWORD(0)
            if user32.GetLayeredWindowAttributes(wintypes.HWND(hwnd), None, ctypes.byref(alpha), ctypes.byref(flags)):
                if (flags.value & LWA_ALPHA) and alpha.value <= 5:
                    return True
    except Exception:
        pass
    return False


def _get_accurate_window_rect(hwnd: int) -> Rect | None:
    """Return exact visible frame bounds (excluding Win10/11 invisible shadow border)."""
    r = wintypes.RECT()
    try:
        hr = dwmapi.DwmGetWindowAttribute(
            wintypes.HWND(hwnd),
            wintypes.DWORD(DWMWA_EXTENDED_FRAME_BOUNDS),
            ctypes.byref(r),
            ctypes.sizeof(r),
        )
        if hr == 0 and (r.right - r.left) > 0 and (r.bottom - r.top) > 0:
            return Rect(r.left, r.top, r.right - r.left, r.bottom - r.top)
    except Exception:
        pass
    if user32.GetWindowRect(wintypes.HWND(hwnd), ctypes.byref(r)):
        w, h = r.right - r.left, r.bottom - r.top
        if w > 0 and h > 0:
            return Rect(r.left, r.top, w, h)
    return None


def _get_window_class(hwnd: int) -> str:
    buf = ctypes.create_unicode_buffer(64)
    try:
        user32.GetClassNameW(wintypes.HWND(hwnd), buf, 64)
        return buf.value
    except Exception:
        return ""


def _is_rect_fully_covered(target: Rect, occluders: list[Rect]) -> bool:
    for occ in occluders:
        if (
            occ.x <= target.x
            and occ.y <= target.y
            and occ.right >= target.right
            and occ.bottom >= target.bottom
        ):
            return True
    return False


def _clip_rect(x: int, y: int, w: int, h: int, bounds: Rect) -> Rect | None:
    cx = max(bounds.x, x)
    cy = max(bounds.y, y)
    cr = min(bounds.right, x + w)
    cb = min(bounds.bottom, y + h)
    cw = cr - cx
    ch = cb - cy
    if cw < 14 or ch < 14:
        return None
    return Rect(cx, cy, cw, ch)


def collect_ui_elements(max_time_sec: float = 0.55, max_elements: int = 900) -> UIElementSnapshot:
    """Collect visible Win32 windows/child controls + BFS UI Automation elements with Z-order."""
    vrect = get_virtual_screen_rect()
    my_pid = os.getpid()
    boxes: list[UIElementBox] = []
    seen: set[tuple[int, int, int, int, int]] = set()
    deadline = time.perf_counter() + max_time_sec

    def _add(
        x: int,
        y: int,
        w: int,
        h: int,
        name: str,
        ctype: str,
        depth: int,
        owner_hwnd: int,
        z_index: int,
        clip_bounds: Rect | None = None,
    ) -> None:
        if w < 14 or h < 14:
            return
        clipped = _clip_rect(x, y, w, h, clip_bounds or vrect)
        if clipped is None:
            return
        # Also ensure within virtual desktop
        clipped = _clip_rect(clipped.x, clipped.y, clipped.w, clipped.h, vrect)
        if clipped is None:
            return
        key = (owner_hwnd, clipped.x, clipped.y, clipped.w, clipped.h)
        if key in seen:
            return
        seen.add(key)
        boxes.append(UIElementBox(clipped, name, ctype, depth, owner_hwnd=owner_hwnd, z_index=z_index))

    # 1. EnumWindows in exact Z-order (frontmost first), excluding cloaked/ghost windows
    WNDENUMPROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    top_windows: list[tuple[int, Rect, int]] = []  # (hwnd, visible_rect, z_index)
    occluders: list[Rect] = []

    def _enum_top(hwnd, _lp):
        if len(top_windows) >= 24:
            return False
        if not user32.IsWindowVisible(hwnd) or user32.IsIconic(hwnd):
            return True
        pid = wintypes.DWORD()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        if pid.value == my_pid:
            return True
        if _is_window_cloaked(hwnd) or _is_transparent_ghost_window(hwnd):
            return True
        cls_name = _get_window_class(hwnd)
        if cls_name in _DESKTOP_CLASSES:
            return True

        wrect = _get_accurate_window_rect(hwnd)
        if wrect is None or wrect.w < 40 or wrect.h < 40:
            return True
        clipped = _clip_rect(wrect.x, wrect.y, wrect.w, wrect.h, vrect)
        if clipped is None:
            return True

        # Skip windows completely hidden behind already-enumerated front windows
        if _is_rect_fully_covered(clipped, occluders):
            return True

        buf = ctypes.create_unicode_buffer(128)
        user32.GetWindowTextW(hwnd, buf, 128)
        title = buf.value.strip()
        z_idx = len(top_windows)
        _add(clipped.x, clipped.y, clipped.w, clipped.h, title, "Window", 0, hwnd, z_idx, vrect)
        top_windows.append((hwnd, clipped, z_idx))
        occluders.append(clipped)
        return True

    try:
        user32.EnumWindows(WNDENUMPROC(_enum_top), 0)
    except Exception:
        pass

    # 2. Fast Win32 EnumChildWindows for visible top windows
    for hwnd, wrect, z_idx in top_windows[:8]:
        if time.perf_counter() > deadline or len(boxes) >= max_elements:
            break

        def _enum_child(ch, _lp, _owner=hwnd, _bounds=wrect, _z=z_idx):
            if len(boxes) >= max_elements or time.perf_counter() > deadline:
                return False
            if not user32.IsWindowVisible(ch):
                return True
            r = wintypes.RECT()
            if user32.GetWindowRect(ch, ctypes.byref(r)):
                _add(
                    r.left,
                    r.top,
                    r.right - r.left,
                    r.bottom - r.top,
                    "",
                    "Control",
                    1,
                    _owner,
                    _z,
                    _bounds,
                )
            return True

        try:
            user32.EnumChildWindows(hwnd, WNDENUMPROC(_enum_child), 0)
        except Exception:
            pass

    # 3. Breadth-first UI Automation traversal on visible windows (foreground prioritized)
    if time.perf_counter() < deadline and len(boxes) < max_elements:
        _collect_uia_elements_bfs(top_windows[:6], _add, deadline, max_elements, lambda: len(boxes))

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


def _collect_uia_elements_bfs(
    top_windows: list[tuple[int, Rect, int]],
    add_fn,
    deadline: float,
    max_elements: int,
    count_fn,
) -> None:
    try:
        uia, walker = _get_uia_instance()
    except Exception:
        return

    if not top_windows:
        return

    # Give the frontmost window a generous budget while still covering side-by-side windows
    n_wins = len(top_windows)
    for idx, (hwnd, wrect, z_idx) in enumerate(top_windows):
        if time.perf_counter() > deadline or count_fn() >= max_elements:
            break

        remaining_budget = max_elements - count_fn()
        win_quota = remaining_budget if idx == n_wins - 1 else max(80, int(remaining_budget * (0.55 if idx == 0 else 0.35)))
        win_added = 0

        try:
            root = uia.ElementFromHandle(hwnd)
            if not root:
                continue
        except Exception:
            continue

        queue: deque[tuple[object, int]] = deque([(root, 1)])
        while queue and win_added < win_quota and time.perf_counter() < deadline and count_fn() < max_elements:
            elem, depth = queue.popleft()
            if depth > 9:
                continue
            try:
                if elem.CurrentIsOffscreen:
                    continue
            except Exception:
                pass

            try:
                br = elem.CurrentBoundingRectangle
                bx, by = int(br.left), int(br.top)
                bw, bh = int(br.right - br.left), int(br.bottom - br.top)
            except Exception:
                continue

            if bw < 14 or bh < 14:
                continue
            # Skip elements completely outside the window's visible rect
            if bx >= wrect.right or by >= wrect.bottom or (bx + bw) <= wrect.x or (by + bh) <= wrect.y:
                continue

            name = ""
            try:
                name = (elem.CurrentName or "").strip()
            except Exception:
                pass
            ctype = "UIElement"
            try:
                ctype = elem.CurrentLocalizedControlType or "UIElement"
            except Exception:
                pass

            before = count_fn()
            add_fn(bx, by, bw, bh, name[:60], ctype, depth, hwnd, z_idx, wrect)
            if count_fn() > before:
                win_added += 1

            if depth >= 9:
                continue

            try:
                child = walker.GetFirstChildElement(elem)
                siblings = 0
                while child and siblings < 40 and time.perf_counter() < deadline:
                    queue.append((child, depth + 1))
                    child = walker.GetNextSiblingElement(child)
                    siblings += 1
            except Exception:
                pass
