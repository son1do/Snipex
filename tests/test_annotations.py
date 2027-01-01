from __future__ import annotations

import numpy as np
from PIL import Image, ImageDraw

from snipex.annotations import AnnotationDocument, AnnotationItem
from snipex.image_effects import apply_beautify_frame, apply_spotlight
from snipex.win32_utils import Rect


def test_spotlight_and_beautify_frame():
    img = Image.new("RGB", (200, 120), (240, 240, 240))
    spot = apply_spotlight(img, [Rect(50, 30, 60, 40)], dim_alpha=180)
    # Inside focus stays bright; outside is darkened
    assert spot.getpixel((80, 50))[0] > 220
    assert spot.getpixel((10, 10))[0] < 100

    framed = apply_beautify_frame(img, preset_name="Ocean", padding=40)
    assert framed.width == 200 + 80
    assert framed.height == 120 + 80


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


def test_annotation_document_intermediate_render_caches():
    img = Image.new("RGB", (240, 160), (40, 70, 120))
    doc = AnnotationDocument(img)
    doc.set_enhance(brightness=1.15, sharpness=1.3)

    first = doc.render()
    base_cached_1 = doc._base_cache
    enh_cached_1 = doc._enh_cache
    assert base_cached_1 is not None and enh_cached_1 is not None

    # Adding an annotation should reuse both base and enhanced caches without recomputing
    doc.add_item(AnnotationItem(kind="rect", x0=10, y0=10, x1=80, y1=60))
    second = doc.render()
    assert doc._base_cache[0] == base_cached_1[0]
    assert doc._enh_cache[0] == enh_cached_1[0]
    assert second.size == first.size

    # Changing enhancement invalidates enhanced cache while preserving base cache
    doc.set_enhance(brightness=1.25)
    doc.render()
    assert doc._base_cache[0] == base_cached_1[0]
    assert doc._enh_cache[0] != enh_cached_1[0]


def test_reset_style_restores_both_enhance_and_frame():
    img = Image.new("RGB", (200, 140), (60, 100, 160))
    doc = AnnotationDocument(img)
    doc.apply_style_preset(
        {
            "auto_enhance": True,
            "brightness": 1.15,
            "contrast": 1.2,
            "saturation": 1.3,
            "sharpness": 1.5,
            "frame_enabled": True,
            "frame_backdrop": "blur",
            "frame_padding": 56,
            "frame_radius": 18,
            "frame_shadow": 30,
            "frame_border": False,
            "frame_aspect": "16:9",
        }
    )
    styled = doc.render()
    assert styled.size != img.size

    assert doc.reset_style() is True
    restored = doc.render()
    assert restored.size == img.size
    assert np.array_equal(np.array(restored), np.array(img))
    assert doc.reset_style() is False


def test_photo_grading_free_rotate_color_pop_and_reset():
    # Two-tone red/blue image to verify color pop keeps red and desaturates blue
    img = Image.new("RGB", (200, 120), (30, 80, 220))
    ImageDraw.Draw(img).rectangle((20, 20, 90, 90), fill=(240, 40, 40))
    doc = AnnotationDocument(img)

    assert doc.set_photo_grading(
        temperature=0.4,
        tint=-0.2,
        highlights=-0.3,
        shadows=0.4,
        vignette=0.6,
        color_pop_enabled=True,
        color_pop_color="#F02828",
        color_pop_tolerance=35.0,
        free_angle=12.0,
    )
    out = doc.render()
    assert out.size == img.size
    assert not np.array_equal(np.array(out), np.array(img))

    assert doc.reset_style() is True
    assert np.array_equal(np.array(doc.render()), np.array(img))


def test_color_key_transparency_and_shape_cutouts():
    img = Image.new("RGB", (180, 120), (255, 255, 255))
    ImageDraw.Draw(img).rectangle((50, 30, 130, 90), fill=(40, 100, 200))
    doc = AnnotationDocument(img)

    doc.add_color_key((255, 255, 255), tolerance=25)
    keyed = doc.render()
    assert keyed.mode == "RGBA"
    assert keyed.getpixel((5, 5))[3] == 0
    assert keyed.getpixel((90, 60))[3] == 255

    assert doc.set_shape_cutout("circle") is True
    circ = doc.render()
    assert circ.mode == "RGBA"
    assert circ.size == (120, 120)
    assert circ.getpixel((0, 0))[3] == 0
    assert circ.getpixel((60, 60))[3] == 255

    assert doc.set_shape_cutout("rounded", radius=24) is True
    rnd = doc.render()
    assert rnd.mode == "RGBA"
    assert rnd.size == (180, 120)
    assert rnd.getpixel((0, 0))[3] == 0


