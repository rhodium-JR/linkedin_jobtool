"""Synthetic native filesystem and durable application workflow tests."""
from dataclasses import replace
import json
from pathlib import Path
import tempfile
import time

import pytest

from jobtool.services.ai_application import GenerationState, StageAction
from jobtool.services.ai_provider import AIProviderError, ProviderErrorKind
from jobtool.services.application_artifacts import ApplicationArtifactStore, StorageError, snapshot_bytes, restore_snapshot, digest
from jobtool.services.application_execution import DurableApplicationGeneration
from jobtool.services.application_generation import StageAccounting, StageStatus, RunStatus
from jobtool.services.application_config import ApplicationOperation
from jobtool.services.applications import ApplicationService
from jobtool.services.contracts import TaskContext
from test_application_preparation import project, application, svc, options, material_options, write
from test_ai_application import Provider, letter


@pytest.fixture
def durable(project, application, tmp_path):
    provider = Provider()
    apps = ApplicationService(tmp_path / 'canonical.sqlite3')
    with tempfile.TemporaryDirectory(prefix='a6d2-', dir=Path.home() / 'AppData/Local/Temp' if (Path.home() / 'AppData/Local/Temp').is_dir() else None) as name:
        root = Path(name) / 'Applications'
        service = DurableApplicationGeneration(apps, svc(project, {'OPENAI_API_KEY': 'synthetic-key-for-tests'}), root,
            provider_factory=lambda: provider, sleeper=lambda _: None)
        yield service, provider, root


def execute(service, plan, **kwargs):
    assert plan is not None
    return service.execute(plan, service.authorise(plan, confirmed=True), **kwargs)


def start(service, application, operation=ApplicationOperation.FULL, **kwargs):
    review = service.preflight(application.id, options(operation=operation, **kwargs))
    assert review.plan is not None, review.checks
    return execute(service, review.plan)


@pytest.mark.parametrize('operation,paid,total', [(ApplicationOperation.FULL,7,9), (ApplicationOperation.QUICK,5,7)])
def test_full_and_quick_durable(durable, application, operation, paid, total):
    service, provider, root = durable
    review = service.preflight(application.id, options(operation=operation))
    assert review.plan and not root.exists() and not service.repository.run_history(application.id)
    assert service.authorise(review.plan) is None
    def before_request(prepared):
        run = service.repository.run_history(application.id)[-1]
        assert run.status is RunStatus.RUNNING
        files = service.store.run_files(application, run.id)
        assert files.restore(run).provenance_manifest == review.plan.snapshot.provenance_manifest
        row = service.repository.stage_history(run.id)[-1]
        assert row.status is StageStatus.RUNNING and row.stage == prepared.stage
        accounting = StageAccounting.decode(row.accounting_json)
        assert accounting.request_checkpoints[-1].phase == 'start'
        assert accounting.request_checkpoints[-1].request_hash == prepared.input_hash
    provider.hook = before_request
    result = execute(service, review.plan)
    assert result.state is GenerationState.SUCCEEDED, result.issues
    assert result.durable and result.provider_invocations == paid
    run = service.repository.get_run(result.execution_id)
    assert run.status is RunStatus.SUCCEEDED
    stages = service.repository.stage_history(run.id)
    assert len(stages) == total and all(s.status is StageStatus.SUCCEEDED for s in stages)
    assert sum(StageAccounting.decode(s.accounting_json).persisted_artifacts for s in stages) == paid
    report = service.recovery.inspect_run(run.id)
    assert report.snapshot_available and report.recoverable_artifacts == total and not report.findings
    assert report.usage.total_tokens.total == 15*paid
    assert not service.applications.get(application.id).submitted
    assert 'Evidence-supported' not in run.plan_json
    assert 'synthetic-key-for-tests' not in (service.store.run_files(application, run.id).file('inputs.json')).read_text(encoding='utf-8')


