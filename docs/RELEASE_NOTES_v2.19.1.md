# FBC GUI v2.19.1 (build 394)

## Русская версия

**Добавлена нативная поддержка ридеров reMarkable во вкладке «Ридер» (включая управление папками и книгами по SSH и Корзину), универсальное дерево папок с навигацией для всех типов ридеров и комплексное улучшение работы с несколькими устройствами.**

**Новые возможности и улучшения**
- **Прямая загрузка, Drag-and-Drop, перемещение и переименование книг и папок во вкладке «Ридер»**: добавлены кнопка **«Загрузить…»** и пункт контекстного меню папки **«Загрузить книги сюда…»** для отправки книг с компьютера напрямую в выбранную папку (USB, MTP и reMarkable), перетаскивание книг мышью из таблицы на папки в дереве (Drag-and-Drop), перемещение и переименование книг и папок (USB-накопители и reMarkable SSH), а также создание и удаление папок и вложенных подпапок.
- **Полноценная работа с reMarkable по SSH, память устройства, Корзина и расширенные настройки**: при выборе транспорта SSH для reMarkable вкладка «Ридер» отображает свободный и общий объём памяти устройства, читает структуру папок и размеры файлов, сохраняет исходное расширение (`.epub`/`.pdf`) при скачивании, поддерживает **Корзину** (удаление, просмотр, восстановление, безвозвратное удаление, **«Очистить корзину»**) и кнопку **«Обновить интерфейс»**. В настройках доставки reMarkable добавлены SSH-порт, отображение и сброс целевой папки загрузки, автоперезапуск интерфейса после отправки и мгновенная синхронизация вкладки «Ридер» при смене транспорта.
- **Дерево папок и навигация во вкладке «Ридер»**: в левой части вкладки «Ридер» появилась сворачиваемая по ширине панель со структурой папок подключённого устройства (работает для USB-накопителей, MTP-ридеров и reMarkable, включая пустые папки). Папки с вложенными подпапками отмечены наглядными индикаторами раскрытия (`+` / `−`). По правому клику на любую папку (или корень) можно назначить её целевой папкой для загрузки книг (активная целевая папка выделяется акцентом и жирным шрифтом; для reMarkable используется при доставке по SSH). Поддерживаются разделы «Все книги» и «Корень (/)», счётчики книг на каждой папке, переключатель «Включать подпапки», совместная работа с поиском и запоминание ширины панели между запусками.
- **Отображение активного пресета и профиля на вкладке «Ридер» + быстрый выбор пресета**: в шапке вкладки «Ридер» и в баннере «Конвертера» добавлен компактный селектор пресетов, синхронизированный с Настройками.
- **Обнаружение несоответствия ридера и переключение в 1 клик**: если подключённый физический ридер (например, Kindle) отличается от активного профиля/пресета (например, reMarkable) или конфликтует с выбранным способом доставки, на вкладках «Ридер» и «Конвертер» появляется ненавязчивый баннер предупреждения с кнопкой переключения на подходящий пресет/профиль в один клик.
- **Привязка пресетов к конкретным ридерам**: приложение запоминает выбранный пользователем пресет для каждого подключённого устройства и семейства ридеров, предлагая именно его при следующем подключении.
- **Умная проверка перед отправкой на ридер**: перед конвертацией и отправкой по USB/MTP/USB Web проверяется соответствие подключённого устройства активному профилю с предложением переключиться в 1 клик.
- **Улучшенные подсказки подсветки «На ридере»**: тултипы подсвеченных книг в Конвертере, Библиотеке INPX и сетевых библиотеках указывают имя подключённого ридера и предупреждают о несоответствии активного профиля.
- **Пассивное обнаружение reMarkable по USB на Windows**: добавлена фоновая проверка USB-веб-интерфейса (`10.11.99.1`) на Windows, аналогично macOS.

