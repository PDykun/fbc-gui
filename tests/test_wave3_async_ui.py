"""Регрессионные тесты Волны 3 (PR 3.1 — F-33): вынос синхронного I/O и SQLite из UI-потока."""

from __future__ import annotations

import os
import tempfile
import unittest
from types import SimpleNamespace
from unittest import mock

from core.fb2.converter import find_existing_conversion_output
from ui.controllers.lan_server_controller import LanServerController
from ui.controllers.library_controller import LibraryController
from ui.controllers.library_tree_view import _ROLE_ENTITY
from ui.controllers.preview_controller import PreviewController


class _DummySignalObj:
    def __init__(self, text=""):
        self._text = text

    def text(self):
        return self._text

    def setText(self, val):
        self._text = val


class _DummyCombo:
    def __init__(self, data="all"):
        self._data = data

    def currentData(self):
        return self._data


class _DummyCheck:
    def __init__(self, checked=True):
        self._checked = checked

    def isChecked(self):
        return self._checked


class _DummyItem:
    def __init__(self, payload):
        self._payload = payload

    def data(self, role):
        return self._payload if role == _ROLE_ENTITY else None


class _FakeLibraryHost(LibraryController):
    def __init__(self, db_path, inpx_path, mode="authors", lang="all"):
        self.app_settings = {"library_inpx_path": inpx_path}
        self._db_path = db_path
        self._mode = mode
        self.lib_entity_list = object()
        self.lib_lang_combo = _DummyCombo(lang)
        self.chk_lib_hide_deleted = _DummyCheck(True)
        self.lib_left_filter_edit = _DummySignalObj("")
        self.lbl_lib_results_info = _DummySignalObj("")
        self._lib_alpha_prefix = "*"
        self.bg_calls = []
        self.applied_left = []
        self.populated_books = []

        self._fake_index = SimpleNamespace(
            list_authors=mock.Mock(return_value=[("author_1", "Автор 1", 3)]),
            list_series=mock.Mock(return_value=[("series_1", "Серия 1", 2)]),
            list_genres=mock.Mock(return_value=[("sf", "Фантастика", 5)]),
            get_books_by_author=mock.Mock(return_value=[{"id": 1, "title": "Книга A"}]),
            get_books_by_series=mock.Mock(return_value=[{"id": 2, "title": "Книга S"}]),
            get_books_by_genre=mock.Mock(
                return_value={"items": [{"id": 3, "title": "Книга G"}], "total": 1, "truncated": False}
            ),
        )

    def _get_library_db_path(self):
        return self._db_path

    def _get_library_index(self):
        return self._fake_index

    def _get_library_mode(self):
        return self._mode

    def _run_library_bg_query(self, req_attr, task_fn, on_done):
        self.bg_calls.append((req_attr, task_fn, on_done))

    def _apply_library_left_rows(self, mode, rows, filter_txt):
        self.applied_left.append((mode, rows, filter_txt))

    def _populate_library_book_tree(self, books, total=0, truncated=False, **_kw):
        self.populated_books.append((books, total, truncated))

    def _clear_library_views(self):
        pass

    def _clear_library_book_tree(self):
        pass

    def _clear_library_details(self):
        pass


