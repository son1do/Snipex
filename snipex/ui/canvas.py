from __future__ import annotations

import math
from typing import TYPE_CHECKING

from PySide6.QtCore import QPoint, QPointF, QRect, QRectF, QSize, Qt, QTimer
from PySide6.QtGui import QColor, QLinearGradient, QMouseEvent, QPainter, QPainterPath, QPen, QPixmap, QWheelEvent
from PySide6.QtWidgets import QWidget

from ..annotations import AnnotationItem
from .theme import pil_to_qpixmap

if TYPE_CHECKING:
    from .editor import EditorWindow


class _DotGridViewport(QWidget):
    """Switchable backdrop (dots / checkerboard / solid dark) behind the canvas (#23)."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.pattern = "dots"  # "dots" | "checker" | "solid"

    def cycle_pattern(self) -> str:
        order = ("dots", "checker", "solid")
        self.pattern = order[(order.index(self.pattern) + 1) % len(order)]
        self.update()
        return self.pattern

    def paintEvent(self, event) -> None:
        super().paintEvent(event)
        painter = QPainter(self)
        w, h = self.width(), self.height()
        if self.pattern == "checker":
            cell = 16
            c1 = QColor(42, 48, 62, 180)
            c2 = QColor(28, 34, 46, 180)
            for row, y in enumerate(range(0, h, cell)):
                for col, x in enumerate(range(0, w, cell)):
                    painter.fillRect(x, y, cell, cell, c1 if (row + col) % 2 == 0 else c2)
        elif self.pattern == "solid":
            painter.fillRect(0, 0, w, h, QColor(15, 19, 28, 220))
        else:
            painter.setPen(QColor(255, 255, 255, 22))
            step = 20
            for y in range(10, h, step):
                for x in range(10, w, step):
                    painter.drawPoint(x, y)
        painter.end()


class _ImageCanvas(QWidget):
    """Interactive canvas with vector handles, live ghost preview, Ctrl+wheel zoom, and panning."""

    HANDLE_R = 6

    def __init__(self, editor: "EditorWindow") -> None:
        super().__init__()
        self.editor = editor
        self.pixmap = pil_to_qpixmap(editor.current_image)
        self._scaled_pixmap: QPixmap | None = None
        self.zoom = 1.0

        self.drag_start: QPoint | None = None
        self.drag_end: QPoint | None = None
        self._freehand_points: list[tuple[int, int]] = []
        self._freehand_points_f: list[tuple[float, float]] = []
        self._live_pen_strokes: list[list[tuple[float, float]]] = []
        self._smooth_pos: tuple[float, float] | None = None
        self._prev_hover_pos: QPoint | None = None
        self._hud_text: str = ""
        self._hud_timer = QTimer(self)
        self._hud_timer.setSingleShot(True)
        self._hud_timer.setInterval(850)
        self._hud_timer.timeout.connect(self._clear_hud)

        self.moving_item_idx: int | None = None
        self.move_start_base: tuple[int, int] | None = None
        self.move_delta_base: tuple[int, int] = (0, 0)

        self.resizing_item_idx: int | None = None
        self.resizing_handle: str | None = None  # "tl"|"tr"|"bl"|"br"|"p0"|"p1"
        self.resize_preview_coords: tuple[int, int, int, int] | None = None

        # Interactive crop state (in active base image coordinates)
        self.crop_rect_base: list[int] | None = None  # [x0, y0, x1, y1]
        self._crop_drag_mode: str | None = None
        self._crop_drag_anchor: tuple[int, int] | None = None
        self._crop_drag_orig: list[int] | None = None

        self._panning = False
        self._pan_last_global: QPointF | None = None
        self.space_held = False

        self._hover_pos: QPoint | None = None
        self._align_guides: list[tuple[str, int]] = []  # ("v"|"h", base_coord) (#21)
        # AI processing shimmer scan overlay (#21)
        self._ai_shimmer_active = False
        self._ai_shimmer_phase = 0.0
        self._ai_shimmer_timer = QTimer(self)
        self._ai_shimmer_timer.setInterval(35)
        self._ai_shimmer_timer.timeout.connect(self._tick_ai_shimmer)
        # Interactive before/after split compare slider (#22)
        self._split_compare_enabled = False
        self._split_orig_pixmap: QPixmap | None = None
        self._split_ratio = 0.5
        self._dragging_split = False
        # Non-destructive overlay guides: "none" | "thirds" | "grid" | "safe169" (#24)
        self._overlay_guide_mode = "none"
        self._clipping_pixmap: QPixmap | None = None
        # AI hard-mask brush strokes in base image coordinates (#10)
        self._ai_mask_strokes: list[tuple[list[tuple[int, int]], int]] = []
        self._clone_source_base: tuple[int, int] | None = None
        self._persp_points: list[list[float]] | None = None  # [TL, TR, BR, BL] in base coords (#12)
        self._persp_drag_idx: int | None = None
        self.setMouseTracking(True)
        self._update_size()

    def clear_ai_mask(self) -> None:
        self._ai_mask_strokes.clear()
        self.update()

    def start_perspective_mode(self) -> None:
        base = self.editor.doc.active_base_image
        bw, bh = float(base.width), float(base.height)
        mx, my = bw * 0.08, bh * 0.08
        self._persp_points = [
            [mx, my],
            [bw - mx, my],
            [bw - mx, bh - my],
            [mx, bh - my],
        ]
        self._persp_drag_idx = None
        self.update()

    def clear_perspective_mode(self) -> None:
        self._persp_points = None
        self._persp_drag_idx = None
        self.update()

    def get_perspective_points(self) -> list[tuple[float, float]] | None:
        if not self._persp_points or len(self._persp_points) != 4:
            return None
        return [(float(p[0]), float(p[1])) for p in self._persp_points]

    def has_ai_mask(self) -> bool:
        return bool(self._ai_mask_strokes)

    def build_ai_mask_image(self, size: tuple[int, int]):
        from PIL import Image, ImageDraw

        mask = Image.new("L", size, 0)
        draw = ImageDraw.Draw(mask)
        for pts, bw in self._ai_mask_strokes:
            if len(pts) >= 2:
                draw.line(pts, fill=255, width=bw, joint="curve")
            rad = max(2, bw // 2)
            for px, py in pts:
                draw.ellipse((px - rad, py - rad, px + rad, py + rad), fill=255)
        return mask

    def set_overlay_guide(self, mode: str) -> None:
        self._overlay_guide_mode = mode if mode in ("none", "thirds", "grid", "safe169") else "none"
        self.update()

    def set_clipping_overlay(self, pixmap: QPixmap | None) -> None:
        self._clipping_pixmap = pixmap
        self.update()

    def set_ai_shimmer(self, active: bool) -> None:
        self._ai_shimmer_active = bool(active)
        if active:
            self._ai_shimmer_phase = 0.0
            self._ai_shimmer_timer.start()
        else:
            self._ai_shimmer_timer.stop()
        self.update()

    def _tick_ai_shimmer(self) -> None:
        self._ai_shimmer_phase = (self._ai_shimmer_phase + 0.035) % 1.4
        self.update()

    def set_split_compare(self, enabled: bool, orig_img=None) -> None:
        self._split_compare_enabled = bool(enabled)
        self._dragging_split = False
        if enabled and orig_img is not None:
            self._split_orig_pixmap = pil_to_qpixmap(orig_img)
        elif not enabled:
            self._split_orig_pixmap = None
        self.update()

    def set_image(self, img: Image.Image) -> None:
        self.pixmap = pil_to_qpixmap(img)
        self._scaled_pixmap = None
        self._update_size()
        self.update()

    def append_live_pen_stroke(self, pts_f: list[tuple[float, float]]) -> None:
        if pts_f:
            self._live_pen_strokes.append(list(pts_f))
            self.update()

    def show_hud(self, text: str) -> None:
        """Briefly display a translucent floating HUD pill near the bottom of the canvas (#23)."""
        self._hud_text = str(text).strip()
        if self._hud_text:
            self._hud_timer.start()
        else:
            self._hud_timer.stop()
        self.update()

    def _clear_hud(self) -> None:
        self._hud_text = ""
        self.update()

    def clear_live_pen_strokes(self) -> None:
        if self._live_pen_strokes:
            self._live_pen_strokes.clear()
            self.update()

    def _get_display_pixmap(self) -> QPixmap:
        """Return a zoom-matched cached QPixmap so paintEvent does fast 1:1 blits."""
        target = self.size()
        if self.pixmap.isNull() or self.pixmap.size() == target:
            return self.pixmap
        if self._scaled_pixmap is None or self._scaled_pixmap.size() != target:
            self._scaled_pixmap = self.pixmap.scaled(
                target,
                Qt.AspectRatioMode.IgnoreAspectRatio,
                Qt.TransformationMode.SmoothTransformation,
            )
        return self._scaled_pixmap

    def _to_base_pt_f(self, pos_f: QPointF) -> tuple[float, float]:
        """Convert widget coordinates to sub-pixel base image coordinates without integer quantization."""
        rx = pos_f.x() / max(1e-6, self.zoom)
        ry = pos_f.y() / max(1e-6, self.zoom)
        ox, oy = self.editor.doc.content_offset
        bw, bh = self.editor.doc.active_base_image.size
        bx = max(0.0, min(float(max(0, bw - 1)), rx - float(ox)))
        by = max(0.0, min(float(max(0, bh - 1)), ry - float(oy)))
        return bx, by

    def _pen_max_widget_radius(self) -> float:
        tool = self.editor.active_tool
        if tool == "eraser":
            return max(10.0, max(8.0, self.editor.stroke_width * 2.5) * self.zoom) + 8.0
        if tool == "mosaic_brush":
            return max(10.0, self.editor.stroke_width * 2.5 * self.zoom) + 8.0
        if tool == "highlighter":
            return max(8.0, self.editor.stroke_width * 2.0 * self.zoom) + 8.0
        ow = max(1, int(getattr(self.editor, "outline_width", 3)))
        return max(6.0, (self.editor.stroke_width * 0.5 + ow * 2.5) * self.zoom) + 10.0

    def _update_dirty_points(self, pts: list[QPointF], pad: float) -> None:
        if not pts:
            return
        xs = [p.x() for p in pts]
        ys = [p.y() for p in pts]
        x0 = max(0, int(math.floor(min(xs) - pad)))
        y0 = max(0, int(math.floor(min(ys) - pad)))
        x1 = min(self.width(), int(math.ceil(max(xs) + pad)) + 1)
        y1 = min(self.height(), int(math.ceil(max(ys) + pad)) + 1)
        if x1 > x0 and y1 > y0:
            self.update(QRect(x0, y0, x1 - x0, y1 - y0))

    def set_zoom(self, zoom: float, anchor_viewport: QPointF | None = None) -> None:
        old_zoom = self.zoom
        new_zoom = max(0.15, min(5.0, zoom))
        if abs(new_zoom - old_zoom) < 1e-4:
            return

        scroll = self.editor.scroll_area
        hbar = scroll.horizontalScrollBar()
        vbar = scroll.verticalScrollBar()
        if anchor_viewport is not None:
            content_x = (hbar.value() + anchor_viewport.x()) / old_zoom
            content_y = (vbar.value() + anchor_viewport.y()) / old_zoom
        else:
            content_x = content_y = None

        self.zoom = new_zoom
        self._scaled_pixmap = None
        self._update_size()

        if anchor_viewport is not None and content_x is not None and content_y is not None:
            hbar.setValue(int(round(content_x * new_zoom - anchor_viewport.x())))
            vbar.setValue(int(round(content_y * new_zoom - anchor_viewport.y())))

        self.update()
        self.editor._update_status()

    def fit_to_viewport(self) -> None:
        """Fit image to viewport; gently zoom small captures up to 200% for easier editing (#5)."""
        vp = self.editor.scroll_area.viewport().size()
        if self.pixmap.width() <= 0 or self.pixmap.height() <= 0:
            return
        zx = (vp.width() - 36) / float(self.pixmap.width())
        zy = (vp.height() - 36) / float(self.pixmap.height())
        fit = min(zx, zy)
        max_auto = 2.0 if max(self.pixmap.width(), self.pixmap.height()) <= 420 else 1.0
        self.set_zoom(min(max_auto, max(0.15, fit)))

    def fit_width_to_viewport(self) -> None:
        """Fit image width to viewport (ideal for tall scroll captures #19)."""
        vp = self.editor.scroll_area.viewport().size()
        if self.pixmap.width() <= 0:
            return
        zx = (vp.width() - 36) / float(self.pixmap.width())
        self.set_zoom(min(2.0, max(0.15, zx)))

    def _update_size(self) -> None:
        w = max(1, int(round(self.pixmap.width() * self.zoom)))
        h = max(1, int(round(self.pixmap.height() * self.zoom)))
        self.setFixedSize(w, h)

    def _to_rendered_pt(self, pt: QPoint) -> tuple[int, int]:
        ix = int(round(pt.x() / self.zoom))
        iy = int(round(pt.y() / self.zoom))
        ix = max(0, min(self.pixmap.width() - 1, ix))
        iy = max(0, min(self.pixmap.height() - 1, iy))
        return ix, iy

    def _base_to_widget_pt(self, bx: float, by: float) -> QPointF:
        ox, oy = self.editor.doc.content_offset
        return QPointF((bx + ox) * self.zoom, (by + oy) * self.zoom)

    def _get_item_handles(self, item: AnnotationItem) -> dict[str, QPointF]:
        if item.kind == "arrow":
            return {
                "p0": self._base_to_widget_pt(item.x0, item.y0),
                "p1": self._base_to_widget_pt(item.x1, item.y1),
            }
        if item.kind in ("text", "pen", "highlighter", "mosaic_brush"):
            return {}
        b = item.bounds()
        return {
            "tl": self._base_to_widget_pt(b.x, b.y),
            "tr": self._base_to_widget_pt(b.right, b.y),
            "bl": self._base_to_widget_pt(b.x, b.bottom),
            "br": self._base_to_widget_pt(b.right, b.bottom),
        }

    def _hit_handle(self, item: AnnotationItem, pos: QPointF) -> str | None:
        for name, hpt in self._get_item_handles(item).items():
            if math.hypot(pos.x() - hpt.x(), pos.y() - hpt.y()) <= self.HANDLE_R + 4:
                return name
        return None

    def start_crop_mode(self) -> None:
        w, h = self.editor.doc.active_base_image.size
        self.crop_rect_base = [0, 0, w, h]
        self._crop_drag_mode = None
        self.update()

    def clear_crop_mode(self) -> None:
        self.crop_rect_base = None
        self._crop_drag_mode = None
        self._crop_drag_anchor = None
        self._crop_drag_orig = None
        self.update()

    def _crop_widget_rect(self) -> QRectF | None:
        if self.crop_rect_base is None:
            return None
        x0, y0, x1, y1 = self.crop_rect_base
        p0 = self._base_to_widget_pt(x0, y0)
        p1 = self._base_to_widget_pt(x1, y1)
        return QRectF(p0, p1).normalized()

    def _apply_crop_aspect(self, x0: int, y0: int, x1: int, y1: int, mode: str, max_w: int, max_h: int) -> list[int]:
        ratio = self.editor.crop_aspect_ratio
        if ratio is None or ratio <= 0:
            return [x0, y0, x1, y1]
        w = max(8, x1 - x0)
        h = max(8, y1 - y0)
        if mode in ("t", "b"):
            w = max(8, int(round(h * ratio)))
            cx = (x0 + x1) // 2
            nx0 = max(0, min(max_w - w, cx - w // 2))
            nx1 = min(max_w, nx0 + w)
            h = max(8, int(round((nx1 - nx0) / ratio)))
            if mode == "t":
                ny0 = max(0, y1 - h)
                return [nx0, ny0, nx1, y1]
            return [nx0, y0, nx1, min(max_h, y0 + h)]
        # Width-driven adjustment (handles "new", "l", "r", and 4 corners)
        target_h = max(8, int(round(w / ratio)))
        if target_h > max_h:
            target_h = max_h
            w = max(8, int(round(target_h * ratio)))
        if "t" in mode:
            ny0 = max(0, y1 - target_h)
            ny1 = y1
            actual_h = ny1 - ny0
            actual_w = max(8, int(round(actual_h * ratio)))
            if "l" in mode:
                nx0 = max(0, x1 - actual_w)
                return [nx0, ny0, x1, ny1]
            nx1 = min(max_w, x0 + actual_w)
            return [x0, ny0, nx1, ny1]
        ny0 = y0
        ny1 = min(max_h, y0 + target_h)
        actual_h = ny1 - ny0
        actual_w = max(8, int(round(actual_h * ratio)))
        if "l" in mode:
            nx0 = max(0, x1 - actual_w)
            return [nx0, ny0, x1, ny1]
        nx1 = min(max_w, x0 + actual_w)
        return [x0, ny0, nx1, ny1]

    def snap_crop_to_aspect(self) -> None:
        if self.crop_rect_base is None:
            return
        ratio = self.editor.crop_aspect_ratio
        if ratio is None or ratio <= 0:
            return
        cb_w, cb_h = self.editor.doc.active_base_image.size
        x0, y0, x1, y1 = self.crop_rect_base
        cx, cy = (x0 + x1) / 2.0, (y0 + y1) / 2.0
        w, h = max(8, x1 - x0), max(8, y1 - y0)
        if w / h > ratio:
            w = max(8, int(round(h * ratio)))
        else:
            h = max(8, int(round(w / ratio)))
        w = min(w, cb_w)
        h = min(h, cb_h)
        nx0 = max(0, min(cb_w - w, int(round(cx - w / 2.0))))
        ny0 = max(0, min(cb_h - h, int(round(cy - h / 2.0))))
        self.crop_rect_base = [nx0, ny0, nx0 + w, ny0 + h]
        self.update()

    def _hit_crop_handle(self, pos: QPointF) -> str | None:
        r = self._crop_widget_rect()
        if r is None:
            return None
        mx, my = r.center().x(), r.center().y()
        handles = {
            "tl": r.topLeft(),
            "tr": r.topRight(),
            "bl": r.bottomLeft(),
            "br": r.bottomRight(),
            "t": QPointF(mx, r.top()),
            "b": QPointF(mx, r.bottom()),
            "l": QPointF(r.left(), my),
            "r": QPointF(r.right(), my),
        }
        for name, hpt in handles.items():
            if math.hypot(pos.x() - hpt.x(), pos.y() - hpt.y()) <= 11.0:
                return name
        if r.contains(pos):
            return "move"
        return "new"

    def paintEvent(self, event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        ev_rect = event.rect()
        disp_pm = self._get_display_pixmap()
        if not disp_pm.isNull():
            painter.drawPixmap(ev_rect, disp_pm, ev_rect)
        if self._clipping_pixmap is not None and not self._clipping_pixmap.isNull():
            painter.drawPixmap(self.rect(), self._clipping_pixmap)

        # Selected annotation outline, handles, and live ghost preview during move/resize
        sel_idx = self.editor.selected_item_idx
        if sel_idx is not None and 0 <= sel_idx < len(self.editor.doc.items):
            item = self.editor.doc.items[sel_idx]
            if self.resizing_item_idx == sel_idx and self.resize_preview_coords is not None:
                x0, y0, x1, y1 = self.resize_preview_coords
            else:
                dx, dy = self.move_delta_base if self.moving_item_idx == sel_idx else (0, 0)
                if item.kind in ("text", "pen", "highlighter", "mosaic_brush"):
                    b = item.bounds()
                    x0, y0, x1, y1 = b.x + dx, b.y + dy, b.right + dx, b.bottom + dy
                else:
                    x0, y0, x1, y1 = item.x0 + dx, item.y0 + dy, item.x1 + dx, item.y1 + dy

            p0 = self._base_to_widget_pt(x0, y0)
            p1 = self._base_to_widget_pt(x1, y1)
            is_dragging_live = (self.moving_item_idx == sel_idx) or (self.resizing_item_idx == sel_idx)

            if item.kind == "arrow":
                if is_dragging_live:
                    ghost_col = QColor(item.color)
                    ghost_col.setAlpha(200)
                    painter.setPen(QPen(ghost_col, max(2.0, item.width * self.zoom)))
                    painter.drawLine(p0, p1)
                painter.setPen(QPen(QColor("#38bdf8"), 1.6, Qt.PenStyle.DashLine))
                painter.drawLine(p0, p1)
                for hpt in (p0, p1):
                    painter.setPen(QPen(QColor("#0f172a"), 1.5))
                    painter.setBrush(QColor("#38bdf8"))
                    painter.drawEllipse(hpt, self.HANDLE_R, self.HANDLE_R)
            else:
                r = QRectF(p0, p1).normalized()
                if is_dragging_live:
                    ghost_col = QColor(item.color)
                    ghost_col.setAlpha(185)
                    painter.setPen(QPen(ghost_col, max(2.0, item.width * self.zoom)))
                    painter.setBrush(QColor(56, 189, 248, 42))
                    painter.drawRect(r)
                painter.setPen(QPen(QColor("#38bdf8"), 1.8, Qt.PenStyle.DashLine))
                painter.setBrush(QColor(56, 189, 248, 22))
                painter.drawRect(r)
                if item.kind not in ("text", "pen", "highlighter", "mosaic_brush"):
                    for hpt in (r.topLeft(), r.topRight(), r.bottomLeft(), r.bottomRight()):
                        painter.setPen(QPen(QColor("#0f172a"), 1.5))
                        painter.setBrush(QColor("#e0f2fe"))
                        painter.drawRect(
                            QRectF(
                                hpt.x() - self.HANDLE_R / 2,
                                hpt.y() - self.HANDLE_R / 2,
                                self.HANDLE_R,
                                self.HANDLE_R,
                            )
                        )

        # Interactive crop overlay (dim outside + rule-of-thirds + 8 resize handles + dimension badge)
        if self.editor.active_tool == "crop" and self.crop_rect_base is not None:
            cr = self._crop_widget_rect()
            if cr is not None:
                # Dim 4 regions outside crop box
                dim = QColor(0, 0, 0, 145)
                w_all, h_all = float(self.width()), float(self.height())
                painter.fillRect(QRectF(0, 0, w_all, max(0.0, cr.top())), dim)
                painter.fillRect(QRectF(0, cr.bottom(), w_all, max(0.0, h_all - cr.bottom())), dim)
                painter.fillRect(QRectF(0, cr.top(), max(0.0, cr.left()), cr.height()), dim)
                painter.fillRect(QRectF(cr.right(), cr.top(), max(0.0, w_all - cr.right()), cr.height()), dim)

                # Composition guide overlay inside crop box (#19: thirds / golden / cross / none)
                gmode = getattr(self.editor, "crop_guide_mode", "thirds")
                if gmode != "none":
                    painter.setPen(QPen(QColor(255, 255, 255, 85), 1.0))
                    if gmode == "thirds":
                        ratios = (1.0 / 3.0, 2.0 / 3.0)
                    elif gmode == "golden":
                        ratios = (0.382, 0.618)
                    else:  # cross
                        ratios = (0.5,)
                    for rv in ratios:
                        gx = cr.left() + cr.width() * rv
                        gy = cr.top() + cr.height() * rv
                        painter.drawLine(QPointF(gx, cr.top()), QPointF(gx, cr.bottom()))
                        painter.drawLine(QPointF(cr.left(), gy), QPointF(cr.right(), gy))

                # Crisp crop border
                painter.setPen(QPen(QColor("#38bdf8"), 2.0))
                painter.setBrush(Qt.BrushStyle.NoBrush)
                painter.drawRect(cr)

                # 8 handles (corners + edge midpoints)
                mx, my = cr.center().x(), cr.center().y()
                for hpt in (
                    cr.topLeft(),
                    cr.topRight(),
                    cr.bottomLeft(),
                    cr.bottomRight(),
                    QPointF(mx, cr.top()),
                    QPointF(mx, cr.bottom()),
                    QPointF(cr.left(), my),
                    QPointF(cr.right(), my),
                ):
                    painter.setPen(QPen(QColor("#0f172a"), 1.5))
                    painter.setBrush(QColor("#ffffff"))
                    painter.drawRect(QRectF(hpt.x() - 4.5, hpt.y() - 4.5, 9.0, 9.0))

                # Live dimension badge
                cw = abs(self.crop_rect_base[2] - self.crop_rect_base[0])
                ch = abs(self.crop_rect_base[3] - self.crop_rect_base[1])
                dim_txt = f"{cw} × {ch} px  [Enter:確定 / Esc:中止]"
                fm = painter.fontMetrics()
                tw = fm.horizontalAdvance(dim_txt) + 16
                th = fm.height() + 8
                bx = max(4.0, min(w_all - tw - 4.0, cr.left()))
                by = cr.top() - th - 6.0 if cr.top() > th + 10.0 else cr.top() + 6.0
                painter.setPen(QPen(QColor(186, 230, 253, 180), 1.0))
                painter.setBrush(QColor(15, 23, 42, 215))
                painter.drawRoundedRect(QRectF(bx, by, tw, th), 6.0, 6.0)
                painter.setPen(QColor("#f8fafc"))
                painter.drawText(QRectF(bx + 8.0, by, tw - 16.0, th), Qt.AlignmentFlag.AlignVCenter, dim_txt)

        # Live pen session vector overlay + active drag preview (0ms commit, unified outline passes)
        has_live_pen = bool(self._live_pen_strokes) and self.editor.active_tool == "pen"
        has_active_freehand = bool(self._freehand_points_f) and self.editor.active_tool in ("pen", "highlighter", "mosaic_brush", "eraser")
        if has_live_pen or has_active_freehand:
            tool = self.editor.active_tool
            if tool == "eraser":
                color = QColor(244, 114, 182, 140)
                pen_w = max(12.0, max(8.0, self.editor.stroke_width * 2.5) * 2.0 * self.zoom)
            elif tool == "mosaic_brush":
                color = QColor(56, 189, 248, 130)
                pen_w = max(12.0, self.editor.stroke_width * 4.5 * self.zoom)
            elif tool == "highlighter":
                color = QColor(self.editor.stroke_color)
                color.setAlpha(105)
                pen_w = max(8.0, self.editor.stroke_width * 3.5 * self.zoom)
            else:
                color = QColor(self.editor.stroke_color)
                pen_w = max(1.5, self.editor.stroke_width * self.zoom)

            all_f_strokes: list[list[tuple[float, float]]] = []
            if has_live_pen:
                all_f_strokes.extend(self._live_pen_strokes)
            if has_active_freehand:
                all_f_strokes.append(self._freehand_points_f)

            stroke_geoms: list[tuple[list[QPointF], QPainterPath]] = []
            for st in all_f_strokes:
                wpts = [self._base_to_widget_pt(px, py) for px, py in st]
                stroke_geoms.append((wpts, self._build_smooth_path(wpts)))

            def _stroke_all(p_pen: QPen) -> None:
                for wpts, spath in stroke_geoms:
                    if len(wpts) == 1:
                        r = p_pen.widthF() * 0.5
                        painter.setPen(Qt.PenStyle.NoPen)
                        painter.setBrush(p_pen.color())
                        painter.drawEllipse(wpts[0], r, r)
                    else:
                        painter.setPen(p_pen)
                        painter.setBrush(Qt.BrushStyle.NoBrush)
                        painter.drawPath(spath)

            pstyle = str(getattr(self.editor, "pen_style", "normal")) if tool == "pen" else "normal"
            if tool == "pen" and pstyle == "neon":
                glow_col = QColor(getattr(self.editor, "outline_color", "") or self.editor.stroke_color)
                glow_col.setAlpha(95)
                ow_val = max(1, int(getattr(self.editor, "outline_width", 3)))
                _stroke_all(QPen(glow_col, max(4.0, (self.editor.stroke_width + ow_val * 4) * self.zoom), Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
                color = QColor("#FFFFFF")
            elif tool == "pen" and pstyle == "double_outline":
                ow_val = max(1, int(getattr(self.editor, "outline_width", 3)))
                mid_col = QColor(getattr(self.editor, "outline_color", "") or "#FF5CA8")
                ext_w = max(4.0, (self.editor.stroke_width + ow_val * 4) * self.zoom)
                mid_w = max(2.5, (self.editor.stroke_width + ow_val * 2) * self.zoom)
                _stroke_all(QPen(QColor("#FFFFFF"), ext_w, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
                _stroke_all(QPen(mid_col, mid_w, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
            elif tool == "pen" and getattr(self.editor, "pen_outline_enabled", False) and getattr(self.editor, "outline_color", ""):
                out_w = max(2.5, (self.editor.stroke_width + max(1, int(getattr(self.editor, "outline_width", 3))) * 2) * self.zoom)
                _stroke_all(QPen(QColor(self.editor.outline_color), out_w, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
            if tool == "pen" and pstyle in ("sparkle", "pearl"):
                color = QColor(getattr(self.editor, "outline_color", "") or self.editor.stroke_color)
                pen = QPen(color, max(2.0, pen_w * 0.8), Qt.PenStyle.DotLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin)
            else:
                pen = QPen(color, pen_w, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin)
            _stroke_all(pen)

        # Hover brush-size preview ring (paint-app style cursor)
        if (
            self._hover_pos is not None
            and not self._freehand_points_f
            and not self._panning
            and self.editor.active_tool in ("pen", "highlighter", "mosaic_brush", "eraser")
            and not self.pixmap.isNull()
        ):
            tool = self.editor.active_tool
            hp = QPointF(float(self._hover_pos.x()), float(self._hover_pos.y()))
            if tool == "eraser":
                rad = max(6.0, max(8.0, self.editor.stroke_width * 2.5) * self.zoom)
                painter.setPen(QPen(QColor(255, 255, 255, 225), 1.5, Qt.PenStyle.DashLine))
                painter.setBrush(QColor(244, 114, 182, 42))
                painter.drawEllipse(hp, rad, rad)
                painter.setPen(Qt.PenStyle.NoPen)
                painter.setBrush(QColor(255, 255, 255, 210))
                painter.drawEllipse(hp, 1.4, 1.4)
            elif tool == "mosaic_brush":
                rad = max(6.0, self.editor.stroke_width * 2.25 * self.zoom)
                painter.setPen(QPen(QColor(56, 189, 248, 200), 1.4, Qt.PenStyle.DashLine))
                painter.setBrush(QColor(56, 189, 248, 35))
                painter.drawEllipse(hp, rad, rad)
            elif tool == "highlighter":
                rad = max(4.0, self.editor.stroke_width * 1.75 * self.zoom)
                hc = QColor(self.editor.stroke_color)
                hc.setAlpha(60)
                painter.setPen(QPen(QColor(self.editor.stroke_color), 1.2))
                painter.setBrush(hc)
                painter.drawEllipse(hp, rad, rad)
            else:
                rad = max(2.0, self.editor.stroke_width * 0.5 * self.zoom)
                has_out = getattr(self.editor, "pen_outline_enabled", False) and bool(getattr(self.editor, "outline_color", ""))
                pstyle = str(getattr(self.editor, "pen_style", "normal"))
                if has_out or pstyle in ("double_outline", "neon"):
                    ow_val = max(1, int(getattr(self.editor, "outline_width", 3)))
                    orad = rad + ow_val * self.zoom
                    oc = QColor(getattr(self.editor, "outline_color", "") or "#FF5CA8")
                    oc.setAlpha(190)
                    painter.setPen(QPen(oc, 1.4))
                    painter.setBrush(Qt.BrushStyle.NoBrush)
                    painter.drawEllipse(hp, orad, orad)
                ic = QColor(self.editor.stroke_color)
                ic.setAlpha(85)
                painter.setPen(QPen(QColor(255, 255, 255, 215), 1.1))
                painter.setBrush(ic)
                painter.drawEllipse(hp, rad, rad)
                # Center precision dot so user sees exact nib tip
                painter.setPen(Qt.PenStyle.NoPen)
                painter.setBrush(QColor(15, 23, 42, 220))
                painter.drawEllipse(hp, 1.4, 1.4)
        elif self.drag_start is not None and self.drag_end is not None:
            tool = self.editor.active_tool
            color = QColor(self.editor.stroke_color)
            pen = QPen(color, max(2, self.editor.stroke_width))
            if tool in ("mosaic", "blur", "black", "spotlight"):
                pen = QPen(QColor("#38bdf8"), 2, Qt.PenStyle.DashLine)
            painter.setPen(pen)
            painter.setBrush(Qt.BrushStyle.NoBrush)

            if tool == "arrow":
                painter.drawLine(self.drag_start, self.drag_end)
            elif tool in ("ellipse", "focus_blur"):
                if tool == "focus_blur":
                    painter.setPen(QPen(QColor("#38bdf8"), 2, Qt.PenStyle.DashLine))
                painter.drawEllipse(QRect(self.drag_start, self.drag_end).normalized())
            elif tool == "callout":
                painter.drawRoundedRect(QRect(self.drag_start, self.drag_end).normalized(), 8, 8)
            else:
                rect = QRect(self.drag_start, self.drag_end).normalized()
                painter.drawRect(rect)

        # Floating cursor color ring + HEX badge in eyedropper / color-pop / color-key modes (#23)
        if (
            self._hover_pos is not None
            and self.editor.active_tool in ("eyedropper", "color_pop_pick", "color_key", "wb_pick")
            and not self.pixmap.isNull()
        ):
            rx, ry = self._to_rendered_pt(self._hover_pos)
            bx, by = self.editor.doc.rendered_to_base_pt(rx, ry)
            if self.editor.active_tool == "color_pop_pick":
                src_raw = self.editor.doc.active_base_image
                ang = float(self.editor.doc.state.free_angle)
                mode = str(self.editor.doc.state.free_angle_mode)
                if abs(ang) >= 0.05:
                    cache_key = (id(src_raw), round(ang, 2), mode)
                    cached = getattr(self, "_color_pop_rot_cache", None)
                    if cached is not None and cached[0] == cache_key:
                        src = cached[1]
                    else:
                        from ..image_effects import apply_free_rotate

                        src = apply_free_rotate(src_raw, ang, mode=mode)
                        self._color_pop_rot_cache = (cache_key, src)
                else:
                    src = src_raw
            elif self.editor.active_tool == "color_key":
                src = self.editor.doc.active_base_image
            else:
                src = self.editor.doc.enhanced_base_image
            sx = max(0, min(src.width - 1, bx))
            sy = max(0, min(src.height - 1, by))
            px_val = src.getpixel((sx, sy))
            if isinstance(px_val, int):
                r = g = b = px_val
            else:
                r, g, b = int(px_val[0]), int(px_val[1]), int(px_val[2])
            hx = f"#{r:02X}{g:02X}{b:02X}"
            px_c, py_c = self._hover_pos.x(), self._hover_pos.y()
            bx_c = min(max(8, px_c + 16), max(8, self.width() - 96))
            by_c = max(8, py_c - 34)
            pill = QRectF(float(bx_c), float(by_c), 88.0, 24.0)
            painter.setPen(QPen(QColor(255, 255, 255, 190), 1.2))
            painter.setBrush(QColor(12, 12, 16, 225))
            painter.drawRoundedRect(pill, 7.0, 7.0)
            painter.setPen(QPen(QColor(255, 255, 255, 220), 1.0))
            painter.setBrush(QColor(r, g, b))
            painter.drawEllipse(QRectF(bx_c + 6.0, by_c + 5.0, 14.0, 14.0))
            painter.setPen(QColor("#f8fafc"))
            painter.drawText(QRectF(bx_c + 24.0, by_c, 60.0, 24.0), Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft, hx)

        # AI hard-mask brush overlay (#10)
        if self._ai_mask_strokes or (self.editor.active_tool == "ai_mask" and self._freehand_points):
            strokes = list(self._ai_mask_strokes)
            if self.editor.active_tool == "ai_mask" and self._freehand_points:
                strokes.append((self._freehand_points, max(16, self.editor.stroke_width * 5)))
            for pts, bw in strokes:
                if not pts:
                    continue
                pen = QPen(
                    QColor(236, 72, 153, 145),
                    max(4.0, bw * self.zoom),
                    Qt.PenStyle.SolidLine,
                    Qt.PenCapStyle.RoundCap,
                    Qt.PenJoinStyle.RoundJoin,
                )
                painter.setPen(pen)
                if len(pts) == 1:
                    p0 = self._base_to_widget_pt(pts[0][0], pts[0][1])
                    painter.drawPoint(p0)
                else:
                    wpts = [self._base_to_widget_pt(x, y) for (x, y) in pts]
                    for i in range(len(wpts) - 1):
                        painter.drawLine(wpts[i], wpts[i + 1])

        # Clone stamp & local retouch brush live stroke + cursor circle (#7, #8, #9)
        if self.editor.active_tool in ("clone", "retouch_brush"):
            rad_px = max(4.0, getattr(self.editor, "retouch_radius", 28) * self.zoom)
            if self._freehand_points:
                pen = QPen(
                    QColor(56, 189, 248, 120) if self.editor.active_tool == "clone" else QColor(250, 204, 21, 120),
                    rad_px * 2.0,
                    Qt.PenStyle.SolidLine,
                    Qt.PenCapStyle.RoundCap,
                    Qt.PenJoinStyle.RoundJoin,
                )
                painter.setPen(pen)
                if len(self._freehand_points) == 1:
                    painter.drawPoint(self._base_to_widget_pt(self._freehand_points[0][0], self._freehand_points[0][1]))
                else:
                    wpts = [self._base_to_widget_pt(x, y) for (x, y) in self._freehand_points]
                    for i in range(len(wpts) - 1):
                        painter.drawLine(wpts[i], wpts[i + 1])
            if self._hover_pos is not None:
                hx, hy = self._hover_pos.x(), self._hover_pos.y()
                painter.setPen(QPen(QColor(255, 255, 255, 210), 1.4, Qt.PenStyle.DashLine))
                painter.setBrush(Qt.BrushStyle.NoBrush)
                painter.drawEllipse(QPointF(hx, hy), rad_px, rad_px)
            if self.editor.active_tool == "clone" and self._clone_source_base is not None:
                sp = self._base_to_widget_pt(self._clone_source_base[0], self._clone_source_base[1])
                sx_w, sy_w = int(round(sp.x())), int(round(sp.y()))
                painter.setPen(QPen(QColor("#38bdf8"), 2.0))
                painter.drawLine(sx_w - 8, sy_w, sx_w + 8, sy_w)
                painter.drawLine(sx_w, sy_w - 8, sx_w, sy_w + 8)
                painter.drawEllipse(QPointF(sx_w, sy_w), 6.0, 6.0)

        # Non-destructive overlay guides (thirds / grid / 16:9 safe zone) (#24)
        if self.editor.active_tool == "perspective" and self._persp_points and len(self._persp_points) == 4:
            wpts = [self._base_to_widget_pt(int(round(p[0])), int(round(p[1]))) for p in self._persp_points]
            painter.setPen(QPen(QColor("#38bdf8"), 2.0))
            painter.setBrush(QColor(56, 189, 248, 28))
            poly = QPainterPath()
            poly.moveTo(wpts[0])
            for wp in wpts[1:]:
                poly.lineTo(wp)
            poly.closeSubpath()
            painter.drawPath(poly)
            painter.setPen(QPen(QColor(186, 230, 253, 120), 1.0, Qt.PenStyle.DashLine))
            for frac in (1.0 / 3.0, 2.0 / 3.0):
                top_p = QPointF(wpts[0].x() + (wpts[1].x() - wpts[0].x()) * frac, wpts[0].y() + (wpts[1].y() - wpts[0].y()) * frac)
                bot_p = QPointF(wpts[3].x() + (wpts[2].x() - wpts[3].x()) * frac, wpts[3].y() + (wpts[2].y() - wpts[3].y()) * frac)
                left_p = QPointF(wpts[0].x() + (wpts[3].x() - wpts[0].x()) * frac, wpts[0].y() + (wpts[3].y() - wpts[0].y()) * frac)
                right_p = QPointF(wpts[1].x() + (wpts[2].x() - wpts[1].x()) * frac, wpts[1].y() + (wpts[2].y() - wpts[1].y()) * frac)
                painter.drawLine(top_p, bot_p)
                painter.drawLine(left_p, right_p)
            for idx_h, wp in enumerate(wpts):
                active = idx_h == self._persp_drag_idx
                painter.setPen(QPen(QColor("#0284c7"), 2.0))
                painter.setBrush(QColor("#bae6fd" if active else "#ffffff"))
                painter.drawEllipse(wp, 7.5 if active else 6.5, 7.5 if active else 6.5)

        if self._overlay_guide_mode != "none":
            w, h = self.width(), self.height()
            if self._overlay_guide_mode == "thirds":
                painter.setPen(QPen(QColor(255, 255, 255, 115), 1.0, Qt.PenStyle.DashLine))
                for k in (1, 2):
                    painter.drawLine(int(w * k / 3), 0, int(w * k / 3), h)
                    painter.drawLine(0, int(h * k / 3), w, int(h * k / 3))
            elif self._overlay_guide_mode == "grid":
                painter.setPen(QPen(QColor(255, 255, 255, 75), 1.0, Qt.PenStyle.DotLine))
                for k in range(1, 8):
                    painter.drawLine(int(w * k / 8), 0, int(w * k / 8), h)
                    painter.drawLine(0, int(h * k / 8), w, int(h * k / 8))
            elif self._overlay_guide_mode == "safe169":
                target_h = int(round(w * 9.0 / 16.0))
                if target_h <= h:
                    rx, ry, rw, rh = 0, (h - target_h) // 2, w, target_h
                else:
                    target_w = int(round(h * 16.0 / 9.0))
                    rx, ry, rw, rh = (w - target_w) // 2, 0, target_w, h
                painter.setPen(QPen(QColor(56, 189, 248, 200), 1.5, Qt.PenStyle.DashLine))
                painter.setBrush(Qt.BrushStyle.NoBrush)
                painter.drawRect(rx, ry, max(1, rw - 1), max(1, rh - 1))
                # Inner 90% title safe zone
                sx = rx + int(rw * 0.05)
                sy = ry + int(rh * 0.05)
                sw = int(rw * 0.90)
                sh = int(rh * 0.90)
                painter.setPen(QPen(QColor(250, 204, 21, 175), 1.1, Qt.PenStyle.DotLine))
                painter.drawRect(sx, sy, max(1, sw - 1), max(1, sh - 1))

        # Smart alignment guides while dragging an annotation (#21)
        if self._align_guides and self.moving_item_idx is not None:
            ox, oy = self.editor.doc.content_offset
            painter.setPen(QPen(QColor(56, 189, 248, 210), 1.2, Qt.PenStyle.DashLine))
            for axis, coord in self._align_guides:
                if axis == "v":
                    wx = int(round((coord + ox) * self.zoom))
                    painter.drawLine(wx, 0, wx, self.height())
                else:
                    wy = int(round((coord + oy) * self.zoom))
                    painter.drawLine(0, wy, self.width(), wy)

        # Interactive before/after split compare overlay (#22)
        if self._split_compare_enabled and self._split_orig_pixmap is not None and not self._split_orig_pixmap.isNull():
            sx = max(0, min(self.width(), int(round(self.width() * self._split_ratio))))
            painter.save()
            painter.setClipRect(QRect(0, 0, sx, self.height()))
            painter.drawPixmap(self.rect(), self._split_orig_pixmap)
            painter.restore()
            painter.setPen(QPen(QColor(248, 250, 252, 235), 2.0))
            painter.drawLine(sx, 0, sx, self.height())
            cy = self.height() // 2
            painter.setBrush(QColor(15, 23, 42, 225))
            painter.setPen(QPen(QColor(56, 189, 248, 230), 1.8))
            painter.drawEllipse(QPointF(float(sx), float(cy)), 14.0, 14.0)
            painter.setPen(QColor("#f8fafc"))
            painter.drawText(QRectF(sx - 14.0, cy - 10.0, 28.0, 20.0), Qt.AlignmentFlag.AlignCenter, "◀▶")
            for lx, ltxt in ((10, "元画像"), (max(10, self.width() - 68), "加工後")):
                pill = QRectF(float(lx), 10.0, 58.0, 22.0)
                painter.setPen(Qt.PenStyle.NoPen)
                painter.setBrush(QColor(10, 12, 18, 185))
                painter.drawRoundedRect(pill, 6.0, 6.0)
                painter.setPen(QColor("#f1f5f9"))
                painter.drawText(pill, Qt.AlignmentFlag.AlignCenter, ltxt)

        # AI processing shimmer scan overlay (#21)
        if self._ai_shimmer_active:
            w_f = float(max(1, self.width()))
            h_f = float(max(1, self.height()))
            band_x = (self._ai_shimmer_phase - 0.2) * w_f
            band_w = max(80.0, w_f * 0.28)
            grad = QLinearGradient(band_x - band_w * 0.5, 0.0, band_x + band_w * 0.5, h_f * 0.25)
            grad.setColorAt(0.0, QColor(99, 102, 241, 0))
            grad.setColorAt(0.45, QColor(139, 92, 246, 75))
            grad.setColorAt(0.55, QColor(56, 189, 248, 95))
            grad.setColorAt(1.0, QColor(56, 189, 248, 0))
            painter.fillRect(self.rect(), QColor(8, 10, 18, 70))
            painter.fillRect(self.rect(), grad)
            badge_w = min(210.0, w_f - 20.0)
            badge = QRectF((w_f - badge_w) / 2.0, max(12.0, h_f - 44.0), badge_w, 28.0)
            painter.setPen(QPen(QColor(167, 139, 250, 210), 1.2))
            painter.setBrush(QColor(15, 16, 26, 225))
            painter.drawRoundedRect(badge, 10.0, 10.0)
            painter.setPen(QColor("#f5f3ff"))
            painter.drawText(badge, Qt.AlignmentFlag.AlignCenter, "✨ Nano Banana 3 処理中...")

        # Floating HUD toast pill (tool / width change feedback #23)
        if self._hud_text:
            fm = painter.fontMetrics()
            tw = fm.horizontalAdvance(self._hud_text) + 26
            th = fm.height() + 12
            hx = max(8.0, (self.width() - tw) * 0.5)
            hy = max(12.0, self.height() - th - 24.0)
            painter.setPen(QPen(QColor(255, 255, 255, 95), 1.1))
            painter.setBrush(QColor(15, 23, 42, 215))
            painter.drawRoundedRect(QRectF(hx, hy, float(tw), float(th)), th * 0.5, th * 0.5)
            painter.setPen(QColor("#f8fafc"))
            painter.drawText(QRectF(hx, hy, float(tw), float(th)), Qt.AlignmentFlag.AlignCenter, self._hud_text)

        painter.end()

    def wheelEvent(self, event: QWheelEvent) -> None:
        delta = event.angleDelta().y()
        if delta == 0:
            event.ignore()
            return
        mods = event.modifiers()
        if mods & Qt.KeyboardModifier.ControlModifier:
            factor = 1.15 if delta > 0 else (1.0 / 1.15)
            vp_pos = self.mapTo(self.editor.scroll_area.viewport(), event.position().toPoint())
            self.set_zoom(self.zoom * factor, anchor_viewport=QPointF(vp_pos))
            event.accept()
            return
        if mods & Qt.KeyboardModifier.ShiftModifier:
            hbar = self.editor.scroll_area.horizontalScrollBar()
            hbar.setValue(hbar.value() - delta)
            event.accept()
            return
        # Normal wheel scrolls vertically (essential for tall scroll captures)
        event.ignore()

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if self._split_compare_enabled and event.button() == Qt.MouseButton.LeftButton and not self.space_held:
            self._dragging_split = True
            self._split_ratio = max(0.02, min(0.98, event.position().x() / float(max(1, self.width()))))
            self.setCursor(Qt.CursorShape.SplitHCursor)
            self.update()
            event.accept()
            return
        if event.button() == Qt.MouseButton.MiddleButton or (
            event.button() == Qt.MouseButton.LeftButton and self.space_held
        ):
            self._panning = True
            self._pan_last_global = event.globalPosition()
            self.setCursor(Qt.CursorShape.ClosedHandCursor)
            event.accept()
            return

        if event.button() != Qt.MouseButton.LeftButton:
            return

        pos_f = event.position()
        pt = pos_f.toPoint()
        rx, ry = self._to_rendered_pt(pt)

        if self.editor.active_tool == "select":
            # Check resize handles on currently selected annotation first
            sel_idx = self.editor.selected_item_idx
            if sel_idx is not None and 0 <= sel_idx < len(self.editor.doc.items):
                sel_item = self.editor.doc.items[sel_idx]
                hname = self._hit_handle(sel_item, pos_f)
                if hname is not None:
                    self.resizing_item_idx = sel_idx
                    self.resizing_handle = hname
                    self.resize_preview_coords = (sel_item.x0, sel_item.y0, sel_item.x1, sel_item.y1)
                    self.update()
                    return

            hit = self.editor.doc.hit_test(rx, ry)
            self.editor.set_selected_item(hit)
            if hit is not None:
                self.moving_item_idx = hit
                self.move_start_base = self.editor.doc.rendered_to_base_pt(rx, ry)
                self.move_delta_base = (0, 0)
            self.update()
            return

        if self.editor.active_tool == "crop":
            bx, by = self.editor.doc.rendered_to_base_pt(rx, ry)
            mode = self._hit_crop_handle(pos_f)
            self._crop_drag_mode = mode
            self._crop_drag_anchor = (bx, by)
            if mode == "new" or self.crop_rect_base is None:
                self.crop_rect_base = [bx, by, bx, by]
                self._crop_drag_orig = [bx, by, bx, by]
            else:
                self._crop_drag_orig = list(self.crop_rect_base)
            self.update()
            return

        if self.editor.active_tool == "eyedropper":
            bx, by = self.editor.doc.rendered_to_base_pt(rx, ry)
            self.editor.pick_color_at((bx, by))
            return

        if self.editor.active_tool == "color_pop_pick":
            bx, by = self.editor.doc.rendered_to_base_pt(rx, ry)
            self.editor.pick_color_pop_at((bx, by))
            return

        if self.editor.active_tool == "color_key":
            bx, by = self.editor.doc.rendered_to_base_pt(rx, ry)
            self.editor.apply_color_key_at((bx, by))
            return

        if self.editor.active_tool == "wb_pick":
            bx, by = self.editor.doc.rendered_to_base_pt(rx, ry)
            self.editor.pick_wb_gray_at((bx, by))
            return

        if self.editor.active_tool == "text":
            bx, by = self.editor.doc.rendered_to_base_pt(rx, ry)
            self.editor.apply_text_at((bx, by))
            return

        if self.editor.active_tool == "perspective" and self._persp_points:
            for idx_h, p in enumerate(self._persp_points):
                wp = self._base_to_widget_pt(int(round(p[0])), int(round(p[1])))
                if (wp.x() - pt.x()) ** 2 + (wp.y() - pt.y()) ** 2 <= 16.0 ** 2:
                    self._persp_drag_idx = idx_h
                    self.update()
                    return
            return

        if self.editor.active_tool == "clone":
            self.editor.set_selected_item(None)
            bx, by = self.editor.doc.rendered_to_base_pt(rx, ry)
            if event.modifiers() & Qt.KeyboardModifier.AltModifier:
                self._clone_source_base = (bx, by)
                self.editor._toast(f"クローン元を設定しました ({bx}, {by}) — ドラッグでコピー")
                self.update()
                return
            if self._clone_source_base is None:
                self.editor._toast("先に Alt + クリック でコピー元を指定してください")
                return
            self._freehand_points = [(bx, by)]
            self.update()
            return

        if self.editor.active_tool in ("pen", "highlighter") and (event.modifiers() & Qt.KeyboardModifier.AltModifier):
            # Quick eyedropper while holding Alt in pen/highlighter mode (#3)
            bx, by = self.editor.doc.rendered_to_base_pt(rx, ry)
            self.editor.pick_color_at((bx, by), quiet_pen_mode=True)
            return

        if self.editor.active_tool in ("pen", "highlighter", "mosaic_brush", "eraser", "ai_mask", "retouch_brush"):
            if self.editor.selected_item_idx is not None:
                self.editor.set_selected_item(None)
            # Pause deferred PIL flush while actively drawing next stroke
            if self.editor.active_tool == "pen" and hasattr(self.editor, "_pen_post_timer"):
                self.editor._pen_post_timer.stop()
            bxf, byf = self._to_base_pt_f(pos_f)
            bx, by = int(round(bxf)), int(round(byf))
            self._freehand_points = [(bx, by)]
            self._freehand_points_f = [(bxf, byf)]
            self._smooth_pos = (bxf, byf)
            self._update_dirty_points([pos_f], self._pen_max_widget_radius())
            return

        self.editor.set_selected_item(None)
        self.drag_start = pt
        self.drag_end = pt
        self.update()

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        prev_hover = self._hover_pos
        self._hover_pos = event.position().toPoint()
        if self._dragging_split and self._split_compare_enabled:
            self._split_ratio = max(0.02, min(0.98, event.position().x() / float(max(1, self.width()))))
            self.update()
            event.accept()
            return
        if self.editor.active_tool == "perspective" and self._persp_drag_idx is not None and self._persp_points:
            rx, ry = self._to_rendered_pt(self._hover_pos)
            bx, by = self.editor.doc.rendered_to_base_pt(rx, ry)
            base = self.editor.doc.active_base_image
            self._persp_points[self._persp_drag_idx] = [
                float(max(0, min(base.width - 1, bx))),
                float(max(0, min(base.height - 1, by))),
            ]
            self.update()
            event.accept()
            return
        if self.editor.active_tool in ("eyedropper", "color_pop_pick", "color_key", "wb_pick", "clone", "retouch_brush") and not self._panning:
            self.update()
        elif (
            self.editor.active_tool in ("pen", "highlighter", "mosaic_brush", "eraser")
            and not self._freehand_points_f
            and not self._panning
        ):
            dirty_pts = [event.position()]
            if prev_hover is not None:
                dirty_pts.append(QPointF(float(prev_hover.x()), float(prev_hover.y())))
            self._update_dirty_points(dirty_pts, self._pen_max_widget_radius())
        if self._panning and self._pan_last_global is not None:
            delta = event.globalPosition() - self._pan_last_global
            self._pan_last_global = event.globalPosition()
            hbar = self.editor.scroll_area.horizontalScrollBar()
            vbar = self.editor.scroll_area.verticalScrollBar()
            hbar.setValue(int(hbar.value() - delta.x()))
            vbar.setValue(int(vbar.value() - delta.y()))
            event.accept()
            return

        if self._crop_drag_mode is not None and self._crop_drag_anchor is not None and self._crop_drag_orig is not None:
            rx, ry = self._to_rendered_pt(event.position().toPoint())
            bx, by = self.editor.doc.rendered_to_base_pt(rx, ry)
            max_w, max_h = self.editor.doc.active_base_image.size
            ox0, oy0, ox1, oy1 = self._crop_drag_orig
            m = self._crop_drag_mode
            if m == "new":
                nx0, ny0, nx1, ny1 = min(ox0, bx), min(oy0, by), max(ox0, bx), max(oy0, by)
                self.crop_rect_base = self._apply_crop_aspect(nx0, ny0, nx1, ny1, "br", max_w, max_h)
            elif m == "move":
                dx = bx - self._crop_drag_anchor[0]
                dy = by - self._crop_drag_anchor[1]
                w_cur, h_cur = ox1 - ox0, oy1 - oy0
                nx0 = max(0, min(max_w - w_cur, ox0 + dx))
                ny0 = max(0, min(max_h - h_cur, oy0 + dy))
                self.crop_rect_base = [nx0, ny0, nx0 + w_cur, ny0 + h_cur]
            else:
                nx0, ny0, nx1, ny1 = ox0, oy0, ox1, oy1
                if "l" in m:
                    nx0 = max(0, min(ox1 - 8, bx))
                if "r" in m:
                    nx1 = min(max_w, max(ox0 + 8, bx))
                if "t" in m:
                    ny0 = max(0, min(oy1 - 8, by))
                if "b" in m:
                    ny1 = min(max_h, max(oy0 + 8, by))
                self.crop_rect_base = self._apply_crop_aspect(nx0, ny0, nx1, ny1, m, max_w, max_h)
            self.update()
            return

        if self.resizing_item_idx is not None and self.resizing_handle is not None:
            rx, ry = self._to_rendered_pt(event.position().toPoint())
            bx, by = self.editor.doc.rendered_to_base_pt(rx, ry)
            item = self.editor.doc.items[self.resizing_item_idx]
            x0, y0, x1, y1 = item.x0, item.y0, item.x1, item.y1
            h = self.resizing_handle
            if h == "p0":
                x0, y0 = bx, by
            elif h == "p1":
                x1, y1 = bx, by
            else:
                b = item.bounds()
                lx0, ly0, lx1, ly1 = b.x, b.y, b.right, b.bottom
                if h == "tl":
                    lx0, ly0 = bx, by
                elif h == "tr":
                    lx1, ly0 = bx, by
                elif h == "bl":
                    lx0, ly1 = bx, by
                elif h == "br":
                    lx1, ly1 = bx, by
                x0, y0, x1, y1 = min(lx0, lx1), min(ly0, ly1), max(lx0, lx1), max(ly0, ly1)
            self.resize_preview_coords = (x0, y0, x1, y1)
            self.update()
            return

        if self.moving_item_idx is not None and self.move_start_base is not None:
            rx, ry = self._to_rendered_pt(event.position().toPoint())
            bx, by = self.editor.doc.rendered_to_base_pt(rx, ry)
            dx = bx - self.move_start_base[0]
            dy = by - self.move_start_base[1]
            dx, dy, guides = self._compute_smart_align(self.moving_item_idx, dx, dy)
            self.move_delta_base = (dx, dy)
            self._align_guides = guides
            self.update()
            return

        if self._freehand_points:
            shift_held = bool(event.modifiers() & Qt.KeyboardModifier.ShiftModifier)
            if self.editor.active_tool in ("pen", "highlighter") and shift_held:
                # Shift-constrained straight line (snaps to 45-deg increments when close) (#13)
                bxf, byf = self._to_base_pt_f(event.position())
                x0f, y0f = self._freehand_points_f[0]
                dx, dy = bxf - x0f, byf - y0f
                dist = math.hypot(dx, dy)
                if dist >= 1.0:
                    ang = math.atan2(dy, dx)
                    snap_ang = round(ang / (math.pi / 4.0)) * (math.pi / 4.0)
                    if abs(ang - snap_ang) <= math.radians(10.0):
                        bxf = x0f + math.cos(snap_ang) * dist
                        byf = y0f + math.sin(snap_ang) * dist
                self._freehand_points_f = [(x0f, y0f), (bxf, byf)]
                self._freehand_points = [(int(round(x0f)), int(round(y0f))), (int(round(bxf)), int(round(byf)))]
                self._smooth_pos = (bxf, byf)
                self.update()
                return
            if self.editor.active_tool == "pen":
                bxf, byf = self._to_base_pt_f(event.position())
                smooth_pct = max(0, min(100, int(getattr(self.editor, "pen_smoothing", 45))))
                if smooth_pct > 0 and self._smooth_pos is not None:
                    # Velocity-adaptive smoothing: steady on slow fine strokes, responsive on fast sweeps
                    dist_raw = math.hypot(bxf - self._smooth_pos[0], byf - self._smooth_pos[1])
                    base_alpha = max(0.16, 1.0 - (smooth_pct / 100.0) * 0.80)
                    speed_boost = min(0.45, dist_raw * 0.018)
                    alpha = min(0.95, base_alpha + speed_boost)
                    sx = self._smooth_pos[0] + (bxf - self._smooth_pos[0]) * alpha
                    sy = self._smooth_pos[1] + (byf - self._smooth_pos[1]) * alpha
                    self._smooth_pos = (sx, sy)
                else:
                    sx, sy = bxf, byf
                    self._smooth_pos = (sx, sy)
                lxf, lyf = self._freehand_points_f[-1]
                min_step = max(0.75, 1.15 / max(0.25, self.zoom))
                if math.hypot(sx - lxf, sy - lyf) >= min_step:
                    self._freehand_points_f.append((sx, sy))
                    self._freehand_points.append((int(round(sx)), int(round(sy))))
                    recent = [self._base_to_widget_pt(px, py) for px, py in self._freehand_points_f[-3:]]
                    self._update_dirty_points(recent, self._pen_max_widget_radius())
                return
            rx, ry = self._to_rendered_pt(event.position().toPoint())
            bx, by = self.editor.doc.rendered_to_base_pt(rx, ry)
            lx, ly = self._freehand_points[-1]
            if abs(bx - lx) >= 2 or abs(by - ly) >= 2:
                self._freehand_points.append((bx, by))
                self._freehand_points_f.append((float(bx), float(by)))
                recent = [self._base_to_widget_pt(px, py) for px, py in self._freehand_points_f[-3:]]
                self._update_dirty_points(recent, self._pen_max_widget_radius())
            return

        if self.drag_start is not None:
            raw_end = event.position().toPoint()
            if event.modifiers() & Qt.KeyboardModifier.ShiftModifier:
                self.drag_end = self._constrain_drag_end(self.drag_start, raw_end, self.editor.active_tool)
            else:
                self.drag_end = raw_end
            self.update()
            return

        # Idle hover cursor feedback (#18)
        if not self.space_held:
            self._update_hover_cursor(event.position())

    def _update_hover_cursor(self, pos_f: QPointF) -> None:
        tool = self.editor.active_tool
        cursor_map = {
            "tl": Qt.CursorShape.SizeFDiagCursor,
            "br": Qt.CursorShape.SizeFDiagCursor,
            "tr": Qt.CursorShape.SizeBDiagCursor,
            "bl": Qt.CursorShape.SizeBDiagCursor,
            "t": Qt.CursorShape.SizeVerCursor,
            "b": Qt.CursorShape.SizeVerCursor,
            "l": Qt.CursorShape.SizeHorCursor,
            "r": Qt.CursorShape.SizeHorCursor,
            "p0": Qt.CursorShape.SizeAllCursor,
            "p1": Qt.CursorShape.SizeAllCursor,
            "move": Qt.CursorShape.SizeAllCursor,
        }
        if tool == "crop":
            mode = self._hit_crop_handle(pos_f)
            self.setCursor(cursor_map.get(mode or "", Qt.CursorShape.CrossCursor))
            return
        if tool == "select":
            sel_idx = self.editor.selected_item_idx
            if sel_idx is not None and 0 <= sel_idx < len(self.editor.doc.items):
                hname = self._hit_handle(self.editor.doc.items[sel_idx], pos_f)
                if hname is not None:
                    self.setCursor(cursor_map.get(hname, Qt.CursorShape.SizeAllCursor))
                    return
            rx, ry = self._to_rendered_pt(pos_f.toPoint())
            if self.editor.doc.hit_test(rx, ry) is not None:
                self.setCursor(Qt.CursorShape.SizeAllCursor)
            else:
                self.setCursor(Qt.CursorShape.ArrowCursor)
            return
        if tool in ("pen", "highlighter", "mosaic_brush", "eraser"):
            self.setCursor(Qt.CursorShape.BlankCursor)
            return
        self.setCursor(Qt.CursorShape.CrossCursor)

    @staticmethod
    def _constrain_drag_end(start: QPoint, end: QPoint, tool: str) -> QPoint:
        """Apply Shift-key geometric constraints: 45-deg snap for arrows, 1:1 square/circle for shapes (#13)."""
        dx = end.x() - start.x()
        dy = end.y() - start.y()
        if tool == "arrow":
            dist = math.hypot(dx, dy)
            if dist < 1.0:
                return end
            ang = round(math.atan2(dy, dx) / (math.pi / 4.0)) * (math.pi / 4.0)
            return QPoint(int(round(start.x() + math.cos(ang) * dist)), int(round(start.y() + math.sin(ang) * dist)))
        side = max(abs(dx), abs(dy))
        sx = side if dx >= 0 else -side
        sy = side if dy >= 0 else -side
        return QPoint(start.x() + sx, start.y() + sy)

    def _compute_smart_align(self, item_idx: int, dx: int, dy: int, snap_px: int = 6) -> tuple[int, int, list[tuple[str, int]]]:
        """Snap moved item to canvas centerlines and sibling annotation edges (#21)."""
        item = self.editor.doc.items[item_idx]
        b = item.bounds()
        nx0, ny0 = b.x + dx, b.y + dy
        nx1, ny1 = nx0 + b.w, ny0 + b.h
        ncx, ncy = nx0 + b.w // 2, ny0 + b.h // 2

        bw, bh = self.editor.doc.active_base_image.size
        v_targets = [bw // 2]
        h_targets = [bh // 2]
        for idx, other in enumerate(self.editor.doc.items):
            if idx == item_idx:
                continue
            ob = other.bounds()
            v_targets.extend([ob.x, ob.right, ob.x + ob.w // 2])
            h_targets.extend([ob.y, ob.bottom, ob.y + ob.h // 2])

        guides: list[tuple[str, int]] = []
        best_vx = None
        for edge in (ncx, nx0, nx1):
            for t in v_targets:
                diff = t - edge
                if abs(diff) <= snap_px and (best_vx is None or abs(diff) < abs(best_vx[0])):
                    best_vx = (diff, t)
        if best_vx is not None:
            dx += best_vx[0]
            guides.append(("v", best_vx[1]))

        best_hy = None
        for edge in (ncy, ny0, ny1):
            for t in h_targets:
                diff = t - edge
                if abs(diff) <= snap_px and (best_hy is None or abs(diff) < abs(best_hy[0])):
                    best_hy = (diff, t)
        if best_hy is not None:
            dy += best_hy[0]
            guides.append(("h", best_hy[1]))

        return dx, dy, guides

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        self._align_guides = []
        if self._dragging_split:
            self._dragging_split = False
            self.setCursor(Qt.CursorShape.ArrowCursor)
            event.accept()
            return

        if self._panning:
            self._panning = False
            self._pan_last_global = None
            self.setCursor(Qt.CursorShape.OpenHandCursor if self.space_held else Qt.CursorShape.ArrowCursor)
            event.accept()
            return

        if self._crop_drag_mode is not None:
            self._crop_drag_mode = None
            self._crop_drag_anchor = None
            self._crop_drag_orig = None
            if self.crop_rect_base is not None:
                x0, y0, x1, y1 = self.crop_rect_base
                if abs(x1 - x0) < 8 or abs(y1 - y0) < 8:
                    self.start_crop_mode()
            self.update()
            return

        if self.resizing_item_idx is not None:
            idx = self.resizing_item_idx
            coords = self.resize_preview_coords
            self.resizing_item_idx = None
            self.resizing_handle = None
            self.resize_preview_coords = None
            if coords is not None:
                self.editor.resize_annotation(idx, *coords)
            else:
                self.update()
            return

        if self.moving_item_idx is not None:
            idx = self.moving_item_idx
            dx, dy = self.move_delta_base
            self.moving_item_idx = None
            self.move_start_base = None
            self.move_delta_base = (0, 0)
            if dx != 0 or dy != 0:
                self.editor.move_annotation(idx, dx, dy)
            else:
                self.update()
            return

        if self._persp_drag_idx is not None:
            self._persp_drag_idx = None
            self.update()
            return

        if self._freehand_points:
            pts = list(self._freehand_points)
            pts_f = list(self._freehand_points_f)
            if (
                self.editor.active_tool == "pen"
                and len(pts_f) >= 3
                and not (event.modifiers() & Qt.KeyboardModifier.ShiftModifier)
            ):
                bxf, byf = self._to_base_pt_f(event.position())
                lxf, lyf = pts_f[-1]
                if math.hypot(bxf - lxf, byf - lyf) >= 1.5:
                    ex = (lxf + bxf) * 0.5
                    ey = (lyf + byf) * 0.5
                    pts_f.append((ex, ey))
                    pts.append((int(round(ex)), int(round(ey))))
            self._freehand_points.clear()
            self._freehand_points_f.clear()
            self._smooth_pos = None
            if self.editor.active_tool == "ai_mask":
                bw = max(16, self.editor.stroke_width * 5)
                self._ai_mask_strokes.append((pts, bw))
                self.update()
                return
            if self.editor.active_tool == "clone":
                self.update()
                if self._clone_source_base is not None:
                    self.editor.commit_clone_stroke(pts, self._clone_source_base)
                return
            if self.editor.active_tool == "retouch_brush":
                self.update()
                self.editor.commit_retouch_stroke(pts)
                return
            if self.editor.active_tool == "eraser":
                self.update()
                self.editor.commit_eraser_stroke(pts)
                return
            self.editor.commit_freehand_action(pts, pts_f=pts_f)
            return

        if event.button() != Qt.MouseButton.LeftButton or self.drag_start is None:
            return
        end_pt = event.position().toPoint()
        if event.modifiers() & Qt.KeyboardModifier.ShiftModifier:
            end_pt = self._constrain_drag_end(self.drag_start, end_pt, self.editor.active_tool)
        r0 = self._to_rendered_pt(self.drag_start)
        r1 = self._to_rendered_pt(end_pt)
        b0 = self.editor.doc.rendered_to_base_pt(*r0)
        b1 = self.editor.doc.rendered_to_base_pt(*r1)
        self.drag_start = None
        self.drag_end = None
        self.update()
        self.editor.commit_drag_action(b0, b1)

    @staticmethod
    def _build_smooth_path(wpts: list[QPointF]) -> QPainterPath:
        """Build a quadratic-Bezier smoothed QPainterPath from widget-space points."""
        path = QPainterPath()
        if not wpts:
            return path
        path.moveTo(wpts[0])
        if len(wpts) == 2:
            path.lineTo(wpts[1])
            return path
        for i in range(1, len(wpts) - 1):
            mid = QPointF(
                (wpts[i].x() + wpts[i + 1].x()) * 0.5,
                (wpts[i].y() + wpts[i + 1].y()) * 0.5,
            )
            path.quadTo(wpts[i], mid)
        path.lineTo(wpts[-1])
        return path

    def leaveEvent(self, event) -> None:
        self._hover_pos = None
        if self.editor.active_tool in ("eyedropper", "color_pop_pick", "color_key", "wb_pick", "clone", "retouch_brush", "pen", "highlighter", "mosaic_brush", "eraser"):
            self.update()
        super().leaveEvent(event)

    def mouseDoubleClickEvent(self, event: QMouseEvent) -> None:
        if event.button() != Qt.MouseButton.LeftButton:
            return
        if self.editor.active_tool == "crop" and self.crop_rect_base is not None:
            self.editor.apply_interactive_crop()
            return
        rx, ry = self._to_rendered_pt(event.position().toPoint())
        hit = self.editor.doc.hit_test(rx, ry)
        if hit is not None:
            item = self.editor.doc.items[hit]
            if item.kind in ("text", "rect_text", "callout"):
                self.editor.edit_annotation_text(hit)


