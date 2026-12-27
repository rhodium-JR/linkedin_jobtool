"""Read-only presentation projections for the lazy Analytics workspace.

Reuse the Phase 7A models and reports; new calculations have explicit populations.
"""
from collections import Counter, defaultdict
from dataclasses import dataclass, replace
from datetime import timedelta
from itertools import accumulate

from .analytics_contracts import Period, Bucket, TimeSeries
from .analytics_dashboard import PERIODS as DASHBOARD_PERIODS, reporting_query, usable_match
from .analytics_queries import calendar_date, describe, distribution, rate, series, submission_score
from .analytics_recruitment import recruitment, submitted_population, conversions
from .analytics_usage import usage_records, usage_statistics
from .matching import MatchingStatus
from .screening import ScreeningStage, ScreeningState
from .recruitment_progress import event_rounds, INTERVIEWS, UNRESOLVED

VIEWS = ('Application activity', 'Recruitment outcomes', 'Matching effectiveness', 'Scraping and screening', 'AI usage')
PERIODS = (*DASHBOARD_PERIODS[:2], 'Last 90 days', *DASHBOARD_PERIODS[2:])
BANDS = ((0, 39), (40, 59), (60, 69), (70, 79), (80, 89), (90, 100))
POSITIVE, NEGATIVE, SILENCE, NEUTRAL, IMPORTED = '#70bba5', '#db8589', '#d8b477', '#64a7d8', '#ad9ed6'


@dataclass(frozen=True)
class Card:
    label: str
    value: object
    detail: str = ''
    ids: tuple[int, ...] | None = None
    target: str = 'applications'


@dataclass(frozen=True)
class Table:
    title: str
    headers: tuple[str, ...]
    rows: tuple[tuple, ...]
    note: str = ''
    ids: tuple[tuple[int, ...] | None, ...] = ()
    target: str = 'applications'


@dataclass(frozen=True)
class Chart:
    title: str
    labels: tuple[str, ...] = ()
    lines: tuple[tuple[str, str, tuple], ...] = ()
    note: str = ''
    time_series: TimeSeries | None = None
    horizontal: bool = False
    category_colours: tuple[str, ...] = ()
    max_value: int | None = None


@dataclass(frozen=True)
class Report:
    query: object
    view: str
    cards: tuple[Card, ...]
    charts: tuple[Chart, ...]
    tables: tuple[Table, ...]
    notes: tuple[str, ...] = ()


def workspace_query(label, today, start=None, end=None, aggregation='Automatic', **filters):
    if label == 'Last 90 days':
        query = reporting_query('Custom date range', today, today-timedelta(days=89), today)
    else:
        query = reporting_query(label, today, start, end)
    if aggregation != 'Automatic':
        query = replace(query, period=Period(aggregation.lower()))
    return replace(query, **filters)


def read_workspace(database, root, query, view, options, context, origin=None, score_range=None):
    from .analytics import AnalyticsService
    if view in VIEWS[2:4]:
        # Same local-only configuration fingerprints as the operational Dashboard.
        from .screening_workspace import read_screening_readiness
        from .matching_config import MatchingConfigService
        context.raise_if_cancelled()
        screening = read_screening_readiness(root)
        matching = MatchingConfigService(root).inspect(options)
        cfg = screening.ai_config
        query = replace(query, rule_fingerprint=screening.rules.fingerprint if screening.rules else None,
                        ai_identity=(cfg.provider,cfg.model,cfg.fingerprint) if cfg else None,
                        matching_provenance=matching.snapshot.provenance if matching.snapshot else None)
    return AnalyticsService(database).workspace_report(query, view, context=context,
                                                        assessment_origin=origin, submission_score_range=score_range)


def ids(records):
    return tuple(sorted(r.row['id'] for r in records))


def fmt_rate(value):
    return 'Unavailable' if value.fraction is None else f'{100*value.fraction:.1f}%'


def rate_card(label, value, records=None):
    detail = f'{value.numerator:,} / {value.denominator:,}' + (' | small sample' if value.small_sample else '')
    return Card(label, fmt_rate(value) if value.fraction is not None else None, detail, ids(records) if records is not None else None)


