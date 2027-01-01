from __future__ import annotations

import io
import math
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw, ImageFilter, ImageFont

from .privacy_redact import apply_redaction
from .win32_utils import Rect

_MEASURE_DRAW = ImageDraw.Draw(Image.new("RGBA", (1, 1)))
_CUTE_FONTS_CACHE: list[tuple[str, str]] | None = None

DECO_STAMP_TYPES: tuple[tuple[str, str], ...] = (
    ("heart", "♡ ハート"),
    ("sparkle", "✦ キラキラ"),
    ("ribbon", "🎀 リボン"),
    ("crown", "👑 王冠"),
    ("wing", "🪽 羽"),
    ("cat_ears", "🐱 ねこ耳"),
    ("bang", "‼ びっくり"),
    ("star", "★ 星"),
)

PEN_STYLE_OPTIONS: tuple[tuple[str, str], ...] = (
    ("normal", "ペン: 通常 / フチ"),
    ("double_outline", "ペン: 2重フチ(ぷっくり)"),
    ("neon", "ペン: ネオン発光"),
    ("rainbow", "ペン: パステル虹"),
    ("sparkle", "ペン: キラキラ散布"),
    ("pearl", "ペン: パールチェーン"),
)


def list_available_cute_fonts() -> list[tuple[str, str]]:
    """Return available (label, path) font choices installed on Windows for text tool (#6)."""
    global _CUTE_FONTS_CACHE
    if _CUTE_FONTS_CACHE is not None:
        return list(_CUTE_FONTS_CACHE)
    fonts_dir = Path("C:/Windows/Fonts")
    known: list[tuple[str, tuple[str, ...]]] = [
        ("標準 (メイリオ)", ("meiryob.ttc", "meiryo.ttc")),
        ("丸ゴシック (HG丸)", ("HGRSMP.TTF", "HGRGM.TTC", "HGRSGU.TTC")),
        ("教科書体 (手書き風)", ("UDDigiKyokashoN-B.ttc", "UDDigiKyokashoN-R.ttc")),
        ("游ゴシック", ("YuGothB.ttc", "YuGothM.ttc")),
        ("游明朝", ("yuminb.ttf", "yumin.ttf")),
        ("BIZ UDゴシック", ("BIZ-UDGothicB.ttc", "BIZ-UDGothicR.ttc")),
        ("手書き英字 (Segoe Print)", ("segoeprb.ttf", "segoepr.ttf")),
        ("筆記体 (Segoe Script)", ("segoescb.ttf", "segoesc.ttf")),
        ("ポップ英字 (Comic)", ("comicbd.ttf", "comic.ttf")),
    ]
    out: list[tuple[str, str]] = [("標準 (メイリオ)", "")]
    seen_paths: set[str] = set()
    for label, files in known[1:]:
        for fname in files:
            p = fonts_dir / fname
            if p.exists():
                sp = str(p)
                if sp not in seen_paths:
                    out.append((label, sp))
                    seen_paths.add(sp)
                break
    _CUTE_FONTS_CACHE = out
    return list(out)


def load_pil_font(
    size: int,
    bold: bool = True,
    font_path: str = "",
) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    if font_path and Path(font_path).exists():
        try:
            return ImageFont.truetype(font_path, size=size)
        except Exception:
            pass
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


