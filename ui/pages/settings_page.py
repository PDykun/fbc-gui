import os
import sys

from PyQt6.QtCore import QObject, Qt
from PyQt6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QComboBox,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMenu,
    QPushButton,
    QScrollArea,
    QTableWidget,
    QVBoxLayout,
    QWidget,
)

from core.autostart import is_autostart_supported
from core.config import DEFAULT_OUTPUT_FORMAT, get_default_library_output_dir, is_secure_password_storage_available
from core.fb2_processor import FORMAT_EXT_MAP
from core.i18n import LOCALE, get_theme_choices, tr
from core.metadata_lookup import DEFAULT_ENABLED_PROVIDERS, DEFAULT_PROVIDER_ORDER, PROVIDER_LABELS
from ui.theme import (
    FilenameTemplateBuilder,
    FormatComboBox,
    NavTabButton,
    PillSelector,
    RoundedRowDelegate,
    add_setting_row,
    create_section_card,
)

SETTINGS_CATEGORIES = (
    ("general", "settings.cat_general"),
    ("format", "settings.cat_format"),
    ("text", "settings.cat_text"),
    ("images", "settings.cat_images"),
    ("delivery", "settings.cat_delivery"),
    ("automation", "settings.cat_automation"),
    ("library", "settings.cat_library"),
    ("ai", "settings.cat_ai"),
)


def _is_true(win, key, default="false"):
    return str(win.app_settings.get(key, default)).strip().lower() == "true"


def _cur_format(win):
    return str(win.app_settings.get("output_format", DEFAULT_OUTPUT_FORMAT)).strip().lower()


def _active_metadata_providers(win):
    raw = win.app_settings.get("metadata_providers")
    if raw is None:
        return set(DEFAULT_ENABLED_PROVIDERS)
    return set(raw)


def _register_card(win, card, category, title_text):
    win._settings_cards.append({
        "card": card,
        "category": category,
        "title": str(title_text or "").lower(),
    })


def _register_row(win, card, category, parent_layout, title, subtitle, right_widget, *, cond=None, extra_widgets=None):
    row_widget = add_setting_row(parent_layout, title, subtitle, right_widget)
    win._settings_rows.append({
        "widget": row_widget,
        "card": card,
        "category": category,
        "search_text": f"{title} {subtitle}".lower(),
        "cond": cond,
        "extra_widgets": list(extra_widgets or ()),
    })
    return row_widget


def _register_sub_cond(win, widget, cond):
    win._settings_sub_conditions.append((widget, cond))


def _update_sidebar_buttons(win, *, active_cat, searching, cat_matches=None):
    buttons = getattr(win, "settings_cat_buttons", None) or {}
    matches = cat_matches or {}
    for cat_key, btn in buttons.items():
        is_active = (not searching) and (cat_key == active_cat)
        btn.setProperty("active", is_active)
        btn.setObjectName("NavPillActive" if is_active else "NavPill")
        if hasattr(btn, "set_badge_count"):
            btn.set_badge_count(matches.get(cat_key, 0) if searching else 0)
        btn.style().unpolish(btn)
        btn.style().polish(btn)
        btn.update()
    if hasattr(win, "_refresh_halos"):
        win._refresh_halos()


def apply_settings_filter_and_visibility(win, *, reset_scroll=False):
    """Применяет активную категорию, живой поиск и контекстную видимость параметров."""
    if not hasattr(win, "_settings_cards") or not hasattr(win, "_settings_rows"):
        return

    search_edit = getattr(win, "settings_search_edit", None)
    query = search_edit.text().strip().lower() if search_edit is not None else ""
    tokens = query.split() if query else []
    active_cat = getattr(win, "_settings_active_category", "general")
    valid_cats = {k for k, _ in SETTINGS_CATEGORIES}
    if active_cat not in valid_cats:
        active_cat = "general"
        win._settings_active_category = active_cat

    for sub_w, cond_fn in getattr(win, "_settings_sub_conditions", ()):
        try:
            sub_w.setVisible(bool(cond_fn()))
        except RuntimeError:
            pass

    card_titles = {id(c["card"]): c["title"] for c in win._settings_cards}
    card_has_visible = {id(c["card"]): False for c in win._settings_cards}
    cat_matches = {k: 0 for k, _ in SETTINGS_CATEGORIES}

    for entry in win._settings_rows:
        card_id = id(entry["card"])
        if tokens:
            haystack = f"{entry['search_text']} {card_titles.get(card_id, '')}"
            row_vis = all(tok in haystack for tok in tokens)
        else:
            in_cat = entry["category"] == active_cat
            cond_ok = True if entry["cond"] is None else bool(entry["cond"]())
            row_vis = in_cat and cond_ok

        try:
            entry["widget"].setVisible(row_vis)
            for ew, ew_cond in entry["extra_widgets"]:
                ew.setVisible(row_vis and bool(ew_cond()))
        except RuntimeError:
            continue

        if row_vis:
            card_has_visible[card_id] = True
            if tokens:
                cat_matches[entry["category"]] = cat_matches.get(entry["category"], 0) + 1

    any_card_visible = False
    for c_entry in win._settings_cards:
        vis = card_has_visible.get(id(c_entry["card"]), False)
        try:
            c_entry["card"].setVisible(vis)
        except RuntimeError:
            continue
        if vis:
            any_card_visible = True

    empty_lbl = getattr(win, "lbl_settings_search_empty", None)
    if empty_lbl is not None:
        try:
            empty_lbl.setVisible(bool(tokens) and not any_card_visible)
        except RuntimeError:
            pass

    _update_sidebar_buttons(win, active_cat=active_cat, searching=bool(tokens), cat_matches=cat_matches)

    if reset_scroll:
        scroll = getattr(win, "settings_scroll", None)
        if scroll is not None:
            try:
                scroll.verticalScrollBar().setValue(0)
            except RuntimeError:
                pass


def _build_appearance_section(win, s_layout):
    title = tr("settings.sec_appearance")
    card_theme, l_theme = create_section_card(title)
    _register_card(win, card_theme, "general", title)

    win.theme_selector = PillSelector(
        get_theme_choices(),
        default=win.app_settings.get("theme", "Modern"),
        callback=win.apply_theme,
    )
    _register_row(
        win, card_theme, "general", l_theme,
        tr("settings.lbl_theme"),
        tr("settings.desc_theme"),
        win.theme_selector,
    )

    win.lang_selector = PillSelector(
        LOCALE.discover_locales(),
        default=win.app_settings.get("language", LOCALE.lang_code),
        callback=win.apply_language,
    )
    _register_row(
        win, card_theme, "general", l_theme,
        tr("settings.lbl_language"),
        tr("settings.desc_language"),
        win.lang_selector,
    )
    s_layout.addWidget(card_theme)


def _build_presets_section(win, s_layout):
    title = tr("settings.sec_presets")
    card_presets, l_presets = create_section_card(title)
    _register_card(win, card_presets, "general", title)

    preset_ctrl = QWidget()
    preset_ctrl_layout = QHBoxLayout(preset_ctrl)
    preset_ctrl_layout.setContentsMargins(0, 0, 0, 0)
    preset_ctrl_layout.setSpacing(8)

    win.user_preset_combo = FormatComboBox()
    win.user_preset_combo.setMinimumWidth(220)
    preset_ctrl_layout.addWidget(win.user_preset_combo)

    win.btn_preset_apply = QPushButton(tr("settings.btn_preset_apply"))
    win.btn_preset_apply.setObjectName("AccentButton")
    win.btn_preset_apply.setProperty("variant", "primary")
    win.btn_preset_apply.setCursor(Qt.CursorShape.PointingHandCursor)
    win.btn_preset_apply.clicked.connect(win.apply_user_preset_clicked)
    preset_ctrl_layout.addWidget(win.btn_preset_apply)

    win.btn_preset_save = QPushButton(tr("settings.btn_preset_save"))
    win.btn_preset_save.setObjectName("SecondaryButton")
    win.btn_preset_save.setProperty("variant", "secondary")
    win.btn_preset_save.setCursor(Qt.CursorShape.PointingHandCursor)
    win.btn_preset_save.clicked.connect(win.save_user_preset_clicked)
    preset_ctrl_layout.addWidget(win.btn_preset_save)

    win.preset_more_menu = QMenu(preset_ctrl)
    win.btn_preset_delete = win.preset_more_menu.addAction(tr("settings.btn_preset_delete"))
    win.btn_preset_delete.triggered.connect(win.delete_user_preset_clicked)

    win.btn_preset_restore = win.preset_more_menu.addAction(tr("settings.btn_preset_restore"))
    win.btn_preset_restore.triggered.connect(win.restore_user_preset_clicked)

    win.preset_more_menu.addSeparator()

    win.btn_preset_export = win.preset_more_menu.addAction(tr("settings.btn_preset_export"))
    win.btn_preset_export.triggered.connect(win.export_user_preset_clicked)

    win.btn_preset_import = win.preset_more_menu.addAction(tr("settings.btn_preset_import"))
    win.btn_preset_import.triggered.connect(win.import_user_preset_clicked)

    win.btn_preset_more = QPushButton("⋯")
    win.btn_preset_more.setFixedWidth(36)
    win.btn_preset_more.setCursor(Qt.CursorShape.PointingHandCursor)
    win.btn_preset_more.setToolTip(tr("settings.btn_preset_more_tip"))
    win.btn_preset_more.clicked.connect(
        lambda: win.preset_more_menu.exec(
            win.btn_preset_more.mapToGlobal(win.btn_preset_more.rect().bottomLeft())
        )
    )
    preset_ctrl_layout.addWidget(win.btn_preset_more)

    _register_row(
        win, card_presets, "general", l_presets,
        tr("settings.lbl_user_preset"),
        tr("settings.desc_user_preset"),
        preset_ctrl,
    )
    s_layout.addWidget(card_presets)
    if hasattr(win, "_update_preset_buttons_state"):
        win.user_preset_combo.currentIndexChanged.connect(lambda _idx: win._update_preset_buttons_state())
    if hasattr(win, "on_user_preset_activated"):
        win.user_preset_combo.activated.connect(win.on_user_preset_activated)
    if hasattr(win, "refresh_user_presets_combo"):
        win.refresh_user_presets_combo()


def _build_save_section(win, s_layout):
    title = tr("settings.sec_save")
    card_save, l_save = create_section_card(title)
    _register_card(win, card_save, "general", title)

    save_options = [
        (tr("settings.opt_save_source"), "source"),
        (tr("settings.opt_save_custom"), "custom"),
    ]
    win.save_mode_selector = PillSelector(
        save_options,
        default=win.app_settings.get("save_mode", "source"),
        callback=win.on_save_mode_changed,
    )
    _register_row(
        win, card_save, "general", l_save,
        tr("settings.lbl_save_mode"),
        tr("settings.desc_save_mode"),
        win.save_mode_selector,
    )

    dir_widget = QWidget()
    dir_layout = QHBoxLayout(dir_widget)
    dir_layout.setContentsMargins(0, 0, 0, 0)
    dir_layout.setSpacing(8)

    win.lbl_custom_dir = QLabel(win.app_settings.get("custom_output_dir", os.path.expanduser("~")))
    win.lbl_custom_dir.setObjectName("RowDesc")
    win.lbl_custom_dir.setProperty("mono", True)
    dir_layout.addWidget(win.lbl_custom_dir)

    win.btn_choose_dir = QPushButton(tr("settings.btn_choose_dir"))
    win.btn_choose_dir.setCursor(Qt.CursorShape.PointingHandCursor)
    win.btn_choose_dir.clicked.connect(win.choose_custom_output_dir)
    win.btn_choose_dir.setEnabled(win.app_settings.get("save_mode") == "custom")
    dir_layout.addWidget(win.btn_choose_dir)

    _register_row(
        win, card_save, "general", l_save,
        tr("settings.lbl_custom_dir"),
        tr("settings.desc_custom_dir"),
        dir_widget,
        cond=lambda: win.app_settings.get("save_mode", "source") == "custom",
    )
    s_layout.addWidget(card_save)


