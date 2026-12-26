"""Shared read-only processing populations; eligibility remains in workflows."""
from dataclasses import dataclass
from datetime import date, datetime
from enum import Enum
from pathlib import Path

from ..data import connect


class ScopeKind(str, Enum):
    ALL = "all"
    SELECTED = "selected"
    LAST_RUN = "last_run"
    SINCE = "since"


def discovery_date(value):
    """Use local calendar time, preserving legacy dates with no timezone."""
    if not value:
        return None
    try:
        stamp = datetime.fromisoformat(value.replace("Z", "+00:00"))
        return (stamp.astimezone() if stamp.tzinfo else stamp).date()
    except (ValueError, OverflowError, TypeError, AttributeError, OSError):
        return None


@dataclass(frozen=True)
class ProcessingScope:
    kind: ScopeKind = ScopeKind.ALL
    selected_ids: tuple[int, ...] = ()
    since: date | None = None


@dataclass(frozen=True)
class ResolvedScope:
    ids: tuple[int, ...]
    label: str


def resolve_scope(database: Path, scope: ProcessingScope) -> ResolvedScope:
    """Freeze a bulk canonical population, including partial-run observations."""
    if scope.kind is ScopeKind.SELECTED:
        return ResolvedScope(scope.selected_ids, f"Selected vacancies ({len(scope.selected_ids)})")
    with connect(database, require_existing=True) as db:
        db.execute("BEGIN")
        if scope.kind is ScopeKind.LAST_RUN:
            run = db.execute("""SELECT * FROM scrape_runs
                ORDER BY started_at DESC, rowid DESC LIMIT 1""").fetchone()
            if run is None:
                return ResolvedScope((), "Last scraping run: no recorded run (0 candidates)")
            ids = tuple(row[0] for row in db.execute("""SELECT DISTINCT o.job_id
                FROM job_observations o JOIN jobs j ON j.id=o.job_id
                WHERE o.scrape_run_id=? AND j.archived_at IS NULL ORDER BY o.job_id""", (run["id"],)))
            status = run["status"]
            if run["searches_failed"] or run["searches_completed"] < run["selected_searches"]:
                status += "; partial/incomplete searches"
            day = discovery_date(run["started_at"])
            return ResolvedScope(ids, f"Last scraping run: {day or 'unknown date'} ({status}; {len(ids)} active candidates)")
        rows = db.execute("SELECT id, first_seen FROM jobs WHERE archived_at IS NULL ORDER BY id")
        if scope.kind is ScopeKind.SINCE:
            if scope.since is None:
                raise ValueError("Select a first-discovery date")
            ids = tuple(row[0] for row in rows
                        if (day := discovery_date(row[1])) is not None and day >= scope.since)
            return ResolvedScope(ids, f"Scraped since {scope.since.isoformat()} ({len(ids)} candidates)")
        return ResolvedScope(tuple(row[0] for row in rows), "All unprocessed jobs")


def execution_scope_label(label: str, *, reassessment: bool) -> str:
    """Clarify that the all-job population is deliberately broadened in advanced mode."""
    return "All active vacancies (re-evaluation)" if reassessment and label == "All unprocessed jobs" else label
