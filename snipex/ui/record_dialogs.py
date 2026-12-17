from __future__ import annotations

import os
import subprocess
import tempfile
import threading
import time
from pathlib import Path

from PIL import Image
import shiboken6
from PySide6.QtCore import QBuffer, QIODevice, QObject, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QMovie, QPainter, QPixmap
from PySide6.QtWidgets import (
    QApplication,
    QComboBox,
    QDialog,
    QDoubleSpinBox,
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from ..audio_capture import WasapiLoopbackWavRecorder, get_wasapi_loopback_info
from ..screen_recorder import (
    compress_video_to_target_mb,
    convert_recording_format,
    load_recording_frames,
    probe_video_duration,
    record_region_frames,
    save_animation,
    trim_video_ffmpeg,
)
from ..scroll_capture import run_scroll_capture
from ..win32_utils import Rect
from .clipboard_utils import copy_file_to_clipboard
from .theme import enable_clear_window, fade_in_dialog, pil_to_qpixmap
from .widgets import GlassToast
from .worker_utils import BackgroundTaskRunner


class _ScrollCaptureWorker(QObject):
    progress = Signal(int, int)
    preview = Signal(object)  # PIL.Image thumbnail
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
                preview_cb=lambda img: self.preview.emit(img),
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
        ffmpeg_path: str = "",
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
        self.ffmpeg_path = ffmpeg_path
        self.stop_event = threading.Event()

    def run(self) -> None:
        audio_rec: WasapiLoopbackWavRecorder | None = None
        wav_path: Path | None = None
        try:
            if self.fmt.lower() == "mp4":
                dev = get_wasapi_loopback_info()
                if dev is not None:
                    tmp_wav = Path(tempfile.gettempdir()) / f"snipex_rec_{int(time.time() * 1000)}.wav"
                    rec = WasapiLoopbackWavRecorder(dev, tmp_wav)
                    if rec.start():
                        audio_rec = rec

            stats: dict[str, float] = {}
            frames = record_region_frames(
                self.region,
                max_duration_sec=self.max_duration_sec,
                fps=self.fps,
                stop_event=self.stop_event,
                progress_cb=lambda el, mx, cnt: self.progress.emit(el, mx, cnt),
                stats_out=stats,
            )
            if audio_rec is not None:
                wav_path = audio_rec.stop()
                audio_rec = None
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
                audio_wav_path=wav_path,
                ffmpeg_path=self.ffmpeg_path,
            )
            self.finished.emit(str(out_path), "")
        except Exception as exc:
            self.finished.emit("", str(exc))
        finally:
            if audio_rec is not None:
                wav_path = audio_rec.stop()
            if wav_path is not None:
                try:
                    wav_path.unlink()
                except OSError:
                    pass


class _ReplaySaveWorker(QObject):
    finished = Signal(str, str)  # (saved_path_str, error_str)

    def __init__(
        self,
        manager,
        save_dir: str,
        pattern: str,
        subfolder_mode: str = "none",
        app_name: str = "Replay",
        override_duration_sec: int | None = None,
    ) -> None:
        super().__init__()
        self._manager = manager
        self._save_dir = save_dir
        self._pattern = pattern
        self._subfolder_mode = subfolder_mode
        self._app_name = app_name
        self._override_duration_sec = override_duration_sec

    def run(self) -> None:
        try:
            out_path = self._manager.save_replay(
                save_dir=self._save_dir,
                pattern=self._pattern,
                subfolder_mode=self._subfolder_mode,
                app_name=self._app_name,
                override_duration_sec=self._override_duration_sec,
            )
            self.finished.emit(str(out_path), "")
        except Exception as exc:
            self.finished.emit("", str(exc))


