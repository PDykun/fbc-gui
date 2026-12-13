"""Миксин AI-действий, Cover Studio и онлайн-поиска метаданных для QueueController."""

from __future__ import annotations

import os

from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import QDialog

from core.comic_importer import is_comic_book_data
from core.cover_studio import CoverSpec
from core.fb2_processor import copy_meta_dict, get_book_xml, write_session_cleaned_fb2
from core.i18n import LOCALE, tr
from core.logger import get_logger
from core.undo_commands import UpdateBooksCommand, snapshot_book_state
from ui.dialogs import (
    AudiobookDialog,
    CoverStudioDialog,
    MetadataLookupDialog,
    XRayDialog,
    apply_cover_studio_to_books,
    show_themed_message,
)

logger = get_logger("app")


class QueueAiControllerMixin:
    """Вынесенные действия очереди: онлайн-метаданные, Cover Studio, X-Ray/Word Wise и аудиокниги."""

    def lookup_selected_book_metadata(self):
        if not hasattr(self, "table"):
            return
        rows = [idx for idx in self.table.selectionModel().selectedRows() if not self.table.isRowHidden(idx.row())]
        if not rows:
            return
        row = rows[0].row()
        it0 = self.table.item(row, 0)
        if not it0:
            return
        item_id = it0.data(Qt.ItemDataRole.UserRole)
        self.lookup_book_metadata_row(row, item_id)

    def open_cover_studio_for_selected(self):
        if not hasattr(self, "table"):
            return
        rows = sorted({
            idx.row()
            for idx in self.table.selectionModel().selectedRows()
            if not self.table.isRowHidden(idx.row())
        })
        if rows:
            self.open_cover_studio_rows(rows)

    def open_cover_studio_rows(self, rows):
        if not rows or not hasattr(self, "table"):
            return
        item_ids = []
        for r in sorted(rows):
            it0 = self.table.item(r, 0)
            if it0:
                iid = it0.data(Qt.ItemDataRole.UserRole)
                if iid in self.files_data:
                    item_ids.append(iid)
        if not item_ids:
            return

        first_data = self.files_data[item_ids[0]]
        initial_spec = CoverSpec.from_dict(self.app_settings.get("cover_studio_spec"))
        base_dir = getattr(self, "base_dir", None)
        dlg = CoverStudioDialog(
            self,
            book_data=first_data,
            books_count=len(item_ids),
            initial_spec=initial_spec,
            fonts_dir=self.fonts_dir,
            app_settings=self.app_settings,
            base_dir=base_dir,
        )
        try:
            if dlg.exec() != QDialog.DialogCode.Accepted:
                return
            spec = dlg.get_spec()
            only_missing = dlg.get_apply_mode() == "missing_only"
        finally:
            dlg.deleteLater()

        self.app_settings["cover_studio_spec"] = spec.to_dict()
        if hasattr(self, "save_app_settings"):
            self.save_app_settings()

        from core.cover_ai import resolve_ai_cache_path

        ai_cache_path = resolve_ai_cache_path(base_dir) if base_dir else None
        apply_cover_studio_to_books(
            self,
            item_ids,
            spec,
            only_missing=only_missing,
            fonts_dir=self.fonts_dir,
            ai_cache_path=ai_cache_path,
            background=True,
            on_finished=lambda _cnt, _canc: self.on_table_selection_changed(),
        )

    def open_xray_dialog_row(self, row, item_id):
        """Открывает диалог генерации X-Ray (глоссарий без спойлеров) и Word Wise для выбранной книги."""
        data = self.files_data.get(item_id)
        if not data:
            return
        snap = self._snapshot_book_for_bg_task(data)

        def _load_xml():
            return get_book_xml(snap)

        def _on_xml_loaded(xml_bytes, err):
            if err is not None:
                logger.error("Ошибка чтения FB2 для X-Ray (%s): %s", snap.get("display_name") or snap.get("path"), err)
                show_themed_message(self, tr("common.error"), str(err), "error")
                return
            if not xml_bytes:
                show_themed_message(self, tr("common.error"), tr("xray.status_error", e="empty FB2"), "error")
                return
            live = self.files_data.get(item_id)
            if live is None:
                return

            book_label = (
                (live.get("meta") or {}).get("title")
                or live.get("display_name")
                or os.path.basename(live.get("path", ""))
            )
            dlg = XRayDialog(
                self,
                book_label,
                xml_bytes,
                app_settings=self.app_settings,
                base_dir=getattr(self, "base_dir", None),
            )
            try:
                if dlg.exec() != QDialog.DialogCode.Accepted:
                    return
                glossary, wordwise = dlg.get_results()
            finally:
                dlg.deleteLater()

            has_xray = glossary is not None and bool(glossary.entities)
            has_ww = wordwise is not None and bool(wordwise.hints)
            if not has_xray and not has_ww:
                return

            live_after = self.files_data.get(item_id)
            if live_after is None:
                return
            rev_counter = int(live_after.get("_clean_rev", 0) or 0) + 1
            ui_lang = getattr(LOCALE, "lang_code", "ru") or "ru"

            def _inject_work():
                from core.ai.xray import inject_xray_and_wordwise_into_fb2

                updated_xml = inject_xray_and_wordwise_into_fb2(
                    xml_bytes,
                    glossary=glossary if has_xray else None,
                    wordwise=wordwise if has_ww else None,
                    lang=ui_lang,
                )
                return write_session_cleaned_fb2(updated_xml, item_id=item_id, revision=rev_counter)

            def _on_inject_done(ovl_path, inject_err):
                if inject_err is not None:
                    logger.error("Ошибка встраивания X-Ray/Word Wise в FB2: %s", inject_err)
                    show_themed_message(self, tr("common.error"), tr("xray.status_error", e=inject_err), "error")
                    return
                target_data = self.files_data.get(item_id)
                if target_data is None:
                    return
                target_data["_clean_rev"] = rev_counter
                before = snapshot_book_state(target_data)
                after = {
                    **before,
                    "cleaned_xml_path": ovl_path,
                    "content_modified": True,
                }
                self.undo_stack.push(
                    UpdateBooksCommand(
                        self,
                        [{"item_id": item_id, "before": before, "after": after}],
                        tr("converter.undo_xray_inject"),
                    )
                )
                self._notify_success(
                    tr("common.success"),
                    tr(
                        "xray.msg_applied_queue",
                        xray=len(glossary.entities) if has_xray else 0,
                        ww=len(wordwise.hints) if has_ww else 0,
                    ),
                    action_text=tr("common.toast_undo"),
                    action_callback=self.undo_last_action,
                )

            self._run_queue_bg_task(_inject_work, _on_inject_done)

        self._run_queue_bg_task(_load_xml, _on_xml_loaded)

    def open_audiobook_dialog_row(self, row, item_id):
        """Открывает диалог озвучки книги в аудиокнигу .m4b с главами и обложкой."""
        data = self.files_data.get(item_id)
        if not data:
            return
        snap = self._snapshot_book_for_bg_task(data)

        def _load_xml():
            return get_book_xml(snap)

        def _on_xml_loaded(xml_bytes, err):
            if err is not None:
                logger.error("Ошибка чтения FB2 для TTS (%s): %s", snap.get("display_name") or snap.get("path"), err)
                show_themed_message(self, tr("common.error"), str(err), "error")
                return
            if not xml_bytes:
                show_themed_message(self, tr("common.error"), tr("audiobook.status_error", e="empty FB2"), "error")
                return
            live = self.files_data.get(item_id)
            if live is None:
                return

            meta = live.get("meta") or {}
            book_label = meta.get("title") or live.get("display_name") or os.path.basename(live.get("path", ""))
            safe_stem = "".join(ch for ch in str(book_label) if ch not in '<>:"/\\|?*').strip() or "audiobook"
            src_path = live.get("path") or ""
            out_dir = (
                self.app_settings.get("custom_output_dir")
                if self.app_settings.get("save_mode") == "custom"
                else (os.path.dirname(os.path.abspath(src_path)) if src_path else os.path.expanduser("~"))
            )
            default_m4b = os.path.join(out_dir or os.path.expanduser("~"), f"{safe_stem}.m4b")
            dlg = AudiobookDialog(
                self,
                book_label,
                xml_bytes,
                default_output_path=default_m4b,
                cover_bytes=live.get("cover_bytes"),
                app_settings=self.app_settings,
                fonts_dir=getattr(self, "fonts_dir", None),
                base_dir=getattr(self, "base_dir", None),
            )
            try:
                dlg.exec()
            finally:
                dlg.deleteLater()

        self._run_queue_bg_task(_load_xml, _on_xml_loaded)

    def lookup_book_metadata_row(self, row, item_id):
        data = self.files_data.get(item_id)
        if not data:
            return
        is_comic = is_comic_book_data(data)
        dlg = MetadataLookupDialog(self, data.get("meta", {}), app_settings=self.app_settings, is_comic=is_comic)
        try:
            if dlg.exec() != QDialog.DialogCode.Accepted:
                return
            updates = dlg.get_selected_meta_updates()
            cov = dlg.get_selected_cover()
        finally:
            dlg.deleteLater()
        if not updates and cov is None:
            return
        manga_flag = updates.pop("manga", "") if is_comic else ""
        if manga_flag and not data.get("manga"):
            data["manga"] = manga_flag
        before = snapshot_book_state(data)
        after_meta = copy_meta_dict(before["meta"])
        after_meta.update(updates)
        if "annotation" in updates:
            after_meta["annotation_has_rich_xml"] = False
        after = {
            "meta": after_meta,
            "cover_bytes": cov[0] if cov is not None else before.get("cover_bytes"),
            "cover_mime": cov[1] if cov is not None else before.get("cover_mime"),
            "cover_modified": True if cov is not None else bool(before.get("cover_modified", False)),
        }
        if before != after:
            self.undo_stack.push(
                UpdateBooksCommand(
                    self,
                    [{"item_id": item_id, "before": before, "after": after}],
                    tr("converter.undo_lookup_metadata"),
                )
            )
        self.on_table_selection_changed()
