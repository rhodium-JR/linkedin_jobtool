"""GUI startup; private diagnostics intentionally contain no exception payloads."""
import argparse
import logging
from logging.handlers import RotatingFileHandler
from pathlib import Path
import sys

from .runtime_paths import (APP_NAME, VERSION, data_directory, default_workspace, frozen,
    remember_workspace, selected_workspace, validate_workspace, programme_root)
from .workspace_lock import WorkspaceLock, WorkspaceBusy


def logs_directory():
    return data_directory() / 'logs'


def configure_logging():
    logger = logging.getLogger('jobtool.startup')
    directory = logs_directory()
    directory.mkdir(parents=True, exist_ok=True)
    handler = RotatingFileHandler(directory / 'startup.log', maxBytes=256*1024, backupCount=2, encoding='utf-8')
    handler.setFormatter(logging.Formatter('%(asctime)s %(levelname)s %(message)s'))
    logger.addHandler(handler)
    logger.setLevel(logging.INFO)
    logger.propagate = False
    return logger


def choose_workspace(parent=None):
    from PySide6.QtWidgets import QMessageBox, QFileDialog
    saved = selected_workspace()
    if saved is not None:
        return saved
    dialog = QMessageBox(parent)
    dialog.setWindowTitle(APP_NAME)
    dialog.setText('Choose your private workspace. Existing users should select their original source-project directory; the database relocation and recovery preferences will be reused. No files are copied.')
    existing = dialog.addButton('Use existing workspace…', QMessageBox.ButtonRole.AcceptRole)
    fresh = dialog.addButton('New private workspace', QMessageBox.ButtonRole.ActionRole)
    cancel = dialog.addButton(QMessageBox.StandardButton.Cancel)
    dialog.setDefaultButton(cancel)
    dialog.exec()
    if dialog.clickedButton() is existing:
        selected = QFileDialog.getExistingDirectory(parent, 'Select existing private configuration root')
        if not selected:
            return None
        root = validate_workspace(Path(selected))
    elif dialog.clickedButton() is fresh:
        root = validate_workspace(default_workspace(), must_exist=False)
        if QMessageBox.question(parent, 'Confirm new workspace', f'Use {root}? Any existing default canonical database remains in use. If you have an earlier relocated database, cancel and select its original workspace instead.', QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel, QMessageBox.StandardButton.Cancel) != QMessageBox.StandardButton.Yes:
            return None
        root.mkdir(parents=True, exist_ok=True)
        root = validate_workspace(root)
    else:
        return None
    remember_workspace(root)
    return root


def run(argv=None):
    from PySide6.QtWidgets import QApplication, QMessageBox
    from PySide6.QtGui import QIcon
    parser = argparse.ArgumentParser(description=APP_NAME)
    parser.add_argument('--workspace', type=Path, help='Use an existing private configuration root for this launch')
    args = parser.parse_args(argv)
    app = QApplication([])
    app.setApplicationName(APP_NAME)
    app.setApplicationVersion(VERSION)
    app.setWindowIcon(QIcon(str(programme_root() / 'resources' / 'jobtool.ico')))
    logger = None
    try:
        with WorkspaceLock():
            logger = configure_logging()
            logger.info('Starting %s; frozen=%s', VERSION, frozen())
            root = validate_workspace(args.workspace) if args.workspace is not None else choose_workspace() if frozen() else default_workspace()
            if root is None:
                return 0
            # These directories contain no copied examples or credentials.
            for name in ('user_data', 'prompts', 'searches', 'filters', 'My_Profile', 'Applications'):
                (root / name).mkdir(exist_ok=True)
            def unexpected(kind, _value, _trace):
                logger.error('Unexpected exception: %s', kind.__name__)
                QMessageBox.critical(None, APP_NAME, f'Unexpected error ({kind.__name__}). Check the private startup log.')
            sys.excepthook = unexpected
            from .ui import MainWindow
            window = MainWindow(project_root=root)
            window.show()
            result = app.exec()
            logger.info('Stopped with status %d', result)
            return result
    except WorkspaceBusy as exc:
        QMessageBox.warning(None, APP_NAME, str(exc))
        return 2
    except Exception as exc:
        if logger:
            logger.error('Startup failed: %s', type(exc).__name__)
        QMessageBox.critical(None, APP_NAME, f'Startup failed ({type(exc).__name__}). Check that the selected workspace is accessible and its maintenance/database preferences are intact. No replacement workspace was selected. Private logs: {logs_directory()}')
        return 1
