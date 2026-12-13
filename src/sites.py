"""Plan and verify narrowly scoped, direct IPv4 routes for AmneziaWG."""
from dataclasses import dataclass
from ipaddress import IPv4Address, IPv4Network
import os
from pathlib import Path
import re
import socket
import subprocess
import history
import time
from urllib.parse import urlsplit

import iproutes as routes
from backend import locked, revision
from network import session
from permit import Permit
from sitelist import read_sites, replace_sites, encode_sites, WrittenUnconfirmed

LEASE = 90
INFINITE = 0xffffffff


def public(ip):
    addr = IPv4Address(ip)
    if not addr.is_global or addr.is_multicast or addr.is_reserved or str(addr) != ip:
        raise ValueError('Нужен публичный одноадресный IPv4.')
    return ip


def normalize(text):
    text = text.strip()
    if not text or re.search(r'[\s\\@\x00-\x1f]', text):
        raise ValueError('Введите домен, ссылку HTTP(S) или публичный IPv4.')
    if '://' not in text and '/' in text and re.fullmatch(r'[0-9.]+/.*', text):
        raise ValueError('Для IP укажите один адрес без маски сети.')
    url = urlsplit(text if '://' in text else '//' + text)
    if url.scheme not in ('', 'http', 'https') or not url.hostname or ':' in url.hostname:
        raise ValueError('Поддерживаются домены и IPv4. IPv6 не меняется.')
    if url.port == 0:
        raise ValueError('Некорректный порт.')
    name = url.hostname.removesuffix('.').encode('idna').decode('ascii').lower()
    if re.fullmatch(r'[0-9.]+', name):
        return public(name), True
    if (len(name) > 253 or '.' not in name or name.rsplit('.', 1)[1].isdigit() or
            any(not re.fullmatch('[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?', p) for p in name.split('.'))):
        raise ValueError('Проверьте домен. Маски и одиночные имена не поддерживаются.')
    return name, False


def resolve(text):
    name, literal = normalize(text)
    if literal:
        return name, []
    try:
        records = socket.getaddrinfo(name + '.', None, socket.AF_INET, socket.SOCK_STREAM)
    except OSError as exc:
        raise ValueError('Не удалось получить IPv4 для этого домена.') from exc
    ips = {public(rec[4][0]) for rec in records}
    if not ips or len(ips) > 64:
        raise ValueError('Для одного домена нужен список из 1–64 публичных IPv4.')
    return name, sorted(ips, key=IPv4Address)


def targets(mapping):
    ips, ranges = set(), set()
    for name, value in mapping.items():
        if '/' in name:
            ranges.add(IPv4Network(name))
        elif re.fullmatch('[0-9.]+', name):
            ips.add(str(IPv4Address(name)))
        else:
            for item in ([value] if isinstance(value, str) else value):
                if item:
                    ips.add(str(IPv4Address(item)))
    return ips, ranges


def changes(old, new, *, historical=False):
    if old == new:
        raise ValueError('Список уже совпадает с настройками.')
    for name in set(old) | set(new):
        if name in old and name in new and new[name] == old[name]:
            continue
        if '/' in name:
            raise ValueError('Сохранённые подсети защищены.')
        if name in new:
            canonical, literal = normalize(name)
            values = new[name]
            if historical and isinstance(values, str):
                values = [values] if values else []
            if (canonical != name or not isinstance(values, list) or
                    (literal and values) or len(values) > 64 or
                    (not literal and not values and not historical) or
                    len(set(values)) != len(values)):
                raise ValueError('Некорректная запись сайта или IP.')
            for ip in values:
                public(ip)
    before, ranges = targets(old)
    after, _ = targets(new)
    if len(before ^ after) > 128:
        raise ValueError('За один раз можно изменить до 128 маршрутов.')
    for ip in before ^ after:
        public(ip)
        if any(IPv4Address(ip) in net for net in ranges):
            raise ValueError('Адрес пересекается с сохранённой подсетью. Её маршрут защищён.')
    return after - before, before - after


