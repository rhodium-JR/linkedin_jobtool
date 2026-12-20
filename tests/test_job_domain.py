from __future__ import annotations

import json
import sqlite3
from contextlib import closing

import pytest

from jobtool.data import backup_database, fingerprint, initialize, restore_database, validate_application_database
from jobtool.services.job_domain import (
    JobDomainService,
    ObservationOutcome,
    ScrapeRunStatus,
    SQLiteJobDomainService,
)
from jobtool.services.scraping import (
    BrowserCleanupOutcome,
    ExtractedJob,
    JobIdentityKind,
    ScrapingSummary,
    SearchDefinition,
)


SEARCH = SearchDefinition("Data", "Germany", "https://www.linkedin.com/jobs/search/?keywords=data")


def make_job(*, linkedin_id=None, url=None, title="Data Engineer", company="Example", location="Berlin",
             country="Germany", date_text="1 day ago", description="Build data systems",
             company_url=None, insights=(), search_name="Data", search_url=SEARCH.url):
    return ExtractedJob(
        linkedin_id=linkedin_id, url=url, title=title, company=company,
        location=location, date_text=date_text, company_url=company_url,
        insights=insights, description=description,
        search_name=search_name, search_country=country, search_url=search_url,
    )


def service_for(tmp_path):
    path = tmp_path / "canonical.sqlite3"
    initialize(path)
    return SQLiteJobDomainService(path), path


def run(service, searches=(SEARCH,)):
    return service.start_scrape_run(searches)


def finish(service, run_id, *, status=ScrapeRunStatus.SUCCEEDED, discovered=0, new=0,
           updated=0, unchanged=0, repeated=0, selected=1, started=1, completed=1,
           failed=0, extraction_failures=0, warnings=0, cancelled=False,
           cancellation_completed=False, cleanup=BrowserCleanupOutcome.SUCCEEDED,
           error_type=None, error_message=None):
    summary = ScrapingSummary(
        searches_selected=selected, searches_started=started,
        searches_completed=completed, searches_failed=failed,
        jobs_discovered=discovered, new_jobs=new, updated_jobs=updated,
        unchanged_jobs=unchanged, repeated_observations=repeated,
        extraction_failures=extraction_failures, warnings=warnings,
        cancellation_requested=cancelled, cancellation_completed=cancellation_completed,
        browser_cleanup=cleanup,
    )
    return service.finish_scrape_run(run_id, status, summary,
                                     error_type=error_type, error_message=error_message)


def record_new(service, *, linkedin_id, url=None, **fields):
    run_id = run(service)
    result = service.record_observation(run_id, make_job(linkedin_id=linkedin_id, url=url, **fields))
    assert result.outcome is ObservationOutcome.NEW
    finish(service, run_id, discovered=1, new=1)
    return result


