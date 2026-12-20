"""Synthetic generation engine tests: no real profile, API, or production database."""
from dataclasses import replace
import json
from types import SimpleNamespace

import pytest

from jobtool.services.ai_application import (ApplicationGenerationEngine, GenerationState, StageState,
    StageAction, _dependencies)
from jobtool.services.ai_application_response import response_format, validate_response, fallback_content
from jobtool.services.ai_application_provider import OpenAIApplicationProvider
from jobtool.services.ai_provider import AIProviderResponse, AIProviderError, ProviderErrorKind
from jobtool.services.ai_response import AIResponseError
from jobtool.services.ai_screening_config import AIRequestSettings
from jobtool.services.ai_usage import TokenUsage
from jobtool.services.application_config import ApplicationOperation
from jobtool.services.application_generation import ApplicationGenerationService, GenerationMode, _metadata
from jobtool.services.application_materials import ApplicationPreparationError
from jobtool.services.applications import ApplicationService
from jobtool.services.contracts import TaskContext
from test_application_preparation import project, application, svc, options, material_options, write, LETTER, CV


def letter():
    return LETTER.replace('[Company and/or Team and Address]', 'Example Employer').replace('[job]', 'Researcher').replace('[Text goes here]', 'I have laboratory research experience.')


def seed(schema):
    kind = schema['type']
    if kind == 'object':
        return {key: seed(value) for key, value in schema['properties'].items()}
    if kind == 'array':
        return []
    if kind == 'boolean':
        return False
    if kind == 'integer':
        return 0
    if 'enum' in schema:
        return schema['enum'][0]
    return None if kind == ['string', 'null'] else 'Synthetic'


def output(stage, prepared):
    materials = json.loads(prepared.input_json)['materials']
    if stage == 'P04':
        return materials['prepared_cv'].replace('Evidence-supported work.', '% Evidence-supported work.\n\\AI{Evidence-supported experimental work.}')
    if stage in {'P07', 'P09', 'P10'}:
        return letter()
    value = seed(response_format(stage)['schema'])
    if stage == 'P02':
        value['metadata']['source_documents'] = [{'source_id': materials['master_cv']['source_id'],
            'source_type': 'master_cv', 'description': 'Primary CV'}]
    if stage == 'P05':
        ids = [row['source_id'] for row in materials['historical_style']]
        value['metadata'].update(letters_analysed=ids, number_of_letters_analysed=len(ids))
    if stage == 'P06':
        value['metadata']['source_material_available'] = True
    return json.dumps(value)


class Provider:
    def __init__(self):
        self.calls = []
        self.closed = False
        self.hook = None

    def request(self, config, prepared):
        self.calls.append(prepared)
        if self.hook:
            self.hook(prepared)
        return AIProviderResponse(output(prepared.stage, prepared), TokenUsage(input_tokens=10, output_tokens=5, total_tokens=15))

    def close(self):
        self.closed = True


@pytest.fixture
def harness(project, application, tmp_path):
    provider = Provider()
    applications = ApplicationService(tmp_path / 'canonical.sqlite3')
    config = svc(project, {'OPENAI_API_KEY': 'synthetic-key-for-tests'})
    engine = ApplicationGenerationEngine(applications, config, provider_factory=lambda: provider, sleeper=lambda _: None)
    return engine, provider, applications


def plan_for(engine, application, operation=ApplicationOperation.FULL, **kwargs):
    result = engine.preflight(application.id, options(operation=operation, **kwargs))
    assert result.plan is not None, result.checks
    return result.plan


def run(engine, plan, context=TaskContext()):
    return engine.execute(plan, engine.authorise(plan, confirmed=True), context=context)


@pytest.mark.parametrize('operation,paid', [(ApplicationOperation.FULL, ['P01','P02','P03','P04','P07','P08','P09']),
    (ApplicationOperation.QUICK, ['P01','P02','P03','P04','P07'])])
