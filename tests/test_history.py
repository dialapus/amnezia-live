import _winapi
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
from PySide6.QtCore import Qt, QTimer
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QDialog, QListWidget, QPlainTextEdit, QPushButton

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))
import history
from applist import encode_apps
from sitelist import encode_sites


_PROFILE = 'a' * 64
_OTHER_PROFILE = 'b' * 64
_APP = r'C:\Local\Тест.exe'
_NOW = 1_800_000_000_000_000_000


class HistoryTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)

    def path(self, kind='sites', profile=_PROFILE):
        return history._history_file(self.root, kind, profile)[0]

    def read(self, kind='sites', profile=_PROFILE):
        path, context = history._history_file(self.root, kind, profile)
        with history.pinned_directory(self.root):
            return history._load(path, context, kind)

    def remember(self, value, kind='sites', profile=_PROFILE):
        raw = encode_sites(value) if kind == 'sites' else encode_apps(value)
        history.remember(self.root, kind, raw, profile)

    def test_retention_deduplication_and_isolation(self):
        with patch.object(history.time, 'time_ns', return_value=_NOW):
            for i in range(22):
                self.remember({f'{i}.test': []})
            path = self.path()
            original = path.read_bytes()
            self.remember({'21.test': []})
            self.assertEqual(path.read_bytes(), original)
            self.remember({'other.test': []}, profile=_OTHER_PROFILE)
            self.remember([_APP], 'apps')

        entries = self.read()
        self.assertEqual([entry.value for entry in entries], [{f'{i}.test': []} for i in range(2, 22)])
        self.assertEqual(entries[-1].milliseconds, _NOW // 1_000_000)
        self.assertEqual(self.read(profile=_OTHER_PROFILE)[0].value, {'other.test': []})
        self.assertEqual(self.read('apps')[0].value, [_APP])
        self.assertNotIn(encode_apps([_APP]), self.path('apps').read_bytes())
        self.assertNotIn('other.test'.encode('utf-16-le'), self.path(profile=_OTHER_PROFILE).read_bytes())

    def test_same_content_can_recur_after_another_snapshot(self):
        for value in ({}, {'intermediate.test': []}, {}):
            self.remember(value)
        self.assertEqual([entry.value for entry in self.read()], [{}, {'intermediate.test': []}, {}])

    def test_legacy_restore_matches_only_the_same_profile_and_whole_snapshot(self):
        data = {'one.example': '1.1.1.1', 'empty.example': []}
        self.remember(data)
        with patch.object(history, 'directory', return_value=self.root):
            self.assertTrue(history.contains_sites(data, _PROFILE))
            self.assertFalse(history.contains_sites(data, _OTHER_PROFILE))
            self.assertFalse(history.contains_sites({'empty.example': []}, _PROFILE))

    def test_refuses_copied_or_foreign_history(self):
        self.remember({'test.example': ['192.0.2.5']})
        encrypted = self.path().read_bytes()
        other = self.path(profile=_OTHER_PROFILE)
        other.write_bytes(encrypted)
        with self.assertRaises(RuntimeError):
            self.remember({}, profile=_OTHER_PROFILE)
        self.assertEqual(other.read_bytes(), encrypted)

        self.path().write_bytes(b'foreign contents')
        with self.assertRaises(RuntimeError):
            self.remember({})
        self.assertEqual(self.path().read_bytes(), b'foreign contents')

    def test_invalid_inputs_create_no_files(self):
        with self.assertRaises(ValueError):
            self.remember({}, profile=r'..\another-user')
        with self.assertRaises(RuntimeError):
            history.remember(self.root, 'sites', b'wrong data', _PROFILE)
        self.assertEqual(list(self.root.iterdir()), [])

    def test_refuses_hard_links(self):
        original = self.root / 'foreign.bin'
        original.write_bytes(b'untouched')
        os.link(original, self.path())
        with self.assertRaisesRegex(RuntimeError, 'небезопасному пути'):
            self.remember({})
        self.assertEqual(original.read_bytes(), b'untouched')

    def test_pins_directory_against_rename_until_closed(self):
        original = self.root / 'original'
        original.mkdir()
        target = self.root / 'target'
        with history.pinned_directory(original):
            with self.assertRaises(PermissionError):
                original.rename(target)
        original.rename(target)
        self.assertTrue(target.is_dir())

    def test_creates_known_directory_and_writes_under_nested_backend_pin(self):
        with patch.object(history, '_local_appdata', return_value=self.root):
            path = history.directory()
            self.assertFalse(path.exists())
            self.assertEqual(history.directory(create=True), path)
        with history.pinned_directory(path):
            history.remember(path, 'sites', encode_sites({}), _PROFILE)
            history.remember(path, 'sites', encode_sites({'next.test': []}), _PROFILE)
        self.assertEqual(list(path.glob('history-*.tmp')), [])
        self.assertEqual(len(list(path.glob('history-*.bin'))), 1)

    def test_refuses_junction_in_ancestor_or_destination(self):
        original = self.root / 'real'
        original.mkdir()
        nested = original / 'nested'
        nested.mkdir()
        junction = self.root / 'junction'
        _winapi.CreateJunction(str(original), str(junction))
        self.addCleanup(junction.rmdir)
        with self.assertRaisesRegex(RuntimeError, 'небезопасному пути'):
            history.remember(junction / 'nested', 'sites', encode_sites({}), _PROFILE)
        self.assertEqual(list(nested.iterdir()), [])

        link = self.path()
        _winapi.CreateJunction(str(original), str(link))
        self.addCleanup(link.rmdir)
        with self.assertRaisesRegex(RuntimeError, 'небезопасному пути'):
            self.remember({})
        self.assertEqual(list(original.iterdir()), [nested])

    def test_failed_atomic_replace_keeps_existing_history(self):
        self.remember({})
        original = self.path().read_bytes()
        set_info = history._set_info

        def fail_rename(handle, kind, buffer, size):
            return False if kind == 3 else set_info(handle, kind, buffer, size)

        with patch.object(history, '_set_info', side_effect=fail_rename):
            with self.assertRaisesRegex(RuntimeError, 'Не удалось обновить файл истории'):
                self.remember({'next.test': []})
        self.assertEqual(self.path().read_bytes(), original)
        self.assertEqual(list(self.root.iterdir()), [self.path()])

    def select(self, kind, current, inspect, profile=_PROFILE):
        outcome = []

        def interact():
            dialog = QApplication.activeModalWidget()
            try:
                self.assertIsInstance(dialog, QDialog)
                inspect(dialog)
            except BaseException as exc:
                outcome.append(exc)
            finally:
                if dialog and dialog.isVisible():
                    dialog.reject()

        with patch.object(history, 'directory', return_value=self.root):
            QTimer.singleShot(0, interact)
            value = history.select(None, kind, current, profile)
            if outcome:
                raise outcome[0]
            return value

    def test_site_dialog_explicit_restore_and_precise_dns_preview(self):
        early = {'old-only.test': ['192.0.2.3']}
        latest = {'same.test': ['192.0.2.2'], 'added.test': ['192.0.2.4']}
        current = {'same.test': ['192.0.2.1'], 'removed.test': ['192.0.2.5']}
        with patch.object(history.time, 'time_ns', side_effect=[_NOW, _NOW + 1_000_000_000]):
            self.remember(early)
            self.remember(latest)
        original = self.path().read_bytes()

        def confirm(dialog):
            snapshots = dialog.findChild(QListWidget)
            self.assertEqual(snapshots.count(), 2)
            self.assertIn('Записей  2', snapshots.item(0).text())
            self.assertIn('Записей  1', snapshots.item(1).text())
            preview = dialog.findChild(QPlainTextEdit)
            self.assertIn('Сейчас  192.0.2.1', preview.toPlainText())
            self.assertIn('Из снимка  192.0.2.2', preview.toPlainText())
            self.assertIn('added.test', preview.toPlainText())
            self.assertIn('removed.test', preview.toPlainText())
            QTest.keyClick(snapshots, Qt.Key.Key_Return)
            self.assertTrue(dialog.isVisible())
            snapshots.setCurrentRow(1)
            self.assertIn('old-only.test', preview.toPlainText())
            dialog.findChild(QPushButton, 'primary').click()

        self.assertEqual(self.select('sites', current, confirm), early)
        self.assertEqual(self.path().read_bytes(), original)

    def test_empty_or_unchanged_dialog_disables_restore(self):
        self.remember([_APP], 'apps')

        def inspect(dialog):
            self.assertFalse(dialog.findChild(QPushButton, 'primary').isEnabled())

        self.assertIsNone(self.select('apps', [_APP], inspect))
        self.assertIsNone(self.select('apps', [_APP], inspect, profile=_OTHER_PROFILE))
        self.assertFalse(self.path('apps', _OTHER_PROFILE).exists())

    def test_app_reorder_preview_and_close(self):
        other = r'C:\Local\Other.exe'
        self.remember([other, _APP], 'apps')

        def inspect(dialog):
            preview = dialog.findChild(QPlainTextEdit).toPlainText()
            self.assertIn('Порядок приложений из снимка', preview)
            self.assertLess(preview.index(other), preview.index(_APP))

        self.assertIsNone(self.select('apps', [_APP, other], inspect))


if __name__ == '__main__':
    unittest.main()
