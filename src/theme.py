"""Shared desktop styling for Amnezia Live. Colors follow AmneziaVPN 5.1.1.10."""
import ctypes

from PySide6.QtCore import QEvent, QObject, QSize, Qt
from PySide6.QtGui import QColor, QFont, QPainter, QPalette
from PySide6.QtWidgets import QDialog, QHBoxLayout, QLabel, QMainWindow, QWidget

from livecontrols import icon


class _TitleBar(QObject):
    def eventFilter(self, widget, event):
        if event.type() == QEvent.Type.Show and isinstance(widget, (QMainWindow, QDialog)) and widget.isWindow():
            # Keep native Windows resizing, snap layouts and system menu.
            try:
                dark = ctypes.c_int(1)
                ctypes.WinDLL("dwmapi", winmode=0x800).DwmSetWindowAttribute(
                    ctypes.c_void_p(int(widget.winId())), 20, ctypes.byref(dark), ctypes.sizeof(dark))
            except (AttributeError, OSError):
                pass
        return False


def native_title_bars(app):
    if app.platformName() == "windows":
        app.installEventFilter(_TitleBar(app))


def apply_theme(window):
    font = QFont(["PT Root UI VF", "PT Root UI", "Segoe UI"])
    font.setPixelSize(14)
    window.setFont(font)
    palette = window.palette()
    for role, color in (
        (QPalette.Window, "#101012"), (QPalette.WindowText, "#FAFAFA"),
        (QPalette.Base, "#18181B"), (QPalette.Text, "#E4E4E7"),
        (QPalette.Button, "#1F1F23"), (QPalette.ButtonText, "#E4E4E7"),
        (QPalette.Highlight, "#49321F"), (QPalette.HighlightedText, "#FAFAFA"),
        (QPalette.PlaceholderText, "#A1A1AA"), (QPalette.Link, "#FDBA74"),
    ):
        palette.setColor(role, QColor(color))
    window.setPalette(palette)
    window.setStyleSheet(STYLESHEET)


def action(button, symbol, role=""):
    if role:
        button.setObjectName(role)
    if symbol:
        color = {"danger": "#F87171", "accent": "#FDBA74", "primary": "#09090B"}.get(role, "#E4E4E7")
        button.setIcon(icon(symbol, color))
        button.setIconSize(QSize(18, 18))
    button.setCursor(Qt.PointingHandCursor)