def _build_format_section(win, s_layout):
    title = tr("settings.sec_format")
    card_fmt, l_fmt = create_section_card(title)
    _register_card(win, card_fmt, "format", title)

    win.device_profile_combo = FormatComboBox()
    win.device_profile_combo.setMinimumWidth(220)
    profile_options = [
        (tr("settings.opt_profile_custom"), "custom"),
        (tr("settings.opt_profile_kindle"), "kindle"),
        (tr("settings.opt_profile_kindle_scribe_2024"), "kindle_scribe_2024"),
        (tr("settings.opt_profile_kindle_scribe_2025"), "kindle_scribe_2025"),
        (tr("settings.opt_profile_kindle_scribe_colorsoft"), "kindle_scribe_colorsoft"),
        (tr("settings.opt_profile_kobo"), "kobo"),
        (tr("settings.opt_profile_pocketbook"), "pocketbook"),
        (tr("settings.opt_profile_onyx_boox"), "onyx_boox"),
        (tr("settings.opt_profile_remarkable"), "remarkable"),
        (tr("settings.opt_profile_pdf"), "pdf"),
    ]
    for label, val in profile_options:
        win.device_profile_combo.addItem(label, val)
    cur_profile = win.app_settings.get("device_profile", "custom")
    prof_idx = win.device_profile_combo.findData(cur_profile)
    win.device_profile_combo.setCurrentIndex(prof_idx if prof_idx >= 0 else 0)
    win.device_profile_combo.currentIndexChanged.connect(
        lambda idx: win.on_device_profile_changed(win.device_profile_combo.itemData(idx))
        if idx >= 0 and win.device_profile_combo.itemData(idx)
        else None
    )
    _register_row(
        win, card_fmt, "format", l_fmt,
        tr("settings.lbl_device_profile"),
        tr("settings.desc_device_profile"),
        win.device_profile_combo,
    )

    fmt_options = [(k.upper(), k) for k in FORMAT_EXT_MAP.keys()]
    win.format_selector = PillSelector(
        fmt_options,
        default=win.app_settings.get("output_format", DEFAULT_OUTPUT_FORMAT),
        callback=win.on_format_changed,
    )
    _register_row(
        win, card_fmt, "format", l_fmt,
        tr("settings.lbl_format"),
        tr("settings.desc_format"),
        win.format_selector,
    )

    scr_widget = QWidget()
    scr_layout = QHBoxLayout(scr_widget)
    scr_layout.setContentsMargins(0, 0, 0, 0)
    scr_layout.setSpacing(6)

    win.screen_w_edit = QLineEdit(str(win.app_settings.get("screen_width", "1264")))
    win.screen_w_edit.setProperty("mono", True)
    win.screen_w_edit.setFixedWidth(68)
    win.screen_w_edit.setAlignment(Qt.AlignmentFlag.AlignCenter)
    win.screen_w_edit.textEdited.connect(lambda v: win.on_screen_param_changed("screen_width", v))
    scr_layout.addWidget(win.screen_w_edit)

    scr_layout.addWidget(QLabel("×"))

    win.screen_h_edit = QLineEdit(str(win.app_settings.get("screen_height", "1680")))
    win.screen_h_edit.setProperty("mono", True)
    win.screen_h_edit.setFixedWidth(68)
    win.screen_h_edit.setAlignment(Qt.AlignmentFlag.AlignCenter)
    win.screen_h_edit.textEdited.connect(lambda v: win.on_screen_param_changed("screen_height", v))
    scr_layout.addWidget(win.screen_h_edit)

    scr_layout.addWidget(QLabel(tr("settings.lbl_screen_px_dpi")))

    win.screen_dpi_edit = QLineEdit(str(win.app_settings.get("screen_dpi", "300")))
    win.screen_dpi_edit.setProperty("mono", True)
    win.screen_dpi_edit.setFixedWidth(56)
    win.screen_dpi_edit.setAlignment(Qt.AlignmentFlag.AlignCenter)
    win.screen_dpi_edit.textEdited.connect(lambda v: win.on_screen_param_changed("screen_dpi", v))
    scr_layout.addWidget(win.screen_dpi_edit)

    _register_row(
        win, card_fmt, "format", l_fmt,
        tr("settings.lbl_screen_size"),
        tr("settings.desc_screen_size"),
        scr_widget,
    )

    fn_mode = win.app_settings.get("filename_mode", "default")
    win.filename_mode_selector = PillSelector(
        [
            (tr("settings.opt_fn_default"), "default"),
            (tr("settings.opt_fn_custom"), "custom"),
        ],
        default=fn_mode,
        callback=win.on_filename_mode_changed,
    )

    sample_meta = next(iter(win.files_data.values()))["meta"] if getattr(win, "files_data", None) else None
    win.filename_builder = FilenameTemplateBuilder(
        initial_tokens=win.app_settings.get("filename_tokens"),
        output_format=win.app_settings.get("output_format", DEFAULT_OUTPUT_FORMAT),
        sample_meta=sample_meta,
    )
    win.filename_builder.tokens_changed.connect(win.on_filename_tokens_changed)
    win.filename_builder.setVisible(fn_mode == "custom")

    _register_row(
        win, card_fmt, "format", l_fmt,
        tr("settings.lbl_filename_mode"),
        tr("settings.desc_filename_mode"),
        win.filename_mode_selector,
        extra_widgets=[(win.filename_builder, lambda: win.app_settings.get("filename_mode", "default") == "custom")],
    )
    l_fmt.addWidget(win.filename_builder)

    win.fn_translit_selector = PillSelector(
        [(tr("settings.opt_off"), "false"), (tr("settings.opt_on"), "true")],
        default=str(win.app_settings.get("file_name_transliterate", "false")),
        callback=win.on_fn_translit_changed,
    )
    _register_row(
        win, card_fmt, "format", l_fmt,
        tr("settings.lbl_fn_translit"),
        tr("settings.desc_fn_translit"),
        win.fn_translit_selector,
    )
    s_layout.addWidget(card_fmt)


def _build_adv_convert_section(win, s_layout):
    title = tr("settings.sec_adv_convert")
    card_adv, l_adv = create_section_card(title)
    _register_card(win, card_adv, "format", title)

    win.azw3_comp_selector = PillSelector(
        [
            (tr("settings.opt_comp_none"), "none"),
            (tr("settings.opt_comp_standard"), "standard"),
            (tr("settings.opt_comp_huffdic"), "huffdic"),
        ],
        default=win.app_settings.get("azw3_compression", "standard"),
        callback=win.on_azw3_compression_changed,
    )
    _register_row(
        win, card_adv, "format", l_adv,
        tr("settings.lbl_azw3_comp"),
        tr("settings.desc_azw3_comp"),
        win.azw3_comp_selector,
        cond=lambda: _cur_format(win) == "azw3",
    )

    win.azw3_apnx_selector = PillSelector(
        [
            (tr("settings.opt_off"), "none"),
            (tr("settings.opt_apnx_eink"), "eink"),
            (tr("settings.opt_apnx_app"), "app"),
        ],
        default=win.app_settings.get("azw3_apnx", "none"),
        callback=win.on_azw3_apnx_changed,
    )
    _register_row(
        win, card_adv, "format", l_adv,
        tr("settings.lbl_azw3_apnx"),
        tr("settings.desc_azw3_apnx"),
        win.azw3_apnx_selector,
        cond=lambda: _cur_format(win) == "azw3",
    )

    win.kfx_comp_selector = PillSelector(
        [
            (tr("settings.opt_comp_none"), "none"),
            (tr("settings.opt_comp_lzma"), "lzma"),
        ],
        default=win.app_settings.get("kfx_compression", "none"),
        callback=win.on_kfx_compression_changed,
    )
    _register_row(
        win, card_adv, "format", l_adv,
        tr("settings.lbl_kfx_comp"),
        tr("settings.desc_kfx_comp"),
        win.kfx_comp_selector,
        cond=lambda: _cur_format(win) == "kfx",
    )

    win.md_images_selector = PillSelector(
        [
            (tr("settings.opt_md_placeholder"), "placeholder"),
            (tr("settings.opt_md_external"), "external"),
            (tr("settings.opt_md_embedded"), "embedded"),
        ],
        default=win.app_settings.get("markdown_images", "placeholder"),
        callback=win.on_markdown_images_changed,
    )
    _register_row(
        win, card_adv, "format", l_adv,
        tr("settings.lbl_md_images"),
        tr("settings.desc_md_images"),
        win.md_images_selector,
        cond=lambda: _cur_format(win) == "md",
    )

    win.workers_selector = PillSelector(
        [
            (tr("settings.opt_workers_auto"), "auto"),
            ("1", "1"),
            ("2", "2"),
            ("4", "4"),
        ],
        default=str(win.app_settings.get("convert_workers", "auto")),
        callback=win.on_convert_workers_changed,
    )
    _register_row(
        win, card_adv, "format", l_adv,
        tr("settings.lbl_workers"),
        tr("settings.desc_workers"),
        win.workers_selector,
    )

    win.fix_zip_selector = PillSelector(
        [(tr("settings.opt_off"), "false"), (tr("settings.opt_on"), "true")],
        default=str(win.app_settings.get("fix_zip", "false")),
        callback=lambda v: win.on_fbc_bool_setting_changed("fix_zip", v),
    )
    _register_row(
        win, card_adv, "format", l_adv,
        tr("settings.lbl_fix_zip"),
        tr("settings.desc_fix_zip"),
        win.fix_zip_selector,
    )
    s_layout.addWidget(card_adv)


def _build_typography_section(win, s_layout):
    title = tr("settings.sec_typography")
    card_typo, l_typo = create_section_card(title)
    _register_card(win, card_typo, "text", title)

    win.footnotes_mode_selector = PillSelector(
        [
            (tr("settings.opt_fn_mode_default"), "default"),
            (tr("settings.opt_fn_mode_float"), "float"),
            (tr("settings.opt_fn_mode_renum"), "floatRenumbered"),
        ],
        default=str(win.app_settings.get("footnotes_mode", "float")),
        callback=win.on_footnotes_mode_changed,
    )
    _register_row(
        win, card_typo, "text", l_typo,
        tr("settings.lbl_footnotes_mode"),
        tr("settings.desc_footnotes_mode"),
        win.footnotes_mode_selector,
    )

    win.soft_hyphen_selector = PillSelector(
        [(tr("settings.opt_off"), "false"), (tr("settings.opt_on"), "true")],
        default=str(win.app_settings.get("insert_soft_hyphen", "false")),
        callback=win.on_soft_hyphen_changed,
    )
    _register_row(
        win, card_typo, "text", l_typo,
        tr("settings.lbl_soft_hyphen"),
        tr("settings.desc_soft_hyphen"),
        win.soft_hyphen_selector,
    )

    win.dropcaps_enable_selector = PillSelector(
        [(tr("settings.opt_on"), "true"), (tr("settings.opt_off"), "false")],
        default=str(win.app_settings.get("dropcaps_enable", "true")),
        callback=win.on_dropcaps_enable_changed,
    )
    _register_row(
        win, card_typo, "text", l_typo,
        tr("settings.lbl_dropcaps"),
        tr("settings.desc_dropcaps"),
        win.dropcaps_enable_selector,
    )

    win.tt_speech_selector = PillSelector(
        [(tr("settings.opt_off"), "false"), (tr("settings.opt_on"), "true")],
        default=str(win.app_settings.get("text_transform_speech", "false")),
        callback=lambda v: win.on_fbc_bool_setting_changed("text_transform_speech", v),
    )
    _register_row(
        win, card_typo, "text", l_typo,
        tr("settings.lbl_tt_speech"),
        tr("settings.desc_tt_speech"),
        win.tt_speech_selector,
    )

    win.tt_dashes_selector = PillSelector(
        [(tr("settings.opt_off"), "false"), (tr("settings.opt_on"), "true")],
        default=str(win.app_settings.get("text_transform_dashes", "false")),
        callback=lambda v: win.on_fbc_bool_setting_changed("text_transform_dashes", v),
    )
    _register_row(
        win, card_typo, "text", l_typo,
        tr("settings.lbl_tt_dashes"),
        tr("settings.desc_tt_dashes"),
        win.tt_dashes_selector,
    )

    win.tt_dialogue_selector = PillSelector(
        [(tr("settings.opt_off"), "false"), (tr("settings.opt_on"), "true")],
        default=str(win.app_settings.get("text_transform_dialogue", "false")),
        callback=lambda v: win.on_fbc_bool_setting_changed("text_transform_dialogue", v),
    )
    _register_row(
        win, card_typo, "text", l_typo,
        tr("settings.lbl_tt_dialogue"),
        tr("settings.desc_tt_dialogue"),
        win.tt_dialogue_selector,
    )
    s_layout.addWidget(card_typo)


def _build_toc_structure_section(win, s_layout):
    title = tr("settings.sec_toc_structure")
    card_toc, l_toc = create_section_card(title)
    _register_card(win, card_toc, "text", title)

    win.annotation_enable_selector = PillSelector(
        [(tr("settings.opt_on"), "true"), (tr("settings.opt_off"), "false")],
        default=str(win.app_settings.get("annotation_enable", "true")),
        callback=lambda v: win.on_fbc_bool_setting_changed("annotation_enable", v),
    )
    _register_row(
        win, card_toc, "text", l_toc,
        tr("settings.lbl_annotation_enable"),
        tr("settings.desc_annotation_enable"),
        win.annotation_enable_selector,
    )

    win.annotation_in_toc_selector = PillSelector(
        [(tr("settings.opt_off"), "false"), (tr("settings.opt_on"), "true")],
        default=str(win.app_settings.get("annotation_in_toc", "false")),
        callback=lambda v: win.on_fbc_bool_setting_changed("annotation_in_toc", v),
    )
    _register_row(
        win, card_toc, "text", l_toc,
        tr("settings.lbl_annotation_in_toc"),
        tr("settings.desc_annotation_in_toc"),
        win.annotation_in_toc_selector,
        cond=lambda: _is_true(win, "annotation_enable", "true"),
    )

    win.toc_type_selector = PillSelector(
        [
            (tr("settings.opt_toc_type_normal"), "normal"),
            (tr("settings.opt_toc_type_old_kindle"), "old_kindle"),
            (tr("settings.opt_toc_type_flat"), "flat"),
        ],
        default=str(win.app_settings.get("toc_type", "normal")),
        callback=win.on_toc_type_changed,
    )
    _register_row(
        win, card_toc, "text", l_toc,
        tr("settings.lbl_toc_type"),
        tr("settings.desc_toc_type"),
        win.toc_type_selector,
    )

    win.toc_placement_selector = PillSelector(
        [
            (tr("settings.opt_toc_none"), "none"),
            (tr("settings.opt_toc_before"), "before"),
            (tr("settings.opt_toc_after"), "after"),
        ],
        default=str(win.app_settings.get("toc_page_placement", "after")),
        callback=win.on_toc_placement_changed,
    )
    _register_row(
        win, card_toc, "text", l_toc,
        tr("settings.lbl_toc_placement"),
        tr("settings.desc_toc_placement"),
        win.toc_placement_selector,
    )

    win.toc_untitled_selector = PillSelector(
        [(tr("settings.opt_off"), "false"), (tr("settings.opt_on"), "true")],
        default=str(win.app_settings.get("toc_include_untitled", "false")),
        callback=lambda v: win.on_fbc_bool_setting_changed("toc_include_untitled", v),
    )
    _register_row(
        win, card_toc, "text", l_toc,
        tr("settings.lbl_toc_untitled"),
        tr("settings.desc_toc_untitled"),
        win.toc_untitled_selector,
    )

    win.open_from_cover_selector = PillSelector(
        [(tr("settings.opt_on"), "true"), (tr("settings.opt_off"), "false")],
        default=str(win.app_settings.get("open_from_cover", "true")),
        callback=lambda v: win.on_fbc_bool_setting_changed("open_from_cover", v),
    )
    _register_row(
        win, card_toc, "text", l_toc,
        tr("settings.lbl_open_from_cover"),
        tr("settings.desc_open_from_cover"),
        win.open_from_cover_selector,
    )
    s_layout.addWidget(card_toc)


