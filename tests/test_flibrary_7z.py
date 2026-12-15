"""Unit tests for compressed FLibrary 7z collections (core/flibrary_7z.py)."""

from __future__ import annotations

import base64
import io
import os
import struct
import sys
import tempfile
import types
import unittest
import zipfile
import zlib
from unittest import mock

from core.flibrary_7z import (
    Flibrary7zError,
    check_flibrary_collection,
    decode_jxl_if_needed,
    detect_image_format,
    extract_entry_from_7z,
    extract_referenced_binary_ids,
    load_flibrary_preview_details,
    materialize_flibrary_book,
    prune_flibrary_cache,
    read_flibrary_cover,
    read_flibrary_images,
    reconstruct_fb2_with_binaries,
    resolve_flibrary_archive_path,
    resolve_flibrary_book_sources,
)


def _make_png_bytes(width: int = 2, height: int = 2) -> bytes:
    def _chunk(tag: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)

    ihdr = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    raw = (b"\x00" + b"\xff\x00\x00" * width) * height
    return b"\x89PNG\r\n\x1a\n" + _chunk(b"IHDR", ihdr) + _chunk(b"IDAT", zlib.compress(raw)) + _chunk(b"IEND", b"")


def _make_jpeg_bytes() -> bytes:
    from PIL import Image

    buf = io.BytesIO()
    Image.new("RGB", (4, 4), (40, 120, 200)).save(buf, format="JPEG")
    return buf.getvalue()


_TINY_PNG = _make_png_bytes()
_TINY_JPEG = _make_jpeg_bytes()
_FAKE_JXL_NAKED = b"\xff\x0a" + b"\x00" * 16
_FAKE_JXL_BOX = b"\x00\x00\x00\x0cJXL \x0d\x0a\x87\x0a" + b"\x00" * 16

_SAMPLE_CUT_FB2 = (
    '<?xml version="1.0" encoding="utf-8"?>'
    '<FictionBook xmlns="http://www.gribuser.ru/xml/fictionbook/2.0" '
    'xmlns:l="http://www.w3.org/1999/xlink">'
    "<description><title-info>"
    "<genre>sf</genre>"
    "<author><first-name>Иван</first-name><last-name>Иванов</last-name></author>"
    "<book-title>Сжатая книга</book-title>"
    "<annotation><p>Аннотация из сжатого 7z архива.</p></annotation>"
    '<coverpage><image l:href="#cover"/></coverpage>'
    "<lang>ru</lang>"
    "</title-info></description>"
    "<body><section>"
    "<p>Текст главы.</p>"
    '<image l:href="#0"/>'
    '<image l:href="#1"/>'
    "</section></body>"
    "</FictionBook>"
).encode()


class _FakePopen:
    """Minimal subprocess.Popen stub returning predefined stdout/stderr chunks."""

    def __init__(self, stdout_data: bytes, stderr_data: bytes = b"", returncode: int = 0) -> None:
        self.stdout = io.BytesIO(stdout_data)
        self.stderr = io.BytesIO(stderr_data)
        self.returncode = returncode
        self.killed = False

    def poll(self) -> int:
        return self.returncode

    def wait(self, timeout: float | None = None) -> int:
        return self.returncode

    def terminate(self) -> None:
        self.killed = True

    def kill(self) -> None:
        self.killed = True


