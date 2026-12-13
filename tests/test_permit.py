import ctypes as ct
from pathlib import Path
import sys
import unittest
from unittest.mock import patch
from uuid import UUID

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))
import permit as p


class PermitTests(unittest.TestCase):
    def test_windows_sdk_x64_layout(self):
        self.assertEqual([ct.sizeof(t) for t in (p.Session, p.Filter, p.Condition)], [72, 200, 40])
        self.assertEqual([getattr(p.Filter, key).offset for key in
                          ('layer', 'conditions', 'action', 'context', 'filter_id')], [64, 120, 128, 152, 176])

    def test_direction_address_interface_and_no_override(self):
        luid = p.U64(0x123456789)
        f = p.build('1.2.3.4', luid)
        self.assertEqual(bytes(f.layer), UUID(p.CONNECT_V4).bytes_le)
        self.assertEqual(bytes(f.sublayer), UUID(p.AMNEZIA).bytes_le)
        self.assertEqual((f.flags, f.count, f.action.kind), (0, 2, 0x1002))
        remote, local = f.conditions[0], f.conditions[1]
        self.assertEqual(bytes(remote.field), UUID(p.REMOTE).bytes_le)
        self.assertEqual(bytes(local.field), UUID(p.LOCAL_INTERFACE).bytes_le)
        self.assertEqual((remote.match, remote.value.kind, remote.value.data), (0, 3, 0x01020304))
        self.assertEqual((local.match, local.value.kind, local.value.data), (0, 4, ct.addressof(luid)))

    def test_not_a_public_endpoint(self):
        for ip in ('0.0.0.0', '::1', '224.1.1.1', '1.2.3.4/24', '10.2.3.4', '127.0.0.1'):
            with self.assertRaises(ValueError):
                p.build(ip, p.U64(1))
        with self.assertRaises(ValueError):
            p.build('1.2.3.4', p.U64())

    def test_wfp_failure_closes_dynamic_session(self):
        with patch.object(ct, 'WinDLL') as library:
            api = library.return_value
            def convert(index, address):
                address._obj.value = 7
                return 0
            def start(server, auth, identity, session, handle):
                self.assertEqual(session._obj.flags, 1)
                handle._obj.value = 13
                return 0
            api.ConvertInterfaceIndexToLuid.side_effect = convert
            api.FwpmEngineOpen0.side_effect = start
            api.FwpmFilterAdd0.return_value = 5
            api.FwpmEngineClose0.return_value = 0
            with self.assertRaises(OSError):
                p.Permit('1.2.3.4', 3)
            api.FwpmEngineClose0.assert_called_once()
