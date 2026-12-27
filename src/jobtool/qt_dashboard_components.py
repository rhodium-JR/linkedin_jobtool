"""Lightweight reusable native Qt chart and metric-card components."""
from math import ceil
from PySide6.QtCore import Qt, QRectF, QLineF
from PySide6.QtGui import QColor, QPainter, QPen
from PySide6.QtWidgets import QLabel, QPushButton, QVBoxLayout, QWidget, QSizePolicy, QToolTip
from .services.analytics_contracts import Period


class MetricCard(QPushButton):
    def __init__(self, title, callback):
        super().__init__()
        self.title = title
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setStyleSheet('''QPushButton {background:#202833; border:1px solid #374454; border-radius:7px; padding:0;}
            QPushButton:hover {background:#29394a; border-color:#64a7d8;}
            QPushButton:focus {border-color:#64a7d8;} QLabel {background:transparent; border:none;}''')
        layout = QVBoxLayout(self); layout.setContentsMargins(10,7,10,7); layout.setSpacing(1)
        self.heading = QLabel(title); self.heading.setStyleSheet('color:#c9d8e6; font-weight:600;')
        self.value = QLabel('-'); self.value.setStyleSheet('font-size:23pt; font-weight:600; color:#e8f5ff;')
        self.detail = QLabel('Loading'); self.detail.setStyleSheet('color:#9eafc1; font-size:9pt;'); self.detail.setWordWrap(True)
        for label in (self.heading, self.value, self.detail):
            label.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
            layout.addWidget(label)
        self.setMinimumHeight(88); self.setSizePolicy(QSizePolicy.Policy.Expanding,QSizePolicy.Policy.Preferred)
        self.clicked.connect(callback)
        self.setEnabled(False)

    def update_metric(self, count, detail, enabled):
        self.value.setText('Unavailable' if count is None else f'{count:,}' if isinstance(count, (int, float)) else str(count))
        self.value.setStyleSheet('font-size:13pt; font-weight:600; color:#b8c5d4;' if count is None else
                                 'font-size:23pt; font-weight:600; color:#e8f5ff;')
        self.detail.setText(detail)
        self.setAccessibleName(f'{self.title}: {self.value.text()}. {detail}')
        self.setToolTip(self.accessibleName()); self.setEnabled(enabled and count is not None)


class SubmissionChart(QWidget):
    """Integer-count bar chart; per-bucket native mouse tooltips including zeros."""
    def __init__(self, *, unit="submission(s)", empty_message="No dated submissions"):
        super().__init__()
        self.series = None; self._plot = QRectF(); self.setMouseTracking(True)
        self.unit = unit
        self.empty_message = empty_message
        self.setMinimumHeight(155); self.setSizePolicy(QSizePolicy.Policy.Expanding,QSizePolicy.Policy.Expanding)
        self.setAccessibleName('Actual application submissions over time')

    def set_series(self, data):
        self.series = data; self.update()

    def paintEvent(self, _event):
        p = QPainter(self); p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.fillRect(self.rect(), QColor('#202530'))
        buckets = self.series.buckets if self.series is not None else ()
        self._plot = QRectF(36, 10, max(1, self.width()-48), max(1, self.height()-39))
        plot = self._plot
        if not buckets:
            p.setPen(QColor('#b4c2d0')); p.drawText(self.rect(), Qt.AlignmentFlag.AlignCenter,
                self.empty_message if self.series is not None else 'Awaiting data')
            p.end(); return
        max_count = max(b.count for b in buckets)
        step = max(1, ceil(max_count/4)); ceiling = max(step, ceil(max_count/step)*step)
        p.setFont(self.font()); fm = p.fontMetrics()
        for tick in range(0, ceiling+1, step):
            y = plot.bottom() - plot.height()*tick/ceiling
            p.setPen(QPen(QColor('#3b4655'), 1)); p.drawLine(QLineF(plot.left(),y,plot.right(),y))
            p.setPen(QColor('#aab8c8')); p.drawText(QRectF(0,y-8,32,16), Qt.AlignmentFlag.AlignRight|Qt.AlignmentFlag.AlignVCenter,str(tick))
        width = plot.width()/len(buckets)
        p.setPen(Qt.PenStyle.NoPen); p.setBrush(QColor('#64a7d8'))
        for i,bucket in enumerate(buckets):
            if bucket.count:
                h = plot.height()*bucket.count/ceiling
                p.drawRect(QRectF(plot.left()+i*width+width*.16,plot.bottom()-h,max(.4,width*.68),h))
        p.setPen(QColor('#b4c2d0'))
        period = self.series.period
        label_every = max(1, ceil((fm.horizontalAdvance('Sep 2026')+8)/width))
        for i in range(0,len(buckets),label_every):
            day = buckets[i].start
            label = day.strftime('%d %b' if period in (Period.DAY,Period.WEEK) else '%b %Y' if period is Period.MONTH else '%Y')
            x = plot.left()+(i+.5)*width
            p.drawText(QRectF(max(0,min(x-39,self.width()-78)),plot.bottom()+4,78,22),Qt.AlignmentFlag.AlignHCenter,label)
        if not max_count:
            p.drawText(plot,Qt.AlignmentFlag.AlignCenter,'No activity in this period')
        p.end()

    def mouseMoveEvent(self, event):
        buckets = self.series.buckets if self.series is not None else ()
        if buckets and self._plot.contains(event.position()):
            index = min(len(buckets)-1,int((event.position().x()-self._plot.left())/self._plot.width()*len(buckets)))
            b = buckets[index]
            period = b.start.isoformat() if b.start == b.end else f'{b.start.isoformat()} to {b.end.isoformat()}'
            QToolTip.showText(event.globalPosition().toPoint(), f'{period}: {b.count} {self.unit}', self)
        else:
            QToolTip.hideText()
