"""Synthetic end-to-end coverage of the desktop Applications workspace."""
import os
import threading
import tempfile
from pathlib import Path

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
import pytest
from PySide6.QtWidgets import QApplication
from PySide6.QtGui import QFont, QFontDatabase
from jobtool.ui import MainWindow
from jobtool.services.applications import ApplicationService
from jobtool.services.search_config import SearchConfigService
from test_application_preparation import project
from test_ai_application import Provider
from test_ui_filtering import wait_idle


@pytest.fixture
def desktop_app(project, monkeypatch):
    monkeypatch.setenv('OPENAI_API_KEY', 'synthetic-key')
    monkeypatch.setattr('jobtool.ui.readiness', lambda *args, **kwargs: [])
    monkeypatch.setattr(SearchConfigService, 'load', lambda self: ())
    qt = QApplication.instance() or QApplication([])
    font = Path(r"C:\Windows\Fonts\segoeui.ttf")
    if not QFontDatabase.families() and font.is_file():
        if QFontDatabase.addApplicationFont(str(font)) >= 0:
            qt.setFont(QFont("Segoe UI", 10))
    provider = Provider()
    provider.constructions = 0
    def factory():
        provider.constructions += 1
        return provider
    db = project / 'canonical.sqlite3'
    storage = tempfile.TemporaryDirectory(prefix="a6f-", dir=Path.home() / "AppData/Local/Temp" if (Path.home() / "AppData/Local/Temp").is_dir() else None)
    window = MainWindow(project_root=project, database_path=db,
                        application_output_root=Path(storage.name) / "Applications",
                        application_provider_factory=factory)
    apps = ApplicationService(db)
    record = apps.create_manual(company='Synthetic Employer', title='Researcher',
                                description='Laboratory research and quantitative analysis.')
    window.workspace_tabs.setCurrentWidget(window.applications_panel)
    wait_idle(window)
    yield window, provider, apps, record
    if window.busy:
        window.request_background_cancellation()
        wait_idle(window)
    monkeypatch.setattr('jobtool.qt_application_tracking.confirm', lambda *a, **k: True)
    window.close()
    qt.processEvents()
    storage.cleanup()


@pytest.mark.parametrize("mode, requests", [(0, 7), (1, 5)])
def test_generation_confirmation_and_registration(desktop_app, monkeypatch, mode, requests):
    window, provider, apps, record = desktop_app
    panel = window.applications_panel
    assert panel.table.rowCount() == 1, window.task_status.text()
    panel.table.selectRow(0)
    wait_idle(window)
    assert panel.detail is not None, window.task_status.text()
    assert panel.detail.record.id == record.id
    panel.tabs.setCurrentWidget(panel.preparation)
    panel.preparation.mode.setCurrentIndex(mode)
    # Even the obsolete unchecked setting cannot disable registration.
    panel.preparation.register.setChecked(False)
    panel.prepare()
    wait_idle(window)
    assert panel.review and panel.review.plan, panel.preparation.review_view.toPlainText()
    assert len(provider.calls) == 0
    assert not panel.detail.runs
    monkeypatch.setattr(panel, 'confirm_plan', lambda *_: False)
    panel.confirm_execution()
    assert not provider.calls
    assert not panel.review
    panel.prepare()
    wait_idle(window)
    assert panel.review.plan.logical_requests == requests
    worker = []
    provider.hook = lambda _: worker.append(threading.get_ident())
    monkeypatch.setattr(panel, 'confirm_plan', lambda *_: True)
    panel.confirm_execution()
    wait_idle(window, timeout=30)
    assert len(provider.calls) == requests, panel.message_label.text()
    assert worker and all(identity != threading.get_ident() for identity in worker)
    assert panel.detail and len(panel.detail.runs) == 1, panel.message_label.text()
    assert len(panel.detail.documents) >= 2, panel.message_label.text()
    from jobtool.services.application_documents import document_metadata
    folder=panel.service.documents.folder(record.id)
    assert folder.name=='(Synthetic Employer) Researcher'
    assert (folder/'Job_Description.txt').is_file()
    assert (folder/'CV.tex').is_file() and (folder/'Cover_Letter.tex').is_file()
    main=panel.service.working.main_copy(record.id,'cover_letter')
    doc=panel.service.documents.repository.get_document(record.id,main.source_document_id)
    assert document_metadata(doc)['origin_stage']==('P09' if mode==0 else 'P07')
    assert not apps.get(record.id).submitted
    assert panel.runs.table.item(0,3).text() not in ("Unknown","0")
    assert panel.runs.table.item(0,4).text()==str(requests)
    assert panel.runs.table.item(0,5).text()!="Unknown"


def test_list_selection_filter_and_small_window(desktop_app):
    window, _, apps, record = desktop_app
    panel = window.applications_panel
    other = apps.create_manual(company='Other', title='Analyst')
    panel.refresh()
    wait_idle(window)
    assert panel.table.rowCount() == 2
    panel.search.setText('Other')
    assert panel.table.rowCount() == 1
    panel.table.selectRow(0)
    wait_idle(window)
    assert panel.current_id == other.id
    window.resize(820, 600)
    window.show()
    QApplication.processEvents()
    assert window.size().width() <= 820
    assert window.size().height() <= 600


def test_vacancy_navigation_distinct_attempts_and_tracking(desktop_app, monkeypatch):
    from test_ui_filtering import add_job
    from test_ui_matching import imported
    window, _, apps, _ = desktop_app
    panel = window.applications_panel
    job_id = add_job(window)
    imported(window, job_id, 82)
    monkeypatch.setattr('jobtool.qt_applications.form_dialog', lambda *args, **kwargs: True)
    window.open_application_for_job(job_id)
    wait_idle(window)
    assert panel.detail and panel.detail.record.job_id == job_id, window.task_status.text()
    first = panel.current_id
    assert panel.detail.record.preparation_match_json is not None
    assert len(apps.find_for_job(job_id)) == 1
    # The existing-attempt option is selected by default.
    window.open_application_for_job(job_id)
    wait_idle(window)
    assert panel.current_id == first
    assert len(apps.find_for_job(job_id)) == 1
    def new_attempt(parent, title, fields, **kwargs):
        dict(fields)['Action'].setCurrentIndex(0)
        return True
    monkeypatch.setattr('jobtool.qt_applications.form_dialog', new_attempt)
    window.open_application_for_job(job_id)
    wait_idle(window)
    assert panel.current_id != first
    assert len(apps.find_for_job(job_id)) == 2
    identity = panel.current_id
    panel.tracking.notes.setPlainText('Synthetic tracking note')
    panel.tracking.save_notes()
    wait_idle(window)
    assert apps.get(identity).notes == 'Synthetic tracking note'
    monkeypatch.setattr('jobtool.qt_application_tracking.form_dialog', lambda *a, **k: True)
    monkeypatch.setattr('jobtool.qt_application_tracking.confirm', lambda *a, **k: True)
    panel.tracking.submission()
    wait_idle(window)
    assert apps.get(identity).submitted, window.task_status.text()
    assert not apps.get(first).submitted
    panel.tracking.action.setCurrentText('Archive / restore')
    panel.tracking.dispatch()
    wait_idle(window)
    assert apps.get(identity).archived_at


