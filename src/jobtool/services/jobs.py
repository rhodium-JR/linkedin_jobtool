"""Canonical SQLite job repository backed by the Phase 1 data layer."""
from __future__ import annotations

from dataclasses import dataclass
import json
from pathlib import Path
import sqlite3
from typing import Mapping, Protocol

from ..data import connect, imported_version_scopes, material_text, normalize_url, validate_application_database

JobValues = Mapping[str, object]
JobRecord = dict[str, object]


class JobRepositoryError(Exception):
    """Base error for canonical job repository operations."""


class JobNotFoundError(JobRepositoryError):
    """Raised when a requested canonical job ID does not exist."""


@dataclass(frozen=True)
class JobQuery:
    """Simple list filters: case-insensitive substring search and exact status."""

    search_text: str | None = None
    processing_status: str | None = None
    include_archived: bool = False
    limit: int | None = None
    offset: int = 0

    def __post_init__(self) -> None:
        if self.limit is not None and self.limit < 1:
            raise ValueError("Job query limit must be positive")
        if self.offset < 0:
            raise ValueError("Job query offset must be non-negative")


@dataclass(frozen=True)
class ScreeningJobSnapshot:
    """Four screening inputs and their verified version, read atomically."""

    job_id: int
    version_id: int | None
    archived: bool
    title: object
    description: object
    location: object
    company: object


    @property
    def matching_data_available(self):
        return all(isinstance(value, str) and value.strip() for value in (self.title, self.description))

    @property
    def ai_data_available(self):
        from .filter_rules import normalise_filter_text
        return all(isinstance(value, str) and normalise_filter_text(value) for value in (self.title, self.description))

    def metadata(self):
        """Discard verified input text after extracting the shared readiness facts."""
        return ScreeningSnapshotMetadata(self.job_id, self.version_id, self.archived,
                                         self.matching_data_available, self.ai_data_available)


@dataclass(frozen=True)
class ScreeningSnapshotMetadata:
    job_id: int
    version_id: int | None
    archived: bool
    matching_data_available: bool
    ai_data_available: bool


def read_screening_snapshot(db: sqlite3.Connection, job_id: int) -> ScreeningJobSnapshot | None:
    """Read and verify a screening snapshot using the caller's transaction."""
    row = db.execute("""SELECT j.id,j.archived_at,j.title,j.description,j.location,j.company,
                               j.country,j.date_text,j.linkedin_id,j.url,
                               v.id AS version_id,v.snapshot_json
        FROM jobs j LEFT JOIN job_versions v ON v.id=(
            SELECT MAX(id) FROM job_versions WHERE job_id=j.id)
        WHERE j.id=?""", (job_id,)).fetchone()
    if row is None:
        return None
    snapshot = screening_snapshot_from_row(row)
    if (snapshot.version_id is None and row["version_id"] is not None
            and row["version_id"] in imported_version_scopes(db, (job_id,)).get(job_id, ())):
        snapshot = screening_snapshot_from_row(row, verified_import=True)
    return snapshot


def screening_snapshot_from_row(row: sqlite3.Row, *, verified_import: bool = False) -> ScreeningJobSnapshot:
    """Decode the shared job/version query shape without inventing provenance."""
    fields = ("title", "description", "location", "company")
    version_id = row["version_id"]
    if version_id is not None:
        try:
            snapshot = json.loads(row["snapshot_json"])
        except (TypeError, ValueError):
            snapshot = None
        equivalent = (isinstance(snapshot, dict) and all(field in snapshot and
                      (material_text(snapshot[field]) == material_text(row[field]) if verified_import
                       else snapshot[field] == row[field]) for field in fields))
        # A legacy source snapshot can disagree with the reconciled projection on
        # context that is outside the four screening text inputs.
        if equivalent and "id" in snapshot and "link" in snapshot:
            try:
                equivalent = all(field not in snapshot or material_text(snapshot[field]) == material_text(row[field])
                                 for field in ("country", "date_text", "linkedin_id"))
                if equivalent and snapshot["link"]:
                    source_url = normalize_url(snapshot["link"])
                    equivalent = source_url == normalize_url(row["url"])
                    if equivalent and source_url.startswith("linkedin:") and row["linkedin_id"]:
                        equivalent = source_url == f"linkedin:{row['linkedin_id']}"
            except (TypeError, ValueError, AttributeError):
                equivalent = False
        if not equivalent:
            version_id = None
    return ScreeningJobSnapshot(int(row["id"]), version_id, row["archived_at"] is not None,
                                *(row[field] for field in fields))


