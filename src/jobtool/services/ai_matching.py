"""Read-only frozen matching plans and sequential, guarded paid execution."""
from __future__ import annotations

from dataclasses import dataclass, field, replace
from datetime import datetime, timezone
from enum import Enum
from pathlib import Path
import time
from typing import Callable

from .ai_matching_provider import MatchingProvider
from .ai_matching_response import MATCHING_RESPONSE_CONTRACT_VERSION, parse_matching_response
from .ai_provider import AIProviderError, AIProviderResponse
from .ai_response import AIResponseError
from .ai_usage import AIRequestUsage, AIUsageTotals, TokenUsage
from .ai_workflow_common import AIWorkflowIssue, AIWorkflowStatus, retry_delay, wait_for_retry
from .contracts import TaskContext
from .filter_config import FilterRuleSet
from .filtering import FilteringOptions
from .matching import (
    Freshness, MatchingCurrentState, MatchingFailure, MatchingReadinessReason, MatchingResult,
    MatchingService, MatchingSkip,
)
from .matching_config import MatchingConfigSnapshot, MatchingConfigError
from .screening import ScreeningState
from .tasks import TaskOutcome, TaskState


class MatchingMode(str, Enum):
    PENDING = "pending"
    OUTDATED = "outdated"
    FORCE = "force"


@dataclass(frozen=True)
class MatchingExecutionOptions:
    mode: MatchingMode = MatchingMode.PENDING
    job_ids: tuple[int, ...] | None = None
    max_assessments: int | None = None
    unassessed_only: bool = False

    def __post_init__(self):
        if not isinstance(self.mode, MatchingMode):
            raise TypeError("mode must be a MatchingMode")
        object.__setattr__(self, "job_ids", FilteringOptions(job_ids=self.job_ids).job_ids)
        if self.max_assessments is not None and (type(self.max_assessments) is not int or self.max_assessments < 0):
            raise ValueError("max_assessments must be a non-negative integer or None")


class MatchingSelectionKind(str, Enum):
    REQUEST = "request"
    ALREADY_CURRENT = "already_current"
    EXISTING_NATIVE = "existing_native"
    REVIEW_REQUIRED = "review_required"
    IMPORTED_PRESERVED = "imported_preserved"
    NO_NATIVE_ASSESSMENT = "no_native_assessment"
    NEEDS_DETERMINISTIC = "needs_deterministic"
    NEEDS_AI_SCREENING = "needs_ai_screening"
    EXCLUDED = "excluded"
    UNAVAILABLE = "unavailable"


@dataclass(frozen=True)
class MatchingSelection:
    job_id: int
    kind: MatchingSelectionKind
    reason: str


def _selection(job_id: int, state: MatchingCurrentState | None, mode: MatchingMode, unassessed_only=False) -> MatchingSelection:
    if state is None:
        return MatchingSelection(job_id, MatchingSelectionKind.UNAVAILABLE, "Selected vacancy does not exist")
    if not state.readiness.ready:
        reason = state.readiness.reason
        if reason in {MatchingReadinessReason.DETERMINISTIC_REQUIRED, MatchingReadinessReason.RULES_OUTDATED}:
            kind = MatchingSelectionKind.NEEDS_DETERMINISTIC
        elif reason is MatchingReadinessReason.NO_AI_ACCEPTANCE and state.screening_state is not ScreeningState.AI_REJECTED:
            kind = MatchingSelectionKind.NEEDS_AI_SCREENING
        elif reason is MatchingReadinessReason.BASIC_REJECTED or state.screening_state is ScreeningState.AI_REJECTED:
            kind = MatchingSelectionKind.EXCLUDED
        else:
            kind = MatchingSelectionKind.UNAVAILABLE
        return MatchingSelection(job_id, kind, reason.value)
    if mode is MatchingMode.FORCE:
        return MatchingSelection(job_id, MatchingSelectionKind.REQUEST, "Ready")
    if state.imported_only:
        return MatchingSelection(job_id, MatchingSelectionKind.IMPORTED_PRESERVED, "Imported assessment preserved")
    if unassessed_only and state.pending and (state.latest_native_successful is not None or state.latest_imported_assessment is not None):
        return MatchingSelection(job_id, MatchingSelectionKind.REVIEW_REQUIRED, "Previous assessment preserved; review deliberately")
    if mode is MatchingMode.PENDING and state.pending or mode is MatchingMode.OUTDATED and state.outdated:
        return MatchingSelection(job_id, MatchingSelectionKind.REQUEST, "Ready")
    if state.effective_assessment is None:
        return MatchingSelection(job_id, MatchingSelectionKind.NO_NATIVE_ASSESSMENT, "No applicable native assessment")
    if state.freshness.outdated:
        return MatchingSelection(job_id, MatchingSelectionKind.EXISTING_NATIVE, "Existing native assessment preserved")
    return MatchingSelection(job_id, MatchingSelectionKind.ALREADY_CURRENT, "Applicable current native assessment exists")


