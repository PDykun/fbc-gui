# FBC GUI v2.16 (build 167)

## 🇷🇺 Что нового (Русский)

### ✨ Новые возможности
- **Поддержка входного формата EPUB / EPUB 3 (`core/epub_importer.py`):** файлы `.epub` без DRM теперь можно добавлять в очередь конвертера через Drag & Drop, кнопку **«Добавить файлы»** и рекурсивное добавление папок. Поддерживаются OPF 2.0/3.0 (название, авторы, переводчики, язык, издательство, ISBN, аннотация, жанры, серии `belongs-to-collection` и `calibre:series`), 4-уровневый поиск обложки, заголовки глав из `nav.xhtml` / `toc.ncx`, HTML5-сущности, списки, таблицы, цитаты, встроенные изображения (`<binary>`) и сноски EPUB 3 (`noteref` / `footnote` → `<body name="notes">`).
- **Атомарная обратная запись метаданных и обложки в OPF:** изменённые метаданные и обложка атомарно записываются прямо в исходный `.epub` с соблюдением стандарта OCF (`mimetype` первым без сжатия `ZIP_STORED` и проверкой `testzip()`).
- **Поддержка входных форматов DOCX, TXT и Markdown (`.docx`, `.txt`, `.md`) (`core/doc_importer.py`, без новых зависимостей):**
  - **DOCX:** разбор метаданных (`docProps/core.xml`, `docProps/app.xml`), стилей заголовков (включая русские «Заголовок 1–6»), форматирования, списков, таблиц, встроенных изображений и сносок (`footnotes.xml` / `endnotes.xml` → `<body name="notes">`), а также атомарная обратная запись метаданных в `docProps/core.xml`.
  - **Markdown (`.md`):** разбор YAML frontmatter, заголовков, цитат, списков, таблиц, блоков кода, сносок (`[^1]`) и локальных изображений (с защитой от path-traversal), плюс атомарная обратная запись метаданных в YAML frontmatter.
  - **TXT (`.txt`):** автоопределение кодировки (`UTF-8`, `UTF-16`, `Windows-1251`, `KOI8-R`), извлечение автора/названия из имени файла и авторазбивка на главы.
- **Поддержка входных форматов MOBI / PRC / AZW / AZW3 (`.mobi`, `.prc`, `.azw`, `.azw3`, включая двойные расширения вроде `.mobi.prc`) (`core/mobi_importer.py`, без новых зависимостей):** разбор контейнера PalmDB (`BOOK`/`MOBI` и `TEXt`/`REAd`), распаковка без сжатия, PalmDOC LZ77 и HUFF/CDIC с очисткой служебных хвостов (`extra_data_flags`), извлечение метаданных EXTH (название, автор, издательство, ISBN, аннотация, жанры, язык), обложки и встроенных иллюстраций (`recindex` / `kindle:embed:`), потоков KF8 (`FDST`) и HTML-разметки в FB2 2.1 XML с автоматическим определением DRM.
- **Цветные мини-бейджи форматов и формат-независимое меню очереди:** в правом верхнем углу столбца **«Исходный файл»** отображаются компактные бейджи типа файла (`EPUB`, `EPUB3`, `FB2`, `FB2.ZIP`, `DOCX`, `MOBI`, `AZW3`, `TXT`, `MD`) в стандартных цветах форматов; пункты контекстного меню и заголовки унифицированы (**«Инспектор книги…»**, **«Сохранить метаданные в исходный файл»**, **«Разложить / переименовать исходные файлы…»**).
- **Watch Folder для `.epub`, `.docx`, `.txt`, `.md`, `.mobi`, `.prc`, `.azw`, `.azw3` с многоуровневой защитой от зацикливания:** игнорирование вложенной пользовательской папки вывода, регистрация всех сгенерированных файлов в `watch_state.json` со статусом `generated`, проверка заголовка PalmDB перед чтением и защита от переноса при перезаписи на месте.

*_Исправления ошибок и техническое обслуживание_*
- *Безопасность импорта: защита от zip-бомб, decompression-бомб, path-traversal и XXE/`<!ENTITY>`; проверка DRM в EPUB (`META-INF/rights.xml`, `META-INF/encryption.xml` с разрешением обфускации шрифтов) и в MOBI/AZW (`encryption_type != 0`); автоисправление FB2 (`repair_book_in_source`) безопасно ограничено форматами `.fb2` и `.zip`, а кнопка ремонта в Инспекторе книги скрывается для не-FB2 форматов.*
- *Открытие `.epub`, `.docx`, `.txt`, `.md`, `.mobi`, `.prc`, `.azw` и `.azw3` остаётся строго внутри FBC GUI без системного перехвата ОС (macOS `Info.plist` и Windows Inno Setup не изменены).*
- *Обновлены подсказки в баннере очереди, диалоге выбора файлов и настройках Watch Folder (`locales/ru.json`, `locales/en.json`) с перечислением `MOBI`, `PRC`, `AZW`, `AZW3`; подпись баннера очереди разбита на две строки с переносом (`setWordWrap(True)`), чтобы не увеличивать минимальную ширину окна.*
- *Добавлены модульные тесты `tests/test_epub_importer.py`, `tests/test_doc_importer.py` и `tests/test_mobi_importer.py`, расширен `tests/test_watch_folder.py`. Пройдены `ruff check --select F,E9` (0 ошибок) и **311 unit-тестов**.*