def _build_title_pagemap_section(win, s_layout):
    title = tr("settings.sec_title_pagemap")
    card_meta, l_meta = create_section_card(title)
    _register_card(win, card_meta, "text", title)

    win.meta_translit_selector = PillSelector(
        [(tr("settings.opt_off"), "false"), (tr("settings.opt_on"), "true")],
        default=str(win.app_settings.get("meta_transliterate", "false")),
        callback=win.on_meta_translit_changed,
    )
    _register_row(
        win, card_meta, "text", l_meta,
        tr("settings.lbl_meta_translit"),
        tr("settings.desc_meta_translit"),
        win.meta_translit_selector,
    )

    title_mode = win.app_settings.get("title_template_mode", "filename")
    if title_mode not in ("filename", "custom"):
        title_mode = "filename"
    win.title_mode_selector = PillSelector(
        [
            (tr("settings.opt_title_filename"), "filename"),
            (tr("settings.opt_fn_custom"), "custom"),
        ],
        default=title_mode,
        callback=win.on_title_template_mode_changed,
    )

    sample_meta = next(iter(win.files_data.values()))["meta"] if getattr(win, "files_data", None) else None
    win.title_template_builder = FilenameTemplateBuilder(
        initial_tokens=win.app_settings.get("title_template_tokens"),
        output_format=win.app_settings.get("output_format", DEFAULT_OUTPUT_FORMAT),
        sample_meta=sample_meta,
        mode="title",
    )
    win.title_template_builder.tokens_changed.connect(win.on_title_template_tokens_changed)
    win.title_template_builder.setVisible(title_mode == "custom")

    _register_row(
        win, card_meta, "text", l_meta,
        tr("settings.lbl_title_mode"),
        tr("settings.desc_title_mode"),
        win.title_mode_selector,
        extra_widgets=[
            (win.title_template_builder, lambda: win.app_settings.get("title_template_mode", "filename") == "custom")
        ],
    )
    l_meta.addWidget(win.title_template_builder)

    pm_widget = QWidget()
    pm_layout = QHBoxLayout(pm_widget)
    pm_layout.setContentsMargins(0, 0, 0, 0)
    pm_layout.setSpacing(8)
    win.page_map_enable_selector = PillSelector(
        [(tr("settings.opt_on"), "true"), (tr("settings.opt_off"), "false")],
        default=str(win.app_settings.get("page_map_enable", "true")),
        callback=lambda v: win.on_fbc_bool_setting_changed("page_map_enable", v),
    )
    pm_layout.addWidget(win.page_map_enable_selector)

    lbl_pm_size = QLabel(tr("settings.lbl_page_map_size"))
    pm_layout.addWidget(lbl_pm_size)
    win.page_map_size_edit = QLineEdit(str(win.app_settings.get("page_map_size", "2300")))
    win.page_map_size_edit.setProperty("mono", True)
    win.page_map_size_edit.setFixedWidth(64)
    win.page_map_size_edit.setAlignment(Qt.AlignmentFlag.AlignCenter)
    win.page_map_size_edit.textEdited.connect(lambda v: win.on_page_map_size_changed(v))
    pm_layout.addWidget(win.page_map_size_edit)

    lbl_pm_adobe = QLabel(tr("settings.lbl_page_map_adobe_de"))
    pm_layout.addWidget(lbl_pm_adobe)
    win.page_map_adobe_selector = PillSelector(
        [(tr("settings.opt_off"), "false"), (tr("settings.opt_on"), "true")],
        default=str(win.app_settings.get("page_map_adobe_de", "false")),
        callback=lambda v: win.on_fbc_bool_setting_changed("page_map_adobe_de", v),
    )
    pm_layout.addWidget(win.page_map_adobe_selector)

    pm_cond = lambda: _is_true(win, "page_map_enable", "true")  # noqa: E731
    for w in (lbl_pm_size, win.page_map_size_edit, lbl_pm_adobe, win.page_map_adobe_selector):
        _register_sub_cond(win, w, pm_cond)

    _register_row(
        win, card_meta, "text", l_meta,
        tr("settings.lbl_page_map"),
        tr("settings.desc_page_map"),
        pm_widget,
    )
    s_layout.addWidget(card_meta)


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
    s_layout.addWidget(card_img)