class _ScrollProgressDialog(QDialog):
    def __init__(
        self,
        stop_cb,
        title: str = "スクロール撮影中...",
        stop_label: str = "ここで終了して結合する",
        parent: QWidget | None = None,
        *,
        show_preview: bool = False,
    ) -> None:
        super().__init__(
            parent,
            Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Tool
            | Qt.WindowType.WindowDoesNotAcceptFocus,
        )
        self._stop_cb = stop_cb
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        self.setWindowTitle(title)
        self.setFixedSize(308, 208 if show_preview else 108)
        lay = QVBoxLayout(self)
        lay.setSpacing(6)
        self.lbl = QLabel(f"{title} (準備中)")
        lay.addWidget(self.lbl)
        self.preview_lbl: QLabel | None = None
        if show_preview:
            self.preview_lbl = QLabel("最新ページを待機中...")
            self.preview_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
            self.preview_lbl.setFixedHeight(92)
            self.preview_lbl.setStyleSheet(
                "background-color: rgba(15, 23, 42, 180); border: 1px solid rgba(148, 163, 184, 70); "
                "border-radius: 6px; font-size: 11px; color: #94a3b8;"
            )
            lay.addWidget(self.preview_lbl)
        self.btn_stop = QPushButton(stop_label)
        self.btn_stop.setObjectName("dangerBtn")
        self.btn_stop.clicked.connect(self._on_stop_clicked)
        lay.addWidget(self.btn_stop)
        enable_clear_window(self, mode="acrylic")
        fade_in_dialog(self)

    def update_preview(self, pil_img) -> None:
        if self.preview_lbl is None or pil_img is None or not shiboken6.isValid(self.preview_lbl):
            return
        pm = pil_to_qpixmap(pil_img).scaled(
            276, 86, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation
        )
        self.preview_lbl.setPixmap(pm)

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


class _ConvertRecordingWorker(QObject):
    finished = Signal(str, str, str)  # (new_path_str, target_fmt, error_str)

    def __init__(self, saved_path: Path, target_fmt: str) -> None:
        super().__init__()
        self._saved_path = saved_path
        self._target_fmt = target_fmt

    def run(self) -> None:
        try:
            new_path = convert_recording_format(self._saved_path, self._target_fmt)
            self.finished.emit(str(new_path), self._target_fmt, "")
        except Exception as exc:
            self.finished.emit("", self._target_fmt, str(exc))


class _TrimVideoWorker(QObject):
    finished = Signal(str, str)  # (out_path_str, error_str)

    def __init__(self, saved_path: Path, start_sec: float, end_sec: float, ffmpeg_path: str = "") -> None:
        super().__init__()
        self._saved_path = saved_path
        self._start_sec = start_sec
        self._end_sec = end_sec
        self._ffmpeg_path = ffmpeg_path

    def run(self) -> None:
        try:
            out_path = trim_video_ffmpeg(
                self._saved_path,
                self._start_sec,
                self._end_sec,
                ffmpeg_path=self._ffmpeg_path,
            )
            self.finished.emit(str(out_path), "")
        except Exception as exc:
            self.finished.emit("", str(exc))


class _CompressVideoWorker(QObject):
    finished = Signal(str, bool, float, str)  # (out_path_str, was_compressed, target_mb, error_str)

    def __init__(self, saved_path: Path, target_mb: float, ffmpeg_path: str = "") -> None:
        super().__init__()
        self._saved_path = saved_path
        self._target_mb = float(target_mb)
        self._ffmpeg_path = ffmpeg_path

    def run(self) -> None:
        try:
            out_path, compressed = compress_video_to_target_mb(
                self._saved_path,
                target_mb=self._target_mb,
                ffmpeg_path=self._ffmpeg_path,
            )
            self.finished.emit(str(out_path), compressed, self._target_mb, "")
        except Exception as exc:
            self.finished.emit("", False, self._target_mb, str(exc))


