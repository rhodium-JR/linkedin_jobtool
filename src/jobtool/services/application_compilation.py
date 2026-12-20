"""Optional, deliberately restricted local pdfLaTeX compilation.

The local account and installed compiler/packages must be trusted. This is not
an OS filesystem sandbox. No shell expansion, asset discovery or package install.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
import os
import re
import shutil
import subprocess
import time
from uuid import uuid4

from .application_artifacts import _child, _path_check, _exclusive_write, _publish, _read, digest, StorageError
from .application_documents import validate_document, read_regular, MAX_PDF_BYTES
from .application_generation import DocumentOrigin, DocumentRole
from .application_templates import _structure, without_comments
from .applications import ApplicationError, now
from .candidate_evidence import canonical_json, text_fingerprint
from .contracts import TaskContext

# Intentionally conservative, self-contained application template subset.
PACKAGES = frozenset('geometry inputenc fontenc lmodern microtype xcolor color enumitem tabularx titlesec hyperref parskip babel array booktabs amsmath amssymb textcomp setspace fancyhdr ragged2e url multicol'.split())
ENVIRONMENTS = frozenset('document letter flushleft flushright center itemize enumerate description tabular tabularx multicol minipage quote quotation equation equation* align align*'.split())
COMMANDS = frozenset(('documentclass usepackage begin end newcommand definecolor hypersetup pagestyle thispagestyle '
    'setlist titleformat titlespacing titlerule section subsection subsubsection paragraph textbf textit textsl textsc '
    'textnormal textsf texttt emph underline textcolor color normalfont bfseries mdseries itshape slshape scshape '
    'rmfamily sffamily ttfamily tiny scriptsize footnotesize small normalsize large Large LARGE huge Huge '
    'noindent indent hfill vfill hspace vspace rule hrule quad qquad newline linebreak pagebreak newpage '
    'href url signature address date opening closing name today item label ref cents textdegree textmu '
    'textwidth linewidth columnwidth textheight baselineskip parindent parskip setlength addtolength '
    'centering raggedright raggedleft RaggedRight arraystretch tabcolsep tabularnewline multicolumn '
    'hline cline toprule midrule bottomrule frac sqrt SI times cdot pm leq geq alpha beta gamma delta '
    'Delta lambda mu pi sigma rho theta Phi Omega mathrm mathbf mathit mathsf text superscript '
    'textsuperscript textsubscript TeX LaTeX ldots dots enquote mbox makebox par smallskip medskip bigskip '
    'footnote footnotemark footnotetext fbox protect').split())
# Commands with unrestricted TeX expansion, file access or hooks are never permitted.
DECLARATION = re.compile(r'\\newcommand\s*\{\\([A-Za-z]+)\}\s*(?:\[[0-9]\]\s*)?\{')
CUSTOM_NAMES = frozenset('AI role resumeItem resumeSubheading resumeSubHeadingListStart resumeSubHeadingListEnd resumeItemListStart resumeItemListEnd'.split())
MAX_LOG_BYTES = 1024 * 1024
MAX_COMPILATION_BYTES = 64 * 1024 * 1024


def _windows_job(process):
    """Best-effort native containment of only our compiler and its descendants.

    The sandbox can prevent nested job assignment. In that case the caller
    still owns and stops the direct process; do not enumerate or kill other PIDs.
    """
    if os.name != 'nt' or not hasattr(process, '_handle'):
        return None
    import ctypes
    from ctypes import wintypes

    class Basic(ctypes.Structure):
        _fields_ = [('process_time', ctypes.c_longlong), ('job_time', ctypes.c_longlong),
                    ('flags', wintypes.DWORD), ('min_working_set', ctypes.c_size_t),
                    ('max_working_set', ctypes.c_size_t), ('active_process_limit', wintypes.DWORD),
                    ('affinity', ctypes.c_size_t), ('priority', wintypes.DWORD), ('scheduling', wintypes.DWORD)]

    class IO(ctypes.Structure):
        _fields_ = [(name, ctypes.c_ulonglong) for name in ('read_ops', 'write_ops', 'other_ops',
                    'read_bytes', 'write_bytes', 'other_bytes')]

    class Extended(ctypes.Structure):
        _fields_ = [('basic', Basic), ('io', IO), ('process_memory', ctypes.c_size_t),
                    ('job_memory', ctypes.c_size_t), ('peak_process', ctypes.c_size_t), ('peak_job', ctypes.c_size_t)]

    kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    kernel.CreateJobObjectW.argtypes = [wintypes.LPVOID, wintypes.LPCWSTR]
    kernel.CreateJobObjectW.restype = wintypes.HANDLE
    kernel.SetInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int, wintypes.LPVOID, wintypes.DWORD]
    kernel.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    job = kernel.CreateJobObjectW(None, None)
    if not job:
        return None
    limits = Extended()
    limits.basic.flags = 0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
    if not kernel.SetInformationJobObject(job, 9, ctypes.byref(limits), ctypes.sizeof(limits)) or not kernel.AssignProcessToJobObject(job, int(process._handle)):
        kernel.CloseHandle(job)
        return None
    return lambda: kernel.CloseHandle(job)


class CompilerState(str, Enum):
    NOT_CONFIGURED = 'not_configured'
    UNAVAILABLE = 'unavailable'
    DETECTED_UNVERIFIED = 'detected_execution_unverified'
    VERIFIED = 'available_for_operation'
    UNSUPPORTED = 'unsupported'


class CompilationState(str, Enum):
    SUCCEEDED = 'succeeded'
    WARNINGS = 'succeeded_with_warnings'
    UNAVAILABLE = 'compiler_unavailable'
    UNREVIEWED = 'safety_acknowledgement_required'
    UNSAFE = 'unsafe_or_unsupported_source'
    FAILURE = 'compiler_failure'
    TIMEOUT = 'timeout'
    CANCELLED = 'cancelled'
    MISSING_PDF = 'missing_pdf'
    INVALID_PDF = 'invalid_pdf'
    PUBLICATION_FAILED = 'publication_failed'


@dataclass(frozen=True)
class CompilerSettings:
    executable: Path | None = field(default=None, repr=False)
    timeout_seconds: int = 45
    passes: int = 1

    def __post_init__(self):
        if type(self.timeout_seconds) is not int or not 1 <= self.timeout_seconds <= 120 or type(self.passes) is not int or not 1 <= self.passes <= 2:
            raise ApplicationError('Compiler limits must be 1-120 seconds and 1-2 passes')
        if self.executable is not None:
            object.__setattr__(self, 'executable', Path(self.executable))

    @property
    def fingerprint(self):
        return text_fingerprint(canonical_json({'engine': 'miktex-pdflatex', 'executable_hash':
            text_fingerprint(os.path.normcase(str(self.executable.absolute()))) if self.executable else None,
            'timeout': self.timeout_seconds, 'passes': self.passes, 'policy': 1}))


@dataclass(frozen=True)
class CompilerReadiness:
    state: CompilerState
    executable: Path | None = field(default=None, repr=False)
    message: str = ''
    executable_hash: str | None = None


@dataclass(frozen=True)
class CompilationResult:
    state: CompilationState
    source_document_id: int
    source_hash: str | None
    compiler_identity: str
    settings_hash: str
    started_at: str
    completed_at: str
    exit_status: int | None = None
    findings: tuple[str, ...] = ()
    output_hash: str | None = None
    pdf_document_id: int | None = None


def inspect_source(data):
    """Static allowlist, not a proof of safety under TeX expansion."""
    validate_document(data, 'tex', 'cover_letter')
    text = data.decode('utf-8-sig')
    clean, cls, _, _ = _structure(text)
    if cls not in {'article', 'letter'} or '^^' in clean or '\x00' in clean:
        raise ApplicationError('Unsupported LaTeX syntax')
    # Disallow dynamic class, package, environment names and unusual options.
    declarations = re.findall(r'\\(?:documentclass|usepackage)\s*(?:\[([^\]]*)\]\s*)?\{([^{}]*)\}', clean)
    if len(declarations) != len(re.findall(r'\\(?:documentclass|usepackage)\b', clean)):
        raise ApplicationError('Unsupported class or package declaration')
    for opts, names in declarations:
        if not re.fullmatch(r'[A-Za-z0-9,= .+_-]*', opts) or not set(n.strip() for n in names.split(',')) <= PACKAGES | {'article', 'letter'}:
            raise ApplicationError('Unsupported package or package options')
    environment_names = re.findall(r'\\(?:begin|end)\s*\{([^{}]+)\}', clean)
    if not set(environment_names) <= ENVIRONMENTS or len(environment_names) != len(re.findall(r'\\(?:begin|end)\b', clean)):
        raise ApplicationError('Unsupported LaTeX environment')
    macros = DECLARATION.findall(clean)
    if len(macros) != len(set(macros)) or len(macros) != len(re.findall(r'\\newcommand\b', clean)):
        raise ApplicationError('Unsupported custom macro declaration')
    # Do not permit overwriting commands or creating arbitrary dynamic commands.
    if not set(macros) <= CUSTOM_NAMES:
        raise ApplicationError('Unsupported macro name')
    # All literal command tokens (including inside custom macro bodies) are inspected.
    for command in re.findall(r'\\([A-Za-z@]+|[^A-Za-z@\n])', clean):
        if command in COMMANDS or command in macros or command in '\\%&$#_{} ,;:!~^\'"=-/|()[]':
            continue
        raise ApplicationError('Unsupported LaTeX command or external dependency')
    # Only conventional hyperlinks are allowed; never embed file/launch actions.
    links = re.findall(r'\\href\s*\{([^{}]+)\}', clean)
    if len(links) != len(re.findall(r'\\href\b', clean)) or any(not re.match(r'^(?:https?://|mailto:)', link) or '\\' in link for link in links):
        raise ApplicationError('Unsupported hyperlink target')
    return ()


def controlled_environment(executable, directory):
    # No inherited AI key, proxy, TEXINPUTS, shell startup or compiler config overrides.
    keys = ('SYSTEMROOT', 'WINDIR', 'SYSTEMDRIVE', 'COMSPEC', 'USERPROFILE', 'LOCALAPPDATA', 'APPDATA',
            'PROGRAMDATA', 'PROGRAMFILES', 'PROGRAMFILES(X86)', 'COMMONPROGRAMFILES', 'HOME', 'LANG')
    env = {key: os.environ[key] for key in keys if key in os.environ}
    system = Path(env.get('SYSTEMROOT', 'C:/Windows')) / 'System32'
    env.update({'PATH': os.pathsep.join((str(executable.parent), str(system))), 'TEMP': str(directory),
                'TMP': str(directory), 'TMPDIR': str(directory), 'openin_any': 'p', 'openout_any': 'p'})
    return env


class ApplicationCompilation:
    def __init__(self, documents, *, popen=None):
        self.documents = documents
        self._popen = popen or subprocess.Popen
        self._verified = set()

    @staticmethod
    def discover():
        path = shutil.which('pdflatex')
        return CompilerReadiness(CompilerState.DETECTED_UNVERIFIED, Path(path), 'Compiler detected; execution unverified') if path else CompilerReadiness(CompilerState.NOT_CONFIGURED)

    def readiness(self, settings, *, source=None):
        path = settings.executable
        if path is None:
            return CompilerReadiness(CompilerState.NOT_CONFIGURED)
        if not path.is_absolute() or path.name.casefold() not in {'pdflatex.exe', 'pdflatex'}:
            return CompilerReadiness(CompilerState.UNSUPPORTED, message='Only directly configured pdfLaTeX is supported')
        try:
            # Installed TeX distributions may legitimately hard-link equivalent
            # executables. Unlike documents, this is a deliberately trusted binary.
            executable_hash = digest(_read(path, 64 * 1024 * 1024))
        except StorageError:
            return CompilerReadiness(CompilerState.UNAVAILABLE, message='Configured executable unavailable')
        if source is not None:
            try:
                inspect_source(source)
            except ApplicationError:
                return CompilerReadiness(CompilerState.UNSUPPORTED, message='Unsupported source requirements')
        state = CompilerState.VERIFIED if (settings.fingerprint, executable_hash) in self._verified else CompilerState.DETECTED_UNVERIFIED
        return CompilerReadiness(state, path, 'Execution verified in this service' if state is CompilerState.VERIFIED else 'Compiler execution unverified', executable_hash)

    @staticmethod
    def arguments(settings, directory):
        return [str(settings.executable), '--disable-installer', '--no-shell-escape', '--interaction=nonstopmode',
                '--halt-on-error', '--job-name=output', '--output-directory=' + str(directory), 'source.tex']

    @staticmethod
    def _stop(process):
        # Only the owned direct process; shell escape and package installation are disabled.
        try:
            process.terminate()
            process.wait(timeout=2)
        except subprocess.TimeoutExpired:
            process.kill()
            try:
                process.wait(timeout=2)
            except subprocess.TimeoutExpired:
                pass
        except OSError:
            pass

    @staticmethod
    def _bounded(directory):
        total = 0
        for i, path in enumerate(directory.iterdir()):
            if i >= 128:
                return False
            _path_check(path, directory=False)
            size = path.stat().st_size
            total += size
            if (path.suffix == '.log' and size > MAX_LOG_BYTES) or total > MAX_COMPILATION_BYTES:
                return False
        return True

    def compile(self, application_id, document_id, settings, *, acknowledged=False, context=TaskContext()):
        started = now()
        source_hash = None
        exit_code = None
        output_hash = None
        def result(state, findings=(), pdf=None):
            return CompilationResult(state, document_id, source_hash, 'miktex-pdflatex', settings.fingerprint,
                                     started, now(), exit_code, tuple(findings), output_hash, pdf)
        if acknowledged is not True:
            return result(CompilationState.UNREVIEWED)
        if context.cancellation_requested:
            return result(CompilationState.CANCELLED)
        with self.documents.owned():
            try:
                document, data = self.documents.capture(application_id, document_id, fmt='tex')
                source_hash = document.content_hash
                inspect_source(data)
            except (ApplicationError, UnicodeError, ValueError):
                return result(CompilationState.UNSAFE)
            readiness = self.readiness(settings)
            if readiness.state not in {CompilerState.DETECTED_UNVERIFIED, CompilerState.VERIFIED}:
                return result(CompilationState.UNAVAILABLE)
            folder = _child(self.documents.folder(application_id, 'compilation', create=True), uuid4().hex)
            folder.mkdir()
            _exclusive_write(_child(folder, 'source.tex'), data)
            output = _child(folder, 'output.pdf')
            deadline = time.monotonic() + settings.timeout_seconds
            warnings = []
            for index in range(settings.passes):
                if context.cancellation_requested:
                    return result(CompilationState.CANCELLED)
                try:
                    context.report_progress('latex_compilation', index, settings.passes)
                except Exception:
                    pass
                process = None
                close_job = None
                try:
                    process = self._popen(self.arguments(settings, folder), cwd=folder, env=controlled_environment(settings.executable, folder),
                        stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, shell=False,
                        creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
                    close_job = _windows_job(process)
                    if os.name == 'nt' and hasattr(process, '_handle') and close_job is None and process.poll() is None:
                        warnings.append('descendant_containment_unavailable')
                    while process.poll() is None:
                        if context.cancellation_requested:
                            self._stop(process)
                            return result(CompilationState.CANCELLED)
                        if time.monotonic() >= deadline:
                            self._stop(process)
                            return result(CompilationState.TIMEOUT)
                        if not self._bounded(folder):
                            self._stop(process)
                            return result(CompilationState.FAILURE, ('compilation_storage_limit',))
                        time.sleep(0.05)
                    exit_code = process.returncode
                except (OSError, ApplicationError, ValueError):
                    if process is not None and process.poll() is None:
                        self._stop(process)
                    return result(CompilationState.FAILURE, ('compiler_execution_failed',))
                finally:
                    if close_job is not None:
                        close_job()
                if context.cancellation_requested:
                    return result(CompilationState.CANCELLED)
                if exit_code != 0:
                    return result(CompilationState.FAILURE, ('compiler_nonzero_exit',))
                try:
                    if not self._bounded(folder):
                        return result(CompilationState.FAILURE, ('compilation_storage_limit',))
                    log = _child(folder, 'output.log')
                    if log.exists():
                        raw = read_regular(log, MAX_LOG_BYTES)
                        if re.search(rb'(?:LaTeX|Package [^\r\n]{1,80}) Warning:', raw):
                            warnings.append('latex_warning')
                        if b'Overfull ' in raw or b'Underfull ' in raw:
                            warnings.append('layout_warning')
                except (ApplicationError, OSError):
                    return result(CompilationState.FAILURE, ('compilation_diagnostics_unavailable',))
                if not output.exists():
                    return result(CompilationState.MISSING_PDF)
                try:
                    pdf = read_regular(output, MAX_PDF_BYTES)
                    validate_document(pdf, 'pdf', document.document_type)
                except (ApplicationError, OSError, ValueError):
                    return result(CompilationState.INVALID_PDF)
                if index + 1 < settings.passes:
                    # Preserve the previous intermediate but require fresh output
                    # on the following pass; never accept an earlier pass by accident.
                    _publish(output, _child(folder, f'pass-{index + 1}.pdf'))
            if self.readiness(settings).executable_hash != readiness.executable_hash:
                return result(CompilationState.FAILURE, ('compiler_identity_changed',))
            self._verified.add((settings.fingerprint, readiness.executable_hash))
            output_hash = digest(pdf)
            if context.cancellation_requested:
                return result(CompilationState.CANCELLED)
            try:
                registered = self.documents._register(application_id, pdf, document.document_type, 'pdf',
                    DocumentOrigin.COMPILED, DocumentRole.COMPILED, source_document_id=document.id, parent_id=document.id,
                    actual_created_at=now(), metadata={'source_hash': source_hash, 'compiler': 'miktex-pdflatex',
                        'settings_hash': settings.fingerprint, 'compilation_id': folder.name,
                        'compiler_executable_hash': readiness.executable_hash,
                        'warnings': tuple(dict.fromkeys(warnings)), 'passes': settings.passes})
                if registered.inspection.integrity.value != 'verified':
                    return result(CompilationState.PUBLICATION_FAILED)
            except (ApplicationError, OSError, ValueError):
                return result(CompilationState.PUBLICATION_FAILED)
            return result(CompilationState.WARNINGS if warnings else CompilationState.SUCCEEDED, tuple(dict.fromkeys(warnings)), registered.document.id)
