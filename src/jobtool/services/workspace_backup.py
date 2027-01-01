"""Portable, bounded workspace archives; no Qt, provider calls or live DB writes.

The desktop task gate must own capture. Close other application processes and
external editors while backing up. Hashes detect corruption, not authenticity.
"""
from __future__ import annotations

from ..runtime_paths import VERSION as APP_VERSION
from contextlib import closing, ExitStack
from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
from io import StringIO
import json
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import sqlite3
import stat
import tempfile
from uuid import uuid4
import zipfile

from ..data import backup_database, validate_application_database, SCHEMA_VERSION
from .application_artifacts import _path_check, _publish, ApplicationArtifactStore
from .application_folders import ApplicationFolders
from .applications import ApplicationService, EventType, _record, require_application
from .contracts import TaskContext
from .settings_config import (ITEMS, AI_PREFIXES, REQUEST_FIELDS, MATERIAL_KEYS,
                              validate_item, credential_in_text, decode, replace_env)
from .application_materials import ApplicationMaterialOptions

VERSION = 1
TYPES = ('database', 'configuration', 'complete')
EXTENSION = '.jobtool.zip'
MAX_FILES = 100_000
MAX_FILE = 2 * 1024**3
MAX_TOTAL = 20 * 1024**3
MAX_MANIFEST = 32 * 1024**2
CHUNK = 1024**2
ID = re.compile(r'[0-9a-f]{32}\Z')
KEY = re.compile(r'(?:[0-9a-f]{32}|[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12})\Z')
SHA = re.compile(r'[0-9a-f]{64}\Z')
RESERVED = re.compile(r'(?i)(?:CON|PRN|AUX|NUL|COM[1-9\u00b9\u00b2\u00b3]|LPT[1-9\u00b9\u00b2\u00b3])(?:\.|$)')
MODEL_KEYS = {p+'_'+f for p in AI_PREFIXES for f in ('MODEL', *REQUEST_FIELDS)}
CONFIG = {i.local: i for i in ITEMS}
CONFIG.update({'My_Profile/Cover_Letter_Template.tex': None,
               'user_data/application_tools.json': None,
               'user_data/interface_preferences.json': None,
               'columns.ini': None, 'settings.json': None})
MATERIAL_TARGETS = {k: str(getattr(ApplicationMaterialOptions(), a)).replace('\\','/')
                    for a,k in MATERIAL_KEYS.items()}
PRIVATE_NOTICE = 'Unencrypted: contains private candidate and application information. Store securely.'
EXCLUSIONS = ('API credentials and raw .env', 'LinkedIn browser sessions', 'Git and virtual environments',
              'unrelated directories, logs and temporary files', 'previous Settings backup history and readiness verification',
              'unselected historical letters and external evidence')


class BackupError(ValueError):
    pass


def _json(raw):
    def pairs(items):
        result = {}
        for k,v in items:
            if k in result: raise BackupError('Duplicate JSON field')
            result[k] = v
        return result
    try:
        return json.loads(raw, object_pairs_hook=pairs,
                          parse_constant=lambda _: (_ for _ in ()).throw(BackupError('Invalid JSON number')))
    except (ValueError, UnicodeError, RecursionError, TypeError):
        raise BackupError('Malformed backup metadata') from None


def json_bytes(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, indent=2, allow_nan=False).encode('utf-8')


def safe_name(name):
    if not isinstance(name,str) or not name or len(name)>512 or '\\' in name or name.startswith('/'):
        raise BackupError('Unsafe archive path')
    for part in name.split('/'):
        if (not part or part in ('.','..') or part != part.rstrip(' .') or len(part)>255
                or RESERVED.match(part) or re.search(r'[<>:"|?*\x00-\x1f]',part)):
            raise BackupError('Unsafe archive path component')
    return name


def safe_path(path, *, missing=False, directory=None):
    path = Path(path).absolute()
    _path_check(path, directory=directory, missing=missing)
    return path


def _space(path, amount):
    if shutil.disk_usage(path).free < amount + 1024**2:
        raise BackupError('Insufficient free disk space')


def _signature(path):
    info = safe_path(path, directory=False).stat()
    return info.st_size, info.st_mtime_ns, info.st_dev, info.st_ino


