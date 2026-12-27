"""Readiness tests use synthetic configuration and no external services."""
import json
import os
import shutil
from types import SimpleNamespace
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
import pytest
from PySide6.QtCore import QAbstractEventDispatcher, QObject, qInstallMessageHandler
from PySide6.QtWidgets import QApplication, QMessageBox

from jobtool.readiness import Check, VerificationStore, aggregate, identity, readiness
from jobtool.qt_config_shortcuts import open_configuration, shortcut_text
from jobtool.services.ai_usage import AIRequestUsage, AIUsageTotals, TokenUsage
from jobtool.services.ai_screening_config import AIScreeningConfigService
from jobtool.services.candidate_evidence import SourceOrigin
from jobtool.ui import MainWindow
from test_application_preparation import project, ROOT, write
from test_candidate_evidence import PROFILE_TEXT
from test_ui_filtering import write_config, wait_idle


def response_summary(*, valid=False, issue=None):
    usage = AIUsageTotals().add(AIRequestUsage(True, TokenUsage(), None if valid else "invalid_response"))
    return SimpleNamespace(issues=() if issue is None else (SimpleNamespace(category=issue),), usage=usage)


def test_verification_independent_and_private(tmp_path):
    path = tmp_path / "state.json"
    store = VerificationStore(path)
    credential = "synthetic-secret-never-persisted"
    token = store.credential_token(credential)
    scope = identity("screening", "model")
    assert store.check("screening", "Screening", scope, token=token).state == "Amber"
    # Injected fake providers, malformed responses and mere attempts cannot verify.
    store.record_ai("screening", scope, response_summary(valid=True), token=token)
    store.record_ai("screening", scope, response_summary(), token=token, trusted=True)
    store.record_ai("screening", scope, response_summary(valid=True), trusted=True)
    assert not path.exists()
    store.record_ai("screening", scope, response_summary(valid=True), token=token, trusted=True)
    assert store.check("screening", "Screening", scope, token=token).state == "Green"
    assert store.check("matching", "Matching", scope, token=token).state == "Amber"
    assert store.check("screening", "Screening", identity("changed-model"), token=token).state == "Amber"
    assert store.check("screening", "Screening", scope, token=store.credential_token("new-key")).state == "Amber"
    # Transient failures do not invalidate successful compatibility evidence.
    store.record_ai("screening", scope, response_summary(issue="timeout"), token=token, trusted=True)
    assert store.check("screening", "Screening", scope, token=token).state == "Green"
    saved = path.read_text(encoding="utf-8")
    assert credential not in saved and token.hex() not in saved
    item = json.loads(saved)["workflows"]["screening"]
    assert set(item) == {"identity", "outcome", "at"}
    previous = VerificationStore(path)
    check = previous.check("screening", "Screening", scope, token=previous.credential_token(credential))
    assert check.state == "Green" and "Previously verified" in check.detail
    assert "not tested this session" in check.detail
    assert previous.check("screening", "Screening", scope, token=previous.credential_token("changed-key")).state == "Amber"
    store.record_ai("screening", scope, response_summary(issue="authentication"), token=token, trusted=True)
    assert store.check("screening", "Screening", scope, token=token).state == "Red"
    assert store.check("screening", "Screening", scope, token=store.credential_token("new-key")).state == "Amber"


def test_partial_success_and_corrupt_metadata(tmp_path):
    path = tmp_path / "state.json"
    path.write_text("{broken", encoding="utf-8")
    store = VerificationStore(path)
    ident = identity("app")
    token = store.credential_token("synthetic")
    assert store.check("application", "Application", ident, token=token).state == "Amber"
    store.record_ai("application", ident, response_summary(valid=True, issue="cancelled"), token=token, trusted=True)
    assert store.check("application", "Application", ident, token=token).state == "Green"
    store.record_ai("application", ident, response_summary(issue="configuration"), token=token, trusted=True)
    assert VerificationStore(path).check("application", "Application", ident).state == "Red"
    assert aggregate([Check("A", "Green", ""), Check("B", "Grey", "", False)]) == ("Green", "Ready")
    assert aggregate([Check("A", "Amber", ""), Check("B", "Green", "")]) == ("Amber", "Files ready")
    assert aggregate([Check("A", "Red", "")]) == ("Red", "Setup incomplete")


@pytest.fixture
def configured(project, monkeypatch, tmp_path):
    write_config(project)
    write(project / "prompts/Candidate_Profile.txt", PROFILE_TEXT)
    shutil.copyfile(ROOT / "examples/prompts/02_Matching_prompt.txt", project / "prompts/02_Matching_prompt.txt")
    write(project / "searches/Search_list.py", "def search_list():\n    return [('Synthetic', 'UK', 'https://www.linkedin.com/jobs/search/?keywords=physics')]\n")
    browser = project / "synthetic-browser"
    browser.mkdir()
    monkeypatch.setenv("LINKEDIN_PROFILE_DIR", str(browser))
    monkeypatch.setenv("OPENAI_API_KEY", "synthetic-key")
    monkeypatch.setenv("APPLICATION_MODEL", "synthetic-app")
    monkeypatch.setenv("MATCHING_MODEL", "synthetic-match")
    monkeypatch.setenv("FILTER_MODEL", "synthetic-filter")
    for name in ("OPENAI_BASE_URL", "OPENAI_ORG_ID", "OPENAI_PROJECT_ID"):
        monkeypatch.delenv(name, raising=False)
    return project, tmp_path / "canonical.sqlite3"


