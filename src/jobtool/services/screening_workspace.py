"""Read models and worker operations for the desktop screening workspace."""
from __future__ import annotations

from dataclasses import dataclass, field, replace
from pathlib import Path
import sqlite3
from typing import Callable

from .ai_screening import AIPreflight, AIScreeningMode, AIScreeningOptions, AIScreeningSummary, AIScreeningWorkflow, AIWorkflowIssue, AIWorkflowStatus
from .ai_screening_config import AIScreeningConfig, AIScreeningConfigError, AIScreeningConfigService
from .ai_screening_provider import OpenAIScreeningProvider
from .contracts import TaskContext
from .filter_config import FilterConfigError, FilterConfigService, FilterRuleSet
from .filter_rules import normalise_filter_text
from .filtering import FilteringOptions, FilteringSummary, FilteringWorkflow
from .jobs import SQLiteJobRepository
from .processing_scope import ProcessingScope, ScopeKind, resolve_scope, execution_scope_label
from .screening import (ScreeningAttempt, ScreeningCurrentState, ScreeningJobView, ScreeningService, ScreeningState)
from .tasks import TaskOutcome, TaskState


@dataclass(frozen=True)
class ScreeningReadiness:
    rules: FilterRuleSet | None = field(repr=False)
    ai_config: AIScreeningConfig | None = field(repr=False)
    credentials_available: bool
    rules_source: str
    prompt_source: str
    preferences_source: str
    rules_error: str | None = None
    ai_error: str | None = None
    credentials_error: str | None = None


def _source(root: Path, relative: str) -> str:
    try:
        (root / relative).lstat()
        return f"Personal: {relative}"
    except FileNotFoundError:
        return f"Example: examples/{relative}"
    except OSError:
        return f"Unavailable: {relative}"


def read_screening_readiness(root: Path) -> ScreeningReadiness:
    rules = config = None
    rules_error = ai_error = credentials_error = None
    credentials = False
    try:
        rules = FilterConfigService(root).load()
    except FilterConfigError as exc:
        rules_error = str(exc)
    service = AIScreeningConfigService(root)
    try:
        config = service.load()
    except AIScreeningConfigError as exc:
        ai_error = str(exc)
    try:
        credentials = service.credentials_available()
    except AIScreeningConfigError as exc:
        credentials_error = str(exc)
    return ScreeningReadiness(rules, config, credentials, _source(root, "filters/Basic_filters.py"),
                              _source(root, "prompts/01_Filter_prompt.txt"),
                              _source(root, "prompts/Search_Preferences.txt"), rules_error, ai_error, credentials_error)


@dataclass(frozen=True)
class ScreeningRow:
    job: ScreeningJobView
    needs_basic: bool | None
    awaits_ai: bool | None
    unsuccessful: bool
    outdated_ai: bool | None

    @property
    def job_id(self):
        return self.job.job_id


@dataclass(frozen=True)
class ScreeningOverview:
    active: int
    awaiting_basic: int | None
    basic_rejected: int
    awaiting_ai: int | None
    ai_accepted: int
    ai_rejected: int
    unsuccessful: int
    matching_eligible: int
    outdated_ai: int | None
    review_basic: int | None = None
    review_ai: int | None = None


@dataclass(frozen=True)
class ScreeningWorkspaceData:
    readiness: ScreeningReadiness
    rows: tuple[ScreeningRow, ...]
    overview: ScreeningOverview | None
    database_error: str | None = None
    last_run_label: str = ""


def read_workspace(database: Path, root: Path) -> ScreeningWorkspaceData:
    readiness = read_screening_readiness(root)
    try:
        jobs = ScreeningService(database).list_job_views()
        last_run = resolve_scope(database, ProcessingScope(ScopeKind.LAST_RUN)).label
    except (ValueError, OSError, sqlite3.Error) as exc:
        return ScreeningWorkspaceData(readiness, (), None, f"Canonical database unavailable ({type(exc).__name__})")
    return replace(build_workspace(readiness, jobs), last_run_label=last_run)


def build_workspace(readiness: ScreeningReadiness, jobs: tuple[ScreeningJobView, ...]) -> ScreeningWorkspaceData:
    """Build screening presentation from a caller's consistent read of vacancies."""
    rule_hash = readiness.rules.fingerprint if readiness.rules else None
    ai_config = readiness.ai_config
    ai_hash = ai_config.fingerprint if ai_config else None
    rows = []
    for job in jobs:
        state = job.state
        latest = state.latest_current_attempt
        unsuccessful = (latest is not None and latest.inapplicable_reason is None
                        and latest.state in {ScreeningState.FAILED, ScreeningState.SKIPPED})
        needs_basic = awaits_ai = None
        if rule_hash is not None:
            needs_basic = job.snapshot.version_id is None or not state.deterministic_current(rule_hash)
            awaits_ai = (state.deterministic_current(rule_hash) and not state.archived and not state.has_ai_decision and not state.has_ai_history
                         and state.latest_current_deterministic.state is ScreeningState.BASIC_PASSED
                         and state.state is not ScreeningState.BASIC_REJECTED
                         and all(isinstance(value, str) and normalise_filter_text(value)
                                 for value in (job.snapshot.title, job.snapshot.description)))
        outdated = None
        if ai_config is not None:
            effective = state.effective_attempt
            outdated = (state.has_ai_decision and (effective.provider != ai_config.provider
                        or effective.model != ai_config.model or effective.prompt_hash != ai_hash))
        rows.append(ScreeningRow(job, needs_basic, awaits_ai, unsuccessful, outdated))
    active = [row for row in rows if not row.job.state.archived]
    overview = ScreeningOverview(len(active), sum(row.needs_basic and not row.job.state.has_basic_history for row in active) if rule_hash is not None else None,
        sum(row.job.state.state is ScreeningState.BASIC_REJECTED for row in active),
        sum(row.awaits_ai for row in active) if rule_hash is not None else None,
        sum(row.job.state.state is ScreeningState.AI_ACCEPTED for row in active),
        sum(row.job.state.state is ScreeningState.AI_REJECTED for row in active),
        sum(row.unsuccessful for row in active), sum(row.job.state.matching_eligible for row in active),
        sum(row.outdated_ai for row in active) if ai_config else None,
        sum(row.needs_basic and row.job.state.has_basic_history for row in active) if rule_hash else None,
        sum(row.job.state.has_ai_history and (not row.job.state.has_ai_decision or row.outdated_ai)
            for row in active) if ai_config else None)
    return ScreeningWorkspaceData(readiness, tuple(rows), overview)


