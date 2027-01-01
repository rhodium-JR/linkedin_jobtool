"""One public LinkedIn vacancy, with explicit preview and canonical observation.

No browser session, authentication, cookies, AI, or arbitrary network destinations.
"""
from dataclasses import dataclass
from html.parser import HTMLParser
import http.client
import ipaddress
import json
import re
import socket
import ssl
import time
from urllib.parse import urlsplit, parse_qs

from .applications import ApplicationError
from .job_domain import SQLiteJobDomainService, ScrapeRunStatus, ObservationOutcome
from .scraping import ExtractedJob, SearchDefinition, ScrapingSummary

HOST='www.linkedin.com'
MAX_BYTES=1_000_000


@dataclass(frozen=True)
class VacancyPreview:
    url: str
    linkedin_id: str
    title: str = ''
    company: str = ''
    location: str = ''
    description: str = ''
    notice: str = ''


def linkedin_vacancy(value):
    """Only a single unambiguous LinkedIn job is supported by schema 5."""
    if not isinstance(value,str) or len(value)>4096 or any(ord(c)<32 or c=='\\' for c in value):
        raise ApplicationError('Invalid vacancy URL')
    try:
        parsed=urlsplit(value.strip())
        if (parsed.scheme not in {'http','https'} or parsed.hostname not in {'linkedin.com',HOST}
                or parsed.username is not None or parsed.password is not None
                or parsed.port not in {None,80 if parsed.scheme=='http' else 443}):
            raise ValueError
        path=re.fullmatch(r'/jobs/view/(?:[A-Za-z0-9_%.-]+-)?([0-9]{1,20})/?',parsed.path)
        ids=parse_qs(parsed.query).get('currentJobId',[])
        if path:ids.append(path.group(1))
        if not path and not parsed.path.startswith('/jobs/search'):raise ValueError
        if len(set(ids))!=1 or not re.fullmatch(r'[0-9]{1,20}',ids[0]):raise ValueError
        return VacancyPreview(f'https://{HOST}/jobs/view/{ids[0]}/',ids[0])
    except (ValueError,TypeError,IndexError):
        raise ApplicationError('Enter an individual LinkedIn vacancy URL. Other job sites are not supported by the current vacancy identity model.') from None


def public_addresses(host, resolver=socket.getaddrinfo):
    """Validate every DNS result; connect to a pinned numeric address only."""
    answers=resolver(host,443,type=socket.SOCK_STREAM)
    addresses=tuple(dict.fromkeys(row[4][0] for row in answers))
    if not addresses:raise OSError('Host unavailable')
    for value in addresses:
        ip=ipaddress.ip_address(value)
        if not ip.is_global or ip.is_multicast or ip.is_reserved or ip.is_loopback or ip.is_link_local:
            raise OSError('Unsafe vacancy destination')
    return addresses


class _PinnedHTTPS(http.client.HTTPSConnection):
    def __init__(self,address):
        super().__init__(HOST,timeout=5,context=ssl.create_default_context());self.address=address

    def connect(self):
        raw=socket.create_connection((self.address,443),timeout=self.timeout)
        try:self.sock=self._context.wrap_socket(raw,server_hostname=HOST)
        except BaseException:raw.close();raise


def fetch_public(preview,context):
    """Bounded unauthenticated GET; redirects/auth challenges require manual input."""
    context.raise_if_cancelled()
    addresses=public_addresses(HOST)
    deadline=time.monotonic()+15
    connection=_PinnedHTTPS(addresses[0])
    try:
        connection.request('GET',urlsplit(preview.url).path,headers={'Accept':'text/html','Accept-Encoding':'identity','User-Agent':'LinkedIn Job Tool (individual vacancy preview)'})
        response=connection.getresponse()
        if response.status!=200:raise OSError('Public vacancy page unavailable or redirected')
        if 'text/html' not in response.getheader('Content-Type','').lower() or response.getheader('Content-Encoding','identity').lower()!='identity':
            raise OSError('Unsupported vacancy page response')
        length=response.getheader('Content-Length')
        if length and (not length.isdigit() or int(length)>MAX_BYTES):raise OSError('Vacancy page too large')
        data=bytearray()
        while True:
            context.raise_if_cancelled()
            if time.monotonic()>deadline:raise TimeoutError('Vacancy preview timed out')
            chunk=response.read1(min(65536,MAX_BYTES+1-len(data)))
            if not chunk:break
            data.extend(chunk)
            if len(data)>MAX_BYTES:raise OSError('Vacancy page too large')
        return data.decode('utf-8','replace')
    finally:connection.close()


