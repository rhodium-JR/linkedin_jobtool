"""Explicit interview-round history and reviewable calendar-month inactivity."""
from calendar import monthrange
from dataclasses import dataclass
from datetime import date, datetime
import json

from .applications import EventType, RecruitmentStatus, ApplicationError, occurrence

INTERVIEWS = {EventType.INTERVIEW_SCHEDULED.value, EventType.INTERVIEW_COMPLETED.value}
SCHEDULED = {EventType.INTERVIEW_SCHEDULED.value, EventType.ASSESSMENT_SCHEDULED.value}
ACTIVITY = INTERVIEWS | SCHEDULED | {EventType.RESPONSE.value, EventType.ASSESSMENT_COMPLETED.value}
RELEVANT = ACTIVITY | {EventType.INTERVIEW_ROUND_CORRECTED.value, EventType.STATUS_CHANGED.value,
    EventType.STATUS_CORRECTED.value, EventType.NO_RESPONSE.value, EventType.SUBMITTED.value,
    EventType.SUBMISSION_CORRECTED.value, EventType.OFFER.value, EventType.REJECTION.value, EventType.WITHDRAWAL.value}
UNRESOLVED = {RecruitmentStatus.APPLIED, RecruitmentStatus.ASSESSMENT, RecruitmentStatus.INTERVIEW}


def event_metadata(event):
    try:
        value = json.loads(event["metadata_json"] or "{}")
        return value if isinstance(value, dict) else {}
    except (ValueError, TypeError):
        return {}


def validate_round(number):
    if number is not None and (type(number) is not int or not 1 <= number <= 999):
        raise ApplicationError("Interview round must be 1–999 or explicitly unknown")
    return number


def event_rounds(events):
    """Corrections supersede only their explicitly selected original event."""
    rounds = {}
    for event in events:
        meta = event_metadata(event)
        if event["event_type"] in INTERVIEWS:
            number = meta.get("interview_round")
            rounds[event["id"]] = number if type(number) is int and 1 <= number <= 999 else None
        elif event["event_type"] == EventType.INTERVIEW_ROUND_CORRECTED.value:
            target = meta.get("target_event_id")
            number = meta.get("interview_round")
            if type(target) is int and target in rounds and (number is None or type(number) is int and 1 <= number <= 999):
                rounds[target] = number
    return rounds


def calendar_day(value, precision):
    if precision not in {"timestamp", "date"} or not value:
        return None
    try:
        actual, kind = occurrence(value)
        if kind != precision:
            return None
        return datetime.fromisoformat(actual).astimezone().date() if kind == "timestamp" else date.fromisoformat(actual)
    except (ApplicationError, ValueError, OverflowError, OSError):
        return None


def two_months_after(day):
    month_index = day.year * 12 + day.month - 1 + 2
    year, month = divmod(month_index, 12)
    month += 1
    return date(year, month, min(day.day, monthrange(year, month)[1]))


@dataclass(frozen=True)
class InactivityCandidate:
    application_id: int
    storage_key: str
    company: str | None
    title: str | None
    last_activity: date
    eligible_on: date
    latest_event_id: int
    status: str
    submitted_at: str


@dataclass(frozen=True)
class RecruitmentProgress:
    interview_round: int | None = None
    interview_state: str | None = None
    inferred_no_response: bool = False
    inactive: InactivityCandidate | None = None
    interview_date: date | None = None

    @property
    def interview_label(self):
        if self.interview_round is None:
            return "Unknown" if self.interview_state else "—"
        return f"{self.interview_round} ({self.interview_state})"


def unsuperseded_schedules(activities, rounds):
    """Keep appointments unless a later event supersedes the known round."""
    for event, actual in activities:
        if event["event_type"] not in SCHEDULED:
            continue
        later = [e for e, _ in activities if e["id"] > event["id"]]
        if event["event_type"] == EventType.INTERVIEW_SCHEDULED.value:
            number = rounds.get(event["id"])
            superseded = number is not None and any(e["event_type"] in INTERVIEWS
                and rounds.get(e["id"]) == number for e in later)
        else:
            superseded = any(e["event_type"] in {EventType.ASSESSMENT_SCHEDULED.value,
                EventType.ASSESSMENT_COMPLETED.value} for e in later)
        if not superseded:
            yield event, actual


