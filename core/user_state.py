"""Независимое пользовательское хранилище статусов чтения, заметок и полок (user_state.db)."""

from __future__ import annotations

import csv
import hashlib
import io
import json
import os
import re
import sqlite3
import threading
import unicodedata
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import UTC, datetime

from core.config import atomic_write_text
from core.logger import get_logger

logger = get_logger("user_state")

USER_STATE_SCHEMA_VERSION = 1
USER_STATE_BACKUP_VERSION = 1
VALID_READING_STATUSES = ("want", "reading", "read", "dropped")
DEFAULT_SHELF_COLOR = "#4A90E2"
_HEX_COLOR_RE = re.compile(r"^#[0-9A-Fa-f]{6}$")
CSV_EXPORT_COLUMNS = (
    "Title",
    "Author",
    "Series",
    "SeriesNum",
    "Status",
    "Rating",
    "DateRead",
    "Shelves",
    "Note",
)


def utc_now_iso() -> str:
    """Возвращает текущее UTC-время в формате ISO-8601 (секундная точность)."""
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def normalize_book_text(text: str | None) -> str:
    """Нормализует текст метаданных (NFC, нижний регистр, схлопывание пробелов) для стабильных ключей."""
    if not text:
        return ""
    nfc = unicodedata.normalize("NFC", str(text))
    return " ".join(nfc.strip().lower().split())


def make_fallback_fp(author: str | None, title: str | None) -> str:
    """Генерирует детерминированный фолбэк-ключ вида ``fp:{sha1_hex_16}`` по автору и названию."""
    norm_author = normalize_book_text(author)
    norm_title = normalize_book_text(title)
    payload = f"{norm_author}|{norm_title}".encode()
    digest = hashlib.sha1(payload).hexdigest()[:16]
    return f"fp:{digest}"


def make_book_key(book_row: dict | None) -> str:
    """Возвращает устойчивый ключ книги: явный ``book_key``, ``inpx:{libid}`` или фолбэк ``fp:{sha1_hex_16}``."""
    if not isinstance(book_row, dict):
        return make_fallback_fp("", "")
    explicit_key = str(book_row.get("book_key") or "").strip()
    if explicit_key:
        return explicit_key
    raw_libid = book_row.get("libid")
    if raw_libid is None:
        raw_libid = book_row.get("LIBID")
    libid = str(raw_libid or "").strip()
    if libid:
        return f"inpx:{libid}"
    return make_fallback_fp(book_row.get("author", ""), book_row.get("title", ""))


def extract_book_identity(book_row: dict | None) -> tuple[str, str]:
    """Возвращает пару ``(book_key, fallback_fp)`` для записи книги."""
    if not isinstance(book_row, dict):
        fp = make_fallback_fp("", "")
        return fp, fp
    fp = make_fallback_fp(book_row.get("author", ""), book_row.get("title", ""))
    key = make_book_key(book_row)
    return key, fp


def sanitize_shelf_color(color_hex: str | None) -> str:
    raw = str(color_hex or "").strip()
    if _HEX_COLOR_RE.fullmatch(raw):
        return raw.upper()
    return DEFAULT_SHELF_COLOR


@dataclass(frozen=True)
class ReadingItem:
    book_key: str
    fallback_fp: str
    status: str
    rating: int | None = None
    progress_pct: int = 0
    started_at: str | None = None
    finished_at: str | None = None
    user_note: str = ""
    source_device: str | None = None
    updated_at: str = ""

    def to_dict(self) -> dict:
        return {
            "book_key": self.book_key,
            "fallback_fp": self.fallback_fp,
            "status": self.status,
            "rating": self.rating,
            "progress_pct": self.progress_pct,
            "started_at": self.started_at,
            "finished_at": self.finished_at,
            "user_note": self.user_note,
            "source_device": self.source_device,
            "updated_at": self.updated_at,
        }


@dataclass(frozen=True)
class Shelf:
    id: int
    name: str
    color_hex: str = DEFAULT_SHELF_COLOR
    sort_order: int = 0

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "name": self.name,
            "color_hex": self.color_hex,
            "sort_order": self.sort_order,
        }


