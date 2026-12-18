from __future__ import annotations

import importlib.util
import builtins
import json
import os
from pathlib import Path
import subprocess
import sys
import types

import pytest

from jobtool.services.filter_rules import (
    evaluate_basic_filters,
    matches_filter_phrase,
    normalise_filter_text,
)


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("  SENIOR\tScientist  ", "senior scientist"),
        ("ｐｈｄ", "phd"),  # NFKC compatibility characters.
        ("Café", "café"),
        ("Ph.D._Research", "ph d research"),
        ("one---two___three", "one two three"),
        (None, ""),
        ("!!!", ""),
    ],
)
def test_normalisation_preserves_legacy_text_rules(value, expected):
    assert normalise_filter_text(value) == expected


@pytest.mark.parametrize(
    ("text", "phrase", "expected"),
    [
        ("SENIOR scientist", "senior", True),
        ("ｐｈｄ research", "PhD", True),
        ("Café researcher", "CAFÉ", True),
        ("Role: Ph.D._Research", "ph d research", True),
        ("Role   in    Berlin", "in Berlin", True),
        ("Internship coordinator", "Intern", False),
        ("Preintern role", "intern", False),
        ("Senior scientist", "", False),
        ("Senior scientist", "   !!!  ", False),
    ],
)
def test_whole_phrase_matching_normalises_both_sides(text, phrase, expected):
    assert matches_filter_phrase(text, phrase) is expected


def _job(**overrides):
    values = {
        "title": "Research scientist",
        "description": "Develop scientific methods",
        "location": "Berlin",
        "company": "Example Labs",
    }
    values.update(overrides)
    return values


def test_basic_rules_follow_field_order_and_configured_rule_order():
    rules = {
        "title": [("Research", "title first"), ("Scientist", "title second")],
        "description": [("scientific methods", "description")],
        "location": [("Berlin", "location")],
        "company": [("Example Labs", "company")],
    }
    evaluate = lambda job: evaluate_basic_filters(
        job, rules["title"], rules["description"], rules["location"], rules["company"]
    )

    assert evaluate(_job()) == "title first"
    assert evaluate(_job(title="",)) == "description"
    assert evaluate(_job(title="", description="",)) == "location"
    assert evaluate(_job(title="", description="", location="")) == "company"
    assert evaluate(_job(title="", description="", location="", company="")) is None
    assert evaluate_basic_filters(_job(), [], [], [], []) is None


