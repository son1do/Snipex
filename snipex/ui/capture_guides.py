from __future__ import annotations

from PySide6.QtCore import QPoint, QRect, QRectF, Qt, QTimer
from PySide6.QtGui import QColor, QFont, QPainter, QPen
from PySide6.QtWidgets import QApplication, QHBoxLayout, QLabel, QPushButton, QWidget

from ..win32_utils import Rect
from .icons import svg_icon
from .theme import enable_clear_window


class _CountdownBanner(QWidget):
    def __init__(self, cancel_cb) -> None:
        super().__init__(
            None,
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Tool
            | Qt.WindowType.WindowDoesNotAcceptFocus,
        )
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        self.setObjectName("countdownBanner")
        self.setFixedSize(296, 58)
        root = QHBoxLayout(self)
        root.setContentsMargins(14, 8, 10, 8)
        root.setSpacing(8)

        # Scoped strictly to #countdownBanner so child buttons keep their own clear QSS
        self.setStyleSheet(
            "QWidget#countdownBanner { background-color: rgba(16, 24, 40, 118); "
            "border: 1.5px solid rgba(224, 242, 254, 195); border-radius: 14px; }"
        )

        self.lbl = QLabel("")
        self.lbl.setAlignment(Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft)
        self.lbl.setStyleSheet(
            "background: transparent; border: none; color: #f8fafc; font-size: 16px; font-weight: bold;"
        )
        root.addWidget(self.lbl, 1)

        btn_cancel = QPushButton("中止")
        btn_cancel.setIcon(svg_icon("close", "#fecaca", 14))
        btn_cancel.setObjectName("dangerBtn")
        btn_cancel.setFixedHeight(32)
        btn_cancel.clicked.connect(cancel_cb)
        root.addWidget(btn_cancel)
        enable_clear_window(self, mode="acrylic")

    def set_seconds(self, sec: int, action_label: str = "撮影") -> None:
        self.lbl.setText(f"{sec} 秒後に{action_label}...")


