import os

from PyQt6.QtCore import QPointF, QRectF, Qt, QUrl, pyqtProperty
from PyQt6.QtGui import QColor, QDesktopServices, QGuiApplication, QKeySequence, QPainter, QPainterPath, QPen, QShortcut
from PyQt6.QtWidgets import (
    QDialog,
    QFrame,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QPlainTextEdit,
    QProxyStyle,
    QPushButton,
    QStyle,
    QTabBar,
    QTabWidget,
    QVBoxLayout,
)

from core.fs_utils import format_bytes_human
from core.i18n import tr
from ui.svg_icons import SvgIconLabel

_format_bytes_human = format_bytes_human


def format_duration(seconds: float) -> str:
    """Форматирует длительность в секундах в строку MM:SS или H:MM:SS."""
    total_s = max(0, int(round(seconds)))
    h, rem = divmod(total_s, 3600)
    m, s = divmod(rem, 60)
    if h > 0:
        return f"{h}:{m:02d}:{s:02d}"
    return f"{m:02d}:{s:02d}"


_DIALOG_ICON_META = {
    "info": ("sparkles", "info"),
    "warning": ("warning", "warn"),
    "error": ("error", "err"),
}


def _make_dialog_icon(icon_type: str, default: str = "info") -> SvgIconLabel:
    icon_name, status_val = _DIALOG_ICON_META.get(icon_type, _DIALOG_ICON_META[default])
    lbl = SvgIconLabel(icon_name, icon_size=22)
    lbl.setProperty("status", status_val)
    return lbl


def apply_themed_dialog_style(dlg, parent=None):
    """Унифицирует фон, палитру и таблицу стилей модального диалога от родителя."""
    dlg.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
    dlg.setAutoFillBackground(True)
    if parent is not None:
        dlg.setPalette(parent.palette())
        if parent.styleSheet():
            dlg.setStyleSheet(parent.styleSheet())


def bind_dialog_submit_shortcut(dlg, callback=None):
    """Привязывает Ctrl+Return / Ctrl+Enter (Cmd+Return на macOS) к подтверждению диалога."""
    target = callback or dlg.accept
    shortcuts = getattr(dlg, "_submit_shortcuts", None)
    if shortcuts is None:
        shortcuts = []
        dlg._submit_shortcuts = shortcuts
    for seq in ("Ctrl+Return", "Ctrl+Enter"):
        sc = QShortcut(QKeySequence(seq), dlg)
        sc.setContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
        sc.activated.connect(target)
        shortcuts.append(sc)
    return shortcuts


def show_themed_message(parent, title, text, icon_type="info"):
    """Отображает кастомное диалоговое окно в стиле текущей темы."""
    dlg = QDialog(parent)
    dlg.setWindowTitle(title)
    apply_themed_dialog_style(dlg, parent)
    dlg.setModal(True)
    dlg.setMinimumWidth(420)

    root = QVBoxLayout(dlg)
    root.setContentsMargins(20, 20, 20, 18)
    root.setSpacing(16)

    card = QFrame()
    card.setObjectName("SectionCard")
    c_layout = QHBoxLayout(card)
    c_layout.setContentsMargins(18, 16, 18, 16)
    c_layout.setSpacing(14)

    icon_lbl = _make_dialog_icon(icon_type, default="info")
    c_layout.addWidget(icon_lbl, 0, Qt.AlignmentFlag.AlignTop)

    msg_box = QVBoxLayout()
    msg_box.setSpacing(6)
    t_lbl = QLabel(title)
    t_lbl.setObjectName("RowTitle")
    msg_box.addWidget(t_lbl)

    m_lbl = QLabel(text)
    m_lbl.setObjectName("RowDesc")
    m_lbl.setWordWrap(True)
    m_lbl.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
    msg_box.addWidget(m_lbl)

    c_layout.addLayout(msg_box, 1)
    root.addWidget(card)

    btn_row = QHBoxLayout()
    btn_row.addStretch()
    btn_ok = QPushButton(tr("common.ok"))
    btn_ok.setObjectName("AccentButton")
    btn_ok.setProperty("variant", "primary")
    btn_ok.setFixedWidth(96)
    btn_ok.setCursor(Qt.CursorShape.PointingHandCursor)
    btn_ok.clicked.connect(dlg.accept)
    btn_row.addWidget(btn_ok)
    root.addLayout(btn_row)

    try:
        dlg.exec()
    finally:
        dlg.deleteLater()


