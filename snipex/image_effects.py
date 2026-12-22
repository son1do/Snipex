from __future__ import annotations

import math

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

    has_alpha = img.mode == "RGBA"
    alpha_band = img.getchannel("A") if has_alpha else None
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
    if has_alpha and alpha_band is not None:
        out = out.convert("RGBA")
        out.putalpha(alpha_band)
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


def _hex_to_rgb_tuple(hex_color: str) -> tuple[int, int, int] | None:
    s = hex_color.strip().lstrip("#")
    if len(s) != 6:
        return None
    try:
        return (int(s[0:2], 16), int(s[2:4], 16), int(s[4:6], 16))
    except ValueError:
        return None


def apply_photo_adjustments(
    img: Image.Image,
    *,
    temperature: float = 0.0,
    tint: float = 0.0,
    highlights: float = 0.0,
    shadows: float = 0.0,
    vibrance: float = 0.0,
    clarity: float = 0.0,
    dehaze: float = 0.0,
    bloom: float = 0.0,
    vignette: float = 0.0,
    grain: float = 0.0,
    fade: float = 0.0,
    color_pop_enabled: bool = False,
    color_pop_hex: str = "#FF3B30",
    color_pop_tolerance: float = 38.0,
) -> Image.Image:
    """Non-destructive NumPy-accelerated photo grading (WB, tone, vibrance, clarity, dehaze, bloom, vignette, grain, fade, color splash)."""
    has_op = (
        abs(temperature) > 0.005
        or abs(tint) > 0.005
        or abs(highlights) > 0.005
        or abs(shadows) > 0.005
        or abs(vibrance) > 0.005
        or abs(clarity) > 0.005
        or abs(dehaze) > 0.005
        or bloom > 0.005
        or vignette > 0.005
        or grain > 0.005
        or fade > 0.005
        or color_pop_enabled
    )
    if not has_op:
        return img.copy()

    has_alpha = img.mode == "RGBA"
    alpha_band = img.getchannel("A") if has_alpha else None
    arr = np.asarray(img.convert("RGB"), dtype=np.float32) / 255.0

    # 1. White balance: temperature (-1..1) & tint (-1..1)
    if abs(temperature) > 0.005:
        t = max(-1.0, min(1.0, float(temperature))) * 0.18
        arr[..., 0] = np.clip(arr[..., 0] + t, 0.0, 1.0)
        arr[..., 2] = np.clip(arr[..., 2] - t, 0.0, 1.0)
    if abs(tint) > 0.005:
        ti = max(-1.0, min(1.0, float(tint))) * 0.14
        arr[..., 1] = np.clip(arr[..., 1] - ti, 0.0, 1.0)
        arr[..., 0] = np.clip(arr[..., 0] + ti * 0.45, 0.0, 1.0)
        arr[..., 2] = np.clip(arr[..., 2] + ti * 0.45, 0.0, 1.0)

    # 2. Highlights & Shadows recovery
    if abs(highlights) > 0.005 or abs(shadows) > 0.005:
        luma = 0.2126 * arr[..., 0] + 0.7152 * arr[..., 1] + 0.0722 * arr[..., 2]
        delta = np.zeros_like(luma)
        if abs(highlights) > 0.005:
            hi_w = np.clip((luma - 0.45) / 0.55, 0.0, 1.0) ** 1.6
            delta += hi_w * max(-1.0, min(1.0, float(highlights))) * 0.35
        if abs(shadows) > 0.005:
            sh_w = np.clip((0.55 - luma) / 0.55, 0.0, 1.0) ** 1.6
            delta += sh_w * max(-1.0, min(1.0, float(shadows))) * 0.38
        arr = np.clip(arr + delta[..., None], 0.0, 1.0)

    # 2b. Dehaze (-1..1): clear atmospheric haze or add dreamy mist
    if abs(dehaze) > 0.005:
        dh = max(-1.0, min(1.0, float(dehaze)))
        if dh > 0:
            black_floor = dh * 0.14
            arr = np.clip((arr - black_floor) / max(0.35, 1.0 - black_floor), 0.0, 1.0)
            arr = np.clip(0.5 + (arr - 0.5) * (1.0 + dh * 0.28), 0.0, 1.0)
            gray_dh = (0.299 * arr[..., 0] + 0.587 * arr[..., 1] + 0.114 * arr[..., 2])[..., None]
            arr = np.clip(gray_dh + (arr - gray_dh) * (1.0 + dh * 0.22), 0.0, 1.0)
        else:
            mist = (-dh) * 0.26
            arr = np.clip(arr * (1.0 - mist) + 0.88 * mist, 0.0, 1.0)

    # 2c. Vibrance (-1..1): boost muted colors while protecting already saturated tones
    if abs(vibrance) > 0.005:
        vb = max(-1.0, min(1.0, float(vibrance)))
        max_c = np.max(arr, axis=-1)
        min_c = np.min(arr, axis=-1)
        sat = max_c - min_c
        gray_vb = (0.299 * arr[..., 0] + 0.587 * arr[..., 1] + 0.114 * arr[..., 2])[..., None]
        if vb > 0:
            factor = 1.0 + vb * 0.9 * (1.0 - sat)[..., None]
        else:
            factor = 1.0 + vb * 0.75 * (0.4 + 0.6 * sat)[..., None]
        arr = np.clip(gray_vb + (arr - gray_vb) * factor, 0.0, 1.0)

    # 2d. Clarity (-1..1): local midtone contrast via wide-radius unsharp mask
    if abs(clarity) > 0.005:
        import cv2

        cl = max(-1.0, min(1.0, float(clarity)))
        sigma = max(4.0, min(28.0, min(arr.shape[0], arr.shape[1]) * 0.025))
        blurred = cv2.GaussianBlur(arr, (0, 0), sigmaX=sigma, sigmaY=sigma)
        arr = np.clip(arr + (arr - blurred) * (cl * 0.55), 0.0, 1.0)

    # 2e. Soft Bloom / Halation Glow (0..1): screen-blend blurred highlights
    if bloom > 0.005:
        import cv2

        bl = max(0.0, min(1.0, float(bloom)))
        luma_bl = 0.2126 * arr[..., 0] + 0.7152 * arr[..., 1] + 0.0722 * arr[..., 2]
        hi_mask = np.clip((luma_bl - 0.58) / 0.42, 0.0, 1.0) ** 1.5
        hi_only = arr * hi_mask[..., None]
        sigma_b = max(6.0, min(36.0, min(arr.shape[0], arr.shape[1]) * 0.032))
        glow = cv2.GaussianBlur(hi_only, (0, 0), sigmaX=sigma_b, sigmaY=sigma_b)
        glow_scaled = np.clip(glow * (bl * 1.15), 0.0, 1.0)
        arr = np.clip(1.0 - (1.0 - arr) * (1.0 - glow_scaled), 0.0, 1.0)

    # 3. Color Pop (Color Splash): keep target hue/color, desaturate the rest smoothly
    if color_pop_enabled:
        target = _hex_to_rgb_tuple(color_pop_hex)
        if target is not None:
            tr, tg, tb = target[0] / 255.0, target[1] / 255.0, target[2] / 255.0
            dist = np.sqrt(
                (arr[..., 0] - tr) ** 2
                + (arr[..., 1] - tg) ** 2
                + (arr[..., 2] - tb) ** 2
            )
            tol = max(0.05, min(1.0, float(color_pop_tolerance) / 100.0))
            feather = tol * 0.35
            keep = np.clip(1.0 - (dist - tol) / max(0.02, feather), 0.0, 1.0)
            gray = (0.299 * arr[..., 0] + 0.587 * arr[..., 1] + 0.114 * arr[..., 2])[..., None]
            arr = gray * (1.0 - keep[..., None]) + arr * keep[..., None]

    # 4. Vignette (radial edge darkening)
    if vignette > 0.005:
        h, w = arr.shape[:2]
        yy, xx = np.ogrid[:h, :w]
        nx = (xx - (w - 1) / 2.0) / max(1.0, w / 2.0)
        ny = (yy - (h - 1) / 2.0) / max(1.0, h / 2.0)
        r2 = nx * nx + ny * ny
        strength = max(0.0, min(1.0, float(vignette))) * 0.72
        mask = np.clip(1.0 - np.clip((r2 - 0.32) / 1.35, 0.0, 1.0) * strength, 0.15, 1.0)
        arr = arr * mask[..., None]

    # 5. Film Fade (lifted blacks) & Film Grain (#16)
    if fade > 0.005:
        lift = max(0.0, min(1.0, float(fade))) * 0.18
        arr = np.clip(lift + arr * (1.0 - lift * 0.65), 0.0, 1.0)
    if grain > 0.005:
        rng = np.random.default_rng(42)
        sigma = max(0.0, min(1.0, float(grain))) * 0.09
        noise = rng.normal(0.0, sigma, size=(arr.shape[0], arr.shape[1], 1)).astype(np.float32)
        arr = np.clip(arr + noise, 0.0, 1.0)

    out = Image.fromarray((np.clip(arr, 0.0, 1.0) * 255.0).astype(np.uint8), mode="RGB")
    if has_alpha and alpha_band is not None:
        out = out.convert("RGBA")
        out.putalpha(alpha_band)
    return out


