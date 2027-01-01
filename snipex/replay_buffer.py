from __future__ import annotations

import math
import os
import re
import shutil
import subprocess
import tempfile
import threading
import time
from pathlib import Path

from .audio_capture import LoopbackDeviceInfo, WasapiLoopbackPipeFeeder, get_wasapi_loopback_info
from .export_manager import resolve_unique_output_path

SEGMENT_SECONDS = 10
_CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def format_replay_duration(sec: int) -> str:
    """Format replay duration seconds concisely in Japanese (e.g. '30秒', '1分', '1分30秒', '5分')."""
    s = max(1, int(sec))
    mins, rem = divmod(s, 60)
    if mins == 0:
        return f"{rem}秒"
    if rem == 0:
        return f"{mins}分"
    return f"{mins}分{rem}秒"

_LOOPBACK_AUDIO_KEYWORDS = (
    "virtual-audio-capturer",
    "stereo mix",
    "ステレオ ミキサー",
    "ステレオミキサー",
    "what u hear",
    "cable output",
    "voicemeeter",
    "loopback",
)


def find_ffmpeg(custom_path: str = "") -> str | None:
    """Locate ffmpeg executable from custom path, PATH, or common Windows install directories."""
    if custom_path:
        p = Path(custom_path.strip().strip('"'))
        if p.is_file():
            return str(p)

    found = shutil.which("ffmpeg")
    if found:
        return found

    candidates = [
        Path(r"C:\ffmpeg\bin\ffmpeg.exe"),
        Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "ffmpeg" / "bin" / "ffmpeg.exe",
        Path(os.environ.get("LOCALAPPDATA", "")) / "Microsoft" / "WinGet" / "Links" / "ffmpeg.exe",
    ]
    for c in candidates:
        if c.is_file():
            return str(c)

    winget_pkgs = Path(os.environ.get("LOCALAPPDATA", "")) / "Microsoft" / "WinGet" / "Packages"
    if winget_pkgs.is_dir():
        for exe in winget_pkgs.glob("Gyan.FFmpeg*/*/bin/ffmpeg.exe"):
            if exe.is_file():
                return str(exe)
        for exe in winget_pkgs.glob("*FFmpeg*/**/ffmpeg.exe"):
            if exe.is_file():
                return str(exe)

    return None


def detect_best_h264_encoder(ffmpeg_path: str) -> str:
    """Select the fastest available H.264 encoder (preferring GPU hardware encoders)."""
    try:
        proc = subprocess.run(
            [ffmpeg_path, "-hide_banner", "-encoders"],
            capture_output=True,
            text=True,
            timeout=8,
            creationflags=_CREATE_NO_WINDOW,
        )
        out = proc.stdout + "\n" + proc.stderr
    except Exception:
        return "libx264"

    for enc in ("h264_nvenc", "h264_qsv", "h264_amf", "libx264"):
        if re.search(rf"\b{re.escape(enc)}\b", out):
            return enc
    return "libx264"


