"""Settings editing widgets; no filesystem changes or workflow execution."""
from pathlib import Path
from PySide6.QtCore import Qt, QSignalBlocker, QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (QComboBox, QHBoxLayout, QHeaderView, QInputDialog, QLabel, QLineEdit,
    QMessageBox, QPushButton, QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget)
from .services.settings_config import rule_duplicates


def label(text=''):
    w=QLabel(text);w.setWordWrap(True);return w


def button(text,callback,layout=None):
    w=QPushButton(text);w.clicked.connect(callback)
    if layout is not None:layout.addWidget(w)
    return w


def yes(parent,title,text):
    return QMessageBox.question(parent,title,text,QMessageBox.StandardButton.Yes|QMessageBox.StandardButton.No,
                                  QMessageBox.StandardButton.No)==QMessageBox.StandardButton.Yes


def open_path(parent,path):
    try:
        path=Path(path)
        if not path.exists() or not QDesktopServices.openUrl(QUrl.fromLocalFile(str(path.resolve()))):raise OSError
    except (ValueError,OSError,RuntimeError):QMessageBox.warning(parent,'Unavailable','The selected path is missing or could not be opened.')


class LiteralEditor(QWidget):
    """Edit supported literal rows without executing source Python."""
    def __init__(self,kind,rows,changed):
        super().__init__();self.kind=kind;self.changed=changed;self.tables=[]
        layout=QVBoxLayout(self);layout.setContentsMargins(0,0,0,0)
        self.category=QComboBox()
        if kind=='rules':
            self.category.addItems(('Job title exclusions','Description exclusions','Location exclusions','Company exclusions'));layout.addWidget(self.category)
        self.search=QLineEdit();self.search.setPlaceholderText('Find existing terms' if kind=='rules' else 'Find searches');layout.addWidget(self.search)
        self.search.textChanged.connect(self.update_visible)
        for i in range(4 if kind=='rules' else 1):
            table=QTableWidget(0,2 if kind=='rules' else 3);self.tables.append(table)
            table.setHorizontalHeaderLabels(('Exclusion term','Rejection reason') if kind=='rules' else ('Search name','Country','Full search URL'))
            table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
            table.verticalHeader().hide();table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
            layout.addWidget(table,1);table.setVisible(i==0)
            for row in (rows[i] if kind=='rules' else rows):self.append(table,row)
            table.itemChanged.connect(self.modified)
        self.category.currentIndexChanged.connect(self.switch)
        row=QHBoxLayout();layout.addLayout(row)
        button('Add',self.add,row);button('Remove',self.remove,row)
        if kind=='rules':button('Paste terms',self.paste,row)
        else:button('Duplicate',self.duplicate,row)
        button('Move up',lambda:self.move(-1),row);button('Move down',lambda:self.move(1),row)
        self.validation=label();layout.addWidget(self.validation);self.check()

    def current(self):return self.tables[max(0,self.category.currentIndex())]
    def append(self,table,values):
        i=table.rowCount();table.insertRow(i)
        for col,value in enumerate(values):table.setItem(i,col,QTableWidgetItem(value))
    def rows(self,table):
        return tuple(tuple(table.item(i,j).text() if table.item(i,j) else '' for j in range(table.columnCount())) for i in range(table.rowCount()))
    def values(self):return tuple(self.rows(t) for t in self.tables) if self.kind=='rules' else self.rows(self.tables[0])
    def switch(self,index):
        for i,t in enumerate(self.tables):t.setVisible(i==index)
        self.update_visible();self.check()
    def update_visible(self,*_):
        table=self.current();needle=self.search.text().casefold()
        for i,row in enumerate(self.rows(table)):table.setRowHidden(i,not any(needle in x.casefold() for x in row))
    def check(self):
        if not hasattr(self,'validation'):return
        if self.kind=='rules':
            rows=self.rows(self.current());duplicates=rule_duplicates(rows)
            empty=sum(not a.strip() or not b.strip() for a,b in rows)
            self.validation.setText(f'{len(rows)} terms | {len(duplicates)} duplicate normalised terms | {empty} empty rows. Order matters.')
        else:self.validation.setText(f'{self.current().rowCount()} searches. The URL contains LinkedIn search parameters.')
    def modified(self,*_):self.check();self.changed()
    def add(self):
        t=self.current();self.append(t,('',)*t.columnCount());t.setCurrentCell(t.rowCount()-1,0);t.editItem(t.item(t.rowCount()-1,0));self.modified()
    def remove(self):
        t=self.current()
        for i in sorted({x.row() for x in t.selectedIndexes()},reverse=True):t.removeRow(i)
        self.modified()
    def duplicate(self):
        t=self.current();i=t.currentRow()
        if i>=0:self.append(t,self.rows(t)[i]);t.setCurrentCell(t.rowCount()-1,0);self.modified()
    def paste(self):
        text,ok=QInputDialog.getMultiLineText(self,'Paste exclusions','One term per line. Optional tab-separated reason; otherwise the term is used as reason.')
        if ok:self.paste_text(text)
    def paste_text(self,text):
        t=self.current()
        for line in text.splitlines():
            if not line.strip():continue
            term,sep,reason=line.partition('\t');self.append(t,(term.strip(),reason.strip() if sep else term.strip()))
        self.modified()
    def move(self,delta):
        t=self.current();i=t.currentRow();j=i+delta
        if i<0 or not 0<=j<t.rowCount():return
        with QSignalBlocker(t):
            for c in range(t.columnCount()):
                a,b=t.takeItem(i,c),t.takeItem(j,c);t.setItem(i,c,b);t.setItem(j,c,a)
        t.setCurrentCell(j,0);self.modified()
