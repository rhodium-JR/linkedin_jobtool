"""SQLite repository and non-destructive import of legacy job databases."""
from __future__ import annotations

import hashlib
import json
import re
import sqlite3
import time
import unicodedata
import uuid
from contextlib import contextmanager, closing
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import parse_qsl, urlparse, urlsplit

from .application_schema import ADDED_COLUMNS, NEW_REQUIRED_COLUMNS, migrate_application_schema

APP_NAME = "LinkedInJobTool"
SCHEMA_VERSION = 5

# Historical v4 base DDL. Fresh databases apply the same v5 extension atomically.
V4_SCHEMA = """
CREATE TABLE IF NOT EXISTS schema_version (version INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS app_meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS jobs (
 id INTEGER PRIMARY KEY AUTOINCREMENT, linkedin_id TEXT, url TEXT, title TEXT,
 company TEXT, location TEXT, country TEXT, date_text TEXT, description TEXT,
 language TEXT, first_seen TEXT, last_seen TEXT, archived_at TEXT,
 repost_of_job_id INTEGER REFERENCES jobs(id) ON DELETE SET NULL,
 source_fingerprint TEXT, notes TEXT, rejected TEXT, rejection_point TEXT,
 rejection_reason TEXT, filter_reason TEXT, processing_status TEXT,
 prompted TEXT, ai_summary TEXT, ai_job_type TEXT, ai_decision TEXT
);
CREATE INDEX IF NOT EXISTS idx_jobs_title ON jobs(title);
CREATE INDEX IF NOT EXISTS idx_jobs_last_seen ON jobs(last_seen);
CREATE TABLE IF NOT EXISTS job_identifiers (
 id INTEGER PRIMARY KEY, job_id INTEGER NOT NULL REFERENCES jobs(id) ON DELETE CASCADE,
 kind TEXT NOT NULL, value TEXT NOT NULL, normalized TEXT NOT NULL, source TEXT,
 first_seen TEXT, last_seen TEXT, UNIQUE(kind, normalized)
);
CREATE TABLE IF NOT EXISTS identifier_conflicts (
 id INTEGER PRIMARY KEY, job_id INTEGER REFERENCES jobs(id) ON DELETE SET NULL,
 existing_job_id INTEGER REFERENCES jobs(id) ON DELETE SET NULL,
 kind TEXT NOT NULL, value TEXT NOT NULL, normalized TEXT NOT NULL, source TEXT,
 source_row_id INTEGER, created_at TEXT NOT NULL, resolution TEXT
);
CREATE TABLE IF NOT EXISTS job_versions (
 id INTEGER PRIMARY KEY, job_id INTEGER NOT NULL REFERENCES jobs(id) ON DELETE CASCADE,
 observed_at TEXT, description_hash TEXT, snapshot_json TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS screening_runs (
 id INTEGER PRIMARY KEY, job_id INTEGER NOT NULL REFERENCES jobs(id) ON DELETE CASCADE,
 run_at TEXT, prompt_hash TEXT, provider TEXT, model TEXT, input_version_id INTEGER,
 result_json TEXT, status TEXT, error TEXT, source_db TEXT, source_row_id INTEGER,
 source_hash TEXT
);
CREATE TABLE IF NOT EXISTS matching_runs (
 id INTEGER PRIMARY KEY, job_id INTEGER NOT NULL REFERENCES jobs(id) ON DELETE CASCADE,
 run_at TEXT, prompt_hash TEXT, provider TEXT, model TEXT, input_version_id INTEGER,
 result_json TEXT, status TEXT, error TEXT,
 legacy_score INTEGER, legacy_level TEXT, legacy_strengths TEXT,
 legacy_gaps TEXT, legacy_reason TEXT, source_db TEXT, source_row_id INTEGER, source_hash TEXT
);
CREATE TABLE IF NOT EXISTS applications (
 id INTEGER PRIMARY KEY, job_id INTEGER REFERENCES jobs(id) ON DELETE SET NULL,
 company_snapshot TEXT, title_snapshot TEXT, source_url_snapshot TEXT,
 status TEXT NOT NULL DEFAULT 'Preparing', applied_at TEXT, notes TEXT,
 created_at TEXT NOT NULL, updated_at TEXT NOT NULL, archived_at TEXT
);
CREATE TABLE IF NOT EXISTS application_documents (
 id INTEGER PRIMARY KEY, application_id INTEGER NOT NULL REFERENCES applications(id) ON DELETE CASCADE,
 document_type TEXT NOT NULL, file_path TEXT NOT NULL, version INTEGER NOT NULL,
 generated_at TEXT NOT NULL, generation_mode TEXT, metadata_json TEXT,
 UNIQUE(application_id, document_type, version)
);
CREATE TABLE IF NOT EXISTS application_events (
 id INTEGER PRIMARY KEY, application_id INTEGER NOT NULL REFERENCES applications(id) ON DELETE CASCADE,
 document_id INTEGER REFERENCES application_documents(id) ON DELETE SET NULL,
 event_type TEXT NOT NULL, occurred_at TEXT NOT NULL, note TEXT
);
CREATE TABLE IF NOT EXISTS migration_ledger (
 source_db TEXT NOT NULL, source_row_id INTEGER NOT NULL, job_id INTEGER NOT NULL REFERENCES jobs(id),
 source_hash TEXT NOT NULL, imported_at TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'imported',
 PRIMARY KEY(source_db, source_row_id)
);
CREATE TABLE IF NOT EXISTS assessment_import_ledger (
 source_db TEXT NOT NULL, source_row_id INTEGER NOT NULL, source_hash TEXT NOT NULL,
 assessment_type TEXT NOT NULL, imported_at TEXT NOT NULL,
 PRIMARY KEY(source_db,source_row_id,source_hash,assessment_type)
);
CREATE TABLE IF NOT EXISTS scrape_runs (
 id TEXT PRIMARY KEY, started_at TEXT NOT NULL, completed_at TEXT,
 status TEXT NOT NULL CHECK(status IN ('running','succeeded','failed','cancelled')),
 selected_searches INTEGER NOT NULL DEFAULT 0 CHECK(selected_searches >= 0),
 searches_started INTEGER NOT NULL DEFAULT 0 CHECK(searches_started >= 0),
 searches_completed INTEGER NOT NULL DEFAULT 0 CHECK(searches_completed >= 0),
 searches_failed INTEGER NOT NULL DEFAULT 0 CHECK(searches_failed >= 0),
 jobs_discovered INTEGER NOT NULL DEFAULT 0 CHECK(jobs_discovered >= 0),
 new_jobs INTEGER NOT NULL DEFAULT 0 CHECK(new_jobs >= 0),
 updated_jobs INTEGER NOT NULL DEFAULT 0 CHECK(updated_jobs >= 0),
 unchanged_jobs INTEGER NOT NULL DEFAULT 0 CHECK(unchanged_jobs >= 0),
 repeated_observations INTEGER NOT NULL DEFAULT 0 CHECK(repeated_observations >= 0),
 extraction_failures INTEGER NOT NULL DEFAULT 0 CHECK(extraction_failures >= 0),
 warnings INTEGER NOT NULL DEFAULT 0 CHECK(warnings >= 0),
 cancellation_requested INTEGER NOT NULL DEFAULT 0 CHECK(cancellation_requested IN (0,1)),
 cancellation_completed INTEGER NOT NULL DEFAULT 0 CHECK(cancellation_completed IN (0,1)),
 browser_cleanup TEXT NOT NULL DEFAULT 'not_started'
   CHECK(browser_cleanup IN ('not_started','succeeded','failed','unknown')),
 error_type TEXT, error_message TEXT, search_summary_json TEXT NOT NULL DEFAULT '[]',
 CHECK(searches_started <= selected_searches),
 CHECK(searches_completed + searches_failed <= searches_started),
 CHECK(cancellation_completed = 0 OR cancellation_requested = 1),
 CHECK((status = 'running' AND completed_at IS NULL) OR
       (status != 'running' AND completed_at IS NOT NULL))
);
CREATE INDEX IF NOT EXISTS idx_scrape_runs_started ON scrape_runs(started_at);
CREATE TABLE IF NOT EXISTS job_observations (
 id INTEGER PRIMARY KEY, job_id INTEGER NOT NULL REFERENCES jobs(id) ON DELETE CASCADE,
 scrape_run_id TEXT NOT NULL REFERENCES scrape_runs(id) ON DELETE CASCADE,
 observed_at TEXT NOT NULL, search_name TEXT, search_country TEXT, search_url TEXT,
 source_url TEXT, observed_linkedin_id TEXT, observed_description_hash TEXT,
 outcome TEXT NOT NULL CHECK(outcome IN ('new','changed','unchanged','repeated')),
 metadata_json TEXT NOT NULL DEFAULT '{}'
);
CREATE INDEX IF NOT EXISTS idx_job_observations_job_time ON job_observations(job_id, observed_at);
CREATE INDEX IF NOT EXISTS idx_job_observations_run_time ON job_observations(scrape_run_id, observed_at);
CREATE INDEX IF NOT EXISTS idx_job_observations_time ON job_observations(observed_at);
"""

