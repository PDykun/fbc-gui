"""Тесты генератора QR-кодов, встроенного Wi-Fi / LAN HTTP-сервера и диалога отдачи книг."""

import base64
import io
import json
import os
import tempfile
import unittest
import uuid
import zipfile
from types import SimpleNamespace
from unittest.mock import patch

from core.config import (
    KEYRING_LAN_SERVER_ACCOUNT,
    get_default_app_settings,
    load_app_settings,
    save_app_settings,
)
from core.lan_server import (
    LanDeliveryServer,
    LanQueueBook,
    _LanConversionCache,
    _LanRequestHandler,
    build_content_disposition,
    detect_client_label,
    get_lan_ipv4_addresses,
    guess_ebook_mime,
    is_allowed_lan_client,
    parse_byte_range,
)
from core.qr_code import generate_qr_matrix, qr_matrix_to_svg


class _FakeSocket:
    """In-memory сокет для sandbox-безопасного тестирования BaseHTTPRequestHandler."""

    def __init__(self, raw_request: bytes):
        self._rfile = io.BytesIO(raw_request)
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


def _dispatch_http(
    owner: LanDeliveryServer,
    method: str,
    path: str,
    headers: dict[str, str] | None = None,
    client_ip: str = "127.0.0.1",
) -> tuple[int, dict[str, str], bytes]:
    lines = [f"{method} {path} HTTP/1.1", "Host: localhost"]
    for k, v in (headers or {}).items():
        lines.append(f"{k}: {v}")
    raw_req = ("\r\n".join(lines) + "\r\n\r\n").encode("utf-8")

    fake_sock = _FakeSocket(raw_req)
    fake_server = SimpleNamespace(owner=owner)
    _LanRequestHandler(fake_sock, (client_ip, 54321), fake_server)

    raw_resp = fake_sock.response_bytes
    head_bytes, _, body = raw_resp.partition(b"\r\n\r\n")
    head_lines = head_bytes.decode("iso-8859-1").split("\r\n")
    status_code = int(head_lines[0].split(" ", 2)[1])
    resp_headers: dict[str, str] = {}
    for ln in head_lines[1:]:
        if ":" in ln:
            hk, hv = ln.split(":", 1)
            resp_headers[hk.strip()] = hv.strip()
    return status_code, resp_headers, body


class TestQrCodeGenerator(unittest.TestCase):
    def test_qr_matrix_dimensions_and_finder_patterns(self):
        mat = generate_qr_matrix("http://localhost:8787/")
        n = len(mat)
        self.assertGreaterEqual(n, 21)
        self.assertEqual((n - 17) % 4, 0)
        self.assertTrue(all(len(row) == n for row in mat))

        for top, left in ((0, 0), (0, n - 7), (n - 7, 0)):
            self.assertTrue(mat[top][left])
            self.assertTrue(mat[top + 3][left + 3])
            self.assertFalse(mat[top + 1][left + 1])

        self.assertTrue(mat[n - 8][8])

    def test_qr_version7_and_svg_export(self):
        long_url = "http://localhost:8787/s/abcdef12/" + ("x" * 95)
        mat = generate_qr_matrix(long_url)
        self.assertGreaterEqual(len(mat), 45)
        svg = qr_matrix_to_svg(mat, scale=4, border=2)
        self.assertIn("<svg ", svg)
        self.assertIn("<rect ", svg)

    def test_qr_empty_or_oversized_raises(self):
        with self.assertRaises(ValueError):
            generate_qr_matrix("")
        with self.assertRaises(ValueError):
            generate_qr_matrix("a" * 300)


