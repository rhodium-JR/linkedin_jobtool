"""Synthetic workspace archives, relocation/recovery, privacy and native UI."""
from datetime import datetime, timezone, timedelta
from contextlib import closing
from pathlib import Path
import json
import os
import sqlite3
import tempfile
import time
import zipfile

import pytest

from jobtool.data import initialize, validate_application_database
from jobtool.services import workspace_backup as backup, workspace_maintenance as maintenance, backup_schedule as schedule
from jobtool.services.application_workspace import ApplicationWorkspace
from jobtool.services.application_documents import ApplicationDocuments, Integrity
from jobtool.services.application_working_copies import ApplicationWorkingCopies
from jobtool.services.application_config import ApplicationOperation
from jobtool.services.applications import ApplicationService
from jobtool.services.contracts import TaskContext, TaskCancelled
from test_application_execution import durable, start
from test_application_preparation import project, application, write


@pytest.fixture
def isolated(monkeypatch):
    for key in tuple(os.environ):
        if key in backup.MODEL_KEYS or key in backup.MATERIAL_TARGETS or key=='OPENAI_API_KEY':monkeypatch.delenv(key,raising=False)
    short=Path.home()/'AppData/Local/Temp'
    with tempfile.TemporaryDirectory(prefix='jbtest-',dir=short if short.is_dir() else None) as name:
        base=Path(name);root=base/'p';root.mkdir();dest=base/'b';dest.mkdir();database=base/'db.sqlite3';initialize(database)
        yield base,root,dest,database


def test_database_backup_wal_and_configuration_privacy(isolated):
    base,root,dest,db=isolated
    with closing(sqlite3.connect(db)) as connection:
        connection.execute('PRAGMA journal_mode=WAL'); connection.execute('CREATE TABLE synthetic_wal(value)');connection.execute('INSERT INTO synthetic_wal VALUES (42)');connection.commit()
        report=backup.create_archive(root,db,root/'Applications',dest,'database')
        assert report.complete and set(report.manifest['files'])=={'database.sqlite3'}
        target=base/'inspect';target.mkdir();backup.verify_archive(report.path,extract=target)
        with closing(sqlite3.connect(target/'database.sqlite3')) as copied:assert copied.execute('SELECT value FROM synthetic_wal').fetchone()[0]==42
    write(root/'.env','OPENAI_API_KEY=secret-synthetic-abc\nFILTER_MODEL=synthetic-model\nUNRELATED_TOKEN=very-private-token\n')
    write(root/'linkedin_profile/Cookies',b'cookie-secret');write(root/'user_data/cfg_backups/old.bak',b'old key')
    write(root/'prompts/Applicant_comments.txt','Synthetic guidance')
    write(root/'My_Profile/Master_CV.tex',r'\documentclass{article}\begin{document}Synthetic Candidate\end{document}')
    write(root/'My_Profile/Cover_Letter_Template.tex',r'\documentclass{article}\begin{document}Synthetic template\end{document}')
    report=backup.create_archive(root,db,root/'Applications',dest,'configuration')
    assert report.complete
    with zipfile.ZipFile(report.path) as z:
        settings=json.loads(z.read('config/settings.json'));assert settings['FILTER_MODEL']=='synthetic-model'
        assert all(b'secret-synthetic-abc' not in z.read(n) and b'very-private-token' not in z.read(n) for n in z.namelist())
        assert not any('Cookies' in n or 'cfg_backups' in n or '.env' in n for n in z.namelist())


def test_configuration_restore_and_interrupted_activation(isolated):
    base,root,dest,db=isolated
    write(root/'.env','OPENAI_API_KEY=source-secret\nFILTER_MODEL=synthetic-restored\n')
    write(root/'prompts/Applicant_comments.txt','Restored guidance')
    report=backup.create_archive(root,db,root/'Applications',dest,'configuration')
    other=base/'other';other.mkdir();write(other/'.env','OPENAI_API_KEY=target-secret\nFILTER_MODEL=old-model\n');old=write(other/'prompts/Applicant_comments.txt','Old guidance')
    plan=maintenance.prepare_restore(other,db,report.path)
    assert old.read_text()=='Old guidance'
    with pytest.raises(backup.BackupError):maintenance.activate(other,plan)
    def fault(phase):
        if phase=='configuration':raise RuntimeError('interrupted')
    with pytest.raises(RuntimeError):maintenance.activate(other,plan,confirmed=True,fault=fault)
    assert maintenance.pending(other).exists();maintenance.recover(other)
    assert not maintenance.pending(other).exists() and old.read_text()=='Restored guidance'
    assert 'target-secret' in (other/'.env').read_text() and 'source-secret' not in (other/'.env').read_text()
    assert 'synthetic-restored' in (other/'.env').read_text()
    assert any(p.read_bytes()==b'Old guidance' for p in plan.directory.glob('o*'))
    assert not any(b'target-secret' in p.read_bytes() for p in plan.directory.iterdir() if p.is_file())


