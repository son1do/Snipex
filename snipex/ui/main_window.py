from __future__ import annotations

import threading
import webbrowser

from PIL import Image
from PySide6.QtCore import QObject, QRectF, QSize, Qt, QThread, QTimer, Signal
from PySide6.QtGui import QAction, QColor, QIcon, QPainter, QPen, QPixmap
from PySide6.QtWidgets import (
    QApplication,
    QComboBox,
    QDialog,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QMainWindow,
    QMenu,
    QMessageBox,
    QPushButton,
    QSystemTrayIcon,
    QVBoxLayout,
    QWidget,
)

from .. import APP_NAME, APP_VERSION
from ..capture_engine import capture_region, capture_virtual_screen, detect_target_app_name
from ..config import ConfigManager
from ..ocr_engine import run_ocr
from ..qr_decoder import decode_qr_codes
from ..scroll_capture import run_scroll_capture
from ..uia_snap import collect_ui_elements
from ..win32_utils import Rect, create_global_hotkey_filter
from .editor import EditorWindow, OcrResultDialog
from .icons import svg_icon
from .overlay import CaptureOverlaySession
from .settings_dialog import SettingsDialog
from .theme import enable_clear_window


def create_app_icon() -> QIcon:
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


class _ScrollCaptureWorker(QObject):
    progress = Signal(int, int)
    finished = Signal(object, str, str)  # (PIL.Image | None, str error, str app_name)

    def __init__(
        self,
        region: Rect,
        app_name: str,
        max_pages: int,
        delay_ms: int,
        wheel_clicks: int,
    ) -> None:
        super().__init__()
        self.region = region
        self.app_name = app_name
        self.max_pages = max_pages
        self.delay_ms = delay_ms
        self.wheel_clicks = wheel_clicks
        self.stop_event = threading.Event()

    def run(self) -> None:
        try:
            img = run_scroll_capture(
                self.region,
                max_pages=self.max_pages,
                delay_ms=self.delay_ms,
                wheel_clicks=self.wheel_clicks,
                stop_event=self.stop_event,
                progress_cb=lambda cur, tot: self.progress.emit(cur, tot),
            )
            self.finished.emit(img, "", self.app_name)
        except Exception as exc:
            self.finished.emit(None, str(exc), self.app_name)


class _ScrollProgressDialog(QDialog):
    def __init__(self, stop_cb, parent: QWidget | None = None) -> None:
        super().__init__(
            parent,
            Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Tool
            | Qt.WindowType.WindowDoesNotAcceptFocus,
        )
        self._stop_cb = stop_cb
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        self.setWindowTitle("スクロール撮影中...")
        self.setFixedSize(290, 105)
        lay = QVBoxLayout(self)
        self.lbl = QLabel("自動スクロール撮影を実行中... (1ページ目)")
        lay.addWidget(self.lbl)
        btn_stop = QPushButton("ここで終了して結合する")
        btn_stop.setObjectName("dangerBtn")
        btn_stop.clicked.connect(stop_cb)
        lay.addWidget(btn_stop)
        enable_clear_window(self, mode="acrylic")

    def update_progress(self, cur: int, tot: int) -> None:
        self.lbl.setText(f"自動スクロール撮影中... ({cur} / {tot} ページ)")

    def closeEvent(self, event) -> None:
        self._stop_cb()
        super().closeEvent(event)


class _CountdownBanner(QWidget):
    def __init__(self, cancel_cb) -> None:
        super().__init__(
            None,
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Tool
            | Qt.WindowType.WindowDoesNotAcceptFocus,
        )
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        self.setFixedSize(290, 58)
        root = QHBoxLayout(self)
        root.setContentsMargins(12, 8, 10, 8)
        root.setSpacing(8)

        self.setStyleSheet(
            "QWidget { background-color: rgba(16, 24, 40, 115); "
            "border: 1.5px solid rgba(224, 242, 254, 195); border-radius: 14px; }"
        )

        self.lbl = QLabel("")
        self.lbl.setAlignment(Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft)
        self.lbl.setStyleSheet(
            "background: transparent; border: none; color: #f8fafc; font-size: 16px; font-weight: bold;"
        )
        root.addWidget(self.lbl, 1)

        btn_cancel = QPushButton("中止")
        btn_cancel.setIcon(svg_icon("close", "#fecaca", 14))
        btn_cancel.setObjectName("dangerBtn")
        btn_cancel.setFixedHeight(32)
        btn_cancel.clicked.connect(cancel_cb)
        root.addWidget(btn_cancel)
        enable_clear_window(self, mode="acrylic")

    def set_seconds(self, sec: int) -> None:
        self.lbl.setText(f"{sec} 秒後に撮影...")


