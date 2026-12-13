from pathlib import Path
from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QPainter, QPen, QImage, QColor, QPainterPath


def icon():
    target = QImage(256, 256, QImage.Format_ARGB32)
    target.fill(Qt.transparent)
    p = QPainter(target)
    p.setRenderHint(QPainter.Antialiasing)
    p.setBrush(QColor('#087568'))
    p.setPen(Qt.NoPen)
    p.drawRoundedRect(QRectF(5, 5, 246, 246), 55, 55)
    for y, color in [(66, '#ffffff'), (190, '#9be5ca')]:
        pen = QPen(QColor(color), 19, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin)
        p.setPen(pen)
        path = QPainterPath(QPointF(49, 128))
        path.lineTo(81, 128)
        path.cubicTo(123, 128, 110, y, 155, y)
        path.lineTo(203, y)
        path.moveTo(175, y - 27)
        path.lineTo(203, y)
        path.lineTo(175, y + 27)
        p.drawPath(path)
    p.end()
    assert target.save(str(Path(__file__).with_name('app.ico')), 'ICO')


if __name__ == '__main__':
    icon()
