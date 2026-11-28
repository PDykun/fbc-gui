# FBC GUI v2.14 (build 157)

## Русская версия

**Динамическая вкладка «Ридер» (MTP и USB) с событийным определением подключения, управлением книгами на устройстве и подсветкой книг «На ридере» в Конвертере и Библиотеке.**

**✨ Новые возможности**
- **Динамическая вкладка «Ридер» (MTP и USB)**: при подключении физического ридера (Kindle Scribe / Paperwhite 12 / Colorsoft по MTP или USB-ридеров Kobo / PocketBook / ONYX BOOX) в верхней навигации между «Библиотекой» и «Конвертером» автоматически появляется вкладка **«Ридер»** — без фоновых опросов по таймеру и с нулевой нагрузкой в простое (нативные события IOKit и `/Volumes` на macOS, системные события устройств на Windows). При отключении кабеля вкладка автоматически скрывается.
- **Просмотр, удаление и сохранение книг с ридера**: ленивая загрузка списка книг в фоновом потоке (с поддержкой отмены), отображение модели устройства и индикатора свободного места, выбор папки сканирования (папка синхронизации или весь `documents`), быстрый поиск, удаление выбранных книг вместе со служебными файлами прогресса/страниц и сохранение копий книг с ридера на компьютер.
- **Подсветка книг «На ридере» в Конвертере и Библиотеке**: опция на вкладке «Ридер» (включена по умолчанию) подсвечивает изумрудным цветом и меткой `✓ На ридере` книги в таблице Конвертера и дереве Библиотеки INPX, которые уже присутствуют на подключённом устройстве (с корректной сверкой кириллицы между macOS и ридером).

*_Исправления ошибок и техническое обслуживание_*
- *Реализован кроссплатформенный модуль `core/mtp_browser.py` без новых внешних зависимостей: прямой `ctypes`-биндинг к `libmtp` на macOS (`LIBMTP_Get_Children` + `LIBMTP_Get_Filemetadata`, совместимый с Kindle Scribe без сброса MTP) и чистый `ctypes` COM поверх Windows Portable Devices (WPD) для Windows x64 и ARM64, синхронизированный с `sync2kindle` через общую блокировку.*
- *Устранены замечания комплексного аудита кода: исправлены индексы COM vtable в Windows WPD и смещение `PTP_USB` в `libmtp`; кэш read-only SQLite-соединений Библиотеки INPX сделан потокобезопасным, исправлена фильтрация по буквам «Е/Ё» и «#», а тяжёлые запросы Библиотеки вынесены в фоновый поток; добавлены отмена операций и учёт транслитерации имён файлов на вкладке «Ридер»; вывод `faulthandler` вынесен в отдельный файл `fbc_gui_crash.log` для исключения конфликта ротации логов на Windows; добавлен таймаут для `sync2kindle` в Watch Folder, атомарная запись временного CSS и очистка 10 неиспользуемых ключей локализации с удалением устаревших фолбэков перевода.*
- *Обновлена базовая конфигурация `config.yaml` (удалён заголовок аннотации по умолчанию), а выравнивание блока «Аннотация» во всех настройках стилей по умолчанию, `ebook_styles.css` и встроенных пресетах устройств переведено в режим «По ширине» (`justify`).*
- *Набор юнит-тестов расширен до 288 тестов (добавлены регрессионные тесты WPD COM vtable, `libmtp`, `WM_DEVICECHANGE`, потокобезопасности и фильтрации «Е/Ё»/`#` в INPX, транслитерации подсветки ридера, `fbc_gui_crash.log` и таймаута внешних процессов).*

---

## English Version

**Dynamic Reader tab (MTP & USB) with real-time connection detection, on-device book management, and 'On reader' book highlighting in Converter & Library.**

**✨ New Features**
- **Dynamic «Reader» Tab (MTP & USB)**: when a physical e-reader is connected (MTP Kindles such as Scribe / Paperwhite 12 / Colorsoft or mounted USB readers like Kobo / PocketBook / ONYX BOOX), a **Reader** tab automatically appears in the top navigation bar between Library and Converter with zero idle CPU usage (native IOKit + `/Volumes` events on macOS, OS device notifications on Windows). When unplugged, the tab automatically hides.
- **Browse, Delete & Save Copies from Reader**: lazy background book scanning with cancellation, device model and storage usage bar, folder scope selector (sync target folder or all `documents`), instant search, deletion of selected books along with companion progress/page files, and saving copies of books from the reader back to disk.
- **«On Reader» Highlighting in Converter & Library**: an opt-in toggle on the Reader tab (enabled by default) highlights books already present on the connected e-reader with an emerald tint and `✓ On reader` badge directly in the Converter table and INPX Library tree (with Unicode NFC/NFD normalization across macOS and e-readers).

*_Bug Fixes & Maintenance_*
- *Added cross-platform `core/mtp_browser.py` with zero new Python dependencies: direct `ctypes` binding to `libmtp` on macOS (`LIBMTP_Get_Children` + `LIBMTP_Get_Filemetadata`, compatible with Kindle Scribe without dropping MTP) and pure `ctypes` COM over Windows Portable Devices (WPD) for Windows x64 & ARM64, coordinated with `sync2kindle` via a shared execution lock.*
- *Resolved all audit findings: fixed Windows WPD COM vtable indices and `libmtp` `PTP_USB` offset handling; made INPX SQLite read-only connection caching thread-safe, fixed Cyrillic `Е/Ё` and `#` prefix filtering, and offloaded heavy INPX Library queries to background workers; added cancellation, re-entrancy guards, and transliterated filename matching on the Reader tab; moved `faulthandler` crash dumps to a dedicated `fbc_gui_crash.log` file to avoid Windows log-rotation lock conflicts; added a process timeout for Watch Folder device sync, atomic temp CSS writes, and cleaned up 10 unused locale keys plus legacy translation fallback helpers.*
- *Updated default `config.yaml` (removed default annotation title) and switched default Annotation alignment to Justify (`justify`) across default CSS settings, `ebook_styles.css`, and all built-in device presets.*
- *Expanded the unit test suite to 288 passing tests (adding regression tests for WPD COM vtable slots, `libmtp` reset-flag clearing, Windows `WM_DEVICECHANGE`, INPX thread safety and `Е/Ё`/`#` filtering, transliterated on-reader matching, `fbc_gui_crash.log`, and subprocess timeouts).*
