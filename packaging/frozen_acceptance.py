"""Developer-only frozen Qt acceptance runner. Never included in the release.

Creates a new, isolated synthetic workspace; accepts no existing data path.
All provider requests target an in-process loopback HTTP fixture with a fake key.
The genuine release worker is invoked via the production QProcess supervisor.
"""
from __future__ import annotations

import argparse
from contextlib import closing, contextmanager
from datetime import date, datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import traceback
import zipfile

from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QApplication, QCheckBox, QDialog, QMessageBox, QPushButton

from jobtool.runtime_paths import frozen, VERSION, programme_root
from jobtool.workspace_lock import WorkspaceLock, WORKER_AUTH_ENV, worker_authorisation
from jobtool.data import initialize, connect
from jobtool.services.job_domain import SQLiteJobDomainService, ScrapeRunStatus
from jobtool.services.scraping import SearchDefinition, ExtractedJob, ScrapingSummary
from jobtool.services.search_config import SearchConfigService
from jobtool.services.application_workspace import ApplicationWorkspace
from jobtool.services.application_documents import Integrity
from jobtool.services.applications import ApplicationService, EventType, RecruitmentStatus
from jobtool.services.application_external import ApplicationExternalOpening, EditorSettings
from jobtool.services.ai_application_response import response_format
from jobtool.services import workspace_backup as backup, workspace_maintenance as maintenance, backup_schedule as schedule
from jobtool.services.contracts import TaskCancelled, TaskContext
from jobtool.qt_scrape import ScrapeProcess
from jobtool.qt_settings import SettingsDialog
from jobtool.qt_backup import BackupPanel
from jobtool.ui import MainWindow
from profile_config import resolve_linkedin_profile_dir

CV = r"""\documentclass{article}
\usepackage{geometry}
\begin{document}
Synthetic Candidate
\textbf{Laboratory researcher} \\
Evidence-supported work.
\end{document}
"""
TEMPLATE = r"""\documentclass{article}
\begin{document}
[Company and/or Team and Address]
\textbf{[job]}
Dear Recruiter,

[Text goes here]

Yours faithfully,
Synthetic Candidate
\end{document}
"""
LETTER = TEMPLATE.replace('[Company and/or Team and Address]', 'Fixture Lab').replace('[job]', 'Researcher').replace('[Text goes here]', 'I have laboratory research experience.')
KEY = 'synthetic-only-local-acceptance-key'
CALLS = []
RESULTS = []
FAIL_ONCE = set()


def write(path, content):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding='utf-8')
    return path


def schema_value(schema):
    kind = schema['type']
    if kind == 'object': return {k: schema_value(v) for k,v in schema['properties'].items()}
    if kind == 'array': return []
    if kind == 'boolean': return False
    if kind == 'integer': return 0
    if 'enum' in schema: return schema['enum'][0]
    return None if kind == ['string','null'] else 'Synthetic'


def stage_output(stage, materials):
    if stage == 'P04':
        return materials['prepared_cv'].replace('Evidence-supported work.', '% Evidence-supported work.\n\\AI{Evidence-supported experimental work.}')
    if stage in ('P07','P09','P10'): return LETTER
    value = schema_value(response_format(stage)['schema'])
    if stage == 'P02':
        value['metadata']['source_documents'] = [{'source_id':materials['master_cv']['source_id'], 'source_type':'master_cv','description':'Primary CV'}]
    if stage == 'P05':
        ids = [row['source_id'] for row in materials['historical_style']]
        value['metadata'].update(letters_analysed=ids,number_of_letters_analysed=len(ids))
    if stage == 'P06': value['metadata']['source_material_available'] = True
    return json.dumps(value)