def test_actual_local_configuration_and_selective_invalidation(configured):
    root, database = configured
    store = VerificationStore(database.parent / "state.json")
    workflows = {"LinkedIn scraping": "scraping", "AI screening": "screening", "Matching": "matching", "Application generation": "application"}
    inspect = lambda: {c.name: c for c in readiness(root, store, database_ready=True)}
    checks = inspect()
    assert aggregate(checks.values()) == ("Amber", "Files ready"), [(c.name, c.state, c.detail) for c in checks.values()]
    token = store.current_token(root)
    for name, workflow in workflows.items():
        assert checks[name].config_identity
        store.record(workflow, checks[name].config_identity, "verified", token=token, trusted=True)
    assert aggregate(inspect().values()) == ("Green", "Ready")
    write(root / "prompts/Search_Preferences.txt", "Changed synthetic preferences")
    checks = inspect()
    assert checks["AI screening"].state == "Amber"
    assert checks["Matching"].state == checks["Application generation"].state == checks["LinkedIn scraping"].state == "Green"
    path = root / "My_Profile/Master_CV.tex"
    write(path, path.read_text(encoding="utf-8").replace("Synthetic Candidate", "Changed Synthetic Candidate"))
    assert inspect()["Application generation"].state == "Amber"
    (root / "prompts/Candidate_Profile.txt").unlink()
    assert inspect()["Matching"].state == "Red"


def test_shortcuts_resolve_active_files_and_examples(configured, monkeypatch):
    root, _ = configured
    app = QApplication.instance() or QApplication([])
    opened, warnings = [], []
    monkeypatch.setattr("jobtool.qt_config_shortcuts.QDesktopServices.openUrl", lambda url: opened.append(url.toLocalFile()) or True)
    monkeypatch.setattr(QMessageBox, "warning", lambda *args: warnings.append(args))
    local, example = "prompts/01_Filter_prompt.txt", "examples/prompts/01_Filter_prompt.txt"
    write(root / example, "synthetic fallback")
    assert shortcut_text(root, "Filter prompt", local, example) == "Filter prompt"
    assert open_configuration(None, root, local, example) == SourceOrigin.LOCAL
    assert Path(opened[-1]) == (root / local).resolve()
    (root / local).unlink()
    assert shortcut_text(root, "Filter prompt", local, example) == "Filter prompt (example)"
    assert open_configuration(None, root, local, example) == SourceOrigin.EXAMPLE
    assert Path(opened[-1]) == (root / example).resolve()
    open_configuration(None, root, "filters/Basic_filters.py", folder=True)
    assert Path(opened[-1]) == (root / "filters").resolve()
    assert open_configuration(None, root, "missing.txt") is None and warnings


def test_readiness_popup_and_native_timer_observation(configured, monkeypatch):
    root, database = configured
    app = QApplication.instance() or QApplication([])
    messages = []
    previous = qInstallMessageHandler(lambda kind, context, message: messages.append(message))
    window = None
    try:
        window = MainWindow(project_root=root, database_path=database)
        window.resize(820, 600)
        window.show()
        wait_idle(window)
        assert window.readiness_button.text() == "Files ready"
        assert window.readiness_button.isVisible()
        assert window.rect().contains(window.readiness_button.mapTo(window, window.readiness_button.rect().bottomRight()))
        window.readiness_button.click()
        wait_idle(window)
        assert window.readiness_dialog.isVisible()
        assert "LinkedIn scraping" in window.readiness_view.toPlainText()
        assert "Present / unverified" in window.readiness_view.toPlainText()
        check = next(c for c in window._readiness_checks if c.name == "AI screening")
        window.verification.record("screening", check.config_identity, "verified", token=window.verification.current_token(root), trusted=True)
        window.request_readiness()
        wait_idle(window)
        assert "Ready and verified" in window.readiness_view.toPlainText()
        window.readiness_dialog.close()
        window.show_find_workspace(window.filtering_panel)
        wait_idle(window)
        assert "Ready and verified" in window.filtering_panel.config_label.text()
        window.show_find_workspace(window.matching_panel)
        wait_idle(window)
        window.matching_panel._populate_config_menu()
        labels = [a.text() for a in window.matching_panel.config_menu.actions()]
        assert "Matching prompt" in labels and "Candidate profile" in labels
        assert not window.matching_panel.include_cv.isChecked()
        dispatcher = QAbstractEventDispatcher.instance()
        timers = [(type(obj).__name__, info.interval, str(info.timerType))
                  for obj in [window, *window.findChildren(QObject)] for info in dispatcher.registeredTimers(obj)]
        print("Observed active window-owned timers:", timers)
    finally:
        if window is not None:
            if window.busy:
                wait_idle(window)
            window.close()
            app.processEvents()
        qInstallMessageHandler(previous)
        print("Precise timer warnings:", [m for m in messages if "precise timer" in m])
