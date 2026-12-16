# FBC GUI v2.20.1 (build 435)

## Русская версия

**Улучшена работа локальной генерации AI-обложек в Cover Studio (ComfyUI, Flux, Automatic1111 и SD WebUI Forge): добавлен выбор установленных чекпоинтов из настроек, автоподбор модели при пустом поле, понятная диагностика ошибок ComfyUI и увеличенный таймаут ожидания рендера.**

**Новые возможности и улучшения**
- **Кнопка «Модели...» для локальных генераторов изображений**: в разделе **Настройки → AI и плагины → Генерация изображений** рядом с полем модели появилась кнопка **«Модели...»**, которая запрашивает список доступных чекпоинтов у локального сервера ComfyUI, Flux, Automatic1111 или SD WebUI Forge и позволяет выбрать нужный из списка.
- **Автоматический выбор чекпоинта в ComfyUI**: если поле модели оставлено пустым, FBC GUI автоматически запрашивает список установленных чекпоинтов на сервере ComfyUI и выбирает доступный (с приоритетом чекпоинтов Flux при выбранном провайдере Flux), а при отсутствии установленных моделей сразу выводит понятную подсказку.

**Исправления ошибок**
- **Увеличен таймаут ожидания локальной генерации обложек**: локальные генераторы изображений больше не ограничены коротким таймаутом текстовых LLM-запросов (60 с) — для локального рендера установлен минимальный порог ожидания 5 минут (300 с), а отмена генерации срабатывает мгновенно.
- **Понятные сообщения об ошибках ComfyUI**: ошибки валидации чекпоинтов (`HTTP 400`) и ошибки выполнения графа на стороне ComfyUI теперь разбираются и отображаются в читаемом виде с подсказкой доступных моделей и немедленным завершением без ожидания таймаута.

---

## English Version

**Improved local AI cover generation in Cover Studio (ComfyUI, Flux, Automatic1111, and SD WebUI Forge): added a checkpoint picker in Settings, automatic checkpoint selection when the model field is blank, readable ComfyUI error reporting, and an extended local render timeout.**

**New Features & Improvements**
- **Models... picker for local image generators**: added a **Models...** button next to the model field in **Settings → AI & Plugins → Image Generation** to query available checkpoints from local ComfyUI, Flux, Automatic1111, or SD WebUI Forge servers and pick one from a list.
- **Automatic checkpoint selection in ComfyUI**: when the model field is left blank, FBC GUI now queries installed checkpoints on the ComfyUI server and picks an available one automatically (preferring Flux checkpoints when the Flux provider is selected), or displays a clear guidance message if no checkpoints are installed.

**Bug Fixes**
- **Extended local cover rendering timeout**: local image providers are no longer cut short by the 60-second text LLM timeout — local rendering now waits at least 5 minutes (300 s), and cancelling generation responds immediately.
- **Readable ComfyUI error messages**: checkpoint validation errors (`HTTP 400`) and ComfyUI execution errors are now parsed into clear messages with available checkpoint hints and fail fast instead of polling until timeout.
