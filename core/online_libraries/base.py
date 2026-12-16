"""Базовый интерфейс провайдеров сетевых библиотек и реестр реализаций."""

from __future__ import annotations

import os
import threading
from abc import ABC, abstractmethod
from collections.abc import Callable, Sequence

from core.online_libraries.credentials import OnlineLibraryCredentials
from core.online_libraries.models import (
    DEFAULT_FORMAT_PRIORITY,
    LibrarySourceConfig,
    RemoteBook,
    SyncResult,
)


class OnlineLibraryError(RuntimeError):
    """Базовая ошибка работы с сетевой библиотекой."""


class AuthRequiredError(OnlineLibraryError):
    """Требуется авторизация или сессия истекла."""


class DrmRestrictedError(OnlineLibraryError):
    """Книга защищена DRM или доступна только для онлайн-чтения."""


class ProviderNotFoundError(OnlineLibraryError):
    """Для указанного типа источника не зарегистрирован провайдер."""


class OnlineLibraryProvider(ABC):
    """Абстрактный провайдер сетевой библиотеки (Литрес, OPDS и будущие источники)."""

    provider_type: str = ""
    supports_lazy_formats: bool = False

    def __init__(
        self,
        source: LibrarySourceConfig,
        credentials: OnlineLibraryCredentials | None = None,
    ) -> None:
        self.source = source
        self.credentials = credentials or OnlineLibraryCredentials()
        self._dl_filenames_lock = threading.Lock()
        self._dl_filenames: dict[str, str] = {}

    def _record_download_filename(self, dest_path: str, filename: str) -> None:
        """Запоминает исходное имя файла от сервера для конкретной временной загрузки."""
        clean = str(filename or "").strip()
        if not dest_path or not clean:
            return
        key = os.path.abspath(dest_path)
        with self._dl_filenames_lock:
            self._dl_filenames[key] = clean

    def pop_download_filename(self, dest_path: str) -> str:
        """Извлекает и удаляет запомненное сервером исходное имя файла для dest_path."""
        if not dest_path:
            return ""
        key = os.path.abspath(dest_path)
        with self._dl_filenames_lock:
            return self._dl_filenames.pop(key, "")

    @abstractmethod
    def check_session(self) -> tuple[bool, str]:
        """Проверяет доступность источника и валидность текущей сессии/авторизации."""

    @abstractmethod
    def sync_catalog(
        self,
        progress_callback: Callable[[int, int, str], None] | None = None,
        cancel_event=None,
    ) -> tuple[list[RemoteBook], SyncResult]:
        """Загружает актуальный каталог книг источника."""

    @abstractmethod
    def download_book(
        self,
        book: RemoteBook,
        dest_path: str,
        *,
        preferred_formats: Sequence[str] | None = None,
        progress_callback: Callable[[int, int], None] | None = None,
        cancel_event=None,
    ) -> tuple[str, str]:
        """Скачивает книгу в dest_path и возвращает (итоговый_путь, скачанный_формат)."""

    def search_remote(self, query: str, *, limit: int = 100) -> list[RemoteBook]:
        """Опциональный удалённый поиск по каталогу провайдера (для OPDS и др.)."""
        return []

    def select_best_format(
        self,
        book: RemoteBook,
        preferred_formats: Sequence[str] | None = None,
    ) -> str | None:
        """Выбирает лучший доступный формат книги согласно приоритету пользователя."""
        if book.is_drm_only:
            return None
        available = [f.lower().lstrip(".") for f in (book.available_formats or ()) if f]
        if not available and book.download_urls:
            available = [k.lower().lstrip(".") for k in book.download_urls if k]
        if not available:
            return None
        priority = tuple(
            str(f or "").strip().lower().lstrip(".")
            for f in (preferred_formats or self.source.format_priority or DEFAULT_FORMAT_PRIORITY)
            if str(f or "").strip()
        )
        if not priority:
            priority = DEFAULT_FORMAT_PRIORITY
        avail_set = set(available)
        for norm in priority:
            if norm in avail_set:
                return norm
        if priority == DEFAULT_FORMAT_PRIORITY:
            return available[0]
        return None


_PROVIDER_REGISTRY: dict[str, type[OnlineLibraryProvider]] = {}


def register_provider(provider_cls: type[OnlineLibraryProvider]) -> type[OnlineLibraryProvider]:
    """Регистрирует класс провайдера по его provider_type."""
    ptype = str(getattr(provider_cls, "provider_type", "") or "").strip().lower()
    if not ptype:
        raise ValueError("Provider class must define a non-empty provider_type")
    _PROVIDER_REGISTRY[ptype] = provider_cls
    return provider_cls


def get_provider_class(provider_type: str) -> type[OnlineLibraryProvider]:
    """Возвращает зарегистрированный класс провайдера или поднимает ProviderNotFoundError."""
    ptype = str(provider_type or "").strip().lower()
    cls = _PROVIDER_REGISTRY.get(ptype)
    if cls is None:
        raise ProviderNotFoundError(f"No provider registered for type: {ptype!r}")
    return cls


def list_registered_providers() -> tuple[str, ...]:
    """Возвращает кортеж зарегистрированных типов провайдеров."""
    return tuple(sorted(_PROVIDER_REGISTRY.keys()))


def create_provider(
    source: LibrarySourceConfig,
    credentials: OnlineLibraryCredentials | None = None,
) -> OnlineLibraryProvider:
    """Создаёт экземпляр провайдера для переданной конфигурации источника."""
    cls = get_provider_class(source.provider_type)
    return cls(source=source, credentials=credentials)
