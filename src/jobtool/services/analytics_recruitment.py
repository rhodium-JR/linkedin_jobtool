"""Application populations, effective recruitment events and cohort statistics."""
from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from datetime import date

from .analytics_contracts import OutcomeGroup, Statistics
from .analytics_queries import (calendar_date, describe, distribution, metrics, period_bounds,
                                rate, series, submission_score)
from .applications import EventType, RecruitmentStatus, POST_SUBMISSION, known_after
from .matching import match_level_for_score

TERMINAL = {RecruitmentStatus.OFFER.value, RecruitmentStatus.REJECTED.value, RecruitmentStatus.WITHDRAWN.value}
MILESTONES = {
    EventType.ASSESSMENT_SCHEDULED.value: "assessment",
    EventType.ASSESSMENT_COMPLETED.value: "assessment",
    EventType.INTERVIEW_SCHEDULED.value: "interview",
    EventType.INTERVIEW_COMPLETED.value: "interview",
    EventType.OFFER.value: "offer",
    EventType.REJECTION.value: "rejection",
    EventType.WITHDRAWAL.value: "withdrawal",
    EventType.RESPONSE.value: "response",
    EventType.NO_RESPONSE.value: "no_response",
}
STATUS_MILESTONE = {RecruitmentStatus.ASSESSMENT.value: "assessment",
                    RecruitmentStatus.INTERVIEW.value: "interview",
                    RecruitmentStatus.OFFER.value: "offer",
                    RecruitmentStatus.REJECTED.value: "rejection",
                    RecruitmentStatus.WITHDRAWN.value: "withdrawal",
                    RecruitmentStatus.NO_RESPONSE.value: "no_response"}
# Scheduled events measure reaching a recruitment milestone, not attending an interview.
EVENT_TYPES = frozenset(MILESTONES) | {EventType.STATUS_CHANGED.value}


@dataclass
class Recruitment:
    row: object
    submitted: bool
    submission_day: date | None
    created_day: date | None
    milestones: dict
    events: tuple
    corrected: int
    ambiguous: int
    current_terminal: bool
    invalid_dates: int
    invalid_milestones: tuple[str, ...]
    effective_event_ids: tuple[int, ...] = ()

    def reached(self, milestone):
        return bool(self.milestones.get(milestone))

    def first(self, milestone):
        return min((d for d in self.milestones.get(milestone, ()) if d is not None), default=None)

    @property
    def unresolved(self):
        return not self.current_terminal

    def interview_offer_days(self):
        """Earliest valid dated interview-to-offer pair; exact same-day order when known."""
        interviews=[(day,stamp) for kind,day,_,stamp in self.events if kind=="interview" and day is not None]
        offers=[(day,stamp) for kind,day,_,stamp in self.events if kind=="offer" and day is not None]
        if not interviews or not offers:
            return None
        first_day=min(day for day,_ in interviews)
        qualifying=[offer_day for offer_day,offer_stamp in offers for interview_day,interview_stamp in interviews
                    if interview_day==first_day and (offer_day>interview_day or (offer_day==interview_day and
                    offer_stamp is not None and interview_stamp is not None and not known_after(interview_stamp,offer_stamp)))]
        return (min(qualifying)-first_day).days if qualifying else None

    @property
    def interview_offer(self):
        return self.interview_offer_days() is not None

    @property
    def interview_offer_order_unknown(self):
        return self.reached("interview") and self.reached("offer") and not self.interview_offer and (
            self.first("interview") is None or self.first("offer") is None or any(
                iday==oday and (its is None or ots is None) for ik,iday,_,its in self.events if ik=="interview"
                for ok,oday,_,ots in self.events if ok=="offer"))


