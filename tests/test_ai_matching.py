from __future__ import annotations

from contextlib import contextmanager, closing
from dataclasses import replace
import json
import sqlite3

import pytest

from jobtool.data import connect, initialize, import_sources, _read_source
from jobtool.services import matching as matching_module
from jobtool.services.ai_matching import MatchingExecutionOptions, MatchingMode, MatchingWorkflow
from jobtool.services.ai_provider import AIProviderError, AIProviderResponse, ProviderErrorKind
from jobtool.services.ai_screening_config import AIRequestSettings
from jobtool.services.ai_usage import TokenUsage
from jobtool.services.ai_workflow_common import AIWorkflowStatus
from jobtool.services.contracts import TaskCancelled, TaskContext
from jobtool.services.filter_config import FilterRuleSet
from jobtool.services.matching import MatchingFailure, MatchingService, MatchingStatus
from jobtool.services.screening import (
    AIDecision, BinReason, DeterministicScreeningResult, ScreeningMetadata, ScreeningStage,
)
from jobtool.services.tasks import TaskState
from test_ai_matching_provider import config, payload
from test_matching_service import result
from test_screening_service import add_scraped_job, make_ai_result, update_scraped_job
from test_data import legacy
from test_candidate_evidence import write


RULES = FilterRuleSet()
TOKENS = TokenUsage(12, 4, 16, 0, 3)


def pass_basic(service, job, rules=RULES):
    return service.screening.record_deterministic_result(job, DeterministicScreeningResult(True),
                                                           metadata=ScreeningMetadata(prompt_hash=rules.fingerprint))


def accept(service, job, rules=RULES):
    pass_basic(service, job, rules)
    return service.screening.record_ai_result(job, make_ai_result(), metadata=ScreeningMetadata("fake", "model", "prompt"))


def success(score=82, usage=TOKENS):
    return AIProviderResponse(json.dumps(payload(score)), usage)


class FakeProvider:
    def __init__(self, actions=()):
        self.actions = list(actions)
        self.requests = []
        self.closed = 0
        self.created = 0
        self.close_error = False

    def factory(self):
        self.created += 1
        return self

    def request(self, request):
        self.requests.append(request)
        action = self.actions.pop(0) if self.actions else success()
        if isinstance(action, Exception):
            raise action
        return action(request) if callable(action) else action

    def close(self):
        self.closed += 1
        if self.close_error:
            raise RuntimeError("private cleanup detail")


@pytest.fixture
def env(tmp_path):
    path = tmp_path / "canonical.db"
    initialize(path)
    service = MatchingService(path)
    first, _ = add_scraped_job(path, "101")
    second, _ = add_scraped_job(path, "102", description="Second synthetic job")
    accept(service, first)
    accept(service, second)
    snapshot = config(tmp_path, settings=AIRequestSettings(initial_backoff_seconds=0.1, max_backoff_seconds=1))
    provider = FakeProvider()
    workflow = MatchingWorkflow(service, provider.factory, sleep=lambda _: None)
    return path, service, snapshot, provider, workflow, first, second


def plan(env, mode=MatchingMode.PENDING, ids=None, limit=None, context=None, snapshot=None):
    _, _, original, _, workflow, _, _ = env
    return workflow.preflight(snapshot or original, RULES, options=MatchingExecutionOptions(mode, ids, limit), context=context)


def run(env, approved=None, context=None, progress=None):
    return env[4].run(approved or plan(env), context=context or TaskContext(), progress=progress)


def current(env, job):
    return env[1].get_current_state(job, rule_fingerprint=RULES.fingerprint, provenance=env[2].provenance)


def record_match(env, job, snapshot=None, score=82):
    service = env[1]
    guard = service.capture_guard(job, rule_fingerprint=RULES.fingerprint, provenance=(snapshot or env[2]).provenance)
    return service.record_success(guard, result(score)).attempt


@pytest.mark.parametrize("kwargs", [
    {"job_ids": (True,)}, {"job_ids": (0,)}, {"job_ids": (1, 1)}, {"job_ids": ("1",)},
    {"max_assessments": True}, {"max_assessments": -1}, {"max_assessments": 1.5}, {"mode": "force"},
])
def test_execution_options_validation(kwargs):
    with pytest.raises((TypeError, ValueError)):
        MatchingExecutionOptions(**kwargs)


