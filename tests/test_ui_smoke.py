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


def _cleanup_launcher(win: LauncherWindow, app: QApplication) -> None:
    if hasattr(win, "tray"):
        win.tray.hide()
    win._teardown_hotkeys()
    win.hide()
    win.deleteLater()
    app.processEvents()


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
    assert ed.histogram_widget._bins is not None

    for ti in range(len(ed.inspector._tab_buttons)):
        ed.inspector.set_current_tab(ti)
        app.processEvents()
        insp_w = ed.inspector.widget().minimumSizeHint().width()
        vp_w = ed.inspector.viewport().width()
        assert insp_w <= vp_w + 16, f"right tab {ti} overflow: {insp_w} > {vp_w + 16}"
    for ti in range(len(ed.left_inspector._tab_buttons)):
        ed.left_inspector.set_current_tab(ti)
        app.processEvents()
        linsp_w = ed.left_inspector.widget().minimumSizeHint().width()
        lvp_w = ed.left_inspector.viewport().width()
        assert linsp_w <= lvp_w + 16, f"left tab {ti} overflow: {linsp_w} > {lvp_w + 16}"
    assert ed.minimumSizeHint().width() <= ed.minimumWidth()
    ed.resize(900, 600)
    app.processEvents()
    assert ed.width() == 900 and ed.height() == 600

    # Verify frameless edge grip drag actually resizes EditorWindow
    from PySide6.QtCore import QEvent, QPointF, Qt
    from PySide6.QtGui import QMouseEvent

    br = ed._resize_helper._handles["br"]
    p0 = QPointF(float(ed.x() + 900), float(ed.y() + 600))
    p1 = QPointF(float(ed.x() + 1040), float(ed.y() + 680))
    ev_press = QMouseEvent(
        QEvent.Type.MouseButtonPress,
        QPointF(4.0, 4.0),
        p0,
        Qt.MouseButton.LeftButton,
        Qt.MouseButton.LeftButton,
        Qt.KeyboardModifier.NoModifier,
    )
    ev_move = QMouseEvent(
        QEvent.Type.MouseMove,
        QPointF(4.0, 4.0),
        p1,
        Qt.MouseButton.NoButton,
        Qt.MouseButton.LeftButton,
        Qt.KeyboardModifier.NoModifier,
    )
    ev_rel = QMouseEvent(
        QEvent.Type.MouseButtonRelease,
        QPointF(4.0, 4.0),
        p1,
        Qt.MouseButton.LeftButton,
        Qt.MouseButton.NoButton,
        Qt.KeyboardModifier.NoModifier,
    )
    br.mousePressEvent(ev_press)
    br.mouseMoveEvent(ev_move)
    br.mouseReleaseEvent(ev_rel)
    app.processEvents()
    assert ed.width() == 1040 and ed.height() == 680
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
    dlg.gemini_key_edit.setText("")
    dlg._test_gemini_key()
    assert dlg.gemini_key_status.text() != ""
    dlg.close()


def test_launcher_history_and_shared_dialog_smoke(tmp_path: Path):
    app = _ensure_qapp()
    cfg = ConfigManager(config_path=tmp_path / "cfg.json")
    win = LauncherWindow(cfg)
    win.show()
    app.processEvents()
    assert win.tray.isVisible() is False
    mp4_idx = win.record_fmt_combo.findData("mp4")
    assert mp4_idx >= 0
    win.record_fmt_combo.setCurrentIndex(mp4_idx)
    assert cfg.get("record_format") == "mp4"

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
    dlg.deleteLater()
    _cleanup_launcher(win, app)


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
    frame = dlg.capture_current_frame()
    assert frame is not None and frame.width > 0 and frame.height > 0
    dlg.close()
    dlg.deleteLater()
    app.processEvents()


