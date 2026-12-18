from __future__ import annotations

import ctypes
from ctypes import wintypes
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
SINGLE_INSTANCE_MUTEX = "Local\\SnipexSingleInstanceMutex_v1"
_ERROR_ALREADY_EXISTS = 183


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


def acquire_single_instance_mutex(mutex_name: str = SINGLE_INSTANCE_MUTEX) -> tuple[int, bool]:
    """Acquire an OS-level Win32 Named Mutex atomically.

    Returns (handle, already_running). When already_running is True, another
    instance owns the mutex (even if it is still starting up) and handle is 0.
    """
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateMutexW.argtypes = [wintypes.LPVOID, wintypes.BOOL, wintypes.LPCWSTR]
    kernel32.CreateMutexW.restype = wintypes.HANDLE
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel32.CloseHandle.restype = wintypes.BOOL

    handle = kernel32.CreateMutexW(None, False, mutex_name)
    err = ctypes.get_last_error()
    if not handle:
        return 0, False
    if err == _ERROR_ALREADY_EXISTS:
        kernel32.CloseHandle(handle)
        return 0, True
    return int(handle), False


def release_single_instance_mutex(handle: int) -> None:
    if handle:
        try:
            kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
            kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
            kernel32.CloseHandle.restype = wintypes.BOOL
            kernel32.CloseHandle(wintypes.HANDLE(handle))
        except Exception:
            pass


def _extract_cli_image_paths(argv: list[str]) -> list[str]:
    """Return existing file paths passed on the command line (e.g. Explorer 'Edit with Snipex')."""
    out: list[str] = []
    for arg in argv[1:]:
        if not arg or arg.startswith("-"):
            continue
        p = Path(arg)
        if p.is_file():
            out.append(str(p.resolve()))
    return out


def notify_existing_instance(
    server_name: str = SINGLE_INSTANCE_KEY,
    retries: int = 8,
    retry_delay_sec: float = 0.15,
    payload: str = "SHOW",
) -> bool:
    """Signal an already-running Snipex instance to raise its window or open an image path."""
    from PySide6.QtNetwork import QLocalSocket

    data = payload.encode("utf-8")
    for attempt in range(max(1, retries)):
        sock = QLocalSocket()
        sock.connectToServer(server_name)
        if sock.waitForConnected(250):
            sock.write(data)
            sock.flush()
            sock.waitForBytesWritten(250)
            sock.disconnectFromServer()
            return True
        if attempt + 1 < retries:
            time.sleep(retry_delay_sec)
    return False


def start_single_instance_server(on_activate, on_open_file=None, server_name: str = SINGLE_INSTANCE_KEY):
    """Start a QLocalServer that brings the existing launcher to front or opens a passed file."""
    from PySide6.QtNetwork import QLocalServer

    QLocalServer.removeServer(server_name)
    server = QLocalServer()

    def _on_conn():
        client = server.nextPendingConnection()
        msg = ""
        if client is not None:
            client.waitForReadyRead(100)
            msg = bytes(client.readAll()).decode("utf-8", errors="ignore").strip()
            client.close()
            client.deleteLater()
        if msg.startswith("OPEN:") and callable(on_open_file):
            for path_line in msg[5:].splitlines():
                if path_line.strip():
                    on_open_file(path_line.strip())
        else:
            on_activate()

    server.newConnection.connect(_on_conn)
    server.listen(server_name)
    return server


def main() -> int:
    cli_paths = _extract_cli_image_paths(sys.argv)
    # Atomic OS-level single-instance guard before heavy Qt/PySide6 startup
    mutex_handle, already_running = acquire_single_instance_mutex()
    if already_running:
        try:
            payload = ("OPEN:" + "\n".join(cli_paths)) if cli_paths else "SHOW"
            notify_existing_instance(payload=payload)
        except Exception:
            pass
        return 0

    try:
        enable_dpi_awareness()
        install_crash_handler()
        cleanup_clipboard_temp_files()
        os.environ.setdefault("QT_ENABLE_HIGHDPI_SCALING", "1")

        from PySide6.QtCore import Qt, QTimer
        from PySide6.QtWidgets import QApplication

        from snipex.ui.main_window import LauncherWindow, create_app_icon
        from snipex.ui.theme import apply_app_tone

        QApplication.setHighDpiScaleFactorRoundingPolicy(
            Qt.HighDpiScaleFactorRoundingPolicy.PassThrough
        )

        app = QApplication(sys.argv)
        app.setQuitOnLastWindowClosed(False)
        app.setWindowIcon(create_app_icon())

        config = ConfigManager()
        apply_app_tone(str(config.get("ui_tone", "clear_dark")))

        win = LauncherWindow(config)
        server = start_single_instance_server(win.show_and_raise, on_open_file=win.open_image_path)
        win.show()
        if cli_paths:
            QTimer.singleShot(0, lambda: [win.open_image_path(p) for p in cli_paths])

        exit_code = app.exec()
        server.close()
        cleanup_clipboard_temp_files(max_age_seconds=86400, keep_recent=3)
        return exit_code
    finally:
        release_single_instance_mutex(mutex_handle)


if __name__ == "__main__":
    raise SystemExit(main())