class JobRepository(Protocol):
    """Minimal storage boundary used by future application services."""

    def get(self, job_id: int) -> JobRecord | None: ...
    def list(self, query: JobQuery | None = None) -> list[JobRecord]: ...
    def create(self, values: JobValues) -> JobRecord: ...
    def update(self, job_id: int, values: JobValues) -> JobRecord: ...


class SQLiteJobRepository:
    """Short-lived-connection repository for an initialized canonical DB."""

    def __init__(self, database_path: Path):
        self.database_path = Path(database_path)
        # Fail fast: do not create an empty file or accept an unrelated SQLite DB.
        validate_application_database(self.database_path)

    def get(self, job_id: int) -> JobRecord | None:
        with connect(self.database_path) as db:
            row = db.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()
            return dict(row) if row is not None else None

    def list_active_job_ids(self) -> tuple[int, ...]:
        with connect(self.database_path) as db:
            return tuple(row[0] for row in db.execute(
                "SELECT id FROM jobs WHERE archived_at IS NULL ORDER BY id"))

    def get_screening_snapshot(self, job_id: int) -> ScreeningJobSnapshot | None:
        """Read current fields and the latest version in one SQLite statement.

        Reconciled imports or direct edits can disagree with the latest saved
        snapshot. In that case the fields have no reliable version association.
        """
        with connect(self.database_path) as db:
            return read_screening_snapshot(db, job_id)

    def list(self, query: JobQuery | None = None) -> list[JobRecord]:
        query = query or JobQuery()
        clauses: list[str] = []
        parameters: list[object] = []
        if not query.include_archived:
            clauses.append("archived_at IS NULL")
        if query.processing_status is not None:
            clauses.append("processing_status = ?")
            parameters.append(query.processing_status)
        if query.search_text:
            # Treat user-entered wildcards literally; search title/company/location.
            escaped = query.search_text.casefold().replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
            clauses.append("(lower(title) LIKE ? ESCAPE '\\' OR lower(company) LIKE ? ESCAPE '\\' OR lower(location) LIKE ? ESCAPE '\\')")
            pattern = f"%{escaped}%"
            parameters.extend((pattern, pattern, pattern))
        sql = "SELECT * FROM jobs"
        if clauses:
            sql += " WHERE " + " AND ".join(clauses)
        sql += " ORDER BY COALESCE(last_seen, '') DESC, lower(title), id"
        if query.limit is not None:
            sql += " LIMIT ?"
            parameters.append(query.limit)
        if query.offset:
            if query.limit is None:
                sql += " LIMIT -1"
            sql += " OFFSET ?"
            parameters.append(query.offset)
        with connect(self.database_path) as db:
            return [dict(row) for row in db.execute(sql, parameters)]

    def create(self, values: JobValues) -> JobRecord:
        payload = self._validated_values(values, allow_id=False)
        if not payload:
            raise ValueError("At least one job field is required")
        columns = list(payload)
        placeholders = ", ".join("?" for _ in columns)
        sql = f"INSERT INTO jobs ({', '.join(columns)}) VALUES ({placeholders})"
        with connect(self.database_path) as db:
            cursor = db.execute(sql, [payload[column] for column in columns])
            job_id = cursor.lastrowid
        record = self.get(int(job_id))
        if record is None:  # defensive: transaction completed but row vanished
            raise JobRepositoryError("Inserted job could not be retrieved")
        return record

    def update(self, job_id: int, values: JobValues) -> JobRecord:
        payload = self._validated_values(values, allow_id=False)
        if not payload:
            raise ValueError("At least one job field is required")
        assignments = ", ".join(f"{column} = ?" for column in payload)
        with connect(self.database_path) as db:
            cursor = db.execute(
                f"UPDATE jobs SET {assignments} WHERE id = ?",
                [*payload.values(), job_id],
            )
            if cursor.rowcount == 0:
                raise JobNotFoundError(f"Canonical job not found: {job_id}")
        record = self.get(job_id)
        if record is None:
            raise JobNotFoundError(f"Canonical job not found: {job_id}")
        return record

    def _validated_values(self, values: JobValues, *, allow_id: bool) -> dict[str, object]:
        payload = dict(values)
        with connect(self.database_path) as db:
            columns = {row[1] for row in db.execute("PRAGMA table_info(jobs)")}
        allowed = columns if allow_id else columns - {"id"}
        unknown = set(payload) - allowed
        if unknown:
            raise ValueError(f"Unsupported canonical job fields: {sorted(unknown)}")
        if not allow_id and "id" in payload:
            raise ValueError("Job ID is assigned by the repository")
        return payload
