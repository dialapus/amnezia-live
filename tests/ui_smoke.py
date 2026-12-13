import sys
import unittest
from pathlib import Path
from unittest.mock import patch

from PySide6.QtCore import QThread
from PySide6.QtWidgets import QApplication, QFileDialog


WORK = Path(__file__).resolve().parent
sys.dont_write_bytecode = True
sys.path.insert(0, str(WORK.parent / "src"))

from window import MAX_APPS, MAX_PATH_LENGTH, MainWindow, _executable_path


FIRST = r"C:\Program Files\Folio Browser\folio.exe"
SECOND = r"D:\Applications\Studio Notes\notes.exe"
THIRD = r"C:\Tools\Photo Viewer\viewer.exe"


class FakeBackend:
    def __init__(self):
        self.paths = [FIRST, SECOND]
        self.revision = "test-1"
        self.online = True
        self.can_apply = True
        self.message = "Служба AmneziaVPN доступна."
        self.calls = []
        self.error = None
        self.on_apply = None

    def _snapshot(self):
        assert QThread.currentThread() == QApplication.instance().thread()
        return dict(paths=list(self.paths), revision=self.revision, online=self.online,
                    can_apply=self.can_apply, message=self.message)

    def snapshot(self):
        self.calls.append(("snapshot",))
        return self._snapshot()

    def apply(self, revision, paths):
        self.calls.append(("apply", revision, paths))
        assert revision == self.revision
        if self.on_apply:
            self.on_apply()
        if self.error:
            raise ValueError(self.error)
        self.paths = list(paths)
        self.revision = "test-applied"
        self.message = "Служба приняла новый список."
        return self._snapshot()


