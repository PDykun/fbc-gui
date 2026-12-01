"""Модели данных, исключения, утилиты путей и базовый интерфейс MTP-бэкендов."""

from __future__ import annotations

import os
import re
import sys
import threading
import unicodedata
from abc import ABC, abstractmethod
from collections.abc import Callable, Iterable
from dataclasses import dataclass

from core.device_sync import (
    BOOK_SIDECAR_EXTENSIONS,
    EBOOK_SYNC_EXTENSIONS,
)
from core.logger import get_logger

logger = get_logger("mtp_browser")

# Расширения служебных папок/файлов, связанных с книгами на ридерах (Kindle .sdr, .apnx)
MTP_SIDECAR_DIR_EXTENSIONS = (".sdr",)
MTP_SIDECAR_FILE_EXTENSIONS = tuple(BOOK_SIDECAR_EXTENSIONS) + (".mbp", ".tan", ".pdr", ".ea", ".han")
MTP_DEFAULT_BOOK_EXTENSIONS = tuple(EBOOK_SYNC_EXTENSIONS)


# =============================================================================
# Исключения
# =============================================================================

class MtpError(RuntimeError):
    """Базовая ошибка операций MTP."""


class MtpUnavailableError(MtpError):
    """Бэкенд MTP недоступен в текущей ОС (например, не установлен libmtp на macOS)."""


class MtpNoDeviceError(MtpError):
    """К компьютеру не подключено ни одного MTP-устройства."""


class MtpDeviceBusyError(MtpError):
    """MTP-устройство занято другим процессом или активной синхронизацией."""


class MtpPathNotFoundError(MtpError):
    """Указанный путь или объект не найден на MTP-устройстве."""


class MtpCancelledError(MtpError):
    """Операция MTP была отменена пользователем."""


class MtpOperationError(MtpError):
    """Ошибка чтения, создания, скачивания или удаления объекта на MTP-устройстве."""


# =============================================================================
# Модели данных
# =============================================================================

@dataclass(frozen=True)
class MtpStorageInfo:
    """Информация о накопителе (storage) на MTP-устройстве."""

    storage_id: str
    description: str
    max_capacity: int = 0
    free_space: int = 0

    @property
    def used_space(self) -> int:
        if self.max_capacity <= 0:
            return 0
        return max(0, self.max_capacity - max(0, self.free_space))


@dataclass(frozen=True)
class MtpDeviceInfo:
    """Сведения о подключённом MTP-устройстве."""

    device_id: str
    manufacturer: str = ""
    model: str = ""
    serial: str = ""
    friendly_name: str = ""
    storages: tuple[MtpStorageInfo, ...] = ()

    @property
    def display_name(self) -> str:
        if self.friendly_name:
            return self.friendly_name
        parts = [p for p in (self.manufacturer, self.model) if p]
        return " ".join(parts) if parts else self.device_id

    @property
    def total_capacity(self) -> int:
        return sum(max(0, s.max_capacity) for s in self.storages)

    @property
    def total_free_space(self) -> int:
        return sum(max(0, s.free_space) for s in self.storages)


@dataclass(frozen=True)
class MtpEntry:
    """Файл или каталог на MTP-устройстве."""

    object_id: str
    parent_id: str
    storage_id: str
    name: str
    path: str
    is_dir: bool
    size: int = 0
    modified_ts: int | None = None
    extension: str = ""


@dataclass(frozen=True)
class MtpBookItem:
    """Книга на MTP-устройстве вместе со связанными служебными файлами/папками (.apnx, .sdr)."""

    entry: MtpEntry
    sidecars: tuple[MtpEntry, ...] = ()
    match_key: str = ""

    @property
    def total_size(self) -> int:
        return max(0, self.entry.size) + sum(max(0, s.size) for s in self.sidecars)


# =============================================================================
# Вспомогательные функции нормализации
# =============================================================================

def normalize_mtp_path(path: str) -> str:
    """Нормализует относительный путь на MTP-устройстве к POSIX-виду без ведущих/хвостовых слешей."""
    raw = str(path or "").replace("\\", "/").strip()
    parts = [p for p in raw.split("/") if p and p != "."]
    return "/".join(parts)


