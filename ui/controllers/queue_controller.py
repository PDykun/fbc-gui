"""Тонкий фасад QueueController: координация операций очереди, диалогов, сервисов и раннера задач."""

from __future__ import annotations

import os

from PyQt6.QtCore import Qt, QTimer
from PyQt6.QtWidgets import QDialog, QFileDialog

from core.config import DEFAULT_OUTPUT_FORMAT
from core.fb2_processor import (
    DEFAULT_LIBRARY_METADATA_POLICY,
    apply_batch_spam_cleanup,
    copy_meta_dict,
    detect_source_format,
    execute_organize_fb2_plan,
    fit_image_to_cover_size,
    get_book_xml,
    inspect_fb2,
    load_cleaner_rules,
    merge_fb2_books_to_omnibus,
    repair_book_in_source,
    save_book_changes_to_source,
    scan_books_for_spam_batch,
    scan_fb2_for_spam,
    simulate_fbc_target,
)
from core.fs_utils import split_ebook_ext
from core.i18n import LOCALE, tr
from core.logger import get_logger
from core.queue_models import CleanerRulesPaths, CleanTargetAction, InspectorCleanRequest
from core.queue_services import (
    apply_batch_clean_payload,
    build_autonumber_changes,
    build_batch_edit_changes,
    build_inspector_queue_clean_change,
    build_library_meta_changes,
    build_omnibus_default_path,
    build_reload_meta_changes_from_parsed,
    build_reset_clean_change,
    can_apply_library_meta,
    can_reload_meta_from_file,
    collect_common_batch_meta,
    read_missing_file_metadata_batch,
    run_inspector_clean_pipeline,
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
from ui.controllers.queue_ai_mixin import QueueAiControllerMixin
from ui.controllers.queue_table_view import QueueTableViewMixin
from ui.controllers.queue_task_runner import QueueTaskRunner
from ui.dialogs import (
    BatchCleanerDialog,
    BatchEditDialog,
    BookEditDialog,
    BookInspectorDialog,
    OrganizeBooksDialog,
    show_themed_message,
)

logger = get_logger("app")


class QueueController(QueueTableViewMixin, QueueAiControllerMixin):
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

    def simulate_fbc_target(self, meta):
        return simulate_fbc_target(
            meta,
            self.app_settings.get("output_format", DEFAULT_OUTPUT_FORMAT),
            self.app_settings.get("filename_mode", "default"),
            self.app_settings.get("filename_tokens"),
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

    def _get_cleaner_rules_paths(self):
        base_dir = getattr(self, "base_dir", "") or ""
        if not base_dir:
            return None, None
        rules_dir = os.path.join(base_dir, "cleaner_rules")
        bundled_fp = os.path.join(rules_dir, "builtin_rules.json")
        user_fp = os.path.join(rules_dir, "user_rules.json")
        return (bundled_fp if os.path.isfile(bundled_fp) else None), user_fp

    def inspect_book_row(self, row, item_id):
        data = self.files_data.get(item_id)
        if not data:
            return None
        snap = self._snapshot_book_for_bg_task(data)
        bundled_rules_fp, user_rules_fp = self._get_cleaner_rules_paths()
        ui_lang = getattr(LOCALE, "lang_code", "ru") or "ru"

        def _load_report():
            xml_bytes = get_book_xml(snap)
            report = inspect_fb2(xml_bytes, meta=snap.get("meta"), cover_bytes=snap.get("cover_bytes"))
            src_fmt = snap.get("source_format") or detect_source_format(snap.get("path", ""), snap.get("archive_entry"))
            rules = load_cleaner_rules(bundled_path=bundled_rules_fp, user_rules_path=user_rules_fp)
            spam_matches = scan_fb2_for_spam(xml_bytes, rules=rules, lang=ui_lang)
            return report, src_fmt, spam_matches, xml_bytes, rules

        def _on_report_ready(res, err, iid=item_id):
            live_data = self.files_data.get(iid)
            if live_data is None:
                return
            if err is not None:
                logger.error("Ошибка инспектора книги (%s): %s", snap.get("display_name") or snap.get("path"), err)
                show_themed_message(self, tr("common.error"), str(err), "error")
                return
            report, src_fmt, spam_matches, xml_bytes, rules = res
            if isinstance(report, dict):
                report = {**report, "spam_matches": spam_matches}
            self._open_book_inspector_dialog(iid, live_data, report, src_fmt, xml_bytes=xml_bytes, cleaner_rules=rules)

        runner = self._get_queue_task_runner()
        if hasattr(runner, "run_latest_bg"):
            return runner.run_latest_bg("inspect", _load_report, _on_report_ready)
        return self._run_queue_bg_task(_load_report, _on_report_ready)

    def _open_book_inspector_dialog(
        self, item_id, data, report, src_fmt, *, spam_matches=None, xml_bytes=None, cleaner_rules=None
    ):
        if spam_matches is None and isinstance(report, dict):
            spam_matches = report.get("spam_matches")
        bundled_rules_fp, user_rules_fp = self._get_cleaner_rules_paths()
        dlg = BookInspectorDialog(
            self,
            data.get("display_name") or os.path.basename(data.get("path", "")),
            report,
            source_format=src_fmt,
            spam_matches=spam_matches,
            content_modified=bool(data.get("content_modified", False)),
            xml_bytes=xml_bytes,
            cleaner_rules=cleaner_rules,
            bundled_rules_path=bundled_rules_fp,
            user_rules_path=user_rules_fp,
        )
        try:
            dlg.exec()
            debug_req, repair_req = bool(dlg.debug_requested), bool(dlg.repair_requested)
            clean_action = str(dlg.clean_action or "")
            selected_match_ids = list(dlg.selected_match_ids or [])
            remove_orphans = bool(dlg.remove_orphan_binaries)
            toc_modified = bool(dlg.toc_modified)
            edited_xml_bytes = dlg.edited_xml_bytes
            typography_options = dlg.typography_options
            final_spam_matches = (
                list(dlg._spam_matches) if (toc_modified or getattr(dlg, "rules_updated", False)) else spam_matches
            )
        finally:
            dlg.deleteLater()
        if debug_req:
            self.convert_selected(debug=True)
        elif repair_req:
            self._run_inspector_repair(item_id)
        elif clean_action:
            self._execute_inspector_clean_action(
                item_id,
                clean_action,
                selected_match_ids,
                spam_matches=final_spam_matches,
                remove_orphan_binaries=remove_orphans,
                edited_xml_bytes=edited_xml_bytes,
                toc_modified=toc_modified,
                typography_options=typography_options,
            )

    def _run_inspector_repair(self, item_id):
        live = self.files_data.get(item_id)
        if not live:
            return
        repair_snap = self._snapshot_book_for_bg_task(live)

        def _done(stats, err):
            if err is not None:
                logger.error("Ошибка исправления FB2 (%s): %s", repair_snap.get("display_name") or repair_snap.get("path"), err)
                show_themed_message(self, tr("common.error"), tr("inspector.err_repair", e=err), "error")
                return
            self._apply_bg_book_updates(item_id, stats.get("updates") if isinstance(stats, dict) else None)
            self._refresh_row_status_cells([item_id])
            self.apply_table_filter()
            self.on_table_selection_changed()
            self._notify_success(
                tr("common.success"),
                tr(
                    "inspector.msg_repair_ok",
                    xml_fixed=tr("settings.opt_on") if stats["xml_fixed"] else tr("settings.opt_off"),
                    removed=stats["removed_binaries"],
                    optimized=stats["optimized_images"],
                    old_size=f"{stats['old_size'] / 1024:.1f} KB",
                    new_size=f"{stats['new_size'] / 1024:.1f} KB",
                ),
            )

        self._run_queue_bg_task(lambda: repair_book_in_source(repair_snap, mutate=False), _done)

    def _execute_inspector_clean_action(
        self,
        item_id,
        clean_action,
        selected_match_ids,
        *,
        spam_matches=None,
        remove_orphan_binaries=True,
        edited_xml_bytes=None,
        toc_modified=False,
        typography_options=None,
    ):
        live = self.files_data.get(item_id)
        if not live:
            return
        if clean_action == "reset_clean":
            change = build_reset_clean_change(item_id, live)
            if change is not None:
                self.undo_stack.push(UpdateBooksCommand(self, [change], tr("converter.undo_reset_clean")))
            return

        export_dest = ""
        if clean_action == "export_fb2":
            src_path = live.get("path") or ""
            base_dir = os.path.dirname(os.path.abspath(src_path)) if src_path else os.path.expanduser("~")
            raw_stem = split_ebook_ext(os.path.basename(src_path or "book"))[0] or "book"
            export_dest, _ = QFileDialog.getSaveFileName(
                self, tr("inspector.dlg_export_clean_fb2"), os.path.join(base_dir, f"{raw_stem}_cleaned.fb2"), "FictionBook 2 (*.fb2)"
            )
            if not export_dest:
                return
            if not export_dest.lower().endswith(".fb2"):
                export_dest += ".fb2"

        snap = self._snapshot_book_for_bg_task(live)
        rev_counter = int(live.get("_clean_rev", 0) or 0) + 1
        bundled_rules_fp, user_rules_fp = self._get_cleaner_rules_paths()
        ui_lang = getattr(LOCALE, "lang_code", "ru") or "ru"
        clean_request = InspectorCleanRequest(
            item_id=item_id,
            action=CleanTargetAction(clean_action),
            selected_match_ids=tuple(selected_match_ids or ()),
            remove_orphan_binaries=bool(remove_orphan_binaries),
            edited_xml_bytes=edited_xml_bytes,
            toc_modified=bool(toc_modified),
            typography_options=typography_options,
            export_dest=export_dest,
            revision=rev_counter,
            spam_matches=tuple(spam_matches or ()),
        )
        rules_paths = CleanerRulesPaths(bundled_path=bundled_rules_fp, user_path=user_rules_fp)

        def _done(res, err):
            if err is not None:
                logger.error("Ошибка чистильщика книг (%s): %s", snap.get("display_name") or snap.get("path"), err)
                show_themed_message(self, tr("common.error"), tr("inspector.err_clean", e=err), "error")
                return
            live_data = self.files_data.get(item_id)
            if live_data is None:
                return
            action, stats = res.get("action"), res.get("stats") or {}
            typo_stats = stats.get("typography") if isinstance(stats.get("typography"), dict) else None
            only_structure = bool(toc_modified and not selected_match_ids and not typo_stats)
            only_typo = bool(typo_stats and not selected_match_ids and not toc_modified)
            if action == "apply_queue":
                self._apply_inspector_clean_queue_result(
                    item_id, live_data, res, rev_counter, only_typo=only_typo, only_structure=only_structure
                )
            elif action == "save_source":
                self._apply_inspector_clean_source_result(
                    item_id, res, only_typo=only_typo, only_structure=only_structure
                )
            elif action == "export_fb2":
                self._notify_success(
                    tr("common.success"), tr("inspector.msg_clean_export_ok", path=res.get("export_path", ""))
                )

        self._run_queue_bg_task(
            lambda: run_inspector_clean_pipeline(snap, clean_request, rules_paths=rules_paths, lang=ui_lang), _done
        )

    @staticmethod
    def _format_inspector_clean_message(target, stats, *, only_typo=False, only_structure=False):
        typo_stats = stats.get("typography") if isinstance(stats.get("typography"), dict) else {}
        old_kb, new_kb = f"{stats.get('old_size', 0) / 1024:.1f} KB", f"{stats.get('new_size', 0) / 1024:.1f} KB"
        if only_typo:
            return tr(
                f"inspector.msg_typo_{target}_ok",
                ocr=typo_stats.get("ocr_merged", 0),
                dialogues=typo_stats.get("dialogues_normalized", 0),
                punct=typo_stats.get("punctuation_fixed", 0),
                yo=typo_stats.get("yoficated_words", 0),
                old_size=old_kb,
                new_size=new_kb,
            )
        if only_structure:
            return tr(f"inspector.msg_structure_{target}_ok", old_size=old_kb, new_size=new_kb)
        return tr(
            f"inspector.msg_clean_{target}_ok",
            removed=stats.get("total_removed", 0),
            orphans=stats.get("removed_orphan_binaries", 0),
            old_size=old_kb,
            new_size=new_kb,
        )

    def _apply_inspector_clean_queue_result(self, item_id, live_data, res, rev_counter, *, only_typo, only_structure):
        stats = res.get("stats") or {}
        live_data["_clean_rev"] = res.get("rev", rev_counter)
        change = build_inspector_queue_clean_change(
            item_id, live_data, overlay_path=res["overlay_path"], stats=stats
        )
        self.undo_stack.push(UpdateBooksCommand(self, [change], tr("converter.undo_clean_content")))
        self._notify_success(
            tr("common.success"),
            self._format_inspector_clean_message("queue", stats, only_typo=only_typo, only_structure=only_structure),
            action_text=tr("common.toast_undo"),
            action_callback=self.undo_last_action,
        )

    def _apply_inspector_clean_source_result(self, item_id, res, *, only_typo, only_structure):
        stats = res.get("stats") or {}
        updated = self._apply_bg_book_updates(item_id, res.get("updates"))
        if updated is not None:
            updated["converted_outputs"] = []
        self._refresh_row_status_cells([item_id])
        self.apply_table_filter()
        self.on_table_selection_changed()
        self._sync_lan_server_if_running()
        self._notify_success(
            tr("common.success"),
            self._format_inspector_clean_message("source", stats, only_typo=only_typo, only_structure=only_structure),
        )

    def clean_books_rows(self, rows, mode="review"):
        """Очистка 1 или N выбранных книг в режимах 'review' (окно с вкладками), 'all' или 'high'."""
        if not rows or not hasattr(self, "table") or mode not in ("review", "all", "high"):
            return
        targets = [
            (iid, self._snapshot_book_for_bg_task(self.files_data[iid]), int(self.files_data[iid].get("_clean_rev", 0) or 0) + 1)
            for iid in self._row_item_ids(rows)
            if iid in self.files_data
        ]
        if not targets:
            return
        if mode != "review":
            self._run_batch_clean_apply(targets, mode=mode, remove_orphan_binaries=True, save_to_source=False)
            return

        bundled_rules_fp, user_rules_fp = self._get_cleaner_rules_paths()
        ui_lang = getattr(LOCALE, "lang_code", "ru") or "ru"

        def _scan_work(progress_cb, cancel_event):
            rules = load_cleaner_rules(bundled_path=bundled_rules_fp, user_rules_path=user_rules_fp)
            return scan_books_for_spam_batch(
                targets, rules=rules, lang=ui_lang, progress_callback=progress_cb, cancel_event=cancel_event
            )

        def _on_scan_done(scan_res, cancelled, err):
            if err is not None:
                logger.error("Ошибка пакетного сканирования Чистильщика: %s", err)
                show_themed_message(self, tr("common.error"), tr("inspector.err_clean", e=err), "error")
                return
            if cancelled or not isinstance(scan_res, dict):
                return
            scan_items, scan_errors = list(scan_res.get("items") or []), list(scan_res.get("errors") or [])
            if not scan_items:
                return
            if int(scan_res.get("total_matches", 0) or 0) == 0 and not scan_errors:
                self._notify_success(
                    tr("common.info"), tr("inspector.batch_clean_msg_nothing_found", total=len(scan_items)), kind="info"
                )
                return
            dlg = BatchCleanerDialog(self, scan_items)
            try:
                if dlg.exec() != QDialog.DialogCode.Accepted:
                    return
                clean_action = str(dlg.clean_action or "")
                selected_map = dlg.get_selected_by_item_id()
                matches_map = dlg.get_matches_by_item_id()
                remove_orphans = bool(dlg.remove_orphan_binaries)
            finally:
                dlg.deleteLater()
            if not clean_action or not selected_map:
                return
            apply_targets = [
                (iid, self._snapshot_book_for_bg_task(live), int(live.get("_clean_rev", 0) or 0) + 1)
                for iid in selected_map
                if (live := self.files_data.get(iid)) is not None
            ]
            if apply_targets:
                self._run_batch_clean_apply(
                    apply_targets,
                    mode="selected",
                    selected_by_item_id=selected_map,
                    matches_by_item_id=matches_map,
                    remove_orphan_binaries=remove_orphans,
                    save_to_source=(clean_action == "save_source"),
                )

        self._run_queue_progress_task(
            _scan_work,
            _on_scan_done,
            title=tr("inspector.batch_clean_title"),
            initial_status=tr("inspector.batch_clean_progress_scan"),
            icon="sparkles",
        )

    def _run_batch_clean_apply(
        self,
        targets,
        *,
        mode="high",
        selected_by_item_id=None,
        matches_by_item_id=None,
        remove_orphan_binaries=True,
        save_to_source=False,
    ):
        bundled_rules_fp, user_rules_fp = self._get_cleaner_rules_paths()
        ui_lang = getattr(LOCALE, "lang_code", "ru") or "ru"

        def _apply_work(progress_cb, cancel_event):
            rules = load_cleaner_rules(bundled_path=bundled_rules_fp, user_rules_path=user_rules_fp)
            return apply_batch_spam_cleanup(
                targets,
                mode=mode,
                selected_by_item_id=selected_by_item_id,
                matches_by_item_id=matches_by_item_id,
                rules=rules,
                remove_orphan_binaries=remove_orphan_binaries,
                save_to_source=save_to_source,
                lang=ui_lang,
                progress_callback=progress_cb,
                cancel_event=cancel_event,
            )

        def _on_apply_done(res, cancelled, err):
            if err is not None:
                logger.error("Ошибка пакетного Чистильщика: %s", err)
                show_themed_message(self, tr("common.error"), tr("inspector.err_clean", e=err), "error")
                return
            if isinstance(res, dict):
                self._apply_batch_clean_results(res, mode=mode, total_targets=len(targets), cancelled=cancelled)

        return self._run_queue_progress_task(
            _apply_work,
            _on_apply_done,
            title=tr("inspector.batch_clean_title"),
            initial_status=tr("inspector.batch_clean_progress_apply"),
            icon="sparkles",
        )

    def _apply_batch_clean_results(self, res, *, mode="high", total_targets=0, cancelled=False):
        summary = apply_batch_clean_payload(self.files_data, res)
        if summary.queue_changes:
            undo_txt = (
                tr("converter.undo_clean_content")
                if len(summary.queue_changes) == 1
                else tr("converter.undo_clean_batch", count=len(summary.queue_changes))
            )
            self.undo_stack.push(UpdateBooksCommand(self, list(summary.queue_changes), undo_txt))

        if summary.source_updated_ids:
            self._refresh_row_status_cells(summary.source_updated_ids)
            self.apply_table_filter()
            self.on_table_selection_changed()
            self._sync_lan_server_if_running()

        if cancelled:
            return
        cleaned_count = summary.cleaned_count
        if cleaned_count == 0 and not summary.errors:
            msg_key = "inspector.batch_clean_msg_nothing_high" if mode == "high" else "inspector.batch_clean_msg_nothing_found"
            self._notify_success(tr("common.info"), tr(msg_key, total=total_targets or summary.skipped_clean), kind="info")
            return

        parts = []
        if cleaned_count > 0:
            msg_key = "inspector.batch_clean_msg_source_ok" if summary.save_to_source else "inspector.batch_clean_msg_queue_ok"
            parts.append(
                tr(
                    msg_key,
                    cleaned=cleaned_count,
                    removed=summary.total_removed,
                    orphans=summary.total_orphans,
                    skipped=summary.skipped_clean,
                )
            )
        if summary.errors:
            err_lines = "\n".join(f"• {name}: {msg}" for name, msg in summary.errors[:10])
            parts.append(tr("inspector.batch_clean_msg_errors", count=len(summary.errors), errors=err_lines))
            show_themed_message(self, tr("common.warning"), "\n\n".join(parts), "warning")
            return
        self._notify_success(
            tr("common.success"),
            "\n\n".join(parts),
            action_text=tr("common.toast_undo") if summary.queue_changes else None,
            action_callback=self.undo_last_action if summary.queue_changes else None,
        )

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

    def load_files(self):
        files, _ = QFileDialog.getOpenFileNames(self, tr("converter.dlg_select_books"), "", tr("converter.filter_books"))
        if files:
            self.process_files(files)