def test_sequences_and_canonical_metadata(harness, application, tmp_path, operation, paid):
    engine, provider, apps = harness
    plan = plan_for(engine, application, operation)
    before = (tmp_path / 'canonical.sqlite3').read_bytes()
    assert plan.logical_requests == len(paid)
    assert plan.maximum_attempts == len(paid) * plan.snapshot.configuration.settings.max_attempts
    assert not provider.calls
    assert engine.authorise(plan) is None
    with pytest.raises(ApplicationPreparationError):
        engine.execute(plan, None)
    result = run(engine, plan)
    assert result.state is GenerationState.SUCCEEDED, result.summary_manifest()
    assert [row.stage for row in provider.calls] == paid
    assert provider.closed
    assert len(result.artifacts) == len(paid) + 2
    assert all(row.accounting.persisted_artifacts == 0 for row in result.stages)
    assert result.usage.total_tokens.total == 15 * len(paid)
    assert (tmp_path / 'canonical.sqlite3').read_bytes() == before
    assert apps.get(application.id) == application
    assert _metadata(plan.manifest()) and _metadata(result.summary_manifest())
    for row in result.stages:
        assert _metadata(row.dependency_manifest)
        assert row.accounting.encode()
    persistence = ApplicationGenerationService(tmp_path / 'canonical.sqlite3')
    durable = persistence.create_run(application.id, GenerationMode(operation.value), plan=plan.manifest())
    assert durable.application_id == application.id
    assert 'Evidence-supported' not in repr(result)
    with pytest.raises(ApplicationPreparationError):
        engine.execute(plan, engine.authorise(plan, confirmed=True))


@pytest.mark.parametrize('style,feedback,count', [(True,False,8),(False,True,8),(True,True,9)])
def test_optional_paid_stages(project, harness, application, style, feedback, count):
    engine, provider, _ = harness
    paths = (write(project / 'My_Profile/Previous_Cover_Letters/accepted_letter.tex', letter()),) if style else ()
    if feedback:
        write(project / 'My_Profile/Feedback_Notes.txt', 'Use concise wording.')
    plan = plan_for(engine, application, materials=material_options(style_letters=paths))
    assert plan.logical_requests == count
    result = run(engine, plan)
    assert result.state is GenerationState.SUCCEEDED, result.summary_manifest()
    assert len(provider.calls) == count
    expected = ['P01', 'P02'] + (['P05'] if style else []) + (['P06'] if feedback else []) + ['P03', 'P04', 'P07', 'P08', 'P09']
    assert [row.stage for row in provider.calls] == expected
    assert (result.stages[2].action is StageAction.PAID) == style
    assert (result.stages[3].action is StageAction.PAID) == feedback


def test_finalise_only(project, harness, application):
    engine, provider, apps = harness
    manual = apps.create_manual(company='Manual', title='Researcher')
    (project / 'My_Profile/Master_CV.tex').unlink()
    annotated = write(project / 'annotation.tex', letter().replace('I have', '% Clarify this sentence.\nI have'))
    plan = plan_for(engine, manual, ApplicationOperation.FINALISE, materials=material_options(annotated_letter=annotated))
    assert plan.logical_requests == 1
    result = run(engine, plan)
    assert result.state is GenerationState.SUCCEEDED, result.summary_manifest()
    assert [row.stage for row in provider.calls] == ['P10']


def test_frozen_sources_and_unrelated_notes(project, harness, application):
    engine, provider, apps = harness
    plan = plan_for(engine, application)
    write(project / 'My_Profile/Master_CV.tex', 'Changed source after review')
    apps.update_notes(application.id, 'Unrelated local notes')
    result = run(engine, plan)
    assert result.state is GenerationState.SUCCEEDED
    assert json.loads(provider.calls[1].input_json)["materials"]["master_cv"]["text"] == CV


def test_context_change_after_received_response(harness, application):
    engine, provider, apps = harness
    plan = plan_for(engine, application)
    provider.hook = lambda _: apps.set_archived(application.id, True)
    result = run(engine, plan)
    assert result.state is GenerationState.NOT_APPLICABLE
    assert len(provider.calls) == len(result.artifacts) == 1
    assert result.stages[0].accounting.validated_outputs == 1
    assert not result.applicable