class TestLibraryAsyncQueries(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.db_path = os.path.join(self._tmp.name, "library_cache.sqlite")
        self.inpx_path = os.path.join(self._tmp.name, "lib.inpx")
        with open(self.db_path, "wb") as f:
            f.write(b"sqlite")
        with open(self.inpx_path, "wb") as f:
            f.write(b"inpx")

    def tearDown(self):
        self._tmp.cleanup()

    def test_reload_left_list_uses_bg_query_even_for_lang_all(self):
        host = _FakeLibraryHost(self.db_path, self.inpx_path, mode="authors", lang="all")
        host._reload_library_left_list()

        # Не должно вызывать SQLite синхронно до исполнения фоновой задачи
        self.assertEqual(len(host.bg_calls), 1)
        self.assertEqual(host.bg_calls[0][0], "_lib_left_req_id")
        host._fake_index.list_authors.assert_not_called()

        # Исполняем фоновую задачу и колбэк
        _attr, task_fn, on_done = host.bg_calls[0]
        rows = task_fn()
        on_done(rows, None)
        host._fake_index.list_authors.assert_called_once()
        self.assertEqual(len(host.applied_left), 1)
        self.assertEqual(host.applied_left[0][0], "authors")

    def test_entity_selected_author_and_series_use_bg_query(self):
        host = _FakeLibraryHost(self.db_path, self.inpx_path, mode="authors", lang="all")

        host.on_library_entity_selected(_DummyItem(("author", "author_1", "Автор 1")))
        self.assertEqual(len(host.bg_calls), 1)
        self.assertEqual(host.bg_calls[0][0], "_lib_books_req_id")
        host._fake_index.get_books_by_author.assert_not_called()
        books = host.bg_calls[0][1]()
        host.bg_calls[0][2](books, None)
        host._fake_index.get_books_by_author.assert_called_once()
        self.assertEqual(len(host.populated_books), 1)
        self.assertEqual(host.populated_books[0][1], 1)

        host.on_library_entity_selected(_DummyItem(("series", "series_1", "Серия 1")))
        self.assertEqual(len(host.bg_calls), 2)
        self.assertEqual(host.bg_calls[1][0], "_lib_books_req_id")
        host._fake_index.get_books_by_series.assert_not_called()
        books_s = host.bg_calls[1][1]()
        host.bg_calls[1][2](books_s, None)
        host._fake_index.get_books_by_series.assert_called_once()
        self.assertEqual(len(host.populated_books), 2)


class TestLanSnapshotScandirCache(unittest.TestCase):
    def test_find_existing_conversion_output_uses_scandir_cache_once_per_dir(self):
        with tempfile.TemporaryDirectory() as tmp:
            for name in ("Book One.epub", "Book Two.epub", "Book Three.kepub.epub"):
                with open(os.path.join(tmp, name), "wb") as f:
                    f.write(b"data")

            cache: dict = {}
            real_scandir = os.scandir
            with mock.patch("core.fb2.converter.os.scandir", side_effect=real_scandir) as m_scandir:
                r1 = find_existing_conversion_output(tmp, "Book One.epub", dir_entries_cache=cache)
                r2 = find_existing_conversion_output(tmp, "Book Two.epub", dir_entries_cache=cache)
                r3 = find_existing_conversion_output(tmp, "Book Three.kepub.epub", dir_entries_cache=cache)

            self.assertIsNotNone(r1)
            self.assertIsNotNone(r2)
            self.assertIsNotNone(r3)
            self.assertEqual(m_scandir.call_count, 1)

    def test_build_lan_queue_snapshot_scans_dest_dir_once(self):
        with tempfile.TemporaryDirectory() as tmp:
            out_dir = os.path.join(tmp, "out")
            os.makedirs(out_dir)
            src1 = os.path.join(tmp, "book1.fb2")
            src2 = os.path.join(tmp, "book2.fb2")
            for p in (src1, src2):
                with open(p, "wb") as f:
                    f.write(b"<FictionBook/>")
            with open(os.path.join(out_dir, "Alpha.epub"), "wb") as f:
                f.write(b"epub")
            with open(os.path.join(out_dir, "Beta.epub"), "wb") as f:
                f.write(b"epub")

            class _Host(LanServerController):
                pass

            host = _Host()
            host.app_settings = {
                "output_format": "epub",
                "save_mode": "custom",
                "custom_output_dir": out_dir,
                "author_folders": "false",
                "series_folders": "false",
            }
            host.files_data = {
                "id1": {"path": src1, "meta": {"title": "Alpha", "last": "A"}, "orig_ext": ".fb2"},
                "id2": {"path": src2, "meta": {"title": "Beta", "last": "B"}, "orig_ext": ".fb2"},
            }

            real_scandir = os.scandir
            with mock.patch("core.fb2.converter.os.scandir", side_effect=real_scandir) as m_scandir:
                books, ready_books = host._build_lan_queue_snapshot()

            self.assertEqual(len(books), 2)
            self.assertEqual(ready_books, 2)
            self.assertEqual(m_scandir.call_count, 1)
            self.assertTrue(books[0].ready_paths[0].endswith("Alpha.epub"))
            self.assertTrue(books[1].ready_paths[0].endswith("Beta.epub"))


class TestOpenInBrowserAsyncPreview(unittest.TestCase):
    def test_open_in_browser_cache_miss_dispatches_async_preview_worker(self):
        class _Host(PreviewController):
            pass

        book_data = {"path": "/tmp/book.fb2", "meta": {"title": "Book"}}
        host = _Host()
        host.preview_source_mode = "book"
        host._book_preview_cache = None
        host._pending_browser_preview_key = None
        host.save_visual_css = mock.Mock()
        host._get_selected_book_data = lambda: book_data
        host._start_async_book_preview_load = mock.Mock()
        host._write_and_open_browser_preview = mock.Mock()

        expected_key = host._compute_book_preview_cache_key(book_data)
        host.open_in_browser()

        host._start_async_book_preview_load.assert_called_once_with(book_data, expected_key)
        host._write_and_open_browser_preview.assert_not_called()
        self.assertEqual(host._pending_browser_preview_key, expected_key)

    def test_open_in_browser_cache_hit_opens_directly(self):
        class _Host(PreviewController):
            pass

        book_data = {"path": "/tmp/book.fb2", "meta": {"title": "Book"}}
        host = _Host()
        host.preview_source_mode = "book"
        key = host._compute_book_preview_cache_key(book_data)
        host._book_preview_cache = (key, {"title": "Book"})
        host.save_visual_css = mock.Mock()
        host._get_selected_book_data = lambda: book_data
        host._start_async_book_preview_load = mock.Mock()
        host._write_and_open_browser_preview = mock.Mock()

        host.open_in_browser()

        host._start_async_book_preview_load.assert_not_called()
        host._write_and_open_browser_preview.assert_called_once_with()


if __name__ == "__main__":
    unittest.main()
