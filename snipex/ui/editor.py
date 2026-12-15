from __future__ import annotations

import tempfile
import time
import webbrowser
from pathlib import Path

from PIL import Image
from PySide6.QtCore import QEvent, QMimeData, QPoint, QPointF, QRect, QRectF, QSize, Qt, QTimer, QUrl
from PySide6.QtGui import (
    QColor,
    QKeyEvent,
    QKeySequence,
    QMouseEvent,
    QPainter,
    QPen,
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
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QLineEdit,
    QMainWindow,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QScrollArea,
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
from ..image_effects import GRADIENT_PRESETS
from ..ocr_engine import (
    OcrResult,
    extract_table_rows,
    run_ocr,
    table_to_csv,
    table_to_markdown,
)
from ..privacy_redact import detect_sensitive_boxes
from ..qr_decoder import decode_qr_codes
from .icons import svg_icon
from .theme import enable_clear_window, pil_to_qpixmap

# Keep backward-compatible alias used by tests
_load_pil_font = load_pil_font


class _ImageCanvas(QWidget):
    """Interactive canvas with vector layer selection/drag, cursor-centered wheel zoom, and panning."""

    def __init__(self, editor: "EditorWindow") -> None:
        super().__init__()
        self.editor = editor
        self.pixmap = pil_to_qpixmap(editor.current_image)
        self.zoom = 1.0

        self.drag_start: QPoint | None = None
        self.drag_end: QPoint | None = None
        self.moving_item_idx: int | None = None
        self.move_start_base: tuple[int, int] | None = None
        self.move_delta_base: tuple[int, int] = (0, 0)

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
        new_zoom = max(0.2, min(5.0, zoom))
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

    def paintEvent(self, _event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.drawPixmap(self.rect(), self.pixmap)

        # Highlight currently selected vector annotation
        sel_idx = self.editor.selected_item_idx
        if sel_idx is not None and 0 <= sel_idx < len(self.editor.doc.items):
            item = self.editor.doc.items[sel_idx]
            ox, oy = self.editor.doc.content_offset
            dx, dy = self.move_delta_base if self.moving_item_idx == sel_idx else (0, 0)
            b = item.bounds()
            r = QRectF(
                (b.x + ox + dx) * self.zoom,
                (b.y + oy + dy) * self.zoom,
                b.w * self.zoom,
                b.h * self.zoom,
            )
            pen = QPen(QColor("#38bdf8"), 2.0, Qt.PenStyle.DashLine)
            painter.setPen(pen)
            painter.setBrush(QColor(56, 189, 248, 28))
            painter.drawRect(r)

        # Live preview while dragging a new annotation
        if self.drag_start is not None and self.drag_end is not None:
            tool = self.editor.active_tool
            color = QColor(self.editor.stroke_color)
            pen = QPen(color, max(2, self.editor.stroke_width))
            if tool in ("mosaic", "blur", "black", "spotlight"):
                pen = QPen(QColor("#38bdf8"), 2, Qt.PenStyle.DashLine)
            painter.setPen(pen)
            painter.setBrush(Qt.BrushStyle.NoBrush)

            if tool == "arrow":
                painter.drawLine(self.drag_start, self.drag_end)
            else:
                rect = QRect(self.drag_start, self.drag_end).normalized()
                painter.drawRect(rect)

        painter.end()

    def wheelEvent(self, event: QWheelEvent) -> None:
        delta = event.angleDelta().y()
        if delta == 0:
            return
        factor = 1.15 if delta > 0 else (1.0 / 1.15)
        vp_pos = self.mapTo(self.editor.scroll_area.viewport(), event.position().toPoint())
        self.set_zoom(self.zoom * factor, anchor_viewport=QPointF(vp_pos))
        event.accept()

    def mousePressEvent(self, event: QMouseEvent) -> None:
        # Middle-button or Space+Left drag -> pan scroll area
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

        pt = event.position().toPoint()
        rx, ry = self._to_rendered_pt(pt)

        if self.editor.active_tool == "select":
            hit = self.editor.doc.hit_test(rx, ry)
            self.editor.set_selected_item(hit)
            if hit is not None:
                self.moving_item_idx = hit
                self.move_start_base = self.editor.doc.rendered_to_base_pt(rx, ry)
                self.move_delta_base = (0, 0)
            self.update()
            return

        if self.editor.active_tool == "text":
            bx, by = self.editor.doc.rendered_to_base_pt(rx, ry)
            self.editor.apply_text_at((bx, by))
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

        if self.moving_item_idx is not None and self.move_start_base is not None:
            rx, ry = self._to_rendered_pt(event.position().toPoint())
            bx, by = self.editor.doc.rendered_to_base_pt(rx, ry)
            self.move_delta_base = (bx - self.move_start_base[0], by - self.move_start_base[1])
            self.update()
            return

        if self.drag_start is not None:
            self.drag_end = event.position().toPoint()
            self.update()

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        if self._panning:
            self._panning = False
            self._pan_last_global = None
            self.setCursor(Qt.CursorShape.OpenHandCursor if self.space_held else Qt.CursorShape.ArrowCursor)
            event.accept()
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
        rx, ry = self._to_rendered_pt(event.position().toPoint())
        hit = self.editor.doc.hit_test(rx, ry)
        if hit is not None:
            item = self.editor.doc.items[hit]
            if item.kind in ("text", "rect_text"):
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
        QTimer.singleShot(1500, lambda b=button, lbl=original_label: b.setText(lbl))


class EditorWindow(QMainWindow):
    def __init__(
        self,
        image: Image.Image,
        config: ConfigManager,
        app_name: str = "Desktop",
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.config = config
        self.app_name = app_name
        self.doc = AnnotationDocument(image)
        self._rendered_image: Image.Image = self.doc.render()
        self.selected_item_idx: int | None = None

        self.active_tool = "arrow"
        self.stroke_color = "#FF3B30"
        self.stroke_width = 4
        self.font_size = 18
        self.font_bold = True

        self.setWindowTitle(f"Snipex Editor - {app_name} ({image.width}×{image.height})")
        self.resize(min(1440, max(1060, image.width + 320)), min(900, max(660, image.height + 160)))

        self._build_ui()
        self._bind_shortcuts()
        self._update_status()
        enable_clear_window(self, mode="acrylic")

    @property
    def current_image(self) -> Image.Image:
        return self._rendered_image

    def _refresh_canvas(self) -> None:
        self._rendered_image = self.doc.render()
        if self.selected_item_idx is not None and self.selected_item_idx >= len(self.doc.items):
            self.selected_item_idx = None
        self.canvas.set_image(self._rendered_image)
        self._sync_inspector_controls()
        self._update_status()

    def _sync_inspector_controls(self) -> None:
        self.frame_chk.blockSignals(True)
        self.frame_chk.setChecked(self.doc.frame_enabled)
        self.frame_chk.blockSignals(False)

        self.grad_combo.blockSignals(True)
        self.grad_combo.setCurrentText(self.doc.frame_preset)
        self.grad_combo.blockSignals(False)

        self.btn_delete_sel.setEnabled(self.selected_item_idx is not None)

    def _build_ui(self) -> None:
        # Minimal top toolbar: drawing tools + selection + undo/redo + zoom + inspector toggle
        tb = QToolBar("ツールバー")
        tb.setMovable(False)
        tb.setIconSize(QSize(17, 17))
        self.addToolBar(Qt.ToolBarArea.TopToolBarArea, tb)

        self._tool_buttons: dict[str, QPushButton] = {}
        tools = [
            ("select", "select", "選択"),
            ("arrow", "arrow", "矢印"),
            ("rect", "rect", "枠線"),
            ("rect_text", "rect_text", "枠+文字"),
            ("text", "text", "テキスト"),
            ("mosaic", "mosaic", "モザイク"),
            ("blur", "blur", "ぼかし"),
            ("black", "blackout", "黒塗り"),
            ("spotlight", "spotlight", "スポット"),
        ]
        for tid, icon_name, label in tools:
            btn = QPushButton(label)
            btn.setIcon(svg_icon(icon_name))
            btn.setCheckable(True)
            btn.clicked.connect(lambda _c=False, t=tid: self.select_tool(t))
            tb.addWidget(btn)
            self._tool_buttons[tid] = btn

        tb.addSeparator()

        self.btn_delete_sel = QPushButton("削除")
        self.btn_delete_sel.setIcon(svg_icon("trash"))
        self.btn_delete_sel.setToolTip("選択中の注釈を削除 (Delete)")
        self.btn_delete_sel.setEnabled(False)
        self.btn_delete_sel.clicked.connect(self.delete_selected_annotation)
        tb.addWidget(self.btn_delete_sel)

        btn_undo = QPushButton("")
        btn_undo.setIcon(svg_icon("undo"))
        btn_undo.setToolTip("元に戻す (Ctrl+Z)")
        btn_undo.clicked.connect(self.undo)
        tb.addWidget(btn_undo)

        btn_redo = QPushButton("")
        btn_redo.setIcon(svg_icon("redo"))
        btn_redo.setToolTip("やり直し (Ctrl+Y)")
        btn_redo.clicked.connect(self.redo)
        tb.addWidget(btn_redo)

        tb.addSeparator()

        btn_zout = QPushButton("")
        btn_zout.setIcon(svg_icon("zoom_out"))
        btn_zout.setToolTip("縮小 (ホイール下)")
        btn_zout.clicked.connect(lambda: self.canvas.set_zoom(self.canvas.zoom / 1.15))
        tb.addWidget(btn_zout)

        btn_zreset = QPushButton("100%")
        btn_zreset.setToolTip("原寸表示 (Ctrl+0)")
        btn_zreset.clicked.connect(lambda: self.canvas.set_zoom(1.0))
        tb.addWidget(btn_zreset)

        btn_zin = QPushButton("")
        btn_zin.setIcon(svg_icon("zoom_in"))
        btn_zin.setToolTip("拡大 (ホイール上)")
        btn_zin.clicked.connect(lambda: self.canvas.set_zoom(self.canvas.zoom * 1.15))
        tb.addWidget(btn_zin)

        tb.addSeparator()

        self.btn_toggle_panel = QPushButton("パネル")
        self.btn_toggle_panel.setIcon(svg_icon("panel"))
        self.btn_toggle_panel.setCheckable(True)
        self.btn_toggle_panel.setChecked(True)
        self.btn_toggle_panel.clicked.connect(self._toggle_inspector)
        tb.addWidget(self.btn_toggle_panel)

        # Central layout: canvas area (left) + glass inspector sidebar (right)
        central = QWidget()
        root_v = QVBoxLayout(central)
        root_v.setContentsMargins(0, 0, 0, 0)
        root_v.setSpacing(0)

        preset_bar = QLabel(
            "  [1]赤枠+太字  [2]赤矢印  [3]黄枠  [4]青テキスト  [5]緑矢印  |  ホイール:拡大縮小  中ドラッグ/Space+ドラッグ:移動  ダブルクリック:文字編集  Del:削除"
        )
        preset_bar.setStyleSheet(
            "background-color: rgba(255, 255, 255, 10); color: #bae6fd; "
            "border-bottom: 1px solid rgba(255, 255, 255, 24); padding: 5px 10px; font-size: 11px;"
        )
        root_v.addWidget(preset_bar)

        body_h = QHBoxLayout()
        body_h.setContentsMargins(0, 0, 0, 0)
        body_h.setSpacing(0)

        self.scroll_area = QScrollArea()
        self.scroll_area.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.canvas = _ImageCanvas(self)
        self.scroll_area.setWidget(self.canvas)
        body_h.addWidget(self.scroll_area, 1)

        self.inspector = self._build_inspector_panel()
        body_h.addWidget(self.inspector)
        root_v.addLayout(body_h, 1)

        self.setCentralWidget(central)
        self.setStatusBar(QStatusBar())
        self.select_tool("arrow")

    def _build_inspector_panel(self) -> QWidget:
        panel = QFrame()
        panel.setFixedWidth(268)
        panel.setStyleSheet(
            "QFrame { background-color: rgba(255, 255, 255, 10); "
            "border-left: 1px solid rgba(255, 255, 255, 28); }"
        )
        lay = QVBoxLayout(panel)
        lay.setContentsMargins(12, 12, 12, 12)
        lay.setSpacing(12)

        def _sec_title(text: str) -> QLabel:
            lbl = QLabel(text)
            lbl.setStyleSheet("color: #bae6fd; font-size: 11px; font-weight: 700; border: none; background: transparent;")
            return lbl

        # 1. Style
        lay.addWidget(_sec_title("スタイル"))
        style_row = QHBoxLayout()
        self.color_btn = QPushButton("色")
        self.color_btn.setFixedWidth(54)
        self.color_btn.clicked.connect(self._pick_color)
        self._refresh_color_btn()

        self.width_spin = QSpinBox()
        self.width_spin.setRange(1, 20)
        self.width_spin.setValue(self.stroke_width)
        self.width_spin.setPrefix("太さ: ")
        self.width_spin.valueChanged.connect(lambda v: setattr(self, "stroke_width", v))

        style_row.addWidget(self.color_btn)
        style_row.addWidget(self.width_spin, 1)
        lay.addLayout(style_row)

        # 2. Non-destructive beautify frame
        lay.addWidget(_sec_title("背景フレーム装飾（非破壊）"))
        self.frame_chk = QCheckBox("グラデーション背景＋角丸・影")
        self.frame_chk.setChecked(False)
        self.frame_chk.toggled.connect(self._on_frame_changed)
        lay.addWidget(self.frame_chk)

        self.grad_combo = QComboBox()
        for name in GRADIENT_PRESETS.keys():
            self.grad_combo.addItem(name)
        self.grad_combo.setCurrentText("Lavender")
        self.grad_combo.currentTextChanged.connect(self._on_gradient_changed)
        lay.addWidget(self.grad_combo)

        # 3. Smart AI/Local tools
        lay.addWidget(_sec_title("スマート解析・保護"))
        btn_auto_redact = QPushButton("自動機密マスク (OCR)")
        btn_auto_redact.setIcon(svg_icon("shield"))
        btn_auto_redact.setToolTip("メールアドレス・IP・APIキー・NGワードを自動検出してマスク")
        btn_auto_redact.clicked.connect(self.run_auto_redact)
        lay.addWidget(btn_auto_redact)

        ocr_qr_row = QHBoxLayout()
        btn_ocr = QPushButton("OCR / 表")
        btn_ocr.setIcon(svg_icon("ocr"))
        btn_ocr.clicked.connect(self.run_ocr_dialog)

        btn_qr = QPushButton("QR読取")
        btn_qr.setIcon(svg_icon("qr"))
        btn_qr.clicked.connect(self.run_qr_decode)

        ocr_qr_row.addWidget(btn_ocr)
        ocr_qr_row.addWidget(btn_qr)
        lay.addLayout(ocr_qr_row)

        # 4. Export & Compression
        lay.addWidget(_sec_title("圧縮プリセット・出力"))
        self.preset_combo = QComboBox()
        presets = self.config.get("export_presets", {})
        for key, info in presets.items():
            self.preset_combo.addItem(info.get("label", key), key)
        active_key = self.config.get("active_export_preset", "discord_8mb")
        idx = self.preset_combo.findData(active_key)
        if idx >= 0:
            self.preset_combo.setCurrentIndex(idx)
        lay.addWidget(self.preset_combo)

        btn_copy_preset = QPushButton("圧縮してコピー")
        btn_copy_preset.setIcon(svg_icon("copy"))
        btn_copy_preset.setObjectName("primaryBtn")
        btn_copy_preset.clicked.connect(self.copy_with_preset)
        lay.addWidget(btn_copy_preset)

        save_row = QHBoxLayout()
        btn_save = QPushButton("自動保存")
        btn_save.setIcon(svg_icon("save"))
        btn_save.clicked.connect(self.save_auto)

        btn_save_as = QPushButton("別名保存...")
        btn_save_as.clicked.connect(self.save_as)

        save_row.addWidget(btn_save)
        save_row.addWidget(btn_save_as)
        lay.addLayout(save_row)

        lay.addStretch()
        return panel

    def _toggle_inspector(self) -> None:
        self.inspector.setVisible(self.btn_toggle_panel.isChecked())

    def _on_frame_changed(self, checked: bool) -> None:
        self.doc.set_frame(checked, self.grad_combo.currentText())
        self._refresh_canvas()

    def _on_gradient_changed(self, preset_name: str) -> None:
        if not self.frame_chk.isChecked():
            self.frame_chk.setChecked(True)
            return
        self.doc.set_frame(True, preset_name)
        self._refresh_canvas()

    def _bind_shortcuts(self) -> None:
        QShortcut(QKeySequence("Ctrl+Z"), self, self.undo)
        QShortcut(QKeySequence("Ctrl+Y"), self, self.redo)
        QShortcut(QKeySequence("Ctrl+C"), self, self.copy_raw_image)
        QShortcut(QKeySequence("Ctrl+Shift+C"), self, self.copy_with_preset)
        QShortcut(QKeySequence("Ctrl+S"), self, self.save_auto)
        QShortcut(QKeySequence("Ctrl++"), self, lambda: self.canvas.set_zoom(self.canvas.zoom * 1.15))
        QShortcut(QKeySequence("Ctrl+-"), self, lambda: self.canvas.set_zoom(self.canvas.zoom / 1.15))
        QShortcut(QKeySequence("Ctrl+0"), self, lambda: self.canvas.set_zoom(1.0))

        self._preset_by_key: dict[str, dict] = {}
        for preset in self.config.get("annotation_presets", []):
            key = str(preset.get("key", ""))
            if key:
                self._preset_by_key[key] = preset

    def keyPressEvent(self, event: QKeyEvent) -> None:
        focused = QApplication.focusWidget()
        in_text_input = isinstance(focused, (QAbstractSpinBox, QLineEdit, QTextEdit, QPlainTextEdit))

        if event.key() == Qt.Key.Key_Space and not in_text_input and not event.isAutoRepeat():
            self.canvas.space_held = True
            self.canvas.setCursor(Qt.CursorShape.OpenHandCursor)
            event.accept()
            return

        if not in_text_input:
            if event.key() in (Qt.Key.Key_Delete, Qt.Key.Key_Backspace) and self.selected_item_idx is not None:
                self.delete_selected_annotation()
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
        super().keyReleaseEvent(event)

    def apply_annotation_preset(self, preset: dict) -> None:
        self.stroke_color = str(preset.get("color", "#FF3B30"))
        self.stroke_width = int(preset.get("width", 3))
        self.font_size = int(preset.get("font_size", 18))
        self.font_bold = bool(preset.get("bold", True))
        self.width_spin.setValue(self.stroke_width)
        self._refresh_color_btn()
        self.select_tool(str(preset.get("tool", "arrow")))
        self.statusBar().showMessage(f"プリセット適用: [{preset.get('key')}] {preset.get('name')}", 3000)

    def select_tool(self, tool_id: str) -> None:
        self.active_tool = tool_id
        for tid, btn in self._tool_buttons.items():
            btn.setChecked(tid == tool_id)
        if tool_id != "select":
            self.set_selected_item(None)
        self._update_status()

    def set_selected_item(self, idx: int | None) -> None:
        self.selected_item_idx = idx
        self.btn_delete_sel.setEnabled(idx is not None)
        self.canvas.update()

    def _refresh_color_btn(self) -> None:
        self.color_btn.setStyleSheet(
            f"background-color: {self.stroke_color}; color: #ffffff; font-weight: bold; "
            f"border-radius: 8px; border: 1px solid rgba(255,255,255,100);"
        )

    def _pick_color(self) -> None:
        col = QColorDialog.getColor(QColor(self.stroke_color), self, "色を選択")
        if col.isValid():
            self.stroke_color = col.name().upper()
            self._refresh_color_btn()

    def _update_status(self) -> None:
        img = self.current_image
        pct = int(round(self.canvas.zoom * 100))
        self.statusBar().showMessage(
            f"サイズ: {img.width} × {img.height} px  |  表示: {pct}%  |  ツール: {self.active_tool}  |  注釈: {len(self.doc.items)}件  |  履歴: {self.doc.history_index + 1}/{self.doc.history_length}"
        )

    def undo(self) -> None:
        if self.doc.undo():
            self._refresh_canvas()

    def redo(self) -> None:
        if self.doc.redo():
            self._refresh_canvas()

    def move_annotation(self, idx: int, dx: int, dy: int) -> None:
        self.doc.move_item(idx, dx, dy)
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
            self.doc.update_item_text(idx, text.strip())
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
        )
        idx = self.doc.add_item(item)
        self.set_selected_item(idx)
        self._refresh_canvas()

    def run_auto_redact(self) -> None:
        self.statusBar().showMessage("ローカルOCRで機密情報をスキャン中...")
        QApplication.processEvents()
        ocr_res = run_ocr(self.doc.base_image)
        if ocr_res.error:
            QMessageBox.warning(self, "OCRエラー", ocr_res.error)
            return

        matches = detect_sensitive_boxes(
            ocr_res,
            patterns=self.config.get("redact_patterns"),
            ng_words=self.config.get("ng_words"),
        )
        if not matches:
            self.statusBar().showMessage("機密情報（メール・IP・APIキー・NGワード）は検出されませんでした。", 4000)
            return

        mode = self.config.get("redact_mode", "mosaic")
        new_items = [
            AnnotationItem(
                kind=mode,
                x0=m.rect.x,
                y0=m.rect.y,
                x1=m.rect.right,
                y1=m.rect.bottom,
            )
            for m in matches
        ]
        self.doc.add_items(new_items)
        self._refresh_canvas()
        summary = ", ".join(sorted({m.category for m in matches}))
        self.statusBar().showMessage(
            f"自動機密マスク完了: {len(matches)} 件（{summary}）を {mode} 化しました。", 5000
        )

    def run_ocr_dialog(self) -> None:
        self.statusBar().showMessage("Windows OCR 実行中...")
        QApplication.processEvents()
        res = run_ocr(self.doc.base_image)
        if res.error:
            QMessageBox.warning(self, "OCRエラー", res.error)
            return
        if not res.full_text.strip():
            self.statusBar().showMessage("画像からテキストが検出されませんでした。", 3500)
            return
        QApplication.clipboard().setText(res.full_text)
        dlg = OcrResultDialog(res, self)
        dlg.exec()

    def run_qr_decode(self) -> None:
        results = decode_qr_codes(self.doc.base_image)
        if not results:
            self.statusBar().showMessage("画像内にQRコードが見つかりませんでした。", 3500)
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
        self.statusBar().showMessage("原寸画像をクリップボードにコピーしました。", 3000)

    def copy_with_preset(self) -> None:
        preset_key = self.preset_combo.currentData()
        presets = self.config.get("export_presets", {})
        preset = presets.get(preset_key, {})
        self.config.set("active_export_preset", preset_key)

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

        kb = len(data) / 1024.0
        size_str = f"{kb:.1f} KB" if kb < 1024 else f"{kb / 1024.0:.2f} MB"
        self.statusBar().showMessage(
            f"圧縮コピー完了: {resized.width}×{resized.height} ({ext.upper()}, {size_str})",
            5000,
        )

    def save_auto(self) -> None:
        preset_key = self.preset_combo.currentData()
        presets = self.config.get("export_presets", {})
        preset = presets.get(preset_key)
        out_path, data = save_image_auto(
            self.current_image,
            save_dir=self.config.get("save_dir"),
            pattern=self.config.get("filename_pattern", "{date}_{time}_{app}"),
            app_name=self.app_name,
            preset=preset,
        )
        kb = len(data) / 1024.0
        self.statusBar().showMessage(f"保存完了: {out_path} ({kb:.1f} KB)", 6000)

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
        data, _img, _ext = compress_and_resize(self.current_image, fmt=ext, quality=90)
        p.write_bytes(data)
        self.statusBar().showMessage(f"保存完了: {p}", 5000)
