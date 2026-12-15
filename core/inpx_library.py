"""Локальная библиотека книг в формате INPX с быстрым SQLite FTS5 кэш-индексом."""

import os
import sqlite3
import tempfile
import threading
import weakref
import zipfile
from contextlib import contextmanager

from core.fs_utils import atomic_replace
from core.inpx_parser import (
    _LANG_CODE_RE,
    DEFAULT_INP_FIELDS,
    MAX_INPX_ENTRY_BYTES,
    MAX_INPX_TOTAL_UNCOMPRESSED_BYTES,
    _iter_zip_entry_lines,
    _parse_collection_and_version,
    _parse_int_clamped,
    _parse_serno_int,
    _parse_size_int,
    _parse_structure_info,
    _split_inpx_authors,
    _split_inpx_genres,
    build_inpx_library_meta,
    load_book_preview_details,
    resolve_book_source,
    resolve_book_sources,
)
from core.inpx_queries import (
    MAX_INPX_LANGUAGES,
    MAX_INPX_SEARCH_LIMIT,
    _InpxQueryMixin,
    _prefix_range_clause,
)
from core.logger import get_logger
from core.sqlite_utils import has_fts5_support as _has_fts5_support
from core.zip_security import ZipReadBudget, validate_zip_entries_count

logger = get_logger("inpx_library")

INPX_CACHE_SCHEMA_VERSION = "5"
INPX_SUPPORTED_EXTS = frozenset({"fb2", "cbz", "cbr"})

__all__ = [
    "DEFAULT_INP_FIELDS",
    "INPX_CACHE_SCHEMA_VERSION",
    "InpxLibraryIndex",
    "MAX_INPX_ENTRY_BYTES",
    "MAX_INPX_LANGUAGES",
    "MAX_INPX_SEARCH_LIMIT",
    "MAX_INPX_TOTAL_UNCOMPRESSED_BYTES",
    "_prefix_range_clause",
    "_split_inpx_authors",
    "build_inpx_library_meta",
    "load_book_preview_details",
    "resolve_book_source",
    "resolve_book_sources",
]


class _DbSwapCoordinator:
    """Координирует read-only чтения и атомарную подмену одного и того же файла SQLite."""

    def __init__(self):
        self._lock = threading.Lock()
        self._cond = threading.Condition(self._lock)
        self._active_readers = 0
        self._swapping = False
        self._instances = weakref.WeakSet()

    def register(self, index_obj):
        with self._lock:
            self._instances.add(index_obj)

    def acquire_reader(self, timeout=5.0):
        with self._cond:
            if not self._cond.wait_for(lambda: not self._swapping, timeout=timeout):
                raise TimeoutError("Timed out waiting for INPX DB swap")
            self._active_readers += 1

    def release_reader(self):
        with self._cond:
            self._active_readers = max(0, self._active_readers - 1)
            if self._active_readers == 0:
                self._cond.notify_all()

    @contextmanager
    def exclusive_swap(self, timeout=5.0):
        with self._cond:
            if not self._cond.wait_for(lambda: not self._swapping, timeout=timeout):
                logger.warning(
                    "Таймаут (%.1fs) ожидания завершения параллельной подмены БД INPX",
                    float(timeout),
                )
                raise TimeoutError("Timed out waiting for concurrent INPX DB swap")
            self._swapping = True
            if not self._cond.wait_for(lambda: self._active_readers == 0, timeout=timeout):
                active = self._active_readers
                self._swapping = False
                self._cond.notify_all()
                logger.warning(
                    "Таймаут (%.1fs) ожидания завершения активных читателей БД INPX (%d); подмена отменена",
                    float(timeout),
                    active,
                )
                raise TimeoutError(f"Timed out waiting for {active} active INPX DB reader(s)")
            instances = list(self._instances)
        try:
            for inst in instances:
                inst.close(timeout=timeout)
            yield
        finally:
            with self._cond:
                self._swapping = False
                self._cond.notify_all()


_DB_COORDINATORS_LOCK = threading.Lock()
_DB_COORDINATORS = {}


def _get_db_coordinator(db_path):
    key = os.path.normcase(os.path.abspath(db_path))
    with _DB_COORDINATORS_LOCK:
        coord = _DB_COORDINATORS.get(key)
        if coord is None:
            coord = _DbSwapCoordinator()
            _DB_COORDINATORS[key] = coord
        return coord


