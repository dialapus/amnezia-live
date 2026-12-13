from copy import deepcopy
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from time import monotonic
import unittest
from unittest.mock import patch

os.environ["QT_QPA_PLATFORM"] = "offscreen"

from PySide6.QtCore import QSettings, QThread, Qt
from PySide6.QtGui import QFontDatabase
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QFileDialog, QLabel, QListWidget, QPlainTextEdit, QPushButton, QTabWidget

from ui_smoke import FakeBackend, MainWindow, WORK
from window import SiteSessionWindow


EXAMPLE = {
    "archive.example": ["192.0.2.21", "192.0.2.22", "198.51.100.86"],
    "status.example": ["192.0.2.21", "192.0.2.100"],
    "203.0.113.12": "",
    "198.51.100.0/24": "",
}


class FakeSites:
    def __init__(self, sites=None):
        self.sites = deepcopy(EXAMPLE if sites is None else sites)
        self.revision = "site-1"
        self.online = True
        self.can_apply = True
        self.message = "Исключения из настроек AmneziaVPN."
        self.calls = []
        self.resolve_calls = []
        self.error = None
        self.on_apply = None
        self.resolve_wait = None
        self.routes = {
            "archive.example": ("ok", "Напрямую", "192.0.2.21: основной адаптер"),
            "status.example": ("error", "Часть через VPN", "192.0.2.21: основной адаптер\n192.0.2.100: VPN"),
            "203.0.113.12": ("ok", "Напрямую", "203.0.113.12: основной адаптер"),
        }
        self.route_calls = []

    def _read(self):
        return dict(sites=deepcopy(self.sites), revision=self.revision, online=self.online,
                    can_apply=self.can_apply, message=self.message, routes=deepcopy(self.routes))

    def route_status(self, mapping):
        self.route_calls.append(deepcopy(mapping))
        return deepcopy(self.routes)

    def snapshot(self):
        assert QThread.currentThread() == QApplication.instance().thread()
        self.calls.append(("snapshot",))
        return self._read()

    def resolve(self, text):
        assert QThread.currentThread() != QApplication.instance().thread()
        self.resolve_calls.append(text)
        if self.resolve_wait is not None and not self.resolve_wait.wait(3):
            raise RuntimeError("Fake DNS request timed out")
        if text == "https://new.example/path":
            return "new.example", ["192.0.2.81", "203.0.113.15"]
        if text == "archive.example":
            return "archive.example", ["192.0.2.28", "203.0.113.15"]
        if text == "192.0.2.10":
            return "192.0.2.10", []
        raise ValueError("Нужен домен или отдельный IPv4-адрес.")

    def apply(self, revision, sites):
        assert QThread.currentThread() == QApplication.instance().thread()
        self.calls.append(("apply", revision, sites))
        if revision != self.revision:
            raise RuntimeError("Список изменился. Обновите данные.")
        if self.on_apply:
            self.on_apply()
        if self.error:
            raise RuntimeError(self.error)
        self.sites = deepcopy(sites)
        self.revision = "site-applied"
        self.message = "Служба приняла список."
        return self._read()


def open_window(apps, sites, open_session=None):
    window = MainWindow(apps, sites=sites, open_session=open_session)
    window.show()
    QApplication.processEvents()
    window._tabs.setCurrentIndex(1)
    QApplication.processEvents()
    return window


class IsolatedSettings(unittest.TestCase):
    def setUp(self):
        directory = self.enterContext(TemporaryDirectory())
        self.settings = QSettings(str(Path(directory) / "settings.ini"), QSettings.Format.IniFormat)
        self.enterContext(patch("sitepanel.QSettings", return_value=self.settings))


