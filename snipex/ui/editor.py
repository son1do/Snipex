from __future__ import annotations

import math
import os
import tempfile
import time
import webbrowser
from pathlib import Path

from PIL import Image
import shiboken6
from PySide6.QtCore import (
    QMimeData,
    QObject,
    QPoint,
    QPointF,
    QRect,
    QRectF,
    QSize,
    Qt,
    QThread,
    QTimer,
    QUrl,
    Signal,
)
from PySide6.QtGui import (
    QColor,
    QDragEnterEvent,
    QDropEvent,
    QIcon,
    QKeyEvent,
    QKeySequence,
    QMouseEvent,
    QPainter,
    QPen,
    QPixmap,
    QShortcut,
    QWheelEvent,
)
from PySide6.QtWidgets import (
    QAbstractSpinBox,
    QApplication,
    QCheckBox,
    QColorDialog,
    QComboBox,
    QDialog,
    QFileDialog,
    QFrame,
    QGraphicsDropShadowEffect,
    QGridLayout,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QLineEdit,
    QMainWindow,
    QMenu,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QScrollArea,
    QSlider,
    QSpinBox,
    QStatusBar,
    QTabWidget,
    QTextEdit,
    QToolBar,
    QVBoxLayout,
    QWidget,
)

from ..annotations import AnnotationDocument, AnnotationItem, load_pil_font
from ..config import ConfigManager
from ..export_manager import compress_and_resize, save_image_auto
from ..image_effects import GRADIENT_PRESETS, extract_dominant_colors
from ..ocr_engine import (
    OcrResult,
    extract_table_rows,
    run_ocr,
    table_to_csv,
    table_to_markdown,
)
from ..privacy_redact import detect_sensitive_boxes
from ..qr_decoder import decode_qr_codes
from ..win32_utils import Rect
from .icons import svg_icon
from .theme import enable_clear_window, pil_to_qpixmap
from .widgets import (
    CollapsibleSection,
    DropZoneOverlay,
    FramelessResizeHelper,
    GlassTitleBar,
    GlassToast,
    attach_slider_value_bubble,
    handle_frameless_resize_native_event,
)

# Backward-compatible alias used by tests
_load_pil_font = load_pil_font


