"""Copy/verify/activate maintenance. Originals are never deleted by relocation.

The durable journal is a roll-forward record, not a claim that multiple file
replacements are atomic. Until it is settled the desktop must not do normal
work. Config originals are retained; dotenv recovery stores only allowlisted
settings (never raw credentials). Recovery refuses externally changed targets.
"""
from __future__ import annotations

from contextlib import closing
from dataclasses import dataclass
import hashlib
import os
from pathlib import Path
import shutil
import sqlite3
import tempfile
from uuid import uuid4

from ..data import backup_database, validate_application_database
from .applications import EventType, append_event, now
from .application_folders import ApplicationFolders
from .application_workspace import ApplicationWorkspace
from .contracts import TaskContext
from .settings_config import _atomic, decode, encode, replace_env, validate_item, credential_in_text, read_bytes
from .workspace_backup import (BackupError, CONFIG, MODEL_KEYS, MATERIAL_TARGETS, MAX_FILES, MAX_TOTAL,
    _json, json_bytes, safe_path, safe_name, _read_db, _space, _valid_config_path, hash_file,
    verify_archive, create_archive, nonsecret_settings, ID, temporary_directory, associations, _stream)


def metadata_root(root): return Path(root).absolute()/'user_data'


def pointer(root): return metadata_root(root)/'active_database.json'


def pending(root): return metadata_root(root)/'maintenance_pending.json'


def active_database(root, default):
    path=pointer(root)
    if not path.exists(): return Path(default)
    safe_path(path,directory=False)
    data=_json(read_bytes(path,65536))
    if data.get('version')!=1 or not Path(data['database']).is_absolute():raise BackupError('Invalid active database preference; recovery required')
    target=safe_path(data['database'],directory=False)
    # Never silently create an empty database at a missing relocated location.
    return target


def _hash(raw): return None if raw is None else hashlib.sha256(raw).hexdigest()


def _raw(path): return read_bytes(path,1024**2)


def _private_target(root,name):
    if not _valid_config_path(name) or name in ('settings.json','columns.ini'):raise BackupError('Unsupported configuration target')
    return safe_path(root/name,missing=True)


def _new_db(path,root):
    path=safe_path(path,missing=True)
    safe_path(path.parent,directory=True)
    if path.suffix.lower() not in ('.sqlite3','.db') or path.exists() or any(Path(str(path)+s).exists() for s in ('-wal','-shm')):
        raise BackupError('Choose a new, unused database filename')
    if path.is_relative_to(root) and not path.is_relative_to(root/'user_data'):
        raise BackupError('Choose a database outside the project or in private user_data')
    return path


def _config_validate(name,raw,root):
    text=decode(raw)
    if credential_in_text(root,text):raise BackupError('Known credential in configuration; restore refused')
    if name in CONFIG and CONFIG[name] is not None:validate_item(CONFIG[name],text)
    elif name.endswith('.json'):
        value=_json(raw)
        if not isinstance(value,dict):raise BackupError('Invalid configuration object')
        if name.endswith('interface_preferences.json') and (value.get('version')!=1 or not isinstance(value.get('enabled'),dict) or not isinstance(value.get('filters'),dict)):
            raise BackupError('Unsupported interface preferences')
        if name.endswith('application_tools.json'):
            # External executables are deliberately reselected after transfer.
            for key in ('editor','compiler'):
                if key in value:
                    if not isinstance(value[key],dict):raise BackupError('Invalid tool settings')
                    value[key]['executable']=None
            raw=json_bytes(value)
    elif not text.strip() and name.endswith('.tex'):raise BackupError('Empty application template')
    if name in ('My_Profile/Master_CV.tex','My_Profile/Cover_Letter_Template.tex'):
        from .application_materials import MaterialSource,MaterialRole
        from .application_templates import inspect_template
        cv=name.endswith('Master_CV.tex');inspect_template(MaterialSource('restore',MaterialRole.MASTER_CV if cv else MaterialRole.TEMPLATE,text,_hash(raw),'local'),cv=cv)
    return raw