def test_focus_blur_curved_double_dashed_arrows_and_image_stamp():
    import io

    img = Image.new("RGB", (240, 180), (40, 50, 70))
    ImageDraw.Draw(img).rectangle((10, 10, 230, 170), outline=(220, 220, 220), width=4)
    doc = AnnotationDocument(img)

    doc.add_item(AnnotationItem(kind="focus_blur", x0=60, y0=40, x1=180, y1=140, intensity=10))
    doc.add_item(
        AnnotationItem(kind="arrow", x0=20, y0=20, x1=180, y1=120, arrow_style="curve", line_style="dashed", width=4)
    )
    doc.add_item(
        AnnotationItem(kind="arrow", x0=20, y0=150, x1=200, y1=150, arrow_style="double", line_style="solid", width=3)
    )
    doc.add_item(AnnotationItem(kind="rect", x0=30, y0=30, x1=100, y1=80, line_style="dashed", width=3))
    doc.add_item(AnnotationItem(kind="ellipse", x0=110, y0=30, x1=210, y1=90, line_style="dashed", width=3))

    buf = io.BytesIO()
    Image.new("RGBA", (40, 40), (255, 200, 0, 255)).save(buf, format="PNG")
    doc.add_item(AnnotationItem(kind="image_stamp", x0=90, y0=60, x1=130, y1=100, stamp_bytes=buf.getvalue()))

    out = doc.render()
    assert out.size == img.size
    # Stamp center should reflect bright yellow
    r, g, b = out.getpixel((110, 80))
    assert r > 200 and g > 150 and b < 80


def test_history_timeline_labels_and_jump():
    img = Image.new("RGB", (120, 80), (20, 30, 40))
    doc = AnnotationDocument(img)
    doc.add_item(AnnotationItem(kind="rect", x0=10, y0=10, x1=50, y1=50))
    doc.set_photo_grading(vignette=0.5)
    doc.set_shape_cutout("circle")

    labels = doc.history_labels
    assert len(labels) == 4
    assert labels[0] == "初期状態"
    assert doc.history_index == 3

    assert doc.jump_to_history(1) is True
    assert doc.history_index == 1
    assert len(doc.items) == 1
    assert doc.state.vignette == 0.0
    assert doc.jump_to_history(3) is True
    assert doc.state.cutout_shape == "circle"


def test_style_preset_preserves_photo_grading_and_grain_fade():
    img = Image.new("RGB", (140, 100), (60, 90, 140))
    doc = AnnotationDocument(img)
    doc.set_photo_grading(
        temperature=0.35,
        tint=-0.15,
        highlights=-0.25,
        shadows=0.3,
        vignette=0.45,
        grain=0.4,
        fade=0.3,
        color_pop_enabled=True,
        color_pop_color="#FF9500",
        free_angle=6.0,
    )
    exported = doc.export_style_preset("My Film")
    assert exported["grain"] == 0.4
    assert exported["fade"] == 0.3
    assert exported["temperature"] == 0.35

    doc2 = AnnotationDocument(img)
    doc2.apply_style_preset(exported)
    assert doc2.state.grain == 0.4
    assert doc2.state.fade == 0.3
    assert doc2.state.vignette == 0.45
    assert "My Film" in doc2.history_labels[-1]


def test_rgba_preserved_with_highlighter_callout_watermark():
    img = Image.new("RGB", (180, 140), (255, 255, 255))
    ImageDraw.Draw(img).rectangle((40, 40, 140, 100), fill=(30, 120, 200))
    doc = AnnotationDocument(img)
    doc.add_color_key((255, 255, 255), tolerance=20)
    doc.add_item(AnnotationItem(kind="highlighter", x0=50, y0=50, x1=120, y1=80, points=[(50, 50), (120, 80)]))
    doc.add_item(AnnotationItem(kind="callout", x0=45, y0=45, x1=130, y1=95, text="Hi"))
    doc.set_watermark(True, "@Snipex")

    out = doc.render()
    assert out.mode == "RGBA"
    assert out.getpixel((5, 5))[3] == 0


