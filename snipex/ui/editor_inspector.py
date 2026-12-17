from __future__ import annotations

from typing import TYPE_CHECKING

import numpy as np
from PIL import Image
from PySide6.QtCore import QPointF, QSize, Qt
from PySide6.QtGui import QColor, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QScrollArea,
    QSlider,
    QVBoxLayout,
    QWidget,
)

from ..image_effects import GRADIENT_PRESETS
from .icons import svg_icon
from .widgets import CollapsibleSection, attach_slider_value_bubble

if TYPE_CHECKING:
    from .editor import EditorWindow


class _HistogramWidget(QWidget):
    """Lightweight real-time RGB histogram graph for photo tone grading (#17)."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setFixedHeight(54)
        self._bins: tuple[np.ndarray, np.ndarray, np.ndarray] | None = None

    def update_image(self, img: Image.Image) -> None:
        thumb = img.convert("RGB")
        thumb.thumbnail((160, 160), Image.Resampling.BILINEAR)
        arr = np.asarray(thumb, dtype=np.uint8)
        r_h, _ = np.histogram(arr[..., 0], bins=64, range=(0, 256))
        g_h, _ = np.histogram(arr[..., 1], bins=64, range=(0, 256))
        b_h, _ = np.histogram(arr[..., 2], bins=64, range=(0, 256))
        peak = max(1, int(max(r_h.max(), g_h.max(), b_h.max())))
        self._bins = (r_h / peak, g_h / peak, b_h / peak)
        self.update()

    def paintEvent(self, _event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        w, h = self.width(), self.height()
        p.setPen(QPen(QColor(255, 255, 255, 32), 1))
        p.setBrush(QColor(8, 8, 12, 175))
        p.drawRoundedRect(0, 0, w - 1, h - 1, 6, 6)
        if self._bins is None:
            p.end()
            return

        r_h, g_h, b_h = self._bins
        n = len(r_h)
        step = (w - 6) / max(1, n - 1)
        for vals, stroke_col, fill_col in (
            (r_h, QColor(248, 113, 113, 200), QColor(248, 113, 113, 45)),
            (g_h, QColor(74, 222, 128, 200), QColor(74, 222, 128, 45)),
            (b_h, QColor(96, 165, 250, 210), QColor(96, 165, 250, 50)),
        ):
            path = QPainterPath()
            path.moveTo(3.0, float(h - 3))
            for idx, v in enumerate(vals):
                x = 3.0 + idx * step
                y = (h - 3) - float(v) * (h - 8)
                path.lineTo(x, y)
            path.lineTo(float(w - 3), float(h - 3))
            path.closeSubpath()
            p.setPen(QPen(stroke_col, 1.1))
            p.setBrush(fill_col)
            p.drawPath(path)
        p.end()


def _make_inspector_scroll(width: int = 276) -> tuple[QScrollArea, QVBoxLayout]:
    scroll = QScrollArea()
    scroll.setObjectName("inspectorScroll")
    scroll.setWidgetResizable(True)
    scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
    scroll.setFrameShape(QFrame.Shape.NoFrame)
    scroll.setFixedWidth(width)

    panel = QWidget()
    panel.setStyleSheet("background: transparent;")
    lay = QVBoxLayout(panel)
    lay.setContentsMargins(8, 8, 10, 10)
    lay.setSpacing(6)
    scroll.setWidget(panel)
    return scroll, lay


def build_editor_inspectors(editor: EditorWindow) -> tuple[QScrollArea, QScrollArea]:
    """Build left (style + photo grading) and right (frame + tools + export) inspector panels."""
    left_scroll, left_lay = _make_inspector_scroll(276)
    right_scroll, right_lay = _make_inspector_scroll(276)

    collapsed_set = set(editor.config.get("editor_collapsed_sections", []) or [])
    editor._inspector_sections = {}

    def _sec(target_lay: QVBoxLayout, key: str, title: str) -> QVBoxLayout:
        box = CollapsibleSection(
            key,
            title,
            collapsed=(key in collapsed_set),
            on_toggled=editor._on_section_toggled,
        )
        editor._inspector_sections[key] = box
        target_lay.addWidget(box)
        return box.body_layout

    # --- Left Panel: Style, Presets/Enhance, Photo Tone/Straighten ---
    s_style = _sec(left_lay, "style", "スタイル（選択中注釈にも即反映）")
    style_row = QHBoxLayout()
    style_row.setSpacing(6)
    editor.color_btn = QPushButton("色")
    editor.color_btn.setFixedSize(46, 30)
    editor.color_btn.clicked.connect(editor._pick_color)
    editor._refresh_color_btn()
    style_row.addWidget(editor.color_btn)

    # Quick visual thickness preset dots (2 / 4 / 8 / 14 px)
    editor._width_preset_btns = {}
    for px_val, dot_size in ((2, 6), (4, 9), (8, 13), (14, 17)):
        b = QPushButton("●")
        b.setCheckable(True)
        b.setFixedSize(36, 30)
        b.setToolTip(f"太さ {px_val} px")
        b.setStyleSheet(f"QPushButton {{ font-size: {dot_size}px; padding: 0; }}")
        b.clicked.connect(lambda _c=False, v=px_val: editor._apply_width_preset(v))
        style_row.addWidget(b)
        editor._width_preset_btns[px_val] = b
    style_row.addStretch()
    s_style.addLayout(style_row)

    width_row = QHBoxLayout()
    width_row.setSpacing(8)
    editor.width_lbl = QLabel(f"太さ: {editor.stroke_width} px")
    editor.width_lbl.setFixedWidth(68)
    editor.width_lbl.setStyleSheet("font-size: 11px; border: none; background: transparent;")
    editor.width_slider = QSlider(Qt.Orientation.Horizontal)
    editor.width_slider.setRange(1, 20)
    editor.width_slider.setValue(editor.stroke_width)
    editor.width_slider.valueChanged.connect(editor._on_width_preview)
    editor.width_slider.sliderReleased.connect(editor._commit_width_change)
    attach_slider_value_bubble(editor.width_slider, lambda v: f"{v} px")
    width_row.addWidget(editor.width_lbl)
    width_row.addWidget(editor.width_slider, 1)
    s_style.addLayout(width_row)
    editor._sync_width_ui(editor.stroke_width)

    editor.intensity_lbl = QLabel(f"モザイク/ぼかし強度: {editor.redact_intensity}")
    editor.intensity_lbl.setStyleSheet("font-size: 11px; border: none; background: transparent;")
    s_style.addWidget(editor.intensity_lbl)

    editor.intensity_slider = QSlider(Qt.Orientation.Horizontal)
    editor.intensity_slider.setRange(4, 32)
    editor.intensity_slider.setValue(editor.redact_intensity)
    editor.intensity_slider.valueChanged.connect(editor._on_intensity_preview)
    editor.intensity_slider.sliderReleased.connect(editor._commit_intensity_change)
    attach_slider_value_bubble(editor.intensity_slider, lambda v: f"強度 {v}")
    s_style.addWidget(editor.intensity_slider)

    # Text font size & auto-contrast outline
    font_row = QHBoxLayout()
    font_row.setSpacing(6)
    editor.font_lbl = QLabel(f"文字: {editor.font_size} px")
    editor.font_lbl.setFixedWidth(68)
    editor.font_lbl.setStyleSheet("font-size: 11px; border: none; background: transparent;")
    editor.font_slider = QSlider(Qt.Orientation.Horizontal)
    editor.font_slider.setRange(10, 64)
    editor.font_slider.setValue(editor.font_size)
    editor.font_slider.valueChanged.connect(editor._on_font_size_preview)
    editor.font_slider.sliderReleased.connect(editor._commit_font_size_change)
    attach_slider_value_bubble(editor.font_slider, lambda v: f"{v} px")
    font_row.addWidget(editor.font_lbl)
    font_row.addWidget(editor.font_slider, 1)
    s_style.addLayout(font_row)

    editor.text_outline_chk = QCheckBox("テキストに自動コントラスト縁取り")
    editor.text_outline_chk.setChecked(editor.text_outline)
    editor.text_outline_chk.toggled.connect(editor._on_text_outline_toggled)
    s_style.addWidget(editor.text_outline_chk)

    # Freehand brush mode & Callout tail direction
    extra_style_row = QHBoxLayout()
    extra_style_row.setSpacing(4)
    editor.brush_mode_combo = QComboBox()
    editor.brush_mode_combo.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
    editor.brush_mode_combo.setMinimumContentsLength(4)
    editor.brush_mode_combo.setFixedHeight(25)
    editor.brush_mode_combo.setToolTip("自由塗りブラシのマスク方式")
    for blbl, bval in (("塗:モザイク", "mosaic"), ("塗:ぼかし", "blur"), ("塗:黒塗り", "black")):
        editor.brush_mode_combo.addItem(blbl, bval)
    editor.brush_mode_combo.currentIndexChanged.connect(editor._on_brush_mode_changed)

    editor.tail_dir_combo = QComboBox()
    editor.tail_dir_combo.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
    editor.tail_dir_combo.setMinimumContentsLength(4)
    editor.tail_dir_combo.setFixedHeight(25)
    editor.tail_dir_combo.setToolTip("吹き出しのしっぽ向き")
    for tlbl, tval in (("吹出:下左", "bl"), ("吹出:下右", "br"), ("吹出:上左", "tl"), ("吹出:上右", "tr")):
        editor.tail_dir_combo.addItem(tlbl, tval)
    editor.tail_dir_combo.currentIndexChanged.connect(editor._on_tail_dir_changed)

    extra_style_row.addWidget(editor.brush_mode_combo, 1)
    extra_style_row.addWidget(editor.tail_dir_combo, 1)
    s_style.addLayout(extra_style_row)

    # Arrow shape (single/double/curve) & Line style (solid/dashed) (#10)
    arrow_line_row = QHBoxLayout()
    arrow_line_row.setSpacing(4)
    editor.arrow_style_combo = QComboBox()
    editor.arrow_style_combo.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
    editor.arrow_style_combo.setMinimumContentsLength(4)
    editor.arrow_style_combo.setFixedHeight(25)
    editor.arrow_style_combo.setToolTip("矢印の形状（通常 / 両端 / 曲線）")
    for albl, aval in (("矢印:通常", "single"), ("矢印:両端", "double"), ("矢印:曲線", "curve")):
        editor.arrow_style_combo.addItem(albl, aval)
    editor.arrow_style_combo.currentIndexChanged.connect(editor._on_arrow_style_changed)

    editor.line_style_combo = QComboBox()
    editor.line_style_combo.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
    editor.line_style_combo.setMinimumContentsLength(4)
    editor.line_style_combo.setFixedHeight(25)
    editor.line_style_combo.setToolTip("線種（実線 / 破線 — 矢印・枠線・楕円）")
    for llbl, lval in (("線種:実線", "solid"), ("線種:破線", "dashed")):
        editor.line_style_combo.addItem(llbl, lval)
    editor.line_style_combo.currentIndexChanged.connect(editor._on_line_style_changed)

    arrow_line_row.addWidget(editor.arrow_style_combo, 1)
    arrow_line_row.addWidget(editor.line_style_combo, 1)
    s_style.addLayout(arrow_line_row)

    # 1.5 Non-destructive Image Quality Enhancement & Style Presets
    s_enh = _sec(left_lay, "enhance", "加工スタイル・画質補正（非破壊）")
    sp_row = QHBoxLayout()
    sp_row.setSpacing(4)
    editor.style_preset_combo = QComboBox()
    editor.style_preset_combo.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
    editor.style_preset_combo.setMinimumContentsLength(4)
    editor.style_preset_combo.setFixedHeight(26)
    editor._reload_style_presets()

    btn_sp_apply = QPushButton("適用")
    btn_sp_apply.setObjectName("compactBtn")
    btn_sp_apply.setFixedSize(36, 26)
    btn_sp_apply.setToolTip("選択中の加工スタイルを適用")
    btn_sp_apply.clicked.connect(editor._apply_selected_style_preset)

    btn_sp_save = QPushButton("保存")
    btn_sp_save.setObjectName("compactBtn")
    btn_sp_save.setFixedSize(36, 26)
    btn_sp_save.setToolTip("現在の画質補正・フレーム設定をプリセット保存")
    btn_sp_save.clicked.connect(editor._save_current_style_preset)

    btn_sp_del = QPushButton("×")
    btn_sp_del.setObjectName("compactBtn")
    btn_sp_del.setFixedSize(24, 26)
    btn_sp_del.setToolTip("選択中の加工スタイルを削除")
    btn_sp_del.clicked.connect(editor._delete_selected_style_preset)

    sp_row.addWidget(editor.style_preset_combo, 1)
    sp_row.addWidget(btn_sp_apply)
    sp_row.addWidget(btn_sp_save)
    sp_row.addWidget(btn_sp_del)
    s_enh.addLayout(sp_row)

    enh_top = QHBoxLayout()
    enh_top.setSpacing(5)
    editor.btn_auto_enhance = QPushButton("✨ 自動補正")
    editor.btn_auto_enhance.setCheckable(True)
    editor.btn_auto_enhance.setFixedHeight(26)
    editor.btn_auto_enhance.setToolTip("オートレベル＋軽シャープでくっきり鮮やかに補正")
    editor.btn_auto_enhance.clicked.connect(editor._on_auto_enhance_toggled)

    btn_enh_reset = QPushButton("リセット")
    btn_enh_reset.setObjectName("compactBtn")
    btn_enh_reset.setFixedHeight(26)
    btn_enh_reset.setFixedWidth(68)
    btn_enh_reset.clicked.connect(editor._reset_enhance)
    enh_top.addWidget(editor.btn_auto_enhance, 1)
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

    editor.enh_bright_lbl, editor.enh_bright_slider = _make_slider_row(
        s_enh,
        "明るさ: 100%",
        50,
        150,
        100,
        lambda v: editor._on_enhance_preview("brightness", v),
        lambda: editor._commit_enhance_slider("brightness"),
        unit="%",
    )
    editor.enh_contrast_lbl, editor.enh_contrast_slider = _make_slider_row(
        s_enh,
        "コントラスト: 100%",
        50,
        150,
        100,
        lambda v: editor._on_enhance_preview("contrast", v),
        lambda: editor._commit_enhance_slider("contrast"),
        unit="%",
    )
    editor.enh_sat_lbl, editor.enh_sat_slider = _make_slider_row(
        s_enh,
        "彩度: 100%",
        0,
        180,
        100,
        lambda v: editor._on_enhance_preview("saturation", v),
        lambda: editor._commit_enhance_slider("saturation"),
        unit="%",
    )
    editor.enh_sharp_lbl, editor.enh_sharp_slider = _make_slider_row(
        s_enh,
        "シャープ: 100%",
        50,
        250,
        100,
        lambda v: editor._on_enhance_preview("sharpness", v),
        lambda: editor._commit_enhance_slider("sharpness"),
        unit="%",
    )

    # 1.6 Photo Color Grading, Free Rotate & Color Pop (#1, #2, #3, #6, #13, #16, #17)
    s_photo = _sec(left_lay, "photo_grade", "写真トーン・傾き補正（非破壊）")
    editor.histogram_widget = _HistogramWidget()
    editor.histogram_widget.setToolTip("RGB 輝度ヒストグラム（白飛び・黒潰れ確認）")
    s_photo.addWidget(editor.histogram_widget)
    editor.photo_temp_lbl, editor.photo_temp_slider = _make_slider_row(
        s_photo,
        "色温度: 0",
        -100,
        100,
        0,
        lambda v: editor._on_photo_slider_preview("temperature", v),
        lambda: editor._commit_photo_slider("temperature"),
    )
    editor.photo_temp_slider.setStyleSheet(
        "QSlider::groove:horizontal { height: 5px; border-radius: 3px; "
        "background: qlineargradient(x1:0, y1:0, x2:1, y2:0, stop:0 #38bdf8, stop:0.5 #94a3b8, stop:1 #fb923c); }"
        "QSlider::sub-page:horizontal { background: transparent; }"
    )
    editor.photo_tint_lbl, editor.photo_tint_slider = _make_slider_row(
        s_photo,
        "ティント: 0",
        -100,
        100,
        0,
        lambda v: editor._on_photo_slider_preview("tint", v),
        lambda: editor._commit_photo_slider("tint"),
    )
    editor.photo_tint_slider.setStyleSheet(
        "QSlider::groove:horizontal { height: 5px; border-radius: 3px; "
        "background: qlineargradient(x1:0, y1:0, x2:1, y2:0, stop:0 #4ade80, stop:0.5 #94a3b8, stop:1 #e879f9); }"
        "QSlider::sub-page:horizontal { background: transparent; }"
    )
    editor.photo_hi_lbl, editor.photo_hi_slider = _make_slider_row(
        s_photo,
        "ハイライト: 0",
        -100,
        100,
        0,
        lambda v: editor._on_photo_slider_preview("highlights", v),
        lambda: editor._commit_photo_slider("highlights"),
    )
    editor.photo_sh_lbl, editor.photo_sh_slider = _make_slider_row(
        s_photo,
        "シャドウ: 0",
        -100,
        100,
        0,
        lambda v: editor._on_photo_slider_preview("shadows", v),
        lambda: editor._commit_photo_slider("shadows"),
    )
    editor.photo_vig_lbl, editor.photo_vig_slider = _make_slider_row(
        s_photo,
        "ビネット: 0%",
        0,
        100,
        0,
        lambda v: editor._on_photo_slider_preview("vignette", v),
        lambda: editor._commit_photo_slider("vignette"),
        unit="%",
    )
    editor.photo_grain_lbl, editor.photo_grain_slider = _make_slider_row(
        s_photo,
        "グレイン: 0%",
        0,
        100,
        0,
        lambda v: editor._on_photo_slider_preview("grain", v),
        lambda: editor._commit_photo_slider("grain"),
        unit="%",
    )
    editor.photo_fade_lbl, editor.photo_fade_slider = _make_slider_row(
        s_photo,
        "フェード: 0%",
        0,
        100,
        0,
        lambda v: editor._on_photo_slider_preview("fade", v),
        lambda: editor._commit_photo_slider("fade"),
        unit="%",
    )
    editor.photo_ang_lbl, editor.photo_ang_slider = _make_slider_row(
        s_photo,
        "傾き: 0°",
        -45,
        45,
        0,
        lambda v: editor._on_photo_slider_preview("free_angle", v),
        lambda: editor._commit_photo_slider("free_angle"),
        unit="°",
    )

    cpop_row = QHBoxLayout()
    cpop_row.setSpacing(4)
    editor.color_pop_chk = QCheckBox("カラーポップ")
    editor.color_pop_chk.setToolTip("指定した1色だけを残して周囲をモノクロ化")
    editor.color_pop_chk.toggled.connect(editor._on_color_pop_toggled)
    editor.btn_color_pop_pick = QPushButton("スポイト")
    editor.btn_color_pop_pick.setObjectName("compactBtn")
    editor.btn_color_pop_pick.setCheckable(True)
    editor.btn_color_pop_pick.setFixedHeight(24)
    editor.btn_color_pop_pick.setToolTip("画像上をクリックして残したい色を直接取得（モノクロ化前の元色を取得）")
    editor.btn_color_pop_pick.clicked.connect(lambda: editor.select_tool("color_pop_pick"))
    editor.btn_color_pop = QPushButton("色")
    editor.btn_color_pop.setFixedSize(34, 24)
    editor.btn_color_pop.clicked.connect(editor._pick_color_pop_color)
    editor._refresh_color_pop_btn()
    cpop_row.addWidget(editor.color_pop_chk, 1)
    cpop_row.addWidget(editor.btn_color_pop_pick)
    cpop_row.addWidget(editor.btn_color_pop)
    s_photo.addLayout(cpop_row)

    editor.color_pop_tol_lbl, editor.color_pop_tol_slider = _make_slider_row(
        s_photo,
        "許容幅: 38",
        10,
        90,
        38,
        lambda v: editor._on_photo_slider_preview("color_pop_tolerance", v),
        lambda: editor._commit_photo_slider("color_pop_tolerance"),
    )

    left_lay.addStretch()

    # --- Right Panel: Frame, Transform/Cutout/OCR, Export ---
    s_frame = _sec(right_lay, "frame", "背景フレーム装飾（非破壊）")
    editor.frame_chk = QCheckBox("グラデーション背景＋角丸・影")
    editor.frame_chk.setChecked(False)
    editor.frame_chk.toggled.connect(editor._on_frame_changed)
    s_frame.addWidget(editor.frame_chk)

    swatch_grid = QGridLayout()
    swatch_grid.setSpacing(5)
    editor._swatch_buttons = {}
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
        btn.clicked.connect(lambda _c=False, n=name: editor._on_swatch_clicked(n))
        swatch_grid.addWidget(btn, idx // 4, idx % 4)
        editor._swatch_buttons[name] = btn

    # Custom 2-color gradient swatch button in 8th slot
    editor.btn_custom_grad = QPushButton("2色")
    editor.btn_custom_grad.setCheckable(True)
    editor.btn_custom_grad.setMinimumWidth(0)
    editor.btn_custom_grad.setFixedHeight(24)
    editor.btn_custom_grad.setToolTip("カスタム2色グラデーションを選択")
    editor._refresh_custom_grad_btn()
    editor.btn_custom_grad.clicked.connect(editor._pick_custom_gradient)
    swatch_grid.addWidget(editor.btn_custom_grad, 1, 3)
    s_frame.addLayout(swatch_grid)

    # Blurred screenshot backdrop + aspect fit + border
    bg_row = QHBoxLayout()
    bg_row.setSpacing(5)
    editor.btn_blur_bg = QPushButton("ぼかし背景")
    editor.btn_blur_bg.setObjectName("compactBtn")
    editor.btn_blur_bg.setCheckable(True)
    editor.btn_blur_bg.setFixedHeight(25)
    editor.btn_blur_bg.setToolTip("キャプチャ自身をぼかした背景を敷く")
    editor.btn_blur_bg.clicked.connect(editor._on_blur_bg_clicked)

    editor.frame_aspect_combo = QComboBox()
    editor.frame_aspect_combo.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
    editor.frame_aspect_combo.setMinimumContentsLength(4)
    editor.frame_aspect_combo.setFixedHeight(25)
    for albl, aval in (("比率:自動", "auto"), ("16:9", "16:9"), ("4:3", "4:3"), ("1:1", "1:1")):
        editor.frame_aspect_combo.addItem(albl, aval)
    editor.frame_aspect_combo.currentIndexChanged.connect(editor._on_frame_aspect_changed)

    editor.frame_border_chk = QCheckBox("枠線")
    editor.frame_border_chk.setChecked(True)
    editor.frame_border_chk.toggled.connect(editor._on_frame_border_toggled)

    bg_row.addWidget(editor.btn_blur_bg, 1)
    bg_row.addWidget(editor.frame_aspect_combo, 1)
    bg_row.addWidget(editor.frame_border_chk)
    s_frame.addLayout(bg_row)

    editor.frame_pad_lbl, editor.frame_pad_slider = _make_slider_row(
        s_frame,
        "余白: 48",
        0,
        120,
        48,
        lambda v: editor._on_frame_slider_preview("frame_padding", v),
        lambda: editor._commit_frame_slider("frame_padding"),
        unit="px",
    )
    editor.frame_rad_lbl, editor.frame_rad_slider = _make_slider_row(
        s_frame,
        "角丸: 14",
        0,
        40,
        14,
        lambda v: editor._on_frame_slider_preview("frame_radius", v),
        lambda: editor._commit_frame_slider("frame_radius"),
        unit="px",
    )
    editor.frame_shd_lbl, editor.frame_shd_slider = _make_slider_row(
        s_frame,
        "影: 24",
        0,
        48,
        24,
        lambda v: editor._on_frame_slider_preview("frame_shadow", v),
        lambda: editor._commit_frame_slider("frame_shadow"),
    )

    # Non-destructive watermark
    wm_row = QHBoxLayout()
    wm_row.setSpacing(6)
    editor.watermark_chk = QCheckBox("透かし")
    editor.watermark_chk.setChecked(False)
    editor.watermark_chk.toggled.connect(editor._on_watermark_changed)
    editor.watermark_edit = QLineEdit(str(editor.config.get("watermark_text", "@Snipex")))
    editor.watermark_edit.setPlaceholderText("@username など")
    editor.watermark_edit.editingFinished.connect(editor._on_watermark_text_committed)
    wm_row.addWidget(editor.watermark_chk)
    wm_row.addWidget(editor.watermark_edit, 1)
    s_frame.addLayout(wm_row)

    # Watermark position & opacity (#19)
    wm_opt_row = QHBoxLayout()
    wm_opt_row.setSpacing(5)
    editor.watermark_pos_combo = QComboBox()
    editor.watermark_pos_combo.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
    editor.watermark_pos_combo.setMinimumContentsLength(4)
    editor.watermark_pos_combo.setFixedHeight(24)
    for wlbl, wval in (
        ("右下", "br"),
        ("左下", "bl"),
        ("右上", "tr"),
        ("左上", "tl"),
        ("中央", "center"),
        ("全面タイル", "tile"),
    ):
        editor.watermark_pos_combo.addItem(wlbl, wval)
    editor.watermark_pos_combo.currentIndexChanged.connect(editor._on_watermark_options_changed)
    editor.watermark_op_lbl = QLabel("濃さ: 65%")
    editor.watermark_op_lbl.setFixedWidth(58)
    editor.watermark_op_lbl.setStyleSheet("font-size: 10.5px; border: none; background: transparent;")
    editor.watermark_op_slider = QSlider(Qt.Orientation.Horizontal)
    editor.watermark_op_slider.setRange(15, 100)
    editor.watermark_op_slider.setValue(65)
    editor.watermark_op_slider.valueChanged.connect(lambda v: editor.watermark_op_lbl.setText(f"濃さ: {v}%"))
    editor.watermark_op_slider.sliderReleased.connect(editor._on_watermark_options_changed)
    wm_opt_row.addWidget(editor.watermark_pos_combo, 1)
    wm_opt_row.addWidget(editor.watermark_op_lbl)
    wm_opt_row.addWidget(editor.watermark_op_slider, 1)
    s_frame.addLayout(wm_opt_row)

    wm_logo_row = QHBoxLayout()
    wm_logo_row.setSpacing(4)
    editor.btn_wm_logo = QPushButton("ロゴPNG透かし...")
    editor.btn_wm_logo.setObjectName("compactBtn")
    editor.btn_wm_logo.setMinimumWidth(0)
    editor.btn_wm_logo.setToolTip("PNG ロゴ画像を透かしとして配置（位置・濃さ・全面タイル対応）")
    editor.btn_wm_logo.clicked.connect(editor._pick_watermark_logo)
    editor.btn_wm_logo_clear = QPushButton("解除")
    editor.btn_wm_logo_clear.setObjectName("compactBtn")
    editor.btn_wm_logo_clear.setFixedWidth(44)
    editor.btn_wm_logo_clear.setToolTip("ロゴ透かしを解除してテキスト透かしに戻す")
    editor.btn_wm_logo_clear.clicked.connect(editor._clear_watermark_logo)
    wm_logo_row.addWidget(editor.btn_wm_logo, 1)
    wm_logo_row.addWidget(editor.btn_wm_logo_clear)
    s_frame.addLayout(wm_logo_row)

    # 3. Transform, Trim, Canvas Expand & Smart OCR/QR
    s_edit = _sec(right_lay, "edit_ocr", "編集・回転・OCR・保護")

    tf_row = QHBoxLayout()
    tf_row.setSpacing(4)
    for icon_name, tip, slot in (
        ("rotate_left", "左に90°回転", lambda: editor._apply_transform("rot_l")),
        ("rotate_right", "右に90°回転", lambda: editor._apply_transform("rot_r")),
        ("flip_h", "左右反転", lambda: editor._apply_transform("flip_h")),
        ("flip_v", "上下反転", lambda: editor._apply_transform("flip_v")),
    ):
        tb_btn = QPushButton("")
        tb_btn.setIcon(svg_icon(icon_name, None, 15))
        tb_btn.setIconSize(QSize(15, 15))
        tb_btn.setMinimumWidth(0)
        tb_btn.setFixedHeight(28)
        tb_btn.setToolTip(tip)
        tb_btn.clicked.connect(slot)
        tf_row.addWidget(tb_btn)
        editor._themed_icon_buttons.append((tb_btn, icon_name))
    s_edit.addLayout(tf_row)

    trim_exp_row = QHBoxLayout()
    trim_exp_row.setSpacing(4)
    btn_autotrim = QPushButton("余白トリム")
    btn_autotrim.setObjectName("compactBtn")
    btn_autotrim.setIcon(svg_icon("trim"))
    btn_autotrim.setToolTip("周囲の単色余白を自動で切り落とす")
    btn_autotrim.clicked.connect(editor.run_auto_trim)

    btn_expand = QPushButton("余白拡張")
    btn_expand.setObjectName("compactBtn")
    btn_expand.setIcon(svg_icon("expand"))
    btn_expand.setToolTip("上下左右に40pxの余白を追加して吹き出し等のスペースを広げる")
    btn_expand.clicked.connect(editor.run_expand_canvas)
    editor._themed_icon_buttons.append((btn_expand, "expand"))

    trim_exp_row.addWidget(btn_autotrim, 1)
    trim_exp_row.addWidget(btn_expand, 1)
    s_edit.addLayout(trim_exp_row)

    # Image Stamp (#11) & Color-Key Background Transparency (#15)
    stamp_key_row = QHBoxLayout()
    stamp_key_row.setSpacing(4)
    btn_stamp = QPushButton("画像貼付")
    btn_stamp.setObjectName("compactBtn")
    btn_stamp.setToolTip("クリップボードまたはファイルから画像・ロゴをスタンプ合成")
    btn_stamp.clicked.connect(editor.insert_image_stamp)

    editor.btn_color_key = QPushButton("背景透過")
    editor.btn_color_key.setObjectName("compactBtn")
    editor.btn_color_key.setCheckable(True)
    editor.btn_color_key.setToolTip("クリックした色を透過抜き（PNG保存対応）")
    editor.btn_color_key.clicked.connect(lambda: editor.select_tool("color_key"))

    stamp_key_row.addWidget(btn_stamp, 1)
    stamp_key_row.addWidget(editor.btn_color_key, 1)
    s_edit.addLayout(stamp_key_row)

    editor.btn_ai_bg_remove = QPushButton("✨ AI背景透過 (NB3)")
    editor.btn_ai_bg_remove.setObjectName("accentBtn")
    editor.btn_ai_bg_remove.setMinimumWidth(0)
    editor.btn_ai_bg_remove.setFixedHeight(28)
    editor.btn_ai_bg_remove.setToolTip(
        "Nano Banana 3 (Gemini API) を使って人物・オブジェクト以外の背景を自動透過します（Undo対応）"
    )
    editor.btn_ai_bg_remove.clicked.connect(editor.run_ai_bg_remove)
    s_edit.addWidget(editor.btn_ai_bg_remove)

    ai_sub_row = QHBoxLayout()
    ai_sub_row.setSpacing(3)
    editor.btn_ai_edit = QPushButton("AI編集")
    editor.btn_ai_edit.setObjectName("compactBtn")
    editor.btn_ai_edit.setMinimumWidth(0)
    editor.btn_ai_edit.setToolTip("プロンプト指定で不要物消し・背景変更・質感編集 (Nano Banana 3)")
    editor.btn_ai_edit.clicked.connect(editor.run_ai_edit)

    editor.btn_ai_upscale = QPushButton("高解像")
    editor.btn_ai_upscale.setObjectName("compactBtn")
    editor.btn_ai_upscale.setMinimumWidth(0)
    editor.btn_ai_upscale.setToolTip("Nano Banana 3 で 2K / 4K へ鮮明に高解像度化")
    editor.btn_ai_upscale.clicked.connect(editor.run_ai_upscale)

    btn_bg_fill = QPushButton("背景差替")
    btn_bg_fill.setObjectName("compactBtn")
    btn_bg_fill.setMinimumWidth(0)
    btn_bg_fill.setToolTip("透過した画像の背後に単色・グラデーション背景をワンクリック合成")
    btn_bg_fill.clicked.connect(editor.open_bg_fill_menu)
    editor.btn_bg_fill = btn_bg_fill

    ai_sub_row.addWidget(editor.btn_ai_edit, 1)
    ai_sub_row.addWidget(editor.btn_ai_upscale, 1)
    ai_sub_row.addWidget(btn_bg_fill, 1)
    s_edit.addLayout(ai_sub_row)

    # Circle / Rounded PNG Cutout (#16)
    cutout_row = QHBoxLayout()
    cutout_row.setSpacing(4)
    btn_cut_circle = QPushButton("円形切抜")
    btn_cut_circle.setObjectName("compactBtn")
    btn_cut_circle.setToolTip("中央を円形にくり抜き（透過PNGアイコン向け）")
    btn_cut_circle.clicked.connect(lambda: editor._apply_shape_cutout("circle"))

    btn_cut_round = QPushButton("角丸切抜")
    btn_cut_round.setObjectName("compactBtn")
    btn_cut_round.setToolTip("四隅を透過角丸にくり抜き")
    btn_cut_round.clicked.connect(lambda: editor._apply_shape_cutout("rounded"))

    btn_cut_clear = QPushButton("解除")
    btn_cut_clear.setObjectName("compactBtn")
    btn_cut_clear.setFixedWidth(44)
    btn_cut_clear.setToolTip("円形/角丸切り抜きを解除")
    btn_cut_clear.clicked.connect(lambda: editor._apply_shape_cutout("none"))

    cutout_row.addWidget(btn_cut_circle, 1)
    cutout_row.addWidget(btn_cut_round, 1)
    cutout_row.addWidget(btn_cut_clear)
    s_edit.addLayout(cutout_row)

    # Color-key tolerance (#4) & Rounded cutout radius (#5)
    editor.color_key_tol_lbl, editor.color_key_tol_slider = _make_slider_row(
        s_edit,
        "透過許容: 32",
        5,
        100,
        editor.color_key_tolerance,
        editor._on_color_key_tol_changed,
        lambda: None,
    )
    editor.cutout_rad_lbl, editor.cutout_rad_slider = _make_slider_row(
        s_edit,
        "切抜角丸: 40px",
        8,
        200,
        editor.cutout_radius,
        editor._on_cutout_radius_changed,
        editor._commit_cutout_radius,
        unit="px",
    )

    ocr_lang_row = QHBoxLayout()
    ocr_lang_row.addWidget(QLabel("OCR言語:"))
    editor.ocr_lang_combo = QComboBox()
    editor.ocr_lang_combo.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
    editor.ocr_lang_combo.setMinimumContentsLength(6)
    editor.ocr_lang_combo.addItem("自動 (OS設定)", "auto")
    editor.ocr_lang_combo.addItem("日本語 (ja-JP)", "ja-JP")
    editor.ocr_lang_combo.addItem("英語 (en-US)", "en-US")
    saved_lang = str(editor.config.get("ocr_language", "auto"))
    lidx = editor.ocr_lang_combo.findData(saved_lang)
    if lidx >= 0:
        editor.ocr_lang_combo.setCurrentIndex(lidx)
    editor.ocr_lang_combo.currentIndexChanged.connect(
        lambda: editor.config.set("ocr_language", editor.ocr_lang_combo.currentData())
    )
    ocr_lang_row.addWidget(editor.ocr_lang_combo, 1)
    s_edit.addLayout(ocr_lang_row)

    editor.btn_auto_redact = QPushButton("自動機密マスク (OCR)")
    editor.btn_auto_redact.setIcon(svg_icon("shield"))
    editor.btn_auto_redact.clicked.connect(editor.run_auto_redact)
    s_edit.addWidget(editor.btn_auto_redact)

    ocr_qr_row = QHBoxLayout()
    editor.btn_ocr = QPushButton("OCR / 表")
    editor.btn_ocr.setIcon(svg_icon("ocr"))
    editor.btn_ocr.clicked.connect(editor.run_ocr_dialog)

    btn_qr = QPushButton("QR読取")
    btn_qr.setIcon(svg_icon("qr"))
    btn_qr.clicked.connect(editor.run_qr_decode)

    ocr_qr_row.addWidget(editor.btn_ocr)
    ocr_qr_row.addWidget(btn_qr)
    s_edit.addLayout(ocr_qr_row)

    # Extracted Dominant Color Palette
    pal_lbl = QLabel("主要カラーパレット (クリックでコピー)")
    pal_lbl.setObjectName("mutedLabel")
    s_edit.addWidget(pal_lbl)
    editor._palette_row = QHBoxLayout()
    editor._palette_row.setSpacing(4)
    editor._palette_buttons = []
    s_edit.addLayout(editor._palette_row)
    editor._refresh_dominant_palette()

    # 4. Export & Compression
    s_exp = _sec(right_lay, "export", "圧縮プリセット・出力")
    editor.preset_combo = QComboBox()
    editor.preset_combo.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
    editor.preset_combo.setMinimumContentsLength(8)
    presets = editor.config.get("export_presets", {})
    for key, info in presets.items():
        editor.preset_combo.addItem(info.get("label", key), key)
    active_key = editor.config.get("active_export_preset", "discord_8mb")
    idx = editor.preset_combo.findData(active_key)
    if idx >= 0:
        editor.preset_combo.setCurrentIndex(idx)
    editor.preset_combo.currentIndexChanged.connect(editor._on_export_preset_changed)
    s_exp.addWidget(editor.preset_combo)

    editor.est_size_lbl = QLabel("推定サイズ: 計算中...")
    editor.est_size_lbl.setObjectName("mutedLabel")
    s_exp.addWidget(editor.est_size_lbl)

    btn_copy_preset = QPushButton("圧縮してコピー")
    btn_copy_preset.setIcon(svg_icon("copy"))
    btn_copy_preset.setObjectName("primaryBtn")
    btn_copy_preset.clicked.connect(editor.copy_with_preset)
    s_exp.addWidget(btn_copy_preset)

    save_row = QHBoxLayout()
    save_row.setSpacing(4)
    btn_save = QPushButton("自動保存")
    btn_save.setObjectName("compactBtn")
    btn_save.setIcon(svg_icon("save"))
    btn_save.clicked.connect(editor.save_auto)

    btn_save_as = QPushButton("別名保存...")
    btn_save_as.setObjectName("compactBtn")
    btn_save_as.clicked.connect(editor.save_as)

    btn_open_dir = QPushButton("")
    btn_open_dir.setIcon(svg_icon("folder", None, 15))
    btn_open_dir.setIconSize(QSize(15, 15))
    btn_open_dir.setFixedSize(30, 30)
    btn_open_dir.setStyleSheet("QPushButton { padding: 0; }")
    btn_open_dir.setToolTip("保存先フォルダを開く")
    btn_open_dir.clicked.connect(editor.open_save_folder)
    editor._themed_icon_buttons.append((btn_open_dir, "folder"))

    save_row.addWidget(btn_save, 1)
    save_row.addWidget(btn_save_as, 1)
    save_row.addWidget(btn_open_dir)
    s_exp.addLayout(save_row)

    right_lay.addStretch()
    return left_scroll, right_scroll


def build_editor_inspector(editor: EditorWindow) -> QWidget:
    """Backward-compatible helper returning the right inspector panel."""
    _, right_scroll = build_editor_inspectors(editor)
    return right_scroll