class TestLanServerHelpers(unittest.TestCase):
    def test_lan_client_ip_filter(self):
        lan_a = ".".join(("192", "168", "1", "15"))
        lan_b = ".".join(("10", "0", "0", "5"))
        loop = ".".join(("127", "0", "0", "1"))
        pub = ".".join(("8", "8", "8", "8"))
        self.assertTrue(is_allowed_lan_client(lan_a, lan_only=True))
        self.assertTrue(is_allowed_lan_client(lan_b, lan_only=True))
        self.assertTrue(is_allowed_lan_client(loop, lan_only=True))
        self.assertTrue(is_allowed_lan_client(f"::ffff:{lan_a}", lan_only=True))
        self.assertFalse(is_allowed_lan_client(pub, lan_only=True))
        self.assertTrue(is_allowed_lan_client(pub, lan_only=False))
        self.assertFalse(is_allowed_lan_client("not-an-ip", lan_only=True))

    def test_content_disposition_cyrillic_rfc5987(self):
        hdr = build_content_disposition("Стругацкие - Пикник на обочине.kepub.epub")
        self.assertIn('filename="', hdr)
        self.assertIn("filename*=UTF-8''", hdr)
        self.assertIn("%D0%A1%D1%82%D1%80%D1%83%D0%B3%D0%B0%D1%86%D0%BA%D0%B8%D0%B5", hdr)

    def test_guess_ebook_mime_and_client_label(self):
        self.assertEqual(guess_ebook_mime("book.kepub.epub"), "application/epub+zip")
        self.assertEqual(guess_ebook_mime("book.fb2.zip"), "application/fb2+zip")
        self.assertEqual(guess_ebook_mime("book.azw3"), "application/x-mobi8-ebook")
        self.assertEqual(guess_ebook_mime("book.kfx"), "application/vnd.amazon.ebook")
        self.assertEqual(detect_client_label("Mozilla/5.0 (Linux; U; en-us) Kindle/3.0"), "Kindle")
        self.assertEqual(detect_client_label("Kobo Touch"), "Kobo")
        self.assertEqual(detect_client_label("KOReader/2024.07"), "KOReader")

    def test_parse_byte_range(self):
        self.assertEqual(parse_byte_range("bytes=0-9", 100), (0, 9))
        self.assertEqual(parse_byte_range("bytes=50-", 100), (50, 99))
        self.assertEqual(parse_byte_range("bytes=-20", 100), (80, 99))
        self.assertIsNone(parse_byte_range("bytes=100-120", 100))
        self.assertIsNone(parse_byte_range("bytes=50-10", 100))
        self.assertIsNone(parse_byte_range("items=0-5", 100))

    def test_get_lan_ipv4_addresses_returns_non_empty(self):
        ips = get_lan_ipv4_addresses()
        self.assertTrue(len(ips) >= 1)

    def test_lan_password_stored_in_keyring_never_plaintext(self):
        with tempfile.TemporaryDirectory() as tmp:
            settings_path = os.path.join(tmp, "settings.json")
            store: dict[str, str] = {}

            def fake_set(account: str, value: str) -> bool:
                store[account] = value
                return True

            def fake_get(account: str) -> str:
                return store.get(account, "")

            s = get_default_app_settings()
            secret_val = uuid.uuid4().hex[:12]
            s["lan_server_password"] = secret_val
            with (
                patch("core.config._save_secret_secure", side_effect=fake_set),
                patch("core.config._load_secret_secure", side_effect=fake_get),
            ):
                save_app_settings(settings_path, s)
                with open(settings_path, encoding="utf-8") as fh:
                    raw = json.load(fh)
                self.assertEqual(raw["lan_server_password"], "")
                self.assertEqual(store[KEYRING_LAN_SERVER_ACCOUNT], secret_val)

                loaded = get_default_app_settings()
                load_app_settings(settings_path, loaded)
                self.assertEqual(loaded["lan_server_password"], secret_val)


