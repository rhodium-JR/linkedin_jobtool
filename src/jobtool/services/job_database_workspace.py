"""Derived vacancy stages for the Job Database read model."""
from enum import Enum

from .screening import ScreeningState


class JobStage(str, Enum):
    SCRAPED = "Scraped"
    FILTERED = "Filtered"
    AI_SCREENED = "AI screened"
    MATCHED = "Matched"
    APPLIED = "Applied"
    BASIC_REJECTED = "Basic rejected"
    AI_REJECTED = "AI rejected"
    REVIEW = "Review required"
    MATCHED_REVIEW = "Matched (review)"
    IMPORTED = "Matched (imported)"
    HISTORICAL = "Matched (historical)"


def has_submission(job_id, applications):
    """Only explicit, linked submissions count, including archived attempts."""
    return any(record.job_id == job_id and record.submitted for record in applications)


def derive_stage(row, matching, applications):
    """Project existing effective decisions and visible assessment provenance."""
    state = row.job.state
    if has_submission(row.job_id, applications):
        return JobStage.APPLIED
    if state.state is ScreeningState.BASIC_REJECTED:
        return JobStage.BASIC_REJECTED
    if state.state is ScreeningState.AI_REJECTED:
        return JobStage.AI_REJECTED

    display = matching.display if matching else None
    if display and display.score is not None:
        if display.status.startswith("Historical"):
            return JobStage.HISTORICAL
        if display.status == "Imported unverified":
            return JobStage.IMPORTED
        if (display.status == "Current native" and state.matching_eligible
                and not row.outdated_ai and not row.needs_basic
                and not row.unsuccessful and not display.latest_unsuccessful):
            return JobStage.MATCHED
        return JobStage.MATCHED_REVIEW

    if (row.unsuccessful or row.outdated_ai
            or (state.effective_attempt is not None and row.needs_basic)
            or (state.effective_attempt is None and state.latest_successful_attempt is not None)
            or state.state in {ScreeningState.FAILED, ScreeningState.SKIPPED}
            or (display and display.attempt is not None)):
        return JobStage.REVIEW
    if state.state is ScreeningState.AI_ACCEPTED:
        return JobStage.AI_SCREENED
    if state.state is ScreeningState.BASIC_PASSED:
        return JobStage.FILTERED
    return JobStage.SCRAPED
