from __future__ import annotations

import base64
import io
import json
import os
import threading
import urllib.error
import urllib.request

import numpy as np
from PIL import Image

from .secret_store import unprotect_secret

NANO_BANANA3_MODEL = "gemini-nano-banana-3"
INTERACTIONS_V1BETA_URL = "https://generativelanguage.googleapis.com/v1beta/interactions"
INTERACTIONS_V1_URL = "https://generativelanguage.googleapis.com/v1/interactions"
API_REVISION = "2026-05-20"
VALID_IMAGE_SIZES = ("1K", "2K")

_DEFAULT_BG_REMOVE_PROMPT = (
    "Remove the background cleanly and keep only the main foreground subject(s) "
    "with crisp, natural edges and a fully transparent alpha background. "
    "Do not crop, re-center, zoom, or alter the subject's position, proportions, colors, or details."
)


def resolve_gemini_api_key(config_key: str | None = None) -> str:
    """Return decrypted configured Gemini API key, falling back to GEMINI_API_KEY env var."""
    key = unprotect_secret(config_key).strip()
    if key:
        return key
    return os.environ.get("GEMINI_API_KEY", "").strip()


def _require_api_key(api_key: str) -> str:
    key = unprotect_secret(api_key).strip()
    if not key:
        raise ValueError("Gemini API キーが設定されていません。")
    return key


def _normalize_size(size: str, allowed: tuple[str, ...] = VALID_IMAGE_SIZES, default: str = "1K") -> str:
    s = (size or "").upper().strip()
    return s if s in allowed else default


def _downscale_for_upload(image: Image.Image, max_edge: int) -> Image.Image:
    """Downscale oversized images before API upload to prevent HTTP 413 / timeouts (#2, #32)."""
    w, h = image.size
    longest = max(w, h)
    if max_edge <= 0 or longest <= max_edge:
        return image
    ratio = max_edge / float(longest)
    return image.resize((max(1, int(round(w * ratio))), max(1, int(round(h * ratio)))), Image.Resampling.LANCZOS)


def _encode_png_b64(img: Image.Image, mode: str = "RGBA") -> str:
    buf = io.BytesIO()
    img.convert(mode).save(buf, format="PNG")
    return base64.b64encode(buf.getvalue()).decode("ascii")


def _cleanup_sparse_alpha(img: Image.Image, threshold: int = 16) -> Image.Image:
    """Zero out near-transparent fringe pixels (alpha < threshold) per Nano Banana 3 guidance."""
    rgba = img.convert("RGBA")
    arr = np.array(rgba, dtype=np.uint8)
    mask = arr[:, :, 3] < threshold
    if mask.any():
        arr[mask] = 0
    return Image.fromarray(arr, mode="RGBA")


def _decode_response_image(
    img_bytes: bytes,
    orig_size: tuple[int, int] | None = None,
    *,
    force_rgba: bool = False,
    cleanup_alpha: bool = False,
) -> Image.Image:
    out = Image.open(io.BytesIO(img_bytes))
    if force_rgba or (out.mode == "RGBA" and out.getchannel("A").getextrema()[0] < 255):
        out = out.convert("RGBA")
        if cleanup_alpha:
            out = _cleanup_sparse_alpha(out, threshold=16)
    else:
        out = out.convert("RGB")
    if orig_size is not None and out.size != orig_size:
        out = out.resize(orig_size, Image.Resampling.LANCZOS)
    return out


def _format_http_error(code: int, body_text: str) -> str:
    detail = ""
    try:
        parsed = json.loads(body_text)
        err = parsed.get("error", {})
        if isinstance(err, dict):
            detail = str(err.get("message") or "").strip()
    except Exception:
        detail = body_text.strip()[:240]

    if code in (401, 403):
        hint = "API キーが無効、または有料枠 (Paid tier) が有効になっていません。"
    elif code == 429:
        hint = "API のレート制限・クォータ上限に達しました。しばらく待ってから再試行してください。"
    elif code == 400:
        hint = "リクエストパラメータエラーです。"
    else:
        hint = f"Gemini API エラー (HTTP {code})。"
    return f"{hint}\n{detail}" if detail else hint


