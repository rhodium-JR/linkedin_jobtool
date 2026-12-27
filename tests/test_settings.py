"""Round 6A synthetic settings regression; no real configuration or provider calls."""
import os
from pathlib import Path
import shutil
import json
import threading
from types import SimpleNamespace
import pytest
os.environ.setdefault('QT_QPA_PLATFORM','offscreen')
from PySide6.QtWidgets import QApplication,QMessageBox,QLabel,QLineEdit
from PySide6.QtGui import QFont,QFontDatabase
from jobtool.services.settings_config import (BY_KEY,SettingsError,EditConflict,load_item,safe_save,backup_versions,parse_rules,parse_searches,
    edit_rules,edit_searches,validate_item,rule_duplicates,env_values,env_snapshot,replace_env)
from jobtool.services.filter_config import FilterConfigService
from jobtool.services.search_config import SearchConfigService
from jobtool.services.ai_screening_config import AIScreeningConfigService,OpenAIConfigurationSource,AIRequestSettings
from jobtool.services.application_config import ApplicationConfigurationService
from jobtool.services.matching_config import MatchingConfigService
from jobtool.services.candidate_evidence import SourceOrigin
from jobtool.qt_preferences import InterfacePreferences
from jobtool.ui import MainWindow
from jobtool.qt_screening import ScreeningPhase
from test_ui_filtering import wait_idle,wait_until,FakeFactory,write_config
from test_candidate_evidence import PROFILE_TEXT

ROOT=Path(__file__).resolve().parents[1]

@pytest.fixture
def root(tmp_path,monkeypatch):
    root=tmp_path/'synthetic';root.mkdir()
    shutil.copytree(ROOT/'examples',root/'examples')
    shutil.copytree(ROOT/'defaults'/'example_profile',root/'defaults'/'example_profile')
    for key in ('OPENAI_API_KEY','FILTER_MODEL','MATCHING_MODEL','APPLICATION_MODEL','OPENAI_BASE_URL','OPENAI_ORG_ID','OPENAI_PROJECT_ID','LINKEDIN_PROFILE_DIR','FILTER_MAX_ATTEMPTS','MATCHING_MAX_ATTEMPTS','APPLICATION_TIMEOUT_SECONDS'):
        monkeypatch.delenv(key,raising=False)
    (root/'.env').write_text('OPENAI_API_KEY=synthetic-credential-1234\n# Keep this comment\n',encoding='utf-8')
    return root


def save_item(root,key,snap,text,**kwargs):
    item=BY_KEY[key]
    return safe_save(root,snap,text,validator=lambda t:validate_item(item,t),**kwargs)


def test_search_override_and_existing_format(root):
    item=BY_KEY['searches'];snap=load_item(root,item);original=snap.path.read_bytes();assert snap.origin is SourceOrigin.EXAMPLE
    rows=parse_searches(snap.text);replacement=(('New search','UK','https://www.linkedin.com/jobs/search/?keywords=physics'),rows[0])
    content=edit_searches(snap.text,replacement)
    with pytest.raises(SettingsError,match='Confirm'):save_item(root,'searches',snap,content)
    save_item(root,'searches',snap,content,create_override=True)
    assert snap.path.read_bytes()==original and [x.name for x in SearchConfigService(root).load()]==['New search',rows[0][0]]
    current=load_item(root,item);save_item(root,'searches',current,edit_searches(current.text,replacement[:1]))
    assert len(SearchConfigService(root).load())==1 and backup_versions(root,item)[0].read_bytes()==current.raw
    with pytest.raises(SettingsError):edit_searches(current.text,(('x','UK','file:///x'),))


