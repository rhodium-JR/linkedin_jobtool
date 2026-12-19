"""Canonical matching contracts and append-only assessment persistence."""
from __future__ import annotations

from dataclasses import asdict, dataclass, field, replace
from datetime import datetime, timezone
from enum import Enum
import json
from pathlib import Path
import re
import sqlite3

from ..data import connect, material_text, _source_hash
from .ai_usage import AIRequestUsage, TokenUsage
from .jobs import ScreeningJobSnapshot, read_screening_snapshot
from .screening import ScreeningCurrentState, ScreeningJobView, ScreeningService, ScreeningState


PAYLOAD_VERSION = 1


def _text(value, field):
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{field} must be non-empty text")


def _id(value, field):
    if type(value) is not int or value < 1:
        raise ValueError(f"{field} must be a positive integer")


def _fingerprint(value, field):
    if not isinstance(value, str) or re.fullmatch(r"[0-9a-f]{64}", value) is None:
        raise ValueError(f"{field} must be a lowercase SHA-256 fingerprint")


def _identifier(value, field):
    if not isinstance(value, str) or re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,79}", value) is None:
        raise ValueError(f"{field} must be a compact identifier")


class MatchLevel(str, Enum):
    EXCELLENT = "Excellent"
    STRONG = "Strong"
    GOOD = "Good"
    MODERATE = "Moderate"
    WEAK = "Weak"
    VERY_WEAK = "Very weak"


def match_level_for_score(score: int) -> MatchLevel:
    if type(score) is not int or not 0 <= score <= 100:
        raise ValueError("Match score must be an integer from 0 to 100")
    for minimum, level in ((90, MatchLevel.EXCELLENT), (80, MatchLevel.STRONG),
                           (70, MatchLevel.GOOD), (60, MatchLevel.MODERATE),
                           (40, MatchLevel.WEAK), (0, MatchLevel.VERY_WEAK)):
        if score >= minimum:
            return level
    raise AssertionError("Validated score has no category")


@dataclass(frozen=True)
class MatchingResult:
    match_score: int
    match_level: MatchLevel
    strengths: str = field(repr=False)
    skill_gaps: str = field(repr=False)
    match_reason: str = field(repr=False)

    def __post_init__(self):
        if not isinstance(self.match_level, MatchLevel) or self.match_level is not match_level_for_score(self.match_score):
            raise ValueError("Match level must agree with the score")
        for field in ("strengths", "skill_gaps", "match_reason"):
            _text(getattr(self, field), field)


@dataclass(frozen=True)
class MatchingFailure:
    """A failure category and sanitised diagnostic supplied by the workflow."""
    error_type: str
    error_message: str

    def __post_init__(self):
        _identifier(self.error_type, "error_type")
        _text(self.error_message, "error_message")


@dataclass(frozen=True)
class MatchingSkip:
    reason: str

    def __post_init__(self):
        _text(self.reason, "reason")


@dataclass(frozen=True)
class EvidenceSource:
    """Logical source identifier and role, without filenames or evidence contents."""
    source_id: str
    role: str
    included: bool
    content_fingerprint: str | None = None

    def __post_init__(self):
        _identifier(self.source_id, "source_id")
        _identifier(self.role, "role")
        if type(self.included) is not bool:
            raise ValueError("included must be Boolean")
        if self.included or self.content_fingerprint is not None:
            _fingerprint(self.content_fingerprint, "content_fingerprint")


@dataclass(frozen=True)
class CandidateEvidenceProvenance:
    fingerprint: str
    sources: tuple[EvidenceSource, ...]

    def __post_init__(self):
        _fingerprint(self.fingerprint, "candidate fingerprint")
        if not isinstance(self.sources, tuple) or any(not isinstance(item, EvidenceSource) for item in self.sources):
            raise TypeError("sources must be an immutable tuple of EvidenceSource records")
        if not any(item.included for item in self.sources):
            raise ValueError("At least one evidence source must be included")
        if len({item.source_id for item in self.sources}) != len(self.sources):
            raise ValueError("Evidence source identifiers must be unique")


@dataclass(frozen=True)
class MatchingInstructionProvenance:
    prompt_fingerprint: str
    instruction_version: int
    guidance_fingerprint: str | None = None

    def __post_init__(self):
        _fingerprint(self.prompt_fingerprint, "prompt_fingerprint")
        _id(self.instruction_version, "instruction_version")
        if self.guidance_fingerprint is not None:
            _fingerprint(self.guidance_fingerprint, "guidance_fingerprint")


@dataclass(frozen=True)
class MatchingConfigurationProvenance:
    provider: str
    model: str
    response_contract_version: int
    fingerprint: str
    reasoning_effort: str | None = None
    max_output_tokens: int | None = None

    def __post_init__(self):
        _identifier(self.provider, "provider")
        _text(self.model, "model")
        _id(self.response_contract_version, "response_contract_version")
        _fingerprint(self.fingerprint, "configuration fingerprint")
        if self.reasoning_effort is not None and self.reasoning_effort not in (
                "none", "minimal", "low", "medium", "high", "xhigh", "max"):
            raise ValueError("Invalid reasoning effort")
        if self.max_output_tokens is not None:
            _id(self.max_output_tokens, "max_output_tokens")


