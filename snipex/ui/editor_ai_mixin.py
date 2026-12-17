from __future__ import annotations

import threading
import time

from PIL import Image
import shiboken6
from PySide6.QtCore import QObject, QPoint, Signal
from PySide6.QtGui import QColor
from PySide6.QtWidgets import QColorDialog, QInputDialog, QMenu, QMessageBox

from ..ai_bg_remove import (
    decompose_layers_nano_banana3,
    edit_image_nano_banana3,
    edit_with_mask_nano_banana3,
    remove_background_nano_banana3,
    resolve_gemini_api_key,
    upscale_image_nano_banana3,
)
from .worker_utils import BackgroundTaskRunner


class _AiBgRemoveWorker(QObject):
    finished = Signal(object, str, float, str)  # (PIL.Image | list | None, error_message, elapsed_sec, label)

    def __init__(
        self,
        image: Image.Image,
        api_key: str,
        image_size: str = "1K",
        *,
        task: str = "bg_remove",
        prompt: str = "",
        mask_l: Image.Image | None = None,
    ) -> None:
        super().__init__()
        self._image = image.copy()
        self._api_key = api_key
        self._image_size = image_size
        self._task = task
        self._prompt = prompt
        self._mask_l = mask_l.copy() if mask_l is not None else None
        self.cancel_event = threading.Event()

    def run(self) -> None:
        t0 = time.monotonic()
        try:
            if self._task == "edit":
                out = edit_image_nano_banana3(
                    self._image,
                    self._api_key,
                    self._prompt,
                    image_size=self._image_size,
                    match_original_size=True,
                    cancel_event=self.cancel_event,
                )
                lbl = "AI編集 (Nano Banana 3)"
            elif self._task == "mask_edit" and self._mask_l is not None:
                out = edit_with_mask_nano_banana3(
                    self._image,
                    self._mask_l,
                    self._api_key,
                    self._prompt,
                    image_size=self._image_size,
                    match_original_size=True,
                    cancel_event=self.cancel_event,
                )
                lbl = "AIマスク消去/編集 (Nano Banana 3)"
            elif self._task == "decompose":
                out = decompose_layers_nano_banana3(
                    self._image,
                    self._api_key,
                    image_size=self._image_size,
                    match_original_size=True,
                    cancel_event=self.cancel_event,
                )
                lbl = "AIレイヤー分離 (Nano Banana 3)"
            elif self._task == "upscale":
                out = upscale_image_nano_banana3(
                    self._image,
                    self._api_key,
                    target_size=self._image_size,
                    cancel_event=self.cancel_event,
                )
                lbl = f"AI高解像度 ({self._image_size})"
            else:
                out = remove_background_nano_banana3(
                    self._image,
                    self._api_key,
                    image_size=self._image_size,
                    match_original_size=True,
                    cancel_event=self.cancel_event,
                )
                lbl = "AI背景透過 (Nano Banana 3)"
            self.finished.emit(out, "", time.monotonic() - t0, lbl)
        except Exception as exc:
            self.finished.emit(None, str(exc), time.monotonic() - t0, "")


