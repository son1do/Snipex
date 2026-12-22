from __future__ import annotations

import io
import math
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw, ImageFilter, ImageFont

from .privacy_redact import apply_redaction
from .win32_utils import Rect

_MEASURE_DRAW = ImageDraw.Draw(Image.new("RGBA", (1, 1)))


def load_pil_font(size: int, bold: bool = True) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    candidates = (
        ["C:/Windows/Fonts/meiryob.ttc", "C:/Windows/Fonts/YuGothB.ttc", "C:/Windows/Fonts/arialbd.ttf"]
        if bold
        else ["C:/Windows/Fonts/meiryo.ttc", "C:/Windows/Fonts/YuGothM.ttc", "C:/Windows/Fonts/arial.ttf"]
    )
    for path in candidates:
        if Path(path).exists():
            try:
                return ImageFont.truetype(path, size=size)
            except Exception:
                continue
    return ImageFont.load_default()


def hex_to_rgb(color_hex: str) -> tuple[int, int, int]:
    s = (color_hex or "#FF3B30").lstrip("#")
    if len(s) == 6:
        try:
            return (int(s[0:2], 16), int(s[2:4], 16), int(s[4:6], 16))
        except ValueError:
            pass
    return (255, 59, 48)


def measure_text_bounds(x0: int, y0: int, text: str, font_size: int, bold: bool) -> Rect:
    font = load_pil_font(font_size, bold=bold)
    sample = text.strip() or "Text"
    bbox = _MEASURE_DRAW.multiline_textbbox((0, 0), sample, font=font)
    tw = max(12, int(bbox[2] - bbox[0])) + 6
    th = max(12, int(bbox[3] - bbox[1])) + 6
    return Rect(x0, y0, tw, th)


def _draw_arrowhead(
    draw: ImageDraw.ImageDraw,
    tip: tuple[int, int],
    angle: float,
    color: tuple[int, int, int],
    width: int,
) -> None:
    head_len = max(14, width * 4)
    a1 = angle + math.radians(152)
    a2 = angle - math.radians(152)
    pt_a = (int(tip[0] + head_len * math.cos(a1)), int(tip[1] + head_len * math.sin(a1)))
    pt_b = (int(tip[0] + head_len * math.cos(a2)), int(tip[1] + head_len * math.sin(a2)))
    draw.polygon([tip, pt_a, pt_b], fill=color)


def _draw_dashed_polyline(
    draw: ImageDraw.ImageDraw,
    pts: list[tuple[float, float]],
    color: tuple[int, int, int],
    width: int,
) -> None:
    dash_len = max(10.0, width * 3.2)
    gap_len = max(6.0, width * 2.0)
    cycle = dash_len + gap_len
    acc = 0.0
    for i in range(len(pts) - 1):
        x0, y0 = pts[i]
        x1, y1 = pts[i + 1]
        seg_len = math.hypot(x1 - x0, y1 - y0)
        if seg_len < 1e-3:
            continue
        pos = 0.0
        while pos < seg_len:
            phase = acc % cycle
            if phase < dash_len - 1e-6:
                step = min(dash_len - phase, seg_len - pos)
                step = max(step, min(0.5, seg_len - pos))
                t0 = pos / seg_len
                t1 = min(1.0, (pos + step) / seg_len)
                draw.line(
                    [(x0 + (x1 - x0) * t0, y0 + (y1 - y0) * t0), (x0 + (x1 - x0) * t1, y0 + (y1 - y0) * t1)],
                    fill=color,
                    width=width,
                )
            else:
                step = min(cycle - phase, seg_len - pos)
                step = max(step, min(0.5, seg_len - pos))
            if step <= 1e-6:
                break
            pos += step
            acc += step


