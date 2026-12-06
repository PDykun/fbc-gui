# FBC GUI v2.18 (build 243)

## 🇷🇺 Что нового (Русский)

**✨ Новые возможности**
- **AI-генерация фоновой иллюстрации внутри Cover Studio и E Ink Contrast Guard** (`core/cover_ai.py`, `core/cover_studio.py`, `ui/dialogs/cover_studio.py`, `ui/controllers/queue_controller.py`, `ui/dialogs/book_edit.py`, `locales/ru.json`, `locales/en.json`):
  - В Cover Studio добавлена опциональная секция **«AI-фон (опционально)»** с выбором художественного стиля (*Авто по жанру*, *Живопись*, *Гравюра для E Ink*, *Sci-Fi арт*, *Акварель*, *Минимализм*), автогенерацией промпта **«Из аннотации»** (через настроенную LLM или детерминированный жанровый фолбэк с запретом текста/водяных знаков), детерминированным `seed` по названию серии для единого стиля цикла и фоновой генерацией через **ComfyUI**, **Automatic1111 / Forge** или **OpenAI Images** с кнопкой отмены и кэшированием PNG в `ai_cache.sqlite` (переключение шрифтов, шаблонов и симуляции E Ink работает мгновенно без повторной генерации).
  - Добавлен 6-й шаблон обложки **«Арт-постер» (`illustrated_poster`)** с открытой зоной под иллюстрацию и контрастной нижней полосой типографики, а также встроенный **E Ink Contrast Guard** (автоматический расчёт WCAG-контраста в текстовых зонах с усилением защитной подложки до `≥ 7:1` и опциональным тонированием цветом серии для Carta / Kaleido 3 / Gallery 3).
- **Фундамент опционального интеллектуального слоя (`core/ai/*`) и категория настроек «AI и плагины»** (`core/ai/__init__.py`, `core/ai/http.py`, `core/ai/cache.py`, `core/ai/client.py`, `core/config.py`, `ui/pages/settings_page.py`, `ui/controllers/settings_controller.py`, `fbc_gui.py`): добавлен модульный фундамент для AI-модулей без утяжеления базового дистрибутива — HTTP-клиент на stdlib с SSRF-защитой, пересобираемый SQLite-кэш `ai_cache.sqlite`, единый адаптер провайдеров LLM (**Ollama**, **LM Studio / OpenAI-совместимый**, **OpenAI**, **OpenRouter**, **Google Gemini**) и генераторов изображений (**ComfyUI**, **Automatic1111 / Forge**, **OpenAI Images**), хранение API-ключей в системном Keychain / `keyring` (и фолбэк на `FBC_LLM_API_KEY` / `FBC_IMAGE_API_KEY`). На вкладке «Настройки» добавлена 8-я категория **«AI и плагины»**.
- **Linux / Headless CLI (`fbc_cli.py`) и отвязка `core/` от `PyQt6`** (`fbc_cli.py`, `requirements-headless.txt`, `core/i18n.py`, `core/watch_folder.py`): сделаны опциональными импорты `PyQt6` в `core/i18n.py` и `core/watch_folder.py`, добавлен консольный интерфейс `fbc_cli.py` без зависимости от Qt (`convert`, `watch`, `serve`, `ai-check`, `--version`) и минимальный `requirements-headless.txt`.

*_Исправления ошибок и техническое обслуживание_*
- *Версия приложения обновлена до `2.18` (`build 243`) в `core/version.py`, обновлены руководства (`docs/USER_GUIDE_RU.md`, `docs/USER_GUIDE_EN.md`) и `README.md`.*
- *Добавлены модульные тесты `tests/test_cover_ai.py`, `tests/test_ai_foundation.py` и `tests/test_headless_cli.py`. Пройдены `ruff check` (0 ошибок) и **525 CI unit-тестов** (0 пропусков).*

---

## 🇬🇧 What's New (English)

**✨ New Features**
- **AI Background Illustration inside Cover Studio & E Ink Contrast Guard** (`core/cover_ai.py`, `core/cover_studio.py`, `ui/dialogs/cover_studio.py`, `ui/controllers/queue_controller.py`, `ui/dialogs/book_edit.py`, `locales/ru.json`, `locales/en.json`):
  - Added an optional **AI Background** section to Cover Studio featuring art style presets (*Auto by genre*, *Oil Painting*, *Engraving for E Ink*, *Sci-Fi Art*, *Watercolor*, *Minimalist*), automatic **From Annotation** prompt builder (using the configured LLM or deterministic genre fallback with strict no-text rules), deterministic per-series `seed` for cohesive series artwork, and cancellable background generation via **ComfyUI**, **Automatic1111 / Forge**, or **OpenAI Images** cached in `ai_cache.sqlite` (making font, template, and E Ink simulation tweaks instant).
  - Added a 6th cover template **Art Poster (`illustrated_poster`)** showcasing artwork in the upper canvas with a high-contrast lower typography band, plus an automatic **E Ink Contrast Guard** verifying WCAG contrast (`≥ 7:1`) in typography zones with adaptive scrim and optional series color tint for Carta / Kaleido 3 / Gallery 3 displays.
- **Optional Intelligent Layer Foundation (`core/ai/*`) & “AI & Plugins” Settings Category** (`core/ai/__init__.py`, `core/ai/http.py`, `core/ai/cache.py`, `core/ai/client.py`, `core/config.py`, `ui/pages/settings_page.py`, `ui/controllers/settings_controller.py`, `fbc_gui.py`): introduced a lightweight, zero-bloat foundation for AI modules — stdlib HTTP client with SSRF protection, rebuildable `ai_cache.sqlite`, unified LLM (**Ollama**, **LM Studio / OpenAI-compatible**, **OpenAI**, **OpenRouter**, **Google Gemini**) and image provider (**ComfyUI**, **Automatic1111 / Forge**, **OpenAI Images**) adapters, OS Keychain / `keyring` secret storage (plus `FBC_LLM_API_KEY` / `FBC_IMAGE_API_KEY` env fallback), and the 8th **AI & Plugins** Settings category.
- **Linux / Headless CLI (`fbc_cli.py`) & `core/` Decoupling from `PyQt6`** (`fbc_cli.py`, `requirements-headless.txt`, `core/i18n.py`, `core/watch_folder.py`): guarded `PyQt6` imports in `core/i18n.py` and `core/watch_folder.py`, added the Qt-free `fbc_cli.py` CLI (`convert`, `watch`, `serve`, `ai-check`, `--version`), and added `requirements-headless.txt`.

*_Bug Fixes & Maintenance_*
- *Updated build number to `2.18` (`build 243`) in `core/version.py` and updated `docs/USER_GUIDE_RU.md`, `docs/USER_GUIDE_EN.md`, and `README.md`.*
- *Added `tests/test_cover_ai.py`, `tests/test_ai_foundation.py`, and `tests/test_headless_cli.py`. Verified with `ruff check` (0 errors) and **525 CI unit tests** (0 skipped).*
