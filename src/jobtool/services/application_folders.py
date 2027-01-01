"""Stable private directory associations and literal vacancy snapshot export."""
from dataclasses import dataclass, field, replace
from pathlib import Path
import json
import os
from uuid import uuid4

from ..data import connect
from .applications import ApplicationError, EventType, append_event, require_application, now
from .application_artifacts import (ApplicationArtifactStore, StorageError, _path_check,
    _read, _child, _exclusive_write, _publish, MAX_METADATA_BYTES)
from .application_paths import readable_application_directory, _INVALID, _RESERVED, _units, MAX_WINDOWS_PATH_UNITS


@dataclass(frozen=True)
class StorageBinding:
    application_id: int
    storage_key: str
    root: Path = field(repr=False)
    directory: str = field(repr=False)
    requires_existing: bool = False
    logical_root_hash: str | None = None
    legacy_directory: str | None = field(default=None,repr=False)


@dataclass(frozen=True)
class FolderOutcome:
    code: str
    path: Path | None = field(default=None, repr=False)
    detail: str = ""


@dataclass(frozen=True)
class CreatedApplication:
    record: object
    folder: FolderOutcome


def _binding(row, application):
    try:
        value = json.loads(row)
        root = Path(value["root"])
        name = value["directory"]
        logical = value.get("logical_root_hash")
        legacy = value.get("legacy_directory")
        if logical is not None and (not isinstance(logical, str) or len(logical) != 64 or any(c not in '0123456789abcdef' for c in logical)):
            raise ValueError
        if (value["version"] != 1 or value["storage_key"] != application.storage_key
                or not root.is_absolute() or ".." in root.parts or not isinstance(name, str)
                or not name or name != name.strip(" .") or _INVALID.search(name)
                or _RESERVED.match(name) or name in {".", ".."}
                or _units(root / name / "runs" / ("0"*36) / "P10_final_cover_letter.tex") > MAX_WINDOWS_PATH_UNITS):
            raise ValueError
        if legacy is not None and (not isinstance(legacy,str) or
                not (legacy==application.storage_key or legacy.startswith(application.storage_key+"_")) or
                len(legacy)>255 or legacy!=legacy.strip(" .") or _INVALID.search(legacy) or _RESERVED.match(legacy)):
            raise ValueError
        return StorageBinding(application.id, application.storage_key, root, name, logical_root_hash=logical,legacy_directory=legacy)
    except (ValueError, KeyError, TypeError, UnicodeError):
        raise StorageError("Invalid stored application folder association") from None


