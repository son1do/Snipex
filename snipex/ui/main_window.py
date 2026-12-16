from __future__ import annotations

import io
import os
import subprocess
import sys
import threading
import webbrowser
from datetime import datetime
from pathlib import Path

from PIL import Image
import shiboken6
from PySide6.QtCore import QMimeData, QObject, QRect, QRectF, QSize, Qt, QThread, QTimer, QUrl, Signal
from PySide6.QtGui import (
    QAction,
    QColor,
    QDragEnterEvent,
    QDropEvent,
    QIcon,
    QKeySequence,
    QMovie,
    QPainter,
    QPen,
    QPixmap,
    QShortcut,
)
from PySide6.QtWidgets import (
    QApplication,
    QComboBox,
    QDialog,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMainWindow,
    QMenu,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QStackedWidget,
    QSystemTrayIcon,
    QVBoxLayout,
    QWidget,
)

from .. import APP_NAME, APP_VERSION
from ..capture_engine import capture_region, capture_virtual_screen, detect_target_app_name
from ..config import ConfigManager
from ..ocr_engine import run_ocr
from ..qr_decoder import decode_qr_codes
from ..screen_recorder import (
    convert_recording_format,
    load_recording_frames,
    record_region_frames,
    save_animation,
)
from ..scroll_capture import run_scroll_capture
from ..uia_snap import collect_ui_elements
from ..win32_utils import Rect, create_global_hotkey_filter
from .editor import EditorWindow, OcrResultDialog, _OcrWorker
from .icons import get_default_icon_color, svg_icon
from .overlay import CaptureOverlaySession
from .settings_dialog import SettingsDialog
from .theme import enable_clear_window, pil_to_qpixmap
from .widgets import (
    DropZoneOverlay,
    FramelessResizeHelper,
    GlassTitleBar,
    GlassToast,
    handle_frameless_resize_native_event,
)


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
        auto_focus: bool = True,
    ) -> None:
        super().__init__()
        self.region = region
        self.app_name = app_name
        self.max_pages = max_pages
        self.delay_ms = delay_ms
        self.wheel_clicks = wheel_clicks
        self.auto_focus = auto_focus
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
                auto_focus=self.auto_focus,
            )
            self.finished.emit(img, "", self.app_name)
        except Exception as exc:
            self.finished.emit(None, str(exc), self.app_name)


class _RecordWorker(QObject):
    progress = Signal(float, float, int)  # (elapsed, max_sec, frame_count)
    encoding = Signal()
    finished = Signal(str, str)  # (saved_path_str, error_str)

    def __init__(
        self,
        region: Rect,
        app_name: str,
        save_dir: str,
        pattern: str,
        max_duration_sec: float,
        fps: int,
        fmt: str,
        subfolder_mode: str = "none",
    ) -> None:
        super().__init__()
        self.region = region
        self.app_name = app_name
        self.save_dir = save_dir
        self.pattern = pattern
        self.max_duration_sec = max_duration_sec
        self.fps = fps
        self.fmt = fmt
        self.subfolder_mode = subfolder_mode
        self.stop_event = threading.Event()

    def run(self) -> None:
        try:
            stats: dict[str, float] = {}
            frames = record_region_frames(
                self.region,
                max_duration_sec=self.max_duration_sec,
                fps=self.fps,
                stop_event=self.stop_event,
                progress_cb=lambda el, mx, cnt: self.progress.emit(el, mx, cnt),
                stats_out=stats,
            )
            self.encoding.emit()
            eff_fps = stats.get("effective_fps", float(self.fps))
            out_path = save_animation(
                frames,
                save_dir=self.save_dir,
                pattern=self.pattern,
                app_name=self.app_name,
                fmt=self.fmt,
                fps=eff_fps,
                subfolder_mode=self.subfolder_mode,
            )
            self.finished.emit(str(out_path), "")
        except Exception as exc:
            self.finished.emit("", str(exc))


