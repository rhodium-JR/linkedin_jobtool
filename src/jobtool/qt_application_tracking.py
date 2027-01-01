"""Explicit recruitment lifecycle and notes; historical records remain canonical."""
from __future__ import annotations

from datetime import date
import json
from PySide6.QtCore import Qt
from PySide6.QtWidgets import (QCheckBox, QHBoxLayout, QLineEdit, QListWidget, QListWidgetItem, QSpinBox,
    QVBoxLayout, QWidget)

from .qt_application_views import (button, combo, label, table, fill, selected, doc_label, lineage_label,
    date_cell, human, confirm, form_dialog, text_dialog, plain, meta, match_label, ID)
from .services.applications import RecruitmentStatus, RECRUITMENT_EVENTS, EventType
from .services.recruitment_progress import INTERVIEWS, ACTIVITY, event_rounds
from .services.application_generation import PublicationStatus


class TrackingPane(QWidget):
    def __init__(self,panel):
        super().__init__()
        self.panel=panel; self.record=None; self.events=(); self.docs=(); self.drafts={}
        layout=QVBoxLayout(self); layout.setContentsMargins(2,2,2,2)
        row=QHBoxLayout()
        self.submit=button("Record submission",self.submission,row)
        self.action=combo(("Recruitment event","Correct interview round","Change status","Correct status","Correct submission","Reverse false submission","Archive / restore"))
        row.addWidget(self.action,1); button("Go",self.dispatch,row)
        layout.addLayout(row)
        self.history=table(("Event","Occurred","Recorded","Status","Reference","Note"))
        for col,width in enumerate((140,100,100,125,95,160)): self.history.setColumnWidth(col,width)
        layout.addWidget(self.history,1)
        self.history.cellDoubleClicked.connect(lambda *_:self.event_detail())
        row=QHBoxLayout()
        self.notes=plain(editable=True); self.notes.setMaximumHeight(65); self.notes.setPlaceholderText("Application notes (not sent to AI)")
        row.addWidget(self.notes,1)
        self.save=button("Save notes",self.save_notes,row)
        layout.addLayout(row)
        self.note_status=label(""); layout.addWidget(self.note_status)
        self.notes.textChanged.connect(self.notes_changed)

    def set_detail(self,detail):
        self.record=detail.record if detail else None
        self.docs=detail.documents if detail else (); self.events=detail.events if detail else ()
        self.notes.blockSignals(True)
        self.notes.setPlainText(self.drafts.get(self.record.id,self.record.notes or "") if self.record else "")
        self.notes.blockSignals(False)
        self.notes_changed()
        rounds=event_rounds([{"id":e.id,"event_type":e.event_type,"metadata_json":e.metadata_json} for e in self.events])
        fill(self.history,[(e.id,(human(e.event_type),date_cell(e.actual_occurred_at),date_cell(e.recorded_at),
             f"{e.previous_status or '-'} → {e.new_status or '-'}",
             (f"Round {rounds[e.id] or 'unknown'}" if e.id in rounds else
              f"Doc #{e.document_id}" if e.document_id else (e.generation_run_id or "-")),e.note or "-")) for e in self.events])
        self.submit.setEnabled(bool(self.record and not self.record.submitted))

    def notes_changed(self):
        if not self.record:
            self.note_status.clear(); self.save.setEnabled(False); return
        value=self.notes.toPlainText()
        if value!=(self.record.notes or ""):
            self.drafts[self.record.id]=value; self.note_status.setText("Unsaved notes — retained in this session until saved.")
        else:
            self.drafts.pop(self.record.id,None); self.note_status.setText("Notes saved")
        self.save.setEnabled(self.record.id in self.drafts)

    def save_notes(self):
        if not self.record:return
        identity=self.record.id; value=self.notes.toPlainText()
        def settled(_):
            if self.drafts.get(identity)==value:
                self.drafts.pop(identity,None)
        self.panel.perform("Saving application notes",lambda s,c:s.apps.update_notes(identity,value or None),
                           lambda _:self.panel.refresh_after("Notes saved"),settled=settled,independent=True)

    def close_check(self):
        return not self.drafts or confirm(self,"Unsaved application notes",
            f"{len(self.drafts)} application(s) have unsaved notes. Cancel to return and save them, or explicitly discard.",
            "Discard unsaved notes")

    def event_detail(self):
        event=next((x for x in self.events if x.id==selected(self.history)),None)
        if event:
            self.panel.dialog(text_dialog,self,"Recorded recruitment history",f"{human(event.event_type)}\nOccurred: {event.actual_occurred_at or 'Unknown'}\n"
                f"Recorded: {event.recorded_at or 'Unknown'}\n{event.previous_status or '—'} → {event.new_status or '—'}\n"
                f"Note: {event.note or '—'}\nDocument #{event.document_id or '—'}\nRun: {event.generation_run_id or '—'}\n\n"
                +json.dumps(meta(event.metadata_json),indent=2,ensure_ascii=False))

    def quick_edit(self):
        """The table shortcut uses the same canonical lifecycle transitions."""
        if not self.record:return
        record=self.record;p=self.panel;identity=record.id
        events=(('Response received / reopen',EventType.RESPONSE),('Interview scheduled',EventType.INTERVIEW_SCHEDULED),
                ('Interview completed',EventType.INTERVIEW_COMPLETED),('Assessment scheduled',EventType.ASSESSMENT_SCHEDULED),
                ('Assessment completed',EventType.ASSESSMENT_COMPLETED),('Offer received',EventType.OFFER),
                ('Employer rejection received',EventType.REJECTION),('Withdrawn',EventType.WITHDRAWAL),
                ('No response (not employer rejection)',EventType.NO_RESPONSE)) if record.submitted else (
                ('Preparing',RecruitmentStatus.PREPARING),('Ready to submit',RecruitmentStatus.READY),('Record actual submission',None))
        choices=combo(tuple(label for label,_ in events)+('Correct previous status…',))
        day=QLineEdit(date.today().isoformat());note=QLineEdit()
        number=QSpinBox();number.setRange(0,999);number.setSpecialValueText('Unknown round')
        def update():
            i=choices.currentIndex();event=events[i][1] if i<len(events) else None
            number.setEnabled(isinstance(event,EventType) and event.value in INTERVIEWS)
        choices.currentIndexChanged.connect(update);update()
        if not p.dialog(form_dialog,self,'Update application status',[("Action",choices),("Actual date (YYYY-MM-DD)",day),
                       ("Interview round",number),("Optional note",note)],
                       hint='Record only events that actually occurred. Submission and historical corrections have separate confirmations.',accept='Save'):return
        index=choices.currentIndex()
        if index==len(events):
            self.action.setCurrentText('Correct status');self.dispatch();return
        target=events[index][1]
        if target is None:self.submission();return
        actual=day.text().strip() or None;text=note.text().strip() or None
        if isinstance(target,EventType):
            round_number=(number.value() or None) if target.value in INTERVIEWS else None
            work=lambda s,c:s.apps.record_recruitment_event(identity,target,occurred_at=actual,note=text,interview_round=round_number)
        else:work=lambda s,c:s.apps.change_status(identity,target,occurred_at=actual,note=text)
        p.perform('Updating application status',work,lambda _:p.refresh_after('Recruitment history updated'),independent=True)

    def submission(self,*,correction=False):
        if not self.record:return
        r=self.record; identity=r.id
        when=QLineEdit(r.applied_at or ("" if correction else date.today().isoformat()))
        when.setPlaceholderText("YYYY-MM-DD or timezone-aware ISO timestamp")
        unknown=QCheckBox("Historical date genuinely unknown"); unknown.setChecked(correction and not r.applied_at)
        unknown.toggled.connect(lambda checked:when.setEnabled(not checked)); when.setEnabled(not unknown.isChecked())
        docs=QListWidget(); docs.setMaximumHeight(140)
        for row in self.docs:
            d=row.document
            if d.publication_status not in {PublicationStatus.PUBLISHED,PublicationStatus.HISTORICAL,PublicationStatus.UNVERIFIED}:continue
            item=QListWidgetItem(f"{doc_label(d)} · {'Approved' if d.approved else 'Not approved'} · {human(d.publication_status)} · {lineage_label(d,self.docs)}")
            item.setData(ID,d.id); item.setCheckState(Qt.CheckState.Checked if correction and row.submitted else Qt.CheckState.Unchecked)
            docs.addItem(item)
        note=QLineEdit(); note.setPlaceholderText("Required correction reason" if correction else "Optional note")
        match=QCheckBox("Retain selected preparation assessment at submission")
        match.setEnabled(bool(r.preparation_match_json)); match.setChecked(False)
        fields=[("Date",when),("",unknown),("Exactly submitted versions (optional)",docs),("Reason / note",note)]
        if not correction: fields.append(("Matching",match))
        if not self.panel.dialog(form_dialog,self,"Correct submission history" if correction else "Record actual submission",fields,
            hint="Record only a submission that actually happened. No documents are required for historical tracking. Nothing is sent to the employer.",
            accept="Review selected references"):return
        actual=None if unknown.isChecked() else when.text().strip()
        if actual=="" or correction and not note.text().strip():
            self.panel.message("Supply an actual date (or explicit unknown historical date) and a correction reason when applicable.");return
        ids=tuple(docs.item(i).data(ID) for i in range(docs.count()) if docs.item(i).checkState()==Qt.CheckState.Checked)
        assessment=meta(r.preparation_match_json).get("assessment_id") if match.isChecked() else None
        note_text=note.text().strip() or None
        def inspected(reports):
            info="\n".join(f"{doc_label(x.document)}: {human(x.integrity)}" + ("; "+", ".join(human(f) for f in x.findings) if x.findings else "") for x in reports)
            message=f"Application #{identity} · {actual or 'Unknown historical date'}\n{info or 'No submitted documents recorded.'}\n"
            message+=("Any integrity or annotation warnings are historical observations, not verification of the bytes actually submitted. "
                      "Confirm the exact historical references; nothing is sent.")
            if self.panel.dialog(confirm,self,"Confirm actual submission correction" if correction else "Confirm actual submission",message,
                       "Record correction" if correction else "Record submission"):
                work=(lambda s,c:s.apps.correct_submission(identity,actual,reason=note_text,historical_unknown=actual is None,document_ids=ids)) if correction else (
                      lambda s,c:s.apps.record_submission(identity,actual,historical_unknown=actual is None,assessment_id=assessment,document_ids=ids,note=note_text))
                self.panel.perform("Recording recruitment history",work,lambda _:self.panel.refresh_after("Submission history recorded"),independent=True)
        self.panel.perform("Inspecting selected submission references",lambda s,c:tuple(s.documents.inspect(identity,d) for d in ids),inspected,independent=True)

    def dispatch(self):
        if not self.record:return
        r=self.record; identity=r.id; action=self.action.currentText(); p=self.panel
        if action=="Recruitment event":
            if not r.submitted:p.message("Record actual submission before recruitment events.");return
            events=tuple(RECRUITMENT_EVENTS); choices=combo(tuple(human(e) for e in events))
            day=QLineEdit(date.today().isoformat()); note=QLineEdit()
            number=QSpinBox(); number.setRange(0,999); number.setSpecialValueText("Unknown round")
            ongoing=QCheckBox("Recruitment explicitly ongoing")
            def update():
                event=events[choices.currentIndex()]
                number.setEnabled(event.value in INTERVIEWS)
                ongoing.setEnabled(event.value in ACTIVITY)
            choices.currentIndexChanged.connect(update); update()
            if self.panel.dialog(form_dialog,self,"Record recruitment event",[
                    ("Event",choices),("Actual date (blank = unknown)",day),("Note",note),
                    ("Interview round",number),("",ongoing)],
                    hint="For a scheduled interview use its appointment date. Record the same round when rescheduling or completing it.",accept="Record"):
                e=events[choices.currentIndex()]; actual=day.text().strip() or None; text=note.text().strip() or None
                round_number=(number.value() or None) if e.value in INTERVIEWS else None
                active=ongoing.isChecked() and e.value in ACTIVITY
                p.perform("Recording recruitment event",lambda s,c:s.apps.record_recruitment_event(identity,e,occurred_at=actual,note=text,
                    interview_round=round_number,ongoing=active),lambda _:p.refresh_after("Recruitment event recorded"),independent=True)
        elif action=="Correct interview round":
            event=next((e for e in self.events if e.id==selected(self.history) and e.event_type in INTERVIEWS),None)
            if event is None:p.message("Select an original scheduled or completed interview event to correct.");return
            rounds=event_rounds([{"id":e.id,"event_type":e.event_type,"metadata_json":e.metadata_json} for e in self.events])
            number=QSpinBox();number.setRange(0,999);number.setSpecialValueText("Unknown round");number.setValue(rounds.get(event.id) or 0)
            reason=QLineEdit()
            if p.dialog(form_dialog,self,"Correct interview round",[("Corrected round",number),("Required reason",reason)],
                    hint="Original interview and earlier corrections remain in recruitment history.",accept="Record correction"):
                value=number.value() or None; text=reason.text().strip()
                p.perform("Recording round correction",lambda s,c:s.apps.correct_interview_round(identity,event.id,value,reason=text),
                          lambda _:p.refresh_after("Interview round correction recorded"),independent=True)
        elif action in {"Change status","Correct status"}:
            correction=action=="Correct status"
            statuses=tuple(RecruitmentStatus); choices=combo(tuple(x.value for x in statuses))
            choices.setCurrentText(r.raw_status); day=QLineEdit(date.today().isoformat()); note=QLineEdit()
            if self.panel.dialog(form_dialog,self,action,[("Status",choices),("Actual date",day),("Reason" if correction else "Note",note)],accept="Record"):
                status=statuses[choices.currentIndex()]; actual=day.text().strip() or None; text=note.text().strip() or None
                if correction and not self.panel.dialog(confirm,self,"Confirm correction","The original history remains. Append this correction?","Record correction"):return
                p.perform("Recording status",lambda s,c:s.apps.change_status(identity,status,occurred_at=actual,note=text,correction=correction),lambda _:p.refresh_after("Status recorded"),independent=True)
        elif action=="Correct submission": self.submission(correction=True)
        elif action=="Reverse false submission":
            note=QLineEdit()
            if self.panel.dialog(form_dialog,self,"Reverse falsely recorded submission",[("Required reason",note)],hint="Preserves original history.",accept="Review reversal") and self.panel.dialog(confirm,self,"Confirm reversal","Clear the current submission while retaining historical events?","Reverse"):
                reason=note.text().strip()
                p.perform("Reversing erroneous submission",lambda s,c:s.apps.correct_submission(identity,None,reason=reason,reverse=True),lambda _:p.refresh_after("Submission reversed"),independent=True)
        elif action=="Archive / restore":
            archived=r.archived_at is None
            if self.panel.dialog(confirm,self,"Archive or restore application",("Archive" if archived else "Restore")+f" application #{identity}? All history and documents are retained.","Archive" if archived else "Restore"):
                p.perform("Updating archive visibility",lambda s,c:s.apps.set_archived(identity,archived),lambda _:p.refresh_after("Application archived" if archived else "Application restored"),independent=True)
