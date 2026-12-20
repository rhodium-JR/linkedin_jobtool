from contextlib import contextmanager
from dataclasses import FrozenInstanceError, replace
import json

import pytest

from jobtool.data import connect, initialize
from jobtool.services import matching
from jobtool.services.ai_usage import AIRequestUsage, TokenUsage
from jobtool.services.matching import (
    CandidateEvidenceProvenance, EvidenceSource, Freshness, ImportedMatchingResult, MatchLevel,
    MatchingApplicability, MatchingConfigurationProvenance, MatchingFailure, MatchingInstructionProvenance,
    MatchingProvenance, MatchingReadinessReason, MatchingResult, MatchingService, MatchingSkip, MatchingStatus,
    match_level_for_score,
)
from jobtool.services.screening import (
    AIDecision, BinReason, DeterministicScreeningResult, ScreeningMetadata, ScreeningService,
)
from test_screening_service import add_scraped_job, make_ai_result, update_scraped_job


RULES = "a" * 64
USAGE = (AIRequestUsage(True, TokenUsage(input_tokens=12, output_tokens=7, total_tokens=19)),)
PROVENANCE = MatchingProvenance(
    CandidateEvidenceProvenance("b" * 64, (
        EvidenceSource("profile", "candidate_profile", True, "c" * 64),
        EvidenceSource("skills", "skills", False),
    )),
    MatchingInstructionProvenance("d" * 64, 1),
    MatchingConfigurationProvenance("openai", "synthetic-model", 1, "e" * 64, "low", 500),
)


def result(score=82):
    return MatchingResult(score, match_level_for_score(score), "Relevant methods", "None identified", "Good fit.")


def accept(screening, job):
    screening.record_deterministic_result(job, DeterministicScreeningResult(True),
                                          metadata=ScreeningMetadata(prompt_hash=RULES))
    return screening.record_ai_result(job, make_ai_result(), metadata=ScreeningMetadata("fake", "model", "prompt"))


@pytest.fixture
def ready(tmp_path):
    path = tmp_path / "canonical.db"
    initialize(path)
    job, version = add_scraped_job(path)
    screening = ScreeningService(path)
    accept(screening, job)
    return MatchingService(path), screening, path, job, version


def guard(service, job, provenance=PROVENANCE):
    return service.capture_guard(job, rule_fingerprint=RULES, provenance=provenance)


def state(service, job, provenance=PROVENANCE, rules=RULES):
    return service.get_current_state(job, rule_fingerprint=rules, provenance=provenance)


@pytest.mark.parametrize("score,level", [
    (0, MatchLevel.VERY_WEAK), (39, MatchLevel.VERY_WEAK), (40, MatchLevel.WEAK), (49, MatchLevel.WEAK),
    (50, MatchLevel.WEAK), (59, MatchLevel.WEAK), (60, MatchLevel.MODERATE), (69, MatchLevel.MODERATE),
    (70, MatchLevel.GOOD), (79, MatchLevel.GOOD), (80, MatchLevel.STRONG), (89, MatchLevel.STRONG),
    (90, MatchLevel.EXCELLENT), (100, MatchLevel.EXCELLENT),
])
def test_score_boundaries(score, level):
    assert match_level_for_score(score) is level
    assert result(score).match_level is level


@pytest.mark.parametrize("score", [-1, 101, True, False, 82.0, "82", None])
def test_invalid_scores(score):
    with pytest.raises(ValueError):
        MatchingResult(score, MatchLevel.STRONG, "Strength", "Gap", "Reason")


@pytest.mark.parametrize("field,value", [
    ("match_level", MatchLevel.GOOD), ("match_level", "Strong"), ("match_level", None),
    ("strengths", []), ("strengths", " "), ("skill_gaps", None), ("skill_gaps", ""),
    ("match_reason", 7), ("match_reason", " "),
])
def test_invalid_native_fields(field, value):
    with pytest.raises(ValueError):
        replace(result(), **{field: value})


def test_provenance_validation_and_immutability():
    with pytest.raises(ValueError):
        replace(PROVENANCE.evidence, fingerprint="invalid")
    with pytest.raises(ValueError):
        EvidenceSource("cv", "cv", True)
    with pytest.raises(ValueError):
        EvidenceSource("C:/private/cv.tex", "cv", False)
    with pytest.raises(ValueError):
        EvidenceSource("cv", "cv", 1, "a" * 64)
    with pytest.raises(ValueError):
        replace(PROVENANCE.evidence, sources=(EvidenceSource("cv", "cv", False),))
    with pytest.raises(ValueError):
        replace(PROVENANCE.evidence, sources=(PROVENANCE.evidence.sources[0],) * 2)
    with pytest.raises(TypeError):
        replace(PROVENANCE.evidence, sources=list(PROVENANCE.evidence.sources))
    with pytest.raises(ValueError):
        replace(PROVENANCE.instructions, instruction_version=True)
    with pytest.raises(ValueError):
        replace(PROVENANCE.configuration, max_output_tokens=True)
    with pytest.raises(TypeError):
        replace(PROVENANCE, configuration=None)
    with pytest.raises(FrozenInstanceError):
        PROVENANCE.evidence.fingerprint = "f" * 64


