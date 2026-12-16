"""Фоновый воркер пакетной конвертации книг через fb2cng и отправки по SMTP."""

import copy
import os
import sys
import threading
import time
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait

from PyQt6.QtCore import QThread, pyqtSignal

from core.comic_converter import convert_comic_file as _default_convert_comic_file
from core.comic_importer import is_comic_book_data
from core.email_sender import EmailCancelledError
from core.email_sender import send_converted_files_via_email as _default_send_email_attachments
from core.fb2_processor import (
    ConversionCancelledError,
    should_skip_existing_conversion,
    simulate_fbc_target,
)
from core.fb2_processor import convert_book_file as _default_convert_book_file
from core.i18n import tr
from core.logger import get_logger

logger = get_logger("workers")


def _resolve_convert_book_file():
    facade = sys.modules.get("core.workers")
    if facade is not None and hasattr(facade, "convert_book_file"):
        return facade.convert_book_file
    return _default_convert_book_file


def _resolve_convert_comic_file():
    facade = sys.modules.get("core.workers")
    if facade is not None and hasattr(facade, "convert_comic_file"):
        return facade.convert_comic_file
    return _default_convert_comic_file


def _resolve_send_email_attachments():
    facade = sys.modules.get("core.workers")
    if facade is not None and hasattr(facade, "send_email_attachments"):
        return facade.send_email_attachments
    return _default_send_email_attachments