V4_REQUIRED_TABLES = {"schema_version", "app_meta", "jobs", "job_identifiers", "identifier_conflicts", "job_versions",
                   "screening_runs", "matching_runs", "applications",
                   "application_documents", "application_events", "migration_ledger", "assessment_import_ledger",
                   "scrape_runs", "job_observations"}
V4_REQUIRED_COLUMNS = {
    "schema_version": {"version"}, "app_meta": {"key", "value"}, "jobs": {"id", "title", "linkedin_id", "url", "archived_at"},
    "job_identifiers": {"job_id", "kind", "normalized"}, "job_versions": {"job_id", "snapshot_json"},
    "screening_runs": {"job_id", "result_json", "status"}, "matching_runs": {"job_id", "result_json", "status"},
    "applications": {"id", "job_id", "status"}, "application_documents": {"application_id", "file_path", "version"},
    "application_events": {"application_id", "event_type"}, "migration_ledger": {"source_db", "source_row_id", "source_hash", "status"},
    "identifier_conflicts": {"id", "job_id", "existing_job_id", "kind", "value", "normalized", "created_at"},
    "scrape_runs": {"id", "started_at", "completed_at", "status", "jobs_discovered", "search_summary_json"},
    "job_observations": {"id", "job_id", "scrape_run_id", "observed_at", "outcome", "metadata_json"},
}
V4_REQUIRED_COLUMNS["applications"].update({"company_snapshot", "title_snapshot", "source_url_snapshot", "applied_at", "notes", "created_at", "updated_at", "archived_at"})
V4_REQUIRED_COLUMNS["application_documents"].update({"id", "document_type", "generated_at", "generation_mode", "metadata_json"})
V4_REQUIRED_COLUMNS["application_events"].update({"id", "document_id", "occurred_at", "note"})
REQUIRED_TABLES = V4_REQUIRED_TABLES | NEW_REQUIRED_COLUMNS.keys()
REQUIRED_COLUMNS = {**V4_REQUIRED_COLUMNS, **NEW_REQUIRED_COLUMNS,
                    **{table: V4_REQUIRED_COLUMNS[table] | columns.keys()
                       for table, columns in ADDED_COLUMNS.items()}}


def default_data_dir() -> Path:
    import os
    return Path(os.environ.get("LOCALAPPDATA", Path.home() / "AppData/Local")) / APP_NAME


@contextmanager
def connect(path: Path, *, require_existing: bool = False):
    if require_existing:
        db = sqlite3.connect(path.resolve().as_uri() + "?mode=rw", uri=True, timeout=15)
    else:
        path.parent.mkdir(parents=True, exist_ok=True)
        db = sqlite3.connect(str(path), timeout=15)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA foreign_keys=ON")
    db.execute("PRAGMA busy_timeout=15000")
    db.execute("PRAGMA journal_mode=WAL")
    try:
        yield db
        db.commit()
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()


def database_schema_version(path: Path) -> int | None:
    """Cheap read-only startup probe; never initialise an unrelated database."""
    if not path.exists():
        return None
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        try:
            rows = db.execute("SELECT version FROM schema_version").fetchall()
            identity = db.execute("SELECT value FROM app_meta WHERE key='application_id'").fetchone()
        except sqlite3.Error as exc:
            raise ValueError("Not a Job Tool database; schema version missing") from exc
        if len(rows) != 1 or type(rows[0][0]) is not int or not 1 <= rows[0][0] <= SCHEMA_VERSION:
            raise ValueError("Unsupported canonical database schema version")
        if identity != ('linkedin-job-tool',):
            raise ValueError("Database application identity is missing or invalid")
        return rows[0][0]


def _unique_backup_path(path: Path, label: str) -> Path:
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    # Bound names even when backing up a previously named staging database.
    return path.with_name(f"{path.stem[:12]}.{label}-{stamp}-{uuid.uuid4().hex[:12]}{path.suffix}")


def _schema_statements(db):
    # Execute individual DDL statements, avoiding executescript's implicit commit.
    for sql in V4_SCHEMA.split(";"):
        if sql.strip():
            db.execute(sql)


