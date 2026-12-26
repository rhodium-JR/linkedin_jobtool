"""Sequential, version-consistent canonical AI screening and advisory preflight."""
from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import datetime, timezone
from enum import Enum
import json
import sqlite3
import time
from typing import Callable

from .ai_screening_config import AIScreeningConfig
from .ai_screening_provider import AIProvider, AIProviderError, AIProviderResponse, AIScreeningRequest
from .ai_screening_response import AIResponseError, parse_screening_response
from .ai_usage import AIRequestUsage, AIUsageTotals, TokenUsage
from .ai_workflow_common import AIWorkflowIssue, AIWorkflowStatus, retry_delay, wait_for_retry
from .contracts import TaskContext
from .filter_config import FilterRuleSet
from .filter_rules import normalise_filter_text
from .filtering import FilteringOptions
from .jobs import ScreeningJobSnapshot, SQLiteJobRepository
from .screening import (
    AIDecision, AIEligibility, AIScreeningResult, ScreeningFailure,
    ScreeningMetadata, ScreeningService, ScreeningSkipped,
)


class AIScreeningMode(str, Enum):
    PENDING = "pending"
    OUTDATED = "outdated"
    FORCE = "force"


@dataclass(frozen=True)
class AIScreeningOptions:
    mode: AIScreeningMode = AIScreeningMode.PENDING
    job_ids: tuple[int, ...] | None = None
    max_assessments: int | None = None
    unassessed_only: bool = False
    planned_job_ids: tuple[int, ...] | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.mode, AIScreeningMode):
            raise TypeError("mode must be an AIScreeningMode")
        object.__setattr__(self, "job_ids", FilteringOptions(job_ids=self.job_ids).job_ids)
        if self.planned_job_ids is not None:
            planned = FilteringOptions(job_ids=self.planned_job_ids).job_ids
            if self.job_ids is None or not set(planned).issubset(self.job_ids):
                raise ValueError("Planned requests must belong to the frozen vacancy scope")
            object.__setattr__(self, "planned_job_ids", planned)
        if self.max_assessments is not None and (type(self.max_assessments) is not int or self.max_assessments < 0):
            raise ValueError("max_assessments must be a non-negative integer or None")


class AISelectionKind(str, Enum):
    REQUEST = "request"
    ALREADY_CURRENT = "already_current"
    REVIEW_REQUIRED = "review_required"
    NO_EXISTING_ASSESSMENT = "no_existing_assessment"
    NEEDS_DETERMINISTIC = "needs_deterministic"
    EXCLUDED = "excluded"
    UNAVAILABLE = "unavailable"


@dataclass(frozen=True)
class AIPreflight:
    selected: int
    eligible: int
    already_assessed: int
    needs_deterministic: int
    excluded: int
    outdated: int
    unavailable: int
    planned_assessments: int
    within_limit: int
    request_ids: tuple[int, ...] = ()
    historical_preserved: int = 0


@dataclass(frozen=True)
class AIScreeningCounts:
    eligible: int = 0
    accepted: int = 0
    rejected: int = 0
    failed: int = 0
    skipped: int = 0
    already_current: int = 0
    historical_only: int = 0
    ai_preserved: int = 0
    logical_assessments: int = 0
    retries: int = 0
    limit_unprocessed: int = 0

    @property
    def processed(self) -> int:
        return self.accepted + self.rejected + self.failed + self.skipped + self.already_current + self.historical_only


@dataclass(frozen=True)
class AIScreeningProgress:
    stage: str
    selected: int
    counts: AIScreeningCounts
    usage: AIUsageTotals
    job_id: int | None = None


@dataclass(frozen=True)
class AIScreeningSummary:
    mode: AIScreeningMode
    provider: str
    model: str
    prompt_fingerprint: str
    rule_fingerprint: str
    started_at: datetime
    completed_at: datetime
    selected: int
    counts: AIScreeningCounts
    usage: AIUsageTotals
    status: AIWorkflowStatus
    issues: tuple[AIWorkflowIssue, ...]
    estimated_cost: float | None = None

    @property
    def cancelled(self) -> bool:
        return self.status is AIWorkflowStatus.CANCELLED

    @property
    def limit_reached(self) -> bool:
        return self.counts.limit_unprocessed > 0


@dataclass(frozen=True)
class _Selection:
    kind: AISelectionKind
    message: str
    snapshot: ScreeningJobSnapshot | None = None
    eligibility: AIEligibility | None = None
    outdated: bool = False

    @property
    def eligible(self) -> bool:
        return self.eligibility is not None and self.eligibility.guard is not None