class TestLanDeliveryServerHTTP(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="fbc_test_lan_")
        self.tmp_dir = self._tmp.name

        self.ready_epub = os.path.join(self.tmp_dir, "Дюна.epub")
        with open(self.ready_epub, "wb") as fh:
            fh.write(b"EPUB-PAYLOAD-0123456789" * 10)

        self.source_fb2 = os.path.join(self.tmp_dir, "dune.fb2")
        with open(self.source_fb2, "wb") as fh:
            fh.write(b"<FictionBook><body><p>Hello Dune</p></body></FictionBook>")

        self.zip_path = os.path.join(self.tmp_dir, "archive.zip")
        with zipfile.ZipFile(self.zip_path, "w") as zf:
            zf.writestr("nested/book2.fb2", b"<FictionBook><body><p>From ZIP</p></body></FictionBook>")

        self.books = [
            LanQueueBook(
                item_id="1",
                title='Дюна <b>& "тест"</b>',
                author="Фрэнк Герберт",
                series="Хроники Дюны",
                num="1",
                source_format="fb2",
                target_format="epub3",
                target_filename="Дюна.epub",
                ready_paths=(self.ready_epub,),
                source_path=self.source_fb2,
                archive_entry=None,
                cover_bytes=bytes([0xFF, 0xD8, 0xFF, 0xE0]) + b"FAKEJPEG",
                cover_mime="image/jpeg",
                book_snapshot={"path": self.source_fb2, "meta": {"title": "Дюна"}},
            ),
            LanQueueBook(
                item_id="2",
                title="Книга из архива",
                author="Автор",
                series="",
                num="",
                source_format="fb2",
                target_format="epub3",
                target_filename="book2.epub",
                ready_paths=(),
                source_path=self.zip_path,
                archive_entry="nested/book2.fb2",
                cover_bytes=None,
                cover_mime=None,
                book_snapshot={"path": self.zip_path, "archive_entry": "nested/book2.fb2", "meta": {"title": "Книга из архива"}},
            ),
        ]

    def tearDown(self):
        self._tmp.cleanup()

    def test_html_shelf_cover_download_head_and_range(self):
        transfers = []
        srv = LanDeliveryServer(auth_mode="none", lan_only=True, on_transfer=transfers.append)
        srv.update_queue_snapshot(self.books)

        st, hdrs, raw = _dispatch_http(srv, "GET", "/")
        self.assertEqual(st, 200)
        self.assertEqual(hdrs.get("X-Content-Type-Options"), "nosniff")
        self.assertIn("default-src 'none'", hdrs.get("Content-Security-Policy", ""))
        body = raw.decode("utf-8")
        self.assertIn("&lt;b&gt;&amp; &quot;тест&quot;&lt;/b&gt;", body)
        self.assertNotIn("<b>&", body)
        self.assertNotIn(self.tmp_dir, body)

        # Проверка блокировки внешнего IP при lan_only=True
        pub_ip = ".".join(("8", "8", "8", "8"))
        st_pub, _, _ = _dispatch_http(srv, "GET", "/", client_ip=pub_ip)
        self.assertEqual(st_pub, 403)

        st, hdrs, cov = _dispatch_http(srv, "GET", "/queue/1/cover")
        self.assertEqual(st, 200)
        self.assertEqual(hdrs.get("Content-Type"), "image/jpeg")
        self.assertEqual(cov, bytes([0xFF, 0xD8, 0xFF, 0xE0]) + b"FAKEJPEG")

        st, hdrs, head_body = _dispatch_http(srv, "HEAD", "/queue/1/download?mode=ready&idx=0")
        self.assertEqual(st, 200)
        self.assertEqual(hdrs.get("Accept-Ranges"), "bytes")
        self.assertEqual(int(hdrs.get("Content-Length", "0")), os.path.getsize(self.ready_epub))
        self.assertEqual(head_body, b"")

        st, hdrs, dl_bytes = _dispatch_http(
            srv,
            "GET",
            "/queue/1/download?mode=ready&idx=0",
            headers={"User-Agent": "Kobo Touch"},
        )
        self.assertEqual(st, 200)
        self.assertIn("filename*=UTF-8''", hdrs.get("Content-Disposition", ""))
        self.assertEqual(len(dl_bytes), os.path.getsize(self.ready_epub))
        self.assertEqual(len(transfers), 1)
        self.assertEqual(transfers[0]["filename"], "Дюна.epub")
        self.assertEqual(transfers[0]["client_label"], "Kobo")

        st, _hdrs, part = _dispatch_http(srv, "GET", "/queue/1/download?mode=ready&idx=0", headers={"Range": "bytes=0-9"})
        self.assertEqual(st, 206)
        self.assertEqual(part, b"EPUB-PAYLO")

        st, _hdrs, _ = _dispatch_http(srv, "GET", "/queue/1/download?mode=ready&idx=0", headers={"Range": "bytes=999999-1000000"})
        self.assertEqual(st, 416)

        st, _hdrs, zip_raw = _dispatch_http(srv, "GET", "/queue/2/download?mode=source")
        self.assertEqual(st, 200)
        self.assertIn(b"From ZIP", zip_raw)

        st, _hdrs, _ = _dispatch_http(srv, "GET", "/queue/unknown-id/download?mode=source")
        self.assertEqual(st, 404)

    def test_token_and_basic_auth_modes(self):
        tok = uuid.uuid4().hex[:8]
        srv_tok = LanDeliveryServer(auth_mode="token", token=tok, lan_only=True)
        srv_tok.update_queue_snapshot(self.books)

        st, _hdrs, _ = _dispatch_http(srv_tok, "GET", "/")
        self.assertEqual(st, 403)
        st, _hdrs, _ = _dispatch_http(srv_tok, "GET", f"/s/{tok}/")
        self.assertEqual(st, 200)

        u_val = "reader"
        p_val = uuid.uuid4().hex[:10]
        srv_basic = LanDeliveryServer(auth_mode="basic", username=u_val, password=p_val, lan_only=True)
        srv_basic.update_queue_snapshot(self.books)

        st, _hdrs, _ = _dispatch_http(srv_basic, "GET", "/")
        self.assertEqual(st, 401)
        b64_val = base64.b64encode(f"{u_val}:{p_val}".encode()).decode("ascii")
        st, _hdrs, _ = _dispatch_http(srv_basic, "GET", "/", headers={"Authorization": f"Basic {b64_val}"})
        self.assertEqual(st, 200)

    def test_on_the_fly_conversion_and_cache_reuse(self):
        fake_fbc = os.path.join(self.tmp_dir, "fbc_fake")
        with open(fake_fbc, "wb") as fh:
            fh.write(b"fake")

        call_count = {"n": 0}

        def _fake_convert(_fbc_cmd, _cfg, _base, _data, dest_dir, _fmt, _styles, **_kwargs):
            call_count["n"] += 1
            out_fp = os.path.join(dest_dir, "converted_book.epub")
            with open(out_fp, "wb") as fh:
                fh.write(b"CONVERTED-EPUB-BYTES")
            return [out_fp]

        srv = LanDeliveryServer(
            auth_mode="none",
            lan_only=True,
            convert_context_provider=lambda: {
                "fbc_cmd": fake_fbc,
                "fbc_config": "",
                "base_dir": self.tmp_dir,
                "title_style_params": {},
                "selected_format": "epub3",
            },
        )
        srv._cache = _LanConversionCache()
        srv.update_queue_snapshot([self.books[1]])
        cache_dir = srv._cache.cache_dir
        try:
            with patch("core.lan_server.convert_book_file", side_effect=_fake_convert):
                st1, _h1, b1 = _dispatch_http(srv, "GET", "/queue/2/download?mode=convert")
                self.assertEqual(st1, 200)
                self.assertEqual(b1, b"CONVERTED-EPUB-BYTES")
                st2, _h2, b2 = _dispatch_http(srv, "GET", "/queue/2/download?mode=convert")
                self.assertEqual(st2, 200)
                self.assertEqual(b2, b"CONVERTED-EPUB-BYTES")
            self.assertEqual(call_count["n"], 1)
        finally:
            srv.stop()
            self.assertFalse(os.path.exists(cache_dir))

    def test_cleaned_overlay_propagates_to_opds_convert_and_source_and_invalidates_cache(self):
        from ui.controllers.lan_server_controller import LanServerController

        fake_fbc = os.path.join(self.tmp_dir, "fbc_fake")
        with open(fake_fbc, "wb") as fh:
            fh.write(b"fake")

        cleaned_fb2 = os.path.join(self.tmp_dir, "cleaned_overlay.fb2")
        with open(cleaned_fb2, "wb") as fh:
            fh.write(b"<FictionBook><body><p>CLEANED-CONTENT</p></body></FictionBook>")

        class _SnapHost(LanServerController):
            def __init__(self, tmp_dir, src_fb2, ready_epub):
                self.app_settings = get_default_app_settings()
                self.app_settings["output_format"] = "epub3"
                self.app_settings["save_mode"] = "custom"
                self.app_settings["custom_output_dir"] = tmp_dir
                self.files_data = {
                    "1": {
                        "path": src_fb2,
                        "archive_entry": None,
                        "display_name": "dune.fb2",
                        "source_format": "fb2",
                        "meta": {"title": "Дюна", "first": "", "mid": "", "last": ""},
                        "orig_meta": {"title": "Дюна", "first": "", "mid": "", "last": ""},
                        "cover_bytes": None,
                        "cover_mime": None,
                        "cover_modified": False,
                        "converted_outputs": [],
                    }
                }
                self._ready = ready_epub

            def simulate_fbc_target(self, _meta):
                return os.path.basename(self._ready)

        host = _SnapHost(self.tmp_dir, self.source_fb2, self.ready_epub)
        # 1. До очистки — существующий ready_epub на диске подхватывается
        books_before, ready_before = host._build_lan_queue_snapshot()
        self.assertEqual(ready_before, 1)
        self.assertEqual(books_before[0].ready_paths, (self.ready_epub,))

        # 2. После очистки Чистильщиком — старый ready_epub игнорируется, а cleaned_xml_path попадает в book_snapshot
        host.files_data["1"]["cleaned_xml_path"] = cleaned_fb2
        host.files_data["1"]["content_modified"] = True
        books_after, ready_after = host._build_lan_queue_snapshot()
        self.assertEqual(ready_after, 0)
        self.assertEqual(books_after[0].ready_paths, ())
        self.assertEqual(books_after[0].book_snapshot["cleaned_xml_path"], cleaned_fb2)
        self.assertTrue(books_after[0].book_snapshot["content_modified"])

        # 3. Запущенный LAN/OPDS-сервер: сначала конвертирует оригинал, затем обновляется снимок после Чистильщика
        srv = LanDeliveryServer(
            auth_mode="none",
            lan_only=True,
            convert_context_provider=lambda: {
                "fbc_cmd": fake_fbc,
                "fbc_config": "",
                "base_dir": self.tmp_dir,
                "title_style_params": {},
                "selected_format": "epub3",
            },
        )
        srv._cache = _LanConversionCache()
        srv.update_queue_snapshot([
            LanQueueBook(
                item_id="1",
                title="Дюна",
                author="",
                series="",
                num="",
                source_format="fb2",
                target_format="epub3",
                target_filename="dune.epub",
                ready_paths=(),
                source_path=self.source_fb2,
                archive_entry=None,
                cover_bytes=None,
                cover_mime=None,
                book_snapshot={"path": self.source_fb2, "meta": {"title": "Дюна"}},
            )
        ])

        seen_cleaned_paths = []

        def _fake_convert(_fbc_cmd, _cfg, _base, data, dest_dir, _fmt, _styles, **_kwargs):
            cpath = data.get("cleaned_xml_path", "")
            seen_cleaned_paths.append(cpath)
            out_fp = os.path.join(dest_dir, "out.epub")
            with open(out_fp, "wb") as fh:
                fh.write(b"CLEANED-EPUB" if cpath else b"RAW-EPUB")
            return [out_fp]

        try:
            with patch("core.lan_server.convert_book_file", side_effect=_fake_convert):
                st1, _h1, b1 = _dispatch_http(srv, "GET", "/queue/1/download?mode=convert")
                self.assertEqual(st1, 200)
                self.assertEqual(b1, b"RAW-EPUB")

                # Обновляем снимок после очистки Чистильщиком — кэш должен сброситься, а convert получить cleaned_xml_path
                srv.update_queue_snapshot(books_after)
                st2, _h2, b2 = _dispatch_http(srv, "GET", "/queue/1/download?mode=convert")
                self.assertEqual(st2, 200)
                self.assertEqual(b2, b"CLEANED-EPUB")
                self.assertEqual(seen_cleaned_paths, ["", cleaned_fb2])

                # mode=source тоже отдаёт очищенный FB2-оверлей, а не грязный исходник
                st3, _h3, src_b = _dispatch_http(srv, "GET", "/queue/1/download?mode=source")
                self.assertEqual(st3, 200)
                self.assertIn(b"CLEANED-CONTENT", src_b)
        finally:
            srv.stop()


