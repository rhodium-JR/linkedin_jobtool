"""Minimal Phase 1 PySide6 shell: readiness, job list, import and DB safety."""
from __future__ import annotations

import json
import sqlite3
from datetime import datetime
from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (QApplication, QDialog, QFileDialog, QHBoxLayout,
    QLabel, QMainWindow, QMessageBox, QPushButton, QTableWidget,
    QTableWidgetItem, QTextEdit, QVBoxLayout, QWidget)

from .data import (backup_database, default_data_dir, import_sources, initialize,
                   inspect_sources, list_jobs, restore_database)
from .readiness import readiness


class MainWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle("LinkedIn Job Tool")
        self.resize(1040, 700)
        self.db_path = default_data_dir() / "jobtool.sqlite3"
        initialize(self.db_path)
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
        buttons = QHBoxLayout()
        for label, fn in (("Import legacy databases…", self.import_databases),
                          ("Back up…", self.backup), ("Restore…", self.restore),
                          ("Refresh jobs", self.refresh_jobs)):
            button = QPushButton(label)
            button.clicked.connect(fn)
            buttons.addWidget(button)
        layout.addLayout(buttons)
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
        report = inspect_sources(paths)
        if report["invalid"]:
            QMessageBox.warning(self, "Import validation", json.dumps(report, indent=2, ensure_ascii=False))
            return
        resolutions = {}
        for conflict in report["conflicts"]:
            choice = QDialog(self)
            choice.setWindowTitle("Resolve import conflict")
            v = QVBoxLayout(choice)
            v.addWidget(QLabel(f"{conflict['field']} conflict for {conflict['identity']}"))
            from PySide6.QtWidgets import QComboBox, QDialogButtonBox
            combo = QComboBox()
            combo.addItems(conflict["values"])
            v.addWidget(combo)
            box = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
            box.accepted.connect(choice.accept); box.rejected.connect(choice.reject)
            v.addWidget(box)
            if choice.exec() != QDialog.DialogCode.Accepted:
                return
            resolutions[conflict["identity"] + ":" + conflict["field"]] = combo.currentText()
        summary = (f"Dry run found {sum(s['count'] for s in report['sources'])} source rows, "
                   f"{len(report['groups'])} duplicate groups, {len(report['conflicts'])} field conflicts, "
                   f"and {len(report['warnings'])} possible duplicate warnings.\n\n"
                   "Original databases are opened read-only and will remain untouched. Import will create a new canonical database.")
        if QMessageBox.question(self, "Review dry-run import", summary + "\n\nProceed?") != QMessageBox.StandardButton.Yes:
            return
        try:
            stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
            backup_dir = default_data_dir() / "backups" / f"pre-import-{stamp}"
            for source in paths:
                backup_database(source, backup_dir / source.name)
            result = import_sources(paths, self.db_path, resolutions)
            QMessageBox.information(self, "Import complete", f"Imported source rows: {result.get('imported', 0)}\nCanonical jobs: {result.get('jobs', 0)}\nSafety copies: {backup_dir}\n\nOriginal databases remain untouched.")
            self.refresh_jobs()
        except Exception as exc:
            QMessageBox.critical(self, "Import failed", str(exc))

    def backup(self):
        default = default_data_dir() / "backups" / f"jobtool-{datetime.now():%Y%m%d-%H%M%S}.sqlite3"
        name, _ = QFileDialog.getSaveFileName(self, "Save database backup", str(default), "SQLite database (*.sqlite3)")
        if not name:
            return
        try:
            backup_database(self.db_path, Path(name))
            QMessageBox.information(self, "Backup complete", f"Integrity-checked backup saved:\n{name}\n\nExternal document files are not included.")
        except Exception as exc:
            QMessageBox.critical(self, "Backup failed", str(exc))

    def restore(self):
        name, _ = QFileDialog.getOpenFileName(self, "Select database backup", str(default_data_dir() / "backups"), "SQLite database (*.sqlite3 *.db)")
        if not name:
            return
        if QMessageBox.question(self, "Confirm restore", "Restore replaces the active database after validation. The current database will first be saved alongside it. Continue?") != QMessageBox.StandardButton.Yes:
            return
        try:
            prior = restore_database(Path(name), self.db_path)
            QMessageBox.information(self, "Restore complete", f"Backup restored.\nPrevious active database: {prior or 'none'}")
            self.refresh_jobs()
        except Exception as exc:
            QMessageBox.critical(self, "Restore failed", str(exc))


def run() -> int:
    app = QApplication([])
    app.setApplicationName("LinkedIn Job Tool")
    window = MainWindow()
    window.show()
    return app.exec()
