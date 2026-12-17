"""Миксин оболочки главного окна: темы, язык, меню, шапка, страницы, тосты и drag-and-drop."""

from __future__ import annotations

import os
import sys
import webbrowser

from PyQt6.QtCore import QEvent, Qt, QTimer
from PyQt6.QtGui import QActionGroup, QDragEnterEvent, QDropEvent, QKeySequence
from PyQt6.QtWidgets import (
    QApplication,
    QFrame,
    QHBoxLayout,
    QLabel,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from core.config import UI_MODE_BASIC, UI_MODE_STUDIO, is_basic_ui_mode, normalize_ui_mode
from core.css_preview import VALID_FONT_EXTENSIONS
from core.fb2.xml_io import SUPPORTED_BOOK_EXTENSIONS
from core.i18n import LOCALE, get_theme_choices, tr
from core.logger import get_logger
from core.updater import is_safe_http_url
from core.version import __author__, __email__, __url__
from core.web_article import extract_url_from_drop_file
from ui.app_runtime import THIRD_PARTY_NAME, THIRD_PARTY_URL, THIRD_PARTY_VERSION, get_user_guide_url
from ui.dialogs import show_themed_message
from ui.pages import (
    PAGE_ABOUT_INDEX,
    PAGE_CONVERTER_INDEX,
    PAGE_LIBRARY_INDEX,
    PAGE_READER_INDEX,
    PAGE_SETTINGS_INDEX,
    PAGE_STYLES_INDEX,
)
from ui.pages.about_page import build_about_page
from ui.pages.converter_page import build_converter_page
from ui.pages.css_page import build_visual_css_page
from ui.pages.library_page import build_library_page
from ui.pages.reader_page import build_reader_page
from ui.pages.settings import build_settings_page
from ui.state_snapshot import capture_ui_state, restore_converter_scroll, restore_ui_state
from ui.theme import (
    LEGACY_THEME_MAP,
    AboutIconButton,
    NavTabButton,
    ThemeToggleWidget,
    ToastNotification,
    build_qpalette_from_qss,
    build_theme_qss,
    parse_theme_tokens_from_qss,
    refresh_widget_halos,
    resolve_theme_family_and_mode,
    start_window_crossfade,
)

logger = get_logger("app")


def _resolve_show_themed_message():
    """Возвращает show_themed_message с учётом возможного monkeypatch на модуле fbc_gui."""
    facade = sys.modules.get("fbc_gui")
    if facade is not None:
        fn = getattr(facade, "show_themed_message", None)
        if callable(fn):
            return fn
    return show_themed_message


class MainWindowShellMixin:
    """Миксин UI-оболочки MainWindow: темы, язык, меню, шапка, страницы, тосты и drag-and-drop."""

    def _on_system_appearance_changed(self, *args):
        if getattr(self, "_applying_theme", False):
            return
        self.apply_theme(self.app_settings.get("theme", "Modern"), save=False)

    def changeEvent(self, event):
        super().changeEvent(event)
        if event.type() in (QEvent.Type.PaletteChange, QEvent.Type.ApplicationPaletteChange):
            if not getattr(self, "_applying_theme", False):
                self.apply_theme(self.app_settings.get("theme", "Modern"), save=False)

    def on_header_day_night_toggled(self, mode):
        """Переключение режима оформления (auto / light / dark) из верхнего переключателя."""
        m = str(mode).lower()
        self.app_settings["theme_mode"] = m if m in ("auto", "light", "dark") else "auto"
        valid_families = {val for _, val in get_theme_choices()}
        family = self.app_settings.get("theme_family", "Modern")
        if family not in valid_families:
            family = "Modern"
        self.app_settings["theme_family"] = family
        self.app_settings["theme"] = family
        self.apply_theme(family, save=True, animate=True)

    def apply_theme(self, theme_choice, save=True, animate=False):
        if getattr(self, "_applying_theme", False):
            return
        self._applying_theme = True
        try:
            mapped_choice = LEGACY_THEME_MAP.get(theme_choice, theme_choice)
            if mapped_choice in ("Auto", "Авто"):
                self.app_settings["theme_mode"] = "auto"
                mapped_choice = self.app_settings.get("theme_family", "Modern")

            valid_keys = {val for _, val in get_theme_choices()}
            if mapped_choice not in valid_keys:
                mapped_choice = "Modern"

            self.app_settings["theme"] = mapped_choice
            self.app_settings["theme_family"] = mapped_choice
            family = mapped_choice

            mode_setting = str(self.app_settings.get("theme_mode", "auto")).lower()
            if mode_setting not in ("auto", "light", "dark"):
                mode_setting = "auto"
                self.app_settings["theme_mode"] = "auto"

            if save:
                self.save_app_settings()

            if hasattr(self, "theme_selector") and self.theme_selector.get() != mapped_choice:
                self.theme_selector.set(mapped_choice)

            eff_family, eff_mode = resolve_theme_family_and_mode(
                mapped_choice,
                family,
                mode_setting,
            )

            if hasattr(self, "theme_toggle"):
                self.theme_toggle.set_mode(mode_setting)

            qss = build_theme_qss(mapped_choice, eff_family, mode_setting)
            qss_unchanged = (
                qss == getattr(self, "_current_qss", None)
                and eff_mode == getattr(self, "_current_eff_mode", None)
            )
            if not qss_unchanged:
                pal = build_qpalette_from_qss(qss, eff_mode)

                if animate and self.isVisible():
                    start_window_crossfade(self)

                app_inst = QApplication.instance()
                if app_inst:
                    app_inst.setPalette(pal)
                    app_inst.setStyleSheet(qss)
                self.setPalette(pal)
                self.setStyleSheet(qss)
                self._current_qss = qss
                self._current_eff_mode = eff_mode
                self._current_theme_tokens = parse_theme_tokens_from_qss(qss, eff_mode)
                refresh_widget_halos(self, qss, eff_mode)
                if hasattr(self, "_refresh_reader_highlights_everywhere"):
                    self._refresh_reader_highlights_everywhere()
                if hasattr(self, "_refresh_reader_folder_tree_icons"):
                    self._refresh_reader_folder_tree_icons()
                cur_lib_book = getattr(self, "_lib_current_book", None)
                if cur_lib_book is not None and hasattr(self, "_render_book_details_html"):
                    self._render_book_details_html(
                        cur_lib_book,
                        details=getattr(self, "_lib_current_book_details", None),
                    )
        finally:
            self._applying_theme = False

    def _refresh_halos(self):
        refresh_widget_halos(
            self,
            getattr(self, "_current_qss", ""),
            getattr(self, "_current_eff_mode", "dark"),
        )

    def setup_menubar(self):
        menubar = self.menuBar()
        menubar.clear()
        file_menu = menubar.addMenu(tr("menu.file"))
        act_add_url = file_menu.addAction(tr("menu.add_url"))
        act_add_url.setShortcut(QKeySequence("Ctrl+Shift+U"))
        act_add_url.triggered.connect(lambda: self.open_web_article_dialog())

        edit_menu = menubar.addMenu(tr("menu.edit"))
        if hasattr(self, "undo_stack"):
            act_undo = self.undo_stack.createUndoAction(self, tr("menu.undo"))
            act_undo.setShortcuts(QKeySequence.StandardKey.Undo)
            edit_menu.addAction(act_undo)
            act_redo = self.undo_stack.createRedoAction(self, tr("menu.redo"))
            act_redo.setShortcuts(QKeySequence.StandardKey.Redo)
            edit_menu.addAction(act_redo)

        view_menu = menubar.addMenu(tr("menu.view"))
        mode_group = QActionGroup(self)
        mode_group.setExclusive(True)
        cur_mode = normalize_ui_mode(getattr(self, "app_settings", {}).get("ui_mode", UI_MODE_STUDIO))
        self._act_ui_mode_basic = view_menu.addAction(tr("menu.ui_mode_basic"))
        self._act_ui_mode_basic.setCheckable(True)
        self._act_ui_mode_basic.setChecked(cur_mode == UI_MODE_BASIC)
        self._act_ui_mode_basic.triggered.connect(
            lambda checked=False: self.apply_ui_mode(UI_MODE_BASIC, save=True, notify_watch=True)
        )
        mode_group.addAction(self._act_ui_mode_basic)

        self._act_ui_mode_studio = view_menu.addAction(tr("menu.ui_mode_studio"))
        self._act_ui_mode_studio.setCheckable(True)
        self._act_ui_mode_studio.setChecked(cur_mode == UI_MODE_STUDIO)
        self._act_ui_mode_studio.triggered.connect(
            lambda checked=False: self.apply_ui_mode(UI_MODE_STUDIO, save=True, notify_watch=False)
        )
        mode_group.addAction(self._act_ui_mode_studio)

        help_menu = menubar.addMenu(tr("menu.help"))
        act_docs = help_menu.addAction(tr("menu.user_guide"))
        act_docs.setShortcut(QKeySequence.StandardKey.HelpContents)
        act_docs.triggered.connect(self.open_user_guide)
        act_wizard = help_menu.addAction(tr("menu.setup_wizard"))
        act_wizard.triggered.connect(lambda: self.open_first_run_wizard(is_first_run=False))
        help_menu.addSeparator()
        act_check_updates = help_menu.addAction(tr("menu.check_updates"))
        act_check_updates.triggered.connect(lambda: self.check_for_updates(manual=True))
        help_menu.addSeparator()
        act_about = help_menu.addAction(tr("menu.about", app=self.app_name))
        act_about.triggered.connect(lambda: self.switch_page(PAGE_ABOUT_INDEX))

    def apply_ui_mode(self, mode, *, save=True, notify_watch=False):
        """Мгновенно и неразрушительно переключает режим интерфейса («Базовый» / «Студия»)."""
        prev_mode = normalize_ui_mode(self.app_settings.get("ui_mode", UI_MODE_STUDIO))
        target_mode = normalize_ui_mode(mode)
        self.app_settings["ui_mode"] = target_mode
        if save and hasattr(self, "save_app_settings"):
            self.save_app_settings()

        basic = is_basic_ui_mode(self.app_settings)

        sel = getattr(self, "ui_mode_selector", None)
        if sel is not None and sel.get() != target_mode:
            sel.set(target_mode)

        for act, is_target in (
            (getattr(self, "_act_ui_mode_basic", None), target_mode == UI_MODE_BASIC),
            (getattr(self, "_act_ui_mode_studio", None), target_mode == UI_MODE_STUDIO),
        ):
            if act is not None:
                act.blockSignals(True)
                act.setChecked(is_target)
                act.blockSignals(False)

        btn_lan = getattr(self, "btn_lan_server", None)
        if btn_lan is not None:
            btn_lan.setVisible(not basic)

        css_code = getattr(self, "css_code_card", None)
        if css_code is not None:
            css_code.setVisible(not basic)

        if hasattr(self, "_update_selection_action_bar") and hasattr(self, "_get_active_visible_rows"):
            self._update_selection_action_bar(self._get_active_visible_rows())

        if hasattr(self, "refresh_settings_visibility"):
            self.refresh_settings_visibility()

        if hasattr(self, "refresh_tray_menu"):
            self.refresh_tray_menu()

        if notify_watch and basic and prev_mode != UI_MODE_BASIC:
            watch_rules = self.app_settings.get("watch_folders") or []
            if any(isinstance(r, dict) and r.get("enabled") for r in watch_rules):
                self.show_toast(tr("settings.toast_basic_watch_active"), kind="info", timeout_ms=7000)

    def open_user_guide(self):
        url = get_user_guide_url(LOCALE.lang_code)
        if is_safe_http_url(url, allow_relative=False, require_https=True):
            webbrowser.open(url)

    def apply_language(self, lang_code, save=True):
        if getattr(self, "_applying_language", False):
            return
        if self._has_blocking_workers():
            logger.warning("Смена языка отклонена: активны фоновые задачи")
            if hasattr(self, "lang_selector"):
                try:
                    self.lang_selector.set(LOCALE.lang_code)
                except RuntimeError:
                    pass
            _resolve_show_themed_message()(
                self, tr("common.warning"), tr("common.busy_workers_warning"), "warning"
            )
            return
        self._applying_language = True
        try:
            LOCALE.set_language(lang_code)
            self.app_settings["language"] = LOCALE.lang_code
            if save:
                self.save_app_settings()

            snap = capture_ui_state(self)
            self._save_ui_layout_state()
            self.setWindowTitle(f"{self.app_name} v{self.app_version}")
            self.setup_menubar()
            self.create_widgets()
            self._update_undo_redo_ui()
            restore_ui_state(self, snap)
            self._repopulate_table_from_files_data(
                snap.converter_selected_id,
                checked_ids=snap.converter_checked_ids,
            )
            restore_converter_scroll(self, snap)
            self.load_and_parse_css_to_gui()
            self.apply_theme(self.app_settings.get("theme", "Modern"), save=False)
            self.switch_page(snap.active_page)
            self.refresh_preview()
            if hasattr(self, "refresh_tray_menu"):
                self.refresh_tray_menu()
        finally:
            self._applying_language = False

    def _show_startup_migration_toast(self):
        report = getattr(self, "_startup_migration_report", None)
        if getattr(self, "_closing", False) or report is None or not report.has_user_visible_changes():
            return
        self.show_toast(
            report.format_summary(tr),
            kind="info",
            timeout_ms=9000,
            action_text=tr("migration.btn_details"),
            action_callback=self._show_migration_report_dialog,
        )

    def _show_migration_report_dialog(self):
        report = getattr(self, "_startup_migration_report", None)
        if report is None:
            return
        _resolve_show_themed_message()(
            self, tr("migration.details_title"), report.format_details(tr), "info"
        )

    def show_toast(self, text, kind="success", timeout_ms=4500, action_text=None, action_callback=None):
        """Показывает неблокирующее уведомление в правом нижнем углу окна."""
        if getattr(self, "_closing", False):
            return
        parent = self.centralWidget() or self
        toast = getattr(self, "_toast_widget", None)
        if toast is None or toast.parentWidget() is not parent:
            toast = ToastNotification(parent)
            self._toast_widget = toast
        toast.show_message(
            text,
            kind=kind,
            timeout_ms=timeout_ms,
            action_text=action_text,
            action_callback=action_callback,
        )

    def _build_drop_overlay(self, central):
        overlay = QFrame(central)
        overlay.setObjectName("DropOverlay")
        overlay.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        overlay.setVisible(False)
        ov_lay = QVBoxLayout(overlay)
        ov_lay.setAlignment(Qt.AlignmentFlag.AlignCenter)

        card = QFrame(overlay)
        card.setObjectName("DropOverlayCard")
        card_lay = QVBoxLayout(card)
        card_lay.setContentsMargins(28, 22, 28, 22)
        card_lay.setSpacing(6)
        card_lay.setAlignment(Qt.AlignmentFlag.AlignCenter)

        self._drop_overlay_title = QLabel(tr("converter.drop_books_title"), card)
        self._drop_overlay_title.setObjectName("DropOverlayTitle")
        self._drop_overlay_title.setAlignment(Qt.AlignmentFlag.AlignCenter)
        card_lay.addWidget(self._drop_overlay_title)

        self._drop_overlay_desc = QLabel(tr("converter.drop_books_desc"), card)
        self._drop_overlay_desc.setObjectName("DropOverlayDesc")
        self._drop_overlay_desc.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._drop_overlay_desc.setWordWrap(True)
        card_lay.addWidget(self._drop_overlay_desc)

        ov_lay.addWidget(card)
        self._drop_overlay = overlay
        return overlay

    def _show_drop_overlay(self, has_books: bool, has_fonts: bool, has_url: bool = False):
        overlay = getattr(self, "_drop_overlay", None)
        central = self.centralWidget()
        if overlay is None or central is None:
            return
        if has_fonts and has_books:
            title_key, desc_key = "converter.drop_mixed_title", "converter.drop_mixed_desc"
        elif has_fonts:
            title_key, desc_key = "converter.drop_fonts_title", "converter.drop_fonts_desc"
        elif has_url and not has_books and not has_fonts:
            title_key, desc_key = "converter.drop_url_title", "converter.drop_url_desc"
        else:
            title_key, desc_key = "converter.drop_books_title", "converter.drop_books_desc"
        self._drop_overlay_title.setText(tr(title_key))
        self._drop_overlay_desc.setText(tr(desc_key))
        overlay.setGeometry(central.rect())
        overlay.show()
        overlay.raise_()

    def _hide_drop_overlay(self):
        overlay = getattr(self, "_drop_overlay", None)
        if overlay is not None:
            overlay.hide()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        central = self.centralWidget()
        overlay = getattr(self, "_drop_overlay", None)
        if overlay is not None and central is not None:
            overlay.setGeometry(central.rect())
        toast = getattr(self, "_toast_widget", None)
        if toast is not None and toast.isVisible():
            toast.reposition()

    def dragEnterEvent(self, event: QDragEnterEvent):
        if event.mimeData().hasUrls():
            has_books = False
            has_fonts = False
            has_url = False
            for url in event.mimeData().urls():
                p = url.toLocalFile()
                if not p:
                    if url.scheme().lower() in ("http", "https"):
                        has_url = True
                    continue
                low = p.lower()
                if os.path.isfile(p) and low.endswith((".webloc", ".url")):
                    has_url = True
                elif os.path.isfile(p) and low.endswith(VALID_FONT_EXTENSIONS):
                    has_fonts = True
                elif os.path.isdir(p) or low.endswith(SUPPORTED_BOOK_EXTENSIONS):
                    has_books = True
            if has_books or has_fonts or has_url:
                self._show_drop_overlay(has_books, has_fonts, has_url=has_url)
                event.acceptProposedAction()
                return

    def dragLeaveEvent(self, event):
        self._hide_drop_overlay()
        super().dragLeaveEvent(event)

    def dropEvent(self, event: QDropEvent):
        self._hide_drop_overlay()
        dropped_urls: list[str] = []
        paths = []
        for u in event.mimeData().urls():
            p = u.toLocalFile()
            if not p:
                if u.scheme().lower() in ("http", "https"):
                    s = u.toString().strip()
                    if s and s not in dropped_urls:
                        dropped_urls.append(s)
                continue
            if os.path.isfile(p) and p.lower().endswith((".webloc", ".url")):
                extracted = extract_url_from_drop_file(p)
                if extracted and extracted not in dropped_urls:
                    dropped_urls.append(extracted)
                continue
            paths.append(p)
        font_paths = [p for p in paths if os.path.isfile(p) and p.lower().endswith(VALID_FONT_EXTENSIONS)]
        book_paths = [p for p in paths if p not in font_paths]
        if font_paths:
            self._install_font_files(font_paths)
        if book_paths:
            self.process_files(book_paths)
        if len(dropped_urls) == 1:
            QTimer.singleShot(0, lambda u=dropped_urls[0]: self.open_web_article_dialog(initial_url=u))
        elif len(dropped_urls) > 1:
            QTimer.singleShot(0, lambda us=list(dropped_urls): self.open_web_article_dialog(initial_urls=us))

    def create_widgets(self):
        self._detach_preview_native_view()
        self._toast_widget = None
        self._drop_overlay = None
        central = QWidget()
        central.setObjectName("MainContainer")
        central.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setCentralWidget(central)
        root_layout = QVBoxLayout(central)
        root_layout.setContentsMargins(28, 22, 28, 22)
        root_layout.setSpacing(18)

        header_layout = QHBoxLayout()
        header_layout.setContentsMargins(0, 0, 0, 0)
        header_layout.setSpacing(12)

        self.lbl_app_title = QLabel(self.app_name)
        self.lbl_app_title.setObjectName("AppTitle")
        header_layout.addWidget(self.lbl_app_title, 0, Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)

        header_layout.addStretch(1)

        self.theme_toggle = ThemeToggleWidget(callback=self.on_header_day_night_toggled)
        header_layout.addWidget(self.theme_toggle, 0, Qt.AlignmentFlag.AlignCenter | Qt.AlignmentFlag.AlignVCenter)

        header_layout.addStretch(1)

        nav_frame = QFrame()
        nav_frame.setObjectName("NavContainer")
        nav_layout = QHBoxLayout(nav_frame)
        nav_layout.setContentsMargins(3, 3, 3, 3)
        nav_layout.setSpacing(2)

        nav_items = [
            (tr("nav.library"), PAGE_LIBRARY_INDEX),
            (tr("nav.reader"), PAGE_READER_INDEX),
            (tr("nav.converter"), PAGE_CONVERTER_INDEX),
            (tr("nav.styles"), PAGE_STYLES_INDEX),
            (tr("nav.settings"), PAGE_SETTINGS_INDEX),
        ]
        self.nav_buttons = {}
        for text, idx in nav_items:
            btn = NavTabButton(text)
            btn.setProperty("nav", True)
            btn.setProperty("active", idx == PAGE_CONVERTER_INDEX)
            btn.setObjectName("NavPillActive" if idx == PAGE_CONVERTER_INDEX else "NavPill")
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            nav_layout.addWidget(btn, 0, Qt.AlignmentFlag.AlignVCenter)
            self.nav_buttons[idx] = btn
            btn.clicked.connect(lambda checked=False, i=idx: self.switch_page(i))

        header_layout.addWidget(nav_frame, 0, Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)

        self.btn_about_icon = AboutIconButton()
        self.btn_about_icon.setToolTip(tr("nav.about"))
        self.btn_about_icon.setAccessibleName(tr("nav.about"))
        self.btn_about_icon.clicked.connect(lambda checked=False: self.switch_page(PAGE_ABOUT_INDEX))
        self.nav_buttons[PAGE_ABOUT_INDEX] = self.btn_about_icon
        header_layout.addWidget(self.btn_about_icon, 0, Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)

        root_layout.addLayout(header_layout)

        self.pages = QStackedWidget()
        root_layout.addWidget(self.pages, 1)

        self.page_converter = QWidget()
        build_converter_page(self, self.page_converter)
        self.pages.addWidget(self.page_converter)

        self.page_css = QWidget()
        build_visual_css_page(self, self.page_css)
        self.pages.addWidget(self.page_css)

        self.page_settings = QWidget()
        build_settings_page(self, self.page_settings)
        self.pages.addWidget(self.page_settings)

        self.page_about = QWidget()
        build_about_page(
            self,
            self.page_about,
            self.app_name,
            self.app_version,
            __author__,
            __email__,
            __url__,
            THIRD_PARTY_NAME,
            getattr(self, "fbc_version", THIRD_PARTY_VERSION) or THIRD_PARTY_VERSION,
            THIRD_PARTY_URL,
            build_number=self.build_number,
        )
        self.pages.addWidget(self.page_about)

        self.page_library = QWidget()
        build_library_page(self, self.page_library)
        self.pages.addWidget(self.page_library)

        self.page_reader = QWidget()
        build_reader_page(self, self.page_reader)
        self.pages.addWidget(self.page_reader)

        self._build_drop_overlay(central)
        self._update_library_nav_visibility()
        self._update_reader_nav_visibility()
        self.update_convert_button_text()
        self.update_header_status()
        self._restore_widgets_layout_state()
        self.apply_ui_mode(self.app_settings.get("ui_mode", UI_MODE_STUDIO), save=False)

    def _update_converter_nav_badge(self):
        cnt = len(getattr(self, "files_data", None) or {})
        btn = getattr(self, "nav_buttons", {}).get(PAGE_CONVERTER_INDEX)
        if btn is not None:
            btn.setText(tr("nav.converter"))
            if hasattr(btn, "set_badge_count"):
                btn.set_badge_count(cnt)
        if cnt != getattr(self, "_last_emitted_queue_count", None):
            self._last_emitted_queue_count = cnt
            self.queue_changed.emit(cnt)

    def update_header_status(self):
        self._update_converter_nav_badge()
        lbl = getattr(self, "lbl_banner_profile_info", None)
        if lbl is None:
            return
        preset_name = (self.app_settings.get("active_user_preset") or "").strip() or tr("settings.preset_option_none")
        prof_key = str(self.app_settings.get("device_profile", "custom") or "custom").strip().lower()
        prof_i18n_key = f"settings.opt_profile_{prof_key}"
        device_label = tr(prof_i18n_key)
        if device_label == prof_i18n_key:
            device_label = tr("settings.opt_profile_custom")
        info_txt = tr("converter.banner_profile_info", preset=preset_name, device=device_label)
        if hasattr(lbl, "set_profile_lines"):
            if "•" in info_txt:
                p1, p2 = (part.strip() for part in info_txt.split("•", 1))
            else:
                p1, p2 = info_txt, ""
            lbl.set_profile_lines(info_txt, p1, p2)
        else:
            lbl.setText(info_txt)
            lbl.setToolTip(info_txt)
        if hasattr(self, "_sync_quick_preset_combos"):
            self._sync_quick_preset_combos(selected_name=self.app_settings.get("active_user_preset", ""))
        if hasattr(self, "_update_device_mismatch_banners"):
            self._update_device_mismatch_banners()

    def switch_page(self, idx):
        for i, btn in self.nav_buttons.items():
            is_active = i == idx
            btn.setProperty("active", is_active)
            btn.setObjectName("NavPillActive" if is_active else "NavPill")
            btn.style().unpolish(btn)
            btn.style().polish(btn)
            btn.update()
        self.pages.setCurrentIndex(idx)
        if idx == PAGE_STYLES_INDEX:
            if getattr(self, "_preview_dirty", False):
                self.refresh_preview(force=True)
        elif idx == PAGE_LIBRARY_INDEX:
            self.on_library_page_opened()
        elif idx == PAGE_READER_INDEX:
            self.on_reader_page_opened()

    def _populate_data_combo(self, cb, options, default_val=None):
        cb.clear()
        for label, val in options:
            cb.addItem(label, val)
        if default_val is not None:
            idx = cb.findData(default_val)
            if idx >= 0:
                cb.setCurrentIndex(idx)

    def _set_combo_by_data(self, cb, val, legacy_map=None):
        if not val:
            return
        s_val = str(val).strip()
        if legacy_map and s_val in legacy_map:
            s_val = legacy_map[s_val]
        idx = cb.findData(s_val)
        if idx >= 0:
            cb.setCurrentIndex(idx)
        else:
            cb.setCurrentText(s_val)

    def _get_combo_data(self, cb, default=""):
        data = cb.currentData()
        return data if data is not None else (cb.currentText() or default)
