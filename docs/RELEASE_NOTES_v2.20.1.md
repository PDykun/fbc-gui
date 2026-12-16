# FBC GUI v2.20.1 (build 437)

## Русская версия

**Улучшена работа локальной генерации AI-обложек в Cover Studio (ComfyUI, Flux, Automatic1111 и SD WebUI Forge): добавлены живой прогресс-бар выполнения по WebSocket для ComfyUI, настраиваемый таймаут генерации (с режимом «без общего лимита» и продлеваемым таймаутом простоя), выбор установленных чекпоинтов из настроек, автоподбор модели и понятная диагностика ошибок ComfyUI.**

**Новые возможности и улучшения**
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

**Improved local AI cover generation in Cover Studio (ComfyUI, Flux, Automatic1111, and SD WebUI Forge): added a live ComfyUI WebSocket progress bar, a user-configurable render timeout (with `0` enabling an activity-extended idle timeout), a checkpoint picker in Settings, automatic checkpoint selection, and readable ComfyUI error reporting.**

**New Features & Improvements**
- **Live ComfyUI progress bar in Cover Studio**: during cover rendering, Cover Studio connects to the ComfyUI WebSocket stream to display real-time stages (queued, loading model, sampling step `X/Y (Z%)`, decoding, saving) alongside a progress bar; clicking **Cancel** also requests ComfyUI to interrupt the active job.
- **Configurable image render timeout**: added **Render timeout (sec)** under **Settings → AI & Plugins → Image Generation** (default 600 s fixed total render limit). Setting `0` removes the total cap and enables an idle timeout (600 s) that automatically extends whenever ComfyUI reports new progress steps.
- **Models... picker for local image generators**: added a **Models...** button next to the model field in **Settings → AI & Plugins → Image Generation** to query available checkpoints from local ComfyUI, Flux, Automatic1111, or SD WebUI Forge servers and pick one from a list.
- **Automatic checkpoint selection in ComfyUI**: when the model field is left blank, FBC GUI now queries installed checkpoints on the ComfyUI server and picks an available one automatically (preferring Flux checkpoints when the Flux provider is selected), or displays a clear guidance message if no checkpoints are installed.

**Bug Fixes**
- **Reliable ComfyUI job cancellation**: clicking **Cancel** (or hitting a timeout) now reliably removes the prompt via `POST /queue` and interrupts execution via `POST /interrupt` with `prompt_id` (falling back to empty `POST /interrupt` on older ComfyUI builds), even when cancelled mid-poll on `/history` or `/view`.
- **Dedicated cover rendering timeout**: local image providers are no longer cut short by the 60-second text LLM timeout and now use their own configurable timeout setting.
- **Readable ComfyUI error messages**: checkpoint validation errors (`HTTP 400`) and ComfyUI execution errors are now parsed into clear messages with available checkpoint hints and fail fast instead of polling until timeout.
