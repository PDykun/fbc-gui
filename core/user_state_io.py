"""Экспорт и импорт пользовательского состояния (JSON-бэкап и CSV) для UserStateStore."""

from __future__ import annotations

import csv
import io
import json
from collections.abc import Callable
from typing import TYPE_CHECKING

from core.config import atomic_write_text
from core.logger import get_logger

if TYPE_CHECKING:
    from core.user_state import UserStateStore

logger = get_logger("user_state")


def _safe_int(value: object, default: int | None = 0) -> int | None:
    if value is None or (isinstance(value, str) and not value.strip()):
        return default
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _safe_csv_cell(value: object) -> str:
    """Нейтрализует ведущие формульные символы CSV (=, +, -, @, TAB, CR)."""
    txt = "" if value is None else str(value)
    stripped = txt.lstrip(" \t")
    if stripped and stripped[0] in ("=", "+", "-", "@", "\t", "\r"):
        return "'" + txt
    return txt


def export_state_to_dict(store: UserStateStore) -> dict:
    """Сериализует полное состояние БД в переносимый словарь для JSON-бэкапа."""
    from core.user_state import USER_STATE_BACKUP_VERSION, USER_STATE_SCHEMA_VERSION, utc_now_iso

    with store._lock:
        shelves_list = store.list_shelves()
        shelf_name_by_id = {s.id: s.name for s in shelves_list}
        links = []
        for bk, sids in sorted(store._book_shelves.items()):
            for sid in sorted(sids):
                sname = shelf_name_by_id.get(sid)
                if sname:
                    links.append({"book_key": bk, "shelf_name": sname})
        return {
            "backup_version": USER_STATE_BACKUP_VERSION,
            "schema_version": USER_STATE_SCHEMA_VERSION,
            "exported_at": utc_now_iso(),
            "reading_items": [it.to_dict() for it in sorted(store._items_by_key.values(), key=lambda x: x.book_key)],
            "shelves": [s.to_dict() for s in shelves_list],
            "book_shelves": links,
        }


def export_state_json(store: UserStateStore, filepath: str) -> dict:
    """Атомарно экспортирует полное состояние в JSON-файл."""
    payload = export_state_to_dict(store)
    atomic_write_text(filepath, json.dumps(payload, ensure_ascii=False, indent=2))
    return {
        "items": len(payload["reading_items"]),
        "shelves": len(payload["shelves"]),
        "links": len(payload["book_shelves"]),
    }


def import_state_from_dict(store: UserStateStore, payload: dict, *, mode: str = "merge") -> dict:
    """Импортирует состояние из словаря JSON в режиме ``merge`` (по ``updated_at``) или ``overwrite``."""
    from core.user_state import VALID_READING_STATUSES, ReadingItem, Shelf, sanitize_shelf_color, utc_now_iso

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
        sort_order = _safe_int(sh.get("sort_order"), 0) or 0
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
        r_int = _safe_int(raw_rating, None)
        if r_int is not None and 1 <= r_int <= 5:
            rating = r_int
        pct = max(0, min(100, _safe_int(raw.get("progress_pct"), 0) or 0))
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

    with store._lock:
        conn = store._ensure_open_and_loaded()
        try:
            with conn:
                if mode == "overwrite":
                    conn.execute("DELETE FROM book_shelves")
                    conn.execute("DELETE FROM shelves")
                    conn.execute("DELETE FROM reading_items")
                    store._items_by_key.clear()
                    store._keys_by_fp.clear()
                    store._shelves.clear()
                    store._book_shelves.clear()

                # 1. Полки (сопоставление по имени)
                name_to_id = {s.name: s.id for s in store._shelves.values()}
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
                        store._shelves[sid] = Shelf(id=sid, name=sname, color_hex=color, sort_order=sort_order)
                        imported_shelves += 1

                # 2. Записи чтения
                for item in parsed_items:
                    existing = store._items_by_key.get(item.book_key)
                    if mode == "merge" and existing is not None:
                        if existing.updated_at and item.updated_at <= existing.updated_at:
                            skipped_older += 1
                            continue
                    store._upsert_item_locked(conn, item)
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
                    store._book_shelves.setdefault(bk, set()).add(sid)
        except Exception:
            store._reload_cache_locked()
            raise

    return {
        "items": imported_items,
        "skipped_older": skipped_older,
        "shelves": imported_shelves,
        "links": imported_links,
    }


def import_state_json(store: UserStateStore, filepath: str, *, mode: str = "merge") -> dict:
    """Импортирует состояние из JSON-файла в режиме ``merge`` или ``overwrite``."""
    with open(filepath, encoding="utf-8-sig") as f:
        payload = json.load(f)
    return import_state_from_dict(store, payload, mode=mode)


def export_state_csv(
    store: UserStateStore,
    filepath: str,
    *,
    metadata_resolver: Callable[[list[str]], dict[str, dict]] | None = None,
) -> int:
    """Экспортирует отмеченные книги в UTF-8 CSV (совместимо с Goodreads / LiveLib / таблицами)."""
    from core.user_state import CSV_EXPORT_COLUMNS

    with store._lock:
        items = sorted(store._items_by_key.values(), key=lambda x: x.book_key)
        shelf_name_by_id = {s.id: s.name for s in store._shelves.values()}
        shelves_map = {
            it.book_key: ", ".join(
                sorted(
                    shelf_name_by_id[sid]
                    for sid in store._book_shelves.get(it.book_key, ())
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
