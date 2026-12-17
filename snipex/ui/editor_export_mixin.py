from __future__ import annotations

import io
from pathlib import Path

import shiboken6
from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QApplication, QFileDialog, QMessageBox

from ..export_manager import compress_and_resize, save_image_auto
from .clipboard_utils import copy_encoded_image_to_clipboard
from .theme import pil_to_qpixmap


class EditorExportMixin:
    """Image export, compression preset copy, auto-save, and save-as handlers for EditorWindow."""

    def _flash_status_chip(self) -> None:
        """Briefly highlight the size status chip on copy/save completion (#28)."""
        if not hasattr(self, "_chip_size"):
            return
        self._chip_size.setStyleSheet(
            "background-color: rgba(56, 189, 248, 90); border: 1px solid rgba(125, 211, 252, 220); border-radius: 6px; padding: 1px 6px;"
        )

        def _clear() -> None:
            if shiboken6.isValid(self._chip_size):
                self._chip_size.setStyleSheet("")

        QTimer.singleShot(900, self, _clear)

    def copy_raw_image(self) -> None:
        img = self.current_image
        if img.mode == "RGBA":
            buf = io.BytesIO()
            img.save(buf, format="PNG", optimize=True)
            copy_encoded_image_to_clipboard(buf.getvalue(), ext="png", preview_image=img)
        else:
            QApplication.clipboard().setPixmap(pil_to_qpixmap(img))
        self._dirty_since_export = False
        self._update_dirty_indicator()
        self._flash_status_chip()
        self._toast("原寸画像をクリップボードにコピーしました")

    def _resolve_export_preset_for_alpha(self, preset: dict | None) -> tuple[dict | None, bool]:
        """Auto-fallback JPEG preset to PNG when image has RGBA transparency (#36)."""
        if not isinstance(preset, dict) or self.current_image.mode != "RGBA":
            return preset, False
        fmt = str(preset.get("format", "png")).lower().lstrip(".")
        if fmt in ("jpg", "jpeg"):
            adjusted = dict(preset)
            adjusted["format"] = "png"
            return adjusted, True
        return preset, False

    def copy_with_preset(self) -> None:
        preset_key = self.preset_combo.currentData()
        presets = self.config.get("export_presets", {})
        preset, alpha_swapped = self._resolve_export_preset_for_alpha(presets.get(preset_key, {}))
        self.config.set("active_export_preset", preset_key)

        try:
            data, resized, ext = compress_and_resize(
                self.current_image,
                max_edge=int((preset or {}).get("max_edge", 0)),
                fmt=str((preset or {}).get("format", "png")),
                max_mb=float((preset or {}).get("max_mb", 0.0)),
                quality=int((preset or {}).get("quality", 88)),
            )
            copy_encoded_image_to_clipboard(data, ext=ext, preview_image=resized)
        except Exception as exc:
            QMessageBox.warning(self, "圧縮コピーエラー", f"画像の書き出しに失敗しました:\n{exc}")
            return

        self._dirty_since_export = False
        self._update_dirty_indicator()
        self._flash_status_chip()
        kb = len(data) / 1024.0
        size_str = f"{kb:.1f} KB" if kb < 1024 else f"{kb / 1024.0:.2f} MB"
        note = " · 透過維持のためPNG出力" if alpha_swapped else ""
        self._toast(f"圧縮コピー完了: {resized.width}×{resized.height} ({ext.upper()}, {size_str}{note})")

    def save_auto(self) -> None:
        preset_key = self.preset_combo.currentData()
        if preset_key:
            self.config.set("active_export_preset", preset_key)
        presets = self.config.get("export_presets", {})
        preset, alpha_swapped = self._resolve_export_preset_for_alpha(presets.get(preset_key))
        try:
            out_path, data = save_image_auto(
                self.current_image,
                save_dir=self.config.get("save_dir"),
                pattern=self.config.get("filename_pattern", "{date}_{time}_{app}"),
                app_name=self.app_name,
                preset=preset,
                subfolder_mode=str(self.config.get("subfolder_mode", "none")),
            )
        except Exception as exc:
            QMessageBox.warning(self, "自動保存エラー", f"ファイルを保存できませんでした:\n{exc}")
            return
        self._last_saved_path = out_path
        self._dirty_since_export = False
        self._update_dirty_indicator()
        self._flash_status_chip()
        kb = len(data) / 1024.0
        note = " · 透過維持のためPNG出力" if alpha_swapped else ""
        self._toast(f"保存完了: {out_path.name} ({kb:.1f} KB{note})", action_text="開く", on_action=self.open_save_folder)

    def save_as(self) -> None:
        base_dir = (
            self._last_saved_path.parent
            if self._last_saved_path is not None
            else Path(str(self.config.get("last_save_dir", "") or self.config.get("save_dir", "")))
        )
        path_str, _ = QFileDialog.getSaveFileName(
            self,
            "名前を付けて保存",
            str(base_dir / f"{self.app_name}.png"),
            "PNG (*.png);;WebP (*.webp);;JPEG (*.jpg)",
        )
        if not path_str:
            return
        p = Path(path_str)
        ext = p.suffix.lstrip(".").lower() or "png"
        try:
            data, _img, _ext = compress_and_resize(self.current_image, fmt=ext, quality=90)
            p.write_bytes(data)
        except Exception as exc:
            QMessageBox.warning(self, "保存エラー", f"ファイルを保存できませんでした:\n{exc}")
            return
        self._last_saved_path = p
        self.config.set("last_save_dir", str(p.parent))
        self._dirty_since_export = False
        self._update_dirty_indicator()
        self._flash_status_chip()
        alpha_note = (
            "（透過部分は白背景で合成）"
            if self.current_image.mode == "RGBA" and ext in ("jpg", "jpeg")
            else ""
        )
        self._toast(f"保存完了: {p.name}{alpha_note}", action_text="開く", on_action=self.open_save_folder)
