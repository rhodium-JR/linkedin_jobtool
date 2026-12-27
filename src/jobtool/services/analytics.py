"""Qt-independent canonical Analytics API. All results are metadata-only snapshots."""
from __future__ import annotations

from collections import Counter, defaultdict
from pathlib import Path

from .analytics_contracts import (Activity, AnalyticsQuery, AnalyticsSnapshot, Dashboard, DescriptiveGroup, Metric,
                                  ScorePopulation, ScrapeRunPoint, Statistics)
from .analytics_queries import (ReadModel, calendar_date, describe, distribution, in_scope, metrics,
                               rate, read_snapshot, series, period_bounds)
from .analytics_recruitment import (application_statistics, cohorts, conversions, recruitment,
                                   strategy, submitted_population)
from .analytics_usage import usage_records, usage_statistics
from .matching import MatchingOrigin, MatchingStatus, match_level_for_score
from .applications import EventType, RecruitmentStatus
from .screening import (AIEligibilityStatus, AIScreeningResult, DeterministicScreeningResult,
                        ScreeningOrigin, ScreeningService, ScreeningStage, ScreeningState)


def _discovery(m):
    q = m.query
    jobs = [m.jobs[i] for i in sorted(m.job_ids)]
    days = {r["id"]:calendar_date(r["first_seen"]) for r in jobs}
    new = {i for i,d in days.items() if d is not None and q.includes(d)}
    observations = [r for r in m.observations if q.includes(calendar_date(r["observed_at"]))]
    observed_again = {r["job_id"] for r in observations if r["outcome"] != "new" and
                      q.start is not None and days[r["job_id"]] is not None and days[r["job_id"]]<q.start}
    versions = {r[0] for r in m.db.execute("SELECT job_id FROM job_versions GROUP BY job_id HAVING COUNT(*)>1")}
    # Scrape runs are global operational records; vacancy filters cannot be applied to a run.
    runs = [r for r in m.scrape_runs if q.includes(calendar_date(r["started_at"]))]
    partial = [r for r in runs if r["status"] == "succeeded" and
               (r["searches_failed"] or r["searches_completed"] < r["selected_searches"])]
    return Statistics(metrics=metrics(total_vacancies=len(jobs),active_vacancies=sum(not r["archived_at"] for r in jobs),
        archived_vacancies=sum(bool(r["archived_at"]) for r in jobs), imported_vacancies=sum(r["imported"] for r in jobs),
        discovered=len(new),unknown_discovery_dates=sum(d is None for d in days.values()),
        previously_known_observed_again=len(observed_again),
        reobserved_unique=len({r["job_id"] for r in observations if r["outcome"]!="new"}), observations=len(observations),
        multiple_recorded_versions=len(versions & m.job_ids),
        proven_material_version_changes=len({r["job_id"] for r in m.observations if
            r["outcome"]=="changed" or (r["outcome"]!="new" and r["material_changed"]==1)}),scrape_runs=len(runs),
        scrape_succeeded=sum(r["status"]=="succeeded" for r in runs)-len(partial),
        scrape_partial=len(partial),scrape_failed=sum(r["status"]=="failed" for r in runs),
        scrape_cancelled=sum(r["status"]=="cancelled" for r in runs),scrape_running=sum(r["status"]=="running" for r in runs)),
        series=(series("discovered",days.values(),q),
                series("observations",(calendar_date(r["observed_at"]) for r in m.observations),q),
                series("scrape_runs",(calendar_date(r["started_at"]) for r in m.scrape_runs),q)),
        distributions=tuple(distribution(k,(r[k] or None for r in jobs)) for k in ("company","country","location"))+
            tuple(distribution(k,(m.classification(r["id"],k) for r in jobs)) for k in ("job_type","seniority","working_language")),
        descriptive=(describe("new_jobs_per_scrape_run",[r["new_jobs"] for r in runs if r["status"]!="running"]),),
        scrape_run_points=tuple(ScrapeRunPoint(r["id"],calendar_date(r["started_at"]),r["status"],r["new_jobs"])
            for r in sorted(runs,key=lambda r:(calendar_date(r["started_at"]) is None,
                                               calendar_date(r["started_at"]) or q.reference_date,r["id"])) if r["status"]!="running"),
        warnings=("active_is_local_not_online","versions_are_recorded_not_proven_material_changes",
                  "posting_date_and_employment_type_unavailable","scrape_run_metrics_ignore_record_filters"))


