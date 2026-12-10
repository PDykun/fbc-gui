# FBC GUI v2.18 (build 320)

## 🇷🇺 Что нового (Русский)

### Новые функции
- **Приоритет метаданных из библиотеки** — при передаче книг из локальной или сетевой библиотеки (а также через OPDS) можно выбрать источник метаданных: приоритет каталога, дозаполнение пустых полей или данные из файла; при этом аннотация, переводчик, издатель и ISBN сохраняются, а в очереди можно переключить источник для любой книги с поддержкой отмены и повтора.
- **Консольный режим (CLI)** — добавлен консольный интерфейс без графической оболочки для пакетной конвертации, наблюдения за папками, запуска LAN/OPDS-сервера, генерации глоссариев X-Ray и создания аудиокниг.
- **Умное обновление пресетов и настроек** — при обновлении приложения встроенные пресеты и настройки автоматически получают новые параметры без потери ваших ручных правок, с резервным копированием и кратким отчётом.
- **Подготовка иллюстраций для чёрно-белых E Ink** — во всех монохромных профилях и пресетах по умолчанию включено преобразование изображений в оттенки серого, а выбор типа экрана в «Стилях» автоматически синхронизирует этот параметр.

### ИИ и озвучка
- **Озвучка книг в аудиокниги (.m4b)** — создание аудиокниг с главами, выбором скорости и автогенерацией обложки через Cover Studio; поддерживаются популярные локальные и облачные движки (Qwen3-TTS, F5-TTS Russian, Chatterbox, XTTS v2, Kokoro, Ollama TTS, Piper, Silero, Edge-TTS и системный голос), клонирование голоса по эталонному образцу, возобновление прерванной озвучки и выравнивание громкости.
- **Профессиональный режим озвучки и редактор сценария** — подготовка текста через ИИ с сохранением структуры книги (диалоги, стихи, эпиграфы, паузы и ударения в омографах), многоголосая озвучка мужских и женских реплик и интерактивный редактор сценария глав перед запуском синтеза.
- **Менеджер голосов, моделей и локальных TTS-серверов** — установка голосов Piper в один клик, выбор и скачивание моделей Ollama прямо из настроек, а также мастер развёртывания локальных TTS-серверов.
- **Глоссарий X-Ray и подсказки Word Wise** — поглавный анализ книги (через ИИ или офлайн) для создания справочника персонажей, локаций и терминов без спойлеров к последующим главам, а также словарь редких слов; встраивается в книгу для любых ридеров и экспортируется в формат X-Ray для Kindle.
- **ИИ-иллюстрации в Cover Studio и защита контрастности для E Ink** — генерация фоновых иллюстраций по аннотации и жанру с единым стилем для книг одной серии, новый шаблон «Арт-постер» и автоматический контроль читаемости текста на экранах E Ink.
- **Гибкое управление ИИ-сервисами** — добавлен раздел настроек «AI и плагины» с отдельными переключателями для языковой модели, генерации обложек и озвучки, настройкой окна контекста Ollama и подробными руководствами.

### Онлайн-библиотеки
- **Поддержка Литрес и OPDS-каталогов** — во вкладке «Библиотека» появилась сворачиваемая панель источников для работы с купленными DRM-free книгами Литрес и любыми OPDS-каталогами, включая локальные сетевые библиотеки.
- **Встроенный вход в Литрес** — авторизация проходит через встроенное окно браузера без ручного копирования данных сессии.
- **Синхронизация, поиск и пакетная загрузка** — просмотр каталога, фильтрация (все, в облаке, скачанные, DRM), пакетное скачивание с автоматической раскладкой по папкам и быстрая передача книг в Конвертер.
- **Связь с подключённым ридером** — подсветка книг, которые уже есть на устройстве, фильтр «На ридере» и прямая отправка скачанных книг на ридер; в офлайн-режиме наличие локальных файлов проверяется автоматически.

### Интерфейс и UX
- **Чекбоксы выбора книг в Конвертере** — добавлены флажки для выбора отдельных книг и «Выбрать все» в заголовке таблицы с учётом фильтров и поддержкой клавиши `Space`; пакетные действия работают с отмеченными книгами, а счётчик на кнопке «Конвертировать» всегда показывает точное число выбранных книг.
- **Объединённый режим «Стили и предпросмотр»** — живой предпросмотр книги встроен справа от редактора стилей с настраиваемым разделителем и кнопкой полноэкранного режима.
- **Обновлённый дизайн, темы и иконки** — переработаны все 4 темы оформления и иконка приложения, внедрены единые векторные иконки, компактные таблицы, скруглённые выпадающие списки, единые бейджи-счётчики на вкладках и кнопках и обновлённая страница «О программе».
- **Удобство работы с очередью и навигацией** — контекстная панель действий под таблицей Конвертера, настройка видимых колонок через правый клик по шапке, неблокирующие уведомления с кнопкой «Отменить», полноэкранный оверлей перетаскивания файлов и удобные горячие клавиши (`Cmd/Ctrl+F`, `Cmd/Ctrl+,`, `Cmd/Ctrl+Enter`).
- **Сохранение рабочего состояния** — запоминаются размеры окна, положение разделителей и ширина колонок, а смена языка интерфейса сохраняет открытую вкладку, фильтры и выбранные книги.

