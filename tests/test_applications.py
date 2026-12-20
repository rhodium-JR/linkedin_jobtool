"""Synthetic canonical v5 application-domain and migration regressions."""
from contextlib import closing, contextmanager
from dataclasses import replace
from datetime import date
from concurrent.futures import ThreadPoolExecutor
import json
import sqlite3
import time

import pytest

from jobtool import data
from jobtool.services import applications
from jobtool.services.applications import (ApplicationError, ApplicationService, EventType, RecruitmentStatus)
from jobtool.services.application_generation import (ApplicationGenerationService, DocumentOrigin, DocumentRole,
    GenerationMode, PublicationStatus, RunStatus, StageAccounting, StageStatus)
from jobtool.services.ai_usage import AIRequestUsage, TokenUsage


HASH = "a" * 64
HASH2 = "b" * 64
STAMP = "2025-01-02T12:00:00+00:00"
DATE = "2025-02-01"


def make_v4(path):
    # Exact pre-v5 base DDL, with meaningful old data and no new tables.
    with closing(sqlite3.connect(path)) as db:
        db.executescript(data.V4_SCHEMA)
        db.execute("INSERT INTO schema_version VALUES(4)")
        db.execute("INSERT INTO app_meta VALUES('application_id','linkedin-job-tool')")
        db.execute("INSERT INTO jobs(id,title,company) VALUES(11,'Old job','Example')")
        db.execute("INSERT INTO job_versions(id,job_id,snapshot_json) VALUES(12,11,'{}')")
        db.execute("INSERT INTO matching_runs(id,job_id,status,legacy_score,legacy_level) VALUES(13,11,'IMPORTED',82,'Original level')")
        db.execute("INSERT INTO applications(id,job_id,status,created_at,updated_at,notes) VALUES(15,11,'Unknown old outcome',?,?,?)", (STAMP, STAMP, 'old notes'))
        db.execute("INSERT INTO application_documents(id,application_id,document_type,file_path,version,generated_at,metadata_json) VALUES(16,15,'CV','old.tex',3,?,?)", (STAMP, '{"old":true}'))
        db.execute("INSERT INTO application_events(id,application_id,document_id,event_type,occurred_at) VALUES(17,15,16,'old-event',?)", (STAMP,))
        db.commit()
    return path


@pytest.fixture
def services(tmp_path):
    db = tmp_path / "canonical.sqlite3"
    data.initialize(db)
    return db, ApplicationService(db), ApplicationGenerationService(db)


def manual(service, title="Researcher"):
    return service.create_manual(company="Example", title=title, description="Synthetic description")


def vacancy(path, title="Synthetic scientist"):
    fields = {"title": title, "company": "Example", "description": "Synthetic job", "location": "Paris", "country": "FR", "url": "https://example.test/job"}
    with data.connect(path) as db:
        cursor = db.execute("INSERT INTO jobs(title,company,description,location,country,url) VALUES(?,?,?,?,?,?)", tuple(fields.values()))
        job_id = cursor.lastrowid
        version_id = db.execute("INSERT INTO job_versions(job_id,snapshot_json) VALUES(?,?)", (job_id, json.dumps(fields))).lastrowid
        match_id = db.execute("INSERT INTO matching_runs(job_id,status,legacy_score,legacy_level,run_at) VALUES(?,'IMPORTED',83,'Original inconsistent level',?)", (job_id, STAMP)).lastrowid
    return job_id, version_id, match_id