def _screening_inventory(m):
    q=m.query
    views=[v for i,v in m.screening_views.items() if i in m.job_ids]
    basic=Counter()
    for v in views:
        s=v.state
        det=s.latest_current_deterministic
        effective=s.effective_attempt
        basic["deterministic_version_pass"] += bool(det and det.state is ScreeningState.BASIC_PASSED)
        basic["deterministic_version_reject"] += bool(det and det.state is ScreeningState.BASIC_REJECTED)
        basic["ai_accepted"] += s.state is ScreeningState.AI_ACCEPTED
        basic["ai_rejected"] += s.state is ScreeningState.AI_REJECTED
        basic["imported_effective"] += bool(effective and effective.origin is ScreeningOrigin.LEGACY_IMPORT)
        basic["imported_history"] += any(a.origin is ScreeningOrigin.LEGACY_IMPORT for a in m.screening_history.get(v.job_id,()))
        basic["unsuccessful_without_decision"] += not effective and s.state in (ScreeningState.FAILED,ScreeningState.SKIPPED)
        basic["historical_ai_only"] += (not s.has_ai_decision and any(a.stage is ScreeningStage.AI and
            a.state in (ScreeningState.AI_ACCEPTED,ScreeningState.AI_REJECTED) for a in m.screening_history.get(v.job_id,())))
        if not s.archived and q.rule_fingerprint:
            current=v.snapshot.version_id is not None and s.deterministic_current(q.rule_fingerprint)
            basic["awaiting_deterministic"] += not current
            basic["deterministic_current_pass"] += bool(current and det.state is ScreeningState.BASIC_PASSED)
            basic["deterministic_current_reject"] += bool(current and det.state is ScreeningState.BASIC_REJECTED)
            basic["deterministic_reassessment"] += bool(not current and det is not None)
            eligible=ScreeningService.eligibility_from_state(v.snapshot,s,q.rule_fingerprint)
            ready=eligible.status is AIEligibilityStatus.READY and v.snapshot.ai_data_available
            basic["ai_eligible"] += ready
            basic["awaiting_ai"] += ready and not s.has_ai_decision
        if q.ai_identity is not None and s.has_ai_decision:
            basic["ai_configuration_outdated"] += (effective.provider,effective.model,effective.prompt_hash)!=q.ai_identity
    keys=("deterministic_version_pass","deterministic_version_reject","ai_accepted","ai_rejected","imported_effective",
          "imported_history","unsuccessful_without_decision","historical_ai_only")
    config_keys=("awaiting_deterministic","deterministic_current_pass","deterministic_current_reject",
                 "deterministic_reassessment","ai_eligible","awaiting_ai")
    return {**{k:basic[k] for k in keys},
            **{k:basic[k] if q.rule_fingerprint or not m.job_ids else None for k in config_keys},
            "ai_configuration_outdated":basic["ai_configuration_outdated"] if q.ai_identity or not m.job_ids else None,
            "screening_state_unavailable":len(m.job_ids & m.invalid_screening)}


