import sqlite3
from contextlib import closing

import pytest

from jobtool.data import (activate_staging, backup_database, compare_import,
                          import_sources, initialize, inspect_sources, list_jobs,
                          restore_database, stage_import, validate_application_database)
from jobtool.services.screening import ScreeningOrigin, ScreeningService, ScreeningState


def legacy(path, rows):
    with closing(sqlite3.connect(path)) as db:
        db.execute("""CREATE TABLE jobs (id INTEGER PRIMARY KEY, link TEXT, title TEXT, company TEXT, location TEXT, country TEXT,
            date_text TEXT, linkedin_id TEXT, company_link TEXT, insights TEXT, description TEXT, language TEXT, LangDet TEXT,
            search_url TEXT, first_seen TEXT, last_seen TEXT, description_hash TEXT, rejected TEXT, rejection_point TEXT,
            rejection_reason TEXT, filter_reason TEXT, ai_summary TEXT, ai_job_type TEXT, ai_phd_requirement TEXT,
            ai_subject_area TEXT, ai_seniority TEXT, ai_experience_years REAL, ai_working_language TEXT, ai_decision TEXT,
            ai_bin_reason TEXT, ai_reason TEXT, processing_status TEXT, last_processed TEXT, processing_error TEXT,
            prompted TEXT, match_score INTEGER, match_level TEXT, match_strengths TEXT, match_gaps TEXT, match_reason TEXT,
            match_status TEXT, matched_at TEXT)""")
        db.executemany("INSERT INTO jobs(linkedin_id,link,title,company,location,description,first_seen,last_seen,match_score) VALUES(?,?,?,?,?,?,?,?,?)", rows)
        db.commit()


def test_initialize_and_list_jobs(tmp_path):
    target = tmp_path / "canonical.sqlite3"
    initialize(target)
    assert list_jobs(target) == []


def test_dry_run_does_not_change_sources_and_reports_conflict(tmp_path):
    a, b = tmp_path / "all_jobs.db", tmp_path / "jobs.db"
    row_a = ("42", "https://www.linkedin.com/jobs/view/42/", "Data Scientist", "Acme", "Berlin", "A long description", "2025-01-01", "2025-01-02", None)
    row_b = ("42", "https://www.linkedin.com/jobs/view/42/", "Data Scientist II", "Acme", "Berlin", "A long description", "2025-01-01", "2025-01-03", 80)
    legacy(a, [row_a]); legacy(b, [row_b])
    before_a, before_b = a.read_bytes(), b.read_bytes()
    report = inspect_sources([a, b])
    assert report["groups"]
    assert any(c["field"] == "title" for c in report["conflicts"])
    assert a.read_bytes() == before_a and b.read_bytes() == before_b


def test_conflicts_need_resolution_and_import_is_idempotent(tmp_path):
    a, b, target = tmp_path / "all_jobs.db", tmp_path / "jobs.db", tmp_path / "canonical.db"
    row_a = ("42", "https://www.linkedin.com/jobs/view/42/", "Scientist", "Acme", "Berlin", "desc", "2025-01-01", "2025-01-02", None)
    row_b = ("42", "https://www.linkedin.com/jobs/view/42/", "Scientist II", "Acme", "Berlin", "desc", "2025-01-01", "2026-01-02", 80)
    legacy(a,[row_a]); legacy(b,[row_b])
    report = inspect_sources([a,b])
    conflict = next(c for c in report["conflicts"] if c["field"] == "title")
    with pytest.raises(ValueError, match="Unresolved"):
        import_sources([a,b], target)
    resolution = {conflict["identity"] + ":title": "Scientist II"}
    import_sources([a,b], target, resolution)
    result = import_sources([a,b], target, resolution)
    assert result["jobs"] == 1 and result["imported"] == 2
    assert len(list_jobs(target)) == 1
    with sqlite3.connect(target) as db:
        assert db.execute("SELECT title FROM jobs").fetchone()[0] == "Scientist II"


