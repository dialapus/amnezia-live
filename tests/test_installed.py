from contextlib import nullcontext
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, call, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))
import elevation
from iproutes import Route
import routeclient
from sitelist import decode_sites, encode_sites
import sites as s


IP = '8.8.4.4'


class InstalledSiteTests(unittest.TestCase):
    def mock(self, target, name, **kwargs):
        return self.enterContext(patch.object(target, name, **kwargs))

    def setUp(self):
        directory = Path(self.enterContext(TemporaryDirectory()))
        self.history = self.mock(s.history, 'remember')
        self.state = SimpleNamespace(physical=5, vpn=14, tunnel=123, profile='c' * 64)
        self.gateway = '192.168.7.1'
        self.current = s.Link(self.state, self.gateway)
        self.original = self.raw = encode_sites({})
        self.draft = {'example.test': [IP]}
        self.updated = encode_sites(self.draft)
        self.expected = s.revision(self.original, self.current)
        self.direct = set()
        self.connections = []
        self.commit_error = self.ping_error = None

        self.mock(s, 'locked', side_effect=lambda: nullcontext(directory))
        self.mock(s, 'session', return_value=self.state)
        self.mock(s, 'read_sites', side_effect=lambda: (decode_sites(self.raw), self.raw))
        self.replace = self.mock(s, 'replace_sites', side_effect=self.replace_registry)
        self.protected = self.mock(s, 'protected', return_value=set())
        self.mock(s.time, 'sleep')
        self.mock(s.routes, 'rows', side_effect=self.rows)
        self.mock(s.routes, 'best', side_effect=self.best_interface)
        self.pipe = self.mock(routeclient, 'Pipe', side_effect=self.open_pipe)
        for target, name in ((elevation, 'run_worker'), (elevation, 'elevate'),
                             (s, 'Permit'), (s.routes, 'create'),
                             (s.routes, 'delete'), (s.routes, 'renew')):
            forbidden = self.mock(target, name, side_effect=AssertionError(name))
            self.addCleanup(forbidden.assert_not_called)

    def replace_registry(self, expected, updated):
        if self.raw != expected:
            raise RuntimeError('Competing registry write')
        self.raw = updated

    def rows(self):
        return [Route('0.0.0.0/0', self.state.physical, self.gateway, 10, 3, s.INFINITE, 0),
                *(Route(f'{ip}/32', self.state.physical, self.gateway, 24178, 3, s.LEASE, 0)
                  for ip in self.direct)]

    def best_interface(self, ip):
        return self.state.physical if ip in self.direct else self.state.vpn

    def open_pipe(self):
        client = Mock(spec_set=['ping', 'begin', 'commit', 'abort'])
        before = self.direct.copy()
        proposed = None

        def begin(current, add, remove, raw, updated):
            nonlocal proposed
            self.assertEqual(current, self.current)
            self.assertEqual(self.raw, raw)
            self.assertEqual(self.history.call_args.args[1:], ('sites', raw, self.state.profile))
            proposed = updated
            self.direct.difference_update(remove)
            self.direct.update(add)

        def commit():
            self.assertEqual(self.raw, proposed)
            if self.commit_error:
                raise self.commit_error

        def abort():
            self.direct = before

        client.ping.side_effect = self.ping_error
        client.begin.side_effect = begin
        client.commit.side_effect = commit
        client.abort.side_effect = abort
        self.connections.append(client)
        return nullcontext(client)

    def apply(self):
        return s.SiteBackend(service=True).apply(self.expected, self.draft)

    def assert_transaction(self, terminal):
        self.pipe.assert_called_once_with()
        self.assertEqual(self.connections[0].mock_calls,
                         [call.begin(self.current, {IP}, set(), self.original, self.updated), terminal])

    def test_add_then_remove_across_fresh_service_backends(self):
        first = s.SiteBackend(service=True)
        initial = first.snapshot()
        self.assertTrue(initial['can_apply'])
        added = first.apply(initial['revision'], self.draft)
        self.assertEqual(added['sites'], self.draft)
        self.assertEqual(self.raw, self.updated)
        self.assertEqual(self.best_interface(IP), self.state.physical)
        self.assertEqual(self.history.call_args.args[2], self.original)

        second = s.SiteBackend(service=True)
        reopened = second.snapshot()
        self.assertEqual(reopened['revision'], added['revision'])
        removed = second.apply(reopened['revision'], {})
        self.assertEqual(removed['sites'], {})
        self.assertEqual(removed['revision'], initial['revision'])
        self.assertEqual(self.raw, self.original)
        self.assertEqual(self.best_interface(IP), self.state.vpn)
        self.assertEqual(self.history.call_args.args[2], self.updated)
        self.assertEqual(self.replace.call_args_list,
                         [call(self.original, self.updated), call(self.updated, self.original)])
        self.assertEqual([client.mock_calls for client in self.connections], [
            [call.ping()],
            [call.begin(self.current, {IP}, set(), self.original, self.updated), call.commit()],
            [call.ping()],
            [call.ping()],
            [call.begin(self.current, set(), {IP}, self.updated, self.original), call.commit()],
            [call.ping()],
        ])

    def test_failed_ping_disables_editing(self):
        self.ping_error = OSError('Service unavailable')
        snapshot = s.SiteBackend(service=True).snapshot()
        self.assertFalse(snapshot['can_apply'])
        self.assertEqual(snapshot['revision'], '')
        self.assertEqual(self.connections[0].mock_calls, [call.ping()])
        self.replace.assert_not_called()

    def test_cas_conflict_aborts_without_overwriting_competing_write(self):
        competing = encode_sites({'other.test': ['1.1.1.1']})

        def race(expected, updated):
            self.raw = competing
            self.replace_registry(expected, updated)

        self.replace.side_effect = race
        with self.assertRaisesRegex(RuntimeError, 'Изменение отменено'):
            self.apply()
        self.assert_transaction(call.abort())
        self.replace.assert_called_once_with(self.original, self.updated)
        self.assertEqual(self.raw, competing)
        self.assertEqual(self.best_interface(IP), self.state.vpn)

    def test_explicit_rollback_restores_previous_bytes(self):
        self.commit_error = routeclient.RolledBack('REJECTED')
        with self.assertRaisesRegex(RuntimeError, 'Прежний список восстановлен'):
            self.apply()
        self.assert_transaction(call.commit())
        self.assertEqual(self.raw, self.original)
        self.assertEqual(self.replace.call_args_list,
                         [call(self.original, self.updated), call(self.updated, self.original)])

    def test_unknown_commit_does_not_replay_or_restore(self):
        self.commit_error = routeclient.Uncertain('COMMIT acknowledgement lost')
        with self.assertRaises(s.Incomplete) as raised:
            self.apply()
        self.assertIs(raised.exception.__cause__, self.commit_error)
        self.assert_transaction(call.commit())
        self.replace.assert_called_once_with(self.original, self.updated)
        self.assertEqual(self.raw, self.updated)
        self.assertEqual(self.best_interface(IP), self.state.physical)

    def test_failed_write_aborts(self):
        self.replace.side_effect = OSError('Registry write denied')
        with self.assertRaisesRegex(RuntimeError, 'Изменение отменено'):
            self.apply()
        self.assert_transaction(call.abort())
        self.replace.assert_called_once_with(self.original, self.updated)
        self.assertEqual(self.raw, self.original)
        self.assertEqual(self.best_interface(IP), self.state.vpn)

    def test_unconfirmed_write_is_restored_and_aborted(self):
        def write(expected, updated):
            self.replace_registry(expected, updated)
            if updated == self.updated:
                raise s.WrittenUnconfirmed('Registry write readback failed')

        self.replace.side_effect = write
        with self.assertRaisesRegex(RuntimeError, 'Изменение отменено'):
            self.apply()
        self.assert_transaction(call.abort())
        self.assertEqual(self.replace.call_args_list,
                         [call(self.original, self.updated), call(self.updated, self.original)])
        self.assertEqual(self.raw, self.original)
        self.assertEqual(self.best_interface(IP), self.state.vpn)

    def test_stale_snapshot_never_starts_transaction(self):
        self.raw = encode_sites({'other.test': ['1.1.1.1']})
        with self.assertRaises(RuntimeError):
            self.apply()
        self.pipe.assert_not_called()
        self.replace.assert_not_called()
        self.history.assert_not_called()

    def test_stale_list_at_transaction_entry_never_starts_pipe(self):
        self.raw = encode_sites({'other.test': ['1.1.1.1']})
        with self.assertRaises(RuntimeError):
            s.apply_installed(self.current, self.original, self.draft, {IP}, set())
        self.pipe.assert_not_called()
        self.replace.assert_not_called()
        self.history.assert_not_called()

    def test_protected_address_never_reaches_service(self):
        self.protected.return_value = {IP}
        with self.assertRaisesRegex(RuntimeError, 'DNS'):
            self.apply()
        self.pipe.assert_not_called()
        self.replace.assert_not_called()
        self.history.assert_not_called()
