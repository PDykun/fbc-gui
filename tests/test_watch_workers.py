"""Модульные тесты для core/watch_workers.py (WatchJobWorker и WatchScanWorker)."""

import os
import tempfile
import unittest
from unittest import mock

from core.fb2_processor import ConversionCancelledError
from core.watch_workers import WatchJobWorker, WatchScanWorker

_MINIMAL_FB2 = (
    '<?xml version="1.0" encoding="utf-8"?>'
    '<FictionBook xmlns="http://www.gribuser.ru/xml/fictionbook/2.0">'
    "<description><title-info>"
    "<author><first-name>Иван</first-name><last-name>Иванов</last-name></author>"
    "<book-title>Тестовая книга</book-title>"
    "<lang>ru</lang>"
    "</title-info></description>"
    "<body><section><p>Текст</p></section></body>"
    "</FictionBook>"
).encode()


class TestWatchScanWorker(unittest.TestCase):
    def test_scan_worker_handles_missing_recursive_non_recursive_and_permission_error(self):
        with tempfile.TemporaryDirectory() as td:
            non_rec_dir = os.path.join(td, "flat")
            rec_dir = os.path.join(td, "rec")
            sub_dir = os.path.join(rec_dir, "sub")
            hidden_dir = os.path.join(rec_dir, ".hidden")
            processed_dir = os.path.join(rec_dir, "Processed")
            perm_dir = os.path.join(td, "perm")
            for d in (non_rec_dir, sub_dir, hidden_dir, processed_dir, perm_dir):
                os.makedirs(d, exist_ok=True)

            open(os.path.join(non_rec_dir, "b.fb2"), "wb").close()
            open(os.path.join(non_rec_dir, "a.fb2"), "wb").close()
            open(os.path.join(rec_dir, "root.fb2"), "wb").close()
            open(os.path.join(sub_dir, "nested.fb2"), "wb").close()
            open(os.path.join(hidden_dir, "skip.fb2"), "wb").close()
            open(os.path.join(processed_dir, "skip2.fb2"), "wb").close()

            rules = [
                {"id": "r_miss", "folder": os.path.join(td, "does_not_exist"), "recursive": False},
                {"id": "r_flat", "folder": non_rec_dir, "recursive": False},
                {"id": "r_rec", "folder": rec_dir, "recursive": True},
                {"id": "r_perm", "folder": perm_dir, "recursive": False},
            ]

            emitted = []
            worker = WatchScanWorker(rules, collect_watch_dirs=True)
            worker.scan_finished.connect(emitted.append)

            real_listdir = os.listdir

            def _fake_listdir(path):
                if os.path.abspath(path) == os.path.abspath(perm_dir):
                    raise PermissionError("denied")
                return real_listdir(path)

            with mock.patch("core.watch_workers.os.listdir", side_effect=_fake_listdir):
                worker.run()

            self.assertEqual(len(emitted), 1)
            by_id = {item["rule_id"]: item for item in emitted[0]}

            self.assertEqual(by_id["r_miss"]["status"], "missing")
            self.assertEqual(by_id["r_flat"]["status"], "ok")
            self.assertEqual(
                [os.path.basename(p) for p in by_id["r_flat"]["files"]],
                ["a.fb2", "b.fb2"],
            )
            self.assertEqual(by_id["r_rec"]["status"], "ok")
            rec_names = sorted(os.path.basename(p) for p in by_id["r_rec"]["files"])
            self.assertEqual(rec_names, ["nested.fb2", "root.fb2"])
            self.assertIn(sub_dir, by_id["r_rec"]["watch_dirs"])
            self.assertNotIn(hidden_dir, by_id["r_rec"]["watch_dirs"])
            self.assertNotIn(processed_dir, by_id["r_rec"]["watch_dirs"])
            self.assertEqual(by_id["r_perm"]["status"], "permission_error")


