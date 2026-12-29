"""Bounded local application materials; role separation is explicit and immutable."""
from __future__ import annotations

from ..runtime_paths import resource_path
from dataclasses import dataclass, field, replace
from enum import Enum
import hashlib
from pathlib import Path
import re
import stat
from typing import Iterable

from .candidate_evidence import MAX_TEXT_BYTES, normalized_text, canonical_json, text_fingerprint


MAX_SELECTED_SOURCES = 64
MAX_DISCOVERED_LETTERS = 256
MAX_TOTAL_BYTES = 8 * MAX_TEXT_BYTES
LARGE_INPUT_CHARACTERS = 100_000
TEXT_SUFFIXES = frozenset({".txt", ".tex", ".md"})


class ApplicationPreparationError(ValueError):
    """Sanitised preparation error, without private text or absolute paths."""


class MaterialRole(str, Enum):
    MASTER_CV = "master_cv"
    SUPPLEMENTARY = "supplementary_factual"
    VETTED_LETTER = "vetted_factual_letter"
    STYLE = "historical_style"
    FEEDBACK = "feedback"
    GUIDANCE = "guidance"
    PREFERENCES = "candidate_preferences"
    TEMPLATE = "cover_template"
    ANNOTATED = "annotated_letter"
    PROMPT = "trusted_prompt"


class ReadinessStatus(str, Enum):
    READY = "ready"
    MISSING = "missing"
    INVALID = "invalid"
    OPTIONAL_ABSENT = "optional_absent"
    EMPTY = "empty"
    DISABLED = "disabled"
    WARNING = "warning"
    UNVERIFIED = "present_unverified"
    EXCLUDED = "excluded"


@dataclass(frozen=True)
class PreparationCheck:
    component: str
    status: ReadinessStatus
    message: str
    blocking: bool = False
    path: Path | None = field(default=None, repr=False)
    character_count: int | None = None


@dataclass(frozen=True)
class MaterialSource:
    source_id: str
    role: MaterialRole
    text: str = field(repr=False)
    original_hash: str
    origin: str
    path: Path | None = field(default=None, repr=False)
    content_hash: str = field(init=False)

    def __post_init__(self):
        object.__setattr__(self, "content_hash", text_fingerprint(self.text))

    def input_value(self) -> dict:
        return {"source_id": self.source_id, "role": self.role.value, "text": self.text}

    def manifest(self) -> dict:
        # No private filenames or raw content in database metadata.
        return {"source_id": self.source_id, "role": self.role.value, "origin": self.origin, "included": True,
                "original_hash": self.original_hash, "content_hash": self.content_hash}


class MaterialError(ApplicationPreparationError):
    def __init__(self, status: ReadinessStatus, message: str):
        super().__init__(message)
        self.status = status


def validated_text(text: str, *, allow_empty: bool = False) -> str:
    if not isinstance(text, str):
        raise MaterialError(ReadinessStatus.INVALID, "Expected text")
    value = normalized_text(text.removeprefix("\ufeff"))
    try:
        if len(value.encode("utf-8")) > MAX_TEXT_BYTES:
            raise MaterialError(ReadinessStatus.INVALID, "Text exceeds the 1 MiB source limit")
    except UnicodeError:
        raise MaterialError(ReadinessStatus.INVALID, "Expected valid UTF-8") from None
    if any(ord(c) < 32 and c not in "\t\n" or ord(c) == 127 for c in value):
        raise MaterialError(ReadinessStatus.INVALID, "Unsupported control characters")
    if not allow_empty and not any(c.isalnum() for c in value):
        raise MaterialError(ReadinessStatus.EMPTY, "No meaningful text")
    return value