def test_real_vacancy_review_form_retains_inputs_after_acceptance(desktop_app):
    """Use the real nested Qt dialogue, not a monkeypatched True result."""
    from PySide6.QtCore import QTimer
    from PySide6.QtWidgets import QPushButton
    from test_ui_filtering import add_job
    from test_ui_matching import imported
    window, _, apps, _ = desktop_app
    job_id=add_job(window);imported(window,job_id,82)
    panel=window.applications_panel
    timer=QTimer();clicked=[]
    def accept_review():
        dialog=QApplication.activeModalWidget()
        if dialog and dialog.windowTitle()=='Review vacancy before application':
            button=next(b for b in dialog.findChildren(QPushButton) if b.text()=='Continue')
            clicked.append(True);button.click()
    timer.timeout.connect(accept_review);timer.start(20)
    try:
        window.open_application_for_job(job_id);wait_idle(window)
    finally:timer.stop()
    assert clicked and len(apps.find_for_job(job_id))==1
    assert panel.detail and panel.detail.record.job_id==job_id
    assert panel.detail.record.preparation_match_json and not panel.detail.record.submitted


def test_annotated_letter_finalisation_and_resume(desktop_app, monkeypatch):
    from test_ai_application import letter
    window, provider, apps, record = desktop_app
    panel = window.applications_panel
    panel.table.selectRow(0)
    wait_idle(window)
    source = window.project_root / 'historical.tex'
    source.write_text(letter(), encoding='utf-8')
    identity = record.id
    panel.perform('Register synthetic historical letter',
                  lambda s, c: s.importer.import_file(identity, source, 'cover_letter', confirmed=True),
                  lambda r: panel.refresh_after('Registered', document=r.document.id))
    wait_idle(window)
    assert panel.detail and len(panel.detail.documents) == 1, panel.message_label.text()
    original = panel.detail.documents[0].document
    panel.documents.table.selectRow(0)
    panel.documents.action.setCurrentText('Create working copy')
    panel.documents.dispatch()
    wait_idle(window)
    assert len(panel.documents.copies) == 1, panel.message_label.text()
    copy = panel.documents.copies[0]
    copy.path.write_text(letter().replace('I have laboratory research experience.', '% clarify\nI have laboratory research experience.'), encoding='utf-8')
    panel.documents.load_copies(select=copy.working_id)
    wait_idle(window)
    panel.documents.copy_table.selectRow(0)
    panel.documents.copy_action.setCurrentText('Register annotated letter')
    panel.documents.dispatch_copy()
    wait_idle(window)
    assert len(panel.detail.documents) == 2, panel.message_label.text()
    annotated = next(r.document for r in panel.detail.documents if r.document.role == 'annotated')
    assert annotated.parent_id == original.id
    panel.preparation.register.setChecked(True)
    panel.prepare_finalisation(annotated.id)
    wait_idle(window)
    assert panel.review and panel.review.plan, panel.preparation.review_view.toPlainText()
    assert panel.review.plan.logical_requests == 1
    select_identity(panel.documents.table,original.id)
    assert panel.review is None
    panel.confirm_execution()
    assert not provider.calls
    select_identity(panel.documents.table,annotated.id)
    panel.prepare_finalisation(annotated.id); wait_idle(window)
    assert panel.review.plan.logical_requests == 1
    monkeypatch.setattr(panel, 'confirm_plan', lambda *_: (True, False))
    panel.confirm_execution()
    wait_idle(window, timeout=30)
    assert [r.stage for r in provider.calls] == ['P10']
    assert len(panel.detail.documents) == 3, panel.message_label.text()
    assert not apps.get(record.id).submitted
    run = panel.detail.runs[-1]
    panel.prepare_resume(run.id)
    wait_idle(window)
    assert panel.review and panel.review.plan, panel.preparation.review_view.toPlainText()
    assert panel.review.plan.logical_requests == 0
    panel.confirm_execution()
    wait_idle(window,timeout=30)
    assert len(provider.calls)==1
    assert len(panel.detail.runs)==2
    assert panel.detail.runs[-1].parent_run_id==run.id
    child=panel.detail.runs[-1]
    select_identity(panel.runs.table,run.id)
    panel.prepare_resume(run.id); wait_idle(window)
    assert panel.review.plan.logical_requests==0
    select_identity(panel.runs.table,child.id)
    assert panel.review is None
    panel.confirm_execution()
    assert len(provider.calls)==1
    panel.runs.table.selectRow(0)
    panel.runs.action.setCurrentText("Inspect stages")
    panel.runs.dispatch()
    wait_idle(window)
    assert "Received responses" in panel.runs.detail.toPlainText()


def test_visual_tabs_and_default_decline(desktop_app, tmp_path, monkeypatch):
    from PySide6.QtCore import Qt, QTimer
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QDialog, QPushButton
    from jobtool.qt_application_views import confirm
    window, _, apps, record = desktop_app
    panel = window.applications_panel
    long_record = apps.create_manual(company='Synthetic international research organisation ' * 4,
        title='Senior experimental science and quantitative materials characterisation specialist ' * 4,
        description='A long synthetic vacancy description with accessible wrapping. ' * 80)
    panel.refresh(); wait_idle(window)
    select_identity(panel.table,long_record.id); wait_idle(window)
    select_identity(panel.table,record.id); wait_idle(window)
    panel.preparation.mode.setCurrentIndex(1)
    panel.preparation.register.setChecked(True)
    panel.prepare()
    wait_idle(window)
    assert panel.review and panel.review.plan
    monkeypatch.setattr(panel,"confirm_plan",lambda *_:True)
    panel.confirm_execution()
    wait_idle(window,timeout=30)
    assert len(panel.detail.documents)>=2
    panel.prepare()
    wait_idle(window)
    output = Path(os.environ.get('JOBTOOL_VISUAL_OUTPUT', tmp_path / 'visuals'))
    output.mkdir(parents=True, exist_ok=True)
    window.show()
    sizes = [(820, 600), (1280, 800), (1920, 1080)]
    if QApplication.platformName() == 'windows':
        screen = window.screen().availableGeometry()
        sizes = list(dict.fromkeys([(820, 600), (min(1280, screen.width()-32), min(800, screen.height()-48)),
                                   (min(1920, screen.width()-32), min(1080, screen.height()-48))]))
        print(f'Native screen: {screen.width()}x{screen.height()}, DPR={window.devicePixelRatio()}')
    for width, height in sizes:
        window.resize(width, height)
        QApplication.processEvents()
        assert window.width() <= width and window.height() <= height
        for index in range(panel.tabs.count()):
            panel.tabs.setCurrentIndex(index)
            QApplication.processEvents()
            assert panel.tabs.currentWidget().width() > 350
            assert window.grab().save(str(output / f'applications-{width}-{index}.png'))
    panel.filters_button.setChecked(True)
    window.resize(820, 600)
    QApplication.processEvents()
    assert window.width() <= 820
    seen = []
    def decline():
        dialog = QApplication.activeModalWidget()
        assert isinstance(dialog, QDialog)
        default = next(btn for btn in dialog.findChildren(QPushButton) if btn.isDefault())
        seen.append(default.text())
        assert dialog.grab().save(str(output/'paid-confirmation.png'))
        QTest.keyClick(default, Qt.Key.Key_Return)
    QTimer.singleShot(50, decline)
    from jobtool.qt_application_preparation import review_text
    assert confirm(panel, 'Synthetic paid plan', review_text(panel.review), 'Authorise exact plan') is False
    assert seen == ['Decline']
    # Long content and the collapsible filters/review pane are inspected separately.
    select_identity(panel.table,long_record.id); wait_idle(window)
    panel.tabs.setCurrentIndex(0)
    QApplication.processEvents()
    assert window.grab().save(str(output/'long-vacancy-filtered.png'))
    panel.review_button.setChecked(False); QApplication.processEvents()
    assert window.grab().save(str(output/'collapsed-review.png'))
    panel.review_button.setChecked(True)
    select_identity(panel.table,record.id); wait_idle(window)
    panel.tabs.setCurrentWidget(panel.documents)
    panel.documents.tabs.setCurrentIndex(1); wait_idle(window)
    assert window.grab().save(str(output/'working-copies.png'))
    # Review a real scrollable form with its fixed Cancel action.
    from jobtool.qt_application_views import form_dialog
    from PySide6.QtWidgets import QLineEdit
    def close_form():
        dialog=QApplication.activeModalWidget()
        assert dialog.grab().save(str(output/'scrollable-form.png'))
        assert next(b for b in dialog.findChildren(QPushButton) if b.text()=='Cancel').isVisible()
        dialog.reject()
    QTimer.singleShot(50,close_form)
    assert not panel.dialog(form_dialog,panel,'Synthetic form',
        [(f'Long synthetic field {i}',QLineEdit()) for i in range(16)],accept='Continue')


