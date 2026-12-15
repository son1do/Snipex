from __future__ import annotations

from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QFileDialog,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPlainTextEdit,
    QPushButton,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from ..config import ConfigManager
from ..export_manager import generate_filename
from .theme import enable_clear_window


class SettingsDialog(QDialog):
    def __init__(self, config: ConfigManager, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.config = config
        self.setWindowTitle("Snipex 設定")
        self.resize(560, 620)
        self._build_ui()
        enable_clear_window(self, mode="acrylic")

    def _build_ui(self) -> None:
        layout = QVBoxLayout(self)

        # 1. File naming & save folder
        grp_save = QGroupBox("自動保存・ファイル命名ルール")
        form_save = QFormLayout(grp_save)

        dir_row = QHBoxLayout()
        self.save_dir_edit = QLineEdit(str(self.config.get("save_dir", "")))
        btn_browse = QPushButton("参照...")
        btn_browse.clicked.connect(self._browse_dir)
        dir_row.addWidget(self.save_dir_edit, 1)
        dir_row.addWidget(btn_browse)
        form_save.addRow("保存先フォルダ:", dir_row)

        self.pattern_edit = QLineEdit(str(self.config.get("filename_pattern", "{date}_{time}_{app}")))
        self.pattern_preview = QLabel()
        self.pattern_preview.setStyleSheet("color: #93c5fd; font-size: 12px;")
        self.pattern_edit.textChanged.connect(self._update_preview)
        self._update_preview()
        form_save.addRow("命名ルール:", self.pattern_edit)
        form_save.addRow("プレビュー:", self.pattern_preview)
        layout.addWidget(grp_save)

        # 2. Privacy auto-redaction
        grp_priv = QGroupBox("自動プライバシー保護 (OCR連動マスク)")
        vpriv = QVBoxLayout(grp_priv)

        mode_row = QHBoxLayout()
        mode_row.addWidget(QLabel("マスク方式:"))
        self.redact_mode_combo = QComboBox()
        self.redact_mode_combo.addItem("ピクセルモザイク", "mosaic")
        self.redact_mode_combo.addItem("ガウスぼかし", "blur")
        self.redact_mode_combo.addItem("黒塗り", "black")
        cur_mode = self.config.get("redact_mode", "mosaic")
        idx = self.redact_mode_combo.findData(cur_mode)
        if idx >= 0:
            self.redact_mode_combo.setCurrentIndex(idx)
        mode_row.addWidget(self.redact_mode_combo, 1)
        vpriv.addLayout(mode_row)

        pats = self.config.get("redact_patterns", {})
        chk_row = QHBoxLayout()
        self.chk_email = QCheckBox("メールアドレス")
        self.chk_email.setChecked(bool(pats.get("email", True)))
        self.chk_ip = QCheckBox("IPアドレス")
        self.chk_ip.setChecked(bool(pats.get("ip", True)))
        self.chk_api = QCheckBox("APIキー/トークン")
        self.chk_api.setChecked(bool(pats.get("api_key", True)))
        self.chk_phone = QCheckBox("電話番号")
        self.chk_phone.setChecked(bool(pats.get("phone", False)))
        for c in (self.chk_email, self.chk_ip, self.chk_api, self.chk_phone):
            chk_row.addWidget(c)
        vpriv.addLayout(chk_row)

        vpriv.addWidget(QLabel("カスタムNGワード (1行につき1ワード):"))
        self.ng_words_edit = QPlainTextEdit("\n".join(self.config.get("ng_words", [])))
        self.ng_words_edit.setFixedHeight(76)
        vpriv.addWidget(self.ng_words_edit)
        layout.addWidget(grp_priv)

        # 3. Scroll capture settings
        grp_scroll = QGroupBox("スクロールキャプチャ設定")
        form_scroll = QFormLayout(grp_scroll)
        self.scroll_pages_spin = QSpinBox()
        self.scroll_pages_spin.setRange(2, 100)
        self.scroll_pages_spin.setValue(int(self.config.get("scroll_max_pages", 25)))
        self.scroll_delay_spin = QSpinBox()
        self.scroll_delay_spin.setRange(100, 1500)
        self.scroll_delay_spin.setSuffix(" ms")
        self.scroll_delay_spin.setValue(int(self.config.get("scroll_delay_ms", 280)))
        self.scroll_clicks_spin = QSpinBox()
        self.scroll_clicks_spin.setRange(-20, -1)
        self.scroll_clicks_spin.setValue(int(self.config.get("scroll_wheel_clicks", -5)))
        form_scroll.addRow("最大ページ数:", self.scroll_pages_spin)
        form_scroll.addRow("スクロール待機時間:", self.scroll_delay_spin)
        form_scroll.addRow("ホイール回転量 (負数=下):", self.scroll_clicks_spin)
        layout.addWidget(grp_scroll)

        # 4. Global hotkeys
        grp_hk = QGroupBox("グローバルホットキー")
        form_hk = QFormLayout(grp_hk)
        hks = self.config.get("hotkeys", {})
        self.hk_capture = QLineEdit(str(hks.get("capture", "Ctrl+Shift+S")))
        self.hk_repeat = QLineEdit(str(hks.get("repeat_last", "Ctrl+Shift+R")))
        self.hk_scroll = QLineEdit(str(hks.get("scroll_capture", "Ctrl+Shift+L")))
        self.hk_ocr = QLineEdit(str(hks.get("ocr_capture", "Ctrl+Shift+O")))
        self.hk_qr = QLineEdit(str(hks.get("qr_capture", "Ctrl+Shift+Q")))
        form_hk.addRow("通常キャプチャ:", self.hk_capture)
        form_hk.addRow("前回と同じ範囲を再撮影:", self.hk_repeat)
        form_hk.addRow("スクロールキャプチャ:", self.hk_scroll)
        form_hk.addRow("即OCR文字抽出:", self.hk_ocr)
        form_hk.addRow("即QRコード読取:", self.hk_qr)
        layout.addWidget(grp_hk)

        # Save / Cancel
        btn_row = QHBoxLayout()
        btn_row.addStretch()
        btn_cancel = QPushButton("キャンセル")
        btn_cancel.clicked.connect(self.reject)
        btn_save = QPushButton("保存")
        btn_save.setObjectName("primaryBtn")
        btn_save.clicked.connect(self._save)
        btn_row.addWidget(btn_cancel)
        btn_row.addWidget(btn_save)
        layout.addLayout(btn_row)

    def _browse_dir(self) -> None:
        chosen = QFileDialog.getExistingDirectory(self, "保存先フォルダを選択", self.save_dir_edit.text())
        if chosen:
            self.save_dir_edit.setText(chosen)

    def _update_preview(self) -> None:
        try:
            sample = generate_filename(self.pattern_edit.text(), app_name="VRChat", ext="png")
            self.pattern_preview.setText(f"例: {sample}  (利用可能: {{date}}, {{time}}, {{app}})")
        except Exception:
            self.pattern_preview.setText("プレースホルダの書式を確認してください: {date}, {time}, {app}")

    def _save(self) -> None:
        self.config.set("save_dir", self.save_dir_edit.text().strip(), auto_save=False)
        self.config.set("filename_pattern", self.pattern_edit.text().strip() or "{date}_{time}_{app}", auto_save=False)
        self.config.set("redact_mode", self.redact_mode_combo.currentData(), auto_save=False)
        self.config.set(
            "redact_patterns",
            {
                "email": self.chk_email.isChecked(),
                "ip": self.chk_ip.isChecked(),
                "api_key": self.chk_api.isChecked(),
                "phone": self.chk_phone.isChecked(),
                "ng_words": True,
            },
            auto_save=False,
        )
        ng_lines = [ln.strip() for ln in self.ng_words_edit.toPlainText().splitlines() if ln.strip()]
        self.config.set("ng_words", ng_lines, auto_save=False)
        self.config.set("scroll_max_pages", self.scroll_pages_spin.value(), auto_save=False)
        self.config.set("scroll_delay_ms", self.scroll_delay_spin.value(), auto_save=False)
        self.config.set("scroll_wheel_clicks", self.scroll_clicks_spin.value(), auto_save=False)
        self.config.set(
            "hotkeys",
            {
                "capture": self.hk_capture.text().strip(),
                "repeat_last": self.hk_repeat.text().strip(),
                "scroll_capture": self.hk_scroll.text().strip(),
                "ocr_capture": self.hk_ocr.text().strip(),
                "qr_capture": self.hk_qr.text().strip(),
            },
            auto_save=False,
        )
        self.config.save()
        self.accept()
