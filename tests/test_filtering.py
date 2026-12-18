from __future__ import annotations

import builtins
from dataclasses import FrozenInstanceError
import json
from pathlib import Path
import sqlite3
import subprocess
import sys

import pytest

from jobtool.data import connect, initialize
from jobtool.services import filtering
from jobtool.services.contracts import TaskContext
from jobtool.services.filter_config import FilterConfigError, FilterConfigService, FilterRuleSet
from jobtool.services.filtering import FilteringIssueKind, FilteringMode, FilteringOptions, FilteringStage, FilteringWorkflow
from jobtool.services.job_domain import ScrapeRunStatus, SQLiteJobDomainService
from jobtool.services.jobs import SQLiteJobRepository
from jobtool.services.scraping import ExtractedJob, ScrapingSummary, SearchDefinition
from jobtool.services.screening import (
    AIDecision, AIScreeningResult, DeterministicScreeningResult, JobType, PhDRequirement,
    ScreeningMetadata, ScreeningService, ScreeningStage, ScreeningState, Seniority, WorkingLanguage,
)


EMPTY = FilterRuleSet()
EXCLUDE = FilterRuleSet(title=(("Research", "Synthetic exclusion"),))
SEARCH = SearchDefinition("Synthetic", "DE", "https://www.linkedin.com/jobs/search/?keywords=synthetic")


def write_config(root, rules, *, local=True):
    path = root / ("filters" if local else "examples/filters") / "Basic_filters.py"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"def get_filters():\n    return {rules!r}\n", encoding="utf-8")
    return path


def test_config_precedence_empty_and_fallback(tmp_path):
    write_config(tmp_path, ([('Intern', 'example')], [], [], []), local=False)
    config = FilterConfigService(tmp_path)
    assert config.load().title == (("Intern", "example"),)
    path = write_config(tmp_path, ([], [], [], []))
    assert config.load() == EMPTY
    path.write_text("def get_filters():\n    return [], [], [], [('Lab', 'local')]\n", encoding="utf-8")
    assert config.load().company == (("Lab", "local"),)
    assert path.is_file()


@pytest.mark.parametrize("source", [
    "not valid Python!", "def unrelated(): pass", "def get_filters(): return []",
    "def get_filters(): return [], [], [], None", "def get_filters(): return ['Intern'], [], [], []",
    "def get_filters(): return [(1, 'reason')], [], [], []",
    "def get_filters(): return [('intern', '')], [], [], []",
    "def get_filters(): return [('!!!', 'reason')], [], [], []",
    "def get_filters(): raise ValueError('PRIVATE_RULE_CONTENT')",
    "raise SystemExit('PRIVATE_RULE_CONTENT')",
])
def test_invalid_local_configuration_does_not_fall_back(tmp_path, source):
    write_config(tmp_path, ([], [], [], []), local=False)
    path = write_config(tmp_path, ([], [], [], []))
    path.write_text(source, encoding="utf-8")
    with pytest.raises(FilterConfigError, match="filters/Basic_filters.py") as exc:
        FilterConfigService(tmp_path).load()
    assert "PRIVATE_RULE_CONTENT" not in str(exc.value)


def test_missing_configuration_and_invalid_existing_path(tmp_path):
    with pytest.raises(FilterConfigError):
        FilterConfigService(tmp_path).load()
    write_config(tmp_path, ([], [], [], []), local=False)
    (tmp_path / "filters" / "Basic_filters.py").mkdir(parents=True)
    with pytest.raises(FilterConfigError):
        FilterConfigService(tmp_path).load()


