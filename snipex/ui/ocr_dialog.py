from __future__ import annotations

from PIL import Image
import shiboken6
from PySide6.QtCore import QObject, QTimer, Signal
from PySide6.QtWidgets import (
    QApplication,
    QDialog,
    QHBoxLayout,
    QPlainTextEdit,
    QPushButton,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from ..ocr_engine import (
    OcrResult,
    extract_table_rows,
    run_ocr,
    table_to_csv,
    table_to_markdown,
)
from .icons import svg_icon
from .theme import enable_clear_window, fade_in_dialog


class _OcrWorker(QObject):
    finished = Signal(object, str)  # (OcrResult, task_kind: "dialog" | "redact" | "quick")

    def __init__(self, image: Image.Image, lang_tag: str | None, task_kind: str) -> None:
        super().__init__()
        self.image = image.copy()
        self.lang_tag = lang_tag
        self.task_kind = task_kind

    def run(self) -> None:
        res = run_ocr(self.image, lang_tag=self.lang_tag)
        self.finished.emit(res, self.task_kind)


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
        fade_in_dialog(self)

    def _copy_inline(self, button: QPushButton, original_label: str, text: str) -> None:
        QApplication.clipboard().setText(text)
        button.setText("✓ コピー済み")

        def _restore() -> None:
            if shiboken6.isValid(button):
                button.setText(original_label)

        QTimer.singleShot(1500, self, _restore)
