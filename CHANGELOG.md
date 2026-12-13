# История изменений

[Документация](README.md) · [English](#english)

## 1.4.1

- Обе вкладки и диалоги истории, проверки DNS и выбора запущенных программ используют общую тёмную тему по мотивам AmneziaVPN 5.1.1.10. Обновлены кнопки, переключатели, индикатор подключения и значок приложения.
- Установщик обновляет 1.4.0 и 1.3.0 на месте. Он проверяет файлы прежней версии и принадлежность службы, сохраняет существующий ярлык в меню «Пуск» и перезапускает только Amnezia Live Routes. Перед обновлением закройте установленный редактор во всех сеансах Windows, дождитесь завершения временных маршрутов и подтвердите UAC под учётной записью прежней установки.

## 1.4.0

- Вкладка «Сайты и IP» показывает выбранный Windows маршрут для сохранённых IPv4-адресов и обновляет статус примерно каждые 10 секунд. Доступность сайта можно проверить отдельным соединением.
- Кнопка «Проверить DNS» сверяет адреса сохранённых доменов. Опция «Следить за DNS» запускает проверку каждые пять минут, до 32 доменов за раз, пока редактор открыт. Результаты можно просмотреть и выбрать перед применением.
- История хранит до 20 последних снимков каждого типа списка для каждого профиля VPN, пропускает одинаковые снимки подряд и защищает данные через Windows DPAPI для текущей учётной записи. Для восстановления выберите снимок, просмотрите изменения и подтвердите действие. Старые резервные копии не импортируются.
- В список приложений можно добавить запущенную программу через «Из запущенных…». Если включить Ctrl+Alt+F8, сочетание добавит активное приложение в черновик, пока редактор открыт.
- Кнопка «Обновления» проверяет последний публичный выпуск на GitHub по запросу. Скачивание и запуск установщика выполняются вручную.
- Установщик добавляет ярлык в меню «Пуск» и удаление через параметры Windows. Версию 1.3.0 можно обновить поверх установленной, когда все окна редактора закрыты и временные маршруты больше не действуют. Автоматической перезагрузки нет.

## 1.3.0

Первый публичный выпуск Amnezia Live для Windows x64.

- Добавляйте и удаляйте приложения, домены и публичные IPv4-адреса в исключениях AmneziaVPN без переподключения AmneziaWG. Изменения действуют для новых соединений.
- Редактор сохраняет исключения в настройках AmneziaVPN текущего пользователя и создаёт резервную копию предыдущего списка.
- Установленная служба применяет изменения без повторных запросов UAC. Сохраните установщик, он понадобится для удаления программы.
- В переносимой версии можно подтверждать каждую правку маршрутов отдельно или открыть сеанс администратора для нескольких изменений.

Проверенная конфигурация — Windows 11 x64, AmneziaVPN 5.1.1.10 x64, активный туннель AmneziaWG, режим «Напрямую» для выбранного списка и один основной адаптер Wi-Fi или Ethernet. Интерфейс на русском языке.

## English

### 1.4.1

- Both tabs and the history, DNS and running-app picker dialogs share a dark theme inspired by AmneziaVPN 5.1.1.10, with updated buttons, switches, connection indicator, and app icon.
- Setup upgrades 1.4.0 and 1.3.0 in place. It verifies the old files and service ownership, preserves the existing Start menu shortcut, and restarts only Amnezia Live Routes. Close the installed editor in all Windows sessions, wait for temporary routes to expire, and approve UAC under the account used for the original installation.

### 1.4.0

- Sites and IP shows the Windows route for saved IPv4 addresses and refreshes the status about every 10 seconds. Use a separate connection to check site reachability.
- Check DNS compares the current and saved addresses. Optional DNS monitoring runs every five minutes, up to 32 domains per batch, while the editor is open. You can review and select the changes before applying them.
- History retains up to 20 recent snapshots per VPN profile and list type, skips consecutive duplicates, and uses Windows DPAPI protection for the current account. Choose a snapshot, preview changes, and confirm the restore. Backups from earlier versions are not imported.
- Choose running apps from the process picker. The optional Ctrl+Alt+F8 shortcut adds the active app to the draft while the editor is open.
- Updates checks the latest public GitHub release on request. Download and run installers manually.
- Setup adds a Start menu shortcut and uninstall through Windows Settings. Upgrade 1.3.0 in place once all editor windows are closed and temporary routes have expired. Setup does not restart the PC automatically.

### 1.3.0

First public release of Amnezia Live for Windows x64.

- Edit AmneziaVPN's direct exceptions for local apps, domains, and public IPv4 addresses with an active AmneziaWG tunnel. Check routing with new connections after applying changes.
- Save edits to the current account's AmneziaVPN lists and keep one previous version of each edited list.
- Install the route service to apply site changes without repeated UAC prompts. Use the same unsigned installer to uninstall.
- Build a portable edition that supports UAC approval for individual site route changes or a dedicated administrator session for multiple edits.

The supported configuration is Windows 11 with AmneziaVPN 5.1.1.10 x64, an active AmneziaWG tunnel, Direct mode for the selected list, and one primary Wi-Fi or Ethernet adapter. The interface is in Russian.

[English documentation](README.en.md) · [Русская документация](README.md)
