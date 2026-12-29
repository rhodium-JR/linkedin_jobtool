"""Packaging invariants without access to the actual private workspace."""
import json
from pathlib import Path
import shutil
import sys

import pytest
from jobtool import runtime_paths as paths
from jobtool.services import workspace_maintenance as maintenance
from jobtool.services.search_config import SearchConfigService
from jobtool.services.filter_config import FilterConfigService
from jobtool.services.ai_screening_config import AIScreeningConfigService
from jobtool.services.candidate_evidence import CandidateEvidenceService
from jobtool.services.application_prompts import inspect_prompts, QUICK_STAGES
from jobtool.services.settings_config import BY_KEY, load_item
from jobtool.workspace_lock import WorkspaceLock, WorkspaceBusy


ROOT=Path(__file__).resolve().parents[1]


def test_frozen_resources_and_local_overrides(tmp_path, monkeypatch):
    program=tmp_path/'programme'; workspace=tmp_path/'private'; program.mkdir(); workspace.mkdir()
    shutil.copytree(ROOT/'examples',program/'examples'); shutil.copytree(ROOT/'defaults',program/'defaults')
    monkeypatch.setattr(sys,'frozen',True,raising=False)
    monkeypatch.setattr(sys,'_MEIPASS',str(program),raising=False)
    monkeypatch.setattr(sys,'executable',str(program/'LinkedInJobTool.exe'))
    assert paths.validate_workspace(workspace)==workspace.resolve()
    with pytest.raises(ValueError): paths.validate_workspace(program)
    assert SearchConfigService(workspace).load()
    assert FilterConfigService(workspace).load()
    assert AIScreeningConfigService(workspace).load()
    assert CandidateEvidenceService(workspace).inspect().snapshot is None
    prompts,checks=inspect_prompts(workspace,QUICK_STAGES)
    assert len(prompts)==len(QUICK_STAGES)
    snap=load_item(workspace,BY_KEY['searches'])
    assert snap.path.is_relative_to(program) and snap.target.is_relative_to(workspace)
    (workspace/'searches').mkdir()
    (workspace/'searches'/'Search_list.py').write_text("def search_list(): return [('Synthetic', 'UK', 'https://www.linkedin.com/jobs/search/?keywords=fixture')]",encoding='utf-8')
    assert SearchConfigService(workspace).load()[0].name=='Synthetic'
    assert paths.scrape_command()==(str(program/'LinkedInJobToolWorker.exe'),[])
    assert not (program/'user_data').exists()


def test_workspace_preference_and_missing_root(tmp_path, monkeypatch):
    monkeypatch.setenv('LOCALAPPDATA',str(tmp_path/'local'))
    old=tmp_path/'source';old.mkdir()
    assert paths.selected_workspace() is None
    paths.remember_workspace(old)
    assert paths.selected_workspace()==old
    old.rename(tmp_path/'moved')
    with pytest.raises(ValueError):paths.selected_workspace()
    assert not old.exists()
    assert paths.data_directory()==tmp_path/'local'/'LinkedInJobTool'


def test_relocated_pointer_retained(tmp_path):
    root=tmp_path/'private';(root/'user_data').mkdir(parents=True)
    other=tmp_path/'relocated.sqlite3';other.touch()
    maintenance.pointer(root).write_text(json.dumps({'version':1,'database':str(other)}))
    assert maintenance.active_database(root,tmp_path/'default.sqlite3')==other
    other.unlink()
    with pytest.raises(ValueError):maintenance.active_database(root,tmp_path/'default.sqlite3')
    assert not (tmp_path/'default.sqlite3').exists()


@pytest.mark.skipif(sys.platform!='win32',reason='Windows kernel mutex')
def test_exclusive_gui_and_worker_lock():
    with WorkspaceLock():
        with pytest.raises(WorkspaceBusy):
            with WorkspaceLock():pass
        with WorkspaceLock(worker=True):
            with pytest.raises(WorkspaceBusy):
                with WorkspaceLock(worker=True):pass
    with WorkspaceLock(worker=True):
        with pytest.raises(WorkspaceBusy):
            with WorkspaceLock():pass
    with WorkspaceLock():pass


def test_source_command_and_version():
    assert paths.scrape_command()==(sys.executable,['-m','jobtool.scrape_child'])
    assert paths.VERSION=='0.1.0-beta.1'
    assert paths.programme_root()==ROOT
