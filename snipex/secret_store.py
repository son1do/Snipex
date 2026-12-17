from __future__ import annotations

import base64
import ctypes
from ctypes import wintypes

_DPAPI_PREFIX = "dpapi:"


class _DATA_BLOB(ctypes.Structure):
    _fields_ = [
        ("cbData", wintypes.DWORD),
        ("pbData", ctypes.POINTER(ctypes.c_char)),
    ]


def _dpapi_available() -> bool:
    return hasattr(ctypes, "windll") and hasattr(ctypes.windll, "crypt32")


def protect_secret(plaintext: str) -> str:
    """Encrypt a secret string with Windows DPAPI (CurrentUser scope) (#31)."""
    text = (plaintext or "").strip()
    if not text:
        return ""
    if text.startswith(_DPAPI_PREFIX):
        return text
    if not _dpapi_available():
        return text
    try:
        raw = text.encode("utf-8")
        in_buf = ctypes.create_string_buffer(raw, len(raw))
        in_blob = _DATA_BLOB(len(raw), in_buf)
        out_blob = _DATA_BLOB()
        ok = ctypes.windll.crypt32.CryptProtectData(
            ctypes.byref(in_blob),
            "SnipexSecret",
            None,
            None,
            None,
            0x01,  # CRYPTPROTECT_UI_FORBIDDEN
            ctypes.byref(out_blob),
        )
        if not ok:
            return text
        try:
            enc = ctypes.string_at(out_blob.pbData, out_blob.cbData)
            return _DPAPI_PREFIX + base64.b64encode(enc).decode("ascii")
        finally:
            ctypes.windll.kernel32.LocalFree(out_blob.pbData)
    except Exception:
        return text


def unprotect_secret(stored: str | None) -> str:
    """Decrypt a DPAPI-protected secret string, passing legacy plaintext through (#31)."""
    text = (stored or "").strip()
    if not text:
        return ""
    if not text.startswith(_DPAPI_PREFIX):
        return text
    if not _dpapi_available():
        return ""
    try:
        enc = base64.b64decode(text[len(_DPAPI_PREFIX) :])
        in_buf = ctypes.create_string_buffer(enc, len(enc))
        in_blob = _DATA_BLOB(len(enc), in_buf)
        out_blob = _DATA_BLOB()
        ok = ctypes.windll.crypt32.CryptUnprotectData(
            ctypes.byref(in_blob),
            None,
            None,
            None,
            None,
            0x01,  # CRYPTPROTECT_UI_FORBIDDEN
            ctypes.byref(out_blob),
        )
        if not ok:
            return ""
        try:
            dec = ctypes.string_at(out_blob.pbData, out_blob.cbData)
            return dec.decode("utf-8", errors="replace").strip()
        finally:
            ctypes.windll.kernel32.LocalFree(out_blob.pbData)
    except Exception:
        return ""
