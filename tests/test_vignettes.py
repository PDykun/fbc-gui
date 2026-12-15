"""Юнит-тесты для модуля core.vignettes и встроенной коллекции виньеток."""

from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path

from PIL import Image

from core.vignettes import (
    BUILTIN_VIGNETTE_FILENAMES,
    VIGNETTE_PACK_BUILTIN,
    VIGNETTE_PACK_CLASSIC,
    VIGNETTE_PACK_CUSTOM,
    VIGNETTE_PACK_GEOMETRIC,
    VIGNETTE_PACK_MINIMAL,
    VIGNETTE_PACK_NONE,
    VIGNETTE_PACK_SLOTS,
    VIGNETTE_PACK_VINTAGE,
    VIGNETTE_SLOTS,
    VIGNETTE_VALUE_BUILTIN,
    VIGNETTE_VALUE_NONE,
    VignetteSecurityError,
    copy_vignettes_dir_for_work,
    detect_pack_from_slots,
    get_pack_slot_mapping,
    install_user_vignettes,
    is_valid_vignette_file,
    list_available_vignettes,
    normalize_vignette_slot_value,
    normalize_vignettes_map,
    resolve_vignette_file_path,
    sanitize_svg_bytes,
    sanitize_vignette_filename,
)

REPO_ROOT = Path(__file__).resolve().parent.parent
BUNDLED_VIGNETTES_DIR = REPO_ROOT / "vignettes"


class TestBundledVignetteAssets(unittest.TestCase):
    """Проверки встроенного кураторского набора виньеток в репозитории."""

    def test_bundled_assets_and_license_exist_and_validate(self):
        self.assertTrue(BUNDLED_VIGNETTES_DIR.is_dir())
        license_path = BUNDLED_VIGNETTES_DIR / "LICENSE.txt"
        self.assertTrue(license_path.is_file())
        self.assertIn("CC0", license_path.read_text(encoding="utf-8"))

        assets = list_available_vignettes(str(BUNDLED_VIGNETTES_DIR))
        filenames = {asset.filename for asset in assets}
        self.assertEqual(filenames, set(BUILTIN_VIGNETTE_FILENAMES))
        self.assertEqual(len(assets), 20)

        for asset in assets:
            self.assertTrue(asset.is_builtin, msg=f"Expected builtin flag for {asset.filename}")
            self.assertEqual(asset.ext, ".svg")
            self.assertEqual(asset.rel_value, f"vignettes/{asset.filename}")
            self.assertTrue(
                is_valid_vignette_file(asset.abs_path),
                msg=f"Bundled SVG failed validation: {asset.filename}",
            )

    def test_pack_mappings_reference_existing_builtin_files(self):
        for pack_id in (
            VIGNETTE_PACK_CLASSIC,
            VIGNETTE_PACK_MINIMAL,
            VIGNETTE_PACK_VINTAGE,
            VIGNETTE_PACK_GEOMETRIC,
        ):
            mapping = get_pack_slot_mapping(pack_id)
            self.assertEqual(set(mapping.keys()), set(VIGNETTE_SLOTS))
            for slot, val in mapping.items():
                if not val:
                    continue
                resolved = resolve_vignette_file_path(val, str(REPO_ROOT))
                self.assertTrue(
                    os.path.isfile(resolved),
                    msg=f"Pack {pack_id} slot {slot} -> missing file {resolved}",
                )