def test_read_only_preflight_and_frozen_scope(env):
    path, service, snapshot, provider, workflow, first, second = env
    with connect(path) as db:
        before = tuple(tuple(row) for row in db.execute("SELECT * FROM jobs ORDER BY id"))
    approved = plan(env, ids=(second, first, 99999), limit=1)
    assert approved.job_ids == (first, second, 99999)
    counts = approved.preflight
    assert (counts.selected, counts.general_eligible, counts.ready, counts.unmatched) == (3, 2, 2, 2)
    assert (counts.eligible_for_mode, counts.planned_assessments, counts.limit_excluded, counts.invocation_ceiling) == (2, 1, 1, 3)
    assert counts.unavailable == 1
    assert not provider.created and not provider.requests and not service.get_history(first)
    with connect(path) as db:
        assert tuple(tuple(row) for row in db.execute("SELECT * FROM jobs ORDER BY id")) == before
    new, _ = add_scraped_job(path, "103")
    accept(service, new)
    summary = run(env, approved)
    assert summary.status is AIWorkflowStatus.LIMIT_REACHED
    assert summary.counts.logical_assessments == summary.counts.provider_invocations == 1
    assert summary.counts.applicable_successful == summary.counts.persisted_assessments == 1
    assert summary.counts.limit_excluded == summary.unprocessed == 1
    assert summary.counts.skipped == 1 and summary.counts.processed == 2
    assert provider.created == provider.closed == 1 and not service.get_history(new)
    assert summary.task_outcome().state is TaskState.SUCCEEDED


@pytest.mark.parametrize("ids,limit,status", [((), None, AIWorkflowStatus.COMPLETED),
                                             (None, 0, AIWorkflowStatus.LIMIT_REACHED)])
def test_zero_and_empty_make_no_provider_requests(env, ids, limit, status):
    approved = plan(env, ids=ids, limit=limit)
    summary = run(env, approved)
    assert approved.preflight.invocation_ceiling == 0
    assert summary.status is status and summary.counts.logical_assessments == 0
    assert env[3].created == env[3].closed == 0 and not env[3].requests


def test_modes_and_freshness_preserve_assessments(env):
    _, service, snapshot, provider, _, first, second = env
    old = record_match(env, first, replace(snapshot, response_contract_version=1))
    assert plan(env).preflight.existing_native == 1 and plan(env).preflight.outdated_configuration == 1
    assert plan(env).preflight.planned_assessments == 1
    assert plan(env, MatchingMode.OUTDATED).preflight.planned_assessments == 1
    assert plan(env, MatchingMode.FORCE).preflight.planned_assessments == 2
    summary = run(env, plan(env, MatchingMode.OUTDATED))
    assert summary.counts.applicable_successful == 1 and summary.counts.skipped == 1
    assert current(env, first).effective_assessment != old and service.get_history(first)[0] == old
    assert not service.get_history(second)
    summary = run(env, plan(env))
    assert summary.counts.applicable_successful == summary.counts.already_current == 1
    assert len(provider.requests) == 2


def test_multiple_outdated_dimensions(env):
    _, service, snapshot, _, _, first, _ = env
    new_doc = replace(snapshot.evidence.documents[0], text="Changed synthetic evidence.")
    new_report = replace(snapshot.evidence.reports[0], character_count=len(new_doc.text))
    evidence = replace(snapshot.evidence, documents=(new_doc,), reports=(new_report, *snapshot.evidence.reports[1:]))
    old = replace(snapshot, evidence=evidence, applicant_guidance="Synthetic guidance", model="old-synthetic-model")
    record_match(env, first, old)
    counts = plan(env, MatchingMode.OUTDATED).preflight
    assert counts.outdated_native == counts.outdated_evidence == counts.outdated_instructions == counts.outdated_configuration == 1
    assert counts.planned_assessments == 1


