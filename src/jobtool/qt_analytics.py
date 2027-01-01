"""Lazy Analytics workspace presentation, export and global-task coordination."""
import csv
from datetime import date
from pathlib import Path
from PySide6.QtCore import QDate, Qt, QTimer, QSignalBlocker
from PySide6.QtWidgets import (QWidget,QVBoxLayout,QHBoxLayout,QGridLayout,QLabel,QPushButton,QComboBox,QDateEdit,
    QScrollArea,QTabWidget,QLineEdit,QSpinBox,QCheckBox,QTableWidget,QTableWidgetItem,QHeaderView,QFileDialog,QMessageBox)
from .qt_dashboard import heading
from .qt_dashboard_components import MetricCard,SubmissionChart
from .qt_analytics_charts import AggregateChart
from .services.analytics_workspace import PERIODS,VIEWS,workspace_query,read_workspace
from .services.applications import RecruitmentStatus
from .services.tasks import TaskState
from .qt_help import information_button


def display(value):
    if value is None:return 'Unavailable'
    if isinstance(value,(int,float)):return f'{value:,}'
    return str(value)


def export_table(path,report,table,filter_description=''):
    """Explicit aggregate-only UTF-8 export; protect spreadsheet formula cells."""
    def safe(value):
        if value is None:return 'Unavailable'
        return "'"+value if isinstance(value,str) and value.lstrip().startswith(('=','+','-','@')) else value
    with Path(path).open('w',encoding='utf-8-sig',newline='') as stream:
        writer=csv.writer(stream);q=report.query
        writer.writerow(['Analytics',report.view,table.title]);writer.writerow(['Period',q.start or 'All time',q.effective_end,q.period.value]);writer.writerow(['Filters',safe(filter_description)]);writer.writerow(['Definition',safe(table.note)])
        writer.writerow(table.headers);writer.writerows(tuple(safe(v) for v in row) for row in table.rows)