def _build_device_sync_section(win, s_layout):
    title = tr("settings.sec_device_sync")
    card_sync, l_sync = create_section_card(title)
    _register_card(win, card_sync, "delivery", title)

    def _cur_sync_mode():
        return str(win.app_settings.get("device_sync_mode", "mtp")).strip().lower()

    def _cur_rm_transport():
        return str(win.app_settings.get("remarkable_transport", "usb_web")).strip().lower()

    sync_mode = _cur_sync_mode()
    win.device_sync_mode_combo = FormatComboBox()
    win.device_sync_mode_combo.setMinimumWidth(240)
    for label, val in (
        (tr("settings.opt_sync_mtp"), "mtp"),
        (tr("settings.opt_sync_usb"), "usb"),
        (tr("settings.opt_sync_folder"), "folder"),
        (tr("settings.opt_sync_remarkable"), "remarkable"),
        (tr("settings.opt_sync_webdav"), "webdav"),
        (tr("settings.opt_sync_sftp"), "sftp"),
        (tr("settings.opt_sync_koreader"), "koreader"),
    ):
        win.device_sync_mode_combo.addItem(label, val)
    sm_idx = win.device_sync_mode_combo.findData(sync_mode)
    win.device_sync_mode_combo.setCurrentIndex(sm_idx if sm_idx >= 0 else 0)
    win.device_sync_mode_combo.currentIndexChanged.connect(
        lambda idx: win.on_device_sync_mode_changed(win.device_sync_mode_combo.itemData(idx))
        if idx >= 0 and win.device_sync_mode_combo.itemData(idx)
        else None
    )
    _register_row(
        win, card_sync, "delivery", l_sync,
        tr("settings.lbl_sync_mode"),
        tr("settings.desc_sync_mode"),
        win.device_sync_mode_combo,
    )

    # --- Путь назначения для MTP / USB / Folder ---
    sync_tgt_widget = QWidget()
    sync_tgt_layout = QHBoxLayout(sync_tgt_widget)
    sync_tgt_layout.setContentsMargins(0, 0, 0, 0)
    sync_tgt_layout.setSpacing(8)
    win.device_sync_target_edit = QLineEdit(str(win.app_settings.get("device_sync_target", "documents/books")))
    win.device_sync_target_edit.setProperty("mono", True)
    win.device_sync_target_edit.setMinimumWidth(220)
    win.device_sync_target_edit.textChanged.connect(win.on_device_sync_target_changed)
    sync_tgt_layout.addWidget(win.device_sync_target_edit)

    win.btn_choose_sync_target = QPushButton(tr("settings.btn_choose_dir"))
    win.btn_choose_sync_target.setCursor(Qt.CursorShape.PointingHandCursor)
    win.btn_choose_sync_target.setAttribute(Qt.WidgetAttribute.WA_AlwaysShowToolTips, True)
    win.btn_choose_sync_target.setEnabled(sync_mode == "folder")
    win.btn_choose_sync_target.setToolTip(
        tr("settings.dlg_choose_sync_dir") if sync_mode == "folder" else tr("settings.tip_choose_sync_dir_mtp")
    )
    win.btn_choose_sync_target.clicked.connect(win.choose_device_sync_target_dir)
    sync_tgt_layout.addWidget(win.btn_choose_sync_target)

    win.btn_detect_sync_target = QPushButton(tr("settings.btn_detect_reader"))
    win.btn_detect_sync_target.setCursor(Qt.CursorShape.PointingHandCursor)
    win.btn_detect_sync_target.clicked.connect(win.detect_device_sync_target_clicked)
    sync_tgt_layout.addWidget(win.btn_detect_sync_target)

    _register_row(
        win, card_sync, "delivery", l_sync,
        tr("settings.lbl_sync_target"),
        tr("settings.desc_sync_target"),
        sync_tgt_widget,
        cond=lambda: _cur_sync_mode() in ("mtp", "usb", "folder"),
    )

    # --- Kobo DB (KoboReader.sqlite): автополки и запись серии с первого подключения ---
    kobo_mode_cond = lambda: _cur_sync_mode() in ("usb", "folder")  # noqa: E731
    kobo_on_cond = lambda: kobo_mode_cond() and _is_true(win, "kobo_db_sync_enabled", "true")  # noqa: E731

    win.kobo_db_enabled_selector = PillSelector(
        [(tr("settings.opt_on"), "true"), (tr("settings.opt_off"), "false")],
        default=str(win.app_settings.get("kobo_db_sync_enabled", "true")),
        callback=lambda v: win.on_kobo_db_field_changed("kobo_db_sync_enabled", v),
    )
    _register_row(
        win, card_sync, "delivery", l_sync,
        tr("settings.lbl_kobo_db_enable"),
        tr("settings.desc_kobo_db_enable"),
        win.kobo_db_enabled_selector,
        cond=kobo_mode_cond,
    )

    win.kobo_shelf_mode_selector = PillSelector(
        [
            (tr("settings.opt_kobo_shelf_off"), "off"),
            (tr("settings.opt_kobo_shelf_series"), "series"),
            (tr("settings.opt_kobo_shelf_genre"), "genre"),
            (tr("settings.opt_kobo_shelf_both"), "series_and_genre"),
        ],
        default=str(win.app_settings.get("kobo_shelf_mode", "series")),
        callback=lambda v: win.on_kobo_db_field_changed("kobo_shelf_mode", v),
    )
    _register_row(
        win, card_sync, "delivery", l_sync,
        tr("settings.lbl_kobo_shelf_mode"),
        tr("settings.desc_kobo_shelf_mode"),
        win.kobo_shelf_mode_selector,
        cond=kobo_on_cond,
    )

    win.kobo_first_plug_selector = PillSelector(
        [(tr("settings.opt_on"), "true"), (tr("settings.opt_off"), "false")],
        default=str(win.app_settings.get("kobo_write_series_first_plug", "true")),
        callback=lambda v: win.on_kobo_db_field_changed("kobo_write_series_first_plug", v),
    )
    _register_row(
        win, card_sync, "delivery", l_sync,
        tr("settings.lbl_kobo_first_plug"),
        tr("settings.desc_kobo_first_plug"),
        win.kobo_first_plug_selector,
        cond=kobo_on_cond,
    )

    # --- reMarkable (USB Web / SSH / Cloud API) ---
    rm_cond = lambda: _cur_sync_mode() == "remarkable"  # noqa: E731
    win.remarkable_transport_selector = PillSelector(
        [
            (tr("settings.opt_rm_usb_web"), "usb_web"),
            (tr("settings.opt_rm_ssh"), "ssh"),
            (tr("settings.opt_rm_cloud"), "cloud"),
        ],
        default=_cur_rm_transport(),
        callback=lambda v: win.on_remarkable_field_changed("remarkable_transport", v),
    )
    _register_row(
        win, card_sync, "delivery", l_sync,
        tr("settings.lbl_rm_transport"),
        tr("settings.desc_rm_transport"),
        win.remarkable_transport_selector,
        cond=rm_cond,
    )

    win.remarkable_host_edit = QLineEdit(str(win.app_settings.get("remarkable_host", "10.11.99.1")))
    win.remarkable_host_edit.setPlaceholderText("10.11.99.1")
    win.remarkable_host_edit.setMinimumWidth(220)
    win.remarkable_host_edit.textChanged.connect(lambda v: win.on_remarkable_field_changed("remarkable_host", v))
    _register_row(
        win, card_sync, "delivery", l_sync,
        tr("settings.lbl_rm_host"),
        tr("settings.desc_rm_host"),
        win.remarkable_host_edit,
        cond=lambda: rm_cond() and _cur_rm_transport() in ("usb_web", "ssh"),
    )

    rm_ssh_widget = QWidget()
    rm_ssh_layout = QHBoxLayout(rm_ssh_widget)
    rm_ssh_layout.setContentsMargins(0, 0, 0, 0)
    rm_ssh_layout.setSpacing(8)
    win.remarkable_ssh_user_edit = QLineEdit(str(win.app_settings.get("remarkable_ssh_user", "root")))
    win.remarkable_ssh_user_edit.setPlaceholderText("root")
    win.remarkable_ssh_user_edit.setFixedWidth(96)
    win.remarkable_ssh_user_edit.textChanged.connect(lambda v: win.on_remarkable_field_changed("remarkable_ssh_user", v))
    rm_ssh_layout.addWidget(win.remarkable_ssh_user_edit)
    win.remarkable_ssh_key_edit = QLineEdit(str(win.app_settings.get("remarkable_ssh_key", "")))
    win.remarkable_ssh_key_edit.setPlaceholderText(tr("settings.ph_ssh_key"))
    win.remarkable_ssh_key_edit.setMinimumWidth(180)
    win.remarkable_ssh_key_edit.textChanged.connect(lambda v: win.on_remarkable_field_changed("remarkable_ssh_key", v))
    rm_ssh_layout.addWidget(win.remarkable_ssh_key_edit)
    btn_rm_key = QPushButton(tr("settings.btn_choose_dir"))
    btn_rm_key.setCursor(Qt.CursorShape.PointingHandCursor)
    btn_rm_key.clicked.connect(win.choose_remarkable_ssh_key_clicked)
    rm_ssh_layout.addWidget(btn_rm_key)
    _register_row(
        win, card_sync, "delivery", l_sync,
        tr("settings.lbl_rm_ssh_auth"),
        tr("settings.desc_rm_ssh_auth"),
        rm_ssh_widget,
        cond=lambda: rm_cond() and _cur_rm_transport() == "ssh",
    )

    win.remarkable_cloud_url_edit = QLineEdit(str(win.app_settings.get("remarkable_cloud_url", "")))
    win.remarkable_cloud_url_edit.setPlaceholderText("https://...")
    win.remarkable_cloud_url_edit.setMinimumWidth(260)
    win.remarkable_cloud_url_edit.textChanged.connect(lambda v: win.on_remarkable_field_changed("remarkable_cloud_url", v))
    _register_row(
        win, card_sync, "delivery", l_sync,
        tr("settings.lbl_rm_cloud_url"),
        tr("settings.desc_rm_cloud_url"),
        win.remarkable_cloud_url_edit,
        cond=lambda: rm_cond() and _cur_rm_transport() == "cloud",
    )

    rm_cloud_tok_widget = QWidget()
    rm_cloud_tok_lay = QHBoxLayout(rm_cloud_tok_widget)
    rm_cloud_tok_lay.setContentsMargins(0, 0, 0, 0)
    rm_cloud_tok_lay.setSpacing(8)
    win.remarkable_cloud_token_edit = QLineEdit(str(win.app_settings.get("remarkable_cloud_token", "")))
    win.remarkable_cloud_token_edit.setPlaceholderText(tr("settings.ph_rm_cloud_token"))
    win.remarkable_cloud_token_edit.setEchoMode(QLineEdit.EchoMode.Password)
    win.remarkable_cloud_token_edit.setMinimumWidth(200)
    win.remarkable_cloud_token_edit.textChanged.connect(
        lambda v: win.on_remarkable_field_changed("remarkable_cloud_token", v)
    )
    rm_cloud_tok_lay.addWidget(win.remarkable_cloud_token_edit)
    win.btn_rm_pair_cloud = QPushButton(tr("settings.btn_rm_pair"))
    win.btn_rm_pair_cloud.setCursor(Qt.CursorShape.PointingHandCursor)
    win.btn_rm_pair_cloud.clicked.connect(win.pair_remarkable_cloud_clicked)
    rm_cloud_tok_lay.addWidget(win.btn_rm_pair_cloud)
    _register_row(
        win, card_sync, "delivery", l_sync,
        tr("settings.lbl_rm_cloud_token"),
        tr("settings.desc_rm_cloud_token"),
        rm_cloud_tok_widget,
        cond=lambda: rm_cond() and _cur_rm_transport() == "cloud",
    )

    # --- WebDAV (Nextcloud / Synology / NAS) ---
    wd_cond = lambda: _cur_sync_mode() == "webdav"  # noqa: E731
    win.webdav_url_edit = QLineEdit(str(win.app_settings.get("webdav_url", "")))
    win.webdav_url_edit.setPlaceholderText("https://nas.local:5006/Books")
    win.webdav_url_edit.setMinimumWidth(280)
    win.webdav_url_edit.textChanged.connect(lambda v: win.on_network_delivery_field_changed("webdav_url", v))
    _register_row(
        win, card_sync, "delivery", l_sync,
        tr("settings.lbl_webdav_url"),
        tr("settings.desc_webdav_url"),
        win.webdav_url_edit,
        cond=wd_cond,
    )

    wd_auth_widget = QWidget()
    wd_auth_lay = QHBoxLayout(wd_auth_widget)
    wd_auth_lay.setContentsMargins(0, 0, 0, 0)
    wd_auth_lay.setSpacing(8)
    win.webdav_user_edit = QLineEdit(str(win.app_settings.get("webdav_username", "")))
    win.webdav_user_edit.setPlaceholderText(tr("settings.ph_opds_user"))
    win.webdav_user_edit.setFixedWidth(160)
    win.webdav_user_edit.textChanged.connect(lambda v: win.on_network_delivery_field_changed("webdav_username", v))
    wd_auth_lay.addWidget(win.webdav_user_edit)
    win.webdav_pass_edit = QLineEdit(str(win.app_settings.get("webdav_password", "")))
    win.webdav_pass_edit.setPlaceholderText(tr("settings.ph_password"))
    win.webdav_pass_edit.setEchoMode(QLineEdit.EchoMode.Password)
    win.webdav_pass_edit.setFixedWidth(160)
    win.webdav_pass_edit.textChanged.connect(lambda v: win.on_network_delivery_field_changed("webdav_password", v))
    wd_auth_lay.addWidget(win.webdav_pass_edit)
    _register_row(
        win, card_sync, "delivery", l_sync,
        tr("settings.lbl_webdav_auth"),
        tr("settings.desc_webdav_auth"),
        wd_auth_widget,
        cond=wd_cond,
    )

    win.webdav_remote_dir_edit = QLineEdit(str(win.app_settings.get("webdav_remote_dir", "")))
    win.webdav_remote_dir_edit.setPlaceholderText("Books/Inbox")
    win.webdav_remote_dir_edit.setMinimumWidth(220)
    win.webdav_remote_dir_edit.textChanged.connect(lambda v: win.on_network_delivery_field_changed("webdav_remote_dir", v))
    _register_row(
        win, card_sync, "delivery", l_sync,
        tr("settings.lbl_remote_dir"),
        tr("settings.desc_remote_dir"),
        win.webdav_remote_dir_edit,
        cond=wd_cond,
    )

    # --- SFTP (SSH / NAS) ---
    sftp_cond = lambda: _cur_sync_mode() == "sftp"  # noqa: E731
    sftp_srv_widget = QWidget()
    sftp_srv_lay = QHBoxLayout(sftp_srv_widget)
    sftp_srv_lay.setContentsMargins(0, 0, 0, 0)
    sftp_srv_lay.setSpacing(8)
    win.sftp_host_edit = QLineEdit(str(win.app_settings.get("sftp_host", "")))
    win.sftp_host_edit.setPlaceholderText("nas.local")
    win.sftp_host_edit.setFixedWidth(200)
    win.sftp_host_edit.textChanged.connect(lambda v: win.on_network_delivery_field_changed("sftp_host", v))
    sftp_srv_lay.addWidget(win.sftp_host_edit)
    sftp_srv_lay.addWidget(QLabel(tr("settings.lbl_port")))
    win.sftp_port_edit = QLineEdit(str(win.app_settings.get("sftp_port", "22")))
    win.sftp_port_edit.setProperty("mono", True)
    win.sftp_port_edit.setPlaceholderText("22")
    win.sftp_port_edit.setFixedWidth(64)
    win.sftp_port_edit.textChanged.connect(lambda v: win.on_network_delivery_field_changed("sftp_port", v))
    sftp_srv_lay.addWidget(win.sftp_port_edit)
    _register_row(
        win, card_sync, "delivery", l_sync,
        tr("settings.lbl_sftp_server"),
        tr("settings.desc_sftp_server"),
        sftp_srv_widget,
        cond=sftp_cond,
    )

    sftp_auth_widget = QWidget()
    sftp_auth_lay = QHBoxLayout(sftp_auth_widget)
    sftp_auth_lay.setContentsMargins(0, 0, 0, 0)
    sftp_auth_lay.setSpacing(8)
    win.sftp_user_edit = QLineEdit(str(win.app_settings.get("sftp_username", "")))
    win.sftp_user_edit.setPlaceholderText(tr("settings.ph_opds_user"))
    win.sftp_user_edit.setFixedWidth(120)
    win.sftp_user_edit.textChanged.connect(lambda v: win.on_network_delivery_field_changed("sftp_username", v))
    sftp_auth_lay.addWidget(win.sftp_user_edit)
    win.sftp_key_edit = QLineEdit(str(win.app_settings.get("sftp_key_path", "")))
    win.sftp_key_edit.setPlaceholderText(tr("settings.ph_ssh_key"))
    win.sftp_key_edit.setMinimumWidth(160)
    win.sftp_key_edit.textChanged.connect(lambda v: win.on_network_delivery_field_changed("sftp_key_path", v))
    sftp_auth_lay.addWidget(win.sftp_key_edit)
    btn_sftp_key = QPushButton(tr("settings.btn_choose_dir"))
    btn_sftp_key.setCursor(Qt.CursorShape.PointingHandCursor)
    btn_sftp_key.clicked.connect(win.choose_sftp_key_clicked)
    sftp_auth_lay.addWidget(btn_sftp_key)
    _register_row(
        win, card_sync, "delivery", l_sync,
        tr("settings.lbl_sftp_auth"),
        tr("settings.desc_sftp_auth"),
        sftp_auth_widget,
        cond=sftp_cond,
    )

    win.sftp_remote_dir_edit = QLineEdit(str(win.app_settings.get("sftp_remote_dir", "")))
    win.sftp_remote_dir_edit.setPlaceholderText("/volume1/Books")
    win.sftp_remote_dir_edit.setMinimumWidth(220)
    win.sftp_remote_dir_edit.textChanged.connect(lambda v: win.on_network_delivery_field_changed("sftp_remote_dir", v))
    _register_row(
        win, card_sync, "delivery", l_sync,
        tr("settings.lbl_remote_dir"),
        tr("settings.desc_remote_dir"),
        win.sftp_remote_dir_edit,
        cond=sftp_cond,
    )

    # --- KOReader Wireless Push ---
    kr_cond = lambda: _cur_sync_mode() == "koreader"  # noqa: E731
    kr_srv_widget = QWidget()
    kr_srv_lay = QHBoxLayout(kr_srv_widget)
    kr_srv_lay.setContentsMargins(0, 0, 0, 0)
    kr_srv_lay.setSpacing(8)
    win.koreader_host_edit = QLineEdit(str(win.app_settings.get("koreader_host", "")))
    win.koreader_host_edit.setPlaceholderText(tr("settings.ph_koreader_host"))
    win.koreader_host_edit.setMinimumWidth(200)
    win.koreader_host_edit.textChanged.connect(lambda v: win.on_network_delivery_field_changed("koreader_host", v))
    kr_srv_lay.addWidget(win.koreader_host_edit)
    kr_srv_lay.addWidget(QLabel(tr("settings.lbl_port")))
    win.koreader_port_edit = QLineEdit(str(win.app_settings.get("koreader_port", "9090")))
    win.koreader_port_edit.setProperty("mono", True)
    win.koreader_port_edit.setPlaceholderText("9090")
    win.koreader_port_edit.setFixedWidth(68)
    win.koreader_port_edit.textChanged.connect(lambda v: win.on_network_delivery_field_changed("koreader_port", v))
    kr_srv_lay.addWidget(win.koreader_port_edit)
    _register_row(
        win, card_sync, "delivery", l_sync,
        tr("settings.lbl_koreader_server"),
        tr("settings.desc_koreader_server"),
        kr_srv_widget,
        cond=kr_cond,
    )

    kr_opt_widget = QWidget()
    kr_opt_lay = QHBoxLayout(kr_opt_widget)
    kr_opt_lay.setContentsMargins(0, 0, 0, 0)
    kr_opt_lay.setSpacing(8)
    win.koreader_pass_edit = QLineEdit(str(win.app_settings.get("koreader_password", "")))
    win.koreader_pass_edit.setPlaceholderText(tr("settings.ph_password"))
    win.koreader_pass_edit.setEchoMode(QLineEdit.EchoMode.Password)
    win.koreader_pass_edit.setFixedWidth(150)
    win.koreader_pass_edit.textChanged.connect(lambda v: win.on_network_delivery_field_changed("koreader_password", v))
    kr_opt_lay.addWidget(win.koreader_pass_edit)
    win.koreader_remote_dir_edit = QLineEdit(str(win.app_settings.get("koreader_remote_dir", "")))
    win.koreader_remote_dir_edit.setPlaceholderText(tr("settings.ph_koreader_dir"))
    win.koreader_remote_dir_edit.setFixedWidth(160)
    win.koreader_remote_dir_edit.textChanged.connect(
        lambda v: win.on_network_delivery_field_changed("koreader_remote_dir", v)
    )
    kr_opt_lay.addWidget(win.koreader_remote_dir_edit)
    _register_row(
        win, card_sync, "delivery", l_sync,
        tr("settings.lbl_koreader_opts"),
        tr("settings.desc_koreader_opts"),
        kr_opt_widget,
        cond=kr_cond,
    )

    win.device_sync_delete_after_selector = PillSelector(
        [(tr("settings.opt_off"), "false"), (tr("settings.opt_on"), "true")],
        default=str(win.app_settings.get("device_sync_delete_after_send", "false")),
        callback=win.on_device_sync_delete_after_changed,
    )
    _register_row(
        win, card_sync, "delivery", l_sync,
        tr("settings.lbl_sync_delete_after"),
        tr("settings.desc_sync_delete_after"),
        win.device_sync_delete_after_selector,
    )

    sync_act_widget = QWidget()
    sync_act_layout = QHBoxLayout(sync_act_widget)
    sync_act_layout.setContentsMargins(0, 0, 0, 0)
    sync_act_layout.setSpacing(8)

    win.btn_sync_test_conn = QPushButton(tr("settings.btn_sync_test_conn"))
    win.btn_sync_test_conn.setCursor(Qt.CursorShape.PointingHandCursor)
    win.btn_sync_test_conn.clicked.connect(win.test_device_sync_connection_clicked)
    sync_act_layout.addWidget(win.btn_sync_test_conn)
    _register_sub_cond(
        win,
        win.btn_sync_test_conn,
        lambda: _cur_sync_mode() in ("remarkable", "webdav", "sftp", "koreader"),
    )

    win.btn_sync_dry_run = QPushButton(tr("settings.btn_sync_dry_run"))
    win.btn_sync_dry_run.setCursor(Qt.CursorShape.PointingHandCursor)
    win.btn_sync_dry_run.clicked.connect(lambda: win.run_device_sync(dry_run=True))
    sync_act_layout.addWidget(win.btn_sync_dry_run)

    win.btn_sync_now = QPushButton(tr("settings.btn_sync_now"))
    win.btn_sync_now.setObjectName("SecondaryButton")
    win.btn_sync_now.setProperty("variant", "secondary")
    win.btn_sync_now.setCursor(Qt.CursorShape.PointingHandCursor)
    win.btn_sync_now.clicked.connect(lambda: win.run_device_sync(dry_run=False))
    sync_act_layout.addWidget(win.btn_sync_now)

    _register_row(
        win, card_sync, "delivery", l_sync,
        tr("settings.lbl_sync_action"),
        tr("settings.desc_sync_action"),
        sync_act_widget,
    )
    s_layout.addWidget(card_sync)