_COLLISION_SUFFIX_RE = re.compile(r"\s+\([1-9]\d{0,2}\)$")

_CYR_TRANSLIT_PRIMARY = str.maketrans({
    "а": "a", "б": "b", "в": "v", "г": "g", "д": "d", "е": "e", "ё": "e",
    "ж": "zh", "з": "z", "и": "i", "й": "i", "к": "k", "л": "l", "м": "m",
    "н": "n", "о": "o", "п": "p", "р": "r", "с": "s", "т": "t", "у": "u",
    "ф": "f", "х": "kh", "ц": "ts", "ч": "ch", "ш": "sh", "щ": "shch",
    "ъ": "", "ы": "y", "ь": "", "э": "e", "ю": "iu", "я": "ia",
    "є": "ye", "і": "i", "ї": "yi", "ґ": "g",
})
_CYR_TRANSLIT_ALT = str.maketrans({
    "а": "a", "б": "b", "в": "v", "г": "g", "д": "d", "е": "e", "ё": "yo",
    "ж": "zh", "з": "z", "и": "i", "й": "y", "к": "k", "л": "l", "м": "m",
    "н": "n", "о": "o", "п": "p", "р": "r", "с": "s", "т": "t", "у": "u",
    "ф": "f", "х": "h", "ц": "ts", "ч": "ch", "ш": "sh", "щ": "sch",
    "ъ": "", "ы": "y", "ь": "", "э": "e", "ю": "yu", "я": "ya",
    "є": "ye", "і": "i", "ї": "yi", "ґ": "g",
})


def normalize_book_match_key(filename: str) -> str:
    """Нормализует имя файла книги для сопоставления между macOS (NFD) и ридером (NFC)."""
    base = os.path.basename(str(filename or "").replace("\\", "/")).strip()
    nfc = unicodedata.normalize("NFC", base)
    low = nfc.lower()
    if low.endswith(".kepub.epub"):
        stem = low[: -len(".kepub.epub")]
    elif low.endswith(".fb2.zip"):
        stem = low[: -len(".fb2.zip")]
    else:
        stem, _ = os.path.splitext(low)
    return " ".join(stem.split())


def _strip_collision_suffix(key: str) -> str:
    """Убирает числовой суффикс коллизии вида `` (2)`` в конце нормализованного ключа."""
    return _COLLISION_SUFFIX_RE.sub("", key).strip()


def transliterate_cyrillic_variants(text: str) -> tuple[str, ...]:
    """Возвращает уникальные варианты латинской транслитерации кириллицы (primary + alt)."""
    low = str(text or "").lower()
    out: list[str] = []
    for table in (_CYR_TRANSLIT_PRIMARY, _CYR_TRANSLIT_ALT):
        tr_val = low.translate(table)
        if tr_val != low and tr_val not in out:
            out.append(tr_val)
    return tuple(out)


def matches_reader_keys(name: str, keys: set[str], transliterate: bool = False) -> bool:
    """Проверяет совпадение имени книги с набором ключей ридера (с учётом транслитерации и суффиксов `` (2)``)."""
    if not name or not keys:
        return False
    stripped_keys = {_strip_collision_suffix(k) for k in keys if k}

    def _check(candidate_name: str) -> bool:
        norm = normalize_book_match_key(candidate_name)
        if not norm:
            return False
        if norm in keys or norm in stripped_keys:
            return True
        stripped = _strip_collision_suffix(norm)
        return bool(stripped and stripped != norm and (stripped in keys or stripped in stripped_keys))

    if _check(name):
        return True
    if transliterate:
        for tr_name in transliterate_cyrillic_variants(name):
            if _check(tr_name):
                return True
    return False


def _normalize_extensions(extensions: Iterable[str] | None) -> tuple[str, ...] | None:
    if extensions is None:
        return None
    norm = []
    for ext in extensions:
        s = str(ext or "").strip().lower()
        if not s:
            continue
        if not s.startswith("."):
            s = "." + s
        norm.append(s)
    return tuple(dict.fromkeys(norm))


def _entry_extension(name: str, is_dir: bool) -> str:
    low = str(name or "").lower()
    if is_dir:
        for ext in MTP_SIDECAR_DIR_EXTENSIONS:
            if low.endswith(ext):
                return ext
        return ""
    if low.endswith(".kepub.epub"):
        return ".kepub.epub"
    _, ext = os.path.splitext(low)
    return ext