@pytest.mark.parametrize('style,feedback,count', [(True,False,8),(False,True,8),(True,True,9)])
def test_optional_paid(durable, project, application, style, feedback, count):
    service, provider, _ = durable
    paths = (write(project/'past_letter.tex', 'Synthetic prior writing style.'),) if style else ()
    if feedback:
        write(project/'My_Profile/Feedback_Notes.txt', 'Be concise.')
    result = start(service, application, materials=material_options(style_letters=paths))
    assert result.state is GenerationState.SUCCEEDED and result.provider_invocations == count


def test_p10(durable, project, application):
    service, provider, _ = durable
    annotated = write(project/'annotated.tex', letter()+'% comment\n')
    plan = service.preflight(application.id, options(operation=ApplicationOperation.FINALISE,
        materials=material_options(annotated_letter=annotated, guidance_text='Clarify statement.'))).plan
    before = annotated.read_bytes()
    result = execute(service, plan)
    assert result.state is GenerationState.SUCCEEDED and result.provider_invocations == 1
    assert annotated.read_bytes() == before


@pytest.mark.parametrize('failed,expected', [('P01',7),('P04',4),('P07',3),('P08',2),('P09',1)])
def test_resume_preserves_original_artifact_lineage(durable, application, failed, expected):
    service, provider, _ = durable
    def fail(prepared):
        if prepared.stage == failed:
            raise AIProviderError(ProviderErrorKind.REFUSAL, response_received=True)
    provider.hook = fail
    first = start(service, application)
    assert first.state in {GenerationState.FAILED, GenerationState.PARTIAL}
    provider.hook = None
    review = service.resume_preflight(application.id, first.execution_id)
    assert review.plan is not None, review.issues
    assert review.logical_requests == expected and review.maximum_attempts == expected*3
    result = execute(service, review.plan)
    assert result.state is GenerationState.SUCCEEDED, result.issues
    assert result.provider_invocations == expected
    assert service.repository.get_run(result.execution_id).parent_run_id == first.execution_id
    reused = [s for s in service.repository.stage_history(result.execution_id) if s.status is StageStatus.REUSED]
    assert len(reused) == len(review.plan.reuse)
    assert all(StageAccounting.decode(s.accounting_json) == StageAccounting() for s in reused)
    assert all(a.execution_id == first.execution_id for a in result.artifacts if a.stage in {s.stage for s in reused})


def test_zero_paid_and_current_selective_invalidation(durable, project, application):
    service, provider, _ = durable
    first = start(service, application)
    assert first.state is GenerationState.SUCCEEDED
    review = service.resume_preflight(application.id, first.execution_id)
    assert review.plan and review.logical_requests == 0
    before = len(provider.calls)
    service.configuration.provider._environ = {}
    original_factory = service.engine.provider_factory
    service.engine.provider_factory = lambda: pytest.fail('Zero-request reuse must not construct a provider')
    result = execute(service, review.plan)
    assert result.state is GenerationState.SUCCEEDED and len(provider.calls) == before
    assert result.usage.total_tokens.total is None
    usage, uncertain = service.linked_usage(result.execution_id)
    assert usage.total_tokens.total == 105 and not uncertain
    service.engine.provider_factory = original_factory
    service.configuration.provider._environ = {'OPENAI_API_KEY':'synthetic-key-for-tests'}
    prompt = project/'examples/application_pipeline/P09_Cover_Letter_Revision.txt'
    prompt.write_text(prompt.read_text(encoding='utf-8')+'\nUse concise wording.', encoding='utf-8')
    review = service.resume_preflight(application.id, result.execution_id, current_options=options())
    assert review.plan and review.logical_requests == 1
    assert [row.stage for row in review.decisions if row.action is StageAction.PAID] == ['P09']
    next_result = execute(service, review.plan)
    assert next_result.state is GenerationState.SUCCEEDED and next_result.provider_invocations == 1


def test_corruption_after_confirmation_does_not_expand_paid_scope(durable, application):
    service, provider, _ = durable
    first = start(service, application)
    assert first.state is GenerationState.SUCCEEDED
    review = service.resume_preflight(application.id, first.execution_id)
    assert review.plan and review.logical_requests == 0
    files = service.store.run_files(application, first.execution_id)
    files.file('P04.tex').write_text('external change', encoding='utf-8')
    before = len(provider.calls)
    result = execute(service, review.plan)
    assert result.state is GenerationState.FAILED and len(provider.calls) == before
    assert 'artifact_missing_corrupt_or_unsupported' in {x.code for x in service.recovery.inspect_run(first.execution_id).findings}
    review = service.resume_preflight(application.id, first.execution_id)
    assert review.plan and review.logical_requests == 4
    assert files.file('P04.tex').read_text(encoding='utf-8') == 'external change'


