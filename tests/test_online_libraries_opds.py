"""Тесты OPDS 1.2/2.0 провайдера и менеджера скачивания сетевых библиотек."""

from __future__ import annotations

import io
import json
import os
import tempfile
import threading
import time
import unittest
import zipfile
from unittest.mock import patch

from core.online_libraries import (
    AUTH_BASIC,
    AUTH_BEARER,
    AUTH_NONE,
    MEDIA_TYPE_AUDIO,
    MEDIA_TYPE_COMIC,
    MEDIA_TYPE_TEXT,
    PROVIDER_OPDS,
    AuthRequiredError,
    LibrarySourceConfig,
    OnlineLibraryCatalogIndex,
    OnlineLibraryCredentials,
    OnlineLibraryDownloadManager,
    OnlineLibraryError,
    OpdsLibraryProvider,
    RemoteBook,
    create_provider,
    validate_downloaded_archive,
)
from core.zip_security import ZipReadBudget


class TestOpdsLibraryProvider(unittest.TestCase):
    def test_provider_registered_in_factory(self):
        src = LibrarySourceConfig(
            source_id="opds_main",
            provider_type=PROVIDER_OPDS,
            name="Test OPDS",
            url="https://example.com/opds",
        )
        prov = create_provider(src)
        self.assertIsInstance(prov, OpdsLibraryProvider)


    def test_opds2_parse_and_search(self):
        feed_json = {
            "metadata": {"title": "OPDS 2.0 Feed"},
            "links": [{"rel": "search", "href": "/search{?query}", "type": "application/opds+json"}],
            "publications": [
                {
                    "metadata": {
                        "identifier": "id-1",
                        "title": "Sample Book Two",
                        "author": [{"name": "Writer Alpha"}],
                        "language": "en",
                        "published": "2021-08-01",
                        "belongsTo": {"series": {"name": "Alpha Cycle", "position": 1}},
                    },
                    "links": [
                        {
                            "rel": "acquisition",
                            "href": "/files/item.epub",
                            "type": "application/epub+zip",
                            "size": 54321,
                        }
                    ],
                },
            ],
        }
        src = LibrarySourceConfig(
            source_id="opds_v2",
            provider_type=PROVIDER_OPDS,
            name="OPDS2",
            url="https://example.com/catalog.json",
        )
        prov = OpdsLibraryProvider(src)
        parsed = prov._parse_opds2_json(json.dumps(feed_json).encode("utf-8"), src.url)
        self.assertEqual(parsed["format"], "opds2")
        self.assertEqual(len(parsed["books"]), 1)
        self.assertEqual(parsed["books"][0].series, "Alpha Cycle")
        self.assertEqual(parsed["books"][0].series_index, "1")

    def test_auth_same_origin_policy(self):
        store: dict[str, str] = {}
        creds = OnlineLibraryCredentials(
            saver_fn=lambda a, v: (store.__setitem__(a, v) is None),
            loader_fn=lambda a: store.get(a, ""),
            availability_fn=lambda: True,
        )
        creds.save_secret("s1", "v1", kind="secret")
        src = LibrarySourceConfig(
            source_id="s1",
            provider_type=PROVIDER_OPDS,
            name="S1",
            url="https://a.test/opds",
            auth_type=AUTH_BASIC,
            username="u1",
            allow_private_ips=True,
        )
        prov = OpdsLibraryProvider(src, credentials=creds)
        self.assertTrue(bool(prov._auth_headers_for("https://a.test/item")))
        self.assertEqual(prov._auth_headers_for("https://b.test/item"), {})
        self.assertTrue(prov._allow_private_for("https://a.test/item"))
        self.assertFalse(prov._allow_private_for("https://b.test/item"))

    def test_opds1_pagination_cycle_guard_and_media_types(self):
        page1_xml = (
            b'<?xml version="1.0" encoding="utf-8"?>'
            b'<feed>'
            b'<title>Sample Catalog</title>'
            b'<link rel="next" href="/opds?page=2" type="application/atom+xml"/>'
            b'<entry>'
            b'<id>item-1</id>'
            b'<title>Sample Novel</title>'
            b'<author><name>Author One</name></author>'
            b'<author><name>Author Two</name></author>'
            b'<category label="Science Fiction"/>'
            b'<language>ru</language>'
            b'<issued>2020</issued>'
            b'<summary>Sample summary text.</summary>'
            b'<meta name="calibre:series" content="Sample Series"/>'
            b'<meta name="calibre:series_index" content="3"/>'
            b'<link rel="acquisition" href="/item/1.fb2" type="application/fb2+xml" length="12345"/>'
            b'<link rel="acquisition" href="/item/1.epub" type="application/epub+zip"/>'
            b'</entry>'
            b'<entry>'
            b'<id>nav-only</id>'
            b'<title>Navigation Folder</title>'
            b'<link rel="subsection" href="/opds/authors" type="application/atom+xml"/>'
            b'</entry>'
            b'<entry>'
            b'<id>audio-1</id>'
            b'<title>Sample Audio</title>'
            b'<author><name>Narrator One</name></author>'
            b'<link rel="acquisition" href="/item/a1.m4b" type="audio/mp4"/>'
            b'</entry>'
            b'</feed>'
        )
        page2_xml = (
            b'<?xml version="1.0" encoding="utf-8"?>'
            b'<feed>'
            b'<title>Sample Catalog Page 2</title>'
            b'<link rel="next" href="https://a.test/opds" type="application/atom+xml"/>'
            b'<entry>'
            b'<id>drm-1</id>'
            b'<title>Protected Item</title>'
            b'<author><name>Author Three</name></author>'
            b'<link rel="acquisition" href="/item/r1.acsm" type="application/vnd.adobe.adept+xml"/>'
            b'</entry>'
            b'</feed>'
        )
        pages = {
            "https://a.test/opds": (page1_xml, "application/atom+xml"),
            "https://a.test/opds?page=2": (page2_xml, "application/atom+xml"),
        }
        calls: list[str] = []

        def _fake_fetch(url, **_kw):
            calls.append(url)
            return pages[url]

        src = LibrarySourceConfig(
            source_id="opds_1",
            provider_type=PROVIDER_OPDS,
            name="Sample",
            url="https://a.test/opds",
        )
        prov = OpdsLibraryProvider(src)
        with patch.object(prov, "_fetch_bytes", side_effect=_fake_fetch):
            ok, info = prov.check_session()
            self.assertTrue(ok)
            self.assertIn("OPDS 1.2", info)
            books, sync_res = prov.sync_catalog()

        self.assertEqual(len(books), 3)
        self.assertEqual(sync_res.total_remote, 3)
        self.assertEqual(sync_res.skipped_media, 1)
        self.assertEqual(sync_res.drm_only, 1)
        self.assertEqual(calls.count("https://a.test/opds?page=2"), 1)
        self.assertEqual(books[0].authors, ("Author One", "Author Two"))
        self.assertEqual(books[0].series, "Sample Series")
        self.assertEqual(books[0].series_index, "3")
        self.assertEqual(books[0].media_type, MEDIA_TYPE_TEXT)
        self.assertEqual(books[0].available_formats, ("fb2", "epub"))
        self.assertEqual(books[0].size_bytes, 12345)
        self.assertEqual(books[1].media_type, MEDIA_TYPE_AUDIO)
        self.assertTrue(books[2].is_drm_only)

    def test_opds_bearer_auth_and_401_handling(self):
        store: dict[str, str] = {}
        creds = OnlineLibraryCredentials(
            saver_fn=lambda a, v: (store.__setitem__(a, v) is None),
            loader_fn=lambda a: store.get(a, ""),
            availability_fn=lambda: True,
        )
        creds.save_secret("s2", "tok-val", kind="token")
        src = LibrarySourceConfig(
            source_id="s2",
            provider_type=PROVIDER_OPDS,
            name="Bearer OPDS",
            url="https://a.test/opds",
            auth_type=AUTH_BEARER,
        )
        prov = OpdsLibraryProvider(src, credentials=creds)
        hdrs = prov._auth_headers_for("https://a.test/item/1.epub")
        self.assertEqual(hdrs.get("Authorization"), "Bearer tok-val")
        self.assertEqual(prov._auth_headers_for("https://b.test/item/1.epub"), {})

        with patch.object(prov, "_fetch_bytes", side_effect=AuthRequiredError("HTTP 401")):
            ok, msg = prov.check_session()
            self.assertFalse(ok)
            self.assertIn("401", msg)
            with self.assertRaises(AuthRequiredError):
                prov.sync_catalog()

    def test_opds2_remote_search_and_comic_media_type(self):
        feed_json = {
            "metadata": {"title": "OPDS 2.0 Feed"},
            "links": [{"rel": "search", "href": "/search{?query}", "type": "application/opds+json"}],
            "publications": [
                {
                    "metadata": {
                        "@type": "comic",
                        "identifier": "c-1",
                        "title": "Sample Comic",
                        "author": "Artist Beta",
                    },
                    "links": [{"rel": "acquisition", "href": "/item/c1.cbz", "type": "application/vnd.comicbook+zip"}],
                }
            ],
        }
        payload = json.dumps(feed_json).encode("utf-8")
        src = LibrarySourceConfig(
            source_id="opds_v2",
            provider_type=PROVIDER_OPDS,
            name="OPDS2",
            url="https://a.test/catalog.json",
        )
        prov = OpdsLibraryProvider(src)
        with patch.object(prov, "_fetch_bytes", return_value=(payload, "application/opds+json")):
            found = prov.search_remote("Sample", limit=5)
            self.assertEqual(len(found), 1)
            self.assertEqual(found[0].media_type, MEDIA_TYPE_COMIC)

    def test_opds_fb3_format_detection_mime_and_url(self):
        from core.online_libraries.opds_provider import _detect_format

        self.assertEqual(_detect_format("application/fb3+zip", "/download/1"), "fb3")
        self.assertEqual(_detect_format("application/x-fb3+zip", "/download/1"), "fb3")
        self.assertEqual(_detect_format("application/vnd.fictionbook3+zip", "/download/1"), "fb3")
        self.assertEqual(_detect_format("application/octet-stream", "/files/book.fb3"), "fb3")
        self.assertEqual(_detect_format("application/zip", "/files/book.fb3.zip"), "fb3")

        feed_xml = (
            b'<?xml version="1.0" encoding="utf-8"?>'
            b"<feed><title>FB3 OPDS</title>"
            b"<entry><id>fb3-1</id><title>FB3 Book</title>"
            b"<author><name>Author One</name></author>"
            b'<link rel="acquisition" href="/item/7.fb3" type="application/fb3+zip"/>'
            b"</entry></feed>"
        )
        src = LibrarySourceConfig(
            source_id="opds_fb3",
            provider_type=PROVIDER_OPDS,
            name="OPDS FB3",
            url="https://a.test/opds",
        )
        prov = OpdsLibraryProvider(src)
        parsed = prov._parse_opds1_xml(feed_xml, src.url)
        self.assertEqual(len(parsed["books"]), 1)
        self.assertEqual(parsed["books"][0].available_formats, ("fb3",))
        self.assertEqual(parsed["books"][0].download_urls["fb3"], "https://a.test/item/7.fb3")


