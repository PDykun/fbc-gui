"""Тонкий фасад QueueController: координация операций очереди, диалогов, сервисов и раннера задач."""

from __future__ import annotations

import os

from PyQt6.QtCore import Qt, QTimer
from PyQt6.QtWidgets import QDialog, QFileDialog, QTableWidgetItem

from core.config import DEFAULT_OUTPUT_FORMAT
from core.fb2_processor import (
    DEFAULT_LIBRARY_METADATA_POLICY,
    apply_batch_spam_cleanup,  # noqa: F401 (patch-compat facade)
    copy_meta_dict,
    detect_source_format,  # noqa: F401 (patch-compat facade)
    execute_organize_fb2_plan,
    fit_image_to_cover_size,
    get_book_xml,  # noqa: F401 (patch-compat facade)
    inspect_fb2,  # noqa: F401 (patch-compat facade)
    load_cleaner_rules,  # noqa: F401 (patch-compat facade)
    merge_fb2_books_to_omnibus,
    repair_book_in_source,  # noqa: F401 (patch-compat facade)
    save_book_changes_to_source,
    scan_books_for_spam_batch,  # noqa: F401 (patch-compat facade)
    scan_fb2_for_spam,  # noqa: F401 (patch-compat facade)
    simulate_fbc_target,
)
from core.i18n import tr
from core.logger import get_logger
from core.queue_services import (
    build_autonumber_changes,
    build_batch_edit_changes,
    build_library_meta_changes,
    build_omnibus_default_path,
    build_reload_meta_changes_from_parsed,
    can_apply_library_meta,
    can_reload_meta_from_file,
    collect_common_batch_meta,
    read_missing_file_metadata_batch,
    run_inspector_clean_pipeline,  # noqa: F401 (patch-compat facade)
    split_reload_meta_targets,
)
from core.queue_store import (
    apply_bg_book_updates,
    apply_organize_relocation,
    collect_existing_source_keys,
    prepare_imported_entries,
    snapshot_book_for_bg_task,
)
from core.undo_commands import UpdateBooksCommand, snapshot_book_state
from core.web_article import (
    build_web_article_fb2,
    build_web_digest_fb2,
    ensure_web_articles_library_source,
    save_web_article_to_library,
    save_web_digest_to_library,
)
from ui.controllers.queue_ai_mixin import QueueAiControllerMixin
from ui.controllers.queue_inspector_mixin import QueueInspectorCleanerMixin
from ui.controllers.queue_table_view import QueueTableViewMixin
from ui.controllers.queue_task_runner import QueueTaskRunner
from ui.dialogs import (
    BatchCleanerDialog,  # noqa: F401 (patch-compat facade)
    BatchEditDialog,
    BookEditDialog,
    BookInspectorDialog,  # noqa: F401 (patch-compat facade)
    OrganizeBooksDialog,
    WebArticleDialog,
    show_themed_message,
)

logger = get_logger("app")


