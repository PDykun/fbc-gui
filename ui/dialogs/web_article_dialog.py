"""Диалог добавления веб-статьи по URL с Readability-очисткой и превью обложки."""

from __future__ import annotations

import threading

from PyQt6.QtCore import Qt, QThread, pyqtSignal
from PyQt6.QtGui import QPixmap
from PyQt6.QtWidgets import (
    QApplication,
    QCheckBox,
    QDialog,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPlainTextEdit,
    QProgressBar,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from core.i18n import tr
from core.updater import is_safe_http_url
from core.web_article import (
    WebArticle,
    fetch_and_extract_web_article,
    normalize_article_url,
    render_web_article_preview_cover,
)
from core.workers import stop_qthread_safely
from ui.dialogs.common import apply_themed_dialog_style
from ui.svg_icons import SvgIconLabel
from ui.theme import create_section_card


class WebArticleFetchWorker(QThread):
    """Фоновый отменяемый воркер загрузки статьи, очистки и рендера обложки-превью."""

    progress_changed = pyqtSignal(str, int, int)  # stage: page|extract|images|cover, done, total
    finished_fetch = pyqtSignal(object, bytes, str, str)  # article, cover_bytes, cover_mime, error

    def __init__(
        self,
        url: str,
        *,
        include_images: bool = True,
        fonts_dir: str | None = None,
        fetcher=None,
        parent=None,
    ):
        super().__init__(parent)
        self._url = str(url or "").strip()
        self._include_images = bool(include_images)
        self._fonts_dir = fonts_dir
        self._fetcher = fetcher
        self._cancel_event = threading.Event()

    def cancel(self) -> None:
        self._cancel_event.set()
        self.requestInterruption()

    def _emit_progress(self, stage: str, done: int, total: int) -> None:
        if not self._cancel_event.is_set():
            self.progress_changed.emit(stage, int(done), int(total))

    def run(self) -> None:
        try:
            if callable(self._fetcher):
                article = self._fetcher(self._url, self._include_images, self._cancel_event)
            else:
                article = fetch_and_extract_web_article(
                    self._url,
                    include_images=self._include_images,
                    cancel_event=self._cancel_event,
                    progress_cb=self._emit_progress,
                )
            if self._cancel_event.is_set():
                self.finished_fetch.emit(None, b"", "", "")
                return
            self._emit_progress("cover", 0, 0)
            cov_bytes, cov_mime = render_web_article_preview_cover(article, fonts_dir=self._fonts_dir)
            if self._cancel_event.is_set():
                self.finished_fetch.emit(None, b"", "", "")
                return
            self.finished_fetch.emit(article, cov_bytes, cov_mime, "")
        except Exception as e:
            if self._cancel_event.is_set():
                self.finished_fetch.emit(None, b"", "", "")
            else:
                self.finished_fetch.emit(None, b"", "", str(e))


class WebArticleDialog(QDialog):
    """Модальный диалог загрузки веб-статьи по URL с предпросмотром и отправкой в очередь / на ридер."""

    def __init__(
        self,
        parent=None,
        *,
        initial_url: str = "",
        fonts_dir: str | None = None,
        worker_factory=None,
        fetcher=None,
    ):
        super().__init__(parent)
        self._fonts_dir = fonts_dir
        self._worker_factory = worker_factory
        self._fetcher = fetcher
        self._worker: QThread | None = None

        self._article: WebArticle | None = None
        self._cover_bytes: bytes = b""
        self._cover_mime: str = "image/jpeg"
        self._orig_title: str = ""
        self._orig_author: str = ""
        self._chosen_action: str = "queue"

        self.setWindowTitle(tr("web_article.dlg_title"))
        apply_themed_dialog_style(self, parent)
        self.setModal(True)
        self.setMinimumSize(700, 540)

        self._build_ui()

        start_url = str(initial_url or "").strip()
        if not start_url:
            cb = QApplication.clipboard()
            if cb is not None:
                clip_txt = str(cb.text() or "").strip()
                if is_safe_http_url(clip_txt, allow_relative=False, require_https=False) and "\n" not in clip_txt:
                    start_url = clip_txt
        if start_url:
            self.url_edit.setText(start_url)
            if initial_url:
                self._start_fetch()

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(20, 18, 20, 16)
        root.setSpacing(12)

        # Верхняя карточка ввода URL
        url_card, u_lay = create_section_card(tr("web_article.sec_url"))
        u_lay.setSpacing(8)

        url_row = QHBoxLayout()
        url_row.setSpacing(8)
        self.url_edit = QLineEdit()
        self.url_edit.setPlaceholderText(tr("web_article.url_placeholder"))
        self.url_edit.setClearButtonEnabled(True)
        self.url_edit.returnPressed.connect(self._on_fetch_clicked)
        url_row.addWidget(self.url_edit, 1)

        self.btn_fetch = QPushButton(tr("web_article.btn_fetch"))
        self.btn_fetch.setObjectName("AccentButton")
        self.btn_fetch.setProperty("variant", "primary")
        self.btn_fetch.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_fetch.clicked.connect(self._on_fetch_clicked)
        url_row.addWidget(self.btn_fetch)
        u_lay.addLayout(url_row)

        opts_row = QHBoxLayout()
        opts_row.setSpacing(14)
        self.chk_include_images = QCheckBox(tr("web_article.chk_include_images"))
        self.chk_include_images.setChecked(True)
        self.chk_include_images.setCursor(Qt.CursorShape.PointingHandCursor)
        opts_row.addWidget(self.chk_include_images)

        self.chk_footnotes_for_links = QCheckBox(tr("web_article.chk_footnotes_links"))
        self.chk_footnotes_for_links.setChecked(False)
        self.chk_footnotes_for_links.setCursor(Qt.CursorShape.PointingHandCursor)
        opts_row.addWidget(self.chk_footnotes_for_links)
        opts_row.addStretch(1)
        u_lay.addLayout(opts_row)

        self.pb_fetch = QProgressBar()
        self.pb_fetch.setObjectName("ConversionProgressBar")
        self.pb_fetch.setRange(0, 0)
        self.pb_fetch.setFixedHeight(6)
        self.pb_fetch.setTextVisible(False)
        self.pb_fetch.setVisible(False)
        u_lay.addWidget(self.pb_fetch)

        self.lbl_status = QLabel("")
        self.lbl_status.setObjectName("RowDesc")
        self.lbl_status.setWordWrap(True)
        self.lbl_status.setVisible(False)
        u_lay.addWidget(self.lbl_status)

        root.addWidget(url_card)

        # Карточка предпросмотра статьи и метаданных
        self.preview_card, p_lay = create_section_card(tr("web_article.sec_preview"))
        p_lay.setSpacing(10)

        self.lbl_placeholder = QLabel(tr("web_article.preview_empty"))
        self.lbl_placeholder.setObjectName("RowDesc")
        self.lbl_placeholder.setWordWrap(True)
        self.lbl_placeholder.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.lbl_placeholder.setMinimumHeight(180)
        p_lay.addWidget(self.lbl_placeholder)

        self.preview_body = QWidget()
        self.preview_body.setVisible(False)
        body_row = QHBoxLayout(self.preview_body)
        body_row.setContentsMargins(0, 0, 0, 0)
        body_row.setSpacing(14)

        self.lbl_cover_preview = QLabel()
        self.lbl_cover_preview.setObjectName("CoverPanel")
        self.lbl_cover_preview.setFixedSize(160, 240)
        self.lbl_cover_preview.setAlignment(Qt.AlignmentFlag.AlignCenter)
        body_row.addWidget(self.lbl_cover_preview, 0, Qt.AlignmentFlag.AlignTop)

        meta_col = QVBoxLayout()
        meta_col.setContentsMargins(0, 0, 0, 0)
        meta_col.setSpacing(8)

        form = QFormLayout()
        form.setContentsMargins(0, 0, 0, 0)
        form.setSpacing(6)
        self.edit_title = QLineEdit()
        self.edit_author = QLineEdit()
        self.edit_series = QLineEdit()
        form.addRow(tr("web_article.lbl_title"), self.edit_title)
        form.addRow(tr("web_article.lbl_author"), self.edit_author)
        form.addRow(tr("web_article.lbl_series"), self.edit_series)
        meta_col.addLayout(form)

        self.lbl_stats = QLabel("")
        self.lbl_stats.setObjectName("RowDesc")
        self.lbl_stats.setProperty("mono", True)
        self.lbl_stats.setWordWrap(True)
        meta_col.addWidget(self.lbl_stats)

        self.warn_wrap = QWidget()
        self.warn_wrap.setVisible(False)
        w_row = QHBoxLayout(self.warn_wrap)
        w_row.setContentsMargins(0, 0, 0, 0)
        w_row.setSpacing(6)
        w_row.addWidget(SvgIconLabel("warning", icon_size=14))
        self.lbl_low_content = QLabel(tr("web_article.warn_low_content"))
        self.lbl_low_content.setObjectName("RowDesc")
        self.lbl_low_content.setWordWrap(True)
        w_row.addWidget(self.lbl_low_content, 1)
        meta_col.addWidget(self.warn_wrap)

        self.txt_excerpt = QPlainTextEdit()
        self.txt_excerpt.setReadOnly(True)
        self.txt_excerpt.setMaximumHeight(96)
        meta_col.addWidget(self.txt_excerpt, 1)

        body_row.addLayout(meta_col, 1)
        p_lay.addWidget(self.preview_body)
        root.addWidget(self.preview_card, 1)

        # Нижняя панель действий
        footer = QHBoxLayout()
        footer.setSpacing(10)
        footer.addStretch(1)

        self.btn_cancel = QPushButton(tr("common.cancel"))
        self.btn_cancel.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_cancel.clicked.connect(self.reject)
        footer.addWidget(self.btn_cancel)

        self.btn_add_queue = QPushButton(tr("web_article.btn_add_queue"))
        self.btn_add_queue.setObjectName("SecondaryButton")
        self.btn_add_queue.setProperty("variant", "secondary")
        self.btn_add_queue.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_add_queue.setEnabled(False)
        self.btn_add_queue.clicked.connect(lambda: self._accept_action("queue"))
        footer.addWidget(self.btn_add_queue)

        self.btn_send_reader = QPushButton(tr("web_article.btn_send_reader"))
        self.btn_send_reader.setObjectName("AccentButton")
        self.btn_send_reader.setProperty("variant", "primary")
        self.btn_send_reader.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_send_reader.setEnabled(False)
        self.btn_send_reader.clicked.connect(lambda: self._accept_action("send_reader"))
        footer.addWidget(self.btn_send_reader)

        root.addLayout(footer)

    def _on_fetch_clicked(self) -> None:
        if self._worker is not None and self._worker.isRunning():
            self._stop_worker()
            self._set_loading_state(False)
            self._show_status(tr("web_article.status_cancelled"))
            return
        self._start_fetch()

    def _start_fetch(self) -> None:
        raw_url = normalize_article_url(self.url_edit.text())
        if not raw_url or not is_safe_http_url(raw_url, allow_relative=False, require_https=False):
            self._show_status(tr("web_article.err_invalid_url"))
            return
        self.url_edit.setText(raw_url)
        self._stop_worker()
        self._set_loading_state(True)
        self._show_status(tr("web_article.status_loading"))

        if callable(self._worker_factory):
            worker = self._worker_factory(raw_url, self.chk_include_images.isChecked(), self)
        else:
            worker = WebArticleFetchWorker(
                raw_url,
                include_images=self.chk_include_images.isChecked(),
                fonts_dir=self._fonts_dir,
                fetcher=self._fetcher,
                parent=self,
            )
        self._worker = worker
        if hasattr(worker, "progress_changed"):
            worker.progress_changed.connect(self._on_fetch_progress)
        worker.finished_fetch.connect(self._on_fetch_finished)
        worker.finished.connect(worker.deleteLater)
        worker.start()

    def _on_fetch_progress(self, stage: str, done: int, total: int) -> None:
        if stage == "page":
            self.pb_fetch.setRange(0, 0)
            self._show_status(tr("web_article.status_loading"))
        elif stage == "extract":
            self.pb_fetch.setRange(0, 0)
            self._show_status(tr("web_article.status_extracting"))
        elif stage == "images" and total > 0:
            self.pb_fetch.setRange(0, total)
            self.pb_fetch.setValue(min(done, total))
            self._show_status(tr("web_article.status_images", done=done, total=total))
        elif stage == "cover":
            self.pb_fetch.setRange(0, 0)
            self._show_status(tr("web_article.status_cover"))

    def _set_loading_state(self, loading: bool) -> None:
        if loading:
            self.pb_fetch.setRange(0, 0)
        self.pb_fetch.setVisible(loading)
        self.url_edit.setEnabled(not loading)
        self.chk_include_images.setEnabled(not loading)
        self.btn_fetch.setText(tr("common.cancel") if loading else tr("web_article.btn_fetch"))
        has_art = self._article is not None and not loading
        self.btn_add_queue.setEnabled(has_art)
        self.btn_send_reader.setEnabled(has_art)

    def _show_status(self, text: str) -> None:
        self.lbl_status.setText(text)
        self.lbl_status.setVisible(bool(text))

    def _on_fetch_finished(self, article, cover_bytes: bytes, cover_mime: str, error: str) -> None:
        self._worker = None
        self._set_loading_state(False)
        if error:
            self._show_status(tr("web_article.err_fetch", e=error))
            return
        if article is None:
            return

        self._article = article
        self._cover_bytes = bytes(cover_bytes or b"")
        self._cover_mime = cover_mime or "image/jpeg"
        self._orig_title = article.title
        self._orig_author = article.author

        self.edit_title.setText(article.title)
        self.edit_author.setText(article.author)
        self.edit_series.setText(article.series or article.site_name or article.domain)

        self.lbl_stats.setText(
            tr(
                "web_article.stats_line",
                domain=article.domain or article.site_name or "web",
                minutes=article.reading_minutes,
                words=article.word_count,
                images=len(article.images),
            )
        )
        self.warn_wrap.setVisible(bool(article.low_content_warning))

        excerpt = "\n\n".join(article.excerpt_paragraphs(max_paras=3, max_chars=500))
        if not excerpt:
            excerpt = article.description or ""
        self.txt_excerpt.setPlainText(excerpt)

        if self._cover_bytes:
            pix = QPixmap()
            pix.loadFromData(self._cover_bytes)
            if not pix.isNull():
                self.lbl_cover_preview.setPixmap(
                    pix.scaled(
                        self.lbl_cover_preview.size(),
                        Qt.AspectRatioMode.KeepAspectRatio,
                        Qt.TransformationMode.SmoothTransformation,
                    )
                )

        self.lbl_placeholder.setVisible(False)
        self.preview_body.setVisible(True)
        self._show_status("")
        self.btn_add_queue.setEnabled(True)
        self.btn_send_reader.setEnabled(True)

    def _accept_action(self, action: str) -> None:
        if self._article is None:
            return
        self._chosen_action = action
        new_title = self.edit_title.text().strip() or self._article.title
        new_author = self.edit_author.text().strip() or self._article.author
        new_series = self.edit_series.text().strip()

        meta_changed = (new_title != self._orig_title) or (new_author != self._orig_author)
        self._article.title = new_title
        self._article.author = new_author
        self._article.series = new_series

        if meta_changed or not self._cover_bytes:
            self._cover_bytes, self._cover_mime = render_web_article_preview_cover(
                self._article, fonts_dir=self._fonts_dir
            )
        self.accept()

    def _stop_worker(self) -> None:
        worker = self._worker
        if worker is not None:
            self._worker = None
            if hasattr(worker, "cancel"):
                try:
                    worker.cancel()
                except RuntimeError:
                    pass
            stop_qthread_safely(worker, timeout_ms=2500)

    def reject(self) -> None:
        self._stop_worker()
        super().reject()

    def closeEvent(self, event) -> None:
        self._stop_worker()
        super().closeEvent(event)

    def get_result(self) -> dict:
        return {
            "article": self._article,
            "cover_bytes": self._cover_bytes,
            "cover_mime": self._cover_mime,
            "include_images": self.chk_include_images.isChecked(),
            "footnotes_for_links": self.chk_footnotes_for_links.isChecked(),
            "action": self._chosen_action,
        }
