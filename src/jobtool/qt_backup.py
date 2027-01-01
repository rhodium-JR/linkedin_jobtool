"""Backup & storage presentation; maintenance is always a shared worker task."""
from pathlib import Path

from PySide6.QtWidgets import (QWidget,QVBoxLayout,QHBoxLayout,QFormLayout,QComboBox,QCheckBox,
    QSpinBox,QLineEdit,QListWidget,QMessageBox,QFileDialog,QInputDialog)
from .qt_settings_editors import label,button,yes,open_path
from .services import backup_schedule as schedule, workspace_maintenance as maintenance
from .services.workspace_backup import create_archive,verify_archive,config_inventory,PRIVATE_NOTICE,EXCLUSIONS
from .services.tasks import TaskState


LABELS={'database':'Database only','configuration':'Configuration only','complete':'Complete workspace'}


class BackupPanel(QWidget):
    def __init__(self,dialog):
        super().__init__();self.dialog=dialog;self.window=dialog.window;self.root=dialog.root;self.rows=[]
        self.data=schedule.defaults();layout=QVBoxLayout(self);layout.setContentsMargins(0,0,0,0);layout.setSpacing(5)
        self.notice=label(PRIVATE_NOTICE);layout.addWidget(self.notice)
        self.active=label('Active database: '+str(self.window.db_path));layout.addWidget(self.active)
        form=QFormLayout();layout.addLayout(form)
        row=QHBoxLayout();self.destination=QLineEdit();self.destination.setReadOnly(True);row.addWidget(self.destination,1);button('Choose…',self.choose_destination,row);form.addRow('Backup location',row)
        self.kind=QComboBox();self.auto_kind=QComboBox()
        for key,value in LABELS.items():self.kind.addItem(value,key);self.auto_kind.addItem(value,key)
        self.kind.setCurrentIndex(2);self.auto_kind.setCurrentIndex(2);form.addRow('Backup type',self.kind)
        self.coverage=label();layout.addWidget(self.coverage);self.kind.currentIndexChanged.connect(self.describe);self.describe()
        self.archive=QCheckBox('Include configured previous-letter archive (optional)');layout.addWidget(self.archive)
        actions=QHBoxLayout();layout.addLayout(actions);button('Create backup',self.create,actions);button('Verify…',self.verify,actions);button('Restore…',self.restore,actions);button('Open location',lambda:open_path(self,Path(self.destination.text())) if self.destination.text() else None,actions)
        self.last=label();layout.addWidget(self.last)
        self.history=QListWidget();self.history.setMinimumHeight(72);self.history.setMaximumHeight(110);layout.addWidget(self.history)
        actions=QHBoxLayout();layout.addLayout(actions);button('Refresh history',self.refresh,actions);button('Verify selected',self.verify_selected,actions)
        layout.addWidget(label('Automatic backups (only while the programme is idle)'))
        self.enabled=QCheckBox('Enable automatic backups');layout.addWidget(self.enabled)
        auto=QFormLayout();layout.addLayout(auto);self.frequency=QComboBox();self.frequency.addItems(('Daily','Weekly','Monthly'));auto.addRow('Frequency',self.frequency);auto.addRow('Type',self.auto_kind);self.retain=QSpinBox();self.retain.setRange(1,100);auto.addRow('Retain successful backups',self.retain)
        button('Save backup schedule',self.save_schedule,layout)
        layout.addWidget(label('Relocation copies and verifies before changing the active location. Originals stay in place.'))
        actions=QHBoxLayout();layout.addLayout(actions);button('Relocate database…',self.relocate_database,actions);button('Relocate existing applications…',self.relocate_applications,actions)
        button('Change parent for new applications',lambda:dialog.open_category('General'),layout)
        if self.window.maintenance_blocked:
            # No normal edits or backup tasks against a partially activated state.
            for child in self.findChildren(QWidget):child.setEnabled(False)
            self.recover_button=button('Recover interrupted maintenance…',self.recover,layout)
            self.recover_button.setEnabled(True);self.notice.setText('Recovery required. Normal workspace operations are blocked. Complete the previously authorised operation or close and consult the recovery guide.')
        else:self.refresh()
        layout.addStretch()

    def describe(self):
        text={'database':'Canonical database only; associated document files are NOT included.',
              'configuration':'Active private configuration, supported materials and non-secret model settings.',
              'complete':'Database, supported configuration and managed application folders across all associated roots.'}[self.kind.currentData()]
        self.coverage.setText(text+' Credentials, browser sessions and unrelated files excluded.')
        self.archive.setEnabled(self.kind.currentData()!='database') if hasattr(self,'archive') else None

    def run(self,title,work,loaded,*,cancellable=True):
        d=self.dialog;w=self.window
        if w.busy or d.loading:return
        d.loading=True;d.status.setText(title);d.maintenance_progress.setRange(0,0);d.update_actions()
        def done(result):
            d.loading=False;d.status.setText('')
            if result.state is TaskState.SUCCEEDED:loaded(result.value)
            elif result.state is TaskState.CANCELLED:d.status.setText('Cancelled at a safe checkpoint. Active data unchanged.')
            else:
                d.status.setText(f'{result.error_type}: {result.error_message}')
                if maintenance.pending(self.root).exists():
                    w.block_maintenance();d.load_page()
            d.update_actions()
        w.run_background(title,work,None,result_callback=done,cancellable=cancellable,silent=True)
        def progress(event):
            d.status.setText(event.message or event.stage)
            d.maintenance_progress.setRange(0,event.total or 0)
            if event.total:d.maintenance_progress.setValue(event.current or 0)
        w._threads[-1].progress.connect(progress)
        d.update_actions()

    def refresh(self):
        chosen=self.destination.text()
        def work(_ctx):
            data=schedule.load(self.root);return data,schedule.history(chosen or data['destination'],data)
        def loaded(result):
            data,self.rows=result;self.data=data
            if not chosen:self.destination.setText(data['destination'])
            self.enabled.setChecked(data['enabled']);self.frequency.setCurrentText(data['frequency'].capitalize());self.auto_kind.setCurrentIndex(self.auto_kind.findData(data['type']));self.retain.setValue(data['retain'])
            self.history.clear()
            for path,date,kind,size,status in self.rows:self.history.addItem(f'{date[:10]} | {LABELS.get(kind,kind)} | {size/1024**2:.2f} MiB | {status}')
            last=data['last_success'] or 'None';success=data.get('last_successful_archive',{});self.last.setText(f"Last verified archive: {success.get('date','None')[:19]} | {success.get('size',0)/1024**2:.2f} MiB\nLast automatic success: {last[:19]} | Verification: {data.get('last_verification','Not yet verified')}"+(f"\n{data['error']}" if data['error'] else '')+('\nAutomatic backup due' if schedule.due(data) else ''))
            self.dialog.status.setText(f'{len(self.rows)} archives in selected location.')
        self.run('Reading backup history',work,loaded,cancellable=False)

    def choose_destination(self):
        path=QFileDialog.getExistingDirectory(self,'Choose private backup directory',self.destination.text() or str(self.root/'user_data'))
        if path:self.destination.setText(path);self.refresh()

    def save_schedule(self):
        enabled=self.enabled.isChecked();destination=self.destination.text();frequency=self.frequency.currentText().lower();kind=self.auto_kind.currentData();retain=self.retain.value()
        if enabled and (not destination or not yes(self,'Enable automatic backup',PRIVATE_NOTICE+'\nAutomatic backups only run at idle. Retention deletes only verified automatic backups from this group. Continue?')):return
        self.run('Saving backup schedule',lambda ctx:schedule.configure(self.root,enabled=enabled,destination=destination,frequency=frequency,kind=kind,retain=retain),lambda _:self.refresh(),cancellable=False)

    def create(self):
        destination=self.destination.text();kind=self.kind.currentData();archive=self.archive.isChecked()
        if not destination:self.choose_destination();return
        def inventory(_ctx):return config_inventory(self.root,self.window.db_path,archive) if kind!='database' else ({},[])
        def review(value):
            sources,missing=value;msg=QMessageBox(self);msg.setWindowTitle('Confirm backup');msg.setText(f'{LABELS[kind]}\n{destination}\n\n{PRIVATE_NOTICE}\nClose other programme instances and external editors first.')
            msg.setDetailedText('Included configuration:\n'+'\n'.join(sources)+'\n\nExcluded:\n'+'\n'.join(EXCLUSIONS)+'\n'+'\n'.join(missing));msg.setStandardButtons(QMessageBox.StandardButton.Yes|QMessageBox.StandardButton.No);msg.setDefaultButton(QMessageBox.StandardButton.No)
            if msg.exec()!=QMessageBox.StandardButton.Yes:return
            def work(ctx):
                report=create_archive(self.root,self.window.db_path,self.window.application_output_root,destination,kind,ctx,include_archive=archive)
                schedule.record(self.root,report);return report
            self.run('Creating and verifying backup',work,self.report)
        self.run('Inspecting backup inventory',inventory,review)

    def report(self,report):
        msg=QMessageBox(self);msg.setWindowTitle('Backup verification');msg.setText(f'{report.status}\n{LABELS[report.manifest["type"]]} | {report.size/1024**2:.2f} MiB\n{report.path}');msg.setDetailedText('\n'.join(report.problems or ('All inventoried files verified.',))+'\n\nConfiguration: '+', '.join(report.manifest['configuration_categories'])+'\nManaged applications: '+str(len(report.manifest['applications']))+'\n\nExcluded: '+', '.join(EXCLUSIONS));msg.exec();self.refresh()

    def verify(self):
        path,_=QFileDialog.getOpenFileName(self,'Select archive',self.destination.text(),'Job Tool archive (*.jobtool.zip)')
        if path:self.verify_path(path)

    def verify_selected(self):
        row=self.history.currentRow()
        if 0<=row<len(self.rows):self.verify_path(self.rows[row][0])

    def verify_path(self,path):
        def work(ctx):
            report=verify_archive(path,ctx);schedule.record(self.root,report);return report
        self.run('Verifying selected archive',work,self.report)

    def choose_db(self):
        name,_=QFileDialog.getSaveFileName(self,'Choose unused database destination',str(self.window.db_path.parent/'restored.sqlite3'),'SQLite (*.sqlite3)');return name

    def choose_parent(self):return QFileDialog.getExistingDirectory(self,'Choose existing parent for restored application folders',str(self.window.application_output_root.parent))

    def restore(self):
        path,_=QFileDialog.getOpenFileName(self,'Select backup archive',self.destination.text(),'Job Tool archive (*.jobtool.zip)')
        if not path:return
        def review(report):
            kind=report.manifest['type']
            if kind=='complete' and not report.complete:self.report(report);return
            db=self.choose_db() if kind!='configuration' else None
            if kind!='configuration' and not db:return
            parent=self.choose_parent() if kind=='complete' else None
            if kind=='complete' and not parent:return
            categories=None
            if kind=='configuration':
                choices=['All supported categories']+report.manifest['configuration_categories'];selection,ok=QInputDialog.getItem(self,'Restore configuration','Select categories',choices,0,False)
                if not ok:return
                if selection!=choices[0]:categories={selection}
            if not self.window.applications_panel.tracking.close_check():return
            msg=QMessageBox(self);msg.setWindowTitle('Prepare restoration');msg.setText(f'{report.status}\n{LABELS[kind]}\nDatabase destination: {db or "unchanged"}\nApplication output folder: {parent or "unchanged"}\n\nPrepare new copies and review configuration conflicts before activation? Originals retained. Current credentials preserved.');msg.setDetailedText('Configuration: '+', '.join(report.manifest['configuration_categories'])+'\nExcluded: '+', '.join(EXCLUSIONS)+'\n'+'\n'.join(report.problems));msg.setStandardButtons(QMessageBox.StandardButton.Yes|QMessageBox.StandardButton.No);msg.setDefaultButton(QMessageBox.StandardButton.No)
            if msg.exec()!=QMessageBox.StandardButton.Yes:return
            self.run('Staging restoration',lambda ctx:maintenance.prepare_restore(self.root,self.window.db_path,path,database=db,application_parent=parent,categories=categories,context=ctx),self.confirm)
        self.run('Inspecting restoration archive',lambda ctx:verify_archive(path,ctx),review)

    def relocate_database(self):
        path=self.choose_db()
        if path and self.window.applications_panel.tracking.close_check() and yes(self,'Prepare database relocation',f'Copy and verify the active database at {path}? The original remains in place.'):
            self.run('Staging database relocation',lambda ctx:maintenance.prepare_database_relocation(self.root,self.window.db_path,path,ctx),self.confirm)

    def relocate_applications(self):
        parent=self.choose_parent()
        if not parent:return
        db=self.choose_db()
        if db and self.window.applications_panel.tracking.close_check() and yes(self,'Prepare application relocation','Copy all verified managed applications and a coherent database into new locations? Originals will remain; historical unmanaged documents cannot be relocated automatically.'):
            self.run('Staging application relocation',lambda ctx:maintenance.prepare_application_relocation(self.root,self.window.db_path,self.window.application_output_root,db,parent,ctx),self.confirm)

    def confirm(self,prepared):
        r=prepared.record;changes=[c['name']+(' (replace)' if c['before'] else ' (create)') for c in r['changes']]
        if r['env']:changes.append('Merge supported non-secret settings into current .env')
        msg=QMessageBox(self);msg.setWindowTitle('Confirm workspace activation');msg.setText(f'Activate the validated copies?\n\nActive database will be: {r["database"] or r["old_database"]}\nApplication output folder: {r["application_parent"] or "unchanged"}\nConfiguration files changed: {len(changes)}\n\nOriginal database and folders remain. Current credentials are preserved. Activation cannot be cancelled.');msg.setDetailedText('\n'.join(changes+r['notes']) or 'No configuration replacements.');msg.setStandardButtons(QMessageBox.StandardButton.Yes|QMessageBox.StandardButton.Cancel);msg.setDefaultButton(QMessageBox.StandardButton.Cancel)
        if msg.exec()!=QMessageBox.StandardButton.Yes:self.dialog.status.setText('Activation declined. Active workspace unchanged; staged copies retained.');return
        self.run('Activating validated workspace (cannot cancel)',lambda _ctx:maintenance.activate(self.root,prepared,confirmed=True),self.activated,cancellable=False)

    def activated(self,path):
        self.window.maintenance_completed(path);self.active.setText('Active database: '+str(self.window.db_path));QMessageBox.information(self,'Maintenance completed','Validated workspace activated. Original database and folders retained; review the restored configuration and reselect external tools if needed.');self.dialog.load_page()

    def recover(self):
        if yes(self,'Recover interrupted maintenance','Resume only the previously authorised activation. Conflicting external edits will stop recovery. Continue?'):
            self.run('Recovering maintenance (cannot cancel)',lambda _ctx:maintenance.recover(self.root),self.activated,cancellable=False)
