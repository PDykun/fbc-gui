"""Headless unit-тесты для core/queue_models.py, core/queue_ports.py и core/queue_store.py (без PyQt6)."""

from __future__ import annotations

import os
import unittest

from core.queue_models import (
    BookBgSnapshot,
    BookChange,
    BookStateSnapshot,
    CleanMode,
    CleanSummary,
    CleanTargetAction,
    InspectorCleanRequest,
)
from core.queue_store import (
    QueueStore,
    apply_bg_book_updates,
    apply_organize_relocation,
    collect_existing_source_keys,
    compute_reorder,
    prepare_imported_entries,
    refresh_duplicates,
    snapshot_book_for_bg_task,
    snapshot_book_state,
)


def _make_book(
    *,
    path: str = "/books/demo.fb2",
    title: str = "Demo",
    last: str = "Author",
    archive_entry: str | None = None,
    display_name: str | None = None,
    xml: bytes | None = None,
) -> dict:
    source_key = f"{path}::{archive_entry}" if archive_entry else path
    data: dict = {
        "path": path,
        "archive_entry": archive_entry,
        "source_key": source_key,
        "display_name": display_name or os.path.basename(path),
        "source_format": "fb2",
        "meta": {"last": last, "first": "A", "mid": "", "series": "S", "num": "1", "title": title, "genres": ["sf"]},
        "orig_meta": {"last": last, "first": "A", "mid": "", "series": "S", "num": "1", "title": title},
        "cover_bytes": b"img",
        "cover_mime": "image/jpeg",
        "orig_cover_bytes": b"orig",
        "orig_cover_mime": "image/jpeg",
        "cover_modified": False,
        "warnings": ["no_cover"],
        "cleaned_xml_path": "",
        "content_modified": False,
        "clean_summary": {"total_removed": 2, "removed_orphan_binaries": 1},
    }
    if xml is not None:
        data["xml"] = xml
    return data


class TestQueueModels(unittest.TestCase):
    def test_clean_summary_merge_and_serialization(self):
        base = CleanSummary(total_removed=3, removed_orphan_binaries=1)
        merged = base.merged_with({"total_removed": 4, "removed_orphan_binaries": 2})
        self.assertEqual(merged.total_removed, 7)
        self.assertEqual(merged.removed_orphan_binaries, 3)
        self.assertEqual(merged.to_dict(), {"total_removed": 7, "removed_orphan_binaries": 3})
        self.assertIsNone(CleanSummary.from_mapping(None))

    def test_book_state_snapshot_isolates_mutable_meta(self):
        book = _make_book()
        snap = snapshot_book_state(book)
        self.assertIsInstance(snap, BookStateSnapshot)
        book["meta"]["title"] = "Mutated"
        book["meta"]["genres"].append("fantasy")
        book["clean_summary"]["total_removed"] = 999

        self.assertEqual(snap.meta["title"], "Demo")
        self.assertEqual(snap.meta["genres"], ["sf"])
        self.assertEqual(snap.clean_summary, CleanSummary(total_removed=2, removed_orphan_binaries=1))

        as_dict = snap.to_dict()
        as_dict["meta"]["title"] = "ChangedCopy"
        self.assertEqual(snap.meta["title"], "Demo")

    def test_book_bg_snapshot_isolates_live_data_and_preserves_optional_xml(self):
        book_no_xml = _make_book()
        snap_no_xml = snapshot_book_for_bg_task(book_no_xml, item_id="1")
        self.assertIsInstance(snap_no_xml, BookBgSnapshot)
        self.assertFalse(snap_no_xml.has_xml)
        self.assertNotIn("xml", snap_no_xml.to_dict())

        book_no_xml["meta"]["title"] = "LiveMutated"
        book_no_xml["warnings"].append("bad_xml")
        book_no_xml["clean_summary"]["total_removed"] = 50
        snap_dict = snap_no_xml.to_dict()
        self.assertEqual(snap_dict["meta"]["title"], "Demo")
        self.assertEqual(snap_dict["warnings"], ["no_cover"])
        self.assertEqual(snap_dict["clean_summary"], {"total_removed": 2, "removed_orphan_binaries": 1})

        book_with_xml = _make_book(xml=b"<FictionBook/>")
        snap_with_xml = snapshot_book_for_bg_task(book_with_xml, item_id="2")
        self.assertTrue(snap_with_xml.has_xml)
        self.assertEqual(snap_with_xml.to_dict()["xml"], b"<FictionBook/>")

    def test_book_change_and_enums(self):
        book = _make_book()
        before = snapshot_book_state(book)
        book["meta"]["title"] = "New"
        after = snapshot_book_state(book)
        ch = BookChange(item_id="1", before=before, after=after)
        payload = ch.to_dict()
        self.assertEqual(payload["item_id"], "1")
        self.assertEqual(payload["before"]["meta"]["title"], "Demo")
        self.assertEqual(payload["after"]["meta"]["title"], "New")
        req = InspectorCleanRequest(item_id="1", action=CleanTargetAction.APPLY_QUEUE)
        self.assertEqual(req.action, "apply_queue")
        self.assertEqual(CleanMode.REVIEW, "review")


