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
    monkeypatch.setattr('jobtool.ui.readiness', lambda: [])
    monkeypatch.setattr(SearchConfigService, 'load', lambda self: ())
    qt = QApplication.instance() or QApplication([])
    font = Path(r"C:\Windows\Fonts\segoeui.ttf")
    if not QFontDatabase.families() and font.is_file():
        if QFontDatabase.addApplicationFont(str(font)) >= 0:
            qt.setFont(QFont("Segoe UI", 10))
    provider = Provider()
    db = project / 'canonical.sqlite3'
    storage = tempfile.TemporaryDirectory(prefix="a6f-", dir=Path.home() / "AppData/Local/Temp" if (Path.home() / "AppData/Local/Temp").is_dir() else None)
    window = MainWindow(project_root=project, database_path=db,
                        application_output_root=Path(storage.name) / "Applications",
                        application_provider_factory=lambda: provider)
    apps = ApplicationService(db)
    record = apps.create_manual(company='Synthetic Employer', title='Researcher',
                                description='Laboratory research and quantitative analysis.')
    window.workspace_tabs.setCurrentWidget(window.applications_panel)
    wait_idle(window)
    yield window, provider, apps, record
    if window.busy:
        window.request_background_cancellation()
        wait_idle(window)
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
    panel.preparation.register.setChecked(True)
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
    assert not apps.get(record.id).submitted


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
    window, _, _, _ = desktop_app
    panel = window.applications_panel
    panel.table.selectRow(0)
    wait_idle(window)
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
    sizes = [(820, 600), (1280, 800)]
    if QApplication.platformName() == 'windows':
        screen = window.screen().availableGeometry()
        sizes = [(820, 600), (min(1280, screen.width()-32), min(800, screen.height()-48))]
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
        QTest.keyClick(default, Qt.Key.Key_Return)
    QTimer.singleShot(50, decline)
    assert confirm(panel, 'Synthetic paid plan', 'No live calls', 'Authorise exact plan') is False
    assert seen == ['Decline']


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


def test_metadata_listing_performance_and_no_private_payloads(desktop_app):
    import time
    window, _, apps, record = desktop_app
    for i in range(150):
        apps.create_manual(company=f'Synthetic employer {i}', title='Research', description='Synthetic description ' * 60,
                           notes='Synthetic private note ' * 40)
    t0=time.perf_counter()
    summaries=apps.list_summaries(include_archived=True,metadata_only=True)
    read_time=time.perf_counter()-t0
    assert len(summaries)==151
    assert all(s.application.vacancy.description is None and s.application.notes is None for s in summaries)
    panel=window.applications_panel
    t0=time.perf_counter()
    panel.refresh()
    wait_idle(window)
    elapsed=time.perf_counter()-t0
    assert panel.table.rowCount()==151
    print(f'Phase 6F synthetic 151 applications: metadata={read_time:.3f}s UI refresh={elapsed:.3f}s')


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
        assert not panel.new.isEnabled()
        previous=panel.current_id
        panel.table.clearSelection()
        assert panel.current_id==previous
        window.request_background_cancellation()
    finally:
        release.set()
    wait_idle(window,timeout=30)
    assert len(provider.calls)==1
    assert panel.detail.runs[-1].status.value=='cancelled'
    assert not apps.get(record.id).submitted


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
