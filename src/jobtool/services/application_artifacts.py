"""Private, versioned storage for frozen application inputs and immutable artifacts.

No production files are accessed on import. The caller supplies the managed root.
The local account is trusted; reparse points, aliases and replacement conflicts
are rejected, but this is not protection against a hostile same-account process.
"""
from __future__ import annotations

from contextlib import contextmanager
from dataclasses import asdict, dataclass, field
import hashlib
import json
import os
from pathlib import Path
import re
import stat
from time import sleep
from typing import Iterator

from .ai_application import ApplicationExecutionPlan, ApplicationStageArtifact, StageAction
from .ai_application_response import RESPONSE_CONTRACT_VERSION, response_contract_hash, FALLBACK_VERSION
from .ai_screening_config import AIRequestSettings, OpenAIConnectionSettings
from .application_config import ApplicationGenerationConfigSnapshot, ApplicationInputSnapshot, ApplicationOperation
from .application_materials import ApplicationMaterialSnapshot, MaterialRole, MaterialSource, validated_text
from .application_paths import plan_application_paths, MAX_WINDOWS_PATH_UNITS
from .application_prompts import ApplicationPromptSnapshot, PROMPT_CONTRACTS
from .application_templates import ApplicationTemplateSnapshot, TRANSFORMATION_VERSION
from .candidate_evidence import canonical_json, text_fingerprint
from .applications import ApplicationError, fingerprint, now

FORMAT_VERSION = 1
MAX_SNAPSHOT_BYTES = 48 * 1024 * 1024
MAX_ARTIFACT_BYTES = 1024 * 1024
MAX_METADATA_BYTES = 256 * 1024
_STAGE = re.compile(r'P(?:0[1-9]|10)\Z')
_UUID = re.compile(r'[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}\Z')
_KEY = re.compile(r'(?:[0-9a-f]{32}|[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12})\Z')
_NAME = re.compile(r'[\w.-]+\Z')
_RESERVED = re.compile(r'(?i)^(?:CON|PRN|AUX|NUL|COM[1-9\u00b9\u00b2\u00b3]|LPT[1-9\u00b9\u00b2\u00b3])(?:\.|$)')


class StorageError(ApplicationError):
    """Sanitised managed-storage failure (no private paths or content)."""


def digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _json_bytes(value) -> bytes:
    return canonical_json(value).encode('utf-8')


def _json(data):
    def strict(pairs):
        value = {}
        for k, v in pairs:
            if k in value:
                raise StorageError('Duplicate private metadata field')
            value[k] = v
        return value
    try:
        return json.loads(data.decode('utf-8'), object_pairs_hook=strict,
            parse_constant=lambda _: (_ for _ in ()).throw(StorageError('Invalid private metadata number')))
    except (ValueError, UnicodeError, RecursionError):
        raise StorageError('Invalid private metadata') from None


def _source(source):
    return {'source_id': source.source_id, 'role': source.role.value, 'text': source.text,
            'origin': source.origin, 'original_hash': source.original_hash, 'content_hash': source.content_hash}


def _restore_source(value):
    text = value['text']
    if validated_text(text, allow_empty=True) != text or text_fingerprint(text) != value['content_hash']:
        raise StorageError('Frozen material fingerprint mismatch')
    fingerprint(value['original_hash'], optional=False)
    return MaterialSource(value['source_id'], MaterialRole(value['role']), text, value['original_hash'], value['origin'])


def _template(template):
    if template is None:
        return None
    return {'source_id': template.source.source_id, 'document_class': template.document_class,
            'packages': list(template.packages), 'slots': list(template.slots), 'prepared_text': template.prepared_text,
            'transformations': list(template.transformations), 'warnings': list(template.warnings),
            'custom_commands': list(template.custom_commands), 'transformation_version': TRANSFORMATION_VERSION,
            'prepared_hash': template.prepared_hash}


