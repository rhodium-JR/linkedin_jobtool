"""Canonical vacancy table and screening detail/history presentation."""
from __future__ import annotations
from .qt_help import information_button

import json
from contextlib import ExitStack
from datetime import date, datetime, timedelta

from PySide6.QtCore import Qt, Signal, QItemSelectionModel, QSettings, QSignalBlocker, QUrl
from PySide6.QtGui import QColor, QDesktopServices
from PySide6.QtWidgets import (QAbstractItemView, QCheckBox, QComboBox, QHBoxLayout, QLabel, QLineEdit,
    QPlainTextEdit, QPushButton, QSpinBox, QSplitter, QTableWidget, QTableWidgetItem, QTabWidget, QVBoxLayout, QWidget,
    QHeaderView, QMenu, QMessageBox)

from .qt_matching_views import ScoreItem, assessment_text as matching_assessment_text, matching_cell, plain_tooltip
from .qt_screening import usage_text
from .services.ai_usage import AIUsageTotals
from .services.processing_scope import discovery_date
from .services.job_database_workspace import JobStage, derive_stage, has_submission
from .services.matching_workspace import ASSESSMENT_LABELS
from .services.screening import (AIScreeningResult, DeterministicScreeningResult, ImportedScreeningResult,
    ScreeningAttempt, ScreeningFailure, ScreeningSkipped, ScreeningStage, ScreeningState)
from .services.screening_workspace import ScreeningRow


STATE_LABELS = {ScreeningState.UNPROCESSED: "Unprocessed", ScreeningState.BASIC_PASSED: "Basic passed",
    ScreeningState.BASIC_REJECTED: "Basic rejected", ScreeningState.AI_ACCEPTED: "AI accepted",
    ScreeningState.AI_REJECTED: "AI rejected", ScreeningState.FAILED: "Failed", ScreeningState.SKIPPED: "Skipped"}
STAGE_LABELS = {ScreeningStage.DETERMINISTIC: "Basic", ScreeningStage.AI: "AI", ScreeningStage.LEGACY_IMPORT: "Imported"}


def _show(value):
    if value is None or value == "":
        return "Unknown"
    return str(getattr(value, "value", value))


def attempt_label(attempt):
    if attempt is None:
        return "No assessment"
    return STATE_LABELS.get(attempt.state, "Unknown outcome")


def applicability(attempt, state):
    if state.effective_attempt is not None and attempt.attempt_id == state.effective_attempt.attempt_id:
        return "Current effective assessment"
    if attempt.inapplicable_reason:
        return "Superseded response — history only"
    if attempt.input_version_id is None:
        return "Uncertain version provenance"
    if attempt.input_version_id != state.current_version_id:
        return "Historical vacancy version"
    if attempt.preserved_ai_attempt_id is not None:
        return "Basic pass preserved an AI decision"
    if attempt.state in {ScreeningState.FAILED, ScreeningState.SKIPPED}:
        return "Unsuccessful attempt — effective decision retained" if state.effective_attempt else "Unsuccessful attempt"
    return "Earlier assessment"


