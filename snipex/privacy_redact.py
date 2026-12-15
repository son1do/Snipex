from __future__ import annotations

import re
from dataclasses import dataclass

from PIL import Image, ImageDraw, ImageFilter

from .ocr_engine import OcrResult
from .win32_utils import Rect


@dataclass(frozen=True)
class SensitiveMatch:
    category: str
    text: str
    rect: Rect


EMAIL_RE = re.compile(r"[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}")
IPV4_RE = re.compile(
    r"\b(?:(?:25[0-5]|2[0-4]\d|1?\d?\d)\.){3}(?:25[0-5]|2[0-4]\d|1?\d?\d)\b"
)
API_KEY_RE = re.compile(
    r"(?:"
    r"sk-[A-Za-z0-9_\-]{16,}"
    r"|AIza[0-9A-Za-z_\-]{25,}"
    r"|gh[pousr]_[A-Za-z0-9]{20,}"
    r"|xox[baprs]-[0-9A-Za-z\-]{16,}"
    r"|AKIA[0-9A-Z]{16}"
    r"|eyJ[A-Za-z0-9_\-]{10,}\.[A-Za-z0-9_\-]{10,}\.[A-Za-z0-9_\-]{10,}"
    r"|(?:api[_\-]?key|secret[_\-]?key|access[_\-]?token)\s*[:=]\s*['\"]?[A-Za-z0-9_\-\.]{12,}['\"]?"
    r")",
    re.IGNORECASE,
)
PHONE_RE = re.compile(r"\b(?:\+?\d{1,3}[\-\s]?)?(?:0\d{1,4}[\-\s]?\d{1,4}[\-\s]?\d{3,4})\b")


def apply_mosaic(img: Image.Image, rect: Rect, block_size: int = 12) -> Image.Image:
    """Apply pixelation mosaic to `rect` on a copy of `img`."""
    out = img.copy()
    x0 = max(0, rect.x)
    y0 = max(0, rect.y)
    x1 = min(out.width, rect.right)
    y1 = min(out.height, rect.bottom)
    w, h = x1 - x0, y1 - y0
    if w <= 1 or h <= 1:
        return out

    region = out.crop((x0, y0, x1, y1))
    bs = max(4, int(block_size))
    small_w = max(1, w // bs)
    small_h = max(1, h // bs)
    mosaic = region.resize((small_w, small_h), Image.Resampling.BILINEAR).resize(
        (w, h), Image.Resampling.NEAREST
    )
    out.paste(mosaic, (x0, y0))
    return out


def apply_blur(img: Image.Image, rect: Rect, radius: int = 14) -> Image.Image:
    """Apply Gaussian blur to `rect` on a copy of `img`."""
    out = img.copy()
    x0 = max(0, rect.x)
    y0 = max(0, rect.y)
    x1 = min(out.width, rect.right)
    y1 = min(out.height, rect.bottom)
    if x1 - x0 <= 1 or y1 - y0 <= 1:
        return out

    region = out.crop((x0, y0, x1, y1)).filter(ImageFilter.GaussianBlur(radius=max(2, radius)))
    out.paste(region, (x0, y0))
    return out


def apply_blackout(img: Image.Image, rect: Rect, color: tuple[int, int, int] = (15, 15, 18)) -> Image.Image:
    """Apply solid blackout fill to `rect` on a copy of `img`."""
    out = img.copy()
    x0 = max(0, rect.x)
    y0 = max(0, rect.y)
    x1 = min(out.width, rect.right)
    y1 = min(out.height, rect.bottom)
    if x1 - x0 <= 1 or y1 - y0 <= 1:
        return out

    draw = ImageDraw.Draw(out)
    draw.rectangle((x0, y0, x1, y1), fill=color)
    return out


def apply_redaction(img: Image.Image, rect: Rect, mode: str = "mosaic", intensity: int = 12) -> Image.Image:
    if mode == "blur":
        return apply_blur(img, rect, radius=max(2, int(intensity)))
    if mode == "black":
        return apply_blackout(img, rect)
    return apply_mosaic(img, rect, block_size=max(4, int(intensity)))


def detect_sensitive_boxes(
    ocr_result: OcrResult,
    patterns: dict[str, bool] | None = None,
    ng_words: list[str] | None = None,
    padding: int = 4,
) -> list[SensitiveMatch]:
    """Find bounding boxes of emails, IPs, API keys, phone numbers, and custom NG words."""
    cfg = patterns or {
        "email": True,
        "ip": True,
        "api_key": True,
        "phone": False,
        "ng_words": True,
    }
    words_list = [w.strip() for w in (ng_words or []) if w.strip()]

    regexes: list[tuple[str, re.Pattern[str]]] = []
    if cfg.get("email", True):
        regexes.append(("email", EMAIL_RE))
    if cfg.get("ip", True):
        regexes.append(("ip", IPV4_RE))
    if cfg.get("api_key", True):
        regexes.append(("api_key", API_KEY_RE))
    if cfg.get("phone", False):
        regexes.append(("phone", PHONE_RE))
    if cfg.get("ng_words", True) and words_list:
        escaped = "|".join(re.escape(w) for w in words_list)
        regexes.append(("ng_word", re.compile(escaped, re.IGNORECASE)))

    matches: list[SensitiveMatch] = []
    for line in ocr_result.lines:
        if not line.text:
            continue

        # Map character indices of line.text to word boxes
        word_spans: list[tuple[int, int, int]] = []  # (start_char, end_char, word_idx)
        cursor = 0
        for idx, w in enumerate(line.words):
            pos = line.text.find(w.text, cursor)
            if pos == -1:
                pos = cursor
            end = pos + len(w.text)
            word_spans.append((pos, end, idx))
            cursor = end

        for cat, rx in regexes:
            for m in rx.finditer(line.text):
                ms, me = m.span()
                hit_words = [
                    line.words[widx]
                    for (ws, we, widx) in word_spans
                    if not (we <= ms or ws >= me)
                ]
                if hit_words:
                    x0 = min(w.x for w in hit_words) - padding
                    y0 = min(w.y for w in hit_words) - padding
                    x1 = max(w.x + w.w for w in hit_words) + padding
                    y1 = max(w.y + w.h for w in hit_words) + padding
                else:
                    x0 = line.x - padding
                    y0 = line.y - padding
                    x1 = line.x + line.w + padding
                    y1 = line.y + line.h + padding

                matches.append(
                    SensitiveMatch(
                        category=cat,
                        text=m.group(0),
                        rect=Rect(max(0, x0), max(0, y0), max(4, x1 - x0), max(4, y1 - y0)),
                    )
                )

    return matches
