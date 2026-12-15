from __future__ import annotations

import copy
import math
import uuid
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw, ImageFont

from .image_effects import apply_beautify_frame, apply_spotlight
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
    kind: str  # "arrow" | "rect" | "rect_text" | "text" | "mosaic" | "blur" | "black" | "spotlight"
    x0: int
    y0: int
    x1: int
    y1: int
    color: str = "#FF3B30"
    width: int = 4
    text: str = ""
    font_size: int = 18
    bold: bool = True
    intensity: int = 12  # block_size for mosaic / radius for blur
    id: str = field(default_factory=lambda: uuid.uuid4().hex[:8])

    def bounds(self) -> Rect:
        if self.kind == "text":
            font = load_pil_font(self.font_size, bold=self.bold)
            sample = self.text.strip() or "Text"
            bbox = _MEASURE_DRAW.multiline_textbbox((0, 0), sample, font=font)
            tw = max(16, int(bbox[2] - bbox[0])) + 16
            th = max(16, int(bbox[3] - bbox[1])) + 10
            return Rect(self.x0, self.y0, tw, th)
        lx0, ly0 = min(self.x0, self.x1), min(self.y0, self.y1)
        lx1, ly1 = max(self.x0, self.x1), max(self.y0, self.y1)
        return Rect(lx0, ly0, max(6, lx1 - lx0), max(6, ly1 - ly0))

    def translate(self, dx: int, dy: int) -> None:
        self.x0 += dx
        self.y0 += dy
        self.x1 += dx
        self.y1 += dy

    def hit_test(self, px: int, py: int, tolerance: int = 8) -> bool:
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


def _draw_text_badge_pil(
    img: Image.Image,
    pos: tuple[int, int],
    text: str,
    color: tuple[int, int, int],
    font_size: int = 18,
    bold: bool = True,
) -> Image.Image:
    out = img.convert("RGBA")
    draw = ImageDraw.Draw(out)
    font = load_pil_font(font_size, bold=bold)
    bbox = draw.multiline_textbbox((0, 0), text, font=font)
    tw = bbox[2] - bbox[0]
    th = bbox[3] - bbox[1]
    pad_x, pad_y = 8, 5
    x = max(2, min(out.width - tw - pad_x * 2 - 2, pos[0]))
    y = max(2, min(out.height - th - pad_y * 2 - 2, pos[1]))
    draw.rounded_rectangle(
        (x, y, x + tw + pad_x * 2, y + th + pad_y * 2),
        radius=6,
        fill=(18, 20, 28, 215),
        outline=(*color, 255),
        width=2,
    )
    draw.multiline_text((x + pad_x, y + pad_y - bbox[1]), text, font=font, fill=(255, 255, 255, 255))
    return out.convert("RGB")


def detect_solid_margin_crop(img: Image.Image, tolerance: int = 12) -> Rect | None:
    """Detect uniform outer border color and return tight content Rect (or None if no margin)."""
    arr = np.asarray(img.convert("RGB"), dtype=np.int16)
    h, w, _ = arr.shape
    if w < 16 or h < 16:
        return None

    # Use median of 4 corners as border reference color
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


class AnnotationDocument:
    """Non-destructive vector annotation + crop + beautify frame document with bounded Undo/Redo."""

    def __init__(self, base_image: Image.Image, max_history: int = MAX_UNDO_HISTORY) -> None:
        self.base_image: Image.Image = base_image.convert("RGB")
        self.max_history: int = max(2, int(max_history))
        self.frame_padding: int = 48
        self._history: list[_DocState] = [
            _DocState(items=[], frame_enabled=False, frame_preset="Lavender", crop_box=None)
        ]
        self._idx: int = 0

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
    def crop_box(self) -> Rect:
        if self.state.crop_box is not None:
            return self.state.crop_box
        return Rect(0, 0, self.base_image.width, self.base_image.height)

    @property
    def active_base_image(self) -> Image.Image:
        cb = self.state.crop_box
        if cb is None:
            return self.base_image
        return self.base_image.crop((cb.x, cb.y, cb.right, cb.bottom))

    @property
    def history_index(self) -> int:
        return self._idx

    @property
    def history_length(self) -> int:
        return len(self._history)

    @property
    def is_modified(self) -> bool:
        return bool(self.items) or self.frame_enabled or self.state.crop_box is not None

    @property
    def content_offset(self) -> tuple[int, int]:
        if self.frame_enabled:
            return (self.frame_padding, self.frame_padding)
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

    def crop(self, rel_rect: Rect) -> bool:
        """Non-destructively crop active canvas to `rel_rect` (in current cropped coordinates)."""
        cur = self.crop_box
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

    def set_frame(self, enabled: bool, preset: str | None = None) -> None:
        target_preset = preset or self.frame_preset
        if self.frame_enabled == enabled and self.frame_preset == target_preset:
            return
        nxt = self._clone_state()
        nxt.frame_enabled = enabled
        nxt.frame_preset = target_preset
        self._push_state(nxt)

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
        cb = self.crop_box
        bx = max(0, min(cb.w - 1, rx - ox))
        by = max(0, min(cb.h - 1, ry - oy))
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

        # 1. Privacy redactions first (mosaic, blur, black)
        for item in self.items:
            if item.kind in ("mosaic", "blur", "black"):
                out = apply_redaction(out, item.bounds(), mode=item.kind, intensity=item.intensity)

        # 2. Spotlights combined
        spotlights = [item.bounds() for item in self.items if item.kind == "spotlight"]
        if spotlights:
            out = apply_spotlight(out, spotlights)

        # 3. Vector drawings (rects, arrows, text badges)
        for item in self.items:
            rgb = hex_to_rgb(item.color)
            if item.kind == "arrow":
                out = _draw_arrow_pil(out, (item.x0, item.y0), (item.x1, item.y1), rgb, width=item.width)
            elif item.kind == "rect":
                b = item.bounds()
                draw = ImageDraw.Draw(out)
                draw.rectangle((b.x, b.y, b.right, b.bottom), outline=rgb, width=item.width)
            elif item.kind == "rect_text":
                b = item.bounds()
                draw = ImageDraw.Draw(out)
                draw.rectangle((b.x, b.y, b.right, b.bottom), outline=rgb, width=item.width)
                if item.text.strip():
                    out = _draw_text_badge_pil(
                        out,
                        (b.x, max(2, b.y - item.font_size - 16)),
                        item.text.strip(),
                        rgb,
                        font_size=item.font_size,
                        bold=item.bold,
                    )
            elif item.kind == "text" and item.text.strip():
                out = _draw_text_badge_pil(
                    out,
                    (item.x0, item.y0),
                    item.text.strip(),
                    rgb,
                    font_size=item.font_size,
                    bold=item.bold,
                )

        # 4. Non-destructive gradient frame + rounded corners + drop shadow
        if self.frame_enabled:
            out = apply_beautify_frame(
                out,
                preset_name=self.frame_preset,
                padding=self.frame_padding,
            )

        return out
