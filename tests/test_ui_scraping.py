from __future__ import annotations

import os
from types import SimpleNamespace

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication, QMessageBox

from jobtool.services.scraping import (
    BrowserCleanupOutcome, IssueCategory, IssueSeverity, ScrapingIssue,
    ScrapingSummary, SearchDefinition,
)
from jobtool.services.search_config import SearchConfigService
from jobtool.services.tasks import TaskState
from jobtool.ui import MainWindow


def make_window(tmp_path, monkeypatch, *, database_path=None):
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "appdata"))
    monkeypatch.setattr("jobtool.ui.readiness", lambda *args, **kwargs: [])
    searches = (
        SearchDefinition("Data", "DE", "https://www.linkedin.com/jobs/search/?keywords=data", 10),
        SearchDefinition("Design", "NL", "https://www.linkedin.com/jobs/search/?keywords=design", 15),
    )
    monkeypatch.setattr(SearchConfigService, "load", lambda self: searches)
    app = QApplication.instance() or QApplication([])
    return app, MainWindow(database_path=database_path)


def test_open_actual_database_location(tmp_path, monkeypatch):
    actual = tmp_path / "alternative" / "canonical.sqlite3"
    app, window = make_window(tmp_path, monkeypatch, database_path=actual)
    opened, warnings = [], []
    monkeypatch.setattr("jobtool.ui.QDesktopServices", SimpleNamespace(
        openUrl=lambda url: opened.append(url.toLocalFile()) or True))
    monkeypatch.setattr(QMessageBox, "warning", lambda *args: warnings.append(args[2]))
    try:
        from pathlib import Path
        window.database_menu.actions()[1].trigger()
        assert Path(opened[0]) == actual.parent
        assert not warnings
        window.db_path = tmp_path / "missing" / "canonical.sqlite3"
        window.open_database_location()
        assert len(opened) == 1 and len(warnings) == 1
        window.db_path = actual
        monkeypatch.setattr("jobtool.ui.QDesktopServices", SimpleNamespace(openUrl=lambda url: False))
        window.open_database_location()
        assert len(warnings) == 2
    finally:
        window.close()
        app.processEvents()


def test_database_dropdown_actions_and_global_gate(tmp_path, monkeypatch):
    calls = []
    monkeypatch.setattr(MainWindow, "refresh_jobs", lambda self, *, force=False: calls.append(("refresh", force)))
    monkeypatch.setattr(MainWindow, "open_database_location", lambda self: calls.append("location"))
    monkeypatch.setattr(MainWindow, "import_databases", lambda self: calls.append("import"))
    monkeypatch.setattr(MainWindow, "backup", lambda self: calls.append("backup"))
    monkeypatch.setattr(MainWindow, "restore", lambda self: calls.append("restore"))
    monkeypatch.setattr(MainWindow, "open_settings", lambda self, category='General', key=None: calls.append(category))
    app, window = make_window(tmp_path, monkeypatch)
    try:
        button = window.database_button
        assert button.text() == "Database" and button.isEnabled()
        menu = button.menu()
        assert menu is window.database_menu
        assert [action.text() if not action.isSeparator() else None for action in menu.actions()] == [
            "Refresh database", "Open database location", None, "Import legacy databases", "Create backup", "Restore backup", "Backup & storage"]
        actions = [action for action in menu.actions() if not action.isSeparator()]
        assert all(action.isEnabled() for action in actions)
        for action in actions:
            action.trigger()
        assert calls == [("refresh", True), "location", "import", "backup", "restore", "Backup & storage"]
        calls.clear()
        task = window.task_coordinator.reserve_external("Synthetic scrape")
        try:
            window.update_actions()
            assert window.busy and not button.isEnabled()
            assert all(not action.isEnabled() for action in actions)
            for action in actions:
                action.trigger()
            assert not calls
        finally:
            window.task_coordinator.finish_external(task, TaskState.SUCCEEDED)
        window.update_actions()
        assert button.isEnabled() and all(action.isEnabled() for action in actions)
        window._close_when_idle = True
        window.update_actions()
        assert not button.isEnabled() and all(not action.isEnabled() for action in actions)
    finally:
        window._close_when_idle = False
        window.close()
        app.processEvents()


def test_search_selection_and_start_all(tmp_path, monkeypatch):
    app, window = make_window(tmp_path, monkeypatch)
    assert window.search_list.count() == 2
    window.search_list.item(1).setCheckState(Qt.CheckState.Checked)
    captured = []
    window._start_scrape = lambda searches: captured.append(tuple(searches))
    window.start_selected_searches()
    assert [search.name for search in captured[-1]] == ["Design"]
    window.start_all_searches()
    assert [search.name for search in captured[-1]] == ["Data", "Design"]
    window.close()
    app.processEvents()


def test_contextual_help_keyboard_and_accessible_name(tmp_path,monkeypatch):
    from PySide6.QtWidgets import QToolButton
    app,window=make_window(tmp_path,monkeypatch,database_path=tmp_path/'help.sqlite3')
    topics={button.accessibleName():button for button in window.findChildren(QToolButton)
            if button.accessibleName().startswith("Information:")}
    expected={"Information: "+x for x in ("Dashboard","Find jobs","Filtering","Matching","Job Database","Applications","Analytics")}
    assert expected<=topics.keys()
    assert all(topics[name].focusPolicy()==Qt.FocusPolicy.StrongFocus and topics[name].accessibleDescription() for name in expected)
    messages=[];monkeypatch.setattr(QMessageBox,"information",lambda parent,title,text:messages.append((title,text)))
    topics["Information: Find jobs"].click()
    assert messages and messages[0][0]=="Find jobs"
    window.close();app.processEvents()


