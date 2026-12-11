# FBC GUI v2.19 (build 324)

## 🇷🇺 Что нового (Русский)

### Исправления и оптимизация
- **Оптимизация работы очереди книг** — повышена стабильность и предсказуемость операций с очередью конвертера, включая отмену и повтор действий, перемещение книг, переупорядочивание и защиту от дубликатов при импорте.
- **Фоновое восстановление метаданных и пакетные операции** — чтение метаданных из исходных файлов при восстановлении больше не блокирует интерфейс, а пакетное редактирование, автонумерация серий, подготовка омнибуса и очистка книг стали надёжнее.
- **Повышение отзывчивости при замене обложек и работе с ИИ-инструментами** — обработка новых обложек, подготовка книг для X-Ray/Word Wise и аудиокниг, а также встраивание глоссария перенесены в фон без зависания интерфейса; усилена защита фоновых задач при закрытии окна и раскладке файлов по папкам.
- **Единообразие таблицы очереди и контекстных меню** — унифицированы контекстные меню для одной и нескольких выбранных книг, улучшена согласованность отображения статусов, фильтров, колонок и панели действий в очереди конвертера.

---

## 🇬🇧 What's New (English)

### Fixes & Improvements
- **Converter Queue Optimization** — improved stability and predictability of converter queue operations, including undo/redo handling, file relocation, row reordering, and duplicate protection during import.
- **Background Metadata Reload & Batch Operations** — reloading metadata from source files no longer blocks the interface, and batch editing, series autonumbering, omnibus preparation, and book cleaning operations are now more reliable.
- **More Responsive Cover Replacement & AI Tools** — cover image processing, preparing books for X-Ray/Word Wise and audiobooks, and glossary injection now run in the background without freezing the UI, with stronger safety for background tasks during window closing and file organization.
- **Unified Queue Table & Context Menus** — unified context menus for single and multi-book selections and improved consistency of queue status display, filters, column visibility, and the selection action bar.