class TestFlibrary7zFormatsAndDecode(unittest.TestCase):
    def test_detect_image_format_magic_bytes(self) -> None:
        self.assertEqual(detect_image_format(_TINY_JPEG), ("jpg", "image/jpeg"))
        self.assertEqual(detect_image_format(_TINY_PNG), ("png", "image/png"))
        self.assertEqual(detect_image_format(b"GIF89a\x01\x00"), ("gif", "image/gif"))
        self.assertEqual(detect_image_format(b"RIFF\x10\x00\x00\x00WEBPVP8 "), ("webp", "image/webp"))
        self.assertEqual(detect_image_format(_FAKE_JXL_NAKED), ("jxl", "image/jxl"))
        self.assertEqual(detect_image_format(_FAKE_JXL_BOX), ("jxl", "image/jxl"))
        self.assertEqual(detect_image_format(b"unknown"), ("bin", "application/octet-stream"))

    def test_decode_jxl_if_needed_passthrough_and_mocked_decode(self) -> None:
        # Non-JXL passes through unchanged
        data, mime = decode_jxl_if_needed(_TINY_JPEG)
        self.assertEqual(data, _TINY_JPEG)
        self.assertEqual(mime, "image/jpeg")

        data_png, mime_png = decode_jxl_if_needed(_TINY_PNG)
        self.assertEqual(data_png, _TINY_PNG)
        self.assertEqual(mime_png, "image/png")

        # JXL RGB -> decoded to JPEG via mocked PIL.Image.open
        from PIL import Image

        rgb_img = Image.new("RGB", (6, 6), (10, 20, 30))
        with (
            mock.patch.dict(sys.modules, {"pillow_jxl": types.SimpleNamespace()}),
            mock.patch("PIL.Image.open", return_value=rgb_img),
        ):
            decoded, decoded_mime = decode_jxl_if_needed(_FAKE_JXL_BOX)
            self.assertEqual(decoded_mime, "image/jpeg")
            self.assertTrue(decoded.startswith(b"\xff\xd8\xff"))

        # JXL RGBA -> decoded to PNG preserving alpha
        rgba_img = Image.new("RGBA", (6, 6), (10, 20, 30, 128))
        with (
            mock.patch.dict(sys.modules, {"pillow_jxl": types.SimpleNamespace()}),
            mock.patch("PIL.Image.open", return_value=rgba_img),
        ):
            decoded_a, decoded_a_mime = decode_jxl_if_needed(_FAKE_JXL_NAKED)
            self.assertEqual(decoded_a_mime, "image/png")
            self.assertTrue(decoded_a.startswith(b"\x89PNG\r\n\x1a\n"))

        # Without JXL decoder -> returns empty safely without raising
        with mock.patch.dict(sys.modules, {"pillow_jxl": None}):
            raw_out, raw_mime = decode_jxl_if_needed(_FAKE_JXL_BOX)
            self.assertEqual(raw_out, b"")
            self.assertEqual(raw_mime, "")


