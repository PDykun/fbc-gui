import collections
import hashlib
import os

from PyQt6.QtCore import QObject, QSize, Qt, QTimer, QUrl
from PyQt6.QtGui import QColor, QDesktopServices, QIcon, QPainter, QPixmap
from PyQt6.QtWidgets import QApplication, QFileDialog

from core.config import atomic_write_text
from core.css_preview import (
    VALID_FONT_EXTENSIONS,
    get_default_css_ui_state,
    install_user_fonts,
    parse_css_file_to_state,
    parse_ttf_names,
)
from core.css_preview import (
    build_full_preview_html as render_preview_html,
)
from core.css_preview import (
    generate_css_content as build_css_content,
)
from core.fb2_processor import extract_book_preview_data, get_book_xml
from core.i18n import (
    LEGACY_ALIGN_MAP,
    LEGACY_NOTE_BG_MAP,
    LEGACY_NOTE_BORDER_MAP,
    LEGACY_STYLE_MAP,
    get_note_bg_options,
    tr,
)
from core.logger import get_logger
from core.workers import BackgroundTaskWorker
from ui.dialogs import show_themed_message
from ui.pages import PAGE_STYLES_INDEX
from ui.theme import load_font_preview_info

logger = get_logger("app")
_MAX_VIGNETTE_ICON_CACHE = 128


