from __future__ import annotations

from PIL import Image
from PySide6.QtCore import QEvent, QObject, Qt
from PySide6.QtGui import QImage, QPixmap
from PySide6.QtWidgets import QApplication, QWidget

from ..win32_utils import apply_glass_backdrop

UI_TONE_LABELS: dict[str, str] = {
    "clear_dark": "クリアダーク (標準)",
    "frost_light": "フロストライト (明背景)",
    "crystal_blue": "クリスタルブルー (透明感重視)",
}

_TONE_PALETTES: dict[str, dict[str, str]] = {
    "clear_dark": {
        "text": "#f8fafc",
        "muted": "#cbd5e1",
        "win_bg": "rgba(16, 24, 38, 72)",
        "card_bg": "rgba(255, 255, 255, 12)",
        "btn_bg": "rgba(255, 255, 255, 16)",
        "btn_hover": "rgba(255, 255, 255, 36)",
        "btn_press": "rgba(255, 255, 255, 12)",
        "border": "rgba(255, 255, 255, 52)",
        "border_soft": "rgba(255, 255, 255, 38)",
        "border_hover": "rgba(224, 242, 254, 165)",
        "input_bg": "rgba(15, 23, 42, 78)",
        "input_focus": "rgba(15, 23, 42, 118)",
        "popup_bg": "rgba(18, 26, 42, 195)",
        "scroll_bg": "rgba(10, 16, 28, 52)",
        "status_bg": "rgba(10, 16, 28, 82)",
        "title_accent": "#e0f2fe",
        "primary_bg": "rgba(56, 189, 248, 125)",
        "primary_hover": "rgba(56, 189, 248, 175)",
        "accent_bg": "rgba(139, 92, 246, 120)",
        "accent_hover": "rgba(139, 92, 246, 170)",
    },
    "frost_light": {
        "text": "#0f172a",
        "muted": "#334155",
        "win_bg": "rgba(241, 245, 255, 115)",
        "card_bg": "rgba(255, 255, 255, 95)",
        "btn_bg": "rgba(255, 255, 255, 115)",
        "btn_hover": "rgba(255, 255, 255, 175)",
        "btn_press": "rgba(226, 232, 240, 145)",
        "border": "rgba(15, 23, 42, 42)",
        "border_soft": "rgba(15, 23, 42, 28)",
        "border_hover": "rgba(14, 165, 233, 185)",
        "input_bg": "rgba(255, 255, 255, 135)",
        "input_focus": "rgba(255, 255, 255, 195)",
        "popup_bg": "rgba(248, 250, 252, 235)",
        "scroll_bg": "rgba(226, 232, 240, 88)",
        "status_bg": "rgba(241, 245, 249, 130)",
        "title_accent": "#0369a1",
        "primary_bg": "rgba(14, 165, 233, 185)",
        "primary_hover": "rgba(2, 132, 199, 220)",
        "accent_bg": "rgba(124, 58, 237, 175)",
        "accent_hover": "rgba(109, 40, 217, 215)",
    },
    "crystal_blue": {
        "text": "#f0f9ff",
        "muted": "#bae6fd",
        "win_bg": "rgba(12, 34, 62, 62)",
        "card_bg": "rgba(186, 230, 253, 16)",
        "btn_bg": "rgba(186, 230, 253, 20)",
        "btn_hover": "rgba(186, 230, 253, 44)",
        "btn_press": "rgba(186, 230, 253, 14)",
        "border": "rgba(186, 230, 253, 72)",
        "border_soft": "rgba(186, 230, 253, 46)",
        "border_hover": "rgba(224, 242, 254, 210)",
        "input_bg": "rgba(8, 26, 50, 74)",
        "input_focus": "rgba(8, 26, 50, 118)",
        "popup_bg": "rgba(10, 30, 56, 200)",
        "scroll_bg": "rgba(8, 24, 46, 46)",
        "status_bg": "rgba(8, 24, 46, 76)",
        "title_accent": "#7dd3fc",
        "primary_bg": "rgba(56, 189, 248, 130)",
        "primary_hover": "rgba(56, 189, 248, 185)",
        "accent_bg": "rgba(99, 102, 241, 125)",
        "accent_hover": "rgba(99, 102, 241, 175)",
    },
}


