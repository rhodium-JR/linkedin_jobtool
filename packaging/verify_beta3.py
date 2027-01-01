"""Private beta.3 native smoke against the actual distribution; loopback only."""
from __future__ import annotations

import json
from pathlib import Path
import sqlite3
import tempfile
import threading
import time
import sys

import verify_portable as native
from jobtool.services.application_workspace import ApplicationWorkspace


class DelayedHandler(native.Handler):
    entered = threading.Event()
    release = threading.Event()
    delay = False

    def do_POST(self):
        if type(self).delay:
            type(self).delay = False
            type(self).entered.set()
            type(self).release.wait(25)
        super().do_POST()


def main():
    capture = Path(sys.argv[1]) if len(sys.argv)>1 else native.ROOT/'build/beta3-screenshots'
    capture.mkdir(parents=True, exist_ok=True)
    screen_app = native.QApplication([])
    screen = native.QGuiApplication.primaryScreen()
    base = Path(tempfile.mkdtemp(prefix='jobtool-beta3-', dir=Path.home()/'AppData/Local/Temp'))
    root = base/'synthetic workspace'; root.mkdir()
    server = native.ThreadingHTTPServer(('127.0.0.1',0),DelayedHandler)
    threading.Thread(target=server.serve_forever,daemon=True).start()
    env = native.clean_env(base,server.server_port)
    gui = None
    try:
        db,_ = native.seed(base,root)
        # Only one eligible job; source service pre-seeds two non-submitted apps.
        with sqlite3.connect(db) as con: con.execute('DELETE FROM jobs WHERE linkedin_id IS NULL')
        service = ApplicationWorkspace(db,root)
        first = service.create_manual(company='Fixture Lab',title='Synthetic generation',description='Synthetic laboratory work and analysis.').record
        second = service.create_manual(company='Other Fixture',title='Synthetic tracking',description='Synthetic engineering role.').record
        gui = native.Native(base,env,root)
        w = gui.main()
        native.report('Actual beta.3 GUI startup',lambda: native.wait(lambda:'Updated' in native.labels(w)))

        def screenshot_sizes():
            native.click(w,'Applications','TabItem')
            native.find(w,'Add new')
            handle=w.handle;dpi=native.ctypes.windll.user32.GetDpiForWindow(handle)/96
            for width,height in ((820,600),(1040,700),(1248,704)):
                a=native.win32gui.GetWindowRect(handle);b=native.win32gui.GetClientRect(handle)
                native.win32gui.SetWindowPos(handle,0,a[0],a[1],int(width*dpi)+a[2]-a[0]-b[2],int(height*dpi)+a[3]-a[1]-b[3],native.win32con.SWP_NOZORDER|native.win32con.SWP_NOACTIVATE)
                time.sleep(.5);im=screen.grabWindow(handle);assert not im.isNull()
                assert im.save(str(capture/f'Beta3_Applications_{width}x{height}.png'))
            return f'DPI factor {dpi:g}; actual release window at three logical sizes'
        native.report('Native Applications screenshots',screenshot_sizes)

        def select_record(title):
            data=native.find(w,title,'DataItem')
            # UIA selection pattern (no screen-coordinate mouse injection).
            data.iface_selection_item.Select()
            native.find(w,'Open application folder')

        def delay_screening():
            native.click(w,'Find jobs','TabItem');native.click(w,'Filtering','TabItem')
            native.click(w,'Run basic filtering')
            def count(table,status):
                with sqlite3.connect(db) as con:return con.execute(f'SELECT count(*) FROM {table} WHERE status=?',(status,)).fetchone()[0]
            native.wait(lambda:count('screening_runs','BASIC_PASSED'))
            native.click(w,'Run AI screening');d=gui.dialog('Confirm paid AI screening')
            before=len(native.CALLS);native.click(d,'No');assert len(native.CALLS)==before
            native.click(w,'Run AI screening');d=gui.dialog('Confirm paid AI screening')
            DelayedHandler.entered.clear();DelayedHandler.release.clear();DelayedHandler.delay=True
            native.click(d,'Yes');assert DelayedHandler.entered.wait(10)
            try:
                start=time.monotonic()
                native.click(w,'Applications','TabItem');native.find(w,'Add new')
                native.click(w,'Job Database','TabItem');native.find(w,'Reset filters')
                native.click(w,'Applications','TabItem');native.find(w,'Add new')
                elapsed=time.monotonic()-start
                assert not DelayedHandler.release.is_set() and len(native.CALLS)==before
                screen.grabWindow(w.handle).save(str(capture/'Beta3_Applications_during_AI_screening.png'))
            finally:DelayedHandler.release.set()
            native.wait(lambda:count('screening_runs','AI_ACCEPTED'))
            assert native.CALLS[before:]==['job_screening']
            return f'Navigation and independent Add new availability during delayed mock request; {elapsed:.2f}s; decline sent none'
        native.report('Actual release delayed AI screening and responsive navigation',delay_screening)

        def generation():
            native.click(w,'Applications','TabItem')
            # Create an application through the real menu. The production
            # creation action selects its result, avoiding UIA table selection.
            native.click(w,'Add new')
            def menu_item():
                for top in gui.app.windows():
                    for item in top.descendants(control_type='MenuItem'):
                        if item.element_info.name=='Add from existing vacancy' and item.is_enabled():return item
            native.wait(menu_item,timeout=8).invoke()
            native.click(gui.dialog('Select canonical vacancy'),'OK')
            native.click(gui.dialog('Review vacancy before application'),'Continue')
            native.find(w,'Open application folder')
            print('Native generation: created and selected canonical vacancy application',flush=True)
            new=next(row.application for row in service.apps.list_summaries() if row.application.vacancy.title=='Synthetic Research Engineer')
            native.click(w,'Preparation','TabItem');native.click(w,'Preflight');native.find(w,'Review and run')
            print('Native generation: preflight enabled',flush=True)
            before=len(native.CALLS)
            native.click(w,'Review and run');d=gui.dialog('Authorise paid AI generation')
            native.click(d,'Decline');assert len(native.CALLS)==before
            print('Native generation: decline sent no requests',flush=True)
            native.click(w,'Preflight');native.find(w,'Review and run');native.click(w,'Review and run');d=gui.dialog('Authorise paid AI generation')
            DelayedHandler.entered.clear();DelayedHandler.release.clear();DelayedHandler.delay=True
            native.click(d,'Authorise exact plan');assert DelayedHandler.entered.wait(10)
            try:
                native.click(w,'Job Database','TabItem');native.find(w,'Reset filters')
                native.click(w,'Applications','TabItem');native.find(w,'Add new')
                screen.grabWindow(w.handle).save(str(capture/'Beta3_Applications_during_generation.png'))
                assert len(native.CALLS)==before
            finally:DelayedHandler.release.set()
            service.bind_application(new.id)
            folder=service.documents.folder(new.id)
            native.wait(lambda:(folder/'CV.tex').is_file() and (folder/'Cover_Letter.tex').is_file(),timeout=60)
            assert folder.name=='(Fixture Lab) Synthetic Research Engineer'
            with sqlite3.connect(db) as con:
                assert con.execute("SELECT count(*) FROM application_generation_runs WHERE application_id=? AND status='succeeded'",(new.id,)).fetchone()[0]==1
                assert con.execute("SELECT count(*) FROM application_documents WHERE application_id=?",(new.id,)).fetchone()[0]>=2
            native.click(w,'Overview','TabItem');native.find(w,'Open CV');native.find(w,'Open cover letter')
            screen.grabWindow(w.handle).save(str(capture/'Beta3_Applications_registered_documents.png'))
            return f'Full generation and editable documents verified through actual GUI; {len(native.CALLS)-before} loopback requests'
        native.report('Actual release delayed Full generation and automatic document publication',generation)
        # If a UIA step fails with a confirmation left open, dismiss it rather
        # than risking authorisation while attempting the subsequent smoke.
        for top in gui.app.windows():
            if top.window_text()=='Authorise paid AI generation':
                native.click(top,'Decline')

        def settings():
            native.click(w,'Settings');d=gui.dialog('Settings')
            native.find(d,'Change folder');screen.grabWindow(d.handle).save(str(capture/'Beta3_Settings_output_folder.png'))
            native.click(d,'Close');return 'Change folder button available in actual Settings'
        native.report('Native output folder setting',settings)
        native.report('Clean native shutdown',lambda: gui.close()==0 or (_ for _ in ()).throw(RuntimeError('nonzero shutdown')))
        gui=None
    finally:
        DelayedHandler.release.set()
        if gui:gui.close()
        server.shutdown();server.server_close()
        (capture/'beta3-native-results.json').write_text(json.dumps({'results':native.RESULTS,'loopback_calls':native.CALLS},indent=2),encoding='utf-8')
        print('RESULTS',json.dumps(native.RESULTS),flush=True)


if __name__=='__main__':
    main()
    raise SystemExit(1 if any(row[1]!='PASS' for row in native.RESULTS) else 0)
