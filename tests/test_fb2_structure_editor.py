import base64
import unittest

from core.fb2.diagnostics import inspect_fb2
from core.fb2.structure_editor import StructureEditorSession

_TINY_PNG_B64 = base64.b64encode(
    b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01"
    b"\x08\x02\x00\x00\x00\x90wS\xde\x00\x00\x00\x0cIDATx\x9cc```\x00\x00"
    b"\x00\x04\x00\x01\xf6\x178U\x00\x00\x00\x00IEND\xaeB`\x82"
).decode("ascii")


def _sample_structured_fb2() -> bytes:
    return f"""<?xml version="1.0" encoding="utf-8"?>
<FictionBook xmlns="http://www.gribuser.ru/xml/fictionbook/2.0" xmlns:l="http://www.w3.org/1999/xlink">
  <description>
    <title-info>
      <genre>sf</genre>
      <author><first-name>Иван</first-name><last-name>Иванов</last-name></author>
      <book-title>Структура книги</book-title>
      <lang>ru</lang>
    </title-info>
  </description>
  <body>
    <section>
      <title><p>Глава 1</p></title>
      <p>Первый абзац первой главы.</p>
      <p>Второй абзац первой главы.</p>
      <subtitle>Подглава 1.2</subtitle>
      <p>Третий абзац после подзаголовка.</p>
    </section>
    <section>
      <title><p>Глава 2</p></title>
      <p>Текст второй главы.</p>
      <image l:href="#img2.png"/>
    </section>
    <section>
      <title><p>Глава 3</p></title>
      <p>Текст третьей главы.</p>
    </section>
  </body>
  <binary id="img2.png" content-type="image/png">{_TINY_PNG_B64}</binary>
</FictionBook>
""".encode()


class TestFb2StructureEditor(unittest.TestCase):
    def test_rename_merge_split_and_undo(self):
        sess = StructureEditorSession(_sample_structured_fb2())
        self.assertEqual(sess.get_section_count(), 3)
        self.assertFalse(sess.is_modified)
        self.assertFalse(sess.can_undo)

        # 1. Переименование главы 1
        s1 = sess.rename_section("s1", "Пролог")
        self.assertEqual(s1, "s1")
        self.assertTrue(sess.is_modified)
        self.assertEqual(sess.get_tree()[0].title, "Пролог")

        # 2. Разбиение главы 1 по <subtitle> «Подглава 1.2» (автоподхват заголовка)
        blocks = sess.get_tree()[0].blocks
        sub_blk = next(b for b in blocks if b.tag == "subtitle")
        self.assertTrue(sub_blk.is_splittable)
        new_sid = sess.split_section("s1", sub_blk.child_index, new_title="")
        self.assertIsNotNone(new_sid)
        tree = sess.get_tree()
        self.assertEqual(len(tree), 4)
        self.assertEqual([n.title for n in tree], ["Пролог", "Подглава 1.2", "Глава 2", "Глава 3"])
        self.assertEqual(tree[0].paragraph_count, 2)
        self.assertEqual(tree[1].paragraph_count, 1)

        # 3. Склейка «Подглава 1.2» обратно в «Пролог»
        merged_sid = sess.merge_with_previous("s2")
        self.assertEqual(merged_sid, "s1")
        self.assertEqual([n.title for n in sess.get_tree()], ["Пролог", "Глава 2", "Глава 3"])
        self.assertEqual(sess.get_tree()[0].paragraph_count, 3)

        # 4. Откат до исходного состояния через Undo
        self.assertTrue(sess.undo())
        self.assertEqual(len(sess.get_tree()), 4)
        self.assertTrue(sess.undo())
        self.assertEqual(len(sess.get_tree()), 3)
        self.assertTrue(sess.undo())
        self.assertEqual(sess.get_tree()[0].title, "Глава 1")
        self.assertFalse(sess.is_modified)

    def test_demote_promote_move_and_delete_orphan_binary(self):
        sess = StructureEditorSession(_sample_structured_fb2())

        # Вкладываем Главу 2 внутрь Главы 1 (проза Главы 1 должна безопасно обернуться в дочернюю <section>)
        demoted_id = sess.demote_section("s2")
        self.assertIsNotNone(demoted_id)
        tree = sess.get_tree()
        self.assertEqual(len(tree), 2)
        self.assertEqual(tree[0].title, "Глава 1")
        self.assertTrue(tree[0].has_children)
        self.assertEqual(len(tree[0].children), 2)
        self.assertEqual(tree[0].children[1].title, "Глава 2")

        # Поднимаем Главу 2 обратно на верхний уровень
        promoted_id = sess.promote_section(tree[0].children[1].section_id)
        self.assertIsNotNone(promoted_id)
        top_titles = [n.title for n in sess.get_tree()]
        self.assertEqual(top_titles, ["Глава 1", "Глава 2", "Глава 3"])

        # Перемещаем Главу 3 вверх (до Главы 2)
        ch3_id = sess.get_tree()[2].section_id
        moved_id = sess.move_section(ch3_id, -1)
        self.assertIsNotNone(moved_id)
        self.assertEqual([n.title for n in sess.get_tree()], ["Глава 1", "Глава 3", "Глава 2"])

        # Удаляем Главу 2 (с единственной ссылкой на img2.png) — бинарник должен удалиться
        ch2_id = sess.get_tree()[2].section_id
        self.assertTrue(sess.delete_section(ch2_id, remove_orphan_binaries=True))
        out_xml = sess.to_xml_bytes()
        self.assertNotIn(b"img2.png", out_xml)
        self.assertIn(b'<FictionBook xmlns="http://www.gribuser.ru/xml/fictionbook/2.0"', out_xml)
        self.assertNotIn(b"<ns0:FictionBook", out_xml)

        # Последнюю оставшуюся верхнеуровневую секцию удалить нельзя
        self.assertTrue(sess.delete_section(sess.get_tree()[1].section_id))
        self.assertEqual(len(sess.get_tree()), 1)
        self.assertFalse(sess.delete_section(sess.get_tree()[0].section_id))


