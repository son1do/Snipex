from __future__ import annotations

import ctypes
from ctypes import wintypes
import re
import time
from dataclasses import dataclass
from typing import Callable

user32 = ctypes.windll.user32
kernel32 = ctypes.windll.kernel32
psapi = ctypes.windll.psapi

# Virtual screen metrics
SM_XVIRTUALSCREEN = 76
SM_YVIRTUALSCREEN = 77
SM_CXVIRTUALSCREEN = 78
SM_CYVIRTUALSCREEN = 79

# DPI awareness
DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2 = ctypes.c_void_p(-4)
MDT_EFFECTIVE_DPI = 0

# Window flags
GA_ROOT = 2
GW_HWNDNEXT = 2
GWL_EXSTYLE = -20
WS_EX_TOOLWINDOW = 0x00000080

# Mouse / Input constants
INPUT_MOUSE = 0
INPUT_KEYBOARD = 1
MOUSEEVENTF_WHEEL = 0x0800
MOUSEEVENTF_LEFTDOWN = 0x0002
MOUSEEVENTF_LEFTUP = 0x0004
KEYEVENTF_KEYUP = 0x0002
VK_NEXT = 0x22  # Page Down

# Hotkey modifiers
MOD_ALT = 0x0001
MOD_CONTROL = 0x0002
MOD_SHIFT = 0x0004
MOD_WIN = 0x0008
MOD_NOREPEAT = 0x4000
WM_HOTKEY = 0x0312


@dataclass(frozen=True)
class Rect:
    x: int
    y: int
    w: int
    h: int

    @property
    def right(self) -> int:
        return self.x + self.w

    @property
    def bottom(self) -> int:
        return self.y + self.h

    @property
    def area(self) -> int:
        return max(0, self.w) * max(0, self.h)

    def contains(self, px: int, py: int) -> bool:
        return self.x <= px < self.right and self.y <= py < self.bottom

    def to_dict(self) -> dict[str, int]:
        return {"x": self.x, "y": self.y, "w": self.w, "h": self.h}

    @classmethod
    def from_dict(cls, d: dict[str, int]) -> "Rect":
        return cls(int(d["x"]), int(d["y"]), int(d["w"]), int(d["h"]))


@dataclass(frozen=True)
class MonitorInfo:
    rect: Rect
    dpi_x: int
    dpi_y: int
    scale: float
    is_primary: bool


class MONITORINFO(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.DWORD),
        ("rcMonitor", wintypes.RECT),
        ("rcWork", wintypes.RECT),
        ("dwFlags", wintypes.DWORD),
    ]


