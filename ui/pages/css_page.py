"""Вкладка «Стили» в режиме Split View: визуальный редактор CSS слева + живой предпросмотр справа."""

import os

from PyQt6.QtCore import QRectF, Qt
from PyQt6.QtGui import QColor, QPainter, QPainterPath, QPen
from PyQt6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QScrollArea,
    QSplitter,
    QStyle,
    QStyleOptionButton,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from core.css_preview import BASE_FONT_SIZE_OPTIONS, VALID_FONT_EXTENSIONS
from core.i18n import get_align_options, get_note_bg_options, get_note_border_options, get_style_options, tr
from ui.pages.preview_page import build_preview_pane
from ui.theme import ColorPickerWidget, FontPreviewDelegate, create_section_card


class FontDropZone(QFrame):
    """Карточка drag-and-drop для установки пользовательских шрифтов с подсветкой при наведении."""

    def __init__(self, win, parent=None):
        super().__init__(parent)
        self._win = win
        self.setObjectName("FontDropZone")
        self.setProperty("dragActive", False)
        self.setAcceptDrops(True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)

    def _set_drag_active(self, active):
        if bool(self.property("dragActive")) != bool(active):
            self.setProperty("dragActive", bool(active))
            self.style().unpolish(self)
            self.style().polish(self)
            self.update()

    def _extract_font_paths(self, mime_data):
        if not mime_data or not mime_data.hasUrls():
            return []
        out = []
        for url in mime_data.urls():
            p = url.toLocalFile()
            if p and os.path.isfile(p) and p.lower().endswith(VALID_FONT_EXTENSIONS):
                out.append(p)
        return out

    def dragEnterEvent(self, event):
        if self._extract_font_paths(event.mimeData()):
            self._set_drag_active(True)
            event.acceptProposedAction()
        else:
            event.ignore()

    def dragLeaveEvent(self, event):
        self._set_drag_active(False)
        super().dragLeaveEvent(event)

    def dropEvent(self, event):
        self._set_drag_active(False)
        paths = self._extract_font_paths(event.mimeData())
        if paths:
            event.acceptProposedAction()
            self._win._install_font_files(paths)
        else:
            event.ignore()

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self._win.add_user_fonts_clicked()
            event.accept()
            return
        super().mousePressEvent(event)


def _col_header(text: str) -> QLabel:
    lbl = QLabel(text.rstrip(":"))
    lbl.setObjectName("RowDesc")
    return lbl


def _build_css_top_bar(win):
    top_bar = QHBoxLayout()
    top_bar.setContentsMargins(0, 0, 0, 0)
    top_bar.setSpacing(8)

    win.btn_reset_css = QPushButton(tr("styles.btn_reset"))
    win.btn_reset_css.setObjectName("SecondaryButton")
    win.btn_reset_css.setProperty("variant", "secondary")
    win.btn_reset_css.setCursor(Qt.CursorShape.PointingHandCursor)
    win.btn_reset_css.clicked.connect(lambda: win.reset_visual_css(show_alert=True))
    top_bar.addWidget(win.btn_reset_css)

    top_bar.addStretch(1)

    btn_save_css = QPushButton(tr("styles.btn_save"))
    btn_save_css.setObjectName("AccentButton")
    btn_save_css.setProperty("variant", "primary")
    btn_save_css.setCursor(Qt.CursorShape.PointingHandCursor)
    btn_save_css.clicked.connect(lambda: win.save_visual_css(show_alert=True))
    top_bar.addWidget(btn_save_css)
    return top_bar


