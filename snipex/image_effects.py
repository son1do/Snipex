from __future__ import annotations

import numpy as np
from PIL import Image, ImageDraw, ImageEnhance, ImageFilter, ImageOps

from .win32_utils import Rect

GRADIENT_PRESETS: dict[str, tuple[tuple[int, int, int], tuple[int, int, int]]] = {
    "Sunset": ((255, 94, 98), (255, 153, 102)),
    "Ocean": ((33, 147, 176), (109, 213, 237)),
    "Midnight": ((20, 30, 48), (36, 59, 85)),
    "Cyber": ((131, 58, 180), (253, 29, 29)),
    "Mint": ((17, 153, 142), (56, 239, 125)),
    "Lavender": ((102, 126, 234), (118, 75, 162)),
    "Slate": ((44, 62, 80), (76, 161, 175)),
}


def apply_spotlight(
    img: Image.Image,
    focus_rects: list[Rect],
    dim_alpha: int = 160,
    border_color: tuple[int, int, int, int] = (255, 255, 255, 210),
) -> Image.Image:
    """Darken everything outside `focus_rects` with a translucent black overlay."""
    if not focus_rects:
        return img.copy()

    base = img.convert("RGBA")
    overlay = Image.new("RGBA", base.size, (0, 0, 0, max(0, min(255, dim_alpha))))
    draw = ImageDraw.Draw(overlay)

    for r in focus_rects:
        x0 = max(0, r.x)
        y0 = max(0, r.y)
        x1 = min(base.width, r.right)
        y1 = min(base.height, r.bottom)
        if x1 > x0 and y1 > y0:
            # Cut out transparent hole for the focused region
            draw.rectangle((x0, y0, x1, y1), fill=(0, 0, 0, 0))
            if border_color:
                draw.rectangle((x0, y0, x1, y1), outline=border_color, width=2)

    combined = Image.alpha_composite(base, overlay)
    return combined.convert("RGB")


def _create_gradient(width: int, height: int, c1: tuple[int, int, int], c2: tuple[int, int, int]) -> Image.Image:
    """Create a smooth diagonal gradient RGB image."""
    xs = np.linspace(0.0, 1.0, width, dtype=np.float32)
    ys = np.linspace(0.0, 1.0, height, dtype=np.float32)
    xv, yv = np.meshgrid(xs, ys)
    t = np.clip((xv * 0.65 + yv * 0.35), 0.0, 1.0)[:, :, None]

    start = np.array(c1, dtype=np.float32)[None, None, :]
    end = np.array(c2, dtype=np.float32)[None, None, :]
    arr = np.clip(start * (1.0 - t) + end * t, 0, 255).astype(np.uint8)
    return Image.fromarray(arr, mode="RGB")


def apply_image_enhance(
    img: Image.Image,
    auto_enhance: bool = False,
    brightness: float = 1.0,
    contrast: float = 1.0,
    saturation: float = 1.0,
    sharpness: float = 1.0,
) -> Image.Image:
    """Apply non-destructive image quality enhancements (auto-level, brightness, contrast, saturation, sharpness)."""
    if (
        not auto_enhance
        and abs(brightness - 1.0) < 1e-3
        and abs(contrast - 1.0) < 1e-3
        and abs(saturation - 1.0) < 1e-3
        and abs(sharpness - 1.0) < 1e-3
    ):
        return img

    out = img.convert("RGB")
    if auto_enhance:
        out = ImageOps.autocontrast(out, cutoff=0.5)
        out = ImageEnhance.Color(out).enhance(1.06)
        out = out.filter(ImageFilter.UnsharpMask(radius=1.2, percent=55, threshold=3))

    if abs(brightness - 1.0) >= 1e-3:
        out = ImageEnhance.Brightness(out).enhance(max(0.3, min(2.0, brightness)))
    if abs(contrast - 1.0) >= 1e-3:
        out = ImageEnhance.Contrast(out).enhance(max(0.3, min(2.0, contrast)))
    if abs(saturation - 1.0) >= 1e-3:
        out = ImageEnhance.Color(out).enhance(max(0.0, min(2.2, saturation)))
    if abs(sharpness - 1.0) >= 1e-3:
        if sharpness > 1.0:
            pct = int(min(260, round((sharpness - 1.0) * 140)))
            out = out.filter(ImageFilter.UnsharpMask(radius=1.4, percent=pct, threshold=2))
        else:
            out = ImageEnhance.Sharpness(out).enhance(max(0.0, sharpness))
    return out


_ASPECT_RATIOS: dict[str, float] = {
    "16:9": 16.0 / 9.0,
    "4:3": 4.0 / 3.0,
    "1:1": 1.0,
}


def compute_beautify_layout(
    win_w: int,
    win_h: int,
    padding: int = 48,
    aspect_fit: str = "auto",
) -> tuple[int, int, int, int]:
    """Return (canvas_w, canvas_h, offset_x, offset_y) for beautify frame layout."""
    pad = max(0, int(padding))
    canvas_w = win_w + pad * 2
    canvas_h = win_h + pad * 2
    target_ratio = _ASPECT_RATIOS.get(aspect_fit)
    if target_ratio is not None and canvas_w > 0 and canvas_h > 0:
        cur_ratio = canvas_w / float(canvas_h)
        if cur_ratio < target_ratio:
            canvas_w = int(round(canvas_h * target_ratio))
        elif cur_ratio > target_ratio:
            canvas_h = int(round(canvas_w / target_ratio))
    off_x = (canvas_w - win_w) // 2
    off_y = (canvas_h - win_h) // 2
    return canvas_w, canvas_h, off_x, off_y


