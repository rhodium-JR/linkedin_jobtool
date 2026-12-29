"""Opt-in native test of the actual portable Windows executables.

Uses a fresh temporary workspace and a loopback-only fake Responses service.
No external account, actual personal configuration or real URLs are opened.
Run from the repository with its venv; not included in the release.
"""
from __future__ import annotations
import ctypes
from ctypes import wintypes
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
from types import SimpleNamespace

from pywinauto import Application
import win32api
import win32con
import win32gui
import win32process
from PySide6.QtWidgets import QApplication
from PySide6.QtGui import QGuiApplication

ROOT=Path(__file__).resolve().parents[1]
sys.path[:0]=[str(ROOT/'src'),str(ROOT/'tests')]
from jobtool.data import initialize, connect
from jobtool.services.job_domain import SQLiteJobDomainService, ScrapeRunStatus
from jobtool.services.scraping import SearchDefinition, ExtractedJob, ScrapingSummary
from jobtool.services import workspace_maintenance as maintenance, backup_schedule as schedule, workspace_backup as backup
from test_application_preparation import CV, LETTER, write
from test_ai_application import output
from test_ai_matching_provider import envelope, payload
from test_candidate_evidence import PROFILE_TEXT
from test_ai_screening import reply

EXE=ROOT/'dist/LinkedInJobTool/LinkedInJobTool.exe'
WORKER=EXE.with_name('LinkedInJobToolWorker.exe')
RESULTS=[]
CALLS=[]


def wait(predicate, timeout=25):
    start=time.monotonic()
    while time.monotonic()-start<timeout:
        try:
            value=predicate()
            if value:return value
        except Exception:pass
        time.sleep(.15)
    raise TimeoutError('Condition not reached')


class Handler(BaseHTTPRequestHandler):
    def log_message(self,*_):pass
    def do_POST(self):
        # Never forward a request to an external provider.
        try:
            assert self.path=='/v1/responses'
            assert self.headers.get('Authorization')=='Bearer synthetic-local-acceptance-key'
            request=json.loads(self.rfile.read(int(self.headers['Content-Length'])))
            schema=request['text']['format']; name=schema.get('name','text'); contents=json.loads(request['input'])
            if name=='job_screening': text=reply().text if hasattr(reply(),'text') else json.dumps({'summary':'Synthetic work','job_type':'Industry','phd_requirement':'Not required','subject_area':'Research','seniority':'Mid','experience_years':2.5,'working_language':'English','decision':'KEEP','bin_reason':None,'reason':'Synthetic rationale'})
            elif name.startswith('job_matching'):text=json.dumps(payload())
            elif name.startswith('application_'):text=output(name.split('_')[1].upper(),SimpleNamespace(input_json=request['input']))
            elif name=='text':
                stage=contents.get('stage')
                if stage not in ('P04','P07','P09','P10'):
                    stage='P04' if 'prepared_cv' in contents.get('materials',{}) else 'P07'
                text=output(stage,SimpleNamespace(input_json=request['input']))
            else:raise ValueError(name)
            result=envelope(content=[{'type':'output_text','text':text,'annotations':[]}])
            CALLS.append(name)
            body=json.dumps(result).encode();self.send_response(200);self.send_header('Content-Type','application/json');self.send_header('Content-Length',str(len(body)));self.end_headers();self.wfile.write(body)
        except Exception as exc:
            print('Mock handler failed',type(exc).__name__,str(exc)[:100],flush=True);self.send_error(400)


def report(name,fn):
    try:
        value=fn();RESULTS.append((name,'PASS',str(value or '')));print('PASS',name,value or '',flush=True);return value
    except Exception as exc:
        RESULTS.append((name,'NOT VERIFIED',type(exc).__name__+': '+str(exc)[:300]));print('NOT VERIFIED',name,type(exc).__name__,str(exc)[:300],flush=True)
        return None


