# FBC GUI v2.19 (build 344)

## 🇷🇺 Что нового (Русский)

### Исправления и оптимизация
- **Оптимизация работы очереди книг** — повышена стабильность и предсказуемость операций с очередью конвертера, включая отмену и повтор действий, перемещение книг, переупорядочивание и защиту от дубликатов при импорте.
- **Фоновое восстановление метаданных и пакетные операции** — чтение метаданных из исходных файлов при восстановлении больше не блокирует интерфейс, а пакетное редактирование, автонумерация серий, подготовка омнибуса и очистка книг стали надёжнее.
- **Повышение отзывчивости при замене обложек и работе с ИИ-инструментами** — обработка новых обложек, подготовка книг для X-Ray/Word Wise и аудиокниг, а также встраивание глоссария перенесены в фон без зависания интерфейса; усилена защита фоновых задач при закрытии окна и раскладке файлов по папкам.
- **Единообразие таблицы очереди и контекстных меню** — унифицированы контекстные меню для одной и нескольких выбранных книг, улучшена согласованность отображения статусов, фильтров, колонок и панели действий в очереди конвертера.
- **Оптимизация работы каталога библиотеки** — подготовлена основа для ускорения построения дерева книг, работы с полками, отображения карточек книг и надёжного резервного копирования базы библиотеки.
- **Фоновые резервные копии и стабильность индексации библиотеки** — экспорт и импорт резервных копий чтения, экспорт списка в CSV и перенос файла состояния чтения теперь выполняются в фоне без блокировки интерфейса, а перед переиндексацией каталога корректно завершаются все активные фоновые операции.
- **Ускорение дерева книг и унификация контекстного меню библиотеки** — оптимизировано отображение дерева авторов и серий, подсветки статусов и прогресса, а контекстное меню для одной и нескольких книг и полки приведены к единому формату без лишних обращений к базе.
- **Повышение надёжности и согласованности вкладки «Библиотека»** — завершена внутренняя оптимизация работы каталога: отображение дерева книг, карточки, фильтров, полок и фоновых операций приведено к единой схеме для более стабильной и предсказуемой работы.
- **Оптимизация обработки настроек, профилей и доставки** — подготовлена общая основа для более надёжного применения профилей устройств, параметров ИИ и планирования отправки книг на ридер.
- **Унификация фоновых проверок в настройках ИИ и озвучки** — проверка соединений, загрузка списка голосов и моделей, а также управление кэшем ИИ приведены к единому безопасному фоновому механизму.
- **Оптимизация настроек доставки и синхронизации ридеров** — упорядочена работа отправки по почте, проверки сетевых подключений, сопряжения облачных устройств, автоопределения ридеров и подготовки книг к синхронизации.
- **Повышение надёжности и согласованности раздела «Настройки»** — завершена внутренняя оптимизация управления параметрами конвертации, профилями устройств, доставкой книг и настройками ИИ без изменения привычного интерфейса.
- **Автовыбор способа доставки по профилю и пресету устройства** — при выборе профиля устройства или пресета способ доставки теперь автоматически переключается на характерный для этого ридера (reMarkable, USB-том для Kobo и PocketBook, MTP для Kindle и ONYX BOOX, папка для PDF).
- **Оптимизация работы с сетевыми библиотеками** — повышена стабильность и предсказуемость синхронизации каталогов, скачивания книг, отображения панели источников и отправки загруженных книг на ридер без изменения привычного интерфейса.
- **Оптимизация инспектора книги и пакетного чистильщика** — упорядочена внутренняя работа вкладок диагностики, редактора оглавления, чистильщика спама, типографики и пакетной очистки без изменения привычного интерфейса.
- **Оптимизация студии обложек** — упорядочена внутренняя работа редактора обложек, фонового предпросмотра, ИИ-генерации фонов и пакетного применения обложек к очереди книг без изменения привычного интерфейса.
- **Оптимизация главного окна и запуска приложения** — упорядочена внутренняя работа инициализации, переключения тем и языков, сохранения геометрии окна, горячих клавиш и корректного завершения фоновых задач без изменения привычного интерфейса.
- **Оптимизация компонентов интерфейса** — упорядочена внутренняя структура элементов управления: делегатов таблиц, переключателей тем, выбора палитры ридера, превью шрифтов, конструктора шаблонов и всплывающих уведомлений без изменения привычного интерфейса.
- **Оптимизация движка озвучки и экспорта аудиокниг** — упорядочена внутренняя структура нормализации русского текста, работы с локальными и сетевыми движками синтеза речи, обработки звука и сборки глав аудиокниг с обложкой без изменения привычного рабочего процесса.
- **Оптимизация генерации X-Ray и Word Wise** — упорядочена внутренняя структура разбора глав книги, построения глоссария персонажей и терминов, подбора словарных подсказок, встраивания разделов в книгу и экспорта базы X-Ray для Kindle без изменения привычного рабочего процесса.
- **Оптимизация встроенного Wi-Fi / LAN и OPDS-сервера** — упорядочена внутренняя структура веб-полки, кэширования обложек и конвертации на лету, а также обработки каталогов OPDS и полок чтения без изменения привычного рабочего процесса.
- **Оптимизация стилей оформления и предпросмотра книг** — упорядочена внутренняя структура проверки и установки шрифтов, формирования таблиц стилей и сборки двухстраничного предпросмотра книг без изменения привычного рабочего процесса.
- **Оптимизация импорта и сохранения книг EPUB** — упорядочена внутренняя структура безопасного разбора архивов, проверки защиты от копирования, чтения оглавления, конвертации в FB2 и записи обновлённых метаданных с обложкой обратно в исходный EPUB без изменения привычного рабочего процесса.
- **Оптимизация фонового мониторинга папок автоконвертации** — упорядочена внутренняя структура проверки правил и состояния обработанных файлов, фонового сканирования папок, пакетной конвертации с изолированными пресетами и доставки готовых книг без изменения привычного рабочего процесса.

