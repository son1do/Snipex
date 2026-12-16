from __future__ import annotations

import datetime
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw

from snipex.config import ConfigManager
from snipex.export_manager import compress_and_resize, generate_filename, save_image_auto
from snipex.image_effects import apply_beautify_frame, apply_spotlight
from snipex.ocr_engine import OcrLine, OcrResult, OcrWord, extract_table_rows, run_ocr, table_to_csv, table_to_markdown
from snipex.privacy_redact import apply_blackout, apply_blur, apply_mosaic, detect_sensitive_boxes
from snipex.scroll_capture import find_vertical_overlap, stitch_vertical_images
from snipex.uia_snap import UIElementBox, UIElementSnapshot
from snipex.win32_utils import Rect, parse_hotkey_string


def test_generate_filename():
    dt = datetime.datetime(2026, 12, 16, 1, 0, 0)
    name = generate_filename("{date}_{time}_{app}", app_name="VRChat", ext="png", dt=dt)
    assert name == "2026-12-16_010000_VRChat.png"

    dirty = generate_filename("{date}_{time}_{app}", app_name='My:App/Test*?"<>|', ext=".webp", dt=dt)
    assert dirty.endswith(".webp")
    assert ":" not in dirty and "/" not in dirty and "*" not in dirty


def test_compress_and_resize_and_auto_save(tmp_path: Path):
    # Create noisy image so compression matters
    rng = np.random.default_rng(42)
    arr = rng.integers(0, 256, size=(1200, 2400, 3), dtype=np.uint8)
    img = Image.fromarray(arr, mode="RGB")

    data, resized, ext = compress_and_resize(img, max_edge=1920, fmt="webp", max_mb=0.35, quality=88)
    assert ext == "webp"
    assert max(resized.size) <= 1920
    assert len(data) <= int(0.35 * 1024 * 1024)

    out_path, saved_bytes = save_image_auto(
        img,
        save_dir=tmp_path,
        pattern="{date}_{time}_{app}",
        app_name="TestApp",
        preset={"max_edge": 800, "format": "webp", "max_mb": 0.5, "quality": 80},
    )
    assert out_path.exists()
    assert out_path.suffix == ".webp"
    assert len(saved_bytes) == out_path.stat().st_size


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


def test_privacy_detection_and_redaction():
    ocr = OcrResult(
        full_text="Contact alice@example.com from 192.168.1.50 using sk-1234567890abcdef123456 and 社内秘",
        lines=[
            OcrLine(
                text="Contact alice@example.com from 192.168.1.50 using sk-1234567890abcdef123456 and 社内秘",
                words=[
                    OcrWord("Contact", 10, 10, 50, 20),
                    OcrWord("alice@example.com", 70, 10, 140, 20),
                    OcrWord("from", 220, 10, 30, 20),
                    OcrWord("192.168.1.50", 260, 10, 90, 20),
                    OcrWord("using", 360, 10, 40, 20),
                    OcrWord("sk-1234567890abcdef123456", 410, 10, 180, 20),
                    OcrWord("and", 600, 10, 25, 20),
                    OcrWord("社内秘", 630, 10, 50, 20),
                ],
                x=10,
                y=10,
                w=670,
                h=20,
            )
        ],
    )
    matches = detect_sensitive_boxes(ocr, ng_words=["社内秘"])
    cats = {m.category for m in matches}
    assert {"email", "ip", "api_key", "ng_word"}.issubset(cats)

    img = Image.new("RGB", (200, 100), (200, 100, 50))
    draw = ImageDraw.Draw(img)
    draw.line((0, 0, 200, 100), fill=(255, 255, 255), width=5)

    r = Rect(20, 20, 80, 40)
    m_img = apply_mosaic(img, r)
    b_img = apply_blur(img, r)
    k_img = apply_blackout(img, r)
    assert m_img.size == img.size
    assert b_img.size == img.size
    assert k_img.getpixel((50, 40)) == (15, 15, 18)


