"""Immutable public contracts for canonical statistics (rates are fractions)."""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
from enum import Enum

from .matching import MatchLevel, MatchingProvenance


class Period(str, Enum):
    DAY = "daily"
    WEEK = "weekly"
    MONTH = "monthly"
    QUARTER = "quarterly"
    YEAR = "yearly"


class RecordScope(str, Enum):
    ALL = "combined"
    NATIVE = "native"
    IMPORTED = "imported"


class ScorePopulation(str, Enum):
    CURRENT = "current_native"
    IMPORTED = "latest_imported"
    HISTORICAL = "historical_native"
    ATTEMPTS = "all_successful_native_attempts"


@dataclass(frozen=True)
class AnalyticsQuery:
    reference_date: date
    start: date | None = None
    end: date | None = None
    period: Period = Period.MONTH
    include_archived_jobs: bool = True
    include_archived_applications: bool = True
    scope: RecordScope = RecordScope.ALL
    company: str | None = None
    country: str | None = None
    location: str | None = None
    category: str | None = None
    seniority: str | None = None
    score_min: int | None = None
    score_max: int | None = None
    matching_level: MatchLevel | None = None
    application_status: str | None = None
    manual: bool | None = None
    score_population: ScorePopulation = ScorePopulation.CURRENT
    score_bands: tuple[int, ...] = (0, 40, 60, 70, 80, 90, 101)
    score_threshold: int = 70
    minimum_follow_up_days: int = 0
    small_sample_threshold: int = 10
    activity_limit: int = 50
    # Caller supplies reviewed fingerprints, never raw evidence or credentials.
    rule_fingerprint: str | None = None
    ai_identity: tuple[str, str, str] | None = None
    matching_provenance: MatchingProvenance | None = field(default=None, repr=False)

    def __post_init__(self):
        if any(value is not None and type(value) is not date for value in
               (self.reference_date, self.start, self.end)) or self.reference_date is None:
            raise ValueError("Reporting boundaries must be calendar dates")
        if self.start and self.end and self.start > self.end:
            raise ValueError("Start must not follow end")
        if not isinstance(self.period, Period) or not isinstance(self.scope, RecordScope) or not isinstance(self.score_population, ScorePopulation):
            raise ValueError("Invalid analytics population or period")
        for value in (self.score_min, self.score_max, self.score_threshold):
            if value is not None and (type(value) is not int or not 0 <= value <= 100):
                raise ValueError("Scores must be integers from 0 to 100")
        if self.matching_level is not None and not isinstance(self.matching_level, MatchLevel):
            raise ValueError("Invalid canonical matching level")
        if self.score_threshold is None or (self.score_min is not None and self.score_max is not None and self.score_min > self.score_max):
            raise ValueError("Invalid score range")
        if (not isinstance(self.score_bands, tuple) or not self.score_bands or
                self.score_bands[0] != 0 or self.score_bands[-1] != 101 or
                any(type(x) is not int for x in self.score_bands) or
                any(a >= b for a, b in zip(self.score_bands, self.score_bands[1:]))):
            raise ValueError("Score bands must be increasing integer edges from 0 to 101")
        for value, lower, upper in ((self.minimum_follow_up_days, 0, 36500),
                                    (self.small_sample_threshold, 1, 100000),
                                    (self.activity_limit, 1, 500)):
            if type(value) is not int or not lower <= value <= upper:
                raise ValueError("Invalid analytics limit")
        for value in (self.include_archived_jobs, self.include_archived_applications):
            if type(value) is not bool:
                raise ValueError("Archive options must be Boolean")
        if self.manual is not None and type(self.manual) is not bool:
            raise ValueError("Manual filter must be Boolean or None")
        if self.ai_identity is not None and (not isinstance(self.ai_identity, tuple) or
                len(self.ai_identity) != 3 or not all(isinstance(x, str) and x for x in self.ai_identity)):
            raise ValueError("AI identity must contain provider, model and prompt fingerprint")
        if self.matching_provenance is not None and not isinstance(self.matching_provenance, MatchingProvenance):
            raise ValueError("Expected complete matching provenance")
        if self.application_status is not None:
            from .applications import RecruitmentStatus
            RecruitmentStatus(self.application_status)
        for value in (self.company, self.country, self.location, self.category, self.seniority, self.rule_fingerprint):
            if value is not None and (not isinstance(value, str) or not value.strip()):
                raise ValueError("Text filters must be nonempty strings")
        if self.start and (min(self.end or self.reference_date, self.reference_date) - self.start).days > 366000:
            raise ValueError("Reporting range is too large")

    @property
    def effective_end(self):
        return min(self.end or self.reference_date, self.reference_date)

    @property
    def all_time(self):
        return self.start is None and self.end is None

    def includes(self, day: date | None) -> bool:
        return self.all_time if day is None else (
            day <= self.effective_end and (self.start is None or day >= self.start))


