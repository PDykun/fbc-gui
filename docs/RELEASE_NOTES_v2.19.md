# FBC GUI v2.19 (build 358)

## 🇷🇺 Что нового (Русский)

### Новые возможности
- **Сетевая библиотека Author.Today (официальный API)** — во вкладке «Библиотека» появилась поддержка личной библиотеки Author.Today со входом по логину и паролю (включая двухфакторную аутентификацию по коду из письма) и хранением токена в системном защищённом хранилище ключей. Поддерживаются синхронизация каталога с отображением серий и точного статуса доступности скачивания для каждой книги («Разрешено», «Для подписчиков», «Для друзей», «Только чтение», «Требуется покупка», «Временно недоступно», «Превышен размер» с подробной подсказкой при наведении), легальное скачивание разрешённых книг и опциональная автоматическая очистка скачанных FB2 встроенным Чистильщиком.

### Улучшения и оптимизация
- **Настройка лимитов загрузки каталога Литрес** — в параметрах источника Литрес теперь можно задавать количество книг на странице (1–200, по умолчанию 50) и максимальное число страниц каталога за одну синхронизацию (1–10000, по умолчанию 100) с пояснением влияния параметров на полноту и длительность загрузки.
- **Автовыбор способа доставки по профилю и пресету устройства** — при выборе профиля или пресета способ доставки автоматически переключается на подходящий для ридера (reMarkable, USB-том для Kobo и PocketBook, MTP для Kindle и ONYX BOOX, папка для PDF).
- **Фоновое выполнение тяжёлых операций** — восстановление метаданных из исходных файлов, замена обложек, подготовка X-Ray/Word Wise и аудиокниг, экспорт и импорт резервных копий чтения, экспорт списка в CSV, перенос базы состояния и проверки соединений ИИ теперь выполняются в фоне без блокировки интерфейса и корректно завершаются при закрытии окна или переиндексации.
- **Единообразие контекстных меню и списков** — унифицированы контекстные меню для одной и нескольких книг в очереди конвертера и библиотеке, повышена согласованность отображения статусов, фильтров и дерева авторов и серий.
- **Комплексная внутренняя оптимизация** — проведена масштабная внутренняя оптимизация и стабилизация всех ключевых подсистем (главного окна и элементов интерфейса, очереди конвертера, библиотеки, настроек, сетевых библиотек и Литрес, онлайн-подбора метаданных, инспектора книги, студии и движка обложек, предпросмотра и стилей, импорта и сохранения EPUB, папок автоконвертации, встроенного Wi-Fi/LAN и OPDS-сервера, озвучки аудиокниг и генерации X-Ray/Word Wise) без изменения привычного рабочего процесса.

---

## 🇬🇧 What's New (English)

### New Features
- **Author.Today Online Library (Official API)** — added Author.Today as a native online library source in the Library tab with email/password sign-in (including email 2FA verification) and secure OS keychain token storage. Supports catalog synchronization with series tracking and per-book download-availability statuses (Allowed, Subscribers only, Friends only, Read online only, Purchase required, Temporarily unavailable, File too large, with detailed hover tooltips), legal downloads for author-permitted books, and optional automatic cleanup of downloaded FB2 files via the built-in Cleaner.

### Improvements & Optimization
- **Configurable LitRes Catalog Pagination Limits** — LitRes source settings now let you configure books per page (1–200, default 50) and maximum catalog pages per sync (1–10000, default 100), with a clear explanation of how each setting affects sync completeness and duration.
- **Automatic Delivery Mode per Device Profile & Preset** — selecting a device profile or preset now automatically switches the delivery method to match the reader (reMarkable, USB volume for Kobo and PocketBook, MTP for Kindle and ONYX BOOX, and folder for PDF).
- **Background Execution for Heavy Operations** — reloading metadata from source files, replacing covers, preparing X-Ray/Word Wise and audiobooks, exporting and importing reading backups, exporting to CSV, relocating the reading-state database, and running AI connection checks now run in the background without freezing the UI, draining cleanly on window close or reindexing.
- **Unified Context Menus & Views** — standardized context menus for single and multi-book selections in both the converter queue and library, and improved consistency of statuses, filters, and the author/series tree.
- **Comprehensive Internal Optimization** — streamlined and stabilized all core subsystems (main window and UI controls, converter queue, library catalog, settings, online libraries and LitRes, online metadata lookup, book inspector, Cover Studio and cover generator, styles and preview, EPUB import/write-back, watch folders, built-in Wi-Fi/LAN and OPDS server, audiobook TTS, and X-Ray/Word Wise) while keeping the familiar workflow unchanged.