def test_cancel_before_and_during_request(harness, application):
    engine, provider, _ = harness
    plan = plan_for(engine, application)
    result = run(engine, plan, TaskContext(cancellation_check=lambda: True))
    assert result.state is GenerationState.CANCELLED and not provider.calls and not provider.closed
    plan = plan_for(engine, application)
    result = run(engine, plan, TaskContext(cancellation_check=lambda: bool(provider.calls)))
    assert result.state is GenerationState.CANCELLED and len(result.artifacts) == 1
    assert provider.closed


def test_bounded_retry_and_unknown_usage(harness, application):
    engine, provider, _ = harness
    def timeout_first(_):
        if len(provider.calls) == 1:
            raise AIProviderError(ProviderErrorKind.TIMEOUT)
    provider.hook = timeout_first
    plan = plan_for(engine, application, ApplicationOperation.QUICK)
    result = run(engine, plan)
    assert result.state is GenerationState.SUCCEEDED
    first = result.stages[0].accounting
    assert first.provider_invocations == 2 and first.retries == 1 and first.expenditure_uncertain
    assert first.request_usage[0].tokens.total_tokens is None
    assert result.usage.total_tokens.reported_requests == 5
    assert result.usage.request_attempts == 6


def test_invalid_response_partial_and_no_retry(harness, application):
    engine, provider, _ = harness
    orig = provider.request
    def request(conf, prepared):
        if prepared.stage == 'P02':
            provider.calls.append(prepared)
            return AIProviderResponse('{}', TokenUsage(total_tokens=1))
        return orig(conf, prepared)
    provider.request = request
    result = run(engine, plan_for(engine, application))
    assert result.state is GenerationState.PARTIAL and len(result.artifacts) == 1
    assert result.stages[1].accounting.request_usage[0].error_code == 'invalid_json_response'
    assert result.stages[1].accounting.provider_invocations == 1
    assert all(row.state is StageState.NOT_REACHED for row in result.stages[2:])


def test_progress_error_does_not_repeat_requests(harness, application):
    engine, provider, _ = harness
    def bad(_):
        raise RuntimeError('private detail')
    result = run(engine, plan_for(engine, application), TaskContext(progress_callback=bad))
    assert result.state is GenerationState.SUCCEEDED
    assert result.issues == ('progress_callback_failed',)
    assert len(provider.calls) == 7


def test_cross_execution_dependency_rejected(harness, application):
    engine, provider, _ = harness
    plan = plan_for(engine, application)
    result = run(engine, plan)
    artifacts = {a.stage: a for a in result.artifacts}
    assert _dependencies(plan, result.execution_id, 'P04', artifacts)
    with pytest.raises(ApplicationPreparationError):
        _dependencies(plan, 'different_execution', 'P04', artifacts)


def test_duplicate_nested_fields_and_latex(harness, application):
    engine, provider, _ = harness
    plan = plan_for(engine, application)
    result = run(engine, plan)
    snapshot = plan.snapshot
    p01 = next(a.content for a in result.artifacts if a.stage == 'P01')
    with pytest.raises(AIResponseError):
        validate_response('P01', p01.replace('"analysis_version":"1.0"', '"analysis_version":"1.0","analysis_version":"1.0"'), snapshot)
    with pytest.raises(AIResponseError):
        validate_response('P07', letter().replace('I have', '\\input{other-file} I have'), snapshot)
    with pytest.raises(AIResponseError):
        validate_response('P07', LETTER, snapshot)
    assert validate_response('P05', fallback_content('P05'), snapshot, local=True)
    assert validate_response('P06', fallback_content('P06'), snapshot, local=True)




