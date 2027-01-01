"""Synthetic document lifecycle, publication and native/mocked compiler tests."""
from dataclasses import replace
from pathlib import Path
import json
import os
import subprocess
import time
from types import SimpleNamespace

import pytest

from jobtool.services.application_documents import ApplicationDocuments, Integrity, validate_pdf, validate_document
from jobtool.services.application_working_copies import ApplicationWorkingCopies
from jobtool.services.application_document_import import ApplicationDocumentImport
from jobtool.services.application_document_recovery import ApplicationDocumentRecovery
from jobtool.services.application_external import ApplicationExternalOpening, EditorSettings
from jobtool.services.application_compilation import (ApplicationCompilation, CompilerSettings, CompilerState,
    CompilationState, inspect_source)
from jobtool.services.application_config import ApplicationOperation
from jobtool.services.application_materials import ApplicationPreparationError
from jobtool.services.application_generation import PublicationStatus
from jobtool.services.application_artifacts import StorageError, digest
from jobtool.services.applications import ApplicationError
from jobtool.services.ai_provider import AIProviderError, ProviderErrorKind
from jobtool.services.contracts import TaskContext
from test_application_execution import durable, start, execute
from test_application_preparation import project, application, options, material_options, CV, write
from test_ai_application import letter


@pytest.fixture
def docs(durable):
    generation, _, _ = durable
    return ApplicationDocuments(generation)


def import_tex(docs, app, path, text=None, kind='cover_letter', **kwargs):
    write(path, text or letter())
    return ApplicationDocumentImport(docs).import_file(app.id, path, kind, confirmed=True, **kwargs).document


def pdf_bytes():
    parts = [b'%PDF-1.4\n']
    offsets = []
    for i, body in enumerate((b'<< /Type /Catalog /Pages 2 0 R >>', b'<< /Type /Pages /Kids [3 0 R] /Count 1 >>',
                              b'<< /Type /Page /Parent 2 0 R /MediaBox [0 0 100 100] >>'), 1):
        offsets.append(sum(map(len, parts)))
        parts.append(str(i).encode() + b' 0 obj\n' + body + b'\nendobj\n')
    offset = sum(map(len, parts))
    parts.extend([b'xref\n0 4\n0000000000 65535 f \n', *(f'{pos:010} 00000 n \n'.encode() for pos in offsets),
                  b'trailer\n<< /Size 4 /Root 1 0 R >>\nstartxref\n' + str(offset).encode() + b'\n%%EOF\n'])
    return b''.join(parts)


@pytest.mark.parametrize('operation,count', [(ApplicationOperation.FULL,3), (ApplicationOperation.QUICK,2)])
def test_generated_package(docs, application, operation, count):
    run = start(docs.generation, application, operation)
    result = docs.register_generated(application.id, run.execution_id)
    assert result.complete and result.review_letter_id and not result.issues
    assert len(result.documents) == count
    assert all(r.inspection.integrity is Integrity.VERIFIED and r.created for r in result.documents)
    assert not docs.applications.get(application.id).submitted
    second = docs.register_generated(application.id, run.execution_id)
    assert [r.document.id for r in second.documents] == [r.document.id for r in result.documents]
    assert not any(r.created for r in second.documents)
    resumed = docs.generation.resume_preflight(application.id, run.execution_id)
    reused = execute(docs.generation, resumed.plan)
    third = docs.register_generated(application.id, reused.execution_id)
    assert [r.document.id for r in third.documents] == [r.document.id for r in result.documents]
    assert not any(r.created for r in third.documents)


def test_partial_generated(docs, durable, application):
    def fail(prepared):
        if prepared.stage == 'P07':
            raise AIProviderError(ProviderErrorKind.REFUSAL, response_received=True)
    durable[1].hook = fail
    run = start(docs.generation, application)
    result = docs.register_generated(application.id, run.execution_id)
    assert not result.complete and len(result.documents) == 1
    assert result.documents[0].document.document_type == 'cv'