def snapshot_bytes(snapshot: ApplicationInputSnapshot) -> bytes:
    """Retain selected normalised/prepared content, never original source paths or credentials."""
    value = {'version': FORMAT_VERSION, 'application_id': snapshot.application_id, 'storage_key': snapshot.storage_key,
        'operation': snapshot.operation.value, 'materials': [_source(s) for s in snapshot.materials.sources],
        'prompts': [{'stage': p.contract.stage, 'contract_version': p.contract.version, 'source': _source(p.source),
                     'instructions': p.instructions, 'instruction_hash': p.instruction_hash} for p in snapshot.prompts],
        'cv': _template(snapshot.cv), 'cover_template': _template(snapshot.cover_template),
        'annotated_letter': _template(snapshot.annotated_letter), 'vacancy_json': snapshot.vacancy_json,
        'vacancy_hash': snapshot.vacancy_hash, 'matching_json': snapshot.matching_json,
        'matching_status': snapshot.matching_status, 'configuration': {'model': snapshot.configuration.model,
            'provider': snapshot.configuration.provider, 'settings': asdict(snapshot.configuration.settings),
            'connection': asdict(snapshot.configuration.connection), 'configuration_hash': snapshot.configuration.configuration_hash},
        'provenance': snapshot.provenance_manifest}
    data = _json_bytes(value)
    if len(data) > MAX_SNAPSHOT_BYTES:
        raise StorageError('Frozen execution snapshot exceeds the storage limit')
    return data


def restore_snapshot(data: bytes, expected_hash: str, expected_provenance: dict) -> ApplicationInputSnapshot:
    if len(data) > MAX_SNAPSHOT_BYTES or digest(data) != expected_hash:
        raise StorageError('Frozen execution snapshot is missing or corrupted')
    value = _json(data)
    try:
        if value['version'] != FORMAT_VERSION:
            raise StorageError('Unsupported frozen execution snapshot version')
        sources = tuple(_restore_source(s) for s in value['materials'])
        by_id = {s.source_id: s for s in sources}
        if len(by_id) != len(sources):
            raise StorageError('Duplicate frozen material identity')
        def template(key):
            t = value[key]
            if t is None:
                return None
            if t['transformation_version'] != TRANSFORMATION_VERSION or text_fingerprint(t['prepared_text']) != t['prepared_hash']:
                raise StorageError('Unsupported or corrupted prepared template')
            return ApplicationTemplateSnapshot(by_id[t['source_id']], t['document_class'], tuple(t['packages']),
                tuple(t['slots']), t['prepared_text'], tuple(t['transformations']), tuple(t['warnings']), tuple(t['custom_commands']))
        prompts = []
        for p in value['prompts']:
            contract = PROMPT_CONTRACTS[p['stage']]
            if p['contract_version'] != contract.version or text_fingerprint(p['instructions']) != p['instruction_hash']:
                raise StorageError('Unsupported or corrupted frozen prompt')
            prompts.append(ApplicationPromptSnapshot(contract, _restore_source(p['source']), p['instructions']))
        config = value['configuration']
        configuration = ApplicationGenerationConfigSnapshot(config['model'], AIRequestSettings(**config['settings']),
            OpenAIConnectionSettings(**config['connection']), config['provider'])
        if configuration.configuration_hash != config['configuration_hash']:
            raise StorageError('Frozen configuration fingerprint mismatch')
        snapshot = ApplicationInputSnapshot(value['application_id'], value['storage_key'], ApplicationOperation(value['operation']),
            ApplicationMaterialSnapshot(sources), tuple(prompts), template('cv'), template('cover_template'),
            template('annotated_letter'), value['vacancy_json'], value['vacancy_hash'], value['matching_json'],
            value['matching_status'], configuration)
        if snapshot.provenance_manifest != expected_provenance or value['provenance'] != expected_provenance:
            raise StorageError('Frozen snapshot disagrees with canonical provenance')
        # Reject unrecognised fields and non-canonical representations.
        if snapshot_bytes(snapshot) != data:
            raise StorageError('Frozen snapshot representation is incompatible')
        return snapshot
    except (KeyError, TypeError, ValueError, ApplicationError, AttributeError) as exc:
        if isinstance(exc, StorageError):
            raise
        raise StorageError('Invalid frozen execution snapshot') from None