def _build_fonts_section(win, available_fonts):
    c_fonts, l_fonts = create_section_card(tr("styles.sec_fonts"))
    l_fonts.setSpacing(10)

    g_fonts = QGridLayout()
    g_fonts.setContentsMargins(0, 0, 0, 0)
    g_fonts.setHorizontalSpacing(10)
    g_fonts.setVerticalSpacing(8)
    g_fonts.setColumnStretch(0, 1)
    g_fonts.setColumnStretch(1, 1)

    font_options = [(tr("styles.font_none"), "__none__")] + [(f, f) for f in available_fonts]
    default_para = "PT-Astra-Serif_Regular.ttf" if "PT-Astra-Serif_Regular.ttf" in available_fonts else "__none__"
    default_drop = "PomorskyUnicode.otf" if "PomorskyUnicode.otf" in available_fonts else "__none__"

    font_resolver = getattr(win, "resolve_font_preview_info", None)
    for attr, def_val in (
        ("font_para_cb", default_para),
        ("font_drop_cb", default_drop),
        ("font_title_cb", default_para),
        ("font_author_cb", default_para),
    ):
        cb = QComboBox()
        if callable(font_resolver):
            cb.setItemDelegate(FontPreviewDelegate(lambda key, _txt, fn=font_resolver: fn(key), parent=cb))
            cb.view().setMinimumWidth(290)
        win._populate_data_combo(cb, font_options, def_val)
        cb.currentIndexChanged.connect(win.on_style_param_changed)
        setattr(win, attr, cb)

    def _labeled_field(label_widget, field_widget):
        box = QVBoxLayout()
        box.setContentsMargins(0, 0, 0, 0)
        box.setSpacing(4)
        box.addWidget(label_widget)
        box.addWidget(field_widget)
        wrap = QWidget()
        wrap.setLayout(box)
        return wrap

    g_fonts.addWidget(_labeled_field(_col_header(tr("styles.lbl_font_para")), win.font_para_cb), 0, 0)
    g_fonts.addWidget(_labeled_field(_col_header(tr("styles.lbl_font_drop")), win.font_drop_cb), 0, 1)
    g_fonts.addWidget(_labeled_field(_col_header(tr("styles.lbl_font_title")), win.font_title_cb), 1, 0)
    g_fonts.addWidget(_labeled_field(_col_header(tr("styles.lbl_font_author")), win.font_author_cb), 1, 1)

    win.pdf_frame_cb = QComboBox()
    win._populate_data_combo(
        win.pdf_frame_cb,
        [(tr("styles.pdf_frame_off"), "0"), ("0.5pt", "0.5pt"), ("1pt", "1pt"), ("1px", "1px"), ("2px", "2px")],
        "0",
    )
    pdf_frame_tip = tr("styles.tooltip_pdf_frame")
    win.pdf_frame_cb.setToolTip(pdf_frame_tip)
    win.pdf_frame_cb.currentIndexChanged.connect(win.on_style_param_changed)
    lbl_pdf_frame = _col_header(tr("styles.lbl_pdf_frame"))
    lbl_pdf_frame.setToolTip(pdf_frame_tip)
    g_fonts.addWidget(_labeled_field(lbl_pdf_frame, win.pdf_frame_cb), 2, 0)

    base_fs_options = [
        (tr("styles.base_font_default"), "default")
    ] + [(sz, sz) for sz in BASE_FONT_SIZE_OPTIONS if sz != "default"]
    win.base_font_size_cb = QComboBox()
    win._populate_data_combo(win.base_font_size_cb, base_fs_options, "default")
    base_fs_tip = tr("styles.tooltip_base_font_size")
    win.base_font_size_cb.setToolTip(base_fs_tip)
    win.base_font_size_cb.currentIndexChanged.connect(win.on_style_param_changed)
    lbl_base_fs = _col_header(tr("styles.lbl_base_font_size"))
    lbl_base_fs.setToolTip(base_fs_tip)
    g_fonts.addWidget(_labeled_field(lbl_base_fs, win.base_font_size_cb), 2, 1)

    page_margin_presets = ["0", "5px", "10px", "15px", "20px", "-5pt", "-10pt", "-15pt"]
    page_margin_tip = tr("styles.tooltip_page_margins")
    pm_row = QHBoxLayout()
    pm_row.setContentsMargins(0, 0, 0, 0)
    pm_row.setSpacing(6)
    for attr, lbl_key, def_val in (
        ("page_margin_top_cb", "styles.lbl_page_margin_top", "10px"),
        ("page_margin_bottom_cb", "styles.lbl_page_margin_bottom", "5px"),
        ("page_margin_left_cb", "styles.lbl_page_margin_left", "10px"),
        ("page_margin_right_cb", "styles.lbl_page_margin_right", "10px"),
    ):
        cb = QComboBox()
        cb.setEditable(True)
        cb.addItems(page_margin_presets)
        cb.setCurrentText(def_val)
        cb.setToolTip(page_margin_tip)
        cb.currentTextChanged.connect(win.on_style_param_changed)
        setattr(win, attr, cb)
        lbl_side = QLabel(tr(lbl_key))
        lbl_side.setObjectName("RowDesc")
        lbl_side.setToolTip(page_margin_tip)
        pm_row.addWidget(lbl_side)
        pm_row.addWidget(cb, 1)
    pm_wrap = QWidget()
    pm_wrap.setLayout(pm_row)
    lbl_pm = _col_header(tr("styles.lbl_page_margins"))
    lbl_pm.setToolTip(page_margin_tip)
    g_fonts.addWidget(_labeled_field(lbl_pm, pm_wrap), 3, 0, 1, 2)

    l_fonts.addLayout(g_fonts)

    # Компактная полоса drag-and-drop шрифтов под сеткой
    win.font_drop_zone = FontDropZone(win)
    dz_layout = QHBoxLayout(win.font_drop_zone)
    dz_layout.setContentsMargins(12, 8, 12, 8)
    dz_layout.setSpacing(10)

    dz_text_col = QVBoxLayout()
    dz_text_col.setContentsMargins(0, 0, 0, 0)
    dz_text_col.setSpacing(1)
    lbl_dz_title = QLabel(tr("styles.drop_fonts_title"))
    lbl_dz_title.setObjectName("FontDropTitle")
    dz_text_col.addWidget(lbl_dz_title)

    win.lbl_fonts_drop_hint = QLabel(tr("styles.drop_fonts_hint", count=len(available_fonts)))
    win.lbl_fonts_drop_hint.setObjectName("FontDropHint")
    dz_text_col.addWidget(win.lbl_fonts_drop_hint)
    dz_layout.addLayout(dz_text_col, 1)

    win.btn_add_fonts = QPushButton(tr("styles.btn_add_fonts"))
    win.btn_add_fonts.setObjectName("SecondaryButton")
    win.btn_add_fonts.setProperty("variant", "secondary")
    win.btn_add_fonts.setCursor(Qt.CursorShape.PointingHandCursor)
    win.btn_add_fonts.clicked.connect(win.add_user_fonts_clicked)
    dz_layout.addWidget(win.btn_add_fonts)

    win.btn_open_fonts_dir = QPushButton(tr("styles.btn_open_fonts_dir"))
    win.btn_open_fonts_dir.setCursor(Qt.CursorShape.PointingHandCursor)
    win.btn_open_fonts_dir.clicked.connect(win.open_fonts_folder_clicked)
    dz_layout.addWidget(win.btn_open_fonts_dir)

    l_fonts.addWidget(win.font_drop_zone)
    return c_fonts