def test_v3_migration_preserves_existing_rows_relationships_and_is_idempotent(tmp_path):
    path = tmp_path / "v3.sqlite3"
    # Construct the old schema rather than labelling a v5 database as v3.
    from jobtool.data import V4_SCHEMA
    with closing(sqlite3.connect(path)) as db:
        db.executescript(V4_SCHEMA)
        db.execute("INSERT INTO schema_version VALUES(4)")
        db.execute("INSERT INTO app_meta VALUES('application_id','linkedin-job-tool')")
        db.commit()
    with closing(sqlite3.connect(path)) as db:
        db.execute("PRAGMA foreign_keys=ON")
        job1 = db.execute("INSERT INTO jobs(linkedin_id,title) VALUES('11','One')").lastrowid
        job2 = db.execute("INSERT INTO jobs(linkedin_id,title) VALUES('22','Two')").lastrowid
        db.execute("INSERT INTO job_identifiers(job_id,kind,value,normalized) VALUES(?,?,?,?)",
                   (job1, "linkedin_id", "11", "11"))
        db.execute("INSERT INTO job_versions(job_id,observed_at,description_hash,snapshot_json) VALUES(?,?,?,?)",
                   (job1, "2026-01-01T00:00:00Z", "hash", '{"title":"One"}'))
        db.execute("INSERT INTO screening_runs(job_id,status,result_json) VALUES(?,?,?)",
                   (job1, "ok", '{"decision":"yes"}'))
        db.execute("INSERT INTO matching_runs(job_id,status,result_json) VALUES(?,?,?)",
                   (job1, "ok", '{"score":8}'))
        app_id = db.execute("INSERT INTO applications(job_id,status,created_at,updated_at) VALUES(?,?,?,?)",
                            (job1, "Applied", "t0", "t1")).lastrowid
        doc_id = db.execute("INSERT INTO application_documents(application_id,document_type,file_path,version,generated_at) VALUES(?,?,?,?,?)",
                            (app_id, "CV", "fixture.pdf", 1, "t2")).lastrowid
        db.execute("INSERT INTO application_events(application_id,document_id,event_type,occurred_at) VALUES(?,?,?,?)",
                   (app_id, doc_id, "generated", "t2"))
        db.execute("INSERT INTO identifier_conflicts(job_id,existing_job_id,kind,value,normalized,created_at) VALUES(?,?,?,?,?,?)",
                   (job1, job2, "url", "old", "old", "t3"))
        db.commit()

    # Recreate the v3-only shape in this temporary fixture, including its non-null conflict anchors.
    with closing(sqlite3.connect(path)) as db:
        db.execute("PRAGMA foreign_keys=OFF")
        db.execute("DROP TABLE job_observations")
        db.execute("DROP TABLE scrape_runs")
        db.execute("DROP TABLE identifier_conflicts")
        db.execute("""CREATE TABLE identifier_conflicts (
            id INTEGER PRIMARY KEY, job_id INTEGER NOT NULL REFERENCES jobs(id),
            existing_job_id INTEGER NOT NULL REFERENCES jobs(id), kind TEXT NOT NULL,
            value TEXT NOT NULL, normalized TEXT NOT NULL, source TEXT, source_row_id INTEGER,
            created_at TEXT NOT NULL, resolution TEXT)""")
        db.execute("INSERT INTO identifier_conflicts(job_id,existing_job_id,kind,value,normalized,created_at) VALUES(?,?,?,?,?,?)",
                   (job1, job2, "url", "old", "old", "t3"))
        db.execute("UPDATE schema_version SET version=3")
        db.commit()

    from jobtool.data import initialize as migrate
    migrate(path)
    first_validation = validate_application_database(path)
    migrate(path)
    assert validate_application_database(path) == first_validation
    assert first_validation["schema_version"] == 5
    with closing(sqlite3.connect(path)) as db:
        assert db.execute("SELECT title FROM jobs WHERE id=?", (job1,)).fetchone()[0] == "One"
        assert db.execute("SELECT COUNT(*) FROM job_versions WHERE job_id=?", (job1,)).fetchone()[0] == 1
        assert db.execute("SELECT COUNT(*) FROM screening_runs WHERE job_id=?", (job1,)).fetchone()[0] == 1
        assert db.execute("SELECT COUNT(*) FROM matching_runs WHERE job_id=?", (job1,)).fetchone()[0] == 1
        assert db.execute("SELECT status FROM applications WHERE id=?", (app_id,)).fetchone()[0] == "Applied"
        assert db.execute("SELECT COUNT(*) FROM application_documents WHERE id=?", (doc_id,)).fetchone()[0] == 1
        assert db.execute("SELECT COUNT(*) FROM application_events WHERE application_id=?", (app_id,)).fetchone()[0] == 1
        assert db.execute("SELECT COUNT(*) FROM identifier_conflicts").fetchone()[0] == 1
        assert db.execute("PRAGMA foreign_key_check").fetchall() == []
    backup = tmp_path / "canonical-backup.sqlite3"
    backup_database(path, backup)
    restore_database(backup, path)
    assert validate_application_database(path)["schema_version"] == 5


