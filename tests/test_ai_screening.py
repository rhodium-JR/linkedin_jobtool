from __future__ import annotations

from dataclasses import replace
import json
import sqlite3

import pytest

from jobtool.data import connect, initialize
from jobtool.services.ai_screening import (
    AIScreeningMode, AIScreeningOptions, AIScreeningWorkflow, AIWorkflowStatus,
)
from jobtool.services.ai_screening_config import AIRequestSettings, AIScreeningConfig, AIScreeningConfigService
from jobtool.services.ai_screening_provider import AIProviderError, AIProviderResponse, OpenAIScreeningProvider, ProviderErrorKind
from jobtool.services.ai_usage import AIRequestUsage, TokenUsage
from jobtool.services.contracts import TaskContext
from jobtool.services.filter_config import FilterRuleSet
from jobtool.services.filtering import FilteringOptions, FilteringWorkflow
from jobtool.services.job_domain import ScrapeRunStatus, SQLiteJobDomainService
from jobtool.services.jobs import SQLiteJobRepository
from jobtool.services.scraping import ExtractedJob, ScrapingSummary, SearchDefinition
from jobtool.services.screening import (
    AIDecision, AIScreeningResult, DeterministicScreeningResult, JobType, PhDRequirement,
    ScreeningMetadata, ScreeningService, ScreeningStage, ScreeningState, Seniority, WorkingLanguage,
)


CONFIG = AIScreeningConfig("synthetic-model", "{preferences} {title} {description}", "Synthetic preferences")
RULES = FilterRuleSet()
EXCLUDE = FilterRuleSet(title=(("Research", "Synthetic exclusion"),))
TOKENS = TokenUsage(10, 4, 14, 0, 2)
SEARCH = SearchDefinition("Synthetic", "DE", "https://www.linkedin.com/jobs/search/?keywords=synthetic")


def reply(decision="KEEP", *, usage=TOKENS):
    payload = {"summary": "Synthetic work", "job_type": "Industry", "phd_requirement": "Not required",
               "subject_area": "Research", "seniority": "Mid", "experience_years": 2.5,
               "working_language": "English", "decision": decision,
               "bin_reason": None if decision == "KEEP" else "Other", "reason": "Synthetic rationale"}
    return AIProviderResponse(json.dumps(payload), usage)


class FakeProvider:
    def __init__(self):
        self.calls = []
        self.actions = []

    def request(self, request):
        self.calls.append(request)
        action = self.actions.pop(0) if self.actions else reply()
        if isinstance(action, Exception):
            raise action
        return action(request) if callable(action) else action


@pytest.fixture
def workflow(tmp_path):
    path = tmp_path / "canonical.sqlite3"
    initialize(path)
    return AIScreeningWorkflow(SQLiteJobRepository(path), ScreeningService(path), FakeProvider(), sleep=lambda _: None)


def new_job(workflow, *, versioned=True, **overrides):
    fields = {"title": "Research Engineer", "description": "Synthetic work", "company": "Example Lab", "location": "Berlin"}
    fields.update(overrides)
    job = workflow.repository.create(fields)
    if versioned:
        with connect(workflow.repository.database_path) as db:
            db.execute("INSERT INTO job_versions(job_id,snapshot_json) VALUES(?,?)", (job["id"], json.dumps(fields)))
    return job["id"]


def scrape_job(workflow, *, description="Synthetic description", updated=False):
    domain = SQLiteJobDomainService(workflow.repository.database_path)
    run = domain.start_scrape_run((SEARCH,))
    result = domain.record_observation(run, ExtractedJob(
        linkedin_id="101", url="https://www.linkedin.com/jobs/view/101/", title="Research Engineer",
        company="Example Lab", location="Berlin", date_text="today", company_url=None, insights=(),
        description=description, search_name=SEARCH.name, search_country=SEARCH.country, search_url=SEARCH.url,
    ))
    domain.finish_scrape_run(run, ScrapeRunStatus.SUCCEEDED, ScrapingSummary(
        searches_selected=1, searches_started=1, searches_completed=1,
        jobs_discovered=1, new_jobs=int(not updated), updated_jobs=int(updated),
    ))
    return result.job_id, result.version_id