class _StubDownloadProvider(OpdsLibraryProvider):
    def __init__(self, source: LibrarySourceConfig, payloads: dict[str, bytes], delay: float = 0.0) -> None:
        super().__init__(source=source)
        self._payloads = payloads
        self._delay = delay
        self.download_calls: list[str] = []

    def download_book(
        self,
        book: RemoteBook,
        dest_path: str,
        *,
        preferred_formats=None,
        progress_callback=None,
        cancel_event=None,
    ) -> tuple[str, str]:
        self.download_calls.append(book.remote_id)
        if self._delay > 0:
            if cancel_event is not None:
                if cancel_event.wait(self._delay):
                    raise OnlineLibraryError("Cancelled")
            else:
                time.sleep(self._delay)
        fmt = self.select_best_format(book, preferred_formats=preferred_formats)
        assert fmt is not None
        data = self._payloads[book.remote_id]
        with open(dest_path, "wb") as fh:
            fh.write(data)
        if progress_callback is not None:
            progress_callback(len(data), len(data))
        return dest_path, fmt


class TestOnlineLibraryDownloadManager(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = self._tmp.name
        self.storage_dir = os.path.join(self.root, "lib_files")
        self.index = OnlineLibraryCatalogIndex(os.path.join(self.root, "catalog.db"))
        self.source = LibrarySourceConfig(
            source_id="opds_dl",
            provider_type=PROVIDER_OPDS,
            name="DL Source",
            url="https://a.test/opds",
            auth_type=AUTH_NONE,
        )

    def tearDown(self):
        self._tmp.cleanup()

    def _make_zip_bytes(self, inner_name: str, inner_content: bytes) -> bytes:
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            zf.writestr(inner_name, inner_content)
        return buf.getvalue()

    def test_download_layout_skips_existing_and_drm_and_updates_index(self):
        existing_file = os.path.join(self.storage_dir, "already.fb2")
        os.makedirs(self.storage_dir, exist_ok=True)
        with open(existing_file, "wb") as fh:
            fh.write(b"<FictionBook/>")

        b_ok = RemoteBook(
            source_id="opds_dl",
            remote_id="b1",
            title="Book One",
            authors=("Author Alpha",),
            series="Cycle One",
            series_index="1",
            available_formats=("fb2.zip",),
            download_urls={"fb2.zip": "https://a.test/item/b1.fb2.zip"},
        )
        b_existing = RemoteBook(
            source_id="opds_dl",
            remote_id="b2",
            title="Already Downloaded",
            authors=("Author Alpha",),
            available_formats=("fb2",),
            download_urls={"fb2": "https://a.test/item/b2.fb2"},
            local_path=existing_file,
            local_format="fb2",
        )
        b_drm = RemoteBook(
            source_id="opds_dl",
            remote_id="b3",
            title="Protected Only",
            authors=("Author Beta",),
            is_drm_only=True,
        )
        self.index.upsert_books("opds_dl", [b_ok, b_existing, b_drm])

        good_zip = self._make_zip_bytes("book.fb2", b"<FictionBook><body/></FictionBook>")
        prov = _StubDownloadProvider(self.source, payloads={"b1": good_zip})
        mgr = OnlineLibraryDownloadManager(prov, self.index, self.storage_dir, max_workers=2, min_request_interval=0.0)
        progress_events: list[tuple[int, int]] = []
        summary = mgr.download_books(
            [b_ok, b_existing, b_drm],
            progress_callback=lambda done, tot, _dl, _exp, _t: progress_events.append((done, tot)),
        )

        self.assertEqual(summary.total, 3)
        self.assertEqual(summary.downloaded, 1)
        self.assertEqual(summary.skipped, 2)
        self.assertEqual(summary.failed, 0)
        self.assertEqual(prov.download_calls, ["b1"])
        self.assertTrue(progress_events)

        saved_path = summary.tasks[0].local_path
        self.assertTrue(os.path.isfile(saved_path))
        self.assertTrue(saved_path.endswith(os.path.join("Alpha Author", "Cycle One", "01 - Book One.fb2.zip")))

        indexed = self.index.get_book("opds_dl", "b1")
        assert indexed is not None
        self.assertEqual(indexed.local_path, saved_path)
        self.assertEqual(indexed.local_format, "fb2.zip")

    def test_high_ratio_and_corrupt_zip_rejected_with_tmp_cleanup(self):
        oversized_zip = self._make_zip_bytes("big.fb2", b"A" * 65536)
        tmp_zip = os.path.join(self.root, "big.fb2.zip")
        with open(tmp_zip, "wb") as fh:
            fh.write(oversized_zip)
        with self.assertRaises(OnlineLibraryError):
            validate_downloaded_archive(
                tmp_zip,
                "fb2.zip",
                budget=ZipReadBudget(max_compression_ratio=5.0, min_ratio_check_bytes=1024),
            )

        b_bad = RemoteBook(
            source_id="opds_dl",
            remote_id="bad_zip",
            title="Broken Archive",
            authors=("Author",),
            available_formats=("fb2.zip",),
            download_urls={"fb2.zip": "https://a.test/item/bad.fb2.zip"},
        )
        prov = _StubDownloadProvider(self.source, payloads={"bad_zip": b"not-a-valid-zip"})
        mgr = OnlineLibraryDownloadManager(prov, self.index, self.storage_dir, max_workers=1, min_request_interval=0.0)
        summary = mgr.download_books([b_bad])

        self.assertEqual(summary.failed, 1)
        self.assertEqual(summary.downloaded, 0)
        leftover_tmp = []
        for _dp, _dn, fns in os.walk(self.storage_dir):
            leftover_tmp.extend(fn for fn in fns if fn.endswith(".tmp"))
        self.assertEqual(leftover_tmp, [])

    def test_cancellation_stops_remaining_tasks(self):
        books = [
            RemoteBook(
                source_id="opds_dl",
                remote_id=f"c{i}",
                title=f"Book {i}",
                authors=("Author",),
                available_formats=("fb2",),
                download_urls={"fb2": f"https://a.test/item/c{i}.fb2"},
            )
            for i in range(4)
        ]
        payloads = {b.remote_id: b"<FictionBook/>" for b in books}
        prov = _StubDownloadProvider(self.source, payloads=payloads, delay=0.02)
        cancel_ev = threading.Event()

        def _on_item(task):
            if task.status == "done":
                cancel_ev.set()

        mgr = OnlineLibraryDownloadManager(prov, self.index, self.storage_dir, max_workers=1, min_request_interval=0.0)
        summary = mgr.download_books(books, item_callback=_on_item, cancel_event=cancel_ev)

        self.assertEqual(summary.downloaded, 1)
        self.assertEqual(summary.cancelled, 3)
        self.assertEqual(summary.failed, 0)

    def test_download_skips_preexisting_file_in_storage_dir_without_network_and_updates_index(self):
        from core.online_libraries.storage import build_book_target_path

        book = RemoteBook(
            source_id="opds_dl",
            remote_id="pre_1",
            title="Already On Disk",
            authors=("Author Alpha",),
            available_formats=("fb2",),
            download_urls={"fb2": "https://a.test/item/pre_1.fb2"},
            local_path="",
        )
        self.index.upsert_books("opds_dl", [book])

        target_path = build_book_target_path(book, self.storage_dir, ext_or_format="fb2")
        os.makedirs(os.path.dirname(target_path), exist_ok=True)
        with open(target_path, "wb") as fh:
            fh.write(b"<FictionBook>existing</FictionBook>")

        prov = _StubDownloadProvider(self.source, payloads={"pre_1": b"<FictionBook>new</FictionBook>"})
        mgr = OnlineLibraryDownloadManager(prov, self.index, self.storage_dir, max_workers=1, min_request_interval=0.0)
        summary = mgr.download_books([book])

        self.assertEqual(summary.downloaded, 0)
        self.assertEqual(summary.skipped, 1)
        self.assertEqual(summary.failed, 0)
        self.assertEqual(prov.download_calls, [])
        self.assertEqual(summary.tasks[0].local_path, os.path.abspath(target_path))

        # Файл не перезаписан и дубликат "(2)" не создан
        with open(target_path, "rb") as fh:
            self.assertEqual(fh.read(), b"<FictionBook>existing</FictionBook>")
        self.assertEqual(os.listdir(os.path.dirname(target_path)), [os.path.basename(target_path)])

        # Индекс обновлён путём к уже существующему файлу
        indexed = self.index.get_book("opds_dl", "pre_1")
        assert indexed is not None
        self.assertEqual(indexed.local_path, os.path.abspath(target_path))
        self.assertEqual(indexed.local_format, "fb2")

    def test_download_replaces_zero_byte_stub_and_skips_lazy_format_collision(self):
        from core.online_libraries.storage import build_book_target_path

        # 1. Пустой (0 байт) битый файл в папке не блокирует скачивание
        b_stub = RemoteBook(
            source_id="opds_dl",
            remote_id="stub_1",
            title="Zero Byte Stub",
            authors=("Author Alpha",),
            available_formats=("fb2",),
            download_urls={"fb2": "https://a.test/item/stub_1.fb2"},
        )
        stub_path = build_book_target_path(b_stub, self.storage_dir, ext_or_format="fb2")
        os.makedirs(os.path.dirname(stub_path), exist_ok=True)
        with open(stub_path, "wb") as fh:
            fh.write(b"")

        # 2. Ленивый провайдер возвращает fb2.zip, но такой файл уже есть — дубликат "(2)" не создаётся
        b_lazy = RemoteBook(
            source_id="opds_dl",
            remote_id="lazy_1",
            title="Lazy Book",
            authors=("Author Beta",),
            available_formats=(),
            download_urls={},
        )
        lazy_target = build_book_target_path(b_lazy, self.storage_dir, ext_or_format="fb2.zip")
        os.makedirs(os.path.dirname(lazy_target), exist_ok=True)
        with open(lazy_target, "wb") as fh:
            fh.write(self._make_zip_bytes("lazy.fb2", b"<FictionBook>original</FictionBook>"))

        self.index.upsert_books("opds_dl", [b_stub, b_lazy])

        class _LazyStubProvider(_StubDownloadProvider):
            supports_lazy_formats = True

            def select_best_format(self, book, preferred_formats=None):
                if book.remote_id == "lazy_1":
                    return ""
                return super().select_best_format(book, preferred_formats=preferred_formats)

            def download_book(self, book, dest_path, **kwargs):
                if book.remote_id == "lazy_1":
                    self.download_calls.append(book.remote_id)
                    with open(dest_path, "wb") as out:
                        out.write(self._payloads["lazy_1"])
                    return dest_path, "fb2.zip"
                return super().download_book(book, dest_path, **kwargs)

        prov = _LazyStubProvider(
            self.source,
            payloads={
                "stub_1": b"<FictionBook>fixed</FictionBook>",
                "lazy_1": self._make_zip_bytes("lazy.fb2", b"<FictionBook>duplicate</FictionBook>"),
            },
        )
        mgr = OnlineLibraryDownloadManager(prov, self.index, self.storage_dir, max_workers=1, min_request_interval=0.0)
        summary = mgr.download_books([b_stub, b_lazy])

        self.assertEqual(summary.downloaded, 1)
        self.assertEqual(summary.skipped, 1)
        self.assertEqual(summary.failed, 0)
        with open(stub_path, "rb") as fh:
            self.assertEqual(fh.read(), b"<FictionBook>fixed</FictionBook>")
        self.assertEqual(os.listdir(os.path.dirname(lazy_target)), [os.path.basename(lazy_target)])

    def test_download_concurrent_same_target_skips_duplicate_in_flight(self):
        b1 = RemoteBook(
            source_id="opds_dl",
            remote_id="dup_a",
            title="Same Name Book",
            authors=("Author Alpha",),
            available_formats=("fb2",),
            download_urls={"fb2": "https://a.test/item/dup_a.fb2"},
        )
        b2 = RemoteBook(
            source_id="opds_dl",
            remote_id="dup_b",
            title="Same Name Book",
            authors=("Author Alpha",),
            available_formats=("fb2",),
            download_urls={"fb2": "https://a.test/item/dup_b.fb2"},
        )
        self.index.upsert_books("opds_dl", [b1, b2])
        prov = _StubDownloadProvider(
            self.source,
            payloads={
                "dup_a": b"<FictionBook>A</FictionBook>",
                "dup_b": b"<FictionBook>B</FictionBook>",
            },
            delay=0.05,
        )
        mgr = OnlineLibraryDownloadManager(prov, self.index, self.storage_dir, max_workers=2, min_request_interval=0.0)
        summary = mgr.download_books([b1, b2])

        self.assertEqual(summary.downloaded, 1)
        self.assertEqual(summary.skipped, 1)
        self.assertEqual(summary.failed, 0)
        self.assertEqual(len(prov.download_calls), 1)
        saved_dir = os.path.dirname(summary.tasks[0].local_path)
        self.assertEqual(len(os.listdir(saved_dir)), 1)

    def test_reconcile_existing_files_links_disk_files_to_catalog(self):
        from core.online_libraries.storage import build_book_target_path

        b_hit = RemoteBook(
            source_id="opds_dl",
            remote_id="rec_1",
            title="Present Book",
            authors=("Author Alpha",),
            available_formats=("fb2",),
            download_urls={"fb2": "https://a.test/item/rec_1.fb2"},
        )
        b_empty = RemoteBook(
            source_id="opds_dl",
            remote_id="rec_2",
            title="Empty Stub",
            authors=("Author Alpha",),
            available_formats=("fb2",),
            download_urls={"fb2": "https://a.test/item/rec_2.fb2"},
        )
        self.index.upsert_books("opds_dl", [b_hit, b_empty])

        hit_path = build_book_target_path(b_hit, self.storage_dir, ext_or_format="fb2")
        empty_path = build_book_target_path(b_empty, self.storage_dir, ext_or_format="fb2")
        os.makedirs(os.path.dirname(hit_path), exist_ok=True)
        with open(hit_path, "wb") as fh:
            fh.write(b"<FictionBook>ok</FictionBook>")
        with open(empty_path, "wb") as fh:
            fh.write(b"")

        matched = self.index.reconcile_existing_files(self.source, self.storage_dir)
        self.assertEqual(matched, 1)
        got_hit = self.index.get_book("opds_dl", "rec_1")
        got_empty = self.index.get_book("opds_dl", "rec_2")
        assert got_hit is not None and got_empty is not None
        self.assertEqual(got_hit.local_path, os.path.abspath(hit_path))
        self.assertEqual(got_empty.local_path, "")


    def test_opds_safe_parse_xml_recovers_malformed_feed_and_blocks_xxe(self):
        import xml.etree.ElementTree as ET

        from core.metadata_models import _safe_parse_xml

        # 1. Битый OPDS-фид: голый &, управляющий символ \x07 и незакрытый тег <summary>
        malformed_feed = (
            b'<?xml version="1.0" encoding="utf-8"?>'
            b"<feed><title>Books & More\x07</title>"
            b"<entry><id>b1</id><title>Rock & Roll</title>"
            b"<author><name>Jane & John</name></author>"
            b'<link rel="acquisition" href="/dl/1.epub" type="application/epub+zip"/>'
            b"<summary>Unclosed summary text"
            b"</entry></feed>"
        )
        src = LibrarySourceConfig(
            source_id="opds_broken",
            provider_type=PROVIDER_OPDS,
            name="Broken OPDS",
            url="https://a.test/opds",
        )
        prov = OpdsLibraryProvider(src)
        parsed = prov._parse_opds1_xml(malformed_feed, src.url)
        self.assertEqual(len(parsed["books"]), 1)
        self.assertEqual(parsed["books"][0].title, "Rock & Roll")
        self.assertEqual(parsed["books"][0].authors, ("Jane & John",))

        # 2. Защита от XXE/DOCTYPE (UTF-8 и UTF-16) сохраняется даже на битом XML
        xxe_utf8 = b'<?xml version="1.0"?><!DOCTYPE x [<!ENTITY a "1">]><feed><title>&a;</feed>'
        with self.assertRaises(ValueError):
            _safe_parse_xml(xxe_utf8)
        xxe_utf16 = (
            '<?xml version="1.0" encoding="utf-16"?>'
            '<!DOCTYPE x [<!ENTITY a "1">]><feed><title>&a;</feed>'
        ).encode("utf-16")
        with self.assertRaises(ValueError):
            _safe_parse_xml(xxe_utf16)

        # 3. Graceful degradation при HAS_LXML=False: простой голый & чинится санитизацией, а незакрытый тег кидает ParseError
        bare_amp_only = b"<feed><title>A & B</title></feed>"
        with patch("core.metadata_models.HAS_LXML", False):
            root = _safe_parse_xml(bare_amp_only)
            self.assertEqual(root.findtext("title"), "A & B")
            with self.assertRaises(ET.ParseError):
                _safe_parse_xml(malformed_feed)


if __name__ == "__main__":
    unittest.main()