def test_approval_compilation_and_explicit_submission(desktop_app, monkeypatch):
    from test_ai_application import letter
    from test_application_documents import FakeProcess, fake_compiler
    from jobtool.services.application_compilation import ApplicationCompilation, CompilerSettings
    from jobtool.services.application_generation import PublicationStatus
    from PySide6.QtCore import Qt
    window, _, apps, record = desktop_app
    panel = window.applications_panel
    panel.table.selectRow(0)
    wait_idle(window)
    source = window.project_root / 'letter.tex'
    source.write_text(letter(), encoding='utf-8')
    panel.perform('Register historical letter', lambda s,c:s.importer.import_file(record.id, source, 'cover_letter', confirmed=True),
                  lambda r:panel.refresh_after('Registered',document=r.document.id))
    wait_idle(window)
    document = panel.detail.documents[0].document
    compiler = fake_compiler(window.project_root)
    panel.service.compiler = ApplicationCompilation(panel.service.documents, popen=lambda *a, **k:FakeProcess('warnings',*a,**k))
    settings = CompilerSettings(compiler)
    monkeypatch.setattr('jobtool.qt_application_documents.confirm', lambda *a, **k: True)
    panel.perform('Inspect compiler', lambda s,c:s.compiler.readiness(settings),
                  lambda r:panel.documents.compile_review(document,settings,r))
    wait_idle(window, timeout=30)
    pdf = next((r.document for r in panel.detail.documents if r.document.file_format == 'pdf'), None)
    assert pdf and pdf.source_document_id == document.id, panel.message_label.text()
    assert pdf.publication_status is PublicationStatus.PUBLISHED
    panel.documents.approve(pdf)
    wait_idle(window)
    assert next(r.document for r in panel.detail.documents if r.document.id == pdf.id).approved
    assert not apps.get(record.id).submitted
    def select_pdf(parent,title,fields,**kwargs):
        docs = dict(fields)['Exactly submitted versions (optional)']
        for index in range(docs.count()):
            item = docs.item(index)
            if item.data(Qt.ItemDataRole.UserRole) == pdf.id:
                item.setCheckState(Qt.CheckState.Checked)
        return True
    monkeypatch.setattr('jobtool.qt_application_tracking.form_dialog', select_pdf)
    monkeypatch.setattr('jobtool.qt_application_tracking.confirm', lambda *a, **k: True)
    panel.tracking.submission()
    wait_idle(window)
    import json
    submitted=apps.get(record.id)
    assert submitted.submitted
    assert json.loads(submitted.submission_documents_json)[0]['document_id']==pdf.id


def test_metadata_listing_performance_and_no_private_payloads(desktop_app,monkeypatch):
    import time
    window, _, apps, record = desktop_app
    from test_ui_filtering import add_job
    from test_ui_matching import imported
    from jobtool.services.applications import EventType
    from jobtool.services.application_generation import GenerationMode, RunStatus
    from test_ai_application import letter
    from test_application_execution import start
    from jobtool.services.application_config import ApplicationOperation
    service=window.applications_panel.service
    jid=add_job(window); imported(window,jid,82)
    match=apps.matching.get_history(jid)[0].attempt_id
    for i in range(999):
        a=(apps.create_from_job(jid,assessment_id=match if i%2==0 else None)
           if i<100 else apps.create_manual(company=f'Synthetic employer {i}', title='Research',
                    description='Synthetic description ' * 60, notes='Synthetic private note ' * 40))
        if i%3==0:
            apps.record_submission(a.id,None,historical_unknown=True)
            if i%6==0: apps.record_recruitment_event(a.id,EventType.INTERVIEW_SCHEDULED)
        if i%7==0: apps.set_archived(a.id,True)
        if i<20:
            source=window.project_root/f'synthetic-history-{i}.tex'
            source.write_text(letter()+f'\n% synthetic application {i}',encoding='utf-8')
            d=service.importer.import_file(a.id,source,'cover_letter',confirmed=True).document
            if i%2==0: service.documents.approve(a.id,d.id,confirmed=True)
            if i<5:
                source2=window.project_root/f'synthetic-history-other-{i}.tex'
                source2.write_text(letter()+'\n% another version',encoding='utf-8')
                service.importer.import_file(a.id,source2,'cover_letter',confirmed=True)
        if i<20 and i%7!=0:
            r=service.repository.create_run(a.id,GenerationMode.QUICK,plan={})
            service.repository.transition_run(r.id,RunStatus.FAILED if i%2 else RunStatus.INTERRUPTED)
    # Real mock-backed generation supplies a real successful and partial run.
    from jobtool.services.ai_provider import AIProviderError, ProviderErrorKind
    first=start(service.generation,record,ApplicationOperation.QUICK)
    assert first.state.value=='succeeded'
    provider=desktop_app[1]
    def fail(prepared):
        if prepared.stage=='P07':raise AIProviderError(ProviderErrorKind.REFUSAL,response_received=True)
    provider.hook=fail
    second=start(service.generation,record,ApplicationOperation.QUICK)
    provider.hook=None
    assert second.state.value=='partial'
    service.documents.register_generated(record.id,first.execution_id)
    from contextlib import contextmanager
    import jobtool.services.applications as domain
    queries=[]; connect=domain.connect
    @contextmanager
    def traced(*args,**kwargs):
        with connect(*args,**kwargs) as db:
            db.set_trace_callback(queries.append)
            yield db
    with monkeypatch.context() as patch:
        patch.setattr(domain,'connect',traced)
        patch.setattr(service.documents,'inspect',lambda *a,**k:pytest.fail('Summary reads document bodies'))
        t0=time.perf_counter()
        summaries=apps.list_summaries(include_archived=True,metadata_only=True)
        read_time=time.perf_counter()-t0
    selects=sum('SELECT' in query.upper() for query in queries)
    assert selects<=5, queries
    assert len(summaries)==1000
    assert all(s.application.vacancy.description is None and s.application.notes is None for s in summaries)
    panel=window.applications_panel
    t0=time.perf_counter()
    panel.refresh()
    wait_idle(window)
    elapsed=time.perf_counter()-t0
    assert panel.table.rowCount()==1000-143
    t0=time.perf_counter(); panel.archive_filter.setCurrentIndex(2); panel.search.setText('Synthetic employer 99')
    filter_time=time.perf_counter()-t0
    assert panel.table.rowCount()>0
    panel.search.clear()
    t0=time.perf_counter(); panel.table.sortItems(0); sort_time=time.perf_counter()-t0
    t0=time.perf_counter(); select_identity(panel.table,record.id); wait_idle(window); detail_time=time.perf_counter()-t0
    assert len(panel.detail.runs)==2
    t0=time.perf_counter(); service.documents.list_versions(record.id); docs_time=time.perf_counter()-t0
    t0=time.perf_counter(); service.repository.run_history(record.id); runs_time=time.perf_counter()-t0
    t0=time.perf_counter(); apps.event_history(record.id); events_time=time.perf_counter()-t0
    print(f'Phase 6F.1 synthetic 1000 applications: metadata={read_time:.3f}s SELECTs={selects} UI refresh={elapsed:.3f}s filter={filter_time:.3f}s sort={sort_time:.3f}s detail={detail_time:.3f}s docs={docs_time:.3f}s runs={runs_time:.3f}s events={events_time:.3f}s')


