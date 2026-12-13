import csv
import os
import sqlite3
import tempfile
import unicodedata
import unittest
import zipfile
from unittest.mock import patch

from core.inpx_library import InpxLibraryIndex
from core.user_state import (
    CSV_EXPORT_COLUMNS,
    USER_STATE_SCHEMA_VERSION,
    UserStateStore,
    make_book_key,
    make_fallback_fp,
    normalize_book_text,
)

INP_SEP = "\x04"


def _make_inp_row(author, title, series="", serno="", file_stem="1", libid="100", deleted="0"):
    return INP_SEP.join([
        author, "sf:", title, series, serno, file_stem, "250000", libid,
        deleted, "fb2", "2024-01-01", "ru", "4", "",
    ])


def _build_inpx(inpx_path, lines):
    with zipfile.ZipFile(inpx_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("collection.info", "TestLib\r\n")
        zf.writestr("fb2-001.inp", ("\r\n".join(lines) + "\r\n").encode("utf-8"))


class TestUserState(unittest.TestCase):
    def test_book_key_determinism_and_cyrillic_nfc_nfd_fallback(self):
        # 1. Приоритет LIBID -> inpx:{libid}
        self.assertEqual(make_book_key({"libid": "42915", "author": "А", "title": "Б"}), "inpx:42915")
        self.assertEqual(make_book_key({"LIBID": "  777  ", "author": "А", "title": "Б"}), "inpx:777")

        # 2. Фолбэк fp:{sha1_hex_16} при пустом LIBID
        author_nfc = unicodedata.normalize("NFC", "Ёлкин   Сергей   Александрович")
        author_nfd = unicodedata.normalize("NFD", "ёлкин сергей\tалександрович ")
        title_nfc = unicodedata.normalize("NFC", "  Ночной   Дозор  ")
        title_nfd = unicodedata.normalize("NFD", "ночной дозор")

        self.assertEqual(normalize_book_text(author_nfc), normalize_book_text(author_nfd))
        self.assertEqual(normalize_book_text(title_nfc), normalize_book_text(title_nfd))

        fp_nfc = make_fallback_fp(author_nfc, title_nfc)
        fp_nfd = make_fallback_fp(author_nfd, title_nfd)
        self.assertEqual(fp_nfc, fp_nfd)
        self.assertTrue(fp_nfc.startswith("fp:"))
        self.assertEqual(len(fp_nfc), 3 + 16)

        key_no_libid = make_book_key({"libid": "", "author": author_nfd, "title": title_nfd})
        self.assertEqual(key_no_libid, fp_nfc)

    def test_db_creation_wal_migration_and_isolation_from_inpx_rebuild(self):
        with tempfile.TemporaryDirectory() as td:
            inpx_path = os.path.join(td, "lib.inpx")
            inpx_db = os.path.join(td, "library_cache.sqlite")
            state_db = os.path.join(td, "user_state.db")

            _build_inpx(inpx_path, [
                _make_inp_row("Лукьяненко,Сергей:", "Ночной дозор", "Дозоры", "1", "101", libid="5001"),
                _make_inp_row("Лукьяненко,Сергей:", "Дневной дозор", "Дозоры", "2", "102", libid="5002"),
            ])

            with InpxLibraryIndex(inpx_db) as idx:
                idx.build_index(inpx_path)
                books = idx.search(query="дозор")["items"]
                self.assertEqual(len(books), 2)
                self.assertEqual({b["libid"] for b in books}, {"5001", "5002"})

            with UserStateStore(state_db) as store:
                self.assertEqual(store.get_schema_version(), USER_STATE_SCHEMA_VERSION)
                self.assertEqual(store.get_journal_mode(), "wal")
                # Проверка foreign_keys=ON
                fk = store._conn.execute("PRAGMA foreign_keys").fetchone()[0]
                self.assertEqual(int(fk), 1)

                store.set_status(books[0], "read", now_iso="2026-01-10T10:00:00Z")
                store.set_rating(books[0], 5, now_iso="2026-01-10T10:01:00Z")
                store.set_note(books[0], "Отличная книга", now_iso="2026-01-10T10:02:00Z")
                sh = store.create_shelf("Избранное", "#FF8800")
                store.set_book_shelf(books[0], sh.id, True)

            # Полностью удаляем и пересобираем library_cache.sqlite — user_state.db не должен пострадать
            os.remove(inpx_db)
            with InpxLibraryIndex(inpx_db) as idx2:
                idx2.build_index(inpx_path)
                rebuilt_books = idx2.search(query="дозор")["items"]

            with UserStateStore(state_db) as store2:
                hit = store2.get_item(book_row=rebuilt_books[0])
                self.assertIsNotNone(hit)
                self.assertEqual(hit.status, "read")
                self.assertEqual(hit.rating, 5)
                self.assertEqual(hit.user_note, "Отличная книга")
                self.assertEqual(len(store2.get_book_shelf_ids(book_row=rebuilt_books[0])), 1)

                # Поиск по fallback_fp (для стыковки с вкладкой «Ридер») находит запись, сохранённую по inpx:
                fp_only = make_fallback_fp(rebuilt_books[0]["author"], rebuilt_books[0]["title"])
                hit_by_fp = store2.get_item(fallback_fp=fp_only)
                self.assertIsNotNone(hit_by_fp)
                self.assertEqual(hit_by_fp.book_key, hit.book_key)

    def test_crud_timestamps_bulk_series_and_cascade_delete(self):
        with tempfile.TemporaryDirectory() as td:
            state_db = os.path.join(td, "user_state.db")
            b1 = {"libid": "10", "author": "Стругацкий А.", "title": "Книга 1"}
            b2 = {"libid": "11", "author": "Стругацкий А.", "title": "Книга 2"}
            b3 = {"libid": "12", "author": "Стругацкий А.", "title": "Книга 3"}

            with UserStateStore(state_db) as store:
                # Автопростановка started_at при первом переходе в reading
                it = store.set_status(b1, "reading", progress_pct=35, now_iso="2026-02-01T08:00:00Z")
                self.assertEqual(it.started_at, "2026-02-01T08:00:00Z")
                self.assertIsNone(it.finished_at)
                self.assertEqual(it.progress_pct, 35)

                # Автопростановка finished_at при переходе в read (started_at сохраняется)
                it2 = store.set_status(b1, "read", now_iso="2026-02-05T19:30:00Z")
                self.assertEqual(it2.started_at, "2026-02-01T08:00:00Z")
                self.assertEqual(it2.finished_at, "2026-02-05T19:30:00Z")
                self.assertEqual(it2.progress_pct, 100)

                # Рейтинг и снятие рейтинга
                store.set_rating(b1, 4)
                self.assertEqual(store.get_item(book_row=b1).rating, 4)
                store.set_rating(b1, None)
                self.assertIsNone(store.get_item(book_row=b1).rating)

                # Пакетное обновление серии в одной транзакции
                updated = store.set_status_bulk([b1, b2, b3], "read", now_iso="2026-03-01T12:00:00Z")
                self.assertEqual(updated, 3)
                self.assertEqual(store.compute_series_progress([b1, b2, b3]), (3, 3, 3))

                # Пакетный сброс
                cleared = store.set_status_bulk([b2, b3], None)
                self.assertEqual(cleared, 2)
                self.assertIsNone(store.get_item(book_row=b2))
                self.assertEqual(store.compute_series_progress([b1, b2, b3]), (1, 1, 3))

                # Полки и ON DELETE CASCADE
                sh = store.create_shelf("Классика", "#123456")
                store.rename_shelf(sh.id, "Золотая полка")
                store.update_shelf_color(sh.id, "#ABCDEF")
                store.set_book_shelf(b1, sh.id, True)
                store.set_book_shelf(b2, sh.id, True)
                self.assertEqual(store.get_books_on_shelf(sh.id), {"inpx:10", "inpx:11"})

                self.assertTrue(store.delete_shelf(sh.id))
                self.assertEqual(store.list_shelves(), [])
                self.assertEqual(store.get_book_shelf_ids(book_row=b1), set())

                # Проверяем напрямую в SQLite, что book_shelves очистилась каскадно
                cnt = store._conn.execute("SELECT COUNT(*) FROM book_shelves").fetchone()[0]
                self.assertEqual(cnt, 0)

    def test_series_progress_and_unread_filtering(self):
        with tempfile.TemporaryDirectory() as td:
            state_db = os.path.join(td, "user_state.db")
            books = [
                {"libid": "1", "author": "Автор", "title": "Том 1"},
                {"libid": "2", "author": "Автор", "title": "Том 2"},
                {"libid": "3", "author": "Автор", "title": "Том 3"},
                {"libid": "4", "author": "Автор", "title": "Том 4"},
                {"libid": "5", "author": "Автор", "title": "Том 5"},
            ]
            with UserStateStore(state_db) as store:
                store.set_status(books[0], "read")
                store.set_status(books[1], "dropped")
                store.set_status(books[2], "reading", progress_pct=50)
                store.set_status(books[3], "want")
                # books[4] без статуса

                sh = store.create_shelf("Отпуск")
                store.set_book_shelf(books[2], sh.id, True)
                store.set_book_shelf(books[3], sh.id, True)

                self.assertEqual(store.compute_series_progress(books), (1, 4, 5))

                # «Непрочитанные тома серии» исключают read и dropped
                unread = store.filter_unread_books(books)
                self.assertEqual([b["libid"] for b in unread], ["3", "4", "5"])

                # Комбинированный фильтр статус + полка
                want_on_shelf = [
                    b["libid"] for b in books
                    if store.matches_filter(b, status_filter="want", shelf_id=sh.id)
                ]
                self.assertEqual(want_on_shelf, ["4"])

    def test_json_backup_roundtrip_merge_conflict_and_csv_export(self):
        with tempfile.TemporaryDirectory() as td:
            db_a = os.path.join(td, "state_a.db")
            db_b = os.path.join(td, "state_b.db")
            backup_path = os.path.join(td, "backup.json")
            csv_path = os.path.join(td, "reading.csv")
            inpx_path = os.path.join(td, "lib.inpx")
            inpx_db = os.path.join(td, "library_cache.sqlite")

            _build_inpx(inpx_path, [
                _make_inp_row("Толстой,Лев:", "Война и мир", "Классика", "1", "1", libid="901"),
                _make_inp_row("Булгаков,Михаил:", "Мастер и Маргарита", "", "", "2", libid="902"),
            ])
            with InpxLibraryIndex(inpx_db) as idx:
                idx.build_index(inpx_path)
                meta_by_lid = idx.get_books_by_libids(["901", "902"])

            with UserStateStore(db_a) as sa:
                sa.set_status("inpx:901", "read", now_iso="2026-05-10T12:00:00Z")
                sa.set_rating("inpx:901", 5, now_iso="2026-05-10T12:01:00Z")
                sa.set_note("inpx:901", "Шедевр", now_iso="2026-05-10T12:02:00Z")
                sa.set_status("inpx:902", "want", now_iso="2026-05-01T09:00:00Z")
                sh1 = sa.create_shelf("Топ-10", "#E63946")
                sa.set_book_shelf("inpx:901", sh1.id, True)
                exp_stats = sa.export_json(backup_path)
                self.assertEqual(exp_stats["items"], 2)
                self.assertEqual(exp_stats["shelves"], 1)

                # Экспорт CSV с обогащением метаданными из INPX
                written = sa.export_csv(
                    csv_path,
                    metadata_resolver=lambda keys: {f"inpx:{k}": v for k, v in meta_by_lid.items()},
                )
                self.assertEqual(written, 2)

            # Проверяем CSV
            with open(csv_path, encoding="utf-8", newline="") as fh:
                reader = csv.DictReader(fh)
                self.assertEqual(tuple(reader.fieldnames or ()), CSV_EXPORT_COLUMNS)
                rows = {r["Title"]: r for r in reader}
            self.assertIn("Война и мир", rows)
            self.assertEqual(rows["Война и мир"]["Author"], "Толстой Лев")
            self.assertEqual(rows["Война и мир"]["Series"], "Классика")
            self.assertEqual(rows["Война и мир"]["SeriesNum"], "1")
            self.assertEqual(rows["Война и мир"]["Status"], "read")
            self.assertEqual(rows["Война и мир"]["Rating"], "5")
            self.assertEqual(rows["Война и мир"]["DateRead"], "2026-05-10")
            self.assertEqual(rows["Война и мир"]["Shelves"], "Топ-10")
            self.assertEqual(rows["Война и мир"]["Note"], "Шедевр")

            # Проверяем merge по updated_at в db_b:
            # inpx:901 в db_b СТАРШЕ -> должен обновиться из бэкапа;
            # inpx:902 в db_b НОВЕЕ -> должен остаться из db_b.
            with UserStateStore(db_b) as sb:
                sb.set_status("inpx:901", "reading", now_iso="2026-05-01T00:00:00Z")
                sb.set_status("inpx:902", "read", now_iso="2026-06-01T10:00:00Z")
                sb.set_status("inpx:999", "dropped", now_iso="2026-05-15T00:00:00Z")

                m_stats = sb.import_json(backup_path, mode="merge")
                self.assertEqual(m_stats["items"], 1)
                self.assertEqual(m_stats["skipped_older"], 1)
                self.assertEqual(sb.get_item("inpx:901").status, "read")
                self.assertEqual(sb.get_item("inpx:901").rating, 5)
                self.assertEqual(sb.get_item("inpx:902").status, "read")  # более свежая осталась
                self.assertEqual(sb.get_item("inpx:999").status, "dropped")  # локальная сохранилась
                self.assertEqual(len(sb.get_book_shelf_ids("inpx:901")), 1)

                # Режим overwrite полностью заменяет данные
                o_stats = sb.import_json(backup_path, mode="overwrite")
                self.assertEqual(o_stats["items"], 2)
                self.assertIsNone(sb.get_item("inpx:999"))
                self.assertEqual(sb.get_item("inpx:902").status, "want")

    def test_library_ui_tracker_badges_filters_and_card_controls(self):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PyQt6.QtWidgets import QApplication

        import fbc_gui

        app = QApplication.instance() or QApplication([])
        with tempfile.TemporaryDirectory() as td:
            custom_state_db = os.path.join(td, "user_state.db")
            with (
                patch.object(fbc_gui.MainWindow, "load_app_settings", lambda self: None),
                patch.object(fbc_gui.MainWindow, "_ensure_fbc_on_startup", lambda self, *a, **kw: None),
                patch.object(fbc_gui.MainWindow, "_schedule_startup_update_check", lambda self, *a, **kw: None),
            ):
                win = fbc_gui.MainWindow()
                try:
                    win.app_settings["user_state_db_path"] = custom_state_db
                    sample_books = [
                        {"id": 1, "libid": "101", "author": "Лукьяненко Сергей", "series": "Дозоры", "serno": "1", "title": "Ночной дозор", "size": 1000, "librate": 5, "date": "2022-01-01", "genres": "sf_fantasy", "file": "1", "ext": "fb2"},
                        {"id": 2, "libid": "102", "author": "Лукьяненко Сергей", "series": "Дозоры", "serno": "2", "title": "Дневной дозор", "size": 2000, "librate": 4, "date": "2022-01-02", "genres": "sf_fantasy", "file": "2", "ext": "fb2"},
                    ]
                    store = win._get_user_state_store()
                    store.set_status(sample_books[0], "read")
                    sh = store.create_shelf("Любимое")
                    store.set_book_shelf(sample_books[1], sh.id, True)
                    win._refresh_library_shelves_filter()
                    win._populate_library_book_tree(sample_books)

                    author_node = win.lib_book_tree.topLevelItem(0)
                    series_node = author_node.child(0)
                    # Бейдж прогресса серии [1 / 2]
                    self.assertIn("[1 / 2]", series_node.text(0))
                    # Маркер прочитанной книги
                    self.assertIn("✔", series_node.child(0).text(0))

                    # Карточка книги синхронизирована с первой книгой
                    self.assertTrue(win.lib_tracker_bar.isEnabled())
                    self.assertEqual(win.lib_tracker_status_combo.currentData(), "read")

                    # Интерактивный рейтинг (клик и повторный клик для сброса)
                    win.lib_tracker_rating._on_star_clicked(4)
                    self.assertEqual(store.get_item(book_row=sample_books[0]).rating, 4)
                    win.lib_tracker_rating._on_star_clicked(4)
                    self.assertIsNone(store.get_item(book_row=sample_books[0]).rating)

                    # Фильтр «Непрочитанные» скрывает прочитанную книгу, оставляя 1 том
                    idx_unread = win.lib_status_filter_combo.findData("unread")
                    win.lib_status_filter_combo.setCurrentIndex(idx_unread)
                    self.assertEqual(win.lib_book_tree.topLevelItem(0).child(0).childCount(), 1)
                    self.assertIn("Дневной дозор", win.lib_book_tree.topLevelItem(0).child(0).child(0).text(0))

                    # Фильтр по полке
                    idx_all = win.lib_status_filter_combo.findData("all")
                    win.lib_status_filter_combo.setCurrentIndex(idx_all)
                    idx_sh = win.lib_shelf_filter_combo.findData(sh.id)
                    win.lib_shelf_filter_combo.setCurrentIndex(idx_sh)
                    self.assertEqual(win.lib_book_tree.topLevelItem(0).child(0).childCount(), 1)
                finally:
                    from PyQt6.QtCore import QEvent

                    win._force_quit = True
                    win.close()
                    win.deleteLater()
                    app.sendPostedEvents(None, QEvent.Type.DeferredDelete)
                    app.processEvents()

    def test_duplicate_shelf_name_raises_integrity_error(self):
        with tempfile.TemporaryDirectory() as td:
            with UserStateStore(os.path.join(td, "user_state.db")) as store:
                store.create_shelf("Фантастика")
                with self.assertRaises(sqlite3.IntegrityError):
                    store.create_shelf("Фантастика")

    def test_migrate_book_key_preserves_state_and_shelves(self):
        with tempfile.TemporaryDirectory() as td:
            with UserStateStore(os.path.join(td, "user_state.db")) as store:
                old_key = "lib:local_1:unsorted/book.fb2"
                new_key = "lib:local_1:Автор/Серия/01. Книга.fb2"
                store.set_status(old_key, "reading", progress_pct=40, now_iso="2026-04-01T10:00:00Z")
                store.set_rating(old_key, 5, now_iso="2026-04-01T10:05:00Z")
                store.set_note(old_key, "Отличная книга", now_iso="2026-04-01T10:06:00Z")
                sh1 = store.create_shelf("Читаю сейчас")
                sh2 = store.create_shelf("Любимое")
                store.set_book_shelf(old_key, sh1.id, True)
                store.set_book_shelf(old_key, sh2.id, True)

                # Успешная миграция переносит статус, рейтинг, заметку, даты и полки
                self.assertTrue(store.migrate_book_key(old_key, new_key))
                self.assertIsNone(store.get_item(old_key))
                migrated = store.get_item(new_key)
                self.assertIsNotNone(migrated)
                self.assertEqual(migrated.status, "reading")
                self.assertEqual(migrated.progress_pct, 40)
                self.assertEqual(migrated.rating, 5)
                self.assertEqual(migrated.user_note, "Отличная книга")
                self.assertEqual(migrated.started_at, "2026-04-01T10:00:00Z")
                self.assertEqual(store.get_book_shelf_ids(new_key), {sh1.id, sh2.id})
                self.assertEqual(store.get_book_shelf_ids(old_key), set())

                # Идемпотентность при одинаковых ключах или отсутствующем старом ключе
                self.assertFalse(store.migrate_book_key(new_key, new_key))
                self.assertFalse(store.migrate_book_key("lib:local_1:missing.fb2", "lib:local_1:other.fb2"))

                # Если новый ключ уже занят — существующий статус dst сохраняется, а полки объединяются
                other_key = "lib:local_1:existing.fb2"
                store.set_status(other_key, "read", now_iso="2026-04-02T12:00:00Z")
                self.assertTrue(store.migrate_book_key(new_key, other_key))
                self.assertIsNone(store.get_item(new_key))
                self.assertEqual(store.get_item(other_key).status, "read")
                self.assertEqual(store.get_book_shelf_ids(other_key), {sh1.id, sh2.id})


if __name__ == "__main__":
    unittest.main()