def test_fingerprint_order_categories_and_immutability(tmp_path):
    first = [["Research", "one"], ["Scientist", "two"]]
    rules = FilterRuleSet(title=first)
    fingerprint = rules.fingerprint
    first[0][1] = "mutated"
    assert rules.title == (("Research", "one"), ("Scientist", "two"))
    assert rules.fingerprint == fingerprint
    with pytest.raises(FrozenInstanceError):
        rules.title = ()
    write_config(tmp_path, (rules.title, [], [], []))
    assert FilterConfigService(tmp_path).load().fingerprint == fingerprint
    assert len(fingerprint) == 64
    assert FilterRuleSet(title=rules.title[::-1]).fingerprint != fingerprint
    assert FilterRuleSet(description=rules.title).fingerprint != fingerprint
    assert FilterRuleSet(title=(("Research", "changed"), ("Scientist", "two"))).fingerprint != fingerprint


@pytest.fixture
def workflow(tmp_path):
    path = tmp_path / "canonical.sqlite3"
    initialize(path)
    return FilteringWorkflow(SQLiteJobRepository(path), ScreeningService(path))


def observe(workflow, linkedin_id, *, title="Research Engineer", description="Scientific computing", update=False):
    domain = SQLiteJobDomainService(workflow.repository.database_path)
    run = domain.start_scrape_run((SEARCH,))
    observed = domain.record_observation(run, ExtractedJob(
        linkedin_id=str(linkedin_id), url=f"https://www.linkedin.com/jobs/view/{linkedin_id}/",
        title=title, description=description, company="Synthetic Lab", location="Berlin",
        date_text="today", company_url=None, insights=(),
        search_name=SEARCH.name, search_country=SEARCH.country, search_url=SEARCH.url,
    ))
    domain.finish_scrape_run(run, ScrapeRunStatus.SUCCEEDED, ScrapingSummary(
        searches_selected=1, searches_started=1, searches_completed=1,
        jobs_discovered=1, new_jobs=int(not update), updated_jobs=int(update),
    ))
    return observed.job_id, observed.version_id


def manual_job(workflow, *, versioned=True, **overrides):
    fields = {"title": "Research Engineer", "description": "Scientific computing", "company": None, "location": None}
    fields.update(overrides)
    job = workflow.repository.create(fields)
    version_id = None
    if versioned:
        with connect(workflow.repository.database_path) as db:
            version_id = db.execute("INSERT INTO job_versions(job_id,snapshot_json) VALUES(?,?)",
                                    (job["id"], json.dumps(fields))).lastrowid
    return job["id"], version_id


def run(workflow, rules=EMPTY, *, mode=FilteringMode.PENDING, ids=None, context=None, progress=None):
    return workflow.run(rules, options=FilteringOptions(mode, ids), context=context or TaskContext(), progress=progress)


def ai_result(decision):
    return AIScreeningResult(decision, "Synthetic summary", JobType.INDUSTRY, PhDRequirement.NOT_REQUIRED,
                             "Synthetic subject", Seniority.MID, 2, WorkingLanguage.ENGLISH, None, "Synthetic reason")


def set_prior(workflow, job_id, state, *, metadata=None):
    service = workflow.screening
    if state is ScreeningState.AI_ACCEPTED or state is ScreeningState.AI_REJECTED:
        decision = AIDecision.KEEP if state is ScreeningState.AI_ACCEPTED else AIDecision.BIN
        return service.record_ai_result(job_id, ai_result(decision), metadata=ScreeningMetadata(model="synthetic"))
    if state is ScreeningState.BASIC_PASSED or state is ScreeningState.BASIC_REJECTED:
        passed = state is ScreeningState.BASIC_PASSED
        return service.record_deterministic_result(job_id, DeterministicScreeningResult(passed, None if passed else "old rule"), metadata=metadata)
    if state is ScreeningState.FAILED:
        return service.record_failed_attempt(job_id, ScreeningStage.DETERMINISTIC, "SyntheticError", "Synthetic failure", metadata=metadata)
    if state is ScreeningState.SKIPPED:
        return service.record_skipped_attempt(job_id, ScreeningStage.DETERMINISTIC, "Synthetic skip")
    return None


