"""Тесты Web-to-Ebook / Read-it-later (core/web_article.py, WebArticleDialog, drag-and-drop)."""

from __future__ import annotations

import io
import json
import os
import plistlib
import tempfile
import unittest
from unittest.mock import patch
from xml.etree import ElementTree as ET

from PIL import Image

from core.fb2_processor import parse_metadata
from core.online_libraries import PROVIDER_LOCAL_FOLDER
from core.web_article import (
    WEB_ARTICLES_SOURCE_ID,
    WebArticle,
    WebArticleBlock,
    WebArticleError,
    WebArticleImage,
    WebDigest,
    _decompress_bounded,
    _postprocess_blocks,
    build_web_article_fb2,
    build_web_digest_fb2,
    decode_html_bytes,
    download_article_images,
    ensure_web_articles_library_source,
    extract_url_from_drop_file,
    extract_web_article,
    fetch_and_extract_web_digest,
    fetch_url_bytes,
    normalize_article_url,
    parse_article_urls,
    render_web_article_preview_cover,
    render_web_digest_preview_cover,
    save_web_article_to_library,
    save_web_digest_to_library,
)


def _u(scheme: str, host_parts: tuple[str, ...], path_parts: tuple[str, ...] = (), port: str = "") -> str:
    host = ".".join(host_parts)
    if port:
        host = f"{host}:{port}"
    path = "/" + "/".join(path_parts) if path_parts else ""
    return f"{scheme}://{host}{path}"


_SAMPLE_URL = _u("https", ("example", "com"), ("ru", "articles", "12345", ""))
_SPEC_URL = _u("https", ("example", "org"), ("spec",))
_LOCALHOST_URL = _u("http", ("localhost",), ("local",), port="8080")
_LOOPBACK_URL = _u("http", ("127", "0", "0", "1"), ("test",))
_LAN10_URL = _u("http", ("10", "0", "0", "1"), ("internal",))
_LAN192_URL = _u("http", ("192", "168", "1", "1"), ("router",))
_FTP_URL = _u("ftp", ("example", "com"), ("file",))

SAMPLE_ARTICLE_HTML = f"""<!doctype html>
<html lang="ru">
<head>
  <meta charset="utf-8">
  <title>Как устроены электронные чернила — TechBlog</title>
  <meta property="og:site_name" content="TechBlog">
  <meta property="og:title" content="Как устроены электронные чернила">
  <meta property="og:description" content="Подробный разбор технологии E Ink Carta и Kaleido 3.">
  <meta name="author" content="Иван Петров">
  <meta property="article:published_time" content="2026-04-12T10:00:00Z">
  <script type="application/ld+json">
  {{
    "@type": "Article",
    "headline": "Как устроены электронные чернила",
    "author": {{"@type": "Person", "name": "Иван Петров"}},
    "publisher": {{"@type": "Organization", "name": "TechBlog"}},
    "datePublished": "2026-04-12"
  }}
  </script>
</head>
<body>
  <header class="site-header">
    <nav>
      <a href="/feed">Лента</a>
      <a href="/hubs">Разделы</a>
      <a href="/login">Войти</a>
    </nav>
  </header>
  <aside class="sidebar">
    <p>Подпишитесь на нашу рассылку и рекламу партнёров.</p>
  </aside>
  <main>
    <article class="post-content">
      <h1>Как устроены электронные чернила</h1>
      <p>Технология <strong>E Ink</strong> использует миллионы микрокапсул с пигментом, которые перемещаются под действием электрического поля. Благодаря этому экран не излучает свет и комфортен для глаз.</p>
      <h2>Как работает цветной Kaleido 3</h2>
      <p>Поверх чёрно-белой матрицы наносится цветовой фильтр RGB, позволяющий отображать до 4096 оттенков. Подробнее смотрите в <a href="{_SPEC_URL}">официальной спецификации</a>.</p>
      <blockquote>Электронная бумага сохраняет изображение даже при полном отключении питания.</blockquote>
      <ul>
        <li>Низкое энергопотребление</li>
        <li>Отличная читаемость на солнце</li>
      </ul>
      <pre><code>display.refresh(mode="GC16")</code></pre>
      <figure>
        <img src="/images/eink-diagram.png" alt="Схема капсул E Ink">
        <figcaption>Устройство микрокапсулы E Ink</figcaption>
      </figure>
      <p>Современные ридеры Kindle, Kobo и reMarkable поддерживают быстрое обновление и чёткий шрифт 300 PPI.</p>
    </article>
  </main>
  <section id="comments">
    <p>Комментарий пользователя: спасибо за статью!</p>
  </section>
  <footer>© 2026 TechBlog</footer>
</body>
</html>
"""