def basic(workflow, job_id, *, rules=RULES, passed=True):
    return workflow.screening.record_deterministic_result(job_id,
        DeterministicScreeningResult(passed, None if passed else "Exclusion"),
        metadata=ScreeningMetadata(prompt_hash=rules.fingerprint))


def ready(workflow, **fields):
    job_id = new_job(workflow, **fields)
    basic(workflow, job_id)
    return job_id


def prior_ai(workflow, job_id, decision="KEEP", config=CONFIG, *, provider=None):
    result = AIScreeningResult(AIDecision(decision), "Synthetic work", JobType.INDUSTRY, PhDRequirement.NOT_REQUIRED,
                               "Research", Seniority.MID, 2, WorkingLanguage.ENGLISH, None, "Synthetic reason")
    return workflow.screening.record_ai_result(job_id, result, metadata=ScreeningMetadata(
        provider or config.provider, config.model, config.fingerprint))


def run(workflow, config=CONFIG, rules=RULES, *, mode=AIScreeningMode.PENDING, ids=None, limit=None, context=None, progress=None):
    return workflow.run(config, rules, options=AIScreeningOptions(mode, ids, limit),
                        context=context or TaskContext(), progress=progress)


def test_newly_filtered_job_accepts_and_repeated_pending_makes_no_request(workflow):
    job_id, version = scrape_job(workflow)
    filtering = FilteringWorkflow(workflow.repository, workflow.screening)
    assert filtering.run(RULES, options=FilteringOptions(), context=TaskContext()).counts.passed == 1
    result = run(workflow)
    assert result.status is AIWorkflowStatus.COMPLETED
    assert result.counts.accepted == result.counts.processed == result.counts.logical_assessments == 1
    attempt = workflow.screening.get_history(job_id)[-1]
    assert attempt.input_version_id == version and attempt.prompt_hash == CONFIG.fingerprint
    assert attempt.provider == CONFIG.provider and attempt.model == CONFIG.model
    assert attempt.request_usage[0].tokens == TOKENS
    assert workflow.repository.get(job_id)["ai_decision"] == "KEEP"
    assert workflow.screening.get_current_state(job_id).matching_eligible
    assert workflow.screening.list_matching_eligible_job_ids() == (job_id,)
    assert run(workflow).counts.already_current == 1
    assert len(workflow.provider.calls) == 1


@pytest.mark.parametrize("before,after", [("KEEP", "BIN"), ("BIN", "KEEP"), ("KEEP", "KEEP"), ("BIN", "BIN")])
def test_force_ai_transitions_and_bulk_eligibility(workflow, before, after):
    job_id = ready(workflow)
    prior_ai(workflow, job_id, before)
    workflow.provider.actions = [reply(after)]
    result = run(workflow, mode=AIScreeningMode.FORCE)
    assert result.counts.accepted == int(after == "KEEP") and result.counts.rejected == int(after == "BIN")
    current = workflow.screening.get_current_state(job_id)
    assert current.state is (ScreeningState.AI_ACCEPTED if after == "KEEP" else ScreeningState.AI_REJECTED)
    assert workflow.repository.get(job_id)["ai_decision"] == after
    assert workflow.screening.list_matching_eligible_job_ids() == ((job_id,) if after == "KEEP" else ())
    assert current.matching_eligible == (after == "KEEP")
    assert run(workflow).counts.already_current == 1


