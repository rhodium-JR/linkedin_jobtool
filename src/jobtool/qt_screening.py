"""Filtering controls and explicit desktop screening sequence."""
from __future__ import annotations

from dataclasses import replace
from enum import Enum

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QDesktopServices
from PySide6.QtCore import QUrl
from PySide6.QtWidgets import (QComboBox, QFormLayout, QGridLayout, QHBoxLayout, QLabel, QListWidget, QListWidgetItem,
    QMessageBox, QPushButton, QPlainTextEdit, QProgressBar, QScrollArea, QSpinBox, QTabWidget, QVBoxLayout, QWidget)

from .services.ai_screening import AIScreeningMode, AIScreeningOptions, AIScreeningProgress, AIScreeningSummary
from .services.ai_usage import AIUsageTotals
from .services.filtering import FilteringMode, FilteringOptions, FilteringProgress, FilteringSummary
from .services.screening_workspace import BasicPhase, PreflightPlan, ScreeningWorkspaceData, prepare_preflight, run_basic, run_confirmed_ai
from .services.tasks import TaskState, TaskResult


class ScreeningPhase(str, Enum):
    IDLE = "idle"
    BASIC = "basic"
    PREFLIGHT = "preflight"
    CONFIRMING = "confirming"
    AI = "ai"


_BASIC_LABELS = {FilteringMode.PENDING: "Pending and changed jobs", FilteringMode.FORCE: "Force re-evaluation"}
_AI_LABELS = {AIScreeningMode.PENDING: "Pending", AIScreeningMode.OUTDATED: "Outdated assessments", AIScreeningMode.FORCE: "Force re-screening"}
_AI_DESCRIPTIONS = {AIScreeningMode.PENDING: "Screen eligible vacancies without an applicable AI decision.",
    AIScreeningMode.OUTDATED: "Re-screen existing decisions with different or unknown AI configuration.",
    AIScreeningMode.FORCE: "Re-screen all selected deterministically eligible vacancies."}


def usage_text(usage: AIUsageTotals, *, include_request_counts=True) -> str:
    def tally(item):
        if item.total is None:
            return f"Unknown ({item.reported_requests}/{usage.request_attempts} reported)"
        coverage = f"{item.reported_requests}/{usage.request_attempts} reported"
        return f"{item.total:,} ({coverage}{'; partial' if item.reported_requests < usage.request_attempts else ''})"
    counts = (f"\nProvider attempts: {usage.request_attempts} · Validated responses: {usage.successful_responses} · "
              f"Failed requests: {usage.failed_requests}" if include_request_counts else "")
    return (f"Input tokens: {tally(usage.input_tokens)}\nOutput tokens: {tally(usage.output_tokens)}\n"
            f"Total tokens: {tally(usage.total_tokens)}\nCached input: {tally(usage.cached_input_tokens)}\n"
            f"Reasoning: {tally(usage.reasoning_tokens)}{counts}\n"
            "Cached input and reasoning are component counts. Monetary cost: unavailable.")


def _basic_counts(c):
    return (f"Passed {c.passed} · Rejected {c.rejected} · Already current {c.already_current}\n"
            f"Skipped {c.skipped} · Failed {c.failed} · Historical only {c.historical_only} · AI preserved {c.ai_preserved}")


def _ai_counts(c, usage):
    return (f"Eligible {c.eligible} · Accepted {c.accepted} · Rejected {c.rejected} · Already assessed {c.already_current}\n"
            f"Skipped {c.skipped} · Failed {c.failed} · Historical only {c.historical_only} · AI preserved {c.ai_preserved}\n"
            f"Logical assessments {c.logical_assessments} · Provider attempts {usage.request_attempts} · Retries {c.retries} · Limit remaining {c.limit_unprocessed}")


