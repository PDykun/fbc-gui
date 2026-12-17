"""Построители карточек UI и обработчики шаблонов, палитр и типографики для CoverStudioDialog."""

from __future__ import annotations

from PyQt6.QtCore import QSize, Qt
from PyQt6.QtGui import QColor, QIcon, QPainter, QPen, QPixmap
from PyQt6.QtWidgets import (
    QCheckBox,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QScrollArea,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from core.config import is_basic_ui_mode
from core.cover_studio import (
    PALETTES,
    TEMPLATES,
    CoverSpec,
    discover_available_fonts,
    resolve_font_path,
    resolve_palette,
)
from core.i18n import tr
from ui.theme import (
    BadgeButton,
    ColorPickerWidget,
    FlowLayout,
    FontPreviewDelegate,
    FormatComboBox,
    PillSelector,
    create_section_card,
    load_font_preview_info,
)

_PRIMARY_PALETTE_IDS = (
    "eink_paper",
    "graphite",
    "emerald",
    "burgundy",
    "indigo",
    "parchment",
)


def _make_swatch_icon(bg_hex: str, accent_hex: str, size: int = 14) -> QIcon:
    """Рисует аккуратную круглую иконку палитры (фон + точка акцента) в HiDPI."""
    dpr = 2
    px = size * dpr
    pix = QPixmap(px, px)
    pix.setDevicePixelRatio(dpr)
    pix.fill(Qt.GlobalColor.transparent)

    painter = QPainter(pix)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    painter.setPen(QPen(QColor(128, 128, 128, 140), 1.0))
    painter.setBrush(QColor(bg_hex))
    painter.drawEllipse(1, 1, size - 2, size - 2)

    dot = max(4, size // 3)
    off = (size - dot) // 2
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(QColor(accent_hex))
    painter.drawEllipse(off, off, dot, dot)
    painter.end()
    return QIcon(pix)


class CoverStudioControlsMixin:
    """Миксин визуальных панелей Cover Studio: превью, шаблоны, палитры, типографика и футер."""

    def _build_preview_column(self) -> QFrame:
        preview_card = QFrame()
        preview_card.setObjectName("SectionCard")
        preview_card.setFixedWidth(346)
        p_lay = QVBoxLayout(preview_card)
        p_lay.setContentsMargins(18, 16, 18, 16)
        p_lay.setSpacing(12)
        p_lay.setAlignment(Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignHCenter)

        p_hdr = QLabel(tr("cover_studio.preview_header"))
        p_hdr.setObjectName("SectionHeader")
        p_lay.addWidget(p_hdr, 0, Qt.AlignmentFlag.AlignLeft)

        self.preview_label = QLabel()
        self.preview_label.setObjectName("CoverPanel")
        self.preview_label.setFixedSize(260, 390)
        self.preview_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        p_lay.addWidget(self.preview_label, 0, Qt.AlignmentFlag.AlignHCenter)

        eink_lbl = QLabel(tr("cover_studio.eink_sim_label"))
        eink_lbl.setObjectName("RowDesc")
        p_lay.addWidget(eink_lbl, 0, Qt.AlignmentFlag.AlignHCenter)

        self.eink_sim_selector = PillSelector(
            [
                (tr("cover_studio.eink_color"), "none"),
                ("Carta", "eink_bw"),
                ("Kaleido 3", "eink_kaleido3"),
                ("Gallery 3", "eink_gallery3"),
            ],
            default="none",
            callback=self._on_eink_sim_changed,
            segmented=True,
        )
        # Компактные горизонтальные отступы у сегментов без нарушения высоты из QSS
        for seg_btn in self.eink_sim_selector._buttons.values():
            seg_btn.setStyleSheet("padding: 0px 10px; min-width: 0px;")
        p_lay.addWidget(self.eink_sim_selector, 0, Qt.AlignmentFlag.AlignHCenter)

        self.lbl_preview_info = QLabel("")
        self.lbl_preview_info.setObjectName("RowDesc")
        self.lbl_preview_info.setAlignment(Qt.AlignmentFlag.AlignCenter)
        p_lay.addWidget(self.lbl_preview_info)
        p_lay.addStretch(1)
        return preview_card

    def _build_controls_scroll(self) -> QScrollArea:
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        scroll_content = QWidget()
        scroll_content.setObjectName("ScrollContent")
        c_lay = QVBoxLayout(scroll_content)
        c_lay.setContentsMargins(0, 0, 6, 0)
        c_lay.setSpacing(12)

        c_lay.addWidget(self._build_templates_card())
        c_lay.addWidget(self._build_palette_card())
        c_lay.addWidget(self._build_typography_card())
        if not is_basic_ui_mode(getattr(self, "_app_settings", None)):
            c_lay.addWidget(self._build_ai_background_card())
        c_lay.addStretch(1)

        scroll.setWidget(scroll_content)
        return scroll

    def _build_templates_card(self) -> QFrame:
        tpl_card, tpl_box = create_section_card(tr("cover_studio.section_templates"))
        tpl_wrap = QWidget()
        tpl_flow = FlowLayout(tpl_wrap, margin=0, h_spacing=8, v_spacing=8)
        for tpl_id, tpl_info in TEMPLATES.items():
            btn = QToolButton()
            btn.setObjectName("TemplateCardBtn")
            btn.setCheckable(True)
            btn.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextUnderIcon)
            btn.setIconSize(QSize(62, 93))
            btn.setFixedSize(98, 128)
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            title_lbl = tpl_info["name_ru"] if self._lang == "ru" else tpl_info["name_en"]
            short_lbl = title_lbl.split()[0] if len(title_lbl) > 13 else title_lbl
            btn.setText(short_lbl)
            btn.setToolTip(title_lbl)
            btn.setChecked(tpl_id == self._spec.template_id)
            btn.clicked.connect(lambda checked=False, tid=tpl_id: self._select_template(tid))
            self._template_buttons[tpl_id] = btn
            tpl_flow.addWidget(btn)
        tpl_box.addWidget(tpl_wrap)
        self._start_thumbnails_worker()
        return tpl_card

    def _build_palette_card(self) -> QFrame:
        pal_card, pal_box = create_section_card(tr("cover_studio.section_palette"))
        self.chk_auto_series = QCheckBox(tr("cover_studio.auto_series_color"))
        self.chk_auto_series.setCursor(Qt.CursorShape.PointingHandCursor)
        self.chk_auto_series.setChecked(self._spec.palette_id == "auto_series")
        self.chk_auto_series.toggled.connect(self._on_auto_series_toggled)
        pal_box.addWidget(self.chk_auto_series)

        pal_wrap = QWidget()
        pal_flow = FlowLayout(pal_wrap, margin=0, h_spacing=8, v_spacing=8)
        for pid in _PRIMARY_PALETTE_IDS:
            p = PALETTES[pid]
            label = p.name_ru if self._lang == "ru" else p.name_en
            btn = QPushButton(label)
            btn.setIcon(_make_swatch_icon(p.bg, p.accent, size=14))
            btn.setIconSize(QSize(14, 14))
            btn.setCheckable(True)
            btn.setProperty("pill", True)
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            btn.clicked.connect(lambda checked=False, pal_id=pid: self._select_palette(pal_id))
            self._palette_buttons[pid] = btn
            pal_flow.addWidget(btn)
        pal_box.addWidget(pal_wrap)

        custom_row = QHBoxLayout()
        custom_row.setSpacing(8)
        lbl_bg = QLabel(tr("cover_studio.custom_bg"))
        lbl_bg.setObjectName("RowDesc")
        self.picker_bg = ColorPickerWidget(
            self,
            values=[PALETTES[k].bg for k in _PRIMARY_PALETTE_IDS],
            default_color=self._spec.custom_bg or PALETTES[self._selected_palette_id].bg,
            width=94,
        )
        self.picker_bg.bind("<<ComboboxSelected>>", self._on_custom_color_changed)

        lbl_acc = QLabel(tr("cover_studio.custom_accent"))
        lbl_acc.setObjectName("RowDesc")
        self.picker_accent = ColorPickerWidget(
            self,
            values=[PALETTES[k].accent for k in _PRIMARY_PALETTE_IDS],
            default_color=self._spec.custom_accent or PALETTES[self._selected_palette_id].accent,
            width=94,
        )
        self.picker_accent.bind("<<ComboboxSelected>>", self._on_custom_color_changed)

        self.btn_reset_colors = QPushButton(tr("cover_studio.btn_reset_colors"))
        self.btn_reset_colors.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_reset_colors.clicked.connect(self._reset_custom_colors)

        custom_row.addWidget(lbl_bg)
        custom_row.addWidget(self.picker_bg)
        custom_row.addSpacing(4)
        custom_row.addWidget(lbl_acc)
        custom_row.addWidget(self.picker_accent)
        custom_row.addSpacing(4)
        custom_row.addWidget(self.btn_reset_colors)
        custom_row.addStretch(1)
        pal_box.addLayout(custom_row)
        return pal_card

    def _build_typography_card(self) -> QFrame:
        typo_card, typo_box = create_section_card(tr("cover_studio.section_typography"))
        font_row = QHBoxLayout()
        font_row.setSpacing(10)
        lbl_font = QLabel(tr("cover_studio.font_label"))
        lbl_font.setObjectName("RowTitle")
        self.combo_font = FormatComboBox()
        self.combo_font.setMinimumWidth(240)
        self.combo_font.setItemDelegate(
            FontPreviewDelegate(self._resolve_cover_font_preview_info, parent=self.combo_font)
        )
        self.combo_font.view().setMinimumWidth(280)
        fonts = discover_available_fonts(self._fonts_dir)
        self.combo_font.addItems(fonts)
        if self._spec.title_font in fonts:
            self.combo_font.setCurrentText(self._spec.title_font)
        self.combo_font.currentTextChanged.connect(self._schedule_preview)
        font_row.addWidget(lbl_font)
        font_row.addWidget(self.combo_font, 1)
        typo_box.addLayout(font_row)

        fields_row = QHBoxLayout()
        fields_row.setSpacing(16)
        self.chk_author = QCheckBox(tr("cover_studio.field_author"))
        self.chk_author.setChecked(self._spec.show_author)
        self.chk_author.toggled.connect(self._schedule_preview)

        self.chk_series = QCheckBox(tr("cover_studio.field_series"))
        self.chk_series.setChecked(self._spec.show_series)
        self.chk_series.toggled.connect(self._schedule_preview)

        self.chk_num = QCheckBox(tr("cover_studio.field_number"))
        self.chk_num.setChecked(self._spec.show_series_number)
        self.chk_num.toggled.connect(self._schedule_preview)

        self.chk_genre = QCheckBox(tr("cover_studio.field_genre"))
        self.chk_genre.setChecked(self._spec.show_genre_badge)
        self.chk_genre.toggled.connect(self._schedule_preview)

        for chk in (self.chk_author, self.chk_series, self.chk_num, self.chk_genre):
            chk.setCursor(Qt.CursorShape.PointingHandCursor)
            fields_row.addWidget(chk)
        fields_row.addStretch(1)
        typo_box.addLayout(fields_row)

        if self._is_batch:
            batch_hint = QLabel(tr("cover_studio.batch_hint", count=self._books_count))
            batch_hint.setObjectName("RowDesc")
            batch_hint.setWordWrap(True)
            typo_box.addWidget(batch_hint)
            self.edit_subtitle = None
        else:
            sub_row = QHBoxLayout()
            sub_row.setSpacing(10)
            lbl_sub = QLabel(tr("cover_studio.subtitle_label"))
            lbl_sub.setObjectName("RowDesc")
            self.edit_subtitle = QLineEdit(self._spec.custom_subtitle or self._meta.subtitle)
            self.edit_subtitle.setPlaceholderText(tr("cover_studio.subtitle_placeholder"))
            self.edit_subtitle.textChanged.connect(self._schedule_preview)
            sub_row.addWidget(lbl_sub)
            sub_row.addWidget(self.edit_subtitle, 1)
            typo_box.addLayout(sub_row)
        return typo_card

    def _build_footer_row(self) -> QHBoxLayout:
        footer = QHBoxLayout()
        footer.setSpacing(10)
        footer.addStretch(1)

        btn_cancel = QPushButton(tr("common.cancel"))
        btn_cancel.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_cancel.clicked.connect(self.reject)
        footer.addWidget(btn_cancel)

        if self._is_batch:
            self.btn_apply_missing = QPushButton(tr("cover_studio.btn_apply_missing"))
            self.btn_apply_missing.setObjectName("SecondaryButton")
            self.btn_apply_missing.setProperty("variant", "secondary")
            self.btn_apply_missing.setCursor(Qt.CursorShape.PointingHandCursor)
            self.btn_apply_missing.clicked.connect(lambda: self._accept_with_mode("missing_only"))
            footer.addWidget(self.btn_apply_missing)

        self.btn_apply = BadgeButton(
            tr("cover_studio.btn_apply_batch")
            if self._is_batch
            else tr("cover_studio.btn_apply")
        )
        if self._is_batch:
            self.btn_apply.set_badge_count(self._books_count)
        self.btn_apply.setObjectName("AccentButton")
        self.btn_apply.setProperty("variant", "primary")
        self.btn_apply.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_apply.setDefault(True)
        self.btn_apply.clicked.connect(lambda: self._accept_with_mode("all"))
        footer.addWidget(self.btn_apply)
        return footer

    def _resolve_cover_font_preview_info(self, font_label: str, _display_text: str = "") -> dict | None:
        font_path = resolve_font_path(font_label, bold=False, fonts_dir=self._fonts_dir)
        if font_path is None:
            return None
        return load_font_preview_info(str(font_path))

    def _select_template(self, template_id: str) -> None:
        for tid, btn in self._template_buttons.items():
            btn.blockSignals(True)
            btn.setChecked(tid == template_id)
            btn.blockSignals(False)
        self._spec = CoverSpec(**{**self._spec.__dict__, "template_id": template_id})
        self._schedule_preview()

    def _select_palette(self, palette_id: str) -> None:
        self._selected_palette_id = palette_id
        self.chk_auto_series.blockSignals(True)
        self.chk_auto_series.setChecked(False)
        self.chk_auto_series.blockSignals(False)
        self._spec = CoverSpec(
            **{
                **self._spec.__dict__,
                "palette_id": palette_id,
                "custom_bg": "",
                "custom_fg": "",
                "custom_accent": "",
            }
        )
        self._update_palette_buttons_state()
        self._sync_custom_color_pickers()
        self._schedule_preview()

    def _on_auto_series_toggled(self, checked: bool) -> None:
        pid = "auto_series" if checked else self._selected_palette_id
        self._spec = CoverSpec(
            **{
                **self._spec.__dict__,
                "palette_id": pid,
                "custom_bg": "",
                "custom_fg": "",
                "custom_accent": "",
            }
        )
        self._update_palette_buttons_state()
        self._sync_custom_color_pickers()
        self._schedule_preview()

    def _on_custom_color_changed(self) -> None:
        self._spec = CoverSpec(
            **{
                **self._spec.__dict__,
                "custom_bg": self.picker_bg.get(),
                "custom_accent": self.picker_accent.get(),
                "custom_fg": "",
            }
        )
        self._schedule_preview()

    def _reset_custom_colors(self) -> None:
        self._spec = CoverSpec(
            **{**self._spec.__dict__, "custom_bg": "", "custom_fg": "", "custom_accent": ""}
        )
        self._sync_custom_color_pickers()
        self._schedule_preview()

    def _sync_custom_color_pickers(self) -> None:
        pal = resolve_palette(self._spec, self._meta.series)
        self.picker_bg.combo.blockSignals(True)
        self.picker_accent.combo.blockSignals(True)
        try:
            self.picker_bg.set(pal.bg)
            self.picker_bg._update_swatch(pal.bg)
            self.picker_accent.set(pal.accent)
            self.picker_accent._update_swatch(pal.accent)
        finally:
            self.picker_bg.combo.blockSignals(False)
            self.picker_accent.combo.blockSignals(False)

    def _update_palette_buttons_state(self) -> None:
        is_auto = self.chk_auto_series.isChecked()
        for pid, btn in self._palette_buttons.items():
            active = (not is_auto) and (pid == self._selected_palette_id)
            btn.blockSignals(True)
            btn.setChecked(active)
            btn.blockSignals(False)
            btn.setObjectName("OptionPillActive" if active else "OptionPill")
            btn.style().unpolish(btn)
            btn.style().polish(btn)
            btn.update()

    def _on_eink_sim_changed(self, mode: str) -> None:
        self._preview_eink_mode = mode
        self._schedule_preview()
