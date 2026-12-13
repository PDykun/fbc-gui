"""Фоновые Qt-воркеры и утилиты управления потоками приложения."""

import copy
import threading

from PyQt6.QtCore import QThread, pyqtSignal

try:
    from PyQt6.QtNetwork import QLocalServer, QLocalSocket

    HAS_QT_NETWORK = True
except ImportError:
    QLocalServer = None
    QLocalSocket = None
    HAS_QT_NETWORK = False

from core.email_sender import (
    EmailCancelledError,
)
from core.email_sender import (
    send_converted_files_via_email as send_email_attachments,
)
from core.email_sender import (
    send_test_email as dispatch_test_email,
)
from core.fb2_processor import convert_book_file
from core.logger import get_logger
from core.workers.conversion_worker import ConversionWorker
from core.workers.device_sync_worker import DeviceSyncWorker
from core.workers.import_workers import FileImportWorker, InpxIndexWorker
from core.workers.ipc_manager import SingleInstanceManager

logger = get_logger("workers")
_ORPHANED_THREADS = set()


def stop_qthread_safely(worker, timeout_ms=2500, label=""):
    """Корректно останавливает QThread и безопасно отсоединяет его при таймауте, предотвращая SIGABRT."""
    if worker is None:
        return True
    try:
        if hasattr(worker, "cancel"):
            worker.cancel()
        if hasattr(worker, "requestInterruption"):
            worker.requestInterruption()
        if not worker.isRunning():
            return True
        if worker.wait(int(timeout_ms)):
            return True
    except RuntimeError:
        return True

    logger.warning(
        "Фоновый поток %s не завершился за %d мс; отсоединяем до естественного завершения",
        label or type(worker).__name__,
        int(timeout_ms),
    )
    try:
        worker.disconnect()
    except (TypeError, RuntimeError):
        pass
    try:
        worker.blockSignals(False)
    except RuntimeError:
        pass
    try:
        worker.setParent(None)
    except RuntimeError:
        return False

    _ORPHANED_THREADS.add(worker)

    def _cleanup_orphan(w=worker):
        _ORPHANED_THREADS.discard(w)
        try:
            w.deleteLater()
        except RuntimeError:
            pass

    try:
        worker.finished.connect(_cleanup_orphan)
        if not worker.isRunning():
            _cleanup_orphan()
    except RuntimeError:
        _ORPHANED_THREADS.discard(worker)
    return False


class TestEmailWorker(QThread):
    """Фоновый поток для отправки тестового письма SMTP без блокировки интерфейса."""

    finished_test = pyqtSignal(bool, str)

    def __init__(self, app_settings, app_name="FBC GUI", app_version="", parent=None):
        super().__init__(parent)
        self.app_settings = copy.deepcopy(app_settings or {})
        self.app_name = app_name
        self.app_version = app_version

    def run(self):
        try:
            dispatch_test_email(self.app_settings, self.app_name, self.app_version)
            self.finished_test.emit(True, "")
        except Exception as e:
            self.finished_test.emit(False, str(e))


class MetadataLookupWorker(QThread):
    """Фоновый поток Фазы 1: онлайн-поиск кандидатов метаданных по провайдерам."""

    finished_lookup = pyqtSignal(object)

    def __init__(
        self,
        title="",
        author="",
        isbn="",
        enabled_providers=None,
        google_books_api_key="",
        opds_url="",
        opds_username="",
        opds_password="",
        comicvine_api_key="",
        metron_username="",
        metron_password="",
        series="",
        num="",
        limit_per_provider=4,
        parent=None,
    ):
        super().__init__(parent)
        self.title = str(title or "")
        self.author = str(author or "")
        self.isbn = str(isbn or "")
        self.enabled_providers = list(enabled_providers) if enabled_providers is not None else None
        self.google_books_api_key = str(google_books_api_key or "")
        self.opds_url = str(opds_url or "")
        self.opds_username = str(opds_username or "")
        self.opds_password = str(opds_password or "")
        self.comicvine_api_key = str(comicvine_api_key or "")
        self.metron_username = str(metron_username or "")
        self.metron_password = str(metron_password or "")
        self.series = str(series or "")
        self.num = str(num or "")
        self.limit_per_provider = int(limit_per_provider or 4)
        self._cancel_event = threading.Event()

    def cancel(self):
        self._cancel_event.set()
        self.requestInterruption()

    def run(self):
        from core.metadata_lookup import LookupResult, search_book_metadata

        try:
            res = search_book_metadata(
                title=self.title,
                author=self.author,
                isbn=self.isbn,
                enabled_providers=self.enabled_providers,
                google_books_api_key=self.google_books_api_key,
                opds_url=self.opds_url,
                opds_username=self.opds_username,
                opds_password=self.opds_password,
                comicvine_api_key=self.comicvine_api_key,
                metron_username=self.metron_username,
                metron_password=self.metron_password,
                series=self.series,
                num=self.num,
                limit_per_provider=self.limit_per_provider,
                cancel_event=self._cancel_event,
            )
            self.finished_lookup.emit(res)
        except Exception as e:
            logger.error("Ошибка фонового поиска метаданных: %s", e)
            self.finished_lookup.emit(LookupResult(candidates=[], errors={"lookup": str(e)}))


