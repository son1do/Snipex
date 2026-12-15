from __future__ import annotations

import os
import sys

# Must be called before creating QApplication for exact multi-monitor DPI scaling
from snipex.win32_utils import enable_dpi_awareness


def main() -> int:
    enable_dpi_awareness()
    os.environ.setdefault("QT_ENABLE_HIGHDPI_SCALING", "1")

    from PySide6.QtCore import Qt
    from PySide6.QtWidgets import QApplication

    from snipex.config import ConfigManager
    from snipex.ui.main_window import LauncherWindow
    from snipex.ui.theme import DARK_QSS

    QApplication.setHighDpiScaleFactorRoundingPolicy(
        Qt.HighDpiScaleFactorRoundingPolicy.PassThrough
    )

    app = QApplication(sys.argv)
    app.setQuitOnLastWindowClosed(False)
    app.setStyleSheet(DARK_QSS)

    config = ConfigManager()
    win = LauncherWindow(config)
    win.show()

    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
