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
    clear_flibrary_annotations_cache,
    decode_jxl_if_needed,
    detect_image_format,
    extract_entry_from_7z,
    extract_referenced_binary_ids,
    load_flibrary_preview_details,
    materialize_flibrary_book,
    prune_flibrary_cache,
    read_flibrary_annotation,
    read_flibrary_cover,
    read_flibrary_images,
    reconstruct_fb2_with_binaries,
    resolve_flibrary_archive_path,
    resolve_flibrary_book_sources,
    resolve_flibrary_extra_sources,
)
from core.online_libraries import (
    FLIBRARY_EXTRA_ANNOTATIONS,
    FLIBRARY_EXTRA_COMPILATIONS,
    FLIBRARY_EXTRA_COVERS_DIR,
    FLIBRARY_EXTRA_IMAGES_DIR,
    FLIBRARY_EXTRA_REVIEWS_DIR,
    PROVIDER_INPX,
    PROVIDER_INPX_7Z,
    PROVIDER_OPDS,
    LibrarySourceConfig,
)
from core.online_libraries.export_import import (
    export_libraries_config,
    parse_libraries_import_file,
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
            mock.patch("core.flibrary.sevenzip.find_7z_executable", return_value="/usr/bin/7zz"),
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
            mock.patch("core.flibrary.sevenzip.find_7z_executable", return_value="/usr/bin/7zz"),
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
            mock.patch("core.flibrary.sevenzip.find_7z_executable", return_value="/usr/bin/7zz"),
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
            mock.patch("core.flibrary.sevenzip.find_7z_executable", return_value="/usr/bin/7zz"),
            mock.patch("core.flibrary.sevenzip.is_jxl_decoder_available", return_value=True),
        ):
            res = check_flibrary_collection(self.inpx_path)
            self.assertTrue(res.ok)
            self.assertTrue(res.inpx_exists)
            self.assertEqual(res.archives_7z_count, 1)
            self.assertEqual(res.covers_zip_count, 1)
            self.assertEqual(res.images_zip_count, 1)
            self.assertTrue(res.jxl_available)

        with mock.patch("core.flibrary.sevenzip.find_7z_executable", return_value=None):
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


