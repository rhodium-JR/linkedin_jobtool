"""Opt-in interface preferences; no database IDs, plans, credentials or workflow modes."""
from contextlib import ExitStack
import json
from pathlib import Path
from PySide6.QtCore import QDate, QSignalBlocker
from PySide6.QtWidgets import QComboBox, QLineEdit, QSpinBox, QCheckBox, QDateEdit
from .services.settings_config import read_bytes, _atomic, SettingsError

FLAGS=('jobs','dashboard','analytics')
CONTROLS={
    'jobs':('search','filter_combo','stage_filter','minimum_score','discovery_filter','match_status_filter','hide_submitted'),
    'dashboard':('period','start','end'),
    'analytics':('period','start','end','aggregation','company','location','outcome','maturity','origin','score_enabled','score_min','score_max','threshold'),
}
PANELS={'jobs':'jobs_panel','dashboard':'dashboard_panel','analytics':'analytics_panel'}


def value(widget):
    if isinstance(widget,QComboBox):return widget.currentText()
    if isinstance(widget,QLineEdit):return widget.text()
    if isinstance(widget,QSpinBox):return widget.value()
    if isinstance(widget,QCheckBox):return widget.isChecked()
    if isinstance(widget,QDateEdit):return widget.date().toString('yyyy-MM-dd')


def apply_value(widget,saved):
    if isinstance(widget,QComboBox) and isinstance(saved,str) and widget.findText(saved)>=0:widget.setCurrentText(saved)
    elif isinstance(widget,QLineEdit) and isinstance(saved,str) and len(saved)<=2000:widget.setText(saved)
    elif isinstance(widget,QSpinBox) and type(saved) is int and widget.minimum()<=saved<=widget.maximum():widget.setValue(saved)
    elif isinstance(widget,QCheckBox) and type(saved) is bool:widget.setChecked(saved)
    elif isinstance(widget,QDateEdit) and isinstance(saved,str):
        date=QDate.fromString(saved,'yyyy-MM-dd')
        if date.isValid() and widget.minimumDate()<=date<=widget.maximumDate():widget.setDate(date)


class InterfacePreferences:
    def __init__(self,window):
        self.window=window;self.path=Path(window.project_root)/'user_data'/'interface_preferences.json'
        self.enabled={key:False for key in FLAGS};self.saved={};self.problem=False
        try:
            raw=read_bytes(self.path,65536)
            if raw is not None:
                data=json.loads(raw)
                if data.get('version')!=1 or not isinstance(data.get('enabled'),dict) or not isinstance(data.get('filters'),dict):raise ValueError
                self.enabled={key:data['enabled'].get(key) is True for key in FLAGS};self.saved=data['filters']
        except (ValueError,TypeError,AttributeError,OSError,SettingsError):self.problem=True

    def restore(self):
        for key in FLAGS:
            if not self.enabled[key]:continue
            panel=getattr(self.window,PANELS[key]);items=self.saved.get(key,{})
            if not isinstance(items,dict):continue
            with ExitStack() as stack:
                for name in CONTROLS[key]:
                    widget=getattr(panel,name);stack.enter_context(QSignalBlocker(widget));apply_value(widget,items.get(name))
            if key in ('dashboard','analytics') and panel.start.date()>panel.end.date():
                with QSignalBlocker(panel.start):panel.start.setDate(panel.end.date())
            if key=='dashboard':
                panel.start.setVisible(panel.period.currentText()=='Custom date range');panel.end.setVisible(panel.period.currentText()=='Custom date range')
                panel.invalidate()
            if key=='analytics':
                if panel.score_min.value()>panel.score_max.value():
                    with QSignalBlocker(panel.score_enabled):panel.score_enabled.setChecked(False)
                panel.configure_filters();panel.invalidate()
            if key=='jobs':panel.render()

    def capture(self):
        result={}
        for key in FLAGS:
            if not self.enabled[key]:continue
            panel=getattr(self.window,PANELS[key])
            # Never persist an explicit Analytics/Dashboard vacancy snapshot or its temporary filters.
            if key=='jobs' and panel.dashboard_ids is not None:continue
            result[key]={name:value(getattr(panel,name)) for name in CONTROLS[key]}
        return result

    def save(self, *, explicit=False):
        if not explicit and not self.path.exists() and not any(self.enabled.values()):return
        if self.problem and not explicit:return
        _atomic(self.path,json.dumps({'version':1,'enabled':self.enabled,'filters':self.capture()},ensure_ascii=False).encode('utf-8'))
        self.problem=False

    def reset(self):
        w=self.window;self.enabled=dict.fromkeys(FLAGS,False);self.saved={}
        w.jobs_panel.reset_filters();w.jobs_panel.reset_columns();w.dashboard_panel.period.setCurrentIndex(0)
        today=QDate.currentDate();w.dashboard_panel.start.setDate(today.addDays(-6));w.dashboard_panel.end.setDate(today)
        w.analytics_panel.reset_filters();self.save(explicit=True)
