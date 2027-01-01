"""Document and working-copy workflows delegated to Phase 6E services."""
from __future__ import annotations

import json
from pathlib import Path
from PySide6.QtWidgets import (QCheckBox, QFileDialog, QHBoxLayout, QInputDialog, QLineEdit,
    QSpinBox, QTabWidget, QVBoxLayout, QWidget)

from .qt_application_views import (button, combo, label, table, fill, selected, doc_label, lineage_label,
    date_cell, human, confirm, form_dialog, text_dialog, meta)
from .services.application_documents import Integrity, document_metadata
from .services.application_compilation import CompilerSettings
from .services.application_external import EditorSettings
from .services.application_generation import PublicationStatus


class DocumentsPane(QWidget):
    def __init__(self, panel):
        super().__init__()
        self.panel = panel
        self.rows = (); self.copies = (); self.inspections = {}
        outer = QVBoxLayout(self); outer.setContentsMargins(2,2,2,2)
        self.tabs = QTabWidget(); outer.addWidget(self.tabs,1)
        versions = QWidget(); layout = QVBoxLayout(versions); layout.setContentsMargins(2,2,2,2)
        row = QHBoxLayout()
        self.filter = combo(("All versions","CV","Cover letter","LaTeX","PDF","Approved","Historical"))
        self.action = combo(())
        row.addWidget(self.filter); row.addWidget(self.action,1)
        self.go = button("Go",self.dispatch,row)
        self.import_button=button("Import…",self.import_document,row); self.recovery_button=button("Recovery…",self.recovery,row)
        layout.addLayout(row)
        self.table = table(("Document","Role","Origin","Created","Registered","Approval","Publication","Integrity","Source","Submitted"))
        for i,width in enumerate((125,90,75,105,105,82,95,115,130,90)): self.table.setColumnWidth(i,width)
        layout.addWidget(self.table,1)
        self.status = label("Select a document. Integrity is checked on demand.")
        layout.addWidget(self.status)
        self.tabs.addTab(versions,"Versions")
        working = QWidget(); layout = QVBoxLayout(working); layout.setContentsMargins(2,2,2,2)
        row = QHBoxLayout()
        button("Refresh copies",self.load_copies,row)
        self.copy_action = combo(("Open in editor","Register edits","Register annotated letter"))
        row.addWidget(self.copy_action,1); button("Go",self.dispatch_copy,row)
        layout.addLayout(row)
        self.copy_table = table(("Source","Working identity","Created","Change state"))
        layout.addWidget(self.copy_table,1)
        layout.addWidget(label("Edit working copies, not registered sources. Review red CV changes individually before registering."))
        self.tabs.addTab(working,"Working copies")
        self.filter.currentIndexChanged.connect(self.render)
        self.table.itemSelectionChanged.connect(self.selection_changed)
        self.tabs.currentChanged.connect(lambda index: self.load_copies() if index==1 and not self.panel.window.busy else None)

    def set_rows(self, rows, identity=None):
        self.rows=rows; self.inspections.clear(); self.copies=()
        self.copy_table.setRowCount(0); self.render(identity=identity)

    def render(self,*_,identity=None):
        choice=self.filter.currentText()
        rows=[]
        for r in self.rows:
            d=r.document
            if (choice=="CV" and d.document_type!="cv" or choice=="Cover letter" and d.document_type!="cover_letter"
                    or choice=="LaTeX" and d.file_format!="tex" or choice=="PDF" and d.file_format!="pdf"
                    or choice=="Approved" and not d.approved or choice=="Historical" and d.origin not in {"imported","legacy_unknown"}):
                continue
            integrity=self.inspections.get(d.id)
            state=human(integrity.integrity) + " (last check)" if integrity else (
                "Not inspected" if d.publication_status is PublicationStatus.PUBLISHED else human(d.publication_status))
            source=lineage_label(d,self.rows)
            if r.pdf_matches_latest_source is False: source += " (earlier)"
            rows.append((d.id,(doc_label(d),human(d.role),human(d.origin),date_cell(d.actual_created_at),date_cell(d.registered_at),
                              "Approved" if d.approved else "Not approved",human(d.publication_status),state,source,"Referenced" if r.submitted else "Not recorded")))
        fill(self.table,rows,identity=identity); self.actions()
        self.panel.source_selection_changed("document",selected(self.table))

    def chosen(self):
        return next((r.document for r in self.rows if r.document.id==selected(self.table)),None)

    def selection_changed(self):
        d=self.chosen()
        report=self.inspections.get(d.id) if d else None
        self.status.setText(f"{doc_label(d)}: {human(report.integrity)} (last check)" if report else
                            "Select a document. Integrity is checked on demand." if not d else
                            f"{doc_label(d)}: integrity not inspected.")
        self.actions()

    def actions(self,*_):
        d=self.chosen(); old=self.action.currentText()
        self.action.clear()
        processing=self.panel.window.processing_active
        self.import_button.setEnabled(not processing)
        self.recovery_button.setEnabled(not processing)
        if d:
            actions=["Inspect integrity","Provenance"]
            if d.publication_status is PublicationStatus.PUBLISHED and processing:
                actions+=["Open containing folder"]
                if d.file_format in {"tex","txt"}:actions+=["Preview text"]
                elif d.file_format=="pdf":actions+=["Open PDF"]
                if (d.document_type=="cover_letter" and d.file_format=="tex" and d.role=="annotated"
                        and self.panel.current_id!=self.panel.active_generation_id):
                    actions+=["Finalise annotated letter"]
            elif d.publication_status is PublicationStatus.PUBLISHED:
                actions+=["Approve version","Open containing folder"]
                if d.file_format=="tex":
                    actions+=["Preview text","Create working copy","Publish as main editable file","Compile PDF"]
                    if d.document_type=="cover_letter" and d.role=="annotated": actions+=["Finalise annotated letter"]
                elif d.file_format=="pdf": actions+=["Open PDF"]
                elif d.file_format=="txt": actions+=["Preview text"]
            if d.publication_status is PublicationStatus.PENDING:
                actions+=["Inspect publication"]
            self.action.addItems(actions)
        self.action.setCurrentText(old)
        self.go.setEnabled(bool(d and self.panel.enabled))

    def dispatch(self):
        d=self.chosen()
        if not d: return
        a=self.action.currentText(); p=self.panel; identity=d.application_id; did=d.id
        if a=="Inspect integrity":
            p.perform("Inspecting document",lambda s,c:s.documents.inspect(identity,did),self.show_inspection,independent=True,read_only=True)
        elif a=="Provenance":
            data=document_metadata(d)
            self.panel.dialog(text_dialog,self,"Document provenance",f"{doc_label(d)}\nOrigin: {d.origin}\nParent: {d.parent_id}\nSource: {d.source_document_id}\nRun: {d.generation_run_id}\nStage: {d.stage_attempt_id}\nContent fingerprint: {d.content_hash}\n\n"+json.dumps(data,indent=2,ensure_ascii=False),mono=True)
        elif a=="Preview text":
            p.perform("Reading verified document",lambda s,c:s.documents.capture(identity,did)[1].decode("utf-8-sig"),
                      lambda text:self.panel.dialog(text_dialog,self,doc_label(d),text,mono=True),independent=True,read_only=True)
        elif a=="Create working copy":
            p.perform("Creating editable copy",lambda s,c:s.working.create(identity,did),self.copy_created)
        elif a=="Publish as main editable file":
            if p.dialog(confirm,self,"Publish selected document version",
                "Close the external editor first. The selected version becomes the main editable file. Any existing linked file, including edits, is kept in Working copies. An unassociated file will not be replaced.","Publish selected version"):
                def published(result):
                    if result.state=='ready':p.refresh_after(result.filename+' is ready',document=did)
                    else:p.message(result.filename+' was preserved. An unassociated file must be reviewed manually.')
                p.perform("Publishing selected editable document",lambda s,c:s.working.publish_main(identity,did,replace_existing=True),published)
        elif a=="Open PDF":
            p.perform("Opening PDF",lambda s,c:s.external.open_pdf(identity,did),self.launch_result,independent=True,read_only=True)
        elif a=="Open containing folder":
            p.perform("Opening containing folder",lambda s,c:s.external.open_document_folder(identity,did),self.launch_result,independent=True,read_only=True)
        elif a=="Finalise annotated letter": p.prepare_finalisation(did)
        elif a=="Approve version": self.approve(d)
        elif a=="Compile PDF": self.configure_compiler(d)
        elif a=="Inspect publication": self.recovery()

    def show_inspection(self,r):
        self.inspections[r.document.id]=r; self.render(identity=r.document.id)
        self.status.setText(f"{doc_label(r.document)}: {human(r.integrity)}. " + "; ".join(human(x) for x in r.findings))

    def is_current(self,d):
        return d.application_id==self.panel.current_id and any(row.document==d for row in self.rows)

    def approve(self,d):
        p=self.panel
        if not self.is_current(d):return
        def checked(value):
            r,warnings=value; self.show_inspection(r)
            if r.integrity is not Integrity.VERIFIED:
                return
            message=doc_label(d)+"\nApproval applies only to these exact bytes, not factual accuracy or submission."
            if warnings: message+="\nReview warnings: "+", ".join(human(w) for w in warnings)
            if self.panel.dialog(confirm,self,"Approve exact document version",message,"Approve and acknowledge warnings" if warnings else "Approve"):
                p.perform("Approving exact document",lambda s,c:s.documents.approve(d.application_id,d.id,confirmed=True,acknowledge_warnings=bool(warnings),expected_warnings=warnings),
                          lambda _:p.refresh_after("Version approved",document=d.id))
        p.perform("Checking document approval requirements",lambda s,c:s.inspection_for_approval(d.application_id,d.id),checked)

    def copy_created(self,copy):
        self.status.setText("Editable copy created; original unchanged.")
        self.tabs.blockSignals(True)
        self.tabs.setCurrentIndex(1)
        self.tabs.blockSignals(False)
        if not self.panel.window.busy: self.load_copies(select=copy.working_id)

    def load_copies(self,*,select=None):
        p=self.panel
        if p.current_id is None or p.window.busy: return
        identity=p.current_id
        def loaded(rows):
            self.copies=rows
            fill(self.copy_table,[(c.working_id,(f"{human(c.document_type)} · #{c.source_document_id}",("Main file" if c.path.parent.name!=c.working_id else c.working_id[:10]),
                   date_cell(c.created_at),"Changed" if c.changed else "Unchanged")) for c in rows],identity=select)
        p.perform("Inspecting working copies",lambda s,c:s.working.list(identity),loaded)

    def dispatch_copy(self):
        p=self.panel
        copy=next((x for x in self.copies if x.working_id==selected(self.copy_table)),None)
        if not copy: return
        action=self.copy_action.currentText()
        if action=="Open in editor":
            p.perform("Loading editor settings",lambda s,c:s.tool_settings().get("editor",{}),
                      lambda settings:self.editor_dialog(copy,settings))
        else:
            annotated=action=="Register annotated letter"
            if annotated and copy.document_type!="cover_letter":
                p.message("Only cover-letter LaTeX working copies may be annotated."); return
            p.perform("Registering captured working copy",lambda s,c:s.working.register(copy.application_id,copy.working_id,annotated=annotated),
                      lambda r:p.refresh_after("No changes to register" if r.unchanged else "New immutable version registered",document=r.document_id))

    def editor_dialog(self,copy,settings):
        if copy not in self.copies or copy.application_id!=self.panel.current_id:return
        executable=QLineEdit(settings.get("executable") or "")
        args=QLineEdit(json.dumps(settings.get("arguments",["{file}"])))
        remember=QCheckBox("Remember these private settings")
        if not self.panel.dialog(form_dialog,self,"Open working copy",[("Editor executable (blank = system default)",executable),
                ("Arguments (JSON list; one {file})",args),("",remember)],
                hint="The registered original is never opened for editing.",accept="Open"): return
        try:
            arguments=json.loads(args.text())
            if not isinstance(arguments,list):raise ValueError("Expected list")
            config=EditorSettings(Path(executable.text()) if executable.text().strip() else None,tuple(arguments))
        except (ValueError,TypeError):
            self.panel.message("Invalid editor arguments; use a JSON list containing one separate {file}."); return
        save=remember.isChecked()
        def work(s,c):
            result=s.external.edit(copy.application_id,copy.working_id,config)
            if save and result.launched: s.save_tool("editor",config)
            return result
        self.panel.perform("Launching external editor",work,self.launch_result)

    def launch_result(self,result):
        self.panel.message("Launch requested" if result.launched else human(result.code))

    def configure_compiler(self,d):
        if not self.is_current(d):return
        p=self.panel
        p.perform("Inspecting compiler configuration",lambda s,c:(s.tool_settings().get("compiler",{}),s.compiler.discover()),
                  lambda data:self.compiler_dialog(d,*data))

    def compiler_dialog(self,d,settings,detected):
        if not self.is_current(d):return
        executable=QLineEdit(settings.get("executable") or (str(detected.executable) if detected.executable else ""))
        path_widget=QWidget(); layout=QHBoxLayout(path_widget); layout.setContentsMargins(0,0,0,0); layout.addWidget(executable,1)
        def browse():
            path,_=QFileDialog.getOpenFileName(self,"Select trusted MiKTeX pdfLaTeX",executable.text(),"Executable (*.exe)")
            if path: executable.setText(path)
        button("Browse…",browse,layout)
        timeout=QSpinBox(); timeout.setRange(1,120); timeout.setValue(settings.get("timeout_seconds",45))
        passes=QSpinBox(); passes.setRange(1,2); passes.setValue(settings.get("passes",1))
        remember=QCheckBox("Remember these private settings")
        if not self.panel.dialog(form_dialog,self,"PDF compilation settings",[("Source",label(doc_label(d))),("pdfLaTeX",path_widget),
                ("Timeout (seconds)",timeout),("Passes",passes),("",remember)],
                hint=human(detected.state)+": "+detected.message,accept="Inspect compiler"): return
        config=CompilerSettings(Path(executable.text()) if executable.text().strip() else None,timeout.value(),passes.value())
        save=remember.isChecked()
        def inspect(s,c):
            _,data=s.documents.capture(d.application_id,d.id,fmt="tex")
            readiness=s.compiler.readiness(config,source=data)
            if save: s.save_tool("compiler",config)
            return readiness
        self.panel.perform("Inspecting selected source and compiler",inspect,lambda r:self.compile_review(d,config,r))

    def compile_review(self,d,config,readiness):
        if not self.is_current(d):return
        from .services.application_compilation import CompilerState
        if readiness.state not in {CompilerState.DETECTED_UNVERIFIED,CompilerState.VERIFIED}:
            self.panel.message(human(readiness.state)+": "+readiness.message); return
        if not self.panel.dialog(confirm,self,"Acknowledge local compilation safety",
                f"{doc_label(d)} · {human(readiness.state)}\nLaTeX is executable input. Shell escape and package installation are disabled. "
                "The restricted source policy is not a complete OS filesystem sandbox. Use only a trusted local MiKTeX installation and reviewed source.",
                "Acknowledge and compile"): return
        self.panel.perform("Compiling selected LaTeX version",lambda s,c:s.compiler.compile(d.application_id,d.id,config,acknowledged=True,context=c),
            lambda r:self.panel.refresh_after(f"Compilation: {human(r.state)} · {', '.join(human(f) for f in r.findings)}",document=r.pdf_document_id),cancellable=True)

    def import_document(self):
        p=self.panel; identity=p.current_id
        if identity is None:return
        path,_=p.dialog(QFileDialog.getOpenFileName,self,"Select historical document","","Documents (*.tex *.pdf *.txt)",declined=("",""))
        if not path:return
        self.import_selected(Path(path),identity)

    def import_selected(self,path,identity):
        if identity!=self.panel.current_id:return
        kind=combo(("CV","Cover letter")); day=QLineEdit(); day.setPlaceholderText("YYYY-MM-DD or ISO timestamp; blank = unknown")
        if not self.panel.dialog(form_dialog,self,"Register historical document",[("Application",label(f"#{identity} — {self.panel.title_text()}")),
            ("File",label(path.name)),("Type",kind),("Historical date",day)],hint="Explicit association only; original preserved. No submission is inferred.",accept="Register"):return
        kind_value="cv" if kind.currentIndex()==0 else "cover_letter"; date_value=day.text().strip() or None
        self.panel.perform("Registering selected historical document",lambda s,c:s.importer.import_file(identity,path,kind_value,confirmed=True,actual_created_at=date_value),
            lambda r:self.panel.refresh_after("Historical document registered" if r.created else "Existing registration retained",document=r.document.id))

    def recovery(self):
        p=self.panel; identity=p.current_id
        if identity is None:return
        def inspected(data):
            report,inventory=data
            text=("Storage busy\n" if report.active_owner else "")+"\n".join(f"Document #{f.document_id or '—'}: {human(f.code)}" for f in report.findings)
            text+="\n\nStorage inventory:\n"+"\n".join(f"{human(f.code)} · {f.relative_path or '—'}" for f in inventory)
            candidates=[f for f in report.findings if f.document_id and f.code in {"verified_staging","published_awaiting_settlement","reservation_without_bytes"}]
            if report.active_owner or not candidates:
                self.panel.dialog(text_dialog,self,"Document recovery inspection",text or "No pending publication."); return
            self.panel.dialog(text_dialog,self,"Document recovery inspection",text)
            items=[f"#{f.document_id} — {human(f.code)}" for f in candidates]
            name,ok=p.dialog(QInputDialog.getItem,self,"Select pending reservation","Recoverable publication",items,0,False,declined=("",False))
            if not ok:return
            f=candidates[items.index(name)]
            mark=f.code=="reservation_without_bytes"
            if self.panel.dialog(confirm,self,"Confirm document reconciliation",f"Document #{f.document_id}: {human(f.code)}. No files are overwritten or regenerated.",
                       "Mark empty reservation failed" if mark else "Reconcile"):
                p.perform("Reconciling document publication",lambda s,c:s.recovery.reconcile(identity,f.document_id,confirmed=True,mark_failed=mark),
                    lambda r:p.refresh_after(human(r.integrity),document=r.document.id))
        p.perform("Inspecting private document storage",lambda s,c:(s.recovery.inspect(identity),s.recovery.storage_inventory()),inspected)

    def inspect_historical_folder(self):
        path=self.panel.dialog(QFileDialog.getExistingDirectory,self,"Select historical folder",declined="")
        if not path:return
        identity=self.panel.current_id
        def loaded(rows):
            self.panel.dialog(text_dialog,self,"Historical folder inspection","\n".join(f"{r.filename} · {human(r.status)} · existing {r.existing_ids or 'none'}" for r in rows) or "No files.")
            names=[r.filename for r in rows if r.status in {"possible_registration","association_required","duplicate_content"}]
            if names:
                name,ok=self.panel.dialog(QInputDialog.getItem,self,"Select one document","Explicit association",names,0,False,declined=("",False))
                if ok:self.import_selected(Path(path)/name,identity)
        self.panel.perform("Inspecting selected historical folder",lambda s,c:s.importer.inspect_folder(path,application_id=identity),loaded)
