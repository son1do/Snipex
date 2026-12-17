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


def detect_face_boxes(img: Image.Image, padding_ratio: float = 0.12) -> list[Rect]:
    """Detect frontal faces offline (OpenCV Haar Cascade when available, else YCbCr skin-cluster fallback)."""
    import cv2
    import numpy as np

    rgb = np.asarray(img.convert("RGB"))
    h_img, w_img = rgb.shape[:2]
    if w_img < 24 or h_img < 24:
        return []

    raw_boxes: list[tuple[int, int, int, int]] = []

    # Path 1: OpenCV 4.x Haar Cascade (when available)
    cascade_cls = getattr(cv2, "CascadeClassifier", None)
    data_mod = getattr(cv2, "data", None)
    if cascade_cls is not None and data_mod is not None:
        cascade_path = str(getattr(data_mod, "haarcascades", "")) + "haarcascade_frontalface_default.xml"
        try:
            cascade = cascade_cls(cascade_path)
            if not cascade.empty():
                gray = cv2.cvtColor(rgb, cv2.COLOR_RGB2GRAY)
                min_dim = max(24, min(w_img, h_img) // 24)
                faces = cascade.detectMultiScale(
                    gray, scaleFactor=1.1, minNeighbors=5, minSize=(min_dim, min_dim)
                )
                raw_boxes = [(int(fx), int(fy), int(fw), int(fh)) for (fx, fy, fw, fh) in faces]
        except Exception:
            raw_boxes = []

    # Path 2: Pure OpenCV + NumPy YCbCr skin-region + internal facial contrast heuristic (works on OpenCV 5.x+)
    if not raw_boxes and cascade_cls is None:
        ycrcb = cv2.cvtColor(rgb, cv2.COLOR_RGB2YCrCb)
        mask = cv2.inRange(ycrcb, np.array([45, 133, 77], dtype=np.uint8), np.array([245, 173, 127], dtype=np.uint8))
        kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (5, 5))
        mask = cv2.morphologyEx(mask, cv2.MORPH_OPEN, kernel)
        mask = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, kernel)
        contours, _ = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
        gray = cv2.cvtColor(rgb, cv2.COLOR_RGB2GRAY)
        min_area = max(900, int(w_img * h_img * 0.0025))
        max_area = int(w_img * h_img * 0.45)
        for cnt in contours:
            area = cv2.contourArea(cnt)
            if area < min_area or area > max_area:
                continue
            fx, fy, fw, fh = cv2.boundingRect(cnt)
            aspect = fw / max(1.0, float(fh))
            if not (0.6 <= aspect <= 1.45):
                continue
            fill_ratio = area / max(1.0, float(fw * fh))
            if fill_ratio < 0.45:
                continue
            roi = gray[fy : fy + fh, fx : fx + fw]
            if float(np.std(roi)) < 14.0:
                continue
            raw_boxes.append((int(fx), int(fy), int(fw), int(fh)))

    results: list[Rect] = []
    for fx, fy, fw, fh in raw_boxes:
        px = int(round(fw * padding_ratio))
        py = int(round(fh * padding_ratio))
        x0 = max(0, fx - px)
        y0 = max(0, fy - py)
        x1 = min(w_img, fx + fw + px)
        y1 = min(h_img, fy + fh + py)
        if x1 > x0 and y1 > y0:
            results.append(Rect(x0, y0, x1 - x0, y1 - y0))
    return results