class UserStateStore:
    """Хранилище пользовательского состояния чтения (user_state.db) с потокобезопасным in-memory кэшем."""

    def __init__(self, db_path: str):
        self.db_path = os.path.abspath(db_path)
        self._lock = threading.RLock()
        self._conn: sqlite3.Connection | None = None
        self._items_by_key: dict[str, ReadingItem] = {}
        self._keys_by_fp: dict[str, list[str]] = {}
        self._shelves: dict[int, Shelf] = {}
        self._book_shelves: dict[str, set[int]] = {}
        self._ensure_open_and_loaded()

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        self.close()
        return False

    def __del__(self):
        try:
            self.close()
        except Exception:
            pass

    def _connect(self) -> sqlite3.Connection:
        parent = os.path.dirname(self.db_path)
        if parent:
            os.makedirs(parent, exist_ok=True)
        conn = sqlite3.connect(self.db_path, timeout=5.0, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA foreign_keys=ON")
        conn.execute("PRAGMA busy_timeout=5000")
        return conn

    def _migrate(self, conn: sqlite3.Connection) -> None:
        ver = int(conn.execute("PRAGMA user_version").fetchone()[0])
        if ver < 1:
            ddl_statements = (
                """
                CREATE TABLE IF NOT EXISTS reading_items (
                    book_key      TEXT PRIMARY KEY,
                    fallback_fp   TEXT,
                    status        TEXT NOT NULL CHECK (status IN ('want', 'reading', 'read', 'dropped')),
                    rating        INTEGER CHECK (rating IS NULL OR (rating BETWEEN 1 AND 5)),
                    progress_pct  INTEGER NOT NULL DEFAULT 0 CHECK (progress_pct BETWEEN 0 AND 100),
                    started_at    TEXT,
                    finished_at   TEXT,
                    user_note     TEXT DEFAULT '',
                    source_device TEXT,
                    updated_at    TEXT NOT NULL
                )
                """,
                """
                CREATE TABLE IF NOT EXISTS shelves (
                    id         INTEGER PRIMARY KEY AUTOINCREMENT,
                    name       TEXT NOT NULL UNIQUE,
                    color_hex  TEXT DEFAULT '#4A90E2',
                    sort_order INTEGER NOT NULL DEFAULT 0
                )
                """,
                """
                CREATE TABLE IF NOT EXISTS book_shelves (
                    book_key TEXT NOT NULL,
                    shelf_id INTEGER NOT NULL REFERENCES shelves(id) ON DELETE CASCADE,
                    PRIMARY KEY (book_key, shelf_id)
                )
                """,
                "CREATE INDEX IF NOT EXISTS idx_reading_status ON reading_items(status)",
                "CREATE INDEX IF NOT EXISTS idx_reading_fp ON reading_items(fallback_fp)",
                "CREATE INDEX IF NOT EXISTS idx_book_shelves_shelf ON book_shelves(shelf_id)",
            )
            with conn:
                for stmt in ddl_statements:
                    conn.execute(stmt)
                conn.execute(f"PRAGMA user_version = {USER_STATE_SCHEMA_VERSION}")

    def _ensure_open_and_loaded(self) -> sqlite3.Connection:
        with self._lock:
            if self._conn is None:
                conn = self._connect()
                try:
                    self._migrate(conn)
                    self._conn = conn
                    self._reload_cache_locked()
                except Exception:
                    conn.close()
                    raise
            return self._conn

    def _reload_cache_locked(self) -> None:
        assert self._conn is not None
        items: dict[str, ReadingItem] = {}
        keys_by_fp: dict[str, list[str]] = {}
        for r in self._conn.execute(
            "SELECT book_key, fallback_fp, status, rating, progress_pct, "
            "started_at, finished_at, user_note, source_device, updated_at "
            "FROM reading_items"
        ).fetchall():
            item = ReadingItem(
                book_key=r["book_key"],
                fallback_fp=r["fallback_fp"] or "",
                status=r["status"],
                rating=int(r["rating"]) if r["rating"] is not None else None,
                progress_pct=int(r["progress_pct"] or 0),
                started_at=r["started_at"],
                finished_at=r["finished_at"],
                user_note=r["user_note"] or "",
                source_device=r["source_device"],
                updated_at=r["updated_at"] or "",
            )
            items[item.book_key] = item
            if item.fallback_fp:
                keys_by_fp.setdefault(item.fallback_fp, []).append(item.book_key)

        shelves: dict[int, Shelf] = {}
        for r in self._conn.execute(
            "SELECT id, name, color_hex, sort_order FROM shelves ORDER BY sort_order, LOWER(name), id"
        ).fetchall():
            sh = Shelf(
                id=int(r["id"]),
                name=r["name"],
                color_hex=sanitize_shelf_color(r["color_hex"]),
                sort_order=int(r["sort_order"] or 0),
            )
            shelves[sh.id] = sh

        book_shelves: dict[str, set[int]] = {}
        for r in self._conn.execute("SELECT book_key, shelf_id FROM book_shelves").fetchall():
            sid = int(r["shelf_id"])
            if sid in shelves:
                book_shelves.setdefault(r["book_key"], set()).add(sid)

        self._items_by_key = items
        self._keys_by_fp = keys_by_fp
        self._shelves = shelves
        self._book_shelves = book_shelves

    def close(self) -> None:
        """Закрывает соединение SQLite (безопасно для повторного вызова)."""
        with self._lock:
            conn = self._conn
            self._conn = None
            if conn is not None:
                try:
                    conn.close()
                except sqlite3.Error:
                    pass

    def get_schema_version(self) -> int:
        with self._lock:
            conn = self._ensure_open_and_loaded()
            return int(conn.execute("PRAGMA user_version").fetchone()[0])

    def get_journal_mode(self) -> str:
        with self._lock:
            conn = self._ensure_open_and_loaded()
            return str(conn.execute("PRAGMA journal_mode").fetchone()[0]).lower()

    # --- Чтение (O(1) из in-memory кэша) ---

    def get_item(
        self,
        book_key: str | None = None,
        *,
        fallback_fp: str | None = None,
        book_row: dict | None = None,
    ) -> ReadingItem | None:
        """Ищет запись по ``book_key``, а при отсутствии — по ``fallback_fp`` (стыковка с ридером)."""
        if book_row is not None:
            rk, rfp = extract_book_identity(book_row)
            if not book_key:
                book_key = rk
            if not fallback_fp:
                fallback_fp = rfp
        with self._lock:
            if book_key:
                hit = self._items_by_key.get(book_key)
                if hit is not None:
                    return hit
            if fallback_fp:
                hit = self._items_by_key.get(fallback_fp)
                if hit is not None:
                    return hit
                for k in self._keys_by_fp.get(fallback_fp, ()):
                    hit = self._items_by_key.get(k)
                    if hit is not None:
                        return hit
            return None

    def get_all_items(self) -> list[ReadingItem]:
        with self._lock:
            return list(self._items_by_key.values())

    def get_book_shelf_ids(self, book_key: str | None = None, *, book_row: dict | None = None) -> set[int]:
        if book_row is not None and not book_key:
            book_key = make_book_key(book_row)
        if not book_key:
            return set()
        with self._lock:
            return set(self._book_shelves.get(book_key, ()))

    def list_shelves(self) -> list[Shelf]:
        with self._lock:
            return sorted(self._shelves.values(), key=lambda s: (s.sort_order, s.name.lower(), s.id))

    def get_shelf(self, shelf_id: int) -> Shelf | None:
        with self._lock:
            return self._shelves.get(int(shelf_id))

    def get_books_on_shelf(self, shelf_id: int) -> set[str]:
        sid = int(shelf_id)
        with self._lock:
            return {bk for bk, sids in self._book_shelves.items() if sid in sids}

    # --- Изменение статуса, рейтинга, прогресса, заметки ---

    def _normalize_target(
        self,
        book_key_or_row: str | dict,
        fallback_fp: str | None = None,
    ) -> tuple[str, str]:
        if isinstance(book_key_or_row, dict):
            key, fp = extract_book_identity(book_key_or_row)
            return key, fallback_fp or fp
        key = str(book_key_or_row or "").strip()
        if not key:
            raise ValueError("book_key must not be empty")
        fp = fallback_fp or (key if key.startswith("fp:") else "")
        return key, fp

    def _upsert_item_locked(
        self,
        conn: sqlite3.Connection,
        item: ReadingItem,
    ) -> None:
        conn.execute(
            """
            INSERT INTO reading_items (
                book_key, fallback_fp, status, rating, progress_pct,
                started_at, finished_at, user_note, source_device, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(book_key) DO UPDATE SET
                fallback_fp   = excluded.fallback_fp,
                status        = excluded.status,
                rating        = excluded.rating,
                progress_pct  = excluded.progress_pct,
                started_at    = excluded.started_at,
                finished_at   = excluded.finished_at,
                user_note     = excluded.user_note,
                source_device = excluded.source_device,
                updated_at    = excluded.updated_at
            """,
            (
                item.book_key,
                item.fallback_fp or None,
                item.status,
                item.rating,
                item.progress_pct,
                item.started_at,
                item.finished_at,
                item.user_note,
                item.source_device,
                item.updated_at,
            ),
        )
        old = self._items_by_key.get(item.book_key)
        if old is not None and old.fallback_fp and old.fallback_fp != item.fallback_fp:
            lst = self._keys_by_fp.get(old.fallback_fp)
            if lst and item.book_key in lst:
                lst.remove(item.book_key)
                if not lst:
                    self._keys_by_fp.pop(old.fallback_fp, None)
        self._items_by_key[item.book_key] = item
        if item.fallback_fp:
            lst = self._keys_by_fp.setdefault(item.fallback_fp, [])
            if item.book_key not in lst:
                lst.append(item.book_key)

    def _delete_item_locked(self, conn: sqlite3.Connection, book_key: str) -> bool:
        cur = conn.execute("DELETE FROM reading_items WHERE book_key = ?", (book_key,))
        old = self._items_by_key.pop(book_key, None)
        if old is not None and old.fallback_fp:
            lst = self._keys_by_fp.get(old.fallback_fp)
            if lst and book_key in lst:
                lst.remove(book_key)
                if not lst:
                    self._keys_by_fp.pop(old.fallback_fp, None)
        return cur.rowcount > 0

    def set_status(
        self,
        book_key_or_row: str | dict,
        status: str | None,
        *,
        fallback_fp: str | None = None,
        progress_pct: int | None = None,
        source_device: str | None = None,
        now_iso: str | None = None,
    ) -> ReadingItem | None:
        """Устанавливает статус чтения (или сбрасывает запись при ``status is None``)."""
        key, fp = self._normalize_target(book_key_or_row, fallback_fp=fallback_fp)
        if status is None or status == "":
            self.clear_status(key)
            return None
        if status not in VALID_READING_STATUSES:
            raise ValueError(f"Invalid reading status: {status!r}")

        ts = now_iso or utc_now_iso()
        with self._lock:
            conn = self._ensure_open_and_loaded()
            existing = self._items_by_key.get(key)
            eff_fp = fp or (existing.fallback_fp if existing else "")
            started_at = existing.started_at if existing else None
            finished_at = existing.finished_at if existing else None
            eff_progress = existing.progress_pct if existing else 0

            if status == "reading" and not started_at:
                started_at = ts
            if status == "read":
                if not finished_at:
                    finished_at = ts
                if progress_pct is None:
                    eff_progress = 100
            if progress_pct is not None:
                eff_progress = max(0, min(100, int(progress_pct)))

            item = ReadingItem(
                book_key=key,
                fallback_fp=eff_fp,
                status=status,
                rating=existing.rating if existing else None,
                progress_pct=eff_progress,
                started_at=started_at,
                finished_at=finished_at,
                user_note=existing.user_note if existing else "",
                source_device=source_device if source_device is not None else (existing.source_device if existing else None),
                updated_at=ts,
            )
            try:
                with conn:
                    self._upsert_item_locked(conn, item)
            except Exception:
                self._reload_cache_locked()
                raise
            return item

    def clear_status(self, book_key_or_row: str | dict) -> bool:
        """Удаляет запись статуса чтения из ``reading_items``."""
        key, _ = self._normalize_target(book_key_or_row)
        with self._lock:
            conn = self._ensure_open_and_loaded()
            try:
                with conn:
                    return self._delete_item_locked(conn, key)
            except Exception:
                self._reload_cache_locked()
                raise

    def set_rating(
        self,
        book_key_or_row: str | dict,
        rating: int | None,
        *,
        fallback_fp: str | None = None,
        default_status: str = "want",
        now_iso: str | None = None,
    ) -> ReadingItem | None:
        """Устанавливает оценку 1..5 (или None для снятия). Если записи ещё нет, создаёт со статусом ``default_status``."""
        key, fp = self._normalize_target(book_key_or_row, fallback_fp=fallback_fp)
        if rating is not None:
            rating = int(rating)
            if rating < 1 or rating > 5:
                raise ValueError(f"Rating must be 1..5 or None, got {rating!r}")
        if default_status not in VALID_READING_STATUSES:
            default_status = "want"

        ts = now_iso or utc_now_iso()
        with self._lock:
            conn = self._ensure_open_and_loaded()
            existing = self._items_by_key.get(key)
            if existing is None and rating is None:
                return None
            item = ReadingItem(
                book_key=key,
                fallback_fp=fp or (existing.fallback_fp if existing else ""),
                status=existing.status if existing else default_status,
                rating=rating,
                progress_pct=existing.progress_pct if existing else 0,
                started_at=existing.started_at if existing else None,
                finished_at=existing.finished_at if existing else None,
                user_note=existing.user_note if existing else "",
                source_device=existing.source_device if existing else None,
                updated_at=ts,
            )
            try:
                with conn:
                    self._upsert_item_locked(conn, item)
            except Exception:
                self._reload_cache_locked()
                raise
            return item

    def set_note(
        self,
        book_key_or_row: str | dict,
        note: str,
        *,
        fallback_fp: str | None = None,
        default_status: str = "want",
        now_iso: str | None = None,
    ) -> ReadingItem | None:
        """Сохраняет личную заметку к книге."""
        key, fp = self._normalize_target(book_key_or_row, fallback_fp=fallback_fp)
        clean_note = str(note or "")
        if default_status not in VALID_READING_STATUSES:
            default_status = "want"
        ts = now_iso or utc_now_iso()
        with self._lock:
            conn = self._ensure_open_and_loaded()
            existing = self._items_by_key.get(key)
            if existing is None and not clean_note.strip():
                return None
            if existing is not None and existing.user_note == clean_note:
                return existing
            item = ReadingItem(
                book_key=key,
                fallback_fp=fp or (existing.fallback_fp if existing else ""),
                status=existing.status if existing else default_status,
                rating=existing.rating if existing else None,
                progress_pct=existing.progress_pct if existing else 0,
                started_at=existing.started_at if existing else None,
                finished_at=existing.finished_at if existing else None,
                user_note=clean_note,
                source_device=existing.source_device if existing else None,
                updated_at=ts,
            )
            try:
                with conn:
                    self._upsert_item_locked(conn, item)
            except Exception:
                self._reload_cache_locked()
                raise
            return item

    def set_status_bulk(
        self,
        books: Iterable[str | dict],
        status: str | None,
        *,
        now_iso: str | None = None,
    ) -> int:
        """Пакетно устанавливает (или сбрасывает при ``status is None``) статус для списка книг в одной транзакции."""
        if status is not None and status != "" and status not in VALID_READING_STATUSES:
            raise ValueError(f"Invalid reading status: {status!r}")
        targets: list[tuple[str, str]] = []
        seen: set[str] = set()
        for entry in books:
            key, fp = self._normalize_target(entry)
            if key not in seen:
                seen.add(key)
                targets.append((key, fp))
        if not targets:
            return 0

        ts = now_iso or utc_now_iso()
        with self._lock:
            conn = self._ensure_open_and_loaded()
            count = 0
            try:
                with conn:
                    if status is None or status == "":
                        for key, _ in targets:
                            if self._delete_item_locked(conn, key):
                                count += 1
                    else:
                        for key, fp in targets:
                            existing = self._items_by_key.get(key)
                            started_at = existing.started_at if existing else None
                            finished_at = existing.finished_at if existing else None
                            eff_progress = existing.progress_pct if existing else 0
                            if status == "reading" and not started_at:
                                started_at = ts
                            if status == "read":
                                if not finished_at:
                                    finished_at = ts
                                eff_progress = 100
                            item = ReadingItem(
                                book_key=key,
                                fallback_fp=fp or (existing.fallback_fp if existing else ""),
                                status=status,
                                rating=existing.rating if existing else None,
                                progress_pct=eff_progress,
                                started_at=started_at,
                                finished_at=finished_at,
                                user_note=existing.user_note if existing else "",
                                source_device=existing.source_device if existing else None,
                                updated_at=ts,
                            )
                            self._upsert_item_locked(conn, item)
                            count += 1
            except Exception:
                self._reload_cache_locked()
                raise
            return count

    def migrate_book_key(self, old_key: str, new_key: str) -> bool:
        """Переносит запись трекера и привязки к полкам со старого ключа книги на новый."""
        src = str(old_key or "").strip()
        dst = str(new_key or "").strip()
        if not src or not dst or src == dst:
            return False

        with self._lock:
            conn = self._ensure_open_and_loaded()
            old_item = self._items_by_key.get(src)
            old_shelves = set(self._book_shelves.get(src, ()))
            if old_item is None and not old_shelves:
                return False

            try:
                with conn:
                    if old_item is not None:
                        existing_dst = self._items_by_key.get(dst)
                        if existing_dst is None:
                            migrated = ReadingItem(
                                book_key=dst,
                                fallback_fp=old_item.fallback_fp,
                                status=old_item.status,
                                rating=old_item.rating,
                                progress_pct=old_item.progress_pct,
                                started_at=old_item.started_at,
                                finished_at=old_item.finished_at,
                                user_note=old_item.user_note,
                                source_device=old_item.source_device,
                                updated_at=old_item.updated_at,
                            )
                            self._upsert_item_locked(conn, migrated)
                        self._delete_item_locked(conn, src)

                    if old_shelves:
                        for sid in old_shelves:
                            conn.execute(
                                "INSERT OR IGNORE INTO book_shelves (book_key, shelf_id) VALUES (?, ?)",
                                (dst, sid),
                            )
                        conn.execute("DELETE FROM book_shelves WHERE book_key = ?", (src,))
                        self._book_shelves.pop(src, None)
                        self._book_shelves.setdefault(dst, set()).update(old_shelves)
            except Exception:
                self._reload_cache_locked()
                raise

            return True

    # --- Полки (CRUD и привязка книг) ---

    def create_shelf(self, name: str, color_hex: str = DEFAULT_SHELF_COLOR, sort_order: int | None = None) -> Shelf:
        clean_name = str(name or "").strip()
        if not clean_name:
            raise ValueError("Shelf name must not be empty")
        color = sanitize_shelf_color(color_hex)
        with self._lock:
            conn = self._ensure_open_and_loaded()
            if sort_order is None:
                sort_order = max((s.sort_order for s in self._shelves.values()), default=-1) + 1
            with conn:
                cur = conn.execute(
                    "INSERT INTO shelves (name, color_hex, sort_order) VALUES (?, ?, ?)",
                    (clean_name, color, int(sort_order)),
                )
                sid = int(cur.lastrowid)
            shelf = Shelf(id=sid, name=clean_name, color_hex=color, sort_order=int(sort_order))
            self._shelves[sid] = shelf
            return shelf

    def rename_shelf(self, shelf_id: int, new_name: str) -> Shelf:
        clean_name = str(new_name or "").strip()
        if not clean_name:
            raise ValueError("Shelf name must not be empty")
        sid = int(shelf_id)
        with self._lock:
            conn = self._ensure_open_and_loaded()
            old = self._shelves.get(sid)
            if old is None:
                raise KeyError(f"Shelf not found: {sid}")
            with conn:
                conn.execute("UPDATE shelves SET name = ? WHERE id = ?", (clean_name, sid))
            updated = Shelf(id=sid, name=clean_name, color_hex=old.color_hex, sort_order=old.sort_order)
            self._shelves[sid] = updated
            return updated

    def update_shelf_color(self, shelf_id: int, color_hex: str) -> Shelf:
        sid = int(shelf_id)
        color = sanitize_shelf_color(color_hex)
        with self._lock:
            conn = self._ensure_open_and_loaded()
            old = self._shelves.get(sid)
            if old is None:
                raise KeyError(f"Shelf not found: {sid}")
            with conn:
                conn.execute("UPDATE shelves SET color_hex = ? WHERE id = ?", (color, sid))
            updated = Shelf(id=sid, name=old.name, color_hex=color, sort_order=old.sort_order)
            self._shelves[sid] = updated
            return updated

    def delete_shelf(self, shelf_id: int) -> bool:
        """Удаляет полку (связи в ``book_shelves`` удаляются каскадно через ON DELETE CASCADE)."""
        sid = int(shelf_id)
        with self._lock:
            conn = self._ensure_open_and_loaded()
            with conn:
                cur = conn.execute("DELETE FROM shelves WHERE id = ?", (sid,))
            removed = cur.rowcount > 0
            self._shelves.pop(sid, None)
            empty_keys = []
            for bk, sids in self._book_shelves.items():
                sids.discard(sid)
                if not sids:
                    empty_keys.append(bk)
            for bk in empty_keys:
                self._book_shelves.pop(bk, None)
            return removed

    def set_book_shelf(self, book_key_or_row: str | dict, shelf_id: int, present: bool) -> None:
        key, _ = self._normalize_target(book_key_or_row)
        sid = int(shelf_id)
        with self._lock:
            conn = self._ensure_open_and_loaded()
            if sid not in self._shelves:
                raise KeyError(f"Shelf not found: {sid}")
            try:
                with conn:
                    if present:
                        conn.execute(
                            "INSERT OR IGNORE INTO book_shelves (book_key, shelf_id) VALUES (?, ?)",
                            (key, sid),
                        )
                        self._book_shelves.setdefault(key, set()).add(sid)
                    else:
                        conn.execute(
                            "DELETE FROM book_shelves WHERE book_key = ? AND shelf_id = ?",
                            (key, sid),
                        )
                        sids = self._book_shelves.get(key)
                        if sids is not None:
                            sids.discard(sid)
                            if not sids:
                                self._book_shelves.pop(key, None)
            except Exception:
                self._reload_cache_locked()
                raise

    # --- Аналитика серий и фильтрация ---

    def compute_series_progress(self, book_rows: Iterable[dict]) -> tuple[int, int, int]:
        """Возвращает ``(read_count, marked_count, total_count)`` для списка книг серии."""
        read_count = 0
        marked_count = 0
        total_count = 0
        with self._lock:
            for book in book_rows:
                total_count += 1
                item = self.get_item(book_row=book)
                if item is not None:
                    marked_count += 1
                    if item.status == "read":
                        read_count += 1
        return read_count, marked_count, total_count

    def filter_unread_books(self, book_rows: Iterable[dict]) -> list[dict]:
        """Возвращает книги, у которых статус не равен ``read`` и не равен ``dropped``."""
        out: list[dict] = []
        with self._lock:
            for book in book_rows:
                item = self.get_item(book_row=book)
                if item is None or item.status not in ("read", "dropped"):
                    out.append(book)
        return out

    def matches_filter(
        self,
        book_row: dict,
        *,
        status_filter: str = "all",
        shelf_id: int | None = None,
    ) -> bool:
        """Проверяет, удовлетворяет ли книга выбранным фильтрам статуса и полки."""
        with self._lock:
            item = self.get_item(book_row=book_row)
            if status_filter and status_filter != "all":
                if status_filter == "unread":
                    if item is not None and item.status in ("read", "dropped"):
                        return False
                elif status_filter in VALID_READING_STATUSES:
                    if item is None or item.status != status_filter:
                        return False
            if shelf_id is not None:
                key = item.book_key if item is not None else make_book_key(book_row)
                if int(shelf_id) not in self._book_shelves.get(key, ()):
                    return False
            return True

    # --- Экспорт / Импорт (JSON & CSV) ---

    def export_to_dict(self) -> dict:
        """Сериализует полное состояние БД в переносимый словарь для JSON-бэкапа."""
        with self._lock:
            shelves_list = self.list_shelves()
            shelf_name_by_id = {s.id: s.name for s in shelves_list}
            links = []
            for bk, sids in sorted(self._book_shelves.items()):
                for sid in sorted(sids):
                    sname = shelf_name_by_id.get(sid)
                    if sname:
                        links.append({"book_key": bk, "shelf_name": sname})
            return {
                "backup_version": USER_STATE_BACKUP_VERSION,
                "schema_version": USER_STATE_SCHEMA_VERSION,
                "exported_at": utc_now_iso(),
                "reading_items": [it.to_dict() for it in sorted(self._items_by_key.values(), key=lambda x: x.book_key)],
                "shelves": [s.to_dict() for s in shelves_list],
                "book_shelves": links,
            }

    def export_json(self, filepath: str) -> dict:
        """Атомарно экспортирует полное состояние в JSON-файл."""
        payload = self.export_to_dict()
        atomic_write_text(filepath, json.dumps(payload, ensure_ascii=False, indent=2))
        return {
            "items": len(payload["reading_items"]),
            "shelves": len(payload["shelves"]),
            "links": len(payload["book_shelves"]),
        }

    def import_from_dict(self, payload: dict, *, mode: str = "merge") -> dict:
        """Импортирует состояние из словаря JSON в режиме ``merge`` (по ``updated_at``) или ``overwrite``."""
        if not isinstance(payload, dict):
            raise ValueError("Backup JSON root must be an object")
        if mode not in ("merge", "overwrite"):
            raise ValueError(f"Unsupported import mode: {mode!r}")

        raw_items = payload.get("reading_items")
        raw_shelves = payload.get("shelves")
        raw_links = payload.get("book_shelves")
        if raw_items is not None and not isinstance(raw_items, list):
            raise ValueError("Invalid reading_items list in backup")
        if raw_shelves is not None and not isinstance(raw_shelves, list):
            raise ValueError("Invalid shelves list in backup")
        if raw_links is not None and not isinstance(raw_links, list):
            raise ValueError("Invalid book_shelves list in backup")

        # Предварительная валидация всех полей до изменения БД и кэша
        parsed_shelves: list[tuple[int | None, str, str, int]] = []
        for sh in (raw_shelves or []):
            if not isinstance(sh, dict):
                continue
            sname = str(sh.get("name") or "").strip()
            if not sname:
                continue
            old_sid: int | None = None
            if sh.get("id") is not None:
                try:
                    old_sid = int(sh["id"])
                except (TypeError, ValueError):
                    old_sid = None
            color = sanitize_shelf_color(sh.get("color_hex"))
            sort_order = int(sh.get("sort_order") or 0)
            parsed_shelves.append((old_sid, sname, color, sort_order))

        parsed_items: list[ReadingItem] = []
        for raw in (raw_items or []):
            if not isinstance(raw, dict):
                continue
            bk = str(raw.get("book_key") or "").strip()
            st = str(raw.get("status") or "").strip()
            if not bk or st not in VALID_READING_STATUSES:
                continue
            inc_updated = str(raw.get("updated_at") or "").strip() or utc_now_iso()
            raw_rating = raw.get("rating")
            rating = None
            if raw_rating is not None and str(raw_rating).strip() != "":
                r_int = int(raw_rating)
                if 1 <= r_int <= 5:
                    rating = r_int
            pct = max(0, min(100, int(raw.get("progress_pct") or 0)))
            parsed_items.append(
                ReadingItem(
                    book_key=bk,
                    fallback_fp=str(raw.get("fallback_fp") or "").strip(),
                    status=st,
                    rating=rating,
                    progress_pct=pct,
                    started_at=raw.get("started_at") or None,
                    finished_at=raw.get("finished_at") or None,
                    user_note=str(raw.get("user_note") or ""),
                    source_device=raw.get("source_device") or None,
                    updated_at=inc_updated,
                )
            )

        imported_items = 0
        skipped_older = 0
        imported_shelves = 0
        imported_links = 0

        with self._lock:
            conn = self._ensure_open_and_loaded()
            try:
                with conn:
                    if mode == "overwrite":
                        conn.execute("DELETE FROM book_shelves")
                        conn.execute("DELETE FROM shelves")
                        conn.execute("DELETE FROM reading_items")
                        self._items_by_key.clear()
                        self._keys_by_fp.clear()
                        self._shelves.clear()
                        self._book_shelves.clear()

                    # 1. Полки (сопоставление по имени)
                    name_to_id = {s.name: s.id for s in self._shelves.values()}
                    old_id_to_name: dict[int, str] = {}
                    for old_sid, sname, color, sort_order in parsed_shelves:
                        if old_sid is not None:
                            old_id_to_name[old_sid] = sname
                        if sname not in name_to_id:
                            cur = conn.execute(
                                "INSERT INTO shelves (name, color_hex, sort_order) VALUES (?, ?, ?)",
                                (sname, color, sort_order),
                            )
                            sid = int(cur.lastrowid)
                            name_to_id[sname] = sid
                            self._shelves[sid] = Shelf(id=sid, name=sname, color_hex=color, sort_order=sort_order)
                            imported_shelves += 1

                    # 2. Записи чтения
                    for item in parsed_items:
                        existing = self._items_by_key.get(item.book_key)
                        if mode == "merge" and existing is not None:
                            if existing.updated_at and item.updated_at <= existing.updated_at:
                                skipped_older += 1
                                continue
                        self._upsert_item_locked(conn, item)
                        imported_items += 1

                    # 3. Привязки книг к полкам
                    for lnk in (raw_links or []):
                        if not isinstance(lnk, dict):
                            continue
                        bk = str(lnk.get("book_key") or "").strip()
                        if not bk:
                            continue
                        sname = str(lnk.get("shelf_name") or "").strip()
                        if not sname and lnk.get("shelf_id") is not None:
                            try:
                                sname = old_id_to_name.get(int(lnk["shelf_id"]), "")
                            except (TypeError, ValueError):
                                sname = ""
                        sid = name_to_id.get(sname)
                        if sid is None:
                            continue
                        cur = conn.execute(
                            "INSERT OR IGNORE INTO book_shelves (book_key, shelf_id) VALUES (?, ?)",
                            (bk, sid),
                        )
                        if cur.rowcount > 0:
                            imported_links += 1
                        self._book_shelves.setdefault(bk, set()).add(sid)
            except Exception:
                self._reload_cache_locked()
                raise

        return {
            "items": imported_items,
            "skipped_older": skipped_older,
            "shelves": imported_shelves,
            "links": imported_links,
        }

    def import_json(self, filepath: str, *, mode: str = "merge") -> dict:
        with open(filepath, encoding="utf-8-sig") as f:
            payload = json.load(f)
        return self.import_from_dict(payload, mode=mode)

    def export_csv(
        self,
        filepath: str,
        *,
        metadata_resolver: Callable[[list[str]], dict[str, dict]] | None = None,
    ) -> int:
        """Экспортирует отмеченные книги в UTF-8 CSV (совместимо с Goodreads / LiveLib / таблицами)."""
        with self._lock:
            items = sorted(self._items_by_key.values(), key=lambda x: x.book_key)
            shelf_name_by_id = {s.id: s.name for s in self._shelves.values()}
            shelves_map = {
                it.book_key: ", ".join(
                    sorted(
                        shelf_name_by_id[sid]
                        for sid in self._book_shelves.get(it.book_key, ())
                        if sid in shelf_name_by_id
                    )
                )
                for it in items
            }

        meta_by_key: dict[str, dict] = {}
        if metadata_resolver is not None and items:
            try:
                resolved = metadata_resolver([it.book_key for it in items])
                if isinstance(resolved, dict):
                    meta_by_key = resolved
            except Exception as e:
                logger.warning("Не удалось обогатить метаданные при экспорте CSV: %s", e)

        def _safe_csv_cell(value: object) -> str:
            txt = "" if value is None else str(value)
            stripped = txt.lstrip(" \t")
            if stripped and stripped[0] in ("=", "+", "-", "@", "\t", "\r"):
                return "'" + txt
            return txt

        buf = io.StringIO()
        writer = csv.writer(buf, lineterminator="\n")
        writer.writerow(CSV_EXPORT_COLUMNS)
        for it in items:
            meta = meta_by_key.get(it.book_key) or {}
            date_read = (it.finished_at or "")[:10] if it.finished_at else ""
            writer.writerow([
                _safe_csv_cell(meta.get("title") or it.book_key),
                _safe_csv_cell(meta.get("author") or ""),
                _safe_csv_cell(meta.get("series") or ""),
                _safe_csv_cell(meta.get("serno") or ""),
                _safe_csv_cell(it.status),
                "" if it.rating is None else str(it.rating),
                date_read,
                _safe_csv_cell(shelves_map.get(it.book_key, "")),
                _safe_csv_cell(it.user_note or ""),
            ])
        atomic_write_text(filepath, buf.getvalue(), encoding="utf-8")
        return len(items)
