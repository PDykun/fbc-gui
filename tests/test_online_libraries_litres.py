"""Тесты провайдера сетевой библиотеки Литрес (Этап 3: сессии, каталог, DRM-защита, скачивание)."""

from __future__ import annotations

import io
import json
import os
import tempfile
import unittest
import urllib.error
import zipfile
from unittest.mock import patch

from core.online_libraries import (
    AUTH_WEB_SESSION,
    MEDIA_TYPE_AUDIO,
    MEDIA_TYPE_COMIC,
    MEDIA_TYPE_TEXT,
    PROVIDER_LITRES,
    AuthRequiredError,
    DrmRestrictedError,
    LibrarySourceConfig,
    LitresLibraryProvider,
    OnlineLibraryCatalogIndex,
    OnlineLibraryCredentials,
    OnlineLibraryDownloadManager,
    OnlineLibraryError,
    RemoteBook,
    extract_discovered_litres_api,
    extract_litres_sid,
    is_litres_cookie_domain,
    parse_cookie_header,
)


class _FakeHeaders(dict):
    def __init__(self, initial: dict | None = None, set_cookies: list[str] | None = None):
        super().__init__(initial or {})
        self._set_cookies = list(set_cookies or ())

    def get(self, key, default=None):
        low = str(key).lower()
        for k, v in self.items():
            if str(k).lower() == low:
                return v
        return default

    def get_all(self, key, failobj=None):
        if str(key).lower() == "set-cookie":
            return list(self._set_cookies)
        return failobj


class _FakeResponse:
    def __init__(
        self,
        body: bytes,
        content_type: str = "application/json",
        extra_headers: dict | None = None,
        set_cookies: list[str] | None = None,
    ):
        self._stream = io.BytesIO(body)
        hdrs = {"Content-Type": content_type, "Content-Length": str(len(body))}
        if extra_headers:
            hdrs.update(extra_headers)
        self.headers = _FakeHeaders(hdrs, set_cookies=set_cookies)

    def read(self, n: int = -1) -> bytes:
        return self._stream.read(n)

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return False


def _make_memory_credentials() -> tuple[OnlineLibraryCredentials, dict[str, str]]:
    store: dict[str, str] = {}

    def _save(acc, val):
        if val:
            store[acc] = val
        else:
            store.pop(acc, None)
        return True

    def _load(acc):
        return store.get(acc, "")

    return OnlineLibraryCredentials(saver_fn=_save, loader_fn=_load, availability_fn=lambda: True), store


def _make_valid_fb2_zip_bytes() -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("book.fb2", b'<?xml version="1.0" encoding="utf-8"?><FictionBook/>')
    return buf.getvalue()


class TestLitresCookieHelpers(unittest.TestCase):
    def test_parse_cookie_header_and_sid_extraction(self):
        self.assertEqual(parse_cookie_header("abc123sid"), {"SID": "abc123sid"})
        parsed = parse_cookie_header("Cookie: theme=dark; SID=tok_999; bad\r\n=1; lang=ru")
        self.assertEqual(parsed, {"theme": "dark", "SID": "tok_999", "lang": "ru"})
        self.assertEqual(extract_litres_sid(parsed), "tok_999")
        self.assertEqual(extract_litres_sid({"litres_sid": "alt_42"}), "alt_42")
        self.assertEqual(parse_cookie_header("SID=good\r\nX-Injected: 1"), {})

    def test_is_litres_cookie_domain(self):
        self.assertTrue(is_litres_cookie_domain("litres.ru"))
        self.assertTrue(is_litres_cookie_domain(".litres.ru"))
        self.assertTrue(is_litres_cookie_domain("www.litres.ru"))
        self.assertTrue(is_litres_cookie_domain("api.litres.ru"))
        self.assertFalse(is_litres_cookie_domain("other-litres.ru"))
        self.assertFalse(is_litres_cookie_domain("litres.ru.example.test"))
        self.assertFalse(is_litres_cookie_domain("example.test"))
        self.assertFalse(is_litres_cookie_domain(""))

    def test_extract_discovered_litres_api_filters_hosts_and_headers(self):
        from core.online_libraries.litres_provider import DEFAULT_LITRES_API_URL

        observed = [
            {
                "url": "https://other.test/foundation/api/my-books",
                "headers": {"app-id": "999"},
            },
            {
                "url": f"{DEFAULT_LITRES_API_URL}/foundation/api/users/me",
                "headers": {"app-id": "115", "x-custom": "drop"},
            },
            {
                "url": f"{DEFAULT_LITRES_API_URL}/foundation/api/my-books?limit=24&offset=0&art_types=text_book",
                "headers": {"client-host": "www.litres.ru"},
            },
        ]
        catalog_ep, headers = extract_discovered_litres_api(observed)
        self.assertEqual(
            catalog_ep,
            f"{DEFAULT_LITRES_API_URL}/foundation/api/my-books?art_types=text_book",
        )
        self.assertEqual(headers, {"app-id": "115", "client-host": "www.litres.ru"})


class TestLitresSessionAndAuth(unittest.TestCase):
    def _make_provider(self, auth_type: str = AUTH_WEB_SESSION, username: str = ""):
        creds, store = _make_memory_credentials()
        src = LibrarySourceConfig(
            source_id="litres_main",
            provider_type=PROVIDER_LITRES,
            name="Литрес",
            url="https://www.lr.test",
            auth_type=auth_type,
            username=username,
        )
        prov = LitresLibraryProvider(
            src,
            credentials=creds,
            api_base_url="https://api.lr.test",
            web_base_url="https://www.lr.test",
            allowed_hosts=("lr.test",),
            page_size=2,
        )
        return prov, creds, store

    def test_web_session_check_and_logout(self):
        prov, _creds, store = self._make_provider()
        self.assertFalse(prov.has_saved_session())
        ok, _msg = prov.check_session()
        self.assertFalse(ok)

        prov.import_cookie_header("SID=sess_001; theme=dark")
        self.assertTrue(prov.has_saved_session())

        seen_headers: dict[str, str] = {}

        def _fake_open(req, **_kw):
            seen_headers.update({k.lower(): v for k, v in req.header_items()})
            payload = {"payload": {"data": {"id": 77, "login": "reader_one", "is_guest": False}}}
            return _FakeResponse(json.dumps(payload).encode("utf-8"))

        with patch("core.online_libraries.litres_provider.safe_urlopen", side_effect=_fake_open):
            ok, label = prov.check_session()
        self.assertTrue(ok)
        self.assertEqual(label, "reader_one")
        self.assertEqual(seen_headers.get("session-id"), "sess_001")
        self.assertIn("SID=sess_001", seen_headers.get("cookie", ""))

        # Гостевой ответ трактуется как истёкшая сессия
        def _fake_guest(_req, **_kw):
            payload = {"payload": {"data": {"is_guest": True}}}
            return _FakeResponse(json.dumps(payload).encode("utf-8"))

        with patch("core.online_libraries.litres_provider.safe_urlopen", side_effect=_fake_guest):
            ok_guest, _ = prov.check_session()
        self.assertFalse(ok_guest)

        prov.logout()
        self.assertFalse(prov.has_saved_session())
        self.assertEqual(store, {})

    def test_save_web_session_compacts_non_auth_cookies(self):
        prov, creds, _store = self._make_provider()
        raw = "Cookie: _ga=GA1.2.123; _ym_uid=999; SID=compact_sid_1; __ddg1_=ddg_ok; promo=xyz"
        prov.import_cookie_header(raw)
        saved = creds.load_session_json("litres_main")
        self.assertEqual(saved.get("sid"), "compact_sid_1")
        cookies = saved.get("cookies") or {}
        self.assertEqual(cookies.get("SID"), "compact_sid_1")
        self.assertEqual(cookies.get("__ddg1_"), "ddg_ok")
        self.assertNotIn("_ga", cookies)
        self.assertNotIn("_ym_uid", cookies)
        self.assertNotIn("promo", cookies)