def _build_headings_section(win, colors_list, sizes_list, align_options, style_options):
    c_hdr, l_hdr = create_section_card(tr("styles.sec_headings"))
    g_hdr = QGridLayout()
    g_hdr.setHorizontalSpacing(8)
    g_hdr.setVerticalSpacing(8)
    g_hdr.setColumnStretch(0, 1)

    g_hdr.addWidget(_col_header(tr("styles.lbl_size")), 0, 1)
    g_hdr.addWidget(_col_header(tr("styles.lbl_color")), 0, 2)
    g_hdr.addWidget(_col_header(tr("styles.lbl_align")), 0, 3)
    g_hdr.addWidget(_col_header(tr("styles.lbl_style")), 0, 4)

    win.h1_sz_cb = QComboBox()
    win.h1_sz_cb.addItems(sizes_list)
    win.h1_sz_cb.setCurrentText("150%")
    win.h1_sz_cb.setFixedWidth(74)
    win.h1_sz_cb.currentTextChanged.connect(win.on_style_param_changed)
    win.h1_cl_cb = ColorPickerWidget(values=colors_list, default_color="red", width=102)
    win.h1_cl_cb.bind("<<ComboboxSelected>>", win.on_style_param_changed)
    win.h1_al_cb = QComboBox()
    win._populate_data_combo(win.h1_al_cb, align_options, "center")
    win.h1_al_cb.currentIndexChanged.connect(win.on_style_param_changed)

    g_hdr.addWidget(QLabel(tr("styles.lbl_book_title")), 1, 0)
    g_hdr.addWidget(win.h1_sz_cb, 1, 1)
    g_hdr.addWidget(win.h1_cl_cb, 1, 2)
    g_hdr.addWidget(win.h1_al_cb, 1, 3)

    win.auth_sz_cb = QComboBox()
    win.auth_sz_cb.addItems(sizes_list)
    win.auth_sz_cb.setCurrentText("110%")
    win.auth_sz_cb.setFixedWidth(74)
    win.auth_sz_cb.currentTextChanged.connect(win.on_style_param_changed)
    win.auth_cl_cb = ColorPickerWidget(values=colors_list, default_color="green", width=102)
    win.auth_cl_cb.bind("<<ComboboxSelected>>", win.on_style_param_changed)
    win.auth_al_cb = QComboBox()
    win._populate_data_combo(win.auth_al_cb, align_options, "center")
    win.auth_al_cb.currentIndexChanged.connect(win.on_style_param_changed)
    win.auth_style_cb = QComboBox()
    win._populate_data_combo(win.auth_style_cb, style_options, "italic")
    win.auth_style_cb.currentIndexChanged.connect(win.on_style_param_changed)

    g_hdr.addWidget(QLabel(tr("styles.lbl_book_author")), 2, 0)
    g_hdr.addWidget(win.auth_sz_cb, 2, 1)
    g_hdr.addWidget(win.auth_cl_cb, 2, 2)
    g_hdr.addWidget(win.auth_al_cb, 2, 3)
    g_hdr.addWidget(win.auth_style_cb, 2, 4)

    win.header_vars = {"h1": {"size": win.h1_sz_cb, "color": win.h1_cl_cb, "align": win.h1_al_cb}}
    h_configs = [
        (tr("styles.lbl_h2"), "h2", "130%", "blue", "center"),
        (tr("styles.lbl_h3"), "h3", "120%", "purple", "center"),
        (tr("styles.lbl_h4"), "h4", "120%", "green", "center"),
        (tr("styles.lbl_h5"), "h5", "120%", "magenta", "center"),
    ]
    for idx, (lbl_text, key, def_sz, def_cl, def_al) in enumerate(h_configs, start=3):
        sz_cb = QComboBox()
        sz_cb.addItems(sizes_list)
        sz_cb.setCurrentText(def_sz)
        sz_cb.setFixedWidth(74)
        sz_cb.currentTextChanged.connect(win.on_style_param_changed)
        cl_cb = ColorPickerWidget(values=colors_list, default_color=def_cl, width=102)
        cl_cb.bind("<<ComboboxSelected>>", win.on_style_param_changed)
        al_cb = QComboBox()
        win._populate_data_combo(al_cb, align_options, def_al)
        al_cb.currentIndexChanged.connect(win.on_style_param_changed)

        g_hdr.addWidget(QLabel(lbl_text), idx, 0)
        g_hdr.addWidget(sz_cb, idx, 1)
        g_hdr.addWidget(cl_cb, idx, 2)
        g_hdr.addWidget(al_cb, idx, 3)
        win.header_vars[key] = {"size": sz_cb, "color": cl_cb, "align": al_cb}

    l_hdr.addLayout(g_hdr)
    return c_hdr