class _CaptureFrameGuide(QWidget):
    """Click-through translucent border overlay showing the target capture region during countdown."""

    def __init__(self, region: Rect, border_pad: int = 4) -> None:
        super().__init__(
            None,
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Tool
            | Qt.WindowType.WindowDoesNotAcceptFocus
            | Qt.WindowType.WindowTransparentForInput,
        )
        self._region = region
        self._pad = border_pad
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)

    def show_over_region(self) -> None:
        import ctypes

        self.show()
        hwnd = int(self.winId())
        HWND_TOPMOST = -1
        SWP_NOACTIVATE = 0x0010
        x = self._region.x - self._pad
        y = self._region.y - self._pad
        w = self._region.w + self._pad * 2
        h = self._region.h + self._pad * 2
        ctypes.windll.user32.SetWindowPos(hwnd, HWND_TOPMOST, x, y, w, h, SWP_NOACTIVATE)
        self.update()

    def paintEvent(self, _event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)

        rect = QRectF(1.5, 1.5, self.width() - 3.0, self.height() - 3.0)
        # Outer soft glow
        painter.setPen(QPen(QColor(56, 189, 248, 95), 4.0))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawRoundedRect(rect, 4.0, 4.0)

        # Crisp clear-glass dashed border
        pen = QPen(QColor(186, 230, 253, 235), 2.0, Qt.PenStyle.DashLine)
        painter.setPen(pen)
        painter.drawRoundedRect(rect, 4.0, 4.0)
        painter.end()


