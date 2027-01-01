"""Private application-history workbook; no provider or database mutation."""
from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from datetime import date
import os
from pathlib import Path
import re
import stat
import tempfile

from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.worksheet.table import Table, TableStyleInfo

from .applications import ApplicationService, RecruitmentStatus
from .recruitment_progress import calendar_day


class ExportError(ValueError):
    """An actionable export problem, without leaking private workbook contents."""


@dataclass(frozen=True)
class ExportOptions:
    scope: str = 'submitted'
    language: str = 'en'
    start: date | None = None
    end: date | None = None
    filtered_ids: tuple[int, ...] = ()
    summary: bool = False

    def __post_init__(self):
        if self.scope not in ('submitted', 'range', 'filtered') or self.language not in ('en', 'de'):
            raise ExportError('Choose a valid export scope and language.')
        if self.scope == 'range' and (not self.start or not self.end or self.start > self.end):
            raise ExportError('Choose a valid inclusive submission date range.')
        if any(type(identity) is not int or identity < 1 for identity in self.filtered_ids):
            raise ExportError('The selected applications are invalid; refresh the list.')


HEADINGS = {
    'en': ('Application date', 'Company', 'Job title', 'Location', 'Recruitment status',
           'Recruitment outcome', 'Interview round', 'Interview date', 'Vacancy URL'),
    'de': ('Bewerbungsdatum', 'Unternehmen', 'Stellenbezeichnung', 'Arbeitsort', 'Bewerbungsstatus',
           'Bewerbungsergebnis', 'Gesprächsrunde', 'Gesprächsdatum', 'Link zur Stellenanzeige'),
}
STATUS_DE = {
    'Preparing': 'In Vorbereitung', 'Ready to submit': 'Versandbereit', 'Applied': 'Beworben',
    'Assessment': 'Auswahlverfahren', 'Interview': 'Vorstellungsgespräch', 'Offer': 'Stellenangebot',
    'Rejected': 'Absage erhalten', 'Withdrawn': 'Zurückgezogen', 'No response': 'Keine Rückmeldung',
    'Unknown': 'Unbekannt', 'Recruitment ended': 'Verfahren beendet',
    'Unresolved': 'Offen', 'Not submitted': 'Nicht eingereicht',
    'No response – presumed unsuccessful': 'Keine Rückmeldung – vermutlich erfolglos',
}
TERMINAL = {RecruitmentStatus.OFFER, RecruitmentStatus.REJECTED, RecruitmentStatus.WITHDRAWN, RecruitmentStatus.NO_RESPONSE}
_ILLEGAL_XML = re.compile(r'[\x00-\x08\x0b\x0c\x0e-\x1f\ud800-\udfff\ufffe\uffff]')


def _status(application, recruitment):
    status = application.status.value if application.status else 'Unknown'
    if application.status in TERMINAL and application.submitted:
        outcome = ('No response – presumed unsuccessful' if recruitment.inferred_no_response else status)
        status = 'Recruitment ended'
    else:
        outcome = 'Unresolved' if application.submitted else 'Not submitted'
    return status, outcome


def _translate(value, language):
    return STATUS_DE.get(value, value) if language == 'de' else value


def _text(cell, value):
    """Force literal string cells, including formula-like external text."""
    if value is not None:
        cell.value = _ILLEGAL_XML.sub('\ufffd', str(value))[:32767]
        cell.data_type = 's'  # Never formulas or hyperlinks, even for leading =, +, -, @.


def _format_sheet(sheet, headings, widths):
    sheet.append(headings)
    sheet.freeze_panes = 'A2'
    sheet.sheet_view.showGridLines = False
    for cell in sheet[1]:
        cell.fill = PatternFill('solid', fgColor='25465D')
        cell.font = Font(color='FFFFFF', bold=True)
        cell.alignment = Alignment(vertical='center', wrap_text=True)
    sheet.row_dimensions[1].height = 30
    for index, width in enumerate(widths, 1):
        sheet.column_dimensions[sheet.cell(1, index).column_letter].width = width
    sheet.sheet_properties.pageSetUpPr.fitToPage = True
    sheet.page_setup.orientation = 'landscape'
    sheet.page_setup.fitToWidth = 1
    sheet.page_setup.fitToHeight = 0
    sheet.print_title_rows = '1:1'


