# FBC GUI v2.21 (build 446)

## Русская версия

**Добавлена обратная синхронизация прогресса чтения, цитат и заметок с ридеров Kobo, Kindle (USB и MTP), KOReader (включая Wi-Fi сервер KOSync) и reMarkable по SSH, а также просмотр и копирование цитат книг в Библиотеке, режим сохранения исходного имени файла и улучшения локальной генерации AI-обложек в Cover Studio.**

**Новые возможности и улучшения**
- **Обратная синхронизация с ридеров Kobo, Kindle, KOReader и reMarkable**: на вкладке **Ридер** для подключённых USB-, MTP- и reMarkable (SSH) устройств появилась кнопка **«Забрать прогресс»**. Приложение в режиме только чтения считывает прогресс чтения, статусы, цитаты и заметки с устройств Kobo, Kindle (включая современные модели по MTP), KOReader и reMarkable (по SSH), автоматически объединяет несколько источников на одном устройстве, показывает предпросмотр найденных изменений и позволяет выборочно перенести их в трекер чтения Библиотеки.
- **Встроенный сервер KOSync для KOReader по Wi-Fi**: встроенный Wi-Fi / LAN-сервер теперь поддерживает протокол синхронизации прогресса KOReader (KOSync). В окне Wi-Fi-сервера появилась вкладка **KOSync** с адресом и QR-кодом — прогресс чтения с KOReader автоматически синхронизируется с трекером чтения Библиотеки в обе стороны.
- **Просмотр и копирование цитат книг**: в контекстном меню книги в локальной и сетевых библиотеках появился пункт **«Цитаты и заметки...»** со счётчиком сохранённых записей, поиском, удалением и копированием всех цитат книги в буфер обмена в формате Markdown.
- **Резервные копии с цитатами и связями ридеров**: JSON-бэкап состояния чтения теперь сохраняет и восстанавливает также цитаты, заметки и привязки книг к ридерам (с полной обратной совместимостью со старыми резервными копиями).
- **Режим «Не менять» для имени выходного файла**: в разделе **Настройки → Профиль и формат → Шаблон имени выходного файла** появилась опция **«Не менять»**. Конвертер, органайзер и конвертация комиксов сохраняют исходное имя файла без переименования по шаблону.
- **Сохранение исходных имён в корневую папку в Библиотеке**: в настройках источников **Литрес**, **Author.Today**, **OPDS** и **Локальная папка** добавлен режим **«Не менять исходное имя (в корневую папку)»** — книги скачиваются и раскладываются с оригинальным именем файла напрямую в корневую папку источника без создания подпапок и с автоматической защитой от перезаписи одноимённых файлов.
- **Живой прогресс-бар генерации ComfyUI в Cover Studio**: во время рендера обложки Cover Studio подключается к WebSocket-потоку ComfyUI и в реальном времени отображает текущий этап (в очереди, загрузка модели, шаг генерации `X/Y (Z%)`, декодирование, сохранение) вместе с индикатором прогресса; при нажатии **«Отмена»** в ComfyUI также отправляется запрос на прерывание текущего задания.
- **Настраиваемый таймаут генерации изображений**: в разделе **Настройки → AI и плагины → Генерация изображений** появилось поле **«Таймаут генерации (сек)»** (по умолчанию 600 с — общий лимит на весь рендер). При значении `0` общий лимит отключается и включается таймаут простоя (600 с), который автоматически продлевается каждый раз, когда ComfyUI присылает новый шаг прогресса.
- **Кнопка «Модели...» для локальных генераторов изображений**: в разделе **Настройки → AI и плагины → Генерация изображений** рядом с полем модели появилась кнопка **«Модели...»**, которая запрашивает список доступных чекпоинтов у локального сервера ComfyUI, Flux, Automatic1111 или SD WebUI Forge и позволяет выбрать нужный из списка.
- **Автоматический выбор чекпоинта в ComfyUI**: если поле модели оставлено пустым, FBC GUI автоматически запрашивает список установленных чекпоинтов на сервере ComfyUI и выбирает доступный (с приоритетом чекпоинтов Flux при выбранном провайдере Flux), а при отсутствии установленных моделей сразу выводит понятную подсказку.