class CoverFetchWorker(QThread):
    """Фоновый поток Фазы 2: скачивание и дедупликация обложек найденных кандидатов."""

    finished_covers = pyqtSignal(list)

    def __init__(
        self,
        candidates,
        max_covers=8,
        opds_url="",
        opds_username="",
        opds_password="",
        parent=None,
    ):
        super().__init__(parent)
        self.candidates = list(candidates or [])
        self.max_covers = int(max_covers or 8)
        self.opds_url = str(opds_url or "")
        self.opds_username = str(opds_username or "")
        self.opds_password = str(opds_password or "")
        self._cancel_event = threading.Event()

    def cancel(self):
        self._cancel_event.set()
        self.requestInterruption()

    def run(self):
        from core.metadata_lookup import fetch_candidate_covers

        try:
            covers = fetch_candidate_covers(
                self.candidates,
                max_covers=self.max_covers,
                opds_url=self.opds_url,
                opds_username=self.opds_username,
                opds_password=self.opds_password,
                cancel_event=self._cancel_event,
            )
            self.finished_covers.emit(covers)
        except Exception as e:
            logger.error("Ошибка фоновой загрузки обложек: %s", e)
            self.finished_covers.emit([])


class BackgroundTaskWorker(QThread):
    """Универсальный фоновый поток для файловых операций очереди без блокировки GUI."""

    finished_task = pyqtSignal(object, object)

    def __init__(self, fn, parent=None):
        super().__init__(parent)
        self._fn = fn

    def run(self):
        try:
            result = self._fn()
            self.finished_task.emit(result, None)
        except Exception as e:
            self.finished_task.emit(None, e)


class ProgressTaskWorker(QThread):
    """Фоновый поток для пакетных операций с индикацией прогресса и поддержкой отмены."""

    progress = pyqtSignal(int, int, str)
    finished_task = pyqtSignal(object, bool, object)

    def __init__(self, fn, parent=None):
        super().__init__(parent)
        self._fn = fn
        self._cancel_event = threading.Event()

    def cancel(self):
        self._cancel_event.set()
        self.requestInterruption()

    def is_cancelled(self):
        return self._cancel_event.is_set() or self.isInterruptionRequested()

    def run(self):
        def _emit_progress(cur, total, name=""):
            self.progress.emit(int(cur), int(total), str(name or ""))

        try:
            result = self._fn(_emit_progress, self._cancel_event)
            self.finished_task.emit(result, self.is_cancelled(), None)
        except Exception as e:
            self.finished_task.emit(None, self.is_cancelled(), e)


__all__ = [
    "BackgroundTaskWorker",
    "ConversionWorker",
    "CoverFetchWorker",
    "DeviceSyncWorker",
    "EmailCancelledError",
    "FileImportWorker",
    "HAS_QT_NETWORK",
    "InpxIndexWorker",
    "MetadataLookupWorker",
    "ProgressTaskWorker",
    "QLocalServer",
    "QLocalSocket",
    "SingleInstanceManager",
    "TestEmailWorker",
    "_ORPHANED_THREADS",
    "convert_book_file",
    "dispatch_test_email",
    "logger",
    "send_email_attachments",
    "stop_qthread_safely",
]