def test_relocation_copy_pointer_conflict(isolated):
    base,root,dest,db=isolated;apps=ApplicationService(db);app=apps.create_manual(company='Synthetic',title='Role')
    new=base/'new.sqlite3';plan=maintenance.prepare_database_relocation(root,db,new)
    assert not maintenance.pointer(root).exists()
    maintenance.activate(root,plan,confirmed=True)
    assert maintenance.active_database(root,db)==new and apps.get(app.id).storage_key==ApplicationService(new).get(app.id).storage_key
    with pytest.raises(backup.BackupError):maintenance.prepare_database_relocation(root,db,new)
    assert validate_application_database(db)['schema_version']==5


def test_individual_folder_conversion(project,application,durable,isolated):
    base,_,dest,_=isolated
    generation,provider,default=durable;db=generation.applications.database_path
    run=start(generation,application,ApplicationOperation.QUICK)
    docs=ApplicationDocuments(generation);registered=docs.register_generated(application.id,run.execution_id)
    assert registered.complete
    main=ApplicationWorkingCopies(docs).publish_main(application.id,registered.documents[0].document.id).working
    with main.path.open('ab') as stream:stream.write(b'\n% Manual edit')
    source=generation.store.application_directory(application)
    write(source/'Manual notes.txt','Private synthetic notes')
    initial=maintenance.preview_folder_conversion(project,db,default,application.id)
    initial.destination.mkdir();write(initial.destination/'Unrelated.txt','Do not overwrite')
    review=maintenance.preview_folder_conversion(project,db,default,application.id)
    assert review.conflict and review.alternative!=review.destination and review.documents>=2 and review.runs==1
    with pytest.raises(backup.BackupError,match='destination exists'):
        maintenance.prepare_folder_conversion(project,db,default,review)
    prepared=maintenance.prepare_folder_conversion(project,db,default,review,use_alternative=True)
    assert maintenance.active_database(project,db)==db and source.is_dir()
    assert (review.destination/'Unrelated.txt').read_text()=='Do not overwrite'
    assert (review.alternative/'Manual notes.txt').read_text()=='Private synthetic notes'
    # A new source file after preview invalidates activation, even if other hashes match.
    added=write(source/'Later.txt','External change')
    with pytest.raises(backup.BackupError,match='population changed'):
        maintenance.activate(project,prepared,confirmed=True)
    added.unlink()
    def interrupt(phase):
        if phase=='journal':raise RuntimeError('interrupted')
    with pytest.raises(RuntimeError,match='interrupted'):
        maintenance.activate(project,prepared,confirmed=True,fault=interrupt)
    assert maintenance.pending(project).exists()
    new=maintenance.recover(project)
    assert maintenance.active_database(project,db)==new and not maintenance.pending(project).exists()
    workspace=ApplicationWorkspace(new,project,output_root=default);workspace.bind_application(application.id)
    assert workspace.apps.get(application.id).storage_key==application.storage_key
    assert workspace.documents.folder(application.id)==review.alternative
    assert all(workspace.documents.inspect(application.id,r.document.id).integrity is Integrity.VERIFIED for r in registered.documents)
    assert workspace.generation.recovery.inspect_run(run.execution_id).snapshot_available
    copy=workspace.working.inspect(application.id,main.working_id)
    assert copy.changed and copy.path.read_bytes()==main.path.read_bytes()
    before=len(provider.calls);recovered=workspace.publish_generated(application.id,run.execution_id)
    assert len(provider.calls)==before and copy.path.read_bytes()==main.path.read_bytes()
    assert len(workspace.repository.document_history(application.id))==len(registered.documents)
    archive=backup.create_archive(project,new,default,dest,'complete')
    assert archive.complete,archive.problems
    assert backup.verify_archive(archive.path).complete
    restored_root=base/'restored';restored_root.mkdir()
    restored_parent=base/'restored-apps';restored_parent.mkdir()
    restored_db=base/'converted-restored.sqlite3'
    restoration=maintenance.prepare_restore(restored_root,new,archive.path,database=restored_db,
                                             application_parent=restored_parent,restore_config=False)
    maintenance.activate(restored_root,restoration,confirmed=True)
    restored=ApplicationWorkspace(restored_db,restored_root);restored.bind_application(application.id)
    assert all(restored.documents.inspect(application.id,r.document.id).integrity is Integrity.VERIFIED for r in registered.documents)
    assert db.is_file() and source.is_dir()


