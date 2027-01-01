"""Qt-independent document versions over the canonical ledger and private storage."""
from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
import json
import re
from uuid import uuid4

from .application_artifacts import (StorageError, _child, _path_check, _read, _exclusive_write,
    _publish, digest, MAX_ARTIFACT_BYTES)
from .application_checkpoints import verified_artifact, data_value
from .application_generation import (DocumentOrigin, DocumentRole, PublicationStatus, DocumentVersion,
    StageStatus, RunStatus, RUN_TERMINAL)
from .application_materials import validated_text
from .application_templates import _structure, without_comments
from .applications import ApplicationError, now

MAX_PDF_BYTES = 32 * 1024 * 1024
DOCUMENT_FORMAT = 1
STAGE_DOCUMENT = {
    'P04': ('cv', DocumentRole.DRAFT),
    'P07': ('cover_letter', DocumentRole.DRAFT),
    'P09': ('cover_letter', DocumentRole.REVISED),
    'P10': ('cover_letter', DocumentRole.FINALISED),
}


class Integrity(str, Enum):
    VERIFIED = 'verified'
    MISSING = 'missing'
    MODIFIED = 'modified'
    PENDING = 'pending'
    FAILED = 'failed'
    HISTORICAL = 'unverified_historical'
    UNSAFE = 'unsafe_or_conflicting'
    UNSUPPORTED = 'unsupported_provenance'


@dataclass(frozen=True)
class DocumentInspection:
    document: DocumentVersion
    integrity: Integrity
    findings: tuple[str, ...] = ()
    path: Path | None = field(default=None, repr=False)
    byte_count: int | None = None


@dataclass(frozen=True)
class DocumentRegistration:
    document: DocumentVersion
    created: bool
    inspection: DocumentInspection


@dataclass(frozen=True)
class PackageRegistration:
    run_id: str
    run_status: RunStatus
    documents: tuple[DocumentRegistration, ...]
    issues: tuple[str, ...]
    review_letter_id: int | None
    complete: bool


@dataclass(frozen=True)
class DocumentSelection:
    document: DocumentVersion
    latest_source_id: int | None
    pdf_matches_latest_source: bool | None
    submitted: bool


def limit_for(fmt):
    return MAX_PDF_BYTES if fmt == 'pdf' else MAX_ARTIFACT_BYTES


def read_regular(path, limit):
    # Reject aliases including hard links, which would let an unrelated name
    # mutate a supposedly immutable document. The shared store checks reparse points.
    _path_check(path, directory=False)
    try:
        if path.lstat().st_nlink != 1:
            raise StorageError('Document file has an unsupported hard-link alias')
    except OSError:
        raise StorageError('Document cannot be inspected') from None
    return _read(path, limit)


def validate_pdf(data):
    """Bounded structural validation, not a renderer or a malware scanner.

    Accept conventional cross-reference tables and cross-reference streams; reject
    truncated files, fabricated headers, invalid xref pointers and missing root/size.
    """
    if not re.match(rb'%PDF-(?:1\.[0-7]|2\.0)(?:\r\n|\n|\r)', data):
        raise ApplicationError('Invalid PDF header')
    end = re.search(rb'startxref\s+(\d{1,10})\s+%%EOF\s*\Z', data[-2048:])
    if end is None:
        raise ApplicationError('PDF cross-reference or end marker is missing')
    offset = int(end[1])
    if not 0 < offset < len(data):
        raise ApplicationError('Invalid PDF cross-reference offset')
    tail = data[offset:]
    if re.match(rb'xref\s+\d+\s+\d+\s+', tail):
        trailer = re.search(rb'trailer\s*<<(.*?)>>\s*startxref', tail, re.S)
        if trailer is None:
            raise ApplicationError('PDF trailer is missing')
        dictionary = trailer[1]
        # Verify the root object entry can be found for a conventional file.
        root = re.search(rb'/Root\s+(\d+)\s+(\d+)\s+R\b', dictionary)
        catalog = re.search(rb'(?m)^\s*' + root[1] + rb'\s+' + root[2] + rb'\s+obj\s*<<(.*?)>>', data, re.S) if root else None
        if catalog is None or not re.search(rb'/Type\s*/Catalog\b', catalog[1]) or not re.search(rb'/Pages\s+\d+\s+\d+\s+R\b', catalog[1]):
            raise ApplicationError('PDF catalog is missing')
    else:
        stream = re.match(rb'\d+\s+\d+\s+obj\s*<<(.*?)>>\s*stream(?:\r?\n|\r)', tail, re.S)
        if (stream is None or not re.search(rb'/Type\s*/XRef\b', stream[1]) or
                not re.search(rb'/W\s*\[\s*\d+\s+\d+\s+\d+\s*\]', stream[1]) or
                not re.search(rb'/Length\s+\d+\b', stream[1]) or b'endstream' not in tail):
            raise ApplicationError('Invalid PDF cross-reference structure')
        dictionary = stream[1]
    if not re.search(rb'/Root\s+\d+\s+\d+\s+R\b', dictionary) or not re.search(rb'/Size\s+[1-9]\d*\b', dictionary):
        raise ApplicationError('PDF root or object inventory is missing')


