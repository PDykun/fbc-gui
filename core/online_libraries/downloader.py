"""Потокобезопасный менеджер скачивания книг из сетевых библиотек с поддержкой отмены и проверкой архивов."""

from __future__ import annotations

import os
import tempfile
import threading
import time
import unicodedata
import zipfile
from collections.abc import Callable, Sequence
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field

from core.fs_utils import atomic_replace, prepare_windows_io_path
from core.logger import get_logger
from core.online_libraries.base import (
    DrmRestrictedError,
    OnlineLibraryError,
    OnlineLibraryProvider,
)
from core.online_libraries.models import (
    DEFAULT_FORMAT_PRIORITY,
    DEFAULT_PATH_TEMPLATE,
    FILENAME_MODE_ORIGINAL,
    FILENAME_MODE_SETTINGS,
    DownloadTask,
    RemoteBook,
    has_local_format,
    resolve_book_local_file,
)
from core.online_libraries.storage import (
    OnlineLibraryCatalogIndex,
    build_book_target_path,
    get_book_original_filename,
    resolve_non_colliding_path,
)
from core.zip_security import (
    ZipReadBudget,
    ZipSecurityError,
    read_zip_entry_streaming,
    validate_zip_entries_count,
)

logger = get_logger("online_libraries.downloader")

DEFAULT_MAX_DOWNLOAD_WORKERS = 2
MAX_ALLOWED_DOWNLOAD_WORKERS = 4
DEFAULT_MIN_REQUEST_INTERVAL_SEC = 0.25
_ZIP_MAGIC = b"PK\x03\x04"
_ZIP_BASED_FORMATS = frozenset({"zip", "fb2.zip", "fb3", "epub", "docx", "cbz"})
_NATIVE_ZIP_BOOK_FORMATS = frozenset({"fb2", "fb2.zip", "cbz"})
_UNWRAPPABLE_BOOK_EXTS = (".fb3", ".epub", ".azw3", ".mobi", ".prc", ".azw", ".docx", ".txt", ".md")
_EQUIVALENT_FORMAT_PAIRS: dict[str, tuple[str, ...]] = {
    "fb2": ("fb2", "fb2.zip"),
    "fb2.zip": ("fb2.zip", "fb2"),
}


def _norm_path_key(path: str) -> str:
    """Нормализует путь (NFC + normcase + abspath) для кроссплатформенного сравнения."""
    return os.path.normcase(unicodedata.normalize("NFC", os.path.abspath(path)))


def _is_non_empty_file(path: str) -> bool:
    """Возвращает True, если путь указывает на существующий непустой регулярный файл."""
    if not path:
        return False
    try:
        return os.path.isfile(path) and os.path.getsize(path) > 0
    except OSError:
        return False


def _build_candidate_formats(
    book: RemoteBook,
    primary_fmt: str,
    preferred_formats: Sequence[str] | None,
) -> list[str]:
    """Собирает упорядоченный список вероятных форматов книги для поиска уже скачанного файла."""
    out: list[str] = []
    seen: set[str] = set()

    def _add(raw_fmt: str) -> None:
        norm = str(raw_fmt or "").strip().lower().lstrip(".")
        if not norm:
            return
        for item in _EQUIVALENT_FORMAT_PAIRS.get(norm, (norm,)):
            if item not in seen:
                seen.add(item)
                out.append(item)

    _add(primary_fmt)
    norm_pref = tuple(
        str(f or "").strip().lower().lstrip(".")
        for f in (preferred_formats or ())
        if str(f or "").strip()
    )
    for fmt in norm_pref:
        _add(fmt)
    is_auto_mode = (not norm_pref) or (norm_pref == DEFAULT_FORMAT_PRIORITY)
    if is_auto_mode:
        for fmt in book.available_formats or ():
            _add(fmt)
    if not out and is_auto_mode:
        for fmt in ("fb2.zip", "fb2", "epub", "fb3"):
            _add(fmt)
    return out