def _name(value):
    if (not isinstance(value, str) or not _NAME.fullmatch(value) or _RESERVED.match(value) or
            value in {'.', '..'} or value.rstrip(' .') != value or len(value) > 80):
        raise StorageError('Unsafe managed file name')
    return value


def _path_check(path: Path, *, directory=None, missing=False):
    """Reject links/reparse points in every component and case aliases of existing children."""
    if len(str(path).encode('utf-16-le')) // 2 > MAX_WINDOWS_PATH_UNITS:
        raise StorageError('Managed path exceeds the supported Windows path limit')
    try:
        for part in reversed((path, *path.parents)):
            if part == part.parent:
                continue
            try:
                info = part.lstat()
            except FileNotFoundError:
                if missing:
                    continue
                raise
            if stat.S_ISLNK(info.st_mode) or getattr(info, 'st_file_attributes', 0) & 0x400:
                raise StorageError('Linked or reparse-point managed path is not allowed')
            want_dir = directory if part == path else True
            if want_dir is True and not stat.S_ISDIR(info.st_mode) or want_dir is False and not stat.S_ISREG(info.st_mode):
                raise StorageError('Unexpected managed file type')
        # Windows resolve detects junction/alias variants; explicit case checks at managed children below.
        if os.path.normcase(str(path.resolve())) != os.path.normcase(str(path.absolute())):
            raise StorageError('Managed path aliases another location')
    except (OSError, RuntimeError, UnicodeError) as exc:
        raise StorageError('Managed path is unavailable') from None


def _child(parent, name):
    name = _name(name)
    if parent.exists():
        _path_check(parent, directory=True)
        try:
            if any(p.name.casefold() == name.casefold() and p.name != name for p in parent.iterdir()):
                raise StorageError('Case-insensitive managed path collision')
        except OSError:
            raise StorageError('Cannot inspect managed folder') from None
    path = parent / name
    _path_check(path, missing=True)
    return path


def _read(path, limit):
    _path_check(path, directory=False)
    try:
        with path.open('rb') as stream:
            info = os.fstat(stream.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_size > limit:
                raise StorageError('Managed file exceeds its limit or is not regular')
            data = stream.read(limit + 1)
            if len(data) > limit:
                raise StorageError('Managed file exceeds its limit')
            return data
    except OSError:
        raise StorageError('Managed file cannot be read') from None


def _exclusive_write(path, data):
    _path_check(path, missing=True)
    _path_check(path.parent, directory=True)
    try:
        # Exclusive open prevents accidental replacement; no user-controlled destination.
        with os.fdopen(os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY | getattr(os, 'O_BINARY', 0), 0o600), 'wb') as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
    except OSError:
        raise StorageError('Exclusive managed file write failed') from None


def _publish(staging, final):
    for attempt in range(3):
        _path_check(staging, directory=False)
        _path_check(final, missing=True)
        try:
            # Windows rename is no-replace; POSIX hard-link has identical no-overwrite semantics.
            if os.name == 'nt':
                os.rename(staging, final)
            else:
                os.link(staging, final)
                staging.unlink()
            return
        except OSError as exc:
            if os.name == 'nt' and getattr(exc, 'winerror', None) in {32, 33} and attempt < 2:
                sleep(0.05 * (attempt + 1))
                continue
            raise StorageError('Managed publication conflict or unavailable destination') from None


def _write_atomic(path, data):
    staging = _child(path.parent, path.name + '.tmp')
    _exclusive_write(staging, data)
    _publish(staging, path)


