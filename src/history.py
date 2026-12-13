from collections import Counter
from contextlib import ExitStack, contextmanager
import ctypes
from ctypes import wintypes
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path, PureWindowsPath
import re
import stat
import struct
import time
from uuid import UUID, uuid4

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QDialog, QHBoxLayout, QLabel, QListWidget, QPlainTextEdit, QPushButton, QVBoxLayout,
)

from applist import decode_apps
from sitelist import decode_sites


_DECODERS = {'apps': decode_apps, 'sites': decode_sites}
_PROFILE = re.compile(r'[0-9a-f]{64}')
_LIMIT = 20
_MAX_RAW = 1024 * 1024
_RECORD = struct.Struct('<qI')
_MAX_FILE = 4096 + _LIMIT * (_RECORD.size + _MAX_RAW)
_MAGIC = b'AmneziaLive history v1\0'
_UNSAFE = 'Хранилище истории находится по небезопасному пути.'
_INVALID = 'Не удалось проверить содержимое файла истории.'

_SHARE_READ = 1
_SHARE_WRITE = 2
_OPEN_EXISTING = 3
_CREATE_NEW = 1
_BACKUP_SEMANTICS = 0x02000000
_OPEN_REPARSE_POINT = 0x00200000
_GENERIC_READ = 0x80000000
_GENERIC_WRITE = 0x40000000
_DELETE = 0x00010000
_FILE_LIST_DIRECTORY = 0x01
_DIRECTORY = stat.FILE_ATTRIBUTE_DIRECTORY
_REPARSE = stat.FILE_ATTRIBUTE_REPARSE_POINT
_INVALID_HANDLE = ctypes.c_void_p(-1).value


class _FileInfo(ctypes.Structure):
    _fields_ = [
        ('attributes', wintypes.DWORD), ('created', wintypes.FILETIME),
        ('accessed', wintypes.FILETIME), ('modified', wintypes.FILETIME),
        ('volume', wintypes.DWORD), ('size_high', wintypes.DWORD),
        ('size_low', wintypes.DWORD), ('links', wintypes.DWORD),
        ('index_high', wintypes.DWORD), ('index_low', wintypes.DWORD),
    ]


class _RenameInfo(ctypes.Structure):
    _fields_ = [
        ('replace_existing', wintypes.DWORD), ('root', wintypes.HANDLE),
        ('name_length', wintypes.DWORD), ('name', wintypes.WCHAR * 1),
    ]


class _Blob(ctypes.Structure):
    _fields_ = [('size', wintypes.DWORD), ('data', ctypes.c_void_p)]


_kernel32 = ctypes.WinDLL('kernel32', use_last_error=True, winmode=0x800)
_shell32 = ctypes.WinDLL('shell32', winmode=0x800)
_ole32 = ctypes.WinDLL('ole32', winmode=0x800)
_crypt32 = ctypes.WinDLL('crypt32', use_last_error=True, winmode=0x800)


def _signature(dll, name, result, *args):
    function = getattr(dll, name)
    function.argtypes = args
    function.restype = result
    return function


_create_file = _signature(
    _kernel32, 'CreateFileW', wintypes.HANDLE, wintypes.LPCWSTR, wintypes.DWORD,
    wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE,
)
_close = _signature(_kernel32, 'CloseHandle', wintypes.BOOL, wintypes.HANDLE)
_get_info = _signature(_kernel32, 'GetFileInformationByHandle', wintypes.BOOL,
                       wintypes.HANDLE, ctypes.POINTER(_FileInfo))
_set_info = _signature(_kernel32, 'SetFileInformationByHandle', wintypes.BOOL,
                       wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD)
_read_file = _signature(_kernel32, 'ReadFile', wintypes.BOOL, wintypes.HANDLE, ctypes.c_void_p,
                        wintypes.DWORD, wintypes.LPDWORD, ctypes.c_void_p)
_write_file = _signature(_kernel32, 'WriteFile', wintypes.BOOL, wintypes.HANDLE, ctypes.c_void_p,
                         wintypes.DWORD, wintypes.LPDWORD, ctypes.c_void_p)
_flush_file = _signature(_kernel32, 'FlushFileBuffers', wintypes.BOOL, wintypes.HANDLE)
_drive_type = _signature(_kernel32, 'GetDriveTypeW', wintypes.UINT, wintypes.LPCWSTR)
_local_free = _signature(_kernel32, 'LocalFree', wintypes.HLOCAL, wintypes.HLOCAL)
_get_folder = _signature(_shell32, 'SHGetKnownFolderPath', ctypes.c_long, ctypes.c_void_p,
                         wintypes.DWORD, wintypes.HANDLE, ctypes.POINTER(wintypes.LPWSTR))
