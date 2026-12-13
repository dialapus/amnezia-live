"""Read-only DNS comparison for saved Amnezia site exceptions."""

from dataclasses import dataclass
from ipaddress import IPv4Address, IPv4Network
from queue import Queue
from threading import Event, Thread
from time import monotonic

from sites import normalize


BATCH_SIZE = 32
SCAN_SECONDS = 20


@dataclass(frozen=True)
class DNSChange:
    old: tuple
    new: tuple

    @classmethod
    def compare(cls, previous, current):
        old, new = _addresses(previous), tuple(current)
        return cls(old, new) if set(old) != set(new) else None

    @property
    def added(self):
        return tuple(ip for ip in self.new if ip not in self.old)

    @property
    def removed(self):
        return tuple(ip for ip in self.old if ip not in self.new)


class DNSScan:
    def __init__(self, resolve, mapping, keys, *, automatic):
        self.mapping = mapping
        self.automatic = automatic
        self.deadline = monotonic() + SCAN_SECONDS
        self.timed_out = False
        self.stop = Event()
        self.results = Queue(maxsize=1)
        # No Qt objects are retained by the worker. A stalled OS query cannot
        # block the UI or keep the application alive when its window closes.
        Thread(
            target=_deliver, args=(self.results, resolve, mapping, keys, self.deadline, self.stop),
            daemon=True,
        ).start()


def _deliver(results, resolve, mapping, keys, deadline, stop):
    results.put(scan(resolve, mapping, keys, deadline, stop))


def domain_keys(mapping):
    domains = []
    for key in sorted(mapping, key=str.casefold):
        try:
            canonical, literal = normalize(key)
        except ValueError:
            continue
        if not literal and canonical == key:
            domains.append(key)
    return domains


def _addresses(value):
    return (value,) if isinstance(value, str) and value else tuple(value)


def scan(resolve, mapping, keys, deadline, stop):
    changes, failures = {}, []
    checked = 0
    for key in keys:
        if stop.is_set() or monotonic() >= deadline:
            break
        checked += 1
        try:
            canonical, ips = resolve(key)
            if canonical != key or isinstance(ips, str) or not 1 <= len(ips) <= 64:
                raise ValueError("Некорректный ответ DNS.")
            new = tuple(sorted({str(IPv4Address(ip)) for ip in ips}, key=IPv4Address))
        except Exception:
            failures.append(key)
            continue
        if stop.is_set() or monotonic() >= deadline:
            failures.append(key)
            break
        change = DNSChange.compare(mapping[key], new)
        if change is not None:
            changes[key] = change
    return changes, failures, checked


def shared_addresses(key, change, mapping, proposed):
    """Find other saved or proposed rules associated with the changed IPs."""
    shared = {}
    for ip in (*change.added, *change.removed):
        owners = []
        for other, value in sorted(mapping.items(), key=lambda item: item[0].casefold()):
            if other == key:
                continue
            if "/" in other:
                try:
                    contains = IPv4Address(ip) in IPv4Network(other)
                except ValueError:
                    continue
            else:
                contains = (ip == other or ip in _addresses(value)
                            or (other in proposed and ip in proposed[other].new))
            if contains:
                owners.append(other)
        if owners:
            shared[ip] = owners
    return shared