@dataclass(frozen=True)
class RunFiles:
    directory: Path = field(repr=False)
    run_id: str
    root_hash: str

    def file(self, name):
        return _child(self.directory, name)

    def write_json(self, name, value):
        data = _json_bytes(value)
        if len(data) > MAX_METADATA_BYTES:
            raise StorageError('Managed metadata exceeds its limit')
        _write_atomic(self.file(name), data)

    def read_json(self, name):
        return _json(_read(self.file(name), MAX_METADATA_BYTES))

    def publish_snapshot(self, plan, parent_run_id, data, snapshot_hash):
        _write_atomic(self.file('inputs.json'), data)
        if digest(_read(self.file('inputs.json'), MAX_SNAPSHOT_BYTES)) != snapshot_hash:
            raise StorageError('Frozen snapshot verification failed')
        self.write_json('manifest.json', {'version': FORMAT_VERSION, 'application_id': plan.snapshot.application_id,
            'storage_key': plan.snapshot.storage_key, 'run_id': self.run_id, 'parent_run_id': parent_run_id,
            'storage_root_hash': self.root_hash,
            'plan_id': plan.plan_id, 'plan_hash': plan.plan_hash, 'operation': plan.snapshot.operation.value,
            'snapshot_id': snapshot_hash, 'snapshot_hash': snapshot_hash, 'input_file': 'inputs.json', 'input_bytes': len(data),
            'stages': [row.manifest() for row in plan.stages], 'created_at': now()})

    def restore(self, run):
        meta = json.loads(run.plan_json)['data']
        if meta.get('storage_root_hash') != self.root_hash:
            raise StorageError('Canonical run belongs to a different managed storage root')
        if text_fingerprint(canonical_json({k: v for k, v in meta.items() if k not in {'plan_hash', 'snapshot_hash'}})) != meta['plan_hash']:
            raise StorageError('Canonical execution plan fingerprint mismatch')
        manifest = self.read_json('manifest.json')
        expected = {'version': FORMAT_VERSION, 'application_id': run.application_id, 'storage_key': meta['inputs']['storage_key'],
            'storage_root_hash': self.root_hash,
            'run_id': run.id, 'parent_run_id': run.parent_run_id, 'plan_id': meta['plan_id'], 'plan_hash': meta['plan_hash'],
            'operation': run.mode.value, 'snapshot_id': meta['snapshot_hash'], 'snapshot_hash': meta['snapshot_hash'],
            'input_file': 'inputs.json', 'stages': meta['stages']}
        if set(manifest) != set(expected) | {'input_bytes', 'created_at'} or any(manifest.get(k) != v for k, v in expected.items()):
            raise StorageError('Run manifest disagrees with canonical record')
        data = _read(self.file('inputs.json'), MAX_SNAPSHOT_BYTES)
        if manifest.get('input_bytes') != len(data):
            raise StorageError('Frozen snapshot size mismatch')
        return restore_snapshot(data, meta['snapshot_hash'], meta['inputs'])

    def artifact_names(self, stage):
        if not _STAGE.fullmatch(stage):
            raise StorageError('Unknown generation stage')
        extension = 'json' if PROMPT_CONTRACTS[stage].output.value == 'json_object' else 'tex'
        return f'{stage}.{extension}', f'{stage}.stage', f'{stage}.intent.json'

    def stage_artifact(self, artifact, attempt_id):
        final, staging, intent = self.artifact_names(artifact.stage)
        data = artifact.content.encode('utf-8')
        if len(data) > MAX_ARTIFACT_BYTES or text_fingerprint(artifact.content) != artifact.output_hash:
            raise StorageError('Invalid validated artifact bytes')
        _exclusive_write(self.file(staging), data)
        if _read(self.file(staging), MAX_ARTIFACT_BYTES) != data:
            raise StorageError('Artifact staging verification failed')
        self.write_json(intent, {'version': FORMAT_VERSION, 'run_id': self.run_id, 'attempt_id': attempt_id,
            'artifact': artifact.manifest(), 'dependency_json': artifact.dependency_json, 'findings': list(artifact.findings),
            'filename': final, 'staging': staging, 'size': len(data), 'byte_hash': digest(data)})
        return final, staging

    def load_artifact(self, run, attempt, *, staging=False):
        final, staged, intent_name = self.artifact_names(attempt.stage)
        intent = self.read_json(intent_name)
        if (intent.get('version') != FORMAT_VERSION or intent.get('run_id') != run.id or
                intent.get('attempt_id') != attempt.id or intent.get('filename') != final or intent.get('staging') != staged):
            raise StorageError('Artifact publication metadata disagrees with canonical stage')
        data = _read(self.file(staged if staging else final), MAX_ARTIFACT_BYTES)
        if digest(data) != intent.get('byte_hash') or len(data) != intent.get('size'):
            raise StorageError('Managed artifact is corrupted or modified')
        meta = intent['artifact']
        plan = json.loads(run.plan_json)['data']
        planned = next((p for p in plan['stages'] if p['stage'] == attempt.stage), None)
        content = data.decode('utf-8')
        artifact = ApplicationStageArtifact(stage=attempt.stage, artifact_id=meta['artifact_id'], content=content,
            output_hash=meta['output_hash'], contract_version=meta['contract_version'], application_id=run.application_id,
            execution_id=run.id, plan_hash=plan['plan_hash'], action=StageAction(meta['action']),
            response_hash=meta['response_contract_hash'], input_hash=meta['input_hash'], dependency_json=intent['dependency_json'],
            findings=tuple(intent['findings']), response_contract_version=meta['response_contract_version'], fallback_version=meta['fallback_version'])
        if (artifact.manifest() != meta or artifact.input_hash != attempt.input_hash or
                planned is None or planned['action'] != artifact.action.value or
                artifact.response_contract_version != RESPONSE_CONTRACT_VERSION or
                artifact.response_hash != response_contract_hash(attempt.stage) or
                artifact.response_hash != planned['response_contract_hash'] or
                artifact.fallback_version != (FALLBACK_VERSION if artifact.action is StageAction.LOCAL_FALLBACK else None) or
                text_fingerprint(artifact.dependency_json) != artifact.input_hash or artifact.contract_version != attempt.contract_version or
                json.loads(artifact.dependency_json) != json.loads(attempt.dependencies_json)['data'] or
                (attempt.output_hash is not None and (attempt.output_hash != artifact.output_hash or attempt.artifact_ref != f'{run.id}/{final}'))):
            raise StorageError('Artifact lineage or dependency fingerprint mismatch')
        return artifact


