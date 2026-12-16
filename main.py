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
from snipex.config import ConfigManager, get_config_dir
from snipex.win32_utils import enable_dpi_awareness

SINGLE_INSTANCE_KEY = "SnipexSingleInstanceServer_v1"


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


def notify_existing_instance(server_name: str = SINGLE_INSTANCE_KEY) -> bool:
    """Return True if another Snipex instance is already running and was signaled to show."""
    from PySide6.QtNetwork import QLocalSocket

    sock = QLocalSocket()
    sock.connectToServer(server_name)
    if sock.waitForConnected(200):
        sock.write(b"SHOW")
        sock.flush()
        sock.waitForBytesWritten(200)
        sock.disconnectFromServer()
        return True
    return False


def start_single_instance_server(on_activate, server_name: str = SINGLE_INSTANCE_KEY):
    """Start a QLocalServer that brings the existing launcher window to front on re-launch."""
    from PySide6.QtNetwork import QLocalServer

    QLocalServer.removeServer(server_name)
    server = QLocalServer()

    def _on_conn():
        client = server.nextPendingConnection()
        if client is not None:
            client.waitForReadyRead(100)
            client.readAll()
            client.close()
            client.deleteLater()
        on_activate()

    server.newConnection.connect(_on_conn)
    server.listen(server_name)
    return server


def main() -> int:
    enable_dpi_awareness()
    install_crash_handler()
    cleanup_clipboard_temp_files()
    os.environ.setdefault("QT_ENABLE_HIGHDPI_SCALING", "1")

    from PySide6.QtCore import Qt
    from PySide6.QtWidgets import QApplication

    from snipex.ui.main_window import LauncherWindow, create_app_icon
    from snipex.ui.theme import apply_app_tone

    QApplication.setHighDpiScaleFactorRoundingPolicy(
        Qt.HighDpiScaleFactorRoundingPolicy.PassThrough
    )

    app = QApplication(sys.argv)
    app.setQuitOnLastWindowClosed(False)
    app.setWindowIcon(create_app_icon())

    # Single-instance guard: bring existing launcher to front instead of spawning duplicate
    if notify_existing_instance():
        return 0

    config = ConfigManager()
    apply_app_tone(str(config.get("ui_tone", "clear_dark")))

    win = LauncherWindow(config)
    server = start_single_instance_server(win.show_and_raise)
    win.show()

    exit_code = app.exec()
    server.close()
    cleanup_clipboard_temp_files(max_age_seconds=86400, keep_recent=3)
    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())
