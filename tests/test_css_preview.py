import os
import tempfile
import unittest

from core.css_preview import (
    build_full_preview_html,
    generate_css_content,
    parse_css_file_to_state,
)

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FONTS_DIR = os.path.join(PROJECT_ROOT, "fonts")


def _sample_state(**overrides):
    base = {
        "font_para": "PT-Astra-Serif_Regular.ttf",
        "font_drop": "PomorskyUnicode.otf",
        "font_title": "PT-Astra-Serif_Regular.ttf",
        "font_author": "PT-Astra-Serif_Regular.ttf",
        "pdf_frame": "0",
        "h1_sz": "160%",
        "h1_cl": "#8b0000",
        "h1_al": "center",
        "auth_sz": "130%",
        "auth_cl": "#222222",
        "auth_al": "center",
        "auth_style": "italic",
        "h2_sz": "135%",
        "h2_cl": "#111111",
        "h2_al": "center",
        "h3_sz": "120%",
        "h3_cl": "#222222",
        "h3_al": "center",
        "h4_sz": "110%",
        "h4_cl": "#333333",
        "h4_al": "left",
        "h5_sz": "105%",
        "h5_cl": "#444444",
        "h5_al": "left",
        "p_align": "justify",
        "text_indent": "1.5em",
        "sub_align": "center",
        "drop_color": "#8b0000",
        "drop_size": "320%",
        "anno_size": "90%",
        "anno_color": "#444444",
        "anno_align": "justify",
        "anno_style": "italic",
        "epi_size": "90%",
        "epi_color": "#555555",
        "epi_align": "right",
        "epi_style": "italic",
        "poem_size": "95%",
        "poem_color": "#333333",
        "poem_align": "left",
        "poem_style": "italic",
        "note_size": "85%",
        "note_color": "#222222",
        "note_bg": "#e6e6fa",
        "note_border": "1px #505050 solid",
        "note_style": "italic",
        "img_align": "center",
        "img_width": "90%",
        "img_cap_sz": "85%",
        "img_cap_cl": "#666666",
        "img_cap_st": "italic",
    }
    base.update(overrides)
    return base


