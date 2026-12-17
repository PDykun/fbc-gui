"""3-шаговый мастер первого запуска FBC GUI: выбор ридера, пресета/режима интерфейса и установка fb2cng."""

from __future__ import annotations

import os

from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import (
    QComboBox,
    QDialog,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QProgressBar,
    QPushButton,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from core.config import (
    DEVICE_PROFILES,
    UI_MODE_BASIC,
    UI_MODE_STUDIO,
    normalize_ui_mode,
)
from core.fbc_manager import FBC_TARGET_VERSION, FbcEnsureWorker
from core.i18n import tr
from core.presets import list_presets, load_preset_file
from core.settings_services import profile_to_device_family, resolve_device_family
from core.workers import stop_qthread_safely
from ui.dialogs.common import apply_themed_dialog_style
from ui.svg_icons import SvgIconLabel
from ui.theme import PillSelector, create_section_card

_READER_FAMILIES = (
    ("kindle", "wizard.reader_kindle", "wizard.reader_kindle_desc"),
    ("kobo", "wizard.reader_kobo", "wizard.reader_kobo_desc"),
    ("pocketbook", "wizard.reader_pocketbook", "wizard.reader_pocketbook_desc"),
    ("onyx_boox", "wizard.reader_onyx_boox", "wizard.reader_onyx_boox_desc"),
    ("remarkable", "wizard.reader_remarkable", "wizard.reader_remarkable_desc"),
    ("pdf", "wizard.reader_other", "wizard.reader_other_desc"),
)

_KINDLE_MODELS = (
    ("kindle", "settings.opt_profile_kindle"),
    ("kindle_scribe_2024", "settings.opt_profile_kindle_scribe_2024"),
    ("kindle_scribe_2025", "settings.opt_profile_kindle_scribe_2025"),
    ("kindle_scribe_colorsoft", "settings.opt_profile_kindle_scribe_colorsoft"),
)


def _discover_wizard_presets(presets_dir: str, bundled_presets_dir: str) -> list[dict]:
    """Собирает список доступных пресетов (пользовательских + встроенных) с метаданными профиля."""
    seen: set[str] = set()
    entries: list[dict] = []
    for folder in (presets_dir, bundled_presets_dir):
        if not folder or not os.path.isdir(folder):
            continue
        for item in list_presets(folder):
            name_key = item["name"].strip().lower()
            if name_key in seen:
                continue
            try:
                payload = load_preset_file(item["path"])
            except Exception:
                continue
            seen.add(name_key)
            settings = payload.get("settings") or {}
            entries.append({
                "name": payload["name"],
                "path": item["path"],
                "device_profile": str(settings.get("device_profile") or "custom").strip().lower(),
                "output_format": str(settings.get("output_format") or "epub").strip().lower(),
                "device_sync_mode": str(settings.get("device_sync_mode") or "").strip().lower(),
                "image_color_profile": str(settings.get("image_color_profile") or "none").strip().lower(),
                "screen_width": str(settings.get("screen_width") or ""),
                "screen_height": str(settings.get("screen_height") or ""),
            })
    return entries


class FirstRunWizardDialog(QDialog):
    """Короткий онбординг в 3 шага: ридер → пресет и режим интерфейса → установка fb2cng."""

    def __init__(
        self,
        parent=None,
        *,
        base_dir: str = "",
        presets_dir: str = "",
        bundled_presets_dir: str = "",
        app_settings: dict | None = None,
        connected_readers: list | None = None,
        initial_fbc_cmd: str = "",
        initial_fbc_version: str = "",
        is_first_run: bool = True,
        worker_factory=None,
    ):
        super().__init__(parent)
        self._base_dir = base_dir
        self._presets_dir = presets_dir
        self._bundled_presets_dir = bundled_presets_dir
        self._app_settings = dict(app_settings or {})
        self._connected_readers = list(connected_readers or [])
        self._is_first_run = bool(is_first_run)
        self._worker_factory = worker_factory

        self._fbc_cmd = str(initial_fbc_cmd or "")
        self._fbc_version = str(initial_fbc_version or "")
        self._fbc_ready = bool(self._fbc_cmd and os.path.isfile(self._fbc_cmd))
        self._fbc_worker = None
        self._fbc_attempted = False
        self._fbc_skipped = False

        self._presets = _discover_wizard_presets(presets_dir, bundled_presets_dir)
        self._reader_buttons: dict[str, QPushButton] = {}
        self._step_labels: list[QLabel] = []

        # Определяем начальный профиль ридера (приоритет: подключённый ридер -> текущие настройки -> kindle)
        self._detected_reader_name = ""
        detected_family = self._detect_connected_family()
        cur_profile = str(self._app_settings.get("device_profile") or "kindle").strip().lower()
        if detected_family:
            self._selected_family = detected_family
            self._selected_profile = detected_family
        elif cur_profile in DEVICE_PROFILES:
            fam = profile_to_device_family(cur_profile)
            self._selected_family = fam if fam in {f[0] for f in _READER_FAMILIES} else ("pdf" if cur_profile == "pdf" else "kindle")
            self._selected_profile = cur_profile
        else:
            self._selected_family = "kindle"
            self._selected_profile = "kindle"

        self._selected_ui_mode = (
            UI_MODE_BASIC
            if self._is_first_run
            else normalize_ui_mode(self._app_settings.get("ui_mode", UI_MODE_STUDIO))
        )
        self._selected_preset_name = ""

        self.setWindowTitle(tr("wizard.title"))
        apply_themed_dialog_style(self, parent)
        self.setModal(True)
        self.setMinimumSize(640, 520)

        self._build_ui()
        self._select_family(self._selected_family, initial_profile=self._selected_profile)
        self._go_to_step(0)

    def _detect_connected_family(self) -> str:
        valid_families = {f[0] for f in _READER_FAMILIES}
        for dev in self._connected_readers:
            fam = resolve_device_family(dev)
            if fam in valid_families:
                self._detected_reader_name = str(getattr(dev, "name", "") or "").strip()
                return fam
        return ""

    def _build_ui(self):
        root = QVBoxLayout(self)
        root.setContentsMargins(22, 20, 22, 18)
        root.setSpacing(14)

        # Заголовок + индикатор 3 шагов
        hdr_row = QHBoxLayout()
        hdr_row.setSpacing(10)
        icon_lbl = SvgIconLabel("sparkles", icon_size=22)
        hdr_row.addWidget(icon_lbl)

        title_col = QVBoxLayout()
        title_col.setContentsMargins(0, 0, 0, 0)
        title_col.setSpacing(2)
        lbl_title = QLabel(tr("wizard.header_title"))
        lbl_title.setObjectName("AppTitle")
        title_col.addWidget(lbl_title)
        lbl_sub = QLabel(tr("wizard.header_subtitle"))
        lbl_sub.setObjectName("RowDesc")
        title_col.addWidget(lbl_sub)
        hdr_row.addLayout(title_col, 1)
        root.addLayout(hdr_row)

        step_bar = QHBoxLayout()
        step_bar.setSpacing(8)
        for idx, key in enumerate(("wizard.step1_short", "wizard.step2_short", "wizard.step3_short")):
            lbl = QLabel(f"{idx + 1}. {tr(key)}")
            lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
            lbl.setObjectName("NavPill")
            lbl.setProperty("nav", True)
            lbl.setMinimumHeight(28)
            step_bar.addWidget(lbl, 1)
            self._step_labels.append(lbl)
        root.addLayout(step_bar)

        self.stack = QStackedWidget()
        self.stack.addWidget(self._build_step1_reader())
        self.stack.addWidget(self._build_step2_preset_mode())
        self.stack.addWidget(self._build_step3_engine())
        root.addWidget(self.stack, 1)

        # Нижняя панель навигации
        footer = QHBoxLayout()
        footer.setSpacing(10)

        self.btn_skip = QPushButton(tr("wizard.btn_skip"))
        self.btn_skip.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_skip.clicked.connect(self.reject)
        footer.addWidget(self.btn_skip)

        footer.addStretch(1)

        self.btn_back = QPushButton(tr("wizard.btn_back"))
        self.btn_back.setObjectName("SecondaryButton")
        self.btn_back.setProperty("variant", "secondary")
        self.btn_back.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_back.clicked.connect(self._on_back_clicked)
        footer.addWidget(self.btn_back)

        self.btn_next = QPushButton(tr("wizard.btn_next"))
        self.btn_next.setObjectName("AccentButton")
        self.btn_next.setProperty("variant", "primary")
        self.btn_next.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_next.clicked.connect(self._on_next_clicked)
        footer.addWidget(self.btn_next)

        self.btn_finish = QPushButton(tr("wizard.btn_finish"))
        self.btn_finish.setObjectName("AccentButton")
        self.btn_finish.setProperty("variant", "primary")
        self.btn_finish.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_finish.clicked.connect(self._on_finish_clicked)
        footer.addWidget(self.btn_finish)

        root.addLayout(footer)

    def _build_step1_reader(self) -> QWidget:
        page = QWidget()
        lay = QVBoxLayout(page)
        lay.setContentsMargins(0, 4, 0, 0)
        lay.setSpacing(12)

        card, c_lay = create_section_card(tr("wizard.step1_title"))
        c_lay.setSpacing(10)

        desc = QLabel(tr("wizard.step1_desc"))
        desc.setObjectName("RowDesc")
        desc.setWordWrap(True)
        c_lay.addWidget(desc)

        if self._detected_reader_name:
            det_row = QHBoxLayout()
            det_row.setSpacing(6)
            det_row.addWidget(SvgIconLabel("check", icon_size=14))
            lbl_det = QLabel(tr("wizard.reader_detected", name=self._detected_reader_name))
            lbl_det.setObjectName("RowTitle")
            det_row.addWidget(lbl_det, 1)
            c_lay.addLayout(det_row)

        grid = QGridLayout()
        grid.setHorizontalSpacing(10)
        grid.setVerticalSpacing(10)
        for idx, (fam_key, title_key, desc_key) in enumerate(_READER_FAMILIES):
            btn = QPushButton(f"{tr(title_key)}\n{tr(desc_key)}")
            btn.setCheckable(True)
            btn.setObjectName("OptionPill")
            btn.setProperty("pill", True)
            btn.setMinimumHeight(58)
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            btn.clicked.connect(lambda checked=False, fk=fam_key: self._select_family(fk))
            self._reader_buttons[fam_key] = btn
            grid.addWidget(btn, idx // 2, idx % 2)
        c_lay.addLayout(grid)

        self.kindle_model_wrap = QWidget()
        km_row = QHBoxLayout(self.kindle_model_wrap)
        km_row.setContentsMargins(0, 6, 0, 0)
        km_row.setSpacing(10)
        lbl_km = QLabel(tr("wizard.kindle_model_label"))
        lbl_km.setObjectName("RowTitle")
        km_row.addWidget(lbl_km)
        self.kindle_model_combo = QComboBox()
        for prof_key, i18n_key in _KINDLE_MODELS:
            self.kindle_model_combo.addItem(tr(i18n_key), prof_key)
        self.kindle_model_combo.currentIndexChanged.connect(self._on_kindle_model_changed)
        km_row.addWidget(self.kindle_model_combo, 1)
        c_lay.addWidget(self.kindle_model_wrap)

        lay.addWidget(card)
        lay.addStretch(1)
        return page

    def _build_step2_preset_mode(self) -> QWidget:
        page = QWidget()
        lay = QVBoxLayout(page)
        lay.setContentsMargins(0, 4, 0, 0)
        lay.setSpacing(12)

        preset_card, p_lay = create_section_card(tr("wizard.step2_preset_title"))
        p_lay.setSpacing(8)
        lbl_p_desc = QLabel(tr("wizard.step2_preset_desc"))
        lbl_p_desc.setObjectName("RowDesc")
        lbl_p_desc.setWordWrap(True)
        p_lay.addWidget(lbl_p_desc)

        self.preset_combo = QComboBox()
        self.preset_combo.currentIndexChanged.connect(self._on_preset_changed)
        p_lay.addWidget(self.preset_combo)

        self.lbl_preset_summary = QLabel("")
        self.lbl_preset_summary.setObjectName("RowDesc")
        self.lbl_preset_summary.setWordWrap(True)
        p_lay.addWidget(self.lbl_preset_summary)
        lay.addWidget(preset_card)

        mode_card, m_lay = create_section_card(tr("wizard.step2_mode_title"))
        m_lay.setSpacing(8)
        self.ui_mode_selector = PillSelector(
            [
                (tr("settings.opt_ui_mode_basic"), UI_MODE_BASIC),
                (tr("settings.opt_ui_mode_studio"), UI_MODE_STUDIO),
            ],
            default=self._selected_ui_mode,
            callback=self._on_ui_mode_changed,
            segmented=True,
        )
        m_lay.addWidget(self.ui_mode_selector, 0, Qt.AlignmentFlag.AlignLeft)

        self.lbl_mode_desc = QLabel("")
        self.lbl_mode_desc.setObjectName("RowDesc")
        self.lbl_mode_desc.setWordWrap(True)
        m_lay.addWidget(self.lbl_mode_desc)
        self._update_mode_description()
        lay.addWidget(mode_card)

        lay.addStretch(1)
        return page

    def _build_step3_engine(self) -> QWidget:
        page = QWidget()
        lay = QVBoxLayout(page)
        lay.setContentsMargins(0, 4, 0, 0)
        lay.setSpacing(12)

        card, c_lay = create_section_card(tr("wizard.step3_title"))
        c_lay.setSpacing(12)

        lbl_desc = QLabel(tr("wizard.step3_desc"))
        lbl_desc.setObjectName("RowDesc")
        lbl_desc.setWordWrap(True)
        c_lay.addWidget(lbl_desc)

        status_row = QHBoxLayout()
        status_row.setSpacing(8)
        self.fbc_status_icon = SvgIconLabel("check" if self._fbc_ready else "download", icon_size=18)
        status_row.addWidget(self.fbc_status_icon)
        self.lbl_fbc_status = QLabel(
            tr("wizard.fbc_ready", ver=self._fbc_version or FBC_TARGET_VERSION)
            if self._fbc_ready
            else tr("fbc_setup.searching")
        )
        self.lbl_fbc_status.setObjectName("RowTitle")
        self.lbl_fbc_status.setWordWrap(True)
        status_row.addWidget(self.lbl_fbc_status, 1)
        c_lay.addLayout(status_row)

        self.pb_fbc = QProgressBar()
        self.pb_fbc.setObjectName("ConversionProgressBar")
        if self._fbc_ready:
            self.pb_fbc.setRange(0, 100)
            self.pb_fbc.setValue(100)
        else:
            self.pb_fbc.setRange(0, 0)
        self.pb_fbc.setFormat("%p%")
        c_lay.addWidget(self.pb_fbc)

        actions_row = QHBoxLayout()
        actions_row.setSpacing(8)
        self.btn_fbc_retry = QPushButton(tr("fbc_setup.btn_retry"))
        self.btn_fbc_retry.setObjectName("SecondaryButton")
        self.btn_fbc_retry.setProperty("variant", "secondary")
        self.btn_fbc_retry.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_fbc_retry.setVisible(False)
        self.btn_fbc_retry.clicked.connect(self._start_fbc_setup)
        actions_row.addWidget(self.btn_fbc_retry)

        self.btn_fbc_skip = QPushButton(tr("wizard.btn_skip_fbc"))
        self.btn_fbc_skip.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_fbc_skip.setVisible(not self._fbc_ready)
        self.btn_fbc_skip.clicked.connect(self._on_skip_fbc_clicked)
        actions_row.addWidget(self.btn_fbc_skip)
        actions_row.addStretch(1)
        c_lay.addLayout(actions_row)

        lay.addWidget(card)
        lay.addStretch(1)
        return page

    # --- Логика шагов ---

    def _select_family(self, family_key: str, *, initial_profile: str | None = None):
        self._selected_family = family_key
        for fk, btn in self._reader_buttons.items():
            active = fk == family_key
            btn.blockSignals(True)
            btn.setChecked(active)
            btn.blockSignals(False)
            btn.setObjectName("OptionPillActive" if active else "OptionPill")
            btn.style().unpolish(btn)
            btn.style().polish(btn)
            btn.update()

        is_kindle = family_key == "kindle"
        self.kindle_model_wrap.setVisible(is_kindle)
        if is_kindle:
            target = initial_profile if initial_profile in {m[0] for m in _KINDLE_MODELS} else "kindle"
            idx = self.kindle_model_combo.findData(target)
            if idx >= 0:
                self.kindle_model_combo.blockSignals(True)
                self.kindle_model_combo.setCurrentIndex(idx)
                self.kindle_model_combo.blockSignals(False)
            self._selected_profile = self.kindle_model_combo.currentData() or "kindle"
        else:
            self._selected_profile = family_key

        self._refresh_preset_combo()

    def _on_kindle_model_changed(self):
        if self._selected_family == "kindle":
            self._selected_profile = self.kindle_model_combo.currentData() or "kindle"
            self._refresh_preset_combo()

    def _refresh_preset_combo(self):
        self.preset_combo.blockSignals(True)
        self.preset_combo.clear()

        matching = [p for p in self._presets if p["device_profile"] == self._selected_profile]
        others = [p for p in self._presets if p["device_profile"] != self._selected_profile]

        for p in matching:
            self.preset_combo.addItem(f"{p['name']} — {tr('wizard.preset_recommended')}", p["name"])
        self.preset_combo.addItem(tr("wizard.preset_profile_only"), "")
        for p in others:
            self.preset_combo.addItem(p["name"], p["name"])

        self.preset_combo.setCurrentIndex(0)
        self.preset_combo.blockSignals(False)
        self._on_preset_changed()

    def _on_preset_changed(self):
        self._selected_preset_name = str(self.preset_combo.currentData() or "")
        if self._selected_preset_name:
            entry = next((p for p in self._presets if p["name"] == self._selected_preset_name), None)
            if entry is not None:
                fmt = entry["output_format"].upper()
                sync_key = f"settings.opt_sync_{entry['device_sync_mode']}"
                sync_lbl = tr(sync_key) if entry["device_sync_mode"] else ""
                if sync_lbl == sync_key:
                    sync_lbl = entry["device_sync_mode"]
                parts = [tr("wizard.summary_format", fmt=fmt)]
                if sync_lbl:
                    parts.append(tr("wizard.summary_delivery", mode=sync_lbl))
                if entry["screen_width"] and entry["screen_height"]:
                    parts.append(f"{entry['screen_width']}×{entry['screen_height']}")
                self.lbl_preset_summary.setText(" • ".join(parts))
                return

        prof = DEVICE_PROFILES.get(self._selected_profile) or {}
        fmt = str(prof.get("output_format") or "epub").upper()
        sync_mode = str(prof.get("device_sync_mode") or "")
        sync_key = f"settings.opt_sync_{sync_mode}"
        sync_lbl = tr(sync_key) if sync_mode else ""
        if sync_lbl == sync_key:
            sync_lbl = sync_mode
        parts = [tr("wizard.summary_format", fmt=fmt)]
        if sync_lbl:
            parts.append(tr("wizard.summary_delivery", mode=sync_lbl))
        self.lbl_preset_summary.setText(" • ".join(parts))

    def _on_ui_mode_changed(self, mode: str):
        self._selected_ui_mode = normalize_ui_mode(mode)
        self._update_mode_description()

    def _update_mode_description(self):
        key = "wizard.mode_basic_desc" if self._selected_ui_mode == UI_MODE_BASIC else "wizard.mode_studio_desc"
        self.lbl_mode_desc.setText(tr(key))

    def _go_to_step(self, step: int):
        step = max(0, min(2, int(step)))
        self.stack.setCurrentIndex(step)
        for idx, lbl in enumerate(self._step_labels):
            active = idx == step
            lbl.setProperty("active", active)
            lbl.setObjectName("NavPillActive" if active else "NavPill")
            lbl.style().unpolish(lbl)
            lbl.style().polish(lbl)
            lbl.update()

        self.btn_back.setVisible(step > 0)
        self.btn_next.setVisible(step < 2)
        self.btn_finish.setVisible(step == 2)
        self._sync_finish_button_state()

        if step == 2 and not self._fbc_ready and not self._fbc_attempted:
            self._start_fbc_setup()

    def _sync_finish_button_state(self):
        running = self._fbc_worker is not None and self._fbc_worker.isRunning()
        self.btn_finish.setEnabled(self._fbc_ready or self._fbc_skipped or (self._fbc_attempted and not running))
        self.btn_back.setEnabled(not running)

    def _on_back_clicked(self):
        self._go_to_step(self.stack.currentIndex() - 1)

    def _on_next_clicked(self):
        self._go_to_step(self.stack.currentIndex() + 1)

    def _on_finish_clicked(self):
        self._stop_fbc_worker()
        self.accept()

    # --- Шаг 3: встроенная установка fb2cng ---

    def _start_fbc_setup(self):
        if self._fbc_ready:
            return
        if self._fbc_worker is not None and self._fbc_worker.isRunning():
            return
        self._fbc_attempted = True
        self._fbc_skipped = False
        self.btn_fbc_retry.setVisible(False)
        self.btn_fbc_skip.setVisible(True)
        self.fbc_status_icon.set_icon_name("download")
        self.lbl_fbc_status.setText(tr("fbc_setup.searching"))
        self.pb_fbc.setRange(0, 0)

        if callable(self._worker_factory):
            worker = self._worker_factory(self._base_dir, FBC_TARGET_VERSION, self)
        else:
            worker = FbcEnsureWorker(
                user_data_dir=self._base_dir,
                target_version=FBC_TARGET_VERSION,
                allow_download=True,
                parent=self,
            )
        self._fbc_worker = worker
        worker.status_changed.connect(self._on_fbc_status_changed)
        worker.progress_changed.connect(self._on_fbc_progress_changed)
        worker.finished_check.connect(self._on_fbc_finished)
        worker.finished.connect(worker.deleteLater)
        self._sync_finish_button_state()
        worker.start()

    def _on_fbc_status_changed(self, status_code: str):
        if status_code == "searching":
            self.lbl_fbc_status.setText(tr("fbc_setup.searching"))
        elif status_code == "verifying":
            self.lbl_fbc_status.setText(tr("fbc_setup.verifying"))
            self.pb_fbc.setRange(0, 0)
        elif status_code.startswith("downloading:"):
            reason = status_code.split(":", 1)[1]
            reason_key = {
                "not_found": "fbc_setup.reason_not_found",
                "incompatible_version": "fbc_setup.reason_incompatible_version",
                "hash_mismatch": "fbc_setup.reason_hash_mismatch",
            }.get(reason, "fbc_setup.reason_default")
            self.lbl_fbc_status.setText(tr(reason_key, ver=FBC_TARGET_VERSION))

    def _on_fbc_progress_changed(self, downloaded: int, total: int, asset_name: str):
        if total and total > 0:
            pct = int(min(100, max(0, (downloaded * 100) // total)))
            if self.pb_fbc.maximum() != 100:
                self.pb_fbc.setRange(0, 100)
            self.pb_fbc.setValue(pct)
            dl_mb = downloaded / (1024 * 1024)
            tot_mb = total / (1024 * 1024)
            self.lbl_fbc_status.setText(
                tr("fbc_setup.progress", name=asset_name, dl=f"{dl_mb:.1f}", total=f"{tot_mb:.1f}")
            )
        else:
            if self.pb_fbc.maximum() != 0:
                self.pb_fbc.setRange(0, 0)
            if asset_name:
                self.lbl_fbc_status.setText(tr("fbc_setup.downloading_generic", name=asset_name))

    def _on_fbc_finished(self, result: dict):
        self._fbc_worker = None
        if result.get("ok") and result.get("path"):
            self._fbc_ready = True
            self._fbc_cmd = str(result["path"])
            self._fbc_version = str(result.get("version") or FBC_TARGET_VERSION)
            self.fbc_status_icon.set_icon_name("check")
            self.lbl_fbc_status.setText(tr("wizard.fbc_ready", ver=self._fbc_version))
            self.pb_fbc.setRange(0, 100)
            self.pb_fbc.setValue(100)
            self.btn_fbc_retry.setVisible(False)
            self.btn_fbc_skip.setVisible(False)
        elif result.get("cancelled") or self._fbc_skipped:
            self._fbc_skipped = True
            self.fbc_status_icon.set_icon_name("info")
            self.lbl_fbc_status.setText(tr("wizard.fbc_skipped"))
            self.pb_fbc.setRange(0, 100)
            self.pb_fbc.setValue(0)
            self.btn_fbc_retry.setVisible(True)
        else:
            err_text = result.get("error") or result.get("reason") or "unknown error"
            self.fbc_status_icon.set_icon_name("warning")
            self.lbl_fbc_status.setText(tr("wizard.fbc_error", e=err_text))
            self.pb_fbc.setRange(0, 100)
            self.pb_fbc.setValue(0)
            self.btn_fbc_retry.setVisible(True)
        self._sync_finish_button_state()

    def _on_skip_fbc_clicked(self):
        self._fbc_skipped = True
        self._stop_fbc_worker()
        self.fbc_status_icon.set_icon_name("info")
        self.lbl_fbc_status.setText(tr("wizard.fbc_skipped"))
        self.pb_fbc.setRange(0, 100)
        self.pb_fbc.setValue(0)
        self.btn_fbc_retry.setVisible(True)
        self._sync_finish_button_state()

    def _stop_fbc_worker(self):
        worker = self._fbc_worker
        if worker is not None:
            self._fbc_worker = None
            stop_qthread_safely(worker, timeout_ms=2500)

    def reject(self):
        self._stop_fbc_worker()
        super().reject()

    def closeEvent(self, event):
        self._stop_fbc_worker()
        super().closeEvent(event)

    def get_result(self) -> dict:
        """Возвращает выбранные пользователем параметры мастера."""
        return {
            "device_profile": self._selected_profile,
            "preset_name": self._selected_preset_name,
            "ui_mode": self._selected_ui_mode,
            "fbc_cmd": self._fbc_cmd if self._fbc_ready else "",
            "fbc_version": self._fbc_version if self._fbc_ready else "",
        }
