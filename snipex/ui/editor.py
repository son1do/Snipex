from __future__ import annotations

import math
import tempfile
import time
import webbrowser
from dataclasses import dataclass
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont
from PySide6.QtCore import QMimeData, QPoint, QRect, Qt, QUrl
from PySide6.QtGui import QAction, QColor, QKeyEvent, QKeySequence, QMouseEvent, QPainter, QPen, QShortcut
from PySide6.QtWidgets import (
    QAbstractSpinBox,
    QApplication,
    QCheckBox,
    QColorDialog,
    QComboBox,
    QDialog,
    QFileDialog,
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

from ..config import ConfigManager
from ..export_manager import compress_and_resize, save_image_auto
from ..image_effects import GRADIENT_PRESETS, apply_beautify_frame, apply_spotlight
from ..ocr_engine import (
    OcrResult,
    extract_table_rows,
    run_ocr,
    table_to_csv,
    table_to_markdown,
)
from ..privacy_redact import apply_redaction, detect_sensitive_boxes
from ..qr_decoder import decode_qr_codes
from ..win32_utils import Rect
from .theme import enable_clear_window, pil_to_qpixmap


def _load_pil_font(size: int, bold: bool = True) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    candidates = (
        ["C:/Windows/Fonts/meiryob.ttc", "C:/Windows/Fonts/YuGothB.ttc", "C:/Windows/Fonts/arialbd.ttf"]
        if bold
        else ["C:/Windows/Fonts/meiryo.ttc", "C:/Windows/Fonts/YuGothM.ttc", "C:/Windows/Fonts/arial.ttf"]
    )
    for path in candidates:
        if Path(path).exists():
            try:
                return ImageFont.truetype(path, size=size)
            except Exception:
                continue
    return ImageFont.load_default()


def _hex_to_rgb(color_hex: str) -> tuple[int, int, int]:
    c = QColor(color_hex)
    return (c.red(), c.green(), c.blue())


def _draw_arrow_pil(
    img: Image.Image,
    p0: tuple[int, int],
    p1: tuple[int, int],
    color: tuple[int, int, int],
    width: int = 4,
) -> Image.Image:
    out = img.copy()
    draw = ImageDraw.Draw(out)
    draw.line([p0, p1], fill=color, width=width)
    angle = math.atan2(p1[1] - p0[1], p1[0] - p0[0])
    head_len = max(14, width * 4)
    a1 = angle + math.radians(152)
    a2 = angle - math.radians(152)
    pt_a = (int(p1[0] + head_len * math.cos(a1)), int(p1[1] + head_len * math.sin(a1)))
    pt_b = (int(p1[0] + head_len * math.cos(a2)), int(p1[1] + head_len * math.sin(a2)))
    draw.polygon([p1, pt_a, pt_b], fill=color)
    return out


def _draw_text_badge_pil(
    img: Image.Image,
    pos: tuple[int, int],
    text: str,
    color: tuple[int, int, int],
    font_size: int = 18,
    bold: bool = True,
) -> Image.Image:
    out = img.convert("RGBA")
    draw = ImageDraw.Draw(out)
    font = _load_pil_font(font_size, bold=bold)
    bbox = draw.multiline_textbbox((0, 0), text, font=font)
    tw = bbox[2] - bbox[0]
    th = bbox[3] - bbox[1]
    pad_x, pad_y = 8, 5
    x = max(2, min(out.width - tw - pad_x * 2 - 2, pos[0]))
    y = max(2, min(out.height - th - pad_y * 2 - 2, pos[1]))
    draw.rounded_rectangle(
        (x, y, x + tw + pad_x * 2, y + th + pad_y * 2),
        radius=6,
        fill=(18, 20, 28, 215),
        outline=(*color, 255),
        width=2,
    )
    draw.multiline_text((x + pad_x, y + pad_y - bbox[1]), text, font=font, fill=(255, 255, 255, 255))
    return out.convert("RGB")


class _ImageCanvas(QWidget):
    """Interactive image canvas supporting drag-to-annotate tools and live preview."""

    def __init__(self, editor: "EditorWindow") -> None:
        super().__init__()
        self.editor = editor
        self.pixmap = pil_to_qpixmap(editor.current_image)
        self.zoom = 1.0
        self.drag_start: QPoint | None = None
        self.drag_end: QPoint | None = None
        self.setMouseTracking(True)
        self._update_size()

    def set_image(self, img: Image.Image) -> None:
        self.pixmap = pil_to_qpixmap(img)
        self._update_size()
        self.update()

    def set_zoom(self, zoom: float) -> None:
        self.zoom = max(0.25, min(4.0, zoom))
        self._update_size()
        self.update()

    def _update_size(self) -> None:
        w = max(1, int(round(self.pixmap.width() * self.zoom)))
        h = max(1, int(round(self.pixmap.height() * self.zoom)))
        self.setFixedSize(w, h)

    def _to_img_pt(self, pt: QPoint) -> tuple[int, int]:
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

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if event.button() != Qt.MouseButton.LeftButton:
            return
        pt = event.position().toPoint()
        if self.editor.active_tool == "text":
            ix, iy = self._to_img_pt(pt)
            self.editor.apply_text_at((ix, iy))
            return
        self.drag_start = pt
        self.drag_end = pt
        self.update()

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        if self.drag_start is not None:
            self.drag_end = event.position().toPoint()
            self.update()

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        if event.button() != Qt.MouseButton.LeftButton or self.drag_start is None:
            return
        end_pt = event.position().toPoint()
        p0 = self._to_img_pt(self.drag_start)
        p1 = self._to_img_pt(end_pt)
        self.drag_start = None
        self.drag_end = None
        self.update()
        self.editor.commit_drag_action(p0, p1)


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
        btn_copy_plain.setObjectName("primaryBtn")
        btn_copy_plain.clicked.connect(lambda: self._copy(self.plain_edit.toPlainText()))

        btn_copy_md = QPushButton("Markdown表をコピー")
        btn_copy_md.clicked.connect(lambda: self._copy(self.md_edit.toPlainText()))

        btn_copy_csv = QPushButton("CSVをコピー")
        btn_copy_csv.clicked.connect(lambda: self._copy(self.csv_edit.toPlainText()))

        btn_close = QPushButton("閉じる")
        btn_close.clicked.connect(self.accept)

        btn_row.addWidget(btn_copy_plain)
        btn_row.addWidget(btn_copy_md)
        btn_row.addWidget(btn_copy_csv)
        btn_row.addStretch()
        btn_row.addWidget(btn_close)
        layout.addLayout(btn_row)
        enable_clear_window(self, mode="acrylic")

    def _copy(self, text: str) -> None:
        QApplication.clipboard().setText(text)
        QMessageBox.information(self, "コピー完了", "クリップボードにコピーしました。")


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
        self.history: list[Image.Image] = [image.convert("RGB")]
        self.history_idx = 0
        self.active_tool = "arrow"
        self.stroke_color = "#FF3B30"
        self.stroke_width = 4
        self.font_size = 18
        self.font_bold = True
        self._temp_files: list[Path] = []

        self.setWindowTitle(f"Snipex Editor - {app_name} ({image.width}×{image.height})")
        self.resize(min(1360, max(960, image.width + 120)), min(880, max(640, image.height + 180)))

        self._build_ui()
        self._bind_shortcuts()
        self._update_status()
        enable_clear_window(self, mode="acrylic")

    @property
    def current_image(self) -> Image.Image:
        return self.history[self.history_idx]

    def _push_image(self, new_img: Image.Image) -> None:
        self.history = self.history[: self.history_idx + 1]
        self.history.append(new_img.convert("RGB"))
        self.history_idx = len(self.history) - 1
        self.canvas.set_image(self.current_image)
        self._update_status()

    def _build_ui(self) -> None:
        # Top ToolBar: Drawing & Privacy tools
        tb_draw = QToolBar("描画・編集ツール")
        tb_draw.setMovable(False)
        self.addToolBar(Qt.ToolBarArea.TopToolBarArea, tb_draw)

        self._tool_buttons: dict[str, QPushButton] = {}
        tools = [
            ("arrow", "↗ 矢印"),
            ("rect", "▢ 枠線"),
            ("rect_text", "▢+T 枠+文字"),
            ("text", "T テキスト"),
            ("mosaic", "▦ モザイク"),
            ("blur", "◌ ぼかし"),
            ("black", "■ 黒塗り"),
            ("spotlight", "◉ スポットライト"),
        ]
        for tid, label in tools:
            btn = QPushButton(label)
            btn.setCheckable(True)
            btn.clicked.connect(lambda _c=False, t=tid: self.select_tool(t))
            tb_draw.addWidget(btn)
            self._tool_buttons[tid] = btn

        tb_draw.addSeparator()

        # Color picker button
        self.color_btn = QPushButton("色")
        self.color_btn.setFixedWidth(44)
        self.color_btn.clicked.connect(self._pick_color)
        self._refresh_color_btn()
        tb_draw.addWidget(self.color_btn)

        self.width_spin = QSpinBox()
        self.width_spin.setRange(1, 20)
        self.width_spin.setValue(self.stroke_width)
        self.width_spin.setPrefix("太さ:")
        self.width_spin.valueChanged.connect(lambda v: setattr(self, "stroke_width", v))
        tb_draw.addWidget(self.width_spin)

        tb_draw.addSeparator()

        btn_undo = QPushButton("↶ 戻す")
        btn_undo.clicked.connect(self.undo)
        btn_redo = QPushButton("↷ やり直し")
        btn_redo.clicked.connect(self.redo)
        tb_draw.addWidget(btn_undo)
        tb_draw.addWidget(btn_redo)

        # Second ToolBar: Smart features (Auto Redact, Beautify, OCR, QR, Export)
        self.addToolBarBreak(Qt.ToolBarArea.TopToolBarArea)
        tb_smart = QToolBar("高度機能・出力")
        tb_smart.setMovable(False)
        self.addToolBar(Qt.ToolBarArea.TopToolBarArea, tb_smart)

        btn_auto_redact = QPushButton("🛡 自動機密マスク (OCR)")
        btn_auto_redact.setToolTip("メールアドレス・IP・APIキー・NGワードを自動検出して一括マスク")
        btn_auto_redact.clicked.connect(self.run_auto_redact)
        tb_smart.addWidget(btn_auto_redact)

        self.grad_combo = QComboBox()
        for name in GRADIENT_PRESETS.keys():
            self.grad_combo.addItem(name)
        self.grad_combo.setCurrentText("Lavender")
        tb_smart.addWidget(self.grad_combo)

        self.mac_chk = QCheckBox("Mac枠")
        self.mac_chk.setChecked(True)
        tb_smart.addWidget(self.mac_chk)

        btn_beautify = QPushButton("✨ フレーム装飾")
        btn_beautify.setObjectName("accentBtn")
        btn_beautify.clicked.connect(self.apply_beautify)
        tb_smart.addWidget(btn_beautify)

        tb_smart.addSeparator()

        btn_ocr = QPushButton("📝 OCR / 表抽出")
        btn_ocr.clicked.connect(self.run_ocr_dialog)
        tb_smart.addWidget(btn_ocr)

        btn_qr = QPushButton("📱 QR読取")
        btn_qr.clicked.connect(self.run_qr_decode)
        tb_smart.addWidget(btn_qr)

        tb_smart.addSeparator()

        self.preset_combo = QComboBox()
        presets = self.config.get("export_presets", {})
        for key, info in presets.items():
            self.preset_combo.addItem(info.get("label", key), key)
        active_key = self.config.get("active_export_preset", "discord_8mb")
        idx = self.preset_combo.findData(active_key)
        if idx >= 0:
            self.preset_combo.setCurrentIndex(idx)
        tb_smart.addWidget(self.preset_combo)

        btn_copy_preset = QPushButton("📋 圧縮コピー")
        btn_copy_preset.setObjectName("primaryBtn")
        btn_copy_preset.setToolTip("選択中のプリセットでリサイズ・圧縮してクリップボードへコピー")
        btn_copy_preset.clicked.connect(self.copy_with_preset)
        tb_smart.addWidget(btn_copy_preset)

        btn_save = QPushButton("💾 自動命名保存")
        btn_save.clicked.connect(self.save_auto)
        tb_smart.addWidget(btn_save)

        btn_save_as = QPushButton("別名保存...")
        btn_save_as.clicked.connect(self.save_as)
        tb_smart.addWidget(btn_save_as)

        # Central scroll canvas + preset hint strip
        central = QWidget()
        vlay = QVBoxLayout(central)
        vlay.setContentsMargins(0, 0, 0, 0)
        vlay.setSpacing(0)

        preset_bar = QLabel(
            "  ショートカットプリセット: [1]赤枠+太字  [2]赤矢印  [3]黄枠  [4]青テキスト  [5]緑矢印  |  [Ctrl+C]原寸コピー  [Ctrl+Shift+C]圧縮コピー  [Ctrl+S]自動命名保存  [Ctrl+Z/Y]戻す/やり直し"
        )
        preset_bar.setStyleSheet(
            "background-color: rgba(255, 255, 255, 10); color: #bae6fd; "
            "border-bottom: 1px solid rgba(255, 255, 255, 24); padding: 5px 10px; font-size: 11px;"
        )
        vlay.addWidget(preset_bar)

        self.scroll_area = QScrollArea()
        self.scroll_area.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.canvas = _ImageCanvas(self)
        self.scroll_area.setWidget(self.canvas)
        vlay.addWidget(self.scroll_area, 1)

        self.setCentralWidget(central)
        self.setStatusBar(QStatusBar())
        self.select_tool("arrow")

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
        if not isinstance(focused, (QAbstractSpinBox, QLineEdit, QTextEdit, QPlainTextEdit)):
            if event.modifiers() in (Qt.KeyboardModifier.NoModifier, Qt.KeyboardModifier.KeypadModifier):
                preset = self._preset_by_key.get(event.text())
                if preset is not None:
                    self.apply_annotation_preset(preset)
                    event.accept()
                    return
        super().keyPressEvent(event)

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
        self._update_status()

    def _refresh_color_btn(self) -> None:
        self.color_btn.setStyleSheet(
            f"background-color: {self.stroke_color}; color: #ffffff; font-weight: bold; border-radius: 5px;"
        )

    def _pick_color(self) -> None:
        col = QColorDialog.getColor(QColor(self.stroke_color), self, "色を選択")
        if col.isValid():
            self.stroke_color = col.name().upper()
            self._refresh_color_btn()

    def _update_status(self) -> None:
        img = self.current_image
        self.statusBar().showMessage(
            f"サイズ: {img.width} × {img.height} px  |  ツール: {self.active_tool}  |  履歴: {self.history_idx + 1}/{len(self.history)}"
        )

    def undo(self) -> None:
        if self.history_idx > 0:
            self.history_idx -= 1
            self.canvas.set_image(self.current_image)
            self._update_status()

    def redo(self) -> None:
        if self.history_idx < len(self.history) - 1:
            self.history_idx += 1
            self.canvas.set_image(self.current_image)
            self._update_status()

    def apply_text_at(self, pos: tuple[int, int]) -> None:
        text, ok = QInputDialog.getMultiLineText(self, "テキスト貼り付け", "挿入するテキスト:")
        if not ok or not text.strip():
            return
        new_img = _draw_text_badge_pil(
            self.current_image,
            pos,
            text.strip(),
            _hex_to_rgb(self.stroke_color),
            font_size=self.font_size,
            bold=self.font_bold,
        )
        self._push_image(new_img)

    def commit_drag_action(self, p0: tuple[int, int], p1: tuple[int, int]) -> None:
        x0, y0 = min(p0[0], p1[0]), min(p0[1], p1[1])
        x1, y1 = max(p0[0], p1[0]), max(p0[1], p1[1])
        w, h = x1 - x0, y1 - y0
        if w < 3 and h < 3:
            return

        rect = Rect(x0, y0, max(1, w), max(1, h))
        rgb = _hex_to_rgb(self.stroke_color)
        tool = self.active_tool

        if tool == "arrow":
            self._push_image(_draw_arrow_pil(self.current_image, p0, p1, rgb, width=self.stroke_width))
        elif tool == "rect":
            out = self.current_image.copy()
            draw = ImageDraw.Draw(out)
            draw.rectangle((x0, y0, x1, y1), outline=rgb, width=self.stroke_width)
            self._push_image(out)
        elif tool == "rect_text":
            out = self.current_image.copy()
            draw = ImageDraw.Draw(out)
            draw.rectangle((x0, y0, x1, y1), outline=rgb, width=self.stroke_width)
            text, ok = QInputDialog.getMultiLineText(self, "枠＋太字テキスト", "ラベルテキスト:")
            if ok and text.strip():
                out = _draw_text_badge_pil(
                    out,
                    (x0, max(2, y0 - self.font_size - 16)),
                    text.strip(),
                    rgb,
                    font_size=self.font_size,
                    bold=self.font_bold,
                )
            self._push_image(out)
        elif tool in ("mosaic", "blur", "black"):
            self._push_image(apply_redaction(self.current_image, rect, mode=tool))
        elif tool == "spotlight":
            self._push_image(apply_spotlight(self.current_image, [rect]))

    def run_auto_redact(self) -> None:
        self.statusBar().showMessage("ローカルOCRで機密情報をスキャン中...")
        QApplication.processEvents()
        ocr_res = run_ocr(self.current_image)
        if ocr_res.error:
            QMessageBox.warning(self, "OCRエラー", ocr_res.error)
            return

        matches = detect_sensitive_boxes(
            ocr_res,
            patterns=self.config.get("redact_patterns"),
            ng_words=self.config.get("ng_words"),
        )
        if not matches:
            QMessageBox.information(
                self,
                "自動機密マスク",
                "メールアドレス・IPアドレス・APIキー・NGワードは検出されませんでした。",
            )
            return

        mode = self.config.get("redact_mode", "mosaic")
        out = self.current_image.copy()
        for m in matches:
            out = apply_redaction(out, m.rect, mode=mode)
        self._push_image(out)
        summary = ", ".join(sorted({m.category for m in matches}))
        QMessageBox.information(
            self,
            "自動機密マスク完了",
            f"{len(matches)} 件の機密箇所（{summary}）を自動マスク（{mode}）しました。",
        )

    def apply_beautify(self) -> None:
        preset = self.grad_combo.currentText()
        mac = self.mac_chk.isChecked()
        out = apply_beautify_frame(self.current_image, preset_name=preset, mac_titlebar=mac)
        self._push_image(out)

    def run_ocr_dialog(self) -> None:
        self.statusBar().showMessage("Windows OCR 実行中...")
        QApplication.processEvents()
        res = run_ocr(self.current_image)
        if res.error:
            QMessageBox.warning(self, "OCRエラー", res.error)
            return
        if not res.full_text.strip():
            QMessageBox.information(self, "OCR", "画像からテキストが検出されませんでした。")
            return
        QApplication.clipboard().setText(res.full_text)
        dlg = OcrResultDialog(res, self)
        dlg.exec()

    def run_qr_decode(self) -> None:
        results = decode_qr_codes(self.current_image)
        if not results:
            QMessageBox.information(self, "QRコード読取", "画像内にQRコードが見つかりませんでした。")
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
            QMessageBox.information(
                self,
                "QRコード検出（コピー済み）",
                f"読み取り内容:\n{all_text}",
            )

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

        # Put both compressed file URL (for WebP/JPG upload to Discord etc.) and bitmap on clipboard
        tmp_dir = Path(tempfile.gettempdir()) / "SnipexClipboard"
        tmp_dir.mkdir(parents=True, exist_ok=True)
        tmp_path = tmp_dir / f"snipex_clip_{int(time.time() * 1000)}.{ext}"
        tmp_path.write_bytes(data)

        # Clean up older temporary clipboard files safely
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
