"""Round 5A synthetic dashboard regression and native Windows checks."""
from dataclasses import replace
from datetime import date, timedelta
from pathlib import Path
from types import SimpleNamespace
import os
import threading
import time
import json

import pytest
from PySide6.QtCore import QTimer, QDate, Qt
from PySide6.QtWidgets import QApplication

from jobtool.data import connect, initialize
from jobtool.services.analytics import AnalyticsService
from jobtool.services.analytics_contracts import Period
from jobtool.services.analytics_dashboard import reporting_query, read_dashboard, PERIODS
from jobtool.services.applications import ApplicationService, EventType, RecruitmentStatus
from jobtool.services.contracts import TaskContext, TaskCancelled
from jobtool.services.matching import MatchingService, MatchingFailure
from jobtool.services.screening import ScreeningService, DeterministicScreeningResult, ScreeningMetadata
from test_matching_service import RULES, PROVENANCE, accept, guard, result
from test_ui_filtering import add_job, mark_basic, wait_idle, wait_until
from test_ui_matching import desktop, native, imported, ready_job, change_version

TODAY = date(2026, 12, 27)

@pytest.fixture
def db(tmp_path):
    path=tmp_path/'dashboard.sqlite3'; initialize(path); return path


def query(label=PERIODS[0], start=None, end=None):
    return replace(reporting_query(label,TODAY,start,end),rule_fingerprint=RULES,
                   ai_identity=('fake','model','prompt'),matching_provenance=PROVENANCE)


def add(db,title,when='2026-12-23',*,archived=False):
    j=add_job(SimpleNamespace(db_path=db),title,archived=archived)
    with connect(db) as c:c.execute('UPDATE jobs SET first_seen=? WHERE id=?',(when,j))
    return j


def summary(db,q=None):return AnalyticsService(db).operational_dashboard(q or query())


def test_periods_and_empty_dashboard(db):
    for label,start,period in ((PERIODS[0],date(2026,12,21),Period.DAY),(PERIODS[1],date(2026,11,28),Period.DAY),
            (PERIODS[2],date(2026,12,1),Period.DAY),(PERIODS[3],date(2026,1,1),Period.MONTH),(PERIODS[4],None,Period.MONTH)):
        q=query(label); assert q.start==start and q.period is period
    assert query(PERIODS[-1],date(2026,8,1),TODAY).period is Period.WEEK
    with pytest.raises(ValueError):query(PERIODS[-1],TODAY,TODAY+timedelta(days=1))
    data=summary(db)
    assert all(p.count==0 for p in data.populations)
    assert len(data.submissions.buckets)==7 and not any(b.count for b in data.submissions.buckets)
    assert not data.activity
    assert not summary(db,query(PERIODS[4])).submissions.buckets
    with pytest.raises(TaskCancelled):AnalyticsService(db).operational_dashboard(query(),context=TaskContext(cancellation_check=lambda:True))


