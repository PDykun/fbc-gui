import base64
import json
import os
import tempfile
import unittest
import zipfile

from core.config import cleanup_stale_temp_dirs
from core.fb2.cleaner import (
    apply_batch_spam_cleanup,
    apply_spam_cleanup,
    cleanup_session_cleaned_dir,
    export_cleaned_fb2,
    save_cleaned_xml_to_source,
    scan_books_for_spam_batch,
    scan_fb2_for_spam,
    write_session_cleaned_fb2,
)
from core.fb2.cleaner_rules import (
    get_bundled_cleaner_rules_dir,
    is_safe_regex_pattern,
    load_cleaner_rules,
    sync_bundled_cleaner_rules,
)
from core.fb2.converter import should_skip_existing_conversion
from core.fb2.diagnostics import inspect_fb2
from core.fb2.xml_io import get_book_xml
from core.undo_commands import snapshot_book_state

_TINY_PNG_B64 = base64.b64encode(
    b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01"
    b"\x08\x02\x00\x00\x00\x90wS\xde\x00\x00\x00\x0cIDATx\x9cc```\x00\x00"
    b"\x00\x04\x00\x01\xf6\x178U\x00\x00\x00\x00IEND\xaeB`\x82"
).decode("ascii")


def _build_sample_fb2(extra_sections="", extra_annotation="", extra_binaries=""):
    return f"""<?xml version="1.0" encoding="utf-8"?>
<FictionBook xmlns="http://www.gribuser.ru/xml/fictionbook/2.0" xmlns:l="http://www.w3.org/1999/xlink">
  <description>
    <title-info>
      <genre>sf_fantasy</genre>
      <author><first-name>Иван</first-name><last-name>Петров</last-name></author>
      <book-title>Тестовая книга</book-title>
      <annotation>
        <p>Захватывающее начало приключений в далёкой галактике.</p>
        {extra_annotation}
      </annotation>
      <coverpage><image l:href="#cover.png"/></coverpage>
      <lang>ru</lang>
    </title-info>
  </description>
  <body>
    <section>
      <title><p>Глава 1</p></title>
      <p>Скачано с сайта royallib.com — бесплатная электронная библиотека.</p>
      <p>Настоящий первый абзац художественного текста книги.</p>
      <image l:href="#story_img.png"/>
    </section>
    <section>
      <title><p>Глава 2</p></title>
      <p>Продолжение сюжета с героями и событиями.</p>
      <p>Приятного чтения!</p>
    </section>
    {extra_sections}
  </body>
  <binary id="cover.png" content-type="image/png">{_TINY_PNG_B64}</binary>
  <binary id="story_img.png" content-type="image/png">{_TINY_PNG_B64}</binary>
  {extra_binaries}
</FictionBook>
""".encode()


class TestFb2CleanerRules(unittest.TestCase):
    def test_builtin_rules_load_and_valid(self):
        bundled_dir = get_bundled_cleaner_rules_dir()
        self.assertTrue(os.path.isdir(bundled_dir))
        rules = load_cleaner_rules()
        self.assertGreaterEqual(len(rules), 15)
        ids = [r.id for r in rules]
        self.assertEqual(len(ids), len(set(ids)), "Duplicate rule IDs in builtin_rules.json")
        for r in rules:
            ok, reason = is_safe_regex_pattern(r.pattern)
            self.assertTrue(ok, f"Rule {r.id} failed safety check: {reason}")
            self.assertTrue(r.localized_name("ru"))
            self.assertTrue(r.localized_name("en"))

    def test_redos_and_invalid_regex_rejected(self):
        self.assertFalse(is_safe_regex_pattern("")[0])
        self.assertFalse(is_safe_regex_pattern("[unclosed")[0])
        self.assertFalse(is_safe_regex_pattern(r"(a+)+$")[0])
        self.assertFalse(is_safe_regex_pattern(r"(\w*)*foo")[0])
        self.assertFalse(is_safe_regex_pattern(r"(abc)\1")[0])
        self.assertFalse(is_safe_regex_pattern("a" * 600)[0])
        self.assertTrue(is_safe_regex_pattern(r"(?i)скачано\s+с\s+сайта")[0])

    def test_user_rules_merge_and_sync(self):
        with tempfile.TemporaryDirectory() as td:
            dst = sync_bundled_cleaner_rules(get_bundled_cleaner_rules_dir(), td)
            self.assertIsNotNone(dst)
            self.assertTrue(os.path.isfile(dst))

            user_fp = os.path.join(td, "user_rules.json")
            with open(user_fp, "w", encoding="utf-8") as fh:
                json.dump(
                    {
                        "schema_version": 1,
                        "rules": [
                            {"id": "ru_happy_reading_footer_para", "enabled": False},
                            {
                                "id": "custom_test_watermark",
                                "name_ru": "Пользовательский штамп",
                                "name_en": "Custom stamp",
                                "category": "site_watermark",
                                "scope": "paragraph",
                                "position": "any",
                                "max_chars": 200,
                                "confidence": "high",
                                "enabled": True,
                                "pattern": r"(?i)CUSTOM_SPAM_MARKER",
                            },
                        ],
                    },
                    fh,
                    ensure_ascii=False,
                )

            rules = load_cleaner_rules(bundled_path=dst, user_rules_path=user_fp)
            by_id = {r.id: r for r in rules}
            self.assertFalse(by_id["ru_happy_reading_footer_para"].enabled)
            self.assertIn("custom_test_watermark", by_id)
            self.assertFalse(by_id["custom_test_watermark"].is_builtin)


