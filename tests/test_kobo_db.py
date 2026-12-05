"""Unit tests for native KoboReader.sqlite driver (core/kobo_db.py)."""

from __future__ import annotations

import os
import sqlite3
import tempfile
import unittest
import zipfile

from core.device_sync import sync_folder_to_mounted_device
from core.kobo_db import (
    compute_kobo_content_id,
    extract_book_metadata_for_kobo,
    find_kobo_sqlite_path,
    sync_kobo_database,
)


def _create_minimal_kobo_db(db_path: str) -> None:
    os.makedirs(os.path.dirname(db_path), exist_ok=True)
    conn = sqlite3.connect(db_path)
    try:
        conn.executescript(
            """
            CREATE TABLE content (
                ContentID TEXT PRIMARY KEY,
                ContentType TEXT,
                MimeType TEXT,
                BookID TEXT,
                BookTitle TEXT,
                Title TEXT,
                Attribution TEXT,
                Series TEXT,
                SeriesNumber TEXT,
                SeriesID TEXT,
                ReadStatus INTEGER DEFAULT 0,
                DateCreated TEXT,
                DateLastRead TEXT
            );
            CREATE TABLE Shelf (
                CreationDate TEXT,
                Id TEXT PRIMARY KEY,
                InternalName TEXT,
                LastModified TEXT,
                Name TEXT,
                Type TEXT,
                _IsDeleted TEXT,
                _IsVisible TEXT,
                _IsSynced TEXT,
                _SyncTime TEXT,
                LastAccessed TEXT
            );
            CREATE TABLE ShelfContent (
                ShelfName TEXT,
                ContentId TEXT,
                DateModified TEXT,
                _IsDeleted TEXT,
                _IsSynced TEXT,
                PRIMARY KEY (ShelfName, ContentId)
            );
            """
        )
        conn.commit()
    finally:
        conn.close()


def _create_minimal_epub(
    path: str,
    *,
    title: str,
    author: str,
    series: str = "",
    series_idx: str = "",
    genre: str = "",
) -> None:
    series_xml = ""
    if series:
        series_xml += f'<meta name="calibre:series" content="{series}"/>'
    if series_idx:
        series_xml += f'<meta name="calibre:series_index" content="{series_idx}"/>'
    genre_xml = f"<dc:subject>{genre}</dc:subject>" if genre else ""
    opf = (
        '<?xml version="1.0" encoding="utf-8"?>'
        '<package xmlns="http://www.idpf.org/2007/opf" version="2.0">'
        '<metadata xmlns:dc="http://purl.org/dc/elements/1.1/">'
        f"<dc:title>{title}</dc:title>"
        f"<dc:creator>{author}</dc:creator>"
        f"{genre_xml}"
        f"{series_xml}"
        "</metadata>"
        "<manifest/><spine/>"
        "</package>"
    )
    container = (
        '<?xml version="1.0"?>'
        '<container version="1.0" xmlns="urn:oasis:names:tc:opendocument:xmlns:container">'
        "<rootfiles>"
        '<rootfile full-path="OEBPS/content.opf" media-type="application/oebps-package+xml"/>'
        "</rootfiles></container>"
    )
    with zipfile.ZipFile(path, "w") as zf:
        zf.writestr("META-INF/container.xml", container)
        zf.writestr("OEBPS/content.opf", opf)