def assessment_text(attempt: ScreeningAttempt, state) -> str:
    lines = [f"{STAGE_LABELS[attempt.stage]} · {attempt_label(attempt)} · {applicability(attempt, state)}",
             f"Timestamp: {_show(attempt.run_at)}", f"Version: {_show(attempt.input_version_id)} · Origin: {'Imported' if attempt.source_db is not None else 'Native'}",
             f"Provider: {_show(attempt.provider)} · Model: {_show(attempt.model)}"]
    result = attempt.result
    if isinstance(result, AIScreeningResult):
        lines += [f"AI summary: {result.summary}", f"Job type: {result.job_type.value}",
                  f"PhD requirement: {result.phd_requirement.value}", f"Subject area: {result.subject_area}",
                  f"Seniority: {result.seniority.value}", f"Experience requirement (years): {_show(result.experience_years)}",
                  f"Working language: {result.working_language.value}", f"AI decision: {result.decision.value}",
                  f"Rejection category: {_show(result.bin_reason) if result.bin_reason else 'Not applicable'}", f"Rationale: {result.reason}"]
    elif isinstance(result, DeterministicScreeningResult):
        lines.append(f"Deterministic rejection reason: {_show(result.reason)}" if not result.passed else "Deterministic rules passed.")
    elif isinstance(result, ScreeningFailure):
        lines.append(f"Failure: {result.error_type} — {result.error_message}")
    elif isinstance(result, ScreeningSkipped):
        lines.append(f"Skipped: {result.reason}")
    elif isinstance(result, ImportedScreeningResult):
        # Show known fields only; original imported evidence remains in history.
        data = json.loads(result.raw_json)
        lines += [f"Original status: {_show(result.legacy_status)}", f"Decision: {_show(result.decision)}",
                  f"Rejection reason: {_show(result.rejection_reason)}", f"AI summary: {_show(data.get('ai_summary'))}",
                  f"Job type: {_show(data.get('ai_job_type'))}"]
        for label, key in (("PhD requirement", "phd_requirement"), ("Subject area", "subject_area"),
                           ("Seniority", "seniority"), ("Experience requirement (years)", "experience_years"),
                           ("Working language", "working_language"), ("Rejection category", "bin_reason"),
                           ("Rationale", "reason")):
            lines.append(f"{label}: {_show(data.get('ai_' + key, data.get(key)))}")
        if attempt.state is ScreeningState.FAILED and attempt.error_message:
            lines.append("Failure recorded in imported history; raw diagnostic details are omitted.")
    if attempt.request_usage is None:
        lines.append("Provider usage: unavailable for this assessment.")
    else:
        totals = AIUsageTotals()
        for request in attempt.request_usage:
            totals = totals.add(request)
        lines.append(usage_text(totals))
    return "\n".join(lines)


FILTERS = ("All active", "Unprocessed", "Awaiting AI screening", "Basic rejected", "AI accepted", "AI rejected",
           "Failed or skipped assessments", "Matching eligible", "Archived", "All including archived")

COLUMN_LABELS = ("Title", "Company", "Location", "Screening", "Latest attempt", "Match eligible",
                 "Last seen", "LinkedIn ID", "URL", "Match score", "Match level",
                 "Matching status", "Match freshness", "Applications", "Scraped date", "Stage")
CORE_COLUMNS = (0, 1, 14, 15, 9)
DEFAULT_ORDER = CORE_COLUMNS + tuple(i for i in range(len(COLUMN_LABELS)) if i not in CORE_COLUMNS)
DEFAULT_VISIBLE = frozenset((*CORE_COLUMNS, 2))
DEFAULT_WIDTHS = (200, 125, 110, 125, 130, 105, 110, 110, 220, 90, 95, 150, 110, 150, 110, 145)
COLUMN_SETTINGS_KEY = "job_database/columns_v1"
LINK_CONFIRMATION_LIMIT = 5


def vacancy_url(value):
    """Accept only well-formed absolute HTTP(S) links with a host."""
    if not isinstance(value, str) or not value.strip():
        return None
    url = QUrl(value.strip(), QUrl.ParsingMode.StrictMode)
    if not url.isValid() or url.scheme().lower() not in {"http", "https"} or not url.host() or url.userInfo():
        return None
    return url