def test_append_only_and_unsuccessful_preserves_zero_and_success(ready):
    service, _, path, job, version = ready
    assert state(service, job).pending
    initial_failure = service.record_failed_attempt(job, MatchingFailure("transport", "Temporary failure"),
                                                     input_version_id=version, provenance=PROVENANCE)
    assert initial_failure.attempt.status is MatchingStatus.FAILED
    assert state(service, job).pending
    first = service.record_success(guard(service, job), result(0), request_usage=USAGE)
    assert first.applicable and state(service, job).effective_score == 0
    second = service.record_success(guard(service, job), result(82))
    failure = service.record_guarded_outcome(guard(service, job), MatchingFailure("invalid_response", "Invalid response"), request_usage=USAGE)
    skipped = service.record_skipped_attempt(job, MatchingSkip("Missing configuration"))
    current = state(service, job)
    assert current.latest_attempt == skipped.attempt
    assert current.latest_unsuccessful == skipped.attempt
    assert current.effective_assessment == current.latest_successful == second.attempt
    assert service.get_history(job) == (initial_failure.attempt, first.attempt, second.attempt, failure.attempt, skipped.attempt)
    assert first.attempt.request_usage == USAGE
    assert service.get_latest_successful(job) == second.attempt
    assert service.list_states((job,), rule_fingerprint=RULES, provenance=PROVENANCE) == (current,)
    with connect(path) as db:
        payload = json.loads(db.execute("SELECT result_json FROM matching_runs WHERE id=?", (first.attempt.attempt_id,)).fetchone()[0])
        assert payload["schema_version"] == 1
        assert payload["result"]["match_score"] == 0
        assert db.execute("SELECT version FROM schema_version").fetchone()[0] == 5


@pytest.mark.parametrize("dimension", ["evidence", "instructions", "configuration"])
def test_freshness_changes_without_writes(ready, dimension):
    service, _, path, job, _ = ready
    success = service.record_success(guard(service, job), result()).attempt
    field = getattr(PROVENANCE, dimension)
    change = {"prompt_fingerprint": "f" * 64} if dimension == "instructions" else {"fingerprint": "f" * 64}
    new = replace(PROVENANCE, **{dimension: replace(field, **change)})
    before = service.get_history(job)
    current = state(service, job, new)
    assert getattr(current.freshness, dimension) is Freshness.OUTDATED
    assert current.outdated and current.effective_assessment == success
    assert state(service, job, None).freshness.evidence is Freshness.UNKNOWN
    assert service.get_history(job) == before
    newest = service.record_success(guard(service, job, new), result(91)).attempt
    assert state(service, job).effective_assessment == newest
    assert state(service, job).outdated


def test_rules_rejection_reacceptance_archive_and_version_lifecycle(ready):
    service, screening, path, job, _ = ready
    first = service.record_success(guard(service, job), result()).attempt
    held = state(service, job, rules="new rules")
    assert held.effective_assessment == first and held.readiness.reason is MatchingReadinessReason.RULES_OUTDATED
    screening.record_deterministic_result(job, DeterministicScreeningResult(False, "Excluded"))
    current = state(service, job)
    assert not current.readiness.general_eligible and current.effective_score is None
    assert current.historical_score == 82
    screening.record_deterministic_result(job, DeterministicScreeningResult(True), metadata=ScreeningMetadata(prompt_hash=RULES))
    assert not state(service, job).readiness.general_eligible
    accept(screening, job)
    assert state(service, job).effective_assessment == first
    screening.record_ai_result(job, make_ai_result(AIDecision.BIN, bin_reason=BinReason.INSUFFICIENT_SENIORITY),
                               metadata=ScreeningMetadata("fake", "model", "prompt"))
    assert state(service, job).effective_assessment is None
    accept(screening, job)
    with connect(path) as db:
        db.execute("UPDATE jobs SET archived_at='2025-01-01' WHERE id=?", (job,))
        db.execute("INSERT INTO applications(job_id,created_at,updated_at) VALUES(?,?,?)",
                   (job, "2025-01-01", "2025-01-01"))
    assert state(service, job).readiness.reason is MatchingReadinessReason.ARCHIVED
    with connect(path) as db:
        db.execute("UPDATE jobs SET archived_at=NULL WHERE id=?", (job,))
    assert state(service, job).effective_assessment == first
    update_scraped_job(path)
    assert state(service, job).historical_score == 82
    assert state(service, job).effective_score is None
    accept(screening, job)
    assert state(service, job).pending
    with connect(path) as db:
        assert db.execute("SELECT COUNT(*) FROM applications").fetchone()[0] == 1