def _build_body_section(win, colors_list, align_options):
    c_body, l_body = create_section_card(tr("styles.sec_body"))
    g_body = QGridLayout()
    g_body.setHorizontalSpacing(10)
    g_body.setVerticalSpacing(8)
    g_body.setColumnStretch(1, 1)
    g_body.setColumnStretch(3, 1)

    win.p_align_cb = QComboBox()
    win._populate_data_combo(win.p_align_cb, align_options, "justify")
    win.p_align_cb.currentIndexChanged.connect(win.on_style_param_changed)

    win.text_indent_cb = QComboBox()
    win.text_indent_cb.addItems(["0", "0.5em", "1em", "1.5em", "2em"])
    win.text_indent_cb.setCurrentText("1em")
    win.text_indent_cb.currentTextChanged.connect(win.on_style_param_changed)

    win.sub_align_cb = QComboBox()
    win._populate_data_combo(win.sub_align_cb, align_options, "center")
    win.sub_align_cb.currentIndexChanged.connect(win.on_style_param_changed)

    win.drop_color_cb = ColorPickerWidget(values=colors_list, default_color="red", width=102)
    win.drop_color_cb.bind("<<ComboboxSelected>>", win.on_style_param_changed)

    win.drop_size_cb = QComboBox()
    win.drop_size_cb.addItems(["2em", "2.5em", "3em", "3.5em", "4em"])
    win.drop_size_cb.setCurrentText("3em")
    win.drop_size_cb.currentTextChanged.connect(win.on_style_param_changed)

    g_body.addWidget(QLabel(tr("styles.lbl_p_align")), 0, 0)
    g_body.addWidget(win.p_align_cb, 0, 1)
    g_body.addWidget(QLabel(tr("styles.lbl_indent")), 0, 2)
    g_body.addWidget(win.text_indent_cb, 0, 3)

    g_body.addWidget(QLabel(tr("styles.lbl_drop_color")), 1, 0)
    g_body.addWidget(win.drop_color_cb, 1, 1)
    g_body.addWidget(QLabel(tr("styles.lbl_drop_size")), 1, 2)
    g_body.addWidget(win.drop_size_cb, 1, 3)

    g_body.addWidget(QLabel(tr("styles.lbl_sub_align")), 2, 0)
    g_body.addWidget(win.sub_align_cb, 2, 1)

    p_margin_presets = ["0pt", "-5pt", "-10pt", "-15pt", "-20pt", "5pt", "10pt"]
    p_margin_tip = tr("styles.tooltip_p_margins")
    p_m_row = QHBoxLayout()
    p_m_row.setContentsMargins(0, 0, 0, 0)
    p_m_row.setSpacing(6)
    for attr, lbl_key in (
        ("p_margin_top_cb", "styles.lbl_p_margin_top"),
        ("p_margin_bottom_cb", "styles.lbl_p_margin_bottom"),
        ("p_margin_left_cb", "styles.lbl_p_margin_left"),
        ("p_margin_right_cb", "styles.lbl_p_margin_right"),
    ):
        cb = QComboBox()
        cb.setEditable(True)
        cb.addItems(p_margin_presets)
        cb.setCurrentText("0pt")
        cb.setToolTip(p_margin_tip)
        cb.currentTextChanged.connect(win.on_style_param_changed)
        setattr(win, attr, cb)
        lbl_side = QLabel(tr(lbl_key))
        lbl_side.setObjectName("RowDesc")
        lbl_side.setToolTip(p_margin_tip)
        p_m_row.addWidget(lbl_side)
        p_m_row.addWidget(cb, 1)
    lbl_p_margins = QLabel(tr("styles.lbl_p_margins"))
    lbl_p_margins.setToolTip(p_margin_tip)
    g_body.addWidget(lbl_p_margins, 3, 0)
    g_body.addLayout(p_m_row, 3, 1, 1, 3)

    l_body.addLayout(g_body)
    return c_body