def test_complete_roundtrip_multiple_roots(project,application,durable,isolated):
    base,_,dest,unused=isolated;generation,provider,default=durable;db=generation.apps.database_path if hasattr(generation,'apps') else generation.applications.database_path
    # The actual production generation and document readers use fake provider fixtures.
    run=start(generation,application,ApplicationOperation.QUICK);docs=ApplicationDocuments(generation)
    registered=docs.register_generated(application.id,run.execution_id);assert registered.complete
    copy=ApplicationWorkingCopies(docs).create(application.id,registered.documents[0].document.id)
    with copy.path.open('ab') as stream:stream.write(b'\n% '+b'x'*100_000)
    main=ApplicationWorkingCopies(docs).publish_main(application.id,registered.documents[0].document.id).working
    with main.path.open('ab') as stream:stream.write(b'\n% Edited main file')
    second_root=base/'second';second_root.mkdir();workspace=ApplicationWorkspace(db,project,output_root=default);workspace.folders.save_parent(second_root)
    second=workspace.apps.create_manual(company='Other',title='Position',description='Other synthetic vacancy');assert workspace.prepare_folder(second.id).path
    write(second_root/'unrelated.txt','Do not capture')
    started=time.perf_counter();report=backup.create_archive(project,db,default,dest,'complete');capture=time.perf_counter()-started
    assert report.complete,report.problems
    assert len(report.manifest['applications'])==2 and not any('unrelated' in n for n in report.manifest['files'])
    started=time.perf_counter();verified=backup.verify_archive(report.path);verification=time.perf_counter()-started;assert verified.complete
    target=base/'target';target.mkdir();app_parent=base/'a';app_parent.mkdir();new=base/'restored.sqlite3'
    started=time.perf_counter();plan=maintenance.prepare_restore(target,unused,report.path,database=new,application_parent=app_parent)
    maintenance.activate(target,plan,confirmed=True);restoration=time.perf_counter()-started
    service=ApplicationWorkspace(new,target);service.bind_application(application.id)
    assert service.apps.get(application.id).storage_key==application.storage_key
    assert all(service.documents.inspect(application.id,r.document.id).integrity is Integrity.VERIFIED for r in registered.documents)
    assert service.generation.recovery.inspect_run(run.execution_id).snapshot_available
    assert service.working.inspect(application.id,copy.working_id).changed
    restored_main=service.working.inspect(application.id,main.working_id)
    assert restored_main.changed and restored_main.path.read_bytes()==main.path.read_bytes()
    service.bind_application(second.id);assert service.generation.store.application_directory(second).is_dir()
    assert copy.path.is_file() and db.is_file()
    print(f'Round trip: backup {capture:.3f}s; verify {verification:.3f}s; restore {restoration:.3f}s; archive {report.size} bytes')
    relocated=base/'relocated.sqlite3';parent=base/'newapps';parent.mkdir()
    move=maintenance.prepare_application_relocation(target,new,target/'Applications',relocated,parent)
    maintenance.activate(target,move,confirmed=True);moved=ApplicationWorkspace(relocated,target);moved.bind_application(application.id)
    assert moved.documents.inspect(application.id,registered.documents[0].document.id).integrity is Integrity.VERIFIED
    assert moved.generation.recovery.inspect_run(run.execution_id).snapshot_available and new.exists()
    copy.path.unlink() # working copy missing is distinct from required registered original
    original=registered.documents[0].inspection.path;original.unlink()
    incomplete=backup.create_archive(project,db,default,dest,'complete');assert not incomplete.complete and any('Document' in p for p in incomplete.problems)