def _stream(reader, writer, context, limit=MAX_FILE):
    sha = hashlib.sha256(); size = 0
    while True:
        context.raise_if_cancelled()
        part = reader.read(CHUNK)
        if not part: break
        size += len(part)
        if size > limit: raise BackupError('Backup file exceeds allowed size')
        sha.update(part)
        if writer is not None: writer.write(part)
    return size, sha.hexdigest()


def hash_file(path, context=TaskContext()):
    before = _signature(path)
    with Path(path).open('rb') as reader:
        size, sha = _stream(reader, None, context)
    if _signature(path) != before or size != before[0]:
        raise BackupError('File changed during capture: '+Path(path).name)
    return size, sha


def _scan_managed(directory):
    """Only known managed subtrees. No links, no uncontrolled sibling scan."""
    result = {}
    def walk(folder, relative):
        safe_path(folder, directory=True)
        seen = set()
        for entry in sorted(folder.iterdir()):
            name = safe_name(entry.name)
            if name.casefold() in seen: raise BackupError('Case-colliding managed files')
            seen.add(name.casefold())
            safe_path(entry)
            rel = f'{relative}/{name}' if relative else name
            if not relative and name not in ('identity.json','Job_Description.txt','CV.tex','Cover_Letter.tex','runs','documents','working','compilation'):
                continue
            if not relative and name in ('CV.tex','Cover_Letter.tex') and not entry.is_file():
                raise BackupError('Expected a regular editable application document')
            if name.casefold() in ('.git','.venv','linkedin_profile','cookies','login data','local state') or name.casefold().startswith('.env'):
                raise BackupError('Unexpected sensitive file or directory in managed storage')
            if entry.is_dir(): walk(entry, rel)
            elif entry.is_file():
                if len(result)>=MAX_FILES: raise BackupError('Too many managed files')
                result[rel] = entry
            else: raise BackupError('Unexpected managed file type')
    walk(directory, '')
    return result


def _read_db(path):
    conn = sqlite3.connect(Path(path).absolute().as_uri()+'?mode=ro', uri=True)
    conn.row_factory = sqlite3.Row
    conn.execute('PRAGMA trusted_schema=OFF')
    return closing(conn)


def associations(database, root, default_root):
    """Resolve canonical bindings, including identity-labelled pre-Round-4 folders."""
    apps = ApplicationService(database); folders = ApplicationFolders(apps, root, default_root)
    rows = []; missing = []
    with _read_db(database) as db:
        ids = db.execute('SELECT id,storage_key FROM applications ORDER BY id').fetchall()
        for record in ids:
            ident, key = record
            if not KEY.fullmatch(key): raise BackupError('Invalid canonical application identity')
            try:
                app = _record(require_application(db,ident)); binding = folders.binding(ident, db=db, application=app)
                store = ApplicationArtifactStore(binding.root if binding else default_root, binding=binding)
                path = store.application_directory(app)
                if not path.exists():
                    if binding or folders._has_managed_history(db, ident): missing.append(f'Application {ident}: managed folder unavailable')
                    continue
                rows.append(({'id':ident,'key':key,'directory':path.name,'root_hash':store.root_hash}, path))
            except (ValueError, OSError, RuntimeError): missing.append(f'Application {ident}: managed storage inaccessible or invalid')
    return rows, missing