def test_default_filtering_uses_whole_phrases_and_first_match(workflow):
    rejected, v1 = observe(workflow, 1, title="Intern Researcher")
    passed, v2 = observe(workflow, 2, title="Internship coordinator", description="Scientific computing")
    rules = FilterRuleSet(title=(("Intern", "first title"), ("Researcher", "second title")),
                          description=(("computing", "description"),))
    result = run(workflow, rules)
    assert result.selected == result.counts.processed == result.counts.evaluated == 2
    assert result.counts.rejected == 2
    assert workflow.screening.get_history(rejected)[0].result.reason == "first title"
    assert workflow.screening.get_history(passed)[0].result.reason == "description"
    assert workflow.screening.get_history(rejected)[0].input_version_id == v1
    assert workflow.screening.get_history(passed)[0].input_version_id == v2
    changed = run(workflow, FilterRuleSet(title=rules.title))
    assert changed.counts.passed == changed.counts.rejected == 1
    assert workflow.screening.get_current_state(passed).state is ScreeningState.BASIC_PASSED


def test_pending_force_version_and_rule_fingerprint(workflow):
    job_id, original = observe(workflow, 1)
    first = run(workflow)
    assert first.counts.passed == 1
    second = run(workflow)
    assert second.counts.already_current == 1 and second.counts.evaluated == 0
    assert len(workflow.screening.get_history(job_id)) == 1
    forced = run(workflow, mode=FilteringMode.FORCE)
    assert forced.counts.passed == 1 and len(workflow.screening.get_history(job_id)) == 2
    revised = run(workflow, EXCLUDE)
    assert revised.counts.rejected == 1 and revised.rule_fingerprint != first.rule_fingerprint
    assert run(workflow, EXCLUDE).counts.already_current == 1
    _, updated = observe(workflow, 1, description="Material update", update=True)
    assert updated != original
    assert run(workflow, EXCLUDE).counts.rejected == 1
    last = workflow.screening.get_history(job_id)[-1]
    assert last.input_version_id == updated and last.prompt_hash == EXCLUDE.fingerprint


def test_explicit_selection_archived_missing_and_order(workflow):
    first, _ = observe(workflow, 1)
    second, _ = observe(workflow, 2)
    archived, _ = observe(workflow, 3)
    workflow.repository.update(archived, {"archived_at": "2026-01-01"})
    events = []
    result = run(workflow, ids=(999, archived, second), progress=events.append)
    assert result.selected == result.counts.processed == 3
    assert result.counts.passed == 1 and result.counts.skipped == 2
    assert [event.job_id for event in events if event.stage is FilteringStage.JOB_PROCESSED] == [second, archived, 999]
    assert {issue.kind for issue in result.issues} == {FilteringIssueKind.MISSING_JOB, FilteringIssueKind.ARCHIVED_JOB}
    assert not workflow.screening.get_history(first) and not workflow.screening.get_history(archived)
    default = run(workflow)
    assert default.selected == 2 and default.counts.passed == default.counts.already_current == 1
    assert run(workflow, ids=()).selected == 0


@pytest.mark.parametrize("ids", [(True,), (0,), (-1,), ("1",), (1, 1), "123"])
def test_invalid_selection_rejected(ids):
    with pytest.raises(ValueError):
        FilteringOptions(job_ids=ids)


def test_invalid_mode_and_mismatched_canonical_dependencies(workflow, tmp_path):
    with pytest.raises(TypeError):
        FilteringOptions(mode="force")
    other = tmp_path / "other.sqlite3"
    initialize(other)
    with pytest.raises(ValueError, match="same canonical database"):
        FilteringWorkflow(workflow.repository, ScreeningService(other))