def test_fresh_migration_and_legacy_preservation(tmp_path):
    path = make_v4(tmp_path / "old.sqlite3")
    with closing(sqlite3.connect(path)) as db:
        original = {t: db.execute(f"SELECT * FROM {t}").fetchall() for t in ("applications", "application_documents", "application_events", "matching_runs", "job_versions")}
        columns = {t: len(rows[0]) for t, rows in original.items()}
    data.initialize(path)
    assert data.validate_application_database(path)["schema_version"] == 5
    backups = list(tmp_path.glob("*pre-v5-migration*"))
    assert len(backups) == 1 and data.validate_application_database(backups[0], allowed_versions=(4,))["schema_version"] == 4
    with closing(sqlite3.connect(path)) as db:
        for table, rows in original.items():
            assert [r[:columns[table]] for r in db.execute(f"SELECT * FROM {table}")] == rows
    service = ApplicationService(path)
    old = service.get(15)
    assert old.status is None and old.raw_status == "Unknown old outcome"
    assert old.vacancy.version_id is None and old.vacancy.origin == "legacy_unknown"
    assert not old.submitted and old.storage_key
    docs = ApplicationGenerationService(path).document_history(15)
    assert docs[0].version == 3 and docs[0].content_hash is None and docs[0].actual_created_at is None
    assert service.event_history(15)[0].actual_occurred_at is None
    data.initialize(path)
    assert ApplicationService(path).get(15).storage_key == old.storage_key
    assert len(list(tmp_path.glob("*pre-v5-migration*"))) == 1


def test_migration_failure_rolls_back_and_retains_backup(tmp_path, monkeypatch):
    path = make_v4(tmp_path / "old.sqlite3")
    original = data.migrate_application_schema
    def fail(db):
        original(db)
        raise RuntimeError("synthetic migration interruption")
    monkeypatch.setattr(data, "migrate_application_schema", fail)
    with pytest.raises(RuntimeError):
        data.initialize(path)
    assert data.validate_application_database(path, allowed_versions=(4,))["schema_version"] == 4
    with closing(sqlite3.connect(path)) as db:
        assert not db.execute("SELECT 1 FROM sqlite_master WHERE name='application_generation_runs'").fetchone()
    assert len(list(tmp_path.glob("*pre-v5-migration*"))) == 1


def test_restore_v4_then_v5_and_failed_activation(tmp_path, monkeypatch):
    old = make_v4(tmp_path / "old.sqlite3")
    original = old.read_bytes()
    active = tmp_path / "active.sqlite3"
    data.initialize(active)
    existing = manual(ApplicationService(active))
    prior = data.restore_database(old, active)
    assert old.read_bytes() == original
    assert ApplicationService(prior).get(existing.id).storage_key == existing.storage_key
    restored = ApplicationService(active).get(15)
    v5 = tmp_path / "backup.sqlite3"
    data.backup_database(active, v5)
    data.restore_database(v5, active)
    assert ApplicationService(active).get(15).storage_key == restored.storage_key
    def fail(_):
        raise RuntimeError("replacement interrupted")
    monkeypatch.setattr(data, "_prepare_replacement", fail)
    with pytest.raises(RuntimeError):
        data.restore_database(old, active)
    assert ApplicationService(active).get(15).storage_key == restored.storage_key


def test_future_schema_rejected_without_modification(tmp_path):
    path = make_v4(tmp_path / "future.sqlite3")
    with closing(sqlite3.connect(path)) as db:
        db.execute("UPDATE schema_version SET version=99"); db.commit()
    before = path.read_bytes()
    with pytest.raises(ValueError):
        data.initialize(path)
    with pytest.raises(ValueError):
        data.restore_database(path, tmp_path / "unused.sqlite3")
    assert path.read_bytes() == before


def test_transient_windows_replacement_lock_is_retried_without_deletion(tmp_path, monkeypatch):
    active, staged = tmp_path / "active.db", tmp_path / "stage.db"
    data.initialize(active)
    data.initialize(staged)
    old = manual(ApplicationService(active), "Old")
    new = manual(ApplicationService(staged), "New")
    original_replace = type(active).replace
    calls = []
    def replace_once(source, target):
        if not calls:
            calls.append(source)
            error = PermissionError("Synthetic Windows file lock")
            error.winerror = 5
            raise error
        return original_replace(source, target)
    monkeypatch.setattr(type(active), "replace", replace_once)
    prior = data.restore_database(staged, active)
    assert len(calls) == 1 and ApplicationService(active).get(new.id).storage_key == new.storage_key
    assert ApplicationService(prior).get(old.id).storage_key == old.storage_key