def test_cancel_inflight_persists_response(durable, application):
    service, provider, _ = durable
    stop = False
    def hook(prepared):
        nonlocal stop
        if prepared.stage == 'P04':
            stop = True
    provider.hook = hook
    plan = service.preflight(application.id).plan
    result = execute(service, plan, context=TaskContext(cancellation_check=lambda: stop))
    assert result.state is GenerationState.CANCELLED
    assert service.repository.get_run(result.execution_id).status is RunStatus.CANCELLED
    assert service.recovery.inspect_run(result.execution_id).recoverable_artifacts == 6
    assert [p.stage for p in provider.calls] == ['P01','P02','P03','P04']


class SimulatedInterruption(BaseException):
    pass


@pytest.mark.parametrize('boundary,expected_recoverable,uncertain', [
    ('after_run',0,False), ('after_snapshot',0,False), ('after_stage',0,False),
    ('after_request_checkpoint',0,True), ('after_provider_return',0,True),
    ('after_usage_settlement',0,False), ('after_validation',0,False),
    ('after_artifact_staging',0,False), ('after_publication_intent',1,False),
    ('after_artifact_publication',1,False), ('before_stage_settlement',1,False),
    ('after_stage_settlement',1,False), ('before_run_settlement',9,False)])
def test_interruption_reconciliation(durable, application, boundary, expected_recoverable, uncertain):
    service, provider, root = durable
    def fault(point):
        if point == boundary:
            raise SimulatedInterruption()
    from jobtool.services.application_checkpoints import DurableCheckpoints
    service.engine._checkpoint_factory = lambda: DurableCheckpoints(service.repository, service.applications, service.store, fault=fault)
    with pytest.raises(SimulatedInterruption):
        execute(service, service.preflight(application.id).plan)
    run = service.repository.run_history(application.id)[0]
    report = service.recovery.inspect_run(run.id)
    assert report.uncertain_expenditure == uncertain
    before = len(provider.calls)
    reconciled = service.recovery.reconcile(run.id, confirmed=True)
    assert reconciled.status is RunStatus.INTERRUPTED
    assert reconciled.recoverable_artifacts == expected_recoverable
    repeated = service.recovery.reconcile(run.id, confirmed=True)
    assert repeated == reconciled
    assert len(provider.calls) == before


def test_storage_exclusive_and_safe_names(durable, application):
    service, _, root = durable
    first = start(service, application)
    files = service.store.run_files(application, first.execution_id)
    assert files.restore(service.repository.get_run(first.execution_id))
    for name in ('../escape','C:\\escape','NUL','COM1.txt','P01.json:stream','P01.json.','P01.JSON'):
        with pytest.raises(StorageError):
            files.file(name)
    from jobtool.services.application_artifacts import _exclusive_write
    before = files.file('P01.json').read_bytes()
    with pytest.raises(StorageError):
        _exclusive_write(files.file('P01.json'), b'changed')
    assert files.file('P01.json').read_bytes() == before


def test_snapshot_validation(durable, application):
    service, _, _ = durable
    plan = service.preflight(application.id).plan
    data = snapshot_bytes(plan.snapshot)
    restored = restore_snapshot(data, digest(data), plan.snapshot.provenance_manifest)
    assert snapshot_bytes(restored) == data
    with pytest.raises(StorageError):
        restore_snapshot(data+b' ', digest(data), plan.snapshot.provenance_manifest)
    payload = json.loads(data)
    payload['version'] = 999
    altered = json.dumps(payload).encode('utf-8')
    with pytest.raises(StorageError):
        restore_snapshot(altered, digest(altered), plan.snapshot.provenance_manifest)




