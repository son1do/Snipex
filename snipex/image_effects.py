from __future__ import annotations

import numpy as np
from PIL import Image, ImageDraw, ImageFilter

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


def apply_beautify_frame(
    img: Image.Image,
    preset_name: str = "Lavender",
    padding: int = 48,
    corner_radius: int = 14,
    shadow_blur: int = 24,
    mac_titlebar: bool = True,
) -> Image.Image:
    """Wrap image with rounded corners, Mac-style window titlebar, drop shadow, and gradient background."""
    src = img.convert("RGBA")
    bar_h = 34 if mac_titlebar else 0
    win_w = src.width
    win_h = src.height + bar_h

    # Build window card (optional Mac titlebar + screenshot)
    card = Image.new("RGBA", (win_w, win_h), (30, 32, 38, 255))
    if mac_titlebar:
        draw = ImageDraw.Draw(card)
        draw.rectangle((0, 0, win_w, bar_h), fill=(36, 39, 46, 255))
        draw.line((0, bar_h - 1, win_w, bar_h - 1), fill=(58, 62, 72, 255), width=1)
        # Traffic lights (red, yellow, green)
        cy = bar_h // 2
        r = 6
        for idx, col in enumerate(((255, 95, 86, 255), (255, 189, 46, 255), (39, 201, 63, 255))):
            cx = 18 + idx * 20
            draw.ellipse((cx - r, cy - r, cx + r, cy + r), fill=col)

    card.paste(src, (0, bar_h))

    # Rounded corner mask
    radius = max(0, min(corner_radius, min(win_w, win_h) // 4))
    mask = Image.new("L", (win_w, win_h), 0)
    mdraw = ImageDraw.Draw(mask)
    mdraw.rounded_rectangle((0, 0, win_w - 1, win_h - 1), radius=radius, fill=255)
    card.putalpha(mask)

    # Gradient background canvas
    pad = max(16, int(padding))
    canvas_w = win_w + pad * 2
    canvas_h = win_h + pad * 2
    c1, c2 = GRADIENT_PRESETS.get(preset_name, GRADIENT_PRESETS["Lavender"])
    bg = _create_gradient(canvas_w, canvas_h, c1, c2).convert("RGBA")

    # Drop shadow layer
    shadow_layer = Image.new("RGBA", (canvas_w, canvas_h), (0, 0, 0, 0))
    shadow_offset_y = max(6, shadow_blur // 3)
    shadow_box = (pad, pad + shadow_offset_y, pad + win_w - 1, pad + shadow_offset_y + win_h - 1)
    sdraw = ImageDraw.Draw(shadow_layer)
    sdraw.rounded_rectangle(shadow_box, radius=radius, fill=(0, 0, 0, 150))
    shadow_layer = shadow_layer.filter(ImageFilter.GaussianBlur(radius=max(4, shadow_blur)))

    composed = Image.alpha_composite(bg, shadow_layer)
    composed.paste(card, (pad, pad), card)

    # Subtle 1px highlight border around card
    border_layer = Image.new("RGBA", (canvas_w, canvas_h), (0, 0, 0, 0))
    bdraw = ImageDraw.Draw(border_layer)
    bdraw.rounded_rectangle(
        (pad, pad, pad + win_w - 1, pad + win_h - 1),
        radius=radius,
        outline=(255, 255, 255, 55),
        width=1,
    )
    composed = Image.alpha_composite(composed, border_layer)
    return composed.convert("RGB")