class LauncherWindow(QMainWindow):
    def __init__(self, config: ConfigManager) -> None:
        super().__init__()
        self.config = config
        self.app_icon = create_app_icon()
        self.setWindowIcon(self.app_icon)
        self.setWindowTitle(f"{APP_NAME} v{APP_VERSION}")
        self.setFixedSize(460, 360)

        self._active_overlay: CaptureOverlaySession | None = None
        self._editors: list[EditorWindow] = []
        self._scroll_thread: QThread | None = None
        self._scroll_worker: _ScrollCaptureWorker | None = None
        self._scroll_dialog: _ScrollProgressDialog | None = None
        self._countdown_banner: _CountdownBanner | None = None
        self._capture_frame_guide: _CaptureFrameGuide | None = None
        self._countdown_timer: QTimer | None = None
        self._countdown_left = 0
        self._pending_mode = "normal"
        self._pending_delay = 0
        self._pending_region: Rect | None = None

        self._build_ui()
        self._setup_tray()
        self._setup_hotkeys()
        enable_clear_window(self, mode="acrylic")

    def _build_ui(self) -> None:
        central = QWidget()
        root = QVBoxLayout(central)
        root.setContentsMargins(18, 16, 18, 16)
        root.setSpacing(12)

        # Header
        header = QHBoxLayout()
        title = QLabel(f"Snipex  v{APP_VERSION}")
        title.setStyleSheet("font-size: 20px; font-weight: 700; color: #f8fafc;")
        sub = QLabel("高機能デスクトップキャプチャ")
        sub.setStyleSheet("color: #94a3b8; font-size: 12px;")
        h_left = QVBoxLayout()
        h_left.setSpacing(2)
        h_left.addWidget(title)
        h_left.addWidget(sub)
        header.addLayout(h_left)
        header.addStretch()

        btn_settings = QPushButton("設定")
        btn_settings.setIcon(svg_icon("settings"))
        btn_settings.clicked.connect(self.open_settings)
        header.addWidget(btn_settings)
        root.addLayout(header)

        # Delay selector row
        delay_row = QHBoxLayout()
        delay_row.addWidget(QLabel("遅延タイマー:"))
        self.delay_combo = QComboBox()
        self.delay_combo.addItem("なし (即時)", 0)
        self.delay_combo.addItem("3 秒後", 3)
        self.delay_combo.addItem("5 秒後", 5)
        self.delay_combo.addItem("10 秒後", 10)
        delay_row.addWidget(self.delay_combo, 1)
        root.addLayout(delay_row)

        # Primary capture actions grid
        grid = QGridLayout()
        grid.setSpacing(10)
        icon_sz = QSize(20, 20)

        btn_normal = QPushButton("範囲 / UI要素キャプチャ\n(Ctrl+Shift+S)")
        btn_normal.setIcon(svg_icon("camera", "#ffffff", 20))
        btn_normal.setIconSize(icon_sz)
        btn_normal.setObjectName("primaryBtn")
        btn_normal.setMinimumHeight(56)
        btn_normal.clicked.connect(lambda: self.trigger_capture("normal"))
        grid.addWidget(btn_normal, 0, 0)

        btn_repeat = QPushButton("前回と同じ範囲を再撮影\n(Ctrl+Shift+R)")
        btn_repeat.setIcon(svg_icon("repeat", "#e2e8f0", 20))
        btn_repeat.setIconSize(icon_sz)
        btn_repeat.setMinimumHeight(56)
        btn_repeat.clicked.connect(self.repeat_last_capture)
        grid.addWidget(btn_repeat, 0, 1)

        btn_scroll = QPushButton("スクロールキャプチャ\n(縦長自動結合 / Ctrl+Shift+L)")
        btn_scroll.setIcon(svg_icon("scroll", "#ffffff", 20))
        btn_scroll.setIconSize(icon_sz)
        btn_scroll.setObjectName("accentBtn")
        btn_scroll.setMinimumHeight(56)
        btn_scroll.clicked.connect(lambda: self.trigger_capture("scroll"))
        grid.addWidget(btn_scroll, 1, 0)

        btn_delay3 = QPushButton("3秒後に撮影\n(ツールチップ・右クリック用)")
        btn_delay3.setIcon(svg_icon("timer", "#e2e8f0", 20))
        btn_delay3.setIconSize(icon_sz)
        btn_delay3.setMinimumHeight(56)
        btn_delay3.clicked.connect(lambda: self.trigger_capture("normal", force_delay=3))
        grid.addWidget(btn_delay3, 1, 1)

        btn_ocr = QPushButton("範囲を即OCR文字抽出\n(表組みCSV/MD対応 / Ctrl+Shift+O)")
        btn_ocr.setIcon(svg_icon("ocr", "#e2e8f0", 20))
        btn_ocr.setIconSize(icon_sz)
        btn_ocr.setMinimumHeight(52)
        btn_ocr.clicked.connect(lambda: self.trigger_capture("ocr"))
        grid.addWidget(btn_ocr, 2, 0)

        btn_qr = QPushButton("QRコード即時デコード\n(URL開く・コピー / Ctrl+Shift+Q)")
        btn_qr.setIcon(svg_icon("qr", "#e2e8f0", 20))
        btn_qr.setIconSize(icon_sz)
        btn_qr.setMinimumHeight(52)
        btn_qr.clicked.connect(lambda: self.trigger_capture("qr"))
        grid.addWidget(btn_qr, 2, 1)

        root.addLayout(grid)

        self.status_lbl = QLabel("待機中 — ウィンドウを閉じてもシステムトレイで常駐します")
        self.status_lbl.setStyleSheet("color: #94a3b8; font-size: 11px;")
        root.addWidget(self.status_lbl)

        self.setCentralWidget(central)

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
        act_ocr = QAction("即OCR文字抽出 (Ctrl+Shift+O)", self)
        act_ocr.triggered.connect(lambda: self.trigger_capture("ocr"))
        act_qr = QAction("即QR読取 (Ctrl+Shift+Q)", self)
        act_qr.triggered.connect(lambda: self.trigger_capture("qr"))
        act_set = QAction("設定...", self)
        act_set.triggered.connect(self.open_settings)
        act_quit = QAction("終了", self)
        act_quit.triggered.connect(self.quit_app)

        for a in (act_show, act_cap, act_rep, act_scroll, act_ocr, act_qr):
            menu.addAction(a)
        menu.addSeparator()
        menu.addAction(act_set)
        menu.addAction(act_quit)

        self.tray.setContextMenu(menu)
        self.tray.activated.connect(self._on_tray_activated)
        self.tray.show()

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
            }
        )
        QApplication.instance().installNativeEventFilter(self._hotkey_filter)
        self._hotkey_filter.register_all(self.config.get("hotkeys", {}))

    def show_and_raise(self) -> None:
        self.showNormal()
        self.raise_()
        self.activateWindow()

    def closeEvent(self, event) -> None:
        # Minimize to tray instead of quitting
        event.ignore()
        self.hide()
        self.tray.showMessage(
            APP_NAME,
            "システムトレイに常駐しています。ホットキーまたはトレイアイコンから撮影できます。",
            QSystemTrayIcon.MessageIcon.Information,
            2000,
        )

    def quit_app(self) -> None:
        self._hotkey_filter.unregister_all()
        self.tray.hide()
        QApplication.quit()

    def open_settings(self) -> None:
        dlg = SettingsDialog(self.config, self)
        if dlg.exec() == QDialog.DialogCode.Accepted:
            self._hotkey_filter.register_all(self.config.get("hotkeys", {}))
            self.status_lbl.setText("設定を保存しました。")

    def trigger_capture(self, mode: str = "normal", force_delay: int | None = None) -> None:
        self._cancel_countdown()
        delay = self.delay_combo.currentData() if force_delay is None else force_delay
        self._pending_mode = mode
        self._pending_delay = max(0, int(delay or 0))
        self._pending_region = None
        self.hide()
        QTimer.singleShot(140, self._launch_overlay)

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

    def _start_countdown(self, seconds: int, region: Rect) -> None:
        self._cancel_countdown()
        self._countdown_left = seconds
        self._pending_region = region
        self._capture_frame_guide = _CaptureFrameGuide(region)
        self._capture_frame_guide.show_over_region()
        self._countdown_banner = _CountdownBanner(self._on_countdown_cancelled)
        self._countdown_banner.set_seconds(seconds)
        scr = QApplication.primaryScreen().availableGeometry()
        # Place countdown banner at a corner that avoids overlapping the target region
        candidates = [
            (scr.right() - 310, scr.top() + 24),
            (scr.left() + 24, scr.top() + 24),
            (scr.right() - 310, scr.bottom() - 84),
            (scr.left() + 24, scr.bottom() - 84),
        ]
        chosen = candidates[0]
        for bx, by in candidates:
            if not (bx < region.right and bx + 290 > region.x and by < region.bottom and by + 58 > region.y):
                chosen = (bx, by)
                break
        self._countdown_banner.move(*chosen)
        self._countdown_banner.show()

        self._countdown_timer = QTimer(self)
        self._countdown_timer.setInterval(1000)
        self._countdown_timer.timeout.connect(self._tick_countdown)
        self._countdown_timer.start()

    def _on_countdown_cancelled(self) -> None:
        self._cancel_countdown()
        self.status_lbl.setText("遅延撮影を中止しました。")

    def _tick_countdown(self) -> None:
        self._countdown_left -= 1
        if self._countdown_left <= 0:
            region = self._pending_region
            self._cancel_countdown()
            if region is not None:
                QTimer.singleShot(100, lambda r=region: self._exec_delayed_capture(r))
        elif self._countdown_banner:
            self._countdown_banner.set_seconds(self._countdown_left)

    def _exec_delayed_capture(self, region: Rect) -> None:
        app_name = detect_target_app_name(region)
        mode = self._pending_mode
        if mode == "scroll":
            self._start_scroll_capture(region, app_name)
            return
        try:
            img = capture_region(region)
        except Exception as exc:
            QMessageBox.warning(self, "遅延撮影エラー", str(exc))
            return
        self._handle_captured_image(img, app_name, mode)

    def _launch_overlay(self) -> None:
        # Capture entire virtual screen and UIA element boxes BEFORE showing overlay
        vcap = capture_virtual_screen()
        uia_snap = collect_ui_elements()

        hints = {
            "normal": "ドラッグで範囲選択 / クリックでUI要素吸着 / Tab・ホイールで階層切替 / Cで色コピー / Escで中止",
            "scroll": "スクロール撮影したい領域をドラッグ（またはクリックでUI吸着）してください",
            "ocr": "文字起こし・表抽出したい範囲を囲んでください",
            "qr": "読み取りたいQRコードを囲んでください",
        }
        hint = hints.get(self._pending_mode, hints["normal"])
        if self._pending_delay > 0:
            hint = f"撮影範囲を選択してください — 選択後に {self._pending_delay} 秒カウントダウンして自動撮影します"

        session = CaptureOverlaySession(
            vcap=vcap,
            uia_snapshot=uia_snap,
            mode_hint=hint,
            return_region_only=(self._pending_mode == "scroll" or self._pending_delay > 0),
        )
        session.captured.connect(self._on_overlay_captured)
        session.cancelled.connect(self._on_overlay_cancelled)
        self._active_overlay = session
        session.start()

    def _on_overlay_cancelled(self) -> None:
        self._active_overlay = None
        self._pending_delay = 0
        self._pending_region = None
        self.status_lbl.setText("キャプチャをキャンセルしました。")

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

        if img is None:
            return
        self._handle_captured_image(img, app_name, mode)

    def _handle_captured_image(self, img: Image.Image, app_name: str, mode: str) -> None:
        if mode == "ocr":
            res = run_ocr(img)
            if res.error:
                QMessageBox.warning(self, "OCRエラー", res.error)
                return
            if not res.full_text.strip():
                QMessageBox.information(self, "OCR", "テキストが検出されませんでした。")
                return
            QApplication.clipboard().setText(res.full_text)
            dlg = OcrResultDialog(res, self)
            dlg.exec()
            return

        if mode == "qr":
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

    def repeat_last_capture(self) -> None:
        raw = self.config.get("last_region")
        if not raw:
            QMessageBox.information(
                self,
                "前回範囲の再撮影",
                "まだ前回の撮影範囲が記録されていません。先に通常キャプチャを実行してください。",
            )
            return
        region = Rect.from_dict(raw)
        was_visible = self.isVisible()
        if was_visible:
            self.hide()
        QTimer.singleShot(120, lambda: self._exec_repeat_capture(region))

    def _exec_repeat_capture(self, region: Rect) -> None:
        try:
            img = capture_region(region)
            app_name = detect_target_app_name(region)
            self._open_editor(img, app_name)
        except Exception as exc:
            QMessageBox.warning(self, "再撮影エラー", str(exc))

    def _start_scroll_capture(self, region: Rect, app_name: str) -> None:
        if self._scroll_thread is not None and self._scroll_thread.isRunning():
            return

        self._scroll_thread = QThread(self)
        self._scroll_worker = _ScrollCaptureWorker(
            region=region,
            app_name=app_name,
            max_pages=int(self.config.get("scroll_max_pages", 25)),
            delay_ms=int(self.config.get("scroll_delay_ms", 280)),
            wheel_clicks=int(self.config.get("scroll_wheel_clicks", -5)),
        )
        self._scroll_worker.moveToThread(self._scroll_thread)

        self._scroll_dialog = _ScrollProgressDialog(self._scroll_worker.stop_event.set)
        scr = QApplication.primaryScreen().availableGeometry()
        self._scroll_dialog.move(scr.right() - 310, scr.top() + 24)
        self._scroll_dialog.show()

        self._scroll_worker.progress.connect(
            self._scroll_dialog.update_progress,
            Qt.ConnectionType.QueuedConnection,
        )
        self._scroll_worker.finished.connect(
            self._on_scroll_finished,
            Qt.ConnectionType.QueuedConnection,
        )
        self._scroll_thread.started.connect(self._scroll_worker.run)
        self._scroll_thread.start()

    def _on_scroll_finished(self, img: Image.Image | None, err: str, app_name: str) -> None:
        if self._scroll_dialog is not None:
            dlg = self._scroll_dialog
            self._scroll_dialog = None
            dlg.hide()
            dlg.deleteLater()

        if self._scroll_thread is not None:
            thread = self._scroll_thread
            self._scroll_thread = None
            thread.quit()
            thread.wait(3000)
            thread.deleteLater()

        if self._scroll_worker is not None:
            worker = self._scroll_worker
            self._scroll_worker = None
            worker.deleteLater()

        if err:
            QMessageBox.warning(self, "スクロール撮影エラー", err)
            return
        if img is not None:
            self._open_editor(img, app_name)

    def _open_editor(self, img: Image.Image, app_name: str) -> None:
        ed = EditorWindow(img, self.config, app_name=app_name)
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
