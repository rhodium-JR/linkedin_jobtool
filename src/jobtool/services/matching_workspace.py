"""Read models and worker operations for the desktop matching workspace."""
from __future__ import annotations

from dataclasses import dataclass, field, replace
from pathlib import Path
import sqlite3
from typing import Callable

from .ai_matching import MatchingExecutionOptions, MatchingMode, MatchingPlan, MatchingWorkflow
from .ai_matching_provider import OpenAIMatchingProvider
from .contracts import TaskContext
from .filter_config import FilterConfigService
from .matching import (Freshness, ImportedMatchingResult, MatchingApplicability, MatchingAttempt,
                       MatchingCurrentState, MatchingOrigin, MatchingReadinessReason, MatchingResult,
                       MatchingService, MatchingStatus)
from .matching_config import (MatchingConfigError, MatchingConfigService, MatchingConfigurationReadiness,
                              MatchingOptions)
from .screening import ScreeningJobView
from .processing_scope import ProcessingScope, ScopeKind, resolve_scope, execution_scope_label
from .screening_workspace import ScreeningWorkspaceData, build_workspace, read_screening_readiness


READINESS_LABELS = {
    MatchingReadinessReason.READY: "Ready (local)",
    MatchingReadinessReason.ARCHIVED: "Archived",
    MatchingReadinessReason.NO_AI_ACCEPTANCE: "Needs AI acceptance",
    MatchingReadinessReason.VERSION_UNAVAILABLE: "Version unavailable",
    MatchingReadinessReason.BASIC_REJECTED: "Basic rejected",
    MatchingReadinessReason.DETERMINISTIC_REQUIRED: "Needs basic filtering",
    MatchingReadinessReason.RULES_OUTDATED: "Needs current basic rules",
    MatchingReadinessReason.REQUIRED_DATA_MISSING: "Vacancy data missing",
    MatchingReadinessReason.PROVENANCE_UNAVAILABLE: "Matching configuration unavailable",
}
ASSESSMENT_LABELS = ("Current native", "Outdated native", "Native freshness unknown", "Matched (imported)", "Imported assessment",
                     "Historical native", "Historical imported", "Current version, ineligible", "Superseded",
                     "Failed", "Skipped", "No assessment")
FRESHNESS_LABELS = ("Current", "Outdated", "Unknown", "Historical", "Not applicable")


def freshness_label(state: MatchingCurrentState) -> str:
    if state.freshness.outdated:
        return "Outdated"
    if all(value is Freshness.CURRENT for value in (state.freshness.evidence, state.freshness.instructions,
                                                    state.freshness.configuration)):
        return "Current"
    return "Unknown"


def attempt_status(attempt: MatchingAttempt) -> str:
    if isinstance(attempt.result, ImportedMatchingResult) and attempt.result.legacy_status:
        return f"Imported · {attempt.result.legacy_status}"
    return attempt.status.value.replace("_", " ").capitalize()


def applicability_label(state: MatchingCurrentState, attempt: MatchingAttempt) -> str:
    applicability = state.applicability(attempt)
    if (applicability is MatchingApplicability.HISTORICAL and attempt.input_version_id is not None
            and attempt.input_version_id == state.current_version_id):
        return "Earlier assessment, current vacancy version"
    return {
        MatchingApplicability.EFFECTIVE: "Effective native",
        MatchingApplicability.CURRENT_VERSION: "Current version, ineligible",
        MatchingApplicability.HISTORICAL: "Historical vacancy version",
        MatchingApplicability.IMPORTED_UNVERIFIED: "Imported assessment; original inputs unknown",
        MatchingApplicability.UNSUCCESSFUL: "Unsuccessful attempt",
        MatchingApplicability.SUPERSEDED: "Superseded, history only",
    }[applicability]


@dataclass(frozen=True)
class MatchingDisplay:
    attempt: MatchingAttempt | None
    score: int | None
    score_text: str
    level: str
    status: str
    freshness: str
    origin: str
    date: str
    latest: str
    latest_unsuccessful: bool


