from __future__ import annotations

from PIL import Image
from PySide6.QtCore import QEvent, QObject, Qt
from PySide6.QtGui import QImage, QPixmap
from PySide6.QtWidgets import QWidget

from ..win32_utils import apply_glass_backdrop

CLEAR_GLASS_QSS = """
QWidget {
    background-color: transparent;
    color: #f1f5f9;
    font-family: "Segoe UI Variable Display", "Segoe UI", "Yu Gothic UI", "Meiryo", sans-serif;
    font-size: 13px;
}
QMainWindow, QDialog {
    background-color: rgba(16, 22, 34, 155);
}
QWidget#glassCard {
    background-color: rgba(255, 255, 255, 14);
    border: 1px solid rgba(255, 255, 255, 36);
    border-radius: 14px;
}
QPushButton {
    background-color: rgba(255, 255, 255, 20);
    color: #f8fafc;
    border: 1px solid rgba(255, 255, 255, 42);
    border-radius: 10px;
    padding: 7px 13px;
    font-weight: 500;
}
QPushButton:hover {
    background-color: rgba(255, 255, 255, 38);
    border-color: rgba(186, 230, 253, 130);
}
QPushButton:pressed {
    background-color: rgba(255, 255, 255, 14);
}
QPushButton:checked {
    background-color: rgba(56, 189, 248, 165);
    border: 1px solid rgba(186, 230, 253, 210);
    color: #ffffff;
    font-weight: 600;
}
QPushButton#primaryBtn {
    background-color: rgba(56, 189, 248, 155);
    border: 1px solid rgba(186, 230, 253, 190);
    color: #ffffff;
    font-weight: 600;
}
QPushButton#primaryBtn:hover {
    background-color: rgba(56, 189, 248, 205);
    border-color: rgba(224, 242, 254, 230);
}
QPushButton#accentBtn {
    background-color: rgba(139, 92, 246, 150);
    border: 1px solid rgba(221, 214, 254, 175);
    color: #ffffff;
    font-weight: 600;
}
QPushButton#accentBtn:hover {
    background-color: rgba(139, 92, 246, 200);
    border-color: rgba(237, 233, 254, 220);
}
QPushButton#dangerBtn {
    background-color: rgba(239, 68, 68, 165);
    border: 1px solid rgba(254, 202, 202, 180);
    color: #ffffff;
    font-weight: 600;
}
QPushButton#dangerBtn:hover {
    background-color: rgba(239, 68, 68, 210);
}
QLineEdit, QSpinBox, QDoubleSpinBox, QComboBox, QTextEdit, QPlainTextEdit {
    background-color: rgba(15, 23, 42, 135);
    color: #f8fafc;
    border: 1px solid rgba(255, 255, 255, 42);
    border-radius: 8px;
    padding: 5px 9px;
}
QLineEdit:focus, QSpinBox:focus, QComboBox:focus, QTextEdit:focus, QPlainTextEdit:focus {
    border-color: rgba(125, 211, 252, 220);
    background-color: rgba(15, 23, 42, 175);
}
QComboBox::drop-down {
    border: none;
    width: 24px;
}
QComboBox QAbstractItemView {
    background-color: rgba(18, 24, 38, 240);
    color: #f8fafc;
    border: 1px solid rgba(255, 255, 255, 48);
    border-radius: 8px;
    selection-background-color: rgba(56, 189, 248, 160);
    outline: none;
}
QCheckBox {
    spacing: 6px;
    color: #e2e8f0;
}
QCheckBox::indicator {
    width: 16px;
    height: 16px;
    border-radius: 5px;
    border: 1px solid rgba(255, 255, 255, 65);
    background-color: rgba(255, 255, 255, 16);
}
QCheckBox::indicator:checked {
    background-color: rgba(56, 189, 248, 200);
    border-color: rgba(186, 230, 253, 230);
}
QToolBar {
    background-color: rgba(255, 255, 255, 14);
    border-bottom: 1px solid rgba(255, 255, 255, 30);
    spacing: 5px;
    padding: 5px 8px;
}
QStatusBar {
    background-color: rgba(10, 15, 26, 160);
    color: #cbd5e1;
    border-top: 1px solid rgba(255, 255, 255, 26);
}
QTabWidget::pane {
    background-color: rgba(15, 23, 42, 120);
    border: 1px solid rgba(255, 255, 255, 32);
    border-radius: 10px;
    padding: 8px;
}
QTabBar::tab {
    background-color: rgba(255, 255, 255, 16);
    color: #cbd5e1;
    border: 1px solid rgba(255, 255, 255, 26);
    padding: 7px 14px;
    border-top-left-radius: 8px;
    border-top-right-radius: 8px;
    margin-right: 3px;
}
QTabBar::tab:selected {
    background-color: rgba(56, 189, 248, 165);
    border-color: rgba(186, 230, 253, 190);
    color: #ffffff;
    font-weight: 600;
}
QGroupBox {
    background-color: rgba(255, 255, 255, 12);
    border: 1px solid rgba(255, 255, 255, 32);
    border-radius: 12px;
    margin-top: 12px;
    padding: 16px 12px 10px 12px;
    font-weight: 600;
}
QGroupBox::title {
    subcontrol-origin: margin;
    left: 12px;
    padding: 0 6px;
    color: #bae6fd;
}
QScrollArea {
    border: none;
    background-color: rgba(8, 12, 22, 145);
}
QMenu {
    background-color: rgba(18, 24, 38, 235);
    color: #f8fafc;
    border: 1px solid rgba(255, 255, 255, 45);
    border-radius: 10px;
    padding: 5px;
}
QMenu::item {
    padding: 6px 18px;
    border-radius: 6px;
}
QMenu::item:selected {
    background-color: rgba(56, 189, 248, 155);
}
QScrollBar:vertical, QScrollBar:horizontal {
    background: transparent;
    width: 10px;
    height: 10px;
    margin: 2px;
}
QScrollBar::handle:vertical, QScrollBar::handle:horizontal {
    background: rgba(255, 255, 255, 48);
    border-radius: 5px;
    min-height: 24px;
    min-width: 24px;
}
QScrollBar::handle:vertical:hover, QScrollBar::handle:horizontal:hover {
    background: rgba(186, 230, 253, 120);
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
