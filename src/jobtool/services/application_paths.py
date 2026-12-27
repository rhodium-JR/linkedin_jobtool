"""Lexical and resolved planning for private application folders; never writes."""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path, PureWindowsPath
import os
import re
import unicodedata

from .application_materials import ApplicationPreparationError
from .applications import ApplicationError, ApplicationRecord
from .application_generation import identifier


_RESERVED = re.compile(r"(?i)^(?:CON|PRN|AUX|NUL|COM[1-9¹²³]|LPT[1-9¹²³])(?:\.|$)")
_INVALID = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
# Keep the entire future source/artifact path comfortably below classic MAX_PATH.
MAX_WINDOWS_PATH_UNITS = 240


def readable_label(value: str, *, maximum=48) -> str:
    value = unicodedata.normalize("NFC", value)
    value = _INVALID.sub("_", value).strip(" .")
    value = value[:maximum].rstrip(" .") or "application"
    if _RESERVED.match(value):
        value = "_" + value
    return value


def _units(path):
    return len(str(path).encode("utf-16-le")) // 2


@dataclass(frozen=True)
class ApplicationPathPlan:
    root: Path = field(repr=False)
    application_directory: Path = field(repr=False)
    run_directory: Path = field(repr=False)

    def artifact(self, name: str) -> Path:
        # Filenames must be stable, caller-generated identities, not arbitrary
        # title/company or a user-supplied path.
        if (not isinstance(name, str) or not name or len(name) > 80 or _INVALID.search(name)
                or _RESERVED.match(name) or name in {".", ".."} or name != name.strip(" .")
                or PureWindowsPath(name).is_absolute() or not re.fullmatch(r"[\w.-]+", name)):
            raise ApplicationPreparationError("Unsafe artifact filename")
        result = self.run_directory / name
        _validate_path(self.root, result)
        return result


def _validate_path(root, path):
    try:
        resolved = path.resolve()
        if (not resolved.is_relative_to(root.resolve()) or _units(resolved) > MAX_WINDOWS_PATH_UNITS
                or os.path.normcase(str(resolved)) != os.path.normcase(str(path.absolute()))):
            raise ApplicationPreparationError("Planned path escapes or aliases the private root, or exceeds the Windows path limit")
    except (OSError, RuntimeError, UnicodeError):
        raise ApplicationPreparationError("Output path cannot be safely resolved") from None


def plan_application_paths(output_root: Path, application: ApplicationRecord, run_id: str) -> ApplicationPathPlan:
    if not isinstance(application, ApplicationRecord):
        raise ApplicationPreparationError("Application identity required")
    # Phase 6B storage keys are canonical UUIDs or 32-character legacy-trigger hex.
    if not re.fullmatch(r"(?:[0-9a-f]{32}|[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12})", application.storage_key):
        raise ApplicationPreparationError("Invalid application storage identity")
    try:
        identifier(run_id, "run identity")
    except ApplicationError:
        raise ApplicationPreparationError("Invalid run identity") from None
    if _RESERVED.match(run_id) or run_id.endswith(".") or len(run_id) > 36:
        raise ApplicationPreparationError("Invalid run identity")
    root = Path(output_root).resolve()
    # Storage identity is first and stable. The human-readable label is derived
    # from the immutable vacancy snapshot; it never provides uniqueness.
    label = readable_label(f"{application.vacancy.company or ''} - {application.vacancy.title or ''}")
    name = f"{application.storage_key}_{label}"
    directory = root / name
    run = directory / "runs" / run_id
    # Reduce the cosmetic suffix if necessary, never the identity.
    # Reserve the canonical UUID run length so a later run cannot change the
    # application directory's readable suffix merely by using a longer ID.
    while _units(directory / "runs" / ("0" * 36) / "P10_final_cover_letter.tex") > MAX_WINDOWS_PATH_UNITS and label:
        label = label[:-1].rstrip(" .")
        directory = root / (f"{application.storage_key}_{label}" if label else application.storage_key)
        run = directory / "runs" / run_id
    _validate_path(root, directory)
    _validate_path(root, directory / "runs" / ("0" * 36) / "P10_final_cover_letter.tex")
    _validate_path(root, run / "P10_final_cover_letter.tex")
    return ApplicationPathPlan(root, directory, run)


def readable_application_directory(root, application, occupied):
    """Choose a human label; reserve space for every later managed child."""
    def clean(value, fallback):
        return _INVALID.sub("_", unicodedata.normalize("NFC", value or "")).strip(" .") or fallback
    company = clean(application.vacancy.company, "Unknown company")
    title = clean(application.vacancy.title, "Untitled vacancy")
    for number in range(1, 10001):
        suffix = "" if number == 1 else f" ({number})"
        left, right = company, title
        def candidate():
            return f"({left}) {right}{suffix}"
        while _units(root / candidate() / "runs" / ("0" * 36) / "P10_final_cover_letter.tex") > MAX_WINDOWS_PATH_UNITS:
            # Preserve both recognisable components and the collision suffix.
            if len(left) > 1 and (_units(left) >= _units(right) or len(right) <= 1):
                left = left[:-1].rstrip(" .")
            elif len(right) > 1:
                right = right[:-1].rstrip(" .")
            else:
                raise ApplicationPreparationError("Choose a shorter application parent directory")
        name = candidate()
        if name.casefold() not in occupied:
            _validate_path(root, root / name / "runs" / ("0" * 36) / "P10_final_cover_letter.tex")
            return name
    raise ApplicationPreparationError("Too many application folder name collisions")