### Исправления и оптимизация
- **Стабильность ИИ-диалогов** — устранено падение приложения при отмене или закрытии окон генерации X-Ray, обложек и аудиокниг во время активного сетевого запроса.
- **Исправления работы с Литрес** — исправлены загрузка полного каталога «Мои книги», постраничная подгрузка, определение форматов, скачивание книг и сохранение сессии на macOS.
- **Исправления озвучки и голосов TTS** — улучшена работа списка голосов и клонирования в Qwen3-TTS, добавлена корректная передача ударений для русских моделей и устранено обрезание окончаний фраз.
- **Исправления интерфейса и прокрутки** — убраны случайные переключения списков и числовых полей при прокрутке страниц, исправлены выпадающие меню на macOS, перенос длинных названий в окне редактирования на Windows, смещение шапок таблиц и дерева при смене темы, а также отображение иконок на неактивных кнопках.
- **Совместимость и надёжность** — исправлена работа консольной озвучки на Windows с не-UTF-8 кодировкой терминала, усилена безопасность загрузки файлов и архивов, проведена общая оптимизация приложения.

---

## 🇬🇧 What's New (English)

### New Features
- **Library Metadata Priority** — when sending books from a local or online library (or via OPDS), you can choose how metadata is applied: library priority, fill missing fields only, or file metadata only; rich fields such as annotations, translators, publisher, and ISBN are preserved, and any book in the queue can be switched between sources with Undo/Redo.
- **Headless Command-Line Interface (CLI)** — added a Qt-free CLI for batch conversion, folder watching, running the LAN/OPDS server, generating X-Ray glossaries, and creating audiobooks.
- **Smart Preset & Settings Upgrades** — built-in presets and settings automatically receive new options on update without overwriting your personal edits, backed by automatic backups and a brief upgrade summary.
- **Grayscale Preparation for Monochrome E Ink** — monochrome device profiles and built-in presets now enable grayscale image conversion by default, and switching between monochrome and color screen types in Styles keeps this option in sync.

### AI & Audiobooks
- **Audiobook Export (.m4b)** — narrate books into chaptered audiobooks with adjustable speed and automatic Cover Studio artwork; supports popular local and cloud TTS engines (Qwen3-TTS, F5-TTS Russian, Chatterbox, XTTS v2, Kokoro, Ollama TTS, Piper, Silero, Edge-TTS, and system speech), voice cloning from reference samples, resumable chapter narration, and loudness normalization.
- **Professional Narration Mode & Script Editor** — multi-stage AI text preparation that preserves book structure (dialogues, poetry, epigraphs, pauses, and homograph stress), multi-voice narration for male and female dialogue roles, and an interactive chapter script editor before synthesis.
- **Voice, Model & Local TTS Server Manager** — one-click Piper voice downloads, in-app Ollama model picker and downloader, and a guided setup wizard for deploying local TTS servers.
- **X-Ray Glossary & Word Wise Hints** — chapter-by-chapter analysis (via AI or offline) to build a spoiler-free character, location, and term glossary plus a rare-word vocabulary; embeds directly into books for any e-reader and exports to native Kindle X-Ray format.
- **AI Artwork in Cover Studio & E Ink Contrast Guard** — generate cover backgrounds from the book's blurb and genre with consistent series styling, a new “Art Poster” template, and automatic text-contrast protection for E Ink screens.
- **Flexible AI Service Controls** — added an “AI & Plugins” settings section with independent toggles for the language model, cover generation, and TTS narration, configurable Ollama context size, and step-by-step setup guides.

### Online Libraries
- **LitRes & OPDS Catalog Support** — added a collapsible sources rail inside the Library tab for accessing purchased DRM-free LitRes books and any OPDS catalogs, including local network libraries.
- **Built-In LitRes Sign-In** — sign in directly through an embedded browser window without manually copying session credentials.
- **Catalog Sync, Search & Batch Downloads** — browse and search remote catalogs, filter by status (All, Cloud, Downloaded, DRM), batch-download books into organized folders, and send downloaded books straight to the Converter.
- **Connected E-Reader Integration** — highlights books already present on your connected e-reader, adds an “On Reader” filter, and lets you send downloaded books directly to the device; local file availability is verified automatically offline.

### UI & UX
- **Converter Book Selection Checkboxes** — added per-book checkboxes and a “Select All” header checkbox that respects active filters and supports the `Space` key; batch actions operate on checked books, and the Convert button badge always displays the exact selected count.
- **Unified Styles & Preview Split View** — live book preview now sits beside the style editor with a resizable splitter and a full-screen preview toggle.
- **Refreshed Design, Themes & Icons** — redesigned all 4 themes and the application icon, unified monochrome vector icons, tightened table rows, added rounded dropdown menus and consistent pill badges across tabs and buttons, and refreshed the About page.
- **Streamlined Queue & Navigation** — added a contextual action bar below the Converter table, column visibility toggles via the table header context menu, non-blocking notifications with one-click Undo, a full-window drag-and-drop overlay, and handy shortcuts (`Cmd/Ctrl+F`, `Cmd/Ctrl+,`, `Cmd/Ctrl+Enter`).
- **Workspace State Persistence** — window geometry, splitter positions, and column widths are remembered across sessions, and switching the interface language preserves your active tab, filters, and selected books.

### Fixes & Improvements
- **AI Dialog Stability** — fixed an application crash when canceling or closing X-Ray, Cover Studio, or Audiobook dialogs while a network request is still in progress.
- **LitRes Reliability Fixes** — fixed full “My Books” catalog loading, multi-page pagination, format detection, book downloads, and session persistence on macOS.
- **TTS & Voice Improvements** — fixed voice listing and cloning behavior in Qwen3-TTS, improved Russian stress handling, and prevented clipped phrase endings.
- **UI & Scrolling Fixes** — prevented accidental dropdown and number-field changes while scrolling pages, fixed macOS dropdown menus, resolved long-title wrapping in the Windows book edit dialog, fixed table and tree header alignment on theme switches, and fixed icon visibility on disabled buttons.
- **Cross-Platform Compatibility & Hardening** — fixed CLI audiobook export on Windows terminals with non-UTF-8 encodings, strengthened download and archive security, and performed broad codebase cleanup and optimization.
