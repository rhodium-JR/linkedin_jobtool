from __future__ import annotations

from contextlib import closing
import json
import math
import sqlite3

import pytest

from jobtool.data import connect, initialize
from jobtool.services.job_domain import ScrapeRunStatus, SQLiteJobDomainService
from jobtool.services.scraping import ExtractedJob, ScrapingSummary, SearchDefinition
from jobtool.services.screening import (
    AIDecision,
    AIScreeningResult,
    BinReason,
    DeterministicScreeningResult,
    ImportedScreeningResult,
    JobType,
    PhDRequirement,
    ScreeningFailure,
    ScreeningMetadata,
    ScreeningOrigin,
    ScreeningService,
    ScreeningSkipped,
    ScreeningStage,
    ScreeningState,
    Seniority,
    WorkingLanguage,
)


SEARCH = SearchDefinition("Synthetic", "DE", "https://www.linkedin.com/jobs/search/?keywords=synthetic")


def make_ai_result(decision=AIDecision.KEEP, *, bin_reason=None, experience_years=3):
    return AIScreeningResult(
        decision=decision,
        summary="Build and maintain scientific data systems.",
        job_type=JobType.INDUSTRY,
        phd_requirement=PhDRequirement.NOT_REQUIRED,
        subject_area="Scientific computing",
        seniority=Seniority.MID,
        experience_years=experience_years,
        working_language=WorkingLanguage.ENGLISH,
        bin_reason=bin_reason,
        reason="The role is a plausible fit for the stated search preferences.",
    )


def add_scraped_job(path, linkedin_id="101", *, description="Synthetic description"):
    domain = SQLiteJobDomainService(path)
    run_id = domain.start_scrape_run((SEARCH,))
    result = domain.record_observation(run_id, ExtractedJob(
        linkedin_id=linkedin_id,
        url=f"https://www.linkedin.com/jobs/view/{linkedin_id}/",
        title="Research Engineer", company="Example Labs", location="Berlin",
        date_text="today", company_url=None, insights=(), description=description,
        search_name=SEARCH.name, search_country=SEARCH.country, search_url=SEARCH.url,
    ))
    summary = ScrapingSummary(
        searches_selected=1, searches_started=1, searches_completed=1,
        jobs_discovered=1, new_jobs=1,
    )
    domain.finish_scrape_run(run_id, ScrapeRunStatus.SUCCEEDED, summary)
    return result.job_id, result.version_id


def setup(tmp_path):
    path = tmp_path / "canonical.sqlite3"
    initialize(path)
    job_id, version_id = add_scraped_job(path)
    return ScreeningService(path), path, job_id, version_id


def projection(path, job_id):
    with connect(path) as db:
        row = db.execute("""SELECT rejected,rejection_point,rejection_reason,filter_reason,
                            processing_status,prompted,ai_summary,ai_job_type,ai_decision
                            FROM jobs WHERE id=?""", (job_id,)).fetchone()
        return tuple(row)


def test_initial_unprocessed_state_and_matching_eligibility(tmp_path):
    service, _path, job_id, _version = setup(tmp_path)
    current = service.get_current_state(job_id)
    assert current.state is ScreeningState.UNPROCESSED
    assert current.latest_attempt is None
    assert current.effective_attempt is None
    assert not current.has_successful_current_decision
    assert not current.matching_eligible
    assert service.list_matching_eligible_job_ids() == ()
    assert service.get_history(job_id) == ()
    assert service.get_latest_successful_decision(job_id) is None


def test_deterministic_pass_is_not_ai_acceptance(tmp_path):
    service, path, job_id, version_id = setup(tmp_path)
    attempt = service.record_deterministic_result(
        job_id, DeterministicScreeningResult(passed=True), input_version_id=version_id)
    current = service.get_current_state(job_id)
    assert attempt.stage is ScreeningStage.DETERMINISTIC
    assert attempt.state is ScreeningState.BASIC_PASSED
    assert current.state is ScreeningState.BASIC_PASSED
    assert current.effective_attempt.attempt_id == attempt.attempt_id
    assert not current.matching_eligible
    assert projection(path, job_id) == ("N", None, None, None, "BASIC_PASSED", "N", None, None, None)


def test_deterministic_rejection_is_persisted_without_deleting_job(tmp_path):
    service, path, job_id, _version = setup(tmp_path)
    service.record_deterministic_result(
        job_id, DeterministicScreeningResult(passed=False, reason="Internship"))
    assert service.get_current_state(job_id).state is ScreeningState.BASIC_REJECTED
    assert projection(path, job_id)[:5] == ("Y", "BASIC_FILTER", "Internship", "Internship", "BASIC_REJECTED")
    with connect(path) as db:
        assert db.execute("SELECT COUNT(*) FROM jobs WHERE id=?", (job_id,)).fetchone()[0] == 1
        row = db.execute("SELECT result_json,status FROM screening_runs WHERE job_id=?", (job_id,)).fetchone()
    assert row["status"] == "BASIC_REJECTED"
    assert json.loads(row["result_json"]) == {
        "result": {"passed": False, "reason": "Internship"},
        "schema_version": 1, "stage": "DETERMINISTIC", "state": "BASIC_REJECTED",
    }