@pytest.mark.parametrize("change", ["version", "screening", "deterministic", "rejection", "archive", "new_match"])
def test_guards_supersede_late_results(ready, change):
    service, screening, path, job, _ = ready
    captured = guard(service, job)
    if change == "version":
        update_scraped_job(path)
    elif change == "screening":
        screening.record_ai_result(job, make_ai_result(), metadata=ScreeningMetadata("fake", "model", "prompt"))
    elif change == "deterministic":
        screening.record_deterministic_result(job, DeterministicScreeningResult(True), metadata=ScreeningMetadata(prompt_hash=RULES))
    elif change == "rejection":
        screening.record_deterministic_result(job, DeterministicScreeningResult(False, "Excluded"))
    elif change == "archive":
        with connect(path) as db:
            db.execute("UPDATE jobs SET archived_at='2025-01-01' WHERE id=?", (job,))
    else:
        service.record_success(captured, result(91))
    late = service.record_success(captured, result(72), request_usage=USAGE)
    assert late.superseded and not late.applicable
    assert late.attempt.status is MatchingStatus.SUPERSEDED_SUCCEEDED
    assert late.attempt.request_usage == USAGE and late.attempt.provenance == PROVENANCE
    failed = service.record_guarded_outcome(captured, MatchingFailure("transport", "Request failed"), request_usage=USAGE)
    assert failed.attempt.status is MatchingStatus.SUPERSEDED_FAILED
    assert failed.attempt.request_usage == USAGE
    with connect(path) as db:
        db.execute("UPDATE jobs SET archived_at=NULL WHERE id=?", (job,))
    accept(screening, job)
    assert state(service, job).effective_score == (91 if change == "new_match" else None)
    assert state(service, job).applicability(late.attempt) is MatchingApplicability.SUPERSEDED


def test_wrong_version_and_rollback(ready):
    service, _, path, job, _ = ready
    other, other_version = add_scraped_job(path, "102")
    with pytest.raises(ValueError):
        service.record_failed_attempt(job, MatchingFailure("transport", "Failed"), input_version_id=other_version)
    with pytest.raises(ValueError):
        service.record_success(replace(guard(service, job), version_id=other_version), result())
    with connect(path) as db:
        db.execute("CREATE TRIGGER reject_match BEFORE INSERT ON matching_runs BEGIN SELECT RAISE(ABORT,'synthetic failure'); END")
    with pytest.raises(Exception, match="synthetic failure"):
        service.record_success(guard(service, job), result())
    assert service.get_history(job) == ()


def test_imported_score_is_historical_and_deliberate(ready):
    service, _, path, job, _ = ready
    with connect(path) as db:
        db.execute("""INSERT INTO matching_runs(job_id,status,legacy_score,legacy_level,legacy_strengths,
                   legacy_gaps,legacy_reason,source_db,source_row_id)
                   VALUES(?,?,?,?,?,?,?,?,?)""", (job, "COMPLETED", 92, "Strong", "old strengths", "old gaps", "old reason", "jobs.db", 7))
    current = state(service, job)
    assert current.effective_score is None and current.historical_score == 92
    assert not current.pending and not current.outdated and current.imported_only
    imported = current.latest_imported_score
    assert isinstance(imported.result, ImportedMatchingResult) and imported.result.score_level_consistent is False
    assert imported.provenance is None and imported.input_version_id is None
    assert current.applicability(imported) is MatchingApplicability.IMPORTED_UNVERIFIED
    assert service.list_states((job,), rule_fingerprint=RULES, provenance=PROVENANCE) == (current,)
    assert service.record_success(guard(service, job), result()).applicable
    assert state(service, job).effective_score == 82
    update_scraped_job(path)
    accept(service.screening, job)
    assert state(service, job).pending


def test_historical_assessment_with_missing_score_still_requires_deliberate_matching(ready):
    service, _, path, job, _ = ready
    with connect(path) as db:
        db.execute("INSERT INTO matching_runs(job_id,status,legacy_reason) VALUES(?,?,?)",
                   (job, "COMPLETED", "Older assessment missing score"))
    current = state(service, job)
    assert current.latest_imported_assessment is not None
    assert current.latest_imported_score is None and current.historical_score is None
    assert not current.outdated and not current.pending and current.imported_only


