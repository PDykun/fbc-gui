import copy
import getpass
import json
import os
import threading
import time
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait

from PyQt6.QtCore import QObject, QThread, QTimer, pyqtSignal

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
from core.fb2_processor import (
    DEFAULT_LIBRARY_METADATA_POLICY,
    ConversionCancelledError,
    collect_book_paths,
    convert_book_file,
    copy_meta_dict,
    detect_source_format,
    extract_cover_from_fb2,
    iter_fb2_from_file,
    load_book_xml,
    merge_library_metadata,
    normalize_library_metadata_policy,
    parse_metadata,
    quick_check_fb2,
    should_skip_existing_conversion,
    simulate_fbc_target,
)
from core.i18n import tr
from core.logger import get_logger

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


class FileImportWorker(QThread):
    """Фоновый поток сканирования папок/архивов и разбора метаданных FB2 без хранения сырого XML в памяти."""

    progress = pyqtSignal(int, int, str)
    finished_import = pyqtSignal(list, bool, list)

    def __init__(
        self,
        filepaths,
        existing_keys=None,
        parent=None,
        explicit_entries=None,
        library_metadata_policy=DEFAULT_LIBRARY_METADATA_POLICY,
    ):
        super().__init__(parent)
        self.filepaths = list(filepaths or [])
        self.explicit_entries = list(explicit_entries or [])
        self.existing_keys = set(existing_keys or ())
        self.library_metadata_policy = normalize_library_metadata_policy(library_metadata_policy)
        self.skipped_files = []

    def _build_book_entry(
        self,
        path,
        archive_entry,
        source_key,
        display_name,
        xml_bytes,
        from_library=False,
        library_meta=None,
    ):
        from core.fb2.xml_io import _parse_fb2_root_with_validity

        root, xml_valid_strict = _parse_fb2_root_with_validity(xml_bytes)
        file_meta = parse_metadata(xml_bytes, root=root)
        lib_meta_copy = copy.deepcopy(library_meta) if isinstance(library_meta, dict) and library_meta else None
        if lib_meta_copy:
            meta = merge_library_metadata(
                file_meta,
                lib_meta_copy,
                policy=self.library_metadata_policy,
            )
            meta_source = "library" if meta != file_meta else "file"
        else:
            meta = copy_meta_dict(file_meta)
            meta_source = "file"
        cover_bytes, cover_mime = extract_cover_from_fb2(xml_bytes, root=root)
        warnings = quick_check_fb2(
            xml_bytes,
            meta=meta,
            cover_bytes=cover_bytes,
            xml_valid_strict=xml_valid_strict,
        )
        return {
            'path': path,
            'archive_entry': archive_entry,
            'source_key': source_key,
            'display_name': display_name,
            'source_format': detect_source_format(path, archive_entry),
            'from_library': bool(from_library),
            'meta': meta,
            'orig_meta': copy_meta_dict(file_meta),
            'baseline_meta': copy_meta_dict(meta),
            'library_meta': lib_meta_copy,
            'meta_source': meta_source,
            'orig_cover_bytes': cover_bytes,
            'orig_cover_mime': cover_mime,
            'cover_bytes': cover_bytes,
            'cover_mime': cover_mime,
            'cover_modified': False,
            'warnings': warnings,
        }

    def run(self):
        imported = []
        skipped = []
        cancelled = False
        seen_keys = set(self.existing_keys)

        if self.explicit_entries:
            import zipfile

            from core.fb2.xml_io import _read_zip_entry_limited

            total = len(self.explicit_entries)
            open_zips = {}
            try:
                for idx, item in enumerate(self.explicit_entries, start=1):
                    if self.isInterruptionRequested():
                        cancelled = True
                        break
                    path = item.get('path') or ''
                    archive_entry = item.get('archive_entry')
                    display_name = item.get('display_name') or os.path.basename(path)
                    source_key = f"{path}::{archive_entry}" if archive_entry else os.path.abspath(path)
                    self.progress.emit(idx, total, display_name)
                    if source_key in seen_keys:
                        continue
                    xml_bytes = None
                    err_detail = ""
                    if archive_entry is not None and path and os.path.isfile(path):
                        try:
                            zf = open_zips.get(path)
                            if zf is None:
                                zf = zipfile.ZipFile(path, 'r')
                                open_zips[path] = zf
                            xml_bytes = _read_zip_entry_limited(zf, archive_entry)
                        except Exception as e:
                            logger.warning("Не удалось прочитать исходный FB2 %s (%s): %s", path, archive_entry, e)
                            xml_bytes = None
                            err_detail = str(e)
                    else:
                        xml_bytes = load_book_xml(path, archive_entry)
                    if not xml_bytes:
                        skipped.append({"name": display_name, "reason": "parse_error", "detail": err_detail})
                        continue
                    seen_keys.add(source_key)
                    imported.append(
                        self._build_book_entry(
                            path,
                            archive_entry,
                            source_key,
                            display_name,
                            xml_bytes,
                            from_library=bool(item.get('from_library', False)),
                            library_meta=item.get('library_meta'),
                        )
                    )
            finally:
                for zf in open_zips.values():
                    try:
                        zf.close()
                    except Exception:
                        pass
            self.skipped_files = list(skipped)
            self.finished_import.emit(imported, cancelled, skipped)
            return

        from core.epub_importer import EpubDrmError
        from core.mobi_importer import MobiDrmError

        resolved_paths = collect_book_paths(self.filepaths)
        total = len(resolved_paths)
        for idx, path in enumerate(resolved_paths, start=1):
            if self.isInterruptionRequested():
                cancelled = True
                break
            base_name = os.path.basename(path)
            self.progress.emit(idx, total, base_name)
            yielded_any = False
            had_error = False

            def _on_item_error(name, code, detail, _base=base_name):
                nonlocal had_error
                had_error = True
                skipped.append({
                    "name": name or _base,
                    "reason": code or "parse_error",
                    "detail": str(detail or ""),
                })

            try:
                for source_key, archive_entry, display_name, xml_bytes in iter_fb2_from_file(
                    path, on_error=_on_item_error
                ):
                    if self.isInterruptionRequested():
                        cancelled = True
                        break
                    yielded_any = True
                    if source_key in seen_keys or not xml_bytes:
                        continue
                    seen_keys.add(source_key)
                    imported.append(self._build_book_entry(path, archive_entry, source_key, display_name, xml_bytes))
            except (EpubDrmError, MobiDrmError) as e:
                had_error = True
                logger.warning("Пропущена DRM-защищённая книга %s: %s", base_name, e)
                skipped.append({"name": base_name, "reason": "drm", "detail": str(e)})
            except Exception as e:
                had_error = True
                logger.warning("Не удалось импортировать файл %s: %s", base_name, e)
                skipped.append({"name": base_name, "reason": "parse_error", "detail": str(e)})
            if cancelled:
                break
            if not yielded_any and not had_error:
                skipped.append({"name": base_name, "reason": "parse_error", "detail": ""})

        self.skipped_files = list(skipped)
        self.finished_import.emit(imported, cancelled, skipped)