class TestVignettePacksAndNormalization(unittest.TestCase):
    """Проверки паков, детекции и нормализации слотов."""

    def test_detect_pack_roundtrip(self):
        for pack_id in (
            VIGNETTE_PACK_NONE,
            VIGNETTE_PACK_BUILTIN,
            VIGNETTE_PACK_CLASSIC,
            VIGNETTE_PACK_MINIMAL,
            VIGNETTE_PACK_VINTAGE,
            VIGNETTE_PACK_GEOMETRIC,
        ):
            slots = get_pack_slot_mapping(pack_id)
            self.assertEqual(detect_pack_from_slots(slots), pack_id)

        self.assertEqual(detect_pack_from_slots(None), VIGNETTE_PACK_NONE)
        self.assertEqual(detect_pack_from_slots({}), VIGNETTE_PACK_NONE)

        custom = get_pack_slot_mapping(VIGNETTE_PACK_CLASSIC)
        custom["chapter.end"] = VIGNETTE_VALUE_BUILTIN
        self.assertEqual(detect_pack_from_slots(custom), VIGNETTE_PACK_CUSTOM)

    def test_unknown_pack_returns_empty_mapping(self):
        self.assertEqual(get_pack_slot_mapping("nonexistent_pack"), {s: "" for s in VIGNETTE_SLOTS})
        self.assertEqual(len(VIGNETTE_PACK_SLOTS), 6)

    def test_sanitize_vignette_filename(self):
        self.assertEqual(sanitize_vignette_filename("my_ornament.svg"), "my_ornament.svg")
        self.assertEqual(sanitize_vignette_filename("  pic.PNG  "), "pic.PNG")
        self.assertEqual(sanitize_vignette_filename("флора (1).webp"), "флора (1).webp")
        self.assertEqual(sanitize_vignette_filename("/etc/passwd/pic.PNG"), "")
        self.assertEqual(sanitize_vignette_filename("../evil.svg"), "")
        self.assertEqual(sanitize_vignette_filename("sub\\evil.svg"), "")
        self.assertEqual(sanitize_vignette_filename("note.txt"), "")
        self.assertEqual(sanitize_vignette_filename(".svg"), "")
        self.assertEqual(sanitize_vignette_filename(""), "")

    def test_normalize_vignette_slot_value_and_map(self):
        self.assertEqual(normalize_vignette_slot_value(None), VIGNETTE_VALUE_NONE)
        self.assertEqual(normalize_vignette_slot_value(""), VIGNETTE_VALUE_NONE)
        self.assertEqual(normalize_vignette_slot_value("  builtin  "), VIGNETTE_VALUE_BUILTIN)
        self.assertEqual(normalize_vignette_slot_value("BUILTIN"), VIGNETTE_VALUE_BUILTIN)
        self.assertEqual(
            normalize_vignette_slot_value("vignettes/classic_end.svg"),
            "vignettes/classic_end.svg",
        )
        self.assertEqual(
            normalize_vignette_slot_value("classic_end.svg"),
            "vignettes/classic_end.svg",
        )
        # Path traversal и недопустимые расширения отклоняются
        self.assertEqual(normalize_vignette_slot_value("../secret.svg"), "")
        self.assertEqual(normalize_vignette_slot_value("vignettes/../secret.svg"), "")
        self.assertEqual(normalize_vignette_slot_value("/abs/path/ornament.svg"), "")
        self.assertEqual(normalize_vignette_slot_value("vignettes/script.js"), "")

        normalized = normalize_vignettes_map(
            {
                "book.title_top": "builtin",
                "chapter.end": "classic_end.svg",
                "section.end": "../evil.svg",
                "unknown_slot": "builtin",
            }
        )
        self.assertEqual(set(normalized.keys()), set(VIGNETTE_SLOTS))
        self.assertEqual(normalized["book.title_top"], VIGNETTE_VALUE_BUILTIN)
        self.assertEqual(normalized["chapter.end"], "vignettes/classic_end.svg")
        self.assertEqual(normalized["section.end"], "")
        self.assertNotIn("unknown_slot", normalized)

    def test_resolve_vignette_file_path_rejects_traversal(self):
        with tempfile.TemporaryDirectory() as tmp:
            vdir = Path(tmp) / "vignettes"
            vdir.mkdir()
            valid = vdir / "ok.svg"
            valid.write_text('<svg xmlns="http://www.w3.org/2000/svg"/>', encoding="utf-8")

            resolved = resolve_vignette_file_path("vignettes/ok.svg", tmp)
            self.assertEqual(Path(resolved).resolve(), valid.resolve())
            self.assertEqual(resolve_vignette_file_path("", tmp), "")
            self.assertEqual(resolve_vignette_file_path("builtin", tmp), "")
            self.assertEqual(resolve_vignette_file_path("../outside.svg", tmp), "")
            self.assertEqual(resolve_vignette_file_path("vignettes/../outside.svg", tmp), "")