def display_assessment(state: MatchingCurrentState) -> MatchingDisplay:
    """Use authoritative effective/native and historical candidates without changing original values."""
    attempt = (state.effective_assessment or state.current_version_successful or state.historical_assessment
               or state.latest_imported_assessment or state.latest_attempt)
    latest = state.latest_attempt
    unsuccessful = bool(latest and (state.latest_unsuccessful == latest or state.applicability(latest) is MatchingApplicability.UNSUCCESSFUL
                                    or latest.status in {MatchingStatus.SUPERSEDED_FAILED, MatchingStatus.SUPERSEDED_SKIPPED}))
    newest = attempt_status(latest) if latest else "No attempt"
    if attempt is None:
        return MatchingDisplay(None, None, "—", "—", "No assessment", "Not applicable", "None", "—", newest, unsuccessful)
    result = attempt.result
    has_score = isinstance(result, (MatchingResult, ImportedMatchingResult))
    score_text = str(result.match_score) if has_score and result.match_score is not None else "—"
    level_value = result.match_level if has_score else None
    level = str(getattr(level_value, "value", level_value)) if level_value is not None else "—"
    imported = attempt.origin is MatchingOrigin.LEGACY_IMPORT
    applicability = state.applicability(attempt)
    freshness = "Not applicable"
    if applicability is MatchingApplicability.EFFECTIVE:
        freshness = freshness_label(state)
        status = {"Current": "Current native", "Outdated": "Outdated native", "Unknown": "Native freshness unknown"}[freshness]
    elif applicability is MatchingApplicability.CURRENT_VERSION:
        freshness = freshness_label(state)
        status = "Current version, ineligible"
    elif applicability is MatchingApplicability.HISTORICAL:
        status = "Historical imported" if imported else "Historical native"
        freshness = "Historical"
    elif applicability is MatchingApplicability.IMPORTED_UNVERIFIED:
        status, freshness = ("Matched (imported)" if attempt.score is not None else "Imported assessment"), "Unknown"
    elif applicability is MatchingApplicability.SUPERSEDED:
        status = "Superseded"
    else:
        status = "Skipped" if attempt.status is MatchingStatus.SKIPPED else "Failed"
    return MatchingDisplay(attempt, attempt.score, score_text, level, status, freshness,
                           "Imported" if imported else "Native", attempt.run_at or "—", newest, unsuccessful)


@dataclass(frozen=True)
class MatchingRow:
    job: ScreeningJobView
    state: MatchingCurrentState
    display: MatchingDisplay
    readiness: str

    @property
    def job_id(self):
        return self.job.job_id


@dataclass(frozen=True)
class MatchingOverview:
    accepted: int
    ready: int | None
    pending: int | None
    current: int | None
    outdated: int | None
    unknown_native: int
    imported: int
    needs_basic: int | None
    needs_ai: int | None
    unsuccessful: int
    historical_review: int = 0


@dataclass(frozen=True)
class MatchingWorkspaceData:
    readiness: MatchingConfigurationReadiness
    rows: tuple[MatchingRow, ...]
    overview: MatchingOverview | None
    rule_fingerprint: str | None
    rules_error: str | None
    database_error: str | None = None
    last_run_label: str = ""


@dataclass(frozen=True)
class DesktopWorkspaceData:
    screening: ScreeningWorkspaceData
    matching: MatchingWorkspaceData


