from __future__ import annotations

import cv2
import numpy as np
from PIL import Image


def _build_soft_stroke_mask(
    width: int,
    height: int,
    points: list[tuple[int, int]],
    radius: int,
    hardness: float = 0.45,
) -> np.ndarray:
    """Rasterize a smooth feathered brush stroke mask in [0.0, 1.0] (float32 HxW)."""
    mask = np.zeros((height, width), dtype=np.uint8)
    r = max(2, int(radius))
    if not points:
        return mask.astype(np.float32)

    if len(points) == 1:
        cv2.circle(mask, (int(points[0][0]), int(points[0][1])), r, 255, -1, lineType=cv2.LINE_AA)
    else:
        for i in range(len(points) - 1):
            p0 = (int(points[i][0]), int(points[i][1]))
            p1 = (int(points[i + 1][0]), int(points[i + 1][1]))
            cv2.line(mask, p0, p1, 255, thickness=r * 2, lineType=cv2.LINE_AA)

    feather = max(1.5, r * (1.0 - max(0.0, min(0.95, float(hardness)))) * 0.85)
    soft = cv2.GaussianBlur(mask.astype(np.float32) / 255.0, (0, 0), sigmaX=feather, sigmaY=feather)
    return np.clip(soft, 0.0, 1.0)


def apply_clone_stroke(
    img: Image.Image,
    points: list[tuple[int, int]],
    src_point: tuple[int, int],
    *,
    radius: int = 24,
    strength: float = 0.95,
) -> Image.Image:
    """Clone pixels from `src_point` offset along `points` with soft feathered blending (#7)."""
    if not points:
        return img.copy()

    has_alpha = img.mode == "RGBA"
    alpha_band = img.getchannel("A") if has_alpha else None
    arr = np.asarray(img.convert("RGB"), dtype=np.float32)
    h, w = arr.shape[:2]

    dx = int(src_point[0]) - int(points[0][0])
    dy = int(src_point[1]) - int(points[0][1])

    # Shift source image by (-dx, -dy) so dst(x, y) samples src(x + dx, y + dy)
    m_mat = np.array([[1.0, 0.0, float(-dx)], [0.0, 1.0, float(-dy)]], dtype=np.float32)
    shifted = cv2.warpAffine(arr, m_mat, (w, h), flags=cv2.INTER_LINEAR, borderMode=cv2.BORDER_REPLICATE)

    mask = _build_soft_stroke_mask(w, h, points, radius=radius, hardness=0.45) * max(0.05, min(1.0, float(strength)))
    blended = arr * (1.0 - mask[..., None]) + shifted * mask[..., None]
    out = Image.fromarray(np.clip(blended, 0, 255).astype(np.uint8), mode="RGB")
    if has_alpha and alpha_band is not None:
        out = out.convert("RGBA")
        out.putalpha(alpha_band)
    return out


def apply_local_brush_stroke(
    img: Image.Image,
    points: list[tuple[int, int]],
    mode: str,
    *,
    radius: int = 24,
    strength: float = 0.55,
) -> Image.Image:
    """Apply local dodge/burn/sponge/blur/sharpen along a feathered brush stroke (#8, #9)."""
    if not points:
        return img.copy()

    has_alpha = img.mode == "RGBA"
    alpha_band = img.getchannel("A") if has_alpha else None
    arr = np.asarray(img.convert("RGB"), dtype=np.float32) / 255.0
    h, w = arr.shape[:2]

    st = max(0.05, min(1.0, float(strength)))
    mask = _build_soft_stroke_mask(w, h, points, radius=radius, hardness=0.35) * st

    if mode == "dodge":
        # Lift exposure/midtones gently like photographic dodge
        target = np.clip(arr + (0.28 + 0.35 * arr) * 0.55, 0.0, 1.0)
    elif mode == "burn":
        # Deepen exposure/midtones like photographic burn
        target = np.clip(arr * (1.0 - 0.42 * (1.0 - 0.35 * arr)), 0.0, 1.0)
    elif mode == "sponge_up":
        gray = (0.299 * arr[..., 0] + 0.587 * arr[..., 1] + 0.114 * arr[..., 2])[..., None]
        target = np.clip(gray + (arr - gray) * 1.75, 0.0, 1.0)
    elif mode == "sponge_down":
        gray = (0.299 * arr[..., 0] + 0.587 * arr[..., 1] + 0.114 * arr[..., 2])[..., None]
        target = np.clip(gray + (arr - gray) * 0.25, 0.0, 1.0)
    elif mode == "local_blur":
        sigma = max(2.0, radius * 0.35)
        target = cv2.GaussianBlur(arr, (0, 0), sigmaX=sigma, sigmaY=sigma)
    elif mode == "local_sharpen":
        blurred = cv2.GaussianBlur(arr, (0, 0), sigmaX=2.2, sigmaY=2.2)
        target = np.clip(arr + (arr - blurred) * 1.45, 0.0, 1.0)
    else:
        return img.copy()

    blended = arr * (1.0 - mask[..., None]) + target * mask[..., None]
    out = Image.fromarray((np.clip(blended, 0.0, 1.0) * 255.0).astype(np.uint8), mode="RGB")
    if has_alpha and alpha_band is not None:
        out = out.convert("RGBA")
        out.putalpha(alpha_band)
    return out