def initialize(path: Path) -> None:
    path = Path(path)
    current = database_schema_version(path)
    if current == SCHEMA_VERSION:
        validate_application_database(path)
        return
    # Check before connecting for mutation, including the previous schema shape.
    if current == 4:
        validate_application_database(path, allowed_versions=(4,))
    elif current is not None:
        with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
            if db.execute("PRAGMA integrity_check").fetchone()[0] != "ok" or db.execute("PRAGMA foreign_key_check").fetchone():
                raise ValueError("Invalid older canonical database")
            if db.execute("SELECT value FROM app_meta WHERE key='application_id'").fetchone() != ('linkedin-job-tool',):
                raise ValueError("Database application identity is missing or invalid")
    with connect(path, require_existing=current is not None) as db:
        db.execute("BEGIN IMMEDIATE")
        if current is None:
            if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' LIMIT 1").fetchone():
                raise ValueError("Database appeared during initialisation; refusing to overwrite it")
            _schema_statements(db)
            db.execute("INSERT INTO schema_version VALUES (4)")
            db.execute("INSERT INTO app_meta VALUES('application_id','linkedin-job-tool')")
        else:
            if db.execute("SELECT version FROM schema_version").fetchone()[0] != current:
                raise ValueError("Database schema changed during migration preparation")
            # The write reservation prevents another writer changing the source
            # between the backup snapshot and the migration transaction.
            backup = _unique_backup_path(path, f"pre-v{SCHEMA_VERSION}-migration")
            backup_database(path, backup)
            if current == 4:
                validate_application_database(backup, allowed_versions=(4,))
            if current < 2:
                cols = {r[1] for r in db.execute("PRAGMA table_info(migration_ledger)")}
                if "status" not in cols:
                    db.execute("ALTER TABLE migration_ledger ADD COLUMN status TEXT NOT NULL DEFAULT 'imported'")
            if current < 3:
                for table in ("screening_runs", "matching_runs"):
                    cols = {r[1] for r in db.execute(f"PRAGMA table_info({table})")}
                    for col, sql_type in (("source_db", "TEXT"), ("source_row_id", "INTEGER"), ("source_hash", "TEXT"),
                                          ("provider", "TEXT"), ("model", "TEXT"), ("prompt_hash", "TEXT")):
                        if col not in cols:
                            db.execute(f"ALTER TABLE {table} ADD COLUMN {col} {sql_type}")
            if current < 4:
                _migrate_to_v4(db)
                _schema_statements(db)
        before = {table: db.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
                  for table in V4_REQUIRED_TABLES}
        migrate_application_schema(db)
        for table, count in before.items():
            if db.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0] != count:
                raise RuntimeError(f"Migration changed the row count of {table}")
        _validate_schema(db, SCHEMA_VERSION)
        db.execute("UPDATE schema_version SET version=?", (SCHEMA_VERSION,))


def _migrate_to_v4(db: sqlite3.Connection) -> None:
    """Add scrape history and retain unresolved identifier conflicts in v4."""
    db.execute("""CREATE TABLE scrape_runs (
        id TEXT PRIMARY KEY, started_at TEXT NOT NULL, completed_at TEXT,
        status TEXT NOT NULL CHECK(status IN ('running','succeeded','failed','cancelled')),
        selected_searches INTEGER NOT NULL DEFAULT 0 CHECK(selected_searches >= 0),
        searches_started INTEGER NOT NULL DEFAULT 0 CHECK(searches_started >= 0),
        searches_completed INTEGER NOT NULL DEFAULT 0 CHECK(searches_completed >= 0),
        searches_failed INTEGER NOT NULL DEFAULT 0 CHECK(searches_failed >= 0),
        jobs_discovered INTEGER NOT NULL DEFAULT 0 CHECK(jobs_discovered >= 0),
        new_jobs INTEGER NOT NULL DEFAULT 0 CHECK(new_jobs >= 0),
        updated_jobs INTEGER NOT NULL DEFAULT 0 CHECK(updated_jobs >= 0),
        unchanged_jobs INTEGER NOT NULL DEFAULT 0 CHECK(unchanged_jobs >= 0),
        repeated_observations INTEGER NOT NULL DEFAULT 0 CHECK(repeated_observations >= 0),
        extraction_failures INTEGER NOT NULL DEFAULT 0 CHECK(extraction_failures >= 0),
        warnings INTEGER NOT NULL DEFAULT 0 CHECK(warnings >= 0),
        cancellation_requested INTEGER NOT NULL DEFAULT 0 CHECK(cancellation_requested IN (0,1)),
        cancellation_completed INTEGER NOT NULL DEFAULT 0 CHECK(cancellation_completed IN (0,1)),
        browser_cleanup TEXT NOT NULL DEFAULT 'not_started'
          CHECK(browser_cleanup IN ('not_started','succeeded','failed','unknown')),
        error_type TEXT, error_message TEXT, search_summary_json TEXT NOT NULL DEFAULT '[]',
        CHECK(searches_started <= selected_searches),
        CHECK(searches_completed + searches_failed <= searches_started),
        CHECK(cancellation_completed = 0 OR cancellation_requested = 1),
        CHECK((status = 'running' AND completed_at IS NULL) OR
              (status != 'running' AND completed_at IS NOT NULL))
    )""")
    db.execute("CREATE INDEX idx_scrape_runs_started ON scrape_runs(started_at)")
    db.execute("""CREATE TABLE job_observations (
        id INTEGER PRIMARY KEY, job_id INTEGER NOT NULL REFERENCES jobs(id) ON DELETE CASCADE,
        scrape_run_id TEXT NOT NULL REFERENCES scrape_runs(id) ON DELETE CASCADE,
        observed_at TEXT NOT NULL, search_name TEXT, search_country TEXT, search_url TEXT,
        source_url TEXT, observed_linkedin_id TEXT, observed_description_hash TEXT,
        outcome TEXT NOT NULL CHECK(outcome IN ('new','changed','unchanged','repeated')),
        metadata_json TEXT NOT NULL DEFAULT '{}'
    )""")
    db.execute("CREATE INDEX idx_job_observations_job_time ON job_observations(job_id, observed_at)")
    db.execute("CREATE INDEX idx_job_observations_run_time ON job_observations(scrape_run_id, observed_at)")
    db.execute("CREATE INDEX idx_job_observations_time ON job_observations(observed_at)")

    # Older schema required two canonical jobs even for a not-yet-resolved conflict.
    # Nullable anchors preserve unresolved evidence without inventing a job record.
    db.execute("""CREATE TABLE identifier_conflicts_v4 (
        id INTEGER PRIMARY KEY,
        job_id INTEGER REFERENCES jobs(id) ON DELETE SET NULL,
        existing_job_id INTEGER REFERENCES jobs(id) ON DELETE SET NULL,
        kind TEXT NOT NULL, value TEXT NOT NULL, normalized TEXT NOT NULL, source TEXT,
        source_row_id INTEGER, created_at TEXT NOT NULL, resolution TEXT
    )""")
    db.execute("""INSERT INTO identifier_conflicts_v4
        (id,job_id,existing_job_id,kind,value,normalized,source,source_row_id,created_at,resolution)
        SELECT id,job_id,existing_job_id,kind,value,normalized,source,source_row_id,created_at,resolution
        FROM identifier_conflicts""")
    db.execute("DROP TABLE identifier_conflicts")
    db.execute("ALTER TABLE identifier_conflicts_v4 RENAME TO identifier_conflicts")
    db.execute("UPDATE schema_version SET version=4")