class Fixture(BaseHTTPRequestHandler):
    def log_message(self, *_): pass

    def do_GET(self):
        # No external links, scripts, stylesheets or requests. The scraper's
        # actual selectors and extraction path run against these local cards.
        cards = ''.join(f'<li data-occludable-job-id="{i}" componentkey="job-card-component-ref-{i}"><p><span aria-hidden="true">Synthetic researcher</span></p><div class="artdeco-entity-lockup__subtitle">Fixture Lab</div><div class="job-card-container__metadata-item">London</div><time>Today</time></li>' for i in (9876543210,9876543211,9876543212))
        body = ('<!doctype html><title>Synthetic local results</title><ul>'+cards+'</ul><div class="jobs-search__job-details--container"><h1>Synthetic researcher</h1></div><div id="job-details">Synthetic laboratory research and quantitative analysis.</div>').encode()
        self.send_response(200);self.send_header('Content-Type','text/html; charset=utf-8');self.send_header('Content-Length',str(len(body)));self.end_headers();self.wfile.write(body)

    def do_POST(self):
        try:
            assert self.path == '/v1/responses' and self.headers.get('Authorization') == 'Bearer '+KEY
            data = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
            fmt=data['text']['format']; name=fmt.get('name'); inputs=json.loads(data['input'])
            if name == 'job_screening':
                stage='screening'; text=json.dumps({'summary':'Synthetic work','job_type':'Industry','phd_requirement':'Not required','subject_area':'Research','seniority':'Mid','experience_years':2,'working_language':'English','decision':'KEEP','bin_reason':None,'reason':'Synthetic rationale'})
            elif name and name.startswith('job_matching'):
                stage='matching'; text=json.dumps({'match_score':82,'match_level':'Strong','strengths':'Documented methods','skill_gaps':'No direct evidence','match_reason':'Synthetic rationale'})
            else:
                materials=inputs['materials']; upstream=inputs['upstream_artifacts']
                stage=name.split('_')[1].upper() if name else ('P04' if 'prepared_cv' in materials else 'P10' if 'annotated_letter' in materials else 'P09' if 'P08' in upstream else 'P07')
                text=stage_output(stage,materials)
            CALLS.append(stage)
            if stage in FAIL_ONCE:
                FAIL_ONCE.remove(stage); content=[{'type':'refusal','refusal':'Synthetic refusal for recovery test'}]
            else: content=[{'type':'output_text','text':text,'annotations':[]}]
            result={'id':'resp_synthetic','object':'response','created_at':1,'model':'synthetic-model','status':'completed','output':[{'id':'msg_synthetic','type':'message','role':'assistant','status':'completed','content':content}], 'usage':{'input_tokens':10,'output_tokens':5,'total_tokens':15,'input_tokens_details':{'cached_tokens':0},'output_tokens_details':{'reasoning_tokens':0}}}
            body=json.dumps(result).encode();self.send_response(200);self.send_header('Content-Type','application/json');self.send_header('Content-Length',str(len(body)));self.end_headers();self.wfile.write(body)
        except Exception as exc:
            print('Fixture response error:',type(exc).__name__,str(exc)[:200],flush=True);self.send_error(400)


def check(name, run):
    try:
        detail=run(); RESULTS.append({'check':name,'status':'PASS','detail':str(detail or '')});print('PASS',name,detail or '',flush=True);return detail
    except Exception as exc:
        RESULTS.append({'check':name,'status':'NOT VERIFIED','detail':f'{type(exc).__name__}: {exc}'});print('NOT VERIFIED',name,flush=True);traceback.print_exc();return None


def wait(predicate, timeout=30):
    deadline=time.monotonic()+timeout
    while time.monotonic()<deadline:
        QApplication.processEvents()
        if predicate(): return
        time.sleep(.01)
    raise TimeoutError('Acceptance condition not reached')


def idle(window, timeout=40):
    wait(lambda:not window.busy,timeout)
    QApplication.processEvents()
    wait(lambda:not window.busy,timeout)


@contextmanager
def dialogs(*choices):
    """Click the real, explicitly named Qt dialog buttons, not a bypass.

    Each choice is (title, button text, optional synthetic-field callback).
    Unexpected modal dialogs are declined after timeout rather than accepted.
    """
    remaining=list(choices); clicked=[]; started=time.monotonic(); timer=QTimer()
    def poll():
        dlg=QApplication.activeModalWidget()
        if dlg is None:return
        if remaining and dlg.windowTitle()==remaining[0][0]:
            title, text, *edit=remaining[0]
            button=next((x for x in dlg.findChildren(QPushButton) if x.text().replace('&','')==text and x.isEnabled()),None)
            if button:
                remaining.pop(0)
                if edit:edit[0](dlg)
                clicked.append(title);button.click()
        elif time.monotonic()-started>35 and dlg.windowTitle()!='Settings':
            print('Unexpected modal:',dlg.windowTitle(),flush=True)
            if isinstance(dlg,QDialog):dlg.reject()
    timer.timeout.connect(poll);timer.start(20)
    try:
        yield
        assert not remaining, f'Unvisited dialogue(s): {[x[0] for x in remaining]}'
    finally:timer.stop()