class _CaptureFrameGuide(QWidget):
    """Click-through translucent border overlay showing the target capture region."""

    def __init__(
        self,
        region: Rect,
        border_pad: int = 4,
        color: str = "#38bdf8",
        pulse: bool = False,
        show_rec_badge: bool = False,
    ) -> None:
        super().__init__(
            None,
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Tool
            | Qt.WindowType.WindowDoesNotAcceptFocus
            | Qt.WindowType.WindowTransparentForInput,
        )
        self._region = region
        self._pad = border_pad
        self._color = QColor(color)
        self._pulse = pulse
        self._show_rec_badge = show_rec_badge
        self._rec_elapsed = 0.0
        self._pulse_hi = True
        self._pulse_timer: QTimer | None = None
        if pulse:
            self._pulse_timer = QTimer(self)
            self._pulse_timer.setInterval(450)
            self._pulse_timer.timeout.connect(self._toggle_pulse)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.setAutoFillBackground(False)

    def set_elapsed(self, elapsed_sec: float, _max_sec: float = 0.0, _frames: int = 0) -> None:
        self._rec_elapsed = max(0.0, float(elapsed_sec))
        self.update()

    def _toggle_pulse(self) -> None:
        self._pulse_hi = not self._pulse_hi
        self.update()

    def hideEvent(self, event) -> None:
        if self._pulse_timer is not None:
            self._pulse_timer.stop()
        super().hideEvent(event)

    def _compute_logical_geometry(self) -> QRect:
        from ..win32_utils import get_monitors_info
        from .overlay import match_screen_to_physical_rect

        cx = self._region.x + self._region.w // 2
        cy = self._region.y + self._region.h // 2
        monitors = list(get_monitors_info())

        for scr in QApplication.screens():
            g = scr.geometry()
            dpr = max(1.0, float(scr.devicePixelRatio()))
            phys = match_screen_to_physical_rect(g.x(), g.y(), g.width(), g.height(), dpr, monitors)
            monitors = [m for m in monitors if m.rect != phys]
            if phys.contains(cx, cy):
                lx = g.x() + int(round((self._region.x - self._pad - phys.x) / dpr))
                ly = g.y() + int(round((self._region.y - self._pad - phys.y) / dpr))
                lw = max(10, int(round((self._region.w + self._pad * 2) / dpr)))
                lh = max(10, int(round((self._region.h + self._pad * 2) / dpr)))
                return QRect(lx, ly, lw, lh)

        return QRect(
            self._region.x - self._pad,
            self._region.y - self._pad,
            max(10, self._region.w + self._pad * 2),
            max(10, self._region.h + self._pad * 2),
        )

    def show_over_region(self) -> None:
        geom = self._compute_logical_geometry()
        self.setGeometry(geom)
        self.show()
        self.raise_()
        if self._pulse_timer is not None:
            self._pulse_timer.start()
        self.update()

    def paintEvent(self, _event) -> None:
        painter = QPainter(self)
        painter.setCompositionMode(QPainter.CompositionMode.CompositionMode_Source)
        painter.fillRect(self.rect(), Qt.GlobalColor.transparent)
        painter.setCompositionMode(QPainter.CompositionMode.CompositionMode_SourceOver)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)

        rect = QRectF(2.0, 2.0, max(2.0, self.width() - 4.0), max(2.0, self.height() - 4.0))
        # Outer dark contrast halo so frame stays crisp on both white and dark backgrounds
        painter.setPen(QPen(QColor(15, 23, 42, 180), 4.0))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawRoundedRect(rect, 3.0, 3.0)

        # Crisp dashed border (pulses when recording)
        col = QColor(self._color)
        if self._pulse and not self._pulse_hi:
            col.setAlpha(125)
        pen = QPen(col, 2.5 if (self._pulse and self._pulse_hi) else 2.0, Qt.PenStyle.DashLine)
        painter.setPen(pen)
        painter.drawRoundedRect(rect, 3.0, 3.0)

        # Mini REC elapsed badge during screen recording (#21)
        if self._show_rec_badge and self.width() >= 110 and self.height() >= 40:
            secs = int(self._rec_elapsed)
            badge_txt = f"● REC {secs // 60:02d}:{secs % 60:02d}"
            f = painter.font()
            f.setPointSize(8)
            f.setBold(True)
            painter.setFont(f)
            fm = painter.fontMetrics()
            bw = fm.horizontalAdvance(badge_txt) + 14
            bh = fm.height() + 6
            brect = QRectF(8.0, 8.0, float(bw), float(bh))
            painter.setPen(QPen(QColor(248, 113, 113, 220), 1.0))
            painter.setBrush(QColor(15, 23, 42, 210))
            painter.drawRoundedRect(brect, 6.0, 6.0)
            painter.setPen(QColor("#fca5a5") if self._pulse_hi else QColor("#f87171"))
            painter.drawText(brect, Qt.AlignmentFlag.AlignCenter, badge_txt)
        painter.end()


class _ShutterFlashOverlay(_CaptureFrameGuide):
    """Brief 120ms white shutter flash over the captured region for tactile feedback (#24)."""

    def __init__(self, region: Rect) -> None:
        super().__init__(region, border_pad=2, color="#ffffff", pulse=False)
        self._alpha = 165
        self._fade_timer = QTimer(self)
        self._fade_timer.setInterval(24)
        self._fade_timer.timeout.connect(self._step_fade)
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose, True)

    def flash(self) -> None:
        self.show_over_region()
        self._fade_timer.start()

    def _step_fade(self) -> None:
        self._alpha -= 36
        if self._alpha <= 0:
            self._fade_timer.stop()
            self.close()
        else:
            self.update()

    def paintEvent(self, _event) -> None:
        painter = QPainter(self)
        painter.setCompositionMode(QPainter.CompositionMode.CompositionMode_Source)
        painter.fillRect(self.rect(), Qt.GlobalColor.transparent)
        painter.setCompositionMode(QPainter.CompositionMode.CompositionMode_SourceOver)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        rect = QRectF(1.0, 1.0, max(2.0, self.width() - 2.0), max(2.0, self.height() - 2.0))
        painter.fillRect(rect, QColor(255, 255, 255, max(0, self._alpha // 2)))
        painter.setPen(QPen(QColor(255, 255, 255, max(0, min(255, self._alpha + 40))), 3.0))
        painter.drawRect(rect)
        painter.end()