def test_cooperative_cancel_and_global_gate(desktop_app, monkeypatch):
    from test_ui_filtering import wait_until
    window, provider, apps, record = desktop_app
    panel = window.applications_panel
    panel.table.selectRow(0)
    wait_idle(window)
    panel.prepare()
    wait_idle(window)
    assert panel.review and panel.review.plan
    entered=threading.Event()
    release=threading.Event()
    def blocking_request(_):
        entered.set()
        assert release.wait(10)
    provider.hook=blocking_request
    monkeypatch.setattr(panel,'confirm_plan',lambda *_:True)
    panel.confirm_execution()
    try:
        wait_until(entered.is_set)
        assert window.busy and window.background_cancellable
        assert not window.jobs_panel.application_button.isEnabled()
        assert panel.new.isEnabled() and window.workspace_tabs.tabBar().isEnabled()
        assert not panel.tracking.isEnabled()
        window.request_background_cancellation()
    finally:
        release.set()
    wait_idle(window,timeout=30)
    assert len(provider.calls)==1
    assert panel.detail.runs[-1].status.value=='cancelled'
    assert not apps.get(record.id).submitted


def test_slow_generation_allows_independent_application_work(desktop_app, monkeypatch):
    from PySide6.QtCore import QTimer
    from test_ui_filtering import wait_until
    import time
    window,provider,apps,record=desktop_app; panel=window.applications_panel
    other=apps.create_manual(company='Independent',title='Engineer')
    panel.refresh(identity=record.id);wait_idle(window)
    panel.preparation.mode.setCurrentIndex(1);panel.prepare();wait_idle(window)
    entered,release=threading.Event(),threading.Event()
    def delayed(_):
        entered.set();assert release.wait(15)
    provider.hook=delayed
    monkeypatch.setattr(panel,'confirm_plan',lambda *_:True)
    beats=[];timer=QTimer();timer.setInterval(20);timer.timeout.connect(lambda:beats.append(time.monotonic()));timer.start()
    panel.confirm_execution()
    try:
        wait_until(entered.is_set)
        assert window.workspace_tabs.tabBar().isEnabled() and not window.database_button.isEnabled()
        window.workspace_tabs.setCurrentWidget(window.jobs_panel)
        wait_until(lambda:window._interactive_thread is None)
        window.workspace_tabs.setCurrentWidget(panel)
        panel.search.setText('Independent')
        wait_until(lambda:panel.table.rowCount()==1 and window._interactive_thread is None)
        panel.table.selectRow(0)
        wait_until(lambda:panel.current_id==other.id and panel.detail is not None and window._interactive_thread is None)
        assert panel.tracking.isEnabled()
        assert window.queue_application_review('Full')
        assert not window.queue_application_review('Quick')
        assert window.review_queue.next().application_id==other.id
        panel.tracking.notes.setPlainText('Saved during slow generation')
        panel.tracking.save.click()
        wait_until(lambda:apps.get(other.id).notes=='Saved during slow generation')
        wait_until(lambda:window._interactive_thread is None)
        assert window.processing_active and len(provider.calls)==1
        assert len(beats)>=2
        print('Slow generation GUI heartbeat maximum gap:',max(b-a for a,b in zip(beats,beats[1:])))
    finally:
        release.set();timer.stop()
    wait_idle(window,timeout=30)
    assert len(provider.calls)==5 and panel.current_id==other.id
    assert apps.get(other.id).notes=='Saved during slow generation'
    assert not apps.get(record.id).submitted
    assert not window.database_button.isEnabled()
    window.review_next_application();wait_idle(window)
    assert not window.review_queue.items and panel.current_id==other.id
    assert panel.tabs.currentWidget() is panel.preparation
    assert len(provider.calls)==5


@pytest.mark.parametrize("changed", [False, True])
def test_authorised_generation_queue(desktop_app, monkeypatch, changed):
    from test_ui_filtering import wait_until
    window,provider,apps,record=desktop_app;panel=window.applications_panel
    other=apps.create_manual(company='Queued Employer',title='Engineer',description='Laboratory research.')
    panel.refresh(identity=record.id);wait_idle(window)
    panel.preparation.mode.setCurrentIndex(1);panel.prepare();wait_idle(window)
    entered,release=threading.Event(),threading.Event()
    def delayed(_):
        entered.set();assert release.wait(20)
    provider.hook=delayed
    approvals=[]
    monkeypatch.setattr(panel,'confirm_plan',lambda *_:approvals.append(panel.current_id) or True)
    panel.confirm_execution()
    try:
        wait_until(entered.is_set)
        panel.search.setText('Queued Employer')
        wait_until(lambda:panel.table.rowCount()==1 and window._interactive_thread is None)
        panel.table.selectRow(0)
        wait_until(lambda:panel.current_id==other.id and panel.detail is not None and window._interactive_thread is None)
        assert panel.preparation.preflight.isEnabled()
        panel.prepare()
        wait_until(lambda:window._interactive_thread is None)
        assert panel.review is not None, (panel.message_label.text(),panel.preparation.review_view.toPlainText())
        assert panel.review.plan.logical_requests==5
        panel.confirm_execution()
        assert len(window.review_queue.items)==1 and len(provider.calls)==1
        assert approvals==[record.id,other.id]
        if changed:
            # Change the exact approved prompt, irrespective of its fixture filename.
            prompt=next(p for p in panel.window.project_root.rglob('*.txt') if p.name.startswith('P01'))
            prompt.write_text(prompt.read_text(encoding='utf-8')+'\nChanged after approval.',encoding='utf-8')
    finally:
        release.set()
    wait_until(lambda:bool(window.review_queue.history), timeout=30)
    wait_idle(window,timeout=30)
    assert window.review_queue.history[-1].status==('Requires attention' if changed else 'Completed')
    assert len(provider.calls)==(5 if changed else 10)
    assert approvals==[record.id,other.id]
    assert not apps.get(other.id).submitted


def test_convert_historical_folder_from_overview(desktop_app,monkeypatch):
    from jobtool.services.application_artifacts import ApplicationArtifactStore
    from jobtool.services.application_workspace import ApplicationWorkspace
    from test_ui_filtering import wait_until
    window,provider,apps,record=desktop_app;panel=window.applications_panel
    old_db=window.db_path
    original=ApplicationArtifactStore(window.application_output_root).application_directory(record,create=True)
    (original/'Notes.txt').write_text('Synthetic edits',encoding='utf-8')
    panel.refresh(identity=record.id);wait_idle(window)
    confirmations=[]
    monkeypatch.setattr(panel.tracking,'close_check',lambda:True)
    monkeypatch.setattr('jobtool.qt_applications.confirm',lambda parent,title,*args,**kwargs:confirmations.append(title) or True)
    panel.overview_action.setCurrentText('Convert historical folder name')
    panel.overview_dispatch()
    wait_until(lambda:window.db_path!=old_db,timeout=20);wait_idle(window)
    service=ApplicationWorkspace(window.db_path,window.project_root,output_root=window.application_output_root)
    service.bind_application(record.id)
    new=service.documents.folder(record.id)
    assert new.name=='(Synthetic Employer) Researcher' and (new/'Notes.txt').read_text()=='Synthetic edits'
    assert original.is_dir() and old_db.is_file() and not provider.calls
    assert confirmations==['Review historical folder conversion','Activate converted folder']