def test_backup_restore_preserves_previous_active(tmp_path):
    active, backup = tmp_path / "active.db", tmp_path / "backup.db"
    initialize(active)
    with closing(sqlite3.connect(active)) as db:
        db.execute("INSERT INTO jobs(title) VALUES('before')")
        db.commit()
    backup_database(active, backup)
    with closing(sqlite3.connect(active)) as db:
        db.execute("INSERT INTO jobs(title) VALUES('after')")
        db.commit()
    prior = restore_database(backup, active)
    assert prior and prior.exists()
    with closing(sqlite3.connect(active)) as db:
        assert db.execute("SELECT title FROM jobs").fetchall() == [("before",)]


def test_import_rejects_bad_schema_without_target(tmp_path):
    bad = tmp_path / "bad.db"
    with sqlite3.connect(bad) as db:
        db.execute("CREATE TABLE other(value TEXT)")
    target = tmp_path / "target.db"
    with pytest.raises(ValueError):
        import_sources([bad], target)
    assert not target.exists()


def test_changed_source_requires_decision_and_preserves_history(tmp_path):
    source, active = tmp_path / "all_jobs.db", tmp_path / "active.db"
    row = ("10", "https://www.linkedin.com/jobs/view/10/", "Analyst", "Firm", "Berlin", "old desc", "2025-01-01", "2025-01-02", None)
    legacy(source,[row]); initialize(active)
    report = stage_import([source], active, tmp_path / "stage1.db")
    assert report["jobs"] == 1
    stage1 = tmp_path / "stage1.db"
    activate_staging(stage1,active,tmp_path / "backups")
    with closing(sqlite3.connect(source)) as db:
        db.execute("UPDATE jobs SET description='new desc' WHERE id=1"); db.commit()
    dry = compare_import([source],active)
    assert dry["source_changes"][0]["changed"] == 1
    stage2 = tmp_path / "stage2.db"
    with pytest.raises(ValueError,match="Unresolved"):
        stage_import([source],active,stage2)
    result = stage_import([source],active,stage2,source_choices={f"{source.resolve()}::1":"replace"})
    assert result["jobs"] == 1
    with closing(sqlite3.connect(stage2)) as db:
        assert db.execute("SELECT COUNT(*) FROM job_versions").fetchone()[0] == 2
        assert db.execute("SELECT description FROM jobs").fetchone()[0] == "new desc"


def test_source_removed_is_reported_not_deleted(tmp_path):
    source, target = tmp_path / "all_jobs.db", tmp_path / "canonical.db"
    row = ("12", "https://www.linkedin.com/jobs/view/12/", "Engineer", "Firm", "Oslo", "description", "2025-01-01", "2025-01-02", None)
    legacy(source,[row]); import_sources([source],target)
    with closing(sqlite3.connect(source)) as db:
        db.execute("DELETE FROM jobs"); db.commit()
    report = compare_import([source],target)
    assert report["source_changes"][0]["removed"] == 1
    import_sources([source],target)
    with closing(sqlite3.connect(target)) as db:
        assert db.execute("SELECT COUNT(*) FROM jobs").fetchone()[0] == 1
        assert db.execute("SELECT status FROM migration_ledger").fetchone()[0] == "source_removed"


def test_shortlist_values_are_matching_only_and_master_screening_once(tmp_path):
    master, shortlist, target = tmp_path / "all_jobs.db", tmp_path / "jobs.db", tmp_path / "canonical.db"
    row = ("21", "https://www.linkedin.com/jobs/view/21/", "Scientist", "Firm", "Paris", "desc", "2025-01-01", "2025-01-02", None)
    legacy(master,[row]); legacy(shortlist,[row[:-1] + (92,)])
    with closing(sqlite3.connect(master)) as db:
        db.execute("UPDATE jobs SET processing_status='FILTERED',ai_decision='KEEP',rejected='N'"); db.commit()
    with closing(sqlite3.connect(shortlist)) as db:
        db.execute("UPDATE jobs SET match_level='Strong',match_status='MATCHED',match_reason='fit'"); db.commit()
    import_sources([master,shortlist],target)
    with closing(sqlite3.connect(target)) as db:
        assert db.execute("SELECT COUNT(*) FROM screening_runs").fetchone()[0] == 1
        assert db.execute("SELECT COUNT(*) FROM matching_runs").fetchone()[0] == 1
        assert db.execute("SELECT rejected,processing_status FROM jobs").fetchone() == ('N','FILTERED')
        version_id = db.execute("SELECT id FROM job_versions").fetchone()[0]
        assert db.execute("SELECT input_version_id FROM screening_runs").fetchone()[0] == version_id