@dataclass(frozen=True)
class Metric:
    id: str
    value: int | float | None
    unit: str = "count"
    population: int | None = None
    excluded: int = 0


@dataclass(frozen=True)
class Rate:
    id: str
    numerator: int
    denominator: int
    population: str
    small_sample_threshold: int

    def __post_init__(self):
        if not 0 <= self.numerator <= self.denominator:
            raise ValueError("Rate numerator must belong to its denominator population")

    @property
    def fraction(self):
        return self.numerator / self.denominator if self.denominator else None

    @property
    def small_sample(self):
        return self.denominator < self.small_sample_threshold


@dataclass(frozen=True)
class Bucket:
    start: date
    end: date
    count: int


@dataclass(frozen=True)
class TimeSeries:
    id: str
    period: Period
    buckets: tuple[Bucket, ...]
    unknown_dates: int = 0


@dataclass(frozen=True)
class Category:
    key: str | None
    count: int
    population: int

    @property
    def fraction(self):
        return self.count / self.population if self.population else None


@dataclass(frozen=True)
class Distribution:
    id: str
    categories: tuple[Category, ...]

    @property
    def population(self):
        return sum(x.count for x in self.categories)

    @property
    def unknown_count(self):
        return sum(x.count for x in self.categories if x.key is None)


@dataclass(frozen=True)
class Descriptive:
    id: str
    count: int
    mean: float | None
    median: float | None
    minimum: float | None
    maximum: float | None
    q1: float | None
    q3: float | None
    population_sd: float | None
    excluded: int = 0


@dataclass(frozen=True)
class DescriptiveGroup:
    dimension: str
    key: str | None
    statistics: Descriptive
    period_start: date | None = None
    period_end: date | None = None


@dataclass(frozen=True)
class ScrapeRunPoint:
    run_id: str
    started_on: date | None
    status: str
    new_vacancies: int


@dataclass(frozen=True)
class Statistics:
    metrics: tuple[Metric, ...] = ()
    rates: tuple[Rate, ...] = ()
    series: tuple[TimeSeries, ...] = ()
    distributions: tuple[Distribution, ...] = ()
    descriptive: tuple[Descriptive, ...] = ()
    warnings: tuple[str, ...] = ()
    descriptive_groups: tuple[DescriptiveGroup, ...] = ()
    scrape_run_points: tuple[ScrapeRunPoint, ...] = ()

    def metric(self, identity):
        return next(x for x in self.metrics if x.id == identity)

    def rate(self, identity):
        return next(x for x in self.rates if x.id == identity)


@dataclass(frozen=True)
class OutcomeGroup:
    dimension: str
    key: str | None
    submitted: int
    interviewed: int
    offered: int
    rejected: int
    unresolved: int
    rates: tuple[Rate, ...]
    cohort_start: date | None = None
    cohort_end: date | None = None
    minimum_age_days: int | None = None
    maximum_age_days: int | None = None


@dataclass(frozen=True)
class TokenCoverage:
    field: str
    total: int | None
    reported_requests: int
    potentially_sent_requests: int

    @property
    def missing_requests(self):
        return self.potentially_sent_requests - self.reported_requests


@dataclass(frozen=True)
class UsageGroup:
    dimension: str
    key: str | None
    logical_operations: int
    provider_invocations_recorded: int
    potentially_sent_requests: int
    responses_received: int
    validated_responses: int
    retries_recorded: int
    uncertain_requests: int
    accounting_unavailable_operations: int
    tokens: tuple[TokenCoverage, ...]
    unknown_dates: int = 0
    invocation_coverage_incomplete: bool = False
    any_usage_reported_requests: int = 0
    local_preparation_failures: int = 0
    persisted_successful_outputs: int = 0

    @property
    def requests_without_any_reported_usage(self):
        return self.potentially_sent_requests - self.any_usage_reported_requests


@dataclass(frozen=True)
class Activity:
    identity: str
    kind: str
    recorded_at: str
    occurred_at: str | None
    job_id: int | None = None
    application_id: int | None = None
    outcome: str | None = None
    origin: str = "native"


@dataclass(frozen=True)
class Dashboard:
    query: AnalyticsQuery
    summary: Statistics
    usage: UsageGroup
    activity: tuple[Activity, ...]


@dataclass(frozen=True)
class AnalyticsSnapshot:
    query: AnalyticsQuery
    discovery: Statistics
    screening: Statistics
    matching: Statistics
    applications: Statistics
    funnel: Statistics
    generation: Statistics
    cohorts: tuple[OutcomeGroup, ...]
    strategy: tuple[OutcomeGroup, ...]
    usage: tuple[UsageGroup, ...]
    activity: tuple[Activity, ...]