@pytest.mark.parametrize('bad',['../escape','C:/absolute','config/CON','config/a\\b','config/a:stream','config/a.','config//a'])
def test_archive_unsafe_paths(isolated,bad):
    base,root,dest,db=isolated;path=dest/'bad.jobtool.zip'
    with zipfile.ZipFile(path,'w') as z:z.writestr(bad,b'x')
    with pytest.raises(backup.BackupError):backup.verify_archive(path)


def test_archive_duplicate_and_corruption(isolated):
    base,root,dest,db=isolated;report=backup.create_archive(root,db,root/'Applications',dest,'database')
    for names in [('a','A'),('a','a/b'),('a/X','A/y')]:
        path=dest/'bad.jobtool.zip'
        with zipfile.ZipFile(path,'w') as z:
            for n in names:z.writestr(n,b'x')
        with pytest.raises(backup.BackupError):backup.verify_archive(path)
    path=dest/'corrupt.jobtool.zip'
    with zipfile.ZipFile(report.path) as original,zipfile.ZipFile(path,'w') as z:
        for n in original.namelist():z.writestr(n,original.read(n) if n=='manifest.json' else b'x')
    with pytest.raises(backup.BackupError):backup.verify_archive(path)


def test_unsupported_link_size_and_changed_restore(isolated,monkeypatch):
    base,root,dest,db=isolated;report=backup.create_archive(root,db,root/'Applications',dest,'database')
    path=dest/'bad.jobtool.zip'
    with zipfile.ZipFile(report.path) as original,zipfile.ZipFile(path,'w') as z:
        manifest=json.loads(original.read('manifest.json'));manifest['version']=999
        z.writestr('manifest.json',json.dumps(manifest));z.writestr('database.sqlite3',original.read('database.sqlite3'))
    with pytest.raises(backup.BackupError,match='Unsupported'):backup.verify_archive(path)
    with zipfile.ZipFile(path,'w') as z:
        info=zipfile.ZipInfo('link');info.create_system=3;info.external_attr=0o120777<<16;z.writestr(info,'target')
    with pytest.raises(backup.BackupError,match='structure'):backup.verify_archive(path)
    with monkeypatch.context() as m:
        m.setattr(backup,'MAX_TOTAL',100)
        with pytest.raises(backup.BackupError,match='extraction limit'):backup.verify_archive(report.path)
    plan=maintenance.prepare_database_relocation(root,db,base/'copy.sqlite3')
    ApplicationService(db).create_manual(company='new',title='external change')
    with pytest.raises(backup.BackupError,match='Source database changed'):maintenance.activate(root,plan,confirmed=True)
    assert not maintenance.pending(root).exists()


def test_configuration_selective_conflict_and_cancel(isolated):
    base,root,dest,db=isolated
    write(root/'.env','OPENAI_API_KEY=secret-source\nFILTER_MODEL=new-model\n')
    write(root/'prompts/Applicant_comments.txt','New guidance')
    report=backup.create_archive(root,db,root/'Applications',dest,'configuration')
    other=base/'other';other.mkdir();env=write(other/'.env','OPENAI_API_KEY=secret-target\nFILTER_MODEL=old-model\n');target=write(other/'prompts/Applicant_comments.txt','Old guidance')
    plan=maintenance.prepare_restore(other,db,report.path,categories={'prompts'})
    target.write_text('External edit');assert plan.record['env'] is None
    with pytest.raises(backup.BackupError,match='External configuration edit'):maintenance.activate(other,plan,confirmed=True)
    assert target.read_text()=='External edit' and 'old-model' in env.read_text() and not maintenance.pending(other).exists()
    with pytest.raises(TaskCancelled):maintenance.prepare_restore(other,db,report.path,context=TaskContext(cancellation_check=lambda:True))
    assert target.read_text()=='External edit'


def test_cancel_space_and_source_change(isolated,monkeypatch):
    base,root,dest,db=isolated;write(root/'prompts/Applicant_comments.txt','Synthetic')
    with pytest.raises(TaskCancelled):backup.create_archive(root,db,root/'Applications',dest,'database',TaskContext(cancellation_check=lambda:True))
    assert not list(dest.iterdir())
    def alter(event):
        if event.stage=='Capturing workspace':write(root/'prompts/Applicant_comments.txt','Changed')
    with pytest.raises(backup.BackupError,match='changed'):backup.create_archive(root,db,root/'Applications',dest,'configuration',TaskContext(alter))
    assert not list(dest.iterdir())
    monkeypatch.setattr(backup,'_space',lambda *_:(_ for _ in ()).throw(backup.BackupError('Insufficient free disk space')))
    with pytest.raises(backup.BackupError,match='disk space'):backup.create_archive(root,db,root/'Applications',dest,'database')
    assert not list(dest.iterdir())


