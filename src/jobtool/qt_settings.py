"""Idle-only native Settings, sharing the global background task gate."""
from __future__ import annotations
from .qt_help import information_button,set_help
from .runtime_paths import resource_path, VERSION
import json
from pathlib import Path
from PySide6.QtCore import Qt, QSignalBlocker
from PySide6.QtGui import QFontDatabase
from PySide6.QtWidgets import (QCheckBox,QComboBox,QDialog,QFileDialog,QFormLayout,QHBoxLayout,QInputDialog,
    QLineEdit,QListWidget,QMessageBox,QPlainTextEdit,QScrollArea,QVBoxLayout,QWidget,QProgressBar)
from .qt_settings_editors import LiteralEditor,label,button,yes,open_path
from .services.settings_config import (AI_PREFIXES,MATERIAL_KEYS,ITEMS,BY_KEY,CATEGORIES,SettingsError,FileSnapshot,
    load_item,safe_save,backup_versions,read_bytes,decode,validate_item,parse_rules,parse_searches,edit_rules,edit_searches,
    env_snapshot,env_values,replace_env,literal_rows,credential_in_text)
from .services.candidate_evidence import SourceOrigin
from .services.application_materials import MaterialRole,read_source,reject_fictional
from .services.application_templates import inspect_template
from .services.application_external import EditorSettings
from .services.application_compilation import CompilerSettings
from .services.tasks import TaskState
from .data import database_schema_version
from .qt_preferences import FLAGS
from .qt_backup import BackupPanel