def test_imported_screening_history_is_available_to_canonical_service(tmp_path):
    source, target = tmp_path / "all_jobs.db", tmp_path / "canonical.db"
    row = ("23", "https://www.linkedin.com/jobs/view/23/", "Scientist", "Firm", "Paris",
           "Synthetic description", "2025-01-01", "2025-01-02", None)
    legacy(source, [row])
    with closing(sqlite3.connect(source)) as db:
        db.execute("UPDATE jobs SET rejected='N',processing_status='FILTERED',ai_decision='KEEP',last_processed='2025-01-03T10:00:00'")
        db.commit()
    import_sources([source], target)

    service = ScreeningService(target)
    with closing(sqlite3.connect(target)) as db:
        job_id = db.execute("SELECT id FROM jobs").fetchone()[0]
        version_id = db.execute("SELECT id FROM job_versions").fetchone()[0]
    history = service.get_history(job_id)
    assert len(history) == 1
    assert history[0].origin is ScreeningOrigin.LEGACY_IMPORT
    assert history[0].state is ScreeningState.AI_ACCEPTED
    assert history[0].input_version_id == version_id
    assert service.get_current_state(job_id).matching_eligible
    assert service.list_matching_eligible_job_ids() == (job_id,)


def test_identical_assessment_payloads_from_distinct_observations_are_preserved(tmp_path):
    source,target=tmp_path/"all_jobs.db",tmp_path/"canonical.db"
    row=("22","https://www.linkedin.com/jobs/view/22/","Scientist","Firm","Paris","desc","2025-01-01","2025-01-02",None)
    legacy(source,[row])
    with closing(sqlite3.connect(source)) as db:
        db.execute("UPDATE jobs SET rejected='N',processing_status='FILTERED',ai_decision='KEEP',last_processed='2025-01-03T10:00:00'"); db.commit()
    import_sources([source],target)
    with closing(sqlite3.connect(source)) as db:
        db.execute("UPDATE jobs SET last_processed='2025-01-04T10:00:00'"); db.commit()
    stage=tmp_path/"stage.db"
    stage_import([source],target,stage,source_choices={f"{source.resolve()}::1":"replace"})
    with closing(sqlite3.connect(stage)) as db:
        runs=db.execute("SELECT run_at,source_db,source_row_id FROM screening_runs ORDER BY run_at").fetchall()
        assert len(runs)==2
        assert runs[0][0]!=runs[1][0]
        assert all(run[1]==str(source.resolve()) and run[2]==1 for run in runs)


@pytest.mark.parametrize("choice,expected_id,excluded_id", [("31","31",None), ("linkedin:32","32","31")])
def test_identifiers_follow_explicit_mismatch_choice(tmp_path, choice, expected_id, excluded_id):
    source,target=tmp_path/"all_jobs.db",tmp_path/"canonical.db"
    row=("31","https://www.linkedin.com/jobs/view/32/","Engineer","Firm","Rome","description","2025-01-01","2025-01-02",None)
    legacy(source,[row])
    report=inspect_sources([source])
    mismatch=next(c for c in report["conflicts"] if c["field"]=="linkedin_id_vs_url")
    choice_key=mismatch["identity"]+":linkedin_id_vs_url"
    with pytest.raises(ValueError,match="Mismatched ID"):
        import_sources([source],target,{})
    import_sources([source],target,{choice_key:choice})
    with closing(sqlite3.connect(target)) as db:
        aliases=db.execute("SELECT kind,normalized FROM job_identifiers ORDER BY kind").fetchall()
        assert ('linkedin_id',expected_id) in aliases and ('url_job_id','32') in aliases
        assert ('url','https://www.linkedin.com/jobs/view/32/') in aliases
        if excluded_id:
            assert ('linkedin_id',excluded_id) not in aliases
        assert db.execute("SELECT linkedin_id FROM jobs").fetchone()[0]==expected_id