def test_automatic_retention_and_failure(isolated,monkeypatch):
    base,root,dest,db=isolated;data=schedule.load(root);assert not schedule.due(data)
    manual=backup.create_archive(root,db,root/'Applications',dest,'database')
    data=schedule.configure(root,enabled=True,destination=dest,frequency='monthly',kind='database',retain=1)
    assert schedule.due(data);first=schedule.run_automatic(root,db,root/'Applications');assert first.complete
    data=schedule.load(root);last=data['last_success'];assert last and not schedule.due(data)
    data.update(last_attempt=None,last_success='2026-01-31T00:00:00+00:00')
    assert not schedule.due(data,datetime(2026,2,27,tzinfo=timezone.utc)) and schedule.due(data,datetime(2026,2,28,tzinfo=timezone.utc))
    data['last_success']='2020-01-01T00:00:00+00:00';schedule.save(root,data);second=schedule.run_automatic(root,db,root/'Applications')
    assert manual.path.exists() and second.path.exists() and not first.path.exists()
    data=schedule.load(root);data.update(last_attempt=None,last_success='2020-01-01T00:00:00+00:00');schedule.save(root,data)
    monkeypatch.setattr(schedule,'create_archive',lambda *_a,**_kw:(_ for _ in ()).throw(backup.BackupError('Synthetic failure')))
    with pytest.raises(backup.BackupError):schedule.run_automatic(root,db,root/'Applications')
    assert schedule.load(root)['last_success']==data['last_success'] and second.path.exists()


def test_backup_settings_native(isolated,monkeypatch):
    from PySide6.QtWidgets import QApplication,QMessageBox
    from jobtool.ui import MainWindow
    from jobtool.qt_backup import BackupPanel
    from test_ui_filtering import wait_idle
    base,root,dest,db=isolated;app=QApplication.instance() or QApplication([])
    schedule.configure(root,enabled=False,destination=dest,frequency='weekly',kind='database',retain=5)
    archived=backup.create_archive(root,db,root/'Applications',dest,'database');schedule.record(root,archived)
    window=MainWindow(project_root=root,database_path=db);window.show();wait_idle(window,timeout=20)
    window.open_settings('Backup & storage');wait_idle(window,timeout=20);dialog=window.settings_dialog
    panel=dialog.findChild(BackupPanel);assert panel and panel.destination.text()==str(dest)
    assert panel.history.count()==1
    for width,height in (((820,600),) if os.environ.get('JOBTOOL_BACKUP_MIN_ONLY') else ((820,600),(1040,700),(1248,704))):
        window.resize(width,height);dialog.resize(width-30,height-45);QApplication.processEvents();assert dialog.close_button.isVisible();assert dialog.width()<=width
        folder=os.environ.get('JOBTOOL_BACKUP_SCREENSHOTS')
        if folder:assert dialog.grab().save(str(Path(folder)/f'Backup_storage_{width}x{height}.png'))
        if width==820:
            dialog.scroll.verticalScrollBar().setValue(dialog.scroll.verticalScrollBar().maximum());QApplication.processEvents()
            assert panel.enabled.isVisible() and panel.retain.isVisible()
            if folder:assert dialog.grab().save(str(Path(folder)/'Backup_schedule_820x600.png'))
            dialog.scroll.verticalScrollBar().setValue(0)
    print(f'Native Qt screen device pixel ratio: {window.devicePixelRatioF():g}')
    plan=maintenance.prepare_database_relocation(root,db,base/'new.sqlite3')
    def decline(msg):
        assert msg.defaultButton()==msg.button(QMessageBox.StandardButton.Cancel)
        folder=os.environ.get('JOBTOOL_BACKUP_SCREENSHOTS')
        if folder:
            msg.show();QApplication.processEvents();assert msg.grab().save(str(Path(folder)/'Restore_confirmation.png'));msg.hide()
        return QMessageBox.StandardButton.Cancel
    monkeypatch.setattr(QMessageBox,'exec',decline);panel.confirm(plan);assert not maintenance.pointer(root).exists()
    old=window.database_generation;path=maintenance.activate(root,plan,confirmed=True);window.maintenance_completed(path)
    assert window.database_generation==old+1 and window.db_path==path
    dialog.reject();wait_idle(window,timeout=20);window.close();QApplication.processEvents()


