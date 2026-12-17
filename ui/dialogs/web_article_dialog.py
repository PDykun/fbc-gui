"""Диалог добавления веб-статьи или дайджеста из нескольких URL с Readability-очисткой и превью обложки."""

from __future__ import annotations

import threading
from datetime import datetime

from PyQt6.QtCore import Qt, QThread, pyqtSignal
from PyQt6.QtGui import QPixmap
from PyQt6.QtWidgets import (
    QApplication,
    QButtonGroup,
    QCheckBox,
    QDialog,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QPlainTextEdit,
    QProgressBar,
    QPushButton,
    QRadioButton,
    QVBoxLayout,
    QWidget,
)

from core.i18n import tr
from core.updater import is_safe_http_url
from core.web_article import (
    WebArticle,
    WebDigest,
    fetch_and_extract_web_article,
    fetch_and_extract_web_digest,
    normalize_article_url,
    parse_article_urls,
    render_web_article_preview_cover,
    render_web_digest_preview_cover,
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


class WebDigestFetchWorker(QThread):
    """Фоновый отменяемый воркер загрузки нескольких статей для дайджеста/омнибуса."""

    progress_changed = pyqtSignal(int, int, str, str, int, int)  # idx, total, url, stage, done, sub_total
    finished_digest = pyqtSignal(list, list, bytes, str)  # articles, errors, cover_bytes, cover_mime

    def __init__(
        self,
        urls: list[str],
        *,
        include_images: bool = True,
        fonts_dir: str | None = None,
        fetcher=None,
        digest_title: str = "",
        digest_author: str = "",
        digest_series: str = "",
        parent=None,
    ):
        super().__init__(parent)
        self._urls = [str(u or "").strip() for u in (urls or []) if str(u or "").strip()]
        self._include_images = bool(include_images)
        self._fonts_dir = fonts_dir
        self._fetcher = fetcher
        self._digest_title = digest_title
        self._digest_author = digest_author
        self._digest_series = digest_series
        self._cancel_event = threading.Event()

    def cancel(self) -> None:
        self._cancel_event.set()
        self.requestInterruption()

    def _emit_progress(self, idx: int, total: int, url: str, stage: str, done: int, sub_total: int) -> None:
        if not self._cancel_event.is_set():
            self.progress_changed.emit(int(idx), int(total), str(url), str(stage), int(done), int(sub_total))

    def run(self) -> None:
        try:
            articles, errors = fetch_and_extract_web_digest(
                self._urls,
                include_images=self._include_images,
                cancel_event=self._cancel_event,
                progress_cb=self._emit_progress,
                article_fetcher=self._fetcher,
            )
            if self._cancel_event.is_set():
                self.finished_digest.emit([], [], b"", "")
                return
            cov_bytes = b""
            cov_mime = "image/jpeg"
            if articles:
                self._emit_progress(len(self._urls), len(self._urls), "", "cover", 0, 0)
                tmp_digest = WebDigest(
                    title=self._digest_title or "Web Digest",
                    author=self._digest_author,
                    series=self._digest_series,
                    articles=articles,
                )
                cov_bytes, cov_mime = render_web_digest_preview_cover(tmp_digest, fonts_dir=self._fonts_dir)
            if self._cancel_event.is_set():
                self.finished_digest.emit([], [], b"", "")
                return
            self.finished_digest.emit(articles, errors, cov_bytes, cov_mime)
        except Exception as e:
            if self._cancel_event.is_set():
                self.finished_digest.emit([], [], b"", "")
            else:
                self.finished_digest.emit([], [("", str(e))], b"", "")


class WebArticleDialog(QDialog):
    """Модальный диалог загрузки одной веб-статьи или дайджеста из нескольких URL."""

    def __init__(
        self,
        parent=None,
        *,
        initial_url: str = "",
        initial_urls: list[str] | None = None,
        fonts_dir: str | None = None,
        worker_factory=None,
        fetcher=None,
    ):
        super().__init__(parent)
        self._fonts_dir = fonts_dir
        self._worker_factory = worker_factory
        self._fetcher = fetcher
        self._worker: QThread | None = None

        self._mode: str = "single"
        self._article: WebArticle | None = None
        self._digest: WebDigest | None = None
        self._digest_errors: list[tuple[str, str]] = []
        self._updating_digest_list: bool = False
        self._cover_bytes: bytes = b""
        self._cover_mime: str = "image/jpeg"
        self._orig_title: str = ""
        self._orig_author: str = ""
        self._chosen_action: str = "queue"

        self.setWindowTitle(tr("web_article.dlg_title"))
        apply_themed_dialog_style(self, parent)
        self.setModal(True)
        self.setMinimumSize(740, 580)

        self._build_ui()

        clean_initial_urls = parse_article_urls("\n".join(initial_urls or [])) if initial_urls else []
        start_url = str(initial_url or "").strip()

        if len(clean_initial_urls) >= 2:
            self.set_mode("digest")
            self.urls_edit.setPlainText("\n".join(clean_initial_urls))
            self._start_fetch()
        elif len(clean_initial_urls) == 1 and not start_url:
            self.url_edit.setText(clean_initial_urls[0])
            self._start_fetch()
        elif start_url:
            self.url_edit.setText(start_url)
            self._start_fetch()
        else:
            cb = QApplication.clipboard()
            if cb is not None:
                clip_txt = str(cb.text() or "").strip()
                clip_urls = parse_article_urls(clip_txt)
                if len(clip_urls) >= 2:
                    self.set_mode("digest")
                    self.urls_edit.setPlainText("\n".join(clip_urls))
                elif (
                    is_safe_http_url(clip_txt, allow_relative=False, require_https=False)
                    and "\n" not in clip_txt
                ):
                    self.url_edit.setText(clip_txt)

    def is_digest_mode(self) -> bool:
        return self._mode == "digest"

    def set_mode(self, mode: str) -> None:
        target = "digest" if mode == "digest" else "single"
        if target == self._mode:
            return
        self._stop_worker()
        self._mode = target
        is_dig = target == "digest"

        self.rb_mode_single.blockSignals(True)
        self.rb_mode_digest.blockSignals(True)
        self.rb_mode_single.setChecked(not is_dig)
        self.rb_mode_digest.setChecked(is_dig)
        self.rb_mode_single.blockSignals(False)
        self.rb_mode_digest.blockSignals(False)

        self.single_url_wrap.setVisible(not is_dig)
        self.digest_urls_wrap.setVisible(is_dig)
        self.txt_excerpt.setVisible(not is_dig)
        self.digest_articles_wrap.setVisible(is_dig)
        self.warn_wrap.setVisible(not is_dig and bool(self._article and self._article.low_content_warning))

        self.lbl_placeholder.setText(
            tr("web_article.preview_empty_digest") if is_dig else tr("web_article.preview_empty")
        )

        # Переносим одиночный URL в поле дайджеста, если оно пустое
        if is_dig and not self.urls_edit.toPlainText().strip() and self.url_edit.text().strip():
            self.urls_edit.setPlainText(self.url_edit.text().strip())

        self._show_status("")
        self._sync_preview_visibility()
        self._set_loading_state(False)

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(20, 18, 20, 16)
        root.setSpacing(12)

        # Верхняя карточка ввода URL / списка URL
        url_card, u_lay = create_section_card(tr("web_article.sec_url"))
        u_lay.setSpacing(8)

        # Переключатель режима: Одиночная статья / Дайджест (несколько URL)
        mode_row = QHBoxLayout()
        mode_row.setSpacing(16)
        self._mode_group = QButtonGroup(self)
        self.rb_mode_single = QRadioButton(tr("web_article.mode_single"))
        self.rb_mode_single.setChecked(True)
        self.rb_mode_single.setCursor(Qt.CursorShape.PointingHandCursor)
        self.rb_mode_single.toggled.connect(lambda checked: self.set_mode("single") if checked else None)
        self._mode_group.addButton(self.rb_mode_single)
        mode_row.addWidget(self.rb_mode_single)

        self.rb_mode_digest = QRadioButton(tr("web_article.mode_digest"))
        self.rb_mode_digest.setCursor(Qt.CursorShape.PointingHandCursor)
        self.rb_mode_digest.toggled.connect(lambda checked: self.set_mode("digest") if checked else None)
        self._mode_group.addButton(self.rb_mode_digest)
        mode_row.addWidget(self.rb_mode_digest)
        mode_row.addStretch(1)
        u_lay.addLayout(mode_row)

        # Режим одиночной статьи
        self.single_url_wrap = QWidget()
        url_row = QHBoxLayout(self.single_url_wrap)
        url_row.setContentsMargins(0, 0, 0, 0)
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
        u_lay.addWidget(self.single_url_wrap)

        # Режим дайджеста (несколько URL)
        self.digest_urls_wrap = QWidget()
        self.digest_urls_wrap.setVisible(False)
        d_lay = QVBoxLayout(self.digest_urls_wrap)
        d_lay.setContentsMargins(0, 0, 0, 0)
        d_lay.setSpacing(6)

        self.urls_edit = QPlainTextEdit()
        self.urls_edit.setPlaceholderText(tr("web_article.urls_placeholder"))
        self.urls_edit.setFixedHeight(88)
        d_lay.addWidget(self.urls_edit)

        d_btns = QHBoxLayout()
        d_btns.setSpacing(8)
        self.btn_paste_urls = QPushButton(tr("web_article.btn_paste_urls"))
        self.btn_paste_urls.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_paste_urls.clicked.connect(self._on_paste_urls_clicked)
        d_btns.addWidget(self.btn_paste_urls)

        self.btn_clear_urls = QPushButton(tr("web_article.btn_clear_urls"))
        self.btn_clear_urls.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_clear_urls.clicked.connect(lambda: self.urls_edit.clear())
        d_btns.addWidget(self.btn_clear_urls)

        d_btns.addStretch(1)

        self.btn_fetch_digest = QPushButton(tr("web_article.btn_fetch_all"))
        self.btn_fetch_digest.setObjectName("AccentButton")
        self.btn_fetch_digest.setProperty("variant", "primary")
        self.btn_fetch_digest.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_fetch_digest.clicked.connect(self._on_fetch_clicked)
        d_btns.addWidget(self.btn_fetch_digest)
        d_lay.addLayout(d_btns)
        u_lay.addWidget(self.digest_urls_wrap)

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

        # Карточка предпросмотра статьи / дайджеста и метаданных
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

        # Одиночный режим: превью текста
        self.txt_excerpt = QPlainTextEdit()
        self.txt_excerpt.setReadOnly(True)
        self.txt_excerpt.setMaximumHeight(110)
        meta_col.addWidget(self.txt_excerpt, 1)

        # Режим дайджеста: список загруженных статей с сортировкой и чекбоксами
        self.digest_articles_wrap = QWidget()
        self.digest_articles_wrap.setVisible(False)
        da_lay = QVBoxLayout(self.digest_articles_wrap)
        da_lay.setContentsMargins(0, 0, 0, 0)
        da_lay.setSpacing(6)

        da_hdr = QHBoxLayout()
        da_hdr.setSpacing(6)
        lbl_art_hdr = QLabel(tr("web_article.digest_articles_hdr"))
        lbl_art_hdr.setObjectName("RowDesc")
        da_hdr.addWidget(lbl_art_hdr)
        da_hdr.addStretch(1)

        self.btn_move_up = QPushButton("↑")
        self.btn_move_up.setToolTip(tr("web_article.tip_move_up"))
        self.btn_move_up.setFixedWidth(30)
        self.btn_move_up.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_move_up.clicked.connect(lambda: self._move_selected_article(-1))
        da_hdr.addWidget(self.btn_move_up)

        self.btn_move_down = QPushButton("↓")
        self.btn_move_down.setToolTip(tr("web_article.tip_move_down"))
        self.btn_move_down.setFixedWidth(30)
        self.btn_move_down.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_move_down.clicked.connect(lambda: self._move_selected_article(1))
        da_hdr.addWidget(self.btn_move_down)

        self.btn_remove_article = QPushButton("✕")
        self.btn_remove_article.setToolTip(tr("web_article.tip_remove_article"))
        self.btn_remove_article.setFixedWidth(30)
        self.btn_remove_article.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_remove_article.clicked.connect(self._remove_selected_article)
        da_hdr.addWidget(self.btn_remove_article)
        da_lay.addLayout(da_hdr)

        self.digest_list = QListWidget()
        self.digest_list.setMinimumHeight(110)
        self.digest_list.itemChanged.connect(self._on_digest_list_changed)
        da_lay.addWidget(self.digest_list, 1)

        self.lbl_digest_errors = QLabel("")
        self.lbl_digest_errors.setObjectName("RowDesc")
        self.lbl_digest_errors.setWordWrap(True)
        self.lbl_digest_errors.setVisible(False)
        da_lay.addWidget(self.lbl_digest_errors)

        meta_col.addWidget(self.digest_articles_wrap, 1)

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

    def _on_paste_urls_clicked(self) -> None:
        cb = QApplication.clipboard()
        if cb is None:
            return
        clip_urls = parse_article_urls(str(cb.text() or ""))
        if not clip_urls:
            self._show_status(tr("web_article.err_no_urls_clipboard"))
            return
        existing = parse_article_urls(self.urls_edit.toPlainText())
        merged = list(existing)
        for u in clip_urls:
            if u not in merged:
                merged.append(u)
        self.urls_edit.setPlainText("\n".join(merged))
        self._show_status("")

    def _on_fetch_clicked(self) -> None:
        if self._worker is not None and self._worker.isRunning():
            self._stop_worker()
            self._set_loading_state(False)
            self._show_status(tr("web_article.status_cancelled"))
            return
        self._start_fetch()

    def _start_fetch(self) -> None:
        if self.is_digest_mode():
            self._start_digest_fetch()
        else:
            self._start_single_fetch()

    def _start_single_fetch(self) -> None:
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

    def _start_digest_fetch(self) -> None:
        urls = parse_article_urls(self.urls_edit.toPlainText())
        if not urls:
            self._show_status(tr("web_article.err_no_valid_urls"))
            return
        self.urls_edit.setPlainText("\n".join(urls))
        self._stop_worker()
        self._set_loading_state(True)
        self.pb_fetch.setRange(0, len(urls))
        self.pb_fetch.setValue(0)
        self._show_status(tr("web_article.status_digest_loading", idx=1, total=len(urls)))

        default_title = tr("web_article.digest_default_title", date=datetime.now().strftime("%Y-%m-%d"))
        worker = WebDigestFetchWorker(
            urls,
            include_images=self.chk_include_images.isChecked(),
            fonts_dir=self._fonts_dir,
            fetcher=self._fetcher,
            digest_title=self.edit_title.text().strip() or default_title,
            digest_author=self.edit_author.text().strip(),
            digest_series=self.edit_series.text().strip() or tr("web_article.library_name"),
            parent=self,
        )
        self._worker = worker
        worker.progress_changed.connect(self._on_digest_progress)
        worker.finished_digest.connect(self._on_digest_finished)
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

    def _on_digest_progress(self, idx: int, total: int, _url: str, stage: str, done: int, sub_total: int) -> None:
        if stage == "cover":
            self.pb_fetch.setRange(0, 0)
            self._show_status(tr("web_article.status_cover"))
            return
        if total > 0:
            self.pb_fetch.setRange(0, total)
            self.pb_fetch.setValue(max(0, min(idx - 1, total)))
        if stage == "images" and sub_total > 0:
            self._show_status(
                tr(
                    "web_article.status_digest_images",
                    idx=idx,
                    total=total,
                    done=done,
                    sub_total=sub_total,
                )
            )
        else:
            self._show_status(tr("web_article.status_digest_loading", idx=idx, total=total))

    def _has_ready_content(self) -> bool:
        if self.is_digest_mode():
            return len(self._checked_digest_articles()) > 0
        return self._article is not None

    def _sync_preview_visibility(self) -> None:
        has_any = (self.digest_list.count() > 0) if self.is_digest_mode() else (self._article is not None)
        self.lbl_placeholder.setVisible(not has_any)
        self.preview_body.setVisible(has_any)

    def _set_loading_state(self, loading: bool) -> None:
        if loading:
            self.pb_fetch.setRange(0, 0)
        self.pb_fetch.setVisible(loading)
        self.rb_mode_single.setEnabled(not loading)
        self.rb_mode_digest.setEnabled(not loading)
        self.url_edit.setEnabled(not loading)
        self.urls_edit.setEnabled(not loading)
        self.btn_paste_urls.setEnabled(not loading)
        self.btn_clear_urls.setEnabled(not loading)
        self.chk_include_images.setEnabled(not loading)
        self.btn_fetch.setText(tr("common.cancel") if loading else tr("web_article.btn_fetch"))
        self.btn_fetch_digest.setText(tr("common.cancel") if loading else tr("web_article.btn_fetch_all"))
        ready = self._has_ready_content() and not loading
        self.btn_add_queue.setEnabled(ready)
        self.btn_send_reader.setEnabled(ready)

    def _show_status(self, text: str) -> None:
        self.lbl_status.setText(text)
        self.lbl_status.setVisible(bool(text))

    def _set_cover_pixmap(self, cover_bytes: bytes) -> None:
        if not cover_bytes:
            self.lbl_cover_preview.clear()
            return
        pix = QPixmap()
        pix.loadFromData(cover_bytes)
        if not pix.isNull():
            self.lbl_cover_preview.setPixmap(
                pix.scaled(
                    self.lbl_cover_preview.size(),
                    Qt.AspectRatioMode.KeepAspectRatio,
                    Qt.TransformationMode.SmoothTransformation,
                )
            )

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

        self._set_cover_pixmap(self._cover_bytes)
        self._sync_preview_visibility()
        self._show_status("")
        self.btn_add_queue.setEnabled(True)
        self.btn_send_reader.setEnabled(True)

    def _on_digest_finished(self, articles: list, errors: list, cover_bytes: bytes, cover_mime: str) -> None:
        self._worker = None
        self._digest_errors = list(errors or [])

        if not articles:
            self._set_loading_state(False)
            if self._digest_errors:
                first_err = self._digest_errors[0][1]
                self._show_status(tr("web_article.err_digest_all_failed", count=len(self._digest_errors), e=first_err))
            return

        self._updating_digest_list = True
        try:
            self.digest_list.clear()
            for art in articles:
                self._add_digest_list_item(art)
        finally:
            self._updating_digest_list = False

        domains = []
        for a in articles:
            d = (a.site_name or a.domain or "").strip()
            if d and d not in domains:
                domains.append(d)

        default_title = tr("web_article.digest_default_title", date=datetime.now().strftime("%Y-%m-%d"))
        default_author = ", ".join(domains[:3]) or tr("web_article.digest_default_author")
        default_series = tr("web_article.library_name")

        self._orig_title = default_title
        self._orig_author = default_author
        self.edit_title.setText(default_title)
        self.edit_author.setText(default_author)
        self.edit_series.setText(default_series)

        self._cover_bytes = bytes(cover_bytes or b"")
        self._cover_mime = cover_mime or "image/jpeg"

        if self._digest_errors:
            err_lines = [f"• {u}: {msg}" if u else f"• {msg}" for u, msg in self._digest_errors[:3]]
            if len(self._digest_errors) > 3:
                err_lines.append(f"… +{len(self._digest_errors) - 3}")
            self.lbl_digest_errors.setText(
                tr("web_article.digest_partial_errors", count=len(self._digest_errors), details="\n".join(err_lines))
            )
            self.lbl_digest_errors.setVisible(True)
        else:
            self.lbl_digest_errors.setVisible(False)

        self._refresh_digest_summary_and_cover(rerender_cover=not bool(self._cover_bytes))
        self._set_cover_pixmap(self._cover_bytes)
        self._sync_preview_visibility()
        self._show_status("")
        self._set_loading_state(False)

    def _add_digest_list_item(self, art: WebArticle) -> None:
        meta = " · ".join(p for p in (art.domain or art.site_name, f"~{art.reading_minutes} min") if p)
        badge = " ⚠" if art.low_content_warning else ""
        label = f"{art.title or art.domain}{badge}  ({meta})"
        item = QListWidgetItem(label)
        item.setFlags(
            Qt.ItemFlag.ItemIsEnabled
            | Qt.ItemFlag.ItemIsSelectable
            | Qt.ItemFlag.ItemIsUserCheckable
        )
        item.setCheckState(Qt.CheckState.Checked)
        item.setData(Qt.ItemDataRole.UserRole, art)
        item.setToolTip(art.canonical_url or art.url)
        self.digest_list.addItem(item)

    def _checked_digest_articles(self) -> list[WebArticle]:
        out: list[WebArticle] = []
        for row in range(self.digest_list.count()):
            it = self.digest_list.item(row)
            if it is not None and it.checkState() == Qt.CheckState.Checked:
                art = it.data(Qt.ItemDataRole.UserRole)
                if isinstance(art, WebArticle):
                    out.append(art)
        return out

    def _on_digest_list_changed(self, _item=None) -> None:
        if self._updating_digest_list:
            return
        self._refresh_digest_summary_and_cover(rerender_cover=True)

    def _move_selected_article(self, delta: int) -> None:
        row = self.digest_list.currentRow()
        if row < 0:
            return
        target = row + delta
        if target < 0 or target >= self.digest_list.count():
            return
        self._updating_digest_list = True
        try:
            item = self.digest_list.takeItem(row)
            self.digest_list.insertItem(target, item)
            self.digest_list.setCurrentRow(target)
        finally:
            self._updating_digest_list = False
        self._refresh_digest_summary_and_cover(rerender_cover=True)

    def _remove_selected_article(self) -> None:
        row = self.digest_list.currentRow()
        if row < 0:
            return
        self._updating_digest_list = True
        try:
            self.digest_list.takeItem(row)
        finally:
            self._updating_digest_list = False
        self._refresh_digest_summary_and_cover(rerender_cover=True)
        self._sync_preview_visibility()

    def _refresh_digest_summary_and_cover(self, *, rerender_cover: bool = True) -> None:
        checked = self._checked_digest_articles()
        if not checked:
            self._digest = None
            self.lbl_stats.setText(tr("web_article.digest_none_selected"))
            self.btn_add_queue.setEnabled(False)
            self.btn_send_reader.setEnabled(False)
            return

        title = self.edit_title.text().strip() or self._orig_title or "Web Digest"
        author = self.edit_author.text().strip() or self._orig_author
        series = self.edit_series.text().strip()
        self._digest = WebDigest(title=title, author=author, series=series, articles=checked)

        self.lbl_stats.setText(
            tr(
                "web_article.digest_stats_line",
                count=len(checked),
                minutes=self._digest.total_reading_minutes,
                words=self._digest.total_words,
                images=self._digest.total_images,
            )
        )
        if rerender_cover:
            self._cover_bytes, self._cover_mime = render_web_digest_preview_cover(
                self._digest, fonts_dir=self._fonts_dir
            )
            self._set_cover_pixmap(self._cover_bytes)
        running = self._worker is not None and self._worker.isRunning()
        self.btn_add_queue.setEnabled(not running)
        self.btn_send_reader.setEnabled(not running)

    def _accept_action(self, action: str) -> None:
        if self.is_digest_mode():
            checked = self._checked_digest_articles()
            if not checked:
                return
            self._chosen_action = action
            new_title = self.edit_title.text().strip() or self._orig_title or "Web Digest"
            new_author = self.edit_author.text().strip() or self._orig_author
            new_series = self.edit_series.text().strip()
            meta_changed = (new_title != self._orig_title) or (new_author != self._orig_author)
            self._digest = WebDigest(
                title=new_title,
                author=new_author,
                series=new_series,
                articles=checked,
            )
            if meta_changed or not self._cover_bytes:
                self._cover_bytes, self._cover_mime = render_web_digest_preview_cover(
                    self._digest, fonts_dir=self._fonts_dir
                )
            self.accept()
            return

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
        if self.is_digest_mode():
            return {
                "mode": "digest",
                "digest": self._digest,
                "articles": list(self._digest.articles) if self._digest is not None else [],
                "cover_bytes": self._cover_bytes,
                "cover_mime": self._cover_mime,
                "include_images": self.chk_include_images.isChecked(),
                "footnotes_for_links": self.chk_footnotes_for_links.isChecked(),
                "action": self._chosen_action,
            }
        return {
            "mode": "single",
            "article": self._article,
            "cover_bytes": self._cover_bytes,
            "cover_mime": self._cover_mime,
            "include_images": self.chk_include_images.isChecked(),
            "footnotes_for_links": self.chk_footnotes_for_links.isChecked(),
            "action": self._chosen_action,
        }
