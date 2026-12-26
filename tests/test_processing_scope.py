from datetime import date, datetime, time, timezone
import pytest

from jobtool.data import connect, initialize
from jobtool.services.processing_scope import ProcessingScope, ScopeKind, resolve_scope


@pytest.fixture
def database(tmp_path):
    path = tmp_path / "scope.sqlite3"
    initialize(path)
    boundary = datetime.combine(date(2026, 12, 25), time.min).astimezone(timezone.utc).isoformat()
    with connect(path) as db:
        db.executemany("INSERT INTO jobs(id,first_seen,archived_at) VALUES (?,?,?)", [
            (1, "2026-12-24", None), (2, boundary, None),
            (3, None, None), (4, "invalid", None), (5, "2026-12-26", "today"),
            (6, "2026-12-26", None)])
    return path


def test_all_selected_date_and_missing_run(database):
    assert resolve_scope(database, ProcessingScope()).ids == (1, 2, 3, 4, 6)
    assert resolve_scope(database, ProcessingScope(ScopeKind.SELECTED, (3,))).ids == (3,)
    assert resolve_scope(database, ProcessingScope(ScopeKind.SELECTED)).ids == ()
    assert resolve_scope(database, ProcessingScope(ScopeKind.SINCE, since=date(2026, 12, 25))).ids == (2, 6)
    missing = resolve_scope(database, ProcessingScope(ScopeKind.LAST_RUN))
    assert missing.ids == () and "no recorded run" in missing.label


@pytest.mark.parametrize("status,completed,observations", [
    ("succeeded", 1, True), ("succeeded", 0, True), ("failed", 0, True),
    ("cancelled", 0, True), ("running", 0, True), ("failed", 0, False),
])
def test_latest_run_is_exact_and_never_falls_back(database, status, completed, observations):
    with connect(database) as db:
        db.execute("INSERT INTO scrape_runs(id,started_at,completed_at,status) VALUES ('earlier','2026-12-24','2026-12-24','succeeded')")
        db.execute("INSERT INTO job_observations(job_id,scrape_run_id,observed_at,outcome) VALUES (1,'earlier','2026-12-24','new')")
        db.execute("INSERT INTO scrape_runs(id,started_at,completed_at,status,selected_searches,searches_started,searches_completed) VALUES (?,?,?,?,1,1,?)",
                   ("latest", "2026-12-25", None if status == "running" else "2026-12-25", status, completed))
        if observations:
            for job in (2, 2, 5, 6):
                db.execute("INSERT INTO job_observations(job_id,scrape_run_id,observed_at,outcome) VALUES (?,'latest','2026-12-25','unchanged')", (job,))
    scope = resolve_scope(database, ProcessingScope(ScopeKind.LAST_RUN))
    assert scope.ids == ((2, 6) if observations else ())
    assert status in scope.label and "2026-12-25" in scope.label
    assert ("partial/incomplete" in scope.label) is (completed == 0)
    assert f"{len(scope.ids)} active candidates" in scope.label