def test_public_example_rules_keep_their_existing_effect(tmp_path):
    path = Path(__file__).resolve().parents[1] / "examples" / "filters" / "Basic_filters.py"
    spec = importlib.util.spec_from_file_location("synthetic_example_filter_rules", path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    title, description, location, company = module.get_filters()

    assert evaluate_basic_filters(_job(title="PhD Researcher"), title, description, location, company) == "PhD position"
    assert evaluate_basic_filters(_job(title="Intern"), title, description, location, company) == "Internship"
    assert evaluate_basic_filters(_job(title="Internship coordinator"), title, description, location, company) is None
    assert evaluate_basic_filters(_job(title="Researcher", description="Intern role"), title, description, location, company) is None


def test_filter_rules_import_does_not_load_legacy_or_runtime_dependencies(monkeypatch):
    root = Path(__file__).resolve().parents[1]
    forbidden = {"Filter", "openai", "config", "database"}
    original_import = builtins.__import__

    def guarded_import(name, *args, **kwargs):
        if name.split(".", 1)[0] in forbidden:
            raise AssertionError(f"Unexpected import: {name}")
        return original_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", guarded_import)
    rules_path = root / "src" / "jobtool" / "services" / "filter_rules.py"
    spec = importlib.util.spec_from_file_location("isolated_filter_rules", rules_path)
    assert spec and spec.loader
    isolated = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(isolated)
    assert isolated.evaluate_basic_filters(_job(), [], [], [], []) is None


def test_direct_terminal_script_import_resolves_src_service_without_package_install(tmp_path):
    root = Path(__file__).resolve().parents[1]
    script = f'''\
import runpy, sys, types
config = types.ModuleType("config")
for name in ("ALL_JOBS_DB", "FILTER_MODEL", "FILTER_PROMPT", "LOG_FILE",
             "FILTERS_MODULE", "SEARCH_PREFERENCES_FILE", "EXAMPLE_SEARCH_PREFERENCES_FILE"):
    setattr(config, name, None)
config.FILTERS_MODULE = types.SimpleNamespace(get_filters=lambda: ([], [], [], []))
sys.modules["config"] = config
database = types.ModuleType("database")
for name in ("connect_database", "initialise_databases", "upsert_accepted_job", "remove_accepted_job"):
    setattr(database, name, lambda *args, **kwargs: None)
sys.modules["database"] = database
progress = types.ModuleType("progress_tracker")
progress.ProgressTracker = type("ProgressTracker", (), {{}})
sys.modules["progress_tracker"] = progress
openai = types.ModuleType("openai")
openai.OpenAI = lambda: object()
sys.modules["openai"] = openai
runpy.run_path({str(root / 'Filter.py')!r}, run_name="filter_import_probe")
assert "jobtool.services.filter_rules" in sys.modules
'''
    env = {
        "PATH": os.environ.get("PATH", ""),
        "SYSTEMROOT": os.environ.get("SYSTEMROOT", ""),
        "WINDIR": os.environ.get("WINDIR", ""),
        "PYTHONPATH": "",
        "PYTHONNOUSERSITE": "1",
    }
    result = subprocess.run(
        [sys.executable, "-c", script], cwd=tmp_path, env=env,
        capture_output=True, text=True, check=False,
    )
    assert result.returncode == 0, result.stderr


def _load_legacy_filter(monkeypatch, tmp_path, rules, *, ai_decision="KEEP", on_ai_call=None):
    output = tmp_path / "legacy-output"
    output.mkdir()
    prompt = tmp_path / "synthetic-filter-prompt.txt"
    prompt.write_text("{preferences}\n{title}\n{description}", encoding="utf-8")
    preferences = tmp_path / "synthetic-preferences.txt"
    preferences.write_text("Synthetic preferences", encoding="utf-8")

    config = types.ModuleType("config")
    config.ALL_JOBS_DB = output / "all_jobs.db"
    config.JOBS_DB = output / "jobs.db"
    config.OUTPUT_DIR = output
    config.FILTER_MODEL = "synthetic-model"
    config.FILTER_PROMPT = prompt
    config.LOG_FILE = output / "synthetic.log"
    config.SEARCH_PREFERENCES_FILE = preferences
    config.EXAMPLE_SEARCH_PREFERENCES_FILE = preferences
    config.FILTERS_MODULE = types.SimpleNamespace(get_filters=lambda: rules)
    monkeypatch.setitem(sys.modules, "config", config)

    database_path = Path(__file__).resolve().parents[1] / "database.py"
    database_spec = importlib.util.spec_from_file_location("database", database_path)
    assert database_spec and database_spec.loader
    database = importlib.util.module_from_spec(database_spec)
    monkeypatch.setitem(sys.modules, "database", database)
    database_spec.loader.exec_module(database)

    class FakeProgressTracker:
        def __init__(self, *_args, **_kwargs):
            pass

        def update(self, *_args, **_kwargs):
            pass

        def finish(self):
            pass

    progress = types.ModuleType("progress_tracker")
    progress.ProgressTracker = FakeProgressTracker
    monkeypatch.setitem(sys.modules, "progress_tracker", progress)

    ai_calls = []

    class FakeResponses:
        def create(self, *, model, input):
            ai_calls.append((model, input))
            if on_ai_call:
                on_ai_call(input)
            return types.SimpleNamespace(output_text=json.dumps({"decision": ai_decision}))

    class FakeOpenAI:
        def __init__(self):
            self.responses = FakeResponses()

    openai = types.ModuleType("openai")
    openai.OpenAI = FakeOpenAI
    monkeypatch.setitem(sys.modules, "openai", openai)

    filter_path = Path(__file__).resolve().parents[1] / "Filter.py"
    filter_spec = importlib.util.spec_from_file_location("synthetic_legacy_filter", filter_path)
    assert filter_spec and filter_spec.loader
    legacy_filter = importlib.util.module_from_spec(filter_spec)
    filter_spec.loader.exec_module(legacy_filter)
    database.initialise_databases()
    return legacy_filter, database, ai_calls


def _insert_job(database, linkedin_id, *, title, description="A synthetic description",
                location="Berlin", company="Example Labs", status="SCRAPED",
                rejected="N", rejection_point=None, rejection_reason=None,
                filter_reason=None, ai_decision=None):
    values = {
        "linkedin_id": linkedin_id,
        "title": title,
        "description": description,
        "location": location,
        "company": company,
        "processing_status": status,
        "rejected": rejected,
        "rejection_point": rejection_point,
        "rejection_reason": rejection_reason,
        "filter_reason": filter_reason,
        "ai_decision": ai_decision,
    }
    columns = ", ".join(values)
    marks = ", ".join("?" for _ in values)
    with database.connect_database(database.ALL_JOBS_DB) as connection:
        connection.execute(f"INSERT INTO jobs ({columns}) VALUES ({marks})", tuple(values.values()))


def _master_row(database, linkedin_id):
    with database.connect_database(database.ALL_JOBS_DB) as connection:
        if linkedin_id is None:
            row = connection.execute("SELECT * FROM jobs WHERE linkedin_id IS NULL").fetchone()
        else:
            row = connection.execute("SELECT * FROM jobs WHERE linkedin_id = ?", (linkedin_id,)).fetchone()
    return dict(row)


def test_legacy_filter_workflow_preserves_order_status_and_shortlist_behavior(monkeypatch, tmp_path):
    rules = ([("Intern", "Internship"), ("PhD", "PhD position")], [], [], [])
    snapshots = []

    def observe_ai_call(_prompt):
        snapshots.append(_master_row(database, "102")["processing_status"])

    legacy_filter, database, ai_calls = _load_legacy_filter(
        monkeypatch, tmp_path, rules, on_ai_call=observe_ai_call
    )
    _insert_job(database, None, title="Intern", status="SCRAPED")
    _insert_job(database, "104", title="", description="A description", status="SCRAPED")
    _insert_job(database, "105", title="Research Scientist", description="", status="SCRAPED")
    _insert_job(database, "101", title="Senior Intern / Researcher", status="AI_FILTERED",
                ai_decision="KEEP")
    database.upsert_accepted_job("101")
    with database.connect_database(database.JOBS_DB) as connection:
        connection.execute("UPDATE jobs SET match_score=87, match_status='COMPLETED' WHERE linkedin_id='101'")
    _insert_job(database, "102", title="Research Scientist", status="REJECTED_BASIC",
                rejected="Y", rejection_point="BASIC_FILTER", rejection_reason="Old exclusion",
                filter_reason="Old exclusion")
    _insert_job(database, "103", title="Research Scientist", status="AI_FILTERED",
                ai_decision="KEEP")

    legacy_filter.main()

    missing_id = _master_row(database, None)
    assert missing_id["processing_status"] == "SCRAPED"
    assert _master_row(database, "104")["processing_status"] == "SKIPPED_MISSING_DATA"
    assert _master_row(database, "104")["processing_error"] == "Missing title"
    assert _master_row(database, "105")["processing_status"] == "SKIPPED_MISSING_DATA"
    assert _master_row(database, "105")["processing_error"] == "Missing description"
    rejected = _master_row(database, "101")
    assert rejected["rejected"] == "Y"
    assert rejected["rejection_point"] == "BASIC_FILTER"
    assert rejected["rejection_reason"] == "Internship"
    assert rejected["filter_reason"] == "Internship"
    assert rejected["processing_status"] == "REJECTED_BASIC"
    assert rejected["prompted"] == "Y"
    assert rejected["processing_error"] is None
    assert rejected["last_processed"]
    # Legacy basic rejection does not clear prior AI analysis fields.
    assert rejected["ai_decision"] == "KEEP"
    with database.connect_database(database.JOBS_DB) as connection:
        assert connection.execute("SELECT 1 FROM jobs WHERE linkedin_id='101'").fetchone() is None

    # A formerly basic-rejected job that no longer matches proceeds to AI;
    # its state is changed to BASIC_FILTERED before the API adapter is called.
    assert snapshots == ["BASIC_FILTERED"]
    assert len(ai_calls) == 1
    accepted_again = _master_row(database, "102")
    assert accepted_again["processing_status"] == "AI_FILTERED"
    assert accepted_again["rejected"] == "N"
    assert accepted_again["rejection_point"] is None
    assert accepted_again["rejection_reason"] is None
    with database.connect_database(database.JOBS_DB) as connection:
        assert connection.execute("SELECT 1 FROM jobs WHERE linkedin_id='102'").fetchone()

    # A previously AI-screened job that passes basic rules is not screened again.
    assert _master_row(database, "103")["processing_status"] == "AI_FILTERED"
    assert len(ai_calls) == 1


def test_basic_rejection_precedes_previously_completed_status_check(monkeypatch, tmp_path):
    rules = ([ ("Intern", "Internship"), ("Research", "Research exclusion") ], [], [], [])
    legacy_filter, database, ai_calls = _load_legacy_filter(monkeypatch, tmp_path, rules)
    _insert_job(database, "201", title="Research Scientist", status="AI_FILTERED", ai_decision="KEEP")
    database.upsert_accepted_job("201")

    legacy_filter.main()

    row = _master_row(database, "201")
    assert row["processing_status"] == "REJECTED_BASIC"
    assert row["rejection_reason"] == "Research exclusion"
    assert ai_calls == []