def _db_binding_copy(database, apps, parent, root):
    """Only staged database associations change; document/run hashes stay immutable."""
    with closing(sqlite3.connect(str(database))) as db:
        db.execute('PRAGMA foreign_keys=ON'); db.execute('BEGIN IMMEDIATE')
        for app in apps:
            location=parent/app['root_hash'][:10]
            path=location/app['directory'];safe_path(path,directory=True)
            old=db.execute('SELECT id,metadata_json FROM application_events WHERE application_id=? AND event_type=?',(app['id'],EventType.STORAGE_ASSIGNED.value)).fetchall()
            if len(old)>1:raise BackupError('Conflicting application associations')
            meta={'version':1,'storage_key':app['key'],'root':str(location),'directory':app['directory'],'logical_root_hash':app['root_hash']}
            if not old or _json(old[0][1]).get('legacy_unbound'):meta['legacy_unbound']=True
            if old:db.execute('UPDATE application_events SET metadata_json=? WHERE id=?',(json_bytes(meta).decode(),old[0][0]))
            else:append_event(db,app['id'],EventType.STORAGE_ASSIGNED,occurred_at=now(),metadata=meta)
        db.commit()
    validate_application_database(database)
    # Validate the actual existing document and run readers at the new paths.
    workspace=ApplicationWorkspace(database,root)
    for app in apps:
        workspace.bind_application(app['id']);record=workspace.apps.get(app['id'])
        workspace.generation.store.application_directory(record)
        for doc in workspace.repository.document_history(app['id']):
            if doc.publication_status.value=='published' and workspace.documents.inspect(app['id'],doc.id).integrity.value!='verified':
                raise BackupError(f"Restored document {doc.id} did not verify")
        for run in workspace.repository.run_history(app['id']):
            meta=_json(run.plan_json or '{}').get('data',{})
            if meta.get('storage_root_hash'):
                workspace.generation.store.run_files(record,run.id).restore(run)


@dataclass(frozen=True)
class PreparedMaintenance:
    directory: Path
    record: dict

    @property
    def database(self):return Path(self.record['database']) if self.record['database'] else None


def prepare_restore(root, active, archive, *, database=None, application_parent=None,
                    restore_config=True, categories=None, context=TaskContext()):
    """Stage and verify before authorisation; no active files are changed."""
    with temporary_directory('jbr-') as unpack:
        return _prepare_restore(root,active,archive,Path(unpack),database=database,application_parent=application_parent,
                                restore_config=restore_config,categories=categories,context=context)


