from __future__ import annotations

import copy
import json
import os
from pathlib import Path
from typing import Any


def get_config_dir() -> Path:
    appdata = os.environ.get("APPDATA")
    if appdata:
        base = Path(appdata) / "Snipex"
    else:
        base = Path.home() / ".snipex"
    base.mkdir(parents=True, exist_ok=True)
    return base


def get_default_save_dir() -> str:
    pictures = Path.home() / "Pictures" / "Snipex"
    return str(pictures)


DEFAULT_CONFIG: dict[str, Any] = {
    "save_dir": get_default_save_dir(),
    "filename_pattern": "{date}_{time}_{app}",
    "subfolder_mode": "none",  # "none" | "monthly" | "app"
    "default_format": "png",
    "last_region": None,  # {"x": int, "y": int, "w": int, "h": int}
    "delay_seconds": 3,
    "scroll_max_pages": 25,
    "scroll_delay_ms": 280,
    "scroll_wheel_clicks": -5,
    "scroll_auto_focus": True,
    "record_duration_sec": 8,
    "record_fps": 10,
    "record_format": "webp",  # "webp" | "gif" | "mp4"
    "replay_monitor": "all",  # "all" | "monitor:1" | "monitor:2" ...
    "replay_duration_sec": 300,  # 5 minutes default (30..1800)
    "replay_fps": 30,
    "replay_audio_enabled": True,
    "replay_audio_device": "auto",
    "replay_ffmpeg_path": "",
    "ui_tone": "clear_dark",  # "clear_dark" | "frost_light" | "crystal_blue"
    "launcher_dock_mode": False,
    "confirm_unsaved_close": True,
    "ocr_language": "auto",  # "auto" | "ja-JP" | "en-US"
    "editor_inspector_open": True,
    "editor_auto_fit": False,
    "editor_collapsed_sections": [],
    "editor_default_color": "#FF3B30",
    "editor_default_width": 4,
    "editor_default_font_size": 20,
    "editor_text_outline": True,
    "editor_default_intensity": 12,
    "watermark_text": "@Snipex",
    "custom_gradient_colors": ["#0EA5E9", "#8B5CF6"],
    "editor_style_presets": {
        "photo_vivid": {
            "label": "写真: 鮮やかビビッド (風景・SS向け)",
            "auto_enhance": True,
            "brightness": 1.04,
            "contrast": 1.12,
            "saturation": 1.32,
            "sharpness": 1.35,
            "temperature": 0.08,
            "highlights": -0.1,
            "shadows": 0.18,
            "vignette": 0.18,
            "frame_enabled": False,
        },
        "photo_film": {
            "label": "写真: シネマティック・フィルム",
            "auto_enhance": False,
            "brightness": 0.96,
            "contrast": 1.16,
            "saturation": 0.82,
            "sharpness": 1.10,
            "temperature": 0.14,
            "tint": -0.06,
            "shadows": 0.12,
            "vignette": 0.38,
            "grain": 0.28,
            "fade": 0.34,
            "frame_enabled": False,
        },
        "photo_airy": {
            "label": "写真: ふんわりハイキー (明るく透明感)",
            "auto_enhance": False,
            "brightness": 1.12,
            "contrast": 0.92,
            "saturation": 0.94,
            "sharpness": 0.95,
            "temperature": -0.08,
            "highlights": 0.15,
            "shadows": 0.32,
            "fade": 0.22,
            "frame_enabled": False,
        },
        "photo_dramatic": {
            "label": "写真: ドラマチックHDR (くっきり重厚)",
            "auto_enhance": True,
            "brightness": 0.98,
            "contrast": 1.24,
            "saturation": 1.16,
            "sharpness": 1.65,
            "highlights": -0.28,
            "shadows": 0.26,
            "vignette": 0.42,
            "frame_enabled": False,
        },
        "photo_mono": {
            "label": "写真: モノクロ・ハイコントラスト",
            "auto_enhance": False,
            "brightness": 1.02,
            "contrast": 1.26,
            "saturation": 0.0,
            "sharpness": 1.30,
            "clarity": 0.25,
            "vignette": 0.32,
            "grain": 0.24,
            "fade": 0.16,
            "frame_enabled": False,
        },
        "heisei_puri": {
            "label": "ギャル: 平成プリ (白肌ピンク盛り)",
            "auto_enhance": False,
            "brightness": 1.16,
            "contrast": 0.94,
            "saturation": 1.08,
            "sharpness": 0.92,
            "temperature": -0.04,
            "tint": 0.26,
            "highlights": 0.20,
            "shadows": 0.34,
            "bloom": 0.42,
            "soft_glamour": 0.58,
            "deco_overlay_mode": "sparkle",
            "deco_overlay_strength": 0.55,
            "frame_enabled": False,
        },
        "yumekawa_pastel": {
            "label": "ギャル: 夢かわパステル (ハートボケ)",
            "auto_enhance": False,
            "brightness": 1.14,
            "contrast": 0.88,
            "saturation": 1.12,
            "sharpness": 0.95,
            "temperature": -0.10,
            "tint": 0.32,
            "shadows": 0.30,
            "fade": 0.26,
            "bloom": 0.35,
            "soft_glamour": 0.45,
            "deco_overlay_mode": "pastel_dream",
            "deco_overlay_strength": 0.62,
            "frame_enabled": False,
        },
        "y2k_cyber_pink": {
            "label": "ギャル: Y2K サイバーピンク",
            "auto_enhance": True,
            "brightness": 1.04,
            "contrast": 1.20,
            "saturation": 1.26,
            "sharpness": 1.35,
            "temperature": -0.18,
            "tint": 0.34,
            "vibrance": 0.32,
            "clarity": 0.24,
            "bloom": 0.32,
            "deco_overlay_mode": "sparkle",
            "deco_overlay_strength": 0.72,
            "frame_enabled": False,
        },
        "gal_cheki": {
            "label": "ギャル: ふわ盛れチェキ風",
            "auto_enhance": False,
            "brightness": 1.10,
            "contrast": 0.96,
            "saturation": 0.96,
            "sharpness": 0.96,
            "temperature": 0.14,
            "tint": 0.14,
            "shadows": 0.24,
            "grain": 0.18,
            "fade": 0.24,
            "bloom": 0.24,
            "soft_glamour": 0.42,
            "frame_enabled": False,
        },
        "photo_teal_orange": {
            "label": "写真: ティール＆オレンジ (映画調)",
            "auto_enhance": False,
            "brightness": 0.98,
            "contrast": 1.18,
            "saturation": 1.08,
            "sharpness": 1.18,
            "temperature": 0.16,
            "tint": -0.14,
            "highlights": -0.14,
            "shadows": 0.14,
            "vibrance": 0.28,
            "clarity": 0.26,
            "dehaze": 0.12,
            "vignette": 0.34,
            "frame_enabled": False,
        },
        "photo_kodak_warm": {
            "label": "写真: フィルム・ゴールド (暖色ノスタルジー)",
            "auto_enhance": False,
            "brightness": 1.02,
            "contrast": 1.08,
            "saturation": 1.04,
            "sharpness": 1.05,
            "temperature": 0.26,
            "tint": 0.04,
            "shadows": 0.18,
            "vibrance": 0.18,
            "bloom": 0.18,
            "vignette": 0.24,
            "grain": 0.26,
            "fade": 0.26,
            "frame_enabled": False,
        },
        "photo_fuji_cool": {
            "label": "写真: フィルム・エメラルド (透明感ブルー)",
            "auto_enhance": False,
            "brightness": 1.03,
            "contrast": 1.06,
            "saturation": 0.96,
            "sharpness": 1.12,
            "temperature": -0.22,
            "tint": -0.12,
            "highlights": -0.08,
            "shadows": 0.22,
            "vibrance": 0.24,
            "clarity": 0.12,
            "fade": 0.14,
            "frame_enabled": False,
        },
        "photo_portrait_soft": {
            "label": "写真: ポートレート・ソフト (美肌・ふんわり)",
            "auto_enhance": False,
            "brightness": 1.06,
            "contrast": 0.96,
            "saturation": 0.98,
            "sharpness": 0.95,
            "temperature": 0.08,
            "tint": 0.06,
            "highlights": 0.08,
            "shadows": 0.26,
            "vibrance": 0.18,
            "clarity": -0.24,
            "bloom": 0.26,
            "fade": 0.12,
            "frame_enabled": False,
        },
        "photo_night_neon": {
            "label": "写真: 夜景・ネオンブルーム (光のにじみ)",
            "auto_enhance": False,
            "brightness": 0.96,
            "contrast": 1.20,
            "saturation": 1.14,
            "sharpness": 1.22,
            "temperature": -0.16,
            "tint": 0.16,
            "highlights": 0.12,
            "shadows": 0.16,
            "vibrance": 0.36,
            "clarity": 0.18,
            "dehaze": 0.24,
            "bloom": 0.48,
            "vignette": 0.36,
            "frame_enabled": False,
        },
        "photo_sunset_golden": {
            "label": "写真: ゴールデンアワー (夕焼け暖光)",
            "auto_enhance": False,
            "brightness": 1.02,
            "contrast": 1.10,
            "saturation": 1.12,
            "sharpness": 1.12,
            "temperature": 0.34,
            "tint": 0.08,
            "highlights": -0.16,
            "shadows": 0.22,
            "vibrance": 0.28,
            "bloom": 0.30,
            "vignette": 0.22,
            "frame_enabled": False,
        },
        "photo_clear_landscape": {
            "label": "写真: くっきり風景 (かすみ除去＋明瞭度)",
            "auto_enhance": True,
            "brightness": 1.02,
            "contrast": 1.10,
            "saturation": 1.08,
            "sharpness": 1.38,
            "highlights": -0.22,
            "shadows": 0.24,
            "vibrance": 0.34,
            "clarity": 0.38,
            "dehaze": 0.36,
            "vignette": 0.14,
            "frame_enabled": False,
        },
        "photo_pastel_dream": {
            "label": "写真: パステル・ドリーミー (淡色＋グロー)",
            "auto_enhance": False,
            "brightness": 1.09,
            "contrast": 0.90,
            "saturation": 0.88,
            "sharpness": 0.92,
            "temperature": 0.06,
            "tint": 0.10,
            "shadows": 0.30,
            "vibrance": 0.16,
            "clarity": -0.20,
            "dehaze": -0.16,
            "bloom": 0.42,
            "fade": 0.28,
            "frame_enabled": False,
        },
        "photo_vintage_sepia": {
            "label": "写真: ヴィンテージ・セピア (クラシック)",
            "auto_enhance": False,
            "brightness": 0.98,
            "contrast": 1.12,
            "saturation": 0.35,
            "sharpness": 1.08,
            "temperature": 0.44,
            "tint": 0.04,
            "vignette": 0.42,
            "grain": 0.32,
            "fade": 0.34,
            "frame_enabled": False,
        },
    },
    "window_geometries": {},
    "ng_words": ["password", "secret", "token", "社内秘", "社外秘"],
    "redact_mode": "mosaic",  # "mosaic" | "blur" | "black"
    "redact_patterns": {
        "email": True,
        "ip": True,
        "api_key": True,
        "phone": False,
        "ng_words": True,
    },
    "active_export_preset": "discord_8mb",
    "export_presets": {
        "discord_8mb": {
            "label": "Discord 最適化 (長辺1920px / WebP / 8MB以下)",
            "max_edge": 1920,
            "format": "webp",
            "max_mb": 8.0,
            "quality": 88,
        },
        "web_1920": {
            "label": "Web用 (長辺1920px / WebP / 2MB以下)",
            "max_edge": 1920,
            "format": "webp",
            "max_mb": 2.0,
            "quality": 85,
        },
        "compact_1mb": {
            "label": "軽量シェア (長辺1280px / JPG / 1MB以下)",
            "max_edge": 1280,
            "format": "jpg",
            "max_mb": 1.0,
            "quality": 82,
        },
        "lossless_png": {
            "label": "高品質 PNG (原寸・無圧縮)",
            "max_edge": 0,
            "format": "png",
            "max_mb": 0.0,
            "quality": 95,
        },
    },
    "annotation_presets": [
        {
            "key": "1",
            "name": "赤太字テキスト",
            "tool": "text",
            "color": "#FF3B30",
            "width": 3,
            "font_size": 20,
            "bold": True,
        },
        {
            "key": "2",
            "name": "強調赤矢印",
            "tool": "arrow",
            "color": "#FF3B30",
            "width": 4,
            "font_size": 16,
            "bold": True,
        },
        {
            "key": "3",
            "name": "注目イエロー枠",
            "tool": "rect",
            "color": "#FFCC00",
            "width": 3,
            "font_size": 16,
            "bold": True,
        },
        {
            "key": "4",
            "name": "解説ブルーテキスト",
            "tool": "text",
            "color": "#0A84FF",
            "width": 2,
            "font_size": 18,
            "bold": True,
        },
        {
            "key": "5",
            "name": "OKグリーン矢印",
            "tool": "arrow",
            "color": "#34C759",
            "width": 4,
            "font_size": 16,
            "bold": True,
        },
    ],
    "hotkeys": {
        "capture": "Ctrl+Shift+S",
        "repeat_last": "Ctrl+Shift+R",
        "scroll_capture": "Ctrl+Shift+L",
        "ocr_capture": "Ctrl+Shift+O",
        "qr_capture": "Ctrl+Shift+Q",
        "save_replay": "Ctrl+Shift+F10",
    },
    "gemini_api_key": "",
    "gemini_bg_image_size": "1K",
}