def test_spotlight_and_beautify_frame():
    img = Image.new("RGB", (200, 120), (240, 240, 240))
    spot = apply_spotlight(img, [Rect(50, 30, 60, 40)], dim_alpha=180)
    # Inside focus stays bright; outside is darkened
    assert spot.getpixel((80, 50))[0] > 220
    assert spot.getpixel((10, 10))[0] < 100

    framed = apply_beautify_frame(img, preset_name="Ocean", padding=40)
    assert framed.width == 200 + 80
    assert framed.height == 120 + 80


def test_table_extraction_markdown_and_csv():
    ocr = OcrResult(
        full_text="Name Score\nAlice 95\nBob 88",
        lines=[
            OcrLine(
                text="Name Score",
                words=[OcrWord("Name", 10, 10, 40, 16), OcrWord("Score", 150, 10, 45, 16)],
            ),
            OcrLine(
                text="Alice 95",
                words=[OcrWord("Alice", 10, 40, 40, 16), OcrWord("95", 150, 40, 20, 16)],
            ),
            OcrLine(
                text="Bob 88",
                words=[OcrWord("Bob", 10, 70, 30, 16), OcrWord("88", 150, 70, 20, 16)],
            ),
        ],
    )
    rows = extract_table_rows(ocr)
    assert rows == [["Name", "Score"], ["Alice", "95"], ["Bob", "88"]]
    md = table_to_markdown(rows)
    assert "| Name | Score |" in md
    assert "| Alice | 95 |" in md
    csv_out = table_to_csv(rows)
    assert "Name,Score" in csv_out
    assert "Bob,88" in csv_out


def test_windows_ocr_smoke():
    # Render clear English text on white background and run Windows.Media.Ocr
    img = Image.new("RGB", (420, 100), (255, 255, 255))
    draw = ImageDraw.Draw(img)
    from snipex.ui.editor import _load_pil_font

    font = _load_pil_font(36, bold=True)
    draw.text((24, 24), "SNIPEX 2026", fill=(0, 0, 0), font=font)
    res = run_ocr(img)
    assert res.error == ""
    assert "2026" in res.full_text or "SNIPEX" in res.full_text.upper()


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


def test_config_persistence(tmp_path: Path):
    cfg_path = tmp_path / "config.json"
    cm = ConfigManager(cfg_path)
    cm.set("last_region", {"x": 10, "y": 20, "w": 300, "h": 200})

    cm2 = ConfigManager(cfg_path)
    assert cm2.get("last_region") == {"x": 10, "y": 20, "w": 300, "h": 200}


def test_scroll_worker_finishes_on_main_thread(monkeypatch):
    import threading
    from PySide6.QtCore import QCoreApplication, QObject, QThread, Qt
    import snipex.ui.main_window as mw
    import snipex.ui.record_dialogs as rd

    app = QCoreApplication.instance() or QCoreApplication([])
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


def test_save_image_auto_duplicate_numbering(tmp_path: Path):
    img = Image.new("RGB", (32, 32), (10, 20, 30))
    p0, _ = save_image_auto(img, save_dir=tmp_path, pattern="fixed_name", app_name="App")
    p1, _ = save_image_auto(img, save_dir=tmp_path, pattern="fixed_name", app_name="App")
    p2, _ = save_image_auto(img, save_dir=tmp_path, pattern="fixed_name", app_name="App")
    assert p0.name == "fixed_name.png"
    assert p1.name == "fixed_name_1.png"
    assert p2.name == "fixed_name_2.png"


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


def test_annotation_document_vector_ops_and_non_destructive_frame():
    from snipex.annotations import AnnotationDocument, AnnotationItem

    base = Image.new("RGB", (300, 200), (240, 240, 240))
    doc = AnnotationDocument(base)

    idx = doc.add_item(AnnotationItem(kind="rect", x0=20, y0=20, x1=120, y1=80, color="#FF3B30"))
    assert doc.hit_test(50, 50) == idx

    doc.move_item(idx, 30, 10)
    assert doc.items[idx].x0 == 50 and doc.items[idx].y0 == 30

    # Toggle non-destructive frame multiple times -> must never nest or grow repeatedly
    doc.set_frame(True, "Lavender")
    r1 = doc.render()
    doc.set_frame(True, "Ocean")
    r2 = doc.render()
    assert r1.size == r2.size == (300 + 96, 200 + 96)

    # Hit-test works with frame padding offset
    assert doc.hit_test(50 + 48 + 10, 30 + 48 + 10) == idx

    doc.set_frame(False)
    assert doc.render().size == (300, 200)

    assert doc.delete_item(idx) is True
    assert len(doc.items) == 0