class _PostingParser(HTMLParser):
    def __init__(self):super().__init__(convert_charrefs=True);self.collect=False;self.parts=[];self.postings=[]
    def handle_starttag(self,tag,attrs):
        if tag=='script':
            self.collect=dict(attrs).get('type','').lower()=='application/ld+json';self.parts=[]
    def handle_data(self,data):
        if self.collect:self.parts.append(data)
    def handle_endtag(self,tag):
        if tag=='script' and self.collect:
            self.collect=False
            try:self._visit(json.loads(''.join(self.parts)),0)
            except (ValueError,RecursionError):pass
    def _visit(self,value,depth):
        if depth>16:return
        if isinstance(value,list):
            for row in value[:256]:self._visit(row,depth+1)
        elif isinstance(value,dict):
            kind=value.get('@type')
            if kind=='JobPosting' or isinstance(kind,list) and 'JobPosting' in kind:self.postings.append(value)
            if '@graph' in value:self._visit(value['@graph'],depth+1)


class _PlainText(HTMLParser):
    def __init__(self):super().__init__(convert_charrefs=True);self.parts=[];self.hidden=0
    def handle_starttag(self,tag,attrs):
        if tag in {'script','style'}:self.hidden+=1
        elif tag in {'p','br','li','div'}:self.parts.append('\n')
    def handle_endtag(self,tag):
        if tag in {'script','style'}:self.hidden=max(0,self.hidden-1)
        elif tag in {'p','li','div'}:self.parts.append('\n')
    def handle_data(self,data):
        if not self.hidden:self.parts.append(data)


def extract(preview,html):
    from dataclasses import replace
    parser=_PostingParser();parser.feed(html)
    if len(parser.postings)!=1:return replace(preview,notice='No single structured vacancy was found. Paste or enter the details manually.')
    job=parser.postings[0];org=job.get('hiringOrganization');location=job.get('jobLocation')
    def string(value):return value.strip() if isinstance(value,str) else ''
    if isinstance(location,list):location=location[0] if len(location)==1 else None
    address=location.get('address') if isinstance(location,dict) else None
    where=', '.join(filter(None,(string(address.get(k)) for k in ('addressLocality','addressRegion','addressCountry')))) if isinstance(address,dict) else ''
    plain=_PlainText();plain.feed(string(job.get('description')))
    return replace(preview,title=string(job.get('title'))[:1000],company=string(org.get('name'))[:1000] if isinstance(org,dict) else '',
                   location=where[:1000],description=''.join(plain.parts).strip()[:100000],notice='Review extracted details before importing.')


def retrieve(value,context,fetch=None):
    from dataclasses import replace
    preview=linkedin_vacancy(value)
    try:return extract(preview,(fetch or fetch_public)(preview,context))
    except (OSError,ValueError,http.client.HTTPException,ssl.SSLError):
        return replace(preview,notice='Public retrieval unavailable. Paste or enter the vacancy details manually; no login or access restriction was bypassed.')


def save_vacancy(database,preview):
    canonical=linkedin_vacancy(preview.url)
    if canonical.linkedin_id!=preview.linkedin_id:raise ApplicationError('Vacancy identity changed; preview again')
    if not all(isinstance(v,str) and v.strip() and len(v)<=100000 for v in (preview.title,preview.company,preview.description)):
        raise ApplicationError('Title, company and description are required')
    domain=SQLiteJobDomainService(database)
    search=SearchDefinition('Individual vacancy import','Unknown',canonical.url,1)
    run=domain.start_scrape_run((search,))
    try:
        observation=domain.record_observation(run,ExtractedJob(canonical.linkedin_id,canonical.url,preview.title,preview.company,
            preview.location or None,None,None,(),preview.description,'Individual vacancy import','Unknown',canonical.url))
        if not observation.persisted:raise ApplicationError('Conflicting vacancy identity; nothing imported')
    except Exception:
        domain.finish_scrape_run(run,ScrapeRunStatus.FAILED,ScrapingSummary(searches_selected=1,searches_started=1,searches_failed=1),error_type='VacancyImportError',error_message='Individual vacancy import failed')
        raise
    outcome=observation.outcome
    domain.finish_scrape_run(run,ScrapeRunStatus.SUCCEEDED,ScrapingSummary(searches_selected=1,searches_started=1,searches_completed=1,jobs_discovered=1,
        new_jobs=int(outcome is ObservationOutcome.NEW),updated_jobs=int(outcome is ObservationOutcome.CHANGED),unchanged_jobs=int(outcome is ObservationOutcome.UNCHANGED)))
    return observation
