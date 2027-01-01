"""Hand-calculated canonical analytics fixtures; no real data or provider."""
from dataclasses import replace
from datetime import date, datetime, timezone
import json
import sqlite3

import pytest

from jobtool.data import connect, initialize
from jobtool.services.analytics import AnalyticsService
from jobtool.services.analytics_contracts import AnalyticsQuery, Period, RecordScope, ScorePopulation
from jobtool.services.analytics_queries import calendar_date, series, describe, read_snapshot
from jobtool.services.applications import ApplicationService, EventType, RecruitmentStatus
from jobtool.services.application_generation import StageAccounting, RequestCheckpoint
from jobtool.services.ai_usage import AIRequestUsage, TokenUsage
from jobtool.services.matching import MatchingService, MatchingFailure
from jobtool.services.screening import DeterministicScreeningResult, ScreeningMetadata, ScreeningService, ScreeningStage
from test_screening_service import add_scraped_job, update_scraped_job, make_ai_result
from test_matching_service import RULES, PROVENANCE, accept, guard, result

Q=AnalyticsQuery(max(date(2026,12,31), date.today(), datetime.now(timezone.utc).date()),rule_fingerprint=RULES,matching_provenance=PROVENANCE,
                 ai_identity=("fake","model","prompt"))
JAN=date(2025,1,1)
MAR=date(2025,3,31)


@pytest.fixture
def database(tmp_path):
    p=tmp_path/"canonical.db"
    initialize(p)
    return p


def counts(stats):
    return {m.id:m.value for m in stats.metrics}


def test_empty_and_read_only(database,tmp_path):
    service=AnalyticsService(database)
    before=database.read_bytes()
    snapshot=service.snapshot(replace(Q,start=JAN,end=MAR))
    assert counts(snapshot.discovery)["total_vacancies"]==0
    assert counts(snapshot.matching)["scores"]==0
    assert snapshot.applications.rate("interview").fraction is None
    assert [b.count for b in snapshot.applications.series[1].buckets]==[0,0,0]
    assert snapshot.usage[0].tokens[0].total is None
    assert snapshot.activity==()
    assert counts(service.dashboard(Q).summary)["awaiting_matching"]==0
    assert database.read_bytes()==before
    assert not (tmp_path/"Applications").exists()
    with read_snapshot(database) as db:
        with pytest.raises(sqlite3.OperationalError):
            db.execute("INSERT INTO jobs(title) VALUES('blocked')")
    missing=tmp_path/"missing.db"
    with pytest.raises(sqlite3.OperationalError):
        AnalyticsService(missing).snapshot(Q)
    assert not missing.exists()


def test_discovery_repeated_versions_and_import(database):
    job,_=add_scraped_job(database)
    update_scraped_job(database,description="second version")
    with connect(database) as db:
        db.execute("UPDATE jobs SET first_seen='2025-01-03' WHERE id=?",(job,))
        db.execute("UPDATE job_observations SET observed_at='2025-02-01'")
        db.execute("INSERT INTO jobs(title,archived_at) VALUES('Historical','2025-02-02')")
        imported=db.execute("SELECT max(id) FROM jobs").fetchone()[0]
        db.execute("INSERT INTO migration_ledger VALUES('jobs.db',1,?,'hash','2025-02-02','imported')",(imported,))
    a=AnalyticsService(database)
    q=replace(Q,start=date(2025,2,1),end=date(2025,2,28))
    d=counts(a.discovery(q))
    assert (d["total_vacancies"],d["observations"],d["discovered"],d["previously_known_observed_again"])==(2,2,0,1)
    assert d["multiple_recorded_versions"]==1 and d["unknown_discovery_dates"]==1
    assert counts(a.discovery(replace(q,include_archived_jobs=False)))["total_vacancies"]==1
    assert counts(a.discovery(replace(q,scope=RecordScope.IMPORTED)))["total_vacancies"]==1


