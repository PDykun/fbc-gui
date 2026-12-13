import io
import unittest
import urllib.parse
from unittest.mock import patch

from core.fb2_processor import HAS_PIL
from core.metadata_lookup import (
    BookMetadataCandidate,
    FantLabProvider,
    GoogleBooksProvider,
    LitResProvider,
    OpdsProvider,
    OpenLibraryProvider,
    _https_url,
    _safe_parse_xml,
    build_providers,
    clean_annotation_text,
    download_cover_image,
    fetch_candidate_covers,
    map_external_genres_to_fb2,
    normalize_lang_code,
    score_candidate,
    search_book_metadata,
    split_author_name,
)


def _make_png_bytes(width=120, height=180, color=(30, 80, 140)):
    if HAS_PIL:
        from PIL import Image
        buf = io.BytesIO()
        Image.new("RGB", (width, height), color=color).save(buf, format="PNG")
        return buf.getvalue()
    return b"\x89PNG\r\n\x1a\n" + (b"\x00" * 200)


class TestMetadataLookup(unittest.TestCase):
    def test_text_author_lang_and_genre_helpers(self):
        cleaned = clean_annotation_text("<p>Первый [b]абзац[/b] &amp; тест.</p><p>Второй<br/>ряд [url=x]ссылка[/url].</p>")
        self.assertEqual(cleaned, "Первый абзац & тест.\n\nВторой\nряд ссылка.")

        self.assertEqual(split_author_name("Толстой, Лев Николаевич"), ("Лев", "Николаевич", "Толстой"))
        self.assertEqual(split_author_name("Толстой Лев Николаевич"), ("Лев", "Николаевич", "Толстой"))
        self.assertEqual(split_author_name("Лев Николаевич Толстой"), ("Лев", "Николаевич", "Толстой"))
        self.assertEqual(split_author_name("Frank Herbert"), ("Frank", "", "Herbert"))

        self.assertEqual(normalize_lang_code("rus"), "ru")
        self.assertEqual(normalize_lang_code("ru-RU"), "ru")
        self.assertEqual(normalize_lang_code("eng"), "en")
        self.assertEqual(normalize_lang_code("deu"), "de")

        genres = map_external_genres_to_fb2(["Космическая фантастика", "Киберпанк", "sf_fantasy", "Space Opera"])
        self.assertEqual(genres, ["sf_space", "sf_cyberpunk", "sf_fantasy"])

    def test_fantlab_provider_parses_search_and_extended_details(self):
        search_payload = {
            "matches": [
                {"work_id": 42, "rusname": "Пикник на обочине", "autor_rusname": "Аркадий Стругацкий, Борис Стругацкий", "year": 1972}
            ]
        }
        details_payload = {
            "work_name": "Пикник на обочине",
            "authors": [{"name": "Аркадий Стругацкий"}],
            "work_description": "[b]Знаменитая[/b] повесть о Зоне.",
            "work_year": 1972,
            "parents": {"cycles": [[{"work_name": "Мир Полудня"}]]},
            "classificatory": {"genre_group": [{"genre": [{"label": "Научная фантастика"}]}]},
            "image": "/images/editions/orig/1001",
            "editions_blocks": {
                "paper": {"list": [{"edition_id": 777, "isbn": "978-5-17-090641-3", "creators": "АСТ", "lang_code": "rus"}]}
            },
            "translations": [{"translators": [{"name": "Анна Смирнова"}]}],
        }

        def _fake_json(url, timeout=8.0, headers=None, max_bytes=0):
            if "search-works" in url:
                return search_payload
            return details_payload

        with patch("core.metadata_lookup._http_get_json", side_effect=_fake_json):
            res = FantLabProvider().search(title="Пикник на обочине", author="Стругацкий")

        self.assertEqual(len(res), 1)
        c = res[0]
        self.assertEqual(c.provider, "fantlab")
        self.assertEqual(c.title, "Пикник на обочине")
        self.assertEqual(c.last, "Стругацкий")
        self.assertEqual(c.series, "Мир Полудня")
        self.assertEqual(c.isbn, "978-5-17-090641-3")
        self.assertEqual(c.publisher, "АСТ")
        self.assertEqual(c.genres, ["sf"])
        self.assertEqual(c.annotation, "Знаменитая повесть о Зоне.")
        self.assertEqual(c.translator_last, "Смирнова")
        self.assertEqual(len(c.cover_urls), 2)

    def test_litres_provider_parses_storefront_payload(self):
        payload = {
            "payload": {
                "data": [
                    {
                        "instance": {
                            "id": 9001,
                            "title": "Дюна",
                            "url": "/book/frenk-gerbert/dyuna/",
                            "persons": [
                                {"role": "author", "full_name": "Фрэнк Герберт"},
                                {"role": "translator", "full_name": "Павел Вязников"},
                            ],
                            "series": [{"name": "Хроники Дюны", "art_order": 1}],
                            "genres": [{"name": "Космическая фантастика"}],
                            "cover_url": "/pub/c/cover/9001.jpg",
                            "publisher": {"name": "АСТ"},
                            "isbn": "978-5-17-090641-3",
                            "annotation": "<p>Песчаная планета Арракис.</p>",
                            "language_code": "ru",
                            "year": 2020,
                        }
                    }
                ]
            }
        }
        with patch("core.metadata_lookup._http_get_json", return_value=payload):
            res = LitResProvider().search(title="Дюна", author="Герберт")

        self.assertEqual(len(res), 1)
        c = res[0]
        self.assertEqual(c.provider, "litres")
        self.assertEqual(c.title, "Дюна")
        self.assertEqual(c.last, "Герберт")
        self.assertEqual(c.series, "Хроники Дюны")
        self.assertEqual(c.num, "1")
        self.assertEqual(c.translator_last, "Вязников")
        self.assertEqual(c.genres, ["sf_space"])
        self.assertEqual(c.annotation, "Песчаная планета Арракис.")
        self.assertTrue(c.cover_urls[0].startswith("https://"))

    def test_openlibrary_and_googlebooks_providers(self):
        ol_payload = {
            "docs": [
                {
                    "key": "/works/OL1W",
                    "title": "Dune",
                    "author_name": ["Frank Herbert"],
                    "isbn": ["9780441172719"],
                    "publisher": ["Ace Books"],
                    "first_publish_year": 1965,
                    "language": ["eng"],
                    "cover_i": 12345,
                    "subject": ["Science fiction", "Space opera"],
                }
            ]
        }
        with patch("core.metadata_lookup._http_get_json", return_value=ol_payload):
            ol_res = OpenLibraryProvider().search(isbn="978-0-441-17271-9")

        self.assertEqual(len(ol_res), 1)
        self.assertEqual(ol_res[0].lang, "en")
        self.assertEqual(ol_res[0].publisher, "Ace Books")
        self.assertIn("default=false", ol_res[0].cover_urls[0])

        # Google Books без ключа не выполняет сетевых запросов
        with patch("core.metadata_lookup._http_get_json") as mock_get:
            self.assertEqual(GoogleBooksProvider(api_key="").search(title="Dune"), [])
            mock_get.assert_not_called()

        # Google Books с ключом использует plain q= и переводит imageLinks на https
        http_thumb = urllib.parse.urlunsplit(("http", "books.google.com", "/books/content", "id=gb1", ""))
        gb_payload = {
            "items": [
                {
                    "id": "gb1",
                    "volumeInfo": {
                        "title": "Dune",
                        "authors": ["Frank Herbert"],
                        "publisher": "Ace",
                        "publishedDate": "1990-09-01",
                        "description": "Desert planet epic.",
                        "language": "en",
                        "categories": ["Science Fiction"],
                        "industryIdentifiers": [{"type": "ISBN_13", "identifier": "9780441172719"}],
                        "imageLinks": {"thumbnail": http_thumb},
                    },
                }
            ]
        }
        with patch("core.metadata_lookup._http_get_json", return_value=gb_payload) as mock_gb:
            gb_res = GoogleBooksProvider(api_key="TEST_KEY").search(title="Dune", author="Herbert")
            called_url = mock_gb.call_args[0][0]
            called_headers = mock_gb.call_args[1].get("headers") or {}
            self.assertNotIn("key=", called_url)
            self.assertEqual(called_headers.get("X-Goog-Api-Key"), "TEST_KEY")
            self.assertNotIn("intitle", called_url)
            self.assertNotIn("inauthor", called_url)

        self.assertEqual(len(gb_res), 1)
        self.assertTrue(gb_res[0].cover_urls[0].startswith("https://"))

    def test_search_book_metadata_isolates_errors_and_ranks_by_isbn_and_similarity(self):
        good_cand = BookMetadataCandidate(
            provider="fantlab",
            title="Война и мир",
            first="Лев",
            last="Толстой",
            isbn="978-5-17-090641-3",
            cover_urls=[_https_url("fantlab.ru", "/images/editions/big/1")],
        )
        weak_cand = BookMetadataCandidate(
            provider="openlibrary",
            title="Completely Unrelated Title",
            last="Other",
            isbn="",
        )

        with patch.object(FantLabProvider, "search", return_value=[good_cand]), \
             patch.object(LitResProvider, "search", side_effect=RuntimeError("HTTP 503")), \
             patch.object(OpenLibraryProvider, "search", return_value=[weak_cand]):
            res = search_book_metadata(
                title="Война и мир",
                author="Толстой",
                isbn="978-5-17-090641-3",
                enabled_providers=("fantlab", "litres", "openlibrary"),
            )

        self.assertIn("litres", res.errors)
        self.assertEqual(len(res.candidates), 1)
        self.assertEqual(res.candidates[0].provider, "fantlab")
        self.assertGreater(res.candidates[0].score, 0.85)
        self.assertLess(score_candidate(weak_cand, query_title="Война и мир", query_author="Толстой"), 0.25)
        self.assertEqual([p.provider_id for p in build_providers(google_books_api_key="")], ["fantlab", "litres", "openlibrary"])

    def test_download_and_deduplicate_covers(self):
        png_a = _make_png_bytes(120, 180, color=(20, 40, 80))
        png_b = _make_png_bytes(140, 210, color=(90, 20, 40))

        u1 = _https_url("fantlab.ru", "/images/editions/big/10")
        u2 = _https_url("www.litres.ru", "/pub/c/cover/10.jpg")
        u3 = _https_url("covers.openlibrary.org", "/b/id/99-L.jpg")

        cands = [
            BookMetadataCandidate(provider="fantlab", cover_urls=[u1]),
            BookMetadataCandidate(provider="litres", cover_urls=[u2]),
            BookMetadataCandidate(provider="openlibrary", cover_urls=[u3]),
        ]

        mapping = {u1: png_a, u2: png_a, u3: png_b}

        def _fake_bytes(url, timeout=10.0, headers=None, max_bytes=0, require_https=True, allow_private_ips=False):
            return mapping[url]

        with patch("core.metadata_lookup._http_get_bytes", side_effect=_fake_bytes):
            covers = fetch_candidate_covers(cands, max_covers=5)

        self.assertEqual(len(covers), 2)
        self.assertEqual(covers[0]["provider"], "fantlab")
        self.assertEqual(covers[1]["provider"], "openlibrary")

        tiny = _make_png_bytes(1, 1)
        with patch("core.metadata_lookup._http_get_bytes", return_value=tiny):
            with self.assertRaises(ValueError):
                download_cover_image(u1)

    def test_lookup_and_cover_workers_run_and_cancel(self):
        from core.metadata_lookup import LookupResult
        from core.workers import CoverFetchWorker, MetadataLookupWorker

        fake_cand = BookMetadataCandidate(provider="fantlab", title="Дюна", last="Герберт")
        fake_res = LookupResult(candidates=[fake_cand], errors={})
        captured_lookup = []

        w_lookup = MetadataLookupWorker(
            title="Дюна",
            author="Герберт",
            enabled_providers=["fantlab"],
        )
        w_lookup.finished_lookup.connect(captured_lookup.append)
        with patch("core.metadata_lookup.search_book_metadata", return_value=fake_res) as mock_search:
            w_lookup.run()
            self.assertTrue(mock_search.called)
        self.assertEqual(len(captured_lookup), 1)
        self.assertEqual(captured_lookup[0].candidates[0].title, "Дюна")

        captured_covers = []
        w_cov = CoverFetchWorker([fake_cand], max_covers=4)
        w_cov.cancel()
        self.assertTrue(w_cov._cancel_event.is_set())
        w_cov.finished_covers.connect(captured_covers.append)
        with patch("core.metadata_lookup.fetch_candidate_covers", return_value=[]) as mock_cov:
            w_cov.run()
            self.assertTrue(mock_cov.called)
        self.assertEqual(captured_covers, [[]])

    def test_metadata_lookup_dialog_selection_presets_and_updates(self):
        import os
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PyQt6.QtWidgets import QApplication

        from core.metadata_lookup import LookupResult
        from ui.dialogs import MetadataLookupDialog

        _app = QApplication.instance() or QApplication([])
        cur_meta = {
            "title": "Дюна",
            "last": "Герберт",
            "first": "",
            "mid": "",
            "series": "",
            "num": "",
            "genres": [],
            "lang": "",
            "annotation": "",
            "translator_first": "",
            "translator_last": "",
            "translator_middle": "",
            "publisher": "",
            "isbn": "",
        }
        cand = BookMetadataCandidate(
            provider="fantlab",
            title="Дюна (новое издание)",
            first="Фрэнк",
            last="Герберт",
            series="Хроники Дюны",
            num="1",
            genres=["sf_space"],
            lang="ru",
            annotation="Эпический роман о планете Арракис.",
            translator_first="Павел",
            translator_last="Вязников",
            publisher="АСТ",
            isbn="978-5-17-090641-3",
            year="2020",
            score=0.95,
        )

        with patch.object(MetadataLookupDialog, "_start_search", lambda self: None):
            dlg = MetadataLookupDialog(
                None,
                cur_meta,
                app_settings={"metadata_providers": ["fantlab"], "google_books_api_key": "", "opds_url": ""},
            )
            self.assertFalse(dlg._prov_checks["googlebooks"].isEnabled())
            self.assertFalse(dlg._prov_checks["opds"].isEnabled())

            with patch("core.workers.CoverFetchWorker.start", lambda self: None):
                dlg._on_lookup_finished(LookupResult(candidates=[cand], errors={}))

            # По умолчанию отмечены только пустые поля (title и last уже заполнены)
            updates_empty = dlg.get_selected_meta_updates()
            self.assertNotIn("title", updates_empty)
            self.assertNotIn("last", updates_empty)
            self.assertEqual(updates_empty["first"], "Фрэнк")
            self.assertEqual(updates_empty["series"], "Хроники Дюны")
            self.assertEqual(updates_empty["isbn"], "978-5-17-090641-3")
            self.assertEqual(updates_empty["translator_last"], "Вязников")

            # Пресет «Все найденные» отмечает и уже заполненные поля
            dlg._apply_selection_preset("all")
            updates_all = dlg.get_selected_meta_updates()
            self.assertEqual(updates_all["title"], "Дюна (новое издание)")
            self.assertEqual(updates_all["last"], "Герберт")

            # Пресет «Только обложка» снимает все текстовые поля
            dlg._apply_selection_preset("none")
            self.assertEqual(dlg.get_selected_meta_updates(), {})

            # Выбор обложки из галереи
            png_bytes = _make_png_bytes(120, 180)
            dlg._on_covers_loaded([{"provider": "fantlab", "bytes": png_bytes, "mime": "image/png", "width": 120, "height": 180}])
            self.assertIsNone(dlg.get_selected_cover())
            dlg._select_cover(0)
            cov = dlg.get_selected_cover()
            self.assertIsNotNone(cov)
            self.assertGreater(len(cov[0]), 0)
            dlg.close()

    def test_opds_provider_opensearch_parsing_auth_and_xxe(self):
        root_url = urllib.parse.urlunsplit(("http", "nas.local:8083", "/opds", "", ""))
        os_url = urllib.parse.urlunsplit(("http", "nas.local:8083", "/opds-opensearch.xml", "", ""))
        search_tpl = urllib.parse.urlunsplit(
            ("http", "nas.local:8083", "/opds/search", "searchTerm={searchTerms}&searchType=books", "")
        )
        cover_rel = "/covers/42.png"
        cover_abs = urllib.parse.urlunsplit(("http", "nas.local:8083", cover_rel, "", ""))
        rel_img = urllib.parse.urlunsplit(("http", "opds-spec.org", "/image", "", ""))
        rel_acq = urllib.parse.urlunsplit(("http", "opds-spec.org", "/acquisition", "", ""))

        root_feed = (
            '<?xml version="1.0" encoding="utf-8"?>'
            '<feed>'
            f'<link rel="search" type="application/opensearchdescription+xml" href="{os_url}"/>'
            '</feed>'
        ).encode()
        opensearch_xml = (
            '<?xml version="1.0" encoding="utf-8"?>'
            '<OpenSearchDescription>'
            f'<Url type="application/atom+xml" template="{search_tpl.replace("&", "&amp;")}"/>'
            '</OpenSearchDescription>'
        ).encode()
        search_feed = (
            '<?xml version="1.0" encoding="utf-8"?>'
            '<feed>'
            '<entry><title>Навигация</title><id>nav:1</id></entry>'
            '<entry>'
            '<id>tag:book:42</id>'
            '<title>Пикник на обочине</title>'
            '<author><name>Аркадий Стругацкий</name></author>'
            '<category term="sf" label="Научная фантастика"/>'
            '<language>ru</language>'
            '<publisher>АСТ</publisher>'
            '<issued>1972</issued>'
            '<identifier>urn:isbn:978-5-17-090641-3</identifier>'
            '<content type="html">&lt;p&gt;Повесть о Зоне.&lt;/p&gt;</content>'
            f'<link rel="{rel_img}" type="image/png" href="{cover_rel}"/>'
            f'<link rel="{rel_acq}" type="application/fb2+zip" href="/b/42/fb2"/>'
            '</entry>'
            '</feed>'
        ).encode()

        seen_headers = {}

        def _fake_bytes(url, timeout=8.0, headers=None, max_bytes=0, require_https=True, allow_private_ips=False):
            seen_headers[url] = dict(headers or {})
            if url == root_url:
                return root_feed
            if url == os_url:
                return opensearch_xml
            if "/opds/search" in url:
                return search_feed
            if url == cover_abs:
                return _make_png_bytes(120, 180)
            raise AssertionError(f"Unexpected URL: {url}")

        with patch("core.metadata_lookup._http_get_bytes", side_effect=_fake_bytes):
            prov = OpdsProvider(opds_url=root_url, username="alice", password="secret")
            items = prov.search(title="Пикник", author="Стругацкий")
            self.assertEqual(len(items), 1)
            c = items[0]
            self.assertEqual(c.provider, "opds")
            self.assertEqual(c.title, "Пикник на обочине")
            self.assertEqual(c.last, "Стругацкий")
            self.assertEqual(c.genres, ["sf"])
            self.assertEqual(c.lang, "ru")
            self.assertEqual(c.publisher, "АСТ")
            self.assertEqual(c.year, "1972")
            self.assertEqual(c.isbn, "978-5-17-090641-3")
            self.assertEqual(c.annotation, "Повесть о Зоне.")
            self.assertEqual(c.cover_urls, [cover_abs])
            self.assertIn("Authorization", seen_headers[root_url])

            covers = fetch_candidate_covers(
                items,
                max_covers=4,
                opds_url=root_url,
                opds_username="alice",
                opds_password="secret",
            )
            self.assertEqual(len(covers), 1)
            self.assertEqual(covers[0]["provider"], "opds")
            self.assertIn("Authorization", seen_headers[cover_abs])

        # Защита от XXE / DOCTYPE
        with self.assertRaises(ValueError):
            _safe_parse_xml(b'<!DOCTYPE foo [<!ENTITY xxe SYSTEM "file:///etc/passwd">]><feed/>')

        # build_providers включает opds только при валидном HTTP/HTTPS URL
        self.assertEqual(
            [p.provider_id for p in build_providers(enabled_providers=("opds",), opds_url="file:///etc/passwd")],
            [],
        )
        self.assertEqual(
            [p.provider_id for p in build_providers(enabled_providers=("opds",), opds_url=root_url)],
            ["opds"],
        )

    def test_converter_cover_panel_has_lookup_online_button(self):
        import os
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PyQt6.QtWidgets import QApplication, QWidget

        from core.config import get_default_app_settings
        from core.i18n import LOCALE, init_locale
        from ui.pages.converter_page import build_converter_page

        locales_dir = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "locales")
        init_locale(locales_dir, locales_dir)
        LOCALE.set_language("ru")
        _app = QApplication.instance() or QApplication([])

        class _StubWin:
            def __init__(self):
                self.app_settings = get_default_app_settings()
                self._table_status_filter = "all"
            def __getattr__(self, _name):
                return lambda *a, **kw: None
            def installEventFilter(self, _obj):
                pass

        win = _StubWin()
        parent = QWidget()
        with patch("PyQt6.QtCore.QObject.installEventFilter", lambda self, obj: None):
            build_converter_page(win, parent)
        self.assertTrue(hasattr(win, "btn_lookup_online"))
        self.assertFalse(win.btn_lookup_online.isEnabled())
        self.assertGreater(len(win.btn_lookup_online.text().strip()), 0)
        parent.close()


    def test_utf16_doctype_rejected_and_secret_masking(self):
        from core.metadata_lookup import _mask_secrets_in_text

        utf16_xml = '<?xml version="1.0" encoding="utf-16"?><!DOCTYPE foo [<!ENTITY x "y">]><feed/>'.encode("utf-16")
        with self.assertRaises(ValueError):
            _safe_parse_xml(utf16_xml)

        sample_url = _https_url("api.example.org", "/v1", {"q": "x", "key": "DemoKey123"})
        masked = _mask_secrets_in_text(f"HTTP Error 403 for {sample_url} Basic sampletoken")
        self.assertNotIn("DemoKey123", masked)
        self.assertNotIn("sampletoken", masked)
        self.assertIn("key=***", masked)
        self.assertIn("Basic ***", masked)

    def test_open_raster_image_safely_blocks_decompression_bomb(self):
        from core.image_optimizer import HAS_PIL, open_raster_image_safely
        if not HAS_PIL:
            self.skipTest("Pillow not installed")
        import io

        from PIL import Image

        buf = io.BytesIO()
        Image.new("RGB", (200, 200), color=(10, 20, 30)).save(buf, format="PNG")
        raw = buf.getvalue()

        # Succeeds under normal limit
        im = open_raster_image_safely(raw, max_pixels=100_000, load=True)
        try:
            self.assertEqual(im.size, (200, 200))
        finally:
            im.close()

        # Rejects when dimensions exceed safety limit
        with self.assertRaises(ValueError):
            open_raster_image_safely(raw, max_pixels=10_000, load=True)

    def test_opds_build_search_url_rejects_unsafe_scheme_and_search_cancels_promptly(self):
        import threading
        import time

        prov = OpdsProvider(opds_url="https://example.org/opds")
        with self.assertRaises(ValueError):
            prov._build_search_url("file:///etc/passwd?q={searchTerms}", "dune")

        cancel_ev = threading.Event()
        started_ev = threading.Event()

        def _slow_search(*args, **kwargs):
            started_ev.set()
            time.sleep(3.0)
            return []

        def _fast_search(*args, **kwargs):
            started_ev.wait(timeout=1.0)
            cancel_ev.set()
            return []

        t0 = time.monotonic()
        with patch.object(FantLabProvider, "search", side_effect=_fast_search), \
             patch.object(LitResProvider, "search", side_effect=_slow_search):
            search_book_metadata(
                title="Dune",
                enabled_providers=("fantlab", "litres"),
                cancel_event=cancel_ev,
            )
        self.assertLess(time.monotonic() - t0, 1.5)

    def test_metadata_lookup_dialog_cancel_prevents_late_worker_and_detaches_running_thread(self):
        import os
        import threading
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PyQt6.QtWidgets import QApplication

        from core.metadata_lookup import LookupResult
        from core.workers import CoverFetchWorker
        from ui.dialogs import MetadataLookupDialog

        app = QApplication.instance() or QApplication([])
        cand = BookMetadataCandidate(provider="fantlab", title="Дюна", last="Герберт", score=0.9)

        # 1. Закрытие диалога отменяет отложенный автопоиск и блокирует запоздалый _on_lookup_finished
        dlg = MetadataLookupDialog(
            None,
            {"title": "Дюна", "last": "Герберт"},
            app_settings={"metadata_providers": ["fantlab"], "google_books_api_key": "", "opds_url": ""},
        )
        self.assertTrue(dlg._auto_search_timer.isActive())
        dlg.reject()
        self.assertTrue(dlg._closing)
        self.assertFalse(dlg._auto_search_timer.isActive())

        # Запоздалый сигнал finished_lookup после reject() не должен запускать CoverFetchWorker
        dlg._on_lookup_finished(LookupResult(candidates=[cand], errors={}))
        self.assertIsNone(dlg._cover_worker)
        dlg.deleteLater()
        app.processEvents()

        # 2. При активном CoverFetchWorker reject() отсоединяет поток от диалога, чтобы ~QDialog не падал с SIGABRT
        release_ev = threading.Event()
        started_ev = threading.Event()

        def _blocking_fetch(*args, **kwargs):
            started_ev.set()
            release_ev.wait(timeout=3.0)
            return []

        with patch.object(MetadataLookupDialog, "_start_search", lambda self: None), \
             patch("core.metadata_lookup.fetch_candidate_covers", side_effect=_blocking_fetch):
            dlg2 = MetadataLookupDialog(
                None,
                {"title": "Дюна", "last": "Герберт"},
                app_settings={"metadata_providers": ["fantlab"], "google_books_api_key": "", "opds_url": ""},
            )
            dlg2._on_lookup_finished(LookupResult(candidates=[cand], errors={}))
            cov_worker = dlg2._cover_worker
            self.assertIsInstance(cov_worker, CoverFetchWorker)
            self.assertTrue(started_ev.wait(timeout=2.0))

            dlg2.reject()
            self.assertIsNone(dlg2._cover_worker)
            # Поток должен быть отсоединён от диалога до уничтожения виджета
            self.assertIsNone(cov_worker.parent())
            dlg2.deleteLater()
            app.processEvents()

            release_ev.set()
            self.assertTrue(cov_worker.wait(2000))
            app.processEvents()


    def test_opds_and_cover_ssrf_blocks_private_targets_for_public_opds_and_allows_same_origin_local(self):
        import socket
        import urllib.request

        from core.metadata_lookup import _http_get_bytes
        from core.updater import _SafeRedirectHandler

        public_dns = [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (".".join(("93", "184", "216", "34")), 0))]
        loopback_v4 = ".".join(("127", "0", "0", "1"))
        private_10 = ".".join(("10", "0", "0", "1"))
        lan_host = ".".join(("192", "168", "1", "50"))
        png_bytes = _make_png_bytes(120, 180)

        class _FakeResp:
            def __init__(self, data):
                self._data = data

            def read(self, n=-1):
                return self._data[:n] if n >= 0 else self._data

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

        def _u(scheme, host, path):
            return urllib.parse.urlunsplit((scheme, host, path, "", ""))

        # 1. _http_get_bytes и download_cover_image по умолчанию блокируют private/loopback даже при require_https=False / allow_http=True
        for host in (loopback_v4, "[::1]", private_10):
            u = _u("http", host, "/cover.png")
            with self.assertRaises(ValueError, msg=u):
                _http_get_bytes(u, require_https=False)
            with self.assertRaises(ValueError, msg=u):
                download_cover_image(u, allow_http=True)

        # Явный allow_private_ips=True в download_cover_image пробрасывается в _http_get_bytes
        local_cover_url = _u("http", f"{lan_host}:8080", "/cover.png")
        with patch("core.updater.urllib.request.urlopen", return_value=_FakeResp(png_bytes)):
            raw, mime, w, h = download_cover_image(local_cover_url, allow_http=True, allow_private_ips=True)
            self.assertEqual(raw, png_bytes)
            self.assertEqual(mime, "image/png")
            self.assertEqual((w, h), (120, 180))

        # 2. Публичный OPDS: блокируются прямые обращения, обложки и редиректы на 127.0.0.1, ::1, 10.0.0.1
        public_opds = _u("https", "catalog.example.org", "/opds")
        with patch("core.updater.socket.getaddrinfo", return_value=public_dns):
            pub_prov = OpdsProvider(opds_url=public_opds)
            for host in (loopback_v4, "[::1]", private_10):
                with self.assertRaises(ValueError, msg=host):
                    pub_prov._fetch_xml(_u("http", host, "/feed"))

            # Редирект с публичного OPDS на 127.0.0.1 / ::1 / 10.0.0.1 блокируется (allow_private_ips=False)
            captured_allow = []
            orig_safe_urlopen = __import__("core.updater", fromlist=["safe_urlopen"]).safe_urlopen

            def _spy_safe_urlopen(req, **kwargs):
                captured_allow.append(kwargs.get("allow_private_ips"))
                handler = _SafeRedirectHandler(
                    require_https=kwargs.get("require_https", True),
                    allow_private_ips=kwargs.get("allow_private_ips", False),
                )
                for host in (loopback_v4, "[::1]", private_10):
                    with self.assertRaises(ValueError, msg=f"redirect->{host}"):
                        handler.redirect_request(req, None, 302, "Found", {}, _u("http", host, "/secret"))
                return _FakeResp(b"<feed/>")

            with patch("core.metadata_lookup.safe_urlopen", side_effect=_spy_safe_urlopen):
                root = pub_prov._fetch_xml(public_opds)
                self.assertEqual(root.tag, "feed")
            self.assertEqual(captured_allow, [False])
            self.assertIsNotNone(orig_safe_urlopen)

            # Обложки из публичного OPDS на 127.0.0.1, ::1, 10.0.0.1 отбрасываются и не доходят до urlopen
            evil_cand = BookMetadataCandidate(
                provider="opds",
                cover_urls=[
                    _u("http", loopback_v4, "/c1.png"),
                    _u("http", "[::1]", "/c2.png"),
                    _u("http", private_10, "/c3.png"),
                ],
            )
            with patch("core.updater.urllib.request.urlopen", side_effect=AssertionError("must not open private IP")):
                covers = fetch_candidate_covers([evil_cand], max_covers=5, opds_url=public_opds)
            self.assertEqual(covers, [])

        # 3. Локальный OPDS: same-origin разрешён, cross-origin private IP заблокирован
        local_opds = _u("http", f"{lan_host}:8080", "/opds")
        local_prov = OpdsProvider(opds_url=local_opds)
        with patch("core.updater.urllib.request.urlopen", return_value=_FakeResp(b"<feed/>")):
            root_ok = local_prov._fetch_xml(_u("http", f"{lan_host}:8080", "/opds/search?q=dune"))
            self.assertEqual(root_ok.tag, "feed")
        for host in (loopback_v4, "[::1]", private_10):
            with self.assertRaises(ValueError, msg=host):
                local_prov._fetch_xml(_u("http", host, "/opds"))

        same_origin_cover = _u("http", f"{lan_host}:8080", "/covers/1.png")
        mixed_cand = BookMetadataCandidate(
            provider="opds",
            cover_urls=[
                _u("http", loopback_v4, "/blocked1.png"),
                _u("http", "[::1]", "/blocked2.png"),
                _u("http", private_10, "/blocked3.png"),
                same_origin_cover,
            ],
        )
        requested_urls = []

        def _fake_local_urlopen(req, timeout=10, context=None):
            u = req.full_url if isinstance(req, urllib.request.Request) else str(req)
            requested_urls.append(u)
            return _FakeResp(png_bytes)

        with patch("core.updater.urllib.request.urlopen", side_effect=_fake_local_urlopen):
            local_covers = fetch_candidate_covers([mixed_cand], max_covers=5, opds_url=local_opds)
        self.assertEqual(len(local_covers), 1)
        self.assertEqual(local_covers[0]["url"], same_origin_cover)
        self.assertEqual(requested_urls, [same_origin_cover])


    def test_metadata_lookup_dialog_tables_and_cover_horizontal_scroll(self):
        import os
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PyQt6.QtCore import QEvent, QPoint, QPointF, Qt
        from PyQt6.QtGui import QWheelEvent
        from PyQt6.QtWidgets import QApplication

        from core.metadata_lookup import LookupResult
        from ui.dialogs import MetadataLookupDialog

        app = QApplication.instance() or QApplication([])
        cands = [
            BookMetadataCandidate(
                provider="openlibrary",
                title=f"Nightwing Vol. {i + 1}",
                first="Tim",
                last="Seeley",
                year=str(2016 + i),
                score=0.9 - i * 0.05,
            )
            for i in range(8)
        ]
        png_bytes = _make_png_bytes(120, 180)
        covers = [
            {"provider": "openlibrary", "bytes": png_bytes, "mime": "image/png", "width": 120, "height": 180}
            for _ in range(12)
        ]

        with patch.object(MetadataLookupDialog, "_start_search", lambda self: None):
            dlg = MetadataLookupDialog(
                None,
                {"title": "Nightwing vol.4"},
                app_settings={"metadata_providers": ["openlibrary"], "google_books_api_key": "", "opds_url": ""},
            )
            dlg.show()
            app.processEvents()

            with patch("core.workers.CoverFetchWorker.start", lambda self: None):
                dlg._on_lookup_finished(LookupResult(candidates=cands, errors={}))
            dlg._on_covers_loaded(covers)
            for _ in range(3):
                app.processEvents()

            # Обе таблицы должны иметь достаточную высоту и не схлопываться
            self.assertGreaterEqual(dlg.candidates_table.height(), 120)
            self.assertGreaterEqual(dlg.compare_table.height(), 160)

            # Галерея обложек при 10 карточках прокручивается горизонтально кнопками и вертикальным колесом
            self.assertGreater(dlg._covers_container.width(), dlg.covers_scroll.viewport().width())
            hbar = dlg.covers_scroll.horizontalScrollBar()
            self.assertGreater(hbar.maximum(), 0)
            self.assertTrue(dlg.btn_covers_prev.isVisible())
            self.assertTrue(dlg.btn_covers_next.isVisible())
            self.assertFalse(dlg.btn_covers_prev.isEnabled())
            self.assertTrue(dlg.btn_covers_next.isEnabled())

            dlg.btn_covers_next.click()
            app.processEvents()
            self.assertGreater(hbar.value(), 0)
            self.assertTrue(dlg.btn_covers_prev.isEnabled())

            pos_after_btn = hbar.value()
            wheel_ev = QWheelEvent(
                QPointF(20, 20),
                QPointF(20, 20),
                QPoint(0, 0),
                QPoint(0, -120),
                Qt.MouseButton.NoButton,
                Qt.KeyboardModifier.NoModifier,
                Qt.ScrollPhase.NoScrollPhase,
                False,
            )
            QApplication.sendEvent(dlg.covers_scroll.viewport(), wheel_ev)
            app.processEvents()
            self.assertGreater(hbar.value(), pos_after_btn)

            dlg.close()
            dlg.deleteLater()
            app.processEvents()
            app.sendPostedEvents(None, QEvent.Type.DeferredDelete)


    def test_parse_comic_query_and_comic_scoring(self):
        from core.metadata_lookup import parse_comic_query

        self.assertEqual(parse_comic_query("Nightwing vol.4"), ("Nightwing", "4", ""))
        self.assertEqual(parse_comic_query("Berserk v03 (2004)"), ("Berserk", "3", "2004"))
        self.assertEqual(parse_comic_query("Batman #042 [2016]"), ("Batman", "42", "2016"))
        self.assertEqual(parse_comic_query("One Piece Том 12"), ("One Piece", "12", ""))
        self.assertEqual(parse_comic_query("Ignored Title", series="Sandman", num="07"), ("Sandman", "7", ""))

        c_exact = BookMetadataCandidate(provider="mangadex", title="Berserk (Vol. 3)", series="Berserk", num="3")
        c_other = BookMetadataCandidate(provider="mangadex", title="Berserk (Vol. 9)", series="Berserk", num="9")
        self.assertGreater(
            score_candidate(c_exact, query_title="Berserk v03"),
            score_candidate(c_other, query_title="Berserk v03"),
        )

    def test_mangadex_and_anilist_providers_and_comic_cover_aspect(self):
        import os
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PyQt6.QtCore import QEvent
        from PyQt6.QtWidgets import QApplication

        from core.metadata_lookup import (
            AniListProvider,
            MangaDexProvider,
            fit_cover_bytes_to_target,
        )
        from ui.dialogs import MetadataLookupDialog

        md_search_payload = {
            "data": [
                {
                    "id": "md-100",
                    "attributes": {
                        "title": {"en": "Berserk"},
                        "altTitles": [{"ru": "Берсерк"}],
                        "description": {"ru": "Тёмное фэнтези о Гатсе.", "en": "Dark fantasy."},
                        "originalLanguage": "ja",
                        "year": 1989,
                        "tags": [{"attributes": {"name": {"en": "Fantasy"}}}],
                    },
                    "relationships": [
                        {"type": "author", "attributes": {"name": "Kentaro Miura"}},
                        {"type": "cover_art", "attributes": {"fileName": "main.jpg"}},
                    ],
                }
            ]
        }
        md_covers_payload = {
            "data": [
                {"attributes": {"volume": "1", "fileName": "vol1.jpg"}},
                {"attributes": {"volume": "3", "fileName": "vol3.jpg"}},
            ]
        }

        def _fake_md_get(url, timeout=8.0, headers=None, max_bytes=0):
            if "/cover" in url:
                return md_covers_payload
            return md_search_payload

        with patch("core.metadata_lookup._http_get_json", side_effect=_fake_md_get):
            md_res = MangaDexProvider().search(title="Berserk v03")

        self.assertEqual(len(md_res), 1)
        mc = md_res[0]
        self.assertEqual(mc.provider, "mangadex")
        self.assertEqual(mc.series, "Берсерк")
        self.assertEqual(mc.num, "3")
        self.assertEqual(mc.last, "Miura")
        self.assertEqual(mc.manga, "YesAndRightToLeft")
        self.assertEqual(mc.year, "1989")
        self.assertIn("vol3.jpg", mc.cover_urls[0])

        al_payload = {
            "data": {
                "Page": {
                    "media": [
                        {
                            "id": 30002,
                            "siteUrl": _https_url("anilist.co", "/manga/30002"),
                            "title": {"english": "Berserk", "romaji": "Berserk", "native": "ベルセルク"},
                            "description": "Guts battles apostles.",
                            "startDate": {"year": 1989},
                            "genres": ["Fantasy", "Horror"],
                            "countryOfOrigin": "JP",
                            "coverImage": {
                                "extraLarge": _https_url("s4.anilist.co", "/cover/large.jpg"),
                                "large": _https_url("s4.anilist.co", "/cover/medium.jpg"),
                            },
                            "staff": {
                                "edges": [{"role": "Story & Art", "node": {"name": {"full": "Kentarou Miura"}}}]
                            },
                        }
                    ]
                }
            }
        }
        with patch("core.metadata_lookup._http_post_json", return_value=al_payload) as mock_post:
            al_res = AniListProvider().search(title="Berserk v03")
            self.assertTrue(mock_post.called)

        self.assertEqual(len(al_res), 1)
        ac = al_res[0]
        self.assertEqual(ac.provider, "anilist")
        self.assertEqual(ac.series, "Berserk")
        self.assertEqual(ac.num, "3")
        self.assertEqual(ac.last, "Miura")
        self.assertEqual(ac.manga, "YesAndRightToLeft")
        self.assertTrue(ac.cover_urls[0].startswith("https://"))

        self.assertEqual(
            [p.provider_id for p in build_providers(enabled_providers=("mangadex", "anilist"))],
            ["mangadex", "anilist"],
        )

        # Сохранение пропорций обложки комикса без обрезки под FB2
        if HAS_PIL:
            from PIL import Image

            wide_png = _make_png_bytes(400, 300)
            fitted_bytes, _mime = fit_cover_bytes_to_target(wide_png, "image/png", preserve_aspect=True)
            with Image.open(io.BytesIO(fitted_bytes)) as im:
                self.assertGreater(im.width, im.height)

        # Диалог для комикса включает комикс-провайдеры по умолчанию
        app = QApplication.instance() or QApplication([])
        with patch.object(MetadataLookupDialog, "_start_search", lambda self: None):
            dlg = MetadataLookupDialog(None, {"title": "Berserk v03"}, app_settings={}, is_comic=True)
            self.assertTrue(dlg._prov_checks["mangadex"].isChecked())
            self.assertTrue(dlg._prov_checks["anilist"].isChecked())
            self.assertTrue(dlg._prov_checks["openlibrary"].isChecked())
            self.assertFalse(dlg._prov_checks["fantlab"].isChecked())
            dlg.close()
            dlg.deleteLater()
            app.processEvents()
            app.sendPostedEvents(None, QEvent.Type.DeferredDelete)


    def test_comicvine_and_metron_providers_gating_and_secret_masking(self):
        import os
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PyQt6.QtCore import QEvent
        from PyQt6.QtWidgets import QApplication

        from core.metadata_lookup import (
            ComicVineProvider,
            MetronProvider,
            _mask_secrets_in_text,
        )
        from ui.dialogs import MetadataLookupDialog

        # 1. Без учётных данных провайдеры не делают сетевых запросов
        with patch("core.metadata_lookup._http_get_json") as mock_get:
            self.assertEqual(ComicVineProvider(api_key="").search(title="Nightwing #4"), [])
            self.assertEqual(MetronProvider(username="", password="").search(title="Nightwing #4"), [])
            self.assertEqual(MetronProvider(username="user", password="").search(title="Nightwing #4"), [])
            mock_get.assert_not_called()

        # 2. ComicVine: поиск тома + обогащение выпуска (обложка выпуска первой, автор из person_credits)
        cv_vol_payload = {
            "status_code": 1,
            "results": [
                {
                    "id": 91808,
                    "name": "Nightwing",
                    "start_year": "2016",
                    "publisher": {"name": "DC Comics"},
                    "deck": "Dick Grayson returns to Bludhaven.",
                    "image": {"super_url": _https_url("comicvine.gamespot.com", "/a/uploads/vol.jpg")},
                    "site_detail_url": _https_url("comicvine.gamespot.com", "/nightwing/4050-91808/"),
                }
            ],
        }
        cv_issue_payload = {
            "status_code": 1,
            "results": [
                {
                    "id": 555004,
                    "name": "Better Than Batman Part 4",
                    "issue_number": "4",
                    "cover_date": "2016-11-30",
                    "deck": "Issue 4 summary.",
                    "image": {"super_url": _https_url("comicvine.gamespot.com", "/a/uploads/iss4.jpg")},
                    "site_detail_url": _https_url("comicvine.gamespot.com", "/nightwing-4/4000-555004/"),
                    "person_credits": [
                        {"name": "Javier Fernandez", "role": "penciler"},
                        {"name": "Tim Seeley", "role": "writer"},
                    ],
                }
            ],
        }

        def _fake_cv_get(url, timeout=8.0, headers=None, max_bytes=0):
            if "/api/issues/" in url:
                return cv_issue_payload
            return cv_vol_payload

        with patch("core.metadata_lookup._http_get_json", side_effect=_fake_cv_get):
            cv_res = ComicVineProvider(api_key="CV_SECRET_KEY").search(title="Nightwing #4")

        self.assertEqual(len(cv_res), 1)
        cvc = cv_res[0]
        self.assertEqual(cvc.provider, "comicvine")
        self.assertEqual(cvc.series, "Nightwing")
        self.assertEqual(cvc.num, "4")
        self.assertEqual(cvc.title, "Nightwing #4: Better Than Batman Part 4")
        self.assertEqual(cvc.first, "Tim")
        self.assertEqual(cvc.last, "Seeley")
        self.assertEqual(cvc.publisher, "DC Comics")
        self.assertEqual(cvc.year, "2016")
        self.assertIn("iss4.jpg", cvc.cover_urls[0])
        self.assertIn("vol.jpg", cvc.cover_urls[1])

        # Ошибка API ComicVine и маскирование api_key в тексте ошибок
        with patch("core.metadata_lookup._http_get_json", return_value={"status_code": 100, "error": "Invalid API Key"}):
            with self.assertRaises(RuntimeError):
                ComicVineProvider(api_key="CV_SECRET_KEY").search(title="Nightwing")
        cv_err_url = _https_url("comicvine.gamespot.com", "/api/search/", {"api_key": "CV_SECRET_KEY", "query": "x"})
        masked_cv = _mask_secrets_in_text(f"HTTPError for {cv_err_url}")
        self.assertNotIn("CV_SECRET_KEY", masked_cv)
        self.assertIn("api_key=***", masked_cv)

        # 3. Metron: поиск выпуска + детальное обогащение (Basic Auth) и фолбэк на /api/series/
        metron_issue_list = {
            "results": [
                {
                    "id": 7701,
                    "series": {"name": "Nightwing"},
                    "number": "4",
                    "issue": "Nightwing #4",
                    "cover_date": "2016-11-01",
                    "image": _https_url("static.metron.cloud", "/media/issue/7701.jpg"),
                }
            ]
        }
        metron_issue_detail = {
            "id": 7701,
            "desc": "Nightwing infiltrates the Parliament of Owls.",
            "publisher": {"name": "DC Comics"},
            "isbn": "9781401268039",
            "genres": [{"name": "Superhero"}],
            "credits": [
                {"creator": "Tim Seeley", "role": [{"name": "Writer"}]},
                {"creator": "Javier Fernandez", "role": [{"name": "Artist"}]},
            ],
            "resource_url": _https_url("metron.cloud", "/issue/nightwing-2016-4/"),
        }
        seen_metron_headers = []

        def _fake_metron_get(url, timeout=8.0, headers=None, max_bytes=0):
            seen_metron_headers.append(dict(headers or {}))
            if "/api/issue/7701/" in url:
                return metron_issue_detail
            if "/api/issue/" in url:
                return metron_issue_list
            return {
                "results": [
                    {
                        "id": 501,
                        "series": "Saga",
                        "year_began": 2012,
                        "publisher": {"name": "Image Comics"},
                    }
                ]
            }

        with patch("core.metadata_lookup._http_get_json", side_effect=_fake_metron_get):
            m_res = MetronProvider(username="alice", password="pw").search(title="Nightwing #4")
            s_res = MetronProvider(username="alice", password="pw").search(title="Saga")

        self.assertTrue(all("Authorization" in h and h["Authorization"].startswith("Basic ") for h in seen_metron_headers))
        self.assertEqual(len(m_res), 1)
        mc = m_res[0]
        self.assertEqual(mc.provider, "metron")
        self.assertEqual(mc.series, "Nightwing")
        self.assertEqual(mc.num, "4")
        self.assertEqual(mc.last, "Seeley")
        self.assertEqual(mc.publisher, "DC Comics")
        self.assertEqual(mc.isbn, "9781401268039")
        self.assertEqual(mc.genres, ["sf_action"])
        self.assertIn("7701.jpg", mc.cover_urls[0])

        self.assertEqual(len(s_res), 1)
        self.assertEqual(s_res[0].series, "Saga")
        self.assertEqual(s_res[0].publisher, "Image Comics")
        self.assertEqual(s_res[0].year, "2012")

        # 4. Гейтинг build_providers
        self.assertEqual(
            [p.provider_id for p in build_providers(enabled_providers=("comicvine", "metron"))],
            [],
        )
        self.assertEqual(
            [
                p.provider_id
                for p in build_providers(
                    enabled_providers=("comicvine", "metron"),
                    comicvine_api_key="CVKEY",
                    metron_username="alice",
                    metron_password="pw",
                )
            ],
            ["comicvine", "metron"],
        )

        # 5. Диалог: без ключей чекбоксы отключены; с ключами автовыбираются для комиксов
        app = QApplication.instance() or QApplication([])
        with patch.object(MetadataLookupDialog, "_start_search", lambda self: None):
            dlg_empty = MetadataLookupDialog(None, {"title": "Nightwing #4"}, app_settings={}, is_comic=True)
            self.assertFalse(dlg_empty._prov_checks["comicvine"].isEnabled())
            self.assertFalse(dlg_empty._prov_checks["metron"].isEnabled())
            dlg_empty.close()
            dlg_empty.deleteLater()

            dlg_cfg = MetadataLookupDialog(
                None,
                {"title": "Nightwing #4"},
                app_settings={
                    "comicvine_api_key": "CVKEY",
                    "metron_username": "alice",
                    "metron_password": "pw",
                },
                is_comic=True,
            )
            self.assertTrue(dlg_cfg._prov_checks["comicvine"].isEnabled())
            self.assertTrue(dlg_cfg._prov_checks["comicvine"].isChecked())
            self.assertTrue(dlg_cfg._prov_checks["metron"].isEnabled())
            self.assertTrue(dlg_cfg._prov_checks["metron"].isChecked())
            dlg_cfg.close()
            dlg_cfg.deleteLater()
            app.processEvents()
            app.sendPostedEvents(None, QEvent.Type.DeferredDelete)


if __name__ == "__main__":
    unittest.main()
