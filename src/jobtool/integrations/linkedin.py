"""Adapter from the existing Selenium extractor to the scraping engine."""
from __future__ import annotations

from pathlib import Path
from typing import Callable

from jobtool.services.scraping import SearchDefinition


class LinkedInBrowserSession:
    """Own one Selenium scraper and reuse its Chrome profile across searches."""

    def __init__(self, *, profile_dir: Path, headless: bool = True,
                 cancellation_check: Callable[[], bool] | None = None,
                 status_callback: Callable[[str], None] | None = None):
        from custom_linkedin_scraper import Events, LinkedinScraper

        self._events = Events
        self._scraper = LinkedinScraper(
            headless=headless, max_workers=1, slow_mo=0.8,
            adaptive_slow_mo=True, page_load_timeout=40,
            user_data_dir=str(profile_dir), interactive_login=True,
            cancellation_check=cancellation_check,
            status_callback=status_callback, propagate_callback_errors=True,
        )
        self._job_callback: Callable[[object], None] | None = None
        self._issues: list[object] = []
        self._scraper.on(Events.DATA, self._forward_job)
        self._scraper.on(Events.ERROR, self._issues.append)
        self._started = False

    def _forward_job(self, event: object) -> None:
        if self._job_callback is not None:
            self._job_callback(event)

    def start(self) -> None:
        if not self._started:
            self._scraper._start_browser()
            self._started = True

    def run_search(self, search: SearchDefinition, on_job: Callable[[object], None]) -> None:
        from custom_linkedin_scraper import Query, QueryOptions
        from custom_linkedin_scraper import ScraperCallbackError, ScraperCancelled, TimeoutException
        from jobtool.services.contracts import TaskCancelled
        from jobtool.services.scraping_engine import AuthenticationRequiredError

        self._job_callback = on_job
        try:
            self._scraper.run(
                Query(search.url),
                options=QueryOptions(limit=search.result_limit or 200),
            )
        except ScraperCancelled as exc:
            raise TaskCancelled(str(exc)) from exc
        except TimeoutException as exc:
            message = str(exc)
            if "login" in message.casefold() or "authentication" in message.casefold():
                raise AuthenticationRequiredError(message) from exc
            raise
        except ScraperCallbackError as exc:
            if isinstance(exc.__cause__, TaskCancelled):
                raise exc.__cause__
            raise
        finally:
            self._job_callback = None

    def close(self) -> None:
        self._scraper.close()
        self._started = False

    def drain_issues(self) -> tuple[object, ...]:
        issues = tuple(self._issues)
        self._issues.clear()
        return issues
