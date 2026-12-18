from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication, QMessageBox

from jobtool.services.scraping import (
    BrowserCleanupOutcome, IssueCategory, IssueSeverity, ScrapingIssue,
    ScrapingSummary, SearchDefinition,
)
from jobtool.services.search_config import SearchConfigService
from jobtool.ui import MainWindow


def make_window(tmp_path, monkeypatch):
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "appdata"))
    monkeypatch.setattr("jobtool.ui.readiness", lambda: [])
    searches = (
        SearchDefinition("Data", "DE", "https://www.linkedin.com/jobs/search/?keywords=data", 10),
        SearchDefinition("Design", "NL", "https://www.linkedin.com/jobs/search/?keywords=design", 15),
    )
    monkeypatch.setattr(SearchConfigService, "load", lambda self: searches)
    app = QApplication.instance() or QApplication([])
    return app, MainWindow()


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