class TestFlibraryExtraSourcesStage1(unittest.TestCase):
    def setUp(self) -> None:
        clear_flibrary_annotations_cache()
        self._tmp = tempfile.TemporaryDirectory(prefix="fbc_flibrary_extra_")
        self.root = self._tmp.name
        self.inpx_path = os.path.join(self.root, "flibusta.inpx")
        with zipfile.ZipFile(self.inpx_path, "w") as zf:
            zf.writestr("fb2-0001-0002.inp", b"")
        self.archive_7z = os.path.join(self.root, "fb2-0001-0002.7z")
        with open(self.archive_7z, "wb") as fh:
            fh.write(b"7z\xbc\xaf\x27\x1c" + b"\x00" * 32)
        self.book_row = {
            "folder": "fb2-0001-0002.7z",
            "file": "807908",
            "ext": "fb2",
            "title": "Сжатая книга",
        }

    def tearDown(self) -> None:
        clear_flibrary_annotations_cache()
        self._tmp.cleanup()

    def test_model_extra_sources_roundtrip_and_export_import_validation(self) -> None:
        cfg = LibrarySourceConfig(
            source_id="fl1",
            provider_type=PROVIDER_INPX_7Z,
            name="FLibrary",
            custom_dir=self.inpx_path,
            extra_sources={
                FLIBRARY_EXTRA_ANNOTATIONS: "/tmp/missing_ann.zip",
                "unknown_key": "/tmp/ignored",
            },
            extra_sources_disabled=(FLIBRARY_EXTRA_REVIEWS_DIR, "unknown_disabled"),
        )
        self.assertEqual(cfg.extra_sources, {FLIBRARY_EXTRA_ANNOTATIONS: "/tmp/missing_ann.zip"})
        self.assertEqual(cfg.extra_sources_disabled, (FLIBRARY_EXTRA_REVIEWS_DIR,))

        data = cfg.to_dict()
        restored = LibrarySourceConfig.from_dict(data)
        self.assertEqual(restored.extra_sources, cfg.extra_sources)
        self.assertEqual(restored.extra_sources_disabled, cfg.extra_sources_disabled)

        # Non-INPX providers strip extra_sources cleanly
        opds_cfg = LibrarySourceConfig(
            source_id="opds1",
            provider_type=PROVIDER_OPDS,
            name="OPDS",
            url="https://example.com/opds",
            extra_sources={FLIBRARY_EXTRA_ANNOTATIONS: "/tmp/a.zip"},
            extra_sources_disabled=(FLIBRARY_EXTRA_COVERS_DIR,),
        )
        self.assertEqual(opds_cfg.extra_sources, {})
        self.assertEqual(opds_cfg.extra_sources_disabled, ())

        # Export & import detects missing custom extra_sources path
        from core.online_libraries.services import serialize_online_library_sources

        json_path = os.path.join(self.root, "libs.json")
        export_libraries_config(json_path, {"online_libraries": serialize_online_library_sources([cfg])})
        preview = parse_libraries_import_file(json_path)
        self.assertEqual(len(preview.sources), 1)
        self.assertTrue(any(path == "/tmp/missing_ann.zip" for _name, path in preview.missing_paths))

    def test_resolve_extra_sources_auto_manual_invalid_and_disabled(self) -> None:
        os.makedirs(os.path.join(self.root, "covers"), exist_ok=True)
        os.makedirs(os.path.join(self.root, "reviews"), exist_ok=True)
        ann_zip = os.path.join(self.root, "flibusta-annotations.zip")
        with zipfile.ZipFile(ann_zip, "w") as zf:
            zf.writestr("dummy.xml", "<folder/>")
        comp_7z = os.path.join(self.root, "compilations.7z")
        with open(comp_7z, "wb") as fh:
            fh.write(b"7z")

        custom_images = os.path.join(self.root, "my_images")
        os.makedirs(custom_images, exist_ok=True)

        resolved = resolve_flibrary_extra_sources(
            self.inpx_path,
            extra_sources={
                FLIBRARY_EXTRA_IMAGES_DIR: custom_images,
                FLIBRARY_EXTRA_COMPILATIONS: os.path.join(self.root, "does_not_exist.7z"),
            },
            extra_sources_disabled=(FLIBRARY_EXTRA_REVIEWS_DIR,),
        )
        self.assertEqual(resolved[FLIBRARY_EXTRA_COVERS_DIR].mode, "auto")
        self.assertTrue(resolved[FLIBRARY_EXTRA_COVERS_DIR].exists)
        self.assertEqual(resolved[FLIBRARY_EXTRA_IMAGES_DIR].mode, "manual")
        self.assertEqual(
            os.path.realpath(resolved[FLIBRARY_EXTRA_IMAGES_DIR].path),
            os.path.realpath(custom_images),
        )
        self.assertEqual(resolved[FLIBRARY_EXTRA_ANNOTATIONS].mode, "auto")
        self.assertEqual(
            os.path.realpath(resolved[FLIBRARY_EXTRA_ANNOTATIONS].path),
            os.path.realpath(ann_zip),
        )
        self.assertEqual(resolved[FLIBRARY_EXTRA_COMPILATIONS].mode, "invalid")
        self.assertFalse(resolved[FLIBRARY_EXTRA_COMPILATIONS].exists)
        self.assertEqual(resolved[FLIBRARY_EXTRA_REVIEWS_DIR].mode, "disabled")
        self.assertFalse(resolved[FLIBRARY_EXTRA_REVIEWS_DIR].exists)

    def test_read_annotation_zip_7z_cache_and_xxe_guard(self) -> None:
        ann_zip = os.path.join(self.root, "annotations.zip")
        xml_payload = (
            '<?xml version="1.0" encoding="utf-8"?>'
            '<folder name="fb2-0001-0002.7z">'
            '<file name="807908.fb2"><p>Первый абзац.</p><p>Второй абзац.</p></file>'
            '<file name="999.fb2">Простая строка аннотации.</file>'
            "</folder>"
        ).encode()
        with zipfile.ZipFile(ann_zip, "w") as zf:
            zf.writestr("fb2-0001-0002.7z", xml_payload)

        from core import flibrary_7z

        with mock.patch(
            "core.flibrary.extras._extract_annotations_folder_xml",
            wraps=flibrary_7z._extract_annotations_folder_xml,
        ) as spy_extract:
            a1 = read_flibrary_annotation(self.inpx_path, "fb2-0001-0002", "807908", ext="fb2")
            a2 = read_flibrary_annotation(self.inpx_path, "fb2-0001-0002", "999", ext="fb2")
            self.assertEqual(a1, "Первый абзац.\n\nВторой абзац.")
            self.assertEqual(a2, "Простая строка аннотации.")
            self.assertEqual(spy_extract.call_count, 1)

        # XXE / <!ENTITY guard rejects malicious XML
        clear_flibrary_annotations_cache()
        evil_zip = os.path.join(self.root, "evil_ann.zip")
        with zipfile.ZipFile(evil_zip, "w") as zf:
            zf.writestr(
                "fb2-0001-0002.7z",
                b'<!DOCTYPE foo [<!ENTITY xxe SYSTEM "file:///etc/passwd">]><folder><file name="807908.fb2">&xxe;</file></folder>',
            )
        self.assertEqual(
            read_flibrary_annotation(
                self.inpx_path,
                "fb2-0001-0002",
                "807908",
                extra_sources={FLIBRARY_EXTRA_ANNOTATIONS: evil_zip},
            ),
            "",
        )

        # .7z annotations archive via mocked 7z extractor
        clear_flibrary_annotations_cache()
        ann_7z = os.path.join(self.root, "annotations.7z")
        with open(ann_7z, "wb") as fh:
            fh.write(b"7z\xbc\xaf\x27\x1c")
        with mock.patch("core.flibrary.sevenzip.extract_entry_from_7z", return_value=xml_payload):
            a_7z = read_flibrary_annotation(
                self.inpx_path,
                "fb2-0001-0002",
                "807908",
                extra_sources={FLIBRARY_EXTRA_ANNOTATIONS: ann_7z},
            )
            self.assertEqual(a_7z, "Первый абзац.\n\nВторой абзац.")

    def test_preview_uses_annotations_without_spawning_7z_and_supports_offline_and_custom_covers(self) -> None:
        custom_covers = os.path.join(self.root, "ext_covers")
        os.makedirs(custom_covers, exist_ok=True)
        with zipfile.ZipFile(os.path.join(custom_covers, "fb2-0001-0002.zip"), "w") as zf:
            zf.writestr("807908", _TINY_JPEG)

        ann_zip = os.path.join(self.root, "annotations.zip")
        with zipfile.ZipFile(ann_zip, "w") as zf:
            zf.writestr(
                "fb2-0001-0002.7z",
                '<folder><file name="807908.fb2"><p>Быстрая аннотация.</p></file></folder>'.encode(),
            )

        # Both cover (custom_covers) and annotation (annotations.zip) exist -> 7z must NOT be spawned
        with mock.patch("core.flibrary.sevenzip.extract_entry_from_7z", side_effect=AssertionError("7z should not run")):
            details = load_flibrary_preview_details(
                self.inpx_path,
                self.book_row,
                extra_sources={FLIBRARY_EXTRA_COVERS_DIR: custom_covers},
            )
            self.assertTrue(details["found"])
            self.assertEqual(details["cover_bytes"], _TINY_JPEG)
            self.assertEqual(details["annotation"], "Быстрая аннотация.")

        # Disabling covers_dir suppresses external cover
        with mock.patch("core.flibrary.sevenzip.extract_entry_from_7z", return_value=_SAMPLE_CUT_FB2):
            details_no_cov = load_flibrary_preview_details(
                self.inpx_path,
                self.book_row,
                extra_sources={FLIBRARY_EXTRA_COVERS_DIR: custom_covers},
                extra_sources_disabled=(FLIBRARY_EXTRA_COVERS_DIR,),
            )
            self.assertIsNone(details_no_cov["cover_bytes"])
            self.assertEqual(details_no_cov["annotation"], "Быстрая аннотация.")

        # Offline archive (missing .7z) still returns cover + annotation from extra sources
        os.remove(self.archive_7z)
        offline_details = load_flibrary_preview_details(
            self.inpx_path,
            self.book_row,
            extra_sources={FLIBRARY_EXTRA_COVERS_DIR: custom_covers},
        )
        self.assertFalse(offline_details["found"])
        self.assertEqual(offline_details["cover_bytes"], _TINY_JPEG)
        self.assertEqual(offline_details["annotation"], "Быстрая аннотация.")

        # check_flibrary_collection reflects custom covers_dir and annotations status
        with (
            mock.patch("core.flibrary.sevenzip.find_7z_executable", return_value="/usr/bin/7zz"),
            mock.patch("core.flibrary.sevenzip.is_jxl_decoder_available", return_value=True),
        ):
            chk = check_flibrary_collection(
                self.inpx_path,
                extra_sources={FLIBRARY_EXTRA_COVERS_DIR: custom_covers},
            )
            self.assertTrue(chk.ok)
            self.assertEqual(chk.covers_zip_count, 1)
            self.assertTrue(chk.extra_sources[FLIBRARY_EXTRA_ANNOTATIONS].exists)
            self.assertIn("annotations: OK", chk.summary)

    def test_online_library_dialog_flibrary_extra_sources_qt(self) -> None:
        from PyQt6.QtWidgets import QApplication

        from ui.dialogs.online_library_dialog import OnlineLibrarySourceDialog

        app = QApplication.instance() or QApplication([])
        self.assertIsNotNone(app)

        custom_covers = os.path.join(self.root, "custom_covers")
        os.makedirs(custom_covers, exist_ok=True)
        ann_zip = os.path.join(self.root, "annotations.zip")
        with zipfile.ZipFile(ann_zip, "w") as zf:
            zf.writestr("fb2-0001-0002.7z", b"<folder/>")

        initial = LibrarySourceConfig(
            source_id="fl_ui",
            provider_type=PROVIDER_INPX_7Z,
            name="FLibrary UI",
            custom_dir=self.inpx_path,
            extra_sources={FLIBRARY_EXTRA_COVERS_DIR: custom_covers},
            extra_sources_disabled=(FLIBRARY_EXTRA_REVIEWS_DIR,),
        )
        dlg = OnlineLibrarySourceDialog(source=initial)
        try:
            self.assertFalse(dlg.flibrary_extra_toggle_btn.isHidden())
            self.assertFalse(dlg.flibrary_extra_toggle_btn.isChecked())
            self.assertEqual(
                dlg._flibrary_extra_rows[FLIBRARY_EXTRA_COVERS_DIR]["edit"].text(),
                custom_covers,
            )
            self.assertFalse(dlg._flibrary_extra_rows[FLIBRARY_EXTRA_REVIEWS_DIR]["chk"].isChecked())

            # Collect valid config
            src, _secret = dlg._collect_and_validate()
            self.assertIsNotNone(src)
            assert src is not None
            self.assertEqual(src.extra_sources, {FLIBRARY_EXTRA_COVERS_DIR: custom_covers})
            self.assertEqual(src.extra_sources_disabled, (FLIBRARY_EXTRA_REVIEWS_DIR,))

            # Invalid manual path triggers validation failure and expands section
            dlg._flibrary_extra_rows[FLIBRARY_EXTRA_ANNOTATIONS]["edit"].setText(
                os.path.join(self.root, "nonexistent_annotations.zip")
            )
            bad_src, _ = dlg._collect_and_validate()
            self.assertIsNone(bad_src)
            self.assertTrue(dlg.flibrary_extra_toggle_btn.isChecked())

            # Disabling that row bypasses validation for the disabled manual path
            dlg._flibrary_extra_rows[FLIBRARY_EXTRA_ANNOTATIONS]["chk"].setChecked(False)
            ok_src, _ = dlg._collect_and_validate()
            self.assertIsNotNone(ok_src)
            assert ok_src is not None
            self.assertIn(FLIBRARY_EXTRA_ANNOTATIONS, ok_src.extra_sources_disabled)
        finally:
            dlg.deleteLater()

        # Classic INPX hides FLibrary extra sources section
        inpx_only = LibrarySourceConfig(
            source_id="inpx_ui",
            provider_type=PROVIDER_INPX,
            name="Classic INPX",
            custom_dir=self.inpx_path,
        )
        dlg_classic = OnlineLibrarySourceDialog(source=inpx_only)
        try:
            self.assertTrue(dlg_classic.flibrary_extra_toggle_btn.isHidden())
        finally:
            dlg_classic.deleteLater()