class ConfigManager:
    def __init__(self, config_path: Path | None = None) -> None:
        self.path = config_path or (get_config_dir() / "config.json")
        self.data: dict[str, Any] = copy.deepcopy(DEFAULT_CONFIG)
        self.load()

    def load(self) -> None:
        if not self.path.exists():
            return
        try:
            with self.path.open("r", encoding="utf-8") as f:
                loaded = json.load(f)
            if isinstance(loaded, dict):
                self._deep_merge(self.data, loaded)
                presets = self.data.get("editor_style_presets")
                if isinstance(presets, dict):
                    for legacy_key in ("sns_blur_169", "clean_doc"):
                        presets.pop(legacy_key, None)
        except Exception:
            pass

    def save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp_path = self.path.with_suffix(self.path.suffix + ".tmp")
        with tmp_path.open("w", encoding="utf-8") as f:
            json.dump(self.data, f, ensure_ascii=False, indent=2)
            f.flush()
            try:
                os.fsync(f.fileno())
            except OSError:
                pass
        os.replace(tmp_path, self.path)

    def get(self, key: str, default: Any = None) -> Any:
        return self.data.get(key, default)

    def set(self, key: str, value: Any, auto_save: bool = True) -> None:
        self.data[key] = value
        if auto_save:
            self.save()

    @staticmethod
    def _deep_merge(base: dict[str, Any], override: dict[str, Any]) -> None:
        for k, v in override.items():
            if isinstance(v, dict) and isinstance(base.get(k), dict):
                ConfigManager._deep_merge(base[k], v)
            else:
                base[k] = v
