from __future__ import annotations

import ctypes
from ctypes import wintypes

from PySide6.QtCore import QEvent, QObject, QPointF, QPropertyAnimation, QRect, QSize, Qt, QTimer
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


class _ResizeEdgeHandle(QWidget):
    """Invisible edge/corner grip that invokes native Qt6 startSystemResize (with manual fallback)."""

    def __init__(
        self,
        win: QWidget,
        edges: Qt.Edge,
        cursor: Qt.CursorShape,
    ) -> None:
        super().__init__(win)
        self._win = win
        self._edges = edges
        self._dragging = False
        self._start_global: QPointF | None = None
        self._start_geom: QRect | None = None
        self.setCursor(cursor)
        self.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground, True)
        self.setStyleSheet("background: transparent;")

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if event.button() != Qt.MouseButton.LeftButton or self._win.isMaximized():
            return
        handle = self._win.windowHandle()
        if handle is not None and handle.startSystemResize(self._edges):
            event.accept()
            return
        # Manual fallback if platform window handle rejects startSystemResize
        self._dragging = True
        self._start_global = event.globalPosition()
        self._start_geom = QRect(self._win.geometry())
        event.accept()

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        if not self._dragging or self._start_global is None or self._start_geom is None:
            return
        delta = event.globalPosition() - self._start_global
        dx, dy = int(delta.x()), int(delta.y())
        g = QRect(self._start_geom)
        min_w = max(320, self._win.minimumWidth())
        min_h = max(240, self._win.minimumHeight())
        if self._edges & Qt.Edge.LeftEdge:
            new_l = min(g.right() - min_w + 1, g.left() + dx)
            g.setLeft(new_l)
        if self._edges & Qt.Edge.RightEdge:
            g.setRight(max(g.left() + min_w - 1, g.right() + dx))
        if self._edges & Qt.Edge.TopEdge:
            new_t = min(g.bottom() - min_h + 1, g.top() + dy)
            g.setTop(new_t)
        if self._edges & Qt.Edge.BottomEdge:
            g.setBottom(max(g.top() + min_h - 1, g.bottom() + dy))
        self._win.setGeometry(g)
        event.accept()

    def mouseReleaseEvent(self, _event: QMouseEvent) -> None:
        self._dragging = False
        self._start_global = None
        self._start_geom = None


class FramelessResizeHelper(QObject):
    """Attaches 4 edge + 4 corner invisible resize grips to any frameless QWidget/QMainWindow."""

    def __init__(self, win: QWidget, edge_thickness: int = 6, corner_size: int = 12) -> None:
        super().__init__(win)
        self._win = win
        self._edge = max(4, int(edge_thickness))
        self._corner = max(8, int(corner_size))

        self._handles: dict[str, _ResizeEdgeHandle] = {
            "l": _ResizeEdgeHandle(win, Qt.Edge.LeftEdge, Qt.CursorShape.SizeHorCursor),
            "r": _ResizeEdgeHandle(win, Qt.Edge.RightEdge, Qt.CursorShape.SizeHorCursor),
            "t": _ResizeEdgeHandle(win, Qt.Edge.TopEdge, Qt.CursorShape.SizeVerCursor),
            "b": _ResizeEdgeHandle(win, Qt.Edge.BottomEdge, Qt.CursorShape.SizeVerCursor),
            "tl": _ResizeEdgeHandle(win, Qt.Edge.TopEdge | Qt.Edge.LeftEdge, Qt.CursorShape.SizeFDiagCursor),
            "tr": _ResizeEdgeHandle(win, Qt.Edge.TopEdge | Qt.Edge.RightEdge, Qt.CursorShape.SizeBDiagCursor),
            "bl": _ResizeEdgeHandle(win, Qt.Edge.BottomEdge | Qt.Edge.LeftEdge, Qt.CursorShape.SizeBDiagCursor),
            "br": _ResizeEdgeHandle(win, Qt.Edge.BottomEdge | Qt.Edge.RightEdge, Qt.CursorShape.SizeFDiagCursor),
        }
        win.installEventFilter(self)
        self.update_geometry()

    def eventFilter(self, watched, event) -> bool:
        if watched is self._win and event.type() in (
            QEvent.Type.Resize,
            QEvent.Type.Show,
            QEvent.Type.WindowStateChange,
        ):
            self.update_geometry()
        return False

    def update_geometry(self) -> None:
        w, h = self._win.width(), self._win.height()
        if w <= 0 or h <= 0 or self._win.isMaximized():
            for hd in self._handles.values():
                hd.hide()
            return

        e = self._edge
        c = self._corner
        tr_c = min(8, c)  # Keep top-right corner clear of title-bar close button
        br_c = max(16, c)  # Generous bottom-right corner grip
        geom_map = {
            "l": QRect(0, c, e, max(1, h - c * 2)),
            "r": QRect(w - e, tr_c, e, max(1, h - tr_c - br_c)),
            "t": QRect(c, 0, max(1, w - c - tr_c), e),
            "b": QRect(c, h - e, max(1, w - c - br_c), e),
            "tl": QRect(0, 0, c, c),
            "tr": QRect(w - tr_c, 0, tr_c, tr_c),
            "bl": QRect(0, h - c, c, c),
            "br": QRect(w - br_c, h - br_c, br_c, br_c),
        }
        for key, rect in geom_map.items():
            hd = self._handles[key]
            hd.setGeometry(rect)
            hd.show()
            hd.raise_()
