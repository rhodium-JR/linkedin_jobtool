"""Durable application-generation entry point and dependency-aware resume preparation."""
from __future__ import annotations

from dataclasses import dataclass, field, replace
from pathlib import Path
from uuid import uuid4

from .ai_application import (ApplicationGenerationEngine, ApplicationExecutionPlan, StageAction, ReuseSelection,
                             _guard_hash, _sequence, prepare_stage_input)
from .ai_application_response import response_contract_hash, validate_response
from .ai_usage import AIUsageTotals
from .application_artifacts import ApplicationArtifactStore, StorageError, snapshot_bytes, digest
from .application_checkpoints import DurableCheckpoints, verified_artifact, recover_accounting, data_value
from .application_config import ApplicationGenerationOptions
from .application_generation import ApplicationGenerationService, RunStatus, StageStatus, StageAccounting, RUN_TERMINAL
from .application_materials import PreparationCheck, ReadinessStatus
from .application_recovery import ApplicationRecoveryService


@dataclass(frozen=True)
class ReuseDecision:
    stage: str
    action: StageAction
    reason: str
    source_attempt_id: int | None = None


@dataclass(frozen=True)
class ResumePreflight:
    source_run_id: str
    source_status: RunStatus
    preparation_mode: str
    decisions: tuple[ReuseDecision, ...]
    plan: ApplicationExecutionPlan | None = field(repr=False)
    issues: tuple[str, ...] = ()
    previous_usage: AIUsageTotals = AIUsageTotals()
    uncertain_expenditure: bool = False
    snapshot_available: bool = False

    @property
    def logical_requests(self):
        return sum(d.action is StageAction.PAID for d in self.decisions)

    @property
    def maximum_attempts(self):
        return self.plan.maximum_attempts if self.plan else None


@dataclass(frozen=True)
class PublishedArtifactReference:
    stage: str
    stage_attempt_id: int
    origin_run_id: str
    artifact_id: str
    output_hash: str
    input_hash: str
    output_category: str
    byte_count: int
    file_path: Path = field(repr=False)