def _has_zip_magic(filepath: str) -> bool:
    try:
        with open(filepath, "rb") as fh:
            return fh.read(4) == _ZIP_MAGIC
    except OSError:
        return False


def _is_zip_file_or_format(filepath: str, fmt: str = "") -> bool:
    norm_fmt = str(fmt or "").strip().lower().lstrip(".")
    if norm_fmt in _ZIP_BASED_FORMATS or norm_fmt.endswith(".zip"):
        return True
    return _has_zip_magic(filepath)


def validate_downloaded_archive(
    filepath: str,
    fmt: str = "",
    *,
    budget: ZipReadBudget | None = None,
) -> None:
    """Проверяет скачанный ZIP-архив (fb2.zip, fb3, epub, docx, cbz, zip) на ZIP-бомбы и целостность."""
    if not _is_zip_file_or_format(filepath, fmt):
        return
    check_budget = budget or ZipReadBudget()
    try:
        with zipfile.ZipFile(filepath, "r") as zf:
            validate_zip_entries_count(zf)
            for info in zf.infolist():
                if info.is_dir():
                    continue
                read_zip_entry_streaming(zf, info, budget=check_budget)
    except (zipfile.BadZipFile, ZipSecurityError) as exc:
        raise OnlineLibraryError(f"Архив не прошёл проверку безопасности: {exc}") from exc


def _unwrap_zipped_book_if_needed(tmp_path: str, actual_fmt: str) -> str:
    """Распаковывает однофайловую ZIP-обёртку для форматов, которые FBC GUI читает напрямую (fb3/epub/mobi/prc/azw3/docx/txt/md)."""
    norm_fmt = str(actual_fmt or "").strip().lower().lstrip(".")
    if norm_fmt in _NATIVE_ZIP_BOOK_FORMATS or not _has_zip_magic(tmp_path):
        return norm_fmt
    try:
        with zipfile.ZipFile(tmp_path, "r") as zf:
            file_infos = [info for info in zf.infolist() if not info.is_dir()]
            if not file_infos:
                return norm_fmt
            names_low = {info.filename.replace("\\", "/").lower() for info in file_infos}
            # Нативный EPUB, DOCX и FB3 сами являются ZIP-контейнерами — их не распаковываем
            if norm_fmt == "epub" and ("mimetype" in names_low or "meta-inf/container.xml" in names_low):
                return norm_fmt
            if norm_fmt == "docx" and "[content_types].xml" in names_low:
                return norm_fmt
            if norm_fmt == "fb3" and (
                "[content_types].xml" in names_low
                or "_rels/.rels" in names_low
                or any(n.endswith("/description.xml") or n == "description.xml" for n in names_low)
            ):
                return norm_fmt

            def _ext_of(info: zipfile.ZipInfo) -> str:
                low = info.filename.replace("\\", "/").lower()
                if low.endswith(".mobi.prc"):
                    return ".prc"
                return os.path.splitext(low)[1]

            target_info: zipfile.ZipInfo | None = None
            if norm_fmt and norm_fmt != "zip":
                want_ext = f".{norm_fmt}"
                for info in file_infos:
                    if _ext_of(info) == want_ext:
                        target_info = info
                        break
            if target_info is None:
                for ext in _UNWRAPPABLE_BOOK_EXTS:
                    for info in file_infos:
                        if _ext_of(info) == ext:
                            target_info = info
                            break
                    if target_info is not None:
                        break
            if target_info is None:
                return norm_fmt

            inner_ext = _ext_of(target_info).lstrip(".")
            data = read_zip_entry_streaming(zf, target_info, budget=ZipReadBudget())
    except (zipfile.BadZipFile, ZipSecurityError, OSError):
        return norm_fmt

    parent_dir = os.path.dirname(os.path.abspath(tmp_path)) or "."
    unpacked_path = ""
    try:
        fd, unpacked_path = tempfile.mkstemp(prefix=".fbc_unp_", suffix=".tmp", dir=parent_dir)
        with os.fdopen(fd, "wb") as out_fh:
            out_fh.write(data)
        atomic_replace(
            prepare_windows_io_path(unpacked_path),
            prepare_windows_io_path(tmp_path),
        )
        unpacked_path = ""
        return inner_ext or norm_fmt
    finally:
        if unpacked_path:
            try:
                if os.path.exists(unpacked_path):
                    os.unlink(unpacked_path)
            except OSError:
                pass


