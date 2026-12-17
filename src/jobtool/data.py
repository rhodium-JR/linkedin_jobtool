"""SQLite repository and non-destructive import of legacy job databases."""
from __future__ import annotations

import hashlib
import json
import re
import shutil
import sqlite3
from contextlib import contextmanager, closing
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlparse

APP_NAME = "LinkedInJobTool"
SCHEMA_VERSION = 1

SCHEMA = """
CREATE TABLE IF NOT EXISTS schema_version (version INTEGER NOT NULL);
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
CREATE TABLE IF NOT EXISTS job_versions (
 id INTEGER PRIMARY KEY, job_id INTEGER NOT NULL REFERENCES jobs(id) ON DELETE CASCADE,
 observed_at TEXT, description_hash TEXT, snapshot_json TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS screening_runs (
 id INTEGER PRIMARY KEY, job_id INTEGER NOT NULL REFERENCES jobs(id) ON DELETE CASCADE,
 run_at TEXT, prompt_hash TEXT, provider TEXT, model TEXT, input_version_id INTEGER,
 result_json TEXT, status TEXT, error TEXT
);
CREATE TABLE IF NOT EXISTS matching_runs (
 id INTEGER PRIMARY KEY, job_id INTEGER NOT NULL REFERENCES jobs(id) ON DELETE CASCADE,
 run_at TEXT, prompt_hash TEXT, provider TEXT, model TEXT, input_version_id INTEGER,
 result_json TEXT, status TEXT, error TEXT,
 legacy_score INTEGER, legacy_level TEXT, legacy_strengths TEXT,
 legacy_gaps TEXT, legacy_reason TEXT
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
 source_hash TEXT NOT NULL, imported_at TEXT NOT NULL,
 PRIMARY KEY(source_db, source_row_id)
);
"""


def default_data_dir() -> Path:
    import os
    return Path(os.environ.get("LOCALAPPDATA", Path.home() / "AppData/Local")) / APP_NAME


@contextmanager
def connect(path: Path):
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


def initialize(path: Path) -> None:
    with connect(path) as db:
        db.executescript(SCHEMA)
        if db.execute("SELECT 1 FROM schema_version LIMIT 1").fetchone() is None:
            db.execute("INSERT INTO schema_version VALUES (?)", (SCHEMA_VERSION,))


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


def inspect_sources(paths: list[Path]) -> dict:
    """Produce read-only counts, validation errors, dedupe groups and conflicts."""
    records: list[dict] = []
    report = {"sources": [], "invalid": [], "groups": [], "conflicts": [], "warnings": []}
    for path in paths:
        rows, errors = _read_source(path)
        report["invalid"].extend(errors)
        report["sources"].append({"path": str(path), "exists": path.exists(), "count": len(rows)})
        for row in rows:
            row["_source"] = str(path.resolve())
            if not row.get("title") and not row.get("linkedin_id") and not row.get("link"):
                report["invalid"].append({"source": path.name, "id": row.get("id"), "error": "missing title and stable identifiers"})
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


