from __future__ import annotations

import io
import json
from types import SimpleNamespace

import pytest

from jobtool.scrape_child import run_child
from jobtool.data import initialize
from jobtool.services.job_domain import ScrapeRunStatus, SQLiteJobDomainService
from jobtool.services.scraping import (
    BrowserCleanupOutcome, IssueCategory, IssueSeverity, ScrapingIssue,
    ScrapingProgress, ScrapingStage, ScrapingSummary, SearchDefinition,
)
from jobtool.services.scraping_engine import ScrapingEngineResult


def test_real_child_engine_persists_mocked_browser_observation(monkeypatch, tmp_path):
    database = tmp_path / "canonical.sqlite3"
    initialize(database)
    domain = SQLiteJobDomainService(database)
    search = SearchDefinition("Synthetic", "DE", "https://www.linkedin.com/jobs/search/", 3)
    run_id = domain.start_scrape_run((search,))
    calls = []

    class MockBrowserSession:
        def __init__(self, *, profile_dir, cancellation_check, status_callback):
            assert profile_dir == tmp_path / "profile"
            assert not cancellation_check()
            self.status_callback = status_callback

        def start(self):
            calls.append("start")
            self.status_callback("browser_started")

        def run_search(self, selected, on_job):
            assert selected == search
            calls.append("search")
            on_job(SimpleNamespace(link="https://www.linkedin.com/jobs/view/123/",
                                   title="Researcher", company="Example", place="Berlin",
                                   description="Synthetic vacancy", insights=()))

        def close(self):
            calls.append("close")

    # Keep the real child, engine and SQLite domain; replace only the browser.
    monkeypatch.setattr("jobtool.scrape_child.LinkedInBrowserSession", MockBrowserSession)
    request = {"type": "start", "database_path": str(database),
               "profile_dir": str(tmp_path / "profile"), "run_id": run_id,
               "searches": [{"name": search.name, "country": search.country,
                             "url": search.url, "result_limit": search.result_limit}]}
    output = io.StringIO()
    assert run_child(io.StringIO(json.dumps(request) + "\n"), output) == 0, output.getvalue()
    messages = [json.loads(line) for line in output.getvalue().splitlines()]
    assert messages[-1]["type"] == "succeeded"
    summary = messages[-1]["result"]["summary"]
    assert summary["jobs_discovered"] == summary["new_jobs"] == 1
    assert calls == ["start", "search", "close"]
    observations = domain.get_observations(run_id=run_id)
    assert len(observations) == 1
    assert observations[0]["search_name"] == search.name


def test_child_stdout_is_protocol_only_and_emits_structured_summary(monkeypatch, tmp_path):
    summary = ScrapingSummary(searches_selected=1, searches_started=0,
                              browser_cleanup=BrowserCleanupOutcome.SUCCEEDED)
    issue = ScrapingIssue(IssueSeverity.WARNING, IssueCategory.IDENTITY,
                          "Synthetic unresolved identity")

    class FakeDomain:
        def __init__(self, path):
            assert str(tmp_path) in str(path)

        def get_scrape_run(self, run_id):
            return {"id": run_id}

    class FakeEngine:
        def __init__(self, session_factory):
            self.session_factory = session_factory

        def run(self, searches, **kwargs):
            kwargs["progress"](ScrapingProgress(ScrapingStage.INITIALISATION, message="Synthetic"))
            kwargs["issue_callback"](issue)
            return ScrapingEngineResult(ScrapeRunStatus.SUCCEEDED, summary, (issue,))

    monkeypatch.setattr("jobtool.scrape_child.SQLiteJobDomainService", FakeDomain)
    monkeypatch.setattr("jobtool.scrape_child.ScrapingEngine", FakeEngine)
    request = {"type": "start", "database_path": str(tmp_path / "canonical.sqlite3"),
               "profile_dir": str(tmp_path / "profile"), "run_id": "synthetic-run",
               "searches": [{"name": "Synthetic", "country": "DE",
                             "url": "https://www.linkedin.com/jobs/search/", "result_limit": 3}]}
    source_in = io.StringIO(json.dumps(request) + "\n")
    source_out = io.StringIO()
    assert run_child(source_in, source_out) == 0
    messages = [json.loads(line) for line in source_out.getvalue().splitlines()]
    assert [message["type"] for message in messages] == ["progress", "issue", "succeeded"]
    assert messages[-1]["result"]["summary"]["searches_selected"] == 1


