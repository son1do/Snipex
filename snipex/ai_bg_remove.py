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


def _downscale_for_upload(image: Image.Image, max_edge: int) -> Image.Image:
    """Downscale oversized images before API upload to prevent HTTP 413 / timeouts (#2, #32)."""
    w, h = image.size
    longest = max(w, h)
    if max_edge <= 0 or longest <= max_edge:
        return image
    ratio = max_edge / float(longest)
    nw = max(1, int(round(w * ratio)))
    nh = max(1, int(round(h * ratio)))
    return image.resize((nw, nh), Image.Resampling.LANCZOS)


def _post_interactions(
    body: dict,
    api_key: str,
    *,
    timeout_sec: float = 120.0,
    cancel_event: threading.Event | None = None,
) -> dict:
    """POST to Gemini Interactions v1beta REST endpoint with optional cancel support (#33)."""
    if cancel_event is not None and cancel_event.is_set():
        raise RuntimeError("キャンセルされました。")

    req = urllib.request.Request(
        INTERACTIONS_V1BETA_URL,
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


def _extract_image_bytes(payload: dict) -> bytes:
    """Extract the last generated image bytes from an Interactions API JSON response."""
    found_b64: str | None = None

    steps = payload.get("steps")
    if isinstance(steps, list):
        for step in steps:
            if not isinstance(step, dict):
                continue
            content = step.get("content")
            if not isinstance(content, list):
                continue
            for block in content:
                if isinstance(block, dict) and block.get("type") == "image" and block.get("data"):
                    found_b64 = str(block["data"])

    if not found_b64:
        outputs = payload.get("outputs")
        if isinstance(outputs, list):
            for block in outputs:
                if isinstance(block, dict) and block.get("type") == "image" and block.get("data"):
                    found_b64 = str(block["data"])

    if not found_b64:
        err = payload.get("error")
        if isinstance(err, dict) and err.get("message"):
            raise RuntimeError(f"Nano Banana 3 エラー: {err['message']}")
        raise RuntimeError("Nano Banana 3 から透過画像が返されませんでした。")

    try:
        return base64.b64decode(found_b64)
    except Exception as exc:
        raise RuntimeError(f"返却された画像データのデコードに失敗しました: {exc}") from exc


def _cleanup_sparse_alpha(img: Image.Image, threshold: int = 16) -> Image.Image:
    """Zero out near-transparent fringe pixels (alpha < threshold) per Nano Banana 3 guidance."""
    rgba = img.convert("RGBA")
    arr = np.array(rgba, dtype=np.uint8)
    mask = arr[:, :, 3] < threshold
    if mask.any():
        arr[mask] = 0
    return Image.fromarray(arr, mode="RGBA")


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
    key = unprotect_secret(api_key).strip()
    if not key:
        raise ValueError("Gemini API キーが設定されていません。")

    size_opt = image_size.upper().strip()
    if size_opt not in VALID_IMAGE_SIZES:
        size_opt = "1K"

    orig_w, orig_h = image.size
    upload_limit = 2048 if size_opt == "2K" else 1536
    upload_img = _downscale_for_upload(image, upload_limit)
    buf = io.BytesIO()
    upload_img.convert("RGBA").save(buf, format="PNG")
    b64_in = base64.b64encode(buf.getvalue()).decode("ascii")

    body = {
        "model": NANO_BANANA3_MODEL,
        "input": [
            {"type": "image", "data": b64_in, "mime_type": "image/png"},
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
    img_bytes = _extract_image_bytes(payload)
    out = Image.open(io.BytesIO(img_bytes)).convert("RGBA")
    out = _cleanup_sparse_alpha(out, threshold=16)
    if match_original_size and out.size != (orig_w, orig_h):
        out = out.resize((orig_w, orig_h), Image.Resampling.LANCZOS)
    return out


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
    key = unprotect_secret(api_key).strip()
    if not key:
        raise ValueError("Gemini API キーが設定されていません。")
    clean_prompt = (prompt or "").strip()
    if not clean_prompt:
        raise ValueError("編集プロンプトを入力してください。")

    size_opt = image_size.upper().strip()
    if size_opt not in VALID_IMAGE_SIZES:
        size_opt = "1K"

    orig_w, orig_h = image.size
    upload_limit = 2048 if size_opt == "2K" else 1536
    upload_img = _downscale_for_upload(image, upload_limit)
    buf = io.BytesIO()
    upload_img.convert("RGBA").save(buf, format="PNG")
    b64_in = base64.b64encode(buf.getvalue()).decode("ascii")

    body = {
        "model": NANO_BANANA3_MODEL,
        "input": [
            {"type": "image", "data": b64_in, "mime_type": "image/png"},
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
    img_bytes = _extract_image_bytes(payload)
    out = Image.open(io.BytesIO(img_bytes))
    out = out.convert("RGBA") if (out.mode == "RGBA" and out.getchannel("A").getextrema()[0] < 255) else out.convert("RGB")
    if match_original_size and out.size != (orig_w, orig_h):
        out = out.resize((orig_w, orig_h), Image.Resampling.LANCZOS)
    return out


def upscale_image_nano_banana3(
    image: Image.Image,
    api_key: str,
    *,
    target_size: str = "2K",
    timeout_sec: float = 180.0,
    cancel_event: threading.Event | None = None,
) -> Image.Image:
    """Direct high-resolution upscaling (2K / 4K) via Nano Banana 3 image_config.task='upscale' (#12)."""
    key = unprotect_secret(api_key).strip()
    if not key:
        raise ValueError("Gemini API キーが設定されていません。")

    size_opt = target_size.upper().strip()
    if size_opt not in ("2K", "4K"):
        size_opt = "2K"

    upload_img = _downscale_for_upload(image, 2048)
    buf = io.BytesIO()
    upload_img.convert("RGBA").save(buf, format="PNG")
    b64_in = base64.b64encode(buf.getvalue()).decode("ascii")

    # Per Nano Banana 3 spec: upscale passes image-only input, no text prompt, no aspect_ratio
    body = {
        "model": NANO_BANANA3_MODEL,
        "input": [
            {"type": "image", "data": b64_in, "mime_type": "image/png"},
        ],
        "response_modalities": ["image"],
        "generation_config": {
            "image_config": {"task": "upscale"},
        },
        "response_format": {
            "type": "image",
            "mime_type": "image/png",
            "image_size": size_opt,
        },
        "store": False,
    }

    payload = _post_interactions(body, key, timeout_sec=timeout_sec, cancel_event=cancel_event)
    img_bytes = _extract_image_bytes(payload)
    out = Image.open(io.BytesIO(img_bytes))
    if out.mode == "RGBA" and out.getchannel("A").getextrema()[0] < 255:
        return out.convert("RGBA")
    return out.convert("RGB")


def _extract_all_image_bytes(payload: dict) -> list[bytes]:
    """Extract all generated image blocks in order from an Interactions API JSON response."""
    results: list[bytes] = []
    steps = payload.get("steps")
    if isinstance(steps, list):
        for step in steps:
            if not isinstance(step, dict):
                continue
            content = step.get("content")
            if not isinstance(content, list):
                continue
            for block in content:
                if isinstance(block, dict) and block.get("type") == "image" and block.get("data"):
                    results.append(base64.b64decode(str(block["data"])))
    if not results:
        outputs = payload.get("outputs")
        if isinstance(outputs, list):
            for block in outputs:
                if isinstance(block, dict) and block.get("type") == "image" and block.get("data"):
                    results.append(base64.b64decode(str(block["data"])))
    if not results:
        err = payload.get("error")
        if isinstance(err, dict) and err.get("message"):
            raise RuntimeError(f"Nano Banana 3 エラー: {err['message']}")
        raise RuntimeError("Nano Banana 3 からレイヤー画像が返されませんでした。")
    return results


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
    key = unprotect_secret(api_key).strip()
    if not key:
        raise ValueError("Gemini API キーが設定されていません。")

    size_opt = image_size.upper().strip()
    if size_opt not in VALID_IMAGE_SIZES:
        size_opt = "1K"

    orig_w, orig_h = image.size
    upload_limit = 2048 if size_opt == "2K" else 1536
    upload_img = _downscale_for_upload(image, upload_limit)
    upload_mask = mask_l.convert("L").resize(upload_img.size, Image.Resampling.NEAREST)

    buf_img = io.BytesIO()
    upload_img.convert("RGBA").save(buf_img, format="PNG")
    b64_img = base64.b64encode(buf_img.getvalue()).decode("ascii")

    buf_mask = io.BytesIO()
    upload_mask.save(buf_mask, format="PNG")
    b64_mask = base64.b64encode(buf_mask.getvalue()).decode("ascii")

    clean_prompt = (prompt or "").strip() or (
        "Cleanly remove the masked object or area and seamlessly fill it in to match "
        "the surrounding background texture, lighting, and perspective."
    )

    body = {
        "model": NANO_BANANA3_MODEL,
        "input": [
            {
                "type": "image",
                "data": b64_img,
                "mime_type": "image/png",
                "annotations": [{"type": "image_metadata", "reference_type": "base_image"}],
            },
            {
                "type": "image",
                "data": b64_mask,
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
    img_bytes = _extract_image_bytes(payload)
    out = Image.open(io.BytesIO(img_bytes))
    out = out.convert("RGBA") if (out.mode == "RGBA" and out.getchannel("A").getextrema()[0] < 255) else out.convert("RGB")
    if match_original_size and out.size != (orig_w, orig_h):
        out = out.resize((orig_w, orig_h), Image.Resampling.LANCZOS)
    return out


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
    key = unprotect_secret(api_key).strip()
    if not key:
        raise ValueError("Gemini API キーが設定されていません。")

    size_opt = image_size.upper().strip()
    if size_opt not in VALID_IMAGE_SIZES:
        size_opt = "1K"

    orig_w, orig_h = image.size
    upload_limit = 2048 if size_opt == "2K" else 1536
    upload_img = _downscale_for_upload(image, upload_limit)
    buf = io.BytesIO()
    upload_img.convert("RGBA").save(buf, format="PNG")
    b64_in = base64.b64encode(buf.getvalue()).decode("ascii")

    body = {
        "model": NANO_BANANA3_MODEL,
        "input": [
            {"type": "image", "data": b64_in, "mime_type": "image/png"},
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
    layers: list[Image.Image] = []
    for idx, raw_bytes in enumerate(raw_list):
        im = Image.open(io.BytesIO(raw_bytes))
        if idx > 0 or (im.mode == "RGBA" and im.getchannel("A").getextrema()[0] < 255):
            im = _cleanup_sparse_alpha(im.convert("RGBA"), threshold=16)
        else:
            im = im.convert("RGB")
        if match_original_size and im.size != (orig_w, orig_h):
            im = im.resize((orig_w, orig_h), Image.Resampling.LANCZOS)
        layers.append(im)
    return layers


def translate_text_gemini(
    text: str,
    api_key: str,
    *,
    target_lang: str = "ja",
    timeout_sec: float = 45.0,
) -> str:
    """Translate OCR text into Japanese or English via Gemini 4 Hydrogen Interactions API (#26)."""
    key = unprotect_secret(api_key).strip()
    if not key:
        raise ValueError("Gemini API キーが設定されていません。")
    src = (text or "").strip()
    if not src:
        return ""
    lang_label = "natural Japanese" if target_lang == "ja" else "natural English"
    body = {
        "model": "gemini-4-hydrogen",
        "input": f"Translate the following text into {lang_label}. Output only the translation with no extra commentary:\n\n{src}",
        "store": False,
    }
    req = urllib.request.Request(
        "https://generativelanguage.googleapis.com/v1/interactions",
        data=json.dumps(body).encode("utf-8"),
        headers={
            "x-goog-api-key": key,
            "Content-Type": "application/json",
            "Api-Revision": API_REVISION,
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout_sec) as resp:
            payload = json.loads(resp.read().decode("utf-8", errors="replace"))
    except urllib.error.HTTPError as exc:
        err_body = ""
        try:
            err_body = exc.read().decode("utf-8", errors="replace")
        except Exception:
            pass
        raise RuntimeError(_format_http_error(exc.code, err_body)) from exc
    except Exception as exc:
        raise RuntimeError(f"翻訳エラー: {exc}") from exc

    texts: list[str] = []
    for step in payload.get("steps", []) or []:
        if not isinstance(step, dict) or step.get("type") != "model_output":
            continue
        for block in step.get("content", []) or []:
            if isinstance(block, dict) and block.get("type") == "text" and block.get("text"):
                texts.append(str(block["text"]))
    if not texts:
        raise RuntimeError("翻訳結果を取得できませんでした。")
    return "".join(texts).strip()
