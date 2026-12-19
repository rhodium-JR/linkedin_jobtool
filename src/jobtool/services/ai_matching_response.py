"""Strict provider schema and domain validation for matching assessments."""
from dataclasses import fields

from .ai_response import AIResponseError, parse_object
from .matching import MatchingResult, MatchLevel


MATCHING_RESPONSE_CONTRACT_VERSION = 2
MATCHING_RESPONSE_FIELDS = tuple(field.name for field in fields(MatchingResult))


def response_schema() -> dict:
    properties = {
        "match_score": {"type": "integer", "minimum": 0, "maximum": 100},
        "match_level": {"type": "string", "enum": [level.value for level in MatchLevel]},
        "strengths": {"type": "string"},
        "skill_gaps": {"type": "string"},
        "match_reason": {"type": "string"},
    }
    return {"type": "object", "properties": properties, "required": list(MATCHING_RESPONSE_FIELDS),
            "additionalProperties": False}


def response_format() -> dict:
    """Create the exact strict Responses API format used for provenance."""
    return {"type": "json_schema", "name": "job_matching", "strict": True, "schema": response_schema()}


def parse_matching_response(text: str) -> MatchingResult:
    data = parse_object(text, MATCHING_RESPONSE_FIELDS)
    try:
        result = MatchingResult(**{**data, "match_level": MatchLevel(data["match_level"])})
        # Reject unpaired Unicode surrogates that JSON decoding alone permits.
        for value in (result.strengths, result.skill_gaps, result.match_reason):
            value.encode("utf-8")
        return result
    except (TypeError, ValueError, OverflowError):
        raise AIResponseError("Structured matching response contains invalid field values") from None
