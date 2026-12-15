"""Страница Библиотеки: сворачиваемая панель источников (INPX + Литрес/OPDS) и рабочие экраны."""

from PyQt6.QtCore import QObject, Qt, pyqtSignal
from PyQt6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QComboBox,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QListWidget,
    QProgressBar,
    QPushButton,
    QSizePolicy,
    QSplitter,
    QStackedWidget,
    QTextBrowser,
    QTreeWidget,
    QVBoxLayout,
    QWidget,
)

from core.i18n import tr
from ui.dialogs.common import ItemViewCheckboxProxyStyle
from ui.svg_icons import SvgIconButton, SvgTextButton
from ui.theme import BadgeButton, FormatComboBox, PillSelector

LIB_SOURCE_VIEW_LOCAL = 0
LIB_SOURCE_VIEW_ONLINE = 1
LIB_SOURCE_VIEW_EMPTY = 2


class StarRatingWidget(QWidget):
    """Компактный интерактивный виджет оценки 1–5 звёзд (повторный клик снимает оценку)."""

    rating_changed = pyqtSignal(object)

    def __init__(self, parent=None):
        super().__init__(parent)
        self._rating = None
        self._buttons = []
        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(1)
        self.setToolTip(tr("library.rating_tooltip"))
        for idx in range(1, 6):
            btn = QPushButton("☆")
            btn.setObjectName("StarRatingBtn")
            btn.setFlat(True)
            btn.setFixedSize(20, 22)
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            btn.clicked.connect(lambda _chk=False, val=idx: self._on_star_clicked(val))
            lay.addWidget(btn)
            self._buttons.append(btn)
        self._refresh_stars()

    def rating(self):
        return self._rating

    def set_rating(self, value, emit=False):
        norm = None
        if value is not None:
            try:
                v = int(value)
                if 1 <= v <= 5:
                    norm = v
            except (TypeError, ValueError):
                norm = None
        self._rating = norm
        self._refresh_stars()
        if emit:
            self.rating_changed.emit(self._rating)

    def _on_star_clicked(self, val):
        new_val = None if self._rating == val else val
        self.set_rating(new_val, emit=True)

    def _refresh_stars(self):
        r = self._rating or 0
        for i, btn in enumerate(self._buttons, start=1):
            active = i <= r
            btn.setText("★" if active else "☆")
            btn.setProperty("active", active)
            btn.style().unpolish(btn)
            btn.style().polish(btn)
            btn.update()


_ALPHA_ROW_RU = list("АБВГДЕЁЖЗИЙКЛМНОПРСТУФХЦЧШЩЪЫЬЭЮЯ")
_ALPHA_ROW_EN = ["*", "#"] + list("ABCDEFGHIJKLMNOPQRSTUVWXYZ")