class TestCssPreview(unittest.TestCase):
    def test_generate_and_parse_css_roundtrip(self):
        st = _sample_state(pdf_frame="2px", h1_sz="180%", text_indent="2em")
        css_text = generate_css_content(st, FONTS_DIR)
        self.assertIn('@font-face { font-family: "paragraph";', css_text)
        self.assertIn('-fbc-page-frame: 2px;', css_text)

        with tempfile.TemporaryDirectory() as td:
            css_path = os.path.join(td, "test.css")
            with open(css_path, "w", encoding="utf-8") as f:
                f.write(css_text)
            parsed = parse_css_file_to_state(css_path)

        self.assertEqual(parsed.get("pdf_frame"), "2px")
        self.assertEqual(parsed.get("h1_sz"), "180%")
        self.assertEqual(parsed.get("text_indent"), "2em")
        self.assertEqual(parsed.get("p_align"), "justify")
        self.assertEqual(parsed.get("font_drop"), "PomorskyUnicode.otf")

    def test_none_fonts_omit_font_face_rules(self):
        st = _sample_state(
            font_para="__none__",
            font_drop="__none__",
            font_title="__none__",
            font_author="__none__",
        )
        css_text = generate_css_content(st, FONTS_DIR)
        self.assertNotIn("@font-face", css_text)
        self.assertNotIn('font-family: "paragraph"', css_text)

    def test_build_full_preview_html_sample_and_book_modes(self):
        st = _sample_state()
        fams = {"para": "PT Astra Serif", "title": "PT Astra Serif", "author": "PT Astra Serif", "drop": "Pomorsky Unicode"}

        sample_html = build_full_preview_html(
            st, fams, "SVG", FONTS_DIR, "FBC GUI", "2.6", "По ширине", "По центру",
            for_browser=True, grayscale=True
        )
        self.assertIn("<!DOCTYPE html>", sample_html)
        self.assertIn("grayscale(100%)", sample_html)
        self.assertIn("@font-face", sample_html)

        book_data = {
            "author": "Лев Толстой",
            "title": "Война и мир",
            "series": "Классика #1",
            "cover_data_uri": "data:image/jpeg;base64,AAA",
            "annotation": ["Краткое описание."],
            "epigraph_lines": ["Эпиграф."],
            "epigraph_author": "Автор",
            "chapter_title": "Глава 1",
            "blocks": [("p", "Первый абзац текста."), ("p", "Второй абзац.")],
            "footnote_title": "1",
            "footnote_paras": ["Текст сноски."],
        }
        book_html = build_full_preview_html(
            st, fams, "SVG", FONTS_DIR, "FBC GUI", "2.8.3", "По ширине", "По центру",
            for_browser=False, grayscale=True, book_preview=book_data, dropcaps_enable=True,
            use_web_engine=True,
        )
        self.assertIn("Война и мир", book_html)
        self.assertIn("Глава 1", book_html)
        self.assertIn("Текст сноски.", book_html)
        self.assertIn("book-spread", book_html)
        self.assertIn("cover-page", book_html)
        self.assertIn("title-page", book_html)
        self.assertIn("column-count: 2", book_html)
        self.assertIn("object-fit: cover;", book_html)
        self.assertIn("padding: 0;", book_html)

    def test_preview_isolates_same_family_font_variants(self):
        """Разные файлы одного семейства (Newton15/Bo/It) не должны перезаписывать друг друга в превью."""
        st = _sample_state(
            font_para="Newton15.ttf",
            font_title="Newton15Bo.ttf",
            font_author="Newton15It.ttf",
            font_drop="Lombardina-Initial-One.ttf",
            auth_style="italic",
            anno_style="normal",
        )
        # Qt возвращает одинаковое имя семейства для всех трёх начертаний Newton15
        fams = {
            "para": "Newton15",
            "title": "Newton15",
            "author": "Newton15",
            "drop": "Lombardina Initial One",
        }
        html_out = build_full_preview_html(
            st, fams, "SVG", FONTS_DIR, "FBC GUI", "2.8.3", "По ширине", "По центру",
            for_browser=False, use_web_engine=True,
        )
        self.assertIn('@font-face { font-family: "fbc-para"; src: url("file://', html_out)
        self.assertIn('Newton15.ttf"); font-weight: normal; font-style: normal; }', html_out)
        self.assertIn('@font-face { font-family: "fbc-title"; src: url("file://', html_out)
        self.assertIn('Newton15Bo.ttf"); font-weight: bold; font-style: normal; }', html_out)
        self.assertIn('@font-face { font-family: "fbc-author"; src: url("file://', html_out)
        self.assertIn('Newton15It.ttf"); font-weight: normal; font-style: italic; }', html_out)
        # Курсивный файл автора не должен быть назначен как normal/normal для fbc-para
        self.assertNotIn('font-family: "fbc-para"; src: url("file://' + FONTS_DIR.replace("\\", "/") + '/Newton15It.ttf"); font-weight: normal; font-style: normal;', html_out)

    def test_preview_sanitizes_malicious_cover_mime_and_uri(self):
        from core.fb2_processor import extract_book_preview_data

        fb2_xml = b'<?xml version="1.0" encoding="utf-8"?><FictionBook><description><title-info><book-title>Test</book-title></title-info></description><body><section><p>Hello</p></section></body></FictionBook>'
        preview_data = extract_book_preview_data(
            fb2_xml,
            cover_bytes=b"\xff\xd8\xff",
            cover_mime='image/jpeg" onload="alert(1)',
        )
        self.assertTrue(preview_data["cover_data_uri"].startswith("data:image/jpeg;base64,"))
        self.assertNotIn("onload", preview_data["cover_data_uri"])

        st = _sample_state()
        fams = {"para": "PT Astra Serif", "title": "PT Astra Serif", "author": "PT Astra Serif", "drop": "Pomorsky Unicode"}
        injected_data = dict(preview_data, cover_data_uri='data:image/jpeg;base64,AAA" onerror="alert(1)')
        html_out = build_full_preview_html(
            st, fams, "SVG", FONTS_DIR, "FBC GUI", "2.9", "По ширине", "По центру",
            for_browser=True, book_preview=injected_data,
        )
        self.assertNotIn('" onerror="alert(1)', html_out)
        self.assertIn("&quot; onerror=&quot;alert(1)", html_out)

    def test_preview_font_uri_encodes_spaces_and_page_number_is_2(self):
        with tempfile.TemporaryDirectory() as td:
            spaced_dir = os.path.join(td, "My Fonts #1")
            os.makedirs(spaced_dir, exist_ok=True)
            font_path = os.path.join(spaced_dir, "My Font.ttf")
            with open(font_path, "wb") as fh:
                fh.write(b"TTF")

            st = _sample_state(
                font_para="My Font.ttf",
                font_title="My Font.ttf",
                font_author="My Font.ttf",
                font_drop="__none__",
            )
            fams = {"para": "My Font", "title": "My Font", "author": "My Font", "drop": ""}
            book_data = {
                "author": "Автор",
                "title": "Книга",
                "series": "",
                "cover_data_uri": "data:image/jpeg;base64,AAA",
                "annotation": [],
                "epigraph_lines": [],
                "epigraph_author": "",
                "chapter_title": "Глава 1",
                "blocks": [("p", "Текст.")],
                "footnote_title": "",
                "footnote_paras": [],
            }
            html_out = build_full_preview_html(
                st, fams, "SVG", spaced_dir, "FBC GUI", "2.9.1", "По ширине", "По центру",
                for_browser=False, book_preview=book_data, use_web_engine=True,
            )
            self.assertIn("My%20Fonts%20%231/My%20Font.ttf", html_out)
            self.assertIn('<div class="page-num">2</div>', html_out)
            self.assertNotIn('<div class="page-num">1</div>', html_out)

    def test_install_user_fonts_validates_and_copies(self):
        from core.css_preview import install_user_fonts, is_valid_font_file

        with tempfile.TemporaryDirectory() as td:
            src_dir = os.path.join(td, "src")
            dst_dir = os.path.join(td, "fonts")
            os.makedirs(src_dir, exist_ok=True)

            good_ttf = os.path.join(src_dir, "Good.ttf")
            good_otf = os.path.join(src_dir, "Good.otf")
            bad_magic = os.path.join(src_dir, "Corrupt.ttf")
            bad_ext = os.path.join(src_dir, "Notes.txt")

            with open(good_ttf, "wb") as fh:
                fh.write(b"\x00\x01\x00\x00" + b"\x00" * 16)
            with open(good_otf, "wb") as fh:
                fh.write(b"OTTO" + b"\x00" * 16)
            with open(bad_magic, "wb") as fh:
                fh.write(b"NOTAFONT1234")
            with open(bad_ext, "wb") as fh:
                fh.write(b"\x00\x01\x00\x00" + b"\x00" * 16)

            self.assertTrue(is_valid_font_file(good_ttf))
            self.assertTrue(is_valid_font_file(good_otf))
            self.assertFalse(is_valid_font_file(bad_magic))
            self.assertFalse(is_valid_font_file(bad_ext))

            installed, errors = install_user_fonts([good_ttf, good_otf, bad_magic, bad_ext], dst_dir)
            self.assertEqual(installed, ["Good.ttf", "Good.otf"])
            self.assertEqual([name for name, _ in errors], ["Corrupt.ttf", "Notes.txt"])
            self.assertTrue(os.path.isfile(os.path.join(dst_dir, "Good.ttf")))
            self.assertTrue(os.path.isfile(os.path.join(dst_dir, "Good.otf")))
            self.assertFalse(os.path.exists(os.path.join(dst_dir, "Corrupt.ttf")))


    def test_css_and_preview_sanitization_strips_unsafe_tokens(self):
        from core.css_preview import DEFAULT_CSS_UI_STATE, build_full_preview_html, generate_css_content

        unsafe_state = dict(DEFAULT_CSS_UI_STATE)
        unsafe_state["h1_cl"] = "red; } <bad>"
        unsafe_state["note_bg"] = "url(https://untrusted.example/bg.png)"
        unsafe_state["font_para"] = "../parent/custom.ttf\"; }"

        with tempfile.TemporaryDirectory() as td:
            css = generate_css_content(unsafe_state, td)
            self.assertNotIn("<bad>", css)
            self.assertNotIn("untrusted.example", css)
            self.assertNotIn("../", css)

            html_doc = build_full_preview_html(
                unsafe_state,
                {"para": "Georgia", "title": "Georgia", "author": "Georgia", "drop": "Georgia"},
                "SVG",
                td,
                "FBC GUI",
                "2.10",
                "justify",
                "center",
                for_browser=True,
            )
            self.assertNotIn("<bad>", html_doc)
            self.assertNotIn("untrusted.example", html_doc)
            self.assertIn("Content-Security-Policy", html_doc)
            self.assertIn("default-src 'none'", html_doc)

    def test_native_webview_isolated_preview_staging_excludes_non_fonts(self):
        from pathlib import Path

        from ui.native_webview import _stage_isolated_preview

        with tempfile.TemporaryDirectory() as base_dir, tempfile.TemporaryDirectory() as temp_dir:
            fonts_dir = os.path.join(base_dir, "fonts")
            os.makedirs(fonts_dir, exist_ok=True)
            with open(os.path.join(base_dir, "settings.json"), "w", encoding="utf-8") as fh:
                fh.write('{"secret": "do_not_expose"}')
            with open(os.path.join(fonts_dir, "TestFont.ttf"), "wb") as fh:
                fh.write(b"\x00\x01\x00\x00FONT")
            with open(os.path.join(fonts_dir, "readme.txt"), "w", encoding="utf-8") as fh:
                fh.write("ignore")

            src_uri = Path(fonts_dir).resolve().as_uri().rstrip("/")
            html_in = f'<style>@font-face {{ src: url("{src_uri}/TestFont.ttf"); }}</style>'
            render_path, read_root = _stage_isolated_preview(temp_dir, html_in, base_dir)

            self.assertEqual(read_root, temp_dir)
            self.assertTrue(os.path.isfile(render_path))
            self.assertFalse(os.path.exists(os.path.join(base_dir, ".preview_render.html")))
            self.assertFalse(os.path.exists(os.path.join(temp_dir, "settings.json")))
            self.assertTrue(os.path.isfile(os.path.join(temp_dir, "fonts", "TestFont.ttf")))
            self.assertFalse(os.path.exists(os.path.join(temp_dir, "fonts", "readme.txt")))
            with open(render_path, encoding="utf-8") as fh:
                staged = fh.read()
            self.assertNotIn(src_uri, staged)
            self.assertIn(Path(os.path.join(temp_dir, "fonts")).resolve().as_uri().rstrip("/"), staged)

    def test_kfx_dropcap_css_selectors_and_legacy_upgrade(self):
        from core.css_preview import ensure_kfx_dropcap_css
        from core.fb2.converter import _attach_stylesheet_file

        st = _sample_state(drop_size="3.5em", drop_color="#990000")
        css_text = generate_css_content(st, FONTS_DIR)
        self.assertIn("p.has-dropcap .dropcap, .dropcap, span.dropcaps, span.dropcap {", css_text)
        self.assertIn("p.has-dropcap, .has-dropcap { margin: 0; text-indent: 0; text-align: justify; }", css_text)
        self.assertNotIn("text-indent: 0 !important", css_text)

        # Round-trip parsing of dropcap size & color still works
        with tempfile.TemporaryDirectory() as td:
            css_path = os.path.join(td, "ebook_styles.css")
            with open(css_path, "w", encoding="utf-8") as fh:
                fh.write(css_text)
            parsed = parse_css_file_to_state(css_path)
            self.assertEqual(parsed.get("drop_size"), "3.5em")
            self.assertEqual(parsed.get("drop_color"), "#990000")

        # Legacy CSS without `p.has-dropcap .dropcap` is upgraded automatically (and idempotently)
        legacy_css = (
            ".dropcap, span.dropcaps, span.dropcap {\n"
            "    font-family: \"dropcaps\"; float: left; font-size: 4em;\n"
            "}\n"
            ".has-dropcap, p.has-dropcap { text-indent: 0 !important; text-align: justify; }\n"
        )
        upgraded = ensure_kfx_dropcap_css(legacy_css)
        self.assertIn("p.has-dropcap .dropcap, .dropcap, span.dropcaps, span.dropcap {", upgraded)
        self.assertIn("p.has-dropcap, .has-dropcap { margin: 0; text-indent: 0; text-align: justify; }", upgraded)
        self.assertEqual(ensure_kfx_dropcap_css(upgraded), upgraded)

        # _attach_stylesheet_file applies the upgrade when staging for fbc
        with tempfile.TemporaryDirectory() as td:
            src_dir = os.path.join(td, "src")
            work_dir = os.path.join(td, "work")
            os.makedirs(src_dir, exist_ok=True)
            os.makedirs(work_dir, exist_ok=True)
            with open(os.path.join(src_dir, "ebook_styles.css"), "w", encoding="utf-8") as fh:
                fh.write(legacy_css)
            staged_css = _attach_stylesheet_file(src_dir, None, work_dir)
            self.assertTrue(os.path.isfile(staged_css))
            with open(staged_css, encoding="utf-8") as fh:
                staged_text = fh.read()
            self.assertIn("p.has-dropcap .dropcap, .dropcap, span.dropcaps, span.dropcap {", staged_text)
            self.assertIn("p.has-dropcap, .has-dropcap { margin: 0; text-indent: 0; text-align: justify; }", staged_text)

    def test_parse_ttf_names_truncated_and_install_user_fonts_size_limit(self):
        from unittest.mock import patch

        from core.css_preview import install_user_fonts, parse_ttf_names

        with tempfile.TemporaryDirectory() as td:
            # Усечённый TTF-заголовок с num_tables=50 не должен падать с struct.error
            trunc = os.path.join(td, "truncated.ttf")
            with open(trunc, "wb") as fh:
                fh.write(b"\x00\x01\x00\x00\x00\x32" + b"\x00" * 10)
            self.assertEqual(parse_ttf_names(trunc), {})

            # Проверка лимита размера при установке шрифтов
            big_font = os.path.join(td, "big.ttf")
            with open(big_font, "wb") as fh:
                fh.write(b"\x00\x01\x00\x00" + b"\x00" * 128)
            dst_dir = os.path.join(td, "out_fonts")
            with patch("core.css_preview.MAX_FONT_FILE_BYTES", 64):
                installed, errors = install_user_fonts([big_font], dst_dir)
            self.assertEqual(installed, [])
            self.assertEqual(errors, [("big.ttf", "font_too_large")])

    def test_base_font_size_css_roundtrip_and_sanitization(self):
        # 1. Режим по умолчанию не добавляет font-size в body и обратно парсится как "default"
        st_def = _sample_state(base_font_size="default")
        css_def = generate_css_content(st_def, FONTS_DIR)
        body_line_def = css_def.splitlines()[0]
        self.assertTrue(body_line_def.startswith("body {"))
        self.assertNotIn("font-size:", body_line_def)

        with tempfile.TemporaryDirectory() as td:
            css_path = os.path.join(td, "def.css")
            with open(css_path, "w", encoding="utf-8") as fh:
                fh.write(css_def)
            parsed_def = parse_css_file_to_state(css_path)
        self.assertEqual(parsed_def.get("base_font_size"), "default")

        # 2. Заданный размер в pt записывается в body и корректно восстанавливается при парсинге
        st_14 = _sample_state(base_font_size="14pt")
        css_14 = generate_css_content(st_14, FONTS_DIR)
        body_line_14 = css_14.splitlines()[0]
        self.assertIn("font-size: 14pt;", body_line_14)

        with tempfile.TemporaryDirectory() as td:
            css_path = os.path.join(td, "pt14.css")
            with open(css_path, "w", encoding="utf-8") as fh:
                fh.write(css_14)
            parsed_14 = parse_css_file_to_state(css_path)
        self.assertEqual(parsed_14.get("base_font_size"), "14pt")

        # 3. Некорректные или опасные значения безопасно сбрасываются к "default"
        for bad_val in ("14pt; background: url(https://evil.example/x)", "0pt", "-10pt", "javascript:alert(1)", "huge"):
            css_bad = generate_css_content(_sample_state(base_font_size=bad_val), FONTS_DIR)
            self.assertNotIn("font-size:", css_bad.splitlines()[0], f"Bad value not sanitized: {bad_val}")

    def test_base_font_size_preview_rendering_and_page_reflow(self):
        fams = {"para": "PT Astra Serif", "title": "PT Astra Serif", "author": "PT Astra Serif", "drop": "Pomorsky Unicode"}

        # 1. В режиме образца выбранный размер попадает в CSS превью (rich и fallback) и в сводную таблицу
        st_16 = _sample_state(base_font_size="16pt")
        rich_html = build_full_preview_html(
            st_16, fams, "SVG", FONTS_DIR, "FBC GUI", "2.12.1", "По ширине", "По центру",
            for_browser=True,
        )
        self.assertIn("font-size: 16pt;", rich_html)
        self.assertIn("16pt", rich_html)

        fallback_html = build_full_preview_html(
            st_16, fams, "SVG", FONTS_DIR, "FBC GUI", "2.12.1", "По ширине", "По центру",
            for_browser=False, use_web_engine=False,
        )
        self.assertIn("font-size: 16pt;", fallback_html)

        # 2. В режиме книги увеличение базового шрифта уменьшает число абзацев на 2-й странице
        #    и переносит больше текста на следующий разворот (стр. 3-4)
        blocks = [("p", f"Абзац {i}. " + ("Достаточно длинный текст книжного абзаца для проверки разбиения. " * 4)) for i in range(1, 15)]
        book_data = {
            "author": "Автор",
            "title": "Тест масштабирования",
            "series": "",
            "cover_data_uri": "",
            "annotation": ["Краткая аннотация."],
            "epigraph_lines": [],
            "epigraph_author": "",
            "chapter_title": "Глава 1",
            "blocks": blocks,
            "footnote_title": "",
            "footnote_paras": [],
        }
        html_small = build_full_preview_html(
            _sample_state(base_font_size="10pt"), fams, "SVG", FONTS_DIR, "FBC GUI", "2.12.1",
            "По ширине", "По центру", for_browser=True, book_preview=book_data,
        )
        html_large = build_full_preview_html(
            _sample_state(base_font_size="22pt"), fams, "SVG", FONTS_DIR, "FBC GUI", "2.12.1",
            "По ширине", "По центру", for_browser=True, book_preview=book_data,
        )
        p2_small = html_small.split('<div class="title-page-body">', 1)[1].split('<div class="page-num">2</div>', 1)[0]
        p2_large = html_large.split('<div class="title-page-body">', 1)[1].split('<div class="page-num">2</div>', 1)[0]
        self.assertGreater(p2_small.count("<p "), p2_large.count("<p "))


    def test_css_value_sanitization_blocks_obfuscated_url_and_image_set(self):
        from core.css_preview import _sanitize_css_value

        for payload in (
            'u/**/rl("https://example.invalid/track.png")',
            '\\75 rl("https://example.invalid/track.png")',
            '\\000075rl(https://example.invalid/track.png)',
            'image-set("https://example.invalid/a.png" 1x)',
            '-webkit-image-set(url("https://example.invalid/a.png") 1x)',
            '\\69 mage-set("https://example.invalid/a.png" 1x)',
            '@/**/import "https://example.invalid/x.css"',
        ):
            self.assertEqual(_sanitize_css_value(payload, "fallback"), "fallback", payload)
        self.assertEqual(_sanitize_css_value("#112233", "fallback"), "#112233")

    def test_fallback_preview_sanitizes_ttf_font_family_injection(self):
        from core.css_preview import _prepare_preview_style_context, get_default_css_ui_state

        malicious_families = {
            "para": "BadFont'; background: u/**/rl(https://example.invalid/p); /*",
            "title": "Evil</style><div id=x>bad</div>",
            "author": "\\75 rl(https://example.invalid/a)",
            "drop": "Good Serif",
        }
        ctx = _prepare_preview_style_context(
            get_default_css_ui_state(),
            malicious_families,
            fonts_dir="",
            rich_html=False,
            grayscale=False,
        )
        self.assertNotIn("example.invalid", ctx["para_stack"])
        self.assertNotIn("background", ctx["para_stack"])
        self.assertNotIn("</style>", ctx["title_stack"])
        self.assertNotIn("<div", ctx["title_stack"])
        self.assertNotIn("example.invalid", ctx["author_stack"])
        self.assertIn("'Good Serif', Georgia, serif", ctx["drop_stack"])

    def test_qtwebengine_preview_isolation_and_url_interceptor(self):
        import sys
        import types
        from unittest.mock import patch

        from PyQt6.QtCore import QUrl
        from PyQt6.QtWidgets import QApplication, QWidget

        import ui.native_webview as nw

        _app = QApplication.instance() or QApplication([])

        with tempfile.TemporaryDirectory() as allowed_dir, tempfile.TemporaryDirectory() as other_dir:
            ok_file = os.path.join(allowed_dir, "preview.html")
            font_file = os.path.join(allowed_dir, "fonts", "test.ttf")
            outside_file = os.path.join(other_dir, "secret.txt")
            os.makedirs(os.path.dirname(font_file), exist_ok=True)
            for fp in (ok_file, font_file, outside_file):
                with open(fp, "wb") as fh:
                    fh.write(b"x")

            self.assertTrue(nw._is_preview_url_allowed(QUrl("data:image/png;base64,AAAA"), allowed_dir))
            self.assertTrue(nw._is_preview_url_allowed(QUrl.fromLocalFile(ok_file), allowed_dir))
            self.assertTrue(nw._is_preview_url_allowed(QUrl.fromLocalFile(font_file), allowed_dir))
            self.assertFalse(nw._is_preview_url_allowed(QUrl.fromLocalFile(outside_file), allowed_dir))
            self.assertFalse(nw._is_preview_url_allowed(QUrl("https://example.invalid/a.png"), allowed_dir))
            self.assertFalse(nw._is_preview_url_allowed(QUrl("ftp://example.invalid/x"), allowed_dir))

            recorded = {"attrs": {}, "interceptor": None, "off_the_record": False}

            class _FakeSettings:
                class WebAttribute:
                    LocalContentCanAccessFileUrls = "LocalContentCanAccessFileUrls"
                    LocalContentCanAccessRemoteUrls = "LocalContentCanAccessRemoteUrls"
                    JavascriptEnabled = "JavascriptEnabled"

                def setAttribute(self, attr, val):
                    recorded["attrs"][attr] = val

            class _FakeProfile:
                def __init__(self, *args):
                    recorded["off_the_record"] = (len(args) <= 1 and not isinstance(args[0] if args else None, str))

                def setUrlRequestInterceptor(self, interceptor):
                    recorded["interceptor"] = interceptor

            class _FakePage:
                def __init__(self, profile, parent=None):
                    self._profile = profile
                    self._settings = _FakeSettings()

                def settings(self):
                    return self._settings

            class _FakeInterceptorBase:
                def __init__(self, parent=None):
                    pass

            class _FakeView(QWidget):
                def setPage(self, page):
                    self._page = page

                def setUrl(self, url):
                    self._url = url

                def setHtml(self, html):
                    self._html = html

            fake_core = types.ModuleType("PyQt6.QtWebEngineCore")
            fake_core.QWebEnginePage = _FakePage
            fake_core.QWebEngineProfile = _FakeProfile
            fake_core.QWebEngineSettings = _FakeSettings
            fake_core.QWebEngineUrlRequestInterceptor = _FakeInterceptorBase

            fake_widgets = types.ModuleType("PyQt6.QtWebEngineWidgets")
            fake_widgets.QWebEngineView = _FakeView

            with patch.dict(sys.modules, {"PyQt6.QtWebEngineCore": fake_core, "PyQt6.QtWebEngineWidgets": fake_widgets}):
                w = nw.QtWebEnginePreviewWidget()
                try:
                    self.assertTrue(recorded["off_the_record"])
                    self.assertIs(recorded["attrs"].get("LocalContentCanAccessFileUrls"), False)
                    self.assertIs(recorded["attrs"].get("LocalContentCanAccessRemoteUrls"), False)
                    self.assertIs(recorded["attrs"].get("JavascriptEnabled"), False)
                    self.assertIsNotNone(recorded["interceptor"])

                    w.set_preview_html("<html><body>Preview</body></html>")
                    blocked_flags = []

                    class _FakeReqInfo:
                        def __init__(self, qurl):
                            self._qurl = qurl

                        def requestUrl(self):
                            return self._qurl

                        def block(self, flag):
                            blocked_flags.append(flag)

                    recorded["interceptor"].interceptRequest(_FakeReqInfo(QUrl("https://example.invalid/img.png")))
                    self.assertEqual(blocked_flags, [True])

                    blocked_flags.clear()
                    recorded["interceptor"].interceptRequest(_FakeReqInfo(QUrl.fromLocalFile(outside_file)))
                    self.assertEqual(blocked_flags, [True])

                    blocked_flags.clear()
                    recorded["interceptor"].interceptRequest(_FakeReqInfo(QUrl.fromLocalFile(w._render_path)))
                    self.assertEqual(blocked_flags, [])
                finally:
                    w.close()

    def test_page_and_paragraph_margins_roundtrip_including_negative(self):
        st = _sample_state(
            page_margin_top="-5pt",
            page_margin_bottom="0",
            page_margin_left="-10px",
            page_margin_right="15px",
            p_margin_top="-10pt",
            p_margin_bottom="-10pt",
            p_margin_left="-15pt",
            p_margin_right="-15pt",
        )
        css_text = generate_css_content(st, FONTS_DIR)
        self.assertIn(
            "@page { margin-left: -10px; margin-right: 15px; margin-top: -5pt; margin-bottom: 0;",
            css_text,
        )
        self.assertIn(
            "margin-top: -10pt; margin-bottom: -10pt; margin-left: -15pt; margin-right: -15pt;",
            css_text,
        )

        with tempfile.TemporaryDirectory() as td:
            css_path = os.path.join(td, "margins.css")
            with open(css_path, "w", encoding="utf-8") as fh:
                fh.write(css_text)
            parsed = parse_css_file_to_state(css_path)

        self.assertEqual(parsed.get("page_margin_top"), "-5pt")
        self.assertEqual(parsed.get("page_margin_right"), "15px")
        self.assertEqual(parsed.get("page_margin_bottom"), "0")
        self.assertEqual(parsed.get("page_margin_left"), "-10px")
        self.assertEqual(parsed.get("p_margin_top"), "-10pt")
        self.assertEqual(parsed.get("p_margin_right"), "-15pt")
        self.assertEqual(parsed.get("p_margin_bottom"), "-10pt")
        self.assertEqual(parsed.get("p_margin_left"), "-15pt")

        # Невалидные значения отступов безопасно сбрасываются к дефолтам
        bad_css = generate_css_content(
            _sample_state(
                p_margin_left="10pt; background: url(https://evil.invalid/x)",
                page_margin_top="expression(1)",
            ),
            FONTS_DIR,
        )
        self.assertNotIn("evil.invalid", bad_css)
        self.assertNotIn("expression(", bad_css)

    def test_custom_css_sanitization_roundtrip_and_preview(self):
        from core.css_preview import CUSTOM_CSS_MARKER

        raw_custom = (
            "p.special { margin-left: -12pt; margin-right: -12pt; }\n"
            "@import url('https://evil.invalid/x.css');\n"
            "body { background: expression(alert(1)); }\n"
        )
        st = _sample_state(
            p_margin_top="-10pt",
            p_margin_bottom="-10pt",
            p_margin_left="-15pt",
            p_margin_right="-15pt",
            custom_css=raw_custom,
        )
        css_text = generate_css_content(st, FONTS_DIR)
        self.assertIn(CUSTOM_CSS_MARKER, css_text)
        self.assertIn("p.special { margin-left: -12pt; margin-right: -12pt; }", css_text)
        self.assertNotIn("@import", css_text.lower())
        self.assertNotIn("expression(", css_text.lower())
        self.assertNotIn("evil.invalid", css_text.lower())

        with tempfile.TemporaryDirectory() as td:
            css_path = os.path.join(td, "custom.css")
            with open(css_path, "w", encoding="utf-8") as fh:
                fh.write(css_text)
            parsed = parse_css_file_to_state(css_path)

        self.assertIn("p.special { margin-left: -12pt; margin-right: -12pt; }", parsed.get("custom_css", ""))
        self.assertNotIn(CUSTOM_CSS_MARKER, parsed.get("custom_css", ""))

        fams = {"para": "PT Astra Serif", "title": "PT Astra Serif", "author": "PT Astra Serif", "drop": "Pomorsky Unicode"}
        html_out = build_full_preview_html(
            st, fams, "SVG", FONTS_DIR, "FBC GUI", "2.19.1", "По ширине", "По центру", for_browser=True
        )
        self.assertIn("margin: -10pt -15pt -10pt -15pt;", html_out)
        self.assertIn("p.special { margin-left: -12pt; margin-right: -12pt; }", html_out)

    def test_custom_css_blocks_hex_escape_style_breakout(self):
        from core.css_styles import sanitize_custom_css, sanitize_preset_css

        payload = r"\3c /style\3e \3c img src=x onerror=alert(1)\3e p { color: black; }"
        cleaned_custom = sanitize_custom_css(payload)
        self.assertNotIn("<", cleaned_custom)
        self.assertNotIn(">", cleaned_custom)
        self.assertNotIn("</style>", cleaned_custom.lower())

        preset_css = f"p {{ margin: 0; }}\n/* === CUSTOM CSS === */\n{payload}\n"
        cleaned_preset = sanitize_preset_css(preset_css)
        self.assertNotIn("<", cleaned_preset)
        self.assertNotIn("</style>", cleaned_preset.lower())

        fams = {"para": "PT Astra Serif", "title": "PT Astra Serif", "author": "PT Astra Serif", "drop": "Pomorsky Unicode"}
        html_out = build_full_preview_html(
            _sample_state(custom_css=payload),
            fams,
            "SVG",
            FONTS_DIR,
            "FBC GUI",
            "2.19.1",
            "По ширине",
            "По центру",
            for_browser=True,
        )
        self.assertNotIn("<img src=x", html_out)
        self.assertEqual(html_out.lower().count("</style>"), 1)

    def test_parse_css_shorthand_margins_and_cascade(self):
        css_text = (
            "@page { margin: -5pt 12px; margin-bottom: 0; }\n"
            "p { text-indent: 1.5em; margin: -10pt -15pt -8pt; margin-right: -20pt; }\n"
        )
        with tempfile.TemporaryDirectory() as td:
            css_path = os.path.join(td, "shorthand.css")
            with open(css_path, "w", encoding="utf-8") as fh:
                fh.write(css_text)
            parsed = parse_css_file_to_state(css_path)

        self.assertEqual(parsed.get("page_margin_top"), "-5pt")
        self.assertEqual(parsed.get("page_margin_right"), "12px")
        self.assertEqual(parsed.get("page_margin_bottom"), "0")
        self.assertEqual(parsed.get("page_margin_left"), "12px")

        self.assertEqual(parsed.get("p_margin_top"), "-10pt")
        self.assertEqual(parsed.get("p_margin_right"), "-20pt")
        self.assertEqual(parsed.get("p_margin_bottom"), "-8pt")
        self.assertEqual(parsed.get("p_margin_left"), "-15pt")

    def test_load_preset_file_falls_back_to_css_ui_state_custom_css(self):
        import json

        from core.css_styles import CUSTOM_CSS_MARKER
        from core.presets import load_preset_file

        with tempfile.TemporaryDirectory() as td:
            fp = os.path.join(td, "custom_fallback.fbcpreset.json")
            raw = {
                "schema_version": 1,
                "name": "Custom Fallback",
                "settings": {
                    "css_ui_state": {
                        "custom_css": r"\3c /style\3e p { letter-spacing: 0.02em; }",
                    }
                },
                "css_content": "p { margin-left: -15pt; }\n",
            }
            with open(fp, "w", encoding="utf-8") as fh:
                json.dump(raw, fh)

            loaded = load_preset_file(fp)
            self.assertIn(CUSTOM_CSS_MARKER, loaded["css_content"])
            self.assertIn("letter-spacing: 0.02em;", loaded["css_content"])
            self.assertNotIn("<", loaded["css_content"])

    def test_flush_pending_custom_css_save_runs_when_timer_active(self):
        from ui.controllers.preview_controller import PreviewController

        class _FakeTimer:
            def __init__(self, active):
                self._active = active
                self.stopped = False

            def isActive(self):
                return self._active

            def stop(self):
                self._active = False
                self.stopped = True

        class _Dummy(PreviewController):
            def __init__(self, active):
                self._custom_css_save_timer = _FakeTimer(active)
                self._loading_css = False
                self.saved_count = 0

            def save_visual_css(self, show_alert=False):
                self.saved_count += 1
                return True

        d_active = _Dummy(True)
        d_active.flush_pending_custom_css_save()
        self.assertTrue(d_active._custom_css_save_timer.stopped)
        self.assertEqual(d_active.saved_count, 1)

        d_idle = _Dummy(False)
        d_idle.flush_pending_custom_css_save()
        self.assertEqual(d_idle.saved_count, 0)


if __name__ == "__main__":
    unittest.main()
