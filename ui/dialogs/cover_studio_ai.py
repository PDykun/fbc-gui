"""Секция и обработчики AI-фона обложки для CoverStudioDialog."""

from __future__ import annotations

import io

from PIL import Image
from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import (
    QCheckBox,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QProgressBar,
    QPushButton,
)

from core.cover_ai import (
    AI_STYLES,
    build_cover_prompt,
    derive_series_seed,
    resolve_ai_cache_path,
)
from core.i18n import tr
from ui.dialogs.cover_studio_workers import _CoverAiGenWorker, _CoverAiPromptWorker
from ui.theme import FormatComboBox, PillSelector, create_section_card


class CoverStudioAiMixin:
    """Миксин секции AI-фона обложки: промпт, генерация, отмена, scrim и статусы."""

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

        self.ai_progress_bar = QProgressBar()
        self.ai_progress_bar.setObjectName("CoverAiProgressBar")
        self.ai_progress_bar.setFixedHeight(6)
        self.ai_progress_bar.setTextVisible(False)
        self.ai_progress_bar.setRange(0, 0)
        self.ai_progress_bar.setVisible(False)
        ai_box.addWidget(self.ai_progress_bar)

        self.lbl_ai_status = QLabel("")
        self.lbl_ai_status.setObjectName("RowDesc")
        self.lbl_ai_status.setWordWrap(True)
        ai_box.addWidget(self.lbl_ai_status)
        self._refresh_ai_status_label()
        return ai_card

    def _image_ai_status(self):
        from core.ai.capabilities import get_image_status

        return get_image_status(self._app_settings, lang=self._lang)

    def _llm_ai_status(self):
        from core.ai.capabilities import get_llm_status

        return get_llm_status(self._app_settings, lang=self._lang)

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
            if hasattr(self, "btn_ai_generate"):
                self.btn_ai_generate.setEnabled(False)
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
        if hasattr(self, "ai_progress_bar"):
            self.ai_progress_bar.setRange(0, 0)
            self.ai_progress_bar.setVisible(True)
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
        worker.progress.connect(self._on_ai_progress)
        worker.generated.connect(self._on_ai_generated)
        worker.finished.connect(self._on_ai_gen_finished)
        worker.start()

    def _on_ai_progress(self, stage: str, current: int, total: int) -> None:
        if self._closing or self._ai_gen_worker is None:
            return
        if stage == "sampling" and total > 0:
            clamped = max(0, min(int(current), int(total)))
            pct = int(round(clamped * 100 / total))
            if hasattr(self, "ai_progress_bar"):
                self.ai_progress_bar.setRange(0, int(total))
                self.ai_progress_bar.setValue(clamped)
                self.ai_progress_bar.setVisible(True)
            self._refresh_ai_status_label(
                tr("cover_studio.ai_progress_sampling", current=clamped, total=int(total), pct=pct)
            )
            return
        if hasattr(self, "ai_progress_bar"):
            self.ai_progress_bar.setRange(0, 0)
            self.ai_progress_bar.setVisible(True)
        stage_key = {
            "queued": "cover_studio.ai_progress_queued",
            "loading_model": "cover_studio.ai_progress_loading_model",
            "decoding": "cover_studio.ai_progress_decoding",
            "saving": "cover_studio.ai_progress_saving",
        }.get(stage, "cover_studio.ai_status_generating")
        self._refresh_ai_status_label(tr(stage_key))

    def _on_ai_generated(self, png_bytes: bytes, cache_key: str, cancelled: bool, error: str) -> None:
        if self._closing:
            return
        if hasattr(self, "ai_progress_bar"):
            self.ai_progress_bar.setVisible(False)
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
        if hasattr(self, "ai_progress_bar"):
            self.ai_progress_bar.setVisible(False)
        if hasattr(self, "btn_ai_generate"):
            self.btn_ai_generate.setText(tr("cover_studio.ai_btn_generate"))
            self.btn_ai_generate.setEnabled(self._image_ai_status().ready)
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
