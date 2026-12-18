from __future__ import annotations

from dataclasses import dataclass

from jobtool.data import initialize
from jobtool.services.contracts import TaskCancelled, TaskContext
from jobtool.services.job_domain import ScrapeRunStatus, SQLiteJobDomainService
from jobtool.services.scraping import SearchDefinition
from jobtool.services.scraping_engine import ScrapingEngine


SEARCH = SearchDefinition("Data", "DE", "https://www.linkedin.com/jobs/search/?keywords=data", 10)


@dataclass
class Event:
    link: str | None = None
    title: str | None = "Engineer"
    company: str | None = "Example"
    place: str | None = "Berlin"
    date_text: str | None = "1 day ago"
    company_link: str | None = None
    insights: tuple[str, ...] = ()
    description: str | None = "A synthetic description"


class Session:
    def __init__(self, actions=()):
        self.actions = actions
        self.started = self.closed = 0
        self.searches = []

    def start(self):
        self.started += 1

    def run_search(self, search, on_job):
        self.searches.append(search)
        action = self.actions[len(self.searches) - 1]
        if isinstance(action, Exception):
            raise action
        for item in action:
            on_job(item)

    def close(self):
        self.closed += 1


def setup(tmp_path, session):
    path = tmp_path / "app.sqlite3"
    initialize(path)
    domain = SQLiteJobDomainService(path)
    run_id = domain.start_scrape_run((SEARCH,))
    engine = ScrapingEngine(session_factory=lambda: session)
    return engine, domain, run_id


def test_engine_maps_provenance_records_each_event_once_and_closes(tmp_path):
    session = Session([[Event("https://www.linkedin.com/jobs/view/123/")]])
    engine, domain, run_id = setup(tmp_path, session)
    result = engine.run((SEARCH,), run_id=run_id, context=TaskContext(), domain=domain)
    assert result.status is ScrapeRunStatus.SUCCEEDED
    assert result.summary.jobs_discovered == result.summary.new_jobs == 1
    assert len(domain.get_observations(run_id=run_id)) == 1
    assert domain.get_observations(run_id=run_id)[0]["search_name"] == SEARCH.name
    assert session.started == session.closed == 1
    domain.finish_scrape_run(run_id, result.status, result.summary)


def test_engine_surfaces_unresolved_identity_and_search_failure(tmp_path):
    searches = (SEARCH, SearchDefinition("Other", "NL", "https://www.linkedin.com/jobs/search/?keywords=other"))
    session = Session([[Event(None, title=None, company=None, description=None)], RuntimeError("synthetic")])
    path = tmp_path / "app.sqlite3"
    initialize(path)
    domain = SQLiteJobDomainService(path)
    run_id = domain.start_scrape_run(searches)
    result = ScrapingEngine(session_factory=lambda: session).run(
        searches, run_id=run_id, context=TaskContext(), domain=domain)
    assert result.status is ScrapeRunStatus.SUCCEEDED
    assert result.summary.jobs_discovered == 1 and result.summary.new_jobs == 0
    assert result.summary.searches_completed == 1 and result.summary.searches_failed == 1
    assert any(issue.category.value == "identity" for issue in result.issues)
    assert any(issue.category.value == "search" for issue in result.issues)
    assert session.closed == 1
    domain.finish_scrape_run(run_id, result.status, result.summary)


def test_engine_cancellation_before_first_search_does_not_start_session(tmp_path):
    session = Session()
    engine, domain, run_id = setup(tmp_path, session)
    result = engine.run((SEARCH,), run_id=run_id,
                        context=TaskContext(cancellation_check=lambda: True), domain=domain)
    assert result.status is ScrapeRunStatus.CANCELLED
    assert result.summary.cancellation_requested and result.summary.cancellation_completed
    assert session.started == session.closed == 0
    domain.finish_scrape_run(run_id, result.status, result.summary)


def test_engine_closes_session_after_search_exception(tmp_path):
    session = Session([RuntimeError("synthetic failure")])
    engine, domain, run_id = setup(tmp_path, session)
    result = engine.run((SEARCH,), run_id=run_id, context=TaskContext(), domain=domain)
    assert result.summary.searches_failed == 1
    assert session.closed == 1


def test_engine_closes_session_when_browser_start_fails(tmp_path):
    class BrokenStart(Session):
        def start(self):
            raise RuntimeError("synthetic browser startup failure")

    session = BrokenStart()
    engine, domain, run_id = setup(tmp_path, session)
    result = engine.run((SEARCH,), run_id=run_id, context=TaskContext(), domain=domain)
    assert result.status is ScrapeRunStatus.FAILED
    assert result.summary.browser_cleanup is not None
    assert session.closed == 1


def test_engine_cancellation_between_jobs_keeps_completed_observation(tmp_path):
    cancellation = {"requested": False}

    class CancellingSession(Session):
        def run_search(self, search, on_job):
            on_job(Event("https://www.linkedin.com/jobs/view/456/"))
            cancellation["requested"] = True
            on_job(Event("https://www.linkedin.com/jobs/view/789/"))

    session = CancellingSession([[]])
    engine, domain, run_id = setup(tmp_path, session)
    result = engine.run((SEARCH,), run_id=run_id,
                        context=TaskContext(cancellation_check=lambda: cancellation["requested"]),
                        domain=domain)
    assert result.status is ScrapeRunStatus.CANCELLED
    assert result.summary.jobs_discovered == result.summary.new_jobs == 1
    assert len(domain.get_observations(run_id=run_id)) == 1
    assert session.closed == 1
    domain.finish_scrape_run(run_id, result.status, result.summary)