@dataclass(slots=True)
class DownloadSummary:
    """Итоговая сводка пакетной загрузки книг."""

    total: int = 0
    downloaded: int = 0
    skipped: int = 0
    failed: int = 0
    cancelled: int = 0
    bytes_downloaded: int = 0
    tasks: list[DownloadTask] = field(default_factory=list)


class OnlineLibraryDownloadManager:
    """Управляет очередью загрузки книг, rate-limiting, безопасной записью и обновлением SQLite-индекса."""

    def __init__(
        self,
        provider: OnlineLibraryProvider,
        catalog_index: OnlineLibraryCatalogIndex | None,
        storage_root: str,
        *,
        max_workers: int = DEFAULT_MAX_DOWNLOAD_WORKERS,
        min_request_interval: float = DEFAULT_MIN_REQUEST_INTERVAL_SEC,
        path_template: str | None = None,
        filename_mode: str | None = None,
        filename_tokens: Sequence[dict] | None = None,
        app_filename_mode: str = "",
        preferred_formats: Sequence[str] | None = None,
        skip_existing: bool = True,
    ) -> None:
        self.provider = provider
        self.catalog_index = catalog_index
        self.storage_root = os.path.abspath(storage_root)
        self.max_workers = max(1, min(MAX_ALLOWED_DOWNLOAD_WORKERS, int(max_workers or DEFAULT_MAX_DOWNLOAD_WORKERS)))
        self.min_request_interval = max(0.0, float(min_request_interval or 0.0))
        self.path_template = path_template or provider.source.path_template or DEFAULT_PATH_TEMPLATE
        self.filename_mode = filename_mode or provider.source.filename_mode
        self.filename_tokens = list(filename_tokens) if filename_tokens else None
        self.app_filename_mode = str(app_filename_mode or "").strip().lower()
        self.preferred_formats = tuple(preferred_formats) if preferred_formats else None
        self.skip_existing = bool(skip_existing)

        self._rate_lock = threading.Lock()
        self._last_request_ts = 0.0
        self._path_lock = threading.Lock()
        self._in_flight_paths: set[str] = set()
        self._progress_lock = threading.Lock()

    def _wait_rate_limit(self, cancel_event: threading.Event | None) -> bool:
        """Соблюдает минимальный интервал между сетевыми запросами; возвращает False при отмене."""
        if self.min_request_interval <= 0.0:
            return not (cancel_event is not None and cancel_event.is_set())
        while True:
            if cancel_event is not None and cancel_event.is_set():
                return False
            with self._rate_lock:
                now = time.monotonic()
                wait_sec = self.min_request_interval - (now - self._last_request_ts)
                if wait_sec <= 0.0:
                    self._last_request_ts = now
                    return True
            if cancel_event is not None:
                if cancel_event.wait(wait_sec):
                    return False
            else:
                time.sleep(wait_sec)

    def _find_existing_local_copy(self, book: RemoteBook) -> tuple[str, str]:
        candidates: list[RemoteBook] = [book]
        if self.catalog_index is not None:
            indexed = self.catalog_index.get_book(book.source_id, book.remote_id)
            if indexed is not None:
                candidates.insert(0, indexed)
        for cand in candidates:
            if has_local_format(cand, self.preferred_formats, verify_exists=True):
                path, fmt = resolve_book_local_file(
                    cand,
                    preferred_formats=self.preferred_formats,
                    verify_exists=True,
                )
                if path:
                    return os.path.abspath(path), fmt
        return "", ""

    def _uses_original_filename(self) -> bool:
        return self.filename_mode == FILENAME_MODE_ORIGINAL or (
            self.filename_mode == FILENAME_MODE_SETTINGS and self.app_filename_mode == "keep"
        )

    def _find_existing_in_storage_dir(self, book: RemoteBook, primary_fmt: str) -> tuple[str, str]:
        """Ищет уже существующий непустой файл книги в целевой папке хранилища без сетевого запроса."""
        if not os.path.isdir(self.storage_root):
            return "", ""
        uses_orig = self._uses_original_filename()
        for cand_fmt in _build_candidate_formats(book, primary_fmt, self.preferred_formats):
            orig_fname = get_book_original_filename(book, cand_fmt) if uses_orig else ""
            if uses_orig and not orig_fname:
                continue
            candidate = build_book_target_path(
                book,
                self.storage_root,
                ext_or_format=cand_fmt,
                path_template=self.path_template,
                filename_mode=self.filename_mode,
                filename_tokens=self.filename_tokens,
                original_filename=orig_fname,
                app_filename_mode=self.app_filename_mode,
            )
            if _is_non_empty_file(candidate):
                return os.path.abspath(candidate), cand_fmt
        return "", ""

    def _cleanup_temp_file(self, path: str) -> None:
        if not path:
            return
        try:
            if os.path.exists(path):
                os.unlink(path)
        except OSError:
            pass

    def download_books(
        self,
        books: Sequence[RemoteBook],
        *,
        progress_callback: Callable[[int, int, int, int, str], None] | None = None,
        item_callback: Callable[[DownloadTask], None] | None = None,
        cancel_event: threading.Event | None = None,
    ) -> DownloadSummary:
        """Скачивает переданный список книг с поддержкой прогресса, отмены и проверки архивов."""
        book_list = list(books or ())
        total_count = len(book_list)
        if total_count == 0:
            return DownloadSummary()

        os.makedirs(self.storage_root, exist_ok=True)
        tasks_by_idx: dict[int, DownloadTask] = {}
        bytes_by_idx: dict[int, int] = {i: 0 for i in range(total_count)}
        expected_by_idx: dict[int, int] = {i: max(0, int(b.size_bytes or 0)) for i, b in enumerate(book_list)}
        completed_count = 0

        def _emit_progress(current_title: str) -> None:
            if progress_callback is None:
                return
            with self._progress_lock:
                dl_bytes = sum(bytes_by_idx.values())
                exp_bytes = sum(expected_by_idx.values())
                done_cnt = completed_count
            progress_callback(done_cnt, total_count, dl_bytes, exp_bytes, current_title)

        def _process_one(idx: int, book: RemoteBook) -> DownloadTask:
            nonlocal completed_count
            task = DownloadTask(
                source_id=book.source_id,
                remote_id=book.remote_id,
                title=book.title,
                expected_bytes=max(0, int(book.size_bytes or 0)),
            )

            if cancel_event is not None and cancel_event.is_set():
                task.status = "cancelled"
                return task

            if book.is_drm_only:
                task.status = "skipped"
                task.error = "DRM-protected / online-only"
                return task

            existing_path, existing_fmt = self._find_existing_local_copy(book)
            if existing_path:
                task.status = "skipped"
                task.local_path = existing_path
                task.target_format = existing_fmt or book.local_format
                return task

            fmt = self.provider.select_best_format(book, preferred_formats=self.preferred_formats)
            if not fmt and not getattr(self.provider, "supports_lazy_formats", False):
                task.status = "failed"
                task.error = "No downloadable format available"
                logger.warning("Нет доступных форматов для скачивания книги '%s'", book.title)
                return task
            task.target_format = fmt or ""

            # Рубеж 1: файл уже лежит в целевой папке — пропускаем скачивание и привязываем к индексу
            if self.skip_existing:
                found_path, found_fmt = self._find_existing_in_storage_dir(book, fmt)
                if found_path:
                    if self.catalog_index is not None:
                        self.catalog_index.mark_downloaded(
                            book.source_id,
                            book.remote_id,
                            found_path,
                            found_fmt,
                            available_formats=book.available_formats,
                        )
                    task.status = "skipped"
                    task.local_path = found_path
                    task.target_format = found_fmt
                    return task

            uses_orig = self._uses_original_filename()
            known_orig = get_book_original_filename(book, fmt) if uses_orig else ""
            candidate_path = build_book_target_path(
                book,
                self.storage_root,
                ext_or_format=fmt or "bin",
                path_template=self.path_template,
                filename_mode=self.filename_mode,
                filename_tokens=self.filename_tokens,
                original_filename=known_orig,
                app_filename_mode=self.app_filename_mode,
            )

            reserved_key = ""
            if self.skip_existing and fmt and (not uses_orig or bool(known_orig)):
                cand_key = _norm_path_key(candidate_path)
                with self._path_lock:
                    if _is_non_empty_file(candidate_path):
                        abs_cand = os.path.abspath(candidate_path)
                        if self.catalog_index is not None:
                            self.catalog_index.mark_downloaded(
                                book.source_id,
                                book.remote_id,
                                abs_cand,
                                fmt,
                                available_formats=book.available_formats,
                            )
                        task.status = "skipped"
                        task.local_path = abs_cand
                        task.target_format = fmt
                        return task
                    if cand_key in self._in_flight_paths:
                        task.status = "skipped"
                        task.local_path = os.path.abspath(candidate_path)
                        task.target_format = fmt
                        return task
                    self._in_flight_paths.add(cand_key)
                    reserved_key = cand_key

            tmp_path = ""
            try:
                if not self._wait_rate_limit(cancel_event):
                    task.status = "cancelled"
                    return task

                task.status = "running"
                if self.filename_mode == FILENAME_MODE_ORIGINAL or (uses_orig and not known_orig):
                    target_dir = self.storage_root
                else:
                    target_dir = os.path.dirname(candidate_path)
                os.makedirs(target_dir, exist_ok=True)

                fd, tmp_path = tempfile.mkstemp(prefix=".fbc_dl_", suffix=".tmp", dir=target_dir)
                os.close(fd)

                def _on_bytes(dl: int, tot: int) -> None:
                    with self._progress_lock:
                        bytes_by_idx[idx] = max(0, int(dl))
                        if tot > 0:
                            expected_by_idx[idx] = max(expected_by_idx[idx], int(tot))
                    task.downloaded_bytes = max(0, int(dl))
                    if tot > 0:
                        task.expected_bytes = max(task.expected_bytes, int(tot))
                    _emit_progress(book.title)

                _dl_path, actual_fmt = self.provider.download_book(
                    book,
                    tmp_path,
                    preferred_formats=(fmt,) if fmt else self.preferred_formats,
                    progress_callback=_on_bytes,
                    cancel_event=cancel_event,
                )

                pop_dl_fname = getattr(self.provider, "pop_download_filename", None)
                if cancel_event is not None and cancel_event.is_set():
                    if callable(pop_dl_fname):
                        pop_dl_fname(tmp_path)
                    self._cleanup_temp_file(tmp_path)
                    tmp_path = ""
                    task.status = "cancelled"
                    return task

                validate_downloaded_archive(tmp_path, actual_fmt)
                actual_fmt = _unwrap_zipped_book_if_needed(tmp_path, actual_fmt)
                raw_dl_fname = pop_dl_fname(tmp_path) if callable(pop_dl_fname) else ""
                server_fname = raw_dl_fname or get_book_original_filename(
                    book, actual_fmt or fmt
                )

                # Пересчитываем целевой путь, если формат определён лениво, сервер вернул иной формат или используется исходное имя
                if (actual_fmt and actual_fmt != fmt) or uses_orig:
                    candidate_path = build_book_target_path(
                        book,
                        self.storage_root,
                        ext_or_format=actual_fmt or fmt or "bin",
                        path_template=self.path_template,
                        filename_mode=self.filename_mode,
                        filename_tokens=self.filename_tokens,
                        original_filename=server_fname,
                        app_filename_mode=self.app_filename_mode,
                    )
                    os.makedirs(os.path.dirname(candidate_path), exist_ok=True)

                # Рубеж 2 (TOCTOU / ленивый формат): если итоговый файл уже существует, не создаём дубликат
                with self._path_lock:
                    if self.skip_existing and _is_non_empty_file(candidate_path):
                        owner_rid = (
                            self.catalog_index.find_owner_remote_id_by_path(book.source_id, candidate_path)
                            if self.catalog_index is not None
                            else ""
                        )
                        if not owner_rid or owner_rid == book.remote_id:
                            self._cleanup_temp_file(tmp_path)
                            tmp_path = ""
                            abs_cand = os.path.abspath(candidate_path)
                            resolved_fmt = actual_fmt or fmt
                            if self.catalog_index is not None:
                                self.catalog_index.mark_downloaded(
                                    book.source_id,
                                    book.remote_id,
                                    abs_cand,
                                    resolved_fmt,
                                    available_formats=book.available_formats,
                                )
                            task.status = "skipped"
                            task.local_path = abs_cand
                            task.target_format = resolved_fmt
                            return task
                        final_path = resolve_non_colliding_path(candidate_path, self.storage_root)
                    else:
                        final_path = (
                            candidate_path
                            if self.skip_existing
                            else resolve_non_colliding_path(candidate_path, self.storage_root)
                        )
                    atomic_replace(
                        prepare_windows_io_path(tmp_path),
                        prepare_windows_io_path(final_path),
                    )
                tmp_path = ""

                file_size = os.path.getsize(final_path) if os.path.isfile(final_path) else task.downloaded_bytes
                with self._progress_lock:
                    bytes_by_idx[idx] = max(bytes_by_idx[idx], file_size)
                    expected_by_idx[idx] = max(expected_by_idx[idx], file_size)
                task.downloaded_bytes = file_size
                task.target_format = actual_fmt or fmt
                task.local_path = final_path
                task.status = "done"

                if self.catalog_index is not None:
                    self.catalog_index.mark_downloaded(
                        book.source_id,
                        book.remote_id,
                        final_path,
                        task.target_format,
                        available_formats=book.available_formats,
                    )
                return task
            except DrmRestrictedError as exc:
                self._cleanup_temp_file(tmp_path)
                task.status = "skipped"
                task.error = str(exc)
                return task
            except Exception as exc:
                self._cleanup_temp_file(tmp_path)
                if cancel_event is not None and cancel_event.is_set():
                    task.status = "cancelled"
                    task.error = ""
                else:
                    task.status = "failed"
                    task.error = str(exc)
                    logger.warning("Ошибка скачивания книги '%s': %s", book.title, exc)
                return task
            finally:
                self._cleanup_temp_file(tmp_path)
                if reserved_key:
                    with self._path_lock:
                        self._in_flight_paths.discard(reserved_key)
                with self._progress_lock:
                    completed_count += 1
                _emit_progress(book.title)
                if item_callback is not None:
                    item_callback(task)

        worker_count = min(self.max_workers, total_count)
        if worker_count <= 1:
            for idx, book in enumerate(book_list):
                tasks_by_idx[idx] = _process_one(idx, book)
        else:
            with ThreadPoolExecutor(max_workers=worker_count) as pool:
                fut_map = {pool.submit(_process_one, idx, book): idx for idx, book in enumerate(book_list)}
                for fut in as_completed(fut_map):
                    idx = fut_map[fut]
                    tasks_by_idx[idx] = fut.result()

        ordered_tasks = [tasks_by_idx[i] for i in range(total_count)]
        summary = DownloadSummary(
            total=total_count,
            downloaded=sum(1 for t in ordered_tasks if t.status == "done"),
            skipped=sum(1 for t in ordered_tasks if t.status == "skipped"),
            failed=sum(1 for t in ordered_tasks if t.status == "failed"),
            cancelled=sum(1 for t in ordered_tasks if t.status == "cancelled"),
            bytes_downloaded=sum(t.downloaded_bytes for t in ordered_tasks if t.status == "done"),
            tasks=ordered_tasks,
        )
        return summary