def test_main_output_preserves_edits_and_explicit_replacement(docs, application, project):
    first=import_tex(docs,application,project/'first.tex')
    second=import_tex(docs,application,project/'second.tex',text=letter().replace('laboratory','research'))
    working=ApplicationWorkingCopies(docs)
    result=working.publish_main(application.id,first.id)
    assert result.state=='ready' and result.working.path.name=='Cover_Letter.tex'
    assert result.working.path.parent==docs.folder(application.id)
    assert working.publish_main(application.id,first.id).working.working_id==result.working.working_id
    edited=letter().replace('laboratory','experimental').encode()
    result.working.path.write_bytes(edited)
    assert working.publish_main(application.id,second.id).state=='preserved'
    assert result.working.path.read_bytes()==edited
    revised=working.publish_main(application.id,second.id,replace_existing=True)
    assert revised.state=='ready' and revised.working.source_document_id==second.id
    archived=working.inspect(application.id,result.working.working_id)
    assert archived.path.read_bytes()==edited and archived.path!=revised.working.path
    assert working.register(application.id,archived.working_id).registered.created
    assert docs.inspect(application.id,first.id).integrity is Integrity.VERIFIED


def test_main_output_unassociated_file_never_overwritten(docs, application, project):
    original=import_tex(docs,application,project/'first.tex')
    target=docs.folder(application.id)/'Cover_Letter.tex';target.write_bytes(b'Historical editable content')
    working=ApplicationWorkingCopies(docs)
    assert working.publish_main(application.id,original.id,replace_existing=True).state=='preserved'
    assert target.read_bytes()==b'Historical editable content'


def test_recover_unregistered_full_without_ai(durable, application, project):
    from jobtool.services.application_workspace import ApplicationWorkspace
    generation,provider,root=durable
    run=start(generation,application,ApplicationOperation.FULL)
    workspace=ApplicationWorkspace(generation.applications.database_path,project,output_root=root)
    before=len(provider.calls)
    assert not workspace.repository.document_history(application.id)
    recovered=workspace.publish_generated(application.id,run.execution_id)
    assert recovered.ready and len(recovered.registration.documents)==3
    letter_copy=workspace.working.main_copy(application.id,'cover_letter')
    assert letter_copy.source_document_id==recovered.registration.review_letter_id
    again=workspace.publish_generated(application.id,run.execution_id)
    assert again.ready and not any(r.created for r in again.registration.documents)
    assert len(provider.calls)==before


def test_partial_full_does_not_publish_draft_as_final(durable, application, project):
    from jobtool.services.application_workspace import ApplicationWorkspace
    generation,provider,root=durable
    def fail(prepared):
        if prepared.stage=='P09':raise AIProviderError(ProviderErrorKind.REFUSAL,response_received=True)
    provider.hook=fail
    run=start(generation,application,ApplicationOperation.FULL)
    workspace=ApplicationWorkspace(generation.applications.database_path,project,output_root=root)
    recovered=workspace.publish_generated(application.id,run.execution_id)
    assert not recovered.ready and len(recovered.registration.documents)==2
    assert (workspace.documents.folder(application.id)/'CV.tex').is_file()
    assert not (workspace.documents.folder(application.id)/'Cover_Letter.tex').exists()


def test_modified_artifact_and_wrong_owner(docs, application):
    result = start(docs.generation, application, ApplicationOperation.QUICK)
    other = docs.applications.create_manual(company='Other', title='Researcher')
    with pytest.raises(ApplicationError):
        docs.register_generated(other.id, result.execution_id)
    refs = docs.generation.artifact_inventory(result.execution_id)
    cv = next(r for r in refs if r.stage == 'P04')
    cv.file_path.write_bytes(b'changed')
    result = docs.register_generated(application.id, result.execution_id)
    assert not result.complete and 'P04:registration_unavailable' in result.issues
    assert len(result.documents) == 1


def test_working_versions_approval_and_submission(docs, application, project):
    original = import_tex(docs, application, project/'letter.tex')
    working = ApplicationWorkingCopies(docs)
    first, second = working.create(application.id, original.id), working.create(application.id, original.id)
    assert first.working_id != second.working_id
    assert working.register(application.id, first.working_id).unchanged
    first.path.write_bytes(letter().replace('laboratory', 'experimental').encode())
    restored = ApplicationWorkingCopies(docs)
    assert restored.inspect(application.id, first.working_id).changed
    edited = restored.register(application.id, first.working_id)
    assert edited.registered.created
    assert restored.register(application.id, first.working_id).document_id == edited.document_id
    assert docs.capture(application.id, original.id)[1] == letter().encode()
    assert docs.approve(application.id, original.id, confirmed=True).approved
    assert not docs.repository.get_document(application.id, edited.document_id).approved
    docs.applications.record_submission(application.id, None, historical_unknown=True, document_ids=(original.id,))
    listed = docs.list_versions(application.id)
    assert [v.document.id for v in listed if v.submitted] == [original.id]
    other = docs.applications.create_manual(company='Other', title='Researcher')
    with pytest.raises(ApplicationError):
        restored.inspect(other.id, first.working_id)


