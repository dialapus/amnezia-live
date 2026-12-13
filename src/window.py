import ntpath
import os
import re

from PySide6.QtCore import Qt, QTimer, QUrl
from PySide6.QtGui import QFont
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QCheckBox,
    QFileDialog,
    QFrame,
    QHeaderView,
    QHBoxLayout,
    QLabel,
    QMainWindow,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QStackedWidget,
    QTabWidget,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from sitepanel import SitePanel
import history
import processpicker
from updates import UpdateCheck, RELEASES, VERSION


def _restore_history(panel, kind):
    is_sites = kind == "sites"
    if panel._dirty() or (is_sites and panel._entry.text().strip()):
        panel._set_status("Сначала примените или отмените черновик и очистите поле ввода.", "warning")
        return
    backend = panel._sites if is_sites else panel._backend
    key = "sites" if is_sites else "paths"
    try:
        state = backend.snapshot()
        panel._adopt_snapshot(state, retain_draft=False)
        if not state.get("can_apply") or not state.get("profile"):
            raise RuntimeError(state.get("message") or "Не удалось проверить профиль.")
        draft = history.select(panel, kind, state[key], state["profile"])
        if draft is None or draft == state[key]:
            return
        if is_sites:
            panel._start("Восстанавливаем список сайтов…")
            panel._draft = draft
            panel._draft_revision = state["revision"]
            panel._render()
            QTimer.singleShot(0, panel, panel._write_sites)
        else:
            panel._start("Восстанавливаем список приложений…",
                         lambda: panel._write_paths(state["revision"], draft))
    except Exception as exc:
        panel._set_status(str(exc) or "История недоступна.", "error")


MAX_APPS = 128
MAX_PATH_LENGTH = 255

STYLESHEET = """
            QMainWindow, #windowContent, #siteContent { background: #f4f7f7; color: #18282b; }
            QTabWidget#navigation::pane { border: 0; border-top: 1px solid #d5e1e0; }
            QTabWidget#navigation::tab-bar { left: 24px; }
            QTabBar::tab { min-width: 100px; color: #4d6266; background: #f4f7f7;
                border-bottom: 2px solid transparent; padding: 10px 12px 8px; font-weight: 600; }
            QTabBar::tab:hover { color: #07574c; background: #edf6f5; }
            QTabBar::tab:selected { color: #07574c; border-bottom-color: #087568; }
            QTabBar::tab:disabled { color: #647779; }
            QLabel { color: #18282b; }
            QLabel#title { font-size: 25px; font-weight: 700; }
            QLabel#secondary, QLabel#empty { color: #4d6266; }
            QLabel#connection { background: #e5eaea; color: #3d5255;
                border-radius: 11px; padding: 4px 10px; font-weight: 600; }
            QLabel#connection[online="true"] { background: #dcefeb; color: #07574c; }
            QLabel#notes { background: #e8f1f0; color: #344f52;
                border-radius: 8px; padding: 8px 11px; }
            QLabel#status { color: #3e5659; }
            QLabel#status[level="warning"] { color: #77450b; }
            QLabel#status[level="error"] { color: #9a2f2d; }
            QFrame#applications, QFrame#siteList { background: #ffffff; border: 1px solid #d5e1e0;
                border-radius: 9px; }
            QLineEdit { color: #20383b; background: #ffffff; border: 1px solid #cbd9d8;
                border-radius: 6px; padding: 6px 9px; min-height: 18px; }
            QLineEdit:focus { border: 2px solid #218b7e; padding: 5px 8px; }
            QLineEdit:disabled { background: #eef2f2; color: #647779; }
            QTableWidget { background: #ffffff; color: #1f3437; border: 0;
                border-bottom-left-radius: 9px; border-bottom-right-radius: 9px;
                selection-background-color: #d5ece8; selection-color: #143d37; }
            QTableWidget::item { padding-left: 10px; }
            QHeaderView { background: #edf3f3; }
            QHeaderView::section { color: #3e5557; background: #edf3f3; border: 0;
                border-bottom: 1px solid #d5e1e0; padding: 6px 10px; font-weight: 600; }
            QPushButton { color: #20383b; background: #ffffff; border: 1px solid #cbd9d8;
                border-radius: 6px; padding: 6px 12px; min-height: 18px; }
            QPushButton:hover { background: #edf6f5; border-color: #88b3ad; }
            QPushButton:pressed { background: #d9ebe9; }
            QPushButton:focus, QPushButton#primary:focus { border: 2px solid #218b7e;
                padding: 5px 11px; }
            QPushButton:disabled { color: #647779; background: #eef2f2;
                border-color: #dce5e4; }
            QPushButton#primary { color: #ffffff; background: #087568; border-color: #087568;
                font-weight: 700; min-width: 90px; }
            QPushButton#primary:hover { background: #056459; }
            QPushButton#primary:pressed { background: #054f47; }
            QPushButton#primary:disabled { color: #4e6766; background: #dce9e7;
                border-color: #dce9e7; }
            QProgressBar { background: #deebe9; border: 0; border-radius: 2px; }
            QProgressBar::chunk { background: #087568; border-radius: 2px; }
        """