def test_discovery_good_matches_and_processing_queues(db):
    s=ScreeningService(db); m=MatchingService(db)
    basic=add(db,'Basic queue','2026-12-21'); ai=add(db,'AI queue','2026-12-27')
    s.record_deterministic_result(ai,DeterministicScreeningResult(True),metadata=ScreeningMetadata(prompt_hash=RULES))
    rejected=add(db,'Rejected');s.record_deterministic_result(rejected,DeterministicScreeningResult(False,'Synthetic'),metadata=ScreeningMetadata(prompt_hash=RULES))
    matching=add(db,'Matching queue');accept(s,matching);m.record_failed_attempt(matching,MatchingFailure('transport','synthetic'))
    matched=add(db,'Good score');accept(s,matched);m.record_success(guard(m,matched),result(70))
    lower=add(db,'Lower score');accept(s,lower);m.record_success(guard(m,lower),result(69))
    old=add(db,'Outdated');accept(s,old);m.record_success(guard(m,old),result(95));change_version(SimpleNamespace(db_path=db),old)
    imp=add(db,'Imported good');accept(s,imp);imported(SimpleNamespace(db_path=db),imp,score=82)
    history=add(db,'Previously assessed old');accept(s,history);m.record_success(guard(m,history),result(90));change_version(SimpleNamespace(db_path=db),history);accept(s,history)
    predate=add(db,'Before','2026-12-20');unknown=add(db,'Unknown',None);future=add(db,'Future','2026-12-28');archived=add(db,'Archived',archived=True)
    data=summary(db)
    assert data.population('good').ids==(matched,imp)
    assert '1 imported' in data.population('good').detail
    assert data.population('matching').ids==(matching,)
    assert ai in data.population('ai').ids and rejected not in data.population('ai').ids
    assert data.population('basic').ids==tuple(sorted((basic,predate,unknown,future)))
    assert set(data.population('new').ids)=={basic,ai,rejected,matching,matched,lower,old,imp,history,archived}
    assert 'require review' in data.population('matching').detail
    assert summary(db,replace(query(),matching_provenance=None)).population('matching').count is None
    assert summary(db,replace(query(),rule_fingerprint=None)).population('basic').count is None
    assert unknown not in summary(db,query(PERIODS[4])).population('new').ids


def test_submissions_inventory_interviews_and_inactivity(db, monkeypatch):
    # Recorded activity must be on or before the fixed report reference date.
    monkeypatch.setattr("jobtool.services.applications.now", lambda: "2026-12-27T12:00:00+00:00")
    a=ApplicationService(db)
    def create(title,when=None,unknown=False):
        x=a.create_manual(company='Example',title=title)
        if when or unknown:a.record_submission(x.id,when,historical_unknown=unknown)
        return x.id
    prep=create('Preparing');ready=create('Ready');a.change_status(ready,RecruitmentStatus.READY)
    one=create('Submitted A','2026-12-21');two=create('Submitted B','2026-12-21')
    unknown=create('Unknown',unknown=True);old=create('Old inactive','2026-10-27');recent=create('Recent activity','2026-09-01')
    a.record_recruitment_event(recent,EventType.RESPONSE,occurred_at='2026-12-01')
    upcoming=create('Interview','2026-09-01')
    a.record_recruitment_event(upcoming,EventType.INTERVIEW_SCHEDULED,occurred_at='2027-01-15',interview_round=1)
    a.record_recruitment_event(upcoming,EventType.INTERVIEW_SCHEDULED,occurred_at='2027-01-20',interview_round=1)
    a.record_recruitment_event(upcoming,EventType.INTERVIEW_COMPLETED,occurred_at='2026-12-23',interview_round=1)
    a.record_recruitment_event(upcoming,EventType.INTERVIEW_SCHEDULED,occurred_at='2026-12-27',interview_round=2)
    a.record_recruitment_event(upcoming,EventType.INTERVIEW_SCHEDULED,occurred_at=None,interview_round=3)
    terminal=create('Rejected','2026-12-25');a.record_recruitment_event(terminal,EventType.REJECTION,occurred_at='2026-12-26')
    archived=create('Archived','2026-12-23');a.set_archived(archived,True)
    no_response=create('No response','2026-09-01');a.record_recruitment_event(no_response,EventType.NO_RESPONSE,occurred_at='2026-11-03')
    data=summary(db)
    assert set(data.population('submitted').ids)=={one,two,terminal,archived}
    assert set(data.population('active').ids)=={one,two,unknown,old,recent,upcoming}
    assert data.population('preparing').ids==(prep,) and data.population('ready').ids==(ready,)
    assert data.population('inactivity').ids==(old,)
    assert data.population('interviews').ids==(upcoming,) and data.population('interviews').count==1
    assert data.submissions.unknown_dates==1
    assert [b.count for b in data.submissions.buckets]==[2,0,1,0,1,0,0]
    alltime=summary(db,query(PERIODS[4]))
    assert unknown in alltime.population('submitted').ids
    assert sum(b.count for b in alltime.submissions.buckets)==alltime.population('submitted').count-1
    assert a.get(old).status is RecruitmentStatus.APPLIED
    # Activity trusts actual occurrence rather than pretending that historical records happened now.
    assert any(x.event.occurred_at and x.event.occurred_at[:10] != x.event.recorded_at[:10] for x in data.activity)


