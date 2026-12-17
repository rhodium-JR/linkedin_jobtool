import sqlite3
from contextlib import closing

import pytest

from jobtool.data import (backup_database, import_sources, initialize,
                          inspect_sources, list_jobs, restore_database)


def legacy(path, rows):
    with closing(sqlite3.connect(path)) as db:
        db.execute("CREATE TABLE jobs (id INTEGER PRIMARY KEY, linkedin_id TEXT, link TEXT, title TEXT, company TEXT, location TEXT, description TEXT, first_seen TEXT, last_seen TEXT, match_score INTEGER)")
        db.executemany("INSERT INTO jobs(linkedin_id,link,title,company,location,description,first_seen,last_seen,match_score) VALUES(?,?,?,?,?,?,?,?,?)", rows)
        db.commit()


def test_initialize_and_list_jobs(tmp_path):
    target = tmp_path / "canonical.sqlite3"
    initialize(target)
    assert list_jobs(target) == []


def test_dry_run_does_not_change_sources_and_reports_conflict(tmp_path):
    a, b = tmp_path / "all_jobs.db", tmp_path / "jobs.db"
    row_a = ("42", "https://www.linkedin.com/jobs/view/42/", "Data Scientist", "Acme", "Berlin", "A long description", "2025-01-01", "2025-01-02", None)
    row_b = ("42", "https://www.linkedin.com/jobs/view/42/", "Data Scientist II", "Acme", "Berlin", "A long description", "2025-01-01", "2025-01-03", 80)
    legacy(a, [row_a]); legacy(b, [row_b])
    before_a, before_b = a.read_bytes(), b.read_bytes()
    report = inspect_sources([a, b])
    assert report["groups"]
    assert any(c["field"] == "title" for c in report["conflicts"])
    assert a.read_bytes() == before_a and b.read_bytes() == before_b


def test_conflicts_need_resolution_and_import_is_idempotent(tmp_path):
    a, b, target = tmp_path / "all_jobs.db", tmp_path / "jobs.db", tmp_path / "canonical.db"
    row_a = ("42", "https://www.linkedin.com/jobs/view/42/", "Scientist", "Acme", "Berlin", "desc", "2025", "2025", None)
    row_b = ("42", "https://www.linkedin.com/jobs/view/42/", "Scientist II", "Acme", "Berlin", "desc", "2025", "2026", 80)
    legacy(a,[row_a]); legacy(b,[row_b])
    report = inspect_sources([a,b])
    conflict = next(c for c in report["conflicts"] if c["field"] == "title")
    with pytest.raises(ValueError, match="Unresolved"):
        import_sources([a,b], target)
    resolution = {conflict["identity"] + ":title": "Scientist II"}
    import_sources([a,b], target, resolution)
    result = import_sources([a,b], target, resolution)
    assert result["jobs"] == 1 and result["imported"] == 2
    assert len(list_jobs(target)) == 1
    with sqlite3.connect(target) as db:
        assert db.execute("SELECT title FROM jobs").fetchone()[0] == "Scientist II"


def test_backup_restore_preserves_previous_active(tmp_path):
    active, backup = tmp_path / "active.db", tmp_path / "backup.db"
    initialize(active)
    with closing(sqlite3.connect(active)) as db:
        db.execute("INSERT INTO jobs(title) VALUES('before')")
        db.commit()
    backup_database(active, backup)
    with closing(sqlite3.connect(active)) as db:
        db.execute("INSERT INTO jobs(title) VALUES('after')")
        db.commit()
    prior = restore_database(backup, active)
    assert prior and prior.exists()
    with closing(sqlite3.connect(active)) as db:
        assert db.execute("SELECT title FROM jobs").fetchall() == [("before",)]


def test_import_rejects_bad_schema_without_target(tmp_path):
    bad = tmp_path / "bad.db"
    with sqlite3.connect(bad) as db:
        db.execute("CREATE TABLE other(value TEXT)")
    target = tmp_path / "target.db"
    with pytest.raises(ValueError):
        import_sources([bad], target)
    assert not target.exists()