def test_application_snapshots_duplicate_and_matching_survive_vacancy_removal(services):
    path, app, _ = services
    job, version, match = vacancy(path)
    a = app.create_from_job(job, version_id=version, assessment_id=match)
    b = app.create_from_job(job)
    assert a.id != b.id and a.storage_key != b.storage_key and len(app.find_for_job(job)) == 2
    assert a.vacancy.description == "Synthetic job" and a.vacancy.country == "FR"
    match_data = json.loads(a.preparation_match_json)
    assert match_data["score"] == 83 and match_data["level"] == "Original inconsistent level"
    app.record_submission(a.id, DATE, assessment_id=match)
    with data.connect(path) as db:
        db.execute("UPDATE jobs SET title='Edited' WHERE id=?", (job,))
        db.execute("DELETE FROM jobs WHERE id=?", (job,))
    stored = app.get(a.id)
    assert stored.job_id is None and stored.vacancy.original_job_id == job
    assert stored.vacancy.title == "Synthetic scientist" and stored.vacancy.version_id == version
    assert json.loads(stored.submission_match_json)["assessment_id"] == match


def test_manual_and_invalid_cross_vacancy_associations(services):
    path, app, _ = services
    first, version, _ = vacancy(path)
    second, other_version, other_match = vacancy(path, "Other")
    with pytest.raises(ApplicationError):
        app.create_from_job(first, version_id=other_version)
    with pytest.raises(ApplicationError):
        app.create_from_job(first, assessment_id=other_match)
    a = manual(app)
    assert a.job_id is None and a.vacancy.version_id is None and a.status is RecruitmentStatus.PREPARING
    with pytest.raises(ApplicationError):
        app.record_submission(a.id, DATE, assessment_id=other_match)
    with pytest.raises(ApplicationError):
        app.create_manual(title="", company="Example")


def test_native_assessment_freshness_and_submission_snapshot(services):
    from test_matching_service import PROVENANCE, accept, guard, result
    from test_screening_service import add_scraped_job, update_scraped_job
    from jobtool.services.matching import MatchingService
    from jobtool.services.screening import ScreeningService
    path, app, _ = services
    job, version = add_scraped_job(path)
    accept(ScreeningService(path), job)
    matching = MatchingService(path)
    first = matching.record_success(guard(matching, job), result(82)).attempt
    outdated = replace(PROVENANCE, evidence=replace(PROVENANCE.evidence, fingerprint="0" * 64))
    a = app.create_from_job(job, assessment_id=first.attempt_id, current_matching_provenance=outdated)
    context = json.loads(a.preparation_match_json)
    assert context["score"] == 82 and context["freshness"]["evidence"] == "outdated"
    assert context["provenance"]["configuration"]["model"] == "synthetic-model"
    with pytest.raises(ApplicationError, match="postdates"):
        app.record_submission(a.id, "2000-01-01", assessment_id=first.attempt_id)
    submitted = app.record_submission(a.id, date.today().isoformat(), assessment_id=first.attempt_id)
    second = matching.record_success(guard(matching, job), result(95)).attempt
    app.set_preparation_assessment(a.id, second.attempt_id)
    assert app.get(a.id).submission_match_json == submitted.submission_match_json
    update_scraped_job(path)
    historical = app.create_from_job(job, assessment_id=first.attempt_id)
    assert json.loads(historical.preparation_match_json)["applicability"] == "historical"
    assert app.get(a.id).vacancy.version_id == version