**Исправления ошибок**
- **Ширина быстрого выбора пресетов и выпадающих списков**: названия пресетов в быстром селекторе на вкладках «Конвертер» и «Ридер», а также пункты раскрытых выпадающих списков больше не обрезаются посередине — список автоматически расширяется по длине самого широкого пункта.
- **Поддержка reMarkable во вкладке «Ридер»**: при подключении reMarkable (включая Paper Pro) по USB вкладка «Ридер» автоматически появляется с типом устройства `(reMarkable)` и читает список книг через встроенный USB-веб-интерфейс (`10.11.99.1`), без ошибочной попытки подключения по MTP. Поддерживаются рекурсивный просмотр папок, поиск, подсветка «На ридере» в Конвертере и Библиотеке, а также сохранение копий книг на компьютер.

---

## English Version

**Added native reMarkable support in the Reader tab (including SSH folder/book management and Trash), a universal folder tree with navigation for all e-reader types, and a complete multi-device e-reader workflow.**

**New Features & Improvements**
- **Direct Upload, Drag-and-Drop, Moving & Renaming Books and Folders in the Reader Tab**: added an **Upload…** button and folder context action **Upload books here…** to send local books straight into the selected folder (USB, MTP, and reMarkable), drag-and-drop from the book table onto folders in the tree, moving and renaming books and folders (USB drives and reMarkable over SSH), plus creating and deleting folders and subfolders.
- **Full reMarkable SSH Support, Device Storage, Trash & Enhanced Settings**: over SSH, the Reader tab displays free/total device storage, reads folder structure and file sizes, preserves original `.epub`/`.pdf` extensions when downloading, supports **Trash** (trash, browse, restore, permanently delete, **Empty Trash**), and **Reload UI**. reMarkable delivery settings now include a custom SSH port, target folder display with one-click reset to Root, optional automatic UI reload after upload, and live Reader tab synchronization when switching transport.
- **Folder Tree & Navigation in the Reader Tab**: added a resizable left folder tree panel to the Reader tab for all connected devices (USB drives, MTP e-readers, and reMarkable, including empty folders). Folders containing subfolders display clear expand/collapse (`+` / `−`) indicators, and right-clicking any folder (or Root) lets you assign it as the target upload folder (highlighted in bold with an accent icon; used for reMarkable over SSH). Includes **All books** and **Root (/)** views, per-folder book counters, an **Include subfolders** toggle, seamless integration with search, and persisted panel width across restarts.
- **Active Preset & Profile Display + Quick Preset Switcher**: added active preset/profile display in the Reader tab header and a compact preset switcher combo in both the Reader and Converter headers, kept in sync with Settings.
- **Device Mismatch Detection & One-Click Switching**: when a connected physical e-reader (e.g., Kindle) does not match the active profile/preset (e.g., reMarkable) or conflicts with the selected delivery mode, a subtle warning banner appears in both Reader and Converter tabs with a one-click button to switch to the recommended preset or profile.
- **Per-Device Preset Bindings**: remembers the user's chosen preset per connected device and device family, recommending it first on future connections.
- **Pre-Send Device Mismatch Guard**: checks physical reader compatibility before converting/sending over USB/MTP/USB Web and offers to switch before sending.
- **Enhanced "On Reader" Tooltips**: highlighted books in Converter, INPX Library, and Online Libraries now show the connected device name and note profile mismatches.
- **Passive Windows reMarkable USB Detection**: added background USB Web (`10.11.99.1`) probing on Windows alongside macOS.

**Bug Fixes**
- **Quick Preset Selector & Dropdown Popup Width**: preset names in the quick selector on the Converter and Reader tabs and items inside open dropdown lists are no longer clipped or middle-elided — dropdown menus now expand automatically to fit the widest item.
- **reMarkable Support in the Reader Tab**: when a reMarkable tablet (including Paper Pro) is connected over USB, the Reader tab now appears as `(reMarkable)` and loads the book catalog via the built-in USB Web interface (`10.11.99.1`) instead of failing with an MTP error. Supports recursive folder browsing, search, "On reader" highlighting in Converter and Library, and saving copies of books to your computer.