def _build_extra_elements_section(win, colors_list, sizes_list, align_options, style_options):
    c_extra, l_extra = create_section_card(tr("styles.sec_extra"))
    g_extra = QGridLayout()
    g_extra.setHorizontalSpacing(8)
    g_extra.setVerticalSpacing(8)
    g_extra.setColumnStretch(0, 1)

    g_extra.addWidget(_col_header(tr("styles.lbl_size")), 0, 1)
    g_extra.addWidget(_col_header(tr("styles.lbl_color")), 0, 2)
    g_extra.addWidget(_col_header(tr("styles.lbl_align")), 0, 3)
    g_extra.addWidget(_col_header(tr("styles.lbl_style")), 0, 4)

    block_rows = (
        ("anno", "styles.lbl_anno", "80%", "blue", align_options, "justify", "normal"),
        ("epi", "styles.lbl_epi", "100%", "dimgray", get_align_options(("right", "center", "left")), "right", "italic"),
        ("poem", "styles.lbl_poem", "100%", "purple", get_align_options(("left", "center", "justify")), "left", "italic"),
    )
    for row_idx, (prefix, lbl_key, def_sz, def_cl, al_opts, def_al, def_st) in enumerate(block_rows, start=1):
        sz_cb = QComboBox()
        sz_cb.addItems(sizes_list)
        sz_cb.setCurrentText(def_sz)
        sz_cb.setFixedWidth(74)
        sz_cb.currentTextChanged.connect(win.on_style_param_changed)
        cl_cb = ColorPickerWidget(values=colors_list, default_color=def_cl, width=102)
        cl_cb.bind("<<ComboboxSelected>>", win.on_style_param_changed)
        al_cb = QComboBox()
        win._populate_data_combo(al_cb, al_opts, def_al)
        al_cb.currentIndexChanged.connect(win.on_style_param_changed)
        st_cb = QComboBox()
        win._populate_data_combo(st_cb, style_options, def_st)
        st_cb.currentIndexChanged.connect(win.on_style_param_changed)

        setattr(win, f"{prefix}_size_cb", sz_cb)
        setattr(win, f"{prefix}_color_cb", cl_cb)
        setattr(win, f"{prefix}_align_cb", al_cb)
        setattr(win, f"{prefix}_style_cb", st_cb)

        g_extra.addWidget(QLabel(tr(lbl_key)), row_idx, 0)
        g_extra.addWidget(sz_cb, row_idx, 1)
        g_extra.addWidget(cl_cb, row_idx, 2)
        g_extra.addWidget(al_cb, row_idx, 3)
        g_extra.addWidget(st_cb, row_idx, 4)

    win.note_size_cb = QComboBox()
    win.note_size_cb.addItems(sizes_list)
    win.note_size_cb.setCurrentText("80%")
    win.note_size_cb.setFixedWidth(74)
    win.note_size_cb.currentTextChanged.connect(win.on_style_param_changed)
    win.note_color_cb = ColorPickerWidget(values=colors_list, default_color="black", width=102)
    win.note_color_cb.bind("<<ComboboxSelected>>", win.on_style_param_changed)
    win.note_bg_cb = QComboBox()
    win._populate_data_combo(win.note_bg_cb, get_note_bg_options(), "#e6e6fa")
    win.note_bg_cb.currentIndexChanged.connect(win.on_style_param_changed)
    win.note_border_cb = QComboBox()
    win._populate_data_combo(win.note_border_cb, get_note_border_options(), "1px #505050 solid")
    win.note_border_cb.currentIndexChanged.connect(win.on_style_param_changed)
    win.note_style_cb = QComboBox()
    win._populate_data_combo(win.note_style_cb, style_options, "italic")
    win.note_style_cb.currentIndexChanged.connect(win.on_style_param_changed)

    g_extra.addWidget(QLabel(tr("styles.lbl_note")), 4, 0)
    g_extra.addWidget(win.note_size_cb, 4, 1)
    g_extra.addWidget(win.note_color_cb, 4, 2)
    g_extra.addWidget(win.note_style_cb, 4, 3, 1, 2)

    note_extra_row = QHBoxLayout()
    note_extra_row.setContentsMargins(0, 0, 0, 0)
    note_extra_row.setSpacing(8)
    note_extra_row.addWidget(win.note_bg_cb, 1)
    note_extra_row.addWidget(win.note_border_cb, 1)
    g_extra.addLayout(note_extra_row, 5, 1, 1, 4)

    l_extra.addLayout(g_extra)
    return c_extra


