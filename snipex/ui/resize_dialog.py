from __future__ import annotations

from PIL import Image
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from .theme import enable_clear_window, fade_in_dialog


class ResizeImageDialog(QDialog):
    """Interactive image resize dialog with aspect lock, % presets, SNS sizes, and resampling (#11)."""

    def __init__(self, orig_w: int, orig_h: int, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._orig_w = max(1, int(orig_w))
        self._orig_h = max(1, int(orig_h))
        self._aspect = self._orig_w / float(self._orig_h)

        self.setWindowTitle("画像サイズ変更 (リサイズ)")
        self.resize(390, 270)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(16, 14, 16, 14)
        lay.setSpacing(10)

        lbl_cur = QLabel(f"現在のサイズ: {self._orig_w} × {self._orig_h} px")
        lbl_cur.setObjectName("mutedLabel")
        lay.addWidget(lbl_cur)

        form = QFormLayout()
        form.setSpacing(8)

        self.w_spin = QSpinBox()
        self.w_spin.setRange(16, 16000)
        self.w_spin.setSuffix(" px")
        self.w_spin.setValue(self._orig_w)
        self.w_spin.valueChanged.connect(self._on_w_changed)

        self.h_spin = QSpinBox()
        self.h_spin.setRange(16, 16000)
        self.h_spin.setSuffix(" px")
        self.h_spin.setValue(self._orig_h)
        self.h_spin.valueChanged.connect(self._on_h_changed)

        self.lock_chk = QCheckBox("縦横比を維持する")
        self.lock_chk.setChecked(True)

        self.resample_combo = QComboBox()
        self.resample_combo.addItem("Lanczos (写真・高画質)", Image.Resampling.LANCZOS)
        self.resample_combo.addItem("Bicubic (標準・滑らか)", Image.Resampling.BICUBIC)
        self.resample_combo.addItem("Nearest (ドット絵・くっきり)", Image.Resampling.NEAREST)

        form.addRow("幅 (W):", self.w_spin)
        form.addRow("高さ (H):", self.h_spin)
        form.addRow("", self.lock_chk)
        form.addRow("補間方式:", self.resample_combo)
        lay.addLayout(form)

        # Quick percentage row
        pct_row = QHBoxLayout()
        pct_row.setSpacing(4)
        for pct in (25, 50, 75, 150, 200):
            b = QPushButton(f"{pct}%")
            b.setObjectName("compactBtn")
            b.setFixedHeight(24)
            b.clicked.connect(lambda _c=False, p=pct: self._apply_percent(p))
            pct_row.addWidget(b)
        lay.addLayout(pct_row)

        # Quick standard sizes row
        std_row = QHBoxLayout()
        std_row.setSpacing(4)
        for lbl, tw, th in (("1920×1080", 1920, 1080), ("1280×720", 1280, 720), ("1080×1080", 1080, 1080)):
            b = QPushButton(lbl)
            b.setObjectName("compactBtn")
            b.setFixedHeight(24)
            b.clicked.connect(lambda _c=False, w=tw, h=th: self._apply_fixed(w, h))
            std_row.addWidget(b)
        lay.addLayout(std_row)

        btn_row = QHBoxLayout()
        btn_row.addStretch()
        btn_cancel = QPushButton("キャンセル")
        btn_cancel.clicked.connect(self.reject)
        btn_ok = QPushButton("リサイズ適用")
        btn_ok.setObjectName("primaryBtn")
        btn_ok.clicked.connect(self.accept)
        btn_row.addWidget(btn_cancel)
        btn_row.addWidget(btn_ok)
        lay.addLayout(btn_row)

        enable_clear_window(self, mode="acrylic")
        fade_in_dialog(self)

    def _on_w_changed(self, w: int) -> None:
        if not self.lock_chk.isChecked():
            return
        new_h = max(16, int(round(w / self._aspect)))
        self.h_spin.blockSignals(True)
        self.h_spin.setValue(new_h)
        self.h_spin.blockSignals(False)

    def _on_h_changed(self, h: int) -> None:
        if not self.lock_chk.isChecked():
            return
        new_w = max(16, int(round(h * self._aspect)))
        self.w_spin.blockSignals(True)
        self.w_spin.setValue(new_w)
        self.w_spin.blockSignals(False)

    def _apply_percent(self, pct: int) -> None:
        w = max(16, int(round(self._orig_w * pct / 100.0)))
        h = max(16, int(round(self._orig_h * pct / 100.0)))
        self.w_spin.blockSignals(True)
        self.h_spin.blockSignals(True)
        self.w_spin.setValue(w)
        self.h_spin.setValue(h)
        self.w_spin.blockSignals(False)
        self.h_spin.blockSignals(False)

    def _apply_fixed(self, w: int, h: int) -> None:
        self.lock_chk.setChecked(False)
        self.w_spin.setValue(w)
        self.h_spin.setValue(h)

    def selected_result(self) -> tuple[int, int, Image.Resampling]:
        return (
            int(self.w_spin.value()),
            int(self.h_spin.value()),
            self.resample_combo.currentData() or Image.Resampling.LANCZOS,
        )
