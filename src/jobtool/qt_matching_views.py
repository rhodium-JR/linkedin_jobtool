"""Shared matching table cells and plain-text assessment presentation."""
from __future__ import annotations

from html import escape

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor
from PySide6.QtWidgets import QTableWidgetItem

from .qt_screening import usage_text
from .services.ai_usage import AIUsageTotals
from .services.matching import (ImportedMatchingResult, MatchingFailure, MatchingResult, MatchingSkip, compare_provenance)
from .services.matching_workspace import applicability_label, attempt_status


def show(value):
    return "Unknown" if value is None or value == "" else str(getattr(value, "value", value))


def plain_tooltip(value):
    # Qt tooltips can interpret rich text. Escape every stored value before display.
    return f"<qt>{escape(str(value))}</qt>"


class ScoreItem(QTableWidgetItem):
    def __init__(self, display, job_id):
        super().__init__(display.score_text if display else "—")
        # Valid integer scores sort numerically; missing/invalid scores appear
        # after scored vacancies in the default descending order.
        self.sort_key = (display.score if display and display.score is not None else -1, -job_id)
        self.setData(Qt.ItemDataRole.UserRole, job_id)
        self.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        self.setToolTip("AI suitability assessment" if self.sort_key[0] >= 0 else "No validated numeric score")

    def __lt__(self, other):
        if isinstance(other, ScoreItem):
            return self.sort_key < other.sort_key
        return super().__lt__(other)


def matching_cell(value, job_id, *, status=None):
    item = QTableWidgetItem(str(value))
    item.setData(Qt.ItemDataRole.UserRole, job_id)
    item.setToolTip(plain_tooltip(value))
    colour = {"Current native": "#91d5b5", "Outdated native": "#e2c28a", "Imported unverified": "#9ecee8",
              "Historical native": "#b3a5db", "Historical imported": "#b3a5db", "Failed": "#e4a6a6",
              "Superseded": "#e2c28a", "Native freshness unknown": "#e2c28a"}.get(status)
    if colour:
        item.setForeground(QColor(colour))
    return item


def assessment_text(attempt, state, current_provenance=None, *, include_provenance=False, include_header=True):
    if attempt is None:
        return "No matching assessment recorded."
    lines = [f"{attempt_status(attempt)} · {applicability_label(state, attempt)}",
             f"Assessment date: {show(attempt.run_at)}"] if include_header else []
    result = attempt.result
    if isinstance(result, (MatchingResult, ImportedMatchingResult)):
        if include_header:
            lines += [f"Match score: {show(result.match_score)} · Level: {show(result.match_level)}",
                      "AI suitability assessment; interview or offer probability is unknown."]
        lines += [f"Strengths\n{show(result.strengths)}", f"\nSkill gaps\n{show(result.skill_gaps)}",
                  f"\nMatching rationale\n{show(result.match_reason)}"]
        if isinstance(result, ImportedMatchingResult):
            lines += [f"\nOriginal status: {show(result.legacy_status)}", "Original imported values; provenance is unverified."]
            if result.score_level_consistent is False:
                lines.append("Imported score and level differ from native boundaries; original values retained.")
    elif isinstance(result, MatchingFailure):
        lines.append(f"Failure: {result.error_type} — {result.error_message}")
    elif isinstance(result, MatchingSkip):
        lines.append(f"Skipped: {result.reason}")
    if attempt.superseded_reason:
        lines.append(f"Superseded: {attempt.superseded_reason}")
    if include_provenance:
        lines += ["\nProvenance", provenance_text(attempt, current_provenance)]
    return "\n".join(lines)


def provenance_text(attempt, current_provenance=None):
    if attempt is None:
        return "No assessment selected."
    lines = [f"Provider: {show(attempt.provider)} · Model: {show(attempt.model)}",
             f"Assessment ID: {attempt.attempt_id} · Vacancy version: {show(attempt.input_version_id)}"]
    if attempt.source_observation_version_id is not None:
        lines.append(f"Imported source observation version: {attempt.source_observation_version_id} (original assessment input unverified)")
    if attempt.provenance is None:
        lines.append("Evidence, instruction and configuration provenance unavailable.")
    else:
        p = attempt.provenance
        f = compare_provenance(p, current_provenance)
        sources = [item.source_id.replace("_", " ") for item in p.evidence.sources if item.included]
        lines += [f"Response contract: {p.configuration.response_contract_version}",
                  f"Evidence sources: {', '.join(sources)}", f"Evidence ({f.evidence.value}): {p.evidence.fingerprint}",
                  f"Instructions ({f.instructions.value}): {p.instructions.prompt_fingerprint}",
                  f"Configuration ({f.configuration.value}): {p.configuration.fingerprint}",
                  f"Applicant guidance: {show(p.instructions.guidance_fingerprint)}"]
    if attempt.guard:
        lines.append(f"Screening attempt: {attempt.guard.screening_attempt_id} · Basic attempt: {attempt.guard.deterministic_attempt_id}")
        lines.append(f"Rule fingerprint: {attempt.guard.rule_fingerprint}")
    if attempt.request_usage is None:
        lines.append("Reported token usage unavailable for this assessment.")
    else:
        totals = AIUsageTotals()
        for request in attempt.request_usage:
            totals = totals.add(request)
        lines.append(f"Potentially sent requests: {totals.request_attempts} · Responses received: {totals.responses_received} · Validated: {totals.successful_responses}")
        lines.append(usage_text(totals, include_request_counts=False))
    return "\n".join(lines)
