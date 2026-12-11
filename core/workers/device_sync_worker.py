"""Фоновый воркер доставки книг на ридеры (MTP, USB/Folder + Kobo DB, reMarkable, WebDAV, SFTP, KOReader)."""

import copy
import os
import sys
import threading

from PyQt6.QtCore import QThread, pyqtSignal

from core.fb2_processor import ConversionCancelledError
from core.i18n import tr
from core.logger import get_logger

logger = get_logger("workers")


class DeviceSyncWorker(QThread):
    """Фоновый поток доставки книг на ридер (MTP, USB/Folder + Kobo DB, reMarkable, WebDAV, SFTP, KOReader)."""

    status_changed = pyqtSignal(str)
    sync_progress = pyqtSignal(int, str)
    finished_sync = pyqtSignal(bool, str, bool)

    def __init__(
        self,
        mode,
        source_dir,
        target_dir,
        dry_run=False,
        explicit_files=None,
        device_id=None,
        app_settings=None,
        book_metadata_map=None,
        parent=None,
    ):
        super().__init__(parent)
        self.mode = str(mode or "mtp").strip().lower()
        self.source_dir = source_dir
        self.target_dir = target_dir
        self.dry_run = bool(dry_run)
        self.explicit_files = list(explicit_files or [])
        self.device_id = device_id
        self.app_settings = copy.deepcopy(app_settings or {})
        self.book_metadata_map = copy.deepcopy(book_metadata_map or {})
        self.sent_count = 0
        self.skipped_count = 0
        self.last_error_code = ""
        self.last_error_path = ""
        self._cancel_event = threading.Event()

    def cancel(self):
        self._cancel_event.set()
        self.requestInterruption()

    def _emit_folder_like_summary(self, res):
        self.sent_count = len(res.get("copied") or [])
        self.skipped_count = len(res.get("skipped") or [])
        self.sync_progress.emit(100, tr("converter.progress_sync_done", count=self.sent_count))
        lines = []
        if res.get("copied"):
            prefix = tr("settings.sync_dry_would_copy") if self.dry_run else tr("settings.sync_copied")
            lines.append(f"{prefix} ({len(res['copied'])}):")
            lines.extend(f"  • {name}" for name in res["copied"])
        if res.get("skipped"):
            lines.append(f"{tr('settings.sync_skipped')} ({len(res['skipped'])})")
        kobo_db = res.get("kobo_db")
        if isinstance(kobo_db, dict) and kobo_db.get("applied"):
            shelves_cnt = len(kobo_db.get("shelves_created") or [])
            links_cnt = int(kobo_db.get("shelf_links", 0) or 0)
            books_cnt = int(kobo_db.get("updated_books", 0) or 0) + int(kobo_db.get("inserted_stubs", 0) or 0)
            lines.append(
                tr("settings.sync_kobo_db_summary", books=books_cnt, shelves=shelves_cnt, links=links_cnt)
            )
        if not lines:
            lines.append(tr("settings.sync_nothing"))
        self.finished_sync.emit(True, "\n".join(lines), self.dry_run)

    def _make_progress_cb(self, start_pct=10, span_pct=85):
        def _cb(cur, total, fname):
            pct = start_pct + int(span_pct * cur / max(1, total))
            self.sync_progress.emit(
                pct,
                tr("converter.progress_sync_file", cur=cur, total=total, name=fname),
            )

        return _cb

    def run(self):
        from core.device_sync import (
            DevicePermissionError,
            resolve_usb_reader_target,
            sync_books_to_mtp_device,
            sync_folder_to_mounted_device,
        )
        from core.mtp import MtpCancelledError, MtpUnavailableError

        cfg = self.app_settings or {}
        try:
            if self.mode == "mtp":
                self.status_changed.emit("syncing")
                self.sync_progress.emit(10, tr("converter.progress_sync_connect"))

                res = sync_books_to_mtp_device(
                    self.source_dir,
                    target_dir=self.target_dir or "documents/books",
                    dry_run=self.dry_run,
                    explicit_files=self.explicit_files,
                    device_id=self.device_id,
                    progress_callback=self._make_progress_cb(15, 80),
                    cancel_event=self._cancel_event,
                )
                if res.get("no_books"):
                    logger.warning("В папке-источнике не найдено готовых книг для ридера: %s", self.source_dir)
                    self.finished_sync.emit(
                        False,
                        tr("settings.sync_err_no_books_in_source", source=os.path.abspath(self.source_dir)),
                        self.dry_run,
                    )
                    return

                self.sent_count = len(res["copied"])
                self.skipped_count = len(res["skipped"])
                self.sync_progress.emit(100, tr("converter.progress_sync_done", count=self.sent_count))
                if self.sent_count > 0:
                    summary_msg = (
                        tr("converter.msg_sync_dry_count", count=self.sent_count)
                        if self.dry_run
                        else tr("converter.msg_sync_done_count", count=self.sent_count)
                    )
                else:
                    summary_msg = tr("converter.msg_sync_done_none")
                self.finished_sync.emit(True, summary_msg, self.dry_run)
                return

            if self._cancel_event.is_set() or self.isInterruptionRequested():
                raise ConversionCancelledError("Cancelled")

            if self.mode == "remarkable":
                from core.remarkable_driver import sync_books_to_remarkable

                self.status_changed.emit("syncing")
                self.sync_progress.emit(10, tr("converter.progress_sync_connect"))
                res = sync_books_to_remarkable(
                    self.source_dir,
                    cfg,
                    dry_run=self.dry_run,
                    explicit_files=self.explicit_files,
                    progress_callback=self._make_progress_cb(15, 80),
                    cancel_event=self._cancel_event,
                )
                if res.get("no_books"):
                    self.finished_sync.emit(
                        False,
                        tr("settings.sync_err_no_books_in_source", source=os.path.abspath(self.source_dir)),
                        self.dry_run,
                    )
                    return
                self._emit_folder_like_summary(res)
                return

            if self.mode == "webdav":
                from core.network_delivery import sync_books_to_webdav

                self.status_changed.emit("syncing")
                self.sync_progress.emit(10, tr("converter.progress_sync_connect"))
                remote_dir = str(cfg.get("webdav_remote_dir") or "").strip()
                if self.target_dir and self.target_dir != "documents/books":
                    remote_dir = self.target_dir
                res = sync_books_to_webdav(
                    self.source_dir,
                    str(cfg.get("webdav_url") or ""),
                    username=str(cfg.get("webdav_username") or ""),
                    password=str(cfg.get("webdav_password") or ""),
                    remote_dir=remote_dir,
                    dry_run=self.dry_run,
                    explicit_files=self.explicit_files,
                    progress_callback=self._make_progress_cb(15, 80),
                    cancel_event=self._cancel_event,
                )
                if res.get("no_books"):
                    self.finished_sync.emit(
                        False,
                        tr("settings.sync_err_no_books_in_source", source=os.path.abspath(self.source_dir)),
                        self.dry_run,
                    )
                    return
                self._emit_folder_like_summary(res)
                return

            if self.mode == "sftp":
                from core.network_delivery import sync_books_to_sftp

                self.status_changed.emit("syncing")
                self.sync_progress.emit(10, tr("converter.progress_sync_connect"))
                remote_dir = str(cfg.get("sftp_remote_dir") or "").strip()
                if self.target_dir and self.target_dir != "documents/books":
                    remote_dir = self.target_dir
                try:
                    sftp_port = int(cfg.get("sftp_port") or 22)
                except (TypeError, ValueError):
                    sftp_port = 22
                res = sync_books_to_sftp(
                    self.source_dir,
                    str(cfg.get("sftp_host") or ""),
                    port=sftp_port,
                    username=str(cfg.get("sftp_username") or ""),
                    key_path=str(cfg.get("sftp_key_path") or ""),
                    remote_dir=remote_dir,
                    dry_run=self.dry_run,
                    explicit_files=self.explicit_files,
                    progress_callback=self._make_progress_cb(15, 80),
                    cancel_event=self._cancel_event,
                )
                if res.get("no_books"):
                    self.finished_sync.emit(
                        False,
                        tr("settings.sync_err_no_books_in_source", source=os.path.abspath(self.source_dir)),
                        self.dry_run,
                    )
                    return
                self._emit_folder_like_summary(res)
                return

            if self.mode == "koreader":
                from core.network_delivery import sync_books_to_koreader

                self.status_changed.emit("syncing")
                self.sync_progress.emit(10, tr("converter.progress_sync_connect"))
                remote_dir = str(cfg.get("koreader_remote_dir") or "").strip()
                if self.target_dir and self.target_dir != "documents/books":
                    remote_dir = self.target_dir
                try:
                    kr_port = int(cfg.get("koreader_port") or 9090)
                except (TypeError, ValueError):
                    kr_port = 9090
                res = sync_books_to_koreader(
                    self.source_dir,
                    host=str(cfg.get("koreader_host") or ""),
                    port=kr_port,
                    password=str(cfg.get("koreader_password") or ""),
                    remote_dir=remote_dir,
                    book_metadata_map=self.book_metadata_map,
                    dry_run=self.dry_run,
                    explicit_files=self.explicit_files,
                    progress_callback=self._make_progress_cb(15, 80),
                    cancel_event=self._cancel_event,
                )
                if res.get("no_books"):
                    self.finished_sync.emit(
                        False,
                        tr("settings.sync_err_no_books_in_source", source=os.path.abspath(self.source_dir)),
                        self.dry_run,
                    )
                    return
                self._emit_folder_like_summary(res)
                return

            self.status_changed.emit(tr("settings.sync_status_copying"))
            self.sync_progress.emit(5, tr("settings.sync_status_copying"))

            target_path = self.target_dir
            if self.mode == "usb":
                target_path = resolve_usb_reader_target(self.target_dir)

            kobo_enabled = str(cfg.get("kobo_db_sync_enabled", "true")).strip().lower() != "false"
            kobo_shelf_mode = str(cfg.get("kobo_shelf_mode", "series") or "series").strip().lower()
            kobo_first_plug = str(cfg.get("kobo_write_series_first_plug", "true")).strip().lower() != "false"

            res = sync_folder_to_mounted_device(
                self.source_dir,
                target_path,
                dry_run=self.dry_run,
                explicit_files=self.explicit_files,
                progress_callback=self._make_progress_cb(5, 90),
                cancel_event=self._cancel_event,
                kobo_db_enabled=kobo_enabled,
                kobo_shelf_mode=kobo_shelf_mode,
                kobo_write_series_first_plug=kobo_first_plug,
                book_metadata_map=self.book_metadata_map,
            )
            self._emit_folder_like_summary(res)
        except (ConversionCancelledError, MtpCancelledError):
            self.finished_sync.emit(False, tr("settings.sync_cancelled"), self.dry_run)
        except MtpUnavailableError as e:
            logger.error("MTP-бэкенд недоступен: %s", e)
            msg = tr("settings.sync_err_macos_libmtp") if sys.platform == "darwin" else str(e)
            self.finished_sync.emit(False, msg, self.dry_run)
        except DevicePermissionError as e:
            err_path = str(e).strip() if os.path.isabs(str(e).strip()) else os.path.abspath(self.source_dir)
            self.last_error_code = "permission"
            self.last_error_path = err_path
            logger.error("Нет прав доступа macOS к папке %s: %s", err_path, e)
            self.finished_sync.emit(
                False,
                tr("settings.sync_err_permission", source=err_path),
                self.dry_run,
            )
        except Exception as e:
            if self._cancel_event.is_set():
                self.finished_sync.emit(False, tr("settings.sync_cancelled"), self.dry_run)
                return
            logger.error("Ошибка синхронизации с ридером: %s", e)
            self.finished_sync.emit(False, str(e), self.dry_run)