def test_dashboard_startup_drills_and_native_sizes(desktop, monkeypatch):
    window,provider,_=desktop; panel=window.dashboard_panel
    assert window.workspace_tabs.currentWidget() is panel
    good=ready_job(window,'Synthetic high score');native(window,good,82)
    imp=ready_job(window,'Synthetic imported score');imported(window,imp,88)
    pending=add_job(window,'Unfiltered example');match=ready_job(window,'Awaiting match')
    today=date.today(); old=today-timedelta(days=100)
    with connect(window.db_path) as c:c.execute('UPDATE jobs SET first_seen=?',(today.isoformat(),))
    apps=ApplicationService(window.db_path)
    record=apps.create_manual(company='Example Lab',title='Research Scientist');apps.record_submission(record.id,old.isoformat())
    recent=apps.create_from_job(good);apps.record_submission(recent.id,today.isoformat())
    second=apps.create_from_job(good);apps.record_submission(second.id,today.isoformat())
    apps.create_manual(company='Example Lab',title='Research Engineer')
    start=time.perf_counter();window.show();QApplication.processEvents(); shown=time.perf_counter()-start
    wait_idle(window,timeout=20)
    assert panel.data is not None,panel.status.text()
    assert panel.data.population('good').ids==(good,imp)
    assert panel.data.population('submitted').count==2
    assert panel.data.population('inactivity').ids==(record.id,)
    print(f'Dashboard initial display {shown:.3f}s; data ready {time.perf_counter()-start:.3f}s')
    for width,height in ((820,600),(1040,700),(1248,704)):
        window.resize(width,height);QApplication.processEvents()
        assert (window.width(),window.height())==(width,height)
        assert not panel.scroll.horizontalScrollBar().isVisible()
        assert panel.cards['good'].isVisible()
        t=time.perf_counter();pix=panel.chart.grab();print(f'Chart render {width}x{height}: {time.perf_counter()-t:.4f}s')
        assert not pix.isNull()
        if os.environ.get('JOBTOOL_DASHBOARD_SCREENSHOTS'):
            path=Path(os.environ['JOBTOOL_DASHBOARD_SCREENSHOTS'])/f'Dashboard_{width}x{height}.png'
            assert window.grab().save(str(path))
    # The custom selectors also fit the logical minimum at native scaling.
    window.resize(820,600);panel.period.setCurrentIndex(5);wait_idle(window)
    assert panel.start.isVisible() and panel.end.isVisible() and (window.width(),window.height())==(820,600)
    panel.period.setCurrentIndex(0);wait_idle(window)
    panel.cards['good'].click();wait_idle(window)
    assert window.workspace_tabs.currentWidget() is window.jobs_panel
    jobs=window.jobs_panel
    assert jobs.dashboard_ids==frozenset((good,imp)) and jobs.table.rowCount()==2
    assert jobs.minimum_score.value()==70
    jobs.reset_filters();assert jobs.dashboard_ids is None and jobs.table.rowCount()==4
    window.workspace_tabs.setCurrentWidget(panel);wait_idle(window)
    panel.queue_buttons['basic'].click();wait_idle(window)
    assert window.find_tabs.currentWidget() is window.filtering_panel
    assert window.filtering_panel.selected_ids==(pending,)
    window.workspace_tabs.setCurrentWidget(panel);wait_idle(window)
    panel.queue_buttons['matching'].click();wait_idle(window)
    assert window.find_tabs.currentWidget() is window.matching_panel
    assert window.matching_panel.selected_ids()==(match,)
    window.workspace_tabs.setCurrentWidget(panel);wait_idle(window)
    panel.cards['submitted'].click();wait_idle(window)
    a=window.applications_panel
    assert window.workspace_tabs.currentWidget() is a and a.table.rowCount()==2
    assert a.dashboard_ids==frozenset((recent.id,second.id))
    window.workspace_tabs.setCurrentWidget(panel);wait_idle(window)
    reviewed=[]
    monkeypatch.setattr('jobtool.qt_applications.form_dialog',lambda *args,**kw:reviewed.append(args[2][0][1].count()) or False)
    panel.attention['inactivity'].click();wait_idle(window)
    assert reviewed==[1] and apps.get(record.id).status is RecruitmentStatus.APPLIED
    assert not provider.requests


