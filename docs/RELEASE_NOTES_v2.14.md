# FBC GUI v2.14 (build 155)

## Русская версия

**Динамическая вкладка «Ридер» (MTP и USB) с событийным определением подключения, управлением книгами на устройстве и подсветкой книг «На ридере» в Конвертере и Библиотеке.**

**✨ Новые возможности**
- **Динамическая вкладка «Ридер» (MTP и USB)**: при подключении физического ридера (Kindle Scribe / Paperwhite 12 / Colorsoft по MTP или USB-ридеров Kobo / PocketBook / ONYX BOOX) в верхней навигации между «Библиотекой» и «Конвертером» автоматически появляется вкладка **«Ридер»** — без фоновых опросов по таймеру и с нулевой нагрузкой в простое (нативные события IOKit и `/Volumes` на macOS, системные события устройств на Windows). При отключении кабеля вкладка автоматически скрывается.
- **Просмотр, удаление и сохранение книг с ридера**: ленивая загрузка списка книг в фоновом потоке (с поддержкой отмены), отображение модели устройства и индикатора свободного места, выбор папки сканирования (папка синхронизации или весь `documents`), быстрый поиск, удаление выбранных книг вместе со служебными файлами прогресса/страниц и сохранение копий книг с ридера на компьютер.
- **Подсветка книг «На ридере» в Конвертере и Библиотеке**: опция на вкладке «Ридер» (включена по умолчанию) подсвечивает изумрудным цветом и меткой `✓ На ридере` книги в таблице Конвертера и дереве Библиотеки INPX, которые уже присутствуют на подключённом устройстве (с корректной сверкой кириллицы между macOS и ридером).

*_Исправления ошибок и техническое обслуживание_*
- *Реализован кроссплатформенный модуль `core/mtp_browser.py` без новых внешних зависимостей: прямой `ctypes`-биндинг к `libmtp` на macOS (`LIBMTP_Get_Children` + `LIBMTP_Get_Filemetadata`, совместимый с Kindle Scribe без сброса MTP) и чистый `ctypes` COM поверх Windows Portable Devices (WPD) для Windows x64 и ARM64, синхронизированный с `sync2kindle` через общую блокировку.*
- *Устранены критические и высокоприоритетные замечания аудита: исправлены индексы COM vtable в Windows WPD (`IPortableDeviceValues`, `IPortableDevice::Close`, `IPortableDeviceResources::GetStream`), ограничено чтение структуры `PTP_USB` в `libmtp` точным смещением `0x58`, кэш read-only SQLite-соединений Библиотеки INPX переведён на потокобезопасную модель, добавлена отмена операций удаления/скачивания на вкладке «Ридер» и сохранение её фильтра при смене языка интерфейса.*
- *Набор юнит-тестов расширен до 283 тестов (добавлены регрессионные тесты WPD COM vtable, `libmtp` и потокобезопасности SQLite INPX).*

---

## English Version

**Dynamic Reader tab (MTP & USB) with real-time connection detection, on-device book management, and 'On reader' book highlighting in Converter & Library.**

**✨ New Features**
- **Dynamic «Reader» Tab (MTP & USB)**: when a physical e-reader is connected (MTP Kindles such as Scribe / Paperwhite 12 / Colorsoft or mounted USB readers like Kobo / PocketBook / ONYX BOOX), a **Reader** tab automatically appears in the top navigation bar between Library and Converter with zero idle CPU usage (native IOKit + `/Volumes` events on macOS, OS device notifications on Windows). When unplugged, the tab automatically hides.
- **Browse, Delete & Save Copies from Reader**: lazy background book scanning with cancellation, device model and storage usage bar, folder scope selector (sync target folder or all `documents`), instant search, deletion of selected books along with companion progress/page files, and saving copies of books from the reader back to disk.
- **«On Reader» Highlighting in Converter & Library**: an opt-in toggle on the Reader tab (enabled by default) highlights books already present on the connected e-reader with an emerald tint and `✓ On reader` badge directly in the Converter table and INPX Library tree (with Unicode NFC/NFD normalization across macOS and e-readers).

*_Bug Fixes & Maintenance_*
- *Added cross-platform `core/mtp_browser.py` with zero new Python dependencies: direct `ctypes` binding to `libmtp` on macOS (`LIBMTP_Get_Children` + `LIBMTP_Get_Filemetadata`, compatible with Kindle Scribe without dropping MTP) and pure `ctypes` COM over Windows Portable Devices (WPD) for Windows x64 & ARM64, coordinated with `sync2kindle` via a shared execution lock.*
- *Resolved all Critical and High audit findings: fixed Windows WPD COM vtable indices (`IPortableDeviceValues`, `IPortableDevice::Close`, `IPortableDeviceResources::GetStream`), restricted `libmtp` `PTP_USB` flag clearing to the verified `0x58` offset, made INPX SQLite read-only connection caching thread-safe, added cancellation and re-entrancy guards for Reader delete/download operations, and preserved Reader tab scope/search state across language switches.*
- *Expanded the unit test suite to 283 passing tests (adding regression tests for WPD COM vtable slots, `libmtp` reset-flag clearing, and cross-thread INPX SQLite access).*