class TestWatchJobWorker(unittest.TestCase):
    def _make_worker(self, rule, filepaths, fbc_cmd, base_dir, base_settings=None, on_output_path=None):
        cfg = os.path.join(base_dir, "config.yaml")
        css = os.path.join(base_dir, "ebook_styles.css")
        fonts = os.path.join(base_dir, "fonts")
        presets = os.path.join(base_dir, "presets")
        os.makedirs(fonts, exist_ok=True)
        os.makedirs(presets, exist_ok=True)
        if not os.path.exists(cfg):
            with open(cfg, "w", encoding="utf-8") as fh:
                fh.write("document:\n  fix_zip: false\n")
        if not os.path.exists(css):
            open(css, "w", encoding="utf-8").close()

        return WatchJobWorker(
            rule,
            filepaths,
            fbc_cmd=fbc_cmd,
            base_config_path=cfg,
            base_css_path=css,
            fonts_dir=fonts,
            presets_dir=presets,
            base_dir=base_dir,
            base_app_settings=base_settings or {"output_format": "epub"},
            on_output_path=on_output_path,
        )

    def test_job_worker_fails_fast_when_fbc_binary_missing_for_fb2(self):
        with tempfile.TemporaryDirectory() as td:
            src = os.path.join(td, "book.fb2")
            with open(src, "wb") as fh:
                fh.write(_MINIMAL_FB2)
            rule = {"id": "r1", "name": "Rule 1", "folder": td, "delivery_mode": "folder"}
            worker = self._make_worker(rule, [src], fbc_cmd=os.path.join(td, "no_fbc"), base_dir=td)
            results = []
            worker.job_finished.connect(results.append)
            worker.run()
            self.assertEqual(len(results), 1)
            self.assertEqual(results[0]["error_count"], 1)
            self.assertEqual(results[0]["errors"][0][0], "fb2cng")

    def test_job_worker_converts_fb2_and_moves_to_processed(self):
        with tempfile.TemporaryDirectory() as td:
            watch_dir = os.path.join(td, "inbox")
            out_dir = os.path.join(td, "out")
            os.makedirs(watch_dir)
            src = os.path.join(watch_dir, "book.fb2")
            with open(src, "wb") as fh:
                fh.write(_MINIMAL_FB2)
            fake_fbc = os.path.join(td, "fbc")
            open(fake_fbc, "wb").close()

            seen_outputs = []
            rule = {
                "id": "r1",
                "name": "Inbox",
                "folder": watch_dir,
                "output_dir": out_dir,
                "delivery_mode": "folder",
                "post_action": "move_processed",
            }
            worker = self._make_worker(
                rule,
                [src],
                fbc_cmd=fake_fbc,
                base_dir=td,
                on_output_path=lambda rid, p: seen_outputs.append((rid, p)),
            )
            results = []
            worker.job_finished.connect(results.append)

            def _fake_convert(_fbc, _cfg, _base, _item, dest_dir, _fmt, _style, **_kw):
                out_fp = os.path.join(dest_dir, "book.epub")
                with open(out_fp, "wb") as fh:
                    fh.write(b"epub")
                return [out_fp]

            with (
                mock.patch(
                    "core.watch_workers._default_prepare_watch_book_item",
                    return_value={"repaired": True, "cleaned": True, "typography_applied": True, "enriched": False, "cover_generated": False, "written_back": False},
                ),
                mock.patch("core.watch_workers.convert_book_file", side_effect=_fake_convert),
                mock.patch("core.watch_workers._resolve_watch_hook", side_effect=lambda _n, d: d),
            ):
                worker.run()

            self.assertEqual(len(results), 1)
            res = results[0]
            self.assertEqual(res["success_count"], 1)
            self.assertEqual(res["error_count"], 0)
            self.assertEqual(res["repaired_count"], 1)
            self.assertEqual(res["cleaned_count"], 1)
            self.assertEqual(res["typography_count"], 1)
            self.assertFalse(res["cancelled"])
            self.assertTrue(os.path.isfile(os.path.join(out_dir, "book.epub")))
            self.assertFalse(os.path.exists(src))
            self.assertTrue(os.path.isfile(res["processed_sources"][0]["moved_to"]))
            self.assertTrue(any(p.endswith("book.epub") for _, p in seen_outputs))

    def test_job_worker_handles_cancel_during_conversion(self):
        with tempfile.TemporaryDirectory() as td:
            src = os.path.join(td, "book.fb2")
            with open(src, "wb") as fh:
                fh.write(_MINIMAL_FB2)
            fake_fbc = os.path.join(td, "fbc")
            open(fake_fbc, "wb").close()

            rule = {"id": "r2", "name": "Cancel", "folder": td, "delivery_mode": "folder"}
            worker = self._make_worker(rule, [src], fbc_cmd=fake_fbc, base_dir=td)
            results = []
            worker.job_finished.connect(results.append)

            def _cancel_convert(*_a, **_kw):
                raise ConversionCancelledError("Cancelled")

            with (
                mock.patch("core.watch_workers._default_prepare_watch_book_item", return_value={}),
                mock.patch("core.watch_workers.convert_book_file", side_effect=_cancel_convert),
                mock.patch("core.watch_workers._resolve_watch_hook", side_effect=lambda _n, d: d),
            ):
                worker.run()

            self.assertEqual(len(results), 1)
            self.assertTrue(results[0]["cancelled"])
            self.assertTrue(os.path.isfile(src))

    def test_job_worker_device_sync_delivery_error_keeps_source_in_place(self):
        with tempfile.TemporaryDirectory() as td:
            src = os.path.join(td, "book.fb2")
            with open(src, "wb") as fh:
                fh.write(_MINIMAL_FB2)
            fake_fbc = os.path.join(td, "fbc")
            open(fake_fbc, "wb").close()

            rule = {
                "id": "r3",
                "name": "Sync",
                "folder": td,
                "delivery_mode": "device_sync",
                "device_sync_mode": "webdav",
                "post_action": "move_processed",
            }
            worker = self._make_worker(rule, [src], fbc_cmd=fake_fbc, base_dir=td)
            results = []
            worker.job_finished.connect(results.append)

            def _fake_convert(_fbc, _cfg, _base, _item, dest_dir, _fmt, _style, **_kw):
                out_fp = os.path.join(dest_dir, "book.epub")
                with open(out_fp, "wb") as fh:
                    fh.write(b"epub")
                return [out_fp]

            with (
                mock.patch("core.watch_workers._default_prepare_watch_book_item", return_value={}),
                mock.patch("core.watch_workers.convert_book_file", side_effect=_fake_convert),
                mock.patch("core.watch_workers._resolve_watch_hook", side_effect=lambda _n, d: d),
                mock.patch(
                    "core.network_delivery.sync_books_to_webdav",
                    side_effect=RuntimeError("WebDAV offline"),
                ),
            ):
                worker.run()

            self.assertEqual(len(results), 1)
            res = results[0]
            self.assertEqual(res["error_count"], 1)
            self.assertEqual(res["processed_sources"][0]["error_stage"], "delivery")
            self.assertEqual(res["processed_sources"][0]["moved_to"], src)
            self.assertTrue(os.path.isfile(src))


if __name__ == "__main__":
    unittest.main()