@pytest.mark.parametrize("prior", list(ScreeningState))
@pytest.mark.parametrize("reject", [False, True])
def test_transition_matrix_preserves_only_effective_ai(workflow, prior, reject):
    job_id, version = observe(workflow, 1)
    previous = set_prior(workflow, job_id, prior)
    before = workflow.repository.get(job_id)
    rules = EXCLUDE if reject else EMPTY
    summary = run(workflow, rules, mode=FilteringMode.FORCE)
    assert summary.counts.processed == summary.counts.evaluated == 1
    assert summary.counts.rejected == int(reject) and summary.counts.passed == int(not reject)
    preserved = not reject and prior in {ScreeningState.AI_ACCEPTED, ScreeningState.AI_REJECTED}
    expected = (ScreeningState.BASIC_REJECTED if reject else prior if preserved else ScreeningState.BASIC_PASSED)
    current = workflow.screening.get_current_state(job_id)
    history = workflow.screening.get_history(job_id)
    latest = history[-1]
    assert latest.state is (ScreeningState.BASIC_REJECTED if reject else ScreeningState.BASIC_PASSED)
    assert latest.input_version_id == version and latest.prompt_hash == rules.fingerprint
    assert current.state is expected and current.latest_successful_attempt == latest
    assert current.effective_attempt == (previous if preserved else latest)
    assert workflow.screening.get_latest_successful_decision(job_id) == current.effective_attempt
    assert summary.counts.ai_preserved == int(preserved)
    projection = workflow.repository.get(job_id)
    assert projection["processing_status"] == expected.value
    if preserved:
        assert projection == before
        assert latest.preserved_ai_attempt_id == previous.attempt_id
    else:
        assert latest.preserved_ai_attempt_id is None
        assert projection["ai_decision"] is None
    assert current.matching_eligible == (expected is ScreeningState.AI_ACCEPTED)
    assert workflow.screening.list_matching_eligible_job_ids() == ((job_id,) if current.matching_eligible else ())
    assert run(workflow, rules).counts.already_current == 1


def test_removed_exclusion_does_not_resurrect_ai_and_new_version_invalidates(workflow):
    job_id, _ = observe(workflow, 1)
    set_prior(workflow, job_id, ScreeningState.AI_ACCEPTED)
    assert run(workflow).counts.ai_preserved == 1
    assert run(workflow, mode=FilteringMode.FORCE).counts.ai_preserved == 1
    assert run(workflow, EXCLUDE).counts.rejected == 1
    assert run(workflow, EMPTY).counts.passed == 1
    current = workflow.screening.get_current_state(job_id)
    assert current.state is ScreeningState.BASIC_PASSED and not current.matching_eligible
    set_prior(workflow, job_id, ScreeningState.AI_ACCEPTED)
    run(workflow, mode=FilteringMode.FORCE)
    observe(workflow, 1, description="Changed description", update=True)
    assert workflow.screening.get_current_state(job_id).state is ScreeningState.UNPROCESSED
    assert workflow.screening.list_matching_eligible_job_ids() == ()
    assert run(workflow).counts.passed == 1
    assert workflow.screening.get_current_state(job_id).state is ScreeningState.BASIC_PASSED


@pytest.mark.parametrize("prior", [ScreeningState.FAILED, ScreeningState.SKIPPED])
def test_previous_unsuccessful_deterministic_evaluations_are_retried(workflow, prior):
    job_id, _ = observe(workflow, 1)
    run(workflow)
    set_prior(workflow, job_id, prior, metadata=ScreeningMetadata(prompt_hash=EMPTY.fingerprint))
    assert run(workflow).counts.passed == 1
    assert run(workflow).counts.already_current == 1


def test_imported_ai_with_version_but_no_deterministic_provenance(workflow):
    job_id, version = manual_job(workflow)
    with connect(workflow.repository.database_path) as db:
        db.execute("""INSERT INTO screening_runs(job_id,input_version_id,status,result_json,source_db)
                      VALUES(?,?,?,?,?)""", (job_id, version, "FILTERED", '{"ai_decision":"KEEP","rejected":"N"}', "synthetic-source"))
        db.execute("UPDATE jobs SET processing_status='FILTERED',ai_decision='KEEP',rejected='N' WHERE id=?", (job_id,))
    before = workflow.repository.get(job_id)
    summary = run(workflow)
    assert summary.counts.passed == summary.counts.ai_preserved == 1
    assert workflow.repository.get(job_id) == before
    assert workflow.screening.get_current_state(job_id).state is ScreeningState.AI_ACCEPTED
    assert workflow.screening.list_matching_eligible_job_ids() == (job_id,)
    assert run(workflow).counts.already_current == 1


