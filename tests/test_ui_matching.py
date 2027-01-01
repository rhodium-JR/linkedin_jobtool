from __future__ import annotations

import json
import os
from pathlib import Path
import sqlite3
import threading
import time
from datetime import date, timedelta
from types import SimpleNamespace

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PySide6.QtCore import Qt, QTimer, QItemSelectionModel
from PySide6.QtWidgets import QApplication, QDialog, QMessageBox, QPushButton
from PySide6.QtGui import QFont, QFontDatabase

from jobtool.data import connect
from jobtool.qt_job_database import JobDatabasePanel, COLUMN_SETTINGS_KEY
from jobtool.qt_matching import MatchingPhase, plan_text
from jobtool.services.ai_matching import MatchingMode
from jobtool.services.ai_screening_config import AIScreeningConfigService
from jobtool.services.ai_provider import AIProviderError, AIProviderResponse, ProviderErrorKind
from jobtool.services.ai_usage import TokenUsage
from jobtool.services.applications import ApplicationService
from jobtool.services.ai_workflow_common import AIWorkflowStatus
from jobtool.services.filter_config import FilterConfigService
from jobtool.services.matching import MatchingFailure, MatchingService
from jobtool.services.matching_config import MatchingConfigService
from jobtool.services.screening import AIDecision, BinReason, ScreeningMetadata, ScreeningService, DeterministicScreeningResult
from jobtool.services.search_config import SearchConfigService
from jobtool.services.tasks import TaskState
from jobtool.ui import MainWindow
from test_ai_matching_provider import payload
from test_candidate_evidence import PROFILE_TEXT, CV_TEXT, SKILLS_TEXT, ROOT, write
from test_matching_service import result
from test_screening_service import make_ai_result
from test_ui_filtering import add_job, mark_basic, wait_idle, wait_until, write_config


class MatchingFactory:
    def __init__(self):
        self.started = self.closed = 0
        self.requests = []
        self.actions = []
        self.worker_ids = []
        self.factory_error = self.cleanup_error = False

    def __call__(self, _resolver):
        owner = self
        owner.started += 1
        owner.worker_ids.append(threading.get_ident())
        if owner.factory_error:
            raise RuntimeError("Private local initialization detail")

        class Fake:
            def close(self):
                owner.closed += 1
                if owner.cleanup_error:
                    raise RuntimeError("Private cleanup detail")

            def request(self, request):
                owner.requests.append(request)
                action = owner.actions.pop(0) if owner.actions else response()
                if isinstance(action, Exception):
                    raise action
                return action(request) if callable(action) else action

        return Fake()


def response(score=82, usage=TokenUsage(13, 5, 18, 0, 2)):
    return AIProviderResponse(json.dumps(payload(score)), usage)