def test_identifier_collision_is_reported_and_preserved_not_ignored(tmp_path):
    source,target=tmp_path/"all_jobs.db",tmp_path/"canonical.db"
    row1=("1","https://www.linkedin.com/jobs/view/1/","One","Firm","A","description one","2025-01-01","2025-01-02",None)
    row2=("2","https://www.linkedin.com/jobs/view/1/","Two","Other","B","description two","2025-01-01","2025-01-02",None)
    legacy(source,[row1,row2])
    report=inspect_sources([source])
    mismatch=next(c for c in report["conflicts"] if c["field"]=="linkedin_id_vs_url")
    result=import_sources([source],target,{mismatch["identity"]+":linkedin_id_vs_url":"2"})
    assert len(result["identifier_collisions"])>=1
    with closing(sqlite3.connect(target)) as db:
        assert db.execute("SELECT COUNT(*) FROM jobs").fetchone()[0]==2
        assert db.execute("SELECT COUNT(*) FROM identifier_conflicts").fetchone()[0]==2
        collisions=db.execute("SELECT kind,normalized FROM identifier_conflicts").fetchall()
        assert ("url_job_id","1") in collisions
        assert ("url","https://www.linkedin.com/jobs/view/1/") in collisions


def test_invalid_record_types_and_dates_reported(tmp_path):
    source=tmp_path/"all_jobs.db"
    with closing(sqlite3.connect(source)) as db:
        db.execute("CREATE TABLE jobs (id INTEGER PRIMARY KEY, linkedin_id TEXT, link TEXT, title TEXT, company BLOB, location TEXT, description TEXT, first_seen TEXT, last_seen TEXT)")
        db.execute("INSERT INTO jobs VALUES(1,'1','https://www.linkedin.com/jobs/view/1/','Title',x'01','NY','desc','not-a-date','2025-01-01')")
        db.commit()
    report=inspect_sources([source])
    assert any(e.get("field")=="first_seen" for e in report["invalid"])
    assert any(e.get("field")=="company" for e in report["invalid"])


def test_restore_rejects_unrelated_database_without_touching_active(tmp_path):
    active,bad=tmp_path/"active.db",tmp_path/"bad.db"
    initialize(active)
    with closing(sqlite3.connect(active)) as db:
        db.execute("INSERT INTO jobs(title) VALUES('keep')"); db.commit()
    with closing(sqlite3.connect(bad)) as db:
        db.execute("CREATE TABLE unrelated(value TEXT)"); db.commit()
    with pytest.raises(ValueError,match="Not a Job Tool"):
        restore_database(bad,active)
    with closing(sqlite3.connect(active)) as db:
        assert db.execute("SELECT title FROM jobs").fetchone()[0]=="keep"


def test_activation_rejects_invalid_candidate_and_preserves_active(tmp_path):
    active,bad=tmp_path/"active.db",tmp_path/"candidate.db"
    initialize(active)
    with closing(sqlite3.connect(active)) as db:
        db.execute("INSERT INTO jobs(title) VALUES('preserve')"); db.commit()
    with closing(sqlite3.connect(bad)) as db:
        db.execute("CREATE TABLE jobs(id INTEGER)"); db.commit()
    with pytest.raises(ValueError):
        activate_staging(bad,active,tmp_path/"backups")
    with closing(sqlite3.connect(active)) as db:
        assert db.execute("SELECT title FROM jobs").fetchone()[0]=="preserve"


