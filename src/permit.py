"""Ephemeral outbound Amnezia exception for one remote IPv4 on one interface.

Windows SDK fwpmtypes.h, fwptypes.h, fwpmu.h (x64). No persistent objects,
inbound rules, sublayer creation, or changes to existing filters.
"""
import ctypes as ct
from ipaddress import IPv4Address
from uuid import UUID

U32, U64, PTR = ct.c_uint32, ct.c_uint64, ct.c_void_p
CONNECT_V4 = 'c38d57d1-05a7-4c33-904f-7fbceee60e82'
AMNEZIA = 'c78056ff-2bc1-4211-aadd-7f358def202d'
REMOTE = 'b235ae9a-1d64-49b8-a44c-5ff3d9095045'
LOCAL_INTERFACE = '4cd62a49-59c3-4969-b7f3-bda5d32890a4'


class Guid(ct.Structure):
    _fields_ = [('data', U32 * 4)]


def guid(value):
    return Guid.from_buffer_copy(UUID(value).bytes_le)


class Display(ct.Structure):
    _fields_ = [('name', ct.c_wchar_p), ('description', ct.c_wchar_p)]


class Session(ct.Structure):
    _fields_ = [('key', Guid), ('display', Display), ('flags', U32), ('timeout', U32),
                ('pid', U32), ('sid', PTR), ('username', PTR), ('kernel', U32)]


class Value(ct.Structure):
    _fields_ = [('kind', U32), ('data', U64)]


class Condition(ct.Structure):
    _fields_ = [('field', Guid), ('match', U32), ('value', Value)]


class Action(ct.Structure):
    _fields_ = [('kind', U32), ('key', Guid)]


class Filter(ct.Structure):
    _fields_ = [('key', Guid), ('display', Display), ('flags', U32), ('provider', PTR),
                ('blob', Value), ('layer', Guid), ('sublayer', Guid), ('weight', Value),
                ('count', U32), ('conditions', ct.POINTER(Condition)), ('action', Action),
                ('context', U64 * 2), ('reserved', PTR), ('filter_id', U64), ('effective', Value)]


def build(ip, luid):
    addr = IPv4Address(ip)
    if not addr.is_global or addr.is_multicast or addr.is_reserved or not luid.value:
        raise ValueError('Ожидаются публичный IPv4 и физический интерфейс.')
    # FWP_MATCH_EQUAL, FWP_UINT32 (IPv4 host order), FWP_UINT64 (pointer to NET_LUID).
    conditions = (Condition * 2)(
        Condition(guid(REMOTE), 0, Value(3, int(addr))),
        Condition(guid(LOCAL_INTERFACE), 0, Value(4, ct.addressof(luid))))
    return Filter(display=Display('Amnezia Live', 'Temporary outbound IPv4 exception'),
                  layer=guid(CONNECT_V4), sublayer=guid(AMNEZIA), weight=Value(1, 13),
                  count=2, conditions=conditions, action=Action(0x1002))  # FWP_ACTION_PERMIT


def check(code):
    if code:
        raise OSError(f'Не удалось подтвердить временное правило Amnezia (0x{code:08x}).')


class Permit:
    def __init__(self, ip, index):
        self.handle = PTR()
        self.api = ct.WinDLL('fwpuclnt.dll', winmode=0x800)
        self.api.FwpmEngineOpen0.argtypes = [PTR, U32, PTR, ct.POINTER(Session), ct.POINTER(PTR)]
        self.api.FwpmEngineClose0.argtypes = [PTR]
        self.api.FwpmFilterAdd0.argtypes = [PTR, ct.POINTER(Filter), PTR, ct.POINTER(U64)]
        for fn in (self.api.FwpmEngineOpen0, self.api.FwpmEngineClose0, self.api.FwpmFilterAdd0):
            fn.restype = U32
        convert = ct.WinDLL('iphlpapi.dll', winmode=0x800).ConvertInterfaceIndexToLuid
        convert.argtypes, convert.restype = [U32, ct.POINTER(U64)], U32
        luid = U64()
        check(convert(index, ct.byref(luid)))
        rule = build(ip, luid)
        dynamic = Session(display=Display('Amnezia Live', None), flags=1, timeout=4000)
        check(self.api.FwpmEngineOpen0(None, 10, None, ct.byref(dynamic), ct.byref(self.handle)))
        try:
            check(self.api.FwpmFilterAdd0(self.handle, ct.byref(rule), None, ct.byref(U64())))
        except Exception:
            self.close()
            raise

    def close(self):
        if self.handle:
            check(self.api.FwpmEngineClose0(self.handle))
            self.handle = PTR()