class QueueController(QueueTableViewMixin, QueueInspectorCleanerMixin, QueueAiControllerMixin):
    """Тонкий фасад очереди конвертера: связывает таблицу, сервисы, раннер задач и диалоги."""

    def _sync_lan_server_if_running(self):
        if (
            hasattr(self, "sync_lan_server_queue_snapshot")
            and hasattr(self, "is_lan_server_running")
            and self.is_lan_server_running()
        ):
            self.sync_lan_server_queue_snapshot()

    def _notify_success(self, title, text, *, kind="success", action_text=None, action_callback=None):
        if hasattr(self, "show_toast"):
            self.show_toast(text, kind=kind, action_text=action_text, action_callback=action_callback)
        else:
            show_themed_message(self, title, text, "info")

    def on_convert_button_clicked(self):
        _visible_count, selected_count = self._get_visible_and_selected_counts()
        if selected_count > 0:
            self.convert_selected()
        else:
            self.convert_all()

    def simulate_fbc_target(self, meta, data=None):
        source_name = None
        archive_entry = None
        if isinstance(data, dict):
            source_name = data.get("display_name") or data.get("path")
            archive_entry = data.get("archive_entry")
        return simulate_fbc_target(
            meta,
            self.app_settings.get("output_format", DEFAULT_OUTPUT_FORMAT),
            self.app_settings.get("filename_mode", "default"),
            self.app_settings.get("filename_tokens"),
            source_name=source_name,
            archive_entry=archive_entry,
        )

    @staticmethod
    def _snapshot_book_for_bg_task(data):
        return snapshot_book_for_bg_task(data).to_dict()

    def _apply_bg_book_updates(self, item_id, updates):
        return apply_bg_book_updates(self.files_data, item_id, updates)

    def _get_queue_task_runner(self):
        runner = getattr(self, "_queue_task_runner", None)
        if runner is None:
            runner = QueueTaskRunner(self)
            self._queue_task_runner = runner
        return runner

    def _run_queue_bg_task(self, fn, on_done):
        return self._get_queue_task_runner().run_bg(fn, on_done)

    def _run_queue_progress_task(self, fn, on_done, *, title, initial_status, icon="gear"):
        return self._get_queue_task_runner().run_progress(
            fn, on_done, title=title, initial_status=initial_status, icon=icon
        )

    def replace_selected_cover(self):
        rows = self.table.selectionModel().selectedRows()
        if not rows:
            return
        item_id = self.table.item(rows[0].row(), 0).data(Qt.ItemDataRole.UserRole)
        if item_id not in self.files_data:
            return

        img_path, _ = QFileDialog.getOpenFileName(
            self, tr("converter.dlg_select_cover"), "", tr("converter.filter_images")
        )
        if not img_path or item_id not in self.files_data:
            return

        def _done(res, err):
            if err is not None:
                show_themed_message(self, tr("common.error"), tr("converter.err_update_cover", e=err), "error")
                return
            live_data = self.files_data.get(item_id)
            if live_data is None or not res:
                return
            fitted_bytes, mime_type = res
            before = snapshot_book_state(live_data)
            after = {**before, "cover_bytes": fitted_bytes, "cover_mime": mime_type, "cover_modified": True}
            self.undo_stack.push(
                UpdateBooksCommand(self, [{"item_id": item_id, "before": before, "after": after}], tr("converter.undo_cover"))
            )

        self._run_queue_bg_task(lambda: fit_image_to_cover_size(img_path), _done)

    def reset_selected_cover(self):
        rows = self.table.selectionModel().selectedRows()
        if not rows:
            return
        item_id = self.table.item(rows[0].row(), 0).data(Qt.ItemDataRole.UserRole)
        data = self.files_data.get(item_id)
        if not data:
            return
        before = snapshot_book_state(data)
        after = {
            **before,
            "cover_bytes": data.get("orig_cover_bytes"),
            "cover_mime": data.get("orig_cover_mime"),
            "cover_modified": False,
        }
        if before != after:
            self.undo_stack.push(
                UpdateBooksCommand(self, [{"item_id": item_id, "before": before, "after": after}], tr("converter.undo_cover"))
            )

    def _rows_can_reload_meta_from_file(self, rows):
        return can_reload_meta_from_file(self.files_data, self._row_item_ids(rows, sort_rows=False, deduplicate=False))

    def _rows_can_apply_library_meta(self, rows):
        return can_apply_library_meta(self.files_data, self._row_item_ids(rows, sort_rows=False, deduplicate=False))

    def reload_metadata_from_file_rows(self, rows):
        """Восстанавливает метаданные выбранных книг из исходного файла (orig_meta / XML)."""
        if not rows or not hasattr(self, "table"):
            return
        immediate_changes, bg_targets = split_reload_meta_targets(self.files_data, self._row_item_ids(rows))
        if not bg_targets:
            if immediate_changes:
                self.undo_stack.push(
                    UpdateBooksCommand(
                        self, immediate_changes, tr("converter.undo_reload_meta_from_file", count=len(immediate_changes))
                    )
                )
            return

        def _done(parsed_pairs, err):
            if err is not None:
                logger.warning("Не удалось прочитать метаданные из файлов: %s", err)
                parsed_pairs = []
            all_changes = list(immediate_changes) + build_reload_meta_changes_from_parsed(
                self.files_data, parsed_pairs or []
            )
            if all_changes:
                self.undo_stack.push(
                    UpdateBooksCommand(
                        self, all_changes, tr("converter.undo_reload_meta_from_file", count=len(all_changes))
                    )
                )

        self._run_queue_bg_task(lambda: read_missing_file_metadata_batch(bg_targets), _done)

    def apply_library_metadata_rows(self, rows):
        """Применяет метаданные из каталога библиотеки (library_priority) к выбранным книгам."""
        if not rows or not hasattr(self, "table"):
            return
        changes = build_library_meta_changes(self.files_data, self._row_item_ids(rows))
        if changes:
            self.undo_stack.push(
                UpdateBooksCommand(self, changes, tr("converter.undo_apply_library_meta", count=len(changes)))
            )

    def merge_omnibus_rows(self, rows):
        """Объединяет выбранные книги (FB2) или комиксы (CBZ/CBR) в один том (Омнибус)."""
        if not rows or len(rows) < 2:
            return
        items = [
            self._snapshot_book_for_bg_task(self.files_data[iid])
            for iid in self._row_item_ids(rows, sort_rows=True, deduplicate=False)
            if iid in self.files_data
        ]
        if len(items) < 2:
            return

        from core.comic_importer import is_comic_book_data

        all_comics = all(is_comic_book_data(it) for it in items)
        omnibus_suffix = tr("converter.omnibus_suffix")

        if all_comics:
            default_path = build_omnibus_default_path(items, omnibus_suffix, ext=".cbz")
            out_path, selected_filter = QFileDialog.getSaveFileName(
                self,
                tr("converter.dlg_merge_comic_omnibus"),
                default_path,
                "Comic Book ZIP (*.cbz);;EPUB 3 (*.epub);;KEPUB 3 (*.kepub.epub);;PDF (*.pdf)",
            )
            if not out_path:
                return
            low = out_path.lower()
            if not low.endswith((".cbz", ".epub", ".pdf")):
                if "kepub" in (selected_filter or "").lower():
                    out_path += ".kepub.epub"
                elif "epub" in (selected_filter or "").lower():
                    out_path += ".epub"
                elif "pdf" in (selected_filter or "").lower():
                    out_path += ".pdf"
                else:
                    out_path += ".cbz"

            settings_snap = dict(getattr(self, "app_settings", None) or {})
            try:
                jpeg_q = int(settings_snap.get("jpeg_quality_level", "95") or 95)
            except (TypeError, ValueError):
                jpeg_q = 95

            def _comic_work():
                from core.comic_omnibus import merge_comics_to_omnibus

                return merge_comics_to_omnibus(
                    items,
                    out_path,
                    app_settings=settings_snap,
                    default_omnibus_suffix=omnibus_suffix,
                    default_collection_title=tr("converter.omnibus_default_title"),
                    default_book_prefix=tr("converter.omnibus_issue_prefix"),
                    image_color_profile=settings_snap.get("image_color_profile", "none"),
                    jpeg_quality=jpeg_q,
                    image_color_profile_custom=settings_snap.get("image_color_profile_custom"),
                )

            def _comic_done(res, err):
                if err is not None:
                    logger.error("Ошибка объединения комиксов в омнибус: %s", err)
                    show_themed_message(self, tr("common.error"), tr("converter.err_merge_omnibus", e=err), "error")
                    return
                if res.get("format") == "cbz":
                    self.process_files([res["path"]])
                self._notify_success(
                    tr("common.success"),
                    tr("converter.msg_merge_omnibus_ok", count=res["books_count"], path=os.path.basename(res["path"])),
                )

            self._run_queue_bg_task(_comic_work, _comic_done)
            return

        default_path = build_omnibus_default_path(items, omnibus_suffix)
        out_path, _ = QFileDialog.getSaveFileName(
            self, tr("converter.dlg_merge_omnibus"), default_path, "FictionBook 2 (*.fb2)"
        )
        if not out_path:
            return
        if not out_path.lower().endswith(".fb2"):
            out_path += ".fb2"

        work_kwargs = {
            "default_omnibus_suffix": omnibus_suffix,
            "default_collection_title": tr("converter.omnibus_default_title"),
            "default_unknown_author": tr("converter.omnibus_unknown_author"),
            "default_book_prefix": tr("converter.omnibus_book_prefix"),
        }

        def _done(res, err):
            if err is not None:
                logger.error("Ошибка объединения книг в омнибус: %s", err)
                show_themed_message(self, tr("common.error"), tr("converter.err_merge_omnibus", e=err), "error")
                return
            self.process_files([res["path"]])
            self._notify_success(
                tr("common.success"),
                tr("converter.msg_merge_omnibus_ok", count=res["books_count"], path=os.path.basename(res["path"])),
            )

        self._run_queue_bg_task(lambda: merge_fb2_books_to_omnibus(items, out_path, **work_kwargs), _done)

    def organize_fb2_rows(self, rows):
        """Копирует или перемещает исходные .fb2/.zip выбранных строк по папкам Автор/Серия в фоновом потоке."""
        if not rows:
            return
        items = [
            {**self._snapshot_book_for_bg_task(self.files_data[iid]), "item_id": iid}
            for iid in self._row_item_ids(rows, sort_rows=True, deduplicate=False)
            if iid in self.files_data
        ]
        if not items:
            return
        default_dest = self.app_settings.get("custom_output_dir") or os.path.dirname(os.path.abspath(items[0]["path"]))
        dlg = OrganizeBooksDialog(
            self,
            items,
            default_dest_dir=default_dest,
            filename_mode=self.app_settings.get("filename_mode", "default"),
            filename_tokens=self.app_settings.get("filename_tokens"),
        )
        try:
            if dlg.exec() != QDialog.DialogCode.Accepted:
                return
            plan = dlg.get_plan()
            copy_mode = dlg.is_copy_mode()
        finally:
            dlg.deleteLater()
        if not plan:
            return

        def _done(res, cancelled, err):
            if err is not None:
                logger.error("Ошибка организации FB2: %s", err)
                show_themed_message(self, tr("common.error"), tr("converter.organize_err", e=err), "error")
                return
            count, errors, path_map = res or (0, [], {})
            if not copy_mode and path_map:
                self._updating_table_items = True
                try:
                    apply_organize_relocation(self.files_data, path_map)
                    for r in range(self.table.rowCount()):
                        it0 = self.table.item(r, 0)
                        if it0 and (d := self.files_data.get(it0.data(Qt.ItemDataRole.UserRole))):
                            it0.setText(d.get("display_name") or os.path.basename(d["path"]))
                finally:
                    self._updating_table_items = False
            if errors:
                err_txt = "\n".join(f"{name}: {msg}" for name, msg in errors)
                show_themed_message(self, tr("common.error"), tr("converter.organize_err", e=err_txt), "error")
            elif not cancelled and count > 0:
                self._notify_success(tr("common.success"), tr("converter.organize_msg_ok", count=count))

        self._run_queue_progress_task(
            lambda prog, cancel: execute_organize_fb2_plan(plan, copy_mode=copy_mode, progress_callback=prog, cancel_event=cancel),
            _done,
            title=tr("converter.organize_title"),
            initial_status=tr("converter.organize_progress_running"),
            icon="folder",
        )

    def save_rows_to_source(self, rows):
        """Сохраняет текущие метаданные и обложки выбранных строк обратно в исходные .fb2/.zip файлы."""
        if not rows:
            return
        targets = [
            (iid, self._snapshot_book_for_bg_task(self.files_data[iid]))
            for iid in self._row_item_ids(rows, sort_rows=True, deduplicate=False)
            if iid in self.files_data
        ]
        if not targets:
            return

        def _work():
            saved_updates, errors = [], []
            for item_id, snap in targets:
                try:
                    _path, updates = save_book_changes_to_source(snap, mutate=False, return_updates=True)
                    saved_updates.append((item_id, updates))
                except Exception as e:
                    logger.error("Ошибка сохранения в исходный FB2 (%s): %s", snap.get("display_name") or snap.get("path"), e)
                    errors.append(f"{snap.get('display_name') or os.path.basename(snap['path'])}: {e}")
            return saved_updates, errors

        def _done(res, err):
            if err is not None:
                show_themed_message(self, tr("common.error"), tr("converter.err_save_source", e=err), "error")
                return
            saved_updates, errors = res
            updated_ids = [iid for iid, updates in saved_updates if self._apply_bg_book_updates(iid, updates) is not None]
            self._refresh_row_status_cells(updated_ids)
            self.apply_table_filter()
            self.on_table_selection_changed()
            if errors:
                show_themed_message(self, tr("common.error"), tr("converter.err_save_source", e="\n".join(errors)), "error")
            elif saved_updates:
                self._notify_success(tr("common.success"), tr("converter.msg_save_source_ok", count=len(saved_updates)))

        self._run_queue_bg_task(_work, _done)

    def convert_cbr_rows_to_cbz(self, rows):
        """Конвертирует выбранные .cbr (RAR) файлы в .cbz рядом с исходником и обновляет записи в очереди."""
        if not rows or not hasattr(self, "table"):
            return
        targets = []
        for iid in self._row_item_ids(rows, sort_rows=True, deduplicate=False):
            data = self.files_data.get(iid)
            if not data:
                continue
            path = str(data.get("path") or "")
            if path.lower().endswith(".cbr"):
                targets.append((iid, path))
        if not targets:
            return

        def _work():
            from core.comic_importer import inspect_cbz
            from core.comic_rar import convert_cbr_to_cbz

            converted, errors = [], []
            for item_id, cbr_path in targets:
                try:
                    cbz_path = convert_cbr_to_cbz(cbr_path, overwrite=False)
                    info = inspect_cbz(cbz_path)
                    converted.append((item_id, cbz_path, info))
                except Exception as e:
                    logger.error("Ошибка конвертации CBR -> CBZ (%s): %s", cbr_path, e)
                    errors.append(f"{os.path.basename(cbr_path)}: {e}")
            return converted, errors

        def _done(res, err):
            if err is not None:
                show_themed_message(self, tr("common.error"), tr("converter.err_cbr_to_cbz", e=err), "error")
                return
            converted, errors = res or ([], [])
            updated_ids = []
            if converted:
                self._updating_table_items = True
                try:
                    for item_id, cbz_path, info in converted:
                        live = self.files_data.get(item_id)
                        if live is None:
                            continue
                        new_name = os.path.basename(cbz_path)
                        live["path"] = cbz_path
                        live["source_key"] = os.path.abspath(cbz_path)
                        live["display_name"] = new_name
                        live["source_format"] = "CBZ"
                        live["page_count"] = int(info.get("page_count") or live.get("page_count") or 0)
                        live["warnings"] = list(info.get("warnings") or ())
                        updated_ids.append(item_id)
                    for r in range(self.table.rowCount()):
                        it0 = self.table.item(r, 0)
                        if it0 and (iid := it0.data(Qt.ItemDataRole.UserRole)) in updated_ids:
                            d = self.files_data[iid]
                            it0.setText(d.get("display_name") or os.path.basename(d["path"]))
                finally:
                    self._updating_table_items = False
                self._refresh_row_status_cells(updated_ids)
                self._refresh_duplicates_state()
                self.apply_table_filter()
                self.on_table_selection_changed()
                self._sync_lan_server_if_running()
            if errors:
                show_themed_message(
                    self, tr("common.error"), tr("converter.err_cbr_to_cbz", e="\n".join(errors)), "error"
                )
            elif updated_ids:
                self._notify_success(
                    tr("common.success"), tr("converter.msg_cbr_to_cbz_ok", count=len(updated_ids))
                )

        self._run_queue_bg_task(_work, _done)

    def reimport_pdf_rows_as_mode(self, rows, target_mode: str):
        """Переоткрывает выбранные .pdf строки в очереди как текстовую книгу (text) или комикс/скан (comic)."""
        if not rows or not hasattr(self, "table"):
            return
        mode = "text" if str(target_mode or "").strip().lower() == "text" else "comic"
        targets = []
        for iid in self._row_item_ids(rows, sort_rows=True, deduplicate=False):
            data = self.files_data.get(iid)
            if not data:
                continue
            path = str(data.get("path") or "")
            if path.lower().endswith(".pdf"):
                targets.append((iid, path))
        if not targets:
            return

        def _work():
            from core.comic_importer import inspect_comic
            from core.fb2.diagnostics import quick_check_fb2
            from core.fb2.metadata import parse_metadata
            from core.fb2.xml_io import _parse_fb2_root_with_validity, extract_cover_from_fb2
            from core.pdf_text_importer import pdf_to_fb2_bytes

            reimported, errors = [], []
            for item_id, pdf_path in targets:
                try:
                    if mode == "comic":
                        info = inspect_comic(pdf_path)
                        meta = copy_meta_dict(info["meta"])
                        reimported.append(
                            (
                                item_id,
                                {
                                    "is_comic": True,
                                    "comic_manga": str(info.get("manga") or ""),
                                    "page_count": int(info.get("page_count", 0) or 0),
                                    "meta": meta,
                                    "orig_meta": copy_meta_dict(meta),
                                    "baseline_meta": copy_meta_dict(meta),
                                    "cover_bytes": info.get("cover_bytes"),
                                    "cover_mime": info.get("cover_mime"),
                                    "orig_cover_bytes": info.get("cover_bytes"),
                                    "orig_cover_mime": info.get("cover_mime"),
                                    "cover_modified": False,
                                    "warnings": list(info.get("warnings") or ()),
                                },
                            )
                        )
                    else:
                        xml_bytes = pdf_to_fb2_bytes(pdf_path)
                        root, xml_valid_strict = _parse_fb2_root_with_validity(xml_bytes)
                        meta = parse_metadata(xml_bytes, root=root)
                        cover_bytes, cover_mime = extract_cover_from_fb2(xml_bytes, root=root)
                        warnings = quick_check_fb2(
                            xml_bytes,
                            meta=meta,
                            cover_bytes=cover_bytes,
                            xml_valid_strict=xml_valid_strict,
                        )
                        meta_copy = copy_meta_dict(meta)
                        reimported.append(
                            (
                                item_id,
                                {
                                    "is_comic": False,
                                    "comic_manga": "",
                                    "page_count": 0,
                                    "meta": meta_copy,
                                    "orig_meta": copy_meta_dict(meta_copy),
                                    "baseline_meta": copy_meta_dict(meta_copy),
                                    "cover_bytes": cover_bytes,
                                    "cover_mime": cover_mime,
                                    "orig_cover_bytes": cover_bytes,
                                    "orig_cover_mime": cover_mime,
                                    "cover_modified": False,
                                    "warnings": list(warnings or ()),
                                },
                            )
                        )
                except Exception as e:
                    logger.error("Ошибка переоткрытия PDF (%s -> %s): %s", pdf_path, mode, e)
                    errors.append(f"{os.path.basename(pdf_path)}: {e}")
            return reimported, errors

        def _done(res, err):
            if err is not None:
                show_themed_message(self, tr("common.error"), tr("converter.err_pdf_reimport", e=err), "error")
                return
            reimported, errors = res or ([], [])
            updated_ids = []
            if reimported:
                from ui.controllers.queue_table_view import _META_COLUMN_KEYS

                self._updating_table_items = True
                try:
                    for item_id, updates in reimported:
                        live = self.files_data.get(item_id)
                        if live is None:
                            continue
                        live.update(updates)
                        live["converted_outputs"] = []
                        live["cleaned_xml_path"] = ""
                        live["content_modified"] = False
                        live["clean_summary"] = None
                        live["status"] = ""
                        live["status_error"] = ""
                        updated_ids.append(item_id)
                    updated_set = set(updated_ids)
                    for r in range(self.table.rowCount()):
                        it0 = self.table.item(r, 0)
                        if it0 and (iid := it0.data(Qt.ItemDataRole.UserRole)) in updated_set:
                            live = self.files_data[iid]
                            meta = live["meta"]
                            for col_idx, key in enumerate(_META_COLUMN_KEYS, start=1):
                                cell = self.table.item(r, col_idx)
                                if cell is not None:
                                    cell.setText(meta.get(key, ""))
                                else:
                                    self.table.setItem(r, col_idx, QTableWidgetItem(meta.get(key, "")))
                            it_target = QTableWidgetItem(self._format_target_cell_text(live))
                            it_target.setFlags(it_target.flags() & ~Qt.ItemFlag.ItemIsEditable)
                            self.table.setItem(r, 7, it_target)
                            self.table.setItem(r, 8, self._make_status_item("", "", live.get("warnings")))
                finally:
                    self._updating_table_items = False
                self._refresh_duplicates_state()
                self.apply_table_filter()
                self.on_table_selection_changed()
                self._refresh_filename_builder_preview()
                self._sync_lan_server_if_running()
            if errors:
                show_themed_message(
                    self, tr("common.error"), tr("converter.err_pdf_reimport", e="\n".join(errors)), "error"
                )
            elif updated_ids:
                msg_key = "converter.msg_pdf_reimport_text_ok" if mode == "text" else "converter.msg_pdf_reimport_comic_ok"
                self._notify_success(tr("common.success"), tr(msg_key, count=len(updated_ids)))

        self._run_queue_bg_task(_work, _done)

    def edit_book_row(self, row, item_id):
        data = self.files_data.get(item_id)
        if not data:
            return
        dlg = BookEditDialog(
            self,
            data,
            self.app_settings.get("output_format", DEFAULT_OUTPUT_FORMAT),
            filename_mode=self.app_settings.get("filename_mode", "default"),
            filename_tokens=self.app_settings.get("filename_tokens"),
            app_settings=self.app_settings,
        )
        try:
            if dlg.exec() != QDialog.DialogCode.Accepted:
                return
            new_meta = dlg.get_meta()
            cover_bytes, cover_mime, cover_modified = dlg.get_cover_state()
            updated_cs_spec = dlg.get_cover_studio_spec()
            save_to_source = dlg.should_save_to_source()
        finally:
            dlg.deleteLater()

        before = snapshot_book_state(data)
        after = {
            "meta": copy_meta_dict(new_meta),
            "cover_bytes": cover_bytes,
            "cover_mime": cover_mime,
            "cover_modified": bool(cover_modified),
        }
        if before != after:
            self.undo_stack.push(
                UpdateBooksCommand(self, [{"item_id": item_id, "before": before, "after": after}], tr("converter.undo_edit_book"))
            )
        if isinstance(updated_cs_spec, dict) and updated_cs_spec != self.app_settings.get("cover_studio_spec"):
            self.app_settings["cover_studio_spec"] = updated_cs_spec
            if hasattr(self, "save_app_settings"):
                self.save_app_settings()
        if save_to_source:
            save_snap = self._snapshot_book_for_bg_task(data)

            def _save_done(updates, err):
                if err is not None:
                    show_themed_message(self, tr("common.error"), tr("converter.err_save_source", e=err), "error")
                else:
                    self._apply_bg_book_updates(item_id, updates)
                    self._refresh_row_status_cells([item_id])
                self.on_table_selection_changed()

            self._run_queue_bg_task(
                lambda: save_book_changes_to_source(save_snap, mutate=False, return_updates=True)[1], _save_done
            )
        self.on_table_selection_changed()

    def batch_edit_rows(self, rows):
        if not rows:
            return
        item_ids = self._row_item_ids(rows, sort_rows=False, deduplicate=False)
        if not item_ids:
            return
        dlg = BatchEditDialog(self, len(rows), collect_common_batch_meta(self.files_data, item_ids))
        try:
            if dlg.exec() != QDialog.DialogCode.Accepted:
                return
            updates, genre_op = dlg.get_updates(), dlg.get_genre_operation()
        finally:
            dlg.deleteLater()

        changes = build_batch_edit_changes(self.files_data, item_ids, updates, genre_op=genre_op)
        if changes:
            self.undo_stack.push(
                UpdateBooksCommand(self, changes, tr("converter.undo_batch_edit", count=len(changes)))
            )

    def autonumber_series_rows(self, rows):
        if not rows:
            return
        changes = build_autonumber_changes(self.files_data, self._row_item_ids(rows, sort_rows=True, deduplicate=False))
        if changes:
            self.undo_stack.push(
                UpdateBooksCommand(self, changes, tr("converter.undo_autonumber", count=len(changes)))
            )

    def activate_and_import(self, filepaths):
        """Поднимает окно на передний план (в т.ч. из трея / Dock) и загружает переданные файлы."""
        if hasattr(self, "restore_from_tray"):
            self.restore_from_tray()
        else:
            if self.isMinimized():
                self.showNormal()
            self.raise_()
            self.activateWindow()
        if filepaths:
            self.enqueue_import_paths(filepaths)

    def enqueue_import_paths(self, filepaths):
        """Принимает файлы из ОС (QFileOpenEvent / sys.argv) и ставит их в очередь, если импорт уже идёт."""
        paths = [p for p in (filepaths or []) if p]
        if not paths:
            return
        if self._get_queue_task_runner().is_import_running():
            queue = getattr(self, "_queued_import_paths", None)
            if queue is None:
                queue = []
                self._queued_import_paths = queue
            queue.extend(paths)
            return
        self.process_files(paths)

    def enqueue_library_entries(self, entries):
        """Импортирует выбранные книги (zip_path + archive_entry) из локальной библиотеки INPX в очередь конвертера."""
        items = [e for e in (entries or []) if isinstance(e, dict) and e.get("path")]
        if not items:
            return
        runner = self._get_queue_task_runner()
        if runner.is_import_running():
            show_themed_message(self, tr("common.warning"), tr("common.busy_workers_warning"), "warning")
            return
        self._import_had_rows = self.table.rowCount() > 0
        runner.run_import(
            [],
            collect_existing_source_keys(self.files_data),
            self._on_import_finished,
            explicit_entries=items,
            library_metadata_policy=self.app_settings.get("library_metadata_policy", DEFAULT_LIBRARY_METADATA_POLICY),
        )

    def process_files(self, filepaths):
        if not filepaths:
            return
        runner = self._get_queue_task_runner()
        if runner.is_import_running():
            self.enqueue_import_paths(filepaths)
            return
        self._import_had_rows = self.table.rowCount() > 0
        runner.run_import(list(filepaths), collect_existing_source_keys(self.files_data), self._on_import_finished)

    def _cancel_import_worker(self):
        self._get_queue_task_runner().cancel_import()

    def _show_import_progress_dialog(self):
        self._get_queue_task_runner().show_import_progress_dialog()

    def _on_import_finished(self, imported_items, cancelled, skipped_items=None):
        self._import_worker = None
        if getattr(self, "_closing", False):
            return
        timer = getattr(self, "_import_dlg_timer", None)
        if timer is not None and timer.isActive():
            timer.stop()
        dlg = getattr(self, "_import_progress_dlg", None)
        if dlg is not None:
            self._import_progress_dlg = None
            try:
                dlg.finish_and_close()
                dlg.deleteLater()
            except RuntimeError:
                pass

        first_new_row = None
        if imported_items:
            prepared, self._next_item_id = prepare_imported_entries(imported_items, self.files_data, self._next_item_id)
            first_new_row = self._append_imported_entries_to_table(prepared)
        if first_new_row is not None and not getattr(self, "_import_had_rows", False) and self.table.rowCount() > 0:
            self.table.selectRow(0)
        self._refresh_duplicates_state()
        self.apply_table_filter()
        self.update_header_status()
        self._refresh_filename_builder_preview()
        self._sync_lan_server_if_running()

        pending_send = getattr(self, "_pending_web_article_send_paths", None)
        if pending_send and imported_items and not cancelled:
            matched_items = []
            for data in self.files_data.values():
                p = os.path.abspath(str(data.get("path") or ""))
                if p in pending_send:
                    matched_items.append(data)
                    pending_send.discard(p)
            if matched_items and hasattr(self, "send_to_reader_clicked"):
                QTimer.singleShot(0, lambda items=matched_items: self.send_to_reader_clicked(target_items=items))

        skipped = list(skipped_items or [])
        logger.info("Импорт книг завершён: добавлено=%d, пропущено=%d, отменено=%s", len(imported_items), len(skipped), cancelled)

        if skipped and not cancelled:
            max_shown = 10
            lines = [tr("converter.msg_import_skipped_header", count=len(skipped)), ""]
            for item in skipped[:max_shown]:
                name = (item.get("name") if isinstance(item, dict) else str(item)) or "?"
                reason_code = item.get("reason") if isinstance(item, dict) else "parse_error"
                reason_label = tr("converter.import_reason_drm") if reason_code == "drm" else tr("converter.import_reason_error")
                lines.append(f"• {name} — {reason_label}")
            if len(skipped) > max_shown:
                lines.append(tr("converter.msg_import_skipped_more", count=len(skipped) - max_shown))
            show_themed_message(self, tr("common.warning"), "\n".join(lines), "warning")

        queued = getattr(self, "_queued_import_paths", None)
        if queued:
            next_batch = list(queued)
            queued.clear()
            QTimer.singleShot(0, lambda b=next_batch: self.process_files(b))

    def open_web_article_dialog(self, initial_url: str = "", initial_urls: list[str] | None = None):
        """Открывает диалог импорта веб-статьи или дайджеста по URL, сохраняет FB2 в Библиотеку URL и добавляет в очередь."""
        dlg = WebArticleDialog(
            self,
            initial_url=initial_url,
            initial_urls=initial_urls,
            fonts_dir=getattr(self, "fonts_dir", None),
        )
        try:
            if dlg.exec() != QDialog.DialogCode.Accepted:
                return
            res = dlg.get_result()
        finally:
            dlg.deleteLater()

        if not isinstance(res, dict):
            return

        is_digest = res.get("mode") == "digest"
        digest = res.get("digest") if is_digest else None
        article = res.get("article") if not is_digest else None
        if is_digest and digest is None:
            return
        if not is_digest and article is None:
            return

        library_name = tr("web_article.library_name")
        try:
            library_dir, created = ensure_web_articles_library_source(
                self.app_settings,
                self.base_dir,
                library_name=library_name,
            )
            if is_digest:
                fb2_bytes = build_web_digest_fb2(
                    digest,
                    include_images=bool(res.get("include_images", True)),
                    footnotes_for_links=bool(res.get("footnotes_for_links", False)),
                    cover_bytes=res.get("cover_bytes") or b"",
                    cover_mime=res.get("cover_mime") or "image/jpeg",
                )
                fb2_path = save_web_digest_to_library(digest, fb2_bytes, library_dir)
            else:
                fb2_bytes = build_web_article_fb2(
                    article,
                    include_images=bool(res.get("include_images", True)),
                    footnotes_for_links=bool(res.get("footnotes_for_links", False)),
                    cover_bytes=res.get("cover_bytes") or b"",
                    cover_mime=res.get("cover_mime") or "image/jpeg",
                )
                fb2_path = save_web_article_to_library(article, fb2_bytes, library_dir)
        except Exception as e:
            logger.error("Ошибка сохранения веб-статьи / дайджеста: %s", e)
            show_themed_message(self, tr("common.error"), tr("web_article.err_save", e=e), "error")
            return

        if created:
            self.app_settings["library_enabled"] = "true"
            if hasattr(self, "save_app_settings"):
                self.save_app_settings()
            if hasattr(self, "_update_library_nav_visibility"):
                self._update_library_nav_visibility()
            if hasattr(self, "_rebuild_library_source_rail"):
                self._rebuild_library_source_rail()
            if hasattr(self, "_refresh_online_library_view_on_show"):
                self._refresh_online_library_view_on_show(preserve_checks=True)
            self._notify_success(
                tr("common.success"),
                tr("web_article.toast_added_library", name=library_name),
            )
        elif is_digest:
            self._notify_success(
                tr("common.success"),
                tr("web_article.toast_digest_saved", title=digest.title, count=len(digest.articles)),
            )
        else:
            self._notify_success(
                tr("common.success"),
                tr("web_article.toast_saved", title=article.title),
            )

        if res.get("action") == "send_reader":
            pending = getattr(self, "_pending_web_article_send_paths", None)
            if pending is None:
                pending = set()
                self._pending_web_article_send_paths = pending
            pending.add(os.path.abspath(fb2_path))

        self.process_files([fb2_path])

    def load_files(self):
        files, _ = QFileDialog.getOpenFileNames(self, tr("converter.dlg_select_books"), "", tr("converter.filter_books"))
        if files:
            self.process_files(files)
