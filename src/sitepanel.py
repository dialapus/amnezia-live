from copy import deepcopy
from ipaddress import AddressValueError, IPv4Address

from PySide6.QtCore import Qt, QThread, QTimer, Signal, Slot
from PySide6.QtWidgets import (
    QAbstractItemView,
    QFrame,
    QHeaderView,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QProgressBar,
    QPushButton,
    QStackedWidget,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)


def _label(text, name):
    label = QLabel(text)
    label.setObjectName(name)
    label.setTextFormat(Qt.TextFormat.PlainText)
    return label


def _entry_type(key):
    if "/" in key:
        return "Подсеть"
    try:
        IPv4Address(key)
    except AddressValueError:
        return "Домен"
    return "IPv4"


class _ResolveThread(QThread):
    def __init__(self, resolve, text, parent):
        super().__init__(parent)
        self._resolve = resolve
        self._text = text
        self.result = None
        self.error = None

    def run(self):
        try:
            self.result = self._resolve(self._text)
        except Exception as exc:
            self.error = exc


class SitePanel(QWidget):
    busy_changed = Signal()

    def __init__(self, sites, apps_busy, *, open_session=None, session_notice=None):
        super().__init__()
        self._sites = sites
        self._apps_busy = apps_busy
        self._open_session = open_session
        self._snapshot = None
        self._snapshot_current = False
        self._draft = {}
        self._draft_revision = None
        self._resolver = None
        self.busy = False

        self.setObjectName("siteContent")
        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 20, 24, 20)
        layout.setSpacing(12)

        heading = QHBoxLayout()
        heading.addWidget(_label("Сайты и IP напрямую", "title"), 1)
        self._connection = _label("Проверка подключения", "connection")
        heading.addWidget(self._connection)
        layout.addLayout(heading)

        intro = _label("Добавьте URL, домен или отдельный IPv4-адрес для доступа без VPN.", "secondary")
        intro.setWordWrap(True)
        layout.addWidget(intro)

        if session_notice:
            notice = _label(session_notice, "notes")
            notice.setWordWrap(True)
            layout.addWidget(notice)

        entry = QHBoxLayout()
        self._entry = QLineEdit()
        self._entry.setPlaceholderText("Домен, ссылка или публичный IPv4")
        self._entry.setAccessibleName("URL, домен или IPv4-адрес")
        self._entry.textChanged.connect(self._update_controls)
        self._entry.returnPressed.connect(self._resolve_entry)
        entry.addWidget(self._entry, 1)
        self._add_button = QPushButton("Добавить / обновить DNS")
        self._add_button.clicked.connect(self._resolve_entry)
        entry.addWidget(self._add_button)
        layout.addLayout(entry)

        card = QFrame()
        card.setObjectName("siteList")
        card_layout = QVBoxLayout(card)
        card_layout.setContentsMargins(0, 0, 0, 0)
        card_layout.setSpacing(0)

        tools = QHBoxLayout()
        tools.setContentsMargins(12, 10, 12, 10)
        tools.setSpacing(8)
        self._search = QLineEdit()
        self._search.setPlaceholderText("Поиск по домену или IP")
        self._search.setAccessibleName("Поиск среди исключений")
        self._search.setClearButtonEnabled(True)
        self._search.textChanged.connect(lambda: self._render())
        tools.addWidget(self._search, 1)
        self._remove_button = QPushButton("Удалить выбранные")
        self._remove_button.clicked.connect(self._remove_selected)
        tools.addWidget(self._remove_button)
        self._count = _label("", "secondary")
        tools.addWidget(self._count)
        card_layout.addLayout(tools)

        self._table = QTableWidget(0, 3)
        self._table.setHorizontalHeaderLabels(["Сайт или адрес", "Тип", "IPv4-адреса"])
        self._table.setAccessibleName("Исключения сайтов и IP")
        self._table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self._table.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self._table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self._table.setShowGrid(False)
        self._table.verticalHeader().setVisible(False)
        self._table.verticalHeader().setDefaultSectionSize(32)
        header = self._table.horizontalHeader()
        header.setDefaultAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.Interactive)
        header.resizeSection(0, 225)
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        self._table.itemSelectionChanged.connect(self._update_controls)
        self._empty = _label("Загрузка исключений…", "empty")
        self._empty.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._empty.setWordWrap(True)
        self._list = QStackedWidget()
        self._list.addWidget(self._table)
        self._list.addWidget(self._empty)
        card_layout.addWidget(self._list, 1)
        layout.addWidget(card, 1)

        notes = _label(
            "Добавляются только IPv4-адреса. Для домена сохраняется снимок DNS на момент добавления. "
            "Изменение маршрута общего IP может затронуть другие сайты. "
            "Чтобы обновить адреса домена, добавьте его повторно.",
            "notes",
        )
        notes.setWordWrap(True)
        layout.addWidget(notes)

        self._status = _label("", "status")
        self._status.setWordWrap(True)
        self._status.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self._status.setMinimumHeight(36)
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
        self._session_button = None
        if self._open_session is not None:
            self._session_button = QPushButton("Один UAC на сеанс")
            self._session_button.setToolTip("Открыть отдельное окно для сайтов и IP с правами администратора.")
            self._session_button.clicked.connect(self._launch_session)
            actions.addWidget(self._session_button)
        actions.addStretch()
        self._reset_button = QPushButton("Отменить изменения")
        self._reset_button.clicked.connect(self._reset)
        actions.addWidget(self._reset_button)
        self._apply_button = QPushButton("Применить")
        self._apply_button.setObjectName("primary")
        self._apply_button.clicked.connect(self._apply)
        actions.addWidget(self._apply_button)
        layout.addLayout(actions)
        self._render()

    def _set_status(self, text, level="normal"):
        self._status.setText(text)
        if level != self._status.property("level"):
            self._status.setProperty("level", level)
            self._status.style().unpolish(self._status)
            self._status.style().polish(self._status)

    def _dirty(self):
        return self._snapshot is not None and self._draft != self._snapshot["sites"]

    def _conflicted(self):
        return self._dirty() and self._draft_revision != self._snapshot["revision"]

    def _selected_keys(self):
        return [self._table.item(index.row(), 0).text()
                for index in self._table.selectionModel().selectedRows()]

    def _update_controls(self):
        idle = not self.busy and not self._apps_busy()
        editable = idle and self._snapshot is not None and not self._conflicted()
        selection = self._selected_keys()
        protected = any(_entry_type(key) == "Подсеть" for key in selection)
        self._table.setEnabled(idle)
        self._search.setEnabled(idle and bool(self._draft))
        self._entry.setEnabled(editable)
        self._add_button.setEnabled(editable and bool(self._entry.text().strip()))
        # Require an explicit selection containing only removable rules.
        self._remove_button.setEnabled(editable and bool(selection) and not protected)
        self._remove_button.setToolTip("Снимите выделение с защищённых подсетей." if protected else "")
        self._refresh_button.setEnabled(idle)
        if self._session_button is not None:
            self._session_button.setEnabled(idle and not self._dirty() and not self._entry.text().strip())
        self._reset_button.setEnabled(idle and self._dirty())
        self._apply_button.setEnabled(
            editable and self._dirty() and self._snapshot_current and self._snapshot["can_apply"]
        )

    def _render(self, selected=()):
        query = self._search.text().strip().casefold()
        rows = []
        for key, value in sorted(self._draft.items(), key=lambda entry: entry[0].casefold()):
            kind = _entry_type(key)
            addresses = ", ".join(value) if isinstance(value, list) else value
            if kind != "Домен":
                addresses = key
            if query in f"{key} {addresses}".casefold():
                rows.append((key, kind, addresses))

        self._table.blockSignals(True)
        self._table.clearSelection()
        self._table.setRowCount(len(rows))
        for row, (key, kind, addresses) in enumerate(rows):
            for column, content in enumerate((key, kind, addresses or "—")):
                item = QTableWidgetItem(content)
                tooltip = content
                if kind == "Подсеть" and column == 1:
                    tooltip = "Сохранённая подсеть защищена."
                elif column == 2 and addresses:
                    tooltip = addresses.replace(", ", "\n")
                item.setToolTip(tooltip)
                self._table.setItem(row, column, item)
                item.setSelected(key in selected)
        self._table.blockSignals(False)
        self._list.setCurrentIndex(0 if rows else 1)
        if self._snapshot is not None:
            self._empty.setText("Совпадений нет." if query and self._draft else "Список исключений пуст.")
            self._count.setText(f"{len(rows)} из {len(self._draft)}" if query else f"Всего {len(rows)}")
        self._update_controls()

    def _adopt_snapshot(self, snapshot, retain_draft):
        self._snapshot = {**snapshot, "sites": deepcopy(snapshot["sites"])}
        self._snapshot_current = True
        if not retain_draft or self._draft == snapshot["sites"]:
            self._draft = deepcopy(snapshot["sites"])
            self._draft_revision = snapshot["revision"]
        online = snapshot["online"]
        self._connection.setText("VPN подключён" if online else "VPN не подтверждён")
        self._connection.setProperty("online", online)
        self._connection.style().unpolish(self._connection)
        self._connection.style().polish(self._connection)
        self._render()
        self._draft_status()

    def _draft_status(self):
        message = self._snapshot["message"]
        if self._conflicted():
            self._set_status("Список или подключение изменились. Отмените черновик, чтобы загрузить текущее состояние.",
                             "warning")
        elif self._dirty():
            if not self._snapshot_current:
                message = "Обновите список перед применением."
            elif self._snapshot["can_apply"]:
                message = ""
            self._set_status(f"Есть неприменённые изменения. {message}".strip())
        else:
            self._set_status(message if self._snapshot_current else "Обновите список исключений.")

    def _start(self, message):
        self.busy = True
        self.busy_changed.emit()
        self._set_status(message)
        self._progress.show()
        self._update_controls()

    def _finish(self):
        self.busy = False
        self._progress.hide()
        self._update_controls()
        self.busy_changed.emit()

    def _launch_session(self):
        if self._session_button is None or not self._session_button.isEnabled():
            return
        self._start("Открываем отдельное окно для сайтов и IP…")
        QTimer.singleShot(0, self, self._start_session)

    def _start_session(self):
        try:
            if self._open_session() is False:
                self._set_status("Запуск сеанса администратора отменён.", "warning")
            else:
                self._set_status("Сеанс администратора открыт в отдельном окне.")
        except Exception as exc:
            self._set_status(str(exc) or "Не удалось открыть сеанс администратора.", "error")
        finally:
            self._finish()

    def _refresh(self):
        if self.busy or self._apps_busy():
            return
        self._start("Обновляем список исключений…")
        QTimer.singleShot(0, self, self._read_snapshot)

    def _read_snapshot(self):
        try:
            self._adopt_snapshot(self._sites.snapshot(), retain_draft=self._dirty())
        except Exception as exc:
            self._snapshot_current = False
            self._connection.setText("Состояние неизвестно")
            self._connection.setProperty("online", False)
            self._connection.style().unpolish(self._connection)
            self._connection.style().polish(self._connection)
            if self._snapshot is None:
                self._empty.setText("Список недоступен. Нажмите «Обновить».")
            self._set_status(str(exc) or "Не удалось прочитать список исключений.", "error")
        finally:
            self._finish()

    def _resolve_entry(self):
        if not self._add_button.isEnabled():
            return
        entry = self._entry.text().strip()
        self._start("Проверяем адрес и запрашиваем IPv4…")
        self._resolver = _ResolveThread(self._sites.resolve, entry, self)
        self._resolver.finished.connect(self._resolved)
        self._resolver.start()

    @Slot()
    def _resolved(self):
        worker = self._resolver
        self._resolver = None
        worker.deleteLater()
        try:
            if worker.error is not None:
                raise worker.error
            key, addresses = worker.result
            previous = self._draft.get(key)
            if "/" in key:
                raise ValueError("Введите отдельный IPv4-адрес, домен или URL.")
            if previous is not None and (not addresses or previous == addresses):
                self._set_status("Эта запись уже есть в списке.")
            else:
                self._draft[key] = list(addresses)
                self._draft_status()
            self._entry.clear()
            self._search.clear()
            self._render(selected=(key,))
            if self._table.selectedItems():
                self._table.scrollToItem(self._table.selectedItems()[0])
        except Exception as exc:
            self._set_status(str(exc) or "Не удалось проверить адрес.", "error")
        finally:
            self._finish()

    def _remove_selected(self):
        if not self._remove_button.isEnabled():
            return
        for key in self._selected_keys():
            del self._draft[key]
        self._render()
        self._draft_status()

    def _reset(self):
        if not self._reset_button.isEnabled():
            return
        self._draft = deepcopy(self._snapshot["sites"])
        self._draft_revision = self._snapshot["revision"]
        self._render()
        self._draft_status()

    def _apply(self):
        if not self._apply_button.isEnabled():
            return
        self._start("Применяем список исключений…")
        QTimer.singleShot(0, self, self._write_sites)

    def _write_sites(self):
        try:
            snapshot = self._sites.apply(self._draft_revision, deepcopy(self._draft))
            self._adopt_snapshot(snapshot, retain_draft=False)
        except Exception as exc:
            self._snapshot_current = False
            self._set_status(str(exc) or "Не удалось применить исключения. Обновите список.", "error")
        finally:
            self._finish()