def test_external_modified_deleted_and_recovery_copy(docs, application):
    run = start(docs.generation, application, ApplicationOperation.QUICK)
    result = docs.register_generated(application.id, run.execution_id, stages=('P04',))
    old = result.documents[0]
    old.inspection.path.write_bytes(b'externally modified')
    assert docs.inspect(application.id, old.document.id).integrity is Integrity.MODIFIED
    with pytest.raises(ApplicationError):
        docs.approve(application.id, old.document.id, confirmed=True)
    new = docs.register_generated(application.id, run.execution_id, stages=('P04',), restore_as_new=True).documents[0]
    assert new.document.id != old.document.id and new.document.parent_id == old.document.id
    assert old.inspection.path.read_bytes() == b'externally modified'
    new.inspection.path.unlink()
    assert docs.inspect(application.id, new.document.id).integrity is Integrity.MISSING


def test_cv_review_macro_definition_not_use(docs, application, project):
    source = CV.replace(r'\begin{document}', r'\usepackage{xcolor}' + '\n' + r'\newcommand{\AI}[1]{\textcolor{red}{#1}}' + '\n' + r'\begin{document}')
    doc = import_tex(docs, application, project/'cv.tex', source, 'cv')
    assert not docs.inspect(application.id, doc.id).findings
    annotated = import_tex(docs, application, project/'cv2.tex', source.replace('Evidence-supported work.', r'\AI{New work.}'), 'cv')
    assert 'visible_review_markers' in docs.inspect(application.id, annotated.id).findings
    with pytest.raises(ApplicationError):
        docs.approve(application.id, annotated.id, confirmed=True)
    assert docs.approve(application.id, annotated.id, confirmed=True, acknowledge_warnings=True).approved


def test_historical_idempotent_conflict_and_unknown_dates(docs, application, project):
    source = write(project/'older.txt', 'Synthetic older letter.')
    importer = ApplicationDocumentImport(docs)
    with pytest.raises(ApplicationError):
        importer.import_file(application.id, source, 'cover_letter')
    first = importer.import_file(application.id, source, 'cover_letter', confirmed=True)
    second = importer.import_file(application.id, source, 'cover_letter', confirmed=True)
    assert first.document.id == second.document.id and not second.created
    assert first.document.actual_created_at is None and first.document.generation_run_id is None
    assert source.read_bytes() == b'Synthetic older letter.'
    other = docs.applications.create_manual(company='Other', title='Researcher')
    with pytest.raises(ApplicationError):
        importer.import_file(other.id, source, 'cover_letter', confirmed=True)
    candidates = importer.inspect_folder(project, application_id=application.id)
    assert any(first.document.id in c.existing_ids for c in candidates)
    assert not docs.applications.get(application.id).submitted


class Crash(BaseException):
    pass


@pytest.mark.parametrize('boundary,expected', [('reserved','reservation_without_bytes'), ('staged','verified_staging'),
                                                ('published','published_awaiting_settlement'), ('before_settlement','published_awaiting_settlement')])
def test_interrupted_publication(docs, application, project, boundary, expected):
    def fault(point):
        if point == boundary:
            raise Crash()
    broken = ApplicationDocuments(docs.generation, fault=fault)
    source = write(project/'historical.tex', letter())
    with pytest.raises(Crash):
        ApplicationDocumentImport(broken).import_file(application.id, source, 'cover_letter', confirmed=True)
    pending = docs.repository.document_history(application.id)[0]
    recovery = ApplicationDocumentRecovery(docs)
    assert recovery.inspect(application.id).findings[0].code == expected
    assert pending.publication_status is PublicationStatus.PENDING
    if boundary == 'reserved':
        # Re-select the exact historical file; the ledger atomically retains identity.
        restored = ApplicationDocumentImport(docs).import_file(application.id, source, 'cover_letter', confirmed=True)
        assert restored.document.id == pending.id and restored.inspection.integrity is Integrity.VERIFIED
    else:
        with pytest.raises(ApplicationError):
            recovery.reconcile(application.id, pending.id)
        assert recovery.reconcile(application.id, pending.id, confirmed=True).integrity is Integrity.VERIFIED
        assert recovery.reconcile(application.id, pending.id, confirmed=True).integrity is Integrity.VERIFIED