class EditorAiMixin:
    """Nano Banana 3 AI processing & transparent backdrop replacement handlers for EditorWindow."""

    def _require_gemini_api_key(self) -> str | None:
        api_key = resolve_gemini_api_key(str(self.config.get("gemini_api_key", "")))
        if api_key:
            return api_key
        ans = QMessageBox.question(
            self,
            "Gemini API キー未設定",
            "Nano Banana 3 の AI 機能には Gemini API キー（Paid tier）が必要です。\n\n"
            "設定画面を開いて API キーを入力しますか？\n"
            "（環境変数 GEMINI_API_KEY を設定しても利用できます）",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        )
        if ans == QMessageBox.StandardButton.Yes:
            self.open_settings()
        return None

    def _set_ai_busy(self, busy: bool, status_text: str = "") -> None:
        if not hasattr(self, "_ai_btn_orig_texts"):
            self._ai_btn_orig_texts: dict[str, str] = {}
        for attr in ("btn_ai_bg_remove", "btn_ai_edit", "btn_ai_upscale", "btn_ai_mask", "btn_ai_layers"):
            btn = getattr(self, attr, None)
            if btn is not None and shiboken6.isValid(btn):
                if busy and attr not in self._ai_btn_orig_texts:
                    self._ai_btn_orig_texts[attr] = btn.text()
                btn.setEnabled(not busy)
                if not busy and attr in self._ai_btn_orig_texts:
                    btn.setText(self._ai_btn_orig_texts[attr])
        if busy and hasattr(self, "btn_ai_bg_remove") and shiboken6.isValid(self.btn_ai_bg_remove):
            self.btn_ai_bg_remove.setText("AI処理中...")
        if hasattr(self, "btn_ai_cancel") and shiboken6.isValid(self.btn_ai_cancel):
            self.btn_ai_cancel.setVisible(busy)
            self.btn_ai_cancel.setEnabled(busy)
            if busy:
                self.btn_ai_cancel.setText("AI処理を中断")
        if hasattr(self, "canvas") and shiboken6.isValid(self.canvas):
            self.canvas.set_ai_shimmer(busy)
        if busy:
            self.statusBar().showMessage(status_text, 0)
        else:
            self.statusBar().clearMessage()
        self._update_status()

    def cancel_ai_task(self) -> None:
        worker = getattr(self._ai_bg_runner, "worker", None)
        if worker is not None and hasattr(worker, "cancel_event"):
            worker.cancel_event.set()
            if hasattr(self, "btn_ai_cancel") and shiboken6.isValid(self.btn_ai_cancel):
                self.btn_ai_cancel.setEnabled(False)
                self.btn_ai_cancel.setText("中断中...")
            self.statusBar().showMessage("AI 処理を中断しています...", 0)

    def _start_ai_task(
        self,
        task: str,
        *,
        image_size: str,
        prompt: str = "",
        mask_l: Image.Image | None = None,
        status_text: str = "",
    ) -> None:
        if self._ai_bg_runner.is_running:
            return
        api_key = self._require_gemini_api_key()
        if not api_key:
            return
        self._set_ai_busy(True, status_text)
        worker = _AiBgRemoveWorker(
            self.doc.active_base_image,
            api_key,
            image_size=image_size,
            task=task,
            prompt=prompt,
            mask_l=mask_l,
        )
        BackgroundTaskRunner.connect_queued(worker.finished, self._on_ai_bg_finished)
        self._ai_bg_runner.start(worker)

    def _exit_ai_mask_mode(self) -> None:
        self.canvas.clear_ai_mask()
        self.select_tool("select")

    def run_ai_mask_edit(self) -> None:
        if self._ai_bg_runner.is_running:
            return
        if not self.canvas.has_ai_mask():
            self._toast("まず画像上の消去・変更したい範囲をブラシで塗ってください")
            return
        if not self._require_gemini_api_key():
            return
        mask_img = self.canvas.build_ai_mask_image(self.doc.active_base_image.size)
        prompt = self.ai_mask_prompt_edit.text().strip() if hasattr(self, "ai_mask_prompt_edit") else ""
        image_size = str(self.config.get("gemini_bg_image_size", "1K")).upper()
        self.canvas.clear_ai_mask()
        self.select_tool("select")
        self._start_ai_task(
            "mask_edit",
            image_size=image_size,
            prompt=prompt,
            mask_l=mask_img,
            status_text="Nano Banana 3 でマスク領域を処理中...",
        )

    def run_ai_decompose_layers(self) -> None:
        image_size = str(self.config.get("gemini_bg_image_size", "1K")).upper()
        self._start_ai_task(
            "decompose",
            image_size=image_size,
            status_text="Nano Banana 3 で背景・前景レイヤーを分解中（数十秒かかります）...",
        )

    def run_ai_bg_remove(self) -> None:
        image_size = str(self.config.get("gemini_bg_image_size", "1K")).upper()
        self._start_ai_task("bg_remove", image_size=image_size, status_text="Nano Banana 3 で背景を自動透過しています...")

    def run_ai_edit(self) -> None:
        if self._ai_bg_runner.is_running:
            return
        if not self._require_gemini_api_key():
            return
        prompt, ok = QInputDialog.getMultiLineText(
            self,
            "AI 画像編集 (Nano Banana 3)",
            "編集内容を入力してください（例: 右上のロゴを消して / 背景をぼかしたスタジオ風に）:",
        )
        if not ok or not prompt.strip():
            return
        image_size = str(self.config.get("gemini_bg_image_size", "1K")).upper()
        self._start_ai_task("edit", image_size=image_size, prompt=prompt.strip(), status_text="Nano Banana 3 で画像を編集中...")

    def run_ai_upscale(self) -> None:
        if self._ai_bg_runner.is_running:
            return
        menu = QMenu(self)
        act_2k = menu.addAction("2K へ高解像度化 (高速・おすすめ)")
        act_4k = menu.addAction("4K へ高解像度化 (超高精細)")
        chosen = menu.exec(self.btn_ai_upscale.mapToGlobal(QPoint(0, self.btn_ai_upscale.height() + 2)))
        if chosen == act_2k:
            self._start_ai_task("upscale", image_size="2K", status_text="Nano Banana 3 で 2K 高解像度化中...")
        elif chosen == act_4k:
            self._start_ai_task("upscale", image_size="4K", status_text="Nano Banana 3 で 4K 高解像度化中...")

    def open_bg_fill_menu(self) -> None:
        menu = QMenu(self)
        for lbl, hex_col in (
            ("単色: ホワイト (#FFFFFF)", "#FFFFFF"),
            ("単色: ダーク (#0F172A)", "#0F172A"),
            ("単色: スカイブルー (#0EA5E9)", "#0EA5E9"),
            ("単色: グリーンバック (#22C55E)", "#22C55E"),
        ):
            act = menu.addAction(lbl)
            act.triggered.connect(lambda _c=False, h=hex_col: self._apply_bg_fill("solid", color=h))
        act_custom = menu.addAction("単色: カスタム色を選択...")
        act_custom.triggered.connect(self._pick_bg_fill_color)
        menu.addSeparator()
        for gname in ("Lavender", "Ocean", "Sunset", "Emerald", "Slate"):
            act_g = menu.addAction(f"グラデーション: {gname}")
            act_g.triggered.connect(lambda _c=False, g=gname: self._apply_bg_fill("gradient", gradient=g))
        menu.addSeparator()
        act_clear = menu.addAction("背景差し替えを解除（透過に戻す）")
        act_clear.triggered.connect(lambda: self._apply_bg_fill("none"))
        anchor = getattr(self, "btn_bg_fill", self)
        menu.exec(anchor.mapToGlobal(QPoint(0, anchor.height() + 2)))

    def _pick_bg_fill_color(self) -> None:
        col = QColorDialog.getColor(QColor(self.doc.state.bg_fill_color), self, "差し替え背景色を選択")
        if col.isValid():
            self._apply_bg_fill("solid", color=col.name().upper())

    def _apply_bg_fill(self, mode: str, *, color: str | None = None, gradient: str | None = None) -> None:
        if self.doc.set_bg_fill(mode, color=color, gradient=gradient):
            self._refresh_canvas()
            msg = "背景差し替えを解除しました" if mode == "none" else "透過画像の背景を差し替えました（Ctrl+Z で元に戻せます）"
            self._toast(msg)

    def _on_ai_bg_finished(self, result_img, err_msg: str, elapsed_sec: float = 0.0, label: str = "") -> None:
        self._ai_bg_runner.cleanup()
        self._set_ai_busy(False)
        if err_msg:
            if "キャンセル" not in err_msg:
                QMessageBox.warning(self, "AI 処理エラー", err_msg)
            return
        if isinstance(result_img, list):
            for idx, layer_img in enumerate(result_img):
                tag = "背景" if idx == 0 else f"前景{idx}"
                self._spawn_child_editor(layer_img, f"{self.app_name}_{tag}")
            sec_txt = f" ({elapsed_sec:.1f}秒)" if elapsed_sec > 0 else ""
            self._toast(f"レイヤー分離完了: {len(result_img)} 枚のレイヤーを新規エディタで開きました{sec_txt}")
        elif result_img is not None:
            self.doc.apply_ai_background_removal(result_img, label=label or "AI処理 (Nano Banana 3)")
            self._refresh_canvas()
            sec_txt = f" ({elapsed_sec:.1f}秒)" if elapsed_sec > 0 else ""
            self._toast(f"{label or 'AI処理'}を適用しました{sec_txt}（Ctrl+Zで元に戻せます）")