class TestLitresCatalogAndDownload(unittest.TestCase):
    def _make_authed_provider(self):
        creds, _store = _make_memory_credentials()
        src = LibrarySourceConfig(
            source_id="litres_main",
            provider_type=PROVIDER_LITRES,
            name="Литрес",
            url="https://www.lr.test",
            auth_type=AUTH_WEB_SESSION,
        )
        prov = LitresLibraryProvider(
            src,
            credentials=creds,
            api_base_url="https://api.lr.test",
            web_base_url="https://www.lr.test",
            allowed_hosts=("lr.test",),
            page_size=2,
        )
        prov.save_web_session({"SID": "valid_sid"})
        return prov

    def test_sync_catalog_pagination_media_types_and_drm(self):
        prov = self._make_authed_provider()
        page1 = {
            "payload": {
                "data": [
                    {
                        "id": 1001,
                        "title": "Звёздный путь",
                        "art_type": 0,
                        "language_code": "ru",
                        "year": 2022,
                        "annotation": "<p>Описание книги.</p>",
                        "cover_url": "/pub/c/cover/1001.jpg",
                        "persons": [{"full_name": "Иван Петров", "role": "author"}],
                        "series": [{"name": "Хроники", "art_order": 2}],
                        "genres": [{"name": "Научная фантастика"}],
                        "files": [
                            {"id": 501, "encoding_type": "fb2.zip", "size": 1024, "is_drm": False},
                            {"id": 502, "encoding_type": "epub", "size": 2048, "is_drm": False},
                        ],
                    },
                    {
                        "id": 1002,
                        "title": "Онлайн-эксклюзив",
                        "art_type": 0,
                        "persons": [{"full_name": "Мария Соколова", "role": "author"}],
                        "files": [
                            {"id": 601, "encoding_type": "epub", "is_drm": True},
                        ],
                    },
                ],
                "pagination": {"next_offset": 2, "total_count": 4},
            }
        }
        page2 = {
            "payload": {
                "data": [
                    {
                        "id": 1003,
                        "title": "Аудиокнига",
                        "art_type": 1,
                        "persons": [{"full_name": "Диктор Тест", "role": "author"}],
                        "files": [{"id": 701, "encoding_type": "mp3", "is_drm": False}],
                    },
                    {
                        "id": 1004,
                        "title": "Графический роман",
                        "art_type": 4,
                        "persons": [{"full_name": "Художник Тест", "role": "author"}],
                        "files": [{"id": 801, "encoding_type": "cbz", "is_drm": False}],
                    },
                ],
                "pagination": {"next_offset": None, "total_count": 4},
            }
        }

        def _fake_open(req, **_kw):
            if "offset=0" in req.full_url:
                return _FakeResponse(json.dumps(page1).encode("utf-8"))
            if "offset=2" in req.full_url:
                return _FakeResponse(json.dumps(page2).encode("utf-8"))
            raise AssertionError(f"Unexpected URL: {req.full_url}")

        with patch("core.online_libraries.litres_provider.safe_urlopen", side_effect=_fake_open):
            books, summary = prov.sync_catalog()

        self.assertEqual(len(books), 4)
        self.assertEqual(summary.total_remote, 4)
        self.assertEqual(summary.drm_only, 1)
        self.assertEqual(summary.skipped_media, 2)

        by_id = {b.remote_id: b for b in books}
        b1 = by_id["1001"]
        self.assertEqual(b1.media_type, MEDIA_TYPE_TEXT)
        self.assertEqual(b1.authors, ("Иван Петров",))
        self.assertEqual(b1.series, "Хроники")
        self.assertEqual(b1.series_index, "2")
        self.assertEqual(b1.cover_url, "https://www.lr.test/pub/c/cover/1001.jpg")
        self.assertFalse(b1.is_drm_only)
        self.assertIn("fb2.zip", b1.download_urls)

        self.assertTrue(by_id["1002"].is_drm_only)
        self.assertEqual(by_id["1003"].media_type, MEDIA_TYPE_AUDIO)
        self.assertEqual(by_id["1004"].media_type, MEDIA_TYPE_COMIC)

    def test_download_book_lazy_refresh_drm_html_and_manager_integration(self):
        prov = self._make_authed_provider()
        zip_bytes = _make_valid_fb2_zip_bytes()

        drm_book = RemoteBook(
            source_id="litres_main",
            remote_id="2001",
            title="Защищённая книга",
            is_drm_only=True,
        )
        with self.assertRaises(DrmRestrictedError):
            prov.download_book(drm_book, "/tmp/unused.fb2")

        # Книга без предзагруженных download_urls -> ленивый запрос /arts/<id>/files
        lazy_book = RemoteBook(
            source_id="litres_main",
            remote_id="2002",
            title="Северный ветер",
            authors=("Иван Петров",),
            series="Полюс",
            series_index="1",
            available_formats=("fb2",),
            download_urls={},
        )

        def _fake_open(req, **_kw):
            if req.full_url.endswith("/arts/2002/files"):
                return _FakeResponse(
                    json.dumps(
                        {"payload": {"data": [{"id": 900, "encoding_type": "fb2", "is_drm": False}]}}
                    ).encode("utf-8")
                )
            if req.full_url.endswith("/arts/2002/files/900/download"):
                return _FakeResponse(
                    zip_bytes,
                    content_type="application/zip",
                    extra_headers={"Content-Disposition": 'attachment; filename="book_2002.fb2.zip"'},
                )
            raise AssertionError(f"Unexpected URL: {req.full_url}")

        with tempfile.TemporaryDirectory() as tmp:
            db_path = os.path.join(tmp, "online_cache.sqlite")
            idx = OnlineLibraryCatalogIndex(db_path)
            idx.upsert_books("litres_main", [lazy_book, drm_book])
            mgr = OnlineLibraryDownloadManager(
                prov,
                idx,
                storage_root=os.path.join(tmp, "books"),
                max_workers=1,
                min_request_interval=0.0,
            )
            with patch("core.online_libraries.litres_provider.safe_urlopen", side_effect=_fake_open):
                summary = mgr.download_books([lazy_book, drm_book])

            self.assertEqual(summary.downloaded, 1)
            self.assertEqual(summary.skipped, 1)
            self.assertEqual(summary.failed, 0)
            saved = idx.get_book("litres_main", "2002")
            self.assertIsNotNone(saved)
            self.assertEqual(saved.local_format, "fb2.zip")
            self.assertTrue(saved.local_path.endswith(os.path.join("Петров Иван", "Полюс", "01 - Северный ветер.fb2.zip")))
            self.assertTrue(os.path.isfile(saved.local_path))

    def test_download_rejects_html_login_redirect_and_untrusted_host(self):
        prov = self._make_authed_provider()
        book_html = RemoteBook(
            source_id="litres_main",
            remote_id="3001",
            title="Книга",
            available_formats=("fb2",),
            download_urls={"fb2": "https://api.lr.test/foundation/api/arts/3001/files/1/download"},
        )
        with tempfile.TemporaryDirectory() as tmp:
            dst = os.path.join(tmp, "out.fb2")
            with patch(
                "core.online_libraries.litres_provider.safe_urlopen",
                return_value=_FakeResponse(b"<html><body>Login</body></html>", content_type="text/html; charset=utf-8"),
            ):
                with self.assertRaises(AuthRequiredError):
                    prov.download_book(book_html, dst)

            untrusted_book = RemoteBook(
                source_id="litres_main",
                remote_id="3002",
                title="Чужой хост",
                available_formats=("fb2",),
                download_urls={"fb2": "https://evil.test/book.fb2"},
            )
            with self.assertRaises(OnlineLibraryError):
                prov.download_book(untrusted_book, dst)

    def test_sync_catalog_uses_discovered_endpoint_and_extra_headers(self):
        prov = self._make_authed_provider()
        prov.save_web_session(
            sid="valid_sid",
            extra_headers={"app-id": "115", "x-other": "ignored"},
            catalog_endpoint="https://api.lr.test/foundation/api/custom/my-arts?art_types=text_book",
        )
        seen_urls: list[str] = []
        seen_headers: dict[str, str] = {}

        def _fake_open(req, **_kw):
            seen_urls.append(req.full_url)
            seen_headers.update({k.lower(): v for k, v in req.header_items()})
            payload = {
                "payload": {
                    "data": [
                        {
                            "id": 5001,
                            "title": "Найденная книга",
                            "art_type": 0,
                            "persons": [{"full_name": "Автор Тест", "role": "author"}],
                            "files": [{"id": 10, "encoding_type": "fb2", "is_drm": False}],
                        }
                    ],
                    "pagination": {"next_offset": None, "total_count": 1},
                }
            }
            return _FakeResponse(json.dumps(payload).encode("utf-8"))

        with patch("core.online_libraries.litres_provider.safe_urlopen", side_effect=_fake_open):
            books, summary = prov.sync_catalog()

        self.assertEqual(len(books), 1)
        self.assertEqual(summary.total_remote, 1)
        self.assertTrue(seen_urls[0].startswith("https://api.lr.test/foundation/api/custom/my-arts?"))
        self.assertIn("art_types=text_book", seen_urls[0])
        self.assertEqual(seen_headers.get("app-id"), "115")
        self.assertNotIn("x-other", seen_headers)

    def test_sync_catalog_404_fallback_and_diagnostic_error(self):
        prov = self._make_authed_provider()
        tried_urls: list[str] = []

        def _fake_fallback(req, **_kw):
            tried_urls.append(req.full_url)
            if "/users/me/arts" in req.full_url:
                raise urllib.error.HTTPError(req.full_url, 404, "Not Found", {}, io.BytesIO(b"{}"))
            payload = {
                "payload": {
                    "data": [
                        {
                            "id": 6001,
                            "title": "Книга из fallback",
                            "art_type": 0,
                            "persons": [{"full_name": "Автор Два", "role": "author"}],
                            "files": [{"id": 20, "encoding_type": "epub", "is_drm": False}],
                        }
                    ],
                    "pagination": {"next_offset": None, "total_count": 1},
                }
            }
            return _FakeResponse(json.dumps(payload).encode("utf-8"))

        with patch("core.online_libraries.litres_provider.safe_urlopen", side_effect=_fake_fallback):
            books, _summary = prov.sync_catalog()

        self.assertEqual(len(books), 1)
        self.assertEqual(books[0].title, "Книга из fallback")
        self.assertGreaterEqual(len(tried_urls), 2)

        def _always_404(req, **_kw):
            raise urllib.error.HTTPError(req.full_url, 404, "Not Found", {}, io.BytesIO(b"{}"))

        with patch("core.online_libraries.litres_provider.safe_urlopen", side_effect=_always_404):
            with self.assertRaises(OnlineLibraryError) as ctx:
                prov.sync_catalog()
        self.assertIn("404", str(ctx.exception))

    def test_sync_catalog_next_page_restores_foundation_prefix(self):
        prov = self._make_authed_provider()
        seen_urls: list[str] = []
        page1 = {
            "payload": {
                "data": [
                    {
                        "id": 7001,
                        "title": "Первая страница",
                        "art_type": 0,
                        "persons": [{"full_name": "Автор Один", "role": "author"}],
                        "files": [{"id": 31, "encoding_type": "fb2", "is_drm": False}],
                    }
                ],
                "pagination": {
                    "next_page": "/api/users/me/arts?is_purchased=true&limit=2&offset=0&after=cursor123",
                    "total_count": 2,
                },
            }
        }
        page2 = {
            "payload": {
                "data": [
                    {
                        "id": 7002,
                        "title": "Вторая страница",
                        "art_type": 0,
                        "persons": [{"full_name": "Автор Два", "role": "author"}],
                        "files": [{"id": 32, "encoding_type": "epub", "is_drm": False}],
                    }
                ],
                "pagination": {"next_page": None, "total_count": 2},
            }
        }

        def _fake_open(req, **_kw):
            seen_urls.append(req.full_url)
            if "after=cursor123" in req.full_url:
                self.assertIn("/foundation/api/users/me/arts", req.full_url)
                return _FakeResponse(json.dumps(page2).encode("utf-8"))
            return _FakeResponse(json.dumps(page1).encode("utf-8"))

        with patch("core.online_libraries.litres_provider.safe_urlopen", side_effect=_fake_open):
            books, summary = prov.sync_catalog()

        self.assertEqual(len(books), 2)
        self.assertEqual(summary.total_remote, 2)
        self.assertEqual(len(seen_urls), 2)
        self.assertIn("/foundation/api/users/me/arts?", seen_urls[1])
        self.assertIn("after=cursor123", seen_urls[1])

    def test_extract_discovered_litres_api_ignores_in_progress_and_prefers_full_arts(self):
        from core.online_libraries.litres_provider import DEFAULT_LITRES_API_URL

        observed = [
            {
                "url": f"{DEFAULT_LITRES_API_URL}/foundation/api/users/me/arts/in-progress?art_groups=0&limit=10",
                "headers": {"app-id": "115"},
            },
            {
                "url": f"{DEFAULT_LITRES_API_URL}/foundation/api/users/me/arts?limit=24",
                "headers": {"client-host": "www.litres.ru"},
            },
            {
                "url": f"{DEFAULT_LITRES_API_URL}/foundation/api/users/me/settings/popup",
                "headers": {},
            },
        ]
        catalog_ep, headers = extract_discovered_litres_api(observed)
        self.assertEqual(catalog_ep, f"{DEFAULT_LITRES_API_URL}/foundation/api/users/me/arts")
        self.assertEqual(headers, {"app-id": "115", "client-host": "www.litres.ru"})

    def test_sync_catalog_ignores_stale_in_progress_endpoint_and_handles_missing_files(self):
        prov = self._make_authed_provider()
        # Имитируем ранее сохранённый ошибочный endpoint /in-progress в хранилище сессии
        prov.credentials.save_session_json(
            prov.source.source_id,
            {
                "sid": "valid_sid",
                "cookies": {"SID": "valid_sid"},
                "catalog_endpoint": "https://api.lr.test/foundation/api/users/me/arts/in-progress?art_groups=0",
            },
        )
        seen_urls: list[str] = []

        def _fake_open(req, **_kw):
            seen_urls.append(req.full_url)
            payload = {
                "payload": {
                    "data": [
                        {
                            "id": 8001,
                            "title": "Книга без массива files",
                            "art_type": 0,
                            "persons": [{"full_name": "Айзек Азимов", "role": "author"}],
                        },
                        {
                            "id": 8002,
                            "title": "Книга с пустым массивом files",
                            "art_type": 0,
                            "persons": [{"full_name": "Антон Чехов", "role": "author"}],
                            "files": [],
                        },
                        {
                            "id": 8003,
                            "title": "Книга с флагом only_online",
                            "art_type": 0,
                            "only_online": True,
                            "persons": [{"full_name": "Автор Онлайн", "role": "author"}],
                        },
                    ],
                    "pagination": {"next_offset": None, "total_count": 3},
                }
            }
            return _FakeResponse(json.dumps(payload).encode("utf-8"))

        with patch("core.online_libraries.litres_provider.safe_urlopen", side_effect=_fake_open):
            books, summary = prov.sync_catalog()

        self.assertEqual(len(seen_urls), 1)
        self.assertNotIn("/in-progress", seen_urls[0])
        self.assertTrue(seen_urls[0].startswith("https://api.lr.test/foundation/api/users/me/arts?"))
        self.assertEqual(summary.total_remote, 3)
        self.assertEqual(summary.drm_only, 2)
        by_id = {b.remote_id: b for b in books}
        self.assertFalse(by_id["8001"].is_drm_only)
        self.assertTrue(by_id["8002"].is_drm_only)
        self.assertTrue(by_id["8003"].is_drm_only)

    def test_download_manager_lazy_empty_formats_and_grouped_link_fallback(self):
        prov = self._make_authed_provider()
        zip_bytes = _make_valid_fb2_zip_bytes()
        # Книга из /users/me/arts без предзагруженных форматов (available_formats=(), download_urls={})
        lazy_empty_book = RemoteBook(
            source_id="litres_main",
            remote_id="9001",
            title="Конец вечности",
            authors=("Айзек Азимов",),
            available_formats=(),
            download_urls={},
            is_drm_only=False,
        )

        def _fake_open(req, **_kw):
            url = req.full_url
            if url.endswith("/arts/9001/files"):
                raise urllib.error.HTTPError(url, 404, "Not Found", {}, io.BytesIO(b"{}"))
            if url.endswith("/arts/9001/files/grouped"):
                payload = {
                    "payload": {
                        "data": {
                            "text": [
                                {"id": 910, "encoding_type": "fb2.zip", "is_drm": False},
                                {"id": 911, "encoding_type": "epub", "is_drm": False},
                            ]
                        }
                    }
                }
                return _FakeResponse(json.dumps(payload).encode("utf-8"))
            if url.endswith("/arts/9001/files/910/download"):
                raise urllib.error.HTTPError(url, 404, "Not Found", {}, io.BytesIO(b"{}"))
            if url.endswith("/arts/files/910/link"):
                return _FakeResponse(
                    json.dumps(
                        {"payload": {"data": {"url": "https://cdn.lr.test/download/910.fb2.zip"}}}
                    ).encode("utf-8")
                )
            if url == "https://cdn.lr.test/download/910.fb2.zip":
                return _FakeResponse(
                    zip_bytes,
                    content_type="application/fb2+zip",
                    extra_headers={"Content-Disposition": 'attachment; filename="end_of_eternity.fb2.zip"'},
                )
            raise AssertionError(f"Unexpected URL: {url}")

        with tempfile.TemporaryDirectory() as tmp:
            db_path = os.path.join(tmp, "online_cache.sqlite")
            idx = OnlineLibraryCatalogIndex(db_path)
            idx.upsert_books("litres_main", [lazy_empty_book])
            mgr = OnlineLibraryDownloadManager(
                prov,
                idx,
                storage_root=os.path.join(tmp, "books"),
                max_workers=1,
                min_request_interval=0.0,
            )
            with patch("core.online_libraries.litres_provider.safe_urlopen", side_effect=_fake_open):
                summary = mgr.download_books([lazy_empty_book])

            self.assertEqual(summary.downloaded, 1)
            self.assertEqual(summary.failed, 0)
            saved = idx.get_book("litres_main", "9001")
            self.assertIsNotNone(saved)
            self.assertEqual(saved.local_format, "fb2.zip")
            self.assertTrue(saved.local_path.endswith("Конец вечности.fb2.zip"))
            self.assertTrue(os.path.isfile(saved.local_path))

    def test_download_parses_nested_file_groups_alt_fields_and_web_relative_url(self):
        prov = self._make_authed_provider()
        zip_bytes = _make_valid_fb2_zip_bytes()
        book = RemoteBook(
            source_id="litres_main",
            remote_id="9002",
            title="Огненный Факультет",
            available_formats=(),
            download_urls={},
            is_drm_only=False,
        )
        seen_urls: list[str] = []

        def _fake_open(req, **_kw):
            url = req.full_url
            seen_urls.append(url)
            if url.endswith("/arts/9002/files"):
                payload = {
                    "payload": {
                        "data": [
                            {
                                "type": "recommended",
                                "files": [
                                    {
                                        "id": 920,
                                        "type": "text_file",
                                        "file_type": {"code": "FB2 (zip)"},
                                        "download_link": "/download_book/9002/920/",
                                    }
                                ],
                            }
                        ]
                    }
                }
                return _FakeResponse(json.dumps(payload).encode("utf-8"))
            if url == "https://www.lr.test/download_book/9002/920/":
                return _FakeResponse(zip_bytes, content_type="application/fb2+zip")
            raise AssertionError(f"Unexpected URL: {url}")

        with tempfile.TemporaryDirectory() as tmp:
            dst = os.path.join(tmp, "out.fb2.zip")
            with patch("core.online_libraries.litres_provider.safe_urlopen", side_effect=_fake_open):
                out_path, actual_fmt = prov.download_book(book, dst)
            self.assertEqual(out_path, dst)
            self.assertEqual(actual_fmt, "fb2.zip")
            self.assertTrue(os.path.isfile(dst))
            self.assertIn("https://www.lr.test/download_book/9002/920/", seen_urls)

    def test_refresh_falls_back_to_grouped_when_files_returns_200_without_recognized_formats(self):
        prov = self._make_authed_provider()
        book = RemoteBook(
            source_id="litres_main",
            remote_id="9003",
            title="Резервная книга",
            available_formats=(),
            download_urls={},
            is_drm_only=False,
        )
        seen_urls: list[str] = []

        def _fake_open(req, **_kw):
            url = req.full_url
            seen_urls.append(url)
            if url.endswith("/arts/9003/files"):
                return _FakeResponse(
                    json.dumps({"payload": {"data": [{"type": "unknown_block", "title": "promo"}]}}).encode("utf-8")
                )
            if url.endswith("/arts/9003/files/grouped"):
                payload = {
                    "payload": {
                        "data": {
                            "fb2.zip": {"id": 930, "url": "/foundation/api/arts/9003/files/930/download"}
                        }
                    }
                }
                return _FakeResponse(json.dumps(payload).encode("utf-8"))
            raise AssertionError(f"Unexpected URL: {url}")

        with patch("core.online_libraries.litres_provider.safe_urlopen", side_effect=_fake_open):
            fmts, urls, is_drm_only, fids = prov._refresh_book_download_urls(book)

        self.assertFalse(is_drm_only)
        self.assertEqual(fmts, ["fb2.zip"])
        self.assertEqual(urls["fb2.zip"], "https://api.lr.test/foundation/api/arts/9003/files/930/download")
        self.assertEqual(fids["fb2.zip"], "930")
        self.assertEqual(len(seen_urls), 2)


    def test_pagination_config_defaults_clamping_serialization_and_provider_usage(self):
        from core.online_libraries import (
            DEFAULT_LITRES_PAGE_SIZE,
            DEFAULT_MAX_LITRES_PAGES,
            MAX_LITRES_MAX_PAGES,
            MAX_LITRES_PAGE_SIZE,
            create_provider,
        )

        # Значения по умолчанию и обратная совместимость при загрузке старого dict
        legacy = LibrarySourceConfig.from_dict(
            {
                "source_id": "litres_legacy",
                "provider_type": PROVIDER_LITRES,
                "name": "Литрес",
            }
        )
        self.assertEqual(legacy.litres_page_size, DEFAULT_LITRES_PAGE_SIZE)
        self.assertEqual(legacy.litres_max_pages, DEFAULT_MAX_LITRES_PAGES)

        # Ограничение диапазона (clamping) и сериализация
        clamped_low = LibrarySourceConfig(
            source_id="litres_low",
            provider_type=PROVIDER_LITRES,
            name="Литрес",
            litres_page_size=0,
            litres_max_pages=-5,
        )
        self.assertEqual(clamped_low.litres_page_size, 1)
        self.assertEqual(clamped_low.litres_max_pages, 1)

        clamped_high = LibrarySourceConfig(
            source_id="litres_high",
            provider_type=PROVIDER_LITRES,
            name="Литрес",
            litres_page_size=999,
            litres_max_pages=999999,
        )
        self.assertEqual(clamped_high.litres_page_size, MAX_LITRES_PAGE_SIZE)
        self.assertEqual(clamped_high.litres_max_pages, MAX_LITRES_MAX_PAGES)

        custom = LibrarySourceConfig(
            source_id="litres_custom",
            provider_type=PROVIDER_LITRES,
            name="Литрес",
            litres_page_size=75,
            litres_max_pages=2,
        )
        restored = LibrarySourceConfig.from_dict(custom.to_dict())
        self.assertEqual(restored.litres_page_size, 75)
        self.assertEqual(restored.litres_max_pages, 2)

        creds, _store = _make_memory_credentials()
        prov_created = create_provider(restored, credentials=creds)
        self.assertIsInstance(prov_created, LitresLibraryProvider)
        self.assertEqual(prov_created.page_size, 75)
        self.assertEqual(prov_created.max_pages, 2)

        # Проверка, что sync_catalog ограничивает число страниц по source.litres_max_pages
        src_limited = LibrarySourceConfig(
            source_id="litres_limited",
            provider_type=PROVIDER_LITRES,
            name="Литрес",
            url="https://www.lr.test",
            litres_page_size=1,
            litres_max_pages=2,
        )
        prov_limited = LitresLibraryProvider(
            src_limited,
            credentials=creds,
            api_base_url="https://api.lr.test",
            web_base_url="https://www.lr.test",
            allowed_hosts=("lr.test",),
        )
        prov_limited.save_web_session({"SID": "valid_sid"})
        seen_urls: list[str] = []

        def _fake_open(req, **_kw):
            seen_urls.append(req.full_url)
            idx = len(seen_urls)
            payload = {
                "payload": {
                    "data": [
                        {
                            "id": 9500 + idx,
                            "title": f"Книга {idx}",
                            "art_type": 0,
                            "persons": [{"full_name": "Автор", "role": "author"}],
                            "files": [{"id": idx, "encoding_type": "fb2", "is_drm": False}],
                        }
                    ],
                    "pagination": {"next_offset": idx, "total_count": 10},
                }
            }
            return _FakeResponse(json.dumps(payload).encode("utf-8"))

        with patch("core.online_libraries.litres_provider.safe_urlopen", side_effect=_fake_open):
            books, summary = prov_limited.sync_catalog()

        self.assertEqual(len(seen_urls), 2)
        self.assertIn("limit=1", seen_urls[0])
        self.assertEqual(len(books), 2)
        self.assertEqual(summary.total_remote, 2)


    def test_download_availability_statuses_and_book_urls(self):
        from core.online_libraries.services import describe_book_status, get_book_web_url

        prov = self._make_authed_provider()
        payload = {
            "payload": {
                "data": [
                    {
                        "id": 9601,
                        "title": "Доступна для скачивания",
                        "art_type": 0,
                        "url": "/book/author-test/dostupna-9601/",
                        "persons": [{"full_name": "Автор Один", "role": "author"}],
                        "files": [{"id": 1, "encoding_type": "fb2", "is_drm": False}],
                    },
                    {
                        "id": 9602,
                        "title": "Только чтение онлайн",
                        "art_type": 0,
                        "only_online": True,
                        "persons": [{"full_name": "Автор Два", "role": "author"}],
                    },
                    {
                        "id": 9603,
                        "title": "Только DRM",
                        "art_type": 0,
                        "persons": [{"full_name": "Автор Три", "role": "author"}],
                        "files": [{"id": 2, "encoding_type": "epub", "is_drm": True}],
                    },
                    {
                        "id": 9604,
                        "title": "Подписка",
                        "art_type": 0,
                        "is_subscription": True,
                        "files": [],
                        "persons": [{"full_name": "Автор Четыре", "role": "author"}],
                    },
                    {
                        "id": 9605,
                        "title": "Не куплена",
                        "art_type": 0,
                        "is_purchased": False,
                        "files": [],
                        "persons": [{"full_name": "Автор Пять", "role": "author"}],
                    },
                    {
                        "id": 9606,
                        "title": "Скачивание запрещено",
                        "art_type": 0,
                        "can_download": False,
                        "persons": [{"full_name": "Автор Шесть", "role": "author"}],
                    },
                    {
                        "id": 9607,
                        "title": "Ленивая облачная книга",
                        "art_type": 0,
                        "persons": [{"full_name": "Автор Семь", "role": "author"}],
                    },
                ],
                "pagination": {"next_offset": None, "total_count": 7},
            }
        }

        with patch(
            "core.online_libraries.litres_provider.safe_urlopen",
            return_value=_FakeResponse(json.dumps(payload).encode("utf-8")),
        ):
            books, _summary = prov.sync_catalog()

        by_id = {b.remote_id: b for b in books}

        # 9601: разрешено + относительный URL книги
        e9601 = json.loads(by_id["9601"].extra_json)
        self.assertTrue(e9601.get("download_allowed"))
        self.assertEqual(describe_book_status(by_id["9601"]), ("online_lib.status_dl_allowed", {}))
        self.assertEqual(get_book_web_url(by_id["9601"], prov.source), "https://www.lr.test/book/author-test/dostupna-9601/")

        # 9602: только чтение онлайн + fallback URL
        e9602 = json.loads(by_id["9602"].extra_json)
        self.assertFalse(e9602.get("download_allowed"))
        self.assertEqual(e9602.get("download_error_code"), "only_online")
        self.assertEqual(describe_book_status(by_id["9602"]), ("online_lib.status_dl_read_only", {}))
        self.assertEqual(get_book_web_url(by_id["9602"], prov.source), "https://www.lr.test/book/9602/")

        # 9603: DRM
        e9603 = json.loads(by_id["9603"].extra_json)
        self.assertFalse(e9603.get("download_allowed"))
        self.assertEqual(e9603.get("download_error_code"), "drm")
        self.assertEqual(describe_book_status(by_id["9603"]), ("online_lib.status_drm", {}))

        # 9604: подписка
        e9604 = json.loads(by_id["9604"].extra_json)
        self.assertFalse(e9604.get("download_allowed"))
        self.assertEqual(describe_book_status(by_id["9604"]), ("online_lib.status_dl_subscribers", {}))

        # 9605: требуется покупка
        e9605 = json.loads(by_id["9605"].extra_json)
        self.assertFalse(e9605.get("download_allowed"))
        self.assertEqual(describe_book_status(by_id["9605"]), ("online_lib.status_dl_purchase", {}))

        # 9606: скачивание отключено
        e9606 = json.loads(by_id["9606"].extra_json)
        self.assertFalse(e9606.get("download_allowed"))
        self.assertEqual(describe_book_status(by_id["9606"]), ("online_lib.status_dl_read_only", {}))

        # 9607: нет массива files и нет флагов ограничения -> «В облаке» (ленивая загрузка)
        e9607 = json.loads(by_id["9607"].extra_json)
        self.assertNotIn("download_allowed", e9607)
        self.assertEqual(describe_book_status(by_id["9607"]), ("online_lib.status_cloud", {}))

    def test_all_fbc_gui_formats_normalization_priority_and_legacy_migration(self):
        from core.online_libraries import (
            DEFAULT_FORMAT_PRIORITY,
            FBC_SUPPORTED_ONLINE_FORMATS,
            build_format_priority,
        )
        from core.online_libraries.litres_utils import _normalize_litres_format

        # Все поддерживаемые FBC GUI форматы идут раньше неподдерживаемых (pdf/rtf)
        self.assertIn("fb3", FBC_SUPPORTED_ONLINE_FORMATS)
        self.assertLess(DEFAULT_FORMAT_PRIORITY.index("fb2.zip"), DEFAULT_FORMAT_PRIORITY.index("fb3"))
        self.assertLess(DEFAULT_FORMAT_PRIORITY.index("fb3"), DEFAULT_FORMAT_PRIORITY.index("epub"))
        pdf_idx = DEFAULT_FORMAT_PRIORITY.index("pdf")
        for fmt in FBC_SUPPORTED_ONLINE_FORMATS:
            self.assertIn(fmt, DEFAULT_FORMAT_PRIORITY)
            self.assertLess(DEFAULT_FORMAT_PRIORITY.index(fmt), pdf_idx)

        # Нормализация типов, MIME и имён файлов (включая .zip-обёртки и FB3)
        self.assertEqual(_normalize_litres_format("fb3"), "fb3")
        self.assertEqual(_normalize_litres_format("fb3.zip"), "fb3")
        self.assertEqual(_normalize_litres_format("epub2"), "epub")
        self.assertEqual(_normalize_litres_format("epub.zip"), "epub")
        self.assertEqual(_normalize_litres_format("mobi.prc"), "prc")
        self.assertEqual(_normalize_litres_format("prc.zip"), "prc")
        self.assertEqual(_normalize_litres_format("azw.zip"), "azw")
        self.assertEqual(_normalize_litres_format("kf8"), "azw3")
        self.assertEqual(_normalize_litres_format("docx.zip"), "docx")
        self.assertEqual(_normalize_litres_format("markdown"), "md")
        self.assertEqual(_normalize_litres_format("", mime="application/fb3+zip"), "fb3")
        self.assertEqual(_normalize_litres_format("", mime="application/x-fb3+zip"), "fb3")
        self.assertEqual(_normalize_litres_format("", mime="application/vnd.fictionbook3+zip"), "fb3")
        self.assertEqual(_normalize_litres_format("", mime="application/x-mobi8-ebook"), "azw3")
        self.assertEqual(_normalize_litres_format("", mime="application/vnd.amazon.ebook"), "azw")
        self.assertEqual(
            _normalize_litres_format(
                "", mime="application/vnd.openxmlformats-officedocument.wordprocessingml.document"
            ),
            "docx",
        )
        self.assertEqual(_normalize_litres_format("", mime="text/markdown"), "md")
        self.assertEqual(_normalize_litres_format("", filename="book.fb3"), "fb3")
        self.assertEqual(_normalize_litres_format("", filename="book.fb3.zip"), "fb3")
        self.assertEqual(_normalize_litres_format("", filename="book.mobi.prc"), "prc")
        self.assertEqual(_normalize_litres_format("", filename="book.prc.zip"), "prc")
        self.assertEqual(_normalize_litres_format("", filename="book.txt.zip"), "txt")
        self.assertEqual(_normalize_litres_format("", filename="book.epub.zip"), "epub")
        self.assertEqual(_normalize_litres_format("", filename="book.docx.zip"), "docx")
        self.assertEqual(_normalize_litres_format("", filename="book.md.zip"), "md")

        # Выбор формата по умолчанию предпочитает prc/mobi/azw3/docx/txt/md перед pdf
        prov = self._make_authed_provider()
        book_prc_vs_pdf = RemoteBook(
            source_id="litres_main",
            remote_id="9701",
            title="Книга в PRC и PDF",
            available_formats=("pdf", "prc"),
            download_urls={
                "pdf": "https://api.lr.test/foundation/api/arts/9701/files/1/download",
                "prc": "https://api.lr.test/foundation/api/arts/9701/files/2/download",
            },
        )
        self.assertEqual(prov.select_best_format(book_prc_vs_pdf), "prc")

        # Конкретный формат задаётся строго (без фолбэка на fb2/epub); Авто возвращает DEFAULT_FORMAT_PRIORITY
        self.assertEqual(build_format_priority("fb3"), ("fb3",))
        self.assertEqual(build_format_priority("epub"), ("epub",))
        self.assertEqual(build_format_priority("fb2"), ("fb2", "fb2.zip"))
        self.assertEqual(build_format_priority(""), DEFAULT_FORMAT_PRIORITY)
        self.assertEqual(build_format_priority("auto"), DEFAULT_FORMAT_PRIORITY)

        # Автоматическая миграция старого дефолтного format_priority в LibrarySourceConfig.from_dict
        legacy_cfg = LibrarySourceConfig.from_dict(
            {
                "source_id": "litres_old",
                "provider_type": PROVIDER_LITRES,
                "name": "Литрес",
                "format_priority": ["fb2", "fb2.zip", "epub", "pdf", "mobi", "rtf", "txt"],
            }
        )
        self.assertEqual(legacy_cfg.format_priority, DEFAULT_FORMAT_PRIORITY)
        pre_fb3_cfg = LibrarySourceConfig.from_dict(
            {
                "source_id": "litres_pre_fb3",
                "provider_type": PROVIDER_LITRES,
                "name": "Литрес",
                "format_priority": [
                    "fb2", "fb2.zip", "epub", "azw3", "mobi", "prc", "azw",
                    "docx", "txt", "md", "cbz", "cbr", "pdf", "rtf",
                ],
            }
        )
        self.assertEqual(pre_fb3_cfg.format_priority, DEFAULT_FORMAT_PRIORITY)

        # Старая запись с конкретным форматом + DEFAULT_FORMAT_PRIORITY мигрирует к строгому формату
        migrated_fb3 = LibrarySourceConfig.from_dict(
            {
                "source_id": "litres_old_fb3",
                "provider_type": PROVIDER_LITRES,
                "name": "Литрес",
                "format_priority": ["fb3", *DEFAULT_FORMAT_PRIORITY],
            }
        )
        self.assertEqual(migrated_fb3.format_priority, ("fb3",))

        # Пользовательский порядок не перезаписывается
        custom_cfg = LibrarySourceConfig.from_dict(
            {
                "source_id": "litres_custom_fmt",
                "provider_type": PROVIDER_LITRES,
                "name": "Литрес",
                "format_priority": ["epub", "mobi"],
            }
        )
        self.assertEqual(custom_cfg.format_priority, ("epub", "mobi"))

    def test_download_zip_wrapped_non_fb2_formats_unwraps_safely_and_keeps_native_epub_docx(self):
        from core.online_libraries import DEFAULT_FORMAT_PRIORITY

        prov = self._make_authed_provider()

        # 1. ZIP-обёртка вокруг .prc
        prc_payload = b"PALMDOC-PRC-RAW-BYTES-12345"
        prc_zip_buf = io.BytesIO()
        with zipfile.ZipFile(prc_zip_buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            zf.writestr("novel.mobi.prc", prc_payload)
        prc_zip_bytes = prc_zip_buf.getvalue()

        # 2. ZIP-обёртка вокруг .txt
        txt_payload = "Привет, мир! Текст книги.".encode()
        txt_zip_buf = io.BytesIO()
        with zipfile.ZipFile(txt_zip_buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            zf.writestr("story.txt", txt_payload)
        txt_zip_bytes = txt_zip_buf.getvalue()

        # 3. Нативный EPUB (ZIP-контейнер с mimetype) — не должен распаковываться
        native_epub_buf = io.BytesIO()
        with zipfile.ZipFile(native_epub_buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            zf.writestr("mimetype", b"application/epub+zip")
            zf.writestr("META-INF/container.xml", b"<container/>")
        native_epub_bytes = native_epub_buf.getvalue()

        # 4. Двойная обёртка .epub.zip — должна распаковаться до внутреннего .epub
        wrapped_epub_buf = io.BytesIO()
        with zipfile.ZipFile(wrapped_epub_buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            zf.writestr("inner.epub", native_epub_bytes)
        wrapped_epub_bytes = wrapped_epub_buf.getvalue()

        # 5. Нативный DOCX (ZIP-контейнер с [Content_Types].xml) — не должен распаковываться
        native_docx_buf = io.BytesIO()
        with zipfile.ZipFile(native_docx_buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            zf.writestr("[Content_Types].xml", b"<Types/>")
            zf.writestr("word/document.xml", b"<w:document/>")
        native_docx_bytes = native_docx_buf.getvalue()

        b_prc = RemoteBook(
            source_id="litres_main",
            remote_id="9801",
            title="Книга PRC",
            authors=("Автор Один",),
            available_formats=("prc",),
            download_urls={"prc": "https://api.lr.test/foundation/api/arts/9801/files/1/download"},
        )
        b_txt = RemoteBook(
            source_id="litres_main",
            remote_id="9802",
            title="Книга TXT",
            authors=("Автор Два",),
            available_formats=("txt",),
            download_urls={"txt": "https://api.lr.test/foundation/api/arts/9802/files/2/download"},
        )
        b_epub_native = RemoteBook(
            source_id="litres_main",
            remote_id="9803",
            title="Книга EPUB Native",
            authors=("Автор Три",),
            available_formats=("fb2.zip", "epub"),
            download_urls={
                "fb2.zip": "https://api.lr.test/foundation/api/arts/9803/files/30/download",
                "epub": "https://api.lr.test/foundation/api/arts/9803/files/31/download",
            },
        )
        b_epub_wrapped = RemoteBook(
            source_id="litres_main",
            remote_id="9804",
            title="Книга EPUB Wrapped",
            authors=("Автор Четыре",),
            available_formats=("epub",),
            download_urls={"epub": "https://api.lr.test/foundation/api/arts/9804/files/4/download"},
        )
        b_docx = RemoteBook(
            source_id="litres_main",
            remote_id="9805",
            title="Книга DOCX",
            authors=("Автор Пять",),
            available_formats=("docx",),
            download_urls={"docx": "https://api.lr.test/foundation/api/arts/9805/files/5/download"},
        )

        def _fake_open(req, **_kw):
            u = req.full_url
            if u.endswith("/9801/files/1/download"):
                return _FakeResponse(
                    prc_zip_bytes,
                    content_type="application/zip",
                    extra_headers={"Content-Disposition": 'attachment; filename="book.prc.zip"'},
                )
            if u.endswith("/9802/files/2/download"):
                return _FakeResponse(
                    txt_zip_bytes,
                    content_type="application/zip",
                    extra_headers={"Content-Disposition": 'attachment; filename="book.txt.zip"'},
                )
            if u.endswith("/9803/files/31/download"):
                return _FakeResponse(
                    native_epub_bytes,
                    content_type="application/epub+zip",
                    extra_headers={"Content-Disposition": 'attachment; filename="book.epub"'},
                )
            if u.endswith("/9804/files/4/download"):
                return _FakeResponse(
                    wrapped_epub_bytes,
                    content_type="application/zip",
                    extra_headers={"Content-Disposition": 'attachment; filename="book.epub.zip"'},
                )
            if u.endswith("/9805/files/5/download"):
                return _FakeResponse(
                    native_docx_bytes,
                    content_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
                    extra_headers={"Content-Disposition": 'attachment; filename="book.docx"'},
                )
            raise AssertionError(f"Unexpected URL: {u}")

        with tempfile.TemporaryDirectory() as tmp:
            idx = OnlineLibraryCatalogIndex(os.path.join(tmp, "online.sqlite"))
            books = [b_prc, b_txt, b_epub_native, b_epub_wrapped, b_docx]
            idx.upsert_books("litres_main", books)
            mgr = OnlineLibraryDownloadManager(
                prov,
                idx,
                storage_root=os.path.join(tmp, "books"),
                max_workers=1,
                min_request_interval=0.0,
                preferred_formats=("epub", *DEFAULT_FORMAT_PRIORITY),
            )
            with patch("core.online_libraries.litres_provider.safe_urlopen", side_effect=_fake_open):
                summary = mgr.download_books(books)

            self.assertEqual(summary.downloaded, 5)
            self.assertEqual(summary.failed, 0)

            s_prc = idx.get_book("litres_main", "9801")
            self.assertEqual(s_prc.local_format, "prc")
            self.assertTrue(s_prc.local_path.endswith(".prc"))
            with open(s_prc.local_path, "rb") as fh:
                self.assertEqual(fh.read(), prc_payload)

            s_txt = idx.get_book("litres_main", "9802")
            self.assertEqual(s_txt.local_format, "txt")
            self.assertTrue(s_txt.local_path.endswith(".txt"))
            with open(s_txt.local_path, "rb") as fh:
                self.assertEqual(fh.read(), txt_payload)

            s_epub_nat = idx.get_book("litres_main", "9803")
            self.assertEqual(s_epub_nat.local_format, "epub")
            self.assertTrue(s_epub_nat.local_path.endswith(".epub"))
            with open(s_epub_nat.local_path, "rb") as fh:
                self.assertEqual(fh.read(), native_epub_bytes)

            s_epub_wrap = idx.get_book("litres_main", "9804")
            self.assertEqual(s_epub_wrap.local_format, "epub")
            self.assertTrue(s_epub_wrap.local_path.endswith(".epub"))
            with open(s_epub_wrap.local_path, "rb") as fh:
                self.assertEqual(fh.read(), native_epub_bytes)

            s_docx = idx.get_book("litres_main", "9805")
            self.assertEqual(s_docx.local_format, "docx")
            self.assertTrue(s_docx.local_path.endswith(".docx"))
            with open(s_docx.local_path, "rb") as fh:
                self.assertEqual(fh.read(), native_docx_bytes)

    def test_download_fb3_native_and_zip_wrapped_in_litres(self):
        prov = self._make_authed_provider()

        # 1. Нативный FB3 (OPC ZIP с [Content_Types].xml и fb3/description.xml) — не должен распаковываться
        native_fb3_buf = io.BytesIO()
        with zipfile.ZipFile(native_fb3_buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            zf.writestr("[Content_Types].xml", b"<Types/>")
            zf.writestr("_rels/.rels", b"<Relationships/>")
            zf.writestr("fb3/description.xml", b"<fb3-description/>")
            zf.writestr("fb3/body.xml", b"<fb3-body><section><p>Text</p></section></fb3-body>")
        native_fb3_bytes = native_fb3_buf.getvalue()

        # 2. Двойная обёртка .fb3.zip — должна распаковаться до внутреннего .fb3
        wrapped_fb3_buf = io.BytesIO()
        with zipfile.ZipFile(wrapped_fb3_buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            zf.writestr("novel.fb3", native_fb3_bytes)
        wrapped_fb3_bytes = wrapped_fb3_buf.getvalue()

        b_native = RemoteBook(
            source_id="litres_main",
            remote_id="9901",
            title="Книга FB3 Native",
            authors=("Автор FB3",),
            available_formats=("fb3",),
            download_urls={"fb3": "https://api.lr.test/foundation/api/arts/9901/files/1/download"},
        )
        b_wrapped = RemoteBook(
            source_id="litres_main",
            remote_id="9902",
            title="Книга FB3 Wrapped",
            authors=("Автор FB3",),
            available_formats=("fb3",),
            download_urls={"fb3": "https://api.lr.test/foundation/api/arts/9902/files/2/download"},
        )
        b_corrupt = RemoteBook(
            source_id="litres_main",
            remote_id="9903",
            title="Книга FB3 Corrupt",
            authors=("Автор FB3",),
            available_formats=("fb3",),
            download_urls={"fb3": "https://api.lr.test/foundation/api/arts/9903/files/3/download"},
        )

        def _fake_open(req, **_kw):
            u = req.full_url
            if u.endswith("/9901/files/1/download"):
                return _FakeResponse(
                    native_fb3_bytes,
                    content_type="application/fb3+zip",
                    extra_headers={"Content-Disposition": 'attachment; filename="book.fb3"'},
                )
            if u.endswith("/9902/files/2/download"):
                return _FakeResponse(
                    wrapped_fb3_bytes,
                    content_type="application/zip",
                    extra_headers={"Content-Disposition": 'attachment; filename="book.fb3.zip"'},
                )
            if u.endswith("/9903/files/3/download"):
                return _FakeResponse(
                    b"not-a-valid-fb3-zip",
                    content_type="application/fb3+zip",
                    extra_headers={"Content-Disposition": 'attachment; filename="broken.fb3"'},
                )
            raise AssertionError(f"Unexpected URL: {u}")

        with tempfile.TemporaryDirectory() as tmp:
            idx = OnlineLibraryCatalogIndex(os.path.join(tmp, "online.sqlite"))
            books = [b_native, b_wrapped, b_corrupt]
            idx.upsert_books("litres_main", books)
            mgr = OnlineLibraryDownloadManager(
                prov,
                idx,
                storage_root=os.path.join(tmp, "books"),
                max_workers=1,
                min_request_interval=0.0,
            )
            with patch("core.online_libraries.litres_provider.safe_urlopen", side_effect=_fake_open):
                summary = mgr.download_books(books)

            self.assertEqual(summary.downloaded, 2)
            self.assertEqual(summary.failed, 1)

            s_nat = idx.get_book("litres_main", "9901")
            self.assertEqual(s_nat.local_format, "fb3")
            self.assertTrue(s_nat.local_path.endswith(".fb3"))
            with open(s_nat.local_path, "rb") as fh:
                self.assertEqual(fh.read(), native_fb3_bytes)

            s_wrap = idx.get_book("litres_main", "9902")
            self.assertEqual(s_wrap.local_format, "fb3")
            self.assertTrue(s_wrap.local_path.endswith(".fb3"))
            with open(s_wrap.local_path, "rb") as fh:
                self.assertEqual(fh.read(), native_fb3_bytes)

    def test_specific_format_does_not_fallback_to_other_formats_while_auto_does(self):
        from core.online_libraries import build_format_priority
        from core.online_libraries.downloader import build_book_target_path

        prov = self._make_authed_provider()
        zip_bytes = _make_valid_fb2_zip_bytes()

        # 1. Предзагруженные URL (только fb2.zip и epub, но без fb3)
        preloaded_book = RemoteBook(
            source_id="litres_main",
            remote_id="9951",
            title="Книга без FB3",
            authors=("Иван Петров",),
            available_formats=("fb2.zip", "epub"),
            download_urls={
                "fb2.zip": "https://api.lr.test/foundation/api/arts/9951/files/1/download",
                "epub": "https://api.lr.test/foundation/api/arts/9951/files/2/download",
            },
        )
        # 2. Ленивая книга (без предзагруженных download_urls, /arts/9952/files вернёт fb2.zip и epub)
        lazy_book = RemoteBook(
            source_id="litres_main",
            remote_id="9952",
            title="Ленивая книга без FB3",
            authors=("Иван Петров",),
            available_formats=("fb2.zip", "epub"),
            download_urls={},
        )

        download_calls: list[str] = []

        def _fake_open(req, **_kw):
            u = req.full_url
            if u.endswith("/arts/9951/files") or u.endswith("/arts/9952/files"):
                return _FakeResponse(
                    json.dumps(
                        {
                            "payload": {
                                "data": [
                                    {"id": 951, "encoding_type": "fb2.zip", "is_drm": False},
                                    {"id": 952, "encoding_type": "epub", "is_drm": False},
                                ]
                            }
                        }
                    ).encode("utf-8")
                )
            if "/files/" in u and u.endswith("/download"):
                download_calls.append(u)
                return _FakeResponse(
                    zip_bytes,
                    content_type="application/zip",
                    extra_headers={"Content-Disposition": 'attachment; filename="book.fb2.zip"'},
                )
            raise AssertionError(f"Unexpected URL: {u}")

        fb3_priority = build_format_priority("fb3")
        auto_priority = build_format_priority("")

        with tempfile.TemporaryDirectory() as tmp:
            # Строгий режим: прямой вызов download_book должен упасть с OnlineLibraryError про FB3
            with patch("core.online_libraries.litres_provider.safe_urlopen", side_effect=_fake_open):
                with self.assertRaises(OnlineLibraryError) as ctx_pre:
                    prov.download_book(
                        preloaded_book,
                        os.path.join(tmp, "pre.fb3"),
                        preferred_formats=fb3_priority,
                    )
                self.assertIn("FB3", str(ctx_pre.exception))

                with self.assertRaises(OnlineLibraryError) as ctx_lazy:
                    prov.download_book(
                        lazy_book,
                        os.path.join(tmp, "lazy.fb3"),
                        preferred_formats=fb3_priority,
                    )
                self.assertIn("FB3", str(ctx_lazy.exception))

            self.assertEqual(download_calls, [])

            # Строгий режим в менеджере загрузок: даже если на диске уже лежит .fb2.zip,
            # он не должен подхватываться при выборе строгого формата fb3.
            storage_root = os.path.join(tmp, "books")
            existing_fb2_path = build_book_target_path(preloaded_book, storage_root, "fb2.zip")
            os.makedirs(os.path.dirname(existing_fb2_path), exist_ok=True)
            with open(existing_fb2_path, "wb") as fh:
                fh.write(zip_bytes)

            idx = OnlineLibraryCatalogIndex(os.path.join(tmp, "online.sqlite"))
            idx.upsert_books("litres_main", [preloaded_book])
            strict_mgr = OnlineLibraryDownloadManager(
                prov,
                idx,
                storage_root=storage_root,
                max_workers=1,
                min_request_interval=0.0,
                preferred_formats=fb3_priority,
            )
            with patch("core.online_libraries.litres_provider.safe_urlopen", side_effect=_fake_open):
                strict_summary = strict_mgr.download_books([preloaded_book])

            self.assertEqual(strict_summary.downloaded, 0)
            self.assertEqual(strict_summary.skipped, 0)
            self.assertEqual(strict_summary.failed, 1)
            self.assertEqual(download_calls, [])
            saved_after_strict = idx.get_book("litres_main", "9951")
            self.assertEqual(saved_after_strict.local_path, "")

            # Режим «Авто»: та же книга успешно скачивает fb2.zip
            os.remove(existing_fb2_path)
            auto_mgr = OnlineLibraryDownloadManager(
                prov,
                idx,
                storage_root=storage_root,
                max_workers=1,
                min_request_interval=0.0,
                preferred_formats=auto_priority,
            )
            with patch("core.online_libraries.litres_provider.safe_urlopen", side_effect=_fake_open):
                auto_summary = auto_mgr.download_books([preloaded_book])

            self.assertEqual(auto_summary.downloaded, 1)
            self.assertEqual(auto_summary.failed, 0)
            self.assertEqual(len(download_calls), 1)
            saved_after_auto = idx.get_book("litres_main", "9951")
            self.assertEqual(saved_after_auto.local_format, "fb2.zip")
            self.assertTrue(os.path.isfile(saved_after_auto.local_path))

    def test_multi_format_redownload_preserves_both_copies_and_strict_failure_keeps_existing(self):
        from core.online_libraries import build_format_priority, get_book_local_files

        prov = self._make_authed_provider()
        fb2_zip_bytes = _make_valid_fb2_zip_bytes()
        fb3_buf = io.BytesIO()
        with zipfile.ZipFile(fb3_buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            zf.writestr("[Content_Types].xml", b"<Types/>")
            zf.writestr("fb3/description.xml", b"<fb3-description/>")
            zf.writestr("fb3/body.xml", b"<fb3-body/>")
        fb3_bytes = fb3_buf.getvalue()

        book_both = RemoteBook(
            source_id="litres_main",
            remote_id="9961",
            title="Два формата",
            authors=("Иван Петров",),
            available_formats=("fb2.zip", "fb3", "epub"),
            download_urls={
                "fb2.zip": "https://api.lr.test/foundation/api/arts/9961/files/1/download",
                "fb3": "https://api.lr.test/foundation/api/arts/9961/files/2/download",
                "epub": "https://api.lr.test/foundation/api/arts/9961/files/3/download",
            },
        )
        book_no_fb3 = RemoteBook(
            source_id="litres_main",
            remote_id="9962",
            title="Только FB2",
            authors=("Иван Петров",),
            available_formats=("fb2.zip", "epub"),
            download_urls={
                "fb2.zip": "https://api.lr.test/foundation/api/arts/9962/files/1/download",
                "epub": "https://api.lr.test/foundation/api/arts/9962/files/2/download",
            },
        )

        def _fake_open(req, **_kw):
            u = req.full_url
            if u.endswith("/9961/files/1/download") or u.endswith("/9962/files/1/download"):
                return _FakeResponse(
                    fb2_zip_bytes,
                    content_type="application/zip",
                    extra_headers={"Content-Disposition": 'attachment; filename="book.fb2.zip"'},
                )
            if u.endswith("/9961/files/2/download"):
                return _FakeResponse(
                    fb3_bytes,
                    content_type="application/fb3+zip",
                    extra_headers={"Content-Disposition": 'attachment; filename="book.fb3"'},
                )
            if u.endswith("/arts/9962/files"):
                return _FakeResponse(
                    json.dumps(
                        {
                            "payload": {
                                "data": [
                                    {"id": 1, "encoding_type": "fb2.zip", "is_drm": False},
                                    {"id": 2, "encoding_type": "epub", "is_drm": False},
                                ]
                            }
                        }
                    ).encode("utf-8")
                )
            raise AssertionError(f"Unexpected URL: {u}")

        with tempfile.TemporaryDirectory() as tmp:
            idx = OnlineLibraryCatalogIndex(os.path.join(tmp, "online.sqlite"))
            idx.upsert_books("litres_main", [book_both, book_no_fb3])
            storage_root = os.path.join(tmp, "books")

            # Шаг 1: Авто -> обе книги скачиваются в fb2.zip
            mgr_auto = OnlineLibraryDownloadManager(
                prov,
                idx,
                storage_root=storage_root,
                max_workers=1,
                min_request_interval=0.0,
                preferred_formats=build_format_priority(""),
            )
            with patch("core.online_libraries.litres_provider.safe_urlopen", side_effect=_fake_open):
                s1 = mgr_auto.download_books([book_both, book_no_fb3])
            self.assertEqual(s1.downloaded, 2)
            self.assertEqual(s1.failed, 0)

            # Шаг 2: Переключаемся на строгий FB3 и инициируем повторную загрузку
            reloaded = [idx.get_book("litres_main", "9961"), idx.get_book("litres_main", "9962")]
            mgr_fb3 = OnlineLibraryDownloadManager(
                prov,
                idx,
                storage_root=storage_root,
                max_workers=1,
                min_request_interval=0.0,
                preferred_formats=build_format_priority("fb3"),
            )
            with patch("core.online_libraries.litres_provider.safe_urlopen", side_effect=_fake_open):
                s2 = mgr_fb3.download_books(reloaded)
            self.assertEqual(s2.downloaded, 1)
            self.assertEqual(s2.failed, 1)

            # У 9961 сохранены ОБЕ локальные копии (fb2.zip и fb3)
            b_both_after = idx.get_book("litres_main", "9961")
            copies_both = get_book_local_files(b_both_after, verify_exists=True)
            self.assertEqual(set(copies_both.keys()), {"fb2.zip", "fb3"})
            self.assertTrue(os.path.isfile(copies_both["fb2.zip"]["path"]))
            self.assertTrue(os.path.isfile(copies_both["fb3"]["path"]))

            # У 9962 нет fb3 — загрузка fb3 упала, но существующий fb2.zip остался целым
            b_no_fb3_after = idx.get_book("litres_main", "9962")
            copies_no_fb3 = get_book_local_files(b_no_fb3_after, verify_exists=True)
            self.assertEqual(set(copies_no_fb3.keys()), {"fb2.zip"})
            self.assertTrue(os.path.isfile(copies_no_fb3["fb2.zip"]["path"]))

            # Шаг 3: Повторный запуск строгого FB3 пропускает 9961 (fb3 уже на диске)
            with patch("core.online_libraries.litres_provider.safe_urlopen", side_effect=_fake_open):
                s3 = mgr_fb3.download_books([b_both_after])
            self.assertEqual(s3.downloaded, 0)
            self.assertEqual(s3.skipped, 1)
            self.assertEqual(s3.failed, 0)

    def test_format_badges_column_delegate_paint_and_size_hint(self):
        from PyQt6.QtCore import QRect
        from PyQt6.QtGui import QPainter, QPixmap
        from PyQt6.QtWidgets import QApplication, QStyleOptionViewItem, QTreeWidget, QTreeWidgetItem

        from ui.widgets import ONLINE_FORMAT_BADGES_ROLE, FormatBadgesColumnDelegate

        app = QApplication.instance() or QApplication([])
        self.assertIsNotNone(app)
        tree = QTreeWidget()
        tree.setColumnCount(5)
        delegate = FormatBadgesColumnDelegate(tree)
        tree.setItemDelegateForColumn(3, delegate)
        item = QTreeWidgetItem(["Title", "Author", "", "FB2, FB3, EPUB", "✓ Скачано"])
        item.setData(
            3,
            ONLINE_FORMAT_BADGES_ROLE,
            ([("FB2.ZIP", True), ("FB3", True), ("EPUB", False)], 0),
        )
        tree.addTopLevelItem(item)
        idx = tree.indexFromItem(item, 3)

        opt = QStyleOptionViewItem()
        opt.rect = QRect(0, 0, 180, 28)
        hint = delegate.sizeHint(opt, idx)
        self.assertGreater(hint.width(), 0)
        self.assertGreaterEqual(hint.height(), 22)

        pix = QPixmap(200, 32)
        pix.fill()
        painter = QPainter(pix)
        try:
            delegate.paint(painter, opt, idx)
        finally:
            painter.end()
        tree.deleteLater()


if __name__ == "__main__":
    unittest.main()