class TestSvgSanitization(unittest.TestCase):
    """Проверки безопасности SVG-санитайзера."""

    def test_valid_svg_preserved(self):
        raw = (
            b'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 100 20">'
            b'<path d="M0 10 L100 10" stroke="#000" stroke-width="1"/>'
            b'<circle cx="50" cy="10" r="3" fill="#000"/>'
            b"</svg>"
        )
        cleaned = sanitize_svg_bytes(raw)
        text = cleaned.decode("utf-8")
        self.assertIn("path", text)
        self.assertIn("circle", text)

    def test_blocks_xxe_and_doctype(self):
        xxe = (
            b'<?xml version="1.0"?>'
            b'<!DOCTYPE svg [<!ENTITY xxe SYSTEM "file:///etc/passwd">]>'
            b'<svg xmlns="http://www.w3.org/2000/svg"><text>&xxe;</text></svg>'
        )
        with self.assertRaises(VignetteSecurityError):
            sanitize_svg_bytes(xxe)

    def test_blocks_non_svg_root_and_oversize(self):
        with self.assertRaises(VignetteSecurityError):
            sanitize_svg_bytes(b"<html><body>hi</body></html>")
        with self.assertRaises(VignetteSecurityError):
            sanitize_svg_bytes(b"<svg/>", max_bytes=3)

    def test_strips_scripts_events_foreign_object_and_external_refs(self):
        malicious = (
            b'<svg xmlns="http://www.w3.org/2000/svg" xmlns:xlink="http://www.w3.org/1999/xlink" onload="alert(1)">'
            b"<script>alert('xss')</script>"
            b"<foreignObject><body xmlns='http://www.w3.org/1999/xhtml'>bad</body></foreignObject>"
            b"<style>@import url('https://evil.example/a.css'); .a { fill: url(https://evil.example/x); }</style>"
            b'<a href="https://evil.example"><path d="M0 0 L10 10" onclick="evil()"/></a>'
            b'<image xlink:href="https://evil.example/img.png" width="10" height="10"/>'
            b'<rect x="0" y="0" width="10" height="10" style="fill:red; background:url(http://evil.example/b)"/>'
            b"</svg>"
        )
        cleaned = sanitize_svg_bytes(malicious).decode("utf-8")
        self.assertNotIn("script", cleaned.lower())
        self.assertNotIn("foreignobject", cleaned.lower())
        self.assertNotIn("onload", cleaned.lower())
        self.assertNotIn("onclick", cleaned.lower())
        self.assertNotIn("evil.example", cleaned.lower())
        self.assertNotIn("@import", cleaned.lower())
        self.assertIn("rect", cleaned.lower())


