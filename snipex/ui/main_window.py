from __future__ import annotations

import sys
import webbrowser
from pathlib import Path

from PIL import Image
import shiboken6
from PySide6.QtCore import QPoint, QRect, QSize, Qt, QTimer
from PySide6.QtGui import (
    QAction,
    QColor,
    QDragEnterEvent,
    QDropEvent,
    QFont,
    QIcon,
    QKeySequence,
    QPainter,
    QPen,
    QPixmap,
    QShortcut,
)
from PySide6.QtWidgets import (
    QApplication,
    QComboBox,
    QDialog,
    QFileDialog,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMainWindow,
    QMenu,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QSizePolicy,
    QStackedWidget,
    QSystemTrayIcon,
    QVBoxLayout,
    QWidget,
)

from .. import APP_NAME, APP_VERSION
from ..annotations import load_image_for_editor
from ..capture_engine import capture_region, capture_virtual_screen, detect_target_app_name
from ..config import ConfigManager
from ..history_store import CaptureHistoryStore, decode_history_webp
from ..qr_decoder import decode_qr_codes
from ..replay_buffer import ReplayBufferManager, format_replay_duration, list_replay_monitors
from ..uia_snap import collect_ui_elements
from ..win32_utils import Rect, create_global_hotkey_filter, get_foreground_window_info
from .capture_guides import _CaptureFrameGuide, _CountdownBanner, _ShutterFlashOverlay
from .clipboard_utils import (
    copy_file_to_clipboard,
    extract_dropped_image_paths,
    read_clipboard_pil_image,
)
from .editor import EditorWindow, OcrResultDialog, _OcrWorker
from .history_panel import HistoryDialog, HistoryListView, flash_copy_button
from .icons import get_default_icon_color, svg_icon
from .overlay import CaptureOverlaySession
from .record_dialogs import (
    _RecordDoneDialog,
    _RecordWorker,
    _ReplaySaveWorker,
    _ScrollCaptureWorker,
    _ScrollProgressDialog,
)
from .settings_dialog import SettingsDialog
from .theme import enable_clear_window, pil_to_qpixmap
from .widgets import (
    DropZoneOverlay,
    FramelessResizeHelper,
    GlassTitleBar,
    GlassToast,
    handle_frameless_resize_native_event,
)
from .worker_utils import BackgroundTaskRunner


def _resolve_asset_path(filename: str) -> Path:
    base = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parents[2]))
    return base / "assets" / filename


