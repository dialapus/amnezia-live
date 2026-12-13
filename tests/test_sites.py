import socket
import sys
import tempfile
import unittest
from contextlib import nullcontext
from ipaddress import IPv4Network
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))
import sites as s
from iproutes import Route
from sitelist import decode_sites, encode_sites


OLD_IP = '1.1.1.1'
NEW_IP = '8.8.4.4'
SECOND_IP = '8.8.8.8'


class SitePlanning(unittest.TestCase):
    def test_normalize(self):
        for text, expected in (
            (' HTTPS://Bücher.Example.:443/a?q=b#c ', ('xn--bcher-kva.example', False)),
            ('Example.COM/path', ('example.com', False)),
            (NEW_IP, (NEW_IP, True)),
        ):
            with self.subTest(text=text):
                self.assertEqual(s.normalize(text), expected)

    def test_invalid_destination(self):
        for text in ('', '*.example.com', 'localhost', 'ftp://example.com',
                     'https://user@example.com', 'https://example.com:0',
                     'https://example.com:65536', '[2606:4700::1111]',
                     '8.8.8.8/32', '127.0.0.1', '100.64.0.1', '224.0.0.1',
                     '010.008.008.008', '256.1.1.1'):
            with self.subTest(text=text), self.assertRaises(ValueError):
                s.normalize(text)

    def test_resolve_sorts_and_deduplicates_public_ipv4(self):
        records = [(socket.AF_INET, socket.SOCK_STREAM, 0, '', (ip, 0))
                   for ip in ('8.8.8.10', SECOND_IP, SECOND_IP)]
        with patch.object(s.socket, 'getaddrinfo', return_value=records) as dns:
            self.assertEqual(s.resolve(NEW_IP), (NEW_IP, []))
            dns.assert_not_called()
            self.assertEqual(s.resolve('HTTPS://Example.COM/a'),
                             ('example.com', [SECOND_IP, '8.8.8.10']))
            dns.assert_called_once_with('example.com.', None, socket.AF_INET, socket.SOCK_STREAM)

    def test_resolve_requires_public_ipv4_answers(self):
        for records in ([], [(socket.AF_INET, socket.SOCK_STREAM, 0, '', ('192.168.0.1', 0))],
                        [(socket.AF_INET, socket.SOCK_STREAM, 0, '', (f'8.8.4.{n}', 0))
                         for n in range(1, 66)]):
            with self.subTest(answers=len(records)), patch.object(s.socket, 'getaddrinfo', return_value=records):
                with self.assertRaises(ValueError):
                    s.resolve('example.com')
        with patch.object(s.socket, 'getaddrinfo', side_effect=socket.gaierror), self.assertRaises(ValueError):
            s.resolve('example.com')

    def test_shared_addresses_survive_removing_one_reference(self):
        old = {'first.example': [OLD_IP, NEW_IP], 'second.example': NEW_IP, NEW_IP: []}
        new = {'second.example': [NEW_IP], 'third.example': [SECOND_IP]}
        self.assertEqual(s.changes(old, new), ({SECOND_IP}, {OLD_IP}))
        self.assertEqual(s.changes(new, {'third.example': [SECOND_IP], NEW_IP: []}), (set(), set()))

    def test_rejects_bad_draft_values(self):
        for new in ({}, {'EXAMPLE.com': [NEW_IP]}, {NEW_IP: [NEW_IP]},
                    {'example.com': NEW_IP}, {'example.com': []},
                    {'example.com': [NEW_IP, NEW_IP]}, {'example.com': ['10.0.0.1']},
                    {'example.com': [f'8.8.4.{n}' for n in range(1, 66)]}):
            with self.subTest(new=new), self.assertRaises(ValueError):
                s.changes({}, new)

    def test_route_delta_limit_counts_unique_addresses(self):
        old = {'old.example': [f'8.8.4.{n}' for n in range(1, 65)]}
        new = {'new.example': [f'8.8.8.{n}' for n in range(1, 65)]}
        self.assertEqual(tuple(map(len, s.changes(old, new))), (64, 64))
        with self.assertRaisesRegex(ValueError, '128'):
            s.changes(old, {**new, '9.9.9.9': []})

    def test_verified_history_keeps_legacy_address_formats(self):
        standard = {'old.example': [NEW_IP]}
        for legacy, ips in ((OLD_IP, {OLD_IP}), ([], set()), ('', set())):
            original = {'old.example': legacy}
            self.assertEqual(s.changes(standard, original, historical=True), (ips, {NEW_IP}))
            self.assertEqual(s.changes(original, standard), ({NEW_IP}, ips))
            with self.assertRaises(ValueError):
                s.changes(standard, original)
        with self.assertRaises(ValueError):
            s.changes(standard, {'old.example': '10.0.0.1'}, historical=True)

    def test_cidr_protected_from_edits_and_overlapping_route_deltas(self):
        old = {'8.8.8.0/24': 'legacy value', 'old.example': [OLD_IP]}
        self.assertEqual(s.targets(old), ({OLD_IP}, {IPv4Network('8.8.8.0/24')}))
        self.assertEqual(s.changes(old, {**old, NEW_IP: []}), ({NEW_IP}, set()))
        for new in ({'old.example': [OLD_IP]}, {**old, '1.1.1.0/24': []},
                    {**old, '8.8.8.0/24': []}, {**old, SECOND_IP: []}):
            with self.subTest(new=new), self.assertRaises(ValueError):
                s.changes(old, new)
        with self.assertRaises(ValueError):
            s.changes({**old, SECOND_IP: []}, old)


