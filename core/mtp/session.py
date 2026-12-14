"""Выбор платформенного MTP-бэкенда и высокоуровневый фасад MtpSession."""

from __future__ import annotations

import os
import sys
import threading
import unicodedata
import uuid
from collections import deque
from collections.abc import Callable, Iterable

from core.device_sync import DEVICE_SYNC_EXEC_LOCK
from core.mtp.macos_libmtp import _LibMtpBackend
from core.mtp.models import (
    MTP_DEFAULT_BOOK_EXTENSIONS,
    MTP_SIDECAR_DIR_EXTENSIONS,
    MTP_SIDECAR_FILE_EXTENSIONS,
    MtpBookItem,
    MtpDeviceBusyError,
    MtpDeviceInfo,
    MtpEntry,
    MtpError,
    MtpOperationError,
    MtpPathNotFoundError,
    _BaseMtpBackend,
    _check_cancel,
    _entry_stem_key,
    _normalize_extensions,
    _UnsupportedMtpBackend,
    logger,
    normalize_book_match_key,
    normalize_mtp_path,
)
from core.mtp.windows_wpd import _WpdBackend

# =============================================================================
# Выбор бэкенда и высокоуровневый фасад MtpSession
# =============================================================================

def _create_default_backend() -> _BaseMtpBackend:
    if sys.platform == "darwin" or sys.platform.startswith("linux"):
        return _LibMtpBackend()
    if sys.platform == "win32":
        return _WpdBackend()
    return _UnsupportedMtpBackend()


def is_mtp_backend_available(backend: _BaseMtpBackend | None = None) -> tuple[bool, str]:
    """Проверяет доступность платформенного MTP-бэкенда без захвата устройства."""
    be = backend or _create_default_backend()
    return be.is_available()


def list_mtp_devices(
    backend: _BaseMtpBackend | None = None,
    lock_timeout: float = 5.0,
) -> list[MtpDeviceInfo]:
    """Возвращает список подключённых MTP-устройств под общей блокировкой ``DEVICE_SYNC_EXEC_LOCK``."""
    acquired = DEVICE_SYNC_EXEC_LOCK.acquire(timeout=max(0.0, float(lock_timeout)))
    if not acquired:
        raise MtpDeviceBusyError("MTP-устройство сейчас занято другой операцией синхронизации.")
    try:
        be = backend or _create_default_backend()
        return be.list_devices()
    finally:
        DEVICE_SYNC_EXEC_LOCK.release()


