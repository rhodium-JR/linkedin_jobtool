"""Filtering controls and explicit desktop screening sequence."""
from __future__ import annotations

from dataclasses import replace
from enum import Enum

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QDesktopServices
from PySide6.QtCore import QUrl
from PySide6.QtWidgets import (QComboBox, QFormLayout, QGridLayout, QHBoxLayout, QLabel, QListWidget, QListWidgetItem,
    QMessageBox, QPushButton, QPlainTextEdit, QProgressBar, QScrollArea, QSpinBox, QTabWidget, QVBoxLayout, QWidget)

from .readiness import screening_identity
from .qt_config_shortcuts import open_configuration, shortcut_text
from .qt_processing_scope import scope_controls, scope_choice, confirm_reassessment
from .services.processing_scope import resolve_scope
from .services.filter_config import FilterConfigService
from .services.ai_screening import AIScreeningMode, AIScreeningOptions, AIScreeningProgress, AIScreeningSummary
from .services.ai_usage import AIUsageTotals
from .services.filtering import FilteringMode, FilteringOptions, FilteringProgress, FilteringSummary
from .services.screening_workspace import BasicPhase, PreflightPlan, ScreeningWorkspaceData, prepare_preflight, run_basic, run_confirmed_ai
from .services.tasks import TaskState, TaskResult
from .qt_tasks import QueuedExecution, QueuePlanChanged, job_snapshot_guard
from .qt_help import information_button


class ScreeningPhase(str, Enum):
    IDLE = "idle"
    BASIC = "basic"
    PREFLIGHT = "preflight"
    CONFIRMING = "confirming"
    AI = "ai"


