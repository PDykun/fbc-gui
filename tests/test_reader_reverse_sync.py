"""Тесты Фазы 1 обратной синхронизации с ридеров (user_state v2, Kobo read-only, 3-tier matcher, UI)."""

from __future__ import annotations

import json
import os
import sqlite3
import tempfile
import unittest
from types import SimpleNamespace

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from core.kobo_db import sync_kobo_database
from core.reader_catalog import resolve_reader_capabilities
from core.reader_sync import (
    DeviceHighlightRecord,
    DeviceReadingRecord,
    DeviceSyncSnapshot,
    apply_reverse_sync_plan,
    build_combined_reverse_sync_plan,
    build_reverse_sync_plan,
    parse_kindle_clippings_text,
    parse_lua_table,
    read_folder_reading_state,
    read_kindle_clippings,
    read_kindle_clippings_from_mtp,
    read_kobo_reading_state,
    read_koreader_sdr_state,
)
from core.user_state import (
    USER_STATE_BACKUP_VERSION,
    USER_STATE_SCHEMA_VERSION,
    BookHighlight,
    UserStateStore,
    compute_target_status_and_progress,
    make_fallback_fp,
)


def _create_kobo_sqlite(kobo_root: str) -> str:
    kobo_dir = os.path.join(kobo_root, ".kobo")
    os.makedirs(kobo_dir, exist_ok=True)
    db_path = os.path.join(kobo_dir, "KoboReader.sqlite")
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
                DateCreated TEXT,
                DateLastRead TEXT,
                ___SyncTime TEXT,
                ___UserID TEXT,
                ___FileSize INTEGER,
                ___PercentRead INTEGER,
                IsDownloaded TEXT,
                ReadStatus INTEGER,
                Hidden TEXT
            );
            CREATE TABLE Shelf (
                CreationDate TEXT,
                Id TEXT,
                InternalName TEXT,
                LastModified TEXT,
                Name TEXT,
                Type TEXT,
                _IsDeleted TEXT,
                _IsVisible TEXT,
                _IsSynced TEXT,
                _SyncTime TEXT
            );
            CREATE TABLE ShelfContent (
                ShelfName TEXT,
                ContentId TEXT,
                DateModified TEXT,
                _IsDeleted TEXT,
                _IsSynced TEXT
            );
            CREATE TABLE Bookmark (
                BookmarkID TEXT PRIMARY KEY,
                VolumeID TEXT,
                ContentID TEXT,
                StartContainerPath TEXT,
                Text TEXT,
                Annotation TEXT,
                ChapterProgress REAL,
                DateCreated TEXT,
                DateModified TEXT,
                Hidden TEXT,
                Type TEXT,
                Color INTEGER
            );
            """
        )
        conn.commit()
    finally:
        conn.close()
    return db_path


class TestUserStateV2MigrationAndHighlights(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.db_path = os.path.join(self._tmp.name, "user_state.db")

    def tearDown(self):
        self._tmp.cleanup()

    def test_v1_to_v2_migration_preserves_data(self):
        # Создаём подлинную v1 БД вручную
        conn = sqlite3.connect(self.db_path)
        conn.executescript(
            """
            CREATE TABLE reading_items (
                book_key TEXT PRIMARY KEY,
                fallback_fp TEXT,
                status TEXT NOT NULL,
                rating INTEGER,
                progress_pct INTEGER NOT NULL DEFAULT 0,
                started_at TEXT,
                finished_at TEXT,
                user_note TEXT DEFAULT '',
                source_device TEXT,
                updated_at TEXT NOT NULL
            );
            CREATE TABLE shelves (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL UNIQUE,
                color_hex TEXT DEFAULT '#4A90E2',
                sort_order INTEGER NOT NULL DEFAULT 0
            );
            CREATE TABLE book_shelves (
                book_key TEXT NOT NULL,
                shelf_id INTEGER NOT NULL REFERENCES shelves(id) ON DELETE CASCADE,
                PRIMARY KEY (book_key, shelf_id)
            );
            INSERT INTO reading_items (book_key, fallback_fp, status, progress_pct, updated_at)
            VALUES ('inpx:101', 'fp:abc', 'reading', 35, '2026-01-01T10:00:00Z');
            PRAGMA user_version = 1;
            """
        )
        conn.commit()
        conn.close()

        with UserStateStore(self.db_path) as store:
            self.assertEqual(store.get_schema_version(), USER_STATE_SCHEMA_VERSION)
            self.assertEqual(store.get_schema_version(), 2)
            item = store.get_item("inpx:101")
            self.assertIsNotNone(item)
            self.assertEqual(item.progress_pct, 35)

            # Проверяем, что таблицы v2 работают
            ins, upd = store.upsert_highlights(
                [
                    BookHighlight(
                        id=None,
                        book_key="inpx:101",
                        source_device="kobo:clara",
                        external_uid="bm-1",
                        kind="highlight",
                        quote_text="Первая цитата",
                        note_text="Моя заметка",
                        progress_pct=42,
                    )
                ]
            )
            self.assertEqual((ins, upd), (1, 0))
            self.assertEqual(store.count_highlights("inpx:101"), 1)

    def test_highlights_idempotent_upsert_delete_and_migrate_key(self):
        with UserStateStore(self.db_path) as store:
            old_key = "fp:deadbeef00001111"
            new_key = "inpx:555"
            store.set_status(old_key, "reading", progress_pct=50)
            sh = store.create_shelf("Favorites")
            store.set_book_shelf(old_key, sh.id, True)
            store.link_device_book("kobo", "file:///mnt/onboard/book.kepub.epub", old_key, confidence="filename")

            ins1, upd1 = store.upsert_highlights(
                [
                    BookHighlight(
                        id=None,
                        book_key=old_key,
                        source_device="kobo:test",
                        external_uid="uid-1",
                        kind="highlight",
                        quote_text="Цитата 1",
                        note_text="",
                    )
                ]
            )
            self.assertEqual((ins1, upd1), (1, 0))

            # Повторный upsert с тем же контентом ничего не меняет
            ins2, upd2 = store.upsert_highlights(
                [
                    BookHighlight(
                        id=None,
                        book_key=old_key,
                        source_device="kobo:test",
                        external_uid="uid-1",
                        kind="highlight",
                        quote_text="Цитата 1",
                        note_text="",
                    )
                ]
            )
            self.assertEqual((ins2, upd2), (0, 0))

            # Обновление заметки
            ins3, upd3 = store.upsert_highlights(
                [
                    BookHighlight(
                        id=None,
                        book_key=old_key,
                        source_device="kobo:test",
                        external_uid="uid-1",
                        kind="highlight",
                        quote_text="Цитата 1",
                        note_text="Добавил комментарий",
                    )
                ]
            )
            self.assertEqual((ins3, upd3), (0, 1))

            # Миграция ключа переносит статус, полку, цитату и привязку ридера
            migrated = store.migrate_book_key(old_key, new_key)
            self.assertTrue(migrated)
            self.assertIsNone(store.get_item(old_key))
            self.assertIsNotNone(store.get_item(new_key))
            self.assertEqual(store.count_highlights(old_key), 0)
            self.assertEqual(store.count_highlights(new_key), 1)
            link = store.get_device_book_link("kobo", "file:///mnt/onboard/book.kepub.epub")
            self.assertIsNotNone(link)
            self.assertEqual(link.book_key, new_key)

            # Мягкое удаление цитаты
            hls = store.get_highlights(new_key)
            self.assertEqual(len(hls), 1)
            self.assertTrue(store.delete_highlight(hls[0].id))
            self.assertEqual(store.count_highlights(new_key), 0)

    def test_json_backup_v2_and_v1_compat(self):
        with UserStateStore(self.db_path) as store:
            store.set_status("inpx:42", "read", progress_pct=100)
            store.upsert_highlights(
                [
                    BookHighlight(
                        id=None,
                        book_key="inpx:42",
                        source_device="kobo:clara",
                        external_uid="bm-42",
                        kind="highlight",
                        quote_text="Ответ на главный вопрос — 42",
                    )
                ]
            )
            store.link_device_book("kobo", "file:///mnt/onboard/42.kepub.epub", "inpx:42")
            payload = store.export_to_dict()
            self.assertEqual(payload["backup_version"], USER_STATE_BACKUP_VERSION)
            self.assertEqual(len(payload["book_highlights"]), 1)
            self.assertEqual(len(payload["device_book_links"]), 1)

        db2 = os.path.join(self._tmp.name, "restored.db")
        with UserStateStore(db2) as store2:
            stats = store2.import_from_dict(payload, mode="overwrite")
            self.assertEqual(stats["highlights"], 1)
            self.assertEqual(store2.count_highlights("inpx:42"), 1)
            self.assertIsNotNone(store2.get_device_book_link("kobo", "file:///mnt/onboard/42.kepub.epub"))

            # Совместимость с v1 бэкапом (без book_highlights / device_book_links)
            v1_payload = {
                "backup_version": 1,
                "reading_items": [
                    {
                        "book_key": "inpx:99",
                        "status": "want",
                        "progress_pct": 0,
                        "updated_at": "2026-02-01T00:00:00Z",
                    }
                ],
                "shelves": [],
                "book_shelves": [],
            }
            stats_v1 = store2.import_from_dict(v1_payload, mode="merge")
            self.assertEqual(stats_v1["items"], 1)
            self.assertIsNotNone(store2.get_item("inpx:99"))

    def test_conflict_policies(self):
        with UserStateStore(self.db_path) as store:
            item = store.set_status("inpx:1", "reading", progress_pct=60, now_iso="2026-05-01T12:00:00Z")

            # newest: более старое устройство не перезаписывает
            st, pct, ch, _reason = compute_target_status_and_progress(
                item,
                progress_pct=30,
                status_hint="reading",
                device_updated_at="2026-04-01T12:00:00Z",
                conflict_policy="newest",
            )
            self.assertFalse(ch)
            self.assertEqual((st, pct), ("reading", 60))

            # max: не понижает прогресс
            st, pct, ch, _reason = compute_target_status_and_progress(
                item,
                progress_pct=40,
                status_hint="reading",
                device_updated_at="2026-06-01T12:00:00Z",
                conflict_policy="max",
            )
            self.assertFalse(ch)
            self.assertEqual(pct, 60)

            # device: всегда побеждает устройство
            st, pct, ch, _reason = compute_target_status_and_progress(
                item,
                progress_pct=100,
                status_hint="read",
                device_updated_at="2026-04-01T12:00:00Z",
                conflict_policy="device",
            )
            self.assertTrue(ch)
            self.assertEqual((st, pct), ("read", 100))


class TestKoboReaderAndMatcher(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.kobo_root = os.path.join(self._tmp.name, "KOBOeReader")
        self.books_dir = os.path.join(self.kobo_root, "Books")
        os.makedirs(self.books_dir, exist_ok=True)
        self.kobo_db = _create_kobo_sqlite(self.kobo_root)
        self.user_db = os.path.join(self._tmp.name, "user_state.db")

    def tearDown(self):
        try:
            os.chmod(self.kobo_db, 0o644)
        except OSError:
            pass
        self._tmp.cleanup()

    def test_read_kobo_reading_state_readonly(self):
        conn = sqlite3.connect(self.kobo_db)
        conn.execute(
            """
            INSERT INTO content (ContentID, ContentType, Title, Attribution, ReadStatus, ___PercentRead, DateLastRead, Hidden)
            VALUES
                ('file:///mnt/onboard/Books/Dune.kepub.epub', '6', 'Dune', 'Frank Herbert', 1, 45, '2026-06-10T18:30:00Z', 'false'),
                ('file:///mnt/onboard/Books/Foundation.kepub.epub', '6', 'Foundation', 'Isaac Asimov', 2, 100, '2026-06-09T10:00:00Z', 'false'),
                ('file:///mnt/onboard/Books/Unread.kepub.epub', '6', 'Unread', 'Nobody', 0, 0, NULL, 'false'),
                ('file:///mnt/onboard/Books/Hidden.kepub.epub', '6', 'Hidden', 'Ghost', 2, 100, '2026-06-09T10:00:00Z', 'true')
            """
        )
        conn.execute(
            """
            INSERT INTO Bookmark (BookmarkID, VolumeID, ContentID, StartContainerPath, Text, Annotation, ChapterProgress, DateCreated, DateModified, Hidden, Type, Color)
            VALUES
                ('bm-1', 'file:///mnt/onboard/Books/Dune.kepub.epub', 'ch1.xhtml#p1', 'span#kobo.1.1', 'Fear is the mind-killer.', 'Classic quote', 0.25, '2026-06-10T18:00:00Z', '2026-06-10T18:01:00Z', 'false', 'highlight', 0),
                ('bm-hidden', 'file:///mnt/onboard/Books/Dune.kepub.epub', 'ch1.xhtml#p2', 'span#kobo.1.2', 'Deleted', '', 0.3, '2026-06-10T18:00:00Z', '2026-06-10T18:01:00Z', 'true', 'highlight', 0)
            """
        )
        conn.commit()
        conn.close()

        # Делаем файл БД строго read-only, чтобы подтвердить отсутствие записи
        os.chmod(self.kobo_db, 0o444)

        snap = read_kobo_reading_state(self.books_dir, device_name="Kobo Clara")
        self.assertEqual(snap.device_family, "kobo")
        self.assertEqual(len(snap.records), 2)
        self.assertEqual(len(snap.highlights), 1)

        by_title = {r.title: r for r in snap.records}
        self.assertEqual(by_title["Dune"].status, "reading")
        self.assertEqual(by_title["Dune"].progress_pct, 45)
        self.assertEqual(by_title["Foundation"].status, "read")
        self.assertEqual(by_title["Foundation"].progress_pct, 100)

        hl = snap.highlights[0]
        self.assertEqual(hl.quote_text, "Fear is the mind-killer.")
        self.assertEqual(hl.note_text, "Classic quote")
        self.assertEqual(hl.progress_pct, 25)

    def test_three_tier_matching_and_idempotent_apply(self):
        fake_inpx = SimpleNamespace(
            find_books_by_title_author_low=lambda title, author="", **kw: (
                [{"libid": "777", "title": "Солярис", "author": "Лем Станислав"}]
                if "солярис" in title.lower()
                else []
            )
        )
        fake_online = SimpleNamespace(
            find_books_by_title_author_low=lambda title, author="", **kw: (
                [SimpleNamespace(source_id="litres_1", remote_id="b99", title="Пикник на обочине", author_display="Стругацкий Аркадий")]
                if "пикник на обочине" in title.lower()
                else []
            )
        )

        with UserStateStore(self.user_db) as store:
            # Tier 1: exact link
            store.link_device_book("kobo", "file:///mnt/onboard/exact.kepub.epub", "inpx:100")

            snap = DeviceSyncSnapshot(
                device_family="kobo",
                device_id="kobo:clara",
                device_name="Kobo Clara",
                source_path=self.kobo_db,
                records=(
                    DeviceReadingRecord(
                        device_family="kobo",
                        external_id="file:///mnt/onboard/exact.kepub.epub",
                        title="Exact Book",
                        author="Author A",
                        filename="exact.kepub.epub",
                        status="reading",
                        progress_pct=55,
                        last_read_at="2026-06-10T10:00:00Z",
                    ),
                    DeviceReadingRecord(
                        device_family="kobo",
                        external_id="file:///mnt/onboard/meta.kepub.epub",
                        title="Пикник на обочине",
                        author="Аркадий Стругацкий",
                        filename="meta.kepub.epub",
                        status="read",
                        progress_pct=100,
                        last_read_at="2026-06-10T11:00:00Z",
                    ),
                    DeviceReadingRecord(
                        device_family="kobo",
                        external_id="file:///mnt/onboard/Lem - Солярис.kepub.epub",
                        title="Unknown OPF Title",
                        author="",
                        filename="Lem - Солярис.kepub.epub",
                        status="reading",
                        progress_pct=20,
                        last_read_at="2026-06-10T12:00:00Z",
                    ),
                    DeviceReadingRecord(
                        device_family="kobo",
                        external_id="file:///mnt/onboard/stranger.kepub.epub",
                        title="Completely External Book",
                        author="Unknown Writer",
                        filename="stranger.kepub.epub",
                        status="reading",
                        progress_pct=15,
                        last_read_at="2026-06-10T13:00:00Z",
                    ),
                ),
                highlights=(
                    DeviceHighlightRecord(
                        external_uid="hl-stranger-1",
                        external_book_id="file:///mnt/onboard/stranger.kepub.epub",
                        kind="highlight",
                        quote_text="Важная цитата из внешней книги",
                    ),
                ),
            )

            plan = build_reverse_sync_plan(snap, store, inpx_index=fake_inpx, online_catalog=fake_online)
            self.assertEqual(len(plan.updates), 4)
            by_ext = {u.external_id: u for u in plan.updates}

            self.assertEqual(by_ext["file:///mnt/onboard/exact.kepub.epub"].match_tier, "exact")
            self.assertEqual(by_ext["file:///mnt/onboard/exact.kepub.epub"].book_key, "inpx:100")

            self.assertEqual(by_ext["file:///mnt/onboard/meta.kepub.epub"].match_tier, "metadata")
            self.assertEqual(by_ext["file:///mnt/onboard/meta.kepub.epub"].book_key, "lib:litres_1:b99")

            self.assertEqual(by_ext["file:///mnt/onboard/Lem - Солярис.kepub.epub"].match_tier, "filename")
            self.assertEqual(by_ext["file:///mnt/onboard/Lem - Солярис.kepub.epub"].book_key, "inpx:777")

            self.assertEqual(by_ext["file:///mnt/onboard/stranger.kepub.epub"].match_tier, "unlinked")
            self.assertTrue(by_ext["file:///mnt/onboard/stranger.kepub.epub"].is_unlinked)
            expected_fp = make_fallback_fp("Unknown Writer", "Completely External Book")
            self.assertEqual(by_ext["file:///mnt/onboard/stranger.kepub.epub"].book_key, expected_fp)

            res = apply_reverse_sync_plan(plan, store)
            self.assertEqual(res.books_updated, 4)
            self.assertEqual(res.highlights_inserted, 1)
            self.assertEqual(res.links_saved, 3)
            self.assertEqual(res.unlinked_books, 1)
            self.assertEqual(store.count_highlights(expected_fp), 1)
            self.assertIsNotNone(store.get_sync_cursor("kobo:clara"))

            # Повторное построение плана после применения даёт 0 изменений (идемпотентность)
            plan2 = build_reverse_sync_plan(snap, store, inpx_index=fake_inpx, online_catalog=fake_online)
            self.assertEqual(len(plan2.updates), 0)

    def test_capabilities_and_kobo_db_synced_content_ids(self):
        self.assertTrue(resolve_reader_capabilities("folder").can_pull_reading_state)
        self.assertTrue(resolve_reader_capabilities("mtp").can_pull_reading_state)
        self.assertFalse(resolve_reader_capabilities("remarkable").can_pull_reading_state)
        self.assertTrue(
            resolve_reader_capabilities("remarkable", {"remarkable_transport": "ssh"}).can_pull_reading_state
        )

        book_fp = os.path.join(self.books_dir, "TestBook.kepub.epub")
        with open(book_fp, "wb") as f:
            f.write(b"fake")
        res = sync_kobo_database(
            self.books_dir,
            [book_fp],
            book_metadata_map={book_fp: {"title": "TestBook", "series": "MySeries"}},
        )
        self.assertTrue(res["applied"])
        self.assertEqual(len(res["synced_content_ids"]), 1)
        self.assertTrue(res["synced_content_ids"][0][1].endswith("/Books/TestBook.kepub.epub"))


class TestReverseSyncDialogsOffscreen(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from PyQt6.QtWidgets import QApplication

        cls._app = QApplication.instance() or QApplication([])

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.db_path = os.path.join(self._tmp.name, "user_state.db")

    def tearDown(self):
        self._app.processEvents()
        self._tmp.cleanup()

    def test_reverse_sync_dialog_selection(self):
        from ui.dialogs.reverse_sync_dialog import ReverseSyncDialog

        with UserStateStore(self.db_path) as store:
            snap = DeviceSyncSnapshot(
                device_family="kobo",
                device_id="kobo:ui",
                device_name="Kobo Libra",
                source_path="/tmp/KoboReader.sqlite",
                records=(
                    DeviceReadingRecord(
                        device_family="kobo",
                        external_id="ext-1",
                        title="Book One",
                        author="Author One",
                        status="reading",
                        progress_pct=33,
                    ),
                ),
            )
            plan = build_reverse_sync_plan(snap, store)
            dlg = ReverseSyncDialog(plan)
            try:
                self.assertEqual(dlg.table.rowCount(), 1)
                self.assertEqual(dlg.selected_external_ids(), {"ext-1"})
                dlg.btn_select_none.click()
                self.assertEqual(dlg.selected_external_ids(), set())
                self.assertFalse(dlg.btn_apply.isEnabled())
                dlg.btn_select_all.click()
                self.assertEqual(dlg.selected_external_ids(), {"ext-1"})
                self.assertTrue(dlg.btn_apply.isEnabled())
            finally:
                dlg.deleteLater()
                self._app.processEvents()

    def test_book_highlights_dialog_filter_and_markdown(self):
        from ui.dialogs.book_highlights_dialog import BookHighlightsDialog, format_highlights_as_markdown

        with UserStateStore(self.db_path) as store:
            store.upsert_highlights(
                [
                    BookHighlight(
                        id=None,
                        book_key="inpx:10",
                        source_device="kobo:ui",
                        external_uid="h1",
                        kind="highlight",
                        quote_text="Первая важная мысль",
                        note_text="Комментарий к мысли",
                        chapter="Глава 1",
                        progress_pct=12,
                        created_at="2026-06-10T10:00:00Z",
                    ),
                    BookHighlight(
                        id=None,
                        book_key="inpx:10",
                        source_device="kobo:ui",
                        external_uid="h2",
                        kind="highlight",
                        quote_text="Вторая цитата",
                        progress_pct=80,
                    ),
                ]
            )
            md = format_highlights_as_markdown(store.get_highlights("inpx:10"), title="Книга", author="Автор")
            self.assertIn("# Книга — Автор", md)
            self.assertIn("> Первая важная мысль", md)
            self.assertIn("Комментарий к мысли", md)

            dlg = BookHighlightsDialog(store, "inpx:10", title="Книга", author="Автор")
            try:
                self.assertEqual(dlg.list_widget.count(), 2)
                dlg.search_edit.setText("важная")
                self.assertEqual(dlg.list_widget.count(), 1)
            finally:
                dlg.deleteLater()
                self._app.processEvents()


class TestKindleClippingsAndKOReaderSdr(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.user_db = os.path.join(self._tmp.name, "user_state.db")

    def tearDown(self):
        self._tmp.cleanup()

    def test_parse_kindle_clippings_en_and_ru(self):
        raw = (
            "\ufeffDune (Deluxe Edition) (Frank Herbert)\r\n"
            "- Your Highlight on page 12 | Location 123-125 | Added on Monday, June 10, 2026 6:30:00 PM\r\n"
            "\r\n"
            "Fear is the mind-killer.\r\n"
            "==========\r\n"
            "Dune (Deluxe Edition) (Frank Herbert)\r\n"
            "- Your Note on Location 125 | Added on Monday, June 10, 2026 6:31:00 PM\r\n"
            "\r\n"
            "Remember this mantra\r\n"
            "==========\r\n"
            "Солярис (Станислав Лем)\r\n"
            "- Ваш выделенный фрагмент на стр. 45 | в месте 600-605 | Добавлено: среда, 12 июня 2026 г. в 20:15:00\r\n"
            "\r\n"
            "Человеку нужен человек.\r\n"
            "==========\r\n"
            "Солярис (Станислав Лем)\r\n"
            "- Ваша закладка в месте 610 | Добавлено: среда, 12 июня 2026 г. в 20:16:00\r\n"
            "\r\n"
            "\r\n"
            "==========\r\n"
        )
        snap = parse_kindle_clippings_text(raw, device_id="kindle:pw", device_name="Kindle Paperwhite")
        self.assertEqual(snap.device_family, "kindle")
        self.assertEqual(len(snap.records), 2)
        self.assertEqual(len(snap.highlights), 4)

        by_title = {r.title: r for r in snap.records}
        self.assertEqual(by_title["Dune (Deluxe Edition)"].author, "Frank Herbert")
        self.assertEqual(by_title["Dune (Deluxe Edition)"].last_read_at, "2026-06-10T18:31:00Z")
        self.assertEqual(by_title["Солярис"].author, "Станислав Лем")
        self.assertEqual(by_title["Солярис"].last_read_at, "2026-06-12T20:16:00Z")

        kinds = [h.kind for h in snap.highlights]
        self.assertEqual(kinds, ["highlight", "note", "highlight", "bookmark"])
        self.assertEqual(snap.highlights[0].location, "p. 12, loc. 123-125")
        self.assertEqual(snap.highlights[1].note_text, "Remember this mantra")

    def test_read_kindle_clippings_usb_and_mtp(self):
        docs_dir = os.path.join(self._tmp.name, "Kindle", "documents")
        os.makedirs(docs_dir, exist_ok=True)
        clip_fp = os.path.join(docs_dir, "My Clippings.txt")
        sample = (
            "Foundation (Isaac Asimov)\n"
            "- Your Highlight on Location 10-12 | Added on Tuesday, July 1, 2026 9:00:00 AM\n\n"
            "Violence is the last refuge of the incompetent.\n"
            "==========\n"
        )
        with open(clip_fp, "w", encoding="utf-8-sig") as f:
            f.write(sample)

        snap_usb = read_kindle_clippings(docs_dir, device_name="Kindle USB")
        self.assertEqual(len(snap_usb.records), 1)
        self.assertEqual(len(snap_usb.highlights), 1)

        class _FakeMtp:
            def find_entry_by_path(self, path, cancel_event=None):
                if path == "documents/My Clippings.txt":
                    return SimpleNamespace(object_id="obj-clip", path=path, is_dir=False)
                return None

            def download_file(self, object_id, dest_path, progress_cb=None):
                with open(dest_path, "w", encoding="utf-8") as out:
                    out.write(sample)
                return dest_path

        snap_mtp = read_kindle_clippings_from_mtp(_FakeMtp(), device_id="scribe1", device_name="Kindle Scribe")
        self.assertEqual(snap_mtp.device_family, "kindle")
        self.assertEqual(len(snap_mtp.highlights), 1)
        self.assertEqual(snap_mtp.highlights[0].quote_text, "Violence is the last refuge of the incompetent.")

    def test_koreader_lua_parser_modern_and_legacy_sdr(self):
        parsed = parse_lua_table(
            """
            -- comment line
            return {
                ["doc_props"] = {
                    ["title"] = "Пикник на обочине",
                    ["authors"] = "Стругацкий Аркадий",
                },
                ["percent_finished"] = 0.64,
                ["partial_md5_checksum"] = "abc123def456",
                ["summary"] = {
                    ["status"] = "reading",
                    ["modified"] = "2026-06-15 14:20:00",
                },
                --[[ block comment ]]
                ["annotations"] = {
                    [1] = {
                        ["text"] = [[Счастье для всех, даром!]],
                        ["note"] = "Финал",
                        ["chapter"] = "Глава 4",
                        ["datetime"] = "2026-06-15 14:19:00",
                        ["pos0"] = "/body/DocFragment[4]/p[10]",
                        ["color"] = "yellow",
                    },
                },
            }
            """
        )
        self.assertEqual(parsed["doc_props"]["title"], "Пикник на обочине")
        self.assertAlmostEqual(parsed["percent_finished"], 0.64)

        vol = os.path.join(self._tmp.name, "KOReaderVol")
        sdr1 = os.path.join(vol, "Books", "Пикник на обочине.sdr")
        sdr2 = os.path.join(vol, "Books", "LegacyBook.sdr")
        os.makedirs(sdr1, exist_ok=True)
        os.makedirs(sdr2, exist_ok=True)

        with open(os.path.join(sdr1, "metadata.epub.lua"), "w", encoding="utf-8") as f:
            f.write(
                """return {
                    ["doc_props"] = { ["title"] = "Пикник на обочине", ["authors"] = "Стругацкий Аркадий" },
                    ["percent_finished"] = 0.64,
                    ["partial_md5_checksum"] = "abc123def456",
                    ["summary"] = { ["status"] = "reading", ["modified"] = "2026-06-15 14:20:00" },
                    ["annotations"] = {
                        [1] = { ["text"] = "Счастье для всех, даром!", ["note"] = "Финал", ["chapter"] = "Глава 4", ["datetime"] = "2026-06-15 14:19:00", ["pos0"] = "p.10" },
                    },
                }"""
            )
        with open(os.path.join(sdr2, "metadata.fb2.lua"), "w", encoding="utf-8") as f:
            f.write(
                """return {
                    ["doc_props"] = { ["title"] = "Legacy Book", ["authors"] = "Old Author" },
                    ["percent_finished"] = 1.0,
                    ["summary"] = { ["status"] = "complete", ["modified"] = "2026-06-14 10:00:00" },
                    ["highlight"] = {
                        [12] = {
                            [1] = { ["text"] = "Legacy highlight text", ["chapter"] = "Ch 2", ["datetime"] = "2026-06-14 09:00:00" },
                        },
                    },
                }"""
            )

        snap = read_koreader_sdr_state(vol, device_name="PocketBook KOReader")
        self.assertEqual(snap.device_family, "koreader")
        self.assertEqual(len(snap.records), 2)
        self.assertEqual(len(snap.highlights), 2)

        by_title = {r.title: r for r in snap.records}
        self.assertEqual(by_title["Пикник на обочине"].external_id, "koreader:abc123def456")
        self.assertEqual(by_title["Пикник на обочине"].status, "reading")
        self.assertEqual(by_title["Пикник на обочине"].progress_pct, 64)
        self.assertEqual(by_title["Legacy Book"].status, "read")
        self.assertEqual(by_title["Legacy Book"].progress_pct, 100)

    def test_multi_source_folder_dispatcher_kobo_plus_koreader(self):
        vol = os.path.join(self._tmp.name, "ComboKobo")
        os.makedirs(os.path.join(vol, "Books"), exist_ok=True)
        kobo_db = _create_kobo_sqlite(vol)
        conn = sqlite3.connect(kobo_db)
        conn.execute(
            """
            INSERT INTO content (ContentID, ContentType, Title, Attribution, ReadStatus, ___PercentRead, DateLastRead, Hidden)
            VALUES ('file:///mnt/onboard/Books/KoboBook.kepub.epub', '6', 'Kobo Book', 'Author K', 1, 30, '2026-06-10T10:00:00Z', 'false')
            """
        )
        conn.commit()
        conn.close()

        sdr = os.path.join(vol, "Books", "KOReaderBook.sdr")
        os.makedirs(sdr, exist_ok=True)
        with open(os.path.join(sdr, "metadata.epub.lua"), "w", encoding="utf-8") as f:
            f.write(
                """return {
                    ["doc_props"] = { ["title"] = "KO Book", ["authors"] = "Author KO" },
                    ["percent_finished"] = 0.75,
                    ["partial_md5_checksum"] = "ff0011",
                    ["summary"] = { ["status"] = "reading", ["modified"] = "2026-06-11 10:00:00" },
                }"""
            )

        snaps = read_folder_reading_state(vol, device_name="Kobo Clara")
        self.assertEqual(len(snaps), 2)
        with UserStateStore(self.user_db) as store:
            plan = build_combined_reverse_sync_plan(snaps, store)
            self.assertEqual(len(plan.updates), 2)
            res = apply_reverse_sync_plan(plan, store)
            self.assertEqual(res.books_updated, 2)

            # Повторный план пустой (идемпотентность)
            plan2 = build_combined_reverse_sync_plan(snaps, store)
            self.assertEqual(len(plan2.updates), 0)


class TestKosyncAndRemarkableSync(unittest.TestCase):
    """Тесты Фазы 3: встроенный KOSync-эндпоинт в LAN-сервере и обратная синхронизация reMarkable по SSH."""

    @staticmethod
    def _dispatch_json(
        owner,
        method: str,
        path: str,
        *,
        body: dict | None = None,
        headers: dict[str, str] | None = None,
        client_ip: str = "127.0.0.1",
    ) -> tuple[int, dict]:
        import io
        from types import SimpleNamespace

        from core.lan_server import _LanRequestHandler

        class _MemSocket:
            def __init__(self, raw_req: bytes):
                self._rfile = io.BytesIO(raw_req)
                self._wfile = io.BytesIO()

            def makefile(self, mode: str, *_args, **_kwargs):
                return self._rfile if "r" in mode else self._wfile

            def sendall(self, data: bytes) -> None:
                self._wfile.write(data)

            def settimeout(self, _timeout: float) -> None:
                pass

            def close(self) -> None:
                pass

            @property
            def response_bytes(self) -> bytes:
                return self._wfile.getvalue()

        payload = json.dumps(body).encode("utf-8") if body is not None else b""
        req_lines = [f"{method} {path} HTTP/1.1", "Host: localhost"]
        hdrs = dict(headers or {})
        if body is not None:
            hdrs.setdefault("Content-Type", "application/json")
            hdrs["Content-Length"] = str(len(payload))
        for k, v in hdrs.items():
            req_lines.append(f"{k}: {v}")
        raw_req = ("\r\n".join(req_lines) + "\r\n\r\n").encode("utf-8") + payload

        sock = _MemSocket(raw_req)
        _LanRequestHandler(sock, (client_ip, 54321), SimpleNamespace(owner=owner))
        head_bytes, _, resp_body = sock.response_bytes.partition(b"\r\n\r\n")
        status_code = int(head_bytes.decode("iso-8859-1").split("\r\n")[0].split(" ", 2)[1])
        text = resp_body.decode("utf-8", errors="replace").strip()
        try:
            parsed = json.loads(text) if text else {}
        except json.JSONDecodeError:
            parsed = {"raw": text}
        return status_code, parsed

    def test_kosync_endpoints_none_basic_and_token_auth(self):
        import hashlib

        from core.lan_server import LanDeliveryServer

        with tempfile.TemporaryDirectory() as tmp:
            store = UserStateStore(os.path.join(tmp, "user_state.db"))
            store.link_device_book("koreader", "koreader:a1b2c3d4e5f60718", "inpx:777", confidence="exact")
            store.link_device_book("koreader", "koreader:1111222233334444", "inpx:888", confidence="exact")
            store.set_status("inpx:888", "reading", progress_pct=48)

            events: list[dict] = []
            srv = LanDeliveryServer(
                auth_mode="none",
                lan_only=True,
                user_state_store=store,
                on_transfer=lambda ev: events.append(ev),
            )
            srv._port = 8787
            self.assertTrue(srv.build_kosync_url("127.0.0.1").endswith(":8787/kosync"))

            st, data = self._dispatch_json(srv, "GET", "/kosync/healthcheck")
            self.assertEqual(st, 200)
            self.assertEqual(data.get("state"), "OK")

            st, data = self._dispatch_json(
                srv,
                "POST",
                "/kosync/users/create",
                body={"username": "reader", "password": "secret"},
            )
            self.assertEqual(st, 201)
            self.assertEqual(data.get("username"), "reader")

            st, data = self._dispatch_json(
                srv,
                "GET",
                "/kosync/users/auth",
                headers={"x-auth-user": "reader", "x-auth-key": "any"},
            )
            self.assertEqual(st, 200)
            self.assertEqual(data.get("authorized"), "OK")

            # PUT прогресса для привязанной книги -> обновляет user_state.db
            st, data = self._dispatch_json(
                srv,
                "PUT",
                "/kosync/syncs/progress",
                body={
                    "document": "a1b2c3d4e5f60718",
                    "progress": "/body/DocFragment[5]/body/p[2]/text().0",
                    "percentage": 0.63,
                    "device": "Kobo Clara",
                    "device_id": "dev-1",
                },
                headers={"x-auth-user": "reader", "x-auth-key": "any"},
            )
            self.assertEqual(st, 200)
            self.assertEqual(data.get("document"), "a1b2c3d4e5f60718")
            self.assertGreater(int(data.get("timestamp") or 0), 0)
            self.assertEqual(len(events), 1)
            self.assertEqual(events[0]["mode"], "kosync")

            item = store.get_item("inpx:777")
            self.assertIsNotNone(item)
            self.assertEqual(item.status, "reading")
            self.assertEqual(item.progress_pct, 63)

            # GET возвращает сохранённый прогресс
            st, data = self._dispatch_json(
                srv,
                "GET",
                "/kosync/syncs/progress/a1b2c3d4e5f60718",
                headers={"x-auth-user": "reader", "x-auth-key": "any"},
            )
            self.assertEqual(st, 200)
            self.assertAlmostEqual(float(data.get("percentage")), 0.63, places=3)
            self.assertEqual(data.get("device"), "Kobo Clara")

            # GET для книги, обновлённой локально (фолбэк из reading_items)
            st, data = self._dispatch_json(
                srv,
                "GET",
                "/kosync/syncs/progress/1111222233334444",
                headers={"x-auth-user": "reader", "x-auth-key": "any"},
            )
            self.assertEqual(st, 200)
            self.assertAlmostEqual(float(data.get("percentage")), 0.48, places=2)

            # GET для неизвестного документа -> 200 {}
            st, data = self._dispatch_json(
                srv,
                "GET",
                "/kosync/syncs/progress/unknown_doc_999",
                headers={"x-auth-user": "reader", "x-auth-key": "any"},
            )
            self.assertEqual(st, 200)
            self.assertEqual(data, {})

            # PUT вне /kosync -> 405 Method Not Allowed
            st, _ = self._dispatch_json(srv, "PUT", "/opds", body={"x": 1})
            self.assertEqual(st, 405)

            # Режим basic: проверка x-auth-user + md5(password)
            srv_basic = LanDeliveryServer(
                auth_mode="basic",
                username="pavel",
                password="topsecret",
                lan_only=True,
                user_state_store=store,
            )
            st, _ = self._dispatch_json(
                srv_basic,
                "GET",
                "/kosync/users/auth",
                headers={"x-auth-user": "pavel", "x-auth-key": "wrong"},
            )
            self.assertEqual(st, 401)

            md5_pwd = hashlib.md5(b"topsecret").hexdigest()
            st, data = self._dispatch_json(
                srv_basic,
                "GET",
                "/kosync/users/auth",
                headers={"x-auth-user": "pavel", "x-auth-key": md5_pwd},
            )
            self.assertEqual(st, 200)
            self.assertEqual(data.get("authorized"), "OK")

            # Режим token: URL /s/<token>/kosync
            srv_tok = LanDeliveryServer(
                auth_mode="token",
                token="abc12345",
                lan_only=True,
                user_state_store=store,
            )
            srv_tok._port = 8787
            self.assertIn("/s/abc12345/kosync", srv_tok.build_kosync_url("127.0.0.1"))
            st, data = self._dispatch_json(srv_tok, "GET", "/s/abc12345/kosync/healthcheck")
            self.assertEqual(st, 200)
            self.assertEqual(data.get("state"), "OK")

            st, _ = self._dispatch_json(srv_tok, "GET", "/s/wrongtok/kosync/healthcheck")
            self.assertEqual(st, 403)
            store.close()

    def test_remarkable_xochitl_dir_v2_v3_and_highlights(self):
        from core.reader_sync import parse_remarkable_xochitl_dir

        with tempfile.TemporaryDirectory() as tmp:
            xdir = os.path.join(tmp, "xochitl")
            os.makedirs(xdir)

            # 1) EPUB (xochitl 2.x: lastOpenedPage + pageCount + nested highlights)
            uid1 = "11111111-2222-3333-4444-555555555555"
            with open(os.path.join(xdir, f"{uid1}.metadata"), "w", encoding="utf-8") as fh:
                json.dump(
                    {
                        "deleted": False,
                        "lastModified": "1734400000000",
                        "lastOpened": "1734400500000",
                        "lastOpenedPage": 49,
                        "parent": "",
                        "type": "DocumentType",
                        "visibleName": "Булгаков Михаил - Мастер и Маргарита",
                    },
                    fh,
                )
            with open(os.path.join(xdir, f"{uid1}.content"), "w", encoding="utf-8") as fh:
                json.dump({"fileType": "epub", "pageCount": 100}, fh)
            hl_dir1 = os.path.join(xdir, f"{uid1}.highlights")
            os.makedirs(hl_dir1)
            with open(os.path.join(hl_dir1, "page49.json"), "w", encoding="utf-8") as fh:
                json.dump(
                    {"highlights": [[{"color": 3, "start": 10, "length": 20, "text": "Рукописи не горят."}]]},
                    fh,
                )

            # 2) PDF (xochitl 3.x: cPages + finished)
            uid2 = "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"
            with open(os.path.join(xdir, f"{uid2}.metadata"), "w", encoding="utf-8") as fh:
                json.dump(
                    {
                        "deleted": False,
                        "lastOpened": "1734401000000",
                        "parent": "",
                        "type": "DocumentType",
                        "visibleName": "Clean Architecture",
                    },
                    fh,
                )
            with open(os.path.join(xdir, f"{uid2}.content"), "w", encoding="utf-8") as fh:
                json.dump(
                    {
                        "fileType": "pdf",
                        "documentMetadata": {"title": "Clean Architecture", "authors": ["Robert Martin"]},
                        "cPages": {
                            "lastOpened": {"value": "p3"},
                            "pages": [{"id": "p1"}, {"id": "p2"}, {"id": "p3"}],
                        },
                    },
                    fh,
                )

            # 3) Должны быть пропущены: папка, блокнот, корзина
            for skip_uid, meta, cont in (
                ("skip-folder", {"deleted": False, "type": "CollectionType", "visibleName": "Folder"}, {}),
                ("skip-note", {"deleted": False, "type": "DocumentType", "lastOpenedPage": 5, "visibleName": "Notes"}, {"fileType": "notebook", "pageCount": 10}),
                ("skip-trash", {"deleted": False, "type": "DocumentType", "parent": "trash", "lastOpenedPage": 5, "visibleName": "Old"}, {"fileType": "pdf", "pageCount": 10}),
            ):
                with open(os.path.join(xdir, f"{skip_uid}.metadata"), "w", encoding="utf-8") as fh:
                    json.dump(meta, fh)
                with open(os.path.join(xdir, f"{skip_uid}.content"), "w", encoding="utf-8") as fh:
                    json.dump(cont, fh)

            snap = parse_remarkable_xochitl_dir(xdir, device_id="rm-1", device_name="reMarkable Paper Pro")
            self.assertEqual(snap.device_family, "remarkable")
            self.assertEqual(len(snap.records), 2)
            self.assertEqual(len(snap.highlights), 1)
            self.assertEqual(snap.highlights[0].quote_text, "Рукописи не горят.")
            self.assertEqual(snap.highlights[0].color, "yellow")

            by_id = {r.external_id: r for r in snap.records}
            rec1 = by_id[f"remarkable:{uid1}"]
            self.assertEqual(rec1.title, "Мастер и Маргарита")
            self.assertEqual(rec1.author, "Булгаков Михаил")
            self.assertEqual(rec1.progress_pct, 50)
            self.assertEqual(rec1.status, "reading")

            rec2 = by_id[f"remarkable:{uid2}"]
            self.assertEqual(rec2.title, "Clean Architecture")
            self.assertEqual(rec2.author, "Robert Martin")
            self.assertEqual(rec2.progress_pct, 100)
            self.assertTrue(rec2.is_finished)

            store = UserStateStore(os.path.join(tmp, "user_state.db"))
            plan = build_reverse_sync_plan(snap, store)
            self.assertEqual(len(plan.updates), 2)
            res = apply_reverse_sync_plan(plan, store)
            self.assertEqual(res.books_updated, 2)
            self.assertEqual(res.highlights_inserted, 1)

            # Повторный прогон идемпотентен
            plan2 = build_reverse_sync_plan(snap, store)
            self.assertEqual(len(plan2.updates), 0)
            store.close()

    def test_remarkable_ssh_reading_state_mocked_sftp(self):
        import subprocess
        from unittest.mock import patch

        from core.reader_sync import read_remarkable_ssh_reading_state

        uid = "99999999-aaaa-bbbb-cccc-dddddddddddd"
        ls_out = (
            f"-rw-r--r-- 1 root root 120 Dec 17 08:00 {uid}.metadata\n"
            f"-rw-r--r-- 1 root root 80 Dec 17 08:00 {uid}.content\n"
            f"drwxr-xr-x 2 root root 40 Dec 17 08:00 {uid}.highlights\n"
        )
        hl_ls_out = f"{uid}.highlights/p1.json\n"

        def _fake_sftp(batch_lines, **_kwargs):
            joined = "\n".join(batch_lines)
            if "ls -l" in joined:
                return subprocess.CompletedProcess(["sftp"], 0, ls_out, "")
            if "-ls -1" in joined:
                return subprocess.CompletedProcess(["sftp"], 0, hl_ls_out, "")
            # Эмулируем -get записью JSON во временный каталог
            for line in batch_lines:
                if line.startswith("-get "):
                    parts = line.split('"')
                    if len(parts) >= 4:
                        src_name, dst_path = parts[1], parts[3]
                        os.makedirs(os.path.dirname(dst_path), exist_ok=True)
                        if src_name.endswith(".metadata"):
                            payload = {
                                "deleted": False,
                                "lastOpened": "1734400000000",
                                "lastOpenedPage": 29,
                                "parent": "",
                                "type": "DocumentType",
                                "visibleName": "Dune",
                            }
                        elif src_name.endswith(".content"):
                            payload = {"fileType": "epub", "pageCount": 100}
                        else:
                            payload = {"highlights": [{"color": 4, "start": 5, "text": "Fear is the mind-killer."}]}
                        with open(dst_path, "w", encoding="utf-8") as fh:
                            json.dump(payload, fh)
            return subprocess.CompletedProcess(["sftp"], 0, "", "")

        with patch("core.remarkable_driver._run_remarkable_sftp_batch", side_effect=_fake_sftp):
            snap = read_remarkable_ssh_reading_state(
                settings={"remarkable_host": "10.11.99.1", "remarkable_ssh_user": "root"},
                device_id="rm-ssh",
                device_name="reMarkable 2",
            )
        self.assertEqual(len(snap.records), 1)
        self.assertEqual(snap.records[0].title, "Dune")
        self.assertEqual(snap.records[0].progress_pct, 30)
        self.assertEqual(len(snap.highlights), 1)
        self.assertEqual(snap.highlights[0].quote_text, "Fear is the mind-killer.")
        self.assertEqual(snap.highlights[0].color, "green")


class TestMarkdownObsidianExport(unittest.TestCase):
    """Тесты Фазы 4: экспорт цитат и заметок в Obsidian / Markdown."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.user_db = os.path.join(self._tmp.name, "user_state.db")

    def tearDown(self):
        self._tmp.cleanup()

    def test_build_safe_markdown_filename_sanitization(self):
        from core.reader_sync import build_safe_markdown_filename

        name = build_safe_markdown_filename('Книга: "Тест" / ч.1?', "Иван Иванов")
        self.assertTrue(name.endswith(".md"))
        self.assertNotIn(":", name)
        self.assertNotIn("/", name)
        self.assertNotIn('"', name)
        self.assertNotIn("?", name)

        # Windows reserved names
        win_res = build_safe_markdown_filename("CON")
        self.assertEqual(win_res, "CON_.md")

        # Fallback to book_key hash when title & author are empty
        fb = build_safe_markdown_filename("", "", book_key="inpx:12345")
        self.assertTrue(fb.startswith("book_"))
        self.assertTrue(fb.endswith(".md"))

    def test_render_obsidian_and_plain_markdown(self):
        from core.reader_sync import (
            MARKER_END,
            MARKER_START,
            MarkdownExportOptions,
            render_book_highlights_markdown,
        )

        hls = [
            BookHighlight(
                id=1,
                book_key="inpx:10",
                source_device="kobo:clara",
                external_uid="h1",
                kind="highlight",
                quote_text='Строка 1: "Цитата"\nСтрока 2',
                note_text="Мой комментарий",
                chapter="Глава 1",
                progress_pct=15,
                created_at="2026-06-10T10:00:00Z",
            ),
            BookHighlight(
                id=2,
                book_key="inpx:10",
                source_device="kobo:clara",
                external_uid="h2",
                kind="bookmark",
                quote_text="",
                note_text="",
                chapter="Глава 1",
                progress_pct=20,
                created_at="2026-06-10T10:05:00Z",
            ),
            BookHighlight(
                id=3,
                book_key="inpx:10",
                source_device="kobo:clara",
                external_uid="h3",
                kind="note",
                quote_text="",
                note_text="Отдельная заметка без цитаты",
                chapter="Глава 2",
                progress_pct=50,
                created_at="2026-06-10T11:00:00Z",
            ),
        ]

        md = render_book_highlights_markdown(
            hls,
            title='Книга: "Проверка"',
            author="Автор Тест",
            series="Цикл",
            status="reading",
            rating=5,
            progress_pct=55,
            user_note="Общая заметка к книге",
            book_key="inpx:10",
            options=MarkdownExportOptions(style="obsidian"),
            synced_at="2026-06-11T00:00:00Z",
        )
        self.assertTrue(md.startswith("---\n"))
        self.assertIn('title: "Книга: \\"Проверка\\""', md)
        self.assertIn('author: "Автор Тест"', md)
        self.assertIn('series: "Цикл"', md)
        self.assertIn("rating: 5", md)
        self.assertIn("progress: 55", md)
        self.assertIn("highlights_count: 3", md)
        self.assertIn(MARKER_START, md)
        self.assertIn(MARKER_END, md)
        self.assertIn("## Глава 1", md)
        self.assertIn("## Глава 2", md)
        self.assertIn("> [!quote] 15% · 2026-06-10", md)
        self.assertIn("> **Note:**", md)
        self.assertIn("> [!bookmark] 20% · 2026-06-10", md)
        self.assertIn("> [!note] 50% · 2026-06-10", md)

        plain = render_book_highlights_markdown(
            hls,
            title="Plain Book",
            author="Author",
            options=MarkdownExportOptions(style="plain", include_frontmatter=False, include_bookmarks=False),
        )
        self.assertFalse(plain.startswith("---\n"))
        self.assertNotIn("[!quote]", plain)
        self.assertNotIn("[!bookmark]", plain)
        self.assertIn("> Строка 1", plain)

    def test_merge_markdown_preserves_user_notes_and_updates_frontmatter(self):
        from core.reader_sync import (
            MARKER_START,
            merge_markdown_with_existing,
            render_book_highlights_markdown,
        )

        hl1 = [
            BookHighlight(
                id=1,
                book_key="inpx:1",
                source_device="kobo",
                external_uid="u1",
                kind="highlight",
                quote_text="Первая цитата",
            )
        ]
        initial = render_book_highlights_markdown(
            hl1,
            title="Dune",
            author="Frank Herbert",
            status="reading",
            progress_pct=30,
            book_key="inpx:1",
            synced_at="2026-06-10T00:00:00Z",
        )
        # Пользователь добавил свои теги/поля в frontmatter и заметки до и после маркеров
        with_user_edits = initial.replace(
            "---\n\n# Dune",
            "custom_field: my_value\n---\n\n# Dune",
        ).replace(
            MARKER_START,
            "## Мои мысли до цитат\n\nОчень нравится начало.\n\n" + MARKER_START,
        ) + "\n## Итоги после цитат\n\nПеречитать в следующем году.\n"

        hl2 = hl1 + [
            BookHighlight(
                id=2,
                book_key="inpx:1",
                source_device="kobo",
                external_uid="u2",
                kind="highlight",
                quote_text="Вторая цитата",
            )
        ]
        updated = render_book_highlights_markdown(
            hl2,
            title="Dune",
            author="Frank Herbert",
            status="read",
            progress_pct=100,
            book_key="inpx:1",
            synced_at="2026-06-12T00:00:00Z",
        )

        merged = merge_markdown_with_existing(with_user_edits, updated)
        self.assertIn("custom_field: my_value", merged)
        self.assertIn('status: "read"', merged)
        self.assertIn("progress: 100", merged)
        self.assertIn("highlights_count: 2", merged)
        self.assertIn("Очень нравится начало.", merged)
        self.assertIn("Перечитать в следующем году.", merged)
        self.assertIn("Вторая цитата", merged)

        # Если в существующем файле нет маркеров — блок аккуратно дописывается в конец
        manual_note = "# Моя ручная заметка\n\nКакой-то текст.\n"
        appended = merge_markdown_with_existing(manual_note, updated)
        self.assertIn("# Моя ручная заметка", appended)
        self.assertIn(MARKER_START, appended)
        self.assertIn("Вторая цитата", appended)

    def test_batch_export_and_library_backup_service_idempotency(self):
        from core.library_services import LibraryBackupService

        vault_dir = os.path.join(self._tmp.name, "ObsidianVault")
        with UserStateStore(self.user_db) as store:
            store.set_status("inpx:100", "reading", progress_pct=45)
            store.set_rating("inpx:100", 5)
            store.upsert_highlights(
                [
                    BookHighlight(
                        id=None,
                        book_key="inpx:100",
                        source_device="kobo:clara",
                        external_uid="e1",
                        kind="highlight",
                        quote_text="Цитата из первой книги",
                        chapter="Глава 1",
                        progress_pct=10,
                    ),
                    BookHighlight(
                        id=None,
                        book_key="inpx:200",
                        source_device="kindle:pw",
                        external_uid="e2",
                        kind="highlight",
                        quote_text="Цитата из второй книги",
                    ),
                ]
            )

            fake_inpx = SimpleNamespace(
                get_books_by_libids=lambda ids: {
                    "100": {"title": "Солярис", "author": "Станислав Лем", "series": "Классика"},
                    "200": {"title": "Пикник на обочине", "author": "Аркадий Стругацкий", "series": ""},
                }
            )
            svc = LibraryBackupService(lambda: store, lambda: fake_inpx)
            res1 = svc.export_highlights_markdown(vault_dir)
            self.assertEqual(res1.books_exported, 2)
            self.assertEqual(res1.highlights_exported, 2)
            self.assertEqual(len(res1.files_written), 2)
            self.assertEqual(res1.files_skipped, 0)

            # Проверяем содержимое одного из файлов
            solaris_fp = [p for p in res1.files_written if "Солярис" in os.path.basename(p)][0]
            with open(solaris_fp, encoding="utf-8") as fh:
                content = fh.read()
            self.assertIn('series: "Классика"', content)
            self.assertIn("Цитата из первой книги", content)

            # Пользователь дописал заметку вручную; повторный экспорт без новых цитат пропускает файлы
            with open(solaris_fp, "a", encoding="utf-8") as fh:
                fh.write("\nСвоя приписка пользователя.\n")

            res2 = svc.export_highlights_markdown(vault_dir)
            self.assertEqual(res2.books_exported, 2)
            self.assertEqual(len(res2.files_written), 0)
            self.assertEqual(res2.files_skipped, 2)

            # После добавления новой цитаты обновляется только изменённый файл и пользовательская приписка сохраняется
            store.upsert_highlights(
                [
                    BookHighlight(
                        id=None,
                        book_key="inpx:100",
                        source_device="kobo:clara",
                        external_uid="e3",
                        kind="highlight",
                        quote_text="Ещё одна важная цитата",
                    )
                ]
            )
            res3 = svc.export_highlights_markdown(vault_dir)
            self.assertEqual(len(res3.files_written), 1)
            self.assertEqual(res3.files_updated, 1)
            self.assertEqual(res3.files_skipped, 1)
            with open(solaris_fp, encoding="utf-8") as fh:
                updated_content = fh.read()
            self.assertIn("Своя приписка пользователя.", updated_content)
            self.assertIn("Ещё одна важная цитата", updated_content)


if __name__ == "__main__":
    unittest.main()
