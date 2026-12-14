"""Общие утилиты для SQLite FTS5 и безопасного экранирования LIKE-шаблонов (без зависимости от PyQt6)."""

from __future__ import annotations

import re
import sqlite3

__all__ = [
    "MAX_FTS_TOKENS",
    "build_fts_match_expr",
    "escape_like_pattern",
    "has_fts5_support",
    "has_like_wildcards",
]

MAX_FTS_TOKENS = 16
_FTS_TOKEN_RE = re.compile(r"[\w]+", re.UNICODE)
_PROBE_TABLE_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_FTS_ALLOWED_FIELDS = frozenset({"author", "title", "series", "genres"})


def has_fts5_support(conn: sqlite3.Connection, *, probe_table: str = "_fts5_probe") -> bool:
    """Проверяет поддержку SQLite FTS5 на открытом соединении."""
    tbl = probe_table if _PROBE_TABLE_RE.match(probe_table or "") else "_fts5_probe"
    try:
        conn.execute(f"CREATE VIRTUAL TABLE IF NOT EXISTS {tbl} USING fts5(x)")
        conn.execute(f"DROP TABLE IF EXISTS {tbl}")
        return True
    except sqlite3.Error:
        return False


def escape_like_pattern(text: str | None) -> str:
    """Экранирует спецсимволы SQLite LIKE (\\, %, _) для буквального поиска подстроки."""
    return str(text or "").replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def has_like_wildcards(text: str | None) -> bool:
    """Возвращает True, если строка содержит %, _ или \\ (для точного LIKE-поиска без FTS5)."""
    s = str(text or "")
    return ("%" in s) or ("_" in s) or ("\\" in s)


def build_fts_match_expr(query: str | None, field: str = "all", *, max_tokens: int = MAX_FTS_TOKENS) -> str:
    """Строит безопасное FTS5 MATCH-выражение с префиксным поиском и ограничением числа токенов."""
    tokens = [t for t in _FTS_TOKEN_RE.findall(str(query or "").strip()) if t]
    if not tokens:
        return ""
    limit = max(1, int(max_tokens or MAX_FTS_TOKENS))
    tokens = tokens[:limit]
    col_prefix = f"{field}:" if field in _FTS_ALLOWED_FIELDS else ""
    parts = [f'{col_prefix}"{tok}"*' for tok in tokens]
    return " AND ".join(parts)