def read_source(path: Path, source_id: str, role: MaterialRole, *, suffixes=TEXT_SUFFIXES,
                origin="local", allow_empty=False) -> MaterialSource:
    """Read at most 1 MiB plus one byte; preserve original and normalised hashes."""
    if path.suffix.casefold() not in suffixes:
        raise MaterialError(ReadinessStatus.INVALID, "Unsupported text file extension")
    try:
        if not stat.S_ISREG(path.stat().st_mode):
            raise MaterialError(ReadinessStatus.INVALID, "Expected a regular file")
        with path.open("rb") as stream:
            raw = stream.read(MAX_TEXT_BYTES + 1)
    except FileNotFoundError:
        try:
            path.lstat()
        except FileNotFoundError:
            raise MaterialError(ReadinessStatus.MISSING, "File is missing") from None
        except OSError:
            pass
        raise MaterialError(ReadinessStatus.INVALID, "File cannot be read") from None
    except MaterialError:
        raise
    except (OSError, ValueError):
        raise MaterialError(ReadinessStatus.INVALID, "File cannot be read") from None
    if len(raw) > MAX_TEXT_BYTES:
        raise MaterialError(ReadinessStatus.INVALID, "File exceeds the 1 MiB source limit")
    try:
        text = validated_text(raw.decode("utf-8-sig"), allow_empty=allow_empty)
    except UnicodeError:
        raise MaterialError(ReadinessStatus.INVALID, "File must be valid UTF-8") from None
    return MaterialSource(source_id, role, text, hashlib.sha256(raw).hexdigest(), origin, path)


# Fingerprints of public demonstration files (normalised and edge-stripped).
# These also catch a copy renamed or moved outside the bundled directories.
_EXAMPLE_HASHES = frozenset({
    "0cb1b90c07b5ac412fcbbe972930cd2f670d8ccd52380cb48a2f8fb2d9e44e35",
    "f440d07bd91f011fdb2bf762c9dad0a28b3bb4eef4a00d26860c5ee096cf6a78",
    "f0ee583c711da08990ff3f54cfe150a091076e7ee4bebfc11a53112568064015",
    "f416d946f19da387f76da4cff82e5a2a794410e0e8cce1f84a9bdb32c61c6d12",
    "b3b7dacc6fc44550619c1d96a4d3393247d23f36165405f71b3a159b325ddc35",
    "3df83fabd363a31eb230c13299171d8dc9d52a00d685a9766ac69b8ba0b1878f",
    "9da8de705420657a43b91df3f3b56703392e6184b3c6fe15d3d2f5ab29c9fead",
    "61f1c2225e98eed0a30d1adee5dbb6bb329ded16f2d3c90bdd238a2e621044e6",
})
_EXAMPLE_MARKER = re.compile(
    r"(?im)fictional (?:example |demonstration )?(?:candidate|cover letters?|profile)"
    r"|the examples below reflect the fictional|fictional.*for demonstration"
    r"|replace or complete this file with the candidate.s factual"
    r"|^[ \t#%]*(?:candidate profile|cover letter) (?:\(template\)|template|placeholder)[ \t]*[:.]?[ \t]*$"
)
_EXAMPLE_NAME = re.compile(r"(?i)(?:^|[_. -])(example|fictional|placeholder|template)(?:[_. -]|$)")
_FICTIONAL_NAME = re.compile(r"(?i)(?:^|[_. -])(example|fictional|placeholder)(?:[_. -]|$)")
_DRAFT_NAME = re.compile(r"(?i)(?:^|[_. -])(draft|initial|revised|for_your_review|generated|temp)(?:[_. -]|$)")


def reject_fictional(root: Path, source: MaterialSource) -> None:
    path = source.path
    if path is not None:
        try:
            resolved = path.resolve()
            if any(resolved.is_relative_to(resource_path(root, directory).resolve())
                   for directory in ("examples", "defaults/example_profile")):
                raise MaterialError(ReadinessStatus.INVALID, "Bundled fictional/example material is not eligible")
        except (OSError, RuntimeError):
            raise MaterialError(ReadinessStatus.INVALID, "Source path cannot be resolved") from None
        if (_FICTIONAL_NAME.search(path.stem) or
                (_EXAMPLE_NAME.search(path.stem) and source.role is not MaterialRole.TEMPLATE)):
            raise MaterialError(ReadinessStatus.INVALID, "Marked example or template is not eligible")
    if text_fingerprint(source.text.strip()) in _EXAMPLE_HASHES or _EXAMPLE_MARKER.search(source.text):
        raise MaterialError(ReadinessStatus.INVALID, "Recognised fictional example or placeholder is not eligible")


