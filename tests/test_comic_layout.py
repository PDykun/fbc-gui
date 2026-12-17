"""Тесты headless-конвейера раскладки страниц комиксов: развороты, webtoon-нарезка, пересчёт закладок и E2E."""

from __future__ import annotations

import io
import os
import tempfile
import unittest
import zipfile
from unittest.mock import patch

from core.comic_converter import convert_comic_file
from core.comic_layout import (
    ComicTransformConfig,
    build_comic_transform_config,
    can_merge_portrait_pages,
    find_spread_split_x,
    is_double_spread,
    is_webtoon_strip,
    merge_portrait_pages,
    open_comic_image_safely,
    remap_bookmarks,
    rotate_spread_image,
    slice_webtoon_strip,
    split_spread_image,
    transform_comic_page,
    transform_comic_pages_sequence,
)
from core.fb2.common import HAS_PIL

if HAS_PIL:
    from PIL import Image, ImageDraw


def _img_to_jpeg_bytes(img, quality: int = 95) -> bytes:
    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=quality)
    return buf.getvalue()


def _make_solid_jpeg(width: int, height: int, color: tuple[int, int, int]) -> bytes:
    im = Image.new("RGB", (width, height), color)
    try:
        return _img_to_jpeg_bytes(im)
    finally:
        im.close()


def _make_two_half_spread(width: int = 400, height: int = 200, gutter_x: int | None = None) -> Image.Image:
    """Создаёт разворот: левая половина красная, правая синяя (с опциональным светлым корешком)."""
    im = Image.new("RGB", (width, height), (255, 255, 255))
    draw = ImageDraw.Draw(im)
    split = width // 2 if gutter_x is None else gutter_x
    draw.rectangle((0, 0, split - 1, height - 1), fill=(210, 40, 40))
    draw.rectangle((split, 0, width - 1, height - 1), fill=(40, 60, 210))
    if gutter_x is not None:
        # Добавляем горизонтальные полосы контента на обеих страницах, чтобы однородным был только корешок
        for y in range(0, height, 8):
            draw.line((0, y, split - 1, y), fill=(40, 10, 10), width=2)
            draw.line((split, y, width - 1, y), fill=(10, 15, 40), width=2)
        draw.rectangle((gutter_x - 2, 0, gutter_x + 2, height - 1), fill=(255, 255, 255))
    return im


def _mean_rgb(img_bytes: bytes) -> tuple[float, float, float]:
    with Image.open(io.BytesIO(img_bytes)) as im:
        rgb = im.convert("RGB")
        px = list(rgb.getdata())
        n = max(1, len(px))
        return (
            sum(p[0] for p in px) / n,
            sum(p[1] for p in px) / n,
            sum(p[2] for p in px) / n,
        )


