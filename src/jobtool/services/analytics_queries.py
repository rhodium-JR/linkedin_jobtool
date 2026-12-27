"""Read-only canonical projections and calendar/statistical helpers."""
from __future__ import annotations

from collections import Counter, defaultdict
from contextlib import contextmanager, closing
from datetime import date, datetime, timedelta, timezone
from functools import cached_property
import json
from pathlib import Path
import sqlite3
import statistics

from ..data import SCHEMA_VERSION
from .analytics_contracts import (Bucket, Category, Descriptive, Distribution, Metric,
                                  Period, Rate, RecordScope, TimeSeries)
from .matching import MatchingService, match_level_for_score
from .screening import AIScreeningResult, ScreeningService


@contextmanager
def read_snapshot(path: Path):
    # Unlike the writable connection helper, do not set journal mode or create a file.
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=15)) as db:
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA query_only=ON")
        db.execute("PRAGMA busy_timeout=15000")
        db.execute("BEGIN")
        versions = db.execute("SELECT version FROM schema_version").fetchall()
        if len(versions) != 1 or versions[0][0] != SCHEMA_VERSION:
            raise ValueError("Analytics requires the current canonical schema")
        yield db


def calendar_date(value, precision=None):
    """UTC for aware timestamps, original calendar date for date-only/legacy wall dates."""
    if not value or precision == "unknown" or not isinstance(value, str):
        return None
    try:
        if len(value) == 10:
            return date.fromisoformat(value) if precision != "timestamp" else None
        if precision == "date":
            return None
        stamp = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if precision == "timestamp" and stamp.tzinfo is None:
            return None
        return (stamp.astimezone(timezone.utc) if stamp.tzinfo else stamp).date()
    except (ValueError, OverflowError):
        return None