class InpxLibraryIndex(_InpxQueryMixin):
    """Управляет SQLite FTS5 кэш-индексом для локального INPX-файла."""

    def __init__(self, db_path):
        self.db_path = os.path.abspath(db_path)
        self._ro_lock = threading.Lock()
        self._ro_cond = threading.Condition(self._ro_lock)
        self._active_readers = 0
        self._ro_conns = {}  # thread_ident -> (sqlite3.Connection, (mtime_ns, size) | None)
        self._swap_coord = _get_db_coordinator(self.db_path)
        self._swap_coord.register(self)

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        self.close()
        return False

    def __del__(self):
        self.close()

    def close(self, timeout=5.0):
        """Закрывает все кэшированные read-only соединения SQLite после завершения активных чтений (важно для Windows)."""
        with self._ro_cond:
            if not self._ro_cond.wait_for(lambda: self._active_readers == 0, timeout=timeout):
                logger.warning(
                    "InpxLibraryIndex.close: активные читатели (%d) не завершились за %.1fs; кэшированные соединения оставлены открытыми",
                    self._active_readers,
                    float(timeout),
                )
                return False
            conns = [entry[0] for entry in self._ro_conns.values()]
            self._ro_conns.clear()
        for conn in conns:
            if conn is not None:
                try:
                    conn.close()
                except sqlite3.Error:
                    pass
        return True

    def _create_readonly_connection(self):
        # check_same_thread=False используется исключительно для безопасного close() из другого потока,
        # тогда как каждое соединение закреплено за своим thread_ident.
        conn = sqlite3.connect(self.db_path, timeout=10, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        # Прогрев read-only соединения: memory-mapped I/O (128 МБ) и кэш страниц в ОЗУ (16 МБ)
        for pragma in (
            "PRAGMA query_only = ON",
            "PRAGMA temp_store = MEMORY",
            "PRAGMA cache_size = -16000",
            "PRAGMA mmap_size = 134217728",
        ):
            try:
                conn.execute(pragma)
            except sqlite3.Error:
                pass
        return conn

    @contextmanager
    def _open_readonly(self):
        """Выдаёт read-only соединение без утечек в короткоживущих потоках и без гонки с close()."""
        is_main = threading.current_thread() is threading.main_thread()
        self._swap_coord.acquire_reader()
        with self._ro_cond:
            self._active_readers += 1
        conn = None
        ephemeral = not is_main
        try:
            if is_main:
                conn = self._connect(readonly=True)
            else:
                conn = self._create_readonly_connection()
            yield conn
        finally:
            if conn is not None:
                should_close = ephemeral
                if not should_close:
                    tid = threading.get_ident()
                    with self._ro_lock:
                        cached_entry = self._ro_conns.get(tid)
                        should_close = cached_entry is None or cached_entry[0] is not conn
                if should_close:
                    try:
                        conn.close()
                    except sqlite3.Error:
                        pass
            with self._ro_cond:
                self._active_readers = max(0, self._active_readers - 1)
                if self._active_readers == 0:
                    self._ro_cond.notify_all()
            self._swap_coord.release_reader()

    def _connect(self, readonly=False):
        if readonly and os.path.isfile(self.db_path):
            try:
                st = os.stat(self.db_path)
                sig = (st.st_mtime_ns, st.st_size)
            except OSError:
                sig = None
            tid = threading.get_ident()
            stale_conns = []
            live_tids = {t.ident for t in threading.enumerate()}
            with self._ro_lock:
                for dead_tid in [k for k in list(self._ro_conns.keys()) if k != tid and k not in live_tids]:
                    stale_conns.append(self._ro_conns.pop(dead_tid)[0])
                entry = self._ro_conns.get(tid)
                if entry is not None and entry[1] == sig:
                    conn = entry[0]
                else:
                    if entry is not None:
                        stale_conns.append(self._ro_conns.pop(tid)[0])
                    conn = None
            for sc in stale_conns:
                if sc is not None:
                    try:
                        sc.close()
                    except sqlite3.Error:
                        pass
            if conn is not None:
                return conn
            conn = self._create_readonly_connection()
            with self._ro_lock:
                prev = self._ro_conns.get(tid)
                self._ro_conns[tid] = (conn, sig)
            if prev is not None and prev[0] is not conn:
                try:
                    prev[0].close()
                except sqlite3.Error:
                    pass
            return conn
        os.makedirs(os.path.dirname(self.db_path) or ".", exist_ok=True)
        conn = sqlite3.connect(self.db_path, timeout=10)
        conn.row_factory = sqlite3.Row
        return conn

    def get_meta(self):
        if not os.path.isfile(self.db_path):
            return {}
        try:
            with self._open_readonly() as conn:
                rows = conn.execute("SELECT key, value FROM meta").fetchall()
                return {r["key"]: r["value"] for r in rows}
        except sqlite3.Error:
            return {}

    def needs_reindex(self, inpx_path, compilations_path=""):
        if not inpx_path or not os.path.isfile(inpx_path):
            return False
        meta = self.get_meta()
        if not meta or meta.get("schema_version") != INPX_CACHE_SCHEMA_VERSION:
            return True
        if os.path.abspath(meta.get("inpx_path", "")) != os.path.abspath(inpx_path):
            return True
        try:
            st = os.stat(inpx_path)
        except OSError:
            return True
        if (
            meta.get("inpx_mtime_ns") != str(st.st_mtime_ns)
            or meta.get("inpx_size") != str(st.st_size)
        ):
            return True
        abs_comp = (
            os.path.abspath(os.path.expanduser(str(compilations_path or "").strip()))
            if str(compilations_path or "").strip()
            else ""
        )
        if abs_comp and not os.path.isfile(abs_comp):
            abs_comp = ""
        prev_comp = meta.get("compilations_path", "")
        if abs_comp != prev_comp:
            return True
        if abs_comp:
            try:
                cst = os.stat(abs_comp)
            except OSError:
                return True
            if (
                meta.get("compilations_mtime_ns") != str(cst.st_mtime_ns)
                or meta.get("compilations_size") != str(cst.st_size)
            ):
                return True
        return False

    def build_index(
        self,
        inpx_path,
        progress_callback=None,
        cancel_event=None,
        *,
        compilations_path="",
        seven_zip_path="",
    ):
        """Парсит INPX в изолированный временный SQLite-файл с предвычисленными сводками и атомарно подменяет кэш."""
        if not inpx_path or not os.path.isfile(inpx_path):
            raise FileNotFoundError(f"INPX file not found: {inpx_path}")

        abs_inpx = os.path.abspath(inpx_path)
        st = os.stat(abs_inpx)
        abs_comp = (
            os.path.abspath(os.path.expanduser(str(compilations_path or "").strip()))
            if str(compilations_path or "").strip()
            else ""
        )
        if abs_comp and not os.path.isfile(abs_comp):
            abs_comp = ""
        comp_st = os.stat(abs_comp) if abs_comp else None

        db_dir = os.path.dirname(self.db_path) or "."
        os.makedirs(db_dir, exist_ok=True)
        fd_tmp, tmp_db = tempfile.mkstemp(prefix=".inpx_", suffix=".tmp", dir=db_dir)
        os.close(fd_tmp)

        total_books = 0
        collection_name = ""
        version_str = ""
        use_fts5 = False
        compilations_count = 0

        try:
            with zipfile.ZipFile(abs_inpx, "r") as zf:
                infos = validate_zip_entries_count(zf)
                budget = ZipReadBudget(
                    max_total_bytes=MAX_INPX_TOTAL_UNCOMPRESSED_BYTES,
                    max_entry_bytes=MAX_INPX_ENTRY_BYTES,
                )
                fields = _parse_structure_info(zf, budget=budget)
                field_idx = {name: i for i, name in enumerate(fields)}
                collection_name, version_str = _parse_collection_and_version(zf, budget=budget)
                if not collection_name:
                    collection_name = os.path.splitext(os.path.basename(abs_inpx))[0]

                inp_entries = [
                    info for info in infos
                    if not info.is_dir() and info.filename.lower().endswith(".inp")
                ]
                total_inps = len(inp_entries)

                conn = sqlite3.connect(tmp_db)
                try:
                    conn.execute("PRAGMA synchronous = OFF")
                    conn.execute("PRAGMA journal_mode = OFF")
                    conn.execute("PRAGMA temp_store = MEMORY")
                    conn.execute("CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT)")
                    conn.execute(
                        """
                        CREATE TABLE books (
                            id INTEGER PRIMARY KEY,
                            author TEXT NOT NULL,
                            author_low TEXT NOT NULL,
                            title TEXT NOT NULL,
                            title_low TEXT NOT NULL,
                            series TEXT NOT NULL,
                            series_low TEXT NOT NULL,
                            serno TEXT NOT NULL,
                            serno_num INTEGER NOT NULL,
                            genres TEXT NOT NULL,
                            lang TEXT NOT NULL,
                            size INTEGER NOT NULL,
                            librate INTEGER NOT NULL,
                            file TEXT NOT NULL,
                            ext TEXT NOT NULL,
                            folder TEXT NOT NULL,
                            inp_name TEXT NOT NULL,
                            deleted INTEGER NOT NULL,
                            date TEXT NOT NULL,
                            libid TEXT NOT NULL DEFAULT ''
                        )
                        """
                    )
                    conn.execute(
                        """
                        CREATE TABLE authors (
                            id INTEGER PRIMARY KEY,
                            name TEXT NOT NULL,
                            name_low TEXT NOT NULL UNIQUE,
                            count_active INTEGER NOT NULL,
                            count_all INTEGER NOT NULL
                        )
                        """
                    )
                    conn.execute(
                        """
                        CREATE TABLE series_summary (
                            series_low TEXT PRIMARY KEY,
                            name TEXT NOT NULL,
                            count_active INTEGER NOT NULL,
                            count_all INTEGER NOT NULL
                        )
                        """
                    )
                    conn.execute(
                        """
                        CREATE TABLE genre_summary (
                            genre TEXT PRIMARY KEY,
                            count_active INTEGER NOT NULL,
                            count_all INTEGER NOT NULL
                        )
                        """
                    )
                    conn.execute(
                        """
                        CREATE TABLE lang_summary (
                            lang TEXT PRIMARY KEY,
                            count_active INTEGER NOT NULL,
                            count_all INTEGER NOT NULL
                        )
                        """
                    )
                    conn.execute(
                        """
                        CREATE TABLE book_authors (
                            book_id INTEGER NOT NULL,
                            author_id INTEGER NOT NULL
                        )
                        """
                    )
                    conn.execute(
                        """
                        CREATE TABLE book_genres (
                            book_id INTEGER NOT NULL,
                            genre TEXT NOT NULL
                        )
                        """
                    )
                    conn.execute(
                        """
                        CREATE TABLE compilations (
                            id INTEGER PRIMARY KEY,
                            book_id INTEGER NOT NULL,
                            title TEXT NOT NULL,
                            title_low TEXT NOT NULL,
                            covered INTEGER NOT NULL DEFAULT 0,
                            parts_count INTEGER NOT NULL DEFAULT 0
                        )
                        """
                    )
                    conn.execute(
                        """
                        CREATE TABLE compilation_parts (
                            compilation_id INTEGER NOT NULL,
                            part_no INTEGER NOT NULL,
                            book_id INTEGER NOT NULL
                        )
                        """
                    )

                    idx_author = field_idx.get("AUTHOR")
                    idx_genre = field_idx.get("GENRE")
                    idx_title = field_idx.get("TITLE")
                    idx_series = field_idx.get("SERIES")
                    idx_serno = field_idx.get("SERNO")
                    idx_file = field_idx.get("FILE")
                    idx_size = field_idx.get("SIZE")
                    idx_del = field_idx.get("DEL")
                    idx_ext = field_idx.get("EXT")
                    idx_date = field_idx.get("DATE")
                    idx_folder = field_idx.get("FOLDER")
                    idx_lang = field_idx.get("LANG")
                    idx_librate = field_idx.get("LIBRATE")
                    idx_libid = field_idx.get("LIBID")

                    def _get_col(parts, col_idx):
                        if col_idx is None or col_idx >= len(parts):
                            return ""
                        return parts[col_idx]

                    insert_book_sql = (
                        "INSERT INTO books (id, author, author_low, title, title_low, series, series_low, "
                        "serno, serno_num, genres, lang, size, librate, file, ext, folder, inp_name, deleted, date, libid) "
                        "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)"
                    )
                    insert_ba_sql = "INSERT INTO book_authors (book_id, author_id) VALUES (?, ?)"
                    insert_bg_sql = "INSERT INTO book_genres (book_id, genre) VALUES (?, ?)"

                    # Предвычисляемые счётчики в памяти (для мгновенного отклика левой панели без тяжёлых JOIN)
                    author_map = {}  # name_low -> [author_id, display_name, count_active, count_all]
                    series_map = {}  # series_low -> [display_name, count_active, count_all]
                    genre_map = {}   # genre_code -> [count_active, count_all]
                    lang_map = {}    # lang_code -> [count_active, count_all]
                    next_author_id = 1
                    book_lookup = {}
                    book_titles = {}
                    book_batch = []
                    ba_batch = []
                    bg_batch = []

                    def _flush_batches():
                        if book_batch:
                            conn.executemany(insert_book_sql, book_batch)
                            book_batch.clear()
                        if ba_batch:
                            conn.executemany(insert_ba_sql, ba_batch)
                            ba_batch.clear()
                        if bg_batch:
                            conn.executemany(insert_bg_sql, bg_batch)
                            bg_batch.clear()

                    for inp_pos, info in enumerate(inp_entries, start=1):
                        if cancel_event is not None and cancel_event.is_set():
                            raise InterruptedError("INPX indexing cancelled")
                        inp_stem = os.path.splitext(os.path.basename(info.filename.replace("\\", "/")))[0]
                        if progress_callback:
                            progress_callback(inp_pos, max(1, total_inps), info.filename)

                        for line_no, raw_line in enumerate(_iter_zip_entry_lines(zf, info, budget=budget), start=1):
                            if cancel_event is not None and (line_no & 2047) == 0 and cancel_event.is_set():
                                raise InterruptedError("INPX indexing cancelled")
                            if not raw_line:
                                continue
                            parts = raw_line.split("\x04")
                            ext = (_get_col(parts, idx_ext) or "fb2").strip().lower().lstrip(".")
                            if ext not in INPX_SUPPORTED_EXTS:
                                continue
                            file_stem = _get_col(parts, idx_file).strip()
                            if not file_stem:
                                continue

                            total_books += 1
                            book_id = total_books

                            authors_list = _split_inpx_authors(_get_col(parts, idx_author))
                            author_str = ", ".join(authors_list)
                            title = _get_col(parts, idx_title).strip()
                            series = _get_col(parts, idx_series).strip()
                            series_low = series.lower()
                            serno = _get_col(parts, idx_serno).strip()
                            serno_num = _parse_serno_int(serno)
                            genres_list = _split_inpx_genres(_get_col(parts, idx_genre))
                            genres_str = ", ".join(genres_list)
                            raw_lang = _get_col(parts, idx_lang).strip().lower()
                            lang = raw_lang if _LANG_CODE_RE.match(raw_lang) else ""
                            size_b = _parse_size_int(_get_col(parts, idx_size))
                            librate = _parse_int_clamped(_get_col(parts, idx_librate), min_val=0, max_val=5)
                            folder = _get_col(parts, idx_folder).strip()
                            deleted = 1 if _get_col(parts, idx_del).strip() == "1" else 0
                            is_active = 0 if deleted else 1
                            date_str = _get_col(parts, idx_date).strip()
                            libid_str = _get_col(parts, idx_libid).strip()

                            book_batch.append((
                                book_id, author_str, author_str.lower(), title, title.lower(),
                                series, series_low, serno, serno_num, genres_str, lang,
                                size_b, librate, file_stem, ext, folder, inp_stem, deleted, date_str, libid_str,
                            ))
                            if abs_comp:
                                book_titles[book_id] = title or file_stem
                                raw_fld = (folder or f"{inp_stem}.zip").strip().replace("\\", "/").strip("/").lower()
                                fld_stem = raw_fld
                                for sfx in (".7z", ".zip"):
                                    if fld_stem.endswith(sfx):
                                        fld_stem = fld_stem[: -len(sfx)]
                                        break
                                f_full = f"{file_stem}.{ext}".lower()
                                f_stem_low = file_stem.lower()
                                book_lookup.setdefault((raw_fld, f_full), book_id)
                                book_lookup.setdefault((fld_stem, f_full), book_id)
                                book_lookup.setdefault((fld_stem, f_stem_low), book_id)

                            for a_name in authors_list:
                                a_low = a_name.lower()
                                entry = author_map.get(a_low)
                                if entry is None:
                                    a_id = next_author_id
                                    next_author_id += 1
                                    author_map[a_low] = [a_id, a_name, is_active, 1]
                                else:
                                    a_id = entry[0]
                                    entry[2] += is_active
                                    entry[3] += 1
                                ba_batch.append((book_id, a_id))

                            if series_low:
                                s_entry = series_map.get(series_low)
                                if s_entry is None:
                                    series_map[series_low] = [series, is_active, 1]
                                else:
                                    s_entry[1] += is_active
                                    s_entry[2] += 1

                            for g_code in genres_list:
                                g_entry = genre_map.get(g_code)
                                if g_entry is None:
                                    genre_map[g_code] = [is_active, 1]
                                else:
                                    g_entry[0] += is_active
                                    g_entry[1] += 1
                                bg_batch.append((book_id, g_code))

                            if lang:
                                l_entry = lang_map.get(lang)
                                if l_entry is None:
                                    lang_map[lang] = [is_active, 1]
                                else:
                                    l_entry[0] += is_active
                                    l_entry[1] += 1

                            if len(book_batch) >= 5000:
                                _flush_batches()

                    _flush_batches()

                    if author_map:
                        conn.executemany(
                            "INSERT INTO authors (id, name, name_low, count_active, count_all) VALUES (?, ?, ?, ?, ?)",
                            [(v[0], v[1], k, v[2], v[3]) for k, v in author_map.items()],
                        )
                    if series_map:
                        conn.executemany(
                            "INSERT INTO series_summary (series_low, name, count_active, count_all) VALUES (?, ?, ?, ?)",
                            [(k, v[0], v[1], v[2]) for k, v in series_map.items()],
                        )
                    if genre_map:
                        conn.executemany(
                            "INSERT INTO genre_summary (genre, count_active, count_all) VALUES (?, ?, ?)",
                            [(k, v[0], v[1]) for k, v in genre_map.items()],
                        )
                    if lang_map:
                        conn.executemany(
                            "INSERT INTO lang_summary (lang, count_active, count_all) VALUES (?, ?, ?)",
                            [(k, v[0], v[1]) for k, v in lang_map.items()],
                        )

                    if abs_comp:
                        from core.flibrary_7z import read_flibrary_compilations

                        raw_comps = read_flibrary_compilations(
                            abs_comp,
                            seven_zip_path=seven_zip_path,
                            cancel_event=cancel_event,
                        )

                        def _lookup_book_id(folder_raw, file_raw):
                            f_norm = str(folder_raw or "").strip().replace("\\", "/").strip("/").lower()
                            n_norm = str(file_raw or "").strip().replace("\\", "/").lstrip("/").lower()
                            if not f_norm or not n_norm:
                                return None
                            bid = book_lookup.get((f_norm, n_norm))
                            if bid is not None:
                                return bid
                            f_stem = f_norm
                            for sfx in (".7z", ".zip"):
                                if f_stem.endswith(sfx):
                                    f_stem = f_stem[: -len(sfx)]
                                    break
                            bid = book_lookup.get((f_stem, n_norm))
                            if bid is not None:
                                return bid
                            n_stem = os.path.splitext(n_norm)[0]
                            return book_lookup.get((f_stem, n_stem))

                        comp_rows = []
                        cp_rows = []
                        next_comp_id = 1
                        for c_item in raw_comps:
                            comp_bid = _lookup_book_id(c_item.get("folder"), c_item.get("file"))
                            if comp_bid is None:
                                continue
                            part_pairs = []
                            seen_parts = set()
                            for p in c_item.get("parts") or ():
                                p_bid = _lookup_book_id(p.get("folder"), p.get("file"))
                                if p_bid is None or p_bid in seen_parts:
                                    continue
                                seen_parts.add(p_bid)
                                part_pairs.append((int(p.get("part", 0)), p_bid))
                            if not part_pairs:
                                continue
                            c_title = book_titles.get(comp_bid) or str(c_item.get("file") or "")
                            cid = next_comp_id
                            next_comp_id += 1
                            comp_rows.append(
                                (
                                    cid,
                                    comp_bid,
                                    c_title,
                                    c_title.lower(),
                                    1 if c_item.get("covered") else 0,
                                    len(part_pairs),
                                )
                            )
                            for part_no, p_bid in part_pairs:
                                cp_rows.append((cid, part_no, p_bid))
                        if comp_rows:
                            conn.executemany(
                                "INSERT INTO compilations (id, book_id, title, title_low, covered, parts_count) "
                                "VALUES (?, ?, ?, ?, ?, ?)",
                                comp_rows,
                            )
                            conn.executemany(
                                "INSERT INTO compilation_parts (compilation_id, part_no, book_id) VALUES (?, ?, ?)",
                                cp_rows,
                            )
                            compilations_count = len(comp_rows)

                    if cancel_event is not None and cancel_event.is_set():
                        raise InterruptedError("INPX indexing cancelled")
                    conn.execute("CREATE INDEX idx_books_series_low ON books(series_low)")
                    conn.execute("CREATE INDEX idx_books_libid ON books(libid)")
                    conn.execute("CREATE INDEX idx_books_lang_del ON books(deleted, lang)")
                    conn.execute("CREATE INDEX idx_ba_author ON book_authors(author_id, book_id)")
                    conn.execute("CREATE INDEX idx_ba_book ON book_authors(book_id, author_id)")
                    conn.execute("CREATE INDEX idx_bg_genre ON book_genres(genre, book_id)")
                    conn.execute("CREATE INDEX idx_bg_book ON book_genres(book_id, genre)")
                    conn.execute("CREATE INDEX idx_comp_book ON compilations(book_id)")
                    conn.execute("CREATE INDEX idx_comp_title ON compilations(title_low)")
                    conn.execute("CREATE INDEX idx_cp_comp ON compilation_parts(compilation_id, part_no)")
                    conn.execute("CREATE INDEX idx_cp_book ON compilation_parts(book_id, compilation_id)")

                    if cancel_event is not None and cancel_event.is_set():
                        raise InterruptedError("INPX indexing cancelled")
                    use_fts5 = _has_fts5_support(conn)
                    if use_fts5:
                        conn.execute(
                            """
                            CREATE VIRTUAL TABLE books_fts USING fts5(
                                author, title, series, genres,
                                content='books', content_rowid='id',
                                tokenize='unicode61 remove_diacritics 2'
                            )
                            """
                        )
                        conn.execute(
                            "INSERT INTO books_fts(rowid, author, title, series, genres) "
                            "SELECT id, author, title, series, genres FROM books"
                        )

                    meta_rows = [
                        ("schema_version", INPX_CACHE_SCHEMA_VERSION),
                        ("inpx_path", abs_inpx),
                        ("inpx_mtime_ns", str(st.st_mtime_ns)),
                        ("inpx_size", str(st.st_size)),
                        ("collection_name", collection_name),
                        ("version", version_str),
                        ("total_books", str(total_books)),
                        ("has_fts5", "1" if use_fts5 else "0"),
                        ("compilations_path", abs_comp),
                        ("compilations_mtime_ns", str(comp_st.st_mtime_ns) if comp_st is not None else ""),
                        ("compilations_size", str(comp_st.st_size) if comp_st is not None else ""),
                        ("compilations_count", str(compilations_count)),
                    ]
                    conn.executemany("INSERT INTO meta(key, value) VALUES (?, ?)", meta_rows)
                    conn.execute("ANALYZE")
                    conn.commit()
                finally:
                    conn.close()

            with self._swap_coord.exclusive_swap():
                self.close()
                atomic_replace(tmp_db, self.db_path)
            logger.info(
                "Индекс INPX построен: %s (книг FB2: %d, авторов: %d, серий: %d, сборников: %d, FTS5=%s)",
                abs_inpx, total_books, len(author_map), len(series_map), compilations_count, use_fts5,
            )
            return {
                "inpx_path": abs_inpx,
                "collection_name": collection_name,
                "version": version_str,
                "total_books": total_books,
                "compilations_count": compilations_count,
                "has_fts5": use_fts5,
            }
        except Exception:
            if os.path.exists(tmp_db):
                try:
                    os.remove(tmp_db)
                except OSError:
                    pass
            raise
