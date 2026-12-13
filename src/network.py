"""Read-only checks for the Windows build and the active AmneziaWG session."""
import ctypes
from ctypes import wintypes as wt
from dataclasses import dataclass
from hashlib import sha256
import os
from pathlib import Path
import winreg

import psutil
from PySide6.QtNetwork import QNetworkInterface, QAbstractSocket


ROOT = Path(os.environ['ProgramFiles']) / 'AmneziaVPN'
HASHES = {
    'AmneziaVPN-service.exe': '5554c81ada3029497e15730cb7ad5e5cb40c8b64fd73cf4d357cba9e8bac756f',
    'AmneziaVPN.exe': '7114323399037c88b2e3200a87a3ba4e89e06e0ec33f918d0e0cbc7299fe134c',
    'mullvad-split-tunnel.sys': '4056b22d08115c1a83bc2cafa17de0bb17db3705eac382de77fd7935eeff7edb',
}
REG = r'Software\AmneziaVPN.ORG\AmneziaVPN'


@dataclass(frozen=True)
class Session:
    service: int
    tunnel: int
    vpn: int
    physical: int
    profile: str
    adapters: tuple


def check_files():
    for name, expected in HASHES.items():
        try:
            with (ROOT / name).open('rb') as stream:
                found = sha256(stream.read()).hexdigest()
        except OSError:
            found = None
        if found != expected:
            raise RuntimeError(f'Не подтверждена сборка AmneziaVPN 5.1.1.10 ({name}). Изменения заблокированы.')


def _defaults():
    table = ctypes.WinDLL('iphlpapi').GetIpForwardTable
    table.argtypes = [wt.LPVOID, ctypes.POINTER(wt.DWORD), wt.BOOL]
    table.restype = wt.DWORD
    length = wt.DWORD()
    if table(None, ctypes.byref(length), False) != 122 or not 4 <= length.value <= 16_777_216:
        raise RuntimeError('Не удалось определить маршруты Windows.')
    raw = ctypes.create_string_buffer(length.value)
    if table(raw, ctypes.byref(length), False) != 0:
        raise RuntimeError('Маршруты Windows изменились. Нажмите «Обновить».')
    rows = (wt.DWORD * (length.value // 4)).from_buffer(raw)
    if rows[0] > (len(rows) - 1) // 14:
        raise RuntimeError('Неполная таблица маршрутов Windows.')
    return {rows[offset + 4] for offset in range(1, 1 + rows[0] * 14, 14)
            if rows[offset] == 0 and rows[offset + 1] == 0 and rows[offset + 5] in (3, 4)}


def _running(name):
    try:
        service = psutil.win_service_get(name)
        if service.status() == 'running' and service.pid():
            return service.pid()
    except (OSError, psutil.Error):
        pass
    raise RuntimeError('Служба AmneziaVPN или туннель AmneziaWG не запущены.')


def _get(section, name):
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, REG + '\\' + section) as key:
            return winreg.QueryValueEx(key, name)[0]
    except OSError:
        return None


def session(*, sites=False, verify_files=True):
    if verify_files:
        check_files()
    if sites:
        if (_get('Conf', 'routeMode') != 2 or
                str(_get('Conf', 'sitesSplitTunnelingEnabled')).lower() not in ('true', '1')):
            raise RuntimeError('Включите в Amnezia режим «Напрямую» для сайтов.')
    elif (_get('Conf', 'appsRouteMode') != 2 or
            str(_get('Conf', 'appsSplitTunnelingEnabled')).lower() not in ('true', '1')):
        raise RuntimeError('В Amnezia должен быть включён режим «Напрямую» для приложений.')
    profile = _get('Servers', 'defaultServerId')
    if not isinstance(profile, str) or not profile:
        raise RuntimeError('Не удалось подтвердить профиль Amnezia.')
    service = _running('AmneziaVPN-service')
    tunnel = _running('AmneziaWGTunnel$AmneziaVPN')
    defaults = _defaults()
    vpn, physical, adapters = [], [], []
    for nic in QNetworkInterface.allInterfaces():
        if nic.index() not in defaults or not nic.flags() & QNetworkInterface.IsUp:
            continue
        ips = tuple(a.ip().toString() for a in nic.addressEntries()
                    if a.ip().protocol() == QAbstractSocket.IPv4Protocol)
        if not ips:
            continue
        if nic.humanReadableName() == 'AmneziaVPN':
            vpn.append(nic.index())
        elif nic.type() in (QNetworkInterface.InterfaceType.Ethernet, QNetworkInterface.InterfaceType.Wifi):
            physical.append(nic.index())
        adapters.append((nic.index(), nic.name(), ips))
    if len(vpn) != 1 or len(physical) != 1 or len(defaults) != 2:
        raise RuntimeError('Нужны активная AmneziaVPN и один основной адаптер Wi-Fi или Ethernet.')
    return Session(service, tunnel, vpn[0], physical[0], sha256(profile.encode()).hexdigest(), tuple(sorted(adapters)))
