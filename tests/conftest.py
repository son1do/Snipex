from __future__ import annotations

import gc

import pytest


@pytest.fixture(scope="session", autouse=True)
def _cleanup_qt_application_on_exit():
    """Ensure Qt top-level widgets and native event filters are disposed cleanly before Python exits."""
    yield
    try:
        from PySide6.QtCore import QCoreApplication
        from PySide6.QtWidgets import QApplication
    except Exception:
        return

    app = QApplication.instance()
    if app is None:
        return

    for widget in list(app.topLevelWidgets()):
        teardown = getattr(widget, "_teardown_hotkeys", None)
        if callable(teardown):
            try:
                teardown()
            except Exception:
                pass
        tray = getattr(widget, "tray", None)
        if tray is not None:
            try:
                tray.hide()
            except Exception:
                pass
        try:
            widget.hide()
            widget.deleteLater()
        except Exception:
            pass

    QCoreApplication.sendPostedEvents(None, 0)
    app.processEvents()
    gc.collect()
    QCoreApplication.sendPostedEvents(None, 0)
    app.processEvents()
