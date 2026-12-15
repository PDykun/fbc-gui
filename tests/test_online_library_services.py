"""Headless unit tests for core.online_libraries.services (zero PyQt6)."""

from __future__ import annotations

import os
import tempfile
import unittest
from types import SimpleNamespace

from core.online_libraries import (
    AUTH_BASIC,
    AUTH_NONE,
    AUTH_WEB_SESSION,
    MEDIA_TYPE_AUDIO,
    MEDIA_TYPE_COMIC,
    MEDIA_TYPE_TEXT,
    PROVIDER_AUTHOR_TODAY,
    PROVIDER_LITRES,
    PROVIDER_OPDS,
    LibrarySourceConfig,
    OnlineLibraryCredentials,
    RemoteBook,
)
from core.online_libraries.services import (
    apply_source_credentials,
    build_book_format_badges,
    build_online_book_details_html,
    build_online_import_entry,
    describe_book_formats_tooltip,
    describe_book_status,
    describe_download_summary,
    filter_undownloaded_books,
    find_online_source_by_id,
    format_book_formats,
    format_book_series,
    get_book_web_url,
    is_book_downloadable,
    is_book_ready_local,
    load_online_library_sources,
    mark_source_synced,
    remove_online_source,
    render_undownloaded_books_html,
    serialize_online_library_sources,
    summarize_selected_books,
    upsert_online_source,
)


def _make_memory_credentials(*, persist_ok: bool = True) -> tuple[OnlineLibraryCredentials, dict[str, str]]:
    store: dict[str, str] = {}

    def _save(account: str, secret: str) -> bool:
        if not secret:
            store.pop(account, None)
        else:
            store[account] = secret
        return persist_ok

    def _load(account: str) -> str:
        return store.get(account, "")

    creds = OnlineLibraryCredentials(
        saver_fn=_save,
        loader_fn=_load,
        availability_fn=lambda: persist_ok,
    )
    return creds, store