class TestLanOpdsServer(unittest.TestCase):
    """Тесты встроенного мини-OPDS 1.2 + OpenSearch 1.1 поверх локального INPX-кэша и user_state.db."""

    def setUp(self):
        import xml.etree.ElementTree as ET

        from core.inpx_library import InpxLibraryIndex
        from core.user_state import UserStateStore

        self.ET = ET
        self._tmp = tempfile.TemporaryDirectory(prefix="fbc_test_opds_")
        self.tmp_dir = self._tmp.name
        self.inpx_path = os.path.join(self.tmp_dir, "lib.inpx")
        self.db_path = os.path.join(self.tmp_dir, "library_cache.sqlite")
        self.state_db = os.path.join(self.tmp_dir, "user_state.db")

        fake_jpeg = bytes([0xFF, 0xD8, 0xFF, 0xE0]) + b"OPDSCOVERJPEG"
        b64_cov = base64.b64encode(fake_jpeg).decode("ascii")
        self.fake_jpeg = fake_jpeg

        fb2_with_cover = (
            '<?xml version="1.0" encoding="utf-8"?>'
            '<FictionBook xmlns="http://www.gribuser.ru/xml/fictionbook/2.0" '
            'xmlns:l="http://www.w3.org/1999/xlink">'
            "<description><title-info>"
            "<author><first-name>Аркадий</first-name><last-name>Стругацкий</last-name></author>"
            "<book-title>Пикник на обочине</book-title>"
            '<coverpage><image l:href="#cover.jpg"/></coverpage>'
            "<lang>ru</lang>"
            "</title-info></description>"
            "<body><section><p>Счастье для всех, даром!</p></section></body>"
            f'<binary id="cover.jpg" content-type="image/jpeg">{b64_cov}</binary>'
            "</FictionBook>"
        ).encode()

        fb2_plain = (
            '<?xml version="1.0" encoding="utf-8"?>'
            '<FictionBook xmlns="http://www.gribuser.ru/xml/fictionbook/2.0">'
            "<description><title-info>"
            "<author><first-name>Аркадий</first-name><last-name>Стругацкий</last-name></author>"
            "<book-title>Трудно быть богом</book-title>"
            "<lang>ru</lang>"
            "</title-info></description>"
            "<body><section><p>Текст второй книги.</p></section></body>"
            "</FictionBook>"
        ).encode()

        zip_books = os.path.join(self.tmp_dir, "fb2-01.zip")
        with zipfile.ZipFile(zip_books, "w") as zf:
            zf.writestr("101.fb2", fb2_with_cover)
            zf.writestr("102.fb2", fb2_plain)
            for idx in range(3, 10):
                zf.writestr(f"10{idx}.fb2", fb2_plain)

        sep = "\x04"
        rows = [
            sep.join(["Стругацкий,Аркадий,:", "sf:", "Пикник на обочине", "Мир Полудня", "1", "101", "300000", "5001", "0", "fb2", "2022-05-01", "ru", "5", ""]),
            sep.join(["Стругацкий,Аркадий,:", "sf:", "Трудно быть богом", "Мир Полудня", "2", "102", "350000", "5002", "0", "fb2", "2022-05-02", "ru", "5", ""]),
            sep.join(["Herbert,Frank,:", "sf_space:", "Dune", "Dune Chronicles", "1", "103", "500000", "5003", "0", "fb2", "2022-05-03", "en", "5", ""]),
        ]
        for i in range(4, 10):
            rows.append(
                sep.join(["Стругацкий,Аркадий,:", "sf:", f"Том {i}", "Мир Полудня", str(i), f"10{i}", "120000", f"500{i}", "0", "fb2", "2022-05-04", "ru", "4", ""])
            )

        with zipfile.ZipFile(self.inpx_path, "w") as zf:
            zf.writestr("collection.info", b"HomeLib\r\nhomelib\r\n0\r\nTest\r\n")
            zf.writestr("version.info", b"20261205\r\n")
            zf.writestr("fb2-01.inp", ("\r\n".join(rows) + "\r\n").encode())

        self.index = InpxLibraryIndex(self.db_path)
        self.index.build_index(self.inpx_path)

        self.store = UserStateStore(self.state_db)
        book_row_1 = self.index.search("Пикник")["items"][0]
        book_row_2 = self.index.search("Трудно")["items"][0]
        self.book_id_1 = book_row_1["id"]
        self.store.set_status(book_row_1, "reading")
        self.store.set_status(book_row_2, "want")
        sh = self.store.create_shelf("В дорогу")
        self.shelf_id = sh.id
        self.store.set_book_shelf(book_row_1, sh.id, True)

        self.fake_fbc = os.path.join(self.tmp_dir, "fbc_fake")
        with open(self.fake_fbc, "wb") as fh:
            fh.write(b"fake")

        self.srv = LanDeliveryServer(
            auth_mode="none",
            lan_only=True,
            inpx_index=self.index,
            inpx_path=self.inpx_path,
            user_state_store=self.store,
            opds_enabled=True,
            opds_page_size=5,
            convert_context_provider=lambda: {
                "fbc_cmd": self.fake_fbc,
                "fbc_config": "",
                "base_dir": self.tmp_dir,
                "title_style_params": {},
                "selected_format": "epub3",
            },
        )
        self.srv._cache = _LanConversionCache()

    def tearDown(self):
        self.srv.stop()
        self.store.close()
        self.index.close()
        self._tmp.cleanup()

    def test_opds_root_opensearch_and_queue(self):
        st, hdrs, body = _dispatch_http(self.srv, "GET", "/opds")
        self.assertEqual(st, 200)
        self.assertIn("kind=navigation", hdrs.get("Content-Type", ""))
        root = self.ET.fromstring(body)
        ns = {"a": "http://www.w3.org/2005/Atom"}
        hrefs = [el.attrib.get("href", "") for el in root.findall("a:entry/a:link", ns)]
        self.assertIn("/opds/queue", hrefs)
        self.assertIn("/opds/authors", hrefs)
        self.assertIn("/opds/series", hrefs)
        self.assertIn("/opds/genres", hrefs)
        self.assertIn("/opds/shelves", hrefs)
        self.assertNotIn(self.tmp_dir, body.decode("utf-8"))

        st, hdrs, os_xml = _dispatch_http(self.srv, "GET", "/opds/opensearch.xml")
        self.assertEqual(st, 200)
        self.assertIn("opensearchdescription+xml", hdrs.get("Content-Type", ""))
        self.assertIn("/opds/search?q={searchTerms}", os_xml.decode("utf-8"))

        st, hdrs, q_xml = _dispatch_http(self.srv, "GET", "/opds/queue")
        self.assertEqual(st, 200)
        self.assertIn("kind=acquisition", hdrs.get("Content-Type", ""))
        self.ET.fromstring(q_xml)

    def test_opds_search_pagination_authors_series_genres_and_shelves(self):
        ns = {"a": "http://www.w3.org/2005/Atom"}

        st, _h, body1 = _dispatch_http(self.srv, "GET", "/opds/search?q=%D0%A1%D1%82%D1%80%D1%83%D0%B3%D0%B0%D1%86%D0%BA%D0%B8%D0%B9")
        self.assertEqual(st, 200)
        f1 = self.ET.fromstring(body1)
        self.assertEqual(len(f1.findall("a:entry", ns)), 5)
        next_links = [el.attrib["href"] for el in f1.findall("a:link", ns) if el.attrib.get("rel") == "next"]
        self.assertEqual(len(next_links), 1)
        self.assertIn("page=2", next_links[0])

        st, _h, body2 = _dispatch_http(self.srv, "GET", next_links[0])
        self.assertEqual(st, 200)
        f2 = self.ET.fromstring(body2)
        self.assertEqual(len(f2.findall("a:entry", ns)), 3)
        prev_links = [el.attrib["href"] for el in f2.findall("a:link", ns) if el.attrib.get("rel") == "previous"]
        self.assertEqual(len(prev_links), 1)

        st, _h, a_alpha = _dispatch_http(self.srv, "GET", "/opds/authors")
        self.assertEqual(st, 200)
        self.assertIn("/opds/authors/letter/", a_alpha.decode("utf-8"))

        st, _h, a_letter = _dispatch_http(self.srv, "GET", "/opds/authors/letter/%D0%A1")
        self.assertEqual(st, 200)
        fl = self.ET.fromstring(a_letter)
        author_href = fl.find("a:entry/a:link", ns).attrib["href"]
        st, _h, a_books = _dispatch_http(self.srv, "GET", author_href)
        self.assertEqual(st, 200)
        self.assertGreaterEqual(len(self.ET.fromstring(a_books).findall("a:entry", ns)), 1)

        st, _h, s_letter = _dispatch_http(self.srv, "GET", "/opds/series/letter/%D0%9C")
        self.assertEqual(st, 200)
        ser_href = self.ET.fromstring(s_letter).find("a:entry/a:link", ns).attrib["href"]
        st, _h, s_books = _dispatch_http(self.srv, "GET", ser_href)
        self.assertEqual(st, 200)
        self.assertEqual(len(self.ET.fromstring(s_books).findall("a:entry", ns)), 5)

        st, _h, g_list = _dispatch_http(self.srv, "GET", "/opds/genres")
        self.assertEqual(st, 200)
        self.assertIn("/opds/genres/sf_space", g_list.decode("utf-8"))
        st, _h, g_books = _dispatch_http(self.srv, "GET", "/opds/genres/sf_space")
        self.assertEqual(st, 200)
        self.assertIn("Dune", g_books.decode("utf-8"))

        st, _h, sh_nav = _dispatch_http(self.srv, "GET", "/opds/shelves")
        self.assertEqual(st, 200)
        self.assertIn("В дорогу", sh_nav.decode("utf-8"))
        st, _h, sh_reading = _dispatch_http(self.srv, "GET", "/opds/shelves/status/reading")
        self.assertEqual(st, 200)
        self.assertIn("Пикник на обочине", sh_reading.decode("utf-8"))
        st, _h, sh_custom = _dispatch_http(self.srv, "GET", f"/opds/shelves/shelf/{self.shelf_id}")
        self.assertEqual(st, 200)
        self.assertIn("Пикник на обочине", sh_custom.decode("utf-8"))

    def test_opds_cover_fb2_download_range_and_on_the_fly_convert(self):
        st, hdrs, cov = _dispatch_http(self.srv, "GET", f"/opds/cover/{self.book_id_1}")
        self.assertEqual(st, 200)
        self.assertEqual(hdrs.get("Content-Type"), "image/jpeg")
        self.assertEqual(cov, self.fake_jpeg)

        st, hdrs, head_b = _dispatch_http(self.srv, "HEAD", f"/opds/book/{self.book_id_1}/fb2")
        self.assertEqual(st, 200)
        self.assertEqual(head_b, b"")
        self.assertEqual(hdrs.get("Accept-Ranges"), "bytes")

        st, hdrs, fb2_bytes = _dispatch_http(
            self.srv,
            "GET",
            f"/opds/book/{self.book_id_1}/fb2",
            headers={"User-Agent": "KOReader/2024.07"},
        )
        self.assertEqual(st, 200)
        self.assertIn("filename*=UTF-8''", hdrs.get("Content-Disposition", ""))
        self.assertIn(b"FictionBook", fb2_bytes)

        st, _hdrs, part = _dispatch_http(
            self.srv,
            "GET",
            f"/opds/book/{self.book_id_1}/fb2",
            headers={"Range": "bytes=0-4"},
        )
        self.assertEqual(st, 206)
        self.assertEqual(part, b"<?xml")

        calls = {"n": 0}

        def _fake_convert(_fbc_cmd, _cfg, _base, _data, dest_dir, _fmt, _styles, **_kwargs):
            calls["n"] += 1
            out_fp = os.path.join(dest_dir, "opds_converted.epub")
            with open(out_fp, "wb") as fh:
                fh.write(b"OPDS-EPUB3-DATA")
            return [out_fp]

        with patch("core.lan_server.convert_book_file", side_effect=_fake_convert):
            st1, _h1, b1 = _dispatch_http(self.srv, "GET", f"/opds/book/{self.book_id_1}/epub3")
            self.assertEqual(st1, 200)
            self.assertEqual(b1, b"OPDS-EPUB3-DATA")
            st2, _h2, b2 = _dispatch_http(self.srv, "GET", f"/opds/book/{self.book_id_1}/epub3")
            self.assertEqual(st2, 200)
            self.assertEqual(b2, b"OPDS-EPUB3-DATA")
        self.assertEqual(calls["n"], 1)

        st_bad, _, _ = _dispatch_http(self.srv, "GET", f"/opds/book/{self.book_id_1}/exe")
        self.assertEqual(st_bad, 400)