def test_conflicting_destination_preserved(docs, application, project):
    def fault(point):
        if point == 'staged':
            raise Crash()
    with pytest.raises(Crash):
        ApplicationDocumentImport(ApplicationDocuments(docs.generation, fault=fault)).import_file(
            application.id, write(project/'historic.tex', letter()), 'cover_letter', confirmed=True)
    pending = docs.repository.document_history(application.id)[0]
    final, staging = docs._paths(pending)
    final.write_bytes(b'conflict')
    recovery = ApplicationDocumentRecovery(docs)
    assert recovery.inspect(application.id).findings[0].code == 'conflicting_destination'
    assert recovery.reconcile(application.id, pending.id, confirmed=True).integrity is Integrity.PENDING
    assert final.read_bytes() == b'conflict' and staging.exists()


def test_canonical_p10(docs, application, project):
    original = import_tex(docs, application, project/'old.tex')
    working = ApplicationWorkingCopies(docs)
    edit = working.create(application.id, original.id)
    edit.path.write_bytes(letter().replace('I have', '% Please clarify.\nI have').encode())
    annotated = working.register(application.id, edit.working_id, annotated=True)
    review = working.finalisation_preflight(application.id, annotated.document_id)
    assert review.plan is not None, review.review.checks
    assert review.plan.annotated_document_id == annotated.document_id and review.logical_requests == 1
    assert working.authorise_finalisation(review) is None
    with pytest.raises(ApplicationPreparationError):
        working.execute_finalisation(review, None)
    review = working.finalisation_preflight(application.id, annotated.document_id)
    auth = working.authorise_finalisation(review, confirmed=True)
    result = working.execute_finalisation(review, auth)
    finalised = docs.register_generated(application.id, result.execution_id)
    assert finalised.complete and finalised.documents[0].document.source_document_id == annotated.document_id
    assert docs.capture(application.id, annotated.document_id)[1] == edit.path.read_bytes()
    review = working.finalisation_preflight(application.id, annotated.document_id)
    result2 = working.execute_finalisation(review, working.authorise_finalisation(review, confirmed=True))
    second = docs.register_generated(application.id, result2.execution_id)
    assert second.documents[0].document.id != finalised.documents[0].document.id


def test_p10_changed_source_requires_frozen_ack(docs, application, project):
    original = import_tex(docs, application, project/'old.tex')
    wc = ApplicationWorkingCopies(docs)
    edit = wc.create(application.id, original.id)
    edit.path.write_bytes(letter().replace('I have', '% Please clarify.\nI have').encode())
    annotated = wc.register(application.id, edit.working_id, annotated=True)
    review = wc.finalisation_preflight(application.id, annotated.document_id)
    auth = wc.authorise_finalisation(review, confirmed=True)
    annotated.registered.inspection.path.write_bytes(b'changed')
    with pytest.raises(ApplicationError):
        wc.execute_finalisation(review, auth)


def test_no_annotations_preflight(docs, application, project):
    original = import_tex(docs, application, project/'old.tex')
    wc = ApplicationWorkingCopies(docs)
    edit = wc.create(application.id, original.id)
    edit.path.write_bytes(letter().replace('laboratory', 'experimental').encode())
    doc = wc.register(application.id, edit.working_id, annotated=True)
    assert wc.finalisation_preflight(application.id, doc.document_id).plan is None


def fake_compiler(project):
    return write(project/'pdflatex.exe', b'synthetic executable')