class TestOnlineLibraryServices(unittest.TestCase):
    def test_source_crud_and_sync_timestamp(self) -> None:
        src1 = LibrarySourceConfig(
            source_id="opds_1",
            provider_type=PROVIDER_OPDS,
            name="OPDS One",
            url="https://one.example.test/opds",
            auth_type=AUTH_NONE,
        )
        src2 = LibrarySourceConfig(
            source_id="litres_1",
            provider_type=PROVIDER_LITRES,
            name="LitRes Main",
            url="https://www.litres.ru",
            auth_type=AUTH_WEB_SESSION,
        )

        settings = {"online_libraries": [src1.to_dict(), "invalid-entry", 123]}
        loaded = load_online_library_sources(settings)
        self.assertEqual([s.source_id for s in loaded], ["opds_1"])
        self.assertEqual(load_online_library_sources(None), [])
        self.assertEqual(load_online_library_sources({"online_libraries": "bad"}), [])

        added = upsert_online_source(loaded, src2)
        self.assertEqual([s.source_id for s in added], ["opds_1", "litres_1"])
        self.assertIsNotNone(find_online_source_by_id(added, "litres_1"))
        self.assertIsNone(find_online_source_by_id(added, "missing"))

        renamed = LibrarySourceConfig.from_dict({**src1.to_dict(), "name": "OPDS Renamed"})
        replaced = upsert_online_source(added, renamed)
        self.assertEqual(find_online_source_by_id(replaced, "opds_1").name, "OPDS Renamed")

        synced = mark_source_synced(replaced, "litres_1", timestamp=123456.0)
        self.assertEqual(find_online_source_by_id(synced, "litres_1").last_sync_ts, 123456.0)
        self.assertEqual(find_online_source_by_id(synced, "opds_1").last_sync_ts, 0.0)

        serialized = serialize_online_library_sources(synced)
        self.assertEqual(len(serialized), 2)
        self.assertEqual(serialized[0]["name"], "OPDS Renamed")

        remaining = remove_online_source(synced, "opds_1")
        self.assertEqual([s.source_id for s in remaining], ["litres_1"])

    def test_apply_source_credentials_none_basic_and_litres_session(self) -> None:
        creds, store = _make_memory_credentials(persist_ok=True)

        opds_basic = LibrarySourceConfig(
            source_id="opds_b",
            provider_type=PROVIDER_OPDS,
            name="OPDS",
            url="https://opds.example.test",
            auth_type=AUTH_BASIC,
            username="u1",
        )
        self.assertTrue(apply_source_credentials(opds_basic, creds, "secret-token"))
        self.assertTrue(any(v == "secret-token" for v in store.values()))

        # Empty secret leaves existing credentials intact
        self.assertTrue(apply_source_credentials(opds_basic, creds, ""))
        self.assertTrue(any(v == "secret-token" for v in store.values()))

        # AUTH_NONE clears saved credentials
        opds_none = LibrarySourceConfig.from_dict({**opds_basic.to_dict(), "auth_type": AUTH_NONE})
        self.assertTrue(apply_source_credentials(opds_none, creds, None))
        self.assertEqual(store, {})

        # LitRes web session
        litres = LibrarySourceConfig(
            source_id="litres_ws",
            provider_type=PROVIDER_LITRES,
            name="LitRes",
            url="https://www.litres.ru",
            auth_type=AUTH_WEB_SESSION,
        )
        ok = apply_source_credentials(
            litres,
            creds,
            None,
            web_session={
                "sid": "sid_demo_42",
                "cookies": {"SID": "sid_demo_42"},
                "user_name": "reader",
                "extra_headers": {"app-id": "115"},
            },
        )
        self.assertTrue(ok)
        session = creds.load_session_json("litres_ws")
        self.assertEqual(session.get("sid"), "sid_demo_42")
        self.assertEqual(session.get("extra_headers"), {"app-id": "115"})

        # Cookie header fallback when keyring persistence fails returns False
        fail_creds, _ = _make_memory_credentials(persist_ok=False)
        self.assertFalse(apply_source_credentials(litres, fail_creds, "SID=mem_only_sid"))

    def test_book_formatting_status_and_selection_summary(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            fp = os.path.join(tmp, "sample_book.fb2")
            with open(fp, "w", encoding="utf-8") as f:
                f.write("<FictionBook/>")

            downloaded = RemoteBook(
                source_id="s1",
                remote_id="b1",
                title="  First Book  ",
                authors=["Ivanov Ivan"],
                series="  Space Cycle ",
                series_index="2",
                genres=["sf"],
                lang="RU",
                annotation="  Intro ",
                media_type=MEDIA_TYPE_TEXT,
                available_formats=["fb2", "epub", "mobi", "pdf", "txt"],
                local_path=fp,
                local_format="fb2",
            )
            cloud = RemoteBook(
                source_id="s1",
                remote_id="b2",
                title="Cloud Book",
                authors=["Petrov Petr"],
                series="",
                series_index="5",
                media_type=MEDIA_TYPE_TEXT,
                available_formats=["epub"],
            )
            drm = RemoteBook(
                source_id="s1",
                remote_id="b3",
                title="DRM Book",
                media_type=MEDIA_TYPE_TEXT,
                is_drm_only=True,
            )
            audio = RemoteBook(source_id="s1", remote_id="b4", title="Audio", media_type=MEDIA_TYPE_AUDIO)
            comic = RemoteBook(source_id="s1", remote_id="b5", title="Comic", media_type=MEDIA_TYPE_COMIC)
            missing_local = RemoteBook(
                source_id="s1",
                remote_id="b6",
                title="Missing File",
                media_type=MEDIA_TYPE_TEXT,
                local_path=os.path.join(tmp, "gone.fb2"),
                local_format="",
            )

            self.assertEqual(format_book_series(downloaded), "Space Cycle #2")
            self.assertEqual(format_book_series(cloud), "#5")
            self.assertEqual(format_book_formats(downloaded), "FB2, EPUB, MOBI, PDF +1")

            self.assertEqual(describe_book_status(downloaded), ("online_lib.status_downloaded", {}))
            self.assertEqual(describe_book_status(cloud), ("online_lib.status_cloud", {}))
            self.assertEqual(describe_book_status(drm), ("online_lib.status_drm", {}))
            self.assertEqual(describe_book_status(audio), ("online_lib.status_audio_skipped", {}))
            self.assertEqual(describe_book_status(comic), ("online_lib.status_comic_skipped", {}))
            self.assertEqual(
                describe_book_status(missing_local, file_exists=lambda _p: True),
                ("online_lib.status_downloaded", {}),
            )

            self.assertTrue(is_book_downloadable(cloud))
            self.assertFalse(is_book_downloadable(downloaded))
            self.assertFalse(is_book_downloadable(drm))
            self.assertFalse(is_book_downloadable(audio))
            self.assertTrue(is_book_ready_local(downloaded))
            self.assertFalse(is_book_ready_local(missing_local))

            entry = build_online_import_entry(downloaded)
            self.assertEqual(entry["path"], fp)
            self.assertEqual(entry["display_name"], "sample_book.fb2")
            self.assertEqual(entry["library_meta"]["title"], "First Book")
            self.assertEqual(entry["library_meta"]["series"], "Space Cycle")
            self.assertEqual(entry["library_meta"]["num"], "2")
            self.assertEqual(entry["library_meta"]["lang"], "ru")

            summary = summarize_selected_books([downloaded, cloud, drm, audio, missing_local])
            self.assertEqual([b.remote_id for b in summary.downloadable], ["b2"])
            self.assertEqual([b.remote_id for b in summary.downloaded], ["b1"])
            self.assertEqual(len(summary.import_entries), 1)

    def test_describe_download_summary(self) -> None:
        cancelled = describe_download_summary(SimpleNamespace(downloaded=2, cancelled=3, failed=0, skipped=0, tasks=()))
        self.assertEqual(cancelled.kind, "info")
        self.assertEqual(cancelled.i18n_key, "online_lib.toast_dl_cancelled")
        self.assertEqual(cancelled.params, {"downloaded": 2, "cancelled": 3})

        partial = describe_download_summary(
            SimpleNamespace(
                downloaded=1,
                cancelled=0,
                failed=2,
                skipped=0,
                tasks=(SimpleNamespace(status="failed", error="HTTP 500"),),
            )
        )
        self.assertEqual(partial.kind, "warning")
        self.assertEqual(partial.i18n_key, "online_lib.toast_dl_partial")
        self.assertEqual(partial.suffix, " (HTTP 500)")

        ok = describe_download_summary(SimpleNamespace(downloaded=4, cancelled=0, failed=0, skipped=1, tasks=()))
        self.assertEqual(ok.kind, "success")
        self.assertEqual(ok.i18n_key, "online_lib.toast_dl_done")
        self.assertEqual(ok.params, {"downloaded": 4, "skipped": 1})


    def test_web_url_resolution_undownloaded_filter_and_html_export(self) -> None:
        import json

        litres_src = LibrarySourceConfig(
            source_id="litres_1",
            provider_type=PROVIDER_LITRES,
            name="Литрес",
            url="https://litres.example.test",
        )
        at_src = LibrarySourceConfig(
            source_id="at_1",
            provider_type=PROVIDER_AUTHOR_TODAY,
            name="Author.Today",
            url="https://at.example.test",
        )
        opds_src = LibrarySourceConfig(
            source_id="opds_1",
            provider_type=PROVIDER_OPDS,
            name="OPDS",
            url="https://opds.example.test/catalog",
        )

        b_litres = RemoteBook(
            source_id="litres_1",
            remote_id="12345",
            title="Книга <Литрес>",
            authors=("Иван & Co",),
            extra_json=json.dumps({"download_allowed": False, "download_error_code": "only_online"}),
            is_drm_only=True,
        )
        b_at = RemoteBook(
            source_id="at_1",
            remote_id="54321",
            title="Книга AT",
            authors=("Автор AT",),
        )
        b_opds = RemoteBook(
            source_id="opds_1",
            remote_id="opds-9",
            title="OPDS Book",
            extra_json=json.dumps({"book_url": "https://opds.example.test/book/9"}),
        )
        b_unsafe = RemoteBook(
            source_id="opds_1",
            remote_id="opds-bad",
            title="Unsafe Link",
            extra_json=json.dumps({"book_url": "ftp://unsafe.example.test/book"}),
        )
        b_audio = RemoteBook(
            source_id="litres_1",
            remote_id="999",
            title="Audio",
            media_type=MEDIA_TYPE_AUDIO,
        )

        litres_url = get_book_web_url(b_litres, litres_src)
        self.assertTrue(litres_url.endswith("/book/12345/"))
        self.assertTrue(get_book_web_url(b_at, at_src).endswith("/work/54321"))
        self.assertEqual(get_book_web_url(b_opds, opds_src), "https://opds.example.test/book/9")
        self.assertEqual(get_book_web_url(b_unsafe, opds_src), "")
        self.assertEqual(describe_book_status(b_litres), ("online_lib.status_dl_read_only", {}))

        with tempfile.TemporaryDirectory() as tmp:
            local_fp = os.path.join(tmp, "ready.fb2")
            with open(local_fp, "w", encoding="utf-8") as f:
                f.write("<FictionBook/>")
            b_local = RemoteBook(
                source_id="litres_1",
                remote_id="777",
                title="Already Downloaded",
                local_path=local_fp,
                local_format="fb2",
            )
            undownloaded = filter_undownloaded_books([b_local, b_litres, b_audio])
            self.assertEqual([b.remote_id for b in undownloaded], ["12345"])

        html_doc = render_undownloaded_books_html(
            [b_litres, b_unsafe],
            source=litres_src,
            status_resolver=lambda b: describe_book_status(b)[0],
            title="Export <Title>",
            col_labels=("#", "Title", "Authors", "Series", "Status", "Link"),
            link_label="Open",
            lang="en",
        )
        self.assertIn("<!DOCTYPE html>", html_doc)
        self.assertIn("Export &lt;Title&gt;", html_doc)
        self.assertIn("Книга &lt;Литрес&gt;", html_doc)
        self.assertIn("Иван &amp; Co", html_doc)
        self.assertIn(litres_url, html_doc)
        self.assertNotIn("ftp://unsafe.example.test", html_doc)

    def test_multi_format_badges_tooltip_import_and_downloadable(self) -> None:
        import json

        from core.online_libraries import DEFAULT_FORMAT_PRIORITY, build_format_priority

        with tempfile.TemporaryDirectory() as tmp:
            fb2_path = os.path.join(tmp, "book.fb2.zip")
            fb3_path = os.path.join(tmp, "book.fb3")
            with open(fb2_path, "wb") as f:
                f.write(b"fb2-data-123456")
            with open(fb3_path, "wb") as f:
                f.write(b"fb3-data-1234567890")

            extra = {
                "local_files": {
                    "fb2.zip": {"path": fb2_path, "size": 15},
                    "fb3": {"path": fb3_path, "size": 19},
                }
            }
            book_two = RemoteBook(
                source_id="litres_1",
                remote_id="m1",
                title="Multi Book",
                authors=("Author",),
                available_formats=("fb2", "fb2.zip", "fb3", "epub", "mobi", "pdf", "txt"),
                local_path=fb2_path,
                local_format="fb2.zip",
                extra_json=json.dumps(extra),
            )

            # Badges: downloaded first (solid), cloud-only after (deduplicated against fb2.zip), +N overflow
            badges, overflow = build_book_format_badges(book_two, max_items=4)
            self.assertEqual(
                badges,
                [("FB2.ZIP", True), ("FB3", True), ("EPUB", False), ("MOBI", False)],
            )
            self.assertEqual(overflow, 2)

            # Tooltip lists downloaded copies and cloud-only formats
            tip = describe_book_formats_tooltip(book_two, tr_fn=lambda k, **_kw: k)
            self.assertIn("online_lib.formats_tooltip_downloaded", tip)
            self.assertIn("FB2.ZIP", tip)
            self.assertIn("FB3", tip)
            self.assertIn("online_lib.formats_tooltip_cloud", tip)
            self.assertIn("EPUB", tip)

            # Downloadable check with Auto vs strict preferred format
            book_only_fb2 = RemoteBook(
                source_id="litres_1",
                remote_id="m2",
                title="Only FB2",
                available_formats=("fb2.zip", "fb3", "epub"),
                local_path=fb2_path,
                local_format="fb2.zip",
                extra_json=json.dumps({"local_files": {"fb2.zip": {"path": fb2_path, "size": 15}}}),
            )
            self.assertFalse(is_book_downloadable(book_only_fb2, preferred_formats=DEFAULT_FORMAT_PRIORITY))
            self.assertFalse(is_book_downloadable(book_only_fb2, preferred_formats=build_format_priority("fb2")))
            self.assertTrue(is_book_downloadable(book_only_fb2, preferred_formats=build_format_priority("fb3")))
            self.assertFalse(is_book_downloadable(book_two, preferred_formats=build_format_priority("fb3")))
            self.assertTrue(is_book_downloadable(book_two, preferred_formats=build_format_priority("epub")))

            # Import entry picks preferred format or explicit format
            entry_fb3 = build_online_import_entry(book_two, preferred_formats=build_format_priority("fb3"))
            self.assertEqual(entry_fb3["path"], fb3_path)
            self.assertEqual(entry_fb3["display_name"], "book.fb3")
            entry_explicit = build_online_import_entry(book_two, explicit_format="fb2.zip")
            self.assertEqual(entry_explicit["path"], fb2_path)
            self.assertEqual(entry_explicit["display_name"], "book.fb2.zip")

            summary = summarize_selected_books(
                [book_only_fb2, book_two],
                preferred_formats=build_format_priority("fb3"),
            )
            self.assertEqual([b.remote_id for b in summary.downloadable], ["m2"])
            self.assertEqual([b.remote_id for b in summary.downloaded], ["m2", "m1"])
            self.assertEqual([e["path"] for e in summary.import_entries], [fb2_path, fb3_path])

            # Details HTML includes both downloaded formats and cloud formats
            html_out = build_online_book_details_html(book_two, {}, tr_fn=lambda k, **_kw: k)
            self.assertIn("online_lib.detail_downloaded_formats", html_out)
            self.assertIn("online_lib.detail_cloud_formats", html_out)
            self.assertIn("book.fb2.zip", html_out)
            self.assertIn("book.fb3", html_out)


if __name__ == "__main__":
    unittest.main()