def _validate_schema(db, version: int) -> dict:
    """Validate the transaction's schema before publishing its version marker."""
    integrity = db.execute("PRAGMA integrity_check").fetchone()[0]
    if integrity != "ok":
        raise ValueError("SQLite integrity check failed")
    tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    required_tables = REQUIRED_TABLES if version == 5 else V4_REQUIRED_TABLES
    missing = required_tables - tables
    if missing:
        raise ValueError(f"Not a Job Tool database; missing tables: {sorted(missing)}")
    app_id = db.execute("SELECT value FROM app_meta WHERE key='application_id'").fetchone()
    if not app_id or app_id[0] != "linkedin-job-tool":
        raise ValueError("Database application identity is missing or invalid")
    required_columns = REQUIRED_COLUMNS if version == 5 else V4_REQUIRED_COLUMNS
    for table, required in required_columns.items():
        actual = {r[1] for r in db.execute(f"PRAGMA table_info({table})")}
        if required - actual:
            raise ValueError(f"Application schema columns missing: {table}: {sorted(required - actual)}")
    if version == 5:
        objects = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type IN ('index','trigger')")}
        if not {"idx_application_storage_key", "application_storage_key_insert", "application_storage_key_immutable"} <= objects:
            raise ValueError("Missing application storage identity constraint")
        if db.execute("SELECT 1 FROM applications WHERE storage_key IS NULL OR storage_key='' LIMIT 1").fetchone():
            raise ValueError("Missing application storage identity")
        if db.execute("SELECT 1 FROM applications GROUP BY storage_key HAVING COUNT(*)>1 LIMIT 1").fetchone():
            raise ValueError("Duplicate application storage identity")
    if db.execute("PRAGMA foreign_key_check").fetchone():
        raise ValueError("Foreign key check failed")
    return {"integrity": integrity, "schema_version": version, "jobs": db.execute("SELECT COUNT(*) FROM jobs").fetchone()[0]}


def validate_application_database(path: Path, *, allowed_versions=(SCHEMA_VERSION,)) -> dict:
    """Version-specific read-only validation; older schemas are accepted only explicitly."""
    if not path.is_file():
        raise ValueError("Database file does not exist")
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        db.execute("BEGIN")
        try:
            versions = db.execute("SELECT version FROM schema_version").fetchall()
        except sqlite3.Error as exc:
            raise ValueError("Not a Job Tool database; schema version missing") from exc
        if len(versions) != 1 or versions[0][0] not in allowed_versions or versions[0][0] not in (4, 5):
            raise ValueError("Unsupported application schema version")
        return _validate_schema(db, versions[0][0])


def list_jobs(path: Path) -> list[dict]:
    if not path.exists():
        return []
    with connect(path) as db:
        return [dict(row) for row in db.execute(
            "SELECT id,title,company,location,last_seen,url,linkedin_id FROM jobs "
            "WHERE archived_at IS NULL ORDER BY COALESCE(last_seen,'' ) DESC,title COLLATE NOCASE"
        )]


def _norm(value: str | None) -> str:
    return " ".join((value or "").casefold().split())


def normalize_url(value: str | None) -> str | None:
    if not value:
        return None
    parsed = urlparse(value.strip())
    match = re.search(r"/jobs/view/(\d+)", parsed.path, re.I)
    if match:
        return f"linkedin:{match.group(1)}"
    if parsed.netloc.lower().endswith("linkedin.com"):
        return "https://www.linkedin.com" + parsed.path.rstrip("/").lower()
    return value.strip().rstrip("/").lower()


def fingerprint(row: dict) -> str | None:
    # Exact conservative fingerprint; fuzzy text similarity is never auto-merged.
    parts = [_norm(str(row.get(k) or "")) for k in ("company", "title", "location", "description")]
    if not parts[1] or not parts[3]:
        return None
    return hashlib.sha256("|".join(parts).encode("utf-8")).hexdigest()


def _read_source(path: Path) -> tuple[list[dict], list[dict]]:
    if not path.exists():
        return [], []
    uri = path.resolve().as_uri() + "?mode=ro"
    with closing(sqlite3.connect(uri, uri=True)) as db:
        db.row_factory = sqlite3.Row
        tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if "jobs" not in tables:
            return [], [{"source": str(path), "error": "jobs table missing"}]
        cols = {r[1] for r in db.execute("PRAGMA table_info(jobs)")}
        if "id" not in cols:
            return [], [{"source": str(path), "error": "jobs.id missing"}]
        return [dict(r) for r in db.execute("SELECT * FROM jobs")], []


def _identity(row: dict) -> tuple[str, str] | None:
    lid = str(row.get("linkedin_id") or "").strip()
    if lid:
        return "linkedin_id", lid
    url = normalize_url(row.get("link") or row.get("url"))
    if url:
        return ("linkedin_id", url.split(":", 1)[1]) if url.startswith("linkedin:") else ("url", url)
    fp = fingerprint(row)
    return ("fingerprint", fp) if fp else None


def _identifiers(row: dict) -> list[tuple[str, str, str]]:
    values = []
    lid = str(row.get("linkedin_id") or "").strip()
    url = normalize_url(row.get("link") or row.get("url"))
    url_id = url.split(":", 1)[1] if url and url.startswith("linkedin:") else None
    if lid:
        values.append(("linkedin_id", lid, lid))
    if url_id:
        canonical_url = f"https://www.linkedin.com/jobs/view/{url_id}/"
        values.append(("url", row.get("link") or row.get("url"), canonical_url))
        # Keep URL-derived LinkedIn identity separately and report disagreement.
        values.append(("url_job_id", url_id, url_id))
    elif url:
        values.append(("url", row.get("link") or row.get("url"), url))
    fp = fingerprint(row)
    if fp and not lid and not url_id:
        values.append(("fingerprint", fp, fp))
    return values