_free_folder = _signature(_ole32, 'CoTaskMemFree', None, ctypes.c_void_p)
_crypto_args = (ctypes.POINTER(_Blob), ctypes.c_void_p, ctypes.POINTER(_Blob),
                ctypes.c_void_p, ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(_Blob))
_protect = _signature(_crypt32, 'CryptProtectData', wintypes.BOOL, *_crypto_args)
_unprotect = _signature(_crypt32, 'CryptUnprotectData', wintypes.BOOL, *_crypto_args)


def _check(result, message):
    if not result:
        raise RuntimeError(f'{message} Код Windows {ctypes.get_last_error()}.')


@contextmanager
def _open(path, access, share, disposition, flags=0):
    handle = _create_file(
        str(path), access, share, None, disposition, flags | _OPEN_REPARSE_POINT, None,
    )
    if handle == _INVALID_HANDLE:
        error = ctypes.get_last_error()
        if error in (2, 3) and disposition == _OPEN_EXISTING:
            raise FileNotFoundError('Хранилище истории ещё не создано.')
        raise RuntimeError(f'Не удалось открыть хранилище истории. Код Windows {error}.')
    try:
        yield handle
    finally:
        _close(handle)


def _info(handle):
    result = _FileInfo()
    _check(_get_info(handle, ctypes.byref(result)), 'Не удалось проверить хранилище истории.')
    return result


@contextmanager
def pinned_directory(path):
    """Keep each checked component open without delete sharing."""
    path = Path(path)
    if (not path.is_absolute() or not re.fullmatch(r'[A-Za-z]:\\', path.anchor)
            or any(part in ('.', '..') or ':' in part or part.endswith((' ', '.'))
                   or PureWindowsPath(part).is_reserved() for part in path.parts[1:])
            or _drive_type(path.anchor) != 3):  # DRIVE_FIXED
        raise RuntimeError(_UNSAFE)
    with ExitStack() as stack:
        for component in (*reversed(path.parents), path):
            # Attribute-only handles do not enforce the Win32 sharing mode.
            # The final directory needs write sharing for a child rename.
            share = _SHARE_READ | _SHARE_WRITE if component == path else _SHARE_READ
            handle = stack.enter_context(_open(component, _FILE_LIST_DIRECTORY, share,
                                              _OPEN_EXISTING, _BACKUP_SEMANTICS))
            if _info(handle).attributes & (_DIRECTORY | _REPARSE) != _DIRECTORY:
                raise RuntimeError(_UNSAFE)
        yield


def _local_appdata():
    folder_id = UUID('f1b32785-6fba-4fcf-9d55-7b8e7f157091').bytes_le
    result = wintypes.LPWSTR()
    # KF_FLAG_DEFAULT_PATH excludes the account's configurable folder redirection.
    if _get_folder(folder_id, 0x400, None, ctypes.byref(result)) != 0 or not result:
        raise RuntimeError('Не удалось определить локальный каталог пользователя Windows.')
    try:
        return Path(result.value)
    finally:
        _free_folder(result)


def directory(*, create=False):
    """Use Windows' per-user Local AppData, independently of the process environment."""
    parent = _local_appdata()
    path = parent / 'AmneziaLive'
    if create:
        try:
            with pinned_directory(parent):
                path.mkdir(exist_ok=True)
                with pinned_directory(path):
                    pass
        except OSError:
            raise RuntimeError('Не удалось создать каталог истории.') from None
    return path


def _crypt(data, context, function):
    source = ctypes.create_string_buffer(data)
    entropy = ctypes.create_string_buffer(context)
    source_blob = _Blob(len(data), ctypes.addressof(source))
    entropy_blob = _Blob(len(context), ctypes.addressof(entropy))
    output = _Blob()
    # CRYPTPROTECT_UI_FORBIDDEN. Omitting LOCAL_MACHINE binds protection to CurrentUser.
    _check(function(ctypes.byref(source_blob), None, ctypes.byref(entropy_blob), None, None, 1,
                    ctypes.byref(output)), 'Не удалось обработать защищённый файл истории.')
    try:
        if not 0 < output.size <= _MAX_FILE:
            raise RuntimeError(_INVALID)
        return ctypes.string_at(output.data, output.size)
    finally:
        _local_free(output.data)


def _history_file(root, kind, profile):
    if kind not in _DECODERS or not isinstance(profile, str) or not _PROFILE.fullmatch(profile):
        raise ValueError('Не удалось определить профиль VPN для истории.')
    return Path(root) / f'history-{kind}-{profile}.bin', _MAGIC + kind.encode() + profile.encode()