def categorical(title, values, *, limit=10, colour=NEUTRAL, note='', target='applications', identities=None):
    counts = Counter(values)
    ordered = sorted(counts.items(), key=lambda x:(-x[1],str(x[0]).casefold()))
    shown = ordered[:limit]
    if len(ordered)>limit:
        shown.append(('Other categories',sum(v for _,v in ordered[limit:])))
    labels = tuple(str(k or 'Unknown') for k,_ in shown)
    table_ids = tuple(tuple(sorted(identities.get(k,()))) if i < min(limit,len(ordered)) and k in identities else None
                      for i,(k,_) in enumerate(shown)) if identities is not None else ()
    return (Chart(title,labels,(("Count",colour,tuple(v for _,v in shown)),),note,horizontal=True),
            Table(title,('Category','Count'),tuple(zip(labels,(v for _,v in shown))),note,table_ids,target))


def bounded_series(identity, days, q):
    """Include trailing empty periods for all-time, without assigning unknown dates."""
    days=tuple(days)
    known=[d for d in days if d is not None and q.includes(d)]
    if q.all_time and known:
        bound=replace(q,start=min(known),end=q.reference_date)
        return series(identity,days,bound)
    return series(identity,days,q)


def current_outcome(r):
    mapping={'Offer':'Offer','Rejected':'Confirmed rejection','No response':'No response','Withdrawn':'Withdrawn',
             'Applied':'Unresolved','Assessment':'Unresolved','Interview':'Unresolved'}
    return mapping.get(r.row['status'],'Other / unknown')


def current_active(r):
    return r.submitted and r.row['archived_at'] is None and r.row['status'] in {x.value for x in UNRESOLVED}


def score_band(score):
    return next((f'{lo}–{hi}' for lo,hi in BANDS if score is not None and lo<=score<=hi),'Unknown')


def origin_for(r):
    return (r.row['match_origin'] if r.row['match_origin'] in ('native','legacy_import') else 'unverified') if submission_score(r.row) is not None else 'unknown'


def outcome_rates(group,q):
    return tuple(rate(key,sum(r.reached(key) for r in group),len(group),'submitted applications in cohort',q)
                 for key in ('response','interview','offer','rejection','no_response'))


def application_activity(m,records,cohort):
    q=m.query
    known=[r.submission_day for r in cohort if r.submission_day is not None]
    active=[r for r in records if current_active(r)]
    start=q.start or min(known,default=None); end=q.effective_end
    days=(end-start).days+1 if start is not None and start<=end else None
    avg=lambda scale: round(len(known)*scale/days,2) if days else None
    employers={r.row['company_snapshot'].strip().casefold() for r in cohort if r.row['company_snapshot'] and r.row['company_snapshot'].strip()}
    cards=[Card('Applications submitted',len(cohort),f'{len(cohort)-len(known)} undated in cohort',ids(cohort)),
           Card('Applications / week',avg(7),'Known dated submissions / elapsed days × 7'),
           Card('Applications / month',avg(365.2425/12),'Known dated submissions / elapsed days × 30.44'),
           Card('Distinct employers',len(employers),'Known company names, case-insensitive'),
           Card('Active applications',len(active),'Current unarchived unresolved submissions',ids(active))]
    sub=bounded_series('submitted',known,q)
    cumulative=replace(sub,id='cumulative',buckets=tuple(Bucket(b.start,b.end,v) for b,v in zip(sub.buckets,accumulate(b.count for b in sub.buckets))))
    charts=[Chart('Applications submitted over time',time_series=sub,note='Actual submission dates; undated records excluded'),
            Chart('Cumulative submissions within period',time_series=cumulative)]
    tables=[Table('Submission activity',('Period start','Period end','Submissions','Cumulative'),tuple((b.start.isoformat(),b.end.isoformat(),b.count,c.count) for b,c in zip(sub.buckets,cumulative.buckets)),'Actual dated submissions; calendar buckets clipped to selected period.')]
    notes=[f'{sum(r.submitted and r.submission_day is None for r in records)} submitted records have unknown actual dates; excluded from dated rates and charts.', 'Weekly/monthly averages are normalised by elapsed calendar days, including zero days.']
    if q.start is not None:
        previous_end=q.start-timedelta(days=1); previous_start=previous_end-timedelta(days=days-1)
        prev=replace(q,start=previous_start,end=previous_end)
        prior=len(submitted_population(records,prev)); delta=len(cohort)-prior
        cards.append(Card('Change vs previous period',f'{delta:+,}',f'{prior:,} previous | '+(f'{100*delta/prior:+.1f}%' if prior else 'percentage unavailable (zero baseline)')))
        notes.append(f'Comparison: {previous_start} to {previous_end}, same elapsed days; month/year-to-date may be incomplete.')
    for field,title in (('company_snapshot','Submissions by company'),('location_snapshot','Submissions by location')):
        groups=defaultdict(list)
        for r in cohort:groups[r.row[field] or None].append(r.row['id'])
        c,t=categorical(title,(r.row[field] or None for r in cohort),identities=groups);charts.append(c);tables.append(t)
    return cards,charts,tables,notes


