"""Регрессионные unit-тесты для Блока 1 (безопасность, изоляция превью, запись метаданных и устройств)."""

from __future__ import annotations

import ctypes
import io
import json
import os
import sqlite3
import sys
import tempfile
import types
import unittest
import urllib.parse
import urllib.request
import zipfile
from types import SimpleNamespace
from unittest.mock import patch

from core import kobo_db
from core.comic_rar import (
    CbrSecurityError,
    _parse_7z_slt_entries,
    _parse_bsdtar_tvf_entries,
    _prevalidate_rar_entries,
    find_cbr_extractor,
)
from core.epub_writeback import save_epub_metadata_to_source
from core.lan_http_utils import LanQueueBook, sanitize_cover_mime
from core.lan_server import LanDeliveryServer, _LanRequestHandler
from core.mtp.models import MtpCancelledError, MtpOperationError
from core.mtp.windows_wpd import _WpdBackend
from core.remarkable.tree_ops import _inspect_remarkable_ssh_catalog, _update_remarkable_metadata_ssh
from core.updater import _SafeRedirectHandler


def _make_url(scheme: str, netloc: str, path: str = "/") -> str:
    return urllib.parse.urlunparse((scheme, netloc, path, "", "", ""))


class TestNet01MultiHopRedirectPrivacy(unittest.TestCase):
    """NET-01: allow_private не должен восстанавливаться после выхода с исходного origin."""

    def test_multi_hop_redirect_never_reenables_allow_private(self) -> None:
        handler = _SafeRedirectHandler(require_https=False, max_redirects=5, allow_private_ips=True)
        start_url = _make_url("http", "192.168.1.10:8080", "/start")
        hop1_url = _make_url("http", "public.example.test", "/hop1")
        hop2_url = _make_url("http", "public.example.test", "/hop2")

        req0 = urllib.request.Request(start_url)
        seen_allow_private: list[bool] = []

        def _fake_allowed(_url, *, allow_private=False, resolve_dns=True):
            seen_allow_private.append(bool(allow_private))
            return True

        with patch("core.updater.is_allowed_network_target", side_effect=_fake_allowed):
            req1 = handler.redirect_request(req0, None, 302, "Found", {}, hop1_url)
            self.assertIsNotNone(req1)
            self.assertFalse(getattr(req1, "_fbc_allow_private", True))

            req2 = handler.redirect_request(req1, None, 302, "Found", {}, hop2_url)
            self.assertIsNotNone(req2)
            self.assertFalse(getattr(req2, "_fbc_allow_private", True))

        self.assertEqual(seen_allow_private, [False, False])


class TestNet02LanCoverMimeAndCsp(unittest.TestCase):
    """NET-02: белый список MIME обложек и строгий CSP для не-HTML ответов."""

    def test_sanitize_cover_mime_whitelists_raster_only(self) -> None:
        self.assertEqual(sanitize_cover_mime(None), "image/jpeg")
        self.assertEqual(sanitize_cover_mime(""), "image/jpeg")
        self.assertEqual(sanitize_cover_mime("image/jpg"), "image/jpeg")
        self.assertEqual(sanitize_cover_mime("image/png; charset=binary"), "image/png")
        self.assertEqual(sanitize_cover_mime("image/webp"), "image/webp")
        self.assertEqual(sanitize_cover_mime("image/gif"), "image/gif")
        self.assertEqual(sanitize_cover_mime("image/svg+xml"), "application/octet-stream")
        self.assertEqual(sanitize_cover_mime("text/html"), "application/octet-stream")

    def test_queue_cover_endpoint_sanitizes_svg_and_sets_sandbox_csp(self) -> None:
        book = LanQueueBook(
            item_id="b1",
            title="Test",
            author="Author",
            series="",
            num="",
            source_format="FB2",
            target_format="epub3",
            target_filename="test.epub",
            ready_paths=(),
            source_path="",
            archive_entry=None,
            cover_bytes=b"<svg onload=alert(1)></svg>",
            cover_mime="image/svg+xml",
            book_snapshot={},
        )
        srv = LanDeliveryServer(opds_enabled=False)
        srv.update_queue_snapshot([book])

        statuses: list[int] = []
        headers: dict[str, str] = {}
        handler = object.__new__(_LanRequestHandler)
        handler.server = SimpleNamespace(owner=srv)
        handler.client_address = ("127.0.0.1", 12345)
        handler.headers = {}
        handler.path = "/queue/b1/cover"
        handler.wfile = io.BytesIO()
        handler.send_response = lambda code, _msg=None: statuses.append(int(code))
        handler.send_header = lambda k, v: headers.__setitem__(k.lower(), v)
        handler.end_headers = lambda: None

        handler._handle_request(head_only=False)
        self.assertEqual(statuses[-1], 200)
        self.assertEqual(headers.get("content-type"), "application/octet-stream")
        self.assertIn("sandbox", headers.get("content-security-policy", ""))
        self.assertEqual(headers.get("x-content-type-options"), "nosniff")


