from __future__ import annotations

import os
from pathlib import Path
from types import SimpleNamespace

from snipex.replay_buffer import (
    ReplayBufferManager,
    build_segment_command,
    detect_audio_input_args,
    detect_best_h264_encoder,
    format_replay_duration,
    resolve_monitor_rect,
    select_recent_segments,
)


def test_build_segment_command_with_nvenc_and_audio(tmp_path: Path):
    cmd = build_segment_command(
        "ffmpeg.exe",
        tmp_path,
        duration_sec=300,
        fps=30,
        encoder="h264_nvenc",
        audio_args=["-f", "dshow", "-i", "audio=Stereo Mix"],
        segment_seconds=10,
    )
    assert cmd[0] == "ffmpeg.exe"
    assert "gdigrab" in cmd
    assert "h264_nvenc" in cmd
    assert "audio=Stereo Mix" in cmd
    assert "-map" in cmd
    assert "0:v:0" in cmd and "1:a:0" in cmd
    assert "-c:a" in cmd
    assert "-an" not in cmd
    # 300s / 10s + 4 safety segments = 34
    wrap_idx = cmd.index("-segment_wrap")
    assert cmd[wrap_idx + 1] == "34"


def test_build_segment_command_video_only_libx264(tmp_path: Path):
    cmd = build_segment_command(
        "ffmpeg.exe",
        tmp_path,
        duration_sec=60,
        fps=24,
        encoder="libx264",
        audio_args=[],
    )
    assert "libx264" in cmd
    assert "-an" in cmd
    assert "-c:a" not in cmd


def test_detect_best_h264_encoder_prefers_hardware(monkeypatch):
    import snipex.replay_buffer as rb

    monkeypatch.setattr(
        rb.subprocess,
        "run",
        lambda *a, **kw: SimpleNamespace(stdout=" V..... h264_nvenc NVIDIA\n V..... libx264 H.264\n", stderr=""),
    )
    assert detect_best_h264_encoder("ffmpeg") == "h264_nvenc"

    monkeypatch.setattr(
        rb.subprocess,
        "run",
        lambda *a, **kw: SimpleNamespace(stdout=" V..... libx264 H.264\n", stderr=""),
    )
    assert detect_best_h264_encoder("ffmpeg") == "libx264"


def test_detect_audio_input_args_auto_loopback(monkeypatch):
    import snipex.replay_buffer as rb

    monkeypatch.setattr(
        rb,
        "list_dshow_audio_devices",
        lambda _ff: ["Microphone (USB)", "ステレオ ミキサー (Realtek(R) Audio)"],
    )
    args, label = detect_audio_input_args("ffmpeg", audio_enabled=True, audio_device="auto")
    assert args == ["-f", "dshow", "-i", "audio=ステレオ ミキサー (Realtek(R) Audio)"]
    assert "ステレオ" in label

    # Fallback gracefully when no loopback device exists
    monkeypatch.setattr(rb, "list_dshow_audio_devices", lambda _ff: ["Microphone (USB)"])
    args2, label2 = detect_audio_input_args("ffmpeg", audio_enabled=True, audio_device="auto")
    assert args2 == []
    assert "映像のみ" in label2

    # Explicitly disabled
    args3, label3 = detect_audio_input_args("ffmpeg", audio_enabled=False, audio_device="auto")
    assert args3 == []
    assert label3 == "オフ"


def test_select_recent_segments_orders_by_mtime_and_skips_active(tmp_path: Path):
    base_ts = 1_700_000_000.0
    for idx in range(5):
        p = tmp_path / f"seg_{idx:04d}.ts"
        p.write_bytes(b"\x00" * 2048)
        os.utime(p, (base_ts + idx * 10, base_ts + idx * 10))

    # Simulate seg_0004 being actively written 0.1s ago
    now = base_ts + 40.1
    picked = select_recent_segments(tmp_path, duration_sec=20, segment_seconds=10, now_ts=now)
    names = [p.name for p in picked]
    # 20s / 10s + 1 = 3 completed segments -> seg_0001, seg_0002, seg_0003 (seg_0004 skipped)
    assert names == ["seg_0001.ts", "seg_0002.ts", "seg_0003.ts"]


def test_replay_manager_save_replay_concat_copy(tmp_path: Path, monkeypatch):
    import snipex.replay_buffer as rb

    seg_dir = tmp_path / "segs"
    seg_dir.mkdir()
    for idx in range(3):
        p = seg_dir / f"seg_{idx:04d}.ts"
        p.write_bytes(b"\x00" * 4096)
        os.utime(p, (1_700_000_000.0 + idx * 10, 1_700_000_000.0 + idx * 10))

    mgr = ReplayBufferManager()
    mgr._proc = SimpleNamespace(poll=lambda: None)
    mgr._segment_dir = seg_dir
    mgr._ffmpeg_path = "ffmpeg.exe"
    mgr._duration_sec = 300

    captured_cmd: list[str] = []

    def fake_run(cmd, **_kw):
        captured_cmd.extend(cmd)
        Path(cmd[-1]).write_bytes(b"FAKE_MP4_DATA")
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    monkeypatch.setattr(rb.subprocess, "run", fake_run)

    out_dir = tmp_path / "out"
    saved = mgr.save_replay(out_dir, pattern="{app}", subfolder_mode="none", app_name="Replay")
    assert saved.exists()
    assert saved.suffix == ".mp4"
    assert "-c" in captured_cmd and "copy" in captured_cmd
    assert "+faststart" in captured_cmd


