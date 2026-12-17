import sqlite3

import pytest

from jobtool.data import initialize
from jobtool.services.contracts import ProgressEvent, TaskCancelled, TaskContext
from jobtool.services.jobs import (JobNotFoundError, JobQuery,
                                   SQLiteJobRepository)


def canonical_db(tmp_path):
    path = tmp_path / "canonical.sqlite3"
    initialize(path)
    return path


def test_progress_event_validation_and_callback():
    events = []
    context = TaskContext(progress_callback=events.append)
    event = context.report_progress("Import", 2, 5, "Reading source")
    assert event == ProgressEvent("Import", 2, 5, "Reading source")
    assert events == [event]
    assert TaskContext().report_progress("unknown total").total is None
    with pytest.raises(ValueError):
        ProgressEvent("", 0, 0)
    with pytest.raises(ValueError):
        ProgressEvent("stage", -1, 3)
    with pytest.raises(ValueError):
        ProgressEvent("stage", 4, 3)


def test_task_context_cancellation_is_cooperative():
    requested = [False]
    context = TaskContext(cancellation_check=lambda: requested[0])
    assert not context.cancellation_requested
    context.raise_if_cancelled()
    requested[0] = True
    assert context.cancellation_requested
    with pytest.raises(TaskCancelled):
        context.raise_if_cancelled()


def test_repository_create_get_update_and_missing_job(tmp_path):
    path = canonical_db(tmp_path)
    repository = SQLiteJobRepository(path)
    job = repository.create({
        "linkedin_id": "1001",
        "url": "https://www.linkedin.com/jobs/view/1001/",
        "title": "Research Analyst",
        "company": "Example Labs",
        "location": "Berlin",
        "processing_status": "SCRAPED",
    })
    assert job["id"] > 0
    assert repository.get(job["id"]) == job
    updated = repository.update(job["id"], {"processing_status": "SCREENED", "notes": "Review"})
    assert updated["processing_status"] == "SCREENED"
    assert updated["notes"] == "Review"
    assert repository.get(99999) is None
    with pytest.raises(JobNotFoundError):
        repository.update(99999, {"title": "Missing"})


def test_repository_list_filters_search_status_archive_and_page(tmp_path):
    path = canonical_db(tmp_path)
    repository = SQLiteJobRepository(path)
    one = repository.create({"title": "Data Scientist", "company": "North Lab", "location": "Berlin", "processing_status": "NEW"})
    repository.create({"title": "Policy Researcher", "company": "South Institute", "location": "Paris", "processing_status": "SCREENED"})
    repository.update(one["id"], {"archived_at": "2026-01-01T10:00:00"})

    assert [row["title"] for row in repository.list()] == ["Policy Researcher"]
    assert [row["title"] for row in repository.list(JobQuery(search_text="north"))] == []
    assert [row["title"] for row in repository.list(JobQuery(search_text="POLICY", processing_status="SCREENED"))] == ["Policy Researcher"]
    assert len(repository.list(JobQuery(include_archived=True))) == 2
    assert len(repository.list(JobQuery(include_archived=True, limit=1, offset=1))) == 1
    with pytest.raises(ValueError):
        JobQuery(limit=0)


def test_repository_rejects_unknown_fields_without_partial_write(tmp_path):
    path = canonical_db(tmp_path)
    repository = SQLiteJobRepository(path)
    with pytest.raises(ValueError, match="Unsupported"):
        repository.create({"title": "Partial", "not_a_column": "bad"})
    assert repository.list() == []


def test_repository_write_rolls_back_and_closes_connections(tmp_path):
    path = canonical_db(tmp_path)
    repository = SQLiteJobRepository(path)
    job = repository.create({"title": "Persistent"})
    with pytest.raises(sqlite3.IntegrityError):
        repository.update(job["id"], {"repost_of_job_id": 987654})
    assert repository.get(job["id"])["repost_of_job_id"] is None

    # On Windows, renaming an open SQLite file fails; successful rename also
    # verifies repository calls leave no persistent connection behind.
    moved = path.with_name("canonical-moved.sqlite3")
    path.rename(moved)
    with sqlite3.connect(moved) as db:
        assert db.execute("SELECT title FROM jobs").fetchone()[0] == "Persistent"


def test_repository_requires_an_existing_canonical_database(tmp_path):
    path = tmp_path / "does-not-exist.sqlite3"
    with pytest.raises(ValueError, match="does not exist"):
        SQLiteJobRepository(path)
    assert not path.exists()