def test_staging_failure_never_changes_active_and_activation_keeps_recovery(tmp_path):
    source,active=tmp_path/"all_jobs.db",tmp_path/"active.db"
    row=("55","https://www.linkedin.com/jobs/view/55/","Builder","Firm","Lyon","desc","2025-01-01","2025-01-02",None)
    legacy(source,[row]); initialize(active)
    with closing(sqlite3.connect(active)) as db:
        db.execute("INSERT INTO jobs(title) VALUES('active')"); db.commit()
    with pytest.raises(RuntimeError):
        stage_import([source],active,tmp_path/"failed.db",progress=lambda *a: (_ for _ in ()).throw(RuntimeError("interrupted")))
    with closing(sqlite3.connect(active)) as db:
        assert db.execute("SELECT title FROM jobs").fetchone()[0]=="active"
    staged=tmp_path/"valid-stage.db"
    stage_import([source],active,staged)
    recovery=activate_staging(staged,active,tmp_path/"backups")
    assert recovery and validate_application_database(recovery)["jobs"]==1
    assert validate_application_database(active)["jobs"]==2


def test_changed_record_can_be_kept_without_overwriting_canonical(tmp_path):
    source,active=tmp_path/"all_jobs.db",tmp_path/"active.db"
    row=("60","https://www.linkedin.com/jobs/view/60/","Old title","Firm","Berlin","old desc","2025-01-01","2025-01-02",None)
    legacy(source,[row]); initialize(active)
    stage_import([source],active,tmp_path/"s1.db")
    activate_staging(tmp_path/"s1.db",active,tmp_path/"backups")
    with closing(sqlite3.connect(source)) as db:
        db.execute("UPDATE jobs SET title='New title'"); db.commit()
    stage=tmp_path/"s2.db"
    stage_import([source],active,stage,source_choices={f"{source.resolve()}::1":"keep"})
    with closing(sqlite3.connect(stage)) as db:
        assert db.execute("SELECT title FROM jobs").fetchone()[0]=="Old title"
        assert db.execute("SELECT status FROM migration_ledger").fetchone()[0]=="kept_changed"


def test_multiple_url_aliases_are_preserved(tmp_path):
    source,target=tmp_path/"all_jobs.db",tmp_path/"canonical.db"
    row=("70","https://www.linkedin.com/jobs/view/70/","Engineer","Firm","Prague","desc","2025-01-01","2025-01-02",None)
    legacy(source,[row]); import_sources([source],target)
    with closing(sqlite3.connect(source)) as db:
        db.execute("UPDATE jobs SET link='https://www.linkedin.com/jobs/view/70/?originalSubdomain=de'"); db.commit()
    dry=compare_import([source],target)
    assert dry["source_changes"][0]["changed"]==1
    stage=tmp_path/"stage.db"
    stage_import([source],target,stage,source_choices={f"{source.resolve()}::1":"replace"})
    with closing(sqlite3.connect(stage)) as db:
        assert db.execute("SELECT COUNT(*) FROM job_identifiers WHERE kind='url'").fetchone()[0]>=1


def test_equivalent_master_shortlist_preserves_acceptance(tmp_path):
    master, shortlist, target = (tmp_path / name for name in ('all_jobs.db', 'jobs.db', 'canonical.db'))
    row = ('42', 'https://www.linkedin.com/jobs/view/42/', 'Scientist', 'Firm', 'Paris', 'Description', '2025-01-01', '2025-01-02', None)
    legacy(master, [row])
    legacy(shortlist, [row[:-1] + (92,)])
    with closing(sqlite3.connect(master)) as db:
        db.execute("UPDATE jobs SET rejected='N', ai_decision='KEEP', processing_status='FILTERED'")
        db.commit()
    import_sources([master, shortlist], target)
    service = ScreeningService(target)
    job_id = list_jobs(target)[0]['id']
    assert service.get_current_state(job_id).matching_eligible
    assert service.list_matching_eligible_job_ids() == (job_id,)
    with closing(sqlite3.connect(target)) as db:
        assert db.execute("SELECT COUNT(*) FROM job_versions").fetchone()[0] == 1
        assert db.execute("SELECT COUNT(*) FROM migration_ledger").fetchone()[0] == 2
        assert db.execute("SELECT COUNT(*) FROM assessment_import_ledger").fetchone()[0] == 2
        assert db.execute("SELECT input_version_id FROM matching_runs").fetchone()[0] is None


