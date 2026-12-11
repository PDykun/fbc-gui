"""Headless unit-тесты для core/library_models.py, core/library_ports.py и core/library_services.py (без PyQt6)."""

from __future__ import annotations

import os
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from core.library_models import AdvancedSearchQuery, BackupStats, LibraryMode, TrackerFilter
from core.library_services import (
    LibraryBackupService,
    atomic_copy_sqlite_file,
    build_book_details_html,
    build_book_tree_model,
    build_shelf_membership_list,
    filter_and_sort_genres,
    format_book_size,
    format_genres_display,
    format_rating_stars,
)


def _dummy_tr(key: str, **_kwargs) -> str:
    return key


class _FakeUserState:
    def __init__(
        self,
        *,
        items_by_id: dict[str, SimpleNamespace] | None = None,
        shelves: list[SimpleNamespace] | None = None,
        shelves_by_id: dict[str, set[int]] | None = None,
    ) -> None:
        self._items = items_by_id or {}
        self._shelves = shelves or []
        self._shelves_by_id = shelves_by_id or {}
        self.get_item_calls = 0
        self.get_shelf_ids_calls = 0
        self.exported_json: list[str] = []
        self.imported_json: list[tuple[str, str]] = []
        self.exported_csv_meta: dict[str, dict] = {}

    def list_shelves(self):
        return list(self._shelves)

    def get_item(self, *, book_row):
        self.get_item_calls += 1
        return self._items.get(str(book_row.get("libid") or book_row.get("id") or ""))

    def get_book_shelf_ids(self, book_key=None, *, book_row=None):
        self.get_shelf_ids_calls += 1
        key = str((book_row or {}).get("libid") or (book_row or {}).get("id") or book_key or "")
        return set(self._shelves_by_id.get(key, set()))

    def matches_filter(self, book_row, *, status_filter="all", shelf_id=None):
        key = str(book_row.get("libid") or book_row.get("id") or "")
        if status_filter != "all":
            it = self._items.get(key)
            if status_filter == "unread":
                if it is not None and it.status == "read":
                    return False
            elif it is None or it.status != status_filter:
                return False
        if shelf_id is not None and shelf_id not in self._shelves_by_id.get(key, set()):
            return False
        return True

    def compute_series_progress(self, book_rows):
        total = len(book_rows)
        read_cnt = 0
        marked_cnt = 0
        for bk in book_rows:
            it = self._items.get(str(bk.get("libid") or bk.get("id") or ""))
            if it is not None:
                marked_cnt += 1
                if it.status == "read":
                    read_cnt += 1
        return read_cnt, marked_cnt, total

    def export_json(self, path: str) -> dict[str, int]:
        self.exported_json.append(path)
        return {"items": 3, "shelves": 2}

    def import_json(self, path: str, *, mode: str = "merge") -> dict[str, int]:
        self.imported_json.append((path, mode))
        return {"items": 5, "shelves": 1}

    def export_csv(self, path: str, *, metadata_resolver) -> int:
        self.exported_csv_meta = metadata_resolver(["inpx:101", "inpx:202", "local:abc"])
        return len(self.exported_csv_meta)


class _FakeLibraryIndex:
    def get_books_by_libids(self, libids):
        return {lid: {"title": f"Book {lid}"} for lid in libids}