def inspect_sources(paths: list[Path]) -> dict:
    """Produce read-only counts, validation errors, dedupe groups and conflicts."""
    records: list[dict] = []
    report = {"sources": [], "invalid": [], "groups": [], "conflicts": [], "warnings": [], "schema_differences": []}
    for path in paths:
        rows, errors = _read_source(path)
        report["invalid"].extend(errors)
        report["sources"].append({"path": str(path), "exists": path.exists(), "count": len(rows)})
        if path.exists() and rows:
            expected = {"id", "linkedin_id", "link", "title", "company", "location", "description", "first_seen", "last_seen"}
            report["schema_differences"].append({"source": str(path), "missing_optional_fields": sorted(expected - set(rows[0]))})
            with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as schema_db:
                declared = {r[1]: (r[2] or "").upper() for r in schema_db.execute("PRAGMA table_info(jobs)")}
            for field in ("linkedin_id", "link", "title", "company", "location", "description", "first_seen", "last_seen"):
                if field in declared and declared[field] not in ("TEXT", ""):
                    report["invalid"].append({"source": path.name, "field": field, "error": f"expected TEXT column, got {declared[field]}"})
        for row in rows:
            row["_source"] = str(path.resolve())
            absent = [field for field in ("link", "title", "company", "location", "description") if not row.get(field)]
            if absent:
                report["warnings"].append({"type": "missing_fields", "source": path.name, "id": row.get("id"), "fields": absent})
            if not row.get("title") and not row.get("linkedin_id") and not row.get("link"):
                report["invalid"].append({"source": path.name, "id": row.get("id"), "error": "missing title and stable identifiers"})
            for field in ("linkedin_id", "link", "title", "company", "location", "description"):
                value = row.get(field)
                if value is not None and not isinstance(value, str):
                    report["invalid"].append({"source": path.name, "id": row.get("id"), "field": field, "error": f"expected text, got {type(value).__name__}"})
            for field in ("first_seen", "last_seen", "last_processed", "matched_at"):
                value = row.get(field)
                if value:
                    try:
                        datetime.fromisoformat(str(value).replace("Z", "+00:00"))
                    except ValueError:
                        report["invalid"].append({"source": path.name, "id": row.get("id"), "field": field, "error": "invalid ISO date/time"})
            score = row.get("match_score")
            if score is not None and (not isinstance(score, int) or not 0 <= score <= 100):
                report["invalid"].append({"source": path.name, "id": row.get("id"), "field": "match_score", "error": "expected integer 0..100"})
            lid = str(row.get("linkedin_id") or "").strip()
            url = normalize_url(row.get("link") or row.get("url"))
            if lid and url and url.startswith("linkedin:") and lid != url.split(":", 1)[1]:
                report["conflicts"].append({"identity": f"identifier-mismatch:{row['_source']}:{row.get('id')}", "field": "linkedin_id_vs_url", "values": [lid, url]})
            records.append(row)
    buckets: dict[tuple[str, str], list[dict]] = {}
    for row in records:
        key = _identity(row)
        if key:
            buckets.setdefault(key, []).append(row)
    for key, group in buckets.items():
        if len(group) < 2:
            continue
        report["groups"].append({"kind": key[0], "value": key[1], "records": [{"source": r["_source"], "id": r.get("id")} for r in group]})
        for field in ("title", "company", "description", "location"):
            values = sorted({str(r.get(field)).strip() for r in group if r.get(field) not in (None, "")})
            if len(values) > 1:
                    report["conflicts"].append({"identity": f"{key[0]}:{key[1]}", "field": field, "values": values})
    # Fuzzy possibilities are surfaced but never auto-merged.
    for i, left in enumerate(records):
        for right in records[i + 1:]:
            if _identity(left) == _identity(right):
                continue
            if _norm(left.get("title")) and _norm(left.get("title")) == _norm(right.get("title")) and _norm(left.get("company")) == _norm(right.get("company")):
                report["warnings"].append({"type": "possible_duplicate_review", "records": [[left["_source"], left.get("id")], [right["_source"], right.get("id")]]})
    return report


def _source_hash(row: dict) -> str:
    return hashlib.sha256(json.dumps(row, sort_keys=True, default=str).encode("utf-8")).hexdigest()


def material_text(value: str | None) -> str | None:
    """The canonical scraper's material text comparison."""
    if value is None:
        return None
    if not isinstance(value, str):
        raise ValueError("Invalid material text")
    return " ".join(unicodedata.normalize("NFKC", value).casefold().split()) or None


def invalidate_screening_projection(db: sqlite3.Connection, job_id: int) -> None:
    db.execute("""UPDATE jobs SET rejected=NULL,rejection_point=NULL,rejection_reason=NULL,
        filter_reason=NULL,processing_status='UNPROCESSED',prompted='N',
        ai_summary=NULL,ai_job_type=NULL,ai_decision=NULL WHERE id=?""", (job_id,))


def _import_material_key(row, *, source: bool):
    """A conservative comparison of identified LinkedIn import snapshots."""
    try:
        lid = str(row.get("linkedin_id") or "").strip()
        url = row.get("link" if source else "url")
        parsed = urlsplit(url or "")
        parsed.port  # reject malformed ports
        host = parsed.hostname or ""
        match = re.fullmatch(r"/jobs/view/(\d+)/?", parsed.path)
        if (not lid.isascii() or not lid.isdigit() or not match or match[1] != lid
                or parsed.scheme not in {"http", "https"} or parsed.username is not None or parsed.password is not None
                or any(value != lid for key, value in parse_qsl(parsed.query, keep_blank_values=True)
                       if key.casefold() == "currentjobid")
                or not (host == "linkedin.com" or host.endswith(".linkedin.com"))):
            return None
        fields = tuple(material_text(row.get(field)) for field in
                       ("title", "company", "location", "country", "date_text", "description"))
        if not all(fields[index] for index in (0, 1, 2, 5)):
            return None
        key = (lid, *fields)
        return (*key, material_text(row.get("company_link")), material_text(row.get("insights"))) if source else key
    except (ValueError, TypeError):
        return None


def imported_version_scopes(db: sqlite3.Connection, job_ids: tuple[int, ...] | None = None) -> dict[int, tuple[int, ...]]:
    """Recognise the contiguous equivalent tail of ledger-backed legacy snapshots.

    The returned IDs are ordered newest first. No historical records are rewritten.
    A missing ledger, conflicting identity or material difference stops the tail.
    """
    condition = " AND m.job_id IN (SELECT value FROM json_each(?))" if job_ids is not None else ""
    args = (json.dumps(job_ids),) if job_ids is not None else ()
    provenance = {}
    for row in db.execute(f"""SELECT m.job_id,m.source_db,m.source_row_id,m.source_hash
        FROM migration_ledger m WHERE m.status IN ('imported','source_removed'){condition}
        UNION SELECT m.job_id,a.source_db,a.source_row_id,a.source_hash
        FROM migration_ledger m JOIN assessment_import_ledger a
          ON a.source_db=m.source_db AND a.source_row_id=m.source_row_id
        WHERE m.status IN ('imported','source_removed','kept_changed'){condition}""", args + args):
        if Path(row['source_db']).name.casefold() in {'all_jobs.db', 'jobs.db'}:
            provenance.setdefault(row['job_id'], set()).add((row['source_row_id'], row['source_hash']))
    if not provenance:
        return {}
    # Scan versions once; a JSON virtual-table driven join otherwise repeated
    # the unindexed version scan per imported vacancy on large histories.
    rows = db.execute("""WITH unresolved AS (
            SELECT job_id FROM identifier_conflicts WHERE resolution IS NULL
            UNION SELECT existing_job_id FROM identifier_conflicts WHERE resolution IS NULL
        )
        SELECT j.id,j.linkedin_id,j.url,j.title,j.company,j.location,j.country,j.date_text,j.description,
               v.id AS version_id,v.snapshot_json
        FROM job_versions v CROSS JOIN jobs j ON j.id=v.job_id
        LEFT JOIN unresolved u ON u.job_id=j.id
        WHERE v.job_id IN (SELECT value FROM json_each(?)) AND u.job_id IS NULL
        ORDER BY j.id,v.id DESC""", (json.dumps(list(provenance)),))
    from itertools import groupby

    scopes = {}
    for owner, versions in groupby(rows, key=lambda row: row['id']):
        ids = []
        previous_key = None
        for version in versions:
            try:
                snapshot = json.loads(version['snapshot_json'])
                if not isinstance(snapshot, dict) or (snapshot.get('id'), _source_hash(snapshot)) not in provenance.get(owner, ()):
                    break
                key = _import_material_key(snapshot, source=True)
                if key is None or key[:-2] != _import_material_key(dict(version), source=False):
                    break
                if previous_key is not None and key != previous_key:
                    break
            except (TypeError, ValueError):
                break
            ids.append(version['version_id'])
            previous_key = key
        if ids:
            scopes[owner] = tuple(ids)
    return scopes