def recruitment_outcomes(m,records,cohort):
    q=m.query; n=len(cohort)
    rr=outcome_rates(cohort,q)
    cards=[rate_card(label,v,[r for r in cohort if r.reached(v.id)]) for label,v in zip(('Recorded employer response','Interview rate','Offer rate','Recorded rejection','Recorded no-response'),rr)]
    unresolved=[r for r in records if current_active(r)]
    cards.append(Card('Current unresolved',len(unresolved),'Unarchived submitted inventory',ids(unresolved)))
    colours={'Offer':POSITIVE,'Confirmed rejection':NEGATIVE,'No response':SILENCE,'Withdrawn':'#979eae','Unresolved':NEUTRAL,'Other / unknown':IMPORTED}
    groups={key:[r for r in cohort if current_outcome(r)==key] for key in colours}
    labels=tuple(groups); counts=tuple(len(v) for v in groups.values())
    charts=[Chart('Current outcomes of submission cohort',labels,(('Applications',NEUTRAL,counts),),horizontal=True,category_colours=tuple(colours.values()))]
    tables=[Table('Current outcomes',('Outcome','Applications','Share of cohort'),tuple((k,len(v),f'{100*len(v)/n:.1f}%' if n else 'Unavailable') for k,v in groups.items()),'Mutually exclusive current statuses; not historical as-of reconstruction.',tuple(ids(v) for v in groups.values()))]
    tables.append(Table('Recruitment conversion',('Milestone','Reached','Submitted','Rate','Coverage'),tuple((v.id.replace('_',' ').title(),v.numerator,v.denominator,fmt_rate(v),'Small sample' if v.small_sample else '') for v in rr),'Effective recorded milestones may overlap; explicit response only.',tuple(ids([r for r in cohort if r.reached(v.id)]) for v in rr)))
    charts.append(Chart('Recorded milestone attainment',('Submitted','Response','Interview','Offer'),(('Applications',NEUTRAL,(n,rr[0].numerator,rr[1].numerator,rr[2].numerator)),),note='Independent milestones, not a strictly sequential funnel.',horizontal=True))
    monthly=bounded_series('submissions',(r.submission_day for r in cohort),replace(q,period=Period.MONTH))
    month_groups=defaultdict(Counter)
    for r in cohort:
        if r.submission_day:month_groups[r.submission_day.replace(day=1)][current_outcome(r)]+=1
    month_labels=tuple(b.start.strftime('%b %Y') for b in monthly.buckets)
    charts.append(Chart('Current outcomes by submission month',month_labels,tuple((k,c,tuple(month_groups[b.start][k] for b in monthly.buckets)) for k,c in colours.items()),note='Current outcomes grouped by actual submission month; unknown dates excluded.'))
    rounds=defaultdict(set); completed=defaultdict(set); unknown=set()
    for r in cohort:
        events=m.events.get(r.row['id'],()); corrected=event_rounds(events); valid=set(r.effective_event_ids)
        for e in events:
            if e['id'] not in valid or e['event_type'] not in INTERVIEWS:continue
            number=corrected.get(e['id'])
            if number is None:unknown.add(r.row['id']);continue
            bucket=min(number,4);rounds[bucket].add(r.row['id'])
            if e['event_type']=='interview_completed':completed[bucket].add(r.row['id'])
    round_labels=('First','Second','Third','Fourth or later')
    charts.append(Chart('Recorded interview rounds',round_labels,(('Reached',NEUTRAL,tuple(len(rounds[i]) for i in range(1,5))),('Completed',POSITIVE,tuple(len(completed[i]) for i in range(1,5)))),note=f'{len(unknown)} applications have unknown round records; no earlier rounds inferred.',horizontal=True))
    tables.append(Table('Interview rounds',('Round','Reached','Completed','Prior-round conversion'),tuple((label,len(rounds[i]),len(completed[i]),f'{len(rounds[i]&rounds[i-1])}/{len(rounds[i-1])}' if i>1 and rounds[i-1] else 'Unavailable') for i,label in enumerate(round_labels,1)), 'Distinct applications per explicit corrected round; fourth+ grouped. Conversion uses intersection with previous recorded round.',tuple(tuple(sorted(rounds[i])) for i in range(1,5))))
    timing=[]; response_days=[]
    for kind in ('response','interview','offer'):
        values=[(r.first(kind)-r.submission_day).days for r in cohort if r.submission_day is not None and r.first(kind) is not None]
        stats=describe(kind,values,sum(r.reached(kind) for r in cohort)-len(values))
        timing.append((kind.title(),stats.count,stats.median,round(stats.mean,2) if stats.mean is not None else None,stats.excluded))
        if kind=='response':response_days=values
    tables.append(Table('Observed elapsed time (days)',('Milestone','Dated sample','Median','Mean','Missing dates'),tuple(timing),'Actual submission to first reliable qualifying recorded event. Conditional on observed responses, not all submissions.'))
    response=timing[0];cards.extend((Card('Median response days',response[2],f'{response[1]} dated explicit responses'),Card('Mean response days',response[3],f'{response[4]} reached responses lack usable dates')))
    labels=('0–7','8–14','15–30','31–60','61+');bins=(sum(0<=x<=7 for x in response_days),sum(8<=x<=14 for x in response_days),sum(15<=x<=30 for x in response_days),sum(31<=x<=60 for x in response_days),sum(x>=61 for x in response_days))
    charts.append(Chart('Observed employer response times (days)',labels,(('Applications',NEUTRAL,bins),),horizontal=True))
    notes=['All milestone rates use explicit-submission cohort denominators; recorded response is an explicit response_received event only (lower bound). No response is not rejection.', 'Recent/unresolved cases can depress observed rates; use maturity filter. Small sample means denominator below ten.', f'{sum(r.ambiguous for r in cohort)} ambiguous status corrections; {sum(r.invalid_dates for r in cohort)} inconsistent event dates excluded. Unknown round dates are not fabricated.']
    return cards,charts,tables,notes