@pytest.mark.parametrize("overrides", [{"title": None}, {"description": "   "}, {"title": "!!!"}])
def test_missing_required_inputs_preserve_valid_decision(workflow, overrides):
    job_id, _ = manual_job(workflow, **overrides)
    previous = set_prior(workflow, job_id, ScreeningState.AI_ACCEPTED)
    before = workflow.repository.get(job_id)
    result = run(workflow)
    assert result.counts.skipped == result.counts.ai_preserved == 1 and result.counts.evaluated == 0
    assert result.issues[0].kind is FilteringIssueKind.INVALID_INPUT
    assert workflow.screening.get_current_state(job_id).effective_attempt == previous
    assert workflow.repository.get(job_id) == before
    attempt = workflow.screening.get_history(job_id)[-1]
    assert attempt.state is ScreeningState.SKIPPED and attempt.prompt_hash == EMPTY.fingerprint


def test_optional_fields_and_no_legacy_identifier(workflow):
    job_id, _ = manual_job(workflow)
    assert workflow.repository.get(job_id)["linkedin_id"] is None
    result = run(workflow, FilterRuleSet(company=(("Lab", "company"),), location=(("Berlin", "location"),)))
    assert result.counts.passed == 1


def test_missing_and_mismatched_version_provenance(workflow):
    no_version, _ = manual_job(workflow, versioned=False)
    mismatched, _ = manual_job(workflow)
    workflow.repository.update(mismatched, {"title": "Changed outside version history"})
    result = run(workflow)
    assert result.counts.skipped == 2 and result.counts.evaluated == 0
    for job_id in (no_version, mismatched):
        assert workflow.screening.get_history(job_id)[0].input_version_id is None
        assert workflow.screening.get_current_state(job_id).state is ScreeningState.UNPROCESSED
    assert all(issue.kind is FilteringIssueKind.MISSING_VERSION for issue in result.issues)


def test_malformed_stored_value_is_skipped(workflow):
    job_id, _ = manual_job(workflow)
    with connect(workflow.repository.database_path) as db:
        db.execute("UPDATE jobs SET company=? WHERE id=?", (sqlite3.Binary(b"malformed"), job_id))
    result = run(workflow)
    assert result.counts.skipped == 1 and result.counts.evaluated == 0
    assert workflow.screening.get_history(job_id)[0].input_version_id is None


def test_configuration_is_loaded_once_and_invalid_config_writes_nothing(workflow, tmp_path):
    first, _ = observe(workflow, 1)
    second, _ = observe(workflow, 2)
    root = tmp_path / "config"
    path = write_config(root, ([], [], [], []))
    config = FilterConfigService(root)

    def edit_after_first(event):
        if event.job_id == first:
            write_config(root, (EXCLUDE.title, [], [], []))

    result = workflow.run_configured(config, options=FilteringOptions(), context=TaskContext(), progress=edit_after_first)
    assert result.counts.passed == 2 and result.rule_fingerprint == EMPTY.fingerprint
    assert all(workflow.screening.get_history(job_id)[0].prompt_hash == EMPTY.fingerprint for job_id in (first, second))
    assert workflow.run_configured(config, options=FilteringOptions(), context=TaskContext()).counts.rejected == 2
    path.write_text("raise ValueError('private')", encoding="utf-8")
    with pytest.raises(FilterConfigError):
        workflow.run_configured(config, options=FilteringOptions(), context=TaskContext())
    assert all(len(workflow.screening.get_history(job_id)) == 2 for job_id in (first, second))