def clean_environment(base, port, driver):
    for k in tuple(os.environ):
        if k.startswith(('PYTHON','OPENAI','FILTER_','MATCHING_','APPLICATION_','LINKEDIN_','QT_','SE_')) or k.endswith('_PROXY') or k==WORKER_AUTH_ENV:
            os.environ.pop(k,None)
    path=str(Path(os.environ['SystemRoot'])/'System32')
    if driver:
        target=base/'driver';target.mkdir();shutil.copyfile(driver,target/'chromedriver.exe');path=str(target)+os.pathsep+path
    os.environ.update(LOCALAPPDATA=str(base/'local'),PATH=path,OPENAI_API_KEY=KEY,OPENAI_BASE_URL=f'http://127.0.0.1:{port}/v1',NO_PROXY='127.0.0.1,localhost',SE_OFFLINE='true',SE_CACHE_PATH=str(base/'selenium-cache'),QT_QPA_PLATFORM='windows')


def seed(base,root,port):
    db=base/'db.sqlite3';initialize(db)
    write(root/'.env','FILTER_MODEL=synthetic-model\nMATCHING_MODEL=synthetic-model\nAPPLICATION_MODEL=synthetic-model\nAPPLICATION_MAX_ATTEMPTS=1\nLINKEDIN_PROFILE_DIR=profile-only-for-acceptance\n')
    write(root/'searches/Search_list.py',f"def search_list(): return [('Local fixture','UK','http://127.0.0.1:{port}/results')]\n")
    write(root/'filters/Basic_filters.py','def get_filters(): return [], [], [], []\n')
    write(root/'prompts/Candidate_Profile.txt','Synthetic Candidate\nLaboratory research, quantitative analysis and Python.\nFactual experience: experimental work.')
    write(root/'My_Profile/Master_CV.tex',CV);write(root/'My_Profile/Cover_Letter_Template.tex',TEMPLATE)
    write(root/'My_Profile/Transferable_Skills_Evidence_Bank.txt','Synthetic quantitative analysis evidence.')
    write(root/'user_data/cfg_backups/old.bak','Private old fixture excluded from backups.')
    write(root/'user_data/active_database.json',json.dumps({'version':1,'database':str(db)}))
    dest=base/'backups';dest.mkdir();schedule.configure(root,enabled=False,destination=dest,kind='complete',frequency='weekly',retain=2)
    domain=SQLiteJobDomainService(db);search=SearchConfigService(root).load()[0];run=domain.start_scrape_run((search,))
    domain.record_observation(run,ExtractedJob(linkedin_id='1234567890',url='https://www.linkedin.com/jobs/view/1234567890/',title='Synthetic Research Engineer',company='Fixture Lab',location='London',date_text='Today',company_url=None,insights=(),description='Synthetic laboratory work.',search_name=search.name,search_country=search.country,search_url=search.url))
    domain.finish_scrape_run(run,ScrapeRunStatus.SUCCEEDED,ScrapingSummary(searches_selected=1,searches_started=1,searches_completed=1,jobs_discovered=1,new_jobs=1))
    with connect(db) as con:
        job=con.execute("SELECT id FROM jobs WHERE linkedin_id='1234567890'").fetchone()[0]
        con.execute('INSERT INTO matching_runs(job_id,status,legacy_score,legacy_level,legacy_strengths,legacy_gaps,legacy_reason,source_db,source_row_id) VALUES(?,?,?,?,?,?,?,?,?)',(job,'COMPLETED',82,'Strong','Historical fixture strengths','Historical gaps','Historical rationale','jobs.db',job))
    return db,job,dest


