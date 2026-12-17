"""Миксин секции FLibrary (INPX + 7z и дополнительные источники) для диалога источника."""

from __future__ import annotations

import os

from PyQt6.QtWidgets import QCheckBox, QFileDialog, QLabel, QLineEdit

from core.flibrary_7z import resolve_flibrary_extra_sources
from core.i18n import tr
from core.online_libraries import (
    FLIBRARY_EXTRA_DIR_KEYS,
    PROVIDER_INPX_7Z,
    VALID_FLIBRARY_EXTRA_KEYS,
)


class OnlineLibraryDialogFlibraryMixin:
    """Управление путями INPX/7z и сворачиваемой панелью дополнительных источников FLibrary."""

    def _choose_inpx_books_dir(self) -> None:
        cur = self.books_dir_edit.text().strip()
        inpx_cur = self.storage_dir_edit.text().strip()
        start = cur or (os.path.dirname(inpx_cur) if inpx_cur else os.path.expanduser("~"))
        chosen = QFileDialog.getExistingDirectory(
            self,
            tr("online_lib.dlg_choose_inpx_books_dir"),
            start,
        )
        if chosen:
            self.books_dir_edit.setText(chosen)

    def _choose_7z_executable(self) -> None:
        cur = self.seven_zip_edit.text().strip()
        start = os.path.dirname(cur) if cur else os.path.expanduser("~")
        chosen, _flt = QFileDialog.getOpenFileName(
            self,
            tr("online_lib.dlg_choose_7z"),
            start,
        )
        if chosen:
            self.seven_zip_edit.setText(chosen)

    def _on_flibrary_extra_toggled(self, checked: bool) -> None:
        is_inpx_7z = self._current_provider_type() == PROVIDER_INPX_7Z
        self.flibrary_extra_panel.setVisible(bool(checked) and is_inpx_7z)
        self._refresh_flibrary_extra_status()

    def _on_inpx_paths_changed(self) -> None:
        if self._current_provider_type() == PROVIDER_INPX_7Z:
            self._refresh_flibrary_extra_status()

    def _apply_extra_row_enabled_state(self, key: str, checked: bool) -> None:
        row = self._flibrary_extra_rows.get(key)
        if not row:
            return
        row["edit"].setEnabled(bool(checked))  # type: ignore[union-attr]
        row["btn_browse"].setEnabled(bool(checked))  # type: ignore[union-attr]
        row["btn_clear"].setEnabled(bool(checked))  # type: ignore[union-attr]

    def _on_extra_row_enabled_changed(self, key: str, checked: bool) -> None:
        self._apply_extra_row_enabled_state(key, checked)
        self._refresh_flibrary_extra_status()

    def _choose_flibrary_extra_source(self, key: str) -> None:
        row = self._flibrary_extra_rows.get(key)
        if not row:
            return
        edit: QLineEdit = row["edit"]  # type: ignore[assignment]
        name = tr(str(row["lbl_key"]))
        cur = edit.text().strip()
        books_cur = self.books_dir_edit.text().strip()
        inpx_cur = self.storage_dir_edit.text().strip()
        fallback_dir = books_cur or (os.path.dirname(inpx_cur) if inpx_cur else os.path.expanduser("~"))
        if key in FLIBRARY_EXTRA_DIR_KEYS:
            start = cur or fallback_dir
            chosen = QFileDialog.getExistingDirectory(
                self,
                tr("online_lib.dlg_choose_extra_dir", name=name),
                start,
            )
        else:
            start = os.path.dirname(cur) if cur else fallback_dir
            chosen, _flt = QFileDialog.getOpenFileName(
                self,
                tr("online_lib.dlg_choose_extra_file", name=name),
                start,
                tr("online_lib.filter_extra_archives"),
            )
        if chosen:
            edit.setText(chosen)

    def _clear_flibrary_extra_source(self, key: str) -> None:
        row = self._flibrary_extra_rows.get(key)
        if row:
            row["edit"].clear()  # type: ignore[union-attr]

    def _collect_flibrary_extra_raw(self) -> tuple[dict[str, str], tuple[str, ...]]:
        extra_sources: dict[str, str] = {}
        disabled: list[str] = []
        for key in VALID_FLIBRARY_EXTRA_KEYS:
            row = self._flibrary_extra_rows.get(key)
            if not row:
                continue
            chk: QCheckBox = row["chk"]  # type: ignore[assignment]
            edit: QLineEdit = row["edit"]  # type: ignore[assignment]
            if not chk.isChecked():
                disabled.append(key)
            raw_val = edit.text().strip()
            if raw_val:
                extra_sources[key] = raw_val
        return extra_sources, tuple(disabled)

    def _refresh_flibrary_extra_status(self) -> None:
        if not hasattr(self, "_flibrary_extra_rows"):
            return
        inpx_path = self.storage_dir_edit.text().strip()
        books_dir = self.books_dir_edit.text().strip()
        extra_sources, disabled = self._collect_flibrary_extra_raw()
        resolved = resolve_flibrary_extra_sources(
            os.path.expanduser(inpx_path) if inpx_path else "",
            books_dir=os.path.expanduser(books_dir) if books_dir else "",
            extra_sources=extra_sources,
            extra_sources_disabled=disabled,
        )
        status_map = {
            "auto": (tr("online_lib.extra_status_auto"), "ok"),
            "manual": (tr("online_lib.extra_status_manual"), "ok"),
            "disabled": (tr("online_lib.extra_status_disabled"), ""),
            "missing": (tr("online_lib.extra_status_missing"), ""),
            "invalid": (tr("online_lib.extra_status_invalid"), "err"),
        }
        found_count = 0
        for key, row in self._flibrary_extra_rows.items():
            info = resolved.get(key)
            mode = info.mode if info is not None else "missing"
            if info is not None and info.exists:
                found_count += 1
            text, prop = status_map.get(mode, (tr("online_lib.extra_status_missing"), ""))
            badge: QLabel = row["badge"]  # type: ignore[assignment]
            badge.setText(text)
            badge.setToolTip(info.path if (info is not None and info.path) else "")
            badge.setProperty("status", prop)
            st = badge.style()
            if st is not None:
                st.unpolish(badge)
                st.polish(badge)
        arrow = "▾" if self.flibrary_extra_toggle_btn.isChecked() else "▸"
        if inpx_path or extra_sources:
            title = tr(
                "online_lib.flibrary_extra_toggle_summary",
                found=found_count,
                total=len(VALID_FLIBRARY_EXTRA_KEYS),
            )
        else:
            title = tr("online_lib.flibrary_extra_toggle")
        self.flibrary_extra_toggle_btn.setText(f"{arrow} {title}")