def build_clear_qss(tone: str = "clear_dark") -> str:
    p = _TONE_PALETTES.get(tone, _TONE_PALETTES["clear_dark"])
    return f"""
QWidget {{
    background-color: transparent;
    color: {p["text"]};
    font-family: "Segoe UI Variable Display", "Segoe UI", "Yu Gothic UI", "Meiryo", sans-serif;
    font-size: 13px;
}}
QMainWindow, QDialog {{
    background-color: {p["win_bg"]};
}}
QWidget#glassCard {{
    background-color: {p["card_bg"]};
    border: 1px solid {p["border"]};
    border-radius: 14px;
}}
QPushButton {{
    background-color: {p["btn_bg"]};
    color: {p["text"]};
    border: 1px solid {p["border"]};
    border-radius: 10px;
    padding: 6px 12px;
    font-weight: 500;
}}
QPushButton:hover {{
    background-color: {p["btn_hover"]};
    border-color: {p["border_hover"]};
}}
QPushButton:pressed {{
    background-color: {p["btn_press"]};
}}
QPushButton:checked {{
    background-color: {p["primary_bg"]};
    border: 1px solid {p["border_hover"]};
    color: #ffffff;
    font-weight: 600;
}}
QPushButton#primaryBtn {{
    background-color: {p["primary_bg"]};
    border: 1px solid {p["border_hover"]};
    color: #ffffff;
    font-weight: 600;
}}
QPushButton#primaryBtn:hover {{
    background-color: {p["primary_hover"]};
}}
QPushButton#accentBtn {{
    background-color: {p["accent_bg"]};
    border: 1px solid {p["border_hover"]};
    color: #ffffff;
    font-weight: 600;
}}
QPushButton#accentBtn:hover {{
    background-color: {p["accent_hover"]};
}}
QPushButton#dangerBtn {{
    background-color: rgba(239, 68, 68, 145);
    border: 1px solid rgba(254, 202, 202, 190);
    color: #ffffff;
    font-weight: 600;
}}
QPushButton#dangerBtn:hover {{
    background-color: rgba(239, 68, 68, 195);
}}
QLineEdit, QSpinBox, QDoubleSpinBox, QComboBox, QTextEdit, QPlainTextEdit {{
    background-color: {p["input_bg"]};
    color: {p["text"]};
    border: 1px solid {p["border"]};
    border-radius: 8px;
    padding: 5px 9px;
}}
QLineEdit:focus, QSpinBox:focus, QComboBox:focus, QTextEdit:focus, QPlainTextEdit:focus {{
    border-color: {p["border_hover"]};
    background-color: {p["input_focus"]};
}}
QComboBox::drop-down {{
    border: none;
    width: 24px;
}}
QComboBox QAbstractItemView {{
    background-color: {p["popup_bg"]};
    color: {p["text"]};
    border: 1px solid {p["border"]};
    border-radius: 8px;
    selection-background-color: {p["primary_bg"]};
    outline: none;
}}
QCheckBox {{
    spacing: 6px;
    color: {p["text"]};
}}
QCheckBox::indicator {{
    width: 16px;
    height: 16px;
    border-radius: 5px;
    border: 1px solid {p["border"]};
    background-color: {p["btn_bg"]};
}}
QCheckBox::indicator:checked {{
    background-color: {p["primary_bg"]};
    border-color: {p["border_hover"]};
}}
QSlider::groove:horizontal {{
    height: 5px;
    border-radius: 3px;
    background: {p["border_soft"]};
}}
QSlider::handle:horizontal {{
    width: 14px;
    height: 14px;
    margin: -5px 0;
    border-radius: 7px;
    background: #38bdf8;
    border: 1px solid #e0f2fe;
}}
QToolBar {{
    background-color: {p["card_bg"]};
    border-bottom: 1px solid {p["border_soft"]};
    spacing: 5px;
    padding: 5px 8px;
}}
QStatusBar {{
    background-color: {p["status_bg"]};
    color: {p["muted"]};
    border-top: 1px solid {p["border_soft"]};
}}
QTabWidget::pane {{
    background-color: {p["input_bg"]};
    border: 1px solid {p["border_soft"]};
    border-radius: 10px;
    padding: 8px;
}}
QTabBar::tab {{
    background-color: {p["btn_bg"]};
    color: {p["muted"]};
    border: 1px solid {p["border_soft"]};
    padding: 7px 14px;
    border-top-left-radius: 8px;
    border-top-right-radius: 8px;
    margin-right: 3px;
}}
QTabBar::tab:selected {{
    background-color: {p["primary_bg"]};
    border-color: {p["border_hover"]};
    color: #ffffff;
    font-weight: 600;
}}
QGroupBox {{
    background-color: {p["card_bg"]};
    border: 1px solid {p["border_soft"]};
    border-radius: 12px;
    margin-top: 12px;
    padding: 16px 12px 10px 12px;
    font-weight: 600;
}}
QGroupBox::title {{
    subcontrol-origin: margin;
    left: 12px;
    padding: 0 6px;
    color: {p["title_accent"]};
}}
QScrollArea {{
    border: none;
    background-color: {p["scroll_bg"]};
}}
QMenu {{
    background-color: {p["popup_bg"]};
    color: {p["text"]};
    border: 1px solid {p["border"]};
    border-radius: 10px;
    padding: 5px;
}}
QMenu::item {{
    padding: 6px 18px;
    border-radius: 6px;
}}
QMenu::item:selected {{
    background-color: {p["primary_bg"]};
    color: #ffffff;
}}
QScrollBar:vertical, QScrollBar:horizontal {{
    background: transparent;
    width: 10px;
    height: 10px;
    margin: 2px;
}}
QScrollBar::handle:vertical, QScrollBar::handle:horizontal {{
    background: {p["border"]};
    border-radius: 5px;
    min-height: 24px;
    min-width: 24px;
}}
QScrollBar::handle:vertical:hover, QScrollBar::handle:horizontal:hover {{
    background: {p["border_hover"]};
}}
QScrollBar::add-line, QScrollBar::sub-line {{
    width: 0px;
    height: 0px;
}}
"""


