# FBC GUI v2.15 (build 162)

## Русский

### Встроенная нативная доставка на ридер (полный отказ от `sync2kindle` / `s2k`)
- **Удалена зависимость от сторонней утилиты `sync2kindle` (`s2k`):** FBC GUI больше не скачивает, не проверяет и не запускает внешний бинарник `s2k` — доставка книг на Kindle и другие MTP/USB-ридеры теперь полностью встроена в приложение и работает на базе собственного MTP-движка (`core/mtp_browser.py`).
- **Нативная запись по MTP (`upload_file` и `ensure_folder_path`):**
  - На **macOS** — прямая передача файлов через системную библиотеку `libmtp` (`LIBMTP_Send_File_From_File`).
  - На **Windows** — прямая передача через системный COM-интерфейс **Windows Portable Devices (WPD)** (`IPortableDeviceContent::CreateObjectWithPropertiesAndData` + `IStream::Write`/`Commit`), без установки сторонних утилит.
  - Автоматическое создание вложенных папок назначения на ридере (например, `documents/books`), пропуск уже актуальных книг по совпадению размера, безопасная перезапись обновлённых файлов (с учётом NFC-нормализации имён) и сопутствующая отправка `.apnx`.
- **Новый модуль `core/device_sync.py`:** заменил `core/s2k_manager.py`, объединив нативную MTP-доставку (`sync_books_to_mtp_device`), отправку на смонтированные USB-ридеры (`resolve_usb_reader_target` + `sync_folder_to_mounted_device`), автоопределение ридеров (`detect_mounted_readers`), проверку прав macOS TCC и проверку совместимости форматов.
- **Обновлённые воркеры и Watch Folder:** `DeviceSyncWorker` и доставка на ридер в режиме Watch Folder переведены на встроенный движок без временных конфигов и внешних процессов.
- **Очистка интерфейса, локализаций и документации:** удалены все упоминания `sync2kindle` / `s2k` из настроек, вкладки «О программе», `locales/ru.json`, `locales/en.json`, `README.md` и руководств пользователя (`docs/USER_GUIDE_RU.md`, `docs/USER_GUIDE_EN.md`).

### Проверки и тесты
- Удалён устаревший `tests/test_s2k_manager.py`, добавлен `tests/test_device_sync.py` и расширен `tests/test_mtp_browser.py` тестами `ensure_folder_path`, `upload_file` (перезапись, прогресс, отмена) и `sync_books_to_mtp_device`.
- Пройдены `ruff check` и **290 unit-тестов** (`./test.sh`).

---

## English

### Built-in Native E-Reader Delivery (Complete Removal of `sync2kindle` / `s2k`)
- **Removed third-party `sync2kindle` (`s2k`) dependency:** FBC GUI no longer downloads, verifies, or spawns the external `s2k` binary — book delivery to Kindle and other MTP/USB e-readers is now built directly into the application using the native MTP engine (`core/mtp_browser.py`).
- **Native MTP upload (`upload_file` & `ensure_folder_path`):**
  - On **macOS**, uploads directly via the system `libmtp` library (`LIBMTP_Send_File_From_File`).
  - On **Windows**, uploads directly via **Windows Portable Devices (WPD)** COM (`IPortableDeviceContent::CreateObjectWithPropertiesAndData` + `IStream::Write`/`Commit`) with zero external binaries.
  - Automatically creates nested target folders on the device (e.g. `documents/books`), skips unchanged books by size, safely overwrites updated books (NFC-normalized), and transfers companion `.apnx` sidecar files.
- **New `core/device_sync.py` module:** replaces `core/s2k_manager.py`, providing native MTP sync (`sync_books_to_mtp_device`), USB mounted-volume resolution (`resolve_usb_reader_target` + `sync_folder_to_mounted_device`), reader auto-detection (`detect_mounted_readers`), macOS TCC permission checks, and format compatibility checks.
- **Updated workers & Watch Folder:** `DeviceSyncWorker` and Watch Folder reader delivery now run entirely on the built-in engine without temporary YAML configs or external subprocesses.
- **Cleaned UI, locales & docs:** removed all `sync2kindle` / `s2k` references from Settings, the About page, `locales/ru.json`, `locales/en.json`, `README.md`, and User Guides (`docs/USER_GUIDE_RU.md`, `docs/USER_GUIDE_EN.md`).

### Verification & Tests
- Replaced `tests/test_s2k_manager.py` with `tests/test_device_sync.py` and expanded `tests/test_mtp_browser.py` with tests for `ensure_folder_path`, `upload_file` (overwrite, progress, cancel), and `sync_books_to_mtp_device`.
- Verified with `ruff check` and **290 unit tests** (`./test.sh`).
