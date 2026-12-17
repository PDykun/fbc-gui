"""Фоновые воркеры Watch Folder: конвертация/доставка пакета (WatchJobWorker) и сканирование папок (WatchScanWorker)."""

from __future__ import annotations

import copy
import os
import sys
import tempfile
import threading

try:
    from PyQt6.QtCore import QThread, pyqtSignal
    HAS_PYQT = True
except ImportError:
    QThread = object
    HAS_PYQT = False

    def pyqtSignal(*_args, **_kwargs):
        return None

from core.config import DEFAULT_OUTPUT_FORMAT
from core.email_sender import send_converted_files_via_email
from core.fb2_processor import (
    ConversionCancelledError,
    convert_book_file,
    copy_meta_dict,
    extract_cover_from_fb2,
    iter_fb2_from_file,
    parse_metadata,
    simulate_fbc_target,
)
from core.logger import get_logger
from core.watch_enrich import prepare_watch_book_item as _default_prepare_watch_book_item
from core.watch_rules import (
    MAX_WATCHED_SUBDIRS,
    PRESET_CURRENT_TOKEN,
    WATCH_INTERNAL_SUBDIRS,
    apply_post_action,
    build_isolated_conversion_env,
)

logger = get_logger("watch_folder")


def _resolve_watch_hook(name: str, default):
    """Возвращает функцию с фасада core.watch_folder (если она подменена в тестах) или дефолт."""
    facade = sys.modules.get("core.watch_folder")
    if facade is not None:
        cand = getattr(facade, name, None)
        if callable(cand):
            return cand
    return default