class SiteSmoke(IsolatedSettings):
    def setUp(self):
        super().setUp()
        self.apps = FakeBackend()
        self.sites = FakeSites()
        self.window = open_window(self.apps, self.sites)
        self.addCleanup(self.window.close)
        self.panel = self.window._site_panel

    def wait_for_resolution(self):
        deadline = monotonic() + 4
        while self.panel.busy and monotonic() < deadline:
            QTest.qWait(10)
        self.assertFalse(self.panel.busy)

    def add(self, text):
        self.panel._entry.setText(text)
        QTest.keyClick(self.panel._entry, Qt.Key.Key_Return)
        self.wait_for_resolution()

    def wait_for_dns(self):
        deadline = monotonic() + 4
        while self.panel._dns_scan is not None and monotonic() < deadline:
            QTest.qWait(10)
        self.assertIsNone(self.panel._dns_scan)

    def stage_review(self):
        dialog = self.panel._dns_dialog
        self.assertIsNotNone(dialog)
        domains = dialog.findChild(QListWidget)
        domains.item(0).setCheckState(Qt.CheckState.Checked)
        button = next(button for button in dialog.findChildren(QPushButton) if button.text() == "В черновик")
        button.click()
        QApplication.processEvents()

    def test_search_addresses_and_protected_network(self):
        panel = self.panel
        self.assertEqual(self.window._tabs.tabText(0), "Приложения")
        self.assertEqual(self.window._tabs.tabText(1), "Сайты и IP")
        self.assertEqual(self.apps.calls, [("snapshot",)])
        self.assertEqual(self.sites.calls, [("snapshot",)])
        self.assertFalse(panel._apply_button.isEnabled())
        panel._search.setText("192.0.2.21")
        self.assertEqual([panel._table.item(row, 0).text() for row in range(panel._table.rowCount())],
                         ["archive.example", "status.example"])
        self.assertEqual(panel._table.item(0, 2).toolTip(), "192.0.2.21\n192.0.2.22\n198.51.100.86")
        self.assertEqual(panel._table.item(0, 3).text(), "Напрямую")
        self.assertIn("основной адаптер", panel._table.item(0, 3).toolTip())
        self.assertEqual(panel._table.item(1, 3).text(), "Часть через VPN")
        self.assertNotEqual(panel._table.item(0, 3).icon().cacheKey(), panel._table.item(1, 3).icon().cacheKey())
        panel._search.setText("198.51.100.0/24")
        self.assertEqual(panel._table.item(0, 1).text(), "Подсеть")
        self.assertEqual(panel._table.item(0, 3).text(), "Не подтверждён")
        panel._table.selectRow(0)
        self.assertFalse(panel._remove_button.isEnabled())
        panel._search.setText("unknown.example")
        self.assertEqual(panel._empty.text(), "Совпадений нет.")

    def test_explicit_apply_and_resolution_does_not_block_ui(self):
        panel = self.panel
        release = Event()
        self.sites.resolve_wait = release
        panel._entry.setText(" https://new.example/path ")
        panel._add_button.click()
        try:
            QApplication.processEvents()
            self.assertTrue(panel.busy)
            self.assertTrue(panel._progress.isVisible())
            self.assertFalse(self.window._tabs.isTabEnabled(0))
            self.assertFalse(self.window.close())
            self.window._refresh()
            self.assertEqual(self.apps.calls, [("snapshot",)])
            self.assertEqual(self.sites.calls, [("snapshot",)])
        finally:
            release.set()
            self.wait_for_resolution()

        self.assertEqual(self.sites.resolve_calls, ["https://new.example/path"])
        self.assertTrue(self.window._tabs.isTabEnabled(0))
        self.assertTrue(panel._apply_button.isEnabled())
        self.add("192.0.2.10")
        self.add("archive.example")
        self.assertEqual(panel._draft["archive.example"], EXAMPLE["archive.example"])
        panel._dns_dialog.reject()
        self.assertEqual(panel._draft["archive.example"], EXAMPLE["archive.example"])
        self.add("archive.example")
        self.stage_review()
        wanted = {**EXAMPLE, "new.example": ["192.0.2.81", "203.0.113.15"],
                  "192.0.2.10": [], "archive.example": ["192.0.2.28", "203.0.113.15"]}
        self.assertEqual(panel._draft, wanted)

        def during_apply():
            self.assertFalse(self.window._tabs.isTabEnabled(0))
            self.assertFalse(self.window.close())
            panel._apply()

        self.sites.on_apply = during_apply
        panel._apply_button.click()
        QApplication.processEvents()
        self.assertEqual(self.sites.calls, [("snapshot",), ("snapshot",), ("apply", "site-1", wanted)])
        self.assertFalse(panel._apply_button.isEnabled())
        self.assertIn("служба", panel._status.text().lower())

    def test_live_route_refresh_preserves_search_and_selection(self):
        panel = self.panel
        panel._search.setText("archive")
        panel._table.selectRow(0)
        self.sites.routes["archive.example"] = ("error", "Через VPN", "Изменился интерфейс")
        panel._refresh_routes()
        self.assertEqual(panel._search.text(), "archive")
        self.assertEqual(panel._selected_keys(), ["archive.example"])
        self.assertEqual(panel._table.item(0, 3).text(), "Через VPN")
        self.assertEqual(panel._table.item(0, 3).toolTip(), "Изменился интерфейс")
        self.window._tabs.setCurrentIndex(0)
        panel._refresh_routes()
        self.assertEqual(self.sites.route_calls, [EXAMPLE])
        self.window._tabs.setCurrentIndex(1)
        self.add("192.0.2.10")
        self.assertEqual(panel._table.item(0, 3).text(), "Черновик")
        panel._refresh_routes()
        self.assertEqual(self.sites.route_calls, [EXAMPLE])

    def test_manual_dns_check_previews_shared_addresses_then_stages(self):
        panel = self.panel
        panel._check_dns_automatically()
        self.assertEqual(self.sites.resolve_calls, [])
        self.assertFalse(self.settings.contains("sites/watchDns"))
        panel._dns_button.click()
        self.assertFalse(panel.busy)
        self.wait_for_dns()
        self.assertEqual(self.sites.resolve_calls, ["archive.example", "status.example"])
        self.assertEqual(panel._draft, EXAMPLE)
        self.assertIsNone(panel._dns_dialog)
        self.assertIn("Нет ответа: 1", panel._dns_info.text())
        panel._dns_button.click()
        preview = panel._dns_dialog.findChild(QPlainTextEdit).toPlainText()
        for expected in ["Было:", "Стало:", "Добавятся:", "Удалятся:", "192.0.2.21 — status.example",
                         "198.51.100.86 — 198.51.100.0/24"]:
            self.assertIn(expected, preview)
        self.stage_review()
        wanted = {**EXAMPLE, "archive.example": ["192.0.2.28", "203.0.113.15"]}
        self.assertEqual(panel._draft, wanted)
        self.assertEqual(self.sites.calls, [("snapshot",), ("snapshot",)])
        panel._apply_button.click()
        QApplication.processEvents()
        self.assertEqual(self.sites.calls[-1], ("apply", "site-1", wanted))

    def test_dns_stage_discards_stale_snapshot(self):
        panel = self.panel
        panel._dns_button.click()
        self.wait_for_dns()
        panel._dns_button.click()
        self.sites.revision = "site-external"
        self.sites.sites = {"archive.example": ["192.0.2.50"]}
        self.stage_review()
        self.assertEqual(panel._draft, self.sites.sites)
        self.assertFalse(panel._apply_button.isEnabled())
        self.assertIn("изменились", panel._dns_info.text())

    def test_dns_watcher_is_opt_in_and_does_not_block_edits_or_closing(self):
        panel = self.panel
        release = Event()
        self.sites.resolve_wait = release
        panel._dns_watch.click()
        self.assertTrue(self.settings.value("sites/watchDns", type=bool))
        self.assertTrue(panel._dns_timer.isActive())
        self.assertIsNotNone(panel._dns_scan)
        try:
            self.assertTrue(panel._entry.isEnabled())
            self.assertTrue(self.window._tabs.isTabEnabled(0))
            self.assertTrue(self.window.close())
            self.window.show()
            panel._dns_watch.click()
            self.assertFalse(self.settings.value("sites/watchDns", type=bool))
            self.assertFalse(panel._dns_timer.isActive())
        finally:
            release.set()
            self.wait_for_dns()
        self.assertEqual(panel._draft, EXAMPLE)
        self.assertFalse(panel._dns_pending)
        self.assertIsNone(panel._dns_dialog)
        self.assertEqual(self.sites.calls, [("snapshot",)])

    def test_saved_opt_in_checks_in_background_without_opening_review(self):
        self.settings.setValue("sites/watchDns", True)
        sites = FakeSites()
        window = open_window(FakeBackend(), sites)
        self.addCleanup(window.close)
        self.panel = window._site_panel
        self.assertTrue(self.panel._dns_watch.isChecked())
        self.assertTrue(self.panel._dns_timer.isActive())
        self.assertEqual(sites.resolve_calls, [])
        window._tabs.setCurrentIndex(0)
        self.panel._check_dns_automatically()
        self.wait_for_dns()
        self.assertEqual(sites.resolve_calls, ["archive.example", "status.example"])
        self.assertIn("archive.example", self.panel._dns_pending)
        self.assertIsNone(self.panel._dns_dialog)
        self.assertEqual(self.panel._draft, EXAMPLE)
        self.assertEqual(sites.calls, [("snapshot",)])

    def test_stale_snapshot_keeps_draft_then_reset_loads_new_revision(self):
        panel = self.panel
        self.add("192.0.2.10")
        self.sites.sites = {"elsewhere.example": ""}
        self.sites.revision = "site-external"
        panel._refresh_button.click()
        QApplication.processEvents()
        self.assertEqual(panel._draft, {**EXAMPLE, "192.0.2.10": []})
        self.assertFalse(panel._apply_button.isEnabled())
        self.assertIn("изменились", panel._status.text())
        panel._reset_button.click()
        self.assertEqual(panel._draft, self.sites.sites)
        self.assertEqual(panel._draft_revision, "site-external")

    def test_delete_last_and_failed_apply_requires_refresh(self):
        panel = self.panel
        self.sites.sites = {"203.0.113.12": ""}
        panel._refresh_button.click()
        QApplication.processEvents()
        panel._table.selectRow(0)
        panel._remove_button.click()
        self.assertEqual(panel._draft, {})
        self.assertTrue(panel._apply_button.isEnabled())
        self.sites.error = "Служба отклонила список."
        panel._apply_button.click()
        QApplication.processEvents()
        self.assertEqual(panel._status.text(), self.sites.error)
        self.assertEqual(panel._draft, {})
        self.assertFalse(panel._apply_button.isEnabled())
        self.sites.error = None
        panel._refresh_button.click()
        QApplication.processEvents()
        panel._apply_button.click()
        QApplication.processEvents()
        self.assertEqual(self.sites.calls[-1], ("apply", "site-1", {}))
        self.assertEqual(panel._empty.text(), "Список исключений пуст.")

    def test_invalid_resolve_and_offline_refresh(self):
        panel = self.panel
        self.add("2001:db8::1")
        self.assertEqual(panel._draft, EXAMPLE)
        self.assertIn("отдельный IPv4", panel._status.text())
        self.add("192.0.2.10")
        self.sites.online = False
        self.sites.can_apply = False
        self.sites.message = "Подключите VPN."
        panel._refresh_button.click()
        QApplication.processEvents()
        self.assertEqual(panel._draft, {**EXAMPLE, "192.0.2.10": []})
        self.assertFalse(panel._apply_button.isEnabled())
        self.assertIn(self.sites.message, panel._status.text())

    def test_apps_operation_locks_site_tab_and_preserves_site_draft(self):
        self.add("192.0.2.10")
        tabs = self.window._tabs
        tabs.setCurrentIndex(0)

        def during_apps_apply():
            self.assertFalse(tabs.isTabEnabled(1))
            self.assertFalse(self.window.close())
            self.panel._refresh()

        self.apps.on_apply = during_apps_apply
        self.window._apply_button.click()
        QApplication.processEvents()
        self.assertTrue(tabs.isTabEnabled(1))
        tabs.setCurrentIndex(1)
        self.assertEqual(self.sites.calls, [("snapshot",)])
        self.assertEqual(self.panel._draft, {**EXAMPLE, "192.0.2.10": []})

    def test_session_launch_is_explicit_and_disabled_with_pending_changes(self):
        calls = []
        window = open_window(self.apps, FakeSites(), open_session=lambda: calls.append("launch"))
        self.addCleanup(window.close)
        panel = window._site_panel
        button = panel._session_button
        self.assertIsNone(self.panel._session_button)
        self.assertEqual(button.text(), "Один UAC на сеанс")
        self.assertIn("отдельное окно", button.toolTip())
        self.assertTrue(button.isEnabled())
        panel._entry.setText("192.0.2.10")
        self.assertFalse(button.isEnabled())
        panel._entry.clear()
        panel._search.setText("archive.example")
        panel._table.selectRow(0)
        self.assertTrue(panel._remove_button.isEnabled())
        panel._remove_button.click()
        self.assertFalse(button.isEnabled())
        button.click()
        self.assertEqual(calls, [])
        panel._reset_button.click()
        button.click()
        self.assertFalse(button.isEnabled())
        self.assertFalse(window.close())
        button.click()
        QApplication.processEvents()
        self.assertEqual(calls, ["launch"])
        self.assertTrue(button.isEnabled())
        self.assertIn("в отдельном окне", panel._status.text())
        self.assertEqual(panel._sites.calls, [("snapshot",)])

    def test_session_launch_reports_cancellation_and_errors(self):
        def launch():
            raise RuntimeError("Не удалось запустить процесс.")

        for callback, message, level in (
            (lambda: False, "Запуск сеанса администратора отменён.", "warning"),
            (launch, "Не удалось запустить процесс.", "error"),
        ):
            with self.subTest(level=level):
                window = open_window(FakeBackend(), FakeSites(), open_session=callback)
                self.addCleanup(window.close)
                panel = window._site_panel
                panel._session_button.click()
                QApplication.processEvents()
                self.assertEqual(panel._status.text(), message)
                self.assertEqual(panel._status.property("level"), level)
                self.assertTrue(panel._session_button.isEnabled())
                self.assertEqual(panel._sites.calls, [("snapshot",)])