def usable_scores(m,context):
    """Same readiness/protected-import semantics as Dashboard, without threshold."""
    q=m.query; native={}; imported={}; unverified=0
    unverified=sum(i not in m.matching_states and not m.jobs[i]['archived_at'] for i in m.job_ids)
    for i,s in m.matching_states.items():
        context.raise_if_cancelled()
        if i not in m.job_ids or m.jobs[i]['archived_at']:continue
        origin,score=usable_match(s,m.screening_views[i].state.state,q)
        if origin=='unverified':unverified+=1
        elif origin=='native':native[i]=score
        elif origin=='imported':imported[i]=score
    return native,imported,unverified


def matching_effectiveness(m,cohort,context):
    q=m.query; native,imported,unverified=usable_scores(m,context); scored=[r for r in cohort if submission_score(r.row) is not None]
    cards=[Card('Current native usable',None if unverified else len(native),'Current active; independent of reporting dates'),Card('Protected imported scores',len(imported),'Current active; historical provenance'),Card('Scored submissions',len(scored),'Exact retained submission assessment',ids(scored)),Card('Unscored submissions',len(cohort)-len(scored),'No valid retained score',ids([r for r in cohort if submission_score(r.row) is None]))]
    labels=tuple(score_band(lo) for lo,_ in BANDS); count=lambda values:tuple(sum(score_band(x)==band for x in values) for band in labels)
    charts=[Chart('Usable vacancy scores | current inventory',labels,(('Native',NEUTRAL,count(native.values()) if not unverified else (None,)*len(labels)),('Protected imported',IMPORTED,count(imported.values()))),note=f'{unverified} native scores cannot be verified against current configuration.')]
    origins=('native','legacy_import','unverified');origin_labels=('Native','Imported','Unverified provenance')
    charts.append(Chart('Scores captured at actual submission',labels,tuple((label,color,count([submission_score(r.row) for r in scored if origin_for(r)==origin])) for origin,label,color in zip(origins,origin_labels,(NEUTRAL,IMPORTED,SILENCE))),note=f'{len(cohort)-len(scored)} missing scores excluded from the distribution.'))
    summaries=[]
    for label,values in [('Current native',native.values()),('Protected imported',imported.values()),*((label,[submission_score(r.row) for r in scored if origin_for(r)==origin]) for origin,label in zip(origins,origin_labels))]:
        s=describe('score',list(values));summaries.append((label,None,None,None) if label=='Current native' and unverified else (label,s.count,round(s.mean,2) if s.mean is not None else None,s.median))
    tables=[Table('Score summary',('Population','Scores','Mean','Median'),tuple(summaries),'Vacancy inventory and submission cohorts are distinct.')]
    rows=[]; populations=[]
    for band in (*labels,'Unknown'):
        group=[r for r in cohort if score_band(submission_score(r.row))==band]
        rr=outcome_rates(group,q);n=len(group); unresolved=sum(current_outcome(r)=='Unresolved' for r in group)
        rows.append((band,n,*(v.numerator for v in rr),unresolved,*(fmt_rate(v) if band!='Unknown' else 'Not scored' for v in rr[:3]),'Small sample' if n<q.small_sample_threshold else ''))
        populations.append(ids(group))
    tables.append(Table('Recruitment by submission score',('Score band','Submitted','Response','Interview','Offer','Rejection','No response','Unresolved','Response %','Interview %','Offer %','Coverage'),tuple(rows),'Counts use effective recorded milestones; rates use submitted band denominator. Unknown excluded from score-dependent rates.',tuple(populations)))
    charts.append(Chart('Observed interview and offer rates by score band',labels,(('Interview %',NEUTRAL,tuple(round(100*r[3]/r[1],1) if r[1] else None for r in rows[:6])),('Offer %',POSITIVE,tuple(round(100*r[4]/r[1],1) if r[1] else None for r in rows[:6]))),note='Sample sizes in score-band table; associations only.',max_value=100))
    notes=['Scores are suitability assessments, not probabilities. No evidence of causation. Current vacancy scores never substitute for submission scores.','Current usable vacancy score population is independent of reporting dates and submission-only filters. Native and imported distributions are separate.','Use maturity filter to reduce immature cohorts; it is not the inactivity rule.']
    return cards,charts,tables,notes