_BASIC_LABELS = {FilteringMode.PENDING: "Unfiltered jobs", FilteringMode.FORCE: "Force re-evaluation"}
_AI_LABELS = {AIScreeningMode.PENDING: "Awaiting AI screening", AIScreeningMode.OUTDATED: "Outdated assessments", AIScreeningMode.FORCE: "Force re-screening"}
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
    return (f"Passed {c.passed} · Rejected {c.rejected} · Current/preserved {c.already_current}\n"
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
        self._service_check = None
        self.phase = ScreeningPhase.IDLE
        self.selected_ids: tuple[int, ...] = ()
        self.plan: PreflightPlan | None = None
        self._data: ScreeningWorkspaceData | None = None
        self._full = False
        self._scope_label = "All unprocessed jobs"
        self._generation = None
        self._basic_revision = None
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
        heading=QHBoxLayout();heading.addWidget(self.overview_label,1)
        heading.addWidget(information_button(self,"Filtering","Basic filtering uses local filter terms and is free. AI screening checks your search preferences and needs paid approval. Scope selects vacancies; reassessment is exceptional. When queuing Run both, review AI screening separately after basic filtering finishes."))
        layout.addLayout(heading)
        self.config_label = QLabel("Configuration has not been inspected.")
        self.config_label.setWordWrap(True)
        layout.addWidget(self.config_label)
        config_buttons = QHBoxLayout()
        self.reload_button = QPushButton("Reload configuration")
        self.reload_button.clicked.connect(lambda: window.refresh_jobs(force=True))
        self.rules_folder = QPushButton("Filter terms")
        self.filter_prompt = QPushButton("Filter prompt")
        self.search_preferences = QPushButton("Search preferences")
        self._shortcuts = (
            (self.rules_folder, "Filter terms", "filters/Basic_filters.py", "examples/filters/Basic_filters.py", True),
            (self.filter_prompt, "Filter prompt", "prompts/01_Filter_prompt.txt", "examples/prompts/01_Filter_prompt.txt", False),
            (self.search_preferences, "Search preferences", "prompts/Search_Preferences.txt", "examples/prompts/Search_Preferences.txt", False),
        )
        config_buttons.addWidget(self.reload_button)
        for button, label, local, example, folder in self._shortcuts:
            button.clicked.connect(lambda _checked=False, local=local, example=example, folder=folder:
                                   window.open_settings("Filtering", {"filters/Basic_filters.py":"rules","prompts/01_Filter_prompt.txt":"filter_prompt","prompts/Search_Preferences.txt":"preferences"}[local]))
            button.setToolTip("Open the integrated Settings editor; example fallback is identified.")
            config_buttons.addWidget(button)
        layout.addLayout(config_buttons)
        form = QFormLayout()
        form.setRowWrapPolicy(QFormLayout.RowWrapPolicy.WrapLongRows)
        form.setVerticalSpacing(4)
        self.scope_combo, self.scope_date = scope_controls()
        scope_row = QHBoxLayout()
        scope_row.addWidget(self.scope_combo, 1); scope_row.addWidget(self.scope_date)
        form.addRow("Scope", scope_row)
        self.scope_info = QLabel()
        self.scope_info.setWordWrap(True)
        self.scope_info.hide()
        form.addRow(self.scope_info)
        self.advanced_button = QPushButton("Advanced options")
        self.advanced_button.setCheckable(True)
        self.advanced_button.setToolTip("Exceptional re-evaluation requires an additional confirmation; AI work may incur extra charges.")
        form.addRow(self.advanced_button)
        self.advanced_options = QWidget()
        modes = QHBoxLayout(self.advanced_options)
        modes.setContentsMargins(0, 0, 0, 0)
        modes.setSpacing(6)
        self.basic_mode = QComboBox()
        self.ai_mode = QComboBox()
        for mode, name in _BASIC_LABELS.items():
            self.basic_mode.addItem(name, mode.value)
        for mode, name in _AI_LABELS.items():
            self.ai_mode.addItem(name, mode.value)
        modes.addWidget(QLabel("Basic")); modes.addWidget(self.basic_mode, 1)
        modes.addWidget(QLabel("AI")); modes.addWidget(self.ai_mode, 1)
        form.addRow(self.advanced_options)
        self.advanced_options.hide()
        self.advanced_button.toggled.connect(self.advanced_options.setVisible)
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
        self.mode_description.hide()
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
        self.full_button = QPushButton("Run both")
        self.full_button.clicked.connect(lambda: self.start_basic(True))
        self.cancel_button = QPushButton("Cancel filtering")
        self.cancel_button.clicked.connect(window.request_background_cancellation)
        self.basic_button.setToolTip("Use local filter terms; no AI costs.")
        self.ai_button.setToolTip("Check search preferences with AI. Automatic read-only preflight; paid work needs confirmation.")
        self.full_button.setToolTip("Basic filtering, then AI screening within the same frozen vacancy population.")
        self.preflight_button.setParent(self.advanced_options)
        modes.addWidget(self.preflight_button)
        for i, button in enumerate((self.basic_button, self.ai_button, self.full_button, self.cancel_button)):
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
        self.scope_date.dateChanged.connect(self._options_changed)
        self.advanced_button.toggled.connect(self._advanced_toggled)
        self._options_changed()
        self.set_actions_enabled(True)

    def _issue_clicked(self, item):
        job_id = item.data(Qt.ItemDataRole.UserRole)
        if job_id is not None:
            self.open_job.emit(job_id)

    def set_selection(self, ids):
        self.selected_ids = FilteringOptions(job_ids=tuple(ids)).job_ids
        self.scope_combo.setItemText(1, f"Selected jobs only ({len(self.selected_ids)})")
        self.scope_combo.setCurrentIndex(1)
        self.invalidate_preflight("Selection changed")

    def _advanced_toggled(self, opened):
        if not opened:
            self.basic_mode.setCurrentIndex(0)
            self.ai_mode.setCurrentIndex(0)

    def _options_changed(self, *_):
        self._update_scope_info()
        self.limit_spin.setEnabled(self.limit_combo.currentData() == "custom" and self.phase is ScreeningPhase.IDLE)
        basic = ("Unfiltered jobs and unsuccessful attempts without previous success." if self.basic_mode.currentData() == FilteringMode.PENDING.value
                 else "Force re-evaluates rules and preserves applicable AI decisions after a pass.")
        self.mode_description.setText(basic + " " + _AI_DESCRIPTIONS[AIScreeningMode(self.ai_mode.currentData())])
        self.invalidate_preflight("Execution options changed")

    def invalidate_preflight(self, reason):
        self._options_revision += 1
        if self.plan is not None:
            self.plan = None
            self.preflight_view.setPlainText(f"Preflight expired: {reason}. Run a new preflight.")

    def _update_scope_info(self):
        self.scope_info.setText(self._data.last_run_label if self._data else "Loading recorded scraping run.")
        self.scope_info.setVisible(self.scope_combo.currentData() == "last_run")

    def _selection(self):
        return self.selected_ids if self.scope_combo.currentIndex() == 1 else None

    def _scope(self):
        return scope_choice(self.scope_combo, self.scope_date, self.selected_ids)

    def _options(self):
        limit = self.limit_combo.currentData()
        if limit == "custom":
            limit = self.limit_spin.value()
        mode = AIScreeningMode(self.ai_mode.currentData())
        return AIScreeningOptions(mode, self._selection(), limit, unassessed_only=mode is AIScreeningMode.PENDING)

    def set_workspace(self, data: ScreeningWorkspaceData):
        if self._data is not None and (self._data.readiness.rules != data.readiness.rules or self._data.readiness.ai_config != data.readiness.ai_config):
            self.invalidate_preflight("Configuration changed")
        self._data = data
        for button, label, local, example, folder in self._shortcuts:
            button.setText(shortcut_text(self.window.project_root, label, local, example))
        self._update_scope_info()
        self._render_configuration(data)
        r = data.readiness
        attempts = r.ai_config.settings.max_attempts if r.ai_config else 3
        self.expenditure_label.setText(f"Up to {attempts} provider attempts per logical assessment. Retries may incur additional API expenditure. Changing prompts/models never starts paid screening. Monetary cost: unavailable.")
        o = data.overview
        if o is None:
            self.overview_label.setText(data.database_error or "Database unavailable")
        else:
            number = lambda value: str(value) if value is not None else "—"
            self.overview_label.setText(f"Active vacancies {o.active} · Unfiltered {number(o.awaiting_basic)} · Basic rejected {o.basic_rejected} · Awaiting AI screening {number(o.awaiting_ai)}\n"
                f"AI accepted {o.ai_accepted} · AI rejected {o.ai_rejected} · Matching eligible {o.matching_eligible} · Latest unsuccessful {o.unsuccessful} · Basic review {number(o.review_basic)}; AI review {number(o.review_ai)}\nCounts overlap; — requires valid configuration.")
        self.window.update_actions()

    def set_service_readiness(self, check):
        self._service_check = check
        if self._data is not None:
            self._render_configuration(self._data)

    def _render_configuration(self, data):
        r = data.readiness
        model = r.ai_config.model if r.ai_config else "Unavailable"
        key = "Present; connection unverified" if r.credentials_available else (r.credentials_error or "Missing / unset")
        check = self._service_check
        if r.credentials_available and r.ai_config and check and check.config_identity == screening_identity(r.ai_config):
            key = check.detail
        self.config_label.setTextFormat(Qt.TextFormat.PlainText)
        self.config_label.setText(
            f"Rules: {'Validated' if r.rules is not None else r.rules_error} · {r.rules_source}\n"
            f"AI prompt: {r.prompt_source} · Preferences: {r.preferences_source}\n"
            f"AI configuration: {'Validated locally' if r.ai_config else r.ai_error} · Model: {model} · Credentials: {key}\n"
            f"Database: {data.database_error or 'Validated canonical database'}")

    def set_actions_enabled(self, enabled):
        idle = enabled and self.phase is ScreeningPhase.IDLE
        data = self._data
        basic_ok = bool(data and data.overview is not None and data.readiness.rules is not None)
        ai_ok = bool(basic_ok and data.readiness.ai_config is not None)
        for control in (self.scope_combo, self.scope_date, self.advanced_button, self.basic_mode, self.ai_mode, self.limit_combo,
                        self.reload_button, self.rules_folder, self.filter_prompt, self.search_preferences):
            control.setEnabled(idle)
        if self.window.processing_active:
            for control in (self.reload_button,self.rules_folder,self.filter_prompt,self.search_preferences):
                control.setEnabled(False)
        self.limit_spin.setEnabled(idle and self.limit_combo.currentData() == "custom")
        self.basic_button.setEnabled(idle and basic_ok)
        self.full_button.setEnabled(idle and basic_ok)
        self.preflight_button.setEnabled(idle and ai_ok)
        credential_ok = self.plan.credentials_available if self.plan is not None else bool(data and data.readiness.credentials_available)
        self.ai_button.setEnabled(idle and ai_ok and credential_ok)
        self.cancel_button.setEnabled(self.phase in {ScreeningPhase.BASIC, ScreeningPhase.PREFLIGHT, ScreeningPhase.AI}
                                      and self.window.background_cancellable
                                      and not (self.phase is ScreeningPhase.PREFLIGHT and self.window.processing_active))

    def _set_phase(self, phase):
        self.phase = phase
        self.window.update_actions()

    def _finish(self, message, *, refresh=False):
        self.operation_label.setText(message)
        if not self.window.processing_active:self.window.task_status.setText(message)
        self._set_phase(ScreeningPhase.IDLE)
        if refresh:
            self.window.refresh_jobs()
        else:
            self.window.maybe_refresh_workspace()

    def start_basic(self, full):
        if not self.window.interaction_available or self.phase is not ScreeningPhase.IDLE:
            return
        db, root = self.window.db_path, self.window.project_root
        self._full = full
        scope = self._scope()
        self._ai_options = self._options()
        mode = FilteringMode(self.basic_mode.currentData())
        basic_options = FilteringOptions(mode, unassessed_only=mode is FilteringMode.PENDING)
        self.invalidate_preflight("Basic filtering changes eligibility")
        self._generation = self.window.database_generation
        self._basic_revision = self._options_revision
        self._set_phase(ScreeningPhase.PREFLIGHT)
        self.operation_label.setText("Resolving processing scope.")
        def resolve(context):
            population=resolve_scope(db,scope)
            return population,FilterConfigService(root).load(),job_snapshot_guard(db,population.ids)
        self.window.run_background("Resolving processing scope.", resolve,
            None, result_callback=lambda result: self._scope_ready(result, db, root, basic_options),
            cancellable=True, screening=True,independent=True)

    def _scope_ready(self, result, db, root, options):
        if (result.state is not TaskState.SUCCEEDED or self._generation != self.window.database_generation or db != self.window.db_path
                or self._basic_revision != self._options_revision or self.window.closing_after_task):
            self._finish("Basic filtering stopped - scope unavailable or changed")
            return
        resolved, rules, guard = result.value
        self._scope_label = resolved.label
        self.operation_label.setText(resolved.label)
        if options.mode is not FilteringMode.PENDING:
            self._set_phase(ScreeningPhase.CONFIRMING)
            if not confirm_reassessment(self, resolved.label.replace("All unprocessed jobs", "All active vacancies (re-evaluation)"), "Basic filtering", 0):
                self._finish("Basic filtering re-evaluation declined")
                return
        if (self._generation != self.window.database_generation or self._basic_revision != self._options_revision
                or self.window.closing_after_task):
            self._finish("Basic filtering stopped - scope changed")
            return
        if self.window.processing_active or any(isinstance(i,QueuedExecution) for i in self.window.review_queue.items):
            full=self._full; frozen=replace(options,job_ids=resolved.ids)
            def work(context,progress):
                try:
                    if (job_snapshot_guard(db,resolved.ids)!=guard or
                            FilterConfigService(root).load().fingerprint!=rules.fingerprint):
                        raise QueuePlanChanged()
                except Exception as exc:
                    context.raise_if_cancelled()
                    raise QueuePlanChanged("Vacancies or basic rules changed; review again") from exc
                return run_basic(db,root,frozen,context,progress,rules=rules)
            def completed(result):
                self._full=False;self._scope_label=resolved.label
                self._basic_done(result,db,root)
                if full:self.operation_label.setText("Basic filtering finished. Review and authorise AI screening separately.")
            label=resolved.label + ("; AI screening requires separate review" if full else "")
            item=QueuedExecution(label,"Basic filtering",self._generation,work,detail_callback=self.show_progress,
                                 job_ids=frozenset(resolved.ids),kind="basic",result_callback=completed)
            added=self.window.enqueue_execution(item)
            self._finish(("Basic filtering queued; AI screening requires separate review after basic filtering" if full else "Basic filtering queued") if added else "Overlapping filtering task already queued")
            return
        self._set_phase(ScreeningPhase.BASIC)
        self.window.run_background("Basic filtering.", lambda context, progress: run_basic(db, root, replace(options, job_ids=resolved.ids), context, progress, rules=rules),
            None, result_callback=lambda result: self._basic_done(result, db, root), detail_callback=self.show_progress, cancellable=True, screening=True, processing=True)

    def _basic_done(self, result: TaskResult, db, root):
        self.latest_basic = result.value.summary if isinstance(result.value, BasicPhase) else None
        self.latest_ai = None
        self.issues.clear()
        if self.latest_basic is not None:
            self.summary_view.setPlainText(basic_summary_text(self.latest_basic) + "\nScope: " + self._scope_label)
            self._add_issues(self.latest_basic.issues)
            self._terminal_progress(self.latest_basic.counts.processed, self.latest_basic.selected)
        else:
            self.summary_view.setPlainText(f"Basic filtering — {result.state.value}\n{self._failure_message(result)}")
        self.results_tabs.setCurrentWidget(self.summary_view)
        self.scroll.ensureWidgetVisible(self.results_tabs)
        valid = (db == self.window.db_path and self._generation == self.window.database_generation
                 and self._basic_revision == self._options_revision)
        self.window.invalidate_workspace()
        if result.state is TaskState.SUCCEEDED and self._full and not valid:
            self._finish("Basic filtering completed — active database changed; AI stage stopped", refresh=True)
        elif result.state is TaskState.SUCCEEDED and self._full and not self.window.closing_after_task:
            options = replace(self._ai_options, job_ids=result.value.job_ids)
            self._begin_preflight(db, root, options, self._scope_label, True, result.value.rules)
        else:
            self._finish(f"Basic filtering {'completed' if result.state is TaskState.SUCCEEDED else result.state.value} - {self._scope_label}", refresh=True)

    def start_preflight(self, auto_confirm):
        if not self.window.interaction_available or self.phase is not ScreeningPhase.IDLE:
            return
        self._full = False
        self.invalidate_preflight("Preparing a new preflight")
        self._begin_preflight(self.window.db_path, self.window.project_root, self._options(), self._scope(), auto_confirm)

    def _begin_preflight(self, db, root, options, scope, auto_confirm, rules=None):
        revision = self._options_revision
        self._generation = self.window.database_generation
        self._set_phase(ScreeningPhase.PREFLIGHT)
        self.operation_label.setText("Checking AI eligibility…")
        self.preflight_view.setPlainText("Checking eligibility without API requests…")
        if not self._full:
            self.results_tabs.setCurrentWidget(self.preflight_view)
            self.scroll.ensureWidgetVisible(self.results_tabs)
        def prepare(context):
            plan=prepare_preflight(db,root,options,scope,context,rules)
            return plan,job_snapshot_guard(db,plan.options.job_ids)
        self.window.run_background("AI preflight…", prepare,
            None, result_callback=lambda result: self._preflight_done(result, auto_confirm, revision), cancellable=True, screening=True,independent=True)

    def _preflight_done(self, result, auto_confirm, revision):
        if result.state is not TaskState.SUCCEEDED:
            self.plan = None
            message = f"AI preflight {result.state.value}: {self._failure_message(result)}"
            self.preflight_view.setPlainText(message)
            self.results_tabs.setCurrentWidget(self.preflight_view)
            self.scroll.ensureWidgetVisible(self.results_tabs)
            self._finish(message, refresh=self._full)
            return
        if revision != self._options_revision or self._generation != self.window.database_generation:
            self.preflight_view.setPlainText("Preflight expired: choices or database changed. Run a new preflight.")
            self._finish("AI preflight expired — options changed")
            return
        self.plan,self._plan_guard = result.value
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
        upper = p.within_limit * attempts
        ceiling = (f"{upper} within frozen selection" if limit is None else
                   f"{limit * attempts} under configured limit (selected scope caps this at {upper})")
        return (f"Mode: {_AI_LABELS[plan.options.mode]} · Scope: {plan.scope_label} · Model: {plan.config.model}\n"
                f"Selected {p.selected} · Deterministically eligible {p.eligible} · Already assessed {p.already_assessed} · Outdated {p.outdated}\n"
                f"Historical AI preserved for review {p.historical_preserved} � Requires basic filtering {p.needs_deterministic} · Excluded {p.excluded} · Unavailable/invalid {p.unavailable}\n"
                f"Planned logical assessments {p.planned_assessments} · Within limit {p.within_limit}\n"
                f"Assessment limit: {'No limit' if limit is None else limit} · Maximum attempts/assessment: {attempts} · Potential maximum provider invocations: {ceiling}\n"
                f"Snapshot: prompt {plan.config.fingerprint[:12]}, rules {plan.rules.fingerprint[:12]}. Eligibility is advisory; the original selected IDs and this configuration will be reused.\n"
                "Already assessed and outdated overlap eligible. Retries may incur additional expenditure; monetary cost is unavailable.")

    def start_ai(self):
        if not self.window.interaction_available or self.phase is not ScreeningPhase.IDLE:
            return
        if self.plan is None:
            self.start_preflight(True)
        else:
            self._full = False
            self._confirm()

    def _confirm(self):
        plan = self.plan
        if plan is None or plan.database != self.window.db_path or self._generation != self.window.database_generation:
            self.invalidate_preflight("Active database changed")
            self._finish("Run a new AI preflight before starting", refresh=True)
            return
        if plan.preflight.within_limit == 0 or not plan.credentials_available:
            self._finish("No AI requests will start — check the preflight and credentials")
            return
        self._set_phase(ScreeningPhase.CONFIRMING)
        repeated = "\nThis mode may repeat previously paid assessments." if plan.options.mode is not AIScreeningMode.PENDING else ""
        if repeated and not confirm_reassessment(self, plan.scope_label.replace("All unprocessed jobs", "All active vacancies (re-evaluation)"), _AI_LABELS[plan.options.mode],
                                                plan.preflight.within_limit * plan.config.settings.max_attempts):
            self._finish("AI re-evaluation declined - no requests started", refresh=self._full)
            return
        if self.plan is not plan or self._generation != self.window.database_generation or self.window.closing_after_task:
            self._finish("Preflight no longer applies - run preflight again")
            return
        queued=self.window.processing_active or any(isinstance(i,QueuedExecution) for i in self.window.review_queue.items)
        answer = QMessageBox.question(self, "Confirm paid AI screening", self.plan_text(plan) + repeated + ("\n\nAuthorise this exact plan for automatic serial execution? Changed inputs require fresh approval." if queued else "\n\nStart AI screening using this immutable preflight snapshot?"),
                                     QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No, QMessageBox.StandardButton.No)
        if answer != QMessageBox.StandardButton.Yes or self.window.closing_after_task:
            self._finish("AI screening declined; completed basic results retained; AI screening not run")
            return
        if plan.database != self.window.db_path or self.plan is not plan or self._generation != self.window.database_generation:
            self._finish("Preflight no longer applies — run preflight again")
            return
        self.plan = None
        if queued:
            guard=self._plan_guard
            factory=self.window.ai_provider_factory
            def work(context,progress):
                try:
                    fresh=prepare_preflight(plan.database,plan.project_root,replace(plan.options,planned_job_ids=None),plan.scope_label,context)
                    if (fresh.config!=plan.config or fresh.rules.fingerprint!=plan.rules.fingerprint
                            or fresh.preflight!=plan.preflight or not fresh.credentials_available
                            or job_snapshot_guard(plan.database,plan.options.job_ids)!=guard):
                        raise QueuePlanChanged()
                except Exception as exc:
                    context.raise_if_cancelled()
                    raise QueuePlanChanged("Screening inputs changed; review again") from exc
                return run_confirmed_ai(plan,context,progress,factory,verification=self.window.verification)
            item=QueuedExecution(plan.scope_label,"AI screening",self._generation,work,detail_callback=self.show_progress,
                                 job_ids=frozenset(plan.preflight.request_ids),kind="screening",result_callback=self._ai_done)
            added=self.window.enqueue_execution(item)
            self._finish("Exact AI screening plan authorised and queued" if added else "Overlapping screening plan already queued")
            return
        self._set_phase(ScreeningPhase.AI)
        self.operation_label.setText("AI screening…")
        factory = self.window.ai_provider_factory
        self.window.run_background("AI screening…", lambda context, progress: run_confirmed_ai(plan, context, progress, factory, verification=self.window.verification),
            None, result_callback=self._ai_done, detail_callback=self.show_progress, cancellable=True, screening=True, processing=True)

    def _ai_done(self, result):
        self.window.mark_readiness_dirty()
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
        self._finish(f"AI screening {status}" + (f": {self._failure_message(result)}" if self.latest_ai is None else ""), refresh=True)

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