def test_ai_keep_records_metadata_version_and_matching_eligibility(tmp_path):
    service, path, job_id, version_id = setup(tmp_path)
    metadata = ScreeningMetadata(provider="openai", model="synthetic", prompt_hash="abc123")
    attempt = service.record_ai_result(job_id, make_ai_result(), metadata=metadata)
    current = service.get_current_state(job_id)
    assert attempt.stage is ScreeningStage.AI and attempt.state is ScreeningState.AI_ACCEPTED
    assert attempt.input_version_id == version_id
    assert (attempt.provider, attempt.model, attempt.prompt_hash) == ("openai", "synthetic", "abc123")
    assert current.state is ScreeningState.AI_ACCEPTED and current.matching_eligible
    assert service.list_matching_eligible_job_ids() == (job_id,)
    assert projection(path, job_id) == (
        "N", None, None, None, "AI_ACCEPTED", "Y",
        "Build and maintain scientific data systems.", "Industry", "KEEP",
    )
    assert isinstance(service.get_history(job_id)[0].result, AIScreeningResult)


def test_ai_bin_records_rejection_and_is_not_matching_eligible(tmp_path):
    service, path, job_id, _version = setup(tmp_path)
    service.record_ai_result(job_id, make_ai_result(AIDecision.BIN, bin_reason=BinReason.PHD),
                             metadata=ScreeningMetadata(model="synthetic"))
    current = service.get_current_state(job_id)
    assert current.state is ScreeningState.AI_REJECTED and not current.matching_eligible
    assert projection(path, job_id)[:5] == ("Y", "AI_FILTER", "PhD", None, "AI_REJECTED")
    assert projection(path, job_id)[-1] == "BIN"
    assert service.list_matching_eligible_job_ids() == ()


@pytest.mark.parametrize("prior", [ScreeningState.AI_ACCEPTED, ScreeningState.AI_REJECTED])
def test_failed_attempt_does_not_replace_previous_success(tmp_path, prior):
    service, path, job_id, _version = setup(tmp_path)
    result = make_ai_result(AIDecision.KEEP if prior is ScreeningState.AI_ACCEPTED else AIDecision.BIN,
                            bin_reason=BinReason.OFF_TOPIC if prior is ScreeningState.AI_REJECTED else None)
    successful = service.record_ai_result(job_id, result, metadata=ScreeningMetadata(model="synthetic"))
    before = projection(path, job_id)
    failed = service.record_failed_attempt(
        job_id, ScreeningStage.AI, "TimeoutError", "Synthetic timeout",
        metadata=ScreeningMetadata(model="synthetic"))
    current = service.get_current_state(job_id)
    assert failed.state is ScreeningState.FAILED
    assert isinstance(failed.result, ScreeningFailure)
    assert current.state is prior
    assert current.latest_attempt.attempt_id == failed.attempt_id
    assert current.effective_attempt.attempt_id == successful.attempt_id
    assert projection(path, job_id) == before
    assert len(service.get_history(job_id)) == 2


def test_skipped_attempt_preserves_successful_projection(tmp_path):
    service, path, job_id, _version = setup(tmp_path)
    success = service.record_ai_result(job_id, make_ai_result(), metadata=ScreeningMetadata(model="synthetic"))
    before = projection(path, job_id)
    skipped = service.record_skipped_attempt(job_id, ScreeningStage.AI, "No usable description")
    current = service.get_current_state(job_id)
    assert isinstance(skipped.result, ScreeningSkipped)
    assert current.state is ScreeningState.AI_ACCEPTED
    assert current.latest_attempt.attempt_id != success.attempt_id
    assert current.effective_attempt.attempt_id == success.attempt_id
    assert projection(path, job_id) == before


def test_basic_rejection_supersedes_ai_acceptance_and_keeps_history(tmp_path):
    service, path, job_id, _version = setup(tmp_path)
    accepted = service.record_ai_result(job_id, make_ai_result(), metadata=ScreeningMetadata(model="synthetic"))
    rejected = service.record_deterministic_result(
        job_id, DeterministicScreeningResult(passed=False, reason="New exclusion"))
    current = service.get_current_state(job_id)
    assert current.state is ScreeningState.BASIC_REJECTED
    assert current.effective_attempt.attempt_id == rejected.attempt_id
    assert not current.matching_eligible
    assert len(service.get_history(job_id)) == 2
    assert service.get_history(job_id)[0].attempt_id == accepted.attempt_id
    assert projection(path, job_id)[:5] == ("Y", "BASIC_FILTER", "New exclusion", "New exclusion", "BASIC_REJECTED")