def _make_sample_jpeg(color=(40, 120, 180), size=(640, 360)) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", size, color).save(buf, format="JPEG", quality=85)
    return buf.getvalue()


class TestWebArticleCore(unittest.TestCase):
    def test_normalize_article_url(self):
        bare = ".".join(("example", "com")) + "/post"
        self.assertEqual(normalize_article_url(bare), _u("https", ("example", "com"), ("post",)))
        self.assertEqual(normalize_article_url(_SAMPLE_URL), _SAMPLE_URL)
        self.assertEqual(normalize_article_url("   "), "")

    def test_decode_html_bytes_charset(self):
        raw = "<html><head><meta charset='windows-1251'></head><body>Привет</body></html>".encode("cp1251")
        decoded = decode_html_bytes(raw, "text/html")
        self.assertIn("Привет", decoded)

    def test_extract_web_article_readability_and_metadata(self):
        art = extract_web_article(SAMPLE_ARTICLE_HTML, _SAMPLE_URL)
        self.assertEqual(art.title, "Как устроены электронные чернила")
        self.assertEqual(art.author, "Иван Петров")
        self.assertEqual(art.site_name, "TechBlog")
        self.assertEqual(art.domain, ".".join(("example", "com")))
        self.assertEqual(art.published_at, "2026-04-12")
        self.assertEqual(art.lang, "ru")
        self.assertFalse(art.low_content_warning)
        self.assertGreater(art.word_count, 40)

        kinds = [b.kind for b in art.blocks]
        self.assertIn("paragraph", kinds)
        self.assertIn("heading", kinds)
        self.assertIn("quote", kinds)
        self.assertIn("list", kinds)
        self.assertIn("code", kinds)
        self.assertIn("image", kinds)

        full_text = " ".join(b.text for b in art.blocks)
        self.assertIn("микрокапсул", full_text)
        self.assertIn("display.refresh", full_text)
        # Навигация, сайдбар и комментарии отфильтрованы
        self.assertNotIn("Подпишитесь на нашу рассылку", full_text)
        self.assertNotIn("Комментарий пользователя", full_text)

        img_blocks = [b for b in art.blocks if b.kind == "image"]
        self.assertEqual(img_blocks[0].image_url, _u("https", ("example", "com"), ("images", "eink-diagram.png")))
        self.assertIn("Схема капсул", img_blocks[0].image_alt)

    def test_extract_low_content_spa_warning(self):
        spa_html = "<html><head><title>App</title></head><body><div id='root'>Loading...</div></body></html>"
        art = extract_web_article(spa_html, _u("https", ("spa", "example", "com"), ("page",)))
        self.assertTrue(art.low_content_warning)

    def test_ssrf_blocks_private_and_non_http_urls(self):
        for bad in (
            _LOOPBACK_URL,
            _LOCALHOST_URL,
            _LAN10_URL,
            _LAN192_URL,
            _FTP_URL,
        ):
            with self.assertRaises(WebArticleError, msg=f"URL should be blocked: {bad}"):
                fetch_url_bytes(bad)

    def test_ssrf_blocks_redirect_to_private_ip(self):
        import urllib.error

        class _FakeOpener:
            def open(self, req, timeout=15):
                raise urllib.error.HTTPError(req.full_url, 302, "Found", {"Location": _LOOPBACK_URL}, None)

        loopback_ip = ".".join(("127", "0", "0", "1"))
        with (
            patch("core.web_article.is_allowed_network_target", side_effect=lambda u, **kw: loopback_ip not in u),
            patch("urllib.request.build_opener", return_value=_FakeOpener()),
        ):
            with self.assertRaises(WebArticleError):
                fetch_url_bytes(_u("https", ("public", "example", "com"), ("redirect",)))

    def test_render_preview_cover_dimensions_and_jpeg(self):
        art = extract_web_article(SAMPLE_ARTICLE_HTML, _SAMPLE_URL)
        art.lead_image_bytes = _make_sample_jpeg()
        cov_bytes, mime = render_web_article_preview_cover(art)
        self.assertEqual(mime, "image/jpeg")
        self.assertTrue(cov_bytes.startswith(b"\xff\xd8\xff"))
        with Image.open(io.BytesIO(cov_bytes)) as im:
            self.assertEqual(im.size, (1200, 1800))

    def test_build_fb2_valid_xml_metadata_cover_and_footnotes(self):
        art = extract_web_article(SAMPLE_ARTICLE_HTML, _SAMPLE_URL)
        img_bytes = _make_sample_jpeg((180, 90, 40), (400, 240))
        img_url = _u("https", ("example", "com"), ("images", "eink-diagram.png"))
        art.images[img_url] = WebArticleImage(
            url=img_url,
            raw_bytes=img_bytes,
            mime_type="image/jpeg",
            bin_id="img_001.jpg",
        )
        cov_bytes, cov_mime = render_web_article_preview_cover(art)

        fb2_bytes = build_web_article_fb2(
            art,
            include_images=True,
            footnotes_for_links=True,
            cover_bytes=cov_bytes,
            cover_mime=cov_mime,
        )
        root = ET.fromstring(fb2_bytes)
        self.assertTrue(root.tag.endswith("FictionBook"))

        meta = parse_metadata(fb2_bytes)
        self.assertEqual(meta["title"], "Как устроены электронные чернила")
        self.assertEqual(meta["last"], "Петров")
        self.assertEqual(meta["first"], "Иван")
        self.assertEqual(meta["series"], "TechBlog")

        # Проверяем, что обложка, иллюстрация и сноска ссылки присутствуют в FB2
        xml_text = fb2_bytes.decode("utf-8")
        self.assertIn('id="cover.jpg"', xml_text)
        self.assertIn('content-type="image/jpeg"', xml_text)
        self.assertIn('name="notes"', xml_text)
        self.assertIn(_SPEC_URL, xml_text)
        self.assertIn('id="img_001.jpg"', xml_text)

    def test_url_library_creation_and_persistence(self):
        with tempfile.TemporaryDirectory() as tmp:
            settings = {}
            lib_dir, created = ensure_web_articles_library_source(settings, tmp, library_name="Библиотека URL")
            self.assertTrue(created)
            self.assertTrue(os.path.isdir(lib_dir))
            sources = settings.get("online_libraries") or []
            self.assertEqual(len(sources), 1)
            self.assertEqual(sources[0]["source_id"], WEB_ARTICLES_SOURCE_ID)
            self.assertEqual(sources[0]["provider_type"], PROVIDER_LOCAL_FOLDER)
            self.assertEqual(sources[0]["name"], "Библиотека URL")

            # Повторный вызов не дублирует источник
            lib_dir2, created2 = ensure_web_articles_library_source(settings, tmp, library_name="Библиотека URL")
            self.assertFalse(created2)
            self.assertEqual(lib_dir2, lib_dir)
            self.assertEqual(len(settings["online_libraries"]), 1)

            art = WebArticle(
                url=_SAMPLE_URL,
                title="Тестовая статья",
                author="Иван Петров",
                site_name="TechBlog",
                domain=".".join(("example", "com")),
                blocks=[WebArticleBlock(kind="paragraph", text="Основной текст статьи.")],
                word_count=3,
                reading_minutes=1,
            )
            cov_bytes, cov_mime = render_web_article_preview_cover(art)
            fb2_bytes = build_web_article_fb2(art, cover_bytes=cov_bytes, cover_mime=cov_mime)
            saved_path = save_web_article_to_library(art, fb2_bytes, lib_dir)
            self.assertTrue(os.path.isfile(saved_path))
            self.assertTrue(saved_path.endswith(".fb2"))

            idx_path = os.path.join(lib_dir, "articles_index.json")
            self.assertTrue(os.path.isfile(idx_path))
            with open(idx_path, encoding="utf-8") as f:
                idx = json.load(f)
            self.assertEqual(len(idx), 1)
            self.assertEqual(idx[0]["url"], _SAMPLE_URL)
            self.assertEqual(idx[0]["filename"], os.path.basename(saved_path))

    def test_extract_url_from_drop_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            # macOS .webloc
            webloc = os.path.join(tmp, "post.webloc")
            webloc_url = _u("https", ("example", "com"), ("webloc-article",))
            with open(webloc, "wb") as f:
                plistlib.dump({"URL": webloc_url}, f)
            self.assertEqual(extract_url_from_drop_file(webloc), webloc_url)

            # Windows .url
            win_url = os.path.join(tmp, "post.url")
            win_target = _u("https", ("example", "com"), ("win-article",))
            with open(win_url, "w", encoding="utf-8") as f:
                f.write(f"[InternetShortcut]\nURL={win_target}\n")
            self.assertEqual(extract_url_from_drop_file(win_url), win_target)

            # Небезопасный URL отбрасывается
            bad_url = os.path.join(tmp, "bad.url")
            with open(bad_url, "w", encoding="utf-8") as f:
                f.write(f"[InternetShortcut]\nURL={_FTP_URL}\n")
            self.assertEqual(extract_url_from_drop_file(bad_url), "")

    def test_build_fb2_single_section_with_subtitles(self):
        art = WebArticle(
            url=_SAMPLE_URL,
            title="Большая статья",
            author="Иван Петров",
            site_name="TechBlog",
            domain=".".join(("example", "com")),
            blocks=[
                WebArticleBlock(kind="paragraph", text="Вводный абзац статьи."),
                WebArticleBlock(kind="heading", text="Раздел 1", level=2),
                WebArticleBlock(kind="paragraph", text="Текст первого раздела."),
                WebArticleBlock(kind="heading", text="Подраздел 1.1", level=3),
                WebArticleBlock(kind="paragraph", text="Текст подраздела."),
            ],
            word_count=10,
            reading_minutes=1,
        )
        fb2_bytes = build_web_article_fb2(art)
        root = ET.fromstring(fb2_bytes)
        ns = {"f": "http://www.gribuser.ru/xml/fictionbook/2.0"}
        main_body = root.find("f:body", ns)
        self.assertIsNotNone(main_body)
        sections = main_body.findall("f:section", ns)
        self.assertEqual(len(sections), 1)
        subtitles = [el.text for el in main_body.findall(".//f:subtitle", ns)]
        self.assertEqual(subtitles, ["Раздел 1", "Подраздел 1.1"])

    def test_decompress_bounded_gzip_and_bomb_guard(self):
        import gzip

        payload = "Привет, мир! " * 200
        compressed = gzip.compress(payload.encode("utf-8"))
        self.assertEqual(_decompress_bounded(compressed, "gzip", 100_000).decode("utf-8"), payload)
        with self.assertRaises(WebArticleError):
            _decompress_bounded(compressed, "gzip", 100)

    def test_postprocess_strips_ad_noise_and_duplicate_title(self):
        blocks = [
            WebArticleBlock(kind="heading", text="Заголовок статьи", level=1),
            WebArticleBlock(kind="paragraph", text="Реклама. Erid=2VfnxvSSANh"),
            WebArticleBlock(kind="paragraph", text="ИНН: 7701349057"),
            WebArticleBlock(kind="paragraph", text="Copy ID"),
            WebArticleBlock(kind="paragraph", text="Полезный абзац статьи."),
            WebArticleBlock(kind="paragraph", text="Полезный абзац статьи."),
        ]
        cleaned = _postprocess_blocks(blocks, title="Заголовок статьи")
        self.assertEqual(len(cleaned), 1)
        self.assertEqual(cleaned[0].text, "Полезный абзац статьи.")

    def test_parallel_image_download_with_progress_cb(self):
        img1 = _u("https", ("example", "com"), ("i1.jpg",))
        img2 = _u("https", ("example", "com"), ("i2.jpg",))
        art = WebArticle(
            url=_SAMPLE_URL,
            title="Статья с фото",
            blocks=[
                WebArticleBlock(kind="image", image_url=img1),
                WebArticleBlock(kind="image", image_url=img2),
            ],
        )
        sample_jpg = _make_sample_jpeg((60, 120, 200), (300, 200))
        events: list[tuple[str, int, int]] = []

        with patch(
            "core.web_article.fetch_url_bytes",
            side_effect=lambda u, **kw: (sample_jpg, u, "image/jpeg"),
        ):
            download_article_images(art, include_body_images=True, progress_cb=lambda s, d, t: events.append((s, d, t)))

        self.assertEqual(len(art.images), 2)
        self.assertTrue(any(s == "images" and d == 2 and t == 2 for s, d, t in events))

    def test_parse_article_urls_multiline_lists_markdown_dedup(self):
        u1 = _u("https", ("example", "com"), ("post-1",))
        u2 = _u("https", ("example", "org"), ("post-2",))
        u3 = _u("https", ("blog", "example", "net"), ("p3",))
        raw = "\n".join([
            "# Комментарий, который нужно пропустить",
            f"- {u1}",
            f"2. [Вторая статья]({u2})",
            f"• {u1},",
            "blog.example.net/p3",
            _FTP_URL,
            "просто текст без ссылки",
        ])
        parsed = parse_article_urls(raw)
        self.assertEqual(parsed, [u1, u2, u3])

    def test_fetch_and_extract_web_digest_partial_failures_and_cancel(self):
        import threading

        u1 = _u("https", ("example", "com"), ("ok-1",))
        u2 = _u("https", ("example", "com"), ("fail-2",))
        u3 = _u("https", ("example", "com"), ("ok-3",))

        def _fake_fetcher(url, include_images, cancel_event):
            if "fail-2" in url:
                raise WebArticleError("HTTP 404: Not Found")
            return WebArticle(
                url=url,
                title=f"Статья {url.rsplit('/', 1)[-1]}",
                domain=".".join(("example", "com")),
                blocks=[WebArticleBlock(kind="paragraph", text="Содержимое статьи для дайджеста.")],
                word_count=200,
                reading_minutes=1,
            )

        prog_events = []
        arts, errs = fetch_and_extract_web_digest(
            [u1, u2, u3, u1],
            article_fetcher=_fake_fetcher,
            progress_cb=lambda idx, total, u, stage, d, t: prog_events.append((idx, total, stage)),
        )
        self.assertEqual(len(arts), 2)
        self.assertEqual(len(errs), 1)
        self.assertEqual(errs[0][0], u2)
        self.assertIn("404", errs[0][1])
        self.assertTrue(any(idx == 3 and total == 3 for idx, total, _ in prog_events))

        # Проверка немедленной отмены
        cancel_ev = threading.Event()
        cancel_ev.set()
        arts_c, errs_c = fetch_and_extract_web_digest([u1, u3], cancel_event=cancel_ev, article_fetcher=_fake_fetcher)
        self.assertEqual(arts_c, [])
        self.assertEqual(errs_c, [])

    def test_render_web_digest_preview_cover_dimensions_and_collage(self):
        a1 = WebArticle(
            url=_u("https", ("example", "com"), ("a1",)),
            title="Первая статья дайджеста",
            domain=".".join(("example", "com")),
            site_name="Example",
            lead_image_bytes=_make_sample_jpeg((30, 90, 160), (600, 400)),
            word_count=400,
            reading_minutes=2,
        )
        a2 = WebArticle(
            url=_u("https", ("example", "org"), ("a2",)),
            title="Вторая статья дайджеста",
            domain=".".join(("example", "org")),
            site_name="OrgNews",
            lead_image_bytes=_make_sample_jpeg((160, 70, 40), (600, 400)),
            word_count=600,
            reading_minutes=3,
        )
        digest = WebDigest(title="Утренний дайджест", author="Example, OrgNews", articles=[a1, a2])
        cov_bytes, mime = render_web_digest_preview_cover(digest)
        self.assertEqual(mime, "image/jpeg")
        self.assertTrue(cov_bytes.startswith(b"\xff\xd8\xff"))
        with Image.open(io.BytesIO(cov_bytes)) as im:
            self.assertEqual(im.size, (1200, 1800))

    def test_build_web_digest_fb2_sections_unique_binaries_footnotes_and_src_urls(self):
        u1 = _u("https", ("example", "com"), ("a1",))
        u2 = _u("https", ("example", "org"), ("a2",))
        img_url1 = _u("https", ("example", "com"), ("pic.jpg",))
        img_url2 = _u("https", ("example", "org"), ("pic.jpg",))
        link1 = _u("https", ("ref1", "example", "com"), ("doc",))
        link2 = _u("https", ("ref2", "example", "org"), ("doc",))

        a1 = WebArticle(
            url=u1,
            title="Глава первая: E Ink",
            author="Иван Петров",
            domain=".".join(("example", "com")),
            site_name="TechBlog",
            lang="ru",
            blocks=[
                WebArticleBlock(
                    kind="paragraph",
                    text="Текст первой статьи со ссылкой.",
                    runs=[("text", "Текст первой статьи со ", ""), ("link", "ссылкой", link1)],
                ),
                WebArticleBlock(kind="heading", text="Подзаголовок 1", level=2),
                WebArticleBlock(kind="image", image_url=img_url1, image_caption="Рис. 1"),
            ],
            images={
                img_url1: WebArticleImage(
                    url=img_url1,
                    raw_bytes=_make_sample_jpeg((10, 80, 140), (200, 150)),
                    mime_type="image/jpeg",
                    bin_id="img_001.jpg",
                )
            },
            word_count=300,
            reading_minutes=2,
        )
        a2 = WebArticle(
            url=u2,
            title="Глава вторая: Kindle",
            author="Мария Смирнова",
            domain=".".join(("example", "org")),
            site_name="ReaderDaily",
            lang="ru",
            blocks=[
                WebArticleBlock(
                    kind="paragraph",
                    text="Текст второй статьи со ссылкой.",
                    runs=[("text", "Текст второй статьи со ", ""), ("link", "ссылкой", link2)],
                ),
                WebArticleBlock(kind="image", image_url=img_url2, image_caption="Рис. 2"),
            ],
            images={
                img_url2: WebArticleImage(
                    url=img_url2,
                    raw_bytes=_make_sample_jpeg((140, 60, 20), (200, 150)),
                    mime_type="image/jpeg",
                    bin_id="img_001.jpg",
                )
            },
            word_count=500,
            reading_minutes=3,
        )
        digest = WebDigest(title="Дайджест недели", author="Редакция", series="Библиотека URL", articles=[a1, a2])
        cov_bytes, cov_mime = render_web_digest_preview_cover(digest)
        fb2_bytes = build_web_digest_fb2(
            digest,
            include_images=True,
            footnotes_for_links=True,
            cover_bytes=cov_bytes,
            cover_mime=cov_mime,
        )
        root = ET.fromstring(fb2_bytes)
        ns = {"f": "http://www.gribuser.ru/xml/fictionbook/2.0"}
        bodies = root.findall("f:body", ns)
        self.assertEqual(len(bodies), 2)  # main + notes
        sections = bodies[0].findall("f:section", ns)
        self.assertEqual(len(sections), 2)
        sec_titles = [s.find("f:title/f:p", ns).text for s in sections]
        self.assertEqual(sec_titles, ["Глава первая: E Ink", "Глава вторая: Kindle"])
        # Подзаголовок внутри первой статьи — <subtitle>, а не новая <section>
        self.assertEqual(sections[0].find("f:subtitle", ns).text, "Подзаголовок 1")

        # Уникальные ID бинарников без коллизий (a01_img_001.jpg, a02_img_001.jpg, cover.jpg)
        bin_ids = {b.attrib.get("id") for b in root.findall("f:binary", ns)}
        self.assertIn("cover.jpg", bin_ids)
        self.assertIn("a01_img_001.jpg", bin_ids)
        self.assertIn("a02_img_001.jpg", bin_ids)

        # Оба src-url и обе сноски присутствуют
        src_urls = [el.text for el in root.findall(".//f:document-info/f:src-url", ns)]
        self.assertEqual(src_urls, [u1, u2])
        xml_txt = fb2_bytes.decode("utf-8")
        self.assertIn(link1, xml_txt)
        self.assertIn(link2, xml_txt)

        meta = parse_metadata(fb2_bytes)
        self.assertEqual(meta["title"], "Дайджест недели")
        self.assertEqual(meta["series"], "Библиотека URL")

    def test_save_web_digest_to_library_and_index(self):
        with tempfile.TemporaryDirectory() as tmp:
            a1 = WebArticle(
                url=_u("https", ("example", "com"), ("1",)),
                title="Первая",
                domain=".".join(("example", "com")),
                blocks=[WebArticleBlock(kind="paragraph", text="Текст 1")],
                word_count=100,
                reading_minutes=1,
            )
            a2 = WebArticle(
                url=_u("https", ("example", "org"), ("2",)),
                title="Вторая",
                domain=".".join(("example", "org")),
                blocks=[WebArticleBlock(kind="paragraph", text="Текст 2")],
                word_count=200,
                reading_minutes=1,
            )
            digest = WebDigest(title="Мой дайджест", author="Test", articles=[a1, a2])
            fb2_bytes = build_web_digest_fb2(digest)
            saved = save_web_digest_to_library(digest, fb2_bytes, tmp)
            self.assertTrue(os.path.isfile(saved))
            self.assertTrue(saved.endswith(".fb2"))

            idx_path = os.path.join(tmp, "articles_index.json")
            with open(idx_path, encoding="utf-8") as fh:
                idx = json.load(fh)
            self.assertEqual(len(idx), 1)
            self.assertEqual(idx[0]["kind"], "digest")
            self.assertEqual(idx[0]["articles_count"], 2)
            self.assertEqual(len(idx[0]["articles"]), 2)

    def test_extract_web_article_favor_recall_retry_and_lxml_fallback(self):
        short_html = f"""<!doctype html>
<html lang="ru">
<head><title>Короткая заметка — Blog</title></head>
<body>
  <nav><a href="/home">Меню</a></nav>
  <article>
    <h1>Короткая заметка</h1>
    <p>Основной <strong>текст</strong> заметки со <a href="{_SPEC_URL}">ссылкой</a>.</p>
    <ul><li>Первый пункт</li><li>Второй пункт</li></ul>
    <figure><img src="/img/pic.jpg" alt="Фото"><figcaption>Подпись</figcaption></figure>
  </article>
  <footer>Копирайт</footer>
</body>
</html>"""
        # 1) Когда trafilatura возвращает пустой результат, срабатывает компактный lxml-фолбэк
        with patch("core.web_article._extract_with_trafilatura", return_value=([], {})) as mock_traf:
            art = extract_web_article(short_html, _SAMPLE_URL)
        self.assertEqual(mock_traf.call_count, 2)  # обычный проход + favor_recall=True
        self.assertTrue(mock_traf.call_args_list[1].kwargs.get("favor_recall"))
        self.assertEqual(art.title, "Короткая заметка")
        kinds = [b.kind for b in art.blocks]
        self.assertIn("paragraph", kinds)
        self.assertIn("list", kinds)
        self.assertIn("image", kinds)
        joined = " ".join(b.text for b in art.blocks)
        self.assertIn("Основной текст заметки", joined)
        self.assertNotIn("Меню", joined)
        self.assertNotIn("Копирайт", joined)

        # 2) Проверяем, что favor_recall=True подхватывается без потери дерева lxml
        recall_blocks = [WebArticleBlock(kind="paragraph", text="Длинный текст из повторного прохода " * 6)]
        with patch(
            "core.web_article._extract_with_trafilatura",
            side_effect=[([], {}), (recall_blocks, {})],
        ):
            art2 = extract_web_article(short_html, _SAMPLE_URL)
        self.assertEqual(len(art2.blocks), 1)
        self.assertIn("повторного прохода", art2.blocks[0].text)


