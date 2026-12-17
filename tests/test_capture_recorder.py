from __future__ import annotations

from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw

from snipex.scroll_capture import find_vertical_overlap, stitch_vertical_images
from snipex.uia_snap import UIElementBox, UIElementSnapshot
from snipex.win32_utils import Rect, parse_hotkey_string


def test_scroll_stitching():
    # Build a tall synthetic image with distinct horizontal bands
    tall = Image.new("RGB", (300, 700), (245, 245, 245))
    draw = ImageDraw.Draw(tall)
    for y in range(0, 700, 25):
        color = ((y * 37) % 200 + 20, (y * 71) % 200 + 20, (y * 19) % 200 + 20)
        draw.rectangle((30, y, 260, y + 14), fill=color)
        draw.rectangle((40 + (y % 90), y + 2, 90 + (y % 90), y + 12), fill=(255, 255, 255))

    f1 = tall.crop((0, 0, 300, 300))
    f2 = tall.crop((0, 180, 300, 480))
    f3 = tall.crop((0, 360, 300, 660))

    overlap = find_vertical_overlap(f1, f2)
    assert 110 <= overlap <= 130  # expected ~120px overlap

    stitched = stitch_vertical_images([f1, f2, f3])
    assert stitched.width == 300
    assert 640 <= stitched.height <= 680


def test_uia_snapshot_and_hotkey_parser():
    snap = UIElementSnapshot(
        [
            UIElementBox(Rect(0, 0, 1000, 800), "MainWindow", "Window", 0),
            UIElementBox(Rect(50, 50, 200, 60), "Submit", "Button", 2),
        ]
    )
    best = snap.find_best_at(100, 70, level=0)
    assert best is not None and best.name == "Submit"
    parent = snap.find_best_at(100, 70, level=1)
    assert parent is not None and parent.name == "MainWindow"

    parsed = parse_hotkey_string("Ctrl+Shift+R")
    assert parsed is not None
    assert parsed[1] == ord("R")


def test_scroll_worker_finishes_on_main_thread(monkeypatch):
    import threading
    from PySide6.QtCore import QObject, QThread, Qt
    from PySide6.QtWidgets import QApplication
    import snipex.ui.main_window as mw
    import snipex.ui.record_dialogs as rd

    app = QApplication.instance() or QApplication([])
    main_tid = threading.get_ident()
    dummy_img = Image.new("RGB", (100, 120), (10, 20, 30))

    monkeypatch.setattr(rd, "run_scroll_capture", lambda *args, **kwargs: dummy_img)

    received: dict[str, object] = {}

    class Receiver(QObject):
        def on_done(self, img, err, app_name):
            received["tid"] = threading.get_ident()
            received["img"] = img
            received["err"] = err
            received["app_name"] = app_name
            thread.quit()
            app.quit()

    thread = QThread()
    worker = mw._ScrollCaptureWorker(Rect(0, 0, 100, 100), "TestApp", 3, 10, -3)
    worker.moveToThread(thread)
    receiver = Receiver()

    worker.finished.connect(receiver.on_done, Qt.ConnectionType.QueuedConnection)
    thread.started.connect(worker.run)
    thread.start()
    app.exec()
    thread.wait(3000)

    assert received.get("tid") == main_tid
    assert received.get("err") == ""
    assert received.get("app_name") == "TestApp"
    assert received.get("img") is dummy_img


def test_mixed_dpi_monitor_matching():
    from snipex.ui.overlay import match_screen_to_physical_rect
    from snipex.win32_utils import MonitorInfo

    monitors = [
        MonitorInfo(Rect(0, 0, 1920, 1080), 96, 96, 1.0, True),
        MonitorInfo(Rect(1920, 0, 2560, 1440), 144, 144, 1.5, False),
    ]
    # Sub-monitor reported in logical size (1707x960 @ dpr=1.5)
    matched = match_screen_to_physical_rect(1920, 0, 1707, 960, 1.5, monitors)
    assert matched == Rect(1920, 0, 2560, 1440)