def test_runs_record_running_failed_and_cancelled_lifecycle(tmp_path):
    service, _ = service_for(tmp_path)
    assert isinstance(service, JobDomainService)
    running_id = run(service, (SEARCH, SEARCH))
    running = service.get_scrape_run(running_id)
    assert running["status"] == "running"
    assert running["completed_at"] is None
    assert running["selected_searches"] == 2
    assert len(json.loads(running["search_summary_json"])) == 2
    finish(service, running_id, selected=2, started=1, completed=1, cleanup=BrowserCleanupOutcome.FAILED)

    failed_id = run(service)
    failed = finish(service, failed_id, status=ScrapeRunStatus.FAILED, started=0, completed=0,
                    error_type="BrowserError", error_message="Chrome did not start",
                    cleanup=BrowserCleanupOutcome.FAILED)
    assert failed["status"] == "failed" and failed["error_type"] == "BrowserError"
    assert failed["completed_at"] is not None

    cancelled_id = run(service)
    cancelled = finish(service, cancelled_id, status=ScrapeRunStatus.CANCELLED, started=0,
                       completed=0, cancelled=True, cleanup=BrowserCleanupOutcome.SUCCEEDED)
    assert cancelled["status"] == "cancelled" and cancelled["cancellation_requested"] == 1
    assert cancelled["cancellation_completed"] == 0


def test_run_and_observation_history_redact_url_credentials_and_session_tokens(tmp_path):
    service, _ = service_for(tmp_path)
    search = SearchDefinition("Data", "Germany", "https://user:pass@www.linkedin.com/jobs/search/?keywords=data&session_token=fake-session")
    run_id = run(service, (search,))
    stored_run = service.get_scrape_run(run_id)
    assert "user" not in stored_run["search_summary_json"]
    assert "pass" not in stored_run["search_summary_json"]
    assert "fake-session" not in stored_run["search_summary_json"]

    result = service.record_observation(run_id, make_job(
        linkedin_id="42", url="https://user:pass@www.linkedin.com/jobs/view/42/?auth_token=fake-auth",
        company_url="https://user:pass@linkedin.com/company/example/?cookie=fake-cookie",
        search_url="https://user:pass@www.linkedin.com/jobs/search/?session=fake-session"))
    assert result.persisted
    stored_observation = service.get_observations(run_id=run_id)[0]
    assert "user" not in stored_observation["source_url"]
    assert "fake-auth" not in stored_observation["source_url"]
    assert "fake-session" not in stored_observation["search_url"]
    metadata = json.loads(stored_observation["metadata_json"])
    assert "user" not in metadata["company_url"]
    assert "fake-cookie" not in metadata["company_url"]
    finish(service, run_id, discovered=1, new=1)


def test_identity_id_url_aliases_and_missing_identifier_cases(tmp_path):
    service, path = service_for(tmp_path)
    first = record_new(service, linkedin_id="101", url=None)
    alias_run = run(service)
    alias_result = service.record_observation(
        alias_run, make_job(linkedin_id="101", url="https://de.linkedin.com/jobs/view/101/?trk=public_jobs")
    )
    assert alias_result.decision.kind is JobIdentityKind.EXACT_LINKEDIN_ID
    assert alias_result.outcome is ObservationOutcome.CHANGED
    finish(service, alias_run, discovered=1, updated=1)
    with closing(sqlite3.connect(path)) as db:
        assert db.execute("SELECT COUNT(*) FROM job_identifiers WHERE job_id=? AND kind='url'", (first.job_id,)).fetchone()[0] == 1
        assert db.execute("SELECT COUNT(*) FROM job_identifiers WHERE job_id=? AND kind='url_job_id'", (first.job_id,)).fetchone()[0] == 1

    by_url_run = run(service)
    by_url = service.record_observation(by_url_run, make_job(linkedin_id=None, url="https://www.linkedin.com/jobs/view/101/"))
    assert by_url.decision.kind is JobIdentityKind.EXACT_LINKEDIN_ID
    finish(service, by_url_run, discovered=1, unchanged=1)

    no_url_run = run(service)
    no_url = service.record_observation(no_url_run, make_job(linkedin_id="303", url=None))
    assert no_url.outcome is ObservationOutcome.NEW
    finish(service, no_url_run, discovered=1, new=1)

    no_ids_run = run(service)
    no_ids = service.record_observation(no_ids_run, make_job(linkedin_id=None, url=None, title=None, description=None))
    assert no_ids.decision.kind is JobIdentityKind.INSUFFICIENT_INFORMATION
    assert not no_ids.persisted
    finish(service, no_ids_run, discovered=1)


