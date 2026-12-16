from __future__ import annotations

import asyncio
import csv
import io
from dataclasses import dataclass, field
from typing import Iterable

from PIL import Image


@dataclass(frozen=True)
class OcrWord:
    text: str
    x: int
    y: int
    w: int
    h: int


@dataclass
class OcrLine:
    text: str
    words: list[OcrWord] = field(default_factory=list)
    x: int = 0
    y: int = 0
    w: int = 0
    h: int = 0


@dataclass
class OcrResult:
    full_text: str
    lines: list[OcrLine] = field(default_factory=list)
    language: str = ""
    error: str = ""


async def _recognize_winrt_async(img: Image.Image, lang_tag: str | None = None) -> OcrResult:
    from winrt.windows.globalization import Language
    from winrt.windows.graphics.imaging import BitmapPixelFormat, SoftwareBitmap
    from winrt.windows.media.ocr import OcrEngine
    from winrt.windows.storage.streams import DataWriter

    engine = None
    used_lang = ""
    if lang_tag:
        try:
            lang = Language(lang_tag)
            if OcrEngine.is_language_supported(lang):
                engine = OcrEngine.try_create_from_language(lang)
                used_lang = lang_tag
        except Exception:
            engine = None

    if engine is None:
        engine = OcrEngine.try_create_from_user_profile_languages()
        if engine is not None:
            try:
                used_lang = engine.recognizer_language.language_tag
            except Exception:
                used_lang = "profile"

    if engine is None:
        for fallback in ("ja-JP", "en-US"):
            try:
                lang = Language(fallback)
                if OcrEngine.is_language_supported(lang):
                    engine = OcrEngine.try_create_from_language(lang)
                    used_lang = fallback
                    if engine is not None:
                        break
            except Exception:
                continue

    if engine is None:
        return OcrResult(
            full_text="",
            error="Windows OCR言語パックが見つかりません（設定 > 時刻と言語 から言語パックを確認してください）。",
        )

    rgba = img.convert("RGBA")
    # Convert RGBA -> BGRA8 for Windows.Graphics.Imaging.SoftwareBitmap
    r, g, b, a = rgba.split()
    bgra = Image.merge("RGBA", (b, g, r, a))
    raw_bytes = bgra.tobytes()

    writer = DataWriter()
    writer.write_bytes(raw_bytes)
    ibuf = writer.detach_buffer()

    bitmap = SoftwareBitmap.create_copy_from_buffer(
        ibuf,
        BitmapPixelFormat.BGRA8,
        rgba.width,
        rgba.height,
    )

    result = await engine.recognize_async(bitmap)

    lines: list[OcrLine] = []
    text_lines: list[str] = []
    for line in result.lines:
        words: list[OcrWord] = []
        min_x, min_y = 10**9, 10**9
        max_r, max_b = 0, 0
        for w in line.words:
            br = w.bounding_rect
            wx, wy, ww, wh = int(round(br.x)), int(round(br.y)), int(round(br.width)), int(round(br.height))
            words.append(OcrWord(text=w.text, x=wx, y=wy, w=ww, h=wh))
            min_x = min(min_x, wx)
            min_y = min(min_y, wy)
            max_r = max(max_r, wx + ww)
            max_b = max(max_b, wy + wh)
        if not words:
            min_x = min_y = 0
        lines.append(
            OcrLine(
                text=line.text,
                words=words,
                x=min_x,
                y=min_y,
                w=max(0, max_r - min_x),
                h=max(0, max_b - min_y),
            )
        )
        text_lines.append(line.text)

    # Sort top-to-bottom, left-to-right for natural reading order
    lines.sort(key=lambda ln: (ln.y, ln.x))
    full_text = "\n".join(ln.text for ln in lines)
    return OcrResult(full_text=full_text, lines=lines, language=used_lang)


def run_ocr(img: Image.Image, lang_tag: str | None = None) -> OcrResult:
    """Run local Windows.Media.Ocr synchronously and return structured OcrResult."""
    if img.width < 4 or img.height < 4:
        return OcrResult(full_text="", error="画像が小さすぎます。")
    # Upscale very small crops slightly for better OCR accuracy
    scale = 1.0
    work_img = img
    if img.width < 120 or img.height < 40:
        scale = 2.0
        work_img = img.resize((img.width * 2, img.height * 2), Image.Resampling.LANCZOS)

    try:
        loop = asyncio.new_event_loop()
        try:
            res = loop.run_until_complete(_recognize_winrt_async(work_img, lang_tag))
        finally:
            loop.close()
    except Exception as exc:
        return OcrResult(full_text="", error=f"OCR実行エラー: {exc}")

    if scale != 1.0 and res.lines:
        scaled_lines: list[OcrLine] = []
        for ln in res.lines:
            sw = [
                OcrWord(
                    text=w.text,
                    x=int(round(w.x / scale)),
                    y=int(round(w.y / scale)),
                    w=max(1, int(round(w.w / scale))),
                    h=max(1, int(round(w.h / scale))),
                )
                for w in ln.words
            ]
            scaled_lines.append(
                OcrLine(
                    text=ln.text,
                    words=sw,
                    x=int(round(ln.x / scale)),
                    y=int(round(ln.y / scale)),
                    w=max(1, int(round(ln.w / scale))),
                    h=max(1, int(round(ln.h / scale))),
                )
            )
        res.lines = scaled_lines

    return res