def _coverage(database, apps, entries):
    """Recompute required document/run coverage from canonical metadata, not claims."""
    problems = []
    by_id = {a['id']:a for a in apps}
    aliases={}
    with _read_db(database) as db:
        keys = dict(db.execute('SELECT id,storage_key FROM applications'))
        for row in db.execute('SELECT application_id,metadata_json FROM application_events WHERE event_type=?',(EventType.STORAGE_ASSIGNED.value,)):
            a=by_id.get(row['application_id']); meta=_json(row['metadata_json'])
            if not a or meta.get('directory')!=a['directory'] or meta.get('storage_key')!=a['key']:
                problems.append(f"Application {row['application_id']}: canonical storage association missing/invalid")
            elif meta.get('logical_root_hash') or meta.get('root'):
                # Original root is private metadata, never a restoration destination.
                expected=meta.get('logical_root_hash') or hashlib.sha256(os.path.normcase(str(Path(meta['root']))).encode()).hexdigest()
                if expected!=a['root_hash']: problems.append(f"Application {row['application_id']}: logical storage origin mismatch")
                if not meta.get('legacy_unbound') and f"apps/{a['key']}/Job_Description.txt" not in entries:problems.append(f"Application {row['application_id']}: exported description missing")
                legacy=meta.get('legacy_directory')
                if legacy is not None:
                    if not isinstance(legacy,str) or not (legacy==a['key'] or legacy.startswith(a['key']+'_')) or '/' in legacy:
                        raise BackupError('Invalid converted document reservation')
                    aliases[row['application_id']]=safe_name(legacy)
        for a in apps:
            if keys.get(a['id']) != a['key']: raise BackupError('Application identity disagrees with database')
            marker = entries.get(f"apps/{a['key']}/identity.json")
            if not marker: problems.append(f"Application {a['id']}: identity marker missing")
        for row in db.execute('SELECT id,application_id,file_path,metadata_json,content_hash,publication_status FROM application_documents'):
            if row['publication_status'] not in ('published','pending'):
                # Historical registrations are not managed and cannot be relocated automatically.
                if row['publication_status'] in ('historical','unverified'):
                    problems.append(f"Document {row['id']}: external historical file not included")
                continue
            a = by_id.get(row['application_id']); meta = _json(row['metadata_json'] or '{}').get('data',{})
            name = meta.get('filename')
            entry = entries.get(f"apps/{a['key']}/documents/{name}") if a else None
            if not entry and a and row['publication_status']=='pending':entry=entries.get(f"apps/{a['key']}/documents/{name}.stage")
            reservations={f"{a['directory']}/documents/{name}"} if a else set()
            if row['application_id'] in aliases:
                reservations.add(f"{aliases[row['application_id']]}/documents/{name}")
            if (not entry or entry['sha256'] != row['content_hash'] or meta.get('storage_root_hash') != a['root_hash']
                    or row['file_path'] not in reservations):
                problems.append(f"Document {row['id']}: required registered bytes or association missing/invalid")
        for row in db.execute('SELECT id,application_id,plan_json FROM application_generation_runs'):
            meta = _json(row['plan_json'] or '{}').get('data',{})
            if not meta.get('storage_root_hash'): continue
            a = by_id.get(row['application_id']); prefix = f"apps/{a['key']}/runs/{row['id']}/" if a else ''
            entry = entries.get(prefix+'inputs.json') if prefix else None
            if (not entry or entry['sha256'] != meta.get('snapshot_hash') or meta.get('storage_root_hash') != a['root_hash'] or prefix+'manifest.json' not in entries):
                problems.append(f"Run {row['id']}: required generation snapshot or manifest missing/invalid")
        for row in db.execute('SELECT s.id,s.artifact_ref,s.output_hash,r.application_id FROM application_generation_stages s JOIN application_generation_runs r ON r.id=s.run_id WHERE s.status IN (\'succeeded\',\'reused\') AND s.artifact_ref IS NOT NULL'):
            a = by_id.get(row['application_id']); entry = entries.get(f"apps/{a['key']}/runs/{row['artifact_ref']}") if a else None
            if not entry or entry['sha256'] != row['output_hash']:
                problems.append(f"Stage {row['id']}: retained output missing/invalid")
    return problems


def nonsecret_settings(root):
    """Parse, never substitute credential strings or include arbitrary keys."""
    from dotenv.parser import parse_stream
    path = Path(root)/'.env'
    if path.exists():
        safe_path(path, directory=False)
        if path.stat().st_size>1024**2: raise BackupError('Private .env exceeds supported size')
        parsed = list(parse_stream(StringIO(path.read_text(encoding='utf-8-sig'))))
        if any(b.error for b in parsed): raise BackupError('Malformed .env; non-secret settings excluded')
        raw = {b.key:b.value for b in parsed if b.key}
    else: raw = {}
    values = {}; secrets={os.environ.get('OPENAI_API_KEY'),raw.get('OPENAI_API_KEY')}-{None,''}
    for k in MODEL_KEYS:
        v = os.environ.get(k, raw.get(k))
        if v is not None:
            if not isinstance(v,str) or any(c in v for c in ('${','\r','\n','\x00')) or any(v==s or len(s)>=8 and s in v for s in secrets):
                raise BackupError('Unsafe or interpolated model setting; settings excluded')
            # Do not copy unknown secret-shaped values as model identifiers.
            if k.endswith('_MODEL') and not re.fullmatch(r'[A-Za-z0-9_.:/-]{1,120}',v): raise BackupError('Invalid model identifier')
            values[k] = v
    return values, raw