class DurableApplicationGeneration:
    """Production-facing service; the original in-memory engine remains testable."""
    def __init__(self, applications, configuration, output_root=None, *, provider_factory=None, sleeper=None, fault=None, binding=None):
        self.applications = applications
        self.configuration = configuration
        project = Path(configuration.root).absolute()
        root = Path(output_root).absolute() if output_root is not None else project / 'Applications'
        # Never retain snapshots in tracked directories within the project.
        if root.is_relative_to(project) and not root.is_relative_to(project / 'Applications'):
            raise StorageError('Managed snapshots must be under the ignored Applications folder or outside the project')
        self.store = ApplicationArtifactStore(root, binding=binding)
        self.repository = ApplicationGenerationService(applications.database_path)
        self.recovery = ApplicationRecoveryService(self.repository, applications, self.store)
        options = {'provider_factory': provider_factory, 'checkpoint_factory': lambda: DurableCheckpoints(
            self.repository, applications, self.store, fault=fault)}
        if sleeper is not None:
            options['sleeper'] = sleeper
        self.engine = ApplicationGenerationEngine(applications, configuration, **options)

    def preflight(self, application_id, options=ApplicationGenerationOptions(), **kwargs):
        review = self.engine.preflight(application_id, options, **kwargs)
        if review.plan:
            try:
                self.store.application_directory(self.applications.get(application_id))
                snapshot_bytes(review.plan.snapshot)
                plan = replace(review.plan, storage_root_hash=self.store.root_hash)
                self.engine._issue(plan)
                review = replace(review, plan=plan)
            except Exception:
                self.engine._issue(None)
                readiness = replace(review.readiness, checks=review.readiness.checks + (PreparationCheck(
                    'artifact_storage', ReadinessStatus.INVALID, 'Managed private storage is unavailable or conflicts with an existing folder', True),))
                return replace(review, readiness=readiness, plan=None)
        return review

    def authorise(self, plan, *, confirmed=False):
        return self.engine.authorise(plan, confirmed=confirmed)

    def execute(self, plan, authorisation, **kwargs):
        return self.engine.execute(plan, authorisation, **kwargs)

    def _lineage(self, source, application_id):
        runs = []
        seen = set()
        run = source
        while run:
            if run.id in seen or len(seen) >= 128 or run.application_id != application_id or run.status not in RUN_TERMINAL:
                raise StorageError('Invalid or nonterminal resume lineage')
            seen.add(run.id)
            runs.append((run, self.repository.stage_history(run.id)))
            run = self.repository.get_run(run.parent_run_id) if run.parent_run_id else None
        return runs

    def linked_usage(self, run_id):
        source = self.repository.get_run(run_id)
        usage = AIUsageTotals()
        uncertain = False
        for _, stages in self._lineage(source, source.application_id):
            for row in stages:
                accounting = recover_accounting(StageAccounting.decode(row.accounting_json))
                uncertain = uncertain or accounting.expenditure_uncertain
                for item in accounting.request_usage:
                    usage = usage.add(item)
        return usage, uncertain

    def history_usage(self, application_id):
        """Only canonical accounting, never read private file bodies for this summary."""
        usage = AIUsageTotals()
        uncertain = False
        runs = self.repository.run_history(application_id)
        attempts = 0
        for run in runs:
            for row in self.repository.stage_history(run.id):
                attempts += 1
                accounting = recover_accounting(StageAccounting.decode(row.accounting_json))
                uncertain = uncertain or accounting.expenditure_uncertain
                for item in accounting.request_usage:
                    usage = usage.add(item)
        return len(runs), attempts, usage, uncertain

    def artifact_inventory(self, run_id):
        """Verified references for Phase 6E; no document version or approval creation."""
        run = self.repository.get_run(run_id)
        application = self.applications.get(run.application_id)
        references = []
        for stage in self.repository.stage_history(run.id):
            if stage.status not in {StageStatus.SUCCEEDED, StageStatus.REUSED}:
                continue
            artifact = verified_artifact(self.repository, self.store, application, stage)
            files = self.store.run_files(application, artifact.execution_id)
            filename, _, _ = files.artifact_names(artifact.stage)
            references.append(PublishedArtifactReference(artifact.stage, stage.id, artifact.execution_id,
                artifact.artifact_id, artifact.output_hash, artifact.input_hash, artifact.dependency_reference()['output_category'],
                len(artifact.content.encode('utf-8')), files.file(filename)))
        return tuple(references)

    def resume_preflight(self, application_id, source_run_id, *, current_options=None, force_fresh=False, **kwargs):
        """Pure inspection. None uses the retained original inputs; explicit options use current inputs."""
        self.engine._issue(None)
        source = self.repository.get_run(source_run_id)
        if source.application_id != application_id:
            raise StorageError('Resume source does not belong to this application')
        application = self.applications.get(application_id)
        mode = 'original' if current_options is None else 'current'
        issues = []
        original = None
        try:
            original = self.store.run_files(application, source.id).restore(source)
        except Exception:
            issues.append('source_snapshot_missing_corrupt_or_unsupported')
        try:
            lineage = self._lineage(source, application_id)
        except StorageError:
            return ResumePreflight(source.id, source.status, mode, (), None, tuple(issues + ['reconcile_source_run_first']),
                                   snapshot_available=original is not None)
        previous_usage, uncertain = self.linked_usage(source.id)
        snapshot = original
        guard = None
        source_snapshot_hash = None
        if mode == 'original' and original is not None:
            guard = data_value(source.plan_json).get('matching_guard')
            source_snapshot_hash = digest(snapshot_bytes(original))
            # Original input resume cannot silently reinterpret changed response contracts.
            if any(row['response_contract_hash'] != response_contract_hash(row['stage']) for row in data_value(source.plan_json)['stages']):
                snapshot = None
                issues.append('original_response_contract_unsupported')
        elif mode == 'current':
            readiness = self.configuration.inspect(application, current_options, **kwargs)
            snapshot = readiness.snapshot if readiness.local_ready else None
            if snapshot is not None:
                guard = _guard_hash(application) if snapshot.matching_status != 'disabled' else None
            else:
                issues.append('current_inputs_not_ready')
        if snapshot is None or application.archived_at is not None or not snapshot.operation.stages:
            return ResumePreflight(source.id, source.status, mode, (), None, tuple(issues + ['resume_not_ready']), previous_usage, uncertain, original is not None)
        selected = {}
        selections = []
        decisions = []
        rows = []
        for row in _sequence(snapshot):
            reason = 'explicit_fresh_generation' if force_fresh else 'no_compatible_artifact'
            reused = None
            if not force_fresh and all(name in selected for name in row.upstream):
                try:
                    _, deps, input_hash = prepare_stage_input(snapshot, row, tuple(selected[name] for name in row.upstream))
                    for run, stages in lineage:
                        # Nearest explicit source, then nearest linked parent; no unrelated runs.
                        candidates = [s for s in reversed(stages) if s.stage == row.stage and
                                      s.status in {StageStatus.SUCCEEDED, StageStatus.REUSED}]
                        for candidate in candidates:
                            if candidate.input_hash != input_hash:
                                reason = 'stage_input_or_dependency_changed'
                                continue
                            try:
                                artifact = verified_artifact(self.repository, self.store, application, candidate,
                                    snapshot=original if run.id == source.id else None)
                                if (artifact.action is not row.action or artifact.input_hash != input_hash or
                                        artifact.dependency_json != deps or artifact.response_hash != row.response_hash):
                                    reason = 'artifact_contract_incompatible'
                                    continue
                                valid = validate_response(row.stage, artifact.content, snapshot, local=row.action is StageAction.LOCAL_FALLBACK)
                                if valid.content != artifact.content:
                                    raise StorageError('Artifact differs after validation')
                                reused = ReuseSelection(row.stage, candidate.id, artifact.execution_id, artifact.artifact_id,
                                                        artifact.output_hash, artifact.input_hash)
                                selected[row.stage] = artifact
                                break
                            except Exception:
                                reason = 'artifact_missing_corrupt_or_unsupported'
                        if reused:
                            break
                except Exception:
                    reason = 'stage_preparation_incompatible'
            elif not force_fresh:
                reason = 'upstream_requires_regeneration'
            if reused:
                selections.append(reused)
                rows.append(replace(row, action=StageAction.REUSED))
                decisions.append(ReuseDecision(row.stage, StageAction.REUSED, 'verified_compatible', reused.source_attempt_id))
            else:
                rows.append(row)
                decisions.append(ReuseDecision(row.stage, row.action, reason))
        plan = ApplicationExecutionPlan(str(uuid4()), snapshot, tuple(rows), guard, source.id, tuple(selections), source_snapshot_hash, uncertain, self.store.root_hash)
        if mode == 'original':
            provenance = data_value(source.plan_json)
            if provenance.get('annotated_document_id') is not None:
                plan = replace(plan, annotated_document_id=provenance['annotated_document_id'],
                               annotated_document_hash=provenance['annotated_document_hash'])
        if not self.engine._applicable(plan):
            issues.append('application_context_changed')
            plan = None
        elif plan.logical_requests and not self.configuration.provider.credentials_available():
            issues.append('credentials_required_for_new_paid_stages')
            plan = None
        else:
            try:
                self.store.application_directory(application)
                snapshot_bytes(snapshot)
            except Exception:
                issues.append('managed_storage_not_ready')
                plan = None
        self.engine._issue(plan)
        return ResumePreflight(source.id, source.status, mode, tuple(decisions), plan, tuple(issues), previous_usage, uncertain, original is not None)
