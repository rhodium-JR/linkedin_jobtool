"""Typed, UI-independent contracts for the future scraping backend.

This module deliberately has no Selenium, Qt, Tkinter, configuration, or database
side effects. ``event_data_to_extracted_job`` accepts the legacy event shape by
attribute rather than importing its Selenium-backed module.
"""
from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from typing import Protocol, Sequence, runtime_checkable
from urllib.parse import parse_qs, urlparse

from .contracts import ProgressEvent, TaskContext
from .jobs import JobRepository


def _optional_text(value: object, field_name: str) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str):
        raise TypeError(f"{field_name} must be a string or None")
    value = value.strip()
    return value or None


@dataclass(frozen=True)
class SearchDefinition:
    name: str
    country: str
    url: str
    result_limit: int | None = None

    def __post_init__(self) -> None:
        for field_name in ("name", "country", "url"):
            value = getattr(self, field_name)
            if not isinstance(value, str) or not value.strip():
                raise ValueError(f"Search {field_name} must be a non-empty string")
        try:
            parsed = urlparse(self.url)
            # Accessing port also makes urlparse reject malformed bracket/port forms.
            parsed.port
        except ValueError as exc:
            raise ValueError("Search URL must be a valid absolute HTTP(S) URL") from exc
        if parsed.scheme not in {"http", "https"} or not parsed.hostname:
            raise ValueError("Search URL must be an absolute HTTP(S) URL")
        if self.result_limit is not None and (
            isinstance(self.result_limit, bool) or not isinstance(self.result_limit, int)
            or self.result_limit < 1
        ):
            raise ValueError("Search result limit must be a positive integer or None")

    @classmethod
    def from_legacy_tuple(cls, value: tuple[str, str, str], *, result_limit: int | None = None) -> "SearchDefinition":
        """Convert the historical ``(name, country, URL)`` configuration row."""
        if not isinstance(value, tuple) or len(value) != 3:
            raise ValueError("Legacy search must be a (name, country, URL) tuple")
        return cls(*value, result_limit=result_limit)


@dataclass(frozen=True)
class ExtractedJob:
    linkedin_id: str | None
    url: str | None
    title: str | None
    company: str | None
    location: str | None
    date_text: str | None
    company_url: str | None
    insights: tuple[str, ...]
    description: str | None
    search_name: str | None = None
    search_country: str | None = None
    search_url: str | None = None

    def __post_init__(self) -> None:
        for field_name in ("linkedin_id", "url", "title", "company", "location", "date_text",
                           "company_url", "description", "search_name", "search_country", "search_url"):
            value = getattr(self, field_name)
            normalized = _optional_text(value, field_name)
            object.__setattr__(self, field_name, normalized)
        if not isinstance(self.insights, (tuple, list)):
            raise TypeError("Insights must be a tuple or list of strings")
        if not isinstance(self.insights, tuple):
            object.__setattr__(self, "insights", tuple(self.insights))
        if any(not isinstance(item, str) for item in self.insights):
            raise TypeError("Insights must contain only strings")
        object.__setattr__(self, "insights", tuple(item.strip() for item in self.insights if item.strip()))


def event_data_to_extracted_job(
    event: object, *, search: SearchDefinition | None = None,
) -> ExtractedJob:
    """Map the current custom scraper's EventData attributes without importing it."""
    url = _optional_text(getattr(event, "link", None), "link")
    linkedin_id = _linkedin_id_from_url(url)
    raw_insights = getattr(event, "insights", ())
    if raw_insights is None:
        insights: tuple[str, ...] = ()
    elif isinstance(raw_insights, (list, tuple)) and all(isinstance(item, str) for item in raw_insights):
        insights = tuple(raw_insights)
    else:
        raise TypeError("EventData insights must be a list or tuple of strings")
    return ExtractedJob(
        linkedin_id=linkedin_id,
        url=url,
        title=getattr(event, "title", None),
        company=getattr(event, "company", None),
        location=getattr(event, "place", None),
        date_text=getattr(event, "date_text", None),
        company_url=getattr(event, "company_link", None),
        insights=insights,
        description=getattr(event, "description", None),
        search_name=search.name if search else None,
        search_country=search.country if search else None,
        search_url=search.url if search else None,
    )


