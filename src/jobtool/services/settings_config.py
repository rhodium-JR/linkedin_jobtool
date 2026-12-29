"""Private file configuration inventory and safe, explicit edits (no Qt or providers)."""
from __future__ import annotations

from ..runtime_paths import resource_path
import ast
from dataclasses import dataclass, field
from datetime import datetime, timezone
from io import StringIO
import os
from pathlib import Path
import stat
import tempfile
import tokenize
from uuid import uuid4

from .candidate_evidence import configured_path, SourceOrigin, validate_matching_text, MAX_TEXT_BYTES
from .filter_rules import normalise_filter_text
from .filter_config import FilterRuleSet
from .scraping import SearchDefinition
from .ai_screening_config import AIScreeningConfig, OpenAIConfigurationSource, AIRequestSettings
from .matching_config import render_matching_instructions, _validate_model
from .application_prompts import PROMPT_CONTRACTS, render_prompt
from .application_materials import validated_text


class SettingsError(ValueError):
    """User-facing, content-free configuration error."""


class EditConflict(SettingsError):
    pass


@dataclass(frozen=True)
class ConfigItem:
    key: str
    category: str
    title: str
    local: str
    example: str | None = None
    required: bool = True
    editor: str = 'text'
    description: str = ''

    def resolve(self, root):
        # SearchConfigService uses is_file, unlike the other local-first resolvers.
        if self.key == 'searches':
            local, example = root / self.local, resource_path(root, self.example)
            return (local, SourceOrigin.LOCAL) if local.is_file() or not example.is_file() else (example, SourceOrigin.EXAMPLE)
        return configured_path(root, None, self.local, self.example)


ITEMS = (
    ConfigItem('searches','Scraping','Search list','searches/Search_list.py','examples/searches/Search_list.py',editor='search', description='Name, country and complete LinkedIn search URL; all entries are available for selection.'),
    ConfigItem('rules','Filtering','Filter terms','filters/Basic_filters.py','examples/filters/Basic_filters.py',editor='rules', description='Local exclusions; the first matching reason wins. No AI cost.'),
    ConfigItem('filter_prompt','Filtering','AI screening prompt','prompts/01_Filter_prompt.txt','examples/prompts/01_Filter_prompt.txt'),
    ConfigItem('preferences','Filtering','Search preferences','prompts/Search_Preferences.txt','examples/prompts/Search_Preferences.txt'),
    ConfigItem('matching_prompt','Matching','Matching prompt','prompts/02_Matching_prompt.txt','examples/prompts/02_Matching_prompt.txt'),
    ConfigItem('profile','Matching','Candidate profile','prompts/Candidate_Profile.txt','examples/prompts/Candidate_Profile.txt',description='Factual profile; fictional examples are not eligible evidence.'),
    ConfigItem('master_cv','Matching','Master CV (optional)','My_Profile/Master_CV.tex','defaults/example_profile/Master_CV.tex',False,'external','Read-only preview; edit using your external LaTeX editor.'),
    ConfigItem('skills','Matching','Transferable skills','My_Profile/Transferable_Skills_Evidence_Bank.txt','defaults/example_profile/Transferable_Skills_Evidence_Bank.txt',False,description='Optional; the workflow must explicitly select this evidence.'),
    ConfigItem('guidance','Matching','Applicant guidance','prompts/Applicant_comments.txt',required=False),
    ConfigItem('feedback','Applications','Default feedback notes','My_Profile/Feedback_Notes.txt',required=False),
    *(ConfigItem(stage,'Applications',f'{stage} – {contract.filename.removesuffix(".txt")}',f'prompts/application_pipeline/{contract.filename}',f'examples/application_pipeline/{contract.filename}', description='Application pipeline instruction; input-role markers are validated.') for stage,contract in PROMPT_CONTRACTS.items()),
)
BY_KEY = {i.key:i for i in ITEMS}
CATEGORIES = ('General','Scraping','Filtering','Matching','Applications','AI configuration','Prompt Manager','Appearance and preferences','Backup & storage')


def _safe_path(path, *, missing=True):
    # Reject aliases/reparse points, including ancestors. Never follow a link to write.
    path = Path(path).absolute()
    for component in (path, *path.parents):
        try:
            info = component.lstat()
        except FileNotFoundError:
            if missing: continue
            raise SettingsError('Configured file is missing') from None
        except OSError:
            raise SettingsError('Cannot inspect configuration path') from None
        if stat.S_ISLNK(info.st_mode) or getattr(info,'st_file_attributes',0) & getattr(stat,'FILE_ATTRIBUTE_REPARSE_POINT',0):
            raise SettingsError('Linked or redirected configuration paths must be edited externally')
    return path


