"""Read the actual XLSX output; synthetic application data only."""
from datetime import date, datetime
from pathlib import Path
from zipfile import ZipFile

import pytest
from openpyxl import load_workbook
from jobtool.data import initialize, connect
from jobtool.services.applications import ApplicationService, EventType
from jobtool.services.application_export import ExportOptions, ExportError, destination_token, export_workbook


@pytest.fixture
def records(tmp_path):
    db=tmp_path/'canonical.sqlite3'; initialize(db); apps=ApplicationService(db)
    submitted=apps.create_manual(company='=1+1',title='@Research',location='+Berlin',url='https://example.invalid/job',notes='SECRET-NOTE',description='SECRET-EVIDENCE')
    apps.record_submission(submitted.id,'2026-09-10')
    apps.record_recruitment_event(submitted.id,EventType.INTERVIEW_COMPLETED,occurred_at='2026-09-20',interview_round=2)
    apps.record_recruitment_event(submitted.id,EventType.REJECTION,occurred_at='2026-09-21')
    other=apps.create_manual(company='=1+1',title='@Research',location='-London')
    apps.record_submission(other.id,'2026-10-10')
    review=apps.recruitment_progress(other.id,today=date(2027,1,1)).inactive
    assert apps.apply_inactivity((review,),today=date(2027,1,1))==((other.id,),())
    prepared=apps.create_manual(company='Not submitted',title='Preparation only')
    unknown=apps.create_manual(company='Historical',title='Date unknown')
    apps.record_submission(unknown.id,None,historical_unknown=True)
    return db, submitted, other, prepared, unknown


def test_real_workbook_dates_filters_privacy_and_literal_text(records,tmp_path):
    db,submitted,other,prepared,unknown=records; out=tmp_path/'report.xlsx'
    with connect(db) as con: before=con.execute('SELECT count(*) FROM application_events').fetchone()[0]
    assert export_workbook(db,ExportOptions(summary=True),out)==3
    wb=load_workbook(out); ws=wb['Applications']
    assert ws.freeze_panes=='A2' and ws.tables['ApplicationHistory'].ref=='A1:I4'
    assert ws['A3'].value==datetime(2026,9,10) and ws['H3'].value==datetime(2026,9,20)
    assert ws['G3'].value==2 and ws['F3'].value=='Rejected'
    assert ws['F2'].value=='No response – presumed unsuccessful'
    assert ws['A4'].value is None and ws['D4'].value is None
    assert ws['B3'].value=='=1+1' and ws['B3'].data_type=='s'
    assert all(ws[cell].data_type=='s' for cell in ('B2','B3','C2','C3','D2','D3'))
    assert ws['I3'].hyperlink is None and ws['I3'].value=='https://example.invalid/job'
    assert wb['Summary']['B3'].value==3
    assert all(sheet.sheet_state=='visible' for sheet in wb)
    wb.close()
    with ZipFile(out) as archive:
        data=b''.join(archive.read(name) for name in archive.namelist() if name.endswith('.xml'))
        assert b'SECRET-NOTE' not in data and b'SECRET-EVIDENCE' not in data and b'<f>' not in data
    with connect(db) as con: assert con.execute('SELECT count(*) FROM application_events').fetchone()[0]==before


def test_date_range_german_and_current_filtered(records,tmp_path):
    db,submitted,other,prepared,unknown=records; out=tmp_path/'range.xlsx'
    assert export_workbook(db,ExportOptions('range','de',date(2026,9,10),date(2026,9,10)),out)==1
    wb=load_workbook(out); ws=wb['Bewerbungen']
    assert ws['A1'].value=='Bewerbungsdatum' and ws['F2'].value=='Absage erhalten'
    assert ws['A2'].number_format=='dd.mm.yyyy' and ws['A2'].value==datetime(2026,9,10)
    wb.close()
    filtered=tmp_path/'filtered.xlsx'
    assert export_workbook(db,ExportOptions('filtered',filtered_ids=(prepared.id,other.id),summary=True),filtered)==2
    wb=load_workbook(filtered); ws=wb.active
    assert ws['F3'].value=='Not submitted' and ws['A3'].value is None
    assert wb['Summary']['B3'].value==1; wb.close()
    empty=tmp_path/'empty.xlsx'; assert export_workbook(db,ExportOptions('filtered'),empty)==0
    wb=load_workbook(empty); assert wb.active.max_row==1 and wb.active.auto_filter.ref=='A1:I1';wb.close()


def test_destination_safety_and_locked_file(records,tmp_path,monkeypatch):
    db,*_=records; target=tmp_path/'existing.xlsx';target.write_bytes(b'original')
    options=ExportOptions()
    with pytest.raises(ExportError,match='changed'):export_workbook(db,options,target)
    token=destination_token(target); target.write_bytes(b'changed original')
    with pytest.raises(ExportError,match='changed'):export_workbook(db,options,target,token)
    token=destination_token(target)
    def locked(*_):raise PermissionError('synthetic file lock')
    monkeypatch.setattr('jobtool.services.application_export.os.replace',locked)
    with pytest.raises(ExportError,match='Close it in Excel'):export_workbook(db,options,target,token)
    assert target.read_bytes()==b'changed original' and not list(tmp_path.glob('.application-export-*'))
    with pytest.raises(ExportError,match='xlsx'):export_workbook(db,options,tmp_path/'wrong.csv')
