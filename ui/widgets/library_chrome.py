"""Общие контейнеры и хромировка интерфейса для всех источников Библиотеки.

Содержит переиспользуемые хелперы единой композиции:
- `create_source_header_card` — 2-строчная карточка источника (название + действия справа, статус/прогресс снизу);
- `create_library_action_bar` — единая панель действий над таблицей с фиксированным порядком слотов;
- `create_book_details_card` — унифицированная карточка предпросмотра книги (трекер + описание слева, обложка справа).
"""

from __future__ import annotations

from collections.abc import Iterable

from PyQt6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLayout,
    QVBoxLayout,
    QWidget,
)


def create_source_header_card(
    title_widget: QWidget,
    status_widget: QWidget | None = None,
    *,
    right_widgets: Iterable[QWidget | None] = (),
    progress_widget: QWidget | None = None,
    status_trailing_widgets: Iterable[QWidget | None] = (),
    extra_rows: Iterable[QLayout | QWidget | None] = (),
    margins: tuple[int, int, int, int] = (12, 8, 12, 8),
    spacing: int = 4,
    row_spacing: int = 8,
    object_name: str = "SectionCard",
    parent: QWidget | None = None,
) -> tuple[QFrame, QVBoxLayout]:
    """Создаёт стандартизированную карточку заголовка источника библиотеки.

    Структура:
    1. Верхняя строка: ``title_widget`` (stretch=1) + ``right_widgets`` справа.
    2. Опциональные ``extra_rows`` (дополнительные строки/виджеты, если нужны источнику).
    3. Строка статуса: ``status_widget`` (stretch=1) + ``progress_widget`` + ``status_trailing_widgets``.
    """
    card = QFrame(parent)
    card.setObjectName(object_name)

    card_layout = QVBoxLayout(card)
    card_layout.setContentsMargins(*margins)
    card_layout.setSpacing(spacing)

    top_row = QHBoxLayout()
    top_row.setContentsMargins(0, 0, 0, 0)
    top_row.setSpacing(row_spacing)
    top_row.addWidget(title_widget, 1)
    for widget in right_widgets:
        if widget is not None:
            top_row.addWidget(widget)
    card_layout.addLayout(top_row)

    for row_item in extra_rows:
        if row_item is None:
            continue
        if isinstance(row_item, QLayout):
            card_layout.addLayout(row_item)
        else:
            card_layout.addWidget(row_item)

    trailing = [w for w in status_trailing_widgets if w is not None]
    if status_widget is not None or progress_widget is not None or trailing:
        status_row = QHBoxLayout()
        status_row.setContentsMargins(0, 0, 0, 0)
        status_row.setSpacing(row_spacing)
        if status_widget is not None:
            status_row.addWidget(status_widget, 1)
        else:
            status_row.addStretch(1)
        if progress_widget is not None:
            status_row.addWidget(progress_widget)
        for widget in trailing:
            status_row.addWidget(widget)
        card_layout.addLayout(status_row)

    return card, card_layout


def create_library_action_bar(
    *,
    primary_widgets: Iterable[QWidget | None] = (),
    secondary_widgets: Iterable[QWidget | None] = (),
    info_widget: QWidget | None = None,
    trailing_widgets: Iterable[QWidget | None] = (),
    margins: tuple[int, int, int, int] = (0, 0, 0, 0),
    spacing: int = 8,
    object_name: str = "LibraryActionBar",
    parent: QWidget | None = None,
) -> tuple[QWidget, QHBoxLayout]:
    """Создаёт единую панель действий для размещения над таблицей книг.

    Фиксированный порядок слотов слева направо:
    1. ``primary_widgets`` — основные действия («На ридер», «В конвертер», «Скачать»);
    2. ``secondary_widgets`` — вспомогательные действия («Снять выбор» и др.);
    3. ``stretch(1)`` — гибкий разделитель;
    4. ``info_widget`` — счётчик / статус результатов;
    5. ``trailing_widgets`` — правые фильтры-пилюли и переключатели вида.
    """
    bar = QWidget(parent)
    bar.setObjectName(object_name)

    layout = QHBoxLayout(bar)
    layout.setContentsMargins(*margins)
    layout.setSpacing(spacing)

    for widget in primary_widgets:
        if widget is not None:
            layout.addWidget(widget)

    for widget in secondary_widgets:
        if widget is not None:
            layout.addWidget(widget)

    layout.addStretch(1)

    if info_widget is not None:
        layout.addWidget(info_widget)

    for widget in trailing_widgets:
        if widget is not None:
            layout.addWidget(widget)

    return bar, layout


def create_book_details_card(
    details_widget: QWidget,
    *,
    tracker_bar: QWidget | None = None,
    cover_widget: QWidget | None = None,
    margins: tuple[int, int, int, int] = (12, 10, 12, 10),
    spacing: int = 12,
    left_spacing: int = 8,
    object_name: str = "SectionCard",
    parent: QWidget | None = None,
) -> tuple[QFrame, QHBoxLayout]:
    """Создаёт унифицированную карточку деталей книги (трекер + описание слева, обложка справа)."""
    card = QFrame(parent)
    card.setObjectName(object_name)

    card_layout = QHBoxLayout(card)
    card_layout.setContentsMargins(*margins)
    card_layout.setSpacing(spacing)

    left_col = QVBoxLayout()
    left_col.setContentsMargins(0, 0, 0, 0)
    left_col.setSpacing(left_spacing)
    if tracker_bar is not None:
        left_col.addWidget(tracker_bar)
    left_col.addWidget(details_widget, 1)

    card_layout.addLayout(left_col, 1)
    if cover_widget is not None:
        card_layout.addWidget(cover_widget)

    return card, card_layout