def _build_images_section(win, colors_list, sizes_list, style_options):
    c_img, l_img = create_section_card(tr("styles.sec_images"))
    g_img = QGridLayout()
    g_img.setHorizontalSpacing(10)
    g_img.setVerticalSpacing(8)
    g_img.setColumnStretch(1, 1)
    g_img.setColumnStretch(3, 1)

    win.img_align_cb = QComboBox()
    win._populate_data_combo(win.img_align_cb, get_align_options(("center", "left", "right")), "center")
    win.img_align_cb.currentIndexChanged.connect(win.on_style_param_changed)

    win.img_width_cb = QComboBox()
    win.img_width_cb.addItems(["100%", "95%", "90%", "85%", "80%", "75%", "70%", "60%", "50%"])
    win.img_width_cb.setCurrentText("100%")
    win.img_width_cb.currentTextChanged.connect(win.on_style_param_changed)

    win.img_cap_sz_cb = QComboBox()
    win.img_cap_sz_cb.addItems(sizes_list)
    win.img_cap_sz_cb.setCurrentText("85%")
    win.img_cap_sz_cb.setFixedWidth(74)
    win.img_cap_sz_cb.currentTextChanged.connect(win.on_style_param_changed)

    win.img_cap_cl_cb = ColorPickerWidget(values=colors_list, default_color="dimgray", width=102)
    win.img_cap_cl_cb.bind("<<ComboboxSelected>>", win.on_style_param_changed)

    win.img_cap_st_cb = QComboBox()
    win._populate_data_combo(win.img_cap_st_cb, style_options, "italic")
    win.img_cap_st_cb.currentIndexChanged.connect(win.on_style_param_changed)

    g_img.addWidget(QLabel(tr("styles.lbl_img_block")), 0, 0)
    g_img.addWidget(win.img_align_cb, 0, 1)
    g_img.addWidget(QLabel(tr("styles.lbl_max_width")), 0, 2)
    g_img.addWidget(win.img_width_cb, 0, 3)

    cap_row = QHBoxLayout()
    cap_row.setContentsMargins(0, 0, 0, 0)
    cap_row.setSpacing(8)
    cap_row.addWidget(win.img_cap_sz_cb)
    cap_row.addWidget(win.img_cap_cl_cb)
    cap_row.addWidget(win.img_cap_st_cb, 1)
    g_img.addWidget(QLabel(tr("styles.lbl_img_cap")), 1, 0)
    g_img.addLayout(cap_row, 1, 1, 1, 3)

    win.grayscale_cb = QComboBox()
    win._populate_data_combo(
        win.grayscale_cb,
        [(tr("styles.grayscale.none"), "none"), (tr("styles.grayscale.luma"), "luma")],
        win.app_settings.get("grayscale", "none"),
    )
    win.grayscale_cb.currentIndexChanged.connect(win.on_grayscale_changed)

    win.fit_to_screen_cb = QComboBox()
    win._populate_data_combo(
        win.fit_to_screen_cb,
        [(tr("styles.fit_to_screen.false"), "false"), (tr("styles.fit_to_screen.true"), "true")],
        win.app_settings.get("fit_to_screen", "false"),
    )
    win.fit_to_screen_cb.currentIndexChanged.connect(win.on_fit_to_screen_changed)

    win.cover_resize_cb = QComboBox()
    win._populate_data_combo(
        win.cover_resize_cb,
        [
            (tr("styles.cover_resize.keepAR"), "keepAR"),
            (tr("styles.cover_resize.fill"), "fill"),
            (tr("styles.cover_resize.fit"), "fit"),
            (tr("styles.cover_resize.stretch"), "stretch"),
            (tr("styles.cover_resize.none"), "none"),
        ],
        win.app_settings.get("cover_resize", "keepAR"),
    )
    win.cover_resize_cb.currentIndexChanged.connect(win.on_cover_resize_changed)

    from core.image_optimizer import get_image_display_profile_choices

    win.image_color_profile_cb = QComboBox()
    win._populate_data_combo(
        win.image_color_profile_cb,
        get_image_display_profile_choices(translator=tr),
        win.app_settings.get("image_color_profile", "none"),
    )
    img_prof_tip = tr("styles.tooltip_img_profile")
    win.image_color_profile_cb.setToolTip(img_prof_tip)
    win.image_color_profile_cb.currentIndexChanged.connect(win.on_image_color_profile_changed)

    g_img.addWidget(QLabel(tr("styles.lbl_grayscale")), 2, 0)
    g_img.addWidget(win.grayscale_cb, 2, 1)
    g_img.addWidget(QLabel(tr("styles.lbl_fit_to_screen")), 2, 2)
    g_img.addWidget(win.fit_to_screen_cb, 2, 3)

    g_img.addWidget(QLabel(tr("styles.lbl_cover_resize")), 3, 0)
    g_img.addWidget(win.cover_resize_cb, 3, 1, 1, 3)

    lbl_img_prof = QLabel(tr("styles.lbl_img_profile"))
    lbl_img_prof.setToolTip(img_prof_tip)
    g_img.addWidget(lbl_img_prof, 4, 0)
    g_img.addWidget(win.image_color_profile_cb, 4, 1, 1, 3)

    l_img.addLayout(g_img)
    return c_img


class VignettesToggleCheckBox(QCheckBox):
    """Заметный чекбокс-капсула с чётким контрастным индикатором для включения виньеток."""

    def __init__(self, text: str, parent=None):
        super().__init__(text, parent)
        self.setObjectName("VignettesToggle")
        self.setCursor(Qt.CursorShape.PointingHandCursor)

    def paintEvent(self, event):
        super().paintEvent(event)
        opt = QStyleOptionButton()
        self.initStyleOption(opt)
        ind_rect = self.style().subElementRect(QStyle.SubElement.SE_CheckBoxIndicator, opt, self)
        if not ind_rect.isValid():
            return

        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        pal = self.palette()
        accent = pal.color(pal.ColorRole.Highlight)
        on_accent = pal.color(pal.ColorRole.HighlightedText)
        base = pal.color(pal.ColorRole.Base)
        text_col = pal.color(pal.ColorRole.Text)

        box = QRectF(ind_rect).adjusted(1.0, 1.0, -1.0, -1.0)
        if self.isChecked():
            painter.setPen(QPen(accent, 1.5))
            painter.setBrush(accent)
            painter.drawRoundedRect(box, 4.0, 4.0)

            check_path = QPainterPath()
            cx, cy = box.x(), box.y()
            bw, bh = box.width(), box.height()
            check_path.moveTo(cx + bw * 0.24, cy + bh * 0.52)
            check_path.lineTo(cx + bw * 0.44, cy + bh * 0.72)
            check_path.lineTo(cx + bw * 0.77, cy + bh * 0.30)
            pen = QPen(on_accent, 2.0, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin)
            painter.setPen(pen)
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawPath(check_path)
        else:
            border_col = accent if self.underMouse() else QColor(text_col.red(), text_col.green(), text_col.blue(), 130)
            painter.setPen(QPen(border_col, 1.5))
            painter.setBrush(base)
            painter.drawRoundedRect(box, 4.0, 4.0)
        painter.end()


