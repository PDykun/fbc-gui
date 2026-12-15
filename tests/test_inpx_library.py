import os
import tempfile
import unittest
import zipfile
from unittest.mock import patch

from core.inpx_library import (
    InpxLibraryIndex,
    _split_inpx_authors,
    load_book_preview_details,
    resolve_book_source,
)

INP_SEP = "\x04"


def _make_sample_fb2(title="Тестовая книга", author_last="Иванов", author_first="Иван", annotation="Краткое описание."):
    return (
        '<?xml version="1.0" encoding="utf-8"?>'
        '<FictionBook xmlns="http://www.gribuser.ru/xml/fictionbook/2.0">'
        "<description><title-info>"
        f"<author><first-name>{author_first}</first-name><last-name>{author_last}</last-name></author>"
        f"<book-title>{title}</book-title>"
        f"<annotation><p>{annotation}</p></annotation>"
        "<lang>ru</lang>"
        "</title-info></description>"
        "<body><section><p>Текст книги.</p></section></body>"
        "</FictionBook>"
    ).encode()


def _make_default_inp_row(
    author,
    genre,
    title,
    series,
    serno,
    file_stem,
    size="300000",
    libid="1",
    deleted="0",
    ext="fb2",
    date="2020-01-01",
    lang="ru",
    librate="0",
    keywords="",
):
    return INP_SEP.join([
        author, genre, title, series, serno, file_stem, size, libid,
        deleted, ext, date, lang, librate, keywords,
    ])