def test_add_menu_and_inline_recruitment_update(desktop_app,monkeypatch):
    window,_,apps,record=desktop_app;panel=window.applications_panel
    assert [a.text() for a in panel.new_menu.actions()]==['Add from existing vacancy','Add job manually']
    apps.record_submission(record.id,'2026-12-01');panel.refresh(identity=record.id);wait_idle(window)
    before=len(apps.event_history(record.id))
    monkeypatch.setattr('jobtool.qt_application_tracking.form_dialog',lambda *a,**k:False)
    panel.table.cellDoubleClicked.emit(panel.table.currentRow(),5);wait_idle(window)
    assert len(apps.event_history(record.id))==before
    def edit(parent,title,fields,**kwargs):
        assert title=='Update application status'
        controls=dict(fields);controls['Action'].setCurrentText('Interview scheduled')
        controls['Interview round'].setValue(2);controls['Actual date (YYYY-MM-DD)'].setText('2026-12-10')
        return True
    monkeypatch.setattr('jobtool.qt_application_tracking.form_dialog',edit)
    panel.table.cellDoubleClicked.emit(panel.table.currentRow(),5);wait_idle(window)
    assert panel.current_id==record.id and apps.recruitment_progress(record.id).interview_round==2
    assert apps.get(record.id).submitted and len(apps.event_history(record.id))==before+1


def test_full_matched_desktop_workflow(desktop_app, monkeypatch):
    """One synthetic matched vacancy through preparation, edits, P10 and actual tracking."""
    from test_ui_filtering import add_job
    from test_ui_matching import imported
    from test_application_documents import FakeProcess, fake_compiler
    from jobtool.services.application_compilation import ApplicationCompilation, CompilerSettings
    from PySide6.QtCore import Qt
    import json
    window, provider, apps, _ = desktop_app
    panel=window.applications_panel
    jid=add_job(window,'Synthetic matched research role')
    imported(window,jid,88)
    monkeypatch.setattr('jobtool.qt_applications.form_dialog',lambda *a,**k:True)
    window.open_application_for_job(jid)
    wait_idle(window)
    assert panel.detail.record.job_id==jid and panel.detail.record.preparation_match_json
    aid=panel.current_id
    panel.preparation.register.setChecked(True)
    panel.prepare(); wait_idle(window)
    assert panel.review.plan.logical_requests==7
    monkeypatch.setattr(panel,'confirm_plan',lambda *_:False)
    panel.confirm_execution(); assert not provider.calls
    panel.prepare(); wait_idle(window)
    monkeypatch.setattr(panel,'confirm_plan',lambda *_:True)
    panel.confirm_execution(); wait_idle(window,timeout=30)
    assert len(provider.calls)==7
    assert not apps.get(aid).submitted
    cv=next(r.document for r in panel.detail.documents if r.document.document_type=='cv')
    cl=next(r.document for r in reversed(panel.detail.documents) if r.document.document_type=='cover_letter')
    def select_document(doc):
        panel.documents.tabs.setCurrentIndex(0)
        for row in range(panel.documents.table.rowCount()):
            if panel.documents.table.item(row,0).data(Qt.ItemDataRole.UserRole)==doc.id:
                panel.documents.table.selectRow(row)
                return
        pytest.fail('Document not selectable')
    for doc, annotation in ((cv,False),(cl,True)):
        select_document(doc)
        panel.documents.action.setCurrentText('Create working copy'); panel.documents.dispatch(); wait_idle(window)
        copy=next(c for c in panel.documents.copies if c.source_document_id==doc.id)
        text=copy.path.read_text(encoding='utf-8-sig')
        copy.path.write_text(text.replace('\\begin{document}', '\\begin{document}\n% Synthetic user review'),encoding='utf-8')
        for idx in range(panel.documents.copy_table.rowCount()):
            if panel.documents.copy_table.item(idx,0).data(Qt.ItemDataRole.UserRole)==copy.working_id:
                panel.documents.copy_table.selectRow(idx);break
        panel.documents.copy_action.setCurrentText('Register annotated letter' if annotation else 'Register edits')
        panel.documents.dispatch_copy();wait_idle(window)
    edited=next(r.document for r in panel.detail.documents if r.document.role=='edited' and r.document.document_type=='cv')
    annotated=next(r.document for r in panel.detail.documents if r.document.role=='annotated')
    assert edited.parent_id==cv.id and annotated.parent_id==cl.id
    panel.prepare_finalisation(annotated.id);wait_idle(window)
    assert panel.review.plan.logical_requests==1
    panel.confirm_execution();wait_idle(window,timeout=30)
    assert len(provider.calls)==8 and provider.calls[-1].stage=='P10'
    final=next(r.document for r in panel.detail.documents if r.document.role=='finalised')
    settings=CompilerSettings(fake_compiler(window.project_root))
    panel.service.compiler=ApplicationCompilation(panel.service.documents,popen=lambda *a,**k:FakeProcess('success',*a,**k))
    monkeypatch.setattr('jobtool.qt_application_documents.confirm',lambda *a,**k:True)
    panel.perform('Inspect compiler',lambda s,c:s.compiler.readiness(settings),lambda r:panel.documents.compile_review(final,settings,r))
    wait_idle(window,timeout=30)
    pdf=next(r.document for r in panel.detail.documents if r.document.file_format=='pdf')
    assert pdf.source_document_id==final.id
    panel.documents.approve(edited);wait_idle(window)
    panel.documents.approve(pdf);wait_idle(window)
    assert not apps.get(aid).submitted
    def select_submission(parent,title,fields,**kwargs):
        controls=dict(fields)
        docs=controls['Exactly submitted versions (optional)']
        for idx in range(docs.count()):
            item=docs.item(idx)
            if item.data(Qt.ItemDataRole.UserRole) in {edited.id,pdf.id}:item.setCheckState(Qt.CheckState.Checked)
        controls['Matching'].setChecked(True)
        return True
    monkeypatch.setattr('jobtool.qt_application_tracking.form_dialog',select_submission)
    monkeypatch.setattr('jobtool.qt_application_tracking.confirm',lambda *a,**k:True)
    panel.tracking.submission();wait_idle(window)
    stored=apps.get(aid)
    assert stored.submitted and json.loads(stored.submission_match_json)['score']==88
    assert {d['document_id'] for d in json.loads(stored.submission_documents_json)}=={edited.id,pdf.id}

def select_identity(table,identity):
    from PySide6.QtCore import Qt
    for row in range(table.rowCount()):
        if table.item(row,0).data(Qt.ItemDataRole.UserRole)==identity:
            table.selectRow(row)
            return
    pytest.fail(f"Identity {identity} is not selectable")