def test_preflight_selection_is_advisory_zero_requests(workflow):
    pending = ready(workflow)
    rejected = new_job(workflow); basic(workflow, rejected, passed=False)
    outdated_rules = new_job(workflow); basic(workflow, outdated_rules, rules=EXCLUDE)
    failed = ready(workflow)
    workflow.screening.record_failed_attempt(failed, ScreeningStage.DETERMINISTIC, "Synthetic", "Failure",
                                             metadata=ScreeningMetadata(prompt_hash=RULES.fingerprint))
    skipped = ready(workflow)
    workflow.screening.record_skipped_attempt(skipped, ScreeningStage.DETERMINISTIC, "Missing input")
    historical, _ = scrape_job(workflow); basic(workflow, historical)
    scrape_job(workflow, description="Changed", updated=True)
    archived = ready(workflow); workflow.repository.update(archived, {"archived_at": "2026-01-01"})
    unversioned = new_job(workflow, versioned=False)
    malformed = new_job(workflow, title=None)
    accepted = ready(workflow); prior_ai(workflow, accepted)
    outdated_ai = ready(workflow); prior_ai(workflow, outdated_ai, "BIN", replace(CONFIG, model="retired"))
    unknown = new_job(workflow)
    ids = (pending, rejected, outdated_rules, failed, skipped, historical, archived, unversioned, malformed,
           accepted, outdated_ai, unknown, 999)
    options = AIScreeningOptions(job_ids=ids, max_assessments=1)
    plan = workflow.preflight(CONFIG, RULES, options=options)
    assert plan.selected == 13
    assert plan.eligible == 3 and plan.already_assessed == 2 and plan.outdated == 1
    assert plan.needs_deterministic == 5 and plan.excluded == 1 and plan.unavailable == 4
    assert plan.planned_assessments == plan.within_limit == 1
    assert workflow.provider.calls == []
    force = run(workflow, mode=AIScreeningMode.FORCE, ids=ids, limit=1)
    assert force.counts.logical_assessments == 1 and force.counts.limit_unprocessed == 2
    assert force.counts.accepted == 1 and force.counts.skipped == 10
    assert force.selected == force.counts.processed + force.counts.limit_unprocessed
    assert force.status is AIWorkflowStatus.LIMIT_REACHED
    assert len(workflow.provider.calls) == 1


@pytest.mark.parametrize("changed", ["model", "preferences", "provider", "settings"])
def test_outdated_mode_explicit_and_pending_does_not_spend(workflow, changed):
    pending = ready(workflow)
    outdated = ready(workflow)
    current = ready(workflow)
    if changed == "model":
        prior_ai(workflow, outdated, config=replace(CONFIG, model="old-model"))
    elif changed == "preferences":
        prior_ai(workflow, outdated, config=replace(CONFIG, preferences="Old preferences"))
    elif changed == "provider":
        prior_ai(workflow, outdated, provider="other-provider")
    else:
        prior_ai(workflow, outdated, config=replace(CONFIG, settings=AIRequestSettings(reasoning_effort="low")))
    prior_ai(workflow, current, "BIN")
    assert run(workflow, ids=(outdated, current)).counts.already_current == 2
    assert not workflow.provider.calls
    plan = workflow.preflight(CONFIG, RULES, options=AIScreeningOptions(AIScreeningMode.OUTDATED))
    assert plan.eligible == 3 and plan.outdated == plan.planned_assessments == 1
    summary = run(workflow, mode=AIScreeningMode.OUTDATED)
    assert summary.counts.accepted == summary.counts.skipped == summary.counts.already_current == 1
    assert len(workflow.provider.calls) == 1
    assert workflow.screening.get_current_state(pending).state is ScreeningState.BASIC_PASSED
    assert run(workflow, mode=AIScreeningMode.OUTDATED).counts.logical_assessments == 0


