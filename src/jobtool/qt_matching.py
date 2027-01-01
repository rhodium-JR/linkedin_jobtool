"""Matching vacancy review, immutable paid confirmation and task presentation."""
from __future__ import annotations

from enum import Enum

from PySide6.QtCore import Qt, Signal, QItemSelectionModel, QTimer
from PySide6.QtWidgets import (QAbstractItemView, QCheckBox, QComboBox, QDialog, QDialogButtonBox,
    QGridLayout, QHBoxLayout, QLabel, QLineEdit, QListWidget, QListWidgetItem, QPlainTextEdit,
    QPushButton, QScrollArea, QSpinBox, QSplitter, QTableWidget, QTableWidgetItem, QTabWidget, QVBoxLayout, QWidget,
    QHeaderView, QProgressBar, QMenu)

from .qt_matching_views import ScoreItem, assessment_text, matching_cell, plain_tooltip, provenance_text, show
from .qt_screening import usage_text
from .readiness import matching_identity
from .qt_config_shortcuts import open_configuration, shortcut_text
from .qt_processing_scope import scope_controls, scope_choice, confirm_reassessment
from .services.ai_matching import MatchingExecutionOptions, MatchingMode, MatchingProgress, MatchingSummary
from .services.candidate_evidence import EvidenceOptions, EvidenceStatus
from .services.matching import MatchLevel
from .services.matching_config import DEFAULT_APPLICANT_COMMENTS, MatchingOptions
from .services.matching_workspace import (ASSESSMENT_LABELS, FRESHNESS_LABELS, READINESS_LABELS,
    applicability_label, attempt_status, prepare_matching_plan, run_confirmed_matching)
from .services.tasks import TaskState
from .qt_tasks import QueuedExecution, QueuePlanChanged, job_snapshot_guard
from .qt_help import information_button


class MatchingPhase(str, Enum):
    IDLE = "idle"
    PREFLIGHT = "preflight"
    CONFIRMING = "confirming"
    RUNNING = "running"


MODE_LABELS = {MatchingMode.PENDING: "Unmatched jobs", MatchingMode.OUTDATED: "Review outdated assessments", MatchingMode.FORCE: "Force re-evaluation"}
MODE_HELP = {MatchingMode.PENDING: "Ready vacancies with no previous successful assessment. Historical native and imported assessments are preserved.",
             MatchingMode.OUTDATED: "Ready native assessments with known outdated evidence, instructions or configuration. Imported-only scores are preserved.",
             MatchingMode.FORCE: "Deliberately reassess all scoped ready vacancies, including existing and imported assessments. Additional API expenditure is possible."}


def _plain(text=""):
    view = QPlainTextEdit()
    view.setReadOnly(True)
    view.setPlainText(text)
    view.setMinimumHeight(44)
    return view


def _label(text):
    label = QLabel(text)
    label.setTextFormat(Qt.TextFormat.PlainText)
    label.setWordWrap(True)
    return label


def _choice(values):
    combo = QComboBox()
    combo.addItems(values)
    combo.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
    combo.setMinimumContentsLength(8)
    return combo


def evidence_text(readiness):
    lines = []
    for report in readiness.evidence.reports:
        inclusion = "Included" if report.status is EvidenceStatus.VALID else "Disabled" if report.status is EvidenceStatus.DISABLED else "Unavailable"
        size = f" · {report.character_count:,} characters" if report.character_count is not None else ""
        lines.append(f"{report.source_id.replace('_', ' ').capitalize()} — {inclusion} · {report.origin.value} · {report.status.value}{size}\n{report.message}")
        lines.extend(report.warnings)
    for check in readiness.checks:
        origin = f" · {check.origin.value}" if check.origin else ""
        size = f" · {check.character_count:,} characters" if check.character_count is not None else ""
        lines.append(f"{check.component.replace('_', ' ').capitalize()}: {check.status.value}{origin}{size} · {check.message}")
        lines.extend(check.warnings)
    return "\n\n".join(lines)


def plan_text(approved):
    plan = approved.plan
    c, p = plan.config, plan.preflight
    provenance = c.provenance
    selected_ids = ", ".join(map(str, plan.job_ids)) or "None"
    limit = "Unlimited" if plan.options.max_assessments is None else str(plan.options.max_assessments)
    repeat = "Force may repeat existing assessments, including protected imported scores, at additional cost.\n" if plan.options.mode is MatchingMode.FORCE else ""
    included = ", ".join(document.source_id.replace("_", " ") for document in c.evidence.documents)
    warnings = tuple(warning for item in (*approved.readiness.evidence.reports, *approved.readiness.checks) for warning in item.warnings)
    warning_text = "\n".join(warnings) + "\n" if warnings else ""
    return (f"Mode: {MODE_LABELS[plan.options.mode]} · Scope: {approved.scope_label}\n"
            + repeat +
            f"Selected {p.selected} · AI accepted {p.general_eligible} · Ready {p.ready}\n"
            f"Unmatched {p.unmatched} · Native {p.existing_native} (current {p.current_native}, outdated {p.outdated_native}) · Protected imported {p.imported_only}; Historical review {p.historical_preserved}\n"
            f"Unknown provenance {p.unknown_provenance} · Outdated evidence {p.outdated_evidence}, instructions {p.outdated_instructions}, configuration {p.outdated_configuration}\n"
            f"Needs basic {p.needs_deterministic} · Needs AI {p.needs_ai_screening} · Excluded {p.excluded} · Unavailable {p.unavailable}\n"
            f"Eligible for mode {p.eligible_for_mode} · Planned logical assessments {p.planned_assessments} · Limit excluded {p.limit_excluded}\n"
            f"Assessment limit: {limit} · Maximum attempts per assessment: {p.max_attempts}\n"
            f"Maximum provider invocation ceiling: {p.invocation_ceiling}\n"
            f"Provider/model: {c.provider} / {c.model} · Credentials: {'Present, unverified' if approved.readiness.credentials_available else 'Missing or unavailable'}\n"
            f"Evidence: {included} · {c.evidence.source_count} source(s), {c.evidence.character_count:,} characters\n"
            + warning_text +
            f"Evidence fingerprint: {provenance.evidence.fingerprint}\nInstruction fingerprint: {provenance.instructions.prompt_fingerprint}\n"
            f"Guidance fingerprint: {show(provenance.instructions.guidance_fingerprint)}\nConfiguration fingerprint: {provenance.configuration.fingerprint}\n"
            f"Rules: {plan.rule_fingerprint} · Response contract: {c.response_contract_version}\n"
            "Counts overlap. Monetary expenditure is unknown. The ceiling is an upper bound on provider invocations; actual requests may differ.\n"
            "The confirmed evidence, instructions, model, rules and candidate scope are frozen. Configuration changes before execution require a new plan."
            + "\n\nEvidence and configuration\n" + evidence_text(approved.readiness) + f"\n\nFrozen canonical vacancy IDs\n{selected_ids}")