@dataclass(frozen=True)
class CapturedConfig:
    path: Path
    data: bytes


def config_inventory(root, database, include_archive=False):
    """Map supported private sources to portable, known destinations."""
    root = Path(root); sources = {}; warnings=[]; payload={}
    try: settings, raw = nonsecret_settings(root)
    except (ValueError,OSError,UnicodeError):
        settings, raw = {}, {}; warnings.append('Non-secret .env settings excluded: malformed or unsafe configuration')
    for local,item in CONFIG.items():
        if local in ('settings.json','columns.ini') or local in MATERIAL_TARGETS.values(): continue
        path = root/local
        if path.exists(): sources[local]=path
    for name,target in MATERIAL_TARGETS.items():
        value = os.environ.get(name, raw.get(name, target))
        if value is None or '${' in value: warnings.append('Unresolved material setting: '+name); continue
        if not value and name=='APPLICATION_FEEDBACK': settings[name]=''; continue
        path = root/Path(value)
        if name=='APPLICATION_HISTORICAL_DIRECTORY':
            if include_archive and path.is_dir():
                safe_path(path, directory=True)
                for i,child in enumerate(sorted(path.iterdir())):
                    if i>=256:warnings.append('Previous-letter archive exceeds supported 256-entry limit');break
                    if child.is_file() and child.suffix.lower() in ('.txt','.tex','.md') and 'example' not in child.name.lower():
                        sources[target+'/'+safe_name(child.name)] = child
                if any(n.startswith(target+'/') for n in sources):settings[name]=target
            continue
        if path.is_file() and path.suffix.lower() in ('.tex','.txt','.md'):
            sources[target]=path; settings[name]=target
        elif name in ('APPLICATION_MASTER_CV','APPLICATION_COVER_TEMPLATE'): warnings.append('Missing configured material: '+name)
    column = Path(str(database)+'.columns.ini')
    if column.is_file(): sources['columns.ini']=column
    for name,path in sources.items():
        try:
            safe_path(path,directory=False)
            if path.stat().st_size>1024**2: raise BackupError('Configuration too large')
            data=path.read_bytes(); text=decode(data)
            if credential_in_text(root,text): raise BackupError('Credential in configuration')
            if name in CONFIG and CONFIG[name] is not None and CONFIG[name].editor in ('search','rules'):
                validate_item(CONFIG[name],text)
            payload[name]=CapturedConfig(path,data)
        except (ValueError,OSError,UnicodeError): warnings.append('Excluded inaccessible or unsafe configuration: '+name)
    # No raw .env file, browser path or readiness state is exported.
    payload['settings.json']=json_bytes(settings)
    return payload, warnings


def _valid_config_path(path):
    return path in CONFIG or (path.startswith('My_Profile/Previous_Cover_Letters/') and len(path.split('/'))==3
                              and Path(path).suffix.lower() in ('.txt','.tex','.md'))


@dataclass(frozen=True)
class BackupReport:
    path: Path
    manifest: dict
    problems: tuple[str,...]
    size: int

    @property
    def complete(self): return not self.problems

    @property
    def status(self): return 'Verified' if self.complete else 'Verified archive; incomplete coverage'


