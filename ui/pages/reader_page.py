"""Страница динамической вкладки «Ридер» (просмотр, дерево папок, удаление и скачивание книг)."""

import json

from PyQt6.QtCore import QByteArray, QMimeData, QObject, QRectF, Qt, pyqtSignal
from PyQt6.QtGui import QColor, QPainter, QPalette, QPen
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
    QSplitter,
    QTableWidget,
    QTreeWidget,
    QVBoxLayout,
    QWidget,
)

from core.i18n import tr
from ui.theme import BadgeButton, FormatComboBox, RoundedRowDelegate

READER_BOOKS_MIME_TYPE = "application/x-fbc-reader-books"
_ROLE_READER_BOOK = Qt.ItemDataRole.UserRole + 10
_ROLE_FOLDER_KEY = Qt.ItemDataRole.UserRole + 20
_ROLE_FOLDER_NODE = Qt.ItemDataRole.UserRole + 21


class ReaderBookTableWidget(QTableWidget):
    """Таблица книг ридера с поддержкой перетаскивания (Drag) книг на папки дерева."""

    def mimeTypes(self) -> list[str]:
        return [READER_BOOKS_MIME_TYPE]

    def mimeData(self, items) -> QMimeData:
        mime = QMimeData()
        seen_rows: set[int] = set()
        book_ids: list[str] = []
        for it in items or ():
            row = it.row()
            if row in seen_rows or self.isRowHidden(row):
                continue
            seen_rows.add(row)
            name_it = self.item(row, 0)
            bk = name_it.data(_ROLE_READER_BOOK) if name_it is not None else None
            oid = str(getattr(getattr(bk, "entry", None), "object_id", "") or "").strip()
            if oid:
                book_ids.append(oid)
        mime.setData(READER_BOOKS_MIME_TYPE, QByteArray(json.dumps(book_ids).encode("utf-8")))
        return mime