**Исправления ошибок**
- **Надёжная отмена генерации в ComfyUI**: при нажатии **«Отмена»** (или срабатывании таймаута) FBC GUI гарантированно удаляет задачу из очереди `POST /queue` и отправляет `POST /interrupt` с `prompt_id` (с фолбэком для старых версий ComfyUI), включая отмену во время опроса `/history` или загрузки результата.
- **Изолированный таймаут генерации обложек**: локальные генераторы изображений больше не ограничены коротким таймаутом текстовых LLM-запросов (60 с) — генерация использует собственный настраиваемый лимит ожидания.
- **Понятные сообщения об ошибках ComfyUI**: ошибки валидации чекпоинтов (`HTTP 400`) и ошибки выполнения графа на стороне ComfyUI теперь разбираются и отображаются в читаемом виде с подсказкой доступных моделей и немедленным завершением без ожидания таймаута.

---

## English Version

**Added two-way reading progress, quote, and note sync from Kobo, Kindle (USB and MTP), KOReader (including a built-in Wi-Fi KOSync server), and reMarkable over SSH alongside a per-book Quotes & Notes viewer in the Library, keep-original filename modes, and local AI cover generation improvements in Cover Studio.**

**New Features & Improvements**
- **Pull reading progress and quotes from Kobo, Kindle, KOReader, and reMarkable**: added a **Pull Progress** button on the **Reader** tab for connected USB, MTP, and reMarkable (SSH) e-readers. FBC GUI reads reading progress, statuses, highlights, and notes in strict read-only mode from Kobo, Kindle (including modern MTP-based models), KOReader, and reMarkable over SSH, automatically combines multiple sources on the same device, previews matched changes, and lets you selectively apply them to your Library reading tracker.
- **Built-in KOSync server for KOReader over Wi-Fi**: the built-in Wi-Fi / LAN server now supports KOReader Progress Sync (KOSync). A new **KOSync** tab in the Wi-Fi server dialog provides the ready-to-use URL and QR code, syncing reading progress two-way with your Library reading tracker.
- **Quotes & Notes viewer in Libraries**: added a **Quotes & Notes...** item (with saved entry count) to the book context menu in local and online libraries, featuring search, deletion, and one-click copy to clipboard in Markdown format.
- **Backups include quotes and device links**: reading state JSON backups now include saved quotes, notes, and e-reader book links while remaining backward-compatible with earlier backup files.
- **Keep original filename mode in Settings**: added a **Keep original** option under **Settings → Profile & Format → Output filename template**. The converter, file organizer, and comic conversion preserve the source filename stem instead of renaming from metadata.
- **Keep original filename in root folder for Libraries**: added **Keep original filename (root folder)** in source settings for **Litres**, **Author.Today**, **OPDS**, and **Local Folder** — books are saved with their original filename directly into the library root directory without subfolders, with automatic collision protection.
- **Live ComfyUI progress bar in Cover Studio**: during cover rendering, Cover Studio connects to the ComfyUI WebSocket stream to display real-time stages (queued, loading model, sampling step `X/Y (Z%)`, decoding, saving) alongside a progress bar; clicking **Cancel** also requests ComfyUI to interrupt the active job.
- **Configurable image render timeout**: added **Render timeout (sec)** under **Settings → AI & Plugins → Image Generation** (default 600 s fixed total render limit). Setting `0` removes the total cap and enables an idle timeout (600 s) that automatically extends whenever ComfyUI reports new progress steps.
- **Models... picker for local image generators**: added a **Models...** button next to the model field in **Settings → AI & Plugins → Image Generation** to query available checkpoints from local ComfyUI, Flux, Automatic1111, or SD WebUI Forge servers and pick one from a list.
- **Automatic checkpoint selection in ComfyUI**: when the model field is left blank, FBC GUI now queries installed checkpoints on the ComfyUI server and picks an available one automatically (preferring Flux checkpoints when the Flux provider is selected), or displays a clear guidance message if no checkpoints are installed.

**Bug Fixes**
- **Reliable ComfyUI job cancellation**: clicking **Cancel** (or hitting a timeout) now reliably removes the prompt via `POST /queue` and interrupts execution via `POST /interrupt` with `prompt_id` (falling back to empty `POST /interrupt` on older ComfyUI builds), even when cancelled mid-poll on `/history` or `/view`.
- **Dedicated cover rendering timeout**: local image providers are no longer cut short by the 60-second text LLM timeout and now use their own configurable timeout setting.
- **Readable ComfyUI error messages**: checkpoint validation errors (`HTTP 400`) and ComfyUI execution errors are now parsed into clear messages with available checkpoint hints and fail fast instead of polling until timeout.
