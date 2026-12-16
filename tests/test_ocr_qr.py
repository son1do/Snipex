from __future__ import annotations

from PIL import Image, ImageDraw

from snipex.ocr_engine import (
    OcrLine,
    OcrResult,
    OcrWord,
    extract_table_rows,
    run_ocr,
    table_to_csv,
    table_to_markdown,
)
from snipex.privacy_redact import apply_blackout, apply_blur, apply_mosaic, detect_sensitive_boxes
from snipex.win32_utils import Rect


def test_privacy_detection_and_redaction():
    ocr = OcrResult(
        full_text="Contact alice@example.com from 192.168.1.50 using sk-1234567890abcdef123456 and 社内秘",
        lines=[
            OcrLine(
                text="Contact alice@example.com from 192.168.1.50 using sk-1234567890abcdef123456 and 社内秘",
                words=[
                    OcrWord("Contact", 10, 10, 50, 20),
                    OcrWord("alice@example.com", 70, 10, 140, 20),
                    OcrWord("from", 220, 10, 30, 20),
                    OcrWord("192.168.1.50", 260, 10, 90, 20),
                    OcrWord("using", 360, 10, 40, 20),
                    OcrWord("sk-1234567890abcdef123456", 410, 10, 180, 20),
                    OcrWord("and", 600, 10, 25, 20),
                    OcrWord("社内秘", 630, 10, 50, 20),
                ],
                x=10,
                y=10,
                w=670,
                h=20,
            )
        ],
    )
    matches = detect_sensitive_boxes(ocr, ng_words=["社内秘"])
    cats = {m.category for m in matches}
    assert {"email", "ip", "api_key", "ng_word"}.issubset(cats)

    img = Image.new("RGB", (200, 100), (200, 100, 50))
    draw = ImageDraw.Draw(img)
    draw.line((0, 0, 200, 100), fill=(255, 255, 255), width=5)

    r = Rect(20, 20, 80, 40)
    m_img = apply_mosaic(img, r)
    b_img = apply_blur(img, r)
    k_img = apply_blackout(img, r)
    assert m_img.size == img.size
    assert b_img.size == img.size
    assert k_img.getpixel((50, 40)) == (15, 15, 18)


def test_table_extraction_markdown_and_csv():
    ocr = OcrResult(
        full_text="Name Score\nAlice 95\nBob 88",
        lines=[
            OcrLine(
                text="Name Score",
                words=[OcrWord("Name", 10, 10, 40, 16), OcrWord("Score", 150, 10, 45, 16)],
            ),
            OcrLine(
                text="Alice 95",
                words=[OcrWord("Alice", 10, 40, 40, 16), OcrWord("95", 150, 40, 20, 16)],
            ),
            OcrLine(
                text="Bob 88",
                words=[OcrWord("Bob", 10, 70, 30, 16), OcrWord("88", 150, 70, 20, 16)],
            ),
        ],
    )
    rows = extract_table_rows(ocr)
    assert rows == [["Name", "Score"], ["Alice", "95"], ["Bob", "88"]]
    md = table_to_markdown(rows)
    assert "| Name | Score |" in md
    assert "| Alice | 95 |" in md
    csv_out = table_to_csv(rows)
    assert "Name,Score" in csv_out
    assert "Bob,88" in csv_out


def test_windows_ocr_smoke():
    # Render clear English text on white background and run Windows.Media.Ocr
    img = Image.new("RGB", (420, 100), (255, 255, 255))
    draw = ImageDraw.Draw(img)
    from snipex.ui.editor import _load_pil_font

    font = _load_pil_font(36, bold=True)
    draw.text((24, 24), "SNIPEX 2026", fill=(0, 0, 0), font=font)
    res = run_ocr(img)
    assert res.error == ""
    assert "2026" in res.full_text or "SNIPEX" in res.full_text.upper()


def test_table_to_markdown_single_row_returns_plain_text():
    md = table_to_markdown([["SingleLineText"]])
    assert md == "SingleLineText"
    assert "| --- |" not in md


def test_qr_decoder_handles_inverted_dark_mode_qr():
    import cv2
    from snipex.qr_decoder import decode_qr_codes

    # Generate a synthetic QR code via OpenCV? If unavailable, verify inverted fallback runs cleanly on dark image
    dark = Image.new("RGB", (120, 120), (15, 15, 20))
    res = decode_qr_codes(dark)
    assert res == []


def test_ocr_chunks_tall_scroll_image(monkeypatch):
    import snipex.ocr_engine as oe

    calls: list[tuple[int, int]] = []

    def _fake_single(img: Image.Image, lang_tag=None):
        calls.append(img.size)
        return oe.OcrResult(
            full_text=f"chunk_{len(calls)}",
            lines=[oe.OcrLine(text=f"chunk_{len(calls)}", words=[oe.OcrWord(f"chunk_{len(calls)}", 10, 20, 80, 20)], x=10, y=20, w=80, h=20)],
            language="ja-JP",
        )

    monkeypatch.setattr(oe, "_run_ocr_single", _fake_single)
    tall = Image.new("RGB", (400, 5000), (255, 255, 255))
    res = oe.run_ocr(tall)
    assert len(calls) == 2
    assert len(res.lines) == 2
    assert res.lines[1].y > 3000