@dataclass(frozen=True)
class MatchingPreflight:
    selected: int
    general_eligible: int
    ready: int
    unmatched: int
    existing_native: int
    current_native: int
    outdated_native: int
    outdated_evidence: int
    outdated_instructions: int
    outdated_configuration: int
    imported_only: int
    unknown_provenance: int
    needs_deterministic: int
    needs_ai_screening: int
    excluded: int
    unavailable: int
    eligible_for_mode: int
    planned_assessments: int
    limit_excluded: int
    max_attempts: int
    invocation_ceiling: int
    historical_preserved: int = 0


@dataclass(frozen=True)
class MatchingPlan:
    database_path: Path = field(repr=False)
    config: MatchingConfigSnapshot = field(repr=False)
    rule_fingerprint: str
    options: MatchingExecutionOptions
    selections: tuple[MatchingSelection, ...]
    preflight: MatchingPreflight

    def __post_init__(self):
        if not isinstance(self.config, MatchingConfigSnapshot) or not isinstance(self.options, MatchingExecutionOptions):
            raise TypeError("Matching plan requires immutable configuration and options")
        if (not isinstance(self.selections, tuple) or any(not isinstance(item, MatchingSelection)
                or not isinstance(item.kind, MatchingSelectionKind) for item in self.selections)
                or not isinstance(self.preflight, MatchingPreflight)):
            raise TypeError("Matching plan requires immutable selection and preflight data")
        if not isinstance(self.rule_fingerprint, str) or not self.rule_fingerprint.strip():
            raise ValueError("Matching plan requires an active rule fingerprint")
        ids = self.job_ids
        if ids != tuple(sorted(set(ids))) or self.options.job_ids != ids:
            raise ValueError("Matching plan requires a frozen, ordered vacancy scope")
        eligible = sum(item.kind is MatchingSelectionKind.REQUEST for item in self.selections)
        limit = self.options.max_assessments
        planned = eligible if limit is None else min(eligible, limit)
        if (self.preflight.selected != len(ids) or self.preflight.eligible_for_mode != eligible
                or self.preflight.planned_assessments != planned
                or self.preflight.limit_excluded != eligible - planned
                or self.preflight.max_attempts != self.config.settings.max_attempts
                or self.preflight.invocation_ceiling != planned * self.config.settings.max_attempts):
            raise ValueError("Matching plan expenditure counts disagree with its scope")

    @property
    def job_ids(self) -> tuple[int, ...]:
        return tuple(selection.job_id for selection in self.selections)


@dataclass(frozen=True)
class MatchingCounts:
    logical_assessments: int = 0
    provider_invocations: int = 0
    retries: int = 0
    applicable_successful: int = 0
    superseded_successful: int = 0
    failed: int = 0
    skipped: int = 0
    already_current: int = 0
    imported_preserved: int = 0
    superseded_failed: int = 0
    persisted_assessments: int = 0
    limit_excluded: int = 0
    local_pre_request_failures: int = 0

    @property
    def processed(self) -> int:
        return (self.applicable_successful + self.superseded_successful + self.failed
                + self.skipped + self.already_current + self.imported_preserved)