def test_explicit_submission_and_flexible_lifecycle(services):
    _, app, _ = services
    a = manual(app)
    with pytest.raises(ApplicationError):
        app.change_status(a.id, RecruitmentStatus.APPLIED)
    with pytest.raises(ApplicationError):
        app.change_status(a.id, RecruitmentStatus.REJECTED)
    with pytest.raises(ApplicationError):
        app.record_submission(a.id, None)
    result = app.record_submission(a.id, DATE)
    assert result.applied_at == DATE and result.submission_date_precision == "date" and result.submitted
    app.record_recruitment_event(a.id, EventType.NO_RESPONSE, occurred_at="2025-03-01")
    assert app.record_recruitment_event(a.id, EventType.RESPONSE, occurred_at="2025-03-02").status is RecruitmentStatus.APPLIED
    app.record_recruitment_event(a.id, EventType.INTERVIEW_SCHEDULED, occurred_at="2025-03-05")
    app.record_recruitment_event(a.id, EventType.INTERVIEW_COMPLETED, occurred_at="2025-03-05")
    app.record_recruitment_event(a.id, EventType.INTERVIEW_COMPLETED, occurred_at="2025-03-06")
    assert app.change_status(a.id, RecruitmentStatus.OFFER).status is RecruitmentStatus.OFFER
    assert app.get(a.id).applied_at == DATE
    with pytest.raises(ApplicationError):
        app.record_submission(a.id, DATE)
    assert app.correct_submission(a.id, "2025-01-31", reason="Correct date").applied_at == "2025-01-31"
    assert app.set_archived(a.id, True).status is RecruitmentStatus.OFFER
    assert not app.list_summaries() and len(app.list_summaries(include_archived=True)) == 1
    assert app.set_archived(a.id, False).archived_at is None
    assert app.correct_submission(a.id, None, reason="Erroneously recorded", reverse=True).status is RecruitmentStatus.PREPARING
    assert app.get(a.id).applied_at is None
    assert len([e for e in app.event_history(a.id) if e.event_type == EventType.INTERVIEW_COMPLETED.value]) == 2


def test_unknown_dates_and_transaction_rollback(services, monkeypatch):
    _, app, _ = services
    a = manual(app)
    historical = app.record_submission(a.id, None, historical_unknown=True)
    assert historical.submitted and historical.applied_at is None and historical.submission_date_precision == "unknown"
    def fail(*args, **kwargs):
        raise RuntimeError("event insertion failed")
    monkeypatch.setattr(applications, "append_event", fail)
    with pytest.raises(RuntimeError):
        app.change_status(a.id, RecruitmentStatus.INTERVIEW)
    assert app.get(a.id).status is RecruitmentStatus.APPLIED


def test_document_versions_publication_approval_pdf_and_submission(services):
    _, app, gen = services
    a = manual(app)
    draft = gen.register_document(a.id, document_type="cv", file_path="test/a.tex", origin=DocumentOrigin.USER,
                                  role=DocumentRole.DRAFT, file_format="tex")
    assert draft.version == 1 and draft.publication_status is PublicationStatus.PENDING
    with pytest.raises(ApplicationError):
        gen.approve_document(a.id, draft.id)
    gen.complete_publication(a.id, draft.id, content_hash=HASH)
    assert gen.approve_document(a.id, draft.id).approved
    edited = gen.register_document(a.id, document_type="CV", file_path="test/b.tex", origin=DocumentOrigin.USER,
                                  role=DocumentRole.EDITED, file_format="tex", parent_id=draft.id)
    assert edited.version == 2 and not edited.approved
    gen.complete_publication(a.id, edited.id, failed=True)
    pdf = gen.register_document(a.id, document_type="cv", file_path="test/a.pdf", origin=DocumentOrigin.COMPILED,
                                role=DocumentRole.COMPILED, file_format="pdf", source_document_id=draft.id,
                                content_hash=HASH2, publication=PublicationStatus.PUBLISHED)
    assert pdf.version == 3 and pdf.source_document_id == draft.id
    with pytest.raises(ApplicationError):
        gen.complete_publication(a.id, draft.id, content_hash=HASH2)
    assert app.get(a.id).status is RecruitmentStatus.PREPARING
    result = app.record_submission(a.id, DATE, document_ids=(draft.id, pdf.id))
    assert [r["document_id"] for r in json.loads(result.submission_documents_json)] == [draft.id, pdf.id]
    assert app.list_summaries()[0].approved_documents == 1