def _linkedin_id_from_url(url: str | None) -> str | None:
    if not isinstance(url, str) or not url.strip():
        return None
    try:
        parsed = urlparse(url)
        parsed.port
    except ValueError:
        return None
    hostname = parsed.hostname
    if (
        parsed.scheme not in {"http", "https"}
        or not hostname
        or not (hostname.casefold() == "linkedin.com" or hostname.casefold().endswith(".linkedin.com"))
        or parsed.username is not None
        or parsed.password is not None
    ):
        return None
    query_id = parse_qs(parsed.query).get("currentJobId", [None])[0]
    if query_id and query_id.isdigit():
        return query_id
    parts = parsed.path.rstrip("/").split("/")
    for index, part in enumerate(parts[:-1]):
        if part == "jobs" and parts[index + 1] == "view" and index + 2 < len(parts):
            candidate = parts[index + 2]
            if candidate.isdigit():
                return candidate
    return None


class JobIdentityKind(str, Enum):
    EXACT_LINKEDIN_ID = "exact_linkedin_id"
    EXACT_CANONICAL_URL = "exact_canonical_url"
    NEW_JOB = "new_job"
    CONFLICTING_IDENTIFIERS = "conflicting_identifiers"
    AMBIGUOUS = "ambiguous"
    INSUFFICIENT_INFORMATION = "insufficient_information"


@dataclass(frozen=True)
class JobIdentityDecision:
    kind: JobIdentityKind
    job_id: int | None = None
    candidate_job_ids: tuple[int, ...] = ()
    detail: str | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.kind, JobIdentityKind):
            raise TypeError("kind must be a JobIdentityKind")
        if self.job_id is not None and (
            isinstance(self.job_id, bool) or not isinstance(self.job_id, int) or self.job_id < 1
        ):
            raise ValueError("job_id must be a positive integer or None")
        if not isinstance(self.candidate_job_ids, (tuple, list)):
            raise TypeError("candidate_job_ids must be a tuple or list of positive integers")
        if any(isinstance(i, bool) or not isinstance(i, int) or i < 1 for i in self.candidate_job_ids):
            raise ValueError("candidate job IDs must be positive integers")
        object.__setattr__(self, "candidate_job_ids", tuple(self.candidate_job_ids))
        object.__setattr__(self, "detail", _optional_text(self.detail, "detail"))
        if self.kind in {JobIdentityKind.EXACT_LINKEDIN_ID, JobIdentityKind.EXACT_CANONICAL_URL} and self.job_id is None:
            raise ValueError("Exact identity matches require a job_id")
        if self.kind != JobIdentityKind.AMBIGUOUS and self.candidate_job_ids:
            raise ValueError("Candidate IDs are only valid for ambiguous identity")


class ScrapingStage(str, Enum):
    INITIALISATION = "initialisation"
    BROWSER_STARTUP = "browser_startup"
    LOGIN_CHECK = "login_check"
    LOGIN_WAITING = "login_waiting"
    SEARCH_STARTED = "search_started"
    RESULTS_LOADING = "results_loading"
    JOB_EXTRACTION = "job_extraction"
    JOB_PERSISTENCE = "job_persistence"
    SEARCH_COMPLETED = "search_completed"
    CLEANUP = "cleanup"


@dataclass(frozen=True)
class ScrapingProgress:
    stage: ScrapingStage
    current: int | None = None
    total: int | None = None
    message: str | None = None
    search_name: str | None = None
    jobs_discovered: int | None = None
    new_jobs: int | None = None
    updated_jobs: int | None = None
    unchanged_jobs: int | None = None
    repeated_observations: int | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.stage, ScrapingStage):
            raise TypeError("stage must be a ScrapingStage")
        for field_name in ("current", "total"):
            value = getattr(self, field_name)
            if value is not None and (isinstance(value, bool) or not isinstance(value, int)):
                raise TypeError(f"{field_name} must be an integer or None")
        if self.message is not None and not isinstance(self.message, str):
            raise TypeError("message must be a string or None")
        for field_name in ("jobs_discovered", "new_jobs", "updated_jobs", "unchanged_jobs", "repeated_observations"):
            value = getattr(self, field_name)
            if value is not None and (isinstance(value, bool) or not isinstance(value, int) or value < 0):
                raise ValueError(f"{field_name} must be a non-negative integer or None")
        object.__setattr__(self, "search_name", _optional_text(self.search_name, "search_name"))
        ProgressEvent(self.stage.value, self.current, self.total, self.message)