class TestFlibraryStage2ReviewsAndCompilations(unittest.TestCase):
    def setUp(self) -> None:
        from core.flibrary_7z import clear_flibrary_reviews_cache

        clear_flibrary_annotations_cache()
        clear_flibrary_reviews_cache()
        self._tmp = tempfile.TemporaryDirectory(prefix="fbc_flibrary_s2_")
        self.root = self._tmp.name
        self.inpx_path = os.path.join(self.root, "flibusta.inpx")
        # 3 книги: сборник 900001 и две его части 807908, 807909
        inp_rows = (
            "Иванов Иван\x04sf\x04Первая повесть\x04Серия\x041\x04807908\x041000\x041\x040\x04fb2\x042024-01-01\x04ru\x044\x04fb2-0001-0002.7z\n"
            "Петров Пётр\x04sf\x04Вторая повесть\x04Серия\x042\x04807909\x041200\x042\x040\x04fb2\x042024-01-01\x04ru\x044\x04fb2-0001-0002.7z\n"
            "Сборник Авторов\x04sf\x04Большой сборник\x04\x040\x04900001\x042200\x043\x040\x04fb2\x042024-01-02\x04ru\x045\x04fb2-0001-0002.7z\n"
        ).encode()
        with zipfile.ZipFile(self.inpx_path, "w") as zf:
            zf.writestr(
                "structure.info",
                "AUTHOR;GENRE;TITLE;SERIES;SERNO;FILE;SIZE;LIBID;DEL;EXT;DATE;LANG;LIBRATE;FOLDER",
            )
            zf.writestr("fb2-0001-0002.inp", inp_rows)
            zf.writestr("version.info", "20261215")

    def tearDown(self) -> None:
        from core.flibrary_7z import clear_flibrary_reviews_cache

        clear_flibrary_annotations_cache()
        clear_flibrary_reviews_cache()
        self._tmp.cleanup()

    def test_read_flibrary_review_summary_and_preview_integration(self) -> None:
        import json

        from core.flibrary_7z import read_flibrary_review_summary

        reviews_dir = os.path.join(self.root, "reviews")
        os.makedirs(reviews_dir, exist_ok=True)
        payload = json.dumps(
            [
                {"folder": "fb2-0001-0002.7z", "file": "807908.fb2", "sum": 18.0, "count": 4},
                {"folder": "fb2-0001-0002.7z", "file": "807909.fb2", "sum": 5.0, "count": 0},
            ]
        ).encode("utf-8")
        with zipfile.ZipFile(os.path.join(reviews_dir, "additional.zip"), "w") as zf:
            zf.writestr("books.json", payload)

        summary = read_flibrary_review_summary(self.inpx_path, "fb2-0001-0002", "807908", ext="fb2")
        self.assertIsNotNone(summary)
        assert summary is not None
        self.assertAlmostEqual(summary["sum"], 18.0)
        self.assertEqual(summary["count"], 4)
        self.assertAlmostEqual(summary["average"], 4.5)

        # Zero count returns None
        self.assertIsNone(read_flibrary_review_summary(self.inpx_path, "fb2-0001-0002", "807909", ext="fb2"))

        # Disabled reviews returns None
        self.assertIsNone(
            read_flibrary_review_summary(
                self.inpx_path,
                "fb2-0001-0002",
                "807908",
                extra_sources_disabled=(FLIBRARY_EXTRA_REVIEWS_DIR,),
            )
        )

        # Preview integration includes review_summary even without book .7z (offline)
        ann_zip = os.path.join(self.root, "annotations.zip")
        with zipfile.ZipFile(ann_zip, "w") as zf:
            zf.writestr("fb2-0001-0002.7z", '<folder><file name="807908.fb2"><p>Аннотация.</p></file></folder>')
        details = load_flibrary_preview_details(
            self.inpx_path,
            {"folder": "fb2-0001-0002.7z", "file": "807908", "ext": "fb2", "title": "Первая повесть"},
        )
        self.assertIsNotNone(details["review_summary"])
        self.assertEqual(details["review_summary"]["count"], 4)

    def test_read_flibrary_compilations_zip_and_7z(self) -> None:
        import json

        from core.flibrary_7z import read_flibrary_compilations

        comp_payload = json.dumps(
            [
                {
                    "folder": "fb2-0001-0002.7z",
                    "file": "900001.fb2",
                    "covered": True,
                    "compilation": [
                        {"part": 1, "folder": "fb2-0001-0002.7z", "file": "807908.fb2"},
                        {"part": 2, "folder": "fb2-0001-0002.7z", "file": "807909.fb2"},
                    ],
                }
            ]
        ).encode("utf-8")

        comp_zip = os.path.join(self.root, "compilations.zip")
        with zipfile.ZipFile(comp_zip, "w") as zf:
            zf.writestr("compilations.json", comp_payload)

        parsed_zip = read_flibrary_compilations(comp_zip)
        self.assertEqual(len(parsed_zip), 1)
        self.assertEqual(parsed_zip[0]["file"], "900001.fb2")
        self.assertTrue(parsed_zip[0]["covered"])
        self.assertEqual(len(parsed_zip[0]["parts"]), 2)

        comp_7z = os.path.join(self.root, "compilations.7z")
        with open(comp_7z, "wb") as fh:
            fh.write(b"7z\xbc\xaf\x27\x1c")
        with (
            mock.patch("core.flibrary.sevenzip.list_7z_entries", return_value=["compilations.json"]),
            mock.patch("core.flibrary.sevenzip.extract_entry_from_7z", return_value=comp_payload),
        ):
            parsed_7z = read_flibrary_compilations(comp_7z, seven_zip_path="/usr/bin/7zz")
            self.assertEqual(len(parsed_7z), 1)
            self.assertEqual(parsed_7z[0]["parts"][1]["part"], 2)

    def test_inpx_library_compilations_index_queries_and_backward_compat(self) -> None:
        import json

        from core.inpx_library import INPX_CACHE_SCHEMA_VERSION, InpxLibraryIndex

        comp_zip = os.path.join(self.root, "compilations.zip")
        comp_payload = json.dumps(
            [
                {
                    "folder": "fb2-0001-0002.7z",
                    "file": "900001.fb2",
                    "covered": True,
                    "compilation": [
                        {"part": 2, "folder": "fb2-0001-0002.7z", "file": "807909.fb2"},
                        {"part": 1, "folder": "fb2-0001-0002.7z", "file": "807908.fb2"},
                    ],
                }
            ]
        ).encode("utf-8")
        with zipfile.ZipFile(comp_zip, "w") as zf:
            zf.writestr("compilations.json", comp_payload)

        db_path = os.path.join(self.root, "lib_index.sqlite")
        idx = InpxLibraryIndex(db_path=db_path)

        # Classic INPX build without compilations preserves schema v5 and empty compilations
        idx.build_index(self.inpx_path)
        self.assertEqual(INPX_CACHE_SCHEMA_VERSION, "5")
        self.assertFalse(idx.needs_reindex(self.inpx_path))
        self.assertFalse(idx.has_compilations())
        self.assertEqual(idx.list_compilations(), [])

        # Adding compilations triggers needs_reindex
        self.assertTrue(idx.needs_reindex(self.inpx_path, compilations_path=comp_zip))
        idx.build_index(self.inpx_path, compilations_path=comp_zip)
        self.assertFalse(idx.needs_reindex(self.inpx_path, compilations_path=comp_zip))
        self.assertTrue(idx.has_compilations())

        comps = idx.list_compilations()
        self.assertEqual(len(comps), 1)
        self.assertEqual(comps[0]["title"], "Большой сборник")
        self.assertEqual(comps[0]["count"], 2)
        comp_id = comps[0]["id"]

        books = idx.get_books_by_compilation(comp_id)
        self.assertEqual([b["file"] for b in books], ["807908", "807909"])

        comp_book_id = comps[0]["book_id"]
        info_comp = idx.get_book_compilation_info(comp_book_id)
        self.assertIsNotNone(info_comp)
        assert info_comp is not None
        self.assertTrue(info_comp["is_compilation"])
        self.assertEqual(len(info_comp["parts"]), 2)
        self.assertEqual(info_comp["parts"][0]["part_no"], 1)

        part1_id = books[0]["id"]
        info_part = idx.get_book_compilation_info(part1_id)
        self.assertIsNotNone(info_part)
        assert info_part is not None
        self.assertFalse(info_part["is_compilation"])
        self.assertEqual(len(info_part["member_of"]), 1)
        self.assertEqual(info_part["member_of"][0]["title"], "Большой сборник")

        # Removing compilations triggers needs_reindex
        self.assertTrue(idx.needs_reindex(self.inpx_path, compilations_path=""))

    def test_build_book_details_html_renders_reviews_and_compilations_safely(self) -> None:
        from core.library_services import build_book_details_html

        base_book = {
            "title": "Книга",
            "author": "Автор",
            "genres": "",
            "series": "",
            "serno": 0,
            "lang": "ru",
            "ext": "fb2",
            "size": 1024,
            "date": "2024-01-01",
            "folder": "fb2-0001-0002.7z",
            "file": "807908",
        }
        tr_stub = lambda key, **kw: f"{key}:{kw.get('count', '')}"  # noqa: E731

        html_comp = build_book_details_html(
            base_book,
            {
                "annotation": "Текст.",
                "review_summary": {"sum": 18.0, "count": 4, "average": 4.5},
                "compilation_info": {
                    "is_compilation": True,
                    "title": "Сборник <Best>",
                    "parts_count": 1,
                    "parts": [{"part_no": 1, "title": "Часть <script>1</script>", "author": "А."}],
                },
            },
            link_color="#3b82f6",
            tr_fn=tr_stub,
        )
        self.assertIn("4.50", html_comp)
        self.assertIn("4", html_comp)
        self.assertIn("compilation:Сборник &lt;Best&gt;", html_comp)
        self.assertNotIn("<script>", html_comp)
        self.assertIn("&lt;script&gt;", html_comp)

        html_part = build_book_details_html(
            base_book,
            {
                "annotation": "Текст.",
                "compilation_info": {
                    "is_compilation": False,
                    "member_of": [{"title": "Сборник 2"}],
                },
            },
            link_color="#3b82f6",
            tr_fn=tr_stub,
        )
        self.assertIn("compilation:Сборник 2", html_part)

    def test_pill_selector_set_option_visible_qt(self) -> None:
        from PyQt6.QtWidgets import QApplication

        from ui.widgets.buttons_nav import PillSelector

        app = QApplication.instance() or QApplication([])
        self.assertIsNotNone(app)

        sel = PillSelector(
            [("Авторы", "authors"), ("Серии", "series"), ("Сборники", "compilations")],
            default="compilations",
        )
        try:
            self.assertEqual(sel.get(), "compilations")
            sel.set_option_visible("compilations", False)
            self.assertTrue(sel._buttons["compilations"].isHidden())
            self.assertEqual(sel.get(), "authors")

            sel.set_option_visible("compilations", True)
            self.assertFalse(sel._buttons["compilations"].isHidden())
        finally:
            sel.deleteLater()