class JobDatabasePanel(QWidget):
    filter_selected = Signal(object)
    match_selected = Signal(object)
    request_detail = Signal(int)
    prepare_application = Signal(int)

    def __init__(self, settings_path=None):
        super().__init__()
        self.rows: tuple[ScreeningRow, ...] = ()
        self.rows_by_id = {}
        self.matching_rows = {}
        self.application_rows = {}
        self.stages = {}
        self.dashboard_ids = None
        self.dashboard_label = ""
        self._actions_enabled = False
        self.detail_job_id: int | None = None
        self._detail_state = None
        self._history: tuple[ScreeningAttempt, ...] = ()
        layout = QVBoxLayout(self)
        actions = QHBoxLayout()
        self.search = QLineEdit()
        self.search.setPlaceholderText("Search title, company, location or ID")
        self.filter_combo = QComboBox()
        self.filter_combo.addItems(FILTERS)
        self.stage_filter = QComboBox()
        self.stage_filter.addItems(("Any stage", *(stage.value for stage in JobStage)))
        self.stage_filter.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.stage_filter.setMinimumContentsLength(10)
        self.reset_filters_button = QPushButton("Reset filters")
        self.match_status_filter = QComboBox()
        self.match_status_filter.addItems(("Any matching status", "Matched (any score)", *ASSESSMENT_LABELS, "Latest unsuccessful"))
        self.match_status_filter.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.match_status_filter.setMinimumContentsLength(12)
        self.minimum_score = QSpinBox()
        self.minimum_score.setRange(-1, 100)
        self.minimum_score.setSpecialValueText("Any score")
        self.minimum_score.setValue(-1)
        self.minimum_score.setToolTip("Minimum numeric match score")
        self.discovery_filter = QComboBox()
        for label, days in (("All dates", None), ("Today", 1), ("Last 3 days", 3),
                            ("Last 7 days", 7), ("Last 30 days", 30)):
            self.discovery_filter.addItem(label, days)
        self.discovery_filter.setToolTip("First discovered, not posting, last seen or matching date. Includes today in local calendar days. Unknown dates appear in All dates.")
        self.hide_submitted = QCheckBox("Hide submitted")
        self.hide_submitted.setToolTip("Hide vacancies with any explicitly recorded submission, including archived application attempts.")
        self.filter_button = QPushButton("Filter selected")
        self.match_button = QPushButton("Matching")
        self.application_button = QPushButton("Create application")
        self.detail_button = QPushButton("Vacancy details")
        self.open_links_button = QPushButton("Open links")
        self.open_links_button.setToolTip("Open selected vacancy URLs in the default browser.")
        self.columns_button = QPushButton("Columns")
        self.columns_menu = QMenu(self.columns_button)
        self.columns_button.setMenu(self.columns_menu)
        for widget in (self.search, self.filter_combo, self.stage_filter, self.reset_filters_button):
            actions.addWidget(widget, 1 if widget is self.search else 0)
        layout.addLayout(actions)
        review_filters = QHBoxLayout()
        review_filters.addWidget(QLabel("Discovered"))
        review_filters.addWidget(self.discovery_filter)
        review_filters.addWidget(QLabel("Min score"))
        review_filters.addWidget(self.minimum_score)
        review_filters.addWidget(self.match_status_filter)
        review_filters.addWidget(self.hide_submitted)
        review_filters.addStretch()
        layout.addLayout(review_filters)
        job_actions = QHBoxLayout()
        job_actions.addWidget(self.filter_button)
        job_actions.addWidget(self.match_button)
        job_actions.addWidget(self.detail_button)
        job_actions.addWidget(self.application_button)
        job_actions.addWidget(self.open_links_button)
        job_actions.addWidget(self.columns_button)
        job_actions.addWidget(information_button(self,"Job Database","Scraped date is the first day a vacancy was discovered, not its posting or matching date. Stage reflects saved screening, matching and actual submission. Imported scores remain available. Reset filters clears every filter without changing records."))
        job_actions.addStretch()
        layout.addLayout(job_actions)
        self.count_label = QLabel("Job database has not been loaded.")
        layout.addWidget(self.count_label)
        split = QSplitter(Qt.Orientation.Vertical)
        self.table = QTableWidget(0, len(COLUMN_LABELS))
        self.table.setHorizontalHeaderLabels(COLUMN_LABELS)
        self.table.horizontalHeaderItem(4).setToolTip("Latest current-version screening attempt")
        self.table.horizontalHeaderItem(14).setToolTip("First discovery date in local calendar days; not vacancy posting or matching date")
        self.table.horizontalHeaderItem(15).setToolTip("Derived from current screening, matching provenance and explicitly recorded submissions")
        self.table.setAlternatingRowColors(True)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setSortingEnabled(True)
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        header = self.table.horizontalHeader()
        header.setSectionsMovable(True)
        header.setStretchLastSection(False)
        self._column_settings = QSettings(str(settings_path), QSettings.Format.IniFormat, self) if settings_path is not None else None
        self._column_actions = {}
        for index in DEFAULT_ORDER:
            if index in CORE_COLUMNS:
                continue
            action = self.columns_menu.addAction(COLUMN_LABELS[index])
            action.setCheckable(True)
            action.toggled.connect(lambda visible, col=index: self._toggle_column(col, visible))
            self._column_actions[index] = action
        self.columns_menu.addSeparator()
        self.columns_menu.addAction("Reset columns", self.reset_columns)
        self._load_columns()
        header.sectionMoved.connect(self._save_columns)
        header.sectionResized.connect(self._column_resized)
        self.table.sortItems(14, Qt.SortOrder.DescendingOrder)
        split.addWidget(self.table)
        self.detail_tabs = QTabWidget()
        self.detail_view = QPlainTextEdit()
        self.detail_view.setReadOnly(True)
        self.detail_view.setPlainText("Select a vacancy and choose View screening details.")
        self.detail_tabs.addTab(self.detail_view, "Vacancy details")
        history_panel = QSplitter(Qt.Orientation.Horizontal)
        self.history_table = QTableWidget(0, 7)
        self.history_table.setHorizontalHeaderLabels(["Time", "Stage", "Outcome", "Version", "Applicability", "Provider / model", "Origin"])
        self.history_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.history_table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.history_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.history_table.setColumnWidth(4, 205)
        self.history_table.horizontalHeader().setStretchLastSection(True)
        self.history_detail = QPlainTextEdit()
        self.history_detail.setReadOnly(True)
        history_panel.addWidget(self.history_table); history_panel.addWidget(self.history_detail)
        history_panel.setStretchFactor(0, 3); history_panel.setStretchFactor(1, 2)
        self.detail_tabs.addTab(history_panel, "Screening history")
        split.addWidget(self.detail_tabs)
        split.setStretchFactor(0, 3); split.setStretchFactor(1, 2)
        layout.addWidget(split, 1)
        self.search.textChanged.connect(self.render)
        self.filter_combo.currentIndexChanged.connect(self.render)
        self.minimum_score.valueChanged.connect(self.render)
        self.match_status_filter.currentIndexChanged.connect(self.render)
        self.discovery_filter.currentIndexChanged.connect(self.render)
        self.hide_submitted.toggled.connect(self.render)
        self.stage_filter.currentIndexChanged.connect(self.render)
        self.reset_filters_button.clicked.connect(self.reset_filters)
        self.open_links_button.clicked.connect(self.open_selected_links)
        self.filter_button.clicked.connect(lambda: self.filter_selected.emit(self.selected_ids()))
        self.match_button.clicked.connect(lambda: self.match_selected.emit(self.selected_ids()))
        self.detail_button.clicked.connect(self._request_current)
        self.application_button.clicked.connect(self._prepare_current)
        self.table.itemSelectionChanged.connect(lambda: self.set_actions_enabled(self._actions_enabled))
        self.table.cellDoubleClicked.connect(lambda *_: self._request_current())
        self.history_table.itemSelectionChanged.connect(self._history_selected)
        self.set_actions_enabled(False)

    def _apply_columns(self, order, visible, widths):
        header = self.table.horizontalHeader()
        self._column_widths = list(widths)
        with QSignalBlocker(header):
            for column in range(len(COLUMN_LABELS)):
                self.table.setColumnHidden(column, False)
            for position, column in enumerate(order):
                header.moveSection(header.visualIndex(column), position)
                self.table.setColumnWidth(column, widths[column])
            for column in range(len(COLUMN_LABELS)):
                self.table.setColumnHidden(column, column not in visible)
        for column, action in self._column_actions.items():
            with QSignalBlocker(action):
                action.setChecked(column in visible)

    def _load_columns(self):
        if self._column_settings is not None:
            try:
                saved = json.loads(self._column_settings.value(COLUMN_SETTINGS_KEY, ""))
                order, visible, widths = saved["order"], saved["visible"], saved["widths"]
                count = len(COLUMN_LABELS)
                if (len(order) == count and all(type(i) is int for i in order)
                        and sorted(order) == list(range(count))
                        and all(type(i) is int and 0 <= i < count for i in visible)
                        and set(CORE_COLUMNS) <= set(visible)
                        and len(widths) == count
                        and all(type(w) is int and 20 <= w <= 4000 for w in widths)):
                    self._apply_columns(order, set(visible), widths)
                    return
            except (ValueError, TypeError, KeyError, RuntimeError):
                pass
        self._apply_columns(DEFAULT_ORDER, DEFAULT_VISIBLE, DEFAULT_WIDTHS)

    def _save_columns(self, *_):
        if self._column_settings is None:
            return
        header = self.table.horizontalHeader()
        self._column_settings.setValue(COLUMN_SETTINGS_KEY, json.dumps({
            "order": [header.logicalIndex(i) for i in range(len(COLUMN_LABELS))],
            "visible": [i for i in range(len(COLUMN_LABELS)) if not self.table.isColumnHidden(i)],
            "widths": self._column_widths,
        }))

    def _column_resized(self, column, _old, width):
        if width > 0:
            self._column_widths[column] = width
            self._save_columns()

    def _toggle_column(self, column, visible):
        self.table.setColumnHidden(column, not visible)
        if not visible and self.table.horizontalHeader().sortIndicatorSection() == column:
            self.table.sortItems(14, Qt.SortOrder.DescendingOrder)
        self._save_columns()

    def reset_columns(self):
        self._apply_columns(DEFAULT_ORDER, DEFAULT_VISIBLE, DEFAULT_WIDTHS)
        self._save_columns()

    def reset_filters(self, *, include_archived=False, render=True):
        self.dashboard_ids = None
        self.dashboard_label = ""
        controls = (self.search, self.filter_combo, self.stage_filter, self.minimum_score,
                    self.discovery_filter, self.match_status_filter, self.hide_submitted)
        with ExitStack() as stack:
            for control in controls:
                stack.enter_context(QSignalBlocker(control))
            self.search.clear()
            self.filter_combo.setCurrentText("All including archived" if include_archived else FILTERS[0])
            self.stage_filter.setCurrentIndex(0)
            self.minimum_score.setValue(-1)
            self.discovery_filter.setCurrentIndex(0)
            self.match_status_filter.setCurrentIndex(0)
            self.hide_submitted.setChecked(False)
        if render:
            self.render()

    def show_dashboard_population(self, ids, label, *, good=False):
        self.reset_filters(include_archived=True, render=False)
        self.dashboard_ids = frozenset(ids)
        self.dashboard_label = label
        if good:
            with QSignalBlocker(self.minimum_score):
                self.minimum_score.setValue(70)
        self.render()

    def open_selected_links(self):
        if not self._actions_enabled:
            return
        urls, skipped, duplicates = {}, 0, 0
        for job_id in self.selected_ids():
            row = self.rows_by_id.get(job_id)
            url = vacancy_url(row.job.url if row else None)
            if url is None:
                skipped += 1
            elif bytes(url.toEncoded()) in urls:
                duplicates += 1
            else:
                urls[bytes(url.toEncoded())] = url
        if len(urls) > LINK_CONFIRMATION_LIMIT and QMessageBox.question(
                self, "Open vacancy links", f"Open {len(urls)} browser tabs?",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No) != QMessageBox.StandardButton.Yes:
            return
        if not self._actions_enabled:
            return
        failed = 0
        for url in urls.values():
            try:
                if not QDesktopServices.openUrl(url):
                    failed += 1
            except (OSError, RuntimeError):
                failed += 1
        if skipped or duplicates or failed:
            QMessageBox.information(self, "Vacancy links",
                f"Opening requested for {len(urls) - failed}. Skipped {skipped} missing/invalid, {duplicates} duplicate. Failed to open {failed}.")

    def selected_ids(self) -> tuple[int, ...]:
        return tuple(sorted({int(self.table.item(index.row(), 0).data(Qt.ItemDataRole.UserRole))
                             for index in self.table.selectionModel().selectedRows() if self.table.item(index.row(), 0)}))

    def _request_current(self):
        cell = self.table.item(self.table.currentRow(), 0)
        if cell:
            self.request_detail.emit(int(cell.data(Qt.ItemDataRole.UserRole)))

    def _prepare_current(self):
        ids = self.selected_ids()
        if self._actions_enabled and len(ids) == 1:
            self.prepare_application.emit(ids[0])

    def set_actions_enabled(self, enabled, *, processing=None):
        self._actions_enabled = enabled
        if processing is not None:self._processing=processing
        ids = self.selected_ids()
        self.application_button.setEnabled(enabled and len(ids) == 1)
        self.open_links_button.setEnabled(enabled and bool(ids))
        self.filter_button.setEnabled(enabled and not getattr(self,'_processing',False))
        self.detail_button.setEnabled(enabled)
        self.match_button.setEnabled(enabled and not getattr(self,'_processing',False))

    def load_rows(self, rows, matching_rows=(), application_summaries=()):
        self.application_rows = {}
        for summary in application_summaries:
            record = summary.application
            self.application_rows.setdefault(record.vacancy.original_job_id, []).append(record)
        self.rows = rows
        self.rows_by_id = {row.job_id: row for row in rows}
        self.matching_rows = {row.job_id: row for row in matching_rows}
        self.stages = {row.job_id: derive_stage(row, self.matching_rows.get(row.job_id),
                                               self.application_rows.get(row.job_id, ())) for row in rows}
        self.render()

    def clear_detail(self, message):
        self.detail_job_id = None
        self._detail_state = None
        self._history = ()
        self.detail_view.setPlainText(message)
        self.history_table.setRowCount(0)
        self.history_detail.clear()

    def _matches(self, row, mode, text, today):
        job = row.job
        state = job.state
        if self.dashboard_ids is not None and row.job_id not in self.dashboard_ids:
            return False
        if mode == "Archived" and not state.archived:
            return False
        if state.archived and mode not in {"Archived", "All including archived"}:
            return False
        days = self.discovery_filter.currentData()
        if days is not None:
            discovered = discovery_date(job.first_seen)
            if discovered is None or not today - timedelta(days=days - 1) <= discovered <= today:
                return False
        if self.hide_submitted.isChecked() and has_submission(row.job_id, self.application_rows.get(row.job_id, ())):
            return False
        if self.stage_filter.currentIndex() and self.stage_filter.currentText() != self.stages[row.job_id].value:
            return False
        matching = self.matching_rows.get(row.job_id)
        display = matching.display if matching else None
        if self.minimum_score.value() >= 0 and (display is None or display.score is None or display.score < self.minimum_score.value()):
            return False
        status_filter = self.match_status_filter.currentText()
        if self.match_status_filter.currentIndex() and (display is None or not (
                display.score is not None if status_filter == "Matched (any score)" else
                display.latest_unsuccessful if status_filter == "Latest unsuccessful" else display.status == status_filter)):
            return False
        predicate = {"Unprocessed": state.state is ScreeningState.UNPROCESSED,
                     "Awaiting AI screening": row.awaits_ai is True,
                     "Basic rejected": state.state is ScreeningState.BASIC_REJECTED,
                     "AI accepted": state.state is ScreeningState.AI_ACCEPTED,
                     "AI rejected": state.state is ScreeningState.AI_REJECTED,
                     "Failed or skipped assessments": row.unsuccessful,
                     "Matching eligible": state.matching_eligible}.get(mode, True)
        return predicate and (not text or text in " ".join(str(v or "") for v in
            (job.snapshot.title, job.snapshot.company, job.snapshot.location, job.linkedin_id, job.url, job.job_id)).casefold())

    def render(self, *_):
        ids = set(self.selected_ids())
        mode = self.filter_combo.currentText()
        today = date.today()
        text = self.search.text().strip().casefold()
        visible = [row for row in self.rows if self._matches(row, mode, text, today)]
        scroll = self.table.verticalScrollBar().value()
        header = self.table.horizontalHeader()
        sort_col, direction = header.sortIndicatorSection(), header.sortIndicatorOrder()
        blocker = QSignalBlocker(self.table)
        self.table.setSortingEnabled(False)
        self.table.setRowCount(len(visible))
        for i, row in enumerate(visible):
            job = row.job
            state = job.state
            latest = state.latest_current_attempt
            latest_label = attempt_label(latest)
            if latest is not None and latest.inapplicable_reason:
                latest_label = "Superseded response"
            elif latest is not None and latest.preserved_ai_attempt_id:
                latest_label = "Basic pass (AI retained)"
            values = (job.snapshot.title, job.snapshot.company, job.snapshot.location,
                      ("Archived · " if state.archived else "") + STATE_LABELS[state.state], latest_label,
                      "Yes" if state.matching_eligible else "No", job.last_seen, job.linkedin_id, job.url)
            for col, value in enumerate(values):
                cell = QTableWidgetItem(str(value or ""))
                cell.setToolTip(plain_tooltip(value or ""))
                cell.setData(Qt.ItemDataRole.UserRole, job.job_id)
                if col == 3 and not state.archived:
                    colour = {ScreeningState.AI_ACCEPTED: "#91d5b5", ScreeningState.BASIC_PASSED: "#9ecee8",
                              ScreeningState.BASIC_REJECTED: "#e4a6a6", ScreeningState.AI_REJECTED: "#e4a6a6",
                              ScreeningState.FAILED: "#e2c28a", ScreeningState.SKIPPED: "#e2c28a"}.get(state.state)
                    if colour:
                        cell.setForeground(QColor(colour))
                self.table.setItem(i, col, cell)
            matching = self.matching_rows.get(job.job_id)
            display = matching.display if matching else None
            self.table.setItem(i, 9, ScoreItem(display, job.job_id))
            for col, value in enumerate((display.level, display.status, display.freshness) if display else ("—", "Unavailable", "Unknown"), start=10):
                self.table.setItem(i, col, matching_cell(value, job.job_id, status=display.status if display and col == 11 else None))
            applications = self.application_rows.get(job.job_id, ())
            statuses = ", ".join(a.raw_status + (" (archived)" if a.archived_at else "") for a in applications)
            self.table.setItem(i, 13, matching_cell(f"{len(applications)}: {statuses}" if applications else "None", job.job_id))
            discovered = discovery_date(job.first_seen)
            item = matching_cell(discovered.isoformat() if discovered else "-", job.job_id)
            item.setToolTip(plain_tooltip(job.first_seen if discovered else "Unknown first discovery date"))
            self.table.setItem(i, 14, item)
            stage = self.stages[job.job_id]
            stage_item = matching_cell(stage.value, job.job_id)
            stage_item.setToolTip(plain_tooltip(
                f"{stage.value}; Screening: {STATE_LABELS[state.state]}{'; archived vacancy' if state.archived else ''}"
                + (f"; Matching: {display.status}; latest: {display.latest}" if display else "")
                + ("; current basic rules not verified" if row.needs_basic else "")
                + ("; AI screening instructions changed or unknown" if row.outdated_ai else "")))
            colour = {JobStage.APPLIED: "#91d5b5", JobStage.MATCHED: "#91d5b5",
                      JobStage.BASIC_REJECTED: "#e4a6a6", JobStage.AI_REJECTED: "#e4a6a6",
                      JobStage.REVIEW: "#e2c28a", JobStage.MATCHED_REVIEW: "#e2c28a",
                      JobStage.IMPORTED: "#9ec6e8", JobStage.HISTORICAL: "#e2c28a"}.get(stage)
            if colour:
                stage_item.setForeground(QColor(colour))
            self.table.setItem(i, 15, stage_item)
        self.table.setSortingEnabled(True)
        if sort_col >= 0:
            self.table.sortItems(sort_col, direction)
        self.table.clearSelection()
        for i in range(self.table.rowCount()):
            if self.table.item(i, 0).data(Qt.ItemDataRole.UserRole) in ids:
                self.table.selectionModel().select(self.table.model().index(i, 0), QItemSelectionModel.SelectionFlag.Select | QItemSelectionModel.SelectionFlag.Rows)
        self.table.verticalScrollBar().setValue(scroll)
        blocker.unblock()
        self.set_actions_enabled(self._actions_enabled)
        self.count_label.setText(f"{len(visible)} of {len(self.rows)} vacancies · Select rows for filtering, matching or details")
        if self.dashboard_ids is not None:
            label=self.dashboard_label if self.dashboard_label.startswith("Analytics: ") else f"Dashboard: {self.dashboard_label}"
            self.count_label.setText(f"{label} | {len(visible)} of {len(self.dashboard_ids)} snapshot vacancies | Reset filters to clear")
        if mode == "Awaiting AI screening" and any(row.awaits_ai is None for row in self.rows):
            self.count_label.setText("Awaiting AI requires validated deterministic rules. Reload configuration.")

    def focus_job(self, job_id):
        def find():
            return next((i for i in range(self.table.rowCount()) if self.table.item(i, 0).data(Qt.ItemDataRole.UserRole) == job_id), None)
        index = find()
        if index is None:
            self.reset_filters(include_archived=True)
            index = find()
        if index is not None:
            self.table.setCurrentCell(index, 0)
            self.table.selectRow(index)
            self.table.scrollToItem(self.table.item(index, 0))
            return True
        return False

    def set_detail(self, job_id, state, history):
        selected = self.history_table.currentRow()
        previous_id = self._history[selected].attempt_id if self.detail_job_id == job_id and 0 <= selected < len(self._history) else None
        self.detail_job_id = job_id
        self._detail_state, self._history = state, tuple(reversed(history))
        job = next((row.job for row in self.rows if row.job_id == job_id), None)
        latest_label = attempt_label(state.latest_attempt)
        if state.latest_attempt is not None:
            latest_label += f" · {applicability(state.latest_attempt, state)}"
        lines = [f"Job {job_id} · {STATE_LABELS[state.state]}", f"Matching eligible: {'Yes' if state.matching_eligible else 'No'}",
                 f"Latest attempt: {latest_label}"]
        if job:
            lines.insert(0, f"{_show(job.snapshot.title)} — {_show(job.snapshot.company)} · {_show(job.snapshot.location)}")
            lines.append(f"Stage: {self.stages[job_id].value}")
            lines.append(f"Scraped date: {_show(discovery_date(job.first_seen))}\nURL: {_show(job.url)}")
            applications = self.application_rows.get(job_id, ())
            if applications:
                lines.append("\nApplications\n" + "\n".join(
                    f"#{record.id}: {record.raw_status}"
                    + (" (archived)" if record.archived_at else "")
                    + (f"; submission recorded ({record.applied_at or 'date unknown'})" if record.submitted else "; no recorded submission")
                    for record in applications))
            else:
                lines.append("Applications: None")
        if state.effective_attempt is not None:
            lines.append("\nEffective assessment\n" + assessment_text(state.effective_attempt, state))
        if state.latest_attempt is not None and state.latest_attempt != state.effective_attempt:
            lines.append("\nLatest assessment\n" + assessment_text(state.latest_attempt, state))
        matching = self.matching_rows.get(job_id)
        if matching is not None:
            display = matching.display
            lines.append(f"\nMatching · {display.status} · {display.freshness}\nLatest matching attempt: {display.latest}\n"
                         + matching_assessment_text(display.attempt, matching.state) + "\nOpen in Matching for provenance and assessment history.")
        if job:
            lines.append(f"\nVacancy description\n{_show(job.snapshot.description)}")
        self.detail_view.setPlainText("\n".join(lines))
        self.history_table.blockSignals(True)
        self.history_table.setRowCount(len(self._history))
        for i, attempt in enumerate(self._history):
            values = (_show(attempt.run_at), STAGE_LABELS[attempt.stage], attempt_label(attempt), _show(attempt.input_version_id),
                      applicability(attempt, state), f"{_show(attempt.provider)} / {_show(attempt.model)}", "Native" if attempt.source_db is None else "Imported")
            for j, value in enumerate(values):
                self.history_table.setItem(i, j, QTableWidgetItem(value))
        self.history_table.blockSignals(False)
        if self._history:
            index = next((i for i, item in enumerate(self._history) if item.attempt_id == previous_id), 0)
            self.history_table.selectRow(index)
            self._history_selected()
        else:
            self.history_detail.setPlainText("No assessments recorded.")

    def _history_selected(self):
        i = self.history_table.currentRow()
        if self._detail_state is not None and 0 <= i < len(self._history):
            self.history_detail.setPlainText(assessment_text(self._history[i], self._detail_state))
