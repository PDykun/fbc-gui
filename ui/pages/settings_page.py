"""Совместимый фасад страницы настроек (реализация вынесена в пакет ui/pages/settings/)."""

from ui.pages.settings import (
    SETTINGS_CATEGORIES,
    apply_settings_filter_and_visibility,
    build_settings_page,
)

__all__ = [
    "SETTINGS_CATEGORIES",
    "apply_settings_filter_and_visibility",
    "build_settings_page",
]