class WatchJobWorker(QThread):
    """Фоновый поток обработки одного пакета файлов для правила Watch Folder."""

    job_finished = pyqtSignal(dict)

    def __init__(
        self,
        rule,
        filepaths,
        *,
        fbc_cmd,
        base_config_path,
        base_css_path,
        fonts_dir,
        presets_dir,
        base_dir,
        base_app_settings,
        app_name="FBC GUI",
        app_version="",
        on_output_path=None,
        parent=None,
    ):
        super().__init__(parent)
        self.rule = copy.deepcopy(rule)
        self.filepaths = list(filepaths or [])
        self.fbc_cmd = fbc_cmd
        self.base_config_path = base_config_path
        self.base_css_path = base_css_path
        self.fonts_dir = fonts_dir
        self.presets_dir = presets_dir
        self.base_dir = base_dir
        self.base_app_settings = copy.deepcopy(base_app_settings or {})
        self.app_name = app_name
        self.app_version = app_version
        self._on_output_path = on_output_path
        self._cancel_event = threading.Event()

    def cancel(self):
        self._cancel_event.set()
        self.requestInterruption()

    def _deliver_via_device_sync(self, converted_files, source_dir, book_metadata_map=None):
        from core.device_sync import (
            resolve_usb_reader_target,
            sync_books_to_mtp_device,
            sync_folder_to_mounted_device,
        )

        cfg = self.base_app_settings or {}
        mode = (self.rule.get("device_sync_mode") or cfg.get("device_sync_mode") or "mtp").lower()
        rule_target = str(self.rule.get("device_sync_target") or "").strip()
        target_dir = rule_target or cfg.get("device_sync_target") or "documents/books"

        if mode == "mtp":
            res = sync_books_to_mtp_device(
                source_dir,
                target_dir=target_dir,
                dry_run=False,
                explicit_files=converted_files,
                cancel_event=self._cancel_event,
            )
            if res.get("no_books"):
                raise RuntimeError("No converted books available for device sync")
            return

        if self._cancel_event.is_set() or self.isInterruptionRequested():
            raise ConversionCancelledError("Cancelled")

        if mode == "remarkable":
            from core.remarkable_driver import sync_books_to_remarkable

            res = sync_books_to_remarkable(
                source_dir,
                cfg,
                dry_run=False,
                explicit_files=converted_files,
                cancel_event=self._cancel_event,
            )
            if res.get("no_books"):
                raise RuntimeError("No converted books available for reMarkable sync")
            return

        if mode == "webdav":
            from core.network_delivery import sync_books_to_webdav

            res = sync_books_to_webdav(
                source_dir,
                str(cfg.get("webdav_url") or ""),
                username=str(cfg.get("webdav_username") or ""),
                password=str(cfg.get("webdav_password") or ""),
                remote_dir=rule_target or str(cfg.get("webdav_remote_dir") or ""),
                dry_run=False,
                explicit_files=converted_files,
                cancel_event=self._cancel_event,
            )
            if res.get("no_books"):
                raise RuntimeError("No converted books available for WebDAV sync")
            return

        if mode == "sftp":
            from core.network_delivery import sync_books_to_sftp

            try:
                sftp_port = int(cfg.get("sftp_port") or 22)
            except (TypeError, ValueError):
                sftp_port = 22
            res = sync_books_to_sftp(
                source_dir,
                str(cfg.get("sftp_host") or ""),
                port=sftp_port,
                username=str(cfg.get("sftp_username") or ""),
                key_path=str(cfg.get("sftp_key_path") or ""),
                remote_dir=rule_target or str(cfg.get("sftp_remote_dir") or ""),
                dry_run=False,
                explicit_files=converted_files,
                cancel_event=self._cancel_event,
            )
            if res.get("no_books"):
                raise RuntimeError("No converted books available for SFTP sync")
            return

        if mode == "koreader":
            from core.network_delivery import sync_books_to_koreader

            try:
                kr_port = int(cfg.get("koreader_port") or 9090)
            except (TypeError, ValueError):
                kr_port = 9090
            res = sync_books_to_koreader(
                source_dir,
                host=str(cfg.get("koreader_host") or ""),
                port=kr_port,
                password=str(cfg.get("koreader_password") or ""),
                remote_dir=rule_target or str(cfg.get("koreader_remote_dir") or ""),
                book_metadata_map=book_metadata_map,
                dry_run=False,
                explicit_files=converted_files,
                cancel_event=self._cancel_event,
            )
            if res.get("no_books"):
                raise RuntimeError("No converted books available for KOReader sync")
            return

        target_path = resolve_usb_reader_target(target_dir) if mode == "usb" else target_dir
        kobo_enabled = str(cfg.get("kobo_db_sync_enabled", "true")).strip().lower() != "false"
        kobo_shelf_mode = str(cfg.get("kobo_shelf_mode", "series") or "series").strip().lower()
        kobo_first_plug = str(cfg.get("kobo_write_series_first_plug", "true")).strip().lower() != "false"
        sync_folder_to_mounted_device(
            source_dir,
            target_path,
            dry_run=False,
            explicit_files=converted_files,
            cancel_event=self._cancel_event,
            kobo_db_enabled=kobo_enabled,
            kobo_shelf_mode=kobo_shelf_mode,
            kobo_write_series_first_plug=kobo_first_plug,
            book_metadata_map=book_metadata_map,
        )

    def _convert_watch_sources(
        self,
        summary,
        merged_settings,
        tmp_cfg,
        title_style,
        dest_dir,
        selected_format,
        compression,
        no_cover,
    ):
        claimed_outputs = set()
        source_outcomes = []
        enrich_cache = {}
        self._output_meta_map = {}

        from core.comic_converter import convert_comic_file, is_comic_convertible_format
        from core.comic_importer import inspect_comic
        from core.pdf_text_importer import is_comic_source_file

        prepare_fn = _resolve_watch_hook("prepare_watch_book_item", _default_prepare_watch_book_item)
        convert_fn = _resolve_watch_hook("convert_book_file", convert_book_file)
        comic_convert_fn = _resolve_watch_hook("convert_comic_file", convert_comic_file)
        pdf_mode = str(merged_settings.get("pdf_import_mode", "auto") or "auto")

        for src_path in self.filepaths:
            if self._cancel_event.is_set() or self.isInterruptionRequested():
                summary["cancelled"] = True
                break
            if not os.path.isfile(src_path):
                continue
            try:
                st = os.stat(src_path)
                src_size, src_mtime = st.st_size, st.st_mtime
            except OSError:
                continue

            src_created = []
            src_err = ""
            src_written_back = False
            try:
                if is_comic_source_file(src_path, pdf_mode=pdf_mode):
                    if not is_comic_convertible_format(selected_format):
                        raise RuntimeError(
                            f"Формат {selected_format} не поддерживается для конвертации комиксов CBZ/CBR/PDF."
                        )
                    info = inspect_comic(src_path)
                    meta = copy_meta_dict(info.get("meta") or {})
                    low_src = src_path.lower()
                    src_fmt = "PDF" if low_src.endswith(".pdf") else ("CBR" if low_src.endswith(".cbr") else "CBZ")
                    item_data = {
                        "path": src_path,
                        "archive_entry": None,
                        "source_key": os.path.abspath(src_path),
                        "display_name": os.path.basename(src_path),
                        "source_format": src_fmt,
                        "is_comic": True,
                        "comic_manga": str(info.get("manga") or ""),
                        "meta": meta,
                        "orig_meta": copy_meta_dict(meta),
                        "cover_bytes": info.get("cover_bytes"),
                        "cover_mime": info.get("cover_mime"),
                        "cover_modified": False,
                    }
                    try:
                        wf_jpeg_q = int(merged_settings.get("jpeg_quality_level", "95"))
                    except (TypeError, ValueError):
                        wf_jpeg_q = 95
                    created = comic_convert_fn(
                        item_data,
                        dest_dir,
                        selected_format,
                        app_settings=merged_settings,
                        cancel_event=self._cancel_event,
                        no_cover=no_cover,
                        claimed_outputs=claimed_outputs,
                        image_color_profile=merged_settings.get("image_color_profile", "none"),
                        jpeg_quality=wf_jpeg_q,
                        image_color_profile_custom=merged_settings.get("image_color_profile_custom"),
                    )
                    for out_fp in created:
                        self._output_meta_map[os.path.abspath(out_fp)] = copy_meta_dict(item_data["meta"])
                        self._output_meta_map[os.path.basename(out_fp)] = copy_meta_dict(item_data["meta"])
                        if self._on_output_path is not None:
                            self._on_output_path(self.rule["id"], out_fp)
                    src_created.extend(created)
                    source_outcomes.append((src_path, src_size, src_mtime, src_created, src_err, src_written_back))
                    continue

                if not self.fbc_cmd or not os.path.isfile(self.fbc_cmd):
                    raise RuntimeError("fb2cng binary not found")

                entries = list(iter_fb2_from_file(src_path))
                if not entries:
                    raise RuntimeError("No valid FB2 entries found")
                for source_key, archive_entry, display_name, xml_bytes in entries:
                    if self._cancel_event.is_set() or self.isInterruptionRequested():
                        raise ConversionCancelledError("Cancelled")
                    if not xml_bytes:
                        continue
                    meta = parse_metadata(xml_bytes)
                    cover_bytes, cover_mime = extract_cover_from_fb2(xml_bytes)
                    item_data = {
                        "path": src_path,
                        "archive_entry": archive_entry,
                        "source_key": source_key,
                        "display_name": display_name,
                        "meta": meta,
                        "orig_meta": copy_meta_dict(meta),
                        "cover_bytes": cover_bytes,
                        "cover_mime": cover_mime,
                        "cover_modified": False,
                    }
                    prep_stats = prepare_fn(
                        item_data,
                        xml_bytes,
                        self.rule,
                        self.base_app_settings,
                        fonts_dir=self.fonts_dir,
                        base_dir=self.base_dir,
                        enrich_cache=enrich_cache,
                        cancel_event=self._cancel_event,
                    )
                    if prep_stats.get("repaired"):
                        summary["repaired_count"] += 1
                    if prep_stats.get("cleaned"):
                        summary["cleaned_count"] += 1
                    if prep_stats.get("typography_applied"):
                        summary["typography_count"] += 1
                    if prep_stats.get("enriched"):
                        summary["enriched_count"] += 1
                    if prep_stats.get("cover_generated"):
                        summary["covers_generated_count"] += 1
                    if prep_stats.get("written_back"):
                        src_written_back = True
                    if self._on_output_path is not None and self.rule.get("delivery_mode") == "folder":
                        try:
                            predicted_name = simulate_fbc_target(
                                item_data["meta"],
                                selected_format,
                                merged_settings.get("filename_mode", "default"),
                                merged_settings.get("filename_tokens"),
                                source_name=item_data.get("display_name") or src_path,
                                archive_entry=item_data.get("archive_entry"),
                            )
                            if predicted_name:
                                self._on_output_path(self.rule["id"], os.path.join(dest_dir, predicted_name))
                        except Exception as exc:
                            logger.debug("Watch Folder predicted target name failed: %s", exc)
                    try:
                        wf_jpeg_q = int(merged_settings.get("jpeg_quality_level", "95"))
                    except (TypeError, ValueError):
                        wf_jpeg_q = 95
                    created = convert_fn(
                        self.fbc_cmd,
                        tmp_cfg,
                        self.base_dir,
                        item_data,
                        dest_dir,
                        selected_format,
                        title_style,
                        compression=compression,
                        cancel_event=self._cancel_event,
                        debug=False,
                        no_cover=no_cover,
                        claimed_outputs=claimed_outputs,
                        image_color_profile=merged_settings.get("image_color_profile", "none"),
                        jpeg_quality=wf_jpeg_q,
                        image_color_profile_custom=merged_settings.get("image_color_profile_custom"),
                    )
                    for out_fp in created:
                        self._output_meta_map[os.path.abspath(out_fp)] = copy_meta_dict(item_data["meta"])
                        self._output_meta_map[os.path.basename(out_fp)] = copy_meta_dict(item_data["meta"])
                        if self._on_output_path is not None:
                            self._on_output_path(self.rule["id"], out_fp)
                    src_created.extend(created)
            except ConversionCancelledError:
                summary["cancelled"] = True
                if src_created:
                    source_outcomes.append((src_path, src_size, src_mtime, src_created, "", src_written_back))
                break
            except Exception as e:
                src_err = str(e)
                logger.error("Watch Folder ошибка конвертации %s: %s", os.path.basename(src_path), e)

            source_outcomes.append((src_path, src_size, src_mtime, src_created, src_err, src_written_back))
        return source_outcomes

    def _deliver_watch_outputs(self, all_created, delivery_mode, dest_dir):
        if not all_created:
            return ""
        if delivery_mode == "email":
            try:
                email_settings = dict(self.base_app_settings)
                if self.rule.get("email_to"):
                    email_settings["email_to"] = self.rule["email_to"]
                send_converted_files_via_email(
                    email_settings,
                    all_created,
                    self.app_name,
                    self.app_version,
                    cancel_event=self._cancel_event,
                )
            except Exception as e:
                logger.error("Watch Folder ошибка отправки по Email: %s", e)
                return str(e)
        elif delivery_mode == "device_sync":
            try:
                self._deliver_via_device_sync(
                    all_created,
                    dest_dir,
                    book_metadata_map=getattr(self, "_output_meta_map", None),
                )
            except Exception as e:
                logger.error("Watch Folder ошибка доставки на ридер: %s", e)
                return str(e)
        return ""

    def _finalize_watch_outcomes(self, summary, source_outcomes, delivery_mode, delivery_err):
        post_action = self.rule.get("post_action", "move_processed")
        rule_write_back = bool(self.rule.get("write_back_source", False))
        for outcome in source_outcomes:
            src_path, src_size, src_mtime, src_created, src_err = outcome[:5]
            written_back = bool(outcome[5]) if len(outcome) > 5 else False
            if src_err:
                error_stage = "convert"
                final_err = src_err
            elif delivery_err and src_created:
                error_stage = "delivery"
                final_err = delivery_err
            elif not src_created:
                error_stage = "convert"
                final_err = "Conversion failed"
            else:
                error_stage = ""
                final_err = ""
            ok = (not error_stage) and bool(src_created)
            if ok:
                summary["success_count"] += len(src_created)
                summary["converted_files"].extend(src_created)
            else:
                summary["error_count"] += 1
                summary["errors"].append((os.path.basename(src_path), final_err or "Conversion failed"))

            norm_src = os.path.normcase(os.path.abspath(src_path))
            created_norm = {os.path.normcase(os.path.abspath(fp)) for fp in (src_created or [])}
            overwritten_in_place = norm_src in created_norm

            try:
                # При ошибке доставки на ридер или перезаписи выходного файла поверх исходника оставляем файл на месте
                if (error_stage == "delivery" and delivery_mode == "device_sync") or overwritten_in_place:
                    moved_to = src_path
                else:
                    moved_to = apply_post_action(
                        src_path,
                        self.rule["folder"],
                        post_action,
                        success=ok,
                    )
            except Exception as post_err:
                logger.warning("Ошибка пост-обработки %s: %s", src_path, post_err)
                moved_to = src_path

            rec_size, rec_mtime = src_size, src_mtime
            should_restat = overwritten_in_place or written_back or (post_action == "keep" and rule_write_back)
            if should_restat and os.path.isfile(src_path):
                try:
                    st_new = os.stat(src_path)
                    rec_size, rec_mtime = st_new.st_size, st_new.st_mtime
                except OSError:
                    pass

            summary["processed_sources"].append({
                "path": src_path,
                "size": rec_size,
                "mtime": rec_mtime,
                "ok": ok,
                "error": final_err,
                "error_stage": error_stage,
                "moved_to": moved_to,
            })

    def run(self):
        summary = {
            "rule_id": self.rule["id"],
            "rule_name": self.rule.get("name") or os.path.basename(self.rule["folder"]),
            "folder": self.rule["folder"],
            "delivery_mode": self.rule["delivery_mode"],
            "success_count": 0,
            "error_count": 0,
            "repaired_count": 0,
            "cleaned_count": 0,
            "typography_count": 0,
            "enriched_count": 0,
            "covers_generated_count": 0,
            "converted_files": [],
            "errors": [],
            "processed_sources": [],
            "cancelled": False,
        }

        from core.pdf_text_importer import is_comic_source_file

        pdf_mode = str(self.base_app_settings.get("pdf_import_mode", "auto") or "auto")
        has_non_comics = any(not is_comic_source_file(fp, pdf_mode=pdf_mode) for fp in self.filepaths)
        if has_non_comics and (not self.fbc_cmd or not os.path.isfile(self.fbc_cmd)):
            summary["error_count"] = len(self.filepaths)
            summary["errors"].append(("fb2cng", "fb2cng binary not found"))
            self.job_finished.emit(summary)
            return

        with tempfile.TemporaryDirectory(prefix="fbc_watch_env_") as env_dir:
            try:
                merged_settings, tmp_cfg, _tmp_css, title_style = build_isolated_conversion_env(
                    env_dir,
                    self.base_config_path,
                    self.base_css_path,
                    self.fonts_dir,
                    self.base_app_settings,
                    self.presets_dir,
                    self.rule.get("preset_name", PRESET_CURRENT_TOKEN),
                )
            except Exception as e:
                logger.exception("Ошибка подготовки окружения Watch Folder '%s': %s", summary["rule_name"], e)
                summary["error_count"] = len(self.filepaths)
                summary["errors"].append((summary["rule_name"], str(e)))
                self.job_finished.emit(summary)
                return

            selected_format = merged_settings.get("output_format", DEFAULT_OUTPUT_FORMAT)
            compression = None
            if selected_format == "azw3":
                compression = merged_settings.get("azw3_compression", "standard")
            elif selected_format in ("kfx", "azw8"):
                compression = merged_settings.get("kfx_compression", "none")
            no_cover = str(merged_settings.get("no_cover", "false")).lower() == "true"

            delivery_mode = self.rule["delivery_mode"]
            if delivery_mode == "folder":
                dest_dir = self.rule.get("output_dir") or os.path.join(self.rule["folder"], "Converted")
                os.makedirs(dest_dir, exist_ok=True)
            else:
                dest_dir = os.path.join(env_dir, "out")
                os.makedirs(dest_dir, exist_ok=True)

            source_outcomes = self._convert_watch_sources(
                summary,
                merged_settings,
                tmp_cfg,
                title_style,
                dest_dir,
                selected_format,
                compression,
                no_cover,
            )
            if summary["cancelled"]:
                seen_out = set()
                for outcome in source_outcomes:
                    for out_fp in (outcome[3] or []):
                        if not out_fp or not os.path.isfile(out_fp):
                            continue
                        norm_out = os.path.normcase(os.path.abspath(out_fp))
                        if norm_out not in seen_out:
                            seen_out.add(norm_out)
                            summary["converted_files"].append(out_fp)
                self.job_finished.emit(summary)
                return

            all_created = [fp for outcome in source_outcomes if not outcome[4] for fp in outcome[3]]
            delivery_err = self._deliver_watch_outputs(all_created, delivery_mode, dest_dir)
            self._finalize_watch_outcomes(summary, source_outcomes, delivery_mode, delivery_err)

        self.job_finished.emit(summary)