def _create_blur_backdrop(img: Image.Image, canvas_w: int, canvas_h: int) -> Image.Image:
    """Create a frosted blurred backdrop derived from the screenshot itself."""
    # Downscale first for fast, smooth high-radius blur, then upscale
    small_w = max(32, min(320, canvas_w // 4))
    small_h = max(32, min(320, canvas_h // 4))
    bg = img.convert("RGB").resize((small_w, small_h), Image.Resampling.BILINEAR)
    bg = bg.filter(ImageFilter.GaussianBlur(radius=14))
    bg = ImageEnhance.Color(bg).enhance(1.18)
    bg = ImageEnhance.Brightness(bg).enhance(0.86)
    return bg.resize((canvas_w, canvas_h), Image.Resampling.BICUBIC).convert("RGBA")


def apply_beautify_frame(
    img: Image.Image,
    preset_name: str = "Lavender",
    padding: int = 48,
    corner_radius: int = 14,
    shadow_blur: int = 24,
    custom_colors: tuple[tuple[int, int, int], tuple[int, int, int]] | None = None,
    backdrop_mode: str = "gradient",
    inner_border: bool = True,
    aspect_fit: str = "auto",
) -> Image.Image:
    """Wrap image with rounded corners, drop shadow, and gradient or blurred backdrop."""
    card = img.convert("RGBA")
    win_w, win_h = card.size

    # Rounded corner mask
    radius = max(0, min(int(corner_radius), min(win_w, win_h) // 4))
    mask = Image.new("L", (win_w, win_h), 0)
    mdraw = ImageDraw.Draw(mask)
    mdraw.rounded_rectangle((0, 0, win_w - 1, win_h - 1), radius=radius, fill=255)
    card.putalpha(mask)

    # Background canvas
    canvas_w, canvas_h, off_x, off_y = compute_beautify_layout(win_w, win_h, padding=padding, aspect_fit=aspect_fit)
    if backdrop_mode == "blur":
        bg = _create_blur_backdrop(img, canvas_w, canvas_h)
    else:
        if custom_colors is not None:
            c1, c2 = custom_colors
        else:
            c1, c2 = GRADIENT_PRESETS.get(preset_name, GRADIENT_PRESETS["Lavender"])
        bg = _create_gradient(canvas_w, canvas_h, c1, c2).convert("RGBA")

    # Drop shadow layer
    composed = bg
    sblur = max(0, int(shadow_blur))
    if sblur > 0:
        shadow_layer = Image.new("RGBA", (canvas_w, canvas_h), (0, 0, 0, 0))
        shadow_offset_y = max(4, sblur // 3)
        shadow_box = (off_x, off_y + shadow_offset_y, off_x + win_w - 1, off_y + shadow_offset_y + win_h - 1)
        sdraw = ImageDraw.Draw(shadow_layer)
        shadow_alpha = min(195, 90 + sblur * 3)
        sdraw.rounded_rectangle(shadow_box, radius=radius, fill=(0, 0, 0, shadow_alpha))
        shadow_layer = shadow_layer.filter(ImageFilter.GaussianBlur(radius=max(3, sblur)))
        composed = Image.alpha_composite(composed, shadow_layer)

    composed.paste(card, (off_x, off_y), card)

    # Subtle highlight inner border around card
    if inner_border:
        border_layer = Image.new("RGBA", (canvas_w, canvas_h), (0, 0, 0, 0))
        bdraw = ImageDraw.Draw(border_layer)
        bdraw.rounded_rectangle(
            (off_x, off_y, off_x + win_w - 1, off_y + win_h - 1),
            radius=radius,
            outline=(255, 255, 255, 78),
            width=1,
        )
        composed = Image.alpha_composite(composed, border_layer)
    return composed.convert("RGB")


def extract_dominant_colors(img: Image.Image, count: int = 5) -> list[str]:
    """Extract up to `count` visually distinct dominant HEX colors from `img`."""
    n = max(1, min(12, int(count)))
    thumb = img.convert("RGB")
    thumb.thumbnail((160, 160), Image.Resampling.BILINEAR)
    quant = thumb.quantize(colors=min(32, n * 4), method=Image.Quantize.MEDIANCUT)
    palette = quant.getpalette() or []
    color_counts = quant.getcolors() or []
    color_counts.sort(key=lambda pair: pair[0], reverse=True)

    picked: list[tuple[int, int, int]] = []
    for _freq, idx in color_counts:
        base = idx * 3
        if base + 2 >= len(palette):
            continue
        rgb = (palette[base], palette[base + 1], palette[base + 2])
        # Deduplicate overly similar shades
        if any(
            (rgb[0] - p[0]) ** 2 + (rgb[1] - p[1]) ** 2 + (rgb[2] - p[2]) ** 2 < 28 * 28
            for p in picked
        ):
            continue
        picked.append(rgb)
        if len(picked) >= n:
            break

    # Fallback if image has very few distinct colors (e.g. solid fill)
    if not picked and color_counts:
        base = color_counts[0][1] * 3
        if base + 2 < len(palette):
            picked.append((palette[base], palette[base + 1], palette[base + 2]))

    return [f"#{r:02X}{g:02X}{b:02X}" for r, g, b in picked]