def read_bytes(path, limit=MAX_TEXT_BYTES):
    _safe_path(path)
    try:
        with Path(path).open('rb') as stream:
            raw = stream.read(limit+1)
    except FileNotFoundError:
        return None
    except OSError:
        raise SettingsError('Configuration could not be read') from None
    if len(raw)>limit:
        raise SettingsError('Configuration exceeds the supported 1 MiB editor size')
    return raw


def decode(raw):
    try:
        return (raw or b'').decode('utf-8-sig').replace('\r\n','\n').replace('\r','\n')
    except UnicodeError:
        raise SettingsError('Configuration must be UTF-8') from None


def encode(text, previous):
    raw = previous or b''
    newline = '\r\n' if b'\r\n' in raw else '\r' if b'\r' in raw and b'\n' not in raw else '\n'
    return text.replace('\r\n','\n').replace('\r','\n').replace('\n',newline).encode('utf-8-sig' if raw.startswith(b'\xef\xbb\xbf') else 'utf-8')


@dataclass(frozen=True)
class FileSnapshot:
    path: Path
    target: Path
    origin: SourceOrigin
    raw: bytes | None = field(repr=False)
    target_raw: bytes | None = field(repr=False)

    @property
    def text(self): return decode(self.raw)


def credential_in_text(root,text):
    source=OpenAIConfigurationSource(root)
    try:key=source._configured_key()
    except ValueError:key=os.environ.get('OPENAI_API_KEY')
    return bool(source._usable_key(key) and (text==key or len(key)>=8 and key in text))


def load_item(root, item):
    root = Path(root)
    path, origin = item.resolve(root)
    target = root / item.local
    raw = read_bytes(path)
    if raw is not None and credential_in_text(root,decode(raw)):
        raise SettingsError("A configured credential appears in this file; review it externally.")
    return FileSnapshot(path,target,origin,raw,raw if path == target else read_bytes(target))


def _atomic(path, raw):
    path = _safe_path(path)
    path.parent.mkdir(parents=True,exist_ok=True)
    _safe_path(path)
    temp = None
    try:
        with tempfile.NamedTemporaryFile(mode='wb',dir=path.parent,prefix='.settings-',suffix='.tmp',delete=False) as f:
            temp = Path(f.name); f.write(raw); f.flush(); os.fsync(f.fileno())
        os.replace(temp,path)
    except OSError:
        raise SettingsError('Configuration could not be written; previous version retained') from None
    finally:
        if temp is not None and temp.exists():
            try: temp.unlink()
            except OSError: pass


def _backup(root, target, raw):
    # Root is already a private, ignored project directory. No raw content in names.
    directory = Path(root)/'user_data'/'cfg_backups'
    _safe_path(directory); directory.mkdir(parents=True,exist_ok=True)
    relative=target.relative_to(Path(root).absolute()).as_posix()
    ident=next((i.key for i in ITEMS if i.local==relative),{'.env':'dotenv','user_data/application_tools.json':'tools','user_data/interface_preferences.json':'interface'}.get(relative,'config'))
    if relative=='.env':
        # Preserve only explicitly supported non-secret settings, not another
        # plaintext copy of the credential-bearing dotenv file.
        import json
        from dotenv.parser import parse_stream
        parsed=list(parse_stream(StringIO(decode(raw))))
        if any(b.error for b in parsed):raise SettingsError('Malformed .env; edit externally')
        values={b.key:b.value for b in parsed if b.key}
        allowed={p+'_'+f for p in AI_PREFIXES for f in ('MODEL',*REQUEST_FIELDS)}|set(MATERIAL_KEYS.values())|{'LINKEDIN_PROFILE_DIR'}
        keys={os.environ.get('OPENAI_API_KEY'),values.get('OPENAI_API_KEY')}-{None,''}
        safe={k:v for k,v in values.items() if k in allowed and isinstance(v,str) and '${' not in v
              and not any(key==v or len(key)>=8 and key in v for key in keys)}
        raw=json.dumps({'version':1,'settings':safe},ensure_ascii=False).encode('utf-8')
    timestamp=datetime.now(timezone.utc).strftime('%Y%m%d-%H%M%S')
    path=directory/f'{ident}_{timestamp}_{uuid4().hex[:6]}.bak'
    _atomic(path,raw)
    return path