class AnalyticsPanel(QWidget):
    def __init__(self,window):
        super().__init__();self.window=window;self.revision=0;self.dirty=True;self.loading=False;self.data=None;self._queued=False;self._filter_description=''
        layout=QVBoxLayout(self);layout.setContentsMargins(5,5,5,5);layout.setSpacing(5)
        controls=QHBoxLayout();controls.setSpacing(5);controls.addWidget(QLabel('Period'))
        self.period=QComboBox();self.period.addItems(PERIODS);self.period.setCurrentText('All time');controls.addWidget(self.period)
        today=QDate.currentDate();self.start=QDateEdit(today.addDays(-29));self.end=QDateEdit(today)
        for picker in (self.start,self.end):picker.setCalendarPopup(True);picker.setDisplayFormat('dd MMM yy');picker.setMaximumDate(today);controls.addWidget(picker);picker.hide()
        self.aggregation=QComboBox();self.aggregation.addItems(('Automatic','Daily','Weekly','Monthly'));self.aggregation.setToolTip('Chart aggregation');controls.addWidget(self.aggregation)
        self.reset=QPushButton('Reset filters');self.reset.clicked.connect(self.reset_filters);controls.addWidget(self.reset)
        self.refresh_button=QPushButton('Refresh');self.refresh_button.clicked.connect(self.changed);controls.addWidget(self.refresh_button);controls.addWidget(information_button(self,"Analytics","Reports use recorded dates and outcomes. Submission scores are the assessments associated with actual submissions; unknown values are not zero. The time-since-submission filter does not change application status."));controls.addStretch();layout.addLayout(controls)
        filters=QHBoxLayout();filters.setSpacing(5);self.company=QLineEdit();self.company.setPlaceholderText('Company (exact)');self.company.setToolTip('Case-insensitive exact recorded company name');self.location=QLineEdit();self.location.setPlaceholderText('Location (exact)');self.location.setToolTip('Case-insensitive exact stored location');filters.addWidget(self.company,1);filters.addWidget(self.location,1)
        self.outcome=QComboBox();self.outcome.addItem('All outcomes',None)
        for status in RecruitmentStatus:self.outcome.addItem(status.value,status.value)
        filters.addWidget(self.outcome);self.maturity=QComboBox();self.maturity.addItem('Any cohort age',0);self.maturity.addItem('≥30 days old',30);self.maturity.addItem('≥60 days old',60);self.maturity.setToolTip('Minimum calendar days since actual submission; not inactivity policy');filters.addWidget(self.maturity)
        self.origin=QComboBox();self.origin.addItem('All match sources',None)
        for name,key in (('Native','native'),('Imported','legacy_import'),('Unverified','unverified'),('No score','unknown')):self.origin.addItem(name,key)
        filters.addWidget(self.origin);layout.addLayout(filters)
        extra=QHBoxLayout();self.score_enabled=QCheckBox('Submission score');self.score_min=QSpinBox();self.score_max=QSpinBox()
        for w in (self.score_min,self.score_max):w.setRange(0,100)
        self.score_max.setValue(100);self.score_min.setPrefix('Min ');self.score_max.setPrefix('Max ')
        for w in (self.score_enabled,self.score_min,self.score_max):extra.addWidget(w)
        self.threshold=QSpinBox();self.threshold.setRange(0,100);self.threshold.setValue(70);self.threshold.setPrefix('Funnel score ≥ ');extra.addWidget(self.threshold);extra.addStretch();layout.addLayout(extra)
        self.status=QLabel('Select an Analytics tab');self.status.setWordWrap(True);layout.addWidget(self.status)
        self.tabs=QTabWidget();self.tabs.tabBar().setExpanding(False);layout.addWidget(self.tabs,1);self.pages={}
        for view in VIEWS:
            page=QScrollArea();page.setWidgetResizable(True);page.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
            self.tabs.addTab(page,view);self.pages[view]=page
            self.empty_page(view,'Select this tab to load its report.')
        for control in (self.period,self.aggregation,self.outcome,self.maturity,self.origin):control.currentIndexChanged.connect(self.changed)
        for control in (self.start,self.end):control.dateChanged.connect(self.changed)
        self._text_delay=QTimer(self);self._text_delay.setSingleShot(True);self._text_delay.setInterval(300)
        self._text_delay.timeout.connect(self._request)
        for control in (self.company,self.location):control.textChanged.connect(self.text_changed)
        for control in (self.score_min,self.score_max,self.threshold):control.valueChanged.connect(self.changed)
        self.score_enabled.toggled.connect(self.changed);self.tabs.currentChanged.connect(self.changed)
        self.configure_filters();self.update_actions()

    def view(self):return VIEWS[self.tabs.currentIndex()]

    def configure_filters(self):
        v=self.view();custom=self.period.currentText()==PERIODS[-1]
        for w in (self.start,self.end):w.setVisible(custom)
        for w in (self.company,self.location):w.setVisible(v!=VIEWS[4])
        self.outcome.setVisible(v in VIEWS[:3]);self.maturity.setVisible(v in VIEWS[1:3]);self.origin.setVisible(v==VIEWS[2])
        for w in (self.score_enabled,self.score_min,self.score_max):w.setVisible(v==VIEWS[2])
        self.score_min.setEnabled(self.score_enabled.isChecked());self.score_max.setEnabled(self.score_enabled.isChecked());self.threshold.setVisible(v==VIEWS[3])

    def reset_filters(self):
        widgets=(self.period,self.start,self.end,self.aggregation,self.company,self.location,self.outcome,self.maturity,self.origin,self.score_enabled,self.score_min,self.score_max,self.threshold)
        blockers=[QSignalBlocker(w) for w in widgets];today=QDate.currentDate()
        self.period.setCurrentText('All time');self.start.setDate(today.addDays(-29));self.end.setDate(today);self.aggregation.setCurrentIndex(0);self.company.clear();self.location.clear();self.outcome.setCurrentIndex(0);self.maturity.setCurrentIndex(0);self.origin.setCurrentIndex(0);self.score_enabled.setChecked(False);self.score_min.setValue(0);self.score_max.setValue(100);self.threshold.setValue(70)
        del blockers;self.changed()

    def empty_page(self,view,message):
        body=QWidget();layout=QVBoxLayout(body);label=QLabel(message);label.setWordWrap(True);layout.addWidget(label);layout.addStretch();self.pages[view].setWidget(body)

    def invalidate(self,*,replacement=False):
        self.revision+=1;self.dirty=True;self.status.setText('Refresh pending — previous report is stale')
        if replacement:
            self.data=None
            for view in VIEWS:self.empty_page(view,'Database replaced — refresh on entry.')
        self.update_actions()

    def changed(self,*_):
        self._text_delay.stop()
        self.configure_filters();self.invalidate()
        if not self._queued:
            self._queued=True;QTimer.singleShot(0,self._request)

    def text_changed(self,*_):
        self.invalidate()
        self._text_delay.start()

    def _request(self):
        self._queued=False;self.window.maybe_refresh_workspace()

    def update_actions(self):
        self.refresh_button.setEnabled(not self.window.closing_after_task)
        fresh=bool(self.data and self.data.view==self.view() and not self.dirty and not self.loading and not self.window.busy)
        for page in self.pages.values():
            # Old reports remain visibly labelled stale, but cannot export or drill.
            for button in page.findChildren(QPushButton):
                if button.property('analytics_action'):button.setEnabled(fresh and button.property('analytics_available'))
            for table in page.findChildren(QTableWidget):table.setEnabled(fresh)

    def refresh(self):
        w=self.window
        if not self.dirty or self.loading or not w.interaction_available or w.closing_after_task or self._text_delay.isActive():return
        if not w._db_available:self.status.setText('Database unavailable');return
        view=self.view();app=view in VIEWS[:3];matching=view==VIEWS[2];scraping=view==VIEWS[3];maturity=view in VIEWS[1:3]
        score_range=(self.score_min.value(),self.score_max.value()) if matching and self.score_enabled.isChecked() else None
        origin=self.origin.currentData() if matching else None
        try:
            if score_range and score_range[0]>score_range[1]:raise ValueError('Minimum score must not exceed maximum')
            query=workspace_query(self.period.currentText(),date.today(),self.start.date().toPython(),self.end.date().toPython(),self.aggregation.currentText(),
                company=self.company.text().strip() or None if view!=VIEWS[4] else None,
                location=self.location.text().strip() or None if view!=VIEWS[4] else None,
                application_status=self.outcome.currentData() if app else None,minimum_follow_up_days=self.maturity.currentData() if maturity else 0,
                score_threshold=self.threshold.value() if scraping else 70)
        except ValueError as exc:
            self.dirty=False;self.data=None;self.empty_page(view,'Invalid reporting controls');self.status.setText(str(exc));self.update_actions();return
        description='; '.join(x for x in (f'Company: {query.company}' if query.company else '',f'Location: {query.location}' if query.location else '',f'Outcome: {query.application_status}' if query.application_status else '',f'Maturity: {query.minimum_follow_up_days} days' if query.minimum_follow_up_days else '',f'Submission origin: {origin}' if origin else '',f'Submission score: {score_range[0]}–{score_range[1]}' if score_range else '',f'Funnel score ≥ {query.score_threshold}' if scraping else '') if x) or 'No additional filters'
        self.dirty=False;self.loading=True;revision=self.revision;epoch=w.database_generation;database=w.db_path;root=w.project_root;options=w.matching_panel.config_options()
        self.status.setText('Loading '+view.lower()+'…');self.empty_page(view,'Calculating read-only statistics…');self.update_actions()
        def loaded(result):
            self.loading=False
            if revision!=self.revision or epoch!=w.database_generation or database!=w.db_path or view!=self.view():
                self.dirty=True;self.update_actions();return
            if result.state is TaskState.SUCCEEDED:
                self.data=result.value;self._filter_description=description;self.render();self.status.setText('Updated | '+description)
            else:
                self.data=None;self.empty_page(view,'Refresh to retry');self.status.setText('Report cancelled' if result.state is TaskState.CANCELLED else 'Report unavailable — refresh to retry')
            self.update_actions()
        w.run_background('Loading Analytics: '+view,lambda ctx:read_workspace(database,root,query,view,options,ctx,origin,score_range),None,result_callback=loaded,cancellable=True,silent=True,independent=True)

    def action(self,button,available):
        button.setProperty('analytics_action',True);button.setProperty('analytics_available',available)

    def render(self):
        report=self.data;body=QWidget();layout=QVBoxLayout(body);layout.setContentsMargins(0,0,4,0);layout.setSpacing(7)
        cards=QGridLayout();cards.setSpacing(5);columns=4 if len(report.cards) in (4,7,8) else 3
        for i,item in enumerate(report.cards):
            card=MetricCard(item.label,lambda _=False,c=item:self.drill(c.target,c.ids,c.label));card.heading.setWordWrap(True);card.value.setWordWrap(True);card.update_metric(item.value,item.detail,item.ids is not None)
            card.setMinimumHeight(66);card.layout().setContentsMargins(8,4,8,4)
            card.value.setStyleSheet('font-size:16pt; font-weight:600; color:#e8f5ff;' if item.value is not None else 'font-size:12pt; color:#b8c5d4;')
            self.action(card,item.ids is not None);cards.addWidget(card,i//columns,i%columns)
        for col in range(columns):cards.setColumnStretch(col,1)
        layout.addLayout(cards)
        definitions=QPushButton('Definitions and coverage ▸');definitions.setCheckable(True);definitions.setToolTip('\n'.join(report.notes));definitions.setStyleSheet('text-align:left; padding:2px 6px;');layout.addWidget(definitions)
        coverage=QWidget();coverage_layout=QVBoxLayout(coverage);coverage_layout.setContentsMargins(3,0,3,0);coverage_layout.setSpacing(2)
        for note in report.notes:
            label=QLabel(note);label.setWordWrap(True);label.setStyleSheet('color:#aebdcd;font-size:9pt');coverage_layout.addWidget(label)
        layout.addWidget(coverage);coverage.hide()
        definitions.toggled.connect(lambda checked:(coverage.setVisible(checked),definitions.setText('Definitions and coverage ▾' if checked else 'Definitions and coverage ▸')))
        charts=QGridLayout();charts.setSpacing(7)
        for i,item in enumerate(report.charts):
            group=QWidget();box=QVBoxLayout(group);box.setContentsMargins(0,0,0,0);box.setSpacing(3);title=heading(item.title);title.setWordWrap(True);box.addWidget(title)
            if item.time_series is not None:
                unit={'discovered':'vacancies','scrape_runs':'runs'}.get(item.time_series.id,'submission(s)')
                widget=SubmissionChart(unit=unit,empty_message='No dated records');widget.setAccessibleName(item.title);widget.setMinimumHeight(175);widget.set_series(item.time_series)
            else:widget=AggregateChart(item)
            box.addWidget(widget)
            if item.note:
                label=QLabel(item.note);label.setWordWrap(True);label.setStyleSheet('color:#aebdcd;font-size:9pt');box.addWidget(label)
            box.addStretch();charts.addWidget(group,i//2,i%2)
        charts.setColumnStretch(0,1);charts.setColumnStretch(1,1);layout.addLayout(charts)
        if report.tables:
            header=QHBoxLayout();header.addWidget(heading('Supporting tables'));selector=QComboBox();selector.addItems([x.title for x in report.tables]);header.addWidget(selector,1)
            export=QPushButton('Export CSV…');self.action(export,True);header.addWidget(export);layout.addLayout(header);note=QLabel();note.setWordWrap(True);layout.addWidget(note)
            table=QTableWidget();table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers);table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows);table.setSelectionMode(QTableWidget.SelectionMode.SingleSelection);table.setMinimumHeight(230);table.verticalHeader().hide();table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Interactive);layout.addWidget(table)
            open_button=QPushButton('Open selected records');header.addWidget(open_button);self.action(open_button,False)
            def fill(index):
                t=report.tables[index];note.setText(t.note);table.clear();table.setColumnCount(len(t.headers));table.setHorizontalHeaderLabels(t.headers);table.setRowCount(len(t.rows))
                for row,values in enumerate(t.rows):
                    for col,value in enumerate(values):table.setItem(row,col,QTableWidgetItem(display(value)))
                table.resizeColumnsToContents()
                for col in range(table.columnCount()):table.setColumnWidth(col,min(240,max(65,table.columnWidth(col))))
                select_row()
            def select_row():
                t=report.tables[selector.currentIndex()];row=table.currentRow();available=bool(t.ids and 0<=row<len(t.ids) and t.ids[row] is not None);self.action(open_button,available);self.update_actions()
            def open_row():
                t=report.tables[selector.currentIndex()];row=table.currentRow()
                if t.ids and 0<=row<len(t.ids):self.drill(t.target,t.ids[row],t.title+' — '+str(t.rows[row][0]))
            selector.currentIndexChanged.connect(fill);table.itemSelectionChanged.connect(select_row);open_button.clicked.connect(open_row);table.cellDoubleClicked.connect(lambda *_:open_row());export.clicked.connect(lambda:self.export(report,report.tables[selector.currentIndex()]))
            fill(0)
        layout.addStretch();self.pages[report.view].setWidget(body)

    def fresh(self):return self.data is not None and self.data.view==self.view() and not self.dirty and not self.loading and not self.window.busy

    def drill(self,target,ids,label):
        if not self.fresh() or ids is None:return
        self.window.analytics_drill(target,ids,label)

    def export(self,report,table):
        if not self.fresh() or report is not self.data:return
        path,_=QFileDialog.getSaveFileName(self,'Export aggregate table',table.title.replace('/','-')+'.csv','CSV files (*.csv)')
        if not path:return
        description=self._filter_description
        def loaded(result):
            if result.state is TaskState.SUCCEEDED:self.status.setText('Aggregate CSV exported' if self.fresh() else 'Aggregate CSV exported; refresh pending' if self.dirty else 'Aggregate CSV exported')
            else:QMessageBox.warning(self,'Export failed','The aggregate CSV could not be written.')
        self.window.run_background('Exporting Analytics CSV',lambda _ctx:export_table(path,report,table,description),None,result_callback=loaded,silent=True)