CLEAR_GLASS_QSS = build_clear_qss("clear_dark")
DARK_QSS = CLEAR_GLASS_QSS


def apply_app_tone(tone: str = "clear_dark") -> None:
    from .icons import set_icon_tone

    set_icon_tone(tone)
    app = QApplication.instance()
    if app is not None:
        app.setStyleSheet(build_clear_qss(tone))


class _GlassShowEventFilter(QObject):
    """Re-apply Windows 11 DWM backdrop whenever a window is shown or restored from tray."""

    def __init__(self, target: QWidget, mode: str) -> None:
        super().__init__(target)
        self._target = target
        self._mode = mode

    def eventFilter(self, obj, event):
        if obj is self._target and event.type() == QEvent.Type.Show:
            try:
                apply_glass_backdrop(int(self._target.winId()), mode=self._mode)
            except Exception:
                pass
        return False


def enable_clear_window(widget: QWidget, mode: str = "acrylic") -> None:
    """Enable translucent frosted-glass backdrop (Windows 11 DWM Acrylic/Mica) on a window."""
    widget.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
    try:
        hwnd = int(widget.winId())
        apply_glass_backdrop(hwnd, mode=mode)
    except Exception:
        pass
    filt = _GlassShowEventFilter(widget, mode)
    widget.installEventFilter(filt)


def pil_to_qpixmap(img: Image.Image) -> QPixmap:
    rgba = img.convert("RGBA")
    data = rgba.tobytes("raw", "RGBA")
    qimg = QImage(data, rgba.width, rgba.height, rgba.width * 4, QImage.Format.Format_RGBA8888)
    return QPixmap.fromImage(qimg.copy())
