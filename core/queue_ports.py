"""Явные Protocol-порты (DI) для взаимодействия слоя очереди с хостом и раннером задач."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any, Protocol


class QueueHostPort(Protocol):
    """Явный контракт взаимодействия очереди с главным окном и соседними модулями."""

    @property
    def app_settings(self) -> dict[str, Any]: ...

    @property
    def base_dir(self) -> str: ...

    @property
    def fonts_dir(self) -> str: ...

    @property
    def is_closing(self) -> bool: ...

    def notify(
        self,
        title: str,
        text: str,
        *,
        kind: str = "success",
        action_text: str | None = None,
        action_callback: Callable[[], None] | None = None,
    ) -> None: ...

    def show_error(self, title: str, text: str) -> None: ...

    def save_app_settings(self) -> None: ...

    def update_header_status(self) -> None: ...

    def refresh_filename_preview(self) -> None: ...

    def sync_lan_server_if_running(self) -> None: ...

    def is_book_on_reader(self, book_data: dict[str, Any]) -> bool: ...

    def convert_selected(self, *, debug: bool = False) -> None: ...

    def convert_all(self) -> None: ...


class QueueTaskRunnerPort(Protocol):
    """Абстракция запуска фоновых задач (в проде — QThread, в тестах — синхронный раннер)."""

    def run_bg(
        self,
        work: Callable[[], Any],
        on_done: Callable[[Any, Exception | None], None],
    ) -> bool: ...

    def run_progress(
        self,
        work: Callable[[Callable[..., None], Any], Any],
        on_done: Callable[[Any, bool, Exception | None], None],
        *,
        title: str,
        initial_status: str,
        icon: str = "gear",
    ) -> Any: ...
