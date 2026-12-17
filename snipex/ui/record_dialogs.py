from __future__ import annotations

import os
import subprocess
import tempfile
import threading
import time
from pathlib import Path

from PySide6.QtCore import QObject, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QMovie, QPixmap
from PySide6.QtWidgets import (
    QApplication,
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
        fade_in_dialog(self)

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


class _RecordDoneDialog(QDialog):
    """Quick action dialog with mini animated preview and optional one-click format conversion."""

    def __init__(self, saved_path: Path, parent: QWidget | None = None, *, allow_convert: bool = True) -> None:
        super().__init__(parent)
        self.saved_path = saved_path
        self._allow_convert = allow_convert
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

        # Lossless MP4 trim controls (#17)
        if saved_path.suffix.lower() == ".mp4":
            dur = probe_video_duration(saved_path)
            if dur >= 0.5:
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
        fade_in_dialog(self)

    def _init_preview(self) -> None:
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
            copy_file_to_clipboard(new_path, include_text_path=True)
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

    def _trim_mp4(self, btn: QPushButton) -> None:
        s0 = float(self.trim_start_spin.value())
        s1 = float(self.trim_end_spin.value())
        btn.setEnabled(False)
        btn.setText("カット中...")
        QApplication.processEvents()
        try:
            out_path = trim_video_ffmpeg(self.saved_path, s0, s1)
            copy_file_to_clipboard(out_path, include_text_path=True)
            btn.setText("✓ カット保存済")
            GlassToast(self, f"トリム保存完了（コピー済み）: {out_path.name}")
        except Exception as exc:
            btn.setEnabled(True)
            btn.setText("無劣化カット保存")
            QMessageBox.warning(self, "トリミングエラー", str(exc))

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
