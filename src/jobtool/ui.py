"""Minimal Phase 1 PySide6 shell: readiness, job list, import and DB safety."""
from __future__ import annotations

import json
import sqlite3
import time
from datetime import datetime
from pathlib import Path

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import (QApplication, QDialog, QFileDialog, QHBoxLayout,
    QLabel, QMainWindow, QMessageBox, QPushButton, QTableWidget,
    QTableWidgetItem, QTextEdit, QVBoxLayout, QWidget, QProgressBar)

from .data import (activate_staging, backup_database, compare_import,
                   default_data_dir, initialize, inspect_sources, list_jobs,
                   restore_database, stage_import)
from .readiness import readiness
from .qt_tasks import TaskWorker
from .services.contracts import ProgressEvent, TaskContext
from .services.jsonl_protocol import validate_jsonl_message
from .services.tasks import TaskCoordinator, TaskResult, TaskState


class MainWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle("LinkedIn Job Tool")
        self.resize(1040, 700)
        self.db_path = default_data_dir() / "jobtool.sqlite3"
        initialize(self.db_path)
        self.task_coordinator = TaskCoordinator()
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
        demo_row = QHBoxLayout()
        demo_row.addWidget(QLabel("Developer task demo"))
        for label, fn in (("Success", self.demo_success), ("Failure", self.demo_failure),
                          ("Cancellable", self.demo_cancellable)):
            button = QPushButton(label)
            button.clicked.connect(fn)
            demo_row.addWidget(button)
        self.cancel_task_button = QPushButton("Request demo cancellation")
        self.cancel_task_button.setEnabled(False)
        self.cancel_task_button.clicked.connect(self.request_demo_cancellation)
        demo_row.addWidget(self.cancel_task_button)
        layout.addLayout(demo_row)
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

    def run_background(self, label, work, success, *, cancellable=False):
        self.task_status.setText(label)
        self.progress_bar.setRange(0, 0)
        self._set_actions_enabled(False)
        self.cancel_task_button.setEnabled(cancellable)

        thread = TaskWorker(self.task_coordinator, label, work)
        self._threads.append(thread)
        self._task_success_callbacks[thread] = success
        thread.progress.connect(self._progress_event)
        thread.completed.connect(self._task_completed)
        thread.start()

    def _set_actions_enabled(self, enabled):
        for button in self.findChildren(QPushButton):
            button.setEnabled(enabled)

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

    def request_demo_cancellation(self):
        snapshot = self.task_coordinator.current
        if snapshot and self.task_coordinator.request_cancellation(snapshot.task_id):
            self.task_status.setText("Cancellation requested; waiting for the next safe checkpoint…")
            self.cancel_task_button.setEnabled(False)

    def demo_success(self):
        def work(context: TaskContext):
            for stage in ("Preparing", "Working"):
                for current in range(1, 4):
                    context.raise_if_cancelled()
                    context.report_progress(stage, current, 3, f"{stage}: {current}/3")
                    time.sleep(0.08)
            context.report_progress("Finishing", message="Final step (total unknown)")
            return {"demo": True, "outcome": "success"}
        self.run_background("Developer demo task", work,
                            lambda result: QMessageBox.information(self, "Demo complete", str(result)))

    def demo_failure(self):
        def work(context: TaskContext):
            context.report_progress("Failure demo", 1, 2, "Running controlled failure demo")
            time.sleep(0.08)
            raise RuntimeError("Controlled developer demo failure")
        self.run_background("Developer demo failure", work, lambda _result: None)

    def demo_cancellable(self):
        def work(context: TaskContext):
            for current in range(1, 50):
                context.raise_if_cancelled()
                context.report_progress("Cancellable demo", current, None, f"Cancellable demo checkpoint {current}")
                time.sleep(0.08)
            return {"demo": True, "outcome": "completed without cancellation"}
        self.run_background("Cancellable developer demo", work,
                            lambda result: QMessageBox.information(self, "Demo complete", str(result)),
                            cancellable=True)

    def protocol_demo_message(self, line: str) -> dict:
        """Validate one mock JSONL line; child-process I/O is not wired yet."""
        return validate_jsonl_message(line)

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
