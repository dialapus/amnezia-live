import ctypes as ct
from dataclasses import replace
from pathlib import Path
import sys
import unittest
from unittest.mock import Mock, patch


sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import iproutes


IP = "8.8.4.4"
GATEWAY = "192.168.1.1"
INDEX = 17
OWNED = iproutes.Route(f"{IP}/32", INDEX, GATEWAY, 24178, 3, 120, 5)


class TestReadRoutes(unittest.TestCase):
    def test_route_table_stride_and_cleanup(self):
        class Table(ct.Structure):
            _fields_ = [("Count", ct.c_uint32), ("Rows", iproutes._ForwardRow * 2)]

        table = Table()
        table.Count = len(table.Rows)
        for index, row in enumerate(table.Rows, start=1):
            row.InterfaceIndex = index
            row.DestinationPrefix.Prefix.Ipv4.sin_addr = 0x04040808
            row.DestinationPrefix.PrefixLength = 32
            row.NextHop.Ipv4.sin_addr = 0x0101A8C0
            row.Metric = 24178
            row.Protocol = 3
            row.ValidLifetime = 120
            row.Age = 5

        def get_table(family, out):
            self.assertEqual(family, 2)
            ct.cast(out, ct.POINTER(ct.c_void_p))[0] = ct.addressof(table)
            return 0

        api = Mock()
        api.GetIpForwardTable2.side_effect = get_table
        self.assertEqual(ct.sizeof(iproutes._ForwardRow), 104)
        self.assertEqual(iproutes._ForwardTable.Table.offset, 8)
        with patch.object(iproutes, "_api", return_value=api):
            self.assertEqual(iproutes.rows(), [replace(OWNED, index=1), replace(OWNED, index=2)])
            with patch.object(iproutes, "_address", side_effect=ValueError), self.assertRaises(ValueError):
                iproutes.rows()
        self.assertEqual(api.FreeMibTable.call_count, 2)
        for call in api.FreeMibTable.call_args_list:
            self.assertEqual(ct.cast(call.args[0], ct.c_void_p).value, ct.addressof(table))

    def test_get_best_passes_network_order_and_reads_index(self):
        def get_best(address, out):
            self.assertEqual(address, 0x04040808)
            ct.cast(out, ct.POINTER(ct.c_uint32))[0] = INDEX
            return 0

        api = Mock()
        api.GetBestInterface.side_effect = get_best
        with patch.object(iproutes, "_api", return_value=api):
            self.assertEqual(iproutes.best(IP), INDEX)


class TestWriteRoutes(unittest.TestCase):
    def setUp(self):
        self.api = Mock()
        self.api.CreateIpForwardEntry2.return_value = 0
        self.api.SetIpForwardEntry2.return_value = 0
        self.api.DeleteIpForwardEntry2.return_value = 0
        self.enterContext(patch.object(iproutes, "_api", return_value=self.api))
        self.rows = self.enterContext(patch.object(iproutes, "rows", return_value=[]))

    def assert_host_key(self, row):
        self.assertEqual(row.InterfaceLuid, 0)
        self.assertEqual(row.InterfaceIndex, INDEX)
        self.assertEqual(row.DestinationPrefix.PrefixLength, 32)
        self.assertEqual(row.DestinationPrefix.Prefix.si_family, 2)
        self.assertEqual(row.DestinationPrefix.Prefix.Ipv4.sin_addr, 0x04040808)
        self.assertEqual(row.NextHop.si_family, 2)
        self.assertEqual(row.NextHop.Ipv4.sin_addr, 0x0101A8C0)

    def assert_write_row(self, row, lifetime):
        self.assert_host_key(row)
        self.assertEqual((row.ValidLifetime, row.PreferredLifetime), (lifetime, lifetime))
        self.assertEqual((row.Metric, row.Protocol), (24178, 3))
        self.assertEqual((row.Loopback, row.AutoconfigureAddress, row.Publish, row.Immortal), (0, 0, 0, 0))

    def test_create_uses_initialized_netmgmt_host_route(self):
        self.rows.return_value = [replace(OWNED, prefix="8.8.4.0/24")]
        iproutes.create(IP, INDEX, GATEWAY, 120)
        self.assertEqual([call[0] for call in self.api.mock_calls],
                         ["InitializeIpForwardEntry", "CreateIpForwardEntry2"])
        self.assert_write_row(self.api.CreateIpForwardEntry2.call_args.args[0]._obj, 120)

    def test_renew_uses_set_and_delete_uses_exact_key(self):
        self.rows.return_value = [OWNED]
        iproutes.renew(IP, INDEX, GATEWAY, 60)
        iproutes.delete(IP, INDEX, GATEWAY)
        self.assertEqual([call[0] for call in self.api.mock_calls],
                         ["InitializeIpForwardEntry", "SetIpForwardEntry2", "DeleteIpForwardEntry2"])
        self.assert_write_row(self.api.SetIpForwardEntry2.call_args.args[0]._obj, 60)
        self.assert_host_key(self.api.DeleteIpForwardEntry2.call_args.args[0]._obj)

    def test_existing_routes_block_create_and_unowned_routes_block_mutation(self):
        for other in (replace(OWNED, index=3), replace(OWNED, gateway="192.168.1.2"),
                      replace(OWNED, protocol=2), replace(OWNED, metric=0)):
            with self.subTest(other=other):
                self.rows.return_value = [other]
                with self.assertRaises(RuntimeError):
                    iproutes.create(IP, INDEX, GATEWAY, 120)
                self.assert_ownership_required()
                self.rows.return_value = [OWNED, other]
                self.assert_ownership_required()
        self.rows.return_value = []
        self.assert_ownership_required()
        self.assertEqual(self.api.mock_calls, [])

    def assert_ownership_required(self):
        with self.assertRaises(RuntimeError):
            iproutes.renew(IP, INDEX, GATEWAY, 120)
        with self.assertRaises(RuntimeError):
            iproutes.delete(IP, INDEX, GATEWAY)

    def test_invalid_arguments_fail_before_reading_routes(self):
        for destination in ("", "1.1.1.1/32", "8.8.4.0/24", "::1", "10.1.2.3", "100.64.1.2",
                            "127.0.0.1", "224.0.0.1", "255.255.255.255", "192.0.0.8", True):
            with self.subTest(destination=destination), self.assertRaises(ValueError):
                iproutes.delete(destination, INDEX, GATEWAY)
        for gateway in ("0.0.0.0", "0.1.2.3", "127.0.0.1", "224.0.0.1", "255.255.255.255", "::1"):
            with self.subTest(gateway=gateway), self.assertRaises(ValueError):
                iproutes.create(IP, INDEX, gateway, 120)
        for value in (0, -1, 2**32, True, 1.5):
            with self.subTest(value=value):
                with self.assertRaises(ValueError):
                    iproutes.create(IP, value, GATEWAY, 120)
                with self.assertRaises(ValueError):
                    iproutes.renew(IP, INDEX, GATEWAY, value)
        self.rows.assert_not_called()
        self.assertEqual(self.api.mock_calls, [])

    def test_windows_mutation_error_is_reported(self):
        self.api.CreateIpForwardEntry2.return_value = 5010
        with self.assertRaisesRegex(OSError, "CreateIpForwardEntry2.*5010"):
            iproutes.create(IP, INDEX, GATEWAY, 1)
        self.api.SetIpForwardEntry2.assert_not_called()


if __name__ == "__main__":
    unittest.main()