def draw_arrow_pil(
    img: Image.Image,
    p0: tuple[int, int],
    p1: tuple[int, int],
    color: tuple[int, int, int],
    width: int = 4,
    arrow_style: str = "single",
    line_style: str = "solid",
) -> Image.Image:
    out = img.copy()
    draw = ImageDraw.Draw(out)

    if arrow_style == "curve":
        dx = p1[0] - p0[0]
        dy = p1[1] - p0[1]
        dist = math.hypot(dx, dy)
        mx = (p0[0] + p1[0]) / 2.0
        my = (p0[1] + p1[1]) / 2.0
        if dist >= 4.0:
            nx, ny = -dy / dist, dx / dist
            bend = min(140.0, dist * 0.24)
            cx, cy = mx + nx * bend, my + ny * bend
        else:
            cx, cy = mx, my
        steps = 28
        pts: list[tuple[float, float]] = []
        for i in range(steps + 1):
            t = i / steps
            u = 1.0 - t
            qx = u * u * p0[0] + 2 * u * t * cx + t * t * p1[0]
            qy = u * u * p0[1] + 2 * u * t * cy + t * t * p1[1]
            pts.append((qx, qy))
        if line_style == "dashed":
            _draw_dashed_polyline(draw, pts, color, width)
        else:
            draw.line([(int(x), int(y)) for x, y in pts], fill=color, width=width, joint="curve")
        end_angle = math.atan2(p1[1] - cy, p1[0] - cx)
        _draw_arrowhead(draw, p1, end_angle, color, width)
        return out

    if line_style == "dashed":
        _draw_dashed_polyline(draw, [(float(p0[0]), float(p0[1])), (float(p1[0]), float(p1[1]))], color, width)
    else:
        draw.line([p0, p1], fill=color, width=width)

    angle = math.atan2(p1[1] - p0[1], p1[0] - p0[0])
    _draw_arrowhead(draw, p1, angle, color, width)
    if arrow_style == "double":
        _draw_arrowhead(draw, p0, angle + math.pi, color, width)
    return out


def draw_dashed_rect_pil(
    img: Image.Image,
    rect: Rect,
    color: tuple[int, int, int],
    width: int = 4,
) -> Image.Image:
    out = img.copy()
    draw = ImageDraw.Draw(out)
    x0, y0, x1, y1 = float(rect.x), float(rect.y), float(rect.right), float(rect.bottom)
    _draw_dashed_polyline(draw, [(x0, y0), (x1, y0), (x1, y1), (x0, y1), (x0, y0)], color, width)
    return out


def draw_dashed_ellipse_pil(
    img: Image.Image,
    rect: Rect,
    color: tuple[int, int, int],
    width: int = 4,
) -> Image.Image:
    out = img.copy()
    draw = ImageDraw.Draw(out)
    cx = rect.x + rect.w / 2.0
    cy = rect.y + rect.h / 2.0
    rx = max(2.0, rect.w / 2.0)
    ry = max(2.0, rect.h / 2.0)
    steps = max(36, int(min(180, (rx + ry) * 0.6)))
    pts = [
        (cx + rx * math.cos(2 * math.pi * i / steps), cy + ry * math.sin(2 * math.pi * i / steps))
        for i in range(steps + 1)
    ]
    _draw_dashed_polyline(draw, pts, color, width)
    return out


def apply_focus_blur_pil(
    img: Image.Image,
    focus_rects: list[Rect],
    radius: int = 12,
) -> Image.Image:
    """Portrait-style selective focus: keep ellipses sharp and softly blur the surroundings (#7)."""
    if not focus_rects:
        return img
    r = max(3, min(32, int(radius)))
    blurred = img.filter(ImageFilter.GaussianBlur(radius=r))
    mask = Image.new("L", img.size, 0)
    mdraw = ImageDraw.Draw(mask)
    for rect in focus_rects:
        mdraw.ellipse((rect.x, rect.y, rect.right, rect.bottom), fill=255)
    feather = max(8, min(36, int(min(img.width, img.height) * 0.04)))
    mask = mask.filter(ImageFilter.GaussianBlur(radius=feather))
    return Image.composite(img, blurred, mask)


def draw_image_stamp_pil(
    img: Image.Image,
    rect: Rect,
    stamp_bytes: bytes,
) -> Image.Image:
    """Composite a PNG/RGB image stamp onto `img` inside `rect` preserving alpha (#11)."""
    if not stamp_bytes or rect.w < 4 or rect.h < 4:
        return img
    try:
        stamp = Image.open(io.BytesIO(stamp_bytes)).convert("RGBA")
    except Exception:
        return img
    stamp = stamp.resize((rect.w, rect.h), Image.Resampling.LANCZOS)
    has_alpha = img.mode == "RGBA"
    base = img.convert("RGBA")
    layer = Image.new("RGBA", base.size, (0, 0, 0, 0))
    layer.paste(stamp, (rect.x, rect.y), stamp)
    merged = Image.alpha_composite(base, layer)
    return merged if has_alpha else merged.convert("RGB")


