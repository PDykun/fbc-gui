"""Тесты провайдера сетевой библиотеки Author.Today (API, 2FA, DRM-free, Чистильщик, UI)."""

from __future__ import annotations

import unittest

from core.online_libraries import (
    AUTH_BEARER,
    DEFAULT_AUTHOR_TODAY_URL,
    PROVIDER_AUTHOR_TODAY,
    AuthorTodayLibraryProvider,
    LibrarySourceConfig,
    OnlineLibraryCredentials,
    create_provider,
    list_registered_providers,
)


def _make_memory_creds() -> OnlineLibraryCredentials:
    store: dict[str, str] = {}
    return OnlineLibraryCredentials(
        saver_fn=lambda acc, sec: store.__setitem__(acc, sec) or True,
        loader_fn=lambda acc: store.get(acc, ""),
        availability_fn=lambda: True,
    )


class TestAuthorTodayModelsAndParsing(unittest.TestCase):
    def test_provider_registered_and_config_defaults(self):
        self.assertIn(PROVIDER_AUTHOR_TODAY, list_registered_providers())
        cfg = LibrarySourceConfig(source_id="my_at", provider_type=PROVIDER_AUTHOR_TODAY, name="")
        self.assertEqual(cfg.name, "Author.Today")
        self.assertEqual(cfg.url, DEFAULT_AUTHOR_TODAY_URL)
        self.assertEqual(cfg.auth_type, AUTH_BEARER)
        self.assertTrue(cfg.auto_clean_fb2)

        provider = create_provider(cfg, credentials=_make_memory_creds())
        self.assertIsInstance(provider, AuthorTodayLibraryProvider)
        self.assertTrue(provider.supports_lazy_formats)

    def test_config_roundtrip_and_backward_compat(self):
        cfg = LibrarySourceConfig(
            source_id="at_cfg",
            provider_type=PROVIDER_AUTHOR_TODAY,
            name="Author.Today",
            auto_clean_fb2=False,
        )
        raw = cfg.to_dict()
        self.assertFalse(LibrarySourceConfig.from_dict(raw).auto_clean_fb2)
        raw.pop("auto_clean_fb2", None)
        self.assertTrue(LibrarySourceConfig.from_dict(raw).auto_clean_fb2)

    def test_parse_work_item_series_and_status(self):
        from core.online_libraries import parse_author_today_work_item

        raw = {
            "id": 1001,
            "title": "Учебная книга 6",
            "authorFIO": "Иван Пример",
            "coAuthorFIO": "Петр Второй",
            "seriesTitle": "Учебный цикл",
            "seriesOrder": 5,
            "status": "Subscription",
            "chapterCount": 20,
            "textLength": 450000,
            "genres": ["Фэнтези"],
        }
        import json

        book = parse_author_today_work_item(raw, source_id="at_main")
        assert book is not None
        self.assertEqual(book.remote_id, "1001")
        self.assertEqual(book.authors, ("Иван Пример", "Петр Второй"))
        self.assertEqual(book.series, "Учебный цикл")
        self.assertEqual(book.series_index, "6")
        self.assertEqual(book.available_formats, ())
        extra = json.loads(book.extra_json)
        self.assertEqual(extra.get("work_status"), "in_progress")
        self.assertEqual(extra.get("chapter_count"), 20)

    def test_parse_work_item_audiobook_and_fallback(self):
        import json

        from core.online_libraries import parse_author_today_work_item

        raw = {
            "id": 2002,
            "title": "Аудиоверсия",
            "authorUserName": "demo_author",
            "workForm": "Audiobook",
            "seriesWorkNumber": 3,
            "status": "Finished",
        }
        book = parse_author_today_work_item(raw, source_id="at_main")
        assert book is not None
        self.assertEqual(book.authors, ("demo_author",))
        self.assertEqual(book.series_index, "3")
        self.assertEqual(book.media_type, "audio")
        extra = json.loads(book.extra_json)
        self.assertEqual(extra.get("work_status"), "finished")