def _read(path):
    with _open(path, _GENERIC_READ, _SHARE_READ, _OPEN_EXISTING, _BACKUP_SEMANTICS) as handle:
        info = _info(handle)
        if info.attributes & (_DIRECTORY | _REPARSE) or info.links != 1:
            raise RuntimeError(_UNSAFE)
        if info.size_high or not 0 < info.size_low <= _MAX_FILE:
            raise RuntimeError(_INVALID)
        buffer = ctypes.create_string_buffer(info.size_low)
        count = wintypes.DWORD()
        _check(_read_file(handle, buffer, info.size_low, ctypes.byref(count), None),
               'Не удалось прочитать файл истории.')
        if count.value != info.size_low:
            raise RuntimeError(_INVALID)
        return buffer.raw


def _atomic_write(path, data):
    temporary = path.with_name(f'history-{uuid4().hex}.tmp')
    with _open(temporary, _GENERIC_WRITE | _DELETE, 0, _CREATE_NEW) as handle:
        try:
            count = wintypes.DWORD()
            _check(_write_file(handle, data, len(data), ctypes.byref(count), None),
                   'Не удалось записать историю.')
            if count.value != len(data):
                raise RuntimeError('Не удалось полностью записать историю.')
            _check(_flush_file(handle), 'Не удалось сохранить историю.')

            # FileRenameInfo replaces the destination atomically using the open source handle.
            name = str(path).encode('utf-16-le')
            size = max(ctypes.sizeof(_RenameInfo), _RenameInfo.name.offset + len(name) + 2)
            buffer = ctypes.create_string_buffer(size)
            rename = _RenameInfo.from_buffer(buffer)
            rename.replace_existing = True
            rename.name_length = len(name)
            ctypes.memmove(ctypes.addressof(buffer) + _RenameInfo.name.offset, name, len(name))
            _check(_set_info(handle, 3, buffer, size), 'Не удалось обновить файл истории.')
        except BaseException:
            # FileDispositionInfo removes this exact file when its handle is closed.
            dispose = ctypes.c_ubyte(1)
            _set_info(handle, 4, ctypes.byref(dispose), ctypes.sizeof(dispose))
            raise


@dataclass(frozen=True)
class _Entry:
    milliseconds: int
    raw: bytes
    value: dict | list


def _decode(kind, raw):
    if not isinstance(raw, bytes) or not 0 < len(raw) <= _MAX_RAW:
        raise RuntimeError(_INVALID)
    try:
        return _DECODERS[kind](raw)
    except ValueError:
        raise RuntimeError(_INVALID) from None


def _timestamp(milliseconds):
    return datetime.fromtimestamp(milliseconds / 1000).astimezone()


def _load(path, context, kind):
    try:
        protected = _read(path)
    except FileNotFoundError:
        return []
    data = _crypt(protected, context, _unprotect)
    if not data.startswith(context) or len(data) <= len(context):
        raise RuntimeError(_INVALID)
    offset = len(context)
    count = data[offset]
    offset += 1
    if not 1 <= count <= _LIMIT:
        raise RuntimeError(_INVALID)

    entries = []
    for _ in range(count):
        if len(data) - offset < _RECORD.size:
            raise RuntimeError(_INVALID)
        milliseconds, size = _RECORD.unpack_from(data, offset)
        offset += _RECORD.size
        if not 0 < size <= min(_MAX_RAW, len(data) - offset):
            raise RuntimeError(_INVALID)
        raw = data[offset:offset + size]
        offset += size
        try:
            _timestamp(milliseconds)
        except (ValueError, OverflowError, OSError):
            raise RuntimeError(_INVALID) from None
        entries.append(_Entry(milliseconds, raw, _decode(kind, raw)))
    if offset != len(data):
        raise RuntimeError(_INVALID)
    return entries


