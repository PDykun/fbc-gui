# FBC GUI v2.16 (build 164)

## 🇷🇺 Что нового (Русский)

### ✨ Новые возможности
- **Поддержка входного формата EPUB / EPUB 3 (`core/epub_importer.py`):** файлы `.epub` без DRM теперь можно добавлять в очередь конвертера через Drag & Drop, кнопку **«Добавить файлы»** и рекурсивное добавление папок. Поддерживаются OPF 2.0/3.0 (название, авторы, переводчики, язык, издательство, ISBN, аннотация, жанры, серии `belongs-to-collection` и `calibre:series`), 4-уровневый поиск обложки, заголовки глав из `nav.xhtml` / `toc.ncx`, HTML5-сущности, списки, таблицы, цитаты, встроенные изображения (`<binary>`) и сноски EPUB 3 (`noteref` / `footnote` → `<body name="notes">`).
- **Атомарная обратная запись метаданных и обложки в OPF:** изменённые метаданные и обложка атомарно записываются прямо в исходный `.epub` с соблюдением стандарта OCF (`mimetype` первым без сжатия `ZIP_STORED` и проверкой `testzip()`).
- **Поддержка входных форматов DOCX, TXT и Markdown (`.docx`, `.txt`, `.md`) (`core/doc_importer.py`, без новых зависимостей):**
  - **DOCX:** разбор метаданных (`docProps/core.xml`, `docProps/app.xml`), стилей заголовков (включая русские «Заголовок 1–6»), форматирования, списков, таблиц, встроенных изображений и сносок (`footnotes.xml` / `endnotes.xml` → `<body name="notes">`), а также атомарная обратная запись метаданных в `docProps/core.xml`.
  - **Markdown (`.md`):** разбор YAML frontmatter, заголовков, цитат, списков, таблиц, блоков кода, сносок (`[^1]`) и локальных изображений (с защитой от path-traversal), плюс атомарная обратная запись метаданных в YAML frontmatter.
  - **TXT (`.txt`):** автоопределение кодировки (`UTF-8`, `UTF-16`, `Windows-1251`, `KOI8-R`), извлечение автора/названия из имени файла и авторазбивка на главы.
- **Цветные мини-бейджи форматов и формат-независимое меню очереди:** в правом верхнем углу столбца **«Исходный файл»** отображаются компактные бейджи типа файла (`EPUB`, `EPUB3`, `FB2`, `FB2.ZIP`, `DOCX`, `TXT`, `MD`) в стандартных цветах форматов; пункты контекстного меню и заголовки унифицированы (**«Инспектор книги…»**, **«Сохранить метаданные в исходный файл»**, **«Разложить / переименовать исходные файлы…»**).
- **Watch Folder для `.epub`, `.docx`, `.txt`, `.md` с многоуровневой защитой от зацикливания:** игнорирование вложенной пользовательской папки вывода, регистрация всех сгенерированных файлов в `watch_state.json` со статусом `generated` и защита от переноса при перезаписи на месте (исключает цикл `EPUB → EPUB` / `MD → MD` / `TXT → TXT`).

*_Исправления ошибок и техническое обслуживание_*
- *Безопасность импорта: защита от zip-бомб, path-traversal и XXE/`<!ENTITY>`; проверка DRM в `META-INF/rights.xml` и `META-INF/encryption.xml` с разрешением стандартной обфускации шрифтов; автоисправление FB2 (`repair_book_in_source`) безопасно ограничено форматами `.fb2` и `.zip`, а кнопка ремонта в Инспекторе книги скрывается для не-FB2 форматов.*
- *Открытие `.epub`, `.docx`, `.txt` и `.md` остаётся строго внутри FBC GUI без системного перехвата ОС (macOS `Info.plist` и Windows Inno Setup не изменены).*
- *Добавлены модульные тесты `tests/test_epub_importer.py` и `tests/test_doc_importer.py`, расширен `tests/test_watch_folder.py`. Пройдены `ruff check --select F,E9` (0 ошибок) и **304 unit-теста**.*

---

## 🇬🇧 What's New (English)

### ✨ New Features
- **EPUB / EPUB 3 input format support (`core/epub_importer.py`):** DRM-free `.epub` books can now be added via Drag & Drop, **Add Files**, or folder import. Extracts OPF 2.0/3.0 metadata (title, authors, translators, language, publisher, ISBN, description, genres, `belongs-to-collection` & `calibre:series`), 4-level cover discovery, TOC chapter titles (`nav.xhtml` / `toc.ncx`), HTML5 entities, lists, tables, blockquotes, embedded images (`<binary>`), and EPUB 3 footnotes (`noteref` / `footnote` → `<body name="notes">`).
- **Atomic OPF metadata & cover write-back:** edited metadata and covers are atomically written back into the original `.epub` container in full OCF compliance (`mimetype` first with `ZIP_STORED` and `testzip()` verification).
- **DOCX, TXT & Markdown (`.docx`, `.txt`, `.md`) input support (`core/doc_importer.py`, zero new dependencies):**
  - **DOCX:** parses metadata (`docProps/core.xml`, `docProps/app.xml`), heading styles, inline formatting, lists, tables, embedded images, and footnotes/endnotes (`footnotes.xml` / `endnotes.xml` → `<body name="notes">`), with atomic metadata write-back to `docProps/core.xml`.
  - **Markdown (`.md`):** parses YAML frontmatter, headings, blockquotes, lists, tables, fenced code blocks, footnotes (`[^1]`), and local images (with path-traversal protection), plus atomic YAML frontmatter metadata write-back.
  - **TXT (`.txt`):** automatic encoding detection (`UTF-8`, `UTF-16`, `Windows-1251`, `KOI8-R`), filename author/title inference, and automatic chapter splitting.
- **Color-coded format badges & format-neutral context menu:** compact format badges (`EPUB`, `EPUB3`, `FB2`, `FB2.ZIP`, `DOCX`, `TXT`, `MD`) rendered in the top-right corner of the **Source File** column using standard format colors; context menu and dialog labels unified (**Book Inspector...**, **Save Metadata to Source File**, **Organize / Rename Source Files...**).
- **Watch Folder support for `.epub`, `.docx`, `.txt`, `.md` with multi-layer loop protection:** ignores nested custom output directories, records all generated outputs in `watch_state.json` (`status="generated"`), and guards in-place overwrites to prevent `EPUB → EPUB` / `MD → MD` / `TXT → TXT` loops.

*_Bug Fixes & Maintenance_*
- *Import hardening: zip-bomb, path-traversal, and XXE/`<!ENTITY>` guards; DRM detection (`META-INF/rights.xml`, `META-INF/encryption.xml`) allowing standard font obfuscation; FB2 auto-repair (`repair_book_in_source`) restricted to `.fb2`/`.zip` with the repair button hidden for non-FB2 books in Book Inspector.*
- *Opening `.epub`, `.docx`, `.txt`, and `.md` stays strictly in-app without registering OS-level file associations.*
- *Added `tests/test_epub_importer.py` and `tests/test_doc_importer.py`, expanded `tests/test_watch_folder.py`. Verified with `ruff check --select F,E9` (0 errors) and **304 unit tests**.*