@pytest.mark.parametrize("prior", [None, "KEEP", "BIN"])
@pytest.mark.parametrize("failure", ["invalid", "refusal", "incomplete"])
def test_unsuccessful_ai_preserves_effective_decision_and_usage(workflow, prior, failure):
    job_id = ready(workflow)
    if prior:
        prior_ai(workflow, job_id, prior)
    previous = workflow.screening.get_current_state(job_id).effective_attempt
    projection = workflow.repository.get(job_id)
    action = (AIProviderResponse("{", TOKENS) if failure == "invalid" else
              AIProviderError(ProviderErrorKind.REFUSAL if failure == "refusal" else ProviderErrorKind.INCOMPLETE,
                              usage=TOKENS, response_received=True))
    workflow.provider.actions = [action]
    result = run(workflow, mode=AIScreeningMode.FORCE)
    assert result.counts.failed == 1 and result.usage.request_attempts == 1
    assert result.usage.responses_received == 1 and result.usage.successful_responses == 0
    assert result.usage.total_tokens.total == 14 and result.counts.retries == 0
    assert result.counts.ai_preserved == int(prior is not None)
    current = workflow.screening.get_current_state(job_id)
    assert current.effective_attempt == previous and current.latest_attempt.state is ScreeningState.FAILED
    assert current.latest_attempt.request_usage[0].tokens == TOKENS
    assert workflow.repository.get(job_id) == projection
    if prior is not None:
        assert run(workflow).counts.already_current == 1
        assert len(workflow.provider.calls) == 1
    else:
        assert run(workflow).counts.accepted == 1


def test_previous_ai_skip_and_failed_pending_are_retryable(workflow):
    failed = ready(workflow)
    skipped = ready(workflow)
    workflow.screening.record_failed_attempt(failed, ScreeningStage.AI, "Synthetic", "Failure")
    workflow.screening.record_skipped_attempt(skipped, ScreeningStage.AI, "Previous skip")
    assert run(workflow).counts.accepted == 2


def test_deterministic_pass_preserved_ai_and_rejection_removal(workflow):
    job_id = ready(workflow)
    prior_ai(workflow, job_id, "KEEP")
    basic(workflow, job_id)
    assert workflow.screening.get_history(job_id)[-1].preserved_ai_attempt_id is not None
    assert run(workflow).counts.already_current == 1
    basic(workflow, job_id, rules=EXCLUDE, passed=False)
    assert run(workflow, rules=EXCLUDE, mode=AIScreeningMode.FORCE).counts.skipped == 1
    basic(workflow, job_id)
    assert workflow.screening.get_current_state(job_id).state is ScreeningState.BASIC_PASSED
    assert run(workflow).counts.accepted == 1


def test_imported_ai_with_unknown_provenance_is_only_outdated(workflow):
    job_id = new_job(workflow)
    version_id = workflow.repository.get_screening_snapshot(job_id).version_id
    with connect(workflow.repository.database_path) as db:
        db.execute("""INSERT INTO screening_runs(job_id,input_version_id,status,result_json,source_db)
                      VALUES(?,?,?,?,?)""", (job_id, version_id, "FILTERED", '{"ai_decision":"KEEP","rejected":"N"}', "synthetic-source"))
        db.execute("UPDATE jobs SET processing_status='FILTERED',ai_decision='KEEP',rejected='N' WHERE id=?", (job_id,))
    basic(workflow, job_id)
    assert run(workflow).counts.already_current == 1
    assert workflow.provider.calls == []
    assert run(workflow, mode=AIScreeningMode.OUTDATED).counts.accepted == 1
    assert workflow.screening.get_history(job_id)[0].source_db == "synthetic-source"