def compare_import(paths: list[Path], canonical: Path) -> dict:
    """Dry-run source-to-canonical comparison, including changes and removals."""
    report = inspect_sources(paths)
    report["source_changes"] = []
    if not canonical.exists():
        report["source_changes"].append({"state": "no_existing_canonical"})
        return report
    validate_application_database(canonical)
    with connect(canonical) as db:
        for path in paths:
            source_key = str(path.resolve())
            rows, _ = _read_source(path)
            seen = set()
            states = {"unchanged": 0, "changed": 0, "added": 0, "removed": 0}
            for row in rows:
                rid = row["id"]; seen.add(rid)
                ledger = db.execute("SELECT source_hash,status,job_id FROM migration_ledger WHERE source_db=? AND source_row_id=?", (source_key,rid)).fetchone()
                digest = _source_hash(row)
                if ledger is None:
                    state = "added"
                elif ledger[0] == digest:
                    state = "unchanged"
                else:
                    state = "changed"
                    report["conflicts"].append({"identity": f"source-change:{source_key}::{rid}", "field": "record", "values": [ledger[0],digest]})
                states[state] += 1
            old_ids = {r[0] for r in db.execute("SELECT source_row_id FROM migration_ledger WHERE source_db=?", (source_key,))}
            removed = sorted(old_ids - seen)
            states["removed"] = len(removed)
            report["source_changes"].append({"source": source_key, **states, "removed_ids": removed})
    return report


