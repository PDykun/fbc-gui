"""Модальный диалог Cover Studio — встроенный генератор типографских обложек для FBC GUI."""

from __future__ import annotations

from pathlib import Path

from PIL import Image
from PyQt6.QtCore import Qt, QThread, QTimer
from PyQt6.QtGui import QIcon, QPixmap
from PyQt6.QtWidgets import QDialog, QHBoxLayout, QPushButton, QToolButton, QVBoxLayout

from core.cover_ai import load_cached_ai_background, resolve_ai_cache_path
from core.cover_studio import TEMPLATES, CoverMetadata, CoverSpec, render_cover_bytes
from core.i18n import LOCALE, tr
from ui.dialogs.common import _format_bytes_human
from ui.dialogs.cover_studio_ai import CoverStudioAiMixin
from ui.dialogs.cover_studio_controls import (
    _PRIMARY_PALETTE_IDS as _PRIMARY_PALETTE_IDS,
)
from ui.dialogs.cover_studio_controls import (
    CoverStudioControlsMixin,
)
from ui.dialogs.cover_studio_controls import (
    _make_swatch_icon as _make_swatch_icon,
)
from ui.dialogs.cover_studio_workers import (
    CoverStudioBatchWorker as CoverStudioBatchWorker,
)
from ui.dialogs.cover_studio_workers import (
    _CoverAiGenWorker as _CoverAiGenWorker,
)
from ui.dialogs.cover_studio_workers import (
    _CoverAiPromptWorker as _CoverAiPromptWorker,
)
from ui.dialogs.cover_studio_workers import (
    _CoverPreviewWorker as _CoverPreviewWorker,
)
from ui.dialogs.cover_studio_workers import (
    _prepare_cover_studio_tasks as _prepare_cover_studio_tasks,
)
from ui.dialogs.cover_studio_workers import (
    _TemplateThumbnailsWorker as _TemplateThumbnailsWorker,
)
from ui.dialogs.cover_studio_workers import (
    apply_cover_studio_to_books as apply_cover_studio_to_books,
)


class CoverStudioDialog(CoverStudioControlsMixin, CoverStudioAiMixin, QDialog):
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
        ai_style = (
            str(self.combo_ai_style.currentData() or "auto")
            if hasattr(self, "combo_ai_style")
            else self._spec.ai_style
        )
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