def list_dshow_audio_devices(ffmpeg_path: str) -> list[str]:
    """Return DirectShow audio input device names reported by ffmpeg."""
    try:
        proc = subprocess.run(
            [ffmpeg_path, "-hide_banner", "-list_devices", "true", "-f", "dshow", "-i", "dummy"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=8,
            creationflags=_CREATE_NO_WINDOW,
        )
        text = proc.stderr + "\n" + proc.stdout
    except Exception:
        return []

    devices: list[str] = []
    in_audio_section = False
    for line in text.splitlines():
        low = line.lower()
        if "directshow audio devices" in low:
            in_audio_section = True
            continue
        if "directshow video devices" in low:
            in_audio_section = False
            continue
        m = re.search(r'"([^"]+)"\s*(\(audio\))?', line)
        if not m:
            continue
        name = m.group(1).strip()
        is_audio_tag = bool(m.group(2))
        if not name or name.startswith("@device_"):
            continue
        if is_audio_tag or in_audio_section:
            if name not in devices:
                devices.append(name)
    return devices


def detect_audio_input_args(
    ffmpeg_path: str,
    audio_enabled: bool = True,
    audio_device: str = "auto",
) -> tuple[list[str], str]:
    """Resolve ffmpeg audio input arguments and a human-readable status label."""
    if not audio_enabled or audio_device.strip().lower() == "none":
        return [], "オフ"

    custom = audio_device.strip()
    if custom and custom.lower() != "auto":
        return ["-f", "dshow", "-i", f"audio={custom}"], custom

    devices = list_dshow_audio_devices(ffmpeg_path)
    for dev in devices:
        low = dev.lower()
        if any(kw in low for kw in _LOOPBACK_AUDIO_KEYWORDS):
            return ["-f", "dshow", "-i", f"audio={dev}"], dev

    return [], "未検出 (映像のみ)"


def _encoder_args(encoder: str, fps: int) -> list[str]:
    gop = str(max(15, fps * 2))
    if encoder == "h264_nvenc":
        return ["-c:v", "h264_nvenc", "-preset", "p4", "-tune", "ll", "-rc", "vbr", "-cq", "24", "-g", gop]
    if encoder == "h264_qsv":
        return ["-c:v", "h264_qsv", "-preset", "veryfast", "-global_quality", "24", "-g", gop]
    if encoder == "h264_amf":
        return ["-c:v", "h264_amf", "-quality", "speed", "-g", gop]
    return ["-c:v", "libx264", "-preset", "ultrafast", "-tune", "zerolatency", "-crf", "25", "-g", gop]


def list_replay_monitors() -> list[dict]:
    """List available display targets ('all' + each individual monitor with physical geometry)."""
    targets: list[dict] = [{"id": "all", "label": "全モニター", "rect": None}]
    try:
        import mss

        with mss.MSS() as sct:
            for idx, mon in enumerate(sct.monitors[1:], start=1):
                left = int(mon["left"])
                top = int(mon["top"])
                width = int(mon["width"])
                height = int(mon["height"])
                is_primary = left == 0 and top == 0
                suffix = " · メイン" if is_primary else ""
                targets.append(
                    {
                        "id": f"monitor:{idx}",
                        "label": f"モニター {idx} ({width}×{height}{suffix})",
                        "rect": (left, top, width, height),
                    }
                )
    except Exception:
        pass
    return targets


def resolve_monitor_rect(monitor_id: str | None) -> tuple[tuple[int, int, int, int] | None, str]:
    """Resolve a monitor_id ('all' | 'monitor:N') to (physical_rect_or_None, display_label)."""
    mid = (monitor_id or "all").strip().lower()
    if mid in ("", "all"):
        return None, "全モニター"
    for info in list_replay_monitors():
        if info["id"] == mid:
            return info["rect"], str(info["label"])
    return None, "全モニター"


def build_segment_command(
    ffmpeg_path: str,
    segment_dir: Path,
    duration_sec: int = 300,
    fps: int = 30,
    encoder: str = "libx264",
    audio_args: list[str] | None = None,
    segment_seconds: int = SEGMENT_SECONDS,
    capture_rect: tuple[int, int, int, int] | None = None,
) -> list[str]:
    """Build the ffmpeg command for circular ring-buffer segment recording."""
    fps = max(10, min(60, int(fps)))
    seg_sec = max(5, int(segment_seconds))
    # +4 segments (40s) safety headroom prevents overwrite races while concatenating (#32)
    wrap_count = max(6, math.ceil(max(30, int(duration_sec)) / seg_sec) + 4)

    cmd = [
        ffmpeg_path,
        "-hide_banner",
        "-loglevel",
        "warning",
        "-y",
        "-f",
        "gdigrab",
        "-framerate",
        str(fps),
        "-draw_mouse",
        "1",
    ]
    if capture_rect is not None:
        ox, oy, cw, ch = capture_rect
        cmd.extend(["-offset_x", str(int(ox)), "-offset_y", str(int(oy)), "-video_size", f"{int(cw)}x{int(ch)}"])
    cmd.extend(["-i", "desktop"])
    if audio_args:
        cmd.extend(audio_args)

    # Ensure even dimensions for H.264 yuv420p encoding across any monitor resolution
    cmd.extend(["-vf", "scale=trunc(iw/2)*2:trunc(ih/2)*2"])
    if audio_args:
        cmd.extend(["-map", "0:v:0", "-map", "1:a:0"])
    cmd.extend(_encoder_args(encoder, fps))
    cmd.extend(["-pix_fmt", "yuv420p"])

    if audio_args:
        cmd.extend(["-c:a", "aac", "-b:a", "128k", "-ac", "2"])
    else:
        cmd.append("-an")

    out_pattern = str(segment_dir / "seg_%04d.ts")
    cmd.extend(
        [
            "-f",
            "segment",
            "-segment_time",
            str(seg_sec),
            "-segment_wrap",
            str(wrap_count),
            "-reset_timestamps",
            "1",
            "-mpegts_flags",
            "+initial_discontinuity",
            out_pattern,
        ]
    )
    return cmd


def select_recent_segments(
    segment_dir: Path,
    duration_sec: int,
    segment_seconds: int = SEGMENT_SECONDS,
    now_ts: float | None = None,
) -> list[Path]:
    """Return completed .ts segments sorted oldest-to-newest covering the last `duration_sec`."""
    now = time.time() if now_ts is None else now_ts
    segs: list[tuple[float, Path]] = []
    if not segment_dir.is_dir():
        return []
    for p in segment_dir.glob("seg_*.ts"):
        try:
            st = p.stat()
        except OSError:
            continue
        if st.st_size < 1024:
            continue
        # Skip the actively-written file if it was modified within the last 0.35s and older segments exist
        segs.append((st.st_mtime, p))

    if not segs:
        return []
    segs.sort(key=lambda item: item[0])

    if len(segs) > 1 and (now - segs[-1][0]) < 0.35:
        segs = segs[:-1]

    max_count = max(1, math.ceil(max(10, int(duration_sec)) / max(5, int(segment_seconds))) + 1)
    return [p for _, p in segs[-max_count:]]


def cleanup_stale_replay_dirs(
    base_dir: Path | None = None,
    active_dir: Path | None = None,
    max_age_hours: float = 24.0,
) -> int:
    """Remove orphaned buf_* replay temp directories left behind by crashes (#28)."""
    root = base_dir if base_dir is not None else (Path(tempfile.gettempdir()) / "SnipexReplay")
    if not root.is_dir():
        return 0
    now = time.time()
    cutoff = max(0.0, float(max_age_hours)) * 3600.0
    active_resolved = active_dir.resolve() if active_dir is not None else None
    removed = 0
    for child in root.iterdir():
        if not child.is_dir() or not child.name.startswith("buf_"):
            continue
        if active_resolved is not None and child.resolve() == active_resolved:
            continue
        try:
            age = now - child.stat().st_mtime
            if age >= cutoff:
                shutil.rmtree(child, ignore_errors=True)
                removed += 1
        except OSError:
            continue
    return removed


class ReplayBufferManager:
    """ShadowPlay-style background ring-buffer recorder powered by external ffmpeg."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._proc: subprocess.Popen | None = None
        self._audio_feeder: WasapiLoopbackPipeFeeder | None = None
        self._log_file = None
        self._segment_dir: Path | None = None
        self._ffmpeg_path: str | None = None
        self._duration_sec: int = 300
        self._fps: int = 30
        self._started_at: float = 0.0
        self.active_encoder: str = ""
        self.active_audio_label: str = "オフ"
        self.active_monitor_label: str = "全モニター"

    @property
    def is_running(self) -> bool:
        with self._lock:
            return self._proc is not None and self._proc.poll() is None

    @property
    def elapsed_seconds(self) -> int:
        with self._lock:
            if self._proc is None or self._proc.poll() is not None or self._started_at <= 0.0:
                return 0
            return min(self._duration_sec, max(0, int(time.monotonic() - self._started_at)))

    @property
    def target_duration_sec(self) -> int:
        return self._duration_sec

    @property
    def disk_usage_bytes(self) -> int:
        """Total size in bytes of active replay ring-buffer .ts segments on disk (#8)."""
        with self._lock:
            seg_dir = self._segment_dir
        if seg_dir is None or not seg_dir.is_dir():
            return 0
        total = 0
        for p in seg_dir.glob("seg_*.ts"):
            try:
                total += p.stat().st_size
            except OSError:
                continue
        return total

    def start(
        self,
        *,
        duration_sec: int = 300,
        fps: int = 30,
        audio_enabled: bool = True,
        audio_device: str = "auto",
        ffmpeg_path: str = "",
        monitor_id: str = "all",
    ) -> tuple[bool, str]:
        with self._lock:
            if self._proc is not None and self._proc.poll() is None:
                return True, "リプレイ待機はすでに実行中です"

            ff = find_ffmpeg(ffmpeg_path)
            if not ff:
                return False, "FFMPEG_NOT_FOUND"

            capture_rect, monitor_label = resolve_monitor_rect(monitor_id)
            encoder = detect_best_h264_encoder(ff)
            wasapi_dev: LoopbackDeviceInfo | None = None
            if audio_enabled and audio_device.strip().lower() in ("", "auto"):
                wasapi_dev = get_wasapi_loopback_info()

            if wasapi_dev is not None:
                audio_args = [
                    "-f",
                    "s16le",
                    "-ar",
                    str(wasapi_dev.sample_rate),
                    "-ac",
                    str(wasapi_dev.output_channels),
                    "-i",
                    "pipe:0",
                ]
                audio_label = f"WASAPI: {wasapi_dev.name}"
            else:
                audio_args, audio_label = detect_audio_input_args(
                    ff,
                    audio_enabled=audio_enabled,
                    audio_device=audio_device,
                )

            seg_dir = Path(tempfile.gettempdir()) / "SnipexReplay" / f"buf_{int(time.time() * 1000)}"
            cleanup_stale_replay_dirs(base_dir=seg_dir.parent, active_dir=seg_dir, max_age_hours=6.0)
            seg_dir.mkdir(parents=True, exist_ok=True)
            log_path = seg_dir / "ffmpeg.log"

            def _spawn(enc: str):
                cmd = build_segment_command(
                    ff,
                    seg_dir,
                    duration_sec=duration_sec,
                    fps=fps,
                    encoder=enc,
                    audio_args=audio_args,
                    capture_rect=capture_rect,
                )
                # Redirect stderr to a file instead of a PIPE so long-running ffmpeg never deadlocks on pipe fill
                lf = open(log_path, "wb")
                try:
                    p = subprocess.Popen(
                        cmd,
                        stdin=subprocess.PIPE,
                        stdout=subprocess.DEVNULL,
                        stderr=lf,
                        creationflags=_CREATE_NO_WINDOW,
                    )
                except Exception:
                    lf.close()
                    raise
                feeder: WasapiLoopbackPipeFeeder | None = None
                if wasapi_dev is not None and p.stdin is not None:
                    feeder = WasapiLoopbackPipeFeeder(wasapi_dev, p.stdin)
                    if not feeder.start():
                        feeder.stop()
                        feeder = None
                return p, feeder, lf

            try:
                proc, feeder, log_fh = _spawn(encoder)
            except Exception as exc:
                shutil.rmtree(seg_dir, ignore_errors=True)
                return False, f"FFmpeg の起動に失敗しました: {exc}"

            # Brief health check so immediate hardware-encoder failures fall back to libx264
            time.sleep(0.6)
            if proc.poll() is not None and encoder != "libx264":
                if feeder is not None:
                    feeder.stop()
                log_fh.close()
                encoder = "libx264"
                try:
                    proc, feeder, log_fh = _spawn(encoder)
                    time.sleep(0.5)
                except Exception as exc:
                    shutil.rmtree(seg_dir, ignore_errors=True)
                    return False, f"FFmpeg の起動に失敗しました: {exc}"

            if proc.poll() is not None:
                if feeder is not None:
                    feeder.stop()
                log_fh.close()
                err_tail = ""
                try:
                    err_tail = log_path.read_text(encoding="utf-8", errors="replace").strip()[-400:]
                except Exception:
                    pass
                shutil.rmtree(seg_dir, ignore_errors=True)
                return False, f"リプレイ録画の開始に失敗しました:\n{err_tail or 'FFmpeg exited immediately'}"

            self._proc = proc
            self._audio_feeder = feeder
            self._log_file = log_fh
            self._segment_dir = seg_dir
            self._ffmpeg_path = ff
            self._duration_sec = int(duration_sec)
            self._fps = int(fps)
            self._started_at = time.monotonic()
            self.active_encoder = encoder
            self.active_audio_label = audio_label
            self.active_monitor_label = monitor_label
            return (
                True,
                f"リプレイ待機開始 ({monitor_label} / {format_replay_duration(duration_sec)} / {fps}fps / {encoder} / 音声: {audio_label})",
            )

    def stop(self) -> None:
        with self._lock:
            proc = self._proc
            feeder = self._audio_feeder
            log_fh = self._log_file
            seg_dir = self._segment_dir
            self._proc = None
            self._audio_feeder = None
            self._log_file = None
            self._segment_dir = None
            self._started_at = 0.0

        if feeder is not None:
            feeder.stop()

        if proc is not None and proc.poll() is None:
            try:
                if feeder is None and proc.stdin is not None:
                    proc.stdin.write(b"q\n")
                    proc.stdin.flush()
                    proc.wait(timeout=1.5)
                else:
                    # When stdin is an audio pipe, gdigrab ignores pipe EOF; terminate immediately to avoid blocking UI
                    proc.terminate()
                    proc.wait(timeout=1.2)
            except Exception:
                try:
                    proc.terminate()
                    proc.wait(timeout=1.0)
                except Exception:
                    try:
                        proc.kill()
                    except Exception:
                        pass

        if log_fh is not None:
            try:
                log_fh.close()
            except Exception:
                pass

        if seg_dir is not None and seg_dir.exists():
            shutil.rmtree(seg_dir, ignore_errors=True)

    def save_replay(
        self,
        save_dir: str | Path,
        pattern: str = "{date}_{time}_{app}",
        subfolder_mode: str = "none",
        app_name: str = "Replay",
        override_duration_sec: int | None = None,
    ) -> Path:
        """Losslessly concatenate recent ring-buffer segments into a single MP4 file."""
        with self._lock:
            if self._proc is None or self._proc.poll() is not None or self._segment_dir is None or not self._ffmpeg_path:
                raise RuntimeError("リプレイ待機が開始されていません。先に「リプレイ待機」を ON にしてください。")
            seg_dir = self._segment_dir
            ff = self._ffmpeg_path
            duration_sec = self._duration_sec

        if override_duration_sec is not None and int(override_duration_sec) > 0:
            duration_sec = min(duration_sec, max(10, int(override_duration_sec)))

        segments = select_recent_segments(seg_dir, duration_sec)
        if not segments:
            raise RuntimeError("保存可能なリプレイ映像がまだ蓄積されていません（開始から10秒以上お待ちください）。")

        out_path = resolve_unique_output_path(
            save_dir,
            pattern,
            app_name=app_name,
            ext="mp4",
            subfolder_mode=subfolder_mode,
        )

        list_file = seg_dir / f"concat_{int(time.time() * 1000)}.txt"
        lines = []
        for s in segments:
            escaped = str(s).replace("\\", "/").replace("'", "'\\''")
            lines.append(f"file '{escaped}'")
        list_file.write_text("\n".join(lines) + "\n", encoding="utf-8")

        try:
            proc = subprocess.run(
                [
                    ff,
                    "-hide_banner",
                    "-loglevel",
                    "error",
                    "-y",
                    "-f",
                    "concat",
                    "-safe",
                    "0",
                    "-i",
                    str(list_file),
                    "-c",
                    "copy",
                    "-movflags",
                    "+faststart",
                    str(out_path),
                ],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=60,
                creationflags=_CREATE_NO_WINDOW,
            )
            if proc.returncode != 0 or not out_path.exists():
                raise RuntimeError(f"リプレイ MP4 結合に失敗しました:\n{proc.stderr.strip()}")
        finally:
            try:
                list_file.unlink()
            except OSError:
                pass

        return out_path