@pytest.mark.parametrize('bad_stage', ['P01','P02','P05','P06','P03','P04','P07','P08','P09'])
def test_any_stage_failure_preserves_prior_artifacts(project, harness, application, bad_stage):
    engine, provider, _ = harness
    style = write(project / 'old_letter.tex', 'Previously written synthetic correspondence.')
    write(project / 'My_Profile/Feedback_Notes.txt', 'Be concise.')
    plan = plan_for(engine, application, materials=material_options(style_letters=(style,)))
    def fail(prepared):
        if prepared.stage == bad_stage:
            raise AIProviderError(ProviderErrorKind.REFUSAL, response_received=True)
    provider.hook = fail
    result = run(engine, plan)
    expected = [row.stage for row in plan.stages]
    position = expected.index(bad_stage)
    assert [a.stage for a in result.artifacts] == expected[:position]
    assert [r.stage for r in provider.calls] == expected[:position + 1]
    assert result.state is (GenerationState.PARTIAL if position else GenerationState.FAILED)
    assert result.unprocessed_stages == tuple(expected[position + 1:])
    assert provider.closed


@pytest.mark.parametrize('kind,expected', [(ProviderErrorKind.TIMEOUT, 3), (ProviderErrorKind.CONNECTION, 3),
    (ProviderErrorKind.SERVER, 3), (ProviderErrorKind.RATE_LIMIT, 3), (ProviderErrorKind.AUTHENTICATION, 1),
    (ProviderErrorKind.BILLING, 1), (ProviderErrorKind.CONFIGURATION, 1), (ProviderErrorKind.INPUT_TOO_LARGE, 1),
    (ProviderErrorKind.INCOMPLETE, 1), (ProviderErrorKind.REFUSAL, 1)])
def test_retry_exhausted_and_fatal(harness, application, kind, expected):
    engine, provider, _ = harness
    def fail(_):
        raise AIProviderError(kind, request_sent=kind is not ProviderErrorKind.AUTHENTICATION)
    provider.hook = fail
    plan = plan_for(engine, application)
    result = run(engine, plan)
    assert result.state is GenerationState.FAILED
    assert result.provider_invocations == expected <= plan.maximum_attempts
    stage = result.stages[0]
    assert stage.accounting.retries == expected - 1
    assert stage.accounting.potentially_sent_requests == (0 if kind is ProviderErrorKind.AUTHENTICATION else expected)
    assert provider.closed


def test_retry_guidance_and_cancel_during_wait(harness, application):
    engine, provider, _ = harness
    stop = False
    def sleeper(_):
        nonlocal stop
        stop = True
    engine.sleeper = sleeper
    def fail(_):
        raise AIProviderError(ProviderErrorKind.RATE_LIMIT, retry_after=2)
    provider.hook = fail
    result = run(engine, plan_for(engine, application), TaskContext(cancellation_check=lambda: stop))
    assert result.state is GenerationState.CANCELLED and result.provider_invocations == 1 and provider.closed
    def long_delay(_):
        raise AIProviderError(ProviderErrorKind.RATE_LIMIT, retry_after=300)
    provider.hook = long_delay
    result = run(engine, plan_for(engine, application))
    assert result.provider_invocations == 1


def test_cancel_between_stages_and_rich_progress(harness, application):
    engine, provider, _ = harness
    events = []
    stop = False
    def progress(event):
        nonlocal stop
        events.append(event)
        if event.stage == 'P04' and event.state is StageState.SUCCEEDED:
            stop = True
    plan = plan_for(engine, application)
    result = engine.execute(plan, engine.authorise(plan, confirmed=True),
        context=TaskContext(cancellation_check=lambda: stop), progress_callback=progress)
    assert result.state is GenerationState.CANCELLED
    assert [a.stage for a in result.document_outputs] == ['P04']
    assert all(event.execution_id == result.execution_id for event in events)
    assert events[0].purpose == 'Vacancy analysis'
    assert result.started_at <= result.completed_at and result.operation is plan.snapshot.operation
    assert result.plan_manifest == plan.manifest()


def test_authorisation_supersession_and_preflight_blockers(project, harness, application):
    engine, provider, _ = harness
    p1 = plan_for(engine, application)
    token = engine.authorise(p1, confirmed=True)
    p2 = plan_for(engine, application)
    with pytest.raises(ApplicationPreparationError):
        engine.execute(p1, token)
    with pytest.raises(ApplicationPreparationError):
        engine.execute(p2, replace(token, plan_id=p2.plan_id, plan_hash=p2.plan_hash))
    engine.configuration = svc(project)
    blocked = engine.preflight(application.id)
    assert blocked.plan is None and blocked.readiness.local_ready and blocked.logical_requests == 7
    (project / 'My_Profile/Master_CV.tex').unlink()
    missing = engine.preflight(application.id)
    assert missing.plan is None and not missing.readiness.local_ready
    assert not provider.calls