class _ScrollProgressDialog(QDialog):
    def __init__(self, stop_cb, title: str = "スクロール撮影中...", stop_label: str = "ここで終了して結合する", parent: QWidget | None = None) -> None:
        super().__init__(
            parent,
            Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Tool
            | Qt.WindowType.WindowDoesNotAcceptFocus,
        )
        self._stop_cb = stop_cb
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        self.setWindowTitle(title)
        self.setFixedSize(308, 108)
        lay = QVBoxLayout(self)
        self.lbl = QLabel(f"{title} (準備中)")
        lay.addWidget(self.lbl)
        self.btn_stop = QPushButton(stop_label)
        self.btn_stop.setObjectName("dangerBtn")
        self.btn_stop.clicked.connect(self._on_stop_clicked)
        lay.addWidget(self.btn_stop)
        enable_clear_window(self, mode="acrylic")

    def _on_stop_clicked(self) -> None:
        self.btn_stop.setEnabled(False)
        self.btn_stop.setText("処理中...")
        self.lbl.setText("書き出し中... しばらくお待ちください")
        self._stop_cb()

    def set_encoding_state(self) -> None:
        self.btn_stop.setEnabled(False)
        self.btn_stop.setText("書き出し中...")
        self.lbl.setText("動画を書き出し中... しばらくお待ちください")

    def update_progress(self, cur: int, tot: int) -> None:
        self.lbl.setText(f"自動スクロール撮影中... ({cur} / {tot} ページ)")

    def update_record_progress(self, elapsed: float, max_sec: float, frames: int) -> None:
        self.lbl.setText(f"録画中... {elapsed:.1f}s / {max_sec:.0f}s ({frames} frames)")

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
        self.setObjectName("countdownBanner")
        self.setFixedSize(296, 58)
        root = QHBoxLayout(self)
        root.setContentsMargins(14, 8, 10, 8)
        root.setSpacing(8)

        # Scoped strictly to #countdownBanner so child buttons keep their own clear QSS
        self.setStyleSheet(
            "QWidget#countdownBanner { background-color: rgba(16, 24, 40, 118); "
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

    def set_seconds(self, sec: int, action_label: str = "撮影") -> None:
        self.lbl.setText(f"{sec} 秒後に{action_label}...")


class _CaptureFrameGuide(QWidget):
    """Click-through translucent border overlay showing the target capture region."""

    def __init__(
        self,
        region: Rect,
        border_pad: int = 4,
        color: str = "#38bdf8",
        pulse: bool = False,
        show_rec_badge: bool = False,
    ) -> None:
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
        self._color = QColor(color)
        self._pulse = pulse
        self._show_rec_badge = show_rec_badge
        self._rec_elapsed = 0.0
        self._pulse_hi = True
        self._pulse_timer: QTimer | None = None
        if pulse:
            self._pulse_timer = QTimer(self)
            self._pulse_timer.setInterval(450)
            self._pulse_timer.timeout.connect(self._toggle_pulse)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.setAutoFillBackground(False)

    def set_elapsed(self, elapsed_sec: float, _max_sec: float = 0.0, _frames: int = 0) -> None:
        self._rec_elapsed = max(0.0, float(elapsed_sec))
        self.update()

    def _toggle_pulse(self) -> None:
        self._pulse_hi = not self._pulse_hi
        self.update()

    def hideEvent(self, event) -> None:
        if self._pulse_timer is not None:
            self._pulse_timer.stop()
        super().hideEvent(event)

    def _compute_logical_geometry(self) -> QRect:
        from ..win32_utils import get_monitors_info
        from .overlay import match_screen_to_physical_rect

        cx = self._region.x + self._region.w // 2
        cy = self._region.y + self._region.h // 2
        monitors = list(get_monitors_info())

        for scr in QApplication.screens():
            g = scr.geometry()
            dpr = max(1.0, float(scr.devicePixelRatio()))
            phys = match_screen_to_physical_rect(g.x(), g.y(), g.width(), g.height(), dpr, monitors)
            monitors = [m for m in monitors if m.rect != phys]
            if phys.contains(cx, cy):
                lx = g.x() + int(round((self._region.x - self._pad - phys.x) / dpr))
                ly = g.y() + int(round((self._region.y - self._pad - phys.y) / dpr))
                lw = max(10, int(round((self._region.w + self._pad * 2) / dpr)))
                lh = max(10, int(round((self._region.h + self._pad * 2) / dpr)))
                return QRect(lx, ly, lw, lh)

        return QRect(
            self._region.x - self._pad,
            self._region.y - self._pad,
            max(10, self._region.w + self._pad * 2),
            max(10, self._region.h + self._pad * 2),
        )

    def show_over_region(self) -> None:
        geom = self._compute_logical_geometry()
        self.setGeometry(geom)
        self.show()
        self.raise_()
        if self._pulse_timer is not None:
            self._pulse_timer.start()
        self.update()

    def paintEvent(self, _event) -> None:
        painter = QPainter(self)
        painter.setCompositionMode(QPainter.CompositionMode.CompositionMode_Source)
        painter.fillRect(self.rect(), Qt.GlobalColor.transparent)
        painter.setCompositionMode(QPainter.CompositionMode.CompositionMode_SourceOver)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)

        rect = QRectF(2.0, 2.0, max(2.0, self.width() - 4.0), max(2.0, self.height() - 4.0))
        # Outer dark contrast halo so frame stays crisp on both white and dark backgrounds
        painter.setPen(QPen(QColor(15, 23, 42, 180), 4.0))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawRoundedRect(rect, 3.0, 3.0)

        # Crisp dashed border (pulses when recording)
        col = QColor(self._color)
        if self._pulse and not self._pulse_hi:
            col.setAlpha(125)
        pen = QPen(col, 2.5 if (self._pulse and self._pulse_hi) else 2.0, Qt.PenStyle.DashLine)
        painter.setPen(pen)
        painter.drawRoundedRect(rect, 3.0, 3.0)

        # Mini REC elapsed badge during screen recording (#21)
        if self._show_rec_badge and self.width() >= 110 and self.height() >= 40:
            secs = int(self._rec_elapsed)
            badge_txt = f"● REC {secs // 60:02d}:{secs % 60:02d}"
            f = painter.font()
            f.setPointSize(8)
            f.setBold(True)
            painter.setFont(f)
            fm = painter.fontMetrics()
            bw = fm.horizontalAdvance(badge_txt) + 14
            bh = fm.height() + 6
            brect = QRectF(8.0, 8.0, float(bw), float(bh))
            painter.setPen(QPen(QColor(248, 113, 113, 220), 1.0))
            painter.setBrush(QColor(15, 23, 42, 210))
            painter.drawRoundedRect(brect, 6.0, 6.0)
            painter.setPen(QColor("#fca5a5") if self._pulse_hi else QColor("#f87171"))
            painter.drawText(brect, Qt.AlignmentFlag.AlignCenter, badge_txt)
        painter.end()