@dataclass(frozen=True)
class MatchingProgress:
    stage: str
    selected: int
    planned_assessments: int
    counts: MatchingCounts
    usage: AIUsageTotals
    job_id: int | None = None


@dataclass(frozen=True)
class MatchingSummary:
    mode: MatchingMode
    provider: str
    model: str
    evidence_fingerprint: str
    instruction_fingerprint: str
    guidance_fingerprint: str | None
    configuration_fingerprint: str
    response_contract_version: int
    rule_fingerprint: str
    started_at: datetime
    completed_at: datetime
    selected: int
    planned_assessments: int
    counts: MatchingCounts
    usage: AIUsageTotals
    status: AIWorkflowStatus
    issues: tuple[AIWorkflowIssue, ...]

    @property
    def unprocessed(self) -> int:
        return self.selected - self.counts.processed

    @property
    def cancelled(self) -> bool:
        return self.status is AIWorkflowStatus.CANCELLED

    @property
    def limit_reached(self) -> bool:
        return self.status is AIWorkflowStatus.LIMIT_REACHED

    def task_outcome(self) -> TaskOutcome[MatchingSummary]:
        state = {AIWorkflowStatus.CANCELLED: TaskState.CANCELLED,
                 AIWorkflowStatus.FAILED: TaskState.FAILED}.get(self.status, TaskState.SUCCEEDED)
        return TaskOutcome(state, self, "AIMatchingFailed" if state is TaskState.FAILED else None,
                           "AI matching did not complete successfully" if state is TaskState.FAILED else None)