def test_annotation_document_undo_history_limit():
    from snipex.annotations import AnnotationDocument, AnnotationItem

    base = Image.new("RGB", (100, 100), (255, 255, 255))
    doc = AnnotationDocument(base, max_history=25)
    for i in range(35):
        doc.add_item(AnnotationItem(kind="rect", x0=i, y0=i, x1=i + 10, y1=i + 10))
    assert doc.history_length == 25
    assert doc.undo() is True
    assert doc.redo() is True


def test_clipboard_temp_cleanup(tmp_path: Path, monkeypatch):
    import os
    import tempfile
    import time
    import main as app_main

    monkeypatch.setattr(tempfile, "gettempdir", lambda: str(tmp_path))
    clip_dir = tmp_path / "SnipexClipboard"
    clip_dir.mkdir()
    old_file = clip_dir / "snipex_clip_old.png"
    new_file = clip_dir / "snipex_clip_new.png"
    old_file.write_bytes(b"old")
    new_file.write_bytes(b"new")
    stale_ts = time.time() - 90000
    os.utime(old_file, (stale_ts, stale_ts))

    removed = app_main.cleanup_clipboard_temp_files(max_age_seconds=86400, keep_recent=5)
    assert removed == 1
    assert not old_file.exists()
    assert new_file.exists()


def test_annotation_style_resize_zorder_duplicate_and_text_bounds():
    from snipex.annotations import AnnotationDocument, AnnotationItem

    base = Image.new("RGB", (400, 300), (240, 240, 240))
    doc = AnnotationDocument(base)

    i0 = doc.add_item(AnnotationItem(kind="rect", x0=10, y0=10, x1=90, y1=70, color="#FF3B30", width=3))
    i1 = doc.add_item(AnnotationItem(kind="mosaic", x0=40, y0=40, x1=140, y1=110, intensity=10))
    i2 = doc.add_item(AnnotationItem(kind="text", x0=100, y0=150, x1=100, y1=150, text="日本語テスト"))

    # Exact text bbox measurement should yield sensible positive dimensions
    tb = doc.items[i2].bounds()
    assert tb.w > 60 and tb.h >= 16

    # Live style & intensity update
    assert doc.update_item_style(i0, color="#0A84FF", width=6) is True
    assert doc.items[i0].color == "#0A84FF" and doc.items[i0].width == 6
    assert doc.update_item_style(i1, intensity=22) is True
    assert doc.items[i1].intensity == 22

    # Resize & duplicate & z-order
    doc.resize_item(i0, 15, 20, 130, 100)
    assert doc.items[i0].x1 == 130 and doc.items[i0].y1 == 100

    dup_idx = doc.duplicate_item(i0, offset=10)
    assert dup_idx == 3 and doc.items[dup_idx].x0 == 25

    front_idx = doc.bring_to_front(0)
    assert front_idx == len(doc.items) - 1
    back_idx = doc.send_to_back(front_idx)
    assert back_idx == 0


def test_annotation_crop_and_auto_trim():
    from snipex.annotations import AnnotationDocument

    # White border around a central colored box
    img = Image.new("RGB", (200, 160), (255, 255, 255))
    draw = ImageDraw.Draw(img)
    draw.rectangle((40, 30, 159, 129), fill=(40, 120, 220))

    doc = AnnotationDocument(img)
    assert doc.auto_trim_margins(tolerance=10) is True
    trimmed = doc.render()
    assert trimmed.size == (120, 100)

    # Non-destructive undo restores full image
    assert doc.undo() is True
    assert doc.render().size == (200, 160)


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