def test_editor_independent_lr_panels_smart_align_and_watermark(tmp_path: Path):
    from snipex.annotations import AnnotationItem
    from snipex.config import ConfigManager
    from snipex.ui.editor import EditorWindow

    app = _ensure_qapp()
    cfg = ConfigManager(config_path=tmp_path / "cfg.json")
    cfg.set("confirm_unsaved_close", False)
    ed = EditorWindow(Image.new("RGB", (300, 200), (20, 30, 40)), cfg, app_name="TestPanel")
    ed.resize(1280, 760)
    ed.show()
    app.processEvents()

    # Independent L/R panel toggles (#2)
    ed.btn_toggle_left.setChecked(False)
    ed._toggle_left_inspector()
    assert ed.left_inspector.isVisible() is False
    assert ed.inspector.isVisible() is True

    ed.btn_toggle_right.setChecked(False)
    ed._toggle_right_inspector()
    assert ed.inspector.isVisible() is False

    # Watermark custom position & opacity (#19)
    ed.watermark_chk.setChecked(True)
    ed._on_watermark_changed(True)
    tile_idx = ed.watermark_pos_combo.findData("tile")
    assert tile_idx >= 0
    ed.watermark_pos_combo.setCurrentIndex(tile_idx)
    ed.watermark_op_slider.setValue(75)
    ed._on_watermark_options_changed()
    assert ed.doc.state.watermark_pos == "tile"
    assert abs(ed.doc.state.watermark_opacity - 0.75) < 1e-6

    # Smart alignment snap to canvas horizontal center (x=150) (#21)
    idx = ed.doc.add_item(AnnotationItem(kind="rect", x0=102, y0=50, x1=202, y1=100))
    ed._refresh_canvas()
    dx, dy, guides = ed.canvas._compute_smart_align(idx, 0, 0)
    assert dx == -2
    assert any(kind == "v" and coord == 150 for kind, coord in guides)
    ed.close()


def test_launcher_persists_history_across_restarts(tmp_path: Path):
    from snipex.config import ConfigManager
    from snipex.ui.main_window import LauncherWindow

    app = _ensure_qapp()
    cfg_path = tmp_path / "cfg.json"
    cfg1 = ConfigManager(config_path=cfg_path)
    win1 = LauncherWindow(cfg1)
    win1._record_history(Image.new("RGB", (120, 80), (10, 120, 220)), "Browser")
    win1._record_history(Image.new("RGB", (160, 90), (220, 60, 40)), "IDE")
    assert len(win1._capture_history) == 2
    assert (tmp_path / "history" / "index.json").is_file()
    _cleanup_launcher(win1, app)

    # Second instance restores persisted history (#6)
    cfg2 = ConfigManager(config_path=cfg_path)
    win2 = LauncherWindow(cfg2)
    assert len(win2._capture_history) == 2
    assert win2._capture_history[0]["app"] == "IDE"
    assert win2._capture_history[1]["app"] == "Browser"

    # Deleting one item and clearing syncs disk files
    win2._delete_history_item(0)
    assert len(win2._capture_history) == 1
    assert len(list((tmp_path / "history").glob("*.webp"))) == 1
    win2._clear_history()
    assert len(list((tmp_path / "history").glob("*.webp"))) == 0
    _cleanup_launcher(win2, app)


def test_launcher_open_image_file_dialog_opens_editor(tmp_path: Path, monkeypatch):
    from PySide6.QtWidgets import QFileDialog
    from snipex.config import ConfigManager
    from snipex.ui.main_window import LauncherWindow

    app = _ensure_qapp()
    sample = tmp_path / "photo.png"
    img = Image.new("RGBA", (96, 64), (0, 0, 0, 0))
    img.putpixel((40, 30), (10, 200, 255, 255))
    img.save(sample, format="PNG")

    cfg = ConfigManager(config_path=tmp_path / "cfg.json")
    cfg.set("confirm_unsaved_close", False, auto_save=False)
    win = LauncherWindow(cfg)

    monkeypatch.setattr(QFileDialog, "getOpenFileNames", lambda *_a, **_kw: ([str(sample)], ""))
    win.open_image_file()
    app.processEvents()

    assert len(win._editors) == 1
    ed = win._editors[0]
    assert ed.app_name == "photo"
    assert ed.current_image.mode == "RGBA"
    assert ed.current_image.getpixel((0, 0))[3] == 0

    ed.close()
    ed.deleteLater()
    _cleanup_launcher(win, app)