class AIScreeningWorkflow:
    def __init__(self, repository: SQLiteJobRepository, screening: ScreeningService, provider: AIProvider,
                 *, sleep: Callable[[float], None] = time.sleep):
        if repository.database_path.resolve() != screening.database_path.resolve():
            raise ValueError("AI screening dependencies must target the same canonical database")
        self.repository = repository
        self.screening = screening
        self.provider = provider
        self._sleep = sleep

    def _select_ids(self, config: AIScreeningConfig, rules: FilterRuleSet, options: AIScreeningOptions) -> tuple[int, ...]:
        if not isinstance(config, AIScreeningConfig) or not isinstance(rules, FilterRuleSet) or not isinstance(options, AIScreeningOptions):
            raise TypeError("AI screening requires validated configuration, rules and options")
        return self.repository.list_active_job_ids() if options.job_ids is None else options.job_ids

    def _inspect(self, job_id: int, config: AIScreeningConfig, fingerprint: str, rules_hash: str,
                 mode: AIScreeningMode, unassessed_only=False) -> _Selection:
        snapshot = self.repository.get_screening_snapshot(job_id)
        if snapshot is None:
            return _Selection(AISelectionKind.UNAVAILABLE, "Selected job does not exist")
        if snapshot.archived:
            return _Selection(AISelectionKind.UNAVAILABLE, "Selected job is archived")
        if snapshot.version_id is None:
            return _Selection(AISelectionKind.UNAVAILABLE, "No reliable current vacancy version")
        if any(not isinstance(value, str) or not normalise_filter_text(value)
               for value in (snapshot.title, snapshot.description)):
            return _Selection(AISelectionKind.UNAVAILABLE, "Missing or unusable vacancy title or description")
        eligibility = self.screening.get_ai_eligibility(job_id, snapshot.version_id, rules_hash)
        if eligibility.guard is None:
            return _Selection(AISelectionKind(eligibility.status.value), eligibility.message)
        outdated = False
        if unassessed_only and not eligibility.has_ai_decision and eligibility.has_ai_history:
            return _Selection(AISelectionKind.REVIEW_REQUIRED, "Historical AI assessment preserved; review deliberately", snapshot, eligibility)
        if eligibility.has_ai_decision:
            existing = eligibility.effective_attempt
            outdated = (existing.provider != config.provider or existing.model != config.model
                        or existing.prompt_hash != fingerprint)
            if mode is AIScreeningMode.PENDING or (mode is AIScreeningMode.OUTDATED and not outdated):
                return _Selection(AISelectionKind.ALREADY_CURRENT, "An applicable AI decision already exists", snapshot, eligibility, outdated)
        elif mode is AIScreeningMode.OUTDATED:
            return _Selection(AISelectionKind.NO_EXISTING_ASSESSMENT, "No effective AI decision; use pending mode", snapshot, eligibility)
        return _Selection(AISelectionKind.REQUEST, "Ready", snapshot, eligibility, outdated)

    def preflight(self, config: AIScreeningConfig, rules: FilterRuleSet, *, options: AIScreeningOptions,
                  context: TaskContext | None = None) -> AIPreflight:
        ids = self._select_ids(config, rules, options)
        fingerprint, rules_hash = config.fingerprint, rules.fingerprint
        eligible = assessed = needs = excluded = outdated = unavailable = planned = historical = 0
        request_ids = []
        for index, job_id in enumerate(ids):
            if context is not None:
                context.raise_if_cancelled()
                context.report_progress("ai_preflight", index, len(ids), "Checking eligibility for AI screening")
            item = self._inspect(job_id, config, fingerprint, rules_hash, options.mode, options.unassessed_only)
            eligible += int(item.eligible)
            assessed += int(item.eligible and item.eligibility.has_ai_decision)
            outdated += int(item.outdated)
            historical += int(item.kind is AISelectionKind.REVIEW_REQUIRED)
            needs += int(item.kind is AISelectionKind.NEEDS_DETERMINISTIC)
            excluded += int(item.kind is AISelectionKind.EXCLUDED)
            unavailable += int(item.kind is AISelectionKind.UNAVAILABLE)
            planned += int(item.kind is AISelectionKind.REQUEST)
            if item.kind is AISelectionKind.REQUEST:
                request_ids.append(job_id)
        if context is not None:
            context.raise_if_cancelled()
            context.report_progress("ai_preflight", len(ids), len(ids), "Preflight complete")
        within_limit = planned if options.max_assessments is None else min(planned, options.max_assessments)
        return AIPreflight(len(ids), eligible, assessed, needs, excluded, outdated, unavailable, planned, within_limit, tuple(request_ids), historical)

    def run(self, config: AIScreeningConfig, rules: FilterRuleSet, *, options: AIScreeningOptions,
            context: TaskContext, progress: Callable[[AIScreeningProgress], None] | None = None) -> AIScreeningSummary:
        if not isinstance(context, TaskContext):
            raise TypeError("context must be a TaskContext")
        started = datetime.now(timezone.utc)
        ids = self._select_ids(config, rules, options)
        fingerprint, rules_hash = config.fingerprint, rules.fingerprint
        metadata = ScreeningMetadata(config.provider, config.model, fingerprint)
        counts = AIScreeningCounts()
        usage = AIUsageTotals()
        issues: list[AIWorkflowIssue] = []
        status = AIWorkflowStatus.COMPLETED
        progress_failed = False

        def emit(stage: str, job_id=None) -> None:
            nonlocal status, progress_failed
            if progress_failed:
                return
            message = (f"Job {job_id}: " if job_id is not None else "") + (
                f"Eligible {counts.eligible}, requests {usage.request_attempts}, retries {counts.retries}, "
                f"accepted {counts.accepted}, rejected {counts.rejected}, failed {counts.failed}, "
                f"skipped {counts.skipped}, already assessed {counts.already_current}, historical {counts.historical_only}, "
                f"preserved {counts.ai_preserved}, limit remaining {counts.limit_unprocessed}, "
                f"reported total tokens {usage.total_tokens.total} ({usage.total_tokens.reported_requests} requests)"
            )
            try:
                context.report_progress(stage, counts.processed, len(ids), message)
                if progress is not None:
                    progress(AIScreeningProgress(stage, len(ids), counts, usage, job_id))
            except Exception as exc:
                # Delivery failure is terminal, but completed assessments and
                # available usage must still be returned to the caller.
                progress_failed = True
                status = AIWorkflowStatus.FAILED
                issues.append(AIWorkflowIssue(job_id, "progress", f"Progress delivery failed ({type(exc).__name__})"))

        def issue(job_id, category, message) -> None:
            issues.append(AIWorkflowIssue(job_id, category, message))

        frozen_requests = None if options.planned_job_ids is None else set(options.planned_job_ids)
        emit("ai_selected")
        for job_id in ids:
            if progress_failed:
                break
            if context.cancellation_requested:
                status = AIWorkflowStatus.CANCELLED
                break
            try:
                item = self._inspect(job_id, config, fingerprint, rules_hash, options.mode, options.unassessed_only)
            except (sqlite3.Error, OSError, KeyError, ValueError) as exc:
                issue(job_id, "infrastructure", f"Could not inspect canonical job ({type(exc).__name__})")
                status = AIWorkflowStatus.FAILED
                break
            counts = replace(counts, eligible=counts.eligible + int(item.eligible))
            if item.kind is AISelectionKind.ALREADY_CURRENT:
                counts = replace(counts, already_current=counts.already_current + 1)
                emit("ai_job_processed", job_id)
                continue
            if item.kind is not AISelectionKind.REQUEST:
                issue(job_id, item.kind.value, item.message)
                counts = replace(counts, skipped=counts.skipped + 1)
                emit("ai_job_processed", job_id)
                continue
            if frozen_requests is not None and job_id not in frozen_requests:
                counts = replace(counts, skipped=counts.skipped + 1)
                issue(job_id, "not_authorised", "Not eligible in the confirmed plan")
                emit("ai_job_processed", job_id)
                continue
            if options.max_assessments is not None and counts.logical_assessments >= options.max_assessments:
                counts = replace(counts, limit_unprocessed=counts.limit_unprocessed + 1)
                emit("ai_request_limit", job_id)
                continue

            guard = item.eligibility.guard
            request = AIScreeningRequest(config, json.dumps({"title": item.snapshot.title,
                                                            "description": item.snapshot.description}, ensure_ascii=False))
            request_records: list[AIRequestUsage] = []
            result = None
            fatal = False
            logical_started = False
            for attempt_index in range(config.settings.max_attempts):
                if context.cancellation_requested:
                    status = AIWorkflowStatus.CANCELLED
                    break
                emit("ai_request_starting", job_id)
                if progress_failed:
                    fatal = True
                    break
                if context.cancellation_requested:
                    status = AIWorkflowStatus.CANCELLED
                    break
                # Revalidate immediately before each paid invocation, including retries.
                try:
                    latest = self.screening.get_ai_eligibility(job_id, guard.version_id, rules_hash)
                except (sqlite3.Error, OSError, KeyError, ValueError) as exc:
                    issue(job_id, "infrastructure", f"Could not verify request eligibility ({type(exc).__name__})")
                    status = AIWorkflowStatus.FAILED
                    fatal = True
                    break
                if latest.guard != guard or (options.unassessed_only and latest.has_ai_history):
                    issue(job_id, "eligibility_changed", "Vacancy or decision changed before request")
                    break
                if context.cancellation_requested:
                    status = AIWorkflowStatus.CANCELLED
                    break
                if not logical_started:
                    counts = replace(counts, logical_assessments=counts.logical_assessments + 1)
                    logical_started = True
                error = None
                try:
                    response = self.provider.request(request)
                    if not isinstance(response, AIProviderResponse):
                        raise TypeError("Provider failed to return AIProviderResponse")
                    try:
                        result = parse_screening_response(response.text)
                        record = AIRequestUsage(True, response.usage)
                    except AIResponseError as exc:
                        result = ScreeningFailure("invalid_response", str(exc))
                        record = AIRequestUsage(True, response.usage, "invalid_response")
                except AIProviderError as exc:
                    error = exc
                    result = ScreeningFailure(exc.kind.value, str(exc))
                    record = AIRequestUsage(exc.response_received, exc.usage, exc.kind.value) if exc.request_sent else None
                    fatal = exc.fatal
                except Exception as exc:
                    # A provider contract violation is fatal. Invocation occurred;
                    # whether tokens were consumed cannot be established.
                    result = ScreeningFailure("provider_contract", f"Unexpected provider failure ({type(exc).__name__})")
                    record = AIRequestUsage(False, TokenUsage(), "provider_contract")
                    fatal = True
                if record is not None:
                    counts = replace(counts, retries=counts.retries + int(bool(request_records)))
                    request_records.append(record)
                    usage = usage.add(record)
                # Do not publish a callback between a paid result and its persistence.
                delay = retry_delay(config.settings, error, attempt_index) if error is not None and not fatal else None
                if delay is None:
                    break
                try:
                    emit("ai_retry_wait", job_id)
                    if progress_failed:
                        fatal = True
                        break
                    if not self._wait(delay, context):
                        status = AIWorkflowStatus.CANCELLED
                        break
                except Exception as exc:
                    issue(job_id, "retry_interrupted", f"Retry wait interrupted ({type(exc).__name__})")
                    fatal = True
                    break

            if not logical_started:
                if status in {AIWorkflowStatus.CANCELLED, AIWorkflowStatus.FAILED}:
                    break
                counts = replace(counts, skipped=counts.skipped + 1)
                emit("ai_job_processed", job_id)
                continue
            if result is None:
                result = ScreeningSkipped("Assessment interrupted")
            if isinstance(result, ScreeningFailure):
                issue(job_id, result.error_type, result.error_message)
            try:
                receipt = self.screening.record_ai_evaluation(guard, result, metadata=metadata,
                                                              request_usage=tuple(request_records))
            except Exception as exc:
                # The response may already have incurred charges. Keep its known
                # usage in the failed run summary even though the transaction failed.
                issue(job_id, "persistence", f"Could not persist AI assessment ({type(exc).__name__}); reported usage retained in summary")
                counts = replace(counts, failed=counts.failed + 1)
                status = AIWorkflowStatus.FAILED
                break
            if not receipt.applies_to_current_version:
                outcome = "historical_only"
                issue(job_id, "historical_only", "AI assessment superseded during request; retained in history")
            elif isinstance(result, ScreeningFailure):
                outcome = "failed"
            elif isinstance(result, ScreeningSkipped):
                outcome = "skipped"
            else:
                outcome = "accepted" if result.decision is AIDecision.KEEP else "rejected"
            counts = replace(counts, **{outcome: getattr(counts, outcome) + 1},
                             ai_preserved=counts.ai_preserved + int(receipt.ai_decision_preserved))
            emit("ai_job_processed", job_id)
            if fatal or status is AIWorkflowStatus.FAILED:
                status = AIWorkflowStatus.FAILED
                break
            if context.cancellation_requested or status is AIWorkflowStatus.CANCELLED:
                status = AIWorkflowStatus.CANCELLED
                break

        if status is AIWorkflowStatus.COMPLETED and counts.limit_unprocessed:
            status = AIWorkflowStatus.LIMIT_REACHED
        emit(f"ai_{status.value}")
        return AIScreeningSummary(options.mode, config.provider, config.model, fingerprint, rules_hash,
                                  started, datetime.now(timezone.utc), len(ids), counts, usage, status, tuple(issues))

    def _wait(self, seconds: float, context: TaskContext) -> bool:
        return wait_for_retry(seconds, context, self._sleep)
