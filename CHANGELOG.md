# История изменений

[Документация](README.md) · [English](#english)

## 1.3.0

Первый публичный выпуск Amnezia Live для Windows x64.

- Добавляйте и удаляйте приложения, домены и публичные IPv4-адреса в исключениях AmneziaVPN без переподключения AmneziaWG. Изменения действуют для новых соединений.
- Редактор сохраняет исключения в настройках AmneziaVPN текущего пользователя и создаёт резервную копию предыдущего списка.
- Установленная служба применяет изменения без повторных запросов UAC. Сохраните установщик, он понадобится для удаления программы.
- В переносимой версии можно подтверждать каждую правку маршрутов отдельно или открыть сеанс администратора для нескольких изменений.

Проверенная конфигурация — Windows 11 x64, AmneziaVPN 5.1.1.10 x64, активный туннель AmneziaWG, режим «Напрямую» для выбранного списка и один основной адаптер Wi-Fi или Ethernet. Интерфейс на русском языке.

## English

### 1.3.0

First public release of Amnezia Live for Windows x64.

- Edit AmneziaVPN's direct exceptions for local apps, domains, and public IPv4 addresses with an active AmneziaWG tunnel. Check routing with new connections after applying changes.
- Save edits to the current account's AmneziaVPN lists and keep one previous version of each edited list.
- Install the route service to apply site changes without repeated UAC prompts. Use the same unsigned installer to uninstall.
- Build a portable edition that supports UAC approval for individual site route changes or a dedicated administrator session for multiple edits.

The supported configuration is Windows 11 with AmneziaVPN 5.1.1.10 x64, an active AmneziaWG tunnel, Direct mode for the selected list, and one primary Wi-Fi or Ethernet adapter. The interface is in Russian.

[English documentation](README.en.md) · [Русская документация](README.md)
