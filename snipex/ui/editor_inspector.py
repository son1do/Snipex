from __future__ import annotations

import math
from typing import TYPE_CHECKING

import numpy as np
from PIL import Image
from PySide6.QtCore import QPointF, QRectF, QSize, Qt
from PySide6.QtGui import QColor, QLinearGradient, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDoubleSpinBox,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QSlider,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from ..annotation_renderers import DECO_STAMP_TYPES, PEN_STYLE_OPTIONS, list_available_cute_fonts
from ..image_effects import GRADIENT_PRESETS, HSL_BANDS
from .icons import svg_icon
from .widgets import attach_slider_value_bubble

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

    def showEvent(self, event) -> None:
        super().showEvent(event)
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


class _InspectorCard(QFrame):
    """Clear visual group card with a bold header and optional modified indicator dot."""

    def __init__(self, title: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("inspectorCard")
        self._base_title = title
        self._modified = False

        outer = QVBoxLayout(self)
        outer.setContentsMargins(8, 7, 8, 8)
        outer.setSpacing(6)

        self._title_lbl = QLabel(title)
        self._title_lbl.setObjectName("inspectorCardTitle")
        self._title_lbl.setMinimumWidth(0)
        self._title_lbl.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        outer.addWidget(self._title_lbl)

        self.body_layout = QVBoxLayout()
        self.body_layout.setContentsMargins(0, 0, 0, 0)
        self.body_layout.setSpacing(6)
        outer.addLayout(self.body_layout)

    def set_modified_badge(self, active: bool) -> None:
        flag = bool(active)
        if flag == self._modified:
            return
        self._modified = flag
        self._title_lbl.setText(f"● {self._base_title}" if flag else self._base_title)


class _TabbedInspectorPanel(QFrame):
    """Sidebar inspector with top pill category tabs, per-tab scroll area, and optional pinned footer."""

    def __init__(self, width: int = 284, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("inspectorPanel")
        self.setFixedWidth(width)

        self._root = QVBoxLayout(self)
        self._root.setContentsMargins(0, 0, 0, 0)
        self._root.setSpacing(0)

        tab_wrap = QWidget()
        tab_wrap.setStyleSheet("background: transparent;")
        tw_lay = QVBoxLayout(tab_wrap)
        tw_lay.setContentsMargins(8, 8, 8, 6)
        tw_lay.setSpacing(0)

        tab_bar = QFrame()
        tab_bar.setObjectName("inspectorTabBar")
        self._tab_lay = QHBoxLayout(tab_bar)
        self._tab_lay.setContentsMargins(3, 3, 3, 3)
        self._tab_lay.setSpacing(3)
        tw_lay.addWidget(tab_bar)
        self._root.addWidget(tab_wrap)

        self._stack = QStackedWidget()
        self._stack.setStyleSheet("background: transparent;")
        self._root.addWidget(self._stack, 1)

        self._tab_buttons: list[QPushButton] = []
        self._scrolls: list[QScrollArea] = []

    def add_tab(self, label: str, tip: str = "") -> QVBoxLayout:
        idx = len(self._tab_buttons)
        btn = QPushButton(label)
        btn.setObjectName("inspectorTabBtn")
        btn.setCheckable(True)
        btn.setMinimumWidth(0)
        btn.setFixedHeight(28)
        if tip:
            btn.setToolTip(tip)
        btn.clicked.connect(lambda _c=False, i=idx: self.set_current_tab(i))
        self._tab_lay.addWidget(btn, 1)
        self._tab_buttons.append(btn)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setStyleSheet("QScrollArea { background: transparent; border: none; }")

        page = QWidget()
        page.setStyleSheet("background: transparent;")
        lay = QVBoxLayout(page)
        lay.setContentsMargins(8, 2, 8, 10)
        lay.setSpacing(8)
        scroll.setWidget(page)

        self._scrolls.append(scroll)
        self._stack.addWidget(scroll)
        if idx == 0:
            self.set_current_tab(0)
        return lay

    def set_current_tab(self, index: int) -> None:
        if not (0 <= index < len(self._tab_buttons)):
            return
        self._stack.setCurrentIndex(index)
        for i, btn in enumerate(self._tab_buttons):
            btn.blockSignals(True)
            btn.setChecked(i == index)
            btn.blockSignals(False)

    def current_tab_index(self) -> int:
        return self._stack.currentIndex()

    def set_footer(self, footer: QWidget) -> None:
        self._root.addWidget(footer)

    # QScrollArea-compatible accessors for existing tests & layout checks
    def widget(self) -> QWidget:
        cur = self._scrolls[self._stack.currentIndex()] if self._scrolls else None
        return cur.widget() if cur is not None else self

    def viewport(self) -> QWidget:
        cur = self._scrolls[self._stack.currentIndex()] if self._scrolls else None
        return cur.viewport() if cur is not None else self


class _PenStrokePreviewWidget(QWidget):
    """Live wave-stroke preview of current pen color, width, outline, style, and taper (#24)."""

    def __init__(self, editor: "EditorWindow", parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._editor = editor
        self.setFixedHeight(34)
        self.setMinimumWidth(0)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.setToolTip("現在のペン設定（色・太さ・フチ・デコ種類・入り抜き）のリアルタイムプレビュー")

    def paintEvent(self, _event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        r = QRectF(0.5, 0.5, max(1.0, self.width() - 1.0), max(1.0, self.height() - 1.0))
        p.setPen(QPen(QColor(255, 255, 255, 38), 1.0))
        p.setBrush(QColor(15, 20, 32, 185))
        p.drawRoundedRect(r, 7.0, 7.0)

        w, h = float(self.width()), float(self.height())
        pad_x = 18.0
        if w <= pad_x * 2 + 8.0:
            p.end()
            return

        ed = self._editor
        pts: list[QPointF] = []
        steps = 28
        for i in range(steps + 1):
            t = i / float(steps)
            x = pad_x + (w - pad_x * 2.0) * t
            y = h * 0.5 + math.sin(t * math.pi * 2.0) * (h * 0.23)
            pts.append(QPointF(x, y))

        path = QPainterPath(pts[0])
        for i in range(1, len(pts) - 1):
            mid = QPointF((pts[i].x() + pts[i + 1].x()) * 0.5, (pts[i].y() + pts[i + 1].y()) * 0.5)
            path.quadTo(pts[i], mid)
        path.lineTo(pts[-1])

        base_w = float(max(2, min(14, int(getattr(ed, "stroke_width", 4)))))
        ow = float(max(1, min(6, int(getattr(ed, "outline_width", 3)))))
        pstyle = str(getattr(ed, "pen_style", "normal"))
        has_out = bool(getattr(ed, "pen_outline_enabled", False)) and bool(getattr(ed, "outline_color", ""))
        out_col = QColor(getattr(ed, "outline_color", "") or "#FF5CA8")
        core_col = QColor(getattr(ed, "stroke_color", "#FF3B30"))
        taper = bool(getattr(ed, "pen_taper", False))

        def _draw_wave(col: QColor, width: float, dot: bool = False) -> None:
            if taper and not dot:
                for i in range(len(pts) - 1):
                    t = (i + 0.5) / float(len(pts) - 1)
                    f = math.sin(t * math.pi)
                    w_seg = max(1.2, width * (0.25 + 0.75 * min(1.0, f * 1.45)))
                    p.setPen(QPen(col, w_seg, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
                    p.drawLine(pts[i], pts[i + 1])
                return
            style = Qt.PenStyle.DotLine if dot else Qt.PenStyle.SolidLine
            p.setPen(QPen(col, width, style, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawPath(path)

        if pstyle == "neon":
            gc = QColor(out_col)
            gc.setAlpha(95)
            _draw_wave(gc, base_w + ow * 3.2)
            _draw_wave(QColor("#FFFFFF"), max(2.0, base_w * 0.85))
        elif pstyle == "double_outline":
            _draw_wave(QColor("#FFFFFF"), base_w + ow * 3.2)
            _draw_wave(out_col, base_w + ow * 1.7)
            _draw_wave(core_col, base_w)
        elif pstyle == "rainbow":
            if has_out:
                _draw_wave(out_col, base_w + ow * 1.8)
            grad = QLinearGradient(pad_x, 0.0, w - pad_x, 0.0)
            for stop, hx in ((0.0, "#FF99C8"), (0.25, "#FCF6BD"), (0.5, "#D0F4DE"), (0.75, "#A9DEF9"), (1.0, "#E4C1F9")):
                grad.setColorAt(stop, QColor(hx))
            p.setPen(QPen(grad, base_w, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawPath(path)
        elif pstyle in ("sparkle", "pearl"):
            _draw_wave(out_col, max(2.5, base_w * 0.9), dot=True)
        else:
            if has_out:
                _draw_wave(out_col, base_w + ow * 1.8)
            _draw_wave(core_col, base_w)
        p.end()


def build_editor_inspectors(editor: EditorWindow) -> tuple[_TabbedInspectorPanel, _TabbedInspectorPanel]:
    """Build tabbed left (Annotation / Photo) and right (AI & Alpha / Frame / Transform & OCR + pinned Export) panels."""
    left_panel = _TabbedInspectorPanel(284)
    right_panel = _TabbedInspectorPanel(284)
    editor._inspector_sections = {}

    def _card(target_lay: QVBoxLayout, title: str, key: str | None = None) -> QVBoxLayout:
        card = _InspectorCard(title)
        if key:
            editor._inspector_sections[key] = card
        target_lay.addWidget(card)
        return card.body_layout

    def _make_slider_row(target_lay, label_text: str, lo: int, hi: int, val: int, on_preview, on_commit, unit: str = ""):
        row = QHBoxLayout()
        row.setSpacing(4)
        lbl = QLabel(label_text)
        lbl.setFixedWidth(76)
        lbl.setStyleSheet("font-size: 10.5px; border: none; background: transparent;")
        sl = QSlider(Qt.Orientation.Horizontal)
        sl.setMinimumWidth(60)
        sl.setRange(lo, hi)
        sl.setValue(val)
        sl.valueChanged.connect(on_preview)
        sl.sliderReleased.connect(on_commit)
        attach_slider_value_bubble(sl, lambda v, u=unit: f"{v}{u}")
        row.addWidget(lbl)
        row.addWidget(sl, 1)
        target_lay.addLayout(row)
        return lbl, sl

    # =========================================================================
    # LEFT PANEL: Tab 1 [注釈] / Tab 2 [色調・写真]
    # =========================================================================
    tab_annot = left_panel.add_tab("注釈", "描画色・太さ・文字・モザイク・ブラシ設定")
    tab_photo = left_panel.add_tab("色調・写真", "加工スタイル・画質補正・写真トーン・カラーポップ")

    # -- Left Tab 1: Annotation Style --
    c_stroke = _card(tab_annot, "描画色・線の太さ（選択中注釈にも反映）", key="style")
    style_row = QHBoxLayout()
    style_row.setSpacing(5)
    editor.color_btn = QPushButton("色")
    editor.color_btn.setFixedSize(44, 30)
    editor.color_btn.clicked.connect(editor._pick_color)
    editor._refresh_color_btn()
    style_row.addWidget(editor.color_btn)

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
    c_stroke.addLayout(style_row)

    width_row = QHBoxLayout()
    width_row.setSpacing(6)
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
    c_stroke.addLayout(width_row)
    editor._sync_width_ui(editor.stroke_width)

    arrow_line_row = QHBoxLayout()
    arrow_line_row.setSpacing(4)
    editor.arrow_style_combo = QComboBox()
    editor.arrow_style_combo.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
    editor.arrow_style_combo.setMinimumContentsLength(2)
    editor.arrow_style_combo.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
    editor.arrow_style_combo.setFixedHeight(25)
    editor.arrow_style_combo.setToolTip("矢印の形状（通常 / 両端 / 曲線）")
    for albl, aval in (("矢印:通常", "single"), ("矢印:両端", "double"), ("矢印:曲線", "curve")):
        editor.arrow_style_combo.addItem(albl, aval)
    editor.arrow_style_combo.currentIndexChanged.connect(editor._on_arrow_style_changed)

    editor.line_style_combo = QComboBox()
    editor.line_style_combo.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
    editor.line_style_combo.setMinimumContentsLength(2)
    editor.line_style_combo.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
    editor.line_style_combo.setFixedHeight(25)
    editor.line_style_combo.setToolTip("線種（実線 / 破線 — 矢印・枠線・楕円）")
    for llbl, lval in (("線種:実線", "solid"), ("線種:破線", "dashed")):
        editor.line_style_combo.addItem(llbl, lval)
    editor.line_style_combo.currentIndexChanged.connect(editor._on_line_style_changed)

    arrow_line_row.addWidget(editor.arrow_style_combo, 1)
    arrow_line_row.addWidget(editor.line_style_combo, 1)
    c_stroke.addLayout(arrow_line_row)

    # Annotation Opacity (#5) & Drop Shadow (#6)
    editor.item_op_lbl, editor.item_op_slider = _make_slider_row(
        c_stroke, "不透明度: 100%", 15, 100, int(round(editor.item_opacity * 100)),
        editor._on_item_opacity_preview, editor._commit_item_opacity_change, unit="%",
    )
    editor.item_shadow_chk = QCheckBox("ドロップシャドウ（影）を付ける")
    editor.item_shadow_chk.setChecked(editor.item_shadow)
    editor.item_shadow_chk.toggled.connect(editor._on_item_shadow_toggled)
    c_stroke.addWidget(editor.item_shadow_chk)

    # Outlined pen (white core + colored border, Purikura/neon style)
    out_row = QHBoxLayout()
    out_row.setSpacing(4)
    editor.pen_outline_chk = QCheckBox("フチ取りペン")
    editor.pen_outline_chk.setChecked(editor.pen_outline_enabled)
    editor.pen_outline_chk.setToolTip("手書きペンを白芯＋カラー縁取り（袋文字・プリクラ風）にします")
    editor.pen_outline_chk.toggled.connect(editor._on_pen_outline_toggled)

    editor.outline_color_btn = QPushButton("フチ色")
    editor.outline_color_btn.setFixedSize(48, 24)
    editor.outline_color_btn.setToolTip("ペン・文字のフチ取り色を選択")
    editor.outline_color_btn.clicked.connect(editor._pick_outline_color)
    editor._refresh_outline_color_btn()

    out_row.addWidget(editor.pen_outline_chk, 1)
    out_row.addWidget(editor.outline_color_btn)
    c_stroke.addLayout(out_row)

    editor.pen_style_combo = QComboBox()
    editor.pen_style_combo.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
    editor.pen_style_combo.setMinimumContentsLength(2)
    editor.pen_style_combo.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
    editor.pen_style_combo.setFixedHeight(25)
    editor.pen_style_combo.setToolTip("手書きペンのデコ種類（2重フチ・ネオン・虹・キラキラ・パール）")
    for pval, plbl in PEN_STYLE_OPTIONS:
        editor.pen_style_combo.addItem(plbl, pval)
    editor.pen_style_combo.currentIndexChanged.connect(editor._on_pen_style_changed)
    c_stroke.addWidget(editor.pen_style_combo)

    editor.outline_w_lbl, editor.outline_w_slider = _make_slider_row(
        c_stroke,
        f"フチ幅: {editor.outline_width} px",
        1,
        8,
        editor.outline_width,
        editor._on_outline_width_preview,
        editor._commit_outline_width_change,
        unit="px",
    )

    editor.pen_smooth_lbl, editor.pen_smooth_slider = _make_slider_row(
        c_stroke,
        f"手ブレ補正: {editor.pen_smoothing}%",
        0,
        100,
        editor.pen_smoothing,
        editor._on_pen_smoothing_preview,
        editor._commit_pen_smoothing_change,
        unit="%",
    )

    editor.pen_taper_chk = QCheckBox("入り抜き（筆圧風テーパー）")
    editor.pen_taper_chk.setChecked(editor.pen_taper)
    editor.pen_taper_chk.setToolTip("手書きペンの始点・終点を滑らかに細く抜きます")
    editor.pen_taper_chk.toggled.connect(editor._on_pen_taper_toggled)
    c_stroke.addWidget(editor.pen_taper_chk)

    editor.pen_preview_widget = _PenStrokePreviewWidget(editor)
    c_stroke.addWidget(editor.pen_preview_widget)

    out_pre_row = QHBoxLayout()
    out_pre_row.setSpacing(3)
    for plbl, inner_c, outer_c in (
        ("白×桃", "#FFFFFF", "#FF5CA8"),
        ("白×水", "#FFFFFF", "#38BDF8"),
        ("白×紫", "#FFFFFF", "#A855F7"),
        ("黄×赤", "#FFF3B0", "#EF4444"),
    ):
        pb = QPushButton(plbl)
        pb.setObjectName("compactBtn")
        pb.setMinimumWidth(0)
        pb.setFixedHeight(22)
        pb.setToolTip(f"内側 {inner_c} ＋ フチ {outer_c} を即適用（ペン・文字両対応）")
        pb.setStyleSheet(
            f"QPushButton {{ background-color: {outer_c}; color: {inner_c}; font-weight: 700; "
            f"font-size: 10px; border: 1px solid rgba(255,255,255,140); border-radius: 6px; padding: 0 2px; }}"
        )
        pb.clicked.connect(lambda _c=False, ic=inner_c, oc=outer_c: editor._apply_outline_preset(ic, oc))
        out_pre_row.addWidget(pb, 1)
    c_stroke.addLayout(out_pre_row)

    c_text = _card(tab_annot, "文字・吹き出し")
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
    c_text.addLayout(font_row)

    editor.text_outline_chk = QCheckBox("テキストに自動コントラスト縁取り")
    editor.text_outline_chk.setChecked(editor.text_outline)
    editor.text_outline_chk.toggled.connect(editor._on_text_outline_toggled)
    c_text.addWidget(editor.text_outline_chk)

    editor.text_custom_outline_chk = QCheckBox("文字にも上のフチ色を使う")
    editor.text_custom_outline_chk.setChecked(editor.text_custom_outline)
    editor.text_custom_outline_chk.setToolTip("ON にするとテキストの縁取りに選択中のフチ色・フチ幅を使用します")
    editor.text_custom_outline_chk.toggled.connect(editor._on_text_custom_outline_toggled)
    c_text.addWidget(editor.text_custom_outline_chk)

    editor.text_double_outline_chk = QCheckBox("ぷっくり2重フチ文字")
    editor.text_double_outline_chk.setChecked(editor.text_double_outline)
    editor.text_double_outline_chk.setToolTip("文字を3層ステッカー風のぷっくり2重フチ取りにします (#7)")
    editor.text_double_outline_chk.toggled.connect(editor._on_text_double_outline_toggled)
    c_text.addWidget(editor.text_double_outline_chk)

    editor.font_family_combo = QComboBox()
    editor.font_family_combo.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
    editor.font_family_combo.setMinimumContentsLength(2)
    editor.font_family_combo.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
    editor.font_family_combo.setFixedHeight(25)
    editor.font_family_combo.setToolTip("テキストのフォント（丸文字・手書き風など #6）")
    for flbl, fpath in list_available_cute_fonts():
        editor.font_family_combo.addItem(flbl, fpath)
    editor.font_family_combo.currentIndexChanged.connect(editor._on_font_family_changed)
    c_text.addWidget(editor.font_family_combo)

    # Purikura-style vector deco stamps (#8)
    c_deco = _card(tab_annot, "プリクラ風デコスタンプ（1クリック貼付）")
    deco_grid = QGridLayout()
    deco_grid.setSpacing(3)
    for di, (dkind, dlbl) in enumerate(DECO_STAMP_TYPES):
        db = QPushButton(dlbl)
        db.setObjectName("compactBtn")
        db.setMinimumWidth(0)
        db.setFixedHeight(24)
        db.setToolTip(f"{dlbl} を現在の描画色＋フチ色でキャンバス中央に配置（移動・リサイズ可）")
        db.clicked.connect(lambda _c=False, k=dkind: editor.insert_deco_stamp(k))
        deco_grid.addWidget(db, di // 2, di % 2)
    c_deco.addLayout(deco_grid)

    editor.tail_dir_combo = QComboBox()
    editor.tail_dir_combo.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
    editor.tail_dir_combo.setMinimumContentsLength(4)
    editor.tail_dir_combo.setFixedHeight(25)
    editor.tail_dir_combo.setToolTip("吹き出しのしっぽ向き")
    for tlbl, tval in (("吹き出し向き: 下左", "bl"), ("吹き出し向き: 下右", "br"), ("吹き出し向き: 上左", "tl"), ("吹き出し向き: 上右", "tr")):
        editor.tail_dir_combo.addItem(tlbl, tval)
    editor.tail_dir_combo.currentIndexChanged.connect(editor._on_tail_dir_changed)
    c_text.addWidget(editor.tail_dir_combo)

    c_privacy = _card(tab_annot, "モザイク・ぼかし・ブラシ")
    editor.intensity_lbl = QLabel(f"モザイク/ぼかし強度: {editor.redact_intensity}")
    editor.intensity_lbl.setStyleSheet("font-size: 11px; border: none; background: transparent;")
    c_privacy.addWidget(editor.intensity_lbl)

    editor.intensity_slider = QSlider(Qt.Orientation.Horizontal)
    editor.intensity_slider.setRange(4, 32)
    editor.intensity_slider.setValue(editor.redact_intensity)
    editor.intensity_slider.valueChanged.connect(editor._on_intensity_preview)
    editor.intensity_slider.sliderReleased.connect(editor._commit_intensity_change)
    attach_slider_value_bubble(editor.intensity_slider, lambda v: f"強度 {v}")
    c_privacy.addWidget(editor.intensity_slider)

    editor.brush_mode_combo = QComboBox()
    editor.brush_mode_combo.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
    editor.brush_mode_combo.setMinimumContentsLength(4)
    editor.brush_mode_combo.setFixedHeight(25)
    editor.brush_mode_combo.setToolTip("自由塗りブラシのマスク方式")
    for blbl, bval in (("塗りブラシ: モザイク", "mosaic"), ("塗りブラシ: ぼかし", "blur"), ("塗りブラシ: 黒塗り", "black")):
        editor.brush_mode_combo.addItem(blbl, bval)
    editor.brush_mode_combo.currentIndexChanged.connect(editor._on_brush_mode_changed)
    c_privacy.addWidget(editor.brush_mode_combo)

    # Local Retouch Card (Clone Stamp, Dodge/Burn/Sponge, Local Blur/Sharpen #7, #8, #9)
    c_retouch = _card(tab_annot, "部分レタッチ（クローン・覆い焼き等）")
    ret_btn_row = QHBoxLayout()
    ret_btn_row.setSpacing(4)
    editor.btn_retouch_clone = QPushButton("クローン")
    editor.btn_retouch_clone.setObjectName("compactBtn")
    editor.btn_retouch_clone.setCheckable(True)
    editor.btn_retouch_clone.setMinimumWidth(0)
    editor.btn_retouch_clone.setToolTip("Alt+クリックでコピー元を指定し、ドラッグで自然な複製塗り (#7)")
    editor.btn_retouch_clone.clicked.connect(lambda: editor.select_tool("clone"))

    editor.btn_retouch_brush = QPushButton("部分ブラシ")
    editor.btn_retouch_brush.setObjectName("compactBtn")
    editor.btn_retouch_brush.setCheckable(True)
    editor.btn_retouch_brush.setMinimumWidth(0)
    editor.btn_retouch_brush.setToolTip("下のモードで覆い焼き・焼き込み・スポンジ・部分ぼかし/シャープを適用 (#8, #9)")
    editor.btn_retouch_brush.clicked.connect(lambda: editor.select_tool("retouch_brush"))

    ret_btn_row.addWidget(editor.btn_retouch_clone, 1)
    ret_btn_row.addWidget(editor.btn_retouch_brush, 1)
    c_retouch.addLayout(ret_btn_row)

    editor.retouch_mode_combo = QComboBox()
    editor.retouch_mode_combo.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
    editor.retouch_mode_combo.setMinimumContentsLength(6)
    editor.retouch_mode_combo.setFixedHeight(25)
    for rlbl, rval in (
        ("覆い焼き (明るく)", "dodge"),
        ("焼き込み (暗く)", "burn"),
        ("スポンジ (彩度アップ)", "sponge_up"),
        ("スポンジ (彩度ダウン)", "sponge_down"),
        ("部分ぼかし", "local_blur"),
        ("部分シャープ", "local_sharpen"),
    ):
        editor.retouch_mode_combo.addItem(rlbl, rval)
    editor.retouch_mode_combo.currentIndexChanged.connect(editor._on_retouch_mode_changed)
    c_retouch.addWidget(editor.retouch_mode_combo)

    editor.retouch_rad_lbl, editor.retouch_rad_slider = _make_slider_row(
        c_retouch, "ブラシ径: 28px", 8, 120, 28,
        editor._on_retouch_radius_changed, lambda: None, unit="px",
    )
    editor.retouch_str_lbl, editor.retouch_str_slider = _make_slider_row(
        c_retouch, "強さ: 60%", 10, 100, 60,
        editor._on_retouch_strength_changed, lambda: None, unit="%",
    )

    # Layer List Card (#25)
    c_layers = _card(tab_annot, "レイヤー一覧（表示・ロック・順序）")
    editor._layer_list_lay = QVBoxLayout()
    editor._layer_list_lay.setContentsMargins(0, 0, 0, 0)
    editor._layer_list_lay.setSpacing(3)
    c_layers.addLayout(editor._layer_list_lay)
    editor._refresh_layer_list()

    tab_annot.addStretch()

    # -- Left Tab 2: Photo & Color Grading --
    c_enh = _card(tab_photo, "加工スタイル・基本補正", key="enhance")
    sp_row = QHBoxLayout()
    sp_row.setSpacing(4)
    editor.style_preset_combo = QComboBox()
    editor.style_preset_combo.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
    editor.style_preset_combo.setMinimumContentsLength(2)
    editor.style_preset_combo.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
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
    c_enh.addLayout(sp_row)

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
    btn_enh_reset.setFixedWidth(64)
    btn_enh_reset.clicked.connect(editor._reset_enhance)
    enh_top.addWidget(editor.btn_auto_enhance, 1)
    enh_top.addWidget(btn_enh_reset)
    c_enh.addLayout(enh_top)

    editor.enh_bright_lbl, editor.enh_bright_slider = _make_slider_row(
        c_enh, "明るさ: 100%", 50, 150, 100,
        lambda v: editor._on_enhance_preview("brightness", v),
        lambda: editor._commit_enhance_slider("brightness"), unit="%",
    )
    editor.enh_contrast_lbl, editor.enh_contrast_slider = _make_slider_row(
        c_enh, "コントラスト: 100%", 50, 150, 100,
        lambda v: editor._on_enhance_preview("contrast", v),
        lambda: editor._commit_enhance_slider("contrast"), unit="%",
    )
    editor.enh_sat_lbl, editor.enh_sat_slider = _make_slider_row(
        c_enh, "彩度: 100%", 0, 180, 100,
        lambda v: editor._on_enhance_preview("saturation", v),
        lambda: editor._commit_enhance_slider("saturation"), unit="%",
    )
    editor.enh_sharp_lbl, editor.enh_sharp_slider = _make_slider_row(
        c_enh, "シャープ: 100%", 50, 250, 100,
        lambda v: editor._on_enhance_preview("sharpness", v),
        lambda: editor._commit_enhance_slider("sharpness"), unit="%",
    )

    c_photo = _card(tab_photo, "写真トーン・フィルム", key="photo_grade")
    editor.histogram_widget = _HistogramWidget()
    editor.histogram_widget.setToolTip("RGB 輝度ヒストグラム（白飛び・黒潰れ確認）")
    c_photo.addWidget(editor.histogram_widget)

    hist_opt_row = QHBoxLayout()
    hist_opt_row.setSpacing(4)
    editor.btn_wb_pick = QPushButton("自動WB (灰点)")
    editor.btn_wb_pick.setObjectName("compactBtn")
    editor.btn_wb_pick.setCheckable(True)
    editor.btn_wb_pick.setMinimumWidth(0)
    editor.btn_wb_pick.setToolTip("画像内の白〜グレーの部分をクリックしてホワイトバランスを自動補正")
    editor.btn_wb_pick.clicked.connect(lambda: editor.select_tool("wb_pick"))

    editor.btn_clipping_warn = QPushButton("露出警告")
    editor.btn_clipping_warn.setObjectName("compactBtn")
    editor.btn_clipping_warn.setCheckable(True)
    editor.btn_clipping_warn.setMinimumWidth(0)
    editor.btn_clipping_warn.setToolTip("白飛びを赤・黒潰れを青でキャンバス上にハイライト表示")
    editor.btn_clipping_warn.toggled.connect(editor._toggle_clipping_warning)

    hist_opt_row.addWidget(editor.btn_wb_pick, 1)
    hist_opt_row.addWidget(editor.btn_clipping_warn, 1)
    c_photo.addLayout(hist_opt_row)

    # RGB Levels (Black / Gamma / White) (#16)
    editor.lvl_black_lbl, editor.lvl_black_slider = _make_slider_row(
        c_photo, "黒点: 0", 0, 120, 0,
        lambda v: editor._on_levels_preview("levels_black", v),
        lambda: editor._commit_levels_slider(),
    )
    editor.lvl_gamma_lbl, editor.lvl_gamma_slider = _make_slider_row(
        c_photo, "ガンマ: 1.00", 30, 250, 100,
        lambda v: editor._on_levels_preview("levels_gamma", v),
        lambda: editor._commit_levels_slider(),
    )
    editor.lvl_white_lbl, editor.lvl_white_slider = _make_slider_row(
        c_photo, "白点: 255", 135, 255, 255,
        lambda v: editor._on_levels_preview("levels_white", v),
        lambda: editor._commit_levels_slider(),
    )

    editor.photo_temp_lbl, editor.photo_temp_slider = _make_slider_row(
        c_photo, "色温度: 0", -100, 100, 0,
        lambda v: editor._on_photo_slider_preview("temperature", v),
        lambda: editor._commit_photo_slider("temperature"),
    )
    editor.photo_temp_slider.setStyleSheet(
        "QSlider::groove:horizontal { height: 5px; border-radius: 3px; "
        "background: qlineargradient(x1:0, y1:0, x2:1, y2:0, stop:0 #38bdf8, stop:0.5 #94a3b8, stop:1 #fb923c); }"
        "QSlider::sub-page:horizontal { background: transparent; }"
    )
    editor.photo_tint_lbl, editor.photo_tint_slider = _make_slider_row(
        c_photo, "ティント: 0", -100, 100, 0,
        lambda v: editor._on_photo_slider_preview("tint", v),
        lambda: editor._commit_photo_slider("tint"),
    )
    editor.photo_tint_slider.setStyleSheet(
        "QSlider::groove:horizontal { height: 5px; border-radius: 3px; "
        "background: qlineargradient(x1:0, y1:0, x2:1, y2:0, stop:0 #4ade80, stop:0.5 #94a3b8, stop:1 #e879f9); }"
        "QSlider::sub-page:horizontal { background: transparent; }"
    )
    editor.photo_hi_lbl, editor.photo_hi_slider = _make_slider_row(
        c_photo, "ハイライト: 0", -100, 100, 0,
        lambda v: editor._on_photo_slider_preview("highlights", v),
        lambda: editor._commit_photo_slider("highlights"),
    )
    editor.photo_sh_lbl, editor.photo_sh_slider = _make_slider_row(
        c_photo, "シャドウ: 0", -100, 100, 0,
        lambda v: editor._on_photo_slider_preview("shadows", v),
        lambda: editor._commit_photo_slider("shadows"),
    )
    editor.photo_vib_lbl, editor.photo_vib_slider = _make_slider_row(
        c_photo, "自然な彩度: 0", -100, 100, 0,
        lambda v: editor._on_photo_slider_preview("vibrance", v),
        lambda: editor._commit_photo_slider("vibrance"),
    )
    editor.photo_cla_lbl, editor.photo_cla_slider = _make_slider_row(
        c_photo, "明瞭度: 0", -100, 100, 0,
        lambda v: editor._on_photo_slider_preview("clarity", v),
        lambda: editor._commit_photo_slider("clarity"),
    )
    editor.photo_deh_lbl, editor.photo_deh_slider = _make_slider_row(
        c_photo, "かすみ除去: 0", -100, 100, 0,
        lambda v: editor._on_photo_slider_preview("dehaze", v),
        lambda: editor._commit_photo_slider("dehaze"),
    )
    editor.photo_blm_lbl, editor.photo_blm_slider = _make_slider_row(
        c_photo, "ブルーム: 0%", 0, 100, 0,
        lambda v: editor._on_photo_slider_preview("bloom", v),
        lambda: editor._commit_photo_slider("bloom"), unit="%",
    )
    editor.photo_denoise_lbl, editor.photo_denoise_slider = _make_slider_row(
        c_photo, "ノイズ除去: 0%", 0, 100, 0,
        lambda v: editor._on_photo_slider_preview("denoise", v),
        lambda: editor._commit_photo_slider("denoise"), unit="%",
    )
    editor.photo_glamour_lbl, editor.photo_glamour_slider = _make_slider_row(
        c_photo, "美肌盛り: 0%", 0, 100, 0,
        lambda v: editor._on_photo_slider_preview("soft_glamour", v),
        lambda: editor._commit_photo_slider("soft_glamour"), unit="%",
    )
    editor.deco_overlay_combo = QComboBox()
    editor.deco_overlay_combo.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
    editor.deco_overlay_combo.setMinimumContentsLength(2)
    editor.deco_overlay_combo.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
    editor.deco_overlay_combo.setFixedHeight(25)
    editor.deco_overlay_combo.setToolTip("画面全体にキラキラ光粒やハート玉ボケを非破壊で重ねます (#12)")
    for olbl, oval in (
        ("キラキラ装飾: なし", "none"),
        ("キラキラ光粒", "sparkle"),
        ("ハート玉ボケ", "heart_bokeh"),
        ("夢かわMIX (星＋♡)", "pastel_dream"),
    ):
        editor.deco_overlay_combo.addItem(olbl, oval)
    editor.deco_overlay_combo.currentIndexChanged.connect(editor._on_deco_overlay_changed)
    c_photo.addWidget(editor.deco_overlay_combo)
    editor.deco_ov_str_lbl, editor.deco_ov_str_slider = _make_slider_row(
        c_photo, "装飾強さ: 55%", 10, 100, 55,
        lambda v: editor._on_photo_slider_preview("deco_overlay_strength", v),
        lambda: editor._commit_photo_slider("deco_overlay_strength"), unit="%",
    )
    editor.photo_vig_lbl, editor.photo_vig_slider = _make_slider_row(
        c_photo, "ビネット: 0%", 0, 100, 0,
        lambda v: editor._on_photo_slider_preview("vignette", v),
        lambda: editor._commit_photo_slider("vignette"), unit="%",
    )
    editor.photo_grain_lbl, editor.photo_grain_slider = _make_slider_row(
        c_photo, "グレイン: 0%", 0, 100, 0,
        lambda v: editor._on_photo_slider_preview("grain", v),
        lambda: editor._commit_photo_slider("grain"), unit="%",
    )
    editor.photo_fade_lbl, editor.photo_fade_slider = _make_slider_row(
        c_photo, "フェード: 0%", 0, 100, 0,
        lambda v: editor._on_photo_slider_preview("fade", v),
        lambda: editor._commit_photo_slider("fade"), unit="%",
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
    c_photo.addLayout(cpop_row)

    editor.color_pop_tol_lbl, editor.color_pop_tol_slider = _make_slider_row(
        c_photo, "許容幅: 38", 10, 90, 38,
        lambda v: editor._on_photo_slider_preview("color_pop_tolerance", v),
        lambda: editor._commit_photo_slider("color_pop_tolerance"),
    )

    # 8-band HSL Color Mixer card (#1)
    c_hsl = _card(tab_photo, "HSL カラー別調整（8色）", key="hsl_mixer")
    hsl_btn_row = QHBoxLayout()
    hsl_btn_row.setSpacing(2)
    editor._hsl_band_buttons = {}
    editor._active_hsl_band = "red"
    for bkey, blbl, _deg, bhex in HSL_BANDS:
        hb = QPushButton("")
        hb.setCheckable(True)
        hb.setFixedSize(20, 20)
        hb.setToolTip(f"{blbl} ({bkey}) の色相・彩度・輝度を調整")
        hb.setStyleSheet(
            f"QPushButton {{ background-color: {bhex}; border: 1.5px solid rgba(255,255,255,70); border-radius: 6px; padding: 0; }}"
            f"QPushButton:checked {{ border: 2.5px solid #ffffff; }}"
        )
        hb.clicked.connect(lambda _c=False, k=bkey: editor._select_hsl_band(k))
        hsl_btn_row.addWidget(hb)
        editor._hsl_band_buttons[bkey] = hb
    hsl_btn_row.addStretch()
    btn_hsl_rst = QPushButton("戻す")
    btn_hsl_rst.setObjectName("compactBtn")
    btn_hsl_rst.setFixedSize(36, 20)
    btn_hsl_rst.setToolTip("選択中の色域の HSL 調整を 0 にリセット")
    btn_hsl_rst.clicked.connect(editor._reset_active_hsl_band)
    hsl_btn_row.addWidget(btn_hsl_rst)
    c_hsl.addLayout(hsl_btn_row)

    editor.hsl_h_lbl, editor.hsl_h_slider = _make_slider_row(
        c_hsl, "色相: 0", -100, 100, 0,
        lambda _v: editor._on_hsl_slider_preview(),
        editor._commit_hsl_slider,
    )
    editor.hsl_s_lbl, editor.hsl_s_slider = _make_slider_row(
        c_hsl, "彩度: 0", -100, 100, 0,
        lambda _v: editor._on_hsl_slider_preview(),
        editor._commit_hsl_slider,
    )
    editor.hsl_l_lbl, editor.hsl_l_slider = _make_slider_row(
        c_hsl, "輝度: 0", -100, 100, 0,
        lambda _v: editor._on_hsl_slider_preview(),
        editor._commit_hsl_slider,
    )
    editor._hsl_band_buttons["red"].setChecked(True)
    tab_photo.addStretch()

    # =========================================================================
    # RIGHT PANEL: Tab 1 [AI・透過] / Tab 2 [枠・透かし] / Tab 3 [変形・OCR]
    #              + Pinned Export Footer
    # =========================================================================
    tab_ai = right_panel.add_tab("AI・透過", "Nano Banana 3 AI 処理・背景透過・切り抜き・スタンプ")
    tab_frame = right_panel.add_tab("枠・透かし", "グラデーション背景フレーム・透かし・カラーパレット")
    tab_tools = right_panel.add_tab("変形・OCR", "回転・反転・余白調整・OCR・機密マスク・QR")

    # -- Right Tab 1: AI & Background Transparency & Cutout --
    c_ai = _card(tab_ai, "Nano Banana 3 (AI)")
    editor.btn_ai_bg_remove = QPushButton("✨ AI背景透過")
    editor.btn_ai_bg_remove.setObjectName("accentBtn")
    editor.btn_ai_bg_remove.setMinimumWidth(0)
    editor.btn_ai_bg_remove.setFixedHeight(30)
    editor.btn_ai_bg_remove.setToolTip(
        "Nano Banana 3 (Gemini API) を使って人物・オブジェクト以外の背景を自動透過します（Undo対応）"
    )
    editor.btn_ai_bg_remove.clicked.connect(editor.run_ai_bg_remove)
    c_ai.addWidget(editor.btn_ai_bg_remove)

    ai_sub_row = QHBoxLayout()
    ai_sub_row.setSpacing(4)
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

    ai_sub_row.addWidget(editor.btn_ai_edit, 1)
    ai_sub_row.addWidget(editor.btn_ai_upscale, 1)
    c_ai.addLayout(ai_sub_row)

    ai_sub_row2 = QHBoxLayout()
    ai_sub_row2.setSpacing(4)
    editor.btn_ai_mask = QPushButton("マスク消去")
    editor.btn_ai_mask.setObjectName("compactBtn")
    editor.btn_ai_mask.setCheckable(True)
    editor.btn_ai_mask.setMinimumWidth(0)
    editor.btn_ai_mask.setToolTip("ブラシで塗った部分だけ Nano Banana 3 で自然に消去・置換 (#10)")
    editor.btn_ai_mask.clicked.connect(lambda: editor.select_tool("ai_mask"))

    editor.btn_ai_layers = QPushButton("レイヤー分離")
    editor.btn_ai_layers.setObjectName("compactBtn")
    editor.btn_ai_layers.setMinimumWidth(0)
    editor.btn_ai_layers.setToolTip("背景と前景オブジェクトを別レイヤーに自動分解 (Nano Banana 3 #15)")
    editor.btn_ai_layers.clicked.connect(editor.run_ai_decompose_layers)

    ai_sub_row2.addWidget(editor.btn_ai_mask, 1)
    ai_sub_row2.addWidget(editor.btn_ai_layers, 1)
    c_ai.addLayout(ai_sub_row2)

    editor.btn_ai_cancel = QPushButton("AI処理を中断")
    editor.btn_ai_cancel.setObjectName("dangerBtn")
    editor.btn_ai_cancel.setFixedHeight(26)
    editor.btn_ai_cancel.setToolTip("実行中の Nano Banana 3 処理をキャンセルします")
    editor.btn_ai_cancel.clicked.connect(editor.cancel_ai_task)
    editor.btn_ai_cancel.setVisible(False)
    c_ai.addWidget(editor.btn_ai_cancel)

    c_alpha = _card(tab_ai, "手動透過・背景差し替え")
    alpha_row = QHBoxLayout()
    alpha_row.setSpacing(4)
    editor.btn_color_key = QPushButton("色透過")
    editor.btn_color_key.setObjectName("compactBtn")
    editor.btn_color_key.setCheckable(True)
    editor.btn_color_key.setMinimumWidth(0)
    editor.btn_color_key.setToolTip("クリックした単色背景を透過抜き（PNG保存対応）")
    editor.btn_color_key.clicked.connect(lambda: editor.select_tool("color_key"))

    editor.btn_bg_fill = QPushButton("背景差替")
    editor.btn_bg_fill.setObjectName("compactBtn")
    editor.btn_bg_fill.setMinimumWidth(0)
    editor.btn_bg_fill.setToolTip("透過した画像の背後に単色・グラデーション背景をワンクリック合成")
    editor.btn_bg_fill.clicked.connect(editor.open_bg_fill_menu)

    alpha_row.addWidget(editor.btn_color_key, 1)
    alpha_row.addWidget(editor.btn_bg_fill, 1)
    c_alpha.addLayout(alpha_row)

    editor.color_key_tol_lbl, editor.color_key_tol_slider = _make_slider_row(
        c_alpha, "透過許容: 32", 5, 100, editor.color_key_tolerance,
        editor._on_color_key_tol_changed, lambda: None,
    )

    # Sticker-style white outline + shadow for RGBA cutouts (#11)
    sticker_row = QHBoxLayout()
    sticker_row.setSpacing(4)
    editor.sticker_chk = QCheckBox("ステッカー白フチ＋影")
    editor.sticker_chk.setToolTip("透過した画像の輪郭にスタンプ風の白いフチと影を付与")
    editor.sticker_chk.toggled.connect(editor._on_sticker_toggled)
    sticker_row.addWidget(editor.sticker_chk, 1)
    c_alpha.addLayout(sticker_row)

    editor.sticker_w_lbl, editor.sticker_w_slider = _make_slider_row(
        c_alpha, "フチ太さ: 8px", 2, 32, 8,
        editor._on_sticker_width_changed, editor._commit_sticker_width, unit="px",
    )

    c_cut = _card(tab_ai, "切り抜き・画像スタンプ")
    cutout_row = QHBoxLayout()
    cutout_row.setSpacing(4)
    btn_cut_circle = QPushButton("円形")
    btn_cut_circle.setObjectName("compactBtn")
    btn_cut_circle.setMinimumWidth(0)
    btn_cut_circle.setToolTip("中央を円形にくり抜き（透過PNGアイコン向け）")
    btn_cut_circle.clicked.connect(lambda: editor._apply_shape_cutout("circle"))

    btn_cut_round = QPushButton("角丸")
    btn_cut_round.setObjectName("compactBtn")
    btn_cut_round.setMinimumWidth(0)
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
    c_cut.addLayout(cutout_row)

    cutout_cute_row = QHBoxLayout()
    cutout_cute_row.setSpacing(3)
    for clbl, cshape, ctip in (
        ("♡ハート", "heart", "ハート型に透過切り抜き（ステッカー白フチ対応 #11）"),
        ("★星型", "star", "星型に透過切り抜き（ステッカー白フチ対応 #11）"),
        ("☁波型", "scallop", "もこもこスカラップ波型に透過切り抜き（ステッカー白フチ対応 #11）"),
    ):
        cb = QPushButton(clbl)
        cb.setObjectName("compactBtn")
        cb.setMinimumWidth(0)
        cb.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        cb.setToolTip(ctip)
        cb.clicked.connect(lambda _c=False, sh=cshape: editor._apply_shape_cutout(sh))
        cutout_cute_row.addWidget(cb, 1)
    c_cut.addLayout(cutout_cute_row)

    editor.cutout_rad_lbl, editor.cutout_rad_slider = _make_slider_row(
        c_cut, "切抜角丸: 40px", 8, 200, editor.cutout_radius,
        editor._on_cutout_radius_changed, editor._commit_cutout_radius, unit="px",
    )

    btn_stamp = QPushButton("画像スタンプ貼付")
    btn_stamp.setObjectName("compactBtn")
    btn_stamp.setMinimumWidth(0)
    btn_stamp.setToolTip("クリップボードまたはファイルから画像・ロゴをスタンプ合成")
    btn_stamp.clicked.connect(editor.insert_image_stamp)
    c_cut.addWidget(btn_stamp)
    tab_ai.addStretch()

    # -- Right Tab 2: Frame, Watermark & Palette --
    c_frame = _card(tab_frame, "背景フレーム装飾（非破壊）", key="frame")
    editor.frame_chk = QCheckBox("グラデーション背景＋角丸・影")
    editor.frame_chk.setChecked(False)
    editor.frame_chk.toggled.connect(editor._on_frame_changed)
    c_frame.addWidget(editor.frame_chk)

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

    editor.btn_custom_grad = QPushButton("2色")
    editor.btn_custom_grad.setCheckable(True)
    editor.btn_custom_grad.setMinimumWidth(0)
    editor.btn_custom_grad.setFixedHeight(24)
    editor.btn_custom_grad.setToolTip("カスタム2色グラデーションを選択")
    editor._refresh_custom_grad_btn()
    editor.btn_custom_grad.clicked.connect(editor._pick_custom_gradient)
    swatch_grid.addWidget(editor.btn_custom_grad, 1, 3)
    c_frame.addLayout(swatch_grid)

    bg_row = QHBoxLayout()
    bg_row.setSpacing(4)
    editor.btn_blur_bg = QPushButton("ぼかし背景")
    editor.btn_blur_bg.setObjectName("compactBtn")
    editor.btn_blur_bg.setCheckable(True)
    editor.btn_blur_bg.setMinimumWidth(0)
    editor.btn_blur_bg.setFixedHeight(25)
    editor.btn_blur_bg.setToolTip("キャプチャ自身をぼかした背景を敷く")
    editor.btn_blur_bg.clicked.connect(editor._on_blur_bg_clicked)

    editor.frame_aspect_combo = QComboBox()
    editor.frame_aspect_combo.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
    editor.frame_aspect_combo.setMinimumContentsLength(2)
    editor.frame_aspect_combo.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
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
    c_frame.addLayout(bg_row)

    editor.frame_pad_lbl, editor.frame_pad_slider = _make_slider_row(
        c_frame, "余白: 48", 0, 120, 48,
        lambda v: editor._on_frame_slider_preview("frame_padding", v),
        lambda: editor._commit_frame_slider("frame_padding"), unit="px",
    )
    editor.frame_rad_lbl, editor.frame_rad_slider = _make_slider_row(
        c_frame, "角丸: 14", 0, 40, 14,
        lambda v: editor._on_frame_slider_preview("frame_radius", v),
        lambda: editor._commit_frame_slider("frame_radius"), unit="px",
    )
    editor.frame_shd_lbl, editor.frame_shd_slider = _make_slider_row(
        c_frame, "影: 24", 0, 48, 24,
        lambda v: editor._on_frame_slider_preview("frame_shadow", v),
        lambda: editor._commit_frame_slider("frame_shadow"),
    )

    c_wm = _card(tab_frame, "透かし（ウォーターマーク）")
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
    c_wm.addLayout(wm_row)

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
    editor.watermark_op_lbl.setFixedWidth(56)
    editor.watermark_op_lbl.setStyleSheet("font-size: 10.5px; border: none; background: transparent;")
    editor.watermark_op_slider = QSlider(Qt.Orientation.Horizontal)
    editor.watermark_op_slider.setRange(15, 100)
    editor.watermark_op_slider.setValue(65)
    editor.watermark_op_slider.valueChanged.connect(lambda v: editor.watermark_op_lbl.setText(f"濃さ: {v}%"))
    editor.watermark_op_slider.sliderReleased.connect(editor._on_watermark_options_changed)
    wm_opt_row.addWidget(editor.watermark_pos_combo, 1)
    wm_opt_row.addWidget(editor.watermark_op_lbl)
    wm_opt_row.addWidget(editor.watermark_op_slider, 1)
    c_wm.addLayout(wm_opt_row)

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
    c_wm.addLayout(wm_logo_row)

    c_pal = _card(tab_frame, "主要カラーパレット（クリックでコピー）")
    editor._palette_row = QHBoxLayout()
    editor._palette_row.setSpacing(4)
    editor._palette_buttons = []
    c_pal.addLayout(editor._palette_row)
    pal_bulk_row = QHBoxLayout()
    pal_bulk_row.setSpacing(4)
    btn_pal_hex = QPushButton("HEX一覧コピー")
    btn_pal_hex.setObjectName("compactBtn")
    btn_pal_hex.setMinimumWidth(0)
    btn_pal_hex.setToolTip("抽出した5色のHEXコードをまとめてコピー")
    btn_pal_hex.clicked.connect(lambda: editor._copy_palette_bulk("hex"))
    btn_pal_css = QPushButton("CSS変数コピー")
    btn_pal_css.setObjectName("compactBtn")
    btn_pal_css.setMinimumWidth(0)
    btn_pal_css.setToolTip("抽出した5色を CSS カスタムプロパティ (--color-1 等) でコピー")
    btn_pal_css.clicked.connect(lambda: editor._copy_palette_bulk("css"))
    pal_bulk_row.addWidget(btn_pal_hex, 1)
    pal_bulk_row.addWidget(btn_pal_css, 1)
    c_pal.addLayout(pal_bulk_row)
    editor._refresh_dominant_palette()
    tab_frame.addStretch()

    # -- Right Tab 3: Transform, Trim, OCR & QR --
    c_tf = _card(tab_tools, "回転・反転・余白")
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
    c_tf.addLayout(tf_row)

    # Free angle rotation (-180..+180 deg, 0.5 deg step, auto-zoom or transparent fit)
    ang_hdr = QHBoxLayout()
    ang_hdr.setSpacing(4)
    editor.photo_ang_lbl = QLabel("自由回転:")
    editor.photo_ang_lbl.setStyleSheet("font-size: 11px; border: none; background: transparent;")
    editor.photo_ang_spin = QDoubleSpinBox()
    editor.photo_ang_spin.setRange(-180.0, 180.0)
    editor.photo_ang_spin.setSingleStep(0.5)
    editor.photo_ang_spin.setDecimals(1)
    editor.photo_ang_spin.setSuffix("°")
    editor.photo_ang_spin.setFixedHeight(24)
    editor.photo_ang_spin.setFixedWidth(74)
    editor.photo_ang_spin.setToolTip("回転角度を数値で指定 (-180.0°〜+180.0° / 0.5°刻み)")
    editor.photo_ang_spin.valueChanged.connect(editor._on_free_angle_spin_changed)

    btn_ang_reset = QPushButton("0°")
    btn_ang_reset.setObjectName("compactBtn")
    btn_ang_reset.setFixedSize(34, 24)
    btn_ang_reset.setToolTip("回転角度を 0° にリセット")
    btn_ang_reset.clicked.connect(editor._reset_free_angle)

    ang_hdr.addWidget(editor.photo_ang_lbl)
    ang_hdr.addStretch()
    ang_hdr.addWidget(editor.photo_ang_spin)
    ang_hdr.addWidget(btn_ang_reset)
    c_tf.addLayout(ang_hdr)

    editor.photo_ang_slider = QSlider(Qt.Orientation.Horizontal)
    editor.photo_ang_slider.setRange(-360, 360)  # 0.5 deg per step -> -180.0..+180.0
    editor.photo_ang_slider.setValue(0)
    editor.photo_ang_slider.setToolTip("ドラッグして任意の角度 (-180°〜+180°) に回転")
    editor.photo_ang_slider.valueChanged.connect(editor._on_free_angle_slider_changed)
    editor.photo_ang_slider.sliderReleased.connect(editor._commit_free_angle_slider)
    attach_slider_value_bubble(editor.photo_ang_slider, lambda v: f"{v * 0.5:+.1f}°")
    c_tf.addWidget(editor.photo_ang_slider)

    editor.photo_ang_mode_combo = QComboBox()
    editor.photo_ang_mode_combo.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
    editor.photo_ang_mode_combo.setMinimumContentsLength(6)
    editor.photo_ang_mode_combo.setFixedHeight(25)
    editor.photo_ang_mode_combo.addItem("自動ズーム (黒角なし)", "crop")
    editor.photo_ang_mode_combo.addItem("全体表示 (四隅を透過)", "fit")
    editor.photo_ang_mode_combo.setToolTip("回転時の端の処理方式を切り替え")
    editor.photo_ang_mode_combo.currentIndexChanged.connect(editor._on_free_angle_mode_changed)
    c_tf.addWidget(editor.photo_ang_mode_combo)

    trim_exp_row = QHBoxLayout()
    trim_exp_row.setSpacing(4)
    btn_autotrim = QPushButton("余白トリム")
    btn_autotrim.setObjectName("compactBtn")
    btn_autotrim.setMinimumWidth(0)
    btn_autotrim.setIcon(svg_icon("trim"))
    btn_autotrim.setToolTip("周囲の単色余白を自動で切り落とす")
    btn_autotrim.clicked.connect(editor.run_auto_trim)

    btn_expand = QPushButton("余白拡張")
    btn_expand.setObjectName("compactBtn")
    btn_expand.setMinimumWidth(0)
    btn_expand.setIcon(svg_icon("expand"))
    btn_expand.setToolTip("上下左右に40pxの余白を追加して吹き出し等のスペースを広げる")
    btn_expand.clicked.connect(editor.run_expand_canvas)
    editor._themed_icon_buttons.append((btn_expand, "expand"))

    trim_exp_row.addWidget(btn_autotrim, 1)
    trim_exp_row.addWidget(btn_expand, 1)
    c_tf.addLayout(trim_exp_row)

    res_persp_row = QHBoxLayout()
    res_persp_row.setSpacing(4)
    btn_resize = QPushButton("サイズ変更...")
    btn_resize.setObjectName("compactBtn")
    btn_resize.setMinimumWidth(0)
    btn_resize.setToolTip("ピクセル・%・SNSサイズ指定で画像をリサイズ（Undo対応）")
    btn_resize.clicked.connect(editor.run_resize_dialog)
    res_persp_row.addWidget(btn_resize, 1)

    editor.btn_perspective = QPushButton("台形補正")
    editor.btn_perspective.setObjectName("compactBtn")
    editor.btn_perspective.setCheckable(True)
    editor.btn_perspective.setMinimumWidth(0)
    editor.btn_perspective.setToolTip("4隅をドラッグして斜めの書類・ホワイトボードを正面に補正 (#12)")
    editor.btn_perspective.clicked.connect(lambda: editor.select_tool("perspective"))
    res_persp_row.addWidget(editor.btn_perspective, 1)
    c_tf.addLayout(res_persp_row)

    c_ocr = _card(tab_tools, "OCR・機密マスク・QR")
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
    c_ocr.addLayout(ocr_lang_row)

    editor.btn_auto_redact = QPushButton("自動機密マスク (OCR)")
    editor.btn_auto_redact.setIcon(svg_icon("shield"))
    editor.btn_auto_redact.clicked.connect(editor.run_auto_redact)
    c_ocr.addWidget(editor.btn_auto_redact)

    editor.btn_face_redact = QPushButton("顔自動モザイク (OpenCV)")
    editor.btn_face_redact.setObjectName("compactBtn")
    editor.btn_face_redact.setMinimumWidth(0)
    editor.btn_face_redact.setIcon(svg_icon("mosaic"))
    editor.btn_face_redact.setToolTip("写真内の顔をオフライン自動検出し、現在のマスク方式・強度で一括モザイク（Undo対応）")
    editor.btn_face_redact.clicked.connect(editor.run_auto_face_redact)
    c_ocr.addWidget(editor.btn_face_redact)

    ocr_qr_row = QHBoxLayout()
    ocr_qr_row.setSpacing(4)
    editor.btn_ocr = QPushButton("OCR / 表")
    editor.btn_ocr.setObjectName("compactBtn")
    editor.btn_ocr.setMinimumWidth(0)
    editor.btn_ocr.setIcon(svg_icon("ocr"))
    editor.btn_ocr.clicked.connect(editor.run_ocr_dialog)

    btn_qr = QPushButton("QR読取")
    btn_qr.setObjectName("compactBtn")
    btn_qr.setMinimumWidth(0)
    btn_qr.setIcon(svg_icon("qr"))
    btn_qr.clicked.connect(editor.run_qr_decode)

    ocr_qr_row.addWidget(editor.btn_ocr, 1)
    ocr_qr_row.addWidget(btn_qr, 1)
    c_ocr.addLayout(ocr_qr_row)
    tab_tools.addStretch()

    # -- Right Pinned Export Footer (Always visible across all tabs) --
    export_footer = QFrame()
    export_footer.setObjectName("exportFooterCard")
    exp_lay = QVBoxLayout(export_footer)
    exp_lay.setContentsMargins(10, 8, 10, 10)
    exp_lay.setSpacing(6)

    exp_hdr = QLabel("出力・保存")
    exp_hdr.setObjectName("inspectorCardTitle")
    exp_lay.addWidget(exp_hdr)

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
    exp_lay.addWidget(editor.preset_combo)

    editor.est_size_lbl = QLabel("推定サイズ: 計算中...")
    editor.est_size_lbl.setObjectName("mutedLabel")
    exp_lay.addWidget(editor.est_size_lbl)

    btn_copy_preset = QPushButton("圧縮してコピー")
    btn_copy_preset.setIcon(svg_icon("copy"))
    btn_copy_preset.setObjectName("primaryBtn")
    btn_copy_preset.clicked.connect(editor.copy_with_preset)
    exp_lay.addWidget(btn_copy_preset)

    save_row = QHBoxLayout()
    save_row.setSpacing(4)
    btn_save = QPushButton("自動保存")
    btn_save.setObjectName("compactBtn")
    btn_save.setMinimumWidth(0)
    btn_save.setIcon(svg_icon("save"))
    btn_save.clicked.connect(editor.save_auto)

    btn_save_as = QPushButton("別名保存...")
    btn_save_as.setObjectName("compactBtn")
    btn_save_as.setMinimumWidth(0)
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
    exp_lay.addLayout(save_row)

    right_panel.set_footer(export_footer)
    return left_panel, right_panel


def build_editor_inspector(editor: EditorWindow) -> QWidget:
    """Backward-compatible helper returning the right inspector panel."""
    _, right_panel = build_editor_inspectors(editor)
    return right_panel
