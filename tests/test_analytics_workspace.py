"""Round 5B analytical projections and native lazy workspace regression."""
from dataclasses import replace
from datetime import date,timedelta
from pathlib import Path
from time import perf_counter
import csv,json,os,threading
import pytest
from PySide6.QtWidgets import QApplication, QPushButton
from PySide6.QtCore import QTimer
from jobtool.data import connect,initialize
from jobtool.services.analytics import AnalyticsService
from jobtool.services.analytics_contracts import Period
from jobtool.services.analytics_workspace import VIEWS,workspace_query,score_band,read_workspace
from jobtool.services.applications import ApplicationService,EventType,RecruitmentStatus
from jobtool.services.contracts import TaskContext,TaskCancelled
from jobtool.services.matching import MatchingService
from jobtool.services.screening import ScreeningService
from jobtool.qt_analytics import export_table
from test_matching_service import RULES,PROVENANCE,accept,guard,result
from test_screening_service import add_scraped_job
from test_ui_matching import desktop,ready_job,native,imported
from test_ui_filtering import wait_idle,wait_until

TODAY=date(2026,12,27)
Q=workspace_query('All time',TODAY,rule_fingerprint=RULES,matching_provenance=PROVENANCE)

@pytest.fixture
def db(tmp_path):
    path=tmp_path/'canonical.db';initialize(path);return path


def table(report,title):return next(t for t in report.tables if t.title==title)
def card(report,title):return next(c for c in report.cards if c.label==title)
def report(db,view,q=Q,**kw):return AnalyticsService(db).workspace_report(q,view,**kw)


def test_empty_calendar_and_cancellation(db):
    assert workspace_query('Last 90 days',TODAY).start==date(2026,9,29)
    assert workspace_query('Last 90 days',TODAY).period is Period.WEEK
    assert workspace_query('This year',TODAY).period is Period.MONTH
    for agg,p in [('Daily',Period.DAY),('Weekly',Period.WEEK),('Monthly',Period.MONTH)]:
        q=workspace_query('Custom date range',TODAY,date(2026,12,1),TODAY,agg)
        assert q.period is p
        t=report(db,VIEWS[0],q);assert card(t,'Applications submitted').value==0
        assert all(row[2]==0 for row in table(t,'Submission activity').rows)
        assert 'zero baseline' in card(t,'Change vs previous period').detail
    before=db.read_bytes()
    for view in VIEWS:assert report(db,view).view==view
    assert db.read_bytes()==before
    with pytest.raises(TaskCancelled):report(db,VIEWS[0],context=TaskContext(cancellation_check=lambda:True))


def test_actual_submission_dates_comparisons_and_export(db,tmp_path):
    a=ApplicationService(db)
    def add(company,day):
        app=a.create_manual(company=company,title='Synthetic role');a.record_submission(app.id,day,historical_unknown=day is None);return app.id
    first=add('Example','2026-12-21');second=add('example','2026-12-27');third=add('Other','2026-12-14');unknown=add('Unknown',None)
    a.create_manual(company='Not submitted',title='Preparation')
    q=workspace_query('Last 7 days',TODAY);r=report(db,VIEWS[0],q)
    assert card(r,'Applications submitted').ids==(first,second)
    assert card(r,'Distinct employers').value==1
    assert card(r,'Applications / week').value==2
    assert card(r,'Change vs previous period').value=='+1' and '+100.0%' in card(r,'Change vs previous period').detail
    assert [row[2] for row in table(r,'Submission activity').rows]==[1,0,0,0,0,0,1]
    assert card(report(db,VIEWS[0]),'Applications submitted').ids==(first,second,third,unknown)
    path=tmp_path/'export.csv';export_table(path,r,table(r,'Submission activity'),'Example filter')
    with path.open(encoding='utf-8-sig',newline='') as stream:rows=list(csv.reader(stream))
    assert rows[1]==['Period','2026-12-21','2026-12-27','daily'] and rows[-1][-1]=='2'


