from __future__ import annotations

from PySide6.QtCore import QPointF, QPropertyAnimation, QSize, Qt, QTimer
from PySide6.QtGui import QMouseEvent
from PySide6.QtWidgets import (
    QGraphicsOpacityEffect,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QWidget,
)

from .icons import svg_icon


class GlassTitleBar(QWidget):
    """Frameless translucent custom header bar with drag-to-move and window controls."""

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

        self.setFixedHeight(38)
        self.setObjectName("glassTitleBar")
        self.setStyleSheet(
            "QWidget#glassTitleBar { background-color: rgba(255, 255, 255, 10); "
            "border-bottom: 1px solid rgba(255, 255, 255, 34); }"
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
            b.setIcon(svg_icon(icon_name, "#fecaca" if danger else "#e2e8f0", 14))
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
            return b

        lay.addWidget(_ctrl_btn("minimize", "最小化", self._win.showMinimized))
        if allow_maximize:
            lay.addWidget(_ctrl_btn("maximize", "最大化 / 元に戻す", self._toggle_max))
        lay.addWidget(_ctrl_btn("close", "閉じる", self._win.close, danger=True))

    def set_title(self, text: str) -> None:
        self.title_lbl.setText(text)

    def _toggle_max(self) -> None:
        if self._win.isMaximized():
            self._win.showNormal()
        else:
            self._win.showMaximized()

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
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
