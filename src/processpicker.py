import ctypes
from ctypes import wintypes
import ntpath
import os
import sys
from collections.abc import Callable

import psutil
from PySide6.QtCore import QAbstractNativeEventFilter, QItemSelectionModel, QSignalBlocker, Qt
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QDialog,
    QFrame,
    QHeaderView,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QStackedWidget,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from applist import validate_paths
from livecontrols import icon
from theme import action, table_style


def _path_key(path):
    return ntpath.normcase(ntpath.normpath(path))


def _eligible_path(path):
    if not path or _path_key(path) == _path_key(sys.executable):
        return None
    try:
        canonical = validate_paths([path])[0]
    except (ValueError, RuntimeError, OSError):
        return None
    if _path_key(canonical) != _path_key(sys.executable):
        return canonical
    return None


def _running_apps():
    paths = set()
    apps = {}
    own_pid = os.getpid()
    # psutil's exe accessor can fall back to reading the command line.
    for process in psutil.process_iter(['pid']):
        pid = process.info['pid']
        if pid == own_pid:
            continue
        path = _process_image_path(pid)
        if not path:
            continue
        key = ntpath.normcase(path)
        if key in paths:
            continue
        paths.add(key)
        canonical = _eligible_path(path)
        if canonical:
            apps.setdefault(_path_key(canonical), (ntpath.basename(canonical), canonical))
    return sorted(apps.values(), key=lambda app: (app[0].casefold(), app[1].casefold()))


class _ProcessPicker(QDialog):
    def __init__(self, parent):
        super().__init__(parent)
        self.setWindowTitle('Запущенные приложения')
        self.resize(760, 505)
        self.setMinimumSize(490, 340)
        self.paths = []

        root = QWidget()
        root.setObjectName('windowContent')
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.addWidget(root)
        layout = QVBoxLayout(root)
        layout.setContentsMargins(24, 20, 24, 20)
        layout.setSpacing(12)

        title = QLabel('Запущенные приложения')
        title.setObjectName('title')
        layout.addWidget(title)
        hint = QLabel('Выберите приложения для черновика. Для выбора нескольких используйте Ctrl или Shift.')
        hint.setObjectName('secondary')
        hint.setWordWrap(True)
        layout.addWidget(hint)

        toolbar = QHBoxLayout()
        toolbar.setSpacing(8)
        self._search = QLineEdit()
        self._search.addAction(icon("search", "#A1A1AA"), QLineEdit.LeadingPosition)
        self._search.setPlaceholderText('Поиск по имени или пути')
        self._search.setAccessibleName('Поиск по имени или пути')
        self._search.setClearButtonEnabled(True)
        self._search.textChanged.connect(self._filter)
        toolbar.addWidget(self._search, 1)
        refresh = QPushButton('Обновить')
        action(refresh, "refresh")
        refresh.setAutoDefault(False)
        refresh.clicked.connect(self._refresh)
        toolbar.addWidget(refresh)
        layout.addLayout(toolbar)

        card = QFrame()
        card.setObjectName('applications')
        card_layout = QVBoxLayout(card)
        card_layout.setContentsMargins(8, 8, 8, 10)
        self._table = QTableWidget(0, 2)
        self._table.setHorizontalHeaderLabels(['Приложение', 'Путь к файлу'])
        self._table.setAccessibleName('Список запущенных приложений')
        self._table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self._table.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self._table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self._table.setTextElideMode(Qt.TextElideMode.ElideMiddle)
        self._table.setShowGrid(False)
        self._table.verticalHeader().hide()
        table_style(self._table)
        header = self._table.horizontalHeader()
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.Interactive)
        header.resizeSection(0, 210)
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        self._table.itemSelectionChanged.connect(self._update_selection)
        self._table.cellDoubleClicked.connect(self._accept_row)
        self._empty = QLabel()
        self._empty.setObjectName('empty')
        self._empty.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._empty.setWordWrap(True)
        self._list = QStackedWidget()
        self._list.addWidget(self._table)
        self._list.addWidget(self._empty)
        card_layout.addWidget(self._list)
        layout.addWidget(card, 1)

        actions = QHBoxLayout()
        actions.setSpacing(8)
        self._count = QLabel()
        self._count.setObjectName('secondary')
        actions.addWidget(self._count, 1)
        cancel = QPushButton('Отмена')
        cancel.setAutoDefault(False)
        cancel.clicked.connect(self.reject)
        actions.addWidget(cancel)
        self._add = QPushButton('Добавить в черновик')
        self._add.setObjectName('primary')
        self._add.setDefault(True)
        self._add.clicked.connect(self.accept)
        actions.addWidget(self._add)
        layout.addLayout(actions)

        self._refresh()
        self._search.setFocus()

    def _selected_paths(self):
        rows = self._table.selectionModel().selectedRows()
        return [self._table.item(index.row(), 1).text() for index in sorted(rows, key=lambda index: index.row())]

    def _refresh(self):
        selected = {_path_key(path) for path in self._selected_paths()}
        apps = _running_apps()
        with QSignalBlocker(self._table):
            self._table.clearContents()
            self._table.setRowCount(len(apps))
            for row, (name, path) in enumerate(apps):
                name_item = QTableWidgetItem(name)
                name_item.setIcon(icon("apps", "#A1A1AA"))
                name_item.setToolTip(name)
                self._table.setItem(row, 0, name_item)
                path_item = QTableWidgetItem(path)
                path_item.setToolTip(path)
                self._table.setItem(row, 1, path_item)
                if _path_key(path) in selected:
                    path_item.setSelected(True)
                    name_item.setSelected(True)
        self._filter()

    def _filter(self):
        query = self._search.text().strip().casefold()
        model = self._table.selectionModel()
        visible = 0
        with QSignalBlocker(self._table):
            for row in range(self._table.rowCount()):
                name = self._table.item(row, 0).text()
                path = self._table.item(row, 1).text()
                matches = query in name.casefold() or query in path.casefold()
                if matches:
                    visible += 1
                else:
                    model.select(self._table.model().index(row, 0),
                                 QItemSelectionModel.SelectionFlag.Deselect | QItemSelectionModel.SelectionFlag.Rows)
                self._table.setRowHidden(row, not matches)
        self._empty.setText('По вашему запросу ничего не найдено.' if self._table.rowCount()
                            else 'Нет запущенных приложений, доступных для добавления.')
        self._list.setCurrentWidget(self._table if visible else self._empty)
        self._update_selection()

    def _update_selection(self):
        count = len(self._selected_paths())
        self._count.setText(f'Выбрано: {count}')
        self._add.setEnabled(count > 0)

    def _accept_row(self, row, _column):
        self.paths = [self._table.item(row, 1).text()]
        super().accept()

    def accept(self):
        self.paths = self._selected_paths()
        if self.paths:
            super().accept()