def _manifest(z):
    infos=z.infolist()
    if not infos or len(infos)>MAX_FILES+1: raise BackupError('Unsupported archive entry count')
    seen=set(); prefixes={}; total=0
    for i in infos:
        name=safe_name(i.filename); lower=name.casefold()
        if i.orig_filename!=name:raise BackupError('Unexpected encoded archive path')
        if lower in seen: raise BackupError('Duplicate or case-colliding archive entries')
        seen.add(lower)
        for depth in range(1,len(name.split('/'))):
            prefix='/'.join(name.split('/')[:depth]);previous=prefixes.setdefault(prefix.casefold(),prefix)
            if previous!=prefix:raise BackupError('Case-colliding archive directory names')
        mode=(i.external_attr>>16)&0xffff
        if i.is_dir() or i.external_attr&0x400 or (stat.S_IFMT(mode) not in (0,stat.S_IFREG)) or i.flag_bits&1 or i.compress_type not in (zipfile.ZIP_STORED,zipfile.ZIP_DEFLATED):
            raise BackupError('Unexpected archive structure, link or encryption')
        if i.file_size>MAX_FILE or i.file_size<0: raise BackupError('Archive entry too large')
        total+=i.file_size
    if total>MAX_TOTAL: raise BackupError('Archive exceeds extraction limit')
    if any('/'.join(n.split('/')[:i]) in seen for n in seen for i in range(1,len(n.split('/')))):
        raise BackupError('File/directory archive collision')
    try:
        info=z.getinfo('manifest.json')
        if info.file_size>MAX_MANIFEST: raise BackupError('Manifest exceeds limit')
        m=_json(z.read(info))
        if not isinstance(m,dict) or m.get('version')!=VERSION: raise BackupError('Unsupported backup format')
        if not ID.fullmatch(m['id']) or m['type'] not in TYPES: raise BackupError('Invalid backup identity/type')
        datetime.fromisoformat(m['created_at'])
        if not isinstance(m['files'],dict) or not isinstance(m['applications'],list) or not isinstance(m['missing'],list): raise BackupError('Malformed manifest')
        if set(z.namelist())!=set(m['files'])|{'manifest.json'}: raise BackupError('Unlisted or missing archive entry')
        apps={}
        for a in m['applications']:
            if (type(a['id']) is not int or not KEY.fullmatch(a['key']) or not SHA.fullmatch(a['root_hash']) or '/' in safe_name(a['directory']) or a['key'] in apps): raise BackupError('Malformed storage association')
            apps[a['key']]=a
        if len({a['id'] for a in apps.values()})!=len(apps): raise BackupError('Duplicate application identity')
        for n,row in m['files'].items():
            if not isinstance(row,dict) or type(row['size']) is not int or row['size']!=z.getinfo(n).file_size or not SHA.fullmatch(row['sha256']): raise BackupError('Malformed file inventory')
            if n=='database.sqlite3':
                if m['type']=='configuration':raise BackupError('Unexpected database')
            elif n.startswith('config/'):
                if m['type']=='database' or not _valid_config_path(n[7:]):raise BackupError('Unsupported configuration path')
            elif n.startswith('apps/'):
                parts=n.split('/')
                if m['type']!='complete' or len(parts)<3 or parts[1] not in apps or parts[2] not in ('identity.json','Job_Description.txt','CV.tex','Cover_Letter.tex','runs','documents','working','compilation'):raise BackupError('Unexpected managed path')
                if parts[2] in ('CV.tex','Cover_Letter.tex') and len(parts)!=3:raise BackupError('Invalid main document archive path')
            else:raise BackupError('Unknown archive entry')
        if (m['type']!='configuration') != ('database.sqlite3' in m['files']):raise BackupError('Required database missing')
        if m['type']!='complete' and apps:raise BackupError('Unexpected storage associations')
        if m['type']!='database' and 'config/settings.json' not in m['files']:raise BackupError('Required configuration inventory missing')
        if not all(isinstance(x,str) and len(x)<1000 for x in m['missing']):raise BackupError('Malformed coverage report')
        return m
    except (KeyError,TypeError,ValueError,AttributeError) as exc:
        if isinstance(exc,BackupError):raise
        raise BackupError('Malformed backup manifest') from None