def create_workbook(database, options: ExportOptions):
    """Use canonical recruitment projection and actual submission evidence."""
    rows = ApplicationService(database).list_summaries(include_archived=True, metadata_only=True, recruitment_details=True)
    identities = frozenset(options.filtered_ids)
    selected = []
    for row in rows:
        a = row.application
        day = calendar_day(a.applied_at, a.submission_date_precision) if a.submitted else None
        if options.scope == 'filtered':
            if a.id not in identities:
                continue
        elif not a.submitted or (options.scope == 'range' and (day is None or not options.start <= day <= options.end)):
            continue
        selected.append((day, row))
    # Stable distinct applications in reverse date order, with unknown dates last.
    selected.sort(key=lambda pair: (pair[0] or date.min, pair[1].application.id), reverse=True)
    wb = Workbook()
    sheet = wb.active
    sheet.title = 'Bewerbungen' if options.language == 'de' else 'Applications'
    _format_sheet(sheet, HEADINGS[options.language], (18, 30, 42, 26, 25, 38, 17, 18, 48))
    date_format = 'dd.mm.yyyy' if options.language == 'de' else 'dd/mm/yyyy'
    counts = Counter()
    for number, (day, row) in enumerate(selected, 2):
        a, recruitment = row.application, row.recruitment
        v = a.vacancy
        status, outcome = _status(a, recruitment)
        counts[outcome] += 1
        values = (day, v.company, v.title, v.location, _translate(status, options.language),
                  _translate(outcome, options.language), recruitment.interview_round,
                  recruitment.interview_date, v.url)
        for col, value in enumerate(values, 1):
            cell = sheet.cell(number, col)
            if col in (1, 8):
                cell.value = value
                cell.number_format = date_format
            elif col == 7:
                cell.value = value
            else:
                _text(cell, value)
            cell.alignment = Alignment(vertical='top', wrap_text=True)
        sheet.row_dimensions[number].height = 32
    if selected:
        table = Table(displayName='ApplicationHistory', ref=f'A1:I{len(selected)+1}')
        table.tableStyleInfo = TableStyleInfo(name='TableStyleMedium2', showRowStripes=True)
        sheet.add_table(table)
    else:
        sheet.auto_filter.ref = 'A1:I1'
    if options.summary:
        summary = wb.create_sheet('Übersicht' if options.language == 'de' else 'Summary')
        german = options.language == 'de'
        _format_sheet(summary, ('Kennzahl', 'Anzahl') if german else ('Metric', 'Count'), (55, 15))
        summary.append(('Datensätze' if german else 'Records exported', len(selected)))
        summary.append(('Tatsächlich eingereicht' if german else 'Actually submitted', sum(row.application.submitted for _, row in selected)))
        for outcome, count in sorted(counts.items()):
            summary.append((_translate(outcome, options.language), count))
    return wb, len(selected)


def destination_token(path):
    """Capture the exact destination the user saw, without following a link."""
    path = Path(path)
    if path.suffix.casefold() != '.xlsx' or not path.name:
        raise ExportError('Choose an .xlsx filename.')
    try:
        value = path.lstat()
    except FileNotFoundError:
        return None
    except OSError as exc:
        raise ExportError('Cannot access that destination.') from exc
    if not stat.S_ISREG(value.st_mode) or getattr(value, 'st_file_attributes', 0) & 0x400:
        raise ExportError('Choose a regular workbook, not a folder or linked file.')
    return value.st_dev, value.st_ino, value.st_size, value.st_mtime_ns


def export_workbook(database, options, path, expected_destination=None):
    """Publish a complete file only; replacement needs a captured confirmation."""
    path = Path(path)
    if destination_token(path) != expected_destination:
        raise ExportError('The destination has changed. Choose it again and confirm replacement.')
    temporary = None
    wb = None
    try:
        wb, count = create_workbook(database, options)
        with tempfile.NamedTemporaryFile(dir=path.parent, prefix='.application-export-', suffix='.xlsx', delete=False) as handle:
            temporary = Path(handle.name)
        wb.save(temporary)
        if destination_token(path) != expected_destination:
            raise ExportError('The destination has changed. The original workbook was retained.')
        if expected_destination is None:
            # Atomic no-overwrite publication. Windows rename fails if a target exists.
            if os.name == 'nt':
                temporary.rename(path)
            else:
                os.link(temporary, path)
                temporary.unlink()
        else:
            os.replace(temporary, path)
        return count
    except OSError as exc:
        raise ExportError('Could not save the workbook. Close it in Excel, check folder permissions, or choose another filename.') from exc
    finally:
        if wb is not None:
            wb.close()
        if temporary is not None:
            try:temporary.unlink(missing_ok=True)
            except OSError:pass  # Do not mask the original destination error.