def test_paid_readiness_primary_blocks_and_overlapping_counts(env):
    path, service, _, _, _, first, second = env
    service.screening.record_deterministic_result(first, DeterministicScreeningResult(False, "Excluded"))
    service.screening.record_ai_result(second, make_ai_result(AIDecision.BIN, bin_reason=BinReason.OTHER),
                                       metadata=ScreeningMetadata("fake", "model", "prompt"))
    missing, _ = add_scraped_job(path, "103")
    outdated, _ = add_scraped_job(path, "104")
    accept(service, outdated, FilterRuleSet(title=(("other", "Other"),)))
    failed, _ = add_scraped_job(path, "105")
    accept(service, failed)
    service.screening.record_failed_attempt(failed, ScreeningStage.DETERMINISTIC, "synthetic", "Test failure")
    archived, _ = add_scraped_job(path, "106")
    accept(service, archived)
    with connect(path) as db:
        db.execute("UPDATE jobs SET archived_at='2025-01-01' WHERE id=?", (archived,))
    approved = plan(env, MatchingMode.FORCE, ids=(first, second, missing, outdated, failed, archived, 9999))
    p = approved.preflight
    assert (p.selected, p.ready, p.excluded, p.unavailable, p.needs_ai_screening, p.needs_deterministic) == (7, 0, 2, 2, 1, 3)
    assert run(env, approved).counts.provider_invocations == 0
    assert archived not in plan(env).job_ids


def test_limit_skips_pre_request_changes_without_consuming_slot(env):
    path, service, _, provider, _, first, second = env
    approved = plan(env, limit=1)
    with connect(path) as db:
        db.execute("UPDATE jobs SET archived_at='2026-01-01' WHERE id=?", (first,))
    summary = run(env, approved)
    assert summary.counts.logical_assessments == summary.counts.applicable_successful == summary.counts.skipped == 1
    assert summary.status is AIWorkflowStatus.COMPLETED
    assert len(provider.requests) == 1 and current(env, second).effective_score == 82


def test_mode_revalidated_after_preflight(env):
    _, _, _, provider, _, first, second = env
    approved = plan(env)
    record_match(env, first)
    summary = run(env, approved)
    assert summary.counts.already_current == summary.counts.applicable_successful == 1
    assert len(provider.requests) == 1 and current(env, second).effective_score == 82


def test_preflight_cancellation_before_bulk_and_during_selection(env):
    with pytest.raises(TaskCancelled):
        plan(env, context=TaskContext(cancellation_check=lambda: True))
    cancelled = False
    def progress(event):
        nonlocal cancelled
        cancelled = True
    with pytest.raises(TaskCancelled):
        plan(env, context=TaskContext(progress_callback=progress, cancellation_check=lambda: cancelled))
    assert env[3].created == 0


@pytest.mark.parametrize("kind", [ProviderErrorKind.CONNECTION, ProviderErrorKind.TIMEOUT,
                                  ProviderErrorKind.RATE_LIMIT, ProviderErrorKind.SERVER])
def test_retries_preserve_ordered_usage_and_logical_limit(env, kind):
    provider = env[3]
    provider.actions = [AIProviderError(kind, usage=TokenUsage(input_tokens=2), response_received=True), success()]
    summary = run(env, plan(env, limit=1))
    assert summary.counts.logical_assessments == 1 and summary.counts.provider_invocations == 2
    assert summary.counts.retries == 1 and summary.counts.limit_excluded == 1
    assert summary.usage.request_attempts == 2 and summary.usage.responses_received == 2
    assert summary.usage.successful_responses == 1 and summary.usage.failed_requests == 1
    assert summary.usage.input_tokens.total == 14 and summary.usage.total_tokens.reported_requests == 1
    attempt = env[1].get_history(env[5])[0]
    assert [record.error_code for record in attempt.request_usage] == [kind.value, None]
    assert attempt.request_usage[1].tokens == TOKENS


@pytest.mark.parametrize("error,expected", [
    (AIProviderError(ProviderErrorKind.SERVER, retry_after=10), 1),
    (AIProviderError(ProviderErrorKind.RATE_LIMIT, retry_allowed=False), 1),
    (AIProviderError(ProviderErrorKind.TIMEOUT), 3),
])
def test_decline_excessive_or_forbidden_retry_and_exhaustion(env, error, expected):
    env[3].actions = [error] * expected
    summary = run(env, plan(env, limit=1))
    assert summary.counts.provider_invocations == expected and summary.counts.retries == expected - 1
    assert summary.counts.failed == summary.counts.logical_assessments == 1
    assert summary.counts.limit_excluded == 1 and len(env[1].get_history(env[5])[0].request_usage) == expected


def test_provider_retry_guidance_is_respected(env):
    sleeps = []
    provider = env[3]
    provider.actions = [AIProviderError(ProviderErrorKind.RATE_LIMIT, retry_after=0.4), success()]
    workflow = MatchingWorkflow(env[1], provider.factory, sleep=sleeps.append)
    summary = workflow.run(plan(env, limit=1), context=TaskContext())
    assert summary.counts.retries == 1 and sum(sleeps) == pytest.approx(0.4)