def test_screening_matching_and_submission_snapshot(database):
    job,_=add_scraped_job(database)
    screen=ScreeningService(database)
    accept(screen,job)
    match=MatchingService(database)
    zero=match.record_success(guard(match,job),result(0),request_usage=(AIRequestUsage(True,TokenUsage(0,0,0)),)).attempt
    a=AnalyticsService(database)
    assert a.matching(Q).descriptive[0].mean==0
    app=ApplicationService(database)
    one=app.create_from_job(job)
    # Use the actual captured assessment's calendar date for submission.
    submission_date=zero.run_at[:10]
    app.record_submission(one.id,submission_date,assessment_id=zero.attempt_id)
    match.record_success(guard(match,job),result(95))
    match.record_failed_attempt(job,MatchingFailure("transport","private diagnostic"))
    screen.record_deterministic_result(job,DeterministicScreeningResult(True),metadata=ScreeningMetadata(prompt_hash=RULES))
    assert counts(a.screening(Q))["deterministic_successful"]==2
    assert a.matching(Q).descriptive[0].mean==95
    assert a.matching(replace(Q,score_population=ScorePopulation.ATTEMPTS)).descriptive[0].mean==47.5
    assert any(g.key=="native:0-39" and g.submitted==1 for g in a.strategy(Q))
    assert "private diagnostic" not in repr(a.snapshot(Q))
    update_scraped_job(database,description="new material")
    assert counts(a.matching(Q))["applicable_native"]==0


def test_recruitment_rates_events_cohorts_corrections(database):
    service=ApplicationService(database)
    ids=[service.create_manual(company="Example",title=f"Role {i}",notes="private notes").id for i in range(7)]
    for i in ids[:5]:
        service.record_submission(i,"2025-01-15")
    service.record_submission(ids[5],None,historical_unknown=True)
    service.record_recruitment_event(ids[0],EventType.INTERVIEW_COMPLETED,occurred_at="2025-02-01")
    service.record_recruitment_event(ids[0],EventType.INTERVIEW_COMPLETED,occurred_at="2025-02-10")
    service.record_recruitment_event(ids[0],EventType.REJECTION,occurred_at="2025-02-15")
    service.record_recruitment_event(ids[1],EventType.OFFER,occurred_at="2025-02-02")
    service.record_recruitment_event(ids[2],EventType.INTERVIEW_COMPLETED,occurred_at="2025-02-03")
    service.change_status(ids[2],RecruitmentStatus.APPLIED,correction=True,note="incorrect interview",occurred_at="2025-02-04")
    service.record_recruitment_event(ids[3],EventType.WITHDRAWAL,occurred_at="2025-01-20")
    service.correct_submission(ids[3],None,reason="mistaken record",reverse=True)
    service.record_recruitment_event(ids[4],EventType.NO_RESPONSE,occurred_at="2025-02-01")
    with connect(database) as db:
        db.execute("UPDATE applications SET created_at='2025-01-01'")
    a=AnalyticsService(database)
    stats=a.applications(Q)
    assert stats.rate("interview").numerator==1 and stats.rate("interview").denominator==5
    assert stats.rate("offer").fraction==0.2
    assert stats.rate("rejection").fraction==0.2
    assert stats.rate("withdrawal").fraction==0
    assert stats.rate("recorded_response").fraction==0
    assert counts(stats)["interview_events"]==2
    assert counts(stats)["interview_event_applications"]==1
    assert counts(stats)["unknown_submission_dates"]==1
    assert counts(stats)["corrected_events_excluded"]==2
    assert stats.rate("preparation_to_submission").fraction==5/7
    assert stats.rate("interview").small_sample
    cohort=a.cohorts(replace(Q,start=JAN,end=date(2025,1,31)))[0]
    assert (cohort.submitted,cohort.interviewed,cohort.offered,cohort.rejected)==(4,1,1,1)
    before=a.cohorts(replace(Q,reference_date=date(2025,1,31)))[0]
    assert before.interviewed==before.offered==0
    assert "private notes" not in repr(a.snapshot(Q))
    service.correct_submission(ids[0],"2025-02-01",reason="correct date")
    assert [g.submitted for g in a.cohorts(Q)]==[3,1]


