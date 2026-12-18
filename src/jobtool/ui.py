"""Desktop workspace with canonical DB tools and Find Jobs scraping UI."""
from __future__ import annotations

import json
import os
from datetime import datetime
from pathlib import Path

from PySide6.QtCore import Qt, QTimer, QProcess
from PySide6.QtWidgets import (QApplication, QDialog, QFileDialog, QHBoxLayout,
    QLabel, QMainWindow, QMessageBox, QPushButton, QTableWidget,
    QTableWidgetItem, QTextEdit, QVBoxLayout, QWidget, QProgressBar,
    QListWidget, QListWidgetItem, QGroupBox)

from .data import (activate_staging, backup_database, compare_import,
                   default_data_dir, initialize, inspect_sources, list_jobs,
                   restore_database, stage_import)
from .readiness import readiness
from .qt_tasks import TaskWorker
from .qt_scrape import ScrapeProcess
from .services.contracts import ProgressEvent, TaskContext
from .services.search_config import SearchConfigError, SearchConfigService
from .services.tasks import TaskCoordinator, TaskResult, TaskState


class MainWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle("LinkedIn Job Tool")
        self.resize(1040, 700)
        self.db_path = default_data_dir() / "jobtool.sqlite3"
        initialize(self.db_path)
        self.task_coordinator = TaskCoordinator()
        self.project_root = Path(__file__).resolve().parents[2]
        self.scrape_process: ScrapeProcess | None = None
        self._scrape_task_id: str | None = None
        self._close_when_scrape_done = False
        root = QWidget()
        layout = QVBoxLayout(root)
        self.setCentralWidget(root)
        heading = QLabel("Job Search Workspace")
        heading.setObjectName("heading")
        layout.addWidget(heading)
        self.readiness_view = QTextEdit()
        self.readiness_view.setReadOnly(True)
        self.readiness_view.setMaximumHeight(120)
        layout.addWidget(self.readiness_view)
        self.task_status = QLabel("Ready")
        self.progress_bar = QProgressBar()
        self.progress_bar.setRange(0, 100)
        self.progress_bar.setValue(0)
        layout.addWidget(self.task_status)
        layout.addWidget(self.progress_bar)
        buttons = QHBoxLayout()
        for label, fn in (("Import legacy databases…", self.import_databases),
                          ("Back up…", self.backup), ("Restore…", self.restore),
                          ("Refresh jobs", self.refresh_jobs)):
            button = QPushButton(label)
            button.clicked.connect(fn)
            buttons.addWidget(button)
        layout.addLayout(buttons)
        self.cancel_task_button = QPushButton("Cancel scrape")
        self.cancel_task_button.setEnabled(False)
        self.cancel_task_button.clicked.connect(self.request_scrape_cancellation)
        scrape_box = QGroupBox("Find Jobs — LinkedIn scraping")
        scrape_layout = QVBoxLayout(scrape_box)
        self.search_config_status = QLabel("Loading configured searches…")
        scrape_layout.addWidget(self.search_config_status)
        scrape_layout.addWidget(QLabel(
            "The desktop and terminal workflows share the persistent Chrome profile "
            "(LINKEDIN_PROFILE_DIR or the project default); run only one at a time."))
        self.search_list = QListWidget()
        self.search_list.setMaximumHeight(150)
        scrape_layout.addWidget(self.search_list)
        actions = QHBoxLayout()
        self.select_all_button = QPushButton("Select all")
        self.select_all_button.clicked.connect(self.select_all_searches)
        self.start_selected_button = QPushButton("Start selected")
        self.start_selected_button.clicked.connect(self.start_selected_searches)
        self.start_all_button = QPushButton("Start all")
        self.start_all_button.clicked.connect(self.start_all_searches)
        for button in (self.select_all_button, self.start_selected_button,
                       self.start_all_button, self.cancel_task_button):
            actions.addWidget(button)
        scrape_layout.addLayout(actions)
        self.scrape_current = QLabel("Current search: —")
        self.scrape_stage = QLabel("Stage: idle")
        scrape_layout.addWidget(self.scrape_current)
        scrape_layout.addWidget(self.scrape_stage)
        self.scrape_counts = QLabel("Extracted 0 · New 0 · Updated 0 · Unchanged 0 · Repeated 0")
        scrape_layout.addWidget(self.scrape_counts)
        self.scrape_issues = QTextEdit()
        self.scrape_issues.setReadOnly(True)
        self.scrape_issues.setMaximumHeight(100)
        scrape_layout.addWidget(self.scrape_issues)
        layout.addWidget(scrape_box)
        self.table = QTableWidget(0, 6)
        self.table.setHorizontalHeaderLabels(["Title", "Company", "Location", "Last seen", "LinkedIn ID", "URL"])
        self.table.setAlternatingRowColors(True)
        self.table.setSortingEnabled(True)
        self.table.horizontalHeader().setStretchLastSection(True)
        layout.addWidget(self.table, 1)
        self.setStyleSheet("""
            QWidget { background:#171a21; color:#e7eaf0; font-size:10pt; }
            QMainWindow { background:#11141a; }
            QLabel#heading { font-size:20pt; font-weight:600; padding:8px; }
            QTextEdit, QTableWidget { background:#202530; border:1px solid #343b49; border-radius:5px; }
            QPushButton { background:#2b3443; border:1px solid #465267; border-radius:5px; padding:8px 12px; }
            QPushButton:hover { background:#39475c; }
            QHeaderView::section { background:#252c38; padding:6px; border:0; }
        """)
        self.show_readiness()
        self.refresh_jobs()
        self._threads: list[TaskWorker] = []
        self._task_success_callbacks = {}
        self._close_when_idle = False
        self.load_searches()

    def run_background(self, label, work, success, *, cancellable=False):
        if self.scrape_process is not None:
            raise RuntimeError("A scrape process already owns the application task slot")
        self.task_status.setText(label)
        self.progress_bar.setRange(0, 0)
        self._set_actions_enabled(False)
        self.cancel_task_button.setEnabled(False)

        thread = TaskWorker(self.task_coordinator, label, work)
        self._threads.append(thread)
        self._task_success_callbacks[thread] = success
        thread.progress.connect(self._progress_event)
        thread.completed.connect(self._task_completed)
        thread.start()

    def _set_actions_enabled(self, enabled):
        for button in self.findChildren(QPushButton):
            button.setEnabled(enabled)
        if enabled and hasattr(self, "search_definitions") and not self.search_definitions:
            self.start_selected_button.setEnabled(False)
            self.start_all_button.setEnabled(False)
        self.cancel_task_button.setEnabled(False)

    def _progress_event(self, event: ProgressEvent):
        self.task_status.setText(event.message or event.stage)
        if event.total is None:
            self.progress_bar.setRange(0, 0)
        else:
            maximum = max(1, event.total)
            self.progress_bar.setRange(0, maximum)
            self.progress_bar.setValue(min(event.current or 0, maximum))

    def _task_completed(self, thread, result: TaskResult):
        callback = self._task_success_callbacks.pop(thread)
        self._finish_task(thread)
        if result.state is TaskState.SUCCEEDED:
            callback(result.value)
        elif result.state is TaskState.CANCELLED:
            QMessageBox.information(self, "Task cancelled", "The task reached a safe cancellation point and stopped.")
        else:
            QMessageBox.critical(self, "Operation failed", f"{result.error_type or 'Error'}: {result.error_message or 'Unknown failure'}")
        self._maybe_close_when_idle()

    def closeEvent(self, event):
        if (self.scrape_process and self.scrape_process.process
                and self.scrape_process.process.state() != QProcess.ProcessState.NotRunning):
            answer = QMessageBox.question(
                self, "Scraping in progress",
                "Request cooperative cancellation and close after the child attempts browser cleanup? "
                "Cancellation may wait for a blocking Selenium operation.",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.Yes,
            )
            if answer == QMessageBox.StandardButton.Yes:
                self._close_when_scrape_done = True
                self.request_scrape_cancellation()
            event.ignore()
            return
        active = [thread for thread in self._threads if thread.isRunning()]
        if not active:
            event.accept()
            return
        answer = QMessageBox.question(
            self, "Operation in progress",
            "A database or file operation is still running. Wait for it to finish, then close the application?\n\n"
            "The operation will not be interrupted, and this window will remain open until it completes.",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.Yes,
        )
        if answer == QMessageBox.StandardButton.Yes:
            self._close_when_idle = True
            self.task_status.setText("Closing after the current operation finishes…")
        else:
            self._close_when_idle = False
        event.ignore()

    def _maybe_close_when_idle(self):
        if self._close_when_idle and not any(t.isRunning() for t in self._threads):
            self._close_when_idle = False
            QTimer.singleShot(0, self.close)

    def _finish_task(self, thread):
        thread.quit()
        thread.wait()
        if thread in self._threads:
            self._threads.remove(thread)
        self.progress_bar.setRange(0, 100)
        self.progress_bar.setValue(0)
        self.task_status.setText("Ready")
        self._set_actions_enabled(True)
        self.cancel_task_button.setEnabled(False)

    def load_searches(self):
        self.search_list.clear()
        try:
            self.search_definitions = SearchConfigService(self.project_root).load()
        except SearchConfigError as exc:
            self.search_definitions = ()
            self.search_config_status.setText(f"Search configuration error: {exc}")
            self.start_selected_button.setEnabled(False)
            self.start_all_button.setEnabled(False)
            return
        for search in self.search_definitions:
            item = QListWidgetItem(
                f"{search.name} — {search.country} (limit {search.result_limit or 'default'})\n{search.url}")
            item.setData(Qt.ItemDataRole.UserRole, search)
            item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            item.setCheckState(Qt.CheckState.Unchecked)
            self.search_list.addItem(item)
        self.search_config_status.setText(f"Loaded {len(self.search_definitions)} configured searches")

    def select_all_searches(self):
        for index in range(self.search_list.count()):
            self.search_list.item(index).setCheckState(Qt.CheckState.Checked)

    def start_selected_searches(self):
        selected = tuple(self.search_list.item(i).data(Qt.ItemDataRole.UserRole)
                         for i in range(self.search_list.count())
                         if self.search_list.item(i).checkState() == Qt.CheckState.Checked)
        self._start_scrape(selected)

    def start_all_searches(self):
        self._start_scrape(tuple(self.search_definitions))

    def _start_scrape(self, searches):
        if self.task_coordinator.is_active or self._threads:
            QMessageBox.warning(self, "Another task is active", "Wait for the current database task to finish first.")
            return
        if not searches:
            QMessageBox.warning(self, "No searches selected", "Select at least one configured search before starting.")
            return
        self.scrape_issues.clear()
        self.scrape_current.setText("Current search: —")
        self.scrape_stage.setText("Stage: initialisation")
        profile = Path(os.environ.get("LINKEDIN_PROFILE_DIR", self.project_root / "linkedin_profile")).expanduser()
        worker = ScrapeProcess(self.db_path, self.project_root, profile)
        self.scrape_process = worker
        worker.message.connect(self._scrape_message)
        worker.diagnostic.connect(self._scrape_diagnostic)
        worker.completed.connect(self._scrape_completed)
        try:
            self._scrape_task_id = self.task_coordinator.reserve_external("LinkedIn scraping")
            run_id = worker.start(tuple(searches))
        except Exception as exc:
            if self._scrape_task_id:
                self.task_coordinator.finish_external(self._scrape_task_id, TaskState.FAILED,
                                                      error_type=type(exc).__name__, error_message=str(exc))
                self._scrape_task_id = None
            self.scrape_process = None
            QMessageBox.critical(self, "Could not start scraping", f"{type(exc).__name__}: {exc}")
            return
        self.task_status.setText(f"Scraping run {run_id[:8]}…")
        self.progress_bar.setRange(0, 0)
        self._set_actions_enabled(False)
        self.cancel_task_button.setEnabled(True)
        self.select_all_button.setEnabled(False)
        self.start_selected_button.setEnabled(False)
        self.start_all_button.setEnabled(False)
        self.search_list.setEnabled(False)

    def request_scrape_cancellation(self):
        if self.scrape_process and self.scrape_process.request_cancel():
            if self._scrape_task_id:
                self.task_coordinator.request_cancellation(self._scrape_task_id)
            self.task_status.setText(
                "Cancellation requested; waiting for a safe checkpoint and browser cleanup. "
                "Selenium may be in a blocking operation.")
            self.cancel_task_button.setEnabled(False)

    def _scrape_message(self, message):
        kind = message["type"]
        if kind == "progress":
            stage = message["stage"]
            self.scrape_stage.setText(f"Stage: {stage.replace('_', ' ')} — {message.get('message') or ''}")
            if message.get("search_name"):
                self.scrape_current.setText(f"Current search: {message['search_name']}")
            if message.get("jobs_discovered") is not None:
                self.scrape_counts.setText(
                    f"Extracted {message['jobs_discovered']} · New {message.get('new_jobs', 0)} · "
                    f"Updated {message.get('updated_jobs', 0)} · Unchanged {message.get('unchanged_jobs', 0)} · "
                    f"Repeated {message.get('repeated_observations', 0)}")
            current, total = message.get("current"), message.get("total")
            if total is None:
                self.progress_bar.setRange(0, 0)
            else:
                self.progress_bar.setRange(0, max(1, total))
                self.progress_bar.setValue(current or 0)
            if self._scrape_task_id:
                self.task_coordinator.report_external_progress(
                    self._scrape_task_id,
                    ProgressEvent(stage, current, total, message.get("message")))
        elif kind == "status":
            if message["status"] == "login_required":
                self.task_status.setText("LinkedIn login required — complete sign-in in the visible Chrome window.")
            else:
                self.task_status.setText(message.get("message") or message["status"].replace("_", " ").capitalize())
        elif kind == "issue":
            issue = message["issue"]
            self.scrape_issues.append(f"{issue['severity'].upper()} [{issue['category']}] {issue['message']}")

    def _scrape_diagnostic(self, message):
        self.scrape_issues.append(f"DIAGNOSTIC {message}")

    def _scrape_completed(self, outcome):
        if self._scrape_task_id:
            task_state = {"succeeded": TaskState.SUCCEEDED, "cancelled": TaskState.CANCELLED}.get(
                outcome.get("status"), TaskState.FAILED)
            self.task_coordinator.finish_external(
                self._scrape_task_id, task_state, value=outcome,
                error_type="ScrapeProcessError" if task_state is TaskState.FAILED else None,
                error_message=outcome.get("error_message") if task_state is TaskState.FAILED else None)
            self._scrape_task_id = None
        self.scrape_process = None
        self.progress_bar.setRange(0, 100)
        self.progress_bar.setValue(100 if outcome.get("status") == "succeeded" else 0)
        for control in (self.select_all_button, self.start_selected_button, self.start_all_button):
            control.setEnabled(bool(self.search_definitions))
        self.search_list.setEnabled(True)
        self.cancel_task_button.setEnabled(False)
        self._set_actions_enabled(True)
        status = outcome.get("status", "failed")
        summary = outcome.get("summary")
        if summary:
            self.scrape_counts.setText(
                f"Extracted {summary.jobs_discovered} · New {summary.new_jobs} · Updated {summary.updated_jobs} · "
                f"Unchanged {summary.unchanged_jobs} · Repeated {summary.repeated_observations}")
            text = (f"Status: {status}\nSearches: {summary.searches_completed} completed, "
                    f"{summary.searches_failed} failed of {summary.searches_selected} selected\n"
                    f"Extracted: {summary.jobs_discovered}; canonical: {summary.new_jobs} new, "
                    f"{summary.updated_jobs} updated, {summary.unchanged_jobs} unchanged; "
                    f"{summary.repeated_observations} repeated observations; "
                    f"{outcome.get('unresolved_identities', 0)} unresolved identities\n"
                    f"Warnings: {summary.warnings}; extraction failures: {summary.extraction_failures}\n"
                    f"Cancellation requested/completed: {summary.cancellation_requested}/{summary.cancellation_completed}\n"
                    f"Browser cleanup: {summary.browser_cleanup.value}")
        else:
            text = f"Status: {status}\n{outcome.get('error_message') or 'The scrape run did not produce a summary.'}"
        if outcome.get("error_message"):
            text += f"\nError: {outcome['error_message']}"
        self.task_status.setText(f"Scraping {status}")
        self.refresh_jobs()
        if status == "succeeded":
            QMessageBox.information(self, "Scraping complete", text)
        elif status == "cancelled":
            QMessageBox.warning(self, "Scraping cancelled", text)
        else:
            QMessageBox.critical(self, "Scraping failed", text)
        if self._close_when_scrape_done:
            self._close_when_scrape_done = False
            QTimer.singleShot(0, self.close)

    def show_readiness(self):
        lines = [f"{c.state}: {c.name} — {c.detail}" for c in readiness()]
        self.readiness_view.setPlainText("\n".join(lines))

    def refresh_jobs(self):
        records = list_jobs(self.db_path)
        self.table.setSortingEnabled(False)
        self.table.setRowCount(len(records))
        keys = ("title", "company", "location", "last_seen", "linkedin_id", "url")
        for i, row in enumerate(records):
            for j, key in enumerate(keys):
                cell = QTableWidgetItem(str(row.get(key) or ""))
                if key == "id":
                    cell.setData(Qt.ItemDataRole.UserRole, row.get("id"))
                self.table.setItem(i, j, cell)
        self.table.setSortingEnabled(True)

    def import_databases(self):
        paths = []
        for caption in ("Select legacy all_jobs.db (Cancel to skip)", "Select legacy jobs.db (Cancel to finish)"):
            name, _ = QFileDialog.getOpenFileName(self, caption, str(Path.home()), "SQLite databases (*.db *.sqlite *.sqlite3)")
            if name:
                paths.append(Path(name))
        if not paths:
            return
        self.run_background("Inspecting legacy databases…", lambda _context: compare_import(paths, self.db_path),
                            lambda report: self._review_import(paths, report))

    def _review_import(self, paths, report):
        if report["invalid"]:
            QMessageBox.warning(self, "Import validation", json.dumps(report, indent=2, ensure_ascii=False))
            return
        resolutions = {}
        source_choices = {}
        for conflict in report["conflicts"]:
            choice = QDialog(self)
            choice.setWindowTitle("Resolve import conflict")
            v = QVBoxLayout(choice)
            from PySide6.QtWidgets import QComboBox, QDialogButtonBox
            v.addWidget(QLabel(f"{conflict['field']} conflict for {conflict['identity']}"))
            combo = QComboBox()
            if conflict["identity"].startswith("source-change:"):
                combo.addItems(["Keep canonical values", "Replace from source"])
            else:
                combo.addItems(conflict["values"])
            v.addWidget(combo)
            box = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
            box.accepted.connect(choice.accept); box.rejected.connect(choice.reject)
            v.addWidget(box)
            if choice.exec() != QDialog.DialogCode.Accepted:
                return
            if conflict["identity"].startswith("source-change:"):
                source_choices[conflict["identity"].removeprefix("source-change:")] = "keep" if combo.currentIndex() == 0 else "replace"
            else:
                resolutions[conflict["identity"] + ":" + conflict["field"]] = combo.currentText()
        summary = (f"Dry run found {sum(s['count'] for s in report['sources'])} source rows, "
                   f"{len(report['groups'])} duplicate groups, {len(report['conflicts'])} field conflicts, "
                   f"and {len(report['warnings'])} possible duplicate warnings.\n\n"
                   "Original databases are opened read-only. Import builds a separate staging database; the active database changes only after validation and your final acceptance.")
        review = QMessageBox(self)
        review.setWindowTitle("Review dry-run import")
        review.setText(summary + "\n\nProceed?")
        review.setDetailedText(json.dumps(report, indent=2, ensure_ascii=False))
        review.setStandardButtons(QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No)
        if review.exec() != QMessageBox.StandardButton.Yes:
            return
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        staging = self.db_path.with_name(f"jobtool-staging-{stamp}.sqlite3")
        def stage_work(context: TaskContext):
            backup_dir = default_data_dir() / "backups" / f"legacy-sources-{stamp}"
            for index, source in enumerate(paths):
                backup_database(source, backup_dir / source.name)
                context.report_progress("Backing up sources", index + 1, len(paths), f"Backed up source {source.name}")
            progress = lambda current, total, message: context.report_progress("Import", current, total, message)
            return stage_import(paths, self.db_path, staging, resolutions, source_choices, progress)
        self.run_background("Building and validating staging database…",
            stage_work,
            lambda result: self._accept_staging(staging, result))

    def _accept_staging(self, staging, result):
        c = result["comparison"]
        summary = (f"Staging validation passed.\n\nActive jobs: {c['active_jobs']}\nStaged jobs: {c['staged_jobs']}\n"
                   f"Imported source records: {result.get('imported', 0)}\nIdentifier collisions preserved for review: {len(result.get('identifier_collisions', []))}\n"
                   "Foreign-key and SQLite integrity checks passed.\n\nActivate this database?")
        acceptance = QMessageBox(self)
        acceptance.setWindowTitle("Accept migration")
        acceptance.setText(summary)
        acceptance.setDetailedText(json.dumps(result, indent=2, ensure_ascii=False))
        acceptance.setStandardButtons(QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No)
        if acceptance.exec() != QMessageBox.StandardButton.Yes:
            QMessageBox.information(self, "Staging retained", f"No activation occurred. Candidate database remains at:\n{staging}")
            return
        backup_dir = default_data_dir() / "backups"
        self.run_background("Activating validated database…",
            lambda _context: activate_staging(staging, self.db_path, backup_dir),
            lambda prior: self._activation_done(staging, prior))

    def _activation_done(self, staging, prior):
        staging.unlink(missing_ok=True)
        self.refresh_jobs()
        QMessageBox.information(self, "Migration activated", f"The validated database is active.\nPrevious active database backup: {prior or 'none'}")

    def backup(self):
        default = default_data_dir() / "backups" / f"jobtool-{datetime.now():%Y%m%d-%H%M%S}.sqlite3"
        name, _ = QFileDialog.getSaveFileName(self, "Save database backup", str(default), "SQLite database (*.sqlite3)")
        if not name:
            return
        self.run_background("Creating and validating backup…", lambda _context: (backup_database(self.db_path, Path(name)), Path(name))[1],
                            lambda result: QMessageBox.information(self, "Backup complete", f"Integrity-checked backup saved:\n{result}\n\nExternal document files are not included."))

    def restore(self):
        name, _ = QFileDialog.getOpenFileName(self, "Select database backup", str(default_data_dir() / "backups"), "SQLite database (*.sqlite3 *.db)")
        if not name:
            return
        if QMessageBox.question(self, "Confirm restore", "Restore replaces the active database after validation. The current database will first be saved alongside it. Continue?") != QMessageBox.StandardButton.Yes:
            return
        self.run_background("Validating and restoring backup…", lambda _context: restore_database(Path(name), self.db_path),
                            lambda prior: self._restore_done(prior))

    def _restore_done(self, prior):
        self.refresh_jobs()
        QMessageBox.information(self, "Restore complete", f"Backup restored.\nPrevious active database: {prior or 'none'}")


def run() -> int:
    app = QApplication([])
    app.setApplicationName("LinkedIn Job Tool")
    window = MainWindow()
    window.show()
    return app.exec()
