import ctypes
from pathlib import Path
import sys
from threading import Event, Thread, current_thread
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))
import elevation as e
import main as entry


class SessionBoundaryTests(unittest.TestCase):
    def test_different_account_cannot_open_editor_or_read_sites(self):
        with patch.object(sys, 'argv', ['AmneziaLive', '--sites-elevated', 'other']), \
                patch.object(entry, 'user_fingerprint', return_value='self'), \
                patch.object(entry, 'QApplication') as app, patch.object(entry, 'SiteBackend') as backend:
            self.assertEqual(entry.main(), 5)
            app.assert_not_called()
            backend.assert_not_called()

    def test_retry_failed_close_without_skipping_other_permits(self):
        first, other = Mock(), Mock()
        first.close.side_effect = [OSError('busy'), None]
        permits = {'first': first, 'other': other}
        with patch.object(e.time, 'sleep'):
            e.release_permits(permits)
        self.assertEqual(permits, {})
        self.assertEqual(first.close.call_count, 2)
        other.close.assert_called_once_with()


class SiteSessionTests(unittest.TestCase):
    def setUp(self):
        self.admin = self.enterContext(patch.object(ctypes.windll.shell32, 'IsUserAnAdmin', return_value=True))
        self.commit = self.enterContext(patch.object(e, 'commit', return_value=('state', set())))
        self.maintain = self.enterContext(patch.object(e, 'maintain'))
        for name in ('elevate', 'run_worker'):
            fallback = self.enterContext(patch.object(e, name, side_effect=AssertionError(name)))
            self.addCleanup(fallback.assert_not_called)
        self.session = e.SiteSession()

    def test_two_active_edits_keep_independent_permits_and_finish_waits(self):
        ip = '1.2.3.4'
        states = ('first', 'second')
        started = {state: Event() for state in states}
        release = {state: Event() for state in states}
        first_closed = Event()
        permits = {'first': Mock(), 'second': Mock()}
        permits['first'].close.side_effect = first_closed.set
        maintenance_threads = {}
        draft = {'example.test': [ip]}

        def commit(expected, new, operation_permits):
            self.assertEqual(new, draft)
            self.assertEqual(operation_permits, {})
            operation_permits[ip] = permits[expected]
            return expected, {ip}

        def maintain(state, active, operation_permits):
            maintenance_threads[state] = current_thread()
            started[state].set()
            release[state].wait(5)

        finishing = Event()
        finished = Event()

        def finish_session():
            finishing.set()
            self.session.finish()
            finished.set()

        finisher = Thread(target=finish_session, daemon=True)
        self.commit.side_effect = commit
        self.maintain.side_effect = maintain
        try:
            for state in states:
                self.session.apply(state, draft)
                self.assertTrue(started[state].wait(2), f'Maintenance did not start for {state}')
                self.assertIsNot(maintenance_threads[state], current_thread())

            self.assertEqual(self.commit.call_count, 2)
            self.assertEqual(self.maintain.call_count, 2)
            first, second = (call.args[2] for call in self.commit.call_args_list)
            self.assertIsNot(first, second)
            for state, operation_permits, call in zip(states, (first, second), self.maintain.call_args_list):
                self.assertEqual(call.args[:2], (state, {ip}))
                self.assertIs(call.args[2], operation_permits)
                self.assertIs(operation_permits[ip], permits[state])
                permits[state].close.assert_not_called()

            finisher.start()
            self.assertTrue(finishing.wait(2))
            self.assertFalse(finished.wait(0.1))
            release['first'].set()
            self.assertTrue(first_closed.wait(2))
            permits['second'].close.assert_not_called()
            self.assertFalse(finished.wait(0.1))
        finally:
            for event in release.values():
                event.set()
            for thread in tuple(maintenance_threads.values()):
                if thread is not current_thread():
                    thread.join(2)
            if finisher.ident is not None:
                finisher.join(2)

        self.assertTrue(finished.is_set())
        for permit in permits.values():
            permit.close.assert_called_once_with()

    def test_without_active_routes_closes_permits_without_maintenance(self):
        permit = Mock()

        def commit(expected, draft, permits):
            permits['1.2.3.4'] = permit
            return 'state', set()

        self.commit.side_effect = commit
        self.session.apply('revision', {})
        self.session.finish()
        self.maintain.assert_not_called()
        permit.close.assert_called_once_with()

    def test_refuses_unprivileged_apply(self):
        self.admin.return_value = False
        with self.assertRaises(RuntimeError):
            self.session.apply('revision', {})
        self.commit.assert_not_called()
        self.maintain.assert_not_called()

    def test_refuses_apply_after_finish(self):
        self.session.finish()
        with self.assertRaises(RuntimeError):
            self.session.apply('revision', {})
        self.commit.assert_not_called()
        self.maintain.assert_not_called()

    def test_commit_failure_propagates_without_maintenance(self):
        error = e.Incomplete('operation could not be confirmed')
        self.commit.side_effect = error
        with self.assertRaises(e.Incomplete) as raised:
            self.session.apply('revision', {})
        self.assertIs(raised.exception, error)
        self.session.finish()
        self.commit.assert_called_once_with('revision', {}, {})
        self.maintain.assert_not_called()