@dataclass(frozen=True)
class MatchingProvenance:
    evidence: CandidateEvidenceProvenance
    instructions: MatchingInstructionProvenance
    configuration: MatchingConfigurationProvenance

    def __post_init__(self):
        if (not isinstance(self.evidence, CandidateEvidenceProvenance)
                or not isinstance(self.instructions, MatchingInstructionProvenance)
                or not isinstance(self.configuration, MatchingConfigurationProvenance)):
            raise TypeError("Complete typed matching provenance is required")


class MatchingStatus(str, Enum):
    SUCCEEDED = "SUCCEEDED"
    FAILED = "FAILED"
    SKIPPED = "SKIPPED"
    SUPERSEDED_SUCCEEDED = "SUPERSEDED_SUCCEEDED"
    SUPERSEDED_FAILED = "SUPERSEDED_FAILED"
    SUPERSEDED_SKIPPED = "SUPERSEDED_SKIPPED"
    IMPORTED = "IMPORTED"


class MatchingOrigin(str, Enum):
    NATIVE = "native"
    LEGACY_IMPORT = "legacy_import"


@dataclass(frozen=True)
class ImportedMatchingResult:
    """Historical values may violate the native contract."""
    match_score: object
    match_level: object
    strengths: object = field(repr=False)
    skill_gaps: object = field(repr=False)
    match_reason: object = field(repr=False)
    legacy_status: str | None

    @property
    def score_level_consistent(self) -> bool | None:
        if self.match_score is None or self.match_level is None:
            return None
        try:
            return match_level_for_score(self.match_score).value == self.match_level
        except ValueError:
            return False


MatchingOutcome = MatchingResult | MatchingFailure | MatchingSkip


@dataclass(frozen=True)
class MatchingGuard:
    job_id: int
    version_id: int
    screening_attempt_id: int
    deterministic_attempt_id: int
    rule_fingerprint: str
    previous_success_id: int | None
    provenance: MatchingProvenance

    def __post_init__(self):
        for field in ("job_id", "version_id", "screening_attempt_id", "deterministic_attempt_id"):
            _id(getattr(self, field), field)
        _text(self.rule_fingerprint, "rule_fingerprint")
        if self.previous_success_id is not None:
            _id(self.previous_success_id, "previous_success_id")
        if not isinstance(self.provenance, MatchingProvenance):
            raise TypeError("A guard requires matching provenance")


@dataclass(frozen=True)
class MatchingAttempt:
    attempt_id: int
    job_id: int
    input_version_id: int | None
    run_at: str | None
    status: MatchingStatus
    result: MatchingOutcome | ImportedMatchingResult
    origin: MatchingOrigin
    provenance: MatchingProvenance | None
    provider: str | None
    model: str | None
    prompt_hash: str | None
    source_db: str | None = field(default=None, repr=False)
    source_row_id: int | None = None
    source_hash: str | None = None
    request_usage: tuple[AIRequestUsage, ...] | None = None
    superseded_reason: str | None = None
    guard: MatchingGuard | None = None
    source_observation_version_id: int | None = None

    @property
    def superseded(self) -> bool:
        return self.superseded_reason is not None

    @property
    def score(self) -> int | None:
        if isinstance(self.result, (MatchingResult, ImportedMatchingResult)):
            score = self.result.match_score
            if type(score) is int and 0 <= score <= 100:
                return score
        return None

    @property
    def successful(self) -> bool:
        if self.status is MatchingStatus.SUCCEEDED:
            return True
        if isinstance(self.result, ImportedMatchingResult):
            return self.score is not None and (self.result.legacy_status or "IMPORTED").upper() in {
                "COMPLETED", "MATCHED", "IMPORTED", "SUCCEEDED"}
        return False


class Freshness(str, Enum):
    CURRENT = "current"
    OUTDATED = "outdated"
    UNKNOWN = "unknown"


@dataclass(frozen=True)
class MatchingFreshness:
    evidence: Freshness = Freshness.UNKNOWN
    instructions: Freshness = Freshness.UNKNOWN
    configuration: Freshness = Freshness.UNKNOWN

    @property
    def outdated(self) -> bool:
        return Freshness.OUTDATED in (self.evidence, self.instructions, self.configuration)


class MatchingApplicability(str, Enum):
    EFFECTIVE = "effective"
    CURRENT_VERSION = "current_version"
    HISTORICAL = "historical"
    IMPORTED_UNVERIFIED = "imported_unverified"
    UNSUCCESSFUL = "unsuccessful"
    SUPERSEDED = "superseded"


class MatchingReadinessReason(str, Enum):
    READY = "ready"
    ARCHIVED = "archived"
    NO_AI_ACCEPTANCE = "no_ai_acceptance"
    VERSION_UNAVAILABLE = "version_unavailable"
    BASIC_REJECTED = "basic_rejected"
    DETERMINISTIC_REQUIRED = "deterministic_required"
    RULES_OUTDATED = "rules_outdated"
    REQUIRED_DATA_MISSING = "required_data_missing"
    PROVENANCE_UNAVAILABLE = "provenance_unavailable"