def test_active_execution_cannot_be_reconciled(durable, application):
    service, provider, _ = durable
    def hook(prepared):
        run = service.repository.run_history(application.id)[0]
        inspection = service.recovery.inspect_run(run.id)
        assert inspection.active_owner
        assert service.recovery.reconcile(run.id, confirmed=True).active_owner
        assert service.repository.get_run(run.id).status is RunStatus.RUNNING
    provider.hook = hook
    result = start(service, application)
    assert result.state is GenerationState.SUCCEEDED


def test_pre_execution_cancellation_creates_no_run(durable, application):
    service, provider, root = durable
    review = service.preflight(application.id)
    result = execute(service, review.plan, context=TaskContext(cancellation_check=lambda: True))
    assert result.state is GenerationState.CANCELLED
    assert not service.repository.run_history(application.id) and not root.exists() and not provider.calls


def test_storage_conflict_and_orphan(durable, application):
    service, _, root = durable
    planned = service.store.application_directory(application)
    planned.mkdir(parents=True)
    write(planned/'unmanaged.txt', 'Historical files must be preserved.')
    assert service.preflight(application.id).plan is None
    assert (planned/'unmanaged.txt').is_file()
    reports, findings = service.recovery.inspect_application(application.id)
    assert 'application_storage_identity_conflict' in {x.code for x in findings}


def test_native_windows_junction_rejected(durable):
    import os, subprocess
    if os.name != 'nt':
        pytest.skip('Native Windows junction test')
    service, _, root = durable
    root.mkdir()
    outside = root.parent/'outside'
    outside.mkdir()
    junction = root/'junction'
    # Both locations are within the synthetic fixture; never touch actual application storage.
    result = subprocess.run(['cmd.exe','/d','/c','mklink','/J',str(junction),str(outside)],
        capture_output=True, text=True, timeout=10)
    if result.returncode and 'access is denied' in result.stderr.lower():
        pytest.skip('Windows sandbox denies junction creation; native junction behaviour unverified')
    assert result.returncode == 0, 'Native junction creation failed'
    with pytest.raises(StorageError):
        ApplicationArtifactStore(junction)
    assert outside.is_dir() and not list(outside.iterdir())


def test_reparse_attribute_rejection(durable, monkeypatch):
    from types import SimpleNamespace
    service, _, root = durable
    root.mkdir()
    target = root/'synthetic-reparse-directory'
    target.mkdir()
    orig = Path.lstat
    def lstat(path, *args, **kwargs):
        value = orig(path, *args, **kwargs)
        if path == target:
            return SimpleNamespace(st_mode=value.st_mode, st_file_attributes=0x400)
        return value
    monkeypatch.setattr(Path, 'lstat', lstat)
    with pytest.raises(StorageError):
        ApplicationArtifactStore(target)


def test_long_root_rejected(durable):
    service, _, root = durable
    with pytest.raises(StorageError):
        ApplicationArtifactStore(root / ('x'*200))


@pytest.mark.parametrize('point,expected_artifacts,uncertain', [('after_request_checkpoint',0,True),
    ('during_provider',0,True), ('after_artifact_publication',1,False)])