def test_wasapi_multichannel_downmix_to_stereo():
    import numpy as np
    from snipex.audio_capture import LoopbackDeviceInfo, _WasapiLoopbackBase

    dev = LoopbackDeviceInfo(index=0, name="6ch Interface", sample_rate=48000, channels=6)
    assert dev.output_channels == 2
    base = _WasapiLoopbackBase(dev)
    # 2 frames of 6 channels: L=100, R=200, others=999
    raw = np.array([[100, 200, 999, 999, 999, 999], [300, 400, 888, 888, 888, 888]], dtype=np.int16).tobytes()
    out = np.frombuffer(base._downmix_if_needed(raw), dtype=np.int16).reshape(-1, 2)
    assert out.tolist() == [[100, 200], [300, 400]]


def test_cleanup_stale_replay_dirs_and_disk_usage(tmp_path: Path):
    import time
    from snipex.replay_buffer import cleanup_stale_replay_dirs

    stale_dir = tmp_path / "buf_stale"
    fresh_dir = tmp_path / "buf_fresh"
    active_dir = tmp_path / "buf_active"
    for d in (stale_dir, fresh_dir, active_dir):
        d.mkdir()
    old_ts = time.time() - 48 * 3600
    os.utime(stale_dir, (old_ts, old_ts))
    os.utime(active_dir, (old_ts, old_ts))

    removed = cleanup_stale_replay_dirs(base_dir=tmp_path, active_dir=active_dir, max_age_hours=24.0)
    assert removed == 1
    assert not stale_dir.exists()
    assert fresh_dir.exists()
    assert active_dir.exists()

    (active_dir / "seg_0000.ts").write_bytes(b"a" * 3000)
    (active_dir / "seg_0001.ts").write_bytes(b"b" * 5000)
    mgr = ReplayBufferManager()
    mgr._segment_dir = active_dir
    assert mgr.disk_usage_bytes == 8000


def test_build_segment_command_with_monitor_capture_rect(tmp_path: Path):
    cmd = build_segment_command(
        "ffmpeg.exe",
        tmp_path,
        duration_sec=90,
        fps=30,
        encoder="libx264",
        audio_args=[],
        capture_rect=(-1920, 0, 1920, 1080),
    )
    i_idx = cmd.index("-i")
    ox_idx = cmd.index("-offset_x")
    oy_idx = cmd.index("-offset_y")
    sz_idx = cmd.index("-video_size")
    assert ox_idx < i_idx and oy_idx < i_idx and sz_idx < i_idx
    assert cmd[ox_idx + 1] == "-1920"
    assert cmd[oy_idx + 1] == "0"
    assert cmd[sz_idx + 1] == "1920x1080"


def test_resolve_monitor_rect_and_format_duration(monkeypatch):
    import snipex.replay_buffer as rb

    monkeypatch.setattr(
        rb,
        "list_replay_monitors",
        lambda: [
            {"id": "all", "label": "全モニター", "rect": None},
            {"id": "monitor:1", "label": "モニター 1 (1920×1080 · メイン)", "rect": (0, 0, 1920, 1080)},
            {"id": "monitor:2", "label": "モニター 2 (2560×1440)", "rect": (1920, 0, 2560, 1440)},
        ],
    )
    assert resolve_monitor_rect("all") == (None, "全モニター")
    assert resolve_monitor_rect("monitor:2") == ((1920, 0, 2560, 1440), "モニター 2 (2560×1440)")
    assert resolve_monitor_rect("monitor:99") == (None, "全モニター")

    assert format_replay_duration(30) == "30秒"
    assert format_replay_duration(60) == "1分"
    assert format_replay_duration(90) == "1分30秒"
    assert format_replay_duration(300) == "5分"
    assert format_replay_duration(1800) == "30分"


def test_replay_manager_save_replay_override_duration(tmp_path: Path, monkeypatch):
    import snipex.replay_buffer as rb

    seg_dir = tmp_path / "segs"
    seg_dir.mkdir()
    for idx in range(6):
        p = seg_dir / f"seg_{idx:04d}.ts"
        p.write_bytes(b"\x00" * 4096)
        os.utime(p, (1_700_000_000.0 + idx * 10, 1_700_000_000.0 + idx * 10))

    mgr = ReplayBufferManager()
    mgr._proc = SimpleNamespace(poll=lambda: None)
    mgr._segment_dir = seg_dir
    mgr._ffmpeg_path = "ffmpeg.exe"
    mgr._duration_sec = 300

    picked_counts: list[int] = []

    def fake_run(cmd, **_kw):
        # Inspect concat list file to see how many segments were selected
        list_idx = cmd.index("-i") + 1
        lines = [ln for ln in Path(cmd[list_idx]).read_text(encoding="utf-8").splitlines() if ln.strip()]
        picked_counts.append(len(lines))
        Path(cmd[-1]).write_bytes(b"FAKE_MP4")
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    monkeypatch.setattr(rb.subprocess, "run", fake_run)
    mgr.save_replay(tmp_path / "out", pattern="{app}", app_name="Clip30", override_duration_sec=20)
    # 20s / 10s + 1 = 3 segments instead of all 6
    assert picked_counts == [3]
