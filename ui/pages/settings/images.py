"""Категория «Изображения и обложки»."""

from PyQt6.QtWidgets import QComboBox, QHBoxLayout, QLabel, QWidget

from core.i18n import tr
from ui.pages.settings.common import _is_true, _register_card, _register_row, _register_sub_cond
from ui.theme import PillSelector, create_section_card


def _build_images_section(win, s_layout):
    title = tr("settings.sec_images")
    card_img, l_img = create_section_card(title)
    _register_card(win, card_img, "images", title)

    win.raster_fmt_selector = PillSelector(
        [(tr("settings.opt_auto"), "auto"), ("JPEG", "jpeg"), ("PNG", "png")],
        default=win.app_settings.get("raster_format", "auto"),
        callback=win.on_raster_format_changed,
    )
    _register_row(
        win, card_img, "images", l_img,
        tr("settings.lbl_raster"),
        tr("settings.desc_raster"),
        win.raster_fmt_selector,
    )

    win.rasterize_svg_selector = PillSelector(
        [(tr("settings.opt_svg_off"), "false"), (tr("settings.opt_svg_on"), "true")],
        default=win.app_settings.get("rasterize_svg", "false"),
        callback=win.on_rasterize_svg_changed,
    )
    _register_row(
        win, card_img, "images", l_img,
        tr("settings.lbl_svg"),
        tr("settings.desc_svg"),
        win.rasterize_svg_selector,
    )

    win.rem_trans_selector = PillSelector(
        [(tr("settings.opt_off"), "false"), (tr("settings.opt_on"), "true")],
        default=win.app_settings.get("remove_transparency", "false"),
        callback=win.on_remove_transparency_changed,
    )
    _register_row(
        win, card_img, "images", l_img,
        tr("settings.lbl_trans"),
        tr("settings.desc_trans"),
        win.rem_trans_selector,
    )

    opt_widget = QWidget()
    opt_layout = QHBoxLayout(opt_widget)
    opt_layout.setContentsMargins(0, 0, 0, 0)
    opt_layout.setSpacing(10)

    win.optimize_img_selector = PillSelector(
        [(tr("settings.opt_on"), "true"), (tr("settings.opt_off"), "false")],
        default=win.app_settings.get("optimize_images", "true"),
        callback=win.on_optimize_images_changed,
    )
    opt_layout.addWidget(win.optimize_img_selector)

    lbl_jpeg_qual = QLabel(tr("settings.lbl_jpeg_qual"))
    opt_layout.addWidget(lbl_jpeg_qual)
    win.jpeg_qual_cb = QComboBox()
    win.jpeg_qual_cb.addItems(["75", "80", "85", "90", "92", "95", "100"])
    win.jpeg_qual_cb.setCurrentText(str(win.app_settings.get("jpeg_quality_level", "95")))
    win.jpeg_qual_cb.currentTextChanged.connect(win.on_jpeg_quality_changed)
    opt_layout.addWidget(win.jpeg_qual_cb)

    opt_cond = lambda: _is_true(win, "optimize_images", "true")  # noqa: E731
    _register_sub_cond(win, lbl_jpeg_qual, opt_cond)
    _register_sub_cond(win, win.jpeg_qual_cb, opt_cond)

    _register_row(
        win, card_img, "images", l_img,
        tr("settings.lbl_opt_img"),
        tr("settings.desc_opt_img"),
        opt_widget,
    )

    win.image_scale_cb = QComboBox()
    win.image_scale_cb.addItems(["0.5", "0.75", "1.0", "1.25", "1.5", "2.0"])
    win.image_scale_cb.setCurrentText(str(win.app_settings.get("image_scale_factor", "1.0")))
    win.image_scale_cb.currentTextChanged.connect(win.on_image_scale_changed)
    _register_row(
        win, card_img, "images", l_img,
        tr("settings.lbl_image_scale"),
        tr("settings.desc_image_scale"),
        win.image_scale_cb,
    )

    win.baseline_jpeg_selector = PillSelector(
        [(tr("settings.opt_off"), "false"), (tr("settings.opt_on"), "true")],
        default=win.app_settings.get("baseline_jpeg", "false"),
        callback=win.on_baseline_jpeg_changed,
    )
    _register_row(
        win, card_img, "images", l_img,
        tr("settings.lbl_baseline_jpeg"),
        tr("settings.desc_baseline_jpeg"),
        win.baseline_jpeg_selector,
    )

    win.cover_generate_selector = PillSelector(
        [(tr("settings.opt_off"), "false"), (tr("settings.opt_on"), "true")],
        default=str(win.app_settings.get("cover_generate", "false")),
        callback=lambda v: win.on_fbc_bool_setting_changed("cover_generate", v),
    )
    _register_row(
        win, card_img, "images", l_img,
        tr("settings.lbl_cover_generate"),
        tr("settings.desc_cover_generate"),
        win.cover_generate_selector,
    )

    win.no_cover_selector = PillSelector(
        [(tr("settings.opt_off"), "false"), (tr("settings.opt_on"), "true")],
        default=str(win.app_settings.get("no_cover", "false")),
        callback=lambda v: win.on_fbc_bool_setting_changed("no_cover", v),
    )
    _register_row(
        win, card_img, "images", l_img,
        tr("settings.lbl_no_cover"),
        tr("settings.desc_no_cover"),
        win.no_cover_selector,
    )

    win.comic_fit_screen_selector = PillSelector(
        [(tr("settings.opt_on"), "true"), (tr("settings.opt_off"), "false")],
        default=str(win.app_settings.get("comic_fit_screen", "true")),
        callback=lambda v: win.on_comic_setting_changed("comic_fit_screen", v),
    )
    _register_row(
        win, card_img, "images", l_img,
        tr("settings.lbl_comic_fit_screen"),
        tr("settings.desc_comic_fit_screen"),
        win.comic_fit_screen_selector,
    )

    win.comic_crop_margins_selector = PillSelector(
        [(tr("settings.opt_off"), "false"), (tr("settings.opt_on"), "true")],
        default=str(win.app_settings.get("comic_crop_margins", "false")),
        callback=lambda v: win.on_comic_setting_changed("comic_crop_margins", v),
    )
    _register_row(
        win, card_img, "images", l_img,
        tr("settings.lbl_comic_crop_margins"),
        tr("settings.desc_comic_crop_margins"),
        win.comic_crop_margins_selector,
    )

    win.comic_manga_rtl_selector = PillSelector(
        [
            (tr("settings.opt_auto"), "auto"),
            (tr("settings.opt_comic_ltr"), "ltr"),
            (tr("settings.opt_comic_rtl"), "rtl"),
        ],
        default=str(win.app_settings.get("comic_manga_rtl", "auto")),
        callback=lambda v: win.on_comic_setting_changed("comic_manga_rtl", v),
    )
    _register_row(
        win, card_img, "images", l_img,
        tr("settings.lbl_comic_manga_rtl"),
        tr("settings.desc_comic_manga_rtl"),
        win.comic_manga_rtl_selector,
    )

    win.comic_spread_mode_cb = QComboBox()
    for lbl, val in (
        (tr("settings.opt_comic_spread_off"), "off"),
        (tr("settings.opt_comic_spread_split"), "split"),
        (tr("settings.opt_comic_spread_rotate"), "rotate"),
        (tr("settings.opt_comic_spread_split_keep"), "split_and_keep"),
        (tr("settings.opt_comic_spread_merge"), "merge"),
    ):
        win.comic_spread_mode_cb.addItem(lbl, val)
    cur_spread = str(win.app_settings.get("comic_spread_mode", "off"))
    spread_idx = win.comic_spread_mode_cb.findData(cur_spread)
    win.comic_spread_mode_cb.setCurrentIndex(spread_idx if spread_idx >= 0 else 0)
    win.comic_spread_mode_cb.currentIndexChanged.connect(
        lambda _idx: win.on_comic_setting_changed(
            "comic_spread_mode",
            win.comic_spread_mode_cb.currentData() or "off",
        )
    )
    _register_row(
        win, card_img, "images", l_img,
        tr("settings.lbl_comic_spread_mode"),
        tr("settings.desc_comic_spread_mode"),
        win.comic_spread_mode_cb,
    )

    win.comic_webtoon_mode_selector = PillSelector(
        [
            (tr("settings.opt_off"), "off"),
            (tr("settings.opt_auto"), "auto"),
            (tr("settings.opt_comic_webtoon_force"), "force"),
        ],
        default=str(win.app_settings.get("comic_webtoon_mode", "off")),
        callback=lambda v: win.on_comic_setting_changed("comic_webtoon_mode", v),
    )
    _register_row(
        win, card_img, "images", l_img,
        tr("settings.lbl_comic_webtoon_mode"),
        tr("settings.desc_comic_webtoon_mode"),
        win.comic_webtoon_mode_selector,
    )

    win.comic_kaleido_anti_moire_selector = PillSelector(
        [
            (tr("settings.opt_off"), "off"),
            (tr("settings.opt_auto"), "auto"),
            (tr("settings.opt_comic_moire_light"), "light"),
            (tr("settings.opt_comic_moire_strong"), "strong"),
        ],
        default=str(win.app_settings.get("comic_kaleido_anti_moire", "auto")),
        callback=lambda v: win.on_comic_setting_changed("comic_kaleido_anti_moire", v),
    )
    _register_row(
        win, card_img, "images", l_img,
        tr("settings.lbl_comic_kaleido_anti_moire"),
        tr("settings.desc_comic_kaleido_anti_moire"),
        win.comic_kaleido_anti_moire_selector,
    )

    win.pdf_import_mode_selector = PillSelector(
        [
            (tr("settings.opt_auto"), "auto"),
            (tr("settings.opt_pdf_mode_comic"), "comic"),
            (tr("settings.opt_pdf_mode_text"), "text"),
        ],
        default=str(win.app_settings.get("pdf_import_mode", "auto")),
        callback=lambda v: win.on_comic_setting_changed("pdf_import_mode", v),
    )
    _register_row(
        win, card_img, "images", l_img,
        tr("settings.lbl_pdf_import_mode"),
        tr("settings.desc_pdf_import_mode"),
        win.pdf_import_mode_selector,
    )
    s_layout.addWidget(card_img)
