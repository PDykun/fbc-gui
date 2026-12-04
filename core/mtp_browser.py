"""Обратно совместимый фасад модуля работы с MTP-ридерами.

Основная реализация разнесена по подмодулям пакета ``core.mtp``:
- ``core.mtp.models`` — исключения, модели, утилиты путей и базовый интерфейс бэкендов;
- ``core.mtp.macos_libmtp`` — нативный бэкенд macOS/Linux поверх ``libmtp``;
- ``core.mtp.windows_wpd`` — нативный бэкенд Windows поверх WPD COM API;
- ``core.mtp.session`` — выбор бэкенда и контекстный менеджер ``MtpSession``.
"""

from core.mtp import (  # noqa: F401
    _CYR_TRANSLIT_ALT,
    _CYR_TRANSLIT_PRIMARY,
    _LIBMTP_DEVICE_FLAG_FORCE_RESET_ON_CLOSE,
    _PROPVARIANT,
    MTP_DEFAULT_BOOK_EXTENSIONS,
    MTP_SIDECAR_DIR_EXTENSIONS,
    MTP_SIDECAR_FILE_EXTENSIONS,
    MtpBookItem,
    MtpCancelledError,
    MtpDeviceBusyError,
    MtpDeviceInfo,
    MtpEntry,
    MtpError,
    MtpNoDeviceError,
    MtpOperationError,
    MtpPathNotFoundError,
    MtpSession,
    MtpStorageInfo,
    MtpUnavailableError,
    _BaseMtpBackend,
    _check_cancel,
    _com_vtable_fn,
    _create_default_backend,
    _entry_extension,
    _entry_stem_key,
    _LibMtpBackend,
    _LibMtpDevice,
    _LibMtpRawDevice,
    _normalize_extensions,
    _ole_date_to_unix_ts,
    _UnsupportedMtpBackend,
    _WpdBackend,
    find_libmtp_library,
    is_mtp_backend_available,
    list_mtp_devices,
    logger,
    matches_reader_keys,
    normalize_book_match_key,
    normalize_mtp_path,
    transliterate_cyrillic_variants,
)