class TestParse01EpubWritebackCaseInsensitive(unittest.TestCase):
    """PARSE-01: отсутствие дубликатов ZIP-записей при разном регистре путей в EPUB."""

    def test_case_mismatched_opf_and_cover_produce_no_duplicates(self) -> None:
        container = (
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<container version="1.0" xmlns="urn:oasis:names:tc:opendocument:xmlns:container">'
            "<rootfiles>"
            '<rootfile full-path="oebps/CONTENT.OPF" media-type="application/oebps-package+xml"/>'
            "</rootfiles></container>"
        )
        opf = (
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<package xmlns="http://www.idpf.org/2007/opf" version="3.0" unique-identifier="uid">'
            '<metadata xmlns:dc="http://purl.org/dc/elements/1.1/">'
            '<dc:identifier id="uid">urn:uuid:1234</dc:identifier>'
            "<dc:title>Old Title</dc:title>"
            "<dc:language>ru</dc:language>"
            "</metadata>"
            "<manifest>"
            '<item id="cov" href="images/cover.jpg" media-type="image/jpeg" properties="cover-image"/>'
            "</manifest>"
            "<spine></spine>"
            "</package>"
        )
        with tempfile.TemporaryDirectory() as tmp:
            epub_fp = os.path.join(tmp, "case.epub")
            with zipfile.ZipFile(epub_fp, "w") as zf:
                zf.writestr("mimetype", b"application/epub+zip", compress_type=zipfile.ZIP_STORED)
                zf.writestr("META-INF/container.xml", container.encode("utf-8"))
                zf.writestr("OEBPS/content.opf", opf.encode("utf-8"))
                zf.writestr("OEBPS/Images/Cover.JPG", b"OLD_JPG")

            save_epub_metadata_to_source(
                epub_fp,
                {"title": "New Title"},
                cover_bytes=b"NEW_PNG",
                cover_mime="image/png",
                cover_modified=True,
            )

            with zipfile.ZipFile(epub_fp, "r") as zf:
                names = zf.namelist()
                lower_names = [n.lower() for n in names]
                self.assertEqual(len(lower_names), len(set(lower_names)), f"Duplicate entries: {names}")
                self.assertNotIn("oebps/images/cover.jpg", lower_names)
                self.assertIn("oebps/images/cover.png", lower_names)
                opf_entries = [n for n in names if n.lower() == "oebps/content.opf"]
                self.assertEqual(len(opf_entries), 1)
                self.assertIn(b"New Title", zf.read(opf_entries[0]))


class TestParse02ComicRarFailClosed(unittest.TestCase):
    """PARSE-02: fail-closed для unar без lsar, bsdtar и 7z symlink-атрибутов."""

    def test_7z_slt_detects_dos_and_posix_symlinks_starting_with_a(self) -> None:
        out = (
            "----------\n"
            "Path = page01.jpg\nSize = 100\nFolder = -\nAttributes = A\n\n"
            "Path = page02.jpg\nSize = 200\nFolder = -\nAttributes = A -rw-r--r--\n\n"
            "Path = link_ntfs\nSize = 0\nFolder = -\nAttributes = AL\n\n"
            "Path = link_dos_sp\nSize = 0\nFolder = -\nAttributes = A L\n\n"
            "Path = link_posix\nSize = 0\nFolder = -\nAttributes = A lrwxrwxrwx\n"
        )
        parsed = _parse_7z_slt_entries(out)
        by_name = {name: is_sym for name, _sz, is_sym in parsed}
        self.assertFalse(by_name["page01.jpg"])
        self.assertFalse(by_name["page02.jpg"])
        self.assertTrue(by_name["link_ntfs"])
        self.assertTrue(by_name["link_dos_sp"])
        self.assertTrue(by_name["link_posix"])

    def test_bsdtar_unrecognized_line_raises_security_error(self) -> None:
        with self.assertRaises(CbrSecurityError):
            _parse_bsdtar_tvf_entries("malformed unexpected output line\n")

    def test_unar_without_lsar_fails_closed_and_skipped_in_discovery(self) -> None:
        with patch("core.comic_rar.shutil.which", return_value=None):
            with self.assertRaises(CbrSecurityError):
                _prevalidate_rar_entries(
                    "comic.cbr",
                    "unar",
                    "/usr/bin/unar",
                    max_entries=100,
                    max_entry_bytes=10**6,
                    max_total_bytes=10**7,
                    timeout=30,
                )

        def _fake_which(name: str) -> str | None:
            if name == "unar":
                return "/usr/bin/unar"
            if name == "7z":
                return "/usr/bin/7z"
            return None

        with patch("core.comic_rar.shutil.which", side_effect=_fake_which):
            self.assertEqual(find_cbr_extractor(), ("7z", "/usr/bin/7z"))


