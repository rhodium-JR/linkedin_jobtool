from __future__ import annotations

import json
import os
from pathlib import Path
import threading
import time

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PySide6.QtCore import Qt, QItemSelectionModel
from PySide6.QtWidgets import QApplication, QMessageBox
from PySide6.QtGui import QFont, QFontDatabase

from jobtool.data import connect
from jobtool.qt_screening import ScreeningPhase, usage_text
from jobtool.services.ai_screening import AIScreeningMode, AIWorkflowStatus
from jobtool.services.ai_screening_provider import AIProviderError, AIProviderResponse, ProviderErrorKind
from jobtool.services.ai_usage import AIRequestUsage, AIUsageTotals, TokenUsage
from jobtool.services.filter_config import FilterConfigService
from jobtool.services.filtering import FilteringMode
from jobtool.services.jobs import SQLiteJobRepository
from jobtool.services.screening import DeterministicScreeningResult, ScreeningMetadata, ScreeningService, ScreeningStage, ScreeningState
from jobtool.services.search_config import SearchConfigService
from jobtool.services.tasks import TaskState
from jobtool.ui import MainWindow


def wait_idle(window, timeout=10):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        QApplication.processEvents()
        if not window.busy:
            QApplication.processEvents()
            if not window.busy:
                return
        time.sleep(0.005)
    pytest.fail(f"Window stayed busy: {window.filtering_panel.phase} / {window.task_status.text()}")


def wait_until(predicate, timeout=5):
    deadline = time.monotonic() + timeout
    while not predicate() and time.monotonic() < deadline:
        QApplication.processEvents()
        time.sleep(0.005)
    assert predicate()


def write_config(root, *, rules="return [('Intern', 'Synthetic exclusion')], [], [], []", prompt="{preferences} {title} {description}"):
    (root / "filters").mkdir(parents=True, exist_ok=True)
    (root / "prompts").mkdir(parents=True, exist_ok=True)
    (root / "filters/Basic_filters.py").write_text(f"def get_filters():\n    {rules}\n", encoding="utf-8")
    (root / "prompts/01_Filter_prompt.txt").write_text(prompt, encoding="utf-8")
    (root / "prompts/Search_Preferences.txt").write_text("Synthetic preferences", encoding="utf-8")


def response(decision="KEEP", usage=TokenUsage(10, 4, 14, 0, 2)):
    return AIProviderResponse(json.dumps({"summary": "Synthetic work", "job_type": "Industry", "phd_requirement": "Not required",
        "subject_area": "Research", "seniority": "Mid", "experience_years": 0, "working_language": "English", "decision": decision,
        "bin_reason": None if decision == "KEEP" else "Other", "reason": "Synthetic rationale"}), usage)


class FakeFactory:
    def __init__(self):
        self.started = self.closed = 0
        self.calls = []
        self.actions = []
        self.worker_ids = []

    def __call__(self, _resolver):
        owner = self
        owner.started += 1
        owner.worker_ids.append(threading.get_ident())
        class Fake:
            def __enter__(self):
                return self
            def __exit__(self, *_):
                owner.closed += 1
            def request(self, request):
                owner.calls.append(request)
                action = owner.actions.pop(0) if owner.actions else response()
                if isinstance(action, Exception):
                    raise action
                return action(request) if callable(action) else action
        return Fake()