def validate_document(data, fmt, kind):
    if not isinstance(data, bytes) or not data or len(data) > limit_for(fmt):
        raise ApplicationError('Document is empty or exceeds its size limit')
    if fmt == 'pdf':
        validate_pdf(data)
        return ()
    if fmt == 'txt' and kind == 'cover_letter':
        try:
            validated_text(data.decode('utf-8-sig'))
        except (UnicodeError, ValueError):
            raise ApplicationError('Invalid historical text document') from None
        return ()
    if fmt != 'tex':
        raise ApplicationError('Unsupported document format')
    try:
        text = validated_text(data.decode('utf-8-sig'))
        clean, cls, begin, end = _structure(text)
        if cls not in ({'article'} if kind == 'cv' else {'article', 'letter'}) or not clean[begin.end():end.start()].strip():
            raise ApplicationError('Unsupported or empty application LaTeX document')
    except (UnicodeError, ValueError):
        raise ApplicationError('Invalid application LaTeX structure or encoding') from None
    findings = []
    body = clean[begin.end():end.start()]
    if re.search(r'\\AI\b', body):
        findings.append('visible_review_markers')
    if re.search(r'\\(?:textcolor\s*\{red\}|color\s*\{red\})', body):
        findings.append('possible_red_review_text')
    # Body comments can contain functional spacing or commented original CV text.
    # Preserve them and distinguish likely editorial directives from other comments.
    original = text[begin.end():end.start()]
    for line, stripped in zip(original.splitlines(), body.splitlines()):
        comment = line[len(stripped.rstrip()):] if line != stripped else ''
        if re.search(r'%\s*(?:TODO|FIXME|NOTE|please\b|change\b|add\b|remove\b|revise\b|clarify\b|rewrite\b|check\b|replace\b|\?)', comment, re.I):
            findings.append('possible_editorial_comments')
            break
    return tuple(findings)


def document_metadata(doc):
    try:
        value = json.loads(doc.metadata_json or '{}')
        return value['data'] if value.get('schema_version') == 1 and isinstance(value['data'], dict) else {}
    except (KeyError, TypeError, ValueError, AttributeError):
        return {}