def remember(directory, kind, raw, profile):
    """Append a pre-change snapshot while the caller holds the backend edit lock."""
    path, context = _history_file(directory, kind, profile)
    value = _decode(kind, raw)
    with pinned_directory(directory):
        entries = _load(path, context, kind)
        if entries and entries[-1].raw == raw:
            return
        entries = (entries + [_Entry(time.time_ns() // 1_000_000, raw, value)])[-_LIMIT:]
        content = bytearray(context)
        content.append(len(entries))
        for entry in entries:
            content.extend(_RECORD.pack(entry.milliseconds, len(entry.raw)))
            content.extend(entry.raw)
        _atomic_write(path, _crypt(bytes(content), context, _protect))


def _addresses(value):
    if isinstance(value, str):
        return f'строковое значение «{value}»' if value else 'пустое строковое значение'
    return ', '.join(value) if value else 'без отдельных IPv4-адресов'


def _preview(kind, current, desired):
    if kind == 'sites':
        added = [f'{key}  ·  {_addresses(desired[key])}' for key in sorted(desired.keys() - current.keys())]
        removed = [f'{key}  ·  {_addresses(current[key])}' for key in sorted(current.keys() - desired.keys())]
        changed = [f'{key}\n  Сейчас  {_addresses(current[key])}\n  Из снимка  {_addresses(desired[key])}'
                   for key in sorted(current.keys() & desired.keys()) if current[key] != desired[key]]
        order = []
    else:
        before, after = Counter(current), Counter(desired)
        added = list((after - before).elements())
        removed = list((before - after).elements())
        common = before.keys() & after.keys()
        order = [] if [p for p in current if p in common] == [p for p in desired if p in common] else desired
        changed = []

    groups = [('Пойдут напрямую', added), ('Будут удалены из исключений', removed),
              ('Изменятся IPv4 / DNS', changed), ('Порядок приложений из снимка', order)]
    return '\n\n'.join(f'{label}  ·  {len(rows)}\n' + '\n'.join(rows)
                       for label, rows in groups if rows) or 'Этот снимок совпадает с текущим списком.'


def _label(text):
    label = QLabel(text)
    label.setTextFormat(Qt.TextFormat.PlainText)
    label.setWordWrap(True)
    return label


class _HistoryDialog(QDialog):
    def __init__(self, parent, kind, current, entries):
        super().__init__(parent)
        self._entries = list(reversed(entries))
        self._current = current
        self._kind = kind
        self.desired = None
        title = 'История исключений сайтов и IP' if kind == 'sites' else 'История исключений приложений'
        self.setWindowTitle(title)
        self.resize(740, 480)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(22, 20, 22, 18)
        layout.setSpacing(12)
        heading = _label(title)
        heading.setObjectName('title')
        layout.addWidget(heading)

        content = QHBoxLayout()
        snapshots = QVBoxLayout()
        snapshots.addWidget(_label('Сохранённые снимки'))
        self._list = QListWidget()
        self._list.setAccessibleName('Снимки текущего профиля VPN')
        self._list.setMinimumWidth(220)
        for entry in self._entries:
            stamp = _timestamp(entry.milliseconds).strftime('%d.%m.%Y  %H:%M:%S')
            self._list.addItem(f'{stamp}\nЗаписей  {len(entry.value)}')
        snapshots.addWidget(self._list)
        content.addLayout(snapshots, 1)
        changes = QVBoxLayout()
        changes.addWidget(_label('Изменения после восстановления'))
        self._preview = QPlainTextEdit()
        self._preview.setAccessibleName('Изменения при восстановлении')
        self._preview.setReadOnly(True)
        changes.addWidget(self._preview)
        content.addLayout(changes, 2)
        layout.addLayout(content, 1)

        warning = _label('Исключения направляют трафик в обход VPN. Проверьте список и адреса перед восстановлением.')
        warning.setObjectName('notes')
        layout.addWidget(warning)

        buttons = QHBoxLayout()
        buttons.addStretch(1)
        cancel = QPushButton('Закрыть')
        cancel.setAutoDefault(False)
        cancel.clicked.connect(self.reject)
        buttons.addWidget(cancel)
        self._restore = QPushButton('Восстановить')
        self._restore.setAutoDefault(False)
        self._restore.setObjectName('primary')
        self._restore.clicked.connect(self._choose)
        buttons.addWidget(self._restore)
        layout.addLayout(buttons)

        self._list.currentRowChanged.connect(self._show_row)
        if self._entries:
            self._list.setCurrentRow(0)
            self._list.setFocus()
        else:
            self._show_row(-1)

    def _show_row(self, row):
        if not 0 <= row < len(self._entries):
            self._preview.setPlainText('Для этого профиля VPN пока нет сохранённых снимков.')
            self._restore.setEnabled(False)
            return
        value = self._entries[row].value
        self._preview.setPlainText(_preview(self._kind, self._current, value))
        self._restore.setEnabled(value != self._current)

    def _choose(self):
        row = self._list.currentRow()
        if 0 <= row < len(self._entries) and self._entries[row].value != self._current:
            self.desired = self._entries[row].value
            self.accept()


def contains_sites(mapping, profile):
    """Allow legacy representations only if this exact map is in protected history."""
    root = directory()
    path, context = _history_file(root, 'sites', profile)
    try:
        with pinned_directory(root):
            return any(item.value == mapping for item in _load(path, context, 'sites'))
    except FileNotFoundError:
        return False


def select(parent, kind, current, profile):
    """Preview history for this active profile and return an explicitly selected candidate."""
    root = directory()
    path, context = _history_file(root, kind, profile)
    try:
        with pinned_directory(root):
            entries = _load(path, context, kind)
    except FileNotFoundError:
        entries = []
    dialog = _HistoryDialog(parent, kind, current, entries)
    if dialog.exec() == QDialog.DialogCode.Accepted:
        return dialog.desired
    return None
