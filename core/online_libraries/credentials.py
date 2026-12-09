"""Безопасное хранение учётных данных и сессий сетевых библиотек через keyring / Keychain."""

from __future__ import annotations

import json
import re

from core.config import (
    _load_secret_secure,
    _save_secret_secure,
    is_secure_password_storage_available,
)
from core.logger import get_logger
from core.online_libraries.models import sanitize_source_id

logger = get_logger("online_libraries.credentials")

_KIND_CLEAN_RE = re.compile(r"[^a-z0-9_]+")
_CREDENTIAL_KINDS = ("secret", "session", "token")


def make_credential_account(source_id: str, kind: str = "secret") -> str:
    """Формирует безопасный идентификатор аккаунта keyring вида onlinelib_<source_id>_<kind>."""
    clean_id = sanitize_source_id(source_id, fallback="source")
    clean_kind = _KIND_CLEAN_RE.sub("_", str(kind or "secret").strip().lower()).strip("_") or "secret"
    return f"onlinelib_{clean_id}_{clean_kind}"


class OnlineLibraryCredentials:
    """Обёртка над системным защищённым хранилищем секретов FBC GUI для сетевых библиотек."""

    def __init__(self, saver_fn=None, loader_fn=None, availability_fn=None) -> None:
        self._save_fn = saver_fn or _save_secret_secure
        self._load_fn = loader_fn or _load_secret_secure
        self._avail_fn = availability_fn or is_secure_password_storage_available

    def is_available(self) -> bool:
        return bool(self._avail_fn())

    def save_secret(self, source_id: str, secret: str, kind: str = "secret") -> bool:
        account = make_credential_account(source_id, kind=kind)
        return bool(self._save_fn(account, str(secret or "")))

    def load_secret(self, source_id: str, kind: str = "secret") -> str:
        account = make_credential_account(source_id, kind=kind)
        val = self._load_fn(account)
        return str(val) if val else ""

    def delete_secret(self, source_id: str, kind: str = "secret") -> bool:
        return self.save_secret(source_id, "", kind=kind)

    def has_credentials(self, source_id: str, kind: str = "secret") -> bool:
        return bool(self.load_secret(source_id, kind=kind))

    def save_session_json(self, source_id: str, payload: dict) -> bool:
        if not isinstance(payload, dict):
            raise ValueError("Session payload must be a dict")
        raw = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
        return self.save_secret(source_id, raw, kind="session")

    def load_session_json(self, source_id: str) -> dict:
        raw = self.load_secret(source_id, kind="session")
        if not raw:
            return {}
        try:
            data = json.loads(raw)
            return data if isinstance(data, dict) else {}
        except (ValueError, TypeError) as e:
            logger.debug("Повреждённый JSON сессии для источника %s: %s", source_id, e)
            return {}

    def clear_source_credentials(self, source_id: str) -> None:
        """Удаляет все сохранённые секреты и сессии источника из системного хранилища."""
        for kind in _CREDENTIAL_KINDS:
            self.delete_secret(source_id, kind=kind)