class TestInspectorStructureEditorUi(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from PyQt6.QtWidgets import QApplication

        cls._app = QApplication.instance() or QApplication([])

    def test_inspector_toc_editor_controls_and_apply(self):
        from ui.dialogs.inspector import BookInspectorDialog

        xml_bytes = _sample_structured_fb2()
        report = inspect_fb2(xml_bytes)
        dlg = BookInspectorDialog(
            None,
            "sample.fb2",
            report,
            source_format="FB2",
            spam_matches=[],
            content_modified=False,
            xml_bytes=xml_bytes,
        )
        try:
            self.assertEqual(dlg.toc_tree.topLevelItemCount(), 3)
            self.assertFalse(dlg.btn_apply_clean.isEnabled())
            self.assertFalse(dlg.btn_toc_undo.isEnabled())

            # Выбираем вторую главу и склеиваем с первой
            dlg.toc_tree.setCurrentItem(dlg.toc_tree.topLevelItem(1))
            self.assertTrue(dlg.btn_toc_merge_prev.isEnabled())
            dlg._on_toc_merge_prev()

            self.assertEqual(dlg.toc_tree.topLevelItemCount(), 2)
            self.assertTrue(dlg.btn_toc_undo.isEnabled())
            self.assertTrue(dlg.btn_apply_clean.isEnabled())
            self.assertTrue(dlg.btn_save_clean.isEnabled())

            dlg._on_apply_clean_clicked()
            self.assertEqual(dlg.clean_action, "apply_queue")
            self.assertTrue(dlg.toc_modified)
            self.assertIsNotNone(dlg.edited_xml_bytes)
            self.assertEqual(dlg.selected_match_ids, [])
            self.assertIn(b'<FictionBook xmlns="http://www.gribuser.ru/xml/fictionbook/2.0"', dlg.edited_xml_bytes)
        finally:
            dlg.deleteLater()


if __name__ == "__main__":
    unittest.main()