class TestFlibraryStage3ReaderReviews(unittest.TestCase):
    def setUp(self) -> None:
        from core.flibrary_7z import clear_flibrary_reviews_cache

        clear_flibrary_annotations_cache()
        clear_flibrary_reviews_cache()
        self._tmp = tempfile.TemporaryDirectory(prefix="fbc_flibrary_s3_")
        self.root = self._tmp.name
        self.inpx_path = os.path.join(self.root, "flibusta.inpx")
        with zipfile.ZipFile(self.inpx_path, "w") as zf:
            zf.writestr("fb2-0001-0002.inp", b"")
        self.reviews_dir = os.path.join(self.root, "reviews")
        os.makedirs(self.reviews_dir, exist_ok=True)
        self.book_row = {
            "folder": "fb2-0001-0002.7z",
            "file": "807908",
            "ext": "fb2",
            "title": "Книга с отзывами",
        }

    def tearDown(self) -> None:
        from core.flibrary_7z import clear_flibrary_reviews_cache

        clear_flibrary_annotations_cache()
        clear_flibrary_reviews_cache()
        self._tmp.cleanup()

    def test_read_book_reviews_monthly_zip_sorting_and_disabled(self) -> None:
        import json

        from core.flibrary_7z import list_flibrary_review_archives, read_flibrary_book_reviews

        # additional.zip и посторонние имена не должны попадать в список YYYYMM
        with zipfile.ZipFile(os.path.join(self.reviews_dir, "additional.zip"), "w") as zf:
            zf.writestr("books.json", b"[]")
        with zipfile.ZipFile(os.path.join(self.reviews_dir, "notes.zip"), "w") as zf:
            zf.writestr("readme.txt", b"ignored")

        with zipfile.ZipFile(os.path.join(self.reviews_dir, "202401.zip"), "w") as zf:
            zf.writestr(
                "fb2-0001-0002.7z#807908.fb2",
                json.dumps(
                    [
                        {"name": "Алексей", "time": "2024-01-10", "text": "Старый отзыв"},
                        {"name": "Пустой", "time": "2024-01-11", "text": "   "},
                    ]
                ).encode(),
            )
        with zipfile.ZipFile(os.path.join(self.reviews_dir, "202403.zip"), "w") as zf:
            zf.writestr(
                "fb2-0001-0002.7z#807908.fb2",
                json.dumps([{"name": "", "time": "2024-03-05", "text": "Свежий отзыв"}]).encode(),
            )

        archives = list_flibrary_review_archives(self.reviews_dir)
        self.assertEqual([os.path.basename(p) for p in archives], ["202403.zip", "202401.zip"])

        reviews = read_flibrary_book_reviews(self.inpx_path, "fb2-0001-0002", "807908", ext="fb2")
        self.assertEqual(len(reviews), 2)
        self.assertEqual(reviews[0]["text"], "Свежий отзыв")
        self.assertEqual(reviews[1]["name"], "Алексей")
        self.assertEqual(reviews[1]["text"], "Старый отзыв")

        self.assertEqual(
            read_flibrary_book_reviews(
                self.inpx_path,
                "fb2-0001-0002",
                "807908",
                extra_sources_disabled=(FLIBRARY_EXTRA_REVIEWS_DIR,),
            ),
            [],
        )

    def test_read_book_reviews_7z_entry_index_cache_and_preview_integration(self) -> None:
        import json

        from core.flibrary_7z import read_flibrary_book_reviews

        arch_with = os.path.join(self.reviews_dir, "202502.7z")
        arch_without = os.path.join(self.reviews_dir, "202501.7z")
        for p in (arch_with, arch_without):
            with open(p, "wb") as fh:
                fh.write(b"7z\xbc\xaf\x27\x1c")

        review_bytes = json.dumps(
            [{"name": "Мария", "time": "2025-02-14", "text": "Отличная книга!"}]
        ).encode()

        def _fake_list(path: str, **_kw) -> list[str]:
            if os.path.realpath(path) == os.path.realpath(arch_with):
                return ["fb2-0001-0002.7z#807908.fb2"]
            return ["fb2-0001-0002.7z#999999.fb2"]

        with (
            mock.patch("core.flibrary.sevenzip.list_7z_entries", side_effect=_fake_list) as spy_list,
            mock.patch("core.flibrary.sevenzip.extract_entry_from_7z", return_value=review_bytes) as spy_extract,
        ):
            r1 = read_flibrary_book_reviews(
                self.inpx_path, "fb2-0001-0002", "807908", seven_zip_path="/usr/bin/7zz"
            )
            r2 = read_flibrary_book_reviews(
                self.inpx_path, "fb2-0001-0002", "807908", seven_zip_path="/usr/bin/7zz"
            )
            self.assertEqual(len(r1), 1)
            self.assertEqual(r1, r2)
            # Индекс каждого .7z архива строится ровно один раз и кэшируется
            self.assertEqual(spy_list.call_count, 2)
            # extract_entry_from_7z вызывается только для архива, где книга реально есть (по 1 разу на вызов)
            self.assertEqual(spy_extract.call_count, 2)
            self.assertEqual(
                os.path.realpath(spy_extract.call_args[0][0]),
                os.path.realpath(arch_with),
            )

            # Оффлайн-превью также подтягивает reviews
            details = load_flibrary_preview_details(
                self.inpx_path,
                self.book_row,
                seven_zip_path="/usr/bin/7zz",
            )
            self.assertEqual(details.get("reviews"), r1)

        # check_flibrary_collection показывает количество помесячных архивов reviews
        with (
            mock.patch("core.flibrary.sevenzip.find_7z_executable", return_value="/usr/bin/7zz"),
            mock.patch("core.flibrary.sevenzip.is_jxl_decoder_available", return_value=True),
        ):
            chk = check_flibrary_collection(self.inpx_path)
            self.assertTrue(chk.ok)
            self.assertIn("reviews: OK (2)", chk.summary)

    def test_build_book_details_html_renders_reader_reviews_safely(self) -> None:
        from core.library_services import build_book_details_html

        base_book = {
            "title": "Книга",
            "author": "Автор",
            "genres": "",
            "series": "",
            "serno": 0,
            "lang": "ru",
            "ext": "fb2",
            "size": 1024,
            "date": "2024-01-01",
            "folder": "fb2-0001-0002.7z",
            "file": "807908",
        }
        tr_stub = lambda key, **kw: f"{key}:{kw.get('count', '')}"  # noqa: E731

        rendered = build_book_details_html(
            base_book,
            {
                "annotation": "Текст.",
                "reviews": [
                    {"name": "", "time": "2025-02-14", "text": "Строка 1\n<script>alert(1)</script>"},
                    {"name": "Иван <Test>", "time": "", "text": "Второй отзыв"},
                ],
            },
            link_color="#3b82f6",
            tr_fn=tr_stub,
        )
        self.assertIn("library.detail_reader_reviews:2", rendered)
        self.assertIn("library.detail_review_anonymous:", rendered)
        self.assertIn("2025-02-14", rendered)
        self.assertIn("Строка 1<br>&lt;script&gt;alert(1)&lt;/script&gt;", rendered)
        self.assertNotIn("<script>", rendered)
        self.assertIn("Иван &lt;Test&gt;", rendered)


if __name__ == "__main__":
    unittest.main()