class ApplicationFolders:
    def __init__(self, apps, project_root, default_root):
        self.apps = apps
        self.project = Path(project_root).absolute()
        self.default = Path(default_root).absolute()
        self.preference = self.project / "user_data" / "application_storage.json"

    def _check_parent(self, path, *, missing=False):
        path = Path(path).absolute()
        if path.is_relative_to(self.project) and not path.is_relative_to(self.project / "Applications"):
            raise StorageError("Choose a parent outside the project or under its private Applications folder")
        _path_check(path, directory=True, missing=missing)
        if any((part / "identity.json").exists() for part in (path, *path.parents)):
            raise StorageError("Choose a parent outside existing managed application folders")
        return path

    def preferred_parent(self):
        if not self.preference.exists():
            return self.default
        try:
            value = json.loads(_read(self.preference, 16384))
            if value.get("version") != 1 or not Path(value["parent"]).is_absolute():
                raise ValueError
            return Path(value["parent"])
        except (ValueError, TypeError, KeyError, AttributeError, OSError, StorageError):
            raise StorageError("Application parent preference is unreadable; choose a directory again") from None

    def save_parent(self, path):
        path = self._check_parent(path)
        # Check enough capacity for a minimal label and full future run path.
        if _units(path / "(C) T" / "runs" / ("0"*36) / "P10_final_cover_letter.tex") > MAX_WINDOWS_PATH_UNITS:
            raise StorageError("Choose a shorter application parent directory")
        self.preference.parent.mkdir(exist_ok=True)
        _path_check(self.preference.parent, directory=True)
        _path_check(self.preference, missing=True)
        temp = self.preference.parent / ("application_storage-" + uuid4().hex + ".tmp")
        _exclusive_write(temp, json.dumps({"version": 1, "parent": str(path)}, ensure_ascii=False).encode("utf-8"))
        try:
            os.replace(temp, self.preference)
        except OSError:
            raise StorageError("Application parent preference could not be saved") from None
        return path

    def binding(self, application_id, *, db=None, application=None):
        if db is None:
            with connect(self.apps.database_path, require_existing=True) as local:
                return self.binding(application_id, db=local, application=application)
        if application is None:
            from .applications import _record
            application = _record(require_application(db, application_id))
        rows = db.execute("SELECT metadata_json FROM application_events WHERE application_id=? AND event_type=? ORDER BY id",
                          (application_id, EventType.STORAGE_ASSIGNED.value)).fetchall()
        if len(rows) > 1:
            raise StorageError("Conflicting application folder associations")
        if not rows:
            return None
        return replace(_binding(rows[0][0], application),
                       requires_existing=self._has_managed_history(db, application_id))

    def _has_managed_history(self, db, application_id):
        # Existing managed run/document paths must not be reassigned if lost.
        for table, column in (("application_generation_runs", "plan_json"), ("application_documents", "metadata_json")):
            for row in db.execute(f"SELECT {column} FROM {table} WHERE application_id=?", (application_id,)):
                try:
                    value = json.loads(row[0])
                    if value.get("data", {}).get("storage_root_hash") or value.get("storage_root_hash"):
                        return True
                except (ValueError, TypeError, AttributeError):
                    continue
        return False

    def assign(self, application_id):
        app = self.apps.get(application_id)
        existing = self.binding(application_id, application=app)
        if existing:
            return existing
        # Inspect the established default store before choosing a different parent.
        legacy = None
        if self.default.exists():
            _path_check(self.default, directory=True)
            if any(p.name.casefold() == app.storage_key.casefold() or
                   p.name.casefold().startswith(app.storage_key.casefold()+"_") for p in self.default.iterdir()):
                legacy = ApplicationArtifactStore(self.default).application_directory(app)
        if legacy is not None and legacy.exists():
            root, name = self.default, legacy.name
        else:
            root, name = self.preferred_parent(), None
        # An explicit historical folder creation may use the preferred parent,
        # but never create another location for an existing managed history.
        with connect(self.apps.database_path, require_existing=True) as db:
            db.execute("BEGIN IMMEDIATE")
            existing = self.binding(application_id, db=db, application=app)
            if existing:
                return existing
            if name is None and self._has_managed_history(db, application_id):
                raise StorageError("Existing managed history has no accessible original folder; recover it rather than create another")
            root = self._check_parent(root, missing=root == self.default)
            if root == self.default:
                root.mkdir(parents=True, exist_ok=True)
            _path_check(root, directory=True)
            if name is None:
                occupied = {p.name.casefold() for p in root.iterdir()}
                # A reserved but not yet created folder must remain unique.
                for row in db.execute("SELECT metadata_json FROM application_events WHERE event_type=?",
                                      (EventType.STORAGE_ASSIGNED.value,)):
                    try:
                        value = json.loads(row[0])
                        if Path(value["root"]) == root:
                            occupied.add(value["directory"].casefold())
                    except (ValueError, TypeError, KeyError, AttributeError):
                        continue
                name = readable_application_directory(root, app, occupied)
            binding = StorageBinding(app.id, app.storage_key, root, name)
            append_event(db, app.id, EventType.STORAGE_ASSIGNED, occurred_at=now(),
                         metadata={"version": 1, "storage_key": app.storage_key, "root": str(root), "directory": name})
            return binding

    def prepare(self, application_id):
        try:
            binding = self.assign(application_id)
            store = ApplicationArtifactStore(binding.root, binding=binding)
            app = self.apps.get(application_id)
            if not (binding.root / binding.directory).exists():
                with connect(self.apps.database_path, require_existing=True) as db:
                    if self._has_managed_history(db, application_id):
                        raise StorageError("Original managed folder is missing; recover its files before preparing again")
            with store.ownership() as acquired:
                if not acquired:
                    raise StorageError("Managed application storage is busy")
                directory = store.application_directory(app, create=True)
                return self._export(directory, app)
        except (ApplicationError, OSError, UnicodeError) as exc:
            return FolderOutcome("partial", detail=str(exc) if isinstance(exc, ApplicationError) else "Application folder is inaccessible")

    def _export(self, directory, app):
        v = app.vacancy
        fields = [("Job title", v.title), ("Company", v.company), ("Location", v.location), ("Country", v.country), ("Vacancy URL", v.url)]
        with connect(self.apps.database_path, require_existing=True) as db:
            row = db.execute("SELECT metadata_json FROM application_events WHERE application_id=? AND event_type=? ORDER BY id LIMIT 1",
                             (app.id, EventType.CREATED.value)).fetchone()
        if row and row[0]:
            try:
                from datetime import date
                scraped = date.fromisoformat(json.loads(row[0])["scraped_date"]).isoformat()
                fields.append(("Scraped date", scraped))
            except (KeyError, ValueError, TypeError, AttributeError):
                pass
        header = "\n".join(f"{key}: {value}" for key, value in fields if value)
        description = v.description if v.description else "Original job description unavailable."
        content = (header + "\n\nOriginal job description:\n\n" + description).encode("utf-8")
        target = _child(directory, "Job_Description.txt")
        if target.exists():
            try:
                same = _read(target, max(len(content), 1024*1024)) == content
            except StorageError:
                same = False
            return FolderOutcome("unchanged" if same else "preserved", directory,
                                 "Existing job description left unchanged" if same else "Existing or edited job description preserved")
        staging = _child(directory, "Job_Description-" + uuid4().hex + ".tmp")
        _exclusive_write(staging, content)
        try:
            _publish(staging, target)
        except StorageError:
            # Never replace a conflicting file.
            if target.exists():
                return FolderOutcome("preserved", directory, "Existing job description preserved")
            raise
        finally:
            if staging.exists():
                try:
                    staging.unlink()
                except OSError:
                    pass
        return FolderOutcome("exported" if v.description else "description_unavailable", directory,
                             "Job description exported" if v.description else "Original job description unavailable; metadata exported")
