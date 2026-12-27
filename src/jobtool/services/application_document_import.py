"""Deliberate external application document import and shallow inspection."""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
import os

from .application_artifacts import StorageError, digest, _path_check
from .application_documents import read_regular, validate_document, limit_for, document_metadata
from .application_generation import DocumentOrigin, DocumentRole
from .applications import ApplicationError


@dataclass(frozen=True)
class HistoricalCandidate:
    filename: str = field(repr=False)
    format: str
    status: str
    content_hash: str | None = None
    existing_ids: tuple[int, ...] = ()


class ApplicationDocumentImport:
    def __init__(self, documents):
        self.documents = documents

    def import_file(self, application_id, source, document_type, *, confirmed=False, actual_created_at=None):
        if confirmed is not True:
            raise ApplicationError('Explicit historical application association is required')
        path = Path(source).absolute()
        _path_check(path, directory=False)
        bound = self.documents.store.binding
        internal = path.is_relative_to(self.documents.store.root) if bound is None else any(
            (parent / 'identity.json').exists() for parent in path.parents)
        if internal:
            raise ApplicationError('Use managed document registration or recovery for internal files')
        fmt = path.suffix.lower().lstrip('.')
        if fmt not in {'tex', 'pdf', 'txt'}:
            raise ApplicationError('Unsupported historical document format')
        data = read_regular(path, limit_for(fmt))
        validate_document(data, fmt, document_type)
        # No private source filenames in metadata. The ledger anchors this
        # deliberately selected external location and item bytes atomically.
        identity = digest(os.path.normcase(str(path)).encode('utf-8'))
        with self.documents.owned():
            return self.documents._register(application_id, data, document_type, fmt, DocumentOrigin.IMPORTED,
                DocumentRole.IMPORTED, actual_created_at=actual_created_at,
                metadata={'import_source_hash': identity}, historical_identity=(identity, digest(data)))

    def inspect_folder(self, directory, *, application_id=None):
        directory = Path(directory).absolute()
        _path_check(directory, directory=True)
        history = self.documents.repository.document_history(application_id) if application_id is not None else ()
        seen = set()
        results = []
        for path in directory.iterdir():
            if len(results) >= 256:
                raise StorageError('Historical inspection exceeds the supported flat-folder limit')
            fmt = path.suffix.lower().lstrip('.')
            try:
                _path_check(path, directory=False)
                if fmt not in {'tex', 'pdf', 'txt'}:
                    results.append(HistoricalCandidate(path.name, fmt, 'unsupported'))
                    continue
                data = read_regular(path, limit_for(fmt))
                validate_document(data, fmt, 'cover_letter')
                content_hash = digest(data)
                matches = tuple(d.id for d in history if d.content_hash == content_hash)
                status = 'duplicate_content' if content_hash in seen else ('possible_registration' if matches else 'association_required')
                seen.add(content_hash)
                results.append(HistoricalCandidate(path.name, fmt, status, content_hash, matches))
            except (ApplicationError, UnicodeError, OSError, ValueError):
                results.append(HistoricalCandidate(path.name, fmt, 'unsafe_or_unsupported'))
        return tuple(results)
