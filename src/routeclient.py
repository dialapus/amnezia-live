"""Message-mode client for the local Amnezia Live route service."""

import ctypes as ct
from ctypes import wintypes as wt
from functools import lru_cache
from hashlib import sha256
from ipaddress import IPv4Address
from pathlib import Path
import struct
import sys
from threading import Lock
from uuid import UUID

import psutil


_SERVICE = 'AmneziaLiveRoutes'
_PIPE = r'\\.\pipe\AmneziaLiveRoutes.v1'
_ACCESS = 0x00100183
_OPEN_EXISTING = 3
_SECURITY_IDENTIFICATION = 0x00010000
_SECURITY_SQOS_PRESENT = 0x00100000
_FILE_FLAG_OVERLAPPED = 0x40000000
_PIPE_READMODE_MESSAGE = 2
_INVALID_HANDLE = ct.c_void_p(-1).value
_ERROR_PIPE_BUSY = 231
_ERROR_IO_PENDING = 997
_WAIT_TIMEOUT = 258
_TIMEOUT_MS = 5000
_CANCEL_TIMEOUT_MS = 1000
_MAX_REPLY = 64
_MAX_ADDRESSES = 128
# Windows owns these buffers until their events signal, even after closing a pipe.
_canceling = []
_canceling_lock = Lock()


class Uncertain(RuntimeError):
    """The route service did not confirm the transaction outcome."""


class RolledBack(RuntimeError):
    """The service explicitly rejected COMMIT and confirmed its route rollback."""


class _Overlapped(ct.Structure):
    _fields_ = [
        ('internal', ct.c_size_t), ('internal_high', ct.c_size_t),
        ('offset', wt.DWORD), ('offset_high', wt.DWORD), ('event', wt.HANDLE),
    ]


def _program_files() -> Path:
    # FOLDERID_ProgramFiles follows the current process architecture.
    folder_id = (ct.c_ubyte * 16).from_buffer_copy(UUID('905e63b6-c1bf-494e-b29c-65b732d3d21a').bytes_le)
    path = wt.LPWSTR()
    get = ct.WinDLL('shell32.dll').SHGetKnownFolderPath
    get.argtypes, get.restype = [ct.c_void_p, wt.DWORD, wt.HANDLE, ct.POINTER(wt.LPWSTR)], ct.c_long
    free = ct.WinDLL('ole32.dll').CoTaskMemFree
    free.argtypes, free.restype = [ct.c_void_p], None
    try:
        result = get(folder_id, 0, None, ct.byref(path))
        if result or not path:
            raise RuntimeError(f'Windows не определила каталог Program Files (0x{result & 0xffffffff:08x}).')
        return Path(path.value)
    finally:
        free(path)


def installed() -> bool:
    if sys.platform != 'win32' or not getattr(sys, 'frozen', False):
        return False
    return Path(sys.executable) == _program_files() / 'Amnezia Live' / 'AmneziaLive.exe'


@lru_cache(maxsize=1)
def _api():
    api = ct.WinDLL('kernel32.dll', use_last_error=True)
    operation = ct.POINTER(_Overlapped)
    for name, result, arguments in (
        ('CreateFileW', wt.HANDLE, [wt.LPCWSTR, wt.DWORD, wt.DWORD, wt.LPVOID, wt.DWORD, wt.DWORD, wt.HANDLE]),
        ('WaitNamedPipeW', wt.BOOL, [wt.LPCWSTR, wt.DWORD]),
        ('GetNamedPipeServerProcessId', wt.BOOL, [wt.HANDLE, wt.LPDWORD]),
        ('SetNamedPipeHandleState', wt.BOOL, [wt.HANDLE, wt.LPDWORD, wt.LPDWORD, wt.LPDWORD]),
        ('CreateEventW', wt.HANDLE, [wt.LPVOID, wt.BOOL, wt.BOOL, wt.LPCWSTR]),
        ('ReadFile', wt.BOOL, [wt.HANDLE, wt.LPVOID, wt.DWORD, wt.LPDWORD, operation]),
        ('WriteFile', wt.BOOL, [wt.HANDLE, wt.LPVOID, wt.DWORD, wt.LPDWORD, operation]),
        ('WaitForSingleObject', wt.DWORD, [wt.HANDLE, wt.DWORD]),
        ('GetOverlappedResult', wt.BOOL, [wt.HANDLE, operation, wt.LPDWORD, wt.BOOL]),
        ('CancelIoEx', wt.BOOL, [wt.HANDLE, operation]),
        ('CloseHandle', wt.BOOL, [wt.HANDLE]),
    ):
        function = getattr(api, name)
        function.restype, function.argtypes = result, arguments
    return api