class InpxIndexWorker(QThread):
    """Фоновый поток индексации локального INPX-файла в SQLite FTS5."""

    progress = pyqtSignal(int, int, str)
    finished_index = pyqtSignal(bool, object, bool)

    def __init__(self, db_path, inpx_path, parent=None):
        super().__init__(parent)
        self.db_path = db_path
        self.inpx_path = inpx_path
        self._cancel_event = threading.Event()

    def cancel(self):
        self._cancel_event.set()
        self.requestInterruption()

    def run(self):
        from core.inpx_library import InpxLibraryIndex

        index = None
        try:
            index = InpxLibraryIndex(self.db_path)
            info = index.build_index(
                self.inpx_path,
                progress_callback=lambda cur, tot, name: self.progress.emit(cur, tot, name),
                cancel_event=self._cancel_event,
            )
            self.finished_index.emit(True, info, False)
        except InterruptedError:
            self.finished_index.emit(False, "", True)
        except Exception as e:
            logger.error("Ошибка индексации INPX (%s): %s", self.inpx_path, e)
            self.finished_index.emit(False, str(e), False)
        finally:
            if index is not None:
                index.close()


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
            created = convert_book_file(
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

        first_display = simulate_fbc_target(
            self.items[0]["meta"],
            self.selected_format,
            self.app_settings.get("filename_mode", "default"),
            self.app_settings.get("filename_tokens"),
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
                send_email_attachments(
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


class SingleInstanceManager(QObject):
    """Обеспечивает единый экземпляр приложения на Windows/macOS через QLocalServer/QLocalSocket."""

    MAX_IPC_PAYLOAD_BYTES = 1024 * 1024
    _ALLOWED_IPC_EXTENSIONS = (".fb2", ".zip", ".epub", ".docx", ".txt", ".md", ".mobi", ".prc", ".azw", ".azw3", ".ttf", ".otf", ".woff", ".woff2")
    activation_requested = pyqtSignal(list)

    @classmethod
    def _is_allowed_ipc_path(cls, path):
        if not isinstance(path, str) or not path or "\x00" in path:
            return False
        if os.path.isdir(path):
            return True
        return os.path.isfile(path) and path.lower().endswith(cls._ALLOWED_IPC_EXTENSIONS)

    def __init__(self, server_name=None, parent=None):
        super().__init__(parent)
        if not server_name:
            try:
                user_slug = "".join(ch for ch in getpass.getuser() if ch.isalnum() or ch in ("_", "-")) or "user"
            except Exception:
                user_slug = "user"
            server_name = f"fbc_gui_single_instance_{user_slug}"
        self.server_name = server_name
        self._server = None

    def try_send_to_running(self, paths=None):
        """Пытается передать пути уже запущенному экземпляру; возвращает True, если он ответил."""
        if not HAS_QT_NETWORK or QLocalSocket is None:
            return False
        sock = QLocalSocket()
        sock.connectToServer(self.server_name)
        if not sock.waitForConnected(250):
            return False
        payload = json.dumps({"paths": list(paths or [])}, ensure_ascii=False).encode("utf-8")
        sock.write(payload)
        sock.flush()
        sock.waitForBytesWritten(500)
        sock.disconnectFromServer()
        return True

    def start_server(self):
        """Запускает локальный сервер для приёма файлов от повторных запусков."""
        if not HAS_QT_NETWORK or QLocalServer is None:
            return False
        QLocalServer.removeServer(self.server_name)
        self._server = QLocalServer(self)
        if hasattr(self._server, "setSocketOptions") and hasattr(QLocalServer, "SocketOption"):
            self._server.setSocketOptions(QLocalServer.SocketOption.UserAccessOption)
        self._server.newConnection.connect(self._on_new_connection)
        if not self._server.listen(self.server_name):
            logger.warning(
                "Не удалось запустить QLocalServer (%s): %s",
                self.server_name,
                self._server.errorString(),
            )
            self._server = None
            return False
        return True

    def _finalize_ipc_payload(self, conn, raw):
        try:
            conn.disconnectFromServer()
        except Exception:
            pass
        try:
            conn.deleteLater()
        except Exception:
            pass
        paths = []
        if len(raw) > self.MAX_IPC_PAYLOAD_BYTES:
            logger.warning(
                "IPC-сообщение отклонено: превышен лимит размера (%d байт)",
                self.MAX_IPC_PAYLOAD_BYTES,
            )
        elif raw:
            try:
                data = json.loads(raw.decode("utf-8", errors="replace"))
                if isinstance(data, dict) and isinstance(data.get("paths"), list):
                    paths = [p for p in data["paths"] if self._is_allowed_ipc_path(p)]
            except Exception as e:
                logger.warning("Некорректный JSON в IPC-сообщении: %s", e)
        self.activation_requested.emit(paths)

    def _on_new_connection(self):
        if self._server is None:
            return
        while self._server.hasPendingConnections():
            conn = self._server.nextPendingConnection()
            if conn is None:
                continue
            limit = self.MAX_IPC_PAYLOAD_BYTES + 1
            if hasattr(conn, "readyRead") and hasattr(conn, "disconnected"):
                state = {"chunks": [], "total": 0, "done": False}
                deadline_timer = QTimer(self)
                deadline_timer.setSingleShot(True)

                def _finish(c=conn, st=state, tm=deadline_timer):
                    if st["done"]:
                        return
                    st["done"] = True
                    tm.stop()
                    tm.deleteLater()
                    self._finalize_ipc_payload(c, b"".join(st["chunks"]))

                def _drain(c=conn, st=state, lim=limit, fin=_finish):
                    if st["done"]:
                        return
                    while st["total"] < lim and c.bytesAvailable() > 0:
                        part = bytes(c.read(lim - st["total"]))
                        if not part:
                            break
                        st["chunks"].append(part)
                        st["total"] += len(part)
                    if st["total"] >= lim:
                        fin()

                conn.readyRead.connect(_drain)
                conn.disconnected.connect(_finish)
                deadline_timer.timeout.connect(_finish)
                deadline_timer.start(500)
                if conn.bytesAvailable() > 0:
                    _drain()
                continue

            # Резервный путь для синхронных mock-соединений без Qt-сигналов (ограничен общим дедлайном 0.5 с)
            chunks = []
            total_len = 0
            deadline = time.monotonic() + 0.5
            if conn.bytesAvailable() > 0 or conn.waitForReadyRead(300):
                while total_len < limit and time.monotonic() < deadline:
                    part = bytes(conn.read(limit - total_len))
                    if part:
                        chunks.append(part)
                        total_len += len(part)
                    if total_len >= limit:
                        break
                    if conn.bytesAvailable() > 0:
                        continue
                    if not conn.waitForReadyRead(50):
                        break
            self._finalize_ipc_payload(conn, b"".join(chunks))

    def close(self):
        if self._server is not None:
            self._server.close()
            QLocalServer.removeServer(self.server_name)
            self._server = None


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
        import sys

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
