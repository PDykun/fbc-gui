"""Локальное хранилище, шаблонизатор раскладки и SQLite FTS5 кэш-индекс сетевых библиотек."""

from __future__ import annotations

import json
import os
import re
import sqlite3
import time
import urllib.parse
from collections.abc import Sequence
from contextlib import contextmanager

from core.fb2.organizer import _sanitize_fs_component
from core.fb2.templates import render_filename_from_tokens
from core.fs_utils import (
    WIN_SAFE_PATH_LIMIT,
    ensure_within_dir,
    fit_windows_path,
    split_ebook_ext,
)
from core.logger import get_logger
from core.online_libraries.models import (
    DEFAULT_FORMAT_PRIORITY,
    DEFAULT_PATH_TEMPLATE,
    DEFAULT_STORAGE_SUBDIR,
    FILENAME_MODE_ORIGINAL,
    FILENAME_MODE_SETTINGS,
    MEDIA_TYPE_COMIC,
    MEDIA_TYPE_TEXT,
    STORAGE_MODE_CUSTOM,
    LibrarySourceConfig,
    RemoteBook,
    expand_equivalent_formats,
    parse_series_index_int,
    sanitize_source_id,
)
from core.sqlite_utils import (
    build_fts_match_expr as _build_fts_match_expr,
)
from core.sqlite_utils import (
    escape_like_pattern as _escape_like_pattern,
)
from core.sqlite_utils import (
    has_fts5_support,
)
from core.sqlite_utils import (
    has_like_wildcards as _has_like_wildcards,
)

logger = get_logger("online_libraries.storage")

ONLINE_CATALOG_SCHEMA_VERSION = "1"
MAX_ONLINE_SEARCH_LIMIT = 500

ALLOWED_PATH_PLACEHOLDERS = frozenset(
    {
        "author",
        "author_last",
        "author_first",
        "author_middle",
        "series",
        "serno",
        "serno_raw",
        "title",
        "format",
        "remote_id",
        "year",
    }
)

_PLACEHOLDER_RE = re.compile(r"\{([A-Za-z0-9_]+)\}")
_DANGLING_SEP_RE = re.compile(r"(?:^[\s\-–—._,;:]+|[\s\-–—._,;:]+$)")
_DOUBLE_DASH_RE = re.compile(r"\s*[-–—]\s*[-–—]+\s*")
_MULTI_SPACE_RE = re.compile(r"\s{2,}")


def validate_path_template(template: str) -> tuple[bool, str]:
    """Проверяет шаблон раскладки файлов на безопасность и корректность плейсхолдеров."""
    raw = str(template or "").strip()
    if not raw:
        return False, "Path template must not be empty"
    norm = raw.replace("\\", "/")
    if norm.startswith("/") or re.match(r"^[A-Za-z]:", norm):
        return False, "Path template must be relative"
    segments = [seg.strip() for seg in norm.split("/") if seg.strip()]
    if not segments:
        return False, "Path template must contain at least one segment"
    for seg in segments:
        if seg in (".", "..") or ".." in seg:
            return False, "Path template must not contain parent directory traversal"
    placeholders = _PLACEHOLDER_RE.findall(norm)
    unknown = sorted({p.lower() for p in placeholders if p.lower() not in ALLOWED_PATH_PLACEHOLDERS})
    if unknown:
        return False, f"Unknown placeholder(s): {', '.join(unknown)}"
    if "{" in _PLACEHOLDER_RE.sub("", norm) or "}" in _PLACEHOLDER_RE.sub("", norm):
        return False, "Unbalanced braces in path template"
    return True, ""


def _build_template_values(book: RemoteBook, ext_format: str = "") -> dict[str, str]:
    meta = book.to_organizer_meta()
    serno_raw = (book.series_index or "").strip()
    if serno_raw.isdigit() and int(serno_raw) > 0:
        serno_padded = f"{int(serno_raw):02d}"
    elif serno_raw and serno_raw != "0":
        serno_padded = serno_raw
    else:
        serno_padded = ""

    author_primary = book.authors[0] if book.authors else ""
    author_display = book.author_display or author_primary
    return {
        "author": author_display,
        "author_last": meta.get("last") or author_primary,
        "author_first": meta.get("first") or "",
        "author_middle": meta.get("mid") or "",
        "series": book.series,
        "serno": serno_padded,
        "serno_raw": serno_raw if (serno_raw and serno_raw != "0") else "",
        "title": book.title,
        "format": str(ext_format or "").strip().lower().lstrip("."),
        "remote_id": book.remote_id,
        "year": book.year,
    }


def _render_segment(segment_tpl: str, values: dict[str, str]) -> str:
    """Рендерит один сегмент пути, аккуратно убирая висячие разделители вокруг пустых плейсхолдеров."""
    has_placeholder = bool(_PLACEHOLDER_RE.search(segment_tpl))
    any_non_empty = False

    def _replace(match: re.Match[str]) -> str:
        nonlocal any_non_empty
        key = match.group(1).lower()
        val = str(values.get(key, "") or "").strip()
        if val:
            any_non_empty = True
        return val

    rendered = _PLACEHOLDER_RE.sub(_replace, segment_tpl)
    if has_placeholder and not any_non_empty:
        return ""
    rendered = _DOUBLE_DASH_RE.sub(" - ", rendered)
    rendered = _MULTI_SPACE_RE.sub(" ", rendered).strip()
    rendered = _DANGLING_SEP_RE.sub("", rendered).strip()
    return rendered