@pytest.mark.parametrize("kind", [ProviderErrorKind.AUTHENTICATION, ProviderErrorKind.BILLING, ProviderErrorKind.CONFIGURATION])
@pytest.mark.parametrize("sent", [False, True])
def test_fatal_failure_stops_and_accounts_for_invocation(env, kind, sent):
    env[3].actions = [AIProviderError(kind, request_sent=sent)]
    summary = run(env)
    assert summary.status is AIWorkflowStatus.FAILED
    assert summary.counts.logical_assessments == summary.counts.provider_invocations == summary.counts.failed == 1
    assert summary.usage.request_attempts == int(sent)
    assert env[3].closed == 1 and not env[1].get_history(env[6])
    assert summary.task_outcome().state is TaskState.FAILED


@pytest.mark.parametrize("failure", [
    AIProviderError(ProviderErrorKind.REFUSAL, usage=TOKENS, response_received=True),
    AIProviderError(ProviderErrorKind.INCOMPLETE, usage=TOKENS, response_received=True),
    AIProviderError(ProviderErrorKind.INPUT_TOO_LARGE),
    AIProviderError(ProviderErrorKind.REQUEST_FAILED),
    AIProviderResponse("private malformed data", TOKENS),
])
def test_individual_failure_continues_and_valid_zero_not_retried(env, failure):
    env[3].actions = [failure, success(0)]
    summary = run(env)
    assert summary.status is AIWorkflowStatus.COMPLETED
    assert summary.counts.failed == summary.counts.applicable_successful == 1
    assert summary.counts.provider_invocations == 2 and summary.counts.retries == 0
    assert current(env, env[6]).effective_score == 0
    assert "private malformed data" not in repr(summary)


def test_failed_reassessment_retains_success(env):
    original = record_match(env, env[5])
    env[3].actions = [AIProviderError(ProviderErrorKind.REFUSAL)]
    summary = run(env, plan(env, MatchingMode.FORCE, ids=(env[5],)))
    assert summary.counts.failed == 1
    assert current(env, env[5]).effective_assessment == original
    assert len(env[1].get_history(env[5])) == 2


@pytest.mark.parametrize("change", ["version", "archive", "screening", "deterministic", "native"])
@pytest.mark.parametrize("when", ["before_request", "during_request", "before_retry"])
def test_guard_changes_before_during_and_between_requests(env, change, when):
    path, service, snapshot, provider, _, job, _ = env
    approved = plan(env, ids=(job,))
    changed = False

    def mutate():
        nonlocal changed
        if changed:
            return
        changed = True
        if change == "version":
            update_scraped_job(path)
        elif change == "archive":
            with connect(path) as db:
                db.execute("UPDATE jobs SET archived_at='2025-01-01' WHERE id=?", (job,))
        elif change == "screening":
            service.screening.record_ai_result(job, make_ai_result(AIDecision.BIN, bin_reason=BinReason.OTHER),
                                               metadata=ScreeningMetadata("fake", "model", "prompt"))
        elif change == "deterministic":
            pass_basic(service, job)
        else:
            record_match(env, job, score=91)

    def progress(event):
        if when == "before_request" and event.stage == "matching_request_starting":
            mutate()

    def during(request):
        # A separate write transaction must be possible during the paid call.
        mutate()
        return success()

    if when == "during_request":
        provider.actions = [during]
    elif when == "before_retry":
        provider.actions = [AIProviderError(ProviderErrorKind.TIMEOUT, usage=TOKENS)]
    workflow = MatchingWorkflow(service, provider.factory, sleep=lambda _: mutate() if when == "before_retry" else None)
    summary = workflow.run(approved, context=TaskContext(), progress=progress)
    assert changed
    if when == "before_request":
        assert summary.counts.provider_invocations == 0 and summary.usage.request_attempts == 0
        assert not provider.created
    else:
        assert summary.counts.provider_invocations == 1 and summary.counts.retries == 0
        attempt = service.get_history(job)[-1]
        assert attempt.superseded and attempt.provenance == snapshot.provenance
        assert attempt.status is (MatchingStatus.SUPERSEDED_SUCCEEDED if when == "during_request" else MatchingStatus.SUPERSEDED_FAILED)
        assert attempt.request_usage[0].tokens == TOKENS
        assert summary.counts.superseded_successful == int(when == "during_request")
        assert summary.counts.superseded_failed == int(when == "before_retry")
        assert provider.closed == 1
    if change == "native":
        assert current(env, job).effective_score == 91
    else:
        assert current(env, job).effective_score is None