class ApplicationArtifactStore:
    def __init__(self, root: Path, *, binding=None):
        self.root = Path(root).absolute()
        self.binding = binding
        if binding is None:
            _path_check(self.root, directory=True, missing=True)
        # Verified relocation preserves the logical origin of immutable records.
        self.root_hash = (binding.logical_root_hash if binding else None) or text_fingerprint(os.path.normcase(str(self.root)))

    def application_directory(self, application, *, create=False):
        if not _KEY.fullmatch(application.storage_key):
            raise StorageError('Invalid application storage identity')
        if self.binding is not None:
            return self._bound_directory(application, create=create)
        planned = plan_application_paths(self.root, application, '0'*36).application_directory
        if self.root.exists():
            _path_check(self.root, directory=True)
            matches = [p for p in self.root.iterdir() if p.name.casefold() == application.storage_key.casefold() or
                       p.name.casefold().startswith(application.storage_key.casefold() + '_')]
            if len(matches) > 1:
                raise StorageError('Conflicting application storage identities')
            if matches:
                directory = matches[0]
                if not directory.name.startswith(application.storage_key):
                    raise StorageError('Case-insensitive application storage identity conflict')
                _path_check(directory, directory=True)
                marker = _json(_read(_child(directory, 'identity.json'), MAX_METADATA_BYTES))
                if marker != {'version': FORMAT_VERSION, 'application_id': application.id, 'storage_key': application.storage_key}:
                    raise StorageError('Unmanaged application folder or conflicting identity')
                return directory
        if not create:
            return planned
        try:
            self.root.mkdir(parents=True, exist_ok=True)
            _path_check(self.root, directory=True)
            planned.mkdir(mode=0o700)
            _write_atomic(_child(planned, 'identity.json'), _json_bytes({'version': FORMAT_VERSION,
                'application_id': application.id, 'storage_key': application.storage_key}))
            return planned
        except OSError:
            raise StorageError('Application storage folder could not be created exclusively') from None

    def _bound_directory(self, application, *, create):
        binding = self.binding
        if (application.id, application.storage_key) != (binding.application_id, binding.storage_key):
            raise StorageError('Application storage is bound to a different identity')
        # A preferred parent is an existing directory, not a relocation target.
        _path_check(self.root, directory=True)
        directory = self.root / binding.directory
        _path_check(directory, directory=True, missing=True)
        marker = {'version': FORMAT_VERSION, 'application_id': application.id, 'storage_key': application.storage_key}
        try:
            names = {p.name.casefold(): p.name for p in self.root.iterdir()}
            existing = names.get(binding.directory.casefold())
            if existing is not None:
                if existing != binding.directory or _json(_read(_child(directory, 'identity.json'), MAX_METADATA_BYTES)) != marker:
                    raise StorageError('Unmanaged application folder or conflicting identity')
                return directory
            if binding.requires_existing:
                raise StorageError('Original managed application folder is missing; recovery required')
            if not create:
                return directory
            directory.mkdir(mode=0o700)
        except OSError:
            raise StorageError('Application folder cannot be created exclusively') from None
        try:
            _write_atomic(_child(directory, 'identity.json'), _json_bytes(marker))
        except (OSError, StorageError):
            # Only remove our own empty failed creation and verified staging bytes.
            staging = directory / 'identity.json.tmp'
            try:
                if staging.is_file() and _read(staging, MAX_METADATA_BYTES) == _json_bytes(marker):
                    staging.unlink()
                directory.rmdir()
            except (OSError, StorageError):
                pass
            raise StorageError('Application ownership marker could not be written; retry from the existing record') from None
        return directory

    def run_files(self, application, run_id, *, create=False):
        if not _UUID.fullmatch(run_id):
            raise StorageError('Invalid durable run identity')
        directory = self.application_directory(application, create=create)
        runs = _child(directory, 'runs')
        run = _child(runs, run_id)
        if create:
            try:
                runs.mkdir(mode=0o700, exist_ok=True)
                _path_check(runs, directory=True)
                run.mkdir(mode=0o700)
            except OSError:
                raise StorageError('Run folder could not be created exclusively') from None
        _path_check(run, directory=True)
        return RunFiles(run, run_id, self.root_hash)

    @contextmanager
    def ownership(self, *, create=True) -> Iterator[bool]:
        """OS-released exclusive local lock. Inspection does not create lock files."""
        _path_check(self.root, directory=True, missing=self.binding is None)
        if create:
            self.root.mkdir(parents=True, exist_ok=True)
            _path_check(self.root, directory=True)
        if not self.root.exists():
            yield True
            return
        lock = _child(self.root, '.execution.lock')
        if not create and not lock.exists():
            yield True
            return
        _path_check(lock, directory=False, missing=create)
        flags = os.O_RDWR | getattr(os, 'O_BINARY', 0) | (os.O_CREAT if create else 0)
        try:
            handle = os.open(lock, flags, 0o600)
        except OSError:
            yield False
            return
        acquired = False
        try:
            if os.name == 'nt':
                import msvcrt
                try:
                    msvcrt.locking(handle, msvcrt.LK_NBLCK, 1)
                    acquired = True
                except OSError:
                    pass
            else:
                import fcntl
                try:
                    fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    acquired = True
                except OSError:
                    pass
            yield acquired
        finally:
            os.close(handle)