def _entry_stem_key(entry: MtpEntry) -> str:
    nfc = unicodedata.normalize("NFC", entry.name).lower()
    if entry.extension and nfc.endswith(entry.extension):
        return nfc[: -len(entry.extension)]
    return os.path.splitext(nfc)[0]


def _check_cancel(cancel_event: threading.Event | None) -> None:
    if cancel_event is not None and cancel_event.is_set():
        raise MtpCancelledError("Операция MTP отменена.")


# =============================================================================
# Абстрактный бэкенд
# =============================================================================

class _BaseMtpBackend(ABC):
    """Абстрактный интерфейс платформенного MTP-бэкенда."""

    backend_name: str = "base"

    @abstractmethod
    def is_available(self) -> tuple[bool, str]:
        """Возвращает (доступен_ли_бэкенд, диагностическая_строка)."""

    @abstractmethod
    def list_devices(self) -> list[MtpDeviceInfo]:
        """Возвращает список подключённых MTP-устройств (без полного чтения дерева файлов)."""

    @abstractmethod
    def open(self, device_id: str | None = None) -> MtpDeviceInfo:
        """Открывает сессию с MTP-устройством и возвращает его метаданные."""

    @abstractmethod
    def close(self) -> None:
        """Закрывает открытую MTP-сессию и освобождает нативные ресурсы."""

    @abstractmethod
    def get_device_info(self) -> MtpDeviceInfo:
        """Возвращает актуальные сведения об открытом устройстве и его накопителях."""

    @abstractmethod
    def iter_children(self, storage_id: str, parent_id: str | None) -> list[MtpEntry]:
        """Возвращает прямых потомков папки (``parent_id=None`` означает корень накопителя)."""

    @abstractmethod
    def delete_object(self, object_id: str, recursive: bool = False, storage_id: str | None = None) -> None:
        """Удаляет объект (файл или папку) на устройстве."""

    @abstractmethod
    def download_file(
        self,
        object_id: str,
        dest_path: str,
        progress_cb: Callable[[int, int], bool | None] | None = None,
    ) -> str:
        """Скачивает файл с MTP-устройства в ``dest_path``."""

    @abstractmethod
    def create_folder(self, name: str, parent_id: str | None, storage_id: str) -> str:
        """Создаёт папку на устройстве и возвращает её ``object_id``."""

    @abstractmethod
    def upload_file(
        self,
        local_path: str,
        filename: str,
        parent_id: str | None,
        storage_id: str,
        progress_cb: Callable[[int, int], bool | None] | None = None,
    ) -> str:
        """Загружает локальный файл в указанную папку MTP-устройства и возвращает его ``object_id``."""


class _UnsupportedMtpBackend(_BaseMtpBackend):
    backend_name = "unsupported"

    def is_available(self) -> tuple[bool, str]:
        return False, f"MTP-бэкенд не поддерживается на платформе {sys.platform}"

    def list_devices(self) -> list[MtpDeviceInfo]:
        raise MtpUnavailableError(self.is_available()[1])

    def open(self, device_id: str | None = None) -> MtpDeviceInfo:
        raise MtpUnavailableError(self.is_available()[1])

    def close(self) -> None:
        return None

    def get_device_info(self) -> MtpDeviceInfo:
        raise MtpUnavailableError(self.is_available()[1])

    def iter_children(self, storage_id: str, parent_id: str | None) -> list[MtpEntry]:
        raise MtpUnavailableError(self.is_available()[1])

    def delete_object(self, object_id: str, recursive: bool = False, storage_id: str | None = None) -> None:
        raise MtpUnavailableError(self.is_available()[1])

    def download_file(self, object_id: str, dest_path: str, progress_cb=None) -> str:
        raise MtpUnavailableError(self.is_available()[1])

    def create_folder(self, name: str, parent_id: str | None, storage_id: str) -> str:
        raise MtpUnavailableError(self.is_available()[1])

    def upload_file(self, local_path: str, filename: str, parent_id: str | None, storage_id: str, progress_cb=None) -> str:
        raise MtpUnavailableError(self.is_available()[1])