---

## 🇬🇧 What's New (English)

### ✨ New Features
- **EPUB / EPUB 3 input format support (`core/epub_importer.py`):** DRM-free `.epub` books can now be added via Drag & Drop, **Add Files**, or folder import. Extracts OPF 2.0/3.0 metadata (title, authors, translators, language, publisher, ISBN, description, genres, `belongs-to-collection` & `calibre:series`), 4-level cover discovery, TOC chapter titles (`nav.xhtml` / `toc.ncx`), HTML5 entities, lists, tables, blockquotes, embedded images (`<binary>`), and EPUB 3 footnotes (`noteref` / `footnote` → `<body name="notes">`).
- **Atomic OPF metadata & cover write-back:** edited metadata and covers are atomically written back into the original `.epub` container in full OCF compliance (`mimetype` first with `ZIP_STORED` and `testzip()` verification).
- **DOCX, TXT & Markdown (`.docx`, `.txt`, `.md`) input support (`core/doc_importer.py`, zero new dependencies):**
  - **DOCX:** parses metadata (`docProps/core.xml`, `docProps/app.xml`), heading styles, inline formatting, lists, tables, embedded images, and footnotes/endnotes (`footnotes.xml` / `endnotes.xml` → `<body name="notes">`), with atomic metadata write-back to `docProps/core.xml`.
  - **Markdown (`.md`):** parses YAML frontmatter, headings, blockquotes, lists, tables, fenced code blocks, footnotes (`[^1]`), and local images (with path-traversal protection), plus atomic YAML frontmatter metadata write-back.
  - **TXT (`.txt`):** automatic encoding detection (`UTF-8`, `UTF-16`, `Windows-1251`, `KOI8-R`), filename author/title inference, and automatic chapter splitting.
- **MOBI / PRC / AZW / AZW3 input support (`.mobi`, `.prc`, `.azw`, `.azw3`, including double extensions like `.mobi.prc`) (`core/mobi_importer.py`, zero new dependencies):** parses PalmDB (`BOOK`/`MOBI` and `TEXt`/`REAd`) containers, uncompressed, PalmDOC LZ77, and HUFF/CDIC streams with trailing-entry stripping (`extra_data_flags`), extracts EXTH metadata (title, author, publisher, ISBN, annotation, genres, language), cover and embedded images (`recindex` / `kindle:embed:`), KF8 `FDST` flows, and HTML markup into FB2 2.1 XML with DRM detection.
- **Color-coded format badges & format-neutral context menu:** compact format badges (`EPUB`, `EPUB3`, `FB2`, `FB2.ZIP`, `DOCX`, `MOBI`, `AZW3`, `TXT`, `MD`) rendered in the top-right corner of the **Source File** column using standard format colors; context menu and dialog labels unified (**Book Inspector...**, **Save Metadata to Source File**, **Organize / Rename Source Files...**).
- **Watch Folder support for `.epub`, `.docx`, `.txt`, `.md`, `.mobi`, `.prc`, `.azw`, `.azw3` with multi-layer loop protection:** ignores nested custom output directories, validates PalmDB headers before ingest, records all generated outputs in `watch_state.json` (`status="generated"`), and guards in-place overwrites.

*_Bug Fixes & Maintenance_*
- *Import hardening: zip-bomb, decompression-bomb, path-traversal, and XXE/`<!ENTITY>` guards; DRM detection in EPUB (`META-INF/rights.xml`, `META-INF/encryption.xml` allowing font obfuscation) and MOBI/AZW (`encryption_type != 0`); FB2 auto-repair (`repair_book_in_source`) restricted to `.fb2`/`.zip` with the repair button hidden for non-FB2 books in Book Inspector.*
- *Opening `.epub`, `.docx`, `.txt`, `.md`, `.mobi`, `.prc`, `.azw`, and `.azw3` stays strictly in-app without registering OS-level file associations.*
- *Updated queue banner, file picker, and Watch Folder hints (`locales/ru.json`, `locales/en.json`) to list `MOBI`, `PRC`, `AZW`, and `AZW3`; wrapped the queue banner subtitle onto two lines (`setWordWrap(True)`) to keep the minimum window width compact.*
- *Added `tests/test_epub_importer.py`, `tests/test_doc_importer.py`, and `tests/test_mobi_importer.py`, expanded `tests/test_watch_folder.py`. Verified with `ruff check --select F,E9` (0 errors) and **311 unit tests**.*
