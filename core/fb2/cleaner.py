"""Пакетная оркестрация Чистильщика FB2 и фасад совместимости core.fb2.cleaner."""

import os

from core.fb2.cleaner_engine import (
    CleanerMatch as CleanerMatch,
)
from core.fb2.cleaner_engine import (
    _collect_image_href_ids as _collect_image_href_ids,
)
from core.fb2.cleaner_engine import (
    _find_main_body_with_index as _find_main_body_with_index,
)
from core.fb2.cleaner_engine import (
    apply_spam_cleanup as apply_spam_cleanup,
)
from core.fb2.cleaner_engine import (
    scan_fb2_for_spam as scan_fb2_for_spam,
)
from core.fb2.cleaner_io import (
    cleanup_session_cleaned_dir as cleanup_session_cleaned_dir,
)
from core.fb2.cleaner_io import (
    export_cleaned_fb2 as export_cleaned_fb2,
)
from core.fb2.cleaner_io import (
    get_session_clean_dir as get_session_clean_dir,
)
from core.fb2.cleaner_io import (
    save_cleaned_xml_to_source as save_cleaned_xml_to_source,
)
from core.fb2.cleaner_io import (
    write_session_cleaned_fb2 as write_session_cleaned_fb2,
)
from core.fb2.cleaner_rules import load_cleaner_rules
from core.fb2.common import logger
from core.fb2.xml_io import detect_source_format, get_book_xml


def scan_books_for_spam_batch(
    targets,
    rules=None,
    *,
    lang="ru",
    progress_callback=None,
    cancel_event=None,
):
    """Пакетно сканирует книги (item_id, snap) на спам без удержания XML в памяти."""
    active_rules = list(rules) if rules is not None else load_cleaner_rules()
    items = []
    errors = []
    total_matches = 0
    books_with_matches = 0
    total = len(targets or [])

    for idx, entry in enumerate(targets or [], start=1):
        if cancel_event is not None and cancel_event.is_set():
            break
        item_id, snap = entry[0], entry[1]
        display_name = snap.get("display_name") or os.path.basename(snap.get("path", "")) or str(item_id)
        if progress_callback is not None:
            progress_callback(idx, total, display_name)
        src_fmt = snap.get("source_format") or detect_source_format(snap.get("path", ""), snap.get("archive_entry"))
        meta = snap.get("meta") or {}
        try:
            xml_bytes = get_book_xml(snap)
            matches = scan_fb2_for_spam(xml_bytes, rules=active_rules, lang=lang)
            if matches:
                books_with_matches += 1
                total_matches += len(matches)
            items.append(
                {
                    "item_id": item_id,
                    "display_name": display_name,
                    "title": str(meta.get("title") or "").strip(),
                    "author": str(meta.get("last") or "").strip(),
                    "source_format": src_fmt,
                    "matches": matches,
                    "error": "",
                }
            )
        except Exception as e:
            logger.error("Ошибка пакетного сканирования Чистильщика (%s): %s", display_name, e)
            err_msg = str(e)
            errors.append((display_name, err_msg))
            items.append(
                {
                    "item_id": item_id,
                    "display_name": display_name,
                    "title": str(meta.get("title") or "").strip(),
                    "author": str(meta.get("last") or "").strip(),
                    "source_format": src_fmt,
                    "matches": [],
                    "error": err_msg,
                }
            )

    return {
        "items": items,
        "errors": errors,
        "total_matches": total_matches,
        "books_with_matches": books_with_matches,
    }


def apply_batch_spam_cleanup(
    targets,
    *,
    mode="high",
    selected_by_item_id=None,
    matches_by_item_id=None,
    rules=None,
    remove_orphan_binaries=True,
    save_to_source=False,
    lang="ru",
    progress_callback=None,
    cancel_event=None,
):
    """Пакетно применяет очистку к списку книг в режимах 'all', 'high' или 'selected'."""
    if mode not in ("all", "high", "selected"):
        raise ValueError(f"Unsupported batch clean mode: {mode}")
    active_rules = list(rules) if rules is not None else load_cleaner_rules()
    cleaned_items = []
    skipped_clean = 0
    errors = []
    total_removed = 0
    total_orphans = 0
    total_old_size = 0
    total_new_size = 0
    total = len(targets or [])

    for idx, entry in enumerate(targets or [], start=1):
        if cancel_event is not None and cancel_event.is_set():
            break
        item_id = entry[0]
        snap = entry[1]
        next_rev = int(entry[2]) if len(entry) > 2 else 1
        display_name = snap.get("display_name") or os.path.basename(snap.get("path", "")) or str(item_id)
        if progress_callback is not None:
            progress_callback(idx, total, display_name)

        if mode == "selected":
            sel_ids = list((selected_by_item_id or {}).get(item_id) or [])
            if not sel_ids:
                skipped_clean += 1
                continue

        try:
            xml_bytes = get_book_xml(snap)
            if not xml_bytes:
                raise RuntimeError("Empty FB2 XML")
            if mode == "selected":
                cached_matches = (matches_by_item_id or {}).get(item_id)
                matches = (
                    cached_matches
                    if cached_matches is not None
                    else scan_fb2_for_spam(xml_bytes, rules=active_rules, lang=lang)
                )
            else:
                matches = scan_fb2_for_spam(xml_bytes, rules=active_rules, lang=lang)
                if mode == "all":
                    sel_ids = [m.match_id for m in matches]
                else:
                    sel_ids = [m.match_id for m in matches if m.confidence == "high"]

            if not sel_ids:
                skipped_clean += 1
                continue

            cleaned_bytes, stats = apply_spam_cleanup(
                xml_bytes,
                sel_ids,
                rules=active_rules,
                matches=matches,
                remove_orphan_binaries=remove_orphan_binaries,
                lang=lang,
            )
            removed_cnt = int(stats.get("total_removed", 0) or 0)
            if removed_cnt <= 0:
                skipped_clean += 1
                continue

            total_removed += removed_cnt
            total_orphans += int(stats.get("removed_orphan_binaries", 0) or 0)
            total_old_size += int(stats.get("old_size", 0) or 0)
            total_new_size += int(stats.get("new_size", 0) or 0)

            if save_to_source:
                updates = save_cleaned_xml_to_source(snap, cleaned_bytes, mutate=False)
                cleaned_items.append(
                    {
                        "item_id": item_id,
                        "display_name": display_name,
                        "action": "save_source",
                        "updates": updates,
                        "stats": stats,
                    }
                )
            else:
                ovl_path = write_session_cleaned_fb2(cleaned_bytes, item_id=item_id, revision=next_rev)
                cleaned_items.append(
                    {
                        "item_id": item_id,
                        "display_name": display_name,
                        "action": "apply_queue",
                        "overlay_path": ovl_path,
                        "rev": next_rev,
                        "stats": stats,
                    }
                )
        except Exception as e:
            logger.error("Ошибка пакетной очистки (%s): %s", display_name, e)
            errors.append((display_name, str(e)))

    return {
        "cleaned_items": cleaned_items,
        "skipped_clean": skipped_clean,
        "errors": errors,
        "total_removed": total_removed,
        "total_orphans": total_orphans,
        "total_old_size": total_old_size,
        "total_new_size": total_new_size,
        "save_to_source": bool(save_to_source),
    }