def upcoming_interviews(application, events, *, today):
    """Actual scheduled dates in the current submission epoch; no invented dates."""
    if not application.submitted or application.archived_at or application.status not in UNRESOLVED:
        return ()
    submitted = calendar_day(application.applied_at, application.submission_date_precision)
    if submitted is not None and submitted > today:
        return ()
    current = []
    for event in events:
        if event["event_type"] == EventType.SUBMISSION_CORRECTED.value and event_metadata(event).get("reversed"):
            current.clear()
        elif (event["event_type"] == EventType.STATUS_CORRECTED.value and
              event["previous_status"] == RecruitmentStatus.INTERVIEW.value and
              event["new_status"] != RecruitmentStatus.INTERVIEW.value):
            current = [e for e in current if e["event_type"] not in INTERVIEWS]
        else:
            current.append(event)
    rounds = event_rounds(current)
    activities = [(e, calendar_day(e["actual_occurred_at"], e["date_precision"]))
                  for e in current if e["event_type"] in INTERVIEWS]
    return tuple((e["id"], day, rounds.get(e["id"])) for e, day in unsuperseded_schedules(activities, rounds)
                 if day is not None and day >= today and (submitted is None or day >= submitted))


def progression(application, events, *, today=None):
    today = today or date.today()
    rounds = event_rounds(events)
    last_interview = next((e for e in reversed(events) if e["event_type"] in INTERVIEWS and rounds.get(e["id"]) is not None), None)
    if last_interview is None:
        last_interview = next((e for e in reversed(events) if e["event_type"] in INTERVIEWS), None)
    number = rounds.get(last_interview["id"]) if last_interview else None
    state = ("scheduled" if last_interview["event_type"] == EventType.INTERVIEW_SCHEDULED.value else "completed") if last_interview else None
    # Only the current status' latest audited transition determines its inference label.
    outcome_event = next((e for e in reversed(events) if e["new_status"] is not None), None)
    inferred = bool(application.status is RecruitmentStatus.NO_RESPONSE and outcome_event is not None
                    and outcome_event["new_status"] == RecruitmentStatus.NO_RESPONSE.value
                    and event_metadata(outcome_event).get("inferred") is True)
    interview_date = calendar_day(last_interview["actual_occurred_at"], last_interview["date_precision"]) if last_interview else None
    result = RecruitmentProgress(number, state, inferred, interview_date=interview_date)
    if application.archived_at or not application.submitted or application.status not in UNRESOLVED:
        return result
    submitted = calendar_day(application.applied_at, application.submission_date_precision)
    if submitted is None or submitted > today:
        return result
    latest = submitted
    activities = []
    # Status changes to interview/assessment are explicit recruitment evidence;
    # notes, generation, storage and general record updates are never activity.
    for event in events:
        kind = event["event_type"]
        is_activity = kind in ACTIVITY or (kind in {EventType.STATUS_CHANGED.value, EventType.STATUS_CORRECTED.value}
            and event["new_status"] in {RecruitmentStatus.INTERVIEW.value, RecruitmentStatus.ASSESSMENT.value})
        if not is_activity:
            continue
        actual = calendar_day(event["actual_occurred_at"], event["date_precision"])
        if actual is None:
            return result  # Unknown recruitment progress cannot prove inactivity.
        if actual >= submitted:
            activities.append((event, actual))
            latest = max(latest, actual)
    if any(actual > today for _, actual in unsuperseded_schedules(activities, rounds)):
        return result
    # Ignore superseded future dates when computing the actual latest activity.
    latest = max([submitted, *(d for _, d in activities if d <= today)])
    if activities and event_metadata(activities[-1][0]).get("ongoing") is True:
        return result
    # Unknown/future non-scheduled occurrences are not reliable elapsed activity.
    if any(d > today and e["event_type"] not in SCHEDULED for e, d in activities):
        return result
    try:
        due = two_months_after(latest)
    except (ValueError, OverflowError):
        return result
    if today < due:
        return result
    return RecruitmentProgress(number, state, inferred, InactivityCandidate(application.id, application.storage_key,
        application.vacancy.company, application.vacancy.title, latest, due,
        max((e["id"] for e in events), default=0), application.raw_status, application.applied_at), interview_date)
