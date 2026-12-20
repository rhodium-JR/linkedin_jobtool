"""Durable AI usage: aggregate receipts without executing recovery or providers."""
from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, fields

from .ai_usage import TokenUsage
from .application_checkpoints import recover_accounting
from .application_generation import StageAccounting
from .analytics_contracts import TokenCoverage, UsageGroup
from .analytics_queries import calendar_date, period_bounds, in_scope
from .matching import MatchingOrigin
from .screening import ScreeningStage, ScreeningState


@dataclass(frozen=True)
class UsageRecord:
    workflow: str
    model: str | None
    day: object
    mode: str | None = None
    stage: str | None = None
    logical: int = 0
    invocations: int = 0
    sent: int = 0
    responses: int = 0
    validated: int = 0
    retries: int = 0
    uncertain: int = 0
    unavailable: int = 0
    incomplete_invocations: bool = False
    tokens: tuple[TokenUsage, ...] = ()
    local_failures: int = 0
    persisted_outputs: int = 0


def stage_accounting(row):
    """Only durable accounting. An unmatched start is one potentially sent request."""
    if row["status"] == "reused":
        return StageAccounting(), False, False
    if row["accounting_json"] is None:
        return None, False, False
    try:
        account = recover_accounting(StageAccounting.decode(row["accounting_json"]))
        pending = bool(account.request_checkpoints and account.request_checkpoints[-1].phase == "start")
        return account, pending, account.expenditure_uncertain
    except (ValueError, KeyError, TypeError, AttributeError, RuntimeError):
        return None, False, False


def usage_records(model, *, selected_query=None):
    q = model.query
    window = selected_query or q
    records = []
    for workflow, histories in (("ai_screening",model.screening_history),("matching",model.matching_history)):
        for job_id, attempts in histories.items():
            if job_id not in model.job_ids:
                continue
            for attempt in attempts:
                if workflow == "ai_screening" and attempt.stage is not ScreeningStage.AI:
                    continue
                if workflow == "matching" and attempt.origin is MatchingOrigin.LEGACY_IMPORT:
                    continue
                if not in_scope(q, False):
                    continue
                day = calendar_date(attempt.run_at)
                if selected_query is not None and day is not None and not window.includes(day):
                    continue
                persisted = int((attempt.state in (ScreeningState.AI_ACCEPTED,ScreeningState.AI_REJECTED)
                    and attempt.inapplicable_reason is None) if workflow=="ai_screening" else attempt.successful)
                usage = attempt.request_usage
                if usage is None:
                    records.append(UsageRecord(workflow,attempt.model,day,unavailable=1,incomplete_invocations=True,persisted_outputs=persisted))
                    continue
                count = len(usage)
                records.append(UsageRecord(workflow,attempt.model,day,logical=1,invocations=count,sent=count,
                    responses=sum(r.response_received for r in usage),
                    validated=sum(r.response_received and r.error_code is None for r in usage),
                    retries=max(count-1,0),uncertain=sum(not r.response_received and r.tokens.total_tokens is None for r in usage),
                    incomplete_invocations=True,tokens=tuple(r.tokens for r in usage),persisted_outputs=persisted))
    for row in model.stages:
        run = model.runs[row["run_id"]]
        workflow = "p10_finalisation" if row["stage"] == "P10" else "application_generation"
        day = calendar_date(row["started_at"] or row["created_at"])
        if selected_query is not None and day is not None and not window.includes(day):
            continue
        if row["status"] == "reused":
            # Parent usage remains attached to its original stage.
            continue
        account,pending,uncertain = stage_accounting(row)
        if account is None:
            if row["status"] not in ("planned","skipped"):
                records.append(UsageRecord(workflow,run["model"],day,run["mode"],row["stage"],unavailable=1,
                                           incomplete_invocations=True))
            continue
        # A local fallback with no requests is not a paid stage.
        if not (account.logical_starts or account.provider_invocations or pending or account.expenditure_uncertain or account.local_failures):
            continue
        records.append(UsageRecord(workflow,run["model"],day,run["mode"],row["stage"],
            logical=account.logical_starts,invocations=account.provider_invocations,
            sent=account.potentially_sent_requests+int(pending),responses=sum(r.response_received for r in account.request_usage),
            validated=account.validated_outputs,retries=account.retries,
            uncertain=max(int(uncertain),int(pending),account.potentially_sent_requests-len(account.request_usage)),
            incomplete_invocations=pending,tokens=tuple(r.tokens for r in account.request_usage),
            local_failures=account.local_failures,persisted_outputs=account.persisted_artifacts))
    return records


def aggregate(records, dimension="total", key=None, *, unknown_dates=0):
    tokens = []
    sent = sum(r.sent for r in records)
    for field in fields(TokenUsage):
        values = [value for record in records for usage in record.tokens
                  if (value := getattr(usage,field.name)) is not None]
        tokens.append(TokenCoverage(field.name,sum(values) if values else None,len(values),sent))
    return UsageGroup(dimension,key,sum(r.logical for r in records),sum(r.invocations for r in records),
        sent,sum(r.responses for r in records),sum(r.validated for r in records),sum(r.retries for r in records),
        sum(r.uncertain for r in records),sum(r.unavailable for r in records),tuple(tokens),unknown_dates,
        any(r.incomplete_invocations for r in records),
        sum(any(getattr(usage,f.name) is not None for f in fields(TokenUsage)) for r in records for usage in r.tokens),
        sum(r.local_failures for r in records),sum(r.persisted_outputs for r in records))


def usage_statistics(records,q,*,total_only=False):
    selected = [r for r in records if q.includes(r.day)]
    total = aggregate(selected,unknown_dates=sum(r.day is None for r in records))
    if total_only:
        return total
    groups = defaultdict(list)
    for r in selected:
        groups["workflow",r.workflow].append(r)
        groups["model",r.model].append(r)
        if r.day is not None:
            groups["period",period_bounds(r.day,q.period)[0].isoformat()].append(r)
        else:
            groups["period",None].append(r)
        if r.mode:
            groups["generation_mode",r.mode].append(r)
        if r.stage:
            groups["stage",r.stage].append(r)
    return (total,*(aggregate(group,dimension,key) for (dimension,key),group in
                    sorted(groups.items(),key=lambda x:(x[0][0],x[0][1] or ""))))