class TestLibraryModelsAndFormatting(unittest.TestCase):
    def test_models_properties(self) -> None:
        self.assertEqual(LibraryMode.AUTHORS, "authors")
        self.assertFalse(TrackerFilter().is_active)
        self.assertTrue(TrackerFilter(status="read").is_active)
        self.assertTrue(TrackerFilter(shelf_id=1).is_active)
        self.assertTrue(AdvancedSearchQuery().is_empty)
        self.assertFalse(AdvancedSearchQuery(title="Дюна").is_empty)

    def test_format_book_size_and_rating_stars(self) -> None:
        self.assertEqual(format_book_size(None), "—")
        self.assertEqual(format_book_size("bad"), "—")
        self.assertEqual(format_book_size(0), "—")
        self.assertEqual(format_book_size(512), "512 B")
        self.assertEqual(format_book_size(2048), "2 KB")
        self.assertEqual(format_book_size(3 * 1024 * 1024), "3.0 MB")
        self.assertEqual(format_book_size(2 * 1024 * 1024 * 1024), "2.00 GB")

        self.assertEqual(format_rating_stars(0), "☆☆☆☆☆")
        self.assertEqual(format_rating_stars(-2), "☆☆☆☆☆")
        self.assertEqual(format_rating_stars(3), "★★★☆☆")
        self.assertEqual(format_rating_stars(99), "★★★★★")
        self.assertEqual(format_rating_stars("bad"), "☆☆☆☆☆")

    def test_genres_formatting_and_filtering(self) -> None:
        self.assertEqual(format_genres_display("", _dummy_tr), "")
        disp = format_genres_display("sf, fantasy", _dummy_tr)
        self.assertIn(",", disp)

        rows = [
            {"code": "sf_space", "count": 10},
            {"code": "detective", "count": 5},
        ]
        filtered = filter_and_sort_genres(rows, "sf_space", _dummy_tr)
        self.assertEqual(len(filtered), 1)
        self.assertEqual(filtered[0][1], "sf_space")
        self.assertEqual(filtered[0][2], 10)


