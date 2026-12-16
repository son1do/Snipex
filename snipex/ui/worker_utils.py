from __future__ import annotations

from PySide6.QtCore import QObject, QThread, Qt


class BackgroundTaskRunner:
    """Safely manages a single QThread + QObject worker lifecycle without leaks or double starts."""

    def __init__(self, parent: QObject | None = None) -> None:
        self._parent = parent
        self.thread: QThread | None = None
        self.worker: QObject | None = None

    @property
    def is_running(self) -> bool:
        return self.thread is not None and self.thread.isRunning()

    def start(self, worker: QObject, start_slot=None) -> bool:
        if self.is_running:
            return False
        self.thread = QThread(self._parent)
        self.worker = worker
        worker.moveToThread(self.thread)
        target = start_slot if start_slot is not None else worker.run
        self.thread.started.connect(target)
        self.thread.start()
        return True

    def cleanup(self, wait_ms: int = 3000) -> None:
        if self.thread is not None:
            t = self.thread
            self.thread = None
            t.quit()
            t.wait(wait_ms)
            t.deleteLater()
        if self.worker is not None:
            w = self.worker
            self.worker = None
            w.deleteLater()

    @staticmethod
    def connect_queued(signal, slot) -> None:
        signal.connect(slot, Qt.ConnectionType.QueuedConnection)