def test_genuine_process_interruption(durable, project, application, tmp_path, point, expected_artifacts, uncertain):
    import os, subprocess, sys
    service, _, root = durable
    script = r'''
import os, sys
from pathlib import Path
from jobtool.services.application_execution import DurableApplicationGeneration
from jobtool.services.applications import ApplicationService
from test_application_preparation import svc
from test_ai_application import Provider
app = ApplicationService(Path(sys.argv[1]))
config = svc(Path(sys.argv[2]), {"OPENAI_API_KEY":"synthetic-subprocess-key"})
def interrupt(boundary):
    if boundary == sys.argv[5]:
        os._exit(73)
def provider_factory():
    provider = Provider()
    if sys.argv[5] == 'during_provider':
        provider.hook = lambda _: os._exit(73)
    return provider
service = DurableApplicationGeneration(app, config, Path(sys.argv[3]), provider_factory=provider_factory, fault=interrupt)
plan = service.preflight(int(sys.argv[4])).plan
service.execute(plan, service.authorise(plan, confirmed=True))
'''
    repo_root = Path(__file__).resolve().parents[1]
    environ = {**os.environ, 'PYTHONPATH': os.pathsep.join((str(repo_root/'src'),str(repo_root/'tests')))}
    completed = subprocess.run([sys.executable,'-c',script,str(tmp_path/'canonical.sqlite3'),str(project),str(root),
        str(application.id),point], env=environ, capture_output=True, timeout=30)
    assert completed.returncode == 73, completed.stderr.decode('utf-8',errors='replace')
    run = service.repository.run_history(application.id)[0]
    report = service.recovery.inspect_run(run.id)
    assert not report.active_owner and report.uncertain_expenditure == uncertain
    reconciled = service.recovery.reconcile(run.id, confirmed=True)
    assert reconciled.recoverable_artifacts == expected_artifacts and reconciled.uncertain_expenditure == uncertain
    review = service.resume_preflight(application.id, run.id)
    assert review.plan and review.logical_requests == 7-expected_artifacts
    assert review.plan.previous_expenditure_uncertain == uncertain


def test_selective_invalidation_matrix(durable, project, application):
    from jobtool.services.application_prompts import PROMPT_CONTRACTS, FULL_STAGES
    from jobtool.services.ai_screening_config import AIRequestSettings
    service, provider, _ = durable
    style = write(project/'prior_letter.tex', 'Synthetic prior style.')
    feedback = write(project/'My_Profile/Feedback_Notes.txt', 'Use direct language.')
    material = material_options(style_letters=(style,))
    opt = options(materials=material)
    first = start(service, application, materials=material)
    assert first.state is GenerationState.SUCCEEDED and first.provider_invocations == 9
    def descendants(direct):
        affected = set(direct)
        for stage in FULL_STAGES:
            if set(PROMPT_CONTRACTS[stage].upstream) & affected:
                affected.add(stage)
        return affected
    def verify(expected, current=opt):
        review = service.resume_preflight(application.id, first.execution_id, current_options=current)
        assert review.plan, review.issues
        assert {r.stage for r in review.decisions if r.action is StageAction.PAID} == descendants(expected)
        assert review.plan.maximum_attempts == review.logical_requests * current.settings.max_attempts
    for stage in FULL_STAGES:
        prompt = project/'examples/application_pipeline'/PROMPT_CONTRACTS[stage].filename
        before = prompt.read_bytes()
        prompt.write_bytes(before+b'\nSynthetic changed instruction.')
        verify({stage})
        prompt.write_bytes(before)
    for path, direct in ((project/'My_Profile/Master_CV.tex', {'P02','P04','P08'}),
                         (style, {'P05'}), (feedback, {'P06'}),
                         (project/'My_Profile/Cover_Letter_Template.tex', {'P07','P08','P09'})):
        before = path.read_bytes()
        path.write_bytes(before+b'\n% Synthetic additional context.')
        verify(direct)
        path.write_bytes(before)
    extra = write(project/'supplement.txt', 'Synthetic additional evidence.')
    verify({'P02'}, options(materials=replace(material,supplementary_files=(extra,))))
    verify({'P03','P04','P07','P09'}, options(materials=replace(material,guidance_text='Use concise wording.')))
    verify(set(), options(materials=material,settings=AIRequestSettings(max_attempts=1)))
    verify(set())
    review = service.resume_preflight(application.id, first.execution_id, current_options=opt, force_fresh=True)
    assert review.plan and review.logical_requests == 9 and not review.plan.reuse
    assert len(provider.calls) == 9


def test_reuse_inventory_and_no_duplicate_history_accounting(durable, application):
    service, _, _ = durable
    first = start(service, application)
    result = execute(service, service.resume_preflight(application.id, first.execution_id).plan)
    refs = service.artifact_inventory(result.execution_id)
    assert len(refs) == 9
    assert all(r.origin_run_id == first.execution_id and r.file_path.is_file() for r in refs)
    assert next(r for r in refs if r.stage == 'P08').output_category == 'json_object'
    count, stages, usage, uncertain = service.history_usage(application.id)
    assert (count, stages, usage.total_tokens.total, uncertain) == (2,18,105,False)