def scraping_screening(m,context):
    from .analytics import _discovery,_screening,_matching,_funnel
    q=m.query; d=_discovery(m);context.raise_if_cancelled();s=_screening(m);context.raise_if_cancelled();match=_matching(m);context.raise_if_cancelled();f=_funnel(m,recruitment(m));native,imported,unverified=usable_scores(m,context)
    get=lambda report,key:report.metric(key).value
    cards=[Card('Unique discoveries',get(d,'discovered'),'Known first discovery dates'),Card('Scraping runs',get(d,'scrape_runs'),'All runs, regardless of vacancy filters'),Card('Repeat observations',sum(r['outcome']!='new' and q.includes(calendar_date(r['observed_at'])) for r in m.observations),'Repeat observation rows, not new vacancies'),Card('Native matching attempts',get(match,'native_attempts'),'Dated execution records'),Card('Current usable native',None if unverified else len(native),'Independent of reporting period'),Card('Protected imports',len(imported),'Current active historical scores')]
    cards.append(Card('Unique vacancies matched',len({i for i,h in m.matching_history.items() if i in m.job_ids and any(a.origin.value=='native' and q.includes(calendar_date(a.run_at)) for a in h)}),'At least one native matching attempt in period'))
    charts=[Chart('Unique vacancies discovered',time_series=bounded_series('discovered',(calendar_date(m.jobs[i]['first_seen']) for i in m.job_ids),q)),Chart('Scraping runs over time',time_series=bounded_series('scrape_runs',(calendar_date(r['started_at']) for r in m.scrape_runs),q))];tables=[]
    discovered=[m.jobs[i] for i in m.job_ids if calendar_date(m.jobs[i]['first_seen']) is not None and q.includes(calendar_date(m.jobs[i]['first_seen']))]
    for field in ('company','location'):
        by=defaultdict(list)
        for row in discovered:by[row[field] or None].append(row['id'])
        c,t=categorical(f'Discoveries by {field}',(r[field] or None for r in discovered),target='jobs',identities=by);charts.append(c);tables.append(t)
    rows=[]
    for prefix,title in (('deterministic','Basic filtering'),('ai','AI screening')):
        successes=get(s,prefix+'_successful');passed=get(s,prefix+'_pass');rejected=get(s,prefix+'_reject')
        rows.append((title,get(s,prefix+'_unique_evaluated'),get(s,prefix+'_attempts'),passed,rejected,get(s,prefix+'_failed'),get(s,prefix+'_skipped'),get(s,prefix+'_superseded'),f'{100*passed/successes:.1f}%' if successes else 'Unavailable',f'{100*rejected/successes:.1f}%' if successes else 'Unavailable'))
    tables.append(Table('Native screening executions',('Stage','Unique evaluated','Attempts','Passed / accepted','Rejected','Failed','Skipped','Superseded','Pass %','Reject %'),tuple(rows),'Pass/reject denominator successful non-superseded attempts, not distinct vacancies. Status failures/supersession can overlap.'))
    for key,title in (('deterministic_recorded_rejection_reason','Recorded basic rejection reasons'),('ai_bin_reason','Recorded AI rejection categories')):
        dist=next(x for x in s.distributions if x.id==key);cats=sorted(dist.categories,key=lambda x:-x.count)[:10];charts.append(Chart(title,tuple(x.key or 'Unknown' for x in cats),(('Attempts',NEGATIVE,tuple(x.count for x in cats)),),horizontal=True));tables.append(Table(title,('Reason','Attempts'),tuple((x.key or 'Unknown',x.count) for x in dist.categories),'Recorded reasons only.'))
    funnel_keys=('discovered','passed','ai_accepted','matched','matched_above_threshold','submitted_above_threshold');funnel_labels=('Discovered','Basic passed','AI accepted','Matched',f'Score ≥ {q.score_threshold}','Applied (above threshold)');values=tuple(get(f,'cohort_'+k) for k in funnel_keys)
    charts.append(Chart('Discovery cohort conversion',funnel_labels,(('Unique vacancies',NEUTRAL,values),),note='Current-condition intersections, not a reconstructed historical sequence.',horizontal=True))
    tables.append(Table('Discovery cohort funnel',('Stage','Unique vacancies'),tuple(zip(funnel_labels,values)),f'Same discovery cohort; effective native match; {get(f,"manual_submitted")} manual submissions outside vacancy funnel.'))
    score_labels=tuple(score_band(lo) for lo,_ in BANDS);charts.append(Chart('Current usable vacancy scores',score_labels,tuple((label,c,(None,)*len(score_labels) if label=='Native' and unverified else tuple(sum(score_band(v)==b for v in data.values()) for b in score_labels)) for label,c,data in (('Native',NEUTRAL,native),('Imported',IMPORTED,imported)))))
    tables.append(Table('Current score thresholds',('At least','Native usable','Protected imported'),tuple((level,None if unverified else sum(x>=level for x in native.values()),sum(x>=level for x in imported.values())) for level in (60,70,80,90)),'Current inventory, not dated execution.'))
    notes=[f'{get(d,"unknown_discovery_dates")} unknown discovery dates excluded; {get(s,"imported_attempts")} imported screening records have unverified execution dates.',f'{get(match,"matching_eligible")} currently generally eligible for matching; {get(match,"matching_state_unavailable")} matching states unavailable.', 'Funnel uses applicable native scores per Phase 7A; incomplete imported screening history can reduce later stages. Current score thresholds use stricter current usable inventory.']
    return cards,charts,tables,notes