class ConversionWorker(QThread):
    """Фоновый поток пакетной конвертации книг через fb2cng и опциональной отправки по SMTP."""

    convert_progress = pyqtSignal(int, str)
    email_progress = pyqtSignal(int, str)
    item_status = pyqtSignal(str, str, str)
    item_outputs = pyqtSignal(str, list)
    finished_all = pyqtSignal(int, list, list, str, bool, list)

    def __init__(
        self,
        items,
        selected_format,
        save_mode,
        custom_dir,
        title_style_params,
        compression,
        email_enabled,
        app_settings,
        debug=False,
        no_cover=False,
        skip_existing=False,
        fbc_cmd="",
        fbc_config="",
        base_dir="",
        app_name="FBC GUI",
        app_version="",
        library_temp_dir="",
        temp_for_all=False,
        parent=None,
    ):
        super().__init__(parent)
        self.items = items
        self.selected_format = selected_format
        self.save_mode = save_mode
        self.custom_dir = custom_dir
        self.title_style_params = copy.deepcopy(title_style_params)
        self.compression = compression
        self.email_enabled = email_enabled
        self.app_settings = copy.deepcopy(app_settings or {})
        self.debug = bool(debug)
        self.no_cover = bool(no_cover)
        self.skip_existing = bool(skip_existing)
        self.skipped_count = 0
        self.fbc_cmd = fbc_cmd
        self.fbc_config = fbc_config
        self.base_dir = base_dir
        self.app_name = app_name
        self.app_version = app_version
        self.library_temp_dir = str(library_temp_dir or "")
        self.temp_for_all = bool(temp_for_all)
        self._cancel_event = threading.Event()

    def cancel(self):
        """Немедленно сигнализирует отмену всем активным процессам fbc и очереди задач."""
        self._cancel_event.set()
        self.requestInterruption()

    def _resolve_worker_count(self, total):
        raw = str(self.app_settings.get("convert_workers", "auto")).strip().lower()
        if raw.isdigit():
            workers = max(1, min(8, int(raw)))
        else:
            workers = min(4, max(1, os.cpu_count() or 2))
        return max(1, min(workers, total))

    def _convert_single_item(self, idx, data):
        item_id = data.get("item_id", "")
        original_path = data["path"]
        source_label = data.get("display_name") or os.path.basename(original_path)
        display_name = simulate_fbc_target(
            data["meta"],
            self.selected_format,
            self.app_settings.get("filename_mode", "default"),
            self.app_settings.get("filename_tokens"),
            source_name=source_label,
            archive_entry=data.get("archive_entry"),
        )
        from core.config import is_library_book_item, resolve_book_output_dir

        is_lib_book = is_library_book_item(data, self.app_settings)
        dest_dir = resolve_book_output_dir(
            data,
            self.save_mode,
            self.custom_dir,
            self.app_settings,
            library_temp_dir=self.library_temp_dir,
            temp_for_all=self.temp_for_all,
        )
        use_temp_dir = bool(self.library_temp_dir and (self.temp_for_all or is_lib_book))
        fn_translit = str(self.app_settings.get("file_name_transliterate", "false")).strip().lower() == "true"

        if (
            self.skip_existing
            and not self.debug
            and not use_temp_dir
            and should_skip_existing_conversion(data, dest_dir, display_name, transliterate=fn_translit)
        ):
            logger.info("Конвертация ПРОПУЩЕНА (актуальный файл уже существует): %s", source_label)
            if item_id:
                self.item_status.emit(item_id, "skipped", "")
            return idx, display_name, source_label, [], None, False, True

        if item_id:
            self.item_status.emit(item_id, "running", "")

        t0 = time.monotonic()
        try:
            try:
                jpeg_q = int(self.app_settings.get("jpeg_quality_level", "95"))
            except (TypeError, ValueError):
                jpeg_q = 95
            if is_comic_book_data(data):
                comic_fn = _resolve_convert_comic_file()
                created = comic_fn(
                    data,
                    dest_dir,
                    self.selected_format,
                    app_settings=self.app_settings,
                    cancel_event=self._cancel_event,
                    no_cover=self.no_cover,
                    claimed_outputs=self._claimed_outputs,
                    image_color_profile=self.app_settings.get("image_color_profile", "none"),
                    jpeg_quality=jpeg_q,
                    image_color_profile_custom=self.app_settings.get("image_color_profile_custom"),
                )
            else:
                convert_fn = _resolve_convert_book_file()
                created = convert_fn(
                    self.fbc_cmd,
                    self.fbc_config,
                    self.base_dir,
                    data,
                    dest_dir,
                    self.selected_format,
                    self.title_style_params,
                    compression=self.compression,
                    cancel_event=self._cancel_event,
                    debug=self.debug,
                    no_cover=self.no_cover,
                    claimed_outputs=self._claimed_outputs,
                    image_color_profile=self.app_settings.get("image_color_profile", "none"),
                    jpeg_quality=jpeg_q,
                    image_color_profile_custom=self.app_settings.get("image_color_profile_custom"),
                )
            elapsed = time.monotonic() - t0
            logger.info(
                "Конвертация ОК [%.2fs]: %s -> %s",
                elapsed,
                source_label,
                ", ".join(os.path.basename(p) for p in created),
            )
            if item_id:
                if created and not use_temp_dir:
                    self.item_outputs.emit(item_id, list(created))
                self.item_status.emit(item_id, "ok", "")
            return idx, display_name, source_label, created, None, False, False
        except ConversionCancelledError:
            elapsed = time.monotonic() - t0
            logger.info("Конвертация ОТМЕНЕНА [%.2fs]: %s", elapsed, source_label)
            if item_id:
                self.item_status.emit(item_id, "cancelled", "")
            return idx, display_name, source_label, [], None, True, False
        except Exception as e:
            elapsed = time.monotonic() - t0
            logger.error("Конвертация ОШИБКА [%.2fs]: %s: %s", elapsed, source_label, e)
            if item_id:
                self.item_status.emit(item_id, "error", str(e))
            return idx, display_name, source_label, [], str(e), False, False

    def run(self):
        total = len(self.items)
        if total == 0:
            self.finished_all.emit(0, [], [], "", False, [])
            return

        workers = self._resolve_worker_count(total)
        batch_t0 = time.monotonic()
        logger.info(
            "Старт пакетной конвертации: книг=%d, формат=%s, потоков=%d, email=%s, debug=%s",
            total,
            self.selected_format,
            workers,
            self.email_enabled,
            self.debug,
        )

        self._claimed_outputs = set()
        results_by_idx = {}
        errors_by_idx = {}
        completed = 0
        cancelled = False
        email_error = ""

        first_item = self.items[0]
        first_display = simulate_fbc_target(
            first_item["meta"],
            self.selected_format,
            self.app_settings.get("filename_mode", "default"),
            self.app_settings.get("filename_tokens"),
            source_name=first_item.get("display_name") or first_item.get("path"),
            archive_entry=first_item.get("archive_entry"),
        )
        self.convert_progress.emit(
            0,
            tr("converter.progress_convert_file", cur=1, total=total, name=first_display),
        )

        with ThreadPoolExecutor(max_workers=workers) as executor:
            pending = set()
            next_idx = 0

            while next_idx < total and len(pending) < workers:
                if self.isInterruptionRequested() or self._cancel_event.is_set():
                    cancelled = True
                    break
                pending.add(executor.submit(self._convert_single_item, next_idx, self.items[next_idx]))
                next_idx += 1

            while pending:
                done, pending = wait(pending, timeout=0.15, return_when=FIRST_COMPLETED)
                for fut in done:
                    idx, display_name, source_label, created, err_msg, was_cancelled, was_skipped = fut.result()
                    if was_cancelled:
                        cancelled = True
                        continue
                    completed += 1
                    if was_skipped:
                        self.skipped_count += 1
                    elif err_msg:
                        errors_by_idx[idx] = (source_label, err_msg)
                    else:
                        results_by_idx[idx] = created
                    self.convert_progress.emit(
                        completed,
                        tr("converter.progress_convert_file", cur=completed, total=total, name=display_name),
                    )

                if self.isInterruptionRequested() or self._cancel_event.is_set():
                    cancelled = True
                    for fut in list(pending):
                        fut.cancel()
                    continue

                while next_idx < total and len(pending) < workers:
                    if self.isInterruptionRequested() or self._cancel_event.is_set():
                        cancelled = True
                        break
                    pending.add(executor.submit(self._convert_single_item, next_idx, self.items[next_idx]))
                    next_idx += 1

        converted_files = []
        for idx in sorted(results_by_idx.keys()):
            converted_files.extend(results_by_idx[idx])
        success_count = len(results_by_idx)
        convert_errors = [errors_by_idx[idx] for idx in sorted(errors_by_idx.keys())]
        failed_items = [self.items[idx] for idx in sorted(errors_by_idx.keys())]

        logger.info(
            "Завершение конвертации за %.2fs: успешно=%d, ошибок=%d, отменено=%s",
            time.monotonic() - batch_t0,
            success_count,
            len(convert_errors),
            cancelled,
        )

        if not cancelled:
            self.convert_progress.emit(
                total,
                tr("converter.progress_convert_done", total=total),
            )

        if not cancelled and self.email_enabled and converted_files:
            try:
                logger.info(
                    "Отправка %d файлов на %s",
                    len(converted_files),
                    self.app_settings.get("email_to", ""),
                )
                send_fn = _resolve_send_email_attachments()
                send_fn(
                    self.app_settings,
                    converted_files,
                    self.app_name,
                    self.app_version,
                    progress_callback=lambda pct, txt: self.email_progress.emit(pct, txt),
                    cancel_event=self._cancel_event,
                )
                logger.info("Отправка по SMTP завершена успешно")
            except EmailCancelledError:
                logger.info("Отправка по SMTP отменена пользователем")
                cancelled = True
            except Exception as e:
                logger.exception("Ошибка отправки по SMTP: %s", e)
                email_error = str(e)

        self.finished_all.emit(
            success_count,
            converted_files,
            convert_errors,
            email_error,
            cancelled,
            failed_items,
        )