def resolve_source_storage_dir(source: LibrarySourceConfig, app_data_dir: str) -> str:
    """Возвращает корневую локальную папку хранения файлов для указанного источника."""
    if source.storage_mode == STORAGE_MODE_CUSTOM and source.custom_dir:
        return os.path.abspath(os.path.expanduser(source.custom_dir))
    base_dir = os.path.abspath(os.path.expanduser(app_data_dir))
    return os.path.join(base_dir, DEFAULT_STORAGE_SUBDIR, sanitize_source_id(source.source_id))


_CD_FILENAME_STAR_RE = re.compile(r"filename\*\s*=\s*(?:UTF-8''|utf-8''|[^']*')([^;\r\n]+)", re.IGNORECASE)
_CD_FILENAME_RE = re.compile(r'filename\s*=\s*"?([^";\r\n]+)"?', re.IGNORECASE)
_URL_EXT_RE = re.compile(r"\.[A-Za-z0-9]{2,6}$")


def extract_filename_from_content_disposition(content_disposition: str) -> str:
    """Безопасно извлекает исходное имя файла из заголовка Content-Disposition."""
    text = str(content_disposition or "").strip()
    if not text:
        return ""
    raw_name = ""
    m_star = _CD_FILENAME_STAR_RE.search(text)
    if m_star:
        raw_name = urllib.parse.unquote(m_star.group(1).strip().strip('"\'')).strip()
    else:
        m_plain = _CD_FILENAME_RE.search(text)
        if m_plain:
            raw_name = m_plain.group(1).strip().strip('"\'').strip()
    if not raw_name:
        return ""
    clean = raw_name.replace("\\", "/").split("/")[-1].strip()
    if clean in ("", ".", ".."):
        return ""
    return clean


def extract_filename_from_url(url: str) -> str:
    """Извлекает имя файла с расширением из пути URL (игнорируя конечные сегменты API вроде /download)."""
    raw_url = str(url or "").strip()
    if not raw_url:
        return ""
    path = urllib.parse.urlsplit(raw_url).path or ""
    last_seg = urllib.parse.unquote(path.rstrip("/").split("/")[-1]).strip()
    if not last_seg or last_seg in (".", ".."):
        return ""
    last_seg = last_seg.replace("\\", "/").split("/")[-1].strip()
    if not last_seg or last_seg in (".", ".."):
        return ""
    stem, ext = split_ebook_ext(last_seg)
    if ext and stem:
        return last_seg
    if _URL_EXT_RE.search(last_seg) and not last_seg.startswith("."):
        return last_seg
    return ""


def get_book_original_filename(book: RemoteBook, fmt: str = "") -> str:
    """Возвращает известное исходное имя файла книги (из метаданных провайдера, локального пути или URL)."""
    norm_fmt = str(fmt or "").strip().lower().lstrip(".")
    extra = _parse_extra_dict(book.extra_json)
    orig_map = extra.get("original_filenames")
    if isinstance(orig_map, dict) and orig_map:
        if norm_fmt:
            for cand_fmt in expand_equivalent_formats(norm_fmt):
                val = str(orig_map.get(cand_fmt) or "").strip()
                if val:
                    return val
        else:
            for val in orig_map.values():
                sval = str(val or "").strip()
                if sval:
                    return sval
    if book.local_path:
        base = os.path.basename(str(book.local_path).strip())
        if base:
            return base
    if book.download_urls:
        if norm_fmt:
            for cand_fmt in expand_equivalent_formats(norm_fmt):
                url = book.download_urls.get(cand_fmt)
                if url:
                    from_url = extract_filename_from_url(url)
                    if from_url:
                        return from_url
        else:
            for url in book.download_urls.values():
                from_url = extract_filename_from_url(url)
                if from_url:
                    return from_url
    return ""


def _extract_original_stem(original_filename: str | None) -> str:
    raw = str(original_filename or "").strip()
    if not raw:
        return ""
    base = raw.replace("\\", "/").split("/")[-1].strip()
    if not base or base in (".", ".."):
        return ""
    stem, _ext = split_ebook_ext(base)
    return stem.strip()


def normalize_ebook_ext(ext_or_format: str) -> str:
    """Нормализует расширение книги к виду '.fb2', '.fb2.zip', '.epub'."""
    clean = str(ext_or_format or "").strip().lower().lstrip(".")
    if not clean:
        return ".fb2"
    return f".{clean}"