def protected():
    # No user data is interpolated into this read-only command.
    ps = Path(os.environ['SystemRoot']) / 'System32/WindowsPowerShell/v1.0/powershell.exe'
    script = r"""
$ErrorActionPreference='Stop'
$env:PSModulePath="$env:SystemRoot\System32\WindowsPowerShell\v1.0\Modules"
Get-DnsClientServerAddress -AddressFamily IPv4 | ForEach-Object { $_.ServerAddresses }
Get-NetRoute -PolicyStore PersistentStore | ForEach-Object { $_.DestinationPrefix }
"""
    result = subprocess.run([str(ps), '-NoProfile', '-NonInteractive', '-Command', script],
                            capture_output=True, creationflags=subprocess.CREATE_NO_WINDOW, timeout=25)
    if result.returncode:
        raise RuntimeError('Не удалось проверить постоянные маршруты и DNS Windows.')
    return {line.strip().split('/')[0] for line in result.stdout.decode('ascii').splitlines()
            if ':' not in line and ('/' not in line or line.endswith('/32'))}


@dataclass(frozen=True)
class Link:
    state: object
    gateway: str


def link(*, monitor=False):
    state = session(sites=True, verify_files=False) if monitor else session(sites=True)
    gws = [r.gateway for r in routes.rows() if r.index == state.physical and r.prefix == '0.0.0.0/0']
    if len(gws) != 1 or gws[0] == '0.0.0.0':
        raise RuntimeError('Не удалось подтвердить шлюз основного адаптера.')
    return Link(state, gws[0])


def exact(ip, table):
    return [r for r in table if r.prefix == ip + '/32']


def matches(r, current):
    return (r.index, r.gateway, r.metric, r.protocol) == (current.state.physical, current.gateway, 24178, 3)


def verify(current, added, removed):
    table = routes.rows()
    for ip in added:
        found = exact(ip, table)
        if len(found) != 1 or not matches(found[0], current) or routes.best(ip) != current.state.physical:
            raise RuntimeError('Windows не подтвердила прямой маршрут.')
    for ip in removed:
        if exact(ip, table) or routes.best(ip) != current.state.vpn:
            raise RuntimeError('Windows не подтвердила возврат адреса в VPN.')


def prepare(expected, new, *, remember=None):
    old, raw = read_sites()
    current = link()
    if revision(raw, current) != expected:
        raise RuntimeError('Список или подключение изменились. Обновите данные.')
    legacy = any(old.get(key) != value and (isinstance(value, str) or
                 (value == [] and not re.fullmatch('[0-9.]+', key)))
                 for key, value in new.items())
    add, remove = changes(old, new, historical=legacy and history.contains_sites(new, current.state.profile))
    if (add or remove) and (add | remove) & protected():
        raise RuntimeError('Выбран адрес DNS или постоянного маршрута Windows.')
    table = routes.rows()
    absent = {ip for ip in remove if not exact(ip, table)}
    if remember is not None:
        remember.update(absent)
    verify(current, remove - absent, add | absent)
    return current, raw, add, remove


def assert_current(current, raw):
    if link() != current or read_sites()[1] != raw:
        raise RuntimeError('Сеанс или список изменился во время операции.')


class Incomplete(RuntimeError):
    pass


def apply_installed(current, raw, draft, add, remove):
    """Only the unprivileged GUI writes HKCU. The service owns the route lease."""
    from routeclient import Pipe, Uncertain, RolledBack
    updated = encode_sites(draft)
    with locked() as directory:
        assert_current(current, raw)
        history.remember(directory, 'sites', raw, current.state.profile)
        with Pipe() as pipe:
            pipe.begin(current, add, remove, raw, updated)
            wrote = False
            try:
                time.sleep(0.55)
                verify(current, add, remove)
                assert_current(current, raw)
                replace_sites(raw, updated)
                wrote = True
                assert_current(current, updated)
                verify(current, add, remove)
            except Exception as cause:
                try:
                    if wrote or isinstance(cause, WrittenUnconfirmed):
                        replace_sites(updated, raw)
                    pipe.abort()
                except Exception as failure:
                    raise Incomplete('Откат не подтверждён. Проверьте список и маршруты.') from failure
                raise RuntimeError('Изменение отменено, служба отменила временные маршруты.') from cause
            try:
                pipe.commit()
            except RolledBack as exc:
                try:
                    assert_current(current, updated)
                    replace_sites(updated, raw)
                except Exception as conflict:
                    raise Incomplete('Маршруты возвращены, но список изменился. Проверьте настройки.') from conflict
                raise RuntimeError('Служба отменила изменение. Прежний список восстановлен.') from exc
            except Uncertain as exc:
                # The server may have committed before the connection was lost.
                # Do not replay or overwrite an unconfirmed transaction.
                raise Incomplete('Нет подтверждения службы. Обновите список и проверьте маршруты.') from exc


