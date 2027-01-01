from __future__ import annotations

import copy
import io
import math
import uuid
from dataclasses import dataclass, field, replace

from PIL import Image, ImageDraw, ImageFilter

from .annotation_renderers import (
    apply_focus_blur_pil,
    detect_solid_margin_crop,
    draw_arrow_pil,
    draw_callout_pil,
    draw_dashed_ellipse_pil,
    draw_dashed_rect_pil,
    draw_deco_stamp_pil,
    draw_freehand_pil,
    draw_image_stamp_pil,
    draw_logo_watermark_pil,
    draw_mosaic_brush_pil,
    draw_plain_text_pil,
    draw_watermark_pil,
    hex_to_rgb,
    load_pil_font,
    measure_text_bounds,
)
from .image_effects import (
    apply_beautify_frame,
    apply_color_key_transparency,
    apply_denoise,
    apply_free_rotate,
    apply_hsl_adjustments,
    apply_image_enhance,
    apply_levels_adjustment,
    apply_photo_adjustments,
    apply_shape_cutout,
    apply_soft_glamour,
    apply_sparkle_overlay,
    apply_spotlight,
    apply_sticker_outline,
    compute_beautify_layout,
)
from .privacy_redact import apply_redaction
from .win32_utils import Rect

MAX_UNDO_HISTORY = 25

__all__ = [
    "MAX_UNDO_HISTORY",
    "AnnotationItem",
    "AnnotationDocument",
    "load_pil_font",
    "hex_to_rgb",
    "detect_solid_margin_crop",
]