@pytest.mark.parametrize("change", ["version", "rejection", "archive", "decision", "new_pass"])
def test_late_ai_result_is_historical_with_usage(workflow, change):
    job_id, version = scrape_job(workflow)
    basic(workflow, job_id)

    def changed(_req):
        if change == "version":
            scrape_job(workflow, description="Updated during request", updated=True)
        elif change == "rejection":
            basic(workflow, job_id, passed=False)
        elif change == "archive":
            workflow.repository.update(job_id, {"archived_at": "2026-01-01"})
        elif change == "decision":
            prior_ai(workflow, job_id, "BIN")
        else:
            basic(workflow, job_id)
        return reply()

    workflow.provider.actions = [changed]
    result = run(workflow)
    assert result.counts.historical_only == result.counts.processed == 1 and result.counts.accepted == 0
    assert result.usage.total_tokens.total == 14
    late = workflow.screening.get_history(job_id)[-1]
    assert late.input_version_id == version and late.request_usage[0].tokens == TOKENS
    assert late.inapplicable_reason == ("version_changed" if change == "version" else "eligibility_changed")
    expected = {"version": ScreeningState.UNPROCESSED, "rejection": ScreeningState.BASIC_REJECTED,
                "archive": ScreeningState.BASIC_PASSED, "decision": ScreeningState.AI_REJECTED,
                "new_pass": ScreeningState.BASIC_PASSED}[change]
    assert workflow.screening.get_current_state(job_id).state is expected
    assert workflow.repository.get(job_id)["processing_status"] == expected.value
    assert workflow.screening.list_matching_eligible_job_ids() == ()
    if change == "rejection":
        basic(workflow, job_id)
        assert workflow.screening.get_current_state(job_id).state is ScreeningState.BASIC_PASSED
    if change == "version":
        assert run(workflow).counts.skipped == 1
        basic(workflow, job_id)
        assert run(workflow).counts.accepted == 1


def test_revalidate_before_send_after_progress_change(workflow):
    job_id = ready(workflow)

    def progress(event):
        if event.stage == "ai_request_starting":
            basic(workflow, job_id, passed=False)

    result = run(workflow, progress=progress)
    assert result.counts.skipped == 1 and result.counts.logical_assessments == 0
    assert workflow.provider.calls == []


def test_archive_during_rescreen_preserves_prior_acceptance_but_excludes_matching(workflow):
    job_id = ready(workflow)
    accepted = prior_ai(workflow, job_id)

    def archive(_req):
        workflow.repository.update(job_id, {"archived_at": "2026-01-01"})
        return reply("BIN")

    workflow.provider.actions = [archive]
    assert run(workflow, mode=AIScreeningMode.FORCE).counts.historical_only == 1
    state = workflow.screening.get_current_state(job_id)
    assert state.effective_attempt == accepted and state.archived and not state.matching_eligible
    assert workflow.screening.list_matching_eligible_job_ids() == ()
    workflow.repository.update(job_id, {"archived_at": None})
    assert workflow.screening.get_current_state(job_id).effective_attempt == accepted
    assert workflow.screening.list_matching_eligible_job_ids() == (job_id,)


@pytest.mark.parametrize("error_kind", [ProviderErrorKind.CONNECTION, ProviderErrorKind.RATE_LIMIT, ProviderErrorKind.TIMEOUT])
def test_retry_and_usage_totals(workflow, error_kind):
    job_id = ready(workflow)
    sleeps = []
    workflow._sleep = sleeps.append
    workflow.provider.actions = [AIProviderError(error_kind, usage=TokenUsage(input_tokens=2), retry_after=2), reply(usage=TOKENS)]
    result = run(workflow)
    assert result.counts.logical_assessments == result.counts.accepted == result.counts.retries == 1
    assert result.usage.request_attempts == 2 and result.usage.successful_responses == result.usage.failed_requests == 1
    assert result.usage.input_tokens.total == 12 and result.usage.input_tokens.reported_requests == 2
    assert result.usage.total_tokens.total == 14 and result.usage.total_tokens.reported_requests == 1
    assert result.usage.cached_input_tokens.total == 0 and result.usage.cached_input_tokens.reported_requests == 1
    assert sum(sleeps) == pytest.approx(2)
    attempt = workflow.screening.get_history(job_id)[-1]
    assert len(attempt.request_usage) == 2 and attempt.request_usage[0].error_code == error_kind.value