class IssueSeverity(str, Enum):
    WARNING = "warning"
    ERROR = "error"


class IssueCategory(str, Enum):
    CONFIGURATION = "configuration"
    LOGIN = "login"
    SEARCH = "search"
    EXTRACTION = "extraction"
    IDENTITY = "identity"
    PERSISTENCE = "persistence"
    BROWSER = "browser"
    CANCELLATION = "cancellation"
    INTERNAL = "internal"


@dataclass(frozen=True)
class ScrapingIssue:
    severity: IssueSeverity
    category: IssueCategory
    message: str
    search_name: str | None = None
    job_url: str | None = None
    linkedin_id: str | None = None
    processing_continued: bool = False
    extraction_failed: bool | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.severity, IssueSeverity):
            raise TypeError("severity must be an IssueSeverity")
        if not isinstance(self.category, IssueCategory):
            raise TypeError("category must be an IssueCategory")
        if not isinstance(self.message, str) or not self.message.strip():
            raise ValueError("Issue message must not be empty")
        for field_name in ("search_name", "job_url", "linkedin_id"):
            object.__setattr__(self, field_name, _optional_text(getattr(self, field_name), field_name))
        if not isinstance(self.processing_continued, bool):
            raise TypeError("processing_continued must be a boolean")
        if self.extraction_failed is not None and not isinstance(self.extraction_failed, bool):
            raise TypeError("extraction_failed must be a boolean or None")


class BrowserCleanupOutcome(str, Enum):
    NOT_STARTED = "not_started"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    UNKNOWN = "unknown"


@dataclass(frozen=True)
class ScrapingSummary:
    searches_selected: int = 0
    searches_started: int = 0
    searches_completed: int = 0
    searches_failed: int = 0
    jobs_discovered: int = 0
    new_jobs: int = 0
    updated_jobs: int = 0
    unchanged_jobs: int = 0
    repeated_observations: int = 0
    extraction_failures: int = 0
    warnings: int = 0
    cancellation_requested: bool = False
    cancellation_completed: bool = False
    browser_cleanup: BrowserCleanupOutcome = BrowserCleanupOutcome.NOT_STARTED

    def __post_init__(self) -> None:
        for name in ("searches_selected", "searches_started", "searches_completed", "searches_failed",
                     "jobs_discovered", "new_jobs", "updated_jobs", "unchanged_jobs",
                     "repeated_observations", "extraction_failures", "warnings"):
            value = getattr(self, name)
            if isinstance(value, bool) or not isinstance(value, int) or value < 0:
                raise ValueError(f"{name} must be a non-negative integer")
        if not isinstance(self.cancellation_requested, bool) or not isinstance(self.cancellation_completed, bool):
            raise TypeError("Cancellation outcomes must be booleans")
        if not isinstance(self.browser_cleanup, BrowserCleanupOutcome):
            raise TypeError("browser_cleanup must be a BrowserCleanupOutcome")
        if self.searches_started > self.searches_selected:
            raise ValueError("Started searches cannot exceed selected searches")
        if self.searches_completed + self.searches_failed > self.searches_started:
            raise ValueError("Completed and failed searches cannot exceed started searches")
        if self.cancellation_completed and not self.cancellation_requested:
            raise ValueError("Cancellation cannot complete unless it was requested")


@runtime_checkable
class BrowserSession(Protocol):
    """Single-owner browser/session lifecycle boundary."""
    def start(self) -> None: ...
    def close(self) -> None: ...


@runtime_checkable
class ScraperEngine(Protocol):
    """Backend orchestration boundary; implementation belongs to a later stage."""
    def run(self, searches: Sequence[SearchDefinition], repository: JobRepository,
            context: TaskContext) -> ScrapingSummary: ...
