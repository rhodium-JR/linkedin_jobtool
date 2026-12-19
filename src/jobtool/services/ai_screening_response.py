"""The strict AI screening response contract shared by request and validation."""
from __future__ import annotations

from .ai_response import AIResponseError, parse_object

from .screening import (
    AIDecision, AIScreeningResult, BinReason, JobType, PhDRequirement, Seniority, WorkingLanguage,
)


RESPONSE_CONTRACT_VERSION = 1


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


def parse_screening_response(text: str) -> AIScreeningResult:
    payload = parse_object(text, response_schema()["required"])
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