def _build_lan_server_section(win, s_layout):
    title = tr("settings.sec_lan_server")
    card_lan, l_lan = create_section_card(title)
    _register_card(win, card_lan, "delivery", title)

    def _cur_lan_auth():
        return str(win.app_settings.get("lan_server_auth_mode", "none") or "none").strip().lower()

    ctrl_widget = QWidget()
    ctrl_lay = QHBoxLayout(ctrl_widget)
    ctrl_lay.setContentsMargins(0, 0, 0, 0)
    ctrl_lay.setSpacing(8)

    win.lbl_lan_settings_status = QLabel(tr("settings.lan_status_stopped"))
    win.lbl_lan_settings_status.setObjectName("RowDesc")
    ctrl_lay.addWidget(win.lbl_lan_settings_status)

    win.btn_lan_settings_toggle = QPushButton(tr("settings.btn_lan_start"))
    win.btn_lan_settings_toggle.setObjectName("AccentButton")
    win.btn_lan_settings_toggle.setProperty("variant", "primary")
    win.btn_lan_settings_toggle.setCursor(Qt.CursorShape.PointingHandCursor)
    win.btn_lan_settings_toggle.clicked.connect(win.toggle_lan_server_background)
    ctrl_lay.addWidget(win.btn_lan_settings_toggle)

    win.btn_lan_settings_qr = QPushButton(tr("settings.btn_lan_show_qr"))
    win.btn_lan_settings_qr.setObjectName("SecondaryButton")
    win.btn_lan_settings_qr.setProperty("variant", "secondary")
    win.btn_lan_settings_qr.setCursor(Qt.CursorShape.PointingHandCursor)
    win.btn_lan_settings_qr.clicked.connect(lambda: win.open_lan_server_dialog(initial_mode="web"))
    ctrl_lay.addWidget(win.btn_lan_settings_qr)

    _register_row(
        win, card_lan, "delivery", l_lan,
        tr("settings.lbl_lan_status"),
        tr("settings.desc_lan_status"),
        ctrl_widget,
    )

    win.lan_port_edit = QLineEdit(str(win.app_settings.get("lan_server_port", "8787")))
    win.lan_port_edit.setProperty("mono", True)
    win.lan_port_edit.setPlaceholderText("8787")
    win.lan_port_edit.setFixedWidth(96)
    win.lan_port_edit.setAlignment(Qt.AlignmentFlag.AlignCenter)
    win.lan_port_edit.textEdited.connect(
        lambda v: win.on_lan_server_setting_changed("lan_server_port", v.strip())
        if v.strip().isdigit()
        else None
    )
    _register_row(
        win, card_lan, "delivery", l_lan,
        tr("settings.lbl_lan_port"),
        tr("settings.desc_lan_port"),
        win.lan_port_edit,
    )

    win.lan_opds_enabled_selector = PillSelector(
        [(tr("settings.opt_on"), "true"), (tr("settings.opt_off"), "false")],
        default=str(win.app_settings.get("lan_server_opds_enabled", "true")),
        callback=lambda v: win.on_lan_server_setting_changed("lan_server_opds_enabled", v),
    )
    _register_row(
        win, card_lan, "delivery", l_lan,
        tr("settings.lbl_lan_opds_enable"),
        tr("settings.desc_lan_opds_enable"),
        win.lan_opds_enabled_selector,
    )

    win.lan_bg_mode_selector = PillSelector(
        [(tr("settings.opt_off"), "false"), (tr("settings.opt_on"), "true")],
        default=str(win.app_settings.get("lan_server_background_mode", "false")),
        callback=lambda v: win.on_lan_server_setting_changed("lan_server_background_mode", v),
    )
    _register_row(
        win, card_lan, "delivery", l_lan,
        tr("settings.lbl_lan_bg_mode"),
        tr("settings.desc_lan_bg_mode"),
        win.lan_bg_mode_selector,
    )

    win.lan_autostart_selector = PillSelector(
        [(tr("settings.opt_off"), "false"), (tr("settings.opt_on"), "true")],
        default=str(win.app_settings.get("lan_server_autostart", "false")),
        callback=lambda v: win.on_lan_server_setting_changed("lan_server_autostart", v),
    )
    _register_row(
        win, card_lan, "delivery", l_lan,
        tr("settings.lbl_lan_autostart"),
        tr("settings.desc_lan_autostart"),
        win.lan_autostart_selector,
    )

    win.lan_auth_mode_combo = FormatComboBox()
    win.lan_auth_mode_combo.setMinimumWidth(220)
    for lbl_k, val in (
        ("lan_server.auth_none", "none"),
        ("lan_server.auth_token", "token"),
        ("lan_server.auth_basic", "basic"),
    ):
        win.lan_auth_mode_combo.addItem(tr(lbl_k), val)
    a_idx = win.lan_auth_mode_combo.findData(_cur_lan_auth())
    win.lan_auth_mode_combo.setCurrentIndex(a_idx if a_idx >= 0 else 0)
    win.lan_auth_mode_combo.currentIndexChanged.connect(
        lambda idx: win.on_lan_server_setting_changed("lan_server_auth_mode", win.lan_auth_mode_combo.itemData(idx))
        if idx >= 0 and win.lan_auth_mode_combo.itemData(idx)
        else None
    )
    _register_row(
        win, card_lan, "delivery", l_lan,
        tr("settings.lbl_lan_auth_mode"),
        tr("settings.desc_lan_auth_mode"),
        win.lan_auth_mode_combo,
    )

    lan_creds_widget = QWidget()
    lan_creds_lay = QHBoxLayout(lan_creds_widget)
    lan_creds_lay.setContentsMargins(0, 0, 0, 0)
    lan_creds_lay.setSpacing(8)
    win.lan_user_edit = QLineEdit(str(win.app_settings.get("lan_server_username", "fbc")))
    win.lan_user_edit.setPlaceholderText(tr("lan_server.ph_username"))
    win.lan_user_edit.setFixedWidth(150)
    win.lan_user_edit.textChanged.connect(
        lambda v: win.on_lan_server_setting_changed("lan_server_username", v.strip() or "fbc")
    )
    lan_creds_lay.addWidget(win.lan_user_edit)
    win.lan_pass_edit = QLineEdit(str(win.app_settings.get("lan_server_password", "")))
    win.lan_pass_edit.setPlaceholderText(tr("lan_server.ph_password"))
    win.lan_pass_edit.setEchoMode(QLineEdit.EchoMode.Password)
    win.lan_pass_edit.setFixedWidth(160)
    win.lan_pass_edit.textChanged.connect(
        lambda v: win.on_lan_server_setting_changed("lan_server_password", v)
    )
    lan_creds_lay.addWidget(win.lan_pass_edit)
    _register_row(
        win, card_lan, "delivery", l_lan,
        tr("settings.lbl_lan_creds"),
        tr("settings.desc_lan_creds"),
        lan_creds_widget,
        cond=lambda: _cur_lan_auth() == "basic",
    )

    win.lan_only_selector = PillSelector(
        [(tr("settings.opt_on"), "true"), (tr("settings.opt_off"), "false")],
        default=str(win.app_settings.get("lan_server_lan_only", "true")),
        callback=lambda v: win.on_lan_server_setting_changed("lan_server_lan_only", v),
    )
    _register_row(
        win, card_lan, "delivery", l_lan,
        tr("settings.lbl_lan_only"),
        tr("settings.desc_lan_only"),
        win.lan_only_selector,
    )

    s_layout.addWidget(card_lan)
    if hasattr(win, "refresh_lan_server_ui_state"):
        win.refresh_lan_server_ui_state()


def _build_email_section(win, s_layout):
    title = tr("settings.sec_email")
    card_email, l_email = create_section_card(title)
    _register_card(win, card_email, "delivery", title)

    win.email_auto_selector = PillSelector(
        [(tr("settings.opt_off"), "false"), (tr("settings.opt_on"), "true")],
        default=str(win.app_settings.get("email_auto_send", "false")),
        callback=win.on_email_auto_changed,
    )
    _register_row(
        win, card_email, "delivery", l_email,
        tr("settings.lbl_email_auto"),
        tr("settings.desc_email_auto"),
        win.email_auto_selector,
    )

    smtp_srv_widget = QWidget()
    smtp_srv_layout = QHBoxLayout(smtp_srv_widget)
    smtp_srv_layout.setContentsMargins(0, 0, 0, 0)
    smtp_srv_layout.setSpacing(8)

    win.smtp_host_edit = QLineEdit(win.app_settings.get("smtp_host", ""))
    win.smtp_host_edit.setPlaceholderText("smtp.example.com")
    win.smtp_host_edit.setFixedWidth(200)
    win.smtp_host_edit.textChanged.connect(lambda v: win.on_email_field_changed("smtp_host", v))
    smtp_srv_layout.addWidget(win.smtp_host_edit)

    smtp_srv_layout.addWidget(QLabel(tr("settings.lbl_port")))
    win.smtp_port_edit = QLineEdit(str(win.app_settings.get("smtp_port", "465")))
    win.smtp_port_edit.setProperty("mono", True)
    win.smtp_port_edit.setPlaceholderText("465")
    win.smtp_port_edit.setFixedWidth(68)
    win.smtp_port_edit.textChanged.connect(lambda v: win.on_email_field_changed("smtp_port", v))
    smtp_srv_layout.addWidget(win.smtp_port_edit)

    win.smtp_sec_selector = PillSelector(
        [("SSL", "ssl"), ("STARTTLS", "starttls"), (tr("settings.opt_none"), "none")],
        default=win.app_settings.get("smtp_security", "ssl"),
        callback=lambda v: win.on_email_field_changed("smtp_security", v),
    )
    smtp_srv_layout.addWidget(win.smtp_sec_selector)

    _register_row(
        win, card_email, "delivery", l_email,
        tr("settings.lbl_smtp"),
        tr("settings.desc_smtp"),
        smtp_srv_widget,
    )

    smtp_auth_widget = QWidget()
    smtp_auth_layout = QHBoxLayout(smtp_auth_widget)
    smtp_auth_layout.setContentsMargins(0, 0, 0, 0)
    smtp_auth_layout.setSpacing(8)

    win.smtp_user_edit = QLineEdit(win.app_settings.get("smtp_user", ""))
    win.smtp_user_edit.setPlaceholderText("user@example.com")
    win.smtp_user_edit.setFixedWidth(185)
    win.smtp_user_edit.textChanged.connect(lambda v: win.on_email_field_changed("smtp_user", v))
    smtp_auth_layout.addWidget(win.smtp_user_edit)

    win.smtp_pass_edit = QLineEdit(win.app_settings.get("smtp_password", ""))
    win.smtp_pass_edit.setPlaceholderText(tr("settings.ph_password"))
    win.smtp_pass_edit.setEchoMode(QLineEdit.EchoMode.Password)
    win.smtp_pass_edit.setFixedWidth(185)
    win.smtp_pass_edit.textChanged.connect(lambda v: win.on_email_field_changed("smtp_password", v))
    smtp_auth_layout.addWidget(win.smtp_pass_edit)

    _register_row(
        win, card_email, "delivery", l_email,
        tr("settings.lbl_creds"),
        tr("settings.desc_creds"),
        smtp_auth_widget,
    )

    if not is_secure_password_storage_available():
        lbl_kr_warn = QLabel(tr("settings.email_keyring_warning"))
        lbl_kr_warn.setObjectName("RowDesc")
        lbl_kr_warn.setWordWrap(True)
        lbl_kr_warn.setProperty("status", "warn")
        l_email.addWidget(lbl_kr_warn)

    email_addr_widget = QWidget()
    email_addr_layout = QHBoxLayout(email_addr_widget)
    email_addr_layout.setContentsMargins(0, 0, 0, 0)
    email_addr_layout.setSpacing(8)

    win.email_from_edit = QLineEdit(win.app_settings.get("email_from", ""))
    win.email_from_edit.setPlaceholderText(tr("settings.ph_sender"))
    win.email_from_edit.setFixedWidth(185)
    win.email_from_edit.textChanged.connect(lambda v: win.on_email_field_changed("email_from", v))
    email_addr_layout.addWidget(win.email_from_edit)

    email_addr_layout.addWidget(QLabel(tr("settings.lbl_to")))
    win.email_to_edit = QLineEdit(win.app_settings.get("email_to", ""))
    win.email_to_edit.setPlaceholderText("reader@kindle.com")
    win.email_to_edit.setFixedWidth(185)
    win.email_to_edit.textChanged.connect(lambda v: win.on_email_field_changed("email_to", v))
    email_addr_layout.addWidget(win.email_to_edit)

    _register_row(
        win, card_email, "delivery", l_email,
        tr("settings.lbl_addrs"),
        tr("settings.desc_addrs"),
        email_addr_widget,
    )

    win.btn_test_email = QPushButton(tr("settings.btn_test_email"))
    win.btn_test_email.setObjectName("SecondaryButton")
    win.btn_test_email.setProperty("variant", "secondary")
    win.btn_test_email.setCursor(Qt.CursorShape.PointingHandCursor)
    win.btn_test_email.clicked.connect(win.send_test_email_clicked)
    _register_row(
        win, card_email, "delivery", l_email,
        tr("settings.lbl_email_test"),
        tr("settings.desc_email_test"),
        win.btn_test_email,
    )
    s_layout.addWidget(card_email)


