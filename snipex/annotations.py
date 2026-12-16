from __future__ import annotations

import copy
import math
import uuid
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw, ImageFont

from .image_effects import (
    apply_beautify_frame,
    apply_image_enhance,
    apply_spotlight,
    compute_beautify_layout,
)
from .privacy_redact import apply_redaction
from .win32_utils import Rect

MAX_UNDO_HISTORY = 25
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


@dataclass
class AnnotationItem:
    # kind: "arrow"|"rect"|"rect_text"|"text"|"mosaic"|"blur"|"black"|"spotlight"|"pen"|"highlighter"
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
    intensity: int = 12  # block_size for mosaic / radius for blur
    brush_mode: str = "mosaic"  # "mosaic" | "blur" | "black" (for mosaic_brush)
    tail_dir: str = "bl"  # "bl" | "br" | "tl" | "tr" (for callout)
    points: list[tuple[int, int]] = field(default_factory=list)
    id: str = field(default_factory=lambda: uuid.uuid4().hex[:8])

    def bounds(self) -> Rect:
        if self.kind in ("pen", "highlighter", "mosaic_brush") and self.points:
            xs = [p[0] for p in self.points]
            ys = [p[1] for p in self.points]
            pad = max(6, self.width * (3 if self.kind == "mosaic_brush" else 1))
            return Rect(min(xs) - pad, min(ys) - pad, max(12, max(xs) - min(xs) + pad * 2), max(12, max(ys) - min(ys) + pad * 2))
        if self.kind == "text":
            font = load_pil_font(self.font_size, bold=self.bold)
            sample = self.text.strip() or "Text"
            bbox = _MEASURE_DRAW.multiline_textbbox((0, 0), sample, font=font)
            tw = max(12, int(bbox[2] - bbox[0])) + 6
            th = max(12, int(bbox[3] - bbox[1])) + 6
            return Rect(self.x0, self.y0, tw, th)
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

    def hit_test(self, px: int, py: int, tolerance: int = 8) -> bool:
        if self.kind in ("pen", "highlighter", "mosaic_brush") and len(self.points) >= 2:
            tol = max(tolerance, self.width * (3 if self.kind == "mosaic_brush" else 1) + 6)
            for i in range(len(self.points) - 1):
                p0, p1 = self.points[i], self.points[i + 1]
                if _point_to_segment_dist(px, py, p0[0], p0[1], p1[0], p1[1]) <= tol:
                    return True
            return False
        if self.kind == "arrow":
            return _point_to_segment_dist(px, py, self.x0, self.y0, self.x1, self.y1) <= max(tolerance, self.width + 6)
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


def _draw_arrow_pil(
    img: Image.Image,
    p0: tuple[int, int],
    p1: tuple[int, int],
    color: tuple[int, int, int],
    width: int = 4,
) -> Image.Image:
    out = img.copy()
    draw = ImageDraw.Draw(out)
    draw.line([p0, p1], fill=color, width=width)
    angle = math.atan2(p1[1] - p0[1], p1[0] - p0[0])
    head_len = max(14, width * 4)
    a1 = angle + math.radians(152)
    a2 = angle - math.radians(152)
    pt_a = (int(p1[0] + head_len * math.cos(a1)), int(p1[1] + head_len * math.sin(a1)))
    pt_b = (int(p1[0] + head_len * math.cos(a2)), int(p1[1] + head_len * math.sin(a2)))
    draw.polygon([p1, pt_a, pt_b], fill=color)
    return out