@pytest.mark.parametrize("phase", ["before", "before_request", "backoff", "in_flight", "between"])
def test_cooperative_cancellation_and_completed_paid_response(env, phase):
    _, service, _, provider, _, first, second = env
    cancelled = phase == "before"

    def stop():
        nonlocal cancelled
        cancelled = True

    def progress(event):
        if phase == "before_request" and event.stage == "matching_request_starting":
            stop()
        if phase == "between" and event.stage == "matching_job_processed":
            stop()

    def in_flight(_):
        stop()
        return success()

    if phase == "in_flight":
        provider.actions = [in_flight]
    elif phase == "backoff":
        provider.actions = [AIProviderError(ProviderErrorKind.TIMEOUT, usage=TOKENS)]
    workflow = MatchingWorkflow(service, provider.factory, sleep=lambda _: stop() if phase == "backoff" else None)
    summary = workflow.run(plan(env), context=TaskContext(cancellation_check=lambda: cancelled), progress=progress)
    assert summary.status is AIWorkflowStatus.CANCELLED
    assert summary.task_outcome().state is TaskState.CANCELLED
    if phase in {"before", "before_request"}:
        assert summary.counts.provider_invocations == provider.created == provider.closed == 0
        assert summary.unprocessed == 2
    else:
        assert summary.counts.provider_invocations == provider.closed == 1
        assert summary.usage.total_tokens.total == 16 and summary.unprocessed == 1
        assert service.get_history(first)
        assert summary.counts.applicable_successful == int(phase != "backoff")
        assert summary.counts.failed == int(phase == "backoff")
    assert not service.get_history(second)


def test_cancellation_during_final_paid_response_is_completed(env):
    cancelled = False
    def complete(_):
        nonlocal cancelled
        cancelled = True
        return success()
    env[3].actions = [complete]
    summary = run(env, plan(env, ids=(env[5],)), context=TaskContext(cancellation_check=lambda: cancelled))
    assert summary.status is AIWorkflowStatus.COMPLETED
    assert summary.counts.applicable_successful == 1 and summary.unprocessed == 0


@pytest.mark.parametrize("phase", ["matching_selected", "matching_request_starting", "matching_retry_wait",
                                  "matching_job_processed", "matching_completed"])
@pytest.mark.parametrize("callback_type", ["context", "typed"])
def test_callback_failures_retain_partial_usage_and_cleanup(env, phase, callback_type):
    _, service, _, provider, _, first, _ = env
    if phase == "matching_retry_wait":
        provider.actions = [AIProviderError(ProviderErrorKind.TIMEOUT, usage=TOKENS)]
    events = []

    def callback(event):
        events.append(event)
        if event.stage == phase:
            raise RuntimeError("private presentation failure")

    context = TaskContext(progress_callback=callback) if callback_type == "context" else TaskContext()
    approved = plan(env, ids=(first,)) if phase == "matching_completed" else plan(env)
    summary = run(env, approved, context, callback if callback_type == "typed" else None)
    assert summary.status is AIWorkflowStatus.FAILED
    assert "private presentation failure" not in repr(summary)
    assert any(issue.category == "progress" for issue in summary.issues)
    if phase in {"matching_selected", "matching_request_starting"}:
        assert provider.created == summary.counts.provider_invocations == 0
    else:
        assert provider.created == provider.closed == summary.counts.provider_invocations == 1
        assert summary.usage.total_tokens.total == 16
        assert len(service.get_history(first)) == 1
        assert summary.counts.persisted_assessments == 1
    if callback_type == "context" and summary.unprocessed:
        assert all(event.current < event.total for event in events)