def test_same_path_restore_clears_application_context(desktop_app,monkeypatch):
    from PySide6.QtWidgets import QFileDialog,QMessageBox
    from jobtool.data import initialize
    from jobtool.services.application_workspace import ApplicationWorkspace
    from test_ai_application import letter
    window,provider,apps,record=desktop_app
    panel=window.applications_panel
    select_identity(panel.table,record.id); wait_idle(window)
    source=window.project_root/'old.tex'; source.write_text(letter(),encoding='utf-8')
    old=panel.service.importer.import_file(record.id,source,'cover_letter',confirmed=True).document
    panel.refresh(); wait_idle(window)
    panel.preparation.guidance.setPlainText('Old application guidance')
    panel.tracking.notes.setPlainText('Unsaved old notes')
    panel.prepare(); wait_idle(window)
    review,revision=panel.review,panel.revision
    assert review.plan
    panel.documents.status.setText('Old inspection'); panel.runs.detail.setPlainText('Old run data')
    panel._pending_document=old.id; panel._pending_selection_id=record.id
    backup=window.project_root/'replacement.sqlite3'; initialize(backup)
    replacement=ApplicationWorkspace(backup,window.project_root,output_root=panel.service.generation.store.root)
    new=replacement.apps.create_manual(company='Replacement employer',title='Replacement role',description='New synthetic evidence.')
    assert new.id==record.id and new.storage_key!=record.storage_key
    new_doc=replacement.importer.import_file(new.id,source,'cover_letter',confirmed=True).document
    assert new_doc.id==old.id
    monkeypatch.setattr(QFileDialog,'getOpenFileName',lambda *a,**k:(str(backup),''))
    monkeypatch.setattr(QMessageBox,'question',lambda *a,**k:QMessageBox.StandardButton.Yes)
    monkeypatch.setattr(QMessageBox,'information',lambda *a,**k:None)
    monkeypatch.setattr('jobtool.qt_application_tracking.confirm',lambda *a,**k:False)
    window.restore()
    assert window.database_generation==0 and panel.tracking.drafts[record.id]=='Unsaved old notes'
    monkeypatch.setattr('jobtool.qt_application_tracking.confirm',lambda *a,**k:True)
    window.restore(); wait_idle(window,timeout=30)
    assert window.database_generation==1 and window._db_available
    assert panel.current_id is None and not panel.review and not panel.tracking.drafts
    assert not panel.preparation.guidance.toPlainText() and not panel._guidance
    assert panel._pending_document is None and 'Old' not in panel.runs.detail.toPlainText()
    select_identity(panel.table,new.id); wait_idle(window)
    assert panel.detail.record.storage_key==new.storage_key
    assert not panel.tracking.notes.toPlainText()
    panel._review_loaded((None,review),new.id,revision,lambda service:review)
    assert panel.review is None
    panel.documents.approve(old)
    assert not window.busy and not replacement.repository.get_document(new.id,new_doc.id).approved
    panel.confirm_execution()
    assert not provider.calls and provider.constructions==0


def test_modal_gate_and_note_drafts(desktop_app,monkeypatch):
    from PySide6.QtWidgets import QFileDialog
    from test_ui_filtering import wait_until
    window,provider,apps,record=desktop_app
    panel=window.applications_panel
    other=apps.create_manual(company='Other',title='Other role')
    panel.refresh(); wait_idle(window)
    select_identity(panel.table,record.id); wait_idle(window)
    panel.tracking.notes.setPlainText('First draft')
    panel.preparation.guidance.setPlainText('First guidance')
    select_identity(panel.table,other.id); wait_idle(window)
    assert not panel.tracking.notes.toPlainText() and not panel.preparation.guidance.toPlainText()
    panel.tracking.notes.setPlainText('Other draft'); panel.preparation.guidance.setPlainText('Other guidance')
    select_identity(panel.table,record.id); wait_idle(window)
    assert panel.tracking.notes.toPlainText()=='First draft'
    assert panel.preparation.guidance.toPlainText()=='First guidance'
    entered,release=threading.Event(),threading.Event()
    real=panel.service.apps.update_notes
    def blocked(*a,**k):
        entered.set(); assert release.wait(5); return real(*a,**k)
    monkeypatch.setattr(panel.service.apps,'update_notes',blocked)
    panel.tracking.save_notes()
    try:
        wait_until(entered.is_set)
        panel.tracking.notes.setPlainText('Newer draft')
        panel.search.setText('Other')
        assert panel.current_id==record.id
    finally:
        release.set()
    wait_idle(window)
    assert apps.get(record.id).notes=='First draft'
    assert panel.tracking.drafts[record.id]=='Newer draft'
    panel.search.clear(); wait_idle(window)
    select_identity(panel.table,record.id); wait_idle(window)
    assert panel.tracking.notes.toPlainText()=='Newer draft'
    monkeypatch.setattr(QFileDialog,'getOpenFileName',lambda *a,**k:pytest.fail('Restore admitted during modal'))
    def confirm(*a,**k):
        assert window.busy
        select_identity(panel.table,other.id)
        assert panel.current_id==record.id
        window.restore()
        return True
    monkeypatch.setattr('jobtool.qt_application_tracking.confirm',confirm)
    panel.tracking.action.setCurrentText('Archive / restore')
    panel.tracking.dispatch(); wait_idle(window)
    assert apps.get(record.id).archived_at and not apps.get(other.id).archived_at
    assert panel.tracking.drafts[other.id]=='Other draft'
    assert not provider.calls


def test_preflight_invalidations_and_picker_cancel(desktop_app,monkeypatch):
    from PySide6.QtWidgets import QFileDialog
    window,provider,apps,record=desktop_app
    panel=window.applications_panel
    select_identity(panel.table,record.id); wait_idle(window)
    prep=panel.preparation
    prep._set_files('style',(Path('synthetic.tex'),))
    revision=panel.revision
    monkeypatch.setattr(QFileDialog,'getOpenFileNames',lambda *a,**k:([],''))
    prep._choose_files('style')
    assert prep.style_files==(Path('synthetic.tex'),) and panel.revision==revision
    prep._set_files('style',())
    panel.prepare(); wait_idle(window)
    assert panel.review.plan
    prep.mode.setCurrentIndex(1)
    assert panel.review is None
    panel.confirm_execution()
    assert not provider.calls and provider.constructions==0
    prep.cv.setText('nonexistent-master.tex')
    panel.prepare(); wait_idle(window)
    assert panel.review and panel.review.plan is None
    assert not panel.preparation.execute.isEnabled()
    assert not panel.detail.runs


def test_recovery_generation_and_document_confirmation(desktop_app,monkeypatch):
    from PySide6.QtWidgets import QInputDialog
    from test_application_execution import SimulatedInterruption,execute
    from jobtool.services.application_checkpoints import DurableCheckpoints
    from jobtool.services.application_documents import ApplicationDocuments
    from jobtool.services.application_document_import import ApplicationDocumentImport
    from test_application_documents import Crash
    from test_ai_application import letter
    window,provider,apps,record=desktop_app
    panel=window.applications_panel
    select_identity(panel.table,record.id); wait_idle(window)
    service=panel.service; generation=service.generation
    def interruption(point):
        if point=='after_request_checkpoint':raise SimulatedInterruption()
    generation.engine._checkpoint_factory=lambda:DurableCheckpoints(generation.repository,generation.applications,generation.store,fault=interruption)
    with pytest.raises(SimulatedInterruption):
        execute(generation,generation.preflight(record.id).plan)
    run=generation.repository.run_history(record.id)[0]
    baseline=provider.constructions
    panel.refresh(); wait_idle(window)
    monkeypatch.setattr('jobtool.qt_application_runs.text_dialog',lambda *a,**k:None)
    monkeypatch.setattr('jobtool.qt_application_runs.confirm',lambda *a,**k:False)
    panel.runs.recovery(run); wait_idle(window)
    assert generation.repository.get_run(run.id).status==run.status
    assert 'uncertain' in panel.runs.detail.toPlainText().lower()
    monkeypatch.setattr('jobtool.qt_application_runs.confirm',lambda *a,**k:True)
    panel.runs.recovery(run); wait_idle(window)
    assert generation.repository.get_run(run.id).status.value=='interrupted'
    assert provider.constructions==baseline
    def fault(point):
        if point=='staged':raise Crash()
    broken=ApplicationDocuments(generation,fault=fault)
    source=window.project_root/'recovery.tex'; source.write_text(letter(),encoding='utf-8')
    original=source.read_bytes()
    with pytest.raises(Crash):
        ApplicationDocumentImport(broken).import_file(record.id,source,'cover_letter',confirmed=True)
    pending=service.repository.document_history(record.id)[0]
    panel.refresh(); wait_idle(window)
    monkeypatch.setattr('jobtool.qt_application_documents.text_dialog',lambda *a,**k:None)
    monkeypatch.setattr(QInputDialog,'getItem',lambda parent,title,prompt,items,*a,**k:(items[0],True))
    monkeypatch.setattr('jobtool.qt_application_documents.confirm',lambda *a,**k:False)
    panel.documents.recovery(); wait_idle(window)
    assert service.repository.get_document(record.id,pending.id)==pending
    monkeypatch.setattr('jobtool.qt_application_documents.confirm',lambda *a,**k:True)
    panel.documents.recovery(); wait_idle(window)
    doc=service.repository.get_document(record.id,pending.id)
    assert doc.publication_status.value=='published'
    assert source.read_bytes()==original and provider.constructions==baseline
    assert not apps.get(record.id).submitted