def test_exact_url_identity_and_ambiguous_fingerprint_never_auto_merge(tmp_path):
    service, path = service_for(tmp_path)
    first_run = run(service)
    first = service.record_observation(first_run, make_job(url="https://www.linkedin.com/jobs/view/without-id/", linkedin_id=None))
    assert first.outcome is ObservationOutcome.NEW
    finish(service, first_run, discovered=1, new=1)
    second_run = run(service)
    exact_url = service.record_observation(second_run, make_job(url="https://linkedin.com/jobs/view/without-id", linkedin_id=None))
    assert exact_url.decision.kind is JobIdentityKind.EXACT_CANONICAL_URL
    finish(service, second_run, discovered=1, unchanged=1)

    candidate_fingerprint = fingerprint({"company": "Same Co", "title": "Same title",
                                         "location": "Berlin", "description": "Same description"})
    with closing(sqlite3.connect(path)) as db:
        for job_id in (101, 102):
            db.execute("INSERT INTO jobs(id,title,company,location,description,source_fingerprint) VALUES(?,?,?,?,?,?)",
                       (job_id, "Same title", "Same Co", "Berlin", "Same description",
                        candidate_fingerprint))
        db.commit()
    ambiguous_run = run(service)
    ambiguous = service.record_observation(ambiguous_run, make_job(url=None, linkedin_id=None,
        title="Same title", company="Same Co", location="Berlin", description="Same description"))
    assert ambiguous.decision.kind is JobIdentityKind.AMBIGUOUS
    assert ambiguous.decision.candidate_job_ids == (101, 102)
    assert not ambiguous.persisted
    finish(service, ambiguous_run, discovered=1)


def test_conflicting_identifiers_are_preserved_without_merging(tmp_path):
    service, path = service_for(tmp_path)
    first = record_new(service, linkedin_id="501", url="https://www.linkedin.com/jobs/view/501/")
    second = record_new(service, linkedin_id="502", url="https://www.linkedin.com/jobs/view/502/")
    conflict_run = run(service)
    conflict = service.record_observation(conflict_run, make_job(
        linkedin_id="501", url="https://www.linkedin.com/jobs/view/502/"))
    assert conflict.decision.kind is JobIdentityKind.CONFLICTING_IDENTIFIERS
    assert not conflict.persisted
    finish(service, conflict_run, discovered=1)
    with closing(sqlite3.connect(path)) as db:
        assert db.execute("SELECT COUNT(*) FROM jobs").fetchone()[0] == 2
        rows = db.execute("SELECT kind,normalized,job_id,existing_job_id FROM identifier_conflicts ORDER BY kind").fetchall()
        assert {row[0:2] for row in rows} >= {("linkedin_id", "501"), ("url_job_id", "502")}
        assert any(row[2] == first.job_id and row[3] == second.job_id for row in rows)

    no_owner_run = run(service)
    unresolved = service.record_observation(no_owner_run, make_job(
        linkedin_id="601", url="https://www.linkedin.com/jobs/view/602/"))
    assert unresolved.decision.kind is JobIdentityKind.CONFLICTING_IDENTIFIERS
    finish(service, no_owner_run, discovered=1)
    with closing(sqlite3.connect(path)) as db:
        assert db.execute("SELECT COUNT(*) FROM identifier_conflicts WHERE job_id IS NULL AND existing_job_id IS NULL").fetchone()[0] >= 2


def test_identifier_alias_ownership_collision_is_not_hidden_by_type_precedence(tmp_path):
    service, path = service_for(tmp_path)
    with closing(sqlite3.connect(path)) as db:
        db.execute("INSERT INTO jobs(id,title) VALUES(31,'First')")
        db.execute("INSERT INTO jobs(id,title) VALUES(32,'Second')")
        db.execute("INSERT INTO job_identifiers(job_id,kind,value,normalized) VALUES(31,'linkedin_id','777','777')")
        db.execute("INSERT INTO job_identifiers(job_id,kind,value,normalized) VALUES(32,'url_job_id','777','777')")
        db.commit()
    run_id = run(service)
    conflict = service.record_observation(run_id, make_job(linkedin_id="777", url=None))
    assert conflict.decision.kind is JobIdentityKind.CONFLICTING_IDENTIFIERS
    assert not conflict.persisted
    finish(service, run_id, discovered=1)
    with closing(sqlite3.connect(path)) as db:
        assert db.execute("SELECT COUNT(*) FROM jobs").fetchone()[0] == 2
        assert db.execute("SELECT COUNT(*) FROM identifier_conflicts WHERE job_id IS NOT NULL AND existing_job_id IS NOT NULL").fetchone()[0] == 1


