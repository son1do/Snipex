from __future__ import annotations

import tempfile
import time
from pathlib import Path

from PIL import Image
from PySide6.QtCore import QMimeData, QUrl
from PySide6.QtWidgets import QApplication

from ..constants import IMAGE_EXTENSIONS
from .theme import pil_to_qpixmap


def is_supported_image_path(path_str: str | Path) -> bool:
    return Path(path_str).suffix.lower() in IMAGE_EXTENSIONS


def extract_dropped_image_paths(mime_data: QMimeData) -> list[Path]:
    if not mime_data.hasUrls():
        return []
    paths: list[Path] = []
    for url in mime_data.urls():
        if url.isLocalFile():
            p = Path(url.toLocalFile())
            if is_supported_image_path(p):
                paths.append(p)
    return paths


def read_clipboard_pil_image() -> Image.Image | None:
    qimg = QApplication.clipboard().image()
    if qimg.isNull():
        return None
    qimg = qimg.convertToFormat(qimg.Format.Format_RGBA8888)
    ptr = qimg.constBits()
    return Image.frombytes("RGBA", (qimg.width(), qimg.height()), bytes(ptr)).convert("RGB")


def copy_file_to_clipboard(
    file_path: str | Path,
    preview_image: Image.Image | None = None,
    include_text_path: bool = False,
) -> None:
    path_str = str(file_path)
    mime = QMimeData()
    mime.setUrls([QUrl.fromLocalFile(path_str)])
    if preview_image is not None:
        mime.setImageData(pil_to_qpixmap(preview_image).toImage())
    if include_text_path:
        mime.setText(path_str)
    QApplication.clipboard().setMimeData(mime)


def copy_encoded_image_to_clipboard(
    data: bytes,
    ext: str,
    preview_image: Image.Image | None = None,
    keep_recent: int = 5,
) -> Path:
    """Write encoded image bytes to a temporary file and copy both file URL and image data."""
    tmp_dir = Path(tempfile.gettempdir()) / "SnipexClipboard"
    tmp_dir.mkdir(parents=True, exist_ok=True)
    tmp_path = tmp_dir / f"snipex_clip_{int(time.time() * 1000)}.{ext}"
    tmp_path.write_bytes(data)

    try:
        old_files = sorted(tmp_dir.glob("snipex_clip_*.*"), key=lambda p: p.stat().st_mtime, reverse=True)
        for old in old_files[keep_recent:]:
            try:
                old.unlink()
            except OSError:
                pass
    except OSError:
        pass

    copy_file_to_clipboard(tmp_path, preview_image=preview_image)
    return tmp_path
