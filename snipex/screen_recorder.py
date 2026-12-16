from __future__ import annotations

import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Callable

import cv2
import numpy as np
from PIL import Image

from .capture_engine import capture_region
from .export_manager import generate_filename, resize_long_edge, sanitize_filename_part
from .win32_utils import Rect


def record_region_frames(
    region: Rect,
    max_duration_sec: float = 8.0,
    fps: int = 10,
    max_edge: int = 1280,
    stop_event: threading.Event | None = None,
    progress_cb: Callable[[float, float, int], None] | None = None,
    stats_out: dict[str, float] | None = None,
) -> list[Image.Image]:
    """Capture sequential frames of `region` with on-the-fly downscaling to keep RAM usage low."""
    safe_fps = max(2, min(20, int(fps)))
    interval = 1.0 / float(safe_fps)
    max_dur = max(1.0, min(30.0, float(max_duration_sec)))

    frames: list[Image.Image] = []
    start = time.perf_counter()

    while True:
        if stop_event and stop_event.is_set():
            break
        elapsed = time.perf_counter() - start
        if elapsed >= max_dur:
            break

        frame_t0 = time.perf_counter()
        raw = capture_region(region)
        frames.append(resize_long_edge(raw, max_edge) if max_edge > 0 else raw)
        elapsed = time.perf_counter() - start
        if progress_cb:
            progress_cb(elapsed, max_dur, len(frames))

        sleep_for = interval - (time.perf_counter() - frame_t0)
        if sleep_for > 0:
            time.sleep(sleep_for)

    total_elapsed = max(0.05, time.perf_counter() - start)
    if stats_out is not None:
        stats_out["elapsed"] = total_elapsed
        stats_out["effective_fps"] = max(2.0, min(float(safe_fps), len(frames) / total_elapsed))

    return frames


def save_animation(
    frames: list[Image.Image],
    save_dir: str | Path,
    pattern: str = "{date}_{time}_{app}",
    app_name: str = "Desktop",
    fmt: str = "webp",
    fps: float = 10.0,
    max_edge: int = 1280,
    subfolder_mode: str = "none",
) -> Path:
    """Encode captured frames into an animated WebP or GIF file with auto-naming."""
    if not frames:
        raise ValueError("録画フレームがありません。")

    out_dir = Path(save_dir)
    if subfolder_mode == "monthly":
        out_dir = out_dir / datetime.now().strftime("%Y-%m")
    elif subfolder_mode == "app":
        out_dir = out_dir / sanitize_filename_part(app_name)
    out_dir.mkdir(parents=True, exist_ok=True)

    fmt_low = fmt.lower().lstrip(".")
    if fmt_low == "mp4":
        ext = "mp4"
    elif fmt_low == "gif":
        ext = "gif"
    else:
        ext = "webp"
    fname = generate_filename(pattern=pattern, app_name=app_name, ext=ext)
    out_path = out_dir / fname
    base_stem = out_path.stem
    counter = 1
    while out_path.exists():
        out_path = out_dir / f"{base_stem}_{counter}.{ext}"
        counter += 1

    processed = [
        (f if f.mode == "RGB" else f.convert("RGB"))
        if (max_edge <= 0 or max(f.size) <= max_edge)
        else resize_long_edge(f.convert("RGB"), max_edge)
        for f in frames
    ]
    safe_fps = max(2.0, min(30.0, float(fps)))
    duration_ms = max(40, int(round(1000.0 / safe_fps)))

    if ext == "mp4":
        # Ensure even dimensions required by MP4 codecs
        tw = max(2, processed[0].width - (processed[0].width % 2))
        th = max(2, processed[0].height - (processed[0].height % 2))
        writer = cv2.VideoWriter(
            str(out_path),
            cv2.VideoWriter_fourcc(*"mp4v"),
            float(safe_fps),
            (tw, th),
        )
        if not writer.isOpened():
            raise RuntimeError("MP4 VideoWriter の初期化に失敗しました。")
        try:
            for f in processed:
                if f.size != (tw, th):
                    f = f.resize((tw, th), Image.Resampling.LANCZOS)
                bgr = cv2.cvtColor(np.asarray(f), cv2.COLOR_RGB2BGR)
                writer.write(bgr)
        finally:
            writer.release()
    elif ext == "gif":
        paletted = [f.quantize(colors=128, method=Image.Quantize.MEDIANCUT) for f in processed]
        paletted[0].save(
            out_path,
            format="GIF",
            save_all=True,
            append_images=paletted[1:],
            duration=duration_ms,
            loop=0,
            optimize=True,
        )
    else:
        processed[0].save(
            out_path,
            format="WEBP",
            save_all=True,
            append_images=processed[1:],
            duration=duration_ms,
            loop=0,
            quality=80,
            method=4,
        )

    return out_path


def load_recording_frames(src_path: str | Path, max_frames: int = 300) -> tuple[list[Image.Image], float]:
    """Read frames and estimated FPS from an existing MP4, GIF, or animated WebP recording."""
    p = Path(src_path)
    frames: list[Image.Image] = []
    fps = 10.0
    if p.suffix.lower() == ".mp4":
        cap = cv2.VideoCapture(str(p))
        try:
            read_fps = cap.get(cv2.CAP_PROP_FPS)
            if read_fps and read_fps > 1.0:
                fps = float(read_fps)
            while len(frames) < max_frames:
                ok, bgr = cap.read()
                if not ok or bgr is None:
                    break
                rgb = cv2.cvtColor(bgr, cv2.COLOR_BGR2RGB)
                frames.append(Image.fromarray(rgb, mode="RGB"))
        finally:
            cap.release()
    else:
        with Image.open(p) as im:
            n = min(max_frames, getattr(im, "n_frames", 1))
            dur = im.info.get("duration", 100)
            if isinstance(dur, (int, float)) and dur > 0:
                fps = max(2.0, min(30.0, 1000.0 / float(dur)))
            for idx in range(n):
                im.seek(idx)
                frames.append(im.convert("RGB").copy())
    return frames, fps


def convert_recording_format(src_path: str | Path, target_fmt: str) -> Path:
    """Convert an existing MP4/WebP/GIF recording into `target_fmt` in the same folder (#13)."""
    p = Path(src_path)
    frames, fps = load_recording_frames(p)
    if not frames:
        raise ValueError("変換元の動画フレームを読み込めませんでした。")
    return save_animation(
        frames,
        save_dir=p.parent,
        pattern=p.stem,
        app_name="Recording",
        fmt=target_fmt,
        fps=fps,
        max_edge=0,
    )