class TestAuthorTodayCleanerAndUI(unittest.TestCase):
    def test_clean_downloaded_fb2_plain_and_zip(self):
        import os
        import tempfile
        import zipfile

        from core.online_libraries import clean_downloaded_fb2

        xml_bytes = (
            '<?xml version="1.0" encoding="utf-8"?>'
            '<FictionBook xmlns="http://www.gribuser.ru/xml/fictionbook/2.0">'
            "<description><title-info>"
            "<author><first-name>Иван</first-name><last-name>Пример</last-name></author>"
            "<book-title>Учебная книга</book-title><lang>ru</lang>"
            "</title-info></description>"
            "<body><section><title><p>Глава 1</p></title>"
            "<p>Основной сюжетный абзац первой главы художественного произведения для проверки текста.</p>"
            "<p>От автора: благодарю за поддержку! Ставьте лайк и добавляйте в библиотеку.</p>"
            "</section></body></FictionBook>"
        ).encode()

        with tempfile.TemporaryDirectory() as tmpdir:
            plain_path = os.path.join(tmpdir, "plain.fb2")
            with open(plain_path, "wb") as fh:
                fh.write(xml_bytes)
            report = clean_downloaded_fb2(plain_path, fmt="fb2", mode="high")
            assert report is not None
            self.assertTrue(report.cleaned)
            self.assertGreaterEqual(report.removed_count, 1)
            with open(plain_path, "rb") as fh:
                cleaned = fh.read().decode("utf-8")
            self.assertIn("Основной сюжетный абзац", cleaned)
            self.assertNotIn("От автора: благодарю за поддержку", cleaned)

            zip_path = os.path.join(tmpdir, "book.fb2.zip")
            with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
                zf.writestr("book.fb2", xml_bytes)
            zreport = clean_downloaded_fb2(zip_path, fmt="fb2.zip", mode="high")
            assert zreport is not None
            self.assertTrue(zreport.cleaned)
            self.assertGreaterEqual(zreport.removed_count, 1)
            with zipfile.ZipFile(zip_path, "r") as zf:
                inner = zf.read(zf.namelist()[0]).decode("utf-8")
            self.assertIn("Основной сюжетный абзац", inner)
            self.assertNotIn("От автора: благодарю за поддержку", inner)

    def test_source_dialog_author_today_controls(self):
        from PyQt6.QtWidgets import QApplication

        from ui.dialogs.online_library_dialog import OnlineLibrarySourceDialog

        app = QApplication.instance() or QApplication([])
        self.assertIsNotNone(app)
        dlg = OnlineLibrarySourceDialog(credentials=_make_memory_creds())
        try:
            idx = dlg.provider_combo.findData(PROVIDER_AUTHOR_TODAY)
            self.assertGreaterEqual(idx, 0)
            dlg.provider_combo.setCurrentIndex(idx)
            self.assertEqual(dlg.url_edit.text(), DEFAULT_AUTHOR_TODAY_URL)
            self.assertEqual(dlg.auth_combo.currentData(), AUTH_BEARER)
            self.assertTrue(dlg.auto_clean_fb2_chk.isChecked())
            self.assertFalse(dlg.auto_clean_fb2_chk.isHidden())
            self.assertFalse(dlg.btn_author_today_login.isHidden())
            self.assertTrue(dlg.btn_litres_browser_login.isHidden())

            dlg.auto_clean_fb2_chk.setChecked(False)
            dlg.secret_edit.setText("demo-session")
            src, secret = dlg._collect_and_validate()
            assert src is not None
            self.assertEqual(src.provider_type, PROVIDER_AUTHOR_TODAY)
            self.assertFalse(src.auto_clean_fb2)
            self.assertEqual(secret, "demo-session")
        finally:
            dlg.deleteLater()


