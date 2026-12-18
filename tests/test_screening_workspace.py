from __future__ import annotations

from contextlib import contextmanager
import json

from jobtool.data import connect, initialize
from jobtool.services import screening
from jobtool.services.filter_config import FilterConfigService
from jobtool.services.jobs import SQLiteJobRepository
from jobtool.services.screening import DeterministicScreeningResult, ScreeningMetadata, ScreeningService, ScreeningStage, ScreeningState
from jobtool.services.screening_workspace import read_workspace


def seed(path, count):
    repository = SQLiteJobRepository(path)
    ids = []
    for i in range(count):
        fields = {"title": f"Synthetic {i}", "description": "Research", "company": "Example", "location": "Berlin"}
        job_id = repository.create(fields)["id"]
        with connect(path) as db:
            db.execute("INSERT INTO job_versions(job_id,snapshot_json) VALUES(?,?)", (job_id, json.dumps(fields)))
        ids.append(job_id)
    return ids


def test_batched_read_model_equivalence_and_constant_statements(tmp_path, monkeypatch):
    path = tmp_path / "canonical.sqlite3"
    initialize(path)
    service = ScreeningService(path)
    first, = seed(path, 1)
    service.record_deterministic_result(first, DeterministicScreeningResult(True))
    queries = []

    @contextmanager
    def traced(path):
        with connect(path) as db:
            db.set_trace_callback(queries.append)
            yield db

    monkeypatch.setattr(screening, "connect", traced)
    assert service.list_job_views()[0].state == service.get_current_state(first)
    queries.clear()
    service.list_job_views()
    baseline = len(queries)
    for job_id in seed(path, 30):
        service.record_deterministic_result(job_id, DeterministicScreeningResult(False, "Synthetic exclusion"))
    queries.clear()
    rows = service.list_job_views()
    assert len(rows) == 31 and len(queries) == baseline
    assert all(row.state == service.get_current_state(row.job_id) for row in rows)


def test_workspace_counts_are_current_history_based_and_exclude_archive(tmp_path, monkeypatch):
    database = tmp_path / "canonical.sqlite3"
    initialize(database)
    (tmp_path / "filters").mkdir()
    (tmp_path / "filters/Basic_filters.py").write_text("def get_filters(): return [], [], [], []", encoding="utf-8")
    monkeypatch.setenv("OPENAI_API_KEY", "")
    passed, rejected, archived, failed, stale_projection = seed(database, 5)
    service = ScreeningService(database)
    metadata = ScreeningMetadata(prompt_hash=FilterConfigService(tmp_path).load().fingerprint)
    for job_id in (passed, archived, failed):
        service.record_deterministic_result(job_id, DeterministicScreeningResult(True), metadata=metadata)
    service.record_deterministic_result(rejected, DeterministicScreeningResult(False, "Synthetic"), metadata=metadata)
    service.record_failed_attempt(failed, ScreeningStage.AI, "Synthetic", "Failed attempt")
    with connect(database) as db:
        db.execute("UPDATE jobs SET archived_at='today' WHERE id=?", (archived,))
        db.execute("UPDATE jobs SET processing_status='AI_ACCEPTED',ai_decision='KEEP' WHERE id=?", (stale_projection,))
    data = read_workspace(database, tmp_path)
    o = data.overview
    assert o.active == 4 and o.awaiting_basic == 1 and o.awaiting_ai == 2
    assert o.basic_rejected == o.unsuccessful == 1
    assert o.ai_accepted == o.ai_rejected == o.matching_eligible == 0
    assert data.readiness.rules is not None and data.readiness.ai_config is None
    assert next(row for row in data.rows if row.job_id == stale_projection).job.state.state is ScreeningState.UNPROCESSED