def import_sources(paths: list[Path], target: Path, resolutions: dict | None = None,
                   source_choices: dict | None = None, progress=None) -> dict:
    """Import to a new DB. Existing source databases are opened read-only and never changed."""
    target_existed = target.exists()
    if target_existed:
        # Permit idempotent re-runs only against this application's known schema.
        try:
            with closing(sqlite3.connect(str(target))) as existing_db:
                version = existing_db.execute("SELECT version FROM schema_version LIMIT 1").fetchone()
        except sqlite3.Error as exc:
            raise ValueError("Existing target is not a recognized canonical database") from exc
        if not version or version[0] != SCHEMA_VERSION:
            raise ValueError("Existing target schema version is unsupported")
    report = compare_import(paths, target) if target.exists() else inspect_sources(paths)
    if report["invalid"]:
        raise ValueError(f"Invalid source records: {report['invalid'][:3]}")
    # Identifier conflicts require an explicit choice of which stable identity to use.
    for path in paths:
        for row in _read_source(path)[0]:
            lid = str(row.get("linkedin_id") or "").strip()
            url = normalize_url(row.get("link") or row.get("url"))
            if lid and url and url.startswith("linkedin:") and lid != url.split(":", 1)[1]:
                key = f"identifier-mismatch:{path.resolve()}:{row.get('id')}:linkedin_id_vs_url"
                if not (resolutions or {}).get(key):
                    raise ValueError(f"Mismatched ID/URL requires explicit identity choice: {key}")
    unresolved = [c for c in report["conflicts"] if
                  c["identity"].startswith("source-change:") and not (source_choices or {}).get(c["identity"].removeprefix("source-change:"))
                  or not c["identity"].startswith("source-change:") and not (resolutions or {}).get(c["identity"] + ":" + c["field"])]
    if unresolved:
        raise ValueError("Unresolved conflicts require explicit field resolutions")
    # Init then transact all imported rows. A failed import removes only this newly-created target.
    initialize(target)
    try:
        from .services.jobs import read_screening_snapshot
        from .services.screening import ScreeningOrigin, ScreeningService, ScreeningState

        screening = ScreeningService(target)
        with connect(target) as dst:
            dst.execute("BEGIN IMMEDIATE")
            total_rows = sum((len(_read_source(p)[0]) for p in paths), 0)
            processed = 0
            for path in paths:
                rows, errors = _read_source(path)
                if errors:
                    raise ValueError(str(errors))
                for row in rows:
                    row_id = row["id"]
                    source_key = str(path.resolve())
                    digest = _source_hash(row)
                    ledger = dst.execute("SELECT source_hash,job_id FROM migration_ledger WHERE source_db=? AND source_row_id=?", (source_key, row_id)).fetchone()
                    if ledger and ledger[0] == digest:
                        processed += 1
                        if progress: progress(processed, total_rows, f"Unchanged row {row_id}")
                        continue
                    choice_key = f"{source_key}::{row_id}"
                    if ledger and (source_choices or {}).get(choice_key) == "keep":
                        dst.execute("UPDATE migration_ledger SET source_hash=?,imported_at=?,status='kept_changed' WHERE source_db=? AND source_row_id=?",
                                    (digest,datetime.now(timezone.utc).isoformat(),source_key,row_id))
                        processed += 1
                        if progress: progress(processed,total_rows,f"Kept canonical version for changed row {row_id}")
                        continue
                    import_row = dict(row)
                    lid = str(row.get("linkedin_id") or "").strip()
                    url = normalize_url(row.get("link") or row.get("url"))
                    if lid and url and url.startswith("linkedin:") and lid != url.split(":", 1)[1]:
                        key = f"identifier-mismatch:{path.resolve()}:{row_id}:linkedin_id_vs_url"
                        selected = (resolutions or {}).get(key)
                        if selected == url:
                            import_row["linkedin_id"] = url.split(":", 1)[1]
                        elif selected != lid:
                            raise ValueError(f"Invalid identity selection for {key}")
                    identity = _identity(import_row)
                    # A fingerprint collision might be a repost; surface it but never merge automatically.
                    if identity and identity[0] == "fingerprint":
                        identity = None
                    existing = None
                    if identity:
                        existing = dst.execute(
                            "SELECT j.* FROM jobs j JOIN job_identifiers i ON i.job_id=j.id WHERE i.kind=? AND i.normalized=? LIMIT 1",
                            identity,
                        ).fetchone()
                    now = datetime.now(timezone.utc).isoformat()
                    if existing:
                        job_id = existing["id"]
                        # Master database values win for conflicting fields; preserve otherwise non-empty source values.
                        is_master = Path(path).name.casefold() == "all_jobs.db"
                        fields = {"title": row.get("title"), "company": row.get("company"), "location": row.get("location"),
                                  "country": row.get("country"), "date_text": row.get("date_text"), "description": row.get("description"),
                                  "language": row.get("language"), "linkedin_id": import_row.get("linkedin_id")}
                        updates = {k: v for k, v in fields.items() if v and (not existing[k] or is_master)}
                        for field in fields:
                            resolution = (resolutions or {}).get(f"{identity[0]}:{identity[1]}:{field}")
                            if resolution is not None:
                                updates[field] = resolution
                        decision = (source_choices or {}).get(choice_key)
                        if ledger and decision == "keep":
                            updates = {}
                        elif ledger and decision != "replace":
                            raise ValueError(f"Changed imported record requires keep/replace choice: {choice_key}")
                        if updates:
                            dst.execute("UPDATE jobs SET " + ",".join(f"{k}=?" for k in updates) + " WHERE id=?", (*updates.values(), job_id))
                    else:
                        cur = dst.execute("""INSERT INTO jobs(linkedin_id,url,title,company,location,country,date_text,description,language,first_seen,last_seen,source_fingerprint,
                            rejected,rejection_point,rejection_reason,filter_reason,processing_status,prompted,ai_summary,ai_job_type,ai_decision)
                            VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""", (
                            import_row.get("linkedin_id"), row.get("link") or row.get("url"), row.get("title"), row.get("company"), row.get("location"),
                            row.get("country"), row.get("date_text"), row.get("description"), row.get("language"), row.get("first_seen"), row.get("last_seen"), fingerprint(row),
                            row.get("rejected"), row.get("rejection_point"), row.get("rejection_reason"), row.get("filter_reason"), row.get("processing_status"), row.get("prompted"),
                            row.get("ai_summary"), row.get("ai_job_type"), row.get("ai_decision")))
                        job_id = cur.lastrowid
                    for kind, value, normalized in _identifiers(import_row):
                        owner = dst.execute("SELECT job_id FROM job_identifiers WHERE kind=? AND normalized=?", (kind, normalized)).fetchone()
                        if owner and owner[0] != job_id:
                            collision = {"kind":kind,"value":value,"normalized":normalized,"job_id":job_id,"existing_job_id":owner[0],"source":source_key,"source_row_id":row_id}
                            report.setdefault("identifier_collisions", []).append(collision)
                            dst.execute("INSERT INTO identifier_conflicts(job_id,existing_job_id,kind,value,normalized,source,source_row_id,created_at) VALUES(?,?,?,?,?,?,?,?)",
                                        (job_id,owner[0],kind,value,normalized,source_key,row_id,now))
                        elif owner:
                            dst.execute("UPDATE job_identifiers SET last_seen=COALESCE(?,last_seen), source=? WHERE kind=? AND normalized=?",
                                        (row.get("last_seen"),source_key,kind,normalized))
                        else:
                            dst.execute("INSERT INTO job_identifiers(job_id,kind,value,normalized,source,first_seen,last_seen) VALUES(?,?,?,?,?,?,?)",
                                        (job_id, kind, value, normalized, source_key, row.get("first_seen"), row.get("last_seen")))
                    # Preserve a single material version for equivalent ledger-backed observations.
                    # The source and assessment ledgers still retain each source identity/hash.
                    scope = imported_version_scopes(dst, (job_id,)).get(job_id, ()) if existing else ()
                    imported_version_id = None
                    if scope:
                        snapshot = json.loads(dst.execute("SELECT snapshot_json FROM job_versions WHERE id=?",
                                                          (scope[0],)).fetchone()[0])
                        key = _import_material_key(row, source=True)
                        if key is not None and key == _import_material_key(snapshot, source=True):
                            imported_version_id = scope[0]
                    if imported_version_id is None:
                        if existing:
                            invalidate_screening_projection(dst, job_id)
                        version_cursor = dst.execute(
                            "INSERT INTO job_versions(job_id,observed_at,description_hash,snapshot_json) VALUES(?,?,?,?)",
                            (job_id, row.get("last_seen") or now,
                             hashlib.sha256((row.get("description") or "").encode()).hexdigest(),
                             json.dumps(row, default=str)),
                        )
                        imported_version_id = int(version_cursor.lastrowid)
                    imported_screening_id = None
                    if Path(path).name.casefold() == "all_jobs.db" and any(row.get(k) is not None for k in ("rejected", "rejection_reason", "ai_decision", "processing_status")):
                        screening_data = {k: row.get(k) for k in ("rejected","rejection_point","rejection_reason","filter_reason","ai_summary","ai_job_type","ai_decision") if row.get(k) is not None}
                        # A newly imported historical KEEP must not undo a native exclusion
                        # for an equivalent material version.
                        if scope and imported_version_id == scope[0] and str(row.get("ai_decision") or "").upper() == "KEEP":
                            prior = screening._current_state(dst, screening._require_job(dst, job_id)).effective_attempt
                            if prior and prior.origin is ScreeningOrigin.NATIVE and prior.state in {
                                    ScreeningState.BASIC_REJECTED, ScreeningState.AI_REJECTED}:
                                screening_data["inapplicable_reason"] = "native_rejection_preserved"
                        screening_json = json.dumps(screening_data)
                        screening_status = row.get("processing_status") or "IMPORTED"
                        already_recorded = dst.execute("SELECT 1 FROM assessment_import_ledger WHERE source_db=? AND source_row_id=? AND source_hash=? AND assessment_type='screening'", (source_key,row_id,digest)).fetchone()
                        if not already_recorded:
                            imported_screening_id = dst.execute("INSERT INTO screening_runs(job_id,run_at,result_json,status,source_db,source_row_id,source_hash,provider,model,prompt_hash,input_version_id) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                                        (job_id,row.get("last_processed") or row.get("last_seen") or now,screening_json,screening_status,source_key,row_id,digest,row.get("ai_provider"),row.get("ai_model"),row.get("ai_prompt_hash"),imported_version_id))
                            imported_screening_id = imported_screening_id.lastrowid
                            dst.execute("INSERT INTO assessment_import_ledger VALUES(?,?,?,?,?)", (source_key,row_id,digest,"screening",now))
                    if Path(path).name.casefold() == "jobs.db" and any(row.get(k) is not None for k in ("match_score","match_level","match_reason","match_status")):
                        # The observed source-row version is known, but the historical
                        # assessment's original input version and provenance remain unknown.
                        matching_json = json.dumps({
                            **{k: row.get(k) for k in ("match_score","match_level","match_strengths","match_gaps","match_reason") if row.get(k) is not None},
                            "source_observation_version_id": imported_version_id,
                        })
                        matching_status = row.get("match_status") or "IMPORTED"
                        already_recorded = dst.execute("SELECT 1 FROM assessment_import_ledger WHERE source_db=? AND source_row_id=? AND source_hash=? AND assessment_type='matching'", (source_key,row_id,digest)).fetchone()
                        if not already_recorded:
                            dst.execute("INSERT INTO matching_runs(job_id,run_at,result_json,status,legacy_score,legacy_level,legacy_strengths,legacy_gaps,legacy_reason,source_db,source_row_id,source_hash,provider,model,prompt_hash) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                                        (job_id,row.get("matched_at") or row.get("last_seen") or now,matching_json,matching_status,row.get("match_score"),row.get("match_level"),row.get("match_strengths"),row.get("match_gaps"),row.get("match_reason"),source_key,row_id,digest,row.get("matching_provider"),row.get("matching_model"),row.get("matching_prompt_hash")))
                            dst.execute("INSERT INTO assessment_import_ledger VALUES(?,?,?,?,?)", (source_key,row_id,digest,"matching",now))
                    dst.execute("INSERT INTO migration_ledger(source_db,source_row_id,job_id,source_hash,imported_at,status) VALUES(?,?,?,?,?,'imported') ON CONFLICT(source_db,source_row_id) DO UPDATE SET source_hash=excluded.source_hash,imported_at=excluded.imported_at,status=excluded.status", (source_key,row_id,job_id,digest,now))
                    if existing and imported_screening_id is not None:
                        state = screening._current_state(dst, screening._require_job(dst, job_id))
                        if (state.effective_attempt and state.effective_attempt.attempt_id == imported_screening_id
                                and read_screening_snapshot(dst, job_id).version_id == imported_version_id):
                            columns = ("rejected", "rejection_point", "rejection_reason", "filter_reason",
                                       "processing_status", "prompted", "ai_summary", "ai_job_type", "ai_decision")
                            dst.execute("UPDATE jobs SET " + ",".join(f"{field}=?" for field in columns) + " WHERE id=?",
                                        (*[row.get(field) for field in columns], job_id))
                    processed += 1
                    if progress: progress(processed, total_rows, f"Imported row {row_id}")
            # Missing source rows are recorded as removed, but their canonical jobs/history remain.
            for path in paths:
                source_key = str(path.resolve())
                current = {r["id"] for r in _read_source(path)[0]}
                for ledger_row in dst.execute("SELECT source_row_id FROM migration_ledger WHERE source_db=?", (source_key,)).fetchall():
                    rid = ledger_row[0]
                    if rid not in current:
                        dst.execute("UPDATE migration_ledger SET status='source_removed' WHERE source_db=? AND source_row_id=?", (source_key,rid))
            if dst.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
                raise RuntimeError("Canonical database integrity check failed")
            fk_errors = dst.execute("PRAGMA foreign_key_check").fetchall()
            if fk_errors:
                raise RuntimeError(f"Foreign key validation failed: {fk_errors[:3]}")
        report["target"] = str(target)
        with connect(target) as db:
            report["imported"] = db.execute("SELECT COUNT(*) FROM migration_ledger").fetchone()[0]
            report["jobs"] = db.execute("SELECT COUNT(*) FROM jobs").fetchone()[0]
        return report
    except Exception:
        if not target_existed:
            for suffix in ("", "-wal", "-shm"):
                Path(str(target) + suffix).unlink(missing_ok=True)
        raise


def stage_import(paths: list[Path], active: Path, staging: Path, resolutions=None, source_choices=None, progress=None) -> dict:
    """Build a separate candidate DB from active state, then apply sources; never activates it."""
    if staging.exists():
        raise FileExistsError(staging)
    if active.exists():
        validate_application_database(active)
        backup_database(active, staging)
    else:
        initialize(staging)
    try:
        result = import_sources(paths, staging, resolutions, source_choices, progress)
        result["validation"] = validate_application_database(staging)
        result["comparison"] = {"active_jobs": len(list_jobs(active)), "staged_jobs": len(list_jobs(staging)),
                                 "source_rows": sum(s["count"] for s in result["sources"]),
                                 "integrity": result["validation"]["integrity"], "schema_version": result["validation"]["schema_version"]}
        return result
    except Exception:
        for suffix in ("", "-wal", "-shm"):
            Path(str(staging)+suffix).unlink(missing_ok=True)
        raise


def activate_staging(staging: Path, active: Path, backup_dir: Path) -> Path | None:
    """Validate candidate, preserve active, then replace active using same-volume rename."""
    validate_application_database(staging)
    active.parent.mkdir(parents=True, exist_ok=True)
    previous = None
    if active.exists():
        previous = _unique_backup_path(backup_dir / "active.sqlite3", "before-activation")
        backup_database(active, previous)
    # Stage beside active to ensure atomic replacement on the same volume.
    sibling = _unique_backup_path(active, "activation-staging")
    backup_database(staging, sibling)
    validate_application_database(sibling)
    _replace_database(sibling, active)
    return previous


def backup_database(source: Path, destination: Path) -> None:
    if not source.exists():
        raise FileNotFoundError(source)
    destination.parent.mkdir(parents=True, exist_ok=True)
    # Reserve the destination atomically; the source is strictly read-only.
    with destination.open("xb"):
        pass
    with closing(sqlite3.connect(source.resolve().as_uri() + "?mode=ro", uri=True)) as src, closing(sqlite3.connect(str(destination))) as dst:
        src.backup(dst)
        # A standalone backup should not depend on WAL sidecars or directory
        # write access merely to be opened for validation/restoration.
        if dst.execute("PRAGMA journal_mode=DELETE").fetchone()[0].lower() != "delete":
            raise RuntimeError("Could not make a standalone backup")
    with closing(sqlite3.connect(str(destination))) as check:
        if check.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
            raise RuntimeError("Backup integrity validation failed")


def _prepare_replacement(active: Path) -> None:
    """Checkpoint the database without discarding live WAL contents.

    The application task gate must own the operation; other processes must be
    closed. Refuse replacement if another connection prevents checkpointing.
    """
    if not active.exists():
        return
    with closing(sqlite3.connect(active.resolve().as_uri() + "?mode=rw", uri=True, timeout=1)) as db:
        if db.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()[0]:
            raise RuntimeError("Active database is busy; cannot replace safely")
        if db.execute("PRAGMA journal_mode=DELETE").fetchone()[0].lower() != "delete":
            raise RuntimeError("Could not close the active database journal safely")
    if any(Path(str(active) + suffix).exists() for suffix in ("-wal", "-shm")):
        raise RuntimeError("Active database still has journal sidecars; replacement refused")


def _replace_database(staged: Path, active: Path) -> None:
    """Atomic replacement with a bounded retry for a transient Windows lock."""
    for attempt in range(3):
        _prepare_replacement(staged)
        _prepare_replacement(active)
        try:
            staged.replace(active)
            return
        except PermissionError as exc:
            # Failure must leave the staging file intact; do not retry an
            # uncertain outcome or remove the active file to force replacement.
            if attempt == 2 or getattr(exc, "winerror", None) not in (5, 32, 33) or not staged.is_file():
                raise
            time.sleep(.1 * (attempt + 1))


def restore_database(backup: Path, active: Path) -> Path | None:
    """Validate restore, preserving current active DB in a timestamped sibling backup."""
    source_version = validate_application_database(backup, allowed_versions=(4, 5))["schema_version"]
    staged = _unique_backup_path(active, "restore-staging")
    backup_database(backup, staged)
    if source_version == 4:
        initialize(staged)
    validate_application_database(staged)
    active.parent.mkdir(parents=True, exist_ok=True)
    previous = None
    if active.exists():
        previous = _unique_backup_path(active, "pre-restore")
        backup_database(active, previous)
    # This operation is invoked with the application quiescent; stale WAL sidecars
    # must not be replayed against the newly restored database.
    _replace_database(staged, active)
    return previous
