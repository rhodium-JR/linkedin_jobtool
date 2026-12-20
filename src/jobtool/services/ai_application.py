"""Read-only preflight and authorised generation, with optional durable checkpoints."""
from __future__ import annotations

from dataclasses import asdict, dataclass, field, replace
from datetime import datetime, timezone
from enum import Enum
import json
from threading import Lock
from time import sleep
from typing import Callable
from uuid import uuid4

from .ai_application_provider import ApplicationProvider, OpenAIApplicationProvider
from .ai_application_response import (FALLBACK_VERSION, RESPONSE_CONTRACT_VERSION, fallback_content,
                                      response_contract_hash, validate_response)
from .ai_provider import AIProviderError, AIProviderResponse, ProviderErrorKind
from .ai_response import AIResponseError
from .ai_usage import AIRequestUsage, AIUsageTotals, TokenUsage
from .ai_workflow_common import retry_delay, wait_for_retry
from .application_config import (ApplicationConfigurationService, ApplicationGenerationOptions,
                                 ApplicationGenerationReadiness, ApplicationInputSnapshot,
                                 ApplicationOperation, ValidatedStageArtifact, vacancy_context, vacancy_snapshot_hash)
from .application_generation import StageAccounting
from .application_materials import ApplicationPreparationError, PreparationCheck, ReadinessStatus
from .application_prompts import PROMPT_CONTRACTS, FULL_STAGES
from .applications import ApplicationError, ApplicationService
from .candidate_evidence import canonical_json, text_fingerprint
from .contracts import TaskContext


class StageAction(str, Enum):
    PAID = 'paid'
    LOCAL_FALLBACK = 'local_fallback'
    REUSED = 'reused'


class StageState(str, Enum):
    NOT_REACHED = 'not_reached'
    PERSISTING_SNAPSHOT = 'persisting_snapshot'
    PREPARING = 'preparing'
    PERSISTING_REQUEST = 'persisting_request_checkpoint'
    REQUEST_STARTING = 'request_starting'
    AWAITING_RESPONSE = 'awaiting_response'
    RETRY_WAIT = 'retry_wait'
    VALIDATING = 'validating'
    PUBLISHING_ARTIFACT = 'publishing_artifact'
    COMPLETING_RUN = 'completing_run'
    SUCCEEDED = 'succeeded'
    LOCAL_FALLBACK = 'local_fallback'
    REUSED = 'reused'
    FAILED = 'failed'
    CANCELLED = 'cancelled'
    NOT_APPLICABLE = 'not_applicable'


class GenerationState(str, Enum):
    SUCCEEDED = 'succeeded'
    PARTIAL = 'partial'
    FAILED = 'failed'
    CANCELLED = 'cancelled'
    NOT_APPLICABLE = 'not_applicable'


_PURPOSES = dict(zip((f'P{i:02}' for i in range(1, 11)), (
    'Vacancy analysis', 'Candidate knowledge base', 'Application strategy', 'Tailored CV',
    'Historical writing-style analysis', 'Candidate feedback analysis', 'Initial cover letter',
    'Independent critique', 'Revised cover letter', 'Annotated letter finalisation')))


def _now():
    return datetime.now(timezone.utc).isoformat()


@dataclass(frozen=True)
class PlannedStage:
    stage: str
    action: StageAction
    reason: str
    response_hash: str
    upstream: tuple[str, ...]

    def manifest(self):
        return {'stage': self.stage, 'action': self.action.value, 'reason': self.reason,
                'response_contract_version': RESPONSE_CONTRACT_VERSION, 'response_contract_hash': self.response_hash,
                'upstream': list(self.upstream), 'fallback_version': FALLBACK_VERSION if (
                    self.action is StageAction.LOCAL_FALLBACK or
                    self.action is StageAction.REUSED and self.reason != 'selected_workflow') else None}


def _sequence(snapshot):
    if snapshot.operation is ApplicationOperation.FINALISE:
        names = ('P10',)
    elif snapshot.operation is ApplicationOperation.QUICK:
        names = FULL_STAGES[:7]
    else:
        names = FULL_STAGES
    rows = []
    for stage in names:
        reason = None
        if stage in {'P05', 'P06'} and snapshot.operation is ApplicationOperation.QUICK:
            reason = 'quick_mode'
        elif stage == 'P05' and not snapshot.has_style_references:
            reason = 'no_style_references'
        elif stage == 'P06' and not snapshot.meaningful_feedback:
            reason = 'no_meaningful_feedback'
        rows.append(PlannedStage(stage, StageAction.LOCAL_FALLBACK if reason else StageAction.PAID,
                                 reason or 'selected_workflow', response_contract_hash(stage), PROMPT_CONTRACTS[stage].upstream))
    return tuple(rows)