def _screening(m):
    q=m.query
    inventory=_screening_inventory(m)
    stats=[]
    dists=[]
    series_list=[]
    rates=[]
    for name,stage,pass_state,reject_state in (("deterministic",ScreeningStage.DETERMINISTIC,ScreeningState.BASIC_PASSED,ScreeningState.BASIC_REJECTED),
            ("ai",ScreeningStage.AI,ScreeningState.AI_ACCEPTED,ScreeningState.AI_REJECTED)):
        history=[a for i,items in m.screening_history.items() if i in m.job_ids for a in items
                 if a.stage is stage and in_scope(q,False)]
        selected=[a for a in history if q.includes(calendar_date(a.run_at))]
        successes=[a for a in selected if a.state in (pass_state,reject_state) and a.inapplicable_reason is None]
        passes=sum(a.state is pass_state for a in successes)
        rejects=len(successes)-passes
        stats.extend(metrics(**{name+"_attempts":len(selected),name+"_successful":len(successes),
            name+"_pass":passes,name+"_reject":rejects,name+"_failed":sum(a.state is ScreeningState.FAILED for a in selected),
            name+"_skipped":sum(a.state is ScreeningState.SKIPPED for a in selected),
            name+"_superseded":sum(a.inapplicable_reason is not None for a in selected),
            name+"_unique_evaluated":len({a.job_id for a in successes}),
            name+"_recorded_requests":sum(len(a.request_usage or ()) for a in selected),
            name+"_recorded_retries":sum(max(len(a.request_usage or ())-1,0) for a in selected),
            name+"_unknown_accounting":sum(a.request_usage is None for a in selected if stage is ScreeningStage.AI)}))
        rates.append(rate(name+"_attempt_"+("rejection" if name=="deterministic" else "acceptance"),
                          rejects if name=="deterministic" else passes,len(successes),"successful non-superseded attempts",q))
        series_list.append(series(name+"_attempts",(calendar_date(a.run_at) for a in history),q))
        if stage is ScreeningStage.DETERMINISTIC:
            dists.append(distribution("deterministic_recorded_rejection_reason",
                        (a.result.reason for a in successes if a.state is reject_state and isinstance(a.result,DeterministicScreeningResult))))
        else:
            for field in ("job_type","seniority","subject_area","working_language","phd_requirement","bin_reason"):
                dists.append(distribution("ai_"+field,(getattr(getattr(a.result,field),"value",getattr(a.result,field))
                    for a in successes if isinstance(a.result,AIScreeningResult) and (field!="bin_reason" or a.state is reject_state))))
    dp,dr=inventory["deterministic_current_pass"],inventory["deterministic_current_reject"]
    if dp is not None:
        rates.append(rate("deterministic_current_rejection",dr,dp+dr,"active vacancies evaluated under supplied rule fingerprint",q))
    rates.append(rate("ai_current_acceptance",inventory["ai_accepted"],inventory["ai_accepted"]+inventory["ai_rejected"],
                      "vacancies with effective AI decisions (includes verified imports)",q))
    imported=[a for i,items in m.screening_history.items() if i in m.job_ids for a in items
              if a.origin is ScreeningOrigin.LEGACY_IMPORT]
    return Statistics(metrics=metrics(**inventory,invalid_screening_records=m.invalid_screening_records,
        imported_attempts=len(imported), imported_attempt_dates_unverified=len(imported))+tuple(stats),
        rates=tuple(rates),series=tuple(series_list),distributions=tuple(dists),
        warnings=("deterministic_rule_field_and_phrase_not_persisted","imported_screening_execution_date_unverified",
                  "backlog_requires_current_rule_fingerprint","ai_freshness_requires_current_ai_identity",
                  "current_inventory_not_date_filtered"))


def _matching_inventory(m):
    q=m.query
    states=[s for i,s in m.matching_states.items() if i in m.job_ids]
    return dict(matching_eligible=sum(s.readiness.general_eligible for s in states),
                matching_ready=sum(s.readiness.ready for s in states) if (q.rule_fingerprint and q.matching_provenance) or not m.job_ids else None,
                awaiting_matching=sum(s.pending for s in states) if (q.rule_fingerprint and q.matching_provenance) or not m.job_ids else None,
                applicable_native=sum(s.effective_assessment is not None for s in states),
                imported_assessment=sum(s.latest_imported_assessment is not None for s in states),
                imported_protected=sum(s.imported_only for s in states),
                outdated=sum(s.outdated for s in states) if (q.rule_fingerprint and q.matching_provenance) or not m.job_ids else None,
                historical_only=sum(s.effective_assessment is None and s.historical_assessment is not None for s in states),
                strong_or_excellent=sum(s.effective_score is not None and s.effective_score>=80 for s in states),
                matching_state_unavailable=len(m.job_ids-(m.matching_states.keys())))