def test_document_generation_usage_and_interruption(database):
    app=ApplicationService(database).create_manual(company="Example",title="Synthetic")
    stamp="2025-01-04T12:00:00+00:00"
    usage=AIRequestUsage(True,TokenUsage(10,5,15,3,2))
    settled=StageAccounting(logical_starts=1,provider_invocations=1,potentially_sent_requests=1,
                            validated_outputs=1,persisted_artifacts=1,request_usage=(usage,))
    unknown=StageAccounting(logical_starts=1,request_checkpoints=(RequestCheckpoint(1,"a"*64,stamp,"start"),))
    receipt=StageAccounting(logical_starts=1,provider_invocations=1,potentially_sent_requests=1,
        request_checkpoints=(RequestCheckpoint(1,"b"*64,stamp,"start"),
            RequestCheckpoint(1,"b"*64,stamp,"return",True,True,TokenUsage(0,0,0))))
    local=StageAccounting()
    with connect(database) as db:
        for i,parent in (("parent",None),("child","parent")):
            db.execute("""INSERT INTO application_generation_runs(id,application_id,parent_run_id,mode,status,created_at,
                       plan_json,context_json) VALUES(?,?,?,'quick','succeeded',?,?,?)""",
                       (i,app.id,parent,stamp,json.dumps({"schema_version":1,"data":{"inputs":{"configuration":{"model":"synthetic"}},
                       "stages":[{"stage":"P05","action":"local_fallback"}]}}),"{}"))
        for run,stage,state,account in (("parent","P01","succeeded",settled),("parent","P02","interrupted",unknown),
                ("parent","P03","interrupted",receipt),("parent","P05","succeeded",local),("child","P01","reused",settled)):
            db.execute("""INSERT INTO application_generation_stages(run_id,stage,attempt,status,created_at,dependencies_json,accounting_json)
                        VALUES(?,?,1,?,?,'{}',?)""",(run,stage,state,stamp,account.encode()))
        db.execute("""INSERT INTO application_documents(application_id,document_type,file_path,version,generated_at,origin,
                   file_format,registered_at,publication_status) VALUES(?,'cv','C:/private/secret.tex',1,?,'user','tex',?,'published')""",
                   (app.id,stamp,stamp))
        doc=db.execute("SELECT max(id) FROM application_documents").fetchone()[0]
        db.execute("""INSERT INTO application_events(application_id,document_id,event_type,occurred_at,recorded_at)
                   VALUES(?,?,'document_approved',?,?)""",(app.id,doc,stamp,stamp))
    a=AnalyticsService(database)
    total=a.ai_usage(Q)[0]
    assert total.potentially_sent_requests==3 and total.responses_received==2
    assert total.provider_invocations_recorded==2 and total.uncertain_requests==1
    tokens={x.field:x for x in total.tokens}
    assert tokens["total_tokens"].total==15 and tokens["total_tokens"].reported_requests==2
    assert tokens["total_tokens"].missing_requests==1
    assert tokens["cached_input_tokens"].total==3 and tokens["reasoning_tokens"].total==2
    assert counts(a.generation(Q))["linked_resume_runs"]==1
    assert counts(a.generation(Q))["local_fallback_stages"]==1
    assert counts(a.generation(Q))["approved_documents"]==1
    assert counts(a.applications(Q))["submitted"]==0
    assert "secret.tex" not in repr(a.snapshot(Q))


@pytest.mark.parametrize("period,expected",[(Period.DAY,date(2024,2,29)),(Period.WEEK,date(2024,2,26)),
    (Period.MONTH,date(2024,2,1)),(Period.QUARTER,date(2024,1,1)),(Period.YEAR,date(2024,1,1))])
def test_calendar(period,expected):
    day=date(2024,2,29)
    q=AnalyticsQuery(date(2024,12,31),start=day,end=day,period=period)
    result=series("calendar",[day,None,date(2024,3,1)],q)
    assert [(b.start,b.count) for b in result.buckets]==[(expected,1)]
    assert result.unknown_dates==1
    assert calendar_date("2024-03-31T00:30:00+02:00")==date(2024,3,30)
    assert calendar_date("2024-03-31","date")==date(2024,3,31)
    assert calendar_date("2024-03-31","unknown") is None


def test_statistics_and_query_validation():
    d=describe("score",[0,10,20,30])
    assert (d.mean,d.median,d.q1,d.q3)==(15,15,7.5,22.5)
    assert d.population_sd==pytest.approx(11.180339887)
    assert describe("empty",[]).mean is None
    with pytest.raises(ValueError):
        replace(Q,start=MAR,end=JAN)
    with pytest.raises(ValueError):
        replace(Q,score_min=70,score_max=60)
    with pytest.raises(ValueError):
        series("excessive",[],replace(Q,start=date(1900,1,1),period=Period.DAY))

