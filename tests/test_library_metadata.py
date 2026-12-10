import os
import sys
import tempfile
import unittest
import zipfile
from unittest import mock

from core.config import get_default_app_settings, load_app_settings
from core.fb2_processor import (
    DEFAULT_LIBRARY_METADATA_POLICY,
    copy_meta_dict,
    merge_library_metadata,
    normalize_library_metadata_policy,
    parse_library_author_name,
    should_skip_existing_conversion,
)
from core.inpx_library import build_inpx_library_meta, resolve_book_source
from core.workers import FileImportWorker

SAMPLE_FB2_BYTES = (
    '<?xml version="1.0" encoding="utf-8"?>'
    '<FictionBook xmlns="http://www.gribuser.ru/xml/fictionbook/2.0">'
    "<description><title-info>"
    "<genre>sf</genre>"
    "<author><first-name>Иван</first-name><last-name>Петров</last-name></author>"
    "<book-title>Старое название</book-title>"
    "<annotation><p>Аннотация из файла</p></annotation>"
    "<lang>ru</lang>"
    "<translator><first-name>Анна</first-name><last-name>Сидорова</last-name></translator>"
    '<sequence name="Другая серия"/>'
    "</title-info>"
    "<publish-info><publisher>Издательство Х</publisher><isbn>978-5-00000-000-1</isbn></publish-info>"
    "</description>"
    "<body><section><p>Текст книги.</p></section></body>"
    "</FictionBook>"
).encode()


