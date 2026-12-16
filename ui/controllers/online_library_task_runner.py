"""Фоновые QThread-воркеры и оркестратор задач сетевых библиотек (синхронизация, скачивание, импорт)."""

from __future__ import annotations

import threading
from collections.abc import Callable
from typing import Any

from PyQt6.QtCore import QObject, QThread, pyqtSignal

from core.online_libraries import (
    LibrarySourceConfig,
    LocalFolderLibraryProvider,
    OnlineLibraryCatalogIndex,
    OnlineLibraryCredentials,
    OnlineLibraryDownloadManager,
    RemoteBook,
    create_provider,
    extract_local_file_preview,
)
from core.workers import stop_qthread_safely
from ui.controllers.library_task_runner import LibraryTaskRunner


class OnlineLibrarySyncWorker(QThread):
    """Фоновая синхронизация каталога сетевой библиотеки с поддержкой отмены."""

    progress = pyqtSignal(int, int, str)
    finished_ok = pyqtSignal(object, object)
    finished_error = pyqtSignal(str)

    def __init__(
        self,
        source: LibrarySourceConfig,
        credentials: OnlineLibraryCredentials,
        parent=None,
        *,
        db_path: str = "",
    ):
        super().__init__(parent)
        self.source = source
        self.credentials = credentials
        self.db_path = str(db_path or "")
        self._cancel_event = threading.Event()

    def cancel(self) -> None:
        self._cancel_event.set()

    def is_cancelled(self) -> bool:
        return self._cancel_event.is_set()

    def run(self) -> None:
        try:
            provider = create_provider(self.source, credentials=self.credentials)
            if isinstance(provider, LocalFolderLibraryProvider) and self.db_path:
                try:
                    index = OnlineLibraryCatalogIndex(self.db_path)
                    provider.set_cached_books(index.get_books_map(self.source.source_id))
                except Exception:
                    pass
            books, sync_result = provider.sync_catalog(
                progress_callback=lambda cur, tot, msg: self.progress.emit(int(cur), int(tot), str(msg or "")),
                cancel_event=self._cancel_event,
            )
            self.finished_ok.emit(books, sync_result)
        except Exception as exc:
            self.finished_error.emit(str(exc))


class OnlineLibraryDownloadWorker(QThread):
    """Фоновое скачивание выбранных книг сетевой библиотеки с поддержкой отмены."""

    progress = pyqtSignal(int, int, int, int, str)
    finished_ok = pyqtSignal(object)
    finished_error = pyqtSignal(str)

    def __init__(
        self,
        source: LibrarySourceConfig,
        credentials: OnlineLibraryCredentials,
        db_path: str,
        storage_root: str,
        books: list[RemoteBook],
        *,
        filename_tokens: list[dict] | None = None,
        app_filename_mode: str = "",
        parent=None,
    ):
        super().__init__(parent)
        self.source = source
        self.credentials = credentials
        self.db_path = db_path
        self.storage_root = storage_root
        self.books = list(books)
        self.filename_tokens = list(filename_tokens) if filename_tokens else None
        self.app_filename_mode = str(app_filename_mode or "")
        self._cancel_event = threading.Event()

    def cancel(self) -> None:
        self._cancel_event.set()

    def is_cancelled(self) -> bool:
        return self._cancel_event.is_set()

    def run(self) -> None:
        try:
            provider = create_provider(self.source, credentials=self.credentials)
            index = OnlineLibraryCatalogIndex(self.db_path)
            manager = OnlineLibraryDownloadManager(
                provider=provider,
                catalog_index=index,
                storage_root=self.storage_root,
                path_template=self.source.path_template,
                filename_mode=self.source.filename_mode,
                filename_tokens=self.filename_tokens,
                app_filename_mode=self.app_filename_mode,
                preferred_formats=self.source.format_priority,
            )
            summary = manager.download_books(
                self.books,
                progress_callback=lambda done, tot, dl_b, exp_b, title: self.progress.emit(
                    int(done), int(tot), int(dl_b), int(exp_b), str(title or "")
                ),
                cancel_event=self._cancel_event,
            )
            self.finished_ok.emit(summary)
        except Exception as exc:
            self.finished_error.emit(str(exc))


class OnlineBookPreviewWorker(QThread):
    """Фоновое извлечение обложки и аннотации локального файла для карточки превью."""

    finished_preview = pyqtSignal(int, object, dict)

    def __init__(self, req_id: int, book: RemoteBook, parent=None):
        super().__init__(parent)
        self.req_id = int(req_id)
        self.book = book

    def run(self) -> None:
        details = extract_local_file_preview(self.book.local_path, self.book.local_format)
        if not self.isInterruptionRequested():
            self.finished_preview.emit(self.req_id, self.book, details)