def scrape(db,root,worker, *, count=1,cancel=False):
    profile=resolve_linkedin_profile_dir(root);s=SearchConfigService(root).load()[0]
    search=SearchDefinition(s.name,s.country,s.url,count);p=ScrapeProcess(db,root,profile,command=(str(worker),[]));out=[];events=[];diagnostic=[]
    def receive(v):
        events.append(v)
        if cancel and v.get('stage')=='job_persistence' and v.get('jobs_discovered',0)>=1:p.request_cancel()
    p.message.connect(receive);p.diagnostic.connect(diagnostic.append);p.completed.connect(out.append)
    p.start((search,))
    try:wait(lambda:bool(out),95)
    finally:
        if not out:
            p.request_cancel()
            try:wait(lambda:bool(out),25)
            except TimeoutError:p.process.kill();wait(lambda:bool(out),5)
    result=out[0];print('WORKER',result['status'],result.get('error_type'),result.get('error_message'),'browser-started',any(e.get('status')=='browser_started' for e in events),flush=True)
    assert result['status']==('cancelled' if cancel else 'succeeded'), str(result.get('error_message'))+'; '+' '.join(diagnostic)[-800:]
    assert any(e.get('status')=='browser_started' for e in events)
    assert profile.is_dir() and result['summary'].jobs_discovered>=1
    assert result['summary'].browser_cleanup.value=='succeeded'
    domain=SQLiteJobDomainService(db);row=domain.get_scrape_run(p.run_id)
    assert row['status']==result['status'] and domain.get_observations(run_id=p.run_id)
    return result['summary']


def generate(window,panel,expected,*,decline=False):
    before=len(CALLS);panel.prepare();idle(window)
    assert panel.review and panel.review.plan, panel.preparation.review_view.toPlainText()
    assert panel.review.plan.logical_requests==expected and len(CALLS)==before
    with dialogs(('Authorise paid AI generation','Decline' if decline else 'Authorise exact plan')):
        panel.confirm_execution();idle(window,60)
    if decline:
        assert len(CALLS)==before and panel.review is None;return None
    assert panel.generation_result is not None, panel.message_label.text()
    return panel.generation_result


