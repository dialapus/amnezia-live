import os
import sys
import unittest
import tempfile
from types import SimpleNamespace
from contextlib import nullcontext
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))
import backend as b
from applist import encode_apps, decode_apps


class LiveTransactions(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.state = SimpleNamespace(profile='a' * 64)
        self.remember = self.enterContext(patch.object(b.history, 'remember'))
        self.old = [r'C:\Example\example.exe']
        self.want = self.old + [r'C:\Apps\other.exe']
        self.raw = encode_apps(self.old)
        self.id = b.revision(self.raw, self.state)
        self.made = 0
        self.calls = []
        self.writes = 0
        self.on_open = lambda: None
        self.on_submit = lambda: None
        self.on_write = lambda: None
        def connection(state):
            self.made += 1
            self.on_open()
            return self
        def submit(paths):
            self.calls.append(paths)
            self.on_submit()
        self.submit = submit
        def replace(expected, change):
            self.writes += 1
            self.on_write()
            if expected != self.raw:
                raise RuntimeError('conflict')
            self.raw = change
        patcher = patch.multiple(b, session=lambda: self.state, Connection=connection,
            read_apps=lambda: (decode_apps(self.raw), self.raw),
            locked=lambda: nullcontext(Path(folder.name)), validate_paths=lambda x: list(x),
            replace_apps=replace)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.backend = b.Backend()

    def go(self):
        return self.backend.apply(self.id, self.want)

    def test_ok(self):
        self.assertEqual(self.go()['paths'], self.want)
        self.assertEqual(self.calls, [self.want])
        self.assertEqual(self.raw, encode_apps(self.want))
        self.remember.assert_called_once()
        self.assertEqual(self.remember.call_args.args[1:], ('apps', encode_apps(self.old), self.state.profile))

    def test_stale_before(self):
        self.state = 'new'
        self.assertRaises(RuntimeError, self.go)
        self.assertFalse(self.calls)

    def test_new_session_during_connect(self):
        self.on_open = lambda: setattr(self, 'state', 'new')
        self.assertRaises(RuntimeError, self.go)
        self.assertFalse(self.calls)

    def test_preflight_failure_never_replays(self):
        def error():
            raise ValueError('bad json')
        self.on_submit = error
        self.assertRaises(ValueError, self.go)
        self.assertEqual(self.made, 1)
        self.assertEqual(self.writes, 0)

    def test_restore_new_session(self):
        def changed():
            if self.made == 2:
                self.state = 'new'
        self.on_open = changed
        self.on_write = lambda: (_ for _ in ()).throw(OSError())
        self.assertRaises(RuntimeError, self.go)
        self.assertEqual(self.calls, [self.want])
        self.assertEqual(self.made, 2)

    def test_external_write_same_value(self):
        self.on_submit = lambda: setattr(self, 'raw', encode_apps(self.want))
        self.assertRaises(RuntimeError, self.go)
        self.assertEqual(self.writes, 0)
        self.assertEqual(self.calls, [self.want])

    def test_rollback(self):
        self.on_write = lambda: (_ for _ in ()).throw(PermissionError())
        self.assertRaises(RuntimeError, self.go)
        self.assertEqual(self.calls, [self.want, self.old])
        self.assertEqual(self.raw, encode_apps(self.old))

    def test_ambiguous_delivery(self):
        def fail_once():
            if self.made == 1:
                raise b.DeliveryUnknown()
        self.on_submit = fail_once
        self.assertRaises(RuntimeError, self.go)
        self.assertEqual(self.calls, [self.want, self.old])
        self.assertEqual(self.writes, 0)


if __name__ == '__main__':
    unittest.main()