def show_conversion_summary_dialog(parent, title, summary_text, icon_type="info", errors=None, output_dir=None, allow_retry=False):
    """Показывает единый сводный диалог итогов конвертации со списком ошибок, повтором и открытием папки."""
    errors = list(errors or [])
    retry_requested = {"value": False}
    dlg = QDialog(parent)
    dlg.setWindowTitle(title)
    apply_themed_dialog_style(dlg, parent)
    dlg.setModal(True)
    dlg.setMinimumWidth(560 if errors else 440)

    root = QVBoxLayout(dlg)
    root.setContentsMargins(20, 20, 20, 18)
    root.setSpacing(14)

    card = QFrame()
    card.setObjectName("SectionCard")
    card_v = QVBoxLayout(card)
    card_v.setContentsMargins(18, 16, 18, 16)
    card_v.setSpacing(12)

    top_row = QHBoxLayout()
    top_row.setSpacing(14)

    icon_lbl = _make_dialog_icon(icon_type, default="info")
    top_row.addWidget(icon_lbl, 0, Qt.AlignmentFlag.AlignTop)

    msg_box = QVBoxLayout()
    msg_box.setSpacing(6)
    t_lbl = QLabel(title)
    t_lbl.setObjectName("RowTitle")
    msg_box.addWidget(t_lbl)

    m_lbl = QLabel(summary_text)
    m_lbl.setObjectName("RowDesc")
    m_lbl.setWordWrap(True)
    m_lbl.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
    msg_box.addWidget(m_lbl)

    top_row.addLayout(msg_box, 1)
    card_v.addLayout(top_row)

    error_report_text = ""
    if errors:
        err_hdr = QLabel(tr("converter.err_summary_header", count=len(errors)))
        err_hdr.setObjectName("SectionHeader")
        card_v.addWidget(err_hdr)

        lines = []
        for idx, item in enumerate(errors, start=1):
            if isinstance(item, (tuple, list)) and len(item) >= 2:
                fname, msg = str(item[0]), str(item[1]).strip()
                indented = "\n   ".join(msg.splitlines()) if msg else ""
                lines.append(f"{idx}. {fname}\n   {indented}")
            else:
                lines.append(f"{idx}. {str(item).strip()}")
        error_report_text = "\n\n".join(lines)

        err_view = QPlainTextEdit()
        err_view.setReadOnly(True)
        err_view.setPlainText(error_report_text)
        err_view.setMinimumHeight(140)
        err_view.setMaximumHeight(280)
        card_v.addWidget(err_view)

    root.addWidget(card)

    btn_row = QHBoxLayout()
    btn_row.setSpacing(8)

    if errors:
        btn_copy = QPushButton(tr("converter.btn_copy_errors"))
        btn_copy.setCursor(Qt.CursorShape.PointingHandCursor)

        def _copy_errors():
            cb = QGuiApplication.clipboard()
            if cb:
                cb.setText(error_report_text)
            btn_copy.setText(tr("converter.btn_copied"))

        btn_copy.clicked.connect(_copy_errors)
        btn_row.addWidget(btn_copy)

        if allow_retry:
            btn_retry = QPushButton(tr("converter.btn_retry_failed"))
            btn_retry.setObjectName("SecondaryButton")
            btn_retry.setProperty("variant", "secondary")
            btn_retry.setCursor(Qt.CursorShape.PointingHandCursor)

            def _on_retry():
                retry_requested["value"] = True
                dlg.accept()

            btn_retry.clicked.connect(_on_retry)
            btn_row.addWidget(btn_retry)

    btn_row.addStretch()

    if output_dir and os.path.isdir(output_dir):
        btn_open = QPushButton(tr("converter.btn_open_folder"))
        btn_open.setObjectName("SecondaryButton")
        btn_open.setProperty("variant", "secondary")
        btn_open.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_open.clicked.connect(lambda: QDesktopServices.openUrl(QUrl.fromLocalFile(os.path.abspath(output_dir))))
        btn_row.addWidget(btn_open)

    btn_ok = QPushButton(tr("common.ok"))
    btn_ok.setObjectName("AccentButton")
    btn_ok.setProperty("variant", "primary")
    btn_ok.setFixedWidth(96)
    btn_ok.setCursor(Qt.CursorShape.PointingHandCursor)
    btn_ok.setDefault(True)
    btn_ok.clicked.connect(dlg.accept)
    btn_row.addWidget(btn_ok)
    root.addLayout(btn_row)

    try:
        dlg.exec()
    finally:
        dlg.deleteLater()
    return retry_requested["value"]


