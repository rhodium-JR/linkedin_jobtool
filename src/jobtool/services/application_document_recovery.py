"""Read-only interrupted document publication and orphan inventory."""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

from .application_artifacts import StorageError, _path_check, digest
from .application_documents import Integrity, read_regular, validate_document, limit_for
from .application_generation import PublicationStatus
from .applications import ApplicationError


@dataclass(frozen=True)
class PublicationFinding:
    document_id: int | None
    code: str
    relative_path: str | None = field(default=None, repr=False)


@dataclass(frozen=True)
class DocumentRecoveryReport:
    application_id: int
    active_owner: bool
    findings: tuple[PublicationFinding, ...]


class ApplicationDocumentRecovery:
    def __init__(self, documents):
        self.documents = documents

    def _pending(self, doc):
        try:
            final, staging = self.documents._paths(doc)
            matches = []
            for name, path in (('published_awaiting_settlement', final), ('verified_staging', staging)):
                if path.exists():
                    data = read_regular(path, limit_for(doc.file_format))
                    if digest(data) != doc.content_hash:
                        return 'conflicting_destination' if path == final else 'staging_fingerprint_mismatch'
                    validate_document(data, doc.file_format, doc.document_type)
                    matches.append(name)
            return matches[0] if matches else 'reservation_without_bytes'
        except (ApplicationError, OSError, ValueError):
            return 'unsafe_or_unsupported_path'

    def inspect(self, application_id):
        with self.documents.store.ownership(create=False) as acquired:
            findings = []
            history = self.documents.repository.document_history(application_id)
            known = set()
            for doc in history:
                if doc.publication_status is PublicationStatus.PENDING:
                    findings.append(PublicationFinding(doc.id, self._pending(doc)))
                else:
                    integrity = self.documents.inspect(application_id, doc.id).integrity
                    if integrity is not Integrity.VERIFIED:
                        findings.append(PublicationFinding(doc.id, integrity.value))
                try:
                    final, staging = self.documents._paths(doc)
                    known.update((final.name, staging.name))
                except ApplicationError:
                    pass
            try:
                folder = self.documents.folder(application_id, 'documents')
                if folder.exists():
                    for i, path in enumerate(folder.iterdir()):
                        if i >= 4096:
                            findings.append(PublicationFinding(None, 'inventory_limit'))
                            break
                        if path.name not in known:
                            try:
                                _path_check(path, directory=False)
                                code = 'unassociated_managed_file'
                            except StorageError:
                                code = 'unsafe_unassociated_path'
                            findings.append(PublicationFinding(None, code, path.name))
            except (ApplicationError, OSError):
                findings.append(PublicationFinding(None, 'managed_directory_conflict'))
            return DocumentRecoveryReport(application_id, not acquired, tuple(findings))

    def reconcile(self, application_id, document_id, *, confirmed=False, mark_failed=False):
        if confirmed is not True:
            raise ApplicationError('Explicit publication reconciliation is required')
        with self.documents.owned():
            doc = self.documents.repository.get_document(application_id, document_id)
            if doc.publication_status is not PublicationStatus.PENDING:
                return self.documents.inspect(application_id, document_id)
            state = self._pending(doc)
            if state in {'published_awaiting_settlement', 'verified_staging'}:
                self.documents._finish(doc)
            elif mark_failed is True and state == 'reservation_without_bytes':
                self.documents.repository.complete_publication(application_id, document_id, failed=True)
            # All ambiguous or conflicting bytes remain physically untouched.
            return self.documents.inspect(application_id, document_id)

    def storage_inventory(self):
        """Shallow backup inventory; no adoption based on a cosmetic label."""
        bound = self.documents.store.binding
        if bound is not None:
            try:
                directory = self.documents.folder(bound.application_id)
                code = 'owned_application_directory' if directory.is_dir() else 'associated_application_directory_missing'
            except (ApplicationError, OSError):
                code = 'unsafe_or_conflicting_directory'
            return (PublicationFinding(None, code, bound.directory),)
        records = self.documents.applications.list_summaries(include_archived=True)
        known = {}
        for record in records:
            # Summaries carry the canonical record identity, not file bodies.
            application = record.application
            known[application.storage_key] = application
        root = self.documents.store.root
        results = []
        if root.exists():
            _path_check(root, directory=True)
            for i, path in enumerate(root.iterdir()):
                if i >= 4096:
                    results.append(PublicationFinding(None, 'inventory_limit'))
                    break
                if path.name == '.execution.lock':
                    continue
                app = known.get(path.name.split('_', 1)[0])
                try:
                    _path_check(path, directory=True)
                    if app is None and (path / 'identity.json').is_file():
                        from .application_artifacts import _json, _read, MAX_METADATA_BYTES, ApplicationArtifactStore
                        from .application_folders import ApplicationFolders
                        marker = _json(_read(path / 'identity.json', MAX_METADATA_BYTES))
                        app = known.get(marker.get('storage_key'))
                        if app is not None:
                            folders = ApplicationFolders(self.documents.applications, self.documents.generation.configuration.root, root)
                            binding = folders.binding(app.id)
                            if binding and binding.root == root and binding.directory == path.name:
                                ApplicationArtifactStore(root, binding=binding).application_directory(app)
                                results.append(PublicationFinding(None, 'owned_application_directory', path.name))
                                continue
                    code = 'owned_application_directory' if app is not None and self.documents.store.application_directory(app) == path else 'orphaned_application_directory'
                except (ApplicationError, OSError):
                    code = 'unsafe_or_conflicting_directory'
                results.append(PublicationFinding(None, code, path.name))
        return tuple(results)