def test_save_animation_webp_and_gif(tmp_path: Path):
    from snipex.screen_recorder import save_animation

    f1 = Image.new("RGB", (161, 101), (30, 60, 90))
    f2 = Image.new("RGB", (161, 101), (90, 120, 180))

    webp_path = save_animation([f1, f2], save_dir=tmp_path, pattern="rec_test", app_name="App", fmt="webp", fps=10)
    gif_path = save_animation([f1, f2], save_dir=tmp_path, pattern="rec_test", app_name="App", fmt="gif", fps=10)
    mp4_path = save_animation([f1, f2], save_dir=tmp_path, pattern="rec_test", app_name="App", fmt="mp4", fps=10)
    assert webp_path.exists() and webp_path.suffix == ".webp"
    assert gif_path.exists() and gif_path.suffix == ".gif"
    assert mp4_path.exists() and mp4_path.suffix == ".mp4" and mp4_path.stat().st_size > 200


def test_recorder_downscales_frames_on_the_fly(monkeypatch):
    import snipex.screen_recorder as sr

    big = Image.new("RGB", (2560, 1440), (20, 40, 60))
    monkeypatch.setattr(sr, "capture_region", lambda _r: big)
    stop = __import__("threading").Event()

    def _progress(_el, _mx, cnt):
        if cnt >= 2:
            stop.set()

    frames = sr.record_region_frames(Rect(0, 0, 2560, 1440), max_duration_sec=5.0, fps=20, max_edge=640, stop_event=stop, progress_cb=_progress)
    assert len(frames) == 2
    assert max(frames[0].size) == 640


def test_uia_snapshot_respects_z_order_occlusion():
    # Front window (z_index=0) covers (0,0,500,500), background window (z_index=1) has a smaller button at (50,50,40,40).
    # Hovering at (60, 60) must snap to the front window (or its own elements), NEVER the hidden background button.
    snap = UIElementSnapshot(
        [
            UIElementBox(Rect(0, 0, 500, 500), "FrontWin", "Window", 0, owner_hwnd=100, z_index=0),
            UIElementBox(Rect(20, 20, 200, 180), "FrontPanel", "Pane", 2, owner_hwnd=100, z_index=0),
            UIElementBox(Rect(0, 0, 800, 600), "BackWin", "Window", 0, owner_hwnd=200, z_index=1),
            UIElementBox(Rect(50, 50, 40, 40), "HiddenBackBtn", "Button", 4, owner_hwnd=200, z_index=1),
        ]
    )
    hits = snap.find_all_at(60, 60)
    assert [h.name for h in hits] == ["FrontPanel", "FrontWin"]
    assert snap.find_best_at(60, 60).name == "FrontPanel"
    # Outside front window -> background window is visible and snappable
    assert snap.find_best_at(650, 300).name == "BackWin"


def test_scroll_overlap_ignores_sticky_footer():
    from snipex.scroll_capture import find_vertical_overlap

    # Build two 240x300 frames with a 60px static footer at the bottom and scrolling bars above
    def _make_frame(offset: int) -> Image.Image:
        img = Image.new("RGB", (240, 300), (250, 250, 250))
        d = ImageDraw.Draw(img)
        for k in range(25):
            y = k * 32 - offset
            if 0 <= y < 230:
                d.rectangle((20, y, 200, min(235, y + 18)), fill=((k * 53) % 200, (k * 97) % 200, 180))
        # Sticky footer (y=240..300) identical in both frames
        d.rectangle((0, 240, 239, 299), fill=(30, 30, 40))
        d.rectangle((20, 255, 220, 285), fill=(70, 80, 100))
        return img

    f1 = _make_frame(0)
    f2 = _make_frame(96)
    overlap = find_vertical_overlap(f1, f2)
    # Should detect real ~96px shift (overlap ~204) instead of returning -1 due to sticky footer
    assert overlap > 0 and abs(overlap - (300 - 96)) <= 6


def test_save_animation_subfolder_mode(tmp_path: Path):
    from snipex.screen_recorder import save_animation

    f1 = Image.new("RGB", (120, 80), (10, 20, 30))
    f2 = Image.new("RGB", (120, 80), (40, 50, 60))
    p = save_animation([f1, f2], save_dir=tmp_path, pattern="clip", app_name="VRChat", fmt="webp", subfolder_mode="app")
    assert p.parent == tmp_path / "VRChat" and p.exists()


def test_single_instance_win32_mutex_blocks_duplicate():
    import uuid
    import main as app_main

    mname = f"Local\\SnipexTestMutex_{uuid.uuid4().hex}"
    h1, exists1 = app_main.acquire_single_instance_mutex(mname)
    try:
        assert h1 != 0 and exists1 is False
        h2, exists2 = app_main.acquire_single_instance_mutex(mname)
        assert h2 == 0 and exists2 is True
    finally:
        app_main.release_single_instance_mutex(h1)

    # After release, mutex can be acquired again cleanly
    h3, exists3 = app_main.acquire_single_instance_mutex(mname)
    try:
        assert h3 != 0 and exists3 is False
    finally:
        app_main.release_single_instance_mutex(h3)