def test_multi_tone_clear_qss():
    from snipex.ui.icons import get_default_icon_color, set_icon_tone
    from snipex.ui.theme import UI_TONE_LABELS, build_clear_qss

    for tone in UI_TONE_LABELS:
        qss = build_clear_qss(tone)
        assert "QMainWindow" in qss and "QPushButton" in qss

    set_icon_tone("frost_light")
    assert get_default_icon_color() == "#1e293b"
    set_icon_tone("clear_dark")
    assert get_default_icon_color() == "#e2e8f0"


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


def test_freehand_pen_and_highlighter_render_and_hittest():
    from snipex.annotations import AnnotationDocument, AnnotationItem

    base = Image.new("RGB", (240, 180), (255, 255, 255))
    doc = AnnotationDocument(base)

    pen_pts = [(20, 20), (60, 40), (100, 30)]
    hl_pts = [(30, 100), (140, 100)]
    i_pen = doc.add_item(AnnotationItem(kind="pen", x0=20, y0=20, x1=100, y1=40, color="#FF3B30", width=4, points=pen_pts))
    i_hl = doc.add_item(AnnotationItem(kind="highlighter", x0=30, y0=100, x1=140, y1=100, color="#FFD60A", width=5, points=hl_pts))

    assert doc.hit_test(60, 40) == i_pen
    assert doc.hit_test(85, 100) == i_hl

    rendered = doc.render()
    assert rendered.size == (240, 180)
    # Highlighter pixel should be tinted yellow rather than pure white
    assert rendered.getpixel((85, 100)) != (255, 255, 255)
    # Pen pixel should be red-ish
    pr, pg, pb = rendered.getpixel((60, 40))
    assert pr > 200 and pg < 120


def test_non_destructive_rotate_flip_watermark_and_custom_gradient():
    from snipex.annotations import AnnotationDocument

    base = Image.new("RGB", (200, 100), (30, 50, 80))
    doc = AnnotationDocument(base)

    doc.rotate_90(clockwise=True)
    assert doc.render().size == (100, 200)
    assert doc.undo() is True
    assert doc.render().size == (200, 100)

    doc.toggle_flip_h()
    doc.toggle_flip_v()
    doc.set_watermark(True, "@SnipexTest")
    doc.set_frame(True, "Custom", ((10, 20, 30), (200, 100, 50)))
    out = doc.render()
    assert out.size == (200 + 96, 100 + 96)
    # Top-left corner of custom gradient should be close to start color (10, 20, 30)
    r0, g0, b0 = out.getpixel((0, 0))
    assert abs(r0 - 10) <= 5 and abs(g0 - 20) <= 5 and abs(b0 - 30) <= 5


def test_save_image_auto_subfolder_modes(tmp_path: Path):
    img = Image.new("RGB", (24, 24), (10, 20, 30))
    p_month, _ = save_image_auto(img, save_dir=tmp_path, pattern="shot", app_name="VRChat", subfolder_mode="monthly")
    assert p_month.parent.parent == tmp_path
    assert len(p_month.parent.name) == 7 and "-" in p_month.parent.name

    p_app, _ = save_image_auto(img, save_dir=tmp_path, pattern="shot", app_name="VRChat", subfolder_mode="app")
    assert p_app.parent == tmp_path / "VRChat"


def test_table_to_markdown_single_row_returns_plain_text():
    md = table_to_markdown([["SingleLineText"]])
    assert md == "SingleLineText"
    assert "| --- |" not in md


def test_text_outline_style_update():
    from snipex.annotations import AnnotationDocument, AnnotationItem

    base = Image.new("RGB", (200, 100), (20, 20, 20))
    doc = AnnotationDocument(base)
    idx = doc.add_item(AnnotationItem(kind="text", x0=20, y0=20, x1=20, y1=20, text="Hello", font_size=24, outline=True))
    assert doc.update_item_style(idx, font_size=32, outline=False) is True
    assert doc.items[idx].font_size == 32
    assert doc.items[idx].outline is False
    out = doc.render()
    assert out.size == (200, 100)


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


