"""Opt-in idle backup scheduling; no external scheduler or directory crawling."""
from __future__ import annotations

import calendar
from datetime import datetime, timedelta, timezone
import os
from pathlib import Path
from uuid import uuid4
import zipfile

from .settings_config import _atomic, read_bytes
from .contracts import TaskContext, TaskCancelled
from .workspace_backup import (BackupError, TYPES, EXTENSION, ID, _json, _manifest, json_bytes,
                               safe_path, verify_archive, create_archive, _signature)


def settings_path(root):return Path(root)/'user_data'/'backup_settings.json'


def defaults():
    return {'version':1,'enabled':False,'destination':'','frequency':'weekly','type':'complete','retain':5,
            'group':uuid4().hex,'last_success':None,'last_attempt':None,'error':None,'automatic':[],'last_backup':None,'verification':{}}


def load(root):
    raw=read_bytes(settings_path(root),1024**2)
    if raw is None:return defaults()
    data=_json(raw)
    if (not isinstance(data,dict) or data.get('version')!=1 or type(data.get('enabled')) is not bool
            or data.get('frequency') not in ('daily','weekly','monthly') or data.get('type') not in TYPES
            or type(data.get('retain')) is not int or not 1<=data['retain']<=100 or not ID.fullmatch(data.get('group',''))
            or not isinstance(data.get('automatic'),list) or not isinstance(data.get('verification'),dict)):
        raise BackupError('Invalid automatic backup settings; automatic backup disabled until corrected')
    if data['enabled'] and not Path(data.get('destination','')).is_absolute():raise BackupError('Automatic backup destination is missing')
    return data


def save(root,data):_atomic(settings_path(root),json_bytes(data))


def configure(root, *, enabled,destination,frequency,kind,retain):
    root=Path(root).absolute()
    try:data=load(root)
    except ValueError:data=defaults()
    if enabled or destination:
        target=safe_path(destination,directory=True)
        if target.is_relative_to(root) and not target.is_relative_to(root/'user_data'):raise BackupError('Choose a private backup destination')
        destination=str(target)
    if frequency not in ('daily','weekly','monthly') or kind not in TYPES or type(retain) is not int or not 1<=retain<=100:raise BackupError('Invalid backup schedule')
    if destination!=data['destination'] or kind!=data['type']:
        data.update(group=uuid4().hex,last_success=None,last_attempt=None,automatic=[],error=None)
    data.update(enabled=bool(enabled),destination=destination,frequency=frequency,type=kind,retain=retain)
    save(root,data);return data


def due(data, now=None):
    if not data['enabled']:return False
    now=now or datetime.now(timezone.utc)
    if data['last_attempt']:
        # Avoid a tight retry loop after failure or cancellation.
        if now-datetime.fromisoformat(data['last_attempt'])<timedelta(hours=1):return False
    if not data['last_success']:return True
    last=datetime.fromisoformat(data['last_success']); frequency=data['frequency']
    if frequency=='daily':next_time=last+timedelta(days=1)
    elif frequency=='weekly':next_time=last+timedelta(days=7)
    else:
        year,month=last.year+(last.month==12),last.month%12+1
        next_time=last.replace(year=year,month=month,day=min(last.day,calendar.monthrange(year,month)[1]))
    return now>=next_time


def record(root, report):
    data=load(root);data['last_backup']=str(report.path)
    if report.complete:data['last_successful_archive']={'path':str(report.path),'date':report.manifest['created_at'],'size':report.size}
    data['last_verification']=report.status
    data['verification'][str(report.path)]={'status':report.status,'id':report.manifest['id'],'size':report.size,'mtime':report.path.stat().st_mtime_ns}
    # History is a small cache, not an exhaustive recursive inventory.
    data['verification']=dict(list(data['verification'].items())[-200:]);save(root,data)


def history(destination, data):
    if not destination:return []
    directory=safe_path(destination,directory=True);rows=[]
    for path in directory.glob('*'+EXTENSION):
        if len(rows)>=200:break
        try:
            safe_path(path,directory=False)
            with zipfile.ZipFile(path) as z:m=_manifest(z)
            size=path.stat().st_size;cached=data['verification'].get(str(path),{})
            status=cached.get('status') if cached.get('id')==m['id'] and cached.get('size')==size and cached.get('mtime')==path.stat().st_mtime_ns else 'Not verified in this installation'
            rows.append((path,m['created_at'],m['type'],size,status))
        except (OSError,ValueError,zipfile.BadZipFile):rows.append((path,'','Unknown',0,'Invalid or unsupported archive'))
    return sorted(rows,key=lambda r:r[1],reverse=True)


def retention(data, context=TaskContext()):
    """Only previously recorded automatic identities in this group may be removed."""
    directory=safe_path(data['destination'],directory=True);items=data['automatic'];kept=[];errors=[]
    valid=[]
    for item in items:
        if not isinstance(item,dict):continue
        path=directory/item.get('name','')
        if path.parent!=directory or not path.name.endswith(EXTENSION) or not ID.fullmatch(item.get('id','')):continue
        try:
            safe_path(path,directory=False)
            with zipfile.ZipFile(path) as z:m=_manifest(z)
            if m['id']==item['id'] and m['automatic_group']==data['group'] and m['type']==data['type']:valid.append((path,item))
        except (OSError,ValueError,zipfile.BadZipFile):continue
    if not valid:return ['No recognised automatic archives; nothing removed']
    try:
        newest,new_item=valid[-1]
        report=verify_archive(newest,context)
        if not report.complete or report.manifest['id']!=new_item['id']:raise BackupError('Newest archive did not verify')
    except (OSError,ValueError,TaskCancelled):return ['Latest automatic archive could not be reverified; no retention deletion performed']
    # Keep newest successfully verified automatic backup regardless of cleanup failure.
    for i,(path,item) in enumerate(reversed(valid)):
        if i<data['retain']:kept.append(item);continue
        try:
            context.raise_if_cancelled()
            signature=_signature(path)
            report=verify_archive(path,context)
            if not report.complete or report.manifest['id']!=item['id'] or report.manifest['automatic_group']!=data['group']:raise BackupError('Unverified retention candidate')
            if _signature(path)!=signature:raise BackupError('Retention candidate changed')
            path.unlink()
        except (OSError,ValueError,TaskCancelled):kept.append(item);errors.append('Could not remove '+path.name)
    data['automatic']=list(reversed(kept));return errors


def run_automatic(root,database,default_root,context=TaskContext()):
    data=load(root)
    if not due(data):return None
    data['last_attempt']=datetime.now(timezone.utc).isoformat();save(root,data)
    try:
        report=create_archive(root,database,default_root,data['destination'],data['type'],context,automatic_group=data['group'])
        if not report.complete:raise BackupError('Automatic archive has incomplete coverage; retained for inspection')
        data['last_success']=datetime.now(timezone.utc).isoformat();data['automatic'].append({'name':report.path.name,'id':report.manifest['id']})
        data['error']=None;save(root,data);record(root,report);data=load(root)
        cleanup=retention(data,context)
        if cleanup:data['error']='; '.join(cleanup)
        save(root,data);return report
    except Exception as exc:
        data=load(root);data['error']=str(exc) if isinstance(exc,BackupError) else type(exc).__name__;save(root,data);raise