def _build_vignettes_section(win):
    from core.vignettes import VIGNETTE_PACK_ORDER, VIGNETTE_SLOTS

    c_vig, l_vig = create_section_card(tr("styles.sec_vignettes"))
    l_vig.setSpacing(8)

    top_row = QHBoxLayout()
    top_row.setContentsMargins(0, 0, 0, 0)
    top_row.setSpacing(8)

    win.vignettes_enabled_cb = VignettesToggleCheckBox(tr("styles.chk_vignettes_enable"))
    win.vignettes_enabled_cb.toggled.connect(win.on_vignettes_enabled_changed)
    top_row.addWidget(win.vignettes_enabled_cb)

    top_row.addSpacing(8)
    top_row.addWidget(QLabel(tr("styles.lbl_vignettes_pack")))

    win.vignettes_pack_cb = QComboBox()
    pack_options = [(tr(f"styles.vignette_pack.{p}"), p) for p in VIGNETTE_PACK_ORDER]
    win._populate_data_combo(win.vignettes_pack_cb, pack_options, "classic")
    win.vignettes_pack_cb.currentIndexChanged.connect(win.on_vignettes_pack_changed)
    top_row.addWidget(win.vignettes_pack_cb, 1)

    win.btn_add_vignettes = QPushButton(tr("styles.btn_add_vignettes"))
    win.btn_add_vignettes.setCursor(Qt.CursorShape.PointingHandCursor)
    win.btn_add_vignettes.clicked.connect(win.add_user_vignettes_clicked)
    top_row.addWidget(win.btn_add_vignettes)

    win.btn_open_vignettes_dir = QPushButton(tr("styles.btn_open_vignettes_dir"))
    win.btn_open_vignettes_dir.setCursor(Qt.CursorShape.PointingHandCursor)
    win.btn_open_vignettes_dir.clicked.connect(win.open_vignettes_folder_clicked)
    top_row.addWidget(win.btn_open_vignettes_dir)
    l_vig.addLayout(top_row)

    slots_title = tr("styles.btn_toggle_vignette_slots")
    win.btn_toggle_vignette_slots = QPushButton(f"▸  {slots_title}")
    win.btn_toggle_vignette_slots.setObjectName("CssCodeToggleBtn")
    win.btn_toggle_vignette_slots.setCheckable(True)
    win.btn_toggle_vignette_slots.setChecked(False)
    win.btn_toggle_vignette_slots.setCursor(Qt.CursorShape.PointingHandCursor)
    l_vig.addWidget(win.btn_toggle_vignette_slots, 0, Qt.AlignmentFlag.AlignLeft)

    win.vignette_slots_container = QWidget()
    g_slots = QGridLayout(win.vignette_slots_container)
    g_slots.setContentsMargins(0, 4, 0, 2)
    g_slots.setHorizontalSpacing(10)
    g_slots.setVerticalSpacing(6)
    g_slots.setColumnStretch(1, 1)
    g_slots.setColumnStretch(3, 1)

    win.vignette_slot_combos = {}
    for idx, slot in enumerate(VIGNETTE_SLOTS):
        row = idx // 2
        col = (idx % 2) * 2
        tr_key = f"styles.vignette_slot.{slot.replace('.', '_')}"
        lbl = QLabel(tr(tr_key))
        cb = QComboBox()
        cb.currentIndexChanged.connect(win.on_vignette_slot_changed)
        win.vignette_slot_combos[slot] = cb
        g_slots.addWidget(lbl, row, col)
        g_slots.addWidget(cb, row, col + 1)

    win.vignette_slots_container.setVisible(False)
    l_vig.addWidget(win.vignette_slots_container)

    def _on_toggle_slots(checked):
        win.btn_toggle_vignette_slots.setText(f"{'▾' if checked else '▸'}  {slots_title}")
        win.vignette_slots_container.setVisible(bool(checked))

    win.btn_toggle_vignette_slots.toggled.connect(_on_toggle_slots)

    lbl_hint = QLabel(tr("styles.hint_vignettes_formats"))
    lbl_hint.setProperty("muted", True)
    lbl_hint.setWordWrap(True)
    l_vig.addWidget(lbl_hint)

    if hasattr(win, "sync_vignettes_ui_from_settings"):
        win.sync_vignettes_ui_from_settings()
    return c_vig