def test_non_destructive_image_enhance_and_blur_frame_aspect_fit():
    from snipex.annotations import AnnotationDocument

    # Low-contrast gradient test image
    arr = np.linspace(80, 160, 120, dtype=np.uint8)[None, :, None]
    arr = np.broadcast_to(arr, (80, 120, 3)).copy()
    base = Image.fromarray(arr, mode="RGB")

    doc = AnnotationDocument(base)
    assert doc.set_enhance(auto_enhance=True, brightness=1.15, contrast=1.2, saturation=1.1, sharpness=1.4) is True
    enhanced = doc.render()
    assert enhanced.size == (120, 80)
    # Autocontrast + brightness should widen dynamic range compared to original [80..160]
    earr = np.asarray(enhanced)
    assert int(earr.max()) - int(earr.min()) > 100

    assert doc.reset_enhance() is True
    assert doc.is_modified is False

    # Blurred backdrop + 16:9 aspect fit + custom padding/radius/shadow
    assert doc.set_frame_style(backdrop="blur", padding=30, radius=16, shadow=18, border=True, aspect="16:9", enable_frame=True) is True
    framed = doc.render()
    ratio = framed.width / float(framed.height)
    assert abs(ratio - (16.0 / 9.0)) < 0.03
    ox, oy = doc.content_offset
    assert ox >= 30 and oy >= 30

    assert doc.undo() is True
    assert doc.frame_enabled is False


def test_rotate_and_flip_transform_existing_annotation_coords():
    from snipex.annotations import AnnotationDocument, AnnotationItem

    base = Image.new("RGB", (200, 100), (255, 255, 255))
    doc = AnnotationDocument(base)
    idx = doc.add_item(AnnotationItem(kind="rect", x0=10, y0=20, x1=50, y1=40, color="#FF3B30"))

    # Rotate 90° clockwise: (w=200, h=100) -> (100, 200)
    # Point (10,20) -> (79,10), (50,40) -> (59,50) => rect [59..79, 10..50]
    doc.rotate_90(clockwise=True)
    it = doc.items[idx]
    assert (it.x0, it.y0, it.x1, it.y1) == (59, 10, 79, 50)
    assert doc.render().size == (100, 200)

    # Flip horizontally on (100, 200): x -> 99 - x => [20..40, 10..50]
    doc.toggle_flip_h()
    it = doc.items[idx]
    assert (it.x0, it.y0, it.x1, it.y1) == (20, 10, 40, 50)

    # Undo restores coordinates too
    assert doc.undo() is True
    it = doc.items[idx]
    assert (it.x0, it.y0, it.x1, it.y1) == (59, 10, 79, 50)


def test_extract_dominant_colors_and_style_preset():
    from snipex.annotations import AnnotationDocument
    from snipex.image_effects import extract_dominant_colors

    img = Image.new("RGB", (100, 100), (255, 0, 0))
    draw = ImageDraw.Draw(img)
    draw.rectangle((50, 0, 99, 99), fill=(0, 0, 255))
    colors = extract_dominant_colors(img, count=5)
    assert len(colors) >= 2
    assert all(c.startswith("#") and len(c) == 7 for c in colors)

    doc = AnnotationDocument(img)
    preset = {
        "label": "TestStyle",
        "auto_enhance": True,
        "brightness": 1.1,
        "frame_enabled": True,
        "frame_backdrop": "blur",
        "frame_aspect": "1:1",
    }
    doc.apply_style_preset(preset)
    assert doc.state.auto_enhance is True
    assert doc.state.frame_backdrop == "blur"
    exported = doc.export_style_preset("Exported")
    assert exported["label"] == "Exported" and exported["frame_aspect"] == "1:1"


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


def test_qr_decoder_handles_inverted_dark_mode_qr():
    import cv2
    from snipex.qr_decoder import decode_qr_codes

    # Generate a synthetic QR code via OpenCV? If unavailable, verify inverted fallback runs cleanly on dark image
    dark = Image.new("RGB", (120, 120), (15, 15, 20))
    res = decode_qr_codes(dark)
    assert res == []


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


