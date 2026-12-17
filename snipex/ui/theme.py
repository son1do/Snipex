from __future__ import annotations

from PIL import Image
from PySide6.QtCore import QEasingCurve, QPropertyAnimation, Qt
from PySide6.QtGui import QImage, QPixmap
from PySide6.QtWidgets import QApplication, QWidget

UI_TONE_LABELS: dict[str, str] = {
    "clear_dark": "ブラック (ほどよい透過・標準)",
    "frost_light": "ライト (ほどよい透過)",
    "crystal_blue": "ブルー (ほどよい透過)",
}

_TONE_PALETTES: dict[str, dict[str, str]] = {
    "clear_dark": {
        "text": "#f5f5f7",
        "muted": "#a1a1aa",
        "root_bg": "rgba(10, 10, 12, 204)",
        "dialog_bg": "rgba(12, 12, 14, 228)",
        "card_bg": "rgba(20, 20, 24, 178)",
        "btn_bg": "rgba(30, 30, 35, 208)",
        "btn_hover": "rgba(46, 46, 54, 232)",
        "btn_press": "rgba(22, 22, 26, 220)",
        "border": "rgba(255, 255, 255, 44)",
        "border_soft": "rgba(255, 255, 255, 26)",
        "border_hover": "rgba(255, 255, 255, 130)",
        "input_bg": "rgba(8, 8, 10, 214)",
        "input_focus": "rgba(8, 8, 10, 242)",
        "popup_bg": "rgba(14, 14, 16, 244)",
        "scroll_bg": "rgba(8, 8, 10, 184)",
        "status_bg": "rgba(8, 8, 10, 212)",
        "title_accent": "#e4e4e7",
        "primary_bg": "rgba(37, 99, 235, 225)",
        "primary_hover": "rgba(59, 130, 246, 245)",
        "accent_bg": "rgba(124, 58, 237, 220)",
        "accent_hover": "rgba(139, 92, 246, 245)",
        "titlebar_bg": "rgba(14, 14, 17, 214)",
        "pill_bg": "rgba(10, 10, 12, 206)",
        "chip_bg": "rgba(255, 255, 255, 16)",
        "accent_line": "#60a5fa",
        "tool_checked_bg": "rgba(255, 255, 255, 34)",
    },
    "frost_light": {
        "text": "#0f172a",
        "muted": "#334155",
        "root_bg": "rgba(244, 247, 252, 226)",
        "dialog_bg": "rgba(244, 247, 252, 242)",
        "card_bg": "rgba(255, 255, 255, 210)",
        "btn_bg": "rgba(255, 255, 255, 225)",
        "btn_hover": "rgba(241, 245, 249, 248)",
        "btn_press": "rgba(226, 232, 240, 235)",
        "border": "rgba(15, 23, 42, 58)",
        "border_soft": "rgba(15, 23, 42, 34)",
        "border_hover": "rgba(14, 165, 233, 215)",
        "input_bg": "rgba(255, 255, 255, 235)",
        "input_focus": "rgba(255, 255, 255, 250)",
        "popup_bg": "rgba(248, 250, 252, 248)",
        "scroll_bg": "rgba(232, 238, 248, 208)",
        "status_bg": "rgba(241, 245, 249, 225)",
        "title_accent": "#0369a1",
        "primary_bg": "rgba(14, 165, 233, 225)",
        "primary_hover": "rgba(2, 132, 199, 245)",
        "accent_bg": "rgba(124, 58, 237, 215)",
        "accent_hover": "rgba(109, 40, 217, 240)",
        "titlebar_bg": "rgba(232, 238, 248, 234)",
        "pill_bg": "rgba(248, 250, 252, 235)",
        "chip_bg": "rgba(15, 23, 42, 14)",
        "accent_line": "#0284c7",
        "tool_checked_bg": "rgba(14, 165, 233, 42)",
    },
    "crystal_blue": {
        "text": "#f0f9ff",
        "muted": "#bae6fd",
        "root_bg": "rgba(14, 30, 54, 208)",
        "dialog_bg": "rgba(14, 30, 54, 232)",
        "card_bg": "rgba(22, 46, 78, 178)",
        "btn_bg": "rgba(28, 56, 94, 210)",
        "btn_hover": "rgba(38, 74, 122, 235)",
        "btn_press": "rgba(20, 42, 72, 215)",
        "border": "rgba(125, 211, 252, 96)",
        "border_soft": "rgba(125, 211, 252, 56)",
        "border_hover": "rgba(186, 230, 253, 225)",
        "input_bg": "rgba(10, 24, 46, 222)",
        "input_focus": "rgba(10, 24, 46, 245)",
        "popup_bg": "rgba(12, 28, 52, 245)",
        "scroll_bg": "rgba(10, 24, 44, 188)",
        "status_bg": "rgba(10, 24, 44, 216)",
        "title_accent": "#7dd3fc",
        "primary_bg": "rgba(14, 165, 233, 220)",
        "primary_hover": "rgba(56, 189, 248, 245)",
        "accent_bg": "rgba(99, 102, 241, 215)",
        "accent_hover": "rgba(129, 140, 248, 240)",
        "titlebar_bg": "rgba(16, 36, 66, 218)",
        "pill_bg": "rgba(12, 28, 52, 208)",
        "chip_bg": "rgba(125, 211, 252, 24)",
        "accent_line": "#7dd3fc",
        "tool_checked_bg": "rgba(56, 189, 248, 64)",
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
QWidget#glassTitleBar {{
    background-color: {p["titlebar_bg"]};
    border-top: 1px solid rgba(255, 255, 255, 22);
    border-bottom: 1px solid {p["border_soft"]};
    border-top-left-radius: 14px;
    border-top-right-radius: 14px;
}}
QScrollArea#inspectorScroll {{
    background-color: {p["scroll_bg"]};
    border-left: 1px solid {p["border_soft"]};
    border-right: 1px solid {p["border_soft"]};
}}
QFrame#editorToolbar {{
    background-color: {p["card_bg"]};
    border-bottom: 1px solid {p["border_soft"]};
}}
QFrame#toolPillGroup {{
    background-color: rgba(255, 255, 255, 10);
    border: 1px solid {p["border_soft"]};
    border-radius: 9px;
}}
QFrame#editorToolbar QPushButton {{
    min-width: 0px;
    padding: 3px 5px;
    font-size: 11px;
    border-radius: 7px;
    border-bottom: 2px solid transparent;
}}
QFrame#editorToolbar QPushButton:checked {{
    background-color: {p["tool_checked_bg"]};
    color: {p["text"]};
    border: 1px solid {p["border_hover"]};
    border-bottom: 2.5px solid {p["accent_line"]};
    font-weight: 700;
}}
QLabel#presetBar {{
    background-color: {p["card_bg"]};
    color: {p["title_accent"]};
    border-bottom: 1px solid {p["border_soft"]};
    padding: 4px 10px;
    font-size: 11px;
}}
QFrame#cropConfirmBar {{
    background-color: {p["pill_bg"]};
    border-top: 1px solid {p["border_hover"]};
}}
QFrame#zoomPill {{
    background-color: {p["pill_bg"]};
    border: 1px solid {p["border"]};
    border-radius: 16px;
}}
QLabel#statusChip {{
    background-color: {p["chip_bg"]};
    color: {p["text"]};
    border: 1px solid {p["border_soft"]};
    border-radius: 9px;
    padding: 0 9px;
    font-size: 11px;
    margin: 0;
}}
QScrollArea#inspectorScroll {{
    background-color: {p["card_bg"]};
    border-left: 1px solid {p["border_soft"]};
}}
QFrame#inspectorPanel {{
    background-color: {p["card_bg"]};
    border-left: 1px solid {p["border_soft"]};
    border-right: 1px solid {p["border_soft"]};
}}
QFrame#inspectorTabBar {{
    background-color: {p["pill_bg"]};
    border: 1px solid {p["border_soft"]};
    border-radius: 10px;
}}
QPushButton#inspectorTabBtn {{
    background-color: transparent;
    color: {p["muted"]};
    border: none;
    border-bottom: 2px solid transparent;
    border-radius: 7px;
    padding: 5px 4px 4px 4px;
    font-size: 11px;
    font-weight: 600;
}}
QPushButton#inspectorTabBtn:hover {{
    color: {p["text"]};
    background-color: rgba(148, 163, 184, 28);
    border-bottom: 2px solid {p["border_hover"]};
}}
QPushButton#inspectorTabBtn:checked {{
    background-color: {p["primary_bg"]};
    color: #ffffff;
    border: 1px solid {p["border_hover"]};
    border-bottom: 2px solid #7dd3fc;
}}
QFrame#inspectorCard {{
    background-color: {p["chip_bg"]};
    border: 1px solid {p["border_soft"]};
    border-radius: 10px;
}}
QLabel#inspectorCardTitle {{
    color: {p["title_accent"]};
    font-size: 11.5px;
    font-weight: 700;
    min-height: 18px;
    padding: 1px 0;
    border: none;
    background: transparent;
}}
QFrame#exportFooterCard {{
    background-color: {p["pill_bg"]};
    border-top: 1px solid {p["border"]};
}}
QLabel#sectionTitle {{
    color: {p["title_accent"]};
    font-size: 11px;
    font-weight: 700;
    border: none;
    background: transparent;
}}
QPushButton#accordionHeader {{
    text-align: left;
    padding: 0 2px;
    border: none;
    background: transparent;
    color: {p["title_accent"]};
    font-size: 11px;
    font-weight: 700;
}}
QPushButton#accordionHeader:hover {{
    color: {p["text"]};
    background: transparent;
}}
QFrame#historyDrawer {{
    background-color: {p["card_bg"]};
    border: 1px solid {p["border_soft"]};
    border-radius: 10px;
}}
QFrame#historyRowCard {{
    background-color: {p["chip_bg"]};
    border: 1px solid {p["border_soft"]};
    border-radius: 7px;
}}
QLabel#mutedLabel {{
    color: {p["muted"]};
    font-size: 11px;
    border: none;
    background: transparent;
}}
QPushButton#compactBtn {{
    font-size: 11px;
    padding: 2px 8px;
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
    border: 1px solid rgba(255, 255, 255, 195);
}}
QPushButton#accentBtn {{
    background-color: {p["accent_bg"]};
    border: 1px solid {p["border_hover"]};
    color: #ffffff;
    font-weight: 600;
}}
QPushButton#accentBtn:hover {{
    background-color: {p["accent_hover"]};
    border: 1px solid rgba(255, 255, 255, 195);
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
QComboBox {{
    padding-right: 24px;
}}
QComboBox::drop-down {{
    subcontrol-origin: padding;
    subcontrol-position: top right;
    border: none;
    border-left: 1px solid {p["border_soft"]};
    width: 22px;
}}
QComboBox::down-arrow {{
    width: 0px;
    height: 0px;
    border-left: 4px solid transparent;
    border-right: 4px solid transparent;
    border-top: 5px solid {p["muted"]};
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
QStatusBar, QFrame#editorStatusBar {{
    background-color: {p["status_bg"]};
    color: {p["muted"]};
    border-top: 1px solid {p["border_soft"]};
    border-bottom-left-radius: 14px;
    border-bottom-right-radius: 14px;
    min-height: 34px;
}}
QStatusBar::item {{
    border: none;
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
            from .icons import get_default_icon_color

            is_dark = get_default_icon_color() != "#1e293b"
            apply_glass_backdrop(int(widget.winId()), mode=mode, dark=is_dark)
        except Exception:
            pass


def fade_in_dialog(widget: QWidget, target_opacity: float = 0.92, duration_ms: int = 140) -> None:
    """Smoothly fade a dialog's windowOpacity from 0 to target_opacity (#27)."""
    app = QApplication.instance()
    if app is not None and app.platformName().lower() == "offscreen":
        widget.setWindowOpacity(target_opacity)
        return
    widget.setWindowOpacity(0.0)
    anim = QPropertyAnimation(widget, b"windowOpacity", widget)
    anim.setDuration(max(40, int(duration_ms)))
    anim.setStartValue(0.0)
    anim.setEndValue(float(target_opacity))
    anim.setEasingCurve(QEasingCurve.Type.OutCubic)
    widget._fade_in_anim = anim
    anim.start()


def pil_to_qpixmap(img: Image.Image) -> QPixmap:
    rgba = img.convert("RGBA")
    data = rgba.tobytes("raw", "RGBA")
    qimg = QImage(data, rgba.width, rgba.height, rgba.width * 4, QImage.Format.Format_RGBA8888)
    return QPixmap.fromImage(qimg.copy())
