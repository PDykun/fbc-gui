"""Модальный диалог Cover Studio — встроенный генератор типографских обложек для FBC GUI."""

from __future__ import annotations

import io
import threading
from pathlib import Path

from PIL import Image
from PyQt6.QtCore import QSize, Qt, QThread, QTimer, pyqtSignal
from PyQt6.QtGui import QColor, QIcon, QPainter, QPen, QPixmap
from PyQt6.QtWidgets import (
    QCheckBox,
    QDialog,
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

from core.ai.http import AiCancelledError
from core.cover_ai import (
    AI_STYLES,
    build_cover_prompt,
    derive_series_seed,
    generate_cover_background,
    load_cached_ai_background,
    resolve_ai_cache_path,
)
from core.cover_studio import (
    PALETTES,
    TEMPLATES,
    CoverMetadata,
    CoverSpec,
    discover_available_fonts,
    render_cover_bytes,
    render_cover_preview_pair,
    render_template_thumbnail,
    resolve_font_path,
    resolve_palette,
)
from core.i18n import LOCALE, tr
from core.logger import get_logger

logger = get_logger("cover_studio_dialog")
from core.undo_commands import UpdateBooksCommand, snapshot_book_state
from ui.dialogs.common import _format_bytes_human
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




def _pil_to_qpixmap(img) -> QPixmap:
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    pix = QPixmap()
    pix.loadFromData(buf.getvalue(), "PNG")
    return pix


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


class _CoverPreviewWorker(QThread):
    """Фоновый поток рендеринга превью обложки и симуляции E Ink."""

    rendered = pyqtSignal(int, bytes, bytes, object)

    def __init__(
        self,
        gen: int,
        meta: CoverMetadata,
        spec: CoverSpec,
        preview_eink_mode: str,
        *,
        fonts_dir: Path | str | None = None,
        ai_bg_image: Image.Image | None = None,
        ai_cache_path: Path | str | None = None,
        parent=None,
    ):
        super().__init__(parent)
        self._gen = gen
        self._meta = meta
        self._spec = spec
        self._preview_eink_mode = preview_eink_mode
        self._fonts_dir = fonts_dir
        self._ai_bg_image = ai_bg_image
        self._ai_cache_path = ai_cache_path

    def run(self) -> None:
        if self.isInterruptionRequested():
            return
        try:
            rendered_bytes, preview_bytes = render_cover_preview_pair(
                self._meta,
                self._spec,
                fonts_dir=self._fonts_dir,
                preview_eink_mode=self._preview_eink_mode,
                ai_bg_image=self._ai_bg_image,
                ai_cache_path=self._ai_cache_path,
            )
        except Exception as e:
            logger.debug("Ошибка фонового рендеринга превью Cover Studio: %s", e)
            return
        if not self.isInterruptionRequested():
            self.rendered.emit(self._gen, rendered_bytes, preview_bytes, self._spec)


class _CoverAiPromptWorker(QThread):
    """Фоновый поток формирования промпта обложки из аннотации/метаданных."""

    prompt_ready = pyqtSignal(str, str)

    def __init__(self, meta: CoverMetadata, app_settings: dict, style: str, parent=None):
        super().__init__(parent)
        self._meta = meta
        self._app_settings = dict(app_settings or {})
        self._style = style
        self._cancel_event = threading.Event()

    def cancel(self) -> None:
        self._cancel_event.set()
        self.requestInterruption()

    def run(self) -> None:
        try:
            prompt = build_cover_prompt(
                self._meta,
                app_settings=self._app_settings,
                style=self._style,
                use_llm=True,
                cancel_event=self._cancel_event,
            )
            if not self._cancel_event.is_set() and not self.isInterruptionRequested():
                self.prompt_ready.emit(prompt, "")
        except AiCancelledError:
            pass
        except Exception as e:
            if not self._cancel_event.is_set() and not self.isInterruptionRequested():
                self.prompt_ready.emit("", str(e))


class _CoverAiGenWorker(QThread):
    """Фоновый поток генерации AI-фона обложки с поддержкой отмены и кэша."""

    generated = pyqtSignal(bytes, str, bool, str)

    def __init__(
        self,
        prompt: str,
        app_settings: dict,
        *,
        seed: int,
        style: str,
        cache_path: Path | str | None,
        parent=None,
    ):
        super().__init__(parent)
        self._prompt = prompt
        self._app_settings = dict(app_settings or {})
        self._seed = seed
        self._style = style
        self._cache_path = cache_path
        self._cancel_event = threading.Event()

    def cancel(self) -> None:
        self._cancel_event.set()
        self.requestInterruption()

    def run(self) -> None:
        try:
            png_bytes, cache_key = generate_cover_background(
                self._prompt,
                self._app_settings,
                seed=self._seed,
                style=self._style,
                cache_path=self._cache_path,
                cancel_event=self._cancel_event,
            )
            if not self._cancel_event.is_set() and not self.isInterruptionRequested():
                self.generated.emit(png_bytes, cache_key, False, "")
        except AiCancelledError:
            self.generated.emit(b"", "", True, "")
        except Exception as e:
            if not self._cancel_event.is_set() and not self.isInterruptionRequested():
                self.generated.emit(b"", "", False, str(e))


class _TemplateThumbnailsWorker(QThread):
    """Фоновый поток генерации миниатюр шаблонов Cover Studio."""

    thumbnail_ready = pyqtSignal(str, bytes)

    def __init__(
        self,
        template_ids: list[str],
        palette_id: str,
        *,
        fonts_dir: Path | str | None = None,
        parent=None,
    ):
        super().__init__(parent)
        self._template_ids = list(template_ids)
        self._palette_id = palette_id
        self._fonts_dir = fonts_dir

    def run(self) -> None:
        for tpl_id in self._template_ids:
            if self.isInterruptionRequested():
                return
            try:
                thumb = render_template_thumbnail(
                    tpl_id,
                    palette_id=self._palette_id,
                    size=(128, 192),
                    fonts_dir=self._fonts_dir,
                )
                buf = io.BytesIO()
                thumb.save(buf, format="PNG")
                if not self.isInterruptionRequested():
                    self.thumbnail_ready.emit(tpl_id, buf.getvalue())
            except Exception as e:
                logger.debug("Ошибка рендеринга миниатюры %s в Cover Studio: %s", tpl_id, e)


class CoverStudioDialog(QDialog):
    """Двухколоночный диалог генерации типографских обложек с живым превью и симуляцией E Ink."""

    def __init__(
        self,
        parent=None,
        book_data=None,
        *,
        books_count: int = 1,
        initial_spec: CoverSpec | None = None,
        fonts_dir: Path | str | None = None,
        app_settings: dict | None = None,
        base_dir: Path | str | None = None,
    ):
        super().__init__(parent)
        self._lang = LOCALE.lang_code or "ru"
        self._books_count = max(1, int(books_count or 1))
        self._is_batch = self._books_count > 1
        self._fonts_dir = fonts_dir
        self._app_settings = dict(app_settings or {})
        self._ai_cache_path = resolve_ai_cache_path(base_dir) if base_dir else None
        self._meta = CoverMetadata.from_book_data(book_data or {}, lang=self._lang)
        self._spec = initial_spec or CoverSpec()
        self._apply_mode = "all"  # "all" | "missing_only"
        self._preview_eink_mode = "none"
        self._rendered_bytes: bytes = b""
        self._rendered_spec: CoverSpec | None = None
        self._render_gen: int = 0
        self._preview_workers: set[QThread] = set()
        self._thumb_worker: _TemplateThumbnailsWorker | None = None
        self._ai_prompt_worker: _CoverAiPromptWorker | None = None
        self._ai_gen_worker: _CoverAiGenWorker | None = None
        self._ai_bg_cache_key: str = self._spec.ai_bg_cache_key
        self._ai_bg_image: Image.Image | None = (
            load_cached_ai_background(self._ai_bg_cache_key, self._ai_cache_path)
            if (self._ai_bg_cache_key and self._ai_cache_path is not None)
            else None
        )
        if self._ai_bg_image is None:
            self._ai_bg_cache_key = ""
        self._ai_scrim_strength: float = float(self._spec.ai_scrim_strength)
        self._template_buttons: dict[str, QToolButton] = {}
        self._palette_buttons: dict[str, QPushButton] = {}
        self._selected_palette_id = (
            "emerald" if self._spec.palette_id == "auto_series" else self._spec.palette_id
        )
        if self._selected_palette_id not in _PRIMARY_PALETTE_IDS:
            self._selected_palette_id = "eink_paper"

        self.setWindowTitle(tr("cover_studio.title"))
        self.setObjectName("MainContainer")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setAutoFillBackground(True)
        self.setModal(True)
        self.resize(1040, 710)
        self.setMinimumSize(940, 640)

        if parent is not None:
            self.setPalette(parent.palette())
            if parent.styleSheet():
                self.setStyleSheet(parent.styleSheet())

        self._closing = False
        self._debounce_timer = QTimer(self)
        self._debounce_timer.setSingleShot(True)
        self._debounce_timer.setInterval(120)
        self._debounce_timer.timeout.connect(self._update_preview_now)

        self._build_ui()
        self._sync_custom_color_pickers()
        self._update_preview_now()

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(20, 18, 20, 16)
        root.setSpacing(14)

        body = QHBoxLayout()
        body.setSpacing(16)
        body.addWidget(self._build_preview_column(), 0)
        body.addWidget(self._build_controls_scroll(), 1)
        root.addLayout(body, 1)

        root.addLayout(self._build_footer_row())
        self._update_palette_buttons_state()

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

    def _build_ai_background_card(self) -> QFrame:
        ai_card, ai_box = create_section_card(tr("cover_studio.section_ai_bg"))

        top_row = QHBoxLayout()
        top_row.setSpacing(8)
        lbl_style = QLabel(tr("cover_studio.ai_style_label"))
        lbl_style.setObjectName("RowDesc")
        self.combo_ai_style = FormatComboBox()
        self.combo_ai_style.setMinimumWidth(155)
        for style_id, info in AI_STYLES.items():
            lbl = info["name_ru"] if self._lang == "ru" else info["name_en"]
            self.combo_ai_style.addItem(lbl, style_id)
        idx = self.combo_ai_style.findData(self._spec.ai_style)
        if idx >= 0:
            self.combo_ai_style.setCurrentIndex(idx)

        self.btn_ai_prompt = QPushButton(tr("cover_studio.ai_btn_prompt"))
        self.btn_ai_prompt.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_ai_prompt.clicked.connect(self._on_build_ai_prompt)

        self.btn_ai_generate = QPushButton(tr("cover_studio.ai_btn_generate"))
        self.btn_ai_generate.setObjectName("SecondaryButton")
        self.btn_ai_generate.setProperty("variant", "secondary")
        self.btn_ai_generate.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_ai_generate.clicked.connect(self._on_toggle_ai_generate)

        self.btn_ai_clear = QPushButton(tr("cover_studio.ai_btn_clear"))
        self.btn_ai_clear.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_ai_clear.setEnabled(self._ai_bg_image is not None)
        self.btn_ai_clear.clicked.connect(self._on_clear_ai_background)

        top_row.addWidget(lbl_style)
        top_row.addWidget(self.combo_ai_style)
        top_row.addStretch(1)
        top_row.addWidget(self.btn_ai_prompt)
        top_row.addWidget(self.btn_ai_generate)
        top_row.addWidget(self.btn_ai_clear)
        ai_box.addLayout(top_row)

        self.edit_ai_prompt = QLineEdit(self._spec.ai_prompt)
        self.edit_ai_prompt.setPlaceholderText(tr("cover_studio.ai_prompt_placeholder"))
        ai_box.addWidget(self.edit_ai_prompt)

        opts_row = QHBoxLayout()
        opts_row.setSpacing(10)
        lbl_scrim = QLabel(tr("cover_studio.ai_scrim_label"))
        lbl_scrim.setObjectName("RowDesc")
        scrim_default = "0.55"
        if self._ai_scrim_strength <= 0.42:
            scrim_default = "0.35"
        elif self._ai_scrim_strength >= 0.68:
            scrim_default = "0.75"
        self.scrim_selector = PillSelector(
            [
                (tr("cover_studio.ai_scrim_light"), "0.35"),
                (tr("cover_studio.ai_scrim_medium"), "0.55"),
                (tr("cover_studio.ai_scrim_strong"), "0.75"),
            ],
            default=scrim_default,
            callback=self._on_ai_scrim_changed,
            segmented=True,
        )
        for seg_btn in self.scrim_selector._buttons.values():
            seg_btn.setStyleSheet("padding: 0px 10px; min-width: 0px;")

        self.chk_ai_tint = QCheckBox(tr("cover_studio.ai_series_tint"))
        self.chk_ai_tint.setCursor(Qt.CursorShape.PointingHandCursor)
        self.chk_ai_tint.setChecked(float(self._spec.ai_series_tint) > 0.0)
        self.chk_ai_tint.toggled.connect(self._schedule_preview)

        opts_row.addWidget(lbl_scrim)
        opts_row.addWidget(self.scrim_selector)
        opts_row.addSpacing(8)
        opts_row.addWidget(self.chk_ai_tint)
        opts_row.addStretch(1)
        ai_box.addLayout(opts_row)

        self.lbl_ai_status = QLabel("")
        self.lbl_ai_status.setObjectName("RowDesc")
        self.lbl_ai_status.setWordWrap(True)
        ai_box.addWidget(self.lbl_ai_status)
        self._refresh_ai_status_label()
        return ai_card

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

    def _schedule_preview(self, *_args) -> None:
        if self._closing:
            return
        self._debounce_timer.start()

    def _start_thumbnails_worker(self) -> None:
        if self._closing:
            return
        worker = _TemplateThumbnailsWorker(
            list(TEMPLATES.keys()),
            self._selected_palette_id,
            fonts_dir=self._fonts_dir,
            parent=self,
        )
        self._thumb_worker = worker
        worker.thumbnail_ready.connect(self._on_thumbnail_ready)
        worker.finished.connect(self._on_thumb_worker_finished)
        worker.start()

    def _on_thumbnail_ready(self, tpl_id: str, png_bytes: bytes) -> None:
        if self._closing:
            return
        btn = self._template_buttons.get(tpl_id)
        if btn is None:
            return
        pix = QPixmap()
        pix.loadFromData(png_bytes, "PNG")
        if not pix.isNull():
            btn.setIcon(QIcon(pix))

    def _on_thumb_worker_finished(self) -> None:
        worker = self.sender()
        if worker is None:
            return
        if self._thumb_worker is worker:
            self._thumb_worker = None
        try:
            worker.deleteLater()
        except RuntimeError:
            pass

    def _on_preview_worker_finished(self) -> None:
        worker = self.sender()
        if worker is None:
            return
        self._preview_workers.discard(worker)
        try:
            worker.deleteLater()
        except RuntimeError:
            pass

    def _image_ai_status(self):
        from core.ai.capabilities import get_image_status

        return get_image_status(self._app_settings, lang=self._lang)

    def _llm_ai_status(self):
        from core.ai.capabilities import get_llm_status

        return get_llm_status(self._app_settings, lang=self._lang)

    def _ai_is_enabled(self) -> bool:
        return self._image_ai_status().ready

    def _refresh_ai_status_label(self, message: str | None = None) -> None:
        img_st = self._image_ai_status()
        llm_st = self._llm_ai_status()
        if hasattr(self, "btn_ai_generate") and self._ai_gen_worker is None:
            self.btn_ai_generate.setEnabled(img_st.ready)
            self.btn_ai_generate.setCursor(
                Qt.CursorShape.PointingHandCursor if img_st.ready else Qt.CursorShape.ArrowCursor
            )
            self.btn_ai_generate.setToolTip("" if img_st.ready else img_st.message)
        if hasattr(self, "btn_ai_prompt") and self._ai_prompt_worker is None:
            self.btn_ai_prompt.setToolTip(
                ""
                if llm_st.ready
                else tr("cover_studio.ai_tip_prompt_offline", reason=llm_st.message)
            )
        if not hasattr(self, "lbl_ai_status"):
            return
        if message:
            self.lbl_ai_status.setText(message)
            return
        if self._ai_bg_image is not None:
            self.lbl_ai_status.setText(tr("cover_studio.ai_status_active"))
        elif not img_st.ready:
            self.lbl_ai_status.setText(img_st.message)
        else:
            self.lbl_ai_status.setText(tr("cover_studio.ai_status_ready"))

    def _on_ai_scrim_changed(self, value: str) -> None:
        try:
            self._ai_scrim_strength = max(0.0, min(0.95, float(value)))
        except (TypeError, ValueError):
            self._ai_scrim_strength = 0.55
        self._schedule_preview()

    def _on_build_ai_prompt(self) -> None:
        if self._closing or self._ai_prompt_worker is not None:
            return
        style = str(self.combo_ai_style.currentData() or "auto")
        self.btn_ai_prompt.setEnabled(False)
        self.btn_ai_prompt.setText(tr("cover_studio.ai_btn_prompt_busy"))
        self._refresh_ai_status_label(tr("cover_studio.ai_status_prompting"))
        worker = _CoverAiPromptWorker(self._meta, self._app_settings, style, parent=self)
        self._ai_prompt_worker = worker
        worker.prompt_ready.connect(self._on_ai_prompt_ready)
        worker.finished.connect(self._on_ai_prompt_finished)
        worker.start()

    def _on_ai_prompt_ready(self, prompt: str, error: str) -> None:
        if self._closing:
            return
        if prompt:
            self.edit_ai_prompt.setText(prompt)
            self._refresh_ai_status_label()
        elif error:
            self._refresh_ai_status_label(tr("cover_studio.ai_status_error", e=error))

    def _on_ai_prompt_finished(self) -> None:
        worker = self.sender()
        if self._ai_prompt_worker is worker:
            self._ai_prompt_worker = None
        if hasattr(self, "btn_ai_prompt"):
            self.btn_ai_prompt.setEnabled(True)
            self.btn_ai_prompt.setText(tr("cover_studio.ai_btn_prompt"))
        if worker is not None:
            try:
                worker.deleteLater()
            except RuntimeError:
                pass

    def _on_toggle_ai_generate(self) -> None:
        if self._closing:
            return
        if self._ai_gen_worker is not None:
            try:
                self._ai_gen_worker.cancel()
            except RuntimeError:
                pass
            self._refresh_ai_status_label(tr("cover_studio.ai_status_cancelled"))
            return
        img_st = self._image_ai_status()
        if not img_st.ready:
            self._refresh_ai_status_label(img_st.message)
            return
        style = str(self.combo_ai_style.currentData() or "auto")
        prompt = self.edit_ai_prompt.text().strip()
        if not prompt:
            prompt = build_cover_prompt(self._meta, app_settings=self._app_settings, style=style, use_llm=False)
            self.edit_ai_prompt.setText(prompt)
        seed = derive_series_seed(self._meta.series, self._meta.title)
        cache_path = self._ai_cache_path or resolve_ai_cache_path(None)
        self._ai_cache_path = cache_path
        self.btn_ai_generate.setText(tr("cover_studio.ai_btn_cancel"))
        self.btn_ai_prompt.setEnabled(False)
        self._refresh_ai_status_label(tr("cover_studio.ai_status_generating"))
        worker = _CoverAiGenWorker(
            prompt,
            self._app_settings,
            seed=seed,
            style=style,
            cache_path=cache_path,
            parent=self,
        )
        self._ai_gen_worker = worker
        worker.generated.connect(self._on_ai_generated)
        worker.finished.connect(self._on_ai_gen_finished)
        worker.start()

    def _on_ai_generated(self, png_bytes: bytes, cache_key: str, cancelled: bool, error: str) -> None:
        if self._closing:
            return
        if cancelled:
            self._refresh_ai_status_label(tr("cover_studio.ai_status_cancelled"))
            return
        if error or not png_bytes:
            self._refresh_ai_status_label(tr("cover_studio.ai_status_error", e=error or "empty image"))
            return
        try:
            with Image.open(io.BytesIO(png_bytes)) as img:
                self._ai_bg_image = img.convert("RGB")
            self._ai_bg_cache_key = cache_key
            self.btn_ai_clear.setEnabled(True)
            self._refresh_ai_status_label()
            self._update_preview_now()
        except Exception as e:
            self._refresh_ai_status_label(tr("cover_studio.ai_status_error", e=e))

    def _on_ai_gen_finished(self) -> None:
        worker = self.sender()
        if self._ai_gen_worker is worker:
            self._ai_gen_worker = None
        if hasattr(self, "btn_ai_generate"):
            self.btn_ai_generate.setText(tr("cover_studio.ai_btn_generate"))
        if hasattr(self, "btn_ai_prompt"):
            self.btn_ai_prompt.setEnabled(True)
        if worker is not None:
            try:
                worker.deleteLater()
            except RuntimeError:
                pass

    def _on_clear_ai_background(self) -> None:
        self._ai_bg_image = None
        self._ai_bg_cache_key = ""
        self.btn_ai_clear.setEnabled(False)
        self._refresh_ai_status_label()
        self._update_preview_now()

    def _stop_preview_timer(self) -> None:
        from core.workers import stop_qthread_safely

        self._closing = True
        if self._debounce_timer.isActive():
            self._debounce_timer.stop()
        workers: list[tuple[str, QThread]] = [("_CoverPreviewWorker", w) for w in self._preview_workers]
        if self._thumb_worker is not None:
            workers.append(("_TemplateThumbnailsWorker", self._thumb_worker))
        if self._ai_prompt_worker is not None:
            workers.append(("_CoverAiPromptWorker", self._ai_prompt_worker))
        if self._ai_gen_worker is not None:
            workers.append(("_CoverAiGenWorker", self._ai_gen_worker))
        self._preview_workers.clear()
        self._thumb_worker = None
        self._ai_prompt_worker = None
        self._ai_gen_worker = None

        for label, worker in workers:
            stopped = stop_qthread_safely(worker, timeout_ms=250, label=label)
            if stopped:
                try:
                    worker.setParent(None)
                    worker.deleteLater()
                except RuntimeError:
                    pass

    def done(self, result: int) -> None:
        self._stop_preview_timer()
        super().done(result)

    def closeEvent(self, event) -> None:
        self._stop_preview_timer()
        super().closeEvent(event)

    def get_spec(self) -> CoverSpec:
        """Возвращает текущую конфигурацию CoverSpec из виджетов диалога."""
        selected_font = self.combo_font.currentText().strip() or "PT Astra Serif"
        subtitle = self.edit_subtitle.text().strip() if self.edit_subtitle is not None else ""
        ai_prompt = self.edit_ai_prompt.text().strip() if hasattr(self, "edit_ai_prompt") else self._spec.ai_prompt
        ai_style = str(self.combo_ai_style.currentData() or "auto") if hasattr(self, "combo_ai_style") else self._spec.ai_style
        ai_tint = 0.15 if (hasattr(self, "chk_ai_tint") and self.chk_ai_tint.isChecked()) else 0.0
        return CoverSpec(
            template_id=self._spec.template_id,
            palette_id="auto_series" if self.chk_auto_series.isChecked() else self._selected_palette_id,
            custom_bg=self._spec.custom_bg,
            custom_fg=self._spec.custom_fg,
            custom_accent=self._spec.custom_accent,
            title_font=selected_font,
            meta_font=selected_font,
            show_author=self.chk_author.isChecked(),
            show_series=self.chk_series.isChecked(),
            show_series_number=self.chk_num.isChecked(),
            show_genre_badge=self.chk_genre.isChecked(),
            custom_subtitle=subtitle,
            eink_profile=self._spec.eink_profile,
            output_size=self._spec.output_size,
            output_format=self._spec.output_format,
            jpeg_quality=self._spec.jpeg_quality,
            ai_bg_cache_key=self._ai_bg_cache_key,
            ai_prompt=ai_prompt,
            ai_style=ai_style,
            ai_scrim_strength=self._ai_scrim_strength,
            ai_series_tint=ai_tint,
        )

    def get_apply_mode(self) -> str:
        """Возвращает 'all' или 'missing_only'."""
        return self._apply_mode

    def get_rendered_cover(self) -> tuple[bytes, str]:
        """Возвращает последнюю сгенерированную обложку ``(bytes, mime_type)``."""
        spec = self.get_spec()
        if not self._rendered_bytes or self._rendered_spec != spec:
            self._rendered_bytes = render_cover_bytes(
                self._meta,
                spec,
                fonts_dir=self._fonts_dir,
                ai_bg_image=self._ai_bg_image,
                ai_cache_path=self._ai_cache_path,
            )
            self._rendered_spec = spec
        mime = "image/png" if spec.output_format.upper() == "PNG" else "image/jpeg"
        return self._rendered_bytes, mime

    def _update_preview_now(self) -> None:
        if self._closing:
            return
        self._render_gen += 1
        gen = self._render_gen
        spec = self.get_spec()
        for prev in list(self._preview_workers):
            try:
                prev.requestInterruption()
            except RuntimeError:
                pass
        worker = _CoverPreviewWorker(
            gen,
            self._meta,
            spec,
            self._preview_eink_mode,
            fonts_dir=self._fonts_dir,
            ai_bg_image=self._ai_bg_image,
            ai_cache_path=self._ai_cache_path,
            parent=self,
        )
        self._preview_workers.add(worker)
        worker.rendered.connect(self._on_preview_rendered)
        worker.finished.connect(self._on_preview_worker_finished)
        worker.start()

    def _on_preview_rendered(
        self,
        gen: int,
        rendered_bytes: bytes,
        preview_bytes: bytes,
        spec: CoverSpec,
    ) -> None:
        if self._closing or gen != self._render_gen:
            return
        self._rendered_bytes = rendered_bytes
        self._rendered_spec = spec
        pix = QPixmap()
        pix.loadFromData(preview_bytes)
        if not pix.isNull():
            scaled = pix.scaled(
                self.preview_label.size(),
                Qt.AspectRatioMode.KeepAspectRatio,
                Qt.TransformationMode.SmoothTransformation,
            )
            self.preview_label.setPixmap(scaled)

        w, h = spec.output_size
        size_txt = _format_bytes_human(len(self._rendered_bytes))
        self.lbl_preview_info.setText(f"{w} × {h} px · {spec.output_format} · {size_txt}")

    def _accept_with_mode(self, mode: str) -> None:
        self._apply_mode = mode
        if self._debounce_timer.isActive():
            self._debounce_timer.stop()
        self.accept()


class CoverStudioBatchWorker(QThread):
    """Фоновый поток пакетной генерации обложек Cover Studio с прогрессом и отменой."""

    progress = pyqtSignal(int, int, str)
    finished_batch = pyqtSignal(list, bool, object)

    def __init__(
        self,
        tasks,
        spec: CoverSpec,
        *,
        fonts_dir: Path | str | None = None,
        ai_cache_path: Path | str | None = None,
        single_book: bool = False,
        parent=None,
    ):
        super().__init__(parent)
        self._tasks = list(tasks or [])
        self._spec = spec
        self._fonts_dir = fonts_dir
        self._ai_cache_path = ai_cache_path
        self._single_book = bool(single_book)
        self._cancel_event = threading.Event()

    def cancel(self) -> None:
        self._cancel_event.set()
        self.requestInterruption()

    def is_cancelled(self) -> bool:
        return self._cancel_event.is_set() or self.isInterruptionRequested()

    def run(self) -> None:
        mime = "image/png" if self._spec.output_format.upper() == "PNG" else "image/jpeg"
        eff_spec = (
            self._spec
            if self._single_book
            else CoverSpec(**{**self._spec.__dict__, "custom_subtitle": ""})
        )
        changes = []
        total = len(self._tasks)
        try:
            for idx, (item_id, label, meta, before) in enumerate(self._tasks, start=1):
                if self.is_cancelled():
                    self.finished_batch.emit([], True, None)
                    return
                self.progress.emit(idx, total, label)
                cover_bytes = render_cover_bytes(
                    meta,
                    eff_spec,
                    fonts_dir=self._fonts_dir,
                    ai_cache_path=self._ai_cache_path,
                )
                if self.is_cancelled():
                    self.finished_batch.emit([], True, None)
                    return
                after = {
                    **before,
                    "cover_bytes": cover_bytes,
                    "cover_mime": mime,
                    "cover_modified": True,
                }
                if before != after:
                    changes.append({"item_id": item_id, "before": before, "after": after})
            self.finished_batch.emit(changes, False, None)
        except Exception as e:
            self.finished_batch.emit([], self.is_cancelled(), e)


def _prepare_cover_studio_tasks(target, item_ids, *, only_missing: bool, lang: str):
    tasks = []
    for item_id in item_ids:
        data = target.files_data.get(item_id)
        if not data:
            continue
        if only_missing and data.get("cover_bytes"):
            continue
        meta = CoverMetadata.from_book_data(data, lang=lang)
        before = snapshot_book_state(data)
        label = data.get("display_name") or meta.title or str(item_id)
        tasks.append((item_id, label, meta, before))
    return tasks


def apply_cover_studio_to_books(
    target,
    item_ids,
    spec: CoverSpec,
    *,
    only_missing: bool = False,
    fonts_dir: Path | str | None = None,
    ai_cache_path: Path | str | None = None,
    undo_text: str | None = None,
    background: bool = False,
    on_finished=None,
):
    """Генерирует обложки для списка ``item_ids`` и применяет их одной командой ``UpdateBooksCommand``.

    При ``background=True`` запускает ``CoverStudioBatchWorker`` в фоновом потоке с индикацией прогресса
    и возможностью отмены, возвращая экземпляр воркера (или ``None``, если задач нет).
    При ``background=False`` выполняет синхронно и возвращает количество обновлённых книг.
    """
    lang = LOCALE.lang_code or "ru"
    tasks = _prepare_cover_studio_tasks(target, item_ids, only_missing=only_missing, lang=lang)

    if not background:
        mime = "image/png" if spec.output_format.upper() == "PNG" else "image/jpeg"
        eff_spec = spec if len(item_ids) == 1 else CoverSpec(**{**spec.__dict__, "custom_subtitle": ""})
        changes = []
        for item_id, _label, meta, before in tasks:
            cover_bytes = render_cover_bytes(
                meta,
                eff_spec,
                fonts_dir=fonts_dir,
                ai_cache_path=ai_cache_path,
            )
            after = {
                **before,
                "cover_bytes": cover_bytes,
                "cover_mime": mime,
                "cover_modified": True,
            }
            if before != after:
                changes.append({"item_id": item_id, "before": before, "after": after})
        if changes:
            label = undo_text or tr("converter.undo_cover_studio", count=len(changes))
            target.undo_stack.push(UpdateBooksCommand(target, changes, label))
        if on_finished is not None:
            on_finished(len(changes), False)
        return len(changes)

    if not tasks:
        if on_finished is not None:
            on_finished(0, False)
        return None

    from ui.dialogs.common import show_themed_message
    from ui.dialogs.progress import ImportProgressDialog

    existing = getattr(target, "_bg_task_worker", None)
    if existing is not None:
        try:
            if existing.isRunning():
                if isinstance(target, QWidget):
                    show_themed_message(target, tr("common.warning"), tr("common.busy_workers_warning"), "warning")
                return None
        except RuntimeError:
            pass

    parent_w = target if isinstance(target, QWidget) else None
    worker = CoverStudioBatchWorker(
        tasks,
        spec,
        fonts_dir=fonts_dir,
        ai_cache_path=ai_cache_path,
        single_book=(len(item_ids) == 1),
        parent=parent_w,
    )
    target._bg_task_worker = worker

    prog_dlg = None
    dlg_timer = None
    if parent_w is not None:
        prog_dlg = ImportProgressDialog(
            parent_w,
            title=tr("converter.cover_studio_progress_title"),
            initial_status=tr("converter.cover_studio_progress_running"),
            cancelling_text=tr("converter.progress_stopping"),
            progress_key="converter.progress_item",
            icon="palette",
        )
        target._bg_progress_dlg = prog_dlg
        worker.progress.connect(prog_dlg.update_progress)
        prog_dlg.cancel_requested.connect(worker.cancel)
        dlg_timer = QTimer(parent_w)
        dlg_timer.setSingleShot(True)
        target._bg_progress_timer = dlg_timer

        def _show_dlg(w=worker, d=prog_dlg):
            try:
                if w.isRunning() and not d.isVisible():
                    d.open()
            except RuntimeError:
                pass

        dlg_timer.timeout.connect(_show_dlg)
        dlg_timer.start(180)

    def _on_done(changes, cancelled, error, w=worker, d=prog_dlg, tm=dlg_timer):
        if getattr(target, "_bg_task_worker", None) is w:
            target._bg_task_worker = None
        if tm is not None:
            try:
                if tm.isActive():
                    tm.stop()
            except RuntimeError:
                pass
        if d is not None:
            if getattr(target, "_bg_progress_dlg", None) is d:
                target._bg_progress_dlg = None
            try:
                d.finish_and_close()
                d.deleteLater()
            except RuntimeError:
                pass
        if getattr(target, "_closing", False):
            return
        if error is not None:
            if parent_w is not None:
                show_themed_message(parent_w, tr("common.error"), tr("converter.err_update_cover", e=error), "error")
            if on_finished is not None:
                on_finished(0, False)
            return
        applied = 0
        if not cancelled and changes:
            live_changes = [ch for ch in changes if ch["item_id"] in target.files_data]
            if live_changes:
                label = undo_text or tr("converter.undo_cover_studio", count=len(live_changes))
                target.undo_stack.push(UpdateBooksCommand(target, live_changes, label))
                applied = len(live_changes)
        if on_finished is not None:
            on_finished(applied, bool(cancelled))

    worker.finished_batch.connect(_on_done)
    worker.finished.connect(worker.deleteLater)
    worker.start()
    return worker