def test_all_filter_categories_order_normalisation_and_comments(root):
    item=BY_KEY['rules'];snap=load_item(root,item);original=snap.path.read_bytes()
    base=parse_rules(snap.text);rows=((('Café','first'),('CAFE\u0301','duplicate')),(('description','reason'),),(('location','reason'),),(('company','reason'),))
    text=edit_rules(snap.text,rows);assert rule_duplicates(rows[0])=={1};save_item(root,'rules',snap,text,create_override=True)
    assert snap.path.read_bytes()==original
    loaded=FilterConfigService(root).load();assert loaded.title==rows[0] and loaded.description==rows[1] and loaded.location==rows[2] and loaded.company==rows[3]
    changed=edit_rules(text,((rows[0][1],rows[0][0]),*rows[1:]));assert parse_rules(changed)[0][0]==rows[0][1]
    current=load_item(root,item);save_item(root,'rules',current,changed);assert FilterConfigService(root).load().fingerprint!=loaded.fingerprint
    with pytest.raises(ValueError):edit_rules(changed,((('','reason'),),*rows[1:]))
    annotated='def get_filters():\n    title = [\n        # keep this comment\n        ("first", "reason"),\n    ]\n    return title, [], [], []\n'
    assert '# keep this comment' in edit_rules(annotated,rows)


def test_unsupported_python_is_never_executed(root):
    custom='def get_filters():\n    print("should never execute")\n    return [], [], [], []\n'
    with pytest.raises(SettingsError,match='Unsupported'):parse_rules(custom)
    with pytest.raises(SettingsError,match='Unsupported'):edit_rules(custom,((),(),(),()))
    with pytest.raises(SettingsError,match='Unsupported'):parse_searches('def search_list():\n    return make_searches()\n')


def test_prompt_validation_unicode_backup_conflict(root,monkeypatch):
    item=BY_KEY['filter_prompt'];snap=load_item(root,item)
    with pytest.raises(ValueError):save_item(root,'filter_prompt',snap,'{title}',create_override=True)
    text='{preferences}\n{title}\n{description}\nCafé and \\LaTeX'
    save_item(root,'filter_prompt',snap,text,create_override=True)
    current=load_item(root,item);external=(text+'\nExternal').replace('\n','\r\n').encode('utf-8');current.path.write_bytes(external)
    with pytest.raises(EditConflict):save_item(root,'filter_prompt',current,text+'\nDraft')
    backup=save_item(root,'filter_prompt',current,text+'\nDraft',overwrite=True)
    assert backup.read_bytes()==external and b'\r\n' in current.path.read_bytes()
    before=current.path.read_bytes();current=load_item(root,item)
    monkeypatch.setattr('jobtool.services.settings_config.os.replace',lambda *_:(_ for _ in ()).throw(PermissionError()))
    with pytest.raises(SettingsError):save_item(root,'filter_prompt',current,text+'\nFailed draft')
    assert current.path.read_bytes()==before
    with pytest.raises(ValueError):validate_item(BY_KEY['P04'],'[[input:nonexistent]]')
    validate_item(BY_KEY['P04'],r'[[input:prepared_cv]] \LaTeX{}')
    with pytest.raises(ValueError):validate_item(BY_KEY['matching_prompt'],'{title} {description}')


def test_independent_ai_settings_and_precedence(root,monkeypatch):
    snap=env_snapshot(root);original=snap.raw
    new=replace_env(snap.text,{'FILTER_MODEL':'synthetic-filter','MATCHING_MODEL':'synthetic-matching','APPLICATION_MODEL':'synthetic-generation','FILTER_MAX_ATTEMPTS':'2','MATCHING_MAX_ATTEMPTS':'4','APPLICATION_TIMEOUT_SECONDS':'300'})
    backup=safe_save(root,snap,new);assert b'synthetic-credential-1234' not in backup.read_bytes()
    assert json.loads(backup.read_bytes())=={'version':1,'settings':{}}
    values,credential=env_values(root);assert credential and 'synthetic-credential-1234' not in repr(values)
    assert values['FILTER_MODEL']==('synthetic-filter','Private .env')
    config=AIScreeningConfigService(root).load();assert config.model=='synthetic-filter' and config.settings.max_attempts==2
    assert ApplicationConfigurationService(root).default_options().settings.timeout_seconds==300
    # The matching provider resolves the same request settings independently.
    src=OpenAIConfigurationSource(root);assert src.request_settings(src.read_dotenv(),'MATCHING').max_attempts==4
    with pytest.raises(ValueError):replace_env(new,{'FILTER_MAX_ATTEMPTS':'20'})
    with pytest.raises(SettingsError):replace_env(new,{'MATCHING_MODEL':'synthetic-credential-1234'})
    monkeypatch.setenv('MATCHING_MODEL','environment-model');assert env_values(root)[0]['MATCHING_MODEL']==('environment-model','Environment')
    with pytest.raises(SettingsError):replace_env(new,{'MATCHING_MODEL':'other'})
    assert not (root/'prompts').exists() # No bulk example copying.