def test_editor_split_compare_shimmer_mode_badge_and_alpha_jpeg_fallback(tmp_path: Path):
    from snipex.config import ConfigManager
    from snipex.ui.editor import EditorWindow

    app = _ensure_qapp()
    cfg = ConfigManager(config_path=tmp_path / "cfg.json")
    cfg.set("confirm_unsaved_close", False, auto_save=False)

    rgba = Image.new("RGBA", (220, 160), (0, 0, 0, 0))
    rgba.putpixel((100, 80), (255, 120, 40, 255))
    ed = EditorWindow(rgba, cfg, app_name="AlphaCheck")
    ed.show()
    app.processEvents()

    # Mode badge shows RGBA transparency (#26)
    assert "RGBA" in ed._chip_mode.text()

    # Split compare & AI shimmer render cleanly via canvas.grab() (#21, #22)
    ed.btn_split_compare.setChecked(True)
    ed.canvas.set_ai_shimmer(True)
    pm = ed.canvas.grab()
    assert not pm.isNull()
    ed.canvas.set_ai_shimmer(False)
    ed.btn_split_compare.setChecked(False)

    # RGBA + JPEG preset automatically falls back to PNG to preserve alpha (#36)
    adjusted, swapped = ed._resolve_export_preset_for_alpha({"format": "jpg", "quality": 85})
    assert swapped is True and adjusted["format"] == "png"
    ed.close()


def test_history_preserves_rgba_alpha_on_disk(tmp_path: Path):
    from snipex.config import ConfigManager
    from snipex.ui.main_window import LauncherWindow

    app = _ensure_qapp()
    cfg_path = tmp_path / "cfg.json"
    win = LauncherWindow(ConfigManager(config_path=cfg_path))
    rgba = Image.new("RGBA", (80, 60), (0, 0, 0, 0))
    rgba.putpixel((40, 30), (30, 180, 250, 255))
    win._record_history(rgba, "AlphaApp")
    decoded = win._decode_history_image(win._capture_history[0])
    assert decoded.mode == "RGBA"
    assert decoded.getpixel((0, 0))[3] == 0
    _cleanup_launcher(win, app)


