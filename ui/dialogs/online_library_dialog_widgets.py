"""Вспомогательные виджеты и утилиты для диалога источника сетевой библиотеки."""

from __future__ import annotations

import re
import uuid

from PyQt6.QtWidgets import QLabel, QSizePolicy

from core.online_libraries import OnlineLibraryCredentials, sanitize_source_id


class _EphemeralCredentials(OnlineLibraryCredentials):
    """Временное хранилище секретов в памяти для кнопки «Проверить соединение»."""

    def __init__(
        self,
        source_id: str,
        secret: str | None,
        fallback: OnlineLibraryCredentials | None = None,
    ):
        self._mem: dict[tuple[str, str], str] = {}
        self._source_id = sanitize_source_id(source_id)
        self._fallback = fallback
        super().__init__(
            saver_fn=self._save_mem,
            loader_fn=self._load_mem,
            availability_fn=lambda: True,
        )
        if secret is not None:
            self._mem[(self._source_id, "secret")] = secret

    def _save_mem(self, account: str, secret: str) -> bool:
        self._mem[(account, "raw")] = secret
        return True

    def _load_mem(self, account: str) -> str:
        if (account, "raw") in self._mem:
            return self._mem[(account, "raw")]
        if self._fallback is not None:
            val = self._fallback._load_fn(account)
            return str(val) if val else ""
        return ""

    def load_secret(self, source_id: str, kind: str = "secret") -> str:
        sid = sanitize_source_id(source_id)
        if (sid, kind) in self._mem:
            return self._mem[(sid, kind)]
        if self._fallback is not None:
            return self._fallback.load_secret(sid, kind=kind)
        return ""

    def save_secret(self, source_id: str, secret: str, kind: str = "secret") -> bool:
        sid = sanitize_source_id(source_id)
        self._mem[(sid, kind)] = str(secret or "")
        return True


def _generate_source_id(provider_type: str, name: str, existing_ids: set[str]) -> str:
    slug = re.sub(r"[^a-zA-Z0-9]+", "_", str(name or "").strip().lower()).strip("_")[:20]
    base = sanitize_source_id(f"{provider_type}_{slug}" if slug else provider_type)
    if base not in existing_ids:
        return base
    for idx in range(2, 100):
        cand = sanitize_source_id(f"{base}_{idx}")
        if cand not in existing_ids:
            return cand
    return sanitize_source_id(f"{provider_type}_{uuid.uuid4().hex[:8]}")


class _WrappingHintLabel(QLabel):
    """Многострочная подпись с пересчётом минимальной высоты внутри QFormLayout."""

    def __init__(self, text: str = "", parent=None):
        super().__init__(text, parent)
        sp = QSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Minimum)
        sp.setHeightForWidth(True)
        self.setSizePolicy(sp)
        self.setWordWrap(True)
        self._sync_min_height()

    def _sync_min_height(self) -> None:
        if not self.text():
            if self.minimumHeight() != 0:
                self.setMinimumHeight(0)
            return
        w = self.width()
        if w <= 0:
            parent = self.parentWidget()
            if parent is not None and parent.width() > 200:
                w = max(240, parent.width() - 200)
            else:
                w = 340
        h = self.heightForWidth(w)
        if h > 0 and self.minimumHeight() != h:
            self.setMinimumHeight(h)
            self.updateGeometry()

    def setText(self, text: str | None) -> None:
        super().setText(text or "")
        self._sync_min_height()

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._sync_min_height()

    def showEvent(self, event) -> None:
        super().showEvent(event)
        self._sync_min_height()