def _post_interactions(
    body: dict,
    api_key: str,
    *,
    url: str = INTERACTIONS_V1BETA_URL,
    timeout_sec: float = 120.0,
    cancel_event: threading.Event | None = None,
) -> dict:
    """POST to Gemini Interactions REST endpoint with optional cancel support (#33)."""
    if cancel_event is not None and cancel_event.is_set():
        raise RuntimeError("キャンセルされました。")

    req = urllib.request.Request(
        url,
        data=json.dumps(body).encode("utf-8"),
        headers={
            "x-goog-api-key": api_key,
            "Content-Type": "application/json",
            "Api-Revision": API_REVISION,
        },
        method="POST",
    )

    try:
        with urllib.request.urlopen(req, timeout=timeout_sec) as resp:
            if cancel_event is not None and cancel_event.is_set():
                raise RuntimeError("キャンセルされました。")
            raw = resp.read().decode("utf-8", errors="replace")
    except urllib.error.HTTPError as exc:
        err_body = ""
        try:
            err_body = exc.read().decode("utf-8", errors="replace")
        except Exception:
            pass
        raise RuntimeError(_format_http_error(exc.code, err_body)) from exc
    except urllib.error.URLError as exc:
        raise RuntimeError(f"Gemini API への接続に失敗しました: {exc.reason}") from exc
    except TimeoutError as exc:
        raise RuntimeError("Gemini API からの応答がタイムアウトしました。") from exc

    if cancel_event is not None and cancel_event.is_set():
        raise RuntimeError("キャンセルされました。")

    try:
        return json.loads(raw)
    except json.JSONDecodeError as exc:
        raise RuntimeError("Gemini API のレスポンス JSON を解析できませんでした。") from exc


def _extract_all_image_bytes(payload: dict) -> list[bytes]:
    """Extract all generated image blocks in order from an Interactions API JSON response."""
    results: list[bytes] = []
    for step in payload.get("steps", []) or []:
        if not isinstance(step, dict):
            continue
        for block in step.get("content", []) or []:
            if isinstance(block, dict) and block.get("type") == "image" and block.get("data"):
                results.append(base64.b64decode(str(block["data"])))
    if not results:
        for block in payload.get("outputs", []) or []:
            if isinstance(block, dict) and block.get("type") == "image" and block.get("data"):
                results.append(base64.b64decode(str(block["data"])))
    if not results:
        err = payload.get("error")
        if isinstance(err, dict) and err.get("message"):
            raise RuntimeError(f"Nano Banana 3 エラー: {err['message']}")
        raise RuntimeError("Nano Banana 3 から画像が返されませんでした。")
    return results


def _extract_image_bytes(payload: dict) -> bytes:
    return _extract_all_image_bytes(payload)[-1]


def test_gemini_api_key(api_key: str, timeout_sec: float = 15.0) -> tuple[bool, str]:
    """Verify Gemini API key and access to gemini-nano-banana-3 via lightweight GET (#7)."""
    key = unprotect_secret(api_key).strip()
    if not key:
        return False, "API キーが入力されていません。"

    url = f"https://generativelanguage.googleapis.com/v1beta/models/{NANO_BANANA3_MODEL}"
    req = urllib.request.Request(url, headers={"x-goog-api-key": key}, method="GET")
    try:
        with urllib.request.urlopen(req, timeout=timeout_sec) as resp:
            data = json.loads(resp.read().decode("utf-8", errors="replace"))
        name = data.get("displayName") or data.get("name") or NANO_BANANA3_MODEL
        return True, f"接続成功: {name} を利用できます。"
    except urllib.error.HTTPError as exc:
        err_body = ""
        try:
            err_body = exc.read().decode("utf-8", errors="replace")
        except Exception:
            pass
        return False, _format_http_error(exc.code, err_body)
    except urllib.error.URLError as exc:
        return False, f"接続失敗: {exc.reason}"
    except Exception as exc:
        return False, f"接続テストエラー: {exc}"


