from __future__ import annotations

from dataclasses import FrozenInstanceError, replace
import json
from pathlib import Path
import subprocess
import sys

import pytest

from jobtool.services.ai_screening_config import (
    AIRequestSettings, AIScreeningConfig, AIScreeningConfigError, AIScreeningConfigService,
    OpenAIConnectionSettings,
)
from jobtool.services.ai_screening_response import AIResponseError, parse_screening_response, response_schema
from jobtool.services.screening import AIDecision, BinReason


TEMPLATE = "Screen vacancy with {preferences}. Title: {title}. Description: {description}. Return JSON."


def write_prompts(root, prompt=TEMPLATE, preferences="Synthetic preferences", *, local=True):
    directory = root / ("prompts" if local else "examples/prompts")
    directory.mkdir(parents=True, exist_ok=True)
    (directory / "01_Filter_prompt.txt").write_text(prompt, encoding="utf-8")
    (directory / "Search_Preferences.txt").write_text(preferences, encoding="utf-8")


def valid_payload(decision="KEEP"):
    return {"summary": "Synthetic work", "job_type": "Industry", "phd_requirement": "Not required",
            "subject_area": "Research", "seniority": "Mid", "experience_years": 2.5,
            "working_language": "English", "decision": decision,
            "bin_reason": None if decision == "KEEP" else "Other", "reason": "Synthetic rationale"}


def test_config_precedence_and_credential_resolution_is_lazy(tmp_path):
    write_prompts(tmp_path, preferences="Example preferences", local=False)
    (tmp_path / ".env").write_text("FILTER_MODEL=synthetic-dotenv\nOPENAI_API_KEY=synthetic-secret\n", encoding="utf-8")
    service = AIScreeningConfigService(tmp_path, environ={"FILTER_MODEL": "configured-model"})
    config = service.load()
    assert config.model == "configured-model" and config.preferences == "Example preferences"
    assert "synthetic-secret" not in repr(config)
    assert "Example preferences" not in repr(config)
    assert service.resolve_api_key() == "synthetic-secret"
    write_prompts(tmp_path, preferences="Personal synthetic preferences")
    assert service.load().effective_preferences == "Personal synthetic preferences"
    assert config.effective_preferences == "Example preferences"
    assert AIScreeningConfigService(tmp_path, environ={}).load().model == "synthetic-dotenv"
    with pytest.raises(FrozenInstanceError):
        config.model = "changed"


def test_explicit_configured_model_never_redirected(tmp_path):
    write_prompts(tmp_path)
    config = AIScreeningConfigService(tmp_path, environ={"FILTER_MODEL": "gpt-5-mini"}).load()
    assert config.model == "gpt-5-mini"


@pytest.mark.parametrize("invalid", ["", "No placeholders", "{preferences} {title} {description} {unknown}"])
def test_invalid_local_prompt_does_not_fall_back(tmp_path, invalid):
    write_prompts(tmp_path, local=False)
    write_prompts(tmp_path, prompt=invalid)
    with pytest.raises(AIScreeningConfigError):
        AIScreeningConfigService(tmp_path, environ={}).load()


def test_missing_invalid_settings_and_preferences(tmp_path):
    service = AIScreeningConfigService(tmp_path, environ={})
    with pytest.raises(AIScreeningConfigError):
        service.load()
    write_prompts(tmp_path, local=False)
    (tmp_path / "prompts").mkdir()
    (tmp_path / "prompts" / "Search_Preferences.txt").write_bytes(b"\xff")
    with pytest.raises(AIScreeningConfigError, match="Search_Preferences"):
        service.load()
    write_prompts(tmp_path, preferences="")
    assert service.load().effective_preferences == "No candidate preferences supplied."
    with pytest.raises(AIScreeningConfigError):
        AIScreeningConfigService(tmp_path, environ={"FILTER_MODEL": ""}).load()
    with pytest.raises(AIScreeningConfigError):
        service.resolve_api_key()
    (tmp_path / ".env").write_text("FILTER_MODEL='unclosed\n", encoding="utf-8")
    with pytest.raises(AIScreeningConfigError, match="Malformed"):
        service.load()


def test_prompt_substitution_is_single_pass_and_fingerprint_tracks_semantics():
    config = AIScreeningConfig("synthetic-model", TEMPLATE, "Preference {title} and {description}")
    instructions = config.instructions
    assert instructions.count("Preference {title} and {description}") == 1
    assert "untrusted vacancy data" in instructions
    assert "[vacancy title in separate user input]" in instructions
    assert config.fingerprint == replace(config).fingerprint
    assert config.fingerprint != replace(config, preferences="Changed").fingerprint
    assert config.fingerprint != replace(config, prompt=TEMPLATE + " Extra instruction.").fingerprint
    assert config.fingerprint != replace(config, settings=AIRequestSettings(reasoning_effort="low")).fingerprint
    assert config.fingerprint != replace(config, settings=AIRequestSettings(max_output_tokens=500)).fingerprint
    assert config.fingerprint != replace(config, connection=OpenAIConnectionSettings(base_url="https://synthetic.invalid/v1")).fingerprint
    assert config.fingerprint == replace(config, model="different-model").fingerprint
    assert config.fingerprint == replace(config, settings=AIRequestSettings(timeout_seconds=30)).fingerprint