def pick_processes(parent: QWidget | None) -> list[str]:
    dialog = _ProcessPicker(parent)
    try:
        return dialog.paths if dialog.exec() == QDialog.DialogCode.Accepted else []
    finally:
        dialog.deleteLater()


_HOTKEY_ID = 1
_WM_HOTKEY = 0x0312
_HOTKEY_MODIFIERS = 0x4003  # MOD_NOREPEAT | MOD_CONTROL | MOD_ALT
_HOTKEY_KEY = 0x77  # VK_F8
_PROCESS_QUERY_LIMITED_INFORMATION = 0x1000

_user32 = ctypes.WinDLL('user32', use_last_error=True)
_user32.RegisterHotKey.argtypes = (wintypes.HWND, ctypes.c_int, wintypes.UINT, wintypes.UINT)
_user32.RegisterHotKey.restype = wintypes.BOOL
_user32.UnregisterHotKey.argtypes = (wintypes.HWND, ctypes.c_int)
_user32.UnregisterHotKey.restype = wintypes.BOOL
_user32.GetForegroundWindow.argtypes = ()
_user32.GetForegroundWindow.restype = wintypes.HWND
_user32.GetWindowThreadProcessId.argtypes = (wintypes.HWND, ctypes.POINTER(wintypes.DWORD))
_user32.GetWindowThreadProcessId.restype = wintypes.DWORD

_kernel32 = ctypes.WinDLL('kernel32', use_last_error=True)
_kernel32.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
_kernel32.OpenProcess.restype = wintypes.HANDLE
_kernel32.QueryFullProcessImageNameW.argtypes = (
    wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR, ctypes.POINTER(wintypes.DWORD),
)
_kernel32.QueryFullProcessImageNameW.restype = wintypes.BOOL
_kernel32.CloseHandle.argtypes = (wintypes.HANDLE,)
_kernel32.CloseHandle.restype = wintypes.BOOL


def _process_image_path(pid):
    process = _kernel32.OpenProcess(_PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not process:
        return None
    try:
        path = ctypes.create_unicode_buffer(32768)
        size = wintypes.DWORD(len(path))
        if _kernel32.QueryFullProcessImageNameW(process, 0, path, ctypes.byref(size)):
            return path.value
        return None
    finally:
        _kernel32.CloseHandle(process)


def _foreground_path():
    window = _user32.GetForegroundWindow()
    if not window:
        return None
    pid = wintypes.DWORD()
    if not _user32.GetWindowThreadProcessId(window, ctypes.byref(pid)) or pid.value in (0, os.getpid()):
        return None
    return _eligible_path(_process_image_path(pid.value))


class ActiveAppShortcut(QAbstractNativeEventFilter):
    def __init__(self, parent: QWidget, callback: Callable[[str], None]):
        super().__init__()
        self._parent = parent
        self._callback = callback
        self._app = QApplication.instance()
        self._hwnd = None
        self._app.aboutToQuit.connect(self.disable)
        parent.destroyed.connect(self.disable)

    def enable(self):
        if self._hwnd is not None:
            return
        hwnd = int(self._parent.winId())
        if not hwnd or not _user32.RegisterHotKey(hwnd, _HOTKEY_ID, _HOTKEY_MODIFIERS, _HOTKEY_KEY):
            raise RuntimeError('Не удалось включить Ctrl+Alt+F8. Возможно, сочетание уже занято.')
        self._hwnd = hwnd
        self._app.installNativeEventFilter(self)

    def disable(self):
        hwnd = self._hwnd
        if hwnd is None:
            return
        self._hwnd = None
        _user32.UnregisterHotKey(hwnd, _HOTKEY_ID)
        self._app.removeNativeEventFilter(self)

    def nativeEventFilter(self, event_type, message):
        if self._hwnd is None or event_type not in (b'windows_generic_MSG', b'windows_dispatcher_MSG'):
            return False, 0
        event = wintypes.MSG.from_address(int(message))
        if event.message != _WM_HOTKEY or event.hWnd != self._hwnd or event.wParam != _HOTKEY_ID:
            return False, 0
        path = _foreground_path()
        if path:
            self._callback(path)
        return True, 0