class SiteTransactions(unittest.TestCase):
    def mock(self, target, name, **kwargs):
        patcher = patch.object(target, name, **kwargs)
        self.addCleanup(patcher.stop)
        return patcher.start()

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.directory = Path(folder.name)
        self.state = SimpleNamespace(physical=5, vpn=14, tunnel=123, profile='b' * 64)
        self.remember = self.mock(s.history, 'remember')
        self.gateway = '192.168.7.1'
        self.old = {'old.example': OLD_IP}
        self.new = {'new.example': [NEW_IP]}
        self.original = self.raw = encode_sites(self.old)
        self.updated = encode_sites(self.new)
        self.expected = s.revision(self.raw, s.Link(self.state, self.gateway))
        self.table = {'0.0.0.0': Route('0.0.0.0/0', 5, self.gateway, 10, 3, s.INFINITE, 0),
                      OLD_IP: Route(f'{OLD_IP}/32', 5, self.gateway, 24178, 3, s.INFINITE, 0)}
        self.read = self.mock(s, 'read_sites', side_effect=self.read_registry)
        self.replace = self.mock(s, 'replace_sites', side_effect=self.replace_registry)
        self.mock(s, 'locked', side_effect=lambda: nullcontext(self.directory))
        self.mock(s, 'session', side_effect=lambda *, sites, verify_files=True: self.state)
        self.protected = self.mock(s, 'protected', return_value=set())
        self.permit = self.mock(s, 'Permit')
        self.sleep = self.mock(s.time, 'sleep')
        self.mock(s.routes, 'rows', side_effect=lambda: list(self.table.values()))
        self.best = self.mock(s.routes, 'best', side_effect=self.best_interface)
        self.create = self.mock(s.routes, 'create', side_effect=self.create_route)
        self.delete = self.mock(s.routes, 'delete', side_effect=self.delete_route)
        self.renew = self.mock(s.routes, 'renew', side_effect=AssertionError('Unexpected route renewal'))

    def read_registry(self):
        return decode_sites(self.raw), self.raw

    def replace_registry(self, expected, updated):
        if self.raw != expected:
            raise RuntimeError('Competing registry write')
        self.raw = updated

    def best_interface(self, ip):
        return self.table[ip].index if ip in self.table else self.state.vpn

    def create_route(self, ip, index, gateway, lifetime):
        if ip in self.table:
            raise RuntimeError('Route already exists')
        self.table[ip] = Route(f'{ip}/32', index, gateway, 24178, 3, lifetime, 0)

    def delete_route(self, ip, index, gateway):
        row = self.table[ip]
        self.assertEqual((row.index, row.gateway), (index, gateway))
        del self.table[ip]

    def commit(self):
        return s.commit(self.expected, self.new, {})

    def assert_no_mutations(self):
        self.create.assert_not_called()
        self.delete.assert_not_called()
        self.replace.assert_not_called()
        self.remember.assert_not_called()

    def assert_restored(self):
        self.assertEqual(self.raw, self.original)
        self.assertEqual(self.table[OLD_IP].lifetime, s.INFINITE)
        self.assertEqual(set(self.table), {'0.0.0.0', OLD_IP})

    def test_commit_updates_routes_saves_history_and_reads_back(self):
        current, created = self.commit()
        self.assertEqual(current, s.Link(self.state, self.gateway))
        self.assertEqual(created, {NEW_IP})
        self.assertEqual(self.raw, self.updated)
        self.remember.assert_called_once_with(self.directory, 'sites', self.original, self.state.profile)
        self.assertEqual(list(self.directory.iterdir()), [])
        self.assertEqual(set(self.table), {'0.0.0.0', NEW_IP})
        self.create.assert_called_once_with(NEW_IP, 5, self.gateway, s.LEASE)
        self.delete.assert_called_once_with(OLD_IP, 5, self.gateway)
        self.replace.assert_called_once_with(self.original, self.updated)

    def test_commit_shared_ip_only_changes_registry(self):
        new = {OLD_IP: []}
        self.assertEqual(s.commit(self.expected, new)[1], set())
        self.assertEqual(decode_sites(self.raw), new)
        self.create.assert_not_called()
        self.delete.assert_not_called()
        self.protected.assert_not_called()

    def test_session_add_then_remove_uses_no_more_launches(self):
        import elevation
        self.mock(elevation.ct.windll.shell32, 'IsUserAnAdmin', return_value=True)
        self.mock(elevation, 'maintain')
        launch = self.mock(elevation, 'run_worker', side_effect=AssertionError('unexpected UAC'))
        editor = elevation.SiteSession()
        self.addCleanup(editor.finish)
        backend = s.SiteBackend(editor)
        start = backend.snapshot()
        changed = backend.apply(start['revision'], {**self.old, NEW_IP: []})
        self.assertEqual(self.best_interface(NEW_IP), self.state.physical)
        end = backend.apply(changed['revision'], self.old)
        self.assertEqual(self.best_interface(NEW_IP), self.state.vpn)
        self.assertEqual(start['revision'], end['revision'])
        self.assert_restored()
        launch.assert_not_called()

    def test_commit_removes_stale_registry_entry_already_routed_through_vpn(self):
        del self.table[OLD_IP]
        self.new = {}
        self.assertEqual(self.commit()[1], set())
        self.assertEqual(decode_sites(self.raw), {})
        self.create.assert_not_called()
        self.delete.assert_not_called()

    def test_commit_blocks_removal_without_host_route_if_ip_is_outside_vpn(self):
        del self.table[OLD_IP]
        self.new = {}
        self.best.return_value = self.state.physical
        self.best.side_effect = None
        with self.assertRaises(RuntimeError):
            self.commit()
        self.assert_no_mutations()

    def test_stale_session_before_start(self):
        self.state = SimpleNamespace(physical=5, vpn=14, tunnel=124)
        with self.assertRaisesRegex(RuntimeError, 'Список или подключение изменились'):
            self.commit()
        self.assert_no_mutations()

    def test_stale_registry_before_start(self):
        self.raw = encode_sites({})
        with self.assertRaisesRegex(RuntimeError, 'Список или подключение изменились'):
            self.commit()
        self.assert_no_mutations()

    def test_protected_existing_or_new_routes_block_mutation(self):
        for ip in (OLD_IP, NEW_IP):
            with self.subTest(ip=ip):
                self.protected.return_value = {ip}
                with self.assertRaisesRegex(RuntimeError, 'DNS'):
                    self.commit()
                self.assert_no_mutations()

    def test_partial_creation_removes_added_route_and_restores_deleted_route(self):
        self.new['new.example'].append(SECOND_IP)

        def create(ip, index, gateway, lifetime):
            if ip == SECOND_IP:
                raise OSError('Route creation failed')
            self.create_route(ip, index, gateway, lifetime)

        self.create.side_effect = create
        with self.assertRaisesRegex(RuntimeError, 'исходное состояние проверено') as failure:
            self.commit()
        self.assertIsInstance(failure.exception.__cause__, OSError)
        self.replace.assert_not_called()
        self.assert_restored()

    def test_verify_failure_before_write_restores_routes(self):
        def best(ip):
            if ip == NEW_IP:
                return self.state.vpn
            return self.best_interface(ip)

        self.best.side_effect = best
        with self.assertRaisesRegex(RuntimeError, 'исходное состояние проверено') as failure:
            self.commit()
        self.assertRegex(str(failure.exception.__cause__), 'прямой маршрут')
        self.replace.assert_not_called()
        self.assert_restored()

    def test_verify_failure_after_write_restores_registry_and_routes(self):
        def best(ip):
            if ip == NEW_IP and self.raw == self.updated:
                return self.state.vpn
            return self.best_interface(ip)

        self.best.side_effect = best
        with self.assertRaisesRegex(RuntimeError, 'исходное состояние проверено'):
            self.commit()
        self.assert_registry_restored()

    def test_invalid_registry_readback_after_write_restores_registry_and_routes(self):
        def write_with_readback_failure(expected, updated):
            self.replace_registry(expected, updated)
            if updated == self.updated:
                raise s.WrittenUnconfirmed('Registry readback failed')

        self.replace.side_effect = write_with_readback_failure
        with self.assertRaisesRegex(RuntimeError, 'исходное состояние проверено') as failure:
            self.commit()
        self.assertRegex(str(failure.exception.__cause__), 'Registry readback failed')
        self.assert_registry_restored()

    def assert_registry_restored(self):
        self.assertEqual([call.args for call in self.replace.call_args_list],
                         [(self.original, self.updated), (self.updated, self.original)])
        self.assert_restored()

    def test_competing_registry_version_is_not_overwritten(self):
        competitor = encode_sites({'competitor.example': [SECOND_IP]})

        def competing_write(expected, updated):
            self.raw = competitor
            self.replace_registry(expected, updated)

        self.replace.side_effect = competing_write
        with self.assertRaises(s.Incomplete):
            self.commit()
        self.assertEqual(self.raw, competitor)
        self.replace.assert_called_once_with(self.original, self.updated)
        self.assertEqual(set(self.table), {'0.0.0.0'})

    def test_competing_write_of_draft_before_our_write_is_preserved(self):
        def create(ip, index, gateway, lifetime):
            self.create_route(ip, index, gateway, lifetime)
            self.raw = self.updated

        self.create.side_effect = create
        with self.assertRaises(s.Incomplete):
            self.commit()
        self.assertEqual(self.raw, self.updated)
        self.replace.assert_not_called()
        self.assertEqual(set(self.table), {'0.0.0.0'})

    def test_changed_session_blocks_restore_and_removes_our_temporary_route(self):
        def create(ip, index, gateway, lifetime):
            self.create_route(ip, index, gateway, lifetime)
            self.state = SimpleNamespace(physical=5, vpn=14, tunnel=124)

        self.create.side_effect = create
        with self.assertRaises(s.Incomplete):
            self.commit()
        self.replace.assert_not_called()
        self.assertEqual(self.raw, self.original)
        self.assertEqual(set(self.table), {'0.0.0.0'})

    def test_failed_route_restore_reports_incomplete(self):
        self.create.side_effect = OSError('Cannot create or restore routes')
        with self.assertRaises(s.Incomplete):
            self.commit()
        self.assertEqual(self.create.call_count, 2)
        self.replace.assert_not_called()
        self.assertEqual(self.raw, self.original)

    def test_maintain_renews_then_removes_lease_when_session_changes(self):
        current, created = self.commit()
        self.sleep.reset_mock()
        self.delete.reset_mock()

        def switch_session_after_first_tick(seconds):
            self.assertEqual(seconds, 2)
            if self.sleep.call_count == 2:
                self.state = SimpleNamespace(physical=5, vpn=14, tunnel=124)
            self.assertLessEqual(self.sleep.call_count, 2)

        self.sleep.side_effect = switch_session_after_first_tick
        self.renew.side_effect = None
        self.mock(s.time, 'monotonic', side_effect=[0, 25, 25, 27])
        s.maintain(current, created)
        self.renew.assert_called_once_with(NEW_IP, 5, self.gateway, s.LEASE)
        self.delete.assert_called_once_with(NEW_IP, 5, self.gateway)
        self.assertNotIn(NEW_IP, self.table)
        self.assertEqual(self.raw, self.updated)

    def test_maintain_leaves_infinite_route_when_session_changes(self):
        current = s.Link(self.state, self.gateway)
        self.state = SimpleNamespace(physical=5, vpn=14, tunnel=124)
        self.mock(s.time, 'monotonic', side_effect=[0, 2])
        s.maintain(current, {OLD_IP})
        self.sleep.assert_called_once_with(2)
        self.renew.assert_not_called()
        self.delete.assert_not_called()
        self.assert_restored()


if __name__ == '__main__':
    unittest.main()