class SettingsDialog(QDialog):
    def __init__(self,window):
        super().__init__(window);self.window=window;self.root=window.project_root;self.setWindowTitle('Settings');self.resize(790,550);self.setMinimumSize(690,510)
        self.setWindowModality(Qt.WindowModality.ApplicationModal)
        self.loading=False;self.snapshot=None;self.item=None;self.editor=None;self._baseline=None;self.category='';self._choice='';self.fields={}
        outer=QVBoxLayout(self);outer.setContentsMargins(9,9,9,9);outer.setSpacing(5)
        heading=label('Settings');heading.setObjectName('heading');outer.addWidget(heading)
        main=QHBoxLayout();outer.addLayout(main,1);self.sidebar=QListWidget();self.sidebar.setFixedWidth(164);self.sidebar.addItems(tuple("Appearance & prefs" if c=='Appearance and preferences' else c for c in CATEGORIES));self.sidebar.item(CATEGORIES.index('Appearance and preferences')).setToolTip('Appearance and preferences');self.sidebar.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff);main.addWidget(self.sidebar)
        right=QVBoxLayout();main.addLayout(right,1);self.section=label();self.section.setObjectName('section')
        section_row=QHBoxLayout();section_row.addWidget(self.section,1)
        self.help_button=information_button(self,"Settings","Changes are local to this workspace. Review and save your draft to apply it.")
        section_row.addWidget(self.help_button);right.addLayout(section_row)
        self.choice=QComboBox();right.addWidget(self.choice);self.choice.currentIndexChanged.connect(self.switch_choice)
        self.scroll=QScrollArea();self.scroll.setWidgetResizable(True);self.scroll.setFrameShape(QScrollArea.Shape.NoFrame);right.addWidget(self.scroll,1)
        self.status=label();outer.addWidget(self.status)
        self.maintenance_progress=QProgressBar();self.maintenance_progress.setRange(0,0);self.maintenance_progress.hide();outer.addWidget(self.maintenance_progress)
        footer=QHBoxLayout();outer.addLayout(footer);self.revert_button=button('Revert draft',self.revert,footer);footer.addStretch()
        self.cancel_maintenance=button('Cancel operation',window.request_background_cancellation,footer);self.cancel_maintenance.hide()
        self.save_button=button('Save',lambda:self.save(),footer);self.close_button=button('Close',self.reject,footer);self.sidebar.currentRowChanged.connect(self.switch_category)

    def open_category(self,category='General',key=None):
        if self.window.maintenance_blocked:category='Backup & storage'
        if category not in CATEGORIES:category='General'
        with QSignalBlocker(self.sidebar):self.sidebar.setCurrentRow(CATEGORIES.index(category))
        self.load_category(category,key)

    def switch_category(self,index):
        if index<0 or self.loading:return
        if self.window.maintenance_blocked:return
        if not self.discard():
            with QSignalBlocker(self.sidebar):self.sidebar.setCurrentRow(CATEGORIES.index(self.category))
            return
        self.load_category(CATEGORIES[index])

    def load_category(self,category,key=None):
        self.category=category;self.section.setText(category);self.item=None;choices=[]
        set_help(self.help_button,category,("Edit one active prompt at a time. Examples are not personal evidence. Saving changes affects future plans; existing assessment and document history remains intact." if category=="Prompt Manager" else "Changes apply to this local workspace after saving. Existing application records and documents are retained. Backup and storage operations need explicit confirmation."))
        if category=='Scraping':choices=[('Search list','searches'),('LinkedIn browser profile','browser')]
        elif category in ('Filtering','Matching'):
            choices=[(i.title,i.key) for i in ITEMS if i.category==category]
            if category=='Matching':choices.append(('Evidence selections','evidence'))
        elif category=='Applications':choices=[('Application materials','materials'),('LaTeX editor and compiler','tools'),('Feedback notes','feedback'),('Application prompts','application_prompts')]
        elif category=='Prompt Manager':choices=[(f'{i.category} / {i.title}',i.key) for i in ITEMS if i.editor=='text' and i.key not in ('skills','feedback')]
        with QSignalBlocker(self.choice):
            self.choice.clear()
            for title,value in choices:self.choice.addItem(title,value)
            if key and self.choice.findData(key)>=0:self.choice.setCurrentIndex(self.choice.findData(key))
        self.choice.setVisible(bool(choices));self._choice=self.choice.currentData() or category;self.load_page()

    def switch_choice(self,_index):
        if self.loading:return
        if not self.discard():
            with QSignalBlocker(self.choice):self.choice.setCurrentIndex(self.choice.findData(self._choice))
            return
        self._choice=self.choice.currentData();self.load_page()

    def body(self):
        w=QWidget();layout=QVBoxLayout(w);layout.setContentsMargins(4,4,4,4);layout.setSpacing(5);self.scroll.setWidget(w);return layout

    def load_page(self):
        key=self._choice;self.snapshot=None;self.editor=None;self.fields={};self._baseline=None;self.item=BY_KEY.get(key);self.status.setText('Loading local configuration…')
        layout=self.body();layout.addWidget(label('Reading local configuration…'));layout.addStretch()
        if self.item is not None:
            item=self.item
            def work():
                snap=load_item(self.root,item);error='';rows=None
                try:
                    if item.editor=='rules':rows=literal_rows(snap.text,'rules') if snap.raw is not None else ((),(),(),())
                    elif item.editor=='search':rows=literal_rows(snap.text,'search') if snap.raw is not None else ()
                    validate_item(item,snap.text) if snap.raw is not None else None
                except ValueError as exc:error=str(exc)
                return snap,rows,error
            self.run('Reading configuration editor',work,self.file_loaded)
        elif key=='General':
            def general():
                workspace=self.window.application_workspace_factory(self.window.db_path,self.root)
                try:parent=workspace.folders.preferred_parent()
                except ValueError:parent=workspace.folders.default
                return parent,database_schema_version(self.window.db_path) if self.window._db_available else None
            self.run('Reading workspace configuration',general,self.general_loaded)
        elif key in ('AI configuration','browser','materials'):self.run('Reading private settings',lambda:(env_snapshot(self.root),*env_values(self.root)),self.env_loaded)
        elif key=='tools':
            def tools():
                path=self.root/'user_data'/'application_tools.json';raw=read_bytes(path)
                data=self.window.application_workspace_factory(self.window.db_path,self.root).tool_settings()
                return FileSnapshot(path,path,SourceOrigin.LOCAL,raw,raw),data
            self.run('Reading external tool settings',tools,self.tools_loaded)
        elif key=='evidence':self.evidence_loaded()
        elif key=='application_prompts':
            layout=self.body();layout.addWidget(label('Application generation prompts P01–P10 are managed in Prompt Manager.'));button('Open Prompt Manager',lambda:self.open_category('Prompt Manager','P01'),layout);layout.addStretch();self.status.clear();self.update_actions()
        elif key=='Backup & storage':
            layout=self.body();layout.addWidget(BackupPanel(self));self.update_actions()
        else:self.appearance_loaded()

    def run(self,description,work,loaded,*,failure=None):
        if self.window.busy or self.loading:return
        self.loading=True;self.update_actions()
        def done(result):
            self.loading=False
            if result.state is TaskState.SUCCEEDED:
                loaded(result.value)
                if not self.loading and getattr(self,'_save_feedback',None):
                    self.status.setText(self._save_feedback+' '+self.status.text());self._save_feedback=None
            elif failure is not None:failure(result)
            else:self.status.setText(self.error_text(result))
            self.update_actions()
        # Private contents remain in the temporary editor, not retained task history.
        self.window.run_background(description,lambda _ctx:work(),None,result_callback=done,silent=True)

    @staticmethod
    def error_text(result):
        allowed={'SettingsError','EditConflict','ApplicationError','StorageError','AIScreeningConfigError','ApplicationPreparationError','FilterConfigError','MatchingConfigError','CandidateEvidenceError','MaterialError','TemplateError'}
        return result.error_message if result.error_type in allowed else 'Configuration operation failed. Draft retained; check permissions or edit externally.'

    def file_loaded(self,result):
        self.snapshot,rows,error=result;item=self.item;layout=self.body()
        source='Shipped example (read-only default)' if self.snapshot.origin is SourceOrigin.EXAMPLE else 'Private configuration' if self.snapshot.raw is not None else 'Missing private configuration'
        layout.addWidget(label(f'{source} | {"Required" if item.required else "Optional"}'))
        path=label(str(self.snapshot.path));path.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse);layout.addWidget(path)
        if item.description:layout.addWidget(label(item.description))
        actions=QHBoxLayout();layout.addLayout(actions);button('Open externally',lambda:open_path(self,self.snapshot.path),actions)
        if item.editor!='external':
            if item.example:button('Restore default',self.restore_default,actions)
            button('Backup history',self.restore_backup,actions)
        actions.addStretch()
        if item.editor=='external':
            preview=QPlainTextEdit(self.snapshot.text);preview.setReadOnly(True);layout.addWidget(preview,1)
            self.status.setText(error or 'Read-only source preview; open externally to edit.');return
        if item.editor in ('rules','search'):
            if rows is None:layout.addWidget(label(error));layout.addStretch();self.status.setText('Integrated editing unavailable for this source.');return
            self.editor=LiteralEditor(item.editor,rows,self.draft_changed);layout.addWidget(self.editor,1);self._baseline=self.editor.values()
        else:
            search=QHBoxLayout();self.find_text=QLineEdit();self.find_text.setPlaceholderText('Find in document');search.addWidget(self.find_text,1);button('Find next',self.find_next,search);layout.addLayout(search)
            self.editor=QPlainTextEdit();self.editor.setFont(QFontDatabase.systemFont(QFontDatabase.SystemFont.FixedFont));self.editor.setPlainText(self.snapshot.text);layout.addWidget(self.editor,1)
            self.count=label();layout.addWidget(self.count);self._baseline=self.editor.toPlainText();self.editor.textChanged.connect(self.draft_changed);self.draft_changed()
        self.status.setText(error or 'Structural checks only; saving does not run any workflow.');self.update_actions()

    def find_next(self):
        if self.find_text.text() and not self.editor.find(self.find_text.text()):
            cursor=self.editor.textCursor();cursor.movePosition(cursor.MoveOperation.Start);self.editor.setTextCursor(cursor);self.editor.find(self.find_text.text())

    def restore_default(self):
        if self.editor and yes(self,'Restore shipped default','Replace the unsaved draft with the shipped example? Save separately to make it your private override.'):
            self.run('Reading shipped default',lambda:decode(read_bytes(resource_path(self.root,self.item.example))),self.replace_draft)

    def restore_backup(self):
        if not self.editor:return
        def choose(paths):
            if not paths:self.status.setText('No backup versions yet.');return
            names=[p.name for p in paths];name,ok=QInputDialog.getItem(self,'Configuration backup history','Load a previous version into the draft; save separately.',names,0,False)
            if ok and self.discard():self.run('Reading selected backup',lambda:decode(read_bytes(paths[names.index(name)])),self.replace_draft)
        self.run('Listing private configuration backups',lambda:backup_versions(self.root,self.item),choose)

    def replace_draft(self,text):
        if credential_in_text(self.root,text):self.status.setText("A configured credential appears in this version; review externally.");return
        if isinstance(self.editor,QPlainTextEdit):self.editor.setPlainText(text)
        elif self.item.editor in ('search','rules'):
            try:rows=parse_rules(text) if self.item.editor=='rules' else parse_searches(text)
            except ValueError:self.status.setText('Backup or default is not a supported literal configuration.');return
            for i,t in enumerate(self.editor.tables):
                with QSignalBlocker(t):
                    t.setRowCount(0)
                    for row in rows[i] if self.item.editor=='rules' else rows:self.editor.append(t,row)
            self.editor.modified()

    def general_loaded(self,result):
        parent,version=result;layout=self.body()
        for title,path in (('Active database',self.window.db_path),('Configuration root',self.root),('Application output folder',parent)):
            layout.addWidget(label(title));row=QHBoxLayout();row.addWidget(label(str(path)),1);button('Open folder',lambda _=False,p=path if title!='Active database' else path.parent:open_path(self,p),row)
            if title=='Application output folder':button('Change folder',lambda:self.choose_parent(parent),row)
            layout.addLayout(row)
        layout.addWidget(label(f'Schema version: {version if version is not None else "Unavailable"} | LinkedIn Job Tool {VERSION}'))
        layout.addWidget(label('Workspace readiness: '+self.window.readiness_button.text()))
        from .startup import logs_directory
        button('Open logs location',lambda:open_path(self,logs_directory()),layout)
        layout.addWidget(label('Changing this folder affects new applications only. Use Backup & storage to relocate existing folders or the database.'))
        layout.addStretch();self.status.setText('Read-only workspace information.');self.update_actions()

    def choose_parent(self,current):
        path=QFileDialog.getExistingDirectory(self,'Choose application output folder',str(current))
        if path:self.run('Saving application folder preference',lambda:self.window.application_workspace_factory(self.window.db_path,self.root).folders.save_parent(path),lambda _:self.load_page())

    def env_loaded(self,result):
        self.snapshot,values,credential=result;layout=self.body();key=self._choice
        if key=='AI configuration':
            layout.addWidget(label('OpenAI API credential: '+('Configured (not verified)' if credential else 'Missing or unset')+' | Manage credentials externally in the private .env or environment.'))
            layout.addWidget(label('Environment-controlled settings are read-only. No API test or request is made.'))
            for prefix,title in zip(AI_PREFIXES,('AI screening','Matching','Application generation')):
                h=label(title);h.setObjectName('section');layout.addWidget(h);form=QFormLayout();layout.addLayout(form)
                for field,caption in (('MODEL','Model'),('TIMEOUT_SECONDS','Timeout (seconds)'),('MAX_ATTEMPTS','Maximum attempts'),('REASONING_EFFORT','Reasoning (blank = default)'),('MAX_OUTPUT_TOKENS','Output limit (blank = default)'),('INITIAL_BACKOFF_SECONDS','Initial backoff (seconds)'),('MAX_BACKOFF_SECONDS','Maximum backoff (seconds)')):
                    self.env_field(form,prefix+'_'+field,caption,values)
        elif key=='browser':
            layout.addWidget(label('Persistent LinkedIn Chrome profile. Do not run multiple scraping sessions. Saving never starts Chrome or signs in.'))
            form=QFormLayout();layout.addLayout(form);self.env_field(form,'LINKEDIN_PROFILE_DIR','Browser profile directory',values,browse='dir')
        else:
            layout.addWidget(label('Default files for future generation reviews. Optional materials remain explicitly selected in Preparation; the archive is never automatically used as evidence.'))
            form=QFormLayout();layout.addLayout(form)
            for attr,caption in (('master_cv','Master CV (required)'),('cover_template','Cover-letter template (required)'),('transferable_skills','Transferable skills (optional)'),('historical_directory','Cover-letter archive (optional)'),('feedback','Feedback notes (optional)')):
                self.env_field(form,MATERIAL_KEYS[attr],caption,values,browse='dir' if attr=='historical_directory' else 'file')
            button('Open feedback editor',lambda:self.choice.setCurrentIndex(self.choice.findData('feedback')),layout)
        layout.addStretch();self._baseline=self.field_values();self.status.setText('Changes apply to future configuration; no automatic workflow execution.');self.update_actions()

    def env_field(self,form,key,title,values,browse=None):
        value,origin=values[key];edit=QLineEdit(value);edit.setEnabled(origin!='Environment');self.fields[key]=edit;edit.textChanged.connect(self.draft_changed)
        box=QVBoxLayout();row=QHBoxLayout();row.addWidget(edit,1);box.addLayout(row)
        source=label(origin);source.setStyleSheet('color:#9eafc1; font-size:9pt;');box.addWidget(source)
        if browse:
            def choose():
                path=(QFileDialog.getExistingDirectory(self,'Choose directory',edit.text()) if browse=='dir' else QFileDialog.getOpenFileName(self,'Choose material',edit.text(),'Materials (*.tex *.txt *.md)')[0])
                if path:edit.setText(path)
            browse_button=button('Browse',choose,row);browse_button.setEnabled(edit.isEnabled())
            button('Open',lambda:open_path(self,self.root/Path(edit.text())),row)
        form.addRow(title,box)

    def tools_loaded(self,result):
        self.snapshot,data=result;layout=self.body();layout.addWidget(label('Trusted local editor and pdfLaTeX only. Saving does not launch an editor or compiler.'))
        form=QFormLayout();layout.addLayout(form)
        for key,title,value in (('editor_executable','Editor executable',data.get('editor',{}).get('executable') or ''),('editor_arguments','Editor arguments (JSON list)',json.dumps(data.get('editor',{}).get('arguments',['{file}']),ensure_ascii=False)),('compiler_executable','Compiler executable',data.get('compiler',{}).get('executable') or ''),('compiler_timeout','Compiler timeout (seconds)',str(data.get('compiler',{}).get('timeout_seconds',45))),('compiler_passes','Compiler passes',str(data.get('compiler',{}).get('passes',1)))):
            edit=QLineEdit(value);self.fields[key]=edit;edit.textChanged.connect(self.draft_changed)
            if key.endswith('executable'):
                row=QHBoxLayout();row.addWidget(edit,1)
                def browse(checked=False,edit=edit):
                    path,_=QFileDialog.getOpenFileName(self,'Choose executable',edit.text(),'Executable (*.exe)')
                    if path:edit.setText(path)
                button('Browse',browse,row);form.addRow(title,row)
            else:form.addRow(title,edit)
        layout.addStretch();self._baseline=self.field_values();self.status.clear();self.update_actions()

    def evidence_loaded(self):
        panel=self.window.matching_panel;layout=self.body()
        layout.addWidget(label('Optional evidence must be deliberately selected. These choices apply only to the current session; no assessment is run.'))
        for key,title,checked in (('cv','Include Master CV',panel.include_cv.isChecked()),('skills','Include transferable skills',panel.include_skills.isChecked())):
            checkbox=QCheckBox(title);checkbox.setChecked(checked);checkbox.toggled.connect(self.draft_changed);self.fields[key]=checkbox;layout.addWidget(checkbox)
        guidance=QComboBox();guidance.addItems(('No guidance','Applicant comments file','Enter guidance in Matching'));guidance.setCurrentIndex(panel.guidance_combo.currentIndex());guidance.currentIndexChanged.connect(self.draft_changed);self.fields['guidance']=guidance;layout.addWidget(guidance)
        layout.addStretch();self._baseline=self.field_values();self.status.setText('Evidence is never enabled by editing a file.');self.update_actions()

    def appearance_loaded(self):
        layout=self.body();self.fields={};prefs=self.window.interface_preferences
        for key,title in zip(FLAGS,('Remember Job Database filters between launches','Remember Dashboard reporting period','Remember Analytics reporting period and filters')):
            checkbox=QCheckBox(title);checkbox.setChecked(prefs.enabled[key]);checkbox.toggled.connect(self.draft_changed);self.fields[key]=checkbox;layout.addWidget(checkbox)
        layout.addWidget(label('Job Database column visibility, order and widths are already remembered in its private column preferences. Use the Columns menu to customise them.'))
        button('Reset all interface preferences',self.reset_preferences,layout);layout.addStretch();self._baseline=self.field_values()
        self.status.setText('Unreadable preferences ignored; Save replaces them.' if prefs.problem else 'Only interface filters are remembered; never selections or reassessment authorisation.');self.update_actions()

    def reset_preferences(self):
        if not yes(self,'Reset preferences','Reset saved filters and Job Database columns to defaults, and turn remembering off?'):return
        try:self.window.interface_preferences.reset();self.appearance_loaded()
        except (ValueError,OSError):self.status.setText('Could not reset preferences.')

    def field_values(self):return {k:w.isChecked() if isinstance(w,QCheckBox) else w.currentIndex() if isinstance(w,QComboBox) else w.text() for k,w in self.fields.items()}
    def current_value(self):
        if isinstance(self.editor,QPlainTextEdit):return self.editor.toPlainText()
        if isinstance(self.editor,LiteralEditor):return self.editor.values()
        return self.field_values() if self.fields else None
    def dirty(self):return self._baseline is not None and self.current_value()!=self._baseline
    def draft_changed(self,*_):
        if isinstance(self.editor,QPlainTextEdit) and hasattr(self,'count'):
            text=self.editor.toPlainText();self.count.setText(f'{len(text.split()):,} words | {len(text):,} characters')
        self.update_actions()
    def update_actions(self):
        active=not self.loading and not self.window.busy
        self.sidebar.setEnabled(active and not self.window.maintenance_blocked);self.choice.setEnabled(active);self.scroll.setEnabled(active);self.close_button.setEnabled(active)
        self.cancel_maintenance.setVisible(self.category=='Backup & storage' and (self.window.background_cancellable or self.window.cancellation_requested));self.cancel_maintenance.setEnabled(self.window.background_cancellable)
        self.maintenance_progress.setVisible(self.category=='Backup & storage' and self.loading)
        example=bool(self.snapshot and self.snapshot.origin is SourceOrigin.EXAMPLE and self.editor is not None)
        self.save_button.setEnabled(active and self._baseline is not None and (self.dirty() or example or self._choice=='Appearance and preferences' and self.window.interface_preferences.problem))
        self.revert_button.setEnabled(active and self.dirty())
    def discard(self):return not self.dirty() or yes(self,'Unsaved settings','Discard the unsaved draft?')
    def revert(self):
        if self.discard():self.load_page()
    def reject(self):
        if not self.loading and not self.window.busy and self.discard():super().reject()
    def closeEvent(self,event):
        if self.loading or self.window.busy:event.ignore();return
        # QDialog.closeEvent invokes reject, including its unsaved-draft guard.
        super().closeEvent(event)

    def save(self,*,overwrite=False):
        if self.loading or self.window.busy or self._baseline is None:return
        key=self._choice;draft=self.current_value();snap=self.snapshot;item=self.item
        if key=='evidence':
            panel=self.window.matching_panel
            for control,value in ((panel.include_cv,draft['cv']),(panel.include_skills,draft['skills'])):
                with QSignalBlocker(control):control.setChecked(value)
            with QSignalBlocker(panel.guidance_combo):panel.guidance_combo.setCurrentIndex(draft['guidance'])
            panel._evidence_changed();self._baseline=draft;self.status.setText('Evidence choices updated for this session.');self.update_actions();return
        if key=='Appearance and preferences':
            try:
                self.window.interface_preferences.enabled=dict(draft);self.window.interface_preferences.save(explicit=True);self._baseline=draft;self.status.setText('Preferences saved.');self.update_actions()
            except (ValueError,OSError):self.status.setText('Preferences could not be saved.')
            return
        create=bool(snap and snap.origin is SourceOrigin.EXAMPLE)
        if create and not overwrite and not yes(self,'Create private override',f'Save your private version in {item.local}? The shipped example remains unchanged.'):return
        updates={k:v for k,v in draft.items() if v!=self._baseline.get(k)} if isinstance(draft,dict) else None
        if key in ('materials','browser','AI configuration'):
            def work():
                current=env_snapshot(self.root) if overwrite else snap
                if key=='materials':self.validate_material_changes(updates)
                if key=='browser' and updates.get('LINKEDIN_PROFILE_DIR'):
                    path=self.root/Path(updates['LINKEDIN_PROFILE_DIR']).expanduser()
                    if path.exists() and not path.is_dir():raise SettingsError('Browser profile must be a directory')
                return safe_save(self.root,current,replace_env(current.text,updates))
        elif key=='tools':
            def work():
                current=snap
                if overwrite:
                    raw=read_bytes(snap.path);current=FileSnapshot(snap.path,snap.target,snap.origin,raw,raw)
                try:
                    arguments=json.loads(draft['editor_arguments'])
                    if not isinstance(arguments,list):raise ValueError
                    editor=EditorSettings(Path(draft['editor_executable']) if draft['editor_executable'].strip() else None,tuple(arguments))
                    compiler=CompilerSettings(Path(draft['compiler_executable']) if draft['compiler_executable'].strip() else None,int(draft['compiler_timeout']),int(draft['compiler_passes']))
                    data=json.loads(current.text) if current.raw is not None else {}
                    if not isinstance(data,dict):raise ValueError
                    data.update(editor={'executable':str(editor.executable) if editor.executable else None,'arguments':list(editor.arguments)},compiler={'executable':str(compiler.executable) if compiler.executable else None,'timeout_seconds':compiler.timeout_seconds,'passes':compiler.passes})
                except (ValueError,TypeError,KeyError):raise SettingsError('Invalid editor or compiler settings; editor arguments must include one separate {file}.') from None
                return safe_save(self.root,current,json.dumps(data,ensure_ascii=False,indent=2)+'\n')
        else:
            def work():
                text=edit_rules(snap.text,draft) if item.editor=='rules' else edit_searches(snap.text,draft) if item.editor=='search' else draft
                return safe_save(self.root,snap,text,validator=lambda t:validate_item(item,t),create_override=create,overwrite=overwrite)
        def failed(result):
            if result.error_type=='EditConflict':
                msg=QMessageBox(self);msg.setWindowTitle('External change detected');msg.setText('The file changed after loading. Reload it, keep the unsaved draft, or explicitly overwrite the conflicting settings after backup.')
                reload=msg.addButton('Reload',QMessageBox.ButtonRole.DestructiveRole);replace=msg.addButton('Overwrite after backup',QMessageBox.ButtonRole.AcceptRole);cancel=msg.addButton('Cancel',QMessageBox.ButtonRole.RejectRole);msg.setDefaultButton(cancel);msg.exec()
                if msg.clickedButton() is reload and self.discard():self.load_page()
                elif msg.clickedButton() is replace:self.save(overwrite=True)
                else:self.status.setText('External change: draft retained.')
            else:self.status.setText(self.error_text(result))
        def saved(backup):
            self._baseline=draft;self._save_feedback="Saved; previous version backed up." if backup else "Saved.";self.window.configuration_saved(key,tuple(updates or {}));self.load_page()
        self.run('Saving private configuration',work,saved,failure=failed)

    def validate_material_changes(self,updates):
        roles={'master_cv':MaterialRole.MASTER_CV,'cover_template':MaterialRole.TEMPLATE,'transferable_skills':MaterialRole.SUPPLEMENTARY,'feedback':MaterialRole.FEEDBACK}
        for attr,key in MATERIAL_KEYS.items():
            if key not in updates:continue
            text=updates[key].strip()
            if not text and attr=='feedback':continue
            if not text:raise SettingsError('Select a valid material path or directory')
            path=self.root/Path(text)
            if attr=='historical_directory':
                if not path.is_dir():raise SettingsError('Choose an existing cover-letter archive directory')
                continue
            source=read_source(path,attr,roles[attr],suffixes={'.tex'} if attr in ('master_cv','cover_template') else {'.txt','.md'},origin='explicit',allow_empty=attr=='feedback')
            reject_fictional(self.root,source)
            if attr in ('master_cv','cover_template'):inspect_template(source,cv=attr=='master_cv')