def _draw_plain_text_pil(
    img: Image.Image,
    pos: tuple[int, int],
    text: str,
    color: tuple[int, int, int],
    font_size: int = 20,
    bold: bool = True,
    outline: bool = True,
) -> Image.Image:
    out = img.copy()
    draw = ImageDraw.Draw(out)
    font = load_pil_font(font_size, bold=bold)
    bbox = draw.multiline_textbbox((0, 0), text, font=font)
    tw = bbox[2] - bbox[0]
    th = bbox[3] - bbox[1]
    x = max(2, min(max(2, out.width - tw - 2), pos[0]))
    y = max(2, min(max(2, out.height - th - 2), pos[1]))
    if outline:
        luma = 0.299 * color[0] + 0.587 * color[1] + 0.114 * color[2]
        stroke_fill = (15, 20, 30) if luma >= 120 else (255, 255, 255)
        draw.multiline_text(
            (x - bbox[0], y - bbox[1]),
            text,
            font=font,
            fill=color,
            stroke_width=max(1, min(3, font_size // 10)),
            stroke_fill=stroke_fill,
        )
    else:
        draw.multiline_text((x - bbox[0], y - bbox[1]), text, font=font, fill=color)
    return out


def _draw_freehand_pil(
    img: Image.Image,
    points: list[tuple[int, int]],
    color: tuple[int, int, int],
    width: int,
    translucent: bool = False,
) -> Image.Image:
    if len(points) < 2:
        return img
    if translucent:
        base = img.convert("RGBA")
        overlay = Image.new("RGBA", base.size, (0, 0, 0, 0))
        draw = ImageDraw.Draw(overlay)
        w = max(10, width * 3)
        draw.line(points, fill=(*color, 95), width=w, joint="curve")
        r = w // 2
        for px, py in (points[0], points[-1]):
            draw.ellipse((px - r, py - r, px + r, py + r), fill=(*color, 95))
        return Image.alpha_composite(base, overlay).convert("RGB")
    out = img.copy()
    draw = ImageDraw.Draw(out)
    draw.line(points, fill=color, width=max(1, width), joint="curve")
    r = max(1, width // 2)
    for px, py in (points[0], points[-1]):
        draw.ellipse((px - r, py - r, px + r, py + r), fill=color)
    return out


def _draw_callout_pil(
    img: Image.Image,
    rect: Rect,
    text: str,
    border_rgb: tuple[int, int, int],
    width: int = 3,
    font_size: int = 18,
    bold: bool = True,
    tail_dir: str = "bl",
) -> Image.Image:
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
    draw.rounded_rectangle((bx0, body_t, bx1, body_b), radius=rad, fill=fill_col, outline=outline_col, width=max(2, width))

    if is_right:
        tx = bx1 - max(28, min(rect.w - 14, int(rect.w * 0.25) + 14))
    else:
        tx = bx0 + max(14, min(rect.w - 28, int(rect.w * 0.25)))

    if is_top:
        tip_x = tx + 16 if is_right else tx - 2
        tail_pts = [(tx, body_t + 1), (tx + 14, body_t + 1), (tip_x, by0)]
    else:
        tip_x = tx + 16 if is_right else tx - 2
        tail_pts = [(tx, body_b - 1), (tx + 14, body_b - 1), (tip_x, by1)]
    draw.polygon(tail_pts, fill=fill_col)
    draw.line([tail_pts[0], tail_pts[2], tail_pts[1]], fill=outline_col, width=max(2, width))

    if text.strip():
        font = load_pil_font(font_size, bold=bold)
        draw.multiline_text((bx0 + 10, body_t + 8), text.strip(), fill=(248, 250, 252, 255), font=font, spacing=3)

    return Image.alpha_composite(base, overlay).convert("RGB")


def _draw_mosaic_brush_pil(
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


def _draw_watermark_pil(img: Image.Image, text: str) -> Image.Image:
    clean = (text or "").strip()
    if not clean:
        return img
    base = img.convert("RGBA")
    overlay = Image.new("RGBA", base.size, (0, 0, 0, 0))
    draw = ImageDraw.Draw(overlay)
    fsize = max(14, min(28, int(min(base.width, base.height) * 0.04)))
    font = load_pil_font(fsize, bold=True)
    bbox = draw.textbbox((0, 0), clean, font=font)
    tw = bbox[2] - bbox[0]
    th = bbox[3] - bbox[1]
    margin = 16
    x = max(margin, base.width - tw - margin)
    y = max(margin, base.height - th - margin)
    draw.text((x + 1, y + 1), clean, font=font, fill=(0, 0, 0, 120))
    draw.text((x, y), clean, font=font, fill=(255, 255, 255, 165))
    return Image.alpha_composite(base, overlay).convert("RGB")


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


class AnnotationDocument:
    """Non-destructive vector annotation + crop + transform + watermark + frame document."""

    def __init__(self, base_image: Image.Image, max_history: int = MAX_UNDO_HISTORY) -> None:
        self.base_image: Image.Image = base_image.convert("RGB")
        self.max_history: int = max(2, int(max_history))
        self.frame_padding: int = 48
        self._preview_overrides: dict[str, object] = {}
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
    def watermark_enabled(self) -> bool:
        return self.state.watermark_enabled

    @property
    def watermark_text(self) -> str:
        return self.state.watermark_text

    @property
    def crop_box(self) -> Rect:
        if self.state.crop_box is not None:
            return self.state.crop_box
        return Rect(0, 0, self.base_image.width, self.base_image.height)

    @property
    def active_base_image(self) -> Image.Image:
        cb = self.state.crop_box
        img = self.base_image if cb is None else self.base_image.crop((cb.x, cb.y, cb.right, cb.bottom))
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
            # Sample corner pixel as subtle matching canvas fill
            bg_rgb = img.getpixel((0, 0))
            expanded = Image.new("RGB", (img.width + cpad * 2, img.height + cpad * 2), bg_rgb)
            expanded.paste(img, (cpad, cpad))
            img = expanded
        return img

    @property
    def enhanced_base_image(self) -> Image.Image:
        """Return active_base_image with current non-destructive quality enhancements applied (#31)."""
        return apply_image_enhance(
            self.active_base_image,
            auto_enhance=bool(self._effective("auto_enhance")),
            brightness=float(self._effective("brightness")),
            contrast=float(self._effective("contrast")),
            saturation=float(self._effective("saturation")),
            sharpness=float(self._effective("sharpness")),
        )

    @property
    def history_index(self) -> int:
        return self._idx

    @property
    def history_length(self) -> int:
        return len(self._history)

    @property
    def frame_custom_colors(self) -> tuple[tuple[int, int, int], tuple[int, int, int]] | None:
        return self.state.frame_custom_colors

    @property
    def is_modified(self) -> bool:
        s = self.state
        enhanced = (
            s.auto_enhance
            or abs(s.brightness - 1.0) >= 1e-3
            or abs(s.contrast - 1.0) >= 1e-3
            or abs(s.saturation - 1.0) >= 1e-3
            or abs(s.sharpness - 1.0) >= 1e-3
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

    def _push_state(self, new_state: _DocState) -> None:
        self._history = self._history[: self._idx + 1]
        self._history.append(new_state)
        if len(self._history) > self.max_history:
            overflow = len(self._history) - self.max_history
            self._history = self._history[overflow:]
        self._idx = len(self._history) - 1

    def _clone_state(self) -> _DocState:
        return copy.deepcopy(self.state)

    def add_item(self, item: AnnotationItem) -> int:
        nxt = self._clone_state()
        nxt.items.append(item)
        self._push_state(nxt)
        return len(nxt.items) - 1

    def add_items(self, new_items: list[AnnotationItem]) -> None:
        if not new_items:
            return
        nxt = self._clone_state()
        nxt.items.extend(new_items)
        self._push_state(nxt)

    def move_item(self, index: int, dx: int, dy: int) -> None:
        if (dx == 0 and dy == 0) or not (0 <= index < len(self.items)):
            return
        nxt = self._clone_state()
        nxt.items[index].translate(dx, dy)
        self._push_state(nxt)

    def resize_item(self, index: int, x0: int, y0: int, x1: int, y1: int) -> None:
        if not (0 <= index < len(self.items)):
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
    ) -> bool:
        if not (0 <= index < len(self.items)):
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
        if changed:
            self._push_state(nxt)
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

    def set_watermark(self, enabled: bool, text: str | None = None) -> None:
        target_text = self.state.watermark_text if text is None else text
        if self.state.watermark_enabled == enabled and self.state.watermark_text == target_text:
            return
        nxt = self._clone_state()
        nxt.watermark_enabled = enabled
        nxt.watermark_text = target_text
        self._push_state(nxt)

    def crop(self, rel_rect: Rect) -> bool:
        """Non-destructively crop active canvas to `rel_rect`, accounting for canvas_pad (#29)."""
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

    def set_frame(
        self,
        enabled: bool,
        preset: str | None = None,
        custom_colors: tuple[tuple[int, int, int], tuple[int, int, int]] | None = None,
    ) -> None:
        self.clear_preview_overrides()
        target_preset = preset or self.frame_preset
        use_custom = custom_colors if preset == "Custom" else (self.state.frame_custom_colors if target_preset == "Custom" else None)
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

    def apply_style_preset(self, preset: dict) -> None:
        """Apply both image enhancement and frame settings in a single Undo step."""
        self.clear_preview_overrides()
        nxt = self._clone_state()
        nxt.auto_enhance = bool(preset.get("auto_enhance", False))
        nxt.brightness = float(preset.get("brightness", 1.0))
        nxt.contrast = float(preset.get("contrast", 1.0))
        nxt.saturation = float(preset.get("saturation", 1.0))
        nxt.sharpness = float(preset.get("sharpness", 1.0))
        nxt.frame_enabled = bool(preset.get("frame_enabled", False))
        nxt.frame_backdrop = str(preset.get("frame_backdrop", "gradient"))
        nxt.frame_preset = str(preset.get("frame_preset", "Lavender"))
        nxt.frame_padding = int(preset.get("frame_padding", 48))
        nxt.frame_radius = int(preset.get("frame_radius", 14))
        nxt.frame_shadow = int(preset.get("frame_shadow", 24))
        nxt.frame_border = bool(preset.get("frame_border", True))
        nxt.frame_aspect = str(preset.get("frame_aspect", "auto"))
        self._push_state(nxt)

    def export_style_preset(self, label: str) -> dict:
        s = self.state
        return {
            "label": label,
            "auto_enhance": s.auto_enhance,
            "brightness": s.brightness,
            "contrast": s.contrast,
            "saturation": s.saturation,
            "sharpness": s.sharpness,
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
            if self.items[idx].hit_test(bx, by):
                return idx
        return None

    def render(self) -> Image.Image:
        out = self.active_base_image.copy()

        # 0. Non-destructive image quality enhancement (only affects screenshot, not annotations)
        out = apply_image_enhance(
            out,
            auto_enhance=bool(self._effective("auto_enhance")),
            brightness=float(self._effective("brightness")),
            contrast=float(self._effective("contrast")),
            saturation=float(self._effective("saturation")),
            sharpness=float(self._effective("sharpness")),
        )

        # 1. Privacy redactions (rectangles & freehand mosaic/blur/black brush)
        for item in self.items:
            if item.kind in ("mosaic", "blur", "black"):
                out = apply_redaction(out, item.bounds(), mode=item.kind, intensity=item.intensity)
            elif item.kind == "mosaic_brush" and item.points:
                out = _draw_mosaic_brush_pil(out, item.points, item.width, item.intensity, mode=item.brush_mode)

        # 2. Spotlights combined
        spotlights = [item.bounds() for item in self.items if item.kind == "spotlight"]
        if spotlights:
            out = apply_spotlight(out, spotlights)

        # 3. Freehand highlighters (behind crisp lines/text)
        for item in self.items:
            if item.kind == "highlighter" and item.points:
                out = _draw_freehand_pil(out, item.points, hex_to_rgb(item.color), item.width, translucent=True)

        # 4. Vector drawings (rects, arrows, pens, text)
        for item in self.items:
            rgb = hex_to_rgb(item.color)
            if item.kind == "pen" and item.points:
                out = _draw_freehand_pil(out, item.points, rgb, item.width, translucent=False)
            elif item.kind == "arrow":
                out = _draw_arrow_pil(out, (item.x0, item.y0), (item.x1, item.y1), rgb, width=item.width)
            elif item.kind == "rect":
                b = item.bounds()
                draw = ImageDraw.Draw(out)
                draw.rectangle((b.x, b.y, b.right, b.bottom), outline=rgb, width=item.width)
            elif item.kind == "ellipse":
                b = item.bounds()
                draw = ImageDraw.Draw(out)
                draw.ellipse((b.x, b.y, b.right, b.bottom), outline=rgb, width=item.width)
            elif item.kind == "callout":
                out = _draw_callout_pil(
                    out,
                    item.bounds(),
                    item.text,
                    rgb,
                    width=item.width,
                    font_size=item.font_size,
                    bold=item.bold,
                    tail_dir=item.tail_dir,
                )
            elif item.kind == "rect_text":
                b = item.bounds()
                draw = ImageDraw.Draw(out)
                draw.rectangle((b.x, b.y, b.right, b.bottom), outline=rgb, width=item.width)
                if item.text.strip():
                    out = _draw_plain_text_pil(
                        out,
                        (b.x, max(2, b.y - item.font_size - 8)),
                        item.text.strip(),
                        rgb,
                        font_size=item.font_size,
                        bold=item.bold,
                        outline=item.outline,
                    )
            elif item.kind == "text" and item.text.strip():
                out = _draw_plain_text_pil(
                    out,
                    (item.x0, item.y0),
                    item.text.strip(),
                    rgb,
                    font_size=item.font_size,
                    bold=item.bold,
                    outline=item.outline,
                )

        # 5. Watermark
        if self.state.watermark_enabled and self.state.watermark_text.strip():
            out = _draw_watermark_pil(out, self.state.watermark_text)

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