class TestLanServerDialogUI(unittest.TestCase):
    def test_dialog_renders_qr_mode_switch_background_and_transfer_log(self):
        from PyQt6.QtWidgets import QApplication

        from ui.dialogs.lan_server_dialog import LanServerDialog

        app = QApplication.instance() or QApplication([])
        ip_a = ".".join(("192", "168", "1", "42"))
        ip_b = ".".join(("10", "0", "0", "5"))
        bg_events: list[bool] = []
        dlg = LanServerDialog(
            None,
            ips=[ip_a, ip_b],
            port=8787,
            url_builder=lambda ip: f"http://{ip}:8787/",
            opds_url_builder=lambda ip: f"http://{ip}:8787/opds",
            opds_badge_text="OPDS: HomeLib • 100",
            initial_mode="web",
            books_count=3,
            ready_count=2,
            auth_mode="none",
            lan_only=True,
            background_mode=False,
            initial_transfers=[
                {"timestamp": "11:55:00", "client_label": "KOReader", "filename": "prev.fb2", "size_bytes": 1024}
            ],
        )
        dlg.background_mode_changed.connect(bg_events.append)
        try:
            self.assertEqual(dlg.lbl_url.text(), f"http://{ip_a}:8787/")
            pm = dlg.qr_label.pixmap()
            self.assertIsNotNone(pm)
            self.assertFalse(pm.isNull())
            self.assertIn("prev.fb2", dlg.log_view.toPlainText())
            self.assertFalse(dlg.keep_running_on_close)
            self.assertTrue(dlg.btn_stop_server.isHidden())

            dlg.chk_keep_background.setChecked(True)
            app.processEvents()
            self.assertTrue(dlg.keep_running_on_close)
            self.assertFalse(dlg.btn_stop_server.isHidden())
            self.assertEqual(bg_events, [True])

            dlg.set_mode("opds")
            self.assertEqual(dlg.lbl_url.text(), f"http://{ip_a}:8787/opds")
            self.assertIn("HomeLib", dlg.lbl_books_badge.text())

            dlg.transfer_received.emit({
                "timestamp": "12:00:00",
                "client_label": "Kobo",
                "filename": "book.kepub.epub",
                "size_bytes": 2048,
            })
            app.processEvents()
            self.assertIn("Kobo", dlg.log_view.toPlainText())
            self.assertIn("book.kepub.epub", dlg.log_view.toPlainText())

            dlg._on_stop_server_clicked()
            self.assertFalse(dlg.keep_running_on_close)
        finally:
            dlg.close()
            dlg.deleteLater()
            app.processEvents()

    def test_lan_controller_background_mode_tray_and_settings_section(self):
        from PyQt6.QtWidgets import QApplication, QMenu, QWidget

        from ui.controllers.lan_server_controller import LanServerController
        from ui.controllers.tray_controller import TrayWatchController
        from ui.pages.settings_page import apply_settings_filter_and_visibility, build_settings_page

        app = QApplication.instance() or QApplication([])

        class _FakeTrayIcon:
            def __init__(self):
                self.tooltip = ""

            def setToolTip(self, text: str) -> None:
                self.tooltip = text

        class _FakeRunningLanServer(LanDeliveryServer):
            def __init__(self, **kwargs):
                super().__init__(**kwargs)
                self._fake_running = False

            @property
            def is_running(self) -> bool:
                return self._fake_running

            def start(self, *, bind_host="0.0.0.0", port=8787, fallback_random_port=True) -> int:
                self._port = int(port or 8787)
                self._fake_running = True
                return self._port

            def stop(self, timeout=3.0) -> None:
                self._fake_running = False
                self._port = 0

        class _DummyHost(LanServerController, TrayWatchController):
            def __init__(self):
                self.app_name = "FBC GUI"
                self.app_version = "2.17"
                self.base_dir = tempfile.gettempdir()
                self.app_settings = get_default_app_settings()
                self.files_data = {}
                self._lan_server = None
                self._tray_icon = _FakeTrayIcon()
                self._tray_menu = QMenu()
                self._watch_busy = False
                self._watch_busy_label = ""
                self.watch_manager = None
                self.btn_lan_server = None
                self.saved_count = 0

            def save_app_settings(self):
                self.saved_count += 1

            def refresh_settings_visibility(self):
                apply_settings_filter_and_visibility(self, reset_scroll=False)

            def __getattr__(self, name):
                if name.startswith("_"):
                    raise AttributeError(name)
                return lambda *a, **kw: None

        host = _DummyHost()
        container = QWidget()
        try:
            from core.i18n import tr

            build_settings_page(host, container)
            host._settings_active_category = "delivery"
            apply_settings_filter_and_visibility(host, reset_scroll=False)

            # При auth_mode="none" строка Basic Auth скрыта, при "basic" — показана
            self.assertFalse(host.lan_user_edit.isVisibleTo(container))
            host.on_lan_server_setting_changed("lan_server_auth_mode", "basic")
            self.assertTrue(host.lan_user_edit.isVisibleTo(container))
            host.on_lan_server_setting_changed("lan_server_auth_mode", "none")

            # Трей при остановленном сервере содержит пункт запуска
            host.refresh_tray_menu()
            stopped_actions = [a.text() for a in host._tray_menu.actions() if a.text()]
            self.assertIn(tr("lan_server.tray_start"), stopped_actions)

            # Запуск в фоне без реального socket.bind()
            with patch("ui.controllers.lan_server_controller.LanDeliveryServer", _FakeRunningLanServer):
                self.assertTrue(host.start_lan_server_background(quiet=True))
                self.assertTrue(host.is_lan_server_running())
                web_url, opds_url = host.get_lan_server_urls()
                self.assertTrue(web_url.endswith(":8787/"))
                self.assertTrue(opds_url.endswith(":8787/opds"))

                # Живая синхронизация очереди
                host.files_data["1"] = {
                    "path": "",
                    "display_name": "TestBook.fb2",
                    "source_format": "fb2",
                    "meta": {"title": "TestBook", "first": "", "mid": "", "last": "Author"},
                    "orig_meta": {},
                }
                cnt, _ready = host.sync_lan_server_queue_snapshot()
                self.assertEqual(cnt, 1)
                self.assertEqual(len(host._lan_server.get_queue_snapshot()), 1)

                # Трей при запущенном сервере показывает URL, QR, копирование OPDS и остановку
                host.refresh_tray_menu()
                running_actions = [a.text() for a in host._tray_menu.actions() if a.text()]
                self.assertTrue(any(":8787/opds" in t for t in running_actions))
                self.assertIn(":8787/opds", host._tray_icon.tooltip)

                # Остановка сервера
                host.stop_lan_server()
                self.assertFalse(host.is_lan_server_running())
                self.assertEqual(host.get_lan_server_urls(), ("", ""))

                # Автостарт при выключенном флаге не запускает сервер, при включённом — запускает
                host.app_settings["lan_server_autostart"] = "false"
                host.init_lan_server_autostart()
                self.assertFalse(host.is_lan_server_running())

                host.app_settings["lan_server_autostart"] = "true"
                host.init_lan_server_autostart()
                self.assertTrue(host.is_lan_server_running())
                host.stop_lan_server()
        finally:
            host._tray_menu.deleteLater()
            container.deleteLater()
            app.processEvents()


if __name__ == "__main__":
    unittest.main()
