"""One-shot route workers and a separately approved, sites-only editor."""
import ctypes as ct
from ctypes import wintypes as wt
import hashlib
import json
import mmap
from pathlib import Path
import re
import subprocess
import sys
import time
from threading import Event, Thread
import uuid

from PySide6.QtCore import QCoreApplication, QEventLoop
from sites import commit, maintain, Incomplete

CAPACITY = 1 << 20


class ShellInfo(ct.Structure):
    _fields_ = [
        ('size', wt.DWORD), ('mask', wt.ULONG), ('hwnd', wt.HWND), ('verb', wt.LPCWSTR),
        ('file', wt.LPCWSTR), ('args', wt.LPCWSTR), ('directory', wt.LPCWSTR),
        ('show', ct.c_int), ('instance', wt.HINSTANCE), ('idlist', wt.LPVOID),
        ('class_name', wt.LPCWSTR), ('class_key', wt.HKEY), ('hotkey', wt.DWORD),
        ('icon', wt.HANDLE), ('process', wt.HANDLE),
    ]


def elevate(program, args, directory, *, visible=False):
    info = ShellInfo(size=ct.sizeof(ShellInfo), mask=0x40 | 0x100, verb='runas',
                     file=str(program), args=subprocess.list2cmdline(args), directory=str(directory),
                     show=1 if visible else 0)
    invoke = ct.WinDLL('shell32', use_last_error=True).ShellExecuteExW
    invoke.argtypes, invoke.restype = [ct.POINTER(ShellInfo)], wt.BOOL
    if not invoke(ct.byref(info)) or not info.process:
        raise RuntimeError('Windows не подтвердила запуск с правами администратора.')
    return info.process


def user_fingerprint():
    """Compare TokenUser across UAC without putting the account name on the command line."""
    api = ct.WinDLL('advapi32.dll', use_last_error=True, winmode=0x800)
    get = api.GetTokenInformation
    get.argtypes = [wt.HANDLE, ct.c_int, wt.LPVOID, wt.DWORD, wt.LPDWORD]
    get.restype = wt.BOOL
    length = api.GetLengthSid
    length.argtypes, length.restype = [wt.LPVOID], wt.DWORD
    # Win32 GetCurrentProcessToken() pseudo-handle; TOKEN_USER starts with a PSID.
    buf, size = ct.create_string_buffer(256), wt.DWORD()
    if not get(wt.HANDLE(-4), 1, buf, len(buf), ct.byref(size)):
        raise ct.WinError(ct.get_last_error())
    sid = ct.c_void_p.from_buffer(buf).value
    return hashlib.sha256(ct.string_at(sid, length(sid))).hexdigest()


def open_session():
    """Launch only the sites editor. No draft or other arguments cross this boundary."""
    exe = Path(sys.executable)
    args = [] if getattr(sys, 'frozen', False) else [str(Path(__file__).with_name('main.py').resolve())]
    handle = elevate(exe, [*args, '--sites-elevated', user_fingerprint()], exe.parent, visible=True)
    close = ct.WinDLL('kernel32', use_last_error=True).CloseHandle
    close.argtypes, close.restype = [wt.HANDLE], wt.BOOL
    close(handle)


def release_permits(permits):
    # Retry transient failures independently. Closing one handle must not
    # prevent the other dynamic sessions from being released.
    for attempt in range(3):
        for ip, permit in list(permits.items()):
            try:
                permit.close()
            except OSError:
                continue
            del permits[ip]
        if not permits:
            return
        if attempt < 2:
            time.sleep(0.2)
    raise Incomplete('Windows не подтвердила закрытие временного разрешения.')


class SiteSession:
    """Accept edits only from the local elevated UI. No privileged command listener."""

    def __init__(self):
        self.closed = False
        self._monitors = []

    def check(self):
        if self.closed or not ct.windll.shell32.IsUserAnAdmin():
            raise RuntimeError('Откройте новый сеанс изменения сайтов с подтверждением Windows.')

    def apply(self, expected, draft):
        self.check()
        permits = {}
        ready = Event()
        result = None

        def monitor():
            ready.wait()
            try:
                if result is not None:
                    current, active = result
                    if active:
                        maintain(current, active, permits)
            finally:
                release_permits(permits)

        # Reserve the monitoring thread before making any change. Only the
        # successfully committed addresses can reach the renewal loop.
        self._monitors = [t for t in self._monitors if t.is_alive()]
        watcher = Thread(target=monitor, name='AmneziaLive-sites', daemon=False)
        watcher.start()
        self._monitors.append(watcher)
        try:
            result = commit(expected, draft, permits)
        finally:
            ready.set()

    def finish(self):
        self.closed = True
        for watcher in self._monitors:
            watcher.join()
        self._monitors.clear()


def run_worker(expected, draft):
    token = uuid.uuid4().hex
    payload = json.dumps([expected, draft], ensure_ascii=False).encode()
    if len(payload) >= CAPACITY - 1:
        raise ValueError('Список слишком велик для передачи.')
    frozen = getattr(sys, 'frozen', False)
    exe = Path(sys.executable)
    args = [] if frozen else [str(Path(__file__).with_name('main.py').resolve())]
    args += ['--route-worker', token, hashlib.sha256(payload).hexdigest()]
    kernel = ct.WinDLL('kernel32', use_last_error=True)
    wait = kernel.WaitForSingleObject
    wait.argtypes, wait.restype = [wt.HANDLE, wt.DWORD], wt.DWORD
    close = kernel.CloseHandle
    close.argtypes, close.restype = [wt.HANDLE], wt.BOOL
    with mmap.mmap(-1, CAPACITY, tagname='Local\\AmneziaLive-' + token) as channel:
        channel[1:1 + len(payload)] = payload
        handle = elevate(exe, args, exe.parent)
        try:
            while not channel[0]:
                if wait(handle, 80) != 258:
                    break
                QCoreApplication.processEvents(QEventLoop.ExcludeUserInputEvents)
            if channel[0] == 1:
                return
            if channel[0] == 2:
                raise RuntimeError('Операция отклонена. Обновите список и проверьте подключение.')
            raise Incomplete('Результат не подтверждён. Проверьте настройки и маршруты Windows.')
        finally:
            close(handle)


def worker(token, digest):
    if not re.fullmatch('[a-f0-9]{32}', token) or not ct.windll.shell32.IsUserAnAdmin():
        return 1
    permits = {}
    with mmap.mmap(-1, CAPACITY, tagname='Local\\AmneziaLive-' + token) as channel:
        data = channel[1:].split(b'\0', 1)[0]
        if not data or hashlib.sha256(data).hexdigest() != digest:
            return 1
        try:
            expected, draft = json.loads(data)
            current, active = commit(expected, draft, permits)
        except Incomplete:
            channel[0] = 3
            return 3
        except Exception:
            channel[0] = 2
            return 2
        channel[0] = 1
    try:
        maintain(current, active, permits)
    finally:
        for permit in permits.values():
            permit.close()
    return 0