def test_persistence_fault_stops_paid_work_and_keeps_received_usage(durable, application):
    service, provider, _ = durable
    from jobtool.services.application_checkpoints import DurableCheckpoints
    def fail(boundary):
        if boundary == 'before_usage_settlement':
            raise OSError('synthetic write failure')
    service.engine._checkpoint_factory = lambda: DurableCheckpoints(service.repository, service.applications, service.store, fault=fail)
    result = start(service, application)
    assert result.state is GenerationState.FAILED and len(provider.calls) == 1
    run = service.repository.get_run(result.execution_id)
    accounting = StageAccounting.decode(service.repository.stage_history(run.id)[0].accounting_json)
    assert accounting.request_usage[0].tokens.total_tokens == 15
    assert not accounting.expenditure_uncertain


def test_original_snapshot_changed_after_review(durable, application):
    service, provider, _ = durable
    first = start(service, application)
    plan = service.resume_preflight(application.id, first.execution_id).plan
    files = service.store.run_files(application, first.execution_id)
    files.file('inputs.json').write_bytes(b'changed')
    before = len(provider.calls)
    result = execute(service, plan)
    assert result.state is GenerationState.FAILED and len(provider.calls) == before
    blocked = service.resume_preflight(application.id, first.execution_id)
    assert blocked.plan is None and not blocked.snapshot_available


def test_different_root_cannot_reconcile_historical_run(durable, application, monkeypatch):
    service, provider, root = durable
    from jobtool.services.application_checkpoints import DurableCheckpoints
    def fault(point):
        if point == 'after_request_checkpoint':
            raise SimulatedInterruption()
    service.engine._checkpoint_factory = lambda: DurableCheckpoints(service.repository, service.applications, service.store, fault=fault)
    with pytest.raises(SimulatedInterruption):
        start(service, application)
    run = service.repository.run_history(application.id)[0]
    another = DurableApplicationGeneration(service.applications, service.configuration, root.parent/'DifferentRoot',
        provider_factory=lambda: provider)
    report = another.recovery.reconcile(run.id, confirmed=True)
    assert 'managed_storage_identity_or_root_mismatch' in {x.code for x in report.findings}
    assert service.repository.get_run(run.id).status is RunStatus.RUNNING
    assert service.recovery.reconcile(run.id, confirmed=True).status is RunStatus.INTERRUPTED


def test_invalidated_reuse_during_execution(durable, application):
    from jobtool.services.ai_application import StageState
    service, provider, _ = durable
    first = start(service, application)
    review = service.resume_preflight(application.id, first.execution_id)
    before = len(provider.calls)
    files = service.store.run_files(application, first.execution_id)
    def progress(event):
        if event.stage == 'P01' and event.state is StageState.REUSED:
            files.file('P02.json').write_bytes(b'changed after preflight')
    result = execute(service, review.plan, progress_callback=progress)
    assert result.state is GenerationState.PARTIAL and len(provider.calls) == before
    assert len(service.repository.stage_history(result.execution_id)) == 1
    assert service.repository.get_run(result.execution_id).status is RunStatus.PARTIAL


def test_configuration_and_contract_invalidation(durable, application, monkeypatch):
    import jobtool.services.ai_application as engine_module
    service, _, _ = durable
    first = start(service, application)
    review = service.resume_preflight(application.id, first.execution_id, current_options=options(model='synthetic-other-model'))
    assert review.plan and review.logical_requests == 7
    assert {r.stage for r in review.decisions if r.action is StageAction.REUSED} == {'P05','P06'}
    original_hash = engine_module.response_contract_hash
    with monkeypatch.context() as m:
        m.setattr(engine_module, 'response_contract_hash', lambda stage: 'a'*64 if stage == 'P09' else original_hash(stage))
        review = service.resume_preflight(application.id, first.execution_id, current_options=options())
        assert review.plan and review.logical_requests == 1
    with monkeypatch.context() as m:
        m.setattr(engine_module, 'FALLBACK_VERSION', 2)
        review = service.resume_preflight(application.id, first.execution_id, current_options=options())
        assert review.plan and review.logical_requests == 5
        assert {r.stage for r in review.decisions if r.action is StageAction.REUSED} == {'P01','P02'}


