"""Round 5A operational dashboard using one existing Analytics read transaction."""
from dataclasses import dataclass, replace
from datetime import date, timedelta
from pathlib import Path

from .analytics_contracts import AnalyticsQuery, Period, TimeSeries, Activity
from .analytics_queries import series
from .applications import ApplicationRecord, ApplicationService, RecruitmentStatus, VacancySnapshot
from .matching import Freshness
from .matching_config import MatchingConfigService
from .processing_scope import discovery_date
from .recruitment_progress import UNRESOLVED, calendar_day, progression, upcoming_interviews
from .screening import ScreeningService, ScreeningState, AIEligibilityStatus
from .screening_workspace import read_screening_readiness


DASHBOARD_THRESHOLD = 70
PERIODS = ("Last 7 days", "Last 30 days", "This month", "This year", "All time", "Custom date range")


def usable_match(state, screening_state, query):
    """Shared effective current-native or protected imported score classification."""
    native = state.effective_assessment
    if native is not None and native.score is not None:
        if query.rule_fingerprint is None or query.matching_provenance is None:
            return "unverified", native.score
        if state.readiness.ready and all(x is Freshness.CURRENT for x in (
                state.freshness.evidence, state.freshness.instructions, state.freshness.configuration)):
            return "native", native.score
        return None, None
    imported = state.latest_imported_score
    if (state.imported_only and imported and imported.successful and imported.score is not None
            and imported.attempt_id not in state.historical_import_ids and screening_state not in
            {ScreeningState.BASIC_REJECTED, ScreeningState.AI_REJECTED}):
        return "imported", imported.score
    return None, None


def reporting_query(label, today, start=None, end=None):
    """Inclusive local reporting dates; retain the catalogue's bucket contract."""
    if label == PERIODS[0]:
        start, end = today - timedelta(days=6), today
    elif label == PERIODS[1]:
        start, end = today - timedelta(days=29), today
    elif label == PERIODS[2]:
        start, end = today.replace(day=1), today
    elif label == PERIODS[3]:
        start, end = today.replace(month=1, day=1), today
    elif label == PERIODS[4]:
        start = end = None
    elif label == PERIODS[5]:
        if start is None or end is None or start > end or end > today:
            raise ValueError("Choose a valid inclusive range ending no later than today")
    else:
        raise ValueError("Unknown reporting period")
    return AnalyticsQuery(today, start=start, end=end, period=automatic_period(start, end), activity_limit=8)


def automatic_period(start, end):
    if start is None or end is None:
        return Period.MONTH
    days = (end - start).days + 1
    if days <= 31:
        return Period.DAY
    if days <= 180:
        return Period.WEEK
    # Avoid excessive buckets for extremely long historical ranges.
    return Period.MONTH if days <= 365 * 80 else Period.YEAR


@dataclass(frozen=True)
class Population:
    id: str
    ids: tuple[int, ...] | None
    detail: str = ""
    count_override: int | None = None

    @property
    def count(self):
        return None if self.ids is None else (self.count_override if self.count_override is not None else len(self.ids))


@dataclass(frozen=True)
class ActivityEntry:
    event: Activity
    subject: str


@dataclass(frozen=True)
class OperationalDashboard:
    query: AnalyticsQuery
    populations: tuple[Population, ...]
    submissions: TimeSeries
    activity: tuple[ActivityEntry, ...]
    warnings: tuple[str, ...]

    def population(self, identity):
        return next(p for p in self.populations if p.id == identity)


def read_dashboard(database: Path, root: Path, query, options, context):
    """Reuse local configuration checks; do not invoke a provider or test credentials."""
    from .analytics import AnalyticsService
    context.raise_if_cancelled()
    screening = read_screening_readiness(root)
    matching = MatchingConfigService(root).inspect(options)
    config = screening.ai_config
    query = replace(query, rule_fingerprint=screening.rules.fingerprint if screening.rules else None,
                    ai_identity=(config.provider, config.model, config.fingerprint) if config else None,
                    matching_provenance=matching.snapshot.provenance if matching.snapshot else None)
    context.raise_if_cancelled()
    return AnalyticsService(database).operational_dashboard(query, context=context,
        ai_ready=bool(config and screening.credentials_available), matching_ready=matching.locally_ready)


def _recruitment_record(row):
    """Only the fields required by Round 4's audited progression, not private documents."""
    return ApplicationRecord(row['id'], row['storage_key'], row['job_id'],
        VacancySnapshot(row['company_snapshot'], row['title_snapshot']), row['status'], row['applied_at'],
        row['submission_date_precision'], row['submission_recorded_at'], None, row['created_at'],
        row['created_at'], row['archived_at'], None, None, None)