def clean_env(base,port):
    # Deliberately omit credentials, interpreter paths and unrelated model options.
    env={k:v for k,v in os.environ.items() if not (k.startswith(('PYTHON','OPENAI','QT_','FILTER_','MATCHING_','APPLICATION_','LINKEDIN_')) or k.endswith('_PROXY'))}
    env.update(LOCALAPPDATA=str(base/'local'),PATH=str(Path(os.environ['SystemRoot'])/'System32'),QT_QPA_PLATFORM='windows',NO_PROXY='127.0.0.1,localhost')
    env['OPENAI_BASE_URL']=f'http://127.0.0.1:{port}/v1';env['OPENAI_API_KEY']='synthetic-local-acceptance-key'
    return env


def seed(base,root):
    db=base/'db.sqlite3';initialize(db)
    stamp=datetime.now(timezone.utc).isoformat();domain=SQLiteJobDomainService(db)
    search=SearchDefinition('Native synthetic','UK','https://www.linkedin.com/jobs/search/?keywords=fixture')
    run=domain.start_scrape_run((search,))
    domain.record_observation(run,ExtractedJob(linkedin_id='1234567890',url='https://www.linkedin.com/jobs/view/1234567890/',title='Synthetic Research Engineer',company='Fixture Lab',location='London',date_text='Today',company_url=None,insights=(),description='Synthetic laboratory work.',search_name=search.name,search_country=search.country,search_url=search.url))
    domain.finish_scrape_run(run,ScrapeRunStatus.SUCCEEDED,ScrapingSummary(searches_selected=1,searches_started=1,searches_completed=1,jobs_discovered=1,new_jobs=1))
    # Older synthetic vacancy population, separate from the last recorded run.
    with connect(db) as con:
        con.executemany('INSERT INTO jobs(title,company,location,description,first_seen,last_seen) VALUES(?,?,?,?,?,?)',[(f'Historical fixture {i}','Synthetic Co','UK','Synthetic archival job','2025-01-01T12:00:00+00:00',stamp) for i in range(1000)])
    write(root/'searches/Search_list.py',"def search_list(): return [('Native synthetic', 'UK', 'https://www.linkedin.com/jobs/search/?keywords=fixture')]\n")
    # Keep only the nominated synthetic vacancy eligible for mocked paid work.
    write(root/'filters/Basic_filters.py',"def get_filters(): return [('Historical fixture', 'Synthetic archival exclusion')], [], [], []\n")
    write(root/'prompts/Candidate_Profile.txt',PROFILE_TEXT)
    write(root/'My_Profile/Master_CV.tex',CV);write(root/'My_Profile/Cover_Letter_Template.tex',LETTER)
    write(root/'My_Profile/Feedback_Notes.txt','Synthetic feedback: be concise.')
    write(root/'.env','FILTER_MODEL=synthetic-model\nMATCHING_MODEL=synthetic-model\nAPPLICATION_MODEL=synthetic-model\n')
    write(root/'user_data/active_database.json',json.dumps({'version':1,'database':str(db)}))
    dest=base/'backups';dest.mkdir();schedule.configure(root,enabled=False,destination=dest,kind='complete',frequency='weekly',retain=5)
    return db,dest


class Native:
    def __init__(self, base, env, root=None):
        self.base=base;self.env=env;self.root=root
        start=time.monotonic();self.p=subprocess.Popen([str(EXE)]+(['--workspace',str(root)] if root else []),cwd=base,env=env)
        self.app=Application(backend='uia').connect(process=self.p.pid,timeout=30)
        self.start=start
    def top(self,title):
        return self.app.window(title=title).wrapper_object()
    def main(self):return wait(lambda:self.top('LinkedIn Job Tool'))
    def dialog(self,title):
        def locate():
            for top in self.app.windows():
                if top.window_text()==title:return top
                for candidate in top.descendants(control_type='Window'):
                    if candidate.element_info.name==title and candidate.is_visible():return candidate
            return None
        return wait(locate)
    def close(self):
        if self.p.poll() is not None:return self.p.returncode
        try:
            win32gui.PostMessage(self.main().handle,win32con.WM_CLOSE,0,0)
            self.p.wait(10)
        except Exception:
            self.p.terminate();self.p.wait(10)
        return self.p.returncode


def find(w,title,kind='Button'):
    return wait(lambda:next((x for x in w.descendants(control_type=kind) if x.element_info.name==title and x.is_visible() and x.is_enabled()),None))