def test_imported_missing_and_zero_are_separate_from_native(database):
    first,_=add_scraped_job(database,"201")
    second,_=add_scraped_job(database,"202")
    screen=ScreeningService(database)
    for job in (first,second):
        accept(screen,job)
    with connect(database) as db:
        db.execute("INSERT INTO matching_runs(job_id,status,legacy_score,legacy_level,run_at) VALUES(?,'IMPORTED',0,'Very weak','2025-01-03')",(first,))
        db.execute("INSERT INTO matching_runs(job_id,status,legacy_level,run_at) VALUES(?,'IMPORTED','Unverified','2025-01-03')",(second,))
    service=AnalyticsService(database)
    assert service.matching(Q).descriptive[0].count==0
    imported=service.matching(replace(Q,score_population=ScorePopulation.IMPORTED))
    assert imported.descriptive[0].mean==0
    assert imported.descriptive[0].excluded==1
    assert counts(imported)["imported_protected"]==2
    assert counts(imported)["awaiting_matching"]==0
    assert counts(imported)["unknown_assessment_dates"]==2
    assert service.ai_usage(Q)[0].potentially_sent_requests==0


def test_native_superseded_and_failed_attempts_not_effective(database):
    job,_=add_scraped_job(database)
    screen=ScreeningService(database)
    accept(screen,job)
    match=MatchingService(database)
    old_guard=guard(match,job)
    update_scraped_job(database,description="changed")
    match.record_success(old_guard,result(83),request_usage=(AIRequestUsage(True,TokenUsage(2,3,5)),))
    screen.record_failed_attempt(job,ScreeningStage.DETERMINISTIC,"local","not a rejection")
    a=AnalyticsService(database)
    stats=a.matching(Q)
    assert counts(stats)["superseded_attempts"]==1
    assert counts(stats)["validated_success_attempts"]==1
    assert counts(stats)["applicable_native"]==0
    assert counts(a.screening(Q))["deterministic_failed"]==1
    assert a.screening(Q).rate("deterministic_attempt_rejection").fraction==0
    assert a.ai_usage(Q)[0].tokens[2].total==5


def test_multiple_attempts_archives_and_funnel_cohort(database):
    job,_=add_scraped_job(database)
    with connect(database) as db:
        db.execute("UPDATE jobs SET first_seen='2025-01-01'")
    app=ApplicationService(database)
    one=app.create_from_job(job)
    two=app.create_from_job(job)
    manual=app.create_manual(company="Example",title="Manual")
    for record in (one,two,manual):
        app.record_submission(record.id,"2025-02-01")
    app.record_recruitment_event(one.id,EventType.INTERVIEW_COMPLETED,occurred_at="2025-03-01")
    app.record_recruitment_event(one.id,EventType.OFFER,occurred_at="2025-03-05")
    app.set_archived(two.id,True)
    service=AnalyticsService(database)
    assert counts(service.applications(Q))["submitted"]==3
    assert counts(service.applications(replace(Q,include_archived_applications=False)))["submitted"]==2
    assert counts(service.applications(replace(Q,manual=True)))["submitted"]==1
    assert service.applications(Q).rate("interview_to_offer").fraction==1
    f=counts(service.funnel(replace(Q,start=JAN,end=date(2025,1,31))))
    assert f["inventory_submitted"]==1 and f["cohort_discovered"]==1
    assert f["cohort_submitted"]==0 and f["submitted_without_current_match"]==1 and f["manual_submitted"]==1
    assert sum(g.submitted for g in service.strategy(Q) if g.dimension=="submission_score_band")==3


def test_negative_exact_timestamp_and_unknown_date(database):
    service=ApplicationService(database)
    app=service.create_manual(company="Example",title="Role")
    service.record_submission(app.id,"2025-01-03T14:00:00+00:00")
    service.record_recruitment_event(app.id,EventType.INTERVIEW_COMPLETED,occurred_at="2025-01-03T13:00:00+00:00")
    service.record_recruitment_event(app.id,EventType.RESPONSE,occurred_at=None)
    a=AnalyticsService(database)
    s=a.applications(Q)
    assert counts(s)["inconsistent_event_dates"]==1
    assert s.rate("interview").fraction==0
    assert s.rate("recorded_response").fraction==1
    response=next(d for d in s.descriptive if d.id=="submission_to_response")
    assert response.count==0 and response.excluded==1
    jan=a.applications(replace(Q,start=JAN,end=date(2025,1,31)))
    response_series=next(x for x in jan.series if x.id=="response_events")
    assert response_series.unknown_dates==1 and response_series.buckets[0].count==0


