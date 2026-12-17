from __future__ import annotations

from collections.abc import Callable

import shiboken6
from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import (
    QDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from .theme import enable_clear_window, fade_in_dialog


class HistoryListView(QWidget):
    """Reusable capture history list with live search, reopen, copy, and delete buttons."""

    def __init__(
        self,
        get_entries: Callable[[], list[dict]],
        on_open: Callable[[int], None],
        on_copy: Callable[[int, QWidget, QPushButton], None],
        on_delete: Callable[[int], None],
        *,
        compact: bool = True,
        search_edit: QLineEdit | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._get_entries = get_entries
        self._on_open = on_open
        self._on_copy = on_copy
        self._on_delete = on_delete
        self._compact = compact
        self._external_search = search_edit

        self.setStyleSheet("background: transparent;")
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(6 if not compact else 4)

        if search_edit is None:
            self.search_edit = QLineEdit()
            self.search_edit.setPlaceholderText("アプリ名・時刻で絞り込み...")
            self.search_edit.setFixedHeight(26)
            root.addWidget(self.search_edit)
        else:
            self.search_edit = search_edit
        self.search_edit.textChanged.connect(lambda _t: self.refresh())

        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.scroll.setStyleSheet("background: transparent;")
        if compact:
            self.scroll.setFixedHeight(148)

        self._host = QWidget()
        self._host.setStyleSheet("background: transparent;")
        self._list_lay = QVBoxLayout(self._host)
        self._list_lay.setContentsMargins(0, 0, 0, 0)
        self._list_lay.setSpacing(4 if compact else 5)
        self._list_lay.addStretch()
        self.scroll.setWidget(self._host)
        root.addWidget(self.scroll, 1)

    def refresh(self) -> None:
        while self._list_lay.count() > 0:
            it = self._list_lay.takeAt(0)
            w = it.widget()
            if w is not None:
                w.deleteLater()

        entries = self._get_entries()
        query = self.search_edit.text().strip().lower()
        filtered = [
            (idx, e)
            for idx, e in enumerate(entries)
            if not query or query in str(e.get("app", "")).lower() or query in str(e.get("time", "")).lower()
        ]

        if not filtered:
            empty = QLabel("一致する撮影履歴がありません" if query else "まだ撮影履歴がありません")
            empty.setAlignment(Qt.AlignmentFlag.AlignCenter)
            empty.setObjectName("mutedLabel")
            empty.setStyleSheet(
                "color: #64748b; font-size: 11px; padding: 18px;"
                if self._compact
                else "color: #94a3b8; font-size: 12px; padding: 28px;"
            )
            self._list_lay.addWidget(empty)
            self._list_lay.addStretch()
            return

        thumb_w, thumb_h = (56, 36) if self._compact else (64, 40)
        btn_h = 24 if self._compact else 26
        pad_x, pad_y = (6, 4) if self._compact else (8, 6)
        info_fs = "11px" if self._compact else "11.5px"

        for idx, entry in filtered:
            row_card = QFrame()
            row_card.setObjectName("historyRowCard")
            rl = QHBoxLayout(row_card)
            rl.setContentsMargins(pad_x, pad_y, pad_x, pad_y)
            rl.setSpacing(6)

            th_lbl = QLabel()
            th_lbl.setFixedSize(thumb_w, thumb_h)
            th_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
            th_lbl.setPixmap(
                entry["thumb"].scaled(
                    thumb_w,
                    thumb_h,
                    Qt.AspectRatioMode.KeepAspectRatio,
                    Qt.TransformationMode.SmoothTransformation,
                )
            )
            th_lbl.setStyleSheet("border: none; background: rgba(0,0,0,70); border-radius: 4px;")
            rl.addWidget(th_lbl)

            info_lbl = QLabel(
                f"<b>{entry['app']}</b><br><span style='color:#94a3b8;'>{entry['time']} · {entry['size']}</span>"
            )
            info_lbl.setStyleSheet(f"border: none; background: transparent; font-size: {info_fs};")
            rl.addWidget(info_lbl, 1)

            btn_open = QPushButton("編集")
            if not self._compact:
                btn_open.setObjectName("primaryBtn")
            else:
                btn_open.setObjectName("compactBtn")
            btn_open.setFixedHeight(btn_h)
            btn_open.clicked.connect(lambda _c=False, i=idx: self._on_open(i))
            rl.addWidget(btn_open)

            btn_copy = QPushButton("コピー")
            btn_copy.setObjectName("compactBtn")
            btn_copy.setFixedHeight(btn_h)
            btn_copy.clicked.connect(lambda _c=False, i=idx, b=btn_copy: self._on_copy(i, self.window(), b))
            rl.addWidget(btn_copy)

            btn_del = QPushButton("×")
            btn_del.setObjectName("compactBtn")
            btn_del.setFixedSize(22 if self._compact else 24, btn_h)
            btn_del.setToolTip("この履歴を削除")
            btn_del.clicked.connect(lambda _c=False, i=idx: self._handle_delete(i))
            rl.addWidget(btn_del)

            self._list_lay.addWidget(row_card)

        self._list_lay.addStretch()

    def _handle_delete(self, idx: int) -> None:
        self._on_delete(idx)
        self.refresh()


class HistoryDialog(QDialog):
    """Modal history browser launched from EditorWindow or tray."""

    def __init__(
        self,
        get_entries: Callable[[], list[dict]],
        on_open: Callable[[int], None],
        on_copy: Callable[[int, QWidget, QPushButton], None],
        on_delete: Callable[[int], None],
        on_clear: Callable[[], None],
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._get_entries = get_entries
        self._on_open = on_open
        self._on_delete = on_delete
        self._on_clear = on_clear

        self.resize(460, 420)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(12, 10, 12, 10)
        lay.setSpacing(8)

        hdr = QHBoxLayout()
        self._hdr_lbl = QLabel()
        self._hdr_lbl.setObjectName("sectionTitle")
        hdr.addWidget(self._hdr_lbl)
        hdr.addStretch()

        btn_clear = QPushButton("履歴クリア")
        btn_clear.setObjectName("compactBtn")
        btn_clear.setFixedHeight(24)
        btn_clear.clicked.connect(self._handle_clear)
        hdr.addWidget(btn_clear)
        lay.addLayout(hdr)

        self.list_view = HistoryListView(
            get_entries=get_entries,
            on_open=self._handle_open,
            on_copy=on_copy,
            on_delete=self._handle_delete,
            compact=False,
            parent=self,
        )
        lay.addWidget(self.list_view, 1)

        btn_close = QPushButton("閉じる")
        btn_close.clicked.connect(self.accept)
        foot = QHBoxLayout()
        foot.addStretch()
        foot.addWidget(btn_close)
        lay.addLayout(foot)

        self._refresh_header()
        self.list_view.refresh()
        enable_clear_window(self, mode="acrylic")
        fade_in_dialog(self)

    def _refresh_header(self) -> None:
        n = len(self._get_entries())
        self.setWindowTitle(f"撮影履歴 ({n}/20)")
        self._hdr_lbl.setText(f"最近の撮影履歴 ({n}/20)")

    def _handle_open(self, idx: int) -> None:
        self.accept()
        self._on_open(idx)

    def _handle_delete(self, idx: int) -> None:
        self._on_delete(idx)
        self._refresh_header()

    def _handle_clear(self) -> None:
        self._on_clear()
        self._refresh_header()
        self.list_view.refresh()


def flash_copy_button(button: QPushButton | None, owner: QWidget) -> None:
    if button is None or not shiboken6.isValid(button):
        return
    orig = button.text()
    button.setText("✓ コピー済み")

    def _restore() -> None:
        if shiboken6.isValid(button):
            button.setText(orig)

    QTimer.singleShot(1400, owner, _restore)