def verify_archive(path, context=TaskContext(), *, extract=None):
    """Verify in a disposable directory or caller-owned empty staging directory."""
    path=safe_path(path,directory=False);before=_signature(path)
    try:
        with zipfile.ZipFile(path) as z, ExitStack() as stack:
            m=_manifest(z)
            if extract is None: extract=Path(stack.enter_context(temporary_directory('jbv-')))
            else:
                extract=safe_path(extract,directory=True)
                if any(extract.iterdir()):raise BackupError('Verification staging must be empty')
            _space(extract,sum(r['size'] for r in m['files'].values()))
            processed=0
            for i,(name,row) in enumerate(m['files'].items(),1):
                context.raise_if_cancelled()
                # Only DB and identity markers need local materialisation for inspection.
                target=extract/name; target.parent.mkdir(parents=True,exist_ok=True); safe_path(target,missing=True)
                with z.open(name) as reader, target.open('xb') as writer:
                    size,sha=_stream(reader,writer,context,row['size'])
                if size!=row['size'] or sha!=row['sha256']:raise BackupError('Archive hash or size mismatch: '+name)
                processed+=size
                context.report_progress('Verifying archive',i,len(m['files']),f'Verified {i}/{len(m["files"])} files | {processed/1024**2:.1f} MiB')
            problems=list(m['missing'])
            if m['type']!='configuration':
                db=extract/'database.sqlite3'; info=validate_application_database(db)
                if info['schema_version']!=m['schema']:raise BackupError('Database schema disagrees with manifest')
                if m['type']=='complete':
                    for a in m['applications']:
                        marker=extract/'apps'/a['key']/'identity.json'
                        if not marker.is_file() or _json(marker.read_bytes())!={'version':1,'application_id':a['id'],'storage_key':a['key']}:
                            raise BackupError('Managed folder identity mismatch')
                    problems.extend(_coverage(db,m['applications'],m['files']))
                    problems.extend(_verify_runs(db,extract,m['applications'],context))
            if _signature(path)!=before:raise BackupError('Archive changed during verification')
            return BackupReport(path,m,tuple(dict.fromkeys(problems)),path.stat().st_size)
    except (zipfile.BadZipFile,NotImplementedError,RuntimeError,sqlite3.Error) as exc:
        raise BackupError('Corrupt or unsupported backup archive/database') from exc


def temporary_directory(prefix):
    # Keep supported managed paths below MAX_PATH even in long sandbox/temp roots.
    short=Path.home()/'AppData/Local/Temp'
    return tempfile.TemporaryDirectory(prefix=prefix,dir=short if os.name=='nt' and short.is_dir() else None)


def _verify_runs(database,extracted,applications,context):
    from .application_artifacts import RunFiles, digest
    from .application_generation import _run,_stage,StageAccounting
    problems=[];by_id={a['id']:a for a in applications}
    with _read_db(database) as db:
        for row in db.execute('SELECT * FROM application_generation_runs'):
            context.raise_if_cancelled();run=_run(row);plan=_json(run.plan_json or '{}').get('data',{})
            if not plan.get('storage_root_hash'):continue
            a=by_id.get(run.application_id)
            if not a:continue # Already reported by coverage check.
            try:
                safe_name(run.id)
                files=RunFiles(extracted/'apps'/a['key']/'runs'/run.id,run.id,a['root_hash']);files.restore(run)
                for st in db.execute("SELECT * FROM application_generation_stages WHERE run_id=? AND status='succeeded'",(run.id,)):
                    attempt=_stage(st);files.load_artifact(run,attempt)
                    accounting=StageAccounting.decode(attempt.accounting_json)
                    intent=files.file(files.artifact_names(attempt.stage)[2])
                    if not accounting.publication_hash or digest(intent.read_bytes())!=accounting.publication_hash:raise BackupError('Stage intent hash mismatch')
            except (ValueError,OSError,KeyError,TypeError):problems.append(f'Run {run.id}: immutable generation provenance did not verify')
    return problems


