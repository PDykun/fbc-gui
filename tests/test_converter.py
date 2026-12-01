"""Unit-тесты convert_book_file: нормализация путей с ведущим '-' перед передачей в argv fbc."""

import os
import tempfile
import unittest
from unittest.mock import patch

import core.fb2.converter as conv_mod
import core.fb2_processor as fp_mod


class TestConverterArgvPathNormalization(unittest.TestCase):
    def test_convert_book_file_normalizes_leading_dash_source_path_to_abspath(self):
        recorded_cmds: list[list[str]] = []

        def _fake_run_proc(cmd, cwd=None, cancel_event=None, **_kwargs):
            recorded_cmds.append(list(cmd))
            out_dir = cmd[-1]
            with open(os.path.join(out_dir, "out.epub"), "wb") as fh:
                fh.write(b"FAKE-EPUB")
            return "", ""

        with tempfile.TemporaryDirectory() as td:
            cfg_path = os.path.join(td, "config.yaml")
            with open(cfg_path, "w", encoding="utf-8") as fh:
                fh.write("document: {}\n")
            dest_dir = os.path.join(td, "out")
            os.makedirs(dest_dir, exist_ok=True)

            dash_name = "-leading-dash-book.fb2"
            dash_abs = os.path.join(td, dash_name)
            with open(dash_abs, "wb") as fh:
                fh.write(b"<FictionBook/>")

            orig_cwd = os.getcwd()
            try:
                os.chdir(td)
                meta = {"title": "Book", "last": "Author"}
                data = {
                    "path": dash_name,  # относительный путь с ведущим '-'
                    "archive_entry": None,
                    "display_name": dash_name,
                    "meta": dict(meta),
                    "orig_meta": dict(meta),
                    "cover_modified": False,
                }
                with (
                    patch.object(fp_mod, "_run_cancellable_process", side_effect=_fake_run_proc),
                    patch.object(conv_mod, "patch_epub_title_classes", return_value=True),
                ):
                    produced = conv_mod.convert_book_file(
                        fbc_cmd="fbc",
                        fbc_config="config.yaml",
                        base_dir=td,
                        data=data,
                        dest_dir=dest_dir,
                        selected_format="epub3",
                        title_style_params={},
                    )
            finally:
                os.chdir(orig_cwd)

            self.assertEqual(len(produced), 1)
            self.assertEqual(len(recorded_cmds), 1)
            cmd = recorded_cmds[0]
            cfg_arg = cmd[cmd.index("--config") + 1]
            src_arg = cmd[-2]
            out_arg = cmd[-1]

            self.assertTrue(os.path.isabs(cfg_arg))
            self.assertTrue(os.path.isabs(src_arg))
            self.assertTrue(os.path.isabs(out_arg))
            self.assertFalse(src_arg.startswith("-"))
            self.assertFalse(out_arg.startswith("-"))
            self.assertEqual(os.path.basename(src_arg), dash_name)


if __name__ == "__main__":
    unittest.main()