def remove_background_nano_banana3(
    image: Image.Image,
    api_key: str,
    *,
    image_size: str = "1K",
    match_original_size: bool = True,
    timeout_sec: float = 120.0,
    cancel_event: threading.Event | None = None,
) -> Image.Image:
    """Remove image background with native RGBA alpha using Nano Banana 3 REST API (v1beta)."""
    key = _require_api_key(api_key)
    size_opt = _normalize_size(image_size)
    upload_img = _downscale_for_upload(image, 2048 if size_opt == "2K" else 1536)

    body = {
        "model": NANO_BANANA3_MODEL,
        "input": [
            {"type": "image", "data": _encode_png_b64(upload_img), "mime_type": "image/png"},
            {"type": "text", "text": _DEFAULT_BG_REMOVE_PROMPT},
        ],
        "response_modalities": ["text", "image"],
        "generation_config": {"thinking_level": "medium"},
        "response_format": {
            "type": "image",
            "background": "transparent",
            "mime_type": "image/png",
            "image_size": size_opt,
        },
        "store": False,
    }
    payload = _post_interactions(body, key, timeout_sec=timeout_sec, cancel_event=cancel_event)
    return _decode_response_image(
        _extract_image_bytes(payload),
        image.size if match_original_size else None,
        force_rgba=True,
        cleanup_alpha=True,
    )


def edit_image_nano_banana3(
    image: Image.Image,
    api_key: str,
    prompt: str,
    *,
    image_size: str = "1K",
    match_original_size: bool = True,
    timeout_sec: float = 120.0,
    cancel_event: threading.Event | None = None,
) -> Image.Image:
    """Prompt-guided image editing (object removal, restyling, etc.) via Nano Banana 3 (#11)."""
    key = _require_api_key(api_key)
    clean_prompt = (prompt or "").strip()
    if not clean_prompt:
        raise ValueError("編集プロンプトを入力してください。")
    size_opt = _normalize_size(image_size)
    upload_img = _downscale_for_upload(image, 2048 if size_opt == "2K" else 1536)

    body = {
        "model": NANO_BANANA3_MODEL,
        "input": [
            {"type": "image", "data": _encode_png_b64(upload_img), "mime_type": "image/png"},
            {
                "type": "text",
                "text": (
                    f"{clean_prompt}\n"
                    "Preserve the overall framing, aspect ratio, and unedited regions faithfully."
                ),
            },
        ],
        "response_modalities": ["text", "image"],
        "generation_config": {"thinking_level": "medium"},
        "response_format": {
            "type": "image",
            "mime_type": "image/png",
            "image_size": size_opt,
        },
        "store": False,
    }
    payload = _post_interactions(body, key, timeout_sec=timeout_sec, cancel_event=cancel_event)
    return _decode_response_image(
        _extract_image_bytes(payload),
        image.size if match_original_size else None,
    )


def upscale_image_nano_banana3(
    image: Image.Image,
    api_key: str,
    *,
    target_size: str = "2K",
    timeout_sec: float = 180.0,
    cancel_event: threading.Event | None = None,
) -> Image.Image:
    """Direct high-resolution upscaling (2K / 4K) via Nano Banana 3 image_config.task='upscale' (#12)."""
    key = _require_api_key(api_key)
    size_opt = _normalize_size(target_size, allowed=("2K", "4K"), default="2K")
    upload_img = _downscale_for_upload(image, 2048)

    body = {
        "model": NANO_BANANA3_MODEL,
        "input": [{"type": "image", "data": _encode_png_b64(upload_img), "mime_type": "image/png"}],
        "response_modalities": ["image"],
        "generation_config": {"image_config": {"task": "upscale"}},
        "response_format": {
            "type": "image",
            "mime_type": "image/png",
            "image_size": size_opt,
        },
        "store": False,
    }
    payload = _post_interactions(body, key, timeout_sec=timeout_sec, cancel_event=cancel_event)
    return _decode_response_image(_extract_image_bytes(payload))


