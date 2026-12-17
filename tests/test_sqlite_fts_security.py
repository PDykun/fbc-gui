"""Регрессионные тесты ограничения токенов FTS5 и фолбэка на LIKE (F-39)."""

from __future__ import annotations

import os
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from core.inpx_library import InpxLibraryIndex
from core.online_libraries.models import RemoteBook
from core.online_libraries.storage import OnlineLibraryCatalogIndex
from core.sqlite_utils import MAX_FTS_TOKENS, build_fts_match_expr


class TestSqliteFtsSecurity(unittest.TestCase):
    """F-39: ограничение числа токенов FTS5 и безопасный fallback на LIKE при OperationalError."""

    def test_build_fts_match_expr_caps_excessive_tokens(self) -> None:
        huge_query = " ".join(f"word{i}" for i in range(600))
        expr = build_fts_match_expr(huge_query)
        parts = [p for p in expr.split(" AND ") if p]
        self.assertEqual(len(parts), MAX_FTS_TOKENS)

    def test_online_library_storage_falls_back_to_like_on_fts_operational_error(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db_path = os.path.join(tmp, "cache.sqlite")
            store = OnlineLibraryCatalogIndex(db_path)
            store.upsert_books(
                "src1",
                [
                    RemoteBook(
                        source_id="src1",
                        remote_id="b1",
                        title="Dune Messiah",
                        authors=("Frank Herbert",),
                    )
                ],
            )
            with patch(
                "core.online_libraries.catalog_search._build_fts_match_expr",
                return_value='INVALID FTS5 SYNTAX """ (( NEAR/0',
            ):
                res = store.search("src1", query="Dune")
                self.assertEqual(res["total"], 1)
                self.assertEqual(res["items"][0].title, "Dune Messiah")

                res_all = store.search_across_sources_with_rowids(["src1"], query="Dune")
                self.assertEqual(res_all["total"], 1)
                self.assertEqual(res_all["items"][0][1].title, "Dune Messiah")

    def test_inpx_library_search_falls_back_to_like_on_fts_operational_error(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db_path = os.path.join(tmp, "inpx.sqlite")
            conn = sqlite3.connect(db_path)
            conn.execute("CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT)")
            conn.execute("INSERT INTO meta (key, value) VALUES ('has_fts5', '1')")
            conn.execute(
                "CREATE TABLE books ("
                "id INTEGER PRIMARY KEY, author TEXT NOT NULL, author_low TEXT NOT NULL, "
                "title TEXT NOT NULL, title_low TEXT NOT NULL, series TEXT NOT NULL, "
                "series_low TEXT NOT NULL, serno TEXT NOT NULL, serno_num INTEGER NOT NULL, "
                "genres TEXT NOT NULL, lang TEXT NOT NULL, size INTEGER NOT NULL, "
                "librate INTEGER NOT NULL, file TEXT NOT NULL, ext TEXT NOT NULL, "
                "folder TEXT NOT NULL, inp_name TEXT NOT NULL, deleted INTEGER NOT NULL, "
                "date TEXT NOT NULL, libid TEXT NOT NULL DEFAULT '')"
            )
            conn.execute(
                "CREATE VIRTUAL TABLE books_fts USING fts5("
                "author, title, series, content='books', content_rowid='id')"
            )
            conn.execute(
                "INSERT INTO books (id, author, author_low, title, title_low, series, series_low, "
                "serno, serno_num, genres, lang, size, librate, file, ext, folder, inp_name, deleted, date, libid) "
                "VALUES (1, 'Stanislaw Lem', 'stanislaw lem', 'Solaris', 'solaris', '', '', "
                "'', 0, 'sf', 'ru', 1024, 5, '1', 'fb2', 'f.zip', 'f.inp', 0, '2020-01-01', '100')"
            )
            conn.execute(
                "INSERT INTO books_fts(rowid, author, title, series) "
                "VALUES (1, 'Stanislaw Lem', 'Solaris', '')"
            )
            conn.commit()
            conn.close()

            lib = InpxLibraryIndex(db_path)
            try:
                with patch("core.sqlite_utils.build_fts_match_expr", return_value='INVALID """ (( NEAR/0'):
                    res = lib.search_advanced(title="Solaris")
                    self.assertEqual(res["total"], 1)
                    self.assertEqual(res["items"][0]["title"], "Solaris")

                    res2 = lib.search("Solaris")
                    self.assertEqual(res2["total"], 1)
                    self.assertEqual(res2["items"][0]["title"], "Solaris")
            finally:
                lib.close()


if __name__ == "__main__":
    unittest.main()