def run_counts_text(counts, usage, selected, planned):
    remaining = max(0, selected - counts.processed - counts.limit_excluded)
    return (f"Selected {selected} · Planned {planned} · Processed {counts.processed} · Unprocessed (excluding limit) {remaining} · Limit excluded {counts.limit_excluded}\n"
            f"Applicable success {counts.applicable_successful} · Superseded success {counts.superseded_successful} · Failed outcomes {counts.failed} · Skipped {counts.skipped}\n"
            f"Already current {counts.already_current} · Imported preserved {counts.imported_preserved} · Superseded failures {counts.superseded_failed}\n"
            f"Local pre-request failures {counts.local_pre_request_failures} (within failed/skipped) · Logical assessment starts {counts.logical_assessments}\n"
            f"Provider invocations {counts.provider_invocations} · Retries {counts.retries} · Actual or potentially sent requests {usage.request_attempts}\n"
            f"Responses received {usage.responses_received} · Validated responses {usage.successful_responses} · Persisted assessments {counts.persisted_assessments}\n\n"
            + usage_text(usage, include_request_counts=False) + "\nInvocation and outcome counts overlap. Requests with unknown usage may incur expenditure.")


def summary_text(summary):
    return (f"Matching — {summary.status.value.replace('_', ' ').capitalize()} · {MODE_LABELS[summary.mode]} · {summary.provider} / {summary.model}\n"
            f"Duration {(summary.completed_at-summary.started_at).total_seconds():.1f} s\n"
            + run_counts_text(summary.counts, summary.usage, summary.selected, summary.planned_assessments))


