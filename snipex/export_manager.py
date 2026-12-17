from __future__ import annotations

import datetime
import io
import re
from pathlib import Path

from PIL import Image

INVALID_FILENAME_CHARS = re.compile(r'[<>:"/\\|?*\x00-\x1f]+')
_WIN_RESERVED_NAMES = frozenset(
    {"CON", "PRN", "AUX", "NUL"}
    | {f"COM{i}" for i in range(1, 10)}
    | {f"LPT{i}" for i in range(1, 10)}
)


def sanitize_filename_part(text: str, max_len: int = 40) -> str:
    cleaned = INVALID_FILENAME_CHARS.sub("_", (text or "").strip())
    cleaned = re.sub(r"\s+", "_", cleaned)
    cleaned = re.sub(r"_+", "_", cleaned).strip("._")
    if not cleaned:
        return "Capture"
    cleaned = cleaned[:max_len]
    if cleaned.upper() in _WIN_RESERVED_NAMES:
        cleaned = f"{cleaned}_"
    return cleaned


def generate_filename(
    pattern: str = "{date}_{time}_{app}",
    app_name: str = "Desktop",
    ext: str = "png",
    dt: datetime.datetime | None = None,
) -> str:
    now = dt or datetime.datetime.now()
    safe_app = sanitize_filename_part(app_name)
    fmt_args = {
        "date": now.strftime("%Y-%m-%d"),
        "time": now.strftime("%H%M%S"),
        "app": safe_app,
    }
    try:
        stem = (pattern or "{date}_{time}_{app}").format(**fmt_args)
    except (KeyError, ValueError, IndexError):
        stem = "{date}_{time}_{app}".format(**fmt_args)
    stem = sanitize_filename_part(stem, max_len=120)
    clean_ext = ext.lstrip(".").lower() or "png"
    return f"{stem}.{clean_ext}"


def resize_long_edge(img: Image.Image, max_edge: int) -> Image.Image:
    if max_edge <= 0:
        return img.copy()
    w, h = img.size
    long_edge = max(w, h)
    if long_edge <= max_edge:
        return img.copy()
    ratio = max_edge / float(long_edge)
    new_w = max(1, int(round(w * ratio)))
    new_h = max(1, int(round(h * ratio)))
    return img.resize((new_w, new_h), Image.Resampling.LANCZOS)


def encode_image(img: Image.Image, fmt: str = "png", quality: int = 88) -> tuple[bytes, str]:
    buf = io.BytesIO()
    f = fmt.lower().lstrip(".")
    if f in ("jpg", "jpeg"):
        if img.mode == "RGBA":
            bg = Image.new("RGBA", img.size, (255, 255, 255, 255))
            rgb = Image.alpha_composite(bg, img).convert("RGB")
        else:
            rgb = img.convert("RGB")
        rgb.save(buf, format="JPEG", quality=quality, optimize=True)
        return buf.getvalue(), "jpg"
    if f == "webp":
        target = img.convert("RGBA") if img.mode == "RGBA" else img.convert("RGB")
        target.save(buf, format="WEBP", quality=quality, method=4)
        return buf.getvalue(), "webp"
    img.save(buf, format="PNG", optimize=True)
    return buf.getvalue(), "png"


def compress_and_resize(
    img: Image.Image,
    max_edge: int = 0,
    fmt: str = "png",
    max_mb: float = 0.0,
    quality: int = 88,
) -> tuple[bytes, Image.Image, str]:
    """Resize by long edge, convert format, and auto-compress under max_mb if specified."""
    work = resize_long_edge(img, max_edge)
    target_fmt = fmt.lower().lstrip(".") or "png"
    max_bytes = int(max_mb * 1024 * 1024) if max_mb and max_mb > 0 else 0

    data, actual_ext = encode_image(work, target_fmt, quality=quality)
    if max_bytes <= 0 or len(data) <= max_bytes:
        return data, work, actual_ext

    # If PNG exceeds max_bytes, step down resolution or switch quality for lossy formats
    if target_fmt in ("webp", "jpg", "jpeg"):
        q = min(quality, 85)
        while q >= 30 and len(data) > max_bytes:
            q -= 10
            data, actual_ext = encode_image(work, target_fmt, quality=max(20, q))

    # Still too large -> gradually scale down dimensions
    scale_attempts = 0
    while len(data) > max_bytes and scale_attempts < 6:
        scale_attempts += 1
        nw = max(160, int(work.width * 0.8))
        nh = max(160, int(work.height * 0.8))
        work = work.resize((nw, nh), Image.Resampling.LANCZOS)
        data, actual_ext = encode_image(work, target_fmt, quality=max(35, quality - 20))

    return data, work, actual_ext


def resolve_unique_output_path(
    save_dir: str | Path,
    pattern: str = "{date}_{time}_{app}",
    app_name: str = "Desktop",
    ext: str = "png",
    subfolder_mode: str = "none",
) -> Path:
    """Resolve output directory (with optional subfolder_mode) and unique non-colliding filename."""
    out_dir = Path(save_dir)
    if subfolder_mode == "monthly":
        out_dir = out_dir / datetime.datetime.now().strftime("%Y-%m")
    elif subfolder_mode == "app":
        out_dir = out_dir / sanitize_filename_part(app_name)
    out_dir.mkdir(parents=True, exist_ok=True)

    clean_ext = ext.lstrip(".").lower() or "png"
    fname = generate_filename(pattern=pattern, app_name=app_name, ext=clean_ext)
    out_path = out_dir / fname
    base_stem = out_path.stem
    counter = 1
    while out_path.exists():
        out_path = out_dir / f"{base_stem}_{counter}.{clean_ext}"
        counter += 1
    return out_path


def save_image_auto(
    img: Image.Image,
    save_dir: str | Path,
    pattern: str = "{date}_{time}_{app}",
    app_name: str = "Desktop",
    preset: dict | None = None,
    subfolder_mode: str = "none",
) -> tuple[Path, bytes]:
    """Save image using auto-naming rule, optional subfolder mode, and compression preset."""
    if preset:
        data, _resized, ext = compress_and_resize(
            img,
            max_edge=int(preset.get("max_edge", 0)),
            fmt=str(preset.get("format", "png")),
            max_mb=float(preset.get("max_mb", 0.0)),
            quality=int(preset.get("quality", 88)),
        )
    else:
        data, ext = encode_image(img, "png")

    out_path = resolve_unique_output_path(
        save_dir=save_dir,
        pattern=pattern,
        app_name=app_name,
        ext=ext,
        subfolder_mode=subfolder_mode,
    )
    out_path.write_bytes(data)
    return out_path, data