def _build_online_library_view(win):
    online_page = QWidget()
    online_lay = QVBoxLayout(online_page)
    online_lay.setContentsMargins(0, 0, 0, 0)
    online_lay.setSpacing(10)

    # 1. Заголовок активного сетевого источника и действия
    hdr_card = QFrame()
    hdr_card.setObjectName("SectionCard")
    hdr_lay = QVBoxLayout(hdr_card)
    hdr_lay.setContentsMargins(12, 8, 12, 8)
    hdr_lay.setSpacing(4)

    top_row = QHBoxLayout()
    top_row.setContentsMargins(0, 0, 0, 0)
    top_row.setSpacing(8)

    win.online_lib_title_lbl = QLabel("")
    win.online_lib_title_lbl.setObjectName("RowTitle")
    top_row.addWidget(win.online_lib_title_lbl, 1)

    win.online_lib_sync_btn = QPushButton(tr("online_lib.btn_sync"))
    win.online_lib_sync_btn.setObjectName("AccentButton")
    win.online_lib_sync_btn.setProperty("variant", "primary")
    win.online_lib_sync_btn.setCursor(Qt.CursorShape.PointingHandCursor)
    win.online_lib_sync_btn.clicked.connect(win._sync_active_online_source)
    top_row.addWidget(win.online_lib_sync_btn)

    win.online_lib_folder_btn = QPushButton(tr("online_lib.btn_open_folder"))
    win.online_lib_folder_btn.setObjectName("SecondaryButton")
    win.online_lib_folder_btn.setProperty("variant", "secondary")
    win.online_lib_folder_btn.setCursor(Qt.CursorShape.PointingHandCursor)
    win.online_lib_folder_btn.clicked.connect(win._open_active_online_folder)
    top_row.addWidget(win.online_lib_folder_btn)

    win.online_lib_lan_opds_btn = QPushButton(tr("library.btn_lan_opds"))
    win.online_lib_lan_opds_btn.setObjectName("SecondaryButton")
    win.online_lib_lan_opds_btn.setProperty("variant", "secondary")
    win.online_lib_lan_opds_btn.setCursor(Qt.CursorShape.PointingHandCursor)
    win.online_lib_lan_opds_btn.setToolTip(tr("library.btn_lan_opds_tip"))
    win.online_lib_lan_opds_btn.clicked.connect(lambda: win.open_lan_server_dialog(initial_mode="opds"))
    top_row.addWidget(win.online_lib_lan_opds_btn)

    win.online_lib_edit_btn = QPushButton(tr("online_lib.btn_edit"))
    win.online_lib_edit_btn.setCursor(Qt.CursorShape.PointingHandCursor)
    win.online_lib_edit_btn.clicked.connect(win._edit_active_online_source)
    top_row.addWidget(win.online_lib_edit_btn)

    win.online_lib_delete_btn = QPushButton(tr("online_lib.btn_delete"))
    win.online_lib_delete_btn.setObjectName("DangerBtn")
    win.online_lib_delete_btn.setCursor(Qt.CursorShape.PointingHandCursor)
    win.online_lib_delete_btn.clicked.connect(win._delete_active_online_source)
    top_row.addWidget(win.online_lib_delete_btn)

    hdr_lay.addLayout(top_row)

    status_row = QHBoxLayout()
    status_row.setContentsMargins(0, 0, 0, 0)
    status_row.setSpacing(8)

    win.online_lib_status_lbl = QLabel(tr("online_lib.status_not_synced"))
    win.online_lib_status_lbl.setObjectName("RowDesc")
    win.online_lib_status_lbl.setWordWrap(True)
    status_row.addWidget(win.online_lib_status_lbl, 1)

    win.online_lib_progress_bar = QProgressBar()
    win.online_lib_progress_bar.setFixedWidth(180)
    win.online_lib_progress_bar.setTextVisible(False)
    win.online_lib_progress_bar.setVisible(False)
    status_row.addWidget(win.online_lib_progress_bar)

    win.online_lib_cancel_btn = QPushButton(tr("common.cancel"))
    win.online_lib_cancel_btn.setCursor(Qt.CursorShape.PointingHandCursor)
    win.online_lib_cancel_btn.setVisible(False)
    win.online_lib_cancel_btn.clicked.connect(win._cancel_online_library_task)
    status_row.addWidget(win.online_lib_cancel_btn)

    hdr_lay.addLayout(status_row)
    online_lay.addWidget(hdr_card)

    # 2. Поиск, фильтр статуса и счётчик
    flt_row = QHBoxLayout()
    flt_row.setContentsMargins(0, 0, 0, 0)
    flt_row.setSpacing(8)

    win.online_lib_search_edit = QLineEdit()
    win.online_lib_search_edit.setPlaceholderText(tr("online_lib.ph_search"))
    win.online_lib_search_edit.setClearButtonEnabled(True)
    win.online_lib_search_edit.textChanged.connect(lambda _t: win._refresh_online_books_view())
    if isinstance(win, QObject):
        win.online_lib_search_edit.installEventFilter(win)
    flt_row.addWidget(win.online_lib_search_edit, 1)

    win.online_lib_status_filter = FormatComboBox()
    win.online_lib_status_filter.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToContents)
    for label_key, val in (
        ("online_lib.filter_all", "all"),
        ("online_lib.filter_downloaded", "downloaded"),
        ("online_lib.filter_cloud", "cloud"),
        ("online_lib.filter_drm", "drm"),
        ("online_lib.filter_on_reader", "on_reader"),
    ):
        win.online_lib_status_filter.addItem(tr(label_key), val)
    win.online_lib_status_filter.currentIndexChanged.connect(lambda _idx: win._refresh_online_books_view())
    flt_row.addWidget(win.online_lib_status_filter)

    win.online_lib_reading_filter = FormatComboBox()
    win.online_lib_reading_filter.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToContents)
    for label_key, val in (
        ("library.filter_status_all", "all"),
        ("library.filter_status_unread", "unread"),
        ("library.filter_status_want", "want"),
        ("library.filter_status_reading", "reading"),
        ("library.filter_status_read", "read"),
        ("library.filter_status_dropped", "dropped"),
    ):
        win.online_lib_reading_filter.addItem(tr(label_key), val)
    win.online_lib_reading_filter.currentIndexChanged.connect(lambda _idx: win._refresh_online_books_view())
    flt_row.addWidget(win.online_lib_reading_filter)

    win.online_lib_shelf_filter = FormatComboBox()
    win.online_lib_shelf_filter.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToContents)
    win.online_lib_shelf_filter.setMaximumWidth(180)
    win.online_lib_shelf_filter.addItem(tr("library.filter_shelf_all"), None)
    win.online_lib_shelf_filter.currentIndexChanged.connect(lambda _idx: win._refresh_online_books_view())
    win.online_lib_shelf_filter.setVisible(False)
    flt_row.addWidget(win.online_lib_shelf_filter)

    win.online_lib_count_lbl = QLabel("")
    win.online_lib_count_lbl.setObjectName("RowDesc")
    flt_row.addWidget(win.online_lib_count_lbl)

    online_lay.addLayout(flt_row)

    # 3. Вертикальный сплиттер: сверху таблица книг, снизу карточка описания и обложка
    win.online_lib_splitter = QSplitter(Qt.Orientation.Vertical)
    win.online_lib_splitter.setChildrenCollapsible(False)
    win.online_lib_splitter.setHandleWidth(6)

    win.online_lib_tree = QTreeWidget()
    win.online_lib_tree_style = ItemViewCheckboxProxyStyle("Fusion")
    win.online_lib_tree_style.setParent(win.online_lib_tree)
    win.online_lib_tree.setStyle(win.online_lib_tree_style)
    win.online_lib_tree.setColumnCount(5)
    win.online_lib_tree.setHeaderLabels(tr("online_lib.tree_columns"))
    win.online_lib_tree.setRootIsDecorated(False)
    win.online_lib_tree.setAlternatingRowColors(False)
    win.online_lib_tree.setUniformRowHeights(True)
    win.online_lib_tree.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
    win.online_lib_tree.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
    win.online_lib_tree.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
    win.online_lib_tree.customContextMenuRequested.connect(win._show_online_tree_context_menu)
    win.online_lib_tree.itemChanged.connect(win._on_online_book_item_changed)
    win.online_lib_tree.currentItemChanged.connect(win._on_online_book_current_changed)
    win.online_lib_tree.itemSelectionChanged.connect(win._update_online_selection_buttons)

    ohdr = win.online_lib_tree.header()
    ohdr.setStretchLastSection(False)
    ohdr.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
    ohdr.setSectionResizeMode(1, QHeaderView.ResizeMode.Interactive)
    ohdr.setSectionResizeMode(2, QHeaderView.ResizeMode.Interactive)
    ohdr.setSectionResizeMode(3, QHeaderView.ResizeMode.ResizeToContents)
    ohdr.setSectionResizeMode(4, QHeaderView.ResizeMode.ResizeToContents)
    win.online_lib_tree.setColumnWidth(1, 180)
    win.online_lib_tree.setColumnWidth(2, 170)
    win.online_lib_splitter.addWidget(win.online_lib_tree)

    # Нижняя карточка превью: трекер + описание/аннотация (слева) + обложка (справа)
    win.online_lib_details_frame = QFrame()
    win.online_lib_details_frame.setObjectName("SectionCard")
    odet_lay = QHBoxLayout(win.online_lib_details_frame)
    odet_lay.setContentsMargins(12, 10, 12, 10)
    odet_lay.setSpacing(12)

    odet_left = QVBoxLayout()
    odet_left.setContentsMargins(0, 0, 0, 0)
    odet_left.setSpacing(8)

    win.online_lib_tracker_bar = QWidget()
    otbar_lay = QHBoxLayout(win.online_lib_tracker_bar)
    otbar_lay.setContentsMargins(0, 0, 0, 0)
    otbar_lay.setSpacing(8)

    lbl_otr_st = QLabel(tr("library.lbl_tracker_status"))
    lbl_otr_st.setObjectName("RowDesc")
    otbar_lay.addWidget(lbl_otr_st)

    win.online_lib_tracker_status_combo = FormatComboBox()
    win.online_lib_tracker_status_combo.setMinimumWidth(140)
    for label_key, val in (
        ("library.status_none", ""),
        ("library.status_want", "want"),
        ("library.status_reading", "reading"),
        ("library.status_read", "read"),
        ("library.status_dropped", "dropped"),
    ):
        win.online_lib_tracker_status_combo.addItem(tr(label_key), val)
    win.online_lib_tracker_status_combo.currentIndexChanged.connect(
        lambda _idx: win._on_online_card_status_changed()
    )
    otbar_lay.addWidget(win.online_lib_tracker_status_combo)

    win.online_lib_tracker_rating = StarRatingWidget()
    win.online_lib_tracker_rating.rating_changed.connect(win._on_online_card_rating_changed)
    otbar_lay.addWidget(win.online_lib_tracker_rating)

    win.online_lib_tracker_shelves_btn = BadgeButton(tr("library.btn_shelves"))
    win.online_lib_tracker_shelves_btn.setObjectName("SecondaryButton")
    win.online_lib_tracker_shelves_btn.setProperty("variant", "secondary")
    win.online_lib_tracker_shelves_btn.setCursor(Qt.CursorShape.PointingHandCursor)
    win.online_lib_tracker_shelves_btn.clicked.connect(win._on_online_card_shelves_clicked)
    otbar_lay.addWidget(win.online_lib_tracker_shelves_btn)

    win.online_lib_tracker_note_edit = QLineEdit()
    win.online_lib_tracker_note_edit.setPlaceholderText(tr("library.ph_user_note"))
    win.online_lib_tracker_note_edit.setClearButtonEnabled(True)
    win.online_lib_tracker_note_edit.textEdited.connect(win._on_online_card_note_edited)
    win.online_lib_tracker_note_edit.editingFinished.connect(win._flush_online_card_note_save)
    otbar_lay.addWidget(win.online_lib_tracker_note_edit, 1)

    win.online_lib_tracker_bar.setEnabled(False)
    odet_left.addWidget(win.online_lib_tracker_bar)

    win.online_lib_book_details = QTextBrowser()
    win.online_lib_book_details.setOpenLinks(False)
    win.online_lib_book_details.setReadOnly(True)
    win.online_lib_book_details.setFrameShape(QFrame.Shape.NoFrame)
    odet_left.addWidget(win.online_lib_book_details, 1)

    odet_lay.addLayout(odet_left, 1)

    win.online_lib_book_cover = QLabel(tr("library.cover_placeholder"))
    win.online_lib_book_cover.setAlignment(Qt.AlignmentFlag.AlignCenter)
    win.online_lib_book_cover.setMinimumWidth(150)
    win.online_lib_book_cover.setMaximumWidth(220)
    win.online_lib_book_cover.setWordWrap(True)
    win.online_lib_book_cover.setObjectName("RowDesc")
    odet_lay.addWidget(win.online_lib_book_cover)

    win.online_lib_splitter.addWidget(win.online_lib_details_frame)
    win.online_lib_splitter.setSizes([360, 210])
    online_lay.addWidget(win.online_lib_splitter, 1)

    # 4. Нижняя панель действий (скачивание и отправка в конвертер)
    bot_row = QHBoxLayout()
    bot_row.setContentsMargins(0, 0, 0, 0)
    bot_row.setSpacing(8)

    win.online_lib_clear_checks_btn = BadgeButton(tr("library.btn_clear_checks"))
    win.online_lib_clear_checks_btn.setObjectName("SecondaryButton")
    win.online_lib_clear_checks_btn.setProperty("variant", "secondary")
    win.online_lib_clear_checks_btn.setCursor(Qt.CursorShape.PointingHandCursor)
    win.online_lib_clear_checks_btn.setVisible(False)
    win.online_lib_clear_checks_btn.clicked.connect(win._clear_online_checked_books)
    bot_row.addWidget(win.online_lib_clear_checks_btn)

    win.online_lib_select_undownloaded_btn = QPushButton(tr("online_lib.btn_select_undownloaded"))
    win.online_lib_select_undownloaded_btn.setObjectName("SecondaryButton")
    win.online_lib_select_undownloaded_btn.setProperty("variant", "secondary")
    win.online_lib_select_undownloaded_btn.setCursor(Qt.CursorShape.PointingHandCursor)
    win.online_lib_select_undownloaded_btn.setToolTip(tr("online_lib.tip_select_undownloaded"))
    win.online_lib_select_undownloaded_btn.setEnabled(False)
    win.online_lib_select_undownloaded_btn.clicked.connect(win._select_all_undownloaded_online_books)
    bot_row.addWidget(win.online_lib_select_undownloaded_btn)

    win.online_lib_export_html_btn = QPushButton(tr("online_lib.btn_export_html"))
    win.online_lib_export_html_btn.setObjectName("SecondaryButton")
    win.online_lib_export_html_btn.setProperty("variant", "secondary")
    win.online_lib_export_html_btn.setCursor(Qt.CursorShape.PointingHandCursor)
    win.online_lib_export_html_btn.setToolTip(tr("online_lib.tip_export_html"))
    win.online_lib_export_html_btn.setEnabled(False)
    win.online_lib_export_html_btn.clicked.connect(win._export_undownloaded_online_books_html)
    bot_row.addWidget(win.online_lib_export_html_btn)

    bot_row.addStretch(1)

    win.online_lib_download_sel_btn = BadgeButton(tr("online_lib.btn_download_sel"))
    win.online_lib_download_sel_btn.setObjectName("AccentButton")
    win.online_lib_download_sel_btn.setProperty("variant", "primary")
    win.online_lib_download_sel_btn.setCursor(Qt.CursorShape.PointingHandCursor)
    win.online_lib_download_sel_btn.setEnabled(False)
    win.online_lib_download_sel_btn.clicked.connect(win._download_selected_online_books)
    bot_row.addWidget(win.online_lib_download_sel_btn)

    win.online_lib_download_all_btn = QPushButton(tr("online_lib.btn_download_all"))
    win.online_lib_download_all_btn.setObjectName("SecondaryButton")
    win.online_lib_download_all_btn.setProperty("variant", "secondary")
    win.online_lib_download_all_btn.setCursor(Qt.CursorShape.PointingHandCursor)
    win.online_lib_download_all_btn.clicked.connect(win._download_all_online_books)
    bot_row.addWidget(win.online_lib_download_all_btn)

    win.online_lib_add_conv_btn = BadgeButton(tr("library.btn_add_to_converter_empty"))
    win.online_lib_add_conv_btn.setObjectName("SecondaryButton")
    win.online_lib_add_conv_btn.setProperty("variant", "secondary")
    win.online_lib_add_conv_btn.setCursor(Qt.CursorShape.PointingHandCursor)
    win.online_lib_add_conv_btn.setEnabled(False)
    win.online_lib_add_conv_btn.clicked.connect(win._add_online_books_to_converter)
    bot_row.addWidget(win.online_lib_add_conv_btn)

    win.online_lib_send_reader_btn = BadgeButton(tr("library.btn_send_to_reader_empty"))
    win.online_lib_send_reader_btn.setObjectName("SecondaryButton")
    win.online_lib_send_reader_btn.setProperty("variant", "secondary")
    win.online_lib_send_reader_btn.setCursor(Qt.CursorShape.PointingHandCursor)
    win.online_lib_send_reader_btn.setToolTip(tr("library.btn_send_to_reader_tip"))
    win.online_lib_send_reader_btn.setEnabled(False)
    win.online_lib_send_reader_btn.clicked.connect(win._send_online_books_to_reader)
    bot_row.addWidget(win.online_lib_send_reader_btn)

    online_lay.addLayout(bot_row)
    return online_page


