"""Композиционные QObject-субконтроллеры экрана «Библиотека» (ARCH-03).

Разделяют зоны ответственности LibraryController на независимые компоненты:
- UserStateBackupController — жизненный цикл user_state.db, бэкапы JSON/CSV и полки;
- InpxLibraryController — жизненный цикл INPX/FLibrary-индекса и раннер фоновых запросов;
- OnlineLibraryController — жизненный цикл каталога сетевых/локальных источников и их раннер.
"""

from __future__ import annotations

import os
from collections.abc import Callable
from typing import Any

from PyQt6.QtCore import QObject

from core.inpx_library import InpxLibraryIndex
from core.library_services import LibraryBackupService
from core.online_libraries import OnlineLibraryCatalogIndex
from core.user_state import UserStateStore
from ui.controllers.library_task_runner import LibraryTaskRunner
from ui.controllers.online_library_task_runner import OnlineLibraryTaskRunner


def _qobject_parent(host: Any) -> QObject | None:
    return host if isinstance(host, QObject) else None


class UserStateBackupController(QObject):
    """QObject-субконтроллер состояния чтения (user_state.db), бэкапов и полок."""

    def __init__(self, host: Any, parent: QObject | None = None) -> None:
        super().__init__(parent if parent is not None else _qobject_parent(host))
        self._host = host

    def get_default_db_path(self) -> str:
        return os.path.join(getattr(self._host, "base_dir", "."), "user_state.db")

    def get_db_path(self) -> str:
        custom = str(getattr(self._host, "app_settings", {}).get("user_state_db_path", "") or "").strip()
        return os.path.abspath(custom) if custom else os.path.abspath(self.get_default_db_path())

    def get_store(self) -> UserStateStore:
        db_path = self.get_db_path()
        store = getattr(self._host, "_user_state_store", None)
        if store is None or store.db_path != db_path:
            if store is not None:
                store.close()
            store = UserStateStore(db_path)
            self._host._user_state_store = store
        return store

    def close_store(self) -> None:
        store = getattr(self._host, "_user_state_store", None)
        if store is not None:
            store.close()
            self._host._user_state_store = None

    def get_backup_service(self) -> LibraryBackupService:
        svc = getattr(self._host, "_lib_backup_service", None)
        if svc is None:
            svc = LibraryBackupService(
                self._host._get_user_state_store,
                self._host._get_library_index,
                get_online_catalog_index=getattr(self._host, "_get_online_catalog_index", None),
            )
            self._host._lib_backup_service = svc
        return svc


class InpxLibraryController(QObject):
    """QObject-субконтроллер локальных каталогов INPX / FLibrary 7z и их фоновых воркеров."""

    def __init__(
        self,
        host: Any,
        *,
        bg_worker_factory: Callable[[], Any],
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent if parent is not None else _qobject_parent(host))
        self._host = host
        self._bg_worker_factory = bg_worker_factory

    def get_index(self) -> InpxLibraryIndex:
        db_path = os.path.abspath(self._host._get_library_db_path())
        idx = getattr(self._host, "_lib_index", None)
        if idx is None or idx.db_path != db_path:
            if idx is not None:
                idx.close()
            idx = InpxLibraryIndex(db_path)
            self._host._lib_index = idx
        return idx

    def close_index(self) -> None:
        idx = getattr(self._host, "_lib_index", None)
        if idx is not None:
            idx.close()
            self._host._lib_index = None

    def get_task_runner(self) -> LibraryTaskRunner:
        runner = getattr(self._host, "_lib_task_runner", None)
        if runner is None:
            runner = LibraryTaskRunner(self._host, bg_worker_factory=self._bg_worker_factory)
            self._host._lib_task_runner = runner
        return runner


class OnlineLibraryController(QObject):
    """QObject-субконтроллер сетевых библиотек и локальных папок-источников."""

    def __init__(self, host: Any, parent: QObject | None = None) -> None:
        super().__init__(parent if parent is not None else _qobject_parent(host))
        self._host = host

    def get_task_runner(self) -> OnlineLibraryTaskRunner:
        runner = getattr(self._host, "_online_lib_task_runner", None)
        if runner is None:
            runner = OnlineLibraryTaskRunner(self._host)
            self._host._online_lib_task_runner = runner
        return runner

    def get_catalog_index(self) -> OnlineLibraryCatalogIndex:
        self._host._ensure_online_library_state()
        db_path = os.path.abspath(self._host._online_catalog_db_path())
        idx = getattr(self._host, "_online_catalog_index", None)
        if idx is None or idx.db_path != db_path:
            idx = OnlineLibraryCatalogIndex(db_path)
            self._host._online_catalog_index = idx
        return idx

    def close_catalog_index(self) -> None:
        runner = getattr(self._host, "_online_lib_task_runner", None)
        if runner is not None:
            if hasattr(runner, "stop_verify_task"):
                runner.stop_verify_task()
            if hasattr(runner, "stop_query_task"):
                runner.stop_query_task()
            if hasattr(runner, "stop_preview_tasks"):
                runner.stop_preview_tasks()
        self._host._online_catalog_index = None