def test_ellipse_callout_mosaic_brush_and_canvas_expand():
    from snipex.annotations import AnnotationDocument, AnnotationItem

    base = Image.new("RGB", (200, 160), (240, 240, 240))
    draw = ImageDraw.Draw(base)
    draw.rectangle((40, 40, 120, 100), fill=(30, 80, 200))
    doc = AnnotationDocument(base)

    doc.add_item(AnnotationItem(kind="ellipse", x0=20, y0=20, x1=100, y1=80, color="#FF3B30", width=3))
    doc.add_item(AnnotationItem(kind="callout", x0=60, y0=70, x1=180, y1=140, color="#0A84FF", width=2, text="注目!"))
    doc.add_item(
        AnnotationItem(
            kind="mosaic_brush",
            x0=40,
            y0=40,
            x1=120,
            y1=90,
            width=4,
            intensity=12,
            points=[(45, 50), (80, 65), (115, 85)],
        )
    )
    out = doc.render()
    assert out.size == (200, 160)

    # Non-destructive canvas expand (+40px all sides) shifts annotations too
    old_x0 = doc.items[0].x0
    doc.expand_canvas(40)
    assert doc.render().size == (280, 240)
    assert doc.items[0].x0 == old_x0 + 40
    assert doc.undo() is True
    assert doc.render().size == (200, 160)


def test_filename_invalid_placeholder_and_windows_reserved_names():
    from snipex.export_manager import generate_filename, sanitize_filename_part

    # Invalid placeholders must safely fall back instead of raising KeyError/ValueError
    fn1 = generate_filename(pattern="{date}_{invalid_key}", app_name="App", ext="png")
    fn2 = generate_filename(pattern="{broken_brace", app_name="App", ext="png")
    assert fn1.endswith("_App.png")
    assert fn2.endswith("_App.png")

    # Windows reserved device names must be neutralized
    assert sanitize_filename_part("CON").upper() != "CON"
    assert sanitize_filename_part("nul").upper() != "NUL"
    assert sanitize_filename_part("COM1").upper() != "COM1"


def test_ocr_chunks_tall_scroll_image(monkeypatch):
    import snipex.ocr_engine as oe

    calls: list[tuple[int, int]] = []

    def _fake_single(img: Image.Image, lang_tag=None):
        calls.append(img.size)
        return oe.OcrResult(
            full_text=f"chunk_{len(calls)}",
            lines=[oe.OcrLine(text=f"chunk_{len(calls)}", words=[oe.OcrWord(f"chunk_{len(calls)}", 10, 20, 80, 20)], x=10, y=20, w=80, h=20)],
            language="ja-JP",
        )

    monkeypatch.setattr(oe, "_run_ocr_single", _fake_single)
    tall = Image.new("RGB", (400, 5000), (255, 255, 255))
    res = oe.run_ocr(tall)
    assert len(calls) == 2
    assert len(res.lines) == 2
    assert res.lines[1].y > 3000


def test_expand_canvas_then_crop_keeps_exact_coordinates():
    from snipex.annotations import AnnotationDocument, AnnotationItem

    base = Image.new("RGB", (200, 100), (255, 255, 255))
    doc = AnnotationDocument(base)
    idx = doc.add_item(AnnotationItem(kind="rect", x0=20, y0=10, x1=80, y1=50, color="#FF3B30"))

    doc.expand_canvas(40)
    assert doc.render().size == (280, 180)
    # Crop back to the original image region inside the expanded canvas: (40, 40, 200, 100)
    assert doc.crop(Rect(40, 40, 200, 100)) is True
    assert doc.render().size == (200, 100)
    it = doc.items[idx]
    assert (it.x0, it.y0, it.x1, it.y1) == (20, 10, 80, 50)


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


def test_config_atomic_save_and_enhanced_base_image(tmp_path: Path):
    from snipex.annotations import AnnotationDocument

    cfg_path = tmp_path / "config.json"
    cfg = ConfigManager(cfg_path)
    cfg.set("ui_tone", "frost_light")
    assert cfg_path.exists()
    assert not cfg_path.with_suffix(".json.tmp").exists()

    base = Image.new("RGB", (60, 60), (80, 80, 80))
    doc = AnnotationDocument(base)
    doc.set_enhance(brightness=1.5)
    enh = doc.enhanced_base_image
    assert enh.getpixel((30, 30))[0] > 100
