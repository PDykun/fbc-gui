# FBC GUI v2.19.1 (build 392)

## Русская версия

**Добавлена нативная поддержка ридеров reMarkable во вкладке «Ридер» (включая управление папками и книгами по SSH и Корзину), универсальное дерево папок с навигацией для всех типов ридеров и комплексное улучшение работы с несколькими устройствами.**

**Новые возможности и улучшения**
- **Перемещение и переименование книг, управление папками во вкладке «Ридер» (USB, MTP и reMarkable SSH)**: прямо из контекстного меню таблицы книг можно переносить книги в другую папку (включая корень) и переименовывать книги (для USB-накопителей и reMarkable по SSH, с сохранением расширения и переносом сопутствующих файлов), а в дереве папок — создавать новые папки и вложенные подпапки, переименовывать и удалять их.
- **Полноценная работа с reMarkable по SSH, Корзина и расширенные настройки**: при выборе транспорта SSH для reMarkable вкладка «Ридер» читает структуру папок, размеры файлов и их расположение, поддерживает удаление книг и папок в **Корзину**, просмотр Корзины, восстановление элементов, безвозвратное удаление, пункт **«Очистить корзину»** и кнопку **«Обновить интерфейс»**. В разделе настроек доставки reMarkable добавлены указание SSH-порта, отображение и сброс целевой папки загрузки, опция автоматического перезапуска интерфейса после отправки книг и мгновенное обновление вкладки «Ридер» при смене транспорта.
- **Дерево папок и навигация во вкладке «Ридер»**: в левой части вкладки «Ридер» появилась сворачиваемая по ширине панель со структурой папок подключённого устройства (работает для USB-накопителей, MTP-ридеров и reMarkable, включая пустые папки). Папки с вложенными подпапками отмечены наглядными индикаторами раскрытия (`+` / `−`). По правому клику на любую папку (или корень) можно назначить её целевой папкой для загрузки книг (активная целевая папка выделяется акцентом и жирным шрифтом; для reMarkable используется при доставке по SSH). Поддерживаются разделы «Все книги» и «Корень (/)», счётчики книг на каждой папке, переключатель «Включать подпапки», совместная работа с поиском и запоминание ширины панели между запусками.
- **Отображение активного пресета и профиля на вкладке «Ридер» + быстрый выбор пресета**: в шапке вкладки «Ридер» и в баннере «Конвертера» добавлен компактный селектор пресетов, синхронизированный с Настройками.
- **Обнаружение несоответствия ридера и переключение в 1 клик**: если подключённый физический ридер (например, Kindle) отличается от активного профиля/пресета (например, reMarkable) или конфликтует с выбранным способом доставки, на вкладках «Ридер» и «Конвертер» появляется ненавязчивый баннер предупреждения с кнопкой переключения на подходящий пресет/профиль в один клик.
- **Привязка пресетов к конкретным ридерам**: приложение запоминает выбранный пользователем пресет для каждого подключённого устройства и семейства ридеров, предлагая именно его при следующем подключении.
- **Умная проверка перед отправкой на ридер**: перед конвертацией и отправкой по USB/MTP/USB Web проверяется соответствие подключённого устройства активному профилю с предложением переключиться в 1 клик.
- **Улучшенные подсказки подсветки «На ридере»**: тултипы подсвеченных книг в Конвертере, Библиотеке INPX и сетевых библиотеках указывают имя подключённого ридера и предупреждают о несоответствии активного профиля.
- **Пассивное обнаружение reMarkable по USB на Windows**: добавлена фоновая проверка USB-веб-интерфейса (`10.11.99.1`) на Windows, аналогично macOS.

**Исправления ошибок**
- **Поддержка reMarkable во вкладке «Ридер»**: при подключении reMarkable (включая Paper Pro) по USB вкладка «Ридер» автоматически появляется с типом устройства `(reMarkable)` и читает список книг через встроенный USB-веб-интерфейс (`10.11.99.1`), без ошибочной попытки подключения по MTP. Поддерживаются рекурсивный просмотр папок, поиск, подсветка «На ридере» в Конвертере и Библиотеке, а также сохранение копий книг на компьютер.

---

## English Version

**Added native reMarkable support in the Reader tab (including SSH folder/book management and Trash), a universal folder tree with navigation for all e-reader types, and a complete multi-device e-reader workflow.**

**New Features & Improvements**
- **Moving & Renaming Books and Folder Management in the Reader Tab (USB, MTP & reMarkable SSH)**: move books to another folder (including Root) and rename books directly from the book table context menu (for USB drives and reMarkable over SSH, preserving extensions and sidecar files), and create, rename, or delete folders and subfolders in the folder tree.
- **Full reMarkable SSH Support, Trash & Enhanced Settings**: when reMarkable is configured for SSH transport, the Reader tab reads folder structure and file sizes, supports moving books and folders to **Trash**, browsing Trash, restoring items, permanently deleting items, **Empty Trash**, and **Reload UI**. reMarkable delivery settings now include a custom SSH port, target folder display with one-click reset to Root, optional automatic UI reload after upload, and live Reader tab synchronization when switching transport.
- **Folder Tree & Navigation in the Reader Tab**: added a resizable left folder tree panel to the Reader tab for all connected devices (USB drives, MTP e-readers, and reMarkable, including empty folders). Folders containing subfolders display clear expand/collapse (`+` / `−`) indicators, and right-clicking any folder (or Root) lets you assign it as the target upload folder (highlighted in bold with an accent icon; used for reMarkable over SSH). Includes **All books** and **Root (/)** views, per-folder book counters, an **Include subfolders** toggle, seamless integration with search, and persisted panel width across restarts.
- **Active Preset & Profile Display + Quick Preset Switcher**: added active preset/profile display in the Reader tab header and a compact preset switcher combo in both the Reader and Converter headers, kept in sync with Settings.
- **Device Mismatch Detection & One-Click Switching**: when a connected physical e-reader (e.g., Kindle) does not match the active profile/preset (e.g., reMarkable) or conflicts with the selected delivery mode, a subtle warning banner appears in both Reader and Converter tabs with a one-click button to switch to the recommended preset or profile.
- **Per-Device Preset Bindings**: remembers the user's chosen preset per connected device and device family, recommending it first on future connections.
- **Pre-Send Device Mismatch Guard**: checks physical reader compatibility before converting/sending over USB/MTP/USB Web and offers to switch before sending.
- **Enhanced "On Reader" Tooltips**: highlighted books in Converter, INPX Library, and Online Libraries now show the connected device name and note profile mismatches.
- **Passive Windows reMarkable USB Detection**: added background USB Web (`10.11.99.1`) probing on Windows alongside macOS.

**Bug Fixes**
- **reMarkable Support in the Reader Tab**: when a reMarkable tablet (including Paper Pro) is connected over USB, the Reader tab now appears as `(reMarkable)` and loads the book catalog via the built-in USB Web interface (`10.11.99.1`) instead of failing with an MTP error. Supports recursive folder browsing, search, "On reader" highlighting in Converter and Library, and saving copies of books to your computer.