@pytest.fixture
def desktop(tmp_path, monkeypatch):
    root = tmp_path / "project"
    write_config(root)
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "appdata"))
    monkeypatch.setenv("OPENAI_API_KEY", "synthetic-key")
    monkeypatch.setenv("FILTER_MODEL", "synthetic-model")
    for name in ("OPENAI_BASE_URL", "OPENAI_ORG_ID", "OPENAI_PROJECT_ID"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr("jobtool.ui.readiness", lambda *args, **kwargs: [])
    monkeypatch.setattr(SearchConfigService, "load", lambda self: ())
    monkeypatch.setattr(QMessageBox, "question", lambda *a, **k: QMessageBox.StandardButton.No)
    app = QApplication.instance() or QApplication([])
    # The sandbox's offscreen Qt platform has no system font registry.
    # Load a standard Windows face for readable representative renderings.
    font = Path(r"C:\Windows\Fonts\segoeui.ttf")
    if not QFontDatabase.families() and font.is_file():
        if QFontDatabase.addApplicationFont(str(font)) >= 0:
            app.setFont(QFont("Segoe UI", 10))
    provider = FakeFactory()
    window = MainWindow(project_root=root, database_path=tmp_path / "canonical.sqlite3", ai_provider_factory=provider)
    yield window, provider, root
    if window.busy:
        window.request_background_cancellation()
        wait_idle(window)
    window.close()
    app.processEvents()


def add_job(window, title="Research Engineer", *, archived=False, versioned=True):
    fields = {"title": title, "description": "Synthetic work", "company": "Example Lab", "location": "Berlin"}
    repo = SQLiteJobRepository(window.db_path)
    job = repo.create(fields)
    with connect(window.db_path) as db:
        if versioned:
            db.execute("INSERT INTO job_versions(job_id,snapshot_json) VALUES(?,?)", (job["id"], json.dumps(fields)))
        if archived:
            db.execute("UPDATE jobs SET archived_at='2026-01-01' WHERE id=?", (job["id"],))
    return job["id"]


def mark_basic(window, job_id, passed=True):
    fingerprint = FilterConfigService(window.project_root).load().fingerprint
    return ScreeningService(window.db_path).record_deterministic_result(job_id,
        DeterministicScreeningResult(passed, None if passed else "Exclusion"), metadata=ScreeningMetadata(prompt_hash=fingerprint))


def show_filtering(window):
    window.workspace_tabs.setCurrentWidget(window.find_tabs)
    window.find_tabs.setCurrentWidget(window.filtering_panel)
    wait_idle(window)
    return window.filtering_panel


def show_database(window):
    window.workspace_tabs.setCurrentWidget(window.jobs_panel)
    wait_idle(window)
    return window.jobs_panel


def confirm(monkeypatch, answer=QMessageBox.StandardButton.Yes):
    questions = []
    def ask(_parent, title, text, *_args, **_kwargs):
        questions.append((title, text))
        return answer
    monkeypatch.setattr(QMessageBox, "question", ask)
    return questions


@pytest.mark.parametrize("changed", [False, True])
def test_queue_screening_and_basic_with_frozen_scope(desktop,monkeypatch,changed):
    window,provider,root=desktop
    ready=add_job(window);mark_basic(window,ready)
    unfiltered=add_job(window,"Other Engineer")
    panel=show_filtering(window)
    entered,release=threading.Event(),threading.Event()
    def hold(ctx):
        entered.set();assert release.wait(20)
    window.run_background("Synthetic primary",hold,None,processing=True)
    questions=confirm(monkeypatch)
    try:
        wait_until(entered.is_set)
        panel.set_selection((unfiltered,))
        panel.start_basic(False)
        wait_until(lambda:len(window.review_queue.items)==1 and window._interactive_thread is None)
        panel.set_selection((ready,))
        panel.start_ai()
        wait_until(lambda:len(window.review_queue.items)==2 and window._interactive_thread is None)
        assert provider.started==0 and len(questions)==1
        if changed:
            (root/"prompts/01_Filter_prompt.txt").write_text("Changed {preferences} {title} {description}",encoding="utf-8")
    finally:release.set()
    wait_until(lambda:len(window.review_queue.history)==2,timeout=20)
    wait_idle(window)
    assert [i.status for i in window.review_queue.history]==["Completed","Requires attention" if changed else "Completed"]
    assert len(provider.calls)==(0 if changed else 1)
    assert len(questions)==1


def test_readiness_and_basic_without_ai_credentials(desktop, monkeypatch):
    window, provider, root = desktop
    monkeypatch.setenv("OPENAI_API_KEY", "")
    (root / "prompts/01_Filter_prompt.txt").unlink()
    keep = add_job(window)
    excluded = add_job(window, "Intern")
    panel = show_filtering(window)
    assert panel.basic_mode.currentData() == FilteringMode.PENDING.value
    assert panel.ai_mode.currentData() == AIScreeningMode.PENDING.value
    assert panel.basic_button.isEnabled() and panel.full_button.isEnabled()
    assert not panel.ai_button.isEnabled() and not panel.preflight_button.isEnabled()
    assert "Missing" in panel.config_label.text() and "Validated" in panel.config_label.text()
    panel.basic_button.click()
    wait_idle(window)
    assert panel.latest_basic.counts.passed == panel.latest_basic.counts.rejected == 1
    assert "Basic filtering completed" in window.task_status.text()
    assert provider.started == 0
    assert ScreeningService(window.db_path).get_current_state(keep).state is ScreeningState.BASIC_PASSED
    assert ScreeningService(window.db_path).get_current_state(excluded).state is ScreeningState.BASIC_REJECTED
    assert "Unfiltered 0" in panel.overview_label.text()


def test_invalid_rules_and_missing_database_are_visible(desktop):
    window, provider, root = desktop
    (root / "filters/Basic_filters.py").write_text("not valid!", encoding="utf-8")
    panel = show_filtering(window)
    assert not panel.basic_button.isEnabled()
    assert "Could not load" in panel.config_label.text()
    write_config(root)
    panel.reload_button.click(); wait_idle(window)
    assert panel.basic_button.isEnabled()
    window.db_path = root / "unavailable.sqlite3"
    panel.reload_button.click(); wait_idle(window)
    assert not panel.basic_button.isEnabled() and "unavailable" in panel.config_label.text().lower()
    assert not window.db_path.exists() and provider.started == 0


def test_preflight_background_zero_requests_and_immutable_confirmed_snapshot(desktop, monkeypatch):
    from jobtool import qt_screening
    window, provider, root = desktop
    job = add_job(window); mark_basic(window, job)
    panel = show_filtering(window)
    main_thread = threading.get_ident()
    seen = []
    original = qt_screening.prepare_preflight
    def monitored(*args, **kwargs):
        seen.append(threading.get_ident())
        return original(*args, **kwargs)
    monkeypatch.setattr(qt_screening, "prepare_preflight", monitored)
    panel.preflight_button.click(); wait_idle(window)
    plan = panel.plan
    assert seen and seen[0] != main_thread and provider.started == 0
    assert plan.preflight.planned_assessments == 1
    assert "Potential maximum provider invocations: 3" in panel.preflight_view.toPlainText()
    questions = confirm(monkeypatch)
    panel.ai_button.click(); wait_idle(window)
    assert len(questions) == 1 and "immutable preflight snapshot" in questions[0][1]
    assert provider.started == provider.closed == 1 and provider.worker_ids[0] != main_thread
    assert len(provider.calls) == 1 and provider.calls[0].config.fingerprint == plan.config.fingerprint
    assert not window.verification.path.exists()  # Injected mock is never evidence of compatibility.
    assert panel.latest_ai.status is AIWorkflowStatus.COMPLETED
    assert window.task_coordinator.last_result.state is TaskState.SUCCEEDED
    assert "AI screening completed" in window.task_status.text()


def test_preflight_invalidates_for_mode_limit_scope_reload_and_empty_selection(desktop):
    window, provider, _ = desktop
    job = add_job(window); mark_basic(window, job)
    panel = show_filtering(window)
    panel.preflight_button.click(); wait_idle(window)
    assert panel.plan is not None
    panel.limit_combo.setCurrentIndex(1)
    assert panel.plan is None and "expired" in panel.preflight_view.toPlainText()
    panel.preflight_button.click(); wait_idle(window)
    assert panel.plan.options.max_assessments == 10
    panel.ai_mode.setCurrentIndex(2)
    assert panel.plan is None
    panel.preflight_button.click(); wait_idle(window)
    panel.set_selection(())
    assert panel.plan is None
    panel.basic_button.click(); wait_idle(window)
    assert panel.latest_basic.selected == 0
    panel.preflight_button.click(); wait_idle(window)
    assert panel.plan.preflight.selected == 0 and panel.plan.preflight.within_limit == 0
    panel.ai_button.click(); wait_idle(window)
    assert provider.started == 0
    panel.scope_combo.setCurrentIndex(0)
    panel.preflight_button.click(); wait_idle(window)
    assert panel.plan.preflight.selected == 1
    panel.reload_button.click(); wait_idle(window)
    assert panel.plan is None


def test_force_confirmation_shows_advisory_count_and_configured_ceiling(desktop, monkeypatch):
    window, provider, _ = desktop
    job = add_job(window); mark_basic(window, job)
    panel = show_filtering(window)
    panel.ai_mode.setCurrentIndex(2)
    panel.limit_combo.setCurrentIndex(3)  # 50 preset
    questions = []
    def answer(*args):
        questions.append((args[1], args[2], args[4]))
        return QMessageBox.StandardButton.Yes if len(questions) == 1 else QMessageBox.StandardButton.No
    monkeypatch.setattr(QMessageBox, "question", answer)
    panel.ai_button.click(); wait_idle(window)
    assert len(questions) == 2 and questions[0][0] == "Confirm re-evaluation"
    assert questions[0][2] == QMessageBox.StandardButton.No
    message = questions[1][1]
    assert "Force re-screening" in message and "repeat previously paid" in message
    assert "Planned logical assessments 1" in message and "Assessment limit: 50" in message
    assert "150 under configured limit" in message and "selected scope caps this at 3" in message
    assert provider.started == 0


def test_preflight_cancellation_releases_task_gate_without_provider(desktop, monkeypatch):
    from jobtool import qt_screening
    window, provider, _ = desktop
    job = add_job(window); mark_basic(window, job)
    panel = show_filtering(window)
    entered, release = threading.Event(), threading.Event()
    original = qt_screening.prepare_preflight
    def blocked(database, root, options, scope, context, rules):
        entered.set()
        assert release.wait(5)
        context.raise_if_cancelled()
        return original(database, root, options, scope, context, rules)
    monkeypatch.setattr(qt_screening, "prepare_preflight", blocked)
    panel.preflight_button.click(); wait_until(entered.is_set)
    panel.cancel_button.click(); release.set(); wait_idle(window)
    assert panel.plan is None and window.task_coordinator.last_result.state is TaskState.CANCELLED
    assert provider.started == 0 and panel.preflight_button.isEnabled()


def test_decline_and_no_eligible_jobs_never_create_provider(desktop, monkeypatch):
    window, provider, _ = desktop
    job = add_job(window)
    panel = show_filtering(window)
    questions = confirm(monkeypatch, QMessageBox.StandardButton.No)
    panel.ai_button.click(); wait_idle(window)
    assert not questions and provider.started == 0 and panel.plan.preflight.planned_assessments == 0
    panel.basic_button.click(); wait_idle(window)
    before = panel.summary_view.toPlainText()
    panel.ai_button.click(); wait_idle(window)
    assert len(questions) == 1 and provider.started == 0
    assert "declined" in panel.operation_label.text().lower()
    assert panel.summary_view.toPlainText() == before
    assert ScreeningService(window.db_path).get_current_state(job).state is ScreeningState.BASIC_PASSED


def test_combined_preserves_selected_ids_and_database_session(desktop, monkeypatch):
    window, provider, _ = desktop
    keep = add_job(window, "Researcher"); reject = add_job(window, "Intern"); untouched = add_job(window, "Other")
    jobs = show_database(window)
    for i in range(jobs.table.rowCount()):
        if jobs.table.item(i, 0).data(Qt.ItemDataRole.UserRole) in {keep, reject}:
            jobs.table.selectionModel().select(jobs.table.model().index(i, 0), QItemSelectionModel.SelectionFlag.Select | QItemSelectionModel.SelectionFlag.Rows)
    jobs.filter_button.click(); wait_idle(window)
    panel = window.filtering_panel
    assert panel.selected_ids == tuple(sorted((keep, reject))) and panel.scope_combo.currentIndex() == 1
    questions = []
    def ask(*args):
        questions.append(args[2])
        assert panel.phase is ScreeningPhase.CONFIRMING and window.busy
        assert not window.database_button.isEnabled()
        assert all(not action.isEnabled() for action in window.database_menu.actions())
        assert not window.start_all_button.isEnabled()
        return QMessageBox.StandardButton.Yes
    monkeypatch.setattr(QMessageBox, "question", ask)
    panel.full_button.click(); wait_idle(window)
    assert len(questions) == 1 and "Selected vacancies (2)" in questions[0]
    assert panel.latest_basic.selected == panel.latest_ai.selected == 2
    assert panel.latest_basic.counts.passed == panel.latest_basic.counts.rejected == 1
    assert panel.latest_ai.counts.accepted == panel.latest_ai.counts.skipped == 1
    assert provider.started == provider.closed == 1 and len(provider.calls) == 1
    assert ScreeningService(window.db_path).get_history(untouched) == ()
    assert "Basic filtering" in panel.summary_view.toPlainText() and "AI screening" in panel.summary_view.toPlainText()


@pytest.mark.parametrize("missing", ["prompt", "credentials"])
def test_full_basic_retained_when_ai_unavailable(desktop, monkeypatch, missing):
    window, provider, root = desktop
    if missing == "prompt":
        (root / "prompts/01_Filter_prompt.txt").unlink()
    else:
        monkeypatch.setenv("OPENAI_API_KEY", "")
    job = add_job(window)
    panel = show_filtering(window)
    questions = confirm(monkeypatch)
    panel.full_button.click(); wait_idle(window)
    assert panel.latest_basic.counts.passed == 1 and panel.latest_ai is None
    assert provider.started == 0 and not questions
    assert ScreeningService(window.db_path).get_current_state(job).state is ScreeningState.BASIC_PASSED
    assert "Basic filtering" in panel.summary_view.toPlainText()
    assert "preflight" in panel.operation_label.text().lower()


def test_full_declining_ai_retains_basic(desktop, monkeypatch):
    window, provider, _ = desktop
    job = add_job(window)
    panel = show_filtering(window)
    questions = confirm(monkeypatch, QMessageBox.StandardButton.No)
    panel.full_button.click(); wait_idle(window)
    assert len(questions) == 1 and provider.started == 0
    assert panel.latest_basic.counts.passed == 1 and panel.latest_ai is None
    assert ScreeningService(window.db_path).get_current_state(job).state is ScreeningState.BASIC_PASSED


def test_basic_cancellation_stops_full_sequence(desktop, monkeypatch):
    from jobtool.services import filtering
    window, provider, _ = desktop
    first, second = add_job(window), add_job(window)
    panel = show_filtering(window)
    entered, release = threading.Event(), threading.Event()
    original = filtering.evaluate_basic_filters
    def block(*args):
        entered.set()
        assert release.wait(5)
        return original(*args)
    monkeypatch.setattr(filtering, "evaluate_basic_filters", block)
    questions = confirm(monkeypatch)
    panel.full_button.click()
    wait_until(entered.is_set)
    assert panel.cancel_button.isEnabled() and not panel.basic_button.isEnabled()
    panel.cancel_button.click()
    assert not panel.cancel_button.isEnabled() and "Cancelling" in panel.operation_label.text()
    release.set(); wait_idle(window)
    assert panel.latest_basic.cancelled and panel.latest_basic.counts.processed == 1
    assert window.task_coordinator.last_result.state is TaskState.CANCELLED
    assert provider.started == 0 and not questions
    assert ScreeningService(window.db_path).get_history(second) == ()
    assert panel.progress_bar.value() == 1 and panel.progress_bar.maximum() == 2


@pytest.mark.parametrize("status", ["complete", "limit", "failed", "cancelled"])
def test_ai_terminal_mapping_usage_cleanup_and_conflicting_task_prevention(desktop, monkeypatch, status):
    window, provider, _ = desktop
    first, second = add_job(window), add_job(window)
    mark_basic(window, first); mark_basic(window, second)
    panel = show_filtering(window)
    confirm(monkeypatch)
    if status == "limit":
        panel.limit_combo.setCurrentIndex(panel.limit_combo.count() - 1)
        panel.limit_spin.setValue(1)
    if status == "failed":
        provider.actions = [AIProviderError(ProviderErrorKind.AUTHENTICATION, usage=TokenUsage(input_tokens=4))]
    entered, release = threading.Event(), threading.Event()
    if status == "cancelled":
        def block(_request):
            entered.set()
            assert release.wait(5)
            return response()
        provider.actions = [block]
    panel.ai_button.click()
    if status == "cancelled":
        wait_until(entered.is_set)
        assert panel.cancel_button.isEnabled() and not panel.full_button.isEnabled()
        with pytest.raises(RuntimeError):
            window.run_background("Conflicting", lambda context: 1, None)
        panel.cancel_button.click()
        assert not panel.cancel_button.isEnabled()
        release.set()
    wait_idle(window)
    summary = panel.latest_ai
    expected = {"complete": AIWorkflowStatus.COMPLETED, "limit": AIWorkflowStatus.LIMIT_REACHED,
                "failed": AIWorkflowStatus.FAILED, "cancelled": AIWorkflowStatus.CANCELLED}[status]
    assert summary.status is expected and provider.started == provider.closed == 1
    task = {"complete": TaskState.SUCCEEDED, "limit": TaskState.SUCCEEDED, "failed": TaskState.FAILED, "cancelled": TaskState.CANCELLED}[status]
    assert window.task_coordinator.last_result.state is task
    assert window.task_coordinator.last_result.value is summary
    assert summary.usage.request_attempts == (2 if status == "complete" else 1)
    assert "Monetary cost: unavailable" in panel.summary_view.toPlainText()
    assert panel.ai_button.isEnabled() and panel.basic_button.isEnabled() and not panel.cancel_button.isEnabled()
    if status in {"limit", "cancelled"}:
        assert panel.progress_bar.value() == 1 and panel.progress_bar.maximum() == 2
    if status == "failed":
        assert summary.usage.input_tokens.total == 4 and "Unknown" in panel.summary_view.toPlainText()


def test_preflight_failure_and_unexpected_worker_failure_restore_controls(desktop, monkeypatch):
    from jobtool import qt_screening
    window, provider, _ = desktop
    add_job(window)
    panel = show_filtering(window)
    def broken(*args, **kwargs):
        raise RuntimeError("synthetic private detail")
    monkeypatch.setattr(qt_screening, "prepare_preflight", broken)
    panel.full_button.click(); wait_idle(window)
    assert panel.latest_basic.counts.passed == 1
    assert panel.latest_ai is None and provider.started == 0
    assert "failed" in panel.operation_label.text().lower() and "private detail" not in panel.preflight_view.toPlainText()
    assert panel.full_button.isEnabled()
    monkeypatch.setattr(qt_screening, "run_basic", broken)
    panel.full_button.click(); wait_idle(window)
    assert panel.latest_basic is None and panel.latest_ai is None
    assert provider.started == 0 and panel.basic_button.isEnabled()


def test_database_filters_details_history_and_selected_ids_preserved(desktop, monkeypatch):
    window, provider, _ = desktop
    accepted = add_job(window, "Alpha")
    rejected = add_job(window, "Intern")
    waiting = add_job(window, "Beta")
    archived = add_job(window, "Archived role", archived=True)
    unprocessed = add_job(window, "Legacy projection")
    mark_basic(window, accepted); mark_basic(window, rejected, False); mark_basic(window, waiting)
    with connect(window.db_path) as db:
        db.execute("UPDATE jobs SET processing_status='AI_ACCEPTED',ai_decision='KEEP' WHERE id=?", (unprocessed,))
    panel = show_filtering(window)
    panel.set_selection((accepted,))
    confirm(monkeypatch)
    panel.ai_button.click(); wait_idle(window)
    screening = ScreeningService(window.db_path)
    screening.record_failed_attempt(accepted, ScreeningStage.AI, "Synthetic", "Failed repeat")
    window.refresh_jobs(force=True); wait_idle(window)
    jobs = show_database(window)
    def visible():
        return {jobs.table.item(i, 0).data(Qt.ItemDataRole.UserRole) for i in range(jobs.table.rowCount())}
    for filter_name, expected in (("AI accepted", {accepted}), ("Basic rejected", {rejected}),
                                  ("Awaiting AI screening", {waiting}), ("Unprocessed", {unprocessed}),
                                  ("Failed or skipped assessments", {accepted}), ("Matching eligible", {accepted}),
                                  ("Archived", {archived})):
        jobs.filter_combo.setCurrentText(filter_name)
        assert visible() == expected
    jobs.filter_combo.setCurrentText("AI accepted")
    jobs.focus_job(accepted)
    jobs.detail_button.click(); wait_idle(window)
    assert "AI accepted" in jobs.detail_view.toPlainText() and "Failed repeat" in jobs.detail_view.toPlainText()
    assert "Working language: English" in jobs.detail_view.toPlainText()
    assert jobs.history_table.rowCount() == 3
    jobs.history_table.selectRow(1)
    assert "Total tokens: 14" in jobs.history_detail.toPlainText()
    jobs.search.setText("Alpha")
    jobs.table.sortItems(0, Qt.SortOrder.DescendingOrder)
    window.refresh_jobs(force=True); wait_idle(window)
    assert jobs.selected_ids() == (accepted,) and jobs.search.text() == "Alpha"
    assert jobs.filter_combo.currentText() == "AI accepted" and jobs.detail_job_id == accepted
    assert jobs.table.horizontalHeader().sortIndicatorOrder() == Qt.SortOrder.DescendingOrder


def test_usage_presentation_unknown_zero_and_partial():
    usage = AIUsageTotals().add(AIRequestUsage(False)).add(AIRequestUsage(True, TokenUsage(0, 4, 4, 0, 2)))
    text = usage_text(usage)
    assert "Input tokens: 0 (1/2 reported; partial)" in text
    assert "Total tokens: 4 (1/2 reported; partial)" in text
    assert "Cached input: 0" in text and "Reasoning: 2" in text
    assert "Unknown" in usage_text(AIUsageTotals())


def test_full_with_no_eligible_jobs_and_changed_database_prevents_confirmation(desktop, monkeypatch):
    window, provider, _ = desktop
    add_job(window, "Intern")
    panel = show_filtering(window)
    questions = confirm(monkeypatch)
    panel.full_button.click(); wait_idle(window)
    assert panel.latest_basic.counts.rejected == 1 and panel.latest_ai is None
    assert panel.plan.preflight.planned_assessments == 0 and not questions and provider.started == 0
    new = add_job(window, "Researcher"); mark_basic(window, new)
    window.refresh_jobs(force=True); wait_idle(window)
    panel.preflight_button.click(); wait_idle(window)
    assert panel.plan is not None
    window.db_path = window.project_root / "different.sqlite3"
    panel.ai_button.click(); wait_idle(window)
    assert not questions and provider.started == 0 and panel.plan is None


def test_unexpected_provider_failure_and_cleanup_failure_retain_run_summary(desktop, monkeypatch):
    window, provider, _ = desktop
    job = add_job(window); mark_basic(window, job)
    panel = show_filtering(window)
    confirm(monkeypatch)
    provider.actions = [RuntimeError("private provider detail")]
    panel.ai_button.click(); wait_idle(window)
    assert panel.latest_ai.status is AIWorkflowStatus.FAILED
    assert provider.started == provider.closed == 1
    assert "private provider detail" not in panel.summary_view.toPlainText()
    class CleanupFailure:
        def __enter__(self):
            return self
        def request(self, _req):
            return response()
        def __exit__(self, *_):
            raise RuntimeError("synthetic cleanup failure")
    window.ai_provider_factory = lambda _resolver: CleanupFailure()
    panel.ai_button.click(); wait_idle(window)
    assert panel.latest_ai.status is AIWorkflowStatus.FAILED
    assert panel.latest_ai.counts.accepted == 1 and panel.latest_ai.usage.total_tokens.total == 14
    assert panel.latest_ai.issues[-1].category == "provider_cleanup"
    assert window.task_coordinator.last_result.state is TaskState.FAILED


def test_worker_exception_after_provider_enter_closes_provider(desktop, monkeypatch):
    from jobtool.services.ai_screening import AIScreeningWorkflow
    window, provider, _ = desktop
    job = add_job(window); mark_basic(window, job)
    panel = show_filtering(window)
    confirm(monkeypatch)
    def broken(*args, **kwargs):
        raise RuntimeError("synthetic unexpected worker failure")
    monkeypatch.setattr(AIScreeningWorkflow, "run", broken)
    panel.ai_button.click(); wait_idle(window)
    assert provider.started == provider.closed == 1 and not provider.calls
    assert panel.latest_ai is None and window.task_coordinator.last_result.state is TaskState.FAILED
    assert panel.ai_button.isEnabled() and not window.busy


def test_close_requests_cancellation_and_waits_for_inflight_ai(desktop, monkeypatch):
    from PySide6.QtGui import QCloseEvent
    window, provider, _ = desktop
    job = add_job(window); mark_basic(window, job)
    panel = show_filtering(window)
    entered, release = threading.Event(), threading.Event()
    def block(_req):
        entered.set()
        assert release.wait(5)
        return response()
    provider.actions = [block]
    confirm(monkeypatch)
    panel.ai_button.click(); wait_until(entered.is_set)
    event = QCloseEvent()
    window.closeEvent(event)
    assert not event.isAccepted() and window.closing_after_task and window.busy
    assert not panel.cancel_button.isEnabled() and not window.cancel_background_button.isEnabled()
    release.set(); wait_idle(window)
    assert provider.closed == 1 and panel.latest_ai.cancelled
    assert panel.latest_ai.usage.total_tokens.total == 14


def test_imported_history_and_superseded_ai_response_presentation(desktop, monkeypatch):
    window, provider, _ = desktop
    job = add_job(window)
    version_id = SQLiteJobRepository(window.db_path).get_screening_snapshot(job).version_id
    with connect(window.db_path) as db:
        db.execute("INSERT INTO screening_runs(job_id,input_version_id,status,result_json,source_db) VALUES(?,?,?,?,?)",
                   (job, version_id, "FILTERED", '{"ai_decision":"KEEP","rejected":"N","ai_summary":"Imported synthetic"}', "synthetic-source"))
    mark_basic(window, job)
    panel = show_filtering(window)
    panel.ai_mode.setCurrentIndex(2)
    confirm(monkeypatch)
    def supersede(_request):
        mark_basic(window, job, False)
        return response()
    provider.actions = [supersede]
    panel.ai_button.click(); wait_idle(window)
    assert panel.latest_ai.counts.historical_only == 1
    jobs = show_database(window)
    jobs.focus_job(job); jobs.detail_button.click(); wait_idle(window)
    assert "Basic rejected" in jobs.detail_view.toPlainText() and "Superseded response" in jobs.detail_view.toPlainText()
    assert jobs.history_table.rowCount() == 4
    assert jobs.history_table.item(0, 4).text() == "Superseded response — history only"
    jobs.history_table.selectRow(0)
    assert "Total tokens: 14" in jobs.history_detail.toPlainText()
    jobs.history_table.selectRow(3)
    assert "Imported synthetic" in jobs.history_detail.toPlainText() and "PhD requirement: Unknown" in jobs.history_detail.toPlainText()
    assert provider.started == provider.closed == 1
    assert not ScreeningService(window.db_path).get_current_state(job).matching_eligible


@pytest.mark.parametrize("size", [(1040, 700), (820, 600)])
def test_offscreen_rendering_representative_sizes(desktop, tmp_path, size):
    window, _, _ = desktop
    job = add_job(window); mark_basic(window, job)
    add_job(window, "Intern")
    window.resize(*size)
    window.show()
    panel = show_filtering(window)
    QApplication.processEvents()
    assert (window.width(), window.height()) == size
    assert window.rect().contains(panel.basic_button.mapTo(window, panel.basic_button.rect().topLeft()))
    assert window.rect().contains(panel.basic_button.mapTo(window, panel.basic_button.rect().bottomRight()))
    filtering_file = tmp_path / f"filtering-{size[0]}.png"
    assert window.grab().save(str(filtering_file))
    panel.preflight_button.click(); wait_idle(window)
    QApplication.processEvents()
    preflight_file = tmp_path / f"preflight-{size[0]}.png"
    assert window.grab().save(str(preflight_file))
    jobs = show_database(window)
    jobs.focus_job(job); jobs.detail_button.click(); wait_idle(window)
    QApplication.processEvents()
    jobs_file = tmp_path / f"database-{size[0]}.png"
    assert window.grab().save(str(jobs_file))
    assert panel.overview_label.width() > 0 and jobs.table.width() > 0
    print(f"Offscreen renderings: {filtering_file} | {preflight_file} | {jobs_file}")


def test_round2_combined_last_run_freezes_population_and_retains_local_work(desktop, monkeypatch):
    window, provider, _ = desktop
    job, outside = add_job(window), add_job(window)
    with connect(window.db_path) as db:
        db.execute("INSERT INTO scrape_runs(id,started_at,completed_at,status) VALUES ('partial','2026-12-25','2026-12-25','cancelled')")
        db.execute("INSERT INTO job_observations(job_id,scrape_run_id,observed_at,outcome) VALUES (?,'partial','2026-12-25','new')", (job,))
    panel = show_filtering(window)
    panel.scope_combo.setCurrentIndex(panel.scope_combo.findData("last_run"))
    assert "cancelled" in panel.scope_info.text() and "1 active candidates" in panel.scope_info.text()
    def decline(*args):
        assert provider.started == 0 and window.busy
        assert "Last scraping run" in args[2] and "cancelled" in args[2]
        # Simulate changes to observations after the scope has been frozen.
        with connect(window.db_path) as db:
            db.execute("INSERT INTO job_observations(job_id,scrape_run_id,observed_at,outcome) VALUES (?,'partial','2026-12-25','new')", (outside,))
        return QMessageBox.StandardButton.No
    monkeypatch.setattr(QMessageBox, "question", decline)
    panel.full_button.click(); wait_idle(window)
    assert panel.latest_basic.selected == 1 and panel.latest_ai is None
    assert ScreeningService(window.db_path).get_history(outside) == ()
    assert ScreeningService(window.db_path).get_current_state(job).state is ScreeningState.BASIC_PASSED
    assert "AI screening not run" in panel.operation_label.text()


@pytest.mark.parametrize("change", ["scope", "configuration", "model", "epoch"])
def test_round2_confirmation_invalidates_on_change(desktop, monkeypatch, change):
    window, provider, root = desktop
    job = add_job(window); mark_basic(window, job)
    panel = show_filtering(window)
    def answer(*args):
        assert provider.started == 0 and window.busy
        if change == "scope":
            panel.scope_combo.setCurrentIndex(1)
        elif change == "configuration":
            (root / "prompts/Search_Preferences.txt").write_text("Changed synthetic preferences", encoding="utf-8")
        elif change == "model":
            monkeypatch.setenv("FILTER_MODEL", "different-synthetic-model")
        else:
            window.database_generation += 1
        return QMessageBox.StandardButton.Yes
    monkeypatch.setattr(QMessageBox, "question", answer)
    panel.ai_button.click(); wait_idle(window)
    assert provider.started == 0 and panel.latest_ai is None


def test_round2_advanced_decline_and_collapse_reset(desktop, monkeypatch):
    window, provider, _ = desktop
    job = add_job(window); mark_basic(window, job)
    panel = show_filtering(window)
    panel.advanced_button.setChecked(True)
    panel.ai_mode.setCurrentIndex(2)
    questions = confirm(monkeypatch, QMessageBox.StandardButton.No)
    panel.ai_button.click(); wait_idle(window)
    assert len(questions) == 1 and questions[0][0] == "Confirm re-evaluation"
    assert "historical results will remain preserved" in questions[0][1]
    assert provider.started == 0
    panel.advanced_button.setChecked(False)
    assert panel.ai_mode.currentData() == AIScreeningMode.PENDING.value
    assert panel.basic_mode.currentData() == FilteringMode.PENDING.value


def test_round2_date_scope_does_not_repeat_successful_basic_or_ai(desktop, monkeypatch):
    from PySide6.QtCore import QDate
    from test_screening_service import make_ai_result
    window, provider, _ = desktop
    historical, retry, fresh = [add_job(window) for _ in range(3)]
    service = ScreeningService(window.db_path)
    mark_basic(window, historical)
    service.record_ai_result(historical, make_ai_result(), metadata=ScreeningMetadata("synthetic", "screening", "prompt"))
    mark_basic(window, retry)
    service.record_failed_attempt(retry, ScreeningStage.AI, "synthetic", "failed")
    # Previous success is historical after a material change.
    with connect(window.db_path) as db:
        db.execute("UPDATE jobs SET description='Changed synthetic description' WHERE id=?", (historical,))
        fields = dict(db.execute("SELECT title,description,company,location FROM jobs WHERE id=?", (historical,)).fetchone())
        db.execute("INSERT INTO job_versions(job_id,snapshot_json) VALUES (?,?)", (historical, json.dumps(fields)))
        db.execute("UPDATE jobs SET first_seen='2026-12-25'")
        db.execute("UPDATE jobs SET first_seen=NULL WHERE id=?", (fresh,))
    before = service.get_history(historical)
    panel = show_filtering(window)
    panel.scope_combo.setCurrentIndex(panel.scope_combo.findData("since"))
    panel.scope_date.setDate(QDate(2026, 12, 25))
    questions = confirm(monkeypatch)
    panel.full_button.click(); wait_idle(window)
    assert len(questions) == 1 and len(provider.calls) == 1
    assert service.get_history(historical) == before and service.get_history(fresh) == ()
    assert service.get_current_state(retry).has_ai_decision


def test_round2_confirmed_candidate_set_cannot_expand(desktop, monkeypatch):
    window, provider, _ = desktop
    ready, later = add_job(window), add_job(window)
    mark_basic(window, ready)
    panel = show_filtering(window)
    def accept(*args):
        assert provider.started == 0
        mark_basic(window, later)
        return QMessageBox.StandardButton.Yes
    monkeypatch.setattr(QMessageBox, "question", accept)
    panel.ai_button.click(); wait_idle(window)
    assert len(provider.calls) == 1
    assert ScreeningService(window.db_path).get_current_state(ready).has_ai_decision
    assert not ScreeningService(window.db_path).get_current_state(later).has_ai_decision


def test_round2_combined_scope_cannot_expand_between_stages(desktop, monkeypatch):
    from jobtool import qt_screening
    window, provider, _ = desktop
    job = add_job(window)
    panel = show_filtering(window)
    original = qt_screening.run_basic
    added = []
    def after_basic(*args, **kwargs):
        result = original(*args, **kwargs)
        added.append(add_job(window, "Later vacancy"))
        mark_basic(window, added[-1])
        return result
    monkeypatch.setattr(qt_screening, "run_basic", after_basic)
    confirm(monkeypatch)
    panel.full_button.click(); wait_idle(window)
    assert panel.latest_basic.selected == panel.latest_ai.selected == 1
    assert len(provider.calls) == 1
    assert ScreeningService(window.db_path).get_current_state(job).has_ai_decision
    assert not ScreeningService(window.db_path).get_current_state(added[0]).has_ai_decision