def create_app_icon() -> QIcon:
    for fname in ("snipex.ico", "snipex.png"):
        p = _resolve_asset_path(fname)
        if p.exists():
            ic = QIcon(str(p))
            if not ic.isNull():
                return ic

    pm = QPixmap(64, 64)
    pm.fill(Qt.GlobalColor.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    p.setBrush(QColor("#2563eb"))
    p.setPen(Qt.PenStyle.NoPen)
    p.drawRoundedRect(4, 4, 56, 56, 14, 14)
    p.setPen(QColor("#ffffff"))
    f = p.font()
    f.setBold(True)
    f.setPointSize(26)
    p.setFont(f)
    p.drawText(pm.rect(), Qt.AlignmentFlag.AlignCenter, "S")
    p.end()
    return QIcon(pm)


class LauncherWindow(QMainWindow):
    def __init__(self, config: ConfigManager) -> None:
        super().__init__()
        self.setWindowFlags(self.windowFlags() | Qt.WindowType.FramelessWindowHint)
        self.setAcceptDrops(True)

        self.config = config
        self.app_icon = create_app_icon()
        self.setWindowIcon(self.app_icon)
        self.setWindowTitle(f"{APP_NAME} v{APP_VERSION}")

        self._active_overlay: CaptureOverlaySession | None = None
        self._editors: list[EditorWindow] = []
        self._hidden_editor_for_capture: EditorWindow | None = None
        self._tray_notified = False
        self._capture_history: list[dict] = []  # recent 20 captures: {bytes, thumb, app, size, time}
        self._scroll_runner = BackgroundTaskRunner(self)
        self._scroll_dialog: _ScrollProgressDialog | None = None

        self._rec_runner = BackgroundTaskRunner(self)
        self._rec_dialog: _ScrollProgressDialog | None = None
        self._rec_guide: _CaptureFrameGuide | None = None

        self._replay_manager = ReplayBufferManager()
        self._replay_save_runner = BackgroundTaskRunner(self)
        self._replay_health_timer = QTimer(self)
        self._replay_health_timer.setInterval(3000)
        self._replay_health_timer.timeout.connect(self._check_replay_health)
        self._replay_ui_timer = QTimer(self)
        self._replay_ui_timer.setInterval(1000)
        self._replay_ui_timer.timeout.connect(self._tick_replay_ui)
        self._replay_pulse_on = True

        self._ocr_runner = BackgroundTaskRunner(self)
        self._themed_buttons: list[tuple[QPushButton, str, int, str | None]] = []

        self._countdown_banner: _CountdownBanner | None = None
        self._capture_frame_guide: _CaptureFrameGuide | None = None
        self._countdown_timer: QTimer | None = None
        self._overlay_launch_timer = QTimer(self)
        self._overlay_launch_timer.setSingleShot(True)
        self._overlay_launch_timer.timeout.connect(self._launch_overlay)
        self._countdown_left = 0
        self._pending_mode = "normal"
        self._pending_delay = 0
        self._pending_region: Rect | None = None

        self._build_ui()
        self._load_persisted_history()
        self._drop_overlay = DropZoneOverlay(self, "ここに画像ファイルをドロップして編集")
        self._resize_helper = FramelessResizeHelper(self, edge_thickness=6, corner_size=12)
        self._restore_mode_and_geometry()
        self._setup_tray()
        self._setup_hotkeys()
        self._screens_connected = False
        app_inst = QApplication.instance()
        if app_inst is not None:
            app_inst.screenAdded.connect(self._on_screens_changed)
            app_inst.screenRemoved.connect(self._on_screens_changed)
            self._screens_connected = True
        QShortcut(QKeySequence("Ctrl+V"), self, self.open_from_clipboard)
        QShortcut(QKeySequence("Ctrl+O"), self, self.open_image_file)
        enable_clear_window(self, mode="acrylic")

    def _build_ui(self) -> None:
        central = QWidget()
        central.setObjectName("glassRoot")
        central.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        outer = QVBoxLayout(central)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)

        self.btn_history = QPushButton("")
        self.btn_history.setIcon(svg_icon("history", None, 15))
        self.btn_history.setFixedSize(28, 26)
        self.btn_history.setCheckable(True)
        self.btn_history.setToolTip("最近の撮影履歴を表示 (直近20件)")
        self.btn_history.clicked.connect(self.toggle_history_drawer)
        self._themed_buttons.append((self.btn_history, "history", 15, None))

        self.btn_dock_mode = QPushButton("")
        self.btn_dock_mode.setIcon(svg_icon("dock", None, 15))
        self.btn_dock_mode.setFixedSize(28, 26)
        self.btn_dock_mode.setCheckable(True)
        self.btn_dock_mode.setToolTip("スリムドック表示 ⇔ カード表示")
        self.btn_dock_mode.clicked.connect(self.toggle_dock_mode)
        self._themed_buttons.append((self.btn_dock_mode, "dock", 15, None))

        btn_settings_hdr = QPushButton("")
        btn_settings_hdr.setIcon(svg_icon("settings", None, 15))
        btn_settings_hdr.setFixedSize(28, 26)
        btn_settings_hdr.setToolTip("設定")
        btn_settings_hdr.clicked.connect(self.open_settings)
        self._themed_buttons.append((btn_settings_hdr, "settings", 15, None))

        self.title_bar = GlassTitleBar(
            self,
            title=f"{APP_NAME} v{APP_VERSION}",
            subtitle="高機能キャプチャ",
            allow_maximize=False,
            extra_widgets=[self.btn_history, self.btn_dock_mode, btn_settings_hdr],
        )
        outer.addWidget(self.title_bar)

        self.stack = QStackedWidget()
        self.stack.addWidget(self._build_card_page())
        self.stack.addWidget(self._build_dock_page())
        outer.addWidget(self.stack, 1)

        self.setCentralWidget(central)

    def _build_card_page(self) -> QWidget:
        page = QWidget()
        root = QVBoxLayout(page)
        root.setContentsMargins(14, 10, 14, 10)
        root.setSpacing(8)

        # Delay selector + open file + clipboard row
        top_row = QHBoxLayout()
        top_row.setSpacing(6)
        top_row.addWidget(QLabel("遅延:"))
        self.delay_combo = QComboBox()
        self.delay_combo.setMinimumWidth(104)
        self.delay_combo.addItem("なし (即時)", 0)
        self.delay_combo.addItem("3 秒後", 3)
        self.delay_combo.addItem("5 秒後", 5)
        self.delay_combo.addItem("10 秒後", 10)
        top_row.addWidget(self.delay_combo, 1)

        btn_open = QPushButton("画像を開く")
        btn_open.setIcon(svg_icon("folder", None, 15))
        btn_open.setToolTip("PC 内の画像ファイルを選択してエディタで開く (Ctrl+O)")
        btn_open.clicked.connect(self.open_image_file)
        self._themed_buttons.append((btn_open, "folder", 15, None))
        top_row.addWidget(btn_open)

        btn_clip = QPushButton("クリップボード")
        btn_clip.setIcon(svg_icon("clipboard_in", None, 15))
        btn_clip.setToolTip("クリップボード内の画像を直接エディタで開く (Ctrl+V)")
        btn_clip.clicked.connect(self.open_from_clipboard)
        self._themed_buttons.append((btn_clip, "clipboard_in", 15, None))
        top_row.addWidget(btn_clip)
        root.addLayout(top_row)

        grid = QGridLayout()
        grid.setSpacing(8)
        grid.setColumnStretch(0, 1)
        grid.setColumnStretch(1, 1)
        icon_sz = QSize(19, 19)

        btn_normal = QPushButton("範囲 / UI要素キャプチャ\n(Ctrl+Shift+S)")
        btn_normal.setIcon(svg_icon("camera", "#ffffff", 19))
        btn_normal.setIconSize(icon_sz)
        btn_normal.setObjectName("primaryBtn")
        btn_normal.setMinimumHeight(54)
        btn_normal.clicked.connect(lambda: self.trigger_capture("normal"))
        grid.addWidget(btn_normal, 0, 0)

        btn_repeat = QPushButton("前回と同じ範囲を再撮影\n(Ctrl+Shift+R)")
        btn_repeat.setIcon(svg_icon("repeat", None, 19))
        btn_repeat.setIconSize(icon_sz)
        btn_repeat.setMinimumHeight(54)
        btn_repeat.clicked.connect(self.repeat_last_capture)
        self._themed_buttons.append((btn_repeat, "repeat", 19, None))
        grid.addWidget(btn_repeat, 0, 1)

        btn_scroll = QPushButton("スクロールキャプチャ\n(Ctrl+Shift+L)")
        btn_scroll.setIcon(svg_icon("scroll", "#ffffff", 19))
        btn_scroll.setIconSize(icon_sz)
        btn_scroll.setObjectName("accentBtn")
        btn_scroll.setMinimumHeight(54)
        btn_scroll.clicked.connect(lambda: self.trigger_capture("scroll"))
        grid.addWidget(btn_scroll, 1, 0)

        btn_delay3 = QPushButton("3秒後に撮影\n(範囲指定→自動シャッター)")
        btn_delay3.setIcon(svg_icon("timer", None, 19))
        btn_delay3.setIconSize(icon_sz)
        btn_delay3.setMinimumHeight(54)
        btn_delay3.clicked.connect(lambda: self.trigger_capture("normal", force_delay=3))
        self._themed_buttons.append((btn_delay3, "timer", 19, None))
        grid.addWidget(btn_delay3, 1, 1)

        btn_ocr = QPushButton("即OCR文字抽出・表\n(Ctrl+Shift+O)")
        btn_ocr.setIcon(svg_icon("ocr", None, 19))
        btn_ocr.setIconSize(icon_sz)
        btn_ocr.setMinimumHeight(50)
        btn_ocr.clicked.connect(lambda: self.trigger_capture("ocr"))
        self._themed_buttons.append((btn_ocr, "ocr", 19, None))
        grid.addWidget(btn_ocr, 2, 0)

        btn_qr = QPushButton("QRコード即時読取\n(Ctrl+Shift+Q)")
        btn_qr.setIcon(svg_icon("qr", None, 19))
        btn_qr.setIconSize(icon_sz)
        btn_qr.setMinimumHeight(50)
        btn_qr.clicked.connect(lambda: self.trigger_capture("qr"))
        self._themed_buttons.append((btn_qr, "qr", 19, None))
        grid.addWidget(btn_qr, 2, 1)

        rec_row_w = QWidget()
        rec_row = QHBoxLayout(rec_row_w)
        rec_row.setContentsMargins(0, 0, 0, 0)
        rec_row.setSpacing(6)

        btn_rec = QPushButton("短尺画面録画 (3秒カウントダウン)")
        btn_rec.setIcon(svg_icon("record", "#ef4444", 19))
        btn_rec.setIconSize(icon_sz)
        btn_rec.setMinimumHeight(42)
        btn_rec.clicked.connect(lambda: self.trigger_capture("record"))
        rec_row.addWidget(btn_rec, 1)

        self.record_fmt_combo = QComboBox()
        self.record_fmt_combo.setFixedHeight(42)
        self.record_fmt_combo.setMinimumWidth(116)
        self.record_fmt_combo.setToolTip("短尺録画の保存形式を選択（MP4はシステム音声も同時録音）")
        for flbl, fval in (("MP4 (音声付)", "mp4"), ("WebP (軽量)", "webp"), ("GIF (汎用)", "gif")):
            self.record_fmt_combo.addItem(flbl, fval)
        self._sync_record_format_combo()
        self.record_fmt_combo.currentIndexChanged.connect(self._on_record_fmt_changed)
        rec_row.addWidget(self.record_fmt_combo)

        grid.addWidget(rec_row_w, 3, 0, 1, 2)

        replay_dur_sec = max(30, int(self.config.get("replay_duration_sec", 300)))
        replay_dur_lbl = format_replay_duration(replay_dur_sec)
        self.btn_replay_toggle = QPushButton("リプレイ待機: OFF")
        self.btn_replay_toggle.setCheckable(True)
        self.btn_replay_toggle.setIcon(svg_icon("record", "#22c55e", 17))
        self.btn_replay_toggle.setIconSize(QSize(17, 17))
        self.btn_replay_toggle.setMinimumHeight(40)
        self.btn_replay_toggle.setToolTip("ShadowPlay風にバックグラウンドで直近N分を常時録画待機（要ffmpeg）")
        self.btn_replay_toggle.clicked.connect(self.toggle_replay_buffer)
        grid.addWidget(self.btn_replay_toggle, 4, 0)

        save_row_w = QWidget()
        save_row = QHBoxLayout(save_row_w)
        save_row.setContentsMargins(0, 0, 0, 0)
        save_row.setSpacing(4)

        self.btn_replay_save = QPushButton(f"直近{replay_dur_lbl}を保存\n(Ctrl+Shift+F10)")
        self.btn_replay_save.setIcon(svg_icon("save", None, 17))
        self.btn_replay_save.setIconSize(QSize(17, 17))
        self.btn_replay_save.setMinimumHeight(46)
        self.btn_replay_save.setEnabled(False)
        self.btn_replay_save.clicked.connect(lambda: self.save_instant_replay())
        self._themed_buttons.append((self.btn_replay_save, "save", 17, None))
        save_row.addWidget(self.btn_replay_save, 1)

        self.btn_replay_save_quick = QPushButton("▾")
        self.btn_replay_save_quick.setFixedSize(26, 46)
        self.btn_replay_save_quick.setStyleSheet("QPushButton { padding: 0; font-size: 12px; }")
        self.btn_replay_save_quick.setEnabled(False)
        self.btn_replay_save_quick.setToolTip("直近 30秒 / 1分 / 2分 だけ切り出して即保存")
        self.btn_replay_save_quick.clicked.connect(self._open_replay_quick_save_menu)
        save_row.addWidget(self.btn_replay_save_quick)
        grid.addWidget(save_row_w, 4, 1)

        root.addLayout(grid)

        # Live replay buffer progress meter (visible only while replay buffer is active #20)
        self.replay_progress_bar = QProgressBar()
        self.replay_progress_bar.setRange(0, 100)
        self.replay_progress_bar.setValue(0)
        self.replay_progress_bar.setTextVisible(False)
        self.replay_progress_bar.setFixedHeight(5)
        self.replay_progress_bar.setStyleSheet(
            "QProgressBar { background-color: rgba(148, 163, 184, 38); border: none; border-radius: 2px; }"
            "QProgressBar::chunk { background-color: #22c55e; border-radius: 2px; }"
        )
        self.replay_progress_bar.setVisible(False)
        root.addWidget(self.replay_progress_bar)

        # Quick replay target monitor & duration controls
        replay_opt_row = QHBoxLayout()
        replay_opt_row.setSpacing(6)
        lbl_mon = QLabel("録画画面:")
        lbl_mon.setObjectName("mutedLabel")
        replay_opt_row.addWidget(lbl_mon)

        self.replay_monitor_combo = QComboBox()
        self.replay_monitor_combo.setMinimumWidth(0)
        self.replay_monitor_combo.setSizeAdjustPolicy(
            QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon
        )
        self.replay_monitor_combo.setToolTip("リプレイ待機で録画するモニターを選択（稼働中に変更すると自動で再起動します）")
        self.replay_monitor_combo.currentIndexChanged.connect(self._on_replay_quick_changed)
        replay_opt_row.addWidget(self.replay_monitor_combo, 1)

        lbl_dur = QLabel("待機時間:")
        lbl_dur.setObjectName("mutedLabel")
        replay_opt_row.addWidget(lbl_dur)

        self.replay_dur_combo = QComboBox()
        self.replay_dur_combo.setMinimumWidth(92)
        self.replay_dur_combo.setToolTip("直近何秒・何分を遡って保存するかを選択（細かい秒数は設定画面でも指定可）")
        self.replay_dur_combo.currentIndexChanged.connect(self._on_replay_quick_changed)
        replay_opt_row.addWidget(self.replay_dur_combo)
        self._sync_replay_quick_controls()
        root.addLayout(replay_opt_row)

        self.status_lbl = QLabel("待機中 — 画像ファイルのD&Dや Ctrl+V でもエディタを開けます")
        self.status_lbl.setObjectName("mutedLabel")
        self.status_lbl.setMinimumWidth(0)
        self.status_lbl.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.status_lbl.setWordWrap(True)
        root.addWidget(self.status_lbl)

        # Collapsible capture history drawer (recent 20 captures)
        self.history_drawer = QFrame()
        self.history_drawer.setObjectName("historyDrawer")
        h_lay = QVBoxLayout(self.history_drawer)
        h_lay.setContentsMargins(8, 6, 8, 6)
        h_lay.setSpacing(4)

        h_hdr = QHBoxLayout()
        self.history_title_lbl = QLabel("撮影履歴 (0/20)")
        self.history_title_lbl.setObjectName("sectionTitle")
        h_hdr.addWidget(self.history_title_lbl)
        h_hdr.addStretch()
        self.history_search_edit = QLineEdit()
        self.history_search_edit.setPlaceholderText("アプリ名で検索...")
        self.history_search_edit.setFixedSize(140, 22)
        self.history_search_edit.setStyleSheet("QLineEdit { font-size: 11px; padding: 1px 6px; border-radius: 6px; }")
        h_hdr.addWidget(self.history_search_edit)
        btn_clear_hist = QPushButton("履歴クリア")
        btn_clear_hist.setObjectName("compactBtn")
        btn_clear_hist.setFixedHeight(22)
        btn_clear_hist.clicked.connect(self._clear_history)
        h_hdr.addWidget(btn_clear_hist)
        h_lay.addLayout(h_hdr)

        self.history_list_view = HistoryListView(
            get_entries=lambda: self._capture_history,
            on_open=self._reopen_history_item,
            on_copy=self._copy_history_item,
            on_delete=self._delete_history_item,
            compact=True,
            search_edit=self.history_search_edit,
            parent=self.history_drawer,
        )
        h_lay.addWidget(self.history_list_view)

        self.history_drawer.setVisible(False)
        root.addWidget(self.history_drawer)
        return page

    def _build_dock_page(self) -> QWidget:
        page = QWidget()
        lay = QHBoxLayout(page)
        lay.setContentsMargins(10, 8, 10, 8)
        lay.setSpacing(6)

        dock_items = [
            ("camera", "範囲/UIキャプチャ", "primaryBtn", lambda: self.trigger_capture("normal")),
            ("repeat", "前回再撮影", None, self.repeat_last_capture),
            ("scroll", "スクロール撮影", "accentBtn", lambda: self.trigger_capture("scroll")),
            ("timer", "3秒後撮影", None, lambda: self.trigger_capture("normal", force_delay=3)),
            ("ocr", "即OCR", None, lambda: self.trigger_capture("ocr")),
            ("qr", "即QR読取", None, lambda: self.trigger_capture("qr")),
            ("record", "短尺録画 (MP4/WebP/GIF · 3秒前カウント)", None, lambda: self.trigger_capture("record")),
            ("folder", "画像ファイルを開く (Ctrl+O)", None, self.open_image_file),
            ("clipboard_in", "クリップボード編集", None, self.open_from_clipboard),
        ]
        for icon_name, tip, obj_name, slot in dock_items:
            b = QPushButton("")
            fixed_col = "#ef4444" if icon_name == "record" else ("#ffffff" if obj_name else None)
            b.setIcon(svg_icon(icon_name, fixed_col, 18))
            b.setIconSize(QSize(18, 18))
            b.setFixedSize(40, 36)
            b.setToolTip(tip)
            if obj_name:
                b.setObjectName(obj_name)
            b.clicked.connect(slot)
            if fixed_col is None:
                self._themed_buttons.append((b, icon_name, 18, None))
            lay.addWidget(b)
        return page

    def _restore_mode_and_geometry(self) -> None:
        dock = bool(self.config.get("launcher_dock_mode", False))
        self.btn_dock_mode.setChecked(dock)
        self._apply_dock_layout(dock, restore_pos=True)

    def toggle_dock_mode(self) -> None:
        dock = self.btn_dock_mode.isChecked()
        self.config.set("launcher_dock_mode", dock)
        self._apply_dock_layout(dock, restore_pos=False)

    def toggle_history_drawer(self) -> None:
        show = self.btn_history.isChecked()
        if show and self.btn_dock_mode.isChecked():
            self.btn_dock_mode.setChecked(False)
            self.config.set("launcher_dock_mode", False)
            self._apply_dock_layout(False, restore_pos=False)
        self.history_drawer.setVisible(show)
        self._refresh_history_ui()
        if show:
            self.resize(max(self.width(), 530), max(self.height(), 616))
        else:
            self.resize(max(self.width(), 530), 446)

    @property
    def _history_store(self) -> CaptureHistoryStore:
        return CaptureHistoryStore(self.config.path.parent / "history", max_items=20)

    def _load_persisted_history(self) -> None:
        """Restore up to 20 recent captures persisted under <config_dir>/history/ (#6)."""
        self._capture_history = self._history_store.load_entries(pil_to_qpixmap)
        self._refresh_history_ui()

    def _save_history_index(self) -> None:
        self._history_store.save_index(self._capture_history)

    def _record_history(self, img: Image.Image, app_name: str) -> None:
        entry = self._history_store.create_entry(img, app_name, pil_to_qpixmap)
        self._capture_history.insert(0, entry)
        del self._capture_history[20:]
        self._save_history_index()
        self._refresh_history_ui()

    def _decode_history_image(self, entry: dict) -> Image.Image:
        return decode_history_webp(entry["bytes"])

    def _clear_history(self) -> None:
        self._capture_history.clear()
        self._save_history_index()
        self._refresh_history_ui()

    def _delete_history_item(self, idx: int) -> None:
        if 0 <= idx < len(self._capture_history):
            self._capture_history.pop(idx)
            self._save_history_index()
            self._refresh_history_ui()

    def _refresh_history_ui(self) -> None:
        if not hasattr(self, "history_list_view"):
            return
        self.history_title_lbl.setText(f"撮影履歴 ({len(self._capture_history)}/20)")
        self.history_list_view.refresh()

    def _reopen_history_item(self, idx: int) -> None:
        if 0 <= idx < len(self._capture_history):
            entry = self._capture_history[idx]
            self._open_editor(self._decode_history_image(entry), entry["app"], add_to_history=False)

    def _copy_history_item(self, idx: int, toast_parent: QWidget | None = None, button: QPushButton | None = None) -> None:
        if 0 <= idx < len(self._capture_history):
            entry = self._capture_history[idx]
            QApplication.clipboard().setPixmap(pil_to_qpixmap(self._decode_history_image(entry)))
            target = toast_parent if (toast_parent is not None and shiboken6.isValid(toast_parent)) else self
            GlassToast(target, f"{entry['app']} をクリップボードにコピーしました")
            flash_copy_button(button, target)

    def _apply_dock_layout(self, dock: bool, restore_pos: bool) -> None:
        if hasattr(self, "_resize_helper"):
            self._resize_helper.set_enabled(not dock)
        if dock:
            self.stack.setCurrentIndex(1)
            self.setMinimumSize(390, 92)
            self.resize(410, 94)
        else:
            self.stack.setCurrentIndex(0)
            self.setMinimumSize(530, 440)
            geoms = self.config.get("window_geometries", {})
            saved = geoms.get("launcher") if isinstance(geoms, dict) else None
            if restore_pos and isinstance(saved, dict) and all(k in saved for k in ("x", "y", "w", "h")):
                target_h = 446 if not self.history_drawer.isVisible() else max(446, int(saved["h"]))
                cand = QRect(int(saved["x"]), int(saved["y"]), max(530, int(saved["w"])), target_h)
                if any(s.availableGeometry().intersects(cand) for s in QApplication.screens()):
                    self.setGeometry(cand)
                    return
            self.resize(540, 446)

    def _save_launcher_geometry(self) -> None:
        if self.btn_dock_mode.isChecked():
            return
        g = self.geometry()
        geoms = dict(self.config.get("window_geometries", {}) or {})
        geoms["launcher"] = {"x": g.x(), "y": g.y(), "w": g.width(), "h": g.height()}
        self.config.set("window_geometries", geoms, auto_save=True)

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
                self._open_editor(img, p.stem)
            except Exception as exc:
                QMessageBox.warning(self, "画像読込エラー", str(exc))

    def open_image_path(self, path_str: str) -> bool:
        """Open a single image file path directly in an EditorWindow (e.g. from Explorer context menu)."""
        p = Path(path_str)
        if not p.is_file():
            return False
        try:
            img = load_image_for_editor(p)
            self._open_editor(img, p.stem)
            return True
        except Exception as exc:
            QMessageBox.warning(self, "画像読込エラー", f"{p.name} を開けませんでした:\n{exc}")
            return False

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
                self._open_editor(img, p.stem)
            except Exception as exc:
                QMessageBox.warning(self, "画像読込エラー", f"{p.name} を開けませんでした:\n{exc}")

    def open_from_clipboard(self) -> None:
        img = read_clipboard_pil_image()
        if img is None:
            GlassToast(self, "クリップボードに画像がありません")
            return
        self._open_editor(img, "Clipboard")

    def _setup_tray(self) -> None:
        self.tray = QSystemTrayIcon(self.app_icon, self)
        menu = QMenu()

        act_show = QAction("ランチャーを表示", self)
        act_show.triggered.connect(self.show_and_raise)
        act_cap = QAction("通常キャプチャ (Ctrl+Shift+S)", self)
        act_cap.triggered.connect(lambda: self.trigger_capture("normal"))
        act_rep = QAction("前回範囲を再撮影 (Ctrl+Shift+R)", self)
        act_rep.triggered.connect(self.repeat_last_capture)
        act_scroll = QAction("スクロールキャプチャ (Ctrl+Shift+L)", self)
        act_scroll.triggered.connect(lambda: self.trigger_capture("scroll"))
        act_rec = QAction("短尺画面録画 (MP4 / WebP / GIF)", self)
        act_rec.triggered.connect(lambda: self.trigger_capture("record"))
        act_ocr = QAction("即OCR文字抽出 (Ctrl+Shift+O)", self)
        act_ocr.triggered.connect(lambda: self.trigger_capture("ocr"))
        act_qr = QAction("即QR読取 (Ctrl+Shift+Q)", self)
        act_qr.triggered.connect(lambda: self.trigger_capture("qr"))
        act_open_img = QAction("画像ファイルを開く... (Ctrl+O)", self)
        act_open_img.triggered.connect(self.open_image_file)
        self.act_replay_toggle = QAction("インスタントリプレイ待機を開始", self)
        self.act_replay_toggle.triggered.connect(self._toggle_replay_from_tray)
        self.act_replay_save = QAction("直近リプレイを保存 (Ctrl+Shift+F10)", self)
        self.act_replay_save.setEnabled(False)
        self.act_replay_save.triggered.connect(self.save_instant_replay)
        act_set = QAction("設定...", self)
        act_set.triggered.connect(self.open_settings)
        act_quit = QAction("終了", self)
        act_quit.triggered.connect(self.quit_app)

        for a in (act_show, act_cap, act_rep, act_scroll, act_rec, act_ocr, act_qr, act_open_img):
            menu.addAction(a)
        menu.addSeparator()
        menu.addAction(self.act_replay_toggle)
        menu.addAction(self.act_replay_save)
        menu.addSeparator()
        menu.addAction(act_set)
        menu.addAction(act_quit)

        self.tray.setContextMenu(menu)
        self.tray.activated.connect(self._on_tray_activated)
        # Keep system tray hidden until Instant Replay background standby is enabled

    def _on_tray_activated(self, reason) -> None:
        if reason in (QSystemTrayIcon.ActivationReason.Trigger, QSystemTrayIcon.ActivationReason.DoubleClick):
            self.show_and_raise()

    def _setup_hotkeys(self) -> None:
        self._hotkey_filter = create_global_hotkey_filter(
            {
                "capture": lambda: QTimer.singleShot(0, lambda: self.trigger_capture("normal", force_delay=0)),
                "repeat_last": lambda: QTimer.singleShot(0, self.repeat_last_capture),
                "scroll_capture": lambda: QTimer.singleShot(0, lambda: self.trigger_capture("scroll", force_delay=0)),
                "ocr_capture": lambda: QTimer.singleShot(0, lambda: self.trigger_capture("ocr", force_delay=0)),
                "qr_capture": lambda: QTimer.singleShot(0, lambda: self.trigger_capture("qr", force_delay=0)),
                "save_replay": lambda: QTimer.singleShot(0, self.save_instant_replay),
            }
        )
        QApplication.instance().installNativeEventFilter(self._hotkey_filter)
        self._register_hotkeys_with_feedback(show_toast=False)

    def _on_screens_changed(self, _screen=None) -> None:
        if not shiboken6.isValid(self):
            return
        self._sync_replay_quick_controls()

    def _teardown_hotkeys(self) -> None:
        app = QApplication.instance()
        if app is not None and getattr(self, "_screens_connected", False):
            self._screens_connected = False
            try:
                app.screenAdded.disconnect(self._on_screens_changed)
            except Exception:
                pass
            try:
                app.screenRemoved.disconnect(self._on_screens_changed)
            except Exception:
                pass
        hk = getattr(self, "_hotkey_filter", None)
        if hk is None:
            return
        hk.unregister_all()
        if app is not None:
            app.removeNativeEventFilter(hk)
        self._hotkey_filter = None

    def _register_hotkeys_with_feedback(self, show_toast: bool = False, toast_parent: QWidget | None = None) -> None:
        hks = self.config.get("hotkeys", {}) or {}
        res = self._hotkey_filter.register_all(hks)
        failed = [f"{k} ({hks.get(k, '')})" for k, ok in res.items() if not ok and hks.get(k)]
        if failed:
            msg = f"ホットキー競合（他アプリと重複）: {', '.join(failed)}"
            self.status_lbl.setText(msg)
            if show_toast:
                GlassToast(toast_parent or self, msg, duration_ms=3600)

    def show_and_raise(self) -> None:
        self.showNormal()
        self.raise_()
        self.activateWindow()

    def closeEvent(self, event) -> None:
        self._save_launcher_geometry()
        if self._replay_manager.is_running:
            if hasattr(self, "tray") and not self.tray.isVisible():
                self.tray.show()
            event.ignore()
            self.hide()
            if not self._tray_notified:
                self._tray_notified = True
                self.tray.showMessage(
                    APP_NAME,
                    "リプレイ待機中のためシステムトレイに常駐しています。トレイアイコンまたはホットキーから操作できます。",
                    QSystemTrayIcon.MessageIcon.Information,
                    2200,
                )
            return
        open_editors = [
            ed for ed in list(self._editors)
            if shiboken6.isValid(ed) and ed.isVisible()
        ]
        if open_editors:
            event.ignore()
            self.hide()
            return
        if self.quit_app():
            event.accept()
        else:
            event.ignore()

    def _set_tray_badge(self, color_hex: str | None) -> None:
        """Overlay a colored status dot on the tray icon (red=recording, blue=countdown, None=normal #21)."""
        if not hasattr(self, "tray"):
            return
        if not color_hex:
            if getattr(self, "_replay_manager", None) is not None and self._replay_manager.is_running:
                color_hex = "#22c55e"
            else:
                self.tray.setIcon(self.app_icon)
                return
        pm = self.app_icon.pixmap(64, 64)
        if pm.isNull():
            pm = QPixmap(64, 64)
            pm.fill(Qt.GlobalColor.transparent)
        p = QPainter(pm)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        p.setPen(QPen(QColor("#0f172a"), 4))
        p.setBrush(QColor(color_hex))
        p.drawEllipse(36, 36, 24, 24)
        p.end()
        self.tray.setIcon(QIcon(pm))

    def quit_app(self) -> bool:
        # Restore hidden editor and check for unsaved changes before exiting (#32)
        self._restore_hidden_editor()
        dirty_editors = [
            ed for ed in list(self._editors)
            if shiboken6.isValid(ed) and ed._dirty_since_export and ed.doc.is_modified
        ]
        if dirty_editors and self.config.get("confirm_unsaved_close", True):
            ans = QMessageBox.question(
                dirty_editors[0],
                "未保存の編集があります",
                f"未保存・未コピーの編集画面が {len(dirty_editors)} 件開いています。Snipex を終了しますか？",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            )
            if ans != QMessageBox.StandardButton.Yes:
                return False

        self._overlay_launch_timer.stop()
        if self._active_overlay is not None:
            self._active_overlay.cancel()
        self._cancel_countdown()
        if isinstance(self._scroll_runner.worker, _ScrollCaptureWorker):
            self._scroll_runner.worker.stop_event.set()
        if isinstance(self._rec_runner.worker, _RecordWorker):
            self._rec_runner.worker.stop_event.set()
        self._replay_health_timer.stop()
        self._replay_ui_timer.stop()
        self._replay_manager.stop()
        self._replay_save_runner.cleanup()
        self._scroll_runner.cleanup()
        self._rec_runner.cleanup()
        self._ocr_runner.cleanup()
        self._save_launcher_geometry()
        self._teardown_hotkeys()
        self.tray.hide()
        QApplication.quit()
        return True

    def nativeEvent(self, eventType, message):
        handled, res = handle_frameless_resize_native_event(self, eventType, message)
        if handled:
            return True, res
        return super().nativeEvent(eventType, message)

    def refresh_theme_icons(self) -> None:
        self.title_bar.refresh_icons()
        for btn, icon_name, size, fixed_col in self._themed_buttons:
            if shiboken6.isValid(btn):
                btn.setIcon(svg_icon(icon_name, fixed_col, size))
        for ed in list(self._editors):
            if shiboken6.isValid(ed):
                ed.refresh_theme_icons()

    def open_history_dialog(self, parent_widget: QWidget | None = None) -> None:
        owner = parent_widget if isinstance(parent_widget, QWidget) else self
        dlg = HistoryDialog(
            get_entries=lambda: self._capture_history,
            on_open=self._reopen_history_item,
            on_copy=self._copy_history_item,
            on_delete=self._delete_history_item,
            on_clear=self._clear_history,
            parent=owner,
        )
        dlg.exec()

    def open_settings(self, parent_widget: QWidget | None = None) -> None:
        owner = parent_widget if isinstance(parent_widget, QWidget) else self
        old_replay_cfg = (
            self.config.get("replay_monitor"),
            self.config.get("replay_duration_sec"),
            self.config.get("replay_fps"),
            self.config.get("replay_audio_enabled"),
            self.config.get("replay_audio_device"),
            self.config.get("replay_ffmpeg_path"),
        )
        dlg = SettingsDialog(self.config, owner)
        if dlg.exec() == QDialog.DialogCode.Accepted:
            toast_parent = owner if shiboken6.isValid(owner) else self
            self._register_hotkeys_with_feedback(show_toast=True, toast_parent=toast_parent)
            self._sync_record_format_combo()
            self._sync_replay_quick_controls()
            self._refresh_replay_labels()
            self.refresh_theme_icons()
            for ed in list(self._editors):
                if shiboken6.isValid(ed):
                    ed.reload_presets()
            new_replay_cfg = (
                self.config.get("replay_monitor"),
                self.config.get("replay_duration_sec"),
                self.config.get("replay_fps"),
                self.config.get("replay_audio_enabled"),
                self.config.get("replay_audio_device"),
                self.config.get("replay_ffmpeg_path"),
            )
            if self._replay_manager.is_running and new_replay_cfg != old_replay_cfg:
                self._restart_replay_buffer()
            if "競合" not in self.status_lbl.text():
                self.status_lbl.setText("設定を保存しました。")
                GlassToast(toast_parent, "設定を保存しました")

    def trigger_capture(self, mode: str = "normal", force_delay: int | None = None) -> None:
        # Guard against duplicate overlay spawns on rapid hotkey presses (#27)
        self._overlay_launch_timer.stop()
        if self._active_overlay is not None:
            self._active_overlay.cancel()
        self._cancel_countdown()
        delay = self.delay_combo.currentData() if force_delay is None else force_delay
        delay_sec = max(0, int(delay or 0))
        # Always give a 3-second countdown before short screen recording starts
        if mode == "record" and delay_sec < 3:
            delay_sec = 3
        self._pending_mode = mode
        self._pending_delay = delay_sec
        self._pending_region = None
        self.hide()
        self._overlay_launch_timer.start(140)

    def _cancel_countdown(self) -> None:
        if self._countdown_timer is not None:
            self._countdown_timer.stop()
            self._countdown_timer.deleteLater()
            self._countdown_timer = None
        if self._countdown_banner is not None:
            self._countdown_banner.hide()
            self._countdown_banner.deleteLater()
            self._countdown_banner = None
        if self._capture_frame_guide is not None:
            self._capture_frame_guide.hide()
            self._capture_frame_guide.deleteLater()
            self._capture_frame_guide = None
        self._pending_region = None
        self._countdown_left = 0
        self._set_tray_badge(None)

    def _start_countdown(self, seconds: int, region: Rect) -> None:
        self._cancel_countdown()
        self._countdown_left = seconds
        self._pending_region = region
        self._capture_frame_guide = _CaptureFrameGuide(region)
        self._capture_frame_guide.show_over_region()
        self._countdown_banner = _CountdownBanner(self._on_countdown_cancelled)
        action_lbl = "録画開始" if self._pending_mode == "record" else "撮影"
        self._countdown_banner.set_seconds(seconds, action_lbl)
        scr = QApplication.primaryScreen().availableGeometry()
        candidates = [
            (scr.right() - 316, scr.top() + 24),
            (scr.left() + 24, scr.top() + 24),
            (scr.right() - 316, scr.bottom() - 84),
            (scr.left() + 24, scr.bottom() - 84),
        ]
        chosen = candidates[0]
        for bx, by in candidates:
            if not (bx < region.right and bx + 296 > region.x and by < region.bottom and by + 58 > region.y):
                chosen = (bx, by)
                break
        self._countdown_banner.move(*chosen)
        self._countdown_banner.show()

        self._countdown_timer = QTimer(self)
        self._countdown_timer.setInterval(1000)
        self._countdown_timer.timeout.connect(self._tick_countdown)
        self._countdown_timer.start()
        self._set_tray_badge("#38bdf8")

    def _restore_hidden_editor(self) -> None:
        ed = self._hidden_editor_for_capture
        self._hidden_editor_for_capture = None
        if ed is not None and shiboken6.isValid(ed):
            ed.show()
            ed.raise_()

    def _on_countdown_cancelled(self) -> None:
        self._cancel_countdown()
        self._restore_hidden_editor()
        self.status_lbl.setText("遅延撮影を中止しました。")

    def _tick_countdown(self) -> None:
        self._countdown_left -= 1
        if self._countdown_left <= 0:
            region = self._pending_region
            self._cancel_countdown()
            if region is not None:
                QTimer.singleShot(100, lambda r=region: self._exec_delayed_capture(r))
        elif self._countdown_banner:
            action_lbl = "録画開始" if self._pending_mode == "record" else "撮影"
            self._countdown_banner.set_seconds(self._countdown_left, action_lbl)

    def _flash_shutter(self, region: Rect) -> None:
        flash = _ShutterFlashOverlay(region)
        flash.flash()

    def _exec_delayed_capture(self, region: Rect) -> None:
        app_name = detect_target_app_name(region)
        mode = self._pending_mode
        if mode == "scroll":
            self._start_scroll_capture(region, app_name)
            return
        if mode == "record":
            self._start_screen_record(region, app_name)
            return
        try:
            img = capture_region(region)
        except Exception as exc:
            self._restore_hidden_editor()
            QMessageBox.warning(self, "遅延撮影エラー", str(exc))
            return
        self._flash_shutter(region)
        self._handle_captured_image(img, app_name, mode)

    def _launch_overlay(self) -> None:
        try:
            vcap = capture_virtual_screen()
        except Exception as exc:
            self._restore_hidden_editor()
            if not self._editors:
                self.show_and_raise()
            QMessageBox.warning(self, "キャプチャ開始エラー", f"画面の取得に失敗しました:\n{exc}")
            return

        try:
            uia_snap = collect_ui_elements()
        except Exception:
            uia_snap = None

        hints = {
            "normal": "ドラッグで選択 / クリックでUI吸着 / F:画面全体 / W:ウィンドウ / Tab・ホイールで階層切替 / Cで色コピー / Escで中止",
            "scroll": "スクロール撮影したい領域をドラッグ（またはクリックでUI吸着）してください",
            "record": "短尺録画（MP4 / WebP / GIF）する領域を選択してください（選択後に3秒カウントダウンして開始）",
            "ocr": "文字起こし・表抽出したい範囲を囲んでください (F:画面全体 / W:ウィンドウ)",
            "qr": "読み取りたいQRコードを囲んでください (F:画面全体 / W:ウィンドウ)",
        }
        hint = hints.get(self._pending_mode, hints["normal"])
        if self._pending_delay > 0:
            act_txt = "自動録画を開始" if self._pending_mode == "record" else "自動撮影"
            hint = f"撮影範囲を選択してください — 選択後に {self._pending_delay} 秒カウントダウンして{act_txt}します"

        session = CaptureOverlaySession(
            vcap=vcap,
            uia_snapshot=uia_snap,
            mode_hint=hint,
            return_region_only=(self._pending_mode in ("scroll", "record") or self._pending_delay > 0),
        )
        session.captured.connect(self._on_overlay_captured)
        session.cancelled.connect(self._on_overlay_cancelled)
        self._active_overlay = session
        session.start()
        if not session.windows:
            self._active_overlay = None
            self._restore_hidden_editor()
            self.show_and_raise()
            QMessageBox.warning(self, "キャプチャ開始エラー", "キャプチャ対象のモニターを検出できませんでした。")

    def _on_overlay_cancelled(self) -> None:
        self._active_overlay = None
        self._pending_delay = 0
        self._pending_region = None
        had_hidden_editor = self._hidden_editor_for_capture is not None
        self._restore_hidden_editor()
        self.status_lbl.setText("キャプチャをキャンセルしました。")
        if not had_hidden_editor and not self._replay_manager.is_running:
            self.show_and_raise()

    def _on_overlay_captured(self, img: Image.Image | None, region: Rect) -> None:
        self._active_overlay = None
        self.config.set("last_region", region.to_dict())

        delay = self._pending_delay
        self._pending_delay = 0
        if delay > 0:
            self._start_countdown(delay, region)
            return

        app_name = detect_target_app_name(region)
        mode = self._pending_mode
        if mode == "scroll":
            self._start_scroll_capture(region, app_name)
            return
        if mode == "record":
            self._start_screen_record(region, app_name)
            return

        if img is None:
            return
        self._flash_shutter(region)
        self._handle_captured_image(img, app_name, mode)

    def _handle_captured_image(self, img: Image.Image, app_name: str, mode: str) -> None:
        if mode == "ocr":
            self._start_async_quick_ocr(img)
            return

        if mode == "qr":
            self._restore_hidden_editor()
            results = decode_qr_codes(img)
            if not results:
                QMessageBox.information(self, "QRコード読取", "QRコードが見つかりませんでした。")
                return
            first = results[0]
            QApplication.clipboard().setText(first.data)
            if first.is_url:
                ans = QMessageBox.question(
                    self,
                    "QRコード検出（コピー済み）",
                    f"URLを検出しました:\n{first.data}\n\nブラウザで開きますか？",
                    QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                )
                if ans == QMessageBox.StandardButton.Yes:
                    webbrowser.open(first.data)
            else:
                QMessageBox.information(self, "QRコード検出（コピー済み）", first.data)
            return

        self._open_editor(img, app_name)

    def _start_async_quick_ocr(self, img: Image.Image) -> None:
        if self._ocr_runner.is_running:
            return
        lang_val = str(self.config.get("ocr_language", "auto"))
        lang_tag = None if lang_val == "auto" else lang_val

        worker = _OcrWorker(img, lang_tag=lang_tag, task_kind="quick")
        BackgroundTaskRunner.connect_queued(worker.finished, self._on_quick_ocr_finished)
        self._ocr_runner.start(worker)

    def _on_quick_ocr_finished(self, res, _task_kind: str) -> None:
        self._ocr_runner.cleanup()

        self._restore_hidden_editor()
        if res.error:
            QMessageBox.warning(self, "OCRエラー", res.error)
            return
        if not res.full_text.strip():
            QMessageBox.information(self, "OCR", "テキストが検出されませんでした。")
            return
        QApplication.clipboard().setText(res.full_text)
        dlg = OcrResultDialog(res, self, api_key=str(self.config.get("gemini_api_key", "")))
        dlg.exec()

    def repeat_last_capture(self) -> None:
        raw = self.config.get("last_region")
        if not raw:
            self._restore_hidden_editor()
            QMessageBox.information(
                self,
                "前回範囲の再撮影",
                "まだ前回の撮影範囲が記録されていません。先に通常キャプチャを実行してください。",
            )
            return
        region = Rect.from_dict(raw)
        if self.isVisible():
            self.hide()
        QTimer.singleShot(120, lambda: self._exec_repeat_capture(region))

    def _exec_repeat_capture(self, region: Rect) -> None:
        try:
            img = capture_region(region)
            app_name = detect_target_app_name(region)
            self._flash_shutter(region)
            self._open_editor(img, app_name)
        except Exception as exc:
            self._restore_hidden_editor()
            QMessageBox.warning(self, "再撮影エラー", str(exc))

    def _start_scroll_capture(self, region: Rect, app_name: str) -> None:
        if self._scroll_runner.is_running:
            return

        worker = _ScrollCaptureWorker(
            region=region,
            app_name=app_name,
            max_pages=int(self.config.get("scroll_max_pages", 25)),
            delay_ms=int(self.config.get("scroll_delay_ms", 280)),
            wheel_clicks=int(self.config.get("scroll_wheel_clicks", -5)),
            auto_focus=bool(self.config.get("scroll_auto_focus", True)),
        )

        self._scroll_dialog = _ScrollProgressDialog(worker.stop_event.set, show_preview=True)
        scr = QApplication.primaryScreen().availableGeometry()
        self._scroll_dialog.move(scr.right() - 320, scr.top() + 24)
        self._scroll_dialog.show()

        BackgroundTaskRunner.connect_queued(worker.progress, self._scroll_dialog.update_progress)
        BackgroundTaskRunner.connect_queued(worker.preview, self._scroll_dialog.update_preview)
        BackgroundTaskRunner.connect_queued(worker.finished, self._on_scroll_finished)
        self._scroll_runner.start(worker)

    def _on_scroll_finished(self, img: Image.Image | None, err: str, app_name: str) -> None:
        if self._scroll_dialog is not None:
            dlg = self._scroll_dialog
            self._scroll_dialog = None
            dlg.hide()
            dlg.deleteLater()

        self._scroll_runner.cleanup()

        if err:
            self._restore_hidden_editor()
            QMessageBox.warning(self, "スクロール撮影エラー", err)
            return
        if img is not None:
            self._open_editor(img, app_name)
        else:
            self._restore_hidden_editor()

    def _start_screen_record(self, region: Rect, app_name: str) -> None:
        if self._rec_runner.is_running:
            return

        self._rec_guide = _CaptureFrameGuide(region, color="#f87171", pulse=True)
        self._rec_guide.show_over_region()
        self._set_tray_badge("#ef4444")

        rec_fmt = str(self.config.get("record_format", "webp") or "webp").lower()
        worker = _RecordWorker(
            region=region,
            app_name=app_name,
            save_dir=str(self.config.get("save_dir")),
            pattern=str(self.config.get("filename_pattern", "{date}_{time}_{app}")),
            max_duration_sec=float(self.config.get("record_duration_sec", 8)),
            fps=int(self.config.get("record_fps", 10)),
            fmt=rec_fmt,
            subfolder_mode=str(self.config.get("subfolder_mode", "none")),
            ffmpeg_path=str(self.config.get("replay_ffmpeg_path", "")),
        )

        self._rec_dialog = _ScrollProgressDialog(
            worker.stop_event.set,
            title=f"短尺録画中 ({rec_fmt.upper()})",
            stop_label="録画を停止して保存",
        )
        scr = QApplication.primaryScreen().availableGeometry()
        self._rec_dialog.move(scr.right() - 320, scr.top() + 24)
        self._rec_dialog.show()

        BackgroundTaskRunner.connect_queued(worker.progress, self._rec_dialog.update_record_progress)
        BackgroundTaskRunner.connect_queued(worker.encoding, self._rec_dialog.set_encoding_state)
        BackgroundTaskRunner.connect_queued(worker.finished, self._on_record_finished)
        self._rec_runner.start(worker)

    def _on_record_finished(self, saved_path: str, err: str) -> None:
        if self._rec_guide is not None:
            g = self._rec_guide
            self._rec_guide = None
            g.hide()
            g.deleteLater()
        if self._rec_dialog is not None:
            d = self._rec_dialog
            self._rec_dialog = None
            d.hide()
            d.deleteLater()
        self._rec_runner.cleanup(wait_ms=5000)

        self._set_tray_badge(None)
        self._restore_hidden_editor()
        if err:
            QMessageBox.warning(self, "録画エラー", err)
            return
        if saved_path:
            copy_file_to_clipboard(saved_path, include_text_path=True)
            dlg = _RecordDoneDialog(
                Path(saved_path),
                None,
                ffmpeg_path=str(self.config.get("replay_ffmpeg_path", "")),
                on_open_in_editor=self._open_editor,
            )
            dlg.setWindowFlags(dlg.windowFlags() | Qt.WindowType.WindowStaysOnTopHint)
            dlg.raise_()
            dlg.activateWindow()
            dlg.exec()

    def _sync_record_format_combo(self) -> None:
        if not hasattr(self, "record_fmt_combo"):
            return
        self.record_fmt_combo.blockSignals(True)
        cur_fmt = str(self.config.get("record_format", "webp") or "webp").lower()
        idx = self.record_fmt_combo.findData(cur_fmt)
        self.record_fmt_combo.setCurrentIndex(idx if idx >= 0 else 0)
        self.record_fmt_combo.blockSignals(False)

    def _on_record_fmt_changed(self) -> None:
        if not hasattr(self, "record_fmt_combo"):
            return
        fmt = str(self.record_fmt_combo.currentData() or "webp").lower()
        if fmt != str(self.config.get("record_format", "webp")).lower():
            self.config.set("record_format", fmt, auto_save=True)

    def _sync_replay_quick_controls(self) -> None:
        if hasattr(self, "replay_monitor_combo"):
            self.replay_monitor_combo.blockSignals(True)
            self.replay_monitor_combo.clear()
            for info in list_replay_monitors():
                self.replay_monitor_combo.addItem(str(info["label"]), str(info["id"]))
            saved_mon = str(self.config.get("replay_monitor", "all") or "all")
            idx = self.replay_monitor_combo.findData(saved_mon)
            self.replay_monitor_combo.setCurrentIndex(idx if idx >= 0 else 0)
            self.replay_monitor_combo.blockSignals(False)

        if hasattr(self, "replay_dur_combo"):
            self.replay_dur_combo.blockSignals(True)
            self.replay_dur_combo.clear()
            presets = [30, 60, 120, 180, 300, 600, 900, 1200, 1800]
            saved_dur = max(30, min(1800, int(self.config.get("replay_duration_sec", 300))))
            if saved_dur not in presets:
                presets.append(saved_dur)
                presets.sort()
            for sec in presets:
                self.replay_dur_combo.addItem(format_replay_duration(sec), sec)
            didx = self.replay_dur_combo.findData(saved_dur)
            self.replay_dur_combo.setCurrentIndex(didx if didx >= 0 else 0)
            self.replay_dur_combo.blockSignals(False)

    def _on_replay_quick_changed(self) -> None:
        mon = str(self.replay_monitor_combo.currentData() or "all") if hasattr(self, "replay_monitor_combo") else "all"
        dur = int(self.replay_dur_combo.currentData() or 300) if hasattr(self, "replay_dur_combo") else 300
        old_mon = str(self.config.get("replay_monitor", "all") or "all")
        old_dur = int(self.config.get("replay_duration_sec", 300))
        if mon == old_mon and dur == old_dur:
            return
        self.config.set("replay_monitor", mon, auto_save=False)
        self.config.set("replay_duration_sec", dur, auto_save=True)
        self._refresh_replay_labels()
        if self._replay_manager.is_running:
            self._restart_replay_buffer()

    def _refresh_replay_labels(self) -> None:
        dur_lbl = format_replay_duration(max(30, int(self.config.get("replay_duration_sec", 300))))
        hk = str((self.config.get("hotkeys", {}) or {}).get("save_replay", "Ctrl+Shift+F10"))
        if hasattr(self, "btn_replay_save"):
            self.btn_replay_save.setText(f"直近{dur_lbl}を保存\n({hk})")
        if hasattr(self, "act_replay_save"):
            self.act_replay_save.setText(f"直近{dur_lbl}リプレイを保存 ({hk})")

    def _toggle_replay_from_tray(self) -> None:
        if hasattr(self, "replay_progress_bar"):
            pct = min(100, int(round(el * 100.0 / tot)))
            self.replay_progress_bar.setValue(pct)
            chunk_col = "#22c55e" if self._replay_pulse_on else "#16a34a"
            self.replay_progress_bar.setStyleSheet(
                "QProgressBar { background-color: rgba(148, 163, 184, 38); border: none; border-radius: 2px; }"
                f"QProgressBar::chunk {{ background-color: {chunk_col}; border-radius: 2px; }}"
            )
            self.replay_progress_bar.setVisible(True)
        if hasattr(self, "btn_replay_toggle"):
            self.btn_replay_toggle.setChecked(not self._replay_manager.is_running)
        self.toggle_replay_buffer()

    def _show_ffmpeg_guide(self) -> None:
        box = QMessageBox(self)
        box.setWindowTitle("FFmpeg が見つかりません")
        box.setIcon(QMessageBox.Icon.Information)
        box.setText(
            "インスタントリプレイ（5分〜30分の遡り録画）には外部 FFmpeg が必要です。\n\n"
            "PowerShell で以下を実行してインストールするか、設定画面で ffmpeg.exe のパスを指定してください:\n\n"
            "winget install Gyan.FFmpeg"
        )
        btn_copy = box.addButton("コマンドをコピー", QMessageBox.ButtonRole.ActionRole)
        btn_settings = box.addButton("設定を開く", QMessageBox.ButtonRole.ActionRole)
        box.addButton("閉じる", QMessageBox.ButtonRole.RejectRole)
        box.exec()
        clicked = box.clickedButton()
        if clicked == btn_copy:
            QApplication.clipboard().setText("winget install Gyan.FFmpeg")
            GlassToast(self, "インストールコマンドをコピーしました")
        elif clicked == btn_settings:
            self.open_settings()

    def _restart_replay_buffer(self) -> None:
        self._replay_health_timer.stop()
        self._replay_ui_timer.stop()
        self._replay_manager.stop()
        ok, msg = self._replay_manager.start(
            duration_sec=int(self.config.get("replay_duration_sec", 300)),
            fps=int(self.config.get("replay_fps", 30)),
            audio_enabled=bool(self.config.get("replay_audio_enabled", True)),
            audio_device=str(self.config.get("replay_audio_device", "auto")),
            ffmpeg_path=str(self.config.get("replay_ffmpeg_path", "")),
            monitor_id=str(self.config.get("replay_monitor", "all") or "all"),
        )
        if ok:
            self._replay_health_timer.start()
            self._replay_ui_timer.start()
            self._tick_replay_ui()
            if hasattr(self, "tray"):
                self.tray.show()
            self._set_tray_badge("#22c55e")
            self.status_lbl.setText(f"リプレイ設定を反映して再起動: {msg}")
        else:
            self._set_replay_ui_stopped("リプレイ再起動失敗（停止しました）")

    def _set_replay_ui_stopped(self, status_msg: str) -> None:
        self._replay_health_timer.stop()
        self._replay_ui_timer.stop()
        if hasattr(self, "replay_progress_bar"):
            pct = min(100, int(round(el * 100.0 / tot)))
            self.replay_progress_bar.setValue(pct)
            chunk_col = "#22c55e" if self._replay_pulse_on else "#16a34a"
            self.replay_progress_bar.setStyleSheet(
                "QProgressBar { background-color: rgba(148, 163, 184, 38); border: none; border-radius: 2px; }"
                f"QProgressBar::chunk {{ background-color: {chunk_col}; border-radius: 2px; }}"
            )
            self.replay_progress_bar.setVisible(True)
        if hasattr(self, "btn_replay_toggle"):
            self.btn_replay_toggle.blockSignals(True)
            self.btn_replay_toggle.setChecked(False)
            self.btn_replay_toggle.setText("リプレイ待機: OFF")
            self.btn_replay_toggle.setIcon(svg_icon("record", "#22c55e", 17))
            self.btn_replay_toggle.setToolTip("ShadowPlay 風の常時リングバッファ録画を開始/停止します")
            self.btn_replay_toggle.blockSignals(False)
        if hasattr(self, "btn_replay_save"):
            self.btn_replay_save.setEnabled(False)
        if hasattr(self, "btn_replay_save_quick"):
            self.btn_replay_save_quick.setEnabled(False)
        if hasattr(self, "replay_progress_bar"):
            self.replay_progress_bar.setValue(0)
            self.replay_progress_bar.setVisible(False)
        if hasattr(self, "act_replay_toggle"):
            self.act_replay_toggle.setText("インスタントリプレイ待機を開始")
        if hasattr(self, "act_replay_save"):
            self.act_replay_save.setEnabled(False)
        self._set_tray_badge(None)
        if hasattr(self, "tray"):
            self.tray.hide()
        self.status_lbl.setText(status_msg)
        if not self.isVisible():
            has_visible_editor = any(shiboken6.isValid(ed) and ed.isVisible() for ed in self._editors)
            if not has_visible_editor:
                self.show_and_raise()

    def _tick_replay_ui(self) -> None:
        """Update elapsed buffer duration (#3), temp disk usage (#8), and gently pulse green dot (#24)."""
        if not self._replay_manager.is_running:
            return
        el = self._replay_manager.elapsed_seconds
        tot = max(1, self._replay_manager.target_duration_sec)
        el_str = f"{el // 60:02d}:{el % 60:02d}"
        tot_str = f"{tot // 60:02d}:{tot % 60:02d}"
        disk_mb = self._replay_manager.disk_usage_bytes / (1024 * 1024)
        self._replay_pulse_on = not self._replay_pulse_on
        dot_col = "#22c55e" if self._replay_pulse_on else "#15803d"
        if hasattr(self, "replay_progress_bar"):
            pct = min(100, int(round(el * 100.0 / tot)))
            self.replay_progress_bar.setValue(pct)
            chunk_col = "#22c55e" if self._replay_pulse_on else "#16a34a"
            self.replay_progress_bar.setStyleSheet(
                "QProgressBar { background-color: rgba(148, 163, 184, 38); border: none; border-radius: 2px; }"
                f"QProgressBar::chunk {{ background-color: {chunk_col}; border-radius: 2px; }}"
            )
            self.replay_progress_bar.setVisible(True)
        if hasattr(self, "btn_replay_toggle"):
            self.btn_replay_toggle.setText(f"リプレイ待機: ON ({el_str} / {tot_str})")
            self.btn_replay_toggle.setIcon(svg_icon("record", dot_col, 17))
            self.btn_replay_toggle.setToolTip(
                f"リプレイ待機中 ({el_str} / {tot_str})\n"
                f"録画画面: {self._replay_manager.active_monitor_label}\n"
                f"一時領域使用量: {disk_mb:.1f} MB\n"
                f"エンコーダ: {self._replay_manager.active_encoder or 'auto'} / 音声: {self._replay_manager.active_audio_label}"
            )
        if hasattr(self, "status_lbl"):
            self.status_lbl.setText(
                f"リプレイ待機中: {el_str}/{tot_str} · {self._replay_manager.active_monitor_label} · {disk_mb:.1f} MB"
            )

    def _check_replay_health(self) -> None:
        """Detect unexpected ffmpeg exit (e.g. after sleep/display change) and auto-recover (#33)."""
        if self._replay_manager.is_running:
            return
        self._replay_health_timer.stop()
        ok, msg = self._replay_manager.start(
            duration_sec=int(self.config.get("replay_duration_sec", 300)),
            fps=int(self.config.get("replay_fps", 30)),
            audio_enabled=bool(self.config.get("replay_audio_enabled", True)),
            audio_device=str(self.config.get("replay_audio_device", "auto")),
            ffmpeg_path=str(self.config.get("replay_ffmpeg_path", "")),
            monitor_id=str(self.config.get("replay_monitor", "all") or "all"),
        )
        if ok:
            self._replay_health_timer.start()
            if hasattr(self, "tray"):
                self.tray.show()
            self._set_tray_badge("#22c55e")
            self.status_lbl.setText("リプレイ待機を自動復旧しました")
        else:
            self._set_replay_ui_stopped("リプレイ待機が予期せず停止しました")
            self.tray.showMessage(
                APP_NAME,
                "インスタントリプレイ待機が停止しました。必要に応じて再度 ON にしてください。",
                QSystemTrayIcon.MessageIcon.Warning,
                3000,
            )

    def toggle_replay_buffer(self) -> None:
        want_on = self.btn_replay_toggle.isChecked()
        if not want_on:
            self._replay_manager.stop()
            self._set_replay_ui_stopped("インスタントリプレイ待機を停止しました")
            GlassToast(self, "インスタントリプレイ待機を停止しました")
            return

        ok, msg = self._replay_manager.start(
            duration_sec=int(self.config.get("replay_duration_sec", 300)),
            fps=int(self.config.get("replay_fps", 30)),
            audio_enabled=bool(self.config.get("replay_audio_enabled", True)),
            audio_device=str(self.config.get("replay_audio_device", "auto")),
            ffmpeg_path=str(self.config.get("replay_ffmpeg_path", "")),
            monitor_id=str(self.config.get("replay_monitor", "all") or "all"),
        )
        if not ok:
            self.btn_replay_toggle.blockSignals(True)
            self.btn_replay_toggle.setChecked(False)
            self.btn_replay_toggle.blockSignals(False)
            if msg == "FFMPEG_NOT_FOUND":
                self._show_ffmpeg_guide()
            else:
                QMessageBox.warning(self, "リプレイ開始エラー", msg)
            return

        dur_lbl = format_replay_duration(max(30, int(self.config.get("replay_duration_sec", 300))))
        self.btn_replay_toggle.setText(f"リプレイ待機: ON ({dur_lbl})")
        self.btn_replay_save.setEnabled(True)
        if hasattr(self, "btn_replay_save_quick"):
            self.btn_replay_save_quick.setEnabled(True)
        if hasattr(self, "replay_progress_bar"):
            self.replay_progress_bar.setValue(0)
            self.replay_progress_bar.setVisible(True)
        if hasattr(self, "act_replay_toggle"):
            self.act_replay_toggle.setText("インスタントリプレイ待機を停止")
        if hasattr(self, "act_replay_save"):
            self.act_replay_save.setEnabled(True)
        if hasattr(self, "tray"):
            self.tray.show()
        self._set_tray_badge("#22c55e")
        self._replay_health_timer.start()
        self._replay_ui_timer.start()
        self._tick_replay_ui()
        self.status_lbl.setText(msg)
        GlassToast(self, msg, duration_ms=3200)

    def _open_replay_quick_save_menu(self) -> None:
        if not self._replay_manager.is_running:
            return
        tot = max(30, self._replay_manager.target_duration_sec)
        menu = QMenu(self)
        added_any = False
        for sec in (30, 60, 120, 180, 300):
            if sec < tot:
                act = menu.addAction(f"直近 {format_replay_duration(sec)} だけ切り出し保存")
                act.triggered.connect(lambda _c=False, s=sec: self.save_instant_replay(override_duration_sec=s))
                added_any = True
        if added_any:
            menu.addSeparator()
        act_full = menu.addAction(f"全 {format_replay_duration(tot)} を保存")
        act_full.triggered.connect(lambda: self.save_instant_replay())
        anchor = getattr(self, "btn_replay_save_quick", self.btn_replay_save)
        menu.exec(anchor.mapToGlobal(QPoint(0, anchor.height() + 2)))

    def save_instant_replay(self, override_duration_sec: int | None = None) -> None:
        if not self._replay_manager.is_running:
            GlassToast(self, "先に「リプレイ待機」を ON にしてください")
            return
        if self._replay_save_runner.is_running:
            return
        self.btn_replay_save.setEnabled(False)
        if hasattr(self, "btn_replay_save_quick"):
            self.btn_replay_save_quick.setEnabled(False)
        dur_msg = (
            f"直近{format_replay_duration(override_duration_sec)}"
            if override_duration_sec
            else "直近リプレイ"
        )
        self.status_lbl.setText(f"{dur_msg}を無劣化結合して保存中...")
        fg_title, fg_proc = get_foreground_window_info()
        raw_app = (fg_proc or fg_title or "").strip()
        if raw_app.lower().endswith(".exe"):
            raw_app = raw_app[:-4]
        app_tag = f"{raw_app}_Replay" if raw_app and raw_app.lower() != "snipex" else "Replay"
        worker = _ReplaySaveWorker(
            manager=self._replay_manager,
            save_dir=str(self.config.get("save_dir")),
            pattern=str(self.config.get("filename_pattern", "{date}_{time}_{app}")),
            subfolder_mode=str(self.config.get("subfolder_mode", "none")),
            app_name=app_tag,
            override_duration_sec=override_duration_sec,
        )
        BackgroundTaskRunner.connect_queued(worker.finished, self._on_replay_saved)
        self._replay_save_runner.start(worker)

    def _on_replay_saved(self, saved_path: str, err: str) -> None:
        self._replay_save_runner.cleanup()
        if hasattr(self, "btn_replay_save"):
            self.btn_replay_save.setEnabled(self._replay_manager.is_running)
        if hasattr(self, "btn_replay_save_quick"):
            self.btn_replay_save_quick.setEnabled(self._replay_manager.is_running)
        if err:
            self.status_lbl.setText("リプレイ保存エラー")
            QMessageBox.warning(self, "リプレイ保存エラー", err)
            return
        if saved_path:
            copy_file_to_clipboard(saved_path, include_text_path=True)
            name = Path(saved_path).name
            self.status_lbl.setText(f"リプレイ保存完了: {name}")
            if self.isVisible():
                GlassToast(self, f"リプレイを保存しました: {name}")
            else:
                self.tray.showMessage(
                    APP_NAME,
                    f"インスタントリプレイを保存しました（クリップボードへコピー済み）:\n{name}",
                    QSystemTrayIcon.MessageIcon.Information,
                    3000,
                )
            dlg = _RecordDoneDialog(
                Path(saved_path),
                None,
                allow_convert=False,
                ffmpeg_path=str(self.config.get("replay_ffmpeg_path", "")),
                on_open_in_editor=self._open_editor,
            )
            dlg.setWindowFlags(dlg.windowFlags() | Qt.WindowType.WindowStaysOnTopHint)
            dlg.raise_()
            dlg.activateWindow()
            dlg.exec()

    def _trigger_from_editor(self, action: str, source_editor: EditorWindow | None = None) -> None:
        if source_editor is not None and shiboken6.isValid(source_editor) and source_editor.isVisible():
            self._hidden_editor_for_capture = source_editor
            source_editor.hide()
        if action == "repeat":
            self.repeat_last_capture()
        elif action == "delay3":
            self.trigger_capture("normal", force_delay=3)
        elif action == "scroll":
            self.trigger_capture("scroll", force_delay=0)
        elif action == "record":
            self.trigger_capture("record", force_delay=0)
        else:
            self.trigger_capture("normal", force_delay=0)

    def _open_editor(self, img: Image.Image, app_name: str, add_to_history: bool = True) -> None:
        self._restore_hidden_editor()
        if add_to_history:
            self._record_history(img, app_name)
        ed = EditorWindow(
            img,
            self.config,
            app_name=app_name,
            on_new_capture=self._trigger_from_editor,
            on_open_settings=self.open_settings,
            on_open_history=self.open_history_dialog,
        )
        ed.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose, True)
        self._editors.append(ed)
        ed.destroyed.connect(lambda _obj=None, w=ed: self._remove_editor(w))
        ed.show()
        ed.raise_()
        ed.activateWindow()

    def _remove_editor(self, ed: EditorWindow) -> None:
        try:
            self._editors.remove(ed)
        except ValueError:
            pass
        if (
            shiboken6.isValid(self)
            and not self.isVisible()
            and not self._replay_manager.is_running
        ):
            remaining = [
                w for w in list(self._editors)
                if shiboken6.isValid(w) and w.isVisible()
            ]
            if not remaining:
                QTimer.singleShot(0, self.quit_app)