def test_provider_retry_and_credential_failure_durable(durable, application):
    service, provider, _ = durable
    def fail_first(prepared):
        if len(provider.calls) == 1:
            raise AIProviderError(ProviderErrorKind.TIMEOUT, request_sent=True, response_received=False)
    provider.hook = fail_first
    result = start(service, application)
    assert result.state is GenerationState.SUCCEEDED and result.provider_invocations == 8
    stage = service.repository.stage_history(result.execution_id)[0]
    accounting = StageAccounting.decode(stage.accounting_json)
    assert len(accounting.request_checkpoints) == 4 and accounting.retries == 1
    assert accounting.request_usage[0].tokens.total_tokens is None and accounting.expenditure_uncertain
    def no_key(prepared):
        raise AIProviderError(ProviderErrorKind.AUTHENTICATION, request_sent=False)
    provider.hook = no_key
    failed = start(service, application)
    assert failed.state is GenerationState.FAILED and failed.provider_invocations == 1
    stage = service.repository.stage_history(failed.execution_id)[0]
    account = StageAccounting.decode(stage.accounting_json)
    assert account.potentially_sent_requests == 0 and not account.expenditure_uncertain and not account.request_usage


def test_application_guard_inflight_retains_valid_artifact(durable, application):
    service, provider, _ = durable
    provider.hook = lambda _: service.applications.set_archived(application.id, True)
    result = start(service, application)
    assert result.state is GenerationState.NOT_APPLICABLE and len(provider.calls) == 1
    run = service.repository.get_run(result.execution_id)
    assert run.status is RunStatus.PARTIAL and json.loads(run.summary_json)['data']['applicable'] is False
    assert service.recovery.inspect_run(run.id).recoverable_artifacts == 1


def test_unrelated_notes_do_not_invalidate_resume(durable, application):
    service, provider, _ = durable
    provider.hook = lambda _: service.applications.update_notes(application.id, 'Synthetic recruitment note')
    first = start(service, application)
    assert first.state is GenerationState.SUCCEEDED
    review = service.resume_preflight(application.id, first.execution_id, current_options=options())
    assert review.plan and review.logical_requests == 0


def test_snapshot_staging_failure_never_invokes_provider(durable, application, monkeypatch):
    import jobtool.services.application_artifacts as storage
    service, provider, _ = durable
    original = storage._exclusive_write
    def fail(path, data):
        if path.name == 'inputs.json.tmp':
            raise StorageError('Synthetic snapshot write failure')
        return original(path, data)
    monkeypatch.setattr(storage, '_exclusive_write', fail)
    result = start(service, application)
    assert result.state is GenerationState.FAILED and not provider.calls
    run = service.repository.get_run(result.execution_id)
    assert run.status is RunStatus.FAILED and not service.recovery.inspect_run(run.id).snapshot_available


def test_local_provider_construction_failure_has_durable_accounting(durable, application):
    service, provider, _ = durable
    def bad():
        raise RuntimeError('Synthetic provider construction failure')
    service.engine.provider_factory = bad
    result = start(service, application)
    assert result.state is GenerationState.FAILED and result.provider_invocations == 0
    row = service.repository.stage_history(result.execution_id)[0]
    assert StageAccounting.decode(row.accounting_json).local_failures == 1
    assert row.error_code == 'provider_construction_failed'


def test_recovery_after_older_db_view_preserves_orphan_directory(durable, application):
    service, _, root = durable
    first = start(service, application)
    files = service.store.run_files(application, first.execution_id)
    unrelated = files.directory.parent/'00000000-0000-0000-0000-000000000001'
    unrelated.mkdir()
    write(unrelated/'historical.txt', 'Synthetic orphaned run file')
    reports, findings = service.recovery.inspect_application(application.id)
    assert 'orphaned_run_directory' in {x.code for x in findings}
    assert (unrelated/'historical.txt').is_file()
    assert reports[0].recoverable_artifacts == 9
