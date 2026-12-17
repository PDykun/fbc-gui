"""Миксин поиска, FTS5-запросов и агрегаций для OnlineLibraryCatalogIndex."""

from __future__ import annotations

import sqlite3
from collections.abc import Sequence

from core.logger import get_logger
from core.online_libraries.models import (
    MEDIA_TYPE_COMIC,
    MEDIA_TYPE_TEXT,
    RemoteBook,
    sanitize_source_id,
)
from core.sqlite_utils import (
    build_fts_match_expr as _build_fts_match_expr,
)
from core.sqlite_utils import (
    escape_like_pattern as _escape_like_pattern,
)
from core.sqlite_utils import (
    has_like_wildcards as _has_like_wildcards,
)

logger = get_logger("online_libraries.storage")

MAX_ONLINE_SEARCH_LIMIT = 500


class CatalogSearchMixin:
    """Поисковые и агрегационные запросы по SQLite FTS5 индексу каталога."""

    def get_counts(
        self,
        source_id: str,
        *,
        media_types: Sequence[str] = (MEDIA_TYPE_TEXT,),
    ) -> dict[str, int]:
        sid = sanitize_source_id(source_id)
        mtypes = tuple(m for m in (media_types or (MEDIA_TYPE_TEXT,)) if m)
        with self._connect() as conn:
            all_total = conn.execute(
                "SELECT COUNT(*) AS cnt FROM remote_books WHERE source_id = ?",
                (sid,),
            ).fetchone()["cnt"]
            if not mtypes:
                return {"total": 0, "downloaded": 0, "cloud": 0, "drm": 0, "skipped_media": int(all_total)}
            placeholders = ",".join("?" for _ in mtypes)
            row = conn.execute(
                f"""
                SELECT
                    COUNT(*) AS total,
                    SUM(CASE WHEN local_path != '' THEN 1 ELSE 0 END) AS downloaded,
                    SUM(CASE WHEN is_drm_only = 1 THEN 1 ELSE 0 END) AS drm,
                    SUM(CASE WHEN local_path = '' AND is_drm_only = 0 THEN 1 ELSE 0 END) AS cloud
                FROM remote_books
                WHERE source_id = ? AND media_type IN ({placeholders})
                """,
                [sid] + list(mtypes),
            ).fetchone()
            total = int(row["total"] or 0)
            return {
                "total": total,
                "downloaded": int(row["downloaded"] or 0),
                "cloud": int(row["cloud"] or 0),
                "drm": int(row["drm"] or 0),
                "skipped_media": max(0, int(all_total) - total),
            }

    def get_media_counts(
        self,
        source_id: str,
        *,
        media_types: Sequence[str] = (MEDIA_TYPE_TEXT, MEDIA_TYPE_COMIC),
    ) -> dict[str, int]:
        """Возвращает разбивку числа записей по типам контента (total, books, comics)."""
        sid = sanitize_source_id(source_id)
        mtypes = tuple(m for m in (media_types or ()) if m)
        if not mtypes:
            return {"total": 0, "books": 0, "comics": 0}
        placeholders = ",".join("?" for _ in mtypes)
        with self._connect() as conn:
            row = conn.execute(
                f"""
                SELECT
                    COUNT(*) AS total,
                    SUM(CASE WHEN media_type = ? THEN 1 ELSE 0 END) AS books,
                    SUM(CASE WHEN media_type = ? THEN 1 ELSE 0 END) AS comics
                FROM remote_books
                WHERE source_id = ? AND media_type IN ({placeholders})
                """,
                [MEDIA_TYPE_TEXT, MEDIA_TYPE_COMIC, sid] + list(mtypes),
            ).fetchone()
            return {
                "total": int(row["total"] or 0),
                "books": int(row["books"] or 0),
                "comics": int(row["comics"] or 0),
            }

    def search(
        self,
        source_id: str,
        query: str = "",
        *,
        media_types: Sequence[str] = (MEDIA_TYPE_TEXT,),
        status_filter: str = "all",
        limit: int = 300,
        offset: int = 0,
    ) -> dict:
        """Ищет книги источника через FTS5 (с фолбэком на LIKE ESCAPE '\\') и фильтрами статуса."""
        sid = sanitize_source_id(source_id)
        lim = max(1, min(MAX_ONLINE_SEARCH_LIMIT, int(limit or 300)))
        off = max(0, int(offset or 0))
        q = str(query or "").strip()

        where = ["b.source_id = ?"]
        params: list = [sid]

        mtypes = tuple(m for m in (media_types or ()) if m)
        if mtypes:
            placeholders = ",".join("?" for _ in mtypes)
            where.append(f"b.media_type IN ({placeholders})")
            params.extend(mtypes)

        st_f = str(status_filter or "all").strip().lower()
        if st_f == "downloaded":
            where.append("b.local_path != ''")
        elif st_f == "cloud":
            where.append("b.local_path = '' AND b.is_drm_only = 0")
        elif st_f == "drm":
            where.append("b.is_drm_only = 1")

        has_wildcards = _has_like_wildcards(q)
        with self._connect() as conn:
            if q and self._has_fts5 and not has_wildcards:
                fts_expr = _build_fts_match_expr(q)
                if fts_expr:
                    where_sql = " AND ".join(where)
                    try:
                        total = conn.execute(
                            f"SELECT COUNT(*) AS cnt FROM remote_books_fts f "
                            f"JOIN remote_books b ON b.id = f.rowid "
                            f"WHERE remote_books_fts MATCH ? AND {where_sql}",
                            [fts_expr] + params,
                        ).fetchone()["cnt"]
                        rows = conn.execute(
                            f"SELECT b.* FROM remote_books_fts f "
                            f"JOIN remote_books b ON b.id = f.rowid "
                            f"WHERE remote_books_fts MATCH ? AND {where_sql} "
                            f"ORDER BY b.author_low, b.series_low, b.serno_num, b.title_low "
                            f"LIMIT ? OFFSET ?",
                            [fts_expr] + params + [lim, off],
                        ).fetchall()
                        return {
                            "items": [self._row_to_remote_book(r) for r in rows],
                            "total": int(total),
                            "truncated": int(total) > (off + len(rows)),
                        }
                    except sqlite3.OperationalError as e:
                        logger.debug("Online catalog FTS5 search failed (%s); falling back to LIKE", e)

            if q:
                like_val = f"%{_escape_like_pattern(q.lower())}%"
                where.append(
                    "(b.author_low LIKE ? ESCAPE '\\' OR b.title_low LIKE ? ESCAPE '\\' "
                    "OR b.series_low LIKE ? ESCAPE '\\' OR b.genres_text LIKE ? ESCAPE '\\')"
                )
                params.extend([like_val, like_val, like_val, like_val])

            where_sql = " AND ".join(where)
            total = conn.execute(
                f"SELECT COUNT(*) AS cnt FROM remote_books b WHERE {where_sql}",
                params,
            ).fetchone()["cnt"]
            rows = conn.execute(
                f"SELECT b.* FROM remote_books b WHERE {where_sql} "
                f"ORDER BY b.author_low, b.series_low, b.serno_num, b.title_low "
                f"LIMIT ? OFFSET ?",
                params + [lim, off],
            ).fetchall()
            return {
                "items": [self._row_to_remote_book(r) for r in rows],
                "total": int(total),
                "truncated": int(total) > (off + len(rows)),
            }

    def get_book_by_rowid(self, rowid: int) -> RemoteBook | None:
        """Возвращает книгу по целочисленному rowid таблицы remote_books (для OPDS-ссылок)."""
        try:
            rid_int = int(rowid)
        except (TypeError, ValueError):
            return None
        if rid_int <= 0:
            return None
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM remote_books WHERE id = ?",
                (rid_int,),
            ).fetchone()
            return self._row_to_remote_book(row) if row is not None else None

    def search_with_rowids(
        self,
        source_id: str,
        query: str = "",
        *,
        media_types: Sequence[str] = (MEDIA_TYPE_TEXT, MEDIA_TYPE_COMIC),
        status_filter: str = "all",
        limit: int = 50,
        offset: int = 0,
    ) -> dict:
        """Ищет книги источника и возвращает пары ``(rowid, RemoteBook)`` (для OPDS)."""
        sid = sanitize_source_id(source_id)
        return self.search_across_sources_with_rowids(
            [sid],
            query,
            media_types=media_types,
            status_filter=status_filter,
            limit=limit,
            offset=offset,
        )

    def search_across_sources_with_rowids(
        self,
        source_ids: Sequence[str],
        query: str = "",
        *,
        media_types: Sequence[str] = (MEDIA_TYPE_TEXT, MEDIA_TYPE_COMIC),
        status_filter: str = "all",
        limit: int = 50,
        offset: int = 0,
    ) -> dict:
        """Ищет книги по одному или нескольким source_id и возвращает пары ``(rowid, RemoteBook)``."""
        sids = [sanitize_source_id(s) for s in (source_ids or ()) if str(s or "").strip()]
        if not sids:
            return {"items": [], "total": 0, "truncated": False}
        lim = max(1, min(MAX_ONLINE_SEARCH_LIMIT, int(limit or 50)))
        off = max(0, int(offset or 0))
        q = str(query or "").strip()

        src_ph = ",".join("?" for _ in sids)
        where = [f"b.source_id IN ({src_ph})"]
        params: list = list(sids)

        mtypes = tuple(m for m in (media_types or ()) if m)
        if mtypes:
            placeholders = ",".join("?" for _ in mtypes)
            where.append(f"b.media_type IN ({placeholders})")
            params.extend(mtypes)

        st_f = str(status_filter or "all").strip().lower()
        if st_f == "downloaded":
            where.append("b.local_path != ''")
        elif st_f == "cloud":
            where.append("b.local_path = '' AND b.is_drm_only = 0")
        elif st_f == "drm":
            where.append("b.is_drm_only = 1")

        has_wildcards = _has_like_wildcards(q)
        with self._connect() as conn:
            if q and self._has_fts5 and not has_wildcards:
                fts_expr = _build_fts_match_expr(q)
                if fts_expr:
                    where_sql = " AND ".join(where)
                    try:
                        total = conn.execute(
                            f"SELECT COUNT(*) AS cnt FROM remote_books_fts f "
                            f"JOIN remote_books b ON b.id = f.rowid "
                            f"WHERE remote_books_fts MATCH ? AND {where_sql}",
                            [fts_expr] + params,
                        ).fetchone()["cnt"]
                        rows = conn.execute(
                            f"SELECT b.* FROM remote_books_fts f "
                            f"JOIN remote_books b ON b.id = f.rowid "
                            f"WHERE remote_books_fts MATCH ? AND {where_sql} "
                            f"ORDER BY b.author_low, b.series_low, b.serno_num, b.title_low "
                            f"LIMIT ? OFFSET ?",
                            [fts_expr] + params + [lim, off],
                        ).fetchall()
                        return {
                            "items": [(int(r["id"]), self._row_to_remote_book(r)) for r in rows],
                            "total": int(total),
                            "truncated": int(total) > (off + len(rows)),
                        }
                    except sqlite3.OperationalError as e:
                        logger.debug("Online catalog FTS5 multi-source search failed (%s); falling back to LIKE", e)

            if q:
                like_val = f"%{_escape_like_pattern(q.lower())}%"
                where.append(
                    "(b.author_low LIKE ? ESCAPE '\\' OR b.title_low LIKE ? ESCAPE '\\' "
                    "OR b.series_low LIKE ? ESCAPE '\\' OR b.genres_text LIKE ? ESCAPE '\\')"
                )
                params.extend([like_val, like_val, like_val, like_val])

            where_sql = " AND ".join(where)
            total = conn.execute(
                f"SELECT COUNT(*) AS cnt FROM remote_books b WHERE {where_sql}",
                params,
            ).fetchone()["cnt"]
            rows = conn.execute(
                f"SELECT b.* FROM remote_books b WHERE {where_sql} "
                f"ORDER BY b.author_low, b.series_low, b.serno_num, b.title_low "
                f"LIMIT ? OFFSET ?",
                params + [lim, off],
            ).fetchall()
            return {
                "items": [(int(r["id"]), self._row_to_remote_book(r)) for r in rows],
                "total": int(total),
                "truncated": int(total) > (off + len(rows)),
            }

    def get_books_by_tracker_keys(
        self,
        book_keys: Sequence[str],
        *,
        allowed_source_ids: Sequence[str] | None = None,
    ) -> list[tuple[int, RemoteBook]]:
        """Возвращает пары ``(rowid, RemoteBook)`` по ключам трекера вида ``lib:{source_id}:{remote_id}``."""
        by_src: dict[str, list[str]] = {}
        allowed = (
            {sanitize_source_id(s) for s in allowed_source_ids if str(s or "").strip()}
            if allowed_source_ids is not None
            else None
        )
        for raw_key in book_keys or ():
            s = str(raw_key or "").strip()
            if not s.startswith("lib:"):
                continue
            rest = s[4:]
            if ":" not in rest:
                continue
            sid_raw, rid = rest.split(":", 1)
            sid = sanitize_source_id(sid_raw)
            rid = rid.strip()
            if not sid or not rid:
                continue
            if allowed is not None and sid not in allowed:
                continue
            by_src.setdefault(sid, []).append(rid)

        if not by_src:
            return []

        found: list[tuple[int, RemoteBook]] = []
        with self._connect() as conn:
            for sid, rids in by_src.items():
                for start in range(0, len(rids), 400):
                    chunk = rids[start : start + 400]
                    ph = ",".join("?" for _ in chunk)
                    rows = conn.execute(
                        f"SELECT * FROM remote_books WHERE source_id = ? AND remote_id IN ({ph})",
                        [sid] + chunk,
                    ).fetchall()
                    for r in rows:
                        found.append((int(r["id"]), self._row_to_remote_book(r)))
        found.sort(key=lambda pair: (pair[1].author_display.lower(), pair[1].title.lower()))
        return found

    def find_books_by_title_author_low(
        self,
        title: str,
        author: str = "",
        *,
        allowed_source_ids: Sequence[str] | None = None,
        limit: int = 10,
    ) -> list[RemoteBook]:
        """Ищет книги онлайн-библиотек по точному/префиксному названию и (опционально) автору."""
        t_low = " ".join(str(title or "").strip().lower().split())
        if not t_low:
            return []
        lim = max(1, min(50, int(limit or 10)))
        a_low = " ".join(str(author or "").strip().lower().split())
        sids = (
            [sanitize_source_id(s) for s in allowed_source_ids if str(s or "").strip()]
            if allowed_source_ids is not None
            else None
        )
        if sids is not None and not sids:
            return []

        where = ["title_low = ?"]
        params: list = [t_low]
        if sids is not None:
            ph = ",".join("?" for _ in sids)
            where.append(f"source_id IN ({ph})")
            params.extend(sids)

        with self._connect() as conn:
            rows = conn.execute(
                f"SELECT * FROM remote_books WHERE {' AND '.join(where)} ORDER BY id LIMIT ?",
                params + [lim],
            ).fetchall()
            items = [self._row_to_remote_book(r) for r in rows]
            if not items and len(t_low) >= 4:
                like_where = ["title_low LIKE ? ESCAPE '\\'"]
                like_params: list = [f"{_escape_like_pattern(t_low)}%"]
                if sids is not None:
                    ph = ",".join("?" for _ in sids)
                    like_where.append(f"source_id IN ({ph})")
                    like_params.extend(sids)
                rows = conn.execute(
                    f"SELECT * FROM remote_books WHERE {' AND '.join(like_where)} ORDER BY id LIMIT ?",
                    like_params + [lim],
                ).fetchall()
                items = [self._row_to_remote_book(r) for r in rows]

        if a_low and len(items) > 1:
            tokens = [tok for tok in a_low.replace(",", " ").split() if len(tok) >= 2]
            if tokens:
                items.sort(
                    key=lambda b: (
                        -sum(1 for tok in tokens if tok in b.author_display.lower()),
                        b.title.lower(),
                    )
                )
        return items[:lim]
