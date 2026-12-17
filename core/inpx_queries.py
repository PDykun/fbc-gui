"""Read-only запросы навигации и поиска по SQLite-индексу библиотеки INPX."""

import os
import sqlite3

from core.logger import get_logger
from core.sqlite_utils import (
    build_fts_match_expr as _build_fts_match_expr,
)
from core.sqlite_utils import (
    escape_like_pattern as _escape_like_pattern,
)
from core.sqlite_utils import (
    has_like_wildcards as _has_like_wildcards,
)

logger = get_logger("inpx_library")

MAX_INPX_SEARCH_LIMIT = 500
MAX_INPX_LANGUAGES = 100


def _prefix_range_clause(col_name, prefix_low, where_list, params_list):
    """Добавляет быструю Unicode-безопасную фильтрацию по начальной букве или '#' (цифры/символы)."""
    p = str(prefix_low or "").strip().lower()
    if not p or p == "*":
        return
    if p == "#":
        after_z = chr(ord("z") + 1)
        after_ya = chr(ord("я") + 1)
        after_yo = chr(ord("ё") + 1)
        where_list.append(
            f"({col_name} < 'a' "
            f"OR ({col_name} >= ? AND {col_name} < 'а') "
            f"OR ({col_name} >= ? AND NOT ({col_name} >= 'ё' AND {col_name} < ?)))"
        )
        params_list.extend([after_z, after_ya, after_yo])
        return
    hi = p[:-1] + chr(ord(p[-1]) + 1)
    if p == "е":
        after_yo = chr(ord("ё") + 1)
        where_list.append(f"(({col_name} >= ? AND {col_name} < ?) OR ({col_name} >= 'ё' AND {col_name} < ?))")
        params_list.extend([p, hi, after_yo])
        return
    where_list.append(f"({col_name} >= ? AND {col_name} < ?)")
    params_list.extend([p, hi])