def recruitment(model):
    """Effective latest submission epoch, with conservative status-correction handling.

    Corrections identify a status, not an event ID. Invalidate the affected milestone
    category within the current submission epoch; retain unrelated milestones.
    """
    q = model.query
    records = []
    for app_id, r in model.applications.items():
        submitted = r["submission_recorded_at"] is not None
        submission_day = calendar_date(r["applied_at"], r["submission_date_precision"])
        created = calendar_date(r["created_at"])
        events = []
        corrected = ambiguous = invalid = 0
        for e in model.events.get(app_id, ()):
            kind = e["event_type"]
            if kind == EventType.SUBMISSION_CORRECTED.value and e["reversed"] == 1:
                corrected += len(events)
                events.clear()
                continue
            if kind == EventType.STATUS_CORRECTED.value:
                affected = STATUS_MILESTONE.get(e["previous_status"])
                replacement = STATUS_MILESTONE.get(e["new_status"])
                if affected and affected != replacement:
                    old = len(events)
                    events = [item for item in events if item[0] != affected]
                    corrected += old-len(events)
                    if old != len(events):
                        ambiguous += 1
                # Correction date is not a historical milestone date.
                continue
            if kind not in EVENT_TYPES or (kind == EventType.STATUS_CHANGED.value and
                    e["new_status"] not in {status.value for status in POST_SUBMISSION}):
                continue
            milestone = MILESTONES.get(kind) or STATUS_MILESTONE.get(e["new_status"])
            day = calendar_date(e["actual_occurred_at"], e["date_precision"])
            events.append((milestone, day, kind, e["actual_occurred_at"] if e["date_precision"]=="timestamp" else None, e["id"]))
        # Reversed submissions do not establish recruitment attainment; unknown
        # historical event dates remain undated, never replaced with recorded_at.
        valid_events = []
        valid_ids = []
        invalid_milestones = []
        milestones = defaultdict(list)
        if submitted and (submission_day is None or submission_day <= q.reference_date):
            for milestone, day, kind, timestamp, event_id in events:
                if day is not None and day > q.reference_date:
                    continue
                timestamp_before = timestamp is not None and r["submission_date_precision"]=="timestamp" and known_after(r["applied_at"],timestamp)
                if timestamp_before or (day is not None and submission_day is not None and day < submission_day):
                    invalid += 1
                    if milestone:
                        invalid_milestones.append(milestone)
                    continue
                valid_events.append((milestone, day, kind, timestamp))
                valid_ids.append(event_id)
                if milestone:
                    milestones[milestone].append(day)
        terminal = r["status"] in TERMINAL
        # Use recorded terminal milestones for retrospective cohorts. Current
        # status cannot be reconstructed at an earlier date after a correction.
        if terminal and not any(milestones.get(x) for x in ("offer", "rejection", "withdrawal")):
            terminal = False
        records.append(Recruitment(r, submitted, submission_day, created, dict(milestones),
                                   tuple(valid_events), corrected, ambiguous, terminal, invalid,tuple(invalid_milestones),tuple(valid_ids)))
    return records


def submitted_population(records, q):
    return [r for r in records if r.submitted and q.includes(r.submission_day)
            and (not q.minimum_follow_up_days or r.submission_day is not None and
                 (q.reference_date-r.submission_day).days >= q.minimum_follow_up_days)]


def conversions(records, q):
    submitted = submitted_population(records, q)
    interviewed = [r for r in submitted if r.reached("interview")]
    population = "applications with explicit submission in selected cohort"
    # Preparation conversion has a creation cohort rather than a submission-date
    # numerator over an unrelated creation-date denominator.
    created = [r for r in records if q.includes(r.created_day)]
    created_submitted = sum(r.submitted and (r.submission_day is None or r.submission_day <= q.reference_date) for r in created)
    return (rate("preparation_to_submission", created_submitted, len(created), "application creation cohort", q),
            rate("interview", len(interviewed), len(submitted), population, q),
            rate("offer", sum(r.reached("offer") for r in submitted), len(submitted), population, q),
            rate("interview_to_offer", sum(r.interview_offer for r in interviewed), len(interviewed),
                 "interviewed submitted applications; dated subsequent offer", q),
            rate("rejection", sum(r.reached("rejection") for r in submitted), len(submitted), population, q),
            rate("withdrawal", sum(r.reached("withdrawal") for r in submitted), len(submitted), population, q),
            rate("recorded_response", sum(r.reached("response") for r in submitted), len(submitted),
                 population+"; explicit response_received only", q),
            rate("resolved", sum(r.current_terminal for r in submitted), len(submitted), population, q))