class WindowSmoke(unittest.TestCase):
    def setUp(self):
        self.backend = FakeBackend()
        self.window = MainWindow(self.backend)
        self.addCleanup(self.window.close)
        self.window.show()
        QApplication.processEvents()

    def choose(self, *paths):
        with patch.object(QFileDialog, "getOpenFileNames", return_value=(list(paths), "")) as dialog:
            self.window._add_button.click()
        dialog.assert_called_once_with(self.window, "Выбрать приложения", "", "Приложения (*.exe)")

    def test_open_add_remove_and_cancel_use_only_snapshot(self):
        window = self.window
        self.assertEqual(self.backend.calls, [("snapshot",)])
        self.assertTrue(window._apply_button.isEnabled())
        self.assertEqual(window._apply_button.text(), "Применить повторно")
        self.assertIn("После переподключения", window._status.text())
        self.choose(r"c:/PROGRAM FILES/Folio Browser/Folio.EXE", r"C:\Tools\Readme.txt", THIRD)
        self.assertEqual(window._draft, [FIRST, SECOND, THIRD])
        self.assertIn("уже есть", window._status.text())
        self.assertIn("расширением .exe", window._status.text())
        self.assertEqual(window._table.item(2, 0).text(), "viewer.exe")
        self.assertEqual(window._table.item(2, 1).toolTip(), THIRD)
        window._remove_button.click()
        self.assertEqual(window._draft, [FIRST, SECOND])
        self.assertEqual(window._apply_button.text(), "Применить повторно")
        self.choose(THIRD)
        window._reset_button.click()
        self.assertEqual(window._draft, [FIRST, SECOND])
        self.assertEqual(self.backend.calls, [("snapshot",)])

    def test_update_apply_state_and_reentrant_call(self):
        window = self.window
        self.choose(THIRD)

        def while_applying():
            self.assertTrue(window._busy)
            self.assertTrue(window._progress.isVisible())
            self.assertFalse(window._add_button.isEnabled())
            self.assertFalse(window._apply_button.isEnabled())
            self.assertFalse(window.close())
            window._apply()
            window._refresh()

        self.backend.on_apply = while_applying
        window._apply_button.click()
        window._apply_button.click()
        QApplication.processEvents()
        self.assertEqual(self.backend.calls, [("snapshot",), ("apply", "test-1", [FIRST, SECOND, THIRD])])
        self.assertIn(self.backend.message, window._status.text())
        self.assertEqual(window._apply_button.text(), "Применить повторно")
        self.assertFalse(window._progress.isVisible())

    def test_reapply_unchanged_paths_requires_button_click(self):
        window = self.window
        self.assertEqual(self.backend.calls, [("snapshot",)])
        window._apply_button.click()
        QApplication.processEvents()
        self.assertEqual(self.backend.calls, [("snapshot",), ("apply", "test-1", [FIRST, SECOND])])

    def test_empty_draft_and_conflicting_revision(self):
        window = self.window
        window._table.selectAll()
        window._remove_button.click()
        self.assertFalse(window._apply_button.isEnabled())
        self.assertTrue(window._reset_button.isEnabled())
        self.assertIn("не может быть пустым", window._status.text())
        self.backend.paths = [THIRD]
        self.backend.revision = "test-external"
        window._refresh_button.click()
        QApplication.processEvents()
        self.assertEqual(window._draft, [])
        self.assertIn("изменился", window._status.text())
        self.assertFalse(window._apply_button.isEnabled())
        window._reset_button.click()
        self.assertEqual(window._draft, [THIRD])
        self.assertEqual(window._draft_revision, "test-external")

    def test_offline_refresh_preserves_draft_and_apply_error_preserves_draft(self):
        window = self.window
        self.choose(THIRD)
        self.backend.online = False
        self.backend.can_apply = False
        self.backend.message = "Подключите VPN."
        window._refresh_button.click()
        QApplication.processEvents()
        self.assertEqual(window._draft, [FIRST, SECOND, THIRD])
        self.assertEqual(window._connection.text(), "VPN не подтверждён")
        self.assertIn(self.backend.message, window._status.text())
        self.assertFalse(window._apply_button.isEnabled())
        self.backend.online = True
        self.backend.can_apply = True
        window._refresh_button.click()
        QApplication.processEvents()
        self.backend.error = "Служба отклонила список."
        window._apply_button.click()
        QApplication.processEvents()
        self.assertEqual(window._draft, [FIRST, SECOND, THIRD])
        self.assertEqual(window._status.text(), self.backend.error)
        self.assertTrue(window._apply_button.isEnabled())

    def test_path_validation_and_count_limits(self):
        with patch.dict("os.environ", {"SystemRoot": r"C:\Windows"}):
            self.choose(r"C:\WINDOWS\notepad.exe", r"\\test\share\app.exe", r"\\?\C:\Tools\x.exe")
        self.assertEqual(self.window._draft, [FIRST, SECOND])
        self.assertIn("системной папки", self.window._status.text())
        base = "C:\\" + "a" * (MAX_PATH_LENGTH - len("C:\\.exe"))
        self.assertEqual(_executable_path(base + ".exe"), base + ".exe")
        self.choose(base + "a.exe")
        self.assertIn(str(MAX_PATH_LENGTH), self.window._status.text())
        self.choose(*(fr"C:\Test\app-{number}.exe" for number in range(MAX_APPS)))
        self.assertEqual(len(self.window._draft), MAX_APPS)
        self.assertFalse(self.window._add_button.isEnabled())
        self.assertIn(str(MAX_APPS), self.window._status.text())


def render_preview():
    backend = FakeBackend()
    window = MainWindow(backend)
    window.show()
    QApplication.processEvents()
    with patch.object(QFileDialog, "getOpenFileNames", return_value=([THIRD], "")):
        window._add_button.click()
    QApplication.processEvents()
    assert window.grab().save(str(WORK / "ui_preview.png"))
    window.close()


if __name__ == "__main__":
    app = QApplication([])
    from PySide6.QtGui import QFontDatabase
    for family in ['segoeui', 'segoeuib', 'seguisb']:
        QFontDatabase.addApplicationFont('C:/Windows/Fonts/' + family + '.ttf')
    app.setStyle("Fusion")
    result = unittest.main(exit=False).result
    if result.wasSuccessful():
        render_preview()
    raise SystemExit(not result.wasSuccessful())