class TestAuthorTodayProviderApi(unittest.TestCase):
    def _make_provider(self, *, session_val: str = "unit-test-val") -> AuthorTodayLibraryProvider:
        cfg = LibrarySourceConfig(
            source_id="at_unit",
            provider_type=PROVIDER_AUTHOR_TODAY,
            name="Author.Today",
            url=DEFAULT_AUTHOR_TODAY_URL,
            auth_type=AUTH_BEARER,
            auto_clean_fb2=True,
        )
        creds = _make_memory_creds()
        if session_val:
            creds.save_secret(cfg.source_id, session_val, kind="secret")
        return AuthorTodayLibraryProvider(cfg, credentials=creds)

    def _stub_resp(self, body: bytes, *, headers: dict[str, str] | None = None, url: str = ""):
        import io

        from core.online_libraries import DEFAULT_AUTHOR_TODAY_API_URL

        final_url = url or f"{DEFAULT_AUTHOR_TODAY_API_URL}/v1/ok"

        class _Resp:
            def __init__(self):
                self._buf = io.BytesIO(body)
                self.status = 200
                self.headers = headers or {}
                self._url = final_url

            def read(self, n: int = -1) -> bytes:
                return self._buf.read(n)

            def geturl(self) -> str:
                return self._url

            def __enter__(self):
                return self

            def __exit__(self, exc_type, exc, tb):
                return False

        return _Resp()

    def test_check_session_and_sync_catalog(self):
        import json
        from unittest.mock import patch

        from core.online_libraries import AuthRequiredError

        empty_provider = self._make_provider(session_val="")
        self.assertFalse(empty_provider.check_session()[0])
        with self.assertRaises(AuthRequiredError):
            empty_provider.sync_catalog()

        provider = self._make_provider()
        with patch(
            "core.online_libraries.author_today_provider.safe_urlopen",
            return_value=self._stub_resp(json.dumps({"fio": "Иван Читатель"}).encode("utf-8")),
        ):
            ok, msg = provider.check_session()
        self.assertTrue(ok)
        self.assertIn("Иван Читатель", msg)

        p1 = {"worksInLibrary": [{"id": 11, "title": "А", "authorFIO": "Автор 1"}], "totalCount": 2}
        p2 = {"worksInLibrary": [{"id": 12, "title": "Б", "authorFIO": "Автор 2"}], "totalCount": 2}
        with (
            patch("core.online_libraries.author_today_provider.DEFAULT_AUTHOR_TODAY_PAGE_SIZE", 1),
            patch(
                "core.online_libraries.author_today_provider.safe_urlopen",
                side_effect=lambda req, **kw: self._stub_resp(
                    json.dumps(p1 if "page=1" in req.full_url else p2).encode("utf-8")
                ),
            ),
        ):
            books, sync_res = provider.sync_catalog()
        self.assertEqual([b.remote_id for b in books], ["11", "12"])
        self.assertEqual(sync_res.total_remote, 2)

    def test_drm_restricted_and_download_manager_auto_cleaner(self):
        import io
        import json
        import os
        import tempfile
        import zipfile
        from unittest.mock import patch

        from core.online_libraries import (
            DrmRestrictedError,
            OnlineLibraryCatalogIndex,
            OnlineLibraryDownloadManager,
            OnlineLibraryError,
            parse_author_today_work_item,
        )

        provider = self._make_provider()
        book = parse_author_today_work_item(
            {"id": 5001, "title": "Книга", "authorFIO": "Автор"},
            source_id="at_unit",
        )
        assert book is not None

        with (
            tempfile.TemporaryDirectory() as tmpdir,
            patch(
                "core.online_libraries.author_today_provider.safe_urlopen",
                return_value=self._stub_resp(
                    json.dumps({"id": 5001, "allowDownloads": False, "downloadErrorMessage": "Автор отключил скачивание"}).encode("utf-8")
                ),
            ),
        ):
            with self.assertRaises(DrmRestrictedError) as ctx:
                provider.download_book(book, os.path.join(tmpdir, "a.fb2"), preferred_formats=("fb2",))
            self.assertIn("Автор отключил скачивание", str(ctx.exception))

        self.assertFalse(provider._is_trusted_url("https://example.invalid/v1/account/current-user"))
        with self.assertRaises(OnlineLibraryError):
            provider._api_get_json("https://example.invalid/v1/account/current-user")

        xml_bytes = (
            '<?xml version="1.0" encoding="utf-8"?>'
            '<FictionBook xmlns="http://www.gribuser.ru/xml/fictionbook/2.0">'
            "<description><title-info>"
            "<author><first-name>Иван</first-name><last-name>Пример</last-name></author>"
            "<book-title>Учебная книга</book-title><lang>ru</lang>"
            "</title-info></description>"
            "<body><section><title><p>Глава 1</p></title>"
            "<p>Основной сюжетный абзац первой главы художественного произведения для проверки текста.</p>"
            "<p>От автора: благодарю за поддержку! Ставьте лайк и добавляйте в библиотеку.</p>"
            "</section></body></FictionBook>"
        ).encode()
        zbuf = io.BytesIO()
        with zipfile.ZipFile(zbuf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            zf.writestr("book.fb2", xml_bytes)
        archive = zbuf.getvalue()

        def fake_dl(req, **kwargs):
            if "/details" in req.full_url:
                return self._stub_resp(json.dumps({"id": 5001, "allowDownloads": True}).encode("utf-8"))
            return self._stub_resp(archive, headers={"Content-Type": "application/zip"}, url=req.full_url)

        with tempfile.TemporaryDirectory() as tmpdir:
            cache = OnlineLibraryCatalogIndex(os.path.join(tmpdir, "cache.sqlite"))
            cache.upsert_books(provider.source.source_id, [book])
            mgr = OnlineLibraryDownloadManager(
                provider,
                cache,
                tmpdir,
                min_request_interval=0.0,
                preferred_formats=("fb2",),
            )
            with patch("core.online_libraries.author_today_provider.safe_urlopen", side_effect=fake_dl):
                summary = mgr.download_books([book])
            self.assertEqual(summary.downloaded, 1)
            task = summary.tasks[0]
            self.assertEqual(task.status, "done")
            self.assertEqual(task.target_format, "fb2.zip")
            self.assertTrue(task.local_path.endswith(".fb2.zip"))
            with zipfile.ZipFile(task.local_path, "r") as zf:
                inner = zf.read(zf.namelist()[0]).decode("utf-8")
            self.assertIn("Основной сюжетный абзац", inner)
            self.assertNotIn("От автора: благодарю за поддержку", inner)


if __name__ == "__main__":
    unittest.main()