@pytest.mark.parametrize("difference", [None, "normalised", "description", "title", "company", "location"])
def test_read_only_reconciliation_of_previously_imported_versions(tmp_path, difference):
    import json
    from jobtool.data import connect, _read_source
    from jobtool.services.matching import MatchingService, MatchingReadinessReason
    from jobtool.services.jobs import read_screening_snapshot

    master, shortlist, target = (tmp_path / name for name in ("all_jobs.db", "jobs.db", "canonical.db"))
    row = ("42", "https://www.linkedin.com/jobs/view/42/", "Scientist", "Firm", "Paris", "Description",
           "2025-01-01", "2025-01-02", None)
    legacy(master, [row])
    legacy(shortlist, [row[:-1] + (92,)])
    with closing(sqlite3.connect(master)) as db:
        db.execute("UPDATE jobs SET rejected='N', ai_decision='KEEP', processing_status='FILTERED'")
        db.commit()
    if difference:
        field = "description" if difference == "normalised" else difference
        value = "  ＤＥＳＣＲＩＰＴＩＯＮ  " if difference == "normalised" else "Changed value"
        with closing(sqlite3.connect(shortlist)) as db:
            db.execute(f"UPDATE jobs SET {field}=?", (value,))
            db.commit()
    report = inspect_sources([master, shortlist])
    resolutions = {c["identity"] + ":" + c["field"]: c["values"][0] for c in report["conflicts"]}
    if difference:
        field = "description" if difference == "normalised" else difference
        # Choose the master value, while preserving the original shortlist evidence.
        original = {"description": row[5], "title": row[2], "company": row[3], "location": row[4]}[field]
        resolutions = {c["identity"] + ":" + c["field"]: original for c in report["conflicts"]}
    import_sources([master, shortlist], target, resolutions)
    job = list_jobs(target)[0]["id"]
    with connect(target) as db:
        version_ids = [r[0] for r in db.execute("SELECT id FROM job_versions ORDER BY id")]
        if len(version_ids) == 1:
            # Recreate the extra version emitted by the pre-Stage-5B importer.
            raw = _read_source(shortlist)[0][0]
            db.execute("INSERT INTO job_versions(job_id,snapshot_json) VALUES(?,?)", (job, json.dumps(raw)))
        db.execute("INSERT INTO applications(job_id,created_at,updated_at) VALUES(?,?,?)",
                   (job, "2025-01-01", "2025-01-01"))
        original_history = tuple(tuple(r) for r in db.execute("SELECT * FROM screening_runs"))
        original_versions = tuple(tuple(r) for r in db.execute("SELECT * FROM job_versions"))
        original_ledgers = tuple(tuple(r) for r in db.execute("SELECT * FROM migration_ledger"))
    service = ScreeningService(target)
    eligible = difference in {None, "normalised"}
    for _ in range(2):
        state = service.get_current_state(job)
        assert state.matching_eligible is eligible
        assert service.list_matching_eligible_job_ids() == ((job,) if eligible else ())
        assert service.list_job_views()[0].state == state
        if eligible:
            assert len(state.equivalent_import_version_ids) == 2
            assert state.effective_attempt.input_version_id != state.current_version_id
            with connect(target) as db:
                assert read_screening_snapshot(db, job).version_id == state.current_version_id
            assert MatchingService(target).evaluate_readiness(job).reason is MatchingReadinessReason.DETERMINISTIC_REQUIRED
    with connect(target) as db:
        assert tuple(tuple(r) for r in db.execute("SELECT * FROM screening_runs")) == original_history
        assert tuple(tuple(r) for r in db.execute("SELECT * FROM job_versions")) == original_versions
        assert tuple(tuple(r) for r in db.execute("SELECT * FROM migration_ledger")) == original_ledgers
        assert db.execute("SELECT COUNT(*) FROM applications").fetchone()[0] == 1
    if eligible:
        from jobtool.services.screening import DeterministicScreeningResult, ScreeningMetadata
        service.record_deterministic_result(job, DeterministicScreeningResult(True),
                                            metadata=ScreeningMetadata(prompt_hash="synthetic-rules"))
        assert service.get_current_state(job).matching_eligible
        assert MatchingService(target).evaluate_readiness(job, rule_fingerprint="synthetic-rules").reason is (
            MatchingReadinessReason.PROVENANCE_UNAVAILABLE)
        service.record_deterministic_result(job, DeterministicScreeningResult(False, "Excluded"))
        assert not service.get_current_state(job).matching_eligible
        assert service.list_matching_eligible_job_ids() == ()


