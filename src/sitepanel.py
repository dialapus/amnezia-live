from copy import deepcopy
from ipaddress import AddressValueError, IPv4Address
from queue import Empty
from time import monotonic

from PySide6.QtCore import QSettings, Qt, QThread, QTimer, Signal, Slot
from PySide6.QtGui import QColor, QIcon, QPainter, QPixmap
from PySide6.QtWidgets import (
    QAbstractItemView,
    QDialog,
    QDialogButtonBox,
    QFrame,
    QHeaderView,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QPlainTextEdit,
    QProgressBar,
    QPushButton,
    QStackedWidget,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from dnsrefresh import BATCH_SIZE, DNSChange, DNSScan, domain_keys, shared_addresses
from sites import targets
from livecontrols import Switch, icon
from theme import ConnectionLabel, action, notice, table_style


ROUTE_COLORS = {"ok": "#4ADE80", "error": "#F87171", "unknown": "#A1A1AA"}
UNKNOWN_ROUTE = ("unknown", "Не подтверждён", "Для этой записи нет подтверждения маршрута.")
DNS_INTERVAL_MS = 300_000
DNS_RESULT_SECONDS = 600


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


def _route_icon(color):
    pixmap = QPixmap(12, 12)
    pixmap.fill(Qt.GlobalColor.transparent)
    with QPainter(pixmap) as painter:
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(color))
        painter.drawEllipse(2, 2, 8, 8)
    return QIcon(pixmap)


