"""IPv4 route access through the Windows IP Helper API."""

import ctypes as ct
from dataclasses import dataclass
from functools import lru_cache
from ipaddress import IPv4Address
import socket
import sys


_AF_INET = socket.AF_INET
_METRIC = 24178
_NETMGMT = 3
_UINT32_MAX = 0xFFFFFFFF


@dataclass(frozen=True)
class Route:
    prefix: str
    index: int
    gateway: str
    metric: int
    protocol: int
    lifetime: int
    age: int
    immortal: bool = False


# Windows SDK ws2def.h, ws2ipdef.h and netioapi.h (default x64 alignment).
class _SockaddrIn(ct.Structure):
    _fields_ = [
        ("sin_family", ct.c_uint16),
        ("sin_port", ct.c_uint16),
        ("sin_addr", ct.c_uint32),
        ("sin_zero", ct.c_uint8 * 8),
    ]


class _SockaddrIn6(ct.Structure):
    _fields_ = [
        ("sin6_family", ct.c_uint16),
        ("sin6_port", ct.c_uint16),
        ("sin6_flowinfo", ct.c_uint32),
        ("sin6_addr", ct.c_uint8 * 16),
        ("sin6_scope_id", ct.c_uint32),
    ]


class _SockaddrInet(ct.Union):
    _fields_ = [
        ("Ipv4", _SockaddrIn),
        ("Ipv6", _SockaddrIn6),
        ("si_family", ct.c_uint16),
    ]


class _AddressPrefix(ct.Structure):
    _fields_ = [("Prefix", _SockaddrInet), ("PrefixLength", ct.c_uint8)]


class _ForwardRow(ct.Structure):
    _fields_ = [
        ("InterfaceLuid", ct.c_uint64),
        ("InterfaceIndex", ct.c_uint32),
        ("DestinationPrefix", _AddressPrefix),
        ("NextHop", _SockaddrInet),
        ("SitePrefixLength", ct.c_uint8),
        ("ValidLifetime", ct.c_uint32),
        ("PreferredLifetime", ct.c_uint32),
        ("Metric", ct.c_uint32),
        ("Protocol", ct.c_int32),
        ("Loopback", ct.c_uint8),
        ("AutoconfigureAddress", ct.c_uint8),
        ("Publish", ct.c_uint8),
        ("Immortal", ct.c_uint8),
        ("Age", ct.c_uint32),
        ("Origin", ct.c_int32),
    ]


class _ForwardTable(ct.Structure):
    _fields_ = [("NumEntries", ct.c_uint32), ("Table", _ForwardRow * 1)]


@lru_cache(maxsize=1)
def _api():
    if sys.platform != "win32" or ct.sizeof(ct.c_void_p) != 8:
        raise OSError("IP Helper route access requires 64-bit Windows")
    dll = ct.WinDLL("iphlpapi.dll")
    table_pointer = ct.POINTER(_ForwardTable)
    row_pointer = ct.POINTER(_ForwardRow)
    for name, result, arguments in (
        ("GetIpForwardTable2", ct.c_uint32, [ct.c_uint16, ct.POINTER(table_pointer)]),
        ("FreeMibTable", None, [ct.c_void_p]),
        ("GetBestInterface", ct.c_uint32, [ct.c_uint32, ct.POINTER(ct.c_uint32)]),
        ("InitializeIpForwardEntry", None, [row_pointer]),
        ("CreateIpForwardEntry2", ct.c_uint32, [row_pointer]),
        ("SetIpForwardEntry2", ct.c_uint32, [row_pointer]),
        ("DeleteIpForwardEntry2", ct.c_uint32, [row_pointer]),
    ):
        function = getattr(dll, name)
        function.restype = result
        function.argtypes = arguments
    return dll


def _check(status: int, name: str) -> None:
    if status:
        raise OSError(f"{name} failed with Windows error {status}")


def _ipv4(value: str) -> IPv4Address:
    if not isinstance(value, str):
        raise ValueError("Expected an IPv4 address string")
    return IPv4Address(value)


def _network_order(address: IPv4Address) -> int:
    return socket.htonl(int(address))


def _address(value: _SockaddrInet) -> str:
    return str(IPv4Address(socket.ntohl(value.Ipv4.sin_addr)))