def measure_text_bounds(
    x0: int,
    y0: int,
    text: str,
    font_size: int,
    bold: bool,
    font_path: str = "",
) -> Rect:
    font = load_pil_font(font_size, bold=bold, font_path=font_path)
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
    font_path: str = "",
    double_outline: bool = False,
) -> Image.Image:
    out = img.copy()
    draw = ImageDraw.Draw(out)
    font = load_pil_font(font_size, bold=bold, font_path=font_path)
    sw = 0
    outer_sw = 0
    if outline:
        sw = max(1, min(10, int(outline_width))) if outline_width is not None else max(1, min(3, font_size // 10))
        if double_outline:
            outer_sw = sw + max(2, sw // 2 + 1)
    max_sw = outer_sw if double_outline and outline else sw
    bbox = draw.multiline_textbbox((0, 0), text, font=font, stroke_width=max_sw)
    tw = bbox[2] - bbox[0]
    th = bbox[3] - bbox[1]
    x = max(2, min(max(2, out.width - tw - 2), pos[0]))
    y = max(2, min(max(2, out.height - th - 2), pos[1]))
    tx, ty = x - bbox[0], y - bbox[1]
    if outline:
        if outline_color is not None:
            stroke_fill = outline_color
        else:
            luma = 0.299 * color[0] + 0.587 * color[1] + 0.114 * color[2]
            stroke_fill = (15, 20, 30) if luma >= 120 else (255, 255, 255)
        if double_outline:
            outer_col = (255, 255, 255) if (0.299 * stroke_fill[0] + 0.587 * stroke_fill[1] + 0.114 * stroke_fill[2]) < 210 else (25, 25, 35)
            draw.multiline_text(
                (tx, ty),
                text,
                font=font,
                fill=outer_col,
                stroke_width=outer_sw,
                stroke_fill=outer_col,
            )
        draw.multiline_text(
            (tx, ty),
            text,
            font=font,
            fill=color,
            stroke_width=sw,
            stroke_fill=stroke_fill,
        )
    else:
        draw.multiline_text((tx, ty), text, font=font, fill=color)
    return out


_PASTEL_RAINBOW_STOPS: tuple[tuple[int, int, int], ...] = (
    (255, 92, 168),   # hot pastel pink
    (192, 132, 252),  # lavender
    (56, 189, 248),   # sky cyan
    (110, 231, 183),  # pastel mint
    (253, 224, 71),   # pastel yellow
    (255, 92, 168),   # loop back to pink
)


def _sample_pastel_rainbow(t: float) -> tuple[int, int, int]:
    u = (t % 1.0) * (len(_PASTEL_RAINBOW_STOPS) - 1)
    idx = int(u)
    frac = u - idx
    c0 = _PASTEL_RAINBOW_STOPS[idx]
    c1 = _PASTEL_RAINBOW_STOPS[min(idx + 1, len(_PASTEL_RAINBOW_STOPS) - 1)]
    return (
        int(round(c0[0] + (c1[0] - c0[0]) * frac)),
        int(round(c0[1] + (c1[1] - c0[1]) * frac)),
        int(round(c0[2] + (c1[2] - c0[2]) * frac)),
    )


def _heart_polygon(cx: float, cy: float, size: float, steps: int = 24) -> list[tuple[float, float]]:
    pts: list[tuple[float, float]] = []
    scale = size / 16.0
    for i in range(steps):
        th = (2.0 * math.pi * i) / steps
        hx = 16.0 * (math.sin(th) ** 3)
        hy = -(13.0 * math.cos(th) - 5.0 * math.cos(2 * th) - 2.0 * math.cos(3 * th) - math.cos(4 * th))
        pts.append((cx + hx * scale, cy + hy * scale))
    return pts


def _four_point_star(cx: float, cy: float, r_out: float, r_in: float) -> list[tuple[float, float]]:
    pts: list[tuple[float, float]] = []
    for i in range(8):
        ang = i * (math.pi / 4.0) - math.pi / 2.0
        r = r_out if i % 2 == 0 else r_in
        pts.append((cx + math.cos(ang) * r, cy + math.sin(ang) * r))
    return pts


def _five_point_star(cx: float, cy: float, r_out: float, r_in: float) -> list[tuple[float, float]]:
    pts: list[tuple[float, float]] = []
    for i in range(10):
        ang = i * (math.pi / 5.0) - math.pi / 2.0
        r = r_out if i % 2 == 0 else r_in
        pts.append((cx + math.cos(ang) * r, cy + math.sin(ang) * r))
    return pts


def _sample_polyline_spaced(points: list[tuple[int, int]], spacing: float) -> list[tuple[float, float]]:
    if not points:
        return []
    out: list[tuple[float, float]] = [(float(points[0][0]), float(points[0][1]))]
    carry = 0.0
    for i in range(1, len(points)):
        x0, y0 = float(points[i - 1][0]), float(points[i - 1][1])
        x1, y1 = float(points[i][0]), float(points[i][1])
        seg = math.hypot(x1 - x0, y1 - y0)
        if seg < 1e-3:
            continue
        dist = spacing - carry
        while dist <= seg:
            u = dist / seg
            out.append((x0 + (x1 - x0) * u, y0 + (y1 - y0) * u))
            dist += spacing
        carry = seg - (dist - spacing)
    return out


def smooth_freehand_points(
    points: list[tuple[int, int]],
    subdivisions: int = 4,
) -> list[tuple[float, float]]:
    """Interpolate a raw polyline with a Catmull-Rom spline passing through every control point."""
    if len(points) <= 2 or subdivisions <= 1:
        return [(float(p[0]), float(p[1])) for p in points]
    pts: list[tuple[float, float]] = [(float(p[0]), float(p[1])) for p in points]
    out: list[tuple[float, float]] = [pts[0]]
    n = len(pts)
    for i in range(n - 1):
        p0 = pts[i - 1] if i > 0 else pts[0]
        p1 = pts[i]
        p2 = pts[i + 1]
        p3 = pts[i + 2] if i + 2 < n else pts[-1]
        seg_len = math.hypot(p2[0] - p1[0], p2[1] - p1[1])
        steps = 1 if seg_len < 2.0 else max(2, min(subdivisions, int(math.ceil(seg_len / 3.0))))
        for s in range(1, steps + 1):
            t = s / float(steps)
            t2 = t * t
            t3 = t2 * t
            x = 0.5 * (
                (2.0 * p1[0])
                + (-p0[0] + p2[0]) * t
                + (2.0 * p0[0] - 5.0 * p1[0] + 4.0 * p2[0] - p3[0]) * t2
                + (-p0[0] + 3.0 * p1[0] - 3.0 * p2[0] + p3[0]) * t3
            )
            y = 0.5 * (
                (2.0 * p1[1])
                + (-p0[1] + p2[1]) * t
                + (2.0 * p0[1] - 5.0 * p1[1] + 4.0 * p2[1] - p3[1]) * t2
                + (-p0[1] + 3.0 * p1[1] - 3.0 * p2[1] + p3[1]) * t3
            )
            out.append((x, y))
    return out


def _draw_polyline_with_caps(
    draw: ImageDraw.ImageDraw,
    pts: list[tuple[float, float]],
    fill: tuple[int, ...],
    width: float,
    taper: bool = False,
) -> None:
    if not pts:
        return
    iw = max(1, int(round(width)))
    r = width * 0.5
    if len(pts) == 1:
        cx, cy = pts[0]
        draw.ellipse((cx - r, cy - r, cx + r, cy + r), fill=fill)
        return
    if taper and len(pts) >= 4 and width >= 2.5:
        # Pressure-like tapered stroke: smoothly narrow entry (head) and exit (tail)
        cum = [0.0]
        for i in range(1, len(pts)):
            cum.append(cum[-1] + math.hypot(pts[i][0] - pts[i - 1][0], pts[i][1] - pts[i - 1][1]))
        total = cum[-1]
        if total >= 6.0:
            head_len = min(total * 0.24, max(width * 3.5, 28.0))
            tail_len = min(total * 0.28, max(width * 4.2, 34.0))
            for i in range(len(pts) - 1):
                p0, p1 = pts[i], pts[i + 1]
                mid_d = (cum[i] + cum[i + 1]) * 0.5
                f_head = 1.0 if mid_d >= head_len else (0.28 + 0.72 * math.sin((mid_d / max(1e-6, head_len)) * math.pi * 0.5))
                rem = total - mid_d
                f_tail = 1.0 if rem >= tail_len else (0.20 + 0.80 * math.sin((rem / max(1e-6, tail_len)) * math.pi * 0.5))
                w_seg = max(1.0, width * min(f_head, f_tail))
                r_seg = w_seg * 0.5
                draw.line(
                    [(int(round(p0[0])), int(round(p0[1]))), (int(round(p1[0])), int(round(p1[1])))],
                    fill=fill,
                    width=max(1, int(round(w_seg))),
                )
                draw.ellipse((p1[0] - r_seg, p1[1] - r_seg, p1[0] + r_seg, p1[1] + r_seg), fill=fill)
            r0 = max(0.8, width * 0.14)
            draw.ellipse((pts[0][0] - r0, pts[0][1] - r0, pts[0][0] + r0, pts[0][1] + r0), fill=fill)
            return
    ipts = [(int(round(x)), int(round(y))) for x, y in pts]
    draw.line(ipts, fill=fill, width=iw, joint="curve")
    if iw >= 6:
        # Reinforce round joins on thick strokes so sharp corners never show miter notches
        for cx, cy in pts:
            draw.ellipse((cx - r, cy - r, cx + r, cy + r), fill=fill)
    else:
        for cx, cy in (pts[0], pts[-1]):
            draw.ellipse((cx - r, cy - r, cx + r, cy + r), fill=fill)


def draw_freehand_pil(
    img: Image.Image,
    points: list[tuple[int, int]],
    color: tuple[int, int, int],
    width: int,
    translucent: bool = False,
    outline_color: tuple[int, int, int] | None = None,
    outline_width: int = 3,
    pen_style: str = "normal",
    strokes: list[list[tuple[int, int]]] | None = None,
    taper: bool = False,
) -> Image.Image:
    raw_strokes = [s for s in (strokes if strokes is not None else [points]) if len(s) >= 1]
    if not raw_strokes:
        return img

    smooth_strokes = [smooth_freehand_points(s, subdivisions=4) for s in raw_strokes]
    inner_w = max(1, int(width))
    ow = max(1, int(outline_width))

    # Compute tight bounding box for fast 2x supersampled anti-aliased rendering
    all_xs = [p[0] for s in smooth_strokes for p in s]
    all_ys = [p[1] for s in smooth_strokes for p in s]
    if translucent:
        max_rad = max(10, inner_w * 3) * 0.6 + 4.0
    elif pen_style == "neon":
        max_rad = (inner_w + ow * 4 + 6) * 0.5 + max(3.0, ow * 2.2) * 3.0 + 6.0
    elif pen_style == "sparkle":
        max_rad = max(10.0, inner_w * 3.6 + ow + 8.0)
    elif pen_style == "pearl":
        max_rad = max(8.0, inner_w * 2.2 + ow + 6.0)
    elif pen_style == "double_outline":
        max_rad = (inner_w + ow * 2 + max(2, ow) * 2) * 0.5 + 4.0
    elif outline_color is not None:
        max_rad = (inner_w + ow * 2) * 0.5 + 4.0
    else:
        max_rad = inner_w * 0.5 + 4.0

    pad = int(math.ceil(max_rad)) + 2
    bx0 = max(0, int(math.floor(min(all_xs))) - pad)
    by0 = max(0, int(math.floor(min(all_ys))) - pad)
    bx1 = min(img.width, int(math.ceil(max(all_xs))) + pad + 1)
    by1 = min(img.height, int(math.ceil(max(all_ys))) + pad + 1)
    crop_w = bx1 - bx0
    crop_h = by1 - by0
    if crop_w <= 0 or crop_h <= 0:
        return img

    scale = 2 if (crop_w * crop_h <= 2_500_000) else 1
    sw, sh = crop_w * scale, crop_h * scale
    local_strokes = [
        [((px - bx0) * scale, (py - by0) * scale) for px, py in s]
        for s in smooth_strokes
    ]
    s_inner_w = float(inner_w * scale)
    s_ow = float(ow * scale)

    has_alpha = img.mode == "RGBA"
    base = img.convert("RGBA")

    def _composite_local(layer_hi: Image.Image) -> Image.Image:
        layer = (
            layer_hi.resize((crop_w, crop_h), Image.Resampling.BILINEAR)
            if scale > 1
            else layer_hi
        )
        out_rgba = base.copy()
        out_rgba.alpha_composite(layer, (bx0, by0))
        return out_rgba if has_alpha else out_rgba.convert("RGB")

    if translucent:
        layer = Image.new("RGBA", (sw, sh), (0, 0, 0, 0))
        draw = ImageDraw.Draw(layer)
        w = max(10, inner_w * 3) * scale
        fill_c = (*color, 95)
        for s in local_strokes:
            _draw_polyline_with_caps(draw, s, fill_c, float(w))
        return _composite_local(layer)

    # Neon glow pen (#2) — draw all strokes per layer so intersections merge cleanly
    if pen_style == "neon":
        glow_col = outline_color or color
        glow_wide = Image.new("RGBA", (sw, sh), (0, 0, 0, 0))
        gd1 = ImageDraw.Draw(glow_wide)
        gw1 = (inner_w + ow * 4 + 6) * scale
        for s in local_strokes:
            _draw_polyline_with_caps(gd1, s, (*glow_col, 210), float(gw1), taper=taper)
        glow_wide = glow_wide.filter(ImageFilter.GaussianBlur(radius=max(3.0, ow * 2.2) * scale))

        glow_mid = Image.new("RGBA", (sw, sh), (0, 0, 0, 0))
        gd2 = ImageDraw.Draw(glow_mid)
        gw2 = (inner_w + ow * 2) * scale
        for s in local_strokes:
            _draw_polyline_with_caps(gd2, s, (*glow_col, 245), float(gw2), taper=taper)
        glow_mid = glow_mid.filter(ImageFilter.GaussianBlur(radius=max(1.2, ow * 0.7) * scale))

        core = Image.new("RGBA", (sw, sh), (0, 0, 0, 0))
        cd = ImageDraw.Draw(core)
        core_col = (
            min(255, int(color[0] * 0.35 + 255 * 0.65)),
            min(255, int(color[1] * 0.35 + 255 * 0.65)),
            min(255, int(color[2] * 0.35 + 255 * 0.65)),
            255,
        )
        for s in local_strokes:
            _draw_polyline_with_caps(cd, s, core_col, float(max(2, inner_w) * scale), taper=taper)

        combined = Image.alpha_composite(glow_wide, glow_mid)
        combined = Image.alpha_composite(combined, core)
        return _composite_local(combined)

    # Sparkle / heart scatter brush (#1)
    if pen_style == "sparkle":
        layer = Image.new("RGBA", (sw, sh), (0, 0, 0, 0))
        ld = ImageDraw.Draw(layer)
        step = max(14.0, inner_w * 3.4) * scale
        border_c = (*outline_color, 255) if outline_color else (255, 92, 168, 255)
        fill_c = (*color, 255)
        g_idx = 0
        for s in local_strokes:
            if len(s) == 1:
                samples = [s[0]]
            else:
                samples = _sample_polyline_spaced([(int(round(x)), int(round(y))) for x, y in s], step)
            for sx, sy in samples:
                idx = g_idx
                g_idx += 1
                ang = (idx * 2.39996) % (2.0 * math.pi)
                rad_off = ((idx * 17) % 10) * 0.1 * max(4.0, inner_w * 1.4) * scale if len(s) > 1 else 0.0
                cx = sx + math.cos(ang) * rad_off
                cy = sy + math.sin(ang) * rad_off
                sz = max(6.0, inner_w * (1.25 + (idx % 3) * 0.35)) * scale
                kind = idx % 4
                if kind == 0:
                    ld.polygon(_four_point_star(cx, cy, sz + s_ow, (sz + s_ow) * 0.30), fill=border_c)
                    ld.polygon(_four_point_star(cx, cy, sz, sz * 0.26), fill=fill_c)
                elif kind == 1:
                    ld.polygon(_heart_polygon(cx, cy, sz * 0.95 + s_ow * 0.7), fill=border_c)
                    ld.polygon(_heart_polygon(cx, cy, sz * 0.80), fill=fill_c)
                elif kind == 2:
                    ld.polygon(_five_point_star(cx, cy, sz * 0.95 + s_ow * 0.7, sz * 0.42), fill=border_c)
                    ld.polygon(_five_point_star(cx, cy, sz * 0.78, sz * 0.34), fill=fill_c)
                else:
                    dr = max(2.5 * scale, sz * 0.32)
                    ld.ellipse((cx - dr - s_ow * 0.5, cy - dr - s_ow * 0.5, cx + dr + s_ow * 0.5, cy + dr + s_ow * 0.5), fill=border_c)
                    ld.ellipse((cx - dr, cy - dr, cx + dr, cy + dr), fill=fill_c)
        return _composite_local(layer)

    # Pearl & mini-heart chain pen (#5)
    if pen_style == "pearl":
        layer = Image.new("RGBA", (sw, sh), (0, 0, 0, 0))
        ld = ImageDraw.Draw(layer)
        bead_r = max(4.0, inner_w * 1.05) * scale
        spacing = bead_r * 2.25
        border_c = (*outline_color, 255) if outline_color else (255, 130, 190, 255)
        pearl_fill = (*color, 255)
        g_idx = 0
        for s in local_strokes:
            if len(s) == 1:
                samples = [s[0]]
            else:
                samples = _sample_polyline_spaced([(int(round(x)), int(round(y))) for x, y in s], spacing)
            for cx, cy in samples:
                idx = g_idx
                g_idx += 1
                if idx % 5 == 2:
                    ld.polygon(_heart_polygon(cx, cy, bead_r * 1.35 + s_ow * 0.6), fill=border_c)
                    ld.polygon(_heart_polygon(cx, cy, bead_r * 1.1), fill=pearl_fill)
                else:
                    ro = bead_r + max(1.0 * scale, s_ow * 0.6)
                    ld.ellipse((cx - ro, cy - ro, cx + ro, cy + ro), fill=border_c)
                    ld.ellipse((cx - bead_r, cy - bead_r, cx + bead_r, cy + bead_r), fill=pearl_fill)
                    hr = max(1.2 * scale, bead_r * 0.32)
                    hx, hy = cx - bead_r * 0.32, cy - bead_r * 0.32
                    ld.ellipse((hx - hr, hy - hr, hx + hr, hy + hr), fill=(255, 255, 255, 235))
        return _composite_local(layer)

    # Pastel rainbow pen (#4)
    if pen_style == "rainbow":
        layer = Image.new("RGBA", (sw, sh), (0, 0, 0, 0))
        draw = ImageDraw.Draw(layer)
        if outline_color is not None:
            outer_w = s_inner_w + s_ow * 2.0
            out_c = (*outline_color, 255)
            for s in local_strokes:
                _draw_polyline_with_caps(draw, s, out_c, outer_w)
        cum = 0.0
        cycle_px = max(160.0, inner_w * 28.0) * scale
        r_in = s_inner_w * 0.5
        iw = max(1, int(round(s_inner_w)))
        for s in local_strokes:
            if len(s) == 1:
                col = (*_sample_pastel_rainbow(cum / cycle_px), 255)
                cx, cy = s[0]
                draw.ellipse((cx - r_in, cy - r_in, cx + r_in, cy + r_in), fill=col)
                cum += cycle_px * 0.12
                continue
            first_col = (*_sample_pastel_rainbow(cum / cycle_px), 255)
            draw.ellipse((s[0][0] - r_in, s[0][1] - r_in, s[0][0] + r_in, s[0][1] + r_in), fill=first_col)
            for i in range(1, len(s)):
                p0, p1 = s[i - 1], s[i]
                seg = math.hypot(p1[0] - p0[0], p1[1] - p0[1])
                col = (*_sample_pastel_rainbow(cum / cycle_px), 255)
                draw.line([(int(round(p0[0])), int(round(p0[1]))), (int(round(p1[0])), int(round(p1[1])))], fill=col, width=iw)
                draw.ellipse((p1[0] - r_in, p1[1] - r_in, p1[0] + r_in, p1[1] + r_in), fill=col)
                cum += seg
        return _composite_local(layer)

    # Normal or Double-outline (3-layer sticker style #3)
    # Render all strokes per pass so overlapping strokes share a clean continuous outline!
    layer = Image.new("RGBA", (sw, sh), (0, 0, 0, 0))
    draw = ImageDraw.Draw(layer)
    if pen_style == "double_outline":
        mid_col = outline_color or (255, 92, 168)
        outer_col = (255, 255, 255) if (0.299 * mid_col[0] + 0.587 * mid_col[1] + 0.114 * mid_col[2]) < 210 else (25, 25, 35)
        mid_w = s_inner_w + s_ow * 2.0
        outer_w = mid_w + max(2.0 * scale, s_ow) * 2.0
        for s in local_strokes:
            _draw_polyline_with_caps(draw, s, (*outer_col, 255), outer_w, taper=taper)
        for s in local_strokes:
            _draw_polyline_with_caps(draw, s, (*mid_col, 255), mid_w, taper=taper)
    elif outline_color is not None:
        outer_w = s_inner_w + s_ow * 2.0
        for s in local_strokes:
            _draw_polyline_with_caps(draw, s, (*outline_color, 255), outer_w, taper=taper)
    for s in local_strokes:
        _draw_polyline_with_caps(draw, s, (*color, 255), s_inner_w, taper=taper)
    return _composite_local(layer)


def draw_deco_stamp_pil(
    img: Image.Image,
    rect: Rect,
    stamp_kind: str,
    color: tuple[int, int, int],
    outline_color: tuple[int, int, int] = (255, 92, 168),
    outline_width: int = 3,
) -> Image.Image:
    """Draw a crisp 2x-supersampled Purikura-style vector deco stamp inside `rect` (#8)."""
    if rect.w < 8 or rect.h < 8:
        return img
    sw, sh = rect.w * 2, rect.h * 2
    stamp = Image.new("RGBA", (sw, sh), (0, 0, 0, 0))
    d = ImageDraw.Draw(stamp)
    cx, cy = sw / 2.0, sh / 2.0
    m = min(sw, sh)
    ow = max(4, int(outline_width) * 2)
    fill_c = (*color, 255)
    out_c = (*outline_color, 255)

    if stamp_kind == "heart":
        d.polygon(_heart_polygon(cx, cy + m * 0.03, m * 0.42 + ow), fill=out_c)
        d.polygon(_heart_polygon(cx, cy + m * 0.03, m * 0.36), fill=fill_c)
        # Cute glossy highlight
        d.ellipse((cx - m * 0.20, cy - m * 0.17, cx - m * 0.08, cy - m * 0.07), fill=(255, 255, 255, 200))
    elif stamp_kind == "sparkle":
        d.polygon(_four_point_star(cx, cy, m * 0.44 + ow, m * 0.14 + ow * 0.4), fill=out_c)
        d.polygon(_four_point_star(cx, cy, m * 0.40, m * 0.11), fill=fill_c)
        # Companion mini sparkles
        for ox, oy, r in ((-0.30, -0.28, 0.12), (0.31, 0.27, 0.10)):
            d.polygon(_four_point_star(cx + m * ox, cy + m * oy, m * r + ow * 0.5, m * r * 0.35), fill=out_c)
            d.polygon(_four_point_star(cx + m * ox, cy + m * oy, m * r, m * r * 0.28), fill=fill_c)
    elif stamp_kind == "star":
        d.polygon(_five_point_star(cx, cy, m * 0.44 + ow, m * 0.21 + ow * 0.5), fill=out_c)
        d.polygon(_five_point_star(cx, cy, m * 0.39, m * 0.17), fill=fill_c)
    elif stamp_kind == "ribbon":
        # Left & right bow loops + tails + center knot
        left_loop = [(cx, cy), (cx - m * 0.42, cy - m * 0.28), (cx - m * 0.44, cy + m * 0.18)]
        right_loop = [(cx, cy), (cx + m * 0.42, cy - m * 0.28), (cx + m * 0.44, cy + m * 0.18)]
        left_tail = [(cx - m * 0.06, cy + m * 0.04), (cx - m * 0.32, cy + m * 0.42), (cx - m * 0.14, cy + m * 0.40)]
        right_tail = [(cx + m * 0.06, cy + m * 0.04), (cx + m * 0.32, cy + m * 0.42), (cx + m * 0.14, cy + m * 0.40)]
        for poly in (left_tail, right_tail, left_loop, right_loop):
            d.polygon(poly, fill=fill_c, outline=out_c, width=ow)
        kr = m * 0.11
        d.ellipse((cx - kr - ow * 0.5, cy - kr - ow * 0.5, cx + kr + ow * 0.5, cy + kr + ow * 0.5), fill=out_c)
        d.ellipse((cx - kr, cy - kr, cx + kr, cy + kr), fill=fill_c)
    elif stamp_kind == "crown":
        pts = [
            (cx - m * 0.38, cy + m * 0.30),
            (cx - m * 0.42, cy - m * 0.18),
            (cx - m * 0.18, cy + m * 0.02),
            (cx, cy - m * 0.32),
            (cx + m * 0.18, cy + m * 0.02),
            (cx + m * 0.42, cy - m * 0.18),
            (cx + m * 0.38, cy + m * 0.30),
        ]
        d.polygon(pts, fill=fill_c, outline=out_c, width=ow)
        for px, py in ((cx - m * 0.42, cy - m * 0.20), (cx, cy - m * 0.34), (cx + m * 0.42, cy - m * 0.20)):
            jr = m * 0.065
            d.ellipse((px - jr, py - jr, px + jr, py + jr), fill=out_c)
    elif stamp_kind == "wing":
        # Cute pair of angel wings
        for side in (-1.0, 1.0):
            wpts = [
                (cx + side * m * 0.06, cy + m * 0.16),
                (cx + side * m * 0.44, cy - m * 0.28),
                (cx + side * m * 0.42, cy - m * 0.04),
                (cx + side * m * 0.34, cy + m * 0.14),
                (cx + side * m * 0.22, cy + m * 0.28),
            ]
            d.polygon(wpts, fill=fill_c, outline=out_c, width=ow)
    elif stamp_kind == "cat_ears":
        for side in (-1.0, 1.0):
            ear = [
                (cx + side * m * 0.10, cy + m * 0.26),
                (cx + side * m * 0.28, cy - m * 0.32),
                (cx + side * m * 0.44, cy + m * 0.26),
            ]
            inner = [
                (cx + side * m * 0.17, cy + m * 0.20),
                (cx + side * m * 0.28, cy - m * 0.14),
                (cx + side * m * 0.37, cy + m * 0.20),
            ]
            d.polygon(ear, fill=fill_c, outline=out_c, width=ow)
            d.polygon(inner, fill=out_c)
    else:  # "bang" (!!)
        for offset in (-m * 0.16, m * 0.16):
            bx = cx + offset
            bar = [
                (bx - m * 0.08, cy - m * 0.38),
                (bx + m * 0.08, cy - m * 0.38),
                (bx + m * 0.05, cy + m * 0.10),
                (bx - m * 0.05, cy + m * 0.10),
            ]
            d.polygon(bar, fill=fill_c, outline=out_c, width=ow)
            dr = m * 0.075
            d.ellipse((bx - dr - ow * 0.4, cy + m * 0.24 - dr - ow * 0.4, bx + dr + ow * 0.4, cy + m * 0.24 + dr + ow * 0.4), fill=out_c)
            d.ellipse((bx - dr, cy + m * 0.24 - dr, bx + dr, cy + m * 0.24 + dr), fill=fill_c)

    stamp_small = stamp.resize((rect.w, rect.h), Image.Resampling.LANCZOS)
    has_alpha = img.mode == "RGBA"
    base = img.convert("RGBA")
    layer = Image.new("RGBA", base.size, (0, 0, 0, 0))
    layer.paste(stamp_small, (rect.x, rect.y), stamp_small)
    merged = Image.alpha_composite(base, layer)
    return merged if has_alpha else merged.convert("RGB")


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