class TestLibraryMetadataMerge(unittest.TestCase):
    def test_policy_normalization_and_config_default(self):
        self.assertEqual(DEFAULT_LIBRARY_METADATA_POLICY, "library_priority")
        self.assertEqual(normalize_library_metadata_policy("fill_missing"), "fill_missing")
        self.assertEqual(normalize_library_metadata_policy("file_priority"), "file_priority")
        self.assertEqual(normalize_library_metadata_policy("unknown_mode"), "library_priority")

        defaults = get_default_app_settings()
        self.assertEqual(defaults["library_metadata_policy"], "library_priority")

        with tempfile.TemporaryDirectory() as tmp:
            cfg_path = os.path.join(tmp, "settings.json")
            with open(cfg_path, "w", encoding="utf-8") as f:
                f.write('{"library_metadata_policy": "bad_value"}')
            loaded = get_default_app_settings()
            load_app_settings(cfg_path, loaded)
            self.assertEqual(loaded["library_metadata_policy"], "library_priority")

            with open(cfg_path, "w", encoding="utf-8") as f:
                f.write('{"library_metadata_policy": "fill_missing"}')
            loaded2 = get_default_app_settings()
            load_app_settings(cfg_path, loaded2)
            self.assertEqual(loaded2["library_metadata_policy"], "fill_missing")

    def test_parse_library_author_name_orders_and_compound_surname(self):
        self.assertEqual(
            parse_library_author_name("Толстой Лев Николаевич", author_order="last_first"),
            ("Толстой", "Лев", "Николаевич"),
        )
        self.assertEqual(
            parse_library_author_name("Айзек Азимов", author_order="first_last"),
            ("Азимов", "Айзек", ""),
        )
        # Сохранение составной фамилии, если токены совпадают с file_meta
        file_meta = {"last": "де Сент-Экзюпери", "first": "Антуан", "mid": ""}
        self.assertEqual(
            parse_library_author_name(
                "де Сент-Экзюпери Антуан",
                author_order="last_first",
                file_meta=file_meta,
            ),
            ("де Сент-Экзюпери", "Антуан", ""),
        )

    def test_merge_library_priority_overrides_catalog_fields_and_preserves_rich_fields(self):
        file_meta = {
            "last": "Петров",
            "first": "Иван",
            "mid": "",
            "series": "Разнобойная серия",
            "num": "",
            "title": "Старое название",
            "genres": ["sf"],
            "lang": "ru",
            "annotation": "Аннотация из файла",
            "annotation_has_rich_xml": True,
            "translator_last": "Сидорова",
            "translator_first": "Анна",
            "translator_mid": "",
            "extra_translators_count": 1,
            "publisher": "Издательство Х",
            "isbn": "978-5-00000-000-1",
        }
        lib_meta = {
            "author": "Петров Иван Сергеевич",
            "author_order": "last_first",
            "title": "Каноническое название",
            "series": "Единая серия",
            "num": "3",
            "genres": ["sf_fantasy", "sf_action"],
            "lang": "ru",
        }
        merged = merge_library_metadata(file_meta, lib_meta, policy="library_priority")
        self.assertEqual(merged["last"], "Петров")
        self.assertEqual(merged["first"], "Иван")
        self.assertEqual(merged["mid"], "Сергеевич")
        self.assertEqual(merged["title"], "Каноническое название")
        self.assertEqual(merged["series"], "Единая серия")
        self.assertEqual(merged["num"], "3")
        self.assertEqual(merged["genres"], ["sf_fantasy", "sf_action"])
        # Поля, отсутствующие в каталоге, сохраняются из файла
        self.assertEqual(merged["annotation"], "Аннотация из файла")
        self.assertTrue(merged["annotation_has_rich_xml"])
        self.assertEqual(merged["translator_last"], "Сидорова")
        self.assertEqual(merged["publisher"], "Издательство Х")
        self.assertEqual(merged["isbn"], "978-5-00000-000-1")

    def test_merge_fill_missing_and_file_priority(self):
        file_meta = {
            "last": "Петров",
            "first": "Иван",
            "mid": "",
            "series": "Моя серия",
            "num": "",
            "title": "Название из файла",
            "genres": [],
            "lang": "ru",
        }
        lib_meta = {
            "author": "Сидоров Пётр Иванович",
            "author_order": "last_first",
            "title": "Название из каталога",
            "series": "Каталожная серия",
            "num": "2",
            "genres": ["sf_fantasy"],
            "lang": "en",
        }
        filled = merge_library_metadata(file_meta, lib_meta, policy="fill_missing")
        self.assertEqual(filled["title"], "Название из файла")
        self.assertEqual(filled["last"], "Петров")
        self.assertEqual(filled["first"], "Иван")
        self.assertEqual(filled["series"], "Моя серия")
        # При несовпадающей серии номер из чужой каталожной серии не подставляется
        self.assertEqual(filled["num"], "")
        self.assertEqual(filled["genres"], ["sf_fantasy"])
        self.assertEqual(filled["lang"], "ru")

        # При совпадении серии номер дозаполняется из библиотеки
        file_meta_same_series = dict(file_meta, series="Каталожная серия")
        filled_same = merge_library_metadata(file_meta_same_series, lib_meta, policy="fill_missing")
        self.assertEqual(filled_same["num"], "2")

        from_file = merge_library_metadata(file_meta, lib_meta, policy="file_priority")
        for k, v in file_meta.items():
            self.assertEqual(from_file[k], v)

    def test_inpx_resolve_book_source_attaches_library_meta(self):
        with tempfile.TemporaryDirectory() as tmp:
            inpx_path = os.path.join(tmp, "lib.inpx")
            with open(inpx_path, "wb") as f:
                f.write(b"PK\x05\x06" + b"\x00" * 18)
            zip_path = os.path.join(tmp, "fb2-001.zip")
            with zipfile.ZipFile(zip_path, "w") as zf:
                zf.writestr("12345.fb2", SAMPLE_FB2_BYTES)

            book_row = {
                "file": "12345",
                "ext": "fb2",
                "folder": "fb2-001.zip",
                "inp_name": "fb2-001",
                "title": "Книга из INPX",
                "author": "Петров Иван Сергеевич",
                "series": "Серия INPX",
                "serno": "4",
                "genres": "sf_fantasy, sf_space",
                "lang": "ru",
                "libid": "12345",
            }
            lib_meta = build_inpx_library_meta(book_row)
            self.assertEqual(lib_meta["series"], "Серия INPX")
            self.assertEqual(lib_meta["num"], "4")
            self.assertEqual(lib_meta["author_order"], "last_first")

            resolved = resolve_book_source(inpx_path, book_row)
            self.assertIsNotNone(resolved)
            self.assertTrue(resolved["from_library"])
            self.assertEqual(resolved["library_meta"]["title"], "Книга из INPX")
            self.assertEqual(resolved["library_meta"]["num"], "4")


