import os
import time

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication, QMessageBox

from jobtool.ui import MainWindow, TaskThread


class CloseEvent:
    def __init__(self):
        self.ignored = False
        self.accepted = False

    def ignore(self):
        self.ignored = True

    def accept(self):
        self.accepted = True


def test_close_waits_for_background_thread(tmp_path, monkeypatch):
    os.environ["LOCALAPPDATA"] = str(tmp_path / "appdata")
    app = QApplication.instance() or QApplication([])
    window = MainWindow()
    thread = TaskThread(lambda progress: time.sleep(0.15))
    window._threads.append(thread)
    thread.start()
    monkeypatch.setattr(QMessageBox, "question", lambda *a, **k: QMessageBox.StandardButton.Yes)
    event = CloseEvent()
    window.closeEvent(event)
    assert event.ignored and not event.accepted
    assert window._close_when_idle
    assert thread.isRunning()
    thread.wait()
    window._threads.remove(thread)
    window._close_when_idle = False
    window.close()
    app.processEvents()
