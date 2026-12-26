"""Compact shared scope controls used by Filtering and Matching."""
from PySide6.QtCore import QDate
from PySide6.QtWidgets import QComboBox, QDateEdit, QMessageBox

from .services.processing_scope import ProcessingScope, ScopeKind


def scope_controls():
    combo = QComboBox()
    for label, kind in (("All unprocessed jobs", ScopeKind.ALL),
                        ("Selected jobs only (0)", ScopeKind.SELECTED),
                        ("Last scraping run", ScopeKind.LAST_RUN),
                        ("Scraped since", ScopeKind.SINCE)):
        combo.addItem(label, kind.value)
    combo.setToolTip("Last scraping run uses recorded observations, including partial runs. Scraped since uses local first-discovery dates. Selection is explicit; empty means no jobs.")
    picker = QDateEdit(QDate.currentDate())
    picker.setCalendarPopup(True)
    picker.setDisplayFormat("dd MMM yyyy")
    picker.setToolTip("Include jobs first discovered on or after this local calendar date; unknown dates are excluded.")
    picker.hide()
    combo.currentIndexChanged.connect(lambda: picker.setVisible(combo.currentData() == ScopeKind.SINCE.value))
    return combo, picker


def scope_choice(combo, picker, ids):
    return ProcessingScope(ScopeKind(combo.currentData()), tuple(ids), picker.date().toPython())


def confirm_reassessment(parent, scope, assessment_type, ceiling):
    return QMessageBox.question(
        parent, "Confirm re-evaluation",
        f"Previously successful assessments may be superseded.\nScope: {scope}\n"
        f"Assessment type: {assessment_type}\nPotential additional AI requests: up to {ceiling}.\n"
        "Existing historical results will remain preserved. Continue deliberately?",
        QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        QMessageBox.StandardButton.No) == QMessageBox.StandardButton.Yes