def test_brush_modes_callout_tail_dirs_and_recorder_effective_fps(monkeypatch):
    from snipex.annotations import AnnotationDocument, AnnotationItem
    import snipex.screen_recorder as sr

    base = Image.new("RGB", (200, 140), (200, 200, 200))
    doc = AnnotationDocument(base)
    for mode in ("mosaic", "blur", "black"):
        doc.add_item(
            AnnotationItem(kind="mosaic_brush", x0=20, y0=20, x1=90, y1=60, width=4, intensity=10, brush_mode=mode, points=[(25, 30), (85, 50)])
        )
    for tdir in ("bl", "br", "tl", "tr"):
        doc.add_item(
            AnnotationItem(kind="callout", x0=30, y0=30, x1=150, y1=110, color="#0A84FF", text="Hi", tail_dir=tdir)
        )
    assert doc.render().size == (200, 140)

    small = Image.new("RGB", (160, 100), (20, 40, 60))
    monkeypatch.setattr(sr, "capture_region", lambda _r: small)
    stats: dict[str, float] = {}
    stop = __import__("threading").Event()

    def _p(_e, _m, c):
        if c >= 2:
            stop.set()

    frames = sr.record_region_frames(Rect(0, 0, 160, 100), max_duration_sec=2.0, fps=10, stop_event=stop, progress_cb=_p, stats_out=stats)
    assert len(frames) == 2
    assert 2.0 <= stats.get("effective_fps", 0.0) <= 10.0


def test_convert_recording_format_between_mp4_and_gif(tmp_path: Path):
    from snipex.screen_recorder import convert_recording_format, save_animation

    f1 = Image.new("RGB", (120, 80), (30, 80, 180))
    f2 = Image.new("RGB", (120, 80), (180, 80, 30))
    mp4_path = save_animation([f1, f2], save_dir=tmp_path, pattern="conv_src", fmt="mp4", fps=8)
    gif_path = convert_recording_format(mp4_path, "gif")
    assert gif_path.exists() and gif_path.suffix == ".gif"
    webp_path = convert_recording_format(gif_path, "webp")
    assert webp_path.exists() and webp_path.suffix == ".webp"


def test_compress_video_to_target_mb_bitrate_and_passthrough(tmp_path: Path, monkeypatch):
    import subprocess
    from types import SimpleNamespace
    import snipex.replay_buffer as rb
    from snipex.screen_recorder import compress_video_to_target_mb, compute_target_video_bitrate_kbps

    vk, ak, mw = compute_target_video_bitrate_kbps(10.0, 10.0)
    assert vk > 5000 and ak == 96 and mw == 0

    vk2, ak2, mw2 = compute_target_video_bitrate_kbps(120.0, 10.0)
    assert 400 <= vk2 < 700 and mw2 == 1280
    vk3, ak3, mw3 = compute_target_video_bitrate_kbps(180.0, 10.0)
    assert vk3 < 320 and mw3 == 854

    small_mp4 = tmp_path / "small.mp4"
    small_mp4.write_bytes(b"\x00" * 50_000)
    out_small, compressed = compress_video_to_target_mb(small_mp4, target_mb=10.0)
    assert out_small == small_mp4 and compressed is False

    big_mp4 = tmp_path / "big.mp4"
    big_mp4.write_bytes(b"\x00" * (2 * 1024 * 1024))
    seen_cmd: list[str] = []

    monkeypatch.setattr(rb, "find_ffmpeg", lambda _p="": "ffmpeg.exe")
    monkeypatch.setattr("snipex.screen_recorder.probe_video_duration", lambda _p: 30.0)

    def fake_run(cmd, **_kw):
        seen_cmd.extend(cmd)
        Path(cmd[-1]).write_bytes(b"\x00" * (500 * 1024))
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    monkeypatch.setattr(subprocess, "run", fake_run)
    out_big, compressed2 = compress_video_to_target_mb(big_mp4, target_mb=1.0)
    assert compressed2 is True and out_big.exists()
    assert "-b:v" in seen_cmd and "+faststart" in seen_cmd
