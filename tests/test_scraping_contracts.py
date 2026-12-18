from dataclasses import dataclass

import pytest

from jobtool.services.scraping import (
    BrowserCleanupOutcome,
    ExtractedJob,
    IssueCategory,
    IssueSeverity,
    JobIdentityDecision,
    JobIdentityKind,
    ScrapingIssue,
    ScrapingProgress,
    ScrapingStage,
    ScrapingSummary,
    SearchDefinition,
    event_data_to_extracted_job,
)


def test_search_definition_validation_and_legacy_tuple_conversion():
    search = SearchDefinition.from_legacy_tuple(
        ("Data roles", "Germany", "https://www.linkedin.com/jobs/search/?keywords=data"),
        result_limit=200,
    )
    assert search == SearchDefinition("Data roles", "Germany", "https://www.linkedin.com/jobs/search/?keywords=data", 200)
    with pytest.raises(ValueError):
        SearchDefinition("", "Germany", "https://www.linkedin.com/jobs/search/")
    with pytest.raises(ValueError):
        SearchDefinition("Data", "Germany", "file:///jobs")
    with pytest.raises(ValueError):
        SearchDefinition("Data", "Germany", "https://example.com", True)
    with pytest.raises(ValueError):
        SearchDefinition.from_legacy_tuple(("only", "two"))


def test_extracted_job_preserves_missing_values_and_normalizes_empty_values():
    job = ExtractedJob(None, None, " Engineer ", " ", None, None, None, [" Remote ", ""], None)
    assert job.linkedin_id is None
    assert job.title == "Engineer"
    assert job.company is None
    assert job.insights == ("Remote",)
    with pytest.raises(TypeError):
        ExtractedJob(None, None, None, None, None, None, None, "not a list", None)


@dataclass
class EventDataFixture:
    link: str = "https://www.linkedin.com/jobs/view/987654321/"
    title: str = "Engineer"
    company: str = "Example Co"
    place: str = "Berlin"
    date_text: str = "2 days ago"
    description: str = "Build useful systems."
    company_link: str = "https://www.linkedin.com/company/example/"
    insights: list[str] | None = None


def test_event_data_mapping_uses_legacy_field_names_without_legacy_import():
    search = SearchDefinition("Data roles", "Germany", "https://www.linkedin.com/jobs/search/")
    mapped = event_data_to_extracted_job(
        EventDataFixture(insights=["Hybrid", "Full-time"]), search=search
    )
    assert mapped == ExtractedJob(
        linkedin_id="987654321",
        url="https://www.linkedin.com/jobs/view/987654321/",
        title="Engineer",
        company="Example Co",
        location="Berlin",
        date_text="2 days ago",
        company_url="https://www.linkedin.com/company/example/",
        insights=("Hybrid", "Full-time"),
        description="Build useful systems.",
        search_name="Data roles",
        search_country="Germany",
        search_url="https://www.linkedin.com/jobs/search/",
    )
    assert event_data_to_extracted_job(object()).linkedin_id is None


def test_identity_decisions_are_explicit_and_validated():
    assert JobIdentityDecision(JobIdentityKind.EXACT_LINKEDIN_ID, job_id=4).job_id == 4
    assert JobIdentityDecision(JobIdentityKind.NEW_JOB).kind is JobIdentityKind.NEW_JOB
    assert JobIdentityDecision(JobIdentityKind.AMBIGUOUS, candidate_job_ids=(2, 3)).candidate_job_ids == (2, 3)
    with pytest.raises(ValueError):
        JobIdentityDecision(JobIdentityKind.EXACT_CANONICAL_URL)
    with pytest.raises(ValueError):
        JobIdentityDecision(JobIdentityKind.NEW_JOB, candidate_job_ids=(2,))


def test_progress_issue_and_summary_structures():
    progress = ScrapingProgress(ScrapingStage.JOB_EXTRACTION, current=2, total=None, message="Extracted", search_name="Data")
    assert progress.total is None
    assert ScrapingIssue(IssueSeverity.WARNING, IssueCategory.EXTRACTION, "Missing description", processing_continued=True).processing_continued
    summary = ScrapingSummary(
        searches_selected=2,
        searches_started=2,
        searches_completed=1,
        searches_failed=1,
        jobs_discovered=3,
        new_jobs=1,
        updated_jobs=1,
        unchanged_jobs=1,
        warnings=1,
        browser_cleanup=BrowserCleanupOutcome.SUCCEEDED,
    )
    assert summary.jobs_discovered == 3
    assert summary.new_jobs + summary.updated_jobs + summary.unchanged_jobs == 3
    assert summary.browser_cleanup is BrowserCleanupOutcome.SUCCEEDED
    with pytest.raises(ValueError):
        ScrapingSummary(searches_selected=1, searches_started=2)
    with pytest.raises(ValueError):
        ScrapingIssue(IssueSeverity.ERROR, IssueCategory.SEARCH, " ")
