"""Модальный диалог встроенного Wi-Fi / LAN-сервера («Отдать по QR-коду»)."""

from __future__ import annotations

from PyQt6.QtCore import Qt, QUrl, pyqtSignal
from PyQt6.QtGui import QColor, QDesktopServices, QGuiApplication, QPainter, QPixmap
from PyQt6.QtWidgets import (
    QCheckBox,
    QDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPlainTextEdit,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from core.fs_utils import format_bytes_human
from core.i18n import tr
from core.qr_code import generate_qr_matrix
from ui.dialogs.common import apply_themed_dialog_style
from ui.theme import FormatComboBox, PillSelector


def render_qr_pixmap(text: str, size_px: int = 210, *, dpr: float = 1.0) -> QPixmap:
    """Рендерит QR-код в чёткий QPixmap с белой рамкой (quiet zone) и поддержкой HiDPI."""
    matrix = generate_qr_matrix(text)
    n = len(matrix)
    border = 4
    total_modules = n + 2 * border
    phys_size = max(total_modules, int(round(size_px * max(1.0, float(dpr)))))
    cell = max(1, phys_size // total_modules)
    actual_px = cell * total_modules

    pm = QPixmap(actual_px, actual_px)
    pm.fill(QColor("#FFFFFF"))
    painter = QPainter(pm)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, False)
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(QColor("#000000"))
    for r, row in enumerate(matrix):
        y = (r + border) * cell
        for c, dark in enumerate(row):
            if dark:
                x = (c + border) * cell
                painter.drawRect(x, y, cell, cell)
    painter.end()
    if dpr > 1.0:
        pm.setDevicePixelRatio(dpr)
    return pm


class LanServerDialog(QDialog):
    """Диалог активного Wi-Fi / LAN-сервера с QR-кодом, выбором интерфейса, защитой и журналом передач."""

    transfer_received = pyqtSignal(dict)
    settings_apply_requested = pyqtSignal(dict)
    stop_server_requested = pyqtSignal()
    background_mode_changed = pyqtSignal(bool)

    def __init__(
        self,
        parent,
        *,
        ips: list[str],
        port: int,
        url_builder,
        opds_url_builder=None,
        kosync_url_builder=None,
        opds_badge_text: str = "",
        initial_mode: str = "web",
        books_count: int = 0,
        ready_count: int = 0,
        auth_mode: str = "none",
        lan_only: bool = True,
        username: str = "fbc",
        password: str = "",
        background_mode: bool = False,
        initial_transfers: list[dict] | None = None,
    ) -> None:
        super().__init__(parent)
        self._ips = list(ips or ["127.0.0.1"])
        self._port = int(port or 0)
        self._url_builder = url_builder
        self._opds_url_builder = opds_url_builder
        self._kosync_url_builder = kosync_url_builder
        self._opds_badge_text = str(opds_badge_text or "")
        if initial_mode == "kosync" and kosync_url_builder is not None:
            self._active_mode = "kosync"
        elif initial_mode == "opds" and opds_url_builder is not None:
            self._active_mode = "opds"
        else:
            self._active_mode = "web"
        self._books_count = int(books_count or 0)
        self._ready_count = int(ready_count or 0)
        self._current_url = ""
        self._explicit_stop = False

        self.setWindowTitle(tr("lan_server.dlg_title"))
        apply_themed_dialog_style(self, parent)
        self.setModal(True)
        self.setMinimumWidth(620)

        root = QVBoxLayout(self)
        root.setContentsMargins(20, 18, 20, 18)
        root.setSpacing(14)

        # Заголовок и описание
        hdr_title = QLabel(tr("lan_server.dlg_heading"))
        hdr_title.setObjectName("RowTitle")
        root.addWidget(hdr_title)

        hdr_desc = QLabel(tr("lan_server.dlg_subtitle"))
        hdr_desc.setObjectName("RowDesc")
        hdr_desc.setWordWrap(True)
        root.addWidget(hdr_desc)

        # Основная карточка: QR слева + URL и управление справа
        main_card = QFrame()
        main_card.setObjectName("SectionCard")
        card_lay = QHBoxLayout(main_card)
        card_lay.setContentsMargins(16, 16, 16, 16)
        card_lay.setSpacing(18)

        # Левая колонка: QR-код
        qr_col = QVBoxLayout()
        qr_col.setAlignment(Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignHCenter)
        qr_col.setSpacing(8)

        self.qr_label = QLabel()
        self.qr_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.qr_label.setFixedSize(218, 218)
        self.qr_label.setStyleSheet(
            "QLabel { background: #FFFFFF; border: 1px solid #CBD5E1; border-radius: 10px; padding: 4px; }"
        )
        qr_col.addWidget(self.qr_label)

        self.lbl_books_badge = QLabel()
        self.lbl_books_badge.setObjectName("RowDesc")
        self.lbl_books_badge.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.lbl_books_badge.setWordWrap(True)
        qr_col.addWidget(self.lbl_books_badge)
        card_lay.addLayout(qr_col)

        # Правая колонка: режим Web/OPDS, URL, интерфейс, защита
        info_col = QVBoxLayout()
        info_col.setSpacing(10)

        self.mode_selector = None
        mode_options = [(tr("lan_server.mode_web"), "web")]
        if self._opds_url_builder is not None:
            mode_options.append((tr("lan_server.mode_opds"), "opds"))
        if self._kosync_url_builder is not None:
            mode_options.append((tr("lan_server.mode_kosync"), "kosync"))
        if len(mode_options) > 1:
            self.mode_selector = PillSelector(
                mode_options,
                default=self._active_mode,
                callback=self._on_mode_changed,
                segmented=True,
            )
            info_col.addWidget(self.mode_selector)

        self.lbl_url_hdr = QLabel(tr("lan_server.lbl_address"))
        self.lbl_url_hdr.setObjectName("SectionHeader")
        info_col.addWidget(self.lbl_url_hdr)

        self.lbl_url = QLabel()
        self.lbl_url.setObjectName("RowTitle")
        self.lbl_url.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.lbl_url.setWordWrap(True)
        self.lbl_url.setStyleSheet("font-size: 16px; font-weight: 700; padding: 4px 0;")
        info_col.addWidget(self.lbl_url)

        url_btns = QHBoxLayout()
        url_btns.setSpacing(8)
        self.btn_copy_url = QPushButton(tr("lan_server.btn_copy_url"))
        self.btn_copy_url.setObjectName("SecondaryButton")
        self.btn_copy_url.setProperty("variant", "secondary")
        self.btn_copy_url.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_copy_url.clicked.connect(self._copy_url)
        url_btns.addWidget(self.btn_copy_url)

        self.btn_open_browser = QPushButton(tr("lan_server.btn_open_browser"))
        self.btn_open_browser.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_open_browser.clicked.connect(self._open_in_browser)
        url_btns.addWidget(self.btn_open_browser)
        url_btns.addStretch()
        info_col.addLayout(url_btns)

        # Выбор сетевого интерфейса (если адресов больше одного)
        ip_row = QHBoxLayout()
        ip_row.setSpacing(8)
        lbl_ip = QLabel(tr("lan_server.lbl_interface"))
        lbl_ip.setObjectName("RowDesc")
        ip_row.addWidget(lbl_ip)
        self.ip_combo = FormatComboBox()
        for ip in self._ips:
            self.ip_combo.addItem(ip, ip)
        self.ip_combo.currentIndexChanged.connect(lambda _idx: self._refresh_url_and_qr())
        ip_row.addWidget(self.ip_combo, 1)
        info_col.addLayout(ip_row)

        # Режим доступа
        auth_row = QHBoxLayout()
        auth_row.setSpacing(8)
        lbl_auth = QLabel(tr("lan_server.lbl_auth_mode"))
        lbl_auth.setObjectName("RowDesc")
        auth_row.addWidget(lbl_auth)
        self.auth_combo = FormatComboBox()
        for key, val in (
            ("lan_server.auth_none", "none"),
            ("lan_server.auth_token", "token"),
            ("lan_server.auth_basic", "basic"),
        ):
            self.auth_combo.addItem(tr(key), val)
        a_idx = self.auth_combo.findData(auth_mode if auth_mode in ("none", "token", "basic") else "none")
        self.auth_combo.setCurrentIndex(a_idx if a_idx >= 0 else 0)
        self.auth_combo.currentIndexChanged.connect(lambda _idx: self._sync_auth_fields_visibility())
        auth_row.addWidget(self.auth_combo, 1)
        info_col.addLayout(auth_row)

        # Поля логина и пароля (только для Basic Auth)
        self.basic_creds_wrap = QWidget()
        creds_lay = QHBoxLayout(self.basic_creds_wrap)
        creds_lay.setContentsMargins(0, 0, 0, 0)
        creds_lay.setSpacing(8)
        self.user_edit = QLineEdit(str(username or "fbc"))
        self.user_edit.setPlaceholderText(tr("lan_server.ph_username"))
        creds_lay.addWidget(self.user_edit, 1)

        self.pass_edit = QLineEdit(str(password or ""))
        self.pass_edit.setEchoMode(QLineEdit.EchoMode.Password)
        self.pass_edit.setPlaceholderText(tr("lan_server.ph_password"))
        creds_lay.addWidget(self.pass_edit, 1)
        info_col.addWidget(self.basic_creds_wrap)

        # Флаг "только LAN" + кнопка применения
        sec_row = QHBoxLayout()
        sec_row.setSpacing(8)
        self.chk_lan_only = QCheckBox(tr("lan_server.chk_lan_only"))
        self.chk_lan_only.setChecked(bool(lan_only))
        self.chk_lan_only.setCursor(Qt.CursorShape.PointingHandCursor)
        sec_row.addWidget(self.chk_lan_only, 1)

        self.btn_apply_access = QPushButton(tr("lan_server.btn_apply_access"))
        self.btn_apply_access.setObjectName("SecondaryButton")
        self.btn_apply_access.setProperty("variant", "secondary")
        self.btn_apply_access.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_apply_access.clicked.connect(self._emit_apply_settings)
        sec_row.addWidget(self.btn_apply_access)
        info_col.addLayout(sec_row)

        self.lbl_hint = QLabel(tr("lan_server.firewall_hint"))
        self.lbl_hint.setObjectName("RowDesc")
        self.lbl_hint.setWordWrap(True)
        info_col.addWidget(self.lbl_hint)

        info_col.addStretch()
        card_lay.addLayout(info_col, 1)
        root.addWidget(main_card)

        # Журнал передач текущей сессии
        log_card = QFrame()
        log_card.setObjectName("SectionCard")
        log_lay = QVBoxLayout(log_card)
        log_lay.setContentsMargins(14, 10, 14, 12)
        log_lay.setSpacing(6)

        lbl_log = QLabel(tr("lan_server.lbl_transfer_log"))
        lbl_log.setObjectName("SectionHeader")
        log_lay.addWidget(lbl_log)

        self.log_view = QPlainTextEdit()
        self.log_view.setReadOnly(True)
        self.log_view.setMaximumHeight(92)
        self.log_view.setPlaceholderText(tr("lan_server.log_empty"))
        log_lay.addWidget(self.log_view)
        root.addWidget(log_card)

        # Нижние кнопки и переключатель фонового режима
        footer = QHBoxLayout()
        footer.setSpacing(10)
        self.chk_keep_background = QCheckBox(tr("lan_server.chk_keep_background"))
        self.chk_keep_background.setChecked(bool(background_mode))
        self.chk_keep_background.setCursor(Qt.CursorShape.PointingHandCursor)
        self.chk_keep_background.toggled.connect(self._on_background_mode_toggled)
        footer.addWidget(self.chk_keep_background)
        footer.addStretch()

        self.btn_stop_server = QPushButton(tr("lan_server.btn_stop_server"))
        self.btn_stop_server.setObjectName("SecondaryButton")
        self.btn_stop_server.setProperty("variant", "secondary")
        self.btn_stop_server.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_stop_server.clicked.connect(self._on_stop_server_clicked)
        footer.addWidget(self.btn_stop_server)

        self.btn_close = QPushButton(tr("lan_server.btn_stop_and_close"))
        self.btn_close.setObjectName("AccentButton")
        self.btn_close.setProperty("variant", "primary")
        self.btn_close.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_close.setDefault(True)
        self.btn_close.clicked.connect(self.accept)
        footer.addWidget(self.btn_close)
        root.addLayout(footer)

        self.transfer_received.connect(self._append_transfer_event)
        for ev in (initial_transfers or ()):
            self._append_transfer_event(ev)
        self._sync_auth_fields_visibility()
        self._sync_background_buttons()
        self._refresh_books_badge()
        self._refresh_url_and_qr()

    @property
    def keep_running_on_close(self) -> bool:
        return (not self._explicit_stop) and self.chk_keep_background.isChecked()

    def _sync_background_buttons(self) -> None:
        keep_bg = self.chk_keep_background.isChecked()
        self.btn_stop_server.setVisible(keep_bg)
        self.btn_close.setText(tr("lan_server.btn_minimize_bg") if keep_bg else tr("lan_server.btn_stop_and_close"))

    def _on_background_mode_toggled(self, checked: bool) -> None:
        self._sync_background_buttons()
        self.background_mode_changed.emit(bool(checked))

    def _on_stop_server_clicked(self) -> None:
        self._explicit_stop = True
        self.stop_server_requested.emit()
        self.accept()

    def _sync_auth_fields_visibility(self) -> None:
        mode = self.auth_combo.currentData()
        self.basic_creds_wrap.setVisible(mode == "basic")

    def _normalize_mode(self, mode: str) -> str:
        if mode == "kosync" and self._kosync_url_builder is not None:
            return "kosync"
        if mode == "opds" and self._opds_url_builder is not None:
            return "opds"
        return "web"

    def _on_mode_changed(self, mode: str) -> None:
        self._active_mode = self._normalize_mode(mode)
        self._refresh_books_badge()
        self._refresh_url_and_qr()

    def set_mode(self, mode: str) -> None:
        target = self._normalize_mode(mode)
        if self.mode_selector is not None:
            self.mode_selector.set(target)
        self._on_mode_changed(target)

    def _refresh_books_badge(self) -> None:
        if self._active_mode == "kosync":
            self.lbl_books_badge.setText(tr("lan_server.kosync_badge"))
        elif self._active_mode == "opds":
            if self._opds_badge_text:
                self.lbl_books_badge.setText(self._opds_badge_text)
            else:
                self.lbl_books_badge.setText(tr("lan_server.opds_badge_queue_only", count=self._books_count))
        else:
            self.lbl_books_badge.setText(
                tr("lan_server.books_badge", total=self._books_count, ready=self._ready_count)
            )

    def update_server_endpoint(
        self,
        *,
        port: int,
        url_builder,
        opds_url_builder=None,
        kosync_url_builder=None,
        opds_badge_text: str | None = None,
        books_count: int | None = None,
        ready_count: int | None = None,
    ) -> None:
        self._port = int(port or 0)
        self._url_builder = url_builder
        if opds_url_builder is not None:
            self._opds_url_builder = opds_url_builder
        if kosync_url_builder is not None:
            self._kosync_url_builder = kosync_url_builder
        if opds_badge_text is not None:
            self._opds_badge_text = str(opds_badge_text)
        if books_count is not None:
            self._books_count = int(books_count)
        if ready_count is not None:
            self._ready_count = int(ready_count)
        self._refresh_books_badge()
        self._refresh_url_and_qr()

    def _refresh_url_and_qr(self) -> None:
        ip = self.ip_combo.currentData() or self._ips[0]
        if self._active_mode == "kosync" and callable(self._kosync_url_builder):
            url = self._kosync_url_builder(ip)
            self.lbl_url_hdr.setText(tr("lan_server.lbl_kosync_address"))
            self.lbl_hint.setText(tr("lan_server.kosync_client_hint"))
        elif self._active_mode == "opds" and callable(self._opds_url_builder):
            url = self._opds_url_builder(ip)
            self.lbl_url_hdr.setText(tr("lan_server.lbl_opds_address"))
            self.lbl_hint.setText(tr("lan_server.opds_client_hint"))
        else:
            url = self._url_builder(ip) if callable(self._url_builder) else f"http://{ip}:{self._port}/"
            self.lbl_url_hdr.setText(tr("lan_server.lbl_address"))
            self.lbl_hint.setText(tr("lan_server.firewall_hint"))
        self._current_url = url
        self.lbl_url.setText(url)
        try:
            dpr = float(self.devicePixelRatioF()) if hasattr(self, "devicePixelRatioF") else 1.0
            pm = render_qr_pixmap(url, size_px=206, dpr=dpr)
            self.qr_label.setPixmap(pm)
        except Exception:
            self.qr_label.setText("QR")
        self.btn_copy_url.setText(tr("lan_server.btn_copy_url"))

    def _copy_url(self) -> None:
        if not self._current_url:
            return
        cb = QGuiApplication.clipboard()
        if cb is not None:
            cb.setText(self._current_url)
        self.btn_copy_url.setText(tr("lan_server.btn_copied"))

    def _open_in_browser(self) -> None:
        if self._current_url:
            QDesktopServices.openUrl(QUrl(self._current_url))

    def _emit_apply_settings(self) -> None:
        self.settings_apply_requested.emit({
            "auth_mode": str(self.auth_combo.currentData() or "none"),
            "lan_only": bool(self.chk_lan_only.isChecked()),
            "username": self.user_edit.text().strip() or "fbc",
            "password": self.pass_edit.text(),
        })

    def _append_transfer_event(self, event: dict) -> None:
        ts = str(event.get("timestamp") or "")
        client = str(event.get("client_label") or "Device")
        fname = str(event.get("filename") or "")
        sz = format_bytes_human(int(event.get("size_bytes") or 0))
        line = f"[{ts}] {client} ← {fname} ({sz})"
        self.log_view.appendPlainText(line)