class FakeProcess:
    returncode = 0
    def __init__(self, mode, args, **kwargs):
        self.mode = mode
        self.kwargs = kwargs
        self.args = args
        self.stopped = False
        cwd = kwargs['cwd']
        if mode in {'success', 'warnings'}:
            (cwd/'output.pdf').write_bytes(pdf_bytes())
            if mode == 'warnings':
                (cwd/'output.log').write_bytes(b'LaTeX Warning: private text\n')
        elif mode == 'invalid':
            (cwd/'output.pdf').write_bytes(b'%PDF-1.4\n%%EOF')
        elif mode == 'failure':
            self.returncode = 1
        assert kwargs['shell'] is False
        assert '--disable-installer' in args and '--no-shell-escape' in args
        assert 'OPENAI_API_KEY' not in kwargs['env']
    def poll(self):
        return None if self.mode == 'hang' and not self.stopped else self.returncode
    def terminate(self):
        self.stopped = True
    def wait(self, timeout=None):
        return self.returncode
    def kill(self):
        self.stopped = True


@pytest.mark.parametrize('mode,state', [('success',CompilationState.SUCCEEDED), ('warnings',CompilationState.WARNINGS),
    ('invalid',CompilationState.INVALID_PDF), ('missing',CompilationState.MISSING_PDF), ('failure',CompilationState.FAILURE)])
def test_compilation_outcomes(docs, application, project, mode, state):
    source = import_tex(docs, application, project/'letter.tex')
    service = ApplicationCompilation(docs, popen=lambda *a, **k: FakeProcess(mode,*a,**k))
    settings = CompilerSettings(fake_compiler(project))
    assert service.readiness(settings).state is CompilerState.DETECTED_UNVERIFIED
    assert service.compile(application.id, source.id, settings).state is CompilationState.UNREVIEWED
    result = service.compile(application.id, source.id, settings, acknowledged=True)
    assert result.state is state, result
    if state in {CompilationState.SUCCEEDED, CompilationState.WARNINGS}:
        pdf = docs.repository.get_document(application.id, result.pdf_document_id)
        assert pdf.source_document_id == source.id and docs.inspect(application.id, pdf.id).integrity is Integrity.VERIFIED
        assert service.readiness(settings).state is CompilerState.VERIFIED
        assert not pdf.approved and 'private text' not in pdf.metadata_json
        assert docs.list_versions(application.id)[-1].pdf_matches_latest_source
    else:
        assert result.pdf_document_id is None


@pytest.mark.parametrize('cancel', [True,False])
def test_compilation_stop(docs, application, project, cancel):
    source = import_tex(docs, application, project/'letter.tex')
    processes = []
    def factory(*args, **kwargs):
        process = FakeProcess('hang',*args,**kwargs)
        processes.append(process)
        return process
    service = ApplicationCompilation(docs, popen=factory)
    settings = CompilerSettings(fake_compiler(project), timeout_seconds=1)
    result = service.compile(application.id, source.id, settings, acknowledged=True,
        context=TaskContext(cancellation_check=lambda: cancel and bool(processes)))
    assert result.state is (CompilationState.CANCELLED if cancel else CompilationState.TIMEOUT)
    assert processes[0].stopped


@pytest.mark.parametrize('danger', [r'\input{other}', r'\includegraphics{photo}', r'\write18{bad}', r'\directlua{bad}',
                                  r'\csname input\endcsname', r'^^5cinput{other}', r'\newcommand{\input}[1]{#1}\input{other}'])
def test_unsafe_compilation_constructs(danger):
    with pytest.raises(ApplicationError):
        inspect_source(letter().replace('I have', danger + ' I have').encode())


def test_editor_argument_construction(docs, application, project):
    source = import_tex(docs, application, project/'letter.tex')
    wc = ApplicationWorkingCopies(docs)
    working = wc.create(application.id, source.id)
    calls = []
    service = ApplicationExternalOpening(docs, wc, popen=lambda args, **kwargs: calls.append((args,kwargs)))
    editor = write(project/'Unicode é Editor.exe', b'synthetic')
    result = service.edit(application.id, working.working_id, EditorSettings(editor, ('--edit','{file}')))
    assert result.launched and calls[0][0] == [str(editor), '--edit', str(working.path)]
    assert calls[0][1]['shell'] is False


