"""Правая панель живого предпросмотра книги (встраивается в Split View вкладки «Стили»)."""

from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import QHBoxLayout, QLabel, QPushButton, QVBoxLayout, QWidget

from core.i18n import tr
from ui.native_webview import create_preview_widget
from ui.svg_icons import SvgIconButton
from ui.theme import FormatComboBox, PillSelector, create_section_card


def build_preview_pane(win, parent=None) -> QWidget:
    """Строит компактную панель живого предпросмотра для Split View (с кнопкой «На весь экран»)."""
    pane = QWidget(parent)
    pane.setMinimumWidth(360)
    layout = QVBoxLayout(pane)
    layout.setContentsMargins(6, 0, 0, 0)
    layout.setSpacing(10)

    top_bar = QHBoxLayout()
    top_bar.setContentsMargins(0, 0, 0, 0)
    top_bar.setSpacing(6)

    win.preview_mode_selector = PillSelector(
        [
            (tr("preview.mode_book_short"), "book"),
            (tr("preview.mode_sample_short"), "sample"),
        ],
        default=getattr(win, "preview_source_mode", "book"),
        callback=win.on_preview_mode_changed,
        segmented=True,
    )
    top_bar.addWidget(win.preview_mode_selector)

    win.preview_book_combo = FormatComboBox()
    win.preview_book_combo.setMinimumWidth(140)
    win.preview_book_combo.setMaximumWidth(240)
    win.preview_book_combo.setToolTip(tr("preview.book_selector_tip"))
    win.preview_book_combo.setVisible(False)
    win.preview_book_combo.activated.connect(win.on_preview_book_selected)
    top_bar.addWidget(win.preview_book_combo)

    win.btn_preview_simulate_eink = QPushButton(tr("preview.btn_eink_short"))
    win.btn_preview_simulate_eink.setCheckable(True)
    win.btn_preview_simulate_eink.setProperty("pill", True)
    win.btn_preview_simulate_eink.setCursor(Qt.CursorShape.PointingHandCursor)
    win.btn_preview_simulate_eink.setToolTip(tr("preview.tooltip_simulate_eink"))
    win.btn_preview_simulate_eink.setChecked(
        str(win.app_settings.get("preview_simulate_eink", "true")).lower() == "true"
    )
    win.btn_preview_simulate_eink.toggled.connect(win.on_preview_simulate_eink_toggled)
    top_bar.addWidget(win.btn_preview_simulate_eink)

    top_bar.addStretch(1)

    win.btn_preview_refresh = SvgIconButton("refresh", icon_size=14)
    win.btn_preview_refresh.setObjectName("SecondaryButton")
    win.btn_preview_refresh.setProperty("variant", "secondary")
    win.btn_preview_refresh.setFixedSize(32, 30)
    win.btn_preview_refresh.setStyleSheet("padding: 0px;")
    win.btn_preview_refresh.setToolTip(tr("preview.tooltip_refresh"))
    win.btn_preview_refresh.clicked.connect(lambda: win.refresh_preview(force=True))
    top_bar.addWidget(win.btn_preview_refresh)

    win.btn_preview_browser = SvgIconButton("globe", icon_size=14)
    win.btn_preview_browser.setObjectName("SecondaryButton")
    win.btn_preview_browser.setProperty("variant", "secondary")
    win.btn_preview_browser.setFixedSize(32, 30)
    win.btn_preview_browser.setStyleSheet("padding: 0px;")
    win.btn_preview_browser.setToolTip(tr("preview.tooltip_browser"))
    win.btn_preview_browser.clicked.connect(win.open_in_browser)
    top_bar.addWidget(win.btn_preview_browser)

    win.btn_preview_fullscreen = QPushButton(tr("preview.btn_fullscreen"))
    win.btn_preview_fullscreen.setObjectName("SecondaryButton")
    win.btn_preview_fullscreen.setProperty("variant", "secondary")
    win.btn_preview_fullscreen.setCheckable(True)
    win.btn_preview_fullscreen.setChecked(False)
    win.btn_preview_fullscreen.setCursor(Qt.CursorShape.PointingHandCursor)
    win.btn_preview_fullscreen.setToolTip(tr("preview.tooltip_fullscreen"))
    win.btn_preview_fullscreen.toggled.connect(win.set_preview_fullscreen)
    top_bar.addWidget(win.btn_preview_fullscreen)

    layout.addLayout(top_bar)

    preview_widget, engine_kind = create_preview_widget(pane)
    win.preview_browser = preview_widget
    win.preview_engine_kind = engine_kind
    win.preview_is_webengine = (engine_kind != "fallback")

    engine_labels = {
        "wkwebview": tr("preview.engine_wkwebview"),
        "webview2": tr("preview.engine_webview2"),
        "webengine": tr("preview.engine_web"),
        "fallback": tr("preview.engine_fallback"),
    }
    engine_tag = engine_labels.get(engine_kind, tr("preview.engine_fallback"))
    card, c_layout = create_section_card(f'{tr("preview.sec_preview")}  •  {engine_tag}')

    win.lbl_preview_source = QLabel(tr("preview.info_bar"))
    win.lbl_preview_source.setObjectName("RowDesc")
    win.lbl_preview_source.setWordWrap(False)
    c_layout.addWidget(win.lbl_preview_source)
    c_layout.addWidget(win.preview_browser, 1)
    layout.addWidget(card, 1)
    return pane


def build_preview_page(win, parent):
    """Совместимая обёртка: встраивает панель предпросмотра в переданный контейнер parent."""
    layout = QVBoxLayout(parent)
    layout.setContentsMargins(0, 0, 0, 0)
    layout.setSpacing(0)
    pane = build_preview_pane(win, parent)
    pane.layout().setContentsMargins(0, 0, 0, 0)
    layout.addWidget(pane, 1)