def show_themed_confirm(parent, title, text, confirm_label=None, cancel_label=None, icon_type="warning"):
    """Отображает тематическое окно подтверждения с двумя кнопками и возвращает True при подтверждении."""
    dlg = QDialog(parent)
    dlg.setWindowTitle(title)
    apply_themed_dialog_style(dlg, parent)
    dlg.setModal(True)
    dlg.setMinimumWidth(440)

    root = QVBoxLayout(dlg)
    root.setContentsMargins(20, 20, 20, 18)
    root.setSpacing(16)

    card = QFrame()
    card.setObjectName("SectionCard")
    c_layout = QHBoxLayout(card)
    c_layout.setContentsMargins(18, 16, 18, 16)
    c_layout.setSpacing(14)

    icon_lbl = _make_dialog_icon(icon_type, default="warning")
    c_layout.addWidget(icon_lbl, 0, Qt.AlignmentFlag.AlignTop)

    msg_box = QVBoxLayout()
    msg_box.setSpacing(6)
    t_lbl = QLabel(title)
    t_lbl.setObjectName("RowTitle")
    msg_box.addWidget(t_lbl)

    m_lbl = QLabel(text)
    m_lbl.setObjectName("RowDesc")
    m_lbl.setWordWrap(True)
    m_lbl.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
    msg_box.addWidget(m_lbl)

    c_layout.addLayout(msg_box, 1)
    root.addWidget(card)

    btn_row = QHBoxLayout()
    btn_row.addStretch()
    btn_cancel = QPushButton(cancel_label or tr("common.cancel"))
    btn_cancel.setCursor(Qt.CursorShape.PointingHandCursor)
    btn_cancel.clicked.connect(dlg.reject)
    btn_row.addWidget(btn_cancel)

    btn_confirm = QPushButton(confirm_label or tr("common.ok"))
    btn_confirm.setObjectName("AccentButton")
    btn_confirm.setProperty("variant", "primary")
    btn_confirm.setCursor(Qt.CursorShape.PointingHandCursor)
    btn_confirm.setDefault(True)
    btn_confirm.clicked.connect(dlg.accept)
    btn_row.addWidget(btn_confirm)
    root.addLayout(btn_row)

    try:
        return dlg.exec() == QDialog.DialogCode.Accepted
    finally:
        dlg.deleteLater()


def show_update_dialog(parent, title, text, download_label, later_label):
    """Отображает тематическое окно уведомления об обновлении с кнопкой скачивания."""
    return show_themed_confirm(parent, title, text, download_label, later_label, icon_type="info")


def ask_themed_text(parent, title, label_text, initial_text=""):
    """Отображает тематическое окно ввода текста в соответствии с выбранной темой."""
    dlg = QInputDialog(parent)
    dlg.setWindowTitle(title)
    dlg.setLabelText(label_text)
    dlg.setTextValue(initial_text)
    dlg.setOkButtonText(tr("common.save"))
    dlg.setCancelButtonText(tr("common.cancel"))
    dlg.setOption(QInputDialog.InputDialogOption.UsePlainTextEditForTextInput, False)
    apply_themed_dialog_style(dlg, parent)
    dlg.setMinimumWidth(380)
    try:
        ok = dlg.exec() == QDialog.DialogCode.Accepted
        return dlg.textValue(), ok
    finally:
        dlg.deleteLater()



