"""Диалог живого предпросмотра страниц комиксов CBZ/CBR (Comic Preview Studio)."""

from __future__ import annotations

import os
from typing import Any

from PyQt6.QtCore import Qt, QThread, QTimer, pyqtSignal
from PyQt6.QtGui import QPixmap
from PyQt6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QSlider,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from core.comic_converter import resolve_comic_rtl
from core.comic_layout import ComicTransformConfig, build_comic_transform_config
from core.comic_preview import ComicPreviewResult, ComicPreviewSession
from core.i18n import tr
from core.image_optimizer import get_image_display_profile_choices
from ui.dialogs.common import _format_bytes_human, apply_themed_dialog_style
from ui.theme import PillSelector


class _FitPixmapLabel(QLabel):
    """QLabel, автоматически масштабирующий QPixmap по размеру виджета с сохранением пропорций."""

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self._source_pixmap: QPixmap | None = None
        self.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self.setMinimumSize(180, 220)

    def set_source_pixmap(self, pixmap: QPixmap | None) -> None:
        self._source_pixmap = pixmap if (pixmap is not None and not pixmap.isNull()) else None
        self._update_scaled()

    def _update_scaled(self) -> None:
        if self._source_pixmap is None or self._source_pixmap.isNull():
            self.setPixmap(QPixmap())
            return
        w = max(64, self.width() - 8)
        h = max(64, self.height() - 8)
        scaled = self._source_pixmap.scaled(
            w,
            h,
            Qt.AspectRatioMode.KeepAspectRatio,
            Qt.TransformationMode.SmoothTransformation,
        )
        self.setPixmap(scaled)

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        if self._source_pixmap is not None:
            self._update_scaled()


class _ComicPreviewRenderWorker(QThread):
    """Фоновый воркер рендера одной страницы комикса для живого предпросмотра."""

    rendered = pyqtSignal(int, object, str)

    def __init__(
        self,
        gen: int,
        session: ComicPreviewSession,
        page_idx: int,
        config: ComicTransformConfig,
        simulate_eink: bool,
        parent=None,
    ) -> None:
        super().__init__(parent)
        self._gen = gen
        self._session = session
        self._page_idx = page_idx
        self._config = config
        self._simulate_eink = simulate_eink

    def run(self) -> None:
        if self.isInterruptionRequested():
            return
        try:
            result = self._session.render_preview_page(
                self._page_idx,
                self._config,
                simulate_eink=self._simulate_eink,
            )
            if not self.isInterruptionRequested():
                self.rendered.emit(self._gen, result, "")
        except Exception as exc:
            if not self.isInterruptionRequested():
                self.rendered.emit(self._gen, None, str(exc))


