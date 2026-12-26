"""Canonical, append-only screening history and current-state projection."""
from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from enum import Enum
import json
import math
from pathlib import Path
import sqlite3

from ..data import connect, imported_version_scopes, validate_application_database
from .ai_usage import AIRequestUsage, TokenUsage
from .jobs import ScreeningJobSnapshot, ScreeningSnapshotMetadata, read_screening_snapshot, screening_snapshot_from_row


class ScreeningStage(str, Enum):
    DETERMINISTIC = "DETERMINISTIC"
    AI = "AI"
    LEGACY_IMPORT = "LEGACY_IMPORT"


class ScreeningState(str, Enum):
    UNPROCESSED = "UNPROCESSED"
    BASIC_PASSED = "BASIC_PASSED"
    BASIC_REJECTED = "BASIC_REJECTED"
    AI_ACCEPTED = "AI_ACCEPTED"
    AI_REJECTED = "AI_REJECTED"
    SKIPPED = "SKIPPED"
    FAILED = "FAILED"


class AIDecision(str, Enum):
    KEEP = "KEEP"
    BIN = "BIN"


class JobType(str, Enum):
    INDUSTRY = "Industry"
    ACADEMIC = "Academic"
    POSTDOC = "Postdoc"
    PHD = "PhD"
    INTERNSHIP = "Internship"
    OTHER = "Other"


class PhDRequirement(str, Enum):
    REQUIRED = "Required"
    PREFERRED = "Preferred"
    NOT_REQUIRED = "Not required"
    UNCLEAR = "Unclear"


class Seniority(str, Enum):
    ENTRY = "Entry"
    JUNIOR = "Junior"
    MID = "Mid"
    SENIOR = "Senior"
    PRINCIPAL_LEAD = "Principal/Lead"
    UNCLEAR = "Unclear"


class WorkingLanguage(str, Enum):
    ENGLISH = "English"
    GERMAN = "German"
    FRENCH = "French"
    OTHER = "Other"
    MULTIPLE = "Multiple"
    UNCLEAR = "Unclear"


class BinReason(str, Enum):
    PHD = "PhD"
    DATA_SCIENCE = "Data science"
    SOFTWARE = "Software"
    OFF_TOPIC = "Off-topic"
    INSUFFICIENT_SENIORITY = "Insufficient seniority"
    LANGUAGE = "Language"
    INTERNSHIP = "Internship"
    OTHER = "Other"


class ScreeningOrigin(str, Enum):
    NATIVE = "NATIVE"
    LEGACY_IMPORT = "LEGACY_IMPORT"


def _required_text(value: object, field: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{field} must be a non-empty string")
    return value.strip()


def _optional_text(value: object, field: str) -> str | None:
    if value is not None and (not isinstance(value, str) or not value.strip()):
        raise ValueError(f"{field} must be a non-empty string or None")
    return value.strip() if isinstance(value, str) else None


def _enum(value: object, enum_type: type[Enum], field: str):
    if not isinstance(value, enum_type):
        raise TypeError(f"{field} must be a {enum_type.__name__}")
    return value


@dataclass(frozen=True)
class ScreeningMetadata:
    """Optional provenance supplied by the screening caller."""

    provider: str | None = None
    model: str | None = None
    prompt_hash: str | None = None

    def __post_init__(self) -> None:
        for field in ("provider", "model", "prompt_hash"):
            object.__setattr__(self, field, _optional_text(getattr(self, field), field))


@dataclass(frozen=True)
class DeterministicScreeningResult:
    passed: bool
    reason: str | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.passed, bool):
            raise TypeError("passed must be a boolean")
        if self.passed and self.reason is not None:
            raise ValueError("A passing deterministic result cannot have a rejection reason")
        if not self.passed:
            object.__setattr__(self, "reason", _required_text(self.reason, "reason"))


@dataclass(frozen=True)
class AIScreeningResult:
    decision: AIDecision
    summary: str
    job_type: JobType
    phd_requirement: PhDRequirement
    subject_area: str
    seniority: Seniority
    experience_years: int | float | None
    working_language: WorkingLanguage
    bin_reason: BinReason | None
    reason: str

    def __post_init__(self) -> None:
        for name, kind in (
            ("decision", AIDecision), ("job_type", JobType),
            ("phd_requirement", PhDRequirement), ("seniority", Seniority),
            ("working_language", WorkingLanguage),
        ):
            _enum(getattr(self, name), kind, name)
        if self.bin_reason is not None:
            _enum(self.bin_reason, BinReason, "bin_reason")
        for name in ("summary", "subject_area", "reason"):
            object.__setattr__(self, name, _required_text(getattr(self, name), name))
        years = self.experience_years
        if years is not None:
            if isinstance(years, bool) or not isinstance(years, (int, float)):
                raise TypeError("experience_years must be a number or None")
            if not math.isfinite(years) or years < 0:
                raise ValueError("experience_years must be finite and non-negative")


@dataclass(frozen=True)
class ScreeningFailure:
    error_type: str
    error_message: str

    def __post_init__(self) -> None:
        object.__setattr__(self, "error_type", _required_text(self.error_type, "error_type"))
        object.__setattr__(self, "error_message", _required_text(self.error_message, "error_message"))


@dataclass(frozen=True)
class ScreeningSkipped:
    reason: str

    def __post_init__(self) -> None:
        object.__setattr__(self, "reason", _required_text(self.reason, "reason"))


@dataclass(frozen=True)
class ImportedScreeningResult:
    """Known legacy fields plus original JSON, retained without lossy conversion."""

    legacy_status: str
    decision: str | None
    rejected: str | None
    rejection_point: str | None
    rejection_reason: str | None
    raw_json: str