class _InpxQueryMixin:
    """Миксин read-only запросов каталога и FTS5/LIKE-поиска для InpxLibraryIndex."""

    def list_languages(self, hide_deleted=True, limit=MAX_INPX_LANGUAGES):
        """Возвращает список языков, присутствующих в библиотеке, по убыванию числа книг (мгновенно из lang_summary)."""
        if not os.path.isfile(self.db_path):
            return []
        cnt_col = "count_active" if hide_deleted else "count_all"
        lim = max(1, min(MAX_INPX_LANGUAGES, int(limit or MAX_INPX_LANGUAGES)))
        with self._open_readonly() as conn:
            rows = conn.execute(
                f"SELECT lang FROM lang_summary WHERE {cnt_col} > 0 ORDER BY {cnt_col} DESC, lang LIMIT ?",
                (lim,),
            ).fetchall()
            return [r["lang"] for r in rows]

    def list_authors(self, prefix="", filter_text="", lang="all", hide_deleted=True, limit=1500, offset=0):
        """Возвращает список уникальных авторов с количеством книг для левой панели и OPDS."""
        if not os.path.isfile(self.db_path):
            return []
        lang_f = str(lang or "all").strip().lower()
        lim = int(limit or 1500)
        off = max(0, int(offset or 0))

        # Быстрый путь без фильтра по языку — прямое чтение по B-tree индексу таблицы authors (< 2 мс)
        if not lang_f or lang_f == "all":
            cnt_col = "count_active" if hide_deleted else "count_all"
            where = [f"{cnt_col} > 0"]
            params = []
            _prefix_range_clause("name_low", prefix, where, params)
            ft = str(filter_text or "").strip().lower()
            if ft:
                where.append("name_low LIKE ? ESCAPE '\\'")
                params.append(f"%{_escape_like_pattern(ft)}%")
            sql = (
                f"SELECT id, name, {cnt_col} AS cnt FROM authors "
                f"WHERE {' AND '.join(where)} "
                f"ORDER BY name_low LIMIT ? OFFSET ?"
            )
            with self._open_readonly() as conn:
                rows = conn.execute(sql, params + [lim, off]).fetchall()
                return [{"id": r["id"], "name": r["name"], "count": int(r["cnt"])} for r in rows]

        # Путь с фильтром по языку — опирается на индексы authors(name_low), book_authors(author_id, book_id) и books(id)
        where_a = []
        params = []
        _prefix_range_clause("a.name_low", prefix, where_a, params)
        ft = str(filter_text or "").strip().lower()
        if ft:
            where_a.append("a.name_low LIKE ? ESCAPE '\\'")
            params.append(f"%{_escape_like_pattern(ft)}%")
        del_cond = "AND b.deleted = 0" if hide_deleted else ""
        where_a_sql = ("WHERE " + " AND ".join(where_a)) if where_a else ""
        sql = (
            f"SELECT a.id, a.name, COUNT(b.id) AS cnt "
            f"FROM authors a "
            f"CROSS JOIN book_authors ba ON ba.author_id = a.id "
            f"CROSS JOIN books b ON b.id = ba.book_id AND b.lang = ? {del_cond} "
            f"{where_a_sql} "
            f"GROUP BY a.id, a.name "
            f"ORDER BY a.name_low LIMIT ? OFFSET ?"
        )
        with self._open_readonly() as conn:
            rows = conn.execute(sql, [lang_f] + params + [lim, off]).fetchall()
            return [{"id": r["id"], "name": r["name"], "count": int(r["cnt"])} for r in rows]

    def list_series(self, prefix="", filter_text="", lang="all", hide_deleted=True, limit=1500, offset=0):
        """Возвращает список уникальных серий с количеством книг для левой панели и OPDS."""
        if not os.path.isfile(self.db_path):
            return []
        lang_f = str(lang or "all").strip().lower()
        lim = int(limit or 1500)
        off = max(0, int(offset or 0))

        if not lang_f or lang_f == "all":
            cnt_col = "count_active" if hide_deleted else "count_all"
            where = [f"{cnt_col} > 0"]
            params = []
            _prefix_range_clause("series_low", prefix, where, params)
            ft = str(filter_text or "").strip().lower()
            if ft:
                where.append("series_low LIKE ? ESCAPE '\\'")
                params.append(f"%{_escape_like_pattern(ft)}%")
            sql = (
                f"SELECT name, {cnt_col} AS cnt FROM series_summary "
                f"WHERE {' AND '.join(where)} "
                f"ORDER BY series_low LIMIT ? OFFSET ?"
            )
            with self._open_readonly() as conn:
                rows = conn.execute(sql, params + [lim, off]).fetchall()
                return [{"name": r["name"], "count": int(r["cnt"])} for r in rows]

        where = ["b.series_low != ''", "b.lang = ?"]
        params = [lang_f]
        if hide_deleted:
            where.append("b.deleted = 0")
        _prefix_range_clause("b.series_low", prefix, where, params)
        ft = str(filter_text or "").strip().lower()
        if ft:
            where.append("b.series_low LIKE ? ESCAPE '\\'")
            params.append(f"%{_escape_like_pattern(ft)}%")
        sql = (
            f"SELECT MIN(b.series) AS name, COUNT(*) AS cnt "
            f"FROM books b "
            f"WHERE {' AND '.join(where)} "
            f"GROUP BY b.series_low "
            f"ORDER BY b.series_low LIMIT ? OFFSET ?"
        )
        with self._open_readonly() as conn:
            rows = conn.execute(sql, params + [lim, off]).fetchall()
            return [{"name": r["name"], "count": int(r["cnt"])} for r in rows]

    def list_genres(self, lang="all", hide_deleted=True):
        """Возвращает список жанров с количеством книг."""
        if not os.path.isfile(self.db_path):
            return []
        lang_f = str(lang or "all").strip().lower()
        if not lang_f or lang_f == "all":
            cnt_col = "count_active" if hide_deleted else "count_all"
            with self._open_readonly() as conn:
                rows = conn.execute(
                    f"SELECT genre AS code, {cnt_col} AS cnt FROM genre_summary "
                    f"WHERE {cnt_col} > 0 ORDER BY {cnt_col} DESC, genre"
                ).fetchall()
                return [{"code": r["code"], "count": int(r["cnt"])} for r in rows]

        where = ["b.lang = ?"]
        params = [lang_f]
        if hide_deleted:
            where.append("b.deleted = 0")
        sql = (
            f"SELECT bg.genre AS code, COUNT(bg.book_id) AS cnt "
            f"FROM books b "
            f"JOIN book_genres bg ON bg.book_id = b.id "
            f"WHERE {' AND '.join(where)} "
            f"GROUP BY bg.genre "
            f"ORDER BY cnt DESC, bg.genre"
        )
        with self._open_readonly() as conn:
            rows = conn.execute(sql, params).fetchall()
            return [{"code": r["code"], "count": int(r["cnt"])} for r in rows]

    def get_books_by_author(self, author_id, lang="all", hide_deleted=True, limit=500, offset=0):
        """Возвращает все книги выбранного автора (включая соавторство)."""
        if not author_id or not os.path.isfile(self.db_path):
            return []
        off = max(0, int(offset or 0))
        where = ["ba.author_id = ?"]
        params = [int(author_id)]
        if hide_deleted:
            where.append("b.deleted = 0")
        lang_f = str(lang or "all").strip().lower()
        if lang_f and lang_f != "all":
            where.append("b.lang = ?")
            params.append(lang_f)
        sql = (
            f"SELECT b.* FROM book_authors ba "
            f"JOIN books b ON b.id = ba.book_id "
            f"WHERE {' AND '.join(where)} "
            f"ORDER BY b.series_low, b.serno_num, b.title_low "
            f"LIMIT ? OFFSET ?"
        )
        with self._open_readonly() as conn:
            rows = conn.execute(sql, params + [int(limit or 500), off]).fetchall()
            return [dict(r) for r in rows]

    def get_books_by_series(self, series_name, lang="all", hide_deleted=True, limit=500, offset=0):
        """Возвращает все книги выбранной серии."""
        ser_low = str(series_name or "").strip().lower()
        if not ser_low or not os.path.isfile(self.db_path):
            return []
        off = max(0, int(offset or 0))
        where = ["b.series_low = ?"]
        params = [ser_low]
        if hide_deleted:
            where.append("b.deleted = 0")
        lang_f = str(lang or "all").strip().lower()
        if lang_f and lang_f != "all":
            where.append("b.lang = ?")
            params.append(lang_f)
        sql = (
            f"SELECT b.* FROM books b "
            f"WHERE {' AND '.join(where)} "
            f"ORDER BY b.author_low, b.serno_num, b.title_low "
            f"LIMIT ? OFFSET ?"
        )
        with self._open_readonly() as conn:
            rows = conn.execute(sql, params + [int(limit or 500), off]).fetchall()
            return [dict(r) for r in rows]

    def get_books_by_genre(self, genre_code, lang="all", hide_deleted=True, limit=500, offset=0):
        """Возвращает книги выбранного жанра."""
        g = str(genre_code or "").strip().lower()
        if not g or not os.path.isfile(self.db_path):
            return {"items": [], "total": 0, "truncated": False}
        lim = max(1, min(MAX_INPX_SEARCH_LIMIT, int(limit or 500)))
        off = max(0, int(offset or 0))
        where = ["bg.genre = ?"]
        params = [g]
        if hide_deleted:
            where.append("b.deleted = 0")
        lang_f = str(lang or "all").strip().lower()
        if lang_f and lang_f != "all":
            where.append("b.lang = ?")
            params.append(lang_f)
        where_sql = " AND ".join(where)
        with self._open_readonly() as conn:
            total = conn.execute(
                f"SELECT COUNT(*) AS cnt FROM book_genres bg JOIN books b ON b.id = bg.book_id WHERE {where_sql}",
                params,
            ).fetchone()["cnt"]
            rows = conn.execute(
                f"SELECT b.* FROM book_genres bg JOIN books b ON b.id = bg.book_id "
                f"WHERE {where_sql} "
                f"ORDER BY b.author_low, b.series_low, b.serno_num, b.title_low LIMIT ? OFFSET ?",
                params + [lim, off],
            ).fetchall()
            return {"items": [dict(r) for r in rows], "total": int(total), "truncated": int(total) > (off + len(rows))}

    def search_advanced(self, title="", author="", series="", genre="", lang="all", hide_deleted=True, limit=500):
        """Многополевой поиск для вкладки «Поиск». При пустых полях возвращает пустой результат."""
        if not os.path.isfile(self.db_path):
            return {"items": [], "total": 0, "truncated": False}
        q_title = str(title or "").strip()
        q_author = str(author or "").strip()
        q_series = str(series or "").strip()
        q_genre = str(genre or "").strip()
        if not (q_title or q_author or q_series or q_genre):
            return {"items": [], "total": 0, "truncated": False}

        lim = max(1, min(MAX_INPX_SEARCH_LIMIT, int(limit or 500)))
        meta = self.get_meta()
        has_fts5 = meta.get("has_fts5") == "1"

        where_clauses = []
        params = []
        if hide_deleted:
            where_clauses.append("b.deleted = 0")
        lang_f = str(lang or "all").strip().lower()
        if lang_f and lang_f != "all":
            where_clauses.append("b.lang = ?")
            params.append(lang_f)

        has_wildcards = any(_has_like_wildcards(v) for v in (q_title, q_author, q_series, q_genre) if v)
        fts_parts = []
        fts_ok = True
        if has_fts5 and not has_wildcards:
            for val, col in ((q_title, "title"), (q_author, "author"), (q_series, "series"), (q_genre, "genres")):
                if val:
                    expr = _build_fts_match_expr(val, field=col)
                    if expr:
                        fts_parts.append(f"({expr})")
                    else:
                        fts_ok = False
                        break

        with self._open_readonly() as conn:
            if has_fts5 and not has_wildcards and fts_ok and fts_parts:
                fts_query = " AND ".join(fts_parts)
                where_sql = (" AND " + " AND ".join(where_clauses)) if where_clauses else ""
                try:
                    total = conn.execute(
                        f"SELECT COUNT(*) AS cnt FROM books_fts f JOIN books b ON b.id = f.rowid "
                        f"WHERE books_fts MATCH ?{where_sql}",
                        [fts_query] + params,
                    ).fetchone()["cnt"]
                    rows = conn.execute(
                        f"SELECT b.* FROM books_fts f JOIN books b ON b.id = f.rowid "
                        f"WHERE books_fts MATCH ?{where_sql} "
                        f"ORDER BY b.author_low, b.series_low, b.serno_num, b.title_low LIMIT ?",
                        [fts_query] + params + [lim],
                    ).fetchall()
                    return {"items": [dict(r) for r in rows], "total": int(total), "truncated": int(total) > len(rows)}
                except sqlite3.OperationalError as e:
                    logger.debug("INPX FTS5 advanced search failed (%s); falling back to LIKE", e)

            if q_title:
                where_clauses.append("b.title_low LIKE ? ESCAPE '\\'")
                params.append(f"%{_escape_like_pattern(q_title.lower())}%")
            if q_author:
                where_clauses.append("b.author_low LIKE ? ESCAPE '\\'")
                params.append(f"%{_escape_like_pattern(q_author.lower())}%")
            if q_series:
                where_clauses.append("b.series_low LIKE ? ESCAPE '\\'")
                params.append(f"%{_escape_like_pattern(q_series.lower())}%")
            if q_genre:
                where_clauses.append("b.genres LIKE ? ESCAPE '\\'")
                params.append(f"%{_escape_like_pattern(q_genre.lower())}%")

            where_sql = (" WHERE " + " AND ".join(where_clauses)) if where_clauses else ""
            total = conn.execute(f"SELECT COUNT(*) AS cnt FROM books b{where_sql}", params).fetchone()["cnt"]
            rows = conn.execute(
                f"SELECT b.* FROM books b{where_sql} "
                f"ORDER BY b.author_low, b.series_low, b.serno_num, b.title_low LIMIT ?",
                params + [lim],
            ).fetchall()
            return {"items": [dict(r) for r in rows], "total": int(total), "truncated": int(total) > len(rows)}

    def search(self, query="", field="all", lang="all", hide_deleted=True, limit=300, offset=0):
        """Универсальный поиск книг в SQLite FTS5 индексе (с фолбэком на LIKE и поддержкой offset)."""
        if not os.path.isfile(self.db_path):
            return {"items": [], "total": 0, "truncated": False}
        lim = max(1, min(MAX_INPX_SEARCH_LIMIT, int(limit or 300)))
        off = max(0, int(offset or 0))
        q = str(query or "").strip()
        lang_f = str(lang or "all").strip().lower()
        meta = self.get_meta()
        has_fts5 = meta.get("has_fts5") == "1"
        has_wildcards = _has_like_wildcards(q)

        where_clauses = []
        params = []
        if hide_deleted:
            where_clauses.append("b.deleted = 0")
        if lang_f and lang_f != "all":
            where_clauses.append("b.lang = ?")
            params.append(lang_f)

        with self._open_readonly() as conn:
            if q and has_fts5 and not has_wildcards:
                fts_expr = _build_fts_match_expr(q, field=field)
                if fts_expr:
                    where_sql = (" AND " + " AND ".join(where_clauses)) if where_clauses else ""
                    try:
                        count_sql = (
                            f"SELECT COUNT(*) AS cnt FROM books_fts f "
                            f"JOIN books b ON b.id = f.rowid "
                            f"WHERE books_fts MATCH ?{where_sql}"
                        )
                        total = conn.execute(count_sql, [fts_expr] + params).fetchone()["cnt"]
                        rows_sql = (
                            f"SELECT b.* FROM books_fts f "
                            f"JOIN books b ON b.id = f.rowid "
                            f"WHERE books_fts MATCH ?{where_sql} "
                            f"ORDER BY b.author_low, b.series_low, b.serno_num, b.title_low "
                            f"LIMIT ? OFFSET ?"
                        )
                        rows = conn.execute(rows_sql, [fts_expr] + params + [lim, off]).fetchall()
                        return {
                            "items": [dict(r) for r in rows],
                            "total": int(total),
                            "truncated": int(total) > (off + len(rows)),
                        }
                    except sqlite3.OperationalError as e:
                        logger.debug("INPX FTS5 search failed (%s); falling back to LIKE", e)

            if q:
                like_val = f"%{_escape_like_pattern(q.lower())}%"
                if field == "author":
                    where_clauses.append("b.author_low LIKE ? ESCAPE '\\'")
                    params.append(like_val)
                elif field == "title":
                    where_clauses.append("b.title_low LIKE ? ESCAPE '\\'")
                    params.append(like_val)
                elif field == "series":
                    where_clauses.append("b.series_low LIKE ? ESCAPE '\\'")
                    params.append(like_val)
                elif field == "genres":
                    where_clauses.append("b.genres LIKE ? ESCAPE '\\'")
                    params.append(like_val)
                else:
                    where_clauses.append(
                        "(b.author_low LIKE ? ESCAPE '\\' OR b.title_low LIKE ? ESCAPE '\\' "
                        "OR b.series_low LIKE ? ESCAPE '\\' OR b.genres LIKE ? ESCAPE '\\')"
                    )
                    params.extend([like_val, like_val, like_val, like_val])

            where_sql = (" WHERE " + " AND ".join(where_clauses)) if where_clauses else ""
            total = conn.execute(f"SELECT COUNT(*) AS cnt FROM books b{where_sql}", params).fetchone()["cnt"]
            rows = conn.execute(
                f"SELECT b.* FROM books b{where_sql} "
                f"ORDER BY b.author_low, b.series_low, b.serno_num, b.title_low "
                f"LIMIT ? OFFSET ?",
                params + [lim, off],
            ).fetchall()
            return {
                "items": [dict(r) for r in rows],
                "total": int(total),
                "truncated": int(total) > (off + len(rows)),
            }

    def get_series_books(self, series_name, author_hint="", hide_deleted=True, limit=500):
        """Возвращает все книги указанной серии (с опциональным уточнением автора), отсортированные по номеру."""
        ser_low = str(series_name or "").strip().lower()
        if not ser_low or not os.path.isfile(self.db_path):
            return []
        where = ["series_low = ?"]
        params = [ser_low]
        if hide_deleted:
            where.append("deleted = 0")
        if author_hint:
            first_last = (
                str(author_hint).split(",")[0].strip().split()[0].strip().lower()
                if str(author_hint).strip()
                else ""
            )
            if first_last:
                where.append("author_low LIKE ? ESCAPE '\\'")
                params.append(f"%{_escape_like_pattern(first_last)}%")
        with self._open_readonly() as conn:
            rows = conn.execute(
                f"SELECT * FROM books WHERE {' AND '.join(where)} "
                f"ORDER BY serno_num, serno, title_low LIMIT ?",
                params + [int(limit or 500)],
            ).fetchall()
            return [dict(r) for r in rows]

    def get_books_by_libids(self, libids):
        """Пакетно возвращает метаданные книг по списку LIBID (для экспорта CSV и стыковки с user_state.db)."""
        if not os.path.isfile(self.db_path) or not libids:
            return {}
        clean_ids = list(dict.fromkeys(str(x).strip() for x in libids if str(x or "").strip()))
        if not clean_ids:
            return {}
        result = {}
        try:
            with self._open_readonly() as conn:
                for start in range(0, len(clean_ids), 400):
                    chunk = clean_ids[start : start + 400]
                    placeholders = ",".join("?" for _ in chunk)
                    rows = conn.execute(
                        f"SELECT * FROM books WHERE libid IN ({placeholders})",
                        chunk,
                    ).fetchall()
                    for r in rows:
                        d = dict(r)
                        lid = d.get("libid") or ""
                        if lid and lid not in result:
                            result[lid] = d
        except sqlite3.Error as e:
            logger.debug("Не удалось получить книги по libid: %s", e)
        return result

    def get_book_by_id(self, book_id):
        """Возвращает запись книги по первичному ключу books.id (для OPDS-скачивания и обложек)."""
        if not book_id or not os.path.isfile(self.db_path):
            return None
        try:
            bid = int(book_id)
        except (TypeError, ValueError):
            return None
        try:
            with self._open_readonly() as conn:
                row = conn.execute("SELECT * FROM books WHERE id = ?", (bid,)).fetchone()
                return dict(row) if row is not None else None
        except sqlite3.Error as e:
            logger.debug("Не удалось получить книгу по id=%s: %s", book_id, e)
            return None

    def get_author_by_id(self, author_id):
        """Возвращает запись автора по первичному ключу authors.id (для заголовков OPDS)."""
        if not author_id or not os.path.isfile(self.db_path):
            return None
        try:
            aid = int(author_id)
        except (TypeError, ValueError):
            return None
        try:
            with self._open_readonly() as conn:
                row = conn.execute(
                    "SELECT id, name, count_active, count_all FROM authors WHERE id = ?",
                    (aid,),
                ).fetchone()
                return dict(row) if row is not None else None
        except sqlite3.Error as e:
            logger.debug("Не удалось получить автора по id=%s: %s", author_id, e)
            return None

    def has_compilations(self):
        """Возвращает True, если в индексе есть хотя бы один сборник FLibrary."""
        if not os.path.isfile(self.db_path):
            return False
        try:
            with self._open_readonly() as conn:
                row = conn.execute("SELECT 1 FROM compilations LIMIT 1").fetchone()
                return row is not None
        except sqlite3.Error:
            return False

    def list_compilations(self, filter_text="", lang="all", hide_deleted=True, limit=1500, offset=0):
        """Возвращает список сборников с количеством входящих произведений."""
        if not os.path.isfile(self.db_path):
            return []
        lim = int(limit or 1500)
        off = max(0, int(offset or 0))
        lang_f = str(lang or "all").strip().lower()
        ft = str(filter_text or "").strip().lower()
        where = []
        params = []
        if hide_deleted:
            where.append("cb.deleted = 0")
        if lang_f and lang_f != "all":
            where.append("cb.lang = ?")
            params.append(lang_f)
        if ft:
            where.append("c.title_low LIKE ? ESCAPE '\\'")
            params.append(f"%{_escape_like_pattern(ft)}%")
        where_sql = ("WHERE " + " AND ".join(where)) if where else ""
        sql = (
            f"SELECT c.id, c.book_id, c.title, c.parts_count "
            f"FROM compilations c "
            f"JOIN books cb ON cb.id = c.book_id "
            f"{where_sql} "
            f"ORDER BY c.title_low LIMIT ? OFFSET ?"
        )
        try:
            with self._open_readonly() as conn:
                rows = conn.execute(sql, params + [lim, off]).fetchall()
                return [
                    {
                        "id": int(r["id"]),
                        "book_id": int(r["book_id"]),
                        "title": r["title"],
                        "count": int(r["parts_count"]),
                    }
                    for r in rows
                ]
        except sqlite3.Error as e:
            logger.debug("Не удалось загрузить список сборников: %s", e)
            return []

    def get_books_by_compilation(self, compilation_id, lang="all", hide_deleted=True, limit=500):
        """Возвращает книги-произведения, входящие в указанный сборник, в порядке part_no."""
        if not compilation_id or not os.path.isfile(self.db_path):
            return []
        where = ["cp.compilation_id = ?"]
        params = [int(compilation_id)]
        if hide_deleted:
            where.append("b.deleted = 0")
        lang_f = str(lang or "all").strip().lower()
        if lang_f and lang_f != "all":
            where.append("b.lang = ?")
            params.append(lang_f)
        sql = (
            f"SELECT b.* FROM compilation_parts cp "
            f"JOIN books b ON b.id = cp.book_id "
            f"WHERE {' AND '.join(where)} "
            f"ORDER BY cp.part_no, b.title_low LIMIT ?"
        )
        try:
            with self._open_readonly() as conn:
                rows = conn.execute(sql, params + [int(limit or 500)]).fetchall()
                return [dict(r) for r in rows]
        except sqlite3.Error as e:
            logger.debug("Не удалось загрузить книги сборника id=%s: %s", compilation_id, e)
            return []

    def get_book_compilation_info(self, book_id):
        """Возвращает состав сборника (если книга — сборник) или список сборников, куда она входит."""
        if not book_id or not os.path.isfile(self.db_path):
            return None
        try:
            bid = int(book_id)
        except (TypeError, ValueError):
            return None
        try:
            with self._open_readonly() as conn:
                comp = conn.execute(
                    "SELECT id, book_id, title, parts_count FROM compilations WHERE book_id = ? LIMIT 1",
                    (bid,),
                ).fetchone()
                if comp is not None:
                    parts = conn.execute(
                        "SELECT b.id, b.title, b.author, cp.part_no "
                        "FROM compilation_parts cp "
                        "JOIN books b ON b.id = cp.book_id "
                        "WHERE cp.compilation_id = ? "
                        "ORDER BY cp.part_no, b.title_low LIMIT 50",
                        (int(comp["id"]),),
                    ).fetchall()
                    return {
                        "is_compilation": True,
                        "compilation_id": int(comp["id"]),
                        "title": comp["title"],
                        "parts_count": int(comp["parts_count"]),
                        "parts": [
                            {
                                "id": int(p["id"]),
                                "title": p["title"],
                                "author": p["author"],
                                "part_no": int(p["part_no"]),
                            }
                            for p in parts
                        ],
                    }

                members = conn.execute(
                    "SELECT c.id, c.book_id, c.title, cp.part_no "
                    "FROM compilation_parts cp "
                    "JOIN compilations c ON c.id = cp.compilation_id "
                    "WHERE cp.book_id = ? "
                    "ORDER BY c.title_low LIMIT 20",
                    (bid,),
                ).fetchall()
                if members:
                    return {
                        "is_compilation": False,
                        "member_of": [
                            {
                                "id": int(m["id"]),
                                "book_id": int(m["book_id"]),
                                "title": m["title"],
                                "part_no": int(m["part_no"]),
                            }
                            for m in members
                        ],
                    }
        except sqlite3.Error:
            return None
        return None

    def find_books_by_title_author_low(self, title, author="", *, hide_deleted=True, limit=10):
        """Ищет книги по точному/нормализованному названию и (опционально) автору для сопоставления с ридером."""
        t_low = " ".join(str(title or "").strip().lower().split())
        if not t_low or not os.path.isfile(self.db_path):
            return []
        lim = max(1, min(50, int(limit or 10)))
        a_low = " ".join(str(author or "").strip().lower().split())
        where = ["title_low = ?"]
        params = [t_low]
        if hide_deleted:
            where.append("deleted = 0")
        try:
            with self._open_readonly() as conn:
                rows = conn.execute(
                    f"SELECT * FROM books WHERE {' AND '.join(where)} ORDER BY id LIMIT ?",
                    params + [lim],
                ).fetchall()
                items = [dict(r) for r in rows]
                if not items and len(t_low) >= 4:
                    like_where = ["title_low LIKE ? ESCAPE '\\'"]
                    like_params = [f"{_escape_like_pattern(t_low)}%"]
                    if hide_deleted:
                        like_where.append("deleted = 0")
                    rows = conn.execute(
                        f"SELECT * FROM books WHERE {' AND '.join(like_where)} ORDER BY id LIMIT ?",
                        like_params + [lim],
                    ).fetchall()
                    items = [dict(r) for r in rows]
        except sqlite3.Error as e:
            logger.debug("Не удалось найти книги по title/author: %s", e)
            return []

        if a_low and len(items) > 1:
            tokens = [tok for tok in a_low.replace(",", " ").split() if len(tok) >= 2]
            if tokens:
                items.sort(
                    key=lambda r: (
                        -sum(1 for tok in tokens if tok in str(r.get("author_low") or "")),
                        int(r.get("id") or 0),
                    )
                )
        return items[:lim]