def test_historical_inspection_and_external_editor(desktop_app,monkeypatch):
    from PySide6.QtWidgets import QFileDialog,QInputDialog
    from test_ai_application import letter
    window,provider,apps,record=desktop_app
    panel=window.applications_panel; select_identity(panel.table,record.id); wait_idle(window)
    folder=window.project_root/'Historical records'; folder.mkdir()
    source=folder/'historical.tex'; source.write_text(letter(),encoding='utf-8')
    (folder/'unrelated.bin').write_bytes(b'unsupported')
    original=source.read_bytes()
    monkeypatch.setattr(QFileDialog,'getExistingDirectory',lambda *a,**k:str(folder))
    monkeypatch.setattr('jobtool.qt_application_documents.text_dialog',lambda *a,**k:None)
    monkeypatch.setattr(QInputDialog,'getItem',lambda parent,title,prompt,items,*a,**k:(items[0],False))
    panel.documents.inspect_historical_folder(); wait_idle(window)
    assert not panel.detail.documents
    monkeypatch.setattr('jobtool.qt_application_documents.form_dialog',lambda *a,**k:True)
    panel.documents.import_selected(source,record.id); wait_idle(window)
    doc=panel.detail.documents[0].document; assert doc.actual_created_at is None
    panel.documents.import_selected(source,record.id); wait_idle(window)
    assert len(panel.detail.documents)==1 and source.read_bytes()==original
    select_identity(panel.documents.table,doc.id)
    panel.documents.action.setCurrentText('Create working copy'); panel.documents.dispatch(); wait_idle(window)
    copy=panel.documents.copies[0]
    editor=folder/'Éditeur synthétique.exe'; editor.write_bytes(b'not launched')
    launches=[]
    panel.service.external.popen=lambda args,**kw:launches.append((args,kw))
    def form(arguments,remember=True):
        def fill(parent,title,fields,**k):
            controls=dict(fields)
            controls['Editor executable (blank = system default)'].setText(str(editor))
            controls['Arguments (JSON list; one {file})'].setText(arguments)
            controls[''].setChecked(remember)
            return True
        return fill
    monkeypatch.setattr('jobtool.qt_application_documents.form_dialog',form('{"{file}": 1}'))
    panel.documents.editor_dialog(copy,{}); wait_idle(window)
    assert not launches and 'Invalid editor arguments' in panel.message_label.text()
    monkeypatch.setattr('jobtool.qt_application_documents.form_dialog',form('["--edit", "{file}"]'))
    panel.documents.editor_dialog(copy,{}); wait_idle(window)
    assert launches[0][0]==[str(editor),'--edit',str(copy.path)]
    assert launches[0][1]['shell'] is False
    assert panel.service.tool_settings()['editor']['arguments']==['--edit','{file}']
    assert len(panel.detail.documents)==1 and source.read_bytes()==original
    assert not apps.get(record.id).submitted and not provider.calls


def test_approval_warning_change_requires_new_confirmation(desktop_app,monkeypatch):
    from test_ai_application import letter
    from test_application_documents import FakeProcess,fake_compiler
    from jobtool.services.application_compilation import ApplicationCompilation,CompilerSettings
    window,provider,apps,record=desktop_app
    panel=window.applications_panel; select_identity(panel.table,record.id); wait_idle(window)
    source=window.project_root/'source.tex'; source.write_text(letter(),encoding='utf-8')
    doc=panel.service.importer.import_file(record.id,source,'cover_letter',confirmed=True).document
    compiler=ApplicationCompilation(panel.service.documents,popen=lambda *a,**k:FakeProcess('warnings',*a,**k))
    config=CompilerSettings(fake_compiler(window.project_root))
    result=compiler.compile(record.id,doc.id,config,acknowledged=True)
    assert result.pdf_document_id
    panel.refresh(); wait_idle(window)
    pdf=next(r.document for r in panel.detail.documents if r.document.id==result.pdf_document_id)
    managed=panel.service.documents.inspect(record.id,doc.id).path
    def modify(*a,**k):
        managed.write_bytes(b'changed after warning review')
        return True
    monkeypatch.setattr('jobtool.qt_application_documents.confirm',modify)
    panel.documents.approve(pdf); wait_idle(window)
    assert not panel.service.repository.get_document(record.id,pdf.id).approved
    assert 'warnings changed' in panel.message_label.text()
    monkeypatch.setattr('jobtool.qt_application_documents.confirm',lambda *a,**k:True)
    panel.documents.approve(pdf); wait_idle(window)
    assert panel.service.repository.get_document(record.id,pdf.id).approved
    assert not apps.get(record.id).submitted and not provider.calls


def test_close_during_paid_confirmation_declines(desktop_app,monkeypatch):
    window,provider,apps,record=desktop_app
    panel=window.applications_panel; select_identity(panel.table,record.id); wait_idle(window)
    window.show(); panel.prepare(); wait_idle(window)
    def close(*a):
        window.close()
        assert window.closing_after_task
        return True
    monkeypatch.setattr(panel,'confirm_plan',close)
    panel.confirm_execution()
    from test_ui_filtering import wait_until
    wait_until(lambda:not window.isVisible())
    assert not provider.calls and provider.constructions==0
    assert not panel.service.repository.run_history(record.id)

def test_hidden_completion_and_worker_error(desktop_app,monkeypatch):
    from test_ui_filtering import wait_until
    from jobtool.services.applications import ApplicationError
    window,provider,apps,record=desktop_app
    panel=window.applications_panel; select_identity(panel.table,record.id); wait_idle(window)
    entered,release=threading.Event(),threading.Event()
    real=panel.service.apps.update_notes
    def write(s,c):
        assert threading.get_ident()!=main
        entered.set(); assert release.wait(5)
        return real(record.id,'Background mutation')
    main=threading.get_ident()
    assert panel.perform('Background mutation',write,lambda _:panel.refresh_after('Saved'))
    try:
        wait_until(entered.is_set)
        window.workspace_tabs.setCurrentWidget(window.jobs_panel)
        assert window.busy and not window.jobs_panel.application_button.isEnabled()
    finally:release.set()
    wait_idle(window)
    assert apps.get(record.id).notes=='Background mutation'
    assert window.workspace_tabs.currentWidget() is window.jobs_panel
    for target in (window.matching_panel,panel,window.jobs_panel,panel):
        if target is window.matching_panel:
            window.show_find_workspace(target)
        else:
            window.workspace_tabs.setCurrentWidget(target)
        wait_idle(window)
    select_identity(panel.table,record.id); wait_idle(window)
    assert panel.detail.record.notes=='Background mutation'
    def fail(*a):raise ApplicationError('Synthetic safe failure')
    assert panel.perform('Failing operation',fail,lambda _:pytest.fail('Unexpected success'))
    wait_idle(window)
    assert 'Synthetic safe failure' in panel.message_label.text() and panel.new.isEnabled()
    with monkeypatch.context() as patch:
        patch.setattr(panel.service,'summaries',fail)
        panel.refresh(); wait_idle(window)
        assert panel.table.rowCount()==0 and panel.detail is None
        assert 'unavailable' in panel.metrics.text()
    panel.refresh(); wait_idle(window)
    assert panel.table.rowCount()==1 and not provider.calls