class TestFileImportWorkerAndSkipExisting(unittest.TestCase):
    def test_worker_merges_library_meta_and_skip_existing_uses_baseline(self):
        with tempfile.TemporaryDirectory() as tmp:
            fb2_path = os.path.join(tmp, "book.fb2")
            with open(fb2_path, "wb") as f:
                f.write(SAMPLE_FB2_BYTES)

            entry_spec = {
                "path": fb2_path,
                "archive_entry": None,
                "display_name": "book.fb2",
                "from_library": True,
                "library_meta": {
                    "title": "Книга из каталога",
                    "author": "Петров Иван Сергеевич",
                    "author_order": "last_first",
                    "series": "Серия из каталога",
                    "num": "5",
                    "genres": ["sf_fantasy"],
                    "lang": "ru",
                },
            }

            worker = FileImportWorker(
                [],
                set(),
                explicit_entries=[entry_spec],
                library_metadata_policy="library_priority",
            )
            results = []
            worker.finished_import.connect(lambda items, canc, skip: results.append((items, canc, skip)))
            worker.run()

            self.assertEqual(len(results), 1)
            imported = results[0][0]
            self.assertEqual(len(imported), 1)
            item = imported[0]
            self.assertEqual(item["meta"]["title"], "Книга из каталога")
            self.assertEqual(item["meta"]["series"], "Серия из каталога")
            self.assertEqual(item["meta"]["num"], "5")
            self.assertEqual(item["meta"]["mid"], "Сергеевич")
            self.assertEqual(item["orig_meta"]["title"], "Старое название")
            self.assertEqual(item["orig_meta"]["num"], "")
            self.assertEqual(item["baseline_meta"], item["meta"])
            self.assertEqual(item["meta_source"], "library")

            # skip_existing: неизменённая книга из библиотеки с актуальным выходным файлом пропускается
            out_name = "out.epub"
            out_path = os.path.join(tmp, out_name)
            with open(out_path, "wb") as f:
                f.write(b"epub")
            future_mtime = os.path.getmtime(fb2_path) + 10.0
            os.utime(out_path, (future_mtime, future_mtime))

            self.assertTrue(should_skip_existing_conversion(item, tmp, out_name))

            # После ручной правки meta != baseline_meta -> пропуск отключается
            item["meta"]["title"] = "Исправлено вручную"
            self.assertFalse(should_skip_existing_conversion(item, tmp, out_name))

            # Политика file_priority оставляет метаданные из файла, но сохраняет library_meta для переключения
            worker_file = FileImportWorker(
                [],
                set(),
                explicit_entries=[entry_spec],
                library_metadata_policy="file_priority",
            )
            res_file = []
            worker_file.finished_import.connect(lambda items, canc, skip: res_file.append(items))
            worker_file.run()
            item_file = res_file[0][0]
            self.assertEqual(item_file["meta"]["title"], "Старое название")
            self.assertEqual(item_file["meta_source"], "file")
            self.assertEqual(item_file["library_meta"]["title"], "Книга из каталога")


