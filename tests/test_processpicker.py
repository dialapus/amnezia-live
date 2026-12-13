import ctypes
from ctypes import wintypes
from pathlib import Path
import stat
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from PySide6.QtCore import QCoreApplication, QEvent
from PySide6.QtWidgets import QApplication, QDialog, QWidget


sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))
import applist
import processpicker


_BROWSER = r'C:\Apps\Browser.exe'
_EDITOR = r'D:\Tools\Редактор.exe'
_OWN_EXE = r'C:\Apps\AmneziaLive.exe'


class RunningAppsTests(unittest.TestCase):
    def test_enumeration_uses_executable_metadata_and_filters_paths(self):
        paths = {
            1: _BROWSER,
            2: _BROWSER.lower(),
            3: _EDITOR,
            4: None,  # Denied or exited.
            5: _OWN_EXE.lower(),
            6: r'Z:\Remote\App.exe',
            7: r'\\Server\Share\App.exe',
            8: r'C:\Windows\System32\notepad.exe',
            9: r'C:\Apps\..\App.exe',
            10: r'C:\Link\App.exe',
        }
        processes = [SimpleNamespace(info={'pid': pid}) for pid in (*paths, 300)]
        with (
            patch.object(processpicker.psutil, 'process_iter', return_value=processes) as iterate,
            patch.object(processpicker, '_process_image_path', side_effect=paths.__getitem__),
            patch.object(processpicker.os, 'getpid', return_value=300),
            patch.object(processpicker.sys, 'executable', _OWN_EXE),
            patch.object(applist, '_system_windows_directory', return_value=r'c:\windows'),
            patch.object(applist._kernel32, 'GetDriveTypeW', side_effect=lambda root: 4 if root.startswith('Z:') else 3),
            patch.object(applist._kernel32, 'GetVolumeInformationW', side_effect=self._ntfs),
            patch.object(applist._kernel32, 'GetFileAttributesW', side_effect=self._attributes),
            patch.object(applist.os, 'lstat', return_value=SimpleNamespace(st_mode=stat.S_IFREG)),
            patch.object(applist.os.path, 'realpath', side_effect=lambda path, **_: path),
        ):
            self.assertEqual(processpicker._running_apps(), [('Browser.exe', _BROWSER), ('Редактор.exe', _EDITOR)])
            iterate.assert_called_once_with(['pid'])

    def test_foreground_path_reads_image_and_closes_handle_on_success_or_failure(self):
        def window_pid(_window, pid):
            ctypes.cast(pid, ctypes.POINTER(wintypes.DWORD)).contents.value = 35
            return 55

        def image_path(_handle, _flags, path, _size):
            path.value = _BROWSER
            return True

        with (
            patch.object(processpicker._user32, 'GetForegroundWindow', return_value=123),
            patch.object(processpicker._user32, 'GetWindowThreadProcessId', side_effect=window_pid),
            patch.object(processpicker._kernel32, 'OpenProcess', return_value=456) as open_process,
            patch.object(processpicker._kernel32, 'QueryFullProcessImageNameW', side_effect=image_path) as query,
            patch.object(processpicker._kernel32, 'CloseHandle', return_value=True) as close,
            patch.object(processpicker.os, 'getpid', return_value=987),
            patch.object(processpicker, 'validate_paths', return_value=[_BROWSER]) as validate,
        ):
            self.assertEqual(processpicker._foreground_path(), _BROWSER)
            open_process.assert_called_once_with(0x1000, False, 35)
            validate.assert_called_once_with([_BROWSER])
            close.assert_called_once_with(456)
            query.side_effect = None
            query.return_value = False
            self.assertIsNone(processpicker._foreground_path())
            self.assertEqual(close.call_count, 2)
            open_process.return_value = 0
            self.assertIsNone(processpicker._foreground_path())
            self.assertEqual(close.call_count, 2)

    @staticmethod
    def _ntfs(_root, _name, _name_len, _serial, _component, _flags, filesystem, _filesystem_len):
        filesystem.value = 'NTFS'
        return True

    @staticmethod
    def _attributes(path):
        return stat.FILE_ATTRIBUTE_REPARSE_POINT if path == r'C:\Link' else 0


class QtTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_picker_search_multiselect_refresh_and_accept(self):
        apps = [('Browser', _BROWSER), ('Редактор', _EDITOR)]
        with patch.object(processpicker, '_running_apps', return_value=apps) as running:
            dialog = processpicker._ProcessPicker(None)
            self.addCleanup(dialog.deleteLater)
            self.assertFalse(dialog._add.isEnabled())
            dialog._table.item(0, 0).setSelected(True)
            dialog._table.item(0, 1).setSelected(True)
            dialog._table.item(1, 0).setSelected(True)
            dialog._table.item(1, 1).setSelected(True)
            dialog._search.setText('РЕДАКТОР')
            self.assertTrue(dialog._table.isRowHidden(0))
            self.assertEqual(dialog._selected_paths(), [_EDITOR])
            dialog._search.setText(r'd:\tools')
            self.assertFalse(dialog._table.isRowHidden(1))
            dialog._search.setText('missing')
            self.assertFalse(dialog._add.isEnabled())
            self.assertIs(dialog._list.currentWidget(), dialog._empty)
            dialog._search.clear()
            for row in range(2):
                for column in range(2):
                    dialog._table.item(row, column).setSelected(True)
            dialog._refresh()
            self.assertEqual(running.call_count, 2)
            dialog.accept()
            self.assertEqual(dialog.result(), QDialog.DialogCode.Accepted)
            self.assertEqual(dialog.paths, [_BROWSER, _EDITOR])

    def test_double_click_and_cancel(self):
        with patch.object(processpicker, '_running_apps', return_value=[('Browser', _BROWSER)]):
            dialog = processpicker._ProcessPicker(None)
            self.addCleanup(dialog.deleteLater)
            dialog._table.cellDoubleClicked.emit(0, 0)
            self.assertEqual(dialog.result(), QDialog.DialogCode.Accepted)
            self.assertEqual(dialog.paths, [_BROWSER])
            with patch.object(processpicker._ProcessPicker, 'exec', return_value=QDialog.DialogCode.Rejected):
                self.assertEqual(processpicker.pick_processes(None), [])

    def test_shortcut_is_opt_in_and_only_handles_its_own_message(self):
        parent = QWidget()
        callback = Mock()
        shortcut = processpicker.ActiveAppShortcut(parent, callback)
        unregister = self.enterContext(patch.object(processpicker._user32, 'UnregisterHotKey', return_value=True))
        self.addCleanup(shortcut.disable)
        with (
            patch.object(parent, 'winId', return_value=123),
            patch.object(processpicker._user32, 'RegisterHotKey', return_value=True) as register,
            patch.object(processpicker, '_foreground_path', return_value=_EDITOR) as foreground,
        ):
            register.assert_not_called()
            shortcut.enable()
            shortcut.enable()
            register.assert_called_once_with(123, 1, 0x4003, 0x77)
            message = wintypes.MSG(hWnd=456, message=0x0312, wParam=1)
            self.assertEqual(shortcut.nativeEventFilter(b'windows_generic_MSG', ctypes.addressof(message)), (False, 0))
            foreground.assert_not_called()
            message.hWnd = 123
            self.assertEqual(shortcut.nativeEventFilter(b'windows_generic_MSG', ctypes.addressof(message)), (True, 0))
            callback.assert_called_once_with(_EDITOR)
            foreground.return_value = None
            self.assertEqual(shortcut.nativeEventFilter(b'windows_dispatcher_MSG', ctypes.addressof(message)), (True, 0))
            callback.assert_called_once_with(_EDITOR)
            shortcut.disable()
            shortcut.disable()
            unregister.assert_called_once_with(123, 1)
            self.assertEqual(shortcut.nativeEventFilter(b'windows_generic_MSG', ctypes.addressof(message)), (False, 0))

    def test_registration_conflict_and_window_destruction(self):
        parent = QWidget()
        shortcut = processpicker.ActiveAppShortcut(parent, Mock())
        unregister = self.enterContext(patch.object(processpicker._user32, 'UnregisterHotKey', return_value=True))
        self.addCleanup(shortcut.disable)
        with (
            patch.object(parent, 'winId', return_value=123),
            patch.object(processpicker._user32, 'RegisterHotKey', side_effect=[False, True]),
        ):
            with self.assertRaisesRegex(RuntimeError, r'Ctrl\+Alt\+F8'):
                shortcut.enable()
            shortcut.disable()
            unregister.assert_not_called()
            shortcut.enable()
            parent.deleteLater()
            QCoreApplication.sendPostedEvents(parent, QEvent.Type.DeferredDelete)
            unregister.assert_called_once_with(123, 1)


if __name__ == '__main__':
    unittest.main()