def test_document_reference_and_import_conflicts(services):
    _, app, gen = services
    a, b = manual(app), manual(app, "Other")
    old = gen.register_document(a.id, document_type="cover_letter", file_path="legacy/letter.tex", origin=DocumentOrigin.IMPORTED,
                                role=DocumentRole.IMPORTED, file_format="tex", publication=PublicationStatus.HISTORICAL)
    assert old.actual_created_at is None and old.content_hash is None and old.date_precision == "unknown"
    kwargs = dict(document_type="cover_letter", file_path="legacy/new.tex", origin=DocumentOrigin.USER, role=DocumentRole.EDITED, file_format="tex")
    with pytest.raises(ApplicationError):
        gen.register_document(b.id, **kwargs, parent_id=old.id)
    with pytest.raises(ApplicationError):
        gen.register_document(a.id, **{**kwargs, "file_path": "LEGACY/letter.tex"})
    ledger = gen.register_import(a.id, source_identity="archive", item_identity="letter", document_id=old.id, confirmed=True)
    assert gen.register_import(a.id, source_identity="archive", item_identity="letter", document_id=old.id, confirmed=True) == ledger
    with pytest.raises(ApplicationError):
        gen.register_import(b.id, source_identity="archive", item_identity="letter")
    assert app.get(a.id).status is RecruitmentStatus.PREPARING


def test_document_version_allocation_is_transactional_under_concurrency(services):
    _, app, gen = services
    a = manual(app)
    def create(i):
        return gen.register_document(a.id, document_type="cv", file_path=f"concurrent/{i}.tex",
                                     origin=DocumentOrigin.USER, role=DocumentRole.DRAFT, file_format="tex").version
    with ThreadPoolExecutor(max_workers=4) as executor:
        versions = tuple(executor.map(create, range(16)))
    assert sorted(versions) == list(range(1, 17))


def test_generation_attempt_retry_reuse_interrupt_and_accounting(services):
    _, app, gen = services
    a = manual(app)
    run = gen.create_run(a.id, GenerationMode.FULL, plan={"prompt_hash": HASH})
    gen.transition_run(run.id, RunStatus.RUNNING)
    stage = gen.create_stage(run.id, "P01", input_hash=HASH, contract_version=1)
    gen.transition_stage(stage.id, StageStatus.RUNNING)
    usage = StageAccounting(logical_starts=1, provider_invocations=1, potentially_sent_requests=1,
                            request_usage=(AIRequestUsage(False, TokenUsage()),))
    gen.record_stage_accounting(stage.id, usage)
    interrupted = gen.transition_stage(stage.id, StageStatus.INTERRUPTED)
    assert StageAccounting.decode(interrupted.accounting_json).expenditure_uncertain
    assert StageAccounting.decode(interrupted.accounting_json).provider_invocations == 1
    retry = gen.create_stage(run.id, "P01", input_hash=HASH, contract_version=1)
    assert retry.attempt == 2
    gen.transition_stage(retry.id, StageStatus.RUNNING)
    success = gen.transition_stage(retry.id, StageStatus.SUCCEEDED, artifact_ref="artifacts/p01.json", output_hash=HASH2,
        accounting=StageAccounting(logical_starts=1, provider_invocations=1, potentially_sent_requests=1, validated_outputs=1,
            persisted_artifacts=1, request_usage=(AIRequestUsage(True, TokenUsage(input_tokens=0, output_tokens=None)),)))
    assert StageAccounting.decode(success.accounting_json).request_usage[0].tokens.output_tokens is None
    gen.transition_run(run.id, RunStatus.SUCCEEDED)
    with pytest.raises(ApplicationError):
        gen.transition_run(run.id, RunStatus.RUNNING)
    with pytest.raises(ApplicationError):
        gen.transition_stage(retry.id, StageStatus.RUNNING)
    resumed = gen.create_run(a.id, GenerationMode.QUICK, plan={}, parent_run_id=run.id)
    gen.transition_run(resumed.id, RunStatus.RUNNING)
    reuse = gen.create_stage(resumed.id, "P01", input_hash=HASH, contract_version=1)
    result = gen.transition_stage(reuse.id, StageStatus.REUSED, reused_attempt_id=retry.id)
    assert result.output_hash == HASH2 and result.accounting_json is None
    gen.transition_run(resumed.id, RunStatus.SUCCEEDED)
    assert app.get(a.id).status is RecruitmentStatus.PREPARING


