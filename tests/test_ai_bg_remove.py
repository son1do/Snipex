from __future__ import annotations

import base64
import io
import json
import urllib.error

import pytest
from PIL import Image, ImageDraw

from snipex.ai_bg_remove import (
    INTERACTIONS_V1BETA_URL,
    NANO_BANANA3_MODEL,
    remove_background_nano_banana3,
    resolve_gemini_api_key,
)
from snipex.annotations import AnnotationDocument


class _FakeHTTPResponse:
    def __init__(self, payload: dict) -> None:
        self._raw = json.dumps(payload).encode("utf-8")

    def read(self) -> bytes:
        return self._raw

    def __enter__(self):
        return self

    def __exit__(self, *_exc):
        return False


def _encode_png_b64(img: Image.Image) -> str:
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return base64.b64encode(buf.getvalue()).decode("ascii")


def test_resolve_gemini_api_key_prefers_config_then_env(monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "env-key-123")
    assert resolve_gemini_api_key("cfg-key-999") == "cfg-key-999"
    assert resolve_gemini_api_key("  ") == "env-key-123"
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    assert resolve_gemini_api_key("") == ""


def test_remove_background_nano_banana3_request_and_alpha_cleanup(monkeypatch):
    import snipex.ai_bg_remove as mod

    src = Image.new("RGB", (180, 120), (200, 210, 220))
    # Simulate Nano Banana 3 returning a 2x RGBA PNG with faint fringe pixels (alpha=10)
    returned = Image.new("RGBA", (360, 240), (20, 20, 20, 10))
    ImageDraw.Draw(returned).rectangle((90, 60, 270, 180), fill=(240, 80, 40, 255))

    captured: dict = {}

    def fake_urlopen(req, timeout=0):
        captured["url"] = req.full_url
        captured["headers"] = dict(req.header_items())
        captured["body"] = json.loads(req.data.decode("utf-8"))
        captured["timeout"] = timeout
        return _FakeHTTPResponse(
            {
                "id": "int_123",
                "status": "completed",
                "steps": [
                    {
                        "type": "model_output",
                        "content": [
                            {
                                "type": "image",
                                "mime_type": "image/png",
                                "data": _encode_png_b64(returned),
                            }
                        ],
                    }
                ],
            }
        )

    monkeypatch.setattr(mod.urllib.request, "urlopen", fake_urlopen)

    out = remove_background_nano_banana3(src, "test-api-key", image_size="2K", match_original_size=True)
    assert captured["url"] == INTERACTIONS_V1BETA_URL
    assert captured["headers"].get("X-goog-api-key") == "test-api-key"
    assert captured["body"]["model"] == NANO_BANANA3_MODEL
    assert captured["body"]["store"] is False
    assert captured["body"]["response_format"] == {
        "type": "image",
        "background": "transparent",
        "mime_type": "image/png",
        "image_size": "2K",
    }
    assert out.mode == "RGBA"
    assert out.size == (180, 120)
    # Fringe alpha=10 pixel should be zeroed out cleanly
    assert out.getpixel((5, 5))[3] == 0
    # Foreground subject stays opaque
    assert out.getpixel((90, 60))[3] == 255


def test_remove_background_nano_banana3_http_403_error(monkeypatch):
    import snipex.ai_bg_remove as mod

    def fake_urlopen(_req, timeout=0):
        err_body = io.BytesIO(json.dumps({"error": {"message": "Paid tier required"}}).encode("utf-8"))
        raise urllib.error.HTTPError(INTERACTIONS_V1BETA_URL, 403, "Forbidden", {}, err_body)

    monkeypatch.setattr(mod.urllib.request, "urlopen", fake_urlopen)

    with pytest.raises(RuntimeError, match="Paid tier"):
        remove_background_nano_banana3(Image.new("RGB", (64, 64), (10, 20, 30)), "bad-key")


def test_document_apply_ai_background_removal_is_undoable():
    base = Image.new("RGB", (120, 80), (50, 90, 130))
    doc = AnnotationDocument(base)

    cutout = Image.new("RGBA", (120, 80), (0, 0, 0, 0))
    ImageDraw.Draw(cutout).rectangle((30, 20, 90, 60), fill=(255, 100, 50, 255))

    doc.apply_ai_background_removal(cutout)
    rendered = doc.render()
    assert rendered.mode == "RGBA"
    assert rendered.getpixel((5, 5))[3] == 0
    assert rendered.getpixel((60, 40))[3] == 255
    assert "AI背景透過" in doc.history_labels[-1]

    # Undo restores original opaque RGB image
    assert doc.undo() is True
    restored = doc.render()
    assert restored.mode == "RGB"
    assert restored.getpixel((5, 5)) == (50, 90, 130)