class TestFb2CleanerEngine(unittest.TestCase):
    def tearDown(self):
        cleanup_session_cleaned_dir()

    def test_scan_and_apply_removes_spam_and_orphan_binaries(self):
        promo_section = """
        <section>
          <title><p>Бесплатный фрагмент</p></title>
          <p>Спасибо, что скачали бесплатный фрагмент книги!</p>
          <p>Полную версию этой книги вы можете купить на сайте ЛитРес.</p>
          <image l:href="#promo_banner.png"/>
        </section>
        """
        promo_anno = "<p>Скачано с сайта royallib.com бесплатно.</p>"
        promo_bin = f'<binary id="promo_banner.png" content-type="image/png">{_TINY_PNG_B64}</binary>'
        xml_bytes = _build_sample_fb2(
            extra_sections=promo_section,
            extra_annotation=promo_anno,
            extra_binaries=promo_bin,
        )

        matches = scan_fb2_for_spam(xml_bytes, lang="ru")
        scopes = {m.scope for m in matches}
        self.assertIn("section", scopes)
        self.assertIn("paragraph", scopes)
        self.assertIn("annotation", scopes)

        # Выбираем только high-confidence совпадения (medium «Приятного чтения!» не трогаем)
        high_ids = [m.match_id for m in matches if m.confidence == "high"]
        self.assertGreaterEqual(len(high_ids), 3)

        cleaned_bytes, stats = apply_spam_cleanup(
            xml_bytes,
            high_ids,
            matches=matches,
            remove_orphan_binaries=True,
        )
        cleaned_text = cleaned_bytes.decode("utf-8")

        self.assertEqual(stats["removed_sections"], 1)
        self.assertGreaterEqual(stats["removed_paragraphs"], 1)
        self.assertEqual(stats["removed_annotation_paragraphs"], 1)
        self.assertEqual(stats["removed_orphan_binaries"], 1)

        # Спам и рекламный баннер удалены
        self.assertNotIn("бесплатный фрагмент", cleaned_text)
        self.assertNotIn("royallib.com", cleaned_text)
        self.assertNotIn("promo_banner.png", cleaned_text)

        # Художественный текст, обложка, сюжетная иллюстрация и невыбранный medium-абзац сохранены
        self.assertIn("Настоящий первый абзац художественного текста", cleaned_text)
        self.assertIn("cover.png", cleaned_text)
        self.assertIn("story_img.png", cleaned_text)
        self.assertIn("Приятного чтения!", cleaned_text)

    def test_max_chars_guard_protects_real_chapter(self):
        long_story = "Это большая художественная глава. " * 150
        long_chapter = f"""
        <section>
          <title><p>Глава 3</p></title>
          <p>{long_story}</p>
          <p>Герой сказал: «Спасибо, что скачали бесплатный фрагмент» — и рассмеялся.</p>
        </section>
        """
        xml_bytes = _build_sample_fb2(extra_sections=long_chapter)
        matches = scan_fb2_for_spam(xml_bytes, lang="ru")
        section_matches = [m for m in matches if m.scope == "section"]
        self.assertEqual(section_matches, [], "Long real chapter must never match section spam rule")

    def test_nonstandard_namespace_serializes_without_ns0_prefix(self):
        import xml.etree.ElementTree as ET

        from core.fb2.xml_io import serialize_fb2_root

        # Нестандартный namespace (FB2 2.1 / https), который раньше давал <ns0:FictionBook> и ошибку fbc
        fb2_21 = _build_sample_fb2().replace(
            b"http://www.gribuser.ru/xml/fictionbook/2.0",
            b"http://www.gribuser.ru/xml/fictionbook/2.1",
        )
        matches = scan_fb2_for_spam(fb2_21, lang="ru")
        high_ids = [m.match_id for m in matches if m.confidence == "high"]
        self.assertGreaterEqual(len(high_ids), 1)
        cleaned_bytes, _stats = apply_spam_cleanup(fb2_21, high_ids, matches=matches)
        self.assertNotIn(b"<ns0:FictionBook", cleaned_bytes)
        self.assertIn(b'<FictionBook xmlns="http://www.gribuser.ru/xml/fictionbook/2.1"', cleaned_bytes)

        # Смешанное дерево: элемент без namespace внутри namespaced-корня
        root = ET.fromstring(fb2_21)
        ET.SubElement(root, "custom-unnamespaced").text = "ok"
        mixed_bytes = serialize_fb2_root(root)
        self.assertNotIn(b"<ns0:FictionBook", mixed_bytes)
        self.assertIn(b'<FictionBook xmlns="http://www.gribuser.ru/xml/fictionbook/2.1"', mixed_bytes)

    def test_opds_import_and_render_do_not_corrupt_fb2_default_namespace(self):
        import xml.etree.ElementTree as ET

        from core import opds_feed

        # Сериализация OPDS и OpenSearch не должна ломать default namespace для FB2
        opds_xml = opds_feed.render_root_feed("/test", queue_count=1)
        self.assertIn(b'<feed xmlns="http://www.w3.org/2005/Atom"', opds_xml)
        self.assertNotIn(b"<ns0:feed", opds_xml)

        opensearch_xml = opds_feed.render_opensearch_xml("/test")
        self.assertIn(b"<OpenSearchDescription ", opensearch_xml)
        self.assertNotIn(b"<ns0:OpenSearchDescription", opensearch_xml)

        # Искусственно имитируем перезапись default namespace сторонним модулем
        saved_map = dict(ET._namespace_map)
        try:
            ET.register_namespace("", "urn:fbc:test:other-default-ns")
            std_fb2 = _build_sample_fb2()
            matches = scan_fb2_for_spam(std_fb2, lang="ru")
            high_ids = [m.match_id for m in matches if m.confidence == "high"]
            self.assertGreaterEqual(len(high_ids), 1)
            cleaned_bytes, _stats = apply_spam_cleanup(std_fb2, high_ids, matches=matches)
            self.assertTrue(cleaned_bytes.startswith(b"<?xml"))
            self.assertIn(b'<FictionBook xmlns="http://www.gribuser.ru/xml/fictionbook/2.0"', cleaned_bytes)
            self.assertNotIn(b"<ns0:FictionBook", cleaned_bytes)
        finally:
            ET._namespace_map.clear()
            ET._namespace_map.update(saved_map)

    def test_author_today_chapter_tail_notes_detected_and_removed(self):
        chapters = """
        <section>
          <title><p>Глава 1</p></title>
          <p>Герой шагнул в портал и оказался на площади древнего города.</p>
          <p>Ветер донёс запах озона и далёкий звон колоколов.</p>
          <p>- * *</p>
          <p>От автора:</p>
          <p>Дорогие читатели!</p>
          <p>Напоминаю, что начиная с сегодняшнего дня мы вновь переходим на ежедневный режим выкладки. Пока никаких выходных!:)</p>
          <p>Не забудьте добавить книгу в библиотеку и подписаться на автора, чтобы не пропустить обновления. Ну и конечно же, прошу не забывать ставить лайки и оставлять комментарии!</p>
          <p>💖 Еще раз благодарю вас за поддержку! 💖</p>
        </section>
        <section>
          <title><p>Глава 2</p></title>
          <p>Во второй главе герои встретились со стражниками у северных ворот.</p>
          <empty-line/>
          <subtitle>* * *</subtitle>
          <p>От автора:</p>
          <p>Дорогие читатели!</p>
          <p>В ожидании продолжения рекомендую свой собственный цикл «Истинный дворянин». Цикл полностью закончен! Надеюсь, вам понравятся приключения Владимира Соколова и Тосика:)</p>
          <p>Прошу: https://author.today/reader/235589/2118956</p>
        </section>
        <section>
          <title><p>Глава 3</p></title>
          <p>В третьей главе отряд переправился через реку перед самым рассветом.</p>
          <p>- * *</p>
          <p>От автора:</p>
          <p>Дорогие читатели!</p>
          <p>В ожидании продолжения рекомендую свой собственный цикл «Самоцветы». Цикл полностью закончен! Это мой первый цикл, можно сказать, проба пера. Однако, на мой взгляд, получилось довольно-таки неплохо.</p>
          <p>Крепкая дружба и верность, приключения и непримиримые враги… В этой истории есть все это и еще немного больше. В первой книге большое количество бесплатных глав для ознакомления, так что прошу приступать к чтению. Надеюсь, вам понравятся приключения Макса Соболева:)</p>
          <p>Прошу: https://author.today/reader/165861/1378278</p>
        </section>
        <section>
          <title><p>Глава 11</p></title>
          <p>Клинок блеснул в темноте, и поединок завершился в одно мгновение.</p>
          <p>- * *</p>
          <p>От автора:</p>
          <p>Дорогие мои читатели! Очень скромный автор просит вас поставить лайк тех, кто дошел уже до конца 11 главы, но этого не сделал. Вас так много читает, а лайков (сердечек) как-то меньше, поэтому я просто уверен, что многие попросту забыли про него) Я знаю, такое очень часто бывает))</p>
          <p>💖 Спасибо вам огромное! Благодарю за поддержку! 💖</p>
        </section>
        <section>
          <title><p>Глава 12</p></title>
          <p>Он сложил письмо и перечитал последнюю приписку от сестры.</p>
          <p>P.S. Я скоро вернусь домой, береги себя.</p>
        </section>
        """
        xml_bytes = f"""<?xml version="1.0" encoding="utf-8"?>
<FictionBook xmlns="http://www.gribuser.ru/xml/fictionbook/2.0">
  <description>
    <title-info>
      <author><last-name>Автор</last-name></author>
      <book-title>Сетевой роман</book-title>
      <lang>ru</lang>
    </title-info>
  </description>
  <body>
    {chapters}
  </body>
</FictionBook>
""".encode()

        matches = scan_fb2_for_spam(xml_bytes, lang="ru")
        tail_matches = [m for m in matches if m.scope == "chapter_tail"]
        self.assertEqual(len(tail_matches), 4)
        self.assertEqual([m.chapter_title for m in tail_matches], ["Глава 1", "Глава 2", "Глава 3", "Глава 11"])
        for m in tail_matches:
            self.assertEqual(m.confidence, "high")
            self.assertEqual(m.rule_id, "ru_author_note_chapter_tail")
            self.assertGreaterEqual(len(m.extra_element_paths), 3)
            self.assertTrue(m.context_before)

        # Нет дублирующих paragraph-совпадений внутри уже найденных chapter_tail блоков
        self.assertEqual(len(matches), 4)

        cleaned_bytes, stats = apply_spam_cleanup(
            xml_bytes,
            [m.match_id for m in tail_matches],
            matches=matches,
        )
        cleaned_text = cleaned_bytes.decode("utf-8")
        self.assertEqual(stats["removed_chapter_tails"], 4)
        self.assertEqual(stats["total_removed"], 4)

        # Все обращения «От автора», ссылки, разделители и серединные абзацы рекламы удалены
        for unwanted in (
            "От автора:",
            "ежедневный режим выкладки",
            "Истинный дворянин",
            "Самоцветы",
            "Крепкая дружба и верность",
            "Очень скромный автор",
            "author.today",
            "- * *",
            "* * *",
        ):
            self.assertNotIn(unwanted, cleaned_text)

        # Художественный текст всех 5 глав и сюжетный P.S. в главе 12 полностью сохранены
        for kept in (
            "Герой шагнул в портал",
            "Ветер донёс запах озона",
            "Во второй главе герои встретились",
            "В третьей главе отряд переправился",
            "Клинок блеснул в темноте",
            "P.S. Я скоро вернусь домой, береги себя.",
        ):
            self.assertIn(kept, cleaned_text)

    def test_session_overlay_and_conversion_skip_guard(self):
        with tempfile.TemporaryDirectory() as td:
            src_fb2 = os.path.join(td, "book.fb2")
            out_epub = os.path.join(td, "book.epub")
            orig_xml = _build_sample_fb2()
            with open(src_fb2, "wb") as fh:
                fh.write(orig_xml)
            with open(out_epub, "wb") as fh:
                fh.write(b"dummy epub")

            data = {
                "path": src_fb2,
                "archive_entry": None,
                "meta": {"title": "Тестовая книга"},
                "orig_meta": {"title": "Тестовая книга"},
                "cover_modified": False,
            }
            self.assertTrue(should_skip_existing_conversion(data, td, "book.epub"))

            matches = scan_fb2_for_spam(orig_xml, lang="ru")
            high_ids = [m.match_id for m in matches if m.confidence == "high"]
            cleaned_xml, stats = apply_spam_cleanup(orig_xml, high_ids, matches=matches)
            ovl_path = write_session_cleaned_fb2(cleaned_xml, item_id="item1", revision=1)
            self.assertTrue(os.path.isfile(ovl_path))

            data["cleaned_xml_path"] = ovl_path
            data["content_modified"] = True
            data["clean_summary"] = stats

            self.assertFalse(should_skip_existing_conversion(data, td, "book.epub"))
            loaded = get_book_xml(data)
            self.assertEqual(loaded, cleaned_xml)

            snap = snapshot_book_state(data)
            self.assertEqual(snap["cleaned_xml_path"], ovl_path)
            self.assertTrue(snap["content_modified"])

            # Проверка, что cleanup_stale_temp_dirs очищает устаревшие fbc_clean_*
            stale_dir = os.path.join(td, "fbc_clean_99999_old")
            os.makedirs(stale_dir)
            old_ts = 1_000_000
            os.utime(stale_dir, (old_ts, old_ts))
            removed = cleanup_stale_temp_dirs(max_age_sec=60, temp_root=td)
            self.assertEqual(removed, 1)
            self.assertFalse(os.path.exists(stale_dir))

    def test_save_cleaned_to_source_fb2_and_zip_and_export(self):
        orig_xml = _build_sample_fb2()
        matches = scan_fb2_for_spam(orig_xml, lang="ru")
        high_ids = [m.match_id for m in matches if m.confidence == "high"]
        cleaned_xml, _ = apply_spam_cleanup(orig_xml, high_ids, matches=matches)

        with tempfile.TemporaryDirectory() as td:
            # 1. Plain .fb2
            fb2_path = os.path.join(td, "plain.fb2")
            with open(fb2_path, "wb") as fh:
                fh.write(orig_xml)
            data_fb2 = {
                "path": fb2_path,
                "meta": {"title": "Тестовая книга", "last": "Петров"},
                "cover_bytes": b"x",
                "content_modified": True,
                "cleaned_xml_path": "tmp.fb2",
            }
            updates = save_cleaned_xml_to_source(data_fb2, cleaned_xml, mutate=True)
            self.assertFalse(updates["content_modified"])
            self.assertEqual(updates["cleaned_xml_path"], "")
            with open(fb2_path, "rb") as fh:
                self.assertEqual(fh.read(), cleaned_xml)

            # 2. .fb2.zip
            zip_path = os.path.join(td, "archive.fb2.zip")
            with zipfile.ZipFile(zip_path, "w") as zf:
                zf.writestr("inner.fb2", orig_xml)
                zf.writestr("readme.txt", b"keep me")
            data_zip = {
                "path": zip_path,
                "archive_entry": "inner.fb2",
                "meta": {"title": "Тестовая книга", "last": "Петров"},
                "cover_bytes": b"x",
            }
            save_cleaned_xml_to_source(data_zip, cleaned_xml, mutate=True)
            with zipfile.ZipFile(zip_path, "r") as zf:
                self.assertEqual(zf.read("inner.fb2"), cleaned_xml)
                self.assertEqual(zf.read("readme.txt"), b"keep me")

            # 3. Export standalone .fb2
            exp_path = os.path.join(td, "exported.fb2")
            res_path = export_cleaned_fb2(cleaned_xml, exp_path)
            self.assertTrue(os.path.isfile(res_path))
            with open(res_path, "rb") as fh:
                self.assertEqual(fh.read(), cleaned_xml)

    def test_batch_scan_and_apply_all_high_and_selected_modes(self):
        import threading

        xml_high_and_med = _build_sample_fb2()
        xml_med_only = xml_high_and_med.replace(
            "Скачано с сайта royallib.com — бесплатная электронная библиотека.".encode(),
            "Обычный абзац без рекламы.".encode(),
        )
        xml_clean = xml_med_only.replace("Приятного чтения!".encode(), "Конец главы.".encode())

        with tempfile.TemporaryDirectory() as td:
            p1 = os.path.join(td, "b1.fb2")
            p2 = os.path.join(td, "b2.fb2")
            p3 = os.path.join(td, "b3.fb2")
            for fp, raw in ((p1, xml_high_and_med), (p2, xml_med_only), (p3, xml_clean)):
                with open(fp, "wb") as fh:
                    fh.write(raw)

            targets = [
                ("1", {"path": p1, "display_name": "b1.fb2", "meta": {"title": "Книга 1", "last": "А1"}}, 1),
                ("2", {"path": p2, "display_name": "b2.fb2", "meta": {"title": "Книга 2", "last": "А2"}}, 1),
                ("3", {"path": p3, "display_name": "b3.fb2", "meta": {"title": "Книга 3", "last": "А3"}}, 1),
            ]

            prog_events = []
            scan_res = scan_books_for_spam_batch(
                targets,
                lang="ru",
                progress_callback=lambda cur, tot, name: prog_events.append((cur, tot, name)),
            )
            self.assertEqual(len(prog_events), 3)
            self.assertEqual(scan_res["books_with_matches"], 2)
            self.assertGreaterEqual(scan_res["total_matches"], 3)
            self.assertEqual(scan_res["errors"], [])

            # Отмена до старта прерывает сканирование
            cancel_ev = threading.Event()
            cancel_ev.set()
            cancelled_scan = scan_books_for_spam_batch(targets, cancel_event=cancel_ev)
            self.assertEqual(cancelled_scan["items"], [])

            # Режим 'high': очищается только книга 1, книги 2 (medium) и 3 (чистая) пропущены
            res_high = apply_batch_spam_cleanup(targets, mode="high", lang="ru")
            self.assertEqual(len(res_high["cleaned_items"]), 1)
            self.assertEqual(res_high["cleaned_items"][0]["item_id"], "1")
            self.assertEqual(res_high["skipped_clean"], 2)
            ovl1 = res_high["cleaned_items"][0]["overlay_path"]
            with open(ovl1, "rb") as fh:
                ovl1_txt = fh.read().decode("utf-8")
            self.assertNotIn("royallib.com", ovl1_txt)
            self.assertIn("Приятного чтения!", ovl1_txt)

            # Режим 'all': очищаются книги 1 и 2, книга 3 пропущена
            res_all = apply_batch_spam_cleanup(targets, mode="all", lang="ru")
            self.assertEqual([c["item_id"] for c in res_all["cleaned_items"]], ["1", "2"])
            self.assertEqual(res_all["skipped_clean"], 1)
            with open(res_all["cleaned_items"][1]["overlay_path"], "rb") as fh:
                ovl2_txt = fh.read().decode("utf-8")
            self.assertNotIn("Приятного чтения!", ovl2_txt)

            # Режим 'selected' с save_to_source=True обновляет исходный файл b2.fb2
            m2 = scan_res["items"][1]["matches"]
            res_sel = apply_batch_spam_cleanup(
                targets,
                mode="selected",
                selected_by_item_id={"2": [m2[0].match_id]},
                matches_by_item_id={"2": m2},
                save_to_source=True,
                lang="ru",
            )
            self.assertEqual([c["item_id"] for c in res_sel["cleaned_items"]], ["2"])
            with open(p2, "rb") as fh:
                self.assertNotIn("Приятного чтения!", fh.read().decode("utf-8"))


