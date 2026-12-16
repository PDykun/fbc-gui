"""Тесты режима сохранения исходного имени файла в конвертере, органайзере и библиотеках."""

from __future__ import annotations

import os
import tempfile
import unittest
from unittest.mock import patch

from core.config_defaults import DEFAULT_TITLE_META_TEMPLATE, get_default_app_settings
from core.fb2.converter import convert_book_file
from core.fb2.organizer import plan_organize_fb2_files
from core.fb2.templates import extract_source_filename_stem, simulate_fbc_target
from core.fbc_yaml_config import update_fbc_config_file
from core.online_libraries import (
    FILENAME_MODE_ORIGINAL,
    FILENAME_MODE_SETTINGS,
    FILENAME_MODE_TEMPLATE,
    LibrarySourceConfig,
    OnlineLibraryCatalogIndex,
    OnlineLibraryDownloadManager,
    RemoteBook,
    build_book_target_path,
    extract_filename_from_content_disposition,
    extract_filename_from_url,
    organize_local_folder_books,
)
from core.online_libraries.base import OnlineLibraryProvider


class TestKeepOriginalFilenameConverter(unittest.TestCase):
    """Тесты режима filename_mode='keep' в конфиге fb2cng, шаблонах, конвертере и органайзере."""

    def test_yaml_config_writes_empty_output_name_template_and_preserves_title_template(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg_path = os.path.join(tmp, "fbc_config.yaml")
            css_path = os.path.join(tmp, "style.css")
            with open(cfg_path, "w", encoding="utf-8") as f:
                f.write("document:\n  metainformation:\n    title_template: '{title}'\n")
            with open(css_path, "w", encoding="utf-8") as f:
                f.write("body {}")

            settings = get_default_app_settings()
            settings["filename_mode"] = "keep"
            settings["title_template_mode"] = "filename"

            ok = update_fbc_config_file(cfg_path, css_path, settings)
            self.assertTrue(ok)

            from core.fbc_yaml_config import _create_yaml

            yaml = _create_yaml()
            with open(cfg_path, encoding="utf-8") as f:
                parsed = yaml.load(f)
            self.assertEqual(parsed["document"]["output_name_template"], "")
            self.assertEqual(
                str(parsed["document"]["metainformation"]["title_template"]).strip(),
                DEFAULT_TITLE_META_TEMPLATE.strip(),
            )

            # Переключение обратно на default возвращает непустой шаблон output_name_template
            settings["filename_mode"] = "default"
            self.assertTrue(update_fbc_config_file(cfg_path, css_path, settings))
            with open(cfg_path, encoding="utf-8") as f:
                parsed_default = yaml.load(f)
            self.assertTrue(bool(str(parsed_default["document"]["output_name_template"]).strip()))

    def test_extract_source_filename_stem_and_simulate_target(self):
        self.assertEqual(extract_source_filename_stem("my_book.fb2"), "my_book")
        self.assertEqual(extract_source_filename_stem("my_book.fb2.zip"), "my_book")
        self.assertEqual(
            extract_source_filename_stem("archive.zip", archive_entry="sub/dir/chapter_01.fb2"),
            "chapter_01",
        )
        self.assertEqual(extract_source_filename_stem("vol_1.cbz"), "vol_1")

        meta = {"first": "Иван", "mid": "", "last": "Иванов", "title": "Тест", "series": "Цикл", "num": "1"}
        res = simulate_fbc_target(
            meta,
            output_format="epub",
            filename_mode="keep",
            source_name="/books/orig_file_42.fb2.zip",
        )
        self.assertEqual(res, "orig_file_42.epub")

        # Фолбэк на дефолтный шаблон, если исходное имя не передано
        fallback = simulate_fbc_target(meta, output_format="epub", filename_mode="keep")
        self.assertIn("Тест", fallback)
        self.assertTrue(fallback.endswith(".epub"))

    def test_convert_book_file_preserves_original_stem_in_temp_fb2(self):
        with tempfile.TemporaryDirectory() as tmp:
            src_fb2 = os.path.join(tmp, "Original_Book_Name.fb2")
            xml = (
                '<?xml version="1.0" encoding="utf-8"?>'
                "<FictionBook><description><title-info>"
                "<book-title>Other Title</book-title>"
                "</title-info></description><body><p>Hello</p></body></FictionBook>"
            )
            with open(src_fb2, "w", encoding="utf-8") as f:
                f.write(xml)

            captured_cmd: list[str] = []

            class _FakePopen:
                returncode = 0

                def __init__(self, cmd, **_kwargs):
                    captured_cmd.extend(cmd)
                    # Имитируем выходной файл рядом с dest_dir
                    out_idx = cmd.index("convert")
                    out_dir_arg = cmd[-1]
                    self._out = os.path.join(out_dir_arg, "Original_Book_Name.epub")
                    os.makedirs(out_dir_arg, exist_ok=True)
                    with open(self._out, "wb") as out_f:
                        out_f.write(b"EPUB")
                    _ = out_idx

                def communicate(self, timeout=None):
                    return ("", "")

                def poll(self):
                    return 0

            data = {
                "path": src_fb2,
                "archive_entry": None,
                "source_format": "fb2",
                "meta": {"title": "Other Title", "first": "", "mid": "", "last": ""},
                "orig_meta": {"title": "Other Title", "first": "", "mid": "", "last": ""},
                "cover_bytes": None,
                "cover_mime": None,
                "cover_modified": False,
                "content_modified": True,
                "cleaned_xml_path": src_fb2,
            }
            out_dir = os.path.join(tmp, "out")
            os.makedirs(out_dir, exist_ok=True)
            with patch("core.fb2.converter.subprocess.Popen", side_effect=_FakePopen):
                res = convert_book_file(
                    fbc_cmd="/usr/bin/false",
                    fbc_config=os.path.join(tmp, "cfg.yaml"),
                    base_dir=tmp,
                    data=data,
                    dest_dir=out_dir,
                    selected_format="epub",
                    title_style_params={},
                )
            self.assertTrue(res[0])
            fb2_args = [a for a in captured_cmd if a.endswith(".fb2")]
            self.assertTrue(fb2_args)
            self.assertEqual(os.path.basename(fb2_args[0]), "Original_Book_Name.fb2")

    def test_plan_organize_fb2_files_keep_mode(self):
        with tempfile.TemporaryDirectory() as tmp:
            src = os.path.join(tmp, "raw_input_777.fb2.zip")
            with open(src, "wb") as f:
                f.write(b"PK\x05\x06" + b"\x00" * 18)
            items = [
                {
                    "path": src,
                    "archive_entry": None,
                    "meta": {"first": "Лев", "mid": "", "last": "Толстой", "title": "Война и мир"},
                }
            ]
            dest_root = os.path.join(tmp, "organized")
            plan = plan_organize_fb2_files(items, dest_root, pattern_mode="flat", filename_mode="keep")
            self.assertEqual(len(plan), 1)
            self.assertEqual(os.path.basename(plan[0]["dst_path"]), "raw_input_777.fb2.zip")


class TestOnlineLibraryOriginalFilename(unittest.TestCase):
    """Тесты режима FILENAME_MODE_ORIGINAL и FILENAME_MODE_SETTINGS + keep для библиотек."""

    def test_extract_filename_helpers_sanitize_and_decode(self):
        # RFC 5987 UTF-8
        cd_utf8 = "attachment; filename*=UTF-8''%D0%92%D0%BE%D0%B9%D0%BD%D0%B0_%D0%B8_%D0%BC%D0%B8%D1%80.fb2.zip"
        self.assertEqual(extract_filename_from_content_disposition(cd_utf8), "Война_и_мир.fb2.zip")

        # Path traversal sanitization
        cd_evil = 'attachment; filename="../../etc/passwd.fb2"'
        self.assertEqual(extract_filename_from_content_disposition(cd_evil), "passwd.fb2")

        # URL extraction: good filename vs generic endpoint
        self.assertEqual(
            extract_filename_from_url("https://cdn.example.test/files/dune_1965.epub?token=abc"),
            "dune_1965.epub",
        )
        self.assertEqual(
            extract_filename_from_url("https://api.example.test/v1/books/12345/download?type=fb2"),
            "",
        )

    def test_build_book_target_path_original_root_folder_no_subfolders(self):
        with tempfile.TemporaryDirectory() as tmp:
            book = RemoteBook(
                source_id="lr1",
                remote_id="999",
                title="Война и мир",
                authors=("Лев Толстой",),
                series="Классика",
                series_index="1",
            )
            target = build_book_target_path(
                book,
                tmp,
                ext_or_format="fb2",
                path_template="{author}/{series}/{title}",
                filename_mode=FILENAME_MODE_ORIGINAL,
                original_filename="tolstoy_999.fb2.zip",
            )
            # Файл должен лежать строго в корне storage_root без подпапок
            self.assertEqual(os.path.dirname(target), os.path.abspath(tmp))
            self.assertEqual(os.path.basename(target), "tolstoy_999.fb2")

    def test_build_book_target_path_settings_mode_with_app_keep(self):
        with tempfile.TemporaryDirectory() as tmp:
            book = RemoteBook(
                source_id="lr1",
                remote_id="101",
                title="Дюна",
                authors=("Фрэнк Герберт",),
            )
            target = build_book_target_path(
                book,
                tmp,
                ext_or_format="epub",
                path_template="{author}/{title}",
                filename_mode=FILENAME_MODE_SETTINGS,
                app_filename_mode="keep",
                original_filename="herbert_dune_orig.epub",
            )
            # В режиме FILENAME_MODE_SETTINGS + app_filename_mode="keep" папки шаблона сохраняются, имя — исходное
            self.assertEqual(os.path.basename(target), "herbert_dune_orig.epub")
            self.assertEqual(os.path.basename(os.path.dirname(target)), "Фрэнк Герберт")

    def test_download_manager_original_mode_uses_server_filename_and_handles_collisions(self):
        with tempfile.TemporaryDirectory() as tmp:
            db_path = os.path.join(tmp, "cache.sqlite")
            dl_dir = os.path.join(tmp, "books")
            src = LibrarySourceConfig(
                source_id="litres_orig",
                name="Litres Orig",
                provider_type="litres",
                filename_mode=FILENAME_MODE_ORIGINAL,
            )
            b1 = RemoteBook(source_id=src.source_id, remote_id="1001", title="Книга 1", available_formats=("fb2",))
            b2 = RemoteBook(source_id=src.source_id, remote_id="1002", title="Книга 2", available_formats=("fb2",))
            index = OnlineLibraryCatalogIndex(db_path)
            index.upsert_books(src.source_id, [b1, b2])

            class _MockServerFilenameProvider(OnlineLibraryProvider):
                def check_session(self):
                    return True, "ok"

                def sync_catalog(self, **_kwargs):
                    return [], None

                def download_book(self, book, dest_path, **_kwargs):
                    # Оба ответа сервера возвращают одинаковое имя файла — проверяем защиту от коллизии
                    self._record_download_filename(dest_path, "shared_original.fb2")
                    payload = (
                        f'<?xml version="1.0" encoding="utf-8"?>'
                        f"<FictionBook><body><p>{book.remote_id}</p></body></FictionBook>"
                    ).encode()
                    with open(dest_path, "wb") as out_f:
                        out_f.write(payload)
                    return dest_path, "fb2"

            provider = _MockServerFilenameProvider(src)
            mgr = OnlineLibraryDownloadManager(
                provider=provider,
                catalog_index=index,
                storage_root=dl_dir,
                filename_mode=FILENAME_MODE_ORIGINAL,
                max_workers=1,
                min_request_interval=0.0,
            )
            summary = mgr.download_books([b1, b2])
            self.assertEqual(summary.downloaded, 2)
            self.assertEqual(summary.failed, 0)

            paths = [t.local_path for t in summary.tasks]
            for p in paths:
                self.assertEqual(os.path.dirname(p), os.path.abspath(dl_dir))
                self.assertTrue(os.path.isfile(p))
            basenames = sorted(os.path.basename(p) for p in paths)
            self.assertEqual(basenames, ["shared_original (2).fb2", "shared_original.fb2"])

    def test_organize_local_folder_books_original_flattens_to_root(self):
        with tempfile.TemporaryDirectory() as tmp:
            sub = os.path.join(tmp, "Author", "Series")
            os.makedirs(sub, exist_ok=True)
            nested_file = os.path.join(sub, "keep_my_name.fb2")
            with open(nested_file, "w", encoding="utf-8") as f:
                f.write("<FictionBook><body><p>hi</p></body></FictionBook>")

            src = LibrarySourceConfig(
                source_id="local_1",
                name="Local",
                provider_type="local_folder",
                custom_dir=tmp,
                filename_mode=FILENAME_MODE_ORIGINAL,
            )
            book = RemoteBook(
                source_id=src.source_id,
                remote_id="Author/Series/keep_my_name.fb2",
                title="Ignored Title",
                authors=("Some Author",),
                local_path=nested_file,
                local_format="fb2",
                available_formats=("fb2",),
            )
            summary = organize_local_folder_books(src, [book], catalog_index=None)
            self.assertEqual(summary.moved, 1)
            self.assertEqual(summary.failed, 0)
            expected = os.path.join(tmp, "keep_my_name.fb2")
            self.assertTrue(os.path.isfile(expected))
            self.assertFalse(os.path.exists(nested_file))


class TestKeepOriginalFilenameUi(unittest.TestCase):
    """Offscreen-тесты UI для новых опций в Настройках и диалоге сетевой библиотеки."""

    @classmethod
    def setUpClass(cls):
        from PyQt6.QtWidgets import QApplication

        cls._app = QApplication.instance() or QApplication([])

    def test_online_library_dialog_original_mode_toggle_and_save(self):
        from ui.dialogs.online_library_dialog import OnlineLibrarySourceDialog

        src = LibrarySourceConfig(
            source_id="lr_ui",
            name="Litres UI",
            provider_type="litres",
            filename_mode=FILENAME_MODE_ORIGINAL,
        )
        dlg = OnlineLibrarySourceDialog(None, source=src)
        try:
            idx = dlg.filename_mode_combo.findData(FILENAME_MODE_ORIGINAL)
            self.assertGreaterEqual(idx, 0)
            self.assertEqual(dlg.filename_mode_combo.currentData(), FILENAME_MODE_ORIGINAL)
            self.assertTrue(dlg.template_edit.isHidden())
            self.assertFalse(dlg.template_preview_lbl.isHidden())

            # Переключение обратно на шаблон показывает поле шаблона
            idx_tpl = dlg.filename_mode_combo.findData(FILENAME_MODE_TEMPLATE)
            dlg.filename_mode_combo.setCurrentIndex(idx_tpl)
            self.assertFalse(dlg.template_edit.isHidden())
        finally:
            dlg.deleteLater()

    def test_locales_have_keep_and_original_keys_with_parity(self):
        import json

        with open("locales/ru.json", encoding="utf-8") as f:
            ru = json.load(f)
        with open("locales/en.json", encoding="utf-8") as f:
            en = json.load(f)
        self.assertIn("opt_fn_keep", ru["settings"])
        self.assertIn("opt_fn_keep", en["settings"])
        self.assertIn("fn_mode_original", ru["online_lib"])
        self.assertIn("fn_mode_original", en["online_lib"])
        self.assertIn("preview_original_path", ru["online_lib"])
        self.assertIn("preview_original_path", en["online_lib"])


if __name__ == "__main__":
    unittest.main()