def build_dashboard(model, context, *, ai_ready, matching_ready):
    from .analytics import _activity
    q = model.query
    populations = []
    warnings = []
    def put(key, ids, detail="", count=None):
        populations.append(Population(key, None if ids is None else tuple(sorted(ids)), detail, count))
    # Operational reporting follows the same local calendar as Job Database and Tracking;
    # Phase 7A's UTC analytical reports are unchanged.
    jobs = model.jobs
    active_jobs = {i for i in model.job_ids if not jobs[i]['archived_at']}
    days = {i: discovery_date(jobs[i]['first_seen']) for i in model.job_ids}
    discovered = {i for i, day in days.items() if day is not None and q.includes(day)}
    unknown_discovery = sum(day is None for day in days.values())
    put('new', discovered, f'{unknown_discovery} unknown discovery dates excluded' if unknown_discovery else 'First discovery')
    context.raise_if_cancelled()
    views = model.screening_views
    states = model.matching_states
    basic, ai, matching = set(), set(), set()
    basic_review, ai_review, matching_review = set(), set(), set()
    good, imported_good, protected = set(), set(), set()
    native_unverified = False
    for i in active_jobs:
        context.raise_if_cancelled()
        view = views.get(i)
        if view is None:
            continue
        s, snapshot = view.state, view.snapshot
        if q.rule_fingerprint:
            needs_basic = snapshot.version_id is None or not s.deterministic_current(q.rule_fingerprint)
            if needs_basic:
                (basic_review if s.has_basic_history else basic).add(i)
            eligibility = ScreeningService.eligibility_from_state(snapshot, s, q.rule_fingerprint)
            if eligibility.status is AIEligibilityStatus.READY and snapshot.ai_data_available and not s.has_ai_decision:
                (ai_review if s.has_ai_history else ai).add(i)
        if s.has_ai_history and not s.has_ai_decision:
            ai_review.add(i)
        if s.has_ai_decision and q.ai_identity and (s.effective_attempt.provider, s.effective_attempt.model,
                                                   s.effective_attempt.prompt_hash) != q.ai_identity:
            ai_review.add(i)
        ms = states.get(i)
        if ms is None:
            continue
        if ms.pending:
            (matching_review if ms.latest_native_successful or ms.latest_imported_assessment else matching).add(i)
        if ms.imported_only:
            protected.add(i)
        if ms.outdated or (ms.historical_assessment is not None and not ms.imported_only and ms.effective_assessment is None):
            matching_review.add(i)
        if not q.includes(days[i]):
            continue
        origin, score = usable_match(ms, s.state, q)
        if score is not None and score >= DASHBOARD_THRESHOLD:
            if origin == "unverified":
                native_unverified = True
            elif origin in ("native", "imported"):
                good.add(i)
                if origin == "imported":
                    imported_good.add(i)
    invalid_screen = active_jobs & model.invalid_screening
    invalid_match = active_jobs - states.keys()
    known_rules = q.rule_fingerprint is not None or not active_jobs
    known_match = (q.rule_fingerprint is not None and q.matching_provenance is not None) or not active_jobs
    put('good', None if native_unverified or invalid_match else good,
        f'{len(imported_good)} imported (unverified provenance)' if not native_unverified and not invalid_match else 'Matching state or configuration unavailable')
    basic_known = known_rules and not invalid_screen
    ai_review_known = (q.ai_identity is not None or not active_jobs) and not invalid_screen
    match_known = known_match and not invalid_match
    put('basic', basic if basic_known else None,
        f'{len(basic_review)} previously assessed require review' if basic_known else 'Rules or screening state unavailable')
    put('ai', ai if basic_known else None,
        (f'{len(ai_review)} require review' if ai_review_known else 'Assessment freshness unavailable') +
        ('; local AI setup unavailable' if ai_ready is False else ''))
    put('matching', matching if match_known else None,
        (f'{len(matching_review)} require review' if match_known else 'Matching review inventory unavailable') +
        (f'; {len(protected)} imported protected' if not invalid_match else '; imported coverage unavailable') +
        ('; local AI setup unavailable' if matching_ready is False else ''))
    if invalid_screen or invalid_match:
        warnings.append('Some persisted assessment states are unavailable; affected totals are not shown as zero.')
    context.raise_if_cancelled()
    history = ApplicationService._recruitment_history(model.db)
    submitted, active, preparing, ready, inactivity, interview_apps = set(), set(), set(), set(), set(), set()
    submissions = []
    appointments = 0
    for i, row in model.applications.items():
        context.raise_if_cancelled()
        a = _recruitment_record(row)
        if a.submitted:
            day = calendar_day(a.applied_at, a.submission_date_precision)
            submissions.append(day)
            if q.includes(day):
                submitted.add(i)
        if a.archived_at:
            continue
        if not a.submitted:
            if a.status is RecruitmentStatus.PREPARING: preparing.add(i)
            if a.status is RecruitmentStatus.READY: ready.add(i)
        elif a.status in UNRESOLVED:
            active.add(i)
            events = history.get(i, ())
            if progression(a, events, today=q.reference_date).inactive:
                inactivity.add(i)
            upcoming = upcoming_interviews(a, events, today=q.reference_date)
            if upcoming:
                interview_apps.add(i); appointments += len(upcoming)
    unknown = sum(d is None for d in submissions)
    put('submitted', submitted, (f'{unknown} undated ' + ('included in total only' if q.all_time else 'excluded')) if unknown else 'Actual submissions')
    put('active', active, 'Current unresolved submissions')
    put('interviews', interview_apps, 'Scheduled today or later', appointments)
    put('preparing', preparing, 'Not submitted')
    put('ready', ready, 'Not submitted')
    put('inactivity', inactivity, 'Eligible for explicit review')
    chart_query = q
    if q.all_time:
        earliest = min((d for d in submissions if d is not None and d <= q.reference_date), default=None)
        if earliest is not None:
            chart_query = replace(q, start=earliest, end=q.reference_date, period=automatic_period(earliest, q.reference_date))
    chart = series('submissions', submissions, chart_query)
    context.raise_if_cancelled()
    events = _activity(model, query=replace(q, start=None, end=None), operational=True)
    def subject(event):
        if event.application_id in model.applications:
            row = model.applications[event.application_id]
            return ' / '.join(s for s in (row['company_snapshot'], row['title_snapshot']) if s) or 'Application'
        if event.job_id in jobs:
            row = jobs[event.job_id]
            return ' / '.join(s for s in (row['company'], row['title']) if s) or 'Vacancy'
        return ''
    context.raise_if_cancelled()
    return OperationalDashboard(q, tuple(populations), chart, tuple(ActivityEntry(e, subject(e)) for e in events), tuple(warnings))
