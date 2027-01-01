"""Canonical Applications workspace using one globally coordinated task gate."""
from __future__ import annotations

from pathlib import Path
from contextlib import ExitStack
import json
from PySide6.QtCore import Qt, QTimer, QUrl, QSignalBlocker
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (QCheckBox, QHBoxLayout, QInputDialog, QLineEdit, QPushButton, QSpinBox, QFileDialog, QListWidget, QListWidgetItem,
    QSplitter, QTabWidget, QVBoxLayout, QWidget, QMenu)

from .qt_application_views import (button, combo, label, table, fill, selected, date_cell, human,
    match_label, doc_label, confirm, form_dialog, text_dialog, plain, meta, STAGES)
from .qt_application_preparation import PreparationPane, review_text
from .qt_application_documents import DocumentsPane
from .qt_application_tracking import TrackingPane
from .qt_application_runs import RunsPane, run_result_text
from .qt_screening import usage_text
from .services.application_workspace import ApplicationWorkspace
from .services.applications import RecruitmentStatus, ApplicationError
from .services.application_materials import ApplicationPreparationError
from .services.application_working_copies import FinalisationReview
from .services.tasks import TaskState, TaskOutcome


class ApplicationsPanel(QWidget):
    def __init__(self,window):
        super().__init__(window)
        self.window=window; self.phase="idle"; self.enabled=False
        self.service=None; self.service_db=None; self.dirty=True; self.rows=()
        self.current_id=None; self.detail=None; self.review=None; self.revision=0
        self._guidance={}; self._pending_document=None; self._pending_run=None
        self._stage_progress={}; self.generation_result=None
        self._pending_selection_id=None; self._review_source=None; self._render_pending=False
        self._operation_serial=0
        self.active_generation_id=None
        self.queued_review=None
        self._folder_feedback=None
        self.dashboard_ids=None; self.dashboard_label=""; self.dashboard_focus=None
        layout=QVBoxLayout(self); layout.setContentsMargins(4,4,4,4); layout.setSpacing(3)
        self.metrics=label("Applications — not loaded"); self.metrics.setObjectName("section")
        metrics_row=QHBoxLayout(); metrics_row.addWidget(self.metrics,1)
        self.inactive_button=button("Review inactive applications (0)",self.review_inactive,metrics_row)
        self.inactive_button.hide()
        self.dashboard_clear=button("Clear Dashboard selection",self.reset_filters,metrics_row)
        self.dashboard_clear.hide(); layout.addLayout(metrics_row)
        row=QHBoxLayout()
        self.new=QPushButton("Add new"); row.addWidget(self.new)
        self.new_menu=QMenu(self.new); self.new_menu.addAction("Add from existing vacancy",self.choose_vacancy); self.new_menu.addAction("Add job manually",self.create_manual); self.new.setMenu(self.new_menu)
        self.refresh_button=button("Refresh",self.refresh,row)
        self.folder_parent=button("Output folder…",self.choose_folder_parent,row)
        self.search=QLineEdit(); self.search.setPlaceholderText("Search company, position or location"); row.addWidget(self.search,1)
        self.filters_button=QPushButton("Filters"); self.filters_button.setCheckable(True); row.addWidget(self.filters_button)
        self.review_button=QPushButton("Review pane"); self.review_button.setCheckable(True); self.review_button.setChecked(True); row.addWidget(self.review_button)
        layout.addLayout(row)
        self.filters=QWidget(); row=QHBoxLayout(self.filters); row.setContentsMargins(0,0,0,0)
        self.status_filter=combo(("All statuses",*(s.value for s in RecruitmentStatus),"Unresolved","Presumed unsuccessful"))
        self.archive_filter=combo(("Active","Archived","All applications"))
        self.submission_filter=combo(("Any submission","Submitted","Not submitted"))
        self.score=QSpinBox(); self.score.setRange(-1,100); self.score.setSpecialValueText("Any score"); self.score.setValue(-1)
        self.generation_filter=combo(("Any generation","No run","Succeeded","Partial","Failed","Cancelled","Interrupted","Running","Planned"))
        self.doc_filter=combo(("Any documents","Registered documents","Approved documents","No documents"))
        self.interview_filter=combo(("Any interview","Round 1","Round 2","Round 3","Round 4+"))
        for w in (self.status_filter,self.archive_filter,self.submission_filter,self.score,self.generation_filter,self.doc_filter):row.addWidget(w)
        button("Reset",self.reset_filters,row)
        filter_box=QWidget(); filter_layout=QVBoxLayout(filter_box); filter_layout.setContentsMargins(0,0,0,0); filter_layout.setSpacing(2)
        filter_layout.addWidget(self.filters)
        extra=QHBoxLayout(); extra.addWidget(self.interview_filter); extra.addStretch(1); filter_layout.addLayout(extra)
        self.filters=filter_box
        layout.addWidget(self.filters); self.filters.hide(); self.filters_button.toggled.connect(self.filters.setVisible)
        self.split=QSplitter(Qt.Orientation.Vertical)
        self.table=table(("Job title","Company","Application date","Recruitment stage","Interview round","Outcome","Match","Location"))
        for i,width in enumerate((165,115,102,110,94,150,60,90)):self.table.setColumnWidth(i,width)
        self.split.addWidget(self.table)
        self.tabs=QTabWidget(); self.tabs.setDocumentMode(True)
        overview=QWidget(); over=QVBoxLayout(overview); over.setContentsMargins(2,2,2,2)
        row=QHBoxLayout()
        self.open_folder_button=button("Open application folder",self.open_application_folder,row)
        self.open_cv_button=button("Open CV",lambda:self.open_main_output("cv"),row)
        self.open_letter_button=button("Open cover letter",lambda:self.open_main_output("cover_letter"),row)
        self.overview_action=combo(("Begin preparation","Open vacancy URL","Job Database","Matching","Open application folder","Prepare folder / export description","Open job description","Select matching advisory","Inspect historical folder"))
        row.addWidget(self.overview_action,1); button("Go",self.overview_dispatch,row)
        over.addLayout(row)
        self.overview=plain("No application selected. Create a manual application or prepare one from a vacancy.")
        over.addWidget(self.overview,1)
        self.tabs.addTab(overview,"Overview")
        self.preparation=PreparationPane(self); self.tabs.addTab(self.preparation,"Preparation")
        self.documents=DocumentsPane(self); self.tabs.addTab(self.documents,"Documents")
        self.tracking=TrackingPane(self); self.tabs.addTab(self.tracking,"Tracking")
        self.runs=RunsPane(self); self.tabs.addTab(self.runs,"Run history")
        self.split.addWidget(self.tabs); self.split.setStretchFactor(0,2); self.split.setStretchFactor(1,3)
        self.split.setSizes([170,270]); layout.addWidget(self.split,1)
        self.message_label=label("Database backups exclude private application folders.")
        self.message_label.setToolTip("Back up the canonical SQLite database and the entire configured private Applications storage root.")
        layout.addWidget(self.message_label)
        self.review_button.toggled.connect(self.tabs.setVisible)
        self.search.textChanged.connect(self.render)
        for w in (self.status_filter,self.archive_filter,self.submission_filter,self.generation_filter,self.doc_filter,self.interview_filter):
            w.currentIndexChanged.connect(self.render)
        self.score.valueChanged.connect(self.render)
        self.table.itemSelectionChanged.connect(self.selection_changed)
        self.table.cellDoubleClicked.connect(self.edit_table_status)
        self.table.setToolTip("Double-click Recruitment stage, Interview round or Outcome to update recruitment history.")
        self.preparation.changed.connect(self.options_changed)
        self.documents.table.itemSelectionChanged.connect(
            lambda: self.source_selection_changed("document",selected(self.documents.table)))
        self.runs.table.itemSelectionChanged.connect(
            lambda: self.source_selection_changed("run",selected(self.runs.table)))

    def title_text(self):
        return f"{self.detail.record.vacancy.company or 'Unknown'} / {self.detail.record.vacancy.title or 'Unknown'}" if self.detail else "Selected application"

    def message(self,text):
        self.message_label.setText(str(text))
        if not self.window.processing_active:self.window.task_status.setText(str(text))

    def set_actions_enabled(self,enabled):
        self.enabled=enabled and self.phase=="idle"
        for w in (self.new,self.refresh_button,self.folder_parent,self.search,self.filters,self.table,self.inactive_button,self.dashboard_clear):
            w.setEnabled(self.enabled)
        has_detail=self.enabled and self.detail is not None and self.detail.record.id==self.current_id
        self.tabs.setEnabled(has_detail)
        independent=has_detail and self.current_id!=self.active_generation_id
        idle=independent and not self.window.processing_active
        self.tracking.setEnabled(independent)
        self.preparation.setEnabled(idle)
        self.runs.setEnabled(idle)
        self.preparation.preflight.setEnabled(idle and not self.detail.record.archived_at)
        self.preparation.execute.setEnabled(idle and self.review is not None and self.review.plan is not None)
        self.folder_parent.setEnabled(self.enabled and not self.window.processing_active)
        self.inactive_button.setEnabled(self.enabled and not self.window.processing_active)
        self.documents.actions()
        if self.enabled and self._render_pending: QTimer.singleShot(0,self._apply_pending_render)
        if self.detail:
            self.tracking.submit.setEnabled(independent and not self.detail.record.submitted)
            self.tracking.save.setEnabled(independent and self.detail.record.id in self.tracking.drafts)

    def dialog(self,callback,*args,declined=None,require_visible=True,**kwargs):
        """Keep the global task gate closed across a nested modal event loop."""
        w=self.window
        if not w.interaction_available or (require_visible and w.workspace_tabs.currentWidget() is not self):
            return declined
        token=(w.db_path,w.database_generation,self.current_id,selected(self.documents.table),selected(self.runs.table))
        self.phase="confirming"; w.update_actions()
        try:
            answer=callback(*args,**kwargs)
        finally:
            self.phase="idle"; w.update_actions(); w._maybe_close_when_idle()
            QTimer.singleShot(0,w.finish_deferred_processing)
        if (w.closing_after_task or token!=(w.db_path,w.database_generation,self.current_id,selected(self.documents.table),selected(self.runs.table))
                or (require_visible and w.workspace_tabs.currentWidget() is not self)):
            return declined
        return answer

    def _apply_pending_render(self):
        if self._render_pending and self.window.interaction_available:
            self.render()

    def invalidate(self,*,database_replaced=False):
        self.dirty=True; self.invalidate_review("Review again after data refresh.")
        if database_replaced:
            self.dashboard_ids=None; self.dashboard_label=""; self.dashboard_focus=None; self.dashboard_clear.hide()
            self.service=None; self.service_db=None; self.rows=(); self.current_id=None; self.detail=None
            self._guidance.clear(); self.tracking.drafts.clear(); self.clear_detail()
            self.preparation.guidance.blockSignals(True)
            self.preparation.guidance.clear()
            self.preparation.guidance.blockSignals(False)
            self._pending_document=None; self._pending_run=None; self._pending_selection_id=None
            self._stage_progress={}; self.generation_result=None; self._render_pending=False
            self._folder_feedback=None
            self.runs.detail.setPlainText("Select a run to inspect its stages or recover retained output.")
            self.documents.status.setText("Select a document. Integrity is checked on demand.")
            self.metrics.setText("Applications - loading replacement database")
            self.message_label.setText("Database replaced. Review the new application records.")
            fill(self.table,[])

    def perform(self,label_text,work,done,*,cancellable=False,guard=True,detail_callback=None,failure=None,settled=None,
                independent=False,read_only=False,processing=False):
        """Freeze database, selected ID and service identity; all domain work is on QThread."""
        concurrent=self.window.processing_active
        if (not self.window.interaction_available or not self.window._db_available or
                (concurrent and (not independent or (not read_only and self.current_id is not None and
                                                       self.current_id==self.active_generation_id)))):return False
        db=self.window.db_path; root=self.window.project_root; current=self.current_id
        epoch=self.window.database_generation
        self._operation_serial+=1; serial=self._operation_serial
        def progress_received(value):
            if ((processing or self.phase=="working" and serial==self._operation_serial) and
                    epoch==self.window.database_generation and current==self.current_id):
                detail_callback(value)
        # A concurrent workspace must never rebind the generation's mutable service.
        service=self.service if not concurrent and self.service_db==db else None
        factory=self.window.application_workspace_factory
        if processing:self.active_generation_id=current
        else:self.phase="working"
        def operation(context,progress=None):
            s=service or factory(db,root)
            s.bind_application(current)
            value=work(s,context,progress) if detail_callback is not None else work(s,context)
            if isinstance(value,TaskOutcome):
                return TaskOutcome(value.state,(s,value.value),value.error_type,value.error_message)
            return s,value
        def completed(result):
            if processing:self.active_generation_id=None
            else:self.phase="idle"
            if self.window.db_path!=db or self.window.database_generation!=epoch:
                self.window.update_actions();return
            value=None
            if result.value is not None:
                completed_service,value=result.value
                if not concurrent:self.service,self.service_db=completed_service,db
            self.window.update_actions()
            if settled and result.state is TaskState.SUCCEEDED: settled(value)
            if self.window.closing_after_task:
                if value is not None and hasattr(value,"state"): self.message(human(value.state))
                return
            if guard and current!=self.current_id:
                self.dirty=True; self.message("Result retained for the original application; refresh selected record.");return
            if result.state is TaskState.SUCCEEDED or result.value is not None:
                done(value)
            else:
                safe=result.error_message if result.error_type in {"ApplicationError","ApplicationPreparationError","StorageError","ApplicationNotFound"} else None
                self.message(f"{label_text}: {safe or human(result.error_type or result.state)}")
                if failure: failure()
        try:
            self.window.run_background(label_text,operation,None,cancellable=cancellable,result_callback=completed,
                                       detail_callback=progress_received if detail_callback is not None else None,applications=True,silent=False,
                                       independent=independent,processing=processing)
        except RuntimeError:
            self.phase="idle"; self.active_generation_id=None if processing else self.active_generation_id; self.window.update_actions(); return False
        return True

    def refresh(self,*_,identity=None):
        if not self.window.interaction_available:return
        self.dirty=False
        target=identity if identity is not None else self.dashboard_focus if self.dashboard_focus is not None else self.current_id
        self.dashboard_focus=None
        self.invalidate_review("Application data refreshed; review again before execution.")
        def loaded(rows):
            self.rows=rows
            self.render(identity=target,load=False)
            self.selection_changed(force=True)
        def failed():
            self.rows=(); self.current_id=None; self.clear_detail(); fill(self.table,[])
            self.preparation.guidance.blockSignals(True)
            self.preparation.guidance.clear()
            self.preparation.guidance.blockSignals(False)
            self._pending_selection_id=None; self._pending_document=None; self._pending_run=None
            self.metrics.setText("Application summaries unavailable - use Refresh to retry.")
        if not self.perform("Loading application summaries",lambda s,c:s.summaries(),loaded,guard=False,failure=failed,independent=True,read_only=True):
            self.dirty=True

    def reset_filters(self, *, render=True, include_archived=False):
        self.dashboard_ids=None; self.dashboard_label=""; self.dashboard_focus=None; self.dashboard_clear.hide()
        controls=(self.search,self.status_filter,self.archive_filter,self.submission_filter,self.score,
                  self.generation_filter,self.doc_filter,self.interview_filter)
        with ExitStack() as stack:
            for control in controls: stack.enter_context(QSignalBlocker(control))
            self.search.clear(); self.status_filter.setCurrentIndex(0); self.archive_filter.setCurrentIndex(2 if include_archived else 0)
            self.submission_filter.setCurrentIndex(0); self.score.setValue(-1); self.generation_filter.setCurrentIndex(0)
            self.doc_filter.setCurrentIndex(0); self.interview_filter.setCurrentIndex(0)
        if render:self.render()

    def show_dashboard_population(self, ids, label, *, focus=None):
        self.reset_filters(render=False,include_archived=True)
        self.dashboard_ids=frozenset(ids); self.dashboard_label=label; self.dashboard_focus=focus
        self.dashboard_clear.show(); self.dirty=True
        self.render(load=False)

    def render(self,*_,identity=None,load=True):
        if not self.window.interaction_available:
            self._render_pending=True
            return
        self._render_pending=False
        active=[s for s in self.rows if s.application.archived_at is None]
        count=lambda status:sum(s.application.status is status for s in active)
        self.metrics.setText(f"Preparing {count(RecruitmentStatus.PREPARING)}  ·  Ready {count(RecruitmentStatus.READY)}  ·  Submitted {sum(s.application.submitted for s in active)}  ·  "
            f"Interviews / assessments {count(RecruitmentStatus.INTERVIEW)+count(RecruitmentStatus.ASSESSMENT)}  ·  Offers {count(RecruitmentStatus.OFFER)} | Unsettled latest runs {sum(s.latest_run_status in {'planned','running','interrupted'} for s in active)}")
        inactive=[s.recruitment.inactive for s in active if s.recruitment and s.recruitment.inactive]
        self.inactive_button.setText(f"Review inactive applications ({len(inactive)})")
        self.inactive_button.setVisible(bool(inactive))
        filtered=[]; query=self.search.text().strip().casefold()
        if self.dashboard_ids is not None:
            label=self.dashboard_label if self.dashboard_label.startswith("Analytics: ") else f"Dashboard: {self.dashboard_label}"
            self.metrics.setText(f"{label} | {len(self.dashboard_ids)} snapshot applications")
        for row in self.rows:
            a=row.application
            if self.dashboard_ids is not None and a.id not in self.dashboard_ids:continue
            v=a.vacancy; match,score=match_label(a,submission=bool(a.submitted and a.submission_match_json))
            if self.archive_filter.currentIndex()==0 and a.archived_at or self.archive_filter.currentIndex()==1 and not a.archived_at:continue
            recruitment=row.recruitment
            status_filter=self.status_filter.currentText()
            if status_filter=="Unresolved":
                if a.status not in {RecruitmentStatus.APPLIED,RecruitmentStatus.INTERVIEW,RecruitmentStatus.ASSESSMENT}:continue
            elif status_filter=="Presumed unsuccessful":
                if not recruitment or not recruitment.inferred_no_response:continue
            elif self.status_filter.currentIndex() and a.raw_status!=status_filter:continue
            round_filter=self.interview_filter.currentIndex()
            number=recruitment.interview_round if recruitment else None
            if round_filter and (number is None or (number!=round_filter if round_filter<4 else number<4)):continue
            if self.submission_filter.currentIndex()==1 and not a.submitted or self.submission_filter.currentIndex()==2 and a.submitted:continue
            if self.score.value()>=0 and (score is None or score<self.score.value()):continue
            if self.generation_filter.currentIndex() and (row.latest_run_status or "no run")!=self.generation_filter.currentText().casefold():continue
            if self.doc_filter.currentIndex()==1 and not row.published_documents or self.doc_filter.currentIndex()==2 and not row.approved_documents or self.doc_filter.currentIndex()==3 and row.document_count:continue
            if query not in " ".join(str(x or "") for x in (v.company,v.title,v.location,v.country)).casefold():continue
            outcome = ("No response — presumed unsuccessful" if recruitment and recruitment.inferred_no_response else a.raw_status
                       if a.status in {RecruitmentStatus.OFFER,RecruitmentStatus.REJECTED,RecruitmentStatus.WITHDRAWN,RecruitmentStatus.NO_RESPONSE} else "Unresolved" if a.submitted else "Not submitted")
            stage = a.raw_status if a.status not in {RecruitmentStatus.OFFER,RecruitmentStatus.REJECTED,RecruitmentStatus.WITHDRAWN,RecruitmentStatus.NO_RESPONSE} else "Recruitment ended"
            filtered.append((a.id,(v.title or "Unknown",v.company or "Unknown",
                date_cell(a.applied_at) if a.submitted else ("Not recorded",(0,0.0)),
                ("Archived — " if a.archived_at else "")+stage,
                (recruitment.interview_label if recruitment else "—", number or 0),outcome,
                (str(score) if score is not None else "-",score if score is not None else -1),v.location or "-")))
        fill(self.table,filtered,identity=identity if identity is not None else self.current_id)
        if load:self.selection_changed()

    def edit_table_status(self,row,column):
        if column not in (3,4,5) or not self.window.interaction_available:return
        item=self.table.item(row,0)
        if item is None:return
        identity=item.data(Qt.ItemDataRole.UserRole)
        if identity==self.current_id and identity!=self.active_generation_id and self.detail and self.detail.record.id==identity:
            self.tracking.quick_edit()

    def selection_changed(self,*_,force=False):
        identity=selected(self.table)
        if identity==self.current_id and not force:return
        if not self.window.interaction_available:
            # Even programmatic changes cannot change the active operation target.
            self.table.blockSignals(True)
            self.table.clearSelection()
            for i in range(self.table.rowCount()):
                if self.table.item(i,0).data(Qt.ItemDataRole.UserRole) == self.current_id:
                    self.table.selectRow(i)
                    break
            self.table.blockSignals(False)
            return
        old=self.current_id
        if old is not None:self._guidance[old]=self.preparation.guidance.toPlainText()
        if old != identity:
            if self._pending_selection_id!=identity:
                self._pending_document=None; self._pending_run=None; self._pending_selection_id=None
            self.runs.detail.setPlainText("Select a run to inspect its stages or recover retained output.")
            self.documents.status.setText("Select a document. Integrity is checked on demand.")
            self.generation_result=None
            self.message_label.setText("Select an application action." if identity is not None else "No application selected.")
        self.current_id=identity
        self.invalidate_review("Selection changed; review new inputs.")
        self.preparation.guidance.blockSignals(True)
        self.preparation.guidance.setPlainText(self._guidance.get(identity,""))
        self.preparation.guidance.blockSignals(False)
        self.clear_detail()
        if identity is not None:
            self.perform("Loading selected application",lambda s,c:s.detail(identity),self.show_detail,independent=True,read_only=True)
        else:self.window.update_actions()

    def clear_detail(self):
        self.detail=None; self.overview.setPlainText("Select an application. Tracking is available without AI or documents.")
        self.documents.set_rows(()); self.runs.set_rows(()); self.tracking.set_detail(None)

    def show_detail(self,detail):
        if detail.record.id!=self.current_id:return
        self.detail=detail; a=detail.record; v=a.vacancy
        match,_=match_label(a); submission,_=match_label(a,submission=True)
        docs=detail.documents
        recent=detail.events[-5:]
        text=f"{v.company or 'Unknown'} / {v.title or 'Unknown'}\n{v.location or 'Unknown location'} · {v.country or 'Unknown country'}\n"
        status="No response — presumed unsuccessful" if detail.recruitment and detail.recruitment.inferred_no_response else a.raw_status
        text+=f"Status: {status}{' · Archived' if a.archived_at else ''}\nURL: {v.url or 'Not recorded'}\nVacancy snapshot: {human(v.origin)} · version {v.version_id or 'unverified'}\n"
        text+=f"Interview round: {detail.recruitment.interview_label if detail.recruitment else '—'}\nApplication folder: {detail.folder_status}\n"
        text+=f"Preparation match (advisory): {match}\nSubmitted: {a.applied_at or 'Unknown date' if a.submitted else 'Not recorded'}\nSubmission assessment: {submission}\n"
        text+=f"Latest generation: {human(detail.runs[-1].status) if detail.runs else 'No run'}\n"
        for kind in ("cv","cover_letter"):
            registered=[d.document for d in docs if d.document.document_type==kind and d.document.publication_status.value=="published"]
            approved=[d for d in registered if d.approved]
            text+=f"{human(kind)}: {doc_label(registered[-1]) if registered else 'None registered'}; approved: {doc_label(approved[-1]) if approved else 'None'}\n"
        text+="\nRecent activity\n"+"\n".join(f"{e.actual_occurred_at or 'Unknown date'} · {human(e.event_type)}" for e in recent)
        text+="\n\nStored vacancy description\n"+(v.description or "No description. Tracking remains available.")
        self.overview.setPlainText(text)
        pending=self._pending_selection_id==a.id
        self.documents.set_rows(docs,self._pending_document if pending else None)
        self.runs.set_rows(detail.runs,self._pending_run if pending else None,metrics=detail.run_metrics)
        self._pending_document=None; self._pending_run=None; self._pending_selection_id=None
        self.tracking.set_detail(detail)
        if self.queued_review and self.queued_review.application_id==a.id:
            item,self.queued_review=self.queued_review,None
            if not a.archived_at:
                self.preparation.mode.setCurrentIndex(1 if item.mode=='Quick' else 0)
                self.tabs.setCurrentWidget(self.preparation)
                self.window.cancel_review(item)
                self.message("Queued review ready. Review the current inputs; no paid request has been authorised.")
            else:self.message("Queued review requires attention: application is archived.")
        if self._folder_feedback and self._folder_feedback[0]==a.id:
            self.message(self._folder_feedback[1])
            self._folder_feedback=None
        self.window.update_actions()
        if self.documents.tabs.currentIndex()==1:
            epoch=self.window.database_generation
            QTimer.singleShot(0,lambda: self.documents.load_copies() if
                self.window.database_generation==epoch and self.current_id==a.id else None)

    def refresh_after(self,message,*,identity=None,document=None,run=None):
        self.message(message); self._pending_document=document; self._pending_run=run
        self._pending_selection_id=identity if identity is not None else self.current_id
        self.window._workspace_dirty=True; self.window._matching_dirty=True
        self.window.dashboard_panel.invalidate()
        self.window.analytics_panel.invalidate()
        if identity is not None:
            self.dashboard_ids=None; self.dashboard_label=""; self.dashboard_clear.hide()
            self.search.blockSignals(True);self.search.clear();self.search.blockSignals(False)
            for w in (self.status_filter,self.archive_filter,self.submission_filter,self.generation_filter,self.doc_filter,self.interview_filter):
                w.blockSignals(True); w.setCurrentIndex(0 if w is not self.archive_filter else 2); w.blockSignals(False)
            self.score.blockSignals(True);self.score.setValue(-1);self.score.blockSignals(False)
        self.refresh(identity=identity)

    def create_manual(self):
        fields=[QLineEdit() for _ in range(5)]
        desc=plain(editable=True);desc.setMaximumHeight(100)
        notes=plain(editable=True);notes.setMaximumHeight(70)
        names=("Company (required)","Position (required)","Location","Country","Vacancy URL")
        if not self.dialog(form_dialog,self,"New manual application",list(zip(names,fields))+[("Description (optional)",desc),("Initial notes",notes)],
                hint="Tracking requires only company and position; AI generation needs sufficient vacancy information.",accept="Create"):return
        company,title,loc,country,url=[w.text().strip() for w in fields]
        values=dict(company=company,title=title,location=loc or None,country=country or None,url=url or None,
                    description=desc.toPlainText().strip() or None,notes=notes.toPlainText() or None)
        self.perform("Creating manual application",lambda s,c:s.create_manual(**values),self._vacancy_created,guard=False,independent=True,read_only=True)

    def choose_vacancy(self):
        def loaded(choices):
            labels=[f"{v.snapshot.company or 'Unknown'} · {v.snapshot.title or 'Unknown'} · #{v.job_id}" for v in choices]
            if not labels:self.message("No canonical vacancies available.");return
            name,ok=self.dialog(QInputDialog.getItem,self,"Select canonical vacancy","Vacancy",labels,0,True,declined=("",False))
            if ok and name in labels:self.open_vacancy(choices[labels.index(name)].job_id)
        self.perform("Loading vacancy choices",lambda s,c:s.vacancy_choices(),loaded,guard=False,independent=True,read_only=True)

    def open_vacancy(self,job_id,provenance=None):
        self.perform("Reviewing canonical vacancy",lambda s,c:s.vacancy_review(job_id,provenance),
                     self.vacancy_reviewed,guard=False,independent=True,read_only=True)

    def vacancy_reviewed(self,review):
        v=review.snapshot; d=review.assessment
        choices=["Create separate application" if review.existing else "Create application"]
        ids=[None]
        for x in review.existing:
            a=x.application; choices.append(f"Open existing #{a.id} · {a.raw_status}"+(" · Archived" if a.archived_at else ""));ids.append(a.id)
        choice=combo(tuple(choices))
        if review.existing:choice.setCurrentIndex(1)
        advisory=QCheckBox("Retain displayed matching assessment as advisory"); advisory.setEnabled(d.score is not None); advisory.setChecked(d.score is not None)
        if not self.dialog(form_dialog,self,"Review vacancy before application",[("Vacancy",label(f"{v.company} / {v.title}\n{v.location or 'Unknown'} · {v.country or 'Unknown'}\n{v.url or 'No URL'}")),
            ("Snapshot",label(f"{human(v.origin)} · version {v.version_id or 'unverified'}")),
            ("Matching",label(f"{d.score_text} · {d.level} · {d.status} · {d.freshness}")),("Action",choice),("",advisory)],
            hint="Existing applications remain independent. Matching is advisory; rejected, unmatched and low-score vacancies may be prepared.",accept="Continue"):return
        existing=ids[choice.currentIndex()]
        if existing is not None:self.refresh_after("Opening existing application",identity=existing);return
        use=advisory.isChecked()
        self.perform("Creating application from reviewed vacancy",lambda s,c:s.create_vacancy(review,use_assessment=use),
                     self._vacancy_created,guard=False,independent=True,read_only=True)

    def _vacancy_created(self,result):
        message="Application record created. "+result.folder.detail
        if result.folder.code=="partial":
            message+=" Select Prepare folder / export description to retry; do not create another record."
        self._folder_feedback=(result.record.id,message)
        self.refresh_after(message,identity=result.record.id)

    def overview_dispatch(self):
        if not self.detail:return
        a=self.detail.record; action=self.overview_action.currentText(); identity=a.id
        if action=="Begin preparation":self.tabs.setCurrentWidget(self.preparation)
        elif action=="Open vacancy URL":
            url=QUrl(a.vacancy.url or "")
            if url.scheme() in {"http","https"} and url.host():QDesktopServices.openUrl(url)
            else:self.message("No supported vacancy URL recorded.")
        elif action=="Job Database":
            if a.job_id:self.window.open_job_from_issue(a.job_id)
            else:self.message("Manual application has no linked vacancy.")
        elif action=="Matching":
            if a.job_id:self.window.open_matching_selection((a.job_id,))
            else:self.message("Manual application has no linked vacancy.")
        elif action=="Open application folder":self.open_application_folder()
        elif action=="Prepare folder / export description":
            self.perform("Preparing existing application's folder",lambda s,c:s.prepare_folder(identity),
                         lambda result:self.refresh_after(result.detail,identity=identity))
        elif action=="Open job description":
            self.perform("Opening original job description",lambda s,c:s.open_description(identity),self.documents.launch_result)
        elif action=="Inspect historical folder":self.documents.inspect_historical_folder()
        elif action=="Select matching advisory":
            if not a.job_id:self.message("No linked vacancy.");return
            def history(attempts):
                options=[x for x in attempts if hasattr(x.result,"match_score")]
                names=["No matching advisory"]+[f"#{x.attempt_id} · {x.result.match_score} · {human(x.origin)} · {x.run_at}" for x in options]
                entry,ok=self.dialog(QInputDialog.getItem,self,"Select preparation advisory","Assessment (historical selection retained)",names,0,False,declined=("",False))
                if ok:
                    index=names.index(entry); aid=options[index-1].attempt_id if index else None
                    self.perform("Recording preparation advisory",lambda s,c:s.apps.set_preparation_assessment(identity,aid),
                                 lambda _:self.refresh_after("Preparation advisory updated"))
            self.perform("Loading matching history",lambda s,c:s.apps.matching.get_history(a.job_id),history)

    def open_application_folder(self):
        if not self.detail:return
        identity=self.detail.record.id
        def opened(result):
            if result.launched:self.documents.launch_result(result)
            else:self.message("Application folder unavailable. Use Prepare folder / export description to retry from this record.")
        self.perform("Opening managed application folder",lambda s,c:s.external.open_application_folder(identity),opened,independent=True,read_only=True)

    def open_main_output(self,kind):
        if not self.detail:return
        identity=self.detail.record.id
        self.perform("Opening editable document",lambda s,c:s.open_main_output(identity,kind),self.documents.launch_result,
                     independent=True,read_only=True)

    def choose_folder_parent(self):
        def choose(current):
            path=self.dialog(QFileDialog.getExistingDirectory,self,"Choose application output folder",str(current),declined="")
            if path:
                self.perform("Saving private folder preference",lambda s,c:s.folders.save_parent(path),
                             lambda _:self.message("Output folder saved for new applications. Existing application locations are unchanged."),guard=False)
        def get_parent(service,context):
            try:return service.folders.preferred_parent()
            except ApplicationError:return service.folders.default
        self.perform("Reading application folder preference",get_parent,choose,guard=False)

    def review_inactive(self, *, ids=None):
        selected_ids=None if ids is None else frozenset(ids)
        candidates=tuple(row.recruitment.inactive for row in self.rows if row.recruitment and row.recruitment.inactive
                         and (selected_ids is None or row.application.id in selected_ids))
        if not candidates:return
        listing=QListWidget(); listing.setMinimumHeight(180); listing.setMaximumHeight(320)
        for item in candidates:
            line=QListWidgetItem(f"{item.company or 'Unknown'} / {item.title or 'Unknown'} — last activity {item.last_activity}")
            line.setCheckState(Qt.CheckState.Checked); listing.addItem(line)
        if not self.dialog(form_dialog,self,"Review inactive applications",[("Include",listing)],
                hint="Uncheck any application to keep active. Selected applications will be marked No response — presumed unsuccessful, not employer rejection.",
                accept="Apply selected inferred outcomes"):return
        selected_items=tuple(item for i,item in enumerate(candidates) if listing.item(i).checkState()==Qt.CheckState.Checked)
        if selected_items:
            self.perform("Rechecking and recording inferred outcomes",lambda s,c:s.apps.apply_inactivity(selected_items),
                         lambda result:self.refresh_after(f"Recorded {len(result[0])} presumed unsuccessful; skipped {len(result[1])} changed records."),guard=False)

    def options_changed(self):
        if self.current_id is not None:self._guidance[self.current_id]=self.preparation.guidance.toPlainText()
        self.invalidate_review("Preparation selections changed. Review readiness again.")
        self.window.update_actions()

    def invalidate_review(self,reason):
        self.revision+=1;self.review=None; self._review_source=None
        self.preparation.review_view.setPlainText(reason)
        self.preparation.execute.setEnabled(False)

    def source_selection_changed(self,kind,identity):
        if self._review_source is not None and self._review_source[0]==kind and self._review_source[1]!=identity:
            self.invalidate_review("Run or document source changed; review again.")

    def _can_prepare(self):
        return bool(self.detail and self.detail.record.id==self.current_id and
                    not self.detail.record.archived_at and not self.window.busy and not self.window.closing_after_task)

    def _review_loaded(self,review,identity,revision):
        if identity!=self.current_id or revision!=self.revision:return
        self.review=review
        self.preparation.review_view.setPlainText(review_text(review))
        self.tabs.setCurrentWidget(self.preparation)
        self.window.update_actions()

    def prepare(self):
        if not self._can_prepare():return
        try:options=self.preparation.options()
        except (ValueError,TypeError):
            self.message("Invalid preparation settings.");return
        identity=self.current_id
        self.invalidate_review("Reviewing selected inputs and readiness…"); revision=self.revision
        def preflight(s,c):
            s.prepare_generation_folder(identity)
            return s.preflight(identity,options)
        self.perform("Preparing output folder and reviewing generation plan",preflight,
                     lambda r:self._review_loaded(r,identity,revision),cancellable=True)

    def prepare_resume(self,run_id,*,current=False,force=False):
        identity=self.current_id
        if not self._can_prepare():return
        try:options=self.preparation.options() if current else None
        except (ValueError,TypeError):self.message("Invalid preparation settings.");return
        self.invalidate_review("Reviewing retained dependencies…");revision=self.revision
        self._review_source=("run",run_id)
        self.perform("Read-only linked resume preflight",lambda s,c:s.resume_preflight(identity,run_id,options=options,force=force),
                     lambda r:self._review_loaded(r,identity,revision),cancellable=True)

    def prepare_finalisation(self,document_id):
        identity=self.current_id
        if not self._can_prepare():return
        try:options=self.preparation.options()
        except (ValueError,TypeError):self.message("Invalid finalisation configuration.");return
        self.invalidate_review("Reviewing registered annotated source…");revision=self.revision
        self._review_source=("document",document_id)
        self.perform("Read-only P10 preflight",lambda s,c:s.working.finalisation_preflight(identity,document_id,options),
                     lambda r:self._review_loaded(r,identity,revision),cancellable=True)

    def confirm_plan(self,review,registration):
        plan=review.plan
        text=self.title_text()+"\n"+review_text(review)+"\n\n"+("Create editable CV and cover-letter files where available; existing edits are preserved." if registration else "Document registration remains a separate explicit action.")
        text+="\nNo automatic approval or submission."
        paid=plan.logical_requests>0
        return confirm(self,"Authorise paid AI generation" if paid else "Confirm local linked run",text,
            "Authorise exact plan" if paid else "Create linked run",
            checkbox="Use exact confirmed frozen annotated content even if its registered file has changed" if isinstance(review,FinalisationReview) else None)

    def confirm_execution(self):
        if self.review is None or self.review.plan is None or self.window.busy:return
        review=self.review; plan=review.plan; identity=self.current_id; revision=self.revision
        if (not self._can_prepare() or plan.snapshot.application_id!=identity
                or plan.snapshot.storage_key!=self.detail.record.storage_key):return
        registration=True
        answer=self.dialog(self.confirm_plan,review,registration,declined=False)
        approved,frozen=answer if isinstance(answer,tuple) else (answer,False)
        if not approved or self.window.closing_after_task:
            self.invalidate_review("Confirmation declined. No request or durable run started.");self.window.update_actions();return
        if self.review is not review or identity!=self.current_id or revision!=self.revision:return
        self.review=None;self._stage_progress={}
        def work(s,ctx,progress):
            verification_identity=s.begin_verification(plan)
            if isinstance(review,FinalisationReview):
                auth=s.working.authorise_finalisation(review,confirmed=True)
                result=s.working.execute_finalisation(review,auth,use_confirmed_frozen=frozen,context=ctx,progress_callback=progress)
            else:
                auth=s.generation.authorise(plan,confirmed=True)
                result=s.generation.execute(plan,auth,context=ctx,progress_callback=progress)
            s.finish_verification(verification_identity,result)
            package=None;issue=None
            if registration and result.durable and not ctx.cancellation_requested:
                try:package=s.publish_generated(identity,result.execution_id)
                except (ValueError,OSError):issue="Document registration unavailable; retained generation history can be reviewed."
            actual=result.state.value
            status=TaskState.CANCELLED if actual=="cancelled" else (TaskState.SUCCEEDED if actual=="succeeded" else TaskState.FAILED)
            return TaskOutcome(status,(result,package,issue))
        def done(data):
            self.window.mark_readiness_dirty()
            result,package,issue=data
            if self.current_id!=identity:
                message = f"Generation for application #{identity}: {human(result.state)}; select it to inspect documents."
                if package and package.issues: message += " " + "; ".join(package.issues)
                if issue: message += " " + issue
                self.refresh_after(message)
                return
            self.generation_result=result
            text=run_result_text(result)
            if package:
                text+=f"\nRegistered {len(package.registration.documents)} document versions; {'application documents ready' if package.ready else 'review output publication'}"
                if package.issues:text+='\n'+'\n'.join(package.issues)
            if issue:text+="\n"+issue
            self.runs.detail.setPlainText(text);self.tabs.setCurrentWidget(self.documents if package and package.registration.documents else self.runs)
            summary='Application documents ready' if package and package.ready else 'Generation '+human(result.state)+' - '+('review Documents / Run history' if package else 'review Run history to recover outputs')
            if package and package.issues:summary+=': '+'; '.join(package.issues)
            self.refresh_after(summary,run=result.execution_id,document=package.registration.review_letter_id if package else None)
        self.perform("Executing explicitly authorised generation",work,done,cancellable=True,detail_callback=self.show_progress,processing=True,guard=False)

    def show_progress(self,p):
        if self.active_generation_id!=self.current_id:return
        self._stage_progress[p.stage]=p
        lines=[f"{s.stage} · {STAGES.get(s.stage,s.stage)} · {human(s.state)} · {human(s.action)} · attempt {s.attempt}" for s in self._stage_progress.values()]
        self.preparation.review_view.setPlainText(f"Stages completed {p.completed_stages}/{p.planned_stages}\n"+"\n".join(lines)+"\n\n"+usage_text(p.usage))
