"""Authoritative schema-v5 checkpoints, separate from presentation progress."""
from __future__ import annotations

from dataclasses import replace
import json
from uuid import uuid4

from .ai_application import GenerationState, StageState, StageAction, _sequence
from .ai_application_response import validate_response
from .ai_usage import AIRequestUsage, TokenUsage
from .application_artifacts import (ApplicationArtifactStore, StorageError, snapshot_bytes, digest, _read,
                                    _publish, MAX_METADATA_BYTES)
from .application_generation import (ApplicationGenerationService, StageAccounting, RequestCheckpoint,
                                     RunStatus, StageStatus, STAGE_TERMINAL, RUN_TERMINAL)
from .application_prompts import PROMPT_CONTRACTS
from .applications import now
from .candidate_evidence import canonical_json, text_fingerprint


def data_value(encoded):
    return json.loads(encoded)['data']


def recover_accounting(accounting):
    """Settle a known receipt once; a start without receipt stays explicitly uncertain."""
    events = accounting.request_checkpoints
    if not events:
        return accounting
    sent = [event for event in events if event.phase == 'return' and event.request_sent]
    if len(sent) < len(accounting.request_usage):
        raise StorageError('Request accounting history is inconsistent')
    missing = tuple(AIRequestUsage(event.response_received, event.tokens,
        event.error_code or 'validation_interrupted') for event in sent[len(accounting.request_usage):])
    return replace(accounting, request_usage=accounting.request_usage + missing,
        expenditure_uncertain=accounting.expenditure_uncertain or events[-1].phase == 'start' or
                              any(item.tokens.total_tokens is None for item in missing))


def verified_artifact(repository, store, application, source_attempt, *, snapshot=None):
    """Resolve explicit reuse chains to original immutable ownership, never search by filename."""
    source_run = repository.get_run(source_attempt.run_id)
    if source_run.application_id != application.id or source_run.status not in RUN_TERMINAL:
        raise StorageError('Artifact source run is not an owned historical run')
    seen = set()
    attempt = source_attempt
    while attempt.status is StageStatus.REUSED:
        if attempt.id in seen or len(seen) >= 128:
            raise StorageError('Cyclic or excessive reused artifact lineage')
        seen.add(attempt.id)
        source = repository.get_stage(attempt.reused_attempt_id)
        if (source.stage, source.input_hash, source.output_hash, source.artifact_ref, source.contract_version) != (
                attempt.stage, attempt.input_hash, attempt.output_hash, attempt.artifact_ref, attempt.contract_version):
            raise StorageError('Reused artifact lineage disagrees with source')
        attempt = source
    run = repository.get_run(attempt.run_id)
    if attempt.status is not StageStatus.SUCCEEDED or run.application_id != application.id or run.status not in RUN_TERMINAL:
        raise StorageError('Original artifact is not a successful owned stage')
    files = store.run_files(application, run.id)
    if snapshot is None or run.id != source_run.id:
        snapshot = files.restore(run)
    accounting = StageAccounting.decode(attempt.accounting_json)
    _, _, intent = files.artifact_names(attempt.stage)
    if not accounting.publication_hash or digest(_read(files.file(intent), MAX_METADATA_BYTES)) != accounting.publication_hash:
        raise StorageError('Artifact publication intent is unverified')
    artifact = files.load_artifact(run, attempt)
    valid = validate_response(artifact.stage, artifact.content, snapshot, local=artifact.action is StageAction.LOCAL_FALLBACK)
    if valid.content != artifact.content:
        raise StorageError('Artifact no longer satisfies original validation contract')
    return artifact


