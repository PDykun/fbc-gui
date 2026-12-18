# Versto v3.0.0 (build 466)

## Русская версия

**FBC GUI теперь называется Versto — студия вёрстки и конвертации электронных книг для E-Ink с автоматическим переносом всех настроек из v2.x.**

### ✨ Новые возможности
- **Новое имя и визуальный стиль Versto:** обновлённый комплект иконок для macOS, Windows и системного трея, новый системный идентификатор приложения и адрес `versto.pashka.eu`.
- **Обновлённый интерфейс и локализации (RU / EN):** переведены на бренд Versto экран «О программе» (с подписью «ранее FBC GUI» и новым слоганом), мастер первого запуска, системный трей, встроенный Wi-Fi / OPDS-сервер, диалоги настроек и сетевых библиотек (формат пресетов `*.fbcpreset.json` сохранён).
- **Автоматическая миграция с FBC GUI v2.x:** при первом запуске Versto безопасно копирует настройки, пресеты, CSS-стили, шрифты, локальные базы и правила очистки из старого каталога данных, переписывает внутренние пути, переносит сохранённые секреты из системного хранилища ключей и переподключает автозапуск (исходные файлы FBC GUI остаются нетронутыми).
- **Сборка, установщики и каналы распространения Versto:** обновлённые пакеты `Versto_v3.0.0_macos_{arm64,x64}.dmg` (`Versto.app`, `eu.pashka.versto`) и `Versto_Setup_v3.0.0_win_{x64,arm64}.exe` (новый Inno Setup `AppId` для безопасной параллельной установки рядом с FBC GUI), манифест обновлений `version.json` (Schema v2 с блоком миграции для v2.x), Homebrew Cask `pdykun/tap/versto` и WinGet `PDykun.Versto`.
- **Обновлённая документация и руководства (RU / EN):** переведены на бренд Versto `README.md`, индекс `docs/README.md`, руководства пользователя (`docs/USER_GUIDE_{RU,EN}.md`) и руководства по AI (`docs/AI_GUIDE_{RU,EN}.md`) с инструкциями по автоматической миграции с FBC GUI v2.x и новыми командами установки.

### _Исправления ошибок и техническое обслуживание_
- _Сохранена обратная совместимость при чтении ранее сохранённых секретов из системной связки ключей и переменных окружения._

## English Version

**FBC GUI is now Versto — an e-book typesetting and conversion studio built for E-Ink, with automatic migration of all v2.x settings.**

### ✨ New Features
- **New Versto brand and icon set:** refreshed app icons for macOS, Windows, and the system tray / Menu Bar, updated system identifiers, and homepage at `versto.pashka.eu`.
- **Updated UI & localizations (EN / RU):** switched the About page (showing "formerly FBC GUI" and the new tagline), First-Run Wizard, system tray, built-in Wi-Fi / OPDS server, settings, and online library dialogs to Versto (preserving `*.fbcpreset.json` preset compatibility).
- **Automatic migration from FBC GUI v2.x:** on first launch, Versto safely copies settings, presets, CSS styles, fonts, local databases, and cleaner rules from the legacy data directory, rewrites internal paths, migrates stored keychain secrets, and transfers OS autostart (original FBC GUI files remain untouched).
- **Versto packaging, installers & distribution channels:** updated `Versto_v3.0.0_macos_{arm64,x64}.dmg` (`Versto.app`, `eu.pashka.versto`) and `Versto_Setup_v3.0.0_win_{x64,arm64}.exe` (new Inno Setup `AppId` enabling safe side-by-side installation with FBC GUI), Schema v2 `version.json` update manifest with v2.x rebrand migration notice, Homebrew Cask `pdykun/tap/versto`, and WinGet `PDykun.Versto`.
- **Updated documentation & guides (EN / RU):** refreshed `README.md`, `docs/README.md`, User Guides (`docs/USER_GUIDE_{EN,RU}.md`), and AI Guides (`docs/AI_GUIDE_{EN,RU}.md`) for Versto with v2.x automatic migration notes and updated installer/package-manager commands.

### _Bug Fixes & Maintenance_
- _Preserved backward-compatible fallback reads for legacy keychain secrets and environment flags._