def test_reposts_with_new_ids_are_distinct_and_same_run_repeats_are_counted(tmp_path):
    service, path = service_for(tmp_path)
    first = record_new(service, linkedin_id="701", url="https://www.linkedin.com/jobs/view/701/")
    repost_run = run(service)
    repost = service.record_observation(repost_run, make_job(
        linkedin_id="702", url="https://www.linkedin.com/jobs/view/702/"))
    repeated = service.record_observation(repost_run, make_job(
        linkedin_id="702", url="https://www.linkedin.com/jobs/view/702/"))
    assert repost.job_id != first.job_id
    assert repeated.outcome is ObservationOutcome.REPEATED
    finished = finish(service, repost_run, discovered=2, new=1, repeated=1)
    assert finished["new_jobs"] == 1 and finished["repeated_observations"] == 1
    with closing(sqlite3.connect(path)) as db:
        assert db.execute("SELECT COUNT(*) FROM jobs").fetchone()[0] == 2
        assert db.execute("SELECT COUNT(*) FROM job_versions WHERE job_id=?", (repost.job_id,)).fetchone()[0] == 1
        observations = db.execute("SELECT outcome,search_name,search_country,search_url FROM job_observations WHERE job_id=? ORDER BY id",
                                  (repost.job_id,)).fetchall()
        assert [row[0] for row in observations] == ["new", "repeated"]
        assert observations[0][1:] == ("Data", "Germany", SEARCH.url)


def test_material_version_policy_normalizes_text_and_preserves_source_snapshots(tmp_path):
    service, path = service_for(tmp_path)
    first = record_new(service, linkedin_id="801", url="https://www.linkedin.com/jobs/view/801/",
                       description="Build  Data\n systems", company_url="https://www.linkedin.com/company/example/",
                       insights=("Hybrid", "Full-time"))
    whitespace_run = run(service)
    same = service.record_observation(whitespace_run, make_job(
        linkedin_id="801", url="https://www.linkedin.com/jobs/view/801/?trk=feed",
        description=" build data systems ", company_url="https://www.linkedin.com/company/example/",
        insights=("Hybrid", "Full-time")))
    assert same.outcome is ObservationOutcome.UNCHANGED
    finish(service, whitespace_run, discovered=1, unchanged=1)

    changed_run = run(service)
    changed = service.record_observation(changed_run, make_job(
        linkedin_id="801", url="https://www.linkedin.com/jobs/view/801/", title="Senior Data Engineer",
        company="Example GmbH", location="Munich", date_text="today", description="Design a platform",
        company_url="https://www.linkedin.com/company/example-new/", insights=("On-site",)))
    assert changed.outcome is ObservationOutcome.CHANGED
    finish(service, changed_run, discovered=1, updated=1)
    history = service.get_job_history(first.job_id)
    assert len(history["versions"]) == 2
    original = json.loads(history["versions"][0]["snapshot_json"])
    current = json.loads(history["versions"][1]["snapshot_json"])
    assert original["description"] == "Build  Data\n systems"
    assert original["company_url"] == "https://www.linkedin.com/company/example/"
    assert original["insights"] == ["Hybrid", "Full-time"]
    assert current["title"] == "Senior Data Engineer"
    assert current["company_url"].endswith("example-new/")
    assert current["insights"] == ["On-site"]
    assert history["observations"][-1]["outcome"] == "changed"
    assert history["observations"][-1]["search_country"] == "Germany"

    metadata_missing_run = run(service)
    metadata_missing = service.record_observation(metadata_missing_run, make_job(
        linkedin_id="801", url="https://www.linkedin.com/jobs/view/801/", title="Data Architect"))
    assert metadata_missing.outcome is ObservationOutcome.CHANGED
    finish(service, metadata_missing_run, discovered=1, updated=1)
    latest = json.loads(service.get_job_history(first.job_id)["versions"][-1]["snapshot_json"])
    assert latest["company_url"] == "https://www.linkedin.com/company/example-new/"
    assert latest["insights"] == ["On-site"]