def _build_inpx(
    inpx_path,
    inp_files,
    *,
    collection_info="Flibusta Test\r\nflibusta\r\n0\r\nTest\r\n",
    version_info="20261127\r\n",
    structure_info=None,
):
    with zipfile.ZipFile(inpx_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        if collection_info is not None:
            zf.writestr("collection.info", collection_info.encode("utf-8"))
        if version_info is not None:
            zf.writestr("version.info", version_info.encode("utf-8"))
        if structure_info is not None:
            zf.writestr("structure.info", structure_info.encode("utf-8"))
        for name, lines in inp_files.items():
            zf.writestr(name, ("\r\n".join(lines) + "\r\n").encode("utf-8"))


class TestInpxLibrary(unittest.TestCase):
    def test_split_inpx_authors(self):
        self.assertEqual(
            _split_inpx_authors("Стругацкий,Аркадий,Натанович:Стругацкий,Борис,Натанович:"),
            ["Стругацкий Аркадий Натанович", "Стругацкий Борис Натанович"],
        )
        self.assertEqual(_split_inpx_authors("Толстой,Лев,:"), ["Толстой Лев"])
        self.assertEqual(_split_inpx_authors(""), [])

    def test_index_default_and_custom_structure(self):
        with tempfile.TemporaryDirectory() as td:
            inpx_path = os.path.join(td, "lib.inpx")
            db_path = os.path.join(td, "cache.sqlite")
            row_ok = _make_default_inp_row(
                "Лукьяненко,Сергей,Васильевич:", "sf_fantasy:", "Ночной дозор",
                "Дозоры", "1", "1001", size="512000", deleted="0", ext="fb2", lang="ru", librate="5",
            )
            row_non_fb2 = _make_default_inp_row(
                "Автор,Тест,:", "sf:", "Книга в EPUB",
                "", "", "1002", size="12345", deleted="0", ext="epub", lang="ru",
            )
            row_del = _make_default_inp_row(
                "Лукьяненко,Сергей,:", "sf_fantasy:", "Удалённая книга",
                "Дозоры", "2", "1003", size="400000", deleted="1", ext="fb2", lang="ru",
            )
            _build_inpx(inpx_path, {"fb2-001.inp": [row_ok, row_non_fb2, row_del]})

            with InpxLibraryIndex(db_path) as idx:
                info = idx.build_index(inpx_path)
                self.assertEqual(info["collection_name"], "Flibusta Test")
                self.assertEqual(info["version"], "20261127")
                self.assertEqual(info["total_books"], 2)

                res = idx.search(query="", hide_deleted=False)
                self.assertEqual(res["total"], 2)
                titles = {b["title"]: b for b in res["items"]}
                self.assertEqual(titles["Ночной дозор"]["author"], "Лукьяненко Сергей Васильевич")
                self.assertEqual(titles["Ночной дозор"]["librate"], 5)
                self.assertEqual(titles["Ночной дозор"]["inp_name"], "fb2-001")
                self.assertEqual(titles["Удалённая книга"]["deleted"], 1)

            # Custom structure.info with FOLDER field
            inpx_custom = os.path.join(td, "custom.inpx")
            db_custom = os.path.join(td, "custom.sqlite")
            custom_row = INP_SEP.join([
                "Herbert,Frank:", "Dune", "Dune Chronicles", "1",
                "dune_1", "fb2", "sub/dune.zip", "en", "0",
            ])
            _build_inpx(
                inpx_custom,
                {"pack.inp": [custom_row]},
                structure_info="AUTHOR;TITLE;SERIES;SERNO;FILE;EXT;FOLDER;LANG;DEL\r\n",
            )
            with InpxLibraryIndex(db_custom) as cidx:
                cinfo = cidx.build_index(inpx_custom)
                self.assertEqual(cinfo["total_books"], 1)
                cres = cidx.search(query="Dune", hide_deleted=True)
                self.assertEqual(cres["items"][0]["folder"], "sub/dune.zip")
                self.assertEqual(cres["items"][0]["lang"], "en")

    def test_freelib_navigation_authors_series_genres_alpha_and_advanced_search(self):
        with tempfile.TemporaryDirectory() as td:
            inpx_path = os.path.join(td, "lib.inpx")
            db_path = os.path.join(td, "cache.sqlite")
            rows = [
                _make_default_inp_row(
                    "Аакер,Дженнифер,:Смит,Энди,:", "comp_www:sci_business:", "Эффект стрекозы",
                    "Best Business Practices", "1", "10", size="2200000", deleted="0", lang="ru", librate="4",
                    keywords="маркетинг, социальные сети, длинная строка ключевых слов",
                ),
                _make_default_inp_row(
                    "Стругацкий,Аркадий,:Стругацкий,Борис,:", "sf:", "Пикник на обочине",
                    "Мир Полудня", "1", "11", size="300000", deleted="0", lang="ru",
                ),
                _make_default_inp_row(
                    "Стругацкий,Аркадий,:Стругацкий,Борис,:", "sf:", "Трудно быть богом",
                    "Мир Полудня", "2", "12", size="350000", deleted="0", lang="ru",
                ),
                _make_default_inp_row(
                    "Стругацкий,Аркадий,:", "sf:", "Старая версия",
                    "Мир Полудня", "3", "13", size="100000", deleted="1", lang="ru",
                ),
                _make_default_inp_row(
                    "Herbert,Frank,:", "sf:", "Dune",
                    "Dune", "1", "20", size="700000", deleted="0", lang="en",
                ),
            ]
            _build_inpx(inpx_path, {"fb2-01.inp": rows})

            with InpxLibraryIndex(db_path) as idx:
                self.assertTrue(idx.needs_reindex(inpx_path))
                res_build = idx.build_index(inpx_path)
                self.assertEqual(res_build["total_books"], 5)
                self.assertFalse(idx.needs_reindex(inpx_path))

                # Языки
                self.assertEqual(idx.list_languages(hide_deleted=True), ["ru", "en"])

                # Авторы с кириллическим алфавитным префиксом «А» и латинским «H»
                authors_a = idx.list_authors(prefix="А", hide_deleted=True)
                self.assertEqual([a["name"] for a in authors_a], ["Аакер Дженнифер"])
                self.assertEqual(authors_a[0]["count"], 1)

                authors_h = idx.list_authors(prefix="H", hide_deleted=True)
                self.assertEqual([a["name"] for a in authors_h], ["Herbert Frank"])

                # Книги автора (включая соавтора)
                aaker_books = idx.get_books_by_author(authors_a[0]["id"], hide_deleted=True)
                self.assertEqual(len(aaker_books), 1)
                self.assertEqual(aaker_books[0]["title"], "Эффект стрекозы")

                # Серии и книги серии
                series_m = idx.list_series(prefix="М", hide_deleted=True)
                self.assertEqual([s["name"] for s in series_m], ["Мир Полудня"])
                self.assertEqual(series_m[0]["count"], 2)
                ser_books = idx.get_books_by_series("Мир Полудня", hide_deleted=True)
                self.assertEqual([b["serno"] for b in ser_books], ["1", "2"])

                # Жанры и книги жанра
                genres = {g["code"]: g["count"] for g in idx.list_genres(hide_deleted=True)}
                self.assertEqual(genres.get("sf"), 3)
                self.assertEqual(genres.get("comp_www"), 1)
                g_books = idx.get_books_by_genre("comp_www", hide_deleted=True)
                self.assertEqual(g_books["total"], 1)

                # Многополевой поиск: при пустых полях ничего не возвращает
                self.assertEqual(idx.search_advanced()["total"], 0)
                res_adv = idx.search_advanced(author="Стругацкий", title="Пикник", hide_deleted=True)
                self.assertEqual(res_adv["total"], 1)
                self.assertEqual(res_adv["items"][0]["file"], "11")

                # Серийный хелпер get_series_books
                series_ctx = idx.get_series_books("Мир Полудня", author_hint="Стругацкий Аркадий", hide_deleted=True)
                self.assertEqual([b["serno"] for b in series_ctx], ["1", "2"])

    def test_resolve_book_source_preview_details_and_traversal_guard(self):
        with tempfile.TemporaryDirectory() as td:
            inpx_path = os.path.join(td, "lib.inpx")
            open(inpx_path, "wb").close()

            # 1. ZIP named after inp_name + preview details extraction
            zip_by_inp = os.path.join(td, "fb2-001.zip")
            with zipfile.ZipFile(zip_by_inp, "w") as zf:
                zf.writestr("1001.fb2", _make_sample_fb2("Из архива по inp", annotation="Аннотация для превью."))
            book1 = {"inp_name": "fb2-001", "file": "1001", "ext": "fb2", "folder": ""}
            src1 = resolve_book_source(inpx_path, book1)
            self.assertIsNotNone(src1)
            self.assertEqual(os.path.realpath(src1["path"]), os.path.realpath(zip_by_inp))
            self.assertEqual(src1["archive_entry"], "1001.fb2")

            details = load_book_preview_details(inpx_path, book1)
            self.assertTrue(details["found"])
            self.assertIn("Аннотация для превью.", details["annotation"])

            # 2. ZIP in FOLDER column
            sub_dir = os.path.join(td, "pack")
            os.makedirs(sub_dir, exist_ok=True)
            zip_by_folder = os.path.join(sub_dir, "books.zip")
            with zipfile.ZipFile(zip_by_folder, "w") as zf:
                zf.writestr("nested/2002.fb2", _make_sample_fb2("Из FOLDER"))
            src2 = resolve_book_source(
                inpx_path,
                {"inp_name": "other", "file": "2002", "ext": "fb2", "folder": "pack/books.zip"},
            )
            self.assertIsNotNone(src2)
            self.assertEqual(os.path.realpath(src2["path"]), os.path.realpath(zip_by_folder))
            self.assertEqual(src2["archive_entry"], "nested/2002.fb2")

            # 3. Unpacked fb2 file
            unpacked = os.path.join(td, "3003.fb2")
            with open(unpacked, "wb") as fh:
                fh.write(_make_sample_fb2("Распакованная"))
            src3 = resolve_book_source(inpx_path, {"inp_name": "missing_zip", "file": "3003", "ext": "fb2", "folder": ""})
            self.assertIsNotNone(src3)
            self.assertEqual(os.path.realpath(src3["path"]), os.path.realpath(unpacked))
            self.assertIsNone(src3["archive_entry"])

            # 4. Path traversal outside INPX directory must be rejected
            src_bad = resolve_book_source(
                inpx_path,
                {"inp_name": "../escape", "file": "escape", "ext": "fb2", "folder": "../escape.zip"},
            )
            self.assertIsNone(src_bad)

    def test_file_import_worker_explicit_entries_and_freelib_ui_tree(self):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PyQt6.QtCore import Qt
        from PyQt6.QtWidgets import QApplication

        import fbc_gui
        from core.workers import FileImportWorker
        from ui.controllers.library_controller import PAGE_LIBRARY_INDEX

        app = QApplication.instance() or QApplication([])
        with tempfile.TemporaryDirectory() as td:
            zpath = os.path.join(td, "fb2-01.zip")
            with zipfile.ZipFile(zpath, "w") as zf:
                zf.writestr("555.fb2", _make_sample_fb2("Книга из библиотеки", "Петров", "Пётр"))

            results = []
            worker = FileImportWorker(
                filepaths=[],
                existing_keys=set(),
                explicit_entries=[{"path": zpath, "archive_entry": "555.fb2", "display_name": "fb2-01.zip / 555.fb2"}],
            )
            worker.finished_import.connect(lambda items, cancelled, skipped: results.append((items, cancelled, skipped)))
            worker.run()
            self.assertEqual(len(results), 1)
            items, cancelled, skipped = results[0]
            self.assertFalse(cancelled)
            self.assertEqual(skipped, [])
            self.assertEqual(len(items), 1)
            self.assertEqual(items[0]["archive_entry"], "555.fb2")
            self.assertEqual(items[0]["meta"]["title"], "Книга из библиотеки")
            self.assertEqual(items[0]["meta"]["last"], "Петров")

        with (
            patch.object(fbc_gui.MainWindow, "load_app_settings", lambda self: None),
            patch.object(fbc_gui.MainWindow, "_ensure_fbc_on_startup", lambda self, *a, **kw: None),
            patch.object(fbc_gui.MainWindow, "_schedule_startup_update_check", lambda self, *a, **kw: None),
        ):
            win = fbc_gui.MainWindow()
            try:
                with patch.object(win, "save_app_settings", lambda: None):
                    # По умолчанию вкладка скрыта
                    self.assertFalse(win.is_library_enabled())
                    self.assertTrue(win.nav_buttons[PAGE_LIBRARY_INDEX].isHidden())

                    # Включаем — вкладка появляется
                    win.on_library_enabled_changed("true")
                    self.assertTrue(win.is_library_enabled())
                    self.assertFalse(win.nav_buttons[PAGE_LIBRARY_INDEX].isHidden())

                    # Проверяем дерево книг: Автор -> Серия -> Книги и каскад чекбоксов
                    sample_books = [
                        {"id": 1, "author": "Аакер Дженнифер", "series": "Best Business", "serno": "1", "title": "Книга 1", "size": 1000, "librate": 4, "date": "2022-01-01", "genres": "comp_www", "file": "1", "ext": "fb2"},
                        {"id": 2, "author": "Аакер Дженнифер", "series": "Best Business", "serno": "2", "title": "Книга 2", "size": 2000, "librate": 0, "date": "2022-01-02", "genres": "comp_www", "file": "2", "ext": "fb2"},
                    ]
                    win._populate_library_book_tree(sample_books)
                    self.assertEqual(win.lib_book_tree.topLevelItemCount(), 1)
                    author_node = win.lib_book_tree.topLevelItem(0)
                    self.assertEqual(author_node.text(0), "Аакер Дженнифер")
                    series_node = author_node.child(0)
                    self.assertEqual(series_node.text(0), "Best Business")
                    self.assertEqual(series_node.childCount(), 2)

                    # Отмечаем серию — отмечаются обе книги
                    series_node.setCheckState(0, Qt.CheckState.Checked)
                    self.assertEqual(len(win._collect_checked_books()), 2)
                    self.assertTrue(win.btn_lib_add_to_converter.isEnabled())

                    # В режиме «Поиск» дерево очищается до явного поиска
                    win.on_library_mode_changed("search")
                    self.assertEqual(win.lib_book_tree.topLevelItemCount(), 0)

                    # Выключение вкладки возвращает на Конвертер
                    win.switch_page(PAGE_LIBRARY_INDEX)
                    win.on_library_enabled_changed("false")
                    self.assertTrue(win.nav_buttons[PAGE_LIBRARY_INDEX].isHidden())
                    self.assertEqual(win.pages.currentIndex(), 0)
            finally:
                from PyQt6.QtCore import QEvent

                win._force_quit = True
                win.close()
                win.deleteLater()
                app.sendPostedEvents(None, QEvent.Type.DeferredDelete)
                app.processEvents()

    def test_inpx_index_readonly_connections_are_thread_safe_and_closable_cross_thread(self):
        import threading

        with tempfile.TemporaryDirectory() as td:
            inpx_path = os.path.join(td, "lib.inpx")
            db_path = os.path.join(td, "cache.sqlite")
            row = _make_default_inp_row("Толстой,Лев,:", "prose:", "Война и мир", "", "", "42")
            _build_inpx(inpx_path, {"fb2-01.inp": [row]})

            with InpxLibraryIndex(db_path) as idx:
                idx.build_index(inpx_path)
                self.assertEqual(idx.get_meta().get("total_books"), "1")

                errors = []

                def _reader():
                    try:
                        m = idx.get_meta()
                        if m.get("total_books") != "1":
                            errors.append(f"unexpected meta: {m}")
                        res = idx.search("Война")
                        if res.get("total") != 1:
                            errors.append(f"unexpected search: {res}")
                    except Exception as exc:
                        errors.append(repr(exc))

                threads = [threading.Thread(target=_reader) for _ in range(3)]
                for t in threads:
                    t.start()
                for t in threads:
                    t.join(timeout=5)
                self.assertEqual(errors, [])

                # Закрытие из другого потока не должно бросать sqlite3.ProgrammingError
                close_err = []

                def _closer():
                    try:
                        idx.close()
                    except Exception as exc:
                        close_err.append(repr(exc))

                tc = threading.Thread(target=_closer)
                tc.start()
                tc.join(timeout=5)
                self.assertEqual(close_err, [])


    def test_prefix_range_clause_handles_cyrillic_yo_and_hash_boundaries(self):
        with tempfile.TemporaryDirectory() as td:
            inpx_path = os.path.join(td, "yo.inpx")
            db_path = os.path.join(td, "yo.sqlite")
            rows = [
                _make_default_inp_row("Есенин,Сергей,:", "poetry:", "Стихи", "", "", "1"),
                _make_default_inp_row("Ёлкин,Иван,:", "prose:", "Рассказы", "", "", "2"),
                _make_default_inp_row("Zebra,Author,:", "prose:", "ZBook", "", "", "3"),
                _make_default_inp_row("42,Author,:", "prose:", "NumBook", "", "", "4"),
                _make_default_inp_row("—Аноним,:", "prose:", "DashBook", "", "", "5"),
            ]
            _build_inpx(inpx_path, {"fb2-01.inp": rows})

            with InpxLibraryIndex(db_path) as idx:
                idx.build_index(inpx_path)

                # Буква «Е» должна включать и «Е», и «Ё»
                authors_e = [a["name"] for a in idx.list_authors(prefix="Е")]
                self.assertIn("Есенин Сергей", authors_e)
                self.assertIn("Ёлкин Иван", authors_e)

                # Фильтр «#» должен включать цифры и спецсимволы, но исключать «Ё» и слова на «Z»
                authors_hash = [a["name"] for a in idx.list_authors(prefix="#")]
                self.assertIn("42 Author", authors_hash)
                self.assertIn("—Аноним", authors_hash)
                self.assertNotIn("Ёлкин Иван", authors_hash)
                self.assertNotIn("Zebra Author", authors_hash)

    def test_ephemeral_worker_threads_do_not_leak_ro_conns_and_close_waits_safely(self):
        import threading

        with tempfile.TemporaryDirectory() as td:
            inpx_path = os.path.join(td, "leak.inpx")
            db_path = os.path.join(td, "leak.sqlite")
            row = _make_default_inp_row("Толстой,Лев,:", "prose:", "Анна Каренина", "", "", "99")
            _build_inpx(inpx_path, {"fb2-01.inp": [row]})

            with InpxLibraryIndex(db_path) as idx:
                idx.build_index(inpx_path)
                errors = []

                def _worker():
                    try:
                        res = idx.search("Анна")
                        if res.get("total") != 1:
                            errors.append(f"unexpected: {res}")
                    except Exception as exc:
                        errors.append(repr(exc))

                threads = [threading.Thread(target=_worker) for _ in range(5)]
                for t in threads:
                    t.start()
                for t in threads:
                    t.join(timeout=5)
                self.assertEqual(errors, [])
                # Короткоживущие фоновые потоки не должны оставлять кэшированные соединения в _ro_conns
                self.assertEqual(len(idx._ro_conns), 0)

    def test_resolve_book_sources_reuses_zip_lookup_and_streaming_cancel(self):
        import threading

        from core.inpx_library import resolve_book_sources

        with tempfile.TemporaryDirectory() as td:
            inpx_path = os.path.join(td, "batch.inpx")
            db_path = os.path.join(td, "batch.sqlite")
            zpath = os.path.join(td, "fb2-01.zip")
            with zipfile.ZipFile(zpath, "w") as zf:
                zf.writestr("1.fb2", _make_sample_fb2("Книга 1"))
                zf.writestr("2.fb2", _make_sample_fb2("Книга 2"))
            rows = [
                _make_default_inp_row("Автор,А,:", "sf:", f"Книга {i}", "", "", str(i))
                for i in range(1, 2500)
            ]
            _build_inpx(inpx_path, {"fb2-01.inp": rows})

            resolved, missing = resolve_book_sources(
                inpx_path,
                [
                    {"inp_name": "fb2-01", "file": "1", "ext": "fb2", "folder": ""},
                    {"inp_name": "fb2-01", "file": "2", "ext": "fb2", "folder": ""},
                    {"inp_name": "fb2-01", "file": "999", "ext": "fb2", "folder": "", "title": "Отсутствует"},
                ],
            )
            self.assertEqual(len(resolved), 2)
            self.assertEqual(missing, ["Отсутствует"])

            # Отмена до индексации должна прерывать build_index без создания БД
            ev = threading.Event()
            ev.set()
            with InpxLibraryIndex(db_path) as idx:
                with self.assertRaises(InterruptedError):
                    idx.build_index(inpx_path, cancel_event=ev)
                self.assertFalse(os.path.exists(db_path))

    def test_reindex_coordinates_with_active_reader_and_closes_cached_connections_before_swap(self):
        import threading
        import time

        from core.fs_utils import atomic_replace as real_atomic_replace

        with tempfile.TemporaryDirectory() as td:
            inpx_v1 = os.path.join(td, "lib_v1.inpx")
            inpx_v2 = os.path.join(td, "lib_v2.inpx")
            db_path = os.path.join(td, "cache.sqlite")
            _build_inpx(inpx_v1, {"fb2-01.inp": [_make_default_inp_row("Автор,Один,:", "sf:", "Старая книга", "", "", "1")]})
            _build_inpx(inpx_v2, {"fb2-01.inp": [_make_default_inp_row("Автор,Два,:", "sf:", "Новая книга", "", "", "2")]})

            reader_idx = InpxLibraryIndex(db_path)
            indexer_idx = InpxLibraryIndex(db_path)
            try:
                indexer_idx.build_index(inpx_v1)
                # Прогреваем кэшированное read-only соединение главного потока в reader_idx
                self.assertEqual(reader_idx.get_meta().get("total_books"), "1")
                self.assertEqual(len(reader_idx._ro_conns), 1)

                reader_inside = threading.Event()
                allow_reader_exit = threading.Event()
                reader_exited = threading.Event()
                swap_observations = {}
                indexer_errors = []

                def _active_reader():
                    with reader_idx._open_readonly() as conn:
                        conn.execute("SELECT COUNT(*) FROM books").fetchone()
                        reader_inside.set()
                        allow_reader_exit.wait(timeout=3.0)
                    reader_exited.set()

                def _checked_replace(src, dst, **kwargs):
                    swap_observations["reader_exited_before_swap"] = reader_exited.is_set()
                    swap_observations["cached_conns_at_swap"] = len(reader_idx._ro_conns)
                    return real_atomic_replace(src, dst, **kwargs)

                def _run_reindex():
                    try:
                        with patch("core.inpx_library.atomic_replace", side_effect=_checked_replace):
                            indexer_idx.build_index(inpx_v2)
                    except Exception as exc:
                        indexer_errors.append(exc)

                t_read = threading.Thread(target=_active_reader)
                t_read.start()
                self.assertTrue(reader_inside.wait(timeout=3.0))

                t_idx = threading.Thread(target=_run_reindex)
                t_idx.start()
                time.sleep(0.08)
                # Пока активное чтение не завершилось, swap должен ждать
                self.assertEqual(swap_observations, {})

                allow_reader_exit.set()
                t_read.join(timeout=3.0)
                t_idx.join(timeout=5.0)

                self.assertEqual(indexer_errors, [])
                self.assertTrue(swap_observations.get("reader_exited_before_swap"))
                self.assertEqual(swap_observations.get("cached_conns_at_swap"), 0)

                res = reader_idx.search("Новая")
                self.assertEqual(res["total"], 1)
                self.assertEqual(res["items"][0]["title"], "Новая книга")
            finally:
                reader_idx.close()
                indexer_idx.close()

    def test_library_controller_drains_query_workers_and_blocks_queries_during_indexing(self):
        from ui.controllers.library_controller import LibraryController

        events = []

        class _FakeQueryWorker:
            def __init__(self):
                self._running = True

            def isRunning(self):
                return self._running

            def wait(self, timeout_ms):
                events.append(("wait_query", timeout_ms))
                self._running = False
                return True

        class _FakeIndexWorker:
            def __init__(self, running):
                self._running = running

            def isRunning(self):
                return self._running

        class _DummyController(LibraryController):
            def __init__(self):
                self._lib_left_req_id = 1
                self._lib_books_req_id = 2
                self._lib_adv_req_id = 3
                self._lib_resolve_req_id = 4
                self._lib_query_workers = {_FakeQueryWorker()}
                self._inpx_index_worker = None

            def _close_library_index(self):
                events.append(("close_index", None))

        ctrl = _DummyController()
        ctrl._wait_for_library_query_workers(timeout_ms=1200)
        ctrl._close_library_index()

        self.assertEqual(events, [("wait_query", 1200), ("close_index", None)])
        self.assertEqual(ctrl._lib_left_req_id, 2)
        self.assertEqual(ctrl._lib_books_req_id, 3)
        self.assertEqual(ctrl._lib_adv_req_id, 4)
        self.assertEqual(ctrl._lib_resolve_req_id, 5)

        # Пока идёт индексация, _run_library_bg_query не запускает новые SQLite-воркеры
        ctrl._inpx_index_worker = _FakeIndexWorker(running=True)
        ran = []
        with patch("ui.controllers.library_controller.BackgroundTaskWorker") as mock_bg:
            ctrl._run_library_bg_query("_lib_adv_req_id", lambda: ran.append(True), lambda r, e: None)
            mock_bg.assert_not_called()
        self.assertEqual(ran, [])

    def test_like_wildcards_escaped_literally_across_queries(self):
        with tempfile.TemporaryDirectory() as td:
            inpx_path = os.path.join(td, "wild.inpx")
            db_path = os.path.join(td, "wild.sqlite")
            rows = [
                _make_default_inp_row(
                    "Альфа_1,Тест,:", "sf:", "Скидка 100%", "Серия_50%", "1", "1", lang="ru"
                ),
                _make_default_inp_row(
                    "АльфаX1,Тест,:", "sf:", "Скидка 1000", "СерияX500", "1", "2", lang="ru"
                ),
                _make_default_inp_row(
                    "Путь\\Автор,:", "prose:", "Путь\\Книга", "Путь\\Серия", "1", "3", lang="ru"
                ),
                _make_default_inp_row(
                    "Обычный,Автор,:", "prose:", "Обычная книга", "Обычная серия", "1", "4", lang="ru"
                ),
            ]
            _build_inpx(inpx_path, {"fb2-01.inp": rows})

            with InpxLibraryIndex(db_path) as idx:
                idx.build_index(inpx_path)

                # list_authors: буквальный поиск _, %, \ (без языка и с фильтром lang="ru")
                self.assertEqual(
                    [a["name"] for a in idx.list_authors(filter_text="альфа_1")],
                    ["Альфа_1 Тест"],
                )
                self.assertEqual(
                    [a["name"] for a in idx.list_authors(filter_text="альфа_1", lang="ru")],
                    ["Альфа_1 Тест"],
                )
                self.assertEqual(idx.list_authors(filter_text="%"), [])
                self.assertEqual(
                    [a["name"] for a in idx.list_authors(filter_text="\\")],
                    ["Путь\\Автор"],
                )

                # list_series: буквальный поиск % и _ (без языка и с фильтром lang="ru")
                self.assertEqual(
                    [s["name"] for s in idx.list_series(filter_text="50%")],
                    ["Серия_50%"],
                )
                self.assertEqual(
                    [s["name"] for s in idx.list_series(filter_text="серия_", lang="ru")],
                    ["Серия_50%"],
                )
                self.assertEqual(
                    [s["name"] for s in idx.list_series(filter_text="\\")],
                    ["Путь\\Серия"],
                )

                # search(): %, _, \ не должны работать как wildcard
                res_pct = idx.search(query="100%")
                self.assertEqual([b["title"] for b in res_pct["items"]], ["Скидка 100%"])
                res_only_pct = idx.search(query="%")
                self.assertEqual([b["title"] for b in res_only_pct["items"]], ["Скидка 100%"])
                res_us = idx.search(query="альфа_1", field="author")
                self.assertEqual([b["file"] for b in res_us["items"]], ["1"])
                res_bs = idx.search(query="путь\\книга", field="title")
                self.assertEqual([b["file"] for b in res_bs["items"]], ["3"])

                # search_advanced(): буквальный поиск %, _, \ по отдельным полям
                adv_pct = idx.search_advanced(title="100%")
                self.assertEqual([b["file"] for b in adv_pct["items"]], ["1"])
                adv_us = idx.search_advanced(author="альфа_1")
                self.assertEqual([b["file"] for b in adv_us["items"]], ["1"])
                adv_bs = idx.search_advanced(series="путь\\серия")
                self.assertEqual([b["file"] for b in adv_bs["items"]], ["3"])

                # get_series_books(): экранирование author_hint
                self.assertEqual(
                    [b["file"] for b in idx.get_series_books("Серия_50%", author_hint="Альфа_1")],
                    ["1"],
                )
                self.assertEqual(
                    idx.get_series_books("СерияX500", author_hint="Альфа_1"),
                    [],
                )


    def test_db_swap_and_close_handle_active_reader_timeout_cleanly(self):
        import threading

        with tempfile.TemporaryDirectory() as td:
            inpx_path = os.path.join(td, "sample.inpx")
            db_path = os.path.join(td, "sample.sqlite")
            with zipfile.ZipFile(inpx_path, "w") as zf:
                zf.writestr("collection.info", "TestLib\n")
                zf.writestr("fb2-0001.inp", "Толстой,Лев\x04prose\x04Война и мир\x04\x04\x04100\x041234\x041\x040\x04fb2\x042020-01-01\x04ru\x045\x04\n")

            idx = InpxLibraryIndex(db_path)
            idx.build_index(inpx_path)
            # Открываем соединение в главном потоке, чтобы проверить сохранение при таймауте close()
            self.assertEqual(idx.get_meta()["total_books"], "1")

            reader_entered = threading.Event()
            release_reader = threading.Event()

            def _hold_reader():
                with idx._open_readonly():
                    reader_entered.set()
                    release_reader.wait(timeout=3.0)

            t = threading.Thread(target=_hold_reader)
            t.start()
            try:
                self.assertTrue(reader_entered.wait(timeout=2.0))
                with self.assertRaises(TimeoutError):
                    with idx._swap_coord.exclusive_swap(timeout=0.05):
                        pass
                # После таймаута _swapping должен быть сброшен
                self.assertFalse(idx._swap_coord._swapping)
                # close() при активном читателе возвращает False и не рвёт кэшированное соединение
                self.assertFalse(idx.close(timeout=0.05))
            finally:
                release_reader.set()
                t.join(timeout=3.0)

            self.assertTrue(idx.close(timeout=1.0))

    def test_inpx_index_worker_always_closes_index_and_uses_mkstemp(self):
        from unittest.mock import patch

        from core.workers import InpxIndexWorker

        with tempfile.TemporaryDirectory() as td:
            inpx_path = os.path.join(td, "sample.inpx")
            db_path = os.path.join(td, "sample.sqlite")
            with zipfile.ZipFile(inpx_path, "w") as zf:
                zf.writestr("fb2-0001.inp", "Толстой,Лев\x04prose\x04Анна\x04\x04\x04101\x04100\x041\x040\x04fb2\x042020-01-01\x04ru\x045\x04\n")

            # 1. Проверяем, что build_index использует mkstemp с prefix=".inpx_"
            created_tmp_names = []
            orig_mkstemp = tempfile.mkstemp

            def _spy_mkstemp(*args, **kwargs):
                fd, path = orig_mkstemp(*args, **kwargs)
                created_tmp_names.append(os.path.basename(path))
                return fd, path

            results = []
            close_calls = [0]
            orig_close = InpxLibraryIndex.close

            def _spy_close(self_idx, *a, **kw):
                close_calls[0] += 1
                return orig_close(self_idx, *a, **kw)

            with (
                patch("core.inpx_library.tempfile.mkstemp", side_effect=_spy_mkstemp),
                patch.object(InpxLibraryIndex, "close", _spy_close),
            ):
                worker = InpxIndexWorker(db_path, inpx_path)
                worker.finished_index.connect(lambda ok, info, canc: results.append((ok, info, canc)))
                worker.run()

            self.assertEqual(len(results), 1)
            self.assertTrue(results[0][0])
            self.assertGreaterEqual(close_calls[0], 1)
            self.assertTrue(any(n.startswith(".inpx_") and n.endswith(".tmp") for n in created_tmp_names))

            # 2. Даже при ошибке build_index() метод index.close() гарантированно вызывается
            close_calls_err = [0]

            def _spy_close_err(self_idx, *a, **kw):
                close_calls_err[0] += 1
                return orig_close(self_idx, *a, **kw)

            err_results = []
            with (
                patch.object(InpxLibraryIndex, "build_index", side_effect=RuntimeError("boom")),
                patch.object(InpxLibraryIndex, "close", _spy_close_err),
            ):
                worker_err = InpxIndexWorker(db_path, inpx_path)
                worker_err.finished_index.connect(lambda ok, info, canc: err_results.append((ok, info, canc)))
                worker_err.run()

            self.assertEqual(len(err_results), 1)
            self.assertFalse(err_results[0][0])
            self.assertEqual(close_calls_err[0], 1)

    def test_separate_books_dir_resolves_books_covers_and_model_roundtrip(self):
        import base64

        from core.inpx_parser import load_book_preview_details, resolve_book_source, resolve_book_sources
        from core.online_libraries.models import PROVIDER_INPX, LibrarySourceConfig

        png_1x1 = (
            b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01"
            b"\x08\x02\x00\x00\x00\x90wS\xde\x00\x00\x00\x0cIDATx\x9cc\xf8\xcf\xc0"
            b"\x00\x00\x03\x01\x01\x00\x18\xdd\x8d\xb0\x00\x00\x00\x00IEND\xaeB`\x82"
        )
        fb2_xml = (
            '<?xml version="1.0" encoding="utf-8"?>'
            '<FictionBook xmlns="http://www.gribuser.ru/xml/fictionbook/2.0" '
            'xmlns:l="http://www.w3.org/1999/xlink">'
            "<description><title-info>"
            "<book-title>Книга в отдельной папке</book-title>"
            "<annotation><p>Аннотация из отдельного архива.</p></annotation>"
            '<coverpage><image l:href="#cover.png"/></coverpage>'
            "</title-info></description>"
            "<body><section><p>Текст.</p></section></body>"
            '<binary id="cover.png" content-type="image/png">'
            f"{base64.b64encode(png_1x1).decode('ascii')}</binary>"
            "</FictionBook>"
        ).encode()

        with tempfile.TemporaryDirectory() as tmp:
            index_dir = os.path.join(tmp, "index_only")
            books_dir = os.path.join(tmp, "books_storage")
            os.makedirs(index_dir, exist_ok=True)
            os.makedirs(books_dir, exist_ok=True)

            inpx_path = os.path.join(index_dir, "lib.inpx")
            with zipfile.ZipFile(inpx_path, "w") as zf:
                zf.writestr("version.info", "20261215")

            zip_path = os.path.join(books_dir, "fb2-001.zip")
            with zipfile.ZipFile(zip_path, "w") as zf:
                zf.writestr("12345.fb2", fb2_xml)

            book = {"folder": "fb2-001", "file": "12345", "ext": "fb2"}

            # Без books_dir архив рядом с .inpx не находится
            self.assertIsNone(resolve_book_source(inpx_path, book))
            details_missing = load_book_preview_details(inpx_path, book)
            self.assertFalse(details_missing["found"])
            self.assertIsNone(details_missing["cover_bytes"])

            # С books_dir находятся и файл книги, и обложка с аннотацией
            src_info = resolve_book_source(inpx_path, book, books_dir=books_dir)
            self.assertIsNotNone(src_info)
            self.assertEqual(src_info["archive_entry"], "12345.fb2")
            self.assertEqual(os.path.realpath(src_info["path"]), os.path.realpath(zip_path))

            resolved, missing = resolve_book_sources(inpx_path, [book], books_dir=books_dir)
            self.assertEqual(len(resolved), 1)
            self.assertEqual(missing, [])

            details_ok = load_book_preview_details(inpx_path, book, books_dir=books_dir)
            self.assertTrue(details_ok["found"])
            self.assertIn("Аннотация из отдельного архива.", details_ok["annotation"])
            self.assertEqual(details_ok["cover_bytes"], png_1x1)

            # Path traversal по-прежнему блокируется даже с заданным books_dir
            escape_zip = os.path.join(tmp, "escape.zip")
            with zipfile.ZipFile(escape_zip, "w") as zf:
                zf.writestr("12345.fb2", fb2_xml)
            self.assertIsNone(
                resolve_book_source(
                    inpx_path,
                    {"folder": "../escape.zip", "file": "12345", "ext": "fb2"},
                    books_dir=books_dir,
                )
            )

            # Сериализация и обратная совместимость LibrarySourceConfig.books_dir
            cfg = LibrarySourceConfig(
                source_id="inpx_sep",
                name="Lib.rus.ec",
                provider_type=PROVIDER_INPX,
                custom_dir=inpx_path,
                books_dir=books_dir,
            )
            restored = LibrarySourceConfig.from_dict(cfg.to_dict())
            self.assertEqual(restored.books_dir, books_dir)

            legacy_dict = cfg.to_dict()
            legacy_dict.pop("books_dir", None)
            restored_legacy = LibrarySourceConfig.from_dict(legacy_dict)
            self.assertEqual(restored_legacy.books_dir, "")


if __name__ == "__main__":
    unittest.main()