def test_dashboard_coalescing_cancellation_replacement(desktop, monkeypatch):
    window,provider,_=desktop; panel=window.dashboard_panel
    started=threading.Event(); release=threading.Event(); calls=[]; worker_ids=[]
    def slow(db,root,q,opt,context):
        calls.append(q);worker_ids.append(threading.get_ident());started.set()
        while not release.wait(.01):context.raise_if_cancelled()
        return read_dashboard(db,root,q,opt,context)
    monkeypatch.setattr('jobtool.qt_dashboard.read_dashboard',slow)
    window.show();wait_until(started.is_set)
    assert window.busy and not window.database_button.isEnabled()
    first=panel.revision
    panel.period.setCurrentIndex(1);panel.period.setCurrentIndex(2);panel.refresh_button.click()
    QApplication.processEvents();assert panel.revision>first and len(calls)==1
    release.set();wait_idle(window,timeout=20)
    assert len(calls)==2 and panel.data.query.start==date.today().replace(day=1)
    assert all(i!=threading.get_ident() for i in worker_ids)
    # A separate task owns the single gate; repeated period changes are deferred.
    blocking=threading.Event();active=threading.Event()
    def other(ctx):active.set();blocking.wait(5)
    window.run_background('Synthetic operation',other,None,silent=True)
    wait_until(active.is_set);panel.period.setCurrentIndex(0);panel.refresh_button.click();QApplication.processEvents()
    assert len(calls)==2
    blocking.set();wait_idle(window,timeout=20);assert len(calls)==3
    # Cancel an active dashboard read: no tight automatic retry loop.
    release.clear();started.clear();panel.refresh_button.click();wait_until(started.is_set)
    window.request_background_cancellation();wait_idle(window);assert panel.data is None and 'cancelled' in panel.status.text()
    # Guard same-path replacement and stale result; only a fresh snapshot may render.
    started.clear();panel.refresh_button.click();wait_until(started.is_set)
    window._database_replaced();assert panel.data is None
    release.set();wait_idle(window,timeout=20);assert panel.data is not None and not panel.dirty
    assert not provider.requests
    # Closing during a dashboard-only operation requests cancellation and settles first.
    from PySide6.QtWidgets import QMessageBox
    release.clear();started.clear();panel.refresh_button.click();wait_until(started.is_set)
    monkeypatch.setattr(QMessageBox,'question',lambda *args,**kwargs:QMessageBox.StandardButton.Yes)
    window.close();wait_until(lambda:not window.isVisible() and not window.busy,timeout=10)