def _build_watch_folder_section(win, s_layout):
    title = tr("watch.sec_watch_tray")
    card_watch, l_watch = create_section_card(title)
    _register_card(win, card_watch, "automation", title)

    win.tray_enabled_selector = PillSelector(
        [(tr("settings.opt_off"), "false"), (tr("settings.opt_on"), "true")],
        default=str(win.app_settings.get("tray_enabled", "false")),
        callback=win.on_tray_enabled_changed,
    )
    _register_row(
        win, card_watch, "automation", l_watch,
        tr("watch.lbl_tray_enabled"),
        tr("watch.desc_tray_enabled"),
        win.tray_enabled_selector,
    )

    tray_cond = lambda: _is_true(win, "tray_enabled", "false")  # noqa: E731

    win.tray_minimize_selector = PillSelector(
        [(tr("settings.opt_off"), "false"), (tr("settings.opt_on"), "true")],
        default=str(win.app_settings.get("tray_minimize_on_close", "false")),
        callback=win.on_tray_minimize_on_close_changed,
    )
    _register_row(
        win, card_watch, "automation", l_watch,
        tr("watch.lbl_tray_minimize"),
        tr("watch.desc_tray_minimize"),
        win.tray_minimize_selector,
        cond=tray_cond,
    )

    if sys.platform == "darwin":
        win.tray_hide_dock_selector = PillSelector(
            [(tr("settings.opt_off"), "false"), (tr("settings.opt_on"), "true")],
            default=str(win.app_settings.get("tray_hide_dock_macos", "false")),
            callback=win.on_tray_hide_dock_changed,
        )
        _register_row(
            win, card_watch, "automation", l_watch,
            tr("watch.lbl_hide_dock"),
            tr("watch.desc_hide_dock"),
            win.tray_hide_dock_selector,
            cond=tray_cond,
        )

    if is_autostart_supported():
        win.autostart_selector = PillSelector(
            [(tr("settings.opt_off"), "false"), (tr("settings.opt_on"), "true")],
            default=str(win.app_settings.get("autostart_enabled", "false")),
            callback=win.on_autostart_changed,
        )
        _register_row(
            win, card_watch, "automation", l_watch,
            tr("watch.lbl_autostart"),
            tr("watch.desc_autostart"),
            win.autostart_selector,
            cond=tray_cond,
        )

    win.watch_notify_selector = PillSelector(
        [(tr("settings.opt_off"), "false"), (tr("settings.opt_on"), "true")],
        default=str(win.app_settings.get("watch_notifications_enabled", "true")),
        callback=win.on_watch_notifications_changed,
    )
    _register_row(
        win, card_watch, "automation", l_watch,
        tr("watch.lbl_notifications"),
        tr("watch.desc_notifications"),
        win.watch_notify_selector,
    )

    watch_btn_row = QWidget()
    watch_btn_lay = QHBoxLayout(watch_btn_row)
    watch_btn_lay.setContentsMargins(0, 0, 0, 0)
    watch_btn_lay.setSpacing(8)

    win.btn_watch_add = QPushButton(tr("watch.btn_add"))
    win.btn_watch_add.setObjectName("AccentButton")
    win.btn_watch_add.setProperty("variant", "primary")
    win.btn_watch_add.setCursor(Qt.CursorShape.PointingHandCursor)
    win.btn_watch_add.clicked.connect(win.add_watch_folder_clicked)
    watch_btn_lay.addWidget(win.btn_watch_add)

    win.btn_watch_edit = QPushButton(tr("watch.btn_edit"))
    win.btn_watch_edit.setObjectName("SecondaryButton")
    win.btn_watch_edit.setProperty("variant", "secondary")
    win.btn_watch_edit.setCursor(Qt.CursorShape.PointingHandCursor)
    win.btn_watch_edit.clicked.connect(win.edit_watch_folder_clicked)
    watch_btn_lay.addWidget(win.btn_watch_edit)

    win.btn_watch_delete = QPushButton(tr("watch.btn_delete"))
    win.btn_watch_delete.setCursor(Qt.CursorShape.PointingHandCursor)
    win.btn_watch_delete.clicked.connect(win.delete_watch_folder_clicked)
    watch_btn_lay.addWidget(win.btn_watch_delete)

    win.watch_table = QTableWidget(0, 6)
    win.watch_table.setAlternatingRowColors(False)
    win.watch_table.setShowGrid(False)
    win.watch_table.setHorizontalHeaderLabels([
        tr("watch.col_enabled"),
        tr("watch.col_name"),
        tr("watch.col_folder"),
        tr("watch.col_preset"),
        tr("watch.col_delivery"),
        tr("watch.col_status"),
    ])
    win.watch_table.verticalHeader().setVisible(False)
    win.watch_table.verticalHeader().setDefaultSectionSize(32)
    win.watch_table_row_delegate = RoundedRowDelegate(win.watch_table)
    win.watch_table.setItemDelegate(win.watch_table_row_delegate)
    win.watch_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
    win.watch_table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
    win.watch_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
    win.watch_table.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
    win.watch_table.customContextMenuRequested.connect(win.on_watch_table_context_menu)
    win.watch_table.setMinimumHeight(130)
    win.watch_table.setMaximumHeight(220)
    win.watch_table.doubleClicked.connect(lambda _idx: win.edit_watch_folder_clicked())

    _register_row(
        win, card_watch, "automation", l_watch,
        tr("watch.lbl_folders_list"),
        tr("watch.desc_folders_list"),
        watch_btn_row,
        extra_widgets=[(win.watch_table, lambda: True)],
    )
    l_watch.addWidget(win.watch_table)

    s_layout.addWidget(card_watch)
    if hasattr(win, "refresh_watch_folders_table"):
        win.refresh_watch_folders_table()


def _build_metadata_lookup_section(win, s_layout):
    title = tr("settings.sec_metadata_lookup")
    card_lookup, l_lookup = create_section_card(title)
    _register_card(win, card_lookup, "automation", title)

    prov_widget = QWidget()
    prov_layout = QHBoxLayout(prov_widget)
    prov_layout.setContentsMargins(0, 0, 0, 0)
    prov_layout.setSpacing(12)
    active_provs = _active_metadata_providers(win)
    win.lookup_provider_checks = {}
    for pid in DEFAULT_PROVIDER_ORDER:
        label = PROVIDER_LABELS.get(pid, pid)
        chk = QCheckBox(label)
        chk.setChecked(pid in active_provs)
        chk.setCursor(Qt.CursorShape.PointingHandCursor)
        chk.toggled.connect(lambda checked, p=pid: win.on_metadata_provider_toggled(p, checked))
        prov_layout.addWidget(chk)
        win.lookup_provider_checks[pid] = chk

    _register_row(
        win, card_lookup, "automation", l_lookup,
        tr("settings.lbl_lookup_providers"),
        tr("settings.desc_lookup_providers"),
        prov_widget,
    )

    win.google_books_key_edit = QLineEdit(str(win.app_settings.get("google_books_api_key", "")))
    win.google_books_key_edit.setPlaceholderText(tr("settings.ph_google_books_key"))
    win.google_books_key_edit.setEchoMode(QLineEdit.EchoMode.Password)
    win.google_books_key_edit.setMinimumWidth(260)
    win.google_books_key_edit.textChanged.connect(win.on_google_books_key_changed)
    _register_row(
        win, card_lookup, "automation", l_lookup,
        tr("settings.lbl_google_books_key"),
        tr("settings.desc_google_books_key"),
        win.google_books_key_edit,
        cond=lambda: "googlebooks" in _active_metadata_providers(win),
    )

    opds_cond = lambda: "opds" in _active_metadata_providers(win)  # noqa: E731

    win.opds_url_edit = QLineEdit(str(win.app_settings.get("opds_url", "")))
    win.opds_url_edit.setPlaceholderText(tr("settings.ph_opds_url"))
    win.opds_url_edit.setMinimumWidth(280)
    win.opds_url_edit.textChanged.connect(lambda v: win.on_opds_field_changed("opds_url", v))
    _register_row(
        win, card_lookup, "automation", l_lookup,
        tr("settings.lbl_opds_url"),
        tr("settings.desc_opds_url"),
        win.opds_url_edit,
        cond=opds_cond,
    )

    opds_auth_widget = QWidget()
    opds_auth_layout = QHBoxLayout(opds_auth_widget)
    opds_auth_layout.setContentsMargins(0, 0, 0, 0)
    opds_auth_layout.setSpacing(8)

    win.opds_user_edit = QLineEdit(str(win.app_settings.get("opds_username", "")))
    win.opds_user_edit.setPlaceholderText(tr("settings.ph_opds_user"))
    win.opds_user_edit.setFixedWidth(160)
    win.opds_user_edit.textChanged.connect(lambda v: win.on_opds_field_changed("opds_username", v))
    opds_auth_layout.addWidget(win.opds_user_edit)

    win.opds_pass_edit = QLineEdit(str(win.app_settings.get("opds_password", "")))
    win.opds_pass_edit.setPlaceholderText(tr("settings.ph_opds_pass"))
    win.opds_pass_edit.setEchoMode(QLineEdit.EchoMode.Password)
    win.opds_pass_edit.setFixedWidth(160)
    win.opds_pass_edit.textChanged.connect(lambda v: win.on_opds_field_changed("opds_password", v))
    opds_auth_layout.addWidget(win.opds_pass_edit)

    _register_row(
        win, card_lookup, "automation", l_lookup,
        tr("settings.lbl_opds_auth"),
        tr("settings.desc_opds_auth"),
        opds_auth_widget,
        cond=opds_cond,
    )

    if not is_secure_password_storage_available():
        lbl_lookup_kr_warn = QLabel(tr("settings.lookup_keyring_warning"))
        lbl_lookup_kr_warn.setObjectName("RowDesc")
        lbl_lookup_kr_warn.setWordWrap(True)
        lbl_lookup_kr_warn.setProperty("status", "warn")
        l_lookup.addWidget(lbl_lookup_kr_warn)

    s_layout.addWidget(card_lookup)


def _build_library_toggle_section(win, s_layout):
    title = tr("library.sec_settings")
    card_lib, l_lib = create_section_card(title)
    _register_card(win, card_lib, "library", title)

    win.library_enabled_selector = PillSelector(
        [(tr("settings.opt_off"), "false"), (tr("settings.opt_on"), "true")],
        default=str(win.app_settings.get("library_enabled", "false")),
        callback=win.on_library_enabled_changed,
    )
    _register_row(
        win, card_lib, "library", l_lib,
        tr("library.lbl_enable"),
        tr("library.desc_enable"),
        win.library_enabled_selector,
    )

    lib_cond = lambda: _is_true(win, "library_enabled", "false")  # noqa: E731

    lib_out_widget = QWidget()
    lib_out_layout = QHBoxLayout(lib_out_widget)
    lib_out_layout.setContentsMargins(0, 0, 0, 0)
    lib_out_layout.setSpacing(8)

    lib_out_path = str(win.app_settings.get("library_output_dir") or "").strip() or get_default_library_output_dir()
    win.lbl_library_output_dir = QLabel(lib_out_path)
    win.lbl_library_output_dir.setObjectName("RowDesc")
    win.lbl_library_output_dir.setProperty("mono", True)
    lib_out_layout.addWidget(win.lbl_library_output_dir)

    win.btn_choose_library_output_dir = QPushButton(tr("settings.btn_choose_dir"))
    win.btn_choose_library_output_dir.setCursor(Qt.CursorShape.PointingHandCursor)
    win.btn_choose_library_output_dir.clicked.connect(win.choose_library_output_dir)
    lib_out_layout.addWidget(win.btn_choose_library_output_dir)

    _register_row(
        win, card_lib, "library", l_lib,
        tr("library.lbl_output_dir"),
        tr("library.desc_output_dir"),
        lib_out_widget,
        cond=lib_cond,
    )

    ustate_widget = QWidget()
    ustate_layout = QHBoxLayout(ustate_widget)
    ustate_layout.setContentsMargins(0, 0, 0, 0)
    ustate_layout.setSpacing(8)

    default_ustate = os.path.join(getattr(win, "base_dir", "."), "user_state.db")
    cur_ustate = str(win.app_settings.get("user_state_db_path") or "").strip() or default_ustate
    win.lbl_user_state_db_path = QLabel(cur_ustate)
    win.lbl_user_state_db_path.setObjectName("RowDesc")
    win.lbl_user_state_db_path.setProperty("mono", True)
    ustate_layout.addWidget(win.lbl_user_state_db_path)

    win.btn_choose_user_state_db = QPushButton(tr("library.btn_choose_db"))
    win.btn_choose_user_state_db.setCursor(Qt.CursorShape.PointingHandCursor)
    win.btn_choose_user_state_db.clicked.connect(win.choose_user_state_db_clicked)
    ustate_layout.addWidget(win.btn_choose_user_state_db)

    win.btn_default_user_state_db = QPushButton(tr("library.btn_default_db"))
    win.btn_default_user_state_db.setCursor(Qt.CursorShape.PointingHandCursor)
    win.btn_default_user_state_db.clicked.connect(win.reset_user_state_db_default_clicked)
    ustate_layout.addWidget(win.btn_default_user_state_db)

    _register_row(
        win, card_lib, "library", l_lib,
        tr("library.lbl_user_state_db"),
        tr("library.desc_user_state_db"),
        ustate_widget,
        cond=lib_cond,
    )

    backup_widget = QWidget()
    backup_layout = QHBoxLayout(backup_widget)
    backup_layout.setContentsMargins(0, 0, 0, 0)
    backup_layout.setSpacing(8)

    win.btn_user_state_export_json = QPushButton(tr("library.btn_export_json"))
    win.btn_user_state_export_json.setCursor(Qt.CursorShape.PointingHandCursor)
    win.btn_user_state_export_json.clicked.connect(win.export_user_state_json_clicked)
    backup_layout.addWidget(win.btn_user_state_export_json)

    win.btn_user_state_import_json = QPushButton(tr("library.btn_import_json"))
    win.btn_user_state_import_json.setCursor(Qt.CursorShape.PointingHandCursor)
    win.btn_user_state_import_json.clicked.connect(win.import_user_state_json_clicked)
    backup_layout.addWidget(win.btn_user_state_import_json)

    win.btn_user_state_export_csv = QPushButton(tr("library.btn_export_csv"))
    win.btn_user_state_export_csv.setCursor(Qt.CursorShape.PointingHandCursor)
    win.btn_user_state_export_csv.clicked.connect(win.export_user_state_csv_clicked)
    backup_layout.addWidget(win.btn_user_state_export_csv)

    _register_row(
        win, card_lib, "library", l_lib,
        tr("library.lbl_user_state_backup"),
        tr("library.desc_user_state_backup"),
        backup_widget,
        cond=lib_cond,
    )

    win.btn_manage_shelves = QPushButton(tr("library.btn_manage_shelves"))
    win.btn_manage_shelves.setObjectName("SecondaryButton")
    win.btn_manage_shelves.setProperty("variant", "secondary")
    win.btn_manage_shelves.setCursor(Qt.CursorShape.PointingHandCursor)
    win.btn_manage_shelves.clicked.connect(win.manage_shelves_clicked)
    _register_row(
        win, card_lib, "library", l_lib,
        tr("library.lbl_shelves_manage"),
        tr("library.desc_shelves_manage"),
        win.btn_manage_shelves,
        cond=lib_cond,
    )
    s_layout.addWidget(card_lib)