def _build_empty_library_view(win):
    empty_page = QWidget()
    outer = QVBoxLayout(empty_page)
    outer.setContentsMargins(0, 0, 0, 0)
    outer.addStretch(1)

    card = QFrame()
    card.setObjectName("SectionCard")
    card.setMaximumWidth(520)
    card_lay = QVBoxLayout(card)
    card_lay.setContentsMargins(24, 24, 24, 24)
    card_lay.setSpacing(12)

    title_lbl = QLabel(tr("online_lib.empty_title"))
    title_lbl.setObjectName("RowTitle")
    title_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
    card_lay.addWidget(title_lbl)

    desc_lbl = QLabel(tr("online_lib.empty_desc"))
    desc_lbl.setObjectName("RowDesc")
    desc_lbl.setWordWrap(True)
    desc_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
    card_lay.addWidget(desc_lbl)

    btn_row = QHBoxLayout()
    btn_row.setSpacing(10)
    btn_row.addStretch(1)

    win.lib_empty_add_btn = QPushButton(tr("online_lib.btn_add_source"))
    win.lib_empty_add_btn.setObjectName("AccentButton")
    win.lib_empty_add_btn.setProperty("variant", "primary")
    win.lib_empty_add_btn.setCursor(Qt.CursorShape.PointingHandCursor)
    win.lib_empty_add_btn.clicked.connect(win._add_online_library_source)
    btn_row.addWidget(win.lib_empty_add_btn)

    win.lib_empty_import_btn = QPushButton(tr("online_lib.btn_import_config"))
    win.lib_empty_import_btn.setObjectName("SecondaryButton")
    win.lib_empty_import_btn.setProperty("variant", "secondary")
    win.lib_empty_import_btn.setCursor(Qt.CursorShape.PointingHandCursor)
    win.lib_empty_import_btn.clicked.connect(win._import_libraries_config_clicked)
    btn_row.addWidget(win.lib_empty_import_btn)

    btn_row.addStretch(1)
    card_lay.addLayout(btn_row)

    center_row = QHBoxLayout()
    center_row.addStretch(1)
    center_row.addWidget(card)
    center_row.addStretch(1)
    outer.addLayout(center_row)
    outer.addStretch(1)
    return empty_page


