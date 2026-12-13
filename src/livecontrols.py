"""Painted Qt widgets and icons for the split-tunneling interface."""

from PySide6.QtCore import QPointF, QRect, QRectF, QSize, Qt
from PySide6.QtGui import QColor, QFontMetrics, QIcon, QIconEngine, QPainter, QPainterPath, QPen, QPixmap
from PySide6.QtWidgets import QCheckBox, QStyle, QStyleOptionButton


class Switch(QCheckBox):
    _TRACK_WIDTH = 40
    _TRACK_HEIGHT = 24
    _KNOB_SIZE = 16
    _EDGE = 4
    _GAP = 8

    def sizeHint(self):
        metrics = QFontMetrics(self.font())
        width = self._TRACK_WIDTH + 2 * self._EDGE
        if self.text():
            width += self._GAP + metrics.size(Qt.TextFlag.TextShowMnemonic, self.text()).width()
        height = max(self._TRACK_HEIGHT + 2 * self._EDGE, metrics.height() + 2 * self._EDGE)
        return QSize(width, height)

    def minimumSizeHint(self):
        return self.sizeHint()

    def hitButton(self, pos):
        return self.rect().contains(pos)

    def paintEvent(self, event):
        option = QStyleOptionButton()
        self.initStyleOption(option)
        outer = self.rect()
        track = QRect(self._EDGE, (outer.height() - self._TRACK_HEIGHT) // 2,
                      self._TRACK_WIDTH, self._TRACK_HEIGHT)
        track = QRectF(QStyle.visualRect(option.direction, outer, track))
        rtl = option.direction == Qt.LayoutDirection.RightToLeft
        checked = self.checkState() == Qt.CheckState.Checked
        partial = self.checkState() == Qt.CheckState.PartiallyChecked
        enabled = self.isEnabled()
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)

        if enabled and self.hasFocus() and option.state & QStyle.StateFlag.State_KeyboardFocusChange:
            painter.setPen(QPen(QColor("#E4E4E7"), 1.0))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawRoundedRect(track.adjusted(-3, -3, 3, 3), 15, 15)

        fill = "#1F1F23"
        border = "#D97706" if checked or partial else "#3F3F46"
        knob_color = "#FDBA74" if checked or partial else "#A1A1AA"
        if not enabled:
            border = "#78350F" if checked or partial else "#313136"
            knob_color = "#95653E" if checked or partial else "#52525B"
        elif self.isDown():
            fill = "#3F3026" if checked or partial else "#313136"
        elif self.underMouse():
            fill = "#332922" if checked or partial else "#2A2A2F"

        painter.setPen(QPen(QColor(border), 1.0))
        painter.setBrush(QColor(fill))
        painter.drawRoundedRect(track.adjusted(0.5, 0.5, -0.5, -0.5), 11.5, 11.5)

        inset = (self._TRACK_HEIGHT - self._KNOB_SIZE) / 2
        knob_x = track.left() + inset
        if partial:
            knob_x = track.center().x() - self._KNOB_SIZE / 2
        elif checked != rtl:
            knob_x = track.right() - inset - self._KNOB_SIZE
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(knob_color))
        painter.drawEllipse(QRectF(knob_x, track.top() + inset, self._KNOB_SIZE, self._KNOB_SIZE))

        if self.text():
            label_start = self._EDGE + self._TRACK_WIDTH + self._GAP
            label = QRect(label_start, 0, max(0, outer.width() - label_start - self._EDGE), outer.height())
            label = QStyle.visualRect(option.direction, outer, label)
            alignment = Qt.AlignmentFlag.AlignRight if rtl else Qt.AlignmentFlag.AlignLeft
            flags = alignment | Qt.AlignmentFlag.AlignVCenter | Qt.TextFlag.TextShowMnemonic
            if not self.style().styleHint(QStyle.StyleHint.SH_UnderlineShortcut, option, self):
                flags |= Qt.TextFlag.TextHideMnemonic
            metrics = QFontMetrics(self.font())
            text = metrics.elidedText(self.text(), Qt.TextElideMode.ElideRight, label.width(), flags)
            painter.setPen(QColor("#FAFAFA" if enabled else "#86868F"))
            painter.drawText(label, flags, text)


