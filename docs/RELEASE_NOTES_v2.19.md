# FBC GUI v2.19 (build 360)

## 🇷🇺 Что нового (Русский)

### Новые возможности
- **Сетевая библиотека Author.Today (официальный API)** — во вкладке «Библиотека» появилась поддержка личной библиотеки Author.Today со входом по логину и паролю (включая двухфакторную аутентификацию по коду из письма) и хранением токена в системном защищённом хранилище ключей. Поддерживаются синхронизация каталога с отображением серий и точного статуса доступности скачивания для каждой книги («Разрешено», «Для подписчиков», «Для друзей», «Только чтение», «Требуется покупка», «Временно недоступно», «Превышен размер» с подробной подсказкой при наведении), легальное скачивание разрешённых книг и опциональная автоматическая очистка скачанных FB2 встроенным Чистильщиком.
- **Скачивание всех поддерживаемых форматов в Литрес и выбор предпочтительного формата** — модуль Литрес теперь распознаёт и скачивает книги во всех поддерживаемых FBC GUI форматах (FB2, FB2.ZIP, EPUB, AZW3, MOBI, PRC, AZW, DOCX, TXT и MD) с приоритетом над PDF и RTF и автоматической безопасной распаковкой книг в ZIP-обёртках (при сохранении нативных EPUB и DOCX). В настройках источников Литрес и OPDS появился выбор предпочтительного формата скачивания с автоматическим переходом на следующий доступный формат.
- **Статусы доступности скачивания в Литрес, переход на сайт и экспорт нескачанных книг в HTML** — для каталога Литрес отображается подробный статус доступности скачивания («Разрешено», «Только чтение», «Только DRM», «Для подписчиков», «Требуется покупка», «В облаке» с подсказкой при наведении). В контекстном меню сетевой библиотеки появился пункт «На сайт» для открытия страницы книги в браузере (поддерживается для Литрес, Author.Today и OPDS), а на нижней панели — кнопки «Выделить нескачанные» и «Список в HTML...» для выгрузки списка нескачанных книг с кликабельными ссылками для ручной загрузки.

### Улучшения и оптимизация
- **Настройка лимитов загрузки каталога Литрес** — в параметрах источника Литрес теперь можно задавать количество книг на странице (1–200, по умолчанию 50) и максимальное число страниц каталога за одну синхронизацию (1–10000, по умолчанию 100) с пояснением влияния параметров на полноту и длительность загрузки.
- **Автовыбор способа доставки по профилю и пресету устройства** — при выборе профиля или пресета способ доставки автоматически переключается на подходящий для ридера (reMarkable, USB-том для Kobo и PocketBook, MTP для Kindle и ONYX BOOX, папка для PDF).
- **Фоновое выполнение тяжёлых операций** — восстановление метаданных из исходных файлов, замена обложек, подготовка X-Ray/Word Wise и аудиокниг, экспорт и импорт резервных копий чтения, экспорт списка в CSV, перенос базы состояния и проверки соединений ИИ теперь выполняются в фоне без блокировки интерфейса и корректно завершаются при закрытии окна или переиндексации.
- **Единообразие контекстных меню и списков** — унифицированы контекстные меню для одной и нескольких книг в очереди конвертера и библиотеке, повышена согласованность отображения статусов, фильтров и дерева авторов и серий.
- **Комплексная внутренняя оптимизация** — проведена масштабная внутренняя оптимизация и стабилизация всех ключевых подсистем (главного окна и элементов интерфейса, очереди конвертера, библиотеки, настроек, сетевых библиотек и Литрес, онлайн-подбора метаданных, инспектора книги, студии и движка обложек, предпросмотра и стилей, импорта и сохранения EPUB, папок автоконвертации, встроенного Wi-Fi/LAN и OPDS-сервера, озвучки аудиокниг и генерации X-Ray/Word Wise) без изменения привычного рабочего процесса.

### Исправления ошибок
- **Отображение длинных подсказок в окне настройки сетевой библиотеки** — исправлена обрезка многострочной поясняющей подписи параметров пагинации Литрес и других подсказок в форме настройки источника.

---

## 🇬🇧 What's New (English)

### New Features
- **Author.Today Online Library (Official API)** — added Author.Today as a native online library source in the Library tab with email/password sign-in (including email 2FA verification) and secure OS keychain token storage. Supports catalog synchronization with series tracking and per-book download-availability statuses (Allowed, Subscribers only, Friends only, Read online only, Purchase required, Temporarily unavailable, File too large, with detailed hover tooltips), legal downloads for author-permitted books, and optional automatic cleanup of downloaded FB2 files via the built-in Cleaner.
- **All Supported Formats for LitRes Downloads & Preferred Format Selector** — the LitRes library now recognizes and downloads books in every format supported by FBC GUI (FB2, FB2.ZIP, EPUB, AZW3, MOBI, PRC, AZW, DOCX, TXT, and MD) ahead of PDF and RTF, automatically and safely unpacking ZIP-wrapped files while keeping native EPUB and DOCX containers intact. LitRes and OPDS source settings now include a preferred download format selector with automatic fallback to other available formats.
- **LitRes Download-Availability Statuses, Open on Website & Undownloaded HTML Export** — LitRes catalog entries now show clear download-availability statuses (Allowed, Read online only, DRM only, Subscribers only, Purchase required, In cloud, with hover tooltips). Added an **Open on Website** context menu action for LitRes, Author.Today, and OPDS books, along with **Select Undownloaded** and **Export HTML...** actions to select all undownloaded books (including read-only and DRM titles) and export a standalone HTML list with clickable website links for manual downloading.

### Improvements & Optimization
- **Configurable LitRes Catalog Pagination Limits** — LitRes source settings now let you configure books per page (1–200, default 50) and maximum catalog pages per sync (1–10000, default 100), with a clear explanation of how each setting affects sync completeness and duration.
- **Automatic Delivery Mode per Device Profile & Preset** — selecting a device profile or preset now automatically switches the delivery method to match the reader (reMarkable, USB volume for Kobo and PocketBook, MTP for Kindle and ONYX BOOX, and folder for PDF).
- **Background Execution for Heavy Operations** — reloading metadata from source files, replacing covers, preparing X-Ray/Word Wise and audiobooks, exporting and importing reading backups, exporting to CSV, relocating the reading-state database, and running AI connection checks now run in the background without freezing the UI, draining cleanly on window close or reindexing.
- **Unified Context Menus & Views** — standardized context menus for single and multi-book selections in both the converter queue and library, and improved consistency of statuses, filters, and the author/series tree.
- **Comprehensive Internal Optimization** — streamlined and stabilized all core subsystems (main window and UI controls, converter queue, library catalog, settings, online libraries and LitRes, online metadata lookup, book inspector, Cover Studio and cover generator, styles and preview, EPUB import/write-back, watch folders, built-in Wi-Fi/LAN and OPDS server, audiobook TTS, and X-Ray/Word Wise) while keeping the familiar workflow unchanged.

### Bug Fixes
- **Long Hint Text Clipping in Online Library Source Dialog** — fixed vertical clipping of the multi-line LitRes pagination hint and other wrapping hint labels inside the source settings form.