@pytest.mark.parametrize("rules", [EMPTY, EXCLUDE])
def test_material_update_between_evaluation_and_persistence(workflow, monkeypatch, rules):
    job_id, original = observe(workflow, 1)
    set_prior(workflow, job_id, ScreeningState.AI_ACCEPTED)
    evaluate = filtering.evaluate_basic_filters

    def changing(*args):
        reason = evaluate(*args)
        observe(workflow, 1, description="Material change", update=True)
        return reason

    monkeypatch.setattr(filtering, "evaluate_basic_filters", changing)
    summary = run(workflow, rules)
    assert summary.counts.evaluated == summary.counts.historical_only == summary.counts.processed == 1
    assert summary.counts.passed == summary.counts.rejected == summary.counts.ai_preserved == 0
    assert summary.issues[-1].kind is FilteringIssueKind.HISTORICAL_ONLY
    assert workflow.screening.get_history(job_id)[-1].input_version_id == original
    current = workflow.screening.get_current_state(job_id)
    assert current.state is ScreeningState.UNPROCESSED and current.current_version_id != original
    assert workflow.repository.get(job_id)["processing_status"] == "UNPROCESSED"
    assert workflow.screening.list_matching_eligible_job_ids() == ()
    monkeypatch.setattr(filtering, "evaluate_basic_filters", evaluate)
    assert run(workflow, rules).counts.evaluated == 1


def test_missing_version_is_not_bound_to_new_version_at_write(workflow, monkeypatch):
    job_id, _ = manual_job(workflow, versioned=False)
    original = workflow.screening.record_deterministic_evaluation

    def create_version_then_record(*args, **kwargs):
        fields = {key: workflow.repository.get(job_id)[key] for key in ("title", "description", "company", "location")}
        with connect(workflow.repository.database_path) as db:
            db.execute("INSERT INTO job_versions(job_id,snapshot_json) VALUES(?,?)", (job_id, json.dumps(fields)))
        return original(*args, **kwargs)

    monkeypatch.setattr(workflow.screening, "record_deterministic_evaluation", create_version_then_record)
    assert run(workflow).counts.skipped == 1
    assert workflow.screening.get_history(job_id)[0].input_version_id is None
    assert workflow.screening.get_current_state(job_id).state is ScreeningState.UNPROCESSED


def test_preservation_is_decided_against_effective_decision_at_write(workflow, monkeypatch):
    job_id, _ = observe(workflow, 1)
    set_prior(workflow, job_id, ScreeningState.AI_ACCEPTED)
    evaluate = filtering.evaluate_basic_filters

    def reject_during_evaluation(*args):
        reason = evaluate(*args)
        set_prior(workflow, job_id, ScreeningState.BASIC_REJECTED)
        return reason

    monkeypatch.setattr(filtering, "evaluate_basic_filters", reject_during_evaluation)
    result = run(workflow)
    assert result.counts.passed == 1 and result.counts.ai_preserved == 0
    assert workflow.screening.get_current_state(job_id).state is ScreeningState.BASIC_PASSED
    assert workflow.screening.list_matching_eligible_job_ids() == ()


@pytest.mark.parametrize("cancel_after", [0, 1])
def test_cancellation_preserves_partial_outcomes_and_progress(workflow, cancel_after):
    ids = [observe(workflow, index)[0] for index in (1, 2, 3)]
    progress = []
    events = []
    cancelled = cancel_after == 0

    def report(event):
        nonlocal cancelled
        progress.append(event)
        if event.current == cancel_after:
            cancelled = True

    result = run(workflow, context=TaskContext(report, lambda: cancelled), progress=events.append)
    assert result.cancelled and result.selected == 3
    assert result.counts.processed == result.counts.passed == cancel_after
    assert events[-1].stage is FilteringStage.CANCELLED
    assert progress[-1].current == cancel_after and progress[-1].total == 3
    assert result.started_at <= result.completed_at
    assert [len(workflow.screening.get_history(job_id)) for job_id in ids] == [int(index < cancel_after) for index in range(3)]