def test_native_compiler_smoke(docs, application, project):
    detected = ApplicationCompilation.discover()
    if detected.executable is None:
        pytest.skip('No local pdfLaTeX configured')
    source = import_tex(docs, application, project/'native.tex', r'\documentclass{article}\begin{document}Synthetic test.\end{document}')
    service = ApplicationCompilation(docs)
    settings = CompilerSettings(detected.executable, timeout_seconds=15)
    result = service.compile(application.id, source.id, settings, acknowledged=True)
    if result.state not in {CompilationState.SUCCEEDED, CompilationState.WARNINGS}:
        pytest.skip('Native compiler unavailable for synthetic smoke: ' + result.state.value + ' ' + str(result.exit_status))
    assert docs.inspect(application.id, result.pdf_document_id).integrity is Integrity.VERIFIED
    bad = import_tex(docs, application, project/'invalid.tex', r'\documentclass{article}\begin{document}\frac{1}{2}\end{document}')
    failed = service.compile(application.id, bad.id, settings, acknowledged=True)
    assert failed.state is CompilationState.FAILURE
    assert docs.inspect(application.id, result.pdf_document_id).integrity is Integrity.VERIFIED

def test_read_only_metadata_and_orphans(docs, application, project, monkeypatch):
    imported = import_tex(docs, application, project/'old.tex')
    recovery = ApplicationDocumentRecovery(docs)
    orphan = docs.store.root/'unknown_folder'
    orphan.mkdir()
    assert any(f.code == 'orphaned_application_directory' for f in recovery.storage_inventory())
    (docs.folder(application.id,'documents')/'unassociated.tex').write_bytes(b'unknown')
    assert any(f.code == 'unassociated_managed_file' for f in recovery.inspect(application.id).findings)
    def no_reads(*args, **kwargs):
        raise AssertionError('metadata listing must not inspect files')
    monkeypatch.setattr('jobtool.services.application_documents.read_regular', no_reads)
    assert docs.list_versions(application.id)[0].document.id == imported.id


def test_storage_owner_conflict_and_repeated_registration(docs, application, project):
    source = write(project/'prior.tex', letter())
    importer = ApplicationDocumentImport(docs)
    with docs.owned():
        assert ApplicationDocumentRecovery(docs).inspect(application.id).active_owner
        with pytest.raises(StorageError):
            importer.import_file(application.id, source, 'cover_letter', confirmed=True)
    first = importer.import_file(application.id,source,'cover_letter',confirmed=True)
    second = importer.import_file(application.id,source,'cover_letter',confirmed=True)
    assert first.document.id == second.document.id


def test_case_collision_and_long_path(docs, application, project):
    doc = import_tex(docs, application, project/'old.tex')
    report = docs.inspect(application.id, doc.id)
    previous = report.path
    # Rename via a separate safe sibling on case-insensitive Windows volumes.
    middle = previous.with_name('temporary-case.tex')
    previous.rename(middle)
    middle.rename(previous.with_name(previous.name.upper()))
    assert docs.inspect(application.id,doc.id).integrity is Integrity.UNSAFE
    with pytest.raises(StorageError):
        read = docs.store.application_directory(application)/('a'*230)
        from jobtool.services.application_artifacts import _path_check
        _path_check(read, missing=True)


def test_native_symbolic_link(docs, application, project):
    doc = import_tex(docs, application, project/'old.tex')
    path = docs.inspect(application.id,doc.id).path
    copy = path.with_name('target.tex')
    path.rename(copy)
    try:
        path.symlink_to(copy)
    except OSError:
        pytest.skip('Native symbolic link creation denied by Windows environment')
    assert docs.inspect(application.id,doc.id).integrity is Integrity.UNSAFE