def commit(expected, new, permits=None):
    with locked() as directory:
        missing = set()
        current, raw, add, remove = prepare(expected, new, remember=missing)
        updated = encode_sites(new)
        history.remember(directory, 'sites', raw, current.state.profile)
        idx, gw = current.state.physical, current.gateway
        created, deleted = set(), {}
        written = False
        assert_current(current, raw)
        try:
            for ip in sorted(remove):
                found = exact(ip, routes.rows())
                if ip in missing and found:
                    raise RuntimeError('После проверки появился другой маршрут.')
                if not found and routes.best(ip) == current.state.vpn:
                    missing.add(ip)
                    continue
                row, = found
                if not matches(row, current) or row.immortal:
                    raise RuntimeError('Изменился маршрут Windows.')
                routes.delete(ip, idx, gw)
                deleted[ip] = row.lifetime
            for ip in sorted(add):
                if permits is None:
                    raise RuntimeError('Нет сеанса для временного правила Amnezia.')
                permits[ip] = Permit(ip, idx)
                routes.create(ip, idx, gw, LEASE)
                created.add(ip)
            time.sleep(0.55)
            verify(current, add, remove)
            assert_current(current, raw)
            for ip in created:
                row, = exact(ip, routes.rows())
                if row.immortal or not 0 < row.lifetime <= LEASE:
                    raise RuntimeError('Windows не подтвердила срок действия маршрута.')
            replace_sites(raw, updated)
            written = True
            assert_current(current, updated)
            verify(current, add, remove)
        except Exception as cause:
            errors = []
            for permit in (permits or {}).values():
                try:
                    permit.close()
                except OSError as exc:
                    errors.append(exc)
            for ip in created:
                try:
                    if link() == current:
                        routes.delete(ip, idx, gw)
                    else:
                        cleanup(ip, current)
                except Exception as exc:
                    errors.append(exc)
            try:
                now = read_sites()[1]
                wrote = written or isinstance(cause, WrittenUnconfirmed)
                if link() != current or (now != raw and not (wrote and now == updated)):
                    raise RuntimeError('Другая версия данных.')
                if now == updated:
                    replace_sites(updated, raw)
                for ip, duration in deleted.items():
                    routes.create(ip, idx, gw, INFINITE if duration == INFINITE else LEASE)
                verify(current, remove - missing, add | missing)
                assert_current(current, raw)
            except Exception as exc:
                errors.append(exc)
            if errors:
                raise Incomplete('Откат не подтверждён. Проверьте список и маршруты.') from cause
            raise RuntimeError('Изменение отменено, исходное состояние проверено.') from cause
        return current, created


def cleanup(ip, current):
    found = exact(ip, routes.rows())
    if len(found) == 1 and matches(found[0], current) and not found[0].immortal and found[0].lifetime <= LEASE:
        routes.delete(ip, current.state.physical, current.gateway)


def maintain(current, ips, permits=None):
    """Bound the lifetime of each temporary /32 to its originating tunnel."""
    active = set(ips)
    next_refresh = time.monotonic() + 25
    while active:
        time.sleep(2)
        try:
            with locked():
                refresh = time.monotonic() >= next_refresh
                try:
                    same = link(monitor=not refresh) == current
                    wanted = targets(read_sites()[0])[0] if same else set()
                except Exception:
                    wanted = set()
                table = routes.rows()
                for ip in list(active):
                    found = exact(ip, table)
                    if len(found) != 1 or not matches(found[0], current) or found[0].immortal or found[0].lifetime > LEASE:
                        active.remove(ip)
                    elif ip not in wanted:
                        cleanup(ip, current)
                        active.remove(ip)
                    elif refresh:
                        routes.renew(ip, current.state.physical, current.gateway, LEASE)
                    if ip not in active and permits and ip in permits:
                        permits[ip].close()
                        del permits[ip]
                if refresh:
                    next_refresh = time.monotonic() + 25
        except (OSError, RuntimeError):
            # A concurrent edit owns the lock or the interface is going away.
            # Without successful refresh Windows has a finite route lifetime.
            continue


