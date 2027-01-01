from __future__ import annotations

import io
import os
import threading
import time
import webbrowser
from pathlib import Path

from PIL import Image
import shiboken6
from PySide6.QtCore import QObject, QPoint, QRect, QSize, Qt, QTimer, Signal
from PySide6.QtGui import (
    QColor,
    QDragEnterEvent,
    QDropEvent,
    QIcon,
    QKeyEvent,
    QKeySequence,
    QPixmap,
    QShortcut,
)
from PySide6.QtWidgets import (
    QAbstractSpinBox,
    QApplication,
    QColorDialog,
    QComboBox,
    QDialog,
    QFileDialog,
    QFrame,
    QGraphicsDropShadowEffect,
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
    QSizePolicy,
    QStatusBar,
    QTextEdit,
    QToolBar,
    QVBoxLayout,
    QWidget,
)

from ..annotations import AnnotationDocument, AnnotationItem, load_image_for_editor, load_pil_font
from ..config import ConfigManager
from ..constants import TOOL_LABELS
from ..export_manager import compress_and_resize
from ..image_effects import (
    GRADIENT_PRESETS,
    apply_perspective_correction,
    build_clipping_overlay_image,
    compute_wb_from_gray_point,
    extract_dominant_colors,
)
from ..ocr_engine import OcrResult
from ..privacy_redact import detect_face_boxes, detect_sensitive_boxes
from ..qr_decoder import decode_qr_codes
from ..retouch import apply_clone_stroke, apply_local_brush_stroke
from ..win32_utils import Rect
from .canvas import _DotGridViewport, _ImageCanvas
from .clipboard_utils import (
    extract_dropped_image_paths,
    read_clipboard_pil_image,
)
from .editor_ai_mixin import EditorAiMixin, _AiBgRemoveWorker
from .editor_export_mixin import EditorExportMixin
from .editor_inspector import build_editor_inspectors
from .icons import svg_icon
from .resize_dialog import ResizeImageDialog
from .ocr_dialog import OcrResultDialog, _OcrWorker
from .theme import enable_clear_window
from .widgets import (
    DropZoneOverlay,
    FramelessResizeHelper,
    GlassTitleBar,
    GlassToast,
    handle_frameless_resize_native_event,
)
from .worker_utils import BackgroundTaskRunner

# Backward-compatible aliases used by tests and external callers
_load_pil_font = load_pil_font