def apply_free_rotate(img: Image.Image, angle_deg: float, mode: str = "crop") -> Image.Image:
    """Rotate image by -180..+180 deg in either 'crop' (auto-zoom, no black corners) or 'fit' (transparent corners)."""
    ang = max(-180.0, min(180.0, float(angle_deg)))
    if abs(ang) < 0.05:
        return img.copy()

    if mode == "fit":
        rgba = img.convert("RGBA")
        return rgba.rotate(-ang, resample=Image.Resampling.BICUBIC, expand=True, fillcolor=(0, 0, 0, 0))

    # 'crop' mode: handle arbitrary angles cleanly by factoring nearest 90-deg turn + residual tilt (-45..+45)
    norm_ang = ((ang + 180.0) % 360.0) - 180.0
    quad = int(round(norm_ang / 90.0))
    rem = norm_ang - quad * 90.0

    src = img.convert("RGBA") if img.mode == "RGBA" else img.convert("RGB")
    q_mod = quad % 4
    if q_mod == 1:
        src = src.transpose(Image.Transpose.ROTATE_270)
    elif q_mod == 2:
        src = src.transpose(Image.Transpose.ROTATE_180)
    elif q_mod == 3:
        src = src.transpose(Image.Transpose.ROTATE_90)

    if abs(rem) < 0.05:
        return src

    w, h = src.size
    rad = math.radians(abs(rem))
    cos_a, sin_a = math.cos(rad), math.sin(rad)
    # Inscribed scale factor keeping aspect ratio without empty corners
    scale = max(cos_a + sin_a * (h / max(1, w)), cos_a + sin_a * (w / max(1, h)))
    sw = max(w, int(math.ceil(w * scale)))
    sh = max(h, int(math.ceil(h * scale)))

    enlarged = src.resize((sw, sh), Image.Resampling.BICUBIC)
    rotated = enlarged.rotate(-rem, resample=Image.Resampling.BICUBIC, expand=False)
    x0 = (sw - w) // 2
    y0 = (sh - h) // 2
    return rotated.crop((x0, y0, x0 + w, y0 + h))


