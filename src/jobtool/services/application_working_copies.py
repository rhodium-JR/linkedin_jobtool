"""Private persistent working copies and canonical annotated-letter preparation."""
from __future__ import annotations

from dataclasses import dataclass, field, replace
from pathlib import Path
import re
from uuid import uuid4

from .application_artifacts import (StorageError, _child, _path_check, _read, _json, _json_bytes,
    _write_atomic, _exclusive_write, _publish, digest, MAX_METADATA_BYTES)
from .application_documents import ApplicationDocuments, validate_document, read_regular, document_metadata, Integrity
from .application_generation import DocumentOrigin, DocumentRole
from .application_config import ApplicationGenerationOptions, ApplicationOperation
from .application_materials import PreparationCheck, ReadinessStatus
from .applications import ApplicationError, now


@dataclass(frozen=True)
class WorkingCopy:
    application_id: int
    source_document_id: int
    source_hash: str
    document_type: str
    working_id: str
    created_at: str
    path: Path = field(repr=False)
    content_hash: str
    changed: bool


@dataclass(frozen=True)
class ManualRegistration:
    working: WorkingCopy
    document_id: int
    unchanged: bool
    registered: object | None = None


@dataclass(frozen=True)
class MainOutput:
    filename: str
    state: str
    working: WorkingCopy | None = None


@dataclass(frozen=True)
class FinalisationReview:
    source_document_id: int
    source_hash: str
    review: object = field(repr=False)

    @property
    def plan(self):
        return self.review.plan

    @property
    def logical_requests(self):
        return self.review.logical_requests