@dataclass(frozen=True)
class ApplicationExecutionPlan:
    plan_id: str
    snapshot: ApplicationInputSnapshot = field(repr=False)
    stages: tuple[PlannedStage, ...]
    matching_guard: str | None = field(repr=False)
    source_run_id: str | None = None
    reuse: tuple[ReuseSelection, ...] = ()
    source_snapshot_hash: str | None = None
    previous_expenditure_uncertain: bool = False
    storage_root_hash: str | None = None
    annotated_document_id: int | None = None
    annotated_document_hash: str | None = None
    plan_hash: str = field(init=False)

    def __post_init__(self):
        selected = {r.stage: r for r in self.reuse}
        expected = tuple(replace(row, action=StageAction.REUSED) if row.stage in selected else row for row in _sequence(self.snapshot))
        if (self.stages != expected or len(selected) != len(self.reuse) or
                not set(selected) <= {s.stage for s in expected} or (self.reuse and not self.source_run_id)):
            raise ApplicationPreparationError('Invalid generation stage sequence')
        if self.annotated_document_id is not None or self.annotated_document_hash is not None:
            if (self.snapshot.operation is not ApplicationOperation.FINALISE or
                    type(self.annotated_document_id) is not int or self.annotated_document_id < 1 or
                    self.snapshot.annotated_letter is None or
                    self.snapshot.annotated_letter.source.original_hash != self.annotated_document_hash):
                raise ApplicationPreparationError('Invalid registered annotated-source provenance')
        object.__setattr__(self, 'plan_hash', text_fingerprint(canonical_json(self._manifest())))

    @property
    def logical_requests(self):
        return sum(s.action is StageAction.PAID for s in self.stages)

    @property
    def maximum_attempts(self):
        return self.logical_requests * self.snapshot.configuration.settings.max_attempts

    def _manifest(self):
        return {'plan_id': self.plan_id, 'inputs': self.snapshot.provenance_manifest,
                'stages': [row.manifest() for row in self.stages],
                'matching_guard': self.matching_guard,
                'request_settings': asdict(self.snapshot.configuration.settings),
                'logical_requests': self.logical_requests, 'maximum_attempts': self.maximum_attempts,
                'source_run_id': self.source_run_id, 'reuse': [asdict(r) for r in self.reuse],
                'source_snapshot_hash': self.source_snapshot_hash,
                'previous_expenditure_uncertain': self.previous_expenditure_uncertain,
                'storage_root_hash': self.storage_root_hash,
                **({'annotated_document_id': self.annotated_document_id,
                    'annotated_document_hash': self.annotated_document_hash}
                   if self.annotated_document_id is not None else {})}

    def manifest(self):
        return {**self._manifest(), 'plan_hash': self.plan_hash}


@dataclass(frozen=True)
class ReuseSelection:
    stage: str
    source_attempt_id: int
    origin_run_id: str
    artifact_id: str
    output_hash: str
    input_hash: str


@dataclass(frozen=True)
class GenerationPreflight:
    readiness: ApplicationGenerationReadiness = field(repr=False)
    plan: ApplicationExecutionPlan | None = field(repr=False)
    application_id: int
    title: str | None = field(repr=False)
    company: str | None = field(repr=False)

    @property
    def stages(self):
        return _sequence(self.readiness.snapshot) if self.readiness.snapshot else ()

    @property
    def logical_requests(self):
        return sum(row.action is StageAction.PAID for row in self.stages)

    @property
    def maximum_attempts(self):
        snapshot = self.readiness.snapshot
        return self.logical_requests * snapshot.configuration.settings.max_attempts if snapshot else None

    @property
    def checks(self):
        return self.readiness.checks


@dataclass(frozen=True)
class GenerationAuthorisation:
    plan_id: str
    plan_hash: str
    authorisation_id: str


