from __future__ import annotations

import datetime
import os
import sys
import tempfile
import threading
import time
import traceback
from pathlib import Path

# Must be called before creating QApplication for exact multi-monitor DPI scaling
from snipex.config import get_config_dir
from snipex.win32_utils import enable_dpi_awareness


def cleanup_clipboard_temp_files(max_age_seconds: int = 86400, keep_recent: int = 5) -> int:
    """Remove old temporary clipboard images in %TEMP%/SnipexClipboard."""
    tmp_dir = Path(tempfile.gettempdir()) / "SnipexClipboard"
    if not tmp_dir.exists():
        return 0
    removed = 0
    now = time.time()
    try:
        files = sorted(
            tmp_dir.glob("snipex_clip*.*"),
            key=lambda p: p.stat().st_mtime,
            reverse=True,
        )
    except OSError:
        return 0

    for idx, f in enumerate(files):
        try:
            age = now - f.stat().st_mtime
            if age >= max_age_seconds or idx >= keep_recent:
                f.unlink()
                removed += 1
        except OSError:
            continue
    return removed


def write_crash_log(exc_type, exc_value, exc_tb) -> Path | None:
    """Append uncaught exception traceback to %APPDATA%/Snipex/crash.log."""
    try:
        log_path = get_config_dir() / "crash.log"
        stamp = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        body = "".join(traceback.format_exception(exc_type, exc_value, exc_tb))
        with log_path.open("a", encoding="utf-8") as f:
            f.write(f"\n[{stamp}] Unhandled exception\n{body}\n")
        return log_path
    except Exception:
        return None


def install_crash_handler() -> None:
    """Capture uncaught main-thread and worker-thread exceptions even in console=False exe."""

    def _sys_hook(exc_type, exc_value, exc_tb):
        log_path = write_crash_log(exc_type, exc_value, exc_tb)
        sys.__excepthook__(exc_type, exc_value, exc_tb)
        try:
            from PySide6.QtWidgets import QApplication, QMessageBox

            if QApplication.instance() is not None:
                detail = f"{exc_type.__name__}: {exc_value}"
                if log_path is not None:
                    detail += f"\n\nログ出力先:\n{log_path}"
                QMessageBox.critical(None, "Snipex 予期しないエラー", detail)
        except Exception:
            pass

    def _thread_hook(args: threading.ExceptHookArgs):
        write_crash_log(args.exc_type, args.exc_value, args.exc_traceback)

    sys.excepthook = _sys_hook
    threading.excepthook = _thread_hook


def main() -> int:
    enable_dpi_awareness()
    install_crash_handler()
    cleanup_clipboard_temp_files()
    os.environ.setdefault("QT_ENABLE_HIGHDPI_SCALING", "1")

    from PySide6.QtCore import Qt
    from PySide6.QtWidgets import QApplication

    from snipex.config import ConfigManager
    from snipex.ui.main_window import LauncherWindow
    from snipex.ui.theme import CLEAR_GLASS_QSS

    QApplication.setHighDpiScaleFactorRoundingPolicy(
        Qt.HighDpiScaleFactorRoundingPolicy.PassThrough
    )

    app = QApplication(sys.argv)
    app.setQuitOnLastWindowClosed(False)
    app.setStyleSheet(CLEAR_GLASS_QSS)

    config = ConfigManager()
    win = LauncherWindow(config)
    win.show()

    exit_code = app.exec()
    cleanup_clipboard_temp_files(max_age_seconds=86400, keep_recent=3)
    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())