def test_invalid_stage_metadata_and_relationships(services):
    _, app, gen = services
    a, b = manual(app), manual(app, "Other")
    with pytest.raises(ApplicationError):
        gen.create_run(a.id, GenerationMode.FULL, plan={"prompt_hash": "invalid"})
    run = gen.create_run(a.id, GenerationMode.FULL, plan={})
    stage = gen.create_stage(run.id, "P02")
    with pytest.raises(ApplicationError):
        gen.transition_stage(stage.id, StageStatus.RUNNING)
    gen.transition_run(run.id, RunStatus.RUNNING)
    with pytest.raises(ApplicationError):
        gen.transition_run(run.id, RunStatus.CANCELLED)
    with pytest.raises(ApplicationError):
        gen.register_document(b.id, document_type="cv", file_path="x.tex", origin=DocumentOrigin.AI, role=DocumentRole.DRAFT,
                              file_format="tex", run_id=run.id, stage_id=stage.id)
    gen.transition_stage(stage.id, StageStatus.CANCELLED)
    assert gen.transition_run(run.id, RunStatus.CANCELLED).status is RunStatus.CANCELLED


def test_accounting_cannot_erase_prior_usage_and_partial_run_preserves_results(services):
    _, app, gen = services
    a = manual(app)
    run = gen.create_run(a.id, GenerationMode.FULL, plan={})
    gen.transition_run(run.id, RunStatus.RUNNING)
    stage = gen.create_stage(run.id, "P01", input_hash=HASH, contract_version=1)
    gen.transition_stage(stage.id, StageStatus.RUNNING)
    usage = StageAccounting(logical_starts=1, provider_invocations=1, potentially_sent_requests=1,
                            request_usage=(AIRequestUsage(True, TokenUsage(total_tokens=5)),), validated_outputs=1)
    gen.record_stage_accounting(stage.id, usage)
    with pytest.raises(ApplicationError):
        gen.record_stage_accounting(stage.id, StageAccounting())
    gen.transition_stage(stage.id, StageStatus.SUCCEEDED, artifact_ref="p01.json", output_hash=HASH2,
                         accounting=replace(usage, persisted_artifacts=1))
    failed = gen.create_stage(run.id, "P02")
    gen.transition_stage(failed.id, StageStatus.FAILED, accounting=StageAccounting(local_failures=1))
    assert gen.transition_run(run.id, RunStatus.PARTIAL).status is RunStatus.PARTIAL
    assert StageAccounting.decode(gen.get_stage(stage.id).accounting_json).request_usage[0].tokens.total_tokens == 5


def test_summary_query_is_constant_with_substantial_history(services, monkeypatch):
    path, app, _ = services
    with data.connect(path) as db:
        for i in range(1, 301):
            db.execute("INSERT INTO applications(id,company_snapshot,title_snapshot,created_at,updated_at) VALUES(?,?,?,?,?)", (i, "Example", f"Role {i}", STAMP, STAMP))
            for j in range(1, 11):
                db.execute("INSERT INTO application_documents(application_id,document_type,file_path,version,generated_at) VALUES(?,?,?,?,?)", (i, "cv", f"{i}/{j}.tex", j, STAMP))
                db.execute("INSERT INTO application_events(application_id,event_type,occurred_at,recorded_at) VALUES(?,?,?,?)", (i, "synthetic", STAMP, STAMP))
                db.execute("INSERT INTO application_generation_runs(id,application_id,mode,status,created_at,plan_json,context_json) VALUES(?,?,?,?,?,?,?)", (f"run-{i}-{j}", i, "full", "failed", STAMP, "{}", "{}"))
    traced = []
    @contextmanager
    def trace(*args, **kwargs):
        with data.connect(*args, **kwargs) as db:
            db.set_trace_callback(traced.append)
            yield db
    monkeypatch.setattr(applications, "connect", trace)
    start = time.perf_counter()
    summaries = app.list_summaries()
    elapsed = time.perf_counter() - start
    assert len(summaries) == 300 and all(s.document_count == 10 and s.latest_run_status == "failed" for s in summaries)
    assert sum(sql.lstrip().upper().startswith("WITH") for sql in traced) == 1
    assert len(traced) == 1
    print(f"300 applications, 3000 documents, 3000 events, 3000 generation runs: {len(traced)} query, {elapsed:.3f}s")
