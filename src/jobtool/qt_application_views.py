"""Common compact, plain-text Qt presentation helpers for Applications."""
from __future__ import annotations

from datetime import datetime
import json

from PySide6.QtCore import Qt
from PySide6.QtGui import QFontDatabase, QColor
from PySide6.QtWidgets import (QAbstractItemView, QCheckBox, QComboBox, QDialog,
    QDialogButtonBox, QFormLayout, QHBoxLayout, QLabel, QLineEdit, QPlainTextEdit,
    QPushButton, QScrollArea, QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget)

from .qt_matching_views import plain_tooltip

ID = Qt.ItemDataRole.UserRole
STAGES = dict(P01="Analyse vacancy", P02="Analyse candidate evidence", P03="Develop strategy",
              P04="Tailor CV", P05="Analyse writing style", P06="Analyse feedback",
              P07="Draft cover letter", P08="Review documents", P09="Revise letter",
              P10="Finalise annotated letter")
COLOURS = dict(ready="#91d5b5", verified="#91d5b5", missing="#e4a6a6", invalid="#e4a6a6",
               warning="#e2c28a", present_unverified="#e2c28a", modified="#e4a6a6",
               pending="#e2c28a", failed="#e4a6a6", optional_absent="#9ca9bb")


def label(text=""):
    w = QLabel(text)
    w.setTextFormat(Qt.TextFormat.PlainText)
    w.setWordWrap(True)
    return w


def plain(text="", *, editable=False, mono=False):
    w = QPlainTextEdit()
    w.setReadOnly(not editable)
    w.setPlainText(text)
    if mono:
        w.setFont(QFontDatabase.systemFont(QFontDatabase.SystemFont.FixedFont))
    w.setMinimumHeight(38)
    return w


def combo(values):
    w = QComboBox()
    w.addItems(values)
    w.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
    w.setMinimumContentsLength(8)
    return w


def button(text, callback, layout=None):
    w = QPushButton(text)
    w.clicked.connect(callback)
    if layout is not None:
        layout.addWidget(w)
    return w


class SortItem(QTableWidgetItem):
    def __init__(self, value, identity, sort=None):
        super().__init__(str(value if value is not None else "Unknown"))
        self.setData(ID, identity)
        self.setToolTip(plain_tooltip(self.text()))
        self.sort_key = sort if sort is not None else self.text().casefold()

    def __lt__(self, other):
        if isinstance(other, SortItem):
            return self.sort_key < other.sort_key
        return super().__lt__(other)


def table(headers):
    w = QTableWidget(0, len(headers))
    w.setHorizontalHeaderLabels(headers)
    w.setAlternatingRowColors(True)
    w.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
    w.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
    w.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
    w.setSortingEnabled(True)
    w.horizontalHeader().setStretchLastSection(True)
    w.horizontalHeader().setFixedHeight(28)
    w.verticalHeader().setDefaultSectionSize(24)
    w.verticalHeader().hide()
    w.setMinimumHeight(60)
    return w


def selected(w):
    cell = w.item(w.currentRow(), 0)
    return cell.data(ID) if cell and w.selectionModel().hasSelection() else None


def fill(w, rows, *, identity=None):
    """Populate typed cells and restore selected identity, sorting and scroll."""
    if identity is None:
        identity = selected(w)
    scroll = w.verticalScrollBar().value()
    header = w.horizontalHeader()
    col, order = header.sortIndicatorSection(), header.sortIndicatorOrder()
    blocked = w.blockSignals(True)
    w.setSortingEnabled(False)
    w.clearContents()
    w.setRowCount(len(rows))
    for i, (key, values) in enumerate(rows):
        for j, value in enumerate(values):
            display, sort = value if isinstance(value, tuple) else (value, None)
            cell = SortItem(display, key, sort)
            if str(display).casefold() in COLOURS:
                cell.setForeground(QColor(COLOURS[str(display).casefold()]))
            w.setItem(i, j, cell)
    w.setSortingEnabled(True)
    if col >= 0:
        w.sortItems(col, order)
    w.clearSelection()
    for i in range(w.rowCount()):
        if w.item(i, 0).data(ID) == identity:
            w.selectRow(i)
            break
    w.verticalScrollBar().setValue(scroll)
    w.blockSignals(blocked)


def human(value):
    return str(getattr(value, "value", value) or "Unknown").replace("_", " ").capitalize()


def date_cell(value):
    if not value:
        return ("Unknown", (0, 0.0))
    try:
        dt = datetime.fromisoformat(value)
        # Date only displayed with its true precision; timestamps keep offsets.
        stamp = dt.timestamp() if dt.tzinfo else (dt - datetime(1970, 1, 1)).total_seconds()
        return (value[:10] if len(value) == 10 else value[:16].replace("T", " "), (1, stamp))
    except (ValueError, TypeError, OverflowError):
        return ("Unknown", (0, 0.0))