class TestQueueControllerMetadataSwitching(unittest.TestCase):
    def test_reload_from_file_and_apply_library_meta_with_undo_redo(self):
        from PyQt6.QtGui import QUndoStack
        from PyQt6.QtWidgets import QApplication, QTableWidget

        from ui.controllers.queue_controller import QueueController

        app = QApplication.instance() or QApplication([])
        self.assertIsNotNone(app)

        class DummyWindow(QueueController):
            def __init__(self):
                self.table = QTableWidget(0, 9)
                self.files_data = {}
                self.undo_stack = QUndoStack()
                self.app_settings = {
                    "output_format": "epub",
                    "filename_mode": "default",
                    "filename_tokens": None,
                }
                self._updating_table_items = False

            def update_header_status(self):
                pass

            def on_table_selection_changed(self):
                pass

        win = DummyWindow()
        file_meta = {
            "last": "Петров",
            "first": "Иван",
            "mid": "",
            "series": "Файловая серия",
            "num": "",
            "title": "Файловое название",
            "genres": ["sf"],
            "lang": "ru",
        }
        lib_meta = {
            "title": "Библиотечное название",
            "author": "Петров Иван Сергеевич",
            "author_order": "last_first",
            "series": "Библиотечная серия",
            "num": "2",
            "genres": ["sf_fantasy"],
            "lang": "ru",
        }
        merged = merge_library_metadata(file_meta, lib_meta, policy="library_priority")
        win.files_data["1"] = {
            "item_id": "1",
            "path": "/tmp/book.fb2",
            "archive_entry": None,
            "display_name": "book.fb2",
            "source_format": "fb2",
            "from_library": True,
            "meta": copy_meta_dict(merged),
            "orig_meta": copy_meta_dict(file_meta),
            "baseline_meta": copy_meta_dict(merged),
            "library_meta": dict(lib_meta),
            "meta_source": "library",
            "cover_bytes": None,
            "cover_mime": None,
            "orig_cover_bytes": None,
            "orig_cover_mime": None,
            "cover_modified": False,
            "warnings": [],
        }
        win.table.insertRow(0)
        win._populate_table_row(0, "1", win.files_data["1"])

        self.assertTrue(win._rows_can_reload_meta_from_file([0]))
        self.assertFalse(win._rows_can_apply_library_meta([0]))

        # Переключаем на метаданные из файла
        win.reload_metadata_from_file_rows([0])
        self.assertEqual(win.files_data["1"]["meta"]["title"], "Файловое название")
        self.assertEqual(win.files_data["1"]["meta"]["num"], "")
        self.assertEqual(win.files_data["1"]["meta_source"], "file")
        self.assertFalse(win._rows_can_reload_meta_from_file([0]))
        self.assertTrue(win._rows_can_apply_library_meta([0]))

        # Undo возвращает метаданные библиотеки
        win.undo_stack.undo()
        self.assertEqual(win.files_data["1"]["meta"]["title"], "Библиотечное название")
        self.assertEqual(win.files_data["1"]["meta"]["num"], "2")
        self.assertEqual(win.files_data["1"]["meta_source"], "library")

        # Redo снова возвращает файловые, затем применяем библиотечные явно
        win.undo_stack.redo()
        self.assertEqual(win.files_data["1"]["meta"]["title"], "Файловое название")
        win.apply_library_metadata_rows([0])
        self.assertEqual(win.files_data["1"]["meta"]["title"], "Библиотечное название")
        self.assertEqual(win.files_data["1"]["meta"]["series"], "Библиотечная серия")
        self.assertEqual(win.files_data["1"]["meta_source"], "library")


class TestLanServerOpdsMetadataMerge(unittest.TestCase):
    def test_opds_on_the_fly_conversion_sets_orig_meta_distinct_from_library_meta(self):
        from core.lan_server import LanDeliveryServer, _LanConversionCache

        with tempfile.TemporaryDirectory() as tmp:
            inpx_path = os.path.join(tmp, "lib.inpx")
            with open(inpx_path, "wb") as f:
                f.write(b"PK\x05\x06" + b"\x00" * 18)
            zip_path = os.path.join(tmp, "fb2-001.zip")
            with zipfile.ZipFile(zip_path, "w") as zf:
                zf.writestr("777.fb2", SAMPLE_FB2_BYTES)

            book_row = {
                "id": 777,
                "file": "777",
                "ext": "fb2",
                "folder": "fb2-001.zip",
                "inp_name": "fb2-001",
                "title": "Каталожное название OPDS",
                "author": "Петров Иван Сергеевич",
                "series": "Каталожная серия OPDS",
                "serno": "9",
                "genres": "sf_fantasy",
                "lang": "ru",
                "libid": "777",
            }
            fake_out = os.path.join(tmp, "converted.epub")
            with open(fake_out, "wb") as f:
                f.write(b"epub-data")

            srv = LanDeliveryServer(
                convert_context_provider=lambda: {
                    "fbc_cmd": sys.executable,
                    "fbc_config": "",
                    "base_dir": tmp,
                    "output_format": "epub",
                    "title_style_params": {},
                    "compression": "",
                    "no_cover": False,
                    "library_metadata_policy": "library_priority",
                },
                inpx_path=inpx_path,
            )
            srv._cache = _LanConversionCache()

            captured_data = {}

            def _fake_convert(*_args, **kwargs):
                captured_data.update(_args[3])
                return [fake_out]

            try:
                with mock.patch("core.lan_server.convert_book_file", side_effect=_fake_convert):
                    res_path = srv._convert_inpx_book_on_the_fly(book_row, "epub")
            finally:
                srv._cache.cleanup()

            self.assertEqual(res_path, fake_out)
            self.assertEqual(captured_data["meta"]["title"], "Каталожное название OPDS")
            self.assertEqual(captured_data["meta"]["series"], "Каталожная серия OPDS")
            self.assertEqual(captured_data["meta"]["num"], "9")
            self.assertEqual(captured_data["orig_meta"]["title"], "Старое название")
            self.assertNotEqual(captured_data["meta"], captured_data["orig_meta"])


if __name__ == "__main__":
    unittest.main()