def create_archive(root, database, default_root, destination, kind, context=TaskContext(), *, automatic_group=None, include_archive=False, include_config=True):
    if kind not in TYPES:raise BackupError('Unknown backup type')
    root=Path(root).absolute(); database=Path(database).absolute(); destination=safe_path(destination,directory=True)
    # A backup must never land inside the managed or public repository tree.
    if destination.is_relative_to(root) and not destination.is_relative_to(root/'user_data'):
        raise BackupError('Choose an external backup directory or private user_data directory')
    ident=uuid4().hex; stamp=datetime.now(timezone.utc); filename=f'{stamp:%Y%m%d-%H%M%S}-{ident[:10]}{EXTENSION}'
    final=destination/filename; partial=destination/(ident[:12]+'.jobtool-partial')
    manifest={'version':VERSION,'id':ident,'created_at':stamp.isoformat(),'type':kind,'build':APP_VERSION,
              'schema':SCHEMA_VERSION if kind!='configuration' else None,'automatic_group':automatic_group,
              'applications':[],'missing':[],'excluded':list(EXCLUSIONS),'files':{},'configuration_categories':[]}
    captured={}; trees=[]
    created=False
    try:
        with temporary_directory('jbc-') as work, ExitStack() as stack:
            staging=Path(work); sources={}
            if kind!='configuration':
                safe_path(database,directory=False); _space(staging,database.stat().st_size)
                source_db=stack.enter_context(_read_db(database)); source_version=source_db.execute('PRAGMA data_version').fetchone()[0]
                db=staging/'database.sqlite3'; backup_database(database,db); validate_application_database(db); sources['database.sqlite3']=db
            if kind!='database':
                envpath=root/'.env';env_signature=_signature(envpath) if envpath.is_file() and not envpath.is_symlink() else None
                cfg,warnings=config_inventory(root,database,include_archive) if include_config else ({'settings.json':b'{}'},[])
                sources.update({'config/'+n:p for n,p in cfg.items()});manifest['missing']+=warnings
                manifest['configuration_categories']=sorted({n.split('/')[0] for n in cfg})
            if kind=='complete':
                rows,missing=associations(db,root,default_root);manifest['missing']+=missing
                locked=set()
                for a,directory in rows:
                    if destination.is_relative_to(directory):raise BackupError('Backup destination is within managed application storage')
                    if directory.parent not in locked:
                        if not stack.enter_context(ApplicationArtifactStore(directory.parent).ownership(create=False)):raise BackupError('Managed storage is busy')
                        locked.add(directory.parent)
                    files=_scan_managed(directory);trees.append((directory,set(files)));manifest['applications'].append(a)
                    sources.update({f"apps/{a['key']}/{n}":p for n,p in files.items()})
            if len(sources)>MAX_FILES:raise BackupError('Too many files')
            total=sum(len(p) if isinstance(p,bytes) else len(p.data) if isinstance(p,CapturedConfig) else _signature(p)[0] for p in sources.values())
            if total>MAX_TOTAL:raise BackupError('Backup exceeds size limit')
            _space(destination,total)
            with zipfile.ZipFile(partial,'x',compression=zipfile.ZIP_DEFLATED,compresslevel=4) as z:
                created=True
                processed=0
                for i,(name,source) in enumerate(sources.items(),1):
                    context.raise_if_cancelled();safe_name(name)
                    if isinstance(source,bytes):
                        z.writestr(name,source);size,sha=len(source),hashlib.sha256(source).hexdigest()
                    elif isinstance(source,CapturedConfig):
                        z.writestr(name,source.data);size,sha=len(source.data),hashlib.sha256(source.data).hexdigest()
                        captured[source.path]=(size,sha)
                    else:
                        before=_signature(source)
                        with source.open('rb') as r,z.open(name,'w',force_zip64=True) as w:size,sha=_stream(r,w,context)
                        if _signature(source)!=before or size!=before[0]:raise BackupError('Source changed during backup: '+source.name)
                        captured[source]=(size,sha)
                    manifest['files'][name]={'size':size,'sha256':sha}
                    processed+=size
                    context.report_progress('Capturing workspace',i,len(sources),f'{i}/{len(sources)} files captured | {processed/1024**2:.1f} MiB')
                for source,expected in captured.items():
                    if hash_file(source,context)!=expected:raise BackupError('Source changed during backup: '+source.name)
                for directory,names in trees:
                    if set(_scan_managed(directory))!=names:raise BackupError('Managed directory changed during backup')
                if kind!='configuration' and source_db.execute('PRAGMA data_version').fetchone()[0]!=source_version:
                    raise BackupError('Canonical database changed during backup; close other instances and retry')
                if kind!='database' and include_config and env_signature is not None and _signature(envpath)!=env_signature:
                    raise BackupError('Private settings changed during backup; retry after closing editors')
                if kind=='complete':manifest['missing']+=_coverage(db,manifest['applications'],manifest['files'])
                z.writestr('manifest.json',json_bytes(manifest))
            report=verify_archive(partial,context)
            context.raise_if_cancelled();_publish(partial,final)
            return BackupReport(final,report.manifest,report.problems,final.stat().st_size)
    finally:
        if created and partial.exists():partial.unlink(missing_ok=True)