def test_dashboard_large_population_performance(desktop, monkeypatch):
    from jobtool.ui import MainWindow
    window,provider,root=desktop
    sample=ready_job(window,'Synthetic sample');native(window,sample,84)
    today=date.today()
    with connect(window.db_path) as c:
        attempts=[dict(r) for r in c.execute('SELECT * FROM screening_runs WHERE job_id=? ORDER BY id',(sample,))]
        native_row=dict(c.execute('SELECT * FROM matching_runs WHERE job_id=?',(sample,)).fetchone())
        for i in range(5000):
            f=dict(title=f'Synthetic role {i}',company='Example Lab',location='Berlin',description='Synthetic description')
            job=c.execute('INSERT INTO jobs(title,company,location,description,first_seen) VALUES(?,?,?,?,?)',(*f.values(),(today-timedelta(days=i%90)).isoformat())).lastrowid
            vid=c.execute('INSERT INTO job_versions(job_id,snapshot_json) VALUES(?,?)',(job,json.dumps(f))).lastrowid
            if i%2:
                sid=[c.execute('INSERT INTO screening_runs(job_id,input_version_id,status,result_json,provider,model,prompt_hash,run_at) VALUES(?,?,?,?,?,?,?,?)',
                     (job,vid,r['status'],r['result_json'],r['provider'],r['model'],r['prompt_hash'],today.isoformat())).lastrowid for r in attempts]
                if i%4==1:
                    raw=json.loads(native_row['result_json']);raw['guard'].update(job_id=job,version_id=vid,deterministic_attempt_id=sid[0],screening_attempt_id=sid[1])
                    c.executemany('INSERT INTO matching_runs(job_id,input_version_id,status,result_json,provider,model,prompt_hash,run_at) VALUES(?,?,?,?,?,?,?,?)',
                        [(job,vid,'SUCCEEDED',json.dumps(raw),native_row['provider'],native_row['model'],native_row['prompt_hash'],today.isoformat())]*3)
    apps=ApplicationService(window.db_path)
    for i in range(120):
        a=apps.create_manual(company='Example Lab',title=f'Synthetic application {i}')
        if i%2:apps.record_submission(a.id,(today-timedelta(days=i%60)).isoformat())
    duration=[]; heartbeats=[]; worker=[]
    def measured(*args):
        t=time.perf_counter();worker.append(threading.get_ident()); value=read_dashboard(*args); duration.append(time.perf_counter()-t);return value
    monkeypatch.setattr('jobtool.qt_dashboard.read_dashboard',measured)
    heartbeat=QTimer();heartbeat.setInterval(40);heartbeat.timeout.connect(lambda:heartbeats.append(time.perf_counter()));heartbeat.start()
    start=time.perf_counter()
    other=MainWindow(project_root=root,database_path=window.db_path,matching_provider_factory=provider)
    try:
        other.show();QApplication.processEvents();display=time.perf_counter()-start
        wait_idle(other,timeout=30);initial=time.perf_counter()-start
        dash=other.dashboard_panel
        assert dash.data and dash.data.population('new').count>0
        assert dash.data.population('basic').count==2500 and dash.data.population('matching').count==1250
        assert dash.data.population('active').count==60
        assert len(duration)==1 and worker[0]!=threading.get_ident()
        before=len(heartbeats);refresh_start=time.perf_counter();dash.period.setCurrentIndex(1);wait_idle(other,timeout=30)
        refresh=time.perf_counter()-refresh_start; ticks=heartbeats[before:]
        assert len(duration)==2 and len(ticks)>=1
        gap=max((b-a for a,b in zip(ticks,ticks[1:])),default=0)
        t=time.perf_counter();dash.chart.grab(); render=time.perf_counter()-t
        print(f'5001 vacancies / 5002 screening / 3751 matching attempts / 120 applications: window={display:.3f}s, '
              f'initial ready={initial:.3f}s, worker={duration[0]:.3f}s, period refresh={refresh:.3f}s, worker={duration[1]:.3f}s, '
              f'chart={render:.4f}s, refresh heartbeats={len(ticks)}, max observed heartbeat gap={gap:.3f}s')
        assert display<3 and initial<30 and refresh<30
    finally:
        heartbeat.stop()
        if other.busy:other.request_background_cancellation();wait_idle(other,timeout=30)
        other.close();QApplication.processEvents()
