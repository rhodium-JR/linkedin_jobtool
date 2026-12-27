"""Read-only recovery inspection and explicitly authorised local reconciliation."""
from __future__ import annotations

from dataclasses import dataclass, replace
import json
from .ai_application_response import validate_response
from .ai_usage import AIUsageTotals
from .application_artifacts import StorageError, digest, _read, _publish, MAX_METADATA_BYTES
from .application_checkpoints import recover_accounting, verified_artifact
from .application_generation import (StageAccounting, StageStatus, RunStatus, STAGE_TERMINAL, RUN_TERMINAL)
from .ai_application import StageAction


@dataclass(frozen=True)
class RecoveryFinding:
    code: str
    stage: str | None = None
    attempt_id: int | None = None
    recoverable: bool = False


@dataclass(frozen=True)
class RunRecovery:
    run_id: str
    status: RunStatus
    snapshot_available: bool
    active_owner: bool
    findings: tuple[RecoveryFinding, ...]
    usage: AIUsageTotals
    uncertain_expenditure: bool
    recoverable_artifacts: int
    known_artifact_bytes: int


class ApplicationRecoveryService:
    def __init__(self, repository, applications, store):
        self.repository = repository
        self.applications = applications
        self.store = store

    def _intent(self, files, run, stage, snapshot, *, settle=False):
        accounting = StageAccounting.decode(stage.accounting_json)
        final, staging, intent = files.artifact_names(stage.stage)
        if not accounting.publication_hash or digest(_read(files.file(intent), MAX_METADATA_BYTES)) != accounting.publication_hash:
            raise StorageError('Publication intent is absent or not canonically anchored')
        # Never replace an existing destination, even if an intact staging file remains.
        is_staged = not files.file(final).exists()
        artifact = files.load_artifact(run, stage, staging=is_staged)
        valid = validate_response(stage.stage, artifact.content, snapshot, local=artifact.action is StageAction.LOCAL_FALLBACK)
        if valid.content != artifact.content:
            raise StorageError('Recovered content failed validation')
        if settle:
            if is_staged:
                _publish(files.file(staging), files.file(final))
                files.load_artifact(run, stage)
            accounting = recover_accounting(accounting)
            if artifact.action is StageAction.PAID:
                if accounting.validated_outputs != 1:
                    raise StorageError('Publication intent lacks validated response accounting')
                accounting = replace(accounting, persisted_artifacts=1)
            self.repository.transition_stage(stage.id, StageStatus.SUCCEEDED, artifact_ref=f'{run.id}/{final}',
                output_hash=artifact.output_hash, accounting=accounting)
        return artifact, is_staged

    def inspect_run(self, run_id):
        with self.store.ownership(create=False) as available:
            return self._inspect(run_id, active_owner=not available)

    def _storage_matches(self, run, application):
        try:
            plan = json.loads(run.plan_json)['data']
            return (plan.get('storage_root_hash') == self.store.root_hash and
                    plan['inputs']['storage_key'] == application.storage_key)
        except (ValueError, KeyError, TypeError):
            return False

    def _inspect(self, run_id, *, active_owner=False):
        run = self.repository.get_run(run_id)
        application = self.applications.get(run.application_id)
        findings = []
        if not self._storage_matches(run, application):
            findings.append(RecoveryFinding('managed_storage_identity_or_root_mismatch'))
        usage = AIUsageTotals()
        uncertain = False
        count = size = 0
        files = snapshot = None
        try:
            files = self.store.run_files(application, run.id)
            snapshot = files.restore(run)
        except Exception:
            findings.append(RecoveryFinding('snapshot_missing_corrupt_or_unsupported'))
        stages = self.repository.stage_history(run.id)
        if run.status not in RUN_TERMINAL:
            findings.append(RecoveryFinding('active_execution' if active_owner else 'abandoned_run', recoverable=not active_owner))
        for stage in stages:
            try:
                accounting = StageAccounting.decode(stage.accounting_json)
                if any(e.request_hash != stage.input_hash for e in accounting.request_checkpoints):
                    raise StorageError('Request checkpoint fingerprint mismatch')
                accounting = recover_accounting(accounting)
            except Exception:
                findings.append(RecoveryFinding('invalid_accounting_metadata', stage.stage, stage.id))
                uncertain = True
                continue
            for attempt in accounting.request_usage:
                usage = usage.add(attempt)
            uncertain = uncertain or accounting.expenditure_uncertain
            if accounting.request_checkpoints and accounting.request_checkpoints[-1].phase == 'start':
                findings.append(RecoveryFinding('unsettled_request_may_have_been_sent', stage.stage, stage.id))
            if stage.status in {StageStatus.SUCCEEDED, StageStatus.REUSED}:
                try:
                    # A completed stage in an interrupted run is still verifiable
                    # directly; linked reuse is resolved through its original run.
                    if stage.status is StageStatus.SUCCEEDED and snapshot is not None:
                        if files is None: raise StorageError('Missing managed run')
                        artifact, staged = self._intent(files, run, stage, snapshot)
                        if staged:
                            raise StorageError('Terminal artifact is missing')
                    elif stage.status is StageStatus.REUSED:
                        artifact = verified_artifact(self.repository, self.store, application,
                            self.repository.get_stage(stage.reused_attempt_id))
                        if (stage.artifact_ref != self.repository.get_stage(stage.reused_attempt_id).artifact_ref or
                                stage.input_hash != artifact.input_hash or stage.output_hash != artifact.output_hash):
                            raise StorageError('Reused artifact disagrees with source')
                    else:
                        raise StorageError('Missing original snapshot')
                    count += 1
                    size += len(artifact.content.encode('utf-8'))
                except Exception:
                    findings.append(RecoveryFinding('artifact_missing_corrupt_or_unsupported', stage.stage, stage.id))
            elif stage.status is StageStatus.RUNNING and snapshot is not None and accounting.publication_hash:
                try:
                    artifact, staged = self._intent(files, run, stage, snapshot)
                    findings.append(RecoveryFinding('verified_staging' if staged else 'published_unsettled', stage.stage,
                        stage.id, not active_owner))
                    count += 1
                    size += len(artifact.content.encode('utf-8'))
                except Exception:
                    findings.append(RecoveryFinding('publication_conflict', stage.stage, stage.id))
            elif stage.status in STAGE_TERMINAL and accounting.publication_hash:
                findings.append(RecoveryFinding('terminal_unsettled_publication_manual_review', stage.stage, stage.id))
            elif stage.status not in STAGE_TERMINAL:
                findings.append(RecoveryFinding('incomplete_stage', stage.stage, stage.id, not active_owner))
        if files:
            # Unanchored staging/output bytes are never trusted or silently removed.
            anchored = set()
            for stage in stages:
                try:
                    if StageAccounting.decode(stage.accounting_json).publication_hash:
                        anchored.add(stage.stage)
                except Exception:
                    pass
            for item in files.directory.iterdir():
                if item.name.endswith('.tmp') or (item.name.startswith('P') and item.name.endswith(('.stage', '.json', '.tex')) and item.name[:3] not in anchored):
                    findings.append(RecoveryFinding('orphaned_staging_or_artifact'))
        if run.status in RUN_TERMINAL and any(s.status not in STAGE_TERMINAL for s in stages):
            findings.append(RecoveryFinding('terminal_run_has_incomplete_stage'))
        return RunRecovery(run.id, run.status, snapshot is not None, active_owner, tuple(findings), usage, uncertain, count, size)

    def inspect_application(self, application_id):
        """Explicit history/storage inspection, not part of normal progress reporting."""
        application = self.applications.get(application_id)
        runs = self.repository.run_history(application_id)
        with self.store.ownership(create=False) as available:
            reports = tuple(self._inspect(r.id, active_owner=not available) for r in runs)
            findings = []
            try:
                directory = self.store.application_directory(application)
                root = directory / 'runs'
                if root.is_dir():
                    from .application_artifacts import _path_check
                    _path_check(root, directory=True)
                    known = {r.id for r in runs}
                    if any(item.name not in known for item in root.iterdir()):
                        findings.append(RecoveryFinding('orphaned_run_directory'))
                # Restored v4 identity: existing private directories may not have a
                # canonical row. Never adopt based on cosmetic names.
                if self.store.binding is None and self.store.root.is_dir():
                    records = self.applications.list_summaries(include_archived=True)
                    known_keys = {row.application.storage_key for row in records}
                    from .application_folders import ApplicationFolders
                    folders = ApplicationFolders(self.applications, self.store.root, self.store.root)
                    known_names = set()
                    for row in records:
                        binding = folders.binding(row.application.id)
                        if binding and binding.root == self.store.root:
                            known_names.add(binding.directory)
                    if any(p.is_dir() and p.name.split('_')[0] not in known_keys and p.name not in known_names
                           for p in self.store.root.iterdir()):
                        findings.append(RecoveryFinding('unassociated_application_directories'))
            except Exception:
                findings.append(RecoveryFinding('application_storage_identity_conflict'))
            return reports, tuple(findings)

    def reconcile(self, run_id, *, confirmed=False):
        if confirmed is not True:
            return self.inspect_run(run_id)
        candidate = self.repository.get_run(run_id)
        if not self._storage_matches(candidate, self.applications.get(candidate.application_id)):
            return self.inspect_run(run_id)
        with self.store.ownership(create=True) as available:
            if not available:
                return self._inspect(run_id, active_owner=True)
            run = self.repository.get_run(run_id)
            if run.status in RUN_TERMINAL:
                return self._inspect(run_id)
            application = self.applications.get(run.application_id)
            if not self._storage_matches(run, application):
                return self._inspect(run_id)
            inspection = self._inspect(run_id)
            if any(f.code == 'invalid_accounting_metadata' for f in inspection.findings):
                return inspection
            files = snapshot = None
            try:
                files = self.store.run_files(application, run.id)
                snapshot = files.restore(run)
            except Exception:
                pass
            for stage in self.repository.stage_history(run.id):
                if stage.status in STAGE_TERMINAL:
                    continue
                accounting = recover_accounting(StageAccounting.decode(stage.accounting_json))
                if run.status is RunStatus.RUNNING and stage.status is StageStatus.RUNNING and snapshot is not None and accounting.publication_hash:
                    try:
                        self._intent(files, run, stage, snapshot, settle=True)
                        continue
                    except Exception:
                        # Preserve conflicts. If a transaction committed, do not transition it again.
                        if self.repository.get_stage(stage.id).status in STAGE_TERMINAL:
                            continue
                self.repository.transition_stage(stage.id, StageStatus.INTERRUPTED, accounting=accounting,
                    error_code='interrupted_local_execution')
            self.repository.transition_run(run.id, RunStatus.INTERRUPTED, summary={'reconciled': True},
                error_code='interrupted_local_execution')
            return self._inspect(run_id)