ScreeningResult = (DeterministicScreeningResult | AIScreeningResult |
                   ScreeningFailure | ScreeningSkipped | ImportedScreeningResult)


@dataclass(frozen=True)
class ScreeningAttempt:
    attempt_id: int
    job_id: int
    stage: ScreeningStage
    state: ScreeningState | None
    run_at: str | None
    result: ScreeningResult
    error_message: str | None
    provider: str | None
    model: str | None
    prompt_hash: str | None
    input_version_id: int | None
    origin: ScreeningOrigin
    source_db: str | None
    source_row_id: int | None
    preserved_ai_attempt_id: int | None = None
    inapplicable_reason: str | None = None
    request_usage: tuple[AIRequestUsage, ...] | None = None


@dataclass(frozen=True)
class ScreeningWriteResult:
    """The attempt and current version observed in its write transaction."""

    attempt: ScreeningAttempt
    current_version_id: int | None
    ai_decision_preserved: bool

    @property
    def applies_to_current_version(self) -> bool:
        return (self.current_version_id is not None
                and self.attempt.input_version_id == self.current_version_id
                and self.attempt.inapplicable_reason is None)


@dataclass(frozen=True)
class AIScreeningGuard:
    """The version and decision generation authorised before an AI request."""

    job_id: int
    version_id: int
    rule_fingerprint: str
    deterministic_attempt_id: int
    effective_attempt_id: int | None

    def __post_init__(self) -> None:
        for value in (self.job_id, self.version_id, self.deterministic_attempt_id):
            if type(value) is not int or value < 1:
                raise ValueError("Guard identifiers must be positive integers")
        if self.effective_attempt_id is not None and (type(self.effective_attempt_id) is not int or self.effective_attempt_id < 1):
            raise ValueError("Effective attempt identifier must be a positive integer or None")
        _required_text(self.rule_fingerprint, "rule_fingerprint")


class AIEligibilityStatus(str, Enum):
    READY = "ready"
    NEEDS_DETERMINISTIC = "needs_deterministic"
    EXCLUDED = "excluded"
    UNAVAILABLE = "unavailable"


@dataclass(frozen=True)
class AIEligibility:
    status: AIEligibilityStatus
    message: str
    guard: AIScreeningGuard | None = None
    effective_attempt: ScreeningAttempt | None = None
    has_ai_history: bool = False

    @property
    def has_ai_decision(self) -> bool:
        return _preservable_ai_decision(self.effective_attempt)


@dataclass(frozen=True)
class ScreeningCurrentState:
    """Historical and current-version views, ordered by recorded attempt ID."""

    job_id: int
    state: ScreeningState
    current_version_id: int | None
    latest_attempt: ScreeningAttempt | None
    effective_attempt: ScreeningAttempt | None
    latest_current_attempt: ScreeningAttempt | None
    latest_successful_attempt: ScreeningAttempt | None
    archived: bool = False
    latest_current_deterministic: ScreeningAttempt | None = None
    equivalent_import_version_ids: tuple[int, ...] = ()

    has_basic_history: bool = False
    has_ai_history: bool = False

    @property
    def has_ai_decision(self) -> bool:
        return _preservable_ai_decision(self.effective_attempt)

    def deterministic_current(self, fingerprint: str) -> bool:
        attempt = self.latest_current_deterministic
        return (attempt is not None and attempt.prompt_hash == fingerprint
                and attempt.state in {ScreeningState.BASIC_PASSED, ScreeningState.BASIC_REJECTED})

    @property
    def has_successful_current_decision(self) -> bool:
        return self.effective_attempt is not None

    @property
    def matching_eligible(self) -> bool:
        return (not self.archived and self.state is ScreeningState.AI_ACCEPTED
                and self.current_version_id is not None
                and self.effective_attempt is not None
                and (self.effective_attempt.input_version_id == self.current_version_id
                     or self.effective_attempt.input_version_id in self.equivalent_import_version_ids)
                and _is_matching_eligible(self.effective_attempt))


@dataclass(frozen=True)
class ScreeningJobView:
    snapshot: ScreeningJobSnapshot | ScreeningSnapshotMetadata
    state: ScreeningCurrentState
    last_seen: str | None
    url: str | None
    linkedin_id: str | None
    first_seen: str | None = None

    @property
    def job_id(self) -> int:
        return self.snapshot.job_id


_SUCCESSFUL_STATES = {
    ScreeningState.BASIC_PASSED,
    ScreeningState.BASIC_REJECTED,
    ScreeningState.AI_ACCEPTED,
    ScreeningState.AI_REJECTED,
}
_PRESERVED_PASS_STATUS = "BASIC_PASSED_AI_PRESERVED"
_AI_SUPERSEDED_STATUS = "AI_SUPERSEDED"


def _is_successful_decision(attempt: ScreeningAttempt) -> bool:
    return (attempt.state in _SUCCESSFUL_STATES and attempt.preserved_ai_attempt_id is None
            and attempt.inapplicable_reason is None)


def _is_matching_eligible(attempt: ScreeningAttempt | None) -> bool:
    if attempt is None or attempt.state is not ScreeningState.AI_ACCEPTED:
        return False
    if isinstance(attempt.result, AIScreeningResult):
        return attempt.result.decision is AIDecision.KEEP
    if isinstance(attempt.result, ImportedScreeningResult):
        return ((attempt.result.decision or "").upper() == "KEEP"
                and (attempt.result.rejected or "").upper() != "Y")
    return False


def _preservable_ai_decision(attempt: ScreeningAttempt | None) -> bool:
    if attempt is None:
        return False
    if attempt.state is ScreeningState.AI_ACCEPTED:
        return _is_matching_eligible(attempt)
    if attempt.state is ScreeningState.AI_REJECTED:
        if isinstance(attempt.result, AIScreeningResult):
            return attempt.result.decision is AIDecision.BIN
        if isinstance(attempt.result, ImportedScreeningResult):
            return ((attempt.result.decision or "").upper() == "BIN"
                    and (attempt.result.rejected or "").upper() != "N")
    return False


