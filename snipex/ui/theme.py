from __future__ import annotations

from PIL import Image
from PySide6.QtGui import QImage, QPixmap

DARK_QSS = """
QWidget {
    background-color: #16181f;
    color: #e8ecf4;
    font-family: "Segoe UI", "Yu Gothic UI", "Meiryo", sans-serif;
    font-size: 13px;
}
QMainWindow, QDialog {
    background-color: #16181f;
}
QPushButton {
    background-color: #232734;
    color: #e8ecf4;
    border: 1px solid #32384a;
    border-radius: 6px;
    padding: 6px 12px;
    font-weight: 500;
}
QPushButton:hover {
    background-color: #2d3345;
    border-color: #4c5775;
}
QPushButton:pressed {
    background-color: #1c202b;
}
QPushButton:checked {
    background-color: #2563eb;
    border-color: #3b82f6;
    color: #ffffff;
}
QPushButton#primaryBtn {
    background-color: #2563eb;
    border-color: #3b82f6;
    color: #ffffff;
    font-weight: 600;
}
QPushButton#primaryBtn:hover {
    background-color: #1d4ed8;
}
QPushButton#accentBtn {
    background-color: #7c3aed;
    border-color: #8b5cf6;
    color: #ffffff;
    font-weight: 600;
}
QPushButton#accentBtn:hover {
    background-color: #6d28d9;
}
QPushButton#dangerBtn {
    background-color: #b91c1c;
    border-color: #dc2626;
    color: #ffffff;
}
QLineEdit, QSpinBox, QDoubleSpinBox, QComboBox, QTextEdit, QPlainTextEdit {
    background-color: #1e222d;
    color: #e8ecf4;
    border: 1px solid #343b4e;
    border-radius: 5px;
    padding: 5px 8px;
}
QLineEdit:focus, QComboBox:focus, QTextEdit:focus, QPlainTextEdit:focus {
    border-color: #3b82f6;
}
QComboBox::drop-down {
    border: none;
    width: 22px;
}
QToolBar {
    background-color: #1b1f2a;
    border-bottom: 1px solid #2b3142;
    spacing: 4px;
    padding: 4px 6px;
}
QStatusBar {
    background-color: #12141a;
    color: #9ca3af;
    border-top: 1px solid #252a38;
}
QTabWidget::pane {
    border: 1px solid #2b3142;
    border-radius: 6px;
    padding: 6px;
}
QTabBar::tab {
    background-color: #1e222d;
    color: #9ca3af;
    padding: 7px 14px;
    border-top-left-radius: 6px;
    border-top-right-radius: 6px;
    margin-right: 2px;
}
QTabBar::tab:selected {
    background-color: #2563eb;
    color: #ffffff;
}
QGroupBox {
    border: 1px solid #2c3244;
    border-radius: 8px;
    margin-top: 10px;
    padding-top: 14px;
    font-weight: 600;
}
QGroupBox::title {
    subcontrol-origin: margin;
    left: 10px;
    padding: 0 4px;
    color: #93c5fd;
}
QScrollArea {
    border: none;
    background-color: #101218;
}
"""


def pil_to_qpixmap(img: Image.Image) -> QPixmap:
    rgba = img.convert("RGBA")
    data = rgba.tobytes("raw", "RGBA")
    qimg = QImage(data, rgba.width, rgba.height, rgba.width * 4, QImage.Format.Format_RGBA8888)
    return QPixmap.fromImage(qimg.copy())