def _build_ai_section(win, s_layout):
    from core.ai import DEFAULT_IMAGE_URLS, DEFAULT_LLM_URLS

    ai_on = lambda: _is_true(win, "ai_enabled", "false")  # noqa: E731
    cur_llm_prov = lambda: str(win.app_settings.get("ai_llm_provider", "ollama") or "ollama").strip().lower()  # noqa: E731
    cur_img_prov = lambda: str(win.app_settings.get("ai_image_provider", "comfyui") or "comfyui").strip().lower()  # noqa: E731

    # 1. Общие настройки AI
    title_gen = tr("settings.sec_ai_general")
    card_gen, l_gen = create_section_card(title_gen)
    _register_card(win, card_gen, "ai", title_gen)

    win.ai_enabled_selector = PillSelector(
        [(tr("settings.opt_off"), "false"), (tr("settings.opt_on"), "true")],
        default=str(win.app_settings.get("ai_enabled", "false")),
        callback=lambda v: win.on_ai_setting_changed("ai_enabled", v),
    )
    _register_row(
        win, card_gen, "ai", l_gen,
        tr("settings.lbl_ai_enabled"),
        tr("settings.desc_ai_enabled"),
        win.ai_enabled_selector,
    )

    win.ai_allow_local_selector = PillSelector(
        [(tr("settings.opt_on"), "true"), (tr("settings.opt_off"), "false")],
        default=str(win.app_settings.get("ai_allow_local_endpoints", "true")),
        callback=lambda v: win.on_ai_setting_changed("ai_allow_local_endpoints", v),
    )
    _register_row(
        win, card_gen, "ai", l_gen,
        tr("settings.lbl_ai_allow_local"),
        tr("settings.desc_ai_allow_local"),
        win.ai_allow_local_selector,
        cond=ai_on,
    )

    cache_widget = QWidget()
    cache_lay = QHBoxLayout(cache_widget)
    cache_lay.setContentsMargins(0, 0, 0, 0)
    cache_lay.setSpacing(8)
    win.lbl_ai_cache_stats = QLabel(tr("settings.ai_cache_stats", count=0, size="0 B"))
    win.lbl_ai_cache_stats.setObjectName("RowDesc")
    cache_lay.addWidget(win.lbl_ai_cache_stats)
    win.btn_ai_clear_cache = QPushButton(tr("settings.btn_ai_clear_cache"))
    win.btn_ai_clear_cache.setCursor(Qt.CursorShape.PointingHandCursor)
    win.btn_ai_clear_cache.clicked.connect(win.clear_ai_cache_clicked)
    cache_lay.addWidget(win.btn_ai_clear_cache)
    _register_row(
        win, card_gen, "ai", l_gen,
        tr("settings.lbl_ai_cache"),
        tr("settings.desc_ai_cache"),
        cache_widget,
        cond=ai_on,
    )
    s_layout.addWidget(card_gen)

    # 2. Языковая модель (LLM)
    title_llm = tr("settings.sec_ai_llm")
    card_llm, l_llm = create_section_card(title_llm)
    _register_card(win, card_llm, "ai", title_llm)

    win.ai_llm_provider_combo = FormatComboBox()
    win.ai_llm_provider_combo.setMinimumWidth(240)
    for lbl_k, val in (
        ("settings.opt_ai_llm_ollama", "ollama"),
        ("settings.opt_ai_llm_openai_compat", "openai_compat"),
        ("settings.opt_ai_llm_openai", "openai"),
        ("settings.opt_ai_llm_openrouter", "openrouter"),
        ("settings.opt_ai_llm_gemini", "gemini"),
    ):
        win.ai_llm_provider_combo.addItem(tr(lbl_k), val)
    llm_idx = win.ai_llm_provider_combo.findData(cur_llm_prov())
    win.ai_llm_provider_combo.setCurrentIndex(llm_idx if llm_idx >= 0 else 0)
    win.ai_llm_provider_combo.currentIndexChanged.connect(
        lambda idx: win.on_ai_setting_changed("ai_llm_provider", win.ai_llm_provider_combo.itemData(idx))
        if idx >= 0 and win.ai_llm_provider_combo.itemData(idx)
        else None
    )
    _register_row(
        win, card_llm, "ai", l_llm,
        tr("settings.lbl_ai_llm_provider"),
        tr("settings.desc_ai_llm_provider"),
        win.ai_llm_provider_combo,
        cond=ai_on,
    )

    win.ai_llm_url_edit = QLineEdit(str(win.app_settings.get("ai_llm_base_url", DEFAULT_LLM_URLS["ollama"])))
    win.ai_llm_url_edit.setPlaceholderText(DEFAULT_LLM_URLS["ollama"])
    win.ai_llm_url_edit.setMinimumWidth(260)
    win.ai_llm_url_edit.textChanged.connect(lambda v: win.on_ai_setting_changed("ai_llm_base_url", v))
    _register_row(
        win, card_llm, "ai", l_llm,
        tr("settings.lbl_ai_llm_url"),
        tr("settings.desc_ai_llm_url"),
        win.ai_llm_url_edit,
        cond=ai_on,
    )

    win.ai_llm_model_edit = QLineEdit(str(win.app_settings.get("ai_llm_model", "")))
    win.ai_llm_model_edit.setPlaceholderText(tr("settings.ph_ai_llm_model"))
    win.ai_llm_model_edit.setMinimumWidth(240)
    win.ai_llm_model_edit.textChanged.connect(lambda v: win.on_ai_setting_changed("ai_llm_model", v))
    _register_row(
        win, card_llm, "ai", l_llm,
        tr("settings.lbl_ai_llm_model"),
        tr("settings.desc_ai_llm_model"),
        win.ai_llm_model_edit,
        cond=ai_on,
    )

    win.ai_llm_num_ctx_selector = PillSelector(
        [
            (tr("settings.opt_auto"), "auto"),
            ("2048", "2048"),
            ("4096", "4096"),
            ("8192", "8192"),
        ],
        default=str(win.app_settings.get("ai_llm_num_ctx", "auto") or "auto"),
        callback=lambda v: win.on_ai_setting_changed("ai_llm_num_ctx", v),
    )
    _register_row(
        win, card_llm, "ai", l_llm,
        tr("settings.lbl_ai_llm_num_ctx"),
        tr("settings.desc_ai_llm_num_ctx"),
        win.ai_llm_num_ctx_selector,
        cond=lambda: ai_on() and cur_llm_prov() == "ollama",
    )

    win.ai_llm_key_edit = QLineEdit(str(win.app_settings.get("ai_llm_api_key", "")))
    win.ai_llm_key_edit.setPlaceholderText(tr("settings.ph_ai_api_key"))
    win.ai_llm_key_edit.setEchoMode(QLineEdit.EchoMode.Password)
    win.ai_llm_key_edit.setMinimumWidth(240)
    win.ai_llm_key_edit.textChanged.connect(lambda v: win.on_ai_setting_changed("ai_llm_api_key", v))
    _register_row(
        win, card_llm, "ai", l_llm,
        tr("settings.lbl_ai_llm_key"),
        tr("settings.desc_ai_llm_key"),
        win.ai_llm_key_edit,
        cond=lambda: ai_on() and cur_llm_prov() != "ollama",
    )

    win.btn_ai_test_llm = QPushButton(tr("settings.btn_ai_test"))
    win.btn_ai_test_llm.setObjectName("SecondaryButton")
    win.btn_ai_test_llm.setProperty("variant", "secondary")
    win.btn_ai_test_llm.setCursor(Qt.CursorShape.PointingHandCursor)
    win.btn_ai_test_llm.clicked.connect(win.test_ai_llm_connection_clicked)
    _register_row(
        win, card_llm, "ai", l_llm,
        tr("settings.lbl_ai_llm_test"),
        tr("settings.desc_ai_llm_test"),
        win.btn_ai_test_llm,
        cond=ai_on,
    )
    s_layout.addWidget(card_llm)

    # 3. Генерация изображений (Cover Studio AI)
    title_img = tr("settings.sec_ai_image")
    card_img_ai, l_img_ai = create_section_card(title_img)
    _register_card(win, card_img_ai, "ai", title_img)

    win.ai_image_provider_combo = FormatComboBox()
    win.ai_image_provider_combo.setMinimumWidth(240)
    for lbl_k, val in (
        ("settings.opt_ai_img_comfyui", "comfyui"),
        ("settings.opt_ai_img_flux", "comfyui_flux"),
        ("settings.opt_ai_img_a1111", "a1111"),
        ("settings.opt_ai_img_forge", "forge"),
        ("settings.opt_ai_img_openai", "openai_images"),
    ):
        win.ai_image_provider_combo.addItem(tr(lbl_k), val)
    img_idx = win.ai_image_provider_combo.findData(cur_img_prov())
    win.ai_image_provider_combo.setCurrentIndex(img_idx if img_idx >= 0 else 0)
    win.ai_image_provider_combo.currentIndexChanged.connect(
        lambda idx: win.on_ai_setting_changed("ai_image_provider", win.ai_image_provider_combo.itemData(idx))
        if idx >= 0 and win.ai_image_provider_combo.itemData(idx)
        else None
    )
    _register_row(
        win, card_img_ai, "ai", l_img_ai,
        tr("settings.lbl_ai_image_provider"),
        tr("settings.desc_ai_image_provider"),
        win.ai_image_provider_combo,
        cond=ai_on,
    )

    win.ai_image_url_edit = QLineEdit(str(win.app_settings.get("ai_image_base_url", DEFAULT_IMAGE_URLS["comfyui"])))
    win.ai_image_url_edit.setPlaceholderText(DEFAULT_IMAGE_URLS["comfyui"])
    win.ai_image_url_edit.setMinimumWidth(260)
    win.ai_image_url_edit.textChanged.connect(lambda v: win.on_ai_setting_changed("ai_image_base_url", v))
    _register_row(
        win, card_img_ai, "ai", l_img_ai,
        tr("settings.lbl_ai_image_url"),
        tr("settings.desc_ai_image_url"),
        win.ai_image_url_edit,
        cond=ai_on,
    )

    win.ai_image_model_edit = QLineEdit(str(win.app_settings.get("ai_image_model", "")))
    win.ai_image_model_edit.setPlaceholderText(tr("settings.ph_ai_image_model"))
    win.ai_image_model_edit.setMinimumWidth(240)
    win.ai_image_model_edit.textChanged.connect(lambda v: win.on_ai_setting_changed("ai_image_model", v))
    _register_row(
        win, card_img_ai, "ai", l_img_ai,
        tr("settings.lbl_ai_image_model"),
        tr("settings.desc_ai_image_model"),
        win.ai_image_model_edit,
        cond=ai_on,
    )

    win.ai_image_key_edit = QLineEdit(str(win.app_settings.get("ai_image_api_key", "")))
    win.ai_image_key_edit.setPlaceholderText(tr("settings.ph_ai_api_key"))
    win.ai_image_key_edit.setEchoMode(QLineEdit.EchoMode.Password)
    win.ai_image_key_edit.setMinimumWidth(240)
    win.ai_image_key_edit.textChanged.connect(lambda v: win.on_ai_setting_changed("ai_image_api_key", v))
    _register_row(
        win, card_img_ai, "ai", l_img_ai,
        tr("settings.lbl_ai_image_key"),
        tr("settings.desc_ai_image_key"),
        win.ai_image_key_edit,
        cond=lambda: ai_on() and cur_img_prov() == "openai_images",
    )

    win.btn_ai_test_image = QPushButton(tr("settings.btn_ai_test"))
    win.btn_ai_test_image.setObjectName("SecondaryButton")
    win.btn_ai_test_image.setProperty("variant", "secondary")
    win.btn_ai_test_image.setCursor(Qt.CursorShape.PointingHandCursor)
    win.btn_ai_test_image.clicked.connect(win.test_ai_image_connection_clicked)
    _register_row(
        win, card_img_ai, "ai", l_img_ai,
        tr("settings.lbl_ai_image_test"),
        tr("settings.desc_ai_image_test"),
        win.btn_ai_test_image,
        cond=ai_on,
    )
    s_layout.addWidget(card_img_ai)

    # 4. Озвучка в аудиокнигу (TTS -> M4B)
    from core.ai import DEFAULT_TTS_URLS, OPENAI_COMPAT_TTS_ENGINES, TTS_BITRATES

    cur_tts_eng = lambda: str(win.app_settings.get("ai_tts_engine", "kokoro") or "kokoro").strip().lower()  # noqa: E731
    title_tts = tr("settings.sec_ai_tts")
    card_tts, l_tts = create_section_card(title_tts)
    _register_card(win, card_tts, "ai", title_tts)

    win.ai_tts_engine_combo = FormatComboBox()
    win.ai_tts_engine_combo.setMinimumWidth(260)
    for lbl_k, val in (
        ("settings.opt_ai_tts_kokoro", "kokoro"),
        ("settings.opt_ai_tts_qwen3", "qwen3_tts"),
        ("settings.opt_ai_tts_f5", "f5_tts"),
        ("settings.opt_ai_tts_chatterbox", "chatterbox"),
        ("settings.opt_ai_tts_xtts_v2", "xtts_v2"),
        ("settings.opt_ai_tts_piper", "piper"),
        ("settings.opt_ai_tts_silero", "silero"),
        ("settings.opt_ai_tts_edge", "edge_tts"),
        ("settings.opt_ai_tts_system", "system"),
    ):
        win.ai_tts_engine_combo.addItem(tr(lbl_k), val)
    tts_idx = win.ai_tts_engine_combo.findData(cur_tts_eng())
    win.ai_tts_engine_combo.setCurrentIndex(tts_idx if tts_idx >= 0 else 0)
    win.ai_tts_engine_combo.currentIndexChanged.connect(
        lambda idx: win.on_ai_setting_changed("ai_tts_engine", win.ai_tts_engine_combo.itemData(idx))
        if idx >= 0 and win.ai_tts_engine_combo.itemData(idx)
        else None
    )
    _register_row(
        win, card_tts, "ai", l_tts,
        tr("settings.lbl_ai_tts_engine"),
        tr("settings.desc_ai_tts_engine"),
        win.ai_tts_engine_combo,
        cond=ai_on,
    )

    win.ai_tts_url_edit = QLineEdit(str(win.app_settings.get("ai_tts_base_url", DEFAULT_TTS_URLS["kokoro"])))
    win.ai_tts_url_edit.setPlaceholderText(DEFAULT_TTS_URLS.get(cur_tts_eng(), DEFAULT_TTS_URLS["kokoro"]))
    win.ai_tts_url_edit.setMinimumWidth(260)
    win.ai_tts_url_edit.textChanged.connect(lambda v: win.on_ai_setting_changed("ai_tts_base_url", v))
    _register_row(
        win, card_tts, "ai", l_tts,
        tr("settings.lbl_ai_tts_url"),
        tr("settings.desc_ai_tts_url"),
        win.ai_tts_url_edit,
        cond=lambda: ai_on() and cur_tts_eng() in (*OPENAI_COMPAT_TTS_ENGINES, "silero"),
    )

    tts_voice_widget = QWidget()
    tts_voice_lay = QHBoxLayout(tts_voice_widget)
    tts_voice_lay.setContentsMargins(0, 0, 0, 0)
    tts_voice_lay.setSpacing(8)
    win.ai_tts_voice_edit = QLineEdit(str(win.app_settings.get("ai_tts_voice", "")))
    win.ai_tts_voice_edit.setPlaceholderText(tr("settings.ph_ai_tts_voice"))
    win.ai_tts_voice_edit.setMinimumWidth(190)
    win.ai_tts_voice_edit.textChanged.connect(lambda v: win.on_ai_setting_changed("ai_tts_voice", v))
    tts_voice_lay.addWidget(win.ai_tts_voice_edit, 1)
    win.btn_ai_tts_fetch_voices = QPushButton(tr("settings.btn_ai_tts_fetch_voices"))
    win.btn_ai_tts_fetch_voices.setObjectName("SecondaryButton")
    win.btn_ai_tts_fetch_voices.setProperty("variant", "secondary")
    win.btn_ai_tts_fetch_voices.setCursor(Qt.CursorShape.PointingHandCursor)
    win.btn_ai_tts_fetch_voices.clicked.connect(win.fetch_ai_tts_voices_clicked)
    tts_voice_lay.addWidget(win.btn_ai_tts_fetch_voices)
    _register_row(
        win, card_tts, "ai", l_tts,
        tr("settings.lbl_ai_tts_voice"),
        tr("settings.desc_ai_tts_voice"),
        tts_voice_widget,
        cond=ai_on,
    )

    tts_clone_widget = QWidget()
    tts_clone_lay = QHBoxLayout(tts_clone_widget)
    tts_clone_lay.setContentsMargins(0, 0, 0, 0)
    tts_clone_lay.setSpacing(8)
    cur_prof = str(win.app_settings.get("ai_tts_voice_profile") or "").strip()
    win.lbl_ai_tts_voice_profile = QLabel(
        tr("settings.ai_tts_profile_active", slug=cur_prof) if cur_prof else tr("settings.ai_tts_profile_none")
    )
    win.lbl_ai_tts_voice_profile.setObjectName("RowDesc")
    tts_clone_lay.addWidget(win.lbl_ai_tts_voice_profile, 1)
    win.btn_ai_tts_voice_profiles = QPushButton(tr("settings.btn_ai_tts_voice_profiles"))
    win.btn_ai_tts_voice_profiles.setObjectName("SecondaryButton")
    win.btn_ai_tts_voice_profiles.setProperty("variant", "secondary")
    win.btn_ai_tts_voice_profiles.setCursor(Qt.CursorShape.PointingHandCursor)
    win.btn_ai_tts_voice_profiles.clicked.connect(win.manage_ai_tts_voice_profiles_clicked)
    tts_clone_lay.addWidget(win.btn_ai_tts_voice_profiles)
    _register_row(
        win, card_tts, "ai", l_tts,
        tr("settings.lbl_ai_tts_voice_profile"),
        tr("settings.desc_ai_tts_voice_profile"),
        tts_clone_widget,
        cond=lambda: ai_on() and cur_tts_eng() in ("qwen3_tts", "f5_tts", "chatterbox", "xtts_v2"),
    )

    win.ai_tts_instruct_edit = QLineEdit(str(win.app_settings.get("ai_tts_instruct", "")))
    win.ai_tts_instruct_edit.setPlaceholderText(tr("settings.ph_ai_tts_instruct"))
    win.ai_tts_instruct_edit.setMinimumWidth(260)
    win.ai_tts_instruct_edit.textChanged.connect(lambda v: win.on_ai_setting_changed("ai_tts_instruct", v))
    _register_row(
        win, card_tts, "ai", l_tts,
        tr("settings.lbl_ai_tts_instruct"),
        tr("settings.desc_ai_tts_instruct"),
        win.ai_tts_instruct_edit,
        cond=lambda: ai_on() and cur_tts_eng() == "qwen3_tts",
    )

    cb_params_widget = QWidget()
    cb_params_lay = QHBoxLayout(cb_params_widget)
    cb_params_lay.setContentsMargins(0, 0, 0, 0)
    cb_params_lay.setSpacing(8)
    cb_params_lay.addWidget(QLabel(tr("settings.lbl_ai_tts_exaggeration")))
    win.ai_tts_exag_edit = QLineEdit(str(win.app_settings.get("ai_tts_exaggeration", "0.5")))
    win.ai_tts_exag_edit.setFixedWidth(64)
    win.ai_tts_exag_edit.setAlignment(Qt.AlignmentFlag.AlignCenter)
    win.ai_tts_exag_edit.textEdited.connect(lambda v: win.on_ai_setting_changed("ai_tts_exaggeration", v))
    cb_params_lay.addWidget(win.ai_tts_exag_edit)
    cb_params_lay.addWidget(QLabel(tr("settings.lbl_ai_tts_cfg_weight")))
    win.ai_tts_cfg_edit = QLineEdit(str(win.app_settings.get("ai_tts_cfg_weight", "0.5")))
    win.ai_tts_cfg_edit.setFixedWidth(64)
    win.ai_tts_cfg_edit.setAlignment(Qt.AlignmentFlag.AlignCenter)
    win.ai_tts_cfg_edit.textEdited.connect(lambda v: win.on_ai_setting_changed("ai_tts_cfg_weight", v))
    cb_params_lay.addWidget(win.ai_tts_cfg_edit)
    _register_row(
        win, card_tts, "ai", l_tts,
        tr("settings.lbl_ai_tts_chatterbox_params"),
        tr("settings.desc_ai_tts_chatterbox_params"),
        cb_params_widget,
        cond=lambda: ai_on() and cur_tts_eng() == "chatterbox",
    )

    win.ai_tts_model_edit = QLineEdit(str(win.app_settings.get("ai_tts_model", "")))
    win.ai_tts_model_edit.setPlaceholderText(tr("settings.ph_ai_tts_model"))
    win.ai_tts_model_edit.setMinimumWidth(240)
    win.ai_tts_model_edit.textChanged.connect(lambda v: win.on_ai_setting_changed("ai_tts_model", v))
    _register_row(
        win, card_tts, "ai", l_tts,
        tr("settings.lbl_ai_tts_model"),
        tr("settings.desc_ai_tts_model"),
        win.ai_tts_model_edit,
        cond=lambda: ai_on() and cur_tts_eng() in (*OPENAI_COMPAT_TTS_ENGINES, "piper"),
    )

    win.ai_tts_bitrate_selector = PillSelector(
        [(b, b) for b in TTS_BITRATES],
        default=str(win.app_settings.get("ai_tts_bitrate", "64k")),
        callback=lambda v: win.on_ai_setting_changed("ai_tts_bitrate", v),
    )
    _register_row(
        win, card_tts, "ai", l_tts,
        tr("settings.lbl_ai_tts_bitrate"),
        tr("settings.desc_ai_tts_bitrate"),
        win.ai_tts_bitrate_selector,
        cond=ai_on,
    )

    win.ai_tts_norm_ru_selector = PillSelector(
        [(tr("settings.opt_on"), "true"), (tr("settings.opt_off"), "false")],
        default=str(win.app_settings.get("ai_tts_normalize_ru", "true")),
        callback=lambda v: win.on_ai_setting_changed("ai_tts_normalize_ru", v),
    )
    _register_row(
        win, card_tts, "ai", l_tts,
        tr("settings.lbl_ai_tts_normalize_ru"),
        tr("settings.desc_ai_tts_normalize_ru"),
        win.ai_tts_norm_ru_selector,
        cond=ai_on,
    )

    win.ai_tts_ruaccent_selector = PillSelector(
        [(tr("settings.opt_off"), "false"), (tr("settings.opt_on"), "true")],
        default=str(win.app_settings.get("ai_tts_ruaccent", "false")),
        callback=lambda v: win.on_ai_setting_changed("ai_tts_ruaccent", v),
    )
    _register_row(
        win, card_tts, "ai", l_tts,
        tr("settings.lbl_ai_tts_ruaccent"),
        tr("settings.desc_ai_tts_ruaccent"),
        win.ai_tts_ruaccent_selector,
        cond=lambda: ai_on() and _is_true(win, "ai_tts_normalize_ru", "true"),
    )

    win.ai_tts_loudnorm_selector = PillSelector(
        [(tr("settings.opt_on"), "true"), (tr("settings.opt_off"), "false")],
        default=str(win.app_settings.get("ai_tts_loudnorm", "true")),
        callback=lambda v: win.on_ai_setting_changed("ai_tts_loudnorm", v),
    )
    _register_row(
        win, card_tts, "ai", l_tts,
        tr("settings.lbl_ai_tts_loudnorm"),
        tr("settings.desc_ai_tts_loudnorm"),
        win.ai_tts_loudnorm_selector,
        cond=ai_on,
    )

    win.ai_tts_resume_selector = PillSelector(
        [(tr("settings.opt_on"), "true"), (tr("settings.opt_off"), "false")],
        default=str(win.app_settings.get("ai_tts_resume_enabled", "true")),
        callback=lambda v: win.on_ai_setting_changed("ai_tts_resume_enabled", v),
    )
    _register_row(
        win, card_tts, "ai", l_tts,
        tr("settings.lbl_ai_tts_resume"),
        tr("settings.desc_ai_tts_resume"),
        win.ai_tts_resume_selector,
        cond=ai_on,
    )

    win.btn_ai_tts_setup = QPushButton(tr("settings.btn_ai_tts_setup"))
    win.btn_ai_tts_setup.setObjectName("SecondaryButton")
    win.btn_ai_tts_setup.setProperty("variant", "secondary")
    win.btn_ai_tts_setup.setCursor(Qt.CursorShape.PointingHandCursor)
    win.btn_ai_tts_setup.clicked.connect(win.open_ai_tts_setup_clicked)
    _register_row(
        win, card_tts, "ai", l_tts,
        tr("settings.lbl_ai_tts_setup"),
        tr("settings.desc_ai_tts_setup"),
        win.btn_ai_tts_setup,
        cond=ai_on,
    )

    win.btn_ai_test_tts = QPushButton(tr("settings.btn_ai_test"))
    win.btn_ai_test_tts.setObjectName("SecondaryButton")
    win.btn_ai_test_tts.setProperty("variant", "secondary")
    win.btn_ai_test_tts.setCursor(Qt.CursorShape.PointingHandCursor)
    win.btn_ai_test_tts.clicked.connect(win.test_ai_tts_connection_clicked)
    _register_row(
        win, card_tts, "ai", l_tts,
        tr("settings.lbl_ai_tts_test"),
        tr("settings.desc_ai_tts_test"),
        win.btn_ai_test_tts,
        cond=ai_on,
    )
    s_layout.addWidget(card_tts)

    if hasattr(win, "refresh_ai_cache_stats_label"):
        win.refresh_ai_cache_stats_label()