class DurableCheckpoints:
    def __init__(self, repository, applications, store, *, fault=None):
        self.repository = repository
        self.applications = applications
        self.store = store
        self.fault = fault or (lambda boundary: None)
        self.run = None
        self.files = None
        self.plan = None
        self.stage = None
        self.accounting = StageAccounting()
        self._owner = None
        self.failure_code = None
        self._invoked = False
        self._uncommitted_return = None

    def start(self, plan):
        self.plan = plan
        self.failure_code = 'storage_or_run_creation_failed'
        if plan.storage_root_hash != self.store.root_hash:
            raise StorageError('Confirmed plan belongs to a different storage root')
        self.fault('before_run')
        owner = self.store.ownership()
        acquired = owner.__enter__()
        self._owner = owner
        if not acquired:
            raise StorageError('Another durable generation or reconciliation owns storage')
        application = self.applications.get(plan.snapshot.application_id)
        if application.archived_at is not None or application.storage_key != plan.snapshot.storage_key:
            raise StorageError('Application context changed before durable execution')
        if plan.source_snapshot_hash is not None:
            source_run = self.repository.get_run(plan.source_run_id)
            restored = self.store.run_files(application, source_run.id).restore(source_run)
            if digest(snapshot_bytes(restored)) != plan.source_snapshot_hash or snapshot_bytes(restored) != snapshot_bytes(plan.snapshot):
                raise StorageError('Confirmed original snapshot changed')
        for selected in plan.reuse:
            artifact = verified_artifact(self.repository, self.store, application,
                                         self.repository.get_stage(selected.source_attempt_id))
            if (artifact.artifact_id != selected.artifact_id or artifact.output_hash != selected.output_hash or
                    artifact.execution_id != selected.origin_run_id or artifact.input_hash != selected.input_hash):
                raise StorageError('Confirmed reuse changed; review a new plan')
        # Verify the storage identity and serialise before creating canonical history.
        self.store.application_directory(application)
        data = snapshot_bytes(plan.snapshot)
        snapshot_hash = digest(data)
        self.run = self.repository.create_run(application.id, plan.snapshot.operation.mode,
            plan={**plan.manifest(), 'snapshot_hash': snapshot_hash}, parent_run_id=plan.source_run_id)
        self.fault('after_run')
        self.failure_code = 'snapshot_publication_failed'
        self.files = self.store.run_files(application, self.run.id, create=True)
        self.fault('before_snapshot')
        self.files.publish_snapshot(plan, plan.source_run_id, data, snapshot_hash)
        self.fault('after_snapshot')
        # Independently re-read the exact frozen bytes before allowing paid work.
        self.files.restore(self.run)
        self.run = self.repository.transition_run(self.run.id, RunStatus.RUNNING)
        self.failure_code = None
        return self.run.id

    def stage_start(self, row, dependencies, input_hash):
        self.failure_code = 'stage_creation_failed'
        self.fault('before_stage')
        self.stage = self.repository.create_stage(self.run.id, row.stage, dependencies=json.loads(dependencies),
            input_hash=input_hash, contract_version=PROMPT_CONTRACTS[row.stage].version)
        self.accounting = StageAccounting()
        self.fault('after_stage')
        self.stage = self.repository.transition_stage(self.stage.id, StageStatus.RUNNING)
        self.failure_code = None

    def _record(self, accounting):
        self.stage = self.repository.record_stage_accounting(self.stage.id, accounting)
        self.accounting = accounting

    def request_start(self, prepared, attempt):
        self.failure_code = 'request_checkpoint_failed'
        self._invoked = False
        self._uncommitted_return = None
        self.fault('before_request_checkpoint')
        if attempt != len(self.accounting.request_checkpoints) // 2 + 1 or len(self.accounting.request_checkpoints) % 2:
            raise StorageError('Provider attempt checkpoint out of order')
        event = RequestCheckpoint(attempt, prepared.input_hash, now(), 'start')
        self._record(replace(self.accounting, request_checkpoints=self.accounting.request_checkpoints + (event,)))
        self.fault('after_request_checkpoint')
        self.failure_code = None

    def mark_invoked(self):
        self._invoked = True

    def request_return(self, accounting, sent, received, tokens, error, *, pending_validation=False):
        self.failure_code = 'request_settlement_failed'
        pending = self.accounting.request_checkpoints[-1]
        if pending.phase != 'start':
            raise StorageError('Provider attempt already settled')
        event = RequestCheckpoint(pending.attempt, pending.request_hash, now(), 'return', sent, received, tokens, error)
        # Receipt event retains exact usage while final validation accounting remains append-only.
        usage = accounting.request_usage[:-1] if pending_validation else accounting.request_usage
        settled = replace(accounting, request_checkpoints=self.accounting.request_checkpoints + (event,), request_usage=usage,
            publication_hash=self.accounting.publication_hash)
        self._uncommitted_return = settled
        self.fault('after_provider_return')
        self.fault('before_usage_settlement')
        self._record(settled)
        self.fault('after_usage_settlement')
        self._uncommitted_return = None
        self.failure_code = None

    def account(self, accounting):
        self.failure_code = 'validation_accounting_failed'
        accounting = replace(accounting, request_checkpoints=self.accounting.request_checkpoints,
            publication_hash=self.accounting.publication_hash)
        self._record(accounting)
        self.failure_code = None
        return accounting

    def publish(self, artifact, accounting):
        # Commit final validation/usage before publication. A later fault never repeats AI work.
        accounting = self.account(accounting)
        self.failure_code = 'artifact_staging_failed'
        self.fault('after_validation')
        self.fault('before_artifact_staging')
        final, staging = self.files.stage_artifact(artifact, self.stage.id)
        self.fault('after_artifact_staging')
        _, _, intent = self.files.artifact_names(artifact.stage)
        intent_hash = digest(_read(self.files.file(intent), MAX_METADATA_BYTES))
        accounting = replace(accounting, publication_hash=intent_hash)
        self._record(accounting)
        self.failure_code = 'artifact_publication_failed'
        self.fault('after_publication_intent')
        _publish(self.files.file(staging), self.files.file(final))
        self.fault('after_artifact_publication')
        self.files.load_artifact(self.run, self.stage)
        if artifact.action is StageAction.PAID:
            accounting = replace(accounting, persisted_artifacts=1)
        self.failure_code = 'stage_settlement_failed'
        self.fault('before_stage_settlement')
        self.stage = self.repository.transition_stage(self.stage.id, StageStatus.SUCCEEDED,
            artifact_ref=f'{self.run.id}/{final}', output_hash=artifact.output_hash, accounting=accounting)
        self.accounting = accounting
        self.fault('after_stage_settlement')
        self.failure_code = None
        return accounting

    def reuse(self, row, dependencies, input_hash):
        self.failure_code = 'confirmed_reuse_unavailable'
        selection = next(r for r in self.plan.reuse if r.stage == row.stage)
        application = self.applications.get(self.plan.snapshot.application_id)
        source = self.repository.get_stage(selection.source_attempt_id)
        artifact = verified_artifact(self.repository, self.store, application, source)
        if (artifact.artifact_id != selection.artifact_id or artifact.execution_id != selection.origin_run_id or
                artifact.output_hash != selection.output_hash or artifact.input_hash != input_hash or input_hash != selection.input_hash or
                artifact.dependency_json != dependencies):
            raise StorageError('Confirmed reused artifact changed; review a new plan')
        valid = validate_response(row.stage, artifact.content, self.plan.snapshot, local=artifact.action is StageAction.LOCAL_FALLBACK)
        if valid.content != artifact.content:
            raise StorageError('Reused artifact validation failed')
        self.stage = self.repository.create_stage(self.run.id, row.stage, dependencies=json.loads(dependencies),
            input_hash=input_hash, contract_version=PROMPT_CONTRACTS[row.stage].version)
        self.accounting = StageAccounting()
        self.stage = self.repository.transition_stage(self.stage.id, StageStatus.REUSED,
            reused_attempt_id=source.id, accounting=self.accounting)
        self.failure_code = None
        return artifact

    def finish(self, result):
        if self.run is None:
            return result
        # An interruption after publication intent must remain recoverable; never
        # turn it into an unrecoverable terminal failure merely because a callback failed.
        try:
            run = self.repository.get_run(self.run.id)
            if run.status in RUN_TERMINAL:
                return result
            stages = self.repository.stage_history(run.id)
            if any(row.status is StageStatus.RUNNING and StageAccounting.decode(row.accounting_json).publication_hash for row in stages):
                return replace(result, state=GenerationState.PARTIAL if result.artifacts else GenerationState.FAILED,
                    issues=result.issues + ('publication_reconciliation_required',))
            for row in stages:
                if row.status in STAGE_TERMINAL:
                    continue
                accounting = StageAccounting.decode(row.accounting_json)
                # Ordinary local failures can still settle an already returned
                # receipt; a genuine process interruption has no such memory.
                if self.stage is not None and row.id == self.stage.id and row.status is StageStatus.RUNNING and accounting.request_checkpoints and accounting.request_checkpoints[-1].phase == 'start':
                    if self._uncommitted_return is not None:
                        accounting = self._uncommitted_return
                        self.repository.record_stage_accounting(row.id, accounting)
                    elif not self._invoked:
                        pending = accounting.request_checkpoints[-1]
                        event = RequestCheckpoint(pending.attempt, pending.request_hash, now(), 'return', False, False,
                            TokenUsage(), 'stopped_before_invocation')
                        accounting = replace(accounting, request_checkpoints=accounting.request_checkpoints + (event,))
                        self.repository.record_stage_accounting(row.id, accounting)
                accounting = recover_accounting(accounting)
                outcome = next((o for o in result.stages if o.stage == row.stage), None)
                if outcome is not None:
                    accounting = replace(accounting, local_failures=max(accounting.local_failures, outcome.accounting.local_failures))
                checkpoints = accounting.request_checkpoints
                unsettled = bool(checkpoints and checkpoints[-1].phase == 'start')
                status = (StageStatus.INTERRUPTED if unsettled else StageStatus.CANCELLED
                    if result.state is GenerationState.CANCELLED else StageStatus.FAILED)
                issue = outcome.issue if outcome is not None else None
                self.repository.transition_stage(row.id, status, accounting=accounting,
                    error_code='request_outcome_uncertain' if unsettled else issue or 'execution_stopped')
            stages = self.repository.stage_history(run.id)
            complete = len(stages) == len(self.plan.stages) and all(s.status in {StageStatus.SUCCEEDED, StageStatus.REUSED} for s in stages)
            has_output = any(s.status in {StageStatus.SUCCEEDED, StageStatus.REUSED} for s in stages)
            if any(s.status is StageStatus.INTERRUPTED for s in stages):
                status = RunStatus.INTERRUPTED
            elif result.state is GenerationState.CANCELLED:
                status = RunStatus.CANCELLED
            elif result.state is GenerationState.SUCCEEDED and complete:
                status = RunStatus.SUCCEEDED
            else:
                status = RunStatus.PARTIAL if has_output else RunStatus.FAILED
            # The compact canonical summary is independent of provisional in-memory artifacts.
            self.fault('before_run_settlement')
            self.run = self.repository.transition_run(run.id, status, summary={'execution_id': run.id,
                'plan_hash': self.plan.plan_hash, 'state': result.state.value, 'applicable': result.applicable,
                'completed_stages': sum(s.status in {StageStatus.SUCCEEDED, StageStatus.REUSED} for s in stages),
                'planned_stages': len(self.plan.stages)}, error_code=None if status is RunStatus.SUCCEEDED else
                    'application_context_changed' if not result.applicable else 'execution_stopped')
            updated = tuple(replace(outcome, accounting=StageAccounting.decode(next(s for s in stages if s.stage == outcome.stage).accounting_json))
                            if any(s.stage == outcome.stage for s in stages) else outcome for outcome in result.stages)
            state = result.state
            if state is not GenerationState.NOT_APPLICABLE and status is RunStatus.FAILED:
                state = GenerationState.FAILED
            elif state is GenerationState.SUCCEEDED and status is not RunStatus.SUCCEEDED:
                state = GenerationState.PARTIAL if has_output else GenerationState.FAILED
            return replace(result, execution_id=run.id, stages=updated, durable=True,
                state=state)
        except Exception:
            return replace(result, state=GenerationState.PARTIAL if result.artifacts else GenerationState.FAILED,
                           issues=result.issues + ('durable_run_settlement_failed',), durable=False)

    def close(self):
        if self._owner is not None:
            self._owner.__exit__(None, None, None)
            self._owner = None
