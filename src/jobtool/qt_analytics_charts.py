"""Native aggregate charts, with no web or plotting dependency."""
from math import ceil, log10
from PySide6.QtCore import Qt, QRectF, QLineF
from PySide6.QtGui import QColor, QPainter, QPen
from PySide6.QtWidgets import QWidget, QSizePolicy, QToolTip


class AggregateChart(QWidget):
    """Grouped bars with labelled axes and exact hover values, including unknowns."""
    def __init__(self, chart):
        super().__init__(); self.chart=chart; self.hits=[]
        self.setMouseTracking(True);self.setAccessibleName(chart.title)
        self.setSizePolicy(QSizePolicy.Policy.Ignored,QSizePolicy.Policy.Fixed)
        self.setMinimumHeight(max(155,min(350,52+24*len(chart.labels))) if chart.horizontal else 200)
        self.setToolTip(chart.note)

    def paintEvent(self,event):
        p=QPainter(self);p.setRenderHint(QPainter.RenderHint.Antialiasing);p.fillRect(self.rect(),QColor('#202530'))
        self.hits=[];chart=self.chart;n=len(chart.labels);lines=chart.lines;fm=p.fontMetrics()
        if not n or not lines:
            p.setPen(QColor('#b4c2d0'));p.drawText(self.rect(),Qt.AlignmentFlag.AlignCenter,'No recorded data');p.end();return
        known=[v for _,_,values in lines for v in values if v is not None]
        if not known:
            p.setPen(QColor('#b4c2d0'));p.drawText(self.rect(),Qt.AlignmentFlag.AlignCenter,'Usage / values unavailable');p.end();return
        maximum=chart.max_value or max(known); scale=max(1,10**int(log10(max(1,maximum/4))))
        step=max(1,ceil(maximum/4/scale)*scale) if chart.max_value is None else max(1,chart.max_value//4)
        ceiling=max(step,ceil(maximum/step)*step) if chart.max_value is None else chart.max_value
        # Wrap legend in the available width instead of expanding the workspace.
        x,y=8,5
        for name,colour,_ in lines:
            width=fm.horizontalAdvance(name)+24
            if x+width>self.width()-6 and x>8:x=8;y+=fm.height()+3
            p.fillRect(QRectF(x,y+3,9,9),QColor(colour));p.setPen(QColor('#c0cbd8'))
            p.drawText(QRectF(x+13,y,width-13,fm.height()+2),Qt.AlignmentFlag.AlignVCenter,name);x+=width
        top=y+fm.height()+9
        label_width=min(145,max(75,self.width()*.32)) if chart.horizontal else max(36,fm.horizontalAdvance(f'{ceiling:g}')+10)
        plot=QRectF(label_width,top,max(1,self.width()-label_width-12),max(1,self.height()-top-30))
        for tick in range(0,int(ceiling)+1,int(step)):
            p.setPen(QPen(QColor('#394451'),1))
            if chart.horizontal:
                x=plot.left()+plot.width()*tick/ceiling;p.drawLine(QLineF(x,plot.top(),x,plot.bottom()))
                p.setPen(QColor('#aab8c8'));p.drawText(QRectF(x-30,plot.bottom()+3,60,20),Qt.AlignmentFlag.AlignHCenter,f'{tick:,}')
            else:
                y=plot.bottom()-plot.height()*tick/ceiling;p.drawLine(QLineF(plot.left(),y,plot.right(),y))
                p.setPen(QColor('#aab8c8'));p.drawText(QRectF(0,y-9,label_width-4,18),Qt.AlignmentFlag.AlignRight|Qt.AlignmentFlag.AlignVCenter,f'{tick:,}')
        width=(plot.height() if chart.horizontal else plot.width())/n
        # Draw only readable category labels; exact full names remain in tooltips/tables.
        every=max(1,ceil((fm.height()+2 if chart.horizontal else 72)/width))
        for i,label in enumerate(chart.labels):
            if i%every==0:
                p.setPen(QColor('#b4c2d0'))
                if chart.horizontal:
                    p.drawText(QRectF(3,plot.top()+i*width,label_width-7,width),Qt.AlignmentFlag.AlignRight|Qt.AlignmentFlag.AlignVCenter,fm.elidedText(label,Qt.TextElideMode.ElideRight,int(label_width-8)))
                else:
                    x=plot.left()+(i+.5)*width;p.drawText(QRectF(max(0,min(x-34,self.width()-68)),plot.bottom()+4,68,20),Qt.AlignmentFlag.AlignHCenter,fm.elidedText(label,Qt.TextElideMode.ElideRight,66))
            values=[]
            for name,colour,items in lines:
                v=items[i]; values.append(f'{name}: {v:,}' if v is not None else f'{name}: unavailable')
            # Each category gets a single hover region, so zero bars are inspectable.
            hit=QRectF(plot.left(),plot.top()+i*width,plot.width(),width) if chart.horizontal else QRectF(plot.left()+i*width,plot.top(),width,plot.height())
            self.hits.append((hit,label+'\n'+'\n'.join(values)))
            each=width*.78/len(lines)
            for j,(_,colour,items) in enumerate(lines):
                v=items[i]
                if v is None or v==0:continue
                p.setPen(Qt.PenStyle.NoPen);p.setBrush(QColor(chart.category_colours[i] if chart.category_colours else colour))
                if chart.horizontal:
                    p.drawRect(QRectF(plot.left(),hit.top()+width*.11+j*each,plot.width()*v/ceiling,max(.5,each*.9)))
                else:
                    h=plot.height()*v/ceiling;p.drawRect(QRectF(hit.left()+width*.11+j*each,plot.bottom()-h,max(.5,each*.9),h))
        p.end()

    def mouseMoveEvent(self,event):
        for rect,text in self.hits:
            if rect.contains(event.position()):QToolTip.showText(event.globalPosition().toPoint(),text,self);return
        QToolTip.hideText()