def build_settings_page(win, parent):
    win._settings_cards = []
    win._settings_rows = []
    win._settings_sub_conditions = []
    if not getattr(win, "_settings_active_category", None):
        win._settings_active_category = "general"

    root_layout = QHBoxLayout(parent)
    root_layout.setContentsMargins(0, 0, 0, 0)
    root_layout.setSpacing(16)

    # Левая боковая панель категорий + живой поиск
    sidebar = QFrame()
    sidebar.setObjectName("SectionCard")
    sidebar.setFixedWidth(232)
    sb_layout = QVBoxLayout(sidebar)
    sb_layout.setContentsMargins(12, 14, 12, 14)
    sb_layout.setSpacing(6)

    win.settings_search_edit = QLineEdit()
    win.settings_search_edit.setPlaceholderText(tr("settings.ph_search"))
    win.settings_search_edit.setClearButtonEnabled(True)
    if isinstance(win, QObject):
        win.settings_search_edit.installEventFilter(win)
    win.settings_search_edit.textChanged.connect(
        lambda text: win.on_settings_search_changed(text)
        if hasattr(win, "on_settings_search_changed")
        else apply_settings_filter_and_visibility(win, reset_scroll=True)
    )
    sb_layout.addWidget(win.settings_search_edit)
    sb_layout.addSpacing(6)

    win.settings_cat_buttons = {}
    for cat_key, i18n_key in SETTINGS_CATEGORIES:
        btn = NavTabButton(tr(i18n_key))
        btn.setProperty("nav", True)
        btn.setProperty("sidebar", True)
        btn.setProperty("active", cat_key == win._settings_active_category)
        btn.setObjectName("NavPillActive" if cat_key == win._settings_active_category else "NavPill")
        btn.setCursor(Qt.CursorShape.PointingHandCursor)
        btn.clicked.connect(
            lambda checked=False, k=cat_key: win.select_settings_category(k)
            if hasattr(win, "select_settings_category")
            else _fallback_select_category(win, k)
        )
        sb_layout.addWidget(btn)
        win.settings_cat_buttons[cat_key] = btn

    sb_layout.addStretch(1)
    root_layout.addWidget(sidebar, 0)

    # Правая область содержимого
    scroll = QScrollArea()
    scroll.setWidgetResizable(True)
    win.settings_scroll = scroll

    scroll_content = QWidget()
    scroll_content.setObjectName("ScrollContent")
    scroll_content.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
    s_layout = QVBoxLayout(scroll_content)
    s_layout.setContentsMargins(0, 0, 8, 0)
    s_layout.setSpacing(16)

    win.lbl_settings_search_empty = QLabel(tr("settings.search_empty"))
    win.lbl_settings_search_empty.setObjectName("RowDesc")
    win.lbl_settings_search_empty.setAlignment(Qt.AlignmentFlag.AlignCenter)
    win.lbl_settings_search_empty.setContentsMargins(16, 40, 16, 40)
    win.lbl_settings_search_empty.setVisible(False)
    s_layout.addWidget(win.lbl_settings_search_empty)

    # Основные
    _build_appearance_section(win, s_layout)
    _build_presets_section(win, s_layout)
    _build_save_section(win, s_layout)

    # Профиль и формат
    _build_format_section(win, s_layout)
    _build_adv_convert_section(win, s_layout)

    # Текст и структура
    _build_typography_section(win, s_layout)
    _build_toc_structure_section(win, s_layout)
    _build_title_pagemap_section(win, s_layout)

    # Изображения и обложки
    _build_images_section(win, s_layout)

    # Доставка
    _build_device_sync_section(win, s_layout)
    _build_lan_server_section(win, s_layout)
    _build_email_section(win, s_layout)

    # Автоконвертация и поиск
    _build_watch_folder_section(win, s_layout)
    _build_metadata_lookup_section(win, s_layout)

    # Библиотека
    _build_library_toggle_section(win, s_layout)

    # AI и плагины
    _build_ai_section(win, s_layout)

    s_layout.addStretch()
    scroll.setWidget(scroll_content)
    root_layout.addWidget(scroll, 1)

    apply_settings_filter_and_visibility(win, reset_scroll=False)


def _fallback_select_category(win, cat_key):
    win._settings_active_category = cat_key
    if hasattr(win, "settings_search_edit") and win.settings_search_edit.text():
        win.settings_search_edit.blockSignals(True)
        win.settings_search_edit.clear()
        win.settings_search_edit.blockSignals(False)
    apply_settings_filter_and_visibility(win, reset_scroll=True)
