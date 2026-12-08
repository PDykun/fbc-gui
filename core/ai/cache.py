"""Пересобираемый SQLite-кэш результатов AI (ai_cache.sqlite), изолированный от user_state.db."""

from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import threading
import time
from typing import Any

from core.logger import get_logger

logger = get_logger("ai_cache")

DEFAULT_AI_CACHE_FILENAME = "ai_cache.sqlite"
AI_CACHE_SCHEMA_VERSION = 1


class AiCache:
    """Потокобезопасный пересобираемый кэш для ответов LLM, AI-фонов и промежуточных данных."""

    def __init__(self, db_path: str) -> None:
        self.db_path = os.path.abspath(str(db_path))
        self._lock = threading.RLock()
        self._conn: sqlite3.Connection | None = None
        self._ensure_open()
        try:
            self.prune_expired()
        except Exception as e:
            logger.debug("Ошибка очистки протухших записей ai_cache.sqlite: %s", e)

    def _ensure_open(self) -> sqlite3.Connection:
        with self._lock:
            if self._conn is not None:
                return self._conn
            parent = os.path.dirname(self.db_path)
            if parent:
                os.makedirs(parent, exist_ok=True)
            conn = sqlite3.connect(self.db_path, timeout=5.0, check_same_thread=False)
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute("PRAGMA synchronous=NORMAL")
            conn.execute("PRAGMA busy_timeout=5000")
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS ai_cache (
                    cache_key TEXT PRIMARY KEY,
                    kind TEXT NOT NULL,
                    content_type TEXT NOT NULL,
                    payload BLOB NOT NULL,
                    meta_json TEXT NOT NULL DEFAULT '{}',
                    created_at INTEGER NOT NULL,
                    expires_at INTEGER
                )
                """
            )
            conn.execute("CREATE INDEX IF NOT EXISTS idx_ai_cache_kind ON ai_cache(kind)")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_ai_cache_expires ON ai_cache(expires_at)")
            conn.execute(f"PRAGMA user_version = {AI_CACHE_SCHEMA_VERSION}")
            conn.commit()
            self._conn = conn
            return conn

    def close(self) -> None:
        with self._lock:
            conn = self._conn
            self._conn = None
            if conn is not None:
                try:
                    conn.close()
                except Exception as e:
                    logger.debug("Ошибка закрытия ai_cache.sqlite: %s", e)

    def __enter__(self) -> AiCache:
        self._ensure_open()
        return self

    def __exit__(self, exc_type, exc_val, exc_tb) -> None:
        self.close()

    @staticmethod
    def make_key(*parts: Any) -> str:
        """Вычисляет детерминированный SHA-256 ключ кэша по произвольным частям."""
        h = hashlib.sha256()
        for part in parts:
            if isinstance(part, bytes):
                h.update(part)
            elif isinstance(part, str):
                h.update(part.encode("utf-8"))
            else:
                h.update(json.dumps(part, ensure_ascii=False, sort_keys=True).encode("utf-8"))
            h.update(b"\x00")
        return h.hexdigest()

    def set(
        self,
        cache_key: str,
        kind: str,
        payload: bytes | str | dict | list,
        *,
        content_type: str = "application/json",
        meta: dict[str, Any] | None = None,
        ttl_sec: int | None = None,
    ) -> None:
        if isinstance(payload, bytes):
            raw_bytes = payload
        elif isinstance(payload, str):
            raw_bytes = payload.encode("utf-8")
        else:
            raw_bytes = json.dumps(payload, ensure_ascii=False).encode("utf-8")

        now = int(time.time())
        expires_at = (now + int(ttl_sec)) if (ttl_sec is not None and int(ttl_sec) > 0) else None
        meta_json = json.dumps(meta or {}, ensure_ascii=False)

        with self._lock:
            conn = self._ensure_open()
            conn.execute(
                """
                INSERT INTO ai_cache (cache_key, kind, content_type, payload, meta_json, created_at, expires_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(cache_key) DO UPDATE SET
                    kind = excluded.kind,
                    content_type = excluded.content_type,
                    payload = excluded.payload,
                    meta_json = excluded.meta_json,
                    created_at = excluded.created_at,
                    expires_at = excluded.expires_at
                """,
                (str(cache_key), str(kind), str(content_type), sqlite3.Binary(raw_bytes), meta_json, now, expires_at),
            )
            conn.commit()

    def get(self, cache_key: str) -> dict[str, Any] | None:
        now = int(time.time())
        with self._lock:
            conn = self._ensure_open()
            row = conn.execute(
                """
                SELECT cache_key, kind, content_type, payload, meta_json, created_at, expires_at
                FROM ai_cache
                WHERE cache_key = ?
                """,
                (str(cache_key),),
            ).fetchone()
            if row is None:
                return None
            expires_at = row[6]
            if expires_at is not None and int(expires_at) <= now:
                conn.execute("DELETE FROM ai_cache WHERE cache_key = ?", (str(cache_key),))
                conn.commit()
                return None
            try:
                meta = json.loads(row[4]) if row[4] else {}
            except Exception:
                meta = {}
            return {
                "key": row[0],
                "kind": row[1],
                "content_type": row[2],
                "payload": bytes(row[3]),
                "meta": meta,
                "created_at": int(row[5]),
                "expires_at": int(expires_at) if expires_at is not None else None,
            }

    def get_json(self, cache_key: str) -> Any | None:
        rec = self.get(cache_key)
        if rec is None:
            return None
        try:
            return json.loads(rec["payload"].decode("utf-8"))
        except Exception:
            return None

    def list_by_kind(self, kind: str, *, limit: int = 30) -> list[dict[str, Any]]:
        """Возвращает последние неистёкшие записи указанного ``kind``."""
        now = int(time.time())
        lim = max(1, min(200, int(limit)))
        with self._lock:
            conn = self._ensure_open()
            rows = conn.execute(
                """
                SELECT cache_key, kind, content_type, payload, meta_json, created_at, expires_at
                FROM ai_cache
                WHERE kind = ? AND (expires_at IS NULL OR expires_at > ?)
                ORDER BY created_at DESC
                LIMIT ?
                """,
                (str(kind), now, lim),
            ).fetchall()
        out: list[dict[str, Any]] = []
        for row in rows:
            try:
                meta = json.loads(row[4]) if row[4] else {}
            except Exception:
                meta = {}
            out.append(
                {
                    "key": row[0],
                    "kind": row[1],
                    "content_type": row[2],
                    "payload": bytes(row[3]),
                    "meta": meta,
                    "created_at": int(row[5]),
                    "expires_at": int(row[6]) if row[6] is not None else None,
                }
            )
        return out

    def delete(self, cache_key: str) -> bool:
        with self._lock:
            conn = self._ensure_open()
            cur = conn.execute("DELETE FROM ai_cache WHERE cache_key = ?", (str(cache_key),))
            conn.commit()
            return cur.rowcount > 0

    def clear(self, kind: str | None = None) -> int:
        with self._lock:
            conn = self._ensure_open()
            if kind:
                cur = conn.execute("DELETE FROM ai_cache WHERE kind = ?", (str(kind),))
            else:
                cur = conn.execute("DELETE FROM ai_cache")
            conn.commit()
            return int(cur.rowcount or 0)

    def prune_expired(self) -> int:
        now = int(time.time())
        with self._lock:
            conn = self._ensure_open()
            cur = conn.execute(
                "DELETE FROM ai_cache WHERE expires_at IS NOT NULL AND expires_at <= ?",
                (now,),
            )
            conn.commit()
            return int(cur.rowcount or 0)

    def stats(self) -> dict[str, Any]:
        with self._lock:
            conn = self._ensure_open()
            rows = conn.execute(
                "SELECT kind, COUNT(*), COALESCE(SUM(LENGTH(payload)), 0) FROM ai_cache GROUP BY kind"
            ).fetchall()
            by_kind: dict[str, dict[str, int]] = {}
            total_count = 0
            total_bytes = 0
            for kind, cnt, sz in rows:
                c_int = int(cnt or 0)
                s_int = int(sz or 0)
                by_kind[str(kind)] = {"count": c_int, "bytes": s_int}
                total_count += c_int
                total_bytes += s_int
            return {
                "count": total_count,
                "total_bytes": total_bytes,
                "by_kind": by_kind,
            }
