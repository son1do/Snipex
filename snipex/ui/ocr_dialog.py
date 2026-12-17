from __future__ import annotations

from PIL import Image
import shiboken6
from PySide6.QtCore import QObject, QTimer, Signal
from PySide6.QtWidgets import (
    QApplication,
    QDialog,
    QHBoxLayout,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from ..ai_bg_remove import resolve_gemini_api_key, translate_text_gemini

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
    def __init__(self, ocr_res: OcrResult, parent: QWidget | None = None, *, api_key: str = "") -> None:
        super().__init__(parent)
        self._api_key = api_key
        self.setWindowTitle(f"OCR 文字起こし結果 ({ocr_res.language or 'Windows OCR'})")
        self.resize(700, 500)

        rows = extract_table_rows(ocr_res)
        md_text = table_to_markdown(rows)
        csv_text = table_to_csv(rows)

        layout = QVBoxLayout(self)
        self.tabs = QTabWidget()

        self.plain_edit = QPlainTextEdit(ocr_res.full_text)
        self.md_edit = QPlainTextEdit(md_text)
        self.csv_edit = QPlainTextEdit(csv_text)
        self.trans_edit = QPlainTextEdit("")
        self.trans_edit.setPlaceholderText("下の「日本語訳 / 英語訳」ボタンを押すと Gemini で翻訳結果を表示します。")

        self.tabs.addTab(self.plain_edit, "テキスト")
        self.tabs.addTab(self.md_edit, "Markdown テーブル")
        self.tabs.addTab(self.csv_edit, "CSV")
        self.tabs.addTab(self.trans_edit, "翻訳")
        layout.addWidget(self.tabs)

        btn_row = QHBoxLayout()
        btn_copy_plain = QPushButton("テキストをコピー")
        btn_copy_plain.setIcon(svg_icon("copy"))
        btn_copy_plain.setObjectName("primaryBtn")
        btn_copy_plain.clicked.connect(
            lambda: self._copy_inline(btn_copy_plain, "テキストをコピー", self.plain_edit.toPlainText())
        )

        btn_copy_md = QPushButton("Markdown表")
        btn_copy_md.setIcon(svg_icon("copy"))
        btn_copy_md.clicked.connect(
            lambda: self._copy_inline(btn_copy_md, "Markdown表", self.md_edit.toPlainText())
        )

        btn_copy_csv = QPushButton("CSV")
        btn_copy_csv.setIcon(svg_icon("copy"))
        btn_copy_csv.clicked.connect(
            lambda: self._copy_inline(btn_copy_csv, "CSV", self.csv_edit.toPlainText())
        )

        btn_tr_ja = QPushButton("日本語訳")
        btn_tr_ja.setToolTip("Gemini API で日本語に翻訳してコピー (#26)")
        btn_tr_ja.clicked.connect(lambda: self._run_translate("ja", btn_tr_ja, "日本語訳"))

        btn_tr_en = QPushButton("英語訳")
        btn_tr_en.setToolTip("Gemini API で英語に翻訳してコピー (#26)")
        btn_tr_en.clicked.connect(lambda: self._run_translate("en", btn_tr_en, "英語訳"))

        btn_close = QPushButton("閉じる")
        btn_close.clicked.connect(self.accept)

        btn_row.addWidget(btn_copy_plain)
        btn_row.addWidget(btn_copy_md)
        btn_row.addWidget(btn_copy_csv)
        btn_row.addWidget(btn_tr_ja)
        btn_row.addWidget(btn_tr_en)
        btn_row.addStretch()
        btn_row.addWidget(btn_close)
        layout.addLayout(btn_row)
        enable_clear_window(self, mode="acrylic")
        fade_in_dialog(self)

    def _run_translate(self, target_lang: str, button: QPushButton, orig_label: str) -> None:
        key = resolve_gemini_api_key(self._api_key)
        if not key:
            QMessageBox.information(
                self,
                "Gemini API キー未設定",
                "OCR 翻訳には設定画面の Gemini API キー（または環境変数 GEMINI_API_KEY）が必要です。",
            )
            return
        src = self.plain_edit.toPlainText().strip()
        if not src:
            return
        button.setEnabled(False)
        button.setText("翻訳中...")
        QApplication.processEvents()
        try:
            translated = translate_text_gemini(src, key, target_lang=target_lang)
            self.trans_edit.setPlainText(translated)
            self.tabs.setCurrentWidget(self.trans_edit)
            QApplication.clipboard().setText(translated)
            button.setText("✓ 翻訳コピー済")
            QTimer.singleShot(1400, self, lambda: button.setText(orig_label) if shiboken6.isValid(button) else None)
        except Exception as exc:
            QMessageBox.warning(self, "翻訳エラー", str(exc))
            button.setText(orig_label)
        finally:
            if shiboken6.isValid(button):
                button.setEnabled(True)

    def _copy_inline(self, button: QPushButton, original_label: str, text: str) -> None:
        QApplication.clipboard().setText(text)
        button.setText("✓ コピー済み")

        def _restore() -> None:
            if shiboken6.isValid(button):
                button.setText(original_label)

        QTimer.singleShot(1500, self, _restore)