class TestFlibrary7zExtractionAndReconstruction(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="fbc_flibrary_7z_")
        self.root = self._tmp.name
        self.inpx_path = os.path.join(self.root, "flibusta_7z.inpx")
        with zipfile.ZipFile(self.inpx_path, "w") as zf:
            zf.writestr("fb2-0001-0002.inp", b"")
        self.archive_7z = os.path.join(self.root, "fb2-0001-0002.7z")
        with open(self.archive_7z, "wb") as fh:
            fh.write(b"7z\xbc\xaf\x27\x1c" + b"\x00" * 32)
        os.makedirs(os.path.join(self.root, "covers"), exist_ok=True)
        os.makedirs(os.path.join(self.root, "images"), exist_ok=True)
        self.covers_zip = os.path.join(self.root, "covers", "fb2-0001-0002.zip")
        with zipfile.ZipFile(self.covers_zip, "w", compression=zipfile.ZIP_STORED) as zf:
            zf.writestr("807908", _TINY_JPEG)
        self.images_zip = os.path.join(self.root, "images", "fb2-0001-0002.zip")
        with zipfile.ZipFile(self.images_zip, "w", compression=zipfile.ZIP_STORED) as zf:
            zf.writestr("807908/0", _TINY_PNG)
            zf.writestr("807908/1", _TINY_JPEG)

        self.book_row = {
            "folder": "fb2-0001-0002.zip",
            "file": "807908",
            "ext": "fb2",
            "title": "Сжатая книга",
            "author": "Иванов Иван",
        }

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_extract_entry_from_7z_success_and_size_limit(self) -> None:
        with (
            mock.patch("core.flibrary_7z.find_7z_executable", return_value="/usr/bin/7zz"),
            mock.patch("subprocess.Popen", return_value=_FakePopen(_SAMPLE_CUT_FB2)) as mock_popen,
        ):
            out = extract_entry_from_7z(self.archive_7z, "807908.fb2")
            self.assertEqual(out, _SAMPLE_CUT_FB2)
            args, kwargs = mock_popen.call_args
            self.assertEqual(args[0][0], "/usr/bin/7zz")
            self.assertNotIn("shell", kwargs)

        # Rejects path traversal entry name
        with self.assertRaises(ValueError):
            extract_entry_from_7z(self.archive_7z, "../evil.fb2")

        # Enforces max_bytes limit and kills subprocess
        big_proc = _FakePopen(b"A" * 4096)
        with (
            mock.patch("core.flibrary_7z.find_7z_executable", return_value="/usr/bin/7zz"),
            mock.patch("subprocess.Popen", return_value=big_proc),
        ):
            with self.assertRaises(Flibrary7zError):
                extract_entry_from_7z(self.archive_7z, "807908.fb2", max_bytes=128)
            self.assertTrue(big_proc.killed)

    def test_resolve_archive_sidecars_and_reconstruct_fb2(self) -> None:
        arch, stem = resolve_flibrary_archive_path(self.inpx_path, self.book_row)
        self.assertEqual(os.path.realpath(arch or ""), os.path.realpath(self.archive_7z))
        self.assertEqual(stem, "fb2-0001-0002")

        cov_bytes, cov_mime = read_flibrary_cover(self.inpx_path, stem, "807908", archive_path=arch)
        self.assertEqual(cov_bytes, _TINY_JPEG)
        self.assertEqual(cov_mime, "image/jpeg")

        imgs = read_flibrary_images(self.inpx_path, stem, "807908", {"0", "1"}, archive_path=arch)
        self.assertEqual(sorted(imgs.keys()), ["0", "1"])
        self.assertEqual(imgs["0"][1], "image/png")
        self.assertEqual(imgs["1"][1], "image/jpeg")

        refs = extract_referenced_binary_ids(_SAMPLE_CUT_FB2)
        self.assertEqual(refs, ["cover", "0", "1"])

        rebuilt = reconstruct_fb2_with_binaries(
            _SAMPLE_CUT_FB2,
            cover_data=(cov_bytes, cov_mime),
            images_map=imgs,
        )
        rebuilt_text = rebuilt.decode("utf-8")
        self.assertIn('id="cover"', rebuilt_text)
        self.assertIn('id="0"', rebuilt_text)
        self.assertIn('id="1"', rebuilt_text)
        rebuilt_compact = rebuilt_text.replace("\n", "")
        self.assertIn(base64.b64encode(_TINY_JPEG).decode("ascii"), rebuilt_compact)
        self.assertIn(base64.b64encode(_TINY_PNG).decode("ascii"), rebuilt_compact)
        self.assertTrue(rebuilt_text.strip().endswith("</FictionBook>"))

    def test_load_preview_materialize_cache_prune_and_resolve_sources(self) -> None:
        with (
            mock.patch("core.flibrary_7z.find_7z_executable", return_value="/usr/bin/7zz"),
            mock.patch("subprocess.Popen", side_effect=lambda *_a, **_kw: _FakePopen(_SAMPLE_CUT_FB2)),
        ):
            details = load_flibrary_preview_details(self.inpx_path, self.book_row)
            self.assertIn("Аннотация из сжатого 7z архива.", details["annotation"])
            self.assertEqual(details["cover_bytes"], _TINY_JPEG)
            self.assertEqual(details["archive_entry"], "807908.fb2")

            cache_dir = os.path.join(self.root, "cache")
            mat_entry = materialize_flibrary_book(
                self.inpx_path,
                self.book_row,
                cache_dir=cache_dir,
            )
            self.assertIsNotNone(mat_entry)
            assert mat_entry is not None
            mat_path = mat_entry["path"]
            self.assertTrue(os.path.isfile(mat_path))
            self.assertTrue(mat_path.endswith(".fb2"))
            self.assertIsNone(mat_entry["archive_entry"])
            with open(mat_path, "rb") as fh:
                content = fh.read()
            self.assertIn(b'id="cover"', content)
            self.assertIn(b'id="0"', content)

            # resolve_flibrary_book_sources returns archive_entry=None for materialized FB2
            entries, missing = resolve_flibrary_book_sources(
                self.inpx_path,
                [self.book_row],
                cache_dir=cache_dir,
            )
            self.assertEqual(missing, [])
            self.assertEqual(len(entries), 1)
            self.assertIsNone(entries[0]["archive_entry"])
            self.assertTrue(os.path.isfile(entries[0]["path"]))

            # Cache prune keeps within max_files
            extra_fb2 = os.path.join(cache_dir, "extra_old.fb2")
            with open(extra_fb2, "wb") as fh:
                fh.write(b"<FictionBook/>")
            os.utime(extra_fb2, (1000, 1000))
            removed = prune_flibrary_cache(cache_dir, max_files=1, max_bytes=10 * 1024 * 1024)
            self.assertEqual(removed, 1)
            self.assertFalse(os.path.exists(extra_fb2))

    def test_check_flibrary_collection(self) -> None:
        with (
            mock.patch("core.flibrary_7z.find_7z_executable", return_value="/usr/bin/7zz"),
            mock.patch("core.flibrary_7z.is_jxl_decoder_available", return_value=True),
        ):
            res = check_flibrary_collection(self.inpx_path)
            self.assertTrue(res.ok)
            self.assertTrue(res.inpx_exists)
            self.assertEqual(res.archives_7z_count, 1)
            self.assertEqual(res.covers_zip_count, 1)
            self.assertEqual(res.images_zip_count, 1)
            self.assertTrue(res.jxl_available)

        with mock.patch("core.flibrary_7z.find_7z_executable", return_value=None):
            res_missing = check_flibrary_collection(self.inpx_path)
            self.assertFalse(res_missing.ok)
            self.assertIsNone(res_missing.seven_zip_path)

    def test_library_task_runner_signals_cancel_event_on_supersede_and_drain(self) -> None:
        import threading

        from ui.controllers.library_task_runner import LibraryTaskRunner

        class _DummySignal:
            def __init__(self) -> None:
                self._cbs = []

            def connect(self, cb) -> None:
                self._cbs.append(cb)

        class _StubWorker:
            def __init__(self, work, parent=None) -> None:
                self.work = work
                self.finished_task = _DummySignal()
                self.finished = _DummySignal()
                self._running = False

            def start(self) -> None:
                self._running = True

            def isRunning(self) -> bool:
                return self._running

            def wait(self, _ms: int = 0) -> bool:
                self._running = False
                return True

            def deleteLater(self) -> None:
                pass

        host = types.SimpleNamespace(_closing=False)
        runner = LibraryTaskRunner(host, bg_worker_factory=lambda: _StubWorker)

        ev1 = threading.Event()
        ev2 = threading.Event()
        self.assertTrue(runner.run_latest_query("preview", lambda: None, lambda _r, _e: None, cancel_event=ev1))
        self.assertFalse(ev1.is_set())

        # Starting a newer preview query immediately cancels the previous one
        self.assertTrue(runner.run_latest_query("preview", lambda: None, lambda _r, _e: None, cancel_event=ev2))
        self.assertTrue(ev1.is_set())
        self.assertFalse(ev2.is_set())

        # Draining all workers signals any remaining active cancel event
        runner.drain_all_workers()
        self.assertTrue(ev2.is_set())

    def test_flibrary_fallback_for_zip_archives_in_separate_books_dir(self):
        import base64

        png_1x1 = (
            b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01"
            b"\x08\x02\x00\x00\x00\x90wS\xde\x00\x00\x00\x0cIDATx\x9cc\xf8\xcf\xc0"
            b"\x00\x00\x03\x01\x01\x00\x18\xdd\x8d\xb0\x00\x00\x00\x00IEND\xaeB`\x82"
        )
        fb2_with_cover = (
            '<?xml version="1.0" encoding="utf-8"?>'
            '<FictionBook xmlns="http://www.gribuser.ru/xml/fictionbook/2.0" '
            'xmlns:l="http://www.w3.org/1999/xlink">'
            "<description><title-info>"
            "<book-title>ZIP книга в FLibrary</book-title>"
            "<annotation><p>Аннотация из ZIP.</p></annotation>"
            '<coverpage><image l:href="#cover.png"/></coverpage>'
            "</title-info></description>"
            "<body><section><p>Текст.</p></section></body>"
            '<binary id="cover.png" content-type="image/png">'
            f"{base64.b64encode(png_1x1).decode('ascii')}</binary>"
            "</FictionBook>"
        ).encode()
        fb2_without_cover = (
            '<?xml version="1.0" encoding="utf-8"?>'
            '<FictionBook xmlns="http://www.gribuser.ru/xml/fictionbook/2.0">'
            "<description><title-info>"
            "<book-title>ZIP с внешней обложкой</book-title>"
            "<annotation><p>Аннотация 2.</p></annotation>"
            "</title-info></description>"
            "<body><section><p>Текст.</p></section></body>"
            "</FictionBook>"
        ).encode()

        with tempfile.TemporaryDirectory() as tmp:
            idx_dir = os.path.join(tmp, "inpx_dir")
            books_dir = os.path.join(tmp, "books_zip_dir")
            covers_dir = os.path.join(books_dir, "covers")
            cache_dir = os.path.join(tmp, "cache")
            os.makedirs(idx_dir, exist_ok=True)
            os.makedirs(covers_dir, exist_ok=True)

            inpx_path = os.path.join(idx_dir, "flibusta.inpx")
            with zipfile.ZipFile(inpx_path, "w") as zf:
                zf.writestr("version.info", "20261215")

            zip_path = os.path.join(books_dir, "fb2-001.zip")
            with zipfile.ZipFile(zip_path, "w") as zf:
                zf.writestr("100.fb2", fb2_with_cover)
                zf.writestr("101.fb2", fb2_without_cover)

            with zipfile.ZipFile(os.path.join(covers_dir, "fb2-001.zip"), "w") as zf:
                zf.writestr("101.png", png_1x1)

            # 1. Встроенная обложка в FB2 внутри ZIP (даже если folder в INPX указан с .7z)
            book1 = {"folder": "fb2-001.7z", "file": "100", "ext": "fb2", "title": "Книга 1"}
            d1 = load_flibrary_preview_details(inpx_path, book1, books_dir=books_dir)
            self.assertTrue(d1["found"])
            self.assertIn("Аннотация из ZIP.", d1["annotation"])
            self.assertEqual(d1["cover_bytes"], png_1x1)

            # 2. Внешняя обложка в covers/fb2-001.zip при книге в ZIP без встроенного <binary>
            book2 = {"folder": "fb2-001.zip", "file": "101", "ext": "fb2", "title": "Книга 2"}
            d2 = load_flibrary_preview_details(inpx_path, book2, books_dir=books_dir)
            self.assertTrue(d2["found"])
            self.assertIn("Аннотация 2.", d2["annotation"])
            self.assertEqual(d2["cover_bytes"], png_1x1)

            # 3. Пакетное разрешение источников находит книги из ZIP в books_dir
            resolved, missing = resolve_flibrary_book_sources(
                inpx_path, [book1, book2], cache_dir=cache_dir, books_dir=books_dir
            )
            self.assertEqual(len(resolved), 2)
            self.assertEqual(missing, [])
            self.assertEqual(os.path.realpath(resolved[0]["path"]), os.path.realpath(zip_path))


if __name__ == "__main__":
    unittest.main()
