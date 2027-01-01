"""Operational dashboard presentation and coalesced global-task refresh."""
from datetime import date
from PySide6.QtCore import QDate, Qt, QTimer
from PySide6.QtWidgets import (QWidget, QVBoxLayout, QHBoxLayout, QGridLayout, QLabel,
    QPushButton, QComboBox, QDateEdit, QScrollArea, QProgressBar, QListWidget, QListWidgetItem)
from .qt_dashboard_components import MetricCard, SubmissionChart
from .services.analytics_dashboard import PERIODS, reporting_query, read_dashboard
from .services.tasks import TaskState
from .services.processing_scope import discovery_date
from .qt_help import information_button


CARDS = (('new','New vacancies'),('good','Good matches (70+)'),('submitted','Applications submitted'),('active','Active applications'))
QUEUES = (('basic','Awaiting basic filtering'),('ai','Awaiting AI screening'),('matching','Awaiting matching'))
ATTENTION = (('interviews','Upcoming interviews'),('preparing','In preparation'),('ready','Ready for submission'),('inactivity','Inactivity review'))


def heading(text):
    w = QLabel(text); w.setObjectName('section'); return w


def activity_text(entry):
    e = entry.event
    name = {'scrape_completed':'Scraping run', 'screening':'Screening assessment', 'matching':'Matching assessment',
            'application_created':'Application created', 'submitted':'Application submitted',
            'generation_finished':'Document generation finished', 'no_response_recorded':'No response recorded'}.get(e.kind,e.kind.replace('_',' ').capitalize())
    outcome = e.outcome.replace('_',' ').capitalize() if e.outcome else ''
    actual, recorded = discovery_date(e.occurred_at), discovery_date(e.recorded_at)
    when = (f'{actual:%d %b %Y}' if actual else 'Occurrence unknown')
    if recorded and actual != recorded:
        when += f' (recorded {recorded:%d %b %Y})'
    return ' | '.join(x for x in (name,outcome,entry.subject,when) if x)