def basic_summary_text(summary: FilteringSummary) -> str:
    c = summary.counts
    duration = (summary.completed_at - summary.started_at).total_seconds()
    return (f"Basic filtering — {'Cancelled' if summary.cancelled else 'Completed'} · {_BASIC_LABELS[summary.mode]}\n"
            f"Selected {summary.selected} · Processed {c.processed} · Unprocessed {summary.selected-c.processed} · {duration:.1f} s\n"
            + _basic_counts(c))


def ai_summary_text(summary: AIScreeningSummary) -> str:
    c = summary.counts
    duration = (summary.completed_at - summary.started_at).total_seconds()
    status = {"completed": "Completed", "limit_reached": "Completed — assessment limit reached", "cancelled": "Cancelled", "failed": "Failed"}[summary.status.value]
    return (f"AI screening — {status} · {_AI_LABELS[summary.mode]} · {summary.provider} / {summary.model}\n"
            f"Selected {summary.selected} · Processed {c.processed} · Unprocessed {summary.selected-c.processed} · {duration:.1f} s\n"
            + _ai_counts(c, summary.usage) + "\n" + usage_text(summary.usage))


def _text_view() -> QPlainTextEdit:
    widget = QPlainTextEdit()
    widget.setReadOnly(True)
    widget.setMinimumHeight(135)
    return widget