@unittest.skipUnless(HAS_PIL, "Pillow is required for comic layout tests")
class TestComicLayout(unittest.TestCase):
    def test_build_comic_transform_config_defaults_and_normalization(self):
        cfg = build_comic_transform_config({})
        self.assertEqual(cfg.spread_mode, "off")
        self.assertEqual(cfg.webtoon_mode, "off")
        self.assertEqual(cfg.reduce_rainbow, "auto")
        self.assertFalse(cfg.crop_margins)
        self.assertTrue(cfg.fit_screen)

        cfg_invalid = build_comic_transform_config(
            {
                "comic_spread_mode": "unknown",
                "comic_webtoon_mode": "invalid",
                "comic_kaleido_anti_moire": "bogus",
                "screen_width": "bad",
                "screen_height": "bad",
            }
        )
        self.assertEqual(cfg_invalid.spread_mode, "off")
        self.assertEqual(cfg_invalid.webtoon_mode, "off")
        self.assertEqual(cfg_invalid.reduce_rainbow, "auto")
        self.assertEqual(cfg_invalid.screen_width, 1264)
        self.assertEqual(cfg_invalid.screen_height, 1680)

    def test_spread_detection_gutter_and_ltr_rtl_split(self):
        self.assertTrue(is_double_spread(2000, 1400))
        self.assertFalse(is_double_spread(1000, 1400))

        # Чистый корешок смещён от центра на +6px (в пределах ±3% от 400px = ±12px)
        spread = _make_two_half_spread(400, 200, gutter_x=206)
        try:
            sx = find_spread_split_x(spread)
            self.assertAlmostEqual(sx, 206, delta=2)

            ltr_pages = split_spread_image(spread, rtl=False)
            rtl_pages = split_spread_image(spread, rtl=True)
            self.assertEqual(len(ltr_pages), 2)
            self.assertEqual(len(rtl_pages), 2)

            # LTR: сначала левая (красная), потом правая (синяя)
            r0, _, b0 = _mean_rgb(_img_to_jpeg_bytes(ltr_pages[0]))
            r1, _, b1 = _mean_rgb(_img_to_jpeg_bytes(ltr_pages[1]))
            self.assertGreater(r0, b0 + 80)
            self.assertGreater(b1, r1 + 80)

            # RTL: сначала правая (синяя), потом левая (красная)
            rr0, _, bb0 = _mean_rgb(_img_to_jpeg_bytes(rtl_pages[0]))
            rr1, _, bb1 = _mean_rgb(_img_to_jpeg_bytes(rtl_pages[1]))
            self.assertGreater(bb0, rr0 + 80)
            self.assertGreater(rr1, bb1 + 80)

            for im in (*ltr_pages, *rtl_pages):
                im.close()
        finally:
            spread.close()

    def test_spread_rotate_split_and_keep_and_cover_protection(self):
        spread = _make_two_half_spread(400, 200)
        try:
            raw = _img_to_jpeg_bytes(spread)
            rot = rotate_spread_image(spread)
            try:
                self.assertEqual(rot.size, (200, 400))
            finally:
                rot.close()
        finally:
            spread.close()

        # rotate -> 1 страница с поменявшимися сторонами
        cfg_rot = ComicTransformConfig(spread_mode="rotate", fit_screen=False)
        res_rot = transform_comic_page(raw, cfg_rot, is_cover=False)
        self.assertEqual(len(res_rot), 1)
        self.assertEqual((res_rot[0][2], res_rot[0][3]), (200, 400))

        # split_and_keep -> 3 страницы (повёрнутый разворот + 2 половины)
        cfg_keep = ComicTransformConfig(spread_mode="split_and_keep", fit_screen=False)
        res_keep = transform_comic_page(raw, cfg_keep, is_cover=False)
        self.assertEqual(len(res_keep), 3)
        self.assertEqual((res_keep[0][2], res_keep[0][3]), (200, 400))

        # Обложка не должна разрезаться даже при spread_mode="split"
        cfg_split = ComicTransformConfig(spread_mode="split", fit_screen=False)
        res_cover = transform_comic_page(raw, cfg_split, is_cover=True)
        self.assertEqual(len(res_cover), 1)
        self.assertEqual((res_cover[0][2], res_cover[0][3]), (400, 200))

    def test_merge_portrait_pages_ltr_rtl_and_sequence_rules(self):
        self.assertTrue(can_merge_portrait_pages((300, 450), (320, 460)))
        self.assertFalse(can_merge_portrait_pages((600, 400), (300, 450)))  # альбомная
        self.assertFalse(can_merge_portrait_pages((300, 900), (300, 450)))  # webtoon

        red = Image.new("RGB", (120, 200), (220, 30, 30))
        blue = Image.new("RGB", (120, 200), (30, 40, 220))
        try:
            merged_ltr = merge_portrait_pages(red, blue, rtl=False)
            merged_rtl = merge_portrait_pages(red, blue, rtl=True)
            try:
                self.assertEqual(merged_ltr.size, (240, 200))
                self.assertGreater(merged_ltr.getpixel((20, 100))[0], 180)
                self.assertGreater(merged_ltr.getpixel((200, 100))[2], 180)
                # RTL: правая (первая) справа, вторая слева
                self.assertGreater(merged_rtl.getpixel((20, 100))[2], 180)
                self.assertGreater(merged_rtl.getpixel((200, 100))[0], 180)
            finally:
                merged_ltr.close()
                merged_rtl.close()
        finally:
            red.close()
            blue.close()

        # Потоковая последовательность: 0=обложка, 1+2=склейка, 3=разворот (не склеивается), 4=одиночная
        cover_b = _make_solid_jpeg(120, 180, (10, 10, 10))
        p1_b = _make_solid_jpeg(120, 180, (220, 40, 40))
        p2_b = _make_solid_jpeg(120, 180, (40, 50, 220))
        wide_b = _make_solid_jpeg(300, 180, (40, 200, 40))
        p4_b = _make_solid_jpeg(120, 180, (200, 200, 40))

        cfg = ComicTransformConfig(spread_mode="merge", fit_screen=False)
        batches = list(
            transform_comic_pages_sequence(
                [(0, cover_b), (1, p1_b), (2, p2_b), (3, wide_b), (4, p4_b)],
                cfg,
                front_cover_idx=0,
            )
        )
        self.assertEqual([b[0] for b in batches], [(0,), (1, 2), (3,), (4,)])
        # Склеенная пара имеет двойную ширину
        self.assertEqual(batches[1][1][0][2], 240)
        self.assertEqual(batches[1][1][0][3], 180)

    def test_webtoon_smart_gutter_slicing_and_fallback_overlap(self):
        self.assertFalse(is_webtoon_strip(400, 1600, mode="off"))
        self.assertTrue(is_webtoon_strip(400, 1600, mode="auto"))
        self.assertFalse(is_webtoon_strip(400, 700, mode="auto"))
        self.assertTrue(is_webtoon_strip(400, 700, mode="force"))

        # Лента 200x940 с 3 контрастными панелями и белыми межпанельными промежутками
        # При экране 100x150 target_h = 300; промежутки на y=280..320 и y=600..640
        strip = Image.new("RGB", (200, 940), (255, 255, 255))
        draw = ImageDraw.Draw(strip)
        panels = [(10, 279, (20, 20, 20)), (321, 599, (30, 80, 180)), (641, 920, (180, 50, 40))]
        for y0, y1, color in panels:
            draw.rectangle((10, y0, 190, y1), fill=color)
            # Диагональный контраст внутри панели, чтобы строки панели не выглядели однородными
            draw.line((10, y0, 190, y1), fill=(240, 240, 240), width=6)

        try:
            slices = slice_webtoon_strip(strip, screen_width=100, screen_height=150)
            self.assertEqual(len(slices), 3)
            # Проверяем, что линия разреза прошла в белом промежутке (нижняя строка 1-го и 2-го среза белая)
            for idx in (0, 1):
                s = slices[idx]
                bottom_row = [s.getpixel((x, s.height - 1)) for x in range(10, 190, 20)]
                self.assertTrue(all(min(c) > 240 for c in bottom_row))
            for s in slices:
                s.close()
        finally:
            strip.close()

        # Непрерывный шум без однородных промежутков -> fallback с перекрытием (сумма высот > исходной)
        noisy = Image.new("RGB", (200, 900), (0, 0, 0))
        nd = ImageDraw.Draw(noisy)
        for y in range(900):
            nd.line((0, y, 100, y), fill=(20, 20, 20))
            nd.line((101, y, 199, y), fill=(230, 230, 230))
        try:
            fallback_slices = slice_webtoon_strip(noisy, screen_width=100, screen_height=150)
            self.assertGreaterEqual(len(fallback_slices), 3)
            total_h = sum(s.height for s in fallback_slices)
            self.assertGreater(total_h, 900)
            for s in fallback_slices:
                s.close()
        finally:
            noisy.close()

    def test_open_comic_image_safely_webtoon_vs_square_limit(self):
        class _FakeImg:
            def __init__(self, size):
                self.size = size
                self.loaded = False
                self.closed = False

            def load(self):
                self.loaded = True

            def close(self):
                self.closed = True

        # Узкая длинная webtoon-лента 1600x35000 = 56 МП (> 40 МП, <= 80 МП) -> разрешена
        tall_img = _FakeImg((1600, 35000))
        with patch("core.comic_layout.Image.open", return_value=tall_img):
            res = open_comic_image_safely(b"fake", allow_tall_webtoon=True)
            self.assertIs(res, tall_img)
            self.assertTrue(tall_img.loaded)

        # Квадратное 7000x7000 = 49 МП (> 40 МП, не webtoon) -> отклоняется
        sq_img = _FakeImg((7000, 7000))
        with patch("core.comic_layout.Image.open", return_value=sq_img):
            with self.assertRaises(ValueError):
                open_comic_image_safely(b"fake", allow_tall_webtoon=True)
            self.assertTrue(sq_img.closed)

    def test_remap_bookmarks_after_split_and_merge(self):
        # После split на странице 1 (0->0, 1->1..2, 2->3)
        remapped_split = remap_bookmarks(
            [(0, "Cover"), (1, "Chapter 1"), (2, "Chapter 2")],
            {0: 0, 1: 1, 2: 3},
            total_output_pages=4,
        )
        self.assertEqual(remapped_split, [(0, "Cover"), (1, "Chapter 1"), (3, "Chapter 2")])

        # После merge (1+2 -> 1): дублирующаяся закладка на ту же итоговую страницу схлопывается
        remapped_merge = remap_bookmarks(
            [(0, "Cover"), (1, "Ch 1"), (2, "Ch 1b"), (3, "Ch 2")],
            {0: 0, 1: 1, 2: 1, 3: 2},
            total_output_pages=3,
        )
        self.assertEqual(remapped_merge, [(0, "Cover"), (1, "Ch 1"), (2, "Ch 2")])

    def test_e2e_convert_comic_file_split_rtl_webtoon_and_kaleido_moire(self):
        with tempfile.TemporaryDirectory() as td:
            cbz_path = os.path.join(td, "manga_test.cbz")
            out_dir = os.path.join(td, "out")
            os.makedirs(out_dir)

            spread_im = _make_two_half_spread(400, 200)
            try:
                spread_bytes = _img_to_jpeg_bytes(spread_im)
            finally:
                spread_im.close()

            # Создаём CBZ: 0=обложка, 1=разворот, 2=обычная страница
            comic_xml = (
                b'<?xml version="1.0" encoding="utf-8"?>'
                b"<ComicInfo>"
                b"<Title>Test Manga</Title>"
                b"<Manga>YesAndRightToLeft</Manga>"
                b"<Pages>"
                b'<Page Image="0" Type="FrontCover" Bookmark="Cover"/>'
                b'<Page Image="1" Bookmark="Spread Ch"/>'
                b'<Page Image="2" Bookmark="After Spread"/>'
                b"</Pages>"
                b"</ComicInfo>"
            )

            with zipfile.ZipFile(cbz_path, "w") as zf:
                zf.writestr("001_cover.jpg", _make_solid_jpeg(200, 300, (50, 50, 50)))
                zf.writestr("002_spread.jpg", spread_bytes)
                zf.writestr("003_page.jpg", _make_solid_jpeg(200, 300, (90, 140, 90)))
                zf.writestr("ComicInfo.xml", comic_xml)

            data = {
                "path": cbz_path,
                "display_name": "manga_test.cbz",
                "meta": {"title": "Test Manga", "lang": "ru"},
            }
            settings = {
                "comic_manga_rtl": "auto",
                "comic_spread_mode": "split",
                "comic_webtoon_mode": "off",
                "comic_kaleido_anti_moire": "strong",
                "comic_fit_screen": "false",
            }
            out_files = convert_comic_file(
                data,
                out_dir,
                "epub3",
                app_settings=settings,
                image_color_profile="eink_kaleido3",
            )
            self.assertEqual(len(out_files), 1)
            epub_path = out_files[0]

            with zipfile.ZipFile(epub_path, "r") as zf:
                names = zf.namelist()
                xhtml_pages = sorted(n for n in names if n.startswith("OEBPS/xhtml/page_"))
                # 1 обложка + 2 половины разворота + 1 обычная = 4 страницы
                self.assertEqual(len(xhtml_pages), 4)
                opf = zf.read("OEBPS/content.opf").decode("utf-8")
                self.assertIn('page-progression-direction="rtl"', opf)
                nav = zf.read("OEBPS/nav.xhtml").decode("utf-8")
                # После разрезания 2-й страницы (index 1 -> out 1,2), 3-я исходная стала page_0004
                self.assertIn('href="xhtml/page_0004.xhtml">After Spread<', nav)
                ncx = zf.read("OEBPS/toc.ncx").decode("utf-8")
                self.assertIn('src="xhtml/page_0004.xhtml"', ncx)

            # Webtoon E2E -> PDF с автоматической нарезкой ленты
            wt_cbz = os.path.join(td, "webtoon.cbz")
            wt_strip = Image.new("RGB", (200, 940), (255, 255, 255))
            d = ImageDraw.Draw(wt_strip)
            for y0, y1 in ((10, 280), (320, 600), (640, 920)):
                d.rectangle((10, y0, 190, y1), fill=(40, 60, 120))
                d.line((10, y0, 190, y1), fill=(240, 240, 240), width=5)
            try:
                wt_bytes = _img_to_jpeg_bytes(wt_strip)
            finally:
                wt_strip.close()

            with zipfile.ZipFile(wt_cbz, "w") as zf:
                zf.writestr("001_cover.jpg", _make_solid_jpeg(200, 300, (100, 100, 100)))
                zf.writestr("002_strip.jpg", wt_bytes)

            wt_out = convert_comic_file(
                {"path": wt_cbz, "display_name": "webtoon.cbz", "meta": {"title": "Webtoon"}},
                out_dir,
                "pdf",
                app_settings={
                    "comic_webtoon_mode": "auto",
                    "screen_width": "100",
                    "screen_height": "150",
                    "comic_fit_screen": "false",
                },
            )
            self.assertEqual(len(wt_out), 1)
            with open(wt_out[0], "rb") as fh:
                pdf_raw = fh.read()
            # 1 обложка + 3 нарезанные части = 4 страницы в PDF
            self.assertIn(b"/Count 4", pdf_raw)


if __name__ == "__main__":
    unittest.main()