@pytest.mark.parametrize('cancellable',[True,False])
def test_close_waits_for_active_operation(desktop_app,monkeypatch,cancellable):
    from PySide6.QtWidgets import QMessageBox
    from test_ui_filtering import wait_until
    window,provider,apps,record=desktop_app
    panel=window.applications_panel; select_identity(panel.table,record.id); wait_idle(window)
    window.show()
    entered,release=threading.Event(),threading.Event()
    checkpoint=[]
    def work(s,c):
        entered.set(); assert release.wait(5)
        checkpoint.append(c.cancellation_requested)
        if not c.cancellation_requested:s.apps.update_notes(record.id,'Settled publication surrogate')
        return True
    assert panel.perform('Synthetic safe settlement',work,lambda _:None,cancellable=cancellable)
    monkeypatch.setattr(QMessageBox,'question',lambda *a,**k:QMessageBox.StandardButton.Yes)
    try:
        wait_until(entered.is_set)
        window.close()
        assert window.isVisible() and window.closing_after_task
    finally:release.set()
    wait_idle(window)
    wait_until(lambda:not window.isVisible())
    assert checkpoint==[cancellable]
    assert apps.get(record.id).notes==(None if cancellable else 'Settled publication surrogate')
    assert not provider.calls


def test_historical_submission_corrections_and_repeated_events(desktop_app,monkeypatch):
    window,provider,apps,record=desktop_app
    panel=window.applications_panel; select_identity(panel.table,record.id); wait_idle(window)
    def form(parent,title,fields,**k):
        controls=dict(fields)
        if title=='Record actual submission':
            controls[''].setChecked(True)
        elif title=='Correct submission history':
            controls[''].setChecked(False); controls['Date'].setText('2025-01-03')
            controls['Reason / note'].setText('Synthetic corrected date')
        elif title=='Reverse falsely recorded submission':
            controls['Required reason'].setText('Synthetic mistaken record')
        elif title=='Record recruitment event':
            controls['Event'].setCurrentText('Response received'); controls['Actual date (blank = unknown)'].clear()
        return True
    monkeypatch.setattr('jobtool.qt_application_tracking.form_dialog',form)
    monkeypatch.setattr('jobtool.qt_application_tracking.confirm',lambda *a,**k:True)
    panel.tracking.submission(); wait_idle(window)
    assert apps.get(record.id).submitted and apps.get(record.id).applied_at is None
    panel.tracking.action.setCurrentText('Correct submission'); panel.tracking.dispatch(); wait_idle(window)
    assert apps.get(record.id).applied_at=='2025-01-03'
    panel.tracking.action.setCurrentText('Recruitment event')
    for _ in range(2):panel.tracking.dispatch(); wait_idle(window)
    assert sum(e.event_type=='response_received' for e in apps.event_history(record.id))==2
    panel.tracking.action.setCurrentText('Reverse false submission'); panel.tracking.dispatch(); wait_idle(window)
    assert not apps.get(record.id).submitted
    assert sum(e.event_type=='submission_corrected' for e in apps.event_history(record.id))==2
    panel.archive_filter.setCurrentIndex(2)
    panel.tracking.action.setCurrentText('Archive / restore'); panel.tracking.dispatch(); wait_idle(window)
    assert apps.get(record.id).archived_at
    panel.tracking.dispatch(); wait_idle(window)
    assert not apps.get(record.id).archived_at and not provider.calls


def test_no_provider_without_credentials_or_archived_application(desktop_app,monkeypatch):
    window,provider,apps,record=desktop_app
    panel=window.applications_panel; select_identity(panel.table,record.id); wait_idle(window)
    # Fresh preflight services must see missing credentials as well.
    monkeypatch.setenv('OPENAI_API_KEY','')
    panel.prepare(); wait_idle(window)
    assert panel.review and panel.review.plan is None
    panel.confirm_execution()
    assert provider.constructions==0
    apps.set_archived(record.id,True)
    panel.archive_filter.setCurrentIndex(2)
    panel.refresh(); wait_idle(window)
    select_identity(panel.table,record.id); wait_idle(window)
    panel.prepare(); panel.confirm_execution()
    assert not panel.review and not panel.preparation.preflight.isEnabled() and provider.constructions==0


def test_individual_url_import_review_and_decline(desktop_app, monkeypatch):
    from jobtool.services.vacancy_import import VacancyPreview
    from jobtool.services.job_domain import SQLiteJobDomainService
    from jobtool.services.contracts import TaskContext
    from PySide6.QtWidgets import QInputDialog
    window, provider, apps, record = desktop_app
    url = 'https://www.linkedin.com/jobs/view/123456/'
    seen = []
    def preview(value, ctx):
        seen.append((value, threading.get_ident()))
        return VacancyPreview(url, '123456', 'Researcher', 'Synthetic Company', 'Berlin', 'Synthetic description', 'Review extracted details.')
    monkeypatch.setattr(QInputDialog, 'getText', lambda *_: (url, True))
    monkeypatch.setattr('jobtool.services.vacancy_import.retrieve', preview)
    monkeypatch.setattr('jobtool.qt_application_views.form_dialog', lambda *a, **k: False)
    window.workspace_tabs.setCurrentWidget(window.find_tabs); window.find_tabs.setCurrentIndex(0)
    wait_idle(window)
    window.import_url_button.click(); wait_idle(window)
    assert seen and seen[-1][1] != threading.get_ident()
    domain = SQLiteJobDomainService(window.db_path)
    assert not domain.get_observations()
    monkeypatch.setattr('jobtool.qt_application_views.form_dialog', lambda *a, **k: True)
    window.import_url_button.click(); wait_idle(window)
    assert len(domain.get_observations()) == 1
    assert window.workspace_tabs.currentWidget() is window.jobs_panel
    assert not provider.calls


def test_excel_export_filtered_confirmation(desktop_app,monkeypatch,tmp_path):
    from openpyxl import load_workbook
    from jobtool.services.application_export import export_workbook
    window, provider, apps, record = desktop_app
    apps.record_submission(record.id,'2026-10-01')
    panel=window.applications_panel; panel.refresh();wait_idle(window)
    out=tmp_path/'report.xlsx'
    def form(parent,title,fields,**kwargs):
        controls=dict(fields);controls['Applications'].setCurrentIndex(2);controls['Language'].setCurrentText('German')
        controls['Workbook'].findChild(__import__('PySide6.QtWidgets',fromlist=['QLineEdit']).QLineEdit).setText(str(out))
        return True
    monkeypatch.setattr('jobtool.qt_applications.form_dialog',form)
    calls=[]
    def export(*args):
        calls.append(threading.get_ident());return export_workbook(*args)
    monkeypatch.setattr('jobtool.services.application_export.export_workbook',export)
    panel.export_button.click();wait_idle(window)
    assert calls and calls[0]!=threading.get_ident()
    wb=load_workbook(out);assert wb.active.title=='Bewerbungen' and wb.active.max_row==2;wb.close()
    original=out.read_bytes();monkeypatch.setattr('jobtool.qt_applications.confirm',lambda *_:False)
    panel.export_button.click();wait_idle(window)
    assert len(calls)==1 and out.read_bytes()==original and not provider.calls
