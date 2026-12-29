"""Native release EXE isolation/compatibility smoke (no in-process test hooks)."""
from __future__ import annotations

import json
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import tempfile
import threading
import time
import sys

import verify_portable as native
from jobtool.services.applications import ApplicationService


def main():
    base=Path(tempfile.mkdtemp(prefix='jtb7-exe-',dir=Path.home()/'AppData/Local/Temp'))
    root=base/'existing workspace ü';root.mkdir()
    server=native.ThreadingHTTPServer(('127.0.0.1',0),native.Handler)
    threading.Thread(target=server.serve_forever,daemon=True).start()
    env=native.clean_env(base,server.server_port)
    for k in ('JOBTOOL_WORKER_AUTH','SE_DRIVER_PATH','SE_MANAGER_PATH'):env.pop(k,None)
    gui=None;app=native.QApplication([])
    try:
        # An actually extracted/copy-portable distribution in a path containing
        # Unicode and spaces, inside the synthetic prior source workspace.
        db,_=native.seed(base,root)
        with sqlite3.connect(db) as con:con.execute("DELETE FROM jobs WHERE linkedin_id IS NULL")
        target=root/'dist'/'LinkedInJobTool';shutil.copytree(native.EXE.parent,target)
        native.EXE=target/'LinkedInJobTool.exe';native.WORKER=target/'LinkedInJobToolWorker.exe'
        shutil.copytree(native.ROOT/'examples',root/'examples');shutil.copytree(native.ROOT/'defaults',root/'defaults')
        source=env.copy();source['QT_QPA_PLATFORM']='offscreen';source['PYTHONPATH']=os.pathsep.join((str(native.ROOT),str(native.ROOT/'src')))
        def first():
            nonlocal gui
            gui=native.Native(target,env,root);native.wait(lambda:'Updated' in native.labels(gui.main()))
            assert not (base/'local'/'LinkedInJobTool'/'jobtool.sqlite3').exists()
            return f'own distribution CWD, spaced Unicode path, workspace ancestor, {time.monotonic()-gui.start:.2f} s'
        native.report('Actual release GUI starts from nested distribution',first)
        def conflict():
            second=native.Native(base,env,root)
            try:
                d=second.dialog('LinkedIn Job Tool');assert any('Another Job Tool instance' in v for v in native.labels(d));native.click(d,'OK');assert second.p.wait(10)==2
            finally:
                if second.p.poll() is None:second.p.terminate();second.p.wait(10)
            # The source lock is the very same production implementation.
            command='from jobtool.workspace_lock import WorkspaceLock;\nwith WorkspaceLock(): pass'
            r=subprocess.run([str(native.ROOT/'.venv/Scripts/python.exe'),'-c',command],env=source,cwd=base,capture_output=True,text=True,timeout=10)
            assert r.returncode!=0 and 'WorkspaceBusy' in r.stderr
            return 'second packaged GUI and competing source lock refused'
        native.report('Packaged and source cross-process exclusion',conflict)
        def basic():
            w=gui.main();native.click(w,'Find jobs','TabItem');native.click(w,'Filtering','TabItem');native.click(w,'Run basic filtering')
            def count():
                with sqlite3.connect(db) as con:return con.execute("SELECT count(*) FROM screening_runs WHERE status='BASIC_PASSED'").fetchone()[0]
            native.wait(count);native.find(w,'Run AI screening');return 'canonical deterministic assessment persisted'
        native.report('Actual release local deterministic filtering',basic)
        def ai():
            w=gui.main();before=len(native.CALLS);native.click(w,'Run AI screening');d=gui.dialog('Confirm paid AI screening');native.click(d,'No');assert len(native.CALLS)==before
            native.click(w,'Run AI screening');d=gui.dialog('Confirm paid AI screening');native.click(d,'Yes')
            def count():
                with sqlite3.connect(db) as con:return con.execute("SELECT count(*) FROM screening_runs WHERE status='AI_ACCEPTED'").fetchone()[0]
            native.wait(count);native.find(w,'Run AI screening');assert native.CALLS[before:]==['job_screening'];return '1 loopback request; decline sent none'
        native.report('Actual release AI screening',ai)
        def matching():
            w=gui.main();native.click(w,'Matching','TabItem');before=len(native.CALLS);native.click(w,'Run matching');d=gui.dialog('Confirm paid matching');native.click(d,'Run confirmed plan')
            def count():
                with sqlite3.connect(db) as con:return con.execute("SELECT count(*) FROM matching_runs WHERE status='SUCCEEDED'").fetchone()[0]
            native.wait(count);native.find(w,'Run matching');assert native.CALLS[before:]==['job_matching'];return '1 loopback request; durable matching success'
        native.report('Actual release matching',matching)
        def close_restart():
            nonlocal gui
            assert gui.close()==0;gui=None
            # Open the same existing root with the supported source runtime;
            # use its real Qt window and canonical service, not a second DB.
            code="""from pathlib import Path
from PySide6.QtWidgets import QApplication
from jobtool.workspace_lock import WorkspaceLock
from jobtool.ui import MainWindow
from jobtool.services.applications import ApplicationService
import sys, time
app=QApplication([])
with WorkspaceLock():
 w=MainWindow(project_root=Path(sys.argv[1])); w.show()
 stop=time.monotonic()+15
 while w.busy and time.monotonic()<stop: app.processEvents();time.sleep(.01)
 assert w.db_path==Path(sys.argv[2])
 a=ApplicationService(w.db_path);r=a.create_manual(company='Source Fixture',title='Source-to-frozen interoperability')
 w.close();app.processEvents();print('SOURCE_ID',r.id)
"""
            result=subprocess.run([str(native.ROOT/'.venv/Scripts/python.exe'),'-c',code,str(root),str(db)],env=source,cwd=base,capture_output=True,text=True,timeout=40)
            assert result.returncode==0 and 'SOURCE_ID' in result.stdout,result.stderr[-700:]
            assert any(r.application.vacancy.title=='Source-to-frozen interoperability' for r in ApplicationService(db).list_summaries(include_archived=True))
            unrelated=base/'unrelated cwd ü';unrelated.mkdir();gui=native.Native(unrelated,env,root);native.wait(lambda:'Updated' in native.labels(gui.main()))
            native.click(gui.main(),'Applications','TabItem');time.sleep(1)
            rows=[x.element_info.name for x in gui.main().descendants(control_type='DataItem')]
            assert 'Source-to-frozen interoperability' in rows,rows
            assert gui.close()==0;gui=None
            return 'source created record visible after actual packaged restart; no replacement DB'
        native.report('Actual release/source shared workspace and unrelated CWD restart',close_restart)
        def stale_guard():
            # Use the base interpreter directly so terminating this fixture
            # cannot leave the virtualenv launcher holding an orphan process.
            python=Path(sys.base_prefix)/'python.exe';ready=base/'owner-ready.txt'
            holder_code='from jobtool.workspace_lock import WorkspaceLock, worker_authorisation;\nfrom pathlib import Path\nimport sys,time\nwith WorkspaceLock():\n Path(sys.argv[1]).write_text(worker_authorisation());time.sleep(90)'
            probe_code='from jobtool.workspace_lock import WorkspaceLock;\nwith WorkspaceLock(): pass'
            holder=subprocess.Popen([str(python),'-c',holder_code,str(ready)],env=source,cwd=base)
            child=None
            try:
                token=native.wait(lambda:ready.read_text() if ready.is_file() else None)
                child_env=dict(env,JOBTOOL_WORKER_AUTH=token)
                child=subprocess.Popen([str(native.WORKER)],env=child_env,cwd=base,stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.PIPE,text=True)
                kernel=native.ctypes.WinDLL('kernel32',use_last_error=True)
                kernel.OpenMutexW.argtypes=[native.wintypes.DWORD,native.wintypes.BOOL,native.wintypes.LPCWSTR]
                kernel.OpenMutexW.restype=native.wintypes.HANDLE
                kernel.CloseHandle.argtypes=[native.wintypes.HANDLE]
                def worker_present():
                    h=kernel.OpenMutexW(0x00100000,False,r'Global\LinkedInJobTool.workspace.v1.worker')
                    if h:kernel.CloseHandle(h)
                    return bool(h)
                native.wait(worker_present)
                time.sleep(.25)
                assert child.poll() is None
                # The worker waits on the first JSONL request; no browser is started.
                holder.terminate();holder.wait(10)
                result=subprocess.run([str(python),'-c',probe_code],env=source,cwd=base,capture_output=True,text=True,timeout=10)
                assert result.returncode!=0 and 'WorkspaceBusy' in result.stderr
                out,err=child.communicate('{}\n',timeout=20)
                assert child.returncode==1 and json.loads(out)['type']=='failed',err
                result=subprocess.run([str(python),'-c',probe_code],env=source,cwd=base,capture_output=True,text=True,timeout=10)
                assert result.returncode==0,result.stderr
                return 'surviving release worker blocks GUI restart after owner exit; kernel releases locks after worker exits'
            finally:
                for proc in (child,holder):
                    if proc is not None and proc.poll() is None:proc.terminate();proc.wait(10)
                if ready.exists():ready.unlink()
        native.report('Actual release worker surviving-owner and stale-lock recovery',stale_guard)
        def clean_first_use():
            nonlocal gui
            fresh=base/'fresh local data';fresh.mkdir();fresh_env=dict(env,LOCALAPPDATA=str(fresh))
            fresh_env.pop('OPENAI_API_KEY',None);fresh_env.pop('OPENAI_BASE_URL',None)
            gui=native.Native(base,fresh_env)
            native.click(gui.dialog('LinkedIn Job Tool'),'Cancel');assert gui.p.wait(10)==0;gui=None
            assert not (fresh/'LinkedInJobTool'/'jobtool.sqlite3').exists()
            gui=native.Native(base,fresh_env)
            native.click(gui.dialog('LinkedIn Job Tool'),'New private workspace')
            native.click(gui.dialog('Confirm new workspace'),'Yes')
            native.wait(lambda:'Updated' in native.labels(gui.main()))
            appdata=fresh/'LinkedInJobTool'
            assert (appdata/'jobtool.sqlite3').is_file() and (appdata/'workspace-location.json').is_file()
            assert gui.close()==0;gui=None
            gui=native.Native(base,fresh_env);native.wait(lambda:'Updated' in native.labels(gui.main()))
            assert gui.close()==0;gui=None
            return 'Cancel creates no database; explicit new workspace initialises and is remembered; no credentials required'
        native.report('Actual release first launch, cancel and remembered private workspace',clean_first_use)
    finally:
        if gui:gui.close()
        server.shutdown();server.server_close()
        out=base/'release-startup.json';out.write_text(json.dumps({'results':native.RESULTS,'requests':native.CALLS},indent=2),encoding='utf-8');print('RESULT FILE',out,flush=True)
    return 0 if all(row[1]=='PASS' for row in native.RESULTS) else 1


if __name__=='__main__':raise SystemExit(main())