---

## 🇬🇧 What's New (English)

### Fixes & Improvements
- **Converter Queue Optimization** — improved stability and predictability of converter queue operations, including undo/redo handling, file relocation, row reordering, and duplicate protection during import.
- **Background Metadata Reload & Batch Operations** — reloading metadata from source files no longer blocks the interface, and batch editing, series autonumbering, omnibus preparation, and book cleaning operations are now more reliable.
- **More Responsive Cover Replacement & AI Tools** — cover image processing, preparing books for X-Ray/Word Wise and audiobooks, and glossary injection now run in the background without freezing the UI, with stronger safety for background tasks during window closing and file organization.
- **Unified Queue Table & Context Menus** — unified context menus for single and multi-book selections and improved consistency of queue status display, filters, column visibility, and the selection action bar.
- **Library Catalog Optimization** — laid the groundwork for faster book tree building, shelf management, book details rendering, and reliable library database backups.
- **Background Reading Backups & Indexing Stability** — exporting and importing reading backups, exporting reading lists to CSV, and relocating the reading-state database now run in the background without freezing the UI, and all active background tasks cleanly drain before catalog reindexing.
- **Faster Library Tree & Unified Context Menus** — streamlined book tree rendering, status and series progress highlights, and unified context menus for single, multi-book, and series selections with fewer database lookups.
- **Improved Library Tab Reliability & Consistency** — completed internal library catalog streamlining, unifying book tree rendering, details cards, filters, shelves, and background tasks for smoother, more predictable behavior.
- **Settings, Device Profiles & Delivery Streamlining** — laid the groundwork for more reliable device profile switching, AI configuration handling, and reader delivery planning.
- **Unified Background Checks for AI & Audiobook Settings** — connection tests, voice and model list loading, and AI cache management now follow a single safer background flow.
- **Streamlined Delivery & Reader Sync Settings** — improved consistency of email delivery, network connection checks, cloud reader pairing, USB reader auto-detection, and book sync preparation.
- **Improved Settings Reliability & Consistency** — completed internal streamlining of conversion preferences, device profiles, book delivery, and AI settings while keeping the familiar workflow unchanged.
- **Automatic Delivery Mode per Device Profile & Preset** — selecting a device profile or preset now automatically switches the delivery method to match the reader (reMarkable, USB volume for Kobo and PocketBook, MTP for Kindle and ONYX BOOX, and folder for PDF).
- **Online Libraries Stability & Streamlining** — improved reliability and predictability of catalog syncing, book downloads, source sidebar display, and sending downloaded books to a reader while keeping the familiar workflow unchanged.
- **Book Inspector & Batch Cleaner Streamlining** — streamlined the internal structure of book diagnostics, TOC editing, spam cleaning, typography correction, and batch cleaning while keeping the familiar workflow unchanged.
- **Cover Studio Streamlining** — streamlined the internal structure of the cover designer, background preview rendering, AI background generation, and batch cover application while keeping the familiar workflow unchanged.
- **Main Window & Startup Streamlining** — streamlined application startup, theme and language switching, window layout persistence, keyboard shortcuts, and graceful background task shutdown while keeping the familiar workflow unchanged.
- **UI Components Streamlining** — streamlined the internal structure of shared UI controls including table delegates, theme switches, reader color pickers, font previews, the filename template builder, and toast notifications while keeping the familiar workflow unchanged.
- **Audiobook & Speech Synthesis Engine Streamlining** — streamlined the internal structure of Russian text normalization, local and network TTS backends, audio post-processing, and chaptered audiobook assembly with cover art while keeping the familiar workflow unchanged.
- **X-Ray & Word Wise Engine Streamlining** — streamlined the internal structure of book chapter extraction, character and term glossary building, rare-word hints generation, in-book glossary injection, and Kindle X-Ray database export while keeping the familiar workflow unchanged.
- **Built-in Wi-Fi / LAN & OPDS Server Streamlining** — streamlined the internal structure of the web bookshelf, cover and on-the-fly conversion caching, and OPDS catalog and reading-shelf endpoints while keeping the familiar workflow unchanged.
- **Styles & Book Preview Engine Streamlining** — streamlined the internal structure of font validation and installation, stylesheet generation, and two-page book preview rendering while keeping the familiar workflow unchanged.
- **EPUB Import & Metadata Write-Back Streamlining** — streamlined the internal structure of safe archive and XML parsing, DRM checks, table-of-contents reading, EPUB-to-FB2 conversion, and saving updated metadata and covers back into source EPUB files while keeping the familiar workflow unchanged.
- **Watch Folder Automation Streamlining** — streamlined the internal structure of rule normalization, processed-file state tracking, background folder scanning, isolated preset conversion batches, and automated book delivery while keeping the familiar workflow unchanged.