def route_status(mapping, current):
    """Report Windows' chosen IPv4 interface without probing external sites."""
    cache = {}
    result = {}
    for key, value in mapping.items():
        if '/' in key:
            result[key] = ('unknown', 'Подсеть', 'У разных адресов внутри подсети могут быть разные маршруты.')
            continue
        addresses = ([key] if re.fullmatch('[0-9.]+', key) else
                     [value] if isinstance(value, str) else value)
        details = []
        statuses = set()
        for ip in dict.fromkeys(addresses):
            if not ip:
                continue
            if ip not in cache:
                try:
                    index = routes.best(ip)
                    if index == current.state.physical:
                        cache[ip] = 'Напрямую'
                    elif index == current.state.vpn:
                        cache[ip] = 'Через VPN'
                    else:
                        cache[ip] = 'Другой интерфейс'
                except (OSError, RuntimeError, ValueError):
                    cache[ip] = 'Ошибка проверки'
            statuses.add(cache[ip])
            details.append(f'{ip} — {cache[ip]}')
        if not details:
            result[key] = ('unknown', 'Нет IPv4', 'Обновите DNS для этого домена.')
            continue
        detail = '\n'.join(details) + '\nМаршрут Windows для IPv4. Доступность сайта и правила отдельных программ не проверялись.'
        label = next(iter(statuses)) if len(statuses) == 1 else 'Разные маршруты'
        result[key] = ('ok' if label == 'Напрямую' else 'error', label, detail)
    return result


class SiteBackend:
    resolve = staticmethod(resolve)

    def __init__(self, editor=None, *, service=False):
        self.editor = editor
        self.service = service

    def route_status(self, mapping):
        current = link(monitor=True)
        if read_sites()[0] != mapping:
            return {key: ('unknown', 'Обновите список', 'Список исключений изменился.') for key in mapping}
        return route_status(mapping, current)

    def snapshot(self):
        sites, raw = read_sites()
        try:
            current = link()
            statuses = route_status(sites, current)
            missing = sum(level == 'error' for level, _, _ in statuses.values())
            message = ('Сеанс открыт. Можно применять изменения без повторного запроса UAC.'
                       if self.editor else 'Список из AmneziaVPN. Изменение маршрутов потребует подтверждения Windows.')
            if self.service:
                from routeclient import Pipe
                with Pipe() as pipe:
                    pipe.ping()
                message = 'Служба Amnezia Live подключена. Изменения применяются без запроса UAC.'
            if missing:
                message = f'Проверьте маршруты. Записей с отклонениями — {missing}.'
            return dict(sites=sites, revision=revision(raw, current), online=True, can_apply=True,
                        profile=current.state.profile, routes=statuses, message=message)
        except (ValueError, OSError, RuntimeError) as exc:
            return dict(sites=sites, revision='', online=False, can_apply=False, message=str(exc))

    def apply(self, expected, draft):
        from elevation import run_worker
        current, raw, add, remove = prepare(expected, draft)
        if self.service and (add or remove):
            apply_installed(current, raw, draft, add, remove)
        elif self.editor is not None:
            self.editor.apply(expected, draft)
        elif add or remove:
            run_worker(expected, draft)
        else:
            commit(expected, draft)
        assert_current(current, encode_sites(draft))
        verify(current, add, remove)
        result = self.snapshot()
        if result['sites'] != draft or not result['can_apply']:
            raise Incomplete('Не удалось подтвердить сохранение. Обновите список.')
        result['message'] = (f'Сохранено. Прямых маршрутов добавлено {len(add)}, возвращено в VPN {len(remove)}.'
                             if add or remove else 'Сохранено. Маршруты общих IP остались прежними.')
        return result