@pytest.mark.parametrize('change', ['identity','storage','vacancy','matching'])
def test_context_mismatch_before_execution(harness, application, monkeypatch, change):
    engine, provider, apps = harness
    plan = plan_for(engine, application)
    changed = {'identity': replace(application, id=application.id + 4),
               'storage': replace(application, storage_key='different-storage'),
               'vacancy': replace(application, vacancy=replace(application.vacancy, description='Different vacancy')),
               'matching': replace(application, preparation_match_json='{"assessment_id":2}') }[change]
    monkeypatch.setattr(apps, 'get', lambda _: changed)
    result = run(engine, plan)
    assert result.state is GenerationState.NOT_APPLICABLE and not provider.calls


def test_historical_vacancy_and_matching_disabled(harness, application, monkeypatch):
    engine, provider, apps = harness
    current = replace(application.vacancy, description='Current job text')
    preflight = engine.preflight(application.id, options(include_matching_advisory=False), current_vacancy=current)
    assert preflight.plan is not None
    assert any('differs' in c.message for c in preflight.checks)
    monkeypatch.setattr(apps, 'get', lambda _: replace(application, preparation_match_json='{"assessment_id":2}'))
    result = run(engine, preflight.plan)
    assert result.state is GenerationState.SUCCEEDED
    assert json.loads(provider.calls[0].input_json)['materials']['vacancy']['description'] == application.vacancy.description


def test_imported_match_advisory_and_guidance_quick(harness, application, monkeypatch):
    engine, provider, apps = harness
    selected = replace(application, preparation_match_json=json.dumps({'assessment_id': 3, 'job_id': 4,
        'origin': 'legacy_import', 'score': 73}))
    monkeypatch.setattr(apps, 'get', lambda _: selected)
    plan = plan_for(engine, application, ApplicationOperation.QUICK,
        materials=material_options(guidance_text='Avoid the synthetic rejected phrase.'))
    assert plan.snapshot.matching_status == 'imported_unverified'
    result = run(engine, plan)
    assert result.state is GenerationState.SUCCEEDED
    for name in ('P03','P04','P07'):
        prepared = next(p for p in provider.calls if p.stage == name)
        assert 'Avoid the synthetic rejected phrase.' in prepared.input_json
    assert 'imported_unverified' in provider.calls[2].input_json
    assert [a.stage for a in result.fallback_artifacts] == ['P05','P06']


def test_local_failure_factory_and_cleanup(harness, application):
    engine, provider, _ = harness
    def bad():
        raise RuntimeError('private detail')
    engine.provider_factory = bad
    result = run(engine, plan_for(engine, application))
    assert result.state is GenerationState.FAILED and result.stages[0].issue == 'provider_construction_failed'
    assert result.stages[0].accounting.local_failures == 1 and result.provider_invocations == 0
    engine.provider_factory = lambda: provider
    provider.close = bad
    result = run(engine, plan_for(engine, application))
    assert result.state is GenerationState.SUCCEEDED and 'provider_cleanup_failed' in result.issues
    assert 'private detail' not in repr(result)


def test_local_stage_input_preparation_failure(harness, application, monkeypatch):
    engine, provider, _ = harness
    plan = plan_for(engine, application)
    def bad(*_):
        raise ApplicationPreparationError('private input error')
    monkeypatch.setattr(type(plan.snapshot), 'prepare_stage', bad)
    result = run(engine, plan)
    assert result.stages[0].issue == 'local_preparation_failed'
    assert result.stages[0].accounting.local_failures == 1 and result.provider_invocations == 0