class _TrimTimelineBar(QWidget):
    """Visual playback position & trim range timeline bar for _RecordDoneDialog (#21)."""

    seek_requested = Signal(float)  # ratio 0.0..1.0

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setFixedHeight(18)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self._progress = 0.0
        self._trim_start = 0.0
        self._trim_end = 1.0
        self._has_trim = False
        self._dragging = False

    def set_progress(self, ratio: float) -> None:
        self._progress = max(0.0, min(1.0, float(ratio)))
        self.update()

    def set_trim_range(self, start_ratio: float, end_ratio: float) -> None:
        self._has_trim = True
        self._trim_start = max(0.0, min(1.0, float(start_ratio)))
        self._trim_end = max(self._trim_start, min(1.0, float(end_ratio)))
        self.update()

    def _emit_seek(self, x: float) -> None:
        w = max(1, self.width() - 12)
        ratio = max(0.0, min(1.0, (x - 6.0) / w))
        self._progress = ratio
        self.update()
        self.seek_requested.emit(ratio)

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self._dragging = True
            self._emit_seek(event.position().x())

    def mouseMoveEvent(self, event) -> None:
        if self._dragging:
            self._emit_seek(event.position().x())

    def mouseReleaseEvent(self, event) -> None:
        self._dragging = False

    def paintEvent(self, _event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        w = self.width()
        h = self.height()
        pad = 6
        track_w = max(1, w - pad * 2)
        track_y = h // 2 - 3
        track_h = 6

        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(148, 163, 184, 55))
        p.drawRoundedRect(pad, track_y, track_w, track_h, 3, 3)

        if self._has_trim:
            rx0 = pad + int(round(self._trim_start * track_w))
            rx1 = pad + int(round(self._trim_end * track_w))
            p.setBrush(QColor(56, 189, 248, 175))
            p.drawRoundedRect(rx0, track_y, max(4, rx1 - rx0), track_h, 3, 3)

        hx = pad + int(round(self._progress * track_w))
        p.setBrush(QColor("#f8fafc"))
        p.drawEllipse(hx - 5, h // 2 - 5, 10, 10)
        p.end()


class _RecordDoneDialog(QDialog):
    """Quick action dialog with mini animated preview, timeline, frame export, and async conversion/trim."""

    def __init__(
        self,
        saved_path: Path,
        parent: QWidget | None = None,
        *,
        allow_convert: bool = True,
        ffmpeg_path: str = "",
        on_open_in_editor=None,
    ) -> None:
        super().__init__(parent)
        self.saved_path = saved_path
        self._allow_convert = allow_convert
        self._ffmpeg_path = ffmpeg_path
        self._on_open_in_editor = on_open_in_editor
        self._closed = False
        self._movie: QMovie | None = None
        self._mp4_frames: list[QPixmap] = []
        self._mp4_pil_frames: list[Image.Image] = []
        self._mp4_idx = 0
        self._mp4_timer: QTimer | None = None
        self._video_duration = 0.0
        self._task_runner = BackgroundTaskRunner(self)
        self._active_action_btn: QPushButton | None = None

        self.setWindowTitle("録画保存完了")
        self.resize(520, 415)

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

        self.timeline_bar = _TrimTimelineBar(self)
        self.timeline_bar.setToolTip("クリックまたはドラッグでプレビュー位置をシーク")
        self.timeline_bar.seek_requested.connect(self._on_timeline_seek)
        self.timeline_bar.setVisible(False)
        lay.addWidget(self.timeline_bar)

        QTimer.singleShot(0, self._init_preview)

        # One-click cross-format conversion row (disabled for long replay MP4s)
        if allow_convert:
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

        # Lossless MP4 trim controls (#17, #21, #29)
        if saved_path.suffix.lower() == ".mp4":
            dur = probe_video_duration(saved_path)
            self._video_duration = dur
            if dur >= 0.5:
                self.timeline_bar.setVisible(True)
                self.timeline_bar.set_trim_range(0.0, 1.0)
                trim_row = QHBoxLayout()
                trim_row.setSpacing(6)
                t_lbl = QLabel(f"トリム ({dur:.1f}s):")
                t_lbl.setStyleSheet("font-size: 11px; color: #94a3b8;")
                self.trim_start_spin = QDoubleSpinBox()
                self.trim_start_spin.setRange(0.0, max(0.0, dur - 0.2))
                self.trim_start_spin.setSingleStep(0.5)
                self.trim_start_spin.setDecimals(1)
                self.trim_start_spin.setSuffix("s")
                self.trim_start_spin.setFixedWidth(72)
                self.trim_end_spin = QDoubleSpinBox()
                self.trim_end_spin.setRange(0.2, dur)
                self.trim_end_spin.setSingleStep(0.5)
                self.trim_end_spin.setDecimals(1)
                self.trim_end_spin.setSuffix("s")
                self.trim_end_spin.setValue(dur)
                self.trim_end_spin.setFixedWidth(72)
                self.trim_start_spin.valueChanged.connect(self._on_trim_spin_changed)
                self.trim_end_spin.valueChanged.connect(self._on_trim_spin_changed)
                btn_trim = QPushButton("無劣化カット保存")
                btn_trim.setFixedHeight(26)
                btn_trim.setStyleSheet("QPushButton { font-size: 11px; padding: 2px 10px; }")
                btn_trim.clicked.connect(lambda: self._trim_mp4(btn_trim))
                trim_row.addWidget(t_lbl)
                trim_row.addWidget(self.trim_start_spin)
                trim_row.addWidget(QLabel("〜"))
                trim_row.addWidget(self.trim_end_spin)
                trim_row.addWidget(btn_trim)
                trim_row.addStretch()
                lay.addLayout(trim_row)

            # Target file-size compression row (Discord 10MB / 8MB / 25MB / 5MB #16)
            comp_row = QHBoxLayout()
            comp_row.setSpacing(6)
            cur_mb = saved_path.stat().st_size / (1024.0 * 1024.0) if saved_path.is_file() else 0.0
            c_lbl = QLabel(f"サイズ圧縮 (現在 {cur_mb:.1f} MB):")
            c_lbl.setStyleSheet("font-size: 11px; color: #94a3b8;")
            self.target_mb_combo = QComboBox()
            self.target_mb_combo.setFixedHeight(26)
            for clbl, cmb in (
                ("Discord (10MB以下)", 10.0),
                ("Discord旧枠 (8MB以下)", 8.0),
                ("超軽量 (5MB以下)", 5.0),
                ("シェア用 (25MB以下)", 25.0),
            ):
                self.target_mb_combo.addItem(clbl, cmb)
            btn_comp = QPushButton("圧縮して保存")
            btn_comp.setFixedHeight(26)
            btn_comp.setStyleSheet("QPushButton { font-size: 11px; padding: 2px 10px; }")
            btn_comp.clicked.connect(lambda: self._compress_mp4(btn_comp))
            comp_row.addWidget(c_lbl)
            comp_row.addWidget(self.target_mb_combo)
            comp_row.addWidget(btn_comp)
            comp_row.addStretch()
            lay.addLayout(comp_row)

        row = QHBoxLayout()
        btn_play = QPushButton("外部アプリで再生")
        btn_play.setObjectName("primaryBtn")
        btn_play.clicked.connect(self._open_file)

        self.btn_edit_frame = QPushButton("現在フレームを編集")
        self.btn_edit_frame.setToolTip("現在表示中のフレームを静止画としてエディタで開きます")
        self.btn_edit_frame.setVisible(callable(self._on_open_in_editor))
        self.btn_edit_frame.clicked.connect(self._open_current_frame_in_editor)

        btn_folder = QPushButton("フォルダを開く")
        btn_folder.clicked.connect(self._open_folder)

        btn_close = QPushButton("閉じる")
        btn_close.clicked.connect(self.accept)

        row.addWidget(btn_play)
        row.addWidget(self.btn_edit_frame)
        row.addWidget(btn_folder)
        row.addStretch()
        row.addWidget(btn_close)
        lay.addLayout(row)
        enable_clear_window(self, mode="acrylic")
        fade_in_dialog(self)

    def _on_trim_spin_changed(self) -> None:
        if self._video_duration <= 0 or not hasattr(self, "trim_start_spin") or not hasattr(self, "trim_end_spin"):
            return
        s0 = float(self.trim_start_spin.value())
        s1 = float(self.trim_end_spin.value())
        if s0 >= s1 - 0.1:
            if self.sender() is self.trim_start_spin:
                self.trim_end_spin.blockSignals(True)
                self.trim_end_spin.setValue(min(self._video_duration, s0 + 0.2))
                self.trim_end_spin.blockSignals(False)
                s1 = float(self.trim_end_spin.value())
            else:
                self.trim_start_spin.blockSignals(True)
                self.trim_start_spin.setValue(max(0.0, s1 - 0.2))
                self.trim_start_spin.blockSignals(False)
                s0 = float(self.trim_start_spin.value())
        self.timeline_bar.set_trim_range(s0 / self._video_duration, s1 / self._video_duration)

    def _on_timeline_seek(self, ratio: float) -> None:
        if self._mp4_frames:
            idx = max(0, min(len(self._mp4_frames) - 1, int(round(ratio * (len(self._mp4_frames) - 1)))))
            self._mp4_idx = idx
            self.preview_lbl.setPixmap(self._mp4_frames[idx])
        elif self._movie is not None and self._movie.frameCount() > 1:
            idx = max(0, min(self._movie.frameCount() - 1, int(round(ratio * (self._movie.frameCount() - 1)))))
            self._movie.jumpToFrame(idx)

    def _init_preview(self) -> None:
        if self._closed or not shiboken6.isValid(self) or not self.isVisible():
            return
        ext = self.saved_path.suffix.lstrip(".").lower()
        try:
            if ext in ("gif", "webp"):
                movie = QMovie(str(self.saved_path))
                if movie.isValid():
                    movie.jumpToFrame(0)
                    orig_sz = movie.currentImage().size()
                    if not orig_sz.isValid():
                        orig_sz = movie.frameRect().size()
                    if orig_sz.isValid() and orig_sz.width() > 0 and orig_sz.height() > 0:
                        if orig_sz.width() > 420 or orig_sz.height() > 176:
                            scaled_sz = orig_sz.scaled(420, 176, Qt.AspectRatioMode.KeepAspectRatio)
                        else:
                            scaled_sz = orig_sz
                        movie.setScaledSize(scaled_sz)
                    self._movie = movie
                    self.preview_lbl.setMovie(movie)
                    movie.start()
                    return
            max_f = 45 if self._allow_convert else 15
            frames, fps = load_recording_frames(self.saved_path, max_frames=max_f)
            if frames:
                self._mp4_pil_frames = list(frames)
                for f in frames:
                    pm = pil_to_qpixmap(f).scaled(
                        420, 176, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation
                    )
                    self._mp4_frames.append(pm)
                self.preview_lbl.setPixmap(self._mp4_frames[0])
                if len(self._mp4_frames) > 1:
                    self.timeline_bar.setVisible(True)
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
        if len(self._mp4_frames) > 1:
            self.timeline_bar.set_progress(self._mp4_idx / float(len(self._mp4_frames) - 1))

    def capture_current_frame(self) -> Image.Image | None:
        if self._mp4_pil_frames:
            idx = max(0, min(len(self._mp4_pil_frames) - 1, self._mp4_idx))
            return self._mp4_pil_frames[idx].copy()
        if self._movie is not None:
            qimg = self._movie.currentImage()
            if not qimg.isNull():
                buf = QBuffer()
                buf.open(QIODevice.OpenModeFlag.WriteOnly)
                qimg.save(buf, "PNG")
                import io
                return Image.open(io.BytesIO(bytes(buf.data()))).convert("RGBA")
        frames, _fps = load_recording_frames(self.saved_path, max_frames=1)
        return frames[0].copy() if frames else None

    def _open_current_frame_in_editor(self) -> None:
        if not callable(self._on_open_in_editor):
            return
        img = self.capture_current_frame()
        if img is None:
            GlassToast(self, "フレームを取得できませんでした")
            return
        cb = self._on_open_in_editor
        name = f"{self.saved_path.stem}_frame"
        self.accept()
        cb(img, name)

    def _convert_to(self, target_fmt: str, btn: QPushButton) -> None:
        if self._task_runner.is_running:
            GlassToast(self, "別の処理を実行中です。完了までお待ちください。")
            return
        btn.setEnabled(False)
        btn.setText("変換中...")
        self._active_action_btn = btn
        worker = _ConvertRecordingWorker(self.saved_path, target_fmt)
        BackgroundTaskRunner.connect_queued(worker.finished, self._on_convert_finished)
        self._task_runner.start(worker)

    def _on_convert_finished(self, new_path_str: str, target_fmt: str, err: str) -> None:
        self._task_runner.cleanup()
        btn = self._active_action_btn
        self._active_action_btn = None
        if self._closed or not shiboken6.isValid(self):
            return
        if err:
            if btn is not None and shiboken6.isValid(btn):
                btn.setEnabled(True)
                btn.setText(f"{target_fmt.upper()} 変換")
            QMessageBox.warning(self, "変換エラー", err)
            return
        new_path = Path(new_path_str)
        copy_file_to_clipboard(new_path, include_text_path=True)
        if btn is not None and shiboken6.isValid(btn):
            btn.setText(f"✓ {target_fmt.upper()}保存済")
        GlassToast(self, f"{new_path.name} を保存＆コピーしました")

    def _stop_preview_and_tasks(self) -> None:
        self._closed = True
        if self._movie is not None:
            self._movie.stop()
        if self._mp4_timer is not None:
            self._mp4_timer.stop()
        self._task_runner.cleanup(wait_ms=1500)

    def done(self, result: int) -> None:
        self._stop_preview_and_tasks()
        super().done(result)

    def closeEvent(self, event) -> None:
        self._stop_preview_and_tasks()
        super().closeEvent(event)

    def _trim_mp4(self, btn: QPushButton) -> None:
        if self._task_runner.is_running:
            GlassToast(self, "別の処理を実行中です。完了までお待ちください。")
            return
        s0 = float(self.trim_start_spin.value())
        s1 = float(self.trim_end_spin.value())
        if s1 <= s0 + 0.1:
            QMessageBox.warning(self, "トリミングエラー", "終了時刻は開始時刻より 0.1 秒以上大きく指定してください。")
            return
        btn.setEnabled(False)
        btn.setText("カット中...")
        self._active_action_btn = btn
        worker = _TrimVideoWorker(self.saved_path, s0, s1, ffmpeg_path=self._ffmpeg_path)
        BackgroundTaskRunner.connect_queued(worker.finished, self._on_trim_finished)
        self._task_runner.start(worker)

    def _on_trim_finished(self, out_path_str: str, err: str) -> None:
        self._task_runner.cleanup()
        btn = self._active_action_btn
        self._active_action_btn = None
        if self._closed or not shiboken6.isValid(self):
            return
        if err:
            if btn is not None and shiboken6.isValid(btn):
                btn.setEnabled(True)
                btn.setText("無劣化カット保存")
            QMessageBox.warning(self, "トリミングエラー", err)
            return
        out_path = Path(out_path_str)
        copy_file_to_clipboard(out_path, include_text_path=True)
        if btn is not None and shiboken6.isValid(btn):
            btn.setText("✓ カット保存済")
        GlassToast(self, f"トリム保存完了（コピー済み）: {out_path.name}")

    def _compress_mp4(self, btn: QPushButton) -> None:
        if self._task_runner.is_running:
            GlassToast(self, "別の処理を実行中です。完了までお待ちください。")
            return
        target_mb = float(self.target_mb_combo.currentData() or 10.0)
        btn.setEnabled(False)
        btn.setText("圧縮中...")
        self._active_action_btn = btn
        worker = _CompressVideoWorker(self.saved_path, target_mb, ffmpeg_path=self._ffmpeg_path)
        BackgroundTaskRunner.connect_queued(worker.finished, self._on_compress_finished)
        self._task_runner.start(worker)

    def _on_compress_finished(self, out_path_str: str, was_compressed: bool, target_mb: float, err: str) -> None:
        self._task_runner.cleanup()
        btn = self._active_action_btn
        self._active_action_btn = None
        if self._closed or not shiboken6.isValid(self):
            return
        if err:
            if btn is not None and shiboken6.isValid(btn):
                btn.setEnabled(True)
                btn.setText("圧縮して保存")
            QMessageBox.warning(self, "動画圧縮エラー", err)
            return
        out_path = Path(out_path_str)
        out_mb = out_path.stat().st_size / (1024.0 * 1024.0) if out_path.is_file() else 0.0
        copy_file_to_clipboard(out_path, include_text_path=True)
        if btn is not None and shiboken6.isValid(btn):
            btn.setEnabled(True)
            btn.setText("圧縮して保存")
        if not was_compressed:
            GlassToast(self, f"すでに {target_mb:.0f}MB 以下です（現在 {out_mb:.1f} MB・コピー済み）")
        else:
            GlassToast(self, f"圧縮完了 ({out_mb:.1f} MB・コピー済み): {out_path.name}")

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