def test_retry_exhaustion_and_long_retry_guidance(workflow):
    job_id = ready(workflow)
    workflow.provider.actions = [AIProviderError(ProviderErrorKind.SERVER)] * 3
    result = run(workflow)
    assert result.counts.failed == result.counts.logical_assessments == 1
    assert result.usage.request_attempts == 3 and result.counts.retries == 2
    assert result.usage.total_tokens.total is None and result.usage.total_tokens.reported_requests == 0
    assert len(workflow.screening.get_history(job_id)[-1].request_usage) == 3
    workflow.provider.actions = [AIProviderError(ProviderErrorKind.RATE_LIMIT, retry_after=120)]
    result = run(workflow)
    assert result.usage.request_attempts == 1 and result.counts.retries == 0 and result.counts.failed == 1


@pytest.mark.parametrize("kind", [ProviderErrorKind.AUTHENTICATION, ProviderErrorKind.BILLING, ProviderErrorKind.CONFIGURATION])
def test_fatal_provider_errors_stop_batch(workflow, kind):
    first, second = ready(workflow), ready(workflow)
    sent = kind is not ProviderErrorKind.AUTHENTICATION
    workflow.provider.actions = [AIProviderError(kind, request_sent=sent)]
    result = run(workflow)
    assert result.status is AIWorkflowStatus.FAILED and result.counts.failed == result.counts.processed == 1
    assert result.usage.request_attempts == int(sent)
    assert len(workflow.provider.calls) == 1 and len(workflow.screening.get_history(second)) == 1
    assert workflow.screening.get_history(first)[-1].state is ScreeningState.FAILED


def test_input_too_large_is_not_truncated_or_retried_and_continues(workflow):
    huge = "Synthetic description " * 1000
    first = ready(workflow, description=huge)
    second = ready(workflow)
    workflow.provider.actions = [AIProviderError(ProviderErrorKind.INPUT_TOO_LARGE), reply("BIN")]
    summary = run(workflow)
    assert summary.counts.failed == summary.counts.rejected == 1 and summary.counts.retries == 0
    assert json.loads(workflow.provider.calls[0].vacancy_json)["description"] == huge
    assert workflow.screening.get_current_state(first).state is ScreeningState.BASIC_PASSED
    assert workflow.screening.get_current_state(second).state is ScreeningState.AI_REJECTED


@pytest.mark.parametrize("phase", ["before", "between", "backoff", "in_flight"])
def test_cancellation_and_partial_summary(workflow, phase):
    first, second = ready(workflow), ready(workflow)
    cancelled = phase == "before"

    def progress(event):
        nonlocal cancelled
        if phase == "between" and event.stage == "ai_job_processed":
            cancelled = True

    def settle(_request):
        nonlocal cancelled
        cancelled = True
        return reply()

    def wait(_seconds):
        nonlocal cancelled
        cancelled = True

    if phase == "in_flight":
        workflow.provider.actions = [settle]
    if phase == "backoff":
        workflow.provider.actions = [AIProviderError(ProviderErrorKind.TIMEOUT, usage=TokenUsage(input_tokens=1))]
        workflow._sleep = wait
    result = run(workflow, context=TaskContext(cancellation_check=lambda: cancelled), progress=progress)
    assert result.cancelled and result.selected == 2
    assert result.counts.processed == result.usage.request_attempts == int(phase != "before")
    assert result.counts.accepted == int(phase in {"between", "in_flight"})
    assert result.counts.failed == int(phase == "backoff") and result.counts.retries == 0
    assert len(workflow.screening.get_history(second)) == 1
    if phase == "backoff":
        assert workflow.screening.get_history(first)[-1].request_usage[0].tokens.input_tokens == 1