@pytest.mark.parametrize('stage', ['P01','P02','P03','P05','P06','P08'])
@pytest.mark.parametrize('defect', ['missing','extra','type','nested','duplicate','malformed','nan','unicode','empty'])
def test_json_contract_errors(project, harness, application, stage, defect):
    engine, _, _ = harness
    plan = plan_for(engine, application)
    snapshot = plan.snapshot
    schema = response_format(stage)['schema']
    value = seed(schema)
    if stage == 'P02':
        value['metadata']['source_documents'] = [{'source_id': 'CV_001', 'source_type': 'master_cv', 'description': None}]
    if stage == 'P06':
        value['metadata']['source_material_available'] = True
    version = next(iter(value['metadata']))
    if defect == 'missing':
        del value['metadata']
    elif defect == 'extra':
        value['extra'] = 1
    elif defect == 'type':
        value['metadata'] = []
    elif defect == 'nested':
        value['metadata']['extra'] = 'unexpected'
    elif defect == 'nan':
        value['metadata'][version] = float('nan')
    elif defect == 'unicode':
        value['metadata'][version] = '\ud800'
    elif defect == 'empty':
        value['metadata'][version] = ' '
    raw = json.dumps(value)
    if defect == 'duplicate':
        raw = raw.replace('"metadata": {', '"metadata": {"'+version+'": "1.0",', 1)
    if defect == 'malformed':
        raw = raw[:-1]
    with pytest.raises(AIResponseError):
        validate_response(stage, raw, snapshot, local=stage == 'P05')


@pytest.mark.parametrize('bad', ['truncated','class','wrapper','environment','macro','bad_macro','unmarked','empty_marker'])
def test_cv_contract_errors(harness, application, bad):
    engine, _, _ = harness
    snapshot = plan_for(engine, application).snapshot
    prepared = snapshot.prepare_stage('P01')
    cv = snapshot.cv.prepared_text
    if bad == 'truncated': cv = cv.replace(r'\end{document}', '')
    elif bad == 'class': cv = cv.replace('{article}', '{letter}')
    elif bad == 'wrapper': cv = 'Here is the CV:\n'+cv
    elif bad == 'environment': cv = cv.replace('Synthetic Candidate', r'\begin{center} Synthetic candidate')
    elif bad == 'macro': cv = cv.replace(r'\newcommand{\AI}[1]{\textcolor{red}{#1}}', '')
    elif bad == 'bad_macro': cv = cv.replace('{red}', '{blue}')
    elif bad == 'unmarked': cv = cv.replace('Evidence-supported', 'Changed')
    elif bad == 'empty_marker': cv = cv.replace('Evidence-supported work.', r'\AI{}')
    with pytest.raises(AIResponseError):
        validate_response('P04', cv, snapshot)


def test_compatible_letter_class(project, harness, application):
    engine, _, _ = harness
    template = r'''\documentclass{letter}
\begin{document}
\begin{letter}{[Recipient]}
\opening{Dear recruiter,}
[Body]
\closing{Yours faithfully,}
\end{letter}
\end{document}
'''
    write(project / 'My_Profile/Cover_Letter_Template.tex', template)
    snapshot = plan_for(engine, application).snapshot
    filled = template.replace('[Recipient]', 'Example Team').replace('[Body]', 'A synthetic letter.')
    valid = validate_response('P07', filled, snapshot)
    assert valid.findings
    assert validate_response('P09', filled, snapshot).content == valid.content


def test_finalise_failure_preserves_source(project, harness, application):
    engine, provider, _ = harness
    source = write(project / 'annotated.tex', letter()+'% retained editorial comment\n')
    plan = plan_for(engine, application, ApplicationOperation.FINALISE,
        materials=material_options(annotated_letter=source, guidance_text='Make the letter more concise.'))
    before = source.read_bytes()
    provider.request = lambda *_: AIProviderResponse('Incomplete document')
    result = run(engine, plan)
    assert result.state is GenerationState.FAILED and result.stages[0].issue == 'invalid_latex_response'
    assert source.read_bytes() == before


