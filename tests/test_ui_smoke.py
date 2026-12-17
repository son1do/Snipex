from __future__ import annotations

import os
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PIL import Image
from PySide6.QtCore import QObject, Signal
from PySide6.QtWidgets import QApplication

from snipex.config import ConfigManager
from snipex.ui.editor import EditorWindow
from snipex.ui.history_panel import HistoryDialog
from snipex.ui.main_window import LauncherWindow
from snipex.ui.settings_dialog import SettingsDialog
from snipex.ui.worker_utils import BackgroundTaskRunner


def _ensure_qapp() -> QApplication:
    return QApplication.instance() or QApplication([])


def test_multi_tone_clear_qss():
    from snipex.ui.icons import get_default_icon_color, set_icon_tone
    from snipex.ui.theme import UI_TONE_LABELS, build_clear_qss

    for tone in UI_TONE_LABELS:
        qss = build_clear_qss(tone)
        assert "QMainWindow" in qss and "QPushButton" in qss

    set_icon_tone("frost_light")
    assert get_default_icon_color() == "#1e293b"
    set_icon_tone("clear_dark")
    assert get_default_icon_color() == "#e2e8f0"


def test_editor_window_offscreen_smoke_and_inspector_fit(tmp_path: Path):
    app = _ensure_qapp()
    cfg = ConfigManager(config_path=tmp_path / "cfg.json")
    cfg.set("confirm_unsaved_close", False, auto_save=False)

    ed = EditorWindow(Image.new("RGB", (420, 300), (32, 64, 96)), cfg, app_name="SmokeApp")
    ed.show()
    app.processEvents()

    insp_w = ed.inspector.widget().minimumSizeHint().width()
    vp_w = ed.inspector.viewport().width()
    assert insp_w <= vp_w + 16
    left_w = ed.left_inspector.widget().minimumSizeHint().width()
    left_vp_w = ed.left_inspector.viewport().width()
    assert left_w <= left_vp_w + 16

    ed.select_tool("crop")
    ed.cancel_interactive_crop()
    ed.frame_chk.setChecked(True)
    ed.btn_auto_enhance.click()
    ed.pick_color_at((20, 20))
    ed.pick_color_pop_at((20, 20))
    assert ed.doc.state.color_pop_enabled is True
    # Verify eyedropper hover color ring paints cleanly without AttributeError
    from PySide6.QtCore import QPoint

    ed.select_tool("eyedropper")
    ed.canvas._hover_pos = QPoint(30, 30)
    ed.canvas.grab()
    ed.apply_color_key_at((10, 10))
    ed._apply_shape_cutout("circle")
    assert ed.doc.history_index > 0
    ed._jump_history(0)
    assert ed.doc.history_index == 0
    ed.undo()
    ed.redo()
    ed.close()


def test_settings_dialog_navigation_smoke(tmp_path: Path):
    app = _ensure_qapp()
    cfg = ConfigManager(config_path=tmp_path / "cfg.json")
    dlg = SettingsDialog(cfg)
    dlg.show()
    app.processEvents()

    assert dlg.nav_list.count() == 3
    assert dlg.width() <= 820
    for i in range(3):
        dlg.nav_list.setCurrentRow(i)
        app.processEvents()
        assert dlg.pages.currentIndex() == i
    dlg.close()


def test_launcher_history_and_shared_dialog_smoke(tmp_path: Path):
    app = _ensure_qapp()
    cfg = ConfigManager(config_path=tmp_path / "cfg.json")
    win = LauncherWindow(cfg)
    win.show()
    app.processEvents()

    win._record_history(Image.new("RGB", (120, 80), (10, 20, 30)), "AlphaApp")
    win._record_history(Image.new("RGB", (120, 80), (40, 50, 60)), "BetaApp")
    assert len(win._capture_history) == 2

    win.btn_history.click()
    app.processEvents()
    win.history_search_edit.setText("beta")
    app.processEvents()

    dlg = HistoryDialog(
        get_entries=lambda: win._capture_history,
        on_open=lambda _i: None,
        on_copy=lambda _i, _w, _b: None,
        on_delete=win._delete_history_item,
        on_clear=win._clear_history,
        parent=win,
    )
    dlg.show()
    app.processEvents()
    win._delete_history_item(0)
    assert len(win._capture_history) == 1
    dlg.close()
    win.tray.hide()
    win.close()


def test_background_task_runner_lifecycle():
    app = _ensure_qapp()
    received: list[int] = []

    class _DummyWorker(QObject):
        done = Signal(int)

        def run(self) -> None:
            self.done.emit(42)

    runner = BackgroundTaskRunner()

    class _Receiver(QObject):
        def on_done(self, val: int) -> None:
            received.append(val)
            runner.cleanup()
            app.quit()

    worker = _DummyWorker()
    recv = _Receiver()
    BackgroundTaskRunner.connect_queued(worker.done, recv.on_done)
    assert runner.start(worker) is True
    assert runner.start(worker) is False  # double-start prevented
    app.exec()
    assert received == [42]
    assert runner.is_running is False


def test_record_done_dialog_preserves_preview_aspect_ratio(tmp_path: Path):
    from snipex.ui.record_dialogs import _RecordDoneDialog

    app = _ensure_qapp()
    gif_path = tmp_path / "square_clip.gif"
    frames = [Image.new("RGB", (300, 300), (20, 40, 80)), Image.new("RGB", (300, 300), (40, 80, 120))]
    frames[0].save(gif_path, save_all=True, append_images=frames[1:], duration=100, loop=0)

    dlg = _RecordDoneDialog(gif_path)
    dlg.show()
    app.processEvents()

    if dlg._movie is not None:
        sz = dlg._movie.scaledSize()
        assert sz.width() == sz.height() == 176
    else:
        assert dlg._mp4_frames
        sz = dlg._mp4_frames[0].size()
        assert sz.width() == sz.height() == 176
    dlg.close()