# Icon geometry uses a 24-point canvas with an inset for the rounded stroke.
_POLYLINES = {
    "history": (((3, 5), (3, 10), (8, 10)), ((12, 7), (12, 12), (15.5, 14))),
    "update": (((12, 3), (12, 15)), ((8, 11), (12, 15), (16, 11)), ((4, 15), (4, 20), (20, 20), (20, 15))),
    "plus": (((12, 5), (12, 19)), ((5, 12), (19, 12))),
    "running": (((5, 3.5), (19, 3.5), (19, 20.5), (5, 20.5), (5, 3.5)), ((10, 8), (15.5, 12), (10, 16), (10, 8))),
    "trash": (((4, 6), (20, 6)), ((9, 6), (9, 3.5), (15, 3.5), (15, 6)), ((6, 6), (7, 20), (17, 20), (18, 6)),
              ((10, 10), (10, 16)), ((14, 10), (14, 16))),
    "search": (((15.5, 15.5), (20.5, 20.5)),),
    "refresh": (((20, 4), (20, 9), (15, 9)), ((4, 20), (4, 15), (9, 15))),
    "info": (((12, 11.5), (12, 16.5)),),
    "dns": (((6.5, 8), (7, 8)), ((6.5, 16), (7, 16)), ((15, 8), (17.5, 8)), ((15, 16), (17.5, 16))),
    "folder": (((3, 6), (9, 6), (11, 8), (21, 8), (21, 19), (3, 19), (3, 6)),),
    "ip": (((8, 7), (8, 17)), ((12, 17), (12, 7), (15.5, 7), (17, 8.5), (17, 10.5), (15.5, 12), (12, 12))),
    "network": (((12, 9), (12, 13), (6, 13), (6, 16)), ((12, 13), (18, 13), (18, 16))),
    "check": (((5, 12), (10, 17), (19, 7)),),
    "shield": (((9, 12), (11, 14), (15, 10)),),
}
_ELLIPSES = {
    "globe": ((3, 3, 18, 18), (8, 3, 8, 18)),
    "search": ((3.5, 3.5, 14, 14),),
    "info": ((3, 3, 18, 18),),
}
_RECTANGLES = {
    "apps": ((3.5, 3.5, 7, 7), (13.5, 3.5, 7, 7), (3.5, 13.5, 7, 7), (13.5, 13.5, 7, 7)),
    "dns": ((3.5, 4, 17, 8), (3.5, 12, 17, 8)),
    "ip": ((3, 4.5, 18, 15),),
    "network": ((9, 3, 6, 6), (3, 16, 6, 5), (15, 16, 6, 5)),
}


def _draw_icon(painter, name):
    for points in _POLYLINES.get(name, ()):
        path = QPainterPath(QPointF(*points[0]))
        for x, y in points[1:]:
            path.lineTo(x, y)
        if points[0] == points[-1]:
            path.closeSubpath()
        painter.drawPath(path)
    for bounds in _ELLIPSES.get(name, ()):
        painter.drawEllipse(QRectF(*bounds))
    for bounds in _RECTANGLES.get(name, ()):
        painter.drawRoundedRect(QRectF(*bounds), 1.4, 1.4)

    if name == "globe":
        painter.drawLine(QPointF(3, 12), QPointF(21, 12))
    elif name == "history":
        painter.drawArc(QRectF(3.5, 3.5, 17, 17), 155 * 16, -288 * 16)
    elif name == "refresh":
        bounds = QRectF(3.75, 3.75, 16.5, 16.5)
        painter.drawArc(bounds, 22 * 16, 139 * 16)
        painter.drawArc(bounds, 202 * 16, 139 * 16)
    elif name == "info":
        painter.drawPoint(QPointF(12, 8))
    elif name == "shield":
        path = QPainterPath(QPointF(12, 3))
        path.lineTo(19.5, 6)
        path.lineTo(19.5, 12)
        path.cubicTo(19.5, 16, 16.5, 19.5, 12, 21)
        path.cubicTo(7.5, 19.5, 4.5, 16, 4.5, 12)
        path.lineTo(4.5, 6)
        path.closeSubpath()
        painter.drawPath(path)


class _LineIcon(QIconEngine):
    def __init__(self, name, color, size):
        super().__init__()
        self._name = name
        self._color = QColor(color)
        self._size = size

    def clone(self):
        return _LineIcon(self._name, self._color, self._size)

    def availableSizes(self, mode, state):
        return [QSize(self._size, self._size)]

    def actualSize(self, size, mode, state):
        side = min(size.width(), size.height())
        return QSize(side, side)

    def paint(self, painter, rect, mode, state):
        side = min(rect.width(), rect.height())
        if side <= 0:
            return
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.translate(rect.x() + (rect.width() - side) / 2, rect.y() + (rect.height() - side) / 2)
        painter.scale(side / 24, side / 24)
        color = QColor("#71717A") if mode == QIcon.Mode.Disabled else self._color
        painter.setPen(QPen(color, 1.65, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        _draw_icon(painter, self._name)
        painter.restore()

    def pixmap(self, size, mode, state):
        return self.scaledPixmap(size, mode, state, 1.0)

    def scaledPixmap(self, size, mode, state, scale):
        dimensions = self.actualSize(size, mode, state) * scale
        pixmap = QPixmap(dimensions)
        if pixmap.isNull():
            return pixmap
        pixmap.fill(Qt.GlobalColor.transparent)
        painter = QPainter(pixmap)
        self.paint(painter, pixmap.rect(), mode, state)
        painter.end()
        pixmap.setDevicePixelRatio(scale)
        return pixmap


def icon(name, color="#E4E4E7", size=20) -> QIcon:
    """Return a scalable outline icon, or an empty icon for an unknown name."""
    if name not in _POLYLINES and name not in _ELLIPSES and name not in _RECTANGLES:
        return QIcon()
    return QIcon(_LineIcon(name, color, size))