def test_editor_guides_layer_list_and_ai_mask_builder(tmp_path: Path):
    from snipex.annotations import AnnotationItem
    from snipex.config import ConfigManager
    from snipex.ui.editor import EditorWindow

    app = _ensure_qapp()
    cfg = ConfigManager(config_path=tmp_path / "cfg.json")
    cfg.set("confirm_unsaved_close", False, auto_save=False)

    ed = EditorWindow(Image.new("RGB", (240, 160), (20, 30, 40)), cfg, app_name="GuideLayer")
    ed.show()
    app.processEvents()

    # Overlay guides cycle & render cleanly (#24)
    for expected in ("thirds", "grid", "safe169", "none"):
        ed._cycle_overlay_guide()
        assert ed.canvas._overlay_guide_mode == expected
        assert not ed.canvas.grab().isNull()

    # Layer list populates when items exist (#25)
    ed.doc.add_item(AnnotationItem(kind="rect", x0=10, y0=10, x1=60, y1=50))
    ed._refresh_canvas()
    assert ed._layer_list_lay.count() == 1

    # AI mask mode builds white-on-black L mask (#10)
    ed.select_tool("ai_mask")
    assert ed.ai_mask_bar.isVisible() is True
    ed.canvas._ai_mask_strokes.append(([(40, 40), (100, 80)], 20))
    mask = ed.canvas.build_ai_mask_image((240, 160))
    assert mask.mode == "L" and mask.getpixel((70, 60)) == 255 and mask.getpixel((0, 0)) == 0

    # AI mask is preserved when API key is missing (#28)
    ed._require_gemini_api_key = lambda: None  # type: ignore[method-assign]
    ed.run_ai_mask_edit()
    assert ed.canvas.has_ai_mask() is True

    # AI busy state toggles cancel button and preserves original button labels (#2, #33)
    orig_bg_label = ed.btn_ai_bg_remove.text()
    ed._set_ai_busy(True, "処理中...")
    assert ed.btn_ai_cancel.isVisible() is True
    ed._set_ai_busy(False)
    assert ed.btn_ai_cancel.isVisible() is False
    assert ed.btn_ai_bg_remove.text() == orig_bg_label

    # Bulk CSS palette copy (#15)
    ed._copy_palette_bulk("css")
    assert "--palette-1:" in QApplication.clipboard().text()

    # Offline face detector handles blank image safely (#18)
    from snipex.privacy_redact import detect_face_boxes
    assert detect_face_boxes(Image.new("RGB", (120, 120), (30, 30, 30))) == []

    # Resize dialog aspect lock and percentage calculation (#11)
    from snipex.ui.resize_dialog import ResizeImageDialog
    rdlg = ResizeImageDialog(800, 400, ed)
    rdlg.w_spin.setValue(400)
    assert rdlg.h_spin.value() == 200
    rdlg._apply_percent(50)
    assert rdlg.selected_result()[:2] == (400, 200)
    rdlg.close()
    rdlg.deleteLater()

    # Out-of-bounds pick_wb_gray_at clamps safely instead of sampling black pixels
    ed.pick_wb_gray_at((9999, 9999))
    # Color pop pick respects free_angle_mode='fit' without crashing
    ed.doc.set_photo_grading(free_angle=25.0, free_angle_mode="fit")
    ed.pick_color_pop_at((120, 80))
    assert ed.doc.state.color_pop_enabled is True

    # Outlined pen / text preset (white core + pink border) activates pen tool cleanly
    ed._apply_outline_preset("#FFFFFF", "#FF5CA8")
    assert ed.active_tool == "pen"
    assert ed.pen_outline_enabled is True
    assert ed.text_custom_outline is True
    assert ed.stroke_color == "#FFFFFF" and ed.outline_color == "#FF5CA8"

    # Deco stamp & heart cutout work cleanly from UI handlers
    ed.insert_deco_stamp("heart")
    assert any(it.kind == "deco_stamp" and it.deco_kind == "heart" for it in ed.doc.items)
    ed._apply_shape_cutout("heart")
    assert ed.doc.state.cutout_shape == "heart"
    ed._apply_shape_cutout("none")

    # Continuous pen handwriting merges strokes into one layer without selection box, supports 1-click dot & per-stroke Undo
    ed.select_tool("pen")
    ed.pen_smooth_slider.setValue(60)
    ed._commit_pen_smoothing_change()
    assert ed.pen_smoothing == 60
    before_cnt = len(ed.doc.items)
    ed.commit_freehand_action([(20, 20), (40, 25), (60, 20)])
    assert len(ed.doc.items) == before_cnt + 1
    assert ed.selected_item_idx is None
    assert len(ed.canvas._live_pen_strokes) == 1
    ed.commit_freehand_action([(70, 25)])  # single-click dot merges into same pen layer
    assert len(ed.doc.items) == before_cnt + 1
    assert len(ed.doc.items[-1].all_strokes()) == 2
    assert len(ed.canvas._live_pen_strokes) == 2
    # Accessing current_image flushes live pen strokes cleanly onto rendered image
    flushed_img = ed.current_image
    assert flushed_img is not None and len(ed.canvas._live_pen_strokes) == 0
    ed.undo()
    assert len(ed.doc.items) == before_cnt + 1
    assert len(ed.doc.items[-1].all_strokes()) == 1
    ed._apply_stroke_color("#38BDF8")
    ed.commit_freehand_action([(30, 50), (60, 55)])  # new color starts a new layer
    assert len(ed.doc.items) == before_cnt + 2
    assert ed._pen_live_dirty is True
    # Changing style while live pen is pending flushes immediately so prior stroke keeps its color (#33)
    ed._apply_outline_preset("#FFFFFF", "#FF5CA8")
    assert ed._pen_live_dirty is False
    # Outlined pen: adding a second stroke after flush replays all strokes on live overlay (#38)
    ed.commit_freehand_action([(20, 80), (80, 80)])
    _ = ed.current_image  # force flush
    assert ed._pen_live_dirty is False
    ed.commit_freehand_action([(50, 60), (50, 100)])
    assert len(ed.canvas._live_pen_strokes) == 2

    # Pen taper toggle (#12), live stroke preview (#24), Alt-eyedropper (#3), Shift constraints (#13), eraser (#11), HUD (#23), smart zoom (#5)
    ed.pen_taper_chk.setChecked(True)
    assert ed.pen_taper is True
    assert ed.pen_preview_widget.height() > 0
    ed.pick_color_at((10, 10), quiet_pen_mode=True)
    assert ed.canvas._hud_text.startswith("スポイト:")
    from PySide6.QtCore import QPoint
    assert ed.canvas._constrain_drag_end(QPoint(10, 10), QPoint(50, 25), "rect") == QPoint(50, 50)
    assert ed.canvas._constrain_drag_end(QPoint(10, 10), QPoint(50, 12), "arrow").y() == 10
    ed.select_tool("eraser")
    ed.commit_eraser_stroke([(20, 80), (80, 80)])
    ed.canvas.fit_to_viewport()
    assert ed.canvas.zoom >= 1.0

    # Left & right inspector tabs fit within viewport width without horizontal overflow (#31)
    from PySide6.QtWidgets import QScrollArea
    for sc in ed.findChildren(QScrollArea):
        w = sc.widget()
        if w is not None and w is not ed.canvas and sc.viewport().width() >= 260:
            assert w.minimumSizeHint().width() <= sc.viewport().width()

    ed.close()
    assert ed._pen_post_timer.isActive() is False  # timer stopped on close (#32)
    ed.deleteLater()
    app.processEvents()


