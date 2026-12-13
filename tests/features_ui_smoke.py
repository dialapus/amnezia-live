import os
import unittest
from unittest.mock import patch
os.environ['QT_QPA_PLATFORM'] = 'offscreen'
from site_ui_smoke import FakeSites, FakeBackend, IsolatedSettings, open_window, QApplication
from ui_smoke import THIRD
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from livecontrols import Switch, icon
import window


class Features(IsolatedSettings):
    def setUp(self):
        super().setUp()
        self.apps = FakeBackend()
        self.sites = FakeSites()
        self.apps._snapshot_base = self.apps._snapshot
        self.apps._snapshot = lambda: dict(self.apps._snapshot_base(), profile='a' * 64)
        self.sites._base = self.sites._read
        self.sites._read = lambda: dict(self.sites._base(), profile='b' * 64)
        self.window = open_window(self.apps, self.sites)
        self.addCleanup(self.window.close)
        self.window._tabs.setCurrentIndex(0)

    def test_picker_stages_and_reset_clears_indicator(self):
        with patch.object(window.processpicker, 'pick_processes', return_value=[THIRD, THIRD]):
            self.window._running_button.click()
        self.assertEqual(self.window._draft.count(THIRD), 1)
        self.assertTrue(self.window._dirty())
        self.assertNotIn(THIRD, self.apps.paths)
        self.assertIn('•', self.window._tabs.tabText(0))
        self.window._reset_button.click()
        self.assertNotIn('•', self.window._tabs.tabText(0))

    def test_hotkey_stages_without_switching_tabs_or_applying(self):
        with patch.object(window.processpicker, 'ActiveAppShortcut') as shortcut:
            self.window._hotkey.click()
            self.window._tabs.setCurrentIndex(1)
            callback = shortcut.call_args.args[1]
            callback(THIRD)
            self.assertIn(THIRD, self.window._draft)
            self.assertNotIn(THIRD, self.apps.paths)
            self.assertEqual(self.window._tabs.currentIndex(), 1)
            self.window.close()
            shortcut.return_value.disable.assert_called_once()

    def test_app_restore_and_journal_cancel(self):
        with patch.object(window.history, 'select', return_value=None) as select:
            self.window._history_button.click()
            select.assert_called_once()
            self.assertFalse(any(call[0] == 'apply' for call in self.apps.calls))
        with patch.object(window.history, 'select', return_value=[THIRD]):
            self.window._history_button.click()
            QApplication.processEvents()
        self.assertEqual(self.apps.paths, [THIRD])
        self.assertFalse(self.window._dirty())

    def test_site_restore_and_no_draft_overwrite(self):
        self.window._tabs.setCurrentIndex(1)
        panel = self.window._site_panel
        panel._entry.setText('pending.test')
        with patch.object(window.history, 'select', return_value={'203.0.113.1': []}) as select:
            self.window._history_button.click()
            select.assert_not_called()
            panel._entry.clear()
            self.window._history_button.click()
            QApplication.processEvents()
            select.assert_called_once()
        self.assertEqual(self.sites.sites, {'203.0.113.1': []})
        self.assertFalse(panel._dirty())
        self.assertFalse(panel.busy)

    def test_update_is_on_demand(self):
        with patch.object(window, 'UpdateCheck') as updates:
            self.assertIsNone(self.window._updates)
            self.window._updates_button.click()
            updates.return_value.start.assert_called_once()
            self.assertFalse(self.window._updates_button.isEnabled())

    def test_dns_badge(self):
        panel = self.window._site_panel
        panel.dns_pending_changed.emit(3)
        self.assertIn('DNS 3', self.window._tabs.tabText(1))
        panel._clear_dns_pending()
        self.assertNotIn('DNS', self.window._tabs.tabText(1))

    def test_switches_preserve_keyboard_and_click_behavior(self):
        switch = self.window._hotkey
        self.assertIsInstance(switch, Switch)
        self.assertIsInstance(self.window._site_panel._dns_watch, Switch)
        with patch.object(window.processpicker, 'ActiveAppShortcut') as shortcut:
            QTest.keyClick(switch, Qt.Key_Space)
            self.assertTrue(switch.isChecked())
            shortcut.return_value.enable.assert_called_once()
            QTest.mouseClick(switch, Qt.LeftButton)
            self.assertFalse(switch.isChecked())
            shortcut.return_value.disable.assert_called_once()
            switch.setDisabled(True)
            QTest.keyClick(switch, Qt.Key_Space)
            self.assertFalse(switch.isChecked())

    def test_scaled_icons_and_small_window(self):
        for symbol in ('shield', 'search', 'apps', 'globe', 'trash', 'history', 'refresh'):
            pixmap = icon(symbol).pixmap(self.window._tabs.iconSize(), 2.0)
            self.assertFalse(pixmap.isNull())
            self.assertEqual(pixmap.width(), 40)
        self.window.resize(self.window.minimumSize())
        for tab, panel in enumerate((self.window, self.window._site_panel)):
            self.window._tabs.setCurrentIndex(tab)
            QApplication.processEvents()
            self.assertGreaterEqual(panel._table.viewport().height(), panel._table.rowHeight(0))
            self.assertTrue(panel._apply_button.isVisible())
            self.assertFalse(panel._apply_button.geometry().intersects(panel._reset_button.geometry()))
            self.assertFalse(self.window.grab().isNull())


if __name__ == '__main__':
    app = QApplication([])
    unittest.main()