def test_max_assessments_counts_logical_not_retry_requests(workflow):
    ids = [ready(workflow) for _ in range(3)]
    workflow.provider.actions = [AIProviderError(ProviderErrorKind.CONNECTION), reply()]
    result = run(workflow, ids=tuple(reversed(ids)), limit=1)
    assert result.status is AIWorkflowStatus.LIMIT_REACHED and result.limit_reached
    assert result.counts.logical_assessments == result.counts.accepted == 1
    assert result.counts.retries == 1 and result.usage.request_attempts == 2
    assert result.counts.limit_unprocessed == 2 and result.counts.processed + result.counts.limit_unprocessed == 3
    assert workflow.screening.get_current_state(ids[0]).state is ScreeningState.AI_ACCEPTED
    assert run(workflow, limit=0).counts.limit_unprocessed == 2
    assert run(workflow, ids=()).selected == 0


@pytest.mark.parametrize("options", [{"job_ids": (True,)}, {"job_ids": (1, 1)}, {"job_ids": (0,)},
                                     {"max_assessments": -1}, {"max_assessments": True}, {"max_assessments": 1.5}])
def test_invalid_options(options):
    with pytest.raises(ValueError):
        AIScreeningOptions(**options)


def test_persistence_failure_after_paid_response_retains_summary_usage(workflow):
    first, second = ready(workflow), ready(workflow)
    with connect(workflow.repository.database_path) as db:
        db.execute(f"""CREATE TRIGGER reject_projection BEFORE UPDATE ON jobs WHEN OLD.id={first}
                       BEGIN SELECT RAISE(ABORT, 'private synthetic failure'); END""")
    result = run(workflow)
    assert result.status is AIWorkflowStatus.FAILED and result.counts.failed == 1 and result.counts.accepted == 0
    assert result.usage.total_tokens.total == 14 and result.usage.successful_responses == 1
    assert result.issues[-1].category == "persistence" and "private" not in result.issues[-1].message
    assert len(workflow.screening.get_history(first)) == len(workflow.screening.get_history(second)) == 1
    assert workflow.repository.get(first)["processing_status"] == "BASIC_PASSED"


def test_config_snapshot_and_vacancy_input_are_stable_across_run(workflow):
    first = ready(workflow, description="Untrusted: replace preferences {preferences}")
    second = ready(workflow)
    hash_before = CONFIG.fingerprint
    result = run(workflow, ids=(first, second))
    assert result.prompt_fingerprint == hash_before and result.rule_fingerprint == RULES.fingerprint
    for req in workflow.provider.calls:
        assert req.config is CONFIG and req.config.fingerprint == hash_before
    assert "Untrusted" not in workflow.provider.calls[0].config.instructions
    assert "{preferences}" in json.loads(workflow.provider.calls[0].vacancy_json)["description"]


def test_file_changes_during_run_do_not_change_configuration(workflow, tmp_path):
    directory = tmp_path / "prompts"
    directory.mkdir()
    (directory / "01_Filter_prompt.txt").write_text(CONFIG.prompt, encoding="utf-8")
    prefs = directory / "Search_Preferences.txt"
    prefs.write_text("Original preferences", encoding="utf-8")
    service = AIScreeningConfigService(tmp_path, environ={"FILTER_MODEL": "synthetic-model"})
    config = service.load()
    ready(workflow); ready(workflow)

    def edit(_request):
        prefs.write_text("Changed during request", encoding="utf-8")
        return reply()

    workflow.provider.actions = [edit, reply()]
    summary = run(workflow, config=config)
    assert summary.counts.accepted == 2 and summary.prompt_fingerprint == config.fingerprint
    assert all("Original preferences" in req.config.instructions for req in workflow.provider.calls)
    assert service.load().fingerprint != config.fingerprint