class OnlineLibraryBgTaskWorker(QThread):
    """Лёгкий фоновый воркер для операций чтения/записи метаданных и конвертации CBR → CBZ."""

    finished_ok = pyqtSignal(object)
    finished_error = pyqtSignal(str)

    def __init__(self, fn: Callable[[], Any], parent=None):
        super().__init__(parent)
        self._fn = fn

    def run(self) -> None:
        try:
            res = self._fn()
            self.finished_ok.emit(res)
        except Exception as exc:
            self.finished_error.emit(str(exc))


class OnlineLibraryTaskRunner:
    """Координирует жизненный цикл фоновых задач сетевых библиотек с защитой _closing и reentrancy."""

    def __init__(
        self,
        host: Any,
        *,
        sync_worker_factory: Callable[..., Any] = OnlineLibrarySyncWorker,
        download_worker_factory: Callable[..., Any] = OnlineLibraryDownloadWorker,
        preview_worker_factory: Callable[..., Any] = OnlineBookPreviewWorker,
        bg_worker_factory: Callable[..., Any] = OnlineLibraryBgTaskWorker,
    ) -> None:
        self._host = host
        self._sync_worker_factory = sync_worker_factory
        self._download_worker_factory = download_worker_factory
        self._preview_worker_factory = preview_worker_factory
        self._bg_worker_factory = bg_worker_factory

    def _parent_qobject(self) -> QObject | None:
        return self._host if isinstance(self._host, QObject) else None

    def is_closing(self) -> bool:
        return bool(getattr(self._host, "_closing", False))

    @staticmethod
    def _is_worker_running(worker: Any) -> bool:
        if worker is None:
            return False
        try:
            return bool(worker.isRunning())
        except RuntimeError:
            return False

    def is_busy(self) -> bool:
        return (
            self._is_worker_running(getattr(self._host, "_online_lib_sync_worker", None))
            or self._is_worker_running(getattr(self._host, "_online_lib_dl_worker", None))
            or self._is_worker_running(getattr(self._host, "_online_lib_bg_worker", None))
        )

    def start_sync(
        self,
        source: LibrarySourceConfig,
        credentials: OnlineLibraryCredentials,
        *,
        db_path: str = "",
        on_progress: Callable[[int, int, str], None],
        on_done: Callable[[str, list[RemoteBook], Any, bool], None],
        on_error: Callable[[str], None],
    ) -> bool:
        """Запускает фоновую синхронизацию каталога сетевого источника."""
        if self.is_closing() or self.is_busy():
            return False

        if db_path and self._sync_worker_factory is OnlineLibrarySyncWorker:
            worker = self._sync_worker_factory(
                source, credentials, parent=self._parent_qobject(), db_path=db_path
            )
        else:
            worker = self._sync_worker_factory(source, credentials, parent=self._parent_qobject())
        self._host._online_lib_sync_worker = worker

        def _handle_ok(books: list[RemoteBook], sync_result: Any, w: Any = worker, sid: str = source.source_id) -> None:
            was_cancelled = bool(w.is_cancelled())
            if getattr(self._host, "_online_lib_sync_worker", None) is w:
                self._host._online_lib_sync_worker = None
            if self.is_closing():
                return
            on_done(sid, books, sync_result, was_cancelled)

        def _handle_err(err: str, w: Any = worker) -> None:
            if getattr(self._host, "_online_lib_sync_worker", None) is w:
                self._host._online_lib_sync_worker = None
            if self.is_closing():
                return
            on_error(err)

        worker.progress.connect(on_progress)
        worker.finished_ok.connect(_handle_ok)
        worker.finished_error.connect(_handle_err)
        worker.finished.connect(worker.deleteLater)
        worker.start()
        return True

    def start_download(
        self,
        source: LibrarySourceConfig,
        credentials: OnlineLibraryCredentials,
        *,
        db_path: str,
        storage_root: str,
        books: list[RemoteBook],
        filename_tokens: list[dict] | None,
        app_filename_mode: str = "",
        on_progress: Callable[[int, int, int, int, str], None],
        on_done: Callable[[Any], None],
        on_error: Callable[[str], None],
    ) -> bool:
        """Запускает фоновое скачивание выбранных книг сетевой библиотеки."""
        if self.is_closing() or self.is_busy() or not books:
            return False

        dl_kwargs: dict[str, Any] = {
            "source": source,
            "credentials": credentials,
            "db_path": db_path,
            "storage_root": storage_root,
            "books": books,
            "filename_tokens": filename_tokens,
            "parent": self._parent_qobject(),
        }
        if self._download_worker_factory is OnlineLibraryDownloadWorker:
            dl_kwargs["app_filename_mode"] = app_filename_mode
        worker = self._download_worker_factory(**dl_kwargs)
        self._host._online_lib_dl_worker = worker

        def _handle_ok(summary: Any, w: Any = worker) -> None:
            if getattr(self._host, "_online_lib_dl_worker", None) is w:
                self._host._online_lib_dl_worker = None
            if self.is_closing():
                return
            on_done(summary)

        def _handle_err(err: str, w: Any = worker) -> None:
            if getattr(self._host, "_online_lib_dl_worker", None) is w:
                self._host._online_lib_dl_worker = None
            if self.is_closing():
                return
            on_error(err)

        worker.progress.connect(on_progress)
        worker.finished_ok.connect(_handle_ok)
        worker.finished_error.connect(_handle_err)
        worker.finished.connect(worker.deleteLater)
        worker.start()
        return True

    def cancel_active(self) -> None:
        """Отменяет активный воркер синхронизации или скачивания."""
        for attr in ("_online_lib_sync_worker", "_online_lib_dl_worker"):
            worker = getattr(self._host, attr, None)
            if worker is not None:
                try:
                    if worker.isRunning():
                        worker.cancel()
                except RuntimeError:
                    pass

    def start_preview(
        self,
        req_id: int,
        book: RemoteBook,
        *,
        on_done: Callable[[int, RemoteBook, dict[str, Any]], None],
    ) -> bool:
        """Запускает неблокирующее извлечение обложки и аннотации локальной книги."""
        if self.is_closing():
            return False
        workers = getattr(self._host, "_online_lib_preview_workers", None)
        if workers is None:
            workers = set()
            self._host._online_lib_preview_workers = workers
        worker = self._preview_worker_factory(req_id, book, parent=self._parent_qobject())
        workers.add(worker)

        def _handle_done(rid: int, b: RemoteBook, details: dict[str, Any], w: Any = worker) -> None:
            workers.discard(w)
            if self.is_closing():
                return
            on_done(rid, b, details)

        def _handle_finished(w: Any = worker) -> None:
            workers.discard(w)
            w.deleteLater()

        worker.finished_preview.connect(_handle_done)
        worker.finished.connect(_handle_finished)
        worker.start()
        return True

    def start_bg_task(
        self,
        fn: Callable[[], Any],
        *,
        on_done: Callable[[Any], None],
        on_error: Callable[[str], None],
    ) -> bool:
        """Запускает одиночную фоновую операцию (чтение/запись метаданных или CBR → CBZ)."""
        if self.is_closing() or self.is_busy():
            return False
        worker = self._bg_worker_factory(fn, parent=self._parent_qobject())
        self._host._online_lib_bg_worker = worker

        def _handle_ok(res: Any, w: Any = worker) -> None:
            if getattr(self._host, "_online_lib_bg_worker", None) is w:
                self._host._online_lib_bg_worker = None
            if self.is_closing():
                return
            on_done(res)

        def _handle_err(err: str, w: Any = worker) -> None:
            if getattr(self._host, "_online_lib_bg_worker", None) is w:
                self._host._online_lib_bg_worker = None
            if self.is_closing():
                return
            on_error(err)

        worker.finished_ok.connect(_handle_ok)
        worker.finished_error.connect(_handle_err)
        worker.finished.connect(worker.deleteLater)
        worker.start()
        return True

    def start_verify_task(
        self,
        fn: Callable[[], Any],
        *,
        on_done: Callable[[Any], None],
        on_error: Callable[[str], None],
    ) -> bool:
        """Запускает фоновую сверку локальных файлов без блокировки основных операций источника."""
        if self.is_closing():
            return False
        req_id = int(getattr(self._host, "_online_verify_req_id", 0)) + 1
        self._host._online_verify_req_id = req_id
        workers = getattr(self._host, "_online_lib_verify_workers", None)
        if workers is None:
            workers = set()
            self._host._online_lib_verify_workers = workers
        worker = self._bg_worker_factory(fn, parent=self._parent_qobject())
        workers.add(worker)
        self._host._online_lib_verify_worker = worker

        def _cleanup(w: Any = worker) -> None:
            workers.discard(w)
            if getattr(self._host, "_online_lib_verify_worker", None) is w:
                self._host._online_lib_verify_worker = None

        def _handle_ok(res: Any, w: Any = worker, rid: int = req_id) -> None:
            _cleanup(w)
            if self.is_closing() or int(getattr(self._host, "_online_verify_req_id", 0)) != rid:
                return
            on_done(res)

        def _handle_err(err: str, w: Any = worker, rid: int = req_id) -> None:
            _cleanup(w)
            if self.is_closing() or int(getattr(self._host, "_online_verify_req_id", 0)) != rid:
                return
            on_error(err)

        def _handle_finished(w: Any = worker) -> None:
            _cleanup(w)
            try:
                w.deleteLater()
            except RuntimeError:
                pass

        worker.finished_ok.connect(_handle_ok)
        worker.finished_error.connect(_handle_err)
        worker.finished.connect(_handle_finished)
        worker.start()
        return True

    def stop_verify_task(self, timeout_ms: int = 1500) -> None:
        """Останавливает фоновую сверку локальных файлов при закрытии окна или очистке индекса."""
        self._host._online_verify_req_id = int(getattr(self._host, "_online_verify_req_id", 0)) + 1
        workers = getattr(self._host, "_online_lib_verify_workers", None)
        pending = list(workers) if workers else []
        cur = getattr(self._host, "_online_lib_verify_worker", None)
        if cur is not None and cur not in pending:
            pending.append(cur)
        if workers is not None:
            workers.clear()
        self._host._online_lib_verify_worker = None
        for worker in pending:
            stop_qthread_safely(worker, timeout_ms=timeout_ms, label="_OnlineVerifyWorker")

    def stop_preview_tasks(self, timeout_ms: int = 1500) -> None:
        """Инвалидирует и безопасно останавливает все активные воркеры превью."""
        self._host._online_preview_req_id = int(getattr(self._host, "_online_preview_req_id", 0)) + 1
        workers = getattr(self._host, "_online_lib_preview_workers", None)
        pending = list(workers) if workers else []
        if workers is not None:
            workers.clear()
        for worker in pending:
            stop_qthread_safely(worker, timeout_ms=timeout_ms, label="_OnlinePreviewWorker")

    def start_query_task(
        self,
        fn: Callable[[], Any],
        *,
        on_done: Callable[[Any], None],
        on_error: Callable[[str], None],
    ) -> bool:
        """Запускает фоновый SQLite-запрос каталога с latest-wins (req_id) и защитой _closing."""
        if self.is_closing():
            return False
        req_id = int(getattr(self._host, "_online_query_req_id", 0)) + 1
        self._host._online_query_req_id = req_id
        workers = getattr(self._host, "_online_lib_query_workers", None)
        if workers is None:
            workers = set()
            self._host._online_lib_query_workers = workers
        worker = self._bg_worker_factory(fn, parent=self._parent_qobject())
        workers.add(worker)
        self._host._online_lib_query_worker = worker

        def _cleanup(w: Any = worker) -> None:
            workers.discard(w)
            if getattr(self._host, "_online_lib_query_worker", None) is w:
                self._host._online_lib_query_worker = None

        def _handle_ok(res: Any, w: Any = worker, rid: int = req_id) -> None:
            _cleanup(w)
            if self.is_closing() or int(getattr(self._host, "_online_query_req_id", 0)) != rid:
                return
            on_done(res)

        def _handle_err(err: str, w: Any = worker, rid: int = req_id) -> None:
            _cleanup(w)
            if self.is_closing() or int(getattr(self._host, "_online_query_req_id", 0)) != rid:
                return
            on_error(err)

        def _handle_finished(w: Any = worker) -> None:
            _cleanup(w)
            try:
                w.deleteLater()
            except RuntimeError:
                pass

        worker.finished_ok.connect(_handle_ok)
        worker.finished_error.connect(_handle_err)
        worker.finished.connect(_handle_finished)
        worker.start()
        return True

    def stop_query_task(self, timeout_ms: int = 1500) -> None:
        """Инвалидирует и безопасно останавливает все активные фоновые SQLite-запросы каталога."""
        self._host._online_query_req_id = int(getattr(self._host, "_online_query_req_id", 0)) + 1
        workers = getattr(self._host, "_online_lib_query_workers", None)
        pending = list(workers) if workers else []
        cur = getattr(self._host, "_online_lib_query_worker", None)
        if cur is not None and cur not in pending:
            pending.append(cur)
        if workers is not None:
            workers.clear()
        self._host._online_lib_query_worker = None
        for worker in pending:
            stop_qthread_safely(worker, timeout_ms=timeout_ms, label="_OnlineQueryWorker")

    def start_import_for_reader(
        self,
        explicit_entries: list[dict[str, Any]],
        *,
        library_metadata_policy: str,
        on_loaded: Callable[[list[dict[str, Any]], bool, list[Any]], None],
    ) -> bool:
        """Запускает FileImportWorker через LibraryTaskRunner для отправки скачанных книг на ридер."""
        if hasattr(self._host, "_get_library_task_runner"):
            runner = self._host._get_library_task_runner()
        else:
            runner = LibraryTaskRunner(self._host)
        return runner.start_import_for_reader(
            explicit_entries,
            library_metadata_policy=library_metadata_policy,
            on_loaded=on_loaded,
        )