@dataclass(frozen=True, kw_only=True)
class ApplicationStageArtifact(ValidatedStageArtifact):
    application_id: int
    execution_id: str
    plan_hash: str
    action: StageAction
    response_hash: str
    input_hash: str
    dependency_json: str = field(repr=False)
    findings: tuple[str, ...] = ()
    response_contract_version: int = RESPONSE_CONTRACT_VERSION
    fallback_version: int | None = None

    def dependency_reference(self):
        # Separate reusable dependency identity from this run's ownership guard.
        return {**super().manifest(), 'application_id': self.application_id,
                'action': self.action.value, 'response_contract_version': self.response_contract_version,
                'response_contract_hash': self.response_hash, 'input_hash': self.input_hash,
                'fallback_version': self.fallback_version,
                'output_category': PROMPT_CONTRACTS[self.stage].output.value}

    def manifest(self):
        return {**self.dependency_reference(), 'execution_id': self.execution_id, 'plan_hash': self.plan_hash}


@dataclass(frozen=True)
class StageOutcome:
    stage: str
    action: StageAction
    state: StageState = StageState.NOT_REACHED
    accounting: StageAccounting = StageAccounting()
    artifact: ApplicationStageArtifact | None = field(default=None, repr=False)
    dependency_json: str | None = field(default=None, repr=False)
    issue: str | None = None

    @property
    def dependency_manifest(self):
        return json.loads(self.dependency_json) if self.dependency_json else None

    def manifest(self):
        return {'stage': self.stage, 'action': self.action.value, 'state': self.state.value,
                'accounting': asdict(self.accounting), 'artifact': self.artifact.manifest() if self.artifact else None,
                'issue': self.issue}


@dataclass(frozen=True)
class ApplicationGenerationResult:
    execution_id: str
    plan_hash: str
    application_id: int
    operation: ApplicationOperation
    started_at: str
    completed_at: str
    plan_metadata_json: str = field(repr=False)
    state: GenerationState
    stages: tuple[StageOutcome, ...]
    issues: tuple[str, ...] = ()
    durable: bool = False

    @property
    def artifacts(self):
        return tuple(stage.artifact for stage in self.stages if stage.artifact is not None)

    @property
    def fallback_artifacts(self):
        return tuple(a for a in self.artifacts if a.action is StageAction.LOCAL_FALLBACK)

    @property
    def unprocessed_stages(self):
        return tuple(row.stage for row in self.stages if row.state is StageState.NOT_REACHED)

    @property
    def document_outputs(self):
        return tuple(a for a in self.artifacts if a.stage in {'P04', 'P07', 'P08', 'P09', 'P10'})

    @property
    def plan_manifest(self):
        return json.loads(self.plan_metadata_json)

    @property
    def usage(self):
        return _usage(self.stages)

    @property
    def provider_invocations(self):
        return sum(row.accounting.provider_invocations for row in self.stages)

    @property
    def applicable(self):
        return self.state is not GenerationState.NOT_APPLICABLE

    def summary_manifest(self):
        return {'execution_id': self.execution_id, 'plan_hash': self.plan_hash, 'application_id': self.application_id,
                'operation': self.operation.value, 'started_at': self.started_at, 'completed_at': self.completed_at,
                'state': self.state.value, 'applicable': self.applicable, 'published': False,
                'durable': self.durable,
                'provider_invocations': self.provider_invocations, 'usage': asdict(self.usage),
                'unprocessed_stages': list(self.unprocessed_stages),
                'stages': [stage.manifest() for stage in self.stages], 'issues': list(self.issues)}


def _usage(stages):
    totals = AIUsageTotals()
    for stage in stages:
        for item in stage.accounting.request_usage:
            totals = totals.add(item)
    return totals


@dataclass(frozen=True)
class ApplicationGenerationProgress:
    execution_id: str
    stage: str
    purpose: str
    state: StageState
    action: StageAction
    completed_stages: int
    planned_stages: int
    attempt: int
    usage: AIUsageTotals
    issue: str | None = None


def _guard_hash(record):
    return text_fingerprint(canonical_json(json.loads(record.preparation_match_json))) if record.preparation_match_json else None