class SegmentedTabBar(QTabBar):
    """QTabBar с векторной скруглённой капсулой-треком (цвета задаются через QSS)."""

    _live_instances: set = set()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("SegmentedTabBar")
        self._track_color = QColor("#E6EBF2")
        self._track_border_color = QColor("#CBD5E1")
        self.setDrawBase(False)
        self.setExpanding(False)
        self.setUsesScrollButtons(False)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        # Удерживаем Python-обёртку до фактического C++ ~QObject (destroyed), чтобы
        # при отложенном QEvent::PolishRequest / DeferredDelete Qt не видел базовый QTabBar
        # без @pyqtProperty trackColor / trackBorderColor.
        SegmentedTabBar._live_instances.add(self)
        self.destroyed.connect(lambda _obj=None, inst=self: SegmentedTabBar._live_instances.discard(inst))

    @pyqtProperty(QColor)
    def trackColor(self):
        return self._track_color

    @trackColor.setter
    def trackColor(self, col):
        self._track_color = QColor(col)
        self.update()

    @pyqtProperty(QColor)
    def trackBorderColor(self):
        return self._track_border_color

    @trackBorderColor.setter
    def trackBorderColor(self, col):
        self._track_border_color = QColor(col)
        self.update()

    def paintEvent(self, event):
        if self.count() > 0:
            painter = QPainter(self)
            painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
            rect = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
            radius = rect.height() / 2.0
            path = QPainterPath()
            path.addRoundedRect(rect, radius, radius)
            painter.fillPath(path, self._track_color)
            painter.setPen(QPen(self._track_border_color, 1.0))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawPath(path)
            painter.end()
        super().paintEvent(event)


def create_segmented_tabs(parent=None):
    """Создаёт QTabWidget с сегментированной капсулой вкладок."""
    tabs = QTabWidget(parent)
    tabs.setDocumentMode(False)
    bar = SegmentedTabBar(tabs)
    tabs._segmented_tab_bar = bar
    tabs.setTabBar(bar)
    # Принудительно применяем QSS-свойства, пока Python-обёртка SegmentedTabBar активна,
    # чтобы отложенный PolishRequest не пришёл к базовому C++ QTabBar при сборке мусора.
    bar.ensurePolished()
    return tabs


class ItemViewCheckboxProxyStyle(QProxyStyle):
    """Отрисовывает контрастные векторные чекбоксы в QTreeWidget / QListWidget для всех тем."""

    def drawPrimitive(self, element, option, painter, widget=None):
        if element == QStyle.PrimitiveElement.PE_IndicatorItemViewItemCheck:
            r = QRectF(option.rect)
            side = min(r.width(), r.height(), 16.0)
            box = QRectF(
                r.center().x() - side / 2.0,
                r.center().y() - side / 2.0,
                side,
                side,
            ).adjusted(0.75, 0.75, -0.75, -0.75)

            app_pal = QGuiApplication.palette()
            base_col = app_pal.base().color()
            accent = app_pal.highlight().color()
            mark_col = app_pal.highlightedText().color()
            is_hover = bool(option.state & QStyle.StateFlag.State_MouseOver)
            is_checked = bool(option.state & QStyle.StateFlag.State_On)
            is_partial = bool(option.state & QStyle.StateFlag.State_NoChange)

            painter.save()
            painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)

            if is_checked or is_partial:
                painter.setPen(QPen(accent, 1.5))
                painter.setBrush(accent)
                painter.drawRoundedRect(box, 3.5, 3.5)
                pen_mark = QPen(
                    mark_col,
                    2.0,
                    Qt.PenStyle.SolidLine,
                    Qt.PenCapStyle.RoundCap,
                    Qt.PenJoinStyle.RoundJoin,
                )
                painter.setPen(pen_mark)
                if is_checked:
                    p1 = QPointF(box.left() + box.width() * 0.22, box.top() + box.height() * 0.52)
                    p2 = QPointF(box.left() + box.width() * 0.43, box.top() + box.height() * 0.73)
                    p3 = QPointF(box.left() + box.width() * 0.78, box.top() + box.height() * 0.29)
                    painter.drawLine(p1, p2)
                    painter.drawLine(p2, p3)
                else:
                    y = box.center().y()
                    painter.drawLine(
                        QPointF(box.left() + box.width() * 0.24, y),
                        QPointF(box.right() - box.width() * 0.24, y),
                    )
            else:
                border_col = QColor(option.palette.windowText().color())
                border_col.setAlpha(120)
                border = accent if is_hover else border_col
                painter.setPen(QPen(border, 1.5))
                painter.setBrush(base_col)
                painter.drawRoundedRect(box, 3.5, 3.5)

            painter.restore()
            return
        super().drawPrimitive(element, option, painter, widget)