class _ShutterFlashOverlay(_CaptureFrameGuide):
    """Brief 120ms white shutter flash over the captured region for tactile feedback (#24)."""

    def __init__(self, region: Rect) -> None:
        super().__init__(region, border_pad=2, color="#ffffff", pulse=False)
        self._alpha = 165
        self._fade_timer = QTimer(self)
        self._fade_timer.setInterval(24)
        self._fade_timer.timeout.connect(self._step_fade)
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose, True)

    def flash(self) -> None:
        self.show_over_region()
        self._fade_timer.start()

    def _step_fade(self) -> None:
        self._alpha -= 36
        if self._alpha <= 0:
            self._fade_timer.stop()
            self.close()
        else:
            self.update()

    def paintEvent(self, _event) -> None:
        painter = QPainter(self)
        painter.setCompositionMode(QPainter.CompositionMode.CompositionMode_Source)
        painter.fillRect(self.rect(), Qt.GlobalColor.transparent)
        painter.setCompositionMode(QPainter.CompositionMode.CompositionMode_SourceOver)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        rect = QRectF(1.0, 1.0, max(2.0, self.width() - 2.0), max(2.0, self.height() - 2.0))
        painter.fillRect(rect, QColor(255, 255, 255, max(0, self._alpha // 2)))
        painter.setPen(QPen(QColor(255, 255, 255, max(0, min(255, self._alpha + 40))), 3.0))
        painter.drawRect(rect)
        painter.end()


class _RecordDoneDialog(QDialog):
    """Quick action dialog with mini animated preview and one-click format conversion (#13)."""

    def __init__(self, saved_path: Path, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.saved_path = saved_path
        self._movie: QMovie | None = None
        self._mp4_frames: list[QPixmap] = []
        self._mp4_idx = 0
        self._mp4_timer: QTimer | None = None

        self.setWindowTitle("録画保存完了")
        self.resize(480, 340)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(16, 14, 16, 14)
        lay.setSpacing(10)

        self.info_lbl = QLabel(f"録画を保存しました（ファイル＆パスをコピー済み）:\n{saved_path.name}")
        self.info_lbl.setWordWrap(True)
        lay.addWidget(self.info_lbl)

        # Mini animated preview area
        self.preview_lbl = QLabel("プレビュー読込中...")
        self.preview_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.preview_lbl.setMinimumHeight(170)
        self.preview_lbl.setStyleSheet(
            "background-color: rgba(10, 14, 24, 180); border: 1px solid rgba(148, 163, 184, 70); border-radius: 10px;"
        )
        lay.addWidget(self.preview_lbl, 1)
        self._init_preview()

        # One-click cross-format conversion row
        ext = saved_path.suffix.lstrip(".").lower()
        conv_row = QHBoxLayout()
        conv_row.setSpacing(6)
        conv_lbl = QLabel("別形式にも変換:")
        conv_lbl.setStyleSheet("font-size: 11px; color: #94a3b8;")
        conv_row.addWidget(conv_lbl)
        for target_fmt, btn_txt in (("mp4", "MP4 変換"), ("gif", "GIF 変換"), ("webp", "WebP 変換")):
            if target_fmt == ext:
                continue
            b_conv = QPushButton(btn_txt)
            b_conv.setFixedHeight(26)
            b_conv.setStyleSheet("QPushButton { font-size: 11px; padding: 2px 10px; }")
            b_conv.clicked.connect(lambda _c=False, tf=target_fmt, btn=b_conv: self._convert_to(tf, btn))
            conv_row.addWidget(b_conv)
        conv_row.addStretch()
        lay.addLayout(conv_row)

        row = QHBoxLayout()
        btn_play = QPushButton("外部アプリで再生")
        btn_play.setObjectName("primaryBtn")
        btn_play.clicked.connect(self._open_file)

        btn_folder = QPushButton("フォルダを開く")
        btn_folder.clicked.connect(self._open_folder)

        btn_close = QPushButton("閉じる")
        btn_close.clicked.connect(self.accept)

        row.addWidget(btn_play)
        row.addWidget(btn_folder)
        row.addStretch()
        row.addWidget(btn_close)
        lay.addLayout(row)
        enable_clear_window(self, mode="acrylic")

    def _init_preview(self) -> None:
        ext = self.saved_path.suffix.lstrip(".").lower()
        try:
            if ext in ("gif", "webp"):
                movie = QMovie(str(self.saved_path))
                if movie.isValid():
                    movie.setScaledSize(QSize(420, 180))
                    self._movie = movie
                    self.preview_lbl.setMovie(movie)
                    movie.start()
                    return
            frames, fps = load_recording_frames(self.saved_path, max_frames=45)
            if frames:
                for f in frames:
                    pm = pil_to_qpixmap(f).scaled(
                        420, 176, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation
                    )
                    self._mp4_frames.append(pm)
                self.preview_lbl.setPixmap(self._mp4_frames[0])
                if len(self._mp4_frames) > 1:
                    self._mp4_timer = QTimer(self)
                    self._mp4_timer.setInterval(max(50, int(round(1000.0 / max(2.0, fps)))))
                    self._mp4_timer.timeout.connect(self._tick_mp4_preview)
                    self._mp4_timer.start()
                return
        except Exception:
            pass
        self.preview_lbl.setText("プレビュー表示非対応の形式です（「外部アプリで再生」で確認できます）")

    def _tick_mp4_preview(self) -> None:
        if not self._mp4_frames:
            return
        self._mp4_idx = (self._mp4_idx + 1) % len(self._mp4_frames)
        self.preview_lbl.setPixmap(self._mp4_frames[self._mp4_idx])

    def _convert_to(self, target_fmt: str, btn: QPushButton) -> None:
        btn.setEnabled(False)
        btn.setText("変換中...")
        QApplication.processEvents()
        try:
            new_path = convert_recording_format(self.saved_path, target_fmt)
            mime = QMimeData()
            mime.setUrls([QUrl.fromLocalFile(str(new_path))])
            mime.setText(str(new_path))
            QApplication.clipboard().setMimeData(mime)
            btn.setText(f"✓ {target_fmt.upper()}保存済")
            GlassToast(self, f"{new_path.name} を保存＆コピーしました")
        except Exception as exc:
            btn.setEnabled(True)
            btn.setText(f"{target_fmt.upper()} 変換")
            QMessageBox.warning(self, "変換エラー", str(exc))

    def closeEvent(self, event) -> None:
        if self._movie is not None:
            self._movie.stop()
        if self._mp4_timer is not None:
            self._mp4_timer.stop()
        super().closeEvent(event)

    def _open_file(self) -> None:
        try:
            os.startfile(str(self.saved_path))
        except Exception:
            pass

    def _open_folder(self) -> None:
        try:
            subprocess.Popen(["explorer", "/select,", str(self.saved_path)])
        except Exception:
            pass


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
        self._capture_history: list[dict] = []  # recent 20 captures: {image, thumb, app, time}
        self._scroll_thread: QThread | None = None
        self._scroll_worker: _ScrollCaptureWorker | None = None
        self._scroll_dialog: _ScrollProgressDialog | None = None

        self._rec_thread: QThread | None = None
        self._rec_worker: _RecordWorker | None = None
        self._rec_dialog: _ScrollProgressDialog | None = None
        self._rec_guide: _CaptureFrameGuide | None = None

        self._ocr_thread: QThread | None = None
        self._ocr_worker: _OcrWorker | None = None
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
        self._drop_overlay = DropZoneOverlay(self, "ここに画像ファイルをドロップして編集")
        self._resize_helper = FramelessResizeHelper(self, edge_thickness=6, corner_size=12)
        self._restore_mode_and_geometry()
        self._setup_tray()
        self._setup_hotkeys()
        QShortcut(QKeySequence("Ctrl+V"), self, self.open_from_clipboard)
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
        root.setContentsMargins(16, 12, 16, 14)
        root.setSpacing(10)

        # Delay selector + clipboard open row
        top_row = QHBoxLayout()
        top_row.addWidget(QLabel("遅延タイマー:"))
        self.delay_combo = QComboBox()
        self.delay_combo.addItem("なし (即時)", 0)
        self.delay_combo.addItem("3 秒後", 3)
        self.delay_combo.addItem("5 秒後", 5)
        self.delay_combo.addItem("10 秒後", 10)
        top_row.addWidget(self.delay_combo, 1)

        btn_clip = QPushButton("クリップボードから編集")
        btn_clip.setIcon(svg_icon("clipboard_in", None, 15))
        btn_clip.setToolTip("クリップボード内の画像を直接エディタで開く (Ctrl+V)")
        btn_clip.clicked.connect(self.open_from_clipboard)
        self._themed_buttons.append((btn_clip, "clipboard_in", 15, None))
        top_row.addWidget(btn_clip)
        root.addLayout(top_row)

        grid = QGridLayout()
        grid.setSpacing(9)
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

        btn_scroll = QPushButton("スクロールキャプチャ\n(縦長自動結合 / Ctrl+Shift+L)")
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

        btn_ocr = QPushButton("範囲を即OCR文字抽出\n(表組みCSV/MD / Ctrl+Shift+O)")
        btn_ocr.setIcon(svg_icon("ocr", None, 19))
        btn_ocr.setIconSize(icon_sz)
        btn_ocr.setMinimumHeight(50)
        btn_ocr.clicked.connect(lambda: self.trigger_capture("ocr"))
        self._themed_buttons.append((btn_ocr, "ocr", 19, None))
        grid.addWidget(btn_ocr, 2, 0)

        btn_qr = QPushButton("QRコード即時デコード\n(URL開く・コピー / Ctrl+Shift+Q)")
        btn_qr.setIcon(svg_icon("qr", None, 19))
        btn_qr.setIconSize(icon_sz)
        btn_qr.setMinimumHeight(50)
        btn_qr.clicked.connect(lambda: self.trigger_capture("qr"))
        self._themed_buttons.append((btn_qr, "qr", 19, None))
        grid.addWidget(btn_qr, 2, 1)

        btn_rec = QPushButton("短尺画面録画 (MP4 / WebP / GIF · 3秒カウントダウン)")
        btn_rec.setIcon(svg_icon("record", "#ef4444", 19))
        btn_rec.setIconSize(icon_sz)
        btn_rec.setMinimumHeight(42)
        btn_rec.clicked.connect(lambda: self.trigger_capture("record"))
        grid.addWidget(btn_rec, 3, 0, 1, 2)

        root.addLayout(grid)

        self.status_lbl = QLabel("待機中 — 画像ファイルのD&Dや Ctrl+V でもエディタを開けます")
        self.status_lbl.setStyleSheet("color: #94a3b8; font-size: 11px;")
        root.addWidget(self.status_lbl)

        # Collapsible capture history drawer (recent 20 captures) (#13)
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
        self.history_search_edit.textChanged.connect(lambda _t: self._refresh_history_ui())
        h_hdr.addWidget(self.history_search_edit)
        btn_clear_hist = QPushButton("履歴クリア")
        btn_clear_hist.setFixedHeight(22)
        btn_clear_hist.setStyleSheet("QPushButton { font-size: 10.5px; padding: 1px 8px; }")
        btn_clear_hist.clicked.connect(self._clear_history)
        h_hdr.addWidget(btn_clear_hist)
        h_lay.addLayout(h_hdr)

        self.history_scroll = QScrollArea()
        self.history_scroll.setWidgetResizable(True)
        self.history_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.history_scroll.setFixedHeight(148)
        self.history_scroll.setStyleSheet("background: transparent;")
        self.history_list_host = QWidget()
        self.history_list_host.setStyleSheet("background: transparent;")
        self.history_list_lay = QVBoxLayout(self.history_list_host)
        self.history_list_lay.setContentsMargins(0, 0, 0, 0)
        self.history_list_lay.setSpacing(4)
        self.history_list_lay.addStretch()
        self.history_scroll.setWidget(self.history_list_host)
        h_lay.addWidget(self.history_scroll)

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
            self.resize(max(self.width(), 510), max(self.height(), 600))
        else:
            self.resize(max(self.width(), 510), 420)

    def _record_history(self, img: Image.Image, app_name: str) -> None:
        thumb_img = img.copy()
        thumb_img.thumbnail((84, 52), Image.Resampling.LANCZOS)
        # Store compressed WebP bytes in RAM to cut memory usage by ~90% (#36)
        buf = io.BytesIO()
        img.convert("RGB").save(buf, format="WEBP", quality=92, method=2)
        entry = {
            "bytes": buf.getvalue(),
            "thumb": pil_to_qpixmap(thumb_img),
            "app": app_name,
            "size": f"{img.width}×{img.height}",
            "time": datetime.now().strftime("%H:%M:%S"),
        }
        self._capture_history.insert(0, entry)
        del self._capture_history[20:]
        self._refresh_history_ui()

    def _decode_history_image(self, entry: dict) -> Image.Image:
        return Image.open(io.BytesIO(entry["bytes"])).convert("RGB")

    def _clear_history(self) -> None:
        self._capture_history.clear()
        self._refresh_history_ui()

    def _delete_history_item(self, idx: int) -> None:
        if 0 <= idx < len(self._capture_history):
            self._capture_history.pop(idx)
            self._refresh_history_ui()

    def _refresh_history_ui(self) -> None:
        if not hasattr(self, "history_list_lay"):
            return
        self.history_title_lbl.setText(f"撮影履歴 ({len(self._capture_history)}/20)")
        while self.history_list_lay.count() > 0:
            it = self.history_list_lay.takeAt(0)
            w = it.widget()
            if w is not None:
                w.deleteLater()

        query = self.history_search_edit.text().strip().lower() if hasattr(self, "history_search_edit") else ""
        filtered = [
            (idx, e)
            for idx, e in enumerate(self._capture_history)
            if not query or query in str(e.get("app", "")).lower() or query in str(e.get("time", "")).lower()
        ]

        if not filtered:
            empty = QLabel("一致する撮影履歴がありません" if query else "まだ撮影履歴がありません")
            empty.setAlignment(Qt.AlignmentFlag.AlignCenter)
            empty.setStyleSheet("color: #64748b; font-size: 11px; padding: 18px;")
            self.history_list_lay.addWidget(empty)
            self.history_list_lay.addStretch()
            return

        for idx, entry in filtered:
            row_card = QFrame()
            row_card.setObjectName("historyRowCard")
            rl = QHBoxLayout(row_card)
            rl.setContentsMargins(6, 4, 6, 4)
            rl.setSpacing(6)

            th_lbl = QLabel()
            th_lbl.setFixedSize(56, 36)
            th_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
            th_lbl.setPixmap(
                entry["thumb"].scaled(
                    56, 36, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation
                )
            )
            th_lbl.setStyleSheet("border: none; background: rgba(0,0,0,70); border-radius: 4px;")
            rl.addWidget(th_lbl)

            info_lbl = QLabel(f"<b>{entry['app']}</b><br><span style='color:#94a3b8;'>{entry['time']} · {entry['size']}</span>")
            info_lbl.setStyleSheet("border: none; background: transparent; font-size: 11px;")
            rl.addWidget(info_lbl, 1)

            btn_open = QPushButton("編集")
            btn_open.setFixedHeight(24)
            btn_open.setStyleSheet("QPushButton { font-size: 11px; padding: 2px 8px; }")
            btn_open.clicked.connect(lambda _c=False, i=idx: self._reopen_history_item(i))
            rl.addWidget(btn_open)

            btn_copy = QPushButton("コピー")
            btn_copy.setFixedHeight(24)
            btn_copy.setStyleSheet("QPushButton { font-size: 11px; padding: 2px 8px; }")
            btn_copy.clicked.connect(lambda _c=False, i=idx: self._copy_history_item(i))
            rl.addWidget(btn_copy)

            btn_del = QPushButton("×")
            btn_del.setFixedSize(22, 24)
            btn_del.setToolTip("この履歴を削除")
            btn_del.setStyleSheet("QPushButton { font-size: 11px; padding: 0; }")
            btn_del.clicked.connect(lambda _c=False, i=idx: self._delete_history_item(i))
            rl.addWidget(btn_del)

            self.history_list_lay.addWidget(row_card)

        self.history_list_lay.addStretch()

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
            if button is not None and shiboken6.isValid(button):
                orig = button.text()
                button.setText("✓ コピー済み")

                def _restore() -> None:
                    if shiboken6.isValid(button):
                        button.setText(orig)

                QTimer.singleShot(1400, target, _restore)

    def _apply_dock_layout(self, dock: bool, restore_pos: bool) -> None:
        if hasattr(self, "_resize_helper"):
            self._resize_helper.set_enabled(not dock)
        if dock:
            self.stack.setCurrentIndex(1)
            self.setMinimumSize(390, 92)
            self.resize(410, 94)
        else:
            self.stack.setCurrentIndex(0)
            self.setMinimumSize(500, 410)
            geoms = self.config.get("window_geometries", {})
            saved = geoms.get("launcher") if isinstance(geoms, dict) else None
            if restore_pos and isinstance(saved, dict) and all(k in saved for k in ("x", "y", "w", "h")):
                cand = QRect(int(saved["x"]), int(saved["y"]), max(500, int(saved["w"])), max(410, int(saved["h"])))
                if any(s.availableGeometry().intersects(cand) for s in QApplication.screens()):
                    self.setGeometry(cand)
                    return
            self.resize(510, 420)

    def _save_launcher_geometry(self) -> None:
        if self.btn_dock_mode.isChecked():
            return
        g = self.geometry()
        geoms = dict(self.config.get("window_geometries", {}) or {})
        geoms["launcher"] = {"x": g.x(), "y": g.y(), "w": g.width(), "h": g.height()}
        self.config.set("window_geometries", geoms, auto_save=True)

    def dragEnterEvent(self, event: QDragEnterEvent) -> None:
        if event.mimeData().hasUrls():
            for url in event.mimeData().urls():
                if url.isLocalFile() and Path(url.toLocalFile()).suffix.lower() in (
                    ".png", ".jpg", ".jpeg", ".webp", ".bmp",
                ):
                    event.acceptProposedAction()
                    if hasattr(self, "_drop_overlay"):
                        self._drop_overlay.show_over_parent()
                    return

    def dragLeaveEvent(self, event) -> None:
        if hasattr(self, "_drop_overlay"):
            self._drop_overlay.hide()
        super().dragLeaveEvent(event)

    def dropEvent(self, event: QDropEvent) -> None:
        if hasattr(self, "_drop_overlay"):
            self._drop_overlay.hide()
        for url in event.mimeData().urls():
            if not url.isLocalFile():
                continue
            p = Path(url.toLocalFile())
            if p.suffix.lower() in (".png", ".jpg", ".jpeg", ".webp", ".bmp"):
                try:
                    img = Image.open(p).convert("RGB")
                    self._open_editor(img, p.stem)
                except Exception as exc:
                    QMessageBox.warning(self, "画像読込エラー", str(exc))

    def open_from_clipboard(self) -> None:
        qimg = QApplication.clipboard().image()
        if qimg.isNull():
            GlassToast(self, "クリップボードに画像がありません")
            return
        qimg = qimg.convertToFormat(qimg.Format.Format_RGBA8888)
        ptr = qimg.constBits()
        img = Image.frombytes("RGBA", (qimg.width(), qimg.height()), bytes(ptr)).convert("RGB")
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
        act_set = QAction("設定...", self)
        act_set.triggered.connect(self.open_settings)
        act_quit = QAction("終了", self)
        act_quit.triggered.connect(self.quit_app)

        for a in (act_show, act_cap, act_rep, act_scroll, act_rec, act_ocr, act_qr):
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
        self._register_hotkeys_with_feedback(show_toast=False)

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
        event.ignore()
        self.hide()
        if not self._tray_notified:
            self._tray_notified = True
            self.tray.showMessage(
                APP_NAME,
                "システムトレイに常駐しています。ホットキーまたはトレイアイコンから撮影できます。",
                QSystemTrayIcon.MessageIcon.Information,
                2000,
            )

    def _set_tray_badge(self, color_hex: str | None) -> None:
        """Overlay a colored status dot on the tray icon (red=recording, blue=countdown, None=normal #21)."""
        if not hasattr(self, "tray"):
            return
        if not color_hex:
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

    def quit_app(self) -> None:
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
                return

        self._overlay_launch_timer.stop()
        if self._active_overlay is not None:
            self._active_overlay.cancel()
        self._cancel_countdown()
        if self._scroll_worker is not None:
            self._scroll_worker.stop_event.set()
        if self._rec_worker is not None:
            self._rec_worker.stop_event.set()
        for t in (self._scroll_thread, self._rec_thread, self._ocr_thread):
            if t is not None and t.isRunning():
                t.quit()
                t.wait(3000)
        self._save_launcher_geometry()
        self._hotkey_filter.unregister_all()
        self.tray.hide()
        QApplication.quit()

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
        dlg = QDialog(owner)
        dlg.setWindowTitle(f"撮影履歴 ({len(self._capture_history)}/20)")
        dlg.resize(460, 420)
        lay = QVBoxLayout(dlg)
        lay.setContentsMargins(12, 10, 12, 10)
        lay.setSpacing(8)

        hdr = QHBoxLayout()
        hdr_lbl = QLabel(f"最近の撮影履歴 ({len(self._capture_history)}/20)")
        hdr_lbl.setObjectName("sectionTitle")
        hdr.addWidget(hdr_lbl)
        hdr.addStretch()

        search_edit = QLineEdit()
        search_edit.setPlaceholderText("アプリ名・時刻で絞り込み...")
        search_edit.setFixedHeight(26)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        host = QWidget()
        host.setStyleSheet("background: transparent;")
        list_lay = QVBoxLayout(host)
        list_lay.setContentsMargins(0, 0, 0, 0)
        list_lay.setSpacing(5)
        scroll.setWidget(host)

        def _populate() -> None:
            hdr_lbl.setText(f"最近の撮影履歴 ({len(self._capture_history)}/20)")
            dlg.setWindowTitle(f"撮影履歴 ({len(self._capture_history)}/20)")
            while list_lay.count() > 0:
                it = list_lay.takeAt(0)
                w = it.widget()
                if w is not None:
                    w.deleteLater()
            q = search_edit.text().strip().lower()
            filtered = [
                (i, e)
                for i, e in enumerate(self._capture_history)
                if not q or q in str(e.get("app", "")).lower() or q in str(e.get("time", "")).lower()
            ]
            if not filtered:
                empty = QLabel("一致する撮影履歴がありません" if q else "まだ撮影履歴がありません")
                empty.setAlignment(Qt.AlignmentFlag.AlignCenter)
                empty.setStyleSheet("color: #94a3b8; font-size: 12px; padding: 28px;")
                list_lay.addWidget(empty)
                list_lay.addStretch()
                return
            for idx, entry in filtered:
                card = QFrame()
                card.setObjectName("historyRowCard")
                rl = QHBoxLayout(card)
                rl.setContentsMargins(8, 6, 8, 6)
                rl.setSpacing(6)

                th = QLabel()
                th.setFixedSize(64, 40)
                th.setAlignment(Qt.AlignmentFlag.AlignCenter)
                th.setPixmap(
                    entry["thumb"].scaled(
                        64, 40, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation
                    )
                )
                th.setStyleSheet("border: none; background: rgba(0,0,0,70); border-radius: 4px;")
                rl.addWidget(th)

                info = QLabel(
                    f"<b>{entry['app']}</b><br><span style='color:#94a3b8;'>{entry['time']} · {entry['size']}</span>"
                )
                info.setStyleSheet("border: none; background: transparent; font-size: 11.5px;")
                rl.addWidget(info, 1)

                b_open = QPushButton("編集")
                b_open.setObjectName("primaryBtn")
                b_open.setFixedHeight(26)
                b_open.setStyleSheet("QPushButton { font-size: 11px; padding: 2px 10px; }")
                b_open.clicked.connect(lambda _c=False, i=idx: (dlg.accept(), self._reopen_history_item(i)))
                rl.addWidget(b_open)

                b_copy = QPushButton("コピー")
                b_copy.setFixedHeight(26)
                b_copy.setStyleSheet("QPushButton { font-size: 11px; padding: 2px 10px; }")
                b_copy.clicked.connect(
                    lambda _c=False, i=idx, btn=b_copy: self._copy_history_item(i, toast_parent=dlg, button=btn)
                )
                rl.addWidget(b_copy)

                b_del = QPushButton("×")
                b_del.setFixedSize(24, 26)
                b_del.setToolTip("この履歴を削除")
                b_del.setStyleSheet("QPushButton { font-size: 11px; padding: 0; }")
                b_del.clicked.connect(lambda _c=False, i=idx: (self._delete_history_item(i), _populate()))
                rl.addWidget(b_del)

                list_lay.addWidget(card)
            list_lay.addStretch()

        search_edit.textChanged.connect(lambda _t: _populate())

        btn_clear = QPushButton("履歴クリア")
        btn_clear.setFixedHeight(24)
        btn_clear.setStyleSheet("QPushButton { font-size: 11px; padding: 2px 8px; }")
        btn_clear.clicked.connect(lambda: (self._clear_history(), _populate()))
        hdr.addWidget(btn_clear)

        lay.addLayout(hdr)
        lay.addWidget(search_edit)
        lay.addWidget(scroll, 1)

        btn_close = QPushButton("閉じる")
        btn_close.clicked.connect(dlg.accept)
        foot = QHBoxLayout()
        foot.addStretch()
        foot.addWidget(btn_close)
        lay.addLayout(foot)

        _populate()
        enable_clear_window(dlg, mode="acrylic")
        dlg.exec()

    def open_settings(self, parent_widget: QWidget | None = None) -> None:
        owner = parent_widget if isinstance(parent_widget, QWidget) else self
        dlg = SettingsDialog(self.config, owner)
        if dlg.exec() == QDialog.DialogCode.Accepted:
            toast_parent = owner if shiboken6.isValid(owner) else self
            self._register_hotkeys_with_feedback(show_toast=True, toast_parent=toast_parent)
            self.refresh_theme_icons()
            for ed in list(self._editors):
                if shiboken6.isValid(ed):
                    ed.reload_presets()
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
        vcap = capture_virtual_screen()
        uia_snap = collect_ui_elements()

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

    def _on_overlay_cancelled(self) -> None:
        self._active_overlay = None
        self._pending_delay = 0
        self._pending_region = None
        self._restore_hidden_editor()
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
        if self._ocr_thread is not None and self._ocr_thread.isRunning():
            return
        lang_val = str(self.config.get("ocr_language", "auto"))
        lang_tag = None if lang_val == "auto" else lang_val

        self._ocr_thread = QThread(self)
        self._ocr_worker = _OcrWorker(img, lang_tag=lang_tag, task_kind="quick")
        self._ocr_worker.moveToThread(self._ocr_thread)
        self._ocr_worker.finished.connect(self._on_quick_ocr_finished, Qt.ConnectionType.QueuedConnection)
        self._ocr_thread.started.connect(self._ocr_worker.run)
        self._ocr_thread.start()

    def _on_quick_ocr_finished(self, res, _task_kind: str) -> None:
        if self._ocr_thread is not None:
            t = self._ocr_thread
            self._ocr_thread = None
            t.quit()
            t.wait(3000)
            t.deleteLater()
        if self._ocr_worker is not None:
            w = self._ocr_worker
            self._ocr_worker = None
            w.deleteLater()

        self._restore_hidden_editor()
        if res.error:
            QMessageBox.warning(self, "OCRエラー", res.error)
            return
        if not res.full_text.strip():
            QMessageBox.information(self, "OCR", "テキストが検出されませんでした。")
            return
        QApplication.clipboard().setText(res.full_text)
        dlg = OcrResultDialog(res, self)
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
        if self._scroll_thread is not None and self._scroll_thread.isRunning():
            return

        self._scroll_thread = QThread(self)
        self._scroll_worker = _ScrollCaptureWorker(
            region=region,
            app_name=app_name,
            max_pages=int(self.config.get("scroll_max_pages", 25)),
            delay_ms=int(self.config.get("scroll_delay_ms", 280)),
            wheel_clicks=int(self.config.get("scroll_wheel_clicks", -5)),
            auto_focus=bool(self.config.get("scroll_auto_focus", True)),
        )
        self._scroll_worker.moveToThread(self._scroll_thread)

        self._scroll_dialog = _ScrollProgressDialog(self._scroll_worker.stop_event.set)
        scr = QApplication.primaryScreen().availableGeometry()
        self._scroll_dialog.move(scr.right() - 320, scr.top() + 24)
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
            self._restore_hidden_editor()
            QMessageBox.warning(self, "スクロール撮影エラー", err)
            return
        if img is not None:
            self._open_editor(img, app_name)
        else:
            self._restore_hidden_editor()

    def _start_screen_record(self, region: Rect, app_name: str) -> None:
        if self._rec_thread is not None and self._rec_thread.isRunning():
            return

        self._rec_guide = _CaptureFrameGuide(region, color="#f87171", pulse=True, show_rec_badge=True)
        self._rec_guide.show_over_region()
        self._set_tray_badge("#ef4444")

        self._rec_thread = QThread(self)
        self._rec_worker = _RecordWorker(
            region=region,
            app_name=app_name,
            save_dir=str(self.config.get("save_dir")),
            pattern=str(self.config.get("filename_pattern", "{date}_{time}_{app}")),
            max_duration_sec=float(self.config.get("record_duration_sec", 8)),
            fps=int(self.config.get("record_fps", 10)),
            fmt=str(self.config.get("record_format", "webp")),
            subfolder_mode=str(self.config.get("subfolder_mode", "none")),
        )
        self._rec_worker.moveToThread(self._rec_thread)

        self._rec_dialog = _ScrollProgressDialog(
            self._rec_worker.stop_event.set,
            title="短尺録画中 (MP4/WebP/GIF)",
            stop_label="録画を停止して保存",
        )
        scr = QApplication.primaryScreen().availableGeometry()
        self._rec_dialog.move(scr.right() - 320, scr.top() + 24)
        self._rec_dialog.show()

        self._rec_worker.progress.connect(
            self._rec_dialog.update_record_progress,
            Qt.ConnectionType.QueuedConnection,
        )
        self._rec_worker.progress.connect(
            self._rec_guide.set_elapsed,
            Qt.ConnectionType.QueuedConnection,
        )
        self._rec_worker.encoding.connect(
            self._rec_dialog.set_encoding_state,
            Qt.ConnectionType.QueuedConnection,
        )
        self._rec_worker.finished.connect(
            self._on_record_finished,
            Qt.ConnectionType.QueuedConnection,
        )
        self._rec_thread.started.connect(self._rec_worker.run)
        self._rec_thread.start()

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
        if self._rec_thread is not None:
            t = self._rec_thread
            self._rec_thread = None
            t.quit()
            t.wait(5000)
            t.deleteLater()
        if self._rec_worker is not None:
            w = self._rec_worker
            self._rec_worker = None
            w.deleteLater()

        self._set_tray_badge(None)
        self._restore_hidden_editor()
        if err:
            QMessageBox.warning(self, "録画エラー", err)
            return
        if saved_path:
            # Copy both file URL (so Ctrl+V pastes the video file into Discord/Explorer) and path text
            mime = QMimeData()
            mime.setUrls([QUrl.fromLocalFile(saved_path)])
            mime.setText(saved_path)
            QApplication.clipboard().setMimeData(mime)
            dlg = _RecordDoneDialog(Path(saved_path), None)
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