def _dependencies(plan, execution_id, stage, artifacts):
    required = PROMPT_CONTRACTS[stage].upstream
    selected = tuple(artifacts[name] for name in required)
    for artifact in selected:
        expected = next((row for row in _sequence(plan.snapshot) if row.stage == artifact.stage), None)
        reuse = next((r for r in plan.reuse if r.stage == artifact.stage), None)
        lineage = ((artifact.execution_id == execution_id and artifact.plan_hash == plan.plan_hash) if reuse is None else
            (artifact.execution_id == reuse.origin_run_id and artifact.artifact_id == reuse.artifact_id and
             artifact.input_hash == reuse.input_hash and artifact.output_hash == reuse.output_hash))
        if (not isinstance(artifact, ApplicationStageArtifact) or expected is None or artifact.action is not expected.action or
                artifact.application_id != plan.snapshot.application_id or not lineage or artifact.response_hash != response_contract_hash(artifact.stage) or
                artifact.response_contract_version != RESPONSE_CONTRACT_VERSION or
                artifact.fallback_version != (FALLBACK_VERSION if expected.action is StageAction.LOCAL_FALLBACK else None) or
                artifact.contract_version != PROMPT_CONTRACTS[artifact.stage].version or
                text_fingerprint(artifact.content) != artifact.output_hash or
                text_fingerprint(artifact.dependency_json) != artifact.input_hash):
            raise ApplicationPreparationError('Invalid upstream artifact lineage')
        try:
            validated = validate_response(artifact.stage, artifact.content, plan.snapshot,
                local=artifact.action is StageAction.LOCAL_FALLBACK)
        except AIResponseError:
            raise ApplicationPreparationError('Invalid upstream artifact content') from None
        if validated.content != artifact.content:
            raise ApplicationPreparationError('Upstream artifact is not in validated canonical form')
    if tuple(a.stage for a in selected) != required:
        raise ApplicationPreparationError('Unexpected upstream stage')
    return selected


def prepare_stage_input(snapshot, row, upstream):
    """One authoritative fingerprint calculation for preflight/reuse/execution."""
    if row.action is StageAction.LOCAL_FALLBACK:
        dependencies = canonical_json({'stage': row.stage, 'fallback_version': FALLBACK_VERSION,
            'reason': row.reason, 'response_contract_hash': row.response_hash})
        return None, dependencies, text_fingerprint(dependencies)
    prepared = snapshot.prepare_stage(row.stage, upstream)
    dependencies = canonical_json({**prepared.dependency_manifest,
        'artifacts': [a.dependency_reference() for a in upstream],
        'response_contract_version': RESPONSE_CONTRACT_VERSION, 'response_contract_hash': row.response_hash})
    input_hash = text_fingerprint(dependencies)
    return replace(prepared, dependency_json=dependencies, input_hash=input_hash), dependencies, input_hash