class WatchScanWorker(QThread):
    """Фоновый поток сканирования папок Watch Folder (файлы и подпапки) без блокировки GUI-потока."""

    scan_finished = pyqtSignal(list)  # list of dicts: {rule_id, folder, status, files, watch_dirs}

    def __init__(self, rules, *, collect_watch_dirs=False, parent=None):
        super().__init__(parent)
        self._rules = [copy.deepcopy(r) for r in (rules or [])]
        self._collect_watch_dirs = bool(collect_watch_dirs)

    def run(self):
        results = []
        for rule in self._rules:
            if self.isInterruptionRequested():
                break
            rid = rule["id"]
            folder = rule.get("folder", "")
            if not folder or not os.path.isdir(folder):
                results.append({"rule_id": rid, "folder": folder, "status": "missing", "files": [], "watch_dirs": []})
                continue
            try:
                files = []
                watch_dirs = [folder] if self._collect_watch_dirs else []
                if rule.get("recursive"):
                    added_subdirs = 0
                    warned_limit = False
                    for cur_dir, subdirs, fnames in os.walk(folder):
                        if self.isInterruptionRequested():
                            break
                        subdirs[:] = [
                            d for d in subdirs
                            if not d.startswith(".") and d not in WATCH_INTERNAL_SUBDIRS
                        ]
                        if self._collect_watch_dirs:
                            for sd in subdirs:
                                if added_subdirs >= MAX_WATCHED_SUBDIRS:
                                    if not warned_limit:
                                        warned_limit = True
                                        logger.warning(
                                            "Превышен лимит отслеживаемых подпапок (%d) для '%s'; остальное покроет фоновый опрос",
                                            MAX_WATCHED_SUBDIRS,
                                            folder,
                                        )
                                    break
                                watch_dirs.append(os.path.join(cur_dir, sd))
                                added_subdirs += 1
                        for fname in sorted(fnames):
                            files.append(os.path.join(cur_dir, fname))
                else:
                    for fname in sorted(os.listdir(folder)):
                        files.append(os.path.join(folder, fname))
                results.append({
                    "rule_id": rid,
                    "folder": folder,
                    "status": "ok",
                    "files": files,
                    "watch_dirs": watch_dirs,
                })
            except PermissionError:
                results.append({
                    "rule_id": rid,
                    "folder": folder,
                    "status": "permission_error",
                    "files": [],
                    "watch_dirs": [],
                })
            except OSError:
                results.append({"rule_id": rid, "folder": folder, "status": "error", "files": [], "watch_dirs": []})
        if not self.isInterruptionRequested():
            self.scan_finished.emit(results)