def test_curved_arrow_hit_test_matches_midpoint_curve():
    # Horizontal arrow from (20, 100) to (220, 100) curves upward/downward by ~48px
    item = AnnotationItem(kind="arrow", x0=20, y0=100, x1=220, y1=100, arrow_style="curve", width=4)
    # Bezier midpoint at t=0.5 is offset by 0.5 * bend (~24px) from straight line
    assert item.hit_test(120, 124) is True
    assert item.hit_test(120, 20) is False


def test_watermark_custom_positions_opacity_and_tile():
    import numpy as np

    base = Image.new("RGB", (240, 160), (20, 24, 34))
    doc = AnnotationDocument(base)
    for pos in ("br", "bl", "tr", "tl", "center", "tile"):
        doc.set_watermark(True, "@SnipexTest", pos=pos, opacity=0.8)
        rendered = doc.render().convert("RGB")
        diff = np.abs(np.asarray(rendered, dtype=np.int16) - np.asarray(base, dtype=np.int16)).sum()
        assert diff > 0, f"watermark did not render for pos={pos}"
    assert doc.state.watermark_pos == "tile"
    assert abs(doc.state.watermark_opacity - 0.8) < 1e-6


def test_expand_canvas_preserves_rgba_alpha():
    img = Image.new("RGB", (100, 80), (255, 255, 255))
    ImageDraw.Draw(img).rectangle((20, 20, 80, 60), fill=(30, 120, 200))
    doc = AnnotationDocument(img)
    doc.add_color_key((255, 255, 255), tolerance=20)
    doc.expand_canvas(20)
    out = doc.render()
    assert out.mode == "RGBA"
    assert out.size == (140, 120)
    assert out.getpixel((5, 5))[3] == 0
    assert out.getpixel((70, 60))[3] == 255


def test_load_image_for_editor_preserves_png_alpha(tmp_path: Path):
    from snipex.annotations import load_image_for_editor

    rgba_path = tmp_path / "alpha.png"
    rgba = Image.new("RGBA", (64, 48), (0, 0, 0, 0))
    ImageDraw.Draw(rgba).rectangle((16, 12, 48, 36), fill=(255, 80, 40, 255))
    rgba.save(rgba_path, format="PNG")

    loaded = load_image_for_editor(rgba_path)
    assert loaded.mode == "RGBA"
    doc = AnnotationDocument(loaded)
    out = doc.render()
    assert out.mode == "RGBA"
    assert out.getpixel((2, 2))[3] == 0
    assert out.getpixel((32, 24))[3] == 255

    opaque_path = tmp_path / "opaque.png"
    Image.new("RGBA", (32, 32), (10, 20, 30, 255)).save(opaque_path, format="PNG")
    assert load_image_for_editor(opaque_path).mode == "RGB"


def test_bg_fill_and_custom_png_logo_watermark():
    import io
    import numpy as np

    rgba = Image.new("RGBA", (160, 120), (0, 0, 0, 0))
    ImageDraw.Draw(rgba).rectangle((50, 30, 110, 90), fill=(220, 40, 40, 255))
    doc = AnnotationDocument(rgba)

    # Solid backdrop replacement (#16)
    assert doc.set_bg_fill("solid", color="#0EA5E9") is True
    filled = doc.render()
    assert filled.mode == "RGB"
    assert filled.getpixel((5, 5)) == (14, 165, 233)
    assert doc.undo() is True
    assert doc.render().mode == "RGBA"

    # Custom PNG logo watermark (#20)
    logo = Image.new("RGBA", (40, 40), (255, 255, 255, 255))
    buf = io.BytesIO()
    logo.save(buf, format="PNG")
    before = doc.render().convert("RGB")
    doc.set_watermark(True, pos="tile", opacity=0.8, logo_bytes=buf.getvalue())
    after = doc.render().convert("RGB")
    diff = np.abs(np.asarray(after, dtype=np.int16) - np.asarray(before, dtype=np.int16)).sum()
    assert diff > 0


