"""Representative synthetic workload and reproducible local timing (no hard time threshold)."""
from contextlib import contextmanager
from dataclasses import asdict
from datetime import date
import json
from time import perf_counter

from jobtool.data import initialize, connect
from jobtool.services import analytics
from jobtool.services.analytics_contracts import AnalyticsQuery
from jobtool.services.application_generation import StageAccounting
from jobtool.services.ai_usage import AIRequestUsage, TokenUsage
from jobtool.services.matching import PAYLOAD_VERSION
from jobtool.services.screening import (ScreeningService, ScreeningStage, ScreeningState,
                                        DeterministicScreeningResult)
from test_matching_service import PROVENANCE, RULES, result
from test_screening_service import make_ai_result
from test_ui_matching import desktop


def test_representative_analytics_workload(tmp_path, monkeypatch, desktop):
    path=tmp_path/"workload.db"
    initialize(path)
    stamp="2025-01-03T12:00:00+00:00"
    later="2025-02-03T12:00:00+00:00"
    usage=(AIRequestUsage(True,TokenUsage(200,40,240,100,None)),)
    det=ScreeningService._encode_payload(ScreeningStage.DETERMINISTIC,ScreeningState.BASIC_PASSED,
                                         DeterministicScreeningResult(True))
    ai=ScreeningService._encode_payload(ScreeningStage.AI,ScreeningState.AI_ACCEPTED,make_ai_result(),
                                        request_usage=usage)
    account=StageAccounting(logical_starts=1,provider_invocations=1,potentially_sent_requests=1,
                            validated_outputs=1,persisted_artifacts=1,request_usage=usage).encode()
    fallback=StageAccounting().encode()
    start=perf_counter()
    with connect(path) as db:
        db.executemany("INSERT INTO jobs(id,title,description,company,location,country,first_seen,archived_at) VALUES(?,?,?,?,?,?,?,?)",
            ((i,"Role","Synthetic vacancy description "*25,"Example","Berlin","DE",
              stamp if i%17 else None,later if i%19==0 else None) for i in range(1,10001)))
        snapshot=json.dumps({"title":"Role","description":"Synthetic vacancy description "*25,
                             "company":"Example","location":"Berlin","country":"DE"})
        db.executemany("INSERT INTO job_versions(id,job_id,observed_at,snapshot_json) VALUES(?,?,?,?)",
                       ((i,i,stamp,snapshot) for i in range(1,10001)))
        for run in range(3):
            run_id=f"run{run}"
            db.execute("""INSERT INTO scrape_runs(id,started_at,completed_at,status,selected_searches,searches_started,
                searches_completed,jobs_discovered,new_jobs,unchanged_jobs) VALUES(?,?,?,'succeeded',1,1,1,10000,?,?)""",
                (run_id,stamp,later,10000 if run==0 else 0,0 if run==0 else 10000))
            db.executemany("INSERT INTO job_observations(job_id,scrape_run_id,observed_at,outcome) VALUES(?,?,?,?)",
                           ((i,run_id,stamp if run==0 else later,"new" if run==0 else "unchanged")
                            for i in range(1,10001)))
        for i in range(1,10001):
            db.execute("""INSERT INTO screening_runs(id,job_id,run_at,prompt_hash,input_version_id,result_json,status)
                       VALUES(?,?,?,?,?,?,'BASIC_PASSED')""",(i*2-1,i,stamp,RULES,i,det))
            db.execute("""INSERT INTO screening_runs(id,job_id,run_at,prompt_hash,provider,model,input_version_id,result_json,status)
                       VALUES(?,?,?,'prompt','fake','model',?,?,'AI_ACCEPTED')""",(i*2,i,stamp,i,ai))
            if i%20==0:
                db.execute("INSERT INTO migration_ledger VALUES('jobs.db',?,?,? ,?,'imported')",(i,i,f"synthetic{i}",stamp))
                db.execute("INSERT INTO matching_runs(job_id,status,legacy_score,legacy_level) VALUES(?,'IMPORTED',?,'Imported')",
                           (i,i%101 if i%40 else None))
            else:
                payload=json.dumps({"schema_version":PAYLOAD_VERSION,"result":asdict(result(i%101)),
                    "provenance":asdict(PROVENANCE),"superseded_reason":None,
                    "guard":{"job_id":i,"version_id":i,"screening_attempt_id":i*2,
                             "deterministic_attempt_id":i*2-1,"rule_fingerprint":RULES,"previous_success_id":None},
                    "request_usage":[asdict(x) for x in usage]})
                db.execute("""INSERT INTO matching_runs(job_id,run_at,prompt_hash,provider,model,input_version_id,result_json,status)
                           VALUES(?,?,?,?,?,?,?,'SUCCEEDED')""",(i,stamp,PROVENANCE.instructions.prompt_fingerprint,
                           PROVENANCE.configuration.provider,PROVENANCE.configuration.model,i,payload))
        for i in range(1,1001):
            db.execute("""INSERT INTO applications(id,job_id,snapshot_job_id,company_snapshot,title_snapshot,
                       country_snapshot,location_snapshot,snapshot_origin,status,created_at,updated_at,applied_at,
                       submission_recorded_at,submission_date_precision,archived_at)
                       VALUES(?,?,?,'Example','Role','DE','Berlin','canonical_verified',?,?,?,?,?,?,?)""",
                       (i,i,i,"Rejected" if i%4==0 else "Applied",stamp,later,
                        "2025-01-04" if i%11 else None,stamp,"date" if i%11 else "unknown",later if i%13==0 else None))
            # Store the historical submission assessment independently of later job scores.
            match_id=i  # matching rows were inserted in exact vacancy-ID order
            if i%11 and i%40:
                db.execute("UPDATE applications SET submission_match_json=? WHERE id=?",
                           (json.dumps({"schema_version":1,"assessment_id":match_id,"score":i%101,
                                       "origin":"legacy_import" if i%20==0 else "native"}),i))
            for e in range(5):
                kind=("submitted","response_received","interview_scheduled","interview_completed",
                      "rejection_recorded" if i%4==0 else "status_corrected")[e]
                db.execute("""INSERT INTO application_events(application_id,event_type,occurred_at,actual_occurred_at,
                    recorded_at,date_precision,previous_status,new_status) VALUES(?,?,?,?,?,'timestamp',?,?)""",
                    (i,kind,stamp if e==0 else later,stamp if e==0 else later,later,"Interview" if e==4 else None,
                     "Applied" if kind=="status_corrected" else "Rejected" if kind=="rejection_recorded" else None))
            prior_stages={}
            for j in range(2):
                run=f"app{i}-{j}"
                db.execute("""INSERT INTO application_generation_runs(id,application_id,parent_run_id,mode,status,created_at,
                    plan_json,context_json) VALUES(?,?,?,'quick','succeeded',?,'{}','{}')""",
                    (run,i,f"app{i}-0" if j else None,stamp))
                for stage in ("P01","P02","P03"):
                    cursor=db.execute("""INSERT INTO application_generation_stages(run_id,stage,attempt,status,created_at,
                        dependencies_json,accounting_json,reused_attempt_id) VALUES(?,?,1,?,?,'{}',?,?)""",
                        (run,stage,"reused" if j else "succeeded",stamp,fallback if j else account,prior_stages.get(stage)))
                    if not j:
                        prior_stages[stage]=cursor.lastrowid
    print(f"Fixture construction: {perf_counter()-start:.3f}s")
    trace=[]
    real=analytics.read_snapshot
    @contextmanager
    def counted(path):
        with real(path) as db:
            db.set_trace_callback(lambda statement: trace.append(1))
            yield db
    monkeypatch.setattr(analytics,"read_snapshot",counted)
    q=AnalyticsQuery(date(2025,3,31),rule_fingerprint=RULES,matching_provenance=PROVENANCE)
    service=analytics.AnalyticsService(path)
    for name in ("dashboard","discovery","screening","matching","applications","cohorts","strategy",
                 "generation","ai_usage","recent_activity","snapshot"):
        trace.clear()
        start=perf_counter()
        report=getattr(service,name)(q)
        print(f"{name}: {perf_counter()-start:.3f}s, {len(trace)} traced statements")
        assert len(trace)<40
    assert report.discovery.metric("total_vacancies").value==10000
    assert report.discovery.metric("observations").value==30000
    assert report.screening.metric("deterministic_attempts").value==10000
    assert report.matching.metric("native_attempts").value==9500
    assert report.applications.metric("total_applications").value==1000
    assert report.generation.metric("generation_runs").value==2000
    assert report.generation.metric("stage_attempts").value==6000
    assert report.usage[0].potentially_sent_requests==22500

    # Round 5B: exercise the same large database through the actual lazy Qt worker.
    from PySide6.QtCore import QTimer
    from PySide6.QtWidgets import QApplication
    from jobtool.ui import MainWindow
    from jobtool.services.analytics_workspace import VIEWS, read_workspace
    from jobtool.qt_analytics_charts import AggregateChart
    from jobtool.qt_dashboard_components import SubmissionChart
    from test_ui_filtering import wait_idle
    import threading
    _,provider,root=desktop
    measurements=[]; heartbeats=[]
    def measured(*args,**kwargs):
        start=perf_counter()
        value=read_workspace(*args,**kwargs)
        measurements.append((args[3],perf_counter()-start,threading.get_ident()))
        return value
    monkeypatch.setattr("jobtool.qt_analytics.read_workspace",measured)
    window=MainWindow(project_root=root,database_path=path,matching_provider_factory=provider)
    timer=QTimer();timer.setInterval(40);timer.timeout.connect(lambda:heartbeats.append(perf_counter()));timer.start()
    try:
        window.show();wait_idle(window,timeout=45)
        panel=window.analytics_panel
        window.workspace_tabs.setCurrentWidget(panel)
        for index,view in enumerate(VIEWS):
            start=perf_counter();before=len(heartbeats)
            panel.period.setCurrentText("All time");panel.tabs.setCurrentIndex(index);wait_idle(window,timeout=45)
            assert panel.data is not None and panel.data.view==view,panel.status.text()
            elapsed=perf_counter()-start
            ticks=heartbeats[before:];gap=max((b-a for a,b in zip(ticks,ticks[1:])),default=0)
            if index==4:
                assert next(c for c in panel.data.cards if c.label=="Reused generation stages").value==3000
                assert next(c for c in panel.data.cards if c.label=="Known input tokens").value==4500000
            start=perf_counter()
            page=panel.pages[view]
            for chart in (*page.findChildren(AggregateChart),*page.findChildren(SubmissionChart)):
                assert not chart.grab().isNull()
            rendering=perf_counter()-start
            start=perf_counter();panel.period.setCurrentText("Last 90 days");wait_idle(window,timeout=45)
            assert panel.data is not None and panel.data.query.start is not None
            refresh=perf_counter()-start
            print(f"Round 5B {view}: worker={measurements[-2][1]:.3f}s, ready={elapsed:.3f}s, charts={rendering:.3f}s, filter={refresh:.3f}s (worker={measurements[-1][1]:.3f}s), heartbeat count={len(ticks)} max gap={gap:.3f}s")
        assert all(t!=threading.get_ident() for _,_,t in measurements)
        assert not provider.requests
    finally:
        timer.stop()
        if window.busy:window.request_background_cancellation();wait_idle(window,timeout=45)
        window.close();QApplication.processEvents()
