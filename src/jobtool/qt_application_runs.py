"""Run history, explicit recovery, resume and verified artifact inspection."""
from __future__ import annotations

import json
from PySide6.QtWidgets import QHBoxLayout, QInputDialog, QVBoxLayout, QWidget
from .qt_application_views import button, combo, label, table, fill, selected, date_cell, human, confirm, text_dialog, plain, meta, STAGES
from .qt_screening import usage_text
from .services.application_generation import StageAccounting
from .services.application_checkpoints import recover_accounting
from .services.ai_usage import AIUsageTotals


def accounting_text(stages):
    accounts=[recover_accounting(s.accounting if hasattr(s,'accounting') else StageAccounting.decode(s.accounting_json)) for s in stages]
    sums={k:sum(getattr(a,k) for a in accounts) for k in ("local_failures","logical_starts","provider_invocations","retries","potentially_sent_requests","validated_outputs","persisted_artifacts")}
    totals=AIUsageTotals()
    for a in accounts:
        for u in a.request_usage: totals=totals.add(u)
    text=" · ".join(f"{human(k)} {v}" for k,v in sums.items())
    text+=f"\nReceived responses: {totals.responses_received}\n"+usage_text(totals, include_request_counts=False)
    if any(a.expenditure_uncertain or (a.request_checkpoints and a.request_checkpoints[-1].phase=="start") for a in accounts):
        text+="\nEarlier potentially sent request expenditure uncertain; unknown is not zero."
    return text


def run_result_text(result):
    return (f"{human(result.state)} · {human(result.operation)} · Run {result.execution_id}\n"
            f"Planned new logical requests: {result.plan_manifest.get('logical_requests','Unknown')} · "
            f"Reused stages: {sum(s.state.value=='reused' for s in result.stages)}\n"
            +accounting_text(result.stages)+"\n\n"
            +"\n".join(f"{s.stage} {STAGES[s.stage]} — {human(s.state)} · {human(s.action)}"+(f" · {human(s.issue)}" if s.issue else "") for s in result.stages)
            +"\n"+"\n".join(result.issues))


