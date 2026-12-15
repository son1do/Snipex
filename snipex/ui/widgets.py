from __future__ import annotations

import ctypes
from ctypes import wintypes

from PySide6.QtCore import QPointF, QPropertyAnimation, QSize, Qt, QTimer
from PySide6.QtGui import QMouseEvent
from PySide6.QtWidgets import (
    QGraphicsOpacityEffect,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QWidget,
)

from .icons import get_default_icon_color, svg_icon

WM_NCHITTEST = 0x0084
HTLEFT = 10
HTRIGHT = 11
HTTOP = 12
HTTOPLEFT = 13
HTTOPRIGHT = 14
HTBOTTOM = 15
HTBOTTOMLEFT = 16
HTBOTTOMRIGHT = 17


class _WIN_MSG(ctypes.Structure):
    _fields_ = [
        ("hwnd", wintypes.HWND),
        ("message", wintypes.UINT),
        ("wParam", wintypes.WPARAM),
        ("lParam", wintypes.LPARAM),
        ("time", wintypes.DWORD),
        ("pt", wintypes.POINT),
    ]


def handle_frameless_resize_native_event(
    widget: QWidget,
    event_type,
    message,
    border: int = 7,
) -> tuple[bool, int]:
    """Handle Win32 WM_NCHITTEST on frameless windows to enable native edge/corner resizing."""
    if widget.isMaximized() or event_type not in (b"windows_generic_MSG", b"windows_dispatcher_MSG"):
        return False, 0
    try:
        msg = _WIN_MSG.from_address(int(message))
        if msg.message != WM_NCHITTEST:
            return False, 0

        # Extract signed 16-bit screen coordinates from lParam
        x = ctypes.c_short(msg.lParam & 0xFFFF).value
        y = ctypes.c_short((msg.lParam >> 16) & 0xFFFF).value

        rect = wintypes.RECT()
        if not ctypes.windll.user32.GetWindowRect(msg.hwnd, ctypes.byref(rect)):
            return False, 0

        left = x < rect.left + border
        right = x >= rect.right - border
        top = y < rect.top + border
        bottom = y >= rect.bottom - border

        if top and left:
            return True, HTTOPLEFT
        if top and right:
            return True, HTTOPRIGHT
        if bottom and left:
            return True, HTBOTTOMLEFT
        if bottom and right:
            return True, HTBOTTOMRIGHT
        if left:
            return True, HTLEFT
        if right:
            return True, HTRIGHT
        if top:
            return True, HTTOP
        if bottom:
            return True, HTBOTTOM
    except Exception:
        pass
    return False, 0