def _matching(m):
    q=m.query
    states={i:s for i,s in m.matching_states.items() if i in m.job_ids}
    history=[a for i,items in m.matching_history.items() if i in m.job_ids
             for a in items if in_scope(q,a.origin is MatchingOrigin.LEGACY_IMPORT)]
    native=[a for a in history if a.origin is MatchingOrigin.NATIVE]
    selected=[a for a in native if q.includes(calendar_date(a.run_at))]
    if q.score_population is ScorePopulation.CURRENT:
        candidates=[s.effective_assessment for s in states.values()]
    elif q.score_population is ScorePopulation.IMPORTED:
        candidates=[s.latest_imported_score or s.latest_imported_assessment for s in states.values()]
    elif q.score_population is ScorePopulation.HISTORICAL:
        candidates=[next((a for a in reversed(m.matching_history.get(i,())) if a.origin is MatchingOrigin.NATIVE
                    and a.successful and a != s.effective_assessment),None) for i,s in states.items()]
    else:
        candidates=[a for a in native if a.successful]
    candidates=[a for a in candidates if a is not None and in_scope(q,a.origin is MatchingOrigin.LEGACY_IMPORT)]
    if q.score_population is ScorePopulation.ATTEMPTS:
        candidates=[a for a in candidates if q.includes(calendar_date(a.run_at))]
    scored=[a for a in candidates if a.score is not None]
    scores=[a.score for a in scored]
    score_dists=[distribution("score_level",(match_level_for_score(x).value for x in scores)),
        distribution("score_histogram",(f"{min(x//10,9)*10}-{min(x//10,9)*10+9 if x<90 else 100}" for x in scores))]
    grouped_stats=[]
    for field in ("country","job_type"):
        labels=defaultdict(list)
        for a in scored:
            key=m.jobs[a.job_id]["country"] if field=="country" else m.classification(a.job_id,"job_type")
            labels[key].append(a.score)
        score_dists.append(distribution("score_population_"+field,(k for k,items in labels.items() for _ in items)))
        grouped_stats.extend(DescriptiveGroup(field,key,describe("scores",values)) for key,values in
                             sorted(labels.items(),key=lambda x:x[0] or ""))
    trends=defaultdict(list)
    for a in selected:
        d=calendar_date(a.run_at)
        if a.successful and a.score is not None and d is not None:
            trends[period_bounds(d,q.period)].append(a.score)
    descriptive=[describe("selected_scores",scores,len(candidates)-len(scored))]
    grouped_stats.extend(DescriptiveGroup("assessment_period",start.isoformat(),describe("scores",values),start,end)
                         for (start,end),values in sorted(trends.items()))
    if q.score_population is ScorePopulation.CURRENT:
        discovery_groups=defaultdict(list)
        for a in scored:
            day=calendar_date(m.jobs[a.job_id]["first_seen"])
            if day is not None:
                discovery_groups[period_bounds(day,q.period)].append(a.score)
        grouped_stats.extend(DescriptiveGroup("discovery_period",start.isoformat(),describe("scores",values),start,end)
                             for (start,end),values in sorted(discovery_groups.items()))
    return Statistics(metrics=metrics(**_matching_inventory(m),invalid_matching_records=m.invalid_matching_records,
        native_attempts=len(selected),successful_attempts=sum(a.successful for a in selected),
        validated_success_attempts=sum(a.status in (MatchingStatus.SUCCEEDED,MatchingStatus.SUPERSEDED_SUCCEEDED) for a in selected),
        failed_attempts=sum(a.status in (MatchingStatus.FAILED,MatchingStatus.SUPERSEDED_FAILED) for a in selected),
        skipped_attempts=sum(a.status in (MatchingStatus.SKIPPED,MatchingStatus.SUPERSEDED_SKIPPED) for a in selected),
        superseded_attempts=sum(a.superseded for a in selected),imported_attempts=sum(a.origin is MatchingOrigin.LEGACY_IMPORT for a in history),
        unknown_assessment_dates=sum(a.origin is MatchingOrigin.LEGACY_IMPORT or calendar_date(a.run_at) is None for a in history),
        scores=len(scores),missing_scores=len(candidates)-len(scored)),
        series=(series("native_assessments",(calendar_date(a.run_at) for a in native),q),
                series("successful_native_assessments",(calendar_date(a.run_at) for a in native if a.successful),q)),
        distributions=tuple(score_dists),descriptive=tuple(descriptive),descriptive_groups=tuple(grouped_stats),
        warnings=("score_population_is_current_snapshot_except_all_attempts","native_and_imported_scores_are_separate",
                  "assessment_trends_use_native_execution_dates","score_not_probability","current_classifications_not_historical"))