@dataclass(frozen=True)
class MatchingReadiness:
    general_eligible: bool
    reason: MatchingReadinessReason

    @property
    def ready(self) -> bool:
        return self.reason is MatchingReadinessReason.READY


@dataclass(frozen=True)
class MatchingWriteResult:
    attempt: MatchingAttempt
    current_version_id: int | None

    @property
    def superseded(self) -> bool:
        return self.attempt.superseded

    @property
    def applies_to_current_version(self) -> bool:
        return (not self.superseded and self.current_version_id is not None
                and self.attempt.input_version_id == self.current_version_id)

    @property
    def applicable(self) -> bool:
        return self.attempt.status is MatchingStatus.SUCCEEDED and self.applies_to_current_version


@dataclass(frozen=True)
class MatchingCurrentState:
    job_id: int
    current_version_id: int | None
    readiness: MatchingReadiness
    latest_attempt: MatchingAttempt | None
    latest_successful: MatchingAttempt | None
    latest_native_successful: MatchingAttempt | None
    current_version_successful: MatchingAttempt | None
    effective_assessment: MatchingAttempt | None
    latest_unsuccessful: MatchingAttempt | None
    latest_imported_score: MatchingAttempt | None
    latest_imported_assessment: MatchingAttempt | None
    historical_assessment: MatchingAttempt | None
    freshness: MatchingFreshness
    screening_attempt_id: int | None
    deterministic_attempt_id: int | None
    screening_state: ScreeningState
    deterministic_ready: bool
    historical_import_ids: frozenset[int] = frozenset()

    @property
    def imported_only(self) -> bool:
        imported = self.latest_imported_assessment
        return (self.current_version_successful is None and imported is not None
                and imported.attempt_id not in self.historical_import_ids
                and (self.latest_native_successful is None or self.latest_native_successful.attempt_id < imported.attempt_id))

    @property
    def effective_score(self) -> int | None:
        return self.effective_assessment.score if self.effective_assessment else None

    @property
    def historical_score(self) -> int | None:
        return self.historical_assessment.score if self.historical_assessment else None

    @property
    def pending(self) -> bool:
        return self.readiness.ready and self.current_version_successful is None and not self.imported_only

    @property
    def outdated(self) -> bool:
        return self.readiness.ready and self.effective_assessment is not None and self.freshness.outdated

    def applicability(self, attempt: MatchingAttempt) -> MatchingApplicability:
        if attempt.job_id != self.job_id:
            raise ValueError("Assessment belongs to another job")
        if attempt.origin is MatchingOrigin.LEGACY_IMPORT:
            return (MatchingApplicability.HISTORICAL if attempt.attempt_id in self.historical_import_ids
                    else MatchingApplicability.IMPORTED_UNVERIFIED)
        if attempt.superseded:
            return MatchingApplicability.SUPERSEDED
        if not attempt.successful:
            return MatchingApplicability.UNSUCCESSFUL
        if attempt == self.effective_assessment:
            return MatchingApplicability.EFFECTIVE
        if attempt == self.current_version_successful:
            return MatchingApplicability.CURRENT_VERSION
        return MatchingApplicability.HISTORICAL


def compare_provenance(recorded: MatchingProvenance | None, current: MatchingProvenance | None) -> MatchingFreshness:
    if recorded is None or current is None:
        return MatchingFreshness()
    return MatchingFreshness(*(Freshness.CURRENT if getattr(recorded, name) == getattr(current, name)
                               else Freshness.OUTDATED for name in ("evidence", "instructions", "configuration")))


def _decode_provenance(data: dict | None) -> MatchingProvenance | None:
    if data is None:
        return None
    evidence = data["evidence"]
    return MatchingProvenance(
        CandidateEvidenceProvenance(evidence["fingerprint"], tuple(EvidenceSource(**item) for item in evidence["sources"])),
        MatchingInstructionProvenance(**data["instructions"]), MatchingConfigurationProvenance(**data["configuration"]))


@dataclass(frozen=True)
class MatchingExecutionCandidate:
    """State, vacancy data and guard captured in the same read transaction."""
    state: MatchingCurrentState
    snapshot: ScreeningJobSnapshot = field(repr=False)
    guard: MatchingGuard | None


@dataclass(frozen=True)
class MatchingJobView:
    job: ScreeningJobView
    state: MatchingCurrentState


