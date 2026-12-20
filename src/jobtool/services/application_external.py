"""Explicit, non-blocking local editor/viewer launch, with structured arguments."""
from dataclasses import dataclass, field
from pathlib import Path
import os
import subprocess

from .application_artifacts import _path_check, StorageError
from .application_documents import Integrity
from .applications import ApplicationError


@dataclass(frozen=True)
class EditorSettings:
    executable: Path | None = field(default=None, repr=False)
    arguments: tuple[str, ...] = field(default=('{file}',), repr=False)

    def __post_init__(self):
        if self.executable is not None:
            object.__setattr__(self, 'executable', Path(self.executable))
        if (not isinstance(self.arguments, tuple) or len(self.arguments) > 32 or
                any(not isinstance(a, str) or len(a) > 1024 or '\x00' in a for a in self.arguments)
                or self.arguments.count('{file}') != 1):
            raise ApplicationError('Configure a structured argument list containing one separate {file} argument')


@dataclass(frozen=True)
class LaunchResult:
    launched: bool
    code: str


class ApplicationExternalOpening:
    def __init__(self, documents, working_copies, *, popen=None, startfile=None):
        self.documents = documents
        self.working_copies = working_copies
        self.popen = popen or subprocess.Popen
        self.startfile = startfile or getattr(os, 'startfile', None)

    def _default(self, path, *, directory=False):
        try:
            _path_check(path, directory=directory)
            if self.startfile is None:
                return LaunchResult(False, 'system_association_unavailable')
            self.startfile(str(path))
            return LaunchResult(True, 'launch_requested')
        except (OSError, StorageError):
            return LaunchResult(False, 'launch_failed')

    def edit(self, application_id, working_id, settings=EditorSettings()):
        try:
            working = self.working_copies.inspect(application_id, working_id)
            if settings.executable is None:
                return self._default(working.path)
            executable = settings.executable
            if not executable.is_absolute() or (os.name == 'nt' and executable.suffix.casefold() != '.exe'):
                return LaunchResult(False, 'invalid_editor_executable')
            _path_check(executable, directory=False)
            args = [str(executable), *(str(working.path) if arg == '{file}' else arg for arg in settings.arguments)]
            self.popen(args, shell=False, cwd=working.path.parent, stdin=subprocess.DEVNULL,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            return LaunchResult(True, 'launch_requested')
        except (ApplicationError, OSError, ValueError):
            return LaunchResult(False, 'launch_failed')

    def open_pdf(self, application_id, document_id):
        report = self.documents.inspect(application_id, document_id)
        if report.integrity is not Integrity.VERIFIED or report.document.file_format != 'pdf':
            return LaunchResult(False, 'verified_pdf_required')
        return self._default(report.path)

    def open_application_folder(self, application_id):
        try:
            return self._default(self.documents.folder(application_id), directory=True)
        except ApplicationError:
            return LaunchResult(False, 'folder_unavailable')

    def open_document_folder(self, application_id, document_id):
        report = self.documents.inspect(application_id, document_id)
        if report.integrity is not Integrity.VERIFIED:
            return LaunchResult(False, 'verified_document_required')
        return self._default(report.path.parent, directory=True)