def _funnel(m, records):
    q=m.query
    ids=m.job_ids
    screened={i for i in ids if i in m.screening_views and m.screening_views[i].state.latest_current_deterministic is not None
              and m.screening_views[i].state.latest_current_deterministic.state in (ScreeningState.BASIC_PASSED,ScreeningState.BASIC_REJECTED)}
    passed={i for i in screened if m.screening_views[i].state.latest_current_deterministic.state is ScreeningState.BASIC_PASSED}
    ai={i for i in ids if i in m.screening_views and m.screening_views[i].state.has_ai_decision}
    accepted={i for i in ai if m.screening_views[i].state.state is ScreeningState.AI_ACCEPTED}
    matched={i for i,s in m.matching_states.items() if i in ids and s.effective_assessment is not None}
    submitted=[r for r in records if r.submitted and (r.submission_day is None or r.submission_day<=q.reference_date)]
    def linked(rs):
        return {r.row["job_id"] for r in rs if r.row["job_id"] in ids}
    applied=linked(submitted)
    interviewed=linked([r for r in submitted if r.reached("interview")])
    offers=linked([r for r in submitted if r.reached("offer")])
    steps=(("discovered",ids),("screened",screened),("passed",passed),("ai_screened",ai),
           ("ai_accepted",accepted),("matched",matched),("submitted",applied),("interviewed",interviewed),("offered",offers))
    inventory=tuple(Metric("inventory_"+name,len(pop)) for name,pop in steps)
    cohort={i for i in ids if calendar_date(m.jobs[i]["first_seen"]) is not None and q.includes(calendar_date(m.jobs[i]["first_seen"]))}
    observations=[]
    for name,pop in steps:
        cohort=cohort & pop
        observations.append(Metric("cohort_"+name,len(cohort)))
        if name=="matched":
            threshold_cohort={i for i in cohort if m.matching_states[i].effective_score is not None
                              and m.matching_states[i].effective_score>=q.score_threshold}
            observations.extend((Metric("cohort_matched_above_threshold",len(threshold_cohort)),
                                 Metric("cohort_submitted_above_threshold",len(threshold_cohort & applied))))
    return Statistics(metrics=inventory+tuple(observations)+metrics(
        submitted_without_current_pass=len(applied-passed),submitted_without_current_ai_acceptance=len(applied-accepted),
        submitted_without_current_match=len(applied-matched),
        manual_submitted=sum(r.row["job_id"] is None and r.row["snapshot_origin"]=="manual" for r in submitted)),
        warnings=("inventory_counts_are_independent","cohort_is_current_state_intersection_not_historical_sequence",
                  "bypass_counts_compare_current_states_not_proven_submission_time_decisions"))


def _generation(m):
    q=m.query
    runs=[r for r in m.runs.values() if q.includes(calendar_date(r["started_at"] or r["created_at"]))]
    selected={r["id"] for r in runs}
    stages=[r for r in m.stages if r["run_id"] in selected]
    # Local fallback is proven by the frozen plan's stage action, not zero tokens.
    local=m.db.execute("""SELECT s.id FROM application_generation_stages s JOIN application_generation_runs r ON r.id=s.run_id
        JOIN json_each(CASE WHEN json_valid(r.plan_json) THEN CASE WHEN json_type(r.plan_json,'$.data.stages')='array'
            THEN json_extract(r.plan_json,'$.data.stages') END END) p
        ON CASE WHEN p.type='object' THEN json_extract(p.value,'$.stage') END=s.stage
        WHERE CASE WHEN p.type='object' THEN json_extract(p.value,'$.action') END='local_fallback'
        AND s.status='succeeded'""")
    fallback_ids={r[0] for r in local}
    docs=[r for r in m.documents if q.includes(calendar_date(r["registered_at"]))]
    registered=[r for r in docs if r["publication_status"] in ("published","historical","unverified")]
    approved_ids={e["document_id"] for events in m.events.values() for e in events
                  if e["event_type"]=="document_approved"}
    approved=[r for r in registered if r["id"] in approved_ids]
    return Statistics(metrics=metrics(generation_runs=len(runs),linked_resume_runs=sum(r["parent_run_id"] is not None for r in runs),
        full_runs=sum(r["mode"]=="full" for r in runs),quick_runs=sum(r["mode"]=="quick" for r in runs),
        finalisation_runs=sum(r["mode"]=="finalise" for r in runs),
        stage_attempts=len(stages),local_fallback_stages=sum(r["id"] in fallback_ids for r in stages),
        retried_stages=sum(r["attempt"]>1 for r in stages),registered_cv=sum(r["document_type"].casefold()=="cv" for r in registered),
        registered_cover_letter=sum(r["document_type"].casefold() in ("cover_letter","letter") for r in registered),
        registered_pdf=sum(r["file_format"]=="pdf" for r in registered),approved_documents=len(approved),
        imported_documents=sum(r["origin"]=="imported" for r in registered),
        applications_with_documents=len({r["application_id"] for r in registered}),
        applications_with_approved_documents=len({r["application_id"] for r in approved}),
        unknown_registration_dates=sum(calendar_date(r["registered_at"]) is None for r in m.documents)),
        distributions=(distribution("run_status",(r["status"] for r in runs)),distribution("stage_status",(r["status"] for r in stages)),
                       distribution("document_publication",(r["publication_status"] for r in docs))),
        series=(series("generation_runs",(calendar_date(r["started_at"] or r["created_at"]) for r in m.runs.values()),q),
                series("document_registration",(calendar_date(r["registered_at"]) for r in m.documents),q)),
        warnings=("document_metadata_only_not_filesystem_verification","run_modes_and_resume_lineage_overlap"))