def _path_key(path):
    return ntpath.normcase(ntpath.normpath(path))


def _executable_path(path):
    path = ntpath.normpath(path)
    if not re.match(r"^[a-zA-Z]:\\", path):
        raise ValueError("Выберите файл на локальном диске.")
    if len(path.encode("utf-16-le", errors="surrogatepass")) // 2 > MAX_PATH_LENGTH:
        raise ValueError(f"Путь к файлу должен содержать до {MAX_PATH_LENGTH} символов.")
    if ntpath.splitext(path)[1].lower() != ".exe":
        raise ValueError("Выберите исполняемый файл с расширением .exe.")
    system_directory = _path_key(os.environ.get("SystemRoot", r"C:\Windows"))
    if _path_key(path).startswith(system_directory.rstrip("\\") + "\\"):
        raise ValueError("Выберите приложение за пределами системной папки Windows.")
    return path


def _label(text, style=""):
    label = QLabel(text)
    label.setTextFormat(Qt.TextFormat.PlainText)
    if style:
        label.setObjectName(style)
    return label


class MainWindow(QMainWindow):
    def __init__(self, backend, sites=None, open_session=None):
        super().__init__()
        self._backend = backend
        self._snapshot = None
        self._draft = []
        self._draft_revision = None
        self._busy = False
        self._message_level = "normal"
        self._tabs = None
        self._site_panel = None
        self._shortcut = None
        self._updates = None

        self.setWindowTitle("Amnezia Live · Исключения приложений")
        self.setFont(QFont("Segoe UI", 10))
        self.resize(900, 580)
        self.setMinimumSize(760, 510)
        self._build(sites, open_session)
        self._render_paths()
        self._refresh()

    def _build(self, sites, open_session):
        root = QWidget()
        root.setObjectName("windowContent")
        if sites is None:
            self.setCentralWidget(root)
        else:
            self.setWindowTitle("Amnezia Live · Исключения VPN")
            self.resize(940, 685)
            self.setMinimumSize(760, 590)
            self._tabs = QTabWidget()
            self._tabs.setObjectName("navigation")
            self._tabs.setAccessibleName("Тип исключений VPN")
            self.setCentralWidget(self._tabs)
            self._tabs.addTab(root, "Приложения")
            self._site_panel = SitePanel(sites, lambda: self._busy, open_session=open_session)
            self._tabs.addTab(self._site_panel, "Сайты и IP")
            self._site_panel.dns_pending_changed.connect(self._dns_pending)
            tools = QWidget()
            tool_layout = QHBoxLayout(tools)
            tool_layout.setContentsMargins(0, 2, 24, 2)
            self._history_button = QPushButton("История")
            self._history_button.setToolTip("Сохранённые списки и восстановление для текущей вкладки")
            self._history_button.clicked.connect(self._history)
            tool_layout.addWidget(self._history_button)
            self._updates_button = QPushButton("Обновления")
            self._updates_button.setToolTip(f"Amnezia Live {VERSION} · Проверить новую версию на GitHub")
            self._updates_button.clicked.connect(self._check_updates)
            tool_layout.addWidget(self._updates_button)
            self._tabs.setCornerWidget(tools)
            self._tabs.currentChanged.connect(self._activate_tab)
            self._site_panel.busy_changed.connect(self._sync_operations)
        layout = QVBoxLayout(root)
        layout.setContentsMargins(24, 20, 24, 20)
        layout.setSpacing(12)

        heading = QHBoxLayout()
        heading.addWidget(_label("Приложения напрямую", "title"), 1)
        self._connection = _label("Проверка подключения", "connection")
        heading.addWidget(self._connection)
        layout.addLayout(heading)

        intro = _label(
            "После применения эти программы будут выходить в интернет без VPN. "
            "Остальные маршруты не меняются.",
            "secondary",
        )
        intro.setWordWrap(True)
        layout.addWidget(intro)

        card = QFrame()
        card.setObjectName("applications")
        card_layout = QVBoxLayout(card)
        card_layout.setContentsMargins(0, 0, 0, 0)
        card_layout.setSpacing(0)

        toolbar = QHBoxLayout()
        toolbar.setContentsMargins(12, 10, 12, 10)
        toolbar.setSpacing(8)
        self._add_button = QPushButton("Добавить .exe…")
        self._add_button.clicked.connect(self._choose_files)
        toolbar.addWidget(self._add_button)
        self._running_button = QPushButton("Из запущенных…")
        self._running_button.clicked.connect(self._running_apps)
        toolbar.addWidget(self._running_button)
        self._remove_button = QPushButton("Удалить выбранные")
        self._remove_button.clicked.connect(self._remove_selected)
        toolbar.addWidget(self._remove_button)
        toolbar.addStretch()
        self._hotkey = QCheckBox("Ctrl+Alt+F8")
        self._hotkey.setToolTip("Пока редактор открыт, добавить активную программу в черновик")
        self._hotkey.toggled.connect(self._toggle_hotkey)
        toolbar.addWidget(self._hotkey)
        self._count = _label("", "secondary")
        toolbar.addWidget(self._count)
        card_layout.addLayout(toolbar)

        self._table = QTableWidget(0, 2)
        self._table.setHorizontalHeaderLabels(["Приложение", "Путь к файлу"])
        self._table.setAccessibleName("Приложения напрямую")
        self._table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self._table.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self._table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self._table.setTextElideMode(Qt.TextElideMode.ElideMiddle)
        self._table.setShowGrid(False)
        self._table.verticalHeader().setVisible(False)
        self._table.verticalHeader().setDefaultSectionSize(32)
        self._table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.Interactive)
        self._table.horizontalHeader().resizeSection(0, 185)
        self._table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        self._table.itemSelectionChanged.connect(self._update_controls)

        self._empty = _label("Загрузка списка приложений…", "empty")
        self._empty.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._empty.setWordWrap(True)
        self._used_paths = QStackedWidget()
        self._used_paths.addWidget(self._table)
        self._used_paths.addWidget(self._empty)
        card_layout.addWidget(self._used_paths, 1)
        layout.addWidget(card, 1)

        notes = _label(
            "Сайты увидят ваш обычный IP. Если соединение не сменилось, перезапустите выбранную программу. "
            "Окно AmneziaVPN может показывать старый список до перезапуска клиента.",
            "notes",
        )
        notes.setWordWrap(True)
        layout.addWidget(notes)

        self._status = _label("", "status")
        self._status.setWordWrap(True)
        self._status.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self._status.setMinimumHeight(42)
        layout.addWidget(self._status)
        self._progress = QProgressBar()
        self._progress.setAccessibleName("Выполнение операции")
        self._progress.setRange(0, 0)
        self._progress.setTextVisible(False)
        self._progress.setFixedHeight(4)
        self._progress.hide()
        layout.addWidget(self._progress)

        actions = QHBoxLayout()
        actions.setSpacing(8)
        self._refresh_button = QPushButton("Обновить")
        self._refresh_button.clicked.connect(self._refresh)
        actions.addWidget(self._refresh_button)
        actions.addStretch()
        self._reset_button = QPushButton("Отменить изменения")
        self._reset_button.clicked.connect(self._reset)
        actions.addWidget(self._reset_button)
        self._apply_button = QPushButton("Применить")
        self._apply_button.setObjectName("primary")
        self._apply_button.clicked.connect(self._apply)
        actions.addWidget(self._apply_button)
        layout.addLayout(actions)

        self.setStyleSheet(STYLESHEET)

    def _activate_tab(self, index):
        if index == 1 and self._site_panel._snapshot is None and not self._site_panel.busy:
            self._site_panel._refresh()

    def _dns_pending(self, count):
        self._tabs.setTabText(1, f"Сайты и IP · DNS {count}" if count else "Сайты и IP")

    def _sync_operations(self):
        if self._tabs is not None:
            self._history_button.setEnabled(not (self._busy or self._site_panel.busy))
            self._tabs.setTabEnabled(0, not self._site_panel.busy)
            self._tabs.setTabEnabled(1, not self._busy)
            self._tabs.tabBar().setEnabled(not (self._busy or self._site_panel.busy))
            self._site_panel._update_controls()

    def _history(self):
        if self._busy or self._site_panel.busy:
            return
        if self._tabs.currentIndex() == 1:
            _restore_history(self._site_panel, "sites")
        else:
            _restore_history(self, "apps")

    def _check_updates(self):
        if self._updates is None:
            self._updates = UpdateCheck(self)
            self._updates.finished.connect(self._update_result)
        self._updates_button.setEnabled(False)
        self._updates_button.setText("Проверяем…")
        self._updates.start()

    def _update_result(self, text, newer):
        self._updates_button.setEnabled(True)
        self._updates_button.setText("Обновления")
        if not self.isVisible():
            return
        box = QMessageBox(self)
        box.setWindowTitle("Обновления Amnezia Live")
        box.setTextFormat(Qt.PlainText)
        box.setText(text)
        box.setStandardButtons(QMessageBox.Close)
        if newer:
            from PySide6.QtGui import QDesktopServices
            button = box.addButton("Открыть релизы GitHub", QMessageBox.ActionRole)
            button.clicked.connect(lambda: QDesktopServices.openUrl(QUrl(RELEASES)))
        box.setAttribute(Qt.WA_DeleteOnClose)
        box.open()

    def _set_status(self, message, level="normal"):
        self._status.setText(message)
        if level != self._message_level:
            self._message_level = level
            self._status.setProperty("level", level)
            self._status.style().unpolish(self._status)
            self._status.style().polish(self._status)

    def _dirty(self):
        return self._snapshot is not None and self._draft != self._snapshot["paths"]

    def _conflicted(self):
        return self._dirty() and self._draft_revision != self._snapshot["revision"]

    def _update_controls(self):
        editable = self._snapshot is not None and not self._busy and not self._conflicted()
        self._table.setEnabled(not self._busy)
        self._add_button.setEnabled(editable and len(self._draft) < MAX_APPS)
        self._running_button.setEnabled(self._add_button.isEnabled())
        self._hotkey.setEnabled(not self._busy)
        self._remove_button.setEnabled(editable and bool(self._table.selectedItems()))
        self._refresh_button.setEnabled(not self._busy)
        self._reset_button.setEnabled(not self._busy and self._dirty())
        self._apply_button.setText("Применить" if self._dirty() or not self._draft else "Применить повторно")
        self._apply_button.setEnabled(
            editable and bool(self._draft) and self._snapshot["can_apply"]
        )

    def _render_paths(self, selected_rows=()):
        if self._tabs is not None:
            self._tabs.setTabText(0, "Приложения •" if self._dirty() else "Приложения")
        self._table.blockSignals(True)
        self._table.clearSelection()
        self._table.setRowCount(len(self._draft))
        for row, path in enumerate(self._draft):
            for column, content in enumerate((ntpath.basename(path), path)):
                item = QTableWidgetItem(content)
                item.setToolTip(path)
                self._table.setItem(row, column, item)
                if row in selected_rows:
                    item.setSelected(True)
        self._table.blockSignals(False)
        self._used_paths.setCurrentIndex(0 if self._draft else 1)
        self._count.setText(f"{len(self._draft)} из {MAX_APPS}")
        self._update_controls()

    def _adopt_snapshot(self, snapshot, retain_draft):
        self._snapshot = snapshot
        if not retain_draft or self._draft == snapshot["paths"]:
            self._draft = list(snapshot["paths"])
            self._draft_revision = snapshot["revision"]
        online = snapshot["online"]
        self._connection.setText("VPN подключён" if online else "VPN не подтверждён")
        self._connection.setProperty("online", online)
        self._connection.style().unpolish(self._connection)
        self._connection.style().polish(self._connection)
        self._empty.setText("Список пуст. Добавьте файл приложения с расширением .exe.")
        self._render_paths()
        self._draft_status()

    def _draft_status(self):
        message = self._snapshot["message"]
        if self._conflicted():
            self._set_status("Список в AmneziaVPN изменился. Отмените черновик, чтобы загрузить его.", "warning")
        elif self._dirty() and not self._draft:
            self._set_status("Список не может быть пустым. Добавьте приложение или отмените изменения.", "warning")
        elif self._dirty():
            status = "Есть неприменённые изменения."
            if not self._snapshot["can_apply"] and message:
                status += " " + message
            self._set_status(status)
        else:
            if self._draft and self._snapshot["can_apply"]:
                hint = "После переподключения список можно применить повторно."
                message = f"{message} {hint}" if message else hint
            self._set_status(message)

    def _choose_files(self):
        if self._busy or not self._add_button.isEnabled():
            return
        files, _ = QFileDialog.getOpenFileNames(self, "Выбрать приложения", "", "Приложения (*.exe)")
        self._stage_files(files)

    def _running_apps(self):
        try:
            self._stage_files(processpicker.pick_processes(self))
        except Exception as exc:
            self._set_status(str(exc) or "Не удалось загрузить список программ.", "error")

    def _toggle_hotkey(self, enabled):
        if not enabled:
            if self._shortcut:
                self._shortcut.disable()
            if self._snapshot:
                self._draft_status()
            else:
                self._set_status("")
            return
        try:
            if self._shortcut is None:
                self._shortcut = processpicker.ActiveAppShortcut(self, self._stage_active)
            self._shortcut.enable()
            self._set_status("Нажмите Ctrl+Alt+F8 в нужном окне. Программа попадёт в черновик до нажатия «Применить».")
        except RuntimeError as exc:
            self._hotkey.setChecked(False)
            self._set_status(str(exc), "warning")

    def _stage_active(self, path):
        if (not self._hotkey.isChecked() or not self._add_button.isEnabled()
                or (self._site_panel and self._site_panel.busy) or QApplication.activeModalWidget()):
            return
        self._stage_files([path])

    def _stage_files(self, files):
        if not files:
            return

        paths = list(self._draft)
        keys = {_path_key(path) for path in paths}
        selected = []
        warnings = []
        for file in files:
            try:
                path = _executable_path(file)
                key = _path_key(path)
                if key in keys:
                    raise ValueError("Некоторые приложения уже есть в списке.")
                if len(paths) >= MAX_APPS:
                    raise ValueError(f"Можно добавить до {MAX_APPS} приложений.")
            except ValueError as exc:
                if str(exc) not in warnings:
                    warnings.append(str(exc))
                continue
            keys.add(key)
            selected.append(len(paths))
            paths.append(path)
        if selected:
            self._draft = paths
            self._render_paths(selected)
            self._table.scrollToItem(self._table.item(selected[-1], 0))
            self._draft_status()
        if warnings:
            self._set_status(" ".join(warnings), "warning")

    def _remove_selected(self):
        if self._busy or not self._remove_button.isEnabled():
            return
        rows = {index.row() for index in self._table.selectionModel().selectedRows()}
        self._draft = [path for row, path in enumerate(self._draft) if row not in rows]
        self._render_paths()
        self._draft_status()

    def _reset(self):
        if self._busy or not self._dirty():
            return
        self._adopt_snapshot(self._snapshot, retain_draft=False)

    def _start(self, message, action):
        if self._busy or (self._site_panel is not None and self._site_panel.busy):
            return
        self._busy = True
        self._set_status(message)
        self._progress.show()
        self._update_controls()
        self._sync_operations()
        QTimer.singleShot(0, self, action)

    def _finish(self):
        self._busy = False
        self._progress.hide()
        self._update_controls()
        self._sync_operations()
        panel = self._site_panel
        if (panel is not None and panel._snapshot is None and not panel.busy and
                panel._dns_watch.isChecked() and self.isVisible()):
            panel._refresh()

    def _refresh(self):
        self._start("Обновляем список приложений…", self._read_snapshot)

    def _read_snapshot(self):
        try:
            retain_draft = self._dirty()
            self._adopt_snapshot(self._backend.snapshot(), retain_draft)
        except Exception as exc:
            if self._snapshot is None:
                self._connection.setText("Состояние неизвестно")
                self._empty.setText("Список недоступен. Нажмите «Обновить».")
            self._set_status(str(exc) or "Не удалось прочитать список приложений.", "error")
        finally:
            self._finish()

    def _apply(self):
        if self._busy or not self._apply_button.isEnabled():
            return
        try:
            paths = [_executable_path(path) for path in self._draft]
            if len(paths) > MAX_APPS:
                raise ValueError(f"В списке должно быть до {MAX_APPS} приложений.")
            if len({_path_key(path) for path in paths}) != len(paths):
                raise ValueError("Удалите повторяющиеся пути из списка.")
        except ValueError as exc:
            self._set_status(str(exc), "warning")
            return

        revision = self._draft_revision
        self._start("Применяем список приложений…", lambda: self._write_paths(revision, paths))

    def _write_paths(self, revision, paths):
        try:
            self._adopt_snapshot(self._backend.apply(revision, paths), retain_draft=False)
        except Exception as exc:
            self._set_status(str(exc) or "Не удалось применить список приложений.", "error")
        finally:
            self._finish()

    def closeEvent(self, event):
        if self._busy or (self._site_panel is not None and self._site_panel.busy):
            event.ignore()
            return
        if self._shortcut:
            self._shortcut.disable()
        super().closeEvent(event)


class SiteSessionWindow(QMainWindow):
    def __init__(self, sites):
        super().__init__()
        self.setWindowTitle("Amnezia Live · Сайты и IP · Сеанс администратора")
        self.setFont(QFont("Segoe UI", 10))
        self.resize(940, 675)
        self.setMinimumSize(760, 590)
        self.setStyleSheet(STYLESHEET)
        self._site_panel = SitePanel(
            sites,
            lambda: False,
            session_notice=(
                "Сеанс с правами администратора. Пока окно открыто, повторное подтверждение UAC не потребуется. "
                "Применённые правила сохранятся после закрытия окна."
            ),
        )
        self.setCentralWidget(self._site_panel)
        action = self.menuBar().addAction("История сайтов и IP")
        action.triggered.connect(lambda: _restore_history(self._site_panel, "sites"))
        self._site_panel.busy_changed.connect(lambda: action.setEnabled(not self._site_panel.busy))
        self._site_panel._refresh()

    def closeEvent(self, event):
        if self._site_panel.busy:
            event.ignore()
            return
        super().closeEvent(event)