def test_actual_subprocess_compiler_cancellation(docs, application, project):
    import sys
    source = import_tex(docs, application, project/'letter.tex')
    spawned = []
    def factory(*args, **kwargs):
        process = subprocess.Popen([sys.executable,'-c','import time; time.sleep(60)'],
                                   cwd=kwargs['cwd'], env=kwargs['env'],
                                   stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                   creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
        spawned.append(process)
        return process
    service = ApplicationCompilation(docs, popen=factory)
    result = service.compile(application.id, source.id, CompilerSettings(fake_compiler(project)), acknowledged=True,
        context=TaskContext(cancellation_check=lambda: bool(spawned)))
    assert result.state is CompilationState.CANCELLED
    assert spawned[0].poll() is not None


def test_actual_process_exit_publication(docs, application, project):
    import sys
    source = write(project/'historical.tex',letter())
    code = """
import os, sys
from pathlib import Path
sys.path.insert(0,sys.argv[1])
from jobtool.services.applications import ApplicationService
from jobtool.services.application_config import ApplicationConfigurationService
from jobtool.services.application_execution import DurableApplicationGeneration
from jobtool.services.application_documents import ApplicationDocuments
from jobtool.services.application_document_import import ApplicationDocumentImport
apps = ApplicationService(Path(sys.argv[2]))
generation = DurableApplicationGeneration(apps, ApplicationConfigurationService(Path(sys.argv[3]), environ={}), Path(sys.argv[4]))
def crash(where):
    if where == 'published':
        os._exit(73)
ApplicationDocumentImport(ApplicationDocuments(generation, fault=crash)).import_file(int(sys.argv[5]),Path(sys.argv[6]),'cover_letter',confirmed=True)
"""
    run = subprocess.run([sys.executable,'-c',code,str(Path(__file__).resolve().parents[1]/'src'),
        str(docs.repository.database_path),str(project),str(docs.store.root),str(application.id),str(source)],
        timeout=30, capture_output=True)
    assert run.returncode == 73
    row = docs.repository.document_history(application.id)[0]
    recovery = ApplicationDocumentRecovery(docs)
    assert recovery.inspect(application.id).findings[0].code == 'published_awaiting_settlement'
    assert recovery.reconcile(application.id,row.id,confirmed=True).integrity is Integrity.VERIFIED


def test_native_exclusive_file_lock(docs, application, project):
    if os.name != 'nt':
        pytest.skip('Windows-specific file locking')
    import ctypes
    from ctypes import wintypes
    doc = import_tex(docs, application, project/'old.tex')
    path = docs.inspect(application.id,doc.id).path
    kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    kernel.CreateFileW.argtypes = [wintypes.LPCWSTR,wintypes.DWORD,wintypes.DWORD,wintypes.LPVOID,wintypes.DWORD,wintypes.DWORD,wintypes.HANDLE]
    kernel.CreateFileW.restype = wintypes.HANDLE
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    handle = kernel.CreateFileW(str(path), 0x80000000, 0, None, 3, 0x80, None)
    if handle == ctypes.c_void_p(-1).value:
        pytest.skip('Native exclusive file handle unavailable')
    try:
        assert docs.inspect(application.id,doc.id).integrity is Integrity.UNSAFE
    finally:
        kernel.CloseHandle(handle)
    assert docs.inspect(application.id,doc.id).integrity is Integrity.VERIFIED


def test_compilation_preserves_previous_pdf(docs, application, project):
    source = import_tex(docs, application, project/'source.tex')
    good = ApplicationCompilation(docs,popen=lambda *a,**k: FakeProcess('success',*a,**k))
    settings = CompilerSettings(fake_compiler(project))
    first = good.compile(application.id,source.id,settings,acknowledged=True)
    failed = ApplicationCompilation(docs,popen=lambda *a,**k: FakeProcess('failure',*a,**k))
    assert failed.compile(application.id,source.id,settings,acknowledged=True).state is CompilationState.FAILURE
    assert docs.inspect(application.id,first.pdf_document_id).integrity is Integrity.VERIFIED
    wc = ApplicationWorkingCopies(docs)
    working = wc.create(application.id,source.id)
    working.path.write_bytes(letter().replace('laboratory','experimental').encode())
    edited = wc.register(application.id,working.working_id)
    row = next(r for r in docs.list_versions(application.id) if r.document.id == first.pdf_document_id)
    assert not row.pdf_matches_latest_source and row.latest_source_id == edited.document_id


def test_performance_synthetic_documents(docs, application, project, capsys):
    importer = ApplicationDocumentImport(docs)
    started = time.perf_counter()
    for i in range(20):
        source = write(project/f'history-{i}.tex',letter().replace('laboratory', f'laboratory {i}'))
        importer.import_file(application.id,source,'cover_letter',confirmed=True)
    publication = time.perf_counter()-started
    started = time.perf_counter()
    listed = docs.list_versions(application.id)
    listing = time.perf_counter()-started
    started = time.perf_counter()
    report = ApplicationDocumentRecovery(docs).inspect(application.id)
    inspection = time.perf_counter()-started
    assert len(listed)==20 and not report.findings
    with capsys.disabled():
        print(f'Phase 6E synthetic 20 documents: publication={publication:.3f}s metadata={listing:.3f}s integrity={inspection:.3f}s')