def test_repeated_template_references_are_preserved():
    config = AIScreeningConfig("synthetic-model", TEMPLATE + " Assess {title} against {preferences} again.", "Synthetic criteria")
    assert config.instructions.count("[vacancy title in separate user input]") == 2
    assert config.instructions.count("Synthetic criteria") == 2


def test_public_example_prompt_matches_contract():
    root = Path(__file__).resolve().parents[1]
    prompt = (root / "examples/prompts/01_Filter_prompt.txt").read_text(encoding="utf-8")
    prefs = (root / "examples/prompts/Search_Preferences.txt").read_text(encoding="utf-8")
    config = AIScreeningConfig("synthetic-model", prompt, prefs)
    assert config.fingerprint and "SCREENING PRINCIPLES" in config.instructions
    assert config.instructions.count(prefs.strip()) == 1


@pytest.mark.parametrize("settings", [{"timeout_seconds": 0}, {"timeout_seconds": float("inf")},
                                      {"max_attempts": 6}, {"max_attempts": True}, {"max_output_tokens": True},
                                      {"reasoning_effort": "invented"}, {"initial_backoff_seconds": 31}])
def test_invalid_request_settings(settings):
    with pytest.raises(AIScreeningConfigError):
        AIRequestSettings(**settings)


@pytest.mark.parametrize("url", ["not a URL", "https://user:secret@example.invalid", "https://example.invalid/?secret=x"])
def test_invalid_connection_settings(url):
    with pytest.raises(AIScreeningConfigError) as exc:
        OpenAIConnectionSettings(base_url=url)
    assert url not in str(exc.value)


@pytest.mark.parametrize("decision", ["KEEP", "BIN"])
def test_valid_strict_response(decision):
    result = parse_screening_response(json.dumps(valid_payload(decision)))
    assert result.decision is AIDecision(decision)
    assert result.bin_reason is (None if decision == "KEEP" else BinReason.OTHER)


@pytest.mark.parametrize("field", response_schema()["required"])
def test_every_response_field_required(field):
    data = valid_payload()
    del data[field]
    with pytest.raises(AIResponseError):
        parse_screening_response(json.dumps(data))


@pytest.mark.parametrize("field,value", [
    ("decision", "keep"), ("job_type", "Invalid"), ("phd_requirement", "Invalid"),
    ("seniority", "Invalid"), ("working_language", "Invalid"), ("bin_reason", "Other"),
    ("bin_reason", "null"), ("experience_years", -1), ("experience_years", True),
    ("experience_years", "2"), ("experience_years", float("inf")), ("experience_years", float("nan")),
    ("summary", " "), ("subject_area", 1), ("reason", None), ("decision", "BIN"),
    ("unexpected", "private"),
])
def test_invalid_response_values(field, value):
    data = valid_payload()
    data[field] = value
    with pytest.raises(AIResponseError) as exc:
        parse_screening_response(json.dumps(data))
    assert "private" not in str(exc.value)


@pytest.mark.parametrize("text", ["not JSON", "[]", "{}", "{", '{"decision":"KEEP","decision":"BIN"}', "```json\n{}\n```"])
def test_malformed_or_unexpected_response(text):
    with pytest.raises(AIResponseError):
        parse_screening_response(text)


def test_import_without_credentials_or_legacy_dependencies():
    root = Path(__file__).resolve().parents[1]
    source = """
import builtins, sys
sys.path.insert(0, sys.argv[1])
original = builtins.__import__
def guard(name, *args, **kwargs):
    if name.split('.', 1)[0] in {'openai', 'Filter', 'config', 'database', 'PySide6', 'selenium'}:
        raise AssertionError(name)
    return original(name, *args, **kwargs)
builtins.__import__ = guard
from jobtool.services.ai_screening import AIScreeningWorkflow
from jobtool.services.ai_screening_provider import OpenAIScreeningProvider
assert OpenAIScreeningProvider(lambda: (_ for _ in ()).throw(AssertionError('key requested')))
"""
    result = subprocess.run([sys.executable, "-c", source, str(root / "src")], cwd=root,
                            capture_output=True, text=True, timeout=15)
    assert result.returncode == 0, result.stderr