@pytest.fixture
def desktop(tmp_path, monkeypatch):
    root = tmp_path / "project"
    write_config(root)
    write(root, "prompts/Candidate_Profile.txt", PROFILE_TEXT)
    write(root, "My_Profile/Master_CV.tex", CV_TEXT)
    write(root, "My_Profile/Transferable_Skills_Evidence_Bank.txt", SKILLS_TEXT)
    write(root, "prompts/Applicant_comments.txt", "Synthetic applicant guidance")
    write(root, "prompts/02_Matching_prompt.txt", (ROOT / "examples/prompts/02_Matching_prompt.txt").read_text(encoding="utf-8"))
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "appdata"))
    monkeypatch.setenv("OPENAI_API_KEY", "synthetic-key")
    monkeypatch.setenv("MATCHING_MODEL", "synthetic-matching-model")
    monkeypatch.setenv("FILTER_MODEL", "synthetic-screening-model")
    for name in ("OPENAI_BASE_URL", "OPENAI_ORG_ID", "OPENAI_PROJECT_ID"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr("jobtool.ui.readiness", lambda *args, **kwargs: [])
    monkeypatch.setattr(SearchConfigService, "load", lambda self: ())
    monkeypatch.setattr(QMessageBox, "question", lambda *a, **k: QMessageBox.StandardButton.No)
    app = QApplication.instance() or QApplication([])
    font = Path(r"C:\Windows\Fonts\segoeui.ttf")
    if not QFontDatabase.families() and font.is_file():
        if QFontDatabase.addApplicationFont(str(font)) >= 0:
            app.setFont(QFont("Segoe UI", 10))
    provider = MatchingFactory()
    window = MainWindow(project_root=root, database_path=tmp_path / "canonical.sqlite3", matching_provider_factory=provider)
    monkeypatch.setattr(window.matching_panel, "confirm_plan", lambda _: False)
    yield window, provider, root
    if window.busy:
        window.request_background_cancellation()
        wait_idle(window)
    window.close()
    app.processEvents()


def ready_job(window, title="Research Engineer"):
    job = add_job(window, title)
    mark_basic(window, job)
    ScreeningService(window.db_path).record_ai_result(job, make_ai_result(), metadata=ScreeningMetadata("synthetic", "screening", "prompt"))
    return job


def native(window, job, score=82, *, old=False):
    from dataclasses import replace
    snapshot = MatchingConfigService(window.project_root).prepare()
    if old:
        snapshot = replace(snapshot, response_contract_version=1)
    service = MatchingService(window.db_path)
    guard = service.capture_guard(job, rule_fingerprint=FilterConfigService(window.project_root).load().fingerprint,
                                  provenance=snapshot.provenance)
    return service.record_success(guard, result(score)).attempt


def imported(window, job, score=92, level="Strong"):
    with connect(window.db_path) as db:
        db.execute("""INSERT INTO matching_runs(job_id,status,legacy_score,legacy_level,legacy_strengths,legacy_gaps,legacy_reason,source_db,source_row_id)
                      VALUES(?,?,?,?,?,?,?,?,?)""", (job, "COMPLETED", score, level, "Historical strengths", "Historical gaps", "Historical rationale", "jobs.db", job))


def change_version(window, job):
    with connect(window.db_path) as db:
        db.execute("UPDATE jobs SET description='A different synthetic vacancy' WHERE id=?", (job,))
        row = dict(db.execute("SELECT title,description,company,location FROM jobs WHERE id=?", (job,)).fetchone())
        db.execute("INSERT INTO job_versions(job_id,snapshot_json) VALUES(?,?)", (job, json.dumps(row)))


def show_matching(window):
    window.show_find_workspace(window.matching_panel)
    wait_idle(window)
    return window.matching_panel


def show_database(window):
    window.workspace_tabs.setCurrentWidget(window.jobs_panel)
    wait_idle(window)
    return window.jobs_panel


def rows(table):
    return {table.item(i, 0).data(Qt.ItemDataRole.UserRole): i for i in range(table.rowCount())}


def approve(panel, monkeypatch):
    approved = []
    def confirm(plan):
        assert panel.phase is MatchingPhase.CONFIRMING and panel.window.busy
        approved.append(plan)
        return True
    monkeypatch.setattr(panel, "confirm_plan", confirm)
    return approved


@pytest.mark.parametrize("changed", [False, True])
def test_authorised_matching_queue(desktop,monkeypatch,changed):
    window,provider,root=desktop
    identity=ready_job(window)
    panel=show_matching(window);approvals=approve(panel,monkeypatch)
    entered,release=threading.Event(),threading.Event()
    def hold(ctx):
        entered.set();assert release.wait(20)
    window.run_background("Synthetic primary",hold,None,processing=True)
    try:
        wait_until(entered.is_set)
        panel.start_matching()
        wait_until(lambda:len(window.review_queue.items)==1 and window._interactive_thread is None)
        assert provider.started==0 and len(approvals)==1
        if changed:change_version(window,identity)
    finally:release.set()
    wait_until(lambda:bool(window.review_queue.history),timeout=20)
    wait_idle(window)
    assert window.review_queue.history[-1].status==("Requires attention" if changed else "Completed")
    assert len(provider.requests)==(0 if changed else 1)
    assert len(approvals)==1


def test_empty_and_configuration_review_independent_of_credentials(desktop, monkeypatch):
    window, provider, root = desktop
    monkeypatch.setenv("OPENAI_API_KEY", "")
    panel = show_matching(window)
    assert panel.table.rowCount() == 0 and "AI accepted 0" in panel.overview_label.text()
    assert panel.preflight_button.isEnabled() and not panel.run_button.isEnabled()
    assert panel.mode_combo.currentData() == MatchingMode.PENDING.value
    assert not panel.include_cv.isChecked() and not panel.include_skills.isChecked()
    assert "Candidate profile — Included" in panel.evidence_view.toPlainText()
    panel.preflight_button.click(); wait_idle(window)
    assert panel.plan.plan.preflight.selected == 0 and provider.started == 0
    job = ready_job(window); imported(window, job)
    (root / "prompts/Candidate_Profile.txt").unlink()
    window.refresh_jobs(force=True); wait_idle(window)
    assert panel.table.item(rows(panel.table)[job], 3).text() == "92"
    assert "Ready locally —" in panel.overview_label.text()
    assert not panel.preflight_button.isEnabled() and not panel.run_button.isEnabled()
    panel.set_selection((job,)); assert "Historical rationale" in panel.detail_view.toPlainText()
    assert panel.history_button.isEnabled()


def test_numeric_sort_filter_history_and_consistent_database_presentation(desktop, monkeypatch):
    window, provider, _ = desktop
    high, low, zero, old, historical, unmatched = [ready_job(window, title) for title in
        ("High score", "Low score", "Zero score", "Imported score", "Historical score", "Unmatched")]
    native(window, high, 98); native(window, low, 9); native(window, zero, 0)
    imported(window, old, 92, "Strong")
    native(window, historical, 80); change_version(window, historical)
    service = MatchingService(window.db_path)
    guard = service.capture_guard(high, rule_fingerprint=FilterConfigService(window.project_root).load().fingerprint,
                                  provenance=MatchingConfigService(window.project_root).prepare().provenance)
    service.record_guarded_outcome(guard, MatchingFailure("refusal", "Synthetic refusal"))
    loaded = []
    actual = MatchingService.get_job_detail
    def detail(self, job_id, **kwargs):
        loaded.append((job_id, threading.get_ident()))
        return actual(self, job_id, **kwargs)
    monkeypatch.setattr(MatchingService, "get_job_detail", detail)
    panel = show_matching(window)
    assert [panel.table.item(i, 3).text() for i in range(panel.table.rowCount())] == ["98", "92", "80", "9", "0", "—"]
    assert panel.table.item(rows(panel.table)[old], 4).text() == "Strong"
    assert panel.table.item(rows(panel.table)[old], 5).text() == "Matched (imported)"
    assert panel.table.item(rows(panel.table)[historical], 5).text() == "Historical native"
    assert panel.table.item(rows(panel.table)[high], 9).text() == "Failed"
    assert not loaded
    panel.minimum_score.setValue(0); assert set(rows(panel.table)) == {high, low, zero, old, historical}
    panel.minimum_score.setValue(90); assert set(rows(panel.table)) == {high, old}
    panel.status_filter.setCurrentText("Matched (imported)"); assert set(rows(panel.table)) == {old}
    panel.clear_filters(); panel.search.setText("LOW SCORE"); assert set(rows(panel.table)) == {low}
    panel.clear_filters(); panel.origin_filter.setCurrentText("Imported"); assert set(rows(panel.table)) == {old}
    panel.clear_filters(); panel.set_selection((high, old))
    assert panel.selected_ids() == tuple(sorted((high, old)))
    window.refresh_jobs(force=True); wait_idle(window)
    assert panel.selected_ids() == tuple(sorted((high, old)))
    panel.set_selection((high,)); assert "Retained assessment" in panel.detail_view.toPlainText()
    panel.history_button.click(); wait_idle(window)
    assert loaded == [(high, loaded[0][1])] and loaded[0][1] != threading.get_ident()
    assert panel.history_table.rowCount() == 2 and "Synthetic refusal" in panel.history_detail.toPlainText()
    panel.history_table.selectRow(1); assert "Match score: 98" in panel.history_detail.toPlainText()
    assert "Evidence (current)" in panel.history_detail.toPlainText()
    panel.set_selection((old,)); assert "original values retained" in panel.detail_view.toPlainText()
    panel.job_button.click(); wait_idle(window)
    jobs = window.jobs_panel
    i = rows(jobs.table)[old]
    assert jobs.table.item(i, 9).text() == "92" and jobs.table.item(i, 10).text() == "Strong"
    assert jobs.table.item(i, 11).text() == "Matched (imported)" and "Historical rationale" in jobs.detail_view.toPlainText()
    jobs.minimum_score.setValue(80); assert set(rows(jobs.table)) == {high, old, historical}
    jobs.match_status_filter.setCurrentText("Matched (imported)"); assert set(rows(jobs.table)) == {old}
    jobs.minimum_score.setValue(-1); jobs.match_status_filter.setCurrentIndex(0)
    jobs.table.clearSelection()
    for job in (high, old):
        jobs.table.selectionModel().select(jobs.table.model().index(rows(jobs.table)[job], 0), QItemSelectionModel.SelectionFlag.Select | QItemSelectionModel.SelectionFlag.Rows)
    jobs.match_button.click(); wait_idle(window)
    assert window.workspace_tabs.currentWidget() is window.find_tabs
    assert window.find_tabs.currentWidget() is panel and panel.selected_ids() == tuple(sorted((high, old)))
    assert provider.started == 0


def test_practical_job_database_filters(desktop):
    window, provider, _ = desktop
    today, recent, week, month, old, unknown = [ready_job(window, title) for title in
        ("Today", "Recent", "Week", "Month", "Old", "Unknown date")]
    unscored = ready_job(window, "Unscored")
    now = date.today()
    with connect(window.db_path) as db:
        for job, offset in ((today, 0), (recent, 2), (week, 6), (month, 29), (old, 30), (unscored, 0)):
            db.execute("UPDATE jobs SET first_seen=?,last_seen=? WHERE id=?",
                       ((now - timedelta(days=offset)).isoformat(), now.isoformat(), job))
        db.execute("UPDATE jobs SET first_seen=NULL,last_seen=? WHERE id=?", (now.isoformat(), unknown))
    native(window, today, 70)
    imported(window, recent, 92, "Excellent")
    native(window, week, 69)
    native(window, month, 80)
    native(window, old, 95)
    native(window, unknown, 85)
    apps = ApplicationService(window.db_path)
    submitted = apps.create_from_job(recent)
    apps.record_submission(submitted.id, now.isoformat())
    apps.set_archived(submitted.id, True)
    apps.create_from_job(today)
    panel = show_database(window)
    for label, expected in (
            ("Today", {today, unscored}),
            ("Last 3 days", {today, recent, unscored}),
            ("Last 7 days", {today, recent, week, unscored}),
            ("Last 30 days", {today, recent, week, month, unscored}),
            ("All dates", {today, recent, week, month, old, unknown, unscored})):
        panel.discovery_filter.setCurrentText(label)
        assert set(rows(panel.table)) == expected
    panel.table.sortItems(14, Qt.SortOrder.DescendingOrder)
    assert panel.table.item(panel.table.rowCount()-1, 0).data(Qt.ItemDataRole.UserRole) == unknown
    assert panel.table.item(rows(panel.table)[recent], 14).text() == (now - timedelta(days=2)).isoformat()
    panel.match_status_filter.setCurrentText("Matched (any score)")
    assert unscored not in rows(panel.table) and recent in rows(panel.table)
    panel.minimum_score.setValue(70)
    assert week not in rows(panel.table)
    panel.discovery_filter.setCurrentText("Last 3 days")
    assert set(rows(panel.table)) == {today, recent}
    panel.hide_submitted.setChecked(True)
    assert set(rows(panel.table)) == {today}
    panel.focus_job(recent)
    assert recent in rows(panel.table) and not panel.hide_submitted.isChecked()
    matching = show_matching(window)
    matching.status_filter.setCurrentText("Matched")
    assert set(rows(matching.table)) == {today, recent, week, month, old, unknown}
    assert provider.started == 0


def test_round_one_navigation_and_filter_reset(desktop, monkeypatch):
    window, provider, _ = desktop
    assert [window.workspace_tabs.tabText(i) for i in range(window.workspace_tabs.count())] == [
        "Dashboard", "Find jobs", "Job Database", "Applications", "Analytics"]
    assert [window.find_tabs.tabText(i) for i in range(window.find_tabs.count())] == [
        "Scraping", "Filtering", "Matching"]
    first, second = ready_job(window, "First"), ready_job(window, "Second")
    panel = show_database(window)
    window.resize(820, 600); window.show(); QApplication.processEvents(); wait_idle(window)
    assert (window.width(), window.height()) == (820, 600)
    for control in (panel.reset_filters_button, panel.stage_filter, panel.open_links_button,
                    panel.columns_button, panel.table, window.database_button):
        assert control.isVisible() and window.rect().contains(control.mapTo(window, control.rect().bottomRight()))
    panel.search.setText("First")
    panel.minimum_score.setValue(70)
    panel.discovery_filter.setCurrentText("Today")
    panel.match_status_filter.setCurrentText("Matched (any score)")
    panel.filter_combo.setCurrentText("AI accepted")
    panel.hide_submitted.setChecked(True)
    panel.stage_filter.setCurrentText("Applied")
    signals = []
    for signal in (panel.search.textChanged, panel.minimum_score.valueChanged,
                   panel.discovery_filter.currentIndexChanged, panel.match_status_filter.currentIndexChanged,
                   panel.filter_combo.currentIndexChanged, panel.hide_submitted.toggled,
                   panel.stage_filter.currentIndexChanged):
        signal.connect(lambda *_: signals.append(True))
    renders = []
    original = panel.render
    monkeypatch.setattr(panel, "render", lambda *args: (renders.append(True), original(*args)))
    panel.reset_filters_button.click()
    assert len(renders) == 1 and not signals
    assert panel.minimum_score.value() == -1 and panel.minimum_score.text() == "Any score"
    assert panel.search.text() == "" and not panel.hide_submitted.isChecked()
    assert all(combo.currentIndex() == 0 for combo in (
        panel.discovery_filter, panel.match_status_filter, panel.filter_combo, panel.stage_filter))
    assert set(rows(panel.table)) == {first, second}
    panel.focus_job(first)
    panel.match_button.click(); wait_idle(window)
    assert window.workspace_tabs.currentWidget() is window.find_tabs
    assert window.find_tabs.currentWidget() is window.matching_panel
    assert window.matching_panel.selected_ids() == (first,)
    window.open_matching_prerequisites(); wait_idle(window)
    assert window.find_tabs.currentWidget() is window.filtering_panel
    assert window.filtering_panel.selected_ids == (first,)
    window.open_matching_selection((second,)); wait_idle(window)
    assert window.matching_panel.selected_ids() == (second,)
    window.workspace_tabs.setCurrentWidget(panel); wait_idle(window)
    window.workspace_tabs.setCurrentWidget(window.find_tabs); wait_idle(window)
    assert window.find_tabs.currentWidget() is window.matching_panel
    assert window.matching_panel.selected_ids() == (second,)
    assert provider.started == 0


def test_derived_job_stages_from_canonical_history(desktop):
    window, provider, root = desktop
    service = ScreeningService(window.db_path)
    config = AIScreeningConfigService(root).load()
    metadata = ScreeningMetadata(config.provider, config.model, config.fingerprint)
    def accepted(title):
        job = add_job(window, title)
        mark_basic(window, job)
        service.record_ai_result(job, make_ai_result(), metadata=metadata)
        return job
    scraped = add_job(window, "Scraped")
    filtered = add_job(window, "Filtered"); mark_basic(window, filtered)
    screened = accepted("AI screened")
    matched = accepted("Matched"); native(window, matched, 85)
    rejected = add_job(window, "Basic rejected"); mark_basic(window, rejected, False)
    ai_rejected = accepted("AI rejected")
    native(window, ai_rejected, 90)
    service.record_ai_result(ai_rejected, make_ai_result(AIDecision.BIN, bin_reason=BinReason.PHD), metadata=metadata)
    old = accepted("Outdated native"); native(window, old, 80, old=True)
    imported_job = accepted("Imported"); imported(window, imported_job)
    historical = accepted("Historical"); native(window, historical); change_version(window, historical)
    applied = accepted("Applied"); native(window, applied)
    review = ready_job(window, "Changed screening instructions")
    apps = ApplicationService(window.db_path)
    apps.create_from_job(matched)  # Preparation alone is not submission.
    submission = apps.create_from_job(applied)
    apps.record_submission(submission.id, date.today().isoformat())
    apps.set_archived(submission.id, True)
    change_version(window, applied)
    panel = show_database(window)
    expected = {scraped: "Scraped", filtered: "Filtered", screened: "AI screened", matched: "Matched",
                rejected: "Basic rejected", ai_rejected: "AI rejected", old: "Matched (review)",
                imported_job: "Matched (imported)", historical: "Matched (historical)",
                applied: "Applied", review: "Review required"}
    assert {job: panel.table.item(index, 15).text() for job, index in rows(panel.table).items()} == expected
    panel.stage_filter.setCurrentText("Applied")
    assert set(rows(panel.table)) == {applied}
    panel.focus_job(matched)
    assert panel.stage_filter.currentIndex() == 0
    panel.focus_job(applied)
    panel.detail_button.click(); wait_idle(window)
    assert "Stage: Applied" in panel.detail_view.toPlainText()
    assert "submission recorded" in panel.detail_view.toPlainText()
    assert provider.started == 0


def test_open_selected_stored_urls(desktop, monkeypatch):
    window, provider, _ = desktop
    values = ["https://example.test/job/1?source=stored", "http://example.test/2",
              "https://example.test/job/1?source=stored", None, "file:///secret",
              "https:///missing-host", "https://bad host.test/"]
    jobs = [add_job(window, f"URL {i}") for i in range(len(values) + 5)]
    with connect(window.db_path) as db:
        db.executemany("UPDATE jobs SET url=? WHERE id=?", zip(
            values + [f"https://example.test/extra/{i}" for i in range(5)], jobs))
    panel = show_database(window)
    opened, reports, questions = [], [], []
    monkeypatch.setattr("jobtool.qt_job_database.QDesktopServices", SimpleNamespace(
        openUrl=lambda url: opened.append(url.toString()) or True))
    monkeypatch.setattr(QMessageBox, "information", lambda *args: reports.append(args[2]))
    monkeypatch.setattr(QMessageBox, "question", lambda *args: questions.append(args[-1]) or QMessageBox.StandardButton.No)
    def select(ids):
        panel.table.clearSelection()
        for job in ids:
            panel.table.selectionModel().select(panel.table.model().index(rows(panel.table)[job], 0),
                QItemSelectionModel.SelectionFlag.Select | QItemSelectionModel.SelectionFlag.Rows)
    assert not panel.open_links_button.isEnabled()
    select(jobs[:1])
    assert panel.open_links_button.isEnabled()
    panel.open_links_button.click()
    assert opened == values[:1] and not reports
    opened.clear(); select(jobs[:7]); panel.open_links_button.click()
    assert opened == values[:2]
    assert "4 missing/invalid" in reports[-1] and "1 duplicate" in reports[-1]
    opened.clear(); select(jobs); panel.open_links_button.click()
    assert not opened and questions == [QMessageBox.StandardButton.No]
    monkeypatch.setattr(QMessageBox, "question", lambda *args: QMessageBox.StandardButton.Yes)
    panel.open_links_button.click()
    assert len(opened) == 7 and len(set(opened)) == 7
    panel.set_actions_enabled(False)
    assert not panel.open_links_button.isEnabled()
    assert not ApplicationService(window.db_path).list_summaries()
    assert provider.started == 0


def test_column_preferences_restore_and_reset(desktop, tmp_path):
    path = tmp_path / "columns.ini"
    panel = JobDatabasePanel(path)
    def visible_columns(widget):
        header = widget.table.horizontalHeader()
        return [widget.table.horizontalHeaderItem(header.logicalIndex(i)).text()
                for i in range(header.count()) if not widget.table.isColumnHidden(header.logicalIndex(i))]
    default = ["Title", "Company", "Scraped date", "Stage", "Match score", "Location"]
    assert visible_columns(panel) == default
    panel._column_actions[3].trigger()
    header = panel.table.horizontalHeader()
    header.moveSection(header.visualIndex(3), 1)
    panel.table.setColumnWidth(3, 177)
    panel._column_settings.sync()
    restored = JobDatabasePanel(path)
    assert visible_columns(restored) == ["Title", "Screening", *default[1:]]
    assert restored.table.columnWidth(3) == 177 and restored._column_actions[3].isChecked()
    restored._column_actions[3].trigger()
    restored._column_actions[3].trigger()
    assert restored.table.columnWidth(3) == 177
    restored.columns_menu.actions()[-1].trigger()
    assert visible_columns(restored) == default
    restored._column_settings.setValue(COLUMN_SETTINGS_KEY, '{"order":[0],"visible":[0],"widths":[999]}')
    restored._column_settings.sync()
    invalid = JobDatabasePanel(path)
    assert visible_columns(invalid) == default
    for widget in (panel, restored, invalid):
        widget.close()


def test_evidence_choices_and_invalidating_preflight(desktop):
    window, provider, root = desktop
    ready_job(window)
    panel = show_matching(window)
    panel.preflight_button.click(); wait_idle(window)
    assert panel.plan.plan.config.evidence.source_count == 1
    panel.include_cv.setChecked(True)
    assert panel.plan is None
    panel.include_skills.setChecked(True)
    panel.guidance_combo.setCurrentIndex(1)
    wait_until(lambda: not window._matching_dirty and not window.busy)
    assert "Master cv — Included" in panel.evidence_view.toPlainText()
    assert "Transferable skills — Included" in panel.evidence_view.toPlainText()
    panel.preflight_button.click(); wait_idle(window)
    assert panel.plan.plan.config.evidence.source_count == 3
    assert panel.plan.plan.config.applicant_guidance == "Synthetic applicant guidance"
    panel.guidance_combo.setCurrentIndex(2); panel.guidance_text.setPlainText("One explicit guidance source")
    wait_until(lambda: not window._matching_dirty and not window.busy)
    assert panel.plan is None and panel.config_options().applicant_comments_file is None
    (root / "My_Profile/Master_CV.tex").unlink()
    panel.reload_button.click(); wait_idle(window)
    assert not panel.run_button.isEnabled() and "missing" in panel.evidence_view.toPlainText().lower()
    panel.include_cv.setChecked(False)
    wait_until(lambda: not window._matching_dirty and not window.busy)
    assert panel.preflight_button.isEnabled()
    write(root, "prompts/Candidate_Profile.txt", "Candidate profile template\nSynthetic content")
    panel.reload_button.click(); wait_idle(window)
    assert not panel.preflight_button.isEnabled() and "template" in panel.evidence_view.toPlainText().lower()
    assert provider.started == 0


def test_frozen_plan_modes_and_decline_then_run(desktop, monkeypatch):
    window, provider, root = desktop
    pending, old, outdated = [ready_job(window, title) for title in ("Pending", "Imported", "Outdated")]
    imported(window, old); native(window, outdated, old=True)
    panel = show_matching(window)
    panel.preflight_button.click(); wait_idle(window)
    assert panel.plan.plan.preflight.planned_assessments == 1 and panel.plan.plan.preflight.imported_only == 1
    assert "Maximum provider invocation ceiling: 3" in panel.preflight_view.toPlainText()
    panel.mode_combo.setCurrentIndex(1); panel.preflight_button.click(); wait_idle(window)
    assert panel.plan.plan.preflight.planned_assessments == 1 and panel.plan.plan.preflight.outdated_native == 1
    panel.mode_combo.setCurrentIndex(2); panel.set_selection((old,))
    panel.preflight_button.click(); wait_idle(window)
    frozen = panel.plan
    assert frozen.plan.job_ids == (old,) and "Force may repeat" in plan_text(frozen)
    assert "Unlimited" in plan_text(frozen)
    panel.run_button.click(); wait_idle(window)
    assert provider.started == 0 and panel.plan is frozen
    original = frozen.plan.config.evidence.documents[0].text
    monkeypatch.setattr(QMessageBox, "question", lambda *args: QMessageBox.StandardButton.Yes)
    confirmations = approve(panel, monkeypatch)
    panel.run_button.click(); wait_idle(window)
    assert confirmations == [frozen] and provider.started == provider.closed == 1
    assert provider.requests[0].config.evidence.documents[0].text == original
    assert provider.requests[0].provenance == frozen.plan.config.provenance
    assert not window.verification.path.exists()  # Injected mock is never evidence of compatibility.
    assert provider.worker_ids[0] != threading.get_ident()
    assert panel.latest_summary.counts.applicable_successful == 1
    assert window.task_coordinator.last_result.state is TaskState.SUCCEEDED
    assert not MatchingService(window.db_path).get_history(pending)
    assert MatchingService(window.db_path).get_current_state(old).effective_score == 82
    assert "Actual or potentially sent requests 1" in panel.summary_view.toPlainText()


def test_empty_zero_missing_credentials_and_changed_confirmation(desktop, monkeypatch):
    window, provider, _ = desktop
    job = ready_job(window)
    panel = show_matching(window)
    panel.set_selection(())
    panel.preflight_button.click(); wait_idle(window)
    assert panel.plan.plan.preflight.selected == 0
    panel.run_button.click(); wait_idle(window); assert provider.started == 0
    panel.set_selection((job,)); panel.limit_combo.setCurrentIndex(panel.limit_combo.count() - 1); panel.limit_spin.setValue(0)
    panel.preflight_button.click(); wait_idle(window)
    assert panel.plan.plan.preflight.invocation_ceiling == 0
    panel.run_button.click(); wait_idle(window); assert provider.started == 0
    panel.limit_combo.setCurrentIndex(0); panel.preflight_button.click(); wait_idle(window)
    def change_scope(_plan):
        panel.scope_combo.setCurrentIndex(0)
        return True
    monkeypatch.setattr(panel, "confirm_plan", change_scope)
    panel.run_button.click(); wait_idle(window); assert provider.started == 0
    panel.preflight_button.click(); wait_idle(window)
    def lose_credentials(_plan):
        monkeypatch.setenv("OPENAI_API_KEY", "")
        return True
    monkeypatch.setattr(panel, "confirm_plan", lose_credentials)
    panel.run_button.click(); wait_idle(window)
    assert provider.started == 0 and "check credentials" in panel.summary_view.toPlainText()
    assert window.task_coordinator.last_result.state is TaskState.FAILED


@pytest.mark.parametrize("failure", ["factory", "lazy", "persistence", "cleanup", "retry"])
def test_accounting_separates_local_failures_invocations_sent_validated_and_persisted(desktop, monkeypatch, failure):
    window, provider, _ = desktop
    job = ready_job(window)
    panel = show_matching(window); approve(panel, monkeypatch)
    if failure == "factory":
        provider.factory_error = True
    elif failure == "lazy":
        provider.actions = [AIProviderError(ProviderErrorKind.AUTHENTICATION, request_sent=False)]
    elif failure == "persistence":
        def fail(*_args, **_kwargs):
            raise sqlite3.OperationalError("private persistence detail")
        monkeypatch.setattr(MatchingService, "record_guarded_outcome", fail)
    elif failure == "cleanup":
        provider.cleanup_error = True
    else:
        provider.actions = [AIProviderError(ProviderErrorKind.SERVER, response_received=True, usage=TokenUsage(input_tokens=0)), response(0, TokenUsage(output_tokens=0))]
    panel.run_button.click(); wait_idle(window)
    summary = panel.latest_summary
    assert summary is not None
    c, u = summary.counts, summary.usage
    assert c.processed == 1
    if failure == "factory":
        assert c.failed == c.local_pre_request_failures == 1 and c.logical_assessments == c.provider_invocations == u.request_attempts == 0
    elif failure == "lazy":
        assert c.failed == c.logical_assessments == c.provider_invocations == 1 and u.request_attempts == 0
    elif failure == "persistence":
        assert u.successful_responses == 1 and c.persisted_assessments == 0 and c.failed == 1
    elif failure == "cleanup":
        assert c.persisted_assessments == c.applicable_successful == u.successful_responses == 1
    else:
        assert c.retries == 1 and c.provider_invocations == u.request_attempts == 2
        assert u.input_tokens.total == 0 and u.input_tokens.reported_requests == 1 and u.total_tokens.total is None
        assert "partial" in panel.summary_view.toPlainText()
    assert summary.status is (AIWorkflowStatus.COMPLETED if failure == "retry" else AIWorkflowStatus.FAILED)
    assert "private" not in panel.summary_view.toPlainText().lower()
    assert f"Actual or potentially sent requests {u.request_attempts}" in panel.summary_view.toPlainText()
    assert f"Validated responses {u.successful_responses} · Persisted assessments {c.persisted_assessments}" in panel.summary_view.toPlainText()


def test_cancellation_and_global_gate_during_inflight_request(desktop, monkeypatch):
    window, provider, _ = desktop
    first, second = ready_job(window), ready_job(window, "Other")
    started, release = threading.Event(), threading.Event()
    def block(_request):
        started.set()
        assert release.wait(5)
        return response()
    provider.actions = [block]
    panel = show_matching(window); approve(panel, monkeypatch)
    window.resize(820, 600); window.show()
    panel.run_button.click()
    try:
        wait_until(started.is_set)
        assert window.busy and not window.database_button.isEnabled() and window.filtering_panel.basic_button.isEnabled()
        assert all(not action.isEnabled() for action in window.database_menu.actions())
        assert panel.cancel_button.isVisible() and panel.cancel_button.isEnabled()
        assert window.width() == 820 and window.height() == 600
        with pytest.raises(RuntimeError):
            window.run_background("Conflicting operation", lambda _ctx: None, None)
        panel.cancel_button.click()
        assert "Cancelling" in panel.operation_label.text() and window.busy
    finally:
        release.set()
    wait_idle(window)
    assert panel.latest_summary.status is AIWorkflowStatus.CANCELLED
    assert panel.latest_summary.counts.persisted_assessments == 1 and panel.latest_summary.unprocessed == 1
    assert len(provider.requests) == provider.closed == 1
    assert MatchingService(window.db_path).get_current_state(first).effective_score == 82
    assert not MatchingService(window.db_path).get_history(second)


def test_retry_cancellation_and_superseded_paid_response(desktop, monkeypatch):
    window, provider, _ = desktop
    job = ready_job(window)
    provider.actions = [AIProviderError(ProviderErrorKind.SERVER, retry_after=2, usage=TokenUsage(total_tokens=5))]
    panel = show_matching(window); approve(panel, monkeypatch)
    panel.run_button.click()
    wait_until(lambda: "Waiting before retry" in panel.operation_label.text())
    panel.cancel_button.click(); wait_idle(window)
    assert panel.latest_summary.cancelled and panel.latest_summary.usage.total_tokens.total == 5
    assert len(provider.requests) == 1
    def supersede(_request):
        ScreeningService(window.db_path).record_deterministic_result(job, DeterministicScreeningResult(False, "Synthetic exclusion"),
            metadata=ScreeningMetadata(prompt_hash=FilterConfigService(window.project_root).load().fingerprint))
        return response()
    provider.actions = [supersede]
    panel.run_button.click(); wait_idle(window)
    assert panel.latest_summary.counts.superseded_successful == 1
    assert panel.latest_summary.usage.successful_responses == 1 and panel.latest_summary.counts.persisted_assessments == 1
    assert MatchingService(window.db_path).get_current_state(job).effective_score is None
    assert any("superseded" in panel.issues.item(i).text().lower() for i in range(panel.issues.count()))


def test_invalid_rules_and_filtering_navigation(desktop):
    window, provider, root = desktop
    job = ready_job(window)
    native(window, job, 82)
    (root / "filters/Basic_filters.py").write_text("invalid rules!", encoding="utf-8")
    panel = show_matching(window)
    assert "Rules unavailable" in panel.config_label.text() and "Ready locally —" in panel.overview_label.text()
    assert panel.table.item(rows(panel.table)[job], 3).text() == "82"
    assert not panel.run_button.isEnabled()
    panel.set_selection((job,)); panel.filtering_button.click(); wait_idle(window)
    assert window.find_tabs.currentWidget() is window.filtering_panel
    assert window.filtering_panel.selected_ids == (job,)
    assert provider.started == 0


def test_local_request_preparation_failure_has_no_paid_invocation(desktop, monkeypatch):
    from jobtool.services.matching_config import MatchingConfigSnapshot, MatchingConfigError
    window, provider, _ = desktop
    job = ready_job(window)
    panel = show_matching(window); approve(panel, monkeypatch)
    def fail(*_args, **_kwargs):
        raise MatchingConfigError("Synthetic invalid vacancy input")
    monkeypatch.setattr(MatchingConfigSnapshot, "prepare_request", fail)
    panel.run_button.click(); wait_idle(window)
    c, u = panel.latest_summary.counts, panel.latest_summary.usage
    assert c.skipped == c.local_pre_request_failures == 1
    assert c.logical_assessments == c.provider_invocations == u.request_attempts == provider.started == 0
    assert not MatchingService(window.db_path).get_history(job)
    assert "Local pre-request failures 1" in panel.summary_view.toPlainText()
    assert panel.latest_summary.issues[0].category == "request_preparation"


def test_unknown_native_freshness_large_input_warning_and_review_without_configuration(desktop):
    from jobtool.services.candidate_evidence import LARGE_TEXT_CHARACTERS
    window, provider, root = desktop
    job = ready_job(window); native(window, job, 83)
    write(root, "prompts/Candidate_Profile.txt", "Synthetic research methods. " * (LARGE_TEXT_CHARACTERS // 20 + 1))
    panel = show_matching(window)
    assert "large" in panel.evidence_view.toPlainText().lower()
    assert panel.table.item(rows(panel.table)[job], 5).text() == "Outdated native"
    (root / "prompts/Candidate_Profile.txt").unlink()
    panel.reload_button.click(); wait_idle(window)
    assert panel.table.item(rows(panel.table)[job], 3).text() == "83"
    assert panel.table.item(rows(panel.table)[job], 5).text() == "Native freshness unknown"
    assert panel.table.item(rows(panel.table)[job], 6).text() == "Unknown"
    assert "Current —" in panel.overview_label.text() and not panel.run_button.isEnabled()
    assert provider.started == 0


def test_stored_vacancy_and_matching_text_render_as_literal_text(desktop):
    from jobtool.services.matching import MatchingResult, MatchLevel
    window, provider, _ = desktop
    title = '<img src="https://synthetic.invalid/unused.png">'
    job = ready_job(window, title)
    service = MatchingService(window.db_path)
    guard = service.capture_guard(job, rule_fingerprint=FilterConfigService(window.project_root).load().fingerprint,
                                  provenance=MatchingConfigService(window.project_root).prepare().provenance)
    stored = '<a href="https://synthetic.invalid/unused">Literal rationale</a>'
    service.record_success(guard, MatchingResult(95, MatchLevel.EXCELLENT, stored, "Example gap", stored))
    panel = show_matching(window)
    cell = panel.table.item(rows(panel.table)[job], 0)
    assert cell.text() == title and "&lt;img" in cell.toolTip() and "<img" not in cell.toolTip()
    panel.set_selection((job,))
    assert stored in panel.detail_view.toPlainText()
    assert provider.started == 0


def test_cancelled_preflight_and_presentation_failure_preserve_task_results(desktop, monkeypatch):
    from jobtool import qt_matching
    window, provider, _ = desktop
    job = ready_job(window)
    panel = show_matching(window)
    actual = qt_matching.prepare_matching_plan
    started = threading.Event()
    def slow(*args):
        context = args[-1]
        started.set()
        while not context.cancellation_requested:
            time.sleep(0.005)
        context.raise_if_cancelled()
    monkeypatch.setattr(qt_matching, "prepare_matching_plan", slow)
    panel.preflight_button.click(); wait_until(started.is_set)
    assert window.busy and window.background_cancellable
    panel.cancel_button.click(); wait_idle(window)
    assert panel.plan is None and provider.started == 0
    monkeypatch.setattr(qt_matching, "prepare_matching_plan", actual)
    approve(panel, monkeypatch)
    original_set = panel.summary_view.setPlainText
    failed = []
    def one_failure(text):
        if text.startswith("Matching —") and not failed:
            failed.append(True)
            raise RuntimeError("Private presentation error")
        return original_set(text)
    monkeypatch.setattr(panel.summary_view, "setPlainText", one_failure)
    panel.run_button.click(); wait_idle(window)
    assert failed and panel.latest_summary.counts.persisted_assessments == 1
    assert panel.latest_summary.usage.total_tokens.total == 18
    assert "Matching — Completed" in panel.summary_view.toPlainText()
    assert MatchingService(window.db_path).get_current_state(job).effective_score == 82
    assert window.task_coordinator.last_result.value == panel.latest_summary


def test_safe_shutdown_during_matching_and_cancellation_before_execution(desktop, monkeypatch):
    from jobtool.services.contracts import TaskCancelled, TaskContext
    from jobtool.services.matching_workspace import run_confirmed_matching
    window, provider, _ = desktop
    ready_job(window); ready_job(window, "Other")
    panel = show_matching(window)
    panel.preflight_button.click(); wait_idle(window)
    with pytest.raises(TaskCancelled):
        run_confirmed_matching(panel.plan, TaskContext(cancellation_check=lambda: True), lambda _: None, provider)
    assert provider.started == 0
    started, release = threading.Event(), threading.Event()
    def block(_request):
        started.set()
        assert release.wait(5)
        return response()
    provider.actions = [block]
    approve(panel, monkeypatch)
    monkeypatch.setattr(QMessageBox, "question", lambda *_args, **_kw: QMessageBox.StandardButton.Yes)
    window.show(); panel.run_button.click()
    try:
        wait_until(started.is_set)
        assert not window.close() and window.closing_after_task and window.busy
        assert window.cancellation_requested
    finally:
        release.set()
    wait_idle(window)
    wait_until(lambda: not window.isVisible())
    assert panel.latest_summary.cancelled and panel.latest_summary.counts.persisted_assessments == 1
    assert provider.closed == 1


def test_combined_large_population_read_and_table_render(desktop, monkeypatch):
    from contextlib import contextmanager
    from jobtool.services import matching as matching_module
    from jobtool.services.matching_workspace import read_desktop_workspace
    window, provider, root = desktop
    first, second = ready_job(window), ready_job(window, "Imported sample")
    native(window, first, 82); imported(window, second, 90, "Strong")
    with connect(window.db_path) as db:
        native_template = dict(db.execute("SELECT * FROM matching_runs WHERE job_id=?", (first,)).fetchone())
        screening_rows = [dict(row) for row in db.execute("SELECT * FROM screening_runs WHERE job_id=? ORDER BY id", (first,))]
        vacancy = dict(title="Synthetic vacancy", company="Example Lab", location="Berlin", description="Synthetic description")
    queries, decoded = [], []
    original_decoder = MatchingService._attempt_from_row

    @contextmanager
    def traced_connect(path, **kwargs):
        with connect(path, **kwargs) as db:
            db.set_trace_callback(queries.append)
            yield db

    def decoder(row):
        decoded.append(row["id"])
        return original_decoder(row)

    monkeypatch.setattr(matching_module, "connect", traced_connect)
    monkeypatch.setattr(MatchingService, "_attempt_from_row", staticmethod(decoder))
    options = window.matching_panel.config_options()
    small = read_desktop_workspace(window.db_path, root, options)
    assert len(small.matching.rows) == 2
    baseline = len(queries)
    queries.clear(); decoded.clear()
    with connect(window.db_path) as db:
        for i in range(1000):
            fields = {**vacancy, "title": f"Synthetic vacancy {i}"}
            job = db.execute("INSERT INTO jobs(title,company,location,description) VALUES(?,?,?,?)", tuple(fields.values())).lastrowid
            vid = db.execute("INSERT INTO job_versions(job_id,snapshot_json) VALUES(?,?)", (job, json.dumps(fields))).lastrowid
            attempts = [db.execute("""INSERT INTO screening_runs(job_id,input_version_id,status,result_json,provider,model,prompt_hash)
                              VALUES(?,?,?,?,?,?,?)""", (job, vid, row["status"], row["result_json"], row["provider"], row["model"], row["prompt_hash"])).lastrowid
                        for row in screening_rows]
            if i % 10 == 0:
                db.executemany("INSERT INTO matching_runs(job_id,status,legacy_score,legacy_level,source_db,source_row_id) VALUES(?,?,?,?,?,?)",
                               [(job, "COMPLETED", 88, "Strong", "jobs.db", job)] * 12)
            else:
                raw = json.loads(native_template["result_json"])
                raw["guard"].update(job_id=job, version_id=vid, deterministic_attempt_id=attempts[0], screening_attempt_id=attempts[1])
                db.executemany("""INSERT INTO matching_runs(job_id,input_version_id,status,result_json,provider,model,prompt_hash)
                               VALUES(?,?,?,?,?,?,?)""", [(job, vid, "SUCCEEDED", json.dumps(raw), native_template["provider"],
                                                           native_template["model"], native_template["prompt_hash"])] * 12)
    start = time.perf_counter()
    data = read_desktop_workspace(window.db_path, root, options)
    read_seconds = time.perf_counter() - start
    assert len(data.screening.rows) == len(data.matching.rows) == 1002
    assert data.matching.overview.accepted == 1002
    assert len(queries) == baseline and len(decoded) == 1002
    start = time.perf_counter()
    window.matching_panel.set_workspace(data.matching)
    window.jobs_panel.load_rows(data.screening.rows, data.matching.rows)
    table_seconds = time.perf_counter() - start
    assert window.matching_panel.table.rowCount() == window.jobs_panel.table.rowCount() == 1002
    assert len(queries) == baseline
    start = time.perf_counter()
    window.jobs_panel.stage_filter.setCurrentText("Matched (imported)")
    window.jobs_panel.reset_filters()
    reset_seconds = time.perf_counter() - start
    assert window.jobs_panel.table.rowCount() == 1002 and len(queries) == baseline
    print(f"Combined 1002 vacancies / 12002 matching rows: {len(queries)} traced statements, {len(decoded)} matching payloads, "
          f"read {read_seconds:.3f}s, populate both tables {table_seconds:.3f}s, stage filter and reset {reset_seconds:.3f}s")
    assert provider.started == 0


def test_visual_layout_and_confirmation_synthetic(desktop, tmp_path):
    from PySide6.QtWidgets import QDialogButtonBox
    window, provider, _ = desktop
    ids = [ready_job(window, title) for title in ("Principal Research Scientist", "Photonics Engineer", "Materials Researcher",
           "Computational Scientist", "Applied Physics Fellow", "Systems Engineer", "Laboratory Scientist", "Research Associate")]
    native(window, ids[0], 95); native(window, ids[1], 86); imported(window, ids[2], 92, "Strong")
    native(window, ids[3], 78, old=True); native(window, ids[4], 68); change_version(window, ids[4])
    native(window, ids[5], 0)
    panel = show_matching(window); panel.set_selection((ids[0],))
    output = Path(os.environ.get("JOBTOOL_VISUAL_OUTPUT", str(tmp_path / "visuals")))
    output.mkdir(parents=True, exist_ok=True)
    window.show()
    sizes = [(1040, 700), (820, 600)]
    if QApplication.platformName() == "windows":
        available = window.screen().availableGeometry()
        larger = (min(1440, available.width() - 32), min(900, available.height() - 48))
        if larger[0] > 1040 and larger[1] >= 600:
            sizes.append(larger)
    else:
        sizes.append((1440, 900))
    for width, height in sizes:
        window.resize(width, height)
        QApplication.processEvents()
        assert window.width() == width and window.height() == height
        assert not panel.preflight_button.isVisible() and not panel.mode_combo.isVisible()
        for control in (panel.advanced_button, panel.run_button, panel.cancel_button, panel.table, panel.detail_tabs):
            assert control.isVisible() and control.width() > 25 and control.height() > 15
            position = control.mapTo(window, control.rect().bottomRight())
            assert 0 <= position.x() < width and 0 <= position.y() < height
        assert panel.table.height() >= 95
        assert window.grab().save(str(output / f"matching_{width}.png"))
        if width == 820:
            panel.scope_combo.setCurrentIndex(panel.scope_combo.findData("since"))
            panel.advanced_button.setChecked(True)
            QApplication.processEvents()
            assert window.width() == 820 and window.height() == 600
            assert panel.scope_date.isVisible() and panel.mode_combo.isVisible()
            assert window.rect().contains(panel.scope_date.mapTo(window, panel.scope_date.rect().bottomRight()))
            panel.advanced_button.setChecked(False)
            panel.scope_combo.setCurrentIndex(0)
            panel.more_filters_button.setChecked(True)
            QApplication.processEvents()
            assert window.width() == 820 and window.height() == 600
            panel.more_filters_button.setChecked(False)
            panel.review_button.setChecked(False)
            QApplication.processEvents()
            assert panel.table.height() >= 180 and window.grab().save(str(output / "matching_820_table.png"))
            panel.more_filters_button.setChecked(True)
            QApplication.processEvents()
            assert panel.company_filter.isVisible() and panel.location_filter.isVisible()
            assert window.width() == 820 and window.height() == 600
            panel.more_filters_button.setChecked(False)
            panel.review_button.setChecked(True)
    panel.table.parentWidget().setSizes([190, 400])
    QApplication.processEvents(); assert window.grab().save(str(output / "matching_details.png"))
    window.resize(1040, 700); panel.detail_tabs.setCurrentWidget(panel.provenance_view)
    QApplication.processEvents(); assert window.grab().save(str(output / "matching_provenance.png"))
    panel.scope_combo.setCurrentIndex(0)
    panel.preflight_button.click(); wait_idle(window)
    assert panel.plan is not None
    captured = []
    def capture():
        dialog = QApplication.activeModalWidget() or next((child for child in panel.findChildren(QDialog) if child.isVisible()), None)
        if isinstance(dialog, QDialog):
            buttons = dialog.findChild(QDialogButtonBox)
            if buttons is not None:
                captured.append(buttons.button(QDialogButtonBox.StandardButton.No).isDefault())
                captured.append(dialog.grab().save(str(output / "matching_confirmation.png")))
            dialog.reject()
    QTimer.singleShot(100, capture)
    assert not type(panel).confirm_plan(panel, panel.plan)
    assert captured == [True, True] and provider.started == 0
    print(f"Qt platform {QApplication.platformName()}, tested logical window sizes: {sizes}")


def test_round2_matching_date_scope_preserves_historical_imported_and_retries(desktop, monkeypatch):
    from PySide6.QtCore import QDate
    window, provider, _ = desktop
    historical, legacy, new, unknown = [ready_job(window, title) for title in ("Historical", "Imported", "New", "Unknown")]
    native(window, historical)
    change_version(window, historical)
    mark_basic(window, historical)
    ScreeningService(window.db_path).record_ai_result(historical, make_ai_result(), metadata=ScreeningMetadata("synthetic", "screening", "prompt"))
    imported(window, legacy)
    with connect(window.db_path) as db:
        db.execute("UPDATE jobs SET first_seen='2026-12-25'")
        db.execute("UPDATE jobs SET first_seen=NULL WHERE id=?", (unknown,))
    service = MatchingService(window.db_path)
    before = service.get_history(historical), service.get_history(legacy)
    panel = show_matching(window)
    panel.scope_combo.setCurrentIndex(panel.scope_combo.findData("since"))
    panel.scope_date.setDate(QDate(2026, 12, 25))
    confirmations = approve(panel, monkeypatch)
    panel.run_button.click(); wait_idle(window)
    assert len(confirmations) == 1 and len(provider.requests) == 1
    assert confirmations[0].plan.preflight.planned_assessments == 1
    assert (service.get_history(historical), service.get_history(legacy)) == before
    assert service.get_current_state(new).effective_score == 82
    assert service.get_history(unknown) == ()


@pytest.mark.parametrize("change", ["configuration", "model", "epoch"])
def test_round2_matching_confirmation_invalidates_on_change(desktop, monkeypatch, change):
    window, provider, root = desktop
    ready_job(window)
    panel = show_matching(window)
    def answer(_plan):
        assert provider.started == 0 and window.busy
        if change == "configuration":
            write(root, "prompts/Candidate_Profile.txt", "Changed synthetic candidate evidence")
        elif change == "model":
            monkeypatch.setenv("MATCHING_MODEL", "different-synthetic-model")
        else:
            window.database_generation += 1
        return True
    monkeypatch.setattr(panel, "confirm_plan", answer)
    panel.run_button.click(); wait_idle(window)
    assert provider.started == 0


def test_round2_matching_reevaluation_requires_additional_confirmation(desktop, monkeypatch):
    window, provider, _ = desktop
    job = ready_job(window)
    imported(window, job)
    panel = show_matching(window)
    panel.advanced_button.setChecked(True)
    panel.mode_combo.setCurrentIndex(2)
    confirmations = approve(panel, monkeypatch)
    questions = []
    def decline(*args):
        questions.append(args)
        assert args[4] == QMessageBox.StandardButton.No and window.busy
        return QMessageBox.StandardButton.No
    monkeypatch.setattr(QMessageBox, "question", decline)
    panel.run_button.click(); wait_idle(window)
    assert len(questions) == 1 and not confirmations and provider.started == 0
    assert "Existing historical results" in questions[0][2]
    panel.advanced_button.setChecked(False)
    assert panel.mode_combo.currentData() == MatchingMode.PENDING.value
    panel.set_selection(())
    window.open_matching_prerequisites(); wait_idle(window)
    assert window.filtering_panel.scope_combo.currentData() == "selected"
    assert window.filtering_panel.selected_ids == ()