def test_recoverable_evaluation_failure_is_recorded_and_other_jobs_continue(workflow, monkeypatch):
    first, _ = observe(workflow, 1)
    second, _ = observe(workflow, 2, title="Other role")
    accepted = set_prior(workflow, first, ScreeningState.AI_ACCEPTED)
    evaluate = filtering.evaluate_basic_filters

    def fail_one(job, *args):
        if job["title"] == "Research Engineer":
            raise ValueError("private details")
        return evaluate(job, *args)

    monkeypatch.setattr(filtering, "evaluate_basic_filters", fail_one)
    result = run(workflow)
    assert result.counts.processed == result.counts.evaluated == 2
    assert result.counts.failed == result.counts.passed == 1
    assert result.counts.ai_preserved == 1
    assert result.issues[0].kind is FilteringIssueKind.EVALUATION_FAILED
    assert "private details" not in repr(result.issues)
    assert workflow.screening.get_current_state(first).effective_attempt == accepted
    failed = workflow.screening.get_history(first)[-1]
    assert failed.state is ScreeningState.FAILED and failed.prompt_hash == EMPTY.fingerprint
    assert "private details" not in repr(failed)
    assert workflow.screening.get_current_state(second).state is ScreeningState.BASIC_PASSED


def test_persistence_failure_aborts_and_rolls_back_only_failing_job(workflow):
    first, _ = observe(workflow, 1)
    second, _ = observe(workflow, 2)
    third, _ = observe(workflow, 3)
    with connect(workflow.repository.database_path) as db:
        db.execute(f"""CREATE TRIGGER reject_second BEFORE UPDATE ON jobs WHEN OLD.id={second}
                       BEGIN SELECT RAISE(ABORT, 'synthetic write failure'); END""")
    with pytest.raises(sqlite3.IntegrityError, match="synthetic write failure"):
        run(workflow)
    assert workflow.screening.get_current_state(first).state is ScreeningState.BASIC_PASSED
    assert workflow.screening.get_history(second) == workflow.screening.get_history(third) == ()
    assert workflow.repository.get(second)["processing_status"] is None


def test_programming_errors_are_not_reported_as_success(workflow, monkeypatch):
    job_id, _ = observe(workflow, 1)

    def bug(*args):
        raise RuntimeError("synthetic programming error")

    monkeypatch.setattr(filtering, "evaluate_basic_filters", bug)
    with pytest.raises(RuntimeError, match="synthetic programming error"):
        run(workflow)
    assert workflow.screening.get_history(job_id) == ()


def test_local_run_does_not_import_legacy_qt_or_api_modules(workflow, monkeypatch, tmp_path):
    original_import = builtins.__import__

    def checked_import(name, *args, **kwargs):
        if name.split(".", 1)[0] in {"Filter", "config", "database", "openai", "PySide6", "selenium"}:
            raise AssertionError(f"Unexpected import: {name}")
        return original_import(name, *args, **kwargs)

    write_config(tmp_path, ([], [], [], []))
    observe(workflow, 1)
    monkeypatch.setattr(builtins, "__import__", checked_import)
    assert workflow.run_configured(FilterConfigService(tmp_path), options=FilteringOptions(), context=TaskContext()).counts.passed == 1


def test_import_in_fresh_process_has_no_legacy_qt_or_api_dependencies():
    root = Path(__file__).resolve().parents[1]
    source = """
import builtins
import sys
sys.path.insert(0, sys.argv[1])
original = builtins.__import__
def guarded(name, *args, **kwargs):
    if name.split('.', 1)[0] in {'Filter', 'config', 'database', 'openai', 'PySide6', 'selenium'}:
        raise AssertionError(name)
    return original(name, *args, **kwargs)
builtins.__import__ = guarded
from jobtool.services.filtering import FilteringWorkflow
from jobtool.services.filter_config import FilterRuleSet
assert FilterRuleSet().fingerprint
"""
    result = subprocess.run([sys.executable, "-c", source, str(root / "src")], cwd=root,
                            capture_output=True, text=True, timeout=15)
    assert result.returncode == 0, result.stderr