def import_sources(paths: list[Path], target: Path, resolutions: dict | None = None) -> dict:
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
    report = inspect_sources(paths)
    if report["invalid"]:
        raise ValueError(f"Invalid source records: {report['invalid'][:3]}")
    unresolved = [c for c in report["conflicts"] if not (resolutions or {}).get(c["identity"] + ":" + c["field"])]
    if unresolved:
        raise ValueError("Unresolved conflicts require explicit field resolutions")
    # Init then transact all imported rows. A failed import removes only this newly-created target.
    initialize(target)
    try:
        with connect(target) as dst:
            dst.execute("BEGIN IMMEDIATE")
            for path in paths:
                rows, errors = _read_source(path)
                if errors:
                    raise ValueError(str(errors))
                for row in rows:
                    row_id = row["id"]
                    source_key = str(path.resolve())
                    digest = _source_hash(row)
                    if dst.execute("SELECT 1 FROM migration_ledger WHERE source_db=? AND source_row_id=?", (source_key, row_id)).fetchone():
                        continue
                    identity = _identity(row)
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
                                  "language": row.get("language")}
                        updates = {k: v for k, v in fields.items() if v and (not existing[k] or is_master)}
                        for field in fields:
                            resolution = (resolutions or {}).get(f"{identity[0]}:{identity[1]}:{field}")
                            if resolution is not None:
                                updates[field] = resolution
                        if updates:
                            dst.execute("UPDATE jobs SET " + ",".join(f"{k}=?" for k in updates) + " WHERE id=?", (*updates.values(), job_id))
                    else:
                        cur = dst.execute("""INSERT INTO jobs(linkedin_id,url,title,company,location,country,date_text,description,language,first_seen,last_seen,source_fingerprint,
                            rejected,rejection_point,rejection_reason,filter_reason,processing_status,prompted,ai_summary,ai_job_type,ai_decision)
                            VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""", (
                            row.get("linkedin_id"), row.get("link") or row.get("url"), row.get("title"), row.get("company"), row.get("location"),
                            row.get("country"), row.get("date_text"), row.get("description"), row.get("language"), row.get("first_seen"), row.get("last_seen"), fingerprint(row),
                            row.get("rejected"), row.get("rejection_point"), row.get("rejection_reason"), row.get("filter_reason"), row.get("processing_status"), row.get("prompted"),
                            row.get("ai_summary"), row.get("ai_job_type"), row.get("ai_decision")))
                        job_id = cur.lastrowid
                    if identity:
                        dst.execute("INSERT OR IGNORE INTO job_identifiers(job_id,kind,value,normalized,source,first_seen,last_seen) VALUES(?,?,?,?,?,?,?)",
                                    (job_id, identity[0], identity[1], identity[1], source_key, row.get("first_seen"), row.get("last_seen")))
                    dst.execute("INSERT INTO job_versions(job_id,observed_at,description_hash,snapshot_json) VALUES(?,?,?,?)",
                                (job_id, row.get("last_seen") or now, hashlib.sha256((row.get("description") or "").encode()).hexdigest(), json.dumps(row, default=str)))
                    if any(row.get(k) is not None for k in ("rejected", "rejection_reason", "ai_decision", "processing_status")):
                        dst.execute("INSERT INTO screening_runs(job_id,run_at,result_json,status) VALUES(?,?,?,?)",
                                    (job_id,row.get("last_processed") or row.get("last_seen") or now,
                                     json.dumps({k: row.get(k) for k in ("rejected","rejection_point","rejection_reason","filter_reason","ai_summary","ai_job_type","ai_decision") if row.get(k) is not None}),
                                     row.get("processing_status") or "IMPORTED"))
                    if any(row.get(k) is not None for k in ("match_score","match_level","match_reason","match_status")):
                        dst.execute("INSERT INTO matching_runs(job_id,run_at,result_json,status,legacy_score,legacy_level,legacy_strengths,legacy_gaps,legacy_reason) VALUES(?,?,?,?,?,?,?,?,?)",
                                    (job_id,row.get("matched_at") or row.get("last_seen") or now,
                                     json.dumps({k: row.get(k) for k in ("match_score","match_level","match_strengths","match_gaps","match_reason") if row.get(k) is not None}),
                                     row.get("match_status") or "IMPORTED",row.get("match_score"),row.get("match_level"),row.get("match_strengths"),row.get("match_gaps"),row.get("match_reason")))
                    dst.execute("INSERT INTO migration_ledger VALUES(?,?,?,?,?)", (source_key,row_id,job_id,digest,now))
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


def backup_database(source: Path, destination: Path) -> None:
    if not source.exists():
        raise FileNotFoundError(source)
    destination.parent.mkdir(parents=True, exist_ok=True)
    if destination.exists():
        raise FileExistsError(destination)
    with closing(sqlite3.connect(str(source))) as src, closing(sqlite3.connect(str(destination))) as dst:
        src.backup(dst)
    with closing(sqlite3.connect(str(destination))) as check:
        if check.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
            destination.unlink(missing_ok=True)
            raise RuntimeError("Backup integrity validation failed")


def restore_database(backup: Path, active: Path) -> Path | None:
    """Validate restore, preserving current active DB in a timestamped sibling backup."""
    with closing(sqlite3.connect(str(backup))) as db:
        if db.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
            raise ValueError("Backup failed integrity check")
    staged = active.with_suffix(active.suffix + ".restore-staging")
    shutil.copy2(backup, staged)
    with closing(sqlite3.connect(str(staged))) as db:
        if db.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
            staged.unlink(missing_ok=True)
            raise ValueError("Staged restore failed integrity check")
    active.parent.mkdir(parents=True, exist_ok=True)
    previous = None
    if active.exists():
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        previous = active.with_name(f"{active.stem}.pre-restore-{stamp}{active.suffix}")
        backup_database(active, previous)
    # This operation is invoked with the application quiescent; stale WAL sidecars
    # must not be replayed against the newly restored database.
    for suffix in ("-wal", "-shm"):
        Path(str(active) + suffix).unlink(missing_ok=True)
    staged.replace(active)
    return previous
