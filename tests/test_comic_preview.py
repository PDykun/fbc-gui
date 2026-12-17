"""Тесты headless-движка и UI-диалога Comic Preview Studio (Этап 2)."""

from __future__ import annotations

import io
import os
import tempfile
import time
import unittest
import zipfile
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from PIL import Image, ImageDraw
from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import QApplication, QComboBox, QDialog, QPushButton, QTableWidget, QTableWidgetItem

from core.comic_layout import ComicTransformConfig
from core.comic_preview import ComicPreviewSession
from core.i18n import LOCALE, init_locale, tr
from ui.controllers.queue_inspector_mixin import QueueInspectorCleanerMixin
from ui.controllers.queue_table_menus import QueueTableMenusMixin
from ui.dialogs.comic_preview_dialog import ComicPreviewDialog
from ui.theme import PillSelector


def _make_image_bytes(
    width: int,
    height: int,
    *,
    bg: tuple[int, int, int] = (240, 240, 240),
    pattern: str = "solid",
    fmt: str = "JPEG",
) -> bytes:
    img = Image.new("RGB", (width, height), bg)
    draw = ImageDraw.Draw(img)
    if pattern == "spread":
        # Левая и правая половины разного цвета, чтобы отличить порядок RTL / LTR
        draw.rectangle([0, 0, width // 2, height], fill=(30, 80, 180))
        draw.rectangle([width // 2, 0, width, height], fill=(180, 60, 40))
    elif pattern == "webtoon":
        # Несколько цветных панелей с белыми межпанельными промежутками
        panel_h = 300
        gutter = 60
        y = 40
        idx = 0
        while y + panel_h < height:
            color = ((idx * 70) % 200 + 30, (idx * 110) % 200 + 30, (idx * 50) % 200 + 30)
            draw.rectangle([20, y, width - 20, y + panel_h], fill=color)
            y += panel_h + gutter
            idx += 1
    elif pattern == "margins":
        # Белые поля 40px со всех сторон вокруг тёмного прямоугольника
        draw.rectangle([40, 40, width - 41, height - 41], fill=(50, 50, 50))
    elif pattern == "hatching":
        # Мелкая чёрно-белая штриховка (для теста anti-moire)
        for x in range(0, width, 2):
            draw.line([(x, 0), (x, height)], fill=(15, 15, 15))
    else:
        draw.rectangle([width // 6, height // 6, width * 5 // 6, height * 5 // 6], fill=(90, 120, 150))

    buf = io.BytesIO()
    img.save(buf, format=fmt, quality=92)
    return buf.getvalue()


def _create_test_cbz(path: str, *, include_comicinfo: bool = True) -> None:
    with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        if include_comicinfo:
            zf.writestr(
                "ComicInfo.xml",
                '<?xml version="1.0" encoding="utf-8"?><ComicInfo><Title>Test Manga</Title><Manga>Yes</Manga></ComicInfo>',
            )
        # Стр. 0: обложка (обычная вертикальная)
        zf.writestr("001_cover.jpg", _make_image_bytes(600, 900, bg=(220, 220, 220)))
        # Стр. 1: обычная страница с полями
        zf.writestr("002_page.jpg", _make_image_bytes(600, 900, bg=(255, 255, 255), pattern="margins"))
        # Стр. 2: двойной разворот (широкий)
        zf.writestr("003_spread.jpg", _make_image_bytes(1600, 900, pattern="spread"))
        # Стр. 3: обычная страница со штриховкой
        zf.writestr("004_hatch.jpg", _make_image_bytes(600, 900, bg=(255, 255, 255), pattern="hatching"))
        # Стр. 4: длинная вертикальная лента webtoon
        zf.writestr("005_webtoon.jpg", _make_image_bytes(400, 2400, bg=(255, 255, 255), pattern="webtoon"))


class TestComicPreviewSession(unittest.TestCase):
    """Тесты headless-сессии ComicPreviewSession без PyQt6."""

    def setUp(self) -> None:
        self._tmpdir = tempfile.TemporaryDirectory()
        self.cbz_path = os.path.join(self._tmpdir.name, "sample.cbz")
        _create_test_cbz(self.cbz_path)

    def tearDown(self) -> None:
        self._tmpdir.cleanup()

    def test_cbz_open_and_lru_cache(self) -> None:
        with ComicPreviewSession(self.cbz_path) as session:
            self.assertEqual(session.page_count, 5)
            self.assertEqual(session.manga_tag, "Yes")

            raw0 = session.read_raw_page(0)
            self.assertTrue(len(raw0) > 100)
            # Повторное чтение берёт из LRU-кэша
            self.assertEqual(session.read_raw_page(0), raw0)

            # Чтение в контексте и закрытие не падает
        self.assertIsNone(session._zf)

    def test_pseudo_cbr_zip_support(self) -> None:
        cbr_path = os.path.join(self._tmpdir.name, "pseudo.cbr")
        _create_test_cbz(cbr_path)
        with ComicPreviewSession(cbr_path) as session:
            self.assertEqual(session.page_count, 5)
            res = session.render_preview_page(0, ComicTransformConfig(), simulate_eink=False)
            self.assertEqual(len(res.outputs), 1)
            self.assertTrue(res.is_cover)

    def test_spread_split_and_rtl_order(self) -> None:
        with ComicPreviewSession(self.cbz_path) as session:
            cfg_ltr = ComicTransformConfig(spread_mode="split", rtl=False, crop_margins=False, fit_screen=False)
            res_ltr = session.render_preview_page(2, cfg_ltr, simulate_eink=False)
            self.assertTrue(res_ltr.was_split)
            self.assertEqual(len(res_ltr.outputs), 2)

            cfg_rtl = ComicTransformConfig(spread_mode="split", rtl=True, crop_margins=False, fit_screen=False)
            res_rtl = session.render_preview_page(2, cfg_rtl, simulate_eink=False)
            self.assertTrue(res_rtl.was_split)
            self.assertEqual(len(res_rtl.outputs), 2)

            # В LTR первая часть синяя (левая), в RTL первая часть красная (правая)
            img_ltr0 = Image.open(io.BytesIO(res_ltr.outputs[0].processed_bytes)).convert("RGB")
            img_rtl0 = Image.open(io.BytesIO(res_rtl.outputs[0].processed_bytes)).convert("RGB")
            p_ltr = img_ltr0.getpixel((img_ltr0.width // 2, img_ltr0.height // 2))
            p_rtl = img_rtl0.getpixel((img_rtl0.width // 2, img_rtl0.height // 2))
            self.assertGreater(p_ltr[2], p_ltr[0])  # blue > red
            self.assertGreater(p_rtl[0], p_rtl[2])  # red > blue

    def test_spread_merge_consecutive_single_pages(self) -> None:
        cbz2 = os.path.join(self._tmpdir.name, "singles.cbz")
        with zipfile.ZipFile(cbz2, "w") as zf:
            zf.writestr("01.jpg", _make_image_bytes(500, 800))
            zf.writestr("02.jpg", _make_image_bytes(500, 800))
            zf.writestr("03.jpg", _make_image_bytes(500, 800))
        with ComicPreviewSession(cbz2) as s2:
            cfg = ComicTransformConfig(spread_mode="merge", fit_screen=False, crop_margins=False)
            res = s2.render_preview_page(1, cfg, simulate_eink=False)
            self.assertTrue(res.was_merged)
            self.assertEqual(len(res.outputs), 1)
            self.assertGreater(res.outputs[0].width, 800)

    def test_webtoon_slicer(self) -> None:
        with ComicPreviewSession(self.cbz_path) as session:
            cfg = ComicTransformConfig(
                webtoon_mode="auto",
                screen_width=400,
                screen_height=600,
                fit_screen=True,
                crop_margins=False,
            )
            res = session.render_preview_page(4, cfg, simulate_eink=False)
            self.assertTrue(res.was_sliced)
            self.assertGreater(len(res.outputs), 1)

    def test_kaleido3_and_eink_simulation(self) -> None:
        with ComicPreviewSession(self.cbz_path) as session:
            cfg = ComicTransformConfig(
                image_color_profile="eink_kaleido3",
                reduce_rainbow="strong",
                fit_screen=False,
                crop_margins=False,
            )
            res = session.render_preview_page(3, cfg, simulate_eink=True)
            self.assertEqual(len(res.outputs), 1)
            self.assertTrue(bool(res.paper_bg))
            self.assertTrue(len(res.outputs[0].display_bytes) > 0)

    def test_find_next_interesting_page(self) -> None:
        with ComicPreviewSession(self.cbz_path) as session:
            # Со стр. 0 следующая интересная — разворот (стр. 2)
            self.assertEqual(session.find_next_interesting_page(0), 2)
            # Со стр. 2 следующая интересная — webtoon (стр. 4)
            self.assertEqual(session.find_next_interesting_page(2), 4)
            # Со стр. 4 циклический поиск возвращается к стр. 2
            self.assertEqual(session.find_next_interesting_page(4), 2)


class TestComicPreviewDialogUI(unittest.TestCase):
    """Offscreen Qt-тесты диалога ComicPreviewDialog и интеграции в очередь."""

    @classmethod
    def setUpClass(cls) -> None:
        cls._app = QApplication.instance() or QApplication([])
        locales_dir = os.path.join(os.path.dirname(os.path.dirname(__file__)), "locales")
        init_locale(locales_dir, locales_dir)
        LOCALE.set_language("ru")

    def setUp(self) -> None:
        self._tmpdir = tempfile.TemporaryDirectory()
        self.cbz_path = os.path.join(self._tmpdir.name, "ui_sample.cbz")
        _create_test_cbz(self.cbz_path)

    def tearDown(self) -> None:
        self._tmpdir.cleanup()

    @staticmethod
    def _wait_for_render(dlg: ComicPreviewDialog, timeout: float = 4.0) -> None:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            QApplication.processEvents()
            if dlg._last_result is not None and not dlg._workers:
                return
            time.sleep(0.02)

    def test_dialog_renders_switches_modes_and_returns_settings(self) -> None:
        dlg = ComicPreviewDialog(
            None,
            comic_path=self.cbz_path,
            display_name="Test Manga",
            app_settings={
                "screen_width": "1264",
                "screen_height": "1680",
                "comic_spread_mode": "off",
                "comic_webtoon_mode": "off",
                "comic_manga_rtl": "auto",
                "comic_crop_margins": "false",
                "comic_fit_screen": "true",
                "image_color_profile": "eink_kaleido3",
                "comic_kaleido_anti_moire": "auto",
                "jpeg_quality_level": "95",
                "preview_simulate_eink": "true",
            },
        )
        try:
            self._wait_for_render(dlg)
            self.assertIsNotNone(dlg._last_result)
            self.assertIn("600×900", dlg.lbl_metrics.text())

            # Переключение режима До/После -> Только результат (реальный клик по кнопкам PillSelector)
            mode_btns = dlg.view_mode_selector.findChildren(QPushButton)
            self.assertEqual(len(mode_btns), 2)
            mode_btns[1].click()
            QApplication.processEvents()
            self.assertTrue(dlg.orig_box.isHidden())

            mode_btns[0].click()
            QApplication.processEvents()
            self.assertFalse(dlg.orig_box.isHidden())

            # Найти разворот -> переход на стр. 2 (1-based: 3)
            dlg.btn_find_spread.click()
            QApplication.processEvents()
            self.assertEqual(dlg._current_page_idx, 2)
            self.assertEqual(dlg.spin_page.value(), 3)

            # Изменение настроек (split + strong moire + jpeg 85)
            idx_split = dlg.combo_spread.findData("split")
            self.assertGreaterEqual(idx_split, 0)
            dlg.combo_spread.setCurrentIndex(idx_split)
            dlg.moire_selector.set("strong")
            idx_q85 = dlg.combo_jpeg_qual.findData("85")
            dlg.combo_jpeg_qual.setCurrentIndex(idx_q85)

            # Форсируем рендер без ожидания таймера
            dlg._debounce_timer.stop()
            dlg._last_result = None
            dlg._render_now()
            self._wait_for_render(dlg)

            self.assertIsNotNone(dlg._last_result)
            self.assertTrue(dlg._last_result.was_split)
            self.assertFalse(dlg.slice_bar.isHidden())

            applied = dlg.get_applied_settings()
            self.assertEqual(applied["comic_spread_mode"], "split")
            self.assertEqual(applied["comic_kaleido_anti_moire"], "strong")
            self.assertEqual(applied["jpeg_quality_level"], "85")
        finally:
            dlg.close()
            dlg.deleteLater()
            QApplication.processEvents()


class _DummyQueueHost(QueueTableMenusMixin, QueueInspectorCleanerMixin):
    """Минимальный хост очереди для проверки контекстного меню, панели выделения и синхронизации настроек."""

    def __init__(self, files_data: dict, app_settings: dict) -> None:
        self.files_data = files_data
        self.app_settings = app_settings
        self.table = QTableWidget(len(files_data), 1)
        for row, item_id in enumerate(files_data):
            it = QTableWidgetItem(item_id)
            it.setData(Qt.ItemDataRole.UserRole, item_id)
            self.table.setItem(row, 0, it)

        self.selection_action_bar = QPushButton()
        self.lbl_sel_count = QPushButton()
        self.btn_sel_edit = QPushButton()
        self.btn_sel_inspect = QPushButton()
        self.btn_sel_ai = QPushButton()
        self.btn_sel_omnibus = QPushButton()

        # Виджеты настроек для проверки синхронизации
        self.comic_manga_rtl_selector = PillSelector([("A", "auto"), ("L", "ltr"), ("R", "rtl")], default="auto")
        self.comic_webtoon_mode_selector = PillSelector([("O", "off"), ("A", "auto"), ("F", "force")], default="off")
        self.comic_crop_margins_selector = PillSelector([("O", "false"), ("I", "true")], default="false")
        self.comic_fit_screen_selector = PillSelector([("O", "false"), ("I", "true")], default="true")
        self.comic_kaleido_anti_moire_selector = PillSelector(
            [("O", "off"), ("A", "auto"), ("L", "light"), ("S", "strong")], default="auto"
        )
        self.comic_spread_mode_cb = QComboBox()
        for val in ("off", "split", "rotate", "split_and_keep", "merge"):
            self.comic_spread_mode_cb.addItem(val, val)
        self.image_color_profile_cb = QComboBox()
        for val in ("none", "eink_bw", "eink_kaleido3"):
            self.image_color_profile_cb.addItem(val, val)
        self.jpeg_qual_cb = QComboBox()
        self.jpeg_qual_cb.addItems(["75", "80", "85", "90", "92", "95", "100"])
        self.btn_preview_simulate_eink = QPushButton()
        self.btn_preview_simulate_eink.setCheckable(True)

        self.save_app_settings = MagicMock()
        self._notify_success = MagicMock()
        self.convert_selected = MagicMock()
        self.convert_cbr_rows_to_cbz = MagicMock()
        self.inspect_book_row = MagicMock()
        self.clean_books_rows = MagicMock()
        self.edit_book_row = MagicMock()
        self.batch_edit_rows = MagicMock()
        self.lookup_book_metadata_row = MagicMock()
        self.reload_metadata_from_file_rows = MagicMock()
        self.apply_library_metadata_rows = MagicMock()
        self.open_cover_studio_rows = MagicMock()
        self.open_xray_dialog_row = MagicMock()
        self.open_audiobook_dialog_row = MagicMock()
        self.save_rows_to_source = MagicMock()
        self.organize_fb2_rows = MagicMock()
        self.merge_omnibus_rows = MagicMock()
        self.autonumber_series_rows = MagicMock()
        self.move_selected_rows = MagicMock()
        self.remove_book_rows = MagicMock()

    def _rows_can_reload_meta_from_file(self, rows) -> bool:
        return False

    def _rows_can_apply_library_meta(self, rows) -> bool:
        return False

    def cleanup(self) -> None:
        for attr in (
            "table",
            "selection_action_bar",
            "lbl_sel_count",
            "btn_sel_edit",
            "btn_sel_inspect",
            "btn_sel_ai",
            "btn_sel_omnibus",
            "comic_manga_rtl_selector",
            "comic_webtoon_mode_selector",
            "comic_crop_margins_selector",
            "comic_fit_screen_selector",
            "comic_kaleido_anti_moire_selector",
            "comic_spread_mode_cb",
            "image_color_profile_cb",
            "jpeg_qual_cb",
            "btn_preview_simulate_eink",
        ):
            w = getattr(self, attr, None)
            if w is not None:
                w.close()
                w.deleteLater()
        QApplication.processEvents()


class TestComicPreviewQueueIntegration(unittest.TestCase):
    """Тесты интеграции Comic Preview в контекстное меню, панель действий и сохранение настроек."""

    @classmethod
    def setUpClass(cls) -> None:
        cls._app = QApplication.instance() or QApplication([])

    def test_context_menu_and_selection_bar_for_comic_vs_fb2(self) -> None:
        files_data = {
            "comic1": {"path": "/tmp/a.cbz", "source_format": "cbz", "display_name": "Comic A"},
            "comic2": {"path": "/tmp/b.cbr", "source_format": "cbr", "display_name": "Comic B"},
            "fb2_1": {"path": "/tmp/c.fb2", "source_format": "fb2", "display_name": "Book C"},
        }
        host = _DummyQueueHost(files_data, {"output_format": "epub"})
        try:
            # 1 комикс -> есть ctx_comic_preview и кнопка sel_comic_preview
            specs_comic = host._build_table_context_menu_spec([0], 0, "comic1")
            labels_comic = [s.label for s in specs_comic if not s.separator]
            self.assertIn(tr("converter.ctx_comic_preview"), labels_comic)

            host._update_selection_action_bar([0])
            self.assertFalse(host.btn_sel_inspect.isHidden())
            self.assertEqual(host.btn_sel_inspect.text(), tr("converter.sel_comic_preview"))

            # 2 комикса -> нет ctx_comic_preview, кнопка скрыта
            specs_two = host._build_table_context_menu_spec([0, 1], 0, None)
            labels_two = [s.label for s in specs_two if not s.separator]
            self.assertNotIn(tr("converter.ctx_comic_preview"), labels_two)

            host._update_selection_action_bar([0, 1])
            self.assertTrue(host.btn_sel_inspect.isHidden())

            # 1 FB2 -> нет ctx_comic_preview, кнопка показывает Инспектор
            specs_fb2 = host._build_table_context_menu_spec([2], 2, "fb2_1")
            labels_fb2 = [s.label for s in specs_fb2 if not s.separator]
            self.assertNotIn(tr("converter.ctx_comic_preview"), labels_fb2)
            self.assertIn(tr("converter.ctx_inspect"), labels_fb2)

            host._update_selection_action_bar([2])
            self.assertFalse(host.btn_sel_inspect.isHidden())
            self.assertEqual(host.btn_sel_inspect.text(), tr("converter.sel_inspect"))
        finally:
            host.cleanup()

    def test_open_comic_preview_row_applies_settings_and_syncs_widgets(self) -> None:
        files_data = {
            "comic1": {
                "path": "/tmp/a.cbz",
                "source_format": "cbz",
                "display_name": "Comic A",
                "meta": {"manga": "Yes"},
            },
        }
        settings = {
            "comic_spread_mode": "off",
            "comic_webtoon_mode": "off",
            "comic_manga_rtl": "auto",
            "comic_crop_margins": "false",
            "comic_fit_screen": "true",
            "image_color_profile": "none",
            "image_color_profile_custom": True,
            "comic_kaleido_anti_moire": "auto",
            "jpeg_quality_level": "95",
            "preview_simulate_eink": "false",
        }
        host = _DummyQueueHost(files_data, settings)
        try:
            fake_applied = {
                "comic_manga_rtl": "rtl",
                "comic_spread_mode": "split",
                "comic_webtoon_mode": "force",
                "comic_crop_margins": "true",
                "comic_fit_screen": "false",
                "image_color_profile": "eink_kaleido3",
                "comic_kaleido_anti_moire": "strong",
                "jpeg_quality_level": "85",
                "preview_simulate_eink": "true",
            }
            fake_dlg = SimpleNamespace(
                exec=lambda: QDialog.DialogCode.Accepted,
                get_applied_settings=lambda: fake_applied,
                deleteLater=lambda: None,
            )
            with patch("ui.controllers.queue_inspector_mixin.ComicPreviewDialog", return_value=fake_dlg):
                res = host.open_comic_preview_row(0, "comic1")

            self.assertEqual(res, fake_applied)
            self.assertEqual(host.app_settings["comic_spread_mode"], "split")
            self.assertEqual(host.app_settings["comic_kaleido_anti_moire"], "strong")
            self.assertEqual(host.app_settings["jpeg_quality_level"], "85")
            self.assertNotIn("image_color_profile_custom", host.app_settings)

            self.assertEqual(host.comic_manga_rtl_selector.get(), "rtl")
            self.assertEqual(host.comic_webtoon_mode_selector.get(), "force")
            self.assertEqual(host.comic_crop_margins_selector.get(), "true")
            self.assertEqual(host.comic_fit_screen_selector.get(), "false")
            self.assertEqual(host.comic_kaleido_anti_moire_selector.get(), "strong")
            self.assertEqual(host.comic_spread_mode_cb.currentData(), "split")
            self.assertEqual(host.image_color_profile_cb.currentData(), "eink_kaleido3")
            self.assertEqual(host.jpeg_qual_cb.currentText(), "85")
            self.assertTrue(host.btn_preview_simulate_eink.isChecked())
            host.save_app_settings.assert_called_once()
            host._notify_success.assert_called_once()
        finally:
            host.cleanup()


if __name__ == "__main__":
    unittest.main()