class MtpSession:
    """Контекстный менеджер для безопасной работы с MTP-ридером.

    Захватывает ``DEVICE_SYNC_EXEC_LOCK`` на время сессии и гарантированно
    освобождает USB-устройство и блокировку при выходе.
    """

    def __init__(
        self,
        device_id: str | None = None,
        lock_timeout: float = 5.0,
        backend: _BaseMtpBackend | None = None,
    ):
        self._requested_device_id = device_id
        self._lock_timeout = max(0.0, float(lock_timeout))
        self._backend = backend or _create_default_backend()
        self._lock_acquired = False
        self._is_open = False
        self._device_info: MtpDeviceInfo | None = None

    def __enter__(self) -> MtpSession:
        self.open()
        return self

    def __exit__(self, exc_type, exc_val, exc_tb) -> None:
        self.close()

    def open(self) -> MtpDeviceInfo:
        if self._is_open and self._device_info is not None:
            return self._device_info
        if not DEVICE_SYNC_EXEC_LOCK.acquire(timeout=self._lock_timeout):
            raise MtpDeviceBusyError("MTP-устройство сейчас занято другой операцией синхронизации.")
        self._lock_acquired = True
        try:
            self._device_info = self._backend.open(device_id=self._requested_device_id)
            self._is_open = True
            return self._device_info
        except Exception:
            self.close()
            raise

    def close(self) -> None:
        try:
            self._backend.close()
        finally:
            self._is_open = False
            self._device_info = None
            if self._lock_acquired:
                self._lock_acquired = False
                DEVICE_SYNC_EXEC_LOCK.release()

    def _require_open(self) -> None:
        if not self._is_open:
            raise MtpOperationError("MTP-сессия не открыта. Используйте 'with MtpSession() as mtp:'.")

    def get_device_info(self, refresh: bool = False) -> MtpDeviceInfo:
        self._require_open()
        if refresh or self._device_info is None:
            self._device_info = self._backend.get_device_info()
        return self._device_info

    def _resolve_storage_id(self, storage_id: str | None = None) -> str:
        info = self.get_device_info()
        if not info.storages:
            raise MtpOperationError("На MTP-устройстве не найдено доступных накопителей (storage).")
        if storage_id:
            for st in info.storages:
                if st.storage_id == storage_id:
                    return st.storage_id
            raise MtpPathNotFoundError(f"Накопитель MTP '{storage_id}' не найден.")
        return info.storages[0].storage_id

    def find_entry_by_path(
        self,
        path: str,
        storage_id: str | None = None,
        cancel_event: threading.Event | None = None,
    ) -> MtpEntry | None:
        """Находит файл или папку по относительному пути (например, ``documents/books``)."""
        self._require_open()
        st_id = self._resolve_storage_id(storage_id)
        norm = normalize_mtp_path(path)
        if not norm:
            return None
        parts = norm.split("/")
        parent_id: str | None = None
        current_path = ""
        found: MtpEntry | None = None

        for idx, segment in enumerate(parts):
            _check_cancel(cancel_event)
            seg_key = unicodedata.normalize("NFC", segment).lower()
            children = self._backend.iter_children(st_id, parent_id)
            match = None
            for child in children:
                if unicodedata.normalize("NFC", child.name).lower() == seg_key:
                    match = child
                    break
            if match is None:
                return None
            current_path = f"{current_path}/{match.name}" if current_path else match.name
            found = MtpEntry(
                object_id=match.object_id,
                parent_id=match.parent_id,
                storage_id=st_id,
                name=match.name,
                path=current_path,
                is_dir=match.is_dir,
                size=match.size,
                modified_ts=match.modified_ts,
                extension=match.extension,
            )
            if idx < len(parts) - 1:
                if not match.is_dir:
                    return None
                parent_id = match.object_id
        return found

    def list_entries(
        self,
        root_path: str = "documents",
        recursive: bool = True,
        extensions: Iterable[str] | None = None,
        include_dirs: bool = True,
        storage_id: str | None = None,
        cancel_event: threading.Event | None = None,
    ) -> list[MtpEntry]:
        """Возвращает список файлов и папок внутри ``root_path`` на MTP-устройстве."""
        self._require_open()
        st_id = self._resolve_storage_id(storage_id)
        norm_root = normalize_mtp_path(root_path)
        norm_exts = _normalize_extensions(extensions)

        start_parent_id: str | None = None
        base_prefix = ""
        if norm_root:
            root_entry = self.find_entry_by_path(norm_root, storage_id=st_id, cancel_event=cancel_event)
            if root_entry is None:
                raise MtpPathNotFoundError(f"Папка '{norm_root}' не найдена на MTP-устройстве.")
            if not root_entry.is_dir:
                return [root_entry]
            start_parent_id = root_entry.object_id
            base_prefix = root_entry.path

        results: list[MtpEntry] = []
        queue: deque[tuple[str | None, str]] = deque([(start_parent_id, base_prefix)])

        while queue:
            _check_cancel(cancel_event)
            cur_parent, cur_prefix = queue.popleft()
            children = self._backend.iter_children(st_id, cur_parent)
            for child in children:
                _check_cancel(cancel_event)
                full_path = f"{cur_prefix}/{child.name}" if cur_prefix else child.name
                entry = MtpEntry(
                    object_id=child.object_id,
                    parent_id=child.parent_id,
                    storage_id=st_id,
                    name=child.name,
                    path=full_path,
                    is_dir=child.is_dir,
                    size=child.size,
                    modified_ts=child.modified_ts,
                    extension=child.extension,
                )
                if entry.is_dir:
                    if include_dirs:
                        results.append(entry)
                    # Не заходим внутрь служебных папок Kindle *.sdr при обходе дерева книг
                    if recursive and entry.extension not in MTP_SIDECAR_DIR_EXTENSIONS:
                        queue.append((entry.object_id, entry.path))
                else:
                    if norm_exts is None or entry.extension in norm_exts:
                        results.append(entry)

        results.sort(key=lambda e: (e.path.lower(), not e.is_dir))
        return results

    def list_books_and_folders(
        self,
        root_path: str = "documents",
        recursive: bool = True,
        extensions: Iterable[str] = MTP_DEFAULT_BOOK_EXTENSIONS,
        storage_id: str | None = None,
        cancel_event: threading.Event | None = None,
    ) -> tuple[list[MtpBookItem], list[MtpEntry]]:
        """Возвращает книги (с привязкой ``.apnx``/``.sdr``) и список обычных папок (включая пустые)."""
        book_exts = _normalize_extensions(extensions) or MTP_DEFAULT_BOOK_EXTENSIONS
        all_entries = self.list_entries(
            root_path=root_path,
            recursive=recursive,
            extensions=None,
            include_dirs=True,
            storage_id=storage_id,
            cancel_event=cancel_event,
        )

        # Группируем по родительскому каталогу для точной привязки sidecar-файлов/папок
        sidecars_by_dir_stem: dict[tuple[str, str], list[MtpEntry]] = {}
        book_entries: list[MtpEntry] = []
        folder_entries: list[MtpEntry] = []
        book_counts_by_dir_stem: dict[tuple[str, str], int] = {}

        for entry in all_entries:
            parent_dir = os.path.dirname(entry.path).lower()
            key = (parent_dir, _entry_stem_key(entry))
            if entry.is_dir:
                if entry.extension in MTP_SIDECAR_DIR_EXTENSIONS:
                    sidecars_by_dir_stem.setdefault(key, []).append(entry)
                else:
                    folder_entries.append(entry)
            elif entry.extension in book_exts:
                book_entries.append(entry)
                book_counts_by_dir_stem[key] = book_counts_by_dir_stem.get(key, 0) + 1
            elif entry.extension in MTP_SIDECAR_FILE_EXTENSIONS:
                sidecars_by_dir_stem.setdefault(key, []).append(entry)

        books: list[MtpBookItem] = []
        for entry in book_entries:
            key = (os.path.dirname(entry.path).lower(), _entry_stem_key(entry))
            # Не привязываем общий sidecar (.sdr/.apnx), если в папке несколько форматов с тем же именем
            sidecars = tuple(sidecars_by_dir_stem.get(key, ())) if book_counts_by_dir_stem.get(key, 0) == 1 else ()
            books.append(
                MtpBookItem(
                    entry=entry,
                    sidecars=sidecars,
                    match_key=normalize_book_match_key(entry.name),
                )
            )
        books.sort(key=lambda b: b.entry.path.lower())
        folder_entries.sort(key=lambda f: f.path.lower())
        return books, folder_entries

    def list_books(
        self,
        root_path: str = "documents",
        recursive: bool = True,
        extensions: Iterable[str] = MTP_DEFAULT_BOOK_EXTENSIONS,
        storage_id: str | None = None,
        cancel_event: threading.Event | None = None,
    ) -> list[MtpBookItem]:
        """Возвращает книги на устройстве с привязкой соседних ``.apnx`` и папок ``.sdr``."""
        books, _ = self.list_books_and_folders(
            root_path=root_path,
            recursive=recursive,
            extensions=extensions,
            storage_id=storage_id,
            cancel_event=cancel_event,
        )
        return books

    def delete_object(
        self,
        object_id: str,
        recursive: bool = False,
        storage_id: str | None = None,
    ) -> None:
        """Удаляет файл или папку по ``object_id``."""
        self._require_open()
        st_id = self._resolve_storage_id(storage_id)
        self._backend.delete_object(object_id, recursive=recursive, storage_id=st_id)

    def delete_book(self, book: MtpBookItem, include_sidecars: bool = True) -> list[str]:
        """Удаляет книгу и (опционально) её sidecar-файлы/папки (``.apnx``, ``.sdr``).

        Возвращает список ``object_id`` успешно удалённых объектов.
        """
        self._require_open()
        deleted: list[str] = []
        self._backend.delete_object(
            book.entry.object_id, recursive=False, storage_id=book.entry.storage_id
        )
        deleted.append(book.entry.object_id)

        if include_sidecars:
            for sc in book.sidecars:
                try:
                    self._backend.delete_object(
                        sc.object_id, recursive=sc.is_dir, storage_id=sc.storage_id
                    )
                    deleted.append(sc.object_id)
                except MtpError as e:
                    logger.warning("Не удалось удалить sidecar '%s': %s", sc.path, e)
        return deleted

    def download_file(
        self,
        object_id: str,
        dest_path: str,
        progress_cb: Callable[[int, int], bool | None] | None = None,
    ) -> str:
        """Скачивает файл с MTP-устройства на локальный диск."""
        self._require_open()
        return self._backend.download_file(object_id, dest_path, progress_cb=progress_cb)

    def create_folder(
        self,
        name: str,
        parent_path: str = "",
        storage_id: str | None = None,
    ) -> str:
        """Создаёт папку внутри ``parent_path`` (или в корне накопителя) и возвращает её ``object_id``."""
        self._require_open()
        clean_name = str(name or "").strip().strip("/\\")
        if not clean_name:
            raise ValueError("Имя создаваемой папки не может быть пустым.")
        st_id = self._resolve_storage_id(storage_id)
        parent_id: str | None = None
        norm_parent = normalize_mtp_path(parent_path)
        if norm_parent:
            parent_entry = self.find_entry_by_path(norm_parent, storage_id=st_id)
            if parent_entry is None or not parent_entry.is_dir:
                raise MtpPathNotFoundError(f"Родительская папка '{norm_parent}' не найдена на MTP-устройстве.")
            parent_id = parent_entry.object_id
        return self._backend.create_folder(clean_name, parent_id=parent_id, storage_id=st_id)

    def ensure_folder_path(
        self,
        path: str,
        storage_id: str | None = None,
        cancel_event: threading.Event | None = None,
    ) -> MtpEntry | None:
        """Гарантирует существование вложенного пути папок (например ``documents/books``) на MTP-устройстве."""
        self._require_open()
        st_id = self._resolve_storage_id(storage_id)
        norm = normalize_mtp_path(path)
        if not norm:
            return None
        parts = norm.split("/")
        parent_id: str | None = None
        current_path = ""
        last_entry: MtpEntry | None = None

        for segment in parts:
            _check_cancel(cancel_event)
            seg_key = unicodedata.normalize("NFC", segment).lower()
            children = self._backend.iter_children(st_id, parent_id)
            match = None
            for child in children:
                if unicodedata.normalize("NFC", child.name).lower() == seg_key:
                    match = child
                    break
            if match is None:
                new_id = self._backend.create_folder(segment, parent_id=parent_id, storage_id=st_id)
                current_path = f"{current_path}/{segment}" if current_path else segment
                last_entry = MtpEntry(
                    object_id=new_id,
                    parent_id=parent_id or "",
                    storage_id=st_id,
                    name=segment,
                    path=current_path,
                    is_dir=True,
                )
                parent_id = new_id
            else:
                if not match.is_dir:
                    raise MtpOperationError(f"Путь '{current_path}/{match.name}' на MTP-устройстве является файлом, а не папкой.")
                current_path = f"{current_path}/{match.name}" if current_path else match.name
                last_entry = MtpEntry(
                    object_id=match.object_id,
                    parent_id=match.parent_id,
                    storage_id=st_id,
                    name=match.name,
                    path=current_path,
                    is_dir=True,
                    size=0,
                    modified_ts=match.modified_ts,
                    extension=match.extension,
                )
                parent_id = match.object_id
        return last_entry

    def upload_file(
        self,
        local_path: str,
        target_folder_path: str = "documents/books",
        filename: str | None = None,
        overwrite: bool = True,
        storage_id: str | None = None,
        progress_cb: Callable[[int, int], bool | None] | None = None,
        cancel_event: threading.Event | None = None,
    ) -> str:
        """Загружает локальный файл в папку ``target_folder_path`` на MTP-устройстве.

        При ``overwrite=True``:
        - Если бэкенд/устройство поддерживает ``rename_object`` и на накопителе достаточно
          места для временной копии, файл сначала загружается под временным именем, затем
          удаляется старый объект и выполняется переименование (при сбое/отмене старый файл
          сохраняется).
        - Если переименование не поддерживается (типично для большинства MTP-ридеров,
          включая Kindle, где ``SetObjectPropValue(ObjectFileName)`` недоступен), до удаления
          существующего объекта проверяются ``cancel_event`` и достаточность свободного места
          с учётом размера удаляемого файла.
        """
        self._require_open()
        _check_cancel(cancel_event)
        abs_src = os.path.abspath(local_path)
        if not os.path.isfile(abs_src):
            raise FileNotFoundError(f"Файл для отправки не найден: {abs_src}")
        target_name = str(filename or os.path.basename(abs_src)).strip()
        if not target_name:
            raise ValueError("Имя загружаемого файла не может быть пустым.")
        file_size = os.path.getsize(abs_src)

        st_id = self._resolve_storage_id(storage_id)
        norm_folder = normalize_mtp_path(target_folder_path)
        parent_id: str | None = None
        if norm_folder:
            folder_entry = self.ensure_folder_path(norm_folder, storage_id=st_id, cancel_event=cancel_event)
            parent_id = folder_entry.object_id if folder_entry is not None else None

        existing_entry: MtpEntry | None = None
        if overwrite:
            name_key = unicodedata.normalize("NFC", target_name).lower()
            for child in self._backend.iter_children(st_id, parent_id):
                if not child.is_dir and unicodedata.normalize("NFC", child.name).lower() == name_key:
                    existing_entry = child
                    break

        storage_info = None
        try:
            info = self.get_device_info()
            storage_info = next((s for s in info.storages if s.storage_id == st_id), None)
        except Exception:
            storage_info = None

        if storage_info is not None and storage_info.max_capacity > 0:
            free_bytes = max(0, int(storage_info.free_space))
            reclaimable = max(0, int(existing_entry.size)) if existing_entry is not None else 0
            if file_size > free_bytes + reclaimable:
                raise MtpOperationError(
                    f"Недостаточно свободного места на MTP-устройстве для '{target_name}' "
                    f"(требуется {file_size} байт, доступно {free_bytes + reclaimable} байт)."
                )

        def _wrapped_prog(sent: int, total: int) -> bool | None:
            if cancel_event is not None and cancel_event.is_set():
                return False
            if progress_cb is not None:
                return progress_cb(sent, total)
            return None

        wrapped = _wrapped_prog if (progress_cb is not None or cancel_event is not None) else None

        deleted_existing_non_atomic = False
        if existing_entry is not None:
            _check_cancel(cancel_event)
            rename_fn = getattr(self._backend, "rename_object", None)
            has_room_for_temp = (
                storage_info is None
                or storage_info.max_capacity <= 0
                or max(0, int(storage_info.free_space)) >= file_size
            )
            if callable(rename_fn) and has_room_for_temp:
                tmp_name = f".fbc_tmp_{uuid.uuid4().hex[:8]}_{target_name}"
                new_obj_id = self._backend.upload_file(
                    abs_src,
                    tmp_name,
                    parent_id=parent_id,
                    storage_id=st_id,
                    progress_cb=wrapped,
                )
                try:
                    self._backend.delete_object(existing_entry.object_id, recursive=False, storage_id=st_id)
                except Exception:
                    try:
                        self._backend.delete_object(new_obj_id, recursive=False, storage_id=st_id)
                    except Exception:
                        pass
                    raise
                rename_fn(new_obj_id, target_name, storage_id=st_id)
                return new_obj_id

            # Бэкенд/устройство не поддерживает переименование (или не хватает места на две копии одновременно):
            # свободное место и отмена уже проверены выше до удаления старого объекта, но перезапись неатомарна.
            reason = (
                "бэкенд не поддерживает rename_object"
                if not callable(rename_fn)
                else "недостаточно свободного места для временной копии"
            )
            logger.warning(
                "Неатомарная перезапись '%s' на MTP-устройстве (%s): старый объект будет удалён до загрузки нового",
                target_name,
                reason,
            )
            self._backend.delete_object(existing_entry.object_id, recursive=False, storage_id=st_id)
            deleted_existing_non_atomic = True

        try:
            return self._backend.upload_file(
                abs_src,
                target_name,
                parent_id=parent_id,
                storage_id=st_id,
                progress_cb=wrapped,
            )
        except Exception as exc:
            if deleted_existing_non_atomic:
                logger.error(
                    "Сбой загрузки '%s' после удаления прежней версии при неатомарной перезаписи на MTP-устройстве: %s",
                    target_name,
                    exc,
                )
            raise