def test_persistence_failure_preserves_paid_usage_without_retry(env, monkeypatch):
    _, service, _, provider, _, first, second = env
    approved = plan(env)
    def fail(*args, **kwargs):
        raise sqlite3.OperationalError("private database error")
    monkeypatch.setattr(service, "record_guarded_outcome", fail)
    summary = run(env, approved)
    assert summary.status is AIWorkflowStatus.FAILED
    assert summary.usage.successful_responses == 1 and summary.usage.total_tokens.total == 16
    assert summary.counts.persisted_assessments == summary.counts.applicable_successful == 0
    assert summary.counts.provider_invocations == summary.counts.failed == provider.closed == 1
    assert not service.get_history(first) and not service.get_history(second)
    assert "private database error" not in repr(summary)


def test_provider_factory_failure_and_cleanup_failure(env):
    _, service, _, provider, _, first, _ = env
    def fail():
        raise RuntimeError("private initialization detail")
    workflow = MatchingWorkflow(service, fail)
    summary = workflow.run(plan(env), context=TaskContext())
    assert summary.status is AIWorkflowStatus.FAILED and summary.counts.logical_assessments == 0
    assert summary.counts.provider_invocations == 0 and not service.get_history(first)
    assert "private initialization" not in repr(summary)
    provider.close_error = True
    summary = run(env, plan(env, ids=(first,)))
    assert summary.status is AIWorkflowStatus.FAILED and summary.counts.applicable_successful == 1
    assert summary.usage.total_tokens.total == 16
    assert any(issue.category == "provider_cleanup" for issue in summary.issues)
    assert provider.closed == 1 and current(env, first).effective_score == 82


def test_snapshot_unchanged_during_execution(env, monkeypatch):
    path, service, snapshot, provider, _, first, second = env
    approved = plan(env)
    original_text = snapshot.evidence.documents[0].text
    write(path.parent, "prompts/Candidate_Profile.txt", "Changed synthetic evidence")
    write(path.parent, "prompts/02_Matching_prompt.txt", "Changed invalid prompt")
    from jobtool.services.candidate_evidence import CandidateEvidenceService
    monkeypatch.setattr(CandidateEvidenceService, "inspect", lambda *_: pytest.fail("Evidence reloaded"))
    summary = run(env, approved)
    assert summary.status is AIWorkflowStatus.COMPLETED and summary.counts.applicable_successful == 2
    assert all(request.config is snapshot and request.provenance == snapshot.provenance for request in provider.requests)
    assert [json.loads(req.input_json)["candidate_evidence"][0]["text"] for req in provider.requests] == [original_text] * 2
    assert all(service.get_history(job)[0].provenance == snapshot.provenance for job in (first, second))


@pytest.mark.parametrize("old_import,force_success", [(False, False), (True, False), (False, True)])
def test_imported_score_preservation_and_material_version_change(tmp_path, old_import, force_success):
    master, shortlist, path = (tmp_path / name for name in ("all_jobs.db", "jobs.db", "canonical.db"))
    row = ("42", "https://www.linkedin.com/jobs/view/42/", "Scientist", "Firm", "Paris", "Synthetic description",
           "2025-01-01", "2025-01-02", None)
    legacy(master, [row])
    legacy(shortlist, [row[:-1] + (92,)])
    with closing(sqlite3.connect(master)) as db:
        db.execute("UPDATE jobs SET rejected='N',ai_decision='KEEP',processing_status='FILTERED'")
        db.commit()
    with closing(sqlite3.connect(shortlist)) as db:
        db.execute("UPDATE jobs SET match_level='Strong',match_status='COMPLETED',match_reason='Historical reason'")
        db.commit()
    import_sources([master, shortlist], path)
    if old_import:
        # Stage 5B imports lack the source-observation association. Keep the
        # ledger and the original source hash, as a real pre-upgrade DB would.
        with connect(path) as db:
            db.execute("UPDATE matching_runs SET result_json=json_remove(result_json,'$.source_observation_version_id')")
    service = MatchingService(path)
    snapshot = config(tmp_path)
    provider = FakeProvider()
    workflow = MatchingWorkflow(service, provider.factory, sleep=lambda _: None)
    job = service.list_eligible_job_ids()[0]
    pass_basic(service, job)
    imported = service.get_history(job)[0]
    assert imported.provenance is None and imported.input_version_id is None and imported.score == 92
    assert imported.result.score_level_consistent is False
    # Simulate a pre-reconciliation database with one equivalent duplicate source snapshot.
    with connect(path) as db:
        db.execute("INSERT INTO job_versions(job_id,snapshot_json) VALUES(?,?)", (job, json.dumps(_read_source(shortlist)[0][0])))
    pass_basic(service, job)
    def preflight(mode):
        return workflow.preflight(snapshot, RULES, options=MatchingExecutionOptions(mode))
    assert preflight(MatchingMode.PENDING).preflight.imported_only == 1
    assert preflight(MatchingMode.PENDING).preflight.planned_assessments == 0
    assert preflight(MatchingMode.OUTDATED).preflight.planned_assessments == 0
    assert preflight(MatchingMode.OUTDATED).preflight.unknown_provenance == 1
    provider.actions = [AIProviderError(ProviderErrorKind.REFUSAL)]
    failed = workflow.run(preflight(MatchingMode.FORCE), context=TaskContext())
    assert failed.counts.failed == 1
    assert service.get_current_state(job).historical_score == 92
    assert service.get_history(job)[0] == imported
    if force_success:
        completed = workflow.run(preflight(MatchingMode.FORCE), context=TaskContext())
        assert completed.counts.applicable_successful == 1
        assert service.get_current_state(job).effective_score == 82
        assert service.get_history(job)[0] == imported
        assert preflight(MatchingMode.PENDING).preflight.planned_assessments == 0
        return
    update_scraped_job(path, "42", description="Materially different content")
    assert preflight(MatchingMode.PENDING).preflight.planned_assessments == 0
    accept(service, job)
    historical = preflight(MatchingMode.PENDING)
    assert historical.preflight.imported_only == 0 and historical.preflight.planned_assessments == 1
    assert historical.preflight.unmatched == 1 and historical.preflight.unknown_provenance == 1
    completed = workflow.run(historical, context=TaskContext())
    assert completed.counts.applicable_successful == 1
    assert service.get_history(job)[0] == imported
    assert service.get_current_state(job).effective_score == 82