class FilteringPanel(QWidget):
    open_job = Signal(int)

    def __init__(self, window):
        super().__init__(window)
        self.window = window
        self.phase = ScreeningPhase.IDLE
        self.selected_ids: tuple[int, ...] = ()
        self.plan: PreflightPlan | None = None
        self._data: ScreeningWorkspaceData | None = None
        self._full = False
        self._scope_label = "All active vacancies"
        self._ai_options = None
        self._options_revision = 0
        self.latest_basic: FilteringSummary | None = None
        self.latest_ai: AIScreeningSummary | None = None
        outer = QVBoxLayout(self)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        self.scroll = scroll
        outer.addWidget(scroll)
        body = QWidget()
        scroll.setWidget(body)
        layout = QVBoxLayout(body)
        self.overview_label = QLabel("Screening overview — load active database to view counts.")
        self.overview_label.setWordWrap(True)
        self.overview_label.setObjectName("section")
        layout.addWidget(self.overview_label)
        self.config_label = QLabel("Configuration has not been inspected.")
        self.config_label.setWordWrap(True)
        layout.addWidget(self.config_label)
        config_buttons = QHBoxLayout()
        self.reload_button = QPushButton("Reload configuration")
        self.reload_button.clicked.connect(lambda: window.refresh_jobs(force=True))
        self.rules_folder = QPushButton("Rules folder")
        self.rules_folder.clicked.connect(lambda: self._open_config("filters"))
        self.prompts_folder = QPushButton("Prompts folder")
        self.prompts_folder.clicked.connect(lambda: self._open_config("prompts"))
        for button in (self.reload_button, self.rules_folder, self.prompts_folder):
            config_buttons.addWidget(button)
        layout.addLayout(config_buttons)
        form = QFormLayout()
        form.setRowWrapPolicy(QFormLayout.RowWrapPolicy.WrapLongRows)
        form.setVerticalSpacing(4)
        self.scope_combo = QComboBox()
        self.scope_combo.addItems(["All active vacancies", "Selected vacancies (0)"])
        form.addRow("Scope", self.scope_combo)
        modes = QHBoxLayout()
        modes.setSpacing(6)
        self.basic_mode = QComboBox()
        self.ai_mode = QComboBox()
        for mode, name in _BASIC_LABELS.items():
            self.basic_mode.addItem(name, mode.value)
        for mode, name in _AI_LABELS.items():
            self.ai_mode.addItem(name, mode.value)
        modes.addWidget(QLabel("Basic")); modes.addWidget(self.basic_mode, 1)
        modes.addWidget(QLabel("AI")); modes.addWidget(self.ai_mode, 1)
        form.addRow("Execution modes", modes)
        self.mode_description = QLabel()
        self.mode_description.setWordWrap(True)
        limits = QHBoxLayout()
        limits.setSpacing(6)
        self.limit_combo = QComboBox()
        self.limit_combo.addItem("No limit", None)
        for value in (10, 25, 50, 100):
            self.limit_combo.addItem(str(value), value)
        self.limit_combo.addItem("Custom", "custom")
        self.limit_spin = QSpinBox()
        self.limit_spin.setRange(0, 2_147_483_647)
        self.limit_spin.setValue(50)
        self.limit_spin.setEnabled(False)
        limits.addWidget(self.limit_combo); limits.addWidget(self.limit_spin)
        limits.addStretch()
        form.addRow("AI assessment limit", limits)
        form.addRow(self.mode_description)
        layout.addLayout(form)
        self.expenditure_label = QLabel("Retries may incur additional API expenditure. Monetary cost is unavailable.")
        self.expenditure_label.setWordWrap(True)
        layout.addWidget(self.expenditure_label)
        buttons = QGridLayout()
        self.basic_button = QPushButton("Run basic filtering")
        self.basic_button.clicked.connect(lambda: self.start_basic(False))
        self.preflight_button = QPushButton("AI preflight")
        self.preflight_button.clicked.connect(lambda: self.start_preflight(False))
        self.ai_button = QPushButton("Run AI screening")
        self.ai_button.clicked.connect(self.start_ai)
        self.full_button = QPushButton("Full filtering")
        self.full_button.clicked.connect(lambda: self.start_basic(True))
        self.cancel_button = QPushButton("Cancel filtering")
        self.cancel_button.clicked.connect(window.request_background_cancellation)
        for i, button in enumerate((self.basic_button, self.preflight_button, self.ai_button, self.full_button, self.cancel_button)):
            buttons.addWidget(button, i // 3, i % 3)
        # Keep execution and cancellation available while reviewing the lower
        # progress/results section or scrolling at smaller window sizes.
        outer.addLayout(buttons)
        self.operation_label = QLabel("Ready")
        self.operation_label.setWordWrap(True)
        self.progress_label = QLabel("No filtering task running.")
        self.progress_label.setWordWrap(True)
        self.progress_bar = QProgressBar()
        self.progress_bar.setRange(0, 1)
        self.progress_bar.setValue(0)
        layout.addWidget(self.operation_label); layout.addWidget(self.progress_bar); layout.addWidget(self.progress_label)
        self.results_tabs = QTabWidget()
        self.preflight_view = _text_view()
        self.preflight_view.setPlainText("Run a preflight to review the proposed AI assessments.")
        self.summary_view = _text_view()
        self.summary_view.setPlainText("No filtering run completed yet.")
        self.issues = QListWidget()
        self.issues.itemDoubleClicked.connect(self._issue_clicked)
        self.results_tabs.addTab(self.preflight_view, "AI preflight")
        self.results_tabs.addTab(self.summary_view, "Latest run")
        self.results_tabs.addTab(self.issues, "Issues")
        layout.addWidget(self.results_tabs, 1)
        for control in (self.scope_combo, self.basic_mode, self.ai_mode, self.limit_combo):
            control.currentIndexChanged.connect(self._options_changed)
        self.limit_spin.valueChanged.connect(self._options_changed)
        self._options_changed()
        self.set_actions_enabled(True)

    def _open_config(self, name):
        root = self.window.project_root
        path = root / name
        if not path.is_dir():
            path = root / "examples" / name
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(path)))

    def _issue_clicked(self, item):
        job_id = item.data(Qt.ItemDataRole.UserRole)
        if job_id is not None:
            self.open_job.emit(job_id)

    def set_selection(self, ids):
        self.selected_ids = FilteringOptions(job_ids=tuple(ids)).job_ids
        self.scope_combo.setItemText(1, f"Selected vacancies ({len(self.selected_ids)})")
        self.scope_combo.setCurrentIndex(1)
        self.invalidate_preflight("Selection changed")

    def _options_changed(self, *_):
        self.limit_spin.setEnabled(self.limit_combo.currentData() == "custom" and self.phase is ScreeningPhase.IDLE)
        basic = ("Pending evaluates new, changed and unsuccessful evaluations." if self.basic_mode.currentData() == FilteringMode.PENDING.value
                 else "Force re-evaluates rules and preserves applicable AI decisions after a pass.")
        self.mode_description.setText(basic + " " + _AI_DESCRIPTIONS[AIScreeningMode(self.ai_mode.currentData())])
        self.invalidate_preflight("Execution options changed")

    def invalidate_preflight(self, reason):
        self._options_revision += 1
        if self.plan is not None:
            self.plan = None
            self.preflight_view.setPlainText(f"Preflight expired: {reason}. Run a new preflight.")

    def _selection(self):
        return None if self.scope_combo.currentIndex() == 0 else self.selected_ids

    def _scope(self):
        return self.scope_combo.currentText()

    def _options(self):
        limit = self.limit_combo.currentData()
        if limit == "custom":
            limit = self.limit_spin.value()
        return AIScreeningOptions(AIScreeningMode(self.ai_mode.currentData()), self._selection(), limit)

    def set_workspace(self, data: ScreeningWorkspaceData):
        if self._data is not None and (self._data.readiness.rules != data.readiness.rules or self._data.readiness.ai_config != data.readiness.ai_config):
            self.invalidate_preflight("Configuration changed")
        self._data = data
        r = data.readiness
        model = r.ai_config.model if r.ai_config else "Unavailable"
        key = "Present; connection unverified" if r.credentials_available else (r.credentials_error or "Missing / unset")
        self.config_label.setTextFormat(Qt.TextFormat.PlainText)
        self.config_label.setText(
            f"Rules: {'Validated' if r.rules is not None else r.rules_error} · {r.rules_source}\n"
            f"AI prompt: {r.prompt_source} · Preferences: {r.preferences_source}\n"
            f"AI configuration: {'Validated locally' if r.ai_config else r.ai_error} · Model: {model} · Credentials: {key}\n"
            f"Database: {data.database_error or 'Validated canonical database'}")
        attempts = r.ai_config.settings.max_attempts if r.ai_config else 3
        self.expenditure_label.setText(f"Up to {attempts} provider attempts per logical assessment. Retries may incur additional API expenditure. Changing prompts/models never starts paid screening. Monetary cost: unavailable.")
        o = data.overview
        if o is None:
            self.overview_label.setText(data.database_error or "Database unavailable")
        else:
            number = lambda value: str(value) if value is not None else "—"
            self.overview_label.setText(f"Active vacancies {o.active} · Awaiting basic {number(o.awaiting_basic)} · Basic rejected {o.basic_rejected} · Awaiting AI {number(o.awaiting_ai)}\n"
                f"AI accepted {o.ai_accepted} · AI rejected {o.ai_rejected} · Matching eligible {o.matching_eligible} · Latest unsuccessful {o.unsuccessful} · Outdated AI {number(o.outdated_ai)}\nCounts overlap; — requires valid configuration.")
        self.window.update_actions()

    def set_actions_enabled(self, enabled):
        idle = enabled and self.phase is ScreeningPhase.IDLE
        data = self._data
        basic_ok = bool(data and data.overview is not None and data.readiness.rules is not None)
        ai_ok = bool(basic_ok and data.readiness.ai_config is not None)
        for control in (self.scope_combo, self.basic_mode, self.ai_mode, self.limit_combo,
                        self.reload_button, self.rules_folder, self.prompts_folder):
            control.setEnabled(idle)
        self.limit_spin.setEnabled(idle and self.limit_combo.currentData() == "custom")
        self.basic_button.setEnabled(idle and basic_ok)
        self.full_button.setEnabled(idle and basic_ok)
        self.preflight_button.setEnabled(idle and ai_ok)
        credential_ok = self.plan.credentials_available if self.plan is not None else bool(data and data.readiness.credentials_available)
        self.ai_button.setEnabled(idle and ai_ok and credential_ok)
        self.cancel_button.setEnabled(self.phase in {ScreeningPhase.BASIC, ScreeningPhase.PREFLIGHT, ScreeningPhase.AI}
                                      and self.window.background_cancellable)

    def _set_phase(self, phase):
        self.phase = phase
        self.window.update_actions()

    def _finish(self, message, *, refresh=False):
        self.operation_label.setText(message)
        self.window.task_status.setText(message)
        self._set_phase(ScreeningPhase.IDLE)
        if refresh:
            self.window.refresh_jobs()
        else:
            self.window.maybe_refresh_workspace()

    def start_basic(self, full):
        if self.window.busy or self.phase is not ScreeningPhase.IDLE:
            return
        db, root = self.window.db_path, self.window.project_root
        self._full = full
        self._scope_label = self._scope()
        self._ai_options = self._options()
        basic_options = FilteringOptions(FilteringMode(self.basic_mode.currentData()), self._selection())
        self.invalidate_preflight("Basic filtering changes eligibility")
        self._set_phase(ScreeningPhase.BASIC)
        self.operation_label.setText("Basic filtering…")
        self.window.run_background("Basic filtering…", lambda context, progress: run_basic(db, root, basic_options, context, progress),
            None, result_callback=lambda result: self._basic_done(result, db, root), detail_callback=self.show_progress, cancellable=True, screening=True)

    def _basic_done(self, result: TaskResult, db, root):
        self.latest_basic = result.value.summary if isinstance(result.value, BasicPhase) else None
        self.latest_ai = None
        self.issues.clear()
        if self.latest_basic is not None:
            self.summary_view.setPlainText(basic_summary_text(self.latest_basic))
            self._add_issues(self.latest_basic.issues)
            self._terminal_progress(self.latest_basic.counts.processed, self.latest_basic.selected)
        else:
            self.summary_view.setPlainText(f"Basic filtering — {result.state.value}\n{self._failure_message(result)}")
        self.results_tabs.setCurrentWidget(self.summary_view)
        self.scroll.ensureWidgetVisible(self.results_tabs)
        self.window.invalidate_workspace()
        if result.state is TaskState.SUCCEEDED and self._full and db != self.window.db_path:
            self._finish("Basic filtering completed — active database changed; AI stage stopped", refresh=True)
        elif result.state is TaskState.SUCCEEDED and self._full and not self.window.closing_after_task:
            options = replace(self._ai_options, job_ids=result.value.job_ids)
            self._begin_preflight(db, root, options, self._scope_label, True, result.value.rules)
        else:
            self._finish(f"Basic filtering {'completed' if result.state is TaskState.SUCCEEDED else result.state.value}", refresh=True)

    def start_preflight(self, auto_confirm):
        if self.window.busy or self.phase is not ScreeningPhase.IDLE:
            return
        self._full = False
        self.invalidate_preflight("Preparing a new preflight")
        self._begin_preflight(self.window.db_path, self.window.project_root, self._options(), self._scope(), auto_confirm)

    def _begin_preflight(self, db, root, options, scope, auto_confirm, rules=None):
        revision = self._options_revision
        self._set_phase(ScreeningPhase.PREFLIGHT)
        self.operation_label.setText("Checking AI eligibility…")
        self.preflight_view.setPlainText("Checking eligibility without API requests…")
        if not self._full:
            self.results_tabs.setCurrentWidget(self.preflight_view)
            self.scroll.ensureWidgetVisible(self.results_tabs)
        self.window.run_background("AI preflight…", lambda context: prepare_preflight(db, root, options, scope, context, rules),
            None, result_callback=lambda result: self._preflight_done(result, auto_confirm, revision), cancellable=True, screening=True)

    def _preflight_done(self, result, auto_confirm, revision):
        if result.state is not TaskState.SUCCEEDED:
            self.plan = None
            message = f"AI preflight {result.state.value}: {self._failure_message(result)}"
            self.preflight_view.setPlainText(message)
            self.results_tabs.setCurrentWidget(self.preflight_view)
            self.scroll.ensureWidgetVisible(self.results_tabs)
            self._finish(message, refresh=self._full)
            return
        if revision != self._options_revision:
            self.preflight_view.setPlainText("Preflight expired: choices or database changed. Run a new preflight.")
            self._finish("AI preflight expired — options changed")
            return
        self.plan = result.value
        if self.plan.database != self.window.db_path:
            self.invalidate_preflight("Active database changed")
            self._finish("AI preflight expired — active database changed")
            return
        p = self.plan.preflight
        self.preflight_view.setPlainText(self.plan_text(self.plan))
        self.results_tabs.setCurrentWidget(self.preflight_view)
        self.scroll.ensureWidgetVisible(self.results_tabs)
        if self.window.closing_after_task:
            self._finish("AI preflight completed; application closing")
        elif p.within_limit == 0:
            self._finish("AI preflight complete — no assessments planned", refresh=False)
        elif not self.plan.credentials_available:
            self._finish("AI preflight complete — API credential missing; no requests started")
        elif auto_confirm:
            self._confirm()
        else:
            self._finish("AI preflight complete — ready for confirmation")

    @staticmethod
    def plan_text(plan: PreflightPlan) -> str:
        p = plan.preflight
        limit = plan.options.max_assessments
        attempts = plan.config.settings.max_attempts
        upper = (p.selected if limit is None else min(p.selected, limit)) * attempts
        ceiling = (f"{upper} within frozen selection" if limit is None else
                   f"{limit * attempts} under configured limit (selected scope caps this at {upper})")
        return (f"Mode: {_AI_LABELS[plan.options.mode]} · Scope: {plan.scope_label} · Model: {plan.config.model}\n"
                f"Selected {p.selected} · Deterministically eligible {p.eligible} · Already assessed {p.already_assessed} · Outdated {p.outdated}\n"
                f"Requires basic filtering {p.needs_deterministic} · Excluded {p.excluded} · Unavailable/invalid {p.unavailable}\n"
                f"Planned logical assessments {p.planned_assessments} · Within limit {p.within_limit}\n"
                f"Assessment limit: {'No limit' if limit is None else limit} · Maximum attempts/assessment: {attempts} · Potential maximum provider invocations: {ceiling}\n"
                f"Snapshot: prompt {plan.config.fingerprint[:12]}, rules {plan.rules.fingerprint[:12]}. Eligibility is advisory; the original selected IDs and this configuration will be reused.\n"
                "Already assessed and outdated overlap eligible. Retries may incur additional expenditure; monetary cost is unavailable.")

    def start_ai(self):
        if self.window.busy or self.phase is not ScreeningPhase.IDLE:
            return
        if self.plan is None:
            self.start_preflight(True)
        else:
            self._full = False
            self._confirm()

    def _confirm(self):
        plan = self.plan
        if plan is None or plan.database != self.window.db_path:
            self.invalidate_preflight("Active database changed")
            self._finish("Run a new AI preflight before starting", refresh=True)
            return
        if plan.preflight.within_limit == 0 or not plan.credentials_available:
            self._finish("No AI requests will start — check the preflight and credentials")
            return
        self._set_phase(ScreeningPhase.CONFIRMING)
        repeated = "\nThis mode may repeat previously paid assessments." if plan.options.mode is not AIScreeningMode.PENDING else ""
        answer = QMessageBox.question(self, "Confirm paid AI screening", self.plan_text(plan) + repeated + "\n\nStart AI screening using this immutable preflight snapshot?",
                                     QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No, QMessageBox.StandardButton.No)
        if answer != QMessageBox.StandardButton.Yes or self.window.closing_after_task:
            self._finish("AI screening declined — completed basic results retained")
            return
        if plan.database != self.window.db_path or self.plan is not plan:
            self._finish("Preflight no longer applies — run preflight again")
            return
        self._set_phase(ScreeningPhase.AI)
        self.operation_label.setText("AI screening…")
        factory = self.window.ai_provider_factory
        self.window.run_background("AI screening…", lambda context, progress: run_confirmed_ai(plan, context, progress, factory),
            None, result_callback=self._ai_done, detail_callback=self.show_progress, cancellable=True, screening=True)

    def _ai_done(self, result):
        if not self._full:
            self.latest_basic = None
            self.issues.clear()
        self.latest_ai = result.value if isinstance(result.value, AIScreeningSummary) else None
        prefix = basic_summary_text(self.latest_basic) + "\n\n" if self.latest_basic else ""
        if self.latest_ai is not None:
            self.summary_view.setPlainText(prefix + ai_summary_text(self.latest_ai))
            self._add_issues(self.latest_ai.issues)
            self._terminal_progress(self.latest_ai.counts.processed, self.latest_ai.selected)
            status = "completed — assessment limit reached" if self.latest_ai.status.value == "limit_reached" else self.latest_ai.status.value
        else:
            status = result.state.value
            self.summary_view.setPlainText(prefix + f"AI screening — {status}\n{self._failure_message(result)}")
        self.results_tabs.setCurrentWidget(self.summary_view)
        self.scroll.ensureWidgetVisible(self.results_tabs)
        self.invalidate_preflight("AI screening changes eligibility")
        self._finish(f"AI screening {status}", refresh=True)

    @staticmethod
    def _failure_message(result):
        if result.state is TaskState.CANCELLED:
            return "Stopped at a safe checkpoint."
        if result.error_type in {"FilterConfigError", "AIScreeningConfigError"}:
            return result.error_message or "Configuration invalid"
        return f"Operation could not complete ({result.error_type or 'error'}). Refresh configuration or the database and retry."

    def _add_issues(self, issues):
        for issue in issues:
            category = getattr(issue, "category", None) or issue.kind.value
            item = QListWidgetItem(f"{'Job ' + str(issue.job_id) + ': ' if issue.job_id is not None else ''}{category.replace('_', ' ')} — {issue.message}")
            item.setData(Qt.ItemDataRole.UserRole, issue.job_id)
            self.issues.addItem(item)

    def show_progress(self, progress):
        if isinstance(progress, FilteringProgress) and self.phase is ScreeningPhase.BASIC:
            current, total = progress.counts.processed, progress.selected
            text = _basic_counts(progress.counts)
            stage = "Evaluating deterministic rules" if progress.stage.value == "filtering_job_started" else "Basic filtering"
        elif isinstance(progress, AIScreeningProgress) and self.phase is ScreeningPhase.AI:
            current, total = progress.counts.processed, progress.selected
            text = _ai_counts(progress.counts, progress.usage) + "\n" + usage_text(progress.usage)
            stage = {"ai_request_starting": "Checking eligibility / waiting for AI response", "ai_retry_wait": "Waiting before retry",
                     "ai_job_processed": "Assessment saved / job processed", "ai_request_limit": "Assessment limit reached"}.get(progress.stage, "AI screening")
        else:
            return
        if not self.window.cancellation_requested:
            self.operation_label.setText(stage + (f" · Job {progress.job_id}" if progress.job_id is not None else ""))
        self.progress_bar.setRange(0, max(1, total))
        self.progress_bar.setValue(current)
        self.progress_bar.setFormat(f"{current} / {total} processed")
        self.progress_label.setText(text)
        if (isinstance(progress, FilteringProgress) and progress.stage.value == "filtering_selected"
                or isinstance(progress, AIScreeningProgress) and progress.stage == "ai_selected"):
            self.scroll.ensureWidgetVisible(self.progress_label)

    def _terminal_progress(self, current, total):
        for bar in (self.progress_bar, self.window.progress_bar):
            bar.setRange(0, max(1, total))
            bar.setValue(current)
        self.progress_bar.setFormat(f"{current} / {total} processed")
