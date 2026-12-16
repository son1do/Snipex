from __future__ import annotations

import re
from dataclasses import dataclass

import cv2
import numpy as np
from PIL import Image

URL_RE = re.compile(r"^https?://\S+$", re.IGNORECASE)


@dataclass(frozen=True)
class QrResult:
    data: str
    is_url: bool


def _try_decode(detector: cv2.QRCodeDetector, bgr: np.ndarray) -> list[str]:
    found: list[str] = []
    try:
        ok, decoded_info, _points, _ = detector.detectAndDecodeMulti(bgr)
        if ok and decoded_info:
            for s in decoded_info:
                if s and s.strip():
                    found.append(s.strip())
    except Exception:
        pass

    if not found:
        try:
            data, _points, _ = detector.detectAndDecode(bgr)
            if data and data.strip():
                found.append(data.strip())
        except Exception:
            pass
    return found


def decode_qr_codes(img: Image.Image) -> list[QrResult]:
    """Decode one or more QR codes from a PIL Image with multi-scale preprocessing fallback."""
    rgb = np.asarray(img.convert("RGB"))
    bgr = cv2.cvtColor(rgb, cv2.COLOR_RGB2BGR)
    detector = cv2.QRCodeDetector()

    # 1. Original
    raw = _try_decode(detector, bgr)

    # 2. Upscale 2x for small QR codes
    if not raw and min(bgr.shape[0], bgr.shape[1]) < 900:
        up = cv2.resize(bgr, None, fx=2.0, fy=2.0, interpolation=cv2.INTER_CUBIC)
        raw = _try_decode(detector, up)

    # 3. Grayscale + Otsu threshold + padding border
    if not raw:
        gray = cv2.cvtColor(bgr, cv2.COLOR_BGR2GRAY)
        _, thresh = cv2.threshold(gray, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)
        padded = cv2.copyMakeBorder(thresh, 24, 24, 24, 24, cv2.BORDER_CONSTANT, value=255)
        raw = _try_decode(detector, cv2.cvtColor(padded, cv2.COLOR_GRAY2BGR))

    # 4. Inverted colors (white QR modules on dark background) + padding
    if not raw:
        inv = cv2.bitwise_not(bgr)
        inv_padded = cv2.copyMakeBorder(inv, 24, 24, 24, 24, cv2.BORDER_CONSTANT, value=(255, 255, 255))
        raw = _try_decode(detector, inv_padded)
        if not raw:
            inv_gray = cv2.cvtColor(inv_padded, cv2.COLOR_BGR2GRAY)
            _, inv_thresh = cv2.threshold(inv_gray, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)
            raw = _try_decode(detector, cv2.cvtColor(inv_thresh, cv2.COLOR_GRAY2BGR))

    seen: set[str] = set()
    results: list[QrResult] = []
    for text in raw:
        if text not in seen:
            seen.add(text)
            results.append(QrResult(data=text, is_url=bool(URL_RE.match(text))))
    return results
