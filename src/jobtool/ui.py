"""Desktop workspace with canonical DB tools and Find Jobs scraping UI."""
from __future__ import annotations

import json
import sqlite3
import sys
from datetime import datetime
from dataclasses import replace
from pathlib import Path

from PySide6.QtCore import Qt, QTimer, QProcess, QSignalBlocker, QUrl
from PySide6.QtGui import QDesktopServices, QColor, QIcon, QPainter, QPixmap
from PySide6.QtWidgets import (QApplication, QDialog, QFileDialog, QHBoxLayout,
    QLabel, QMainWindow, QMessageBox, QPushButton, QTableWidget,
    QTableWidgetItem, QTextEdit, QVBoxLayout, QWidget, QProgressBar,
    QListWidget, QListWidgetItem, QGroupBox, QTabWidget, QMenu, QInputDialog, QLineEdit)

from .runtime_paths import (APP_NAME, VERSION, build_identifier, default_workspace, programme_root, scrape_command)
from .data import (SCHEMA_VERSION, activate_staging, backup_database, compare_import, database_schema_version,
                   default_data_dir, initialize, inspect_sources,
                   restore_database, stage_import)
from .readiness import readiness, aggregate, VerificationStore, METADATA_NAME, scraping_identity
from .qt_tasks import TaskWorker, ReviewQueue, QueuedReview, QueuedExecution, QueuePlanChanged
from .qt_help import information_button
from .qt_scrape import ScrapeProcess
from .qt_screening import FilteringPanel, ScreeningPhase
from .qt_job_database import JobDatabasePanel
from .qt_matching import MatchingPanel, MatchingPhase
from .qt_applications import ApplicationsPanel
from .qt_dashboard import DashboardPanel
from .qt_analytics import AnalyticsPanel
from .qt_settings import SettingsDialog
from .qt_preferences import InterfacePreferences
from .services.application_workspace import ApplicationWorkspace
from .services.applications import ApplicationService
from .services.ai_screening_provider import OpenAIScreeningProvider
from .services.ai_matching_provider import OpenAIMatchingProvider
from .services.matching_workspace import DesktopWorkspaceData, read_desktop_workspace
from .services.screening import ScreeningService
from .services.screening_workspace import read_workspace
from .services.contracts import ProgressEvent, TaskContext
from .services.search_config import SearchConfigError, SearchConfigService
from .services.tasks import TaskCoordinator, TaskResult, TaskState
from .services import workspace_maintenance, backup_schedule
from profile_config import resolve_linkedin_profile_dir


_REAL_SCRAPE_PROCESS = ScrapeProcess