def test_known_credential_in_prompt_not_read_or_saved(root):
    item=BY_KEY['filter_prompt'];snap=load_item(root,item)
    with pytest.raises(SettingsError,match='credential'):save_item(root,'filter_prompt',snap,'{title} {description} {preferences} synthetic-credential-1234',create_override=True)
    snap.target.parent.mkdir();snap.target.write_text('synthetic-credential-1234',encoding='utf-8')
    with pytest.raises(SettingsError,match='credential'):load_item(root,item)


@pytest.fixture
def desktop(root,tmp_path,monkeypatch):
    provider=FakeFactory();app=QApplication.instance() or QApplication([])
    font=Path(r'C:\Windows\Fonts\segoeui.ttf')
    if not QFontDatabase.families() and font.is_file():
        if QFontDatabase.addApplicationFont(str(font))>=0:app.setFont(QFont('Segoe UI',10))
    monkeypatch.setattr(QMessageBox,'question',lambda *a,**k:QMessageBox.StandardButton.Yes)
    (root/'prompts').mkdir();(root/'prompts/Candidate_Profile.txt').write_text(PROFILE_TEXT,encoding='utf-8')
    w=MainWindow(project_root=root,database_path=tmp_path/'canonical.sqlite3',ai_provider_factory=provider)
    w.show();wait_idle(w,timeout=20)
    yield w,provider
    if w.busy:wait_idle(w,timeout=20)
    if w.settings_dialog:w.settings_dialog.reject()
    wait_idle(w,timeout=20);w.close();QApplication.processEvents()


def select(w,dialog,category,key=None):
    dialog.open_category(category,key);wait_idle(w,timeout=20);assert not dialog.loading


def test_settings_native_navigation_edit_and_gate(desktop,monkeypatch):
    w,provider=desktop;root=w.project_root
    w.open_settings('General');wait_idle(w,timeout=20);d=w.settings_dialog;assert d is not None and d.isVisible()
    sizes=((820,600),) if os.environ.get("JOBTOOL_SETTINGS_MIN_ONLY") else ((820,600),(1040,700),(1248,704))
    for width,height in sizes:
        w.resize(width,height);d.resize(width-30,height-45);QApplication.processEvents();assert w.width()==width and w.height()==height; assert d.width()<=width and d.height()<=height
        select(w,d,'General');assert d.close_button.isVisible();assert d.save_button.isVisible()
        folder=os.environ.get('JOBTOOL_SETTINGS_SCREENSHOTS')
        if folder:assert d.grab().save(str(Path(folder)/f'Settings_{width}x{height}.png'))
        for category,key,name in [('Filtering','rules','Filter_terms'),('Prompt Manager','P04','Prompt_Manager')]:
            select(w,d,category,key);assert d.editor is not None and d.close_button.isVisible() and d.save_button.isVisible()
            if folder:assert d.grab().save(str(Path(folder)/f'{name}_{width}x{height}.png'))
    select(w,d,'Scraping','searches');before=d.editor.values();d.editor.duplicate();d.editor.current().selectRow(0);d.editor.duplicate();assert len(d.editor.values())>=len(before)+1
    d.revert();wait_idle(w,timeout=20)
    select(w,d,'Filtering','rules');d.editor.paste_text('First\nSecond\tAnother reason');assert d.dirty();d.save();wait_idle(w,timeout=20)
    assert root.joinpath('filters/Basic_filters.py').exists() and not d.dirty()
    select(w,d,'Prompt Manager','P01');d.editor.appendPlainText('\nBritish English and Café');d.save();wait_idle(w,timeout=20);assert (root/'prompts/application_pipeline/P01.txt').exists()
    select(w,d,'AI configuration');assert not any('synthetic-credential-1234' in x.text() for x in d.findChildren(QLineEdit)+d.findChildren(QLabel))
    monkeypatch.setenv('FILTER_MODEL','environment-controlled');select(w,d,'AI configuration');assert not d.fields['FILTER_MODEL'].isEnabled()
    d.fields['MATCHING_MODEL'].setText('new-matching-model');d.save();wait_idle(w,timeout=20);assert env_values(root)[0]['MATCHING_MODEL'][0]=='new-matching-model'
    d.reject();wait_idle(w,timeout=20);assert w.settings_dialog is None
    w.filtering_panel.phase=ScreeningPhase.CONFIRMING;w.update_actions();assert not w.settings_button.isEnabled();w.open_settings();assert w.settings_dialog is None
    w.filtering_panel.phase=ScreeningPhase.IDLE;w.update_actions();assert provider.started==0