class ConnectionLabel(QLabel):
    def __init__(self):
        super().__init__("Проверка подключения")
        self.setObjectName("connection")
        self.setContentsMargins(26, 0, 0, 0)
        self._online = icon("shield", "#4ADE80")
        self._unknown = icon("info", "#FDBA74")

    def paintEvent(self, event):
        super().paintEvent(event)
        mark = self._online if self.property("online") else self._unknown
        with QPainter(self) as painter:
            mark.paint(painter, 0, (self.height() - 20) // 2, 20, 20)


def notice(text):
    group = QWidget()
    group.setObjectName("notice")
    row = QHBoxLayout(group)
    row.setContentsMargins(12, 9, 12, 9)
    row.setSpacing(9)
    marker = QLabel()
    marker.setPixmap(icon("info", "#FDBA74").pixmap(18, 18))
    row.addWidget(marker, 0, Qt.AlignTop)
    label = QLabel(text)
    label.setObjectName("noticeText")
    label.setTextFormat(Qt.PlainText)
    label.setWordWrap(True)
    row.addWidget(label, 1)
    return group


def table_style(table):
    table.setIconSize(QSize(19, 19))
    table.verticalHeader().setDefaultSectionSize(44)
    table.horizontalHeader().setDefaultAlignment(Qt.AlignLeft | Qt.AlignVCenter)
    table.horizontalHeader().setHighlightSections(False)
    table.horizontalHeader().setMinimumSectionSize(74)
    table.setMouseTracking(True)


STYLESHEET = """
QMainWindow, QDialog, #windowContent, #siteContent, QTabWidget#navigation {
    background: #101012; color: #FAFAFA;
}
QWidget { font-family: "PT Root UI VF", "PT Root UI", "Segoe UI"; font-size: 14px; }
QTabWidget#navigation::pane { border: 0; }
QTabWidget#navigation::tab-bar { left: 0; }
QTabBar { background: #1F1F23; border-radius: 16px; }
QTabBar::tab {
    min-width: 136px; height: 40px; border: 1px solid transparent; border-radius: 16px;
    color: #E4E4E7; background: transparent; padding: 0 14px; font-size: 15px;
}
QTabBar::tab:hover { background: #313136; }
QTabBar::tab:selected { background: #1F1F23; color: #FAFAFA; border-color: #FDBA74; }
QTabBar::tab:disabled { color: #86868F; }
QTabBar::tab:focus { border-color: #E4E4E7; }
QLabel { color: #FAFAFA; background: transparent; }
QLabel#title { font-size: 25px; font-weight: 600; }
QLabel#secondary, QLabel#empty { color: #A1A1AA; }
QLabel#count { color: #A1A1AA; padding-left: 12px; border-left: 1px solid #3F3F46; }
QLabel#connection { color: #FDBA74; font-weight: 600; }
QLabel#connection[online="true"] { color: #4ADE80; }
QLabel#notes, #notice { background: #1F1F23; border-radius: 12px; }
QLabel#notes { color: #E4E4E7; padding: 10px 14px; }
QLabel#noticeText { color: #D4D4D8; font-size: 13px; }
QLabel#status { color: #A1A1AA; font-size: 13px; }
QLabel#status[level="warning"] { color: #FDBA74; }
QLabel#status[level="error"] { color: #F87171; }
QFrame#applications, QFrame#siteList { background: #18181B; border-radius: 16px; }
QLineEdit, QListWidget, QPlainTextEdit {
    color: #FAFAFA; background: #1F1F23; border: 1px solid #3F3F46;
    selection-background-color: #78350F; selection-color: #FAFAFA; border-radius: 12px;
}
QLineEdit { padding: 0 12px; min-height: 38px; placeholder-text-color: #A1A1AA; }
QLineEdit:hover { border-color: #86868F; }
QLineEdit:focus, QListWidget:focus, QPlainTextEdit:focus { border-color: #FDBA74; }
QLineEdit:disabled { color: #86868F; border-color: #313136; }
QListWidget, QPlainTextEdit { padding: 6px; }
QListWidget::item { padding: 10px; border-radius: 8px; }
QListWidget::item:selected { background: #49321F; color: #FDBA74; }
QListWidget::item:hover:!selected { background: #313136; }
QListWidget::indicator:unchecked { border: 1px solid #A1A1AA; border-radius: 4px; background: #18181B; }
QListWidget::indicator:unchecked:hover { border-color: #FDBA74; }
QTableWidget { color: #E4E4E7; background: #18181B; border: none;
    selection-background-color: #49321F; selection-color: #FAFAFA; }
QTableWidget::item { padding: 0 8px; border-bottom: 1px solid #313136; }
QTableWidget::item:hover:!selected { background: #1F1F23; }
QTableWidget::item:selected { background: #49321F; color: #FAFAFA; }
QTableWidget::item:focus { border-bottom-color: #FDBA74; }
QHeaderView, QHeaderView::section { background: #18181B; color: #A1A1AA; }
QHeaderView::section { border: none; border-bottom: 1px solid #3F3F46;
    padding: 7px 10px; font-size: 13px; font-weight: 600; }
QPushButton {
    color: #E4E4E7; background: #18181B; border: 1px solid #3F3F46;
    border-radius: 13px; padding: 0 13px; min-height: 38px; font-weight: 600;
}
QPushButton:hover { background: #1F1F23; border-color: #A1A1AA; }
QPushButton:pressed { background: #3F3F46; }
QPushButton#plain, QPushButton#accent { background: transparent; border-color: transparent; }
QPushButton#plain:hover, QPushButton#accent:hover { background: #313136; }
QPushButton#plain:pressed, QPushButton#accent:pressed { background: #3F3F46; }
QPushButton#accent { color: #FDBA74; }
QPushButton#danger { color: #F87171; }
QPushButton#primary { color: #09090B; background: #E4E4E7; border-color: transparent;
    min-width: 112px; padding: 0 17px; min-height: 40px; border-radius: 14px; }
QPushButton#primary:hover { background: #D4D4D8; }
QPushButton#primary:pressed { background: #A1A1AA; }
QPushButton:focus, QPushButton#plain:focus, QPushButton#accent:focus,
QPushButton#primary:focus { border-color: #FDBA74; }
QPushButton:disabled, QPushButton#danger:disabled,
QPushButton#accent:disabled { color: #86868F; border-color: #313136; background: transparent; }
QPushButton#plain:disabled { color: #86868F; background: transparent; border-color: transparent; }
QPushButton#primary:disabled { color: #A1A1AA; background: #313136; border-color: transparent; }
QProgressBar { background: #313136; border: 0; border-radius: 2px; }
QProgressBar::chunk { background: #FDBA74; border-radius: 2px; }
QScrollBar { background: transparent; border: none; }
QScrollBar:vertical { width: 10px; }
QScrollBar:horizontal { height: 10px; }
QScrollBar::handle { background: #52525B; border-radius: 4px; margin: 1px;
    min-height: 24px; min-width: 24px; }
QScrollBar::handle:hover { background: #86868F; }
QScrollBar::add-line, QScrollBar::sub-line { height: 0; width: 0; }
QScrollBar::add-page, QScrollBar::sub-page { background: transparent; }
QToolTip { color: #FAFAFA; background: #313136; border: 1px solid #52525B; padding: 6px; }
QMenuBar { background: #101012; color: #FDBA74; padding: 8px 16px 0; }
QMenuBar::item { padding: 6px; border-radius: 8px; }
QMenuBar::item:selected { background: #1F1F23; }
"""
