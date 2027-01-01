from __future__ import annotations

from PySide6.QtCore import QByteArray, Qt
from PySide6.QtGui import QIcon, QPainter, QPixmap
from PySide6.QtSvg import QSvgRenderer

_SVG_PATHS: dict[str, str] = {
    "camera": (
        '<path d="M4 8.5A2.5 2.5 0 0 1 6.5 6h2l1.2-1.8A1.5 1.5 0 0 1 11 3.5h2'
        'a1.5 1.5 0 0 1 1.3.7L15.5 6h2A2.5 2.5 0 0 1 20 8.5v9a2.5 2.5 0 0 1-2.5 2.5h-11'
        'A2.5 2.5 0 0 1 4 17.5z"/>'
        '<circle cx="12" cy="13" r="3.5"/>'
    ),
    "repeat": (
        '<path d="M17 2l4 4-4 4"/>'
        '<path d="M3 11V9a4 4 0 0 1 4-4h14"/>'
        '<path d="M7 22l-4-4 4-4"/>'
        '<path d="M21 13v2a4 4 0 0 1-4 4H3"/>'
    ),
    "scroll": (
        '<rect x="5" y="3" width="14" height="18" rx="2.5"/>'
        '<path d="M9 8h6M9 12h6M12 15v3m0 0l-2-2m2 2l2-2"/>'
    ),
    "timer": (
        '<circle cx="12" cy="13" r="7.5"/>'
        '<path d="M12 9v4l2.5 1.5M9.5 3h5M12 3v2.5"/>'
    ),
    "ocr": (
        '<path d="M4 7V5a1 1 0 0 1 1-1h2M20 7V5a1 1 0 0 0-1-1h-2'
        'M4 17v2a1 1 0 0 0 1 1h2M20 17v2a1 1 0 0 1-1 1h-2"/>'
        '<path d="M8 9h8M8 12h8M8 15h5"/>'
    ),
    "qr": (
        '<rect x="4" y="4" width="6" height="6" rx="1"/>'
        '<rect x="14" y="4" width="6" height="6" rx="1"/>'
        '<rect x="4" y="14" width="6" height="6" rx="1"/>'
        '<path d="M14 14h2v2h-2zM18 14h2v6h-6v-2h4z"/>'
    ),
    "settings": (
        '<circle cx="12" cy="12" r="3"/>'
        '<path d="M12 2.5v2.2M12 19.3v2.2M4.9 4.9l1.6 1.6M17.5 17.5l1.6 1.6'
        'M2.5 12h2.2M19.3 12h2.2M4.9 19.1l1.6-1.6M17.5 6.5l1.6-1.6"/>'
    ),
    "select": '<path d="M5 3l14 8-6.5 1.8L10 19.5z"/>',
    "arrow": '<path d="M5 19L19 5M11 5h8v8"/>',
    "rect": '<rect x="4" y="5" width="16" height="14" rx="2"/>',
    "rect_text": (
        '<rect x="3.5" y="7" width="17" height="12" rx="2"/>'
        '<path d="M8 4h8M12 4v3"/>'
    ),
    "text": '<path d="M5 6V4h14v2M12 4v16M9 20h6"/>',
    "mosaic": (
        '<rect x="4" y="4" width="5" height="5" rx="0.8"/>'
        '<rect x="10" y="10" width="4" height="4" rx="0.8"/>'
        '<rect x="15" y="4" width="5" height="5" rx="0.8"/>'
        '<rect x="4" y="15" width="5" height="5" rx="0.8"/>'
        '<rect x="15" y="15" width="5" height="5" rx="0.8"/>'
    ),
    "blur": (
        '<circle cx="12" cy="12" r="7.5" stroke-dasharray="2.5 2.5"/>'
        '<circle cx="12" cy="12" r="3.5"/>'
    ),
    "blackout": '<rect x="4" y="6" width="16" height="12" rx="2" fill="currentColor"/>',
    "spotlight": (
        '<circle cx="12" cy="12" r="8"/>'
        '<circle cx="12" cy="12" r="3.5"/>'
    ),
    "undo": '<path d="M9 7L4 12l5 5"/><path d="M4 12h11a5 5 0 0 1 0 10h-2"/>',
    "redo": '<path d="M15 7l5 5-5 5"/><path d="M20 12H9a5 5 0 0 0 0 10h2"/>',
    "shield": '<path d="M12 3l7 3v5c0 5-3.2 8.4-7 10-3.8-1.6-7-5-7-10V6z"/>',
    "sparkles": (
        '<path d="M12 3l1.8 4.8L18.5 9.5l-4.7 1.7L12 16l-1.8-4.8-4.7-1.7 4.7-1.7z"/>'
        '<path d="M18.5 15l.8 2 2 .8-2 .8-.8 2-.8-2-2-.8 2-.8z"/>'
    ),
    "copy": (
        '<rect x="9" y="9" width="11" height="11" rx="2"/>'
        '<path d="M5 15H4a1.5 1.5 0 0 1-1.5-1.5v-9A1.5 1.5 0 0 1 4 3h9a1.5 1.5 0 0 1 1.5 1.5V5"/>'
    ),
    "save": (
        '<path d="M5 4h11l4 4v11a1.5 1.5 0 0 1-1.5 1.5h-13A1.5 1.5 0 0 1 4 19.5v-14A1.5 1.5 0 0 1 5 4z"/>'
        '<path d="M8 4v5h7V4M8 20v-6h8v6"/>'
    ),
    "trash": (
        '<path d="M4 7h16M9 7V4.5h6V7M6.5 7l1 13h9l1-13M10 11v6M14 11v6"/>'
    ),
    "close": '<path d="M6 6l12 12M18 6L6 18"/>',
    "panel": '<rect x="3.5" y="4.5" width="17" height="15" rx="2"/><path d="M14.5 4.5v15"/>',
    "zoom_in": '<circle cx="11" cy="11" r="6.5"/><path d="M20 20l-4.3-4.3M11 8v6M8 11h6"/>',
    "zoom_out": '<circle cx="11" cy="11" r="6.5"/><path d="M20 20l-4.3-4.3M8 11h6"/>',
    "crop": '<path d="M6 2v14a2 2 0 0 0 2 2h14"/><path d="M18 22V8a2 2 0 0 0-2-2H2"/>',
    "trim": '<path d="M4 9h16M4 15h16M9 4v16M15 4v16"/>',
    "record": '<circle cx="12" cy="12" r="8"/><circle cx="12" cy="12" r="3.5" fill="currentColor"/>',
    "layers_up": '<path d="M12 4l8 5-8 5-8-5z"/><path d="M4 14l8 5 8-5"/>',
    "layers_down": '<path d="M4 10l8 5 8-5"/><path d="M12 19l-8-5m8 5l8-5"/>',
    "duplicate": '<rect x="8" y="8" width="12" height="12" rx="2"/><path d="M4 16V6a2 2 0 0 1 2-2h10"/>',
    "dock": '<rect x="3" y="8" width="18" height="8" rx="4"/><circle cx="8" cy="12" r="1"/><circle cx="12" cy="12" r="1"/><circle cx="16" cy="12" r="1"/>',
    "minimize": '<path d="M5 12h14"/>',
    "maximize": '<rect x="5" y="5" width="14" height="14" rx="2"/>',
    "clipboard_in": '<path d="M12 3v12m0 0l-4-4m4 4l4-4"/><path d="M4 17v2a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2v-2"/>',
    "pen": '<path d="M16.5 3.5a2.1 2.1 0 0 1 3 3L7 19l-4 1 1-4z"/>',
    "eraser": '<path d="m7 21-4.3-4.3c-1-1-1-2.5 0-3.4l9.6-9.6c1-1 2.5-1 3.4 0l5.6 5.6c1 1 1 2.5 0 3.4L13 21"/><path d="M22 21H7"/><path d="m5 11 9 9"/>',
    "highlighter": '<path d="M9 11l-6 6v3h9l3-3"/><path d="M22 12l-4.6 4.6a2 2 0 0 1-2.8 0l-5.2-5.2a2 2 0 0 1 0-2.8L14 4"/>',
    "rotate_left": '<path d="M3 12a9 9 0 1 0 3-6.7L3 8"/><path d="M3 3v5h5"/>',
    "rotate_right": '<path d="M21 12a9 9 0 1 1-3-6.7L21 8"/><path d="M21 3v5h-5"/>',
    "flip_h": '<path d="M12 3v18M8 7l-5 5 5 5V7zM16 7l5 5-5 5V7z"/>',
    "flip_v": '<path d="M3 12h18M7 8l5-5 5 5H7zM7 16l5 5 5-5H7z"/>',
    "folder": '<path d="M3 7a2 2 0 0 1 2-2h4l2 2h8a2 2 0 0 1 2 2v8a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2z"/>',
    "history": '<circle cx="12" cy="12" r="8.5"/><path d="M12 7.5V12l3 2"/>',
    "ellipse": '<ellipse cx="12" cy="12" rx="8.5" ry="6"/>',
    "callout": '<path d="M4 6a2 2 0 0 1 2-2h12a2 2 0 0 1 2 2v8a2 2 0 0 1-2 2h-6l-4 4v-4H6a2 2 0 0 1-2-2z"/>',
    "mosaic_brush": '<path d="M4 18c2-4 5-6 8-6s4-3 8-6"/><rect x="4" y="4" width="4" height="4" fill="currentColor"/><rect x="9" y="4" width="4" height="4"/>',
    "expand": '<path d="M4 9V4h5M20 9V4h-5M4 15v5h5M20 15v5h-5"/>',
}

