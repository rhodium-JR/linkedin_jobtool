"""Runtime paths: immutable programme resources and one explicit private workspace."""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from uuid import uuid4


APP_NAME = "LinkedIn Job Tool"
APP_DIRECTORY = "LinkedInJobTool"
VERSION = "0.1.0-beta.2"


def frozen() -> bool:
    return bool(getattr(sys, 'frozen', False))


def programme_root() -> Path:
    return Path(sys._MEIPASS) if frozen() else Path(__file__).resolve().parents[2]


def resource_path(workspace: Path, relative: str | Path) -> Path:
    """Explicit source roots remain valid for synthetic fixtures and development."""
    return (programme_root() if frozen() else Path(workspace)) / relative


def data_directory() -> Path:
    return Path(os.environ.get('LOCALAPPDATA', Path.home() / 'AppData/Local')) / APP_DIRECTORY


def build_identifier() -> str:
    try:
        value = (programme_root() / 'BUILD_ID.txt').read_text(encoding='ascii').strip()
        if len(value) <= 80 and all(c.isalnum() or c in '.-_' for c in value):
            return value or 'source'
    except (OSError, UnicodeError):
        pass
    return 'source'


def validate_workspace(path: Path, *, must_exist: bool = True) -> Path:
    path = Path(path).expanduser().resolve()
    if frozen():
        install = Path(sys.executable).resolve().parent
        # A development repository may contain dist/LinkedInJobTool. Its
        # private workspace directories are siblings of that programme tree.
        # Never permit a workspace within the installed programme itself.
        if path.is_relative_to(install):
            raise ValueError('Choose a private workspace separate from programme files.')
    if must_exist and not path.is_dir():
        raise ValueError('Choose an existing private workspace directory.')
    return path


def default_workspace() -> Path:
    return data_directory() / 'workspace' if frozen() else programme_root()


def workspace_preference() -> Path:
    return data_directory() / 'workspace-location.json'


def selected_workspace() -> Path | None:
    target = workspace_preference()
    if not target.exists():
        return None
    try:
        value = json.loads(target.read_text(encoding='utf-8'))
        if value['version'] != 1 or not Path(value['root']).is_absolute():
            raise ValueError
        return validate_workspace(Path(value['root']))
    except (OSError, ValueError, KeyError, TypeError):
        raise ValueError('Saved workspace location is unavailable. Use --workspace with the existing directory; no replacement was created.') from None


def remember_workspace(root: Path) -> None:
    target = workspace_preference()
    target.parent.mkdir(parents=True, exist_ok=True)
    temp = target.with_name(f'workspace-{uuid4().hex}.tmp')
    try:
        with temp.open('x', encoding='utf-8') as stream:
            json.dump({'version': 1, 'root': str(validate_workspace(root))}, stream)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temp, target)
    finally:
        temp.unlink(missing_ok=True)


def scrape_command() -> tuple[str, list[str]]:
    if frozen():
        return str(Path(sys.executable).with_name('LinkedInJobToolWorker.exe')), []
    return sys.executable, ['-m', 'jobtool.scrape_child']
