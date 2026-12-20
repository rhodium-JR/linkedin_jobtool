"""Additive application-domain schema (canonical version 5)."""
from __future__ import annotations

import uuid


# Keep the previous columns and constraints intact, including legacy timestamps.
ADDED_COLUMNS = {
    "applications": {
        "storage_key": "TEXT",
        "location_snapshot": "TEXT", "country_snapshot": "TEXT", "description_snapshot": "TEXT",
        "snapshot_job_id": "INTEGER", "snapshot_version_id": "INTEGER", "snapshot_at": "TEXT",
        "snapshot_origin": "TEXT NOT NULL DEFAULT 'legacy_unknown'",
        "preparation_match_json": "TEXT", "submission_match_json": "TEXT",
        "submission_documents_json": "TEXT", "submission_recorded_at": "TEXT",
        "submission_date_precision": "TEXT NOT NULL DEFAULT 'unknown'",
    },
    "application_documents": {
        "origin": "TEXT NOT NULL DEFAULT 'legacy_unknown'", "role": "TEXT", "file_format": "TEXT",
        "content_hash": "TEXT", "parent_id": "INTEGER REFERENCES application_documents(id)",
        "source_document_id": "INTEGER REFERENCES application_documents(id)",
        "generation_run_id": "TEXT REFERENCES application_generation_runs(id)",
        "stage_attempt_id": "INTEGER REFERENCES application_generation_stages(id)",
        "actual_created_at": "TEXT", "date_precision": "TEXT NOT NULL DEFAULT 'unknown'",
        "registered_at": "TEXT", "publication_status": "TEXT NOT NULL DEFAULT 'unverified'",
    },
    "application_events": {
        "actual_occurred_at": "TEXT", "recorded_at": "TEXT",
        "date_precision": "TEXT NOT NULL DEFAULT 'unknown'",
        "previous_status": "TEXT", "new_status": "TEXT",
        "generation_run_id": "TEXT REFERENCES application_generation_runs(id)", "metadata_json": "TEXT",
    },
}

NEW_TABLES = (
    """CREATE TABLE application_generation_runs (
        id TEXT PRIMARY KEY, application_id INTEGER NOT NULL REFERENCES applications(id),
        parent_run_id TEXT REFERENCES application_generation_runs(id),
        mode TEXT NOT NULL CHECK(mode IN ('full','quick','finalise','other')),
        status TEXT NOT NULL CHECK(status IN ('planned','running','succeeded','partial','failed','cancelled','interrupted')),
        created_at TEXT NOT NULL, started_at TEXT, completed_at TEXT,
        plan_json TEXT NOT NULL, context_json TEXT NOT NULL, summary_json TEXT,
        error_code TEXT, CHECK(parent_run_id IS NULL OR parent_run_id != id)
    )""",
    """CREATE TABLE application_generation_stages (
        id INTEGER PRIMARY KEY, run_id TEXT NOT NULL REFERENCES application_generation_runs(id),
        stage TEXT NOT NULL, attempt INTEGER NOT NULL CHECK(attempt > 0),
        status TEXT NOT NULL CHECK(status IN ('planned','running','succeeded','failed','cancelled','reused','interrupted','skipped')),
        created_at TEXT NOT NULL, started_at TEXT, completed_at TEXT,
        dependencies_json TEXT NOT NULL, input_hash TEXT, contract_version INTEGER,
        artifact_ref TEXT, output_hash TEXT, reused_attempt_id INTEGER REFERENCES application_generation_stages(id),
        accounting_json TEXT, error_code TEXT,
        UNIQUE(run_id,stage,attempt), CHECK(reused_attempt_id IS NULL OR reused_attempt_id != id)
    )""",
    """CREATE TABLE application_import_ledger (
        id INTEGER PRIMARY KEY, source_identity TEXT NOT NULL, item_identity TEXT NOT NULL,
        source_hash TEXT, application_id INTEGER NOT NULL REFERENCES applications(id),
        document_id INTEGER REFERENCES application_documents(id), registered_at TEXT NOT NULL,
        association_certainty TEXT NOT NULL CHECK(association_certainty IN ('confirmed','uncertain')),
        metadata_json TEXT NOT NULL, UNIQUE(source_identity,item_identity)
    )""",
)

NEW_REQUIRED_COLUMNS = {
    "application_generation_runs": {"id", "application_id", "parent_run_id", "mode", "status", "created_at", "started_at", "completed_at", "plan_json", "context_json", "summary_json", "error_code"},
    "application_generation_stages": {"id", "run_id", "stage", "attempt", "status", "created_at", "started_at", "completed_at", "dependencies_json", "input_hash", "contract_version", "artifact_ref", "output_hash", "reused_attempt_id", "accounting_json", "error_code"},
    "application_import_ledger": {"id", "source_identity", "item_identity", "source_hash", "application_id", "document_id", "registered_at", "association_certainty", "metadata_json"},
}


def migrate_application_schema(db):
    """Run within the caller's transaction; do not commit or touch files."""
    for sql in NEW_TABLES:
        db.execute(sql)
    for table, columns in ADDED_COLUMNS.items():
        for name, definition in columns.items():
            db.execute(f"ALTER TABLE {table} ADD COLUMN {name} {definition}")
    # Legacy rows get identities, not invented dates or vacancy associations.
    for (application_id,) in db.execute("SELECT id FROM applications").fetchall():
        db.execute("UPDATE applications SET storage_key=? WHERE id=?", (str(uuid.uuid4()), application_id))
    db.execute("CREATE UNIQUE INDEX idx_application_storage_key ON applications(storage_key)")
    # Preserve compatibility with existing direct synthetic SQL inserts.
    db.execute("""CREATE TRIGGER application_storage_key_insert AFTER INSERT ON applications
        WHEN NEW.storage_key IS NULL BEGIN
        UPDATE applications SET storage_key=lower(hex(randomblob(16))) WHERE id=NEW.id;
        END""")
    db.execute("""CREATE TRIGGER application_storage_key_immutable BEFORE UPDATE OF storage_key ON applications
        WHEN OLD.storage_key IS NOT NULL AND NEW.storage_key IS NOT OLD.storage_key BEGIN
        SELECT RAISE(ABORT, 'Application storage identity is immutable'); END""")
    db.execute("CREATE INDEX idx_applications_job ON applications(job_id)")
    db.execute("CREATE INDEX idx_application_events_history ON application_events(application_id,id)")
    db.execute("CREATE INDEX idx_application_generation_runs_app ON application_generation_runs(application_id,created_at)")