def click(w,title,kind='Button'):
    control=find(w,title,kind)
    if kind=='TabItem':control.select()
    elif kind=='ListItem':control.select()
    else:control.invoke()
    time.sleep(.25)
    return control


def labels(w):return [x.element_info.name for x in w.descendants(control_type='Text') if x.is_visible()]


def main():
    screen_app=QApplication([]);screen=QGuiApplication.primaryScreen()
    capture=Path(sys.argv[1]) if len(sys.argv)>1 else Path(r'C:\workspace\jobtool-beta-verification');capture.mkdir(parents=True,exist_ok=True)
    base=Path(tempfile.mkdtemp(prefix='jtb-',dir=Path.home()/'AppData/Local/Temp'));root=base/'p';root.mkdir()
    server=ThreadingHTTPServer(('127.0.0.1',0),Handler);threading.Thread(target=server.serve_forever,daemon=True).start()
    env=clean_env(base,server.server_port)
    gui=None
    try:
        # Fresh private workspace first-launch path, with no synthetic user data yet.
        def first():
            nonlocal gui
            gui=Native(base,env)
            modal=gui.dialog('LinkedIn Job Tool');click(modal,'New private workspace')
            click(gui.dialog('Confirm new workspace'),'Yes')
            w=gui.main();wait(lambda:'Updated' in labels(w))
            assert (base/'local'/'LinkedInJobTool'/'jobtool.sqlite3').exists()
            assert (base/'local'/'LinkedInJobTool'/'workspace-location.json').exists()
            assert gui.close()==0;gui=None
        report('Clean first launch, database and remembered workspace',first)
        if gui:gui.close();gui=None
        db,dest=seed(base,root)
        gui=Native(base,env,root);w=gui.main()
        report('Existing private workspace and relocated database startup',lambda:wait(lambda:'Updated' in labels(w)) and f'{time.monotonic()-gui.start:.2f} s to Dashboard')
        def screenshot_sizes():
            handle=gui.main().handle;dpi=ctypes.windll.user32.GetDpiForWindow(handle)/96
            for width,height in ((820,600),(1040,700),(1248,704)):
                # Adjust frame dimensions to target exact client pixels.
                a=win32gui.GetWindowRect(handle);b=win32gui.GetClientRect(handle)
                win32gui.SetWindowPos(handle,0,a[0],a[1],int(width*dpi)+a[2]-a[0]-b[2],int(height*dpi)+a[3]-a[1]-b[3],win32con.SWP_NOZORDER|win32con.SWP_NOACTIVATE)
                time.sleep(.6);im=screen.grabWindow(handle);assert not im.isNull();im.save(str(capture/f'Packaged_dashboard_{width}x{height}.png'))
            h=win32api.OpenProcess(win32con.PROCESS_QUERY_INFORMATION|win32con.PROCESS_VM_READ,False,gui.p.pid)
            mem=win32process.GetProcessMemoryInfo(h)['WorkingSetSize'];h.Close()
            return f'DPR {dpi}; idle working set {mem/1024**2:.1f} MiB'
        report('Native Dashboard at three logical sizes and memory',screenshot_sizes)
        def settings():
            click(w,'Settings');d=gui.dialog('Settings');wait(lambda:any('Configuration root'==v for v in labels(d)))
            screen.grabWindow(d.handle).save(str(capture/'Packaged_settings.png'))
            try:
                for category in ('Scraping','Filtering','Prompt Manager','Appearance & prefs','Backup & storage'):
                    click(d,category,'ListItem')
                    heading='Appearance and preferences' if category=='Appearance & prefs' else category
                    wait(lambda:heading in labels(d),timeout=5)
            finally:
                click(d,'Close');time.sleep(.5)
            return 'Verified five Settings category headings'
        report('Settings categories and shipped resources',settings)
        def tab(name):click(w,name,'TabItem');time.sleep(.5)
        def recorded(table,status):
            with sqlite3.connect(db) as con:
                return con.execute(f"SELECT count(*) FROM {table} AS a JOIN jobs AS j ON j.id=a.job_id WHERE j.linkedin_id='1234567890' AND a.status=?",(status,)).fetchone()[0]
        def basic():
            tab('Find jobs');tab('Filtering');click(w,'Run basic filtering')
            wait(lambda:recorded('screening_runs','BASIC_PASSED'));find(w,'Run AI screening');return 'Recorded basic assessment for nominated vacancy'
        report('Basic filtering with default unprocessed scope',basic)
        def ai_screen():
            before=len(CALLS);click(w,'Run AI screening');d=gui.dialog('Confirm paid AI screening');assert len(CALLS)==before;click(d,'No');time.sleep(.5);assert len(CALLS)==before
            click(w,'Run AI screening');d=gui.dialog('Confirm paid AI screening');assert len(CALLS)==before;click(d,'Yes');wait(lambda:recorded('screening_runs','AI_ACCEPTED'));find(w,'Run AI screening');assert CALLS[before:]==['job_screening']
            return 'One loopback request and successful assessment; declined plan sent none'
        report('AI screening local mocked HTTP and confirmation',ai_screen)
        def match():
            tab('Matching');before=len(CALLS);click(w,'Run matching');d=gui.dialog('Confirm paid matching');assert len(CALLS)==before
            click(d,'Run confirmed plan');wait(lambda:recorded('matching_runs','SUCCEEDED'));find(w,'Run matching');assert CALLS[before:]==['job_matching'];return 'One loopback request and successful assessment'
        report('Matching local mocked HTTP and confirmation',match)
        def job_database():
            tab('Job Database');click(w,'Reset filters');time.sleep(.5);screen.grabWindow(w.handle).save(str(capture/'Packaged_job_database.png'))
            return 'Database loaded and filters reset'
        report('Job Database browsing and reset',job_database)
        def analytics():
            tab('Analytics')
            for name in ('Application activity','Recruitment outcomes','Matching effectiveness','Scraping and screening','AI usage'):
                tab(name);time.sleep(.7)
            screen.grabWindow(w.handle).save(str(capture/'Packaged_analytics.png'));return 'All five tabs selected'
        report('All five native Analytics tabs',analytics)
        def backup_ui():
            click(w,'Settings');d=gui.dialog('Settings');click(d,'Backup & storage','ListItem');time.sleep(.5);click(d,'Create backup');click(gui.dialog('Confirm backup'),'Yes');verified=gui.dialog('Backup verification');screen.grabWindow(verified.handle).save(str(capture/'Packaged_backup_verified.png'));click(verified,'OK');wait(lambda:list(dest.glob('*.jobtool.zip')));archive=list(dest.glob('*.jobtool.zip'))[0];info=backup.verify_archive(archive);assert info.complete;click(d,'Close');return f'{info.status}; manifest build {info.manifest["build"]}'
        report('Complete workspace backup from packaged UI and independent verification',backup_ui)
        def conflict():
            second=Native(base,env,root);dialog=second.dialog('LinkedIn Job Tool');assert any('Another Job Tool instance' in v for v in labels(dialog));click(dialog,'OK');assert second.p.wait(10)==2;return 'Second GUI refused'
        report('Conflicting packaged GUI',conflict)
        report('Idle close',lambda:True if gui.close()==0 else (_ for _ in ()).throw(RuntimeError('Non-zero exit')));gui=None
        def restart():
            nonlocal gui
            gui=Native(base,env,root);wait(lambda:'Updated' in labels(gui.main()));assert maintenance.active_database(root,base/'unused.sqlite3')==db;assert not (base/'unused.sqlite3').exists();assert gui.close()==0;gui=None
        report('Restart with same preferences and relocated DB',restart)
        def worker():
            r=subprocess.run([str(WORKER)],input='{}\n',text=True,capture_output=True,env=env,cwd=base,timeout=20);assert r.returncode==2;assert json.loads(r.stdout)['error']['type']=='WorkspaceBusy';return 'Unauthorised standalone worker refuses execution with structured JSONL error'
        report('Actual frozen standalone worker rejection',worker)
    finally:
        if gui:gui.close()
        server.shutdown();server.server_close()
        (capture/'packaged-acceptance-results.json').write_text(json.dumps({'results':RESULTS,'loopback_calls':CALLS},indent=2),encoding='utf-8')
        print('RESULTS',json.dumps(RESULTS),flush=True)


if __name__=='__main__':
    main()
    raise SystemExit(1 if any(result[1]!='PASS' for result in RESULTS) else 0)