class ReaderFolderTreeWidget(QTreeWidget):
    """Дерево папок ридера с векторным индикатором [+] / [-] и приёмом Drag-and-Drop книг."""

    books_dropped_on_folder = pyqtSignal(list, str)

    def _drop_target_folder_key(self, pos) -> str | None:
        item = self.itemAt(pos)
        if item is None:
            return None
        node = item.data(0, _ROLE_FOLDER_NODE)
        kind = getattr(node, "kind", "")
        if kind not in ("root", "folder"):
            return None
        key = item.data(0, _ROLE_FOLDER_KEY)
        return str(key) if key else None

    def dragEnterEvent(self, event) -> None:
        if event.mimeData().hasFormat(READER_BOOKS_MIME_TYPE):
            event.acceptProposedAction()
            return
        super().dragEnterEvent(event)

    def dragMoveEvent(self, event) -> None:
        if event.mimeData().hasFormat(READER_BOOKS_MIME_TYPE):
            pos = event.position().toPoint() if hasattr(event, "position") else event.pos()
            if self._drop_target_folder_key(pos) is not None:
                event.acceptProposedAction()
            else:
                event.ignore()
            return
        super().dragMoveEvent(event)

    def dropEvent(self, event) -> None:
        if not event.mimeData().hasFormat(READER_BOOKS_MIME_TYPE):
            super().dropEvent(event)
            return
        pos = event.position().toPoint() if hasattr(event, "position") else event.pos()
        target_key = self._drop_target_folder_key(pos)
        if target_key is None:
            event.ignore()
            return
        try:
            raw = bytes(event.mimeData().data(READER_BOOKS_MIME_TYPE)).decode("utf-8", errors="replace")
            book_ids = json.loads(raw)
        except (ValueError, TypeError):
            book_ids = []
        if isinstance(book_ids, list) and book_ids:
            event.acceptProposedAction()
            self.books_dropped_on_folder.emit([str(x) for x in book_ids if x], target_key)
        else:
            event.ignore()

    def drawBranches(self, painter: QPainter, rect, index) -> None:
        super().drawBranches(painter, rect, index)
        model = self.model()
        if model is None or not model.hasChildren(index):
            return
        indent = max(14, self.indentation())
        cell_left = rect.right() - indent + 1
        cx = cell_left + indent / 2.0
        cy = rect.top() + rect.height() / 2.0
        box_size = 11.0
        half = box_size / 2.0
        box = QRectF(cx - half, cy - half, box_size, box_size)

        base_color = self.palette().color(QPalette.ColorRole.Text)
        border_color = QColor(base_color)
        border_color.setAlpha(155)
        sign_color = QColor(base_color)
        sign_color.setAlpha(220)

        painter.save()
        try:
            painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.setPen(QPen(border_color, 1.1))
            painter.drawRoundedRect(box, 2.5, 2.5)

            painter.setPen(QPen(sign_color, 1.3, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
            arm = 2.8
            # Горизонтальная черта (есть и в «+», и в «−»)
            painter.drawLine(int(round(cx - arm)), int(round(cy)), int(round(cx + arm)), int(round(cy)))
            if not self.isExpanded(index):
                # Вертикальная черта для «+» в свёрнутом состоянии
                painter.drawLine(int(round(cx)), int(round(cy - arm)), int(round(cx)), int(round(cy + arm)))
        finally:
            painter.restore()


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
    win.reader_preset_combo.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToContents)
    win.reader_preset_combo.setMinimumWidth(140)
    win.reader_preset_combo.setMaximumWidth(285)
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

    win.btn_reader_pull_sync = QPushButton(tr("reader.btn_pull_sync"))
    win.btn_reader_pull_sync.setObjectName("SecondaryButton")
    win.btn_reader_pull_sync.setProperty("variant", "secondary")
    win.btn_reader_pull_sync.setToolTip(tr("reader.tip_pull_sync"))
    win.btn_reader_pull_sync.setCursor(Qt.CursorShape.PointingHandCursor)
    win.btn_reader_pull_sync.setVisible(False)
    win.btn_reader_pull_sync.clicked.connect(
        lambda: win.pull_reader_reading_state() if hasattr(win, "pull_reader_reading_state") else None
    )
    top_lay.addWidget(win.btn_reader_pull_sync)

    win.btn_reader_reload_ui = QPushButton(tr("reader.btn_reload_ui"))
    win.btn_reader_reload_ui.setObjectName("SecondaryButton")
    win.btn_reader_reload_ui.setProperty("variant", "secondary")
    win.btn_reader_reload_ui.setToolTip(tr("reader.tip_reload_ui"))
    win.btn_reader_reload_ui.setCursor(Qt.CursorShape.PointingHandCursor)
    win.btn_reader_reload_ui.setVisible(False)
    win.btn_reader_reload_ui.clicked.connect(win.restart_remarkable_ui)
    top_lay.addWidget(win.btn_reader_reload_ui)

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

    # --- Основная карточка контента (QSplitter: дерево папок слева + таблица книг справа) ---
    table_card = QFrame()
    table_card.setObjectName("SectionCard")
    table_lay = QVBoxLayout(table_card)
    table_lay.setContentsMargins(16, 16, 16, 16)
    table_lay.setSpacing(10)

    win.reader_splitter = QSplitter(Qt.Orientation.Horizontal)
    win.reader_splitter.setChildrenCollapsible(False)
    win.reader_splitter.setHandleWidth(6)

    # Левая панель: дерево папок устройства
    win.reader_folder_panel = QWidget()
    win.reader_folder_panel.setMinimumWidth(190)
    folder_lay = QVBoxLayout(win.reader_folder_panel)
    folder_lay.setContentsMargins(0, 0, 4, 0)
    folder_lay.setSpacing(8)

    folder_hdr_row = QHBoxLayout()
    folder_hdr_row.setContentsMargins(0, 0, 0, 0)
    folder_hdr_row.setSpacing(6)
    lbl_folders = QLabel(tr("reader.folders_header"))
    lbl_folders.setObjectName("SectionHeader")
    folder_hdr_row.addWidget(lbl_folders)
    folder_hdr_row.addStretch()

    win.btn_reader_new_folder = QPushButton(tr("reader.btn_new_folder"))
    win.btn_reader_new_folder.setObjectName("SecondaryButton")
    win.btn_reader_new_folder.setProperty("variant", "secondary")
    win.btn_reader_new_folder.setToolTip(tr("reader.tip_new_folder"))
    win.btn_reader_new_folder.setCursor(Qt.CursorShape.PointingHandCursor)
    win.btn_reader_new_folder.setVisible(False)
    win.btn_reader_new_folder.clicked.connect(lambda: win.create_reader_folder())
    folder_hdr_row.addWidget(win.btn_reader_new_folder)
    folder_lay.addLayout(folder_hdr_row)

    win.reader_folder_tree = ReaderFolderTreeWidget()
    win.reader_folder_tree.setColumnCount(2)
    win.reader_folder_tree.setHeaderHidden(True)
    win.reader_folder_tree.setIndentation(18)
    win.reader_folder_tree.setUniformRowHeights(True)
    win.reader_folder_tree.setAlternatingRowColors(False)
    win.reader_folder_tree.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
    win.reader_folder_tree.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
    win.reader_folder_tree.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
    win.reader_folder_tree.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
    win.reader_folder_tree.setAcceptDrops(True)
    win.reader_folder_tree.setDropIndicatorShown(True)
    win.reader_folder_tree.currentItemChanged.connect(win.on_reader_folder_selected)
    win.reader_folder_tree.customContextMenuRequested.connect(win.on_reader_folder_context_menu)
    if hasattr(win, "on_reader_books_dropped_on_folder"):
        win.reader_folder_tree.books_dropped_on_folder.connect(win.on_reader_books_dropped_on_folder)

    fhdr = win.reader_folder_tree.header()
    fhdr.setStretchLastSection(False)
    fhdr.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
    fhdr.setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
    folder_lay.addWidget(win.reader_folder_tree, 1)

    win.chk_reader_subfolders = QCheckBox(tr("reader.chk_include_subfolders"))
    win.chk_reader_subfolders.setChecked(True)
    win.chk_reader_subfolders.setToolTip(tr("reader.tip_include_subfolders"))
    win.chk_reader_subfolders.setCursor(Qt.CursorShape.PointingHandCursor)
    win.chk_reader_subfolders.toggled.connect(win.on_reader_subfolders_toggled)
    folder_lay.addWidget(win.chk_reader_subfolders)

    win.reader_splitter.addWidget(win.reader_folder_panel)

    # Правая панель: панель поиска/действий + таблица книг + статус
    right_panel = QWidget()
    right_lay = QVBoxLayout(right_panel)
    right_lay.setContentsMargins(4, 0, 0, 0)
    right_lay.setSpacing(10)

    tools_row = QHBoxLayout()
    tools_row.setContentsMargins(0, 0, 0, 0)
    tools_row.setSpacing(10)

    win.reader_search_edit = QLineEdit()
    win.reader_search_edit.setPlaceholderText(tr("reader.search_placeholder"))
    win.reader_search_edit.setClearButtonEnabled(True)
    win.reader_search_edit.setMinimumWidth(180)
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

    win.btn_reader_upload = QPushButton(tr("reader.btn_upload"))
    win.btn_reader_upload.setObjectName("SecondaryButton")
    win.btn_reader_upload.setProperty("variant", "secondary")
    win.btn_reader_upload.setToolTip(tr("reader.tip_upload"))
    win.btn_reader_upload.setCursor(Qt.CursorShape.PointingHandCursor)
    win.btn_reader_upload.setVisible(False)
    win.btn_reader_upload.clicked.connect(lambda: win.upload_books_to_reader_folder())
    tools_row.addWidget(win.btn_reader_upload)

    win.btn_reader_download = QPushButton(tr("reader.btn_download"))
    win.btn_reader_download.setObjectName("SecondaryButton")
    win.btn_reader_download.setProperty("variant", "secondary")
    win.btn_reader_download.setCursor(Qt.CursorShape.PointingHandCursor)
    win.btn_reader_download.setEnabled(False)
    win.btn_reader_download.clicked.connect(win.download_selected_reader_books)
    tools_row.addWidget(win.btn_reader_download)

    win.btn_reader_restore = QPushButton(tr("reader.btn_restore"))
    win.btn_reader_restore.setObjectName("SecondaryButton")
    win.btn_reader_restore.setProperty("variant", "secondary")
    win.btn_reader_restore.setCursor(Qt.CursorShape.PointingHandCursor)
    win.btn_reader_restore.setVisible(False)
    win.btn_reader_restore.setEnabled(False)
    win.btn_reader_restore.clicked.connect(win.restore_selected_reader_books)
    tools_row.addWidget(win.btn_reader_restore)

    win.btn_reader_delete = BadgeButton(tr("reader.btn_delete_empty"))
    win.btn_reader_delete.setObjectName("DangerBtn")
    win.btn_reader_delete.setCursor(Qt.CursorShape.PointingHandCursor)
    win.btn_reader_delete.setEnabled(False)
    win.btn_reader_delete.clicked.connect(win.delete_selected_reader_books)
    tools_row.addWidget(win.btn_reader_delete)

    right_lay.addLayout(tools_row)

    # Таблица книг на ридере в стиле главной таблицы Конвертера (RoundedRowDelegate)
    win.reader_table = ReaderBookTableWidget()
    win.reader_table.setDragEnabled(False)
    win.reader_table.setDragDropMode(QAbstractItemView.DragDropMode.DragOnly)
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
    win.reader_table.setColumnWidth(1, 180)

    win.reader_table.setSortingEnabled(True)
    win.reader_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
    win.reader_table.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
    win.reader_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
    win.reader_table.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
    win.reader_table.customContextMenuRequested.connect(win.on_reader_context_menu)
    win.reader_table.itemSelectionChanged.connect(win.on_reader_selection_changed)
    if isinstance(win, QObject):
        win.reader_table.installEventFilter(win)

    right_lay.addWidget(win.reader_table, 1)

    win.lbl_reader_status = QLabel(tr("reader.status_idle"))
    win.lbl_reader_status.setObjectName("RowDesc")
    win.lbl_reader_status.setProperty("mono", True)
    right_lay.addWidget(win.lbl_reader_status)

    win.reader_splitter.addWidget(right_panel)
    win.reader_splitter.setStretchFactor(0, 0)
    win.reader_splitter.setStretchFactor(1, 1)
    win.reader_splitter.setSizes([240, 760])

    table_lay.addWidget(win.reader_splitter, 1)

    layout.addWidget(table_card, 1)