class TestInstallAndCopyVignettes(unittest.TestCase):
    """Проверки импорта пользовательских виньеток и копирования в рабочую папку."""

    def test_install_user_vignettes_svg_png_and_rejections(self):
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / "src"
            dst = Path(tmp) / "dst"
            src.mkdir()

            # 1. Валидный SVG с опасным тегом (должен быть очищен при импорте)
            svg_file = src / "ornament.svg"
            svg_file.write_text(
                '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 20 20">'
                "<script>alert(1)</script>"
                '<line x1="0" y1="10" x2="20" y2="10" stroke="#000"/>'
                "</svg>",
                encoding="utf-8",
            )

            # 2. Валидный PNG
            png_file = src / "badge.png"
            Image.new("RGB", (64, 16), color=(0, 0, 0)).save(png_file, format="PNG")

            # 3. Поддельный PNG (неверные magic bytes)
            fake_png = src / "fake.png"
            fake_png.write_bytes(b"NOT_A_PNG_FILE_CONTENT")

            # 4. Неподдерживаемое расширение
            txt_file = src / "readme.txt"
            txt_file.write_text("hello", encoding="utf-8")

            # 5. Пустой SVG
            empty_svg = src / "empty.svg"
            empty_svg.write_bytes(b"")

            # 6. Слишком большой SVG
            big_svg = src / "big.svg"
            big_svg.write_text(
                '<svg xmlns="http://www.w3.org/2000/svg">' + (" " * 5000) + "</svg>",
                encoding="utf-8",
            )

            installed, errors = install_user_vignettes(
                [
                    str(svg_file),
                    str(png_file),
                    str(fake_png),
                    str(txt_file),
                    str(empty_svg),
                    str(big_svg),
                ],
                str(dst),
                max_bytes=4096,
            )

            self.assertEqual(sorted(installed), ["badge.png", "ornament.svg"])
            self.assertEqual(len(errors), 4)

            installed_svg = (dst / "ornament.svg").read_text(encoding="utf-8")
            self.assertNotIn("script", installed_svg.lower())
            self.assertIn("line", installed_svg.lower())
            self.assertTrue(is_valid_vignette_file(str(dst / "ornament.svg")))
            self.assertTrue(is_valid_vignette_file(str(dst / "badge.png")))

    def test_copy_vignettes_dir_for_work(self):
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / "vignettes"
            work = Path(tmp) / "work"
            src.mkdir()
            work.mkdir()

            (src / "valid.svg").write_text(
                '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 10 10"><circle cx="5" cy="5" r="2"/></svg>',
                encoding="utf-8",
            )
            (src / "ignored.txt").write_text("should not be copied", encoding="utf-8")
            (src / "bad.png").write_bytes(b"corrupt")

            copied_dir = copy_vignettes_dir_for_work(str(src), str(work))
            self.assertIsNotNone(copied_dir)
            copied_path = Path(copied_dir)
            self.assertTrue((copied_path / "valid.svg").is_file())
            self.assertFalse((copied_path / "ignored.txt").exists())
            self.assertFalse((copied_path / "bad.png").exists())

            # Если нет валидных файлов — возвращает None
            empty_src = Path(tmp) / "empty_vignettes"
            empty_src.mkdir()
            self.assertIsNone(copy_vignettes_dir_for_work(str(empty_src), str(work / "w2")))

    def test_attach_vignettes_dir_prefers_config_dir_and_copies_without_symlinks(self):
        from core.fb2_processor import _attach_vignettes_dir

        with tempfile.TemporaryDirectory() as tmp:
            base_dir = Path(tmp) / "bundle"
            cfg_dir = Path(tmp) / "user_data"
            work_dir = Path(tmp) / "work"
            (base_dir / "vignettes").mkdir(parents=True)
            (cfg_dir / "vignettes").mkdir(parents=True)
            work_dir.mkdir()

            (base_dir / "vignettes" / "from_base.svg").write_text(
                '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 10 10"><circle cx="5" cy="5" r="2"/></svg>',
                encoding="utf-8",
            )
            (cfg_dir / "vignettes" / "from_user.svg").write_text(
                '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 10 10"><rect width="10" height="10"/></svg>',
                encoding="utf-8",
            )
            cfg_file = cfg_dir / "config.yaml"
            cfg_file.write_text("version: 1\n", encoding="utf-8")

            attached = _attach_vignettes_dir(str(base_dir), str(cfg_file), str(work_dir))
            self.assertIsNotNone(attached)
            self.assertFalse(os.path.islink(attached))
            self.assertTrue((Path(attached) / "from_user.svg").is_file())
            self.assertFalse((Path(attached) / "from_base.svg").exists())

    def test_preview_html_renders_vignettes_in_sample_and_book_modes(self):
        from core.css_preview import build_full_preview_html, get_default_css_ui_state

        st = get_default_css_ui_state()
        slots = get_pack_slot_mapping(VIGNETTE_PACK_CLASSIC)
        slots["section.end"] = VIGNETTE_VALUE_BUILTIN

        # Выключенные виньетки не добавляют .book-vignette
        html_off = build_full_preview_html(
            st,
            {},
            "SVG",
            str(REPO_ROOT / "fonts"),
            "FBC GUI",
            "2.20",
            "По ширине",
            "По центру",
            vignettes_enabled=False,
            vignettes_slots=slots,
            vignettes_base_dir=str(REPO_ROOT),
        )
        self.assertNotIn('class="book-vignette"', html_off)

        # Включённые виньетки рендерятся в режиме образца (SVG data URI + builtin SVG)
        html_on = build_full_preview_html(
            st,
            {},
            "SVG",
            str(REPO_ROOT / "fonts"),
            "FBC GUI",
            "2.20",
            "По ширине",
            "По центру",
            vignettes_enabled=True,
            vignettes_slots=slots,
            vignettes_base_dir=str(REPO_ROOT),
        )
        self.assertIn('class="book-vignette"', html_on)
        self.assertIn("data:image/svg+xml;base64,", html_on)

        # В режиме реальной книги виньетки также рендерятся
        book_preview = {
            "author": "Автор",
            "title": "Книга",
            "chapter_title": "Глава 1",
            "blocks": [("p", "Первый абзац текста книги.")],
        }
        html_book = build_full_preview_html(
            st,
            {},
            "SVG",
            str(REPO_ROOT / "fonts"),
            "FBC GUI",
            "2.20",
            "По ширине",
            "По центру",
            book_preview=book_preview,
            vignettes_enabled=True,
            vignettes_slots=slots,
            vignettes_base_dir=str(REPO_ROOT),
        )
        self.assertIn('class="book-vignette"', html_book)
        self.assertIn("data:image/svg+xml;base64,", html_book)

    def test_end_to_end_fb2cng_conversion_with_vignettes_epub(self):
        import shutil
        import zipfile

        fbc_bin = REPO_ROOT / "fbc"
        if not fbc_bin.is_file():
            self.skipTest("Local fb2cng binary ./fbc not present")

        from core.fb2_processor import convert_book_file
        from core.fbc_yaml_config import update_fbc_config_file

        sample_fb2 = (
            '<?xml version="1.0" encoding="utf-8"?>'
            '<FictionBook xmlns="http://www.gribuser.ru/xml/fictionbook/2.0">'
            "<description><title-info>"
            "<genre>prose_classic</genre>"
            "<author><first-name>Иван</first-name><last-name>Тестов</last-name></author>"
            "<book-title>Книга с виньетками</book-title>"
            "<lang>ru</lang>"
            "</title-info></description>"
            "<body><title><p>Книга с виньетками</p></title>"
            "<section><title><p>Глава 1</p></title>"
            "<p>Первый абзац тестовой книги для проверки встроенных виньеток.</p>"
            "</section></body></FictionBook>"
        )

        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            cfg_path = tmp_path / "config.yaml"
            css_path = tmp_path / "ebook_styles.css"
            shutil.copy2(REPO_ROOT / "config.yaml", cfg_path)
            shutil.copy2(REPO_ROOT / "ebook_styles.css", css_path)
            shutil.copytree(BUNDLED_VIGNETTES_DIR, tmp_path / "vignettes")

            app_settings = {
                "vignettes_enabled": "true",
                "vignettes_pack": VIGNETTE_PACK_CLASSIC,
                "vignettes_slots": get_pack_slot_mapping(VIGNETTE_PACK_CLASSIC),
            }
            self.assertTrue(update_fbc_config_file(str(cfg_path), str(css_path), app_settings))

            fb2_path = tmp_path / "sample.fb2"
            fb2_path.write_text(sample_fb2, encoding="utf-8")
            out_dir = tmp_path / "out"
            out_dir.mkdir()

            created = convert_book_file(
                str(fbc_bin),
                str(cfg_path),
                str(tmp_path),
                {"path": str(fb2_path), "meta": {"title": "Книга с виньетками", "author": "Тестов Иван"}},
                str(out_dir),
                "epub3",
                None,
            )
            epub_files = [p for p in created if p.lower().endswith(".epub")]
            self.assertEqual(len(epub_files), 1)
            with zipfile.ZipFile(epub_files[0], "r") as zf:
                names = zf.namelist()
            svg_entries = [n for n in names if n.lower().endswith(".svg")]
            self.assertGreaterEqual(len(svg_entries), 1, msg=f"Expected SVG vignettes in EPUB, got: {names}")


if __name__ == "__main__":
    unittest.main()