class _OcrWorker(QObject):
    finished = Signal(object, str)  # (OcrResult, task_kind: "dialog" | "redact")

    def __init__(self, image: Image.Image, lang_tag: str | None, task_kind: str) -> None:
        super().__init__()
        self.image = image.copy()
        self.lang_tag = lang_tag
        self.task_kind = task_kind

    def run(self) -> None:
        res = run_ocr(self.image, lang_tag=self.lang_tag)
        self.finished.emit(res, self.task_kind)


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
        self.zoom = 1.0

        self.drag_start: QPoint | None = None
        self.drag_end: QPoint | None = None
        self._freehand_points: list[tuple[int, int]] = []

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

        self.setMouseTracking(True)
        self._update_size()

    def set_image(self, img: Image.Image) -> None:
        self.pixmap = pil_to_qpixmap(img)
        self._update_size()
        self.update()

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
        self._update_size()

        if anchor_viewport is not None and content_x is not None and content_y is not None:
            hbar.setValue(int(round(content_x * new_zoom - anchor_viewport.x())))
            vbar.setValue(int(round(content_y * new_zoom - anchor_viewport.y())))

        self.update()
        self.editor._update_status()

    def fit_to_viewport(self) -> None:
        vp = self.editor.scroll_area.viewport().size()
        if self.pixmap.width() <= 0 or self.pixmap.height() <= 0:
            return
        zx = (vp.width() - 36) / float(self.pixmap.width())
        zy = (vp.height() - 36) / float(self.pixmap.height())
        self.set_zoom(min(1.0, max(0.15, min(zx, zy))))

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

    def paintEvent(self, _event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.drawPixmap(self.rect(), self.pixmap)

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

        # Live preview while dragging a new annotation
        if self._freehand_points and self.editor.active_tool in ("pen", "highlighter", "mosaic_brush"):
            tool = self.editor.active_tool
            if tool == "mosaic_brush":
                color = QColor(56, 189, 248, 130)
                pen_w = max(12.0, self.editor.stroke_width * 4.5 * self.zoom)
            elif tool == "highlighter":
                color = QColor(self.editor.stroke_color)
                color.setAlpha(105)
                pen_w = max(8.0, self.editor.stroke_width * 3.5 * self.zoom)
            else:
                color = QColor(self.editor.stroke_color)
                pen_w = max(1.5, self.editor.stroke_width * self.zoom)
            pen = QPen(color, pen_w, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin)
            painter.setPen(pen)
            painter.setBrush(Qt.BrushStyle.NoBrush)
            wpts = [self._base_to_widget_pt(px, py) for px, py in self._freehand_points]
            for i in range(1, len(wpts)):
                painter.drawLine(wpts[i - 1], wpts[i])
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
            elif tool == "ellipse":
                painter.drawEllipse(QRect(self.drag_start, self.drag_end).normalized())
            elif tool == "callout":
                painter.drawRoundedRect(QRect(self.drag_start, self.drag_end).normalized(), 8, 8)
            else:
                rect = QRect(self.drag_start, self.drag_end).normalized()
                painter.drawRect(rect)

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

        if self.editor.active_tool == "text":
            bx, by = self.editor.doc.rendered_to_base_pt(rx, ry)
            self.editor.apply_text_at((bx, by))
            return

        if self.editor.active_tool in ("pen", "highlighter", "mosaic_brush"):
            self.editor.set_selected_item(None)
            bx, by = self.editor.doc.rendered_to_base_pt(rx, ry)
            self._freehand_points = [(bx, by)]
            self.update()
            return

        self.editor.set_selected_item(None)
        self.drag_start = pt
        self.drag_end = pt
        self.update()

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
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
            self.move_delta_base = (bx - self.move_start_base[0], by - self.move_start_base[1])
            self.update()
            return

        if self._freehand_points:
            rx, ry = self._to_rendered_pt(event.position().toPoint())
            bx, by = self.editor.doc.rendered_to_base_pt(rx, ry)
            lx, ly = self._freehand_points[-1]
            if abs(bx - lx) >= 2 or abs(by - ly) >= 2:
                self._freehand_points.append((bx, by))
                self.update()
            return

        if self.drag_start is not None:
            self.drag_end = event.position().toPoint()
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
        self.setCursor(Qt.CursorShape.CrossCursor)

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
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

        if self._freehand_points:
            pts = list(self._freehand_points)
            self._freehand_points.clear()
            self.update()
            self.editor.commit_freehand_action(pts)
            return

        if event.button() != Qt.MouseButton.LeftButton or self.drag_start is None:
            return
        end_pt = event.position().toPoint()
        r0 = self._to_rendered_pt(self.drag_start)
        r1 = self._to_rendered_pt(end_pt)
        b0 = self.editor.doc.rendered_to_base_pt(*r0)
        b1 = self.editor.doc.rendered_to_base_pt(*r1)
        self.drag_start = None
        self.drag_end = None
        self.update()
        self.editor.commit_drag_action(b0, b1)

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


class OcrResultDialog(QDialog):
    def __init__(self, ocr_res: OcrResult, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle(f"OCR 文字起こし結果 ({ocr_res.language or 'Windows OCR'})")
        self.resize(680, 480)

        rows = extract_table_rows(ocr_res)
        md_text = table_to_markdown(rows)
        csv_text = table_to_csv(rows)

        layout = QVBoxLayout(self)
        tabs = QTabWidget()

        self.plain_edit = QPlainTextEdit(ocr_res.full_text)
        self.md_edit = QPlainTextEdit(md_text)
        self.csv_edit = QPlainTextEdit(csv_text)

        tabs.addTab(self.plain_edit, "テキスト")
        tabs.addTab(self.md_edit, "Markdown テーブル")
        tabs.addTab(self.csv_edit, "CSV")
        layout.addWidget(tabs)

        btn_row = QHBoxLayout()
        btn_copy_plain = QPushButton("テキストをコピー")
        btn_copy_plain.setIcon(svg_icon("copy"))
        btn_copy_plain.setObjectName("primaryBtn")
        btn_copy_plain.clicked.connect(
            lambda: self._copy_inline(btn_copy_plain, "テキストをコピー", self.plain_edit.toPlainText())
        )

        btn_copy_md = QPushButton("Markdown表をコピー")
        btn_copy_md.setIcon(svg_icon("copy"))
        btn_copy_md.clicked.connect(
            lambda: self._copy_inline(btn_copy_md, "Markdown表をコピー", self.md_edit.toPlainText())
        )

        btn_copy_csv = QPushButton("CSVをコピー")
        btn_copy_csv.setIcon(svg_icon("copy"))
        btn_copy_csv.clicked.connect(
            lambda: self._copy_inline(btn_copy_csv, "CSVをコピー", self.csv_edit.toPlainText())
        )

        btn_close = QPushButton("閉じる")
        btn_close.clicked.connect(self.accept)

        btn_row.addWidget(btn_copy_plain)
        btn_row.addWidget(btn_copy_md)
        btn_row.addWidget(btn_copy_csv)
        btn_row.addStretch()
        btn_row.addWidget(btn_close)
        layout.addLayout(btn_row)
        enable_clear_window(self, mode="acrylic")

    def _copy_inline(self, button: QPushButton, original_label: str, text: str) -> None:
        QApplication.clipboard().setText(text)
        button.setText("✓ コピー済み")

        def _restore() -> None:
            if shiboken6.isValid(button):
                button.setText(original_label)

        QTimer.singleShot(1500, self, _restore)


class EditorWindow(QMainWindow):
    def __init__(
        self,
        image: Image.Image,
        config: ConfigManager,
        app_name: str = "Desktop",
        parent: QWidget | None = None,
        on_new_capture=None,
        on_open_settings=None,
        on_open_history=None,
    ) -> None:
        super().__init__(parent)
        self.setWindowFlags(self.windowFlags() | Qt.WindowType.FramelessWindowHint)
        self.setAcceptDrops(True)

        self.config = config
        self.app_name = app_name
        self._on_new_capture = on_new_capture
        self._on_open_settings = on_open_settings
        self._on_open_history = on_open_history
        self.doc = AnnotationDocument(image)
        self._rendered_image: Image.Image = self.doc.render()
        self.selected_item_idx: int | None = None
        self._dirty_since_export = False

        self.active_tool = "arrow"
        self.stroke_color = str(config.get("editor_default_color", "#FF3B30"))
        self.stroke_width = int(config.get("editor_default_width", 4))
        self.font_size = int(config.get("editor_default_font_size", 20))
        self.font_bold = True
        self.text_outline = bool(config.get("editor_text_outline", True))
        self.redact_intensity = int(config.get("editor_default_intensity", 12))
        self.brush_mode = "mosaic"
        self.callout_tail_dir = "bl"
        self.crop_aspect_ratio: float | None = None
        self.crop_guide_mode = "thirds"
        self._last_saved_path: Path | None = None
        self._comparing_original = False

        self._ocr_thread: QThread | None = None
        self._ocr_worker: _OcrWorker | None = None
        self._ocr_pulse_timer = QTimer(self)
        self._ocr_pulse_timer.setInterval(350)
        self._ocr_pulse_timer.timeout.connect(self._tick_ocr_pulse)
        self._ocr_pulse_step = 0
        self._ocr_active_kind = ""

        self._est_size_timer = QTimer(self)
        self._est_size_timer.setSingleShot(True)
        self._est_size_timer.setInterval(180)
        self._est_size_timer.timeout.connect(self._update_estimated_size)

        self._palette_timer = QTimer(self)
        self._palette_timer.setSingleShot(True)
        self._palette_timer.setInterval(260)
        self._palette_timer.timeout.connect(self._refresh_dominant_palette)

        self._child_editors: list["EditorWindow"] = []
        self._themed_icon_buttons: list[tuple[QPushButton, str]] = []

        self.setWindowTitle(f"Snipex Editor - {app_name}")
        self.setMinimumSize(760, 520)
        self._restore_window_geometry(image)
        self._build_ui()
        self._drop_overlay = DropZoneOverlay(self, "ここに画像ファイルをドロップして開く")
        self._resize_helper = FramelessResizeHelper(self, edge_thickness=6, corner_size=14)
        self._bind_shortcuts()
        self._update_status()
        enable_clear_window(self, mode="acrylic")
        if bool(self.config.get("editor_auto_fit", False)):
            QTimer.singleShot(0, self.canvas.fit_to_viewport)

    def _restore_window_geometry(self, image: Image.Image) -> None:
        geoms = self.config.get("window_geometries", {})
        saved = geoms.get("editor") if isinstance(geoms, dict) else None
        if isinstance(saved, dict) and all(k in saved for k in ("x", "y", "w", "h")):
            cand = QRect(int(saved["x"]), int(saved["y"]), max(640, int(saved["w"])), max(480, int(saved["h"])))
            on_screen = any(s.availableGeometry().intersects(cand) for s in QApplication.screens())
            if on_screen:
                self.setGeometry(cand)
                return
        self.resize(min(1440, max(1080, image.width + 320)), min(900, max(680, image.height + 170)))

    def _save_window_geometry(self) -> None:
        if self.isMaximized():
            return
        g = self.geometry()
        geoms = dict(self.config.get("window_geometries", {}) or {})
        geoms["editor"] = {"x": g.x(), "y": g.y(), "w": g.width(), "h": g.height()}
        self.config.set("window_geometries", geoms, auto_save=False)
        self.config.set("editor_inspector_open", self.inspector.isVisible(), auto_save=True)

    @property
    def current_image(self) -> Image.Image:
        return self._rendered_image

    def _toast(self, message: str, action_text: str | None = None, on_action=None) -> None:
        GlassToast(self, message, action_text=action_text, on_action=on_action)
        self.statusBar().showMessage(message, 4000)

    def _update_dirty_indicator(self) -> None:
        if not hasattr(self, "title_bar"):
            return
        dirty = self._dirty_since_export and self.doc.is_modified
        prefix = "● " if dirty else ""
        self.title_bar.set_title(f"{prefix}Snipex Editor — {self.app_name}")

    def _refresh_canvas(self, mark_dirty: bool = True) -> None:
        if mark_dirty:
            self._dirty_since_export = True
        self._rendered_image = self.doc.render()
        if self.selected_item_idx is not None and self.selected_item_idx >= len(self.doc.items):
            self.selected_item_idx = None
        self.canvas.set_image(self._rendered_image)
        if hasattr(self, "title_bar") and hasattr(self.title_bar, "sub_lbl"):
            self.title_bar.sub_lbl.setText(f"{self._rendered_image.width}×{self._rendered_image.height}")
        self._update_dirty_indicator()
        self._sync_inspector_controls()
        self._update_status()
        self._schedule_size_estimate()
        if hasattr(self, "_palette_timer"):
            self._palette_timer.start()

    def _sync_inspector_controls(self) -> None:
        self.frame_chk.blockSignals(True)
        self.frame_chk.setChecked(self.doc.frame_enabled)
        self.frame_chk.blockSignals(False)

        s = self.doc.state
        is_blur_bg = s.frame_enabled and s.frame_backdrop == "blur"
        for name, btn in self._swatch_buttons.items():
            btn.setChecked(s.frame_enabled and not is_blur_bg and s.frame_preset == name)
        if hasattr(self, "btn_custom_grad"):
            self.btn_custom_grad.setChecked(s.frame_enabled and not is_blur_bg and s.frame_preset == "Custom")
        if hasattr(self, "btn_blur_bg"):
            self.btn_blur_bg.blockSignals(True)
            self.btn_blur_bg.setChecked(is_blur_bg)
            self.btn_blur_bg.blockSignals(False)
        if hasattr(self, "frame_pad_slider"):
            for sl, lbl, val, prefix in (
                (self.frame_pad_slider, self.frame_pad_lbl, s.frame_padding, "余白"),
                (self.frame_rad_slider, self.frame_rad_lbl, s.frame_radius, "角丸"),
                (self.frame_shd_slider, self.frame_shd_lbl, s.frame_shadow, "影"),
            ):
                sl.blockSignals(True)
                sl.setValue(val)
                sl.blockSignals(False)
                lbl.setText(f"{prefix}: {val}")
        if hasattr(self, "frame_border_chk"):
            self.frame_border_chk.blockSignals(True)
            self.frame_border_chk.setChecked(s.frame_border)
            self.frame_border_chk.blockSignals(False)
        if hasattr(self, "frame_aspect_combo"):
            aidx = self.frame_aspect_combo.findData(s.frame_aspect)
            if aidx >= 0:
                self.frame_aspect_combo.blockSignals(True)
                self.frame_aspect_combo.setCurrentIndex(aidx)
                self.frame_aspect_combo.blockSignals(False)
        if hasattr(self, "btn_auto_enhance"):
            self.btn_auto_enhance.blockSignals(True)
            self.btn_auto_enhance.setChecked(s.auto_enhance)
            self.btn_auto_enhance.blockSignals(False)
            for sl, lbl, fval, prefix in (
                (self.enh_bright_slider, self.enh_bright_lbl, s.brightness, "明るさ"),
                (self.enh_contrast_slider, self.enh_contrast_lbl, s.contrast, "コントラスト"),
                (self.enh_sat_slider, self.enh_sat_lbl, s.saturation, "彩度"),
                (self.enh_sharp_slider, self.enh_sharp_lbl, s.sharpness, "シャープ"),
            ):
                ival = int(round(fval * 100))
                sl.blockSignals(True)
                sl.setValue(ival)
                sl.blockSignals(False)
                lbl.setText(f"{prefix}: {ival}%")
        if hasattr(self, "watermark_chk"):
            self.watermark_chk.blockSignals(True)
            self.watermark_chk.setChecked(self.doc.watermark_enabled)
            self.watermark_chk.blockSignals(False)

        has_sel = self.selected_item_idx is not None and 0 <= self.selected_item_idx < len(self.doc.items)
        self.btn_delete_sel.setEnabled(has_sel)
        self.btn_dup.setEnabled(has_sel)

        if has_sel:
            item = self.doc.items[self.selected_item_idx]
            self.stroke_color = item.color
            self._refresh_color_btn()
            self._sync_width_ui(item.width)
            if hasattr(self, "font_slider"):
                self.font_size = item.font_size
                self.font_slider.blockSignals(True)
                self.font_slider.setValue(item.font_size)
                self.font_slider.blockSignals(False)
                self.font_lbl.setText(f"文字: {item.font_size} px")
            if hasattr(self, "text_outline_chk"):
                self.text_outline = item.outline
                self.text_outline_chk.blockSignals(True)
                self.text_outline_chk.setChecked(item.outline)
                self.text_outline_chk.blockSignals(False)
            self.intensity_slider.blockSignals(True)
            self.intensity_slider.setValue(item.intensity)
            self.intensity_slider.blockSignals(False)
            self.intensity_lbl.setText(f"モザイク/ぼかし強度: {item.intensity}")
            if hasattr(self, "brush_mode_combo") and item.kind == "mosaic_brush":
                bidx = self.brush_mode_combo.findData(item.brush_mode)
                if bidx >= 0:
                    self.brush_mode_combo.blockSignals(True)
                    self.brush_mode_combo.setCurrentIndex(bidx)
                    self.brush_mode_combo.blockSignals(False)
            if hasattr(self, "tail_dir_combo") and item.kind == "callout":
                tidx = self.tail_dir_combo.findData(item.tail_dir)
                if tidx >= 0:
                    self.tail_dir_combo.blockSignals(True)
                    self.tail_dir_combo.setCurrentIndex(tidx)
                    self.tail_dir_combo.blockSignals(False)

    def _build_ui(self) -> None:
        central = QWidget()
        central.setObjectName("glassRoot")
        central.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        root_v = QVBoxLayout(central)
        root_v.setContentsMargins(0, 0, 0, 0)
        root_v.setSpacing(0)

        # Custom frameless clear-glass title bar with quick "New Capture" action
        hdr_extras: list[QWidget] = []
        if self._on_new_capture is not None:
            btn_new_cap = QPushButton("新規撮影")
            btn_new_cap.setIcon(svg_icon("camera", "#ffffff", 14))
            btn_new_cap.setIconSize(QSize(14, 14))
            btn_new_cap.setObjectName("primaryBtn")
            btn_new_cap.setFixedHeight(26)
            btn_new_cap.setToolTip("新しい範囲を撮影 (Ctrl+N)")
            btn_new_cap.setStyleSheet("QPushButton { padding: 2px 10px; font-size: 12px; border-radius: 7px; }")
            btn_new_cap.clicked.connect(lambda: self._request_new_capture("normal"))

            btn_cap_menu = QPushButton("▾")
            btn_cap_menu.setFixedSize(24, 26)
            btn_cap_menu.setToolTip("撮影モードを選択（再撮影・3秒後・スクロール・録画）")
            btn_cap_menu.setStyleSheet("QPushButton { padding: 0; font-size: 11px; border-radius: 7px; }")
            cap_menu = QMenu(btn_cap_menu)
            cap_menu.addAction("範囲 / UI要素キャプチャ (Ctrl+N)", lambda: self._request_new_capture("normal"))
            cap_menu.addAction("前回と同じ範囲を再撮影", lambda: self._request_new_capture("repeat"))
            cap_menu.addAction("3秒後に撮影", lambda: self._request_new_capture("delay3"))
            cap_menu.addAction("スクロールキャプチャ", lambda: self._request_new_capture("scroll"))
            cap_menu.addAction("短尺画面録画 (MP4 / WebP / GIF)", lambda: self._request_new_capture("record"))
            btn_cap_menu.setMenu(cap_menu)

            hdr_extras.extend([btn_new_cap, btn_cap_menu])

        if self._on_open_history is not None:
            btn_hist_hdr = QPushButton("")
            btn_hist_hdr.setIcon(svg_icon("history", None, 15))
            btn_hist_hdr.setIconSize(QSize(15, 15))
            btn_hist_hdr.setFixedSize(28, 26)
            btn_hist_hdr.setToolTip("撮影履歴を開く (Ctrl+H)")
            btn_hist_hdr.clicked.connect(self.open_history)
            self._themed_icon_buttons.append((btn_hist_hdr, "history"))
            hdr_extras.append(btn_hist_hdr)

        btn_settings_hdr = QPushButton("")
        btn_settings_hdr.setIcon(svg_icon("settings", None, 15))
        btn_settings_hdr.setIconSize(QSize(15, 15))
        btn_settings_hdr.setFixedSize(28, 26)
        btn_settings_hdr.setToolTip("Snipex 設定 (Ctrl+,)")
        btn_settings_hdr.clicked.connect(self.open_settings)
        self._themed_icon_buttons.append((btn_settings_hdr, "settings"))
        hdr_extras.append(btn_settings_hdr)

        self.title_bar = GlassTitleBar(
            self,
            title=f"Snipex Editor — {self.app_name}",
            subtitle=f"{self.doc.base_image.width}×{self.doc.base_image.height}",
            allow_maximize=True,
            extra_widgets=hdr_extras,
        )
        root_v.addWidget(self.title_bar)

        # Top drawing toolbar (QFrame + QHBoxLayout so all buttons stay expanded with no '...' overflow)
        tb = QFrame()
        tb.setObjectName("editorToolbar")
        tb_lay = QHBoxLayout(tb)
        tb_lay.setContentsMargins(6, 5, 6, 5)
        tb_lay.setSpacing(3)
        icon_sz = QSize(14, 14)

        def _sep() -> QFrame:
            line = QFrame()
            line.setFixedSize(1, 20)
            line.setStyleSheet("background-color: rgba(148, 163, 184, 70); border: none;")
            return line

        self._tool_buttons: dict[str, QPushButton] = {}
        self._tool_labels: dict[str, str] = {}
        self._compact_toolbar = False
        tools = [
            ("select", "select", "選択", "選択・移動・リサイズ"),
            ("arrow", "arrow", "矢印", "矢印を描画"),
            ("rect", "rect", "枠", "矩形枠を描画"),
            ("ellipse", "ellipse", "楕円", "丸囲み・楕円を描画"),
            ("callout", "callout", "吹出", "吹き出し注釈を描画"),
            ("pen", "pen", "ペン", "フリーハンドペン"),
            ("highlighter", "highlighter", "蛍光", "半透明蛍光ペン"),
            ("text", "text", "文字", "テキストを配置"),
            ("mosaic", "mosaic", "モザ", "矩形モザイク"),
            ("mosaic_brush", "mosaic_brush", "塗モザ", "自由塗りモザイクブラシ"),
            ("blur", "blur", "ぼかし", "矩形ガウスぼかし"),
            ("black", "blackout", "黒塗", "矩形黒塗り"),
            ("spotlight", "spotlight", "焦点", "スポットライト強調"),
            ("crop", "crop", "切抜", "インタラクティブ切り抜き"),
        ]
        for tid, icon_name, label, tip in tools:
            if tid == "mosaic":
                # Visual group separator between Drawing tools and Privacy/Crop tools (#22)
                tb_lay.addWidget(_sep())
            btn = QPushButton(label)
            btn.setIcon(svg_icon(icon_name, None, 14))
            btn.setIconSize(icon_sz)
            btn.setFixedHeight(28)
            btn.setCheckable(True)
            btn.setToolTip(tip)
            btn.clicked.connect(lambda _c=False, t=tid: self.select_tool(t))
            tb_lay.addWidget(btn)
            self._tool_buttons[tid] = btn
            self._tool_labels[tid] = label
            self._themed_icon_buttons.append((btn, icon_name))

        tb_lay.addWidget(_sep())

        def _icon_btn(icon_name: str, tip: str, slot, enabled: bool = True) -> QPushButton:
            b = QPushButton("")
            b.setIcon(svg_icon(icon_name, None, 15))
            b.setIconSize(icon_sz)
            b.setFixedSize(30, 28)
            b.setToolTip(tip)
            b.setEnabled(enabled)
            b.clicked.connect(slot)
            tb_lay.addWidget(b)
            self._themed_icon_buttons.append((b, icon_name))
            return b

        self.btn_dup = _icon_btn("duplicate", "選択注釈を複製 (Ctrl+D)", self.duplicate_selected_annotation, enabled=False)
        self.btn_delete_sel = _icon_btn("trash", "選択注釈を削除 (Delete)", self.delete_selected_annotation, enabled=False)

        tb_lay.addWidget(_sep())

        _icon_btn("undo", "元に戻す (Ctrl+Z)", self.undo)
        _icon_btn("redo", "やり直し (Ctrl+Y)", self.redo)

        self.btn_compare = QPushButton("比較")
        self.btn_compare.setFixedHeight(28)
        self.btn_compare.setToolTip("押している間だけ加工前の元画像を表示 (\\ キー長押しでも可)")
        self.btn_compare.pressed.connect(lambda: self._set_compare_original(True))
        self.btn_compare.released.connect(lambda: self._set_compare_original(False))
        tb_lay.addWidget(self.btn_compare)

        tb_lay.addStretch()

        self.btn_toggle_panel = QPushButton("パネル")
        self.btn_toggle_panel.setIcon(svg_icon("panel", None, 15))
        self.btn_toggle_panel.setIconSize(icon_sz)
        self.btn_toggle_panel.setFixedHeight(28)
        self.btn_toggle_panel.setCheckable(True)
        panel_open = bool(self.config.get("editor_inspector_open", True))
        self.btn_toggle_panel.setChecked(panel_open)
        self.btn_toggle_panel.clicked.connect(self._toggle_inspector)
        tb_lay.addWidget(self.btn_toggle_panel)
        self._themed_icon_buttons.append((self.btn_toggle_panel, "panel"))

        root_v.addWidget(tb)

        preset_bar = QLabel(
            "  [1-5]プリセット  |  \\長押し:元画像比較  Ctrl+ホイール:拡大縮小  中ドラッグ/Space+ドラッグ:パン  Ctrl+D:複製  Del:削除  画像D&D対応"
        )
        preset_bar.setObjectName("presetBar")
        root_v.addWidget(preset_bar)

        body_h = QHBoxLayout()
        body_h.setContentsMargins(0, 0, 0, 0)
        body_h.setSpacing(0)

        # Canvas container with dot-grid scroll area + bottom-right floating zoom pill
        self.canvas_host = QWidget()
        host_lay = QVBoxLayout(self.canvas_host)
        host_lay.setContentsMargins(0, 0, 0, 0)
        host_lay.setSpacing(0)

        self.scroll_area = QScrollArea()
        self._viewport_bg = _DotGridViewport()
        self.scroll_area.setViewport(self._viewport_bg)
        self.scroll_area.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.canvas = _ImageCanvas(self)
        self.scroll_area.setWidget(self.canvas)
        host_lay.addWidget(self.scroll_area, 1)

        # Interactive crop confirmation bar (shown only while crop tool is active)
        self.crop_bar = QFrame()
        self.crop_bar.setObjectName("cropConfirmBar")
        cbar_lay = QHBoxLayout(self.crop_bar)
        cbar_lay.setContentsMargins(12, 6, 12, 6)
        cbar_lay.setSpacing(8)
        cbar_lbl = QLabel("四隅・辺をドラッグして調整（ダブルクリック / Enter で確定）")
        cbar_lbl.setStyleSheet("font-size: 12px; border: none; background: transparent;")
        cbar_lay.addWidget(cbar_lbl, 1)

        aspect_lbl = QLabel("比率:")
        aspect_lbl.setStyleSheet("font-size: 11px; border: none; background: transparent;")
        cbar_lay.addWidget(aspect_lbl)
        self.crop_aspect_combo = QComboBox()
        self.crop_aspect_combo.setFixedWidth(92)
        for alabel, aval in (
            ("自由", None),
            ("16:9", 16.0 / 9.0),
            ("4:3", 4.0 / 3.0),
            ("1:1", 1.0),
            ("9:16", 9.0 / 16.0),
        ):
            self.crop_aspect_combo.addItem(alabel, aval)
        self.crop_aspect_combo.currentIndexChanged.connect(self._on_crop_aspect_changed)
        cbar_lay.addWidget(self.crop_aspect_combo)

        self.crop_guide_combo = QComboBox()
        self.crop_guide_combo.setFixedWidth(92)
        for glbl, gval in (("三分割", "thirds"), ("黄金比", "golden"), ("中央十字", "cross"), ("ガイドなし", "none")):
            self.crop_guide_combo.addItem(glbl, gval)
        self.crop_guide_combo.currentIndexChanged.connect(self._on_crop_guide_changed)
        cbar_lay.addWidget(self.crop_guide_combo)

        btn_crop_cancel = QPushButton("キャンセル (Esc)")
        btn_crop_cancel.clicked.connect(self.cancel_interactive_crop)
        btn_crop_apply = QPushButton("✓ トリミング適用 (Enter)")
        btn_crop_apply.setObjectName("primaryBtn")
        btn_crop_apply.clicked.connect(self.apply_interactive_crop)
        cbar_lay.addWidget(btn_crop_cancel)
        cbar_lay.addWidget(btn_crop_apply)
        self.crop_bar.setVisible(False)
        host_lay.addWidget(self.crop_bar)

        self.zoom_pill = self._build_zoom_pill(self.canvas_host)
        body_h.addWidget(self.canvas_host, 1)

        self.inspector = self._build_inspector_panel()
        self.inspector.setVisible(panel_open)
        body_h.addWidget(self.inspector)
        root_v.addLayout(body_h, 1)

        self._status_bar = QStatusBar()
        self._status_bar.setSizeGripEnabled(True)
        self._chip_size = QLabel("")
        self._chip_zoom = QLabel("")
        self._chip_tool = QLabel("")
        self._chip_annot = QLabel("")
        self._chip_hist = QLabel("")
        for chip in (self._chip_size, self._chip_zoom, self._chip_tool, self._chip_annot, self._chip_hist):
            chip.setObjectName("statusChip")
            self._status_bar.addPermanentWidget(chip)
        root_v.addWidget(self._status_bar)

        self.setCentralWidget(central)
        self.select_tool("arrow")
        QTimer.singleShot(0, self._reposition_zoom_pill)
        QTimer.singleShot(250, self._update_estimated_size)

    def statusBar(self) -> QStatusBar:
        return self._status_bar

    def _build_zoom_pill(self, parent: QWidget) -> QFrame:
        pill = QFrame(parent)
        pill.setObjectName("zoomPill")
        lay = QHBoxLayout(pill)
        lay.setContentsMargins(6, 4, 6, 4)
        lay.setSpacing(4)

        b_out = QPushButton("")
        b_out.setIcon(svg_icon("zoom_out", None, 14))
        b_out.setFixedSize(26, 24)
        b_out.clicked.connect(lambda: self.canvas.set_zoom(self.canvas.zoom / 1.15))
        self._themed_icon_buttons.append((b_out, "zoom_out"))

        self.zoom_pct_btn = QPushButton("100%")
        self.zoom_pct_btn.setFixedHeight(24)
        self.zoom_pct_btn.setToolTip("原寸 (100%) に戻す")
        self.zoom_pct_btn.clicked.connect(lambda: self.canvas.set_zoom(1.0))

        b_in = QPushButton("")
        b_in.setIcon(svg_icon("zoom_in", None, 14))
        b_in.setFixedSize(26, 24)
        b_in.clicked.connect(lambda: self.canvas.set_zoom(self.canvas.zoom * 1.15))
        self._themed_icon_buttons.append((b_in, "zoom_in"))

        b_fit = QPushButton("Fit")
        b_fit.setFixedHeight(24)
        b_fit.setToolTip("ウィンドウに収める")
        b_fit.clicked.connect(self.canvas.fit_to_viewport)

        b_fit_w = QPushButton("W")
        b_fit_w.setFixedSize(26, 24)
        b_fit_w.setToolTip("横幅に合わせる（縦長スクロール画像向け）")
        b_fit_w.clicked.connect(self.canvas.fit_width_to_viewport)

        b_bg = QPushButton("背景")
        b_bg.setFixedHeight(24)
        b_bg.setToolTip("背景パターン切替（ドット / 市松 / ダーク単色）")
        b_bg.clicked.connect(self._cycle_canvas_backdrop)

        for w in (b_out, self.zoom_pct_btn, b_in, b_fit, b_fit_w, b_bg):
            lay.addWidget(w)

        pill.adjustSize()
        pill.show()
        pill.raise_()
        return pill

    def _reposition_zoom_pill(self) -> None:
        if hasattr(self, "zoom_pill") and hasattr(self, "canvas_host"):
            self.zoom_pill.adjustSize()
            x = max(12, self.canvas_host.width() - self.zoom_pill.width() - 18)
            bottom_pad = 18
            if hasattr(self, "crop_bar") and self.crop_bar.isVisible():
                bottom_pad += max(42, self.crop_bar.height()) + 8
            y = max(12, self.canvas_host.height() - self.zoom_pill.height() - bottom_pad)
            self.zoom_pill.move(x, y)
            self.zoom_pill.raise_()

    def _cycle_canvas_backdrop(self) -> None:
        if hasattr(self, "_viewport_bg"):
            mode = self._viewport_bg.cycle_pattern()
            names = {"dots": "ドットグリッド", "checker": "市松模様", "solid": "ダーク単色"}
            self._toast(f"キャンバス背景: {names.get(mode, mode)}")

    def _update_responsive_toolbar(self) -> None:
        if not hasattr(self, "_tool_buttons"):
            return
        compact = self.width() < 1040
        if compact == getattr(self, "_compact_toolbar", False):
            return
        self._compact_toolbar = compact
        for tid, btn in self._tool_buttons.items():
            btn.setText("" if compact else self._tool_labels.get(tid, ""))

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._reposition_zoom_pill()
        self._update_responsive_toolbar()

    def _on_section_toggled(self, key: str, collapsed: bool) -> None:
        cur = list(self.config.get("editor_collapsed_sections", []) or [])
        if collapsed and key not in cur:
            cur.append(key)
        elif not collapsed and key in cur:
            cur.remove(key)
        self.config.set("editor_collapsed_sections", cur)

    def _build_inspector_panel(self) -> QWidget:
        scroll = QScrollArea()
        scroll.setObjectName("inspectorScroll")
        scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setFixedWidth(296)

        panel = QWidget()
        panel.setStyleSheet("background: transparent;")
        lay = QVBoxLayout(panel)
        lay.setContentsMargins(10, 8, 12, 10)
        lay.setSpacing(6)

        collapsed_set = set(self.config.get("editor_collapsed_sections", []) or [])

        def _sec(key: str, title: str) -> QVBoxLayout:
            box = CollapsibleSection(key, title, collapsed=(key in collapsed_set), on_toggled=self._on_section_toggled)
            lay.addWidget(box)
            return box.body_layout

        # 1. Style & live redaction intensity
        s_style = _sec("style", "スタイル（選択中注釈にも即反映）")
        style_row = QHBoxLayout()
        style_row.setSpacing(6)
        self.color_btn = QPushButton("色")
        self.color_btn.setFixedSize(46, 30)
        self.color_btn.clicked.connect(self._pick_color)
        self._refresh_color_btn()
        style_row.addWidget(self.color_btn)

        # Quick visual thickness preset dots (2 / 4 / 8 / 14 px)
        self._width_preset_btns: dict[int, QPushButton] = {}
        for px_val, dot_size in ((2, 6), (4, 9), (8, 13), (14, 17)):
            b = QPushButton("●")
            b.setCheckable(True)
            b.setFixedSize(36, 30)
            b.setToolTip(f"太さ {px_val} px")
            b.setStyleSheet(f"QPushButton {{ font-size: {dot_size}px; padding: 0; }}")
            b.clicked.connect(lambda _c=False, v=px_val: self._apply_width_preset(v))
            style_row.addWidget(b)
            self._width_preset_btns[px_val] = b
        style_row.addStretch()
        s_style.addLayout(style_row)

        width_row = QHBoxLayout()
        width_row.setSpacing(8)
        self.width_lbl = QLabel(f"太さ: {self.stroke_width} px")
        self.width_lbl.setFixedWidth(68)
        self.width_lbl.setStyleSheet("font-size: 11px; border: none; background: transparent;")
        self.width_slider = QSlider(Qt.Orientation.Horizontal)
        self.width_slider.setRange(1, 20)
        self.width_slider.setValue(self.stroke_width)
        self.width_slider.valueChanged.connect(self._on_width_preview)
        self.width_slider.sliderReleased.connect(self._commit_width_change)
        attach_slider_value_bubble(self.width_slider, lambda v: f"{v} px")
        width_row.addWidget(self.width_lbl)
        width_row.addWidget(self.width_slider, 1)
        s_style.addLayout(width_row)
        self._sync_width_ui(self.stroke_width)

        self.intensity_lbl = QLabel(f"モザイク/ぼかし強度: {self.redact_intensity}")
        self.intensity_lbl.setStyleSheet("font-size: 11px; border: none; background: transparent;")
        s_style.addWidget(self.intensity_lbl)

        self.intensity_slider = QSlider(Qt.Orientation.Horizontal)
        self.intensity_slider.setRange(4, 32)
        self.intensity_slider.setValue(self.redact_intensity)
        self.intensity_slider.valueChanged.connect(self._on_intensity_preview)
        self.intensity_slider.sliderReleased.connect(self._commit_intensity_change)
        attach_slider_value_bubble(self.intensity_slider, lambda v: f"強度 {v}")
        s_style.addWidget(self.intensity_slider)

        # Text font size & auto-contrast outline (#1)
        font_row = QHBoxLayout()
        font_row.setSpacing(6)
        self.font_lbl = QLabel(f"文字: {self.font_size} px")
        self.font_lbl.setFixedWidth(68)
        self.font_lbl.setStyleSheet("font-size: 11px; border: none; background: transparent;")
        self.font_slider = QSlider(Qt.Orientation.Horizontal)
        self.font_slider.setRange(10, 64)
        self.font_slider.setValue(self.font_size)
        self.font_slider.valueChanged.connect(self._on_font_size_preview)
        self.font_slider.sliderReleased.connect(self._commit_font_size_change)
        attach_slider_value_bubble(self.font_slider, lambda v: f"{v} px")
        font_row.addWidget(self.font_lbl)
        font_row.addWidget(self.font_slider, 1)
        s_style.addLayout(font_row)

        self.text_outline_chk = QCheckBox("テキストに自動コントラスト縁取り")
        self.text_outline_chk.setChecked(self.text_outline)
        self.text_outline_chk.toggled.connect(self._on_text_outline_toggled)
        s_style.addWidget(self.text_outline_chk)

        # Freehand brush mode (#18) & Callout tail direction (#26)
        extra_style_row = QHBoxLayout()
        extra_style_row.setSpacing(4)
        self.brush_mode_combo = QComboBox()
        self.brush_mode_combo.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.brush_mode_combo.setMinimumContentsLength(4)
        self.brush_mode_combo.setFixedHeight(25)
        self.brush_mode_combo.setToolTip("自由塗りブラシのマスク方式")
        for blbl, bval in (("塗:モザイク", "mosaic"), ("塗:ぼかし", "blur"), ("塗:黒塗り", "black")):
            self.brush_mode_combo.addItem(blbl, bval)
        self.brush_mode_combo.currentIndexChanged.connect(self._on_brush_mode_changed)

        self.tail_dir_combo = QComboBox()
        self.tail_dir_combo.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.tail_dir_combo.setMinimumContentsLength(4)
        self.tail_dir_combo.setFixedHeight(25)
        self.tail_dir_combo.setToolTip("吹き出しのしっぽ向き")
        for tlbl, tval in (("吹出:下左", "bl"), ("吹出:下右", "br"), ("吹出:上左", "tl"), ("吹出:上右", "tr")):
            self.tail_dir_combo.addItem(tlbl, tval)
        self.tail_dir_combo.currentIndexChanged.connect(self._on_tail_dir_changed)

        extra_style_row.addWidget(self.brush_mode_combo, 1)
        extra_style_row.addWidget(self.tail_dir_combo, 1)
        s_style.addLayout(extra_style_row)

        # 1.5 Non-destructive Image Quality Enhancement & Style Presets (#4)
        s_enh = _sec("enhance", "加工スタイル・画質補正（非破壊）")
        sp_row = QHBoxLayout()
        sp_row.setSpacing(4)
        self.style_preset_combo = QComboBox()
        self.style_preset_combo.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.style_preset_combo.setMinimumContentsLength(4)
        self.style_preset_combo.setFixedHeight(26)
        self._reload_style_presets()

        btn_sp_apply = QPushButton("適用")
        btn_sp_apply.setFixedSize(36, 26)
        btn_sp_apply.setStyleSheet("QPushButton { font-size: 11px; padding: 0; }")
        btn_sp_apply.setToolTip("選択中の加工スタイルを適用")
        btn_sp_apply.clicked.connect(self._apply_selected_style_preset)

        btn_sp_save = QPushButton("保存")
        btn_sp_save.setFixedSize(36, 26)
        btn_sp_save.setStyleSheet("QPushButton { font-size: 11px; padding: 0; }")
        btn_sp_save.setToolTip("現在の画質補正・フレーム設定をプリセット保存")
        btn_sp_save.clicked.connect(self._save_current_style_preset)

        btn_sp_del = QPushButton("×")
        btn_sp_del.setFixedSize(24, 26)
        btn_sp_del.setStyleSheet("QPushButton { font-size: 11px; padding: 0; }")
        btn_sp_del.setToolTip("選択中の加工スタイルを削除")
        btn_sp_del.clicked.connect(self._delete_selected_style_preset)

        sp_row.addWidget(self.style_preset_combo, 1)
        sp_row.addWidget(btn_sp_apply)
        sp_row.addWidget(btn_sp_save)
        sp_row.addWidget(btn_sp_del)
        s_enh.addLayout(sp_row)
        enh_top = QHBoxLayout()
        enh_top.setSpacing(5)
        self.btn_auto_enhance = QPushButton("✨ 自動補正")
        self.btn_auto_enhance.setCheckable(True)
        self.btn_auto_enhance.setFixedHeight(26)
        self.btn_auto_enhance.setToolTip("オートレベル＋軽シャープでくっきり鮮やかに補正")
        self.btn_auto_enhance.clicked.connect(self._on_auto_enhance_toggled)
        btn_enh_reset = QPushButton("リセット")
        btn_enh_reset.setFixedHeight(26)
        btn_enh_reset.setFixedWidth(68)
        btn_enh_reset.setStyleSheet("QPushButton { font-size: 11px; padding: 2px 6px; }")
        btn_enh_reset.clicked.connect(self._reset_enhance)
        enh_top.addWidget(self.btn_auto_enhance, 1)
        enh_top.addWidget(btn_enh_reset)
        s_enh.addLayout(enh_top)

        def _make_slider_row(target_lay, label_text: str, lo: int, hi: int, val: int, on_preview, on_commit, unit: str = ""):
            row = QHBoxLayout()
            row.setSpacing(6)
            lbl = QLabel(label_text)
            lbl.setFixedWidth(86)
            lbl.setStyleSheet("font-size: 10.5px; border: none; background: transparent;")
            sl = QSlider(Qt.Orientation.Horizontal)
            sl.setRange(lo, hi)
            sl.setValue(val)
            sl.valueChanged.connect(on_preview)
            sl.sliderReleased.connect(on_commit)
            attach_slider_value_bubble(sl, lambda v, u=unit: f"{v}{u}")
            row.addWidget(lbl)
            row.addWidget(sl, 1)
            target_lay.addLayout(row)
            return lbl, sl

        self.enh_bright_lbl, self.enh_bright_slider = _make_slider_row(
            s_enh, "明るさ: 100%", 50, 150, 100,
            lambda v: self._on_enhance_preview("brightness", v),
            lambda: self._commit_enhance_slider("brightness"),
            unit="%",
        )
        self.enh_contrast_lbl, self.enh_contrast_slider = _make_slider_row(
            s_enh, "コントラスト: 100%", 50, 150, 100,
            lambda v: self._on_enhance_preview("contrast", v),
            lambda: self._commit_enhance_slider("contrast"),
            unit="%",
        )
        self.enh_sat_lbl, self.enh_sat_slider = _make_slider_row(
            s_enh, "彩度: 100%", 0, 180, 100,
            lambda v: self._on_enhance_preview("saturation", v),
            lambda: self._commit_enhance_slider("saturation"),
            unit="%",
        )
        self.enh_sharp_lbl, self.enh_sharp_slider = _make_slider_row(
            s_enh, "シャープ: 100%", 50, 250, 100,
            lambda v: self._on_enhance_preview("sharpness", v),
            lambda: self._commit_enhance_slider("sharpness"),
            unit="%",
        )

        # 2. Non-destructive gradient / blur frame with visual swatch chips
        s_frame = _sec("frame", "背景フレーム装飾（非破壊）")
        self.frame_chk = QCheckBox("グラデーション背景＋角丸・影")
        self.frame_chk.setChecked(False)
        self.frame_chk.toggled.connect(self._on_frame_changed)
        s_frame.addWidget(self.frame_chk)

        swatch_grid = QGridLayout()
        swatch_grid.setSpacing(5)
        self._swatch_buttons: dict[str, QPushButton] = {}
        for idx, (name, (c1, c2)) in enumerate(GRADIENT_PRESETS.items()):
            btn = QPushButton("")
            btn.setCheckable(True)
            btn.setMinimumWidth(0)
            btn.setFixedHeight(24)
            btn.setToolTip(f"{name} (#{c1[0]:02X}{c1[1]:02X}{c1[2]:02X} → #{c2[0]:02X}{c2[1]:02X}{c2[2]:02X})")
            btn.setStyleSheet(
                f"QPushButton {{ background: qlineargradient(x1:0, y1:0, x2:1, y2:1, "
                f"stop:0 rgb({c1[0]},{c1[1]},{c1[2]}), stop:1 rgb({c2[0]},{c2[1]},{c2[2]})); "
                f"border: 1.5px solid rgba(255,255,255,75); border-radius: 7px; padding: 0; }}"
                f"QPushButton:hover {{ border: 2px solid #bae6fd; }}"
                f"QPushButton:checked {{ border: 2.5px solid #ffffff; }}"
            )
            btn.clicked.connect(lambda _c=False, n=name: self._on_swatch_clicked(n))
            swatch_grid.addWidget(btn, idx // 4, idx % 4)
            self._swatch_buttons[name] = btn

        # Custom 2-color gradient swatch button in 8th slot (#24)
        self.btn_custom_grad = QPushButton("2色")
        self.btn_custom_grad.setCheckable(True)
        self.btn_custom_grad.setMinimumWidth(0)
        self.btn_custom_grad.setFixedHeight(24)
        self.btn_custom_grad.setToolTip("カスタム2色グラデーションを選択")
        self._refresh_custom_grad_btn()
        self.btn_custom_grad.clicked.connect(self._pick_custom_gradient)
        swatch_grid.addWidget(self.btn_custom_grad, 1, 3)
        s_frame.addLayout(swatch_grid)

        # Blurred screenshot backdrop + aspect fit + border
        bg_row = QHBoxLayout()
        bg_row.setSpacing(5)
        self.btn_blur_bg = QPushButton("ぼかし背景")
        self.btn_blur_bg.setCheckable(True)
        self.btn_blur_bg.setFixedHeight(25)
        self.btn_blur_bg.setStyleSheet("QPushButton { font-size: 11px; padding: 2px 6px; }")
        self.btn_blur_bg.setToolTip("キャプチャ自身をぼかした背景を敷く")
        self.btn_blur_bg.clicked.connect(self._on_blur_bg_clicked)

        self.frame_aspect_combo = QComboBox()
        self.frame_aspect_combo.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.frame_aspect_combo.setMinimumContentsLength(4)
        self.frame_aspect_combo.setFixedHeight(25)
        for albl, aval in (("比率:自動", "auto"), ("16:9", "16:9"), ("4:3", "4:3"), ("1:1", "1:1")):
            self.frame_aspect_combo.addItem(albl, aval)
        self.frame_aspect_combo.currentIndexChanged.connect(self._on_frame_aspect_changed)

        self.frame_border_chk = QCheckBox("枠線")
        self.frame_border_chk.setChecked(True)
        self.frame_border_chk.toggled.connect(self._on_frame_border_toggled)

        bg_row.addWidget(self.btn_blur_bg, 1)
        bg_row.addWidget(self.frame_aspect_combo, 1)
        bg_row.addWidget(self.frame_border_chk)
        s_frame.addLayout(bg_row)

        self.frame_pad_lbl, self.frame_pad_slider = _make_slider_row(
            s_frame, "余白: 48", 0, 120, 48,
            lambda v: self._on_frame_slider_preview("frame_padding", v),
            lambda: self._commit_frame_slider("frame_padding"),
            unit="px",
        )
        self.frame_rad_lbl, self.frame_rad_slider = _make_slider_row(
            s_frame, "角丸: 14", 0, 40, 14,
            lambda v: self._on_frame_slider_preview("frame_radius", v),
            lambda: self._commit_frame_slider("frame_radius"),
            unit="px",
        )
        self.frame_shd_lbl, self.frame_shd_slider = _make_slider_row(
            s_frame, "影: 24", 0, 48, 24,
            lambda v: self._on_frame_slider_preview("frame_shadow", v),
            lambda: self._commit_frame_slider("frame_shadow"),
        )

        # Non-destructive watermark (#16)
        wm_row = QHBoxLayout()
        wm_row.setSpacing(6)
        self.watermark_chk = QCheckBox("透かし")
        self.watermark_chk.setChecked(False)
        self.watermark_chk.toggled.connect(self._on_watermark_changed)
        self.watermark_edit = QLineEdit(str(self.config.get("watermark_text", "@Snipex")))
        self.watermark_edit.setPlaceholderText("@username など")
        self.watermark_edit.editingFinished.connect(self._on_watermark_text_committed)
        wm_row.addWidget(self.watermark_chk)
        wm_row.addWidget(self.watermark_edit, 1)
        s_frame.addLayout(wm_row)

        # 3. Transform, Trim, Canvas Expand & Smart OCR/QR
        s_edit = _sec("edit_ocr", "編集・回転・OCR・保護")

        # Non-destructive Rotate & Flip (#15)
        tf_row = QHBoxLayout()
        tf_row.setSpacing(4)
        for icon_name, tip, slot in (
            ("rotate_left", "左に90°回転", lambda: self._apply_transform("rot_l")),
            ("rotate_right", "右に90°回転", lambda: self._apply_transform("rot_r")),
            ("flip_h", "左右反転", lambda: self._apply_transform("flip_h")),
            ("flip_v", "上下反転", lambda: self._apply_transform("flip_v")),
        ):
            tb_btn = QPushButton("")
            tb_btn.setIcon(svg_icon(icon_name, None, 15))
            tb_btn.setIconSize(QSize(15, 15))
            tb_btn.setMinimumWidth(0)
            tb_btn.setFixedHeight(28)
            tb_btn.setToolTip(tip)
            tb_btn.clicked.connect(slot)
            tf_row.addWidget(tb_btn)
            self._themed_icon_buttons.append((tb_btn, icon_name))
        s_edit.addLayout(tf_row)

        trim_exp_row = QHBoxLayout()
        trim_exp_row.setSpacing(4)
        btn_autotrim = QPushButton("余白トリム")
        btn_autotrim.setIcon(svg_icon("trim"))
        btn_autotrim.setStyleSheet("QPushButton { padding: 5px 6px; font-size: 11.5px; }")
        btn_autotrim.setToolTip("周囲の単色余白を自動で切り落とす")
        btn_autotrim.clicked.connect(self.run_auto_trim)

        btn_expand = QPushButton("余白拡張")
        btn_expand.setIcon(svg_icon("expand"))
        btn_expand.setStyleSheet("QPushButton { padding: 5px 6px; font-size: 11.5px; }")
        btn_expand.setToolTip("上下左右に40pxの余白を追加して吹き出し等のスペースを広げる")
        btn_expand.clicked.connect(self.run_expand_canvas)
        self._themed_icon_buttons.append((btn_expand, "expand"))

        trim_exp_row.addWidget(btn_autotrim, 1)
        trim_exp_row.addWidget(btn_expand, 1)
        s_edit.addLayout(trim_exp_row)

        ocr_lang_row = QHBoxLayout()
        ocr_lang_row.addWidget(QLabel("OCR言語:"))
        self.ocr_lang_combo = QComboBox()
        self.ocr_lang_combo.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.ocr_lang_combo.setMinimumContentsLength(6)
        self.ocr_lang_combo.addItem("自動 (OS設定)", "auto")
        self.ocr_lang_combo.addItem("日本語 (ja-JP)", "ja-JP")
        self.ocr_lang_combo.addItem("英語 (en-US)", "en-US")
        saved_lang = str(self.config.get("ocr_language", "auto"))
        lidx = self.ocr_lang_combo.findData(saved_lang)
        if lidx >= 0:
            self.ocr_lang_combo.setCurrentIndex(lidx)
        self.ocr_lang_combo.currentIndexChanged.connect(
            lambda: self.config.set("ocr_language", self.ocr_lang_combo.currentData())
        )
        ocr_lang_row.addWidget(self.ocr_lang_combo, 1)
        s_edit.addLayout(ocr_lang_row)

        self.btn_auto_redact = QPushButton("自動機密マスク (OCR)")
        self.btn_auto_redact.setIcon(svg_icon("shield"))
        self.btn_auto_redact.clicked.connect(self.run_auto_redact)
        s_edit.addWidget(self.btn_auto_redact)

        ocr_qr_row = QHBoxLayout()
        self.btn_ocr = QPushButton("OCR / 表")
        self.btn_ocr.setIcon(svg_icon("ocr"))
        self.btn_ocr.clicked.connect(self.run_ocr_dialog)

        btn_qr = QPushButton("QR読取")
        btn_qr.setIcon(svg_icon("qr"))
        btn_qr.clicked.connect(self.run_qr_decode)

        ocr_qr_row.addWidget(self.btn_ocr)
        ocr_qr_row.addWidget(btn_qr)
        s_edit.addLayout(ocr_qr_row)

        # Extracted Dominant Color Palette (#17)
        pal_lbl = QLabel("主要カラーパレット (クリックでコピー)")
        pal_lbl.setStyleSheet("font-size: 10.5px; color: #94a3b8; border: none; background: transparent;")
        s_edit.addWidget(pal_lbl)
        self._palette_row = QHBoxLayout()
        self._palette_row.setSpacing(4)
        self._palette_buttons: list[QPushButton] = []
        s_edit.addLayout(self._palette_row)
        self._refresh_dominant_palette()

        # 4. Export & Compression
        s_exp = _sec("export", "圧縮プリセット・出力")
        self.preset_combo = QComboBox()
        self.preset_combo.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.preset_combo.setMinimumContentsLength(8)
        presets = self.config.get("export_presets", {})
        for key, info in presets.items():
            self.preset_combo.addItem(info.get("label", key), key)
        active_key = self.config.get("active_export_preset", "discord_8mb")
        idx = self.preset_combo.findData(active_key)
        if idx >= 0:
            self.preset_combo.setCurrentIndex(idx)
        self.preset_combo.currentIndexChanged.connect(self._on_export_preset_changed)
        s_exp.addWidget(self.preset_combo)

        self.est_size_lbl = QLabel("推定サイズ: 計算中...")
        self.est_size_lbl.setStyleSheet("color: #94a3b8; font-size: 11px; border: none; background: transparent;")
        s_exp.addWidget(self.est_size_lbl)

        btn_copy_preset = QPushButton("圧縮してコピー")
        btn_copy_preset.setIcon(svg_icon("copy"))
        btn_copy_preset.setObjectName("primaryBtn")
        btn_copy_preset.clicked.connect(self.copy_with_preset)
        s_exp.addWidget(btn_copy_preset)

        save_row = QHBoxLayout()
        save_row.setSpacing(4)
        btn_save = QPushButton("自動保存")
        btn_save.setIcon(svg_icon("save"))
        btn_save.setStyleSheet("QPushButton { padding: 5px 8px; font-size: 12px; }")
        btn_save.clicked.connect(self.save_auto)

        btn_save_as = QPushButton("別名保存...")
        btn_save_as.setStyleSheet("QPushButton { padding: 5px 8px; font-size: 12px; }")
        btn_save_as.clicked.connect(self.save_as)

        btn_open_dir = QPushButton("")
        btn_open_dir.setIcon(svg_icon("folder", None, 15))
        btn_open_dir.setIconSize(QSize(15, 15))
        btn_open_dir.setFixedSize(30, 30)
        btn_open_dir.setStyleSheet("QPushButton { padding: 0; }")
        btn_open_dir.setToolTip("保存先フォルダを開く")
        btn_open_dir.clicked.connect(self.open_save_folder)
        self._themed_icon_buttons.append((btn_open_dir, "folder"))

        save_row.addWidget(btn_save, 1)
        save_row.addWidget(btn_save_as, 1)
        save_row.addWidget(btn_open_dir)
        s_exp.addLayout(save_row)

        lay.addStretch()
        scroll.setWidget(panel)
        return scroll

    def _toggle_inspector(self) -> None:
        self.inspector.setVisible(self.btn_toggle_panel.isChecked())
        QTimer.singleShot(0, self._reposition_zoom_pill)

    def _set_compare_original(self, show_orig: bool) -> None:
        if self._comparing_original == show_orig:
            return
        self._comparing_original = show_orig
        if show_orig:
            self.canvas.set_image(self.doc.active_base_image)
            self.statusBar().showMessage("比較中: 加工前の元画像を表示しています", 2000)
        else:
            self.canvas.set_image(self._rendered_image)
            self._update_status()

    def _reload_style_presets(self) -> None:
        if not hasattr(self, "style_preset_combo"):
            return
        cur = self.style_preset_combo.currentData()
        self.style_preset_combo.blockSignals(True)
        self.style_preset_combo.clear()
        presets = self.config.get("editor_style_presets", {}) or {}
        for key, info in presets.items():
            self.style_preset_combo.addItem(str(info.get("label", key)), key)
        idx = self.style_preset_combo.findData(cur)
        if idx >= 0:
            self.style_preset_combo.setCurrentIndex(idx)
        self.style_preset_combo.blockSignals(False)

    def _apply_selected_style_preset(self) -> None:
        key = self.style_preset_combo.currentData()
        presets = self.config.get("editor_style_presets", {}) or {}
        info = presets.get(key)
        if not isinstance(info, dict):
            self._toast("適用するスタイルプリセットがありません")
            return
        self.doc.apply_style_preset(info)
        self._refresh_canvas()
        self._toast(f"加工スタイル適用: {info.get('label', key)}")

    def _save_current_style_preset(self) -> None:
        name, ok = QInputDialog.getText(self, "加工スタイルを保存", "スタイル名:")
        if not ok or not name.strip():
            return
        label = name.strip()
        presets = dict(self.config.get("editor_style_presets", {}) or {})
        slug = f"custom_{int(time.time())}"
        presets[slug] = self.doc.export_style_preset(label)
        self.config.set("editor_style_presets", presets)
        self._reload_style_presets()
        idx = self.style_preset_combo.findData(slug)
        if idx >= 0:
            self.style_preset_combo.setCurrentIndex(idx)
        self._toast(f"加工スタイルを保存しました: {label}")

    def _delete_selected_style_preset(self) -> None:
        key = self.style_preset_combo.currentData()
        if not key:
            return
        presets = dict(self.config.get("editor_style_presets", {}) or {})
        if key in presets:
            label = presets[key].get("label", key)
            del presets[key]
            self.config.set("editor_style_presets", presets)
            self._reload_style_presets()
            self._toast(f"加工スタイルを削除しました: {label}")

    def _refresh_dominant_palette(self) -> None:
        if not hasattr(self, "_palette_row"):
            return
        while self._palette_row.count() > 0:
            it = self._palette_row.takeAt(0)
            w = it.widget()
            if w is not None:
                w.deleteLater()
        self._palette_buttons.clear()
        colors = extract_dominant_colors(self.doc.enhanced_base_image, count=5)
        for hex_col in colors:
            btn = QPushButton("")
            btn.setMinimumWidth(0)
            btn.setFixedHeight(22)
            btn.setToolTip(f"{hex_col} をクリックでコピー")
            qc = QColor(hex_col)
            luma = 0.299 * qc.red() + 0.587 * qc.green() + 0.114 * qc.blue()
            fg = "#0f172a" if luma >= 150 else "#ffffff"
            btn.setStyleSheet(
                f"QPushButton {{ background-color: {hex_col}; color: {fg}; font-weight: 700; font-size: 11px; "
                f"border: 1px solid rgba(255,255,255,110); border-radius: 6px; padding: 0; }}"
                f"QPushButton:hover {{ border: 2px solid #ffffff; }}"
            )
            btn.clicked.connect(lambda _c=False, h=hex_col, b=btn: self._copy_palette_hex(h, b))
            self._palette_row.addWidget(btn, 1)
            self._palette_buttons.append(btn)

    def _copy_palette_hex(self, hex_col: str, btn: QPushButton | None = None) -> None:
        QApplication.clipboard().setText(hex_col)
        self._toast(f"カラーコードをコピーしました: {hex_col}")
        if btn is not None and shiboken6.isValid(btn):
            btn.setText("✓")

            def _clear() -> None:
                if shiboken6.isValid(btn):
                    btn.setText("")

            QTimer.singleShot(1100, self, _clear)

    def _refresh_canvas_preview(self) -> None:
        self._rendered_image = self.doc.render()
        self.canvas.set_image(self._rendered_image)
        if hasattr(self, "title_bar") and hasattr(self.title_bar, "sub_lbl"):
            self.title_bar.sub_lbl.setText(f"{self._rendered_image.width}×{self._rendered_image.height}")
        self._update_status()

    def _on_auto_enhance_toggled(self, checked: bool) -> None:
        self.doc.set_enhance(auto_enhance=checked)
        self._refresh_canvas()

    def _reset_enhance(self) -> None:
        if self.doc.reset_enhance():
            self._refresh_canvas()
            self._toast("画質補正をリセットしました")

    def _on_enhance_preview(self, field_name: str, val: int) -> None:
        lbl_map = {
            "brightness": (self.enh_bright_lbl, self.enh_bright_slider, "明るさ"),
            "contrast": (self.enh_contrast_lbl, self.enh_contrast_slider, "コントラスト"),
            "saturation": (self.enh_sat_lbl, self.enh_sat_slider, "彩度"),
            "sharpness": (self.enh_sharp_lbl, self.enh_sharp_slider, "シャープ"),
        }
        lbl, sl, prefix = lbl_map[field_name]
        lbl.setText(f"{prefix}: {val}%")
        if sl.isSliderDown():
            self.doc.set_preview_overrides(**{field_name: val / 100.0})
            self._refresh_canvas_preview()
        else:
            self._commit_enhance_slider(field_name)

    def _commit_enhance_slider(self, field_name: str) -> None:
        sl_map = {
            "brightness": self.enh_bright_slider,
            "contrast": self.enh_contrast_slider,
            "saturation": self.enh_sat_slider,
            "sharpness": self.enh_sharp_slider,
        }
        val = sl_map[field_name].value() / 100.0
        self.doc.set_enhance(**{field_name: val})
        self._refresh_canvas()

    def _on_blur_bg_clicked(self, checked: bool) -> None:
        if checked:
            self.doc.set_frame_style(backdrop="blur", enable_frame=True)
        else:
            self.doc.set_frame_style(backdrop="gradient")
        self._refresh_canvas()

    def _on_frame_aspect_changed(self) -> None:
        aspect = str(self.frame_aspect_combo.currentData() or "auto")
        self.doc.set_frame_style(aspect=aspect, enable_frame=(aspect != "auto"))
        self._refresh_canvas()

    def _on_frame_border_toggled(self, checked: bool) -> None:
        self.doc.set_frame_style(border=checked)
        self._refresh_canvas()

    def _on_frame_slider_preview(self, field_name: str, val: int) -> None:
        lbl_map = {
            "frame_padding": (self.frame_pad_lbl, self.frame_pad_slider, "余白"),
            "frame_radius": (self.frame_rad_lbl, self.frame_rad_slider, "角丸"),
            "frame_shadow": (self.frame_shd_lbl, self.frame_shd_slider, "影"),
        }
        lbl, sl, prefix = lbl_map[field_name]
        lbl.setText(f"{prefix}: {val}")
        if sl.isSliderDown():
            if self.doc.frame_enabled:
                self.doc.set_preview_overrides(**{field_name: val})
                self._refresh_canvas_preview()
        else:
            self._commit_frame_slider(field_name)

    def _commit_frame_slider(self, field_name: str) -> None:
        arg_map = {
            "frame_padding": ("padding", self.frame_pad_slider.value()),
            "frame_radius": ("radius", self.frame_rad_slider.value()),
            "frame_shadow": ("shadow", self.frame_shd_slider.value()),
        }
        arg_name, val = arg_map[field_name]
        self.doc.set_frame_style(**{arg_name: val}, enable_frame=True)
        self._refresh_canvas()

    def _on_frame_changed(self, checked: bool) -> None:
        self.doc.set_frame(checked, self.doc.frame_preset, self.doc.frame_custom_colors)
        self._refresh_canvas()

    def _on_swatch_clicked(self, preset_name: str) -> None:
        self.doc.set_frame(True, preset_name, None)
        self._refresh_canvas()

    def _parse_hex_rgb(self, hex_str: str, fallback: tuple[int, int, int]) -> tuple[int, int, int]:
        c = QColor(hex_str)
        if c.isValid():
            return (c.red(), c.green(), c.blue())
        return fallback

    def _refresh_custom_grad_btn(self) -> None:
        cols = self.config.get("custom_gradient_colors", ["#0EA5E9", "#8B5CF6"])
        c1_hex = cols[0] if isinstance(cols, list) and len(cols) >= 1 else "#0EA5E9"
        c2_hex = cols[1] if isinstance(cols, list) and len(cols) >= 2 else "#8B5CF6"
        c1 = self._parse_hex_rgb(c1_hex, (14, 165, 233))
        c2 = self._parse_hex_rgb(c2_hex, (139, 92, 246))
        self.btn_custom_grad.setStyleSheet(
            f"QPushButton {{ background: qlineargradient(x1:0, y1:0, x2:1, y2:1, "
            f"stop:0 rgb({c1[0]},{c1[1]},{c1[2]}), stop:1 rgb({c2[0]},{c2[1]},{c2[2]})); "
            f"color: #ffffff; font-size: 10px; font-weight: 700; "
            f"border: 1.5px solid rgba(255,255,255,75); border-radius: 7px; padding: 0; }}"
            f"QPushButton:checked {{ border: 2.5px solid #ffffff; }}"
        )

    def _pick_custom_gradient(self) -> None:
        cols = self.config.get("custom_gradient_colors", ["#0EA5E9", "#8B5CF6"])
        cur1 = QColor(cols[0] if isinstance(cols, list) and len(cols) >= 1 else "#0EA5E9")
        cur2 = QColor(cols[1] if isinstance(cols, list) and len(cols) >= 2 else "#8B5CF6")
        c1 = QColorDialog.getColor(cur1, self, "グラデーション開始色を選択")
        if not c1.isValid():
            self._sync_inspector_controls()
            return
        c2 = QColorDialog.getColor(cur2, self, "グラデーション終了色を選択")
        if not c2.isValid():
            self._sync_inspector_controls()
            return
        self.config.set("custom_gradient_colors", [c1.name().upper(), c2.name().upper()])
        self._refresh_custom_grad_btn()
        self.doc.set_frame(True, "Custom", ((c1.red(), c1.green(), c1.blue()), (c2.red(), c2.green(), c2.blue())))
        self._refresh_canvas()

    def _on_watermark_changed(self, checked: bool) -> None:
        txt = self.watermark_edit.text().strip() or "@Snipex"
        self.config.set("watermark_text", txt)
        self.doc.set_watermark(checked, txt)
        self._refresh_canvas()

    def _on_watermark_text_committed(self) -> None:
        txt = self.watermark_edit.text().strip()
        if txt:
            self.config.set("watermark_text", txt)
        if self.watermark_chk.isChecked():
            self.doc.set_watermark(True, txt or "@Snipex")
            self._refresh_canvas()

    def _apply_transform(self, kind: str) -> None:
        if kind == "rot_l":
            self.doc.rotate_90(clockwise=False)
        elif kind == "rot_r":
            self.doc.rotate_90(clockwise=True)
        elif kind == "flip_h":
            self.doc.toggle_flip_h()
        elif kind == "flip_v":
            self.doc.toggle_flip_v()
        self._refresh_canvas()

    def _on_font_size_preview(self, val: int) -> None:
        self.font_size = val
        self.font_lbl.setText(f"文字: {val} px")
        if not self.font_slider.isSliderDown():
            self._commit_font_size_change()

    def _commit_font_size_change(self) -> None:
        val = self.font_slider.value()
        self.font_size = val
        self.config.set("editor_default_font_size", val)
        if self.selected_item_idx is not None:
            if self.doc.update_item_style(self.selected_item_idx, font_size=val):
                self._refresh_canvas()

    def _on_text_outline_toggled(self, checked: bool) -> None:
        self.text_outline = checked
        self.config.set("editor_text_outline", checked)
        if self.selected_item_idx is not None:
            if self.doc.update_item_style(self.selected_item_idx, outline=checked):
                self._refresh_canvas()

    def _on_crop_aspect_changed(self) -> None:
        self.crop_aspect_ratio = self.crop_aspect_combo.currentData()
        if self.active_tool == "crop":
            self.canvas.snap_crop_to_aspect()

    def _on_crop_guide_changed(self) -> None:
        self.crop_guide_mode = str(self.crop_guide_combo.currentData() or "thirds")
        self.canvas.update()

    def _on_brush_mode_changed(self) -> None:
        self.brush_mode = str(self.brush_mode_combo.currentData() or "mosaic")
        if self.selected_item_idx is not None:
            if self.doc.update_item_style(self.selected_item_idx, brush_mode=self.brush_mode):
                self._refresh_canvas()

    def _on_tail_dir_changed(self) -> None:
        self.callout_tail_dir = str(self.tail_dir_combo.currentData() or "bl")
        if self.selected_item_idx is not None:
            if self.doc.update_item_style(self.selected_item_idx, tail_dir=self.callout_tail_dir):
                self._refresh_canvas()

    def _on_export_preset_changed(self) -> None:
        preset_key = self.preset_combo.currentData()
        if preset_key:
            self.config.set("active_export_preset", preset_key)
        self._schedule_size_estimate()

    def _schedule_size_estimate(self) -> None:
        if hasattr(self, "_est_size_timer"):
            self._est_size_timer.start()

    def _update_estimated_size(self) -> None:
        if not hasattr(self, "est_size_lbl") or not hasattr(self, "preset_combo"):
            return
        preset_key = self.preset_combo.currentData()
        presets = self.config.get("export_presets", {})
        preset = presets.get(preset_key, {})
        try:
            data, resized, ext = compress_and_resize(
                self.current_image,
                max_edge=int(preset.get("max_edge", 0)),
                fmt=str(preset.get("format", "png")),
                max_mb=float(preset.get("max_mb", 0.0)),
                quality=int(preset.get("quality", 88)),
            )
            kb = len(data) / 1024.0
            size_str = f"{kb:.1f} KB" if kb < 1024 else f"{kb / 1024.0:.2f} MB"
            self.est_size_lbl.setText(
                f"推定出力: 約 {size_str} ({ext.upper()} · {resized.width}×{resized.height})"
            )
        except Exception:
            self.est_size_lbl.setText("推定出力: —")

    def open_save_folder(self) -> None:
        target = self._last_saved_path.parent if self._last_saved_path is not None else Path(
            self.config.get("save_dir")
        )
        target.mkdir(parents=True, exist_ok=True)
        try:
            os.startfile(str(target))
        except Exception as exc:
            self._toast(f"フォルダを開けませんでした: {exc}")

    def _sync_width_ui(self, val: int) -> None:
        self.width_lbl.setText(f"太さ: {val} px")
        self.width_slider.blockSignals(True)
        self.width_slider.setValue(val)
        self.width_slider.blockSignals(False)
        for px_val, btn in self._width_preset_btns.items():
            btn.setChecked(px_val == val)

    def _apply_width_preset(self, val: int) -> None:
        self._sync_width_ui(val)
        self._commit_width_change()

    def _on_width_preview(self, val: int) -> None:
        self.stroke_width = val
        self.width_lbl.setText(f"太さ: {val} px")
        for px_val, btn in self._width_preset_btns.items():
            btn.setChecked(px_val == val)
        if not self.width_slider.isSliderDown():
            self._commit_width_change()

    def _commit_width_change(self) -> None:
        val = self.width_slider.value()
        self.stroke_width = val
        self.config.set("editor_default_width", val)
        if self.selected_item_idx is not None:
            if self.doc.update_item_style(self.selected_item_idx, width=val):
                self._refresh_canvas()

    def _on_intensity_preview(self, val: int) -> None:
        self.redact_intensity = val
        self.intensity_lbl.setText(f"モザイク/ぼかし強度: {val}")
        if not self.intensity_slider.isSliderDown():
            self._commit_intensity_change()

    def _commit_intensity_change(self) -> None:
        val = self.intensity_slider.value()
        self.redact_intensity = val
        self.config.set("editor_default_intensity", val)
        if self.selected_item_idx is not None:
            if self.doc.update_item_style(self.selected_item_idx, intensity=val):
                self._refresh_canvas()

    def nativeEvent(self, eventType, message):
        handled, res = handle_frameless_resize_native_event(self, eventType, message)
        if handled:
            return True, res
        return super().nativeEvent(eventType, message)

    def reload_presets(self) -> None:
        current_key = self.preset_combo.currentData() or self.config.get("active_export_preset", "discord_8mb")
        self.preset_combo.blockSignals(True)
        self.preset_combo.clear()
        presets = self.config.get("export_presets", {})
        for key, info in presets.items():
            self.preset_combo.addItem(info.get("label", key), key)
        idx = self.preset_combo.findData(current_key)
        if idx >= 0:
            self.preset_combo.setCurrentIndex(idx)
        self.preset_combo.blockSignals(False)
        for child in list(self._child_editors):
            if shiboken6.isValid(child):
                child.reload_presets()

    def refresh_theme_icons(self) -> None:
        self.title_bar.refresh_icons()
        for btn, icon_name in self._themed_icon_buttons:
            if shiboken6.isValid(btn):
                btn.setIcon(svg_icon(icon_name))
        for child in list(self._child_editors):
            if shiboken6.isValid(child):
                child.refresh_theme_icons()

    def _request_new_capture(self, action: str = "normal") -> None:
        if self._on_new_capture is not None:
            try:
                self._on_new_capture(action, self)
            except TypeError:
                self._on_new_capture(action)

    def open_history(self) -> None:
        if self._on_open_history is not None:
            try:
                self._on_open_history(self)
            except TypeError:
                self._on_open_history()

    def open_settings(self) -> None:
        if self._on_open_settings is not None:
            try:
                self._on_open_settings(self)
            except TypeError:
                self._on_open_settings()
            return
        from .settings_dialog import SettingsDialog

        dlg = SettingsDialog(self.config, self)
        if dlg.exec() == QDialog.DialogCode.Accepted:
            self.refresh_theme_icons()
            self.reload_presets()
            self._toast("設定を保存しました")

    def _spawn_child_editor(self, img: Image.Image, app_name: str) -> None:
        ed = EditorWindow(
            img,
            self.config,
            app_name=app_name,
            on_new_capture=self._on_new_capture,
            on_open_settings=self._on_open_settings,
            on_open_history=self._on_open_history,
        )
        ed.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose, True)
        self._child_editors.append(ed)
        ed.destroyed.connect(lambda _obj=None, w=ed: self._remove_child_editor(w))
        ed.show()
        ed.raise_()

    def _remove_child_editor(self, ed: "EditorWindow") -> None:
        try:
            self._child_editors.remove(ed)
        except ValueError:
            pass

    def _bind_shortcuts(self) -> None:
        QShortcut(QKeySequence("Ctrl+Z"), self, self.undo)
        QShortcut(QKeySequence("Ctrl+Y"), self, self.redo)
        QShortcut(QKeySequence("Ctrl+C"), self, self.copy_raw_image)
        QShortcut(QKeySequence("Ctrl+Shift+C"), self, self.copy_with_preset)
        QShortcut(QKeySequence("Ctrl+S"), self, self.save_auto)
        QShortcut(QKeySequence("Ctrl+D"), self, self.duplicate_selected_annotation)
        QShortcut(QKeySequence("Ctrl+V"), self, self.open_from_clipboard)
        QShortcut(QKeySequence("Ctrl+N"), self, lambda: self._request_new_capture("normal"))
        QShortcut(QKeySequence("Ctrl+H"), self, self.open_history)
        QShortcut(QKeySequence("Ctrl+,"), self, self.open_settings)
        QShortcut(QKeySequence("Ctrl++"), self, lambda: self.canvas.set_zoom(self.canvas.zoom * 1.15))
        QShortcut(QKeySequence("Ctrl+-"), self, lambda: self.canvas.set_zoom(self.canvas.zoom / 1.15))
        QShortcut(QKeySequence("Ctrl+0"), self, lambda: self.canvas.set_zoom(1.0))

        self._preset_by_key: dict[str, dict] = {}
        for preset in self.config.get("annotation_presets", []):
            key = str(preset.get("key", ""))
            if key:
                self._preset_by_key[key] = preset

    def dragEnterEvent(self, event: QDragEnterEvent) -> None:
        if event.mimeData().hasUrls():
            for url in event.mimeData().urls():
                if url.isLocalFile() and Path(url.toLocalFile()).suffix.lower() in (
                    ".png", ".jpg", ".jpeg", ".webp", ".bmp",
                ):
                    event.acceptProposedAction()
                    if hasattr(self, "_drop_overlay"):
                        self._drop_overlay.show_over_parent()
                    return

    def dragLeaveEvent(self, event) -> None:
        if hasattr(self, "_drop_overlay"):
            self._drop_overlay.hide()
        super().dragLeaveEvent(event)

    def dropEvent(self, event: QDropEvent) -> None:
        if hasattr(self, "_drop_overlay"):
            self._drop_overlay.hide()
        for url in event.mimeData().urls():
            if not url.isLocalFile():
                continue
            p = Path(url.toLocalFile())
            if p.suffix.lower() in (".png", ".jpg", ".jpeg", ".webp", ".bmp"):
                try:
                    img = Image.open(p).convert("RGB")
                    self._spawn_child_editor(img, p.stem)
                except Exception as exc:
                    QMessageBox.warning(self, "画像読込エラー", str(exc))

    def open_from_clipboard(self) -> None:
        qimg = QApplication.clipboard().image()
        if qimg.isNull():
            self._toast("クリップボードに画像がありません")
            return
        qimg = qimg.convertToFormat(qimg.Format.Format_RGBA8888)
        ptr = qimg.constBits()
        img = Image.frombytes("RGBA", (qimg.width(), qimg.height()), bytes(ptr)).convert("RGB")
        self._spawn_child_editor(img, "Clipboard")

    def keyPressEvent(self, event: QKeyEvent) -> None:
        focused = QApplication.focusWidget()
        in_text_input = isinstance(focused, (QAbstractSpinBox, QLineEdit, QTextEdit, QPlainTextEdit))

        if event.key() == Qt.Key.Key_Space and not in_text_input and not event.isAutoRepeat():
            self.canvas.space_held = True
            self.canvas.setCursor(Qt.CursorShape.OpenHandCursor)
            event.accept()
            return
        if event.key() == Qt.Key.Key_Backslash and not in_text_input and not event.isAutoRepeat():
            self._set_compare_original(True)
            event.accept()
            return

        if not in_text_input:
            if self.active_tool == "crop":
                if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
                    self.apply_interactive_crop()
                    event.accept()
                    return
                if event.key() == Qt.Key.Key_Escape:
                    self.cancel_interactive_crop()
                    event.accept()
                    return
            if event.key() in (Qt.Key.Key_Delete, Qt.Key.Key_Backspace) and self.selected_item_idx is not None:
                self.delete_selected_annotation()
                event.accept()
                return
            if self.selected_item_idx is not None and event.key() in (
                Qt.Key.Key_Left,
                Qt.Key.Key_Right,
                Qt.Key.Key_Up,
                Qt.Key.Key_Down,
            ):
                step = 10 if (event.modifiers() & Qt.KeyboardModifier.ShiftModifier) else 1
                dx = -step if event.key() == Qt.Key.Key_Left else (step if event.key() == Qt.Key.Key_Right else 0)
                dy = -step if event.key() == Qt.Key.Key_Up else (step if event.key() == Qt.Key.Key_Down else 0)
                self.move_annotation(self.selected_item_idx, dx, dy)
                event.accept()
                return
            if event.modifiers() in (Qt.KeyboardModifier.NoModifier, Qt.KeyboardModifier.KeypadModifier):
                preset = self._preset_by_key.get(event.text())
                if preset is not None:
                    self.apply_annotation_preset(preset)
                    event.accept()
                    return
        super().keyPressEvent(event)

    def keyReleaseEvent(self, event: QKeyEvent) -> None:
        if event.key() == Qt.Key.Key_Space and not event.isAutoRepeat():
            self.canvas.space_held = False
            self.canvas.setCursor(Qt.CursorShape.ArrowCursor)
        elif event.key() == Qt.Key.Key_Backslash and not event.isAutoRepeat():
            self._set_compare_original(False)
        super().keyReleaseEvent(event)

    def closeEvent(self, event) -> None:
        if self._dirty_since_export and self.doc.is_modified and self.config.get("confirm_unsaved_close", True):
            ans = QMessageBox.question(
                self,
                "未保存の変更",
                "保存またはコピーされていない編集があります。このまま閉じますか？",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            )
            if ans != QMessageBox.StandardButton.Yes:
                event.ignore()
                return
        self._ocr_pulse_timer.stop()
        self._est_size_timer.stop()
        self._palette_timer.stop()
        if self._ocr_thread is not None and self._ocr_thread.isRunning():
            self._ocr_thread.quit()
            self._ocr_thread.wait(3000)
        self._save_window_geometry()
        super().closeEvent(event)

    def apply_annotation_preset(self, preset: dict) -> None:
        self.stroke_color = str(preset.get("color", "#FF3B30"))
        self.stroke_width = int(preset.get("width", 3))
        self.font_size = int(preset.get("font_size", 18))
        self.font_bold = bool(preset.get("bold", True))
        if hasattr(self, "font_slider"):
            self.font_slider.blockSignals(True)
            self.font_slider.setValue(self.font_size)
            self.font_slider.blockSignals(False)
            self.font_lbl.setText(f"文字: {self.font_size} px")
        self._sync_width_ui(self.stroke_width)
        self._refresh_color_btn()
        self.select_tool(str(preset.get("tool", "arrow")))
        self._toast(f"プリセット [{preset.get('key')}] {preset.get('name')}")

    def select_tool(self, tool_id: str) -> None:
        self.active_tool = tool_id
        for tid, btn in self._tool_buttons.items():
            btn.setChecked(tid == tool_id)
        if tool_id != "select":
            self.set_selected_item(None)
        if tool_id == "crop":
            self.canvas.start_crop_mode()
            self.crop_bar.setVisible(True)
        else:
            self.canvas.clear_crop_mode()
            if hasattr(self, "crop_bar"):
                self.crop_bar.setVisible(False)
        QTimer.singleShot(0, self._reposition_zoom_pill)
        self._update_status()

    def apply_interactive_crop(self) -> None:
        cr = self.canvas.crop_rect_base
        if cr is None:
            return
        x0, y0, x1, y1 = min(cr[0], cr[2]), min(cr[1], cr[3]), max(cr[0], cr[2]), max(cr[1], cr[3])
        rect = Rect(x0, y0, x1 - x0, y1 - y0)
        if rect.w < 8 or rect.h < 8:
            self._toast("トリミング範囲が小さすぎます")
            return
        if self.doc.crop(rect):
            self.selected_item_idx = None
            self.canvas.clear_crop_mode()
            self.crop_bar.setVisible(False)
            self._refresh_canvas()
            self.select_tool("select")
            self._toast(f"トリミング完了: {rect.w}×{rect.h} px（Ctrl+Z で元に戻せます）")

    def cancel_interactive_crop(self) -> None:
        self.canvas.clear_crop_mode()
        self.crop_bar.setVisible(False)
        self.select_tool("select")

    def set_selected_item(self, idx: int | None) -> None:
        self.selected_item_idx = idx
        self._sync_inspector_controls()
        self.canvas.update()

    def _refresh_color_btn(self) -> None:
        self.color_btn.setStyleSheet(
            f"background-color: {self.stroke_color}; color: #ffffff; font-weight: bold; "
            f"border-radius: 8px; border: 1px solid rgba(255,255,255,120);"
        )

    def _apply_stroke_color(self, hex_color: str) -> None:
        self.stroke_color = hex_color.upper()
        self.config.set("editor_default_color", self.stroke_color)
        self._refresh_color_btn()
        if self.selected_item_idx is not None:
            if self.doc.update_item_style(self.selected_item_idx, color=self.stroke_color):
                self._refresh_canvas()

    def _pick_color(self) -> None:
        menu = QMenu(self)
        quick_colors = [
            ("レッド", "#FF3B30"),
            ("オレンジ", "#FF9500"),
            ("イエロー", "#FFCC00"),
            ("グリーン", "#34C759"),
            ("シアン", "#38BDF8"),
            ("ブルー", "#0A84FF"),
            ("パープル", "#AF52DE"),
            ("ホワイト", "#FFFFFF"),
            ("ブラック", "#0F172A"),
        ]
        for label, hex_col in quick_colors:
            pm = QPixmap(14, 14)
            pm.fill(QColor(hex_col))
            act = menu.addAction(QIcon(pm), f"{label} ({hex_col})")
            act.triggered.connect(lambda _c=False, h=hex_col: self._apply_stroke_color(h))
        menu.addSeparator()
        act_custom = menu.addAction("カスタム色を選択...")
        act_custom.triggered.connect(self._pick_custom_color_dialog)
        menu.exec(self.color_btn.mapToGlobal(QPoint(0, self.color_btn.height() + 2)))

    def _pick_custom_color_dialog(self) -> None:
        col = QColorDialog.getColor(QColor(self.stroke_color), self, "色を選択")
        if col.isValid():
            self._apply_stroke_color(col.name())

    def _update_status(self) -> None:
        img = self.current_image
        pct = int(round(self.canvas.zoom * 100))
        if hasattr(self, "zoom_pct_btn"):
            self.zoom_pct_btn.setText(f"{pct}%")
        tool_labels = {
            "select": "選択",
            "arrow": "矢印",
            "rect": "枠線",
            "ellipse": "楕円",
            "callout": "吹き出し",
            "pen": "ペン",
            "highlighter": "蛍光ペン",
            "text": "テキスト",
            "mosaic": "モザイク",
            "mosaic_brush": "塗モザイク",
            "blur": "ぼかし",
            "black": "黒塗り",
            "spotlight": "スポット",
            "crop": "切り抜き",
        }
        if hasattr(self, "_chip_size"):
            self._chip_size.setText(f"サイズ {img.width}×{img.height} px")
            self._chip_zoom.setText(f"表示 {pct}%")
            self._chip_tool.setText(f"ツール: {tool_labels.get(self.active_tool, self.active_tool)}")
            self._chip_annot.setText(f"注釈 {len(self.doc.items)}件")
            self._chip_hist.setText(f"履歴 {self.doc.history_index + 1}/{self.doc.history_length}")

    def undo(self) -> None:
        if self.doc.undo():
            self._refresh_canvas()

    def redo(self) -> None:
        if self.doc.redo():
            self._refresh_canvas()

    def move_annotation(self, idx: int, dx: int, dy: int) -> None:
        self.doc.move_item(idx, dx, dy)
        self._refresh_canvas()

    def resize_annotation(self, idx: int, x0: int, y0: int, x1: int, y1: int) -> None:
        self.doc.resize_item(idx, x0, y0, x1, y1)
        self._refresh_canvas()

    def duplicate_selected_annotation(self) -> None:
        if self.selected_item_idx is None:
            return
        new_idx = self.doc.duplicate_item(self.selected_item_idx)
        if new_idx is not None:
            self.selected_item_idx = new_idx
            self._refresh_canvas()

    def delete_selected_annotation(self) -> None:
        if self.selected_item_idx is None:
            return
        if self.doc.delete_item(self.selected_item_idx):
            self.selected_item_idx = None
            self._refresh_canvas()

    def edit_annotation_text(self, idx: int) -> None:
        if not (0 <= idx < len(self.doc.items)):
            return
        item = self.doc.items[idx]
        text, ok = QInputDialog.getMultiLineText(self, "テキスト編集", "テキスト内容:", item.text)
        if ok:
            cleaned = text.strip()
            if not cleaned and item.kind == "text":
                self.doc.delete_item(idx)
                self.selected_item_idx = None
            else:
                self.doc.update_item_text(idx, cleaned)
            self._refresh_canvas()

    def apply_text_at(self, pos: tuple[int, int]) -> None:
        text, ok = QInputDialog.getMultiLineText(self, "テキスト貼り付け", "挿入するテキスト:")
        if not ok or not text.strip():
            return
        item = AnnotationItem(
            kind="text",
            x0=pos[0],
            y0=pos[1],
            x1=pos[0],
            y1=pos[1],
            color=self.stroke_color,
            width=self.stroke_width,
            text=text.strip(),
            font_size=self.font_size,
            bold=self.font_bold,
            outline=self.text_outline,
        )
        idx = self.doc.add_item(item)
        self.set_selected_item(idx)
        self._refresh_canvas()

    def commit_freehand_action(self, points: list[tuple[int, int]]) -> None:
        if len(points) < 2:
            return
        xs = [p[0] for p in points]
        ys = [p[1] for p in points]
        item = AnnotationItem(
            kind=self.active_tool,
            x0=min(xs),
            y0=min(ys),
            x1=max(xs),
            y1=max(ys),
            color=self.stroke_color,
            width=self.stroke_width,
            intensity=self.redact_intensity,
            brush_mode=self.brush_mode,
            points=points,
        )
        idx = self.doc.add_item(item)
        self.set_selected_item(idx)
        self._refresh_canvas()

    def commit_drag_action(self, p0: tuple[int, int], p1: tuple[int, int]) -> None:
        w, h = abs(p1[0] - p0[0]), abs(p1[1] - p0[1])
        if w < 3 and h < 3:
            return

        tool = self.active_tool
        text_val = ""
        if tool == "rect_text":
            text, ok = QInputDialog.getMultiLineText(self, "枠＋太字テキスト", "ラベルテキスト:")
            if ok:
                text_val = text.strip()
        elif tool == "callout":
            text, ok = QInputDialog.getMultiLineText(self, "吹き出しテキスト", "吹き出しの内容:")
            if not ok:
                return
            text_val = text.strip()

        item = AnnotationItem(
            kind=tool,
            x0=p0[0],
            y0=p0[1],
            x1=p1[0],
            y1=p1[1],
            color=self.stroke_color,
            width=self.stroke_width,
            text=text_val,
            font_size=self.font_size,
            bold=self.font_bold,
            outline=self.text_outline,
            intensity=self.redact_intensity,
            tail_dir=self.callout_tail_dir,
        )
        idx = self.doc.add_item(item)
        self.set_selected_item(idx)
        self._refresh_canvas()

    def run_auto_trim(self) -> None:
        if self.doc.auto_trim_margins():
            self.selected_item_idx = None
            self._refresh_canvas()
            self._toast("周囲の単色余白を自動トリムしました")
        else:
            self._toast("トリム可能な単色余白は見つかりませんでした")

    def run_expand_canvas(self) -> None:
        self.doc.expand_canvas(40)
        self._refresh_canvas()
        self._toast("キャンバス余白を上下左右に +40px 拡張しました（Ctrl+Z で元に戻せます）")

    def _tick_ocr_pulse(self) -> None:
        self._ocr_pulse_step = (self._ocr_pulse_step + 1) % 4
        dots = "." * (self._ocr_pulse_step % 3 + 1)
        target_btn = self.btn_auto_redact if self._ocr_active_kind == "redact" else self.btn_ocr
        base = "機密解析中" if self._ocr_active_kind == "redact" else "OCR解析中"
        target_btn.setText(f"{base}{dots}")
        alpha = 90 if self._ocr_pulse_step % 2 == 0 else 45
        target_btn.setStyleSheet(
            f"background-color: rgba(56, 189, 248, {alpha}); border: 1px solid rgba(56, 189, 248, 190);"
        )

    def _start_async_ocr(self, task_kind: str) -> None:
        self._ocr_pulse_timer.stop()
        self._est_size_timer.stop()
        self._palette_timer.stop()
        if self._ocr_thread is not None and self._ocr_thread.isRunning():
            return
        self.btn_ocr.setEnabled(False)
        self.btn_auto_redact.setEnabled(False)
        self._ocr_active_kind = task_kind
        self._ocr_pulse_step = 0
        self._tick_ocr_pulse()
        self._ocr_pulse_timer.start()
        self.statusBar().showMessage("Windows OCR をバックグラウンド実行中...")

        lang_val = self.ocr_lang_combo.currentData()
        lang_tag = None if lang_val == "auto" else str(lang_val)

        self._ocr_thread = QThread(self)
        self._ocr_worker = _OcrWorker(self.doc.active_base_image, lang_tag=lang_tag, task_kind=task_kind)
        self._ocr_worker.moveToThread(self._ocr_thread)
        self._ocr_worker.finished.connect(self._on_async_ocr_finished, Qt.ConnectionType.QueuedConnection)
        self._ocr_thread.started.connect(self._ocr_worker.run)
        self._ocr_thread.start()

    def _on_async_ocr_finished(self, ocr_res: OcrResult, task_kind: str) -> None:
        if self._ocr_thread is not None:
            t = self._ocr_thread
            self._ocr_thread = None
            t.quit()
            t.wait(3000)
            t.deleteLater()
        if self._ocr_worker is not None:
            w = self._ocr_worker
            self._ocr_worker = None
            w.deleteLater()

        self._ocr_pulse_timer.stop()
        self.btn_ocr.setText("OCR / 表")
        self.btn_ocr.setStyleSheet("")
        self.btn_auto_redact.setText("自動機密マスク (OCR)")
        self.btn_auto_redact.setStyleSheet("")
        self.btn_ocr.setEnabled(True)
        self.btn_auto_redact.setEnabled(True)

        if ocr_res.error:
            QMessageBox.warning(self, "OCRエラー", ocr_res.error)
            return

        if task_kind == "redact":
            matches = detect_sensitive_boxes(
                ocr_res,
                patterns=self.config.get("redact_patterns"),
                ng_words=self.config.get("ng_words"),
            )
            if not matches:
                self._toast("機密情報（メール・IP・APIキー・NGワード）は検出されませんでした")
                return
            mode = self.config.get("redact_mode", "mosaic")
            new_items = [
                AnnotationItem(
                    kind=mode,
                    x0=m.rect.x,
                    y0=m.rect.y,
                    x1=m.rect.right,
                    y1=m.rect.bottom,
                    intensity=self.redact_intensity,
                )
                for m in matches
            ]
            self.doc.add_items(new_items)
            self._refresh_canvas()
            summary = ", ".join(sorted({m.category for m in matches}))
            self._toast(f"自動機密マスク完了: {len(matches)}件 ({summary})")
        else:
            if not ocr_res.full_text.strip():
                self._toast("画像からテキストが検出されませんでした")
                return
            QApplication.clipboard().setText(ocr_res.full_text)
            dlg = OcrResultDialog(ocr_res, self)
            dlg.exec()

    def run_auto_redact(self) -> None:
        self._start_async_ocr("redact")

    def run_ocr_dialog(self) -> None:
        self._start_async_ocr("dialog")

    def run_qr_decode(self) -> None:
        results = decode_qr_codes(self.doc.active_base_image)
        if not results:
            self._toast("画像内にQRコードが見つかりませんでした")
            return
        first = results[0]
        QApplication.clipboard().setText(first.data)
        if first.is_url:
            ans = QMessageBox.question(
                self,
                "QRコード検出（クリップボードにコピー済み）",
                f"URLを検出しました:\n{first.data}\n\nこのままブラウザで開きますか？",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            )
            if ans == QMessageBox.StandardButton.Yes:
                webbrowser.open(first.data)
        else:
            all_text = "\n".join(r.data for r in results)
            QApplication.clipboard().setText(all_text)
            QMessageBox.information(self, "QRコード検出（コピー済み）", f"読み取り内容:\n{all_text}")

    def copy_raw_image(self) -> None:
        QApplication.clipboard().setPixmap(pil_to_qpixmap(self.current_image))
        self._dirty_since_export = False
        self._update_dirty_indicator()
        self._toast("原寸画像をクリップボードにコピーしました")

    def copy_with_preset(self) -> None:
        preset_key = self.preset_combo.currentData()
        presets = self.config.get("export_presets", {})
        preset = presets.get(preset_key, {})
        self.config.set("active_export_preset", preset_key)

        try:
            data, resized, ext = compress_and_resize(
                self.current_image,
                max_edge=int(preset.get("max_edge", 0)),
                fmt=str(preset.get("format", "png")),
                max_mb=float(preset.get("max_mb", 0.0)),
                quality=int(preset.get("quality", 88)),
            )

            tmp_dir = Path(tempfile.gettempdir()) / "SnipexClipboard"
            tmp_dir.mkdir(parents=True, exist_ok=True)
            tmp_path = tmp_dir / f"snipex_clip_{int(time.time() * 1000)}.{ext}"
            tmp_path.write_bytes(data)
        except Exception as exc:
            QMessageBox.warning(self, "圧縮コピーエラー", f"画像の書き出しに失敗しました:\n{exc}")
            return

        try:
            old_files = sorted(tmp_dir.glob("snipex_clip_*.*"), key=lambda p: p.stat().st_mtime, reverse=True)
            for old in old_files[5:]:
                try:
                    old.unlink()
                except OSError:
                    pass
        except OSError:
            pass

        mime = QMimeData()
        mime.setUrls([QUrl.fromLocalFile(str(tmp_path))])
        mime.setImageData(pil_to_qpixmap(resized).toImage())
        QApplication.clipboard().setMimeData(mime)

        self._dirty_since_export = False
        self._update_dirty_indicator()
        kb = len(data) / 1024.0
        size_str = f"{kb:.1f} KB" if kb < 1024 else f"{kb / 1024.0:.2f} MB"
        self._toast(f"圧縮コピー完了: {resized.width}×{resized.height} ({ext.upper()}, {size_str})")

    def save_auto(self) -> None:
        preset_key = self.preset_combo.currentData()
        if preset_key:
            self.config.set("active_export_preset", preset_key)
        presets = self.config.get("export_presets", {})
        preset = presets.get(preset_key)
        try:
            out_path, data = save_image_auto(
                self.current_image,
                save_dir=self.config.get("save_dir"),
                pattern=self.config.get("filename_pattern", "{date}_{time}_{app}"),
                app_name=self.app_name,
                preset=preset,
                subfolder_mode=str(self.config.get("subfolder_mode", "none")),
            )
        except Exception as exc:
            QMessageBox.warning(self, "自動保存エラー", f"ファイルを保存できませんでした:\n{exc}")
            return
        self._last_saved_path = out_path
        self._dirty_since_export = False
        self._update_dirty_indicator()
        kb = len(data) / 1024.0
        self._toast(f"保存完了: {out_path.name} ({kb:.1f} KB)", action_text="開く", on_action=self.open_save_folder)

    def save_as(self) -> None:
        path_str, _ = QFileDialog.getSaveFileName(
            self,
            "名前を付けて保存",
            str(Path(self.config.get("save_dir")) / f"{self.app_name}.png"),
            "PNG (*.png);;WebP (*.webp);;JPEG (*.jpg)",
        )
        if not path_str:
            return
        p = Path(path_str)
        ext = p.suffix.lstrip(".").lower() or "png"
        try:
            data, _img, _ext = compress_and_resize(self.current_image, fmt=ext, quality=90)
            p.write_bytes(data)
        except Exception as exc:
            QMessageBox.warning(self, "保存エラー", f"ファイルを保存できませんでした:\n{exc}")
            return
        self._last_saved_path = p
        self._dirty_since_export = False
        self._update_dirty_indicator()
        self._toast(f"保存完了: {p.name}", action_text="開く", on_action=self.open_save_folder)