def render_book_relative_path(
    book: RemoteBook,
    ext_or_format: str = "fb2",
    *,
    path_template: str = DEFAULT_PATH_TEMPLATE,
    filename_mode: str = "template",
    filename_tokens: Sequence[dict] | None = None,
    original_filename: str | None = None,
    app_filename_mode: str = "",
) -> tuple[list[str], str, str]:
    """Вычисляет (подпапки, имя_файла_без_расширения, расширение) для книги."""
    ext = normalize_ebook_ext(ext_or_format)
    fmt_clean = ext.lstrip(".")

    if filename_mode == FILENAME_MODE_ORIGINAL:
        stem_raw = _extract_original_stem(original_filename) or book.title or book.remote_id or "book"
        stem = _sanitize_fs_component(stem_raw, fallback="book", max_len=120)
        return [], stem, ext

    ok, _ = validate_path_template(path_template)
    tpl = path_template if ok else DEFAULT_PATH_TEMPLATE
    values = _build_template_values(book, ext_format=fmt_clean)

    raw_segments = [seg.strip() for seg in tpl.replace("\\", "/").split("/") if seg.strip()]
    dir_tpls = raw_segments[:-1]
    file_tpl = raw_segments[-1] if raw_segments else "{title}"

    sub_parts: list[str] = []
    for seg_tpl in dir_tpls:
        rendered = _render_segment(seg_tpl, values)
        if not rendered:
            # Если плейсхолдер {author} пуст — подставляем понятную папку, а пустую серию пропускаем
            if "{author" in seg_tpl.lower():
                rendered = "Unknown Author"
            else:
                continue
        sub_parts.append(_sanitize_fs_component(rendered, fallback="Unknown", max_len=96))

    if filename_mode == FILENAME_MODE_SETTINGS and str(app_filename_mode or "").strip().lower() == "keep":
        stem_raw = _extract_original_stem(original_filename) or book.title or book.remote_id or "book"
    elif filename_mode == FILENAME_MODE_SETTINGS and filename_tokens:
        stem_raw = render_filename_from_tokens(filename_tokens, book.to_organizer_meta(), fmt_clean)
    else:
        stem_raw = _render_segment(file_tpl, values)
        if not stem_raw:
            stem_raw = book.title or book.remote_id or "book"
    stem = _sanitize_fs_component(stem_raw, fallback="book", max_len=120)
    return sub_parts, stem, ext


def build_book_target_path(
    book: RemoteBook,
    root_dir: str,
    ext_or_format: str = "fb2",
    *,
    path_template: str = DEFAULT_PATH_TEMPLATE,
    filename_mode: str = "template",
    filename_tokens: Sequence[dict] | None = None,
    original_filename: str | None = None,
    app_filename_mode: str = "",
    platform_name: str | None = None,
    max_path: int = WIN_SAFE_PATH_LIMIT,
) -> str:
    """Строит полный безопасный путь назначения внутри root_dir с учётом Windows MAX_PATH."""
    abs_root = os.path.abspath(root_dir)
    sub_parts, stem, ext = render_book_relative_path(
        book,
        ext_or_format=ext_or_format,
        path_template=path_template,
        filename_mode=filename_mode,
        filename_tokens=filename_tokens,
        original_filename=original_filename,
        app_filename_mode=app_filename_mode,
    )
    fitted_parts, fitted_stem, _ = fit_windows_path(
        abs_root,
        sub_parts,
        stem,
        ext,
        max_path=max_path,
        platform_name=platform_name,
    )
    target_dir = os.path.join(abs_root, *fitted_parts) if fitted_parts else abs_root
    candidate = os.path.join(target_dir, f"{fitted_stem}{ext}")
    ensure_within_dir(abs_root, candidate, error_message=f"Target book path escapes root directory: {candidate}")
    return os.path.abspath(candidate)


def resolve_non_colliding_path(
    candidate_path: str,
    root_dir: str,
    *,
    platform_name: str | None = None,
    max_path: int = WIN_SAFE_PATH_LIMIT,
) -> str:
    """Если candidate_path уже занят, подбирает свободное имя с суффиксом ' (2)', соблюдая MAX_PATH."""
    abs_root = os.path.abspath(root_dir)
    abs_cand = os.path.abspath(candidate_path)
    ensure_within_dir(abs_root, abs_cand)
    if not os.path.exists(abs_cand):
        return abs_cand

    parent = os.path.dirname(abs_cand)
    stem, ext = split_ebook_ext(os.path.basename(abs_cand))
    idx = 2
    while True:
        suffix = f" ({idx})"
        _, fitted_stem, _ = fit_windows_path(
            parent,
            (),
            stem,
            f"{suffix}{ext}",
            max_path=max_path,
            platform_name=platform_name,
        )
        next_path = os.path.join(parent, f"{fitted_stem}{suffix}{ext}")
        ensure_within_dir(abs_root, next_path)
        if not os.path.exists(next_path):
            return os.path.abspath(next_path)
        idx += 1


def _has_fts5_support(conn: sqlite3.Connection) -> bool:
    return has_fts5_support(conn, probe_table="_online_fts5_probe")


def _parse_extra_dict(raw: str | None) -> dict:
    if not raw:
        return {}
    try:
        parsed = json.loads(raw)
        return parsed if isinstance(parsed, dict) else {}
    except (ValueError, TypeError):
        return {}


def _pick_primary_local_copy(
    local_files: dict[str, dict],
    preferred_formats: Sequence[str] | None = None,
) -> tuple[str, dict] | None:
    if not local_files:
        return None
    if preferred_formats:
        for raw_fmt in preferred_formats:
            for eq in expand_equivalent_formats(raw_fmt):
                if eq in local_files:
                    return eq, local_files[eq]
    for fmt in DEFAULT_FORMAT_PRIORITY:
        if fmt in local_files:
            return fmt, local_files[fmt]
    first_fmt = next(iter(local_files))
    return first_fmt, local_files[first_fmt]


