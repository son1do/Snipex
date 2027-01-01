from __future__ import annotations

from typing import Callable

from PIL import Image
from PySide6.QtCore import QObject, QPoint, QPointF, QRect, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import (
    QColor,
    QCursor,
    QFont,
    QGuiApplication,
    QKeyEvent,
    QMouseEvent,
    QPainter,
    QPen,
    QPixmap,
    QWheelEvent,
)
from PySide6.QtWidgets import QApplication, QWidget

from ..capture_engine import VirtualCapture, crop_from_virtual_capture
from ..uia_snap import UIElementBox, UIElementSnapshot
from ..win32_utils import MonitorInfo, Rect, get_cursor_pos, get_monitors_info
from .theme import pil_to_qpixmap


def match_screen_to_physical_rect(
    geom_x: int,
    geom_y: int,
    geom_w: int,
    geom_h: int,
    dpr: float,
    monitors: list[MonitorInfo],
) -> Rect:
    """Resolve exact Win32 physical monitor rect for a Qt QScreen even under mixed DPI."""
    est_w = int(round(geom_w * dpr))
    est_h = int(round(geom_h * dpr))

    if monitors:
        # 1. Exact physical size match + closest origin
        size_matches = [
            m for m in monitors if abs(m.rect.w - est_w) <= 2 and abs(m.rect.h - est_h) <= 2
        ]
        candidates = size_matches or monitors
        best = min(
            candidates,
            key=lambda m: abs(m.rect.x - geom_x) + abs(m.rect.y - geom_y),
        )
        return best.rect

    return Rect(int(round(geom_x)), int(round(geom_y)), est_w, est_h)