def test_zero_sent_invocation_and_zero_reported_usage(database):
    stamp="2025-01-03T12:00:00+00:00"
    app=ApplicationService(database).create_manual(company="Example",title="Role")
    no_sent=StageAccounting(logical_starts=1,provider_invocations=1,
        request_checkpoints=(RequestCheckpoint(1,"a"*64,stamp,"start"),
            RequestCheckpoint(1,"a"*64,stamp,"return",False,False,error_code="local_error")))
    zero=StageAccounting(logical_starts=1,provider_invocations=1,potentially_sent_requests=1,
                         request_usage=(AIRequestUsage(True,TokenUsage(total_tokens=0)),))
    with connect(database) as db:
        db.execute("""INSERT INTO application_generation_runs(id,application_id,mode,status,created_at,plan_json,context_json)
            VALUES('p10',?,'finalise','failed',?,'{}','{}')""",(app.id,stamp))
        for attempt,a in enumerate((no_sent,zero),1):
            db.execute("""INSERT INTO application_generation_stages(run_id,stage,attempt,status,created_at,dependencies_json,accounting_json)
                VALUES('p10','P10',?,'failed',?,'{}',?)""",(attempt,stamp,a.encode()))
    a=AnalyticsService(database)
    total=a.ai_usage(Q)[0]
    assert total.provider_invocations_recorded==2 and total.potentially_sent_requests==1
    assert total.tokens[2].total==0 and total.tokens[2].reported_requests==1
    assert total.any_usage_reported_requests==1 and total.requests_without_any_reported_usage==0
    assert any(g.key=="p10_finalisation" and g.potentially_sent_requests==1 for g in a.ai_usage(Q))


def test_consistent_snapshot_across_concurrent_writer(database):
    with read_snapshot(database) as db:
        assert db.execute("SELECT COUNT(*) FROM jobs").fetchone()[0]==0
        with connect(database) as writer:
            writer.execute("INSERT INTO jobs(title) VALUES('Synthetic')")
        assert db.execute("SELECT COUNT(*) FROM jobs").fetchone()[0]==0
    assert counts(AnalyticsService(database).discovery(Q))["total_vacancies"]==1


def test_analytics_does_not_invoke_provider_or_create_storage(database,monkeypatch):
    from pathlib import Path
    from jobtool.services import application_checkpoints, ai_screening_provider, ai_matching_provider, ai_application_provider
    def forbidden(*args,**kwargs):
        raise AssertionError("Analytics must not execute providers or create directories")
    with monkeypatch.context() as patch:
        patch.setattr(Path,"mkdir",forbidden)
        for module in (ai_screening_provider,ai_matching_provider,ai_application_provider):
            for name in dir(module):
                if name.startswith("OpenAI") and name.endswith("Provider"):
                    patch.setattr(module,name,forbidden)
        # Read-only accounting recovery is permitted; no filesystem reconciliation is called.
        patch.setattr(application_checkpoints.DurableCheckpoints,"start",forbidden)
        AnalyticsService(database).snapshot(Q)

def test_discovery_future_inconsistent_first_seen_not_prior(database):
    job,_=add_scraped_job(database)
    with connect(database) as db:
        db.execute("UPDATE jobs SET first_seen='2025-03-01' WHERE id=?",(job,))
        db.execute("UPDATE job_observations SET observed_at='2025-02-01',outcome='unchanged' WHERE job_id=?",(job,))
        db.execute("UPDATE scrape_runs SET started_at='2025-02-01',completed_at='2025-02-01'")
    a=AnalyticsService(database).discovery(replace(Q,start=date(2025,2,1),end=date(2025,2,28)))
    assert counts(a)["previously_known_observed_again"]==0
    assert counts(a)["reobserved_unique"]==1
    assert len(a.scrape_run_points)==1 and a.scrape_run_points[0].new_vacancies==1


def test_same_day_prior_offer_not_duration(database):
    from jobtool.services.analytics_recruitment import Recruitment
    r=Recruitment({},True,date(2025,1,1),date(2025,1,1),
        {"interview":[date(2025,1,3)],"offer":[date(2025,1,3),date(2025,1,4)]},
        (("interview",date(2025,1,3),"interview_completed","2025-01-03T14:00:00+00:00"),
         ("offer",date(2025,1,3),"offer_received","2025-01-03T12:00:00+00:00"),
         ("offer",date(2025,1,4),"offer_received","2025-01-04T12:00:00+00:00")),
        0,0,True,0,())
    assert r.interview_offer and r.interview_offer_days()==1