class ComicPreviewDialog(QDialog):
    """Живой предпросмотр обработки комиксов CBZ/CBR до запуска конвертации."""

    def __init__(
        self,
        parent=None,
        *,
        comic_path: str,
        display_name: str = "",
        app_settings: dict[str, Any] | None = None,
        cover_override_bytes: bytes | None = None,
        manga_tag: str = "",
    ) -> None:
        super().__init__(parent)
        self._comic_path = str(comic_path or "")
        self._display_name = display_name or os.path.basename(self._comic_path) or "Comic"
        base_settings = app_settings if app_settings is not None else (getattr(parent, "app_settings", None) or {})
        self._settings: dict[str, Any] = dict(base_settings)
        self._closing = False
        self._render_gen = 0
        self._workers: set[QThread] = set()
        self._last_result: ComicPreviewResult | None = None
        self._current_page_idx = 0
        self._current_slice_idx = 0
        self._view_mode = "split"  # "split" | "result"

        self._session = ComicPreviewSession(
            self._comic_path,
            cover_override_bytes=cover_override_bytes,
            manga_tag_override=manga_tag,
        )

        self.setWindowTitle(tr("comic_preview.title", name=self._display_name))
        self.setObjectName("MainContainer")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setAutoFillBackground(True)
        self.setModal(True)
        self.resize(1120, 740)
        self.setMinimumSize(940, 620)
        apply_themed_dialog_style(self, parent)

        self._debounce_timer = QTimer(self)
        self._debounce_timer.setSingleShot(True)
        self._debounce_timer.setInterval(100)
        self._debounce_timer.timeout.connect(self._render_now)

        self._build_ui()
        self._render_now()

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(18, 16, 18, 14)
        root.setSpacing(12)

        body = QHBoxLayout()
        body.setSpacing(14)
        body.addWidget(self._build_canvas_panel(), 1)
        body.addWidget(self._build_controls_panel(), 0)
        root.addLayout(body, 1)

        footer = QHBoxLayout()
        footer.setSpacing(10)
        self.lbl_status = QLabel("")
        self.lbl_status.setObjectName("SecondaryText")
        footer.addWidget(self.lbl_status, 1)

        self.btn_cancel = QPushButton(tr("common.cancel"))
        self.btn_cancel.clicked.connect(self.reject)
        footer.addWidget(self.btn_cancel)

        self.btn_apply = QPushButton(tr("comic_preview.btn_apply"))
        self.btn_apply.setObjectName("PrimaryBtn")
        self.btn_apply.clicked.connect(self._on_apply_clicked)
        footer.addWidget(self.btn_apply)
        root.addLayout(footer)

    def _build_canvas_panel(self) -> QWidget:
        panel = QWidget(self)
        lay = QVBoxLayout(panel)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(10)

        # Верхняя панель режима и переключения частей разворота/ленты
        top_bar = QHBoxLayout()
        top_bar.setSpacing(10)

        self.view_mode_selector = PillSelector(
            [
                (tr("comic_preview.mode_split"), "split"),
                (tr("comic_preview.mode_result"), "result"),
            ],
            default="split",
            callback=self._on_view_mode_changed,
        )
        top_bar.addWidget(self.view_mode_selector)

        self.slice_bar = QWidget(panel)
        slice_lay = QHBoxLayout(self.slice_bar)
        slice_lay.setContentsMargins(0, 0, 0, 0)
        slice_lay.setSpacing(6)
        self.btn_prev_slice = QPushButton("◀")
        self.btn_prev_slice.setFixedWidth(32)
        self.btn_prev_slice.clicked.connect(lambda: self._step_slice(-1))
        self.lbl_slice = QLabel("")
        self.lbl_slice.setObjectName("SecondaryText")
        self.btn_next_slice = QPushButton("▶")
        self.btn_next_slice.setFixedWidth(32)
        self.btn_next_slice.clicked.connect(lambda: self._step_slice(1))
        slice_lay.addWidget(self.btn_prev_slice)
        slice_lay.addWidget(self.lbl_slice)
        slice_lay.addWidget(self.btn_next_slice)
        self.slice_bar.setVisible(False)
        top_bar.addWidget(self.slice_bar)

        top_bar.addStretch(1)

        self.btn_find_spread = QPushButton(tr("comic_preview.btn_find_spread"))
        self.btn_find_spread.clicked.connect(self._on_find_interesting_page)
        top_bar.addWidget(self.btn_find_spread)
        lay.addLayout(top_bar)

        # Область предпросмотра: Оригинал | Результат
        stage = QHBoxLayout()
        stage.setSpacing(12)

        self.orig_box = QFrame(panel)
        self.orig_box.setObjectName("CardFrame")
        orig_lay = QVBoxLayout(self.orig_box)
        orig_lay.setContentsMargins(10, 8, 10, 10)
        orig_lay.setSpacing(6)
        self.lbl_orig_header = QLabel(tr("comic_preview.pane_original"))
        self.lbl_orig_header.setObjectName("SecondaryText")
        self.lbl_orig_header.setAlignment(Qt.AlignmentFlag.AlignCenter)
        orig_lay.addWidget(self.lbl_orig_header)
        self.lbl_orig_img = _FitPixmapLabel(self.orig_box)
        orig_lay.addWidget(self.lbl_orig_img, 1)
        stage.addWidget(self.orig_box, 1)

        self.res_box = QFrame(panel)
        self.res_box.setObjectName("CardFrame")
        res_lay = QVBoxLayout(self.res_box)
        res_lay.setContentsMargins(10, 8, 10, 10)
        res_lay.setSpacing(6)
        self.lbl_res_header = QLabel(tr("comic_preview.pane_result"))
        self.lbl_res_header.setObjectName("SecondaryText")
        self.lbl_res_header.setAlignment(Qt.AlignmentFlag.AlignCenter)
        res_lay.addWidget(self.lbl_res_header)
        self.lbl_res_img = _FitPixmapLabel(self.res_box)
        res_lay.addWidget(self.lbl_res_img, 1)
        stage.addWidget(self.res_box, 1)

        lay.addLayout(stage, 1)

        # Информационная строка по размерам и байтам
        self.lbl_metrics = QLabel("")
        self.lbl_metrics.setObjectName("SecondaryText")
        self.lbl_metrics.setAlignment(Qt.AlignmentFlag.AlignCenter)
        lay.addWidget(self.lbl_metrics)

        # Навигация по страницам архива
        nav = QHBoxLayout()
        nav.setSpacing(8)
        total = max(1, self._session.page_count)

        self.btn_first_page = QPushButton("⏮")
        self.btn_first_page.setFixedWidth(34)
        self.btn_first_page.clicked.connect(lambda: self.set_page_index(0))
        nav.addWidget(self.btn_first_page)

        self.btn_prev_page = QPushButton("◀")
        self.btn_prev_page.setFixedWidth(34)
        self.btn_prev_page.clicked.connect(lambda: self.set_page_index(self._current_page_idx - 1))
        nav.addWidget(self.btn_prev_page)

        self.spin_page = QSpinBox()
        self.spin_page.setRange(1, total)
        self.spin_page.setValue(1)
        self.spin_page.setFixedWidth(74)
        self.spin_page.valueChanged.connect(self._on_page_spin_changed)
        nav.addWidget(self.spin_page)

        self.lbl_total_pages = QLabel(f"/ {total}")
        self.lbl_total_pages.setObjectName("SecondaryText")
        nav.addWidget(self.lbl_total_pages)

        self.slider_page = QSlider(Qt.Orientation.Horizontal)
        self.slider_page.setRange(1, total)
        self.slider_page.setValue(1)
        self.slider_page.valueChanged.connect(self._on_page_slider_changed)
        nav.addWidget(self.slider_page, 1)

        self.btn_next_page = QPushButton("▶")
        self.btn_next_page.setFixedWidth(34)
        self.btn_next_page.clicked.connect(lambda: self.set_page_index(self._current_page_idx + 1))
        nav.addWidget(self.btn_next_page)

        self.btn_last_page = QPushButton("⏭")
        self.btn_last_page.setFixedWidth(34)
        self.btn_last_page.clicked.connect(lambda: self.set_page_index(total - 1))
        nav.addWidget(self.btn_last_page)

        lay.addLayout(nav)
        self._update_nav_buttons()
        return panel

    def _build_controls_panel(self) -> QScrollArea:
        scroll = QScrollArea(self)
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setFixedWidth(330)

        box = QWidget(scroll)
        lay = QVBoxLayout(box)
        lay.setContentsMargins(6, 0, 8, 0)
        lay.setSpacing(10)

        def _add_label(text: str) -> None:
            lbl = QLabel(text)
            lbl.setObjectName("SecondaryText")
            lay.addWidget(lbl)

        # 1. Направление чтения (RTL / LTR)
        _add_label(tr("settings.lbl_comic_manga_rtl"))
        self.rtl_selector = PillSelector(
            [
                (tr("settings.opt_auto"), "auto"),
                (tr("settings.opt_comic_ltr"), "ltr"),
                (tr("settings.opt_comic_rtl"), "rtl"),
            ],
            default=str(self._settings.get("comic_manga_rtl", "auto")),
            callback=lambda _v: self._schedule_render(),
        )
        lay.addWidget(self.rtl_selector)

        # 2. Двойные развороты
        _add_label(tr("settings.lbl_comic_spread_mode"))
        self.combo_spread = QComboBox()
        for lbl, val in (
            (tr("settings.opt_comic_spread_off"), "off"),
            (tr("settings.opt_comic_spread_split"), "split"),
            (tr("settings.opt_comic_spread_rotate"), "rotate"),
            (tr("settings.opt_comic_spread_split_keep"), "split_and_keep"),
            (tr("settings.opt_comic_spread_merge"), "merge"),
        ):
            self.combo_spread.addItem(lbl, val)
        idx = self.combo_spread.findData(str(self._settings.get("comic_spread_mode", "off")))
        self.combo_spread.setCurrentIndex(idx if idx >= 0 else 0)
        self.combo_spread.currentIndexChanged.connect(self._schedule_render)
        lay.addWidget(self.combo_spread)

        # 3. Вертикальные ленты (Webtoon)
        _add_label(tr("settings.lbl_comic_webtoon_mode"))
        self.webtoon_selector = PillSelector(
            [
                (tr("settings.opt_off"), "off"),
                (tr("settings.opt_auto"), "auto"),
                (tr("settings.opt_comic_webtoon_force"), "force"),
            ],
            default=str(self._settings.get("comic_webtoon_mode", "off")),
            callback=lambda _v: self._schedule_render(),
        )
        lay.addWidget(self.webtoon_selector)

        # 4. Обрезка полей и подгонка под экран
        self.chk_crop_margins = QCheckBox(tr("settings.lbl_comic_crop_margins"))
        self.chk_crop_margins.setChecked(str(self._settings.get("comic_crop_margins", "false")).lower() == "true")
        self.chk_crop_margins.toggled.connect(self._schedule_render)
        lay.addWidget(self.chk_crop_margins)

        sw = self._settings.get("screen_width", "1264")
        sh = self._settings.get("screen_height", "1680")
        self.chk_fit_screen = QCheckBox(f"{tr('settings.lbl_comic_fit_screen')} ({sw}×{sh})")
        self.chk_fit_screen.setChecked(str(self._settings.get("comic_fit_screen", "true")).lower() == "true")
        self.chk_fit_screen.toggled.connect(self._schedule_render)
        lay.addWidget(self.chk_fit_screen)

        # 5. Профиль экрана E Ink
        _add_label(tr("comic_preview.lbl_eink_profile"))
        self.combo_eink_profile = QComboBox()
        for lbl, pid in get_image_display_profile_choices():
            self.combo_eink_profile.addItem(lbl, pid)
        cur_prof = str(self._settings.get("image_color_profile", "none") or "none")
        p_idx = self.combo_eink_profile.findData(cur_prof)
        self.combo_eink_profile.setCurrentIndex(p_idx if p_idx >= 0 else 0)
        self.combo_eink_profile.currentIndexChanged.connect(self._schedule_render)
        lay.addWidget(self.combo_eink_profile)

        # 6. Подавление муара Kaleido 3
        _add_label(tr("settings.lbl_comic_kaleido_anti_moire"))
        self.moire_selector = PillSelector(
            [
                (tr("settings.opt_off"), "off"),
                (tr("settings.opt_auto"), "auto"),
                (tr("settings.opt_comic_moire_light"), "light"),
                (tr("settings.opt_comic_moire_strong"), "strong"),
            ],
            default=str(self._settings.get("comic_kaleido_anti_moire", "auto")),
            callback=lambda _v: self._schedule_render(),
        )
        lay.addWidget(self.moire_selector)

        # 7. Качество JPEG
        _add_label(tr("settings.lbl_jpeg_qual"))
        self.combo_jpeg_qual = QComboBox()
        for q_str in ("75", "80", "85", "90", "92", "95", "100"):
            self.combo_jpeg_qual.addItem(q_str, q_str)
        cur_q = str(self._settings.get("jpeg_quality_level", "95"))
        q_idx = self.combo_jpeg_qual.findData(cur_q)
        self.combo_jpeg_qual.setCurrentIndex(q_idx if q_idx >= 0 else 5)
        self.combo_jpeg_qual.currentIndexChanged.connect(self._schedule_render)
        lay.addWidget(self.combo_jpeg_qual)

        # 8. Имитация E Ink в превью
        self.chk_simulate_eink = QCheckBox(tr("comic_preview.lbl_simulate_eink"))
        self.chk_simulate_eink.setChecked(str(self._settings.get("preview_simulate_eink", "true")).lower() == "true")
        self.chk_simulate_eink.toggled.connect(self._schedule_render)
        lay.addWidget(self.chk_simulate_eink)

        lay.addStretch(1)
        scroll.setWidget(box)
        return scroll

    def _on_view_mode_changed(self, mode: str) -> None:
        self._view_mode = "result" if mode == "result" else "split"
        self.orig_box.setVisible(self._view_mode == "split")

    def _on_page_spin_changed(self, val: int) -> None:
        idx = max(0, min(self._session.page_count - 1, int(val) - 1))
        if idx != self._current_page_idx:
            self.set_page_index(idx)

    def _on_page_slider_changed(self, val: int) -> None:
        idx = max(0, min(self._session.page_count - 1, int(val) - 1))
        if idx != self._current_page_idx:
            self.set_page_index(idx)

    def set_page_index(self, page_idx: int) -> None:
        total = max(1, self._session.page_count)
        clamped = max(0, min(total - 1, int(page_idx)))
        self._current_page_idx = clamped
        self._current_slice_idx = 0
        self.spin_page.blockSignals(True)
        self.slider_page.blockSignals(True)
        self.spin_page.setValue(clamped + 1)
        self.slider_page.setValue(clamped + 1)
        self.spin_page.blockSignals(False)
        self.slider_page.blockSignals(False)
        self._update_nav_buttons()
        self._schedule_render()

    def _update_nav_buttons(self) -> None:
        total = max(1, self._session.page_count)
        self.btn_first_page.setEnabled(self._current_page_idx > 0)
        self.btn_prev_page.setEnabled(self._current_page_idx > 0)
        self.btn_next_page.setEnabled(self._current_page_idx < total - 1)
        self.btn_last_page.setEnabled(self._current_page_idx < total - 1)

    def _on_find_interesting_page(self) -> None:
        found = self._session.find_next_interesting_page(self._current_page_idx)
        if found is None:
            self.lbl_status.setText(tr("comic_preview.msg_no_spread_found"))
            return
        self.lbl_status.setText("")
        self.set_page_index(found)

    def _step_slice(self, delta: int) -> None:
        if self._last_result is None or not self._last_result.outputs:
            return
        total = len(self._last_result.outputs)
        self._current_slice_idx = max(0, min(total - 1, self._current_slice_idx + delta))
        self._display_current_result()

    def get_applied_settings(self) -> dict[str, Any]:
        """Возвращает словарь настроек, выбранных пользователем в диалоге."""
        return {
            "comic_manga_rtl": str(self.rtl_selector.get() or "auto"),
            "comic_spread_mode": str(self.combo_spread.currentData() or "off"),
            "comic_webtoon_mode": str(self.webtoon_selector.get() or "off"),
            "comic_crop_margins": "true" if self.chk_crop_margins.isChecked() else "false",
            "comic_fit_screen": "true" if self.chk_fit_screen.isChecked() else "false",
            "image_color_profile": str(self.combo_eink_profile.currentData() or "none"),
            "comic_kaleido_anti_moire": str(self.moire_selector.get() or "auto"),
            "jpeg_quality_level": str(self.combo_jpeg_qual.currentData() or "95"),
            "preview_simulate_eink": "true" if self.chk_simulate_eink.isChecked() else "false",
        }

    def _build_current_config(self) -> ComicTransformConfig:
        applied = self.get_applied_settings()
        merged = {**self._settings, **applied}
        rtl = resolve_comic_rtl(self._session.manga_tag, applied["comic_manga_rtl"])
        try:
            jq = int(applied["jpeg_quality_level"])
        except (TypeError, ValueError):
            jq = 95
        return build_comic_transform_config(
            merged,
            rtl=rtl,
            image_color_profile=applied["image_color_profile"],
            jpeg_quality=jq,
        )

    def _schedule_render(self, *_args) -> None:
        if self._closing:
            return
        self._debounce_timer.start()

    def _render_now(self) -> None:
        if self._closing:
            return
        self._render_gen += 1
        gen = self._render_gen
        for prev in list(self._workers):
            try:
                prev.requestInterruption()
            except RuntimeError:
                pass
        cfg = self._build_current_config()
        simulate = self.chk_simulate_eink.isChecked()
        worker = _ComicPreviewRenderWorker(
            gen,
            self._session,
            self._current_page_idx,
            cfg,
            simulate,
            parent=self,
        )
        self._workers.add(worker)
        worker.rendered.connect(self._on_render_ready)
        worker.finished.connect(self._on_worker_finished)
        self.lbl_status.setText(tr("comic_preview.status_rendering"))
        worker.start()

    def _on_worker_finished(self) -> None:
        worker = self.sender()
        if worker is None:
            return
        self._workers.discard(worker)
        try:
            worker.deleteLater()
        except RuntimeError:
            pass

    def _on_render_ready(self, gen: int, result: ComicPreviewResult | None, err: str) -> None:
        if self._closing or gen != self._render_gen:
            return
        if err or result is None:
            self.lbl_status.setText(tr("comic_preview.err_render", e=err or "unknown"))
            return
        self.lbl_status.setText("")
        self._last_result = result
        if self._current_slice_idx >= len(result.outputs):
            self._current_slice_idx = 0
        self._display_current_result()

    def _display_current_result(self) -> None:
        res = self._last_result
        if res is None or not res.outputs:
            return
        orig_pix = QPixmap()
        orig_pix.loadFromData(res.orig_bytes)
        self.lbl_orig_img.set_source_pixmap(orig_pix)

        total_out = len(res.outputs)
        idx = max(0, min(total_out - 1, self._current_slice_idx))
        out_page = res.outputs[idx]
        res_pix = QPixmap()
        res_pix.loadFromData(out_page.display_bytes)
        self.lbl_res_img.set_source_pixmap(res_pix)

        if res.paper_bg:
            self.lbl_res_img.setStyleSheet(f"background-color: {res.paper_bg}; border-radius: 6px;")
        else:
            self.lbl_res_img.setStyleSheet("")

        self.slice_bar.setVisible(total_out > 1)
        if total_out > 1:
            self.lbl_slice.setText(tr("comic_preview.slice_indicator", cur=idx + 1, total=total_out))
            self.btn_prev_slice.setEnabled(idx > 0)
            self.btn_next_slice.setEnabled(idx < total_out - 1)

        orig_sz = _format_bytes_human(res.orig_size_bytes)
        res_sz = _format_bytes_human(out_page.size_bytes)
        extra = ""
        if res.was_split:
            extra = f" · {tr('comic_preview.badge_split', count=total_out)}"
        elif res.was_sliced:
            extra = f" · {tr('comic_preview.badge_sliced', count=total_out)}"
        elif res.was_merged:
            extra = f" · {tr('comic_preview.badge_merged')}"
        elif res.is_cover:
            extra = f" · {tr('comic_preview.badge_cover')}"

        self.lbl_metrics.setText(
            tr(
                "comic_preview.metrics_line",
                ow=res.orig_width,
                oh=res.orig_height,
                osize=orig_sz,
                rw=out_page.width,
                rh=out_page.height,
                rsize=res_sz,
                extra=extra,
            )
        )

    def _on_apply_clicked(self) -> None:
        if self._debounce_timer.isActive():
            self._debounce_timer.stop()
        self.accept()

    def _cleanup_resources(self) -> None:
        from core.workers import stop_qthread_safely

        self._closing = True
        if self._debounce_timer.isActive():
            self._debounce_timer.stop()
        workers = list(self._workers)
        self._workers.clear()
        for w in workers:
            if stop_qthread_safely(w, timeout_ms=250, label="_ComicPreviewRenderWorker"):
                try:
                    w.setParent(None)
                    w.deleteLater()
                except RuntimeError:
                    pass
        self._session.close()

    def done(self, result: int) -> None:
        self._cleanup_resources()
        super().done(result)

    def closeEvent(self, event) -> None:
        self._cleanup_resources()
        super().closeEvent(event)