class MatchingWorkflow:
    def __init__(self, matching: MatchingService, provider_factory: Callable[[], MatchingProvider] | None = None,
                 *, sleep: Callable[[float], None] = time.sleep):
        self.matching = matching
        self._provider_factory = provider_factory
        self._sleep = sleep

    def preflight(self, config: MatchingConfigSnapshot, rules: FilterRuleSet, *,
                  options: MatchingExecutionOptions = MatchingExecutionOptions(),
                  context: TaskContext | None = None) -> MatchingPlan:
        """Freeze both selected IDs and the paid candidate population. No provider is created."""
        if (not isinstance(config, MatchingConfigSnapshot) or not isinstance(rules, FilterRuleSet)
                or not isinstance(options, MatchingExecutionOptions)):
            raise TypeError("Matching requires a prepared configuration, validated rules and options")
        if config.response_contract_version != MATCHING_RESPONSE_CONTRACT_VERSION:
            raise MatchingConfigError("Unsupported matching response-contract version")
        if context is not None and not isinstance(context, TaskContext):
            raise TypeError("context must be a TaskContext")
        context = context or TaskContext()
        context.raise_if_cancelled()
        rules_hash = rules.fingerprint
        states = self.matching.list_states(options.job_ids, rule_fingerprint=rules_hash,
                                           provenance=config.provenance, allow_missing=True)
        by_id = {state.job_id: state for state in states}
        ids = options.job_ids if options.job_ids is not None else tuple(
            state.job_id for state in states if state.readiness.reason is not MatchingReadinessReason.ARCHIVED)
        selected_states = tuple(by_id[job_id] for job_id in ids if job_id in by_id)
        general = tuple(state for state in selected_states if state.readiness.general_eligible)
        assessed = tuple(state for state in general if state.effective_assessment is not None)
        outdated = tuple(state for state in assessed if state.freshness.outdated)
        imported = sum(state.imported_only for state in general)
        unknown = sum(state.effective_assessment is None and state.latest_imported_assessment is not None
                      for state in general)
        selections = []
        for index, job_id in enumerate(ids):
            context.raise_if_cancelled()
            context.report_progress("matching_preflight", index, len(ids), "Checking matching readiness")
            selections.append(_selection(job_id, by_id.get(job_id), options.mode, options.unassessed_only))
        context.raise_if_cancelled()
        context.report_progress("matching_preflight", len(ids), len(ids), "Matching preflight complete")
        context.raise_if_cancelled()
        eligible = sum(item.kind is MatchingSelectionKind.REQUEST for item in selections)
        planned = min(eligible, options.max_assessments) if options.max_assessments is not None else eligible
        preflight = MatchingPreflight(
            len(ids), len(general), sum(state.readiness.ready for state in selected_states),
            sum(state.latest_native_successful is None and state.latest_imported_assessment is None for state in general) if options.unassessed_only else len(general) - len(assessed) - imported, len(assessed), len(assessed) - len(outdated), len(outdated),
            sum(state.freshness.evidence is Freshness.OUTDATED for state in assessed),
            sum(state.freshness.instructions is Freshness.OUTDATED for state in assessed),
            sum(state.freshness.configuration is Freshness.OUTDATED for state in assessed),
            imported, unknown,
            sum(not state.deterministic_ready and state.current_version_id is not None
                and state.readiness.reason is not MatchingReadinessReason.ARCHIVED
                and state.screening_state not in {ScreeningState.BASIC_REJECTED, ScreeningState.AI_REJECTED}
                for state in selected_states),
            sum(item.kind is MatchingSelectionKind.NEEDS_AI_SCREENING for item in selections),
            sum(item.kind is MatchingSelectionKind.EXCLUDED for item in selections),
            sum(item.kind is MatchingSelectionKind.UNAVAILABLE for item in selections),
            eligible, planned, eligible - planned, config.settings.max_attempts, planned * config.settings.max_attempts,
            sum(item.kind is MatchingSelectionKind.REVIEW_REQUIRED for item in selections),
        )
        return MatchingPlan(self.matching.database_path.resolve(), config, rules_hash, replace(options, job_ids=ids),
                            tuple(selections), preflight)

    def run(self, plan: MatchingPlan, *, context: TaskContext,
            progress: Callable[[MatchingProgress], None] | None = None) -> MatchingSummary:
        """Execute only the frozen plan with a provider owned and closed by this run."""
        if not isinstance(plan, MatchingPlan) or not isinstance(context, TaskContext):
            raise TypeError("Matching execution requires a confirmed MatchingPlan and TaskContext")
        if self.matching.database_path.resolve() != plan.database_path:
            raise ValueError("Matching plan belongs to another database")
        if plan.config.response_contract_version != MATCHING_RESPONSE_CONTRACT_VERSION:
            raise MatchingConfigError("Unsupported matching response-contract version")
        return _MatchingRun(self, plan, context, progress).execute()

    def _inspect(self, job_id: int, plan: MatchingPlan):
        try:
            candidate = self.matching.inspect_execution(job_id, rule_fingerprint=plan.rule_fingerprint,
                                                        provenance=plan.config.provenance)
        except KeyError:
            return _selection(job_id, None, plan.options.mode, plan.options.unassessed_only), None
        return _selection(job_id, candidate.state, plan.options.mode, plan.options.unassessed_only), candidate