class TestKoboDbDriver(unittest.TestCase):
    def test_find_kobo_db_and_first_plug_series_and_shelves(self):
        with tempfile.TemporaryDirectory() as tmp:
            kobo_root = os.path.join(tmp, "KOBOeReader")
            db_path = os.path.join(kobo_root, ".kobo", "KoboReader.sqlite")
            _create_minimal_kobo_db(db_path)

            src_dir = os.path.join(tmp, "out")
            os.makedirs(src_dir, exist_ok=True)
            book_src = os.path.join(src_dir, "Dune.kepub.epub")
            _create_minimal_epub(book_src, title="Dune", author="Frank Herbert")

            target_books = os.path.join(kobo_root, "Books")
            os.makedirs(target_books, exist_ok=True)
            found_root, found_db = find_kobo_sqlite_path(target_books)
            self.assertEqual(found_root, os.path.abspath(kobo_root))
            self.assertEqual(found_db, os.path.abspath(db_path))

            sync_res = sync_folder_to_mounted_device(
                src_dir,
                target_books,
                kobo_db_enabled=True,
                kobo_shelf_mode="series_and_genre",
                kobo_write_series_first_plug=True,
                book_metadata_map={
                    "Dune.kepub.epub": {
                        "title": "Dune",
                        "author": "Frank Herbert",
                        "series": "Dune Chronicles",
                        "series_index": "1",
                        "genres": ["sf_space"],
                    }
                },
            )
            self.assertEqual(len(sync_res["copied"]), 1)
            kobo_info = sync_res["kobo_db"]
            self.assertIsNotNone(kobo_info)
            self.assertTrue(kobo_info["applied"])
            self.assertEqual(kobo_info["inserted_stubs"], 1)
            self.assertGreaterEqual(len(kobo_info["shelves_created"]), 2)
            self.assertGreaterEqual(kobo_info["shelf_links"], 2)
            self.assertTrue(os.path.isfile(db_path + ".fbc.bak"))

            dst_book = os.path.join(target_books, "Dune.kepub.epub")
            cid = compute_kobo_content_id(kobo_root, dst_book)
            self.assertEqual(cid, "file:///mnt/onboard/Books/Dune.kepub.epub")

            conn = sqlite3.connect(db_path)
            try:
                row = conn.execute(
                    "SELECT Title, Attribution, Series, SeriesNumber, SeriesID FROM content WHERE ContentID = ?",
                    (cid,),
                ).fetchone()
                self.assertEqual(row, ("Dune", "Frank Herbert", "Dune Chronicles", "1", "Dune Chronicles"))
                shelves = {r[0] for r in conn.execute("SELECT Name FROM Shelf WHERE _IsDeleted = 'false'").fetchall()}
                self.assertIn("Dune Chronicles", shelves)
                self.assertGreaterEqual(len(shelves), 2)
            finally:
                conn.close()

    def test_existing_kobo_row_updated_and_opf_fallback(self):
        with tempfile.TemporaryDirectory() as tmp:
            kobo_root = os.path.join(tmp, "KOBO")
            db_path = os.path.join(kobo_root, ".kobo", "KoboReader.sqlite")
            _create_minimal_kobo_db(db_path)

            book_path = os.path.join(kobo_root, "Foundation.epub")
            _create_minimal_epub(
                book_path,
                title="Foundation",
                author="Isaac Asimov",
                series="Foundation Saga",
                series_idx="2",
                genre="Science Fiction",
            )
            cid = compute_kobo_content_id(kobo_root, book_path)

            conn = sqlite3.connect(db_path)
            try:
                conn.execute(
                    "INSERT INTO content (ContentID, ContentType, Title) VALUES (?, '6', 'Foundation')",
                    (cid,),
                )
                conn.commit()
            finally:
                conn.close()

            extracted = extract_book_metadata_for_kobo(book_path)
            self.assertEqual(extracted["series"], "Foundation Saga")
            self.assertEqual(extracted["series_index"], "2")
            self.assertIn("science fiction", [g.lower() for g in extracted["genres"]])

            res = sync_kobo_database(
                kobo_root,
                [book_path],
                shelf_mode="series",
                write_series_first_plug=True,
            )
            self.assertTrue(res["applied"])
            self.assertEqual(res["updated_books"], 1)
            self.assertEqual(res["inserted_stubs"], 0)
            self.assertEqual(res["shelves_created"], ["Foundation Saga"])

            conn = sqlite3.connect(db_path)
            try:
                row = conn.execute(
                    "SELECT Series, SeriesNumber FROM content WHERE ContentID = ?",
                    (cid,),
                ).fetchone()
                self.assertEqual(row, ("Foundation Saga", "2"))
            finally:
                conn.close()

    def test_non_kobo_folder_returns_empty_tuple(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(find_kobo_sqlite_path(tmp), ("", ""))


if __name__ == "__main__":
    unittest.main()
