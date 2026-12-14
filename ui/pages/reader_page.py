"""Страница динамической вкладки «Ридер» (просмотр, удаление и скачивание книг с MTP/USB ридера)."""

from PyQt6.QtCore import QObject, Qt
from PyQt6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QComboBox,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QProgressBar,
    QPushButton,
    QTableWidget,
    QVBoxLayout,
)

from core.i18n import tr
from ui.theme import BadgeButton, FormatComboBox, RoundedRowDelegate


def build_reader_page(win, parent):
    """Создаёт интерфейс вкладки «Ридер» в едином стиле со страницей Конвертера."""
    layout = QVBoxLayout(parent)
    layout.setContentsMargins(0, 0, 0, 0)
    layout.setSpacing(14)

    # --- Верхняя карточка устройства и памяти (в стиле BannerCard Конвертера) ---
    top_card = QFrame()
    top_card.setObjectName("BannerCard")
    top_lay = QHBoxLayout(top_card)
    top_lay.setContentsMargins(18, 14, 18, 14)
    top_lay.setSpacing(14)

    dev_col = QVBoxLayout()
    dev_col.setSpacing(4)

    dev_row = QHBoxLayout()
    dev_row.setSpacing(8)
    win.lbl_reader_title = QLabel(tr("reader.title_empty"))
    win.lbl_reader_title.setObjectName("RowTitle")
    dev_row.addWidget(win.lbl_reader_title)

    win.reader_device_combo = QComboBox()
    win.reader_device_combo.setMinimumWidth(200)
    win.reader_device_combo.setVisible(False)
    win.reader_device_combo.currentIndexChanged.connect(win.on_reader_device_selected)
    dev_row.addWidget(win.reader_device_combo)
    dev_row.addStretch()
    dev_col.addLayout(dev_row)

    storage_row = QHBoxLayout()
    storage_row.setSpacing(10)
    win.lbl_reader_storage = QLabel(tr("reader.storage_unknown"))
    win.lbl_reader_storage.setObjectName("RowDesc")
    win.lbl_reader_storage.setProperty("mono", True)
    storage_row.addWidget(win.lbl_reader_storage)

    win.reader_storage_bar = QProgressBar()
    win.reader_storage_bar.setRange(0, 100)
    win.reader_storage_bar.setValue(0)
    win.reader_storage_bar.setTextVisible(False)
    win.reader_storage_bar.setFixedHeight(8)
    win.reader_storage_bar.setFixedWidth(180)
    win.reader_storage_bar.setVisible(False)
    storage_row.addWidget(win.reader_storage_bar)
    storage_row.addStretch()
    dev_col.addLayout(storage_row)

    profile_row = QHBoxLayout()
    profile_row.setSpacing(8)
    win.lbl_reader_profile_info = QLabel("")
    win.lbl_reader_profile_info.setObjectName("RowDesc")
    profile_row.addWidget(win.lbl_reader_profile_info)

    win.reader_preset_combo = FormatComboBox()
    win.reader_preset_combo.setToolTip(tr("reader.preset_quick_tooltip"))
    win.reader_preset_combo.setMinimumWidth(115)
    win.reader_preset_combo.setMaximumWidth(190)
    win.reader_preset_combo.activated.connect(
        lambda idx: win.on_quick_preset_selected(win.reader_preset_combo.itemData(idx))
        if idx >= 0 and hasattr(win, "on_quick_preset_selected") else None
    )
    profile_row.addWidget(win.reader_preset_combo)
    profile_row.addStretch()
    dev_col.addLayout(profile_row)

    top_lay.addLayout(dev_col, 1)

    # Правая часть шапки: выбор папки сканирования (для MTP) + Обновить / Отмена
    win.lbl_reader_scope = QLabel(tr("reader.lbl_scope"))
    win.lbl_reader_scope.setObjectName("RowDesc")
    top_lay.addWidget(win.lbl_reader_scope)

    win.reader_scope_combo = QComboBox()
    win.reader_scope_combo.setMinimumWidth(160)
    win.reader_scope_combo.addItem(tr("reader.scope_target"), "target")
    win.reader_scope_combo.addItem(tr("reader.scope_all_documents"), "documents")
    win.reader_scope_combo.currentIndexChanged.connect(win.on_reader_scope_changed)
    top_lay.addWidget(win.reader_scope_combo)

    win.btn_reader_refresh = QPushButton(tr("reader.btn_refresh"))
    win.btn_reader_refresh.setObjectName("AccentButton")
    win.btn_reader_refresh.setProperty("variant", "primary")
    win.btn_reader_refresh.setCursor(Qt.CursorShape.PointingHandCursor)
    win.btn_reader_refresh.clicked.connect(lambda: win.refresh_reader_books(force=True))
    top_lay.addWidget(win.btn_reader_refresh)

    win.btn_reader_cancel = QPushButton(tr("common.cancel"))
    win.btn_reader_cancel.setCursor(Qt.CursorShape.PointingHandCursor)
    win.btn_reader_cancel.setVisible(False)
    win.btn_reader_cancel.clicked.connect(win.cancel_reader_scan)
    top_lay.addWidget(win.btn_reader_cancel)

    layout.addWidget(top_card)

    # --- Баннер предупреждения о несоответствии подключённого ридера и активного профиля ---
    win.reader_mismatch_bar = QFrame()
    win.reader_mismatch_bar.setObjectName("DeviceMismatchBar")
    win.reader_mismatch_bar.setVisible(False)
    rm_lay = QHBoxLayout(win.reader_mismatch_bar)
    rm_lay.setContentsMargins(14, 8, 14, 8)
    rm_lay.setSpacing(10)

    win.lbl_reader_mismatch = QLabel("")
    win.lbl_reader_mismatch.setObjectName("DeviceMismatchLabel")
    win.lbl_reader_mismatch.setWordWrap(True)
    rm_lay.addWidget(win.lbl_reader_mismatch, 1)

    win.btn_reader_mismatch_switch = QPushButton("")
    win.btn_reader_mismatch_switch.setObjectName("DeviceMismatchBtn")
    win.btn_reader_mismatch_switch.setCursor(Qt.CursorShape.PointingHandCursor)
    win.btn_reader_mismatch_switch.setVisible(False)
    win.btn_reader_mismatch_switch.clicked.connect(
        lambda: win.switch_profile_for_connected_device(source="reader")
        if hasattr(win, "switch_profile_for_connected_device") else None
    )
    rm_lay.addWidget(win.btn_reader_mismatch_switch)
    layout.addWidget(win.reader_mismatch_bar)

    # --- Основная карточка контента (SectionCard с панелью фильтров и таблицей как в Конвертере) ---
    table_card = QFrame()
    table_card.setObjectName("SectionCard")
    table_lay = QVBoxLayout(table_card)
    table_lay.setContentsMargins(16, 16, 16, 16)
    table_lay.setSpacing(10)

    # Панель поиска, опций и действий
    tools_row = QHBoxLayout()
    tools_row.setContentsMargins(0, 0, 0, 0)
    tools_row.setSpacing(10)

    win.reader_search_edit = QLineEdit()
    win.reader_search_edit.setPlaceholderText(tr("reader.search_placeholder"))
    win.reader_search_edit.setClearButtonEnabled(True)
    win.reader_search_edit.setMinimumWidth(220)
    win.reader_search_edit.textChanged.connect(win.apply_reader_filter)
    if isinstance(win, QObject):
        win.reader_search_edit.installEventFilter(win)
    tools_row.addWidget(win.reader_search_edit, 1)

    win.chk_reader_highlight = QCheckBox(tr("reader.chk_highlight_existing"))
    win.chk_reader_highlight.setChecked(win.is_reader_highlight_enabled())
    win.chk_reader_highlight.setCursor(Qt.CursorShape.PointingHandCursor)
    win.chk_reader_highlight.toggled.connect(win.on_reader_highlight_toggled)
    tools_row.addWidget(win.chk_reader_highlight)

    win.chk_reader_delete_sidecars = QCheckBox(tr("reader.chk_delete_sidecars"))
    win.chk_reader_delete_sidecars.setChecked(True)
    win.chk_reader_delete_sidecars.setCursor(Qt.CursorShape.PointingHandCursor)
    tools_row.addWidget(win.chk_reader_delete_sidecars)

    win.btn_reader_download = QPushButton(tr("reader.btn_download"))
    win.btn_reader_download.setObjectName("SecondaryButton")
    win.btn_reader_download.setProperty("variant", "secondary")
    win.btn_reader_download.setCursor(Qt.CursorShape.PointingHandCursor)
    win.btn_reader_download.setEnabled(False)
    win.btn_reader_download.clicked.connect(win.download_selected_reader_books)
    tools_row.addWidget(win.btn_reader_download)

    win.btn_reader_delete = BadgeButton(tr("reader.btn_delete_empty"))
    win.btn_reader_delete.setObjectName("DangerBtn")
    win.btn_reader_delete.setCursor(Qt.CursorShape.PointingHandCursor)
    win.btn_reader_delete.setEnabled(False)
    win.btn_reader_delete.clicked.connect(win.delete_selected_reader_books)
    tools_row.addWidget(win.btn_reader_delete)

    table_lay.addLayout(tools_row)

    # Таблица книг на ридере в стиле главной таблицы Конвертера (RoundedRowDelegate)
    win.reader_table = QTableWidget()
    win.reader_table.setColumnCount(5)
    win.reader_table.setAlternatingRowColors(False)
    win.reader_table.setShowGrid(False)
    win.reader_table.verticalHeader().setVisible(False)
    win.reader_table.verticalHeader().setDefaultSectionSize(32)

    cols = tr("reader.columns")
    if isinstance(cols, list) and len(cols) == 5:
        win.reader_table.setHorizontalHeaderLabels(cols)
    else:
        win.reader_table.setHorizontalHeaderLabels(["Book", "Folder", "Format", "Size", "Modified"])

    win.reader_table_row_delegate = RoundedRowDelegate(win.reader_table)
    win.reader_table.setItemDelegate(win.reader_table_row_delegate)

    hdr = win.reader_table.horizontalHeader()
    hdr.setMinimumSectionSize(50)
    hdr.setStretchLastSection(False)
    hdr.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
    hdr.setSectionResizeMode(1, QHeaderView.ResizeMode.Interactive)
    hdr.setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
    hdr.setSectionResizeMode(3, QHeaderView.ResizeMode.ResizeToContents)
    hdr.setSectionResizeMode(4, QHeaderView.ResizeMode.ResizeToContents)
    win.reader_table.setColumnWidth(1, 200)

    win.reader_table.setSortingEnabled(True)
    win.reader_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
    win.reader_table.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
    win.reader_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
    win.reader_table.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
    win.reader_table.customContextMenuRequested.connect(win.on_reader_context_menu)
    win.reader_table.itemSelectionChanged.connect(win.on_reader_selection_changed)
    if isinstance(win, QObject):
        win.reader_table.installEventFilter(win)

    table_lay.addWidget(win.reader_table, 1)

    win.lbl_reader_status = QLabel(tr("reader.status_idle"))
    win.lbl_reader_status.setObjectName("RowDesc")
    win.lbl_reader_status.setProperty("mono", True)
    table_lay.addWidget(win.lbl_reader_status)

    layout.addWidget(table_card, 1)