class TestBookInspectorCleanerUi(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from PyQt6.QtWidgets import QApplication

        cls._app = QApplication.instance() or QApplication([])

    def test_inspector_dialog_cleaner_tab_and_selection(self):
        from ui.dialogs.inspector import BookInspectorDialog

        xml_bytes = _build_sample_fb2()
        report = inspect_fb2(xml_bytes)
        matches = scan_fb2_for_spam(xml_bytes, lang="ru")
        high_ids = [m.match_id for m in matches if m.confidence == "high"]

        dlg = BookInspectorDialog(
            None,
            "sample.fb2",
            report,
            source_format="FB2",
            spam_matches=matches,
            content_modified=False,
        )
        try:
            self.assertEqual(dlg.tabs.count(), 5)
            self.assertEqual(dlg.cleaner_list.count(), len(matches))
            self.assertEqual(dlg._checked_match_ids, set(high_ids))
            self.assertTrue(dlg.btn_apply_clean.isEnabled())
            self.assertTrue(dlg.btn_save_clean.isEnabled())
            self.assertFalse(dlg.btn_reset_clean.isVisible())

            # Снятие всех галочек отключает кнопку «Применить к очереди»
            dlg._clear_selected_matches()
            self.assertEqual(len(dlg._checked_match_ids), 0)
            self.assertFalse(dlg.btn_apply_clean.isEnabled())

            # Выбор надёжных возвращает прежний набор
            dlg._select_high_confidence_matches()
            self.assertEqual(dlg._checked_match_ids, set(high_ids))

            dlg._on_apply_clean_clicked()
            self.assertEqual(dlg.clean_action, "apply_queue")
            self.assertEqual(dlg.selected_match_ids, high_ids)
        finally:
            dlg.deleteLater()

    def test_inspector_dialog_epub_uses_export_action(self):
        from ui.dialogs.inspector import BookInspectorDialog

        xml_bytes = _build_sample_fb2()
        report = inspect_fb2(xml_bytes)
        matches = scan_fb2_for_spam(xml_bytes, lang="ru")
        dlg = BookInspectorDialog(
            None,
            "book.epub",
            report,
            source_format="EPUB",
            spam_matches=matches,
            content_modified=True,
        )
        try:
            self.assertTrue(dlg.btn_repair.isHidden())
            self.assertFalse(dlg.btn_reset_clean.isHidden())
            dlg._on_save_or_export_clean_clicked()
            self.assertEqual(dlg.clean_action, "export_fb2")
        finally:
            dlg.deleteLater()

    def test_inspector_cleaner_medium_only_select_all_and_toggle(self):
        from PyQt6.QtCore import Qt

        from ui.dialogs.common import ItemViewCheckboxProxyStyle
        from ui.dialogs.inspector import BookInspectorDialog

        xml_bytes = _build_sample_fb2()
        report = inspect_fb2(xml_bytes)
        all_matches = scan_fb2_for_spam(xml_bytes, lang="ru")
        medium_only = [m for m in all_matches if m.confidence != "high"]
        self.assertGreaterEqual(len(medium_only), 1)

        dlg = BookInspectorDialog(
            None,
            "medium.fb2",
            report,
            source_format="FB2",
            spam_matches=medium_only,
            content_modified=False,
        )
        try:
            self.assertIsInstance(dlg._cleaner_list_style, ItemViewCheckboxProxyStyle)
            self.assertEqual(len(dlg._checked_match_ids), 0)
            self.assertTrue(dlg.btn_clean_select_all.isEnabled())
            self.assertFalse(dlg.btn_clean_select_high.isEnabled())
            self.assertFalse(dlg.btn_clean_unselect_all.isEnabled())
            self.assertFalse(dlg.btn_apply_clean.isEnabled())

            # Кнопка «Выбрать все» выбирает все найденные (включая medium)
            dlg._select_all_matches()
            self.assertEqual(dlg._checked_match_ids, {m.match_id for m in medium_only})
            self.assertTrue(dlg.btn_clean_unselect_all.isEnabled())
            self.assertTrue(dlg.btn_apply_clean.isEnabled())

            # Двойной клик по строке переключает чекбокс
            first_item = dlg.cleaner_list.item(0)
            self.assertEqual(first_item.checkState(), Qt.CheckState.Checked)
            dlg._toggle_cleaner_item(first_item)
            self.assertEqual(first_item.checkState(), Qt.CheckState.Unchecked)
            self.assertNotIn(medium_only[0].match_id, dlg._checked_match_ids)
        finally:
            dlg.deleteLater()

    def test_inspector_bottom_buttons_do_not_clip_under_theme(self):
        from ui.dialogs.inspector import BookInspectorDialog

        qss_path = os.path.join(
            os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
            "themes",
            "modern_light.qss",
        )
        with open(qss_path, encoding="utf-8") as fh:
            qss = fh.read()

        xml_bytes = _build_sample_fb2()
        report = inspect_fb2(xml_bytes)
        matches = scan_fb2_for_spam(xml_bytes, lang="ru")
        dlg = BookInspectorDialog(
            None,
            "sample.fb2",
            report,
            source_format="FB2",
            spam_matches=matches,
            content_modified=True,
        )
        try:
            dlg.setStyleSheet(qss)
            dlg.ensurePolished()
            dlg.layout().activate()
            dlg.show()
            self._app.processEvents()
            for btn in (
                dlg.btn_repair,
                dlg.btn_debug,
                dlg.btn_reset_clean,
                dlg.btn_save_clean,
                dlg.btn_apply_clean,
                dlg.btn_close,
            ):
                if not btn.isHidden():
                    self.assertGreaterEqual(
                        btn.width(),
                        btn.sizeHint().width(),
                        f"Button '{btn.text()}' clipped: width={btn.width()} < sizeHint={btn.sizeHint().width()}",
                    )
        finally:
            dlg.close()
            dlg.deleteLater()

    def test_batch_cleaner_dialog_tabs_selection_and_source_guard(self):
        from ui.dialogs.inspector import BatchCleanerDialog

        xml_bytes = _build_sample_fb2()
        matches = scan_fb2_for_spam(xml_bytes, lang="ru")
        scan_items = [
            {
                "item_id": "1",
                "display_name": "clean.fb2",
                "title": "Чистая книга",
                "source_format": "FB2",
                "matches": [],
                "error": "",
            },
            {
                "item_id": "2",
                "display_name": "spam.fb2",
                "title": "Книга со спамом",
                "source_format": "FB2",
                "matches": matches,
                "error": "",
            },
            {
                "item_id": "3",
                "display_name": "book.epub",
                "title": "EPUB книга",
                "source_format": "EPUB",
                "matches": matches,
                "error": "",
            },
        ]
        dlg = BatchCleanerDialog(None, scan_items)
        try:
            from ui.dialogs.common import SegmentedTabBar

            self.assertEqual(dlg.tabs.count(), 3)
            self.assertIsInstance(dlg.tabs.tabBar(), SegmentedTabBar)
            self.assertTrue(dlg.tabs.tabBar().usesScrollButtons())
            # Первая вкладка с находками (индекс 1) открывается автоматически
            self.assertEqual(dlg.tabs.currentIndex(), 1)
            # По умолчанию отмечены high-совпадения в книгах 2 и 3 (EPUB -> В исходник отключена)
            sel_init = dlg.get_selected_by_item_id()
            self.assertEqual(set(sel_init.keys()), {"2", "3"})
            self.assertTrue(dlg.btn_apply.isEnabled())
            self.assertFalse(dlg.btn_save_source.isEnabled())

            # Снимаем выбор в книге 3 (EPUB) -> остаётся только FB2 книга 2 -> В исходник активна
            dlg._panels[2][1].clear_selection()
            self.assertEqual(set(dlg.get_selected_by_item_id().keys()), {"2"})
            self.assertTrue(dlg.btn_save_source.isEnabled())

            # Глобальная кнопка «Выбрать все (везде)» выбирает все совпадения в обеих книгах
            dlg._select_all_across_books()
            sel_all = dlg.get_selected_by_item_id()
            self.assertEqual(len(sel_all["2"]), len(matches))
            self.assertEqual(len(sel_all["3"]), len(matches))
            self.assertFalse(dlg.btn_save_source.isEnabled())

            # Глобальная «Снять всё (везде)» отключает Apply
            dlg._clear_all_across_books()
            self.assertEqual(dlg.get_selected_by_item_id(), {})
            self.assertFalse(dlg.btn_apply.isEnabled())

            # Возвращаем надёжные и подтверждаем Apply
            dlg._select_high_across_books()
            dlg._on_apply_clicked()
            self.assertEqual(dlg.clean_action, "apply_queue")
            self.assertTrue(dlg.remove_orphan_binaries)
        finally:
            dlg.deleteLater()

    def test_queue_controller_batch_clean_single_undo_and_lan_sync(self):
        from unittest.mock import patch

        from PyQt6.QtCore import Qt
        from PyQt6.QtGui import QUndoStack
        from PyQt6.QtWidgets import QTableWidget, QTableWidgetItem

        from ui.controllers.queue_controller import QueueController

        class _FakeBatchHost(QueueController):
            def __init__(self):
                self.app_settings = {"output_format": "epub2"}
                self.undo_stack = QUndoStack()
                self.lan_syncs = 0
                self.files_data = {
                    "1": {
                        "path": "/tmp/b1.fb2",
                        "display_name": "b1.fb2",
                        "meta": {"title": "B1", "last": "A1", "first": "", "mid": "", "series": "", "num": ""},
                        "converted_outputs": ["/tmp/b1.epub"],
                    },
                    "2": {
                        "path": "/tmp/b2.fb2",
                        "display_name": "b2.fb2",
                        "meta": {"title": "B2", "last": "A2", "first": "", "mid": "", "series": "", "num": ""},
                        "converted_outputs": ["/tmp/b2.epub"],
                    },
                }
                self.table = QTableWidget(2, 9)
                for row_i, iid in enumerate(("1", "2")):
                    it0 = QTableWidgetItem(self.files_data[iid]["display_name"])
                    it0.setData(Qt.ItemDataRole.UserRole, iid)
                    self.table.setItem(row_i, 0, it0)

            def is_lan_server_running(self):
                return True

            def sync_lan_server_queue_snapshot(self):
                self.lan_syncs += 1

            def on_table_selection_changed(self):
                pass

        host = _FakeBatchHost()
        batch_res = {
            "cleaned_items": [
                {
                    "item_id": "1",
                    "display_name": "b1.fb2",
                    "action": "apply_queue",
                    "overlay_path": "/tmp/ovl1.fb2",
                    "rev": 1,
                    "stats": {"total_removed": 2, "removed_orphan_binaries": 0},
                },
                {
                    "item_id": "2",
                    "display_name": "b2.fb2",
                    "action": "apply_queue",
                    "overlay_path": "/tmp/ovl2.fb2",
                    "rev": 1,
                    "stats": {"total_removed": 1, "removed_orphan_binaries": 1},
                },
            ],
            "skipped_clean": 0,
            "errors": [],
            "total_removed": 3,
            "total_orphans": 1,
            "save_to_source": False,
        }
        with patch("ui.controllers.queue_controller.show_themed_message") as mock_msg:
            host._apply_batch_clean_results(batch_res, mode="all", total_targets=2)
            mock_msg.assert_called_once()

        self.assertEqual(host.undo_stack.count(), 1)
        self.assertTrue(host.files_data["1"]["content_modified"])
        self.assertTrue(host.files_data["2"]["content_modified"])
        self.assertEqual(host.files_data["1"]["converted_outputs"], [])
        self.assertEqual(host.files_data["2"]["converted_outputs"], [])
        self.assertGreaterEqual(host.lan_syncs, 1)

        # Один Undo откатывает сразу обе книги
        host.undo_stack.undo()
        self.assertFalse(host.files_data["1"]["content_modified"])
        self.assertFalse(host.files_data["2"]["content_modified"])
        self.assertEqual(host.files_data["1"]["cleaned_xml_path"], "")
        self.assertEqual(host.files_data["2"]["cleaned_xml_path"], "")


if __name__ == "__main__":
    unittest.main()
