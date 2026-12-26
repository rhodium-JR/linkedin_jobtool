"""Startup upgrades use the existing global task gate, not the GUI thread."""
import os
import threading
import time

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication

from jobtool import data
from jobtool.ui import MainWindow
from jobtool.services.search_config import SearchConfigService
from test_applications import make_v4


def test_v4_startup_migration_is_background_and_gated(tmp_path, monkeypatch):
    path = make_v4(tmp_path / "old.sqlite3")
    entered, release = threading.Event(), threading.Event()
    owner = threading.get_ident()
    monkeypatch.setattr("jobtool.ui.readiness", lambda *args, **kwargs: [])
    monkeypatch.setattr(SearchConfigService, "load", lambda self: ())
    def upgrade(db):
        assert threading.get_ident() != owner
        entered.set()
        assert release.wait(5)
        data.initialize(db)
    monkeypatch.setattr("jobtool.ui.initialize", upgrade)
    app = QApplication.instance() or QApplication([])
    window = MainWindow(project_root=tmp_path, database_path=path)
    try:
        assert entered.wait(2)
        assert window.busy and not window._db_available
        assert not window.database_button.isEnabled()
        assert all(not action.isEnabled() for action in window.database_menu.actions())
        app.processEvents()
        release.set()
        deadline = time.monotonic() + 10
        while window.busy and time.monotonic() < deadline:
            app.processEvents()
            time.sleep(.01)
        assert not window.busy and window._db_available
        assert data.validate_application_database(path)["schema_version"] == 5
    finally:
        release.set()
        for thread in list(window._threads):
            thread.wait(10000)
        app.processEvents()
        window.close()
        app.processEvents()