class _MonitorOverlayWindow(QWidget):
    """Per-monitor frameless overlay that renders in exact physical pixels.

    Using one window per QScreen eliminates mixed-DPI scaling drift across monitors
    (e.g. 100% + 150% setups), while sharing a single physical-coordinate session.
    """

    def __init__(
        self,
        session: "CaptureOverlaySession",
        screen,
        phys_rect: Rect,
        bg_pixmap: QPixmap,
    ) -> None:
        super().__init__(
            None,
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Tool,
        )
        self.session = session
        self.screen_obj = screen
        self.phys_rect = phys_rect
        self.bg_pixmap = bg_pixmap
        self.dpr = max(1.0, float(screen.devicePixelRatio()))

        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, False)
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose, True)
        self.setMouseTracking(True)
        self.setCursor(Qt.CursorShape.CrossCursor)

        geom = screen.geometry()
        self.setGeometry(geom)

    def _phys_to_local_f(self, px: int, py: int) -> tuple[float, float]:
        lx = (px - self.phys_rect.x) / self.dpr
        ly = (py - self.phys_rect.y) / self.dpr
        return lx, ly

    def _phys_rect_to_local_qrectf(self, r: Rect) -> QRectF:
        x0, y0 = self._phys_to_local_f(r.x, r.y)
        return QRectF(x0, y0, r.w / self.dpr, r.h / self.dpr)

    def paintEvent(self, _event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)

        # Draw crisp 1:1 physical screenshot of this monitor
        target = QRectF(0, 0, self.width(), self.height())
        source = QRectF(0, 0, self.bg_pixmap.width(), self.bg_pixmap.height())
        painter.drawPixmap(target, self.bg_pixmap, source)

        # Dim mask (fades in smoothly over ~80ms)
        painter.fillRect(self.rect(), QColor(0, 0, 0, self.session.dim_alpha))

        # Active selection or smoothly interpolated UIA snap highlight
        active_rect = self.session.current_selection_rect()
        is_snap = False
        snap_label = ""
        if active_rect is None and self.session.snap_box is not None:
            active_rect = self.session.interpolated_snap_rect() or self.session.snap_box.rect
            is_snap = True
            snap_label = self.session.snap_box.control_type
            if self.session.snap_box.name:
                snap_label += f": {self.session.snap_box.name}"

        if active_rect is not None and active_rect.w > 0 and active_rect.h > 0:
            local_sel = self._phys_rect_to_local_qrectf(active_rect)
            clipped = local_sel.intersected(QRectF(self.rect()))
            if not clipped.isEmpty():
                # Reveal bright un-dimmed region
                src_x = clipped.x() * self.dpr
                src_y = clipped.y() * self.dpr
                src_w = clipped.width() * self.dpr
                src_h = clipped.height() * self.dpr
                painter.drawPixmap(clipped, self.bg_pixmap, QRectF(src_x, src_y, src_w, src_h))

                pen_color = QColor("#38bdf8") if is_snap else QColor("#3b82f6")
                pen = QPen(pen_color, 2.0)
                if is_snap:
                    pen.setStyle(Qt.PenStyle.DashLine)
                painter.setPen(pen)
                painter.setBrush(Qt.BrushStyle.NoBrush)
                painter.drawRect(local_sel)

                # Crisp L-shaped corner brackets at the 4 corners
                blen = max(6.0, min(16.0, local_sel.width() * 0.28, local_sel.height() * 0.28))
                bpen = QPen(QColor("#e0f2fe") if is_snap else QColor("#ffffff"), 3.0)
                bpen.setCapStyle(Qt.PenCapStyle.SquareCap)
                painter.setPen(bpen)
                x0, y0 = local_sel.left(), local_sel.top()
                x1, y1 = local_sel.right(), local_sel.bottom()
                painter.drawLine(QPointF(x0, y0), QPointF(x0 + blen, y0))
                painter.drawLine(QPointF(x0, y0), QPointF(x0, y0 + blen))
                painter.drawLine(QPointF(x1, y0), QPointF(x1 - blen, y0))
                painter.drawLine(QPointF(x1, y0), QPointF(x1, y0 + blen))
                painter.drawLine(QPointF(x0, y1), QPointF(x0 + blen, y1))
                painter.drawLine(QPointF(x0, y1), QPointF(x0, y1 - blen))
                painter.drawLine(QPointF(x1, y1), QPointF(x1 - blen, y1))
                painter.drawLine(QPointF(x1, y1), QPointF(x1, y1 - blen))

                # Dimension badge (width x height px)
                dim_text = f"{active_rect.w} × {active_rect.h} px"
                if is_snap and snap_label:
                    dim_text += f"  [{snap_label[:32]}]"
                self._draw_badge(
                    painter,
                    dim_text,
                    int(max(8, min(self.width() - 280, local_sel.left()))),
                    int(local_sel.top() - 28 if local_sel.top() > 34 else local_sel.top() + 8),
                )

        # Draw pixel ruler + color picker loupe on the monitor containing the cursor
        cx, cy = self.session.cursor_phys
        if self.phys_rect.contains(cx, cy):
            self._draw_crosshair_and_loupe(painter, cx, cy)

        # Top helper bar on primary monitor
        if self.screen_obj == QGuiApplication.primaryScreen():
            hint = self.session.mode_hint
            self._draw_badge(
                painter,
                hint,
                max(12, (self.width() - 620) // 2),
                14,
                bg=QColor(15, 18, 28, 220),
            )

        painter.end()

    def _draw_badge(
        self,
        painter: QPainter,
        text: str,
        x: int,
        y: int,
        bg: QColor | None = None,
    ) -> None:
        font = QFont("Segoe UI", 9)
        font.setBold(True)
        painter.setFont(font)
        fm = painter.fontMetrics()
        tw = fm.horizontalAdvance(text) + 16
        th = fm.height() + 8
        rx = max(6, min(self.width() - tw - 6, x))
        ry = max(6, min(self.height() - th - 6, y))
        painter.setPen(QPen(QColor(224, 242, 254, 145), 1))
        painter.setBrush(bg or QColor(15, 23, 42, 125))
        painter.drawRoundedRect(QRect(rx, ry, tw, th), 8, 8)
        painter.setPen(QColor("#f8fafc"))
        painter.drawText(QRect(rx + 8, ry, tw - 16, th), Qt.AlignmentFlag.AlignVCenter, text)

    def _draw_crosshair_and_loupe(self, painter: QPainter, cx: int, cy: int) -> None:
        lx, ly = self._phys_to_local_f(cx, cy)

        # Subtle crosshair lines
        painter.setPen(QPen(QColor(56, 189, 248, 120), 1, Qt.PenStyle.DotLine))
        painter.drawLine(0, int(ly), self.width(), int(ly))
        painter.drawLine(int(lx), 0, int(lx), self.height())

        # Read exact pixel RGB from full virtual capture
        vcap = self.session.vcap
        ix = max(0, min(vcap.image.width - 1, cx - vcap.virtual_rect.x))
        iy = max(0, min(vcap.image.height - 1, cy - vcap.virtual_rect.y))
        r, g, b = vcap.image.getpixel((ix, iy))
        hex_code = f"#{r:02X}{g:02X}{b:02X}"
        self.session.last_color_hex = hex_code
        self.session.last_color_rgb = f"rgb({r}, {g}, {b})"

        # Magnifier loupe box
        loupe_w, loupe_h = 152, 168
        box_x = int(lx) + 22
        box_y = int(ly) + 22
        if box_x + loupe_w > self.width() - 8:
            box_x = int(lx) - loupe_w - 22
        if box_y + loupe_h > self.height() - 8:
            box_y = int(ly) - loupe_h - 22

        painter.setPen(QPen(QColor(224, 242, 254, 160), 1.5))
        painter.setBrush(QColor(15, 23, 42, 135))
        painter.drawRoundedRect(QRect(box_x, box_y, loupe_w, loupe_h), 12, 12)

        # Draw zoomed pixel patch (fixed 15x15 canvas so screen edges never distort scale #30)
        patch_r = 7
        patch_sz = patch_r * 2 + 1
        sx0 = max(0, ix - patch_r)
        sy0 = max(0, iy - patch_r)
        sx1 = min(vcap.image.width, ix + patch_r + 1)
        sy1 = min(vcap.image.height, iy + patch_r + 1)
        patch = Image.new("RGB", (patch_sz, patch_sz), (15, 23, 42))
        crop_part = vcap.image.crop((sx0, sy0, sx1, sy1))
        patch.paste(crop_part, (sx0 - (ix - patch_r), sy0 - (iy - patch_r)))
        patch_pm = pil_to_qpixmap(patch)
        preview_rect = QRect(box_x + 6, box_y + 6, loupe_w - 12, 92)
        painter.drawPixmap(preview_rect, patch_pm)

        # Subtle 1px pixel grid lines inside loupe
        cols = patch_sz
        rows = patch_sz
        cell_w = preview_rect.width() / float(cols)
        cell_h = preview_rect.height() / float(rows)
        painter.setPen(QPen(QColor(255, 255, 255, 28), 0.7))
        for c in range(1, cols):
            gx = preview_rect.left() + c * cell_w
            painter.drawLine(QPointF(gx, preview_rect.top()), QPointF(gx, preview_rect.bottom()))
        for rr in range(1, rows):
            gy = preview_rect.top() + rr * cell_h
            painter.drawLine(QPointF(preview_rect.left(), gy), QPointF(preview_rect.right(), gy))

        # Auto-contrast center pixel reticle (always centered at patch_r, patch_r)
        luma = 0.299 * r + 0.587 * g + 0.114 * b
        reticle_color = QColor("#0f172a") if luma >= 145 else QColor("#f8fafc")
        rcx = preview_rect.left() + patch_r * cell_w
        rcy = preview_rect.top() + patch_r * cell_h
        painter.setPen(QPen(reticle_color, 1.8))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawRect(QRectF(rcx, rcy, cell_w, cell_h))

        # Color swatch + HEX / RGB info
        info_y = box_y + 104
        painter.setPen(QPen(QColor("#cbd5e1"), 1))
        painter.setBrush(QColor(r, g, b))
        painter.drawRoundedRect(QRect(box_x + 8, info_y + 2, 18, 18), 3, 3)

        font = QFont("Consolas", 9)
        font.setBold(True)
        painter.setFont(font)
        painter.setPen(QColor("#f8fafc"))
        painter.drawText(box_x + 32, info_y + 15, f"{hex_code}  [C:コピー]")

        font_small = QFont("Consolas", 8)
        painter.setFont(font_small)
        painter.setPen(QColor("#94a3b8"))
        painter.drawText(box_x + 8, info_y + 34, f"RGB({r}, {g}, {b})")
        painter.drawText(box_x + 8, info_y + 50, f"Pos: ({cx}, {cy})")

        if self.session.toast_text:
            painter.setPen(QColor("#4ade80"))
            painter.drawText(box_x + 8, info_y + 62, self.session.toast_text)

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.RightButton:
            self.session.cancel()
            return
        if event.button() == Qt.MouseButton.LeftButton:
            try:
                self.grabMouse()
            except Exception:
                pass
            px, py = get_cursor_pos()
            self.session.on_mouse_down(px, py)

    def mouseMoveEvent(self, _event: QMouseEvent) -> None:
        px, py = get_cursor_pos()
        self.session.on_mouse_move(px, py)

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            try:
                self.releaseMouse()
            except Exception:
                pass
            px, py = get_cursor_pos()
            self.session.on_mouse_up(px, py)

    def wheelEvent(self, event: QWheelEvent) -> None:
        delta = event.angleDelta().y()
        if delta != 0:
            self.session.cycle_snap_level(1 if delta > 0 else -1)

    def closeEvent(self, event) -> None:
        try:
            self.releaseMouse()
        except Exception:
            pass
        super().closeEvent(event)

    def keyPressEvent(self, event: QKeyEvent) -> None:
        key = event.key()
        if key == Qt.Key.Key_Escape:
            self.session.cancel()
        elif key == Qt.Key.Key_C:
            use_rgb = bool(event.modifiers() & Qt.KeyboardModifier.ShiftModifier)
            self.session.copy_color(use_rgb=use_rgb)
        elif key == Qt.Key.Key_Tab:
            self.session.cycle_snap_level(1)
        elif key == Qt.Key.Key_Space:
            self.session.toggle_snap_enabled()
        elif key == Qt.Key.Key_F:
            self.session.capture_current_monitor()
        elif key == Qt.Key.Key_W:
            self.session.capture_window_under_cursor()


class CaptureOverlaySession(QObject):
    """Coordinates per-monitor overlays in unified physical pixel coordinates."""

    captured = Signal(object, object)  # (PIL.Image, Rect)
    cancelled = Signal()

    def __init__(
        self,
        vcap: VirtualCapture,
        uia_snapshot: UIElementSnapshot | None = None,
        mode_hint: str = "ドラッグで範囲選択 / クリックでUI要素吸着 / Tab・ホイールで階層切替 / Cで色コピー / Escで中止",
        return_region_only: bool = False,
    ) -> None:
        super().__init__()
        self.vcap = vcap
        self.uia_snapshot = uia_snapshot or UIElementSnapshot()
        self.mode_hint = mode_hint
        self.return_region_only = return_region_only

        self.windows: list[_MonitorOverlayWindow] = []
        self.dragging = False
        self.drag_start: tuple[int, int] | None = None
        self.drag_end: tuple[int, int] | None = None
        self.cursor_phys: tuple[int, int] = get_cursor_pos()
        self.snap_enabled = True
        self.snap_level = 0
        self.snap_box: UIElementBox | None = None
        self._anim_snap: list[float] | None = None  # [x, y, w, h] for smooth easing
        self.last_color_hex = "#000000"
        self.last_color_rgb = "rgb(0, 0, 0)"
        self.toast_text = ""
        self.dim_alpha = 0

        # Polling timer keeps cross-monitor cursor tracking responsive even while dragging
        self._poll_timer = QTimer(self)
        self._poll_timer.setInterval(16)
        self._poll_timer.timeout.connect(self._poll_cursor)

    def start(self) -> None:
        screens = QGuiApplication.screens()
        vrect = self.vcap.virtual_rect
        remaining_monitors = list(get_monitors_info())

        for scr in screens:
            geom = scr.geometry()
            dpr = max(1.0, float(scr.devicePixelRatio()))
            phys = match_screen_to_physical_rect(
                geom.x(), geom.y(), geom.width(), geom.height(), dpr, remaining_monitors
            )
            remaining_monitors = [m for m in remaining_monitors if m.rect != phys]

            # Clamp to virtual capture bounds
            cx0 = max(0, phys.x - vrect.x)
            cy0 = max(0, phys.y - vrect.y)
            cx1 = min(self.vcap.image.width, cx0 + phys.w)
            cy1 = min(self.vcap.image.height, cy0 + phys.h)
            if cx1 <= cx0 or cy1 <= cy0:
                continue

            sub_img = self.vcap.image.crop((cx0, cy0, cx1, cy1))
            bg_pm = pil_to_qpixmap(sub_img)
            actual_rect = Rect(vrect.x + cx0, vrect.y + cy0, cx1 - cx0, cy1 - cy0)
            win = _MonitorOverlayWindow(self, scr, actual_rect, bg_pm)
            self.windows.append(win)

        for win in self.windows:
            geom = win.screen_obj.geometry()
            win.setGeometry(geom)
            win.show()
            # Re-apply exact monitor geometry after show() so Windows multi-monitor negative-origin placement never drifts
            win.setGeometry(geom)
            win.raise_()
        if self.windows:
            # Focus the monitor window containing the cursor so Esc/C/F/W work immediately on sub-monitors (#28)
            cx, cy = self.cursor_phys
            focus_win = next((w for w in self.windows if w.phys_rect.contains(cx, cy)), self.windows[0])
            focus_win.activateWindow()
            focus_win.setFocus()
            try:
                import ctypes
                from ctypes import wintypes

                hwnd = int(focus_win.winId())
                if hwnd:
                    ctypes.windll.user32.SetWindowPos(
                        wintypes.HWND(hwnd),
                        wintypes.HWND(-1),  # HWND_TOPMOST
                        0,
                        0,
                        0,
                        0,
                        0x0001 | 0x0002 | 0x0040,  # SWP_NOSIZE | SWP_NOMOVE | SWP_SHOWWINDOW
                    )
                    ctypes.windll.user32.SetForegroundWindow(wintypes.HWND(hwnd))
            except Exception:
                pass

        self._update_snap()
        self._poll_timer.start()

    def _poll_cursor(self) -> None:
        needs_repaint = False
        if self.dim_alpha < 105:
            self.dim_alpha = min(105, self.dim_alpha + 21)
            needs_repaint = True
        px, py = get_cursor_pos()
        moved = (px, py) != self.cursor_phys
        if moved:
            self.on_mouse_move(px, py)
        if self._step_snap_animation():
            needs_repaint = True
        if needs_repaint:
            self._repaint_all()

    def _step_snap_animation(self) -> bool:
        if self.snap_box is None or self.dragging:
            self._anim_snap = None
            return False
        t = self.snap_box.rect
        target = [float(t.x), float(t.y), float(t.w), float(t.h)]
        if self._anim_snap is None:
            self._anim_snap = target
            return False
        alpha = 0.34
        changed = False
        for i in range(4):
            diff = target[i] - self._anim_snap[i]
            if abs(diff) > 0.6:
                self._anim_snap[i] += diff * alpha
                changed = True
            else:
                self._anim_snap[i] = target[i]
        return changed

    def interpolated_snap_rect(self) -> Rect | None:
        if self._anim_snap is None:
            return None
        return Rect(
            int(round(self._anim_snap[0])),
            int(round(self._anim_snap[1])),
            max(1, int(round(self._anim_snap[2]))),
            max(1, int(round(self._anim_snap[3]))),
        )

    def current_selection_rect(self) -> Rect | None:
        if not self.dragging or self.drag_start is None or self.drag_end is None:
            return None
        x0 = min(self.drag_start[0], self.drag_end[0])
        y0 = min(self.drag_start[1], self.drag_end[1])
        x1 = max(self.drag_start[0], self.drag_end[0])
        y1 = max(self.drag_start[1], self.drag_end[1])
        if (x1 - x0) < 4 and (y1 - y0) < 4:
            return None
        return Rect(x0, y0, max(1, x1 - x0), max(1, y1 - y0))

    def _update_snap(self) -> None:
        if not self.snap_enabled or self.dragging:
            self.snap_box = None
            return
        px, py = self.cursor_phys
        self.snap_box = self.uia_snapshot.find_best_at(px, py, level=self.snap_level)

    def _repaint_all(self) -> None:
        for w in self.windows:
            w.update()

    def on_mouse_down(self, px: int, py: int) -> None:
        self.dragging = True
        self.drag_start = (px, py)
        self.drag_end = (px, py)
        self._repaint_all()

    def on_mouse_move(self, px: int, py: int) -> None:
        self.cursor_phys = (px, py)
        if self.dragging:
            self.drag_end = (px, py)
        else:
            self.snap_level = 0
            self._update_snap()
        self._repaint_all()

    def on_mouse_up(self, px: int, py: int) -> None:
        if not self.dragging:
            return
        self.drag_end = (px, py)
        sel = self.current_selection_rect()
        self.dragging = False

        if sel is None:
            # Click without drag -> capture snapped UI element if available
            self._update_snap()
            if self.snap_box is not None:
                sel = self.snap_box.rect
            else:
                self.cancel()
                return

        self._finish(sel)

    def cycle_snap_level(self, delta: int) -> None:
        if not self.snap_enabled or self.dragging:
            return
        hits = self.uia_snapshot.find_all_at(*self.cursor_phys)
        if not hits:
            return
        self.snap_level = (self.snap_level + delta) % len(hits)
        self.snap_box = hits[self.snap_level]
        self._repaint_all()

    def toggle_snap_enabled(self) -> None:
        self.snap_enabled = not self.snap_enabled
        self._update_snap()
        self._repaint_all()

    def capture_current_monitor(self) -> None:
        """Immediately capture the full monitor containing the cursor (F key)."""
        px, py = self.cursor_phys
        for win in self.windows:
            if win.phys_rect.contains(px, py):
                self._finish(win.phys_rect)
                return
        self._finish(self.vcap.virtual_rect)

    def capture_window_under_cursor(self) -> None:
        """Immediately capture the top-level window under the cursor (W key)."""
        hits = self.uia_snapshot.find_all_at(*self.cursor_phys)
        if not hits:
            self.capture_current_monitor()
            return
        # Prefer top-level Window box (largest matching window)
        win_hits = [h for h in hits if h.control_type == "Window"]
        chosen = win_hits[-1] if win_hits else hits[-1]
        self._finish(chosen.rect)

    def copy_color(self, use_rgb: bool = False) -> None:
        text = self.last_color_rgb if use_rgb else self.last_color_hex
        QApplication.clipboard().setText(text)
        self.toast_text = f"Copied {text}!"
        self._repaint_all()
        QTimer.singleShot(1100, self._clear_toast)

    def _clear_toast(self) -> None:
        self.toast_text = ""
        self._repaint_all()

    def _close_all(self) -> None:
        self._poll_timer.stop()
        for w in self.windows:
            try:
                w.releaseMouse()
            except Exception:
                pass
            w.hide()
            w.close()
        self.windows.clear()

    def _finish(self, region: Rect) -> None:
        self._close_all()
        if self.return_region_only:
            self.captured.emit(None, region)
            return
        try:
            cropped = crop_from_virtual_capture(self.vcap, region)
            self.captured.emit(cropped, region)
            return
        except Exception:
            pass
        # Fallback to direct screen grab if virtual-capture bounds differed
        try:
            from ..capture_engine import capture_region

            direct = capture_region(region)
            self.captured.emit(direct, region)
        except Exception:
            self.cancelled.emit()

    def cancel(self) -> None:
        self._close_all()
        self.cancelled.emit()