class DashboardPanel(QWidget):
    def __init__(self, window):
        super().__init__(); self.window = window
        self.dirty = True; self.revision = 0; self.loading = False; self.data = None; self._queued = False
        layout = QVBoxLayout(self); layout.setContentsMargins(5,5,5,5); layout.setSpacing(5)
        toolbar = QHBoxLayout(); toolbar.addWidget(QLabel('Reporting period'))
        self.period = QComboBox(); self.period.addItems(PERIODS); toolbar.addWidget(self.period)
        today = QDate.currentDate()
        self.start = QDateEdit(today.addDays(-6)); self.end = QDateEdit(today)
        for picker in (self.start,self.end):
            picker.setCalendarPopup(True); picker.setDisplayFormat('dd MMM yyyy'); picker.setMaximumDate(today)
            toolbar.addWidget(picker); picker.hide(); picker.dateChanged.connect(self.changed)
        self.status = QLabel('Loading dashboard'); self.status.setWordWrap(True); toolbar.addWidget(self.status,1)
        self.refresh_button = QPushButton('Refresh'); self.refresh_button.clicked.connect(self.changed); toolbar.addWidget(self.refresh_button)
        toolbar.addWidget(information_button(self,"Dashboard","Click a count to view its vacancies or applications. Reporting periods use first discovery for vacancies and actual submission for applications. A good match is 70 or higher, not a probability."))
        layout.addLayout(toolbar)
        self.scroll = QScrollArea(); self.scroll.setWidgetResizable(True); self.scroll.setFrameShape(QScrollArea.Shape.NoFrame)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        content = QWidget(); body = QVBoxLayout(content); body.setContentsMargins(0,0,3,0); body.setSpacing(8)
        card_row = QHBoxLayout(); card_row.setSpacing(6); self.cards = {}
        for key,title in CARDS:
            card = MetricCard(title,lambda _=False,k=key:self.drill(k)); self.cards[key]=card; card_row.addWidget(card,1)
        body.addLayout(card_row)
        grid = QGridLayout(); grid.setColumnStretch(0,3); grid.setColumnStretch(1,2); grid.setSpacing(8)
        chart_box = QWidget(); chart_layout = QVBoxLayout(chart_box); chart_layout.setContentsMargins(0,0,0,0); chart_layout.setSpacing(3)
        chart_layout.addWidget(heading('Application submissions')); self.chart = SubmissionChart(); chart_layout.addWidget(self.chart,1)
        self.chart_note = QLabel('Actual submission dates'); self.chart_note.setStyleSheet('color:#9eafc1; font-size:9pt;'); self.chart_note.setWordWrap(True); chart_layout.addWidget(self.chart_note)
        grid.addWidget(chart_box,0,0)
        queue_box = QWidget(); queues = QVBoxLayout(queue_box); queues.setContentsMargins(0,0,0,0); queues.setSpacing(3); queues.addWidget(heading('Awaiting processing | current'))
        self.queue_buttons={}; self.queue_notes={}; self.bars={}
        for key,title in QUEUES:
            button=QPushButton(title+'  -'); button.setStyleSheet('text-align:left; padding:3px 6px;'); button.clicked.connect(lambda _=False,k=key:self.drill(k)); queues.addWidget(button); self.queue_buttons[key]=button
            bar=QProgressBar(); bar.setTextVisible(False); bar.setFixedHeight(5); queues.addWidget(bar); self.bars[key]=bar
            note=QLabel(''); note.setStyleSheet('color:#9eafc1; font-size:9pt;'); note.setWordWrap(True); queues.addWidget(note); self.queue_notes[key]=note
        queues.addStretch(1); grid.addWidget(queue_box,0,1)
        attention_box=QWidget(); attention=QVBoxLayout(attention_box); attention.setContentsMargins(0,0,0,0); attention.setSpacing(4); attention.addWidget(heading('Applications requiring attention | current'))
        self.attention={}
        for key,title in ATTENTION:
            button=QPushButton(title+'  -'); button.setStyleSheet('text-align:left; padding:4px 8px;'); button.clicked.connect(lambda _=False,k=key:self.drill(k)); attention.addWidget(button); self.attention[key]=button
        attention.addStretch(1); grid.addWidget(attention_box,1,0)
        activity_box=QWidget(); activities=QVBoxLayout(activity_box); activities.setContentsMargins(0,0,0,0); activities.setSpacing(3); activities.addWidget(heading('Recent activity | latest recorded'))
        self.activity=QListWidget(); self.activity.setWordWrap(True); self.activity.setMinimumHeight(155); self.activity.setMaximumHeight(200); self.activity.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.activity.itemActivated.connect(self.open_activity); activities.addWidget(self.activity); grid.addWidget(activity_box,1,1)
        body.addLayout(grid); body.addStretch(1); self.scroll.setWidget(content); layout.addWidget(self.scroll,1)
        self.period.currentIndexChanged.connect(self.changed)
        self.update_actions()

    def invalidate(self, *, replacement=False):
        self.dirty=True; self.revision+=1
        if replacement:
            self.clear_results('Database replaced')
        self.status.setText('Refresh pending' if self.data else 'Awaiting dashboard data')
        self.update_actions()

    def clear_results(self, message):
        self.data=None; self.chart.set_series(None); self.activity.clear()
        self.chart_note.setText('Actual submission dates')
        for card in self.cards.values():card.update_metric(None,message,False)
        for key,title in QUEUES:
            self.queue_buttons[key].setText(title+'  -'); self.queue_notes[key].clear(); self.bars[key].hide()
        for key,title in ATTENTION:self.attention[key].setText(title+'  -')

    def changed(self,*_):
        custom=self.period.currentText()==PERIODS[-1]
        self.start.setVisible(custom); self.end.setVisible(custom)
        self.invalidate()
        # One posted refresh covers related date edits and repeated clicks.
        if not self._queued:
            self._queued=True; QTimer.singleShot(0,self._request)

    def _request(self):
        self._queued=False; self.window.maybe_refresh_workspace()

    def update_actions(self):
        enabled=bool(self.data and not self.dirty and not self.loading and not self.window.busy and not self.window.closing_after_task)
        for key,widget in {**self.cards,**self.queue_buttons,**self.attention}.items():
            widget.setEnabled(enabled and self.data.population(key).count is not None)
        self.refresh_button.setEnabled(not self.window.closing_after_task)
        self.activity.setEnabled(enabled)

    def refresh(self):
        w=self.window
        if not self.dirty or self.loading or not w.interaction_available or w.closing_after_task:return
        if not w._db_available:
            self.status.setText('Database unavailable'); return
        try:
            query=reporting_query(self.period.currentText(),date.today(),self.start.date().toPython(),self.end.date().toPython())
        except ValueError:
            self.dirty=False; self.clear_results('Invalid date range'); self.status.setText('Select a valid date range'); self.update_actions(); return
        self.dirty=False; self.loading=True; revision=self.revision; database=w.db_path; epoch=w.database_generation
        root=w.project_root; options=w.matching_panel.config_options(); self.status.setText('Loading dashboard...'); self.update_actions()
        def loaded(result):
            self.loading=False
            if epoch!=w.database_generation or database!=w.db_path or revision!=self.revision:
                self.dirty=True; self.update_actions(); return
            if result.state is TaskState.SUCCEEDED:
                self.data=result.value; self.render()
            else:
                self.clear_results('Refresh to retry'); self.status.setText('Refresh cancelled' if result.state is TaskState.CANCELLED else 'Dashboard unavailable - refresh to retry')
            self.update_actions()
        w.run_background('Loading dashboard',lambda ctx:read_dashboard(database,root,query,options,ctx),None,
                         result_callback=loaded,cancellable=True,silent=True,independent=True)

    def render(self):
        data=self.data; self.status.setText('Updated' if not data.warnings else data.warnings[0])
        for key,card in self.cards.items():
            p=data.population(key); card.update_metric(p.count,p.detail,True)
        maximum=max(1,*(data.population(key).count or 0 for key,_ in QUEUES))
        for key,title in QUEUES:
            p=data.population(key); self.queue_buttons[key].setText(f'{title}  {p.count:,}' if p.count is not None else title+'  Unavailable')
            self.queue_notes[key].setText(p.detail); self.bars[key].setVisible(p.count is not None)
            if p.count is not None:
                self.bars[key].setRange(0,maximum); self.bars[key].setValue(p.count)
        for key,title in ATTENTION:
            p=data.population(key); self.attention[key].setText(f'{title}  {p.count:,}'); self.attention[key].setToolTip(p.detail)
        self.chart.set_series(data.submissions)
        self.chart_note.setText(f'{data.submissions.period.value.capitalize()} | Actual submission dates' +
            (f' | {data.submissions.unknown_dates} undated excluded' if data.submissions.unknown_dates else ''))
        self.activity.clear()
        if not data.activity:
            self.activity.addItem('No recorded activity')
        for entry in data.activity:
            item=QListWidgetItem(activity_text(entry)); item.setToolTip(item.text()); item.setData(Qt.ItemDataRole.UserRole,entry.event); self.activity.addItem(item)

    def drill(self,key):
        if self.window.busy or self.dirty or self.loading or not self.data:return
        p=self.data.population(key)
        if p.ids is None:return
        self.window.dashboard_drill(key,p.ids)

    def open_activity(self,item):
        if self.window.busy or self.dirty or not self.data:return
        e=item.data(Qt.ItemDataRole.UserRole)
        if e is not None:
            if e.application_id is not None:self.window.dashboard_drill('activity_application',(e.application_id,))
            elif e.job_id is not None:self.window.open_job_from_issue(e.job_id)