def main():
    parser=argparse.ArgumentParser();parser.add_argument('--synthetic',action='store_true');parser.add_argument('--worker',type=Path,required=True);parser.add_argument('--driver',type=Path);args=parser.parse_args()
    if not args.synthetic or not frozen() or args.worker.name!='LinkedInJobToolWorker.exe':raise SystemExit('Only explicit frozen synthetic acceptance is supported.')
    worker=args.worker.resolve(strict=True);driver=args.driver.resolve(strict=True) if args.driver else None
    # Short Windows paths are necessary for the existing immutable artifact path limit.
    base=Path(tempfile.mkdtemp(prefix='jtb7-',dir=Path.home()/'AppData/Local/Temp'));root=base/'private workspace ü';root.mkdir()
    print('SYNTHETIC ROOT',base,'VERSION',VERSION,'FROZEN',programme_root(),flush=True)
    server=ThreadingHTTPServer(('127.0.0.1',0),Fixture);threading.Thread(target=server.serve_forever,daemon=True).start()
    clean_environment(base,server.server_port,driver);os.chdir(base)
    app=QApplication([]);app.setQuitOnLastWindowClosed(False)
    db,job,dest=seed(base,root,server.server_port);service=ApplicationService(db)
    window=None;identity=None;storage=None;run_id=None;document_ids=();copy_id=None
    try:
        with WorkspaceLock():
            def unauthorised():
                env=dict(os.environ);env.pop(WORKER_AUTH_ENV,None)
                for token in (None,'0'*64):
                    if token:env[WORKER_AUTH_ENV]=token
                    r=subprocess.run([str(worker)],input='{}\n',text=True,capture_output=True,env=env,cwd=base,timeout=20)
                    assert r.returncode==2 and json.loads(r.stdout)['error']['type']=='WorkspaceBusy',r.stderr
                env[WORKER_AUTH_ENV]=worker_authorisation()
                r=subprocess.run([str(worker)],input='{}\n',text=True,capture_output=True,env=env,cwd=base,timeout=20)
                assert r.returncode==1 and json.loads(r.stdout)['type']=='failed',r.stderr
                return 'unauthorised and fabricated token refused; authorised protocol error returned'
            check('Actual release worker authorisation and structured JSONL errors',unauthorised)
            first=check('Actual release worker + real Selenium local-page extraction',lambda:scrape(db,root,worker))
            if first:
                def duplicate():
                    second=scrape(db,root,worker);assert second.new_jobs==0 and second.unchanged_jobs==1;return 'unchanged duplicate observation'
                check('Actual release worker duplicate vacancy',duplicate)
                check('Actual release worker cancellation after first persistence',lambda:scrape(db,root,worker,count=3,cancel=True))
            else:RESULTS.append({'check':'Actual release worker duplicate/cancellation after persistence','status':'NOT VERIFIED','detail':'Initial browser extraction not verified'})
            window=MainWindow(project_root=root);window.show();idle(window)
            assert window.db_path==db
            panel=window.applications_panel
            def create():
                nonlocal identity,storage
                with dialogs(('Review vacancy before application','Continue')):
                    window.open_application_for_job(job);idle(window)
                assert panel.detail and panel.detail.record.job_id==job,panel.message_label.text()
                identity=panel.current_id;rec=service.get(identity);assert rec.preparation_match_json and not rec.submitted
                workspace=ApplicationWorkspace(db,root);workspace.bind_application(identity);storage=workspace.documents.folder(identity)
                assert (storage/'Job_Description.txt').is_file() and 'Synthetic laboratory work.' in (storage/'Job_Description.txt').read_text(encoding='utf-8')
                return 'stable identity, advisory score and description exported'
            check('Frozen native Qt create application from matched vacancy',create)
            if identity is not None:
                def quick():
                    nonlocal run_id,document_ids
                    panel.tabs.setCurrentWidget(panel.preparation);panel.preparation.mode.setCurrentIndex(1);panel.preparation.register.setChecked(True);panel.preparation.feedback.clear()
                    generate(window,panel,5,decline=True)
                    result=generate(window,panel,5);assert result.state.value=='succeeded',result.issues
                    assert result.provider_invocations==5 and result.usage.total_tokens.total==75
                    run_id=result.execution_id;document_ids=tuple(r.document.id for r in panel.detail.documents)
                    assert len(document_ids)>=2 and not service.get(identity).submitted
                    return '5 loopback requests, 75 tokens, validated CV and letter registered'
                check('Frozen native Qt quick pipeline, decline and exact-plan confirmation',quick)
                def documents():
                    nonlocal copy_id
                    ws=ApplicationWorkspace(db,root);ws.bind_application(identity);detail=ws.detail(identity)
                    cv=next(r.document for r in detail.documents if r.document.document_type=='cv');letter=next(r.document for r in detail.documents if r.document.document_type=='cover_letter')
                    assert all(ws.documents.inspect(identity,d).integrity is Integrity.VERIFIED for d in document_ids)
                    cv_copy=ws.working.create(identity,cv.id);copy_id=cv_copy.working_id
                    dispatched=[];external=ApplicationExternalOpening(ws.documents,ws.working,startfile=lambda path:dispatched.append(path))
                    assert external.edit(identity,copy_id).launched and Path(dispatched[0])==cv_copy.path
                    cv_copy.path.write_text(cv_copy.path.read_text(encoding='utf-8')+'\n% Edited synthetic version\n',encoding='utf-8')
                    edited=ws.working.register(identity,copy_id);assert not edited.unchanged and edited.document_id!=cv.id and ws.documents.inspect(identity,cv.id).integrity is Integrity.VERIFIED
                    annotated=ws.working.create(identity,letter.id);annotated.path.write_text(annotated.path.read_text(encoding='utf-8').replace('Dear Recruiter,','Dear Recruiter,\n% Clarify this sentence.'),encoding='utf-8')
                    registered=ws.working.register(identity,annotated.working_id,annotated=True)
                    panel.refresh_after('Synthetic edited versions');idle(window);panel.prepare_finalisation(registered.document_id);idle(window)
                    assert panel.review.plan.logical_requests==1
                    before=len(CALLS)
                    with dialogs(('Authorise paid AI generation','Authorise exact plan')):panel.confirm_execution();idle(window,60)
                    assert panel.generation_result.state.value=='succeeded' and CALLS[before:]==['P10']
                    assert not service.get(identity).submitted
                    return 'two immutable working-copy versions, controlled editor dispatch, P10 succeeded'
                check('Frozen document integrity, editing, registration and annotated finalisation',documents)
                def full():
                    panel.tabs.setCurrentWidget(panel.preparation);panel.preparation.mode.setCurrentIndex(0);panel.preparation.feedback.clear();panel.preparation._set_files('style',())
                    before=len(CALLS);FAIL_ONCE.add('P08');result=generate(window,panel,7);assert result.state.value in ('failed','partial') and CALLS[before:][-1]=='P08';failed=result.execution_id
                    panel.prepare_resume(failed);idle(window);assert panel.review.plan.logical_requests==2
                    before=len(CALLS)
                    with dialogs(('Authorise paid AI generation','Authorise exact plan')):panel.confirm_execution();idle(window,60)
                    assert panel.generation_result.state.value=='succeeded' and CALLS[before:]==['P08','P09']
                    style=write(root/'My_Profile/Previous_Cover_Letters/style.tex',LETTER);feedback=write(root/'My_Profile/Feedback_Notes.txt','Synthetic feedback: be concise.')
                    panel.preparation._set_files('style',(style,));panel.preparation.feedback.setText(str(feedback))
                    before=len(CALLS);result=generate(window,panel,9);assert result.state.value=='succeeded',result.issues
                    assert CALLS[before:]==['P01','P02','P05','P06','P03','P04','P07','P08','P09']
                    assert not service.get(identity).submitted
                    return 'P05/P06 fallbacks, P08 failure, two-stage resume, all nine full requests with optional inputs'
                check('Frozen full generation, optional evidence, failure and linked resume',full)
                def recruitment():
                    panel.tabs.setCurrentWidget(panel.tracking)
                    def retain(dlg):
                        for item in dlg.findChildren(QCheckBox):
                            if item.text().startswith('Retain selected'):item.setChecked(True)
                    with dialogs(('Record actual submission','Review selected references',retain),('Confirm actual submission','Record submission')):
                        panel.tracking.submission();idle(window)
                    assert service.get(identity).submitted and service.get(identity).submission_match_json
                    actual=date.today().isoformat()
                    for n in range(1,5):service.record_recruitment_event(identity,EventType.INTERVIEW_COMPLETED,occurred_at=actual,interview_round=n)
                    service.record_recruitment_event(identity,EventType.INTERVIEW_SCHEDULED,occurred_at=actual,interview_round=4)
                    service.record_recruitment_event(identity,EventType.INTERVIEW_SCHEDULED,occurred_at=actual,interview_round=4)
                    assert service.recruitment_progress(identity).interview_round==4
                    event=service.event_history(identity)[-1];service.correct_interview_round(identity,event.id,4,reason='Synthetic correction')
                    service.record_recruitment_event(identity,EventType.REJECTION,occurred_at=actual);assert service.get(identity).status is RecruitmentStatus.REJECTED
                    service.update_notes(identity,'Synthetic note retained')
                    older=service.create_manual(company='Fixture',title='Historical no response');service.record_submission(older.id,'2026-01-31')
                    assert service.recruitment_progress(older.id,today=date(2026,3,30)).inactive is None
                    candidate=service.recruitment_progress(older.id,today=date(2026,3,31)).inactive;assert candidate
                    assert service.apply_inactivity((candidate,),today=date(2026,3,31))[0]==(older.id,)
                    assert service.get(older.id).status is RecruitmentStatus.NO_RESPONSE
                    service.record_recruitment_event(older.id,EventType.RESPONSE,occurred_at='2026-04-01');assert service.get(older.id).status is RecruitmentStatus.APPLIED
                    panel.refresh_after('Synthetic recruitment updated');idle(window)
                    return 'submission/match, four interview rounds, reschedule/correction, rejection, inactivity/reopen'
                check('Frozen submission UI and recruitment service history',recruitment)
            def dashboards():
                window.workspace_tabs.setCurrentWidget(window.dashboard_panel);window.dashboard_panel.invalidate();idle(window);wait(lambda:window.dashboard_panel.data is not None)
                window.dashboard_panel.chart.grab()
                window.workspace_tabs.setCurrentWidget(window.analytics_panel);idle(window)
                for i in range(window.analytics_panel.tabs.count()):
                    window.analytics_panel.tabs.setCurrentIndex(i);idle(window);window.analytics_panel.grab()
                return 'native QPainter dashboards and all five Analytics tabs rendered'
            check('Frozen Dashboard and Analytics rendering',dashboards)
            def backup_roundtrip():
                nonlocal window
                # Create a second managed root with distinct stable identity.
                ws=ApplicationWorkspace(db,root);other_root=base/'other apps';other_root.mkdir();ws.folders.save_parent(other_root)
                another=ws.apps.create_manual(company='Fixture Lab',title='Second role',description='Second synthetic vacancy');assert ws.prepare_folder(another.id).path
                write(root/'profile-only-for-acceptance/Cookies','SYNTHETIC_BROWSER_SECRET')
                dialog=SettingsDialog(window);dialog.show();dialog.open_category('Backup & storage');idle(window);panel_backup=dialog.findChild(BackupPanel);assert panel_backup is not None
                for index,kind in enumerate(('database','configuration','complete')):
                    panel_backup.kind.setCurrentIndex(index)
                    with dialogs(('Confirm backup','Yes'),('Backup verification','OK')):panel_backup.create();idle(window,60)
                    assert panel_backup.kind.currentData()==kind
                reports=[backup.verify_archive(p) for p in dest.glob('*.jobtool.zip')];assert len(reports)==3
                report=next(r for r in reports if r.manifest['type']=='complete');assert report.complete,report.problems
                with zipfile.ZipFile(report.path) as z:
                    assert not any('Cookies' in n or 'cfg_backups' in n or n.endswith('.env') for n in z.namelist())
                    assert all(b'SYNTHETIC_BROWSER_SECRET' not in z.read(n) and KEY.encode() not in z.read(n) for n in z.namelist())
                assert len(report.manifest['applications'])>=2
                dialog.close();idle(window);window.close();idle(window)
                target=base/'restored';target.mkdir();restored=base/'restored.sqlite3';parent=base/'restored apps';parent.mkdir()
                plan=maintenance.prepare_restore(target,db,report.path,database=restored,application_parent=parent)
                maintenance.activate(target,plan,confirmed=True);assert maintenance.active_database(target,db)==restored
                restored_ws=ApplicationWorkspace(restored,target)
                if identity is not None:
                    restored_ws.bind_application(identity);assert restored_ws.apps.get(identity).storage_key==service.get(identity).storage_key
                    assert all(restored_ws.documents.inspect(identity,d).integrity is Integrity.VERIFIED for d in document_ids)
                    if run_id:assert restored_ws.generation.recovery.inspect_run(run_id).snapshot_available
                    if copy_id:assert restored_ws.working.inspect(identity,copy_id).changed
                    assert (storage/'Job_Description.txt').is_file()
                moved=base/'moved.sqlite3';new_parent=base/'moved apps';new_parent.mkdir()
                relocation=maintenance.prepare_application_relocation(target,restored,target/'Applications',moved,new_parent)
                maintenance.activate(target,relocation,confirmed=True);assert restored.exists() and db.exists()
                newest=base/'new.sqlite3';plan=maintenance.prepare_database_relocation(target,moved,newest)
                def fault(phase):
                    if phase=='journal':raise RuntimeError('Synthetic interrupted activation')
                try:maintenance.activate(target,plan,confirmed=True,fault=fault)
                except RuntimeError:pass
                assert maintenance.pending(target).exists()
                window=MainWindow(project_root=target);window.show();idle(window);assert window.maintenance_blocked;window.close();idle(window)
                maintenance.recover(target);assert not maintenance.pending(target).exists()
                window=MainWindow(project_root=target);window.show();idle(window);assert not window.maintenance_blocked and window.db_path==newest
                return '3 verified backups, restored and relocated copies, original data retained, interrupted journal blocks startup and recovers'
            check('Frozen Qt backup creation, restoration, relocation and recovery',backup_roundtrip)
    finally:
        if window is not None:
            if window.busy:window.request_background_cancellation();idle(window)
            window.close();QApplication.processEvents()
        server.shutdown();server.server_close()
        write(base/'acceptance-result.json',json.dumps({'version':VERSION,'results':RESULTS,'calls':CALLS},indent=2))
        print('RESULT FILE',base/'acceptance-result.json',flush=True)
    return 0 if all(row['status']=='PASS' for row in RESULTS) else 1


if __name__=='__main__':raise SystemExit(main())