def _prepare_restore(root, active, archive, unpack, *, database, application_parent, restore_config, categories, context):
    root=Path(root).absolute();active=Path(active).absolute(); private=metadata_root(root)
    if pending(root).exists():raise BackupError('A maintenance recovery is pending')
    safe_path(private,missing=True);private.mkdir(exist_ok=True)
    ident=uuid4().hex; stage=private/'maint'/ident[:10];safe_path(stage,missing=True);stage.mkdir(parents=True)
    record={'version':1,'id':ident,'phase':'staged','database':None,'database_hash':None,'old_database':str(active),'pointer_before':_hash(_raw(pointer(root))),
            'application_parent':None,'changes':[],'env':None,'columns':None,'notes':[]}
    # Unpublished copies are deliberately retained on a failed stage, never adopted.
    report=verify_archive(archive,context,extract=unpack); kind=report.manifest['type']
    if kind=='complete' and not report.complete:raise BackupError('Complete restoration refused: source coverage is incomplete. Inspect the archive first.')
    if kind!='configuration':
        new=_new_db(database,root);_space(new.parent,(unpack/'database.sqlite3').stat().st_size)
        if kind=='complete':
            parent=safe_path(application_parent,directory=True)
            ApplicationFolders(None,root,root/'Applications')._check_parent(parent)
            parent=parent/('Restored-'+ident[:8]);safe_path(parent,missing=True)
            # Reject collisions and impractical long paths before making copies.
            planned=set()
            for a in report.manifest['applications']:
                dest=parent/a['root_hash'][:10]/a['directory'];safe_path(dest,missing=True)
                folded=str(dest).casefold()
                if folded in planned:raise BackupError('Conflicting restored folder names')
                planned.add(folded)
                safe_path(dest/'runs'/('0'*36)/'P10_final_cover_letter.tex',missing=True)
                prefix=f"apps/{a['key']}/"
                for name in report.manifest['files']:
                    if name.startswith(prefix):safe_path(dest/name[len(prefix):],missing=True)
            parent.mkdir()
            record['application_parent']=str(parent)
            _space(parent,sum(row['size'] for name,row in report.manifest['files'].items() if name.startswith('apps/')))
            storage={};processed=0;total=sum(n.startswith('apps/') for n in report.manifest['files'])
            for a in report.manifest['applications']:
                context.raise_if_cancelled(); dest=parent/a['root_hash'][:10]/a['directory'];safe_path(dest,missing=True)
                dest.parent.mkdir(exist_ok=True);dest.mkdir()
                prefix=f"apps/{a['key']}/"
                for name,row in report.manifest['files'].items():
                    if not name.startswith(prefix):continue
                    context.raise_if_cancelled();target=dest/name[len(prefix):];safe_path(target,missing=True);target.parent.mkdir(parents=True,exist_ok=True)
                    with (unpack/name).open('rb') as src,target.open('xb') as out:copied=_stream(src,out,context,row['size'])
                    if copied!=(row['size'],row['sha256']) or hash_file(target,context)!=copied:raise BackupError('Copied application file failed verification')
                    storage[target.relative_to(parent).as_posix()]=row
                    processed+=copied[0];context.report_progress('Restoring managed files',len(storage),total,f'{len(storage)}/{total} files staged | {processed/1024**2:.1f} MiB')
            _atomic(stage/'storage.json',json_bytes(storage));record['storage_hash']=hash_file(stage/'storage.json',context)[1]
            _db_binding_copy(unpack/'database.sqlite3',report.manifest['applications'],parent,root)
        # Copy into an unused destination, with SQLite's consistent backup API.
        backup_database(unpack/'database.sqlite3',new);validate_application_database(new)
        record.update(database=str(new),database_hash=hash_file(new,context)[1])
    if restore_config and kind!='database':
        for name,row in report.manifest['files'].items():
            if not name.startswith('config/'):continue
            context.raise_if_cancelled(); local=name[7:]
            if categories is not None and local.split('/')[0] not in categories and not (local=='settings.json' and 'My_Profile' in categories):continue
            raw=(unpack/name).read_bytes()
            if len(raw)>1024**2:raise BackupError('Configuration exceeds restoration size limit')
            if local=='columns.ini':
                # Column settings belong to the database location. Do not replace an existing active file outside the journal.
                if record['database']:
                    target=Path(record['database']+'.columns.ini');safe_path(target,missing=True)
                    with target.open('xb') as out:out.write(raw)
                    continue
                target=safe_path(Path(str(active)+'.columns.ini'),missing=True);old=_raw(target);data=raw
                index=len(record['changes']);(stage/f'n{index}').write_bytes(data)
                if old is not None:(stage/f'o{index}').write_bytes(old)
                record['changes'].append({'name':'columns.ini','before':_hash(old),'after':_hash(data),'index':index})
                continue
            if local=='settings.json':
                updates=_json(raw)
                if not isinstance(updates,dict) or not set(updates)<=MODEL_KEYS|set(MATERIAL_TARGETS):raise BackupError('Unexpected configuration setting')
                for k,v in updates.items():
                    if not isinstance(v,str) or k in MATERIAL_TARGETS and v not in (MATERIAL_TARGETS[k],''):
                        raise BackupError('Unsafe restored material setting')
                controlled=sorted(set(updates)&set(os.environ))
                if controlled:record['notes'].append('Environment-controlled settings retained: '+', '.join(controlled))
                updates={k:v for k,v in updates.items() if k not in os.environ and (k not in MATERIAL_TARGETS or (categories is None or 'My_Profile' in categories))}
                if categories=={'My_Profile'}:updates={k:v for k,v in updates.items() if k in MATERIAL_TARGETS}
                if updates:
                    old=_raw(root/'.env'); draft=encode(replace_env(decode(old),updates),old)
                    # Non-secret protective settings only; do not persist the raw draft.
                    previous,_=nonsecret_settings(root)
                    record['env']={'before':_hash(old),'after':_hash(draft),'updates':updates,'previous':previous}
                continue
            target=_private_target(root,local); old=_raw(target); data=_config_validate(local,raw,root)
            if old is not None and credential_in_text(root,decode(old)):raise BackupError('Current configuration contains a credential; review externally before restoring')
            if old==data:continue
            index=len(record['changes']); saved=stage/f'n{index}';saved.write_bytes(data)
            if old is not None:(stage/f'o{index}').write_bytes(old)
            record['changes'].append({'name':local,'before':_hash(old),'after':_hash(data),'index':index})
    if record['application_parent']:
        target=root/'user_data/application_storage.json';old=_raw(target);data=json_bytes({'version':1,'parent':record['application_parent']})
        index=len(record['changes']);(stage/f'n{index}').write_bytes(data)
        if old is not None:(stage/f'o{index}').write_bytes(old)
        record['changes'].append({'name':'user_data/application_storage.json','before':_hash(old),'after':_hash(data),'index':index})
    context.raise_if_cancelled();record['notes']+=list(report.problems);_atomic(stage/'plan.json',json_bytes(record))
    return PreparedMaintenance(stage,record)