class TestData03KoboSafety(unittest.TestCase):
    """DATA-03: запрет модификации Kobo DB без бэкапа, фикс _ensure_shelf и проверка пути."""

    def test_compute_kobo_content_id_rejects_outside_root(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = os.path.join(tmp, "kobo")
            outside = os.path.join(tmp, "other", "book.epub")
            os.makedirs(root)
            os.makedirs(os.path.dirname(outside))
            with self.assertRaises(ValueError):
                kobo_db.compute_kobo_content_id(root, outside)

    def test_ensure_shelf_undeletes_row_with_null_internal_name(self) -> None:
        conn = sqlite3.connect(":memory:")
        try:
            conn.execute(
                "CREATE TABLE Shelf ("
                "Id TEXT PRIMARY KEY, InternalName TEXT, Name TEXT, "
                "LastModified TEXT, _IsDeleted TEXT, _IsVisible TEXT, _IsSynced TEXT)"
            )
            conn.execute(
                "INSERT INTO Shelf (Id, InternalName, Name, _IsDeleted, _IsVisible, _IsSynced) "
                "VALUES ('shelf-1', NULL, 'SciFi', 'true', 'false', 'true')"
            )
            shelf_cols = kobo_db._table_columns(conn, "Shelf")
            internal, created = kobo_db._ensure_shelf(conn, shelf_cols, "SciFi", "2026-01-01T00:00:00Z")
            self.assertTrue(created)
            self.assertEqual(internal, "shelf-1")
            row = conn.execute("SELECT InternalName, _IsDeleted, _IsVisible FROM Shelf WHERE Id = 'shelf-1'").fetchone()
            self.assertEqual(row, ("shelf-1", "false", "true"))
        finally:
            conn.close()

    def test_sync_kobo_database_aborts_when_backup_fails(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            kobo_dir = os.path.join(tmp, ".kobo")
            os.makedirs(kobo_dir)
            db_path = os.path.join(kobo_dir, "KoboReader.sqlite")
            conn = sqlite3.connect(db_path)
            conn.execute("CREATE TABLE content (ContentID TEXT PRIMARY KEY, ContentType TEXT, Series TEXT)")
            conn.execute("CREATE TABLE Shelf (Id TEXT PRIMARY KEY, InternalName TEXT, Name TEXT, _IsDeleted TEXT)")
            conn.execute("CREATE TABLE ShelfContent (ShelfName TEXT, ContentId TEXT, _IsDeleted TEXT)")
            conn.commit()
            conn.close()

            book_path = os.path.join(tmp, "book.epub")
            with open(book_path, "wb") as fh:
                fh.write(b"not-a-zip")

            with patch("core.kobo_db.atomic_replace", side_effect=OSError("disk full")):
                with self.assertRaises(RuntimeError):
                    kobo_db.sync_kobo_database(
                        tmp,
                        [book_path],
                        book_metadata_map={
                            os.path.abspath(book_path): {"title": "Book", "series": "Dune", "series_index": "1"}
                        },
                    )

            chk_conn = sqlite3.connect(db_path)
            try:
                cnt = chk_conn.execute("SELECT COUNT(*) FROM content").fetchone()[0]
                self.assertEqual(cnt, 0)
            finally:
                chk_conn.close()


class TestDev05WindowsWpdAtomicDownload(unittest.TestCase):
    """DEV-05: _WpdBackend.download_file сохраняет существующий файл при отмене или ошибке."""

    def _run_mocked_download(self, dest_path: str, *, fail_hr: bool = False, cancel_on_cb: bool = False):
        backend = _WpdBackend()
        backend._content = ctypes.c_void_p(0x1111)
        read_calls = {"n": 0}

        def _fake_vtable(ptr, slot, restype, *argtypes):
            if ptr is backend._content and slot == 5:
                def _transfer(_c, out_res):
                    out_res._obj.value = 0x2222
                    return 0
                return _transfer
            if getattr(ptr, "value", None) == 0x2222 and slot == 5:
                def _get_stream(_r, _oid, _key, _mode, out_buf, out_stream):
                    out_buf._obj.value = 64
                    out_stream._obj.value = 0x3333
                    return 0
                return _get_stream
            if getattr(ptr, "value", None) == 0x3333 and slot == 3:
                def _read(_s, buf, _clen, out_nread):
                    read_calls["n"] += 1
                    if fail_hr and read_calls["n"] >= 2:
                        return -2147467259  # E_FAIL
                    if read_calls["n"] == 1:
                        payload = b"PARTIAL_BYTES"
                        for idx, b in enumerate(payload):
                            buf[idx] = b
                        out_nread._obj.value = len(payload)
                        return 0
                    out_nread._obj.value = 0
                    return 0
                return _read
            return lambda *_a: 0

        cb = (lambda _w, _t: False) if cancel_on_cb else None
        with (
            patch("core.mtp.windows_wpd._com_vtable_fn", side_effect=_fake_vtable),
            patch("core.mtp.windows_wpd._com_release"),
            patch.object(backend, "_get_values", return_value={0: 100}),
        ):
            return backend.download_file("obj1", dest_path, progress_cb=cb)

    def test_download_preserves_existing_dest_on_cancel_and_error(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            dest_path = os.path.join(tmp, "existing.epub")
            with open(dest_path, "wb") as fh:
                fh.write(b"ORIGINAL_SAFE_CONTENT")

            with self.assertRaises(MtpCancelledError):
                self._run_mocked_download(dest_path, cancel_on_cb=True)
            with open(dest_path, "rb") as fh:
                self.assertEqual(fh.read(), b"ORIGINAL_SAFE_CONTENT")

            with self.assertRaises(MtpOperationError):
                self._run_mocked_download(dest_path, fail_hr=True)
            with open(dest_path, "rb") as fh:
                self.assertEqual(fh.read(), b"ORIGINAL_SAFE_CONTENT")

            leftovers = [n for n in os.listdir(tmp) if n.startswith(".fbc_wpd_dl_")]
            self.assertEqual(leftovers, [])


class TestDev06RemarkableSftpResilience(unittest.TestCase):
    """DEV-06: -get в SFTP batch и пропуск повреждённого .metadata JSON."""

    def test_inspect_and_update_use_dash_get_and_skip_corrupt_json(self) -> None:
        uid_ok = "11111111-1111-1111-1111-111111111111"
        uid_bad = "22222222-2222-2222-2222-222222222222"
        captured_batches: list[list[str]] = []

        def _fake_sftp_batch(lines, **_kwargs):
            captured_batches.append(list(lines))
            # На шаге чтения метаданных создаём валидный и битый JSON в temp-директории
            for ln in lines:
                if ln.startswith("-get ") and uid_ok in ln:
                    dst = ln.split('"')[-2]
                    with open(dst, "w", encoding="utf-8") as fh:
                        json.dump({"visibleName": "Good", "parent": ""}, fh)
                elif ln.startswith("-get ") and uid_bad in ln:
                    dst = ln.split('"')[-2]
                    with open(dst, "w", encoding="utf-8") as fh:
                        fh.write("{corrupt-json")
            return SimpleNamespace(stdout="", stderr="", returncode=0)

        with (
            patch("core.remarkable.tree_ops._resolve_ssh_conn", return_value=("10.11.99.1", "root", 22, "")),
            patch("core.remarkable.tree_ops._run_remarkable_sftp_batch", side_effect=_fake_sftp_batch),
        ):
            with self.assertLogs("fbc_gui.remarkable", level="WARNING"):
                updated = _update_remarkable_metadata_ssh(
                    [uid_ok, uid_bad],
                    lambda data, ts: data.update({"parent": "trash", "lastModified": ts}),
                )

        self.assertEqual(updated, [uid_ok])
        self.assertTrue(any(ln.startswith("-get ") for ln in captured_batches[0]))

        # Проверяем -get в _inspect_remarkable_ssh_catalog
        inspect_batches: list[list[str]] = []

        def _fake_inspect_sftp(lines, **_kwargs):
            inspect_batches.append(list(lines))
            if lines[-1] == "ls -l":
                return SimpleNamespace(
                    stdout=f"-rw-r--r-- 1 root root 42 Jan 1 12:00 {uid_ok}.metadata\n",
                    stderr="",
                    returncode=0,
                )
            return SimpleNamespace(stdout="", stderr="", returncode=0)

        with (
            patch("core.remarkable.tree_ops._resolve_ssh_conn", return_value=("10.11.99.1", "root", 22, "")),
            patch("core.remarkable.tree_ops.get_remarkable_storage_ssh", return_value=None),
            patch("core.remarkable.tree_ops._run_remarkable_sftp_batch", side_effect=_fake_inspect_sftp),
        ):
            _inspect_remarkable_ssh_catalog("reMarkable", "rm-1", {})

        self.assertGreaterEqual(len(inspect_batches), 2)
        self.assertTrue(any(ln.startswith("-get ") for ln in inspect_batches[1]))


class TestDev01WindowsWebView2Isolation(unittest.TestCase):
    """DEV-01: изолированный профиль userDataFolder и фильтр навигации в WindowsWebView2Widget."""

    @classmethod
    def setUpClass(cls) -> None:
        from PyQt6.QtWidgets import QApplication

        cls._app = QApplication.instance() or QApplication([])

    def test_webview2_isolates_profile_and_enforces_navigation_filter(self) -> None:
        from PyQt6.QtWidgets import QWidget

        from ui.native_webview import WindowsWebView2Widget

        captured: dict = {}

        class _HardenedWebView(QWidget):
            def __init__(self, parent=None, user_data_folder=None):
                super().__init__(parent)
                captured["env_udf"] = os.environ.get("WEBVIEW2_USER_DATA_FOLDER")
                captured["kw_udf"] = user_data_folder
                captured["js_enabled"] = True
                captured["nav_filter"] = None

            def set_script_enabled(self, enabled: bool) -> None:
                captured["js_enabled"] = enabled

            def set_navigation_filter(self, fn) -> None:
                captured["nav_filter"] = fn

            def load(self, _qurl) -> None:
                pass

        fake_mod = types.SimpleNamespace(QtWebView=_HardenedWebView)
        with patch.dict(sys.modules, {"qtwebview2": fake_mod}):
            wv = WindowsWebView2Widget(None)
            try:
                self.assertFalse(wv.using_fallback)
                self.assertFalse(captured["js_enabled"])
                self.assertTrue(captured["kw_udf"])
                self.assertEqual(captured["kw_udf"], captured["env_udf"])
                self.assertTrue(os.path.isdir(captured["kw_udf"]))

                wv.set_preview_html("<p>Hello</p>")
                nav_filter = captured["nav_filter"]
                self.assertIsNotNone(nav_filter)
                self.assertTrue(nav_filter("about:blank"))
                self.assertTrue(nav_filter("data:text/html,hello"))
                self.assertFalse(nav_filter("https://evil.example.test/steal"))
                self.assertFalse(nav_filter("file:///etc/passwd"))
                profile_dir = wv._webview_profile_dir
            finally:
                wv.close()
                wv.deleteLater()
                self._app.processEvents()

            self.assertFalse(os.path.exists(profile_dir))

    def test_webview2_falls_back_when_navigation_filter_unavailable(self) -> None:
        from PyQt6.QtWidgets import QWidget

        from ui.native_webview import FallbackTextPreviewWidget, WindowsWebView2Widget

        class _JsOnlyWebView(QWidget):
            def set_script_enabled(self, _enabled: bool) -> None:
                pass

        fake_mod = types.SimpleNamespace(QtWebView=_JsOnlyWebView)
        with patch.dict(sys.modules, {"qtwebview2": fake_mod}):
            with self.assertLogs("fbc_gui.native_webview", level="WARNING"):
                wv = WindowsWebView2Widget(None)
            try:
                self.assertTrue(wv.using_fallback)
                self.assertIsNone(wv._wv)
                self.assertIsNone(wv._webview_profile_dir)
                self.assertIsInstance(wv._fallback_view, FallbackTextPreviewWidget)
            finally:
                wv.close()
                wv.deleteLater()
                self._app.processEvents()


if __name__ == "__main__":
    unittest.main()
