from __future__ import annotations

import datetime
from pathlib import Path

import numpy as np
from PIL import Image

from snipex.config import ConfigManager
from snipex.export_manager import (
    compress_and_resize,
    generate_filename,
    resolve_unique_output_path,
    save_image_auto,
)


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


def test_config_persistence(tmp_path: Path):
    cfg_path = tmp_path / "config.json"
    cm = ConfigManager(cfg_path)
    cm.set("last_region", {"x": 10, "y": 20, "w": 300, "h": 200})

    cm2 = ConfigManager(cfg_path)
    assert cm2.get("last_region") == {"x": 10, "y": 20, "w": 300, "h": 200}


def test_save_image_auto_duplicate_numbering(tmp_path: Path):
    img = Image.new("RGB", (32, 32), (10, 20, 30))
    p0, _ = save_image_auto(img, save_dir=tmp_path, pattern="fixed_name", app_name="App")
    p1, _ = save_image_auto(img, save_dir=tmp_path, pattern="fixed_name", app_name="App")
    p2, _ = save_image_auto(img, save_dir=tmp_path, pattern="fixed_name", app_name="App")
    assert p0.name == "fixed_name.png"
    assert p1.name == "fixed_name_1.png"
    assert p2.name == "fixed_name_2.png"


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


def test_save_image_auto_subfolder_modes(tmp_path: Path):
    img = Image.new("RGB", (24, 24), (10, 20, 30))
    p_month, _ = save_image_auto(img, save_dir=tmp_path, pattern="shot", app_name="VRChat", subfolder_mode="monthly")
    assert p_month.parent.parent == tmp_path
    assert len(p_month.parent.name) == 7 and "-" in p_month.parent.name

    p_app, _ = save_image_auto(img, save_dir=tmp_path, pattern="shot", app_name="VRChat", subfolder_mode="app")
    assert p_app.parent == tmp_path / "VRChat"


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


def test_resolve_unique_output_path_shared_helper(tmp_path: Path):
    p1 = resolve_unique_output_path(tmp_path, "{app}", "App", "mp4", subfolder_mode="app")
    assert p1.parent == tmp_path / "App"
    assert p1.name == "App.mp4"
    p1.write_bytes(b"1")

    p2 = resolve_unique_output_path(tmp_path, "{app}", "App", "mp4", subfolder_mode="app")
    assert p2.name == "App_1.mp4"


def test_jpeg_export_composites_rgba_onto_white():
    import io

    from snipex.export_manager import encode_image

    rgba = Image.new("RGBA", (40, 40), (0, 0, 0, 0))
    data, ext = encode_image(rgba, fmt="jpg", quality=95)
    assert ext == "jpg"
    decoded = Image.open(io.BytesIO(data)).convert("RGB")
    r, g, b = decoded.getpixel((20, 20))
    assert r > 240 and g > 240 and b > 240