def rows() -> list[Route]:
    api = _api()
    table = ct.POINTER(_ForwardTable)()
    _check(api.GetIpForwardTable2(_AF_INET, ct.byref(table)), "GetIpForwardTable2")
    try:
        start = ct.addressof(table.contents) + _ForwardTable.Table.offset
        native_rows = (_ForwardRow * table.contents.NumEntries).from_address(start)
        return [
            Route(
                prefix=f"{_address(row.DestinationPrefix.Prefix)}/{row.DestinationPrefix.PrefixLength}",
                index=row.InterfaceIndex,
                gateway=_address(row.NextHop),
                metric=row.Metric,
                protocol=row.Protocol,
                lifetime=row.ValidLifetime,
                age=row.Age,
                immortal=bool(row.Immortal),
            )
            for row in native_rows
        ]
    finally:
        api.FreeMibTable(table)


def best(ip: str) -> int:
    destination = _network_order(_ipv4(ip))
    index = ct.c_uint32()
    _check(_api().GetBestInterface(destination, ct.byref(index)), "GetBestInterface")
    return index.value


def _route_key(ip: str, index: int, gateway: str) -> tuple[IPv4Address, IPv4Address]:
    destination = _ipv4(ip)
    if not destination.is_global or destination.is_multicast or destination.is_reserved:
        raise ValueError("Expected a public IPv4 destination")
    if type(index) is not int or not 1 <= index <= _UINT32_MAX:
        raise ValueError("Expected a positive Windows interface index")
    next_hop = _ipv4(gateway)
    if next_hop.packed[0] == 0 or next_hop.is_multicast or next_hop.is_reserved or next_hop.is_loopback:
        raise ValueError("Expected a unicast IPv4 gateway")
    return destination, next_hop


def _check_lifetime(lifetime: int) -> None:
    if type(lifetime) is not int or not 1 <= lifetime <= _UINT32_MAX:
        raise ValueError("Expected a route lifetime in 1..4294967295 seconds")


def _host_rows(destination: IPv4Address) -> list[Route]:
    prefix = f"{destination}/32"
    return [row for row in rows() if row.prefix == prefix]


def _require_owned(destination: IPv4Address, index: int, next_hop: IPv4Address) -> None:
    matches = _host_rows(destination)
    if len(matches) != 1:
        raise RuntimeError(f"Expected one route for {destination}/32, found {len(matches)}")
    route = matches[0]
    if (route.index, route.gateway, route.protocol, route.metric) != (index, str(next_hop), _NETMGMT, _METRIC):
        raise RuntimeError(f"Route for {destination}/32 does not match the exclusion")


def _fill_key(row: _ForwardRow, destination: IPv4Address, index: int, next_hop: IPv4Address) -> None:
    row.InterfaceIndex = index
    row.DestinationPrefix.Prefix.Ipv4 = _SockaddrIn(_AF_INET, 0, _network_order(destination))
    row.DestinationPrefix.PrefixLength = 32
    row.NextHop.Ipv4 = _SockaddrIn(_AF_INET, 0, _network_order(next_hop))


def _write(name: str, destination: IPv4Address, index: int, next_hop: IPv4Address, lifetime: int) -> None:
    api = _api()
    row = _ForwardRow()
    api.InitializeIpForwardEntry(ct.byref(row))
    _fill_key(row, destination, index, next_hop)
    row.ValidLifetime = lifetime
    row.PreferredLifetime = lifetime
    row.Metric = _METRIC
    row.Protocol = _NETMGMT
    row.Loopback = False
    row.AutoconfigureAddress = False
    row.Publish = False
    row.Immortal = False
    _check(getattr(api, name)(ct.byref(row)), name)


def create(ip: str, index: int, gateway: str, lifetime: int) -> None:
    destination, next_hop = _route_key(ip, index, gateway)
    _check_lifetime(lifetime)
    if _host_rows(destination):
        raise RuntimeError(f"Route already exists for {destination}/32")
    _write("CreateIpForwardEntry2", destination, index, next_hop, lifetime)


def renew(ip: str, index: int, gateway: str, lifetime: int) -> None:
    destination, next_hop = _route_key(ip, index, gateway)
    _check_lifetime(lifetime)
    _require_owned(destination, index, next_hop)
    _write("SetIpForwardEntry2", destination, index, next_hop, lifetime)


def delete(ip: str, index: int, gateway: str) -> None:
    destination, next_hop = _route_key(ip, index, gateway)
    _require_owned(destination, index, next_hop)
    row = _ForwardRow()
    _fill_key(row, destination, index, next_hop)
    _check(_api().DeleteIpForwardEntry2(ct.byref(row)), "DeleteIpForwardEntry2")