class MatchingService:
    """Authoritative matching history. Paid writes always revalidate their guard."""

    def __init__(self, database_path: Path):
        self.database_path = Path(database_path)
        self.screening = ScreeningService(self.database_path)

    @staticmethod
    def _readiness(snapshot: ScreeningJobSnapshot, screening: ScreeningCurrentState,
                   rule_fingerprint: str | None, provenance: MatchingProvenance | None) -> MatchingReadiness:
        eligible = screening.matching_eligible
        deterministic = screening.latest_current_deterministic
        if snapshot.archived:
            reason = MatchingReadinessReason.ARCHIVED
        elif screening.state is ScreeningState.BASIC_REJECTED:
            reason = MatchingReadinessReason.BASIC_REJECTED
        elif snapshot.version_id is None:
            reason = MatchingReadinessReason.VERSION_UNAVAILABLE
        elif not eligible:
            reason = MatchingReadinessReason.NO_AI_ACCEPTANCE
        elif deterministic is None or deterministic.state is not ScreeningState.BASIC_PASSED:
            reason = MatchingReadinessReason.DETERMINISTIC_REQUIRED
        elif rule_fingerprint is None or deterministic.prompt_hash != rule_fingerprint:
            reason = MatchingReadinessReason.RULES_OUTDATED
        elif not all(isinstance(value, str) and value.strip() for value in (snapshot.title, snapshot.description)):
            reason = MatchingReadinessReason.REQUIRED_DATA_MISSING
        elif provenance is None:
            reason = MatchingReadinessReason.PROVENANCE_UNAVAILABLE
        else:
            reason = MatchingReadinessReason.READY
        return MatchingReadiness(eligible, reason)

    @staticmethod
    def _validate_inputs(rule_fingerprint, provenance):
        if rule_fingerprint is not None:
            _text(rule_fingerprint, "rule_fingerprint")
        if provenance is not None and not isinstance(provenance, MatchingProvenance):
            raise TypeError("Expected MatchingProvenance")

    def get_history(self, job_id: int) -> tuple[MatchingAttempt, ...]:
        _id(job_id, "job_id")
        with connect(self.database_path, require_existing=True) as db:
            db.execute("BEGIN")
            self.screening._require_job(db, job_id)
            return tuple(self._attempt_from_row(row) for row in db.execute(
                "SELECT * FROM matching_runs WHERE job_id=? ORDER BY id", (job_id,)))

    def get_latest_successful(self, job_id: int) -> MatchingAttempt | None:
        return self.get_current_state(job_id).latest_successful

    def get_current_state(self, job_id: int, *, rule_fingerprint: str | None = None,
                          provenance: MatchingProvenance | None = None) -> MatchingCurrentState:
        _id(job_id, "job_id")
        self._validate_inputs(rule_fingerprint, provenance)
        with connect(self.database_path, require_existing=True) as db:
            db.execute("BEGIN")
            return self._get_state(db, job_id, rule_fingerprint, provenance)

    def evaluate_readiness(self, job_id: int, *, rule_fingerprint: str | None = None,
                           provenance: MatchingProvenance | None = None) -> MatchingReadiness:
        return self.get_current_state(job_id, rule_fingerprint=rule_fingerprint, provenance=provenance).readiness

    def list_states(self, job_ids: tuple[int, ...] | None = None, *, rule_fingerprint: str | None = None,
                    provenance: MatchingProvenance | None = None,
                    allow_missing: bool = False) -> tuple[MatchingCurrentState, ...]:
        return tuple(view.state for view in self.list_job_views(job_ids, rule_fingerprint=rule_fingerprint,
                                                               provenance=provenance, allow_missing=allow_missing))

    def list_job_views(self, job_ids: tuple[int, ...] | None = None, *, rule_fingerprint: str | None = None,
                       provenance: MatchingProvenance | None = None,
                       allow_missing: bool = False) -> tuple[MatchingJobView, ...]:
        """Matching and screening read models from one consistent bulk read."""
        self._validate_inputs(rule_fingerprint, provenance)
        if job_ids is not None:
            for job_id in job_ids:
                _id(job_id, "job_id")
        selected = set(job_ids) if job_ids is not None else None
        with connect(self.database_path, require_existing=True) as db:
            db.execute("BEGIN")
            views = self.screening.read_job_views(db, job_ids)
            if selected is not None:
                missing = selected - {view.job_id for view in views}
                if missing and not allow_missing:
                    raise KeyError(f"Canonical job not found: {min(missing)}")
            candidates = self._candidate_attempts(db, job_ids)
            historical = self._historical_imports(db, candidates, {view.job_id: view.snapshot.version_id for view in views})
            return tuple(MatchingJobView(view, self._state(view.snapshot, view.state, candidates.get(view.job_id, ()),
                                     rule_fingerprint, provenance, historical.get(view.job_id, frozenset()))) for view in views
                         if selected is None or view.job_id in selected)

    def get_job_detail(self, job_id: int, *, rule_fingerprint: str | None = None,
                       provenance: MatchingProvenance | None = None):
        """Read individual history and its applicability in one transaction."""
        _id(job_id, "job_id")
        self._validate_inputs(rule_fingerprint, provenance)
        with connect(self.database_path, require_existing=True) as db:
            db.execute("BEGIN")
            state = self._get_state(db, job_id, rule_fingerprint, provenance)
            history = tuple(self._attempt_from_row(row) for row in db.execute(
                "SELECT * FROM matching_runs WHERE job_id=? ORDER BY id", (job_id,)))
            historical = self._historical_imports(db, {job_id: history}, {job_id: state.current_version_id})
            return replace(state, historical_import_ids=historical.get(job_id, frozenset())), history

    def list_eligible_job_ids(self) -> tuple[int, ...]:
        if not self.database_path.is_file():
            raise ValueError("Database file does not exist")
        return self.screening.list_matching_eligible_job_ids()

    def list_ready_job_ids(self, *, rule_fingerprint: str, provenance: MatchingProvenance) -> tuple[int, ...]:
        return tuple(state.job_id for state in self.list_states(rule_fingerprint=rule_fingerprint, provenance=provenance)
                     if state.readiness.ready)

    def _get_state(self, db, job_id, rule_fingerprint, provenance):
        state, _ = self._read_state_and_snapshot(db, job_id, rule_fingerprint, provenance)
        return state

    def _read_state_and_snapshot(self, db, job_id, rule_fingerprint, provenance):
        job = self.screening._require_job(db, job_id)
        snapshot = read_screening_snapshot(db, job_id)
        screening = self.screening._current_state(db, job)
        candidates = self._candidate_attempts(db, (job_id,))
        historical = self._historical_imports(db, candidates, {job_id: snapshot.version_id})
        state = self._state(snapshot, screening, candidates.get(job_id, ()), rule_fingerprint, provenance,
                            historical.get(job_id, frozenset()))
        return state, snapshot

    @staticmethod
    def _historical_imports(db, candidates, current_versions):
        """Prove historical source content without fabricating assessment provenance.

        For source rows captured before observation associations were recorded, use
        the immutable raw snapshot hash and the matching import ledger. Unknown
        associations stay protected unless a later material scrape is proven.
        """
        imports = [attempt for attempts in candidates.values() for attempt in attempts
                   if attempt.origin is MatchingOrigin.LEGACY_IMPORT and current_versions.get(attempt.job_id) is not None]
        if not imports:
            return {}
        ledger = {row["id"]: bool(row["later_change"]) for row in db.execute("""SELECT m.id,
            EXISTS(SELECT 1 FROM job_observations o WHERE o.job_id=m.job_id
              AND julianday(o.observed_at)>julianday(a.imported_at)
              AND CASE WHEN json_valid(o.metadata_json) THEN json_extract(o.metadata_json,'$.material_changed') END=1
            ) AS later_change
            FROM matching_runs m JOIN assessment_import_ledger a
              ON a.source_db=m.source_db AND a.source_row_id=m.source_row_id AND a.source_hash=m.source_hash
              AND a.assessment_type='matching'
            JOIN migration_ledger l ON l.source_db=a.source_db AND l.source_row_id=a.source_row_id AND l.job_id=m.job_id
            WHERE m.id IN (SELECT value FROM json_each(?))""", (json.dumps([a.attempt_id for a in imports]),))}
        historical = {}
        for attempt in imports:
            if ledger.get(attempt.attempt_id, False):
                historical.setdefault(attempt.job_id, set()).add(attempt.attempt_id)
        imports = [attempt for attempt in imports if not ledger.get(attempt.attempt_id, False)
                   and (attempt.input_version_id is not None or attempt.attempt_id in ledger)]
        if not imports:
            return {key: frozenset(ids) for key, ids in historical.items()}
        versions = {}
        native_changes = set()
        for row in db.execute("""SELECT v.job_id,v.id,v.snapshot_json,
            EXISTS(SELECT 1 FROM job_observations o WHERE o.job_id=v.job_id AND o.observed_at=v.observed_at
              AND CASE WHEN json_valid(o.metadata_json) THEN json_extract(o.metadata_json,'$.material_changed') END=1
            ) AS material_change
            FROM job_versions v WHERE v.job_id IN (SELECT value FROM json_each(?)) ORDER BY v.job_id,v.id""",
                              (json.dumps(sorted({a.job_id for a in imports})),)):
            try:
                snapshot = json.loads(row["snapshot_json"])
            except (TypeError, ValueError):
                continue
            if isinstance(snapshot, dict):
                versions.setdefault(row["job_id"], {})[row["id"]] = snapshot
                if row["material_change"] and "search" in snapshot and "url" in snapshot:
                    native_changes.add(row["id"])
        for attempt in imports:
            job_versions = versions.get(attempt.job_id, {})
            current_id = current_versions[attempt.job_id]
            source_id = attempt.input_version_id
            if source_id is None and attempt.attempt_id in ledger:
                source_id = attempt.source_observation_version_id
                if source_id not in job_versions:
                    source_id = next((vid for vid, raw in job_versions.items()
                                      if raw.get("id") == attempt.source_row_id and _source_hash(raw) == attempt.source_hash), None)
            source_snapshot = job_versions.get(source_id)
            changed = ledger.get(attempt.attempt_id, False)
            if source_snapshot is not None and source_id < current_id:
                for vid, snapshot in job_versions.items():
                    if not source_id < vid <= current_id:
                        continue
                    if vid in native_changes:
                        changed = True
                        break
                    try:
                        changed |= any(material_text(snapshot[key]) != material_text(source_snapshot[key])
                                       for key in ("title", "company", "location", "country", "date_text", "description")
                                       if key in snapshot and key in source_snapshot)
                    except ValueError:
                        continue
                    if changed:
                        break
            if changed:
                historical.setdefault(attempt.job_id, set()).add(attempt.attempt_id)
        return {key: frozenset(ids) for key, ids in historical.items()}

    def _candidate_attempts(self, db: sqlite3.Connection, job_ids=None) -> dict[int, tuple[MatchingAttempt, ...]]:
        """Select only the IDs needed for state; decode each selected payload once."""
        condition = "WHERE job_id IN (SELECT value FROM json_each(?))" if job_ids is not None else ""
        assessment_condition = "WHERE m.job_id IN (SELECT value FROM json_each(?))" if job_ids is not None else ""
        args = (json.dumps(list(job_ids)),) if job_ids is not None else ()
        rows = db.execute(f"""WITH versions AS (
            SELECT job_id,MAX(id) AS version_id FROM job_versions {condition} GROUP BY job_id
        ), classified AS (
            SELECT m.*, (m.source_db IS NOT NULL OR m.legacy_score IS NOT NULL OR m.legacy_level IS NOT NULL
                         OR m.legacy_strengths IS NOT NULL OR m.legacy_gaps IS NOT NULL OR m.legacy_reason IS NOT NULL
                         OR COALESCE(m.status,'') IN ('COMPLETED','MATCHED','IMPORTED','PENDING')) AS imported
            FROM matching_runs m {assessment_condition}
        ), latest AS (
            SELECT m.job_id,MAX(m.id) AS latest_id,
                MAX(CASE WHEN NOT m.imported AND m.status='SUCCEEDED' THEN m.id END) AS native_success,
                MAX(CASE WHEN NOT m.imported AND m.status='SUCCEEDED'
                         AND m.input_version_id=v.version_id THEN m.id END) AS current_success,
                MAX(CASE WHEN UPPER(m.status) IN ('FAILED','SKIPPED','SUPERSEDED_FAILED','SUPERSEDED_SKIPPED') THEN m.id END) AS unsuccessful,
                MAX(CASE WHEN m.imported AND m.legacy_score IS NOT NULL THEN m.id END) AS imported_score,
                MAX(CASE WHEN m.imported AND (m.legacy_score IS NOT NULL OR m.legacy_level IS NOT NULL
                    OR m.legacy_strengths IS NOT NULL OR m.legacy_gaps IS NOT NULL OR m.legacy_reason IS NOT NULL
                    OR UPPER(m.status) IN ('COMPLETED','MATCHED','SUCCEEDED')) THEN m.id END) AS imported_assessment,
                MAX(CASE WHEN m.imported AND m.legacy_score BETWEEN 0 AND 100
                    AND typeof(m.legacy_score)='integer' AND UPPER(COALESCE(m.status,'IMPORTED'))
                    IN ('MATCHED','COMPLETED','IMPORTED','SUCCEEDED') THEN m.id END) AS imported_success
            FROM classified m LEFT JOIN versions v ON v.job_id=m.job_id GROUP BY m.job_id
        ) SELECT m.* FROM latest l JOIN matching_runs m ON m.id IN (
          l.latest_id,l.native_success,l.current_success,l.unsuccessful,l.imported_score,l.imported_assessment,l.imported_success)
        ORDER BY m.job_id,m.id""", args + args)
        result = {}
        for row in rows:
            result.setdefault(row["job_id"], []).append(self._attempt_from_row(row))
        return {job_id: tuple(attempts) for job_id, attempts in result.items()}

    @classmethod
    def _state(cls, snapshot, screening, attempts, rule_fingerprint, provenance, historical_import_ids=frozenset()):
        newest = tuple(reversed(attempts))
        latest = next(iter(newest), None)
        successful = next((attempt for attempt in newest if attempt.successful), None)
        native_successful = next((attempt for attempt in newest if attempt.status is MatchingStatus.SUCCEEDED), None)
        current = next((attempt for attempt in newest if attempt.status is MatchingStatus.SUCCEEDED
                        and snapshot.version_id is not None and attempt.input_version_id == snapshot.version_id), None)
        readiness = cls._readiness(snapshot, screening, rule_fingerprint, provenance)
        effective = current if readiness.general_eligible else None
        unsuccessful = next((item for item in newest if isinstance(item.result, (MatchingFailure, MatchingSkip))
                             or isinstance(item.result, ImportedMatchingResult) and (item.result.legacy_status or "").upper()
                             in {"FAILED", "SKIPPED"}), None)
        imported = next((item for item in newest if item.origin is MatchingOrigin.LEGACY_IMPORT
                         and isinstance(item.result, ImportedMatchingResult) and item.result.match_score is not None), None)
        imported_assessment = next((item for item in newest if isinstance(item.result, ImportedMatchingResult)
                                    and (any(value is not None for value in (item.result.match_score, item.result.match_level,
                                         item.result.strengths, item.result.skill_gaps, item.result.match_reason))
                                         or (item.result.legacy_status or "").upper() in {"COMPLETED", "MATCHED", "SUCCEEDED"})), None)
        historical = next((item for item in newest if item != effective and (
            item.successful or item == imported and item.score is not None)), None)
        return MatchingCurrentState(snapshot.job_id, snapshot.version_id, readiness, latest, successful, native_successful,
                                    current, effective, unsuccessful, imported, imported_assessment, historical,
                                    compare_provenance(current.provenance if current else None, provenance),
                                    screening.effective_attempt.attempt_id if screening.effective_attempt else None,
                                    screening.latest_current_deterministic.attempt_id if screening.latest_current_deterministic else None,
                                    screening.state,
                                    snapshot.version_id is not None and rule_fingerprint is not None
                                    and screening.deterministic_current(rule_fingerprint)
                                    and screening.latest_current_deterministic.state is ScreeningState.BASIC_PASSED,
                                    historical_import_ids)

    def inspect_execution(self, job_id: int, *, rule_fingerprint: str,
                          provenance: MatchingProvenance) -> MatchingExecutionCandidate:
        _id(job_id, "job_id")
        self._validate_inputs(rule_fingerprint, provenance)
        with connect(self.database_path, require_existing=True) as db:
            db.execute("BEGIN")
            state, snapshot = self._read_state_and_snapshot(db, job_id, rule_fingerprint, provenance)
            guard = self._guard_from_state(state, rule_fingerprint, provenance) if state.readiness.ready else None
            return MatchingExecutionCandidate(state, snapshot, guard)

    def capture_guard(self, job_id: int, *, rule_fingerprint: str, provenance: MatchingProvenance) -> MatchingGuard:
        candidate = self.inspect_execution(job_id, rule_fingerprint=rule_fingerprint, provenance=provenance)
        if candidate.guard is None:
            raise ValueError(f"Matching is not ready: {candidate.state.readiness.reason.value}")
        return candidate.guard

    @staticmethod
    def _guard_from_state(state, rule_fingerprint, provenance):
        return MatchingGuard(state.job_id, state.current_version_id, state.screening_attempt_id,
                             state.deterministic_attempt_id, rule_fingerprint,
                             state.current_version_successful.attempt_id if state.current_version_successful else None,
                             provenance)

    def record_success(self, guard: MatchingGuard, result: MatchingResult, *,
                       request_usage: tuple[AIRequestUsage, ...] | None = None) -> MatchingWriteResult:
        if not isinstance(result, MatchingResult):
            raise TypeError("Expected MatchingResult")
        return self.record_guarded_outcome(guard, result, request_usage=request_usage)

    def record_failed_attempt(self, job_id: int, result: MatchingFailure, *, input_version_id: int | None = None,
                              provenance: MatchingProvenance | None = None,
                              request_usage: tuple[AIRequestUsage, ...] | None = None) -> MatchingWriteResult:
        if not isinstance(result, MatchingFailure):
            raise TypeError("Expected MatchingFailure")
        return self._record(job_id, result, input_version_id, provenance, request_usage, None)

    def record_skipped_attempt(self, job_id: int, result: MatchingSkip, *, input_version_id: int | None = None,
                               provenance: MatchingProvenance | None = None,
                               request_usage: tuple[AIRequestUsage, ...] | None = None) -> MatchingWriteResult:
        if not isinstance(result, MatchingSkip):
            raise TypeError("Expected MatchingSkip")
        return self._record(job_id, result, input_version_id, provenance, request_usage, None)

    def record_guarded_outcome(self, guard: MatchingGuard, result: MatchingOutcome, *,
                               request_usage: tuple[AIRequestUsage, ...] | None = None) -> MatchingWriteResult:
        if not isinstance(guard, MatchingGuard):
            raise TypeError("Expected MatchingGuard")
        return self._record(guard.job_id, result, guard.version_id, guard.provenance, request_usage, guard)

    def _record(self, job_id, result, version_id, provenance, usage, guard):
        _id(job_id, "job_id")
        self._validate_inputs(None, provenance)
        if usage is not None and (not isinstance(usage, tuple) or any(not isinstance(item, AIRequestUsage) for item in usage)):
            raise TypeError("request_usage must contain AIRequestUsage records")
        if isinstance(result, MatchingResult):
            if guard is None:
                raise ValueError("Successful matching requires a captured guard")
            status = MatchingStatus.SUCCEEDED
        elif isinstance(result, MatchingFailure):
            status = MatchingStatus.FAILED
        elif isinstance(result, MatchingSkip):
            status = MatchingStatus.SKIPPED
        else:
            raise TypeError("Unsupported matching outcome")
        with connect(self.database_path, require_existing=True) as db:
            db.execute("BEGIN IMMEDIATE")
            self.screening._require_job(db, job_id)
            if version_id is not None:
                self.screening._validate_version(db, job_id, version_id, None)
            state = self._get_state(db, job_id, guard.rule_fingerprint if guard else None, provenance)
            reason = None
            if guard is not None:
                if state.current_version_id != guard.version_id:
                    reason = "version_changed"
                elif not state.readiness.ready:
                    reason = state.readiness.reason.value
                elif self._guard_from_state(state, guard.rule_fingerprint, provenance) != guard:
                    reason = "assessment_context_changed"
                if reason is not None:
                    status = MatchingStatus(f"SUPERSEDED_{status.value}")
            payload = {"schema_version": PAYLOAD_VERSION, "result": asdict(result),
                       "provenance": asdict(provenance) if provenance else None,
                       "superseded_reason": reason,
                       "guard": {key: value for key, value in asdict(guard).items() if key != "provenance"} if guard else None,
                       "request_usage": [asdict(item) for item in usage] if usage is not None else None}
            metadata = provenance.configuration if provenance else None
            cursor = db.execute("""INSERT INTO matching_runs
                (job_id,run_at,prompt_hash,provider,model,input_version_id,result_json,status,error)
                VALUES(?,?,?,?,?,?,?,?,?)""", (job_id, datetime.now(timezone.utc).isoformat(timespec="seconds"),
                provenance.instructions.prompt_fingerprint if provenance else None,
                metadata.provider if metadata else None, metadata.model if metadata else None, version_id,
                json.dumps(payload, ensure_ascii=False, sort_keys=True), status.value,
                result.error_message if isinstance(result, MatchingFailure) else None))
            attempt = self._attempt_from_row(db.execute("SELECT * FROM matching_runs WHERE id=?", (cursor.lastrowid,)).fetchone())
            return MatchingWriteResult(attempt, state.current_version_id)

    @staticmethod
    def _attempt_from_row(row) -> MatchingAttempt:
        base = dict(attempt_id=row["id"], job_id=row["job_id"], input_version_id=row["input_version_id"], run_at=row["run_at"],
                    provider=row["provider"], model=row["model"], prompt_hash=row["prompt_hash"])
        if (row["source_db"] is not None or row["status"] in {"COMPLETED", "MATCHED", "IMPORTED", "PENDING"}
                or any(row[field] is not None for field in ("legacy_score", "legacy_level", "legacy_strengths",
                                                          "legacy_gaps", "legacy_reason"))):
            result = ImportedMatchingResult(row["legacy_score"], row["legacy_level"], row["legacy_strengths"],
                                            row["legacy_gaps"], row["legacy_reason"], row["status"])
            try:
                observation_id = json.loads(row["result_json"]).get("source_observation_version_id")
                if type(observation_id) is not int or observation_id < 1:
                    observation_id = None
            except (TypeError, ValueError, AttributeError):
                observation_id = None
            return MatchingAttempt(**base, status=MatchingStatus.IMPORTED, result=result, origin=MatchingOrigin.LEGACY_IMPORT,
                                   provenance=None, source_db=row["source_db"], source_row_id=row["source_row_id"],
                                   source_hash=row["source_hash"], source_observation_version_id=observation_id)
        try:
            status = MatchingStatus(row["status"])
            payload = json.loads(row["result_json"])
            if type(payload["schema_version"]) is not int or payload["schema_version"] != PAYLOAD_VERSION:
                raise ValueError("Unsupported matching result version")
            result_data = payload["result"]
            if status in {MatchingStatus.SUCCEEDED, MatchingStatus.SUPERSEDED_SUCCEEDED}:
                result = MatchingResult(**{**result_data, "match_level": MatchLevel(result_data["match_level"])})
            elif status in {MatchingStatus.FAILED, MatchingStatus.SUPERSEDED_FAILED}:
                result = MatchingFailure(**result_data)
            elif status in {MatchingStatus.SKIPPED, MatchingStatus.SUPERSEDED_SKIPPED}:
                result = MatchingSkip(**result_data)
            else:
                raise ValueError("Invalid native matching status")
            provenance = _decode_provenance(payload["provenance"])
            guard_data = payload["guard"]
            guard = MatchingGuard(**guard_data, provenance=provenance) if guard_data else None
            reason = payload["superseded_reason"]
            if (reason is not None) != status.value.startswith("SUPERSEDED_"):
                raise ValueError("Inconsistent superseded status")
            if isinstance(result, MatchingResult) and (guard is None or provenance is None or row["input_version_id"] is None):
                raise ValueError("Successful matching provenance is missing")
            if guard is not None and (guard.job_id != row["job_id"] or guard.version_id != row["input_version_id"]
                                      or guard.provenance != provenance):
                raise ValueError("Inconsistent matching guard")
            if provenance is not None and (row["prompt_hash"] != provenance.instructions.prompt_fingerprint
                    or row["provider"] != provenance.configuration.provider or row["model"] != provenance.configuration.model):
                raise ValueError("Inconsistent matching metadata")
            raw_usage = payload["request_usage"]
            usage = tuple(AIRequestUsage(item["response_received"], TokenUsage(**item["tokens"]), item["error_code"])
                          for item in raw_usage) if raw_usage is not None else None
        except (ValueError, KeyError, TypeError, AttributeError) as exc:
            raise ValueError(f"Invalid native matching record {row['id']}") from exc
        return MatchingAttempt(**base, status=status, result=result, origin=MatchingOrigin.NATIVE,
                               provenance=provenance, request_usage=usage, superseded_reason=reason, guard=guard)