@dataclass(frozen=True)
class ApplicationMaterialOptions:
    master_cv: Path = Path("My_Profile/Master_CV.tex")
    include_transferable_skills: bool = False
    transferable_skills: Path = Path("My_Profile/Transferable_Skills_Evidence_Bank.txt")
    include_candidate_profile: bool = False
    candidate_profile: Path = Path("prompts/Candidate_Profile.txt")
    include_search_preferences: bool = False
    search_preferences: Path = Path("prompts/Search_Preferences.txt")
    supplementary_files: tuple[Path, ...] = ()
    vetted_factual_letters: tuple[Path, ...] = ()
    style_letters: tuple[Path, ...] = ()
    historical_directory: Path = Path("My_Profile/Previous_Cover_Letters")
    feedback: Path | None = Path("My_Profile/Feedback_Notes.txt")
    include_applicant_comments: bool = False
    applicant_comments: Path = Path("prompts/Applicant_comments.txt")
    guidance_file: Path | None = None
    guidance_text: str | None = field(default=None, repr=False)
    cover_template: Path = Path("My_Profile/Cover_Letter_Template.tex")
    annotated_letter: Path | None = None

    def __post_init__(self):
        for name in ("include_transferable_skills", "include_candidate_profile", "include_search_preferences",
                     "include_applicant_comments"):
            if type(getattr(self, name)) is not bool:
                raise ApplicationPreparationError("Material inclusion must be explicit")
        for name in ("master_cv", "transferable_skills", "historical_directory", "feedback",
                     "candidate_profile", "search_preferences", "applicant_comments",
                     "guidance_file", "cover_template", "annotated_letter"):
            value = getattr(self, name)
            if value is not None:
                if not isinstance(value, (str, Path)) or not str(value).strip():
                    raise ApplicationPreparationError("Invalid material path")
                object.__setattr__(self, name, Path(value))
            elif name in {"master_cv", "transferable_skills", "historical_directory", "cover_template",
                          "candidate_profile", "search_preferences", "applicant_comments"}:
                raise ApplicationPreparationError("Required material path is not configured")
        for name in ("supplementary_files", "vetted_factual_letters", "style_letters"):
            paths = getattr(self, name)
            if not isinstance(paths, tuple) or any(not isinstance(p, (str, Path)) or not str(p).strip() for p in paths):
                raise ApplicationPreparationError("Selected paths must be an immutable tuple")
            object.__setattr__(self, name, tuple(Path(p) for p in paths))
        if sum(len(getattr(self, name)) for name in ("supplementary_files", "vetted_factual_letters", "style_letters")) > MAX_SELECTED_SOURCES:
            raise ApplicationPreparationError("Too many selected materials")
        if sum((self.guidance_file is not None, self.guidance_text is not None, self.include_applicant_comments)) > 1:
            raise ApplicationPreparationError("Choose one applicant guidance source")
        if self.guidance_text is not None and not isinstance(self.guidance_text, str):
            raise ApplicationPreparationError("Applicant guidance must be text")


@dataclass(frozen=True)
class ApplicationMaterialSnapshot:
    sources: tuple[MaterialSource, ...] = field(repr=False)

    def for_roles(self, *roles: MaterialRole) -> tuple[MaterialSource, ...]:
        return tuple(source for source in self.sources if source.role in roles)

    def dimension_hash(self, *roles: MaterialRole) -> str:
        # Logical identities, roles and normalised hashes; no machine paths/timestamps.
        return text_fingerprint(canonical_json([
            {"source_id": s.source_id, "role": s.role.value, "content_hash": s.content_hash}
            for s in self.for_roles(*roles)]))

    @property
    def meaningful_feedback(self) -> bool:
        return bool(self.for_roles(MaterialRole.FEEDBACK))

    @property
    def character_count(self) -> int:
        return sum(len(s.text) for s in self.sources)


@dataclass(frozen=True)
class ApplicationMaterialReport:
    checks: tuple[PreparationCheck, ...]
    snapshot: ApplicationMaterialSnapshot = field(repr=False)

    @property
    def ready(self):
        return not any(c.blocking for c in self.checks)


