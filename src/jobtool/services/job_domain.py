"""Transactional canonical job identity, observation, and version policy."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from enum import Enum
import hashlib
import json
import re
import unicodedata
from pathlib import Path
import sqlite3
from typing import Protocol, Sequence, runtime_checkable
from urllib.parse import parse_qsl, urlencode, urlparse, urlunparse
from uuid import uuid4

from ..data import connect, fingerprint, validate_application_database
from .scraping import (
    ExtractedJob,
    JobIdentityDecision,
    JobIdentityKind,
    ScrapingSummary,
    SearchDefinition,
)


class ScrapeRunStatus(str, Enum):
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    CANCELLED = "cancelled"


class ObservationOutcome(str, Enum):
    NEW = "new"
    CHANGED = "changed"
    UNCHANGED = "unchanged"
    REPEATED = "repeated"


@dataclass(frozen=True)
class JobObservationResult:
    decision: JobIdentityDecision
    outcome: ObservationOutcome | None = None
    job_id: int | None = None
    observation_id: int | None = None
    version_id: int | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.decision, JobIdentityDecision):
            raise TypeError("decision must be a JobIdentityDecision")
        if self.outcome is not None and not isinstance(self.outcome, ObservationOutcome):
            raise TypeError("outcome must be an ObservationOutcome or None")
        for field_name in ("job_id", "observation_id", "version_id"):
            value = getattr(self, field_name)
            if value is not None and (isinstance(value, bool) or not isinstance(value, int) or value < 1):
                raise ValueError(f"{field_name} must be a positive integer or None")
        if self.outcome is None and any(value is not None for value in (self.job_id, self.observation_id, self.version_id)):
            raise ValueError("Unresolved observations cannot return persisted record IDs")
        unresolved = {JobIdentityKind.CONFLICTING_IDENTIFIERS, JobIdentityKind.AMBIGUOUS,
                      JobIdentityKind.INSUFFICIENT_INFORMATION}
        exact = {JobIdentityKind.EXACT_LINKEDIN_ID, JobIdentityKind.EXACT_CANONICAL_URL}
        if self.outcome is None and self.decision.kind not in unresolved:
            raise ValueError("Only unresolved identity decisions may have no persistence outcome")
        if self.outcome is not None and (self.job_id is None or self.observation_id is None):
            raise ValueError("Persisted outcomes require job and observation IDs")
        if self.outcome is ObservationOutcome.NEW and self.decision.kind is not JobIdentityKind.NEW_JOB:
            raise ValueError("New outcomes require a new-job identity decision")
        if self.outcome not in (None, ObservationOutcome.NEW) and self.decision.kind not in exact:
            raise ValueError("Existing-job outcomes require an exact identity decision")
        if self.outcome in (ObservationOutcome.NEW, ObservationOutcome.CHANGED) and self.version_id is None:
            raise ValueError("New and changed outcomes require a version ID")
        if self.outcome is ObservationOutcome.UNCHANGED and self.version_id is not None:
            raise ValueError("Unchanged outcomes cannot create a version")

    @property
    def persisted(self) -> bool:
        return self.observation_id is not None


@runtime_checkable
class JobDomainService(Protocol):
    """Identity, scrape-run, observation, and history boundary."""
    def start_scrape_run(self, searches: Sequence[SearchDefinition]) -> str: ...
    def finish_scrape_run(self, run_id: str, status: ScrapeRunStatus, summary: ScrapingSummary,
                          *, error_type: str | None = None,
                          error_message: str | None = None) -> dict[str, object]: ...
    def get_scrape_run(self, run_id: str) -> dict[str, object] | None: ...
    def resolve_identity(self, job: ExtractedJob) -> JobIdentityDecision: ...
    def record_observation(self, run_id: str, job: ExtractedJob) -> JobObservationResult: ...
    def get_job_history(self, job_id: int) -> dict[str, object]: ...
    def get_observations(self, *, job_id: int | None = None,
                         run_id: str | None = None) -> list[dict[str, object]]: ...


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _normalise_text(value: str | None) -> str | None:
    if value is None:
        return None
    return " ".join(unicodedata.normalize("NFKC", value).casefold().split()) or None


def _description_hash(value: str | None) -> str | None:
    normalised = _normalise_text(value)
    if normalised is None:
        return None
    return hashlib.sha256(normalised.encode("utf-8")).hexdigest()


def _safe_url_for_history(value: str | None) -> str | None:
    """Keep URL context while excluding credentials and secret-like query keys."""
    if not value:
        return None
    try:
        parsed = urlparse(value.strip())
        host = parsed.hostname
        port = parsed.port
    except ValueError:
        return None
    if not parsed.scheme or not host:
        return None
    netloc = host + (f":{port}" if port is not None else "")
    sensitive_markers = ("token", "auth", "password", "session", "cookie", "csrf", "secret",
                         "credential", "code", "oauth", "api_key", "apikey", "jwt", "li_at", "sid")
    query = [(key, item) for key, item in parse_qsl(parsed.query, keep_blank_values=True)
             if not any(marker in key.casefold() for marker in sensitive_markers)]
    return urlunparse((parsed.scheme, netloc, parsed.path, parsed.params,
                       urlencode(query, doseq=True), ""))


@dataclass(frozen=True)
class _UrlIdentity:
    canonical_url: str | None
    job_ids: tuple[str, ...]
    is_job_path: bool


def _url_identity(value: str | None) -> _UrlIdentity:
    if not value:
        return _UrlIdentity(None, (), False)
    try:
        parsed = urlparse(value.strip())
        parsed.port
    except ValueError:
        return _UrlIdentity(None, (), False)
    host = parsed.hostname
    if (parsed.scheme.casefold() not in {"http", "https"} or not host
            or not (host.casefold() == "linkedin.com" or host.casefold().endswith(".linkedin.com"))
            or parsed.username is not None or parsed.password is not None):
        return _UrlIdentity(None, (), False)
    path_match = re.search(r"(?:^|/)jobs/view/(\d+)(?:/|$)", parsed.path, re.IGNORECASE)
    path_id = path_match.group(1) if path_match else None
    query_ids = [v for k, v in parse_qsl(parsed.query, keep_blank_values=True)
                 if k.casefold() == "currentjobid" and v.isdigit()]
    ids = tuple(dict.fromkeys(([path_id] if path_id else []) + query_ids))
    is_job_path = bool(re.search(r"(?:^|/)jobs/view(?:/|$)", parsed.path, re.IGNORECASE))
    if ids:
        # The meaningful LinkedIn job identifier is retained in the canonical path.
        canonical = f"https://www.linkedin.com/jobs/view/{ids[0]}/"
    else:
        path = parsed.path.rstrip("/") or "/"
        query = urlencode(sorted(parse_qsl(parsed.query, keep_blank_values=True)))
        canonical = "https://www.linkedin.com" + path + (f"?{query}" if query else "")
    canonical = _safe_url_for_history(canonical)
    return _UrlIdentity(canonical, ids, is_job_path)


class SQLiteJobDomainService:
    """Domain writes use one short-lived, explicitly serialized transaction each.

    The application database must already exist and be initialized. A write lock
    is acquired only for an individual run/observation operation, never during
    browser or network activity. SQLite's configured 15-second busy timeout is
    the contention policy; callers must not share connections across processes.
    """

    def __init__(self, database_path: Path):
        self.database_path = Path(database_path)
        validate_application_database(self.database_path)

    def start_scrape_run(self, searches: Sequence[SearchDefinition]) -> str:
        if not isinstance(searches, Sequence) or isinstance(searches, (str, bytes)):
            raise TypeError("searches must be a sequence of SearchDefinition values")
        selected = tuple(searches)
        if any(not isinstance(item, SearchDefinition) for item in selected):
            raise TypeError("searches must contain SearchDefinition values")
        run_id = uuid4().hex
        summary = [{"name": s.name, "country": s.country, "url": _safe_url_for_history(s.url),
                    "result_limit": s.result_limit} for s in selected]
        with connect(self.database_path) as db:
            db.execute("BEGIN IMMEDIATE")
            db.execute(
                "INSERT INTO scrape_runs(id,started_at,status,selected_searches,search_summary_json) VALUES(?,?,'running',?,?)",
                (run_id, _now(), len(selected), json.dumps(summary, ensure_ascii=False, sort_keys=True)),
            )
        return run_id

    def finish_scrape_run(
        self,
        run_id: str,
        status: ScrapeRunStatus,
        summary: ScrapingSummary,
        *,
        error_type: str | None = None,
        error_message: str | None = None,
    ) -> dict[str, object]:
        self._validate_run_id(run_id)
        if not isinstance(status, ScrapeRunStatus) or status is ScrapeRunStatus.RUNNING:
            raise ValueError("A scrape run must finish with a terminal ScrapeRunStatus")
        if not isinstance(summary, ScrapingSummary):
            raise TypeError("summary must be a ScrapingSummary")
        if error_type is not None and not isinstance(error_type, str):
            raise TypeError("error_type must be a string or None")
        if error_message is not None and not isinstance(error_message, str):
            raise TypeError("error_message must be a string or None")
        if status is ScrapeRunStatus.FAILED and not (error_message and error_message.strip()):
            raise ValueError("Failed runs require an error_message")
        if status is ScrapeRunStatus.CANCELLED and not summary.cancellation_requested:
            raise ValueError("Cancelled runs require cancellation_requested=True")
        with connect(self.database_path) as db:
            db.execute("BEGIN IMMEDIATE")
            run = db.execute("SELECT * FROM scrape_runs WHERE id=?", (run_id,)).fetchone()
            if run is None:
                raise KeyError(f"Unknown scrape run: {run_id}")
            if run["status"] != ScrapeRunStatus.RUNNING.value:
                raise ValueError("Scrape run is already terminal")
            if summary.searches_selected != run["selected_searches"]:
                raise ValueError("Summary selected-search count does not match the run")
            if summary.jobs_discovered != run["jobs_discovered"]:
                raise ValueError("Summary discovered-job count does not match processed observations")
            counts = self._run_observation_counts(db, run_id)
            for name in ("new_jobs", "updated_jobs", "unchanged_jobs", "repeated_observations"):
                if getattr(summary, name) != counts[name]:
                    raise ValueError(f"Summary {name} does not match recorded job observations")
            if summary.jobs_discovered < counts["observation_count"]:
                raise ValueError("Discovered-job count cannot be below persisted observations")
            db.execute("""UPDATE scrape_runs SET completed_at=?,status=?,searches_started=?,
                searches_completed=?,searches_failed=?,jobs_discovered=?,new_jobs=?,updated_jobs=?,
                unchanged_jobs=?,repeated_observations=?,extraction_failures=?,warnings=?,
                cancellation_requested=?,cancellation_completed=?,browser_cleanup=?,error_type=?,error_message=?
                WHERE id=? AND status='running'""",
                (_now(), status.value, summary.searches_started, summary.searches_completed,
                 summary.searches_failed, summary.jobs_discovered, summary.new_jobs,
                 summary.updated_jobs, summary.unchanged_jobs, summary.repeated_observations,
                 summary.extraction_failures, summary.warnings, int(summary.cancellation_requested),
                 int(summary.cancellation_completed), summary.browser_cleanup.value,
                 error_type, error_message, run_id))
            result = db.execute("SELECT * FROM scrape_runs WHERE id=?", (run_id,)).fetchone()
            return dict(result)

    def get_scrape_run(self, run_id: str) -> dict[str, object] | None:
        self._validate_run_id(run_id)
        with connect(self.database_path) as db:
            row = db.execute("SELECT * FROM scrape_runs WHERE id=?", (run_id,)).fetchone()
            return dict(row) if row is not None else None

    def resolve_identity(self, job: ExtractedJob) -> JobIdentityDecision:
        self._validate_job(job)
        with connect(self.database_path) as db:
            return self._resolve_identity(db, job)[0]

    def record_observation(self, run_id: str, job: ExtractedJob) -> JobObservationResult:
        self._validate_run_id(run_id)
        self._validate_job(job)
        with connect(self.database_path) as db:
            db.execute("BEGIN IMMEDIATE")
            run = db.execute("SELECT status FROM scrape_runs WHERE id=?", (run_id,)).fetchone()
            if run is None:
                raise KeyError(f"Unknown scrape run: {run_id}")
            if run["status"] != ScrapeRunStatus.RUNNING.value:
                raise ValueError("Observations can only be added to a running scrape run")
            # Discovered counts extracted jobs handed to domain processing, including
            # unresolved identity cases. Persisted observations are the resolvable subset.
            db.execute("UPDATE scrape_runs SET jobs_discovered=jobs_discovered+1 WHERE id=?", (run_id,))
            decision, owner_id, evidence, conflict_owners = self._resolve_identity(db, job)
            if decision.kind in {JobIdentityKind.CONFLICTING_IDENTIFIERS, JobIdentityKind.AMBIGUOUS,
                                 JobIdentityKind.INSUFFICIENT_INFORMATION}:
                if decision.kind is JobIdentityKind.CONFLICTING_IDENTIFIERS:
                    self._record_conflicts(db, run_id, evidence, conflict_owners)
                return JobObservationResult(decision)

            now = _now()
            is_new = decision.kind is JobIdentityKind.NEW_JOB
            url_identity = _url_identity(job.url)
            observed_linkedin_id = _valid_linkedin_id(job.linkedin_id)
            if observed_linkedin_id is None and len(url_identity.job_ids) == 1:
                observed_linkedin_id = url_identity.job_ids[0]
            if is_new:
                job_id = self._insert_job(db, job, observed_linkedin_id, url_identity, now)
                prior = None
                material_changed = True
            else:
                assert owner_id is not None
                job_id = owner_id
                prior = db.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone()
                if prior is None:
                    raise RuntimeError("Resolved canonical job disappeared inside transaction")
                material_changed = self._material_changed(db, prior, job, observed_linkedin_id, url_identity)
                self._update_job(db, prior, job, observed_linkedin_id, url_identity, now)
            self._register_identifiers(db, job_id, job, observed_linkedin_id, url_identity, now, run_id)
            version_id = None
            if is_new or material_changed:
                version_id = self._insert_version(db, job_id, job, now)
                if not is_new:
                    # A material version change makes prior screening decisions
                    # historical only; clear the current projection atomically.
                    self._invalidate_screening_projection(db, job_id)
            repeated = db.execute(
                "SELECT 1 FROM job_observations WHERE scrape_run_id=? AND job_id=? LIMIT 1",
                (run_id, job_id),
            ).fetchone() is not None
            outcome = (ObservationOutcome.REPEATED if repeated else ObservationOutcome.NEW if is_new
                       else ObservationOutcome.CHANGED if material_changed else ObservationOutcome.UNCHANGED)
            observation_id = self._insert_observation(
                db, run_id, job_id, job, observed_linkedin_id, outcome, material_changed, now
            )
            self._refresh_run_observation_counts(db, run_id)
            final_decision = (JobIdentityDecision(JobIdentityKind.NEW_JOB, job_id=job_id)
                              if is_new else decision)
            return JobObservationResult(final_decision, outcome, job_id, observation_id, version_id)

    @staticmethod
    def _invalidate_screening_projection(db: sqlite3.Connection, job_id: int) -> None:
        db.execute(
            """UPDATE jobs SET rejected=NULL,rejection_point=NULL,rejection_reason=NULL,
               filter_reason=NULL,processing_status='UNPROCESSED',prompted='N',
               ai_summary=NULL,ai_job_type=NULL,ai_decision=NULL WHERE id=?""",
            (job_id,),
        )

    def get_observations(self, *, job_id: int | None = None, run_id: str | None = None) -> list[dict[str, object]]:
        if job_id is not None and (isinstance(job_id, bool) or not isinstance(job_id, int) or job_id < 1):
            raise ValueError("job_id must be a positive integer or None")
        if run_id is not None:
            self._validate_run_id(run_id)
        clauses: list[str] = []
        params: list[object] = []
        if job_id is not None:
            clauses.append("job_id=?")
            params.append(job_id)
        if run_id is not None:
            clauses.append("scrape_run_id=?")
            params.append(run_id)
        sql = "SELECT * FROM job_observations" + (" WHERE " + " AND ".join(clauses) if clauses else "")
        sql += " ORDER BY observed_at,id"
        with connect(self.database_path) as db:
            return [dict(row) for row in db.execute(sql, params)]

    def get_job_history(self, job_id: int) -> dict[str, object]:
        if isinstance(job_id, bool) or not isinstance(job_id, int) or job_id < 1:
            raise ValueError("job_id must be a positive integer")
        with connect(self.database_path) as db:
            job = db.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone()
            if job is None:
                raise KeyError(f"Unknown canonical job: {job_id}")
            versions = db.execute("SELECT * FROM job_versions WHERE job_id=? ORDER BY observed_at,id", (job_id,)).fetchall()
            observations = db.execute("SELECT * FROM job_observations WHERE job_id=? ORDER BY observed_at,id", (job_id,)).fetchall()
            return {"job": dict(job), "versions": [dict(r) for r in versions],
                    "observations": [dict(r) for r in observations]}

    @staticmethod
    def _validate_job(job: ExtractedJob) -> None:
        if not isinstance(job, ExtractedJob):
            raise TypeError("job must be an ExtractedJob")

    @staticmethod
    def _validate_run_id(run_id: str) -> None:
        if not isinstance(run_id, str) or not run_id.strip():
            raise ValueError("run_id must be a non-empty string")

    def _resolve_identity(self, db: sqlite3.Connection, job: ExtractedJob):
        explicit_id = _valid_linkedin_id(job.linkedin_id)
        url_identity = _url_identity(job.url)
        embedded_ids = url_identity.job_ids
        ids_disagree = len(embedded_ids) > 1 or bool(explicit_id and embedded_ids and explicit_id not in embedded_ids)
        url_owner = self._identifier_owner(db, "url", url_identity.canonical_url) if url_identity.canonical_url else None
        explicit_owner_set = self._id_owners(db, explicit_id) if explicit_id else set()
        explicit_owner = next(iter(explicit_owner_set)) if len(explicit_owner_set) == 1 else None
        embedded_owner_sets = {value: self._id_owners(db, value) for value in embedded_ids}
        embedded_owners = set().union(*embedded_owner_sets.values()) if embedded_owner_sets else set()
        identifier_owners = explicit_owner_set | embedded_owners
        owners = identifier_owners | ({url_owner} if url_owner is not None else set())
        evidence = []
        if explicit_id:
            evidence.append(("linkedin_id", explicit_id, explicit_id, explicit_owner))
        for value in embedded_ids:
            owner_set = embedded_owner_sets[value]
            evidence.append(("url_job_id", value, value,
                             next(iter(owner_set)) if len(owner_set) == 1 else None))
        if url_identity.canonical_url:
            evidence.append(("url", _safe_url_for_history(job.url) or url_identity.canonical_url,
                             url_identity.canonical_url, url_owner))
        conflict = ids_disagree or len(owners) > 1 or len(explicit_owner_set) > 1 or any(
            len(owner_set) > 1 for owner_set in embedded_owner_sets.values()
        )
        if conflict:
            return (JobIdentityDecision(JobIdentityKind.CONFLICTING_IDENTIFIERS,
                                        detail="Supplied LinkedIn ID and URL identify conflicting evidence"),
                    None, evidence, owners)
        if owners:
            owner_id = next(iter(owners))
            if explicit_owner == owner_id or (embedded_owners and owner_id in embedded_owners):
                kind = JobIdentityKind.EXACT_LINKEDIN_ID
            else:
                kind = JobIdentityKind.EXACT_CANONICAL_URL
            return JobIdentityDecision(kind, job_id=owner_id), owner_id, evidence, owners
        if explicit_id or (url_identity.canonical_url and (url_identity.job_ids or url_identity.is_job_path)):
            return JobIdentityDecision(JobIdentityKind.NEW_JOB), None, evidence, owners
        fingerprint_value = fingerprint({
            "company": job.company, "title": job.title,
            "location": job.location, "description": job.description,
        })
        if fingerprint_value:
            candidates = tuple(row[0] for row in db.execute(
                "SELECT id FROM jobs WHERE source_fingerprint=? ORDER BY id",
                (fingerprint_value,),
            ))
            if candidates:
                return (JobIdentityDecision(JobIdentityKind.AMBIGUOUS, candidate_job_ids=candidates,
                                            detail="Fingerprint is review evidence only"),
                        None, evidence, set(candidates))
        return (JobIdentityDecision(JobIdentityKind.INSUFFICIENT_INFORMATION,
                                    detail="No reliable LinkedIn ID or job URL is available"),
                None, evidence, owners)

    @staticmethod
    def _identifier_owner(db: sqlite3.Connection, kind: str, normalized: str | None) -> int | None:
        if normalized is None:
            return None
        row = db.execute("SELECT job_id FROM job_identifiers WHERE kind=? AND normalized=?",
                         (kind, normalized)).fetchone()
        return int(row[0]) if row else None

    @staticmethod
    def _id_owners(db: sqlite3.Connection, value: str) -> set[int]:
        return {int(row[0]) for row in db.execute(
            "SELECT job_id FROM job_identifiers WHERE kind IN ('linkedin_id','url_job_id') AND normalized=?",
            (value,),
        )}

    def _record_conflicts(self, db: sqlite3.Connection, run_id: str, evidence, owners: set[int]) -> None:
        now = _now()
        anchors = sorted(owners)
        for kind, value, normalized, owner in evidence:
            other = next((candidate for candidate in anchors if candidate != owner), None) if owner else None
            anchor = owner if owner is not None else (anchors[0] if anchors else None)
            if owner is None and len(anchors) > 1:
                other = anchors[1]
            db.execute("""INSERT INTO identifier_conflicts
                (job_id,existing_job_id,kind,value,normalized,source,created_at)
                VALUES(?,?,?,?,?,?,?)""",
                (anchor, other, kind, value, normalized, f"scrape_run:{run_id}", now))

    def _insert_job(self, db: sqlite3.Connection, job: ExtractedJob, linkedin_id: str | None,
                    url_identity: _UrlIdentity, now: str) -> int:
        url = url_identity.canonical_url
        columns = {
            "linkedin_id": linkedin_id, "url": url, "title": job.title,
            "company": job.company, "location": job.location,
            "country": job.search_country, "date_text": job.date_text,
            "description": job.description, "first_seen": now, "last_seen": now,
            "source_fingerprint": fingerprint({"company": job.company, "title": job.title,
                                                "location": job.location, "description": job.description}),
        }
        cursor = db.execute("INSERT INTO jobs(" + ",".join(columns) + ") VALUES(" +
                            ",".join("?" for _ in columns) + ")", tuple(columns.values()))
        return int(cursor.lastrowid)

    def _material_changed(self, db: sqlite3.Connection, prior, job: ExtractedJob, linkedin_id: str | None,
                          url_identity: _UrlIdentity) -> bool:
        observed = {
            "title": job.title, "company": job.company, "location": job.location,
            "country": job.search_country, "date_text": job.date_text,
            "url": job.url if url_identity.canonical_url else None,
            "description": job.description,
        }
        for column, value in observed.items():
            if value is None:
                continue
            old_value = prior[column]
            if column == "url":
                old_url = _url_identity(old_value).canonical_url
                if old_url != url_identity.canonical_url:
                    return True
            elif _normalise_text(old_value) != _normalise_text(value):
                return True
        if linkedin_id and prior["linkedin_id"] and prior["linkedin_id"] != linkedin_id:
            return True
        latest = db.execute("SELECT snapshot_json FROM job_versions WHERE job_id=? ORDER BY id DESC LIMIT 1",
                            (prior["id"],)).fetchone()
        previous_snapshot = json.loads(latest[0]) if latest else {}
        if job.company_url is not None and _normalise_text(previous_snapshot.get("company_url")) != _normalise_text(job.company_url):
            return True
        old_insights = tuple(_normalise_text(v) for v in previous_snapshot.get("insights", []))
        new_insights = tuple(_normalise_text(v) for v in job.insights)
        if latest and job.insights and old_insights != new_insights:
            return True
        if not latest and (job.company_url is not None or job.insights):
            return True
        return False

    def _update_job(self, db: sqlite3.Connection, prior, job: ExtractedJob,
                    linkedin_id: str | None, url_identity: _UrlIdentity, now: str) -> None:
        updates: dict[str, object] = {"last_seen": now}
        for column, value in (("title", job.title), ("company", job.company), ("location", job.location),
                              ("country", job.search_country), ("date_text", job.date_text),
                              ("description", job.description)):
            if value is not None and (prior[column] is None or _normalise_text(prior[column]) != _normalise_text(value)):
                updates[column] = value
        if job.url and url_identity.canonical_url:
            old_canonical = _url_identity(prior["url"]).canonical_url
            if prior["url"] is None or old_canonical != url_identity.canonical_url:
                updates["url"] = url_identity.canonical_url
        if linkedin_id and prior["linkedin_id"] is None:
            updates["linkedin_id"] = linkedin_id
        new_fingerprint = fingerprint({"company": updates.get("company", prior["company"]),
                                       "title": updates.get("title", prior["title"]),
                                       "location": updates.get("location", prior["location"]),
                                       "description": updates.get("description", prior["description"])})
        if new_fingerprint:
            updates["source_fingerprint"] = new_fingerprint
        db.execute("UPDATE jobs SET " + ",".join(f"{key}=?" for key in updates) + " WHERE id=?",
                   (*updates.values(), prior["id"]))

    def _register_identifiers(self, db: sqlite3.Connection, job_id: int, job: ExtractedJob,
                              linkedin_id: str | None, url_identity: _UrlIdentity,
                              now: str, run_id: str) -> None:
        aliases: list[tuple[str, str, str]] = []
        if linkedin_id:
            aliases.append(("linkedin_id", linkedin_id, linkedin_id))
        for value in url_identity.job_ids:
            aliases.append(("url_job_id", value, value))
        if url_identity.canonical_url:
            aliases.append(("url", _safe_url_for_history(job.url) or url_identity.canonical_url,
                            url_identity.canonical_url))
        seen: set[tuple[str, str]] = set()
        for kind, value, normalized in aliases:
            key = (kind, normalized)
            if key in seen:
                continue
            seen.add(key)
            row = db.execute("SELECT job_id FROM job_identifiers WHERE kind=? AND normalized=?",
                             key).fetchone()
            if row and row[0] != job_id:
                raise sqlite3.IntegrityError(f"Identifier was concurrently claimed: {kind}:{normalized}; run={run_id}")
            if row:
                db.execute("UPDATE job_identifiers SET last_seen=? WHERE kind=? AND normalized=?",
                           (now, kind, normalized))
            else:
                db.execute("""INSERT INTO job_identifiers
                    (job_id,kind,value,normalized,source,first_seen,last_seen)
                    VALUES(?,?,?,?,?,?,?)""",
                    (job_id, kind, value, normalized, f"scrape_run:{run_id}", now, now))

    def _insert_version(self, db: sqlite3.Connection, job_id: int, job: ExtractedJob,
                        now: str) -> int:
        row = db.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone()
        snapshot = {key: row[key] for key in (
            "linkedin_id", "url", "title", "company", "location", "country", "date_text", "description"
        )}
        previous = db.execute("SELECT snapshot_json FROM job_versions WHERE job_id=? ORDER BY id DESC LIMIT 1",
                              (job_id,)).fetchone()
        previous_snapshot = json.loads(previous[0]) if previous else {}
        snapshot.update({
            "company_url": (_safe_url_for_history(job.company_url) if job.company_url is not None
                            else previous_snapshot.get("company_url")),
            "insights": list(job.insights) if job.insights else previous_snapshot.get("insights", []),
            "search": {"name": job.search_name, "country": job.search_country,
                       "url": _safe_url_for_history(job.search_url)},
            "description_hash": _description_hash(row["description"]),
        })
        cursor = db.execute("INSERT INTO job_versions(job_id,observed_at,description_hash,snapshot_json) VALUES(?,?,?,?)",
                            (job_id, now, _description_hash(row["description"]),
                             json.dumps(snapshot, ensure_ascii=False, sort_keys=True)))
        return int(cursor.lastrowid)

    def _insert_observation(self, db: sqlite3.Connection, run_id: str, job_id: int,
                            job: ExtractedJob, linkedin_id: str | None,
                            outcome: ObservationOutcome, material_changed: bool, now: str) -> int:
        metadata = {"company_url": _safe_url_for_history(job.company_url), "insights": list(job.insights),
                    "material_changed": material_changed}
        cursor = db.execute("""INSERT INTO job_observations
            (job_id,scrape_run_id,observed_at,search_name,search_country,search_url,
             source_url,observed_linkedin_id,observed_description_hash,outcome,metadata_json)
            VALUES(?,?,?,?,?,?,?,?,?,?,?)""",
            (job_id, run_id, now, job.search_name, job.search_country, _safe_url_for_history(job.search_url),
             _safe_url_for_history(job.url), linkedin_id, _description_hash(job.description), outcome.value,
             json.dumps(metadata, ensure_ascii=False, sort_keys=True)))
        return int(cursor.lastrowid)

    def _run_observation_counts(self, db: sqlite3.Connection, run_id: str) -> dict[str, int]:
        rows = db.execute("SELECT job_id,outcome,metadata_json FROM job_observations WHERE scrape_run_id=? ORDER BY id",
                          (run_id,)).fetchall()
        per_job: dict[int, list[tuple[str, bool]]] = {}
        repeated = 0
        for row in rows:
            metadata = json.loads(row["metadata_json"] or "{}")
            outcome = row["outcome"]
            repeated += outcome == ObservationOutcome.REPEATED.value
            per_job.setdefault(row["job_id"], []).append((outcome, bool(metadata.get("material_changed"))))
        new = updated = unchanged = 0
        for observations in per_job.values():
            outcomes = {value for value, _ in observations}
            if ObservationOutcome.NEW.value in outcomes:
                new += 1
            elif ObservationOutcome.CHANGED.value in outcomes or any(changed for _, changed in observations):
                updated += 1
            else:
                unchanged += 1
        return {"observation_count": len(rows), "new_jobs": new, "updated_jobs": updated,
                "unchanged_jobs": unchanged, "repeated_observations": int(repeated)}

    def _refresh_run_observation_counts(self, db: sqlite3.Connection, run_id: str) -> None:
        counts = self._run_observation_counts(db, run_id)
        db.execute("""UPDATE scrape_runs SET new_jobs=?,updated_jobs=?,unchanged_jobs=?,repeated_observations=?
            WHERE id=?""", (counts["new_jobs"], counts["updated_jobs"], counts["unchanged_jobs"],
                            counts["repeated_observations"], run_id))


def _valid_linkedin_id(value: str | None) -> str | None:
    if not isinstance(value, str):
        return None
    value = value.strip()
    return value if value.isdigit() else None