def test_basic_pass_supersedes_basic_rejection_but_requires_ai(tmp_path):
    service, path, job_id, _version = setup(tmp_path)
    service.record_deterministic_result(job_id, DeterministicScreeningResult(False, "Old rule"))
    passed = service.record_deterministic_result(job_id, DeterministicScreeningResult(True))
    current = service.get_current_state(job_id)
    assert current.state is ScreeningState.BASIC_PASSED
    assert current.effective_attempt.attempt_id == passed.attempt_id
    assert not current.matching_eligible
    assert projection(path, job_id) == ("N", None, None, None, "BASIC_PASSED", "N", None, None, None)
    assert len(service.get_history(job_id)) == 2


def test_ai_bin_supersedes_ai_keep_without_erasing_history(tmp_path):
    service, _path, job_id, _version = setup(tmp_path)
    keep = service.record_ai_result(job_id, make_ai_result(), metadata=ScreeningMetadata(model="synthetic"))
    reject = service.record_ai_result(
        job_id, make_ai_result(AIDecision.BIN, bin_reason=BinReason.LANGUAGE),
        metadata=ScreeningMetadata(model="synthetic"))
    assert service.get_current_state(job_id).state is ScreeningState.AI_REJECTED
    assert service.get_latest_successful_decision(job_id).attempt_id == reject.attempt_id
    assert [item.attempt_id for item in service.get_history(job_id)] == [keep.attempt_id, reject.attempt_id]


def test_material_job_version_change_invalidates_current_projection_but_keeps_assessment(tmp_path):
    service, path, job_id, original_version = setup(tmp_path)
    accepted = service.record_ai_result(job_id, make_ai_result(), metadata=ScreeningMetadata(model="synthetic"))
    domain = SQLiteJobDomainService(path)
    run_id = domain.start_scrape_run((SEARCH,))
    changed = domain.record_observation(run_id, ExtractedJob(
        linkedin_id="101", url="https://www.linkedin.com/jobs/view/101/",
        title="Research Engineer", company="Example Labs", location="Berlin",
        date_text="today", company_url=None, insights=(), description="A changed description",
        search_name=SEARCH.name, search_country=SEARCH.country, search_url=SEARCH.url,
    ))
    domain.finish_scrape_run(run_id, ScrapeRunStatus.SUCCEEDED, ScrapingSummary(
        searches_selected=1, searches_started=1, searches_completed=1,
        jobs_discovered=1, updated_jobs=1,
    ))
    current = service.get_current_state(job_id)
    assert changed.version_id != original_version
    assert current.current_version_id == changed.version_id
    assert current.state is ScreeningState.UNPROCESSED
    assert current.effective_attempt is None
    assert current.latest_attempt.attempt_id == accepted.attempt_id
    assert service.get_latest_successful_decision(job_id).input_version_id == original_version
    assert projection(path, job_id)[4] == "UNPROCESSED"
    assert service.list_matching_eligible_job_ids() == ()
    assert len(service.get_history(job_id)) == 1


@pytest.mark.parametrize(
    ("state", "eligible"),
    [
        (ScreeningState.UNPROCESSED, False),
        (ScreeningState.BASIC_PASSED, False),
        (ScreeningState.BASIC_REJECTED, False),
        (ScreeningState.AI_ACCEPTED, True),
        (ScreeningState.AI_REJECTED, False),
        (ScreeningState.SKIPPED, False),
        (ScreeningState.FAILED, False),
    ],
)
def test_matching_eligibility_state_matrix(tmp_path, state, eligible):
    service, _path, job_id, _version = setup(tmp_path)
    if state is ScreeningState.BASIC_PASSED:
        service.record_deterministic_result(job_id, DeterministicScreeningResult(True))
    elif state is ScreeningState.BASIC_REJECTED:
        service.record_deterministic_result(job_id, DeterministicScreeningResult(False, "Excluded"))
    elif state is ScreeningState.AI_ACCEPTED:
        service.record_ai_result(job_id, make_ai_result(), metadata=ScreeningMetadata(model="synthetic"))
    elif state is ScreeningState.AI_REJECTED:
        service.record_ai_result(job_id, make_ai_result(AIDecision.BIN), metadata=ScreeningMetadata(model="synthetic"))
    elif state is ScreeningState.SKIPPED:
        service.record_skipped_attempt(job_id, ScreeningStage.AI, "Missing input")
    elif state is ScreeningState.FAILED:
        service.record_failed_attempt(job_id, ScreeningStage.AI, "SyntheticError", "Failure")
    assert service.get_current_state(job_id).matching_eligible is eligible
    assert (job_id in service.list_matching_eligible_job_ids()) is eligible