class MatchingPanel(QWidget):
    open_job = Signal(int)
    open_filtering = Signal()
    prepare_application = Signal(int)

    def __init__(self, window):
        super().__init__(window)
        self.window = window
        self._service_check = None
        self.phase = MatchingPhase.IDLE
        self.plan = None
        self._revision = 0
        self._generation = None
        self._data = None
        self.rows = ()
        self._selected = ()
        self.detail_job_id = None
        self.latest_summary = None
        self._summary_display_pending = False
        self._history = ()
        self._history_state = None
        self._history_job_id = None
        self._reload_timer = QTimer(self)
        self._reload_timer.setSingleShot(True)
        self._reload_timer.setInterval(350)
        self._reload_timer.timeout.connect(window.maybe_refresh_workspace)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(4, 4, 4, 4)
        layout.setSpacing(3)
        self.overview_label = _label("Matching overview - load saved vacancies.")
        self.overview_label.setObjectName("section")
        self.overview_label.setToolTip("Active vacancies; categories overlap. Readiness is local and credentials must also be present before execution.")
        heading=QHBoxLayout();heading.addWidget(self.overview_label,1)
        heading.addWidget(information_button(self,"Matching","Matching compares eligible jobs against your selected candidate evidence. Scores measure suitability, not probability. Previously successful and imported assessments are preserved unless you deliberately approve reassessment. A queued plan needs fresh approval if its inputs change."))
        layout.addLayout(heading)
        controls = QHBoxLayout()
        self.mode_combo = _choice(())
        for mode, name in MODE_LABELS.items():
            self.mode_combo.addItem(name, mode.value)
        self.scope_combo, self.scope_date = scope_controls()
        self.limit_combo = _choice(())
        self.limit_combo.addItem("Unlimited", None)
        for value in (10, 25, 50, 100):
            self.limit_combo.addItem(str(value), value)
        self.limit_combo.addItem("Custom", "custom")
        self.limit_spin = QSpinBox(); self.limit_spin.setRange(0, 2_147_483_647); self.limit_spin.setValue(50)
        self.limit_spin.hide()
        self.preflight_button = QPushButton("Preflight")
        self.run_button = QPushButton("Run matching")
        self.cancel_button = QPushButton("Cancel")
        self.advanced_button = QPushButton("Advanced options")
        self.advanced_button.setCheckable(True)
        self.advanced_button.setToolTip("Re-evaluation can repeat paid work and requires additional confirmation.")
        controls.addWidget(self.scope_combo)
        controls.addWidget(self.scope_date)
        controls.addWidget(QLabel("Limit")); controls.addWidget(self.limit_combo)
        controls.addWidget(self.limit_spin)
        self.run_button.setToolTip("Assess suitability against candidate evidence; automatic read-only preflight checks eligibility before paid confirmation.")
        for button in (self.run_button, self.cancel_button, self.advanced_button):
            controls.addWidget(button)
        controls.addStretch()
        layout.addLayout(controls)
        self.scope_info = _label("")
        self.scope_info.hide()
        layout.addWidget(self.scope_info)
        self.advanced_options = QWidget()
        advanced_processing = QHBoxLayout(self.advanced_options)
        advanced_processing.setContentsMargins(0, 0, 0, 0)
        advanced_processing.addWidget(QLabel("Assessment mode"))
        advanced_processing.addWidget(self.mode_combo, 1)
        advanced_processing.addWidget(self.preflight_button)
        self.advanced_options.hide()
        self.advanced_button.toggled.connect(self.advanced_options.setVisible)
        self.advanced_button.toggled.connect(self._advanced_toggled)
        layout.addWidget(self.advanced_options)
        self.config_label = _label("Matching configuration has not been inspected.")
        self.config_label.setToolTip("See Evidence for source validation and warnings. Provider compatibility is unverified.")
        layout.addWidget(self.config_label)
        filters = QHBoxLayout()
        self.search = QLineEdit(); self.search.setPlaceholderText("Search vacancies")
        self.minimum_score = QSpinBox(); self.minimum_score.setRange(-1, 100); self.minimum_score.setSpecialValueText("Any score"); self.minimum_score.setValue(-1)
        self.minimum_score.setToolTip("Minimum numeric match score; zero is a valid score.")
        self.status_filter = _choice(("All statuses", "Matched", *ASSESSMENT_LABELS, "Latest unsuccessful"))
        self.more_filters_button = QPushButton("Filters…"); self.more_filters_button.setCheckable(True)
        self.review_button = QPushButton("Review pane"); self.review_button.setCheckable(True); self.review_button.setChecked(True)
        self.review_button.setToolTip("Show or hide assessment, history, evidence and run details to maximise the vacancy table.")
        self.clear_button = QPushButton("Clear")
        filters.addWidget(self.search, 1); filters.addWidget(self.minimum_score); filters.addWidget(self.status_filter)
        filters.addWidget(self.more_filters_button); filters.addWidget(self.clear_button); filters.addWidget(self.review_button)
        layout.addLayout(filters)
        self.advanced_filters = QWidget()
        advanced = QGridLayout(self.advanced_filters); advanced.setContentsMargins(0, 0, 0, 0)
        self.level_filter = _choice(("All levels", *[level.value for level in MatchLevel]))
        self.origin_filter = _choice(("Any origin", "Native", "Imported", "None"))
        self.freshness_filter = _choice(("Any freshness", *FRESHNESS_LABELS))
        self.readiness_filter = _choice(("Any readiness", *dict.fromkeys(READINESS_LABELS.values())))
        self.company_filter = QLineEdit(); self.company_filter.setPlaceholderText("Company contains…")
        self.location_filter = QLineEdit(); self.location_filter.setPlaceholderText("Location contains…")
        for i, widget in enumerate((self.level_filter, self.origin_filter, self.freshness_filter, self.readiness_filter,
                                    self.company_filter, self.location_filter)):
            advanced.addWidget(widget, i // 3, i % 3)
        self.advanced_filters.hide(); self.more_filters_button.toggled.connect(self.advanced_filters.setVisible)
        layout.addWidget(self.advanced_filters)
        self.count_label = _label("No vacancies loaded.")
        review_actions = QHBoxLayout()
        review_actions.addWidget(self.count_label, 1)
        self.job_button = QPushButton("Job Database")
        self.application_button = QPushButton("Create application")
        self.application_button.setToolTip("Prepare or open an application; never automatically submits")
        self.history_button = QPushButton("Load history")
        self.filtering_button = QPushButton("Filtering")
        self.filtering_button.setToolTip("Open Filtering to complete prerequisites for selected vacancies")
        for button in (self.job_button, self.history_button, self.filtering_button, self.application_button):
            review_actions.addWidget(button)
        layout.addLayout(review_actions)
        split = QSplitter(Qt.Orientation.Vertical)
        self.table = QTableWidget(0, 10)
        self.table.setHorizontalHeaderLabels(["Title", "Company", "Location", "Score", "Level", "Assessment", "Freshness", "Readiness", "Assessment date", "Latest attempt"])
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setAlternatingRowColors(True)
        self.table.verticalHeader().hide()
        self.table.verticalHeader().setDefaultSectionSize(24)
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        for i, width in enumerate((190, 115, 100, 65, 92, 155, 100, 150, 185, 140)):
            self.table.setColumnWidth(i, width)
        self.table.setSortingEnabled(True); self.table.sortItems(3, Qt.SortOrder.DescendingOrder)
        split.addWidget(self.table)
        self.detail_tabs = QTabWidget()
        self.detail_view = _plain("Select a vacancy to inspect its assessment.")
        self.detail_tabs.addTab(self.detail_view, "Assessment")
        self.provenance_view = _plain("Select a vacancy to inspect provenance.")
        self.detail_tabs.addTab(self.provenance_view, "Provenance")
        history = QSplitter(Qt.Orientation.Horizontal)
        self.history_table = QTableWidget(0, 7)
        self.history_table.setHorizontalHeaderLabels(["Date", "Outcome", "Score", "Level", "Applicability", "Provider/model", "Origin"])
        self.history_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.history_table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.history_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.history_detail = _plain("Choose Load history for the selected vacancy.")
        history.addWidget(self.history_table); history.addWidget(self.history_detail)
        history.setStretchFactor(0, 3); history.setStretchFactor(1, 2)
        self.detail_tabs.addTab(history, "History")
        self.evidence_tab = QScrollArea(); self.evidence_tab.setWidgetResizable(True)
        evidence_body = QWidget(); self.evidence_tab.setWidget(evidence_body)
        evidence_layout = QVBoxLayout(evidence_body); evidence_layout.setContentsMargins(3, 3, 3, 3)
        evidence_controls = QHBoxLayout()
        self.include_cv = QCheckBox("Master CV"); self.include_skills = QCheckBox("Transferable skills")
        self.guidance_combo = _choice(("No guidance", "Applicant comments file", "Enter guidance"))
        self.reload_button = QPushButton("Reload configuration")
        self.config_shortcuts = QPushButton("Open files")
        self.config_menu = QMenu(self.config_shortcuts)
        self.config_shortcuts.setMenu(self.config_menu)
        self.config_menu.aboutToShow.connect(self._populate_config_menu)
        for widget in (self.include_cv, self.include_skills, self.guidance_combo, self.reload_button, self.config_shortcuts):
            evidence_controls.addWidget(widget)
        evidence_layout.addLayout(evidence_controls)
        self.guidance_text = QPlainTextEdit(); self.guidance_text.setPlaceholderText("Optional applicant guidance for this run"); self.guidance_text.setMaximumHeight(85); self.guidance_text.hide()
        evidence_layout.addWidget(self.guidance_text)
        self.evidence_view = _plain("Compact candidate profile is required. Supplementary sources are optional.")
        self.evidence_view.setMinimumHeight(130); evidence_layout.addWidget(self.evidence_view, 1)
        self.detail_tabs.addTab(self.evidence_tab, "Evidence")
        self.preflight_view = _plain("Run preflight to review the immutable plan before any paid requests.")
        self.detail_tabs.addTab(self.preflight_view, "Preflight")
        self.summary_view = _plain("No matching run completed yet.")
        self.detail_tabs.addTab(self.summary_view, "Run details")
        self.issues = QListWidget(); self.detail_tabs.addTab(self.issues, "Issues")
        split.addWidget(self.detail_tabs); split.setStretchFactor(0, 3); split.setStretchFactor(1, 2)
        split.setSizes([280, 180]); layout.addWidget(split, 1)
        self.review_button.toggled.connect(self.detail_tabs.setVisible)
        self.operation_label = _label("Ready")
        self.progress_label = _label("No matching run active.")
        self.progress_bar = QProgressBar(); self.progress_bar.setRange(0, 1); self.progress_bar.setValue(0)
        progress_row = QHBoxLayout(); progress_row.addWidget(self.operation_label, 2); progress_row.addWidget(self.progress_bar, 1)
        layout.addLayout(progress_row); layout.addWidget(self.progress_label)
        self.progress_bar.hide()
        self.progress_label.hide()

        for control in (self.search, self.company_filter, self.location_filter):
            control.textChanged.connect(self.render)
        for control in (self.status_filter, self.level_filter, self.origin_filter, self.freshness_filter, self.readiness_filter):
            control.currentIndexChanged.connect(self.render)
        self.minimum_score.valueChanged.connect(self.render)
        self.clear_button.clicked.connect(self.clear_filters)
        self.table.itemSelectionChanged.connect(self._selection_changed)
        self.table.cellDoubleClicked.connect(lambda *_: self._open_current())
        self.job_button.clicked.connect(self._open_current)
        self.application_button.clicked.connect(lambda: self.prepare_application.emit(self.detail_job_id) if self.detail_job_id is not None else None)
        self.filtering_button.clicked.connect(self.open_filtering.emit)
        self.history_button.clicked.connect(self.load_history)
        self.history_table.itemSelectionChanged.connect(self._history_selected)
        self.issues.itemDoubleClicked.connect(self._issue_clicked)
        self.preflight_button.clicked.connect(lambda: self.start_preflight(False))
        self.run_button.clicked.connect(self.start_matching)
        self.cancel_button.clicked.connect(window.request_background_cancellation)
        self.reload_button.clicked.connect(self._reload_configuration)
        for control in (self.mode_combo, self.scope_combo, self.limit_combo):
            control.currentIndexChanged.connect(self._options_changed)
        self.limit_spin.valueChanged.connect(self._options_changed)
        self.scope_date.dateChanged.connect(self._options_changed)
        for control in (self.include_cv, self.include_skills):
            control.toggled.connect(self._evidence_changed)
        self.guidance_combo.currentIndexChanged.connect(self._evidence_changed)
        self.guidance_text.textChanged.connect(self._evidence_changed)
        self._options_changed()

    def config_options(self):
        mode = self.guidance_combo.currentIndex()
        return MatchingOptions(EvidenceOptions(include_master_cv=self.include_cv.isChecked(),
                                              include_transferable_skills=self.include_skills.isChecked()),
                               applicant_guidance=self.guidance_text.toPlainText() if mode == 2 else None,
                               applicant_comments_file=DEFAULT_APPLICANT_COMMENTS if mode == 1 else None)

    def _populate_config_menu(self):
        self.config_menu.clear()
        options = self.config_options()
        evidence = options.evidence
        entries = (
            ("Matching prompt", "prompts/02_Matching_prompt.txt", "examples/prompts/02_Matching_prompt.txt", options.prompt_path),
            ("Candidate profile", "prompts/Candidate_Profile.txt", "examples/prompts/Candidate_Profile.txt", evidence.candidate_profile),
            ("Master CV (optional)", "My_Profile/Master_CV.tex", "defaults/example_profile/Master_CV.tex", evidence.master_cv),
            ("Transferable skills (optional)", "My_Profile/Transferable_Skills_Evidence_Bank.txt", "defaults/example_profile/Transferable_Skills_Evidence_Bank.txt", evidence.transferable_skills),
            ("Applicant comments (optional)", str(DEFAULT_APPLICANT_COMMENTS), None, options.applicant_comments_file),
        )
        for label, local, example, explicit in entries:
            action = self.config_menu.addAction(shortcut_text(self.window.project_root, label, local, example, explicit=explicit))
            action.triggered.connect(lambda _checked=False, local=local, example=example, explicit=explicit:
                                     self.window.open_settings("Matching", {"My_Profile/Master_CV.tex":"master_cv","prompts/02_Matching_prompt.txt":"matching_prompt","prompts/Candidate_Profile.txt":"profile","My_Profile/Transferable_Skills_Evidence_Bank.txt":"skills",str(DEFAULT_APPLICANT_COMMENTS):"guidance"}[local]))

    def execution_options(self):
        limit = self.limit_combo.currentData()
        if limit == "custom":
            limit = self.limit_spin.value()
        ids = self.selected_ids() if self.scope_combo.currentIndex() == 1 else None
        mode = MatchingMode(self.mode_combo.currentData())
        return MatchingExecutionOptions(mode, ids, limit, unassessed_only=mode is MatchingMode.PENDING)

    def _advanced_toggled(self, opened):
        if not opened:
            self.mode_combo.setCurrentIndex(0)

    def _options_changed(self, *_):
        self._update_scope_info()
        self.limit_spin.setVisible(self.limit_combo.currentData() == "custom")
        self.mode_combo.setToolTip(MODE_HELP[MatchingMode(self.mode_combo.currentData())])
        self.invalidate_preflight("Execution options changed")
        if hasattr(self.window, "matching_panel"):
            self.window.update_actions()

    def _update_scope_info(self):
        self.scope_info.setText(self._data.last_run_label if self._data else "Loading recorded scraping run.")
        self.scope_info.setVisible(self.scope_combo.currentData() == "last_run")

    def _evidence_changed(self, *_):
        self.window.mark_readiness_dirty()
        self.guidance_text.setVisible(self.guidance_combo.currentIndex() == 2)
        self.invalidate_preflight("Evidence options changed")
        self.window.invalidate_matching_workspace()
        self.config_label.setText("Evidence options changed — inspecting configuration…")
        self._reload_timer.start()
        self.window.update_actions()

    def _reload_configuration(self):
        self.window.mark_readiness_dirty()
        self.invalidate_preflight("Configuration refreshed")
        self.window.invalidate_matching_workspace()
        self.window.maybe_refresh_workspace(force=True)

    def invalidate_preflight(self, reason):
        self._revision += 1
        if self.plan is not None:
            self.plan = None
            self.preflight_view.setPlainText(f"Preflight expired: {reason}. Run a new preflight.")

    def set_workspace(self, data):
        self._data, self.rows = data, data.rows
        self._update_scope_info()
        original_level = self.level_filter.currentText()
        levels = [level.value for level in MatchLevel]
        extra_levels = sorted({row.display.level for row in self.rows if row.display.level not in {*levels, "—"}})
        self.level_filter.blockSignals(True)
        self.level_filter.clear(); self.level_filter.addItems(("All levels", *levels, *extra_levels))
        self.level_filter.setCurrentText(original_level if original_level in {"All levels", *levels, *extra_levels} else "All levels")
        self.level_filter.blockSignals(False)
        o = data.overview
        if o is None:
            self.overview_label.setText(data.database_error or "Database unavailable")
        else:
            n = lambda value: str(value) if value is not None else "—"
            self.overview_label.setText(f"AI accepted {o.accepted} · Ready locally {n(o.ready)} · Unmatched {n(o.pending)} · Current {n(o.current)} · Outdated {n(o.outdated)} · Imported protected {o.imported}\n"
                f"Historical review {o.historical_review}; Unknown native {o.unknown_native} · Needs basic {n(o.needs_basic)} · Needs AI {n(o.needs_ai)} · Unsuccessful history {o.unsuccessful}")
        self._render_configuration(data)
        r = data.readiness
        self.evidence_view.setPlainText(evidence_text(r) + (f"\n\nDeterministic rules: {data.rules_error}" if data.rules_error else "\n\nDeterministic rules validated."))
        if self._summary_display_pending and self.latest_summary is not None:
            self._display_summary(self.latest_summary)
        self.render()
        self.window.update_actions()

    def set_service_readiness(self, check):
        self._service_check = check
        if self._data is not None:
            self._render_configuration(self._data)

    def _render_configuration(self, data):
        r = data.readiness
        key = "Credentials present (unverified)" if r.credentials_available else "Credentials missing or unavailable"
        check = self._service_check
        if r.credentials_available and r.snapshot and check and check.config_identity == matching_identity(r.snapshot):
            key = check.detail
        model = r.snapshot.model if r.snapshot else "Matching configuration unavailable"
        self.config_label.setText(f"{model} · {key} · {'Rules valid' if data.rule_fingerprint else 'Rules unavailable'} · See Evidence")

    def set_actions_enabled(self, enabled):
        idle = enabled and self.phase is MatchingPhase.IDLE
        data = self._data
        valid = bool(data and data.overview is not None and data.rule_fingerprint and data.readiness.configuration_valid
                     and not self.window._matching_dirty)
        for control in (self.mode_combo, self.scope_combo, self.scope_date, self.advanced_button, self.limit_combo, self.limit_spin, self.include_cv,
                        self.include_skills, self.guidance_combo, self.guidance_text, self.reload_button, self.config_shortcuts):
            control.setEnabled(idle)
        self.preflight_button.setEnabled(idle and valid)
        self.run_button.setEnabled(idle and valid and data.readiness.credentials_available)
        self.cancel_button.setEnabled(self.phase in {MatchingPhase.PREFLIGHT, MatchingPhase.RUNNING} and self.window.background_cancellable
                                      and not (self.phase is MatchingPhase.PREFLIGHT and self.window.processing_active))
        self.history_button.setEnabled(idle and self.detail_job_id is not None)
        self.job_button.setEnabled(idle and self.detail_job_id is not None)
        self.application_button.setEnabled(idle and len(self.selected_ids()) == 1)
        self.filtering_button.setEnabled(idle)

    def selected_ids(self):
        return tuple(sorted({self.table.item(index.row(), 0).data(Qt.ItemDataRole.UserRole)
                             for index in self.table.selectionModel().selectedRows() if self.table.item(index.row(), 0)}))

    def clear_filters(self):
        for control in (self.search, self.company_filter, self.location_filter):
            control.clear()
        self.minimum_score.setValue(-1)
        for control in (self.status_filter, self.level_filter, self.origin_filter, self.freshness_filter, self.readiness_filter):
            control.setCurrentIndex(0)

    def _matches(self, row):
        d, job = row.display, row.job
        snap = job.snapshot
        text = self.search.text().strip().casefold()
        if text and text not in " ".join(str(v or "") for v in (snap.title, snap.company, snap.location, job.linkedin_id, job.job_id)).casefold():
            return False
        if self.minimum_score.value() >= 0 and (d.score is None or d.score < self.minimum_score.value()):
            return False
        status = self.status_filter.currentText()
        if self.status_filter.currentIndex() and not (d.score is not None if status == "Matched" else
                d.latest_unsuccessful if status == "Latest unsuccessful" else d.status == status):
            return False
        for combo, value in ((self.level_filter, d.level), (self.origin_filter, d.origin), (self.freshness_filter, d.freshness), (self.readiness_filter, row.readiness)):
            if combo.currentIndex() and combo.currentText() != value:
                return False
        return (self.company_filter.text().strip().casefold() in str(snap.company or "").casefold()
                and self.location_filter.text().strip().casefold() in str(snap.location or "").casefold())

    def render(self, *_):
        selected = self.selected_ids()
        scroll = self.table.verticalScrollBar().value()
        header = self.table.horizontalHeader()
        sort_col, direction = header.sortIndicatorSection(), header.sortIndicatorOrder()
        visible = [row for row in self.rows if self._matches(row)]
        self.table.blockSignals(True); self.table.setSortingEnabled(False)
        self.table.setRowCount(len(visible))
        for i, row in enumerate(visible):
            job, d = row.job, row.display
            values = (job.snapshot.title or "", job.snapshot.company or "", job.snapshot.location or "", d.score_text,
                      d.level, d.status, d.freshness, row.readiness, d.date, d.latest)
            for col, value in enumerate(values):
                item = ScoreItem(d, row.job_id) if col == 3 else matching_cell(value, row.job_id, status=d.status if col == 5 else None)
                self.table.setItem(i, col, item)
        self.table.setSortingEnabled(True)
        self.table.sortItems(max(sort_col, 0), direction)
        self._select_rows(selected)
        self.table.verticalScrollBar().setValue(scroll)
        self.table.blockSignals(False)
        self.count_label.setText(f"{len(visible):,} of {len(self.rows):,} vacancies · {len(self.selected_ids())} selected · Score is AI suitability")
        self._selection_changed()

    def _select_rows(self, ids):
        self.table.clearSelection()
        for i in range(self.table.rowCount()):
            if self.table.item(i, 0).data(Qt.ItemDataRole.UserRole) in ids:
                self.table.selectionModel().select(self.table.model().index(i, 0), QItemSelectionModel.SelectionFlag.Select | QItemSelectionModel.SelectionFlag.Rows)

    def set_selection(self, ids):
        ids = tuple(ids)
        self.clear_filters()
        self.table.blockSignals(True); self._select_rows(ids); self.table.blockSignals(False)
        self.scope_combo.setCurrentIndex(1)
        self._selection_changed()

    def _selection_changed(self):
        ids = self.selected_ids()
        if ids != self._selected:
            self._selected = ids
            if self.scope_combo.currentIndex() == 1:
                self.invalidate_preflight("Selected vacancies changed")
        self.scope_combo.setItemText(1, f"Selected jobs only ({len(ids)})")
        self.count_label.setText(f"{self.table.rowCount():,} of {len(self.rows):,} vacancies · {len(ids)} selected · Score is AI suitability")
        current = self.table.item(self.table.currentRow(), 0)
        chosen = current.data(Qt.ItemDataRole.UserRole) if current and current.data(Qt.ItemDataRole.UserRole) in ids else (ids[0] if ids else None)
        if chosen != self.detail_job_id:
            self.clear_history()
        self.detail_job_id = chosen
        row = next((row for row in self.rows if row.job_id == chosen), None)
        if row:
            job, d = row.job, row.display
            header = (f"{show(job.snapshot.title)} — {show(job.snapshot.company)} · {show(job.snapshot.location)}\n"
                      f"Score {d.score_text} · {d.level} · {d.status} · {d.freshness}\n")
            if d.latest_unsuccessful and row.state.latest_attempt != d.attempt:
                header += "The latest attempt was unsuccessful. Retained assessment below.\n\n"
            metadata = f"\n\nVacancy {row.job_id} · {row.readiness} · Latest attempt: {d.latest}\nAssessment date: {d.date}\nOriginal vacancy URL: {show(job.url)}"
            self.detail_view.setPlainText(header + "\n" + assessment_text(d.attempt, row.state, self._provenance(), include_header=False) + metadata)
            self.provenance_view.setPlainText(provenance_text(d.attempt, self._provenance()))
        else:
            self.detail_view.setPlainText("Select a vacancy to inspect its assessment.")
            self.provenance_view.setPlainText("Select a vacancy to inspect provenance.")
        if hasattr(self.window, "matching_panel"):
            self.window.update_actions()

    def _provenance(self):
        return self._data.readiness.snapshot.provenance if self._data and self._data.readiness.snapshot else None

    def _open_current(self):
        if self.detail_job_id is not None:
            self.open_job.emit(self.detail_job_id)

    def clear_history(self):
        self._history = (); self._history_state = None; self._history_job_id = None
        self.history_table.setRowCount(0)
        self.history_detail.setPlainText("Choose Load history for the selected vacancy.")

    def load_history(self):
        if self.window.busy or self.detail_job_id is None:
            return
        from .services.matching import MatchingService
        db, job_id = self.window.db_path, self.detail_job_id
        rule_hash, provenance = self._data.rule_fingerprint, self._provenance()
        self.review_button.setChecked(True)
        self.detail_tabs.setCurrentIndex(2)
        self.history_detail.setPlainText("Loading canonical history…")
        self.window.run_background("Reading matching history…", lambda _ctx: MatchingService(db).get_job_detail(job_id, rule_fingerprint=rule_hash, provenance=provenance), None,
                                   result_callback=lambda result: self._history_loaded(db, job_id, result), silent=True)

    def _history_loaded(self, db, job_id, result):
        if db != self.window.db_path or job_id != self.detail_job_id:
            return
        if result.state is not TaskState.SUCCEEDED:
            self.history_detail.setPlainText("Could not load assessment history.")
            return
        state, history = result.value
        self._history_state, self._history = state, tuple(reversed(history)); self._history_job_id = job_id
        self.history_table.blockSignals(True); self.history_table.setRowCount(len(history))
        for i, attempt in enumerate(self._history):
            level = getattr(attempt.result, "match_level", None)
            score = getattr(attempt.result, "match_score", None)
            values = (show(attempt.run_at), attempt_status(attempt), show(score), show(level), applicability_label(state, attempt),
                      f"{show(attempt.provider)} / {show(attempt.model)}", attempt.origin.value)
            for j, value in enumerate(values):
                cell = QTableWidgetItem(value); cell.setToolTip(plain_tooltip(value)); self.history_table.setItem(i, j, cell)
        self.history_table.blockSignals(False)
        if self._history:
            self.history_table.selectRow(0); self._history_selected()
        else:
            self.history_detail.setPlainText("No assessments recorded.")

    def _history_selected(self):
        row = self.history_table.currentRow()
        if self._history_state is not None and 0 <= row < len(self._history):
            self.history_detail.setPlainText(assessment_text(self._history[row], self._history_state, self._provenance(), include_provenance=True))

    def _issue_clicked(self, item):
        job_id = item.data(Qt.ItemDataRole.UserRole)
        if job_id is not None:
            self.open_job.emit(job_id)

    def _set_phase(self, phase):
        self.phase = phase
        self.progress_bar.setVisible(phase is MatchingPhase.RUNNING)
        self.progress_label.setVisible(phase is MatchingPhase.RUNNING)
        self.window.update_actions()

    def _finish(self, message, *, refresh=False):
        self.operation_label.setText(message)
        if not self.window.processing_active:self.window.task_status.setText(message)
        self._set_phase(MatchingPhase.IDLE)
        if refresh:
            self.window.refresh_jobs()
        else:
            self.window.maybe_refresh_workspace()

    def start_preflight(self, auto_confirm=False):
        if not self.window.interaction_available or self.phase is not MatchingPhase.IDLE:
            return
        self.invalidate_preflight("Preparing a new plan")
        revision = self._revision
        db, root = self.window.db_path, self.window.project_root
        self._generation = self.window.database_generation
        config, options, scope = self.config_options(), self.execution_options(), scope_choice(self.scope_combo, self.scope_date, self.selected_ids())
        self._set_phase(MatchingPhase.PREFLIGHT)
        self.operation_label.setText("Read-only preflight…")
        self.preflight_view.setPlainText("Reviewing canonical eligibility and configuration without API requests…")
        self.review_button.setChecked(True)
        self.detail_tabs.setCurrentWidget(self.preflight_view)
        def prepare(ctx):
            approved=prepare_matching_plan(db,root,config,options,scope,ctx)
            return approved,job_snapshot_guard(db,approved.plan.job_ids,matching=True)
        self.window.run_background("Matching preflight…", prepare, None,
            result_callback=lambda result: self._preflight_done(result, revision, auto_confirm), cancellable=True, matching=True,independent=True)

    def _preflight_done(self, result, revision, auto_confirm):
        if result.state is not TaskState.SUCCEEDED:
            text = self._failure_message(result)
            self.preflight_view.setPlainText(text); self._finish(f"Matching preflight {result.state.value}: {text}")
            return
        approved,self._plan_guard = result.value
        if revision != self._revision or self._generation != self.window.database_generation or approved.plan.database_path != self.window.db_path.resolve():
            self._finish("Preflight expired — scope or configuration changed")
            return
        self.plan = approved
        self.preflight_view.setPlainText(plan_text(approved))
        if self.window.closing_after_task:
            self._finish("Preflight complete; application closing")
        elif approved.plan.preflight.planned_assessments == 0:
            self._finish("Preflight complete — no assessments planned")
        elif not approved.readiness.credentials_available:
            self._finish("Preflight complete — credentials missing; no requests started")
        elif auto_confirm:
            self._confirm()
        else:
            self._finish("Preflight complete — ready for confirmation")

    def start_matching(self):
        if not self.window.interaction_available or self.phase is not MatchingPhase.IDLE:
            return
        if self.plan is None:
            self.start_preflight(True)
        else:
            self._confirm()

    def confirm_plan(self, approved):
        dialog = QDialog(self)
        dialog.setWindowTitle("Confirm paid matching")
        dialog.resize(640, 465)
        layout = QVBoxLayout(dialog)
        prompt = _label("Force may repeat existing assessments at additional cost. Review this frozen plan. Monetary expenditure is unknown."
                        if approved.plan.options.mode is MatchingMode.FORCE else
                        "Review this frozen plan before starting API requests. Monetary expenditure is unknown.")
        layout.addWidget(prompt)
        if self.window.processing_active or any(isinstance(i,QueuedExecution) for i in self.window.review_queue.items):
            layout.addWidget(_label("This exact plan will run automatically in the task queue. Changed inputs require fresh approval."))
        layout.addWidget(_plain(plan_text(approved)), 1)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Yes | QDialogButtonBox.StandardButton.No)
        yes = buttons.button(QDialogButtonBox.StandardButton.Yes)
        no = buttons.button(QDialogButtonBox.StandardButton.No)
        yes.setText("Run confirmed plan"); yes.setAutoDefault(False)
        no.setText("Decline"); no.setAutoDefault(True)
        yes.clicked.connect(dialog.accept); no.clicked.connect(dialog.reject)
        layout.addWidget(buttons)
        # QDialogButtonBox may set an affirmative default during show. Explicitly
        # set the safe default again after Qt has laid out the modal dialog.
        def decline_default():
            yes.setDefault(False)
            no.setDefault(True)
            no.setFocus(Qt.FocusReason.OtherFocusReason)
        decline_default()
        QTimer.singleShot(0, decline_default)
        return dialog.exec() == QDialog.DialogCode.Accepted

    def _confirm(self):
        approved = self.plan
        if approved is None or self._generation != self.window.database_generation or approved.plan.database_path != self.window.db_path.resolve():
            self.invalidate_preflight("Active database changed"); self._finish("Run a new matching preflight")
            return
        if approved.plan.preflight.planned_assessments == 0 or not approved.readiness.credentials_available:
            self._finish("No matching requests will start — check plan and credentials")
            return
        self._set_phase(MatchingPhase.CONFIRMING)
        if approved.plan.options.mode is not MatchingMode.PENDING and not confirm_reassessment(
                self, approved.scope_label.replace("All unprocessed jobs", "All active vacancies (re-evaluation)"), MODE_LABELS[approved.plan.options.mode], approved.plan.preflight.invocation_ceiling):
            self._finish("Matching re-evaluation declined - no requests started")
            return
        if self.plan is not approved or self._generation != self.window.database_generation or self.window.closing_after_task:
            self._finish("Preflight no longer applies - run preflight again")
            return
        if not self.confirm_plan(approved) or self.window.closing_after_task:
            self._finish("Matching declined — no requests started")
            return
        if self.plan is not approved or self._generation != self.window.database_generation or approved.plan.database_path != self.window.db_path.resolve():
            self._finish("Preflight no longer applies — run preflight again")
            return
        self.plan = None
        if self.window.processing_active or any(isinstance(i,QueuedExecution) for i in self.window.review_queue.items):
            guard=self._plan_guard
            factory=self.window.matching_provider_factory
            def work(ctx,progress):
                try:
                    fresh=prepare_matching_plan(approved.plan.database_path,approved.root,approved.config_options,approved.plan.options,approved.scope_label,ctx)
                    if (fresh.plan!=approved.plan or not fresh.readiness.credentials_available or
                            job_snapshot_guard(approved.plan.database_path,approved.plan.job_ids,matching=True)!=guard):
                        raise QueuePlanChanged()
                except Exception as exc:
                    ctx.raise_if_cancelled()
                    raise QueuePlanChanged("Matching inputs changed; review again") from exc
                return run_confirmed_matching(approved,ctx,progress,factory,verification=self.window.verification)
            ids=frozenset(s.job_id for s in approved.plan.selections if s.kind.value=="request")
            item=QueuedExecution(approved.scope_label,"Matching",self._generation,work,detail_callback=self.show_progress,
                                 job_ids=ids,kind="matching",result_callback=self._matching_done)
            added=self.window.enqueue_execution(item)
            self._finish("Exact matching plan authorised and queued" if added else "Overlapping matching plan already queued")
            return
        self._set_phase(MatchingPhase.RUNNING)
        self.review_button.setChecked(True)
        self.detail_tabs.setCurrentWidget(self.summary_view)
        self.operation_label.setText("Matching…")
        factory = self.window.matching_provider_factory
        self.window.run_background("AI matching…", lambda ctx, progress: run_confirmed_matching(approved, ctx, progress, factory, verification=self.window.verification), None,
            result_callback=self._matching_done, detail_callback=self.show_progress, cancellable=True, matching=True, processing=True)

    @staticmethod
    def _failure_message(result):
        if result.state is TaskState.CANCELLED:
            return "Stopped at a safe checkpoint."
        if result.error_type in {"FilterConfigError", "MatchingConfigError"}:
            return result.error_message or "Configuration invalid"
        return f"Operation could not complete ({result.error_type or 'error'}). Refresh and retry."

    def _matching_done(self, result):
        self.window.mark_readiness_dirty()
        summary = result.value if isinstance(result.value, MatchingSummary) else None
        self.issues.clear()
        if summary is not None:
            self.latest_summary = summary
            self._summary_display_pending = True
            self._display_summary(summary)
            status = summary.status.value.replace("_", " ")
        else:
            status = result.state.value
            prior = "\n\nPrevious run\n" + summary_text(self.latest_summary) if self.latest_summary else ""
            self.summary_view.setPlainText(f"Matching — {status}\n{self._failure_message(result)}" + prior)
        self.detail_tabs.setCurrentWidget(self.summary_view)
        self.invalidate_preflight("Matching changes assessment history")
        self.clear_history()
        self._finish(f"Matching {status}", refresh=True)

    def _display_summary(self, summary):
        self.summary_view.setPlainText(summary_text(summary))
        self._terminal_progress(summary.counts, summary.selected)
        self.issues.clear()
        for issue in summary.issues:
            item = QListWidgetItem(f"{'Job ' + str(issue.job_id) + ': ' if issue.job_id is not None else ''}{issue.category.replace('_', ' ')} — {issue.message}")
            item.setData(Qt.ItemDataRole.UserRole, issue.job_id)
            self.issues.addItem(item)
        self._summary_display_pending = False

    def show_progress(self, progress):
        if not isinstance(progress, MatchingProgress) or self.phase is not MatchingPhase.RUNNING:
            return
        c, u = progress.counts, progress.usage
        stage = {"matching_request_starting": "Checking eligibility / waiting for provider", "matching_retry_wait": "Waiting before retry",
                 "matching_job_processed": "Vacancy processed", "matching_request_limit": "Assessment limit reached"}.get(progress.stage, "AI matching")
        if not self.window.cancellation_requested:
            self.operation_label.setText(stage + (f" · Job {progress.job_id}" if progress.job_id else ""))
        self._terminal_progress(c, progress.selected)
        self.progress_label.setText(f"Planned {progress.planned_assessments} · Started {c.logical_assessments} · Persisted records {c.persisted_assessments} · Requests (sent/possible) {u.request_attempts} · Failed vacancies {c.failed}")
        self.summary_view.setPlainText(run_counts_text(c, u, progress.selected, progress.planned_assessments))

    def _terminal_progress(self, counts, selected):
        self.progress_bar.setRange(0, max(1, selected))
        self.progress_bar.setValue(counts.processed)
        self.progress_bar.setFormat(f"{counts.processed} / {selected} processed")