def test_launcher_close_hides_when_editor_open(tmp_path: Path):
    app = _ensure_qapp()
    cfg = ConfigManager(config_path=tmp_path / "cfg.json")
    cfg.set("confirm_unsaved_close", False)
    win = LauncherWindow(cfg)
    win.show()
    app.processEvents()
    assert win.status_lbl.minimumWidth() == 0 and win.status_lbl.wordWrap() is True
    assert win.stack.widget(0).minimumSizeHint().width() <= win.width() + 20

    win._open_editor(Image.new("RGB", (120, 80), (20, 30, 40)), "OpenView")
    app.processEvents()
    assert len(win._editors) == 1

    # Cancelling capture from launcher restores launcher window when replay is off
    win.trigger_capture("normal")
    assert win.isVisible() is False
    win._overlay_launch_timer.stop()
    win._on_overlay_cancelled()
    app.processEvents()
    assert win.isVisible() is True

    # Closing launcher while an editor window is visible hides launcher without quitting (#29)
    win.close()
    app.processEvents()
    assert win.isVisible() is False
    assert win._editors[0].isVisible() is True

    # Explorer context-menu CLI image open path works cleanly
    sample_png = tmp_path / "cli_open.png"
    Image.new("RGB", (80, 60), (40, 80, 120)).save(sample_png)
    import main as app_main
    assert app_main._extract_cli_image_paths(["Snipex.exe", "--flag", str(sample_png)]) == [str(sample_png.resolve())]
    assert win.open_image_path(str(sample_png)) is True
    app.processEvents()
    assert len(win._editors) == 2

    for ed in list(win._editors):
        ed.close()
    app.processEvents()
    _cleanup_launcher(win, app)
