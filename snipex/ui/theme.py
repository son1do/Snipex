from __future__ import annotations

from PIL import Image
from PySide6.QtCore import QEvent, QObject, Qt
from PySide6.QtGui import QImage, QPixmap
from PySide6.QtWidgets import QWidget

from ..win32_utils import apply_glass_backdrop

CLEAR_GLASS_QSS = """
QWidget {
    background-color: transparent;
    color: #f8fafc;
    font-family: "Segoe UI Variable Display", "Segoe UI", "Yu Gothic UI", "Meiryo", sans-serif;
    font-size: 13px;
}
QMainWindow, QDialog {
    background-color: rgba(16, 24, 38, 72);
}
QWidget#glassCard {
    background-color: rgba(255, 255, 255, 12);
    border: 1px solid rgba(255, 255, 255, 48);
    border-radius: 14px;
}
QPushButton {
    background-color: rgba(255, 255, 255, 16);
    color: #ffffff;
    border: 1px solid rgba(255, 255, 255, 52);
    border-radius: 10px;
    padding: 7px 13px;
    font-weight: 500;
}
QPushButton:hover {
    background-color: rgba(255, 255, 255, 36);
    border-color: rgba(224, 242, 254, 160);
}
QPushButton:pressed {
    background-color: rgba(255, 255, 255, 12);
}
QPushButton:checked {
    background-color: rgba(56, 189, 248, 130);
    border: 1px solid rgba(224, 242, 254, 220);
    color: #ffffff;
    font-weight: 600;
}
QPushButton#primaryBtn {
    background-color: rgba(56, 189, 248, 125);
    border: 1px solid rgba(224, 242, 254, 200);
    color: #ffffff;
    font-weight: 600;
}
QPushButton#primaryBtn:hover {
    background-color: rgba(56, 189, 248, 175);
    border-color: rgba(240, 249, 255, 240);
}
QPushButton#accentBtn {
    background-color: rgba(139, 92, 246, 120);
    border: 1px solid rgba(237, 233, 254, 185);
    color: #ffffff;
    font-weight: 600;
}
QPushButton#accentBtn:hover {
    background-color: rgba(139, 92, 246, 170);
    border-color: rgba(245, 243, 255, 230);
}
QPushButton#dangerBtn {
    background-color: rgba(239, 68, 68, 135);
    border: 1px solid rgba(254, 202, 202, 190);
    color: #ffffff;
    font-weight: 600;
}
QPushButton#dangerBtn:hover {
    background-color: rgba(239, 68, 68, 185);
}
QLineEdit, QSpinBox, QDoubleSpinBox, QComboBox, QTextEdit, QPlainTextEdit {
    background-color: rgba(15, 23, 42, 78);
    color: #ffffff;
    border: 1px solid rgba(255, 255, 255, 52);
    border-radius: 8px;
    padding: 5px 9px;
}
QLineEdit:focus, QSpinBox:focus, QComboBox:focus, QTextEdit:focus, QPlainTextEdit:focus {
    border-color: rgba(186, 230, 253, 230);
    background-color: rgba(15, 23, 42, 118);
}
QComboBox::drop-down {
    border: none;
    width: 24px;
}
QComboBox QAbstractItemView {
    background-color: rgba(18, 26, 42, 195);
    color: #ffffff;
    border: 1px solid rgba(255, 255, 255, 58);
    border-radius: 8px;
    selection-background-color: rgba(56, 189, 248, 145);
    outline: none;
}
QCheckBox {
    spacing: 6px;
    color: #f1f5f9;
}
QCheckBox::indicator {
    width: 16px;
    height: 16px;
    border-radius: 5px;
    border: 1px solid rgba(255, 255, 255, 85);
    background-color: rgba(255, 255, 255, 14);
}
QCheckBox::indicator:checked {
    background-color: rgba(56, 189, 248, 175);
    border-color: rgba(224, 242, 254, 240);
}
QToolBar {
    background-color: rgba(255, 255, 255, 10);
    border-bottom: 1px solid rgba(255, 255, 255, 38);
    spacing: 5px;
    padding: 5px 8px;
}
QStatusBar {
    background-color: rgba(10, 16, 28, 82);
    color: #e2e8f0;
    border-top: 1px solid rgba(255, 255, 255, 32);
}
QTabWidget::pane {
    background-color: rgba(15, 23, 42, 65);
    border: 1px solid rgba(255, 255, 255, 40);
    border-radius: 10px;
    padding: 8px;
}
QTabBar::tab {
    background-color: rgba(255, 255, 255, 14);
    color: #e2e8f0;
    border: 1px solid rgba(255, 255, 255, 34);
    padding: 7px 14px;
    border-top-left-radius: 8px;
    border-top-right-radius: 8px;
    margin-right: 3px;
}
QTabBar::tab:selected {
    background-color: rgba(56, 189, 248, 135);
    border-color: rgba(224, 242, 254, 210);
    color: #ffffff;
    font-weight: 600;
}
QGroupBox {
    background-color: rgba(255, 255, 255, 9);
    border: 1px solid rgba(255, 255, 255, 42);
    border-radius: 12px;
    margin-top: 12px;
    padding: 16px 12px 10px 12px;
    font-weight: 600;
}
QGroupBox::title {
    subcontrol-origin: margin;
    left: 12px;
    padding: 0 6px;
    color: #e0f2fe;
}
QScrollArea {
    border: none;
    background-color: rgba(10, 16, 28, 52);
}
QMenu {
    background-color: rgba(18, 26, 42, 190);
    color: #ffffff;
    border: 1px solid rgba(255, 255, 255, 58);
    border-radius: 10px;
    padding: 5px;
}
QMenu::item {
    padding: 6px 18px;
    border-radius: 6px;
}
QMenu::item:selected {
    background-color: rgba(56, 189, 248, 145);
}
QScrollBar:vertical, QScrollBar:horizontal {
    background: transparent;
    width: 10px;
    height: 10px;
    margin: 2px;
}
QScrollBar::handle:vertical, QScrollBar::handle:horizontal {
    background: rgba(255, 255, 255, 55);
    border-radius: 5px;
    min-height: 24px;
    min-width: 24px;
}
QScrollBar::handle:vertical:hover, QScrollBar::handle:horizontal:hover {
    background: rgba(224, 242, 254, 150);
}
QScrollBar::add-line, QScrollBar::sub-line {
    width: 0px;
    height: 0px;
}
"""

DARK_QSS = CLEAR_GLASS_QSS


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
    # Keep filter alive as child of widget so tray hide/show cycles preserve DWM glass
    filt = _GlassShowEventFilter(widget, mode)
    widget.installEventFilter(filt)


def pil_to_qpixmap(img: Image.Image) -> QPixmap:
    rgba = img.convert("RGBA")
    data = rgba.tobytes("raw", "RGBA")
    qimg = QImage(data, rgba.width, rgba.height, rgba.width * 4, QImage.Format.Format_RGBA8888)
    return QPixmap.fromImage(qimg.copy())
