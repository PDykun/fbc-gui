# FBC GUI v2.16 (Build 163) — Release Notes

## 🇷🇺 Что нового (Русский)

### Поддержка входного формата EPUB / EPUB 3
- **Встроенный импортёр `EPUB 2 / EPUB 3 → FB2 2.1 XML` (`core/epub_importer.py`):** файлы `.epub` без DRM теперь можно добавлять в очередь конвертера через Drag & Drop, кнопку **«Добавить файлы»** (`*.fb2 *.zip *.epub`) и рекурсивное добавление папок, а затем полноценно редактировать метаданные, применять визуальные стили CSS, просматривать книжный разворот в **Превью**, оптимизировать изображения под E Ink и конвертировать в любой из 10 выходных форматов (`EPUB2/3`, `KEPUB`, `AZW3`, `KFX`, `PDF`, `TXT`, `MD`).
- **Полный разбор структуры EPUB:** извлечение метаданных OPF 2.0/3.0 (название, авторы, переводчики, язык, издательство, ISBN, аннотация, жанры, серии `belongs-to-collection` и `calibre:series`), 4-уровневое определение обложки, заголовки глав из `nav.xhtml` / `toc.ncx`, HTML5-сущности (`&nbsp;`, `&mdash;`), списки, таблицы, цитаты, встроенные изображения (`<binary>`) и сноски EPUB 3 (`epub:type="noteref"` / `footnote` → `<body name="notes">`).
- **Безопасность и целостность:** защита от zip-бомб и path-traversal, блокировка XXE/`<!ENTITY>`, аккуратная проверка `META-INF/encryption.xml` и `META-INF/rights.xml` (книги с DRM отклоняются с понятным сообщением в журнале без прерывания пакета, а стандартная обфускация шрифтов `.ttf/.otf/.woff/.woff2` разрешена). Автоисправление FB2 (`repair_book_in_source`) безопасно защищено от перезаписи `.epub`.
- **Без системного перехвата ОС:** открытие `.epub` работает только внутри FBC GUI; системные ассоциации macOS (`Info.plist`) и Windows (Inno Setup) не изменены.

### Атомарная обратная запись метаданных и обложки в OPF
- **Сохранение обратно в исходный `.epub`:** изменённые метаданные (название, автор, серия и номер в обеих схемах `calibre:series` + EPUB 3 `belongs-to-collection`, язык, издательство, ISBN, аннотация, жанры, переводчик) и новая/обновлённая обложка атомарно записываются прямо в OPF и ZIP-контейнер исходного `.epub` с соблюдением стандарта OCF (`mimetype` первым без сжатия `ZIP_STORED` и проверкой `testzip()`).

### Поддержка `.epub` в папках наблюдения (Watch Folder) с защитой от зацикливания
- **`.epub` в Watch Folder:** папки автоконвертации теперь принимают `.fb2`, `.zip` и `.epub` с проверкой целостности ZIP для `.epub` перед стартом конвертации.
- **Многоуровневая защита от замкнутого круга `EPUB → EPUB`:**
  1. Если пользовательская папка вывода `output_dir` является подпапкой отслеживаемой папки, все файлы внутри неё автоматически игнорируются сканером.
  2. Все сгенерированные файлы из `converted_files` регистрируются в `WatchStateStore` (`watch_state.json`) со статусом `generated`, поэтому даже при `output_dir == watch_folder` и `post_action == "keep"` готовые `.epub` / `.kepub.epub` не запускают повторную конвертацию.
  3. При перезаписи выходного файла поверх исходника на месте (`output == src`) пост-действие не переносит результат в `Processed/`, а в `WatchStateStore` записывается обновлённая сигнатура файла.

### Тестирование и качество кода
- Добавлен набор модульных тестов `tests/test_epub_importer.py` и расширен `tests/test_watch_folder.py`.
- Пройдены `ruff check --select F,E9` (0 ошибок) и **298 unit-тестов**.

---

## 🇬🇧 What's New (English)

### EPUB / EPUB 3 Input Format Support
- **Built-in `EPUB 2 / EPUB 3 → FB2 2.1 XML` importer (`core/epub_importer.py`):** DRM-free `.epub` books can now be added via Drag & Drop, **Add Files** (`*.fb2 *.zip *.epub`), or folder import, enabling full metadata editing, visual CSS styling, live 2-page **Preview**, E Ink image optimization, and conversion to all 10 output formats (`EPUB2/3`, `KEPUB`, `AZW3`, `KFX`, `PDF`, `TXT`, `MD`).
- **Rich EPUB structure extraction:** parses OPF 2.0/3.0 metadata (title, authors, translators, language, publisher, ISBN, description, subjects/genres, `belongs-to-collection` & `calibre:series`), 4-level cover discovery, TOC chapter titles (`nav.xhtml` / `toc.ncx`), HTML5 named entities, lists, tables, blockquotes, embedded images (`<binary>`), and EPUB 3 footnotes (`noteref` + `footnote` → `<body name="notes">`).
- **Security & safety guards:** zip-bomb and path-traversal limits, XXE/`<!ENTITY>` rejection, and DRM detection (`META-INF/rights.xml` & `META-INF/encryption.xml` rejecting encrypted content while allowing standard font obfuscation on `.ttf/.otf/.woff/.woff2`). FB2 auto-repair (`repair_book_in_source`) safely refuses `.epub` files.
- **In-app only (no OS-level interception):** `.epub` opening stays strictly inside FBC GUI without modifying macOS `Info.plist` or Windows Inno Setup file associations.

### Atomic OPF Metadata & Cover Write-Back
- **Save changes back to source `.epub`:** edited metadata (title, author, series/index in both `calibre:series` and EPUB 3 `belongs-to-collection`, language, publisher, ISBN, annotation, genres, translator) and replaced or newly added covers are atomically written back into the `.epub` container in full OCF compliance (`mimetype` first with `ZIP_STORED` and `testzip()` verification).

### Watch Folder `.epub` Support with `EPUB → EPUB` Loop Protection
- **`.epub` in Watch Folders:** Watch Folders now monitor `.fb2`, `.zip`, and `.epub` files with ZIP integrity verification before conversion starts.
- **Multi-layer `EPUB → EPUB` loop prevention:**
  1. Any custom `output_dir` nested inside a watched folder is automatically ignored by the scanner.
  2. All generated outputs in `converted_files` are recorded in `WatchStateStore` (`watch_state.json`) with `status="generated"`, preventing re-conversion even when `output_dir == watch_folder` and `post_action == "keep"`.
  3. In-place overwrites (`output == src`) skip moving the file to `Processed/` and refresh the recorded size/mtime signature.

### Testing & Verification
- Added `tests/test_epub_importer.py` and expanded `tests/test_watch_folder.py`.
- Verified with `ruff check --select F,E9` (0 errors) and **298 unit tests**.