class _MatchingRun:
    """Run-local accounting. The workflow retains no mutable execution state."""
    def __init__(self, workflow: MatchingWorkflow, plan: MatchingPlan, context: TaskContext, progress):
        self.workflow = workflow
        self.plan = plan
        self.context = context
        self.progress = progress
        self.counts = MatchingCounts()
        self.usage = AIUsageTotals()
        self.status = AIWorkflowStatus.COMPLETED
        self.issues = []
        self.provider = None
        self.progress_failed = False

    def _increment(self, **increments):
        self.counts = replace(self.counts, **{key: getattr(self.counts, key) + value for key, value in increments.items()})

    def _issue(self, job_id, category, message):
        self.issues.append(AIWorkflowIssue(job_id, category, message))

    def _emit(self, stage, job_id=None):
        if self.progress_failed:
            return
        try:
            self.context.report_progress(stage, self.counts.processed, self.plan.preflight.selected,
                                         "AI matching execution")
            if self.progress is not None:
                self.progress(MatchingProgress(stage, self.plan.preflight.selected,
                                               self.plan.preflight.planned_assessments, self.counts, self.usage, job_id))
        except Exception:
            self.progress_failed = True
            self.status = AIWorkflowStatus.FAILED
            self._issue(job_id, "progress", "Progress delivery failed")

    def _cancelled(self) -> bool:
        if self.context.cancellation_requested:
            if self.status is not AIWorkflowStatus.FAILED:
                self.status = AIWorkflowStatus.CANCELLED
            return True
        return False

    def _exclude(self, selection: MatchingSelection):
        if selection.kind is MatchingSelectionKind.ALREADY_CURRENT:
            self._increment(already_current=1)
        elif selection.kind is MatchingSelectionKind.IMPORTED_PRESERVED:
            self._increment(imported_preserved=1)
        else:
            self._increment(skipped=1)
            self._issue(selection.job_id, selection.kind.value, selection.reason)

    def execute(self) -> MatchingSummary:
        started = datetime.now(timezone.utc)
        self._emit("matching_selected")
        try:
            if not self.progress_failed and not self._cancelled():
                for selection in self.plan.selections:
                    if self.status in {AIWorkflowStatus.FAILED, AIWorkflowStatus.CANCELLED} or self._cancelled():
                        break
                    prior_counts = self.counts
                    if selection.kind is not MatchingSelectionKind.REQUEST:
                        self._exclude(selection)
                    elif self.counts.logical_assessments >= self.plan.preflight.planned_assessments:
                        self._increment(limit_excluded=1)
                    else:
                        self._assess(selection.job_id)
                    if self.counts.processed != prior_counts.processed:
                        self._emit("matching_job_processed", selection.job_id)
                    elif self.counts.limit_excluded != prior_counts.limit_excluded:
                        self._emit("matching_request_limit", selection.job_id)
        except Exception:
            self.status = AIWorkflowStatus.FAILED
            self._issue(None, "infrastructure", "Matching execution could not continue safely")
        finally:
            if self.provider is not None:
                try:
                    self.provider.close()
                except Exception:
                    self.status = AIWorkflowStatus.FAILED
                    self._issue(None, "provider_cleanup", "Matching provider cleanup failed")
        if self.status is AIWorkflowStatus.COMPLETED and self.counts.limit_excluded:
            self.status = AIWorkflowStatus.LIMIT_REACHED
        self._emit(f"matching_{self.status.value}")
        provenance = self.plan.config.provenance
        return MatchingSummary(self.plan.options.mode, provenance.configuration.provider, provenance.configuration.model,
                               provenance.evidence.fingerprint, provenance.instructions.prompt_fingerprint,
                               provenance.instructions.guidance_fingerprint, provenance.configuration.fingerprint,
                               provenance.configuration.response_contract_version, self.plan.rule_fingerprint, started,
                               datetime.now(timezone.utc), self.plan.preflight.selected, self.plan.preflight.planned_assessments,
                               self.counts, self.usage, self.status, tuple(self.issues))

    def _assess(self, job_id):
        records: list[AIRequestUsage] = []
        result = None
        guard = None
        invocations = 0
        try:
            selection, candidate = self.workflow._inspect(job_id, self.plan)
            if selection.kind is not MatchingSelectionKind.REQUEST:
                self._exclude(selection)
                return
            guard = candidate.guard
            if self._cancelled():
                return
            try:
                request = self.plan.config.prepare_request(candidate.snapshot.title, candidate.snapshot.description)
            except MatchingConfigError:
                self._increment(skipped=1, local_pre_request_failures=1)
                self._issue(job_id, "request_preparation", "Vacancy input cannot be prepared")
                return
            for attempt_index in range(self.plan.preflight.max_attempts):
                if self._cancelled():
                    break
                self._emit("matching_request_starting", job_id)
                if self.progress_failed or self._cancelled():
                    break
                latest_selection, latest_candidate = self.workflow._inspect(job_id, self.plan)
                if latest_selection.kind is not MatchingSelectionKind.REQUEST or latest_candidate.guard != guard:
                    self._issue(job_id, "eligibility_changed", "Vacancy or decision changed before request")
                    if invocations == 0:
                        if latest_selection.kind is not MatchingSelectionKind.REQUEST:
                            self._exclude(latest_selection)
                        else:
                            self._increment(skipped=1)
                    break
                # Construct even the provider only when a paid assessment is imminent.
                if self.provider is None:
                    try:
                        if self.workflow._provider_factory is None:
                            raise ValueError("Provider factory missing")
                        self.provider = self.workflow._provider_factory()
                        if not callable(getattr(self.provider, "request", None)) or not callable(getattr(self.provider, "close", None)):
                            raise ValueError("Provider factory returned an invalid provider")
                    except Exception:
                        self.status = AIWorkflowStatus.FAILED
                        self._issue(job_id, "provider_initialization", "Matching provider could not be initialized")
                        self._increment(failed=1, local_pre_request_failures=1)
                        return
                    latest_selection, latest_candidate = self.workflow._inspect(job_id, self.plan)
                    if latest_selection.kind is not MatchingSelectionKind.REQUEST or latest_candidate.guard != guard:
                        self._issue(job_id, "eligibility_changed", "Vacancy or decision changed during provider initialization")
                        if latest_selection.kind is not MatchingSelectionKind.REQUEST:
                            self._exclude(latest_selection)
                        else:
                            self._increment(skipped=1)
                        break
                if self._cancelled():
                    break
                self._increment(logical_assessments=int(invocations == 0), provider_invocations=1,
                                retries=int(invocations > 0))
                invocations += 1
                result, record, error, fatal = self._invoke(request)
                if record is not None:
                    records.append(record)
                    self.usage = self.usage.add(record)
                if fatal:
                    self.status = AIWorkflowStatus.FAILED
                    break
                delay = retry_delay(self.plan.config.settings, error, attempt_index) if error is not None else None
                if delay is None:
                    break
                if self._cancelled():
                    break
                self._emit("matching_retry_wait", job_id)
                if self.progress_failed:
                    break
                if not wait_for_retry(delay, self.context, self.workflow._sleep):
                    self._cancelled()
                    break
        except Exception:
            self.status = AIWorkflowStatus.FAILED
            self._issue(job_id, "infrastructure", "Matching assessment could not continue safely")
            if invocations == 0:
                self._increment(failed=1, local_pre_request_failures=1)
        if invocations:
            self._persist(guard, result or MatchingSkip("Assessment interrupted"), tuple(records))

    def _invoke(self, request):
        try:
            response = self.provider.request(request)
            if not isinstance(response, AIProviderResponse) or not isinstance(response.usage, TokenUsage):
                raise TypeError("Provider response contract violation")
            try:
                return parse_matching_response(response.text), AIRequestUsage(True, response.usage), None, False
            except AIResponseError as exc:
                return MatchingFailure("invalid_response", str(exc)), AIRequestUsage(True, response.usage, "invalid_response"), None, False
        except AIProviderError as exc:
            record = AIRequestUsage(exc.response_received, exc.usage, exc.kind.value) if exc.request_sent else None
            return MatchingFailure(exc.kind.value, str(exc)), record, exc, exc.fatal
        except Exception:
            # Invocation occurred, but the provider contract cannot establish actual transport or usage.
            return (MatchingFailure("provider_contract", "Unexpected matching provider failure"),
                    AIRequestUsage(False, TokenUsage(), "provider_contract"), None, True)

    def _persist(self, guard, result, records):
        job_id = guard.job_id
        if isinstance(result, MatchingFailure):
            self._issue(job_id, result.error_type, result.error_message)
        try:
            receipt = self.workflow.matching.record_guarded_outcome(guard, result, request_usage=records)
        except Exception:
            self._increment(failed=1)
            self.status = AIWorkflowStatus.FAILED
            self._issue(job_id, "persistence", "Matching assessment could not be saved. Reported usage retained in summary.")
            return
        self._increment(persisted_assessments=1)
        if receipt.superseded:
            self._issue(job_id, "superseded", "Assessment superseded during request and retained in history")
            if isinstance(result, MatchingResult):
                self._increment(superseded_successful=1)
            else:
                self._increment(failed=1, superseded_failed=1)
        elif isinstance(result, MatchingResult):
            self._increment(applicable_successful=1)
        elif isinstance(result, MatchingFailure):
            self._increment(failed=1)
        else:
            self._increment(skipped=1)
