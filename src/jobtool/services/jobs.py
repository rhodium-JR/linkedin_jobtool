"""Canonical SQLite job repository backed by the Phase 1 data layer."""
from __future__ import annotations

from dataclasses import dataclass
import json
from pathlib import Path
import sqlite3
from typing import Mapping, Protocol

from ..data import connect, validate_application_database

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


def read_screening_snapshot(db: sqlite3.Connection, job_id: int) -> ScreeningJobSnapshot | None:
    """Read and verify a screening snapshot using the caller's transaction."""
    row = db.execute("""SELECT j.id,j.archived_at,j.title,j.description,j.location,j.company,
                               v.id AS version_id,v.snapshot_json
        FROM jobs j LEFT JOIN job_versions v ON v.id=(
            SELECT MAX(id) FROM job_versions WHERE job_id=j.id)
        WHERE j.id=?""", (job_id,)).fetchone()
    return screening_snapshot_from_row(row) if row is not None else None


def screening_snapshot_from_row(row: sqlite3.Row) -> ScreeningJobSnapshot:
    """Decode the shared job/version query shape without inventing provenance."""
    fields = ("title", "description", "location", "company")
    version_id = row["version_id"]
    if version_id is not None:
        try:
            snapshot = json.loads(row["snapshot_json"])
        except (TypeError, ValueError):
            snapshot = None
        if not isinstance(snapshot, dict) or any(
            field not in snapshot or snapshot[field] != row[field] for field in fields
        ):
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