def _build_css_code_section(win):
    c_code = QFrame()
    c_code.setObjectName("SectionCard")
    l_code = QVBoxLayout(c_code)
    l_code.setContentsMargins(20, 14, 20, 14)
    l_code.setSpacing(8)

    hdr_row = QHBoxLayout()
    hdr_row.setContentsMargins(0, 0, 0, 0)
    hdr_row.setSpacing(8)

    sec_title = tr("styles.sec_css_code").upper()
    win.btn_toggle_css_code = QPushButton(f"▸  {sec_title}")
    win.btn_toggle_css_code.setObjectName("CssCodeToggleBtn")
    win.btn_toggle_css_code.setCheckable(True)
    win.btn_toggle_css_code.setChecked(False)
    win.btn_toggle_css_code.setCursor(Qt.CursorShape.PointingHandCursor)
    hdr_row.addWidget(win.btn_toggle_css_code)
    hdr_row.addStretch()

    win.btn_copy_css = QPushButton(tr("styles.btn_copy_css"))
    win.btn_copy_css.setCursor(Qt.CursorShape.PointingHandCursor)
    win.btn_copy_css.clicked.connect(win.copy_css_to_clipboard)
    hdr_row.addWidget(win.btn_copy_css)
    l_code.addLayout(hdr_row)

    win.css_preview_text = QTextEdit()
    win.css_preview_text.setProperty("mono", True)
    win.css_preview_text.setFixedHeight(140)
    win.css_preview_text.setReadOnly(True)
    win.css_preview_text.setVisible(False)
    l_code.addWidget(win.css_preview_text)

    def _on_toggle(checked):
        win.btn_toggle_css_code.setText(f"{'▾' if checked else '▸'}  {sec_title}")
        win.css_preview_text.setVisible(bool(checked))

    win.btn_toggle_css_code.toggled.connect(_on_toggle)

    lbl_custom_css = _col_header(tr("styles.lbl_custom_css"))
    lbl_custom_css.setToolTip(tr("styles.tooltip_custom_css"))
    l_code.addWidget(lbl_custom_css)

    win.custom_css_edit = QTextEdit()
    win.custom_css_edit.setProperty("mono", True)
    win.custom_css_edit.setFixedHeight(100)
    win.custom_css_edit.setPlaceholderText(tr("styles.ph_custom_css"))
    win.custom_css_edit.setToolTip(tr("styles.tooltip_custom_css"))
    win.custom_css_edit.textChanged.connect(win.on_custom_css_changed)
    l_code.addWidget(win.custom_css_edit)

    return c_code


def build_visual_css_page(win, parent):
    """Строит объединённую вкладку «Стили» в режиме Split View (редактор слева + WebView справа)."""
    root_layout = QVBoxLayout(parent)
    root_layout.setContentsMargins(0, 0, 0, 0)
    root_layout.setSpacing(0)

    splitter = QSplitter(Qt.Orientation.Horizontal, parent)
    splitter.setChildrenCollapsible(False)
    splitter.setHandleWidth(6)
    win.styles_preview_splitter = splitter

    # Левая панель: редактор стилей
    editor_pane = QWidget(splitter)
    editor_pane.setMinimumWidth(460)
    win.styles_editor_pane = editor_pane
    left_layout = QVBoxLayout(editor_pane)
    left_layout.setContentsMargins(0, 0, 6, 0)
    left_layout.setSpacing(10)
    left_layout.addLayout(_build_css_top_bar(win))

    scroll = QScrollArea()
    scroll.setWidgetResizable(True)
    scroll_content = QWidget()
    scroll_content.setObjectName("ScrollContent")
    scroll_content.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
    scroll_layout = QVBoxLayout(scroll_content)
    scroll_layout.setContentsMargins(0, 0, 6, 0)
    scroll_layout.setSpacing(12)

    colors_list = ["red", "blue", "purple", "green", "magenta", "fuchsia", "black", "navy", "darkred", "dimgray"]
    sizes_list = ["70%", "80%", "85%", "90%", "100%", "110%", "120%", "130%", "140%", "150%", "160%", "180%", "200%"]
    align_options = get_align_options()
    style_options = get_style_options()
    available_fonts = win.get_available_fonts()

    scroll_layout.addWidget(_build_fonts_section(win, available_fonts))
    scroll_layout.addWidget(_build_headings_section(win, colors_list, sizes_list, align_options, style_options))
    scroll_layout.addWidget(_build_body_section(win, colors_list, align_options))
    scroll_layout.addWidget(_build_extra_elements_section(win, colors_list, sizes_list, align_options, style_options))
    scroll_layout.addWidget(_build_images_section(win, colors_list, sizes_list, style_options))
    scroll_layout.addWidget(_build_vignettes_section(win))
    scroll_layout.addWidget(_build_css_code_section(win))

    scroll.setWidget(scroll_content)
    left_layout.addWidget(scroll, 1)

    # Правая панель: живой предпросмотр
    win.page_preview = build_preview_pane(win, splitter)

    splitter.addWidget(editor_pane)
    splitter.addWidget(win.page_preview)
    splitter.setStretchFactor(0, 55)
    splitter.setStretchFactor(1, 45)
    splitter.setSizes([660, 540])

    root_layout.addWidget(splitter, 1)

    if hasattr(win, "sync_style_color_palettes"):
        win.sync_style_color_palettes()