def test_approved_tasks_order_scrape_and_failure(tmp_path,monkeypatch):
    import threading
    from PySide6.QtCore import QObject,Signal,QTimer
    from jobtool.qt_tasks import QueuedExecution
    from test_ui_filtering import wait_until,wait_idle
    app,window=make_window(tmp_path,monkeypatch,database_path=tmp_path/'canonical.sqlite3')
    entered,release=threading.Event(),threading.Event();calls=[]
    class FakeScrape(QObject):
        message=Signal(object);diagnostic=Signal(object);completed=Signal(object)
        def __init__(self,*args):super().__init__()
        def start(self,searches):
            calls.append(tuple(s.name for s in searches))
            QTimer.singleShot(0,lambda:self.completed.emit({'status':'succeeded'}))
            return 'synthetic-id'
    monkeypatch.setattr('jobtool.ui.ScrapeProcess',FakeScrape)
    def hold(ctx):
        entered.set();assert release.wait(20)
    def fail(ctx):
        calls.append('failed');raise ValueError('Synthetic failure')
    window.run_background("Synthetic primary",hold,None,processing=True)
    try:
        wait_until(entered.is_set)
        window.start_all_searches();assert len(window.review_queue.items)==1
        window.start_all_searches();assert len(window.review_queue.items)==1
        failed=QueuedExecution("Synthetic","Fail",window.database_generation,fail,kind="failure")
        cancelled=QueuedExecution("Synthetic","Cancel",window.database_generation,lambda ctx:calls.append('cancelled'),kind="cancel")
        assert window.enqueue_execution(failed) and window.enqueue_execution(cancelled)
        window.move_queued(failed,-1);window.cancel_review(cancelled)
        assert not calls and not window.database_button.isEnabled()
    finally:release.set()
    wait_until(lambda:len(window.review_queue.history)==3,timeout=20);wait_idle(window)
    assert calls==['failed',('Data','Design')]
    assert [item.status for item in window.review_queue.history]==['Cancelled','Failed','Completed']
    assert all(item.work is None for item in window.review_queue.history)
    assert window.database_button.isEnabled()
    window.close();app.processEvents()


def test_close_discards_pending_approval(tmp_path,monkeypatch):
    import threading
    from jobtool.qt_tasks import QueuedExecution,ReviewQueue
    from test_ui_filtering import wait_until,wait_idle
    app,window=make_window(tmp_path,monkeypatch,database_path=tmp_path/'exit.sqlite3')
    entered,release=threading.Event(),threading.Event();calls=[]
    def hold(ctx):
        entered.set();assert release.wait(20)
    window.run_background("Synthetic primary",hold,None,processing=True)
    try:
        wait_until(entered.is_set)
        item=QueuedExecution("Synthetic","Approved",window.database_generation,lambda ctx:calls.append(1),kind="screening")
        assert window.enqueue_execution(item)
        monkeypatch.setattr(QMessageBox,"question",lambda *a,**k:QMessageBox.StandardButton.Yes)
        window.close()
        assert not window.review_queue.items and item.status=="Cancelled"
    finally:release.set()
    wait_idle(window);app.processEvents()
    assert not calls and not ReviewQueue().items and item.work is None


def test_empty_selection_and_config_error_are_visible(tmp_path, monkeypatch):
    app, window = make_window(tmp_path, monkeypatch)
    calls = []
    monkeypatch.setattr(QMessageBox, "warning", lambda *args: calls.append(args[1]))
    window._start_scrape(())
    assert calls == ["No searches selected"]
    from jobtool.services.search_config import SearchConfigError
    monkeypatch.setattr(SearchConfigService, "load", lambda self: (_ for _ in ()).throw(SearchConfigError("synthetic parse error")))
    window.load_searches()
    assert "synthetic parse error" in window.search_config_status.text()
    assert window.search_list.count() == 0
    assert not window.start_all_button.isEnabled()
    window.close()
    app.processEvents()


def test_progress_issue_and_completion_summary_are_rendered(tmp_path, monkeypatch):
    app, window = make_window(tmp_path, monkeypatch)
    window._scrape_message({"type": "progress", "stage": "login_waiting", "message": "Waiting",
                            "current": None, "total": None, "search_name": "Data",
                            "jobs_discovered": 4, "new_jobs": 2, "updated_jobs": 1,
                            "unchanged_jobs": 1, "repeated_observations": 1})
    window._scrape_message({"type": "status", "status": "login_required", "message": "Sign in"})
    window._scrape_message({"type": "issue", "issue": {"severity": "warning", "category": "identity",
                                                         "message": "Synthetic unresolved identity"}})
    assert "login required" in window.task_status.text().lower()
    assert "Synthetic unresolved identity" in window.scrape_issues.toPlainText()
    assert "Extracted 4" in window.scrape_counts.text()
    monkeypatch.setattr(QMessageBox, "information", lambda *args: None)
    summary = ScrapingSummary(searches_selected=1, searches_started=1, searches_completed=1,
                              jobs_discovered=2, new_jobs=1, repeated_observations=1,
                              warnings=1, browser_cleanup=BrowserCleanupOutcome.SUCCEEDED)
    window._scrape_completed({"status": "succeeded", "summary": summary,
                              "unresolved_identities": 1})
    assert "Extracted: 2" in window.task_status.text() or window.task_status.text() == "Scraping succeeded"
    assert "Extracted 2" in window.scrape_counts.text()
    window.close()
    app.processEvents()