def _activity(m, *, query=None, operational=False):
    q=query or m.query
    activities=[]
    def add(identity,kind,stamp,occurred=None,job=None,app=None,outcome=None,origin="native"):
        if calendar_date(stamp) is not None and q.includes(calendar_date(stamp)):
            activities.append(Activity(identity,kind,stamp,occurred,job,app,outcome,origin))
    for r in m.scrape_runs:
        add("scrape:"+r["id"],"scrape_completed",r["completed_at"],r["completed_at"],outcome=r["status"])
    # Activity needs only identity/status metadata, not AI response/accounting payloads.
    for kind,sql in (
        ("screening","SELECT id,job_id,run_at,status FROM screening_runs WHERE source_db IS NULL"),
        ("matching","SELECT id,job_id,run_at,status FROM matching_runs WHERE source_db IS NULL AND "
                    "status IN ('SUCCEEDED','FAILED','SKIPPED','SUPERSEDED_SUCCEEDED','SUPERSEDED_FAILED','SUPERSEDED_SKIPPED') "
                    "AND legacy_score IS NULL AND legacy_level IS NULL AND legacy_strengths IS NULL "
                    "AND legacy_gaps IS NULL AND legacy_reason IS NULL")):
        for r in m.db.execute(sql):
            if r["job_id"] not in m.job_ids or not in_scope(q,False):
                continue
            if kind=="screening" and r["status"] not in {x.value for x in ScreeningState} | {"AI_SUPERSEDED","BASIC_PASSED_AI_PRESERVED"}:
                continue
            add(f"{kind}:{r['id']}",kind,r["run_at"],r["run_at"],job=r["job_id"],outcome=r["status"])
    for app_id,events in m.events.items():
        for e in events:
            if e["event_type"] not in {x.value for x in EventType} or e["event_type"] in ("notes_updated","preparation_match_changed"):
                continue
            if operational and e["event_type"] in ("application_storage_assigned", "document_reserved", "generation_created"):
                continue
            outcome=e["new_status"] if e["new_status"] in {x.value for x in RecruitmentStatus} else None
            if operational and e["event_type"] == "generation_finished" and e["generation_status"] in ("succeeded","partial","failed","cancelled","interrupted"):
                outcome=e["generation_status"]
            add(f"event:{e['id']}",e["event_type"],e["recorded_at"],e["actual_occurred_at"]
                if e["date_precision"]!="unknown" else None,app=app_id,
                job=m.applications[app_id]["job_id"],outcome=outcome)
    # Stable UTC chronological ordering for offset timestamps, stable tie by identity.
    from datetime import datetime, timezone
    def key(a):
        try:
            stamp=datetime.fromisoformat(a.recorded_at.replace("Z","+00:00"))
            stamp=stamp.astimezone(timezone.utc) if stamp.tzinfo else stamp.replace(tzinfo=timezone.utc)
            return stamp,a.identity
        except ValueError:
            return datetime.min.replace(tzinfo=timezone.utc),a.identity
    from heapq import nlargest
    return tuple(nlargest(q.activity_limit,activities,key=key))