@dataclass(frozen=True)
class BasicPhase:
    summary: FilteringSummary
    rules: FilterRuleSet = field(repr=False)
    job_ids: tuple[int, ...] = ()


def run_basic(database: Path, root: Path, options: FilteringOptions, context: TaskContext,
              progress: Callable, *, rules: FilterRuleSet | None = None) -> TaskOutcome[BasicPhase]:
    repository = SQLiteJobRepository(database)
    current_rules = FilterConfigService(root).load()
    if rules is not None and current_rules.fingerprint != rules.fingerprint:
        raise FilterConfigError("Basic rules changed after scope preparation; start again")
    rules = current_rules
    ids = repository.list_active_job_ids() if options.job_ids is None else options.job_ids
    summary = FilteringWorkflow(repository, ScreeningService(database)).run(
        rules, options=replace(options, job_ids=ids), context=context, progress=progress)
    return TaskOutcome(TaskState.CANCELLED if summary.cancelled else TaskState.SUCCEEDED, BasicPhase(summary, rules, ids))


@dataclass(frozen=True)
class PreflightPlan:
    database: Path
    project_root: Path
    scope_label: str
    options: AIScreeningOptions
    rules: FilterRuleSet = field(repr=False)
    config: AIScreeningConfig = field(repr=False)
    preflight: AIPreflight
    credentials_available: bool


class _PlanningOnlyProvider:
    def request(self, _request):
        raise RuntimeError("Preflight cannot make provider requests")


def prepare_preflight(database: Path, root: Path, options: AIScreeningOptions, scope_label: str,
                      context: TaskContext, rules: FilterRuleSet | None = None) -> PreflightPlan:
    context.raise_if_cancelled()
    repository = SQLiteJobRepository(database)
    rules = rules if rules is not None else FilterConfigService(root).load()
    service = AIScreeningConfigService(root)
    config = service.load()
    credentials = service.credentials_available()
    if isinstance(scope_label, ProcessingScope):
        resolved = resolve_scope(database, scope_label)
        scope_label, ids = resolved.label, resolved.ids
    else:
        ids = repository.list_active_job_ids() if options.job_ids is None else options.job_ids
    options = replace(options, job_ids=ids)
    preflight = AIScreeningWorkflow(repository, ScreeningService(database), _PlanningOnlyProvider()).preflight(
        config, rules, options=options, context=context)
    options = replace(options, planned_job_ids=preflight.request_ids)
    return PreflightPlan(database, root, execution_scope_label(scope_label, reassessment=options.mode is not AIScreeningMode.PENDING), options, rules, config, preflight, credentials)


def run_confirmed_ai(plan: PreflightPlan, context: TaskContext, progress: Callable,
                     provider_factory=OpenAIScreeningProvider, *, verification=None) -> TaskOutcome[AIScreeningSummary]:
    repository = SQLiteJobRepository(plan.database)
    screening = ScreeningService(plan.database)
    service = AIScreeningConfigService(plan.project_root)
    context.raise_if_cancelled()
    if (FilterConfigService(plan.project_root).load().fingerprint != plan.rules.fingerprint
            or service.load() != plan.config):
        raise AIScreeningConfigError("Configuration changed after preflight; review a new plan")
    if not service.credentials_available() or not plan.preflight.within_limit:
        raise AIScreeningConfigError("No AI requests started - check credentials and the planned assessment count")
    summary = None
    capture = []
    trusted = verification is not None and provider_factory is OpenAIScreeningProvider
    resolver = verification.capture_resolver(service.resolve_api_key, capture) if trusted else service.resolve_api_key
    try:
        with provider_factory(resolver) as provider:
            summary = AIScreeningWorkflow(repository, screening, provider).run(
                plan.config, plan.rules, options=replace(plan.options, max_assessments=plan.preflight.within_limit), context=context, progress=progress)
    except Exception as exc:
        if summary is None:
            raise
        summary = replace(summary, status=AIWorkflowStatus.FAILED, issues=summary.issues + (
            AIWorkflowIssue(None, "provider_cleanup", f"Provider cleanup failed ({type(exc).__name__})"),))
    if trusted:
        from ..readiness import screening_identity
        verification.record_ai("screening", screening_identity(plan.config), summary,
                               token=capture[-1] if capture else None, trusted=True)
    state = {AIWorkflowStatus.CANCELLED: TaskState.CANCELLED,
             AIWorkflowStatus.FAILED: TaskState.FAILED}.get(summary.status, TaskState.SUCCEEDED)
    return TaskOutcome(state, summary, "AIScreeningFailed" if state is TaskState.FAILED else None,
                       "AI screening did not complete successfully" if state is TaskState.FAILED else None)