@pytest.mark.parametrize("bad_job_id", [True, False, 0, -1, "1", None])
def test_invalid_job_ids_are_rejected(tmp_path, bad_job_id):
    service, _path, _job_id, _version = setup(tmp_path)
    with pytest.raises(ValueError):
        service.get_history(bad_job_id)


def test_missing_job_and_wrong_version_are_reported(tmp_path):
    service, _path, job_id, _version = setup(tmp_path)
    with pytest.raises(KeyError):
        service.record_deterministic_result(999, DeterministicScreeningResult(True))
    with pytest.raises(ValueError, match="version of this job"):
        service.record_deterministic_result(job_id, DeterministicScreeningResult(True), input_version_id=999)
    with pytest.raises(ValueError, match="positive integer"):
        service.record_deterministic_result(job_id, DeterministicScreeningResult(True), input_version_id=True)


def test_contracts_reject_invalid_status_metadata_result_and_non_finite_data():
    with pytest.raises(TypeError):
        DeterministicScreeningResult(1)
    with pytest.raises(ValueError):
        DeterministicScreeningResult(True, "not allowed on pass")
    with pytest.raises(ValueError):
        DeterministicScreeningResult(False, " ")
    with pytest.raises(TypeError):
        AIScreeningResult(
            "KEEP", "summary", JobType.INDUSTRY, PhDRequirement.NOT_REQUIRED,
            "subject", Seniority.MID, 2, WorkingLanguage.ENGLISH, None, "reason",
        )
    with pytest.raises(ValueError):
        AIScreeningResult(
            AIDecision.KEEP, "summary", JobType.INDUSTRY, PhDRequirement.NOT_REQUIRED,
            "subject", Seniority.MID, math.nan, WorkingLanguage.ENGLISH, None, "reason",
        )
    with pytest.raises(ValueError):
        ScreeningMetadata(provider=" ")


def test_transaction_rolls_back_history_when_projection_update_fails(tmp_path):
    service, path, job_id, _version = setup(tmp_path)
    with connect(path) as db:
        db.execute("""CREATE TRIGGER reject_screen_projection BEFORE UPDATE ON jobs
                     BEGIN SELECT RAISE(ABORT, 'synthetic projection failure'); END""")
    with pytest.raises(sqlite3.IntegrityError, match="synthetic projection failure"):
        service.record_deterministic_result(job_id, DeterministicScreeningResult(False, "Excluded"))
    with connect(path) as db:
        assert db.execute("SELECT COUNT(*) FROM screening_runs WHERE job_id=?", (job_id,)).fetchone()[0] == 0
    assert projection(path, job_id)[4] is None


def test_projection_and_history_remain_consistent_after_repeated_attempts(tmp_path):
    service, path, job_id, version_id = setup(tmp_path)
    first = service.record_deterministic_result(job_id, DeterministicScreeningResult(False, "Old rule"))
    failed = service.record_failed_attempt(job_id, ScreeningStage.AI, "Timeout", "try again")
    current = service.get_current_state(job_id)
    assert current.state is ScreeningState.BASIC_REJECTED
    assert current.latest_attempt.attempt_id == failed.attempt_id
    assert current.effective_attempt.attempt_id == first.attempt_id
    assert projection(path, job_id)[2] == "Old rule"
    assert len(service.get_history(job_id)) == 2
    assert service.get_history(job_id)[0].input_version_id == version_id


def test_imported_legacy_assessment_is_typed_tagged_and_matching_eligible(tmp_path):
    service, path, job_id, version_id = setup(tmp_path)
    payload = json.dumps({"rejected": "N", "ai_decision": "KEEP", "ai_summary": "Imported result"})
    with connect(path) as db:
        db.execute("""INSERT INTO screening_runs
                    (job_id,run_at,result_json,status,source_db,source_row_id,source_hash,input_version_id)
                    VALUES(?,?,?,?,?,?,?,?)""",
                   (job_id, "2026-01-02T00:00:00Z", payload, "FILTERED",
                    "synthetic-legacy.db", 4, "synthetic-hash", version_id))
        db.execute("UPDATE jobs SET rejected='N',ai_decision='KEEP',processing_status='FILTERED' WHERE id=?",
                   (job_id,))
    history = service.get_history(job_id)
    assert history[0].origin is ScreeningOrigin.LEGACY_IMPORT
    assert history[0].stage is ScreeningStage.LEGACY_IMPORT
    assert history[0].state is ScreeningState.AI_ACCEPTED
    assert isinstance(history[0].result, ImportedScreeningResult)
    assert history[0].source_db == "synthetic-legacy.db"
    assert history[0].source_row_id == 4
    assert history[0].input_version_id == version_id
    assert service.get_current_state(job_id).matching_eligible
    assert service.list_matching_eligible_job_ids() == (job_id,)