def test_import_reconciliation_does_not_cross_material_change_or_unverified_version(tmp_path):
    import json
    from jobtool.data import connect, _read_source

    master, shortlist, target = (tmp_path / name for name in ("all_jobs.db", "jobs.db", "canonical.db"))
    row = ("42", "https://www.linkedin.com/jobs/view/42/", "Scientist", "Firm", "Paris", "Description",
           "2025-01-01", "2025-01-02", None)
    legacy(master, [row])
    legacy(shortlist, [row[:-1] + (92,)])
    with closing(sqlite3.connect(master)) as db:
        db.execute("UPDATE jobs SET rejected='N', ai_decision='KEEP', processing_status='FILTERED'")
        db.commit()
    import_sources([master, shortlist], target)
    job = list_jobs(target)[0]["id"]
    raw = _read_source(shortlist)[0][0]
    with connect(target) as db:
        db.execute("INSERT INTO job_versions(job_id,snapshot_json) VALUES(?,?)",
                   (job, json.dumps({**raw, "description": "Intervening changed vacancy"})))
        db.execute("INSERT INTO job_versions(job_id,snapshot_json) VALUES(?,?)", (job, json.dumps(raw)))
    service = ScreeningService(target)
    assert not service.get_current_state(job).matching_eligible
    assert service.list_matching_eligible_job_ids() == ()
    assert len(service.get_current_state(job).equivalent_import_version_ids) == 1


def test_equivalent_import_preserves_native_rejection_and_projection(tmp_path):
    from jobtool.data import connect
    from jobtool.services.screening import DeterministicScreeningResult

    master, shortlist, target = (tmp_path / name for name in ("all_jobs.db", "jobs.db", "canonical.db"))
    row = ("42", "https://www.linkedin.com/jobs/view/42/", "Scientist", "Firm", "Paris", "Description",
           "2025-01-01", "2025-01-02", None)
    legacy(master, [row])
    legacy(shortlist, [row[:-1] + (92,)])
    with closing(sqlite3.connect(master)) as db:
        db.execute("UPDATE jobs SET rejected='N', ai_decision='KEEP', processing_status='FILTERED'")
        db.commit()
    import_sources([shortlist], target)
    job = list_jobs(target)[0]["id"]
    service = ScreeningService(target)
    rejection = service.record_deterministic_result(job, DeterministicScreeningResult(False, "Excluded"))
    import_sources([master, shortlist], target)
    state = service.get_current_state(job)
    assert state.effective_attempt == rejection
    assert state.latest_attempt.inapplicable_reason == "native_rejection_preserved"
    assert not state.matching_eligible and service.list_matching_eligible_job_ids() == ()
    with connect(target) as db:
        assert db.execute("SELECT COUNT(*) FROM job_versions").fetchone()[0] == 1
        assert db.execute("SELECT processing_status FROM jobs").fetchone()[0] == "BASIC_REJECTED"