def edit_with_mask_nano_banana3(
    image: Image.Image,
    mask_l: Image.Image,
    api_key: str,
    prompt: str = "",
    *,
    image_size: str = "1K",
    match_original_size: bool = True,
    timeout_sec: float = 120.0,
    cancel_event: threading.Event | None = None,
) -> Image.Image:
    """Hard mask-based inpainting/object removal using Nano Banana 3 image_metadata annotations (#10)."""
    key = _require_api_key(api_key)
    size_opt = _normalize_size(image_size)
    upload_img = _downscale_for_upload(image, 2048 if size_opt == "2K" else 1536)
    upload_mask = mask_l.convert("L").resize(upload_img.size, Image.Resampling.NEAREST)

    clean_prompt = (prompt or "").strip() or (
        "Cleanly remove the masked object or area and seamlessly fill it in to match "
        "the surrounding background texture, lighting, and perspective."
    )
    body = {
        "model": NANO_BANANA3_MODEL,
        "input": [
            {
                "type": "image",
                "data": _encode_png_b64(upload_img),
                "mime_type": "image/png",
                "annotations": [{"type": "image_metadata", "reference_type": "base_image"}],
            },
            {
                "type": "image",
                "data": _encode_png_b64(upload_mask, mode="L"),
                "mime_type": "image/png",
                "annotations": [{"type": "image_metadata", "reference_type": "mask"}],
            },
            {"type": "text", "text": clean_prompt},
        ],
        "response_modalities": ["text", "image"],
        "generation_config": {"thinking_level": "medium"},
        "response_format": {
            "type": "image",
            "mime_type": "image/png",
            "image_size": size_opt,
        },
        "store": False,
    }
    payload = _post_interactions(body, key, timeout_sec=timeout_sec, cancel_event=cancel_event)
    return _decode_response_image(
        _extract_image_bytes(payload),
        image.size if match_original_size else None,
    )


def decompose_layers_nano_banana3(
    image: Image.Image,
    api_key: str,
    *,
    image_size: str = "1K",
    match_original_size: bool = True,
    timeout_sec: float = 300.0,
    cancel_event: threading.Event | None = None,
) -> list[Image.Image]:
    """Decompose image into registered background + transparent foreground layers via Nano Banana 3 (#15)."""
    key = _require_api_key(api_key)
    size_opt = _normalize_size(image_size)
    upload_img = _downscale_for_upload(image, 2048 if size_opt == "2K" else 1536)

    body = {
        "model": NANO_BANANA3_MODEL,
        "input": [
            {"type": "image", "data": _encode_png_b64(upload_img), "mime_type": "image/png"},
            {
                "type": "text",
                "text": (
                    "Decompose this image into separate full-canvas registered layers: "
                    "Layer 0 as the clean opaque background with foreground subjects removed, "
                    "and Layers 1-N as transparent RGBA foreground subject layers. "
                    "Do not crop or re-center any layer."
                ),
            },
        ],
        "response_modalities": ["text", "image"],
        "generation_config": {"thinking_level": "high"},
        "response_format": {
            "type": "image",
            "background": "auto",
            "mime_type": "image/png",
            "image_size": size_opt,
        },
        "store": False,
    }
    payload = _post_interactions(body, key, timeout_sec=timeout_sec, cancel_event=cancel_event)
    raw_list = _extract_all_image_bytes(payload)
    target_sz = image.size if match_original_size else None
    return [
        _decode_response_image(raw, target_sz, force_rgba=(idx > 0), cleanup_alpha=(idx > 0))
        for idx, raw in enumerate(raw_list)
    ]


def translate_text_gemini(
    text: str,
    api_key: str,
    *,
    target_lang: str = "ja",
    timeout_sec: float = 45.0,
) -> str:
    """Translate OCR text into Japanese or English via Gemini 4 Hydrogen Interactions API (#26)."""
    key = _require_api_key(api_key)
    src = (text or "").strip()
    if not src:
        return ""
    lang_label = "natural Japanese" if target_lang == "ja" else "natural English"
    body = {
        "model": "gemini-4-hydrogen",
        "input": f"Translate the following text into {lang_label}. Output only the translation with no extra commentary:\n\n{src}",
        "store": False,
    }
    payload = _post_interactions(body, key, url=INTERACTIONS_V1_URL, timeout_sec=timeout_sec)
    texts = [
        str(block["text"])
        for step in payload.get("steps", []) or []
        if isinstance(step, dict) and step.get("type") == "model_output"
        for block in step.get("content", []) or []
        if isinstance(block, dict) and block.get("type") == "text" and block.get("text")
    ]
    if not texts:
        raise RuntimeError("翻訳結果を取得できませんでした。")
    return "".join(texts).strip()