def test_annotation_opacity_shadow_and_layer_controls():
    import numpy as np

    base = Image.new("RGB", (180, 120), (240, 240, 240))
    doc = AnnotationDocument(base)
    idx0 = doc.add_item(AnnotationItem(kind="rect", x0=20, y0=20, x1=90, y1=80, color="#FF3B30", width=4, opacity=0.5, shadow=True))
    idx1 = doc.add_item(AnnotationItem(kind="ellipse", x0=50, y0=30, x1=140, y1=100, color="#0A84FF", width=4))
    rendered = doc.render()
    assert np.abs(np.asarray(rendered, dtype=np.int16) - np.asarray(base, dtype=np.int16)).sum() > 0

    # Layer lock blocks hit_test & move (#25)
    assert doc.hit_test(130, 60) == idx1
    assert doc.toggle_item_lock(idx1) is True
    assert doc.hit_test(130, 60) is None
    doc.move_item(idx1, 10, 10)
    assert doc.items[idx1].x0 == 50

    # Layer visibility hides item from render
    assert doc.toggle_item_visibility(idx0) is True
    assert doc.items[idx0].visible is False

    # Layer reorder swaps order
    new_idx = doc.move_item_order(0, 1)
    assert new_idx == 1
    assert doc.items[1].kind == "rect"


def test_sticker_outline_and_rgb_levels_adjustment():
    import numpy as np

    rgba = Image.new("RGBA", (120, 120), (0, 0, 0, 0))
    ImageDraw.Draw(rgba).rectangle((40, 40, 80, 80), fill=(20, 120, 220, 255))
    doc = AnnotationDocument(rgba)

    # Sticker outline expands opaque border around cutout (#11)
    assert doc.set_sticker_outline(True, width=8) is True
    outlined = doc.render()
    assert outlined.mode == "RGBA"
    # Pixel 4px outside the original square (36, 60) becomes opaque white outline
    assert outlined.getpixel((36, 60))[3] > 180
    assert doc.undo() is True
    assert doc.render().getpixel((36, 60))[3] == 0

    # RGB levels adjustment (#16)
    mid = Image.new("RGB", (60, 60), (128, 128, 128))
    doc2 = AnnotationDocument(mid)
    assert doc2.set_levels(black=20, gamma=1.5, white=235) is True
    brightened = doc2.render()
    assert brightened.getpixel((30, 30))[0] > 128


def test_extended_photo_params_and_presets():
    import numpy as np
    from snipex.config import DEFAULT_CONFIG

    img = Image.new("RGB", (140, 100), (110, 125, 140))
    ImageDraw.Draw(img).rectangle((20, 20, 70, 80), fill=(245, 240, 230))
    ImageDraw.Draw(img).rectangle((80, 25, 125, 75), fill=(70, 95, 130))
    doc = AnnotationDocument(img)

    # New photo grading params: vibrance, clarity, dehaze, bloom
    assert doc.set_photo_grading(vibrance=0.4, clarity=0.35, dehaze=0.3, bloom=0.45) is True
    rendered = doc.render()
    diff = np.abs(np.asarray(rendered, dtype=np.int16) - np.asarray(img, dtype=np.int16)).sum()
    assert diff > 0

    # Export & reset roundtrip
    exported = doc.export_style_preset("CustomTest")
    assert exported["vibrance"] == 0.4 and exported["clarity"] == 0.35
    assert exported["dehaze"] == 0.3 and exported["bloom"] == 0.45
    assert doc.reset_style() is True
    assert doc.state.vibrance == 0.0 and doc.state.clarity == 0.0
    assert doc.state.dehaze == 0.0 and doc.state.bloom == 0.0

    # All built-in photo presets apply cleanly
    presets = DEFAULT_CONFIG["editor_style_presets"]
    assert len(presets) >= 14
    for key in ("photo_teal_orange", "photo_night_neon", "photo_clear_landscape", "photo_pastel_dream"):
        assert key in presets
        doc.apply_style_preset(presets[key])
        assert doc.render().size == img.size


def test_free_angle_rotation_full_range_crop_and_fit_modes():
    img = Image.new("RGB", (160, 100), (40, 120, 210))
    doc = AnnotationDocument(img)

    # Full -180..+180 range in 'crop' mode keeps original aspect/dimensions without black corners
    assert doc.set_photo_grading(free_angle=135.5, free_angle_mode="crop") is True
    out_crop = doc.render()
    assert out_crop.size == (100, 160) or out_crop.size == (160, 100)
    assert out_crop.getpixel((0, 0)) != (0, 0, 0)

    # 'fit' mode expands canvas and keeps corners transparent (RGBA)
    assert doc.set_photo_grading(free_angle=30.0, free_angle_mode="fit") is True
    out_fit = doc.render()
    assert out_fit.mode == "RGBA"
    assert out_fit.width > img.width and out_fit.height > img.height
    assert out_fit.getpixel((0, 0))[3] == 0

    # Reset clears both angle and mode
    assert doc.reset_style() is True
    assert doc.state.free_angle == 0.0 and doc.state.free_angle_mode == "crop"


