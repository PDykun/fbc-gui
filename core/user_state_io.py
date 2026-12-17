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
        highlights = [h.to_dict() for h in store.get_highlights(include_deleted=True)]
        device_links = [dl.to_dict() for dl in store.list_device_book_links()]
        return {
            "backup_version": USER_STATE_BACKUP_VERSION,
            "schema_version": USER_STATE_SCHEMA_VERSION,
            "exported_at": utc_now_iso(),
            "reading_items": [it.to_dict() for it in sorted(store._items_by_key.values(), key=lambda x: x.book_key)],
            "shelves": [s.to_dict() for s in shelves_list],
            "book_shelves": links,
            "book_highlights": highlights,
            "device_book_links": device_links,
        }


def export_state_json(store: UserStateStore, filepath: str) -> dict:
    """Атомарно экспортирует полное состояние в JSON-файл."""
    payload = export_state_to_dict(store)
    atomic_write_text(filepath, json.dumps(payload, ensure_ascii=False, indent=2))
    return {
        "items": len(payload["reading_items"]),
        "shelves": len(payload["shelves"]),
        "links": len(payload["book_shelves"]),
        "highlights": len(payload["book_highlights"]),
    }


def import_state_from_dict(store: UserStateStore, payload: dict, *, mode: str = "merge") -> dict:
    """Импортирует состояние из словаря JSON в режиме ``merge`` (по ``updated_at``) или ``overwrite``."""
    from core.user_state import (
        VALID_HIGHLIGHT_KINDS,
        VALID_LINK_CONFIDENCES,
        VALID_READING_STATUSES,
        BookHighlight,
        ReadingItem,
        Shelf,
        sanitize_shelf_color,
        utc_now_iso,
    )

    if not isinstance(payload, dict):
        raise ValueError("Backup JSON root must be an object")
    if mode not in ("merge", "overwrite"):
        raise ValueError(f"Unsupported import mode: {mode!r}")

    raw_items = payload.get("reading_items")
    raw_shelves = payload.get("shelves")
    raw_links = payload.get("book_shelves")
    raw_highlights = payload.get("book_highlights")
    raw_dev_links = payload.get("device_book_links")
    if raw_items is not None and not isinstance(raw_items, list):
        raise ValueError("Invalid reading_items list in backup")
    if raw_shelves is not None and not isinstance(raw_shelves, list):
        raise ValueError("Invalid shelves list in backup")
    if raw_links is not None and not isinstance(raw_links, list):
        raise ValueError("Invalid book_shelves list in backup")
    if raw_highlights is not None and not isinstance(raw_highlights, list):
        raise ValueError("Invalid book_highlights list in backup")
    if raw_dev_links is not None and not isinstance(raw_dev_links, list):
        raise ValueError("Invalid device_book_links list in backup")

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

    parsed_highlights: list[BookHighlight] = []
    for raw_hl in (raw_highlights or []):
        if not isinstance(raw_hl, dict):
            continue
        bk = str(raw_hl.get("book_key") or "").strip()
        src_dev = str(raw_hl.get("source_device") or "").strip()
        ext_uid = str(raw_hl.get("external_uid") or "").strip()
        if not bk or not src_dev or not ext_uid:
            continue
        kind = str(raw_hl.get("kind") or "highlight").strip()
        if kind not in VALID_HIGHLIGHT_KINDS:
            kind = "highlight"
        raw_pct = _safe_int(raw_hl.get("progress_pct"), None)
        pct = max(0, min(100, raw_pct)) if raw_pct is not None else None
        parsed_highlights.append(
            BookHighlight(
                id=None,
                book_key=bk,
                source_device=src_dev,
                external_uid=ext_uid,
                kind=kind,
                quote_text=str(raw_hl.get("quote_text") or ""),
                note_text=str(raw_hl.get("note_text") or ""),
                chapter=str(raw_hl.get("chapter") or ""),
                location=str(raw_hl.get("location") or ""),
                progress_pct=pct,
                color=str(raw_hl.get("color") or ""),
                created_at=raw_hl.get("created_at") or None,
                updated_at=str(raw_hl.get("updated_at") or "").strip() or utc_now_iso(),
                deleted=bool(raw_hl.get("deleted", False)),
            )
        )

    parsed_dev_links: list[tuple[str, str, str, str, str]] = []
    for raw_dl in (raw_dev_links or []):
        if not isinstance(raw_dl, dict):
            continue
        fam = str(raw_dl.get("device_family") or "").strip().lower()
        ext_id = str(raw_dl.get("external_id") or "").strip()
        bk = str(raw_dl.get("book_key") or "").strip()
        if not fam or not ext_id or not bk:
            continue
        conf = str(raw_dl.get("confidence") or "exact").strip().lower()
        if conf not in VALID_LINK_CONFIDENCES:
            conf = "exact"
        upd = str(raw_dl.get("updated_at") or "").strip() or utc_now_iso()
        parsed_dev_links.append((fam, ext_id, bk, conf, upd))

    imported_items = 0
    skipped_older = 0
    imported_shelves = 0
    imported_links = 0
    imported_highlights = 0

    with store._lock:
        conn = store._ensure_open_and_loaded()
        try:
            with conn:
                if mode == "overwrite":
                    conn.execute("DELETE FROM book_shelves")
                    conn.execute("DELETE FROM shelves")
                    conn.execute("DELETE FROM reading_items")
                    conn.execute("DELETE FROM book_highlights")
                    conn.execute("DELETE FROM device_book_links")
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

                # 4. Цитаты и заметки
                for hl in parsed_highlights:
                    existing_hl = conn.execute(
                        "SELECT id, updated_at FROM book_highlights WHERE source_device = ? AND external_uid = ? LIMIT 1",
                        (hl.source_device, hl.external_uid),
                    ).fetchone()
                    if existing_hl is None:
                        conn.execute(
                            """
                            INSERT INTO book_highlights (
                                book_key, source_device, external_uid, kind,
                                quote_text, note_text, chapter, location,
                                progress_pct, color, created_at, updated_at, deleted
                            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                            """,
                            (
                                hl.book_key,
                                hl.source_device,
                                hl.external_uid,
                                hl.kind,
                                hl.quote_text,
                                hl.note_text,
                                hl.chapter,
                                hl.location,
                                hl.progress_pct,
                                hl.color,
                                hl.created_at,
                                hl.updated_at,
                                1 if hl.deleted else 0,
                            ),
                        )
                        imported_highlights += 1
                    elif mode == "overwrite" or not existing_hl["updated_at"] or hl.updated_at > str(existing_hl["updated_at"]):
                        conn.execute(
                            """
                            UPDATE book_highlights SET
                                book_key = ?, kind = ?, quote_text = ?, note_text = ?,
                                chapter = ?, location = ?, progress_pct = ?, color = ?,
                                created_at = ?, updated_at = ?, deleted = ?
                            WHERE id = ?
                            """,
                            (
                                hl.book_key,
                                hl.kind,
                                hl.quote_text,
                                hl.note_text,
                                hl.chapter,
                                hl.location,
                                hl.progress_pct,
                                hl.color,
                                hl.created_at,
                                hl.updated_at,
                                1 if hl.deleted else 0,
                                int(existing_hl["id"]),
                            ),
                        )
                        imported_highlights += 1

                # 5. Привязки устройств
                for fam, ext_id, bk, conf, upd in parsed_dev_links:
                    conn.execute(
                        """
                        INSERT INTO device_book_links (device_family, external_id, book_key, confidence, updated_at)
                        VALUES (?, ?, ?, ?, ?)
                        ON CONFLICT(device_family, external_id) DO UPDATE SET
                            book_key = excluded.book_key,
                            confidence = excluded.confidence,
                            updated_at = excluded.updated_at
                        WHERE excluded.updated_at > device_book_links.updated_at
                        """,
                        (fam, ext_id, bk, conf, upd),
                    )
        except Exception:
            store._reload_cache_locked()
            raise

    return {
        "items": imported_items,
        "skipped_older": skipped_older,
        "shelves": imported_shelves,
        "links": imported_links,
        "highlights": imported_highlights,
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
