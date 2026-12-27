"""Canonical, Qt-independent recruitment records and append-only application events."""
from __future__ import annotations

from dataclasses import asdict, dataclass, field, replace
from datetime import date, datetime, timezone
from enum import Enum
import json
from pathlib import Path
import re
import uuid

from ..data import connect, material_text, normalize_url, validate_application_database
from .jobs import read_screening_snapshot
from .matching import MatchingService, MatchingResult, ImportedMatchingResult, MatchingProvenance, compare_provenance


class ApplicationError(ValueError):
    """Invalid application operation or relationship."""


class ApplicationNotFound(ApplicationError):
    """The selected record no longer exists."""


class RecruitmentStatus(str, Enum):
    PREPARING = "Preparing"
    READY = "Ready to submit"
    APPLIED = "Applied"
    ASSESSMENT = "Assessment"
    INTERVIEW = "Interview"
    OFFER = "Offer"
    REJECTED = "Rejected"
    WITHDRAWN = "Withdrawn"
    NO_RESPONSE = "No response"


class EventType(str, Enum):
    CREATED = "application_created"
    STORAGE_ASSIGNED = "application_storage_assigned"
    INTERVIEW_ROUND_CORRECTED = "interview_round_corrected"
    SUBMITTED = "submitted"
    SUBMISSION_CORRECTED = "submission_corrected"
    STATUS_CHANGED = "status_changed"
    STATUS_CORRECTED = "status_corrected"
    RESPONSE = "response_received"
    ASSESSMENT_SCHEDULED = "assessment_scheduled"
    ASSESSMENT_COMPLETED = "assessment_completed"
    INTERVIEW_SCHEDULED = "interview_scheduled"
    INTERVIEW_COMPLETED = "interview_completed"
    OFFER = "offer_received"
    REJECTION = "rejection_recorded"
    WITHDRAWAL = "withdrawal_recorded"
    NO_RESPONSE = "no_response_recorded"
    NOTES = "notes_updated"
    PREPARATION_MATCH_CHANGED = "preparation_match_changed"
    ARCHIVED = "archived"
    RESTORED = "restored"
    DOCUMENT_RESERVED = "document_reserved"
    DOCUMENT_REGISTERED = "document_registered"
    DOCUMENT_FAILED = "document_publication_failed"
    DOCUMENT_APPROVED = "document_approved"
    GENERATION_CREATED = "generation_created"
    GENERATION_FINISHED = "generation_finished"


def now() -> str:
    return datetime.now(timezone.utc).isoformat()


def positive_id(value, name="identity"):
    if type(value) is not int or value < 1:
        raise ApplicationError(f"{name} must be a positive integer")
    return value


def required_text(value, name, maximum=100000):
    if not isinstance(value, str) or not value.strip() or len(value) > maximum or "\x00" in value:
        raise ApplicationError(f"Invalid {name}")
    return value


def optional_text(value, name, maximum=100000):
    return None if value is None else required_text(value, name, maximum)


def fingerprint(value, *, optional=True):
    if value is None and optional:
        return None
    if not isinstance(value, str) or re.fullmatch(r"[0-9a-f]{64}", value) is None:
        raise ApplicationError("Expected a lowercase SHA-256 fingerprint")
    return value


