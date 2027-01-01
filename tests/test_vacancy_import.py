import json
from dataclasses import replace

import pytest
from jobtool.data import initialize
from jobtool.services.applications import ApplicationError
from jobtool.services.contracts import TaskContext, TaskCancelled
from jobtool.services.job_domain import ObservationOutcome, SQLiteJobDomainService
from jobtool.services.vacancy_import import linkedin_vacancy, public_addresses, retrieve, save_vacancy

URL = 'https://www.linkedin.com/jobs/view/researcher-123456/?trackingId=synthetic'


def test_preview_and_canonical_duplicate(tmp_path):
    db = tmp_path / 'fixture.sqlite3'; initialize(db)
    posting = {'@type': 'JobPosting', 'title': 'Researcher', 'hiringOrganization': {'name':'Synthetic Employer'},
               'jobLocation': {'address': {'addressLocality':'Berlin'}}, 'description':'<p>First line</p><p>Second line</p>'}
    html = '<script type="application/ld+json">' + json.dumps(posting) + '</script>'
    p = retrieve(URL, TaskContext(), fetch=lambda *_: html)
    assert p.linkedin_id == '123456' and p.title == 'Researcher' and p.location == 'Berlin'
    assert p.url == 'https://www.linkedin.com/jobs/view/123456/' and 'Second line' in p.description
    created = save_vacancy(db, p)
    assert created.outcome == ObservationOutcome.NEW
    repeated = save_vacancy(db, p)
    assert repeated.job_id == created.job_id and repeated.outcome == ObservationOutcome.UNCHANGED
    changed = save_vacancy(db, replace(p, description='Revised description'))
    assert changed.job_id == created.job_id and changed.outcome == ObservationOutcome.CHANGED
    assert len(SQLiteJobDomainService(db).get_observations(job_id=created.job_id)) == 3


@pytest.mark.parametrize('bad', ['http://127.0.0.1/jobs/view/123', 'https://linkedin.com@evil.example/jobs/view/123',
    'https://evil.example/jobs/view/123', 'https://linkedin.com/jobs/view/123?currentJobId=234',
    'https://linkedin.com:444/jobs/view/123', 'https://linkedin.com/jobs/search/', 'file:///C:/test'])
def test_invalid_urls_never_fetch(bad):
    with pytest.raises(ApplicationError):
        retrieve(bad, TaskContext(), fetch=lambda *_: pytest.fail('must not fetch'))


def test_dns_validation_and_manual_fallback():
    def fake(*args, **kwargs): return [(0,0,0,'',('8.8.8.8',443)), (0,0,0,'',('127.0.0.1',443))]
    with pytest.raises(OSError): public_addresses('www.linkedin.com', fake)
    def unavailable(*args): raise OSError('redirect')
    p = retrieve(URL, TaskContext(), fetch=unavailable)
    assert p.title == '' and 'manually' in p.notice
    def cancelled(*args): raise TaskCancelled()
    with pytest.raises(TaskCancelled): retrieve(URL, TaskContext(), fetch=cancelled)