class ApplicationWorkingCopies:
    def __init__(self, documents: ApplicationDocuments):
        self.documents = documents

    def _folder(self, application_id, working_id, *, create=False):
        if not isinstance(working_id, str) or not re.fullmatch(r'[0-9a-f]{32}', working_id):
            raise StorageError('Invalid working-copy identity')
        folder = _child(self.documents.folder(application_id, 'working', create=create), working_id)
        if create:
            folder.mkdir()
        _path_check(folder, directory=True)
        return folder

    def create(self, application_id, document_id):
        with self.documents.owned():
            doc, data = self.documents.capture(application_id, document_id, fmt='tex')
            application = self.documents.applications.get(application_id)
            identity = uuid4().hex
            folder = self._folder(application_id, identity, create=True)
            meta = {'version': 1, 'application_id': application_id, 'storage_key': application.storage_key,
                    'root_hash': self.documents.store.root_hash, 'source_document_id': doc.id, 'source_hash': doc.content_hash,
                    'document_type': doc.document_type, 'working_id': identity, 'created_at': now()}
            filename = 'CV.tex' if doc.document_type == 'cv' else 'Cover_Letter.tex'
            meta['filename'] = filename
            _exclusive_write(_child(folder, filename), data)
            _write_atomic(_child(folder, 'identity.json'), _json_bytes(meta))
            return self.inspect(application_id, identity)

    def _main_candidates(self, application_id, kind):
        filename = 'CV.tex' if kind == 'cv' else 'Cover_Letter.tex'
        folder = self.documents.folder(application_id, 'working')
        if not folder.exists():return ()
        matches=[]
        for index, entry in enumerate(folder.iterdir()):
            if index>=256:raise StorageError('Working-copy inventory exceeds the supported limit')
            if not re.fullmatch(r'[0-9a-f]{32}',entry.name):continue
            meta=_json(_read(_child(entry,'identity.json'),MAX_METADATA_BYTES))
            if meta.get('main_output') is True and meta.get('filename')==filename and not _child(entry,filename).exists():
                matches.append((entry.name,meta))
        if len(matches)>1:raise StorageError('Conflicting main output associations')
        return tuple(matches)

    def main_copy(self, application_id, kind):
        """Resolve only an identity-linked main file, never adopt an arbitrary file."""
        filename = 'CV.tex' if kind == 'cv' else 'Cover_Letter.tex'
        path=_child(self.documents.folder(application_id),filename)
        matches=self._main_candidates(application_id,kind)
        if matches and path.exists():return self.inspect(application_id,matches[0][0])
        return None

    def publish_main(self, application_id, document_id, *, replace_existing=False):
        """Create an editable named copy, retaining any displaced edits in working history.

        Replacement is explicit and only possible for an identity-linked file.
        The previous bytes are moved without overwrite before publishing the new copy.
        """
        with self.documents.owned():
            doc,data=self.documents.capture(application_id,document_id,fmt='tex')
            if doc.document_type not in {'cv','cover_letter'}:
                raise ApplicationError('Only a CV or cover-letter version can become the main editable file')
            filename='CV.tex' if doc.document_type=='cv' else 'Cover_Letter.tex'
            target=_child(self.documents.folder(application_id),filename)
            active=self.main_copy(application_id,doc.document_type)
            if not target.exists():
                # Recover a missing main copy from its verified immutable source;
                # if publishing a newer version, archive the prior source first.
                pending=self._main_candidates(application_id,doc.document_type)
                if pending:
                    key,meta=pending[0]
                    prior,prior_bytes=self.documents.capture(application_id,meta['source_document_id'],fmt='tex')
                    if (meta.get('application_id')!=application_id or meta.get('root_hash')!=self.documents.store.root_hash
                            or meta.get('source_hash')!=prior.content_hash or prior.document_type!=doc.document_type):
                        raise StorageError('Missing main output identity conflicts with document history')
                    if prior.id==doc.id:
                        _write_atomic(target,data)
                        return MainOutput(filename,'ready',self.inspect(application_id,key))
                    _exclusive_write(_child(self._folder(application_id,key),filename),prior_bytes)
            if target.exists():
                if active and active.source_document_id==doc.id and not active.changed:
                    return MainOutput(filename,'ready',active)
                if not replace_existing or not active:
                    return MainOutput(filename,'preserved',active)
                # Preserve the exact existing bytes (even if not valid LaTeX).
                # An external editor must be closed before this deliberate action.
                read_regular(target,1024*1024)
                archived=_child(self._folder(application_id,active.working_id),filename)
                _publish(target,archived)
            application=self.documents.applications.get(application_id)
            identity=uuid4().hex;folder=self._folder(application_id,identity,create=True)
            meta={'version':1,'application_id':application_id,'storage_key':application.storage_key,
                  'root_hash':self.documents.store.root_hash,'source_document_id':doc.id,'source_hash':doc.content_hash,
                  'document_type':doc.document_type,'working_id':identity,'created_at':now(),
                  'filename':filename,'main_output':True}
            # Publish the association and file without overwrite. A failed
            # publication leaves the immutable source available for recovery.
            _write_atomic(_child(folder,'identity.json'),_json_bytes(meta))
            try:_write_atomic(target,data)
            except StorageError:
                # Retain this copy in its ordinary working folder, not as an
                # ambiguous alias to any pre-existing main file.
                _write_atomic(_child(folder,filename),data)
                raise
            return MainOutput(filename,'ready',self.inspect(application_id,identity))

    def _capture(self, application_id, working_id):
        folder = self._folder(application_id, working_id)
        meta = _json(_read(_child(folder, 'identity.json'), MAX_METADATA_BYTES))
        app = self.documents.applications.get(application_id)
        if (not isinstance(meta, dict) or meta.get('version') != 1 or meta.get('application_id') != application_id
                or meta.get('storage_key') != app.storage_key or meta.get('root_hash') != self.documents.store.root_hash
                or meta.get('working_id') != working_id or not isinstance(meta.get('created_at'), str)):
            raise StorageError('Working-copy identity conflicts with application')
        source = self.documents.repository.get_document(application_id, meta.get('source_document_id'))
        if (source.content_hash != meta.get('source_hash') or source.document_type != meta.get('document_type')
                or source.file_format != 'tex'):
            raise StorageError('Working-copy source provenance conflicts with canonical history')
        filename = meta.get('filename', 'edit.tex')
        expected = 'CV.tex' if source.document_type == 'cv' else 'Cover_Letter.tex'
        if filename not in {'edit.tex', expected}:
            raise StorageError('Working-copy filename conflicts with source type')
        path = _child(folder, filename)
        if meta.get('main_output') is True and not path.exists():
            if filename!=expected:raise StorageError('Invalid main output filename')
            path=_child(self.documents.folder(application_id),filename)
        data = read_regular(path, 1024 * 1024)
        content_hash = digest(data)
        return WorkingCopy(application_id, source.id, source.content_hash, source.document_type, working_id,
                           meta['created_at'], path, content_hash, content_hash != source.content_hash), data

    def inspect(self, application_id, working_id):
        return self._capture(application_id, working_id)[0]

    def list(self, application_id):
        folder = self.documents.folder(application_id, 'working')
        if not folder.exists():
            return ()
        result = []
        for index, path in enumerate(folder.iterdir()):
            if index >= 256:
                raise StorageError('Working-copy inventory exceeds the supported limit')
            if re.fullmatch(r'[0-9a-f]{32}', path.name):
                result.append(self.inspect(application_id, path.name))
        return tuple(result)

    def register(self, application_id, working_id, *, annotated=False):
        if type(annotated) is not bool:
            raise ApplicationError('Annotation selection must be explicit')
        with self.documents.owned():
            working, data = self._capture(application_id, working_id)
            if annotated and working.document_type != 'cover_letter':
                raise ApplicationError('Only cover letters can be registered as annotated P10 sources')
            if not working.changed:
                return ManualRegistration(working, working.source_document_id, True)
            role = DocumentRole.ANNOTATED if annotated else DocumentRole.EDITED
            validate_document(data, 'tex', working.document_type)
            existing = next((doc for doc in self.documents.repository.document_history(application_id)
                             if document_metadata(doc).get('working_id') == working_id and doc.content_hash == working.content_hash
                             and doc.role == role.value and doc.parent_id == working.source_document_id), None)
            result = self.documents._register(application_id, data, working.document_type, 'tex', DocumentOrigin.USER, role,
                metadata={'working_id': working_id, 'source_hash': working.source_hash},
                parent_id=working.source_document_id, source_document_id=working.source_document_id,
                actual_created_at=now(), existing=existing)
            return ManualRegistration(working, result.document.id, False, result)

    def finalisation_preflight(self, application_id, document_id, options=ApplicationGenerationOptions()):
        generation = self.documents.generation
        generation.engine._issue(None)
        doc, _ = self.documents.capture(application_id, document_id, fmt='tex')
        if doc.document_type != 'cover_letter' or doc.role != DocumentRole.ANNOTATED.value:
            raise ApplicationError('Select a registered annotated cover-letter version')
        report = self.documents.inspect(application_id, document_id)
        # Existing Phase 6C preparation validates annotations, template, exact
        # input roles and provider settings. No additional evidence is selected.
        materials = replace(options.materials, annotated_letter=report.path)
        options = replace(options, operation=ApplicationOperation.FINALISE, materials=materials, include_matching_advisory=False)
        review = generation.preflight(application_id, options)
        if review.plan:
            if review.plan.snapshot.annotated_letter.source.original_hash != doc.content_hash:
                generation.engine._issue(None)
                readiness = replace(review.readiness, checks=review.readiness.checks + (
                    PreparationCheck('annotated_document', ReadinessStatus.INVALID, 'Registered annotated content changed during preflight', True),))
                review = replace(review, readiness=readiness, plan=None)
            else:
                plan = replace(review.plan, annotated_document_id=doc.id, annotated_document_hash=doc.content_hash)
                generation.engine._issue(plan)
                review = replace(review, plan=plan)
        return FinalisationReview(doc.id, doc.content_hash, review)

    def authorise_finalisation(self, review, *, confirmed=False):
        return self.documents.generation.authorise(review.plan, confirmed=confirmed)

    def execute_finalisation(self, review, authorisation, *, use_confirmed_frozen=False, **kwargs):
        if review.plan is None:
            raise ApplicationError('A reviewed finalisation plan is required')
        report = self.documents.inspect(review.review.application_id, review.source_document_id)
        if report.integrity is not Integrity.VERIFIED and use_confirmed_frozen is not True:
            self.documents.generation.engine._issue(None)
            raise ApplicationError('Annotated source changed; review again or explicitly select confirmed frozen content')
        return self.documents.generation.execute(review.plan, authorisation, **kwargs)
