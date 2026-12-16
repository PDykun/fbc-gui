# FBC GUI v2.20.1 (build 438)

## Русская версия

**Добавлен режим сохранения исходного имени файла в настройках конвертера и сетевых библиотеках (без переименования и подпапок), а также улучшена работа локальной генерации AI-обложек в Cover Studio.**

**Новые возможности и улучшения**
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

**Added keep-original filename modes for the converter and online/local libraries (preserving original filenames directly in the root folder without subfolders), alongside local AI cover generation improvements in Cover Studio.**

**New Features & Improvements**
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