def build_library_page(win, parent):
    root_layout = QHBoxLayout(parent)
    root_layout.setContentsMargins(0, 0, 0, 0)
    root_layout.setSpacing(10)

    # --- Сворачиваемое левое меню источников (INPX / FLibrary 7z / Папки / Сетевые библиотеки) ---
    win.lib_source_rail = QFrame()
    win.lib_source_rail.setObjectName("LibrarySourceRail")
    win.lib_source_rail.setFixedWidth(192)
    rail_lay = QVBoxLayout(win.lib_source_rail)
    rail_lay.setContentsMargins(6, 8, 6, 8)
    rail_lay.setSpacing(6)

    rail_hdr = QHBoxLayout()
    rail_hdr.setContentsMargins(2, 0, 2, 0)
    rail_hdr.setSpacing(4)

    win.lib_rail_title_lbl = QLabel(tr("online_lib.rail_header"))
    win.lib_rail_title_lbl.setObjectName("SectionHeader")
    rail_hdr.addWidget(win.lib_rail_title_lbl, 1)

    win.lib_rail_toggle_btn = SvgIconButton("sidebar_collapse", icon_size=15)
    win.lib_rail_toggle_btn.setObjectName("SourceRailToggleBtn")
    win.lib_rail_toggle_btn.setToolTip(tr("online_lib.tip_collapse_rail"))
    win.lib_rail_toggle_btn.clicked.connect(win._toggle_library_source_rail)
    rail_hdr.addWidget(win.lib_rail_toggle_btn)
    rail_lay.addLayout(rail_hdr)

    win.lib_rail_sources_layout = QVBoxLayout()
    win.lib_rail_sources_layout.setContentsMargins(0, 0, 0, 0)
    win.lib_rail_sources_layout.setSpacing(4)

    rail_lay.addLayout(win.lib_rail_sources_layout)
    rail_lay.addStretch(1)

    win.lib_rail_add_btn = SvgTextButton("plus", tr("online_lib.btn_add_source"), icon_size=15)
    win.lib_rail_add_btn.setObjectName("SourceRailAddBtn")
    win.lib_rail_add_btn.setToolTip(tr("online_lib.btn_add_source"))
    win.lib_rail_add_btn.clicked.connect(win._add_online_library_source)
    rail_lay.addWidget(win.lib_rail_add_btn)

    win.lib_rail_io_btn = SvgTextButton("gear", tr("online_lib.btn_io_menu"), icon_size=15)
    win.lib_rail_io_btn.setObjectName("SourceRailAddBtn")
    win.lib_rail_io_btn.setToolTip(tr("online_lib.tip_io_menu"))
    win.lib_rail_io_btn.clicked.connect(win._show_library_rail_io_menu)
    rail_lay.addWidget(win.lib_rail_io_btn)

    root_layout.addWidget(win.lib_source_rail)

    # --- Стек содержимого: 0 = Локальная (INPX/7z), 1 = Сетевая/Папка, 2 = Пусто ---
    win.lib_source_stack = QStackedWidget()
    root_layout.addWidget(win.lib_source_stack, 1)

    local_page = QWidget()
    layout = QVBoxLayout(local_page)
    layout.setContentsMargins(0, 0, 0, 0)
    layout.setSpacing(10)

    # 1. Компактная верхняя панель подключения INPX (интегрирована в окно Библиотеки)
    conn_frame = QFrame()
    conn_frame.setObjectName("SectionCard")
    conn_lay = QVBoxLayout(conn_frame)
    conn_lay.setContentsMargins(12, 8, 12, 8)
    conn_lay.setSpacing(4)

    title_row = QHBoxLayout()
    title_row.setContentsMargins(0, 0, 0, 0)
    title_row.setSpacing(8)

    win.lbl_lib_source_title = QLabel(tr("online_lib.source_local"))
    win.lbl_lib_source_title.setObjectName("RowTitle")
    title_row.addWidget(win.lbl_lib_source_title, 1)

    win.btn_lib_edit_inpx = QPushButton(tr("online_lib.btn_edit"))
    win.btn_lib_edit_inpx.setCursor(Qt.CursorShape.PointingHandCursor)
    win.btn_lib_edit_inpx.clicked.connect(win._edit_active_inpx_source)
    title_row.addWidget(win.btn_lib_edit_inpx)

    win.btn_lib_delete_inpx = QPushButton(tr("online_lib.btn_delete"))
    win.btn_lib_delete_inpx.setObjectName("DangerBtn")
    win.btn_lib_delete_inpx.setCursor(Qt.CursorShape.PointingHandCursor)
    win.btn_lib_delete_inpx.clicked.connect(win._delete_active_inpx_source)
    title_row.addWidget(win.btn_lib_delete_inpx)

    conn_lay.addLayout(title_row)

    conn_row = QHBoxLayout()
    conn_row.setContentsMargins(0, 0, 0, 0)
    conn_row.setSpacing(8)

    lbl_inpx = QLabel("INPX:")
    lbl_inpx.setObjectName("RowDesc")
    conn_row.addWidget(lbl_inpx)

    win.lib_inpx_path_edit = QLineEdit(str(win.app_settings.get("library_inpx_path", "")))
    win.lib_inpx_path_edit.setReadOnly(True)
    win.lib_inpx_path_edit.setProperty("mono", True)
    win.lib_inpx_path_edit.setPlaceholderText(tr("library.ph_inpx_path"))
    conn_row.addWidget(win.lib_inpx_path_edit, 1)

    win.btn_lib_choose_inpx = QPushButton(tr("library.btn_choose_inpx"))
    win.btn_lib_choose_inpx.setObjectName("AccentButton")
    win.btn_lib_choose_inpx.setProperty("variant", "primary")
    win.btn_lib_choose_inpx.setCursor(Qt.CursorShape.PointingHandCursor)
    win.btn_lib_choose_inpx.clicked.connect(win.choose_library_inpx_clicked)
    conn_row.addWidget(win.btn_lib_choose_inpx)

    win.btn_lib_reindex = QPushButton(tr("library.btn_reindex"))
    win.btn_lib_reindex.setObjectName("SecondaryButton")
    win.btn_lib_reindex.setProperty("variant", "secondary")
    win.btn_lib_reindex.setCursor(Qt.CursorShape.PointingHandCursor)
    win.btn_lib_reindex.clicked.connect(win.reindex_library_clicked)
    conn_row.addWidget(win.btn_lib_reindex)

    conn_lay.addLayout(conn_row)

    win.lbl_lib_status = QLabel(tr("library.status_not_configured"))
    win.lbl_lib_status.setObjectName("RowDesc")
    win.lbl_lib_status.setWordWrap(True)
    conn_lay.addWidget(win.lbl_lib_status)
    layout.addWidget(conn_frame)

    # 2. Основной горизонтальный сплиттер в стиле freeLib (Левая навигация | Правое дерево + карточка книги)
    win.lib_main_splitter = QSplitter(Qt.Orientation.Horizontal)
    win.lib_main_splitter.setChildrenCollapsible(False)
    win.lib_main_splitter.setHandleWidth(6)

    # --- ЛЕВАЯ ПАНЕЛЬ: Авторы / Серии / Жанры / Поиск ---
    left_panel = QWidget()
    left_lay = QVBoxLayout(left_panel)
    left_lay.setContentsMargins(0, 0, 4, 0)
    left_lay.setSpacing(8)

    win.lib_mode_selector = PillSelector(
        [
            (tr("library.tab_authors"), "authors"),
            (tr("library.tab_series"), "series"),
            (tr("library.tab_genres"), "genres"),
            (tr("library.tab_search"), "search"),
        ],
        default="authors",
        callback=win.on_library_mode_changed,
        segmented=True,
    )
    left_lay.addWidget(win.lib_mode_selector)

    win.lib_left_stack = QStackedWidget()

    # Страница 0: Фильтр + список сущностей (Авторы / Серии / Жанры)
    browse_page = QWidget()
    browse_lay = QVBoxLayout(browse_page)
    browse_lay.setContentsMargins(0, 0, 0, 0)
    browse_lay.setSpacing(6)

    flt_row = QHBoxLayout()
    flt_row.setContentsMargins(0, 0, 0, 0)
    flt_row.setSpacing(6)
    lbl_flt = QLabel(tr("library.lbl_filter"))
    lbl_flt.setObjectName("RowDesc")
    flt_row.addWidget(lbl_flt)

    win.lib_left_filter_edit = QLineEdit()
    win.lib_left_filter_edit.setPlaceholderText(tr("library.ph_filter"))
    win.lib_left_filter_edit.setClearButtonEnabled(True)
    win.lib_left_filter_edit.textChanged.connect(win.on_library_left_filter_changed)
    if isinstance(win, QObject):
        win.lib_left_filter_edit.installEventFilter(win)
    flt_row.addWidget(win.lib_left_filter_edit, 1)
    browse_lay.addLayout(flt_row)

    win.lib_entity_list = QListWidget()
    win.lib_entity_list.setUniformItemSizes(True)
    win.lib_entity_list.setAlternatingRowColors(False)
    win.lib_entity_list.currentItemChanged.connect(win.on_library_entity_selected)
    browse_lay.addWidget(win.lib_entity_list, 1)

    win.lib_left_stack.addWidget(browse_page)

    # Страница 1: Многополевой поиск (вкладка «Поиск»)
    search_page = QWidget()
    search_lay = QVBoxLayout(search_page)
    search_lay.setContentsMargins(2, 4, 2, 0)
    search_lay.setSpacing(8)

    def _add_search_field(label_key, placeholder_key):
        lbl = QLabel(tr(label_key))
        lbl.setObjectName("RowDesc")
        search_lay.addWidget(lbl)
        ed = QLineEdit()
        ed.setPlaceholderText(tr(placeholder_key))
        ed.setClearButtonEnabled(True)
        ed.returnPressed.connect(win.run_library_advanced_search)
        search_lay.addWidget(ed)
        return ed

    win.lib_adv_title_edit = _add_search_field("library.lbl_search_title", "library.ph_search_title")
    win.lib_adv_author_edit = _add_search_field("library.lbl_search_author", "library.ph_search_author")
    win.lib_adv_series_edit = _add_search_field("library.lbl_search_series", "library.ph_search_series")
    win.lib_adv_genre_edit = _add_search_field("library.lbl_search_genre", "library.ph_search_genre")

    btn_search_row = QHBoxLayout()
    btn_search_row.setContentsMargins(0, 4, 0, 0)
    btn_search_row.setSpacing(8)

    win.btn_lib_adv_search = QPushButton(tr("library.btn_find"))
    win.btn_lib_adv_search.setObjectName("AccentButton")
    win.btn_lib_adv_search.setProperty("variant", "primary")
    win.btn_lib_adv_search.setCursor(Qt.CursorShape.PointingHandCursor)
    win.btn_lib_adv_search.clicked.connect(win.run_library_advanced_search)
    btn_search_row.addWidget(win.btn_lib_adv_search, 1)

    win.btn_lib_adv_clear = QPushButton(tr("library.btn_clear"))
    win.btn_lib_adv_clear.setObjectName("SecondaryButton")
    win.btn_lib_adv_clear.setProperty("variant", "secondary")
    win.btn_lib_adv_clear.setCursor(Qt.CursorShape.PointingHandCursor)
    win.btn_lib_adv_clear.clicked.connect(win.clear_library_advanced_search)
    btn_search_row.addWidget(win.btn_lib_adv_clear)
    search_lay.addLayout(btn_search_row)

    win.lbl_lib_search_hint = QLabel(tr("library.search_hint"))
    win.lbl_lib_search_hint.setObjectName("RowDesc")
    win.lbl_lib_search_hint.setWordWrap(True)
    search_lay.addWidget(win.lbl_lib_search_hint)
    search_lay.addStretch()

    win.lib_left_stack.addWidget(search_page)
    left_lay.addWidget(win.lib_left_stack, 1)

    win.lib_main_splitter.addWidget(left_panel)

    # --- ПРАВАЯ ПАНЕЛЬ: Панель управления + Алфавит + Дерево книг + Карточка/Обложка ---
    right_panel = QWidget()
    right_lay = QVBoxLayout(right_panel)
    right_lay.setContentsMargins(4, 0, 0, 0)
    right_lay.setSpacing(6)

    # 1. Строка фильтров (Язык + Статус + Полка + Скрывать удалённые)
    filter_row = QHBoxLayout()
    filter_row.setContentsMargins(0, 0, 0, 0)
    filter_row.setSpacing(8)

    lbl_lang = QLabel(tr("library.lbl_lang"))
    lbl_lang.setObjectName("RowDesc")
    filter_row.addWidget(lbl_lang)

    win.lib_lang_combo = FormatComboBox()
    win.lib_lang_combo.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToContents)
    win.lib_lang_combo.setSizePolicy(QSizePolicy.Policy.Minimum, QSizePolicy.Policy.Fixed)
    win.lib_lang_combo.setMinimumWidth(0)
    win.lib_lang_combo.addItem(tr("library.lang_all"), "all")
    win.lib_lang_combo.currentIndexChanged.connect(lambda _idx: win.on_library_lang_or_del_changed())
    filter_row.addWidget(win.lib_lang_combo)

    lbl_st_flt = QLabel(tr("library.lbl_status_filter"))
    lbl_st_flt.setObjectName("RowDesc")
    filter_row.addWidget(lbl_st_flt)

    win.lib_status_filter_combo = FormatComboBox()
    win.lib_status_filter_combo.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToContents)
    win.lib_status_filter_combo.setSizePolicy(QSizePolicy.Policy.Minimum, QSizePolicy.Policy.Fixed)
    win.lib_status_filter_combo.setMinimumWidth(0)
    for label_key, val in (
        ("library.filter_status_all", "all"),
        ("library.filter_status_unread", "unread"),
        ("library.filter_status_want", "want"),
        ("library.filter_status_reading", "reading"),
        ("library.filter_status_read", "read"),
        ("library.filter_status_dropped", "dropped"),
    ):
        win.lib_status_filter_combo.addItem(tr(label_key), val)
    win.lib_status_filter_combo.currentIndexChanged.connect(lambda _idx: win.on_library_tracker_filter_changed())
    filter_row.addWidget(win.lib_status_filter_combo)

    win.lbl_lib_shelf_filter = QLabel(tr("library.lbl_shelf_filter"))
    win.lbl_lib_shelf_filter.setObjectName("RowDesc")
    filter_row.addWidget(win.lbl_lib_shelf_filter)

    win.lib_shelf_filter_combo = FormatComboBox()
    win.lib_shelf_filter_combo.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToContents)
    win.lib_shelf_filter_combo.setSizePolicy(QSizePolicy.Policy.Minimum, QSizePolicy.Policy.Fixed)
    win.lib_shelf_filter_combo.setMinimumWidth(0)
    win.lib_shelf_filter_combo.setMaximumWidth(180)
    win.lib_shelf_filter_combo.addItem(tr("library.filter_shelf_all"), None)
    win.lib_shelf_filter_combo.currentIndexChanged.connect(lambda _idx: win.on_library_tracker_filter_changed())
    filter_row.addWidget(win.lib_shelf_filter_combo)
    win.lbl_lib_shelf_filter.setVisible(False)
    win.lib_shelf_filter_combo.setVisible(False)

    win.chk_lib_hide_deleted = QCheckBox(tr("library.chk_hide_deleted"))
    win.chk_lib_hide_deleted.setChecked(True)
    win.chk_lib_hide_deleted.setSizePolicy(QSizePolicy.Policy.Minimum, QSizePolicy.Policy.Fixed)
    win.chk_lib_hide_deleted.setCursor(Qt.CursorShape.PointingHandCursor)
    win.chk_lib_hide_deleted.toggled.connect(lambda _chk: win.on_library_lang_or_del_changed())
    filter_row.addWidget(win.chk_lib_hide_deleted)

    filter_row.addStretch(1)
    right_lay.addLayout(filter_row)

    # 2. Строка итогов и действий (счётчик + Добавить в конвертер / На ридер / OPDS)
    actions_row = QHBoxLayout()
    actions_row.setContentsMargins(0, 0, 0, 0)
    actions_row.setSpacing(8)

    win.lbl_lib_results_info = QLabel("")
    win.lbl_lib_results_info.setObjectName("RowDesc")
    win.lbl_lib_results_info.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
    actions_row.addWidget(win.lbl_lib_results_info, 1)

    win.btn_lib_clear_checks = BadgeButton(tr("library.btn_clear_checks"))
    win.btn_lib_clear_checks.setObjectName("SecondaryButton")
    win.btn_lib_clear_checks.setProperty("variant", "secondary")
    win.btn_lib_clear_checks.setSizePolicy(QSizePolicy.Policy.Minimum, QSizePolicy.Policy.Fixed)
    win.btn_lib_clear_checks.setCursor(Qt.CursorShape.PointingHandCursor)
    win.btn_lib_clear_checks.setVisible(False)
    win.btn_lib_clear_checks.clicked.connect(win.clear_library_checked_books)
    actions_row.addWidget(win.btn_lib_clear_checks)

    win.btn_lib_add_to_converter = BadgeButton(tr("library.btn_add_to_converter_empty"))
    win.btn_lib_add_to_converter.setObjectName("AccentButton")
    win.btn_lib_add_to_converter.setProperty("variant", "primary")
    win.btn_lib_add_to_converter.setSizePolicy(QSizePolicy.Policy.Minimum, QSizePolicy.Policy.Fixed)
    win.btn_lib_add_to_converter.setCursor(Qt.CursorShape.PointingHandCursor)
    win.btn_lib_add_to_converter.setEnabled(False)
    win.btn_lib_add_to_converter.clicked.connect(win.add_selected_library_books_to_converter)
    actions_row.addWidget(win.btn_lib_add_to_converter)

    win.btn_lib_send_to_reader = BadgeButton(tr("library.btn_send_to_reader_empty"))
    win.btn_lib_send_to_reader.setObjectName("SecondaryButton")
    win.btn_lib_send_to_reader.setProperty("variant", "secondary")
    win.btn_lib_send_to_reader.setSizePolicy(QSizePolicy.Policy.Minimum, QSizePolicy.Policy.Fixed)
    win.btn_lib_send_to_reader.setCursor(Qt.CursorShape.PointingHandCursor)
    win.btn_lib_send_to_reader.setEnabled(False)
    win.btn_lib_send_to_reader.setToolTip(tr("library.btn_send_to_reader_tip"))
    win.btn_lib_send_to_reader.clicked.connect(win.send_selected_library_books_to_reader)
    actions_row.addWidget(win.btn_lib_send_to_reader)

    win.btn_lib_lan_opds = QPushButton(tr("library.btn_lan_opds"))
    win.btn_lib_lan_opds.setObjectName("SecondaryButton")
    win.btn_lib_lan_opds.setProperty("variant", "secondary")
    win.btn_lib_lan_opds.setSizePolicy(QSizePolicy.Policy.Minimum, QSizePolicy.Policy.Fixed)
    win.btn_lib_lan_opds.setCursor(Qt.CursorShape.PointingHandCursor)
    win.btn_lib_lan_opds.setToolTip(tr("library.btn_lan_opds_tip"))
    win.btn_lib_lan_opds.clicked.connect(lambda: win.open_lan_server_dialog(initial_mode="opds"))
    actions_row.addWidget(win.btn_lib_lan_opds)

    right_lay.addLayout(actions_row)

    # Алфавитная линейка в 2 ряда (RU + * # EN), как в freeLib
    win.lib_alpha_container = QWidget()
    alpha_v = QVBoxLayout(win.lib_alpha_container)
    alpha_v.setContentsMargins(0, 0, 0, 0)
    alpha_v.setSpacing(3)

    win.lib_alpha_buttons = {}
    for row_letters in (_ALPHA_ROW_RU, _ALPHA_ROW_EN):
        row_lay = QHBoxLayout()
        row_lay.setContentsMargins(0, 0, 0, 0)
        row_lay.setSpacing(1)
        for ch in row_letters:
            btn = QPushButton(ch)
            btn.setCheckable(True)
            btn.setChecked(ch == "*")
            btn.setFixedHeight(24)
            btn.setMinimumWidth(16)
            btn.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
            btn.setObjectName("AlphaBtn")
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            btn.clicked.connect(lambda _chk=False, letter=ch: win.on_library_alpha_clicked(letter))
            row_lay.addWidget(btn)
            win.lib_alpha_buttons[ch] = btn
        if row_letters is _ALPHA_ROW_EN:
            row_lay.addStretch(5)
        alpha_v.addLayout(row_lay)

    right_lay.addWidget(win.lib_alpha_container)

    # Вертикальный сплиттер: сверху дерево книг, снизу карточка описания + обложка
    win.lib_right_splitter = QSplitter(Qt.Orientation.Vertical)
    win.lib_right_splitter.setChildrenCollapsible(False)
    win.lib_right_splitter.setHandleWidth(6)

    # Дерево книг (Автор -> Серия -> Книги)
    win.lib_book_tree = QTreeWidget()
    win.lib_book_tree_style = ItemViewCheckboxProxyStyle("Fusion")
    win.lib_book_tree_style.setParent(win.lib_book_tree)
    win.lib_book_tree.setStyle(win.lib_book_tree_style)
    win.lib_book_tree.setColumnCount(6)
    win.lib_book_tree.setHeaderLabels(tr("library.tree_columns"))
    win.lib_book_tree.setAlternatingRowColors(False)
    win.lib_book_tree.setUniformRowHeights(True)
    win.lib_book_tree.setIndentation(16)
    win.lib_book_tree.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
    win.lib_book_tree.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
    win.lib_book_tree.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
    win.lib_book_tree.customContextMenuRequested.connect(win.on_library_tree_context_menu)
    win.lib_book_tree.itemChanged.connect(win.on_library_tree_item_changed)
    win.lib_book_tree.currentItemChanged.connect(win.on_library_tree_current_changed)
    win.lib_book_tree.itemSelectionChanged.connect(win.on_library_selection_changed)
    win.lib_book_tree.itemDoubleClicked.connect(win.on_library_tree_double_clicked)

    thdr = win.lib_book_tree.header()
    thdr.setStretchLastSection(False)
    thdr.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
    thdr.setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
    thdr.setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
    thdr.setSectionResizeMode(3, QHeaderView.ResizeMode.ResizeToContents)
    thdr.setSectionResizeMode(4, QHeaderView.ResizeMode.ResizeToContents)
    thdr.setSectionResizeMode(5, QHeaderView.ResizeMode.Interactive)
    win.lib_book_tree.setColumnWidth(5, 160)

    win.lib_right_splitter.addWidget(win.lib_book_tree)

    # Нижняя панель: трекер + описание книги (слева) + обложка (справа)
    details_frame = QFrame()
    details_frame.setObjectName("SectionCard")
    details_lay = QHBoxLayout(details_frame)
    details_lay.setContentsMargins(12, 10, 12, 10)
    details_lay.setSpacing(12)

    details_left = QVBoxLayout()
    details_left.setContentsMargins(0, 0, 0, 0)
    details_left.setSpacing(8)

    # Компактная строка управления трекером чтения для выбранной книги
    win.lib_tracker_bar = QWidget()
    tbar_lay = QHBoxLayout(win.lib_tracker_bar)
    tbar_lay.setContentsMargins(0, 0, 0, 0)
    tbar_lay.setSpacing(8)

    lbl_tr_st = QLabel(tr("library.lbl_tracker_status"))
    lbl_tr_st.setObjectName("RowDesc")
    tbar_lay.addWidget(lbl_tr_st)

    win.lib_tracker_status_combo = FormatComboBox()
    win.lib_tracker_status_combo.setMinimumWidth(140)
    for label_key, val in (
        ("library.status_none", ""),
        ("library.status_want", "want"),
        ("library.status_reading", "reading"),
        ("library.status_read", "read"),
        ("library.status_dropped", "dropped"),
    ):
        win.lib_tracker_status_combo.addItem(tr(label_key), val)
    win.lib_tracker_status_combo.currentIndexChanged.connect(lambda _idx: win.on_library_card_status_changed())
    tbar_lay.addWidget(win.lib_tracker_status_combo)

    win.lib_tracker_rating = StarRatingWidget()
    win.lib_tracker_rating.rating_changed.connect(win.on_library_card_rating_changed)
    tbar_lay.addWidget(win.lib_tracker_rating)

    win.btn_lib_tracker_shelves = BadgeButton(tr("library.btn_shelves"))
    win.btn_lib_tracker_shelves.setObjectName("SecondaryButton")
    win.btn_lib_tracker_shelves.setProperty("variant", "secondary")
    win.btn_lib_tracker_shelves.setCursor(Qt.CursorShape.PointingHandCursor)
    win.btn_lib_tracker_shelves.clicked.connect(win.on_library_card_shelves_clicked)
    tbar_lay.addWidget(win.btn_lib_tracker_shelves)

    win.lib_tracker_note_edit = QLineEdit()
    win.lib_tracker_note_edit.setPlaceholderText(tr("library.ph_user_note"))
    win.lib_tracker_note_edit.setClearButtonEnabled(True)
    win.lib_tracker_note_edit.textEdited.connect(win.on_library_card_note_edited)
    win.lib_tracker_note_edit.editingFinished.connect(win.flush_library_card_note_save)
    tbar_lay.addWidget(win.lib_tracker_note_edit, 1)

    win.lib_tracker_bar.setEnabled(False)
    details_left.addWidget(win.lib_tracker_bar)

    win.lib_book_details = QTextBrowser()
    win.lib_book_details.setOpenLinks(False)
    win.lib_book_details.setReadOnly(True)
    win.lib_book_details.setFrameShape(QFrame.Shape.NoFrame)
    win.lib_book_details.anchorClicked.connect(win.on_library_detail_link_clicked)
    details_left.addWidget(win.lib_book_details, 1)

    details_lay.addLayout(details_left, 1)

    win.lib_book_cover = QLabel(tr("library.cover_placeholder"))
    win.lib_book_cover.setAlignment(Qt.AlignmentFlag.AlignCenter)
    win.lib_book_cover.setMinimumWidth(160)
    win.lib_book_cover.setMaximumWidth(230)
    win.lib_book_cover.setWordWrap(True)
    win.lib_book_cover.setObjectName("RowDesc")
    details_lay.addWidget(win.lib_book_cover)

    win.lib_right_splitter.addWidget(details_frame)
    win.lib_right_splitter.setSizes([380, 250])

    right_lay.addWidget(win.lib_right_splitter, 1)

    win.lib_main_splitter.addWidget(right_panel)
    win.lib_main_splitter.setSizes([310, 820])

    layout.addWidget(win.lib_main_splitter, 1)

    win.lib_source_stack.addWidget(local_page)
    win.lib_source_stack.addWidget(_build_online_library_view(win))
    win.lib_source_stack.addWidget(_build_empty_library_view(win))
    win.lib_source_stack.setCurrentIndex(LIB_SOURCE_VIEW_EMPTY)