def prepare_database_relocation(root, active, destination, context=TaskContext()):
    root=Path(root).absolute();new=_new_db(destination,root)
    if pending(root).exists():raise BackupError('A maintenance recovery is pending')
    _space(new.parent,Path(active).stat().st_size);backup_database(Path(active),new);validate_application_database(new)
    columns=Path(str(active)+'.columns.ini')
    if columns.is_file():
        safe_path(columns,directory=False);target=safe_path(Path(str(new)+'.columns.ini'),missing=True)
        with target.open('xb') as out:out.write(_raw(columns))
    context.raise_if_cancelled(); ident=uuid4().hex;stage=metadata_root(root)/'maint'/ident[:10];safe_path(stage,missing=True);stage.mkdir(parents=True)
    record={'version':1,'id':ident,'phase':'staged','database':str(new),'database_hash':hash_file(new,context)[1],'pointer_before':_hash(_raw(pointer(root))),
            'old_database':str(active),'application_parent':None,'changes':[],'env':None,'notes':[],'relocation':True}
    _atomic(stage/'plan.json',json_bytes(record));return PreparedMaintenance(stage,record)


def prepare_application_relocation(root, active, default_root, database, application_parent, context=TaskContext()):
    """Move all verified managed associations by copying a coherent set.

    The existing active database/folders and protective archive remain untouched.
    """
    destination=metadata_root(root)/'backups';safe_path(destination,missing=True);destination.mkdir(parents=True,exist_ok=True)
    report=create_archive(root,active,default_root,destination,'complete',context,include_config=False)
    if not report.complete:raise BackupError('Relocation requires complete managed document coverage; inspect the protective archive')
    prepared=prepare_restore(root,active,report.path,database=database,application_parent=application_parent,restore_config=False,context=context)
    rows,missing=associations(active,root,default_root)
    if missing:raise BackupError('Source application associations changed during relocation')
    sources={}
    for a,path in rows:
        prefix=f"apps/{a['key']}/"
        for name,row in report.manifest['files'].items():
            if name.startswith(prefix):sources[str(path/name[len(prefix):])]=row
    _atomic(prepared.directory/'sources.json',json_bytes(sources))
    prepared.record.update(source_hash=hash_file(prepared.directory/'sources.json',context)[1],source_db_hash=report.manifest['files']['database.sqlite3']['sha256'])
    _atomic(prepared.directory/'plan.json',json_bytes(prepared.record));return prepared


def _target(root,name,record):
    if name=='user_data/application_storage.json':return safe_path(root/name,missing=True)
    if name=='columns.ini':return safe_path(Path(record['old_database']+'.columns.ini'),missing=True)
    return _private_target(root,name)


