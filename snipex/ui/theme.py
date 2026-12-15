from __future__ import annotations

from PIL import Image
from PySide6.QtCore import Qt
from PySide6.QtGui import QImage, QPixmap
from PySide6.QtWidgets import QApplication, QWidget

UI_TONE_LABELS: dict[str, str] = {
    "clear_dark": "クリアダーク (背景透過)",
    "frost_light": "フロストライト (明背景透過)",
    "crystal_blue": "クリスタルブルー (超高透過)",
}

_TONE_PALETTES: dict[str, dict[str, str]] = {
    "clear_dark": {
        "text": "#ffffff",
        "muted": "#e2e8f0",
        "root_bg": "rgba(12, 18, 30, 42)",
        "dialog_bg": "rgba(14, 22, 36, 128)",
        "card_bg": "rgba(15, 23, 42, 46)",
        "btn_bg": "rgba(15, 23, 42, 92)",
        "btn_hover": "rgba(30, 41, 59, 138)",
        "btn_press": "rgba(15, 23, 42, 68)",
        "border": "rgba(255, 255, 255, 72)",
        "border_soft": "rgba(255, 255, 255, 44)",
        "border_hover": "rgba(224, 242, 254, 200)",
        "input_bg": "rgba(15, 23, 42, 96)",
        "input_focus": "rgba(15, 23, 42, 145)",
        "popup_bg": "rgba(15, 23, 42, 210)",
        "scroll_bg": "transparent",
        "status_bg": "rgba(10, 16, 28, 68)",
        "title_accent": "#e0f2fe",
        "primary_bg": "rgba(56, 189, 248, 135)",
        "primary_hover": "rgba(56, 189, 248, 190)",
        "accent_bg": "rgba(139, 92, 246, 130)",
        "accent_hover": "rgba(139, 92, 246, 185)",
    },
    "frost_light": {
        "text": "#0f172a",
        "muted": "#1e293b",
        "root_bg": "rgba(248, 250, 255, 62)",
        "dialog_bg": "rgba(248, 250, 255, 155)",
        "card_bg": "rgba(255, 255, 255, 72)",
        "btn_bg": "rgba(255, 255, 255, 118)",
        "btn_hover": "rgba(255, 255, 255, 178)",
        "btn_press": "rgba(226, 232, 240, 135)",
        "border": "rgba(15, 23, 42, 54)",
        "border_soft": "rgba(15, 23, 42, 34)",
        "border_hover": "rgba(14, 165, 233, 205)",
        "input_bg": "rgba(255, 255, 255, 135)",
        "input_focus": "rgba(255, 255, 255, 200)",
        "popup_bg": "rgba(248, 250, 252, 235)",
        "scroll_bg": "transparent",
        "status_bg": "rgba(241, 245, 249, 95)",
        "title_accent": "#0369a1",
        "primary_bg": "rgba(14, 165, 233, 185)",
        "primary_hover": "rgba(2, 132, 199, 225)",
        "accent_bg": "rgba(124, 58, 237, 175)",
        "accent_hover": "rgba(109, 40, 217, 220)",
    },
    "crystal_blue": {
        "text": "#f0f9ff",
        "muted": "#e0f2fe",
        "root_bg": "rgba(10, 32, 60, 34)",
        "dialog_bg": "rgba(10, 32, 60, 118)",
        "card_bg": "rgba(186, 230, 253, 18)",
        "btn_bg": "rgba(12, 38, 72, 86)",
        "btn_hover": "rgba(24, 62, 108, 132)",
        "btn_press": "rgba(12, 38, 72, 62)",
        "border": "rgba(186, 230, 253, 96)",
        "border_soft": "rgba(186, 230, 253, 56)",
        "border_hover": "rgba(224, 242, 254, 225)",
        "input_bg": "rgba(8, 26, 50, 88)",
        "input_focus": "rgba(8, 26, 50, 138)",
        "popup_bg": "rgba(10, 30, 56, 205)",
        "scroll_bg": "transparent",
        "status_bg": "rgba(8, 24, 46, 58)",
        "title_accent": "#7dd3fc",
        "primary_bg": "rgba(56, 189, 248, 135)",
        "primary_hover": "rgba(56, 189, 248, 190)",
        "accent_bg": "rgba(99, 102, 241, 130)",
        "accent_hover": "rgba(99, 102, 241, 185)",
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
QMainWindow {{
    background: transparent;
}}
QWidget#glassRoot {{
    background-color: {p["root_bg"]};
    border: 1.5px solid {p["border"]};
    border-radius: 14px;
}}
QDialog {{
    background-color: {p["dialog_bg"]};
    border: 1px solid {p["border"]};
    border-radius: 12px;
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
    border-bottom-left-radius: 14px;
    border-bottom-right-radius: 14px;
}}
QTabWidget::pane {{
    background-color: {p["card_bg"]};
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
    background: {p["scroll_bg"]};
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


def enable_clear_window(widget: QWidget, mode: str = "acrylic") -> None:
    """Enable safe background transparency matching the window's frame type.

    - Frameless windows: WA_TranslucentBackground for true alpha-transparent glass.
    - Standard framed dialogs: never set WA_TranslucentBackground (breaks Win32 rendering);
      use window opacity + Windows 11 DWM backdrop instead.
    """
    is_frameless = bool(widget.windowFlags() & Qt.WindowType.FramelessWindowHint)
    if is_frameless:
        widget.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        widget.setAutoFillBackground(False)
    else:
        widget.setWindowOpacity(0.92)
        try:
            from ..win32_utils import apply_glass_backdrop

            apply_glass_backdrop(int(widget.winId()), mode=mode)
        except Exception:
            pass


def pil_to_qpixmap(img: Image.Image) -> QPixmap:
    rgba = img.convert("RGBA")
    data = rgba.tobytes("raw", "RGBA")
    qimg = QImage(data, rgba.width, rgba.height, rgba.width * 4, QImage.Format.Format_RGBA8888)
    return QPixmap.fromImage(qimg.copy())