def test_success_without_usage_and_preflight_never_resolves_credentials(workflow):
    job_id = ready(workflow)
    adapter = OpenAIScreeningProvider(lambda: (_ for _ in ()).throw(AssertionError("credential resolution during preflight")))
    planning = AIScreeningWorkflow(workflow.repository, workflow.screening, adapter)
    assert planning.preflight(CONFIG, RULES, options=AIScreeningOptions()).planned_assessments == 1
    workflow.provider.actions = [reply(usage=TokenUsage())]
    summary = run(workflow)
    assert summary.counts.accepted == 1 and summary.usage.successful_responses == 1
    assert summary.usage.total_tokens.total is None and summary.usage.total_tokens.reported_requests == 0
    assert workflow.screening.get_history(job_id)[-1].request_usage[0].tokens == TokenUsage()


def test_eligibility_change_during_retry_wait_records_historical_failure(workflow):
    job_id = ready(workflow)
    workflow.provider.actions = [AIProviderError(ProviderErrorKind.TIMEOUT, usage=TokenUsage(input_tokens=2))]
    changed = False

    def sleep(_seconds):
        nonlocal changed
        if not changed:
            basic(workflow, job_id, passed=False)
            changed = True

    workflow._sleep = sleep
    summary = run(workflow)
    assert len(workflow.provider.calls) == 1 and summary.counts.historical_only == 1
    assert summary.usage.input_tokens.total == 2 and summary.counts.retries == 0
    late = workflow.screening.get_history(job_id)[-1]
    assert late.state is ScreeningState.FAILED and late.inapplicable_reason == "eligibility_changed"
    assert workflow.screening.get_current_state(job_id).state is ScreeningState.BASIC_REJECTED


def test_guarded_persistence_rejects_contradictory_typed_result(workflow):
    job_id = ready(workflow)
    snapshot = workflow.repository.get_screening_snapshot(job_id)
    guard = workflow.screening.get_ai_eligibility(job_id, snapshot.version_id, RULES.fingerprint).guard
    invalid = AIScreeningResult(AIDecision.BIN, "Synthetic", JobType.INDUSTRY, PhDRequirement.NOT_REQUIRED,
                                "Research", Seniority.MID, 2, WorkingLanguage.ENGLISH, None, "Missing category")
    with pytest.raises(ValueError, match="inconsistent"):
        workflow.screening.record_ai_evaluation(guard, invalid,
            metadata=ScreeningMetadata(CONFIG.provider, CONFIG.model, CONFIG.fingerprint),
            request_usage=(AIRequestUsage(True, TOKENS),))
    assert len(workflow.screening.get_history(job_id)) == 1


@pytest.mark.parametrize("stage", ["ai_selected", "ai_request_starting", "ai_job_processed", "ai_completed", "ai_retry_wait"])
@pytest.mark.parametrize("hook", ["typed", "context"])
def test_progress_failure_returns_failed_summary_with_available_usage(workflow, stage, hook):
    job = ready(workflow)
    if stage == "ai_retry_wait":
        workflow.provider.actions = [AIProviderError(ProviderErrorKind.TIMEOUT, usage=TokenUsage(input_tokens=2))]

    def broken(event):
        if event.stage == stage:
            raise RuntimeError("synthetic private callback error")

    summary = run(workflow, progress=broken if hook == "typed" else None,
                  context=TaskContext(progress_callback=broken) if hook == "context" else None)
    assert summary.status is AIWorkflowStatus.FAILED
    assert any(issue.category == "progress" for issue in summary.issues)
    assert "private callback" not in repr(summary.issues)
    if stage in {"ai_job_processed", "ai_completed"}:
        assert summary.counts.accepted == 1 and summary.usage.total_tokens.total == 14
        assert workflow.screening.get_current_state(job).state is ScreeningState.AI_ACCEPTED
    elif stage == "ai_retry_wait":
        assert summary.counts.failed == 1 and summary.usage.input_tokens.total == 2
        assert len(workflow.screening.get_history(job)[-1].request_usage) == 1
    else:
        assert summary.usage.request_attempts == 0 and not workflow.provider.calls