class Pipe:
    def __init__(self):
        self._handle = None

    def __enter__(self):
        if self._handle is not None:
            raise RuntimeError('Канал службы маршрутов уже открыт.')
        api = _api()
        with _canceling_lock:
            for pending in _canceling[:]:
                if api.WaitForSingleObject(pending[0], 0) == 0:
                    api.CloseHandle(pending[0])
                    _canceling.remove(pending)
        flags = _SECURITY_SQOS_PRESENT | _SECURITY_IDENTIFICATION | _FILE_FLAG_OVERLAPPED
        arguments = (_PIPE, _ACCESS, 0, None, _OPEN_EXISTING, flags, None)
        handle = api.CreateFileW(*arguments)
        if handle == _INVALID_HANDLE and ct.get_last_error() == _ERROR_PIPE_BUSY:
            if api.WaitNamedPipeW(_PIPE, _TIMEOUT_MS):
                handle = api.CreateFileW(*arguments)
        if handle == _INVALID_HANDLE:
            raise RuntimeError(f'Не удалось открыть канал службы маршрутов (Windows {ct.get_last_error()}).')
        self._handle = handle
        try:
            pid = wt.DWORD()
            if not api.GetNamedPipeServerProcessId(handle, ct.byref(pid)) or not pid.value:
                raise RuntimeError('Не удалось подтвердить владельца канала службы маршрутов.')
            service = psutil.win_service_get(_SERVICE)
            if service.status() != 'running' or service.pid() != pid.value:
                raise RuntimeError('Канал не принадлежит работающей службе маршрутов.')
            mode = wt.DWORD(_PIPE_READMODE_MESSAGE)
            if not api.SetNamedPipeHandleState(handle, ct.byref(mode), None, None):
                raise RuntimeError(f'Не удалось включить режим сообщений (Windows {ct.get_last_error()}).')
        except (OSError, psutil.Error) as exc:
            self._close()
            raise RuntimeError('Не удалось проверить службу маршрутов.') from exc
        except BaseException:
            self._close()
            raise
        return self

    def __exit__(self, exc_type, exc_value, traceback):
        self._close()

    def _close(self):
        if self._handle is not None:
            _api().CloseHandle(self._handle)
            self._handle = None

    def _transfer(self, function, buffer, length):
        handle = self._handle
        if handle is None:
            raise OSError('Канал службы маршрутов закрыт.')
        api = _api()
        event = api.CreateEventW(None, True, False, None)
        if not event:
            raise ct.WinError(ct.get_last_error())
        operation = ct.byref(_Overlapped(event=event))
        count = wt.DWORD()
        try:
            if not function(handle, buffer, length, None, operation):
                error = ct.get_last_error()
                if error != _ERROR_IO_PENDING:
                    raise ct.WinError(error)
                try:
                    status = api.WaitForSingleObject(event, _TIMEOUT_MS)
                    if status == _WAIT_TIMEOUT:
                        raise TimeoutError('Истекло время ожидания службы маршрутов.')
                    if status:
                        raise ct.WinError(ct.get_last_error())
                except BaseException:
                    api.CancelIoEx(handle, operation)
                    if api.WaitForSingleObject(event, _CANCEL_TIMEOUT_MS) != 0:
                        with _canceling_lock:
                            _canceling.append((event, operation, buffer))
                        event = None
                    raise
            if not api.GetOverlappedResult(handle, operation, ct.byref(count), False):
                raise ct.WinError(ct.get_last_error())
            return count.value
        finally:
            if event is not None:
                api.CloseHandle(event)

    def _write(self, data: bytes):
        if self._transfer(_api().WriteFile, ct.create_string_buffer(data), len(data)) != len(data):
            raise OSError('Служба маршрутов приняла неполное сообщение.')

    def _read(self) -> str:
        buffer = ct.create_string_buffer(_MAX_REPLY)
        size = self._transfer(_api().ReadFile, buffer, len(buffer))
        if not size:
            raise OSError('Служба маршрутов вернула пустое сообщение.')
        return buffer.raw[:size].decode('ascii')

    def _exchange(self, request: bytes, expected: str, *, uncertain=False):
        try:
            self._write(request)
            reply = self._read()
        except (OSError, UnicodeDecodeError) as exc:
            self._close()
            error = Uncertain if uncertain else RuntimeError
            raise error('Нет подтверждения от службы маршрутов.') from exc
        if reply != 'READY':
            try:
                self._write(b'X')
            except OSError:
                # The terminal reply already established the outcome.
                self._close()
        if reply == expected:
            return
        if request == b'COMMIT' and reply == 'REJECTED':
            raise RolledBack('Служба отменила изменение маршрутов.')
        if reply == 'UNKNOWN' or request == b'COMMIT':
            raise Uncertain('Служба маршрутов не подтвердила результат операции.')
        raise RuntimeError('Служба маршрутов отклонила операцию.')

    def ping(self):
        self._exchange(b'PING', 'OK')

    def begin(self, current, add: set[str], remove: set[str], old_raw: bytes, updated_raw: bytes):
        if len(add) + len(remove) > _MAX_ADDRESSES:
            raise ValueError('За одну операцию можно изменить не более 128 адресов.')
        state = current.state
        header = struct.pack('<IIIIHH', state.tunnel, state.vpn, state.physical,
                             int(IPv4Address(current.gateway)), len(add), len(remove))
        added = sorted(map(IPv4Address, add))
        removed = sorted(map(IPv4Address, remove))
        addresses = b''.join(address.packed for address in added + removed)
        payload = b'ALR1' + header + sha256(old_raw).digest() + sha256(updated_raw).digest() + addresses
        self._exchange(payload, 'READY', uncertain=True)

    def commit(self):
        self._exchange(b'COMMIT', 'OK', uncertain=True)

    def abort(self):
        self._exchange(b'ABORT', 'OK')