def read_desktop_workspace(database: Path, root: Path, options: MatchingOptions) -> DesktopWorkspaceData:
    screening_readiness = read_screening_readiness(root)
    readiness = MatchingConfigService(root).inspect(options)
    rule_hash = screening_readiness.rules.fingerprint if screening_readiness.rules is not None else None
    provenance = readiness.snapshot.provenance if readiness.snapshot else None
    try:
        views = MatchingService(database).list_job_views(rule_fingerprint=rule_hash, provenance=provenance)
        last_run = resolve_scope(database, ProcessingScope(ScopeKind.LAST_RUN)).label
    except (ValueError, OSError, sqlite3.Error) as exc:
        error = f"Canonical database unavailable ({type(exc).__name__})"
        return DesktopWorkspaceData(ScreeningWorkspaceData(screening_readiness, (), None, error),
                                    MatchingWorkspaceData(readiness, (), None, rule_hash, screening_readiness.rules_error, error))
    screening = replace(build_workspace(screening_readiness, tuple(view.job for view in views)), last_run_label=last_run)
    rows = tuple(MatchingRow(view.job, view.state, display_assessment(view.state), READINESS_LABELS[view.state.readiness.reason])
                 for view in views)
    active = tuple(row for row in rows if not row.job.state.archived)
    ready_known = rule_hash is not None and provenance is not None
    applicable = tuple(row for row in active if row.state.effective_assessment is not None)
    overview = MatchingOverview(
        sum(row.state.readiness.general_eligible for row in active),
        sum(row.state.readiness.ready for row in active) if ready_known else None,
        sum(row.state.pending and row.state.latest_native_successful is None and row.state.latest_imported_assessment is None for row in active) if ready_known else None,
        sum(row.display.freshness == "Current" for row in applicable) if provenance else None,
        sum(row.state.freshness.outdated for row in applicable) if provenance else None,
        sum(row.display.freshness == "Unknown" for row in applicable),
        sum(row.state.imported_only for row in active if row.state.readiness.general_eligible),
        sum(row.needs_basic for row in screening.rows if not row.job.state.archived) if rule_hash else None, screening.overview.awaiting_ai,
        sum(row.state.latest_unsuccessful is not None for row in active),
        sum(row.state.pending and (row.state.latest_native_successful is not None or row.state.latest_imported_assessment is not None) for row in active),
    )
    return DesktopWorkspaceData(screening, MatchingWorkspaceData(readiness, rows, overview, rule_hash, screening_readiness.rules_error, last_run_label=last_run))


@dataclass(frozen=True)
class DesktopMatchingPlan:
    plan: MatchingPlan = field(repr=False)
    readiness: MatchingConfigurationReadiness = field(repr=False)
    root: Path = field(repr=False)
    scope_label: str
    config_options: MatchingOptions | None = field(default=None, repr=False)


def prepare_matching_plan(database: Path, root: Path, config_options: MatchingOptions,
                          options: MatchingExecutionOptions, scope: str, context: TaskContext) -> DesktopMatchingPlan:
    context.raise_if_cancelled()
    rules = FilterConfigService(root).load()
    readiness = MatchingConfigService(root).inspect(config_options)
    if readiness.snapshot is None:
        problem = next((report.message for report in readiness.evidence.reports if report.blocking), None)
        problem = problem or next((check.message for check in readiness.checks if check.blocking and check.component != "credentials"), None)
        raise MatchingConfigError(problem or "Invalid matching configuration")
    context.raise_if_cancelled()
    if isinstance(scope, ProcessingScope):
        resolved = resolve_scope(database, scope)
        scope, options = resolved.label, replace(options, job_ids=resolved.ids)
    plan = MatchingWorkflow(MatchingService(database)).preflight(readiness.snapshot, rules, options=options, context=context)
    return DesktopMatchingPlan(plan, readiness, root, execution_scope_label(scope, reassessment=options.mode is not MatchingMode.PENDING), config_options)


def run_confirmed_matching(approved: DesktopMatchingPlan, context: TaskContext, progress: Callable,
                           provider_factory=OpenAIMatchingProvider, *, verification=None):
    context.raise_if_cancelled()
    config_service = MatchingConfigService(approved.root)
    if (not approved.readiness.credentials_available or not config_service.credentials_available()
            or approved.plan.preflight.planned_assessments == 0):
        raise MatchingConfigError("No matching requests started — check credentials and the planned assessment count")
    if approved.config_options is not None:
        current = config_service.inspect(approved.config_options).snapshot
        if (current is None or current.provenance != approved.plan.config.provenance
                or current.settings != approved.plan.config.settings or current.connection != approved.plan.config.connection
                or FilterConfigService(approved.root).load().fingerprint != approved.plan.rule_fingerprint):
            raise MatchingConfigError("Configuration changed after preflight; review a new plan")
    capture = []
    trusted = verification is not None and provider_factory is OpenAIMatchingProvider
    resolver = verification.capture_resolver(config_service.resolve_api_key, capture) if trusted else config_service.resolve_api_key
    workflow = MatchingWorkflow(MatchingService(approved.plan.database_path), lambda: provider_factory(resolver))
    summary = workflow.run(approved.plan, context=context, progress=progress)
    if trusted:
        from ..readiness import matching_identity
        verification.record_ai("matching", matching_identity(approved.plan.config), summary,
                               token=capture[-1] if capture else None, trusted=True)
    return summary.task_outcome()