class GlassTitleBar(QWidget):
    """Frameless translucent custom header bar with native startSystemMove (Aero Snap) and controls."""

    def __init__(
        self,
        parent: QWidget,
        title: str,
        subtitle: str = "",
        allow_maximize: bool = False,
        extra_widgets: list[QWidget] | None = None,
    ) -> None:
        super().__init__(parent)
        self._win = parent
        self._allow_maximize = allow_maximize
        self._drag_offset: QPointF | None = None
        self._ctrl_buttons: list[tuple[QPushButton, str, bool]] = []

        self.setFixedHeight(38)
        self.setObjectName("glassTitleBar")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setStyleSheet(
            "QWidget#glassTitleBar { background-color: rgba(22, 30, 48, 218); "
            "border-bottom: 1px solid rgba(148, 163, 184, 64); "
            "border-top-left-radius: 14px; border-top-right-radius: 14px; }"
        )

        lay = QHBoxLayout(self)
        lay.setContentsMargins(12, 0, 8, 0)
        lay.setSpacing(8)

        self.title_lbl = QLabel(title)
        self.title_lbl.setStyleSheet("font-size: 13px; font-weight: 700; background: transparent; border: none;")
        lay.addWidget(self.title_lbl)

        if subtitle:
            self.sub_lbl = QLabel(subtitle)
            self.sub_lbl.setStyleSheet("font-size: 11px; color: #94a3b8; background: transparent; border: none;")
            lay.addWidget(self.sub_lbl)
        else:
            self.sub_lbl = None

        lay.addStretch()

        for w in extra_widgets or []:
            lay.addWidget(w)

        def _ctrl_btn(icon_name: str, tip: str, slot, danger: bool = False) -> QPushButton:
            b = QPushButton("")
            b.setIcon(svg_icon(icon_name, "#fecaca" if danger else get_default_icon_color(), 14))
            b.setIconSize(QSize(14, 14))
            b.setFixedSize(28, 26)
            b.setToolTip(tip)
            if danger:
                b.setStyleSheet(
                    "QPushButton { background: transparent; border: none; border-radius: 6px; padding: 0; }"
                    "QPushButton:hover { background: rgba(239, 68, 68, 175); }"
                )
            else:
                b.setStyleSheet(
                    "QPushButton { background: transparent; border: none; border-radius: 6px; padding: 0; }"
                    "QPushButton:hover { background: rgba(255, 255, 255, 34); }"
                )
            b.clicked.connect(slot)
            self._ctrl_buttons.append((b, icon_name, danger))
            return b

        lay.addWidget(_ctrl_btn("minimize", "最小化", self._win.showMinimized))
        if allow_maximize:
            lay.addWidget(_ctrl_btn("maximize", "最大化 / 元に戻す", self._toggle_max))
        lay.addWidget(_ctrl_btn("close", "閉じる", self._win.close, danger=True))

    def refresh_icons(self) -> None:
        default_col = get_default_icon_color()
        for btn, icon_name, danger in self._ctrl_buttons:
            btn.setIcon(svg_icon(icon_name, "#ef4444" if (danger and default_col == "#1e293b") else ("#fecaca" if danger else default_col), 14))

    def set_title(self, text: str) -> None:
        self.title_lbl.setText(text)

    def _toggle_max(self) -> None:
        if self._win.isMaximized():
            self._win.showNormal()
        else:
            self._win.showMaximized()

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            handle = self._win.windowHandle()
            if handle is not None and handle.startSystemMove():
                event.accept()
                return
            self._drag_offset = event.globalPosition() - QPointF(self._win.frameGeometry().topLeft())
            event.accept()

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        if self._drag_offset is not None and not self._win.isMaximized():
            pos = event.globalPosition() - self._drag_offset
            self._win.move(int(pos.x()), int(pos.y()))
            event.accept()

    def mouseReleaseEvent(self, _event: QMouseEvent) -> None:
        self._drag_offset = None

    def mouseDoubleClickEvent(self, _event: QMouseEvent) -> None:
        if self._allow_maximize:
            self._toggle_max()


class GlassToast(QLabel):
    """Non-blocking translucent glass toast pill that fades in/out in the bottom-right corner."""

    def __init__(self, parent: QWidget, message: str, duration_ms: int = 2200) -> None:
        super().__init__(message, parent)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.setStyleSheet(
            "background-color: rgba(15, 23, 42, 200); color: #f8fafc; "
            "border: 1px solid rgba(186, 230, 253, 170); border-radius: 10px; "
            "padding: 8px 14px; font-size: 12px; font-weight: 600;"
        )
        self.adjustSize()

        self._effect = QGraphicsOpacityEffect(self)
        self.setGraphicsEffect(self._effect)
        self._anim = QPropertyAnimation(self._effect, b"opacity", self)
        self._anim.setDuration(180)
        self._anim.setStartValue(0.0)
        self._anim.setEndValue(1.0)

        self._reposition()
        self.show()
        self.raise_()
        self._anim.start()

        QTimer.singleShot(duration_ms, self, self._fade_out)

    def _reposition(self) -> None:
        p = self.parentWidget()
        if p is not None:
            x = max(12, p.width() - self.width() - 20)
            y = max(12, p.height() - self.height() - 36)
            self.move(x, y)

    def _fade_out(self) -> None:
        self._anim.stop()
        self._anim.setDuration(240)
        self._anim.setStartValue(1.0)
        self._anim.setEndValue(0.0)
        self._anim.finished.connect(self.deleteLater)
        self._anim.start()