class ApplicationMaterialService:
    def __init__(self, project_root: Path):
        self.root = Path(project_root)

    def inspect(self, options: ApplicationMaterialOptions = ApplicationMaterialOptions(), *,
                master=True, style=True, feedback=True, template=True, annotated=False,
                guidance=True, supplementary=True, preferences=True) -> ApplicationMaterialReport:
        checks: list[PreparationCheck] = []
        sources: list[MaterialSource] = []
        seen: dict[MaterialRole, set] = {}
        byte_count = 0

        def add(source_id, role, path, *, enabled=True, optional=False, allow_empty=False,
                suffixes=TEXT_SUFFIXES, direct=None, collection_prefix=None):
            nonlocal byte_count
            if not enabled:
                checks.append(PreparationCheck(source_id, ReadinessStatus.DISABLED, "Source not selected"))
                return
            if path is None and direct is None:
                checks.append(PreparationCheck(source_id, ReadinessStatus.OPTIONAL_ABSENT if optional else ReadinessStatus.MISSING,
                                               "No source selected", not optional))
                return
            file = self.root / path if path is not None else None
            try:
                if file is not None:
                    source = read_source(file, source_id, role, allow_empty=allow_empty,
                                         suffixes=suffixes, origin="local")
                else:
                    value = validated_text(direct, allow_empty=allow_empty)
                    source = MaterialSource(source_id, role, value, text_fingerprint(direct), "explicit")
                reject_fictional(self.root, source)
                if not any(c.isalnum() for c in source.text):
                    raise MaterialError(ReadinessStatus.EMPTY, "Present but no meaningful text")
                # Duplicate factual inputs must not be sent twice. A deliberately
                # dual-role letter is allowed once in each separate stage role.
                group = MaterialRole.SUPPLEMENTARY if role in {
                    MaterialRole.MASTER_CV, MaterialRole.SUPPLEMENTARY, MaterialRole.VETTED_LETTER} else role
                identities = seen.setdefault(group, set())
                identity = text_fingerprint(source.text.strip())
                if identity in identities:
                    checks.append(PreparationCheck(source_id, ReadinessStatus.EXCLUDED,
                                                   "Duplicate content excluded", path=file))
                    return
                size = len(source.text.encode("utf-8"))
                if byte_count + size > MAX_TOTAL_BYTES:
                    raise MaterialError(ReadinessStatus.INVALID, "Aggregate material limit exceeded (8 MiB)")
                identities.add(identity)
                if collection_prefix:
                    # Content-based collection IDs and ordering remain independent
                    # of machine-specific directories and user selection order.
                    source_id = f"{collection_prefix}_{source.content_hash}"
                    source = replace(source, source_id=source_id, origin="explicit")
                sources.append(source)
                byte_count += size
                checks.append(PreparationCheck(source_id, ReadinessStatus.READY, "Source loaded",
                                               path=file, character_count=len(source.text)))
            except MaterialError as exc:
                status = exc.status
                if optional and status is ReadinessStatus.MISSING:
                    status = ReadinessStatus.OPTIONAL_ABSENT
                checks.append(PreparationCheck(source_id, status, str(exc),
                                               not (status is ReadinessStatus.OPTIONAL_ABSENT or
                                                    (allow_empty and status is ReadinessStatus.EMPTY)), file))
            except (OSError, ValueError, RuntimeError):
                checks.append(PreparationCheck(source_id, ReadinessStatus.INVALID, "Source cannot be inspected", True, file))

        add("CV_001", MaterialRole.MASTER_CV, options.master_cv, enabled=master, suffixes={".tex"})
        add("SKILLS_001", MaterialRole.SUPPLEMENTARY, options.transferable_skills,
            enabled=master and supplementary and options.include_transferable_skills, suffixes={".txt", ".md"})
        add("PROFILE_001", MaterialRole.SUPPLEMENTARY, options.candidate_profile,
            enabled=master and supplementary and options.include_candidate_profile, suffixes={".txt", ".md"})
        add("search_preferences", MaterialRole.PREFERENCES, options.search_preferences,
            enabled=preferences and options.include_search_preferences, suffixes={".txt", ".md"})
        # Discovery/report order is deterministic; active collection identities
        # and request ordering are based on content, not private path names.
        def ordered(paths: Iterable[Path]):
            return sorted(paths, key=lambda p: (str(p).casefold(), str(p)))

        if master and supplementary:
            for index, path in enumerate(ordered(options.supplementary_files), 1):
                add(f"SUP_{index:03}", MaterialRole.SUPPLEMENTARY, path, collection_prefix="SUP")
            for index, path in enumerate(ordered(options.vetted_factual_letters), 1):
                add(f"VETTED_CL_{index:03}", MaterialRole.VETTED_LETTER, path, collection_prefix="VETTED_CL")
        if style:
            selected = set()
            for index, path in enumerate(ordered(options.style_letters), 1):
                add(f"CL_{index:03}", MaterialRole.STYLE, path, collection_prefix="CL")
                try:
                    selected.add((self.root / path).resolve())
                except (OSError, RuntimeError):
                    pass
            self._discover(options, selected, checks)
            if not options.style_letters:
                checks.append(PreparationCheck("style", ReadinessStatus.OPTIONAL_ABSENT, "No style references selected"))
        else:
            checks.append(PreparationCheck("style", ReadinessStatus.DISABLED, "Style analysis not required"))
        add("feedback", MaterialRole.FEEDBACK, options.feedback, enabled=feedback,
            optional=True, allow_empty=True, suffixes={".txt", ".md"})
        guidance_path = options.applicant_comments if options.include_applicant_comments else options.guidance_file
        add("application_guidance", MaterialRole.GUIDANCE, guidance_path,
            enabled=guidance, optional=guidance_path is None, allow_empty=True,
            direct=options.guidance_text, suffixes={".txt", ".md"})
        add("cover_template", MaterialRole.TEMPLATE, options.cover_template, enabled=template, suffixes={".tex"})
        add("annotated_letter", MaterialRole.ANNOTATED, options.annotated_letter, enabled=annotated,
            suffixes={".tex", ".txt"})
        # Preserve primary evidence first; other roles retain a fixed, stable order.
        role_order = {role: pos for pos, role in enumerate(MaterialRole)}
        snapshot = ApplicationMaterialSnapshot(tuple(sorted(sources, key=lambda s: (role_order[s.role], s.source_id))))
        if snapshot.character_count > LARGE_INPUT_CHARACTERS:
            checks.append(PreparationCheck("aggregate", ReadinessStatus.WARNING,
                                           "Selected materials exceed 100,000 characters; review request sizes"))
        return ApplicationMaterialReport(tuple(checks), snapshot)

    def _discover(self, options, selected, checks):
        """Enumerate one directory without reading any unselected file content."""
        directory = self.root / options.historical_directory
        try:
            entries = []
            for entry in directory.iterdir():
                if len(entries) >= MAX_DISCOVERED_LETTERS:
                    checks.append(PreparationCheck("style_discovery", ReadinessStatus.WARNING,
                                                   "Archive discovery limit exceeded; select specific files"))
                    return
                entries.append(entry)
            for index, path in enumerate(sorted(entries, key=lambda p: (p.name.casefold(), p.name)), 1):
                if path.resolve() in selected:
                    continue
                if path.suffix.casefold() not in TEXT_SUFFIXES or not path.is_file():
                    message = "Unsupported or auxiliary file"
                elif _EXAMPLE_NAME.search(path.stem):
                    message = "Marked example, template or placeholder"
                elif _DRAFT_NAME.search(path.stem):
                    message = "Generated or draft document not selected"
                else:
                    message = "Historical reference not selected"
                checks.append(PreparationCheck(f"archive_{index:03}", ReadinessStatus.EXCLUDED, message, path=path))
        except FileNotFoundError:
            checks.append(PreparationCheck("style_archive", ReadinessStatus.OPTIONAL_ABSENT, "Historical archive is absent"))
        except (OSError, RuntimeError):
            checks.append(PreparationCheck("style_archive", ReadinessStatus.WARNING, "Historical archive could not be inspected"))
