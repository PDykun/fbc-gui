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
    _decompress_bounded,
    _postprocess_blocks,
    build_web_article_fb2,
    decode_html_bytes,
    download_article_images,
    ensure_web_articles_library_source,
    extract_url_from_drop_file,
    extract_web_article,
    fetch_url_bytes,
    normalize_article_url,
    render_web_article_preview_cover,
    save_web_article_to_library,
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
                finally:
                    win._force_quit = True
                    win.close()
                    win.deleteLater()
                    self._app.processEvents()


if __name__ == "__main__":
    unittest.main()
