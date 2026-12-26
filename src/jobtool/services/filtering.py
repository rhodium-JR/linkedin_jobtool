"""Local deterministic screening of canonical job snapshots."""
from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import datetime, timezone
from enum import Enum
import re
from typing import Callable

from .contracts import TaskContext
from .filter_config import FilterConfigService, FilterRuleSet
from .filter_rules import evaluate_basic_filters, normalise_filter_text
from .jobs import ScreeningJobSnapshot, SQLiteJobRepository
from .screening import (
    DeterministicScreeningResult, ScreeningFailure, ScreeningMetadata,
    ScreeningService, ScreeningSkipped, ScreeningState,
)


class FilteringMode(str, Enum):
    PENDING = "pending"
    FORCE = "force"


@dataclass(frozen=True)
class FilteringOptions:
    mode: FilteringMode = FilteringMode.PENDING
    job_ids: tuple[int, ...] | None = None
    unassessed_only: bool = False

    def __post_init__(self) -> None:
        if not isinstance(self.mode, FilteringMode):
            raise TypeError("mode must be a FilteringMode")
        if self.job_ids is not None:
            if not isinstance(self.job_ids, (list, tuple)) or any(
                type(job_id) is not int or job_id < 1 for job_id in self.job_ids
            ):
                raise ValueError("job_ids must contain positive canonical integer IDs")
            if len(set(self.job_ids)) != len(self.job_ids):
                raise ValueError("job_ids must be unique")
            object.__setattr__(self, "job_ids", tuple(sorted(self.job_ids)))


class FilteringIssueKind(str, Enum):
    MISSING_JOB = "missing_job"
    ARCHIVED_JOB = "archived_job"
    INVALID_INPUT = "invalid_input"
    MISSING_VERSION = "missing_version"
    EVALUATION_FAILED = "evaluation_failed"
    HISTORICAL_ONLY = "historical_only"


@dataclass(frozen=True)
class FilteringIssue:
    job_id: int
    kind: FilteringIssueKind
    message: str


@dataclass(frozen=True)
class FilteringCounts:
    """Six mutually exclusive outcomes; evaluated and AI preserved overlap them."""

    passed: int = 0
    rejected: int = 0
    skipped: int = 0
    failed: int = 0
    already_current: int = 0
    historical_only: int = 0
    evaluated: int = 0
    ai_preserved: int = 0

    @property
    def processed(self) -> int:
        return self.passed + self.rejected + self.skipped + self.failed + self.already_current + self.historical_only


class FilteringStage(str, Enum):
    SELECTED = "filtering_selected"
    JOB_STARTED = "filtering_job_started"
    JOB_PROCESSED = "filtering_job_processed"
    COMPLETED = "filtering_completed"
    CANCELLED = "filtering_cancelled"


@dataclass(frozen=True)
class FilteringProgress:
    stage: FilteringStage
    selected: int
    counts: FilteringCounts
    job_id: int | None = None


@dataclass(frozen=True)
class FilteringSummary:
    mode: FilteringMode
    rule_fingerprint: str
    started_at: datetime
    completed_at: datetime
    selected: int
    counts: FilteringCounts
    cancelled: bool
    issues: tuple[FilteringIssue, ...]