def json_text(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


def occurrence(value: str | None) -> tuple[str | None, str]:
    """Preserve date-only precision, or require an offset on a full timestamp."""
    if value is None:
        return None, "unknown"
    try:
        if not isinstance(value, str):
            raise ValueError
        if re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
            return date.fromisoformat(value).isoformat(), "date"
        if not re.match(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}", value):
            raise ValueError
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            raise ValueError
        return parsed.isoformat(), "timestamp"
    except (ValueError, TypeError) as exc:
        raise ApplicationError("Use an ISO date or timezone-aware timestamp") from exc


def known_after(value, boundary):
    """Unknown/legacy malformed dates cannot demonstrate temporal ordering."""
    if not value or not boundary:
        return False
    try:
        left, lp = occurrence(value)
        right, rp = occurrence(boundary)
        if lp == rp == "timestamp":
            return datetime.fromisoformat(left) > datetime.fromisoformat(right)
        return date.fromisoformat(left[:10]) > date.fromisoformat(right[:10])
    except ApplicationError:
        return False


def require_application(db, application_id):
    row = db.execute("SELECT * FROM applications WHERE id=?", (positive_id(application_id),)).fetchone()
    if row is None:
        raise ApplicationNotFound("Application not found")
    return row


def require_owned(db, table, identity, application_id):
    """Internal table names only; verify ownership rather than just existence."""
    row = db.execute(f"SELECT * FROM {table} WHERE id=? AND application_id=?", (identity, application_id)).fetchone()
    if row is None:
        raise ApplicationError("Reference is missing or belongs to another application")
    return row


def append_event(db, application_id, event_type, *, occurred_at=None, note=None,
                 previous=None, new=None, document_id=None, run_id=None, metadata=None):
    recorded = now()
    actual, precision = occurrence(occurred_at)
    # Legacy NOT NULL column remains a compatibility timestamp only. The new
    # authoritative occurrence is nullable and precision is explicit.
    cursor = db.execute("""INSERT INTO application_events
        (application_id, document_id, event_type, occurred_at, note, actual_occurred_at,
         recorded_at, date_precision, previous_status, new_status, generation_run_id, metadata_json)
        VALUES(?,?,?,?,?,?,?,?,?,?,?,?)""",
        (application_id, document_id, event_type.value, actual or recorded, note, actual,
         recorded, precision, previous, new, run_id, json_text(metadata) if metadata is not None else None))
    return cursor.lastrowid


@dataclass(frozen=True)
class VacancySnapshot:
    company: str | None
    title: str | None
    url: str | None = None
    location: str | None = None
    country: str | None = None
    description: str | None = field(default=None, repr=False)
    original_job_id: int | None = None
    version_id: int | None = None
    captured_at: str | None = None
    origin: str = "manual"


@dataclass(frozen=True)
class ApplicationRecord:
    id: int
    storage_key: str
    job_id: int | None
    vacancy: VacancySnapshot
    raw_status: str
    applied_at: str | None
    submission_date_precision: str
    submission_recorded_at: str | None
    notes: str | None = field(repr=False)
    created_at: str
    updated_at: str
    archived_at: str | None
    preparation_match_json: str | None = field(repr=False)
    submission_match_json: str | None = field(repr=False)
    submission_documents_json: str | None = field(repr=False)

    @property
    def status(self) -> RecruitmentStatus | None:
        try:
            return RecruitmentStatus(self.raw_status)
        except ValueError:
            return None

    @property
    def submitted(self) -> bool:
        # A legacy status alone is not newly established submission evidence.
        return self.submission_recorded_at is not None


@dataclass(frozen=True)
class ApplicationEvent:
    id: int
    application_id: int
    event_type: str
    actual_occurred_at: str | None
    recorded_at: str | None
    date_precision: str
    previous_status: str | None
    new_status: str | None
    document_id: int | None
    generation_run_id: str | None
    note: str | None = field(repr=False)
    metadata_json: str | None = field(repr=False)
    legacy_occurred_at: str


@dataclass(frozen=True)
class ApplicationSummary:
    application: ApplicationRecord
    document_count: int
    published_documents: int
    approved_documents: int
    latest_run_status: str | None
    latest_activity: str
    recruitment: object = None


PRE_SUBMISSION = {RecruitmentStatus.PREPARING, RecruitmentStatus.READY}
ACTIVE_RECRUITMENT = {RecruitmentStatus.APPLIED, RecruitmentStatus.ASSESSMENT,
                      RecruitmentStatus.INTERVIEW, RecruitmentStatus.NO_RESPONSE}
POST_SUBMISSION = ACTIVE_RECRUITMENT | {RecruitmentStatus.OFFER, RecruitmentStatus.REJECTED, RecruitmentStatus.WITHDRAWN}
RECRUITMENT_EVENTS = {EventType.RESPONSE: None, EventType.ASSESSMENT_SCHEDULED: None,
                      EventType.ASSESSMENT_COMPLETED: RecruitmentStatus.ASSESSMENT,
                      EventType.INTERVIEW_SCHEDULED: None, EventType.INTERVIEW_COMPLETED: RecruitmentStatus.INTERVIEW,
                      EventType.OFFER: RecruitmentStatus.OFFER, EventType.REJECTION: RecruitmentStatus.REJECTED,
                      EventType.WITHDRAWAL: RecruitmentStatus.WITHDRAWN, EventType.NO_RESPONSE: RecruitmentStatus.NO_RESPONSE}


def _record(row):
    vacancy = VacancySnapshot(row["company_snapshot"], row["title_snapshot"], row["source_url_snapshot"],
                              row["location_snapshot"], row["country_snapshot"], row["description_snapshot"],
                              row["snapshot_job_id"], row["snapshot_version_id"], row["snapshot_at"], row["snapshot_origin"])
    return ApplicationRecord(row["id"], row["storage_key"], row["job_id"], vacancy, row["status"], row["applied_at"],
                             row["submission_date_precision"], row["submission_recorded_at"], row["notes"], row["created_at"],
                             row["updated_at"], row["archived_at"], row["preparation_match_json"],
                             row["submission_match_json"], row["submission_documents_json"])


class ApplicationService:
    def __init__(self, database_path: Path):
        self.database_path = Path(database_path)
        validate_application_database(self.database_path)
        self.matching = MatchingService(self.database_path)

    def _matching_snapshot(self, db, job_id, assessment_id, provenance=None):
        if assessment_id is None:
            return None
        positive_id(assessment_id, "assessment ID")
        self.matching._validate_inputs(None, provenance)
        if job_id is None:
            raise ApplicationError("A manual application has no matching assessment")
        row = db.execute("SELECT * FROM matching_runs WHERE id=? AND job_id=?", (assessment_id, job_id)).fetchone()
        if row is None:
            raise ApplicationError("Matching assessment belongs to another vacancy or is unavailable")
        attempt = self.matching._attempt_from_row(row)
        if not isinstance(attempt.result, (MatchingResult, ImportedMatchingResult)):
            raise ApplicationError("Matching assessment has no suitability result")
        state = self.matching._get_state(db, job_id, None, provenance)
        historical = self.matching._historical_imports(db, {job_id: (attempt,)}, {job_id: state.current_version_id})
        state = replace(state, historical_import_ids=historical.get(job_id, frozenset()))
        freshness = compare_provenance(attempt.provenance, provenance)
        level = attempt.result.match_level
        return {"schema_version": 1, "assessment_id": assessment_id, "job_id": job_id,
                "version_id": attempt.input_version_id, "assessment_at": attempt.run_at,
                "captured_at": now(), "score": attempt.result.match_score,
                "level": level.value if isinstance(level, Enum) else level,
                "origin": attempt.origin.value, "status": attempt.status.value,
                "applicability": state.applicability(attempt).value,
                "freshness": asdict(freshness), "provider": attempt.provider, "model": attempt.model,
                "prompt_hash": attempt.prompt_hash, "provenance": asdict(attempt.provenance) if attempt.provenance else None,
                "source_row_id": attempt.source_row_id, "source_hash": attempt.source_hash,
                "source_observation_version_id": attempt.source_observation_version_id}

    @staticmethod
    def _vacancy_snapshot(db, job_id, version_id=None):
        positive_id(job_id, "job ID")
        job = db.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone()
        if job is None:
            raise ApplicationNotFound("Canonical vacancy not found")
        verified = read_screening_snapshot(db, job_id).version_id
        if verified is not None:
            # Screening verifies its four inputs. Check the additional
            # application context when that version also records it.
            version = json.loads(db.execute("SELECT snapshot_json FROM job_versions WHERE id=? AND job_id=?", (verified, job_id)).fetchone()[0])
            try:
                if ("country" in version and material_text(version["country"]) != material_text(job["country"]) or
                        ("url" in version or "link" in version) and normalize_url(version.get("url") or version.get("link")) != normalize_url(job["url"])):
                    verified = None
            except (TypeError, ValueError, AttributeError):
                verified = None
        if version_id is not None and positive_id(version_id) != verified:
            raise ApplicationError("Requested vacancy version is not the verified current version")
        snapshot = VacancySnapshot(job["company"], job["title"], job["url"], job["location"], job["country"],
                                   job["description"], job_id, verified, now(),
                                   "canonical_verified" if verified is not None else "canonical_unverified")
        return snapshot

    def review_vacancy(self, job_id):
        with connect(self.database_path, require_existing=True) as db:
            db.execute("BEGIN")
            return self._vacancy_snapshot(db, job_id)

    def create_from_job(self, job_id: int, *, version_id=None, assessment_id=None,
                        current_matching_provenance: MatchingProvenance | None = None, notes=None,
                        expected_snapshot=None):
        with connect(self.database_path, require_existing=True) as db:
            db.execute("BEGIN IMMEDIATE")
            snapshot = self._vacancy_snapshot(db, job_id, version_id)
            if expected_snapshot is not None and replace(snapshot, captured_at=None) != replace(expected_snapshot, captured_at=None):
                raise ApplicationError("Vacancy changed since review; review again")
            match = self._matching_snapshot(db, job_id, assessment_id, current_matching_provenance)
            return self._create(db, snapshot, job_id, match, notes)

    def create_manual(self, *, company, title, url=None, location=None, country=None, description=None, notes=None):
        snapshot = VacancySnapshot(required_text(company, "company", 1000), required_text(title, "title", 1000),
                                   optional_text(url, "URL", 4096), optional_text(location, "location", 1000),
                                   optional_text(country, "country", 1000), optional_text(description, "description"),
                                   captured_at=now())
        with connect(self.database_path, require_existing=True) as db:
            db.execute("BEGIN IMMEDIATE")
            return self._create(db, snapshot, None, None, notes)

    @staticmethod
    def _create(db, snapshot, job_id, match, notes):
        stamp = now()
        cursor = db.execute("""INSERT INTO applications
            (job_id,storage_key,company_snapshot,title_snapshot,source_url_snapshot,location_snapshot,country_snapshot,
             description_snapshot,snapshot_job_id,snapshot_version_id,snapshot_at,snapshot_origin,notes,created_at,updated_at,preparation_match_json)
            VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (job_id, str(uuid.uuid4()), snapshot.company, snapshot.title, snapshot.url, snapshot.location, snapshot.country,
             snapshot.description, snapshot.original_job_id, snapshot.version_id, snapshot.captured_at, snapshot.origin,
             optional_text(notes, "notes"), stamp, stamp, json_text(match) if match is not None else None))
        # Capture first discovery at creation, rather than consulting a mutable vacancy later.
        from .processing_scope import discovery_date
        first_seen = db.execute("SELECT first_seen FROM jobs WHERE id=?", (job_id,)).fetchone() if job_id is not None else None
        scraped = discovery_date(first_seen[0]) if first_seen else None
        append_event(db, cursor.lastrowid, EventType.CREATED, occurred_at=stamp, new=RecruitmentStatus.PREPARING.value,
                     metadata={"scraped_date": scraped.isoformat()} if scraped else None)
        return _record(require_application(db, cursor.lastrowid))

    def get(self, application_id):
        with connect(self.database_path, require_existing=True) as db:
            return _record(require_application(db, application_id))

    def list_summaries(self, *, job_id=None, include_archived=False, metadata_only=False, recruitment_details=False, today=None):
        where, params = [], []
        if not include_archived:
            where.append("a.archived_at IS NULL")
        if job_id is not None:
            where.append("a.job_id=?")
            params.append(positive_id(job_id, "job ID"))
        # Aggregate once per table; never decode complete histories or read files.
        sql = """WITH docs AS (SELECT application_id, COUNT(*) AS n,
            SUM(publication_status='published') AS published FROM application_documents GROUP BY application_id),
            approvals AS (SELECT application_id, COUNT(DISTINCT document_id) AS n FROM application_events
                WHERE event_type='document_approved' GROUP BY application_id),
            latest_runs AS (SELECT application_id,status,ROW_NUMBER() OVER(PARTITION BY application_id ORDER BY created_at DESC,id DESC) AS rank
                FROM application_generation_runs),
            activity AS (SELECT application_id,MAX(recorded_at) AS latest FROM application_events GROUP BY application_id)
            SELECT a.*,COALESCE(d.n,0) AS doc_count,COALESCE(d.published,0) AS published_count,
            COALESCE(p.n,0) AS approved_count,r.status AS run_status,
            COALESCE(activity.latest,a.updated_at) AS latest_activity
            FROM applications a LEFT JOIN docs d ON d.application_id=a.id
            LEFT JOIN approvals p ON p.application_id=a.id LEFT JOIN latest_runs r ON r.application_id=a.id AND r.rank=1
            LEFT JOIN activity ON activity.application_id=a.id"""
        if metadata_only:
            sql = sql.replace("SELECT a.*,", """SELECT a.id,a.storage_key,a.job_id,a.company_snapshot,a.title_snapshot,
                a.source_url_snapshot,a.location_snapshot,a.country_snapshot,NULL AS description_snapshot,
                a.snapshot_job_id,a.snapshot_version_id,a.snapshot_at,a.snapshot_origin,a.status,a.applied_at,
                a.submission_date_precision,a.submission_recorded_at,NULL AS notes,a.created_at,a.updated_at,a.archived_at,
                a.preparation_match_json,a.submission_match_json,a.submission_documents_json,""")
        if where:
            sql += " WHERE " + " AND ".join(where)
        sql += " ORDER BY latest_activity DESC,a.id DESC"
        with connect(self.database_path, require_existing=True) as db:
            if recruitment_details:
                db.execute("BEGIN")
            summaries = tuple(ApplicationSummary(_record(row), row["doc_count"], row["published_count"], row["approved_count"],
                                                row["run_status"], row["latest_activity"]) for row in db.execute(sql, params))
            if not recruitment_details:
                return summaries
            from .recruitment_progress import progression
            history = self._recruitment_history(db)
            return tuple(replace(item, recruitment=progression(item.application,
                history.get(item.application.id, ()), today=today)) for item in summaries)

    @staticmethod
    def _recruitment_history(db, application_id=None):
        from .recruitment_progress import RELEVANT
        query = ("SELECT id,application_id,event_type,actual_occurred_at,date_precision,previous_status,new_status,metadata_json "
                 "FROM application_events WHERE event_type IN (" + ",".join("?" for _ in RELEVANT) + ")")
        params = list(sorted(RELEVANT))
        if application_id is not None:
            query += " AND application_id=?"
            params.append(application_id)
        result = {}
        for event in db.execute(query + " ORDER BY id", params):
            result.setdefault(event["application_id"], []).append(event)
        return result

    def recruitment_progress(self, application_id, *, today=None):
        from .recruitment_progress import progression
        with connect(self.database_path, require_existing=True) as db:
            db.execute("BEGIN")
            record = _record(require_application(db, application_id))
            return progression(record, self._recruitment_history(db, application_id).get(application_id, ()), today=today)

    def apply_inactivity(self, reviewed, *, today=None):
        """Apply only explicitly selected, still-identical review candidates."""
        from .recruitment_progress import progression, InactivityCandidate
        today = today or date.today()
        reviewed = tuple(reviewed)
        if any(not isinstance(item, InactivityCandidate) for item in reviewed) or len({i.application_id for i in reviewed}) != len(reviewed):
            raise ApplicationError("Review individual inactivity candidates before applying outcomes")
        applied, skipped = [], []
        with connect(self.database_path, require_existing=True) as db:
            db.execute("BEGIN IMMEDIATE")
            for item in reviewed:
                try:
                    row = require_application(db, item.application_id)
                except ApplicationNotFound:
                    skipped.append(item.application_id)
                    continue
                current = progression(_record(row), self._recruitment_history(db, item.application_id).get(item.application_id, ()), today=today).inactive
                if current != item:
                    skipped.append(item.application_id)
                    continue
                self._transition(db, row, RecruitmentStatus.NO_RESPONSE, EventType.NO_RESPONSE, None,
                    "No recruitment progress for at least two calendar months", metadata={
                        "inferred": True, "policy": "two_calendar_months_v1", "inference_date": today.isoformat(),
                        "last_activity_date": item.last_activity.isoformat(), "eligible_on": item.eligible_on.isoformat()})
                applied.append(item.application_id)
        return tuple(applied), tuple(skipped)

    def find_for_job(self, job_id):
        return self.list_summaries(job_id=job_id, include_archived=True)

    def event_history(self, application_id):
        with connect(self.database_path, require_existing=True) as db:
            db.execute("BEGIN")
            require_application(db, application_id)
            return tuple(ApplicationEvent(r["id"], r["application_id"], r["event_type"], r["actual_occurred_at"],
                r["recorded_at"], r["date_precision"], r["previous_status"], r["new_status"], r["document_id"],
                r["generation_run_id"], r["note"], r["metadata_json"], r["occurred_at"])
                for r in db.execute("SELECT * FROM application_events WHERE application_id=? ORDER BY id", (application_id,)))

    def _transition(self, db, row, target, event, actual, note, *, correction=False, metadata=None):
        if not isinstance(target, RecruitmentStatus):
            raise ApplicationError("Unknown recruitment status")
        prior = _record(row).status
        if target is RecruitmentStatus.APPLIED and not row["submission_recorded_at"]:
            raise ApplicationError("Use explicit submission recording")
        if target in POST_SUBMISSION and not row["submission_recorded_at"]:
            raise ApplicationError("Record submission explicitly before recruitment outcomes")
        if target in PRE_SUBMISSION and (row["submission_recorded_at"] or row["applied_at"] is not None):
            raise ApplicationError("Use explicit submission reversal to correct a false submission")
        if not correction:
            legal = ((prior in PRE_SUBMISSION and target in PRE_SUBMISSION)
                     or (prior in ACTIVE_RECRUITMENT and target in POST_SUBMISSION
                         and (target is not RecruitmentStatus.APPLIED or prior in {RecruitmentStatus.APPLIED, RecruitmentStatus.NO_RESPONSE}))
                     or (prior is RecruitmentStatus.OFFER and target in {RecruitmentStatus.OFFER, RecruitmentStatus.WITHDRAWN, RecruitmentStatus.REJECTED}))
            if not legal:
                raise ApplicationError("Contradictory status transition; explicit correction required")
        db.execute("UPDATE applications SET status=?,updated_at=? WHERE id=?", (target.value, now(), row["id"]))
        append_event(db, row["id"], event, occurred_at=actual, note=note, previous=row["status"], new=target.value, metadata=metadata)

    def change_status(self, application_id, target: RecruitmentStatus, *, occurred_at=None, note=None, correction=False):
        if type(correction) is not bool:
            raise ApplicationError("Correction flag must be Boolean")
        if correction:
            required_text(note, "correction reason")
        with connect(self.database_path, require_existing=True) as db:
            db.execute("BEGIN IMMEDIATE")
            row = require_application(db, application_id)
            self._transition(db, row, target, EventType.STATUS_CORRECTED if correction else EventType.STATUS_CHANGED,
                             occurred_at or now(), optional_text(note, "note"), correction=correction)
            return _record(require_application(db, application_id))

    def record_recruitment_event(self, application_id, event: EventType, *, occurred_at=None, note=None, interview_round=None, ongoing=False):
        if not isinstance(event, EventType) or event not in RECRUITMENT_EVENTS:
            raise ApplicationError("Not a user recruitment event")
        from .recruitment_progress import validate_round, INTERVIEWS, ACTIVITY
        validate_round(interview_round)
        if interview_round is not None and event.value not in INTERVIEWS:
            raise ApplicationError("Interview rounds belong to interview events")
        if type(ongoing) is not bool or ongoing and event.value not in ACTIVITY:
            raise ApplicationError("Ongoing recruitment requires a recruitment activity event")
        metadata = ({"interview_round": interview_round, "ongoing": ongoing} if event.value in INTERVIEWS
                    else {"ongoing": True} if ongoing else None)
        with connect(self.database_path, require_existing=True) as db:
            db.execute("BEGIN IMMEDIATE")
            row = require_application(db, application_id)
            if not row["submission_recorded_at"]:
                raise ApplicationError("Record submission before recruitment events")
            target = RECRUITMENT_EVENTS[event]
            if event in {EventType.RESPONSE, EventType.INTERVIEW_SCHEDULED, EventType.ASSESSMENT_SCHEDULED} and row["status"] == RecruitmentStatus.NO_RESPONSE.value:
                target = RecruitmentStatus.APPLIED
            if target is not None:
                self._transition(db, row, target, event, occurred_at, optional_text(note, "note"), metadata=metadata)
            else:
                append_event(db, application_id, event, occurred_at=occurred_at, note=optional_text(note, "note"), metadata=metadata)
                db.execute("UPDATE applications SET updated_at=? WHERE id=?", (now(), application_id))
            return _record(require_application(db, application_id))

    def correct_interview_round(self, application_id, event_id, interview_round, *, reason):
        from .recruitment_progress import validate_round, event_rounds, INTERVIEWS
        validate_round(interview_round)
        required_text(reason, "correction reason")
        with connect(self.database_path, require_existing=True) as db:
            db.execute("BEGIN IMMEDIATE")
            require_application(db, application_id)
            event = require_owned(db, "application_events", positive_id(event_id), application_id)
            if event["event_type"] not in INTERVIEWS:
                raise ApplicationError("Select an original interview event to correct")
            history = self._recruitment_history(db, application_id).get(application_id, ())
            previous = event_rounds(history).get(event_id)
            append_event(db, application_id, EventType.INTERVIEW_ROUND_CORRECTED, occurred_at=None, note=reason,
                         metadata={"target_event_id": event_id, "previous_round": previous, "interview_round": interview_round})
            db.execute("UPDATE applications SET updated_at=? WHERE id=?", (now(), application_id))

    def record_submission(self, application_id, submitted_at, *, historical_unknown=False, assessment_id=None,
                          current_matching_provenance=None, document_ids=(), note=None):
        if type(historical_unknown) is not bool:
            raise ApplicationError("Historical date flag must be Boolean")
        actual, precision = occurrence(submitted_at)
        if actual is None and not historical_unknown:
            raise ApplicationError("An actual submission date is required unless explicitly historical and unknown")
        if actual is not None and date.fromisoformat(actual[:10]) > date.today():
            raise ApplicationError("Submission date cannot be in the future")
        with connect(self.database_path, require_existing=True) as db:
            db.execute("BEGIN IMMEDIATE")
            row = require_application(db, application_id)
            if row["submission_recorded_at"] is not None:
                raise ApplicationError("Submission already recorded; use an explicit correction")
            match = self._matching_snapshot(db, row["job_id"], assessment_id, current_matching_provenance)
            if match and known_after(match["assessment_at"], actual):
                raise ApplicationError("Assessment postdates the historical submission")
            documents = self._submission_documents(db, application_id, document_ids, actual)
            stamp = now()
            # Retrospective registration retains an already-recorded later outcome.
            target = row["status"] if _record(row).status in POST_SUBMISSION else RecruitmentStatus.APPLIED.value
            db.execute("""UPDATE applications SET status=?,applied_at=?,submission_date_precision=?,submission_recorded_at=?,
                submission_match_json=?,submission_documents_json=?,updated_at=? WHERE id=?""",
                (target, actual, precision, stamp, json_text(match) if match else None, json_text(documents), stamp, application_id))
            append_event(db, application_id, EventType.SUBMITTED, occurred_at=actual, note=optional_text(note, "note"),
                         previous=row["status"], new=target, metadata={"matching": match, "documents": documents,
                                                                     "previous_applied_at": row["applied_at"]})
            return _record(require_application(db, application_id))

    @staticmethod
    def _submission_documents(db, application_id, document_ids, actual):
        documents = []
        for identity in document_ids:
            doc = require_owned(db, "application_documents", positive_id(identity), application_id)
            if doc["publication_status"] not in ("published", "historical", "unverified"):
                raise ApplicationError("Unpublished document cannot be associated with submission")
            if known_after(doc["actual_created_at"], actual):
                raise ApplicationError("Document version postdates the historical submission")
            documents.append({"document_id": identity, "version": doc["version"], "content_hash": doc["content_hash"]})
        if len({doc['document_id'] for doc in documents}) != len(documents):
            raise ApplicationError("Duplicate submission document reference")
        return documents

    def correct_submission(self, application_id, submitted_at, *, reason, historical_unknown=False, reverse=False,
                           document_ids=None):
        required_text(reason, "correction reason")
        if type(historical_unknown) is not bool or type(reverse) is not bool:
            raise ApplicationError("Correction flags must be Boolean")
        actual, precision = occurrence(submitted_at)
        if reverse and actual is not None or not reverse and actual is None and not historical_unknown:
            raise ApplicationError("Supply the corrected date, or explicitly reverse an erroneous submission")
        if actual is not None and date.fromisoformat(actual[:10]) > date.today():
            raise ApplicationError("Submission date cannot be in the future")
        with connect(self.database_path, require_existing=True) as db:
            db.execute("BEGIN IMMEDIATE")
            row = require_application(db, application_id)
            if not row["submission_recorded_at"] and row["applied_at"] is None:
                raise ApplicationError("No submission to correct")
            old = {"applied_at": row["applied_at"], "precision": row["submission_date_precision"],
                   "matching_json": row["submission_match_json"], "documents_json": row["submission_documents_json"]}
            if reverse:
                db.execute("""UPDATE applications SET applied_at=NULL,submission_recorded_at=NULL,submission_date_precision='unknown',
                    submission_match_json=NULL,submission_documents_json=NULL,status=?,updated_at=? WHERE id=?""",
                    (RecruitmentStatus.PREPARING.value, now(), application_id))
            else:
                if document_ids is None:
                    # A date-only correction retains the original historical reference bytes.
                    documents_json = row["submission_documents_json"]
                    documents = json.loads(documents_json) if documents_json is not None else None
                else:
                    documents = self._submission_documents(db, application_id, document_ids, actual)
                    documents_json = json_text(documents)
                if row["submission_match_json"] and known_after(json.loads(row["submission_match_json"])["assessment_at"], actual):
                    raise ApplicationError("Assessment postdates the corrected historical submission")
                db.execute("UPDATE applications SET applied_at=?,submission_date_precision=?,submission_recorded_at=COALESCE(submission_recorded_at,?),submission_documents_json=?,updated_at=? WHERE id=?",
                           (actual, precision, now(), documents_json, now(), application_id))
            append_event(db, application_id, EventType.SUBMISSION_CORRECTED, occurred_at=actual, note=reason,
                         previous=row["status"], new=RecruitmentStatus.PREPARING.value if reverse else row["status"],
                         metadata={"previous": old, "reversed": reverse, "documents": None if reverse else documents})
            return _record(require_application(db, application_id))

    def set_preparation_assessment(self, application_id, assessment_id=None, *, current_matching_provenance=None):
        """Explicitly change advisory context; never rewrite the submission snapshot."""
        with connect(self.database_path, require_existing=True) as db:
            db.execute("BEGIN IMMEDIATE")
            row = require_application(db, application_id)
            match = self._matching_snapshot(db, row["job_id"], assessment_id, current_matching_provenance)
            stamp = now()
            db.execute("UPDATE applications SET preparation_match_json=?,updated_at=? WHERE id=?",
                       (json_text(match) if match is not None else None, stamp, application_id))
            append_event(db, application_id, EventType.PREPARATION_MATCH_CHANGED, occurred_at=stamp,
                         metadata={"previous": json.loads(row["preparation_match_json"]) if row["preparation_match_json"] else None,
                                   "new": match})
            return _record(require_application(db, application_id))

    def update_notes(self, application_id, notes):
        optional_text(notes, "notes")
        with connect(self.database_path, require_existing=True) as db:
            db.execute("BEGIN IMMEDIATE")
            row = require_application(db, application_id)
            stamp = now()
            db.execute("UPDATE applications SET notes=?,updated_at=? WHERE id=?", (notes, stamp, application_id))
            append_event(db, application_id, EventType.NOTES, occurred_at=stamp, metadata={"previous_notes": row["notes"], "notes": notes})
            return _record(require_application(db, application_id))

    def set_archived(self, application_id, archived: bool):
        if type(archived) is not bool:
            raise ApplicationError("Archive flag must be Boolean")
        with connect(self.database_path, require_existing=True) as db:
            db.execute("BEGIN IMMEDIATE")
            row = require_application(db, application_id)
            if (row["archived_at"] is not None) != archived:
                stamp = now()
                db.execute("UPDATE applications SET archived_at=?,updated_at=? WHERE id=?", (stamp if archived else None, stamp, application_id))
                append_event(db, application_id, EventType.ARCHIVED if archived else EventType.RESTORED, occurred_at=stamp)
            return _record(require_application(db, application_id))
