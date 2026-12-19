"""Strict structured JSON decoding shared by AI workflows."""
from __future__ import annotations

import json


class AIResponseError(ValueError):
    """An invalid structured response. Messages never include returned content."""


def _unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise AIResponseError("Duplicate response field")
        result[key] = value
    return result


def _invalid_constant(_value):
    raise AIResponseError("Non-finite response number")


def parse_object(text: str, required: tuple[str, ...] | list[str]) -> dict:
    if not isinstance(text, str) or not text.strip():
        raise AIResponseError("Missing structured response text")
    try:
        payload = json.loads(text, object_pairs_hook=_unique_object, parse_constant=_invalid_constant)
    except (ValueError, RecursionError):
        raise AIResponseError("Malformed structured JSON response") from None
    if not isinstance(payload, dict) or set(payload) != set(required):
        raise AIResponseError("Structured response has missing or unexpected fields")
    return payload