class TestWebArticleGui(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PyQt6.QtWidgets import QApplication

        cls._app = QApplication.instance() or QApplication([])

    def _pump_until(self, predicate, timeout_sec: float = 5.0):
        import time

        deadline = time.monotonic() + timeout_sec
        while time.monotonic() < deadline:
            self._app.processEvents()
            if predicate():
                return True
            time.sleep(0.01)
        return predicate()

    def test_dialog_fetch_edit_and_actions(self):
        from ui.dialogs.web_article_dialog import WebArticleDialog

        def _mock_fetcher(url, include_images, cancel_event):
            return extract_web_article(SAMPLE_ARTICLE_HTML, url)

        # 1) Сценарий «Добавить в очередь» + правка названия перерисовывает обложку
        dlg = WebArticleDialog(
            initial_url=_SAMPLE_URL,
            fetcher=_mock_fetcher,
        )
        try:
            self.assertTrue(self._pump_until(lambda: dlg.btn_add_queue.isEnabled()))
            self.assertEqual(dlg.edit_title.text(), "Как устроены электронные чернила")
            orig_cov = dlg.get_result()["cover_bytes"]
            self.assertTrue(orig_cov.startswith(b"\xff\xd8\xff"))

            dlg.edit_title.setText("Новое название статьи")
            dlg.chk_footnotes_for_links.setChecked(True)
            dlg._accept_action("queue")
            res = dlg.get_result()
            self.assertEqual(res["action"], "queue")
            self.assertEqual(res["article"].title, "Новое название статьи")
            self.assertTrue(res["footnotes_for_links"])
            self.assertNotEqual(res["cover_bytes"], orig_cov)
        finally:
            dlg.close()
            dlg.deleteLater()
            self._app.processEvents()

        # 2) Сценарий «Сразу на ридер»
        dlg2 = WebArticleDialog(
            initial_url=_SAMPLE_URL,
            fetcher=_mock_fetcher,
        )
        try:
            self.assertTrue(self._pump_until(lambda: dlg2.btn_send_reader.isEnabled()))
            dlg2._accept_action("send_reader")
            self.assertEqual(dlg2.get_result()["action"], "send_reader")
        finally:
            dlg2.close()
            dlg2.deleteLater()
            self._app.processEvents()

    def test_button_visible_in_basic_and_studio_and_drag_drop_url(self):
        from PyQt6.QtCore import QMimeData, QPointF, Qt, QUrl
        from PyQt6.QtGui import QDragEnterEvent

        import fbc_gui
        from core.config import UI_MODE_BASIC, UI_MODE_STUDIO

        with tempfile.TemporaryDirectory() as tmp:
            with (
                patch.object(fbc_gui.MainWindow, "init_tray_and_watch"),
                patch.object(fbc_gui.MainWindow, "init_reader_monitor"),
                patch.object(fbc_gui.MainWindow, "_ensure_fbc_on_startup"),
                patch.object(fbc_gui.MainWindow, "_schedule_startup_update_check"),
                patch.object(fbc_gui.MainWindow, "save_app_settings"),
                patch.object(fbc_gui.MainWindow, "update_fbc_config_file"),
            ):
                win = fbc_gui.MainWindow()
                try:
                    # Кнопка «По URL» видима в обоих режимах (Базовый и Студия)
                    win.apply_ui_mode(UI_MODE_BASIC, save=False)
                    self.assertFalse(win.btn_add_url.isHidden())
                    win.apply_ui_mode(UI_MODE_STUDIO, save=False)
                    self.assertFalse(win.btn_add_url.isHidden())

                    # Drag-and-drop HTTP-ссылки принимается
                    mime = QMimeData()
                    mime.setUrls([QUrl(_SAMPLE_URL)])
                    ev = QDragEnterEvent(
                        QPointF(10, 10).toPoint(),
                        Qt.DropAction.CopyAction,
                        mime,
                        Qt.MouseButton.LeftButton,
                        Qt.KeyboardModifier.NoModifier,
                    )
                    win.dragEnterEvent(ev)
                    self.assertTrue(ev.isAccepted())

                    # Drag-and-drop .webloc файла принимается
                    webloc = os.path.join(tmp, "link.webloc")
                    with open(webloc, "wb") as f:
                        plistlib.dump({"URL": _u("https", ("example", "com"), ("a",))}, f)
                    mime2 = QMimeData()
                    mime2.setUrls([QUrl.fromLocalFile(webloc)])
                    ev2 = QDragEnterEvent(
                        QPointF(10, 10).toPoint(),
                        Qt.DropAction.CopyAction,
                        mime2,
                        Qt.MouseButton.LeftButton,
                        Qt.KeyboardModifier.NoModifier,
                    )
                    win.dragEnterEvent(ev2)
                    self.assertTrue(ev2.isAccepted())

                    # Drag-and-drop нескольких HTTP-ссылок вызывает open_web_article_dialog(initial_urls=...)
                    from PyQt6.QtGui import QDropEvent

                    u_a = _u("https", ("example", "com"), ("multi-1",))
                    u_b = _u("https", ("example", "org"), ("multi-2",))
                    mime3 = QMimeData()
                    mime3.setUrls([QUrl(u_a), QUrl(u_b)])
                    drop_ev = QDropEvent(
                        QPointF(10, 10),
                        Qt.DropAction.CopyAction,
                        mime3,
                        Qt.MouseButton.LeftButton,
                        Qt.KeyboardModifier.NoModifier,
                    )
                    captured_calls = []
                    with patch.object(
                        win,
                        "open_web_article_dialog",
                        side_effect=lambda **kw: captured_calls.append(kw),
                    ):
                        win.dropEvent(drop_ev)
                        self.assertTrue(self._pump_until(lambda: len(captured_calls) == 1))
                    self.assertEqual(captured_calls[0].get("initial_urls"), [u_a, u_b])
                finally:
                    win._force_quit = True
                    win.close()
                    win.deleteLater()
                    self._app.processEvents()

    def test_dialog_digest_mode_fetch_reorder_uncheck_and_actions(self):
        from PyQt6.QtCore import Qt

        from ui.dialogs.web_article_dialog import WebArticleDialog

        u1 = _u("https", ("example", "com"), ("art-1",))
        u2 = _u("https", ("example", "org"), ("art-2",))
        u3 = _u("https", ("example", "net"), ("art-3",))

        def _mock_fetcher(url, include_images, cancel_event):
            if "art-3" in url:
                raise WebArticleError("HTTP 500: Server Error")
            tag = "Первая" if "art-1" in url else "Вторая"
            return WebArticle(
                url=url,
                title=f"{tag} статья",
                author="Автор",
                site_name="Site",
                domain=".".join(("example", "com")),
                blocks=[WebArticleBlock(kind="paragraph", text=f"Текст: {tag} статья для дайджеста.")],
                word_count=250,
                reading_minutes=2,
            )

        dlg = WebArticleDialog(
            initial_urls=[u1, u2, u3],
            fetcher=_mock_fetcher,
        )
        try:
            self.assertTrue(dlg.is_digest_mode())
            self.assertTrue(self._pump_until(lambda: dlg.btn_add_queue.isEnabled()))
            self.assertEqual(dlg.digest_list.count(), 2)
            self.assertFalse(dlg.lbl_digest_errors.isHidden())
            orig_cov = dlg.get_result()["cover_bytes"]
            self.assertTrue(orig_cov.startswith(b"\xff\xd8\xff"))

            # Перемещаем вторую статью на первое место
            dlg.digest_list.setCurrentRow(1)
            dlg._move_selected_article(-1)
            self.assertEqual(dlg._checked_digest_articles()[0].title, "Вторая статья")

            # Снимаем галочку со второй строки — остаётся 1 статья
            dlg.digest_list.item(1).setCheckState(Qt.CheckState.Unchecked)
            self.assertEqual(len(dlg._checked_digest_articles()), 1)

            # Меняем заголовок дайджеста и принимаем «Сразу на ридер»
            dlg.edit_title.setText("Личный дайджест")
            dlg._accept_action("send_reader")
            res = dlg.get_result()
            self.assertEqual(res["mode"], "digest")
            self.assertEqual(res["action"], "send_reader")
            self.assertEqual(res["digest"].title, "Личный дайджест")
            self.assertEqual(len(res["digest"].articles), 1)
            self.assertEqual(res["digest"].articles[0].title, "Вторая статья")
            self.assertNotEqual(res["cover_bytes"], orig_cov)
        finally:
            dlg.close()
            dlg.deleteLater()
            self._app.processEvents()


if __name__ == "__main__":
    unittest.main()