_ICON_CACHE: dict[tuple[str, str, int], QIcon] = {}
_CURRENT_TONE: str = "clear_dark"


def set_icon_tone(tone: str) -> None:
    global _CURRENT_TONE
    _CURRENT_TONE = tone or "clear_dark"


def get_default_icon_color(tone: str | None = None) -> str:
    t = tone or _CURRENT_TONE
    return "#1e293b" if t == "frost_light" else "#e2e8f0"


def svg_icon(name: str, color: str | None = None, size: int = 18) -> QIcon:
    """Render a crisp monoline SVG icon (1.75px stroke) into a QIcon with caching."""
    resolved_color = color or get_default_icon_color()
    key = (name, resolved_color, size)
    cached = _ICON_CACHE.get(key)
    if cached is not None:
        return cached

    body = _SVG_PATHS.get(name, _SVG_PATHS["rect"])
    svg = (
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{size}" height="{size}" '
        f'viewBox="0 0 24 24" fill="none" stroke="{resolved_color}" stroke-width="1.75" '
        f'stroke-linecap="round" stroke-linejoin="round">{body}</svg>'
    )
    renderer = QSvgRenderer(QByteArray(svg.encode("utf-8")))
    # Render at 2x for crisp HiDPI scaling
    px = size * 2
    pm = QPixmap(px, px)
    pm.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pm)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    renderer.render(painter)
    painter.end()
    pm.setDevicePixelRatio(2.0)

    icon = QIcon(pm)
    _ICON_CACHE[key] = icon
    return icon
