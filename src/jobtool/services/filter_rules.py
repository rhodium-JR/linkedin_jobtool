"""Deterministic basic filtering rules shared by terminal and desktop services."""
from __future__ import annotations

import re
import unicodedata
from collections.abc import Mapping, Sequence


FilterRule = tuple[str, str]


def normalise_filter_text(value: object) -> str:
    """Apply the legacy Unicode, case, punctuation, and whitespace normalization."""
    value = unicodedata.normalize("NFKC", str(value or "")).casefold()
    value = re.sub(r"[\W_]+", " ", value, flags=re.UNICODE)
    return " ".join(value.split())


def matches_filter_phrase(field_text: object, phrase: object) -> bool:
    """Match a normalized whole word or phrase, never a partial word."""
    needle = normalise_filter_text(phrase)
    if not needle:
        return False
    text = normalise_filter_text(field_text)
    pattern = rf"(?<!\w){re.escape(needle)}(?!\w)"
    return re.search(pattern, text, flags=re.UNICODE) is not None


def evaluate_basic_filters(
    job: Mapping[str, object],
    title_filters: Sequence[FilterRule],
    description_filters: Sequence[FilterRule],
    location_filters: Sequence[FilterRule],
    company_filters: Sequence[FilterRule],
) -> str | None:
    """Return the first matching reason in legacy field/rule order, if any."""
    fields = {
        "title": normalise_filter_text(job["title"]),
        "description": normalise_filter_text(job["description"]),
        "location": normalise_filter_text(job["location"]),
        "company": normalise_filter_text(job["company"]),
    }
    ordered_rules = (
        ("title", title_filters),
        ("description", description_filters),
        ("location", location_filters),
        ("company", company_filters),
    )
    for field_name, rules in ordered_rules:
        for phrase, reason in rules:
            if matches_filter_phrase(fields[field_name], phrase):
                return reason
    return None