def test_known_zero_cached_reasoning_and_metadata(harness, application, tmp_path):
    from jobtool.services.application_generation import RunStatus, StageStatus
    engine, provider, _ = harness
    provider.request = lambda config, prepared: AIProviderResponse(output(prepared.stage, prepared),
        TokenUsage(input_tokens=0, output_tokens=0, total_tokens=0, cached_input_tokens=0, reasoning_tokens=0))
    plan = plan_for(engine, application)
    result = run(engine, plan)
    assert result.state is GenerationState.SUCCEEDED
    assert result.usage.total_tokens.total == result.usage.cached_input_tokens.total == result.usage.reasoning_tokens.total == 0
    assert result.usage.total_tokens.reported_requests == 7
    assert all(not row.accounting.expenditure_uncertain for row in result.stages)
    repo = ApplicationGenerationService(tmp_path / 'canonical.sqlite3')
    durable = repo.create_run(application.id, GenerationMode.FULL, plan=plan.manifest())
    repo.transition_run(durable.id, RunStatus.RUNNING)
    row = result.stages[0]
    attempt = repo.create_stage(durable.id, row.stage, dependencies=row.dependency_manifest,
        input_hash=row.artifact.input_hash, contract_version=1)
    repo.transition_stage(attempt.id, StageStatus.RUNNING)
    checkpoint = repo.record_stage_accounting(attempt.id, row.accounting)
    assert checkpoint.accounting_json == row.accounting.encode()
    # No successful durable artifact claim: simulate an interrupted publication boundary.
    repo.transition_stage(attempt.id, StageStatus.INTERRUPTED)
    repo.transition_run(durable.id, RunStatus.INTERRUPTED, summary=result.summary_manifest())


def test_shared_transport_reuses_client_and_freezes_requests(harness, application):
    engine, _, _ = harness
    requests, creates, closes, resolutions = [], [], [], []
    plan = plan_for(engine, application, ApplicationOperation.QUICK)
    # Use a fake SDK: return genuine Responses-shaped objects from frozen inputs.
    current = {'prepared': None}
    def create(**kwargs):
        requests.append(kwargs)
        prepared = current['prepared']
        return {'status': 'completed', 'output': [{'type': 'message', 'role': 'assistant', 'status': 'completed',
            'content': [{'type': 'output_text', 'text': output(prepared.stage, prepared)}]}],
            'usage': {'input_tokens': 9, 'output_tokens': 3, 'total_tokens': 12,
                'input_tokens_details': {'cached_tokens': 0}, 'output_tokens_details': {'reasoning_tokens': 2}}}
    def factory(**kwargs):
        creates.append(kwargs)
        return SimpleNamespace(responses=SimpleNamespace(create=create), close=lambda: closes.append(True))
    def key():
        resolutions.append(True)
        return 'synthetic-key-for-transport'
    class Adapter(OpenAIApplicationProvider):
        def request(self, config, prepared):
            current['prepared'] = prepared
            return super().request(config, prepared)
    engine.provider_factory = lambda: Adapter(key, client_factory=factory)
    assert not creates and not resolutions
    result = run(engine, plan)
    assert result.state is GenerationState.SUCCEEDED and len(requests) == 5
    assert len(creates) == len(closes) == len(resolutions) == 1
    assert creates[0]['max_retries'] == 0
    assert all(r['store'] is False and r['truncation'] == 'disabled' for r in requests)
    assert all(r['model'] == plan.snapshot.configuration.model for r in requests)
    assert requests[0]['text']['format']['strict'] is True
    assert requests[3]['text']['format'] == {'type': 'text'}
    assert len({r['instructions'] for r in requests}) == 5
    assert all('upstream_artifacts' in json.loads(r['input']) for r in requests)
    assert result.usage.reasoning_tokens.total == 10 and result.usage.cached_input_tokens.total == 0
    assert result.usage.total_tokens.total == 60


@pytest.mark.parametrize('kind,expected', [('refusal', 'refusal'), ('incomplete', 'incomplete'),
    ('invalid_json_schema','configuration'), ('model_not_found','configuration')])