def test_matching_service_does_not_create_database(tmp_path):
    path = tmp_path / "absent.db"
    with pytest.raises(ValueError):
        MatchingService(path)
    assert not path.exists()


def test_readiness_distinct_from_general_eligibility(ready):
    service, screening, path, job, _ = ready
    assert service.list_ready_job_ids(rule_fingerprint=RULES, provenance=PROVENANCE) == (job,)
    assert state(service, job, None).readiness.reason is MatchingReadinessReason.PROVENANCE_UNAVAILABLE
    new, _ = add_scraped_job(path, "102")
    assert state(service, new).readiness.reason is MatchingReadinessReason.NO_AI_ACCEPTANCE
    screening.record_deterministic_result(new, DeterministicScreeningResult(True), metadata=ScreeningMetadata(prompt_hash=RULES))
    assert state(service, new).readiness.reason is MatchingReadinessReason.NO_AI_ACCEPTANCE
    other, _ = add_scraped_job(path, "103")
    screening.record_ai_result(other, make_ai_result(), metadata=ScreeningMetadata("fake", "model", "prompt"))
    assert state(service, other).readiness.reason is MatchingReadinessReason.DETERMINISTIC_REQUIRED
    assert state(service, other).readiness.general_eligible
    with connect(path) as db:
        db.execute("UPDATE jobs SET description='Unversioned change' WHERE id=?", (job,))
    assert state(service, job).readiness.reason is MatchingReadinessReason.VERSION_UNAVAILABLE
    with connect(path) as db:
        unknown = db.execute("INSERT INTO jobs(title) VALUES('Missing version')").lastrowid
        empty = db.execute("INSERT INTO jobs(title,description,location,company) VALUES(NULL,'Research','City','Firm')").lastrowid
        db.execute("INSERT INTO job_versions(job_id,snapshot_json) VALUES(?,?)",
                   (empty, json.dumps(dict(title=None, description="Research", location="City", company="Firm"))))
    assert state(service, unknown).readiness.reason is MatchingReadinessReason.VERSION_UNAVAILABLE
    accept(screening, empty)
    assert state(service, empty).readiness.reason is MatchingReadinessReason.REQUIRED_DATA_MISSING
    assert service.list_eligible_job_ids() == screening.list_matching_eligible_job_ids()


def test_bulk_queries_decode_bounded_matching_history(ready, monkeypatch):
    service, _, path, job, version = ready
    service.record_success(guard(service, job), result())
    queries = []
    decoded = []
    original = service._attempt_from_row

    @contextmanager
    def traced_connect(path, **kwargs):
        with connect(path, **kwargs) as db:
            db.set_trace_callback(queries.append)
            yield db

    def traced_decoder(row):
        decoded.append(row["id"])
        return original(row)

    monkeypatch.setattr(matching, "connect", traced_connect)
    monkeypatch.setattr(service, "_attempt_from_row", traced_decoder)
    service.list_states(rule_fingerprint=RULES, provenance=PROVENANCE)
    baseline = len(queries)
    assert baseline == 6
    assert len(decoded) == 1
    queries.clear()
    decoded.clear()
    # Multiple versions and historical failures for a substantial synthetic population.
    # Reuse the valid encoded outcomes but assign each guard its actual job/version.
    with connect(path) as db:
        template = dict(db.execute("SELECT * FROM matching_runs").fetchone())
        payload = json.loads(template["result_json"])
        title, company, location, description = ("Synthetic role", "Example", "City", "Description")
        for index in range(1000):
            owner = db.execute("INSERT INTO jobs(title,company,location,description) VALUES(?,?,?,?)",
                               (title, company, location, description)).lastrowid
            for _ in range(3):
                version_id = db.execute("INSERT INTO job_versions(job_id,snapshot_json) VALUES(?,?)",
                                        (owner, json.dumps(dict(title=title, company=company, location=location,
                                                                description=description)))).lastrowid
                payload["guard"]["job_id"], payload["guard"]["version_id"] = owner, version_id
                db.executemany("""INSERT INTO matching_runs(job_id,input_version_id,status,result_json,provider,model,prompt_hash)
                                  VALUES(?,?,?,?,?,?,?)""",
                               [(owner, version_id, "SUCCEEDED", json.dumps(payload), template["provider"],
                                 template["model"], template["prompt_hash"])] * 8)
    bulk = service.list_states(rule_fingerprint=RULES, provenance=PROVENANCE)
    assert len(bulk) == 1001
    assert len(queries) == baseline
    assert len(decoded) == 1001  # 24,001 assessments, one selected payload per vacancy
    assert all(item.current_version_successful is not None for item in bulk)
    for item in bulk[::200]:
        assert state(service, item.job_id) == item