class SiteSessionSmoke(IsolatedSettings):
    def test_standalone_session_refreshes_and_only_applies_on_request(self):
        sites = FakeSites()
        window = SiteSessionWindow(sites)
        self.addCleanup(window.close)
        window.show()
        panel = window._site_panel
        self.assertIs(window.centralWidget(), panel)
        self.assertFalse(window.close())
        QApplication.processEvents()

        self.assertIn("Сеанс администратора", window.windowTitle())
        notice = next(label.text() for label in panel.findChildren(QLabel) if "UAC" in label.text())
        self.assertIn("Применённые правила сохранятся после закрытия окна.", notice)
        self.assertEqual(window.findChildren(QTabWidget), [])
        self.assertEqual(window.findChildren(QFileDialog), [])
        self.assertFalse(any(".exe" in button.text() for button in window.findChildren(QPushButton)))
        self.assertIsNone(panel._session_button)
        self.assertEqual(sites.calls, [("snapshot",)])
        self.assertFalse(panel._apply_button.isEnabled())

        panel._search.setText("archive.example")
        panel._table.selectRow(0)
        panel._remove_button.click()
        self.assertTrue(panel._apply_button.isEnabled())
        self.assertEqual(sites.calls, [("snapshot",)])

        def during_apply():
            self.assertFalse(window.close())

        sites.on_apply = during_apply
        panel._apply_button.click()
        QApplication.processEvents()
        wanted = {key: value for key, value in EXAMPLE.items() if key != "archive.example"}
        self.assertEqual(sites.calls, [("snapshot",), ("apply", "site-1", wanted)])
        self.assertTrue(window.close())
        self.assertEqual(sites.sites, wanted)


def render_preview():
    window = open_window(FakeBackend(), FakeSites())
    QApplication.processEvents()
    assert window.grab().save(str(WORK / "site_preview.png"))
    window.close()


def render_session_preview():
    window = SiteSessionWindow(FakeSites())
    window.show()
    QApplication.processEvents()
    QApplication.processEvents()
    assert window.grab().save(str(WORK / "session_preview.png"))
    window.close()


if __name__ == "__main__":
    app = QApplication([])
    for family in ("segoeui", "segoeuib", "seguisb"):
        QFontDatabase.addApplicationFont(f"C:/Windows/Fonts/{family}.ttf")
    app.setStyle("Fusion")
    result = unittest.main(exit=False).result
    if result.wasSuccessful():
        with TemporaryDirectory() as directory:
            settings = QSettings(str(Path(directory) / "preview.ini"), QSettings.Format.IniFormat)
            with patch("sitepanel.QSettings", return_value=settings):
                render_preview()
                render_session_preview()
    raise SystemExit(not result.wasSuccessful())