def test_representative_backup_responsiveness(isolated):
    from PySide6.QtWidgets import QApplication
    from PySide6.QtCore import QTimer
    from jobtool.ui import MainWindow
    from jobtool.data import connect
    from test_ui_filtering import wait_idle
    from test_application_preparation import CV,LETTER
    from test_ai_application import letter
    from jobtool.services.application_document_import import ApplicationDocumentImport
    import random,string,threading
    base,root,dest,db=isolated;write(root/'My_Profile/Master_CV.tex',CV);write(root/'My_Profile/Cover_Letter_Template.tex',LETTER)
    with connect(db) as conn:
        stamp='2026-01-02T10:00:00+00:00';desc='Synthetic experimental research role and requirements. '*30
        conn.executemany('INSERT INTO jobs(id,title,company,description,first_seen) VALUES(?,?,?,?,?)',((i,'Research role','Synthetic employer',desc,stamp) for i in range(1,10001)))
        snapshot=json.dumps({'title':'Research role','company':'Synthetic employer','description':desc})
        conn.executemany('INSERT INTO job_versions(job_id,observed_at,snapshot_json) VALUES(?,?,?)',((i,stamp,snapshot) for i in range(1,10001)))
    workspace=ApplicationWorkspace(db,root);rng=random.Random(42)
    for i in range(8):
        app=workspace.apps.create_manual(company=f'Employer {i}',title='Researcher',description='Synthetic advertisement');workspace.prepare_folder(app.id)
        src=write(base/f'source{i}.tex',letter()+f'\n% Synthetic source {i}');doc=ApplicationDocumentImport(workspace.documents).import_file(app.id,src,'cover_letter',confirmed=True).document
        copy=workspace.working.create(app.id,doc.id)
        # Realistic editable TeX with synthetic annotations, no private documents.
        with copy.path.open('ab') as out:
            for j in range(2048):out.write(('% '+''.join(rng.choices(string.ascii_letters,k=120))+'\n').encode())
    qapp=QApplication.instance() or QApplication([]);window=MainWindow(project_root=root,database_path=db);window.show();wait_idle(window,timeout=45)
    heartbeats=[];timer=QTimer();timer.setInterval(40);timer.timeout.connect(lambda:heartbeats.append(time.perf_counter()));timer.start()
    def measured(label,work):
        results=[];times=[];begin=time.perf_counter();first=len(heartbeats)
        def execute(ctx):
            times.append(threading.get_ident());return work(ctx)
        window.run_background(label,execute,results.append,cancellable=True);wait_idle(window,timeout=90)
        assert results and times[0]!=threading.get_ident()
        ticks=heartbeats[first:];gap=max((b-a for a,b in zip(ticks,ticks[1:])),default=0)
        return results[0],time.perf_counter()-begin,gap
    try:
        report,capture,bgap=measured('Benchmark backup',lambda ctx:backup.create_archive(root,db,root/'Applications',dest,'complete',ctx));assert report.complete,report.problems
        verified,verification,vgap=measured('Benchmark verify',lambda ctx:backup.verify_archive(report.path,ctx));assert verified.complete
        target=base/'target';target.mkdir();parent=base/'restore';parent.mkdir();new=base/'copy.sqlite3'
        plan,restoration,rgap=measured('Benchmark restore',lambda ctx:maintenance.prepare_restore(target,db,report.path,database=new,application_parent=parent,context=ctx))
        _,activation,agap=measured('Benchmark activation',lambda ctx:maintenance.activate(target,plan,confirmed=True));assert validate_application_database(new)['jobs']==10000
        print(f'Benchmark 10,000 vacancies, 8 managed apps, 2 MiB editable sources: backup {capture:.3f}s, verify {verification:.3f}s, restore {restoration:.3f}s, activate {activation:.3f}s, archive {report.size} bytes, maximum GUI heartbeat gap {max(bgap,vgap,rgap,agap):.3f}s')
    finally:
        timer.stop();window.close();QApplication.processEvents()