class FilteringWorkflow:
    """Evaluate one immutable rule set against independently read job snapshots."""

    def __init__(self, repository: SQLiteJobRepository, screening: ScreeningService):
        if repository.database_path.resolve() != screening.database_path.resolve():
            raise ValueError("Filtering repository and screening service must use the same canonical database")
        self.repository = repository
        self.screening = screening

    def run_configured(self, config: FilterConfigService, *, options: FilteringOptions,
                       context: TaskContext, progress: Callable[[FilteringProgress], None] | None = None) -> FilteringSummary:
        """Resolve and validate active configuration once before selecting jobs."""
        return self.run(config.load(), options=options, context=context, progress=progress)

    def run(self, rules: FilterRuleSet, *, options: FilteringOptions,
            context: TaskContext, progress: Callable[[FilteringProgress], None] | None = None) -> FilteringSummary:
        if not isinstance(rules, FilterRuleSet):
            raise TypeError("rules must be a validated FilterRuleSet")
        if not isinstance(options, FilteringOptions) or not isinstance(context, TaskContext):
            raise TypeError("options and context must be FilteringOptions and TaskContext")
        started = datetime.now(timezone.utc)
        fingerprint = rules.fingerprint
        metadata = ScreeningMetadata(prompt_hash=fingerprint)
        selected = self.repository.list_active_job_ids() if options.job_ids is None else options.job_ids
        counts = FilteringCounts()
        issues: list[FilteringIssue] = []

        def emit(stage: FilteringStage, job_id: int | None = None) -> None:
            item = FilteringProgress(stage, len(selected), counts, job_id)
            message = (f"Job {job_id}: " if job_id is not None else "") + (
                f"Evaluated {counts.evaluated}, passed {counts.passed}, rejected {counts.rejected}, skipped {counts.skipped}, "
                f"failed {counts.failed}, already current {counts.already_current}, "
                f"historical {counts.historical_only}, AI preserved {counts.ai_preserved}"
            )
            context.report_progress(stage.value, counts.processed, len(selected), message)
            if progress is not None:
                progress(item)

        emit(FilteringStage.SELECTED)
        cancelled = False
        for job_id in selected:
            if context.cancellation_requested:
                cancelled = True
                break
            emit(FilteringStage.JOB_STARTED, job_id)
            if context.cancellation_requested:
                cancelled = True
                break
            snapshot = self.repository.get_screening_snapshot(job_id)
            if snapshot is None or snapshot.archived:
                kind = FilteringIssueKind.MISSING_JOB if snapshot is None else FilteringIssueKind.ARCHIVED_JOB
                issues.append(FilteringIssue(job_id, kind, "Selected job is unavailable or archived"))
                counts = replace(counts, skipped=counts.skipped + 1)
            elif self._already_current(snapshot, options, fingerprint):
                counts = replace(counts, already_current=counts.already_current + 1)
            else:
                result, evaluated, issue = self._evaluate(snapshot, rules)
                if issue is not None:
                    issues.append(issue)
                receipt = self.screening.record_deterministic_evaluation(
                    job_id, result, input_version_id=snapshot.version_id, metadata=metadata,
                )
                if snapshot.version_id is not None and not receipt.applies_to_current_version:
                    outcome = "historical_only"
                    issues.append(FilteringIssue(job_id, FilteringIssueKind.HISTORICAL_ONLY,
                                                 "Job version changed during filtering; result retained in history"))
                elif isinstance(result, ScreeningSkipped):
                    outcome = "skipped"
                elif isinstance(result, ScreeningFailure):
                    outcome = "failed"
                else:
                    outcome = "passed" if result.passed else "rejected"
                counts = replace(counts, **{outcome: getattr(counts, outcome) + 1},
                                 evaluated=counts.evaluated + int(evaluated),
                                 ai_preserved=counts.ai_preserved + int(receipt.ai_decision_preserved))
            emit(FilteringStage.JOB_PROCESSED, job_id)

        # A request observed after the final job has completed does not turn a
        # fully processed batch into a cancelled partial run.
        emit(FilteringStage.CANCELLED if cancelled else FilteringStage.COMPLETED)
        return FilteringSummary(options.mode, fingerprint, started, datetime.now(timezone.utc),
                                len(selected), counts, cancelled, tuple(issues))

    def _already_current(self, snapshot: ScreeningJobSnapshot, options: FilteringOptions, fingerprint: str) -> bool:
        if options.unassessed_only and self.screening.get_current_state(snapshot.job_id).has_basic_history:
            return True
        if options.mode is FilteringMode.FORCE or snapshot.version_id is None:
            return False
        attempt = self.screening.get_latest_deterministic_attempt(snapshot.job_id, snapshot.version_id)
        return (attempt is not None and attempt.prompt_hash == fingerprint
                and attempt.state in {ScreeningState.BASIC_PASSED, ScreeningState.BASIC_REJECTED})

    @staticmethod
    def _evaluate(snapshot: ScreeningJobSnapshot, rules: FilterRuleSet) -> tuple[
        DeterministicScreeningResult | ScreeningSkipped | ScreeningFailure, bool, FilteringIssue | None
    ]:
        if snapshot.version_id is None:
            message = "No reliable current job-version association"
            return ScreeningSkipped(message), False, FilteringIssue(snapshot.job_id, FilteringIssueKind.MISSING_VERSION, message)
        fields = {field: getattr(snapshot, field) for field in ("title", "description", "location", "company")}
        invalid = [field for field, value in fields.items()
                   if value is not None and not isinstance(value, str)]
        missing = [field for field in ("title", "description")
                   if field not in invalid and not normalise_filter_text(fields[field])]
        if invalid or missing:
            message = "Missing or invalid job fields: " + ", ".join(invalid + missing)
            return ScreeningSkipped(message), False, FilteringIssue(snapshot.job_id, FilteringIssueKind.INVALID_INPUT, message)
        try:
            reason = evaluate_basic_filters(fields, rules.title, rules.description, rules.location, rules.company)
            result = DeterministicScreeningResult(reason is None, reason)
        except (ValueError, re.error) as exc:
            # Only data/evaluation errors are recoverable per job. Persistence,
            # programming and callback failures propagate to the task runner.
            message = "Deterministic rule evaluation failed"
            return (ScreeningFailure(type(exc).__name__, message), True,
                    FilteringIssue(snapshot.job_id, FilteringIssueKind.EVALUATION_FAILED, message))
        return result, True, None
