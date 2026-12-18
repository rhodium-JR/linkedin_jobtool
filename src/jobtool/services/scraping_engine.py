"""GUI independent orchestration for a single LinkedIn scrape run."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Callable, Protocol, Sequence

from .contracts import TaskCancelled, TaskContext
from .job_domain import JobDomainService, ScrapeRunStatus
from .scraping import (
    BrowserCleanupOutcome, ExtractedJob, IssueCategory, IssueSeverity,
    ScrapingIssue, ScrapingProgress, ScrapingStage, ScrapingSummary,
    SearchDefinition, event_data_to_extracted_job,
)


class SearchSession(Protocol):
    def start(self) -> None: ...
    def run_search(self, search: SearchDefinition, on_job: Callable[[object], None]) -> None: ...
    def close(self) -> None: ...


class AuthenticationRequiredError(RuntimeError):
    """The browser could not complete the required LinkedIn sign-in."""


@dataclass(frozen=True)
class ScrapingEngineResult:
    status: ScrapeRunStatus
    summary: ScrapingSummary
    issues: tuple[ScrapingIssue, ...]
    error_type: str | None = None
    error_message: str | None = None


class ScrapingEngine:
    """Runs explicit searches through one injected session and domain service."""

    def __init__(self, *, session_factory: Callable[[], SearchSession]):
        self._session_factory = session_factory

    def run(self, searches: Sequence[SearchDefinition], *, run_id: str,
            context: TaskContext, domain: JobDomainService,
            progress: Callable[[ScrapingProgress], None] | None = None,
            issue_callback: Callable[[ScrapingIssue], None] | None = None) -> ScrapingEngineResult:
        selected = tuple(searches)
        if not selected or any(not isinstance(item, SearchDefinition) for item in selected):
            raise ValueError("At least one valid SearchDefinition is required")
        if not isinstance(context, TaskContext):
            raise TypeError("context must be a TaskContext")
        issues: list[ScrapingIssue] = []
        started = completed = failed = extraction_failures = warnings = 0
        cancelled = False
        cleanup = BrowserCleanupOutcome.NOT_STARTED
        fatal: Exception | None = None
        session: SearchSession | None = None

        def emit(stage: ScrapingStage, *, current: int | None = None, total: int | None = None,
                 message: str | None = None, search_name: str | None = None,
                 counts: dict[str, int] | None = None) -> None:
            item = ScrapingProgress(stage, current, total, message, search_name,
                                    **(counts or {}))
            if progress is not None:
                progress(item)
            context.report_progress(stage.value, current, total, message)

        def issue(item: ScrapingIssue) -> None:
            nonlocal warnings
            issues.append(item)
            if item.severity is IssueSeverity.WARNING:
                warnings += 1
            if issue_callback is not None:
                issue_callback(item)

        def collect_extraction_issues(search: SearchDefinition) -> None:
            nonlocal extraction_failures
            drain = getattr(session, "drain_issues", None)
            if not callable(drain):
                return
            for reported in drain():
                message = getattr(reported, "message", str(reported))
                job_url = getattr(reported, "job_url", None)
                if getattr(reported, "extraction_failed", True):
                    extraction_failures += 1
                issue(ScrapingIssue(IssueSeverity.WARNING, IssueCategory.EXTRACTION,
                                    message, search_name=search.name, job_url=job_url,
                                    processing_continued=True,
                                    extraction_failed=getattr(reported, "extraction_failed", True)))

        def summary() -> ScrapingSummary:
            run = domain.get_scrape_run(run_id)
            if run is None:
                raise RuntimeError(f"Scrape run {run_id} was not found")
            return ScrapingSummary(
                searches_selected=len(selected), searches_started=started,
                searches_completed=completed, searches_failed=failed,
                jobs_discovered=int(run["jobs_discovered"]), new_jobs=int(run["new_jobs"]),
                updated_jobs=int(run["updated_jobs"]), unchanged_jobs=int(run["unchanged_jobs"]),
                repeated_observations=int(run["repeated_observations"]),
                extraction_failures=extraction_failures, warnings=warnings,
                cancellation_requested=cancelled, cancellation_completed=cancelled,
                browser_cleanup=cleanup,
            )

        try:
            emit(ScrapingStage.INITIALISATION, message="Preparing scraping session")
            context.raise_if_cancelled()
            emit(ScrapingStage.BROWSER_STARTUP, message="Starting browser")
            session = self._session_factory()
            session.start()
            for index, search in enumerate(selected, start=1):
                context.raise_if_cancelled()
                started += 1
                emit(ScrapingStage.SEARCH_STARTED, current=index, total=len(selected),
                     message=f"Starting {search.name}", search_name=search.name)
                search_had_error = False

                def process(event: object) -> None:
                    nonlocal extraction_failures
                    context.raise_if_cancelled()
                    emit(ScrapingStage.JOB_EXTRACTION, message="Mapping extracted job",
                         search_name=search.name)
                    try:
                        job: ExtractedJob = event_data_to_extracted_job(event, search=search)
                    except Exception as exc:
                        extraction_failures += 1
                        issue(ScrapingIssue(IssueSeverity.WARNING, IssueCategory.EXTRACTION,
                                            f"Could not map extracted job: {exc}", search_name=search.name,
                                            processing_continued=True, extraction_failed=True))
                        return
                    emit(ScrapingStage.JOB_PERSISTENCE, message="Recording job observation",
                         search_name=search.name)
                    result = domain.record_observation(run_id, job)
                    persisted_run = domain.get_scrape_run(run_id)
                    emit(ScrapingStage.JOB_PERSISTENCE,
                         current=int(persisted_run["jobs_discovered"]) if persisted_run else None,
                         message="Observation processed", search_name=search.name,
                         counts=({name: int(persisted_run[name]) for name in
                                  ("jobs_discovered", "new_jobs", "updated_jobs", "unchanged_jobs",
                                   "repeated_observations")} if persisted_run else None))
                    if not result.persisted:
                        issue(ScrapingIssue(IssueSeverity.WARNING, IssueCategory.IDENTITY,
                                            f"Job identity unresolved: {result.decision.kind.value}",
                                            search_name=search.name, job_url=job.url,
                                            linkedin_id=job.linkedin_id, processing_continued=True))

                try:
                    try:
                        emit(ScrapingStage.RESULTS_LOADING, message="Loading search results", search_name=search.name)
                        session.run_search(search, process)
                        context.raise_if_cancelled()
                    except AuthenticationRequiredError as exc:
                        failed += 1
                        issue(ScrapingIssue(IssueSeverity.ERROR, IssueCategory.LOGIN,
                                            str(exc), search_name=search.name,
                                            processing_continued=False))
                        fatal = exc
                        break
                    except TaskCancelled:
                        raise
                    except Exception as exc:
                        search_had_error = True
                        failed += 1
                        issue(ScrapingIssue(IssueSeverity.ERROR, IssueCategory.SEARCH,
                                            f"Search failed: {type(exc).__name__}: {exc}",
                                            search_name=search.name, processing_continued=True))
                    else:
                        completed += 1
                finally:
                    collect_extraction_issues(search)
                if not search_had_error:
                    emit(ScrapingStage.SEARCH_COMPLETED, current=index, total=len(selected),
                         message=f"Completed {search.name}", search_name=search.name)
        except TaskCancelled:
            cancelled = True
            issue(ScrapingIssue(IssueSeverity.WARNING, IssueCategory.CANCELLATION,
                                "Cancellation requested; cleaning up browser", processing_continued=False))
        except Exception as exc:
            fatal = exc
            issue(ScrapingIssue(IssueSeverity.ERROR, IssueCategory.INTERNAL,
                                f"Scraping failed: {type(exc).__name__}: {exc}", processing_continued=False))
        finally:
            emit(ScrapingStage.CLEANUP, message="Closing browser")
            if session is not None:
                try:
                    session.close()
                    cleanup = BrowserCleanupOutcome.SUCCEEDED
                except Exception as exc:
                    cleanup = BrowserCleanupOutcome.FAILED
                    issue(ScrapingIssue(IssueSeverity.ERROR, IssueCategory.BROWSER,
                                        f"Browser cleanup failed: {type(exc).__name__}: {exc}",
                                        processing_continued=False))

        result_summary = summary()
        status = (ScrapeRunStatus.CANCELLED if cancelled else
                  ScrapeRunStatus.FAILED if fatal is not None else ScrapeRunStatus.SUCCEEDED)
        return ScrapingEngineResult(status, result_summary, tuple(issues),
                                    type(fatal).__name__ if fatal else None, str(fatal) if fatal else None)