class MainWindow(QMainWindow):
    def show_about(self):
        box = QMessageBox(self)
        box.setWindowTitle("About " + APP_NAME)
        box.setText(f"{APP_NAME} v{VERSION}\nBuild: {build_identifier()}\nMIT licence")
        box.setInformativeText("Independent local tool; not affiliated with LinkedIn or OpenAI. Uses Python, Qt/PySide6, SQLite, Selenium and OpenAI's client. See the distributed licence notices.\nRepository: https://github.com/rhodium-JR/linkedin_jobtool")
        repository = box.addButton("Open repository", QMessageBox.ButtonRole.ActionRole)
        repository.clicked.connect(lambda: QDesktopServices.openUrl(QUrl("https://github.com/rhodium-JR/linkedin_jobtool")))
        box.setStandardButtons(QMessageBox.StandardButton.Ok)
        box.exec()

    def __init__(self, *, project_root=None, database_path=None, ai_provider_factory=OpenAIScreeningProvider,
                 matching_provider_factory=OpenAIMatchingProvider, application_workspace_factory=None,
                 application_provider_factory=None, application_output_root=None):
        super().__init__()
        self.setWindowTitle(APP_NAME)
        self.setWindowIcon(QIcon(str(programme_root() / "resources/jobtool.ico")))
        self.resize(1040, 700)
        self.project_root = Path(project_root) if project_root is not None else default_workspace()
        self.application_output_root = Path(application_output_root) if application_output_root is not None else self.project_root / 'Applications'
        self.maintenance_blocked = workspace_maintenance.pending(self.project_root).exists()
        self.db_path = Path(database_path) if database_path is not None else default_data_dir() / "jobtool.sqlite3"
        startup_error = None
        startup_existing = False
        startup_upgrade = False
        try:
            if self.maintenance_blocked:
                startup_error='Interrupted maintenance: open Settings > Backup & storage to recover.'
            else:
                if database_path is None:self.db_path=workspace_maintenance.active_database(self.project_root,self.db_path)
                version = database_schema_version(self.db_path)
                startup_existing = version is not None
                startup_upgrade = version is not None and version < SCHEMA_VERSION
                if not startup_existing:
                    initialize(self.db_path)
        except (sqlite3.Error, OSError, ValueError) as exc:
            startup_error = f"Canonical database unavailable ({type(exc).__name__})"
            if workspace_maintenance.pointer(self.project_root).exists():self.maintenance_blocked=True
        self.task_coordinator = TaskCoordinator()
        self.verification = VerificationStore(self.db_path.with_name(self.db_path.name+'.readiness.json') if workspace_maintenance.pointer(self.project_root).exists() else self.db_path.parent / METADATA_NAME)
        self._readiness_dirty = True
        self._readiness_requested = False
        self._force_workspace_refresh = False
        self._readiness_checks = ()
        self._scrape_verification = None
        self._scrape_configuration_failure = False
        self.ai_provider_factory = ai_provider_factory
        self.matching_provider_factory = matching_provider_factory
        self.application_workspace_factory = application_workspace_factory or (
            lambda db, root: ApplicationWorkspace(db, root, output_root=application_output_root,
                                                  provider_factory=application_provider_factory, verification=self.verification))
        self.scrape_process: ScrapeProcess | None = None
        self._scrape_task_id: str | None = None
        self._close_when_scrape_done = False
        self._threads: list[TaskWorker] = []
        self._processing_thread = None
        self._interactive_thread = None
        self._deferred_completion = None
        self.review_queue = ReviewQueue()
        self._queue_exit_confirmation=False
        self._task_success_callbacks = {}
        self._close_when_idle = False
        self._background_cancelled = False
        self._workspace_dirty = True
        self._matching_dirty = True
        self.database_generation = 0
        self._pending_matching_selection = None
        self._pending_detail = None
        self._pending_inactivity = None
        self._detail_dirty = False
        self._db_available = startup_error is None and not startup_existing
        root = QWidget()
        layout = QVBoxLayout(root)
        self.setCentralWidget(root)
        heading = QLabel(APP_NAME)
        heading.setObjectName("heading")
        heading_row = QHBoxLayout()
        heading_row.addWidget(heading, 1)
        self.settings_dialog = None
        self.settings_button = QPushButton("⚙")
        self.settings_button.setToolTip("Settings and Prompt Manager")
        self.settings_button.setAccessibleName("Settings")
        self.settings_button.clicked.connect(lambda: self.open_settings())
        heading_row.addWidget(self.settings_button)
        self.about_button = QPushButton("About")
        self.about_button.clicked.connect(self.show_about)
        heading_row.addWidget(self.about_button)
        self.readiness_button = QPushButton("Checking setup")
        self.readiness_button.setToolTip("Open detailed workspace readiness")
        self.readiness_button.clicked.connect(self.show_readiness)
        heading_row.addWidget(self.readiness_button)
        layout.addLayout(heading_row)
        self.readiness_dialog = QDialog(self)
        self.readiness_dialog.setWindowTitle("Workspace readiness")
        self.readiness_dialog.resize(490, 330)
        details = QVBoxLayout(self.readiness_dialog)
        self.readiness_view = QTextEdit()
        self.readiness_view.setReadOnly(True)
        self.readiness_view.setPlainText("Checking the local configuration.")
        details.addWidget(self.readiness_view, 1)
        refresh = QPushButton("Refresh local checks")
        refresh.clicked.connect(self.request_readiness)
        details.addWidget(refresh)
        self.readiness_settings = QPushButton("Open relevant Settings")
        menu = QMenu(self.readiness_settings)
        for category in ("General", "Scraping", "Filtering", "Matching", "Applications", "AI configuration"):
            menu.addAction(category, lambda _=False,c=category: self.open_settings(c))
        self.readiness_settings.setMenu(menu)
        details.addWidget(self.readiness_settings)
        self._render_readiness(())
        self.task_status = QLabel(startup_error or "Ready")
        self.task_status.setWordWrap(True)
        self.progress_bar = QProgressBar()
        self.progress_bar.setRange(0, 100)
        self.progress_bar.setValue(0)
        layout.addWidget(self.task_status)
        progress_row = QHBoxLayout()
        progress_row.addWidget(self.progress_bar, 1)
        self.cancel_background_button = QPushButton("Cancel operation")
        self.cancel_background_button.clicked.connect(self.request_background_cancellation)
        self.cancel_background_button.hide()
        progress_row.addWidget(self.cancel_background_button)
        self.tasks_button=QPushButton("Tasks")
        self.tasks_menu=QMenu(self.tasks_button)
        self.tasks_button.setMenu(self.tasks_menu)
        self.tasks_menu.aboutToShow.connect(self.populate_tasks_menu)
        progress_row.addWidget(self.tasks_button)
        layout.addLayout(progress_row)
        self.database_button = QPushButton("Database")
        self.database_menu = QMenu(self.database_button)
        self.database_menu.addAction("Refresh database", lambda: self.refresh_jobs(force=True))
        self.database_menu.addAction("Open database location", self.open_database_location)
        self.database_menu.addSeparator()
        self.database_menu.addAction("Import legacy databases", self.import_databases)
        self.database_menu.addAction("Create backup", self.backup)
        self.database_menu.addAction("Restore backup", self.restore)
        self.database_menu.addAction("Backup & storage", lambda:self.open_settings('Backup & storage'))
        self.database_button.setMenu(self.database_menu)
        heading_row.insertWidget(1, self.database_button)
        self.cancel_task_button = QPushButton("Cancel scrape")
        self.cancel_task_button.setEnabled(False)
        self.cancel_task_button.clicked.connect(self.request_scrape_cancellation)
        progress_row.addWidget(self.cancel_task_button)
        self.workspace_tabs = QTabWidget()
        self.dashboard_panel = DashboardPanel(self)
        self.workspace_tabs.addTab(self.dashboard_panel, "Dashboard")
        self.find_tabs = QTabWidget()
        self.find_tabs.tabBar().setStyleSheet("QTabBar::tab { padding: 4px 12px; }")
        self.workspace_tabs.addTab(self.find_tabs, "Find jobs")
        layout.addWidget(self.workspace_tabs, 1)
        scrape_box = QGroupBox("LinkedIn scraping")
        scrape_layout = QVBoxLayout(scrape_box)
        self.search_config_status = QLabel("Loading configured searches…")
        scrape_layout.addWidget(self.search_config_status)
        self.search_settings_button=QPushButton("Manage searches")
        self.search_settings_button.clicked.connect(lambda:self.open_settings("Scraping","searches"))
        self.import_url_button = QPushButton("Import job from URL")
        self.import_url_button.setToolTip("Preview one public LinkedIn vacancy, or enter its details manually. No AI requests.")
        self.import_url_button.clicked.connect(self.import_job_url)
        search_actions = QHBoxLayout()
        search_actions.addWidget(self.search_settings_button)
        search_actions.addWidget(self.import_url_button)
        search_actions.addWidget(information_button(self,"Find jobs","Select saved LinkedIn searches, or import a single vacancy. Scraping uses your saved Chrome profile, not AI. New jobs and observations are recorded separately. Scraping can be queued behind other work."))
        scrape_layout.addLayout(search_actions)
        profile_note = QLabel("Close other Chrome sessions using the saved LinkedIn profile before scraping.")
        profile_note.setWordWrap(True)
        scrape_layout.addWidget(profile_note)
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
                       self.start_all_button):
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
        scrape_layout.addStretch()
        self.find_tabs.addTab(scrape_box, "Scraping")
        self.filtering_panel = FilteringPanel(self)
        self.find_tabs.addTab(self.filtering_panel, "Filtering")
        self.jobs_panel = JobDatabasePanel(self.db_path.with_name(self.db_path.name + ".columns.ini"))
        self.workspace_tabs.addTab(self.jobs_panel, "Job Database")
        self.matching_panel = MatchingPanel(self)
        self.find_tabs.addTab(self.matching_panel, "Matching")
        self.applications_panel = ApplicationsPanel(self)
        self.workspace_tabs.addTab(self.applications_panel, "Applications")
        self.analytics_panel = AnalyticsPanel(self)
        self.workspace_tabs.addTab(self.analytics_panel, "Analytics")
        self.interface_preferences=InterfacePreferences(self)
        self.interface_preferences.restore()
        self.jobs_panel.prepare_application.connect(self.open_application_for_job)
        self.matching_panel.prepare_application.connect(self.open_application_for_job)
        self.table = self.jobs_panel.table
        self.jobs_panel.filter_selected.connect(self.open_filter_selection)
        self.jobs_panel.match_selected.connect(self.open_matching_selection)
        self.jobs_panel.request_detail.connect(self.open_job_detail)
        self.filtering_panel.open_job.connect(self.open_job_from_issue)
        self.matching_panel.open_job.connect(self.open_job_from_issue)
        self.matching_panel.open_filtering.connect(self.open_matching_prerequisites)
        self.workspace_tabs.currentChanged.connect(self.maybe_refresh_workspace)
        self.find_tabs.currentChanged.connect(self.maybe_refresh_workspace)
        self.setStyleSheet("""
            QWidget { background:#171a21; color:#e7eaf0; font-size:10pt; }
            QMainWindow { background:#11141a; }
            QLabel#heading { font-size:18pt; font-weight:600; padding:4px; }
            QLabel#section { font-weight:600; color:#d5e6f4; }
            QTextEdit, QPlainTextEdit, QTableWidget, QListWidget, QLineEdit, QComboBox, QSpinBox { background:#202530; border:1px solid #343b49; border-radius:4px; }
            QTableWidget { alternate-background-color:#252c38; selection-background-color:#355a79; selection-color:#eff4fa; gridline-color:#343b49; }
            QTableWidget::item:selected { background:#355a79; color:#eff4fa; }
            QPushButton { background:#2b3443; border:1px solid #465267; border-radius:5px; padding:6px 9px; }
            QPushButton:hover { background:#39475c; }
            QPushButton:checked { background:#39475c; }
            QPushButton:disabled { color:#7f8999; background:#242832; border-color:#303641; }
            QTabBar::tab { background:#252c38; color:#b9c3d2; padding:7px 16px; }
            QTabBar::tab:selected { background:#33445a; color:#f0f5ff; border-bottom:2px solid #64a7d8; }
            QProgressBar { background:#202530; border:1px solid #343b49; border-radius:4px; text-align:center; }
            QProgressBar::chunk { background:#376c94; }
            QScrollBar:vertical { background:#202530; width:12px; margin:0; }
            QScrollBar:horizontal { background:#202530; height:12px; margin:0; }
            QScrollBar::handle { background:#465267; border-radius:4px; min-height:18px; min-width:18px; }
            QScrollBar::add-line, QScrollBar::sub-line { width:0; height:0; }
            QScrollBar::add-page, QScrollBar::sub-page { background:#202530; }
            QHeaderView::section { background:#252c38; padding:6px; border:0; }
        """)
        if not self.maintenance_blocked:self.load_searches()
        self.update_actions()
        self.backup_timer=QTimer(self);self.backup_timer.setInterval(60_000);self.backup_timer.timeout.connect(self.check_automatic_backup);self.backup_timer.start()
        QTimer.singleShot(2000,self.check_automatic_backup)
        if startup_existing:
            self.run_background("Backing up and upgrading canonical database…" if startup_upgrade else "Validating canonical database…",
                                lambda _context: initialize(self.db_path), None,
                                result_callback=lambda result: self._startup_database_done(result, upgrade=startup_upgrade))

    def _startup_database_done(self, result, *, upgrade):
        self._db_available = result.state is TaskState.SUCCEEDED
        if self._db_available:
            self.invalidate_workspace()
            self.task_status.setText("Database upgrade complete" if upgrade else "Ready")
        else:
            action = "upgrade" if upgrade else "validation"
            self.task_status.setText(f"Database {action} failed ({result.error_type or 'error'}). Original database retained; restore or restart to retry.")
        self.mark_readiness_dirty()
        self.update_actions()

    @property
    def busy(self):
        return bool(self._threads or self._interactive_thread or self.scrape_process is not None or self.task_coordinator.is_active
                    or (hasattr(self, "filtering_panel") and self.filtering_panel.phase is not ScreeningPhase.IDLE)
                    or (hasattr(self, "matching_panel") and self.matching_panel.phase is not MatchingPhase.IDLE)
                    or (hasattr(self, "applications_panel") and self.applications_panel.phase != "idle"))

    @property
    def processing_active(self):
        return self._processing_thread is not None or self.scrape_process is not None

    @property
    def interaction_available(self):
        """Only explicitly safe operations may use the independent short-task lane."""
        return (not self.closing_after_task and not self.maintenance_blocked and
                (not self.busy or (self.processing_active and self._interactive_thread is None
                                   and self.applications_panel.phase == 'idle'
                                   and self.filtering_panel.phase not in {ScreeningPhase.PREFLIGHT,ScreeningPhase.CONFIRMING}
                                   and self.matching_panel.phase not in {MatchingPhase.PREFLIGHT,MatchingPhase.CONFIRMING})))

    @property
    def confirmation_active(self):
        return (self.applications_panel.phase=="confirming" or
                self.filtering_panel.phase is ScreeningPhase.CONFIRMING or
                self.matching_panel.phase is MatchingPhase.CONFIRMING)

    @property
    def closing_after_task(self):
        return self._close_when_idle or self._close_when_scrape_done

    @property
    def cancellation_requested(self):
        return self._background_cancelled

    @property
    def background_cancellable(self):
        return (bool(self._threads) and self._task_success_callbacks[self._threads[-1]][2]
                and not self._background_cancelled)

    def run_background(self, label, work, success, *, cancellable=False, result_callback=None,
                       detail_callback=None, screening=False, matching=False, applications=False, silent=False,
                       processing=False, independent=False):
        if independent and self.processing_active:
            if (self._interactive_thread is not None
                    or self.closing_after_task or self.maintenance_blocked):
                raise RuntimeError("Another interactive operation is active")
            # The primary processing task retains its progress and coordinator.
            thread = TaskWorker(TaskCoordinator(), label, work, retain_result=False)
            self._interactive_thread = thread
            def completed(worker, result):
                worker.wait()
                self._interactive_thread = None
                try:
                    if result_callback: result_callback(result)
                    elif result.state is TaskState.SUCCEEDED and success: success(result.value)
                except Exception as exc:
                    if self.applications_panel.phase != "idle":
                        self.applications_panel.phase = "idle"
                        self.applications_panel.invalidate()
                    if self.filtering_panel.phase in {ScreeningPhase.PREFLIGHT,ScreeningPhase.CONFIRMING}:
                        self.filtering_panel.phase=ScreeningPhase.IDLE
                    if self.matching_panel.phase in {MatchingPhase.PREFLIGHT,MatchingPhase.CONFIRMING}:
                        self.matching_panel.phase=MatchingPhase.IDLE
                    self.applications_panel.message(f"Could not display operation result ({type(exc).__name__})")
                finally:
                    self.update_actions()
                    self.finish_deferred_processing()
                    self._maybe_close_when_idle()
                    self.maybe_refresh_workspace()
            thread.completed.connect(completed, Qt.ConnectionType.QueuedConnection)
            self.update_actions(); thread.start(); return
        if (self._threads or self.scrape_process is not None or self.task_coordinator.is_active
                or self._interactive_thread is not None
                or (not screening and self.filtering_panel.phase is not ScreeningPhase.IDLE)
                or (not matching and self.matching_panel.phase is not MatchingPhase.IDLE)
                or (not applications and self.applications_panel.phase != "idle")):
            raise RuntimeError("Another operation owns the application task slot")
        if not silent:
            self.task_status.setText(label)
            self.progress_bar.setRange(0, 0)
        self._background_cancelled = False
        thread = TaskWorker(self.task_coordinator, label, work, with_details=detail_callback is not None, retain_result=not silent)
        self._threads.append(thread)
        if processing:self._processing_thread=thread
        self._task_success_callbacks[thread] = (success, result_callback, cancellable, silent)
        if not silent:
            thread.progress.connect(self._progress_event)
        if detail_callback is not None:
            thread.detail_progress.connect(detail_callback, Qt.ConnectionType.QueuedConnection)
        thread.completed.connect(self._task_completed)
        self.update_actions()
        thread.start()

    def update_actions(self):
        enabled = not self.busy and not self.closing_after_task
        exclusive=enabled and not self.review_queue.items
        self.tasks_button.setText(f"Tasks ({len(self.review_queue.items)} queued)" if self.review_queue.items else "Tasks")
        self.database_button.setEnabled(exclusive and not self.maintenance_blocked)
        self.readiness_button.setEnabled(not self.maintenance_blocked)
        self.settings_button.setEnabled(exclusive)
        self.readiness_settings.setEnabled(exclusive)
        self.search_settings_button.setEnabled(exclusive)
        self.import_url_button.setEnabled(exclusive and self._db_available and not self.maintenance_blocked)
        if self.settings_dialog is not None and self.settings_dialog.isVisible():self.settings_dialog.update_actions()
        for action in self.database_menu.actions():
            action.setEnabled(exclusive and not self.maintenance_blocked)
        scrape_enabled = self.interaction_available and self.scrape_process is None and self._db_available and bool(getattr(self, "search_definitions", ()))
        for button in (self.select_all_button, self.start_selected_button, self.start_all_button):
            button.setEnabled(scrape_enabled)
        self.search_list.setEnabled(scrape_enabled)
        self.cancel_task_button.setEnabled(self.scrape_process is not None and not self._close_when_scrape_done
                                           and not (self.task_coordinator.current and self.task_coordinator.current.state is TaskState.CANCELLATION_REQUESTED))
        self.cancel_task_button.setVisible(self.scrape_process is not None)
        self.cancel_background_button.setVisible(self.background_cancellable or self._background_cancelled)
        self.cancel_background_button.setEnabled(self.background_cancellable)
        if hasattr(self, "dashboard_panel"):
            self.dashboard_panel.update_actions()
        if hasattr(self, "analytics_panel"):
            self.analytics_panel.update_actions()
        if hasattr(self, "filtering_panel"):
            self.filtering_panel.set_actions_enabled(self.interaction_available and self._db_available)
        if hasattr(self, "jobs_panel"):
            self.jobs_panel.set_actions_enabled(self.interaction_available and self._db_available, processing=not enabled)
        if hasattr(self, "matching_panel"):
            self.matching_panel.set_actions_enabled(self.interaction_available and self._db_available)
        if hasattr(self, "applications_panel"):
            self.applications_panel.set_actions_enabled(self.interaction_available and self._db_available)
            self.workspace_tabs.setEnabled(not self.maintenance_blocked)
            self.workspace_tabs.tabBar().setEnabled(self.applications_panel.phase != "confirming" and not self.maintenance_blocked)
        if enabled and not self.maintenance_blocked and self.review_queue.items:
            QTimer.singleShot(0,self.start_queued_execution)
        if self._deferred_completion and not self._interactive_thread and not self.confirmation_active:
            QTimer.singleShot(0,self.finish_deferred_processing)

    def _set_actions_enabled(self, _enabled):
        self.update_actions()

    def queue_application_review(self, mode):
        p=self.applications_panel
        if (not self.processing_active or not p.detail or p.current_id==p.active_generation_id
                or p.detail.record.archived_at or self.closing_after_task):return False
        item=QueuedReview(p.current_id,p.title_text(),mode,self.database_generation)
        added=self.review_queue.add(item)
        p.message("Generation review queued; no AI request authorised." if added else "This application is already queued.")
        self.update_actions();return added

    def populate_tasks_menu(self):
        menu=self.tasks_menu;menu.clear()
        menu.addAction(self.task_status.text()).setEnabled(False)
        menu.addAction("How the queue works",lambda:QMessageBox.information(self,"Tasks",
            "Only one processing task runs at a time. An approved plan runs automatically if it is still valid. Changed plans require fresh approval. Reorder or cancel waiting tasks here. Pending approvals are discarded on exit; cancelling a running AI request may still incur usage."))
        if self.processing_active:
            menu.addAction("Queue Quick generation review",lambda:self.queue_application_review('Quick'))
            menu.addAction("Queue Full generation review",lambda:self.queue_application_review('Full'))
        if self.review_queue.next():
            action=menu.addAction("Review next queued application",self.review_next_application)
            action.setEnabled(not self.busy and not self.closing_after_task)
        if self.review_queue.running:
            item=self.review_queue.running
            menu.addAction(f"Running: {item.mode} - {item.title}").setEnabled(False)
        for item in self.review_queue.items:
            submenu=menu.addMenu(f"Queued: {item.mode} - {item.title}")
            submenu.addAction("Move earlier",lambda _=False,i=item:self.move_queued(i,-1))
            submenu.addAction("Move later",lambda _=False,i=item:self.move_queued(i,1))
            submenu.addAction("Cancel",lambda _=False,i=item:self.cancel_review(i))
        if self.review_queue.history:
            history=menu.addMenu("Recent task outcomes")
            for item in reversed(self.review_queue.history):
                action=history.addAction(f"{item.status}: {item.mode} - {item.title}" + (f" ({item.reason})" if item.reason else ""))
                action.setEnabled(item.status=="Requires attention" and self.interaction_available)
                if item.status=="Requires attention":
                    action.triggered.connect(lambda _=False,i=item:self.review_queued_outcome(i))

    def review_queued_outcome(self,item):
        if not self.interaction_available or item.database_generation!=self.database_generation:return
        if item.application_id is not None:
            p=self.applications_panel;p.reset_filters(render=False,include_archived=True)
            p.dashboard_focus=item.application_id;p.dirty=True
            self.workspace_tabs.setCurrentWidget(p);self.maybe_refresh_workspace()
        elif item.kind in {"basic","screening","matching"}:
            p=self.matching_panel if item.kind=="matching" else self.filtering_panel
            self.show_find_workspace(p)
            p.set_selection(tuple(sorted(item.job_ids)))
        else:
            self.workspace_tabs.setCurrentWidget(self.find_tabs);self.find_tabs.setCurrentIndex(0)

    def move_queued(self,item,offset):
        self.review_queue.move(item,offset);self.update_actions()

    def enqueue_execution(self,item):
        if self.closing_after_task or self.maintenance_blocked or item.database_generation!=self.database_generation:
            return False
        added=self.review_queue.add(item)
        self.update_actions()
        return added

    def start_queued_execution(self):
        if self.busy or self.closing_after_task or self._queue_exit_confirmation or self.maintenance_blocked or not self._db_available:return
        item=self.review_queue.start_next()
        if item is None:return
        if item.database_generation!=self.database_generation:
            self.review_queue.finish("Requires attention","Database changed; review again")
            self.update_actions();return
        panel=self.applications_panel
        if item.application_id is not None:panel.active_generation_id=item.application_id
        def completed(result):
            if item.external_start and self.closing_after_task:
                self.review_queue.finish("Cancelled","Closed before scraping started")
                self.update_actions();return
            if item.external_start and result.state is TaskState.SUCCEEDED and not self.closing_after_task:
                if item.external_start(result.value):return
                self.review_queue.finish("Failed","Could not start scraping")
                self.update_actions();return
            if item.application_id is not None:panel.active_generation_id=None
            callback=item.done;result_callback=item.result_callback
            if result.error_type=="QueuePlanChanged":
                status,reason="Requires attention","Inputs changed; review and authorise again"
            else:
                status={TaskState.SUCCEEDED:"Completed",TaskState.CANCELLED:"Cancelled"}.get(result.state,"Failed")
                reason=""
            self.review_queue.finish(status,reason)
            self.task_status.setText(f"{status}: {item.mode} - {item.title}" + (f" ({reason})" if reason else ""))
            if not self.closing_after_task and result.value is not None and callback:callback(result.value)
            if not self.closing_after_task and result_callback and status!="Requires attention":result_callback(result)
            self.update_actions()
        self.run_background(f"{item.mode}: {item.title}",item.work,None,cancellable=True,
                            result_callback=completed,detail_callback=item.detail_callback,processing=True)

    def cancel_review(self,item):
        if self.applications_panel.queued_review==item:self.applications_panel.queued_review=None
        self.review_queue.cancel(item);self.update_actions()

    def review_next_application(self):
        item=self.review_queue.next()
        if self.busy or self.closing_after_task or not item:return
        if item.database_generation!=self.database_generation:
            self.task_status.setText("Queued review requires attention: the database changed. Cancel and select the application again.");return
        p=self.applications_panel
        p.queued_review=item
        p.reset_filters(render=False,include_archived=True)
        p.dashboard_focus=item.application_id;p.dirty=True
        self.workspace_tabs.setCurrentWidget(p)
        self.maybe_refresh_workspace()

    def request_background_cancellation(self):
        if self.background_cancellable:
            self._background_cancelled = True
            self._threads[-1].request_cancel()
            text = "Cancelling after the current safe checkpoint; an in-flight AI request may still need to finish."
            self.task_status.setText(text)
            if self.dashboard_panel.loading:
                self.dashboard_panel.status.setText("Cancelling dashboard refresh...")
            elif self.analytics_panel.loading:
                self.analytics_panel.status.setText("Cancelling Analytics report...")
            elif self.applications_panel.phase != "idle":
                self.applications_panel.message(text)
            elif self.matching_panel.phase is not MatchingPhase.IDLE:
                self.matching_panel.operation_label.setText(text)
            else:
                self.filtering_panel.operation_label.setText(text)
            self.update_actions()

    def _progress_event(self, event: ProgressEvent):
        if not self._background_cancelled:
            self.task_status.setText(event.message or event.stage)
        if event.total is None:
            self.progress_bar.setRange(0, 0)
        else:
            maximum = max(1, event.total)
            self.progress_bar.setRange(0, maximum)
            self.progress_bar.setValue(min(event.current or 0, maximum))

    def _task_completed(self, thread, result: TaskResult):
        if thread is self._processing_thread and (self._interactive_thread or self.confirmation_active):
            self._deferred_completion = lambda: self._task_completed(thread, result)
            self.update_actions(); return
        callback, result_callback, _, silent = self._task_success_callbacks.pop(thread)
        self._finish_task(thread, silent=silent)
        try:
            if result_callback is not None:
                result_callback(result)
            elif result.state is TaskState.SUCCEEDED:
                if callback:
                    callback(result.value)
            elif result.state is TaskState.CANCELLED:
                QMessageBox.information(self, "Task cancelled", "The task reached a safe cancellation point and stopped.")
            else:
                QMessageBox.critical(self, "Operation failed", f"{result.error_type or 'Error'}: {result.error_message or 'Unknown failure'}")
        except Exception as exc:
            # A presentation failure cannot leave the sequence locked. The
            # coordinator still retains the actual worker result and any usage.
            if not self._threads and self.filtering_panel.phase is not ScreeningPhase.IDLE:
                self.filtering_panel.phase = ScreeningPhase.IDLE
                self.invalidate_workspace()
            if not self._threads and self.matching_panel.phase is not MatchingPhase.IDLE:
                self.matching_panel._set_phase(MatchingPhase.IDLE)
                self.invalidate_workspace()
            if not self._threads and self.applications_panel.phase != "idle":
                self.applications_panel.phase = "idle"
                self.applications_panel.invalidate()
            self.task_status.setText(f"Could not display operation result ({type(exc).__name__})")
        finally:
            self.update_actions()
            self._maybe_close_when_idle()
            self.maybe_refresh_workspace()

    def finish_deferred_processing(self):
        if self._deferred_completion and not self._interactive_thread and not self.confirmation_active:
            callback, self._deferred_completion = self._deferred_completion, None
            callback()

    def closeEvent(self, event):
        if self._queue_exit_confirmation:event.ignore();return
        if self.settings_dialog is not None and self.settings_dialog.isVisible():
            self.settings_dialog.reject()
            if self.settings_dialog is not None:
                event.ignore();return
        if self.review_queue.items:
            self._queue_exit_confirmation=True
            try:answer=QMessageBox.question(self,"Pending tasks","Discard the pending queue and its approvals? Nothing queued will execute after restart.",
                                        QMessageBox.StandardButton.Yes|QMessageBox.StandardButton.No,QMessageBox.StandardButton.No)
            finally:self._queue_exit_confirmation=False
            if answer!=QMessageBox.StandardButton.Yes:
                self.update_actions();event.ignore();return
            for item in tuple(self.review_queue.items):self.review_queue.cancel(item)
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
                self._close_when_idle = True
                self.request_scrape_cancellation()
            event.ignore()
            return
        active = list(self._threads) + ([self._interactive_thread] if self._interactive_thread else [])
        if not active:
            if (self.filtering_panel.phase is ScreeningPhase.CONFIRMING
                    or self.matching_panel.phase is MatchingPhase.CONFIRMING
                    or self.applications_panel.phase == "confirming"):
                self._close_when_idle = True
                event.ignore()
                return
            self._close_when_idle = False
            if self.applications_panel.dialog(self.applications_panel.tracking.close_check,
                                              require_visible=False,declined=False):
                self.applications_panel.tracking.drafts.clear()
                try:
                    if not self.maintenance_blocked:self.interface_preferences.save()
                except (ValueError,OSError):self.task_status.setText("Interface preferences could not be saved")
                event.accept()
            else:
                event.ignore()
            return
        cancellable = self.background_cancellable or self._background_cancelled
        answer = QMessageBox.question(
            self, "Operation in progress",
            ("Request cancellation and close after the current operation reaches a safe checkpoint? An in-flight AI request may need to finish."
             if cancellable else "An operation is still running. Wait for it to finish, then close the application?"),
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.Yes,
        )
        if answer == QMessageBox.StandardButton.Yes:
            self._close_when_idle = True
            if cancellable:
                self.request_background_cancellation()
            self.task_status.setText("Closing after the current operation finishes…")
            self.update_actions()
            self._maybe_close_when_idle()
        else:
            self._close_when_idle = False
        event.ignore()

    def _maybe_close_when_idle(self):
        if (self._close_when_idle and not self._threads and not self._interactive_thread and not self.scrape_process and self.filtering_panel.phase is ScreeningPhase.IDLE
                and self.matching_panel.phase is MatchingPhase.IDLE and self.applications_panel.phase == "idle"):
            QTimer.singleShot(0, lambda: self.close() if self._close_when_idle else None)

    def _finish_task(self, thread, *, silent=False):
        thread.wait()
        if thread is self._processing_thread:self._processing_thread=None
        if thread in self._threads:
            self._threads.remove(thread)
        self._background_cancelled = False
        if not silent:
            if self.progress_bar.maximum() == 0:
                self.progress_bar.setRange(0, 1)
                self.progress_bar.setValue(0)
            self.task_status.setText("Ready")
        self.update_actions()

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

    def _start_scrape(self, searches, *, from_queue=False, frozen_profile=None):
        if (not from_queue and (self.processing_active or any(isinstance(i,QueuedExecution) for i in self.review_queue.items))
                and self.interaction_available and self.scrape_process is None and searches and self._db_available):
            searches=tuple(searches);configured=tuple(self.search_definitions)
            root=self.project_root;profile=resolve_linkedin_profile_dir(root)
            def validate(context):
                context.raise_if_cancelled()
                try:
                    if tuple(SearchConfigService(root).load())!=configured or resolve_linkedin_profile_dir(root)!=profile:
                        raise QueuePlanChanged()
                except Exception as exc:
                    raise QueuePlanChanged("Search configuration or browser profile changed; review again") from exc
                return searches
            item=QueuedExecution(f"{len(searches)} selected searches","Scraping",self.database_generation,validate,
                kind="scrape",external_start=lambda selected:self._start_scrape(selected,from_queue=True,frozen_profile=profile))
            if self.enqueue_execution(item):
                self.scrape_stage.setText("Scraping queued; starts after the current task")
            else:self.scrape_stage.setText("Scraping already queued")
            return
        if self.busy:
            QMessageBox.warning(self, "Another task is active", "Wait for the current database task to finish first.")
            return
        if not self._db_available:
            QMessageBox.warning(self, "Database unavailable", "Restore or refresh the canonical database before scraping.")
            return
        if not searches:
            QMessageBox.warning(self, "No searches selected", "Select at least one configured search before starting.")
            return
        self.scrape_issues.clear()
        self._scrape_configuration_failure = False
        self.scrape_current.setText("Current search: —")
        self.scrape_stage.setText("Stage: initialisation")
        profile = frozen_profile if from_queue else resolve_linkedin_profile_dir(self.project_root)
        worker = ScrapeProcess(self.db_path, self.project_root, profile)
        self._scrape_verification = (scraping_identity(profile, self.search_definitions)
            if type(worker) is _REAL_SCRAPE_PROCESS and worker.command == scrape_command() else None)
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
        return True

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
            if issue["category"] == "configuration" and issue["severity"] == "error":
                self._scrape_configuration_failure = True
            self.scrape_issues.append(f"{issue['severity'].upper()} [{issue['category']}] {issue['message']}")

    def _scrape_diagnostic(self, message):
        self.scrape_issues.append(f"DIAGNOSTIC {message}")

    def _scrape_completed(self, outcome):
        if self._interactive_thread or self.confirmation_active:
            self._deferred_completion = lambda: self._scrape_completed(outcome)
            self.update_actions();return
        if self._scrape_task_id:
            task_state = {"succeeded": TaskState.SUCCEEDED, "cancelled": TaskState.CANCELLED}.get(
                outcome.get("status"), TaskState.FAILED)
            self.task_coordinator.finish_external(
                self._scrape_task_id, task_state, value=outcome,
                error_type="ScrapeProcessError" if task_state is TaskState.FAILED else None,
                error_message=outcome.get("error_message") if task_state is TaskState.FAILED else None)
            self._scrape_task_id = None
        worker = self.scrape_process
        summary = outcome.get("summary")
        if (self._scrape_verification is not None and type(worker) is _REAL_SCRAPE_PROCESS
                and worker.protocol_error is None and worker.terminal is not None
                and outcome.get("run_id") == worker.run_id and summary is not None):
            if self._scrape_configuration_failure:
                self.verification.record("scraping", self._scrape_verification, "configuration", trusted=True)
            elif summary.searches_completed > 0:
                self.verification.record("scraping", self._scrape_verification, "verified", trusted=True)
        self._scrape_verification = None
        self.scrape_process = None
        if self.review_queue.running and self.review_queue.running.kind=="scrape":
            status={"succeeded":"Completed","cancelled":"Cancelled"}.get(outcome.get("status"),"Failed")
            self.review_queue.finish(status)
        self.mark_readiness_dirty()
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
        # Do not interrupt work in another workspace with a completion modal.
        self.scrape_issues.append(text)
        if self._close_when_scrape_done:
            self._close_when_scrape_done = False
            self._maybe_close_when_idle()
            return
        self.refresh_jobs()

    def showEvent(self, event):
        super().showEvent(event)
        if self._readiness_dirty:
            QTimer.singleShot(0, self.maybe_refresh_workspace)

    def _render_readiness(self, checks):
        state, label = aggregate(checks)
        dot = QPixmap(14, 14)
        dot.fill(Qt.GlobalColor.transparent)
        painter = QPainter(dot)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor({"Red": "#f16d70", "Amber": "#efba57", "Green": "#65cb92"}[state]))
        painter.drawEllipse(2, 2, 10, 10)
        painter.end()
        self.readiness_button.setIcon(QIcon(dot))
        self.readiness_button.setText(label)
        self.readiness_button.setAccessibleName(f"Workspace readiness: {label}")
        labels = {"Green": "Ready / verified", "Amber": "Present / unverified",
                  "Red": "Missing, invalid or known failure", "Grey": "Optional / not applicable"}
        self.readiness_view.setPlainText("\n\n".join(
            f"{c.name}: {labels.get(c.state, c.state)}\n{c.detail}" for c in checks)
            or "Checking local configuration.")
        for name, attr in (("AI screening", "filtering_panel"), ("Matching", "matching_panel")):
            panel = getattr(self, attr, None)
            if panel is not None:
                panel.set_service_readiness(next((c for c in checks if c.name == name), None))

    def mark_readiness_dirty(self):
        self._readiness_dirty = True

    def request_readiness(self):
        self.dashboard_panel.invalidate()
        self.analytics_panel.invalidate()
        self.mark_readiness_dirty()
        self._readiness_requested = True
        self.maybe_refresh_workspace()

    def show_readiness(self):
        self.readiness_dialog.show()
        self.readiness_dialog.raise_()
        self.request_readiness()

    def _refresh_readiness(self):
        self._readiness_dirty = self._readiness_requested = False
        root, generation = self.project_root, self.database_generation
        options, database_ready = self.matching_panel.config_options(), self._db_available
        def loaded(result):
            if generation != self.database_generation:
                self.mark_readiness_dirty()
            elif result.state is TaskState.SUCCEEDED:
                self._readiness_checks = tuple(result.value)
                self._render_readiness(self._readiness_checks)
            else:
                from .readiness import Check
                self._render_readiness((Check("Workspace configuration", "Red", "Local inspection failed; refresh to retry"),))
        self.run_background("Inspecting workspace readiness", lambda _ctx: readiness(root, self.verification,
                            database_ready=database_ready, matching_options=options),
                            None, result_callback=loaded, silent=True)

    def invalidate_workspace(self):
        self._workspace_dirty = True
        self._detail_dirty = True
        self.filtering_panel.invalidate_preflight("Canonical data changed or was refreshed")
        self.invalidate_matching_workspace()
        self.applications_panel.invalidate()

    def invalidate_matching_workspace(self):
        self._matching_dirty = True
        self.dashboard_panel.invalidate()
        self.analytics_panel.invalidate()
        self.matching_panel.invalidate_preflight("Canonical data or matching configuration changed")
        self.matching_panel.clear_history()

    def refresh_jobs(self, *, force=False):
        self.mark_readiness_dirty()
        self.invalidate_workspace()
        self.maybe_refresh_workspace(force=force)

    def import_job_url(self):
        """Preview first; only an explicit import may change the canonical database."""
        from .qt_application_views import form_dialog, plain
        from .services.vacancy_import import linkedin_vacancy, retrieve, save_vacancy
        from .services.applications import ApplicationError
        if self.busy or self.closing_after_task or not self._db_available or self.review_queue.items:
            return
        value, accepted = self.applications_panel.dialog(
            QInputDialog.getText, self, "Import one LinkedIn vacancy",
            "Individual LinkedIn job URL (public preview, no sign-in):",
            declined=("", False), require_visible=False)
        if not accepted:
            return
        try:
            linkedin_vacancy(value)
        except ApplicationError as exc:
            QMessageBox.warning(self, "Invalid vacancy URL", str(exc)); return
        database, epoch = self.db_path, self.database_generation

        def previewed(result):
            if result.state is not TaskState.SUCCEEDED:
                self.task_status.setText("Vacancy preview cancelled or unavailable; nothing imported."); return
            if database != self.db_path or epoch != self.database_generation or self.closing_after_task:
                return
            preview = result.value
            url = QLineEdit(preview.url); url.setReadOnly(True)
            title, company, location = (QLineEdit(v) for v in (preview.title, preview.company, preview.location))
            description = plain(preview.description, editable=True); description.setMinimumHeight(140)
            fields = [("URL", url), ("Title", title), ("Company", company), ("Location", location), ("Description", description)]
            if not self.applications_panel.dialog(form_dialog, self, "Review vacancy before import", fields,
                    hint=preview.notice + " A duplicate will use the existing vacancy identity. Changed details may make assessments outdated.",
                    accept="Import reviewed vacancy", declined=False, require_visible=False):
                self.task_status.setText("Vacancy import declined; nothing imported."); return
            reviewed = replace(preview, title=title.text().strip(), company=company.text().strip(),
                               location=location.text().strip(), description=description.toPlainText().strip())
            if not all((reviewed.title, reviewed.company, reviewed.description)):
                QMessageBox.warning(self, "Incomplete vacancy", "Title, company and description are required; nothing imported."); return
            if database != self.db_path or epoch != self.database_generation or self.busy or self.closing_after_task:
                return

            def saved(observation):
                self.invalidate_workspace()
                self.mark_readiness_dirty()
                self.task_status.setText(f"Vacancy imported: {observation.outcome.value}")
                self.open_job_from_issue(observation.job_id)

            self.run_background("Importing reviewed vacancy", lambda _ctx: save_vacancy(database, reviewed), saved)

        self.run_background("Retrieving public vacancy preview", lambda ctx: retrieve(value, ctx), None,
                            result_callback=previewed, cancellable=True)

    def open_settings(self, category="General", key=None):
        if self.busy or self.closing_after_task or self.review_queue.items:return
        if self.settings_dialog is not None and self.settings_dialog.isVisible():
            self.settings_dialog.raise_();return
        self.readiness_dialog.hide()
        dialog=SettingsDialog(self);self.settings_dialog=dialog
        def finished(_):
            self.settings_dialog=None;dialog.deleteLater();self.update_actions();self.maybe_refresh_workspace()
        dialog.finished.connect(finished);dialog.show();dialog.open_category(category,key)

    def block_maintenance(self):
        self.maintenance_blocked=True;self._db_available=False
        self.task_status.setText('Maintenance recovery required. Normal workspace operations disabled.')
        self.update_actions()

    def maintenance_completed(self,path):
        """Switch every workspace through the existing replacement generation guard."""
        from PySide6.QtCore import QSettings
        if path is not None:self.db_path=Path(path)
        elif self.maintenance_blocked:self.db_path=workspace_maintenance.active_database(self.project_root,self.db_path)
        self.maintenance_blocked=False
        if path is not None:
            self.verification=VerificationStore(self.db_path.with_name(self.db_path.name+'.readiness.json'))
        self.jobs_panel._column_settings=QSettings(str(self.db_path)+'.columns.ini',QSettings.Format.IniFormat,self.jobs_panel)
        self.jobs_panel._load_columns()
        self._database_replaced()
        self.interface_preferences=InterfacePreferences(self);self.interface_preferences.restore()
        self.load_searches()
        from .services.settings_config import MATERIAL_KEYS, REQUEST_FIELDS
        self.applications_panel.preparation.reload_defaults(tuple(MATERIAL_KEYS.values())+tuple('APPLICATION_'+f for f in ('MODEL',*REQUEST_FIELDS)))
        self.mark_readiness_dirty();self.task_status.setText('Maintenance completed; workspace ready for local inspection.')

    def check_automatic_backup(self):
        if (not self.isVisible() or self.busy or self.closing_after_task or self.maintenance_blocked
                or not self._db_available or self.settings_dialog is not None or self.review_queue.items):return
        try:
            config=backup_schedule.load(self.project_root)
            if not backup_schedule.due(config):return
        except (ValueError,OSError,TypeError):
            self.task_status.setText('Automatic backup settings unavailable; review Backup & storage.')
            return
        def done(result):
            self.task_status.setText('Automatic backup verified' if result.state is TaskState.SUCCEEDED else 'Automatic backup incomplete or failed; inspect Backup & storage.')
        self.run_background('Automatic workspace backup',lambda ctx:backup_schedule.run_automatic(self.project_root,self.db_path,self.application_output_root,ctx),None,cancellable=True,result_callback=done)

    def configuration_saved(self,key,fields=()):
        """Invalidate affected plans; readiness identities preserve unrelated verification."""
        self.mark_readiness_dirty();self.dashboard_panel.invalidate();self.analytics_panel.invalidate()
        if key=="searches":self.load_searches();self._workspace_dirty=True
        screening=key in {"rules","filter_prompt","preferences"} or any(f.startswith("FILTER_") for f in fields)
        matching=key in {"matching_prompt","profile","skills","guidance","preferences"} or any(f.startswith("MATCHING_") for f in fields)
        application=key in {"materials","profile","skills","guidance","preferences","feedback"} or key.startswith("P") and key[1:].isdigit() or any(f.startswith("APPLICATION_") for f in fields)
        if screening:
            self._workspace_dirty=True;self.filtering_panel.invalidate_preflight("Settings changed")
        if matching or screening:self.invalidate_matching_workspace()
        if application:
            if key=="materials" or any(f.startswith("APPLICATION_") for f in fields):self.applications_panel.preparation.reload_defaults(fields)
            self.applications_panel.invalidate_review("Settings changed; review preparation again.")
        self.update_actions()

    def maybe_refresh_workspace(self, *_, force=False):
        self._force_workspace_refresh |= force
        if self.maintenance_blocked:return
        if self.settings_dialog is not None and self.settings_dialog.isVisible():return
        if not self.interaction_available:
            return
        if not self.processing_active and self._readiness_dirty and (self.isVisible() or self._readiness_requested):
            self._refresh_readiness()
            return
        force, self._force_workspace_refresh = self._force_workspace_refresh, False
        if self.workspace_tabs.currentWidget() is not self.applications_panel:
            self._pending_inactivity = None
        if self.workspace_tabs.currentWidget() is self.dashboard_panel and self.isVisible():
            self.dashboard_panel.refresh()
            return
        if self.workspace_tabs.currentWidget() is self.analytics_panel:
            self.analytics_panel.refresh()
            return
        if self.workspace_tabs.currentWidget() is self.applications_panel:
            if self.applications_panel.dirty and self._db_available:
                self.applications_panel.refresh()
            elif self._pending_inactivity is not None:
                ids, epoch = self._pending_inactivity
                self._pending_inactivity = None
                if epoch == self.database_generation and self._db_available:
                    self.applications_panel.review_inactive(ids=ids)
            return
        find_visible = self.workspace_tabs.currentWidget() is self.find_tabs
        matching_visible = (self.workspace_tabs.currentWidget() is self.jobs_panel
                            or (find_visible and self.find_tabs.currentWidget() is self.matching_panel))
        if not self._workspace_dirty and not (matching_visible and self._matching_dirty):
            if self._detail_dirty and self.workspace_tabs.currentWidget() is self.jobs_panel and self.jobs_panel.detail_job_id is not None:
                self.open_job_detail(self.jobs_panel.detail_job_id)
            return
        visible = matching_visible or (find_visible and self.find_tabs.currentWidget() is self.filtering_panel)
        if not visible and not force:
            return
        self._workspace_dirty = False
        self.filtering_panel.config_label.setText("Inspecting screening configuration and canonical database…")
        self.jobs_panel.count_label.setText("Loading canonical vacancies…")
        database, root = self.db_path, self.project_root
        epoch = self.database_generation
        if matching_visible:
            self._matching_dirty = False
            options = self.matching_panel.config_options()
            self.matching_panel.config_label.setText("Inspecting matching configuration and canonical vacancies…")
            self.run_background("Inspecting matching workspace…", lambda _ctx: (read_desktop_workspace(database, root, options),
                                             ApplicationService(database).list_summaries(include_archived=True, metadata_only=True)), None,
                                result_callback=lambda result: self._workspace_loaded(database, result, combined=True, epoch=epoch, browsing=self.processing_active), silent=True,independent=True)
        else:
            self.run_background("Inspecting screening workspace…", lambda _ctx: read_workspace(database, root), None,
                                result_callback=lambda result: self._workspace_loaded(database, result, epoch=epoch,browsing=self.processing_active), silent=True,independent=True)

    def _workspace_loaded(self, database, result, *, combined=False, epoch=None, browsing=False):
        if database != self.db_path or (epoch is not None and epoch != self.database_generation):
            self._workspace_dirty = True
            self._matching_dirty = True
            return
        if result.state is not TaskState.SUCCEEDED:
            if browsing:
                self.jobs_panel.count_label.setText("Could not refresh vacancies during processing; retry when the task finishes.")
                return
            self._db_available = False
            self.filtering_panel.config_label.setText(f"Screening workspace inspection failed ({result.error_type or 'error'}). Reload to retry.")
            self.jobs_panel.load_rows(())
            self.jobs_panel.clear_detail("Canonical database unavailable.")
            if combined:
                self.matching_panel.rows = ()
                self.matching_panel._data = None
                self.matching_panel.overview_label.setText("Matching workspace inspection failed. Reload to retry.")
                self.matching_panel.config_label.setText("Configuration unavailable")
                self.matching_panel.render()
            self.update_actions()
            return
        value, applications = result.value if isinstance(result.value, tuple) else (result.value, ())
        matching_data = value.matching if isinstance(value, DesktopWorkspaceData) else None
        data = value.screening if matching_data is not None else value
        if browsing:
            self.jobs_panel.load_rows(data.rows, matching_data.rows if matching_data else (), applications)
            return
        self._db_available = data.overview is not None
        self.filtering_panel.set_workspace(data)
        self.jobs_panel.load_rows(data.rows, matching_data.rows if matching_data is not None else (), applications)
        if matching_data is not None:
            self.matching_panel.set_workspace(matching_data)
            if self._pending_matching_selection is not None:
                ids = self._pending_matching_selection
                self._pending_matching_selection = None
                self.matching_panel.set_selection(ids)
        if not self._db_available:
            self.jobs_panel.clear_detail("Canonical database unavailable.")
            self.jobs_panel.count_label.setText(data.database_error or "Canonical database unavailable")
        if self.workspace_tabs.currentWidget() is self.jobs_panel and not self.closing_after_task:
            pending = self._pending_detail
            job_id = pending if pending is not None else self.jobs_panel.detail_job_id
            self._pending_detail = None
            found = self.jobs_panel.focus_job(job_id) if pending is not None else any(row.job_id == job_id for row in data.rows)
            if job_id is not None and found:
                self.open_job_detail(job_id)
            elif job_id is not None:
                self.jobs_panel.clear_detail("Vacancy is no longer available.")

    def analytics_drill(self, target, ids, label):
        """Navigate using immutable exact cohort IDs, never execute workflows."""
        if self.busy or self.closing_after_task or not self._db_available:
            return
        if target == "jobs":
            self._workspace_dirty = self._matching_dirty = True
            self.jobs_panel.show_dashboard_population(ids, "Analytics: " + label)
            self.workspace_tabs.setCurrentWidget(self.jobs_panel)
        elif target == "applications":
            self.applications_panel.show_dashboard_population(ids, "Analytics: " + label)
            self.workspace_tabs.setCurrentWidget(self.applications_panel)
        self.maybe_refresh_workspace()

    def dashboard_drill(self, key, ids):
        """Read-only navigation to explicit snapshot populations; no work starts."""
        if self.busy or self.closing_after_task or not self._db_available:return
        labels = {"new":"New vacancies", "good":"Good matches (70+)", "submitted":"Submissions",
                  "active":"Active applications", "interviews":"Upcoming interviews", "preparing":"In preparation",
                  "ready":"Ready for submission", "inactivity":"Inactivity review", "activity_application":"Recent activity"}
        if key in ("basic","ai"):
            self.filtering_panel.advanced_button.setChecked(False)
            self.filtering_panel.basic_mode.setCurrentIndex(0); self.filtering_panel.ai_mode.setCurrentIndex(0)
            self.open_filter_selection(tuple(ids))
        elif key == "matching":
            self.matching_panel.advanced_button.setChecked(False); self.matching_panel.mode_combo.setCurrentIndex(0)
            self.open_matching_selection(tuple(ids))
        elif key in ("new","good"):
            self._workspace_dirty=True; self._matching_dirty=True
            self.jobs_panel.show_dashboard_population(ids, labels[key], good=key=="good")
            self.workspace_tabs.setCurrentWidget(self.jobs_panel)
        else:
            self.applications_panel.show_dashboard_population(ids, labels[key], focus=ids[0] if key=="activity_application" and ids else None)
            if key == "inactivity":self._pending_inactivity=(tuple(ids),self.database_generation)
            self.workspace_tabs.setCurrentWidget(self.applications_panel)
        self.maybe_refresh_workspace()

    def open_filter_selection(self, ids):
        if self.busy:
            return
        self.filtering_panel.set_selection(ids)
        self.show_find_workspace(self.filtering_panel)

    def show_find_workspace(self, panel):
        # Select the intended subtab before main-tab refresh can start.
        with QSignalBlocker(self.find_tabs):
            self.find_tabs.setCurrentWidget(panel)
        self.workspace_tabs.setCurrentWidget(self.find_tabs)
        self.maybe_refresh_workspace()

    def open_matching_selection(self, ids):
        if self.busy:
            return
        self._pending_matching_selection = tuple(ids)
        self.show_find_workspace(self.matching_panel)
        if not self.busy and not self._matching_dirty:
            self.matching_panel.set_selection(self._pending_matching_selection)
            self._pending_matching_selection = None

    def open_application_for_job(self, job_id):
        if not self.interaction_available or not self._db_available:
            return
        self.applications_panel.open_vacancy(job_id, self.matching_panel._provenance())
        self.workspace_tabs.setCurrentWidget(self.applications_panel)

    def open_matching_prerequisites(self):
        if self.busy:
            return
        ids = self.matching_panel.selected_ids()
        self.open_filter_selection(ids)

    def open_job_from_issue(self, job_id):
        if self.busy:
            return
        self._pending_detail = job_id
        self.workspace_tabs.setCurrentWidget(self.jobs_panel)
        if not self.busy and not self._workspace_dirty:
            self._pending_detail = None
            if self.jobs_panel.focus_job(job_id):
                self.open_job_detail(job_id)
            else:
                self.jobs_panel.detail_view.setPlainText("Vacancy is no longer available.")

    def open_job_detail(self, job_id):
        if not self.interaction_available:
            return
        self._detail_dirty = False
        database = self.db_path
        epoch = self.database_generation
        def loaded(result):
            if epoch != self.database_generation:
                return
            if result.state is TaskState.SUCCEEDED and database == self.db_path:
                state, history = result.value
                self.jobs_panel.set_detail(job_id, state, history)
            else:
                self.jobs_panel.clear_detail("Could not load vacancy screening history.")
        self.run_background("Reading vacancy assessment history…", lambda _ctx: ScreeningService(database).get_job_detail(job_id),
                            None, result_callback=loaded, silent=True,independent=True)

    def open_database_location(self):
        if self.busy or self.closing_after_task:
            return
        try:
            folder = self.db_path.parent.resolve()
            if folder.is_dir() and QDesktopServices.openUrl(QUrl.fromLocalFile(str(folder))):
                return
        except (OSError, RuntimeError, ValueError):
            pass
        QMessageBox.warning(self, "Database location", "Could not open the active database directory.")

    def import_databases(self):
        if self.busy or self.review_queue.items:
            return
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
        if self.applications_panel.dialog(acceptance.exec,require_visible=False) != QMessageBox.StandardButton.Yes:
            QMessageBox.information(self, "Staging retained", f"No activation occurred. Candidate database remains at:\n{staging}")
            return
        backup_dir = default_data_dir() / "backups"
        if not self.applications_panel.dialog(self.applications_panel.tracking.close_check,require_visible=False,declined=False):
            return
        self.invalidate_workspace()
        self.run_background("Activating validated database…",
            lambda _context: activate_staging(staging, self.db_path, backup_dir),
            lambda prior: self._activation_done(staging, prior))

    def _activation_done(self, staging, prior):
        self._database_replaced()
        staging.unlink(missing_ok=True)
        QMessageBox.information(self, "Migration activated", f"The validated database is active.\nPrevious active database backup: {prior or 'none'}")

    def backup(self):
        if self.busy or self.review_queue.items:
            return
        default = default_data_dir() / "backups" / f"jobtool-{datetime.now():%Y%m%d-%H%M%S}.sqlite3"
        name, _ = QFileDialog.getSaveFileName(self, "Save database backup", str(default), "SQLite database (*.sqlite3)")
        if not name:
            return
        self.run_background("Creating and validating backup…", lambda _context: (backup_database(self.db_path, Path(name)), Path(name))[1],
                            lambda result: QMessageBox.information(self, "Backup complete", f"Integrity-checked backup saved:\n{result}\n\nExternal document files are not included."))

    def restore(self):
        if self.busy or self.review_queue.items:
            return
        def review():
            name, _ = QFileDialog.getOpenFileName(self, "Select database backup", str(default_data_dir() / "backups"), "SQLite database (*.sqlite3 *.db)")
            if not name:
                return None
            if QMessageBox.question(self, "Confirm restore", "Restore replaces the active database after validation. The current database will first be saved alongside it. Continue?") != QMessageBox.StandardButton.Yes:
                return None
            return name if self.applications_panel.tracking.close_check() else None
        name = self.applications_panel.dialog(review,require_visible=False)
        if not name:
            return
        self.invalidate_workspace()
        self.run_background("Validating and restoring backup…", lambda _context: restore_database(Path(name), self.db_path),
                            lambda prior: self._restore_done(prior))

    def _database_replaced(self):
        # Numeric IDs and the database path alone cannot identify replacement records.
        self.database_generation += 1
        self._pending_inactivity = None
        self.dashboard_panel.invalidate(replacement=True)
        self.analytics_panel.invalidate(replacement=True)
        if self.jobs_panel.dashboard_ids is not None:self.jobs_panel.reset_filters(render=False)
        self._db_available = True
        self._pending_matching_selection = None
        self._pending_detail = None
        self.jobs_panel.load_rows(())
        self.jobs_panel.clear_detail("Database replaced; select a vacancy.")
        self.matching_panel.rows = ()
        self.matching_panel._data = None
        self.matching_panel.latest_summary = None
        self.matching_panel.summary_view.setPlainText("No matching run in this database session.")
        self.matching_panel.evidence_view.setPlainText("Reload to inspect matching evidence.")
        self.matching_panel._summary_display_pending = False
        self.matching_panel.clear_history()
        self.matching_panel.render()
        self.matching_panel.overview_label.setText("Database replaced; reload matching.")
        self.matching_panel.config_label.setText("Matching configuration not inspected.")
        self.filtering_panel._data = None
        self.filtering_panel.latest_basic = None
        self.filtering_panel.latest_ai = None
        self.filtering_panel.issues.clear()
        self.filtering_panel.summary_view.setPlainText("No filtering run in this database session.")
        self.filtering_panel.set_selection(())
        self.filtering_panel.overview_label.setText("Database replaced; reload screening.")
        self.filtering_panel.config_label.setText("Screening configuration not inspected.")
        self.applications_panel.invalidate(database_replaced=True)
        self.invalidate_workspace()
        self.update_actions()

    def _restore_done(self, prior):
        self._database_replaced()
        QMessageBox.information(self, "Restore complete", f"Backup restored.\nPrevious active database: {prior or 'none'}")


def run() -> int:
    from .startup import run as start
    return start()