def test_hsl_mixer_auto_wb_denoise_and_clipping_overlay():
    import numpy as np
    from snipex.image_effects import build_clipping_overlay_image, compute_wb_from_gray_point

    # Image with distinct red and blue halves
    img = Image.new("RGB", (120, 80), (220, 40, 40))
    ImageDraw.Draw(img).rectangle((60, 0, 120, 80), fill=(40, 80, 220))
    doc = AnnotationDocument(img)

    # Adjust only 'blue' band lightness/saturation -> blue half changes, red half stays nearly identical
    assert doc.set_hsl_band("blue", hue=0.3, sat=-0.5, light=0.25) is True
    out = doc.render()
    assert out.getpixel((90, 40)) != img.getpixel((90, 40))
    red_diff = sum(abs(a - b) for a, b in zip(out.getpixel((20, 40)), img.getpixel((20, 40))))
    assert red_diff < 12

    # Auto WB from bluish gray point yields positive temperature
    temp, tint = compute_wb_from_gray_point((110, 125, 165))
    assert temp > 0.2 and -1.0 <= tint <= 1.0

    # Denoise reduces synthetic noise variance
    rng = np.random.default_rng(0)
    noisy = np.clip(128 + rng.integers(-25, 26, size=(80, 80, 3)), 0, 255).astype(np.uint8)
    doc_n = AnnotationDocument(Image.fromarray(noisy, mode="RGB"))
    assert doc_n.set_photo_grading(denoise=0.7) is True
    clean = np.asarray(doc_n.render(), dtype=np.float32)
    assert float(clean.std()) < float(noisy.astype(np.float32).std())

    # Clipping overlay marks blown white (red) and crushed black (blue)
    clip_src = Image.new("RGB", (60, 20), (120, 120, 120))
    ImageDraw.Draw(clip_src).rectangle((0, 0, 19, 19), fill=(255, 255, 255))
    ImageDraw.Draw(clip_src).rectangle((40, 0, 59, 19), fill=(0, 0, 0))
    ov = build_clipping_overlay_image(clip_src)
    assert ov.getpixel((5, 5))[0] > 200 and ov.getpixel((5, 5))[3] > 100
    assert ov.getpixel((50, 5))[2] > 200 and ov.getpixel((50, 5))[3] > 100
    assert ov.getpixel((30, 5))[3] == 0


def test_clone_stamp_and_local_retouch_brushes():
    from snipex.retouch import apply_clone_stroke, apply_local_brush_stroke

    # Left half bright red, right half dark gray
    img = Image.new("RGB", (120, 80), (40, 40, 40))
    ImageDraw.Draw(img).rectangle((0, 0, 55, 80), fill=(230, 50, 50))

    # Clone from (25, 40) [red] onto (90, 40) [dark gray]
    cloned = apply_clone_stroke(img, [(90, 40)], src_point=(25, 40), radius=14, strength=1.0)
    assert cloned.getpixel((90, 40))[0] > 170

    # Clone on RGBA image copies alpha channel onto transparent pixels as well
    rgba = Image.new("RGBA", (120, 80), (0, 0, 0, 0))
    ImageDraw.Draw(rgba).rectangle((0, 0, 50, 80), fill=(240, 60, 60, 255))
    cloned_rgba = apply_clone_stroke(rgba, [(90, 40)], src_point=(25, 40), radius=14, strength=1.0)
    assert cloned_rgba.mode == "RGBA"
    assert cloned_rgba.getpixel((90, 40))[3] > 200 and cloned_rgba.getpixel((90, 40))[0] > 170

    # Dodge brightens, burn darkens, sponge_up saturates, local_blur & local_sharpen run cleanly
    mid = Image.new("RGB", (100, 80), (110, 120, 140))
    dodged = apply_local_brush_stroke(mid, [(50, 40)], "dodge", radius=16, strength=0.8)
    assert dodged.getpixel((50, 40))[0] > 115
    burned = apply_local_brush_stroke(mid, [(50, 40)], "burn", radius=16, strength=0.8)
    assert burned.getpixel((50, 40))[0] < 105
    for m in ("sponge_up", "sponge_down", "local_blur", "local_sharpen"):
        res = apply_local_brush_stroke(mid, [(30, 40), (70, 40)], m, radius=12, strength=0.6)
        assert res.size == mid.size