class ScreeningService:
    """Persist typed screening attempts and maintain the effective job projection.

    A successful attempt is effective only for the current job version. A failed
    or skipped attempt is history only when a successful current-version outcome
    already exists. A deterministic pass preserves an applicable effective AI
    decision while recording a successful evaluation. Material job-version
    changes invalidate the current projection so stale KEEP decisions cannot
    enable matching. All attempts remain in history.
    """

    def __init__(self, database_path: Path):
        self.database_path = Path(database_path)
        validate_application_database(self.database_path)

    def record_deterministic_result(
        self, job_id: int, result: DeterministicScreeningResult, *,
        input_version_id: int | None = None, metadata: ScreeningMetadata | None = None,
    ) -> ScreeningAttempt:
        if not isinstance(result, DeterministicScreeningResult):
            raise TypeError("result must be a DeterministicScreeningResult")
        state = ScreeningState.BASIC_PASSED if result.passed else ScreeningState.BASIC_REJECTED
        return self._record(job_id, ScreeningStage.DETERMINISTIC, state, result,
                            input_version_id=input_version_id, metadata=metadata).attempt

    def record_deterministic_evaluation(
        self, job_id: int, result: DeterministicScreeningResult | ScreeningSkipped | ScreeningFailure, *,
        input_version_id: int | None, metadata: ScreeningMetadata,
    ) -> ScreeningWriteResult:
        """Record an explicitly versioned evaluation, including an unversioned skip.

        Explicit None here means unavailable provenance, even if a version is
        created before the write. The receipt reflects the write transaction.
        """
        if not isinstance(metadata, ScreeningMetadata):
            raise TypeError("metadata must be a ScreeningMetadata")
        if isinstance(result, DeterministicScreeningResult):
            state = ScreeningState.BASIC_PASSED if result.passed else ScreeningState.BASIC_REJECTED
        elif isinstance(result, ScreeningSkipped):
            state = ScreeningState.SKIPPED
        elif isinstance(result, ScreeningFailure):
            state = ScreeningState.FAILED
        else:
            raise TypeError("Unsupported deterministic evaluation result")
        return self._record(job_id, ScreeningStage.DETERMINISTIC, state, result,
                            input_version_id=input_version_id, metadata=metadata,
                            resolve_current_version=False)

    def record_ai_result(
        self, job_id: int, result: AIScreeningResult, *, metadata: ScreeningMetadata,
        input_version_id: int | None = None,
    ) -> ScreeningAttempt:
        if not isinstance(result, AIScreeningResult):
            raise TypeError("result must be an AIScreeningResult")
        if not isinstance(metadata, ScreeningMetadata):
            raise TypeError("metadata must be a ScreeningMetadata")
        state = ScreeningState.AI_ACCEPTED if result.decision is AIDecision.KEEP else ScreeningState.AI_REJECTED
        return self._record(job_id, ScreeningStage.AI, state, result,
                            input_version_id=input_version_id, metadata=metadata).attempt

    def record_ai_evaluation(
        self, guard: AIScreeningGuard, result: AIScreeningResult | ScreeningFailure | ScreeningSkipped, *,
        metadata: ScreeningMetadata, request_usage: tuple[AIRequestUsage, ...],
    ) -> ScreeningWriteResult:
        """Persist a paid result and usage, checking eligibility in the write transaction."""
        if not isinstance(guard, AIScreeningGuard) or not isinstance(metadata, ScreeningMetadata):
            raise TypeError("AI evaluation requires a guard and screening metadata")
        if not (metadata.provider and metadata.model and metadata.prompt_hash):
            raise ValueError("AI evaluation requires provider, model and prompt provenance")
        if not isinstance(request_usage, tuple) or any(not isinstance(item, AIRequestUsage) for item in request_usage):
            raise TypeError("request_usage must contain AIRequestUsage records")
        if isinstance(result, AIScreeningResult):
            if (result.decision is AIDecision.KEEP) != (result.bin_reason is None):
                raise ValueError("AI decision and rejection category are inconsistent")
            state = ScreeningState.AI_ACCEPTED if result.decision is AIDecision.KEEP else ScreeningState.AI_REJECTED
        elif isinstance(result, ScreeningFailure):
            state = ScreeningState.FAILED
        elif isinstance(result, ScreeningSkipped):
            state = ScreeningState.SKIPPED
        else:
            raise TypeError("Unsupported AI evaluation result")
        return self._record(guard.job_id, ScreeningStage.AI, state, result,
                            input_version_id=guard.version_id, metadata=metadata,
                            resolve_current_version=False, ai_guard=guard, request_usage=request_usage)

    def record_failed_attempt(
        self, job_id: int, stage: ScreeningStage, error_type: str, error_message: str, *,
        metadata: ScreeningMetadata | None = None, input_version_id: int | None = None,
    ) -> ScreeningAttempt:
        self._validate_stage(stage)
        result = ScreeningFailure(error_type, error_message)
        return self._record(job_id, stage, ScreeningState.FAILED, result,
                            input_version_id=input_version_id, metadata=metadata).attempt

    def record_skipped_attempt(
        self, job_id: int, stage: ScreeningStage, reason: str, *,
        input_version_id: int | None = None,
    ) -> ScreeningAttempt:
        self._validate_stage(stage)
        return self._record(job_id, stage, ScreeningState.SKIPPED, ScreeningSkipped(reason),
                            input_version_id=input_version_id, metadata=None).attempt

    def get_history(self, job_id: int) -> tuple[ScreeningAttempt, ...]:
        self._validate_job_id(job_id)
        with connect(self.database_path) as db:
            self._require_job(db, job_id)
            rows = db.execute("SELECT * FROM screening_runs WHERE job_id=? ORDER BY id", (job_id,)).fetchall()
            return tuple(self._attempt_from_row(row) for row in rows)

    def get_latest_successful_decision(self, job_id: int) -> ScreeningAttempt | None:
        """Return the newest decision-bearing success across versions."""
        history = self.get_history(job_id)
        return next((attempt for attempt in reversed(history) if _is_successful_decision(attempt)), None)

    def get_latest_deterministic_attempt(self, job_id: int, input_version_id: int) -> ScreeningAttempt | None:
        """Find the latest native evaluation for this version, including non-deciding passes."""
        self._validate_job_id(job_id)
        if isinstance(input_version_id, bool) or not isinstance(input_version_id, int) or input_version_id < 1:
            raise ValueError("input_version_id must be a positive integer")
        with connect(self.database_path) as db:
            return self._latest_deterministic_attempt(db, job_id, input_version_id)

    def _latest_deterministic_attempt(self, db: sqlite3.Connection, job_id: int, version_id: int) -> ScreeningAttempt | None:
        rows = db.execute("""SELECT * FROM screening_runs
            WHERE job_id=? AND input_version_id=? AND source_db IS NULL ORDER BY id DESC""",
            (job_id, version_id))
        for row in rows:
            attempt = self._attempt_from_row(row)
            if attempt.stage is ScreeningStage.DETERMINISTIC:
                return attempt
        return None

    def get_ai_eligibility(self, job_id: int, version_id: int, rule_fingerprint: str) -> AIEligibility:
        self._validate_job_id(job_id)
        if type(version_id) is not int or version_id < 1:
            raise ValueError("version_id must be a positive integer")
        _required_text(rule_fingerprint, "rule_fingerprint")
        with connect(self.database_path) as db:
            db.execute("BEGIN")
            return self._ai_eligibility(db, job_id, version_id, rule_fingerprint)

    def _ai_eligibility(self, db: sqlite3.Connection, job_id: int, version_id: int, fingerprint: str) -> AIEligibility:
        snapshot = read_screening_snapshot(db, job_id)
        if snapshot is None or snapshot.archived or snapshot.version_id != version_id:
            return AIEligibility(AIEligibilityStatus.UNAVAILABLE, "Vacancy unavailable, archived or version changed")
        deterministic = self._latest_deterministic_attempt(db, job_id, version_id)
        return self._eligibility_from_inputs(snapshot, deterministic, fingerprint,
            lambda: self._current_state(db, self._require_job(db, job_id)))

    @staticmethod
    def eligibility_from_state(snapshot, state, fingerprint):
        """Same guard conditions using already-read canonical state."""
        return ScreeningService._eligibility_from_inputs(snapshot, state.latest_current_deterministic,
                                                         fingerprint, lambda: state)

    @staticmethod
    def _eligibility_from_inputs(snapshot, deterministic, fingerprint, read_state):
        if snapshot.version_id is None or snapshot.archived:
            return AIEligibility(AIEligibilityStatus.UNAVAILABLE, "Vacancy unavailable, archived or version changed")
        job_id, version_id = snapshot.job_id, snapshot.version_id
        if deterministic is None:
            return AIEligibility(AIEligibilityStatus.NEEDS_DETERMINISTIC, "No deterministic evaluation for this vacancy version")
        if deterministic.state in {ScreeningState.FAILED, ScreeningState.SKIPPED}:
            return AIEligibility(AIEligibilityStatus.NEEDS_DETERMINISTIC, "Latest deterministic evaluation failed or was skipped")
        if deterministic.prompt_hash != fingerprint:
            return AIEligibility(AIEligibilityStatus.NEEDS_DETERMINISTIC, "Deterministic evaluation used different rules")
        if deterministic.state is ScreeningState.BASIC_REJECTED:
            return AIEligibility(AIEligibilityStatus.EXCLUDED, "Excluded by current deterministic rules")
        if deterministic.state is not ScreeningState.BASIC_PASSED:
            return AIEligibility(AIEligibilityStatus.NEEDS_DETERMINISTIC, "Latest deterministic evaluation did not pass")
        state = read_state()
        effective = state.effective_attempt
        if effective is not None and effective.state is ScreeningState.BASIC_REJECTED:
            return AIEligibility(AIEligibilityStatus.EXCLUDED, "Effective deterministic rejection")
        guard = AIScreeningGuard(job_id, version_id, fingerprint, deterministic.attempt_id,
                                 effective.attempt_id if effective is not None else None)
        return AIEligibility(AIEligibilityStatus.READY, "Ready", guard, effective, state.has_ai_history)

    def get_current_state(self, job_id: int) -> ScreeningCurrentState:
        self._validate_job_id(job_id)
        with connect(self.database_path) as db:
            db.execute("BEGIN")
            row = self._require_job(db, job_id)
            return self._current_state(db, row)

    def get_job_detail(self, job_id: int) -> tuple[ScreeningCurrentState, tuple[ScreeningAttempt, ...]]:
        self._validate_job_id(job_id)
        with connect(self.database_path) as db:
            db.execute("BEGIN")
            job = self._require_job(db, job_id)
            version = self._current_version_id(db, job_id)
            history = tuple(self._attempt_from_row(row) for row in db.execute(
                "SELECT * FROM screening_runs WHERE job_id=? ORDER BY id", (job_id,)))
            scope = imported_version_scopes(db, (job_id,)).get(job_id, ())
            verified = read_screening_snapshot(db, job_id).version_id is not None
            return self._state_from_history(job, version, history, scope, verified), history

    def list_job_views(self) -> tuple[ScreeningJobView, ...]:
        """Read job data, current versions and histories in a single consistent read.

        Histories are streamed in job order, decoded once per job and discarded
        after computing the same current-state contract used by individual reads.
        """
        with connect(self.database_path) as db:
            db.execute("BEGIN")
            return self.read_job_views(db)

    @classmethod
    def read_job_views(cls, db: sqlite3.Connection, job_ids: tuple[int, ...] | None = None, *, decoded_histories=None, metadata_only=False) -> tuple[ScreeningJobView, ...]:
        """Use a caller-owned consistent read transaction."""
        from itertools import groupby

        scopes = imported_version_scopes(db, job_ids)
        args = (json.dumps(job_ids),) if job_ids is not None else ()
        selected = "WHERE job_id IN (SELECT value FROM json_each(?))" if job_ids is not None else ""
        jobs_selected = "WHERE j.id IN (SELECT value FROM json_each(?))" if job_ids is not None else ""
        rows = db.execute(f"""WITH versions AS (
            SELECT job_id, MAX(id) AS version_id FROM job_versions {selected} GROUP BY job_id
            ) SELECT j.id,j.archived_at,j.title,j.description,j.location,j.company,j.first_seen,j.last_seen,j.url,j.linkedin_id,
                 j.country,j.date_text,
                 v.id AS version_id,v.snapshot_json
          FROM jobs j LEFT JOIN versions cur ON cur.job_id=j.id
          LEFT JOIN job_versions v ON v.id=cur.version_id {jobs_selected} ORDER BY j.id""", args + args)
        histories = iter(groupby(db.execute(f"SELECT * FROM screening_runs {selected} ORDER BY job_id,id", args),
                                 key=lambda row: row["job_id"])) if decoded_histories is None else iter(())
        group = next(histories, None)
        views = []
        for row in rows:
            history = decoded_histories.get(row["id"], ()) if decoded_histories is not None else ()
            if group is not None and group[0] == row["id"]:
                history = tuple(cls._attempt_from_row(item) for item in group[1])
                group = next(histories, None)
            scope = scopes.get(row["id"], ())
            snapshot = screening_snapshot_from_row(row, verified_import=bool(scope))
            state = cls._state_from_history(row, row["version_id"], history, scope, snapshot.version_id is not None)
            views.append(ScreeningJobView(snapshot.metadata() if metadata_only else snapshot, state,
                                          row["last_seen"], row["url"], row["linkedin_id"], row["first_seen"]))
        return tuple(views)

    def list_matching_eligible_job_ids(self) -> tuple[int, ...]:
        """Return active jobs with an effective AI KEEP for their current version."""
        with connect(self.database_path) as db:
            db.execute("BEGIN")
            scopes = imported_version_scopes(db)
            equivalent_ids = [vid for scope in scopes.values() for vid in scope[1:]]
            # Native decision-bearing success is identified by its stored status.
            # AI-preserving passes have a separate status. Imported rows
            # need the legacy decoder, and only those newer than the latest
            # native success can affect the decision.
            statuses = sorted(state.value for state in _SUCCESSFUL_STATES)
            placeholders = ",".join("?" for _ in statuses)
            rows = db.execute(f"""
                WITH current_versions AS (
                    SELECT job_id, MAX(id) AS version_id FROM job_versions GROUP BY job_id
                ), candidates AS (
                    SELECT s.id, s.job_id, s.source_db
                    FROM screening_runs s
                    JOIN current_versions v ON v.job_id=s.job_id AND (v.version_id=s.input_version_id
                        OR EXISTS (SELECT 1 FROM job_versions equivalent
                          WHERE equivalent.id=s.input_version_id AND equivalent.job_id=s.job_id
                            AND equivalent.id IN (SELECT value FROM json_each(?))))
                    JOIN jobs j ON j.id=s.job_id
                    WHERE j.archived_at IS NULL
                      AND (s.source_db IS NOT NULL OR s.status IN ({placeholders}))
                ), latest_native AS (
                    SELECT job_id, MAX(id) AS attempt_id FROM candidates
                    WHERE source_db IS NULL GROUP BY job_id
                )
                SELECT s.*,j.archived_at,j.title,j.description,j.location,j.company,j.country,j.date_text,
                       j.linkedin_id,j.url,cur.version_id,v.snapshot_json
                FROM candidates c
                JOIN screening_runs s ON s.id=c.id
                JOIN jobs j ON j.id=c.job_id
                JOIN current_versions cur ON cur.job_id=c.job_id
                JOIN job_versions v ON v.id=cur.version_id
                LEFT JOIN latest_native n ON n.job_id=c.job_id
                WHERE c.id=n.attempt_id OR (c.source_db IS NOT NULL
                      AND (n.attempt_id IS NULL OR c.id>n.attempt_id))
                ORDER BY c.job_id, c.id DESC
                """, (json.dumps(equivalent_ids), *statuses))
            eligible = []
            decided_job_id = None
            for row in rows:
                if row["job_id"] == decided_job_id:
                    continue
                if row["source_db"] is not None:
                    snapshot = screening_snapshot_from_row({**dict(row), "id": row["job_id"]},
                                                           verified_import=row["job_id"] in scopes)
                    if snapshot.version_id is None:
                        continue
                attempt = self._attempt_from_row(row)
                if _is_successful_decision(attempt):
                    decided_job_id = attempt.job_id
                    if _is_matching_eligible(attempt):
                        eligible.append(attempt.job_id)
            return tuple(eligible)

    def _record(
        self, job_id: int, stage: ScreeningStage, state: ScreeningState,
        result: ScreeningResult, *, input_version_id: int | None,
        metadata: ScreeningMetadata | None, resolve_current_version: bool = True,
        ai_guard: AIScreeningGuard | None = None,
        request_usage: tuple[AIRequestUsage, ...] | None = None,
    ) -> ScreeningWriteResult:
        self._validate_job_id(job_id)
        self._validate_stage(stage)
        if not isinstance(state, ScreeningState) or state is ScreeningState.UNPROCESSED:
            raise ValueError("A recorded attempt must have a terminal screening state")
        if metadata is not None and not isinstance(metadata, ScreeningMetadata):
            raise TypeError("metadata must be a ScreeningMetadata or None")
        with connect(self.database_path) as db:
            db.execute("BEGIN IMMEDIATE")
            job = self._require_job(db, job_id)
            current_version = self._current_version_id(db, job_id)
            version_id = self._validate_version(db, job_id, input_version_id,
                                                current_version if resolve_current_version else None)
            # A missing version cannot establish current vacancy provenance.
            # Historical and unversioned attempts remain in history only.
            update_projection = current_version is not None and version_id == current_version
            inapplicable_reason = None
            if ai_guard is not None:
                if not update_projection:
                    inapplicable_reason = "version_changed"
                elif self._ai_eligibility(db, job_id, version_id, ai_guard.rule_fingerprint).guard != ai_guard:
                    inapplicable_reason = "eligibility_changed"
                    update_projection = False
            preserved_ai_attempt_id = None
            ai_decision_preserved = False
            if update_projection and state in {ScreeningState.FAILED, ScreeningState.SKIPPED, ScreeningState.BASIC_PASSED}:
                effective = self._current_state(db, job).effective_attempt
                ai_decision_preserved = _preservable_ai_decision(effective)
                if state is ScreeningState.BASIC_PASSED:
                    if ai_decision_preserved:
                        preserved_ai_attempt_id = effective.attempt_id
                        update_projection = False
                else:
                    update_projection = effective is None
            now = datetime.now(timezone.utc).isoformat(timespec="seconds")
            payload = self._encode_payload(stage, state, result, preserved_ai_attempt_id,
                                           inapplicable_reason, request_usage)
            status = (_AI_SUPERSEDED_STATUS if inapplicable_reason is not None else
                      _PRESERVED_PASS_STATUS if preserved_ai_attempt_id is not None else state.value)
            error = result.error_message if isinstance(result, ScreeningFailure) else None
            cursor = db.execute(
                """INSERT INTO screening_runs
                   (job_id,run_at,prompt_hash,provider,model,input_version_id,result_json,status,error)
                   VALUES(?,?,?,?,?,?,?,?,?)""",
                (job_id, now, metadata.prompt_hash if metadata else None,
                 metadata.provider if metadata else None, metadata.model if metadata else None,
                 version_id, payload, status, error),
            )
            attempt_id = int(cursor.lastrowid)
            if update_projection:
                self._apply_projection(db, job_id, stage, state, result)
            row = db.execute("SELECT * FROM screening_runs WHERE id=?", (attempt_id,)).fetchone()
            return ScreeningWriteResult(self._attempt_from_row(row), current_version, ai_decision_preserved)

    @staticmethod
    def _encode_payload(stage: ScreeningStage, state: ScreeningState, result: ScreeningResult,
                        preserved_ai_attempt_id: int | None = None, inapplicable_reason: str | None = None,
                        request_usage: tuple[AIRequestUsage, ...] | None = None) -> str:
        if isinstance(result, DeterministicScreeningResult):
            data = {"passed": result.passed, "reason": result.reason}
        elif isinstance(result, AIScreeningResult):
            data = {
                "decision": result.decision.value, "summary": result.summary,
                "job_type": result.job_type.value, "phd_requirement": result.phd_requirement.value,
                "subject_area": result.subject_area, "seniority": result.seniority.value,
                "experience_years": result.experience_years,
                "working_language": result.working_language.value,
                "bin_reason": result.bin_reason.value if result.bin_reason else None,
                "reason": result.reason,
            }
        elif isinstance(result, ScreeningFailure):
            data = {"error_type": result.error_type, "error_message": result.error_message}
        elif isinstance(result, ScreeningSkipped):
            data = {"reason": result.reason}
        else:
            raise TypeError("Unsupported screening result type")
        payload = {"schema_version": 1, "stage": stage.value, "state": state.value, "result": data}
        if preserved_ai_attempt_id is not None:
            payload["preserved_ai_attempt_id"] = preserved_ai_attempt_id
        if inapplicable_reason is not None:
            payload["inapplicable_reason"] = inapplicable_reason
        if request_usage is not None:
            payload["request_usage"] = [asdict(item) for item in request_usage]
        return json.dumps(payload, ensure_ascii=False, sort_keys=True, allow_nan=False)

    @staticmethod
    def _apply_projection(
        db: sqlite3.Connection, job_id: int, stage: ScreeningStage,
        state: ScreeningState, result: ScreeningResult,
    ) -> None:
        values: dict[str, object] = {
            "processing_status": state.value,
            "rejected": None,
            "rejection_point": None,
            "rejection_reason": None,
            "filter_reason": None,
            "prompted": "N",
            "ai_summary": None,
            "ai_job_type": None,
            "ai_decision": None,
        }
        if state is ScreeningState.BASIC_PASSED:
            values["rejected"] = "N"
        elif state is ScreeningState.BASIC_REJECTED:
            assert isinstance(result, DeterministicScreeningResult)
            values.update(rejected="Y", rejection_point="BASIC_FILTER",
                          rejection_reason=result.reason, filter_reason=result.reason)
        elif state in {ScreeningState.AI_ACCEPTED, ScreeningState.AI_REJECTED}:
            assert isinstance(result, AIScreeningResult)
            values.update(prompted="Y", ai_summary=result.summary,
                          ai_job_type=result.job_type.value, ai_decision=result.decision.value)
            if state is ScreeningState.AI_ACCEPTED:
                values["rejected"] = "N"
            else:
                values.update(rejected="Y", rejection_point="AI_FILTER",
                              rejection_reason=(result.bin_reason.value if result.bin_reason else result.reason))
        elif state is ScreeningState.FAILED:
            if stage is ScreeningStage.AI:
                values["prompted"] = "Y"
        elif state is not ScreeningState.SKIPPED:
            raise ValueError(f"Unsupported projection state: {state}")
        assignments = ",".join(f"{field}=?" for field in values)
        db.execute(f"UPDATE jobs SET {assignments} WHERE id=?", (*values.values(), job_id))

    def _current_state(self, db: sqlite3.Connection, job) -> ScreeningCurrentState:
        job_id = int(job["id"])
        version_id = self._current_version_id(db, job_id)
        rows = db.execute("SELECT * FROM screening_runs WHERE job_id=? ORDER BY id", (job_id,)).fetchall()
        history = tuple(self._attempt_from_row(row) for row in rows)
        scope = imported_version_scopes(db, (job_id,)).get(job_id, ())
        verified = (read_screening_snapshot(db, job_id).version_id is not None
                    if any(attempt.origin is ScreeningOrigin.LEGACY_IMPORT for attempt in history) else True)
        return self._state_from_history(job, version_id, history, scope, verified)

    @staticmethod
    def _state_from_history(job, version_id, history: tuple[ScreeningAttempt, ...],
                            equivalent_import_version_ids: tuple[int, ...] = (),
                            imported_current_verified: bool = True) -> ScreeningCurrentState:
        job_id = int(job["id"])
        latest = history[-1] if history else None
        latest_successful = next((attempt for attempt in reversed(history)
                                  if attempt.state in _SUCCESSFUL_STATES), None)
        current_history = tuple(attempt for attempt in history
                                if version_id is not None and (attempt.input_version_id == version_id
                                    or attempt.input_version_id in equivalent_import_version_ids)
                                and (attempt.origin is ScreeningOrigin.NATIVE or imported_current_verified))
        latest_current = current_history[-1] if current_history else None
        latest_deterministic = next((attempt for attempt in reversed(current_history)
                                     if attempt.stage is ScreeningStage.DETERMINISTIC
                                     and attempt.input_version_id == version_id), None)
        effective = next((attempt for attempt in reversed(current_history)
                          if _is_successful_decision(attempt)), None)
        if effective is not None:
            state = effective.state
        else:
            # Some imported attempts have no recognized outcome. Keep them
            # visible as attempts without hiding a known failure or skip.
            unsuccessful = next((attempt for attempt in reversed(current_history)
                                 if attempt.state in {ScreeningState.FAILED, ScreeningState.SKIPPED}
                                 and attempt.inapplicable_reason is None), None)
            state = unsuccessful.state if unsuccessful is not None else ScreeningState.UNPROCESSED
        return ScreeningCurrentState(job_id, state, version_id, latest, effective,
                                     latest_current, latest_successful, job["archived_at"] is not None,
                                     latest_deterministic, equivalent_import_version_ids,
                                     any(a.state in {ScreeningState.BASIC_PASSED, ScreeningState.BASIC_REJECTED} for a in history),
                                     any(a.state in {ScreeningState.AI_ACCEPTED, ScreeningState.AI_REJECTED} for a in history))

    @classmethod
    def _attempt_from_row(cls, row) -> ScreeningAttempt:
        source_db = row["source_db"]
        if source_db is not None:
            raw_json = row["result_json"] or "{}"
            try:
                payload = json.loads(raw_json)
            except (TypeError, json.JSONDecodeError) as exc:
                raise ValueError(f"Imported screening result {row['id']} contains invalid JSON") from exc
            if not isinstance(payload, dict):
                raise ValueError(f"Imported screening result {row['id']} must be a JSON object")
            imported = ImportedScreeningResult(
                legacy_status=str(row["status"] or "IMPORTED"),
                decision=_json_optional_text(payload.get("ai_decision")),
                rejected=_json_optional_text(payload.get("rejected")),
                rejection_point=_json_optional_text(payload.get("rejection_point")),
                rejection_reason=_json_optional_text(payload.get("rejection_reason")),
                raw_json=raw_json,
            )
            state = cls._state_from_legacy(imported)
            return ScreeningAttempt(
                int(row["id"]), int(row["job_id"]), ScreeningStage.LEGACY_IMPORT, state,
                row["run_at"], imported, row["error"], row["provider"], row["model"],
                row["prompt_hash"], row["input_version_id"], ScreeningOrigin.LEGACY_IMPORT,
                source_db, row["source_row_id"],
                inapplicable_reason=_json_optional_text(payload.get("inapplicable_reason")),
            )

        try:
            payload = json.loads(row["result_json"])
            stage = ScreeningStage(payload["stage"])
            state = ScreeningState(payload["state"])
            data = payload["result"]
            if payload.get("schema_version") != 1 or not isinstance(data, dict):
                raise ValueError("Unsupported screening result payload")
            preserved_ai_attempt_id = payload.get("preserved_ai_attempt_id")
            inapplicable_reason = payload.get("inapplicable_reason")
            usage = None
            if "request_usage" in payload:
                if stage is not ScreeningStage.AI or not isinstance(payload["request_usage"], list):
                    raise ValueError("Invalid AI request usage")
                usage = tuple(AIRequestUsage(item["response_received"], TokenUsage(**item["tokens"]),
                                             item.get("error_code")) for item in payload["request_usage"])
            if row["status"] == _PRESERVED_PASS_STATUS:
                if (state is not ScreeningState.BASIC_PASSED
                        or type(preserved_ai_attempt_id) is not int
                        or not 0 < preserved_ai_attempt_id < row["id"]):
                    raise ValueError("Invalid AI-preserving deterministic pass")
                if inapplicable_reason is not None:
                    raise ValueError("Invalid preserved pass applicability")
            elif row["status"] == _AI_SUPERSEDED_STATUS:
                if (stage is not ScreeningStage.AI or inapplicable_reason not in {"version_changed", "eligibility_changed"}
                        or preserved_ai_attempt_id is not None or usage is None):
                    raise ValueError("Invalid superseded AI result")
            elif state.value != row["status"] or preserved_ai_attempt_id is not None or inapplicable_reason is not None:
                raise ValueError("Screening history status does not match its result payload")
            if state is ScreeningState.BASIC_PASSED or state is ScreeningState.BASIC_REJECTED:
                result: ScreeningResult = DeterministicScreeningResult(**data)
                if result.passed != (state is ScreeningState.BASIC_PASSED):
                    raise ValueError("Deterministic result does not match screening state")
            elif state in {ScreeningState.AI_ACCEPTED, ScreeningState.AI_REJECTED}:
                result = AIScreeningResult(
                    decision=AIDecision(data["decision"]), summary=data["summary"],
                    job_type=JobType(data["job_type"]),
                    phd_requirement=PhDRequirement(data["phd_requirement"]),
                    subject_area=data["subject_area"], seniority=Seniority(data["seniority"]),
                    experience_years=data["experience_years"],
                    working_language=WorkingLanguage(data["working_language"]),
                    bin_reason=BinReason(data["bin_reason"]) if data["bin_reason"] is not None else None,
                    reason=data["reason"],
                )
            elif state is ScreeningState.FAILED:
                result = ScreeningFailure(**data)
            elif state is ScreeningState.SKIPPED:
                result = ScreeningSkipped(**data)
            else:
                raise ValueError("UNPROCESSED is not a screening attempt")
            expected_stage = ScreeningStage.DETERMINISTIC if state in {
                ScreeningState.BASIC_PASSED, ScreeningState.BASIC_REJECTED,
            } else ScreeningStage.AI if state in {
                ScreeningState.AI_ACCEPTED, ScreeningState.AI_REJECTED,
            } else stage
            if stage is not expected_stage:
                raise ValueError("Screening stage does not match result state")
        except (KeyError, TypeError, ValueError, json.JSONDecodeError) as exc:
            raise ValueError(f"Screening result {row['id']} is invalid: {exc}") from exc
        return ScreeningAttempt(
            int(row["id"]), int(row["job_id"]), stage, state, row["run_at"], result,
            row["error"], row["provider"], row["model"], row["prompt_hash"],
            row["input_version_id"], ScreeningOrigin.NATIVE, None, None,
            preserved_ai_attempt_id,
            inapplicable_reason, usage,
        )

    @staticmethod
    def _state_from_legacy(result: ImportedScreeningResult) -> ScreeningState | None:
        status = result.legacy_status.upper()
        rejection_point = (result.rejection_point or "").upper()
        decision = (result.decision or "").upper()
        rejected = (result.rejected or "").upper()
        if status in {"FAILED", "FAILED_AI", "FAILED_BASIC"}:
            return ScreeningState.FAILED
        if status in {"SKIPPED", "SKIPPED_MISSING_DATA"}:
            return ScreeningState.SKIPPED
        if status in {"BASIC_REJECTED", "REJECTED_BASIC"} or rejection_point == "BASIC_FILTER":
            return ScreeningState.BASIC_REJECTED
        if status in {"AI_REJECTED", "REJECTED_AI"} or decision == "BIN":
            return ScreeningState.AI_REJECTED
        if status in {"BASIC_PASSED", "BASIC_FILTERED"}:
            return ScreeningState.BASIC_PASSED
        if status == "AI_ACCEPTED" or (decision == "KEEP" and rejected != "Y"):
            return ScreeningState.AI_ACCEPTED
        return None

    @staticmethod
    def _validate_job_id(job_id: object) -> None:
        if isinstance(job_id, bool) or not isinstance(job_id, int) or job_id < 1:
            raise ValueError("job_id must be a positive integer")

    @staticmethod
    def _validate_stage(stage: object) -> None:
        if not isinstance(stage, ScreeningStage) or stage is ScreeningStage.LEGACY_IMPORT:
            raise ValueError("New screening attempts must use DETERMINISTIC or AI stage")

    @staticmethod
    def _require_job(db: sqlite3.Connection, job_id: int):
        row = db.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone()
        if row is None:
            raise KeyError(f"Canonical job not found: {job_id}")
        return row

    @staticmethod
    def _current_version_id(db: sqlite3.Connection, job_id: int) -> int | None:
        row = db.execute("SELECT id FROM job_versions WHERE job_id=? ORDER BY id DESC LIMIT 1", (job_id,)).fetchone()
        return int(row[0]) if row is not None else None

    @classmethod
    def _validate_version(
        cls, db: sqlite3.Connection, job_id: int, requested: int | None,
        current: int | None,
    ) -> int | None:
        if requested is None:
            return current
        if isinstance(requested, bool) or not isinstance(requested, int) or requested < 1:
            raise ValueError("input_version_id must be a positive integer or None")
        row = db.execute("SELECT 1 FROM job_versions WHERE id=? AND job_id=?", (requested, job_id)).fetchone()
        if row is None:
            raise ValueError("input_version_id must refer to a version of this job")
        return requested


def _json_optional_text(value: object) -> str | None:
    return value if isinstance(value, str) else None