def test_reverse_order_equivalent_import_updates_master_projection(tmp_path):
    master, shortlist, target = (tmp_path / name for name in ("all_jobs.db", "jobs.db", "canonical.db"))
    row = ("42", "https://www.linkedin.com/jobs/view/42/", "Scientist", "Firm", "Paris", "Description",
           "2025-01-01", "2025-01-02", None)
    legacy(master, [row])
    legacy(shortlist, [row[:-1] + (92,)])
    with closing(sqlite3.connect(master)) as db:
        db.execute("UPDATE jobs SET rejected='N', ai_decision='KEEP', processing_status='FILTERED'")
        db.commit()
    import_sources([shortlist, master], target)
    service = ScreeningService(target)
    job = list_jobs(target)[0]["id"]
    assert service.get_current_state(job).matching_eligible
    assert service.list_matching_eligible_job_ids() == (job,)
    with closing(sqlite3.connect(target)) as db:
        assert db.execute("SELECT COUNT(*) FROM job_versions").fetchone()[0] == 1
        assert db.execute("SELECT ai_decision,processing_status FROM jobs").fetchone() == ("KEEP", "FILTERED")


def test_equivalent_import_rollback_preserves_history_and_ledgers(tmp_path):
    master, shortlist, target = (tmp_path / name for name in ("all_jobs.db", "jobs.db", "canonical.db"))
    row = ("42", "https://www.linkedin.com/jobs/view/42/", "Scientist", "Firm", "Paris", "Description",
           "2025-01-01", "2025-01-02", None)
    legacy(master, [row])
    legacy(shortlist, [row[:-1] + (92,)])
    with closing(sqlite3.connect(master)) as db:
        db.execute("UPDATE jobs SET rejected='N', ai_decision='KEEP', processing_status='FILTERED'")
        db.commit()
    import_sources([master], target)

    def contents():
        with closing(sqlite3.connect(target)) as db:
            return [db.execute(f"SELECT * FROM {table}").fetchall() for table in
                    ("jobs", "job_versions", "screening_runs", "matching_runs", "migration_ledger", "assessment_import_ledger")]

    before = contents()
    def fail(*args):
        raise RuntimeError("Synthetic import interruption")
    with pytest.raises(RuntimeError, match="Synthetic import interruption"):
        import_sources([shortlist], target, progress=fail)
    assert contents() == before
    import_sources([shortlist], target)
    assert len(contents()[1]) == 1


def test_source_reversion_does_not_reactivate_old_imported_keep(tmp_path):
    source, target = tmp_path / "all_jobs.db", tmp_path / "canonical.db"
    row = ("42", "https://www.linkedin.com/jobs/view/42/", "Scientist", "Firm", "Paris", "Description",
           "2025-01-01", "2025-01-02", None)
    legacy(source, [row])
    with closing(sqlite3.connect(source)) as db:
        db.execute("UPDATE jobs SET rejected='N', ai_decision='KEEP', processing_status='FILTERED'")
        db.commit()
    import_sources([source], target)
    job = list_jobs(target)[0]["id"]
    service = ScreeningService(target)
    assert service.get_current_state(job).matching_eligible
    choices = {f"{source.resolve()}::1": "replace"}
    for description, decision, rejected in (("Changed description", "BIN", "Y"), ("Description", "KEEP", "N")):
        with closing(sqlite3.connect(source)) as db:
            db.execute("UPDATE jobs SET description=?,ai_decision=?,rejected=?", (description, decision, rejected))
            db.commit()
        import_sources([source], target, source_choices=choices)
        assert not service.get_current_state(job).matching_eligible
        assert service.list_matching_eligible_job_ids() == ()
    with closing(sqlite3.connect(target)) as db:
        assert db.execute("SELECT COUNT(*) FROM job_versions").fetchone()[0] == 3
        assert db.execute("SELECT COUNT(*) FROM screening_runs").fetchone()[0] == 2