def safe_save(root, snapshot, text, *, validator=lambda _:None, create_override=False, overwrite=False):
    root=Path(root).absolute(); target=Path(snapshot.target).absolute()
    # Allow only known private configuration and dotenv; never examples or generated docs.
    permitted={root/i.local for i in ITEMS if i.editor!='external'}|{root/'.env',root/'user_data'/'application_tools.json',root/'user_data'/'interface_preferences.json'}
    if target not in permitted: raise SettingsError('Not an editable private configuration path')
    _safe_path(target)
    if target.name != ".env" and credential_in_text(root,text):
        raise SettingsError("A configured credential must not be stored in this configuration.")
    validator(text)
    current=read_bytes(target)
    source_current=read_bytes(snapshot.path)
    if not overwrite and (current!=snapshot.target_raw or source_current!=snapshot.raw):
        raise EditConflict('The configuration changed externally. Reload or confirm overwriting the newer version.')
    if target.name != ".env" and current is not None and credential_in_text(root,decode(current)):
        raise SettingsError("The current file contains a configured credential; review it externally.")
    if snapshot.origin is SourceOrigin.EXAMPLE and not create_override:
        raise SettingsError('Confirm creation of a private override first')
    raw=encode(text,current if current is not None else snapshot.raw)
    if len(raw)>MAX_TEXT_BYTES:raise SettingsError('Configuration is too large')
    if current is not None and raw==current:return None
    # Preserve previous bytes, except dotenv which retains only non-secret settings.
    backup=_backup(root,target,current) if current is not None else None
    if read_bytes(target)!=current or read_bytes(snapshot.path)!=source_current:
        raise EditConflict('The configuration changed while saving; reload or retry.')
    _atomic(target,raw)
    return backup


def backup_versions(root, item):
    directory=Path(root)/'user_data'/'cfg_backups'
    _safe_path(directory)
    prefix=item.key+'_' 
    return tuple(sorted(directory.glob(prefix+'*.bak'),reverse=True)) if directory.is_dir() else ()


def _literal_structure(text, function, count):
    """Recognise only one literal-return function (with docstrings/comments)."""
    try:
        tree=ast.parse(text)
        body=[n for n in tree.body if not (isinstance(n,ast.Expr) and isinstance(n.value,ast.Constant) and isinstance(n.value.value,str))]
        if len(body)!=1 or not isinstance(body[0],ast.FunctionDef):raise ValueError
        f=body[0]; args=f.args
        if f.name!=function or f.decorator_list or f.returns or args.posonlyargs or args.args or args.vararg or args.kwarg or args.kwonlyargs:raise ValueError
        statements=[n for n in f.body if not (isinstance(n,ast.Expr) and isinstance(n.value,ast.Constant) and isinstance(n.value.value,str))]
        if not statements or not isinstance(statements[-1],ast.Return):raise ValueError
        assignments={}
        for n in statements[:-1]:
            if not isinstance(n,ast.Assign) or len(n.targets)!=1 or not isinstance(n.targets[0],ast.Name) or n.targets[0].id in assignments:raise ValueError
            assignments[n.targets[0].id]=n.value
        value=statements[-1].value
        parts=(value,) if count==1 else value.elts if isinstance(value,(ast.List,ast.Tuple)) else ()
        if len(parts)!=count:raise ValueError
        nodes=tuple(assignments[x.id] if isinstance(x,ast.Name) else x for x in parts)
        if set(assignments)!= {x.id for x in parts if isinstance(x,ast.Name)} or len(set(map(id,nodes)))!=count:raise ValueError
        if any(not isinstance(n,(ast.List,ast.Tuple)) for n in nodes):raise ValueError
        return nodes,tuple(ast.literal_eval(n) for n in nodes)
    except (ValueError,TypeError,KeyError,AttributeError,SyntaxError,RecursionError):
        raise SettingsError('Unsupported custom Python configuration. Open externally; integrated editing will not rewrite it.') from None