class ApplicationGenerationEngine:
    def __init__(self, applications: ApplicationService, configuration: ApplicationConfigurationService, *,
                 provider_factory: Callable[[], ApplicationProvider] | None = None, sleeper=sleep, checkpoint_factory=None):
        self.applications = applications
        self.configuration = configuration
        self.provider_factory = provider_factory or (lambda: OpenAIApplicationProvider(configuration.resolve_api_key))
        self.sleeper = sleeper
        self._lock = Lock()
        self._issued = None
        self._authorised = None
        self._running = False
        self._checkpoint_factory = checkpoint_factory

    def _issue(self, plan):
        with self._lock:
            self._issued, self._authorised = plan, None

    def preflight(self, application_id, options=ApplicationGenerationOptions(), **kwargs):
        # Read only; the most recent review supersedes any previous confirmation.
        with self._lock:
            self._issued = self._authorised = None
        try:
            record = self.applications.get(application_id)
        except ApplicationError:
            readiness = self.configuration.inspect(None, options, **kwargs)
            return GenerationPreflight(readiness, None, application_id, None, None)
        readiness = self.configuration.inspect(record, options, **kwargs)
        plan = None
        if record.archived_at is not None:
            readiness = replace(readiness, checks=readiness.checks + (PreparationCheck(
                'application', ReadinessStatus.INVALID, 'Archived applications cannot start generation', True),))
        if readiness.paid_ready and readiness.snapshot and options.operation.stages:
            snapshot = readiness.snapshot
            plan = ApplicationExecutionPlan(str(uuid4()), snapshot, _sequence(snapshot),
                _guard_hash(record) if snapshot.matching_status != 'disabled' else None)
        with self._lock:
            self._issued, self._authorised = plan, None
        return GenerationPreflight(readiness, plan, record.id, record.vacancy.title, record.vacancy.company)

    def authorise(self, plan, *, confirmed=False):
        # Default is decline; only this exact, most recently issued review can execute.
        with self._lock:
            if confirmed is not True:
                self._authorised = None
                return None
            if self._running:
                raise ApplicationPreparationError('Generation engine is already executing')
            if plan is None or plan is not self._issued:
                raise ApplicationPreparationError('Review the exact execution plan before authorising')
            token = GenerationAuthorisation(plan.plan_id, plan.plan_hash, str(uuid4()))
            self._authorised = token
            return token

    def _applicable(self, plan):
        try:
            snapshot = plan.snapshot
            record = self.applications.get(snapshot.application_id)
            if (record.id != snapshot.application_id or record.storage_key != snapshot.storage_key or
                    record.archived_at is not None):
                return False
            if snapshot.operation is ApplicationOperation.FINALISE:
                return True
            return (vacancy_snapshot_hash(record.vacancy) == snapshot.vacancy_hash and
                    canonical_json(vacancy_context(record)) == snapshot.vacancy_json and
                    (snapshot.matching_status == 'disabled' or _guard_hash(record) == plan.matching_guard))
        except Exception:
            # Never continue spending when authoritative context cannot be verified.
            return False

    def execute(self, plan, authorisation, *, context=TaskContext(),
                progress_callback: Callable[[ApplicationGenerationProgress], None] | None = None):
        with self._lock:
            if (self._running or plan is None or plan is not self._issued or authorisation is None or
                    authorisation is not self._authorised or authorisation.plan_hash != plan.plan_hash):
                raise ApplicationPreparationError('Explicit authorisation of the exact plan is required')
            self._issued = self._authorised = None
            self._running = True
        try:
            if plan.reuse and self._checkpoint_factory is None:
                raise ApplicationPreparationError('Verified reuse requires durable execution')
            checkpoints = self._checkpoint_factory() if self._checkpoint_factory else None
            try:
                return self._execute(plan, context, progress_callback, checkpoints)
            finally:
                if checkpoints is not None:
                    checkpoints.close()
        finally:
            with self._lock:
                self._running = False

    def _execute(self, plan, context, progress_callback, checkpoints=None):
        execution_id = str(uuid4())
        started_at = _now()
        snapshot = plan.snapshot
        outcomes = [StageOutcome(row.stage, row.action) for row in plan.stages]
        artifacts = {}
        issues = []
        provider = None
        state = GenerationState.SUCCEEDED
        reporting = True
        index = 0

        def progress(stage_state, attempt=None):
            nonlocal reporting
            if reporting:
                try:
                    current = outcomes[index]
                    completed = sum(row.artifact is not None for row in outcomes)
                    event = ApplicationGenerationProgress(execution_id, current.stage, _PURPOSES[current.stage],
                        stage_state, current.action, completed, len(outcomes),
                        current.accounting.provider_invocations if attempt is None else attempt, _usage(outcomes), current.issue)
                    context.report_progress(stage_state.value, completed, len(outcomes), current.stage)
                    if progress_callback is not None:
                        progress_callback(event)
                except Exception:
                    reporting = False
                    issues.append('progress_callback_failed')

        def stop_reason():
            if not self._applicable(plan):
                return StageState.NOT_APPLICABLE
            if context.cancellation_requested:
                return StageState.CANCELLED
            return None

        def finish_stop(reason):
            nonlocal state
            outcomes[index] = replace(outcomes[index], state=reason, issue=reason.value)
            state = GenerationState.NOT_APPLICABLE if reason is StageState.NOT_APPLICABLE else GenerationState.CANCELLED
            progress(reason)

        def fail(code, *, local=False):
            nonlocal state
            if checkpoints is not None and checkpoints.failure_code:
                code = checkpoints.failure_code
            accounting = outcomes[index].accounting
            if local:
                accounting = replace(accounting, local_failures=accounting.local_failures + 1)
            outcomes[index] = replace(outcomes[index], state=StageState.FAILED, issue=code, accounting=accounting)
            state = GenerationState.PARTIAL if artifacts else GenerationState.FAILED
            progress(StageState.FAILED)

        def received(usage, error=None, *, response_received=True):
            current = outcomes[index].accounting
            current = replace(current, potentially_sent_requests=current.potentially_sent_requests + 1,
                request_usage=current.request_usage + (AIRequestUsage(response_received, usage, error),),
                expenditure_uncertain=current.expenditure_uncertain or usage.total_tokens is None)
            outcomes[index] = replace(outcomes[index], accounting=current)

        def finish_validation(error):
            accounting = outcomes[index].accounting
            previous = accounting.request_usage[-1]
            updated = replace(previous, error_code=error)
            outcomes[index] = replace(outcomes[index], accounting=replace(accounting,
                request_usage=accounting.request_usage[:-1] + (updated,)))

        def artifact_from(valid, row, dependency_json, input_hash):
            artifact = ApplicationStageArtifact(stage=row.stage, artifact_id=str(uuid4()), content=valid.content,
                output_hash=text_fingerprint(valid.content), contract_version=PROMPT_CONTRACTS[row.stage].version,
                application_id=snapshot.application_id, execution_id=execution_id, plan_hash=plan.plan_hash,
                action=row.action, response_hash=row.response_hash, dependency_json=dependency_json,
                input_hash=input_hash, findings=valid.findings,
                fallback_version=FALLBACK_VERSION if row.action is StageAction.LOCAL_FALLBACK else None)
            artifacts[row.stage] = artifact
            return artifact

        try:
            if checkpoints is not None and not context.cancellation_requested and self._applicable(plan):
                progress(StageState.PERSISTING_SNAPSHOT)
                if not context.cancellation_requested and self._applicable(plan):
                    execution_id = checkpoints.start(plan)
            for index, row in enumerate(plan.stages):
                stage = row.stage
                if reason := stop_reason():
                    finish_stop(reason)
                    break
                progress(StageState.PREPARING)
                if reason := stop_reason():
                    finish_stop(reason)
                    break
                try:
                    original = next(s for s in _sequence(snapshot) if s.stage == stage)
                    upstream = _dependencies(plan, execution_id, stage, artifacts)
                    prepared, dependencies, input_hash = prepare_stage_input(snapshot, original, upstream)
                    outcomes[index] = replace(outcomes[index], dependency_json=dependencies)
                    if row.action is StageAction.REUSED:
                        artifact = checkpoints.reuse(row, dependencies, input_hash)
                        artifacts[stage] = artifact
                        outcomes[index] = replace(outcomes[index], state=StageState.REUSED, artifact=artifact)
                        progress(StageState.REUSED)
                        continue
                    if checkpoints is not None:
                        checkpoints.stage_start(row, dependencies, input_hash)
                    if row.action is StageAction.LOCAL_FALLBACK:
                        valid = validate_response(stage, fallback_content(stage), snapshot, local=True)
                        artifact = artifact_from(valid, row, dependencies, input_hash)
                        outcomes[index] = replace(outcomes[index], state=StageState.LOCAL_FALLBACK, artifact=artifact,
                                                  dependency_json=dependencies)
                        if checkpoints is not None:
                            progress(StageState.PUBLISHING_ARTIFACT)
                            accounting = checkpoints.publish(artifact, outcomes[index].accounting)
                            outcomes[index] = replace(outcomes[index], accounting=accounting)
                        progress(StageState.LOCAL_FALLBACK)
                        continue
                    if provider is None:
                        if reason := stop_reason():
                            finish_stop(reason)
                            break
                        try:
                            provider = self.provider_factory()
                        except Exception:
                            fail('provider_construction_failed', local=True)
                            break
                    if provider is None or not callable(getattr(provider, 'request', None)):
                        fail('provider_construction_failed', local=True)
                        break
                except Exception:
                    fail('local_preparation_failed', local=True)
                    break

                for attempt in range(snapshot.configuration.settings.max_attempts):
                    progress(StageState.REQUEST_STARTING, attempt + 1)
                    if reason := stop_reason():
                        finish_stop(reason)
                        break
                    progress(StageState.AWAITING_RESPONSE, attempt + 1)
                    if reason := stop_reason():
                        finish_stop(reason)
                        break
                    accounting = outcomes[index].accounting
                    if checkpoints is not None:
                        progress(StageState.PERSISTING_REQUEST, attempt + 1)
                        if reason := stop_reason():
                            finish_stop(reason)
                            break
                        checkpoints.request_start(prepared, attempt + 1)
                        if reason := stop_reason():
                            checkpoints.request_return(accounting, False, False, TokenUsage(), 'stopped_before_invocation')
                            finish_stop(reason)
                            break
                    outcomes[index] = replace(outcomes[index], accounting=replace(accounting, logical_starts=1,
                        provider_invocations=accounting.provider_invocations + 1, retries=accounting.retries + int(attempt > 0)))
                    try:
                        if checkpoints is not None:
                            checkpoints.mark_invoked()
                        response = provider.request(snapshot.configuration, prepared)
                        if not isinstance(response, AIProviderResponse) or not isinstance(response.usage, TokenUsage):
                            raise AIProviderError(ProviderErrorKind.INVALID_RESPONSE, response_received=True)
                    except AIProviderError as exc:
                        if exc.request_sent:
                            received(exc.usage, exc.kind.value, response_received=exc.response_received)
                        if checkpoints is not None:
                            checkpoints.request_return(outcomes[index].accounting, exc.request_sent,
                                exc.response_received, exc.usage, exc.kind.value)
                        if reason := stop_reason():
                            finish_stop(reason)
                            break
                        delay = retry_delay(snapshot.configuration.settings, exc, attempt)
                        if delay is None:
                            fail(exc.kind.value)
                            break
                        progress(StageState.RETRY_WAIT)
                        if not wait_for_retry(delay, context, self.sleeper):
                            finish_stop(StageState.CANCELLED)
                            break
                        continue
                    except Exception:
                        # Unknown adapter failures may have sent a request; never retry blindly.
                        received(TokenUsage(), 'unexpected_provider_failure', response_received=False)
                        if checkpoints is not None:
                            checkpoints.request_return(outcomes[index].accounting, True, False, TokenUsage(), 'unexpected_provider_failure')
                        if reason := stop_reason():
                            finish_stop(reason)
                        else:
                            fail('unexpected_provider_failure')
                        break
                    received(response.usage, 'validation_pending')
                    if checkpoints is not None:
                        checkpoints.request_return(outcomes[index].accounting, True, True, response.usage, None, pending_validation=True)
                    progress(StageState.VALIDATING)
                    try:
                        valid = validate_response(stage, response.text, snapshot)
                        artifact = artifact_from(valid, row, dependencies, prepared.input_hash)
                    except (AIResponseError, ApplicationPreparationError, ValueError, TypeError):
                        code = 'invalid_json_response' if prepared.output_category == 'json_object' else 'invalid_latex_response'
                        finish_validation(code)
                        if checkpoints is not None:
                            checkpoints.account(outcomes[index].accounting)
                        if reason := stop_reason():
                            finish_stop(reason)
                        else:
                            fail(code)
                        break
                    finish_validation(None)
                    accounting = outcomes[index].accounting
                    outcomes[index] = replace(outcomes[index], state=StageState.SUCCEEDED, artifact=artifact,
                                              accounting=replace(accounting, validated_outputs=accounting.validated_outputs + 1))
                    if checkpoints is not None:
                        progress(StageState.PUBLISHING_ARTIFACT)
                        accounting = checkpoints.publish(artifact, outcomes[index].accounting)
                        outcomes[index] = replace(outcomes[index], accounting=accounting)
                    # Even a response arriving after cancellation is validated and retained.
                    if reason := stop_reason():
                        finish_stop(reason)
                    else:
                        progress(StageState.SUCCEEDED)
                    break
                if state is not GenerationState.SUCCEEDED:
                    break
            if state is GenerationState.SUCCEEDED and (reason := stop_reason()):
                finish_stop(reason)
        except Exception:
            # Preserve validated partial output even if a callback or local operation fails.
            fail('local_execution_failed', local=True)
        finally:
            if provider is not None:
                try:
                    provider.close()
                except Exception:
                    issues.append('provider_cleanup_failed')
        # Last authoritative applicability check before returning an in-memory result.
        if not self._applicable(plan):
            state = GenerationState.NOT_APPLICABLE
            issues.append('application_context_changed_or_unavailable')
        result = ApplicationGenerationResult(execution_id, plan.plan_hash, snapshot.application_id,
            snapshot.operation, started_at, _now(), canonical_json(plan.manifest()), state, tuple(outcomes), tuple(issues))
        if checkpoints is not None:
            progress(StageState.COMPLETING_RUN)
            if result.state is GenerationState.SUCCEEDED and context.cancellation_requested:
                result = replace(result, state=GenerationState.CANCELLED)
            if not self._applicable(plan):
                result = replace(result, state=GenerationState.NOT_APPLICABLE)
            result = replace(result, issues=tuple(issues))
            result = checkpoints.finish(result)
        return result