class AnalyticsService:
    """One read-only transaction per operation, no retained connection or cache."""
    def __init__(self,database_path: Path):
        self.database_path=Path(database_path)

    def _read(self,query,operation):
        if not isinstance(query,AnalyticsQuery):
            raise TypeError("Analytics requires an immutable AnalyticsQuery")
        with read_snapshot(self.database_path) as db:
            return operation(ReadModel(db,query))

    def discovery(self,query): return self._read(query,_discovery)
    def screening(self,query): return self._read(query,_screening)
    def matching(self,query): return self._read(query,_matching)
    def applications(self,query): return self._read(query,lambda m: application_statistics(recruitment(m),query))
    def conversions(self,query): return self._read(query,lambda m: conversions(recruitment(m),query))
    def cohorts(self,query): return self._read(query,lambda m: cohorts(recruitment(m),query))
    def strategy(self,query): return self._read(query,lambda m: strategy(recruitment(m),query))
    def generation(self,query): return self._read(query,_generation)
    def ai_usage(self,query): return self._read(query,lambda m: usage_statistics(usage_records(m),query))
    def recent_activity(self,query): return self._read(query,_activity)
    def funnel(self,query): return self._read(query,lambda m: _funnel(m,recruitment(m)))

    def dashboard(self,query):
        def build(m):
            from dataclasses import replace
            recent=replace(query,start=query.reference_date.replace(day=1),end=query.reference_date) if query.all_time else query
            inventory=_screening_inventory(m)
            match=_matching_inventory(m)
            records=recruitment(m)
            active=[r for r in records if r.row["archived_at"] is None]
            counts=metrics(discovered_recent=sum(recent.includes(calendar_date(m.jobs[i]["first_seen"]))
                         for i in m.job_ids if calendar_date(m.jobs[i]["first_seen"]) is not None),
                awaiting_deterministic=inventory["awaiting_deterministic"],awaiting_ai=inventory["awaiting_ai"],
                awaiting_matching=match["awaiting_matching"],strong_or_excellent=match["strong_or_excellent"],
                preparing=sum(r.row["status"]=="Preparing" for r in active),
                ready=sum(r.row["status"]=="Ready to submit" for r in active),
                submitted_this_month=sum(r.submitted and r.submission_day is not None and
                     query.reference_date.replace(day=1)<=r.submission_day<=query.reference_date for r in records),
                awaiting_recorded_response=sum(r.submitted and r.unresolved and not any(r.reached(x) for x in
                     ("response","assessment","interview","offer","rejection")) for r in active),
                progressing=sum(r.row["status"] in ("Assessment","Interview") for r in active),
                interviewed_recent=sum(any(recent.includes(day) for day in r.milestones.get("interview",())) for r in records),
                offers_recent=sum(any(recent.includes(day) for day in r.milestones.get("offer",())) for r in records))
            return Dashboard(query,Statistics(metrics=counts,warnings=("default_recent_window_month_to_date",
                "backlogs_require_reviewed_configuration","current_inventory_not_historical_as_of")),
                usage_statistics(usage_records(m,selected_query=recent),recent,total_only=True),_activity(m))
        return self._read(query,build)

    def operational_dashboard(self, query, *, context=None, ai_ready=None, matching_ready=None):
        """Round 5A operational view; existing Phase 7A reports remain unchanged."""
        from .analytics_dashboard import build_dashboard
        from .contracts import TaskContext
        import sqlite3
        context = context or TaskContext()
        context.raise_if_cancelled()
        def build(model):
            model.db.set_progress_handler(lambda: int(context.cancellation_requested), 1000)
            try:
                return build_dashboard(model, context, ai_ready=ai_ready, matching_ready=matching_ready)
            except sqlite3.OperationalError:
                context.raise_if_cancelled()
                raise
            finally:
                model.db.set_progress_handler(None, 0)
        return self._read(query, build)

    def overview(self,query): return self.dashboard(query).summary

    def workspace_report(self, query, view, *, context=None, assessment_origin=None, submission_score_range=None):
        """One cancellable read snapshot for the selected Analytics workspace tab."""
        from .analytics_workspace import build_report
        from .contracts import TaskContext
        import sqlite3
        context = context or TaskContext()
        context.raise_if_cancelled()
        def build(model):
            model.db.set_progress_handler(lambda: int(context.cancellation_requested), 1000)
            try:
                result = build_report(model, view, context, assessment_origin, submission_score_range)
                context.raise_if_cancelled()
                return result
            except sqlite3.OperationalError:
                context.raise_if_cancelled()
                raise
            finally:
                model.db.set_progress_handler(None, 0)
        return self._read(query, build)

    def snapshot(self,query):
        def build(m):
            records=recruitment(m)
            return AnalyticsSnapshot(query,_discovery(m),_screening(m),_matching(m),
                application_statistics(records,query),_funnel(m,records),_generation(m),
                cohorts(records,query),strategy(records,query),usage_statistics(usage_records(m),query),_activity(m))
        return self._read(query,build)