def _row_to_remote_book(row: sqlite3.Row) -> RemoteBook:
    def _loads_list(raw: str) -> tuple[str, ...]:
        try:
            parsed = json.loads(raw or "[]")
            return tuple(parsed) if isinstance(parsed, list) else ()
        except (ValueError, TypeError):
            return ()

    def _loads_dict(raw: str) -> dict[str, str]:
        try:
            parsed = json.loads(raw or "{}")
            return parsed if isinstance(parsed, dict) else {}
        except (ValueError, TypeError):
            return {}

    return RemoteBook(
        source_id=row["source_id"],
        remote_id=row["remote_id"],
        title=row["title"],
        authors=_loads_list(row["authors_json"]),
        series=row["series"],
        series_index=row["series_index"],
        genres=_loads_list(row["genres_json"]),
        lang=row["lang"],
        annotation=row["annotation"],
        cover_url=row["cover_url"],
        media_type=row["media_type"],
        available_formats=_loads_list(row["available_formats_json"]),
        download_urls=_loads_dict(row["download_urls_json"]),
        is_drm_only=bool(row["is_drm_only"]),
        size_bytes=int(row["size_bytes"] or 0),
        purchased_at=row["purchased_at"],
        year=row["year"],
        local_path=row["local_path"],
        local_format=row["local_format"],
        local_size=int(row["local_size"] or 0),
        local_mtime_ns=int(row["local_mtime_ns"] or 0),
        downloaded_at=float(row["downloaded_at"] or 0.0),
        extra_json=row["extra_json"] or "{}",
    )