class TestQueueStoreFunctions(unittest.TestCase):
    def test_apply_bg_book_updates_copies_mutable_fields_and_ignores_unknown_keys(self):
        files_data = {"1": _make_book(xml=b"<old/>")}
        incoming_meta = {"last": "NewAuthor", "first": "B", "mid": "", "series": "", "num": "", "title": "T"}
        incoming_warnings = ["w1"]
        incoming_summary = {"total_removed": 5, "removed_orphan_binaries": 2}
        updates = {
            "orig_meta": incoming_meta,
            "warnings": incoming_warnings,
            "clean_summary": incoming_summary,
            "cover_modified": True,
            "xml": b"<new/>",
            "unallowed_key": "must_be_ignored",
        }
        updated = apply_bg_book_updates(files_data, "1", updates)
        self.assertIsNotNone(updated)
        incoming_meta["last"] = "MutatedAfter"
        incoming_warnings.append("w2")
        incoming_summary["total_removed"] = 999

        self.assertEqual(files_data["1"]["orig_meta"]["last"], "NewAuthor")
        self.assertEqual(files_data["1"]["warnings"], ["w1"])
        self.assertEqual(files_data["1"]["clean_summary"], {"total_removed": 5, "removed_orphan_binaries": 2})
        self.assertTrue(files_data["1"]["cover_modified"])
        self.assertEqual(files_data["1"]["xml"], b"<new/>")
        self.assertNotIn("unallowed_key", files_data["1"])
        self.assertIsNone(apply_bg_book_updates(files_data, "missing", updates))

    def test_compute_reorder_up_down_and_filtered_rows(self):
        order = ["1", "2", "3", "4"]
        # Сдвиг строки 2 вверх (delta=-1)
        res = compute_reorder(order, [0, 1, 2, 3], [2], -1)
        self.assertEqual(res, (["1", "3", "2", "4"], ["3"]))

        # Граница сверху -> None
        self.assertIsNone(compute_reorder(order, [0, 1, 2, 3], [0], -1))
        # Граница снизу -> None
        self.assertIsNone(compute_reorder(order, [0, 1, 2, 3], [3], 1))

        # Сдвиг с учётом скрытой строки 1 (видимые [0, 2, 3])
        res_filtered = compute_reorder(order, [0, 2, 3], [2], -1)
        self.assertEqual(res_filtered, (["3", "2", "1", "4"], ["3"]))

        # Множественный сдвиг вниз
        res_multi = compute_reorder(order, [0, 1, 2, 3], [0, 1], 1)
        self.assertEqual(res_multi, (["3", "1", "2", "4"], ["1", "2"]))

    def test_apply_organize_relocation_plain_and_archive_entries(self):
        p1 = os.path.abspath("/tmp/old/book1.fb2")
        p2 = os.path.abspath("/tmp/old/archive.zip")
        p3 = os.path.abspath("/tmp/old/single_arc.zip")
        new_p1 = os.path.abspath("/tmp/new/Author/book1.fb2")
        new_p2 = os.path.abspath("/tmp/new/Author/archive.zip")
        new_p3 = os.path.abspath("/tmp/new/Author/single_arc.zip")

        files_data = {
            "1": _make_book(path=p1, display_name="book1.fb2"),
            "2": _make_book(path=p2, archive_entry="sub/ch1.fb2", display_name="archive.zip / ch1.fb2"),
            "3": _make_book(path=p3, archive_entry="only.fb2", display_name="single_arc.zip"),
        }
        updated_ids = apply_organize_relocation(files_data, {p1: new_p1, p2: new_p2, p3: new_p3})
        self.assertEqual(updated_ids, ["1", "2", "3"])
        self.assertEqual(files_data["1"]["path"], new_p1)
        self.assertEqual(files_data["1"]["source_key"], new_p1)
        self.assertEqual(files_data["1"]["display_name"], "book1.fb2")
        self.assertEqual(files_data["2"]["source_key"], f"{new_p2}::sub/ch1.fb2")
        self.assertEqual(files_data["2"]["display_name"], "archive.zip / ch1.fb2")
        self.assertEqual(files_data["3"]["source_key"], f"{new_p3}::only.fb2")
        self.assertEqual(files_data["3"]["display_name"], "single_arc.zip")

    def test_prepare_imported_entries_deduplicates_and_allocates_ids(self):
        existing = {"1": _make_book(path="/books/a.fb2")}
        imported = [
            _make_book(path="/books/a.fb2"),  # дубликат уже в очереди
            _make_book(path="/books/b.fb2"),
            _make_book(path="/books/b.fb2"),  # дубликат внутри самой пачки
            _make_book(path="/books/c.fb2"),
        ]
        prepared, next_id = prepare_imported_entries(imported, existing, start_item_id=1)
        self.assertEqual(next_id, 3)
        self.assertEqual([iid for iid, _ in prepared], ["2", "3"])
        self.assertEqual([e["path"] for _, e in prepared], ["/books/b.fb2", "/books/c.fb2"])
        self.assertEqual(prepared[0][1]["item_id"], "2")
        self.assertIn("/books/a.fb2", collect_existing_source_keys(existing))

    def test_queue_store_wrapper_operations(self):
        store = QueueStore()
        added = store.register_imported(
            [
                _make_book(path="/books/1.fb2", title="Same", last="Ivanov"),
                _make_book(path="/books/2.fb2", title="Same", last="Ivanov"),
                _make_book(path="/books/3.fb2", title="Unique", last="Petrov"),
            ]
        )
        self.assertEqual(len(added), 3)
        self.assertEqual(store.next_item_id, 3)

        dups = refresh_duplicates(store.files_data)
        self.assertEqual(dups, {"2"})
        self.assertFalse(store.files_data["1"]["is_duplicate"])
        self.assertTrue(store.files_data["2"]["is_duplicate"])

        final_order = store.reorder_dict(["3", "1"])
        self.assertEqual(final_order, ["3", "1", "2"])
        self.assertEqual(list(store.files_data.keys()), ["3", "1", "2"])


if __name__ == "__main__":
    unittest.main()