def test_outcomes_rounds_corrections_and_response_dates(db):
    a=ApplicationService(db);items=[]
    for i in range(5):
        app=a.create_manual(company='Example',title=f'Role {i}');a.record_submission(app.id,'2026-10-01' if i<4 else None,historical_unknown=i==4);items.append(app.id)
    one,two,three,four,unknown=items
    a.record_recruitment_event(one,EventType.RESPONSE,occurred_at='2026-10-08')
    a.record_recruitment_event(one,EventType.INTERVIEW_SCHEDULED,occurred_at='2026-10-15',interview_round=1)
    a.record_recruitment_event(one,EventType.INTERVIEW_SCHEDULED,occurred_at='2026-10-16',interview_round=1)
    a.record_recruitment_event(one,EventType.INTERVIEW_COMPLETED,occurred_at='2026-10-16',interview_round=1)
    a.record_recruitment_event(one,EventType.INTERVIEW_COMPLETED,occurred_at='2026-10-30',interview_round=3)
    with connect(db) as c:event=c.execute("SELECT max(id) FROM application_events WHERE application_id=? AND event_type='interview_completed'",(one,)).fetchone()[0]
    a.correct_interview_round(one,event,2,reason='Synthetic correction')
    a.record_recruitment_event(one,EventType.REJECTION,occurred_at='2026-11-01')
    a.record_recruitment_event(two,EventType.NO_RESPONSE,occurred_at='2026-12-01')
    a.record_recruitment_event(three,EventType.OFFER,occurred_at='2026-10-21')
    a.record_recruitment_event(four,EventType.INTERVIEW_COMPLETED,occurred_at='2026-11-02',interview_round=None)
    a.record_recruitment_event(unknown,EventType.RESPONSE,occurred_at=None)
    r=report(db,VIEWS[1]);outcomes=table(r,'Current outcomes');assert sum(x[1] for x in outcomes.rows)==5
    assert next(x for x in outcomes.rows if x[0]=='Confirmed rejection')[1]==1
    assert next(x for x in outcomes.rows if x[0]=='No response')[1]==1
    assert card(r,'Recorded employer response').value=='40.0%'
    assert card(r,'Median response days').value==7
    assert table(r,'Interview rounds').rows[:3]==(('First',1,1,'Unavailable'),('Second',1,1,'1/1'),('Third',0,0,'0/1'))
    assert table(r,'Observed elapsed time (days)').rows[0]==('Response',1,7,7,1)
    mature=report(db,VIEWS[1],replace(Q,minimum_follow_up_days=60))
    assert card(mature,'Recorded employer response').value=='25.0%'
    assert 'small sample' in card(mature,'Interview rate').detail


def test_score_snapshot_origin_and_cohort_funnel(db):
    job,_=add_scraped_job(db);s=ScreeningService(db);accept(s,job);m=MatchingService(db)
    old=m.record_success(guard(m,job),result(0)).attempt;a=ApplicationService(db)
    one=a.create_from_job(job);a.record_submission(one.id,old.run_at[:10],assessment_id=old.attempt_id)
    latest=m.record_success(guard(m,job),result(90)).attempt
    two=a.create_from_job(job);a.record_submission(two.id,latest.run_at[:10],assessment_id=latest.attempt_id)
    manual=a.create_manual(company='Manual',title='Unknown score');a.record_submission(manual.id,'2026-12-01')
    # Synthetic fixture simulates recorded, explicitly imported submission provenance.
    with connect(db) as c:
        c.execute("UPDATE applications SET submission_match_json=? WHERE id=?",(json.dumps({'assessment_id':old.attempt_id,'score':70,'origin':'legacy_import'}),manual.id))
        c.execute("UPDATE jobs SET first_seen='2026-12-01'")
    q=replace(Q,reference_date=max(TODAY,date.fromisoformat(latest.run_at[:10])))
    r=report(db,VIEWS[2],q);t=table(r,'Recruitment by submission score')
    assert t.rows[0][1]==1 and t.rows[3][1]==1 and t.rows[5][1]==1
    assert card(report(db,VIEWS[2],q,assessment_origin='legacy_import'),'Scored submissions').ids==(manual.id,)
    assert card(report(db,VIEWS[2],q,submission_score_range=(0,0)),'Scored submissions').ids==(one.id,)
    for value,label in [(0,'0–39'),(39,'0–39'),(40,'40–59'),(59,'40–59'),(60,'60–69'),(69,'60–69'),(70,'70–79'),(79,'70–79'),(80,'80–89'),(89,'80–89'),(90,'90–100'),(100,'90–100'),(None,'Unknown')]:assert score_band(value)==label
    funnel=table(report(db,VIEWS[3],q),'Discovery cohort funnel');values=[r[1] for r in funnel.rows];assert values==sorted(values,reverse=True) and values[-1]==1