class OnlineLibraryCatalogIndex:
    """Пересобираемый SQLite FTS5 кэш-индекс каталогов сетевых библиотек."""

    def __init__(self, db_path: str) -> None:
        self.db_path = os.path.abspath(db_path)
        self._has_fts5: bool | None = None
        self._ensure_schema()

    @contextmanager
    def _connect(self):
        os.makedirs(os.path.dirname(self.db_path) or ".", exist_ok=True)
        conn = sqlite3.connect(self.db_path, timeout=10)
        conn.row_factory = sqlite3.Row
        try:
            conn.execute("PRAGMA busy_timeout = 5000")
            yield conn
        finally:
            conn.close()

    def _ensure_schema(self) -> None:
        with self._connect() as conn:
            conn.execute("PRAGMA journal_mode = WAL")
            conn.execute("CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT)")
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS remote_books (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    source_id TEXT NOT NULL,
                    remote_id TEXT NOT NULL,
                    title TEXT NOT NULL,
                    title_low TEXT NOT NULL,
                    author_display TEXT NOT NULL,
                    author_low TEXT NOT NULL,
                    authors_json TEXT NOT NULL,
                    series TEXT NOT NULL,
                    series_low TEXT NOT NULL,
                    series_index TEXT NOT NULL,
                    serno_num INTEGER NOT NULL,
                    genres_json TEXT NOT NULL,
                    genres_text TEXT NOT NULL,
                    lang TEXT NOT NULL,
                    annotation TEXT NOT NULL,
                    cover_url TEXT NOT NULL,
                    media_type TEXT NOT NULL,
                    available_formats_json TEXT NOT NULL,
                    download_urls_json TEXT NOT NULL,
                    is_drm_only INTEGER NOT NULL,
                    size_bytes INTEGER NOT NULL,
                    purchased_at TEXT NOT NULL,
                    year TEXT NOT NULL,
                    local_path TEXT NOT NULL DEFAULT '',
                    local_format TEXT NOT NULL DEFAULT '',
                    local_size INTEGER NOT NULL DEFAULT 0,
                    local_mtime_ns INTEGER NOT NULL DEFAULT 0,
                    downloaded_at REAL NOT NULL DEFAULT 0.0,
                    extra_json TEXT NOT NULL DEFAULT '{}',
                    updated_at REAL NOT NULL DEFAULT 0.0,
                    UNIQUE(source_id, remote_id)
                )
                """
            )
            conn.execute("CREATE INDEX IF NOT EXISTS idx_rb_source_media ON remote_books(source_id, media_type)")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_rb_source_sort ON remote_books(source_id, author_low, series_low, serno_num, title_low)")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_rb_source_local ON remote_books(source_id, local_path)")

            use_fts5 = _has_fts5_support(conn)
            self._has_fts5 = use_fts5
            if use_fts5:
                conn.execute(
                    """
                    CREATE VIRTUAL TABLE IF NOT EXISTS remote_books_fts USING fts5(
                        author_display, title, series, genres_text,
                        content='remote_books', content_rowid='id',
                        tokenize='unicode61 remove_diacritics 2'
                    )
                    """
                )
            conn.execute(
                "INSERT OR REPLACE INTO meta(key, value) VALUES (?, ?)",
                ("schema_version", ONLINE_CATALOG_SCHEMA_VERSION),
            )
            conn.execute(
                "INSERT OR REPLACE INTO meta(key, value) VALUES (?, ?)",
                ("has_fts5", "1" if use_fts5 else "0"),
            )
            conn.commit()

    def _rebuild_fts(self, conn: sqlite3.Connection) -> None:
        if not self._has_fts5:
            return
        conn.execute("INSERT INTO remote_books_fts(remote_books_fts) VALUES('rebuild')")

    def upsert_books(
        self,
        source_id: str,
        books: Sequence[RemoteBook],
        *,
        prune_missing: bool = False,
    ) -> dict[str, int]:
        """Обновляет каталог источника, сохраняя отметки уже скачанных локальных файлов."""
        sid = sanitize_source_id(source_id)
        now = time.time()
        added = 0
        updated = 0
        removed = 0
        seen_ids: set[str] = set()

        with self._connect() as conn:
            existing_rows = conn.execute(
                "SELECT remote_id, local_path, local_format, local_size, local_mtime_ns, "
                "downloaded_at, extra_json, available_formats_json "
                "FROM remote_books WHERE source_id = ?",
                (sid,),
            ).fetchall()
            existing_map = {r["remote_id"]: dict(r) for r in existing_rows}

            for book in books or ():
                seen_ids.add(book.remote_id)
                prev = existing_map.get(book.remote_id)
                local_path = book.local_path or (prev["local_path"] if prev else "")
                local_format = book.local_format or (prev["local_format"] if prev else "")
                local_size = book.local_size or (int(prev["local_size"]) if prev else 0)
                local_mtime_ns = book.local_mtime_ns or (int(prev["local_mtime_ns"]) if prev else 0)
                downloaded_at = book.downloaded_at or (float(prev["downloaded_at"]) if prev else 0.0)
                merged_extra_json = book.extra_json
                merged_avail_fmts = list(book.available_formats)
                if prev is not None:
                    prev_extra = _parse_extra_dict(prev.get("extra_json"))
                    prev_lf = prev_extra.get("local_files")
                    if isinstance(prev_lf, dict) and prev_lf:
                        new_extra = _parse_extra_dict(book.extra_json)
                        new_lf = new_extra.get("local_files")
                        if isinstance(new_lf, dict) and new_lf:
                            combined_lf = dict(prev_lf)
                            combined_lf.update(new_lf)
                            new_extra["local_files"] = combined_lf
                        else:
                            new_extra["local_files"] = dict(prev_lf)
                        merged_extra_json = json.dumps(new_extra, ensure_ascii=False)
                    if not merged_avail_fmts:
                        try:
                            prev_fmts = json.loads(prev.get("available_formats_json") or "[]")
                            if isinstance(prev_fmts, list) and prev_fmts:
                                merged_avail_fmts = list(prev_fmts)
                        except (ValueError, TypeError):
                            pass

                author_disp = book.author_display
                genres_text = ", ".join(book.genres)
                params = (
                    sid,
                    book.remote_id,
                    book.title,
                    book.title.lower(),
                    author_disp,
                    author_disp.lower(),
                    json.dumps(list(book.authors), ensure_ascii=False),
                    book.series,
                    book.series.lower(),
                    book.series_index,
                    parse_series_index_int(book.series_index),
                    json.dumps(list(book.genres), ensure_ascii=False),
                    genres_text,
                    book.lang,
                    book.annotation,
                    book.cover_url,
                    book.media_type,
                    json.dumps(merged_avail_fmts, ensure_ascii=False),
                    json.dumps(book.download_urls, ensure_ascii=False),
                    1 if book.is_drm_only else 0,
                    int(book.size_bytes or 0),
                    book.purchased_at,
                    book.year,
                    local_path,
                    local_format,
                    local_size,
                    local_mtime_ns,
                    downloaded_at,
                    merged_extra_json,
                    now,
                )
                if prev is None:
                    added += 1
                    conn.execute(
                        """
                        INSERT INTO remote_books (
                            source_id, remote_id, title, title_low, author_display, author_low,
                            authors_json, series, series_low, series_index, serno_num,
                            genres_json, genres_text, lang, annotation, cover_url, media_type,
                            available_formats_json, download_urls_json, is_drm_only, size_bytes,
                            purchased_at, year, local_path, local_format, local_size,
                            local_mtime_ns, downloaded_at, extra_json, updated_at
                        ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                        """,
                        params,
                    )
                else:
                    updated += 1
                    conn.execute(
                        """
                        UPDATE remote_books SET
                            title = ?, title_low = ?, author_display = ?, author_low = ?,
                            authors_json = ?, series = ?, series_low = ?, series_index = ?, serno_num = ?,
                            genres_json = ?, genres_text = ?, lang = ?, annotation = ?, cover_url = ?,
                            media_type = ?, available_formats_json = ?, download_urls_json = ?,
                            is_drm_only = ?, size_bytes = ?, purchased_at = ?, year = ?,
                            local_path = ?, local_format = ?, local_size = ?, local_mtime_ns = ?,
                            downloaded_at = ?, extra_json = ?, updated_at = ?
                        WHERE source_id = ? AND remote_id = ?
                        """,
                        params[2:] + (sid, book.remote_id),
                    )

            if prune_missing:
                missing_ids = [rid for rid in existing_map if rid not in seen_ids]
                for start in range(0, len(missing_ids), 400):
                    chunk = missing_ids[start : start + 400]
                    placeholders = ",".join("?" for _ in chunk)
                    cur = conn.execute(
                        f"DELETE FROM remote_books WHERE source_id = ? AND remote_id IN ({placeholders})",
                        [sid] + chunk,
                    )
                    removed += cur.rowcount

            self._rebuild_fts(conn)
            conn.commit()
        return {"added": added, "updated": updated, "removed": removed}

    def get_book(self, source_id: str, remote_id: str) -> RemoteBook | None:
        sid = sanitize_source_id(source_id)
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM remote_books WHERE source_id = ? AND remote_id = ?",
                (sid, str(remote_id or "").strip()),
            ).fetchone()
            return _row_to_remote_book(row) if row is not None else None

    def get_books_map(self, source_id: str) -> dict[str, RemoteBook]:
        """Возвращает словарь ``{remote_id: RemoteBook}`` для инкрементального пересканирования."""
        sid = sanitize_source_id(source_id)
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM remote_books WHERE source_id = ?",
                (sid,),
            ).fetchall()
            return {row["remote_id"]: _row_to_remote_book(row) for row in rows}

    def mark_downloaded(
        self,
        source_id: str,
        remote_id: str,
        local_path: str,
        local_format: str,
        *,
        local_size: int | None = None,
        local_mtime_ns: int | None = None,
        available_formats: Sequence[str] | None = None,
    ) -> bool:
        sid = sanitize_source_id(source_id)
        rid = str(remote_id or "").strip()
        abs_path = os.path.abspath(local_path)
        norm_fmt = str(local_format or "").strip().lower().lstrip(".")
        size_val = local_size
        mtime_val = local_mtime_ns
        if (size_val is None or mtime_val is None) and os.path.isfile(abs_path):
            try:
                st = os.stat(abs_path)
                if size_val is None:
                    size_val = st.st_size
                if mtime_val is None:
                    mtime_val = st.st_mtime_ns
            except OSError:
                pass
        clean_size = max(0, int(size_val or 0))
        clean_mtime = max(0, int(mtime_val or 0))
        now_ts = time.time()
        with self._connect() as conn:
            row = conn.execute(
                "SELECT local_path, local_format, local_size, local_mtime_ns, downloaded_at, "
                "extra_json, available_formats_json "
                "FROM remote_books WHERE source_id = ? AND remote_id = ?",
                (sid, rid),
            ).fetchone()
            if row is None:
                return False
            extra = _parse_extra_dict(row["extra_json"])
            local_files = extra.get("local_files")
            if not isinstance(local_files, dict):
                local_files = {}
            else:
                local_files = dict(local_files)
            prev_lp = str(row["local_path"] or "").strip()
            prev_lf = str(row["local_format"] or "").strip().lower().lstrip(".")
            if prev_lp and prev_lf and prev_lf not in local_files:
                local_files[prev_lf] = {
                    "path": prev_lp,
                    "size": max(0, int(row["local_size"] or 0)),
                    "mtime_ns": max(0, int(row["local_mtime_ns"] or 0)),
                    "downloaded_at": max(0.0, float(row["downloaded_at"] or 0.0)),
                }
            if norm_fmt:
                local_files[norm_fmt] = {
                    "path": abs_path,
                    "size": clean_size,
                    "mtime_ns": clean_mtime,
                    "downloaded_at": now_ts,
                }
            extra["local_files"] = local_files
            new_extra_json = json.dumps(extra, ensure_ascii=False)

            avail_json = row["available_formats_json"] or "[]"
            if available_formats:
                try:
                    existing_avail = json.loads(avail_json)
                    if not isinstance(existing_avail, list):
                        existing_avail = []
                except (ValueError, TypeError):
                    existing_avail = []
                merged_avail = list(
                    dict.fromkeys(
                        str(f or "").strip().lower().lstrip(".")
                        for f in (*existing_avail, *available_formats)
                        if str(f or "").strip()
                    )
                )
                avail_json = json.dumps(merged_avail, ensure_ascii=False)

            cur = conn.execute(
                """
                UPDATE remote_books
                SET local_path = ?, local_format = ?, local_size = ?, local_mtime_ns = ?,
                    downloaded_at = ?, extra_json = ?, available_formats_json = ?
                WHERE source_id = ? AND remote_id = ?
                """,
                (
                    abs_path,
                    norm_fmt,
                    clean_size,
                    clean_mtime,
                    now_ts,
                    new_extra_json,
                    avail_json,
                    sid,
                    rid,
                ),
            )
            conn.commit()
            return cur.rowcount > 0

    def clear_local_copy(self, source_id: str, remote_id: str) -> bool:
        sid = sanitize_source_id(source_id)
        rid = str(remote_id or "").strip()
        with self._connect() as conn:
            row = conn.execute(
                "SELECT extra_json FROM remote_books WHERE source_id = ? AND remote_id = ?",
                (sid, rid),
            ).fetchone()
            if row is None:
                return False
            extra = _parse_extra_dict(row["extra_json"])
            extra.pop("local_files", None)
            new_extra_json = json.dumps(extra, ensure_ascii=False)
            cur = conn.execute(
                """
                UPDATE remote_books
                SET local_path = '', local_format = '', local_size = 0, local_mtime_ns = 0,
                    downloaded_at = 0.0, extra_json = ?
                WHERE source_id = ? AND remote_id = ?
                """,
                (new_extra_json, sid, rid),
            )
            conn.commit()
            return cur.rowcount > 0

    def verify_local_files(self, source_id: str) -> dict[str, int]:
        """Проверяет фактическое наличие скачанных файлов на диске и сбрасывает устаревшие пути."""
        sid = sanitize_source_id(source_id)
        present = 0
        cleared = 0
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT id, local_path, local_format, local_size, local_mtime_ns, downloaded_at, extra_json "
                'FROM remote_books WHERE source_id = ? AND (local_path != \'\' OR extra_json LIKE \'%"local_files"%\')',
                (sid,),
            ).fetchall()
            updates: list[tuple[str, str, int, int, float, str, int]] = []
            for r in rows:
                extra = _parse_extra_dict(r["extra_json"])
                raw_lf = extra.get("local_files")
                had_lf = isinstance(raw_lf, dict) and bool(raw_lf)
                alive_lf: dict[str, dict] = {}
                changed = False
                if isinstance(raw_lf, dict):
                    for k, v in raw_lf.items():
                        fmt_k = str(k or "").strip().lower().lstrip(".")
                        p = str(v.get("path") if isinstance(v, dict) else (v if isinstance(v, str) else "")).strip()
                        if fmt_k and p and os.path.isfile(p):
                            alive_lf[fmt_k] = (
                                dict(v)
                                if isinstance(v, dict)
                                else {"path": p, "size": 0, "mtime_ns": 0, "downloaded_at": 0.0}
                            )
                        else:
                            changed = True
                lp = str(r["local_path"] or "").strip()
                lf = str(r["local_format"] or "").strip().lower().lstrip(".")
                lp_alive = bool(lp and os.path.isfile(lp))
                if lp_alive:
                    if lf and lf not in alive_lf:
                        alive_lf[lf] = {
                            "path": lp,
                            "size": max(0, int(r["local_size"] or 0)),
                            "mtime_ns": max(0, int(r["local_mtime_ns"] or 0)),
                            "downloaded_at": max(0.0, float(r["downloaded_at"] or 0.0)),
                        }
                    present += 1
                    if changed:
                        extra["local_files"] = alive_lf
                        updates.append(
                            (
                                lp,
                                lf,
                                int(r["local_size"] or 0),
                                int(r["local_mtime_ns"] or 0),
                                float(r["downloaded_at"] or 0.0),
                                json.dumps(extra, ensure_ascii=False),
                                int(r["id"]),
                            )
                        )
                elif alive_lf:
                    picked = _pick_primary_local_copy(alive_lf)
                    assert picked is not None
                    new_fmt, new_info = picked
                    extra["local_files"] = alive_lf
                    present += 1
                    updates.append(
                        (
                            str(new_info.get("path") or ""),
                            new_fmt,
                            max(0, int(new_info.get("size") or 0)),
                            max(0, int(new_info.get("mtime_ns") or 0)),
                            max(0.0, float(new_info.get("downloaded_at") or 0.0)),
                            json.dumps(extra, ensure_ascii=False),
                            int(r["id"]),
                        )
                    )
                else:
                    if lp or had_lf:
                        extra.pop("local_files", None)
                        cleared += 1
                        updates.append(
                            ("", "", 0, 0, 0.0, json.dumps(extra, ensure_ascii=False), int(r["id"]))
                        )
            if updates:
                conn.executemany(
                    "UPDATE remote_books SET local_path = ?, local_format = ?, local_size = ?, "
                    "local_mtime_ns = ?, downloaded_at = ?, extra_json = ? WHERE id = ?",
                    updates,
                )
                conn.commit()
        return {"present": present, "cleared": cleared}

    def find_owner_remote_id_by_path(self, source_id: str, abs_path: str) -> str:
        """Возвращает remote_id книги, которой уже принадлежит указанный локальный файл, или ''."""
        raw_path = str(abs_path or "").strip()
        if not raw_path:
            return ""
        target_norm = os.path.normcase(os.path.abspath(raw_path))
        sid = sanitize_source_id(source_id)
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT remote_id, local_path, extra_json FROM remote_books "
                'WHERE source_id = ? AND (local_path != \'\' OR extra_json LIKE \'%"local_files"%\')',
                (sid,),
            ).fetchall()
            for r in rows:
                lp = str(r["local_path"] or "").strip()
                if lp and os.path.normcase(os.path.abspath(lp)) == target_norm:
                    return str(r["remote_id"] or "")
                extra = _parse_extra_dict(r["extra_json"])
                raw_lf = extra.get("local_files")
                if isinstance(raw_lf, dict):
                    for entry in raw_lf.values():
                        p = str(
                            entry.get("path") if isinstance(entry, dict) else (entry if isinstance(entry, str) else "")
                        ).strip()
                        if p and os.path.normcase(os.path.abspath(p)) == target_norm:
                            return str(r["remote_id"] or "")
        return ""

    def reconcile_existing_files(
        self,
        source: LibrarySourceConfig,
        storage_root: str,
        *,
        filename_tokens: Sequence[dict] | None = None,
        app_filename_mode: str = "",
    ) -> int:
        """Привязывает к каталогу уже существующие в целевой папке непустые файлы книг (все форматы)."""
        root = os.path.abspath(str(storage_root or "").strip())
        if not root or not os.path.isdir(root):
            return 0
        sid = sanitize_source_id(source.source_id)
        path_template = source.path_template or DEFAULT_PATH_TEMPLATE
        filename_mode = source.filename_mode
        app_fn_mode = str(app_filename_mode or "").strip().lower()
        uses_original = filename_mode == FILENAME_MODE_ORIGINAL or (
            filename_mode == FILENAME_MODE_SETTINGS and app_fn_mode == "keep"
        )
        pref_formats = tuple(source.format_priority or DEFAULT_FORMAT_PRIORITY)
        now_ts = time.time()
        updates: list[tuple[str, str, int, int, float, str, int]] = []

        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT * FROM remote_books
                WHERE source_id = ? AND is_drm_only = 0
                """,
                (sid,),
            ).fetchall()
            for r in rows:
                book = _row_to_remote_book(r)
                extra = _parse_extra_dict(r["extra_json"])
                raw_lf = extra.get("local_files")
                local_files: dict[str, dict] = dict(raw_lf) if isinstance(raw_lf, dict) else {}
                if book.local_path and book.local_format and book.local_format not in local_files:
                    if os.path.isfile(book.local_path):
                        local_files[book.local_format] = {
                            "path": book.local_path,
                            "size": book.local_size,
                            "mtime_ns": book.local_mtime_ns,
                            "downloaded_at": book.downloaded_at,
                        }

                candidates: list[str] = []
                seen: set[str] = set()
                for raw_fmt in (*pref_formats, *(book.available_formats or ()), "fb2.zip", "fb2", "fb3", "epub"):
                    nf = str(raw_fmt or "").strip().lower().lstrip(".")
                    if not nf:
                        continue
                    for item in expand_equivalent_formats(nf):
                        if item not in seen:
                            seen.add(item)
                            candidates.append(item)

                found_new = False
                for cand_fmt in candidates:
                    if cand_fmt in local_files and os.path.isfile(str(local_files[cand_fmt].get("path") or "")):
                        continue
                    orig_fname = get_book_original_filename(book, cand_fmt) if uses_original else ""
                    if uses_original and not orig_fname:
                        continue
                    cand_path = build_book_target_path(
                        book,
                        root,
                        ext_or_format=cand_fmt,
                        path_template=path_template,
                        filename_mode=filename_mode,
                        filename_tokens=filename_tokens,
                        original_filename=orig_fname,
                        app_filename_mode=app_fn_mode,
                    )
                    try:
                        if os.path.isfile(cand_path):
                            st = os.stat(cand_path)
                            if st.st_size > 0:
                                local_files[cand_fmt] = {
                                    "path": os.path.abspath(cand_path),
                                    "size": int(st.st_size),
                                    "mtime_ns": int(getattr(st, "st_mtime_ns", int(st.st_mtime * 1_000_000_000))),
                                    "downloaded_at": now_ts,
                                }
                                found_new = True
                    except OSError:
                        continue

                if found_new and local_files:
                    picked = _pick_primary_local_copy(local_files, preferred_formats=pref_formats)
                    assert picked is not None
                    prim_fmt, prim_info = picked
                    extra["local_files"] = local_files
                    updates.append(
                        (
                            str(prim_info.get("path") or ""),
                            prim_fmt,
                            max(0, int(prim_info.get("size") or 0)),
                            max(0, int(prim_info.get("mtime_ns") or 0)),
                            max(0.0, float(prim_info.get("downloaded_at") or now_ts)),
                            json.dumps(extra, ensure_ascii=False),
                            int(r["id"]),
                        )
                    )

            if updates:
                conn.executemany(
                    """
                    UPDATE remote_books
                    SET local_path = ?, local_format = ?, local_size = ?,
                        local_mtime_ns = ?, downloaded_at = ?, extra_json = ?
                    WHERE id = ?
                    """,
                    updates,
                )
                conn.commit()
        return len(updates)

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
                            "items": [_row_to_remote_book(r) for r in rows],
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
                "items": [_row_to_remote_book(r) for r in rows],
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
            return _row_to_remote_book(row) if row is not None else None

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
                            "items": [(int(r["id"]), _row_to_remote_book(r)) for r in rows],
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
                "items": [(int(r["id"]), _row_to_remote_book(r)) for r in rows],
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
                        found.append((int(r["id"]), _row_to_remote_book(r)))
        found.sort(key=lambda pair: (pair[1].author_display.lower(), pair[1].title.lower()))
        return found

    def delete_books(self, source_id: str, remote_ids: Sequence[str]) -> int:
        """Удаляет указанные записи книг источника из индекса и перестраивает FTS."""
        sid = sanitize_source_id(source_id)
        unique_ids = list(
            dict.fromkeys(str(r or "").strip() for r in (remote_ids or ()) if str(r or "").strip())
        )
        if not unique_ids:
            return 0
        removed = 0
        with self._connect() as conn:
            for start in range(0, len(unique_ids), 400):
                chunk = unique_ids[start : start + 400]
                placeholders = ",".join("?" for _ in chunk)
                cur = conn.execute(
                    f"DELETE FROM remote_books WHERE source_id = ? AND remote_id IN ({placeholders})",
                    [sid] + chunk,
                )
                removed += cur.rowcount
            if removed:
                self._rebuild_fts(conn)
                conn.commit()
        return removed

    def delete_source(self, source_id: str) -> int:
        sid = sanitize_source_id(source_id)
        with self._connect() as conn:
            cur = conn.execute("DELETE FROM remote_books WHERE source_id = ?", (sid,))
            self._rebuild_fts(conn)
            conn.commit()
            return cur.rowcount