def period_bounds(day, period):
    year, month = day.year, day.month
    if period is Period.DAY:
        return day, day
    if period is Period.WEEK:
        start = day - timedelta(days=day.weekday())
        return start, min(date.max, start + timedelta(days=min(6, (date.max-start).days)))
    month = 1 if period is Period.YEAR else ((month-1)//3)*3+1 if period is Period.QUARTER else month
    start = date(year, month, 1)
    advance = {Period.MONTH: 1, Period.QUARTER: 3, Period.YEAR: 12}[period]
    y, m = divmod(year * 12 + month - 1 + advance, 12)
    return start, date.max if y > 9999 else date(y, m+1, 1)-timedelta(days=1)


def series(identity, days, query):
    counts = Counter()
    unknown = 0
    for day in days:
        if day is None:
            unknown += 1
        elif query.includes(day):
            counts[period_bounds(day, query.period)[0]] += 1
    lower = query.start or (min(counts) if counts else None)
    upper = min(query.effective_end, query.end or (max(counts) if counts and query.all_time else query.effective_end))
    if lower is not None and lower <= upper:
        lower = period_bounds(lower, query.period)[0]
        upper = period_bounds(upper, query.period)[0]
        buckets = []
        while lower <= upper:
            if len(buckets) >= 10000:
                raise ValueError("Too many reporting buckets; choose a shorter range or coarser period")
            start, end = period_bounds(lower, query.period)
            buckets.append(Bucket(start, end, counts[start]))
            if end == date.max:
                break
            lower = end + timedelta(days=1)
    else:
        buckets = []
    return TimeSeries(identity, query.period, tuple(buckets), unknown)


def metrics(**values):
    return tuple(Metric(key, value) for key, value in values.items())


def distribution(identity, values):
    counts = Counter(values)
    total = sum(counts.values())
    return Distribution(identity, tuple(Category(key, counts[key], total)
        for key in sorted(counts, key=lambda key: (key is None, str(key).casefold(), str(key)))))


def describe(identity, values, excluded=0):
    values = sorted(values)
    if not values:
        return Descriptive(identity, 0, None, None, None, None, None, None, None, excluded)
    quartiles = statistics.quantiles(values, n=4, method="inclusive") if len(values) > 1 else [values[0]]*3
    return Descriptive(identity, len(values), statistics.mean(values), statistics.median(values),
                       values[0], values[-1], quartiles[0], quartiles[2], statistics.pstdev(values), excluded)


def rate(identity, numerator, denominator, population, query):
    return Rate(identity, numerator, denominator, population, query.small_sample_threshold)


def safe_object(value):
    try:
        result = json.loads(value)
        return result if isinstance(result, dict) else {}
    except (ValueError, TypeError):
        return {}


def text_value(value):
    return value.strip() if isinstance(value, str) and value.strip() else None


def in_scope(query, imported):
    return query.scope is RecordScope.ALL or imported == (query.scope is RecordScope.IMPORTED)


def matches_text(wanted, actual):
    return wanted is None or (isinstance(actual, str) and wanted.casefold() == actual.strip().casefold())


def matches_score(query, score):
    return ((query.score_min is None and query.score_max is None and query.matching_level is None) or
            (score is not None and (query.matching_level is None or match_level_for_score(score) is query.matching_level)
             and (query.score_min is None or score >= query.score_min)
             and (query.score_max is None or score <= query.score_max)))


class ReadModel:
    """Lazy caches live only for one transaction; no private paths or document bodies."""
    def __init__(self, db, query):
        self.db, self.query = db, query
        self.invalid_screening = set()
        self.invalid_matching = set()
        self.invalid_screening_records = 0
        self.invalid_matching_records = 0

    @cached_property
    def jobs(self):
        return {r["id"]: r for r in self.db.execute("""SELECT j.id,j.title,j.company,j.country,j.location,
            j.archived_at,j.first_seen, (m.job_id IS NOT NULL) imported
            FROM jobs j LEFT JOIN (SELECT DISTINCT job_id FROM migration_ledger) m ON m.job_id=j.id""")}

    @cached_property
    def base_job_ids(self):
        q = self.query
        return {i for i, r in self.jobs.items() if (q.include_archived_jobs or not r["archived_at"])
                and in_scope(q, bool(r["imported"])) and
                all(matches_text(getattr(q, k), r[k]) for k in ("company", "country", "location"))}

    @cached_property
    def screening_history(self):
        result = defaultdict(list)
        for row in self.db.execute("SELECT * FROM screening_runs ORDER BY job_id,id"):
            if row["job_id"] not in self.base_job_ids:
                continue
            try:
                result[row["job_id"]].append(ScreeningService._attempt_from_row(row))
            except (ValueError, TypeError, KeyError, AttributeError):
                self.invalid_screening.add(row["job_id"])
                self.invalid_screening_records += 1
        return {i: tuple(items) for i, items in result.items()}

    @cached_property
    def screening_views(self):
        history = self.screening_history
        ids = tuple(sorted(self.base_job_ids - self.invalid_screening))
        if len(ids) == len(self.jobs):
            ids = None
        return {x.job_id: x for x in ScreeningService.read_job_views(self.db, ids, decoded_histories=history, metadata_only=True)}

    @cached_property
    def matching_history(self):
        result = defaultdict(list)
        for row in self.db.execute("SELECT * FROM matching_runs ORDER BY job_id,id"):
            if row["job_id"] not in self.base_job_ids:
                continue
            try:
                result[row["job_id"]].append(MatchingService._attempt_from_row(row))
            except (ValueError, TypeError, KeyError, AttributeError):
                self.invalid_matching.add(row["job_id"])
                self.invalid_matching_records += 1
        return {i: tuple(items) for i, items in result.items()}

    @cached_property
    def matching_states(self):
        q = self.query
        history = self.matching_history
        views = self.screening_views
        candidates = {i: h for i, h in history.items() if i not in self.invalid_matching and i in views}
        historical = MatchingService._historical_imports(self.db, candidates,
            {i: v.snapshot.version_id for i, v in views.items()})
        return {i: MatchingService._state(v.snapshot, v.state, candidates.get(i, ()),
                    q.rule_fingerprint, q.matching_provenance, historical.get(i, frozenset()))
                for i, v in views.items() if i not in self.invalid_matching}

    def classification(self, job_id, field):
        view = self.screening_views.get(job_id)
        attempt = view.state.effective_attempt if view else None
        if attempt and isinstance(attempt.result, AIScreeningResult):
            value = getattr(attempt.result, field)
            return getattr(value, "value", value)
        return None

    @cached_property
    def job_ids(self):
        q = self.query
        ids = self.base_job_ids
        if q.category is not None or q.seniority is not None:
            ids = {i for i in ids if matches_text(q.category, self.classification(i, "job_type"))
                   and matches_text(q.seniority, self.classification(i, "seniority"))}
        if q.score_min is not None or q.score_max is not None or q.matching_level is not None:
            ids = {i for i in ids if i in self.matching_states and matches_score(q, self.matching_states[i].effective_score)}
        return ids

    @cached_property
    def applications(self):
        q = self.query
        result = {}
        # Historical vacancy attributes come exclusively from the application snapshot.
        for r in self.db.execute("""SELECT id,storage_key,job_id,snapshot_job_id,snapshot_origin,company_snapshot,title_snapshot,
                country_snapshot,location_snapshot,snapshot_version_id,status,archived_at,created_at,
                applied_at,submission_date_precision,submission_recorded_at,
                CASE WHEN json_valid(submission_match_json) THEN CASE WHEN json_type(submission_match_json,'$.score')='integer'
                    THEN json_extract(submission_match_json,'$.score') END END score,
                CASE WHEN json_valid(submission_match_json) THEN json_extract(submission_match_json,'$.origin') END match_origin,
                CASE WHEN json_valid(submission_match_json) THEN json_extract(submission_match_json,'$.assessment_id') END assessment_id,
                submission_match_json IS NOT NULL has_match,
                CASE WHEN submission_match_json IS NOT NULL THEN json_valid(submission_match_json) ELSE 1 END match_valid
                FROM applications"""):
            manual = True if r["job_id"] is None and r["snapshot_job_id"] is None and r["snapshot_origin"] == "manual" else (False if r["job_id"] is not None or r["snapshot_job_id"] is not None else None)
            imported = r["snapshot_origin"] == "legacy_unknown"
            if (not q.include_archived_applications and r["archived_at"] or not in_scope(q, imported)
                    or q.manual is not None and q.manual != manual
                    or q.application_status is not None and q.application_status != r["status"]):
                continue
            # Explicit attribute filters exclude unknowns, never merely a missing vacancy association.
            if not all(matches_text(getattr(q, k), r[k+"_snapshot"]) for k in ("company", "country", "location")):
                continue
            if not matches_score(q, submission_score(r)):
                continue
            result[r["id"]] = r
        return result

    @cached_property
    def events(self):
        result = defaultdict(list)
        for r in self.db.execute("""SELECT id,application_id,document_id,event_type,actual_occurred_at,
                recorded_at,date_precision,previous_status,new_status,
                CASE WHEN event_type='submission_corrected' AND json_valid(metadata_json)
                     THEN json_extract(metadata_json,'$.reversed') END reversed,
                CASE WHEN event_type='generation_finished' AND json_valid(metadata_json)
                     THEN json_extract(metadata_json,'$.status') END generation_status,
                CASE WHEN event_type IN ('interview_scheduled','interview_completed','interview_round_corrected')
                     AND json_valid(metadata_json) THEN json_object(
                     'interview_round',json_extract(metadata_json,'$.interview_round'),
                     'target_event_id',json_extract(metadata_json,'$.target_event_id')) ELSE '{}' END metadata_json
                FROM application_events ORDER BY application_id,id"""):
            if r["application_id"] in self.applications:
                result[r["application_id"]].append(r)
        return result

    @cached_property
    def observations(self):
        return tuple(r for r in self.db.execute(
            "SELECT id,job_id,scrape_run_id,observed_at,outcome,              CASE WHEN json_valid(metadata_json) THEN json_extract(metadata_json,'$.material_changed') END material_changed              FROM job_observations")
            if r["job_id"] in self.job_ids)

    @cached_property
    def scrape_runs(self):
        return tuple(self.db.execute("""SELECT id,started_at,completed_at,status,searches_completed,
                    searches_failed,selected_searches,new_jobs FROM scrape_runs"""))

    @cached_property
    def runs(self):
        return {r["id"]: r for r in self.db.execute("""SELECT id,application_id,parent_run_id,mode,status,
            created_at,started_at,completed_at,
            CASE WHEN json_valid(plan_json) THEN json_extract(plan_json,'$.data.inputs.configuration.model') END model
            FROM application_generation_runs""") if r["application_id"] in self.applications}

    @cached_property
    def stages(self):
        return tuple(r for r in self.db.execute("""SELECT id,run_id,stage,attempt,status,started_at,created_at,
            completed_at,accounting_json FROM application_generation_stages""") if r["run_id"] in self.runs)

    @cached_property
    def documents(self):
        return tuple(r for r in self.db.execute("""SELECT id,application_id,document_type,file_format,origin,
            publication_status,registered_at,actual_created_at,date_precision FROM application_documents""")
            if r["application_id"] in self.applications)


def submission_score(row):
    score = row["score"]
    return score if type(row["assessment_id"]) is int and row["assessment_id"]>0 and type(score) is int and 0 <= score <= 100 else None
