from __future__ import annotations

from datetime import datetime
import io
import json
from pathlib import Path
import uuid

from PIL import Image


def decode_history_webp(raw_bytes: bytes) -> Image.Image:
    """Decode persisted WebP history bytes, preserving RGBA alpha when present."""
    with Image.open(io.BytesIO(raw_bytes)) as opened:
        if opened.mode == "RGBA" and opened.getchannel("A").getextrema()[0] < 255:
            return opened.convert("RGBA")
        return opened.convert("RGB")


def encode_history_webp(img: Image.Image) -> bytes:
    """Encode PIL Image as WebP bytes preserving RGBA alpha when present."""
    buf = io.BytesIO()
    save_img = img.convert("RGBA") if img.mode == "RGBA" else img.convert("RGB")
    save_img.save(buf, format="WEBP", quality=92, method=2)
    return buf.getvalue()


class CaptureHistoryStore:
    """Disk-backed recent capture history store (index.json + WebP files)."""

    def __init__(self, history_dir: Path, max_items: int = 20) -> None:
        self.history_dir = Path(history_dir)
        self.max_items = max(1, int(max_items))

    def load_entries(self, make_thumb) -> list[dict]:
        idx_path = self.history_dir / "index.json"
        if not idx_path.is_file():
            return []
        try:
            raw = json.loads(idx_path.read_text(encoding="utf-8"))
        except Exception:
            return []
        if not isinstance(raw, list):
            return []

        loaded: list[dict] = []
        for item in raw[: self.max_items]:
            if not isinstance(item, dict):
                continue
            fname = str(item.get("file", "")).strip()
            if not fname:
                continue
            fpath = self.history_dir / Path(fname).name
            if not fpath.is_file():
                continue
            try:
                data = fpath.read_bytes()
                img = decode_history_webp(data)
                thumb_img = img.copy()
                thumb_img.thumbnail((84, 52), Image.Resampling.LANCZOS)
                loaded.append(
                    {
                        "bytes": data,
                        "file": fpath.name,
                        "thumb": make_thumb(thumb_img),
                        "app": str(item.get("app", "Capture")),
                        "size": str(item.get("size", f"{img.width}×{img.height}")),
                        "time": str(item.get("time", "")),
                    }
                )
            except Exception:
                continue
        return loaded

    def create_entry(self, img: Image.Image, app_name: str, make_thumb) -> dict:
        thumb_img = img.copy()
        thumb_img.thumbnail((84, 52), Image.Resampling.LANCZOS)
        raw_bytes = encode_history_webp(img)
        fname = f"{datetime.now().strftime('%Y%m%d_%H%M%S')}_{uuid.uuid4().hex[:8]}.webp"
        try:
            self.history_dir.mkdir(parents=True, exist_ok=True)
            (self.history_dir / fname).write_bytes(raw_bytes)
        except OSError:
            fname = ""
        return {
            "bytes": raw_bytes,
            "file": fname,
            "thumb": make_thumb(thumb_img),
            "app": app_name,
            "size": f"{img.width}×{img.height}",
            "time": datetime.now().strftime("%H:%M:%S"),
        }

    def save_index(self, entries: list[dict]) -> None:
        try:
            self.history_dir.mkdir(parents=True, exist_ok=True)
            keep_files: set[str] = set()
            meta: list[dict] = []
            for e in entries[: self.max_items]:
                fname = str(e.get("file", "")).strip()
                if fname:
                    keep_files.add(fname)
                    meta.append(
                        {
                            "file": fname,
                            "app": e.get("app", "Capture"),
                            "size": e.get("size", ""),
                            "time": e.get("time", ""),
                        }
                    )
            tmp = self.history_dir / "index.json.tmp"
            tmp.write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
            tmp.replace(self.history_dir / "index.json")
            for p in self.history_dir.glob("*.webp"):
                if p.name not in keep_files:
                    try:
                        p.unlink()
                    except OSError:
                        pass
        except OSError:
            pass