class PreviewController:
    """Контроллер шрифтов, визуального редактора CSS и предпросмотра книги."""

    def register_all_fonts(self):
        if not os.path.exists(self.fonts_dir):
            return
        for f in os.listdir(self.fonts_dir):
            if f.lower().endswith(('.ttf', '.otf', '.woff', '.woff2')):
                full_path = os.path.join(self.fonts_dir, f)
                preview_info = load_font_preview_info(full_path) or {}
                qt_family = preview_info.get('family') or None
                names = parse_ttf_names(full_path)
                best = qt_family or names.get(1) or names.get(4) or names.get(6) or os.path.splitext(f)[0]
                self.font_map[f] = {
                    'family': qt_family or names.get(1),
                    'full': names.get(4),
                    'ps': names.get(6),
                    'best_name': best,
                    'style_name': preview_info.get('style_name', ''),
                    'weight': preview_info.get('weight', 400),
                    'italic': preview_info.get('italic', False),
                    'supports_latin': preview_info.get('supports_latin', True),
                    'sample': preview_info.get('sample', ''),
                    'path': preview_info.get('path', full_path),
                }

    def resolve_font_family(self, font_filename):
        if not font_filename or font_filename in ("__none__", "Нет", "None"):
            return "Georgia"
        info = self.font_map.get(font_filename)
        return (info.get('family') or info.get('best_name') or "Georgia") if info else "Georgia"

    def resolve_font_preview_info(self, font_filename):
        if not font_filename or font_filename in ("__none__", "Нет", "None"):
            return None
        info = self.font_map.get(font_filename)
        if info is not None:
            return info
        fonts_dir = getattr(self, "fonts_dir", "")
        if fonts_dir:
            full_path = os.path.join(fonts_dir, font_filename)
            if os.path.isfile(full_path):
                loaded = load_font_preview_info(full_path)
                if loaded is not None:
                    self.font_map[font_filename] = loaded
                return loaded
        return None

    def get_available_fonts(self):
        fonts = []
        if os.path.exists(self.fonts_dir):
            for f in sorted(os.listdir(self.fonts_dir)):
                if f.lower().endswith(VALID_FONT_EXTENSIONS):
                    fonts.append(f)
        return fonts or ["PT-Astra-Serif_Regular.ttf", "PomorskyUnicode.otf"]

    def _refresh_font_combos(self):
        available = self.get_available_fonts()
        font_options = [(tr("styles.font_none"), "__none__")] + [(f, f) for f in available]
        self._loading_css = True
        try:
            for cb_name in ("font_para_cb", "font_drop_cb", "font_title_cb", "font_author_cb"):
                cb = getattr(self, cb_name, None)
                if cb is None:
                    continue
                delegate = cb.itemDelegate()
                if hasattr(delegate, "clear_cache"):
                    delegate.clear_cache()
                cur_val = self._get_combo_data(cb, "__none__")
                self._populate_data_combo(cb, font_options, cur_val)
        finally:
            self._loading_css = False
        if hasattr(self, "lbl_fonts_drop_hint"):
            self.lbl_fonts_drop_hint.setText(tr("styles.drop_fonts_hint", count=len(available)))

    def _install_font_files(self, filepaths):
        installed, errors = install_user_fonts(filepaths, self.fonts_dir)
        if installed:
            self.register_all_fonts()
            self._refresh_font_combos()
            self.refresh_preview()
            logger.info("Установлены пользовательские шрифты: %s", ", ".join(installed))
        if errors:
            err_txt = "\n".join(f"{name}: {msg}" for name, msg in errors)
            show_themed_message(self, tr("common.warning"), tr("styles.err_fonts_install", e=err_txt), "warning")
        elif installed:
            self._notify_preview_info(
                tr("common.success"),
                tr("styles.msg_fonts_installed", count=len(installed), names=", ".join(installed)),
            )

    def add_user_fonts_clicked(self):
        files, _ = QFileDialog.getOpenFileNames(
            self, tr("styles.dlg_select_fonts"), "", tr("styles.filter_fonts")
        )
        if files:
            self._install_font_files(files)

    def open_fonts_folder_clicked(self):
        os.makedirs(self.fonts_dir, exist_ok=True)
        QDesktopServices.openUrl(QUrl.fromLocalFile(os.path.abspath(self.fonts_dir)))

    def _get_vignettes_dir(self):
        base_dir = getattr(self, "base_dir", "") or os.path.dirname(os.path.abspath(self.fonts_dir))
        return os.path.join(base_dir, "vignettes")

    def _build_vignette_icon(self, abs_path):
        if not abs_path or not os.path.isfile(abs_path):
            return QIcon()
        cache = getattr(self, "_vignette_icon_cache", None)
        if not isinstance(cache, collections.OrderedDict):
            cache = collections.OrderedDict()
            self._vignette_icon_cache = cache
        try:
            mtime = os.path.getmtime(abs_path)
        except OSError:
            return QIcon()
        cache_key = (abs_path, mtime)
        if cache_key in cache:
            cache.move_to_end(cache_key)
            return cache[cache_key]
        pm = QPixmap(abs_path)
        if pm.isNull():
            return QIcon()
        w, h = 56, 16
        canvas = QPixmap(w, h)
        canvas.fill(QColor("#FAF7F0"))
        scaled = pm.scaled(w - 4, h - 2, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation)
        painter = QPainter(canvas)
        try:
            x = (w - scaled.width()) // 2
            y = (h - scaled.height()) // 2
            painter.drawPixmap(x, y, scaled)
        finally:
            painter.end()
        icon = QIcon(canvas)
        cache[cache_key] = icon
        while len(cache) > _MAX_VIGNETTE_ICON_CACHE:
            cache.popitem(last=False)
        return icon

    def _build_vignette_slot_options(self):
        from core.vignettes import VIGNETTE_VALUE_BUILTIN, VIGNETTE_VALUE_NONE, list_available_vignettes

        opts = [
            (tr("styles.vignette_opt_none"), VIGNETTE_VALUE_NONE, ""),
            (tr("styles.vignette_opt_builtin"), VIGNETTE_VALUE_BUILTIN, ""),
        ]
        for asset in list_available_vignettes(self._get_vignettes_dir()):
            opts.append((asset.filename, asset.rel_value, asset.abs_path))
        return opts

    def sync_vignettes_ui_from_settings(self):
        if not hasattr(self, "vignettes_enabled_cb"):
            return
        from core.vignettes import (
            VIGNETTE_PACK_CLASSIC,
            VIGNETTE_PACK_CUSTOM,
            VIGNETTE_PACK_NONE,
            VIGNETTE_SLOTS,
            detect_pack_from_slots,
            get_pack_slot_mapping,
            normalize_vignettes_map,
        )

        self._loading_vignettes = True
        try:
            enabled = str(self.app_settings.get("vignettes_enabled", "false")).strip().lower() == "true"
            slots = normalize_vignettes_map(self.app_settings.get("vignettes_slots"))
            pack_id = str(self.app_settings.get("vignettes_pack", VIGNETTE_PACK_NONE) or VIGNETTE_PACK_NONE).strip().lower()
            if enabled and not any(slots.values()) and pack_id not in ("", VIGNETTE_PACK_NONE, VIGNETTE_PACK_CUSTOM):
                slots = get_pack_slot_mapping(pack_id)
            if pack_id == VIGNETTE_PACK_CUSTOM:
                combo_pack = VIGNETTE_PACK_CUSTOM
            else:
                detected = detect_pack_from_slots(slots) if any(slots.values()) else pack_id
                combo_pack = detected if detected not in ("", VIGNETTE_PACK_NONE) else VIGNETTE_PACK_CLASSIC

            self.vignettes_enabled_cb.setChecked(enabled)
            if hasattr(self, "vignettes_pack_cb"):
                idx = self.vignettes_pack_cb.findData(combo_pack)
                if idx >= 0:
                    self.vignettes_pack_cb.setCurrentIndex(idx)
                self.vignettes_pack_cb.setEnabled(enabled)

            slot_options = self._build_vignette_slot_options()
            icon_map = {val: self._build_vignette_icon(path) for _, val, path in slot_options if path}
            plain_options = [(label, val) for label, val, _ in slot_options]
            for slot in VIGNETTE_SLOTS:
                cb = (getattr(self, "vignette_slot_combos", None) or {}).get(slot)
                if cb is None:
                    continue
                cur_val = slots.get(slot, "")
                opts = list(plain_options)
                if cur_val and all(v != cur_val for _, v in opts):
                    opts.append((os.path.basename(cur_val), cur_val))
                cb.setIconSize(QSize(56, 16))
                self._populate_data_combo(cb, opts, cur_val)
                for i in range(cb.count()):
                    ico = icon_map.get(cb.itemData(i))
                    if ico and not ico.isNull():
                        cb.setItemIcon(i, ico)
                cb.setEnabled(enabled)
        finally:
            self._loading_vignettes = False

    def _commit_vignettes_settings(self, enabled, pack_id, slots):
        self.app_settings["vignettes_enabled"] = "true" if enabled else "false"
        self.app_settings["vignettes_pack"] = pack_id
        self.app_settings["vignettes_slots"] = dict(slots)
        if hasattr(self, "save_app_settings"):
            self.save_app_settings()
        if hasattr(self, "update_fbc_config_file"):
            self.update_fbc_config_file()
        self.refresh_preview()

    def on_vignettes_enabled_changed(self, checked):
        if getattr(self, "_loading_vignettes", False):
            return
        from core.vignettes import (
            VIGNETTE_PACK_CLASSIC,
            VIGNETTE_PACK_CUSTOM,
            VIGNETTE_PACK_NONE,
            detect_pack_from_slots,
            get_pack_slot_mapping,
            normalize_vignettes_map,
        )

        enabled = bool(checked)
        slots = normalize_vignettes_map(self.app_settings.get("vignettes_slots"))
        pack_id = str(self.app_settings.get("vignettes_pack", VIGNETTE_PACK_NONE) or VIGNETTE_PACK_NONE).strip().lower()
        if enabled and not any(slots.values()):
            target_pack = pack_id if pack_id not in ("", VIGNETTE_PACK_NONE, VIGNETTE_PACK_CUSTOM) else VIGNETTE_PACK_CLASSIC
            slots = get_pack_slot_mapping(target_pack)
            pack_id = target_pack
        elif enabled and pack_id != VIGNETTE_PACK_CUSTOM:
            pack_id = detect_pack_from_slots(slots)
        self._commit_vignettes_settings(enabled, pack_id, slots)
        self.sync_vignettes_ui_from_settings()

    def on_vignettes_pack_changed(self, _idx=0):
        if getattr(self, "_loading_vignettes", False) or not hasattr(self, "vignettes_pack_cb"):
            return
        from core.vignettes import VIGNETTE_PACK_CUSTOM, get_pack_slot_mapping, normalize_vignettes_map

        pack_id = str(self._get_combo_data(self.vignettes_pack_cb, "") or "").strip().lower()
        if not pack_id:
            return
        enabled = bool(self.vignettes_enabled_cb.isChecked()) if hasattr(self, "vignettes_enabled_cb") else True
        if pack_id == VIGNETTE_PACK_CUSTOM:
            slots = normalize_vignettes_map(self.app_settings.get("vignettes_slots"))
        else:
            slots = get_pack_slot_mapping(pack_id)
        self._commit_vignettes_settings(enabled, pack_id, slots)
        self.sync_vignettes_ui_from_settings()
        if pack_id == VIGNETTE_PACK_CUSTOM and hasattr(self, "btn_toggle_vignette_slots"):
            if not self.btn_toggle_vignette_slots.isChecked():
                self.btn_toggle_vignette_slots.setChecked(True)

    def on_vignette_slot_changed(self, *_args):
        if getattr(self, "_loading_vignettes", False):
            return
        from core.vignettes import VIGNETTE_SLOTS, detect_pack_from_slots, normalize_vignettes_map

        raw_slots = {}
        combos = getattr(self, "vignette_slot_combos", None) or {}
        for slot in VIGNETTE_SLOTS:
            cb = combos.get(slot)
            raw_slots[slot] = self._get_combo_data(cb, "") if cb is not None else ""
        slots = normalize_vignettes_map(raw_slots)
        pack_id = detect_pack_from_slots(slots)
        enabled = bool(self.vignettes_enabled_cb.isChecked()) if hasattr(self, "vignettes_enabled_cb") else True
        self._commit_vignettes_settings(enabled, pack_id, slots)
        if hasattr(self, "vignettes_pack_cb"):
            self._loading_vignettes = True
            try:
                idx = self.vignettes_pack_cb.findData(pack_id)
                if idx >= 0:
                    self.vignettes_pack_cb.setCurrentIndex(idx)
            finally:
                self._loading_vignettes = False

    def add_user_vignettes_clicked(self):
        from core.vignettes import install_user_vignettes

        files, _ = QFileDialog.getOpenFileNames(
            self, tr("styles.dlg_select_vignettes"), "", tr("styles.filter_vignettes")
        )
        if not files:
            return
        installed, errors = install_user_vignettes(files, self._get_vignettes_dir())
        if installed:
            cache = getattr(self, "_vignette_icon_cache", None)
            if isinstance(cache, dict):
                cache.clear()
            self.sync_vignettes_ui_from_settings()
            self.refresh_preview()
            logger.info("Импортированы пользовательские виньетки: %s", ", ".join(installed))
        if errors:
            err_txt = "\n".join(f"{name}: {msg}" for name, msg in errors)
            show_themed_message(self, tr("common.warning"), tr("styles.err_vignettes_install", e=err_txt), "warning")
        elif installed:
            self._notify_preview_info(
                tr("common.success"),
                tr("styles.msg_vignettes_installed", count=len(installed), names=", ".join(installed)),
            )

    def open_vignettes_folder_clicked(self):
        vig_dir = self._get_vignettes_dir()
        os.makedirs(vig_dir, exist_ok=True)
        QDesktopServices.openUrl(QUrl.fromLocalFile(os.path.abspath(vig_dir)))

    def _schedule_refresh_preview(self, delay_ms=280):
        if getattr(self, "_closing", False):
            return
        timer = getattr(self, "_preview_refresh_timer", None)
        if timer is None:
            parent = self if isinstance(self, QObject) else None
            timer = QTimer(parent)
            timer.setSingleShot(True)
            timer.timeout.connect(self.refresh_preview)
            self._preview_refresh_timer = timer
        timer.start(int(delay_ms))

    def on_style_param_changed(self, *args):
        if getattr(self, '_loading_css', False):
            return
        self.save_visual_css(show_alert=False)
        self._schedule_refresh_preview(280)

    def on_custom_css_changed(self, *args):
        if getattr(self, '_loading_css', False) or getattr(self, '_closing', False):
            return
        timer = getattr(self, '_custom_css_save_timer', None)
        if timer is None:
            parent = self if isinstance(self, QObject) else None
            timer = QTimer(parent)
            timer.setSingleShot(True)
            timer.timeout.connect(self._flush_custom_css_change)
            self._custom_css_save_timer = timer
        timer.start(400)

    def _flush_custom_css_change(self):
        if getattr(self, '_loading_css', False) or getattr(self, '_closing', False):
            return
        self.save_visual_css(show_alert=False)
        self._schedule_refresh_preview(100)

    def flush_pending_custom_css_save(self):
        """Синхронно сохраняет отложенные правки Custom CSS, если debounce-таймер активен."""
        timer = getattr(self, '_custom_css_save_timer', None)
        was_active = False
        if timer is not None:
            try:
                was_active = bool(timer.isActive())
                if was_active:
                    timer.stop()
            except RuntimeError:
                pass
        if was_active and not getattr(self, '_loading_css', False):
            self.save_visual_css(show_alert=False)

    def set_preview_fullscreen(self, enabled: bool):
        """Разворачивает правую панель предпросмотра на всю ширину вкладки «Стили» или возвращает Split View."""
        flag = bool(enabled)
        self._preview_fullscreen = flag
        editor = getattr(self, "styles_editor_pane", None)
        if editor is not None:
            editor.setVisible(not flag)
        btn = getattr(self, "btn_preview_fullscreen", None)
        if btn is not None:
            btn.blockSignals(True)
            btn.setChecked(flag)
            btn.setText(tr("preview.btn_exit_fullscreen") if flag else tr("preview.btn_fullscreen"))
            btn.blockSignals(False)
        if flag and getattr(self, "_preview_dirty", False):
            self.refresh_preview(force=True)

    def _notify_preview_info(self, title, text):
        if hasattr(self, "show_toast"):
            self.show_toast(text, kind="success")
        else:
            show_themed_message(self, title, text, "info")

    def copy_css_to_clipboard(self):
        css_txt = ""
        if hasattr(self, "css_preview_text"):
            css_txt = self.css_preview_text.toPlainText()
        if not css_txt and hasattr(self, "generate_css_content"):
            css_txt = self.generate_css_content()
        cb = QApplication.clipboard()
        if cb is not None:
            cb.setText(css_txt)
        self._notify_preview_info(tr("common.success"), tr("styles.msg_css_copied"))

    def _sync_preview_book_combo(self, mode, selected_data):
        combo = getattr(self, "preview_book_combo", None)
        if combo is None:
            return
        files_data = getattr(self, "files_data", None) or {}
        show_combo = (mode == "book") and (len(files_data) >= 2)
        combo.setVisible(show_combo)
        if not show_combo:
            return

        selected_id = None
        if selected_data is not None:
            for iid, d in files_data.items():
                if d is selected_data:
                    selected_id = iid
                    break

        combo.blockSignals(True)
        try:
            combo.clear()
            target_idx = 0
            for idx, (iid, d) in enumerate(files_data.items()):
                meta = d.get("meta") or {}
                title = str(meta.get("title") or "").strip()
                last = str(meta.get("last") or "").strip()
                if last and title:
                    label = f"{last} — {title}"
                else:
                    label = title or str(d.get("display_name") or os.path.basename(d.get("path", "")))
                combo.addItem(label, iid)
                if iid == selected_id:
                    target_idx = idx
            if combo.count() > 0:
                combo.setCurrentIndex(target_idx)
        finally:
            combo.blockSignals(False)

    def on_preview_book_selected(self, idx):
        combo = getattr(self, "preview_book_combo", None)
        if combo is None or idx < 0:
            return
        item_id = combo.itemData(idx)
        if not item_id:
            return
        if hasattr(self, "table") and hasattr(self, "_find_table_row_by_item_id"):
            row = self._find_table_row_by_item_id(item_id)
            if row >= 0:
                self.table.selectRow(row)
        self.refresh_preview()

    def on_preview_mode_changed(self, mode):
        self.preview_source_mode = "sample" if mode == "sample" else "book"
        self.refresh_preview()

    def on_preview_simulate_eink_toggled(self, checked):
        self.app_settings["preview_simulate_eink"] = "true" if checked else "false"
        self.save_app_settings()
        self.refresh_preview()

    def _get_selected_book_data(self):
        if not hasattr(self, "table") or not self.files_data:
            return None
        rows = self.table.selectionModel().selectedRows()
        if rows:
            it0 = self.table.item(rows[0].row(), 0)
            if it0:
                data = self.files_data.get(it0.data(Qt.ItemDataRole.UserRole))
                if data:
                    return data
        return next(iter(self.files_data.values()), None)

    @staticmethod
    def _compute_book_preview_cache_key(data):
        source_key = data.get("source_key") or data.get("path") or ""
        path = data.get("path") or ""
        try:
            st = os.stat(path)
            file_sig = (st.st_mtime_ns, st.st_size)
        except OSError:
            file_sig = (None, None)
        meta = data.get("meta") or {}
        meta_sig = tuple(
            sorted(
                (k, tuple(v) if isinstance(v, list) else v)
                for k, v in meta.items()
            )
        )
        cov = data.get("cover_bytes")
        cov_sig = (len(cov), hashlib.sha1(cov).digest()) if cov else None
        cov_mime = data.get("cover_mime") or ""
        return (source_key, file_sig, meta_sig, cov_sig, cov_mime)

    def _start_async_book_preview_load(self, selected_data, cache_key):
        if getattr(self, "_book_preview_inflight_key", None) == cache_key:
            return None
        req_id = getattr(self, "_book_preview_req_id", 0) + 1
        self._book_preview_req_id = req_id
        self._book_preview_inflight_key = cache_key
        workers_set = getattr(self, "_book_preview_workers", None)
        if workers_set is None:
            workers_set = set()
            self._book_preview_workers = workers_set

        snap = {
            "path": selected_data.get("path", ""),
            "archive_entry": selected_data.get("archive_entry"),
            "meta": dict(selected_data.get("meta") or {}),
            "cover_bytes": selected_data.get("cover_bytes"),
            "cover_mime": selected_data.get("cover_mime"),
        }
        if "xml" in selected_data:
            snap["xml"] = selected_data["xml"]

        def _load():
            return extract_book_preview_data(
                get_book_xml(snap),
                meta=snap.get("meta"),
                cover_bytes=snap.get("cover_bytes"),
                cover_mime=snap.get("cover_mime"),
            )

        parent_obj = self if isinstance(self, QObject) else None
        worker = BackgroundTaskWorker(_load, parent=parent_obj)
        workers_set.add(worker)

        def _on_done(book_preview, err, w=worker, rid=req_id, key=cache_key):
            workers_set.discard(w)
            if getattr(self, "_book_preview_inflight_key", None) == key:
                self._book_preview_inflight_key = None
            pending_browser = getattr(self, "_pending_browser_preview_key", None) == key
            if pending_browser:
                self._pending_browser_preview_key = None
            if getattr(self, "_closing", False) or rid != getattr(self, "_book_preview_req_id", 0):
                return
            if err is not None:
                logger.warning("Ошибка асинхронной загрузки превью книги: %s", err)
                if pending_browser:
                    show_themed_message(self, tr("common.error"), tr("preview.err_browser", e=err), "error")
                return
            self._book_preview_cache = (key, book_preview)
            self.refresh_preview()
            if pending_browser:
                self._write_and_open_browser_preview()

        worker.finished_task.connect(_on_done)
        worker.finished.connect(worker.deleteLater)
        worker.start()
        return worker

    def _get_cached_book_preview(self, selected_data, *, allow_async=False):
        key = self._compute_book_preview_cache_key(selected_data)
        cache = getattr(self, "_book_preview_cache", None)
        if cache is not None and cache[0] == key:
            return cache[1]
        if allow_async:
            self._start_async_book_preview_load(selected_data, key)
            return None
        book_preview = extract_book_preview_data(
            get_book_xml(selected_data),
            meta=selected_data.get("meta"),
            cover_bytes=selected_data.get("cover_bytes"),
            cover_mime=selected_data.get("cover_mime"),
        )
        self._book_preview_cache = (key, book_preview)
        return book_preview

    def _build_full_preview_html(self, for_browser=False):
        st = self._get_css_ui_state()
        font_families = {
            "para": self.resolve_font_family(st["font_para"]),
            "title": self.resolve_font_family(st["font_title"]),
            "author": self.resolve_font_family(st["font_author"]),
            "drop": self.resolve_font_family(st["font_drop"]),
        }
        svg_mode = tr("preview.svg_raster") if self.app_settings.get("rasterize_svg") == "true" else tr("preview.svg_vector")
        mode = getattr(self, "preview_source_mode", "book")
        book_preview = None
        selected_data = self._get_selected_book_data() if mode == "book" else None
        if selected_data:
            book_preview = self._get_cached_book_preview(selected_data, allow_async=(not for_browser))
        else:
            self._book_preview_req_id = getattr(self, "_book_preview_req_id", 0) + 1
            self._book_preview_inflight_key = None

        self._sync_preview_book_combo(mode, selected_data)
        if hasattr(self, "lbl_preview_source"):
            if mode == "book" and book_preview:
                disp_title = book_preview.get("title") or selected_data.get("display_name") or ""
                self.lbl_preview_source.setText(tr("preview.showing_book", title=disp_title))
            elif mode == "book":
                self.lbl_preview_source.setText(tr("preview.no_book_selected"))
            else:
                self.lbl_preview_source.setText(tr("preview.info_bar"))

        vig_enabled = str(self.app_settings.get("vignettes_enabled", "false")).strip().lower() == "true"
        vig_slots = self.app_settings.get("vignettes_slots") if vig_enabled else None
        vig_base = os.path.dirname(os.path.abspath(self._get_vignettes_dir()))
        return render_preview_html(
            st, font_families, svg_mode, self.fonts_dir,
            self.app_name, self.app_version,
            self.p_align_cb.currentText(), self.img_align_cb.currentText(),
            for_browser=for_browser,
            grayscale=(self.app_settings.get("grayscale", "none") == "luma"),
            book_preview=book_preview,
            dropcaps_enable=(str(self.app_settings.get("dropcaps_enable", "true")).lower() == "true"),
            use_web_engine=bool(getattr(self, "preview_is_webengine", False)),
            image_color_profile=self.app_settings.get("image_color_profile", "none"),
            simulate_eink=(str(self.app_settings.get("preview_simulate_eink", "true")).lower() == "true"),
            image_color_profile_custom=self.app_settings.get("image_color_profile_custom"),
            vignettes_enabled=vig_enabled,
            vignettes_slots=vig_slots,
            vignettes_base_dir=vig_base,
        )

    def refresh_preview(self, force: bool = False):
        if getattr(self, "_closing", False) or not hasattr(self, 'preview_browser'):
            return
        if not force and hasattr(self, "pages") and self.pages.currentIndex() != PAGE_STYLES_INDEX:
            self._preview_dirty = True
            return
        self._preview_dirty = False
        try:
            html = self._build_full_preview_html(for_browser=False)
            if hasattr(self.preview_browser, "set_preview_html"):
                self.preview_browser.set_preview_html(html, self.base_dir)
            else:
                self.preview_browser.setHtml(html)
        except Exception as e:
            logger.warning("Ошибка превью: %s", e)

    def _write_and_open_browser_preview(self):
        preview_html_path = os.path.join(os.path.dirname(self.css_path), "preview.html")
        try:
            html = self._build_full_preview_html(for_browser=True)
            atomic_write_text(preview_html_path, html)
            QDesktopServices.openUrl(QUrl.fromLocalFile(os.path.abspath(preview_html_path)))
        except Exception as e:
            show_themed_message(self, tr("common.error"), tr("preview.err_browser", e=e), "error")

    def open_in_browser(self):
        self.save_visual_css(show_alert=False)
        mode = getattr(self, "preview_source_mode", "book")
        selected_data = self._get_selected_book_data() if mode == "book" else None
        if selected_data is not None:
            key = self._compute_book_preview_cache_key(selected_data)
            cache = getattr(self, "_book_preview_cache", None)
            if cache is None or cache[0] != key:
                self._pending_browser_preview_key = key
                self._start_async_book_preview_load(selected_data, key)
                return
        self._write_and_open_browser_preview()

    def _get_css_ui_state(self):
        return {
            "font_para": self._get_combo_data(self.font_para_cb, "__none__"),
            "font_drop": self._get_combo_data(self.font_drop_cb, "__none__"),
            "font_title": self._get_combo_data(self.font_title_cb, "__none__"),
            "font_author": self._get_combo_data(self.font_author_cb, "__none__"),
            "base_font_size": self._get_combo_data(self.base_font_size_cb, "default"),
            "pdf_frame": self._get_combo_data(self.pdf_frame_cb, "0"),
            "page_margin_top": self.page_margin_top_cb.currentText() if hasattr(self, "page_margin_top_cb") else "10px",
            "page_margin_bottom": self.page_margin_bottom_cb.currentText() if hasattr(self, "page_margin_bottom_cb") else "5px",
            "page_margin_left": self.page_margin_left_cb.currentText() if hasattr(self, "page_margin_left_cb") else "10px",
            "page_margin_right": self.page_margin_right_cb.currentText() if hasattr(self, "page_margin_right_cb") else "10px",
            "h1_sz": self.h1_sz_cb.currentText(),
            "h1_cl": self.h1_cl_cb.get(),
            "h1_al": self._get_combo_data(self.h1_al_cb, "center"),
            "auth_sz": self.auth_sz_cb.currentText(),
            "auth_cl": self.auth_cl_cb.get(),
            "auth_al": self._get_combo_data(self.auth_al_cb, "center"),
            "auth_style": self._get_combo_data(self.auth_style_cb, "italic"),
            "h2_sz": self.header_vars["h2"]["size"].currentText(),
            "h2_cl": self.header_vars["h2"]["color"].get(),
            "h2_al": self._get_combo_data(self.header_vars["h2"]["align"], "center"),
            "h3_sz": self.header_vars["h3"]["size"].currentText(),
            "h3_cl": self.header_vars["h3"]["color"].get(),
            "h3_al": self._get_combo_data(self.header_vars["h3"]["align"], "center"),
            "h4_sz": self.header_vars["h4"]["size"].currentText(),
            "h4_cl": self.header_vars["h4"]["color"].get(),
            "h4_al": self._get_combo_data(self.header_vars["h4"]["align"], "center"),
            "h5_sz": self.header_vars["h5"]["size"].currentText(),
            "h5_cl": self.header_vars["h5"]["color"].get(),
            "h5_al": self._get_combo_data(self.header_vars["h5"]["align"], "center"),
            "p_align": self._get_combo_data(self.p_align_cb, "justify"),
            "text_indent": self.text_indent_cb.currentText(),
            "sub_align": self._get_combo_data(self.sub_align_cb, "center"),
            "p_margin_top": self.p_margin_top_cb.currentText() if hasattr(self, "p_margin_top_cb") else "0pt",
            "p_margin_bottom": self.p_margin_bottom_cb.currentText() if hasattr(self, "p_margin_bottom_cb") else "0pt",
            "p_margin_left": self.p_margin_left_cb.currentText() if hasattr(self, "p_margin_left_cb") else "0pt",
            "p_margin_right": self.p_margin_right_cb.currentText() if hasattr(self, "p_margin_right_cb") else "0pt",
            "drop_color": self.drop_color_cb.get(),
            "drop_size": self.drop_size_cb.currentText(),
            "anno_size": self.anno_size_cb.currentText(),
            "anno_color": self.anno_color_cb.get(),
            "anno_align": self._get_combo_data(self.anno_align_cb, "justify"),
            "anno_style": self._get_combo_data(self.anno_style_cb, "normal"),
            "epi_size": self.epi_size_cb.currentText(),
            "epi_color": self.epi_color_cb.get(),
            "epi_align": self._get_combo_data(self.epi_align_cb, "right"),
            "epi_style": self._get_combo_data(self.epi_style_cb, "italic"),
            "poem_size": self.poem_size_cb.currentText(),
            "poem_color": self.poem_color_cb.get(),
            "poem_align": self._get_combo_data(self.poem_align_cb, "left"),
            "poem_style": self._get_combo_data(self.poem_style_cb, "italic"),
            "note_size": self.note_size_cb.currentText(),
            "note_color": self.note_color_cb.get(),
            "note_bg": self._get_combo_data(self.note_bg_cb, "#e6e6fa"),
            "note_border": self._get_combo_data(self.note_border_cb, "1px #505050 solid"),
            "note_style": self._get_combo_data(self.note_style_cb, "italic"),
            "img_align": self._get_combo_data(self.img_align_cb, "center"),
            "img_width": self.img_width_cb.currentText(),
            "img_cap_sz": self.img_cap_sz_cb.currentText(),
            "img_cap_cl": self.img_cap_cl_cb.get(),
            "img_cap_st": self._get_combo_data(self.img_cap_st_cb, "italic"),
            "custom_css": self.custom_css_edit.toPlainText() if hasattr(self, "custom_css_edit") else "",
        }

    def _apply_css_ui_state(self, st):
        if not isinstance(st, dict):
            return
        none_font_map = {"Нет": "__none__", "None": "__none__"}
        base_fs_legacy = {"По умолчанию (ридер)": "default", "Default (reader)": "default", "По умолчанию": "default"}
        if "base_font_size" in st and st["base_font_size"] and hasattr(self, "base_font_size_cb"):
            bfs_raw = str(st["base_font_size"]).strip()
            bfs_norm = base_fs_legacy.get(bfs_raw, bfs_raw)
            if bfs_norm and self.base_font_size_cb.findData(bfs_norm) < 0:
                self.base_font_size_cb.addItem(bfs_norm, bfs_norm)
        cb_map = [
            ("font_para", self.font_para_cb, none_font_map), ("font_drop", self.font_drop_cb, none_font_map),
            ("font_title", self.font_title_cb, none_font_map), ("font_author", self.font_author_cb, none_font_map),
            ("base_font_size", self.base_font_size_cb, base_fs_legacy),
            ("pdf_frame", self.pdf_frame_cb, {"0 (Выкл)": "0", "0 (Off)": "0"}),
            ("h1_sz", self.h1_sz_cb, None), ("h1_al", self.h1_al_cb, LEGACY_ALIGN_MAP),
            ("auth_sz", self.auth_sz_cb, None), ("auth_al", self.auth_al_cb, LEGACY_ALIGN_MAP), ("auth_style", self.auth_style_cb, LEGACY_STYLE_MAP),
            ("h2_sz", self.header_vars["h2"]["size"], None), ("h2_al", self.header_vars["h2"]["align"], LEGACY_ALIGN_MAP),
            ("h3_sz", self.header_vars["h3"]["size"], None), ("h3_al", self.header_vars["h3"]["align"], LEGACY_ALIGN_MAP),
            ("h4_sz", self.header_vars["h4"]["size"], None), ("h4_al", self.header_vars["h4"]["align"], LEGACY_ALIGN_MAP),
            ("h5_sz", self.header_vars["h5"]["size"], None), ("h5_al", self.header_vars["h5"]["align"], LEGACY_ALIGN_MAP),
            ("p_align", self.p_align_cb, LEGACY_ALIGN_MAP), ("text_indent", self.text_indent_cb, None), ("sub_align", self.sub_align_cb, LEGACY_ALIGN_MAP),
            ("drop_size", self.drop_size_cb, None),
            ("anno_size", self.anno_size_cb, None), ("anno_align", self.anno_align_cb, LEGACY_ALIGN_MAP), ("anno_style", self.anno_style_cb, LEGACY_STYLE_MAP),
            ("epi_size", self.epi_size_cb, None), ("epi_align", self.epi_align_cb, LEGACY_ALIGN_MAP), ("epi_style", self.epi_style_cb, LEGACY_STYLE_MAP),
            ("poem_size", self.poem_size_cb, None), ("poem_align", self.poem_align_cb, LEGACY_ALIGN_MAP), ("poem_style", self.poem_style_cb, LEGACY_STYLE_MAP),
            ("note_size", self.note_size_cb, None), ("note_bg", self.note_bg_cb, LEGACY_NOTE_BG_MAP),
            ("note_border", self.note_border_cb, LEGACY_NOTE_BORDER_MAP), ("note_style", self.note_style_cb, LEGACY_STYLE_MAP),
            ("img_align", self.img_align_cb, LEGACY_ALIGN_MAP), ("img_width", self.img_width_cb, None),
            ("img_cap_sz", self.img_cap_sz_cb, None), ("img_cap_st", self.img_cap_st_cb, LEGACY_STYLE_MAP),
        ]
        for key, cb, lmap in cb_map:
            if key in st and st[key]:
                self._set_combo_by_data(cb, st[key], lmap)

        cl_map = [
            ("h1_cl", self.h1_cl_cb), ("auth_cl", self.auth_cl_cb),
            ("h2_cl", self.header_vars["h2"]["color"]), ("h3_cl", self.header_vars["h3"]["color"]),
            ("h4_cl", self.header_vars["h4"]["color"]), ("h5_cl", self.header_vars["h5"]["color"]),
            ("drop_color", self.drop_color_cb), ("anno_color", self.anno_color_cb),
            ("epi_color", self.epi_color_cb), ("poem_color", self.poem_color_cb), ("note_color", self.note_color_cb),
            ("img_cap_cl", self.img_cap_cl_cb),
        ]
        for key, picker in cl_map:
            if key in st and st[key]:
                picker.set(str(st[key]))

        margin_edit_map = (
            ("page_margin_top", "page_margin_top_cb"),
            ("page_margin_bottom", "page_margin_bottom_cb"),
            ("page_margin_left", "page_margin_left_cb"),
            ("page_margin_right", "page_margin_right_cb"),
            ("p_margin_top", "p_margin_top_cb"),
            ("p_margin_bottom", "p_margin_bottom_cb"),
            ("p_margin_left", "p_margin_left_cb"),
            ("p_margin_right", "p_margin_right_cb"),
        )
        for key, attr in margin_edit_map:
            cb = getattr(self, attr, None)
            if cb is not None and key in st and st[key] not in (None, ""):
                cb.blockSignals(True)
                try:
                    cb.setCurrentText(str(st[key]))
                finally:
                    cb.blockSignals(False)

        custom_edit = getattr(self, "custom_css_edit", None)
        if custom_edit is not None and "custom_css" in st:
            custom_edit.blockSignals(True)
            try:
                custom_edit.setPlainText(str(st.get("custom_css") or ""))
            finally:
                custom_edit.blockSignals(False)

    def _iter_style_color_pickers(self):
        pickers = []
        for attr in (
            "h1_cl_cb", "auth_cl_cb", "drop_color_cb", "anno_color_cb",
            "epi_color_cb", "poem_color_cb", "note_color_cb", "img_cap_cl_cb",
        ):
            w = getattr(self, attr, None)
            if w is not None:
                pickers.append(w)
        for key in ("h2", "h3", "h4", "h5"):
            hdr = getattr(self, "header_vars", {}).get(key)
            if isinstance(hdr, dict) and hdr.get("color") is not None:
                pickers.append(hdr["color"])
        return pickers

    def sync_style_color_palettes(self):
        """Синхронизирует палитры всех селекторов цвета и фона сносок под выбранный экран ридера."""
        from core.image_optimizer import get_display_color_palette

        profile_id = self.app_settings.get("image_color_profile", "none")
        grayscale = (self.app_settings.get("grayscale", "none") == "luma")
        custom_prof = self.app_settings.get("image_color_profile_custom")
        pal = get_display_color_palette(profile_id, grayscale=grayscale, custom_profile=custom_prof)

        for picker in self._iter_style_color_pickers():
            if hasattr(picker, "set_display_profile"):
                picker.set_display_profile(profile_id, grayscale=grayscale, custom_profile=custom_prof)

        note_bg_cb = getattr(self, "note_bg_cb", None)
        if note_bg_cb is not None and hasattr(self, "_populate_data_combo"):
            cur_bg = self._get_combo_data(note_bg_cb, "#e6e6fa")
            opts = get_note_bg_options(monochrome=bool(pal.get("monochrome_note_bg")))
            opt_vals = [v for _, v in opts]
            if cur_bg and cur_bg not in opt_vals:
                all_map = {v: lbl for lbl, v in get_note_bg_options(monochrome=False)}
                opts = [(all_map.get(cur_bg, cur_bg), cur_bg)] + opts
            note_bg_cb.blockSignals(True)
            try:
                self._populate_data_combo(note_bg_cb, opts, cur_bg)
            finally:
                note_bg_cb.blockSignals(False)

    def load_and_parse_css_to_gui(self):
        self._loading_css = True
        try:
            if isinstance(self.app_settings.get("css_ui_state"), dict):
                self._apply_css_ui_state(self.app_settings["css_ui_state"])
            parsed = parse_css_file_to_state(self.css_path)
            if parsed:
                self._apply_css_ui_state(parsed)
                if hasattr(self, '_get_css_ui_state'):
                    self.app_settings["css_ui_state"] = self._get_css_ui_state()
            self.sync_style_color_palettes()
            if hasattr(self, 'css_preview_text'):
                self.css_preview_text.setPlainText(self.generate_css_content())
        except Exception as e:
            logger.warning("Ошибка при разборе CSS: %s", e)
        finally:
            self._loading_css = False

    def generate_css_content(self):
        return build_css_content(self._get_css_ui_state(), self.fonts_dir)

    def reset_visual_css(self, show_alert=False):
        """Сбрасывает ebook_styles.css к первоначальному виду, перезаписывает на диске и подгружает в интерфейс."""
        try:
            if (
                self.bundled_css_path
                and os.path.abspath(self.bundled_css_path) != os.path.abspath(self.css_path)
                and os.path.isfile(self.bundled_css_path)
            ):
                with open(self.bundled_css_path, encoding='utf-8') as src:
                    default_css = src.read()
            else:
                default_css = build_css_content(get_default_css_ui_state(), self.fonts_dir)

            atomic_write_text(self.css_path, default_css)

            from core.vignettes import VIGNETTE_PACK_NONE, get_pack_slot_mapping

            self.app_settings["css_ui_state"] = get_default_css_ui_state()
            self.app_settings["vignettes_enabled"] = "false"
            self.app_settings["vignettes_pack"] = VIGNETTE_PACK_NONE
            self.app_settings["vignettes_slots"] = get_pack_slot_mapping(VIGNETTE_PACK_NONE)
            self.load_and_parse_css_to_gui()
            self.sync_vignettes_ui_from_settings()
            self.save_app_settings()
            self.update_fbc_config_file()
            self.refresh_preview()
            logger.info("Стили CSS сброшены к первоначальному виду: %s", self.css_path)
            if show_alert:
                self._notify_preview_info(tr("common.success"), tr("styles.msg_reset", path=self.css_path))
            return True
        except Exception as e:
            logger.error("Ошибка сброса CSS: %s", e)
            show_themed_message(self, tr("common.error"), tr("styles.err_reset", e=e), "error")
            return False

    def save_visual_css(self, show_alert=False):
        timer = getattr(self, '_custom_css_save_timer', None)
        if timer is not None:
            try:
                if timer.isActive():
                    timer.stop()
            except RuntimeError:
                pass
        try:
            css_content = self.generate_css_content()
            atomic_write_text(self.css_path, css_content)
            if hasattr(self, '_get_css_ui_state'):
                self.app_settings["css_ui_state"] = self._get_css_ui_state()
                self.save_app_settings()
            if hasattr(self, 'css_preview_text'):
                self.css_preview_text.setPlainText(css_content)
            if show_alert:
                self._notify_preview_info(tr("common.success"), tr("styles.msg_saved", path=self.css_path))
            return True
        except Exception as e:
            show_themed_message(self, tr("common.error"), tr("styles.err_save", e=e), "error")
            return False

    def _get_title_style_params(self):
        return {
            "h1_sz": self.h1_sz_cb.currentText(),
            "h1_cl": self.h1_cl_cb.get(),
            "h1_al": self._get_combo_data(self.h1_al_cb, "center"),
            "auth_sz": self.auth_sz_cb.currentText(),
            "auth_cl": self.auth_cl_cb.get(),
            "auth_al": self._get_combo_data(self.auth_al_cb, "center"),
            "auth_style": self._get_combo_data(self.auth_style_cb, "italic"),
        }