class _EditorStatusBar(QFrame):
    """Custom frameless status bar avoiding native QStatusBar vertical separators and clipping."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("editorStatusBar")
        self.setFixedHeight(36)
        self._lay = QHBoxLayout(self)
        self._lay.setContentsMargins(10, 4, 16, 6)
        self._lay.setSpacing(6)
        self._msg_lbl = QLabel("")
        self._msg_lbl.setObjectName("mutedLabel")
        self._msg_lbl.setMinimumWidth(0)
        self._lay.addWidget(self._msg_lbl, 1, Qt.AlignmentFlag.AlignVCenter)
        self._clear_timer = QTimer(self)
        self._clear_timer.setSingleShot(True)
        self._clear_timer.timeout.connect(self.clearMessage)

    def addPermanentWidget(self, widget: QWidget) -> None:
        self._lay.addWidget(widget, 0, Qt.AlignmentFlag.AlignVCenter)

    def showMessage(self, text: str, timeout: int = 0) -> None:
        self._msg_lbl.setText(text)
        self._clear_timer.stop()
        if timeout > 0:
            self._clear_timer.start(int(timeout))

    def clearMessage(self) -> None:
        self._clear_timer.stop()
        self._msg_lbl.setText("")

    def currentMessage(self) -> str:
        return self._msg_lbl.text()


class EditorWindow(EditorAiMixin, EditorExportMixin, QMainWindow):
    _est_size_ready = Signal(int, str)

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
        self.pen_outline_enabled = False
        self.pen_style = "normal"
        self.text_custom_outline = False
        self.text_double_outline = False
        self.font_path = ""
        self.outline_color = "#FF5CA8"
        self.outline_width = 3
        self.pen_smoothing = int(config.get("editor_pen_smoothing", 45))
        self.pen_taper = bool(config.get("editor_pen_taper", False))
        self._active_pen_item_idx: int | None = None
        self._pen_base_cache: Image.Image | None = None
        self._est_size_gen = 0
        self._est_size_ready.connect(self._on_est_size_ready)
        self.redact_intensity = int(config.get("editor_default_intensity", 12))
        self.brush_mode = "mosaic"
        self.retouch_mode = "dodge"
        self.retouch_radius = 28
        self.retouch_strength = 0.60
        self.callout_tail_dir = "bl"
        self.arrow_style = "single"
        self.line_style = "solid"
        self.item_opacity = 1.0
        self.item_shadow = False
        self.color_pop_color = "#FF3B30"
        self.color_key_tolerance = 32
        self.cutout_radius = 40
        self.crop_aspect_ratio: float | None = None
        self.crop_guide_mode = "thirds"
        self._last_saved_path: Path | None = None
        self._comparing_original = False
        self._clipping_warn_enabled = False

        self._ocr_runner = BackgroundTaskRunner(self)
        self._ai_bg_runner = BackgroundTaskRunner(self)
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

        self._hist_timer = QTimer(self)
        self._hist_timer.setSingleShot(True)
        self._hist_timer.setInterval(80)
        self._hist_timer.timeout.connect(self._update_histogram_live)

        self._pen_post_timer = QTimer(self)
        self._pen_post_timer.setSingleShot(True)
        self._pen_post_timer.setInterval(360)
        self._pen_post_timer.timeout.connect(self._flush_pen_post_update)
        self._pen_live_dirty = False

        self._child_editors: list["EditorWindow"] = []
        self._themed_icon_buttons: list[tuple[QPushButton, str]] = []

        self.setWindowTitle(f"Snipex Editor - {app_name}")
        self.setMinimumSize(880, 540)
        self._restore_window_geometry(image)
        self._build_ui()
        if hasattr(self, "histogram_widget"):
            self.histogram_widget.update_image(self._rendered_image)
        self._update_clipping_overlay()
        self._drop_overlay = DropZoneOverlay(self, "ここに画像ファイルをドロップして開く")
        self._resize_helper = FramelessResizeHelper(self, edge_thickness=5, corner_size=12)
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
        self.resize(min(1560, max(1240, image.width + 560)), min(920, max(700, image.height + 170)))

    def _save_window_geometry(self) -> None:
        if self.isMaximized():
            return
        g = self.geometry()
        geoms = dict(self.config.get("window_geometries", {}) or {})
        geoms["editor"] = {"x": g.x(), "y": g.y(), "w": g.width(), "h": g.height()}
        self.config.set("window_geometries", geoms, auto_save=False)
        if hasattr(self, "left_inspector"):
            self.config.set("editor_left_inspector_open", self.left_inspector.isVisible(), auto_save=False)
        self.config.set("editor_inspector_open", self.inspector.isVisible(), auto_save=True)

    @property
    def current_image(self) -> Image.Image:
        if getattr(self, "_pen_live_dirty", False):
            self._flush_pen_post_update()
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

    def _ensure_live_pen_flushed(self) -> None:
        """Flush pending 0ms live pen strokes before changing pen styles so prior strokes keep their original look."""
        if getattr(self, "_pen_live_dirty", False):
            self._flush_pen_post_update()

    def _reset_pen_session(self) -> None:
        self._ensure_live_pen_flushed()
        if hasattr(self, "canvas"):
            self.canvas.clear_live_pen_strokes()
        self._active_pen_item_idx = None
        self._pen_base_cache = None

    def _flush_pen_post_update(self) -> None:
        self._pen_post_timer.stop()
        if getattr(self, "_pen_live_dirty", False):
            self._pen_live_dirty = False
            idx = self._active_pen_item_idx
            if self._pen_base_cache is not None and idx is not None and 0 <= idx < len(self.doc.items):
                self._rendered_image = self.doc.composite_pen_item(self._pen_base_cache, self.doc.items[idx])
            else:
                self._rendered_image = self.doc.render()
            if hasattr(self, "canvas"):
                self.canvas.clear_live_pen_strokes()
                self.canvas.set_image(self._rendered_image)
        self._update_dirty_indicator()
        self._sync_inspector_controls()
        self._update_status()
        self._schedule_size_estimate()
        if hasattr(self, "histogram_widget"):
            self.histogram_widget.update_image(self._rendered_image)
        self._update_clipping_overlay()
        if hasattr(self, "_palette_timer"):
            self._palette_timer.start()

    def _refresh_canvas_fast_pen(self, pen_idx: int) -> None:
        """Ultra-fast incremental canvas update during continuous pen handwriting."""
        self._dirty_since_export = True
        self._pen_live_dirty = False
        if hasattr(self, "canvas"):
            self.canvas.clear_live_pen_strokes()
        if self._pen_base_cache is None or not (0 <= pen_idx < len(self.doc.items)):
            self._rendered_image = self.doc.render()
        else:
            self._rendered_image = self.doc.composite_pen_item(self._pen_base_cache, self.doc.items[pen_idx])
        self.canvas.set_image(self._rendered_image)
        self._pen_post_timer.start()

    def _refresh_canvas(self, mark_dirty: bool = True) -> None:
        self._pen_post_timer.stop()
        self._pen_live_dirty = False
        self._pen_base_cache = None
        if hasattr(self, "canvas"):
            self.canvas.clear_live_pen_strokes()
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
        if hasattr(self, "histogram_widget"):
            self.histogram_widget.update_image(self._rendered_image)
        self._update_clipping_overlay()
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
        if hasattr(self, "watermark_pos_combo"):
            widx = self.watermark_pos_combo.findData(s.watermark_pos)
            if widx >= 0:
                self.watermark_pos_combo.blockSignals(True)
                self.watermark_pos_combo.setCurrentIndex(widx)
                self.watermark_pos_combo.blockSignals(False)
        if hasattr(self, "watermark_op_slider"):
            op_pct = int(round(s.watermark_opacity * 100))
            self.watermark_op_slider.blockSignals(True)
            self.watermark_op_slider.setValue(op_pct)
            self.watermark_op_slider.blockSignals(False)
            self.watermark_op_lbl.setText(f"{op_pct}%")
        if hasattr(self, "photo_temp_slider"):
            if hasattr(self, "lvl_black_slider"):
                self.lvl_black_slider.blockSignals(True)
                self.lvl_black_slider.setValue(int(s.levels_black))
                self.lvl_black_slider.blockSignals(False)
                self.lvl_black_lbl.setText(f"黒点: {int(s.levels_black)}")
                g_i = int(round(s.levels_gamma * 100))
                self.lvl_gamma_slider.blockSignals(True)
                self.lvl_gamma_slider.setValue(g_i)
                self.lvl_gamma_slider.blockSignals(False)
                self.lvl_gamma_lbl.setText(f"ガンマ: {s.levels_gamma:.2f}")
                self.lvl_white_slider.blockSignals(True)
                self.lvl_white_slider.setValue(int(s.levels_white))
                self.lvl_white_slider.blockSignals(False)
                self.lvl_white_lbl.setText(f"白点: {int(s.levels_white)}")
            if hasattr(self, "sticker_chk"):
                self.sticker_chk.blockSignals(True)
                self.sticker_chk.setChecked(bool(s.sticker_enabled))
                self.sticker_chk.blockSignals(False)
                self.sticker_w_slider.blockSignals(True)
                self.sticker_w_slider.setValue(int(s.sticker_width))
                self.sticker_w_slider.blockSignals(False)
                self.sticker_w_lbl.setText(f"フチ太さ: {int(s.sticker_width)}px")
            for sl, lbl, val, prefix, unit in (
                (self.photo_temp_slider, self.photo_temp_lbl, int(round(s.temperature * 100)), "色温度", ""),
                (self.photo_tint_slider, self.photo_tint_lbl, int(round(s.tint * 100)), "ティント", ""),
                (self.photo_hi_slider, self.photo_hi_lbl, int(round(s.highlights * 100)), "ハイライト", ""),
                (self.photo_sh_slider, self.photo_sh_lbl, int(round(s.shadows * 100)), "シャドウ", ""),
                (self.photo_vig_slider, self.photo_vig_lbl, int(round(s.vignette * 100)), "ビネット", "%"),
                (self.photo_grain_slider, self.photo_grain_lbl, int(round(s.grain * 100)), "グレイン", "%"),
                (self.photo_fade_slider, self.photo_fade_lbl, int(round(s.fade * 100)), "フェード", "%"),
                (self.photo_vib_slider, self.photo_vib_lbl, int(round(s.vibrance * 100)), "自然な彩度", ""),
                (self.photo_cla_slider, self.photo_cla_lbl, int(round(s.clarity * 100)), "明瞭度", ""),
                (self.photo_deh_slider, self.photo_deh_lbl, int(round(s.dehaze * 100)), "かすみ除去", ""),
                (self.photo_blm_slider, self.photo_blm_lbl, int(round(s.bloom * 100)), "ブルーム", "%"),
                (self.photo_denoise_slider, self.photo_denoise_lbl, int(round(s.denoise * 100)), "ノイズ除去", "%"),
                (self.photo_glamour_slider, self.photo_glamour_lbl, int(round(s.soft_glamour * 100)), "美肌盛り", "%"),
                (self.deco_ov_str_slider, self.deco_ov_str_lbl, int(round(s.deco_overlay_strength * 100)), "装飾強さ", "%"),
                (self.color_pop_tol_slider, self.color_pop_tol_lbl, int(round(s.color_pop_tolerance)), "許容幅", ""),
            ):
                sl.blockSignals(True)
                sl.setValue(val)
                sl.blockSignals(False)
                lbl.setText(f"{prefix}: {val}{unit}")
            if hasattr(self, "deco_overlay_combo"):
                self.deco_overlay_combo.blockSignals(True)
                oidx = self.deco_overlay_combo.findData(s.deco_overlay_mode)
                self.deco_overlay_combo.setCurrentIndex(oidx if oidx >= 0 else 0)
                self.deco_overlay_combo.blockSignals(False)
            if hasattr(self, "photo_ang_slider"):
                self.photo_ang_slider.blockSignals(True)
                self.photo_ang_slider.setValue(int(round(s.free_angle * 2.0)))
                self.photo_ang_slider.blockSignals(False)
            if hasattr(self, "photo_ang_spin"):
                self.photo_ang_spin.blockSignals(True)
                self.photo_ang_spin.setValue(float(s.free_angle))
                self.photo_ang_spin.blockSignals(False)
            if hasattr(self, "photo_ang_mode_combo"):
                self.photo_ang_mode_combo.blockSignals(True)
                midx = self.photo_ang_mode_combo.findData(s.free_angle_mode)
                self.photo_ang_mode_combo.setCurrentIndex(midx if midx >= 0 else 0)
                self.photo_ang_mode_combo.blockSignals(False)
            self._sync_hsl_sliders()
            self.color_pop_chk.blockSignals(True)
            self.color_pop_chk.setChecked(s.color_pop_enabled)
            self.color_pop_chk.blockSignals(False)
            self.color_pop_color = s.color_pop_color
            self._refresh_color_pop_btn()

        # Update section modified indicator dots (#25)
        if hasattr(self, "_inspector_sections"):
            enh_mod = (
                s.auto_enhance
                or abs(s.brightness - 1.0) >= 1e-3
                or abs(s.contrast - 1.0) >= 1e-3
                or abs(s.saturation - 1.0) >= 1e-3
                or abs(s.sharpness - 1.0) >= 1e-3
            )
            photo_mod = (
                abs(s.temperature) >= 1e-3
                or abs(s.tint) >= 1e-3
                or abs(s.highlights) >= 1e-3
                or abs(s.shadows) >= 1e-3
                or s.vignette >= 1e-3
                or s.grain >= 1e-3
                or s.fade >= 1e-3
                or abs(s.vibrance) >= 1e-3
                or abs(s.clarity) >= 1e-3
                or abs(s.dehaze) >= 1e-3
                or s.bloom >= 1e-3
                or s.denoise >= 1e-3
                or bool(s.hsl_adjustments)
                or s.color_pop_enabled
                or abs(s.free_angle) >= 0.05
            )
            frame_mod = s.frame_enabled or s.watermark_enabled
            for key, active in (("enhance", enh_mod), ("photo_grade", photo_mod), ("frame", frame_mod)):
                sec = self._inspector_sections.get(key)
                if sec is not None:
                    sec.set_modified_badge(active)

        if hasattr(self, "_layer_list_lay"):
            self._refresh_layer_list()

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
            if hasattr(self, "item_op_slider"):
                op_pct = int(round(item.opacity * 100))
                self.item_opacity = item.opacity
                self.item_op_slider.blockSignals(True)
                self.item_op_slider.setValue(op_pct)
                self.item_op_slider.blockSignals(False)
                self.item_op_lbl.setText(f"不透明度: {op_pct}%")
            if hasattr(self, "item_shadow_chk"):
                self.item_shadow = bool(item.shadow)
                self.item_shadow_chk.blockSignals(True)
                self.item_shadow_chk.setChecked(self.item_shadow)
                self.item_shadow_chk.blockSignals(False)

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

        btn_open_hdr = QPushButton("")
        btn_open_hdr.setIcon(svg_icon("folder", None, 15))
        btn_open_hdr.setIconSize(QSize(15, 15))
        btn_open_hdr.setFixedSize(28, 26)
        btn_open_hdr.setToolTip("画像ファイルを開く (Ctrl+O)")
        btn_open_hdr.clicked.connect(self.open_image_file)
        self._themed_icon_buttons.append((btn_open_hdr, "folder"))
        hdr_extras.append(btn_open_hdr)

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

        def _make_pill() -> tuple[QFrame, QHBoxLayout]:
            pill = QFrame()
            pill.setObjectName("toolPillGroup")
            lay = QHBoxLayout(pill)
            lay.setContentsMargins(3, 2, 3, 2)
            lay.setSpacing(2)
            tb_lay.addWidget(pill)
            return pill, lay

        self._tool_buttons: dict[str, QPushButton] = {}
        self._tool_labels: dict[str, str] = {}
        self._tool_icons: dict[str, str] = {}
        self._compact_toolbar = False
        draw_tools = [
            ("select", "select", "選択", "選択・移動・リサイズ"),
            ("arrow", "arrow", "矢印", "矢印を描画"),
            ("rect", "rect", "枠", "矩形枠を描画"),
            ("ellipse", "ellipse", "楕円", "丸囲み・楕円を描画"),
            ("callout", "callout", "吹出", "吹き出し注釈を描画"),
            ("pen", "pen", "ペン", "フリーハンドペン（Shiftで直線 / Alt+クリックでスポイト）"),
            ("highlighter", "highlighter", "蛍光", "半透明蛍光ペン（Shiftで直線）"),
            ("eraser", "eraser", "消", "消しゴム（手書きペン・蛍光ペン・塗モザイクを部分消去）"),
            ("text", "text", "文字", "テキストを配置"),
        ]
        privacy_tools = [
            ("mosaic", "mosaic", "モザ", "矩形モザイク"),
            ("mosaic_brush", "mosaic_brush", "塗モザ", "自由塗りモザイクブラシ"),
            ("blur", "blur", "ぼかし", "矩形ガウスぼかし"),
            ("focus_blur", "blur", "周辺ぼ", "ポートレート風・周辺ぼかし（楕円外をぼかす）"),
            ("black", "blackout", "黒塗", "矩形黒塗り"),
            ("eyedropper", "select", "スポイト", "画像から色を吸って描画色＆カラーポップに設定"),
            ("crop", "crop", "切抜", "インタラクティブ切り抜き"),
        ]

        for group in (draw_tools, privacy_tools):
            _, g_lay = _make_pill()
            for tid, icon_name, label, tip in group:
                btn = QPushButton(label)
                btn.setIcon(svg_icon(icon_name, None, 14))
                btn.setIconSize(icon_sz)
                btn.setFixedHeight(26)
                btn.setCheckable(True)
                btn.setToolTip(tip)
                btn.clicked.connect(lambda _c=False, t=tid: self.select_tool(t))
                g_lay.addWidget(btn)
                self._tool_buttons[tid] = btn
                self._tool_labels[tid] = label
                self._tool_icons[tid] = icon_name
                self._themed_icon_buttons.append((btn, icon_name))

        _, act_lay = _make_pill()

        def _icon_btn(icon_name: str, tip: str, slot, enabled: bool = True, parent_lay: QHBoxLayout = act_lay) -> QPushButton:
            b = QPushButton("")
            b.setIcon(svg_icon(icon_name, None, 15))
            b.setIconSize(icon_sz)
            b.setFixedSize(28, 26)
            b.setToolTip(tip)
            b.setEnabled(enabled)
            b.clicked.connect(slot)
            parent_lay.addWidget(b)
            self._themed_icon_buttons.append((b, icon_name))
            return b

        self.btn_dup = _icon_btn("duplicate", "選択注釈を複製 (Ctrl+D)", self.duplicate_selected_annotation, enabled=False)
        self.btn_delete_sel = _icon_btn("trash", "選択注釈を削除 (Delete)", self.delete_selected_annotation, enabled=False)
        act_lay.addWidget(_sep())
        _icon_btn("undo", "元に戻す (Ctrl+Z)", self.undo)
        _icon_btn("redo", "やり直し (Ctrl+Y)", self.redo)

        self.btn_compare = QPushButton("比較")
        self.btn_compare.setFixedHeight(26)
        self.btn_compare.setToolTip("押している間だけ加工前の元画像を表示 (\\ キー長押しでも可)")
        self.btn_compare.pressed.connect(lambda: self._set_compare_original(True))
        self.btn_compare.released.connect(lambda: self._set_compare_original(False))
        act_lay.addWidget(self.btn_compare)

        self.btn_split_compare = QPushButton("分割")
        self.btn_split_compare.setFixedHeight(26)
        self.btn_split_compare.setCheckable(True)
        self.btn_split_compare.setToolTip("ビフォー／アフターをドラッグ境界線で並べて比較 (#22)")
        self.btn_split_compare.toggled.connect(self._toggle_split_compare)
        act_lay.addWidget(self.btn_split_compare)

        self.btn_guide_overlay = QPushButton("ガイド")
        self.btn_guide_overlay.setFixedHeight(26)
        self.btn_guide_overlay.setCheckable(True)
        self.btn_guide_overlay.setToolTip("グリッド・三分割・16:9セーフゾーンのオーバーレイ表示切替 (#24)")
        self.btn_guide_overlay.clicked.connect(self._cycle_overlay_guide)
        act_lay.addWidget(self.btn_guide_overlay)

        tb_lay.addStretch()

        _, panel_lay = _make_pill()
        right_open = bool(self.config.get("editor_inspector_open", True))
        left_open = bool(self.config.get("editor_left_inspector_open", right_open))

        self.btn_toggle_left = QPushButton("左")
        self.btn_toggle_left.setIcon(svg_icon("panel", None, 14))
        self.btn_toggle_left.setIconSize(icon_sz)
        self.btn_toggle_left.setFixedHeight(26)
        self.btn_toggle_left.setCheckable(True)
        self.btn_toggle_left.setChecked(left_open)
        self.btn_toggle_left.setToolTip("左パネル（注釈・色調・写真）の表示切替")
        self.btn_toggle_left.clicked.connect(self._toggle_left_inspector)
        panel_lay.addWidget(self.btn_toggle_left)
        self._themed_icon_buttons.append((self.btn_toggle_left, "panel"))

        self.btn_toggle_right = QPushButton("右")
        self.btn_toggle_right.setIcon(svg_icon("panel", None, 14))
        self.btn_toggle_right.setIconSize(icon_sz)
        self.btn_toggle_right.setFixedHeight(26)
        self.btn_toggle_right.setCheckable(True)
        self.btn_toggle_right.setChecked(right_open)
        self.btn_toggle_right.setToolTip("右パネル（スタイル・枠・OCR・出力）の表示切替")
        self.btn_toggle_right.clicked.connect(self._toggle_right_inspector)
        panel_lay.addWidget(self.btn_toggle_right)
        self._themed_icon_buttons.append((self.btn_toggle_right, "panel"))
        # Backward-compatible alias
        self.btn_toggle_panel = self.btn_toggle_right

        tb_scroll = QScrollArea()
        tb_scroll.setWidgetResizable(True)
        tb_scroll.setFrameShape(QFrame.Shape.NoFrame)
        tb_scroll.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        tb_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        tb_scroll.setFixedHeight(44)
        tb_scroll.setMinimumWidth(0)
        tb_scroll.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        tb_scroll.setStyleSheet("QScrollArea { background: transparent; border: none; }")
        tb_scroll.setWidget(tb)
        root_v.addWidget(tb_scroll)

        preset_bar = QLabel(
            "  [1-5]プリセット  |  \\長押し:元画像比較  Ctrl+ホイール:拡大縮小  中ドラッグ/Space+ドラッグ:パン  Ctrl+D:複製  Del:削除  画像D&D対応"
        )
        preset_bar.setObjectName("presetBar")
        preset_bar.setMinimumWidth(0)
        preset_bar.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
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

        # AI hard-mask action bar (shown only while ai_mask tool is active #10)
        self.ai_mask_bar = QFrame()
        self.ai_mask_bar.setObjectName("cropConfirmBar")
        mbar_lay = QHBoxLayout(self.ai_mask_bar)
        mbar_lay.setContentsMargins(10, 6, 10, 6)
        mbar_lay.setSpacing(6)
        self.ai_mask_prompt_edit = QLineEdit()
        self.ai_mask_prompt_edit.setPlaceholderText("空欄で不要物を自然に消去（置換したい内容を入力も可）")
        btn_mask_clear = QPushButton("塗直し")
        btn_mask_clear.clicked.connect(self.canvas.clear_ai_mask)
        btn_mask_cancel = QPushButton("終了")
        btn_mask_cancel.clicked.connect(self._exit_ai_mask_mode)
        btn_mask_run = QPushButton("✨ AI実行")
        btn_mask_run.setObjectName("primaryBtn")
        btn_mask_run.clicked.connect(self.run_ai_mask_edit)
        mbar_lay.addWidget(self.ai_mask_prompt_edit, 1)
        mbar_lay.addWidget(btn_mask_clear)
        mbar_lay.addWidget(btn_mask_cancel)
        mbar_lay.addWidget(btn_mask_run)
        self.ai_mask_bar.setVisible(False)
        host_lay.addWidget(self.ai_mask_bar)

        # Perspective 4-corner correction bar (shown only while perspective tool is active #12)
        self.persp_bar = QFrame()
        self.persp_bar.setObjectName("cropConfirmBar")
        pbar_lay = QHBoxLayout(self.persp_bar)
        pbar_lay.setContentsMargins(10, 6, 10, 6)
        pbar_lay.setSpacing(6)
        pbar_lbl = QLabel("4隅の丸ハンドルをドラッグして正面にしたい枠に合わせ、適用してください")
        pbar_lbl.setStyleSheet("font-size: 11px;")
        btn_persp_cancel = QPushButton("キャンセル (Esc)")
        btn_persp_cancel.clicked.connect(self.cancel_perspective_correction)
        btn_persp_apply = QPushButton("台形補正を適用 (Enter)")
        btn_persp_apply.setObjectName("primaryBtn")
        btn_persp_apply.clicked.connect(self.apply_interactive_perspective)
        pbar_lay.addWidget(pbar_lbl, 1)
        pbar_lay.addWidget(btn_persp_cancel)
        pbar_lay.addWidget(btn_persp_apply)
        self.persp_bar.setVisible(False)
        host_lay.addWidget(self.persp_bar)

        self.zoom_pill = self._build_zoom_pill(self.canvas_host)

        self.left_inspector, self.inspector = build_editor_inspectors(self)
        self.left_inspector.setVisible(left_open)
        self.inspector.setVisible(right_open)
        body_h.addWidget(self.left_inspector)
        body_h.addWidget(self.canvas_host, 1)
        body_h.addWidget(self.inspector)
        root_v.addLayout(body_h, 1)

        self._status_bar = _EditorStatusBar(central)
        self._chip_mode = QLabel("")
        self._chip_size = QLabel("")
        self._chip_zoom = QLabel("")
        self._chip_tool = QLabel("")
        self._chip_annot = QLabel("")
        self._chip_hist = QPushButton("")
        self._chip_hist.setObjectName("statusChip")
        self._chip_hist.setFixedHeight(24)
        self._chip_hist.setCursor(Qt.CursorShape.PointingHandCursor)
        self._chip_hist.setToolTip("クリックして編集履歴タイムラインを表示・ジャンプ")
        self._chip_hist.setStyleSheet(
            "QPushButton { padding: 0 9px; font-size: 11px; border-radius: 9px; margin: 0; }"
        )
        self._chip_hist.clicked.connect(self._show_history_timeline)
        for chip in (self._chip_mode, self._chip_size, self._chip_zoom, self._chip_tool, self._chip_annot):
            chip.setObjectName("statusChip")
            chip.setAlignment(Qt.AlignmentFlag.AlignCenter)
            chip.setFixedHeight(24)
            self._status_bar.addPermanentWidget(chip)
        self._status_bar.addPermanentWidget(self._chip_hist)
        root_v.addWidget(self._status_bar)

        self.setCentralWidget(central)
        self.select_tool("arrow")
        QTimer.singleShot(0, self._reposition_zoom_pill)
        QTimer.singleShot(250, self._update_estimated_size)

    def statusBar(self) -> _EditorStatusBar:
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

        for w in (b_out, self.zoom_pct_btn, b_in):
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
            if hasattr(self, "ai_mask_bar") and self.ai_mask_bar.isVisible():
                bottom_pad += max(42, self.ai_mask_bar.height()) + 8
            if hasattr(self, "persp_bar") and self.persp_bar.isVisible():
                bottom_pad += max(42, self.persp_bar.height()) + 8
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
        compact = self.width() < 1440
        if compact == getattr(self, "_compact_toolbar", False):
            return
        self._compact_toolbar = compact
        for tid, btn in self._tool_buttons.items():
            btn.setText("" if compact else self._tool_labels.get(tid, ""))

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._reposition_zoom_pill()
        self._update_responsive_toolbar()
        if hasattr(self, "left_inspector") and hasattr(self, "btn_toggle_left"):
            if self.btn_toggle_left.isChecked():
                # Keep central canvas usable when window is narrow (#36)
                self.left_inspector.setVisible(self.width() >= 960)

    def _on_section_toggled(self, key: str, collapsed: bool) -> None:
        cur = list(self.config.get("editor_collapsed_sections", []) or [])
        if collapsed and key not in cur:
            cur.append(key)
        elif not collapsed and key in cur:
            cur.remove(key)
        self.config.set("editor_collapsed_sections", cur)

    def _build_inspector_panel(self) -> QWidget:
        return build_editor_inspector(self)

    def _toggle_left_inspector(self) -> None:
        visible = self.btn_toggle_left.isChecked()
        if hasattr(self, "left_inspector"):
            self.left_inspector.setVisible(visible)
        self.config.set("editor_left_inspector_open", visible)
        QTimer.singleShot(0, self._reposition_zoom_pill)

    def _toggle_right_inspector(self) -> None:
        visible = self.btn_toggle_right.isChecked()
        self.inspector.setVisible(visible)
        self.config.set("editor_inspector_open", visible)
        QTimer.singleShot(0, self._reposition_zoom_pill)

    def _toggle_inspector(self) -> None:
        self._toggle_right_inspector()

    def _cycle_overlay_guide(self) -> None:
        order = ("none", "thirds", "grid", "safe169")
        cur = getattr(self.canvas, "_overlay_guide_mode", "none")
        nxt = order[(order.index(cur) + 1) % len(order)] if cur in order else "thirds"
        self.canvas.set_overlay_guide(nxt)
        self.btn_guide_overlay.blockSignals(True)
        self.btn_guide_overlay.setChecked(nxt != "none")
        self.btn_guide_overlay.blockSignals(False)
        names = {"none": "オフ", "thirds": "三分割線", "grid": "グリッド (8×8)", "safe169": "16:9 セーフゾーン"}
        self._toast(f"ガイド表示: {names[nxt]}")

    def _refresh_layer_list(self) -> None:
        if not hasattr(self, "_layer_list_lay"):
            return
        lay = self._layer_list_lay
        while lay.count() > 0:
            it = lay.takeAt(0)
            w = it.widget()
            if w is not None:
                w.deleteLater()
        if not self.doc.items:
            empty = QLabel("注釈レイヤーはまだありません")
            empty.setObjectName("mutedLabel")
            lay.addWidget(empty)
            return
        # Show top-most layer first
        for idx in range(len(self.doc.items) - 1, -1, -1):
            item = self.doc.items[idx]
            row_w = QWidget()
            row_w.setStyleSheet("background: transparent;")
            rl = QHBoxLayout(row_w)
            rl.setContentsMargins(0, 0, 0, 0)
            rl.setSpacing(2)

            kind_name = TOOL_LABELS.get(item.kind, item.kind)
            label_txt = f"{kind_name}: {item.text[:8]}" if item.text.strip() else f"{idx + 1}. {kind_name}"
            btn_sel = QPushButton(label_txt)
            btn_sel.setObjectName("compactBtn")
            btn_sel.setMinimumWidth(0)
            btn_sel.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
            btn_sel.setFixedHeight(22)
            btn_sel.setCheckable(True)
            btn_sel.setChecked(idx == self.selected_item_idx)
            btn_sel.clicked.connect(lambda _c=False, i=idx: self._select_layer_row(i))

            btn_vis = QPushButton("目" if item.visible else "隠")
            btn_vis.setObjectName("compactBtn")
            btn_vis.setFixedSize(24, 22)
            btn_vis.setToolTip("表示 / 非表示切替")
            btn_vis.clicked.connect(lambda _c=False, i=idx: self._toggle_layer_vis(i))

            btn_lock = QPushButton("鍵" if item.locked else "解")
            btn_lock.setObjectName("compactBtn")
            btn_lock.setFixedSize(24, 22)
            btn_lock.setToolTip("ロック / 解除切替")
            btn_lock.clicked.connect(lambda _c=False, i=idx: self._toggle_layer_lock(i))

            btn_up = QPushButton("▲")
            btn_up.setObjectName("compactBtn")
            btn_up.setFixedSize(22, 22)
            btn_up.setEnabled(idx < len(self.doc.items) - 1)
            btn_up.setToolTip("1つ前面へ移動")
            btn_up.clicked.connect(lambda _c=False, i=idx: self._move_layer_order(i, 1))

            btn_dn = QPushButton("▼")
            btn_dn.setObjectName("compactBtn")
            btn_dn.setFixedSize(22, 22)
            btn_dn.setEnabled(idx > 0)
            btn_dn.setToolTip("1つ背面へ移動")
            btn_dn.clicked.connect(lambda _c=False, i=idx: self._move_layer_order(i, -1))

            rl.addWidget(btn_sel, 1)
            rl.addWidget(btn_vis)
            rl.addWidget(btn_lock)
            rl.addWidget(btn_up)
            rl.addWidget(btn_dn)
            lay.addWidget(row_w)

    def _select_layer_row(self, idx: int) -> None:
        if 0 <= idx < len(self.doc.items):
            self.select_tool("select")
            self.set_selected_item(idx)

    def _toggle_layer_vis(self, idx: int) -> None:
        if self.doc.toggle_item_visibility(idx):
            self._refresh_canvas()

    def _toggle_layer_lock(self, idx: int) -> None:
        if self.doc.toggle_item_lock(idx):
            self._refresh_canvas()

    def _move_layer_order(self, idx: int, delta: int) -> None:
        new_idx = self.doc.move_item_order(idx, delta)
        if new_idx is not None:
            self.selected_item_idx = new_idx
            self._refresh_canvas()

    def _toggle_split_compare(self, checked: bool) -> None:
        if checked:
            self.canvas.set_split_compare(True, self.doc.base_image)
            self._toast("分割比較モード: キャンバスを左右ドラッグで元画像と比較")
        else:
            self.canvas.set_split_compare(False)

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
            # Visual chip icon indicating preset character (#27)
            pm = QPixmap(12, 12)
            if info.get("frame_enabled"):
                pm.fill(QColor("#818cf8"))
            elif float(info.get("saturation", 1.0)) <= 0.05:
                pm.fill(QColor("#94a3b8"))
            elif float(info.get("grain", 0.0)) > 0.05 or float(info.get("fade", 0.0)) > 0.05:
                pm.fill(QColor("#f59e0b"))
            else:
                pm.fill(QColor("#38bdf8"))
            self.style_preset_combo.addItem(QIcon(pm), str(info.get("label", key)), key)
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
        self._dominant_colors = list(colors)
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

    def _copy_palette_bulk(self, mode: str) -> None:
        colors = getattr(self, "_dominant_colors", []) or extract_dominant_colors(self.doc.enhanced_base_image, count=5)
        if not colors:
            self._toast("カラーパレットがありません")
            return
        if mode == "css":
            lines = [f"  --palette-{i + 1}: {c};" for i, c in enumerate(colors)]
            text = ":root {\n" + "\n".join(lines) + "\n}"
            label = "CSS 変数"
        else:
            text = ", ".join(colors)
            label = "HEX 一覧"
        QApplication.clipboard().setText(text)
        self._toast(f"{label} ({len(colors)}色) をコピーしました")

    def _copy_palette_hex(self, hex_col: str, btn: QPushButton | None = None) -> None:
        QApplication.clipboard().setText(hex_col)
        self._toast(f"カラーコードをコピーしました: {hex_col}")
        if btn is not None and shiboken6.isValid(btn):
            btn.setText("✓")

            def _clear() -> None:
                if shiboken6.isValid(btn):
                    btn.setText("")

            QTimer.singleShot(1100, self, _clear)

    def _update_histogram_live(self) -> None:
        if hasattr(self, "histogram_widget"):
            self.histogram_widget.update_image(self._rendered_image)
        self._update_clipping_overlay()

    def _refresh_canvas_preview(self) -> None:
        self._rendered_image = self.doc.render()
        self.canvas.set_image(self._rendered_image)
        if hasattr(self, "title_bar") and hasattr(self.title_bar, "sub_lbl"):
            self.title_bar.sub_lbl.setText(f"{self._rendered_image.width}×{self._rendered_image.height}")
        self._update_status()
        if hasattr(self, "_hist_timer"):
            self._hist_timer.start()

    def _on_auto_enhance_toggled(self, checked: bool) -> None:
        self.doc.set_enhance(auto_enhance=checked)
        self._refresh_canvas()

    def _reset_enhance(self) -> None:
        if self.doc.reset_style():
            self._refresh_canvas()
            self._toast("加工スタイル・画質補正をリセットしました")
        else:
            self._toast("すでに初期状態です")

    def _on_arrow_style_changed(self) -> None:
        val = str(self.arrow_style_combo.currentData() or "single")
        self.arrow_style = val
        if self.selected_item_idx is not None:
            if self.doc.update_item_style(self.selected_item_idx, arrow_style=val):
                self._refresh_canvas()

    def _on_line_style_changed(self) -> None:
        val = str(self.line_style_combo.currentData() or "solid")
        self.line_style = val
        if self.selected_item_idx is not None:
            if self.doc.update_item_style(self.selected_item_idx, line_style=val):
                self._refresh_canvas()

    def _on_photo_slider_preview(self, field_name: str, val: int) -> None:
        spec = {
            "temperature": (self.photo_temp_lbl, self.photo_temp_slider, "色温度", "", 0.01),
            "tint": (self.photo_tint_lbl, self.photo_tint_slider, "ティント", "", 0.01),
            "highlights": (self.photo_hi_lbl, self.photo_hi_slider, "ハイライト", "", 0.01),
            "shadows": (self.photo_sh_lbl, self.photo_sh_slider, "シャドウ", "", 0.01),
            "vignette": (self.photo_vig_lbl, self.photo_vig_slider, "ビネット", "%", 0.01),
            "grain": (self.photo_grain_lbl, self.photo_grain_slider, "グレイン", "%", 0.01),
            "fade": (self.photo_fade_lbl, self.photo_fade_slider, "フェード", "%", 0.01),
            "vibrance": (self.photo_vib_lbl, self.photo_vib_slider, "自然な彩度", "", 0.01),
            "clarity": (self.photo_cla_lbl, self.photo_cla_slider, "明瞭度", "", 0.01),
            "dehaze": (self.photo_deh_lbl, self.photo_deh_slider, "かすみ除去", "", 0.01),
            "bloom": (self.photo_blm_lbl, self.photo_blm_slider, "ブルーム", "%", 0.01),
            "denoise": (self.photo_denoise_lbl, self.photo_denoise_slider, "ノイズ除去", "%", 0.01),
            "soft_glamour": (self.photo_glamour_lbl, self.photo_glamour_slider, "美肌盛り", "%", 0.01),
            "deco_overlay_strength": (self.deco_ov_str_lbl, self.deco_ov_str_slider, "装飾強さ", "%", 0.01),
            "color_pop_tolerance": (self.color_pop_tol_lbl, self.color_pop_tol_slider, "許容幅", "", 1.0),
        }
        lbl, sl, prefix, unit, scale = spec[field_name]
        lbl.setText(f"{prefix}: {val}{unit}")
        if sl.isSliderDown():
            self.doc.set_preview_overrides(**{field_name: val * scale})
            self._refresh_canvas_preview()
        else:
            self._commit_photo_slider(field_name)

    def _commit_photo_slider(self, field_name: str) -> None:
        sl_map = {
            "temperature": (self.photo_temp_slider, 0.01),
            "tint": (self.photo_tint_slider, 0.01),
            "highlights": (self.photo_hi_slider, 0.01),
            "shadows": (self.photo_sh_slider, 0.01),
            "vignette": (self.photo_vig_slider, 0.01),
            "grain": (self.photo_grain_slider, 0.01),
            "fade": (self.photo_fade_slider, 0.01),
            "vibrance": (self.photo_vib_slider, 0.01),
            "clarity": (self.photo_cla_slider, 0.01),
            "dehaze": (self.photo_deh_slider, 0.01),
            "bloom": (self.photo_blm_slider, 0.01),
            "denoise": (self.photo_denoise_slider, 0.01),
            "soft_glamour": (self.photo_glamour_slider, 0.01),
            "deco_overlay_strength": (self.deco_ov_str_slider, 0.01),
            "color_pop_tolerance": (self.color_pop_tol_slider, 1.0),
        }
        sl, scale = sl_map[field_name]
        if self.doc.set_photo_grading(**{field_name: sl.value() * scale}):
            self._refresh_canvas()
        else:
            self.doc.clear_preview_overrides()

    def _on_free_angle_slider_changed(self, raw_val: int) -> None:
        deg = round(raw_val * 0.5, 1)
        if hasattr(self, "photo_ang_spin"):
            self.photo_ang_spin.blockSignals(True)
            self.photo_ang_spin.setValue(deg)
            self.photo_ang_spin.blockSignals(False)
        if self.photo_ang_slider.isSliderDown():
            self.doc.set_preview_overrides(free_angle=deg)
            self._refresh_canvas_preview()
        else:
            self._commit_free_angle_slider()

    def _commit_free_angle_slider(self) -> None:
        deg = round(self.photo_ang_slider.value() * 0.5, 1)
        if self.doc.set_photo_grading(free_angle=deg):
            self._refresh_canvas()
        else:
            self.doc.clear_preview_overrides()

    def _on_free_angle_spin_changed(self, deg: float) -> None:
        val = round(float(deg), 1)
        if hasattr(self, "photo_ang_slider"):
            self.photo_ang_slider.blockSignals(True)
            self.photo_ang_slider.setValue(int(round(val * 2.0)))
            self.photo_ang_slider.blockSignals(False)
        if self.doc.set_photo_grading(free_angle=val):
            self._refresh_canvas()

    def _reset_free_angle(self) -> None:
        if self.doc.set_photo_grading(free_angle=0.0):
            self._refresh_canvas()
        else:
            self._sync_inspector_controls()

    def _on_free_angle_mode_changed(self) -> None:
        mode = str(self.photo_ang_mode_combo.currentData() or "crop")
        if self.doc.set_photo_grading(free_angle_mode=mode):
            self._refresh_canvas()

    def _toggle_clipping_warning(self, checked: bool) -> None:
        self._clipping_warn_enabled = bool(checked)
        self._update_clipping_overlay()

    def _update_clipping_overlay(self) -> None:
        if not hasattr(self, "canvas"):
            return
        if not self._clipping_warn_enabled:
            self.canvas.set_clipping_overlay(None)
            return
        ov = build_clipping_overlay_image(self._rendered_image)
        self.canvas.set_clipping_overlay(pil_to_qpixmap(ov))

    def pick_wb_gray_at(self, pos: tuple[int, int]) -> None:
        src = self.doc.active_base_image.convert("RGB")
        cx = max(0, min(src.width - 1, int(pos[0])))
        cy = max(0, min(src.height - 1, int(pos[1])))
        x0 = max(0, cx - 2)
        y0 = max(0, cy - 2)
        x1 = min(src.width, cx + 3)
        y1 = min(src.height, cy + 3)
        patch = src.crop((x0, y0, max(x0 + 1, x1), max(y0 + 1, y1)))
        import numpy as np

        mean_rgb = np.asarray(patch, dtype=np.float32).reshape(-1, 3).mean(axis=0)
        rgb = (int(round(mean_rgb[0])), int(round(mean_rgb[1])), int(round(mean_rgb[2])))
        temp, tint = compute_wb_from_gray_point(rgb)
        if self.doc.set_photo_grading(temperature=temp, tint=tint):
            self._refresh_canvas()
        self.select_tool("select")
        self._toast(f"自動WBを適用しました (色温度 {int(round(temp * 100)):+d} / ティント {int(round(tint * 100)):+d})")

    def _sync_hsl_sliders(self) -> None:
        if not hasattr(self, "hsl_h_slider"):
            return
        band = getattr(self, "_active_hsl_band", "red")
        h, s, l = self.doc.state.hsl_adjustments.get(band, (0.0, 0.0, 0.0))
        for sl, lbl, val, prefix in (
            (self.hsl_h_slider, self.hsl_h_lbl, int(round(h * 100)), "色相"),
            (self.hsl_s_slider, self.hsl_s_lbl, int(round(s * 100)), "彩度"),
            (self.hsl_l_slider, self.hsl_l_lbl, int(round(l * 100)), "輝度"),
        ):
            sl.blockSignals(True)
            sl.setValue(val)
            sl.blockSignals(False)
            lbl.setText(f"{prefix}: {val}")

    def _select_hsl_band(self, band: str) -> None:
        self._active_hsl_band = band
        for k, btn in getattr(self, "_hsl_band_buttons", {}).items():
            btn.blockSignals(True)
            btn.setChecked(k == band)
            btn.blockSignals(False)
        self._sync_hsl_sliders()

    def _on_hsl_slider_preview(self) -> None:
        band = getattr(self, "_active_hsl_band", "red")
        hv = self.hsl_h_slider.value()
        sv = self.hsl_s_slider.value()
        lv = self.hsl_l_slider.value()
        self.hsl_h_lbl.setText(f"色相: {hv}")
        self.hsl_s_lbl.setText(f"彩度: {sv}")
        self.hsl_l_lbl.setText(f"輝度: {lv}")
        if self.hsl_h_slider.isSliderDown() or self.hsl_s_slider.isSliderDown() or self.hsl_l_slider.isSliderDown():
            preview_map = dict(self.doc.state.hsl_adjustments)
            preview_map[band] = (hv * 0.01, sv * 0.01, lv * 0.01)
            self.doc.set_preview_overrides(hsl_adjustments=preview_map)
            self._refresh_canvas_preview()
            self._update_clipping_overlay()
        else:
            self._commit_hsl_slider()

    def _commit_hsl_slider(self) -> None:
        band = getattr(self, "_active_hsl_band", "red")
        if self.doc.set_hsl_band(
            band,
            self.hsl_h_slider.value() * 0.01,
            self.hsl_s_slider.value() * 0.01,
            self.hsl_l_slider.value() * 0.01,
        ):
            self._refresh_canvas()
        else:
            self.doc.clear_preview_overrides()

    def _reset_active_hsl_band(self) -> None:
        band = getattr(self, "_active_hsl_band", "red")
        if self.doc.set_hsl_band(band, 0.0, 0.0, 0.0):
            self._refresh_canvas()
        else:
            self._sync_hsl_sliders()

    def _on_color_pop_toggled(self, checked: bool) -> None:
        if self.doc.set_photo_grading(color_pop_enabled=checked, color_pop_color=self.color_pop_color):
            self._refresh_canvas()

    def _refresh_color_pop_btn(self) -> None:
        if hasattr(self, "btn_color_pop"):
            self.btn_color_pop.setStyleSheet(
                f"background-color: {self.color_pop_color}; color: #ffffff; font-weight: bold; "
                f"border-radius: 6px; border: 1px solid rgba(255,255,255,120);"
            )

    def _pick_color_pop_color(self) -> None:
        col = QColorDialog.getColor(QColor(self.color_pop_color), self, "カラーポップ抽出色を選択")
        if col.isValid():
            self.color_pop_color = col.name().upper()
            self._refresh_color_pop_btn()
            if self.doc.set_photo_grading(color_pop_enabled=True, color_pop_color=self.color_pop_color):
                self._refresh_canvas()

    def pick_color_pop_at(self, pos: tuple[int, int]) -> None:
        """Sample original (pre-desaturation) pixel color at `pos` and enable Color Pop immediately."""
        from ..image_effects import apply_free_rotate

        img = self.doc.active_base_image
        if abs(self.doc.state.free_angle) >= 0.05:
            img = apply_free_rotate(img, self.doc.state.free_angle, mode=self.doc.state.free_angle_mode)
        rgb_img = img.convert("RGB")
        x = max(0, min(rgb_img.width - 1, pos[0]))
        y = max(0, min(rgb_img.height - 1, pos[1]))
        r, g, b = rgb_img.getpixel((x, y))
        hex_col = f"#{r:02X}{g:02X}{b:02X}"
        self.color_pop_color = hex_col
        self._refresh_color_pop_btn()
        self.doc.set_photo_grading(color_pop_enabled=True, color_pop_color=hex_col)
        self._refresh_canvas()
        self._toast(f"カラーポップ抽出色: {hex_col}")

    def pick_color_at(self, pos: tuple[int, int], quiet_pen_mode: bool = False) -> None:
        img = self.doc.enhanced_base_image.convert("RGB")
        x = max(0, min(img.width - 1, pos[0]))
        y = max(0, min(img.height - 1, pos[1]))
        r, g, b = img.getpixel((x, y))
        hex_col = f"#{r:02X}{g:02X}{b:02X}"
        self._apply_stroke_color(hex_col)
        if quiet_pen_mode:
            if hasattr(self, "canvas"):
                self.canvas.show_hud(f"スポイト: {hex_col}")
            self._toast(f"ペン色を取得: {hex_col}")
            return
        self.color_pop_color = hex_col
        self._refresh_color_pop_btn()
        if self.doc.state.color_pop_enabled:
            self.doc.set_photo_grading(color_pop_color=hex_col)
            self._refresh_canvas()
        QApplication.clipboard().setText(hex_col)
        self._toast(f"スポイト取得: {hex_col}（描画色・カラーポップへ反映＆コピー）")

    def _on_color_key_tol_changed(self, val: int) -> None:
        self.color_key_tolerance = int(val)
        if hasattr(self, "color_key_tol_lbl"):
            self.color_key_tol_lbl.setText(f"透過許容: {val}")

    def _on_cutout_radius_changed(self, val: int) -> None:
        self.cutout_radius = int(val)
        if hasattr(self, "cutout_rad_lbl"):
            self.cutout_rad_lbl.setText(f"切抜角丸: {val}px")

    def _commit_cutout_radius(self) -> None:
        if self.doc.state.cutout_shape == "rounded":
            if self.doc.set_shape_cutout("rounded", radius=self.cutout_radius):
                self._refresh_canvas()

    def apply_color_key_at(self, pos: tuple[int, int]) -> None:
        img = self.doc.active_base_image.convert("RGB")
        x = max(0, min(img.width - 1, pos[0]))
        y = max(0, min(img.height - 1, pos[1]))
        rgb = img.getpixel((x, y))
        self.doc.add_color_key(rgb, tolerance=self.color_key_tolerance)
        self._refresh_canvas()
        self._toast(f"背景透過適用: #{rgb[0]:02X}{rgb[1]:02X}{rgb[2]:02X} (許容 {self.color_key_tolerance})")

    def _apply_shape_cutout(self, shape: str) -> None:
        if self.doc.set_shape_cutout(shape, radius=self.cutout_radius):
            self._refresh_canvas()
            msg = {
                "circle": "円形切り抜きを適用しました（PNG保存で透過維持）",
                "rounded": f"角丸切り抜き ({self.cutout_radius}px) を適用しました",
                "heart": "ハート型切り抜きを適用しました（ステッカー白フチも併用可）",
                "star": "星型切り抜きを適用しました（ステッカー白フチも併用可）",
                "scallop": "波型切り抜きを適用しました（ステッカー白フチも併用可）",
                "none": "切り抜きを解除しました",
            }.get(shape, "切り抜きを適用しました")
            self._toast(msg)

    def _on_deco_overlay_changed(self) -> None:
        mode = str(self.deco_overlay_combo.currentData() or "none")
        st = (self.deco_ov_str_slider.value() * 0.01) if hasattr(self, "deco_ov_str_slider") else 0.55
        if self.doc.set_photo_grading(deco_overlay_mode=mode, deco_overlay_strength=st):
            self._refresh_canvas()

    def _refresh_pen_preview(self) -> None:
        if hasattr(self, "pen_preview_widget") and shiboken6.isValid(self.pen_preview_widget):
            self.pen_preview_widget.update()

    def _on_pen_taper_toggled(self, checked: bool) -> None:
        self._ensure_live_pen_flushed()
        self.pen_taper = bool(checked)
        self.config.set("editor_pen_taper", self.pen_taper)
        self._refresh_pen_preview()
        if self.selected_item_idx is not None:
            it = self.doc.items[self.selected_item_idx]
            if it.kind == "pen":
                if self.doc.update_item_style(self.selected_item_idx, pen_taper=self.pen_taper):
                    self._refresh_canvas()

    def _on_pen_style_changed(self) -> None:
        self._ensure_live_pen_flushed()
        self.pen_style = str(self.pen_style_combo.currentData() or "normal")
        if self.pen_style != "normal" and not self.pen_outline_enabled:
            self.pen_outline_enabled = True
            if hasattr(self, "pen_outline_chk"):
                self.pen_outline_chk.blockSignals(True)
                self.pen_outline_chk.setChecked(True)
                self.pen_outline_chk.blockSignals(False)
        self._refresh_pen_preview()
        if self.selected_item_idx is not None:
            it = self.doc.items[self.selected_item_idx]
            if it.kind == "pen":
                if self.doc.update_item_style(
                    self.selected_item_idx,
                    pen_style=self.pen_style,
                    outline_color=(self.outline_color if self.pen_outline_enabled else it.outline_color),
                ):
                    self._refresh_canvas()
        if self.active_tool != "pen":
            self.select_tool("pen")

    def _on_font_family_changed(self) -> None:
        self.font_path = str(self.font_family_combo.currentData() or "")
        if self.selected_item_idx is not None:
            it = self.doc.items[self.selected_item_idx]
            if it.kind in ("text", "rect_text"):
                if self.doc.update_item_style(self.selected_item_idx, font_path=self.font_path):
                    self._refresh_canvas()

    def _on_text_double_outline_toggled(self, checked: bool) -> None:
        self.text_double_outline = bool(checked)
        if self.text_double_outline:
            self.text_outline = True
            self.text_custom_outline = True
            for chk in (getattr(self, "text_outline_chk", None), getattr(self, "text_custom_outline_chk", None)):
                if chk is not None:
                    chk.blockSignals(True)
                    chk.setChecked(True)
                    chk.blockSignals(False)
        if self.selected_item_idx is not None:
            it = self.doc.items[self.selected_item_idx]
            if it.kind in ("text", "rect_text"):
                if self.doc.update_item_style(
                    self.selected_item_idx,
                    outline=True,
                    outline_color=(self.outline_color if self.text_custom_outline else it.outline_color),
                    double_outline=self.text_double_outline,
                ):
                    self._refresh_canvas()

    def insert_deco_stamp(self, stamp_kind: str) -> None:
        bw, bh = self.doc.active_base_image.size
        sz = max(44, min(160, int(min(bw, bh) * 0.22)))
        # Offset slightly per existing stamp so multiple stamps don't overlap identically
        offset = (len(self.doc.items) % 5) * 18 - 36
        x0 = max(4, min(max(4, bw - sz - 4), (bw - sz) // 2 + offset))
        y0 = max(4, min(max(4, bh - sz - 4), (bh - sz) // 2 + offset))
        item = AnnotationItem(
            kind="deco_stamp",
            x0=x0,
            y0=y0,
            x1=x0 + sz,
            y1=y0 + sz,
            color=self.stroke_color,
            outline_color=self.outline_color or "#FF5CA8",
            outline_width=self.outline_width,
            deco_kind=stamp_kind,
            opacity=self.item_opacity,
            shadow=self.item_shadow,
        )
        idx = self.doc.add_item(item)
        self.select_tool("select")
        self.set_selected_item(idx)
        self._refresh_canvas()
        self._toast("デコスタンプを配置しました（ドラッグで移動・四隅でリサイズ可）")

    def insert_image_stamp(self) -> None:
        stamp_img = read_clipboard_pil_image()
        if stamp_img is not None:
            ans = QMessageBox.question(
                self,
                "画像スタンプ貼り付け",
                "クリップボードの画像をスタンプとして貼り付けますか？\n（「いいえ」でファイルから選択）",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No | QMessageBox.StandardButton.Cancel,
            )
            if ans == QMessageBox.StandardButton.Cancel:
                return
            if ans == QMessageBox.StandardButton.No:
                stamp_img = None

        if stamp_img is None:
            path_str, _ = QFileDialog.getOpenFileName(
                self,
                "スタンプ画像を選択",
                str(self.config.get("save_dir", "")),
                "Images (*.png *.webp *.jpg *.jpeg *.bmp)",
            )
            if not path_str:
                return
            try:
                stamp_img = Image.open(path_str).convert("RGBA")
            except Exception as exc:
                QMessageBox.warning(self, "画像読込エラー", str(exc))
                return

        buf = io.BytesIO()
        stamp_img.convert("RGBA").save(buf, format="PNG")
        bw, bh = self.doc.active_base_image.size
        sw, sh = stamp_img.size
        max_w, max_h = max(32, int(bw * 0.45)), max(32, int(bh * 0.45))
        scale = min(1.0, max_w / max(1, sw), max_h / max(1, sh))
        tw, th = max(24, int(round(sw * scale))), max(24, int(round(sh * scale)))
        x0 = max(0, (bw - tw) // 2)
        y0 = max(0, (bh - th) // 2)
        item = AnnotationItem(
            kind="image_stamp",
            x0=x0,
            y0=y0,
            x1=x0 + tw,
            y1=y0 + th,
            stamp_bytes=buf.getvalue(),
        )
        idx = self.doc.add_item(item)
        self.select_tool("select")
        self.set_selected_item(idx)
        self._refresh_canvas()
        self._toast("画像スタンプを配置しました（ドラッグで移動・四隅でリサイズ可能）")

    def _show_history_timeline(self) -> None:
        menu = QMenu(self)
        labels = self.doc.history_labels
        cur = self.doc.history_index
        for idx, lbl in enumerate(labels):
            prefix = "● " if idx == cur else "   "
            act = menu.addAction(f"{prefix}{idx + 1}. {lbl}")
            act.triggered.connect(lambda _c=False, i=idx: self._jump_history(i))
        menu.exec(self._chip_hist.mapToGlobal(QPoint(0, -menu.sizeHint().height())))

    def _jump_history(self, idx: int) -> None:
        if self.doc.jump_to_history(idx):
            self.selected_item_idx = None
            self._refresh_canvas()
            self._toast(f"履歴 {idx + 1}/{self.doc.history_length} へ移動しました")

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

    def _current_watermark_options(self) -> tuple[str, float]:
        pos = str(self.watermark_pos_combo.currentData() or "br") if hasattr(self, "watermark_pos_combo") else "br"
        op = (self.watermark_op_slider.value() / 100.0) if hasattr(self, "watermark_op_slider") else 0.55
        return pos, op

    def _on_watermark_changed(self, checked: bool) -> None:
        txt = self.watermark_edit.text().strip() or "@Snipex"
        self.config.set("watermark_text", txt)
        pos, op = self._current_watermark_options()
        self.doc.set_watermark(checked, txt, pos=pos, opacity=op)
        self._refresh_canvas()

    def _on_watermark_text_committed(self) -> None:
        txt = self.watermark_edit.text().strip()
        if txt:
            self.config.set("watermark_text", txt)
        if self.watermark_chk.isChecked():
            pos, op = self._current_watermark_options()
            self.doc.set_watermark(True, txt or "@Snipex", pos=pos, opacity=op)
            self._refresh_canvas()

    def _on_watermark_options_changed(self) -> None:
        pos, op = self._current_watermark_options()
        if hasattr(self, "watermark_op_lbl"):
            self.watermark_op_lbl.setText(f"濃さ: {int(round(op * 100))}%")
        if self.watermark_chk.isChecked():
            txt = self.watermark_edit.text().strip() or "@Snipex"
            self.doc.set_watermark(True, txt, pos=pos, opacity=op)
            self._refresh_canvas()

    def _pick_watermark_logo(self) -> None:
        start_dir = str(self.config.get("last_open_dir", "") or self.config.get("save_dir", ""))
        path_str, _ = QFileDialog.getOpenFileName(
            self,
            "透かし用ロゴ画像 (PNG) を選択",
            start_dir,
            "PNG / 画像 (*.png *.webp *.jpg *.jpeg);;すべてのファイル (*)",
        )
        if not path_str:
            return
        try:
            p = Path(path_str)
            with Image.open(p) as raw:
                buf = io.BytesIO()
                raw.convert("RGBA").save(buf, format="PNG")
                logo_bytes = buf.getvalue()
        except Exception as exc:
            QMessageBox.warning(self, "ロゴ読込エラー", str(exc))
            return
        self.config.set("last_open_dir", str(Path(path_str).parent))
        pos, op = self._current_watermark_options()
        self.doc.set_watermark(True, pos=pos, opacity=op, logo_bytes=logo_bytes)
        self._refresh_canvas()
        self._toast(f"ロゴ透かしを設定しました: {Path(path_str).name}")

    def _clear_watermark_logo(self) -> None:
        pos, op = self._current_watermark_options()
        self.doc.set_watermark(self.watermark_chk.isChecked(), pos=pos, opacity=op, clear_logo=True)
        self._refresh_canvas()
        self._toast("ロゴ透かしを解除しました")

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

    def _on_item_opacity_preview(self, val: int) -> None:
        self._ensure_live_pen_flushed()
        self.item_opacity = max(0.15, min(1.0, val / 100.0))
        if hasattr(self, "item_op_lbl"):
            self.item_op_lbl.setText(f"不透明度: {val}%")
        if hasattr(self, "item_op_slider") and not self.item_op_slider.isSliderDown():
            self._commit_item_opacity_change()

    def _commit_item_opacity_change(self) -> None:
        val = self.item_op_slider.value()
        self.item_opacity = max(0.15, min(1.0, val / 100.0))
        if self.selected_item_idx is not None:
            if self.doc.update_item_style(self.selected_item_idx, opacity=self.item_opacity):
                self._refresh_canvas()

    def _on_item_shadow_toggled(self, checked: bool) -> None:
        self._ensure_live_pen_flushed()
        self.item_shadow = bool(checked)
        if self.selected_item_idx is not None:
            if self.doc.update_item_style(self.selected_item_idx, shadow=self.item_shadow):
                self._refresh_canvas()

    def _on_sticker_toggled(self, checked: bool) -> None:
        w = self.sticker_w_slider.value() if hasattr(self, "sticker_w_slider") else 8
        if self.doc.set_sticker_outline(checked, width=w):
            self._refresh_canvas()
            if checked and self.doc.active_base_image.mode != "RGBA":
                self._toast("ステッカー白フチは透過済み画像（AI背景透過 / 色透過 / 円形切抜）で表示されます")

    def _on_sticker_width_changed(self, val: int) -> None:
        if hasattr(self, "sticker_w_lbl"):
            self.sticker_w_lbl.setText(f"フチ太さ: {val}px")
        if hasattr(self, "sticker_w_slider") and not self.sticker_w_slider.isSliderDown():
            self._commit_sticker_width()

    def _commit_sticker_width(self) -> None:
        if self.doc.state.sticker_enabled:
            if self.doc.set_sticker_outline(True, width=self.sticker_w_slider.value()):
                self._refresh_canvas()

    def _on_levels_preview(self, field_name: str, val: int) -> None:
        if field_name == "levels_black":
            self.lvl_black_lbl.setText(f"黒点: {val}")
            sl = self.lvl_black_slider
            eff_val = int(val)
        elif field_name == "levels_gamma":
            eff_val = val / 100.0
            self.lvl_gamma_lbl.setText(f"ガンマ: {eff_val:.2f}")
            sl = self.lvl_gamma_slider
        else:
            self.lvl_white_lbl.setText(f"白点: {val}")
            sl = self.lvl_white_slider
            eff_val = int(val)
        if sl.isSliderDown():
            self.doc.set_preview_overrides(**{field_name: eff_val})
            self._refresh_canvas_preview()
        else:
            self._commit_levels_slider()

    def _commit_levels_slider(self) -> None:
        bp = self.lvl_black_slider.value()
        gm = self.lvl_gamma_slider.value() / 100.0
        wp = self.lvl_white_slider.value()
        if self.doc.set_levels(black=bp, gamma=gm, white=wp):
            self._refresh_canvas()

    def _on_text_outline_toggled(self, checked: bool) -> None:
        self.text_outline = checked
        self.config.set("editor_text_outline", checked)
        if self.selected_item_idx is not None:
            if self.doc.update_item_style(self.selected_item_idx, outline=checked):
                self._refresh_canvas()

    def _refresh_outline_color_btn(self) -> None:
        if not hasattr(self, "outline_color_btn"):
            return
        c = QColor(self.outline_color)
        luma = 0.299 * c.red() + 0.587 * c.green() + 0.114 * c.blue()
        fg = "#0f172a" if luma >= 150 else "#ffffff"
        self.outline_color_btn.setStyleSheet(
            f"background-color: {self.outline_color}; color: {fg}; font-weight: bold; "
            f"font-size: 10px; border-radius: 6px; border: 1px solid rgba(255,255,255,140); padding: 0;"
        )
        self._refresh_pen_preview()

    def _pick_outline_color(self) -> None:
        col = QColorDialog.getColor(QColor(self.outline_color), self, "フチ取り色を選択")
        if not col.isValid():
            return
        self._ensure_live_pen_flushed()
        self.outline_color = col.name().upper()
        self._refresh_outline_color_btn()
        if self.selected_item_idx is not None:
            it = self.doc.items[self.selected_item_idx]
            if it.kind in ("pen", "text", "rect_text"):
                if self.doc.update_item_style(
                    self.selected_item_idx,
                    outline=True,
                    outline_color=self.outline_color,
                    outline_width=self.outline_width,
                ):
                    self._refresh_canvas()

    def _on_pen_outline_toggled(self, checked: bool) -> None:
        self._ensure_live_pen_flushed()
        self.pen_outline_enabled = bool(checked)
        self._refresh_pen_preview()
        if self.selected_item_idx is not None:
            it = self.doc.items[self.selected_item_idx]
            if it.kind == "pen":
                if self.doc.update_item_style(
                    self.selected_item_idx,
                    outline_color=(self.outline_color if self.pen_outline_enabled else ""),
                    outline_width=self.outline_width,
                ):
                    self._refresh_canvas()

    def _on_text_custom_outline_toggled(self, checked: bool) -> None:
        self.text_custom_outline = bool(checked)
        if self.text_custom_outline and not self.text_outline:
            self.text_outline = True
            if hasattr(self, "text_outline_chk"):
                self.text_outline_chk.blockSignals(True)
                self.text_outline_chk.setChecked(True)
                self.text_outline_chk.blockSignals(False)
        if self.selected_item_idx is not None:
            it = self.doc.items[self.selected_item_idx]
            if it.kind in ("text", "rect_text"):
                if self.doc.update_item_style(
                    self.selected_item_idx,
                    outline=True,
                    outline_color=(self.outline_color if self.text_custom_outline else ""),
                    outline_width=self.outline_width,
                ):
                    self._refresh_canvas()

    def _on_outline_width_preview(self, val: int) -> None:
        self._ensure_live_pen_flushed()
        self.outline_width = max(1, min(8, int(val)))
        if hasattr(self, "outline_w_lbl"):
            self.outline_w_lbl.setText(f"フチ幅: {self.outline_width} px")
        self._refresh_pen_preview()
        if hasattr(self, "outline_w_slider") and not self.outline_w_slider.isSliderDown():
            self._commit_outline_width_change()

    def _commit_outline_width_change(self) -> None:
        if hasattr(self, "outline_w_slider"):
            self.outline_width = max(1, min(8, int(self.outline_w_slider.value())))
        if self.selected_item_idx is not None:
            it = self.doc.items[self.selected_item_idx]
            if it.kind in ("pen", "text", "rect_text") and it.outline_color:
                if self.doc.update_item_style(self.selected_item_idx, outline_width=self.outline_width):
                    self._refresh_canvas()

    def _apply_outline_preset(self, inner_hex: str, outer_hex: str) -> None:
        self._ensure_live_pen_flushed()
        self.outline_color = outer_hex.upper()
        self.pen_outline_enabled = True
        self.text_custom_outline = True
        self.text_outline = True
        self._refresh_outline_color_btn()
        for chk, val in (
            (getattr(self, "pen_outline_chk", None), True),
            (getattr(self, "text_outline_chk", None), True),
            (getattr(self, "text_custom_outline_chk", None), True),
        ):
            if chk is not None:
                chk.blockSignals(True)
                chk.setChecked(val)
                chk.blockSignals(False)
        self._apply_stroke_color(inner_hex)
        if self.selected_item_idx is not None:
            it = self.doc.items[self.selected_item_idx]
            if it.kind in ("pen", "text", "rect_text"):
                if self.doc.update_item_style(
                    self.selected_item_idx,
                    color=inner_hex.upper(),
                    outline=True,
                    outline_color=self.outline_color,
                    outline_width=self.outline_width,
                ):
                    self._refresh_canvas()
        if self.active_tool not in ("pen", "text"):
            self.select_tool("pen")
        self._toast(f"フチ取りスタイルを適用しました ({inner_hex} ＋ {outer_hex})")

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
        """Compute export size estimate asynchronously to keep UI responsive on large images (#8)."""
        if not hasattr(self, "est_size_lbl") or not hasattr(self, "preset_combo"):
            return
        preset_key = self.preset_combo.currentData()
        presets = self.config.get("export_presets", {})
        preset = dict(presets.get(preset_key, {}) or {})
        img_copy = self.current_image.copy()
        self._est_size_gen += 1
        gen = self._est_size_gen

        def _worker() -> None:
            try:
                data, resized, ext = compress_and_resize(
                    img_copy,
                    max_edge=int(preset.get("max_edge", 0)),
                    fmt=str(preset.get("format", "png")),
                    max_mb=float(preset.get("max_mb", 0.0)),
                    quality=int(preset.get("quality", 88)),
                )
                kb = len(data) / 1024.0
                size_str = f"{kb:.1f} KB" if kb < 1024 else f"{kb / 1024.0:.2f} MB"
                txt = f"推定出力: 約 {size_str} ({ext.upper()} · {resized.width}×{resized.height})"
            except Exception:
                txt = "推定出力: —"
            try:
                if shiboken6.isValid(self):
                    self._est_size_ready.emit(gen, txt)
            except RuntimeError:
                pass

        threading.Thread(target=_worker, daemon=True).start()

    def _on_est_size_ready(self, gen: int, text: str) -> None:
        if gen == self._est_size_gen and hasattr(self, "est_size_lbl") and shiboken6.isValid(self.est_size_lbl):
            self.est_size_lbl.setText(text)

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
        self._ensure_live_pen_flushed()
        self.stroke_width = val
        self.width_lbl.setText(f"太さ: {val} px")
        for px_val, btn in self._width_preset_btns.items():
            btn.setChecked(px_val == val)
        self._refresh_pen_preview()
        if self.isVisible() and hasattr(self, "canvas"):
            self.canvas.show_hud(f"{TOOL_LABELS.get(self.active_tool, self.active_tool)} · {val} px")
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
        QShortcut(QKeySequence("Ctrl+O"), self, self.open_image_file)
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
        if extract_dropped_image_paths(event.mimeData()):
            event.acceptProposedAction()
            if hasattr(self, "_drop_overlay"):
                self._drop_overlay.show_over_parent()

    def dragLeaveEvent(self, event) -> None:
        if hasattr(self, "_drop_overlay"):
            self._drop_overlay.hide()
        super().dragLeaveEvent(event)

    def dropEvent(self, event: QDropEvent) -> None:
        if hasattr(self, "_drop_overlay"):
            self._drop_overlay.hide()
        for p in extract_dropped_image_paths(event.mimeData()):
            try:
                img = load_image_for_editor(p)
                self._spawn_child_editor(img, p.stem)
            except Exception as exc:
                QMessageBox.warning(self, "画像読込エラー", str(exc))

    def open_image_file(self) -> None:
        start_dir = str(self.config.get("last_open_dir", "") or self.config.get("save_dir", ""))
        paths, _ = QFileDialog.getOpenFileNames(
            self,
            "編集する画像ファイルを選択",
            start_dir,
            "画像ファイル (*.png *.jpg *.jpeg *.webp *.bmp *.gif *.tif *.tiff);;すべてのファイル (*)",
        )
        if paths:
            self.config.set("last_open_dir", str(Path(paths[0]).parent))
        for path_str in paths:
            p = Path(path_str)
            try:
                img = load_image_for_editor(p)
                self._spawn_child_editor(img, p.stem)
            except Exception as exc:
                QMessageBox.warning(self, "画像読込エラー", f"{p.name} を開けませんでした:\n{exc}")

    def open_from_clipboard(self) -> None:
        img = read_clipboard_pil_image()
        if img is None:
            self._toast("クリップボードに画像がありません")
            return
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
            if self.active_tool == "perspective":
                if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
                    self.apply_interactive_perspective()
                    event.accept()
                    return
                if event.key() == Qt.Key.Key_Escape:
                    self.cancel_perspective_correction()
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
            if self.active_tool in ("pen", "highlighter", "mosaic_brush", "eraser"):
                self.canvas.setCursor(Qt.CursorShape.BlankCursor)
            else:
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
        self._pen_post_timer.stop()
        self._pen_live_dirty = False
        self._est_size_gen += 1
        self._ocr_pulse_timer.stop()
        self._est_size_timer.stop()
        self._palette_timer.stop()
        self._hist_timer.stop()
        if hasattr(self, "canvas") and shiboken6.isValid(self.canvas):
            self.canvas.set_ai_shimmer(False)
            self.canvas._hud_timer.stop()
        self._ocr_runner.cleanup()
        if hasattr(self._ai_bg_runner.worker, "cancel_event"):
            self._ai_bg_runner.worker.cancel_event.set()
        self._ai_bg_runner.cleanup(wait_ms=1000)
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

    def _on_pen_smoothing_preview(self, val: int) -> None:
        self.pen_smoothing = max(0, min(100, int(val)))
        if hasattr(self, "pen_smooth_lbl"):
            self.pen_smooth_lbl.setText(f"手ブレ補正: {self.pen_smoothing}%")

    def _commit_pen_smoothing_change(self) -> None:
        if hasattr(self, "pen_smooth_slider"):
            self.pen_smoothing = max(0, min(100, int(self.pen_smooth_slider.value())))
        self.config.set("editor_pen_smoothing", self.pen_smoothing)

    def select_tool(self, tool_id: str) -> None:
        if tool_id != "pen":
            self._reset_pen_session()
        self.active_tool = tool_id
        for tid, btn in self._tool_buttons.items():
            is_sel = tid == tool_id
            btn.setChecked(is_sel)
            icon_name = self._tool_icons.get(tid)
            if icon_name:
                btn.setIcon(svg_icon(icon_name, "#60a5fa" if is_sel else None, 14))
        if hasattr(self, "btn_color_key"):
            self.btn_color_key.blockSignals(True)
            self.btn_color_key.setChecked(tool_id == "color_key")
            self.btn_color_key.blockSignals(False)
        if hasattr(self, "btn_color_pop_pick"):
            self.btn_color_pop_pick.blockSignals(True)
            self.btn_color_pop_pick.setChecked(tool_id == "color_pop_pick")
            self.btn_color_pop_pick.blockSignals(False)
        if hasattr(self, "btn_wb_pick"):
            self.btn_wb_pick.blockSignals(True)
            self.btn_wb_pick.setChecked(tool_id == "wb_pick")
            self.btn_wb_pick.blockSignals(False)
        if hasattr(self, "btn_retouch_clone"):
            self.btn_retouch_clone.blockSignals(True)
            self.btn_retouch_clone.setChecked(tool_id == "clone")
            self.btn_retouch_clone.blockSignals(False)
        if hasattr(self, "btn_retouch_brush"):
            self.btn_retouch_brush.blockSignals(True)
            self.btn_retouch_brush.setChecked(tool_id == "retouch_brush")
            self.btn_retouch_brush.blockSignals(False)
        if hasattr(self, "btn_ai_mask"):
            self.btn_ai_mask.blockSignals(True)
            self.btn_ai_mask.setChecked(tool_id == "ai_mask")
            self.btn_ai_mask.blockSignals(False)
        if hasattr(self, "ai_mask_bar"):
            self.ai_mask_bar.setVisible(tool_id == "ai_mask")
            if tool_id != "ai_mask":
                self.canvas.clear_ai_mask()
        if hasattr(self, "btn_perspective"):
            self.btn_perspective.blockSignals(True)
            self.btn_perspective.setChecked(tool_id == "perspective")
            self.btn_perspective.blockSignals(False)
        if hasattr(self, "persp_bar"):
            self.persp_bar.setVisible(tool_id == "perspective")
            if tool_id == "perspective":
                self.canvas.start_perspective_mode()
            else:
                self.canvas.clear_perspective_mode()
        if tool_id in ("eyedropper", "color_key", "color_pop_pick", "wb_pick"):
            self.canvas.setCursor(Qt.CursorShape.CrossCursor)
        elif tool_id in ("pen", "highlighter", "mosaic_brush", "eraser"):
            self.canvas.setCursor(Qt.CursorShape.BlankCursor)
        else:
            self.canvas.setCursor(Qt.CursorShape.ArrowCursor)
        if self.isVisible() and hasattr(self, "canvas"):
            tname = TOOL_LABELS.get(tool_id, tool_id)
            if tool_id in ("pen", "highlighter", "mosaic_brush", "eraser", "arrow", "rect", "ellipse"):
                self.canvas.show_hud(f"{tname} · {self.stroke_width} px")
            else:
                self.canvas.show_hud(tname)
        elif hasattr(self, "canvas"):
            self.canvas.update()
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
        self._refresh_pen_preview()

    def _apply_stroke_color(self, hex_color: str) -> None:
        self._ensure_live_pen_flushed()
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
        if hasattr(self, "_chip_mode"):
            if self._ai_bg_runner.is_running:
                self._chip_mode.setText("● AI処理中")
                self._chip_mode.setStyleSheet(
                    "color: #ddd6fe; border: 1px solid rgba(167, 139, 250, 190); background-color: rgba(139, 92, 246, 55);"
                )
            elif img.mode == "RGBA":
                self._chip_mode.setText("● RGBA透過")
                self._chip_mode.setStyleSheet(
                    "color: #bae6fd; border: 1px solid rgba(56, 189, 248, 180); background-color: rgba(14, 165, 233, 50);"
                )
            elif self._dirty_since_export and self.doc.is_modified:
                self._chip_mode.setText("● 未保存")
                self._chip_mode.setStyleSheet(
                    "color: #fde68a; border: 1px solid rgba(245, 158, 11, 180); background-color: rgba(245, 158, 11, 45);"
                )
            else:
                self._chip_mode.setText("● 保存済/準備完了")
                self._chip_mode.setStyleSheet(
                    "color: #bbf7d0; border: 1px solid rgba(34, 197, 94, 150); background-color: rgba(34, 197, 94, 38);"
                )
        if hasattr(self, "_chip_size"):
            self._chip_size.setText(f"サイズ {img.width}×{img.height} px")
            self._chip_zoom.setText(f"表示 {pct}%")
            self._chip_tool.setText(f"ツール: {TOOL_LABELS.get(self.active_tool, self.active_tool)}")
            self._chip_annot.setText(f"注釈 {len(self.doc.items)}件")
            self._chip_hist.setText(f"履歴 {self.doc.history_index + 1}/{self.doc.history_length}")

    def undo(self) -> None:
        self._pen_base_cache = None
        if self.doc.undo():
            if self._active_pen_item_idx is not None and self._active_pen_item_idx >= len(self.doc.items):
                self._active_pen_item_idx = None
            self._refresh_canvas()

    def redo(self) -> None:
        self._pen_base_cache = None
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
            outline_color=(self.outline_color if (self.text_outline and self.text_custom_outline) else ""),
            outline_width=self.outline_width,
            font_path=self.font_path,
            double_outline=self.text_double_outline,
            opacity=self.item_opacity,
            shadow=self.item_shadow,
        )
        idx = self.doc.add_item(item)
        self.set_selected_item(idx)
        self._refresh_canvas()

    def _on_retouch_mode_changed(self) -> None:
        self.retouch_mode = str(self.retouch_mode_combo.currentData() or "dodge")
        self.select_tool("retouch_brush")

    def _on_retouch_radius_changed(self, val: int) -> None:
        self.retouch_radius = max(8, min(120, int(val)))
        if hasattr(self, "retouch_rad_lbl"):
            self.retouch_rad_lbl.setText(f"ブラシ径: {self.retouch_radius}px")

    def _on_retouch_strength_changed(self, val: int) -> None:
        self.retouch_strength = max(0.1, min(1.0, val / 100.0))
        if hasattr(self, "retouch_str_lbl"):
            self.retouch_str_lbl.setText(f"強さ: {val}%")

    def commit_clone_stroke(self, points: list[tuple[int, int]], src_point: tuple[int, int]) -> None:
        if not points:
            return
        updated = apply_clone_stroke(
            self.doc.active_base_image,
            points,
            src_point,
            radius=self.retouch_radius,
            strength=self.retouch_strength,
        )
        self.doc.apply_ai_background_removal(updated, label="クローンスタンプ", reset_alpha_fx=False)
        self._refresh_canvas()

    def commit_retouch_stroke(self, points: list[tuple[int, int]]) -> None:
        if not points:
            return
        mode_labels = {
            "dodge": "覆い焼き",
            "burn": "焼き込み",
            "sponge_up": "スポンジ(彩度+)",
            "sponge_down": "スポンジ(彩度-)",
            "local_blur": "部分ぼかし",
            "local_sharpen": "部分シャープ",
        }
        updated = apply_local_brush_stroke(
            self.doc.active_base_image,
            points,
            self.retouch_mode,
            radius=self.retouch_radius,
            strength=self.retouch_strength,
        )
        self.doc.apply_ai_background_removal(
            updated,
            label=mode_labels.get(self.retouch_mode, "部分レタッチ"),
            reset_alpha_fx=False,
        )
        self._refresh_canvas()

    def _can_append_to_active_pen(self) -> bool:
        idx = self._active_pen_item_idx
        if idx is None or not (0 <= idx < len(self.doc.items)):
            return False
        it = self.doc.items[idx]
        cur_outline = self.outline_color if self.pen_outline_enabled else ""
        return (
            it.kind == "pen"
            and it.visible
            and not it.locked
            and it.color == self.stroke_color
            and it.width == self.stroke_width
            and it.outline_color == cur_outline
            and it.outline_width == self.outline_width
            and it.pen_style == self.pen_style
            and it.pen_taper == self.pen_taper
            and abs(it.opacity - self.item_opacity) < 1e-3
            and it.shadow == self.item_shadow
        )

    def commit_eraser_stroke(self, points: list[tuple[int, int]]) -> None:
        """Partially erase freehand strokes along the eraser drag path (#11)."""
        if not points:
            return
        self._reset_pen_session()
        rad = max(8.0, self.stroke_width * 2.5)
        if self.doc.erase_strokes_along(points, rad):
            self.selected_item_idx = None
            self._refresh_canvas()

    def commit_freehand_action(
        self,
        points: list[tuple[int, int]],
        pts_f: list[tuple[float, float]] | None = None,
    ) -> None:
        if not points:
            return
        if self.active_tool == "pen":
            use_live_qt = (
                self.pen_style in ("normal", "double_outline", "neon")
                and not self.pen_taper
                and not self.item_shadow
                and self.item_opacity >= 0.995
                and not self.doc.frame_enabled
                and not self.doc.state.watermark_enabled
            )
            f_stroke = list(pts_f) if pts_f else [(float(p[0]), float(p[1])) for p in points]

            if self._can_append_to_active_pen() and self._active_pen_item_idx is not None:
                idx = self._active_pen_item_idx
                if self._pen_base_cache is None:
                    self._pen_base_cache = self.doc.render_pre_postfx(exclude_index=idx)
                was_flushed = not self._pen_live_dirty
                self.doc.append_stroke_to_item(idx, points)
                self.selected_item_idx = None
                if use_live_qt:
                    # 0ms paint-app commit: if prior strokes were already baked and outline/glow is active,
                    # restore the pre-pen base image and replay all layer strokes on the live vector overlay
                    # so intersecting outlines never cut across earlier white cores (#38).
                    has_outline_pass = self.pen_outline_enabled or self.pen_style in ("double_outline", "neon")
                    if was_flushed and has_outline_pass:
                        self.canvas.set_image(self._pen_base_cache)
                        prev_strokes = self.doc.items[idx].all_strokes()[:-1]
                        self.canvas._live_pen_strokes = [
                            [(float(px), float(py)) for px, py in st] for st in prev_strokes
                        ]
                    self._dirty_since_export = True
                    self._pen_live_dirty = True
                    self.canvas.append_live_pen_stroke(f_stroke)
                    self._pen_post_timer.start()
                else:
                    self._refresh_canvas_fast_pen(idx)
                return

            # Starting a new pen layer: flush any previous live strokes first
            if self._pen_live_dirty:
                self._flush_pen_post_update()
            xs = [p[0] for p in points]
            ys = [p[1] for p in points]
            item = AnnotationItem(
                kind="pen",
                x0=min(xs),
                y0=min(ys),
                x1=max(xs),
                y1=max(ys),
                color=self.stroke_color,
                width=self.stroke_width,
                outline_color=(self.outline_color if self.pen_outline_enabled else ""),
                outline_width=self.outline_width,
                pen_style=self.pen_style,
                pen_taper=self.pen_taper,
                intensity=self.redact_intensity,
                brush_mode=self.brush_mode,
                opacity=self.item_opacity,
                shadow=self.item_shadow,
                points=list(points),
                strokes=[list(points)],
            )
            self._pen_base_cache = self.doc.render_pre_postfx(exclude_index=None)
            idx = self.doc.add_item(item)
            self._active_pen_item_idx = idx
            self.selected_item_idx = None
            if use_live_qt:
                self._dirty_since_export = True
                self._pen_live_dirty = True
                self.canvas.append_live_pen_stroke(f_stroke)
                self._pen_post_timer.start()
            else:
                self._refresh_canvas_fast_pen(idx)
            return

        self._reset_pen_session()
        if len(points) < 2 and self.active_tool == "mosaic_brush":
            points = [points[0], (points[0][0] + 1, points[0][1])]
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
            outline_color="",
            outline_width=self.outline_width,
            pen_style="normal",
            intensity=self.redact_intensity,
            brush_mode=self.brush_mode,
            opacity=self.item_opacity,
            shadow=self.item_shadow,
            points=list(points),
            strokes=[list(points)],
        )
        self.doc.add_item(item)
        self.selected_item_idx = None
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
            outline_color=(self.outline_color if (tool == "rect_text" and self.text_outline and self.text_custom_outline) else ""),
            outline_width=self.outline_width,
            font_path=self.font_path,
            double_outline=self.text_double_outline,
            intensity=self.redact_intensity,
            tail_dir=self.callout_tail_dir,
            arrow_style=self.arrow_style,
            line_style=self.line_style,
            opacity=self.item_opacity,
            shadow=self.item_shadow,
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

    def run_resize_dialog(self) -> None:
        base = self.doc.active_base_image
        dlg = ResizeImageDialog(base.width, base.height, self)
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return
        new_w, new_h, resampling = dlg.selected_result()
        if not self.doc.resize_base_image(new_w, new_h, resampling):
            return
        self._refresh_canvas()
        self._toast(f"サイズを変更しました: {new_w}×{new_h} px（Undo可）")

    def apply_interactive_perspective(self) -> None:
        pts = self.canvas.get_perspective_points()
        if not pts:
            self.cancel_perspective_correction()
            return
        try:
            warped = apply_perspective_correction(self.doc.active_base_image, pts)
        except ValueError as exc:
            self._toast(str(exc))
            return
        self.doc.apply_ai_background_removal(warped, label="台形/パース補正", reset_alpha_fx=False)
        self.select_tool("select")
        self._refresh_canvas()
        self._toast(f"台形/パース補正を適用しました ({warped.width}×{warped.height} px・Undo可)")

    def cancel_perspective_correction(self) -> None:
        self.canvas.clear_perspective_mode()
        self.select_tool("select")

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
        self._hist_timer.stop()
        if self._ocr_runner.is_running:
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

        worker = _OcrWorker(self.doc.active_base_image, lang_tag=lang_tag, task_kind=task_kind)
        BackgroundTaskRunner.connect_queued(worker.finished, self._on_async_ocr_finished)
        self._ocr_runner.start(worker)

    def _on_async_ocr_finished(self, ocr_res: OcrResult, task_kind: str) -> None:
        self._ocr_runner.cleanup()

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
            dlg = OcrResultDialog(ocr_res, self, api_key=str(self.config.get("gemini_api_key", "")))
            dlg.exec()

    def run_auto_redact(self) -> None:
        self._start_async_ocr("redact")

    def run_auto_face_redact(self) -> None:
        boxes = detect_face_boxes(self.doc.active_base_image)
        if not boxes:
            self._toast("画像内に顔が検出されませんでした")
            return
        mode = str(self.config.get("redact_mode", "mosaic"))
        if mode not in ("mosaic", "blur", "black"):
            mode = "mosaic"
        items = [
            AnnotationItem(
                kind=mode,
                x0=r.x,
                y0=r.y,
                x1=r.right,
                y1=r.bottom,
                intensity=self.redact_intensity,
                opacity=1.0,
            )
            for r in boxes
        ]
        self.doc.add_items(items)
        self._refresh_canvas()
        self._toast(f"顔 {len(items)} 件を自動マスクしました（Undo可）")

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
