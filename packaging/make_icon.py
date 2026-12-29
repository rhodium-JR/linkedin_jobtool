"""Draw an original, compact job-document search icon."""
from pathlib import Path
import struct
from PySide6.QtCore import QBuffer, QIODevice, QRectF, Qt
from PySide6.QtGui import QImage, QPainter, QColor, QPen

image = QImage(256, 256, QImage.Format_ARGB32)
image.fill(Qt.transparent)
p = QPainter(image)
p.setRenderHint(QPainter.Antialiasing)
p.setPen(Qt.NoPen)
p.setBrush(QColor('#20344a'))
p.drawRoundedRect(QRectF(8,8,240,240),49,49)
p.setBrush(QColor('#e8edf2'))
p.drawRoundedRect(QRectF(47,37,120,164),12,12)
p.setPen(QPen(QColor('#54758d'),10,Qt.SolidLine,Qt.RoundCap))
for y in (76,105,134):
    p.drawLine(65,y,145,y)
p.setBrush(QColor('#20344a'))
p.setPen(QPen(QColor('#8ed5c4'),15,Qt.SolidLine,Qt.RoundCap))
p.drawEllipse(QRectF(115,115,75,75))
p.drawLine(180,181,212,214)
p.end()
# PNG-compressed icon, understood by Windows Vista and later.
b=QBuffer(); b.open(QIODevice.WriteOnly); image.save(b,'PNG'); raw=bytes(b.data())
Path('resources/jobtool.ico').write_bytes(struct.pack('<HHHBBBBHHII',0,1,1,0,0,0,0,1,32,len(raw),22)+raw)
