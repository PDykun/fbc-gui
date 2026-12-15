"""Модальный диалог входа в аккаунт Author.Today по логину и паролю с поддержкой 2FA."""

from __future__ import annotations

from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import (
    QDialog,
    QFormLayout,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QVBoxLayout,
)

from core.i18n import tr
from core.online_libraries import (
    DEFAULT_AUTHOR_TODAY_URL,
    PROVIDER_AUTHOR_TODAY,
    AuthorTodayLibraryProvider,
    LibrarySourceConfig,
)
from core.workers import BackgroundTaskWorker, stop_qthread_safely
from ui.dialogs.common import apply_themed_dialog_style


class AuthorTodayLoginDialog(QDialog):
    """Окно авторизации в Author.Today через официальный API (с поддержкой 2FA-кода из письма)."""

    def __init__(self, parent=None, *, base_url: str = DEFAULT_AUTHOR_TODAY_URL):
        super().__init__(parent)
        self._base_url = str(base_url or DEFAULT_AUTHOR_TODAY_URL).strip() or DEFAULT_AUTHOR_TODAY_URL
        self._worker: BackgroundTaskWorker | None = None
        self._awaiting_code = False

        self.result_token: str = ""
        self.result_expires: str = ""

        self.setWindowTitle(tr("online_lib.dlg_at_login_title"))
        self.setMinimumWidth(440)
        self.setModal(True)

        self._build_ui()
        apply_themed_dialog_style(self, parent)

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(18, 16, 18, 16)
        root.setSpacing(12)

        hint_lbl = QLabel(tr("online_lib.at_login_hint"))
        hint_lbl.setObjectName("RowDesc")
        hint_lbl.setWordWrap(True)
        root.addWidget(hint_lbl)

        card = QFrame()
        card.setObjectName("SectionCard")
        form = QFormLayout(card)
        form.setContentsMargins(14, 12, 14, 12)
        form.setSpacing(10)
        form.setLabelAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)

        self.login_edit = QLineEdit()
        self.login_edit.setPlaceholderText(tr("online_lib.ph_at_login"))
        form.addRow(tr("online_lib.lbl_username"), self.login_edit)

        self.password_edit = QLineEdit()
        self.password_edit.setEchoMode(QLineEdit.EchoMode.Password)
        self.password_edit.setPlaceholderText(tr("online_lib.ph_password"))
        self.password_edit.returnPressed.connect(self._on_submit)
        form.addRow(tr("online_lib.lbl_password"), self.password_edit)

        self.code_lbl = QLabel(tr("online_lib.lbl_at_2fa_code"))
        self.code_edit = QLineEdit()
        self.code_edit.setPlaceholderText(tr("online_lib.ph_at_2fa_code"))
        self.code_edit.returnPressed.connect(self._on_submit)
        form.addRow(self.code_lbl, self.code_edit)

        self.code_lbl.setVisible(False)
        self.code_edit.setVisible(False)

        root.addWidget(card)

        self.status_lbl = QLabel("")
        self.status_lbl.setObjectName("RowDesc")
        self.status_lbl.setWordWrap(True)
        root.addWidget(self.status_lbl)

        btn_row = QHBoxLayout()
        btn_row.setSpacing(8)
        btn_row.addStretch(1)

        self.btn_cancel = QPushButton(tr("common.cancel"))
        self.btn_cancel.clicked.connect(self.reject)
        btn_row.addWidget(self.btn_cancel)

        self.btn_login = QPushButton(tr("online_lib.btn_at_sign_in"))
        self.btn_login.setObjectName("AccentButton")
        self.btn_login.setProperty("variant", "primary")
        self.btn_login.clicked.connect(self._on_submit)
        btn_row.addWidget(self.btn_login)

        root.addLayout(btn_row)

    def _set_status(self, text: str, status: str = "") -> None:
        self.status_lbl.setText(text)
        self.status_lbl.setProperty("status", status)
        st = self.status_lbl.style()
        if st is not None:
            st.unpolish(self.status_lbl)
            st.polish(self.status_lbl)

    def _set_busy(self, busy: bool) -> None:
        self.login_edit.setEnabled(not busy and not self._awaiting_code)
        self.password_edit.setEnabled(not busy and not self._awaiting_code)
        self.code_edit.setEnabled(not busy)
        self.btn_login.setEnabled(not busy)

    def _on_submit(self) -> None:
        if self._worker is not None and self._worker.isRunning():
            return
        login = self.login_edit.text().strip()
        password = self.password_edit.text()
        code = self.code_edit.text().strip() if self._awaiting_code else ""

        if not login or not password:
            self._set_status(tr("online_lib.err_at_empty_creds"), "err")
            if not login:
                self.login_edit.setFocus()
            else:
                self.password_edit.setFocus()
            return
        if self._awaiting_code and not code:
            self._set_status(tr("online_lib.err_at_empty_code"), "err")
            self.code_edit.setFocus()
            return

        self._set_busy(True)
        self._set_status(tr("online_lib.at_login_checking"), "info")

        def _run():
            src = LibrarySourceConfig(
                source_id="author_today_login_probe",
                provider_type=PROVIDER_AUTHOR_TODAY,
                name="Author.Today",
                url=self._base_url,
            )
            provider = AuthorTodayLibraryProvider(src)
            return provider.login_by_password(login, password, code=code, save=False)

        worker = BackgroundTaskWorker(_run, parent=self)
        self._worker = worker
        worker.finished_task.connect(self._on_finished)
        worker.finished.connect(worker.deleteLater)
        worker.start()

    def _on_finished(self, res, err) -> None:
        self._worker = None
        if err is not None:
            self._set_busy(False)
            self._set_status(str(err), "err")
            return

        if not isinstance(res, dict):
            self._set_busy(False)
            self._set_status(tr("common.error"), "err")
            return

        if res.get("requires_code"):
            self._awaiting_code = True
            self.code_lbl.setVisible(True)
            self.code_edit.setVisible(True)
            self.btn_login.setText(tr("online_lib.btn_at_confirm_code"))
            self._set_busy(False)
            self._set_status(tr("online_lib.at_login_2fa_sent"), "info")
            self.code_edit.setFocus()
            return

        token = str(res.get("token") or "").strip()
        if not token:
            self._set_busy(False)
            self._set_status(tr("common.error"), "err")
            return

        self.result_token = token
        self.result_expires = str(res.get("expires") or "")
        self.accept()

    def closeEvent(self, event) -> None:
        if self._worker is not None:
            stop_qthread_safely(self._worker, timeout_ms=1500)
            self._worker = None
        super().closeEvent(event)

    def reject(self) -> None:
        if self._worker is not None:
            stop_qthread_safely(self._worker, timeout_ms=1500)
            self._worker = None
        super().reject()
