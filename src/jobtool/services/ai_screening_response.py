"""The strict AI screening response contract shared by request and validation."""
from __future__ import annotations

import json

from .screening import (
    AIDecision, AIScreeningResult, BinReason, JobType, PhDRequirement, Seniority, WorkingLanguage,
)


RESPONSE_CONTRACT_VERSION = 1


class AIResponseError(ValueError):
    """An invalid structured response. Messages never include returned content."""


def response_schema() -> dict:
    def enum_values(enum_type):
        return [item.value for item in enum_type]

    properties = {
        "summary": {"type": "string"},
        "job_type": {"type": "string", "enum": enum_values(JobType)},
        "phd_requirement": {"type": "string", "enum": enum_values(PhDRequirement)},
        "subject_area": {"type": "string"},
        "seniority": {"type": "string", "enum": enum_values(Seniority)},
        "experience_years": {"type": ["number", "null"]},
        "working_language": {"type": "string", "enum": enum_values(WorkingLanguage)},
        "decision": {"type": "string", "enum": enum_values(AIDecision)},
        "bin_reason": {"type": ["string", "null"], "enum": enum_values(BinReason) + [None]},
        "reason": {"type": "string"},
    }
    return {"type": "object", "properties": properties, "required": list(properties), "additionalProperties": False}


def _unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise AIResponseError("Duplicate response field")
        result[key] = value
    return result


def _invalid_constant(_value):
    raise AIResponseError("Non-finite response number")


def parse_screening_response(text: str) -> AIScreeningResult:
    if not isinstance(text, str) or not text.strip():
        raise AIResponseError("Missing structured response text")
    try:
        payload = json.loads(text, object_pairs_hook=_unique_object, parse_constant=_invalid_constant)
    except (ValueError, RecursionError):
        raise AIResponseError("Malformed structured JSON response") from None
    if not isinstance(payload, dict) or set(payload) != set(response_schema()["required"]):
        raise AIResponseError("Structured response has missing or unexpected fields")
    try:
        decision = AIDecision(payload["decision"])
        bin_reason = BinReason(payload["bin_reason"]) if payload["bin_reason"] is not None else None
        if (decision is AIDecision.KEEP) != (bin_reason is None):
            raise AIResponseError("Decision and rejection category are inconsistent")
        return AIScreeningResult(
            decision=decision, summary=payload["summary"], job_type=JobType(payload["job_type"]),
            phd_requirement=PhDRequirement(payload["phd_requirement"]), subject_area=payload["subject_area"],
            seniority=Seniority(payload["seniority"]), experience_years=payload["experience_years"],
            working_language=WorkingLanguage(payload["working_language"]), bin_reason=bin_reason,
            reason=payload["reason"],
        )
    except AIResponseError:
        raise
    except (TypeError, ValueError, OverflowError):
        raise AIResponseError("Structured response contains invalid field values") from None