@pytest.mark.parametrize(("field", "value"), [
    ("description", "A materially different description"),
    ("title", "Principal Data Engineer"),
    ("company", "Different Company"),
    ("location", "Hamburg"),
    ("country", "Netherlands"),
    ("date_text", "today"),
])
def test_each_material_vacancy_field_creates_a_version(tmp_path, field, value):
    service, _ = service_for(tmp_path)
    first = record_new(service, linkedin_id="850", url="https://www.linkedin.com/jobs/view/850/")
    changes = {field: value}
    if field == "country":
        changes["country"] = value
    updated_run = run(service)
    result = service.record_observation(updated_run, make_job(
        linkedin_id="850", url="https://www.linkedin.com/jobs/view/850/", **changes))
    assert result.outcome is ObservationOutcome.CHANGED
    finish(service, updated_run, discovered=1, updated=1)
    assert len(service.get_job_history(first.job_id)["versions"]) == 2


@pytest.mark.parametrize("failure_point", ["identifier", "version", "observation"])
def test_observation_transaction_rolls_back_all_related_writes(tmp_path, monkeypatch, failure_point):
    service, path = service_for(tmp_path)
    run_id = run(service)

    method = {"identifier": "_register_identifiers", "version": "_insert_version",
              "observation": "_insert_observation"}[failure_point]

    original = getattr(service, method)

    def fail_after_write(*args, **kwargs):
        original(*args, **kwargs)
        raise RuntimeError(f"forced {failure_point} failure")

    monkeypatch.setattr(service, method, fail_after_write)
    with pytest.raises(RuntimeError, match="forced"):
        service.record_observation(run_id, make_job(
            linkedin_id="901", url="https://www.linkedin.com/jobs/view/901/"))
    with closing(sqlite3.connect(path)) as db:
        for table in ("jobs", "job_identifiers", "job_versions", "job_observations"):
            assert db.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0] == 0
        assert db.execute("SELECT jobs_discovered FROM scrape_runs WHERE id=?", (run_id,)).fetchone()[0] == 0
        assert db.execute("PRAGMA foreign_key_check").fetchall() == []


def test_job_updates_preserve_application_history_and_missing_database_is_not_created(tmp_path):
    path = tmp_path / "canonical.sqlite3"
    initialize(path)
    service = SQLiteJobDomainService(path)
    first = record_new(service, linkedin_id="1001", url="https://www.linkedin.com/jobs/view/1001/")
    with closing(sqlite3.connect(path)) as db:
        app_id = db.execute("INSERT INTO applications(job_id,status,created_at,updated_at) VALUES(?,?,?,?)",
                            (first.job_id, "Applied", "start", "start")).lastrowid
        db.execute("INSERT INTO application_documents(application_id,document_type,file_path,version,generated_at) VALUES(?,?,?,?,?)",
                   (app_id, "CV", "candidate-output.pdf", 1, "now"))
        db.execute("INSERT INTO application_events(application_id,event_type,occurred_at) VALUES(?,?,?)",
                   (app_id, "submitted", "now"))
        db.commit()
    update_run = run(service)
    service.record_observation(update_run, make_job(linkedin_id="1001", url="https://www.linkedin.com/jobs/view/1001/",
                                                    title="Changed title"))
    finish(service, update_run, discovered=1, updated=1)
    with closing(sqlite3.connect(path)) as db:
        assert db.execute("SELECT status,job_id FROM applications WHERE id=?", (app_id,)).fetchone() == ("Applied", first.job_id)
        assert db.execute("SELECT COUNT(*) FROM application_documents WHERE application_id=?", (app_id,)).fetchone()[0] == 1
        assert db.execute("SELECT COUNT(*) FROM application_events WHERE application_id=?", (app_id,)).fetchone()[0] == 1

    missing = tmp_path / "does-not-exist.sqlite3"
    with pytest.raises(ValueError):
        SQLiteJobDomainService(missing)
    assert not missing.exists()
