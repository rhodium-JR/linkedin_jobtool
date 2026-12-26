import os
import threading

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication, QMessageBox

from jobtool.services.contracts import TaskContext
from jobtool.services.scraping import SearchDefinition
from jobtool.services.search_config import SearchConfigService
from jobtool.ui import MainWindow


class CloseEvent:
    def __init__(self):
        self.ignored = False
        self.accepted = False

    def ignore(self):
        self.ignored = True

    def accept(self):
        self.accepted = True


def test_close_waits_for_coordinated_background_task(tmp_path, monkeypatch):
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "appdata"))
    monkeypatch.setattr("jobtool.ui.readiness", lambda *args, **kwargs: [])
    monkeypatch.setattr(SearchConfigService, "load", lambda self: (
        SearchDefinition("Synthetic", "DE", "https://www.linkedin.com/jobs/search/"),))
    app = QApplication.instance() or QApplication([])
    window = MainWindow()
    started = threading.Event()
    release = threading.Event()

    def work(_context: TaskContext):
        started.set()
        assert release.wait(2)
        return "finished"

    window.run_background("Test operation", work, lambda _value: None)
    assert started.wait(1)
    monkeypatch.setattr(QMessageBox, "question", lambda *a, **k: QMessageBox.StandardButton.Yes)
    event = CloseEvent()
    window.closeEvent(event)
    assert event.ignored and not event.accepted
    assert window._close_when_idle
    assert len(window._threads) == 1
    release.set()
    window._threads[0].wait(2000)
    app.processEvents()
    assert not window._threads
    assert not window.task_coordinator.is_active
    window.close()
    app.processEvents()