def literal_rows(text,kind):
    _,rows=_literal_structure(text,'search_list' if kind=='search' else 'get_filters',1 if kind=='search' else 4)
    width=3 if kind=='search' else 2
    if any(not isinstance(row,(list,tuple)) or len(row)!=width or any(not isinstance(v,str) for v in row) for group in rows for row in group):
        raise SettingsError('Unsupported row structure. Edit externally.')
    result=tuple(tuple(tuple(row) for row in group) for group in rows)
    return result[0] if kind=='search' else result


def parse_searches(text):
    rows=literal_rows(text,'search');validate_searches(rows);return rows


def validate_searches(rows):
    if not rows:raise SettingsError('At least one search is required')
    try:
        for row in rows:SearchDefinition.from_legacy_tuple(tuple(row),result_limit=200)
    except (ValueError,TypeError):raise SettingsError('Searches require a name, country and valid HTTP(S) URL') from None


def parse_rules(text):
    rows=literal_rows(text,"rules")
    return tuple(getattr(FilterRuleSet(*rows),key) for key in ("title","description","location","company"))


def rule_duplicates(rows):
    seen=set(); duplicates=set()
    for i,(phrase,_) in enumerate(rows):
        key=normalise_filter_text(phrase)
        if key in seen:duplicates.add(i)
        seen.add(key)
    return duplicates


def _replace_lists(text,nodes,values):
    # AST offsets are UTF-8 bytes. Keep the rest of the source byte-for-byte in memory.
    lines=text.encode('utf-8').splitlines(keepends=True)
    offsets=[0]
    for line in lines:offsets.append(offsets[-1]+len(line))
    raw=text.encode('utf-8')
    replacements=[]
    for node,rows in zip(nodes,values):
        if tuple(tuple(r) for r in ast.literal_eval(node))==tuple(tuple(r) for r in rows):continue
        start=offsets[node.lineno-1]+node.col_offset;end=offsets[node.end_lineno-1]+node.end_col_offset
        comment_tokens=[t.string for t in tokenize.generate_tokens(StringIO(raw[start:end].decode('utf-8')).readline) if t.type==tokenize.COMMENT]
        indent=' '*(len(lines[node.lineno-1])-len(lines[node.lineno-1].lstrip(b' '))+4)
        entries=[*comment_tokens, *(repr(tuple(row))+',' for row in rows)]
        replacement='[\n'+''.join(indent+x+'\n' for x in entries)+indent[:-4]+']' if entries else '[]'
        replacements.append((start,end,replacement.encode('utf-8')))
    for start,end,new in sorted(replacements,reverse=True):raw=raw[:start]+new+raw[end:]
    return raw.decode('utf-8')


def edit_searches(text, rows):
    validate_searches(rows)
    text=text or 'def search_list():\n    return []\n'
    nodes,_=_literal_structure(text,'search_list',1)
    result=_replace_lists(text,nodes,(rows,));parse_searches(result);return result


def edit_rules(text, rows):
    FilterRuleSet(*rows)
    text=text or 'def get_filters():\n    return [], [], [], []\n'
    nodes,_=_literal_structure(text,'get_filters',4)
    result=_replace_lists(text,nodes,rows);parse_rules(result);return result


def validate_item(item,text):
    if item.key=='searches':parse_searches(text)
    elif item.key=='rules':parse_rules(text)
    elif item.key=='filter_prompt':AIScreeningConfig('validation',text,'')
    elif item.key=='matching_prompt':render_matching_instructions(text)
    elif item.key in PROMPT_CONTRACTS:render_prompt(validated_text(text),PROMPT_CONTRACTS[item.key])
    elif item.key in ('profile','skills','master_cv'):validate_matching_text(text,item.title)
    else:validated_text(text,allow_empty=not item.required or item.key=='preferences')


# Only known, non-secret dotenv keys are shown and edited. The original .env bytes
# are kept only in the worker, with a private backup and no credential preview.
AI_PREFIXES=('FILTER','MATCHING','APPLICATION')
REQUEST_FIELDS=('TIMEOUT_SECONDS','MAX_ATTEMPTS','REASONING_EFFORT','MAX_OUTPUT_TOKENS','INITIAL_BACKOFF_SECONDS','MAX_BACKOFF_SECONDS')
MATERIAL_KEYS={'master_cv':'APPLICATION_MASTER_CV','cover_template':'APPLICATION_COVER_TEMPLATE','transferable_skills':'APPLICATION_TRANSFERABLE_SKILLS','historical_directory':'APPLICATION_HISTORICAL_DIRECTORY','feedback':'APPLICATION_FEEDBACK'}