@dataclass
class AnnotationItem:
    # kind: "arrow"|"rect"|"ellipse"|"callout"|"rect_text"|"text"|"mosaic"|"mosaic_brush"|"blur"|"black"|"spotlight"|"pen"|"highlighter"
    kind: str
    x0: int
    y0: int
    x1: int
    y1: int
    color: str = "#FF3B30"
    width: int = 4
    text: str = ""
    font_size: int = 20
    bold: bool = True
    outline: bool = True
    outline_color: str = ""  # custom outline color hex (e.g. "#FF5CA8") for outlined pen & text
    outline_width: int = 3  # outline thickness in px (1..8)
    pen_style: str = "normal"  # "normal"|"double_outline"|"neon"|"rainbow"|"sparkle"|"pearl"
    pen_taper: bool = False  # pressure-like entry/exit taper (#12)
    font_path: str = ""  # custom font file path (#6)
    double_outline: bool = False  # 3-layer puffy text outline (#7)
    deco_kind: str = ""  # "heart"|"sparkle"|"ribbon"|"crown"|"wing"|"cat_ears"|"bang"|"star" (#8)
    intensity: int = 12  # block_size for mosaic / radius for blur
    brush_mode: str = "mosaic"  # "mosaic" | "blur" | "black" (for mosaic_brush)
    tail_dir: str = "bl"  # "bl" | "br" | "tl" | "tr" (for callout)
    arrow_style: str = "single"  # "single" | "double" | "curve" (for arrow)
    line_style: str = "solid"  # "solid" | "dashed" (for arrow / rect / ellipse)
    stamp_bytes: bytes = b""  # PNG bytes for image_stamp
    opacity: float = 1.0  # 0.15 .. 1.0 (#5)
    shadow: bool = False  # drop shadow (#6)
    visible: bool = True  # layer visibility (#25)
    locked: bool = False  # layer lock (#25)
    points: list[tuple[int, int]] = field(default_factory=list)
    strokes: list[list[tuple[int, int]]] = field(default_factory=list)
    id: str = field(default_factory=lambda: uuid.uuid4().hex[:8])

    def all_strokes(self) -> list[list[tuple[int, int]]]:
        if self.strokes:
            return [s for s in self.strokes if s]
        if self.points:
            return [self.points]
        return []

    def bounds(self) -> Rect:
        if self.kind in ("pen", "highlighter", "mosaic_brush"):
            sts = self.all_strokes()
            if sts:
                xs = [p[0] for s in sts for p in s]
                ys = [p[1] for s in sts for p in s]
                pad = max(6, self.width * (3 if self.kind == "mosaic_brush" else 1) + (self.outline_width * 2 if self.outline_color else 0))
                return Rect(
                    min(xs) - pad,
                    min(ys) - pad,
                    max(12, max(xs) - min(xs) + pad * 2),
                    max(12, max(ys) - min(ys) + pad * 2),
                )
        if self.kind == "text":
            return measure_text_bounds(self.x0, self.y0, self.text, self.font_size, self.bold, font_path=self.font_path)
        lx0, ly0 = min(self.x0, self.x1), min(self.y0, self.y1)
        lx1, ly1 = max(self.x0, self.x1), max(self.y0, self.y1)
        return Rect(lx0, ly0, max(6, lx1 - lx0), max(6, ly1 - ly0))

    def translate(self, dx: int, dy: int) -> None:
        self.x0 += dx
        self.y0 += dy
        self.x1 += dx
        self.y1 += dy
        if self.points:
            self.points = [(px + dx, py + dy) for (px, py) in self.points]
        if self.strokes:
            self.strokes = [[(px + dx, py + dy) for (px, py) in s] for s in self.strokes]

    def scale_coords(self, sx: float, sy: float) -> None:
        """Scale coordinates and stroke/font sizes proportionally after an image resize (#26)."""
        self.x0 = int(round(self.x0 * sx))
        self.y0 = int(round(self.y0 * sy))
        self.x1 = int(round(self.x1 * sx))
        self.y1 = int(round(self.y1 * sy))
        if self.points:
            self.points = [(int(round(px * sx)), int(round(py * sy))) for (px, py) in self.points]
        if self.strokes:
            self.strokes = [
                [(int(round(px * sx)), int(round(py * sy))) for (px, py) in s]
                for s in self.strokes
            ]
        s_avg = (sx + sy) * 0.5
        self.width = max(1, int(round(self.width * s_avg)))
        self.font_size = max(8, int(round(self.font_size * s_avg)))
        self.intensity = max(2, int(round(self.intensity * s_avg)))
        self.outline_width = max(1, int(round(self.outline_width * s_avg)))

    def transform_coords(self, op: str, w: int, h: int) -> None:
        """Transform item coordinates to match an image rotate/flip operation on (w, h)."""
        def _xf(x: int, y: int) -> tuple[int, int]:
            if op == "rot_cw":
                return (h - 1 - y, x)
            if op == "rot_ccw":
                return (y, w - 1 - x)
            if op == "flip_h":
                return (w - 1 - x, y)
            if op == "flip_v":
                return (x, h - 1 - y)
            return (x, y)

        if self.kind == "text":
            b = self.bounds()
            cx, cy = b.x + b.w // 2, b.y + b.h // 2
            ncx, ncy = _xf(cx, cy)
            nw, nh = (h, w) if op in ("rot_cw", "rot_ccw") else (w, h)
            nx = max(0, min(max(0, nw - b.w), ncx - b.w // 2))
            ny = max(0, min(max(0, nh - b.h), ncy - b.h // 2))
            self.x0 = self.x1 = nx
            self.y0 = self.y1 = ny
            return

        nx0, ny0 = _xf(self.x0, self.y0)
        nx1, ny1 = _xf(self.x1, self.y1)
        if self.kind == "arrow":
            self.x0, self.y0, self.x1, self.y1 = nx0, ny0, nx1, ny1
        else:
            self.x0, self.y0 = min(nx0, nx1), min(ny0, ny1)
            self.x1, self.y1 = max(nx0, nx1), max(ny0, ny1)
        if self.points:
            self.points = [_xf(px, py) for (px, py) in self.points]
        if self.strokes:
            self.strokes = [[_xf(px, py) for (px, py) in s] for s in self.strokes]

    def hit_test(self, px: int, py: int, tolerance: int = 8) -> bool:
        if self.kind in ("pen", "highlighter", "mosaic_brush"):
            sts = self.all_strokes()
            if sts:
                tol = max(tolerance, self.width * (3 if self.kind == "mosaic_brush" else 1) + 6)
                for s in sts:
                    if len(s) == 1:
                        if math.hypot(px - s[0][0], py - s[0][1]) <= tol:
                            return True
                    else:
                        for i in range(len(s) - 1):
                            p0, p1 = s[i], s[i + 1]
                            if _point_to_segment_dist(px, py, p0[0], p0[1], p1[0], p1[1]) <= tol:
                                return True
                return False
        if self.kind == "arrow":
            tol = max(tolerance, self.width + 6)
            if self.arrow_style == "curve":
                dx = self.x1 - self.x0
                dy = self.y1 - self.y0
                dist = math.hypot(dx, dy)
                mx = (self.x0 + self.x1) / 2.0
                my = (self.y0 + self.y1) / 2.0
                if dist >= 4.0:
                    nx, ny = -dy / dist, dx / dist
                    bend = min(140.0, dist * 0.24)
                    cx, cy = mx + nx * bend, my + ny * bend
                else:
                    cx, cy = mx, my
                steps = 16
                prev_x, prev_y = float(self.x0), float(self.y0)
                for i in range(1, steps + 1):
                    t = i / steps
                    u = 1.0 - t
                    qx = u * u * self.x0 + 2 * u * t * cx + t * t * self.x1
                    qy = u * u * self.y0 + 2 * u * t * cy + t * t * self.y1
                    if _point_to_segment_dist(px, py, prev_x, prev_y, qx, qy) <= tol:
                        return True
                    prev_x, prev_y = qx, qy
                return False
            return _point_to_segment_dist(px, py, self.x0, self.y0, self.x1, self.y1) <= tol
        b = self.bounds()
        return (
            b.x - tolerance <= px <= b.right + tolerance
            and b.y - tolerance <= py <= b.bottom + tolerance
        )


def _point_to_segment_dist(px: float, py: float, x0: float, y0: float, x1: float, y1: float) -> float:
    dx, dy = x1 - x0, y1 - y0
    if dx == 0 and dy == 0:
        return math.hypot(px - x0, py - y0)
    t = max(0.0, min(1.0, ((px - x0) * dx + (py - y0) * dy) / (dx * dx + dy * dy)))
    proj_x = x0 + t * dx
    proj_y = y0 + t * dy
    return math.hypot(px - proj_x, py - proj_y)


@dataclass
class _DocState:
    items: list[AnnotationItem]
    frame_enabled: bool
    frame_preset: str
    crop_box: Rect | None = None
    transforms: list[str] = field(default_factory=list)  # ordered "rot_cw"|"rot_ccw"|"flip_h"|"flip_v"
    canvas_pad: int = 0
    watermark_enabled: bool = False
    watermark_text: str = ""
    watermark_pos: str = "br"  # "br" | "bl" | "tr" | "tl" | "center" | "tile"
    watermark_opacity: float = 0.65
    watermark_size: int = 0  # 0 = auto
    watermark_logo_bytes: bytes | None = None
    frame_custom_colors: tuple[tuple[int, int, int], tuple[int, int, int]] | None = None
    # Non-destructive image quality enhancements
    auto_enhance: bool = False
    brightness: float = 1.0
    contrast: float = 1.0
    saturation: float = 1.0
    sharpness: float = 1.0
    # Extended beautify frame options
    frame_backdrop: str = "gradient"  # "gradient" | "blur"
    frame_padding: int = 48
    frame_radius: int = 14
    frame_shadow: int = 24
    frame_border: bool = True
    frame_aspect: str = "auto"  # "auto" | "16:9" | "4:3" | "1:1"
    # Photo color grading, free rotate, background transparency & shape cutout (#1,#2,#3,#6,#13,#15,#16)
    temperature: float = 0.0  # -1.0 .. 1.0
    tint: float = 0.0  # -1.0 .. 1.0
    highlights: float = 0.0  # -1.0 .. 1.0
    shadows: float = 0.0  # -1.0 .. 1.0
    vibrance: float = 0.0  # -1.0 .. 1.0
    clarity: float = 0.0  # -1.0 .. 1.0
    dehaze: float = 0.0  # -1.0 .. 1.0
    bloom: float = 0.0  # 0.0 .. 1.0
    denoise: float = 0.0  # 0.0 .. 1.0 (#6)
    soft_glamour: float = 0.0  # 0.0 .. 1.0 Purikura soft skin + glow (#13)
    deco_overlay_mode: str = "none"  # "none"|"sparkle"|"heart_bokeh"|"pastel_dream" (#12)
    deco_overlay_strength: float = 0.55  # 0.0 .. 1.0 (#12)
    hsl_adjustments: dict[str, tuple[float, float, float]] = field(default_factory=dict)  # band -> (h,s,l) (#1)
    vignette: float = 0.0  # 0.0 .. 1.0
    grain: float = 0.0  # 0.0 .. 1.0
    fade: float = 0.0  # 0.0 .. 1.0
    color_pop_enabled: bool = False
    color_pop_color: str = "#FF3B30"
    color_pop_tolerance: float = 38.0
    free_angle: float = 0.0  # -180.0 .. 180.0
    free_angle_mode: str = "crop"  # "crop" (auto-zoom) | "fit" (transparent corners)
    color_keys: list[tuple[int, int, int, int]] = field(default_factory=list)
    cutout_shape: str = "none"  # "none" | "circle" | "rounded"
    cutout_radius: int = 40
    sticker_enabled: bool = False  # sticker outline + shadow for RGBA cutouts (#11)
    sticker_width: int = 8
    sticker_color: str = "#FFFFFF"
    levels_black: int = 0  # 0..240 (#16)
    levels_gamma: float = 1.0  # 0.25..3.0 (#16)
    levels_white: int = 255  # 10..255 (#16)
    bg_fill_mode: str = "none"  # "none" | "solid" | "gradient"
    bg_fill_color: str = "#FFFFFF"
    bg_fill_gradient: str = "Lavender"
    ai_base_bytes: bytes | None = None
    ai_base_id: str = ""
    ai_base_size: tuple[int, int] | None = None
    label: str = "初期状態"


def _has_alpha_channel(img: Image.Image) -> bool:
    if img.mode in ("RGBA", "LA", "PA"):
        return True
    return "transparency" in img.info


def load_image_for_editor(path) -> Image.Image:
    """Load an image file preserving alpha transparency when present."""
    with Image.open(path) as raw:
        if _has_alpha_channel(raw):
            rgba = raw.convert("RGBA")
            extrema = rgba.getchannel("A").getextrema()
            if extrema[0] < 255:
                return rgba
        return raw.convert("RGB")


class AnnotationDocument:
    """Non-destructive vector annotation + crop + transform + enhance + watermark + frame document.

    Caches intermediate transformed and enhanced base images by state key so annotation edits
    on high-resolution (4K) captures stay fast (#9).
    """

    def __init__(self, base_image: Image.Image, max_history: int = MAX_UNDO_HISTORY) -> None:
        if _has_alpha_channel(base_image):
            rgba = base_image.convert("RGBA")
            self.base_image: Image.Image = rgba if rgba.getchannel("A").getextrema()[0] < 255 else rgba.convert("RGB")
        else:
            self.base_image = base_image.convert("RGB")
        self.max_history: int = max(2, int(max_history))
        self.frame_padding: int = 48
        self._preview_overrides: dict[str, object] = {}
        self._base_cache: tuple[tuple, Image.Image] | None = None
        self._enh_cache: tuple[tuple, Image.Image] | None = None
        self._history: list[_DocState] = [
            _DocState(items=[], frame_enabled=False, frame_preset="Lavender", crop_box=None)
        ]
        self._idx: int = 0

    def _effective(self, field_name: str):
        if field_name in self._preview_overrides:
            return self._preview_overrides[field_name]
        return getattr(self.state, field_name)

    def set_preview_overrides(self, **kwargs) -> None:
        self._preview_overrides.update(kwargs)

    def clear_preview_overrides(self) -> None:
        self._preview_overrides.clear()

    @property
    def state(self) -> _DocState:
        return self._history[self._idx]

    @property
    def items(self) -> list[AnnotationItem]:
        return self.state.items

    @property
    def frame_enabled(self) -> bool:
        return self.state.frame_enabled

    @property
    def frame_preset(self) -> str:
        return self.state.frame_preset

    @property
    def frame_custom_colors(self) -> tuple[tuple[int, int, int], tuple[int, int, int]] | None:
        return self.state.frame_custom_colors

    @property
    def watermark_enabled(self) -> bool:
        return self.state.watermark_enabled

    @property
    def watermark_text(self) -> str:
        return self.state.watermark_text

    @property
    def crop_box(self) -> Rect:
        if self.state.crop_box is not None:
            return self.state.crop_box
        if self.state.ai_base_size is not None:
            return Rect(0, 0, self.state.ai_base_size[0], self.state.ai_base_size[1])
        return Rect(0, 0, self.base_image.width, self.base_image.height)

    def _base_cache_key(self) -> tuple:
        cb = self.state.crop_box
        cb_key = None if cb is None else (cb.x, cb.y, cb.w, cb.h)
        return (
            self.state.ai_base_id,
            cb_key,
            tuple(self.state.transforms),
            int(self.state.canvas_pad),
            tuple(self.state.color_keys),
            self.state.cutout_shape,
            int(self.state.cutout_radius),
            bool(self.state.sticker_enabled),
            int(self.state.sticker_width),
            self.state.sticker_color,
            self.state.bg_fill_mode,
            self.state.bg_fill_color,
            self.state.bg_fill_gradient,
        )

    @property
    def active_base_image(self) -> Image.Image:
        key = self._base_cache_key()
        if self._base_cache is not None and self._base_cache[0] == key:
            return self._base_cache[1]

        src = (
            Image.open(io.BytesIO(self.state.ai_base_bytes)).convert("RGBA")
            if self.state.ai_base_bytes is not None
            else self.base_image
        )
        cb = self.state.crop_box
        img = src if cb is None else src.crop((cb.x, cb.y, cb.right, cb.bottom))
        for op in self.state.transforms:
            if op == "rot_cw":
                img = img.transpose(Image.Transpose.ROTATE_270)
            elif op == "rot_ccw":
                img = img.transpose(Image.Transpose.ROTATE_90)
            elif op == "flip_h":
                img = img.transpose(Image.Transpose.FLIP_LEFT_RIGHT)
            elif op == "flip_v":
                img = img.transpose(Image.Transpose.FLIP_TOP_BOTTOM)
        cpad = max(0, int(self.state.canvas_pad))
        if cpad > 0:
            if img.mode == "RGBA":
                expanded = Image.new("RGBA", (img.width + cpad * 2, img.height + cpad * 2), (0, 0, 0, 0))
                expanded.paste(img, (cpad, cpad), img)
            else:
                bg_rgb = img.getpixel((0, 0))
                expanded = Image.new("RGB", (img.width + cpad * 2, img.height + cpad * 2), bg_rgb)
                expanded.paste(img, (cpad, cpad))
            img = expanded

        for r, g, b, tol in self.state.color_keys:
            img = apply_color_key_transparency(img, (r, g, b), tolerance=tol)
        if self.state.cutout_shape in ("circle", "rounded", "heart", "star", "scallop"):
            img = apply_shape_cutout(img, shape=self.state.cutout_shape, radius=self.state.cutout_radius)

        if img.mode == "RGBA" and self.state.sticker_enabled:
            img = apply_sticker_outline(
                img,
                width=int(self.state.sticker_width),
                color=hex_to_rgb(self.state.sticker_color),
                shadow=True,
            )

        if img.mode == "RGBA" and self.state.bg_fill_mode in ("solid", "gradient"):
            if self.state.bg_fill_mode == "solid":
                r, g, b = hex_to_rgb(self.state.bg_fill_color)
                bg = Image.new("RGBA", img.size, (r, g, b, 255))
            else:
                from .image_effects import GRADIENT_PRESETS, make_gradient_background

                c1, c2 = GRADIENT_PRESETS.get(self.state.bg_fill_gradient, ((14, 165, 233), (139, 92, 246)))
                bg = make_gradient_background(img.width, img.height, c1, c2).convert("RGBA")
            img = Image.alpha_composite(bg, img).convert("RGB")

        self._base_cache = (key, img)
        return img

    @property
    def enhanced_base_image(self) -> Image.Image:
        """Return active_base_image with current non-destructive quality enhancements applied (cached)."""
        enh_key = (
            self._base_cache_key(),
            bool(self._effective("auto_enhance")),
            round(float(self._effective("brightness")), 3),
            round(float(self._effective("contrast")), 3),
            round(float(self._effective("saturation")), 3),
            round(float(self._effective("sharpness")), 3),
            round(float(self._effective("temperature")), 3),
            round(float(self._effective("tint")), 3),
            round(float(self._effective("highlights")), 3),
            round(float(self._effective("shadows")), 3),
            round(float(self._effective("vignette")), 3),
            round(float(self._effective("grain")), 3),
            round(float(self._effective("fade")), 3),
            bool(self._effective("color_pop_enabled")),
            str(self._effective("color_pop_color")),
            round(float(self._effective("color_pop_tolerance")), 1),
            round(float(self._effective("free_angle")), 2),
            int(self._effective("levels_black")),
            round(float(self._effective("levels_gamma")), 2),
            int(self._effective("levels_white")),
            round(float(self._effective("vibrance")), 3),
            round(float(self._effective("clarity")), 3),
            round(float(self._effective("dehaze")), 3),
            round(float(self._effective("bloom")), 3),
            str(self._effective("free_angle_mode")),
            round(float(self._effective("denoise")), 3),
            tuple(
                sorted(
                    (k, round(float(v[0]), 2), round(float(v[1]), 2), round(float(v[2]), 2))
                    for k, v in (self._effective("hsl_adjustments") or {}).items()
                )
            ),
            round(float(self._effective("soft_glamour")), 3),
            str(self._effective("deco_overlay_mode")),
            round(float(self._effective("deco_overlay_strength")), 3),
        )
        if self._enh_cache is not None and self._enh_cache[0] == enh_key:
            return self._enh_cache[1]

        out = self.active_base_image
        if abs(enh_key[16]) >= 0.05:
            out = apply_free_rotate(out, enh_key[16], mode=enh_key[24])
        if enh_key[25] > 0.005:
            out = apply_denoise(out, strength=enh_key[25])
        if enh_key[27] > 0.005:
            out = apply_soft_glamour(out, amount=enh_key[27])
        out = apply_levels_adjustment(
            out,
            black_point=enh_key[17],
            gamma=enh_key[18],
            white_point=enh_key[19],
        )
        out = apply_image_enhance(
            out,
            auto_enhance=enh_key[1],
            brightness=enh_key[2],
            contrast=enh_key[3],
            saturation=enh_key[4],
            sharpness=enh_key[5],
        )
        out = apply_photo_adjustments(
            out,
            temperature=enh_key[6],
            tint=enh_key[7],
            highlights=enh_key[8],
            shadows=enh_key[9],
            vibrance=enh_key[20],
            clarity=enh_key[21],
            dehaze=enh_key[22],
            bloom=enh_key[23],
            vignette=enh_key[10],
            grain=enh_key[11],
            fade=enh_key[12],
            color_pop_enabled=enh_key[13],
            color_pop_hex=enh_key[14],
            color_pop_tolerance=enh_key[15],
        )
        if enh_key[26]:
            hsl_dict = {k: (h, s, l) for k, h, s, l in enh_key[26]}
            out = apply_hsl_adjustments(out, hsl_dict)
        if enh_key[28] != "none" and enh_key[29] > 0.01:
            out = apply_sparkle_overlay(out, mode=enh_key[28], strength=enh_key[29])
        self._enh_cache = (enh_key, out)
        return out

    @property
    def history_index(self) -> int:
        return self._idx

    @property
    def history_length(self) -> int:
        return len(self._history)

    @property
    def history_labels(self) -> list[str]:
        return [st.label for st in self._history]

    def jump_to_history(self, index: int) -> bool:
        if 0 <= index < len(self._history) and index != self._idx:
            self.clear_preview_overrides()
            self._idx = index
            return True
        return False

    @property
    def is_modified(self) -> bool:
        s = self.state
        enhanced = (
            s.auto_enhance
            or abs(s.brightness - 1.0) >= 1e-3
            or abs(s.contrast - 1.0) >= 1e-3
            or abs(s.saturation - 1.0) >= 1e-3
            or abs(s.sharpness - 1.0) >= 1e-3
            or abs(s.temperature) >= 1e-3
            or abs(s.tint) >= 1e-3
            or abs(s.highlights) >= 1e-3
            or abs(s.shadows) >= 1e-3
            or s.vignette >= 1e-3
            or s.grain >= 1e-3
            or s.fade >= 1e-3
            or s.color_pop_enabled
            or abs(s.free_angle) >= 0.05
            or bool(s.color_keys)
            or s.cutout_shape != "none"
        )
        return (
            bool(s.items)
            or s.frame_enabled
            or s.crop_box is not None
            or bool(s.transforms)
            or s.canvas_pad > 0
            or s.watermark_enabled
            or enhanced
        )

    @property
    def content_offset(self) -> tuple[int, int]:
        if self.frame_enabled:
            w, h = self.active_base_image.size
            pad = int(self._effective("frame_padding"))
            aspect = str(self._effective("frame_aspect"))
            _, _, ox, oy = compute_beautify_layout(w, h, padding=pad, aspect_fit=aspect)
            return (ox, oy)
        return (0, 0)

    def _push_state(self, new_state: _DocState, label: str | None = None) -> None:
        if label:
            new_state.label = label
        elif new_state.label == self.state.label:
            new_state.label = "編集"
        self._history = self._history[: self._idx + 1]
        self._history.append(new_state)
        if len(self._history) > self.max_history:
            overflow = len(self._history) - self.max_history
            self._history = self._history[overflow:]
        self._idx = len(self._history) - 1

    def _clone_state(self) -> _DocState:
        """Lightweight state clone sharing immutable binary payloads (stamp/logo/AI bytes) (#1)."""
        st = self.state
        cloned_items = [
            replace(
                it,
                points=list(it.points),
                strokes=[list(s) for s in it.strokes],
            )
            for it in st.items
        ]
        return replace(
            st,
            items=cloned_items,
            crop_box=(Rect(st.crop_box.x, st.crop_box.y, st.crop_box.w, st.crop_box.h) if st.crop_box is not None else None),
            transforms=list(st.transforms),
            hsl_adjustments=dict(st.hsl_adjustments),
            color_keys=list(st.color_keys),
        )

    def erase_strokes_along(self, eraser_pts: list[tuple[int, int]], radius: float) -> bool:
        """Partially erase freehand pen/highlighter/mosaic_brush strokes touched by eraser path (#11)."""
        if not eraser_pts or radius <= 0.0:
            return False

        def _hit_eraser(px: int, py: int, r: float) -> bool:
            if len(eraser_pts) == 1:
                return math.hypot(px - eraser_pts[0][0], py - eraser_pts[0][1]) <= r
            for i in range(len(eraser_pts) - 1):
                e0, e1 = eraser_pts[i], eraser_pts[i + 1]
                if _point_to_segment_dist(px, py, e0[0], e0[1], e1[0], e1[1]) <= r:
                    return True
            return False

        changed = False
        nxt = self._clone_state()
        kept_items: list[AnnotationItem] = []
        for it in nxt.items:
            if it.kind not in ("pen", "highlighter", "mosaic_brush") or not it.visible or it.locked:
                kept_items.append(it)
                continue
            sts = it.all_strokes()
            if not sts:
                kept_items.append(it)
                continue
            hit_r = float(radius) + it.width * (0.5 if it.kind == "pen" else 1.2)
            new_strokes: list[list[tuple[int, int]]] = []
            item_changed = False
            for s in sts:
                cur_seg: list[tuple[int, int]] = []
                for pt in s:
                    if _hit_eraser(pt[0], pt[1], hit_r):
                        item_changed = True
                        if cur_seg:
                            new_strokes.append(cur_seg)
                            cur_seg = []
                    else:
                        cur_seg.append(pt)
                if cur_seg:
                    new_strokes.append(cur_seg)
            if not item_changed:
                kept_items.append(it)
                continue
            changed = True
            if not new_strokes:
                continue  # entire layer erased
            it.strokes = new_strokes
            it.points = list(new_strokes[0])
            xs = [p[0] for s in new_strokes for p in s]
            ys = [p[1] for s in new_strokes for p in s]
            it.x0, it.y0, it.x1, it.y1 = min(xs), min(ys), max(xs), max(ys)
            kept_items.append(it)

        if not changed:
            return False
        nxt.items = kept_items
        self._push_state(nxt, "消しゴム")
        return True

    def add_item(self, item: AnnotationItem) -> int:
        nxt = self._clone_state()
        nxt.items.append(item)
        self._push_state(nxt, f"注釈追加 ({item.kind})")
        return len(nxt.items) - 1

    def append_stroke_to_item(self, index: int, stroke: list[tuple[int, int]]) -> int:
        """Append a new stroke into an existing freehand item while keeping per-stroke Undo."""
        if not stroke or not (0 <= index < len(self.items)):
            return index
        nxt = self._clone_state()
        it = nxt.items[index]
        if not it.strokes:
            if it.points:
                it.strokes = [list(it.points)]
            else:
                it.strokes = []
        it.strokes.append(list(stroke))
        if not it.points:
            it.points = list(stroke)
        xs = [p[0] for s in it.strokes for p in s]
        ys = [p[1] for s in it.strokes for p in s]
        it.x0, it.y0, it.x1, it.y1 = min(xs), min(ys), max(xs), max(ys)
        self._push_state(nxt, f"ペン描画 ({len(it.strokes)}画)")
        return index

    def add_items(self, new_items: list[AnnotationItem]) -> None:
        if not new_items:
            return
        nxt = self._clone_state()
        nxt.items.extend(new_items)
        self._push_state(nxt)

    def move_item(self, index: int, dx: int, dy: int) -> None:
        if (dx == 0 and dy == 0) or not (0 <= index < len(self.items)) or self.items[index].locked:
            return
        nxt = self._clone_state()
        nxt.items[index].translate(dx, dy)
        self._push_state(nxt)

    def resize_item(self, index: int, x0: int, y0: int, x1: int, y1: int) -> None:
        if not (0 <= index < len(self.items)) or self.items[index].locked:
            return
        nxt = self._clone_state()
        it = nxt.items[index]
        it.x0, it.y0, it.x1, it.y1 = int(x0), int(y0), int(x1), int(y1)
        self._push_state(nxt)

    def update_item_style(
        self,
        index: int,
        color: str | None = None,
        width: int | None = None,
        font_size: int | None = None,
        intensity: int | None = None,
        outline: bool | None = None,
        brush_mode: str | None = None,
        tail_dir: str | None = None,
        arrow_style: str | None = None,
        line_style: str | None = None,
        opacity: float | None = None,
        shadow: bool | None = None,
        outline_color: str | None = None,
        outline_width: int | None = None,
        pen_style: str | None = None,
        pen_taper: bool | None = None,
        font_path: str | None = None,
        double_outline: bool | None = None,
    ) -> bool:
        if not (0 <= index < len(self.items)) or self.items[index].locked:
            return False
        cur = self.items[index]
        changed = False
        nxt = self._clone_state()
        it = nxt.items[index]
        if color is not None and color != cur.color:
            it.color = color
            changed = True
        if width is not None and width != cur.width:
            it.width = int(width)
            changed = True
        if font_size is not None and font_size != cur.font_size:
            it.font_size = int(font_size)
            changed = True
        if intensity is not None and intensity != cur.intensity:
            it.intensity = int(intensity)
            changed = True
        if outline is not None and outline != cur.outline:
            it.outline = bool(outline)
            changed = True
        if brush_mode is not None and brush_mode != cur.brush_mode:
            it.brush_mode = str(brush_mode)
            changed = True
        if tail_dir is not None and tail_dir != cur.tail_dir:
            it.tail_dir = str(tail_dir)
            changed = True
        if arrow_style is not None and arrow_style != cur.arrow_style:
            it.arrow_style = str(arrow_style)
            changed = True
        if opacity is not None:
            op = round(max(0.15, min(1.0, float(opacity))), 2)
            if abs(op - cur.opacity) >= 1e-3:
                it.opacity = op
                changed = True
        if shadow is not None and bool(shadow) != cur.shadow:
            it.shadow = bool(shadow)
            changed = True
        if line_style is not None and line_style != cur.line_style:
            it.line_style = str(line_style)
            changed = True
        if outline_color is not None and outline_color != cur.outline_color:
            it.outline_color = str(outline_color)
            changed = True
        if outline_width is not None:
            ow = max(1, min(8, int(outline_width)))
            if ow != cur.outline_width:
                it.outline_width = ow
                changed = True
        if pen_style is not None and str(pen_style) != cur.pen_style:
            it.pen_style = str(pen_style)
            changed = True
        if pen_taper is not None and bool(pen_taper) != cur.pen_taper:
            it.pen_taper = bool(pen_taper)
            changed = True
        if font_path is not None and str(font_path) != cur.font_path:
            it.font_path = str(font_path)
            changed = True
        if double_outline is not None and bool(double_outline) != cur.double_outline:
            it.double_outline = bool(double_outline)
            changed = True
        if changed:
            self._push_state(nxt, "スタイル変更")
        return changed

    def update_item_text(self, index: int, text: str) -> None:
        if not (0 <= index < len(self.items)):
            return
        nxt = self._clone_state()
        nxt.items[index].text = text
        self._push_state(nxt)

    def delete_item(self, index: int) -> bool:
        if not (0 <= index < len(self.items)):
            return False
        nxt = self._clone_state()
        nxt.items.pop(index)
        self._push_state(nxt)
        return True

    def bring_to_front(self, index: int) -> int:
        if not (0 <= index < len(self.items)) or index == len(self.items) - 1:
            return index
        nxt = self._clone_state()
        item = nxt.items.pop(index)
        nxt.items.append(item)
        self._push_state(nxt)
        return len(nxt.items) - 1

    def send_to_back(self, index: int) -> int:
        if not (0 <= index < len(self.items)) or index == 0:
            return index
        nxt = self._clone_state()
        item = nxt.items.pop(index)
        nxt.items.insert(0, item)
        self._push_state(nxt)
        return 0

    def duplicate_item(self, index: int, offset: int = 16) -> int | None:
        if not (0 <= index < len(self.items)):
            return None
        nxt = self._clone_state()
        dup = copy.deepcopy(nxt.items[index])
        dup.id = uuid.uuid4().hex[:8]
        dup.translate(offset, offset)
        nxt.items.append(dup)
        self._push_state(nxt)
        return len(nxt.items) - 1

    def _apply_geometric_transform(self, op: str) -> None:
        w, h = self.active_base_image.size
        nxt = self._clone_state()
        nxt.transforms.append(op)
        for it in nxt.items:
            it.transform_coords(op, w, h)
        self._push_state(nxt)

    def rotate_90(self, clockwise: bool = True) -> None:
        self._apply_geometric_transform("rot_cw" if clockwise else "rot_ccw")

    def toggle_flip_h(self) -> None:
        self._apply_geometric_transform("flip_h")

    def toggle_flip_v(self) -> None:
        self._apply_geometric_transform("flip_v")

    def expand_canvas(self, pad_delta: int = 40) -> None:
        """Non-destructively expand canvas margins on all 4 sides and shift annotations accordingly."""
        delta = max(8, int(pad_delta))
        nxt = self._clone_state()
        nxt.canvas_pad += delta
        for it in nxt.items:
            it.translate(delta, delta)
        self._push_state(nxt)

    def set_watermark(
        self,
        enabled: bool,
        text: str | None = None,
        *,
        pos: str | None = None,
        opacity: float | None = None,
        size: int | None = None,
        logo_bytes: bytes | None = None,
        clear_logo: bool = False,
    ) -> None:
        target_text = self.state.watermark_text if text is None else text
        target_pos = self.state.watermark_pos if pos is None else (pos if pos in ("br", "bl", "tr", "tl", "center", "tile") else self.state.watermark_pos)
        target_op = self.state.watermark_opacity if opacity is None else round(max(0.1, min(1.0, float(opacity))), 2)
        target_sz = self.state.watermark_size if size is None else max(0, min(64, int(size)))
        target_logo = None if clear_logo else (logo_bytes if logo_bytes is not None else self.state.watermark_logo_bytes)
        if (
            self.state.watermark_enabled == enabled
            and self.state.watermark_text == target_text
            and self.state.watermark_pos == target_pos
            and abs(self.state.watermark_opacity - target_op) < 1e-3
            and self.state.watermark_size == target_sz
            and self.state.watermark_logo_bytes == target_logo
        ):
            return
        nxt = self._clone_state()
        nxt.watermark_enabled = enabled
        nxt.watermark_text = target_text
        nxt.watermark_pos = target_pos
        nxt.watermark_opacity = target_op
        nxt.watermark_size = target_sz
        nxt.watermark_logo_bytes = target_logo
        self._push_state(nxt, "透かし設定")

    def crop(self, rel_rect: Rect) -> bool:
        """Non-destructively crop active canvas to `rel_rect`, accounting for canvas_pad."""
        cur = self.crop_box
        cpad = max(0, int(self.state.canvas_pad))
        if cpad > 0:
            ix0 = max(0, min(cur.w, rel_rect.x - cpad))
            iy0 = max(0, min(cur.h, rel_rect.y - cpad))
            ix1 = max(0, min(cur.w, rel_rect.right - cpad))
            iy1 = max(0, min(cur.h, rel_rect.bottom - cpad))
            if ix1 - ix0 < 8 or iy1 - iy0 < 8:
                return False
            nxt = self._clone_state()
            nxt.crop_box = Rect(cur.x + ix0, cur.y + iy0, ix1 - ix0, iy1 - iy0)
            nxt.canvas_pad = 0
            shift_x = cpad + ix0
            shift_y = cpad + iy0
            for it in nxt.items:
                it.translate(-shift_x, -shift_y)
            self._push_state(nxt)
            return True

        nx = max(cur.x, cur.x + rel_rect.x)
        ny = max(cur.y, cur.y + rel_rect.y)
        nr = min(cur.right, cur.x + rel_rect.right)
        nb = min(cur.bottom, cur.y + rel_rect.bottom)
        if nr - nx < 8 or nb - ny < 8:
            return False
        dx, dy = nx - cur.x, ny - cur.y
        nxt = self._clone_state()
        nxt.crop_box = Rect(nx, ny, nr - nx, nb - ny)
        for it in nxt.items:
            it.translate(-dx, -dy)
        self._push_state(nxt)
        return True

    def auto_trim_margins(self, tolerance: int = 12) -> bool:
        tight = detect_solid_margin_crop(self.active_base_image, tolerance=tolerance)
        if tight is None:
            return False
        return self.crop(tight)

    def apply_ai_background_removal(
        self,
        cutout_rgba: Image.Image,
        label: str = "AI背景透過 (Nano Banana 3)",
        *,
        reset_alpha_fx: bool = True,
    ) -> None:
        """Non-destructively replace the active base with a processed image (Undoable)."""
        self.clear_preview_overrides()
        if _has_alpha_channel(cutout_rgba):
            rgba = cutout_rgba.convert("RGBA")
            save_img = rgba if rgba.getchannel("A").getextrema()[0] < 255 else rgba.convert("RGB")
        else:
            save_img = cutout_rgba.convert("RGB")
        buf = io.BytesIO()
        save_img.save(buf, format="PNG", compress_level=1)
        nxt = self._clone_state()
        nxt.ai_base_bytes = buf.getvalue()
        nxt.ai_base_id = uuid.uuid4().hex[:8]
        nxt.ai_base_size = save_img.size
        nxt.crop_box = None
        nxt.transforms = []
        nxt.canvas_pad = 0
        if reset_alpha_fx:
            nxt.color_keys = []
            nxt.bg_fill_mode = "none"
        self._push_state(nxt, label)

    def resize_base_image(
        self,
        new_w: int,
        new_h: int,
        resampling: Image.Resampling = Image.Resampling.LANCZOS,
    ) -> bool:
        """Resize active base image and proportionally scale all existing annotations (#26)."""
        base = self.active_base_image
        old_w, old_h = base.size
        nw, nh = max(1, int(new_w)), max(1, int(new_h))
        if nw == old_w and nh == old_h:
            return False
        self.clear_preview_overrides()
        resized = base.resize((nw, nh), resampling)
        if _has_alpha_channel(resized):
            rgba = resized.convert("RGBA")
            save_img = rgba if rgba.getchannel("A").getextrema()[0] < 255 else rgba.convert("RGB")
        else:
            save_img = resized.convert("RGB")
        buf = io.BytesIO()
        save_img.save(buf, format="PNG", compress_level=1)
        sx = nw / max(1, old_w)
        sy = nh / max(1, old_h)
        nxt = self._clone_state()
        nxt.ai_base_bytes = buf.getvalue()
        nxt.ai_base_id = uuid.uuid4().hex[:8]
        nxt.ai_base_size = save_img.size
        nxt.crop_box = None
        nxt.transforms = []
        nxt.canvas_pad = 0
        for it in nxt.items:
            it.scale_coords(sx, sy)
        self._push_state(nxt, f"リサイズ ({nw}×{nh})")
        return True

    def set_bg_fill(
        self,
        mode: str,
        *,
        color: str | None = None,
        gradient: str | None = None,
    ) -> bool:
        """Composite a solid or gradient backdrop behind an RGBA transparent image (#16)."""
        valid_mode = mode if mode in ("none", "solid", "gradient") else "none"
        new_color = (color or self.state.bg_fill_color).upper()
        new_grad = gradient or self.state.bg_fill_gradient
        if (
            self.state.bg_fill_mode == valid_mode
            and self.state.bg_fill_color == new_color
            and self.state.bg_fill_gradient == new_grad
        ):
            return False
        nxt = self._clone_state()
        nxt.bg_fill_mode = valid_mode
        nxt.bg_fill_color = new_color
        nxt.bg_fill_gradient = new_grad
        lbl = "背景差し替え解除" if valid_mode == "none" else f"背景差し替え ({valid_mode})"
        self._push_state(nxt, lbl)
        return True

    def set_sticker_outline(
        self,
        enabled: bool,
        *,
        width: int | None = None,
        color: str | None = None,
    ) -> bool:
        """Enable or adjust sticker-style outline + drop shadow on RGBA cutouts (#11)."""
        en = bool(enabled)
        w = self.state.sticker_width if width is None else max(2, min(40, int(width)))
        col = self.state.sticker_color if color is None else color.upper()
        if (
            self.state.sticker_enabled == en
            and self.state.sticker_width == w
            and self.state.sticker_color == col
        ):
            return False
        nxt = self._clone_state()
        nxt.sticker_enabled = en
        nxt.sticker_width = w
        nxt.sticker_color = col
        self._push_state(nxt, "ステッカー白フチ" if en else "ステッカー白フチ解除")
        return True

    def set_levels(
        self,
        *,
        black: int | None = None,
        gamma: float | None = None,
        white: int | None = None,
    ) -> bool:
        """Set non-destructive RGB levels (black point, gamma, white point) (#16)."""
        self.clear_preview_overrides()
        bp = self.state.levels_black if black is None else max(0, min(240, int(black)))
        wp = self.state.levels_white if white is None else max(bp + 10, min(255, int(white)))
        gm = self.state.levels_gamma if gamma is None else round(max(0.25, min(3.0, float(gamma))), 2)
        if (
            self.state.levels_black == bp
            and self.state.levels_white == wp
            and abs(self.state.levels_gamma - gm) < 1e-3
        ):
            return False
        nxt = self._clone_state()
        nxt.levels_black = bp
        nxt.levels_white = wp
        nxt.levels_gamma = gm
        self._push_state(nxt, "レベル補正")
        return True

    def toggle_item_visibility(self, index: int) -> bool:
        """Toggle visibility of an annotation layer (#25)."""
        if not (0 <= index < len(self.items)):
            return False
        nxt = self._clone_state()
        nxt.items[index].visible = not nxt.items[index].visible
        self._push_state(nxt, "レイヤー表示切替")
        return True

    def toggle_item_lock(self, index: int) -> bool:
        """Toggle lock state of an annotation layer (#25)."""
        if not (0 <= index < len(self.items)):
            return False
        nxt = self._clone_state()
        nxt.items[index].locked = not nxt.items[index].locked
        self._push_state(nxt, "レイヤーロック切替")
        return True

    def move_item_order(self, index: int, delta: int) -> int | None:
        """Reorder an annotation layer by delta (-1=back, +1=front) (#25)."""
        target = index + int(delta)
        if not (0 <= index < len(self.items)) or not (0 <= target < len(self.items)) or index == target:
            return None
        nxt = self._clone_state()
        it = nxt.items.pop(index)
        nxt.items.insert(target, it)
        self._push_state(nxt, "レイヤー順序変更")
        return target

    def set_frame(
        self,
        enabled: bool,
        preset: str | None = None,
        custom_colors: tuple[tuple[int, int, int], tuple[int, int, int]] | None = None,
    ) -> None:
        self.clear_preview_overrides()
        target_preset = preset or self.frame_preset
        use_custom = (
            custom_colors
            if preset == "Custom"
            else (self.state.frame_custom_colors if target_preset == "Custom" else None)
        )
        if (
            self.frame_enabled == enabled
            and self.frame_preset == target_preset
            and self.state.frame_custom_colors == use_custom
        ):
            return
        nxt = self._clone_state()
        nxt.frame_enabled = enabled
        nxt.frame_preset = target_preset
        nxt.frame_custom_colors = use_custom
        if preset is not None:
            nxt.frame_backdrop = "gradient"
        self._push_state(nxt)

    def set_frame_style(
        self,
        backdrop: str | None = None,
        padding: int | None = None,
        radius: int | None = None,
        shadow: int | None = None,
        border: bool | None = None,
        aspect: str | None = None,
        enable_frame: bool = False,
    ) -> bool:
        self.clear_preview_overrides()
        s = self.state
        nxt = self._clone_state()
        changed = False
        if enable_frame and not s.frame_enabled:
            nxt.frame_enabled = True
            changed = True
        if backdrop is not None and backdrop != s.frame_backdrop:
            nxt.frame_backdrop = backdrop
            changed = True
        if padding is not None and int(padding) != s.frame_padding:
            nxt.frame_padding = max(0, min(140, int(padding)))
            changed = True
        if radius is not None and int(radius) != s.frame_radius:
            nxt.frame_radius = max(0, min(48, int(radius)))
            changed = True
        if shadow is not None and int(shadow) != s.frame_shadow:
            nxt.frame_shadow = max(0, min(48, int(shadow)))
            changed = True
        if border is not None and bool(border) != s.frame_border:
            nxt.frame_border = bool(border)
            changed = True
        if aspect is not None and aspect != s.frame_aspect:
            nxt.frame_aspect = aspect
            changed = True
        if changed:
            self._push_state(nxt)
        return changed

    def set_enhance(
        self,
        auto_enhance: bool | None = None,
        brightness: float | None = None,
        contrast: float | None = None,
        saturation: float | None = None,
        sharpness: float | None = None,
    ) -> bool:
        self.clear_preview_overrides()
        s = self.state
        nxt = self._clone_state()
        changed = False
        if auto_enhance is not None and bool(auto_enhance) != s.auto_enhance:
            nxt.auto_enhance = bool(auto_enhance)
            changed = True
        if brightness is not None and abs(float(brightness) - s.brightness) >= 1e-3:
            nxt.brightness = round(float(brightness), 2)
            changed = True
        if contrast is not None and abs(float(contrast) - s.contrast) >= 1e-3:
            nxt.contrast = round(float(contrast), 2)
            changed = True
        if saturation is not None and abs(float(saturation) - s.saturation) >= 1e-3:
            nxt.saturation = round(float(saturation), 2)
            changed = True
        if sharpness is not None and abs(float(sharpness) - s.sharpness) >= 1e-3:
            nxt.sharpness = round(float(sharpness), 2)
            changed = True
        if changed:
            self._push_state(nxt)
        return changed

    def reset_enhance(self) -> bool:
        return self.set_enhance(
            auto_enhance=False,
            brightness=1.0,
            contrast=1.0,
            saturation=1.0,
            sharpness=1.0,
        )

    def set_photo_grading(
        self,
        *,
        temperature: float | None = None,
        tint: float | None = None,
        highlights: float | None = None,
        shadows: float | None = None,
        vibrance: float | None = None,
        clarity: float | None = None,
        dehaze: float | None = None,
        bloom: float | None = None,
        denoise: float | None = None,
        soft_glamour: float | None = None,
        deco_overlay_mode: str | None = None,
        deco_overlay_strength: float | None = None,
        vignette: float | None = None,
        grain: float | None = None,
        fade: float | None = None,
        color_pop_enabled: bool | None = None,
        color_pop_color: str | None = None,
        color_pop_tolerance: float | None = None,
        free_angle: float | None = None,
        free_angle_mode: str | None = None,
    ) -> bool:
        self.clear_preview_overrides()
        nxt = self._clone_state()
        changed = False
        if temperature is not None:
            v = round(max(-1.0, min(1.0, float(temperature))), 2)
            if abs(nxt.temperature - v) >= 1e-3:
                nxt.temperature = v
                changed = True
        if tint is not None:
            v = round(max(-1.0, min(1.0, float(tint))), 2)
            if abs(nxt.tint - v) >= 1e-3:
                nxt.tint = v
                changed = True
        if highlights is not None:
            v = round(max(-1.0, min(1.0, float(highlights))), 2)
            if abs(nxt.highlights - v) >= 1e-3:
                nxt.highlights = v
                changed = True
        if shadows is not None:
            v = round(max(-1.0, min(1.0, float(shadows))), 2)
            if abs(nxt.shadows - v) >= 1e-3:
                nxt.shadows = v
                changed = True
        if vignette is not None:
            v = round(max(0.0, min(1.0, float(vignette))), 2)
            if abs(nxt.vignette - v) >= 1e-3:
                nxt.vignette = v
                changed = True
        if grain is not None:
            v = round(max(0.0, min(1.0, float(grain))), 2)
            if abs(nxt.grain - v) >= 1e-3:
                nxt.grain = v
                changed = True
        if fade is not None:
            v = round(max(0.0, min(1.0, float(fade))), 2)
            if abs(nxt.fade - v) >= 1e-3:
                nxt.fade = v
                changed = True
        if vibrance is not None:
            v = round(max(-1.0, min(1.0, float(vibrance))), 2)
            if abs(nxt.vibrance - v) >= 1e-3:
                nxt.vibrance = v
                changed = True
        if clarity is not None:
            v = round(max(-1.0, min(1.0, float(clarity))), 2)
            if abs(nxt.clarity - v) >= 1e-3:
                nxt.clarity = v
                changed = True
        if dehaze is not None:
            v = round(max(-1.0, min(1.0, float(dehaze))), 2)
            if abs(nxt.dehaze - v) >= 1e-3:
                nxt.dehaze = v
                changed = True
        if bloom is not None:
            v = round(max(0.0, min(1.0, float(bloom))), 2)
            if abs(nxt.bloom - v) >= 1e-3:
                nxt.bloom = v
                changed = True
        if denoise is not None:
            v = round(max(0.0, min(1.0, float(denoise))), 2)
            if abs(nxt.denoise - v) >= 1e-3:
                nxt.denoise = v
                changed = True
        if soft_glamour is not None:
            v = round(max(0.0, min(1.0, float(soft_glamour))), 2)
            if abs(nxt.soft_glamour - v) >= 1e-3:
                nxt.soft_glamour = v
                changed = True
        if deco_overlay_mode is not None:
            m = str(deco_overlay_mode) if str(deco_overlay_mode) in ("none", "sparkle", "heart_bokeh", "pastel_dream") else "none"
            if nxt.deco_overlay_mode != m:
                nxt.deco_overlay_mode = m
                changed = True
        if deco_overlay_strength is not None:
            v = round(max(0.0, min(1.0, float(deco_overlay_strength))), 2)
            if abs(nxt.deco_overlay_strength - v) >= 1e-3:
                nxt.deco_overlay_strength = v
                changed = True
        if color_pop_enabled is not None and nxt.color_pop_enabled != bool(color_pop_enabled):
            nxt.color_pop_enabled = bool(color_pop_enabled)
            changed = True
        if color_pop_color is not None and nxt.color_pop_color != str(color_pop_color).upper():
            nxt.color_pop_color = str(color_pop_color).upper()
            changed = True
        if color_pop_tolerance is not None:
            v = round(max(5.0, min(95.0, float(color_pop_tolerance))), 1)
            if abs(nxt.color_pop_tolerance - v) >= 0.1:
                nxt.color_pop_tolerance = v
                changed = True
        if free_angle is not None:
            v = round(max(-180.0, min(180.0, float(free_angle))), 1)
            if abs(nxt.free_angle - v) >= 0.05:
                nxt.free_angle = v
                changed = True
        if free_angle_mode is not None:
            m = "fit" if str(free_angle_mode) == "fit" else "crop"
            if nxt.free_angle_mode != m:
                nxt.free_angle_mode = m
                changed = True
        if changed:
            self._push_state(nxt, "写真トーン・傾き補正")
        return changed

    def set_hsl_band(self, band: str, hue: float, sat: float, light: float) -> bool:
        self.clear_preview_overrides()
        nxt = self._clone_state()
        h = round(max(-1.0, min(1.0, float(hue))), 2)
        s = round(max(-1.0, min(1.0, float(sat))), 2)
        l = round(max(-1.0, min(1.0, float(light))), 2)
        cur = nxt.hsl_adjustments.get(band, (0.0, 0.0, 0.0))
        if abs(cur[0] - h) < 1e-3 and abs(cur[1] - s) < 1e-3 and abs(cur[2] - l) < 1e-3:
            return False
        if abs(h) < 1e-3 and abs(s) < 1e-3 and abs(l) < 1e-3:
            nxt.hsl_adjustments.pop(band, None)
        else:
            nxt.hsl_adjustments[band] = (h, s, l)
        self._push_state(nxt, f"HSL調整 ({band})")
        return True

    def add_color_key(self, rgb: tuple[int, int, int], tolerance: int = 32) -> None:
        nxt = self._clone_state()
        nxt.color_keys.append((int(rgb[0]), int(rgb[1]), int(rgb[2]), max(4, min(120, int(tolerance)))))
        self._push_state(nxt, f"背景透過 (#{rgb[0]:02X}{rgb[1]:02X}{rgb[2]:02X})")

    def set_shape_cutout(self, shape: str, radius: int = 40) -> bool:
        s = shape if shape in ("none", "circle", "rounded", "heart", "star", "scallop") else "none"
        r = max(4, min(300, int(radius)))
        if self.state.cutout_shape == s and self.state.cutout_radius == r:
            return False
        nxt = self._clone_state()
        nxt.cutout_shape = s
        nxt.cutout_radius = r
        lbl = {
            "circle": "円形切り抜き",
            "rounded": "角丸切り抜き",
            "heart": "ハート型切り抜き",
            "star": "星型切り抜き",
            "scallop": "波型切り抜き",
            "none": "切り抜き解除",
        }[s]
        self._push_state(nxt, lbl)
        return True

    def reset_style(self) -> bool:
        """Reset image enhancement, photo grading, angle, cutout, and background frame in one Undo step."""
        self.clear_preview_overrides()
        s = self.state
        if (
            s.auto_enhance is False
            and s.brightness == 1.0
            and s.contrast == 1.0
            and s.saturation == 1.0
            and s.sharpness == 1.0
            and s.temperature == 0.0
            and s.tint == 0.0
            and s.highlights == 0.0
            and s.shadows == 0.0
            and s.vignette == 0.0
            and s.grain == 0.0
            and s.fade == 0.0
            and s.vibrance == 0.0
            and s.clarity == 0.0
            and s.dehaze == 0.0
            and s.bloom == 0.0
            and s.denoise == 0.0
            and s.soft_glamour == 0.0
            and s.deco_overlay_mode == "none"
            and not s.hsl_adjustments
            and s.color_pop_enabled is False
            and s.free_angle == 0.0
            and s.free_angle_mode == "crop"
            and not s.color_keys
            and s.cutout_shape == "none"
            and s.frame_enabled is False
            and s.frame_backdrop == "gradient"
            and s.frame_preset == "Lavender"
            and s.frame_padding == 48
            and s.frame_radius == 14
            and s.frame_shadow == 24
            and s.frame_border is True
            and s.frame_aspect == "auto"
        ):
            return False
        nxt = self._clone_state()
        nxt.auto_enhance = False
        nxt.brightness = 1.0
        nxt.contrast = 1.0
        nxt.saturation = 1.0
        nxt.sharpness = 1.0
        nxt.temperature = 0.0
        nxt.tint = 0.0
        nxt.highlights = 0.0
        nxt.shadows = 0.0
        nxt.vignette = 0.0
        nxt.grain = 0.0
        nxt.fade = 0.0
        nxt.vibrance = 0.0
        nxt.clarity = 0.0
        nxt.dehaze = 0.0
        nxt.bloom = 0.0
        nxt.denoise = 0.0
        nxt.soft_glamour = 0.0
        nxt.deco_overlay_mode = "none"
        nxt.deco_overlay_strength = 0.55
        nxt.hsl_adjustments = {}
        nxt.color_pop_enabled = False
        nxt.free_angle = 0.0
        nxt.free_angle_mode = "crop"
        nxt.color_keys = []
        nxt.cutout_shape = "none"
        nxt.frame_enabled = False
        nxt.frame_backdrop = "gradient"
        nxt.frame_preset = "Lavender"
        nxt.frame_padding = 48
        nxt.frame_radius = 14
        nxt.frame_shadow = 24
        nxt.frame_border = True
        nxt.frame_aspect = "auto"
        self._push_state(nxt, "スタイル初期化")
        return True

    def apply_style_preset(self, preset: dict) -> None:
        """Apply image enhancement, photo grading, and frame settings in a single Undo step."""
        self.clear_preview_overrides()
        nxt = self._clone_state()
        nxt.auto_enhance = bool(preset.get("auto_enhance", False))
        nxt.brightness = float(preset.get("brightness", 1.0))
        nxt.contrast = float(preset.get("contrast", 1.0))
        nxt.saturation = float(preset.get("saturation", 1.0))
        nxt.sharpness = float(preset.get("sharpness", 1.0))
        nxt.temperature = float(preset.get("temperature", 0.0))
        nxt.tint = float(preset.get("tint", 0.0))
        nxt.highlights = float(preset.get("highlights", 0.0))
        nxt.shadows = float(preset.get("shadows", 0.0))
        nxt.vignette = float(preset.get("vignette", 0.0))
        nxt.grain = float(preset.get("grain", 0.0))
        nxt.fade = float(preset.get("fade", 0.0))
        nxt.vibrance = float(preset.get("vibrance", 0.0))
        nxt.clarity = float(preset.get("clarity", 0.0))
        nxt.dehaze = float(preset.get("dehaze", 0.0))
        nxt.bloom = float(preset.get("bloom", 0.0))
        nxt.denoise = float(preset.get("denoise", 0.0))
        nxt.soft_glamour = float(preset.get("soft_glamour", 0.0))
        ov_m = str(preset.get("deco_overlay_mode", "none"))
        nxt.deco_overlay_mode = ov_m if ov_m in ("none", "sparkle", "heart_bokeh", "pastel_dream") else "none"
        nxt.deco_overlay_strength = float(preset.get("deco_overlay_strength", 0.55))
        raw_hsl = preset.get("hsl_adjustments") or {}
        nxt.hsl_adjustments = {
            str(k): (float(v[0]), float(v[1]), float(v[2]))
            for k, v in raw_hsl.items()
            if isinstance(v, (list, tuple)) and len(v) == 3
        }
        nxt.color_pop_enabled = bool(preset.get("color_pop_enabled", False))
        nxt.color_pop_color = str(preset.get("color_pop_color", nxt.color_pop_color))
        nxt.color_pop_tolerance = float(preset.get("color_pop_tolerance", 38.0))
        nxt.free_angle = float(preset.get("free_angle", 0.0))
        nxt.free_angle_mode = "fit" if str(preset.get("free_angle_mode", "crop")) == "fit" else "crop"
        nxt.frame_enabled = bool(preset.get("frame_enabled", False))
        nxt.frame_backdrop = str(preset.get("frame_backdrop", "gradient"))
        nxt.frame_preset = str(preset.get("frame_preset", "Lavender"))
        nxt.frame_padding = int(preset.get("frame_padding", 48))
        nxt.frame_radius = int(preset.get("frame_radius", 14))
        nxt.frame_shadow = int(preset.get("frame_shadow", 24))
        nxt.frame_border = bool(preset.get("frame_border", True))
        nxt.frame_aspect = str(preset.get("frame_aspect", "auto"))
        lbl = str(preset.get("label", "")).strip()
        self._push_state(nxt, f"スタイル適用 ({lbl})" if lbl else "スタイル適用")

    def export_style_preset(self, label: str) -> dict:
        s = self.state
        return {
            "label": label,
            "auto_enhance": s.auto_enhance,
            "brightness": s.brightness,
            "contrast": s.contrast,
            "saturation": s.saturation,
            "sharpness": s.sharpness,
            "temperature": s.temperature,
            "tint": s.tint,
            "highlights": s.highlights,
            "shadows": s.shadows,
            "vignette": s.vignette,
            "grain": s.grain,
            "fade": s.fade,
            "vibrance": s.vibrance,
            "clarity": s.clarity,
            "dehaze": s.dehaze,
            "bloom": s.bloom,
            "denoise": s.denoise,
            "soft_glamour": s.soft_glamour,
            "deco_overlay_mode": s.deco_overlay_mode,
            "deco_overlay_strength": s.deco_overlay_strength,
            "hsl_adjustments": {k: list(v) for k, v in s.hsl_adjustments.items()},
            "color_pop_enabled": s.color_pop_enabled,
            "color_pop_color": s.color_pop_color,
            "color_pop_tolerance": s.color_pop_tolerance,
            "free_angle": s.free_angle,
            "free_angle_mode": s.free_angle_mode,
            "frame_enabled": s.frame_enabled,
            "frame_backdrop": s.frame_backdrop,
            "frame_preset": s.frame_preset,
            "frame_padding": s.frame_padding,
            "frame_radius": s.frame_radius,
            "frame_shadow": s.frame_shadow,
            "frame_border": s.frame_border,
            "frame_aspect": s.frame_aspect,
        }

    def undo(self) -> bool:
        if self._idx > 0:
            self._idx -= 1
            return True
        return False

    def redo(self) -> bool:
        if self._idx < len(self._history) - 1:
            self._idx += 1
            return True
        return False

    def rendered_to_base_pt(self, rx: int, ry: int) -> tuple[int, int]:
        ox, oy = self.content_offset
        w, h = self.active_base_image.size
        bx = max(0, min(w - 1, rx - ox))
        by = max(0, min(h - 1, ry - oy))
        return bx, by

    def hit_test(self, rendered_x: int, rendered_y: int) -> int | None:
        ox, oy = self.content_offset
        bx, by = rendered_x - ox, rendered_y - oy
        for idx in range(len(self.items) - 1, -1, -1):
            it = self.items[idx]
            if not it.visible or it.locked:
                continue
            if it.hit_test(bx, by):
                return idx
        return None

    def _draw_single_vector_item(self, canvas: Image.Image, item: AnnotationItem) -> Image.Image:
        rgb = hex_to_rgb(item.color)
        if item.kind == "image_stamp" and item.stamp_bytes:
            return draw_image_stamp_pil(canvas, item.bounds(), item.stamp_bytes)
        if item.kind == "deco_stamp" and item.deco_kind:
            oc = hex_to_rgb(item.outline_color) if item.outline_color else (255, 92, 168)
            return draw_deco_stamp_pil(
                canvas,
                item.bounds(),
                item.deco_kind,
                rgb,
                outline_color=oc,
                outline_width=item.outline_width,
            )
        if item.kind == "pen":
            sts = item.all_strokes()
            if sts:
                oc = hex_to_rgb(item.outline_color) if item.outline_color else None
                return draw_freehand_pil(
                    canvas,
                    sts[0],
                    rgb,
                    item.width,
                    translucent=False,
                    outline_color=oc,
                    outline_width=item.outline_width,
                    pen_style=item.pen_style,
                    strokes=sts,
                    taper=item.pen_taper,
                )
        if item.kind == "arrow":
            return draw_arrow_pil(
                canvas,
                (item.x0, item.y0),
                (item.x1, item.y1),
                rgb,
                width=item.width,
                arrow_style=item.arrow_style,
                line_style=item.line_style,
            )
        if item.kind == "rect":
            b = item.bounds()
            if item.line_style == "dashed":
                return draw_dashed_rect_pil(canvas, b, rgb, width=item.width)
            draw = ImageDraw.Draw(canvas)
            draw.rectangle((b.x, b.y, b.right, b.bottom), outline=rgb, width=item.width)
            return canvas
        if item.kind == "ellipse":
            b = item.bounds()
            if item.line_style == "dashed":
                return draw_dashed_ellipse_pil(canvas, b, rgb, width=item.width)
            draw = ImageDraw.Draw(canvas)
            draw.ellipse((b.x, b.y, b.right, b.bottom), outline=rgb, width=item.width)
            return canvas
        if item.kind == "callout":
            return draw_callout_pil(
                canvas,
                item.bounds(),
                item.text,
                rgb,
                width=item.width,
                font_size=item.font_size,
                bold=item.bold,
                tail_dir=item.tail_dir,
            )
        if item.kind == "rect_text":
            b = item.bounds()
            draw = ImageDraw.Draw(canvas)
            draw.rectangle((b.x, b.y, b.right, b.bottom), outline=rgb, width=item.width)
            if item.text.strip():
                oc = hex_to_rgb(item.outline_color) if item.outline_color else None
                ow = item.outline_width if (item.outline_color or item.double_outline) else None
                return draw_plain_text_pil(
                    canvas,
                    (b.x, max(2, b.y - item.font_size - 8)),
                    item.text.strip(),
                    rgb,
                    font_size=item.font_size,
                    bold=item.bold,
                    outline=item.outline,
                    outline_color=oc,
                    outline_width=ow,
                    font_path=item.font_path,
                    double_outline=item.double_outline,
                )
            return canvas
        if item.kind == "text" and item.text.strip():
            oc = hex_to_rgb(item.outline_color) if item.outline_color else None
            ow = item.outline_width if (item.outline_color or item.double_outline) else None
            return draw_plain_text_pil(
                canvas,
                (item.x0, item.y0),
                item.text.strip(),
                rgb,
                font_size=item.font_size,
                bold=item.bold,
                outline=item.outline,
                outline_color=oc,
                outline_width=ow,
                font_path=item.font_path,
                double_outline=item.double_outline,
            )
        return canvas

    def _apply_vector_item_layer(self, out: Image.Image, item: AnnotationItem) -> Image.Image:
        needs_layer = item.shadow or item.opacity < 0.995
        if not needs_layer:
            return self._draw_single_vector_item(out, item)
        layer = Image.new("RGBA", out.size, (0, 0, 0, 0))
        layer = self._draw_single_vector_item(layer, item)
        if item.opacity < 0.995:
            alpha = layer.getchannel("A")
            op = max(0.15, min(1.0, float(item.opacity)))
            layer.putalpha(alpha.point(lambda a: int(round(a * op))))
        has_alpha = out.mode == "RGBA"
        base_rgba = out.convert("RGBA")
        if item.shadow:
            sh_a = layer.getchannel("A").filter(ImageFilter.GaussianBlur(radius=3.5))
            sh_a = sh_a.point(lambda a: int(round(a * 0.48)))
            sh_layer = Image.new("RGBA", out.size, (0, 0, 0, 0))
            sh_layer.putalpha(sh_a)
            base_rgba.alpha_composite(sh_layer, (3, 4))
        base_rgba.alpha_composite(layer)
        return base_rgba if has_alpha else base_rgba.convert("RGB")

    def _apply_post_fx(self, out: Image.Image) -> Image.Image:
        # 5. Watermark (#19 position / opacity / size, #20 custom PNG logo)
        if self.state.watermark_enabled:
            if self.state.watermark_logo_bytes:
                out = draw_logo_watermark_pil(
                    out,
                    self.state.watermark_logo_bytes,
                    position=self.state.watermark_pos,
                    opacity=self.state.watermark_opacity,
                )
            elif self.state.watermark_text.strip():
                out = draw_watermark_pil(
                    out,
                    self.state.watermark_text,
                    position=self.state.watermark_pos,
                    opacity=self.state.watermark_opacity,
                    font_size=self.state.watermark_size,
                )

        # 6. Non-destructive gradient / blur frame + rounded corners + drop shadow
        if self.frame_enabled:
            out = apply_beautify_frame(
                out,
                preset_name=self.frame_preset,
                padding=int(self._effective("frame_padding")),
                corner_radius=int(self._effective("frame_radius")),
                shadow_blur=int(self._effective("frame_shadow")),
                custom_colors=self.state.frame_custom_colors,
                backdrop_mode=str(self._effective("frame_backdrop")),
                inner_border=bool(self._effective("frame_border")),
                aspect_fit=str(self._effective("frame_aspect")),
            )
        return out

    def render_pre_postfx(self, exclude_index: int | None = None) -> Image.Image:
        """Render base + all annotations (optionally skipping one item) before watermark/frame."""
        out = self.enhanced_base_image.copy()
        visible_items = [
            it for idx, it in enumerate(self.items)
            if it.visible and idx != exclude_index
        ]

        # 1. Privacy redactions (rectangles & freehand mosaic/blur/black brush)
        for item in visible_items:
            if item.kind in ("mosaic", "blur", "black"):
                out = apply_redaction(out, item.bounds(), mode=item.kind, intensity=item.intensity)
            elif item.kind == "mosaic_brush":
                for st in item.all_strokes():
                    if len(st) >= 2:
                        out = draw_mosaic_brush_pil(out, st, item.width, item.intensity, mode=item.brush_mode)

        # 1.5 Portrait-style selective focus blur (#7)
        focus_items = [item for item in visible_items if item.kind == "focus_blur"]
        if focus_items:
            avg_rad = int(round(sum(i.intensity for i in focus_items) / len(focus_items)))
            out = apply_focus_blur_pil(out, [i.bounds() for i in focus_items], radius=avg_rad)

        # 2. Spotlights combined
        spotlights = [item.bounds() for item in visible_items if item.kind == "spotlight"]
        if spotlights:
            out = apply_spotlight(out, spotlights)

        # 3. Freehand highlighters (behind crisp lines/text)
        for item in visible_items:
            if item.kind == "highlighter":
                sts = item.all_strokes()
                if sts:
                    out = draw_freehand_pil(out, sts[0], hex_to_rgb(item.color), item.width, translucent=True, strokes=sts)

        # 4. Vector drawings & image stamps (with optional opacity #5 and drop shadow #6)
        vector_kinds = ("image_stamp", "deco_stamp", "pen", "arrow", "rect", "ellipse", "callout", "rect_text", "text")
        for item in visible_items:
            if item.kind not in vector_kinds:
                continue
            out = self._apply_vector_item_layer(out, item)
        return out

    def composite_pen_item(self, cached_pre_postfx: Image.Image, item: AnnotationItem) -> Image.Image:
        """Fast incremental render: composite one active pen item onto cached base + post-fx."""
        out = self._apply_vector_item_layer(cached_pre_postfx, item)
        return self._apply_post_fx(out)

    def render(self) -> Image.Image:
        out = self.render_pre_postfx(exclude_index=None)
        return self._apply_post_fx(out)
