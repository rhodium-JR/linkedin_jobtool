"""Native shortcuts to the configuration resolvers' active files."""
from pathlib import Path
import os

from PySide6.QtCore import QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import QMessageBox

from .services.candidate_evidence import configured_path, SourceOrigin


def active_path(root, local, example=None, explicit=None):
    return configured_path(Path(root), explicit, local, example)


def open_configuration(parent, root, local, example=None, *, explicit=None, folder=False):
    """Open the active file (or rules folder), never silently create or copy it."""
    try:
        path, origin = active_path(root, local, example, explicit)
        if not path.is_file() or not os.access(path, os.R_OK):
            raise OSError
        target = path.parent if folder else path
        if not QDesktopServices.openUrl(QUrl.fromLocalFile(str(target.resolve()))):
            raise OSError
    except (OSError, ValueError, RuntimeError):
        QMessageBox.warning(parent, "Configuration unavailable",
                            "The active configuration file is missing or inaccessible, or could not be opened.")
        return None
    return origin


def shortcut_text(root, label, local, example=None, *, explicit=None):
    try:
        path, origin = active_path(root, local, example, explicit)
        if not path.is_file():
            return f"{label} (missing)"
        if origin is SourceOrigin.EXAMPLE:
            return f"{label} (example)"
        return label
    except (OSError, ValueError, RuntimeError):
        return f"{label} (unavailable)"