class RunsPane(QWidget):
    def __init__(self,panel):
        super().__init__()
        self.panel=panel; self.rows=()
        layout=QVBoxLayout(self); layout.setContentsMargins(2,2,2,2)
        row=QHBoxLayout(); self.action=combo(("Inspect stages","Recover / publish documents","Resume review","Recovery inspection","Preview verified artifact","Run provenance"))
        row.addWidget(self.action,1); button("Go",self.dispatch,row)
        layout.addLayout(row)
        self.table=table(("Created","Mode","Outcome","Completed","Invocations","Tokens","Parent"))
        for i,width in enumerate((125,75,95,115,110,95,105)): self.table.setColumnWidth(i,width)
        layout.addWidget(self.table,1)
        self.detail=plain("Select a run to inspect its stages or recover retained output.")
        layout.addWidget(self.detail,1)
        self.table.itemSelectionChanged.connect(lambda: self.detail.setPlainText(
            "Select an action to inspect the chosen run." if self.chosen() else
            "Select a run to inspect its stages or recover retained output."))

    def set_rows(self,rows,identity=None,*,metrics=()):
        self.rows=rows
        counts={m.run_id:m for m in metrics}
        values=[]
        for r in rows:
            m=counts.get(r.id)
            completed=m.completed if m else None
            invocations=m.invocations if m else None
            tokens=m.total_tokens if m else None
            token_text=("Unknown" if tokens is None else str(tokens)+(" (partial)" if m.uncertain else ""))
            values.append((r.id,(date_cell(r.created_at),human(r.mode),human(r.status),
                (completed if completed is not None else "Unknown",completed if completed is not None else -1),
                (invocations if invocations is not None else "Unknown",invocations if invocations is not None else -1),
                (token_text,tokens if tokens is not None else -1),r.parent_run_id[:8] if r.parent_run_id else "—")))
        fill(self.table,values,identity=identity)

    def chosen(self):
        return next((r for r in self.rows if r.id==selected(self.table)),None)

    def dispatch(self):
        run=self.chosen(); p=self.panel
        if not run:return
        action=self.action.currentText(); identity=run.application_id; rid=run.id
        if action=="Inspect stages":
            def show(stages):
                self.detail.setPlainText(f"Run {rid}\n"+accounting_text(stages)+"\n\n"+"\n".join(
                    f"{s.stage} {STAGES.get(s.stage,s.stage)} · {human(s.status)} · attempt {s.attempt} · "
                    f"{'Artifact reference recorded (not verified)' if s.artifact_ref else 'No artifact reference'}"
                    +(f" · reused attempt #{s.reused_attempt_id}" if s.reused_attempt_id else "")
                    +(f" · {human(s.error_code)}" if s.error_code else "") for s in stages))
            p.perform("Reading run stage metadata",lambda s,c:s.repository.stage_history(rid),show)
        elif action=="Recover / publish documents":
            if p.dialog(confirm,self,"Recover generated documents","Recover verified outputs from this run without AI requests. Existing edits remain untouched. No approval or submission.","Recover"):
                def recovered(result):
                    p.tabs.setCurrentWidget(p.documents)
                    p.refresh_after(('Application documents ready' if result.ready else 'Recovered available documents; review publication')
                                    + (': '+'; '.join(result.issues) if result.issues else ''),run=rid,document=result.registration.review_letter_id)
                p.perform("Recovering and publishing existing generated documents",lambda s,c:s.publish_generated(identity,rid),recovered)
        elif action=="Resume review":
            choices=["Retained frozen inputs","Current preparation selections","Fresh run using retained inputs"]
            if run.mode.value=="finalise": choices.remove("Current preparation selections")
            item,ok=p.dialog(QInputDialog.getItem,self,"Resume generation","Input policy",choices,0,False,declined=("",False))
            if ok:p.prepare_resume(rid,current=item.startswith("Current"),force=item.startswith("Fresh"))
        elif action=="Recovery inspection":
            self.recovery(run)
        elif action=="Preview verified artifact":
            stage,ok=p.dialog(QInputDialog.getItem,self,"Select verified artifact","Stage",tuple(STAGES),7,False,declined=("",False))
            if ok:p.perform("Verifying retained artifact",lambda s,c:s.artifact_preview(identity,rid,stage),lambda text:p.dialog(text_dialog,self,f"{stage} — retained artifact",text,mono=True))
        elif action=="Run provenance":
            plan=meta(run.plan_json); config=plan.get("inputs",{}).get("configuration",{})
            p.dialog(text_dialog,self,"Run provenance (metadata only)",f"Run {rid}\nParent: {run.parent_run_id or 'None'}\nChildren: "
                +", ".join(r.id for r in self.rows if r.parent_run_id==rid)+f"\nOutcome: {human(run.status)}\n"
                +json.dumps({"plan_hash":plan.get("plan_hash"),"configuration":config,"inputs":plan.get("inputs",{}),"stages":plan.get("stages",[])},indent=2,ensure_ascii=False),mono=True)

    def recovery(self,run):
        p=self.panel
        if run not in self.rows or run.application_id!=p.current_id:return
        def inspected(r):
            content=f"{human(r.status)} · {'Active storage owner' if r.active_owner else 'Storage not owned'}\nFrozen snapshot: {'verified' if r.snapshot_available else 'unavailable'}\nVerified retained artifacts: {r.recoverable_artifacts}\n"
            content+=usage_text(r.usage)+"\n"+("Uncertain expenditure; do not assume zero.\n" if r.uncertain_expenditure else "")
            content+="\n".join(f"{f.stage or 'Run'}: {human(f.code)}"+(" · recoverable" if f.recoverable else "") for f in r.findings)
            self.detail.setPlainText(content)
            if not r.active_owner and r.status.value in {"planned","running"} and p.dialog(confirm,self,"Reconcile interrupted generation",content+"\nNo provider requests will be made; conflicting files are preserved.","Reconcile"):
                p.perform("Reconciling durable checkpoints",lambda s,c:s.generation.recovery.reconcile(run.id,confirmed=True),
                          lambda r:p.refresh_after(f"Recovery: {human(r.status)}; {len(r.findings)} finding(s)",run=run.id))
            else:
                p.dialog(text_dialog,self,"Generation recovery inspection",content)
        p.perform("Inspecting durable generation",lambda s,c:s.generation.recovery.inspect_run(run.id),inspected)