def draw_plain_text_pil(
    img: Image.Image,
    pos: tuple[int, int],
    text: str,
    color: tuple[int, int, int],
    font_size: int = 20,
    bold: bool = True,
    outline: bool = True,
    outline_color: tuple[int, int, int] | None = None,
    outline_width: int | None = None,
) -> Image.Image:
    out = img.copy()
    draw = ImageDraw.Draw(out)
    font = load_pil_font(font_size, bold=bold)
    sw = 0
    if outline:
        sw = max(1, min(10, int(outline_width))) if outline_width is not None else max(1, min(3, font_size // 10))
    bbox = draw.multiline_textbbox((0, 0), text, font=font, stroke_width=sw)
    tw = bbox[2] - bbox[0]
    th = bbox[3] - bbox[1]
    x = max(2, min(max(2, out.width - tw - 2), pos[0]))
    y = max(2, min(max(2, out.height - th - 2), pos[1]))
    if outline:
        if outline_color is not None:
            stroke_fill = outline_color
        else:
            luma = 0.299 * color[0] + 0.587 * color[1] + 0.114 * color[2]
            stroke_fill = (15, 20, 30) if luma >= 120 else (255, 255, 255)
        draw.multiline_text(
            (x - bbox[0], y - bbox[1]),
            text,
            font=font,
            fill=color,
            stroke_width=sw,
            stroke_fill=stroke_fill,
        )
    else:
        draw.multiline_text((x - bbox[0], y - bbox[1]), text, font=font, fill=color)
    return out


def draw_freehand_pil(
    img: Image.Image,
    points: list[tuple[int, int]],
    color: tuple[int, int, int],
    width: int,
    translucent: bool = False,
    outline_color: tuple[int, int, int] | None = None,
    outline_width: int = 3,
) -> Image.Image:
    if len(points) < 2:
        return img
    if translucent:
        has_alpha = img.mode == "RGBA"
        base = img.convert("RGBA")
        overlay = Image.new("RGBA", base.size, (0, 0, 0, 0))
        draw = ImageDraw.Draw(overlay)
        w = max(10, width * 3)
        draw.line(points, fill=(*color, 95), width=w, joint="curve")
        r = w // 2
        for px, py in (points[0], points[-1]):
            draw.ellipse((px - r, py - r, px + r, py + r), fill=(*color, 95))
        merged = Image.alpha_composite(base, overlay)
        return merged if has_alpha else merged.convert("RGB")
    out = img.copy()
    draw = ImageDraw.Draw(out)
    inner_w = max(1, int(width))
    if outline_color is not None:
        ow = max(1, int(outline_width))
        outer_w = inner_w + ow * 2
        draw.line(points, fill=outline_color, width=outer_w, joint="curve")
        r_out = max(1, outer_w // 2)
        for px, py in (points[0], points[-1]):
            draw.ellipse((px - r_out, py - r_out, px + r_out, py + r_out), fill=outline_color)
    draw.line(points, fill=color, width=inner_w, joint="curve")
    r = max(1, inner_w // 2)
    for px, py in (points[0], points[-1]):
        draw.ellipse((px - r, py - r, px + r, py + r), fill=color)
    return out


def draw_callout_pil(
    img: Image.Image,
    rect: Rect,
    text: str,
    border_rgb: tuple[int, int, int],
    width: int = 3,
    font_size: int = 18,
    bold: bool = True,
    tail_dir: str = "bl",
) -> Image.Image:
    has_alpha = img.mode == "RGBA"
    base = img.convert("RGBA")
    overlay = Image.new("RGBA", base.size, (0, 0, 0, 0))
    draw = ImageDraw.Draw(overlay)

    bx0, by0, bx1, by1 = rect.x, rect.y, rect.right, rect.bottom
    tail_h = max(10, min(22, int(rect.h * 0.25)))
    is_top = tail_dir in ("tl", "tr")
    is_right = tail_dir in ("br", "tr")

    body_t = min(by1 - 20, by0 + tail_h) if is_top else by0
    body_b = by1 if is_top else max(by0 + 20, by1 - tail_h)
    rad = max(6, min(14, max(8, body_b - body_t) // 4))

    fill_col = (15, 23, 42, 224)
    outline_col = (*border_rgb, 255)
    draw.rounded_rectangle(
        (bx0, body_t, bx1, body_b),
        radius=rad,
        fill=fill_col,
        outline=outline_col,
        width=max(2, width),
    )

    if is_right:
        tx = bx1 - max(28, min(rect.w - 14, int(rect.w * 0.25) + 14))
    else:
        tx = bx0 + max(14, min(rect.w - 28, int(rect.w * 0.25)))

    tip_x = tx + 16 if is_right else tx - 2
    if is_top:
        tail_pts = [(tx, body_t + 1), (tx + 14, body_t + 1), (tip_x, by0)]
    else:
        tail_pts = [(tx, body_b - 1), (tx + 14, body_b - 1), (tip_x, by1)]
    draw.polygon(tail_pts, fill=fill_col)
    draw.line([tail_pts[0], tail_pts[2], tail_pts[1]], fill=outline_col, width=max(2, width))

    if text.strip():
        font = load_pil_font(font_size, bold=bold)
        draw.multiline_text((bx0 + 10, body_t + 8), text.strip(), fill=(248, 250, 252, 255), font=font, spacing=3)

    merged = Image.alpha_composite(base, overlay)
    return merged if has_alpha else merged.convert("RGB")


def draw_mosaic_brush_pil(
    img: Image.Image,
    points: list[tuple[int, int]],
    width: int,
    intensity: int,
    mode: str = "mosaic",
) -> Image.Image:
    if len(points) < 2:
        return img
    xs = [p[0] for p in points]
    ys = [p[1] for p in points]
    brush_w = max(14, width * 5)
    pad = brush_w // 2 + 4
    r = Rect(
        max(0, min(xs) - pad),
        max(0, min(ys) - pad),
        min(img.width, max(xs) + pad) - max(0, min(xs) - pad),
        min(img.height, max(ys) + pad) - max(0, min(ys) - pad),
    )
    if r.w <= 2 or r.h <= 2:
        return img

    redacted = apply_redaction(img, r, mode=mode or "mosaic", intensity=intensity)
    mask = Image.new("L", img.size, 0)
    mdraw = ImageDraw.Draw(mask)
    mdraw.line(points, fill=255, width=brush_w, joint="curve")
    rad = brush_w // 2
    for px, py in (points[0], points[-1]):
        mdraw.ellipse((px - rad, py - rad, px + rad, py + rad), fill=255)
    return Image.composite(redacted, img, mask)


def draw_watermark_pil(
    img: Image.Image,
    text: str,
    *,
    position: str = "br",
    opacity: float = 0.65,
    font_size: int = 0,
) -> Image.Image:
    clean = (text or "").strip()
    if not clean:
        return img
    has_alpha = img.mode == "RGBA"
    base = img.convert("RGBA")
    overlay = Image.new("RGBA", base.size, (0, 0, 0, 0))
    draw = ImageDraw.Draw(overlay)
    op = max(0.1, min(1.0, float(opacity)))
    text_alpha = int(round(255 * op))
    shadow_alpha = int(round(160 * op))
    fsize = int(font_size) if font_size and font_size >= 10 else max(14, min(28, int(min(base.width, base.height) * 0.04)))
    font = load_pil_font(fsize, bold=True)
    bbox = draw.textbbox((0, 0), clean, font=font)
    tw = bbox[2] - bbox[0]
    th = bbox[3] - bbox[1]
    margin = 16

    if position == "tile":
        # Diagonal tiled watermark across the full image (#19)
        tile_w = max(tw + 64, 140)
        tile_h = max(th + 56, 90)
        stamp = Image.new("RGBA", (tile_w, tile_h), (0, 0, 0, 0))
        sdraw = ImageDraw.Draw(stamp)
        sdraw.text((12 + 1, 12 + 1), clean, font=font, fill=(0, 0, 0, shadow_alpha))
        sdraw.text((12, 12), clean, font=font, fill=(255, 255, 255, text_alpha))
        rotated = stamp.rotate(28, expand=True, resample=Image.Resampling.BICUBIC)
        rw, rh = rotated.size
        step_x = max(80, int(rw * 0.95))
        step_y = max(60, int(rh * 0.95))
        for y in range(-rh // 2, base.height + rh, step_y):
            for x in range(-rw // 2, base.width + rw, step_x):
                overlay.alpha_composite(rotated, (x, y))
    else:
        if position == "tl":
            x, y = margin, margin
        elif position == "tr":
            x, y = max(margin, base.width - tw - margin), margin
        elif position == "bl":
            x, y = margin, max(margin, base.height - th - margin)
        elif position == "center":
            x, y = max(0, (base.width - tw) // 2), max(0, (base.height - th) // 2)
        else:  # "br"
            x, y = max(margin, base.width - tw - margin), max(margin, base.height - th - margin)
        draw.text((x + 1, y + 1), clean, font=font, fill=(0, 0, 0, shadow_alpha))
        draw.text((x, y), clean, font=font, fill=(255, 255, 255, text_alpha))

    merged = Image.alpha_composite(base, overlay)
    return merged if has_alpha else merged.convert("RGB")


def draw_logo_watermark_pil(
    img: Image.Image,
    logo_bytes: bytes,
    *,
    position: str = "br",
    opacity: float = 0.65,
    scale: float = 0.16,
) -> Image.Image:
    """Composite a custom PNG logo watermark at 6 positions or diagonal tile (#20)."""
    if not logo_bytes:
        return img
    try:
        logo = Image.open(io.BytesIO(logo_bytes)).convert("RGBA")
    except Exception:
        return img
    has_alpha = img.mode == "RGBA"
    base = img.convert("RGBA")
    overlay = Image.new("RGBA", base.size, (0, 0, 0, 0))

    target_w = max(24, int(min(base.width, base.height) * max(0.06, min(0.45, float(scale)))))
    ratio = target_w / float(max(1, max(logo.width, logo.height)))
    lw = max(16, int(round(logo.width * ratio)))
    lh = max(16, int(round(logo.height * ratio)))
    logo_rs = logo.resize((lw, lh), Image.Resampling.LANCZOS)

    op = max(0.1, min(1.0, float(opacity)))
    arr = np.array(logo_rs, dtype=np.float32)
    arr[:, :, 3] = np.clip(arr[:, :, 3] * op, 0, 255)
    logo_rs = Image.fromarray(arr.astype(np.uint8), mode="RGBA")
    margin = 16

    if position == "tile":
        rotated = logo_rs.rotate(24, expand=True, resample=Image.Resampling.BICUBIC)
        rw, rh = rotated.size
        step_x = max(72, int(rw * 1.45))
        step_y = max(64, int(rh * 1.45))
        for y in range(-rh // 2, base.height + rh, step_y):
            for x in range(-rw // 2, base.width + rw, step_x):
                overlay.alpha_composite(rotated, (x, y))
    else:
        if position == "tl":
            x, y = margin, margin
        elif position == "tr":
            x, y = max(margin, base.width - lw - margin), margin
        elif position == "bl":
            x, y = margin, max(margin, base.height - lh - margin)
        elif position == "center":
            x, y = max(0, (base.width - lw) // 2), max(0, (base.height - lh) // 2)
        else:
            x, y = max(margin, base.width - lw - margin), max(margin, base.height - lh - margin)
        overlay.alpha_composite(logo_rs, (x, y))

    merged = Image.alpha_composite(base, overlay)
    return merged if has_alpha else merged.convert("RGB")


def detect_solid_margin_crop(img: Image.Image, tolerance: int = 12) -> Rect | None:
    """Detect uniform outer border color and return tight content Rect (or None if no margin)."""
    arr = np.asarray(img.convert("RGB"), dtype=np.int16)
    h, w, _ = arr.shape
    if w < 16 or h < 16:
        return None

    corners = np.array([arr[0, 0], arr[0, w - 1], arr[h - 1, 0], arr[h - 1, w - 1]])
    ref = np.median(corners, axis=0)
    diff = np.max(np.abs(arr - ref[None, None, :]), axis=2)
    mask = diff > tolerance
    ys, xs = np.where(mask)
    if len(xs) == 0 or len(ys) == 0:
        return None

    x0, x1 = int(xs.min()), int(xs.max()) + 1
    y0, y1 = int(ys.min()), int(ys.max()) + 1
    if x0 == 0 and y0 == 0 and x1 == w and y1 == h:
        return None
    if (x1 - x0) < 8 or (y1 - y0) < 8:
        return None
    return Rect(x0, y0, x1 - x0, y1 - y0)