def application_statistics(records, q):
    submitted = submitted_population(records, q)
    all_submitted = [r for r in records if r.submitted]
    active = [r for r in records if r.row["archived_at"] is None]
    status = lambda r, *values: r.row["status"] in values
    timings = []
    for identity, milestone in (("submission_to_response", "response"), ("submission_to_interview", "interview"),
                                ("submission_to_assessment", "assessment"), ("submission_to_offer", "offer"),
                                ("submission_to_rejection", "rejection"), ("interview_to_offer", "offer")):
        values, excluded = [], 0
        for r in submitted:
            if not r.reached(milestone):
                excluded += int(milestone in r.invalid_milestones)
                continue
            if identity == "interview_to_offer" and not r.reached("interview"):
                continue
            if identity == "interview_to_offer":
                duration=r.interview_offer_days()
                if duration is None:
                    excluded += 1
                else:
                    values.append(duration)
                continue
            start = r.submission_day
            end = r.first(milestone)
            if start is None or end is None or end < start:
                excluded += 1
            else:
                values.append((end-start).days)
        timings.append(describe(identity, values, excluded))
    values = [(r.submission_day-r.created_day).days for r in submitted if
              r.submission_day and r.created_day and r.submission_day >= r.created_day]
    timings.append(describe("creation_to_submission", values, len(submitted)-len(values)))
    waiting = [r for r in submitted if r.unresolved]
    values = [(q.reference_date-r.submission_day).days for r in waiting if r.submission_day]
    timings.append(describe("unresolved_wait_days", values, len(waiting)-len(values)))
    event_series = []
    event_counts = {}
    for milestone in ("assessment", "interview", "offer", "rejection", "withdrawal", "response", "no_response"):
        dates = [day for r in records for day in r.milestones.get(milestone, ())]
        event_series.append(series(milestone+"_events", dates, q))
        event_counts[milestone+"_events"] = sum(q.includes(day) for day in dates)
        event_counts[milestone+"_event_applications"] = sum(any(q.includes(day) for day in r.milestones.get(milestone, ())) for r in records)
        event_counts["reached_"+milestone] = sum(r.reached(milestone) for r in submitted)
    return Statistics(
        metrics=metrics(total_applications=len(records), active_applications=len(active),
            archived_applications=len(records)-len(active), preparing=sum(status(r, "Preparing") for r in records),
            ready=sum(status(r, "Ready to submit") for r in records),
            submitted=len(all_submitted), unsubmitted=len(records)-len(all_submitted),
            submitted_in_cohort=len(submitted), known_submission_dates=sum(r.submission_day is not None for r in all_submitted),
            unknown_submission_dates=sum(r.submission_day is None for r in all_submitted),
            manual=sum(r.row["job_id"] is None and r.row["snapshot_origin"] == "manual" for r in records),
            vacancy_linked=sum(r.row["snapshot_job_id"] is not None or r.row["job_id"] is not None for r in records),
            legacy_unverified_submission=sum(not r.submitted and r.row["applied_at"] is not None for r in records),
            awaiting_response=sum(r.submitted and r.unresolved and not r.reached("response") and
                                  not any(r.reached(x) for x in ("assessment","interview","offer","rejection")) for r in active),
            progressing=sum(status(r,"Assessment","Interview") for r in active),
            terminal_current=sum(r.row["status"] in TERMINAL for r in records),
            corrected_events_excluded=sum(r.corrected for r in records),
            ambiguous_corrections=sum(r.ambiguous for r in records),
            inconsistent_event_dates=sum(r.invalid_dates for r in records),
            missing_submission_match=sum(submission_score(r.row) is None for r in submitted),
            interview_offer_order_unknown=sum(r.interview_offer_order_unknown for r in submitted),
            unknown_event_dates=sum(day is None for r in records for _,day,_,_ in r.events),
            invalid_submission_snapshot=sum(not r.row["match_valid"] for r in records),
            **event_counts),
        rates=conversions(records,q),
        series=(series("created", (r.created_day for r in records),q),
                series("submitted", (r.submission_day for r in all_submitted),q),
                series("recruitment_events", (day for r in records for _,day,_,_ in r.events),q),*event_series),
        distributions=(distribution("current_status", (r.row["status"] if r.row["status"] in
                       {s.value for s in RecruitmentStatus} else None for r in records)),),
        descriptive=tuple(timings),
        warnings=("current_status_not_historical_as_of", "response_explicit_event_only",
                  "status_corrections_have_no_event_identity", "unknown_dates_excluded_from_buckets",
                  "category_and_seniority_filters_not_applicable_to_applications"))


def outcome_group(dimension, key, records, q, *, start=None, end=None):
    total = len(records)
    interviewed = sum(r.reached("interview") for r in records)
    offered = sum(r.reached("offer") for r in records)
    rejected = sum(r.reached("rejection") for r in records)
    ages = [(q.reference_date-r.submission_day).days for r in records if r.submission_day]
    return OutcomeGroup(dimension,key,total,interviewed,offered,rejected,sum(r.unresolved for r in records),
        tuple(rate(k,n,total,"submitted applications in group",q) for k,n in
              (("interview",interviewed),("offer",offered),("rejection",rejected))),
        start,end,min(ages,default=None),max(ages,default=None))


def cohorts(records,q):
    groups = defaultdict(list)
    for r in submitted_population(records,q):
        if r.submission_day:
            groups[period_bounds(r.submission_day,q.period)].append(r)
    if q.start is not None and q.end is not None:
        for bucket in series("cohort_buckets",(),q).buckets:
            groups.setdefault((bucket.start,bucket.end),[])
    return tuple(outcome_group("submission_cohort",start.isoformat(),group,q,start=start,end=end)
                 for (start,end),group in sorted(groups.items()))


def strategy(records,q):
    groups = defaultdict(list)
    for r in submitted_population(records,q):
        row = r.row
        score = submission_score(row)
        origin = row["match_origin"] if row["match_origin"] in ("native","legacy_import") else "unverified"
        band = next((f"{a}-{b-1}" for a,b in zip(q.score_bands,q.score_bands[1:]) if score is not None and a <= score < b),None)
        dimensions = {
            "submission_score_band": f"{origin}:{band}" if band is not None else None,
            "submission_matching_level": f"{origin}:{match_level_for_score(score).value}" if score is not None else None,
            "submission_score_threshold": f"{origin}:{'>=' if score >= q.score_threshold else '<'}{q.score_threshold}" if score is not None else None,
            "submission_assessment_origin": origin if score is not None else None,
            "company": row["company_snapshot"], "country": row["country_snapshot"], "location": row["location_snapshot"],
            "job_category": None, "seniority": None, "employment_type": None,
            "association": "vacancy_linked" if row["job_id"] is not None or row["snapshot_job_id"] is not None else
                           "manual" if row["snapshot_origin"] == "manual" else "unverified",
        }
        for dimension,key in dimensions.items():
            groups[dimension,key or None].append(r)
    return tuple(outcome_group(d,k,group,q) for (d,k),group in sorted(groups.items(),key=lambda x:(x[0][0],x[0][1] or "")))