def test_preferences_persist_no_ids_and_reset(desktop):
    w,provider=desktop;p=w.interface_preferences;p.enabled=dict.fromkeys(('jobs','dashboard','analytics'),True)
    w.jobs_panel.search.setText('synthetic text');w.jobs_panel.minimum_score.setValue(70);w.analytics_panel.company.setText('Synthetic employer');w.dashboard_panel.period.setCurrentIndex(1)
    p.save(explicit=True);w.jobs_panel.reset_filters();w.analytics_panel.reset_filters();w.dashboard_panel.period.setCurrentIndex(0)
    restored=InterfacePreferences(w);restored.restore();assert w.jobs_panel.search.text()=='synthetic text' and w.jobs_panel.minimum_score.value()==70
    assert w.analytics_panel.company.text()=='Synthetic employer' and w.dashboard_panel.period.currentIndex()==1
    w.jobs_panel.dashboard_ids=frozenset({999});restored.save(explicit=True);assert '999' not in restored.path.read_text(encoding='utf-8')
    restored.reset();assert not any(restored.enabled.values()) and w.jobs_panel.dashboard_ids is None
    restored.path.write_text('{invalid',encoding='utf-8');assert InterfacePreferences(w).problem


def test_readiness_and_plan_invalidation_after_save(desktop,monkeypatch):
    from jobtool.readiness import readiness,screening_identity,matching_identity
    w,provider=desktop;root=w.project_root
    token=w.verification.current_token(root)
    screening=AIScreeningConfigService(root).load();matching=MatchingConfigService(root).inspect().snapshot
    assert matching is not None
    w.verification.record('screening',screening_identity(screening),'verified',token=token,trusted=True)
    w.verification.record('matching',matching_identity(matching),'verified',token=token,trusted=True)
    assert {c.name:c.state for c in readiness(root,w.verification,database_ready=True)}['AI screening']=='Green'
    w.filtering_panel.plan=SimpleNamespace(credentials_available=True);w.matching_panel.plan=object()
    w.open_settings('Filtering','filter_prompt');wait_idle(w,timeout=20);d=w.settings_dialog
    d.editor.appendPlainText('\nSynthetic changed screening instructions');d.save();wait_idle(w,timeout=20)
    assert w.filtering_panel.plan is None and w.matching_panel.plan is None
    states={c.name:c.state for c in readiness(root,w.verification,database_ready=True)}
    assert states['AI screening']=='Amber' and states['Matching']=='Green'
    select(w,d,'Matching','evidence');assert not d.fields['cv'].isChecked() and not d.fields['skills'].isChecked()
    d.fields['skills'].setChecked(True);d.save();assert w.matching_panel.include_skills.isChecked() and not w.matching_panel.include_cv.isChecked()
    select(w,d,'Prompt Manager','P02');d.editor.appendPlainText('\nUnsaved draft');draft=d.editor.toPlainText()
    monkeypatch.setattr(QMessageBox,'question',lambda *a,**k:QMessageBox.StandardButton.No)
    d.sidebar.setCurrentRow(0);assert d.category=='Prompt Manager' and d.editor.toPlainText()==draft
    monkeypatch.setattr(QMessageBox,'question',lambda *a,**k:QMessageBox.StandardButton.Yes)
    monkeypatch.setattr('jobtool.qt_settings.safe_save',lambda *a,**k:(_ for _ in ()).throw(SettingsError('Synthetic write failure')))
    d.save();wait_idle(w,timeout=20);assert d.editor.toPlainText()==draft and d.dirty() and 'failure' in d.status.text()
    d.reject();wait_idle(w,timeout=20);assert provider.started==0