def test_native_tabs_lazy_controls_drill_and_screenshots(desktop,monkeypatch):
    w,provider,_=desktop;p=w.analytics_panel;real=read_workspace;calls=[]
    def tracked(*args,**kwargs):calls.append((args[3],threading.get_ident()));return real(*args,**kwargs)
    monkeypatch.setattr('jobtool.qt_analytics.read_workspace',tracked)
    a=ApplicationService(w.db_path)
    from jobtool.services.ai_usage import AIRequestUsage,TokenUsage
    from jobtool.services.matching_config import MatchingConfigService
    from jobtool.services.filter_config import FilterConfigService
    ms=MatchingService(w.db_path)
    provenance=MatchingConfigService(w.project_root).prepare().provenance
    rules=FilterConfigService(w.project_root).load().fingerprint
    for i,score in enumerate((48,63,70,76,82,89,93,97)):
        job=ready_job(w,f'Synthetic vacancy {i}')
        g=ms.capture_guard(job,rule_fingerprint=rules,provenance=provenance)
        attempt=ms.record_success(g,result(score),request_usage=(AIRequestUsage(True,TokenUsage(200+i*10,40,240+i*10)),)).attempt
        record=a.create_from_job(job);a.record_submission(record.id,date.today().isoformat(),assessment_id=attempt.attempt_id)
        if i>3:a.record_recruitment_event(record.id,EventType.INTERVIEW_SCHEDULED,occurred_at=date.today().isoformat(),interview_round=1)
        if i==7:a.record_recruitment_event(record.id,EventType.OFFER,occurred_at=date.today().isoformat())
    imported(w,ready_job(w,'Synthetic historical vacancy'),score=83)
    with connect(w.db_path) as c:
        for i,row in enumerate(c.execute('SELECT id FROM jobs ORDER BY id').fetchall()):
            c.execute('UPDATE jobs SET first_seen=? WHERE id=?',((date.today()-timedelta(days=i*4)).isoformat(),row['id']))
    for i in range(8):
        app=a.create_manual(company='Example '+str(i%3),title='Synthetic role');a.record_submission(app.id,(date.today()-timedelta(days=i*9)).isoformat())
        if i%3==0:a.record_recruitment_event(app.id,EventType.RESPONSE,occurred_at=date.today().isoformat())
        if i%4==0:a.record_recruitment_event(app.id,EventType.INTERVIEW_COMPLETED,occurred_at=date.today().isoformat(),interview_round=1)
    w.show();wait_idle(w,timeout=20);assert w.workspace_tabs.currentWidget() is w.dashboard_panel and not calls
    w.workspace_tabs.setCurrentWidget(p);wait_idle(w,timeout=20);assert p.data.view==VIEWS[0] and len(calls)==1
    for i,view in enumerate(VIEWS):
        start=perf_counter();p.tabs.setCurrentIndex(i);wait_idle(w,timeout=20);assert p.data is not None,p.status.text();assert p.data.view==view
        print(f'{view}: load {perf_counter()-start:.3f}s')
        for width,height in ((820,600),(1040,700),(1248,704)):
            w.resize(width,height);QApplication.processEvents();assert (w.width(),w.height())==(width,height),(view,w.size())
            root=os.environ.get('JOBTOOL_ANALYTICS_SCREENSHOTS')
            if root and width in (820,1248):
                start=perf_counter();pix=w.grab();assert pix.save(str(Path(root)/f'Analytics_{i+1}_{width}x{height}.png'));print(f'{view} {width}: render {perf_counter()-start:.3f}s')
    assert len(calls)==5 and all(t!=threading.get_ident() for _,t in calls)
    p.tabs.setCurrentIndex(2);wait_idle(w,timeout=20);p.origin.setCurrentIndex(4);p.score_enabled.setChecked(True);p.maturity.setCurrentIndex(2);p.reset_filters();wait_idle(w,timeout=20)
    assert p.data.query.minimum_follow_up_days==0 and not p.score_enabled.isChecked() and p.origin.currentData() is None
    p.tabs.setCurrentIndex(0);wait_idle(w,timeout=20);c=card(p.data,'Applications submitted');p.drill(c.target,c.ids,c.label);wait_idle(w,timeout=20)
    assert w.workspace_tabs.currentWidget() is w.applications_panel and w.applications_panel.dashboard_ids==frozenset(c.ids)
    assert not provider.requests


def test_stale_refresh_and_global_gate(desktop,monkeypatch):
    w,provider,_=desktop;p=w.analytics_panel;real=read_workspace;started=threading.Event();release=threading.Event();calls=[]
    def slow(*args,**kwargs):
        ctx=args[5];calls.append(args[3]);started.set()
        while not release.wait(.01):ctx.raise_if_cancelled()
        return real(*args,**kwargs)
    monkeypatch.setattr('jobtool.qt_analytics.read_workspace',slow)
    w.show();wait_idle(w,timeout=20);w.workspace_tabs.setCurrentWidget(p);wait_until(started.is_set);assert w.busy and not w.database_button.isEnabled()
    p.period.setCurrentIndex(1);p.tabs.setCurrentIndex(1);QApplication.processEvents();assert len(calls)==1
    release.set();wait_idle(w,timeout=20);assert p.data.view==VIEWS[1] and len(calls)==2
    release.clear();started.clear();p.refresh_button.click();wait_until(started.is_set);w.request_background_cancellation();wait_idle(w,timeout=20);assert p.data is None and 'cancelled' in p.status.text()
    release.clear();started.clear();p.refresh_button.click();wait_until(started.is_set);w._database_replaced();assert p.data is None
    release.set();wait_idle(w,timeout=20);assert p.data is not None and not p.dirty and not provider.requests
