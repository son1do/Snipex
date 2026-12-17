from __future__ import annotations

import copy
import re

from PySide6.QtCore import QSize, Qt
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QComboBox,
    QDialog,
    QDoubleSpinBox,
    QFileDialog,
    QFormLayout,
    QFrame,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QPlainTextEdit,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QSpinBox,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from ..ai_bg_remove import resolve_gemini_api_key, test_gemini_api_key
from ..config import ConfigManager
from ..export_manager import generate_filename
from ..replay_buffer import find_ffmpeg, format_replay_duration, list_replay_monitors
from ..secret_store import protect_secret, unprotect_secret
from .icons import svg_icon
from .theme import UI_TONE_LABELS, apply_app_tone, enable_clear_window


class SettingsDialog(QDialog):
    def __init__(self, config: ConfigManager, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.config = config
        self._presets: dict[str, dict] = copy.deepcopy(config.get("export_presets", {}))
        self._initial_tone = str(config.get("ui_tone", "clear_dark"))
        self.setWindowTitle("Snipex 設定")
        self.resize(700, 620)
        self._build_ui()
        enable_clear_window(self, mode="acrylic")

    def _build_ui(self) -> None:
        layout = QVBoxLayout(self)
        body = QHBoxLayout()
        body.setSpacing(12)

        # Left side navigation list (#27, #28)
        self.nav_list = QListWidget()
        self.nav_list.setFixedWidth(176)
        self.nav_list.setIconSize(QSize(18, 18))
        self.nav_list.setSpacing(2)
        self.nav_list.setStyleSheet(
            "QListWidget { border-radius: 10px; padding: 6px; outline: none; }"
            "QListWidget::item { padding: 9px 10px; border-radius: 8px; margin-bottom: 3px; "
            "border-left: 3px solid transparent; }"
            "QListWidget::item:hover { background-color: rgba(148, 163, 184, 30); }"
            "QListWidget::item:selected { background-color: rgba(14, 165, 233, 210); color: #ffffff; "
            "font-weight: 600; border-left: 3px solid #bae6fd; }"
        )
        self.pages = QStackedWidget()
        self._nav_items: list[tuple[QListWidgetItem, str]] = []

        def _add_nav_page(
            widget: QWidget, label: str, icon_name: str, *, subtitle: str = "", scrollable: bool = False
        ) -> None:
            text = f"{label}\n{subtitle}" if subtitle else label
            it = QListWidgetItem(svg_icon(icon_name, None, 18), text)
            if subtitle:
                it.setToolTip(f"{label} — {subtitle}")
            self.nav_list.addItem(it)
            self._nav_items.append((it, icon_name))
            if scrollable:
                sc = QScrollArea()
                sc.setWidgetResizable(True)
                sc.setFrameShape(QFrame.Shape.NoFrame)
                sc.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
                sc.setStyleSheet("background: transparent;")
                widget.setStyleSheet("background: transparent;")
                sc.setWidget(widget)
                self.pages.addWidget(sc)
            else:
                self.pages.addWidget(widget)

        self.nav_list.currentRowChanged.connect(self.pages.setCurrentIndex)

        # Tab 1: General, Appearance, Save Naming
        tab_general = QWidget()
        vgen = QVBoxLayout(tab_general)

        grp_ui = QGroupBox("外観・動作")
        form_ui = QFormLayout(grp_ui)
        self.tone_combo = QComboBox()
        for key, label in UI_TONE_LABELS.items():
            self.tone_combo.addItem(label, key)
        tidx = self.tone_combo.findData(self._initial_tone)
        if tidx >= 0:
            self.tone_combo.setCurrentIndex(tidx)
        self.tone_combo.currentIndexChanged.connect(self._on_tone_preview_changed)
        form_ui.addRow("クリアデザイントーン:", self.tone_combo)

        self.chk_unsaved = QCheckBox("未保存・未コピーの編集があるときに確認ダイアログを表示")
        self.chk_unsaved.setChecked(bool(self.config.get("confirm_unsaved_close", True)))
        form_ui.addRow("", self.chk_unsaved)

        self.chk_auto_fit = QCheckBox("エディタ起動時にウィンドウへ自動フィット表示")
        self.chk_auto_fit.setChecked(bool(self.config.get("editor_auto_fit", False)))
        form_ui.addRow("", self.chk_auto_fit)
        vgen.addWidget(grp_ui)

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
        self.pattern_preview.setStyleSheet("color: #7dd3fc; font-size: 12px;")
        self.pattern_edit.textChanged.connect(self._update_preview)
        self._update_preview()
        form_save.addRow("命名ルール:", self.pattern_edit)
        form_save.addRow("プレビュー:", self.pattern_preview)

        self.subfolder_combo = QComboBox()
        self.subfolder_combo.addItem("なし（保存先フォルダ直下）", "none")
        self.subfolder_combo.addItem("月別フォルダ (YYYY-MM/)", "monthly")
        self.subfolder_combo.addItem("アプリ別フォルダ ({app}/)", "app")
        sidx = self.subfolder_combo.findData(str(self.config.get("subfolder_mode", "none")))
        if sidx >= 0:
            self.subfolder_combo.setCurrentIndex(sidx)
        form_save.addRow("自動サブフォルダ:", self.subfolder_combo)
        vgen.addWidget(grp_save)

        grp_hk = QGroupBox("グローバルホットキー")
        form_hk = QFormLayout(grp_hk)
        hks = self.config.get("hotkeys", {})
        self.hk_capture = QLineEdit(str(hks.get("capture", "Ctrl+Shift+S")))
        self.hk_repeat = QLineEdit(str(hks.get("repeat_last", "Ctrl+Shift+R")))
        self.hk_scroll = QLineEdit(str(hks.get("scroll_capture", "Ctrl+Shift+L")))
        self.hk_ocr = QLineEdit(str(hks.get("ocr_capture", "Ctrl+Shift+O")))
        self.hk_qr = QLineEdit(str(hks.get("qr_capture", "Ctrl+Shift+Q")))
        self.hk_replay = QLineEdit(str(hks.get("save_replay", "Ctrl+Shift+F10")))
        form_hk.addRow("通常キャプチャ:", self.hk_capture)
        form_hk.addRow("前回と同じ範囲を再撮影:", self.hk_repeat)
        form_hk.addRow("スクロールキャプチャ:", self.hk_scroll)
        form_hk.addRow("即OCR文字抽出:", self.hk_ocr)
        form_hk.addRow("即QRコード読取:", self.hk_qr)
        form_hk.addRow("インスタントリプレイ保存:", self.hk_replay)
        vgen.addWidget(grp_hk)
        vgen.addStretch()
        _add_nav_page(tab_general, "一般・外観", "settings", subtitle="保存先・テーマ・キー", scrollable=True)

        # Tab 2: Privacy, Scroll & Short Recording
        tab_cap = QWidget()
        vcap = QVBoxLayout(tab_cap)

        grp_priv = QGroupBox("自動プライバシー保護 (OCR連動マスク)")
        vpriv = QVBoxLayout(grp_priv)
        mode_row = QHBoxLayout()
        mode_row.addWidget(QLabel("マスク方式:"))
        self.redact_mode_combo = QComboBox()
        self.redact_mode_combo.addItem("ピクセルモザイク", "mosaic")
        self.redact_mode_combo.addItem("ガウスぼかし", "blur")
        self.redact_mode_combo.addItem("黒塗り", "black")
        idx = self.redact_mode_combo.findData(self.config.get("redact_mode", "mosaic"))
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
        self.ng_words_edit.setFixedHeight(74)
        vpriv.addWidget(self.ng_words_edit)
        vcap.addWidget(grp_priv)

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
        self.chk_scroll_focus = QCheckBox("撮影開始時に対象ウィンドウを自動で前面フォーカス")
        self.chk_scroll_focus.setChecked(bool(self.config.get("scroll_auto_focus", True)))
        form_scroll.addRow("最大ページ数:", self.scroll_pages_spin)
        form_scroll.addRow("スクロール待機時間:", self.scroll_delay_spin)
        form_scroll.addRow("ホイール回転量 (負数=下):", self.scroll_clicks_spin)
        form_scroll.addRow("", self.chk_scroll_focus)
        vcap.addWidget(grp_scroll)

        grp_rec = QGroupBox("短尺画面録画 (MP4 / WebP / GIF)")
        form_rec = QFormLayout(grp_rec)
        self.rec_dur_spin = QSpinBox()
        self.rec_dur_spin.setRange(3, 15)
        self.rec_dur_spin.setSuffix(" 秒")
        self.rec_dur_spin.setValue(int(self.config.get("record_duration_sec", 8)))
        self.rec_fps_spin = QSpinBox()
        self.rec_fps_spin.setRange(5, 15)
        self.rec_fps_spin.setSuffix(" fps")
        self.rec_fps_spin.setValue(int(self.config.get("record_fps", 10)))
        self.rec_fmt_combo = QComboBox()
        self.rec_fmt_combo.addItem("MP4 動画 (標準再生・高互換)", "mp4")
        self.rec_fmt_combo.addItem("アニメーション WebP (高画質・軽量)", "webp")
        self.rec_fmt_combo.addItem("GIF アニメーション (汎用)", "gif")
        ridx = self.rec_fmt_combo.findData(self.config.get("record_format", "webp"))
        if ridx >= 0:
            self.rec_fmt_combo.setCurrentIndex(ridx)
        form_rec.addRow("最大録画時間:", self.rec_dur_spin)
        form_rec.addRow("フレームレート:", self.rec_fps_spin)
        form_rec.addRow("出力形式:", self.rec_fmt_combo)
        vcap.addWidget(grp_rec)

        grp_replay = QGroupBox("インスタントリプレイ (ShadowPlay風・外部FFmpeg)")
        form_rep = QFormLayout(grp_replay)

        self.replay_monitor_combo = QComboBox()
        for info in list_replay_monitors():
            self.replay_monitor_combo.addItem(str(info["label"]), str(info["id"]))
        saved_mon = str(self.config.get("replay_monitor", "all") or "all")
        rm_idx = self.replay_monitor_combo.findData(saved_mon)
        if rm_idx >= 0:
            self.replay_monitor_combo.setCurrentIndex(rm_idx)

        dur_row = QHBoxLayout()
        dur_row.setSpacing(8)
        self.replay_dur_spin = QSpinBox()
        self.replay_dur_spin.setRange(30, 1800)
        self.replay_dur_spin.setSingleStep(30)
        self.replay_dur_spin.setSuffix(" 秒")
        init_dur = max(30, min(1800, int(self.config.get("replay_duration_sec", 300))))
        self.replay_dur_spin.setValue(init_dur)
        self.replay_dur_hint = QLabel(f"({format_replay_duration(init_dur)})")
        self.replay_dur_hint.setObjectName("mutedLabel")
        self.replay_dur_spin.valueChanged.connect(
            lambda v: self.replay_dur_hint.setText(f"({format_replay_duration(v)})")
        )
        dur_row.addWidget(self.replay_dur_spin)
        dur_row.addWidget(self.replay_dur_hint)
        dur_row.addStretch()

        self.replay_fps_combo = QComboBox()
        for rfps in (15, 24, 30, 60):
            self.replay_fps_combo.addItem(f"{rfps} fps", rfps)
        rf_idx = self.replay_fps_combo.findData(int(self.config.get("replay_fps", 30)))
        if rf_idx >= 0:
            self.replay_fps_combo.setCurrentIndex(rf_idx)

        self.chk_replay_audio = QCheckBox("システム音声も一緒に録音する (自動ループバック検出)")
        self.chk_replay_audio.setChecked(bool(self.config.get("replay_audio_enabled", True)))

        self.replay_audio_dev_edit = QLineEdit(str(self.config.get("replay_audio_device", "auto")))
        self.replay_audio_dev_edit.setPlaceholderText("auto（自動検出）または dshow 音声デバイス名")

        ff_row = QHBoxLayout()
        self.replay_ffmpeg_edit = QLineEdit(str(self.config.get("replay_ffmpeg_path", "")))
        self.replay_ffmpeg_edit.setPlaceholderText("空欄で自動検出 (PATH / WinGet / C:\\ffmpeg)")
        btn_ff_browse = QPushButton("参照...")
        btn_ff_browse.clicked.connect(self._browse_ffmpeg)
        ff_row.addWidget(self.replay_ffmpeg_edit, 1)
        ff_row.addWidget(btn_ff_browse)

        detected_ff = find_ffmpeg(self.replay_ffmpeg_edit.text())
        self.replay_ff_status = QLabel()
        self.replay_ff_status.setObjectName("mutedLabel")
        self.replay_ff_status.setWordWrap(True)
        self.replay_ff_status.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self._set_ffmpeg_status_label(detected_ff)

        form_rep.addRow("録画対象モニター:", self.replay_monitor_combo)
        form_rep.addRow("遡り保存時間:", dur_row)
        form_rep.addRow("フレームレート:", self.replay_fps_combo)
        form_rep.addRow("", self.chk_replay_audio)
        form_rep.addRow("音声デバイス:", self.replay_audio_dev_edit)
        form_rep.addRow("ffmpeg パス:", ff_row)
        form_rep.addRow("状態:", self.replay_ff_status)
        vcap.addWidget(grp_replay)

        grp_ai = QGroupBox("AI 背景透過 (Nano Banana 3 / Gemini API)")
        form_ai = QFormLayout(grp_ai)
        ai_key_row = QHBoxLayout()
        self.gemini_key_edit = QLineEdit(unprotect_secret(str(self.config.get("gemini_api_key", ""))))
        self.gemini_key_edit.setEchoMode(QLineEdit.EchoMode.Password)
        self.gemini_key_edit.setPlaceholderText("未入力時は環境変数 GEMINI_API_KEY を使用")
        btn_toggle_key = QPushButton("表示")
        btn_toggle_key.setCheckable(True)
        btn_toggle_key.setFixedWidth(54)
        btn_toggle_key.toggled.connect(
            lambda checked: self.gemini_key_edit.setEchoMode(
                QLineEdit.EchoMode.Normal if checked else QLineEdit.EchoMode.Password
            )
        )
        btn_test_key = QPushButton("接続テスト")
        btn_test_key.setFixedWidth(78)
        btn_test_key.clicked.connect(self._test_gemini_key)
        ai_key_row.addWidget(self.gemini_key_edit, 1)
        ai_key_row.addWidget(btn_toggle_key)
        ai_key_row.addWidget(btn_test_key)

        self.gemini_key_status = QLabel("")
        self.gemini_key_status.setObjectName("mutedLabel")
        self.gemini_key_status.setWordWrap(True)
        self.gemini_key_status.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)

        self.gemini_size_combo = QComboBox()
        self.gemini_size_combo.addItem("1K (標準・高速)", "1K")
        self.gemini_size_combo.addItem("2K (高精細)", "2K")
        gs_idx = self.gemini_size_combo.findData(str(self.config.get("gemini_bg_image_size", "1K")).upper())
        if gs_idx >= 0:
            self.gemini_size_combo.setCurrentIndex(gs_idx)

        ai_hint = QLabel("gemini-nano-banana-3（Paid tier 専用）でネイティブ透過 PNG を生成します。")
        ai_hint.setObjectName("mutedLabel")
        ai_hint.setWordWrap(True)
        ai_hint.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)

        form_ai.addRow("Gemini API キー:", ai_key_row)
        form_ai.addRow("出力解像度:", self.gemini_size_combo)
        form_ai.addRow("", self.gemini_key_status)
        form_ai.addRow("", ai_hint)
        vcap.addWidget(grp_ai)

        vcap.addStretch()
        _add_nav_page(tab_cap, "保護・録画", "shield", subtitle="マスク・リプレイ・AI", scrollable=True)

        # Tab 3: Custom Export Presets
        tab_presets = QWidget()
        vpre = QVBoxLayout(tab_presets)
        self.preset_list = QListWidget()
        self._reload_preset_list()
        vpre.addWidget(self.preset_list, 1)

        grp_add = QGroupBox("カスタム圧縮プリセット追加")
        fadd = QFormLayout(grp_add)
        self.p_label_edit = QLineEdit()
        self.p_label_edit.setPlaceholderText("例: X投稿用 (長辺1600px / WebP / 3MB)")
        self.p_edge_spin = QSpinBox()
        self.p_edge_spin.setRange(0, 8000)
        self.p_edge_spin.setSpecialValueText("リサイズなし (0)")
        self.p_edge_spin.setValue(1600)
        self.p_fmt_combo = QComboBox()
        for f in ("webp", "png", "jpg"):
            self.p_fmt_combo.addItem(f.upper(), f)
        self.p_mb_spin = QDoubleSpinBox()
        self.p_mb_spin.setRange(0.0, 50.0)
        self.p_mb_spin.setSingleStep(0.5)
        self.p_mb_spin.setSuffix(" MB")
        self.p_mb_spin.setValue(3.0)
        self.p_qual_spin = QSpinBox()
        self.p_qual_spin.setRange(30, 100)
        self.p_qual_spin.setValue(85)

        fadd.addRow("プリセット名:", self.p_label_edit)
        fadd.addRow("長辺上限 (px):", self.p_edge_spin)
        fadd.addRow("形式:", self.p_fmt_combo)
        fadd.addRow("最大サイズ (0=無制限):", self.p_mb_spin)
        fadd.addRow("品質:", self.p_qual_spin)

        pre_btns = QHBoxLayout()
        btn_add_pre = QPushButton("プリセットを追加")
        btn_add_pre.setObjectName("primaryBtn")
        btn_add_pre.clicked.connect(self._add_preset)
        btn_del_pre = QPushButton("選択中を削除")
        btn_del_pre.setObjectName("dangerBtn")
        btn_del_pre.clicked.connect(self._delete_preset)
        pre_btns.addWidget(btn_add_pre)
        pre_btns.addWidget(btn_del_pre)
        fadd.addRow("", pre_btns)
        vpre.addWidget(grp_add)
        _add_nav_page(tab_presets, "圧縮プリセット", "save", subtitle="出力サイズ・品質管理")

        self.nav_list.setCurrentRow(0)
        body.addWidget(self.nav_list)
        body.addWidget(self.pages, 1)
        layout.addLayout(body, 1)

        # Save / Cancel
        btn_row = QHBoxLayout()
        btn_row.addStretch()
        btn_cancel = QPushButton("キャンセル")
        btn_cancel.clicked.connect(self._cancel)
        btn_save = QPushButton("保存")
        btn_save.setObjectName("primaryBtn")
        btn_save.clicked.connect(self._save)
        btn_row.addWidget(btn_cancel)
        btn_row.addWidget(btn_save)
        layout.addLayout(btn_row)

    def _reload_preset_list(self) -> None:
        self.preset_list.clear()
        for key, info in self._presets.items():
            text = f"{info.get('label', key)}  [{str(info.get('format', 'png')).upper()} / edge:{info.get('max_edge', 0)} / max:{info.get('max_mb', 0)}MB]"
            item = QListWidgetItem(text)
            item.setData(256, key)
            self.preset_list.addItem(item)

    def _add_preset(self) -> None:
        label = self.p_label_edit.text().strip()
        if not label:
            return
        slug = re.sub(r"[^a-zA-Z0-9_]+", "_", label).strip("_").lower() or "custom"
        key = slug
        i = 1
        while key in self._presets:
            key = f"{slug}_{i}"
            i += 1
        self._presets[key] = {
            "label": label,
            "max_edge": self.p_edge_spin.value(),
            "format": self.p_fmt_combo.currentData(),
            "max_mb": round(self.p_mb_spin.value(), 2),
            "quality": self.p_qual_spin.value(),
        }
        self.p_label_edit.clear()
        self._reload_preset_list()

    def _delete_preset(self) -> None:
        if len(self._presets) <= 1:
            return
        cur = self.preset_list.currentItem()
        if cur is None:
            return
        key = cur.data(256)
        if key in self._presets:
            del self._presets[key]
            self._reload_preset_list()

    def _browse_dir(self) -> None:
        chosen = QFileDialog.getExistingDirectory(self, "保存先フォルダを選択", self.save_dir_edit.text())
        if chosen:
            self.save_dir_edit.setText(chosen)

    def _set_ffmpeg_status_label(self, path_str: str | None) -> None:
        if path_str:
            short = path_str if len(path_str) <= 58 else f"...{path_str[-55:]}"
            self.replay_ff_status.setText(f"検出済み: {short}")
            self.replay_ff_status.setToolTip(path_str)
        else:
            self.replay_ff_status.setText("未検出 — winget install Gyan.FFmpeg で導入できます")
            self.replay_ff_status.setToolTip("")

    def _browse_ffmpeg(self) -> None:
        chosen, _ = QFileDialog.getOpenFileName(
            self,
            "ffmpeg.exe を選択",
            self.replay_ffmpeg_edit.text() or "C:\\",
            "Executable (ffmpeg.exe);;All Files (*)",
        )
        if chosen:
            self.replay_ffmpeg_edit.setText(chosen)
            self._set_ffmpeg_status_label(chosen)

    def _test_gemini_key(self) -> None:
        key = resolve_gemini_api_key(self.gemini_key_edit.text().strip())
        self.gemini_key_status.setText("接続テスト中...")
        QApplication.processEvents()
        ok, msg = test_gemini_api_key(key)
        color = "#34d399" if ok else "#f87171"
        self.gemini_key_status.setStyleSheet(f"color: {color}; font-size: 11px;")
        self.gemini_key_status.setText(msg)

    def _update_preview(self) -> None:
        try:
            sample = generate_filename(self.pattern_edit.text(), app_name="VRChat", ext="png")
            self.pattern_preview.setText(f"例: {sample}  (利用可能: {{date}}, {{time}}, {{app}})")
        except Exception:
            self.pattern_preview.setText("プレースホルダの書式を確認してください: {date}, {time}, {app}")

    def _on_tone_preview_changed(self) -> None:
        apply_app_tone(str(self.tone_combo.currentData()))
        for it, icon_name in self._nav_items:
            it.setIcon(svg_icon(icon_name, None, 16))

    def reject(self) -> None:
        apply_app_tone(self._initial_tone)
        super().reject()

    def _cancel(self) -> None:
        self.reject()

    def _save(self) -> None:
        tone = str(self.tone_combo.currentData())
        self.config.set("ui_tone", tone, auto_save=False)
        self.config.set("confirm_unsaved_close", self.chk_unsaved.isChecked(), auto_save=False)
        self.config.set("editor_auto_fit", self.chk_auto_fit.isChecked(), auto_save=False)
        self.config.set("save_dir", self.save_dir_edit.text().strip(), auto_save=False)
        self.config.set("filename_pattern", self.pattern_edit.text().strip() or "{date}_{time}_{app}", auto_save=False)
        self.config.set("subfolder_mode", str(self.subfolder_combo.currentData() or "none"), auto_save=False)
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
        self.config.set("scroll_auto_focus", self.chk_scroll_focus.isChecked(), auto_save=False)
        self.config.set("record_duration_sec", self.rec_dur_spin.value(), auto_save=False)
        self.config.set("record_fps", self.rec_fps_spin.value(), auto_save=False)
        self.config.set("record_format", self.rec_fmt_combo.currentData(), auto_save=False)
        self.config.set("replay_monitor", str(self.replay_monitor_combo.currentData() or "all"), auto_save=False)
        self.config.set("replay_duration_sec", int(self.replay_dur_spin.value()), auto_save=False)
        self.config.set("replay_fps", int(self.replay_fps_combo.currentData() or 30), auto_save=False)
        self.config.set("replay_audio_enabled", self.chk_replay_audio.isChecked(), auto_save=False)
        self.config.set("replay_audio_device", self.replay_audio_dev_edit.text().strip() or "auto", auto_save=False)
        self.config.set("replay_ffmpeg_path", self.replay_ffmpeg_edit.text().strip(), auto_save=False)
        self.config.set("gemini_api_key", protect_secret(self.gemini_key_edit.text().strip()), auto_save=False)
        self.config.set("gemini_bg_image_size", str(self.gemini_size_combo.currentData() or "1K"), auto_save=False)
        self.config.set("export_presets", self._presets, auto_save=False)
        self.config.set(
            "hotkeys",
            {
                "capture": self.hk_capture.text().strip(),
                "repeat_last": self.hk_repeat.text().strip(),
                "scroll_capture": self.hk_scroll.text().strip(),
                "ocr_capture": self.hk_ocr.text().strip(),
                "qr_capture": self.hk_qr.text().strip(),
                "save_replay": self.hk_replay.text().strip() or "Ctrl+Shift+F10",
            },
            auto_save=False,
        )
        self.config.save()
        apply_app_tone(tone)
        self.accept()