def test_shared_transport_errors(harness, application, kind, expected):
    engine, _, _ = harness
    calls = []
    def create(**kwargs):
        calls.append(kwargs)
        if kind == 'refusal':
            return {'status': 'completed', 'output': [{'type': 'message', 'role': 'assistant', 'status': 'completed',
                'content': [{'type': 'refusal', 'refusal': 'Private synthetic refusal'}]}]}
        return {'status': 'incomplete' if kind == 'incomplete' else 'failed', 'error': {'code': kind}}
    engine.provider_factory = lambda: OpenAIApplicationProvider(lambda: 'synthetic-key', client_factory=lambda **_:
        SimpleNamespace(responses=SimpleNamespace(create=create), close=lambda: None))
    result = run(engine, plan_for(engine, application))
    assert result.state is GenerationState.FAILED and len(calls) == 1
    assert result.stages[0].issue == expected
    assert result.usage.responses_received == 1 and result.usage.total_tokens.total is None


def test_lazy_credential_failure_without_sent_request(harness, application):
    engine, _, _ = harness
    from jobtool.services.ai_screening_config import AIScreeningConfigError
    def no_key():
        raise AIScreeningConfigError('Private credential detail')
    engine.provider_factory = lambda: OpenAIApplicationProvider(no_key,
        client_factory=lambda **_: pytest.fail('must not construct SDK client'))
    plan = plan_for(engine, application)
    result = run(engine, plan)
    assert result.stages[0].issue == 'authentication'
    assert result.provider_invocations == 1 and result.usage.request_attempts == 0
    assert result.stages[0].accounting.potentially_sent_requests == 0
    assert result.usage.total_tokens.total is None


def test_fallback_fingerprints_and_modified_lineage(harness, application):
    engine, _, _ = harness
    plan = plan_for(engine, application)
    first = run(engine, plan)
    second_plan = plan_for(engine, application)
    second = run(engine, second_plan)
    assert [a.output_hash for a in first.fallback_artifacts] == [a.output_hash for a in second.fallback_artifacts]
    assert [a.input_hash for a in first.fallback_artifacts] == [a.input_hash for a in second.fallback_artifacts]
    for artifact in first.fallback_artifacts:
        assert artifact.manifest()['fallback_version'] == 1
        assert artifact.manifest()['response_contract_version'] == 1
    artifacts = {a.stage: a for a in first.artifacts}
    for changed in (replace(artifacts['P01'], application_id=99), replace(artifacts['P01'], response_hash='a'*64),
                    replace(artifacts['P01'], dependency_json='{}'), replace(artifacts['P01'], response_contract_version=2)):
        with pytest.raises(ApplicationPreparationError):
            _dependencies(plan, first.execution_id, 'P04', {**artifacts, 'P01': changed})
    with pytest.raises(ApplicationPreparationError):
        replace(artifacts['P01'], content='changed')
    with pytest.raises(ApplicationPreparationError):
        replace(artifacts['P01'], contract_version=2)
    # Ownership stays on artifacts; stage fingerprints contain stable references.
    stage = next(row for row in first.stages if row.stage == 'P04')
    for ref in stage.dependency_manifest['artifacts']:
        assert 'execution_id' not in ref and 'plan_hash' not in ref
        assert ref == artifacts[ref['stage']].dependency_reference()
    assert stage.artifact.input_hash == next(p.input_hash for p in harness[1].calls if p.stage == 'P04')


def test_fallback_cannot_claim_unperformed_analysis(harness, application):
    engine, _, _ = harness
    snapshot = plan_for(engine, application).snapshot
    value = json.loads(fallback_content('P06'))
    value['general_preferences'] = ['Invented preference']
    with pytest.raises(AIResponseError):
        validate_response('P06', json.dumps(value), snapshot, local=True)


def test_cancellation_before_provider_factory(harness, application):
    engine, provider, _ = harness
    stop = False
    def progress(event):
        nonlocal stop
        if event.state is StageState.PREPARING:
            stop = True
    engine.provider_factory = lambda: pytest.fail('must not construct provider')
    plan = plan_for(engine, application)
    result = engine.execute(plan, engine.authorise(plan, confirmed=True),
        context=TaskContext(cancellation_check=lambda: stop), progress_callback=progress)
    assert result.state is GenerationState.CANCELLED and result.provider_invocations == 0
    assert not provider.calls