def ai_usage(m,context):
    q=m.query; groups=usage_statistics(usage_records(m),q);total=groups[0];context.raise_if_cancelled()
    token=lambda g,field:next(x for x in g.tokens if x.field==field)
    def token_detail(g,field):
        t=token(g,field);return f'{t.reported_requests}/{t.potentially_sent_requests} requests reported; known subtotal'
    cards=[Card('Logical operations',total.logical_operations,'Durable accounted operations'),Card('Provider invocations',total.provider_invocations_recorded,'Recorded lower bound; not billed requests'),Card('Known input tokens',token(total,'input_tokens').total,token_detail(total,'input_tokens')),Card('Known output tokens',token(total,'output_tokens').total,token_detail(total,'output_tokens')),Card('Validated responses',total.validated_responses,'Locally validated responses'),Card('Unknown accounting',total.accounting_unavailable_operations,'Operations without durable accounting')]
    charts=[];tables=[]
    fields=('input_tokens','output_tokens','cached_input_tokens','reasoning_tokens')
    for dimension,title in (('workflow','Usage by workflow'),('model','Usage by model'),('stage','Generation usage by stage'),('period','Usage over time')):
        selected=[g for g in groups if g.dimension==dimension]
        labels=tuple((g.key or 'Unknown').replace('_',' ') for g in selected)
        chart_groups=selected
        chart_labels=labels
        if dimension=='period':
            by_date={g.key:g for g in selected if g.key is not None}
            dated=bounded_series('usage',(calendar_date(g.key) for g in selected if g.key is not None),q)
            chart_labels=tuple(b.start.isoformat() for b in dated.buckets)
            chart_groups=[by_date.get(label) for label in chart_labels]
        elif len(selected)>12:
            chart_groups=sorted(selected,key=lambda g:g.potentially_sent_requests,reverse=True)[:12]
            chart_labels=tuple((g.key or 'Unknown').replace('_',' ') for g in chart_groups)
        charts.append(Chart(title,chart_labels,tuple((field.replace('_tokens','').title(),colour,tuple(token(g,field).total if g is not None else 0 for g in chart_groups)) for field,colour in zip(fields[:2],(NEUTRAL,POSITIVE))),note='Known token subtotals; no-record periods show zero recorded usage, missing reported usage is unavailable. Top 12 groups where needed.',horizontal=dimension!='period'))
        rows=tuple((label,g.logical_operations,g.provider_invocations_recorded,g.responses_received,g.validated_responses,g.retries_recorded,g.uncertain_requests,g.accounting_unavailable_operations,*(token(g,field).total for field in fields),*(f'{token(g,field).reported_requests}/{token(g,field).potentially_sent_requests}' for field in fields)) for label,g in zip(labels,selected))
        tables.append(Table(title,('Group','Logical','Invocations','Responses','Validated','Retries','Uncertain','Unknown accounting','Input','Output','Cached input','Reasoning','Input coverage','Output coverage','Cached coverage','Reasoning coverage'),rows,'Coverage is reported / potentially sent; cached/reasoning subsets are not additive.'))
    reused=Counter();failed=Counter()
    for row in m.stages:
        if q.includes(calendar_date(row['started_at'] or row['created_at'])):
            if row['status']=='reused':reused[row['stage']]+=1
            if row['status'] in ('failed','interrupted','cancelled'):failed[row['stage']]+=1
    ai_failed=sum(a.stage is ScreeningStage.AI and a.state is ScreeningState.FAILED and q.includes(calendar_date(a.run_at)) for i,h in m.screening_history.items() if i in m.job_ids for a in h)
    match_failed=sum(a.status in (MatchingStatus.FAILED,MatchingStatus.SUPERSEDED_FAILED) and q.includes(calendar_date(a.run_at)) for i,h in m.matching_history.items() if i in m.job_ids for a in h)
    cards.extend((Card('Reused generation stages',sum(reused.values()),'No new provider usage'),Card('Failed assessment attempts',ai_failed+match_failed,'AI screening and matching records')))
    tables.append(Table('Generation stage outcomes',('Stage','Reused','Failed / interrupted / cancelled'),tuple((k,reused[k],failed[k]) for k in sorted(reused.keys()|failed.keys())),'Reused artefacts never add parent tokens again.'))
    notes=[f'{total.unknown_dates} usage records have unknown execution dates; excluded from dated charts. {total.requests_without_any_reported_usage} potentially sent requests lack any token report.', 'Invocation counts may be incomplete, especially older screening and matching. Imported accounting and monetary costs are not inferred. Cached input and reasoning tokens are subsets.']
    return cards,charts,tables,notes


def build_report(m,view,context,assessment_origin=None,submission_score_range=None):
    if view not in VIEWS:raise ValueError('Unknown Analytics view')
    context.raise_if_cancelled()
    if view in VIEWS[:3]:
        records=recruitment(m);q=m.query
        if assessment_origin is not None:
            records=[r for r in records if origin_for(r)==assessment_origin]
        if submission_score_range is not None:
            lo,hi=submission_score_range
            if not 0<=lo<=hi<=100:raise ValueError('Invalid score range')
            records=[r for r in records if (score:=submission_score(r.row)) is not None and lo<=score<=hi]
        cohort=submitted_population(records,q);context.raise_if_cancelled()
        values=(application_activity(m,records,cohort) if view==VIEWS[0] else recruitment_outcomes(m,records,cohort) if view==VIEWS[1] else matching_effectiveness(m,cohort,context))
    elif view==VIEWS[3]:values=scraping_screening(m,context)
    else:values=ai_usage(m,context)
    return Report(m.query,view,*(tuple(v) for v in values))