def apply_color_key_transparency(
    img: Image.Image,
    target_rgb: tuple[int, int, int],
    tolerance: int = 32,
) -> Image.Image:
    """Make pixels close to `target_rgb` transparent with soft anti-aliased feathering."""
    rgba = img.convert("RGBA")
    arr = np.asarray(rgba, dtype=np.float32).copy()
    tr, tg, tb = float(target_rgb[0]), float(target_rgb[1]), float(target_rgb[2])
    dist = np.sqrt(
        (arr[..., 0] - tr) ** 2 + (arr[..., 1] - tg) ** 2 + (arr[..., 2] - tb) ** 2
    )
    tol = max(1.0, float(tolerance))
    feather = max(8.0, tol * 0.35)
    factor = np.clip((dist - tol) / feather, 0.0, 1.0)
    arr[..., 3] = np.clip(arr[..., 3] * factor, 0.0, 255.0)
    return Image.fromarray(arr.astype(np.uint8), mode="RGBA")


def apply_shape_cutout(
    img: Image.Image,
    shape: str = "circle",
    radius: int = 40,
) -> Image.Image:
    """Cut out image into a transparent PNG circle, rounded rect, heart, star, or scallop (#11)."""
    rgba = img.convert("RGBA")
    w, h = rgba.size
    if shape in ("circle", "heart", "star", "scallop"):
        side = min(w, h)
        x0 = (w - side) // 2
        y0 = (h - side) // 2
        rgba = rgba.crop((x0, y0, x0 + side, y0 + side))
        w, h = side, side
        sw, sh = w * 2, h * 2
        mask = Image.new("L", (sw, sh), 0)
        md = ImageDraw.Draw(mask)
        cx, cy = sw / 2.0, sh / 2.0
        if shape == "circle":
            md.ellipse((0, 0, sw - 1, sh - 1), fill=255)
        elif shape == "heart":
            pts = []
            scale = (sw * 0.46) / 16.0
            for i in range(64):
                th = (2.0 * math.pi * i) / 64
                hx = 16.0 * (math.sin(th) ** 3)
                hy = -(13.0 * math.cos(th) - 5.0 * math.cos(2 * th) - 2.0 * math.cos(3 * th) - math.cos(4 * th))
                pts.append((cx + hx * scale, cy + hy * scale + sw * 0.04))
            md.polygon(pts, fill=255)
        elif shape == "star":
            pts = []
            r_out = sw * 0.48
            r_in = sw * 0.22
            for i in range(10):
                ang = i * (math.pi / 5.0) - math.pi / 2.0
                r = r_out if i % 2 == 0 else r_in
                pts.append((cx + math.cos(ang) * r, cy + math.sin(ang) * r))
            md.polygon(pts, fill=255)
        else:  # "scallop" (fluffy cloud / flower wave border)
            petals = 12
            r_base = sw * 0.37
            r_bump = sw * 0.115
            md.ellipse((cx - r_base, cy - r_base, cx + r_base, cy + r_base), fill=255)
            for i in range(petals):
                ang = (2.0 * math.pi * i) / petals
                px = cx + math.cos(ang) * r_base
                py = cy + math.sin(ang) * r_base
                md.ellipse((px - r_bump, py - r_bump, px + r_bump, py + r_bump), fill=255)
        mask = mask.resize((w, h), Image.Resampling.LANCZOS)
    else:
        r = max(4, min(min(w, h) // 2, int(radius)))
        mask = Image.new("L", (w * 2, h * 2), 0)
        ImageDraw.Draw(mask).rounded_rectangle((0, 0, w * 2 - 1, h * 2 - 1), radius=r * 2, fill=255)
        mask = mask.resize((w, h), Image.Resampling.LANCZOS)

    # Combine with existing alpha if present
    existing_a = np.asarray(rgba.getchannel("A"), dtype=np.float32)
    mask_a = np.asarray(mask, dtype=np.float32) / 255.0
    combined_a = Image.fromarray(np.clip(existing_a * mask_a, 0, 255).astype(np.uint8), mode="L")
    rgba.putalpha(combined_a)
    return rgba


def apply_sticker_outline(
    img: Image.Image,
    width: int = 8,
    color: tuple[int, int, int] = (255, 255, 255),
    shadow: bool = True,
) -> Image.Image:
    """Add a sticker-style white outline and drop shadow around an RGBA cutout (#11)."""
    if img.mode != "RGBA":
        return img
    stroke_w = max(2, min(40, int(width)))
    alpha = img.getchannel("A")
    if alpha.getextrema()[0] >= 250:
        return img

    # Dilate alpha smoothly via iterative MaxFilter(size=3..5) to keep circular corners
    dilated = alpha
    rem = stroke_w
    while rem > 0:
        step = min(2, rem)
        dilated = dilated.filter(ImageFilter.MaxFilter(size=step * 2 + 1))
        rem -= step
    dilated = dilated.filter(ImageFilter.GaussianBlur(radius=0.8))

    canvas = Image.new("RGBA", img.size, (0, 0, 0, 0))
    if shadow:
        sh_alpha = dilated.filter(ImageFilter.GaussianBlur(radius=max(3.0, stroke_w * 0.7)))
        sh_arr = (np.asarray(sh_alpha, dtype=np.float32) * 0.45).astype(np.uint8)
        sh_layer = Image.new("RGBA", img.size, (0, 0, 0, 0))
        sh_layer.putalpha(Image.fromarray(sh_arr, mode="L"))
        off = max(2, stroke_w // 2)
        canvas.alpha_composite(sh_layer, (off, off))

    outline_layer = Image.new("RGBA", img.size, (color[0], color[1], color[2], 255))
    outline_layer.putalpha(dilated)
    canvas = Image.alpha_composite(canvas, outline_layer)
    return Image.alpha_composite(canvas, img)


def apply_levels_adjustment(
    img: Image.Image,
    black_point: int = 0,
    gamma: float = 1.0,
    white_point: int = 255,
) -> Image.Image:
    """Apply RGB levels adjustment (black point, midtone gamma, white point) (#16)."""
    bp = max(0, min(240, int(black_point)))
    wp = max(bp + 10, min(255, int(white_point)))
    gm = max(0.25, min(3.0, float(gamma)))
    if bp == 0 and wp == 255 and abs(gm - 1.0) < 1e-3:
        return img

    x = np.arange(256, dtype=np.float32)
    norm = np.clip((x - bp) / float(wp - bp), 0.0, 1.0)
    lut = np.clip(np.power(norm, 1.0 / gm) * 255.0, 0, 255).astype(np.uint8)

    has_alpha = img.mode == "RGBA"
    alpha_band = img.getchannel("A") if has_alpha else None
    arr = np.asarray(img.convert("RGB"), dtype=np.uint8)
    out = Image.fromarray(lut[arr], mode="RGB")
    if has_alpha and alpha_band is not None:
        out = out.convert("RGBA")
        out.putalpha(alpha_band)
    return out


HSL_BANDS: tuple[tuple[str, str, float, str], ...] = (
    ("red", "赤", 0.0, "#ef4444"),
    ("orange", "橙", 30.0, "#f97316"),
    ("yellow", "黄", 60.0, "#eab308"),
    ("green", "緑", 120.0, "#22c55e"),
    ("cyan", "シアン", 180.0, "#06b6d4"),
    ("blue", "青", 240.0, "#3b82f6"),
    ("purple", "紫", 278.0, "#a855f7"),
    ("magenta", "桃", 322.0, "#ec4899"),
)


def apply_hsl_adjustments(
    img: Image.Image,
    hsl_map: dict[str, tuple[float, float, float]] | None,
) -> Image.Image:
    """Adjust Hue (-1..1), Saturation (-1..1), and Lightness (-1..1) per 8 color bands (#1)."""
    if not hsl_map:
        return img
    active = [
        (center_deg, float(h_d), float(s_d), float(l_d))
        for key, _lbl, center_deg, _hex in HSL_BANDS
        for (h_d, s_d, l_d) in [hsl_map.get(key, (0.0, 0.0, 0.0))]
        if abs(h_d) > 0.005 or abs(s_d) > 0.005 or abs(l_d) > 0.005
    ]
    if not active:
        return img

    import cv2

    has_alpha = img.mode == "RGBA"
    alpha_band = img.getchannel("A") if has_alpha else None
    rgb = np.asarray(img.convert("RGB"), dtype=np.float32) / 255.0
    hls = cv2.cvtColor(rgb, cv2.COLOR_RGB2HLS)
    h_ch = hls[..., 0]
    l_ch = hls[..., 1]
    s_ch = hls[..., 2]

    dh_total = np.zeros_like(h_ch)
    ds_total = np.zeros_like(s_ch)
    dl_total = np.zeros_like(l_ch)
    chroma_mask = np.clip((s_ch - 0.04) / 0.14, 0.0, 1.0)

    for center_deg, h_d, s_d, l_d in active:
        diff = np.abs(((h_ch - center_deg + 180.0) % 360.0) - 180.0)
        w = np.clip(1.0 - diff / 34.0, 0.0, 1.0)
        w = (0.5 - 0.5 * np.cos(w * np.pi)) * chroma_mask
        if abs(h_d) > 0.005:
            dh_total += w * (max(-1.0, min(1.0, h_d)) * 32.0)
        if abs(s_d) > 0.005:
            ds_total += w * (max(-1.0, min(1.0, s_d)) * 0.75)
        if abs(l_d) > 0.005:
            dl_total += w * (max(-1.0, min(1.0, l_d)) * 0.35)

    hls[..., 0] = (h_ch + dh_total) % 360.0
    hls[..., 2] = np.clip(s_ch + ds_total * np.where(ds_total > 0, 1.0 - s_ch * 0.35, s_ch), 0.0, 1.0)
    hls[..., 1] = np.clip(l_ch + dl_total * (1.0 - np.abs(2.0 * l_ch - 1.0) * 0.6), 0.0, 1.0)

    out_rgb = np.clip(cv2.cvtColor(hls, cv2.COLOR_HLS2RGB), 0.0, 1.0)
    out = Image.fromarray((out_rgb * 255.0).astype(np.uint8), mode="RGB")
    if has_alpha and alpha_band is not None:
        out = out.convert("RGBA")
        out.putalpha(alpha_band)
    return out


def compute_wb_from_gray_point(rgb: tuple[int, int, int]) -> tuple[float, float]:
    """Compute (temperature, tint) in [-1.0, 1.0] to neutralize a clicked gray/white point (#4)."""
    r, g, b = float(rgb[0]) / 255.0, float(rgb[1]) / 255.0, float(rgb[2]) / 255.0
    temp = (b - r) / 0.36
    tint = (g - 0.5 * (r + b)) / 0.20
    return (
        round(max(-1.0, min(1.0, temp)), 2),
        round(max(-1.0, min(1.0, tint)), 2),
    )


def apply_denoise(img: Image.Image, strength: float = 0.0) -> Image.Image:
    """Edge-preserving luminance and color noise reduction using OpenCV (#6)."""
    st = max(0.0, min(1.0, float(strength)))
    if st <= 0.005:
        return img

    import cv2

    has_alpha = img.mode == "RGBA"
    alpha_band = img.getchannel("A") if has_alpha else None
    rgb = np.asarray(img.convert("RGB"), dtype=np.uint8)
    bgr = cv2.cvtColor(rgb, cv2.COLOR_RGB2BGR)
    d = 5 if st < 0.5 else 7
    sigma_color = 18.0 + st * 68.0
    sigma_space = 12.0 + st * 28.0
    denoised = cv2.bilateralFilter(bgr, d=d, sigmaColor=sigma_color, sigmaSpace=sigma_space)
    if st > 0.45:
        ycrcb = cv2.cvtColor(denoised, cv2.COLOR_BGR2YCrCb)
        k = 5 if st < 0.75 else 7
        ycrcb[..., 1] = cv2.GaussianBlur(ycrcb[..., 1], (k, k), 0)
        ycrcb[..., 2] = cv2.GaussianBlur(ycrcb[..., 2], (k, k), 0)
        denoised = cv2.cvtColor(ycrcb, cv2.COLOR_YCrCb2BGR)
    out = Image.fromarray(cv2.cvtColor(denoised, cv2.COLOR_BGR2RGB), mode="RGB")
    if has_alpha and alpha_band is not None:
        out = out.convert("RGBA")
        out.putalpha(alpha_band)
    return out


def build_clipping_overlay_image(img: Image.Image) -> Image.Image:
    """Build RGBA overlay highlighting blown highlights (red) and crushed blacks (blue) (#24)."""
    arr = np.asarray(img.convert("RGB"), dtype=np.uint8)
    h, w = arr.shape[:2]
    overlay = np.zeros((h, w, 4), dtype=np.uint8)
    hi_mask = (arr[..., 0] >= 253) & (arr[..., 1] >= 253) & (arr[..., 2] >= 253)
    lo_mask = (arr[..., 0] <= 2) & (arr[..., 1] <= 2) & (arr[..., 2] <= 2)
    overlay[hi_mask] = (239, 68, 68, 175)
    overlay[lo_mask] = (59, 130, 246, 175)
    return Image.fromarray(overlay, mode="RGBA")


def _order_quad_points(pts: np.ndarray) -> np.ndarray:
    """Normalize 4 corner points into clockwise [TL, TR, BR, BL] order (#28)."""
    cx, cy = float(pts[:, 0].mean()), float(pts[:, 1].mean())
    angles = np.arctan2(pts[:, 1] - cy, pts[:, 0] - cx)
    cw = pts[np.argsort(angles)]
    start = int(np.argmin(cw[:, 0] + cw[:, 1]))
    return np.roll(cw, -start, axis=0).astype(np.float32)


def _polygon_area(pts: np.ndarray) -> float:
    x = pts[:, 0]
    y = pts[:, 1]
    return float(0.5 * abs(np.dot(x, np.roll(y, -1)) - np.dot(y, np.roll(x, -1))))


def apply_perspective_correction(
    img: Image.Image,
    quad_points: list[tuple[float, float]],
) -> Image.Image:
    """Warp a 4-corner quadrilateral [TL, TR, BR, BL] into a straight front-facing rectangle (#12)."""
    if len(quad_points) != 4:
        return img.copy()

    import cv2

    pts = _order_quad_points(np.array(quad_points, dtype=np.float32))
    if _polygon_area(pts) < 100.0:
        raise ValueError("4隅の領域が小さすぎるか一直線になっています。四隅を広げて再度お試しください。")

    tl, tr, br, bl = pts[0], pts[1], pts[2], pts[3]

    w_top = float(np.linalg.norm(tr - tl))
    w_bot = float(np.linalg.norm(br - bl))
    h_left = float(np.linalg.norm(bl - tl))
    h_right = float(np.linalg.norm(br - tr))
    if max(w_top, w_bot) < 8.0 or max(h_left, h_right) < 8.0:
        raise ValueError("4隅の幅または高さが小さすぎます。四隅を広げて再度お試しください。")

    out_w = max(16, int(round(max(w_top, w_bot))))
    out_h = max(16, int(round(max(h_left, h_right))))

    dst = np.array(
        [[0.0, 0.0], [out_w - 1.0, 0.0], [out_w - 1.0, out_h - 1.0], [0.0, out_h - 1.0]],
        dtype=np.float32,
    )
    mat = cv2.getPerspectiveTransform(pts, dst)
    if not np.all(np.isfinite(mat)):
        raise ValueError("4隅の配置から正しいパース変換を計算できませんでした。四隅を調整してください。")
    has_alpha = img.mode == "RGBA"
    src_arr = np.asarray(img.convert("RGBA") if has_alpha else img.convert("RGB"), dtype=np.uint8)
    warped = cv2.warpPerspective(
        src_arr,
        mat,
        (out_w, out_h),
        flags=cv2.INTER_CUBIC,
        borderMode=cv2.BORDER_REPLICATE,
    )
    return Image.fromarray(warped, mode="RGBA" if has_alpha else "RGB")


def apply_soft_glamour(img: Image.Image, amount: float = 0.0) -> Image.Image:
    """Apply Purikura-style soft skin smoothing + dreamy high-key pink glow (#13)."""
    amt = max(0.0, min(1.0, float(amount)))
    if amt <= 0.005:
        return img
    import cv2

    has_alpha = img.mode == "RGBA"
    alpha_band = img.getchannel("A") if has_alpha else None
    rgb = np.asarray(img.convert("RGB"), dtype=np.uint8)
    bgr = cv2.cvtColor(rgb, cv2.COLOR_RGB2BGR)
    # Edge-preserving bilateral smooth for skin/avatar softness
    d = 7 if amt < 0.55 else 9
    sigma = 24.0 + 52.0 * amt
    smooth = cv2.bilateralFilter(bgr, d=d, sigmaColor=sigma, sigmaSpace=sigma * 0.7)
    smooth_rgb = cv2.cvtColor(smooth, cv2.COLOR_BGR2RGB).astype(np.float32) / 255.0
    orig_f = rgb.astype(np.float32) / 255.0

    # Dreamy soft-focus screen glow
    glow = cv2.GaussianBlur(smooth_rgb, (0, 0), sigmaX=max(2.0, 9.0 * amt), sigmaY=max(2.0, 9.0 * amt))
    screened = 1.0 - (1.0 - smooth_rgb) * (1.0 - glow * (0.28 * amt))

    # Subtle rosy high-key lift
    screened[..., 0] = np.clip(screened[..., 0] + 0.035 * amt, 0.0, 1.0)
    screened[..., 1] = np.clip(screened[..., 1] + 0.015 * amt, 0.0, 1.0)
    screened[..., 2] = np.clip(screened[..., 2] + 0.025 * amt, 0.0, 1.0)

    blended = orig_f * (1.0 - 0.85 * amt) + screened * (0.85 * amt)
    out = Image.fromarray((np.clip(blended, 0.0, 1.0) * 255.0).astype(np.uint8), mode="RGB")
    if has_alpha and alpha_band is not None:
        out = out.convert("RGBA")
        out.putalpha(alpha_band)
    return out


def apply_sparkle_overlay(
    img: Image.Image,
    mode: str = "none",
    strength: float = 0.55,
) -> Image.Image:
    """Overlay deterministic dreamy sparkles and/or pastel heart bokeh onto `img` (#12)."""
    if mode not in ("sparkle", "heart_bokeh", "pastel_dream"):
        return img
    st = max(0.0, min(1.0, float(strength)))
    if st <= 0.01:
        return img

    has_alpha = img.mode == "RGBA"
    base = img.convert("RGBA")
    w, h = base.size
    m = min(w, h)
    rng = np.random.default_rng(20261222)
    layer = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    draw = ImageDraw.Draw(layer, "RGBA")

    palette = [
        (255, 255, 255),
        (255, 182, 222),
        (216, 180, 254),
        (165, 243, 252),
        (254, 240, 138),
    ]

    if mode in ("heart_bokeh", "pastel_dream"):
        n_hearts = 14 if mode == "heart_bokeh" else 9
        bokeh_layer = Image.new("RGBA", (w, h), (0, 0, 0, 0))
        bd = ImageDraw.Draw(bokeh_layer, "RGBA")
        for i in range(n_hearts):
            # Bias gently toward outer frame/corners so center subject stays clear
            edge_pick = i % 4
            if edge_pick == 0:
                cx = float(rng.uniform(0.04, 0.30) * w)
                cy = float(rng.uniform(0.05, 0.95) * h)
            elif edge_pick == 1:
                cx = float(rng.uniform(0.70, 0.96) * w)
                cy = float(rng.uniform(0.05, 0.95) * h)
            elif edge_pick == 2:
                cx = float(rng.uniform(0.10, 0.90) * w)
                cy = float(rng.uniform(0.04, 0.26) * h)
            else:
                cx = float(rng.uniform(0.10, 0.90) * w)
                cy = float(rng.uniform(0.74, 0.96) * h)
            sz = float(rng.uniform(0.025, 0.065) * m)
            col = palette[1 + (i % 3)]
            alpha = int(round((55 + rng.uniform(0, 70)) * st))
            pts = []
            sc = sz / 16.0
            for k in range(28):
                th = (2.0 * math.pi * k) / 28
                hx = 16.0 * (math.sin(th) ** 3)
                hy = -(13.0 * math.cos(th) - 5.0 * math.cos(2 * th) - 2.0 * math.cos(3 * th) - math.cos(4 * th))
                pts.append((cx + hx * sc, cy + hy * sc))
            bd.polygon(pts, fill=(*col, alpha))
        bokeh_layer = bokeh_layer.filter(ImageFilter.GaussianBlur(radius=max(1.5, m * 0.008)))
        layer.alpha_composite(bokeh_layer)

    if mode in ("sparkle", "pastel_dream"):
        n_stars = 26 if mode == "sparkle" else 18
        for i in range(n_stars):
            cx = float(rng.uniform(0.04, 0.96) * w)
            cy = float(rng.uniform(0.04, 0.96) * h)
            r_out = float(rng.uniform(0.012, 0.036) * m)
            r_in = r_out * 0.26
            col = palette[i % len(palette)]
            alpha = int(round((130 + rng.uniform(0, 110)) * st))
            # Soft halo behind sparkle
            hr = r_out * 0.72
            draw.ellipse((cx - hr, cy - hr, cx + hr, cy + hr), fill=(*col, max(10, alpha // 4)))
            pts = []
            for k in range(8):
                ang = k * (math.pi / 4.0) - math.pi / 2.0
                r = r_out if k % 2 == 0 else r_in
                pts.append((cx + math.cos(ang) * r, cy + math.sin(ang) * r))
            draw.polygon(pts, fill=(*col, min(255, alpha)))
            # Tiny floating light dot nearby
            dr = max(1.5, r_out * 0.16)
            dx = cx + r_out * 1.15
            dy = cy - r_out * 0.75
            draw.ellipse((dx - dr, dy - dr, dx + dr, dy + dr), fill=(255, 255, 255, min(255, alpha)))

    merged = Image.alpha_composite(base, layer)
    if has_alpha:
        merged.putalpha(base.getchannel("A"))
        return merged
    return merged.convert("RGB")