def meta(encoded):
    try:
        value = json.loads(encoded or "{}")
        return value.get("data", value) if isinstance(value, dict) else {}
    except (TypeError, ValueError):
        return {}


def text_dialog(parent, title, text, *, mono=False):
    dialog = QDialog(parent)
    dialog.setWindowTitle(title)
    dialog.resize(650, 435)
    layout = QVBoxLayout(dialog)
    view = plain(text, mono=mono)
    layout.addWidget(view, 1)
    row = QHBoxLayout()
    find = QLineEdit(); find.setPlaceholderText("Find text")
    row.addWidget(find, 1)
    button("Find next", lambda: view.find(find.text()) if find.text() else None, row)
    layout.addLayout(row)
    buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
    buttons.rejected.connect(dialog.reject)
    layout.addWidget(buttons)
    dialog.exec()


def confirm(parent, title, text, accept="Confirm", *, checkbox=None):
    """Never make the affirmative action the initial default."""
    dialog = QDialog(parent)
    dialog.setWindowTitle(title)
    dialog.resize(620, 420)
    layout = QVBoxLayout(dialog)
    layout.addWidget(plain(text), 1)
    if checkbox:
        check = QCheckBox(checkbox)
        layout.addWidget(check)
    else:
        check = None
    box = QDialogButtonBox()
    yes = box.addButton(accept, QDialogButtonBox.ButtonRole.AcceptRole)
    no = box.addButton("Decline", QDialogButtonBox.ButtonRole.RejectRole)
    yes.setAutoDefault(False); yes.setDefault(False)
    no.setDefault(True); no.setAutoDefault(True)
    no.setFocus()
    box.accepted.connect(dialog.accept); box.rejected.connect(dialog.reject)
    layout.addWidget(box)
    # Focus choice is explicit; Enter initially declines.
    no.setFocus()
    approved = dialog.exec() == QDialog.DialogCode.Accepted
    return (approved, bool(check and check.isChecked())) if checkbox else approved


def form_dialog(parent, title, fields, *, hint=None, accept="Save"):
    dlg = QDialog(parent); dlg.setWindowTitle(title)
    layout = QVBoxLayout(dlg)
    if hint:
        layout.addWidget(label(hint))
    body = QWidget()
    form = QFormLayout(body); form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.AllNonFixedFieldsGrow)
    form.setRowWrapPolicy(QFormLayout.RowWrapPolicy.WrapLongRows)
    for name, widget in fields:
        form.addRow(name, widget)
    scroll = QScrollArea()
    scroll.setWidgetResizable(True); scroll.setWidget(body)
    layout.addWidget(scroll,1)
    box = QDialogButtonBox()
    ok = box.addButton(accept, QDialogButtonBox.ButtonRole.AcceptRole)
    cancel = box.addButton("Cancel", QDialogButtonBox.ButtonRole.RejectRole)
    ok.setAutoDefault(False); cancel.setDefault(True)
    box.accepted.connect(dlg.accept); box.rejected.connect(dlg.reject)
    layout.addWidget(box)
    dlg.resize(550, min(520, max(220, body.sizeHint().height()+120)))
    # Callers read the supplied field widgets immediately after this dialogue
    # returns. Reparent them before Qt destroys the temporary form and scroll
    # area; otherwise their Python wrappers can reference deleted C++ objects.
    # Closing or declining is unchanged, and the caller retains ownership.
    try:
        return dlg.exec() == QDialog.DialogCode.Accepted
    finally:
        for _, widget in fields:
            widget.setParent(None)


def match_label(record, *, submission=False):
    value = meta(record.submission_match_json if submission else record.preparation_match_json)
    score = value.get("score")
    if score is None:
        return "No assessment", None
    freshness = value.get("freshness") or {}
    if value.get("applicability") in {"historical", "superseded"}:
        state = "Historical"
    elif value.get("origin") == "legacy_import":
        state = "Imported"
    elif "outdated" in freshness.values():
        state = "Outdated at selection"
    elif freshness and all(v == "current" for v in freshness.values()):
        state = "Current at selection"
    else:
        state = "Freshness unverified"
    return f"{score} · {value.get('level') or 'Unknown'} · {state}", score


def doc_label(doc):
    return f"{human(doc.document_type)} v{doc.version} · {(doc.file_format or 'unknown').upper()}"


def lineage_label(doc, docs):
    source = next((d.document for d in docs if d.document.id == doc.source_document_id), None)
    return doc_label(source) if source else ("Recorded source " + str(doc.source_document_id) if doc.source_document_id else "—")