def _dns_preview(mapping, changes, key):
    change = changes[key]
    lines = [f"Было: {', '.join(change.old) or '—'}",
             f"Стало: {', '.join(change.new)}",
             f"Добавятся: {', '.join(change.added) or '—'}",
             f"Удалятся: {', '.join(change.removed) or '—'}"]
    shared = shared_addresses(key, change, mapping, changes)
    if shared:
        lines.extend(["", "Общие IPv4. Маршрут может затронуть другие записи:"])
        lines.extend(f"{ip} — {', '.join(owners)}" for ip, owners in shared.items())
    return "\n".join(lines)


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
    dns_pending_changed = Signal(int)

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
        self._route_icons = {level: _route_icon(color) for level, color in ROUTE_COLORS.items()}
        self._dns_settings = QSettings("Amnezia Live", "Amnezia Live")
        self._dns_scan = None
        self._dns_baseline = None
        self._dns_pending = {}
        self._dns_checked_at = 0
        self._dns_offset = 0
        self._dns_domains = []
        self._dns_dialog = None
        self.busy = False

        self.setObjectName("siteContent")
        layout = QVBoxLayout(self)
        if session_notice:
            layout.setContentsMargins(24, 14, 24, 20)
        else:
            layout.setContentsMargins(0, 18, 0, 0)
        layout.setSpacing(10)

        heading = QHBoxLayout()
        heading.addWidget(_label("Сайты и IP напрямую", "title"), 1)
        self._connection = ConnectionLabel()
        heading.addWidget(self._connection)
        layout.addLayout(heading)

        intro = _label("Добавьте URL, домен или отдельный IPv4-адрес для доступа без VPN.", "secondary")
        intro.setWordWrap(True)
        layout.addWidget(intro)

        if session_notice:
            layout.addWidget(notice(session_notice))

        entry = QHBoxLayout()
        self._entry = QLineEdit()
        self._entry.addAction(icon("globe", "#A1A1AA"), QLineEdit.LeadingPosition)
        self._entry.setPlaceholderText("Домен, ссылка или публичный IPv4")
        self._entry.setAccessibleName("URL, домен или IPv4-адрес")
        self._entry.textChanged.connect(self._update_controls)
        self._entry.returnPressed.connect(self._resolve_entry)
        entry.addWidget(self._entry, 1)
        self._add_button = QPushButton("Добавить / обновить DNS")
        action(self._add_button, "plus")
        self._add_button.clicked.connect(self._resolve_entry)
        entry.addWidget(self._add_button)
        layout.addLayout(entry)

        card = QFrame()
        card.setObjectName("siteList")
        card_layout = QVBoxLayout(card)
        card_layout.setContentsMargins(8, 0, 8, 10)
        card_layout.setSpacing(0)

        tools = QHBoxLayout()
        tools.setContentsMargins(4, 12, 8, 6)
        tools.setSpacing(8)
        self._search = QLineEdit()
        self._search.addAction(icon("search", "#A1A1AA"), QLineEdit.LeadingPosition)
        self._search.setPlaceholderText("Поиск по домену или IP")
        self._search.setAccessibleName("Поиск среди исключений")
        self._search.setClearButtonEnabled(True)
        self._search.textChanged.connect(lambda: self._render())
        tools.addWidget(self._search, 1)
        self._remove_button = QPushButton("Удалить")
        action(self._remove_button, "trash", "danger")
        self._remove_button.setAccessibleName("Удалить выбранные сайты и IP")
        self._remove_button.clicked.connect(self._remove_selected)
        tools.addWidget(self._remove_button)
        self._count = _label("", "secondary")
        tools.addWidget(self._count)
        card_layout.addLayout(tools)

        self._table = QTableWidget(0, 4)
        self._table.setHorizontalHeaderLabels(["Сайт или адрес", "Тип", "IPv4-адреса", "Маршрут"])
        self._table.setAccessibleName("Исключения сайтов и IP")
        self._table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self._table.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self._table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self._table.setShowGrid(False)
        self._table.verticalHeader().setVisible(False)
        table_style(self._table)
        header = self._table.horizontalHeader()
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.Interactive)
        header.resizeSection(0, 232)
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.Interactive)
        header.resizeSection(1, 104)
        header.setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(3, QHeaderView.ResizeMode.ResizeToContents)
        self._table.itemSelectionChanged.connect(self._update_controls)
        self._empty = _label("Загрузка исключений…", "empty")
        self._empty.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._empty.setWordWrap(True)
        self._list = QStackedWidget()
        self._list.addWidget(self._table)
        self._list.addWidget(self._empty)
        card_layout.addWidget(self._list, 1)
        layout.addWidget(card, 1)

        dns_tools = QHBoxLayout()
        dns_tools.setSpacing(8)
        self._dns_watch = Switch("Следить за DNS")
        self._dns_watch.setToolTip("Проверять сохранённые домены каждые пять минут, пока приложение открыто.")
        self._dns_watch.setChecked(self._dns_settings.value("sites/watchDns", False, type=bool))
        self._dns_watch.clicked.connect(self._toggle_dns_watch)
        dns_tools.addWidget(self._dns_watch)
        self._dns_button = QPushButton("Проверить DNS")
        action(self._dns_button, "dns", "accent")
        self._dns_button.clicked.connect(self._dns_clicked)
        dns_tools.addWidget(self._dns_button)
        self._dns_info = _label("", "secondary")
        self._dns_info.setWordWrap(True)
        dns_tools.addWidget(self._dns_info, 1)
        layout.addLayout(dns_tools)

        layout.addWidget(notice("Для доменов сохраняются IPv4-адреса. Исключение действует на все сайты с тем же IP."))

        self._status = _label("", "status")
        self._status.setWordWrap(True)
        self._status.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self._status.setMinimumHeight(22)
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
        action(self._refresh_button, "refresh", "plain")
        self._refresh_button.clicked.connect(self._refresh)
        actions.addWidget(self._refresh_button)
        self._session_button = None
        if self._open_session is not None:
            self._session_button = QPushButton("Один UAC на сеанс")
            action(self._session_button, "shield")
            self._session_button.setToolTip("Открыть отдельное окно для сайтов и IP с правами администратора.")
            self._session_button.clicked.connect(self._launch_session)
            actions.addWidget(self._session_button)
        actions.addStretch()
        self._reset_button = QPushButton("Отменить изменения")
        action(self._reset_button, "", "plain")
        self._reset_button.clicked.connect(self._reset)
        actions.addWidget(self._reset_button)
        self._apply_button = QPushButton("Применить")
        action(self._apply_button, "", "primary")
        self._apply_button.clicked.connect(self._apply)
        actions.addWidget(self._apply_button)
        layout.addLayout(actions)

        self._route_timer = QTimer(self, interval=10_000)
        self._route_timer.timeout.connect(self._refresh_routes)
        self._route_timer.start()
        self._dns_timer = QTimer(self, interval=DNS_INTERVAL_MS)
        self._dns_timer.timeout.connect(self._check_dns_automatically)
        if self._dns_watch.isChecked():
            self._dns_timer.start()
        self._dns_poll = QTimer(self, interval=100)
        self._dns_poll.timeout.connect(self._poll_dns)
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
        self._dns_button.setEnabled(self._can_check_dns() and self._dns_scan is None)
        self._dns_button.setToolTip(
            "Сначала примените или отмените черновик." if self._dirty() else
            "Проверяются только сохранённые домены." if not self._dns_domains else ""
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
                if column == 0:
                    symbol = {"Домен": "globe", "IPv4": "ip", "Подсеть": "network"}[kind]
                    item.setIcon(icon(symbol, "#A1A1AA"))
                else:
                    item.setForeground(QColor("#B6B6C0"))
                tooltip = content
                if kind == "Подсеть" and column == 1:
                    tooltip = "Сохранённая подсеть защищена."
                elif column == 2 and addresses:
                    tooltip = addresses.replace(", ", "\n")
                item.setToolTip(tooltip)
                self._table.setItem(row, column, item)
                item.setSelected(key in selected)
            route = self._route_item(key)
            self._table.setItem(row, 3, route)
            route.setSelected(key in selected)
        self._table.blockSignals(False)
        self._list.setCurrentIndex(0 if rows else 1)
        if self._snapshot is not None:
            self._empty.setText("Совпадений нет." if query and self._draft else "Список исключений пуст.")
            self._count.setText(f"{len(rows)} из {len(self._draft)}" if query else f"Всего {len(rows)}")
        self._update_controls()

    def _route_item(self, key):
        item = QTableWidgetItem()
        self._set_route_item(item, key)
        return item

    def _set_route_item(self, item, key):
        route = UNKNOWN_ROUTE
        if self._snapshot_current:
            if key in self._snapshot["sites"] and self._snapshot["sites"][key] == self._draft[key]:
                route = self._snapshot.get("routes", {}).get(key, UNKNOWN_ROUTE)
            else:
                route = ("unknown", "Черновик", "Сначала примените изменения для этой записи.")
        level, label, detail = route
        item.setText(label)
        item.setForeground(QColor(ROUTE_COLORS.get(level, ROUTE_COLORS["unknown"])))
        item.setIcon(self._route_icons.get(level, self._route_icons["unknown"]))
        item.setToolTip(detail or label)

    def _render_routes(self):
        for row in range(self._table.rowCount()):
            self._set_route_item(self._table.item(row, 3), self._table.item(row, 0).text())

    def _refresh_routes(self):
        inspect = getattr(self._sites, "route_status", None)
        if (inspect is None or not self.isVisible() or not self._snapshot_current
                or self._dirty() or self.busy or self._apps_busy()):
            return
        try:
            routes = inspect(self._snapshot["sites"])
        except Exception:
            routes = {}
        self._snapshot["routes"] = routes
        self._render_routes()

    def _can_check_dns(self):
        return (self._snapshot_current and bool(self._dns_domains) and not self._dirty()
                and not self.busy and not self._apps_busy())

    def _toggle_dns_watch(self, enabled):
        self._dns_settings.setValue("sites/watchDns", enabled)
        if enabled:
            self._dns_timer.start()
            self._check_dns_automatically()
        else:
            self._dns_timer.stop()
            if self._dns_scan is not None and self._dns_scan.automatic:
                self._dns_scan.stop.set()
                self._dns_info.clear()

    def _check_dns_automatically(self):
        if self._dns_watch.isChecked() and self.window().isVisible():
            if self._snapshot is None and not self.busy and not self._apps_busy():
                self._refresh()
                return
            if not self._has_dns_pending():
                self._start_dns_check(automatic=True)

    def _has_dns_pending(self):
        if self._dns_pending and monotonic() - self._dns_checked_at >= DNS_RESULT_SECONDS:
            self._clear_dns_pending()
        return bool(self._dns_pending)

    def _clear_dns_pending(self):
        self._dns_pending = {}
        self.dns_pending_changed.emit(0)
        self._dns_button.setText("Проверить DNS")
        self._dns_info.clear()
        self._dns_info.setToolTip("")

    def _dns_clicked(self):
        if not self._can_check_dns():
            return
        if self._has_dns_pending():
            self._show_dns_review(self._dns_pending, self._snapshot["sites"], self._dns_baseline)
        else:
            self._start_dns_check(automatic=False)

    def _start_dns_check(self, *, automatic):
        if self._dns_scan is not None or self._dns_dialog is not None or not self._can_check_dns():
            return
        self._clear_dns_pending()
        start = self._dns_offset
        domains = self._dns_domains[start:] + self._dns_domains[:start]
        self._dns_baseline = self._snapshot["revision"]
        self._dns_scan = DNSScan(self._sites.resolve, deepcopy(self._snapshot["sites"]),
                                 domains[:BATCH_SIZE], automatic=automatic)
        self._dns_info.setText("Проверяем сохранённые домены…")
        self._update_controls()
        self._dns_poll.start()

    def _poll_dns(self):
        worker = self._dns_scan
        if not self.window().isVisible():
            worker.stop.set()
            self._dns_poll.stop()
            return
        try:
            changes, failures, checked = worker.results.get_nowait()
        except Empty:
            if not worker.stop.is_set() and monotonic() >= worker.deadline:
                worker.timed_out = True
                worker.stop.set()
                self._dns_info.setText("DNS не ответил вовремя. Ждём завершения запроса.")
            return
        self._dns_scan = None
        self._dns_poll.stop()
        current = self._can_check_dns() and self._same_dns_snapshot(worker.mapping)
        if current and (worker.timed_out or not worker.stop.is_set()):
            count = len(self._dns_domains)
            self._dns_offset = (self._dns_offset + checked) % count
        if current and worker.timed_out and (not worker.automatic or self._dns_watch.isChecked()):
            self._dns_info.setText("Проверка DNS прервана по времени.")
        elif current and not worker.stop.is_set():
            self._dns_checked_at = monotonic()
            self._dns_pending = changes
            messages = []
            if changes:
                self._dns_button.setText(f"Изменения DNS ({len(changes)})")
                self.dns_pending_changed.emit(len(changes))
            elif checked > len(failures):
                messages.append("Адреса совпадают.")
            if checked < count:
                messages.append(f"Проверено {checked} из {count}.")
            if failures:
                messages.append(f"Нет ответа: {len(failures)}.")
            self._dns_info.setText(" ".join(messages))
            self._dns_info.setToolTip("\n".join(failures))
        else:
            self._dns_info.clear()
        self._update_controls()

    def showEvent(self, event):
        super().showEvent(event)
        if self._dns_scan is not None:
            self._dns_poll.start()

    def _same_dns_snapshot(self, mapping):
        return (self._snapshot_current and self._snapshot["revision"] == self._dns_baseline
                and self._snapshot["sites"] == mapping)

    def _show_dns_review(self, changes, mapping, revision, *, from_entry=False):
        if self._dns_dialog is not None:
            return
        dialog = QDialog(self)
        self._dns_dialog = dialog
        dialog.setWindowTitle("Изменения DNS")
        dialog.resize(760, 445)
        layout = QVBoxLayout(dialog)
        layout.setContentsMargins(22, 20, 22, 18)
        layout.setSpacing(12)
        layout.addWidget(_label("Изменения DNS", "title"))
        intro = _label("Выберите домены. Проверьте добавляемые и удаляемые IPv4 перед переносом в черновик.",
                       "secondary")
        intro.setWordWrap(True)
        layout.addWidget(intro)
        detail_layout = QHBoxLayout()
        domains = QListWidget()
        domains.setAccessibleName("Домены с изменениями DNS")
        for key in changes:
            item = QListWidgetItem(key, domains)
            item.setToolTip(key)
            item.setCheckState(Qt.CheckState.Unchecked)
        detail_layout.addWidget(domains, 1)
        details = QPlainTextEdit()
        details.setAccessibleName("Прежние и новые IPv4 выбранного домена")
        details.setReadOnly(True)
        detail_layout.addWidget(details, 2)
        layout.addLayout(detail_layout, 1)
        feedback = _label("", "status")
        feedback.setWordWrap(True)
        layout.addWidget(feedback)
        actions = QDialogButtonBox()
        stage = actions.addButton("В черновик", QDialogButtonBox.ButtonRole.ActionRole)
        stage.setObjectName("primary")
        cancel = actions.addButton("Закрыть", QDialogButtonBox.ButtonRole.RejectRole)
        cancel.clicked.connect(dialog.reject)
        layout.addWidget(actions)
        domains.currentTextChanged.connect(lambda key: details.setPlainText(_dns_preview(mapping, changes, key)))
        domains.itemChanged.connect(lambda item: stage.setEnabled(any(
            domains.item(row).checkState() == Qt.CheckState.Checked for row in range(domains.count())
        )))
        domains.setCurrentRow(0)
        stage.setEnabled(False)
        stage.clicked.connect(lambda: self._stage_dns_review(
            dialog, domains, feedback, mapping, changes, revision, from_entry
        ))
        dialog.finished.connect(self._close_dns_review)
        dialog.open()

    @Slot()
    def _close_dns_review(self):
        self._dns_dialog.deleteLater()
        self._dns_dialog = None
        self._update_controls()

    def _stage_dns_review(self, dialog, domains, feedback, mapping, changes, revision, from_entry):
        valid = from_entry or (self._has_dns_pending() and self._can_check_dns())
        if (not valid or self.busy or self._apps_busy() or self._conflicted()
                or revision != self._snapshot["revision"] or self._draft != mapping):
            dialog.reject()
            self._dns_info.setText("Список изменился или проверка устарела. Проверьте DNS снова.")
            return
        selected = [item.text() for row in range(domains.count())
                    if (item := domains.item(row)).checkState() == Qt.CheckState.Checked]
        if not selected:
            return
        draft = {**mapping, **{key: list(changes[key].new) for key in selected}}
        try:
            before, _ = targets(self._snapshot["sites"])
            after, _ = targets(draft)
        except ValueError:
            feedback.setText("В сохранённом списке есть запись IPv4 в неподдерживаемом формате.")
            return
        if len(before ^ after) > 128:
            feedback.setText("За один раз можно изменить до 128 маршрутов. Выберите меньше доменов.")
            return
        try:
            snapshot = self._sites.snapshot()
        except Exception:
            self._snapshot_current = False
            self._clear_dns_pending()
            self._render_routes()
            dialog.reject()
            self._dns_info.setText("Не удалось проверить актуальность списка. Нажмите «Обновить».")
            return
        same = snapshot["revision"] == revision and snapshot["sites"] == self._snapshot["sites"]
        self._adopt_snapshot(snapshot, retain_draft=self._dirty())
        if not same:
            dialog.reject()
            self._dns_info.setText("Список или подключение изменились. Проверьте DNS снова.")
            return
        self._clear_dns_pending()
        self._draft = draft
        if from_entry:
            self._entry.clear()
            self._search.clear()
        self._render(selected=selected)
        self._draft_status()
        dialog.accept()

    def _adopt_snapshot(self, snapshot, retain_draft):
        before = self._snapshot
        self._snapshot = {**snapshot, "sites": deepcopy(snapshot["sites"])}
        if before is None or (before["revision"], before["sites"]) != (snapshot["revision"], snapshot["sites"]):
            if self._dns_scan is not None:
                self._dns_scan.stop.set()
            self._clear_dns_pending()
            self._dns_domains = domain_keys(snapshot["sites"])
            self._dns_offset = 0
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
            self._render_routes()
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
            if previous is not None:
                change = DNSChange.compare(previous, addresses) if addresses else None
                if change is not None and key in self._snapshot["sites"]:
                    self._show_dns_review({key: change}, deepcopy(self._draft), self._snapshot["revision"],
                                          from_entry=True)
                    return
                if change is None:
                    self._set_status("Эта запись уже есть в списке.")
                else:
                    self._draft[key] = list(addresses)
                    self._draft_status()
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
            self._render_routes()
            self._set_status(str(exc) or "Не удалось применить исключения. Обновите список.", "error")
        finally:
            self._finish()