def test_preflight_large_population_decodes_only_relevant_matching_payloads(env, monkeypatch):
    path, service, snapshot, _, workflow, first, second = env
    record_match(env, first)
    record_match(env, second)
    queries, decoded = [], []
    original_decoder = service._attempt_from_row

    @contextmanager
    def traced_connect(path, **kwargs):
        with connect(path, **kwargs) as db:
            db.set_trace_callback(queries.append)
            yield db

    def traced_decoder(row):
        decoded.append(row["id"])
        return original_decoder(row)

    monkeypatch.setattr(matching_module, "connect", traced_connect)
    monkeypatch.setattr(service, "_attempt_from_row", traced_decoder)
    assert plan(env).preflight.current_native == 2
    baseline = len(queries)
    queries.clear()
    decoded.clear()
    with connect(path) as db:
        template = dict(db.execute("SELECT * FROM matching_runs WHERE job_id=?", (first,)).fetchone())
        payload_json = json.loads(template["result_json"])
        screening_rows = [dict(row) for row in db.execute("SELECT * FROM screening_runs WHERE job_id=? ORDER BY id", (first,))]
        fields = dict(title="Synthetic title", description="Synthetic description", company="Firm", location="City")
        for index in range(1000):
            owner = db.execute("INSERT INTO jobs(title,description,company,location) VALUES(?,?,?,?)", tuple(fields.values())).lastrowid
            for _ in range(3):
                version = db.execute("INSERT INTO job_versions(job_id,snapshot_json) VALUES(?,?)",
                                     (owner, json.dumps(fields))).lastrowid
                ids = [db.execute("""INSERT INTO screening_runs(job_id,input_version_id,status,result_json,provider,model,prompt_hash)
                                  VALUES(?,?,?,?,?,?,?)""", (owner, version, row["status"], row["result_json"],
                                                             row["provider"], row["model"], row["prompt_hash"])).lastrowid
                       for row in screening_rows]
                payload_json["guard"].update(job_id=owner, version_id=version, screening_attempt_id=ids[1],
                                              deterministic_attempt_id=ids[0])
                db.executemany("""INSERT INTO matching_runs(job_id,input_version_id,status,result_json,provider,model,prompt_hash)
                                  VALUES(?,?,?,?,?,?,?)""",
                               [(owner, version, "SUCCEEDED", json.dumps(payload_json), template["provider"],
                                 template["model"], template["prompt_hash"])] * 4)
    approved = plan(env)
    assert approved.preflight.selected == approved.preflight.current_native == 1002
    assert approved.preflight.planned_assessments == 0
    assert len(queries) == baseline and len(decoded) == 1002
    assert env[3].created == 0