def extract_table_rows(ocr_result: OcrResult) -> list[list[str]]:
    """Infer tabular rows and columns from OCR word bounding boxes."""
    all_words: list[OcrWord] = []
    for ln in ocr_result.lines:
        if ln.words:
            all_words.extend(ln.words)
        elif ln.text.strip():
            all_words.append(OcrWord(ln.text.strip(), ln.x, ln.y, max(1, ln.w), max(1, ln.h)))

    if not all_words:
        return []

    # 1. Group words into horizontal rows by Y center proximity
    avg_h = sum(max(8, w.h) for w in all_words) / len(all_words)
    row_tol = max(8.0, avg_h * 0.65)

    sorted_words = sorted(all_words, key=lambda w: (w.y + w.h / 2.0, w.x))
    raw_rows: list[list[OcrWord]] = []
    row_centers: list[float] = []

    for w in sorted_words:
        cy = w.y + w.h / 2.0
        placed = False
        for idx, rc in enumerate(row_centers):
            if abs(cy - rc) <= row_tol:
                raw_rows[idx].append(w)
                row_centers[idx] = sum(x.y + x.h / 2.0 for x in raw_rows[idx]) / len(raw_rows[idx])
                placed = True
                break
        if not placed:
            raw_rows.append([w])
            row_centers.append(cy)

    # 2. Within each row, merge adjacent words separated by small gaps into cells
    cell_gap_threshold = max(14.0, avg_h * 1.15)
    row_cells: list[list[tuple[int, str]]] = []
    all_cell_xs: list[int] = []

    for rwords in raw_rows:
        rwords.sort(key=lambda w: w.x)
        cells: list[tuple[int, int, list[str]]] = []
        for w in rwords:
            if not cells:
                cells.append((w.x, w.x + w.w, [w.text]))
            else:
                cx0, cx1, texts = cells[-1]
                if w.x - cx1 <= cell_gap_threshold:
                    texts.append(w.text)
                    cells[-1] = (cx0, max(cx1, w.x + w.w), texts)
                else:
                    cells.append((w.x, w.x + w.w, [w.text]))
        merged = [(c[0], " ".join(c[2])) for c in cells]
        row_cells.append(merged)
        for x0, _ in merged:
            all_cell_xs.append(x0)

    # 3. Cluster cell X starts into column anchors
    all_cell_xs.sort()
    col_anchors: list[float] = []
    col_tol = max(24.0, avg_h * 1.8)
    for x in all_cell_xs:
        if not col_anchors or abs(x - col_anchors[-1]) > col_tol:
            col_anchors.append(float(x))
        else:
            col_anchors[-1] = (col_anchors[-1] + x) / 2.0

    num_cols = max(1, len(col_anchors))
    table: list[list[str]] = []
    for rcells in row_cells:
        row_out = [""] * num_cols
        for x0, text in rcells:
            best_col = min(range(num_cols), key=lambda i: abs(col_anchors[i] - x0))
            if row_out[best_col]:
                row_out[best_col] += " " + text
            else:
                row_out[best_col] = text
        table.append(row_out)

    return table


def table_to_csv(rows: Iterable[list[str]]) -> str:
    buf = io.StringIO()
    writer = csv.writer(buf, lineterminator="\n")
    for r in rows:
        writer.writerow(r)
    return buf.getvalue().rstrip("\n")


def table_to_markdown(rows: list[list[str]]) -> str:
    if not rows:
        return ""
    if len(rows) == 1:
        return " ".join(c.strip() for c in rows[0] if c.strip())
    num_cols = max(len(r) for r in rows)
    norm = [r + [""] * (num_cols - len(r)) for r in rows]

    def _esc(s: str) -> str:
        return s.replace("|", "\\|").replace("\n", " ").strip()

    header = "| " + " | ".join(_esc(c) for c in norm[0]) + " |"
    sep = "| " + " | ".join("---" for _ in range(num_cols)) + " |"
    body = ["| " + " | ".join(_esc(c) for c in r) + " |" for r in norm[1:]]
    return "\n".join([header, sep, *body])
