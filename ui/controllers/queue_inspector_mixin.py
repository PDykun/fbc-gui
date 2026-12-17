"""Миксин инспектора книг, починки и чистильщика (одиночного и пакетного) для QueueController."""

from __future__ import annotations

import os
import sys

from PyQt6.QtWidgets import QDialog, QFileDialog

from core.fb2_processor import (
    apply_batch_spam_cleanup,
    detect_source_format,
    get_book_xml,
    inspect_fb2,
    load_cleaner_rules,
    repair_book_in_source,
    scan_books_for_spam_batch,
    scan_fb2_for_spam,
)
from core.fs_utils import split_ebook_ext
from core.i18n import LOCALE, tr
from core.logger import get_logger
from core.queue_models import CleanerRulesPaths, CleanTargetAction, InspectorCleanRequest
from core.queue_services import (
    apply_batch_clean_payload,
    build_inspector_queue_clean_change,
    build_reset_clean_change,
    run_inspector_clean_pipeline,
)
from core.undo_commands import UpdateBooksCommand
from ui.dialogs import (
    BatchCleanerDialog,
    BookInspectorDialog,
    ComicPreviewDialog,
    show_themed_message,
)

logger = get_logger("app")


def _qc_attr(name: str, default):
    mod = sys.modules.get("ui.controllers.queue_controller")
    return getattr(mod, name, default) if mod is not None else default