def env_snapshot(root):
    path=Path(root)/'.env'; raw=read_bytes(path)
    return FileSnapshot(path,path,SourceOrigin.LOCAL,raw,raw)


def env_values(root):
    src=OpenAIConfigurationSource(root); values=src.read_dotenv(); key=src.setting(values,'OPENAI_API_KEY')
    from .application_config import DEFAULT_APPLICATION_MODEL, DEFAULT_APPLICATION_SETTINGS
    from .application_materials import ApplicationMaterialOptions
    defaults=ApplicationMaterialOptions(); fields={}
    for prefix in AI_PREFIXES:
        fields[prefix+'_MODEL']=DEFAULT_APPLICATION_MODEL if prefix=='APPLICATION' else src.model({},prefix+'_MODEL')
        settings=DEFAULT_APPLICATION_SETTINGS if prefix=='APPLICATION' else AIRequestSettings()
        for field in REQUEST_FIELDS:fields[prefix+'_'+field]=getattr(settings,field.lower())
    fields.update({key:str(getattr(defaults,attr) or '') for attr,key in MATERIAL_KEYS.items()})
    fields['LINKEDIN_PROFILE_DIR']=str(Path(root)/'linkedin_profile')
    out={}
    for name,default in fields.items():
        effective=src.setting(values,name,None if default is None else str(default))
        origin='Environment' if name in os.environ else 'Private .env' if name in values else 'Default'
        if key and effective and (effective==key or len(key)>=8 and key in effective):
            effective='';origin='Invalid (credential in setting)'
        out[name]=(effective or '',origin)
    return out,src.credentials_available(values)


def replace_env(text, updates):
    from dotenv.parser import parse_stream
    from dotenv import dotenv_values
    fields={p+'_'+f for p in AI_PREFIXES for f in ('MODEL',*REQUEST_FIELDS)}|set(MATERIAL_KEYS.values())|{'LINKEDIN_PROFILE_DIR'}
    if not set(updates)<=fields:raise SettingsError('Unsupported configuration key')
    if any(k in os.environ for k in updates):raise SettingsError('A higher-priority environment variable controls this setting')
    if any(any(c in v for c in ('\r','\n','\x00','${')) for v in updates.values()):raise SettingsError('Invalid setting value')
    parsed=list(parse_stream(StringIO(text)))
    if any(x.error for x in parsed):raise SettingsError('Malformed project .env; edit externally')
    existing=dotenv_values(stream=StringIO(text)); credential=os.environ.get('OPENAI_API_KEY',existing.get('OPENAI_API_KEY'))
    if credential and any(v==credential or len(credential)>=8 and credential in v for v in updates.values()):raise SettingsError('A setting contains the configured API credential')
    pending=dict(updates); chunks=[]
    for binding in parsed:
        if binding.key not in updates:chunks.append(binding.original.string);continue
        if binding.key in pending:
            value=pending.pop(binding.key)
            chunks.append(binding.key+"='"+value.replace('\\','\\\\').replace("'","\\'")+"'\n")
    if pending:
        if chunks and not chunks[-1].endswith('\n'):chunks.append('\n')
        for k,v in pending.items():chunks.append(k+"='"+v.replace('\\','\\\\').replace("'","\\'")+"'\n")
    result=''.join(chunks); values=dotenv_values(stream=StringIO(result)); src=OpenAIConfigurationSource(Path('.'))
    from .application_config import DEFAULT_APPLICATION_SETTINGS, ApplicationGenerationConfigSnapshot
    for prefix in AI_PREFIXES:
        if any(k.startswith(prefix+'_') and k not in MATERIAL_KEYS.values() for k in updates):
            model=src.model(values,prefix+'_MODEL');_validate_model(model)
            settings=src.request_settings(values,prefix,DEFAULT_APPLICATION_SETTINGS if prefix=='APPLICATION' else AIRequestSettings())
            if prefix=='APPLICATION':
                ApplicationGenerationConfigSnapshot(model,settings,src.connection(values))
                if float(settings.timeout_seconds)%1:raise SettingsError('Application timeout must use whole seconds')
                if settings.max_output_tokens is not None and settings.max_output_tokens>1000000:raise SettingsError('Application output limit exceeds the preparation control maximum')
    return result