class ApplicationDocuments:
    """The production-facing document service; use the shared generation owner."""
    def __init__(self, generation, *, fault=None):
        self.generation = generation
        self.repository = generation.repository
        self.applications = generation.applications
        self.store = generation.store
        self.fault = fault or (lambda boundary: None)

    @contextmanager
    def owned(self):
        with self.store.ownership() as acquired:
            if not acquired:
                raise StorageError('Managed application storage is busy')
            yield

    def folder(self, application_id, name=None, *, create=False):
        application = self.applications.get(application_id)
        directory = self.store.application_directory(application, create=create)
        if name is None:
            return directory
        if name not in {'documents', 'working', 'compilation'}:
            raise StorageError('Unsupported managed document folder')
        folder = _child(directory, name)
        if create:
            folder.mkdir(exist_ok=True)
        _path_check(folder, directory=True, missing=not create)
        return folder

    def _paths(self, doc):
        meta = document_metadata(doc)
        application = self.applications.get(doc.application_id)
        if (meta.get('document_storage_version') != DOCUMENT_FORMAT or meta.get('storage_key') != application.storage_key
                or meta.get('storage_root_hash') != self.store.root_hash):
            raise StorageError('Unsupported document storage identity')
        folder = self.folder(doc.application_id, 'documents')
        name = meta.get('filename')
        if not isinstance(name, str) or not re.fullmatch(r'(?:cv|cover_letter)-[0-9a-f]{32}\.(?:tex|pdf|txt)', name):
            raise StorageError('Unsafe document filename')
        path = _child(folder, name)
        reservations={path.relative_to(self.store.root).as_posix()}
        # A verified folder conversion preserves the original immutable reservation.
        binding=self.store.binding
        if binding and binding.legacy_directory:
            reservations.add(f"{binding.legacy_directory}/documents/{name}")
        if doc.file_path not in reservations or path.suffix != '.' + doc.file_format:
            raise StorageError('Managed document location conflicts with its reservation')
        return path, _child(folder, name + '.stage')

    def inspect(self, application_id, document_id):
        doc = self.repository.get_document(application_id, document_id)
        if doc.publication_status is PublicationStatus.FAILED:
            return DocumentInspection(doc, Integrity.FAILED)
        if doc.publication_status is PublicationStatus.PENDING:
            return DocumentInspection(doc, Integrity.PENDING)
        if doc.publication_status in {PublicationStatus.HISTORICAL, PublicationStatus.UNVERIFIED}:
            return DocumentInspection(doc, Integrity.HISTORICAL)
        if document_metadata(doc).get('document_storage_version') != DOCUMENT_FORMAT:
            return DocumentInspection(doc, Integrity.UNSUPPORTED)
        try:
            path, _ = self._paths(doc)
            if not path.exists():
                return DocumentInspection(doc, Integrity.MISSING)
            data = read_regular(path, limit_for(doc.file_format))
            if digest(data) != doc.content_hash:
                return DocumentInspection(doc, Integrity.MODIFIED)
            findings = validate_document(data, doc.file_format, doc.document_type)
            if doc.role == DocumentRole.FINALISED.value and doc.source_document_id is None:
                findings += ('legacy_finalisation_source_unassociated',)
            return DocumentInspection(doc, Integrity.VERIFIED, findings, path, len(data))
        except (ApplicationError, OSError, UnicodeError, ValueError):
            return DocumentInspection(doc, Integrity.UNSAFE)

    def capture(self, application_id, document_id, *, fmt=None):
        report = self.inspect(application_id, document_id)
        if report.integrity is not Integrity.VERIFIED or (fmt and report.document.file_format != fmt):
            raise ApplicationError('Select a verified managed document of the required format')
        data = read_regular(report.path, limit_for(report.document.file_format))
        if digest(data) != report.document.content_hash:
            raise ApplicationError('Document changed during inspection')
        return report.document, data

    def _finish(self, doc, data=None):
        final, staging = self._paths(doc)
        limit = limit_for(doc.file_format)
        if final.exists():
            if digest(read_regular(final, limit)) != doc.content_hash:
                raise StorageError('Conflicting destination; existing file preserved')
            if staging.exists() and digest(read_regular(staging, limit)) != doc.content_hash:
                raise StorageError('Conflicting staging file; manual review required')
        else:
            if not staging.exists():
                if data is None or digest(data) != doc.content_hash:
                    raise StorageError('No verified staged bytes')
                _exclusive_write(staging, data)
                self.fault('staged')
            staged = read_regular(staging, limit)
            if digest(staged) != doc.content_hash:
                raise StorageError('Staged content differs from reservation')
            validate_document(staged, doc.file_format, doc.document_type)
            _publish(staging, final)
            self.fault('published')
        actual = read_regular(final, limit)
        if digest(actual) != doc.content_hash:
            raise StorageError('Published content differs from reservation')
        validate_document(actual, doc.file_format, doc.document_type)
        self.fault('before_settlement')
        result = self.repository.complete_publication(doc.application_id, doc.id, content_hash=doc.content_hash)
        self.fault('settled')
        return result

    def _register(self, application_id, data, kind, fmt, origin, role, *, metadata=None,
                  parent_id=None, source_document_id=None, run_id=None, stage_id=None,
                  actual_created_at=None, historical_identity=None, existing=None):
        if kind not in {'cv', 'cover_letter'}:
            raise ApplicationError('Unsupported application document type')
        validate_document(data, fmt, kind)
        if existing is not None:
            if existing.content_hash != digest(data):
                raise StorageError('Retained document reservation has different content')
            doc = existing
        else:
            folder = self.folder(application_id, 'documents', create=True)
            name = f'{kind}-{uuid4().hex}.{fmt}'
            path = _child(folder, name)
            application = self.applications.get(application_id)
            before = self.repository.document_history(application_id) if historical_identity else ()
            doc = self.repository.register_document(application_id, document_type=kind,
                file_path=path.relative_to(self.store.root).as_posix(), origin=origin, role=role,
                file_format=fmt, content_hash=digest(data), parent_id=parent_id, source_document_id=source_document_id,
                run_id=run_id, stage_id=stage_id, actual_created_at=actual_created_at,
                metadata={**(metadata or {}), 'document_storage_version': DOCUMENT_FORMAT, 'filename': name,
                          'storage_key': application.storage_key, 'storage_root_hash': self.store.root_hash},
                historical_identity=historical_identity)
            existing = next((d for d in before if d.id == doc.id), None)
            self.fault('reserved')
        if doc.publication_status is PublicationStatus.PENDING:
            doc = self._finish(doc, data)
        return DocumentRegistration(doc, existing is None, self.inspect(application_id, doc.id))

    def register_generated(self, application_id, run_id, *, stages=None, restore_as_new=False):
        """Explicitly register verified selected outputs; never trust a filename."""
        if stages is not None and (not isinstance(stages, tuple) or not set(stages) <= STAGE_DOCUMENT.keys()):
            raise ApplicationError('Select supported document-producing stages')
        with self.owned():
            run = self.repository.get_run(run_id)
            if run.application_id != application_id or run.status not in RUN_TERMINAL:
                raise ApplicationError('Select an owned terminal generation run')
            application = self.applications.get(application_id)
            history = self.repository.document_history(application_id)
            registered, issues = [], []
            attempts = self.repository.stage_history(run_id)
            selected = set(stages) if stages is not None else set(STAGE_DOCUMENT)
            for attempt in attempts:
                if attempt.stage not in selected or attempt.status not in {StageStatus.SUCCEEDED, StageStatus.REUSED}:
                    continue
                try:
                    artifact = verified_artifact(self.repository, self.store, application, attempt)
                    origin_run = self.repository.get_run(artifact.execution_id)
                    original = next(s for s in self.repository.stage_history(origin_run.id)
                                    if s.stage == artifact.stage and s.status is StageStatus.SUCCEEDED and s.output_hash == artifact.output_hash)
                    kind, role = STAGE_DOCUMENT[attempt.stage]
                    existing = next((d for d in reversed(history) if document_metadata(d).get('artifact_id') == artifact.artifact_id), None)
                    source_id, parent = None, None
                    source_hash = None
                    if attempt.stage == 'P09':
                        initial = next((a['artifact_id'] for a in json.loads(artifact.dependency_json)['artifacts']
                                        if a['stage'] == 'P07'), None)
                        parents = (*history, *(r.document for r in registered))
                        initial_doc = next((d for d in reversed(parents) if document_metadata(d).get('artifact_id') == initial
                                            and d.publication_status is PublicationStatus.PUBLISHED), None)
                        parent = initial_doc.id if initial_doc else None
                    if attempt.stage == 'P10':
                        meta = data_value(origin_run.plan_json)
                        source_id = meta.get('annotated_document_id')
                        if source_id is not None:
                            source = self.repository.get_document(application_id, source_id)
                            if (source.content_hash != meta.get('annotated_document_hash') or source.role != DocumentRole.ANNOTATED.value
                                    or source.document_type != 'cover_letter' or source.file_format != 'tex'):
                                raise StorageError('P10 source provenance disagrees with document history')
                            parent = source_id
                            source_hash = source.content_hash
                    if restore_as_new:
                        if existing is None or self.inspect(application_id, existing.id).integrity is Integrity.VERIFIED:
                            raise ApplicationError('Recovery copy requires an unavailable or modified existing version')
                        parent, existing = existing.id, None
                    result = self._register(application_id, artifact.content.encode('utf-8'), kind, 'tex',
                        DocumentOrigin.AI, role, metadata={'artifact_id': artifact.artifact_id,
                            'artifact_input_hash': artifact.input_hash, 'response_contract_hash': artifact.response_hash,
                            'origin_stage': artifact.stage, 'registration_run_id': run.id,
                            'origin_run_incomplete': origin_run.status is not RunStatus.SUCCEEDED,
                            **({'source_hash': source_hash} if source_hash else {})},
                        run_id=origin_run.id, stage_id=original.id, actual_created_at=original.completed_at,
                        source_document_id=source_id, parent_id=parent, existing=existing)
                    registered.append(result)
                except (ApplicationError, OSError, ValueError, StopIteration):
                    issues.append(attempt.stage + ':registration_unavailable')
            for stage in (stages or ()):
                if not any(a.stage == stage and a.status in {StageStatus.SUCCEEDED, StageStatus.REUSED} for a in attempts):
                    issues.append(stage + ':no_verified_stage')
            views = {document_metadata(r.document).get('origin_stage'): r for r in registered
                     if r.inspection.integrity is Integrity.VERIFIED}
            target = {'full': 'P09', 'quick': 'P07', 'finalise': 'P10'}.get(run.mode.value)
            review = views.get(target)
            complete = run.status is RunStatus.SUCCEEDED and review is not None and (target == 'P10' or 'P04' in views)
            return PackageRegistration(run.id, run.status, tuple(registered), tuple(issues),
                                       review.document.id if review else None, complete)

    def approval_requirements(self, application_id, document_id):
        """Inspect the exact warning set shown before explicit approval."""
        report = self.inspect(application_id, document_id)
        findings = list(report.findings)
        if report.document.role == DocumentRole.ANNOTATED.value:
            findings.append('annotated_source')
        if report.document.origin == DocumentOrigin.COMPILED.value:
            source = self.inspect(application_id, report.document.source_document_id)
            if source.integrity is not Integrity.VERIFIED:
                findings.append('source_integrity_unverified')
            findings.extend(source.findings)
            if source.document.role == DocumentRole.ANNOTATED.value:
                findings.append('annotated_source')
            # Preserve actual compiler warnings in the approval history as well.
            findings.extend(document_metadata(report.document).get('warnings', ()))
        return report, tuple(dict.fromkeys(findings))

    def approve(self, application_id, document_id, *, confirmed=False,
                acknowledge_warnings=False, expected_warnings=None):
        if confirmed is not True:
            raise ApplicationError('Explicit document approval is required')
        with self.owned():
            report, findings = self.approval_requirements(application_id, document_id)
            if report.integrity is not Integrity.VERIFIED:
                raise ApplicationError('Only verified managed content can be approved')
            if expected_warnings is not None and tuple(expected_warnings) != findings:
                raise ApplicationError('Document approval warnings changed; inspect and confirm again')
            if findings and acknowledge_warnings is not True:
                raise ApplicationError('Review warnings require explicit acknowledgement')
            return self.repository.approve_document(application_id, document_id,
                review_warnings=findings)

    def list_versions(self, application_id):
        """Metadata only; no reads of document bodies or directory enumeration."""
        rows = self.repository.document_history(application_id)
        record = self.applications.get(application_id)
        submitted = {r['document_id'] for r in json.loads(record.submission_documents_json or '[]')}
        latest = {}
        for doc in rows:
            if doc.file_format == 'tex' and doc.publication_status is PublicationStatus.PUBLISHED:
                latest[doc.document_type] = doc.id
        return tuple(DocumentSelection(doc, latest.get(doc.document_type),
            (doc.source_document_id == latest.get(doc.document_type) if doc.source_document_id is not None and doc.file_format == 'pdf' else None),
            doc.id in submitted) for doc in rows)