class TestLibraryServices(unittest.TestCase):
    def test_build_book_tree_model_groups_filters_and_caches_user_state(self) -> None:
        books = [
            {"id": 1, "libid": "1", "author": "Герберт", "series": "Дюна", "title": "Дюна", "serno": "1", "size": 1024},
            {"id": 2, "libid": "2", "author": "Герберт", "series": "Дюна", "title": "Мессия", "serno": "2", "size": 2048},
            # Дубликат libid для проверки кэширования get_item на проход
            {"id": 3, "libid": "1", "author": "Герберт", "series": "", "title": "Дюна (дубль)", "size": 1024},
            {"id": 4, "libid": "4", "author": "", "series": "", "title": "Без автора", "size": 500},
        ]
        state = _FakeUserState(
            items_by_id={
                "1": SimpleNamespace(status="read", progress_pct=100),
                "2": SimpleNamespace(status="reading", progress_pct=45),
            }
        )

        full_vm = build_book_tree_model(
            books,
            user_state=state,
            tracker_filter=TrackerFilter(),
            tr_fn=_dummy_tr,
            total=10,
            truncated=True,
        )
        self.assertEqual(full_vm.shown_count, 4)
        self.assertEqual(full_vm.total_count, 10)
        self.assertTrue(full_vm.truncated)
        self.assertEqual(len(full_vm.authors), 2)
        self.assertEqual(full_vm.authors[1].name, "converter.omnibus_unknown_author")
        dune_series = full_vm.authors[0].series[0]
        self.assertEqual(dune_series.progress.read_count, 1)
        self.assertEqual(dune_series.progress.marked_count, 2)
        self.assertEqual(dune_series.progress.total_count, 2)
        # 4 книги, но libid="1" встретился дважды -> ровно 3 вызова get_item вместо 4
        self.assertEqual(state.get_item_calls, 3)

        # Фильтрация по статусу "reading" должна оставить 1 книгу, но сохранить полный прогресс серии [1 / 2]
        filtered_vm = build_book_tree_model(
            books,
            user_state=state,
            tracker_filter=TrackerFilter(status="reading"),
            tr_fn=_dummy_tr,
            total=10,
            truncated=True,
        )
        self.assertEqual(filtered_vm.shown_count, 1)
        self.assertEqual(filtered_vm.total_count, 1)
        self.assertFalse(filtered_vm.truncated)
        self.assertEqual(filtered_vm.authors[0].series[0].books[0].raw_title, "Мессия")
        self.assertEqual(filtered_vm.authors[0].series[0].progress.read_count, 1)
        self.assertEqual(filtered_vm.authors[0].series[0].progress.total_count, 2)

    def test_build_shelf_membership_list_avoids_nested_n_plus_1(self) -> None:
        shelves = [
            SimpleNamespace(id=1, name="Избранное", color_hex="#112233"),
            SimpleNamespace(id=2, name="Отпуск", color_hex="#445566"),
            SimpleNamespace(id=3, name="Архив", color_hex="#778899"),
        ]
        state = _FakeUserState(
            shelves=shelves,
            shelves_by_id={"1": {1, 2}, "2": {1}},
        )
        memberships = build_shelf_membership_list(state, [{"libid": "1"}, {"libid": "2"}])
        # Ровно 2 вызова (по 1 на книгу), а не 3 * 2 = 6
        self.assertEqual(state.get_shelf_ids_calls, 2)
        self.assertEqual([(m.shelf_id, m.checked) for m in memberships], [(1, True), (2, False), (3, False)])

    def test_build_book_details_html_escapes_html_and_handles_states(self) -> None:
        book = {
            "title": 'Test <script>alert("x")</script>',
            "author": "A & B, C<D>",
            "genres": "sf",
            "series": 'Saga "1"',
            "serno": "2",
            "file": "book1",
            "ext": "fb2",
            "size": 4096,
            "date": "2026-01-01",
            "inp_name": "archive_01",
        }
        loading_html = build_book_details_html(book, None, link_color="#5E9BFF", tr_fn=_dummy_tr)
        self.assertNotIn("<script>", loading_html)
        self.assertIn("&lt;script&gt;", loading_html)
        self.assertIn("library.details_loading", loading_html)
        self.assertIn("archive_01.zip", loading_html)

        loaded_html = build_book_details_html(
            book,
            {"found": True, "path": "/lib/a.zip", "archive_size": 10240, "annotation": "Line 1\n<b>Line 2</b>"},
            link_color="#5E9BFF",
            tr_fn=_dummy_tr,
        )
        self.assertIn("/lib/a.zip", loaded_html)
        self.assertIn("10 KB", loaded_html)
        self.assertIn("&lt;b&gt;Line 2&lt;/b&gt;", loaded_html)

    def test_atomic_copy_sqlite_file_copies_safely_and_cleans_temp_on_failure(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            src = os.path.join(td, "user_state.db")
            dst = os.path.join(td, "nested", "user_state_copy.db")
            with open(src, "wb") as fh:
                fh.write(b"SQLITE_DATA")

            self.assertTrue(atomic_copy_sqlite_file(src, dst))
            with open(dst, "rb") as fh:
                self.assertEqual(fh.read(), b"SQLITE_DATA")

            # Повторный вызов не перезаписывает существующий файл
            with open(src, "wb") as fh:
                fh.write(b"UPDATED")
            self.assertFalse(atomic_copy_sqlite_file(src, dst))
            with open(dst, "rb") as fh:
                self.assertEqual(fh.read(), b"SQLITE_DATA")

            # При сбое atomic_replace временный файл удаляется
            dst_fail = os.path.join(td, "fail", "state.db")
            with patch("core.library_services.atomic_replace", side_effect=OSError("disk full")):
                with self.assertRaises(OSError):
                    atomic_copy_sqlite_file(src, dst_fail)
            leftovers = [f for f in os.listdir(os.path.join(td, "fail")) if f.endswith(".tmp")]
            self.assertEqual(leftovers, [])

    def test_library_backup_service_json_and_csv(self) -> None:
        state = _FakeUserState()
        index = _FakeLibraryIndex()
        svc = LibraryBackupService(lambda: state, lambda: index)

        self.assertEqual(svc.export_json("/tmp/out.json"), BackupStats(items=3, shelves=2))
        self.assertEqual(svc.import_json("/tmp/in.json", mode="overwrite"), BackupStats(items=5, shelves=1))
        self.assertEqual(state.imported_json, [("/tmp/in.json", "overwrite")])

        csv_count = svc.export_csv("/tmp/out.csv")
        self.assertEqual(csv_count, 2)
        self.assertEqual(
            state.exported_csv_meta,
            {"inpx:101": {"title": "Book 101"}, "inpx:202": {"title": "Book 202"}},
        )


if __name__ == "__main__":
    unittest.main()
