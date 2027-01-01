"""Native private Beta.4 acceptance of the actual distribution (loopback only)."""
from __future__ import annotations

import json
from pathlib import Path
import sqlite3
import sys
import tempfile
import threading
import time
import traceback

import verify_portable as native
from openpyxl import load_workbook
from jobtool.services.application_artifacts import ApplicationArtifactStore
from jobtool.services.application_workspace import ApplicationWorkspace
from jobtool.services.applications import ApplicationService
from jobtool.services import workspace_maintenance as maintenance, workspace_backup as backup


class DelayedHandler(native.Handler):
    entered=threading.Event()
    release=threading.Event()
    delay=False

    def do_POST(self):
        if type(self).delay:
            type(self).delay=False
            type(self).entered.set()
            type(self).release.wait(120)
        super().do_POST()


def main():
    capture=Path(sys.argv[1]) if len(sys.argv)>1 and not sys.argv[1].startswith('--') else native.ROOT/'build/beta4-screenshots'
    capture.mkdir(parents=True,exist_ok=True)
    screen_app=native.QApplication([]);screen=native.QGuiApplication.primaryScreen()
    base=Path(tempfile.mkdtemp(prefix='jobtool-beta4-',dir=Path.home()/'AppData/Local/Temp'))
    root=base/'synthetic workspace';root.mkdir()
    server=native.ThreadingHTTPServer(('127.0.0.1',0),DelayedHandler)
    threading.Thread(target=server.serve_forever,daemon=True).start()
    env=native.clean_env(base,server.server_port)
    gui=None
    try:
        db,dest=native.seed(base,root)
        with sqlite3.connect(db) as con:
            con.execute('DELETE FROM jobs WHERE linkedin_id IS NULL')
            job=con.execute('SELECT id FROM jobs').fetchone()[0]
        apps=ApplicationService(db)
        historical=apps.create_from_job(job)
        original=ApplicationArtifactStore(root/'Applications').application_directory(historical,create=True)
        (original/'Notes.txt').write_text('Synthetic retained note',encoding='utf-8')
        submitted=apps.create_manual(company='Synthetic Employer',title='=Literal position',location='Berlin',
                                    notes='Synthetic private note not for export')
        apps.record_submission(submitted.id,'2026-12-15')
        gui=native.Native(base,env,root);w=gui.main()
        native.report('Actual Beta.4 GUI startup',lambda:native.wait(lambda:'Updated' in native.labels(w)))

        def menu_item(title):
            def locate():
                for top in gui.app.windows():
                    for item in top.descendants(control_type='MenuItem'):
                        if item.element_info.name==title and item.is_enabled():return item
            return native.wait(locate,timeout=10)

        def choose(combo,choice):
            try:combo.select(choice)
            except Exception:
                # Qt's native combo can expose no selectable UIA list children.
                # Focus only this disposable test window and select its last item.
                if choice!='Convert historical folder name':raise
                combo.set_focus();combo.type_keys('{END}',set_foreground=True)
            time.sleep(.25)

        def open_application():
            native.click(w,'Applications','TabItem')
            native.click(w,'Add new');menu_item('Add from existing vacancy').invoke()
            d=gui.dialog('Select canonical vacancy');native.click(d,'OK')
            native.click(gui.dialog('Review vacancy before application'),'Continue')
            native.find(w,'Open application folder')
            time.sleep(.35)

        def screenshot_sizes():
            native.click(w,'Applications','TabItem')
            handle=w.handle;dpi=native.ctypes.windll.user32.GetDpiForWindow(handle)/96
            for width,height in ((820,600),(1040,700),(1248,704)):
                a=native.win32gui.GetWindowRect(handle);b=native.win32gui.GetClientRect(handle)
                native.win32gui.SetWindowPos(handle,0,a[0],a[1],int(width*dpi)+a[2]-a[0]-b[2],int(height*dpi)+a[3]-a[1]-b[3],native.win32con.SWP_NOZORDER|native.win32con.SWP_NOACTIVATE)
                time.sleep(.45);image=screen.grabWindow(handle);assert not image.isNull()
                assert image.save(str(capture/f'Beta4_Applications_{width}x{height}.png'))
            return f'DPI factor {dpi:g}; three logical sizes'
        native.report('Actual release native sizes',screenshot_sizes)

        def export():
            native.click(w,'Applications','TabItem');native.click(w,'Export to Excel')
            d=gui.dialog('Export application history to Excel')
            output=base/'Example_application_history.xlsx'
            edits=[e for e in d.descendants(control_type='Edit') if e.is_enabled()]
            target=next(e for e in edits if e.iface_value.CurrentValue.lower().endswith('.xlsx'))
            target.iface_value.SetValue(str(output))
            summary=native.find(d,'Include summary counts','CheckBox');summary.toggle()
            screen.grabWindow(d.handle).save(str(capture/'Beta4_Excel_export_dialog.png'))
            native.click(d,'Export');native.wait(output.is_file)
            book=load_workbook(output);sheet=book['Applications']
            assert sheet.max_row==2 and sheet['A2'].value.date().isoformat()=='2026-12-15'
            assert sheet['C2'].value=='=Literal position' and sheet['C2'].data_type=='s'
            assert sheet.freeze_panes=='A2' and 'Summary' in book.sheetnames
            assert all('Synthetic private note' not in str(cell.value) for row in sheet for cell in row)
            book.close()
            (capture/output.name).write_bytes(output.read_bytes())
            return 'Actual GUI exported one real submitted row; date, filters, literal text and summary inspected'
        native.report('Actual release Excel export and workbook inspection',export)

        def prepare_and_confirm(*,decline=False,delay=False):
            native.click(w,'Preparation','TabItem');native.click(w,'Preflight')
            native.find(w,'Review and run');native.click(w,'Review and run')
            d=gui.dialog('Authorise paid AI generation')
            if delay:
                DelayedHandler.entered.clear();DelayedHandler.release.clear();DelayedHandler.delay=True
            native.click(d,'Decline' if decline else 'Authorise exact plan')

        def queue():
            changed='--changed' in sys.argv
            def recorded(status):
                with sqlite3.connect(db) as con:
                    return con.execute('SELECT count(*) FROM screening_runs WHERE job_id=? AND status=?',(job,status)).fetchone()[0]
            native.click(w,'Find jobs','TabItem');native.click(w,'Filtering','TabItem')
            native.click(w,'Run basic filtering');native.wait(lambda:recorded('BASIC_PASSED'))
            native.click(w,'Run AI screening');d=gui.dialog('Confirm paid AI screening')
            DelayedHandler.entered.clear();DelayedHandler.release.clear();DelayedHandler.delay=True
            before=len(native.CALLS);native.click(d,'Yes');assert DelayedHandler.entered.wait(15)
            print('Primary screening delayed',flush=True)
            try:
                native.click(w,'Job Database','TabItem');native.find(w,'Reset filters')
                open_application();print('Opened application during screening',flush=True)
                prepare_and_confirm(decline=True);assert len(native.CALLS)==before
                prepare_and_confirm();native.find(w,'Tasks (1 queued)')
                print('One approved queued generation',flush=True)
                if changed:apps.set_archived(historical.id,True)
                else:screen.grabWindow(w.handle).save(str(capture/'Beta4_Applications_authorised_task.png'))
            finally:DelayedHandler.release.set()
            native.wait(lambda:recorded('AI_ACCEPTED'),timeout=50)
            print('Primary screening persisted',flush=True)
            workspace=ApplicationWorkspace(db,root)
            if changed:
                time.sleep(3)
                assert not workspace.repository.run_history(historical.id)
                assert native.CALLS[before:]==['job_screening'],native.CALLS[before:]
                return 'Archived queued target sent no generation requests'
            native.wait(lambda:any(r.status.value=='succeeded' for r in workspace.repository.run_history(historical.id)),timeout=100)
            print('Queued generation persisted',flush=True)
            assert native.CALLS[before:].count('job_screening')==1
            assert len(native.CALLS)>before+1
            with sqlite3.connect(db) as con:
                native.wait(lambda:con.execute('SELECT count(*) FROM application_documents WHERE application_id=?',(historical.id,)).fetchone()[0]>=3,timeout=40)
            # Durable success precedes registration and the GUI completion callback.
            # Do not request window closure while that task is still settling.
            time.sleep(3)
            print('Registered documents; current native status:',native.labels(gui.main())[:18],flush=True)
            return f'Queued generation auto-started after screening ({len(native.CALLS)-before} total local invocations)'
        if '--backup-only' not in sys.argv:
            native.report('Actual release approved queue and responsive navigation',queue)
        DelayedHandler.release.set()

        def convert():
            nonlocal gui,w
            # Reopen the disposable workspace independently of UIA selection caches.
            assert gui.close()==0
            gui=native.Native(base,env,root);w=gui.main()
            native.wait(lambda:'Updated' in native.labels(w))
            print('Restarted before conversion',flush=True)
            open_application()
            print('Opened historical application',flush=True)
            native.click(w,'Overview','TabItem')
            combo=[e for e in w.descendants(control_type='ComboBox') if e.is_visible() and e.is_enabled()][-1]
            choose(combo,'Convert historical folder name');print('Conversion action selected',flush=True);native.click(w,'Go')
            d=gui.dialog('Review historical folder conversion')
            screen.grabWindow(d.handle).save(str(capture/'Beta4_folder_conversion_preview.png'))
            native.click(d,'Prepare verified copy')
            d=gui.dialog('Activate converted folder');native.click(d,'Activate validated copy')
            new=native.wait(lambda:p if (p:=maintenance.active_database(root,db))!=db else None,timeout=35)
            service=ApplicationWorkspace(new,root);service.bind_application(historical.id)
            folder=service.documents.folder(historical.id)
            assert folder.name=='(Fixture Lab) Synthetic Research Engineer'
            assert (folder/'Notes.txt').read_text()=='Synthetic retained note' and original.exists()
            runs=service.repository.run_history(historical.id);assert runs
            assert service.generation.recovery.inspect_run(runs[-1].id).snapshot_available
            assert all(service.documents.inspect(historical.id,d.id).integrity.value=='verified'
                       for d in service.repository.document_history(historical.id))
            native.find(w,'Open CV');screen.grabWindow(w.handle).save(str(capture/'Beta4_converted_application.png'))
            return f'Actual GUI converted UUID folder; staged database activated; {len(runs)} run retained; previous folder retained'
        if '--changed' not in sys.argv and '--backup-only' not in sys.argv and '--queue-only' not in sys.argv:
            native.report('Actual release historical folder conversion and retained output integrity',convert)

        def restart_and_backup():
            nonlocal gui,w
            assert gui.close()==0;gui=native.Native(base,env,root);w=gui.main()
            print('Restarted successfully',flush=True)
            native.wait(lambda:'Updated' in native.labels(w))
            native.click(w,'Settings');d=gui.dialog('Settings');print('Settings opened',flush=True)
            native.click(d,'Backup & storage','ListItem');time.sleep(.5);print('Backup page opened',flush=True)
            native.click(d,'Create backup');native.click(gui.dialog('Confirm backup'),'Yes');print('Backup confirmed',flush=True)
            verified=gui.dialog('Backup verification')
            screen.grabWindow(verified.handle).save(str(capture/'Beta4_backup_verification.png'))
            native.click(verified,'OK');native.wait(lambda:list(dest.glob('*.jobtool.zip')))
            archive=max(dest.glob('*.jobtool.zip'),key=lambda p:p.stat().st_mtime)
            info=backup.verify_archive(archive);assert info.complete,info.problems
            native.click(d,'Close');return 'Actual GUI restart, active database pointer and complete archive independently verified'
        if '--changed' not in sys.argv and '--queue-only' not in sys.argv:
            def diagnose_backup():
                try:return restart_and_backup()
                except Exception:
                    traceback.print_exc()
                    print('Native synthetic window titles:',[t.window_text() for t in gui.app.windows()],flush=True)
                    raise
            native.report('Actual release restart and backup',diagnose_backup)
        native.report('Clean native shutdown',lambda:gui.close()==0 or (_ for _ in ()).throw(RuntimeError('nonzero shutdown')))
        gui=None
    finally:
        DelayedHandler.release.set()
        if gui:gui.close()
        server.shutdown();server.server_close()
        (capture/('beta4-native-changed-results.json' if '--changed' in sys.argv else 'beta4-native-backup-results.json' if '--backup-only' in sys.argv else 'beta4-native-queue-results.json' if '--queue-only' in sys.argv else 'beta4-native-results.json')).write_text(json.dumps({'results':native.RESULTS,'loopback_calls':native.CALLS},indent=2),encoding='utf-8')
        print('RESULTS',json.dumps(native.RESULTS),flush=True)


if __name__=='__main__':
    main()
    raise SystemExit(1 if any(row[1]!='PASS' for row in native.RESULTS) else 0)