def test_perspective_correction_warps_quad_to_rectangle():
    import pytest
    from snipex.image_effects import apply_perspective_correction

    img = Image.new("RGB", (200, 150), (30, 60, 90))
    ImageDraw.Draw(img).polygon([(30, 20), (170, 30), (185, 130), (15, 120)], fill=(220, 200, 180))
    warped = apply_perspective_correction(img, [(30, 20), (170, 30), (185, 130), (15, 120)])
    assert warped.width >= 140 and warped.height >= 90
    # Center of warped quadrilateral should be the bright inner polygon color
    c = warped.getpixel((warped.width // 2, warped.height // 2))
    assert c[0] > 180 and c[1] > 160

    # Crossed/swapped corner order is normalized cleanly (#28)
    warped_swapped = apply_perspective_correction(img, [(185, 130), (30, 20), (15, 120), (170, 30)])
    assert warped_swapped.size == warped.size

    # Collinear / degenerate quad raises ValueError instead of producing broken warp (#28)
    with pytest.raises(ValueError):
        apply_perspective_correction(img, [(10, 10), (50, 10), (90, 10), (130, 10)])


def test_resize_base_image_scales_annotations_and_retouch_preserves_alpha_fx():
    base = Image.new("RGB", (200, 100), (255, 255, 255))
    ImageDraw.Draw(base).rectangle((50, 20, 150, 80), fill=(40, 90, 180))
    doc = AnnotationDocument(base)
    doc.add_color_key((255, 255, 255), tolerance=20)
    doc.set_bg_fill("solid", color="#112233")
    doc.add_item(AnnotationItem(kind="rect", x0=20, y0=10, x1=100, y1=50, width=4, font_size=20))
    doc.add_item(AnnotationItem(kind="pen", x0=10, y0=10, x1=40, y1=20, width=4, points=[(10, 10), (40, 20)]))

    # Retouch with reset_alpha_fx=False keeps color_keys and bg_fill_mode intact (#27)
    doc.apply_ai_background_removal(base.copy(), label="クローンスタンプ", reset_alpha_fx=False)
    assert len(doc.state.color_keys) == 1
    assert doc.state.bg_fill_mode == "solid"

    # Resize 2x scales all annotation coordinates, points, width, and font_size proportionally (#26)
    assert doc.resize_base_image(400, 200) is True
    assert doc.active_base_image.size == (400, 200)
    rect_it = doc.items[0]
    assert (rect_it.x0, rect_it.y0, rect_it.x1, rect_it.y1) == (40, 20, 200, 100)
    assert rect_it.width == 8 and rect_it.font_size == 40
    pen_it = doc.items[1]
    assert pen_it.points == [(20, 20), (80, 40)]

    # Undo restores original size and coordinates cleanly
    assert doc.undo() is True
    assert doc.active_base_image.size == (200, 100)
    assert (doc.items[0].x0, doc.items[0].y0, doc.items[0].x1, doc.items[0].y1) == (20, 10, 100, 50)


def test_outlined_pen_and_custom_color_outlined_text():
    base = Image.new("RGB", (260, 140), (20, 24, 36))
    doc = AnnotationDocument(base)
    pen_idx = doc.add_item(
        AnnotationItem(
            kind="pen",
            x0=30,
            y0=40,
            x1=200,
            y1=40,
            color="#FFFFFF",
            width=6,
            outline_color="#FF5CA8",
            outline_width=4,
            points=[(30, 40), (200, 40)],
        )
    )
    txt_idx = doc.add_item(
        AnnotationItem(
            kind="text",
            x0=30,
            y0=75,
            x1=30,
            y1=75,
            color="#FFFFFF",
            font_size=28,
            text="Snipex!",
            outline=True,
            outline_color="#FF5CA8",
            outline_width=3,
        )
    )
    out = doc.render()
    # Center of outlined pen stroke is white; 5px vertically away from center is pink outline
    assert out.getpixel((115, 40)) == (255, 255, 255)
    r_o, g_o, b_o = out.getpixel((115, 45))
    assert r_o > 220 and g_o < 120 and b_o > 130

    # Custom color outline on text produces pink border pixels around the white glyphs
    arr = np.asarray(out.crop((20, 65, 240, 130)))
    pink_mask = (arr[..., 0] > 210) & (arr[..., 1] < 130) & (arr[..., 2] > 130)
    assert int(pink_mask.sum()) > 20

    # Style update & resize scale outline_width properly
    assert doc.update_item_style(pen_idx, outline_color="#38BDF8", outline_width=3) is True
    assert doc.items[pen_idx].outline_color == "#38BDF8" and doc.items[pen_idx].outline_width == 3
    assert doc.resize_base_image(520, 280) is True
    assert doc.items[txt_idx].outline_width == 6


def test_gal_deco_pens_stamps_cutouts_and_glamour_effects():
    from snipex.annotation_renderers import DECO_STAMP_TYPES, PEN_STYLE_OPTIONS, list_available_cute_fonts

    assert len(list_available_cute_fonts()) >= 1
    base = Image.new("RGB", (240, 180), (24, 28, 42))
    base_arr = np.asarray(base)

    # All deco pen styles render visibly
    for pstyle, _lbl in PEN_STYLE_OPTIONS:
        doc = AnnotationDocument(base)
        doc.add_item(
            AnnotationItem(
                kind="pen",
                x0=20,
                y0=40,
                x1=210,
                y1=120,
                color="#FFFFFF",
                width=5,
                outline_color="#FF5CA8",
                outline_width=3,
                pen_style=pstyle,
                points=[(20, 40), (110, 90), (210, 120)],
            )
        )
        out = doc.render()
        assert not np.array_equal(np.asarray(out), base_arr), f"pen_style={pstyle} produced no change"

    # Double-outline puffy text + all 8 vector deco stamps
    doc_s = AnnotationDocument(base)
    doc_s.add_item(
        AnnotationItem(
            kind="text",
            x0=20,
            y0=15,
            x1=20,
            y1=15,
            color="#FFFFFF",
            font_size=26,
            text="ギャル盛り!",
            outline=True,
            outline_color="#FF5CA8",
            outline_width=3,
            double_outline=True,
        )
    )
    for idx, (dkind, _dlbl) in enumerate(DECO_STAMP_TYPES):
        cx = 20 + (idx % 4) * 50
        cy = 60 + (idx // 4) * 55
        doc_s.add_item(
            AnnotationItem(
                kind="deco_stamp",
                x0=cx,
                y0=cy,
                x1=cx + 42,
                y1=cy + 42,
                color="#FFFFFF",
                outline_color="#FF5CA8",
                outline_width=3,
                deco_kind=dkind,
            )
        )
    assert not np.array_equal(np.asarray(doc_s.render()), base_arr)

    # Heart / star / scallop cutouts produce RGBA transparent corners
    for shape in ("heart", "star", "scallop"):
        doc_c = AnnotationDocument(base)
        assert doc_c.set_shape_cutout(shape) is True
        cut = doc_c.render()
        assert cut.mode == "RGBA"
        assert cut.getpixel((0, 0))[3] == 0
        assert cut.getpixel((cut.width // 2, cut.height // 2))[3] == 255

    # Soft glamour + sparkle/heart_bokeh/pastel_dream overlay + reset_style
    doc_g = AnnotationDocument(base)
    assert doc_g.set_photo_grading(soft_glamour=0.65, deco_overlay_mode="pastel_dream", deco_overlay_strength=0.7) is True
    assert not np.array_equal(np.asarray(doc_g.render()), base_arr)
    assert doc_g.reset_style() is True
    assert np.array_equal(np.asarray(doc_g.render()), base_arr)


def test_smooth_multi_stroke_pen_dot_and_per_stroke_undo():
    from snipex.annotation_renderers import smooth_freehand_points

    raw = [(10, 10), (40, 10), (40, 40)]
    sm = smooth_freehand_points(raw, subdivisions=4)
    assert len(sm) > len(raw)
    assert sm[0] == (10.0, 10.0)
    assert (40.0, 10.0) in sm
    assert sm[-1] == (40.0, 40.0)

    base = Image.new("RGB", (200, 160), (20, 24, 34))
    doc = AnnotationDocument(base)

    # First stroke: horizontal white core with pink outline
    s1 = [(30, 80), (80, 80), (130, 80)]
    idx = doc.add_item(
        AnnotationItem(
            kind="pen",
            x0=30,
            y0=80,
            x1=130,
            y1=80,
            color="#FFFFFF",
            width=6,
            outline_color="#FF5CA8",
            outline_width=3,
            pen_style="normal",
            points=list(s1),
            strokes=[list(s1)],
        )
    )
    # Second stroke crosses the first at (80, 80) — appended into the same layer
    s2 = [(80, 30), (80, 80), (80, 130)]
    doc.append_stroke_to_item(idx, s2)
    # Third stroke: single-click dot at (160, 80)
    doc.append_stroke_to_item(idx, [(160, 80)])

    assert len(doc.items) == 1
    assert len(doc.items[0].all_strokes()) == 3
    assert doc.items[0].hit_test(160, 80) is True

    rendered = doc.render()
    # Intersection pixel (80, 80) must be bright white core (not cut by pink outline)
    r_c, g_c, b_c = rendered.getpixel((80, 80))
    assert r_c > 240 and g_c > 240 and b_c > 240
    # Single-click dot pixel (160, 80) must also be painted white
    r_d, g_d, b_d = rendered.getpixel((160, 80))
    assert r_d > 240 and g_d > 240 and b_d > 240

    # Incremental pen composite must match full render exactly
    cached = doc.render_pre_postfx(exclude_index=idx)
    fast = doc.composite_pen_item(cached, doc.items[idx])
    assert np.array_equal(np.asarray(fast), np.asarray(rendered))

    # Per-stroke Undo reverts only the dot, keeping the first two strokes in the same layer
    assert doc.undo() is True
    assert len(doc.items) == 1
    assert len(doc.items[0].all_strokes()) == 2

    # Multi-stroke mosaic_brush renders all strokes (#36)
    mb_base = Image.new("RGB", (160, 120), (220, 220, 220))
    mb_doc = AnnotationDocument(mb_base)
    mb_doc.add_item(
        AnnotationItem(
            kind="mosaic_brush",
            x0=10,
            y0=10,
            x1=150,
            y1=110,
            width=6,
            intensity=10,
            brush_mode="black",
            points=[(20, 20), (60, 20)],
            strokes=[[(20, 20), (60, 20)], [(20, 90), (60, 90)]],
        )
    )
    mb_out = mb_doc.render()
    assert mb_out.getpixel((40, 20)) == (15, 15, 18)
    assert mb_out.getpixel((40, 90)) == (15, 15, 18)


def test_lightweight_clone_taper_pen_and_vector_eraser():
    base = Image.new("RGB", (200, 140), (24, 28, 38))
    doc = AnnotationDocument(base)

    # #1 Lightweight clone shares immutable binary payload while isolating item edits
    payload = b"PNG-BINARY-PAYLOAD"
    doc.add_item(AnnotationItem(kind="image_stamp", x0=5, y0=5, x1=35, y1=35, stamp_bytes=payload))
    doc.add_item(
        AnnotationItem(
            kind="pen",
            x0=20,
            y0=70,
            x1=180,
            y1=70,
            color="#FFFFFF",
            width=8,
            outline_color="#FF5CA8",
            outline_width=3,
            pen_taper=True,
            points=[(20 + i * 10, 70) for i in range(17)],
            strokes=[[(20 + i * 10, 70) for i in range(17)]],
        )
    )
    assert doc._history[-1].items[0].stamp_bytes is payload
    assert doc._history[-2].items[0].stamp_bytes is payload

    # #12 Tapered pen renders cleanly
    tapered = doc.render()
    assert not np.array_equal(np.asarray(tapered), np.asarray(base))

    # #11 Vector eraser splits stroke in the middle and is undoable in 1 step
    assert doc.erase_strokes_along([(100, 55), (100, 85)], radius=14.0) is True
    pen_it = [it for it in doc.items if it.kind == "pen"][0]
    assert len(pen_it.all_strokes()) == 2
    assert doc.undo() is True
    pen_it_restored = [it for it in doc.items if it.kind == "pen"][0]
    assert len(pen_it_restored.all_strokes()) == 1