class MOUSEINPUT(ctypes.Structure):
    _fields_ = [
        ("dx", wintypes.LONG),
        ("dy", wintypes.LONG),
        ("mouseData", wintypes.DWORD),
        ("dwFlags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ctypes.POINTER(ctypes.c_ulong)),
    ]


class KEYBDINPUT(ctypes.Structure):
    _fields_ = [
        ("wVk", wintypes.WORD),
        ("wScan", wintypes.WORD),
        ("dwFlags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ctypes.POINTER(ctypes.c_ulong)),
    ]


class _INPUT_UNION(ctypes.Union):
    _fields_ = [
        ("mi", MOUSEINPUT),
        ("ki", KEYBDINPUT),
    ]


class INPUT(ctypes.Structure):
    _anonymous_ = ("_union",)
    _fields_ = [
        ("type", wintypes.DWORD),
        ("_union", _INPUT_UNION),
    ]


def enable_dpi_awareness() -> None:
    """Enable Per-Monitor DPI Awareness V2 so multi-monitor mixed DPI is pixel-exact."""
    try:
        user32.SetProcessDpiAwarenessContext.argtypes = [ctypes.c_void_p]
        user32.SetProcessDpiAwarenessContext.restype = wintypes.BOOL
        if user32.SetProcessDpiAwarenessContext(DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2):
            return
    except Exception:
        pass
    try:
        shcore = ctypes.windll.shcore
        shcore.SetProcessDpiAwareness(2)  # PROCESS_PER_MONITOR_DPI_AWARE
        return
    except Exception:
        pass
    try:
        user32.SetProcessDPIAware()
    except Exception:
        pass


def apply_glass_backdrop(hwnd: int, mode: str = "acrylic", dark: bool = True) -> bool:
    """Apply Windows 11 DWM Acrylic / Mica backdrop and rounded corners to a top-level HWND."""
    if not hwnd:
        return False
    try:
        dwmapi = ctypes.windll.dwmapi
        # Match OS titlebar dark/light mode to active app tone (DWMWA_USE_IMMERSIVE_DARK_MODE = 20)
        dark_val = ctypes.c_int(1 if dark else 0)
        dwmapi.DwmSetWindowAttribute(
            wintypes.HWND(hwnd), 20, ctypes.byref(dark_val), ctypes.sizeof(dark_val)
        )
        # Rounded corners (DWMWA_WINDOW_CORNER_PREFERENCE = 33, DWMWCP_ROUND = 2)
        corner = ctypes.c_int(2)
        dwmapi.DwmSetWindowAttribute(
            wintypes.HWND(hwnd), 33, ctypes.byref(corner), ctypes.sizeof(corner)
        )
        # Extend frame into client area so translucent QWidget reveals DWM backdrop
        class _MARGINS(ctypes.Structure):
            _fields_ = [
                ("cxLeftWidth", ctypes.c_int),
                ("cxRightWidth", ctypes.c_int),
                ("cyTopHeight", ctypes.c_int),
                ("cyBottomHeight", ctypes.c_int),
            ]

        margins = _MARGINS(-1, -1, -1, -1)
        dwmapi.DwmExtendFrameIntoClientArea(wintypes.HWND(hwnd), ctypes.byref(margins))

        # System backdrop type (DWMWA_SYSTEMBACKDROP_TYPE = 38):
        # 2 = DWMSBT_MAINWINDOW (Mica), 3 = DWMSBT_TRANSIENTWINDOW (Acrylic), 4 = Tabbed
        backdrop_val = 2 if mode == "mica" else 3
        backdrop = ctypes.c_int(backdrop_val)
        hr = dwmapi.DwmSetWindowAttribute(
            wintypes.HWND(hwnd), 38, ctypes.byref(backdrop), ctypes.sizeof(backdrop)
        )
        return hr == 0
    except Exception:
        return False


def get_virtual_screen_rect() -> Rect:
    x = user32.GetSystemMetrics(SM_XVIRTUALSCREEN)
    y = user32.GetSystemMetrics(SM_YVIRTUALSCREEN)
    w = user32.GetSystemMetrics(SM_CXVIRTUALSCREEN)
    h = user32.GetSystemMetrics(SM_CYVIRTUALSCREEN)
    return Rect(x, y, w, h)


def get_monitors_info() -> list[MonitorInfo]:
    monitors: list[MonitorInfo] = []
    try:
        shcore = ctypes.windll.shcore
    except Exception:
        shcore = None

    MONITORENUMPROC = ctypes.WINFUNCTYPE(
        wintypes.BOOL,
        wintypes.HMONITOR,
        wintypes.HDC,
        ctypes.POINTER(wintypes.RECT),
        wintypes.LPARAM,
    )

    def _cb(hmon, _hdc, _lprect, _lparam):
        info = MONITORINFO()
        info.cbSize = ctypes.sizeof(MONITORINFO)
        if user32.GetMonitorInfoW(hmon, ctypes.byref(info)):
            r = info.rcMonitor
            dpi_x = ctypes.c_uint(96)
            dpi_y = ctypes.c_uint(96)
            if shcore is not None:
                try:
                    shcore.GetDpiForMonitor(
                        hmon, MDT_EFFECTIVE_DPI, ctypes.byref(dpi_x), ctypes.byref(dpi_y)
                    )
                except Exception:
                    pass
            monitors.append(
                MonitorInfo(
                    rect=Rect(r.left, r.top, r.right - r.left, r.bottom - r.top),
                    dpi_x=dpi_x.value,
                    dpi_y=dpi_y.value,
                    scale=round(dpi_x.value / 96.0, 4),
                    is_primary=bool(info.dwFlags & 1),
                )
            )
        return True

    user32.EnumDisplayMonitors(0, 0, MONITORENUMPROC(_cb), 0)
    return monitors


def get_cursor_pos() -> tuple[int, int]:
    pt = wintypes.POINT()
    user32.GetCursorPos(ctypes.byref(pt))
    return pt.x, pt.y


def set_cursor_pos(x: int, y: int) -> None:
    user32.SetCursorPos(int(x), int(y))


def _get_hwnd_title(hwnd: int) -> str:
    if not hwnd:
        return ""
    length = user32.GetWindowTextLengthW(hwnd)
    if length <= 0:
        return ""
    buf = ctypes.create_unicode_buffer(length + 1)
    user32.GetWindowTextW(hwnd, buf, length + 1)
    return buf.value.strip()


def _get_hwnd_process_name(hwnd: int) -> str:
    if not hwnd:
        return ""
    pid = wintypes.DWORD()
    user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    if not pid.value:
        return ""
    PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
    hproc = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid.value)
    if not hproc:
        return ""
    try:
        buf = ctypes.create_unicode_buffer(260)
        size = wintypes.DWORD(260)
        if kernel32.QueryFullProcessImageNameW(hproc, 0, buf, ctypes.byref(size)):
            exe = buf.value.rsplit("\\", 1)[-1]
            if exe.lower().endswith(".exe"):
                exe = exe[:-4]
            return exe
    except Exception:
        pass
    finally:
        kernel32.CloseHandle(hproc)
    return ""


def is_window_cloaked(hwnd: int) -> bool:
    """Return True if a top-level window is cloaked (hidden UWP / other virtual desktop)."""
    if not hwnd:
        return False
    try:
        cloaked = wintypes.DWORD(0)
        hr = ctypes.windll.dwmapi.DwmGetWindowAttribute(
            wintypes.HWND(hwnd),
            wintypes.DWORD(14),  # DWMWA_CLOAKED
            ctypes.byref(cloaked),
            ctypes.sizeof(cloaked),
        )
        return hr == 0 and cloaked.value != 0
    except Exception:
        return False


def get_window_info_at_point(x: int, y: int, exclude_pids: set[int] | None = None) -> tuple[str, str]:
    """Return (window_title, process_name) for the top-level window under physical point (x, y)."""
    exclude = exclude_pids or set()
    pt = wintypes.POINT(int(x), int(y))
    hwnd = user32.WindowFromPoint(pt)
    if hwnd:
        root = user32.GetAncestor(hwnd, GA_ROOT) or hwnd
        pid = wintypes.DWORD()
        user32.GetWindowThreadProcessId(root, ctypes.byref(pid))
        if pid.value not in exclude:
            title = _get_hwnd_title(root)
            proc = _get_hwnd_process_name(root)
            if title or proc:
                return title, proc

    # Fallback: walk top-level windows in Z-order
    WNDENUMPROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    found: list[tuple[str, str]] = []

    def _cb(h, _lp):
        if not user32.IsWindowVisible(h) or user32.IsIconic(h):
            return True
        pid = wintypes.DWORD()
        user32.GetWindowThreadProcessId(h, ctypes.byref(pid))
        if pid.value in exclude:
            return True
        if is_window_cloaked(h):
            return True
        r = wintypes.RECT()
        if user32.GetWindowRect(h, ctypes.byref(r)):
            if r.left <= x < r.right and r.top <= y < r.bottom:
                title = _get_hwnd_title(h)
                proc = _get_hwnd_process_name(h)
                if title or proc:
                    found.append((title, proc))
                    return False
        return True

    user32.EnumWindows(WNDENUMPROC(_cb), 0)
    if found:
        return found[0]
    return get_foreground_window_info()


def get_foreground_window_info() -> tuple[str, str]:
    hwnd = user32.GetForegroundWindow()
    return _get_hwnd_title(hwnd), _get_hwnd_process_name(hwnd)


def focus_window_at_point(x: int, y: int) -> None:
    """Bring the top-level window under physical point (x, y) to foreground without clicking."""
    try:
        pt = wintypes.POINT(int(x), int(y))
        hwnd = user32.WindowFromPoint(pt)
        if hwnd:
            root = user32.GetAncestor(hwnd, GA_ROOT) or hwnd
            user32.SetForegroundWindow(root)
    except Exception:
        pass


def send_mouse_wheel(x: int, y: int, clicks: int = -5) -> None:
    """Move cursor to (x, y) and send a vertical mouse wheel scroll."""
    set_cursor_pos(x, y)
    time.sleep(0.02)
    inp = INPUT()
    inp.type = INPUT_MOUSE
    inp.mi.dwFlags = MOUSEEVENTF_WHEEL
    # ctypes DWORD expects unsigned 32-bit; wheel delta is signed 16-bit * 120
    delta = int(clicks * 120)
    inp.mi.mouseData = ctypes.c_uint32(delta & 0xFFFFFFFF).value
    user32.SendInput(1, ctypes.byref(inp), ctypes.sizeof(INPUT))


def send_page_down() -> None:
    inp_down = INPUT()
    inp_down.type = INPUT_KEYBOARD
    inp_down.ki.wVk = VK_NEXT
    inp_up = INPUT()
    inp_up.type = INPUT_KEYBOARD
    inp_up.ki.wVk = VK_NEXT
    inp_up.ki.dwFlags = KEYEVENTF_KEYUP
    arr = (INPUT * 2)(inp_down, inp_up)
    user32.SendInput(2, arr, ctypes.sizeof(INPUT))


def parse_hotkey_string(hotkey: str) -> tuple[int, int] | None:
    """Parse strings like 'Ctrl+Shift+R' into (win32_modifiers, vk_code)."""
    if not hotkey:
        return None
    parts = [p.strip().lower() for p in hotkey.split("+") if p.strip()]
    if not parts:
        return None
    mods = MOD_NOREPEAT
    key_part = parts[-1]
    for p in parts[:-1]:
        if p in ("ctrl", "control"):
            mods |= MOD_CONTROL
        elif p == "shift":
            mods |= MOD_SHIFT
        elif p == "alt":
            mods |= MOD_ALT
        elif p in ("win", "meta", "super"):
            mods |= MOD_WIN

    vk: int | None = None
    if len(key_part) == 1 and key_part.isalnum():
        vk = ord(key_part.upper())
    elif re.fullmatch(r"f([1-9]|1[0-2])", key_part):
        vk = 0x70 + int(key_part[1:]) - 1
    else:
        special = {
            "printscreen": 0x2C,
            "prtsc": 0x2C,
            "insert": 0x2D,
            "delete": 0x2E,
            "home": 0x24,
            "end": 0x23,
            "space": 0x20,
        }
        vk = special.get(key_part)
    if vk is None:
        return None
    return mods, vk


def create_global_hotkey_filter(callbacks: dict[str, Callable[[], None]]):
    """Build a PySide6 QAbstractNativeEventFilter managing Win32 global hotkeys."""
    from PySide6.QtCore import QAbstractNativeEventFilter

    class _MSG(ctypes.Structure):
        _fields_ = [
            ("hwnd", wintypes.HWND),
            ("message", wintypes.UINT),
            ("wParam", wintypes.WPARAM),
            ("lParam", wintypes.LPARAM),
            ("time", wintypes.DWORD),
            ("pt", wintypes.POINT),
        ]

    class GlobalHotkeyFilter(QAbstractNativeEventFilter):
        def __init__(self) -> None:
            super().__init__()
            self._id_to_cb: dict[int, Callable[[], None]] = {}
            self._next_id = 100

        def register_all(self, hotkey_map: dict[str, str]) -> dict[str, bool]:
            self.unregister_all()
            results: dict[str, bool] = {}
            for action, hk_str in hotkey_map.items():
                cb = callbacks.get(action)
                parsed = parse_hotkey_string(hk_str)
                if cb is None or parsed is None:
                    results[action] = False
                    continue
                mods, vk = parsed
                hk_id = self._next_id
                self._next_id += 1
                ok = bool(user32.RegisterHotKey(None, hk_id, mods, vk))
                if ok:
                    self._id_to_cb[hk_id] = cb
                results[action] = ok
            return results

        def unregister_all(self) -> None:
            for hk_id in list(self._id_to_cb.keys()):
                user32.UnregisterHotKey(None, hk_id)
            self._id_to_cb.clear()

        def nativeEventFilter(self, eventType, message):
            if eventType in (b"windows_generic_MSG", b"windows_dispatcher_MSG"):
                try:
                    msg = _MSG.from_address(int(message))
                    if msg.message == WM_HOTKEY:
                        cb = self._id_to_cb.get(int(msg.wParam))
                        if cb is not None:
                            cb()
                            return True, 0
                except Exception:
                    pass
            return False, 0

    return GlobalHotkeyFilter()