class QueueInspectorCleanerMixin:
    """Инспектор FB2, починка исходников, одиночный и пакетный Чистильщик книг."""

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

        get_xml_fn = _qc_attr("get_book_xml", get_book_xml)
        inspect_fn = _qc_attr("inspect_fb2", inspect_fb2)
        detect_fmt_fn = _qc_attr("detect_source_format", detect_source_format)
        load_rules_fn = _qc_attr("load_cleaner_rules", load_cleaner_rules)
        scan_spam_fn = _qc_attr("scan_fb2_for_spam", scan_fb2_for_spam)
        show_msg_fn = _qc_attr("show_themed_message", show_themed_message)

        def _load_report():
            xml_bytes = get_xml_fn(snap)
            report = inspect_fn(xml_bytes, meta=snap.get("meta"), cover_bytes=snap.get("cover_bytes"))
            src_fmt = snap.get("source_format") or detect_fmt_fn(snap.get("path", ""), snap.get("archive_entry"))
            rules = load_rules_fn(bundled_path=bundled_rules_fp, user_rules_path=user_rules_fp)
            spam_matches = scan_spam_fn(xml_bytes, rules=rules, lang=ui_lang)
            return report, src_fmt, spam_matches, xml_bytes, rules

        def _on_report_ready(res, err, iid=item_id):
            live_data = self.files_data.get(iid)
            if live_data is None:
                return
            if err is not None:
                logger.error("Ошибка инспектора книги (%s): %s", snap.get("display_name") or snap.get("path"), err)
                show_msg_fn(self, tr("common.error"), str(err), "error")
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
        inspector_dlg_cls = _qc_attr("BookInspectorDialog", BookInspectorDialog)
        dlg = inspector_dlg_cls(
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
        repair_fn = _qc_attr("repair_book_in_source", repair_book_in_source)
        show_msg_fn = _qc_attr("show_themed_message", show_themed_message)

        def _done(stats, err):
            if err is not None:
                logger.error("Ошибка исправления FB2 (%s): %s", repair_snap.get("display_name") or repair_snap.get("path"), err)
                show_msg_fn(self, tr("common.error"), tr("inspector.err_repair", e=err), "error")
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

        self._run_queue_bg_task(lambda: repair_fn(repair_snap, mutate=False), _done)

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

        file_dlg_cls = _qc_attr("QFileDialog", QFileDialog)
        show_msg_fn = _qc_attr("show_themed_message", show_themed_message)
        run_pipeline_fn = _qc_attr("run_inspector_clean_pipeline", run_inspector_clean_pipeline)

        export_dest = ""
        if clean_action == "export_fb2":
            src_path = live.get("path") or ""
            base_dir = os.path.dirname(os.path.abspath(src_path)) if src_path else os.path.expanduser("~")
            raw_stem = split_ebook_ext(os.path.basename(src_path or "book"))[0] or "book"
            export_dest, _ = file_dlg_cls.getSaveFileName(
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
                show_msg_fn(self, tr("common.error"), tr("inspector.err_clean", e=err), "error")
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
            lambda: run_pipeline_fn(snap, clean_request, rules_paths=rules_paths, lang=ui_lang), _done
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
        load_rules_fn = _qc_attr("load_cleaner_rules", load_cleaner_rules)
        scan_batch_fn = _qc_attr("scan_books_for_spam_batch", scan_books_for_spam_batch)
        batch_dlg_cls = _qc_attr("BatchCleanerDialog", BatchCleanerDialog)
        show_msg_fn = _qc_attr("show_themed_message", show_themed_message)

        def _scan_work(progress_cb, cancel_event):
            rules = load_rules_fn(bundled_path=bundled_rules_fp, user_rules_path=user_rules_fp)
            return scan_batch_fn(
                targets, rules=rules, lang=ui_lang, progress_callback=progress_cb, cancel_event=cancel_event
            )

        def _on_scan_done(scan_res, cancelled, err):
            if err is not None:
                logger.error("Ошибка пакетного сканирования Чистильщика: %s", err)
                show_msg_fn(self, tr("common.error"), tr("inspector.err_clean", e=err), "error")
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
            dlg = batch_dlg_cls(self, scan_items)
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
        load_rules_fn = _qc_attr("load_cleaner_rules", load_cleaner_rules)
        apply_batch_fn = _qc_attr("apply_batch_spam_cleanup", apply_batch_spam_cleanup)
        show_msg_fn = _qc_attr("show_themed_message", show_themed_message)

        def _apply_work(progress_cb, cancel_event):
            rules = load_rules_fn(bundled_path=bundled_rules_fp, user_rules_path=user_rules_fp)
            return apply_batch_fn(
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
                show_msg_fn(self, tr("common.error"), tr("inspector.err_clean", e=err), "error")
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
        show_msg_fn = _qc_attr("show_themed_message", show_themed_message)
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
            show_msg_fn(self, tr("common.warning"), "\n\n".join(parts), "warning")
            return
        self._notify_success(
            tr("common.success"),
            "\n\n".join(parts),
            action_text=tr("common.toast_undo") if summary.queue_changes else None,
            action_callback=self.undo_last_action if summary.queue_changes else None,
        )

    def open_comic_preview_row(self, row, item_id):
        """Открывает окно живого предпросмотра обработки комикса для выбранной строки."""
        data = self.files_data.get(item_id)
        if not data or not data.get("path"):
            return None
        preview_dlg_cls = _qc_attr("ComicPreviewDialog", ComicPreviewDialog)
        meta = data.get("meta") or {}
        dlg = preview_dlg_cls(
            self,
            comic_path=data.get("path", ""),
            display_name=data.get("display_name") or os.path.basename(data.get("path", "")),
            app_settings=getattr(self, "app_settings", None),
            cover_override_bytes=data.get("cover_bytes") if data.get("cover_modified") else None,
            manga_tag=str(meta.get("manga") or ""),
        )
        applied = None
        try:
            if dlg.exec() == QDialog.DialogCode.Accepted:
                applied = dlg.get_applied_settings()
        finally:
            dlg.deleteLater()
        if isinstance(applied, dict) and applied:
            self._apply_comic_preview_settings(applied)
        return applied

    def _apply_comic_preview_settings(self, applied: dict[str, object]) -> None:
        """Сохраняет параметры обработки комиксов из окна превью и синхронизирует виджеты настроек."""
        app_settings = getattr(self, "app_settings", None)
        prev_profile = app_settings.get("image_color_profile") if isinstance(app_settings, dict) else None
        if isinstance(app_settings, dict):
            app_settings.update(applied)
            if "image_color_profile" in applied and applied["image_color_profile"] != prev_profile:
                app_settings.pop("image_color_profile_custom", None)

        pill_map = (
            ("comic_manga_rtl", "comic_manga_rtl_selector"),
            ("comic_webtoon_mode", "comic_webtoon_mode_selector"),
            ("comic_crop_margins", "comic_crop_margins_selector"),
            ("comic_fit_screen", "comic_fit_screen_selector"),
            ("comic_kaleido_anti_moire", "comic_kaleido_anti_moire_selector"),
        )
        for key, attr in pill_map:
            if key not in applied or not hasattr(self, attr):
                continue
            widget = getattr(self, attr)
            widget.blockSignals(True)
            try:
                widget.set(str(applied[key]))
            finally:
                widget.blockSignals(False)

        combo_data_map = (
            ("comic_spread_mode", "comic_spread_mode_cb"),
            ("image_color_profile", "image_color_profile_cb"),
        )
        for key, attr in combo_data_map:
            if key not in applied or not hasattr(self, attr):
                continue
            cb = getattr(self, attr)
            idx = cb.findData(str(applied[key]))
            if idx >= 0:
                cb.blockSignals(True)
                try:
                    cb.setCurrentIndex(idx)
                finally:
                    cb.blockSignals(False)

        if "jpeg_quality_level" in applied and hasattr(self, "jpeg_qual_cb"):
            cb = self.jpeg_qual_cb
            q_text = str(applied["jpeg_quality_level"])
            cb.blockSignals(True)
            try:
                idx = cb.findText(q_text)
                if idx >= 0:
                    cb.setCurrentIndex(idx)
                else:
                    cb.setCurrentText(q_text)
            finally:
                cb.blockSignals(False)

        if "preview_simulate_eink" in applied and hasattr(self, "btn_preview_simulate_eink"):
            btn = self.btn_preview_simulate_eink
            btn.blockSignals(True)
            try:
                btn.setChecked(str(applied["preview_simulate_eink"]).lower() == "true")
            finally:
                btn.blockSignals(False)

        if hasattr(self, "save_app_settings"):
            self.save_app_settings()
        if hasattr(self, "_notify_success"):
            self._notify_success(tr("common.success"), tr("converter.msg_comic_preview_settings_saved"))