def test_linkedin_session_reuses_one_scraper_and_preserves_search_limits(monkeypatch, tmp_path):
    import custom_linkedin_scraper as legacy
    from jobtool.integrations.linkedin import LinkedInBrowserSession
    from jobtool.services.scraping import SearchDefinition

    instances = []

    class FakeScraper:
        def __init__(self, **options):
            self.options = options
            self.listeners = {}
            self.runs = []
            self.started = self.closed = 0
            instances.append(self)

        def on(self, event, callback):
            self.listeners[event] = callback

        def _start_browser(self):
            self.started += 1

        def run(self, query, options=None):
            self.runs.append((query.url, options.limit))
            self.listeners[legacy.Events.DATA](object())

        def close(self):
            self.closed += 1

    monkeypatch.setattr(legacy, "LinkedinScraper", FakeScraper)
    session = LinkedInBrowserSession(profile_dir=tmp_path / "profile")
    first = SearchDefinition("One", "DE", "https://www.linkedin.com/jobs/search/?q=one", 17)
    second = SearchDefinition("Two", "NL", "https://www.linkedin.com/jobs/search/?q=two")
    seen = []
    session.start()
    session.run_search(first, seen.append)
    session.run_search(second, seen.append)
    session.close()
    assert len(instances) == 1
    assert instances[0].started == 1 and instances[0].closed == 1
    assert instances[0].runs == [(first.url, 17), (second.url, 200)]
    assert len(seen) == 2
    assert instances[0].options["propagate_callback_errors"] is True


def test_linkedin_session_classifies_login_timeout_without_browser(monkeypatch, tmp_path):
    import custom_linkedin_scraper as legacy
    from jobtool.integrations.linkedin import LinkedInBrowserSession
    from jobtool.services.scraping import SearchDefinition
    from jobtool.services.scraping_engine import AuthenticationRequiredError

    class LoginTimeoutScraper:
        def __init__(self, **_options):
            self.listeners = {}

        def on(self, event, callback):
            self.listeners[event] = callback

        def _start_browser(self):
            pass

        def run(self, *_args, **_kwargs):
            raise legacy.TimeoutException("Timed out waiting for LinkedIn login")

        def close(self):
            pass

    monkeypatch.setattr(legacy, "LinkedinScraper", LoginTimeoutScraper)
    session = LinkedInBrowserSession(profile_dir=tmp_path / "profile")
    session.start()
    with pytest.raises(AuthenticationRequiredError, match="login"):
        session.run_search(SearchDefinition("Test", "DE", "https://www.linkedin.com/jobs/search/"), lambda _event: None)
    session.close()


def test_failed_child_terminal_includes_structured_summary(monkeypatch, tmp_path):
    summary = ScrapingSummary(searches_selected=1, searches_started=1, searches_failed=1,
                              warnings=1, browser_cleanup=BrowserCleanupOutcome.SUCCEEDED)

    class FakeDomain:
        def __init__(self, _path):
            pass

        def get_scrape_run(self, _run_id):
            return {"id": "synthetic-run"}

    class FailedEngine:
        def __init__(self, **_kwargs):
            pass

        def run(self, _searches, **kwargs):
            kwargs["issue_callback"](ScrapingIssue(
                IssueSeverity.ERROR, IssueCategory.LOGIN, "Synthetic login failure"))
            return ScrapingEngineResult(ScrapeRunStatus.FAILED, summary, (), "AuthenticationRequiredError",
                                        "Synthetic login failure")

    monkeypatch.setattr("jobtool.scrape_child.SQLiteJobDomainService", FakeDomain)
    monkeypatch.setattr("jobtool.scrape_child.ScrapingEngine", FailedEngine)
    request = {"type": "start", "database_path": str(tmp_path / "canonical.sqlite3"),
               "profile_dir": str(tmp_path / "profile"), "run_id": "synthetic-run",
               "searches": [{"name": "Synthetic", "country": "DE",
                             "url": "https://www.linkedin.com/jobs/search/", "result_limit": 3}]}
    source_out = io.StringIO()
    assert run_child(io.StringIO(json.dumps(request) + "\n"), source_out) == 1
    messages = [json.loads(line) for line in source_out.getvalue().splitlines()]
    terminal = messages[-1]
    assert terminal["type"] == "failed"
    assert terminal["error"]["type"] == "AuthenticationRequiredError"
    assert terminal["summary"]["searches_failed"] == 1
    assert terminal["summary"]["warnings"] == 1
