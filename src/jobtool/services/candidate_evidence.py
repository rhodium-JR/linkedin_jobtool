"""Local, immutable matching evidence and privacy-safe provenance."""
from __future__ import annotations

from ..runtime_paths import resource_path
from dataclasses import dataclass, field
from enum import Enum
import hashlib
import json
from pathlib import Path
import re
import stat

from .matching import CandidateEvidenceProvenance, EvidenceSource


EVIDENCE_FINGERPRINT_VERSION = 1
# Guard against accidental selection of a binary or enormous document. Never truncate.
MAX_TEXT_BYTES = 1024 * 1024
LARGE_TEXT_CHARACTERS = 50_000


def canonical_json(value: object) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


def text_fingerprint(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def normalized_text(text: str) -> str:
    """Preserve all meaningful characters, including leading/trailing whitespace."""
    return text.replace("\r\n", "\n").replace("\r", "\n")


class SourceOrigin(str, Enum):
    LOCAL = "local"
    EXPLICIT = "explicit"
    EXAMPLE = "example"
    DISABLED = "disabled"


class EvidenceStatus(str, Enum):
    VALID = "valid"
    DISABLED = "disabled"
    MISSING = "missing"
    UNREADABLE = "unreadable"
    INVALID_ENCODING = "invalid_encoding"
    INVALID_CONTENT = "invalid_content"
    UNSUPPORTED_FORMAT = "unsupported_format"
    TOO_LARGE = "too_large"
    BUNDLED_EXAMPLE = "bundled_example"
    EXAMPLE_COPY = "example_copy"
    TEMPLATE = "template"


class CandidateEvidenceError(ValueError):
    """Sanitised local evidence failure; never includes source text or paths."""

    def __init__(self, source_id: str, status: EvidenceStatus, message: str):
        self.source_id = source_id
        self.status = status
        super().__init__(f"{source_id}: {message}")


def validate_matching_text(text: str, source_id: str) -> None:
    if not isinstance(text, str) or not any(char.isalnum() for char in text):
        raise CandidateEvidenceError(source_id, EvidenceStatus.INVALID_CONTENT, "No meaningful text found")
    if any(ord(char) < 32 and char not in "\t\n" for char in text):
        raise CandidateEvidenceError(source_id, EvidenceStatus.INVALID_CONTENT, "Text contains unsupported control characters")
    try:
        text.encode("utf-8")
    except UnicodeError:
        raise CandidateEvidenceError(source_id, EvidenceStatus.INVALID_ENCODING, "Text must be valid UTF-8") from None


def read_matching_text(path: Path, source_id: str, suffix: str) -> str:
    """Read one bounded UTF-8(-BOM) text file, preserving formatting."""
    if path.suffix.casefold() != suffix:
        raise CandidateEvidenceError(source_id, EvidenceStatus.UNSUPPORTED_FORMAT, f"Expected a {suffix} text file")
    try:
        if not stat.S_ISREG(path.stat().st_mode):
            raise CandidateEvidenceError(source_id, EvidenceStatus.UNREADABLE, "Expected a regular file")
        with path.open("rb") as stream:
            data = stream.read(MAX_TEXT_BYTES + 1)
    except FileNotFoundError:
        # A broken local symlink is an invalid configured file, rather than a fallback.
        try:
            path.lstat()
        except FileNotFoundError:
            raise CandidateEvidenceError(source_id, EvidenceStatus.MISSING, "File is missing") from None
        except OSError:
            pass
        raise CandidateEvidenceError(source_id, EvidenceStatus.UNREADABLE, "File cannot be read") from None
    except CandidateEvidenceError:
        raise
    except (OSError, ValueError):
        raise CandidateEvidenceError(source_id, EvidenceStatus.UNREADABLE, "File cannot be read") from None
    if len(data) > MAX_TEXT_BYTES:
        raise CandidateEvidenceError(source_id, EvidenceStatus.TOO_LARGE, "File exceeds the 1 MiB text limit")
    try:
        text = normalized_text(data.decode("utf-8-sig"))
    except UnicodeError:
        raise CandidateEvidenceError(source_id, EvidenceStatus.INVALID_ENCODING, "File must be valid UTF-8") from None
    validate_matching_text(text, source_id)
    return text


def configured_path(root: Path, explicit: Path | None, local: str,
                    example: str | None = None) -> tuple[Path, SourceOrigin]:
    """Fallback only when the default local entry genuinely does not exist."""
    if explicit is not None:
        try:
            return root / explicit.expanduser(), SourceOrigin.EXPLICIT
        except (RuntimeError, ValueError, OSError):
            raise CandidateEvidenceError("configuration", EvidenceStatus.UNREADABLE, "Configured path is invalid") from None
    local_path = root / local
    if example is not None:
        try:
            local_path.lstat()
        except FileNotFoundError:
            example_path = resource_path(root, example)
            try:
                example_path.lstat()
            except FileNotFoundError:
                pass
            except OSError:
                return example_path, SourceOrigin.EXAMPLE
            else:
                return example_path, SourceOrigin.EXAMPLE
        except OSError:
            pass
    return local_path, SourceOrigin.LOCAL


@dataclass(frozen=True)
class EvidenceOptions:
    candidate_profile: Path | None = field(default=None, repr=False)
    include_master_cv: bool = False
    master_cv: Path | None = field(default=None, repr=False)
    include_transferable_skills: bool = False
    transferable_skills: Path | None = field(default=None, repr=False)

    def __post_init__(self):
        for name in ("include_master_cv", "include_transferable_skills"):
            if type(getattr(self, name)) is not bool:
                raise ValueError(f"{name} must be Boolean")
        for name in ("candidate_profile", "master_cv", "transferable_skills"):
            value = getattr(self, name)
            if value is not None:
                if not isinstance(value, (str, Path)) or not str(value).strip():
                    raise ValueError(f"{name} must be a filesystem path")
                object.__setattr__(self, name, Path(value))


@dataclass(frozen=True)
class EvidenceSourceReport:
    source_id: str
    role: str
    status: EvidenceStatus
    origin: SourceOrigin
    message: str
    path: Path | None = field(default=None, repr=False)
    character_count: int | None = None
    warnings: tuple[str, ...] = ()

    def __post_init__(self):
        EvidenceSource(self.source_id, self.role, False)
        if not isinstance(self.status, EvidenceStatus) or not isinstance(self.origin, SourceOrigin):
            raise TypeError("Invalid evidence report status or origin")
        if not isinstance(self.message, str) or not self.message:
            raise ValueError("Evidence report requires a message")
        if self.path is not None and not isinstance(self.path, Path):
            raise TypeError("Evidence report path must be a Path")
        if self.character_count is not None and (type(self.character_count) is not int or self.character_count < 0):
            raise ValueError("Invalid evidence character count")
        if not isinstance(self.warnings, tuple) or any(not isinstance(item, str) for item in self.warnings):
            raise TypeError("Evidence warnings must be immutable text")

    @property
    def blocking(self) -> bool:
        return self.status not in {EvidenceStatus.VALID, EvidenceStatus.DISABLED}


@dataclass(frozen=True)
class EvidenceDocument:
    source_id: str
    role: str
    text: str = field(repr=False)
    content_fingerprint: str = field(init=False)

    def __post_init__(self):
        validate_matching_text(self.text, "candidate evidence")
        if (text_fingerprint(self.text.strip()) in {definition.bundled_digest for definition in (_PROFILE, _CV, _SKILLS)}
                or any(marker.search(self.text) for marker in _TEMPLATE_MARKERS)):
            raise CandidateEvidenceError("candidate evidence", EvidenceStatus.TEMPLATE,
                                         "Recognised example or marked template")
        digest = text_fingerprint(self.text)
        EvidenceSource(self.source_id, self.role, True, digest)
        object.__setattr__(self, "content_fingerprint", digest)

    def input_value(self) -> dict[str, str]:
        return {"source_id": self.source_id, "role": self.role, "text": self.text}


@dataclass(frozen=True)
class CandidateEvidenceSnapshot:
    documents: tuple[EvidenceDocument, ...] = field(repr=False)
    reports: tuple[EvidenceSourceReport, ...]
    provenance: CandidateEvidenceProvenance = field(init=False)

    def __post_init__(self):
        if (not isinstance(self.documents, tuple) or not self.documents
                or any(not isinstance(doc, EvidenceDocument) for doc in self.documents)):
            raise ValueError("An immutable collection of evidence documents is required")
        if not any(doc.source_id == "candidate_profile" and doc.role == "candidate_profile" for doc in self.documents):
            raise ValueError("Candidate profile evidence is required")
        if (not isinstance(self.reports, tuple) or any(not isinstance(report, EvidenceSourceReport) or report.blocking
                                                       or report.origin is SourceOrigin.EXAMPLE
                                                       for report in self.reports)):
            raise ValueError("Evidence reports must describe usable or disabled sources")
        included = {doc.source_id: doc.role for doc in self.documents}
        reported = {report.source_id: report.role for report in self.reports if report.status is EvidenceStatus.VALID}
        if included != reported or len({report.source_id for report in self.reports}) != len(self.reports):
            raise ValueError("Evidence documents and reports disagree")
        counts = {doc.source_id: len(doc.text) for doc in self.documents}
        if any(report.status is EvidenceStatus.VALID and report.character_count != counts[report.source_id]
               for report in self.reports):
            raise ValueError("Evidence character counts disagree")
        manifest = tuple(EvidenceSource(doc.source_id, doc.role, True, doc.content_fingerprint)
                         for doc in self.documents)
        manifest += tuple(EvidenceSource(report.source_id, report.role, False)
                          for report in self.reports if report.status is EvidenceStatus.DISABLED)
        fingerprint = text_fingerprint(canonical_json({"version": EVIDENCE_FINGERPRINT_VERSION,
                                                       "sources": self.input_values()}))
        object.__setattr__(self, "provenance", CandidateEvidenceProvenance(fingerprint, manifest))

    def input_values(self) -> list[dict[str, str]]:
        return [doc.input_value() for doc in self.documents]

    @property
    def source_count(self) -> int:
        return len(self.documents)

    @property
    def character_count(self) -> int:
        return sum(len(doc.text) for doc in self.documents)


@dataclass(frozen=True)
class CandidateEvidenceReadiness:
    reports: tuple[EvidenceSourceReport, ...]
    snapshot: CandidateEvidenceSnapshot | None = field(repr=False)

    @property
    def ready(self) -> bool:
        return self.snapshot is not None


@dataclass(frozen=True)
class _SourceDefinition:
    source_id: str
    role: str
    local: str
    example: str
    suffix: str
    bundled_digest: str


# Hashes of the shipped public examples, using stripped, LF-normalised UTF-8.
# Keep detection even if a working checkout's examples are missing or edited.
_PROFILE = _SourceDefinition("candidate_profile", "candidate_profile", "prompts/Candidate_Profile.txt",
                             "examples/prompts/Candidate_Profile.txt", ".txt",
                             "9da8de705420657a43b91df3f3b56703392e6184b3c6fe15d3d2f5ab29c9fead")
_CV = _SourceDefinition("master_cv", "master_cv", "My_Profile/Master_CV.tex",
                       "defaults/example_profile/Master_CV.tex", ".tex",
                       "f0ee583c711da08990ff3f54cfe150a091076e7ee4bebfc11a53112568064015")
_SKILLS = _SourceDefinition("transferable_skills", "transferable_skills", "My_Profile/Transferable_Skills_Evidence_Bank.txt",
                           "defaults/example_profile/Transferable_Skills_Evidence_Bank.txt", ".txt",
                           "f416d946f19da387f76da4cff82e5a2a794410e0e8cce1f84a9bdb32c61c6d12")
_TEMPLATE_MARKERS = (
    re.compile(r"(?im)^[ \t]*#*[ \t]*(?:candidate profile (?:template|\(template\))|template candidate profile|"
               r"fictional (?:example )?candidate profile|example (?:candidate )?profile)[ \t]*[:.]?[ \t]*$"),
    re.compile(r"(?i)fictional candidate profile for demonstration"),
    re.compile(r"(?i)the examples below reflect the fictional [^\n]+? profile"),
    re.compile(r"(?i)replace or complete this file with the candidate's factual"),
)
_EMAIL = re.compile(r"(?<![\w.+-])[\w.+-]{1,128}@[\w.-]{1,253}\.[A-Za-z]{2,63}")
_CONTACT_LABEL = re.compile(r"(?im)^[ \t]*(?:telephone|phone|mobile|home address|residential address)[ \t]*:[ \t]*\S")


class CandidateEvidenceService:
    def __init__(self, project_root: Path):
        self.project_root = Path(project_root)

    def inspect(self, options: EvidenceOptions = EvidenceOptions()) -> CandidateEvidenceReadiness:
        if not isinstance(options, EvidenceOptions):
            raise TypeError("Expected EvidenceOptions")
        reports = []
        documents = []
        for source, enabled, explicit in (
            (_PROFILE, True, options.candidate_profile),
            (_CV, options.include_master_cv, options.master_cv),
            (_SKILLS, options.include_transferable_skills, options.transferable_skills),
        ):
            report, document = self._inspect_source(source, enabled, explicit)
            reports.append(report)
            if document is not None:
                documents.append(document)
        reports = tuple(reports)
        snapshot = None if any(report.blocking for report in reports) else CandidateEvidenceSnapshot(tuple(documents), reports)
        return CandidateEvidenceReadiness(reports, snapshot)

    def load(self, options: EvidenceOptions = EvidenceOptions()) -> CandidateEvidenceSnapshot:
        readiness = self.inspect(options)
        if readiness.snapshot is None:
            problem = next(report for report in readiness.reports if report.blocking)
            raise CandidateEvidenceError(problem.source_id, problem.status, problem.message)
        return readiness.snapshot

    def _inspect_source(self, source: _SourceDefinition, enabled: bool, explicit: Path | None):
        if not enabled:
            return EvidenceSourceReport(source.source_id, source.role, EvidenceStatus.DISABLED,
                                        SourceOrigin.DISABLED, "Optional evidence disabled"), None
        path, origin = None, SourceOrigin.EXPLICIT if explicit is not None else SourceOrigin.LOCAL
        try:
            # Only the required profile has legacy example fallback; enabled supplementary
            # evidence must exist at its explicitly supplied or usual working location.
            path, origin = configured_path(self.project_root, explicit, source.local,
                                           source.example if source == _PROFILE else None)
            text = read_matching_text(path, source.source_id, source.suffix)
            status = self._example_status(source, path, origin, text)
            if status is not None:
                return EvidenceSourceReport(source.source_id, source.role, status, origin,
                                            "Recognised example or marked template. Supply actual evidence.",
                                            path, len(text)), None
            warnings = []
            if len(text) > LARGE_TEXT_CHARACTERS:
                warnings.append("Large evidence source. Review request size.")
            if _EMAIL.search(text):
                warnings.append("Possible email address in evidence. Review unnecessary contact details.")
            if _CONTACT_LABEL.search(text):
                warnings.append("Possible labelled personal contact details. Review before matching.")
            return EvidenceSourceReport(source.source_id, source.role, EvidenceStatus.VALID, origin,
                                        "Structurally valid configured evidence", path, len(text), tuple(warnings)), EvidenceDocument(
                                            source.source_id, source.role, text)
        except CandidateEvidenceError as exc:
            return EvidenceSourceReport(source.source_id, source.role, exc.status, origin,
                                        str(exc).split(": ", 1)[-1], path), None
        except (OSError, RuntimeError, ValueError):
            return EvidenceSourceReport(source.source_id, source.role, EvidenceStatus.UNREADABLE, origin,
                                        "Evidence source cannot be inspected", path), None

    def _example_status(self, source: _SourceDefinition, path: Path, origin: SourceOrigin, text: str):
        example = resource_path(self.project_root, source.example)
        resolved = path.resolve()
        if (origin is SourceOrigin.EXAMPLE or resolved == example.resolve()
                or resolved.is_relative_to(resource_path(self.project_root, "examples").resolve())
                or resolved.is_relative_to(resource_path(self.project_root, "defaults/example_profile").resolve())):
            return EvidenceStatus.BUNDLED_EXAMPLE
        digest = text_fingerprint(text.strip())
        if digest in {definition.bundled_digest for definition in (_PROFILE, _CV, _SKILLS)}:
            return EvidenceStatus.EXAMPLE_COPY
        try:
            reference = read_matching_text(example, source.source_id, source.suffix)
        except CandidateEvidenceError:
            reference = None
        if reference is not None and digest == text_fingerprint(reference.strip()):
            return EvidenceStatus.EXAMPLE_COPY
        if any(marker.search(text) for marker in _TEMPLATE_MARKERS):
            return EvidenceStatus.TEMPLATE
        return None