def _validate_plan(root, prepared):
    r=prepared.record;stage=prepared.directory
    if not isinstance(r,dict) or r.get('version')!=1 or not ID.fullmatch(r['id']) or stage!=metadata_root(root)/'maint'/r['id'][:10]:raise BackupError('Invalid maintenance plan')
    if _json(_raw(stage/'plan.json'))!=r:raise BackupError('Maintenance plan changed; activation refused')
    pointer_hash=_hash(_raw(pointer(root)))
    expected=_hash(json_bytes({'version':1,'database':r['database']})) if r['database'] else r['pointer_before']
    if pointer_hash not in (r['pointer_before'],expected):raise BackupError('Active database location changed; recovery refused')
    if r['database']:
        validate_application_database(safe_path(r['database'],directory=False))
        if hash_file(Path(r['database']))[1]!=r['database_hash']:raise BackupError('Staged database changed; recovery refused')
        if r.get('relocation') and not pending(root).exists():
            # Ensure the source did not change during the confirmation interval.
            with temporary_directory('jbrc-') as directory:
                check=Path(directory)/'check.sqlite3';backup_database(Path(r['old_database']),check)
                if hash_file(check)[1]!=r['database_hash']:raise BackupError('Source database changed since relocation review; prepare again')
        if r.get('source_hash') and not pending(root).exists():
            catalogue=stage/'sources.json'
            if hash_file(catalogue)[1]!=r['source_hash']:raise BackupError('Source relocation inventory changed')
            with temporary_directory('jbrc-') as directory:
                check=Path(directory)/'check.sqlite3';backup_database(Path(r['old_database']),check)
                if hash_file(check)[1]!=r['source_db_hash']:raise BackupError('Source database changed since relocation review; prepare again')
            for name,row in _json(read_bytes(catalogue,32*1024**2)).items():
                if hash_file(Path(name))!=(row['size'],row['sha256']):raise BackupError('Source application file changed since relocation review; prepare again')
    if r.get('storage_hash'):
        catalogue=stage/'storage.json'
        if hash_file(catalogue)[1]!=r['storage_hash']:raise BackupError('Staged storage inventory changed')
        parent=safe_path(r['application_parent'],directory=True)
        for name,row in _json(read_bytes(catalogue,32*1024**2)).items():
            safe_name(name);path=safe_path(parent/name,directory=False)
            if hash_file(path)!=(row['size'],row['sha256']):raise BackupError('Staged application files changed; recovery refused')
    for change in r['changes']:
        if type(change['index']) is not int or change['index']<0:raise BackupError('Invalid maintenance record')
        target=_target(root,change['name'],r);current=_hash(_raw(target))
        if current not in (change['before'],change['after']):raise BackupError('External configuration edit conflicts with recovery: '+change['name'])
        if _hash(_raw(stage/f"n{change['index']}"))!=change['after']:raise BackupError('Staged configuration has changed')
    if r['env'] and _hash(_raw(root/'.env')) not in (r['env']['before'],r['env']['after']):raise BackupError('External .env edit conflicts with recovery')


def activate(root, prepared, *, confirmed=False, fault=None):
    """Non-cancellable critical phase. Settle idempotently, pointer last."""
    if not confirmed:raise BackupError('Explicit maintenance authorisation required')
    root=Path(root).absolute();r=prepared.record;stage=prepared.directory
    _validate_plan(root,prepared)
    existing=pending(root)
    if existing.exists():
        if _json(_raw(existing))['id']!=r['id']:raise BackupError('Different maintenance operation pending')
    else:
        # Preserve active DB and folders at their original paths. Config originals already staged.
        _atomic(existing,json_bytes({'version':1,'id':r['id'],'phase':'activating'}))
    if fault:fault('journal')
    for change in r['changes']:
        target=_target(root,change['name'],r);current=_hash(_raw(target))
        if current==change['after']:continue
        if current!=change['before']:raise BackupError('Configuration changed during activation; recovery required')
        _atomic(target,_raw(stage/f"n{change['index']}"))
        if fault:fault('configuration')
    if r['env']:
        old=_raw(root/'.env');current=_hash(old)
        if current!=r['env']['after']:
            if current!=r['env']['before']:raise BackupError('Current .env changed; recovery required')
            draft=encode(replace_env(decode(old),r['env']['updates']),old)
            if _hash(draft)!=r['env']['after']:raise BackupError('Environment precedence changed; recovery required')
            _atomic(root/'.env',draft)
        if fault:fault('dotenv')
    if r['database']:
        _atomic(pointer(root),json_bytes({'version':1,'database':r['database']}))
        if fault:fault('pointer')
    # Completion marker written before clearing pending; recovery may repeat.
    _atomic(stage/'completed.json',json_bytes({'version':1,'id':r['id'],'phase':'completed'}))
    existing.unlink()
    return prepared.database


def recover(root):
    root=Path(root).absolute();data=_json(_raw(pending(root)))
    if data.get('version')!=1 or not ID.fullmatch(data['id']):raise BackupError('Invalid recovery journal; preserve files and inspect manually')
    stage=metadata_root(root)/'maint'/data['id'][:10];safe_path(stage,directory=True)
    record=_json(_raw(stage/'plan.json'))
    return activate(root,PreparedMaintenance(stage,record),confirmed=True)

