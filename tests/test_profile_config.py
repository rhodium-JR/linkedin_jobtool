from __future__ import annotations

from pathlib import Path

from profile_config import resolve_linkedin_profile_dir


def test_environment_profile_setting_is_used_and_relative_paths_are_project_relative(tmp_path):
    root = tmp_path / "project"
    root.mkdir()
    result = resolve_linkedin_profile_dir(
        root, environ={"LINKEDIN_PROFILE_DIR": "sessions/chrome"},
        env_file=tmp_path / "missing.env")
    assert result == (root / "sessions" / "chrome").resolve()


def test_dotenv_profile_setting_is_used_without_environment_override(tmp_path):
    root = tmp_path / "project"
    root.mkdir()
    env_file = tmp_path / ".env"
    env_file.write_text("LINKEDIN_PROFILE_DIR=browser/session\n", encoding="utf-8")
    result = resolve_linkedin_profile_dir(root, environ={}, env_file=env_file)
    assert result == (root / "browser" / "session").resolve()


def test_environment_setting_takes_precedence_over_dotenv(tmp_path):
    root = tmp_path / "project"
    root.mkdir()
    env_file = tmp_path / ".env"
    env_file.write_text("LINKEDIN_PROFILE_DIR=dotenv/session\n", encoding="utf-8")
    result = resolve_linkedin_profile_dir(
        root, environ={"LINKEDIN_PROFILE_DIR": "environment/session"}, env_file=env_file)
    assert result == (root / "environment" / "session").resolve()


def test_default_profile_is_project_relative(tmp_path):
    root = tmp_path / "project"
    root.mkdir()
    result = resolve_linkedin_profile_dir(root, environ={}, env_file=tmp_path / "missing.env")
    assert result == (root / "linkedin_profile").resolve()


def test_user_directory_reference_is_expanded(tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.setenv("HOME", str(home))
    root = tmp_path / "project"
    root.mkdir()
    result = resolve_linkedin_profile_dir(
        root, environ={"LINKEDIN_PROFILE_DIR": r"~\linkedin\chrome"})
    assert result == (home / "linkedin" / "chrome").resolve()


def test_absolute_profile_path_is_preserved_and_resolved(tmp_path):
    root = tmp_path / "project"
    root.mkdir()
    absolute = tmp_path / "outside" / "profile"
    result = resolve_linkedin_profile_dir(
        root, environ={"LINKEDIN_PROFILE_DIR": str(absolute)})
    assert result == absolute.resolve()
