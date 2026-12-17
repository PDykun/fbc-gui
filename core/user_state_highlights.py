"""Модели и миксин хранилища цитат, связей устройств и курсоров синхронизации для UserStateStore."""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterable
from dataclasses import dataclass
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from core.user_state import ReadingItem

VALID_HIGHLIGHT_KINDS = ("highlight", "note", "bookmark")
VALID_LINK_CONFIDENCES = ("exact", "fingerprint", "filename", "manual")
VALID_CONFLICT_POLICIES = ("newest", "max", "device")


@dataclass(frozen=True)
class BookHighlight:
    id: int | None
    book_key: str
    source_device: str
    external_uid: str
    kind: str = "highlight"
    quote_text: str = ""
    note_text: str = ""
    chapter: str = ""
    location: str = ""
    progress_pct: int | None = None
    color: str = ""
    created_at: str | None = None
    updated_at: str = ""
    deleted: bool = False

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "book_key": self.book_key,
            "source_device": self.source_device,
            "external_uid": self.external_uid,
            "kind": self.kind,
            "quote_text": self.quote_text,
            "note_text": self.note_text,
            "chapter": self.chapter,
            "location": self.location,
            "progress_pct": self.progress_pct,
            "color": self.color,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
            "deleted": self.deleted,
        }


@dataclass(frozen=True)
class DeviceBookLink:
    device_family: str
    external_id: str
    book_key: str
    confidence: str = "exact"
    updated_at: str = ""

    def to_dict(self) -> dict:
        return {
            "device_family": self.device_family,
            "external_id": self.external_id,
            "book_key": self.book_key,
            "confidence": self.confidence,
            "updated_at": self.updated_at,
        }


@dataclass(frozen=True)
class SyncCursor:
    device_id: str
    last_synced_at: str
    last_cursor: str = ""
    stats_json: str = "{}"

    def to_dict(self) -> dict:
        return {
            "device_id": self.device_id,
            "last_synced_at": self.last_synced_at,
            "last_cursor": self.last_cursor,
            "stats_json": self.stats_json,
        }


def _row_to_highlight(row: sqlite3.Row) -> BookHighlight:
    return BookHighlight(
        id=int(row["id"]),
        book_key=str(row["book_key"]),
        source_device=str(row["source_device"]),
        external_uid=str(row["external_uid"]),
        kind=str(row["kind"]),
        quote_text=str(row["quote_text"] or ""),
        note_text=str(row["note_text"] or ""),
        chapter=str(row["chapter"] or ""),
        location=str(row["location"] or ""),
        progress_pct=int(row["progress_pct"]) if row["progress_pct"] is not None else None,
        color=str(row["color"] or ""),
        created_at=row["created_at"],
        updated_at=str(row["updated_at"] or ""),
        deleted=bool(int(row["deleted"] or 0)),
    )


def _row_to_device_link(row: sqlite3.Row) -> DeviceBookLink:
    return DeviceBookLink(
        device_family=str(row["device_family"]),
        external_id=str(row["external_id"]),
        book_key=str(row["book_key"]),
        confidence=str(row["confidence"] or "exact"),
        updated_at=str(row["updated_at"] or ""),
    )


def compute_target_status_and_progress(
    existing: ReadingItem | None,
    *,
    progress_pct: int,
    status_hint: str | None = None,
    device_updated_at: str | None = None,
    finished_pct: int = 95,
    conflict_policy: str = "newest",
) -> tuple[str | None, int, bool, str]:
    """Вычисляет итоговый ``(status, progress_pct, should_update, reason)`` с учётом политики конфликтов."""
    pct = max(0, min(100, int(progress_pct)))
    threshold = max(50, min(100, int(finished_pct or 95)))
    policy = str(conflict_policy or "newest").strip().lower()
    if policy not in VALID_CONFLICT_POLICIES:
        policy = "newest"

    hint = str(status_hint or "").strip().lower()
    if hint == "read" or pct >= threshold:
        cand_status = "read"
        cand_pct = 100 if (hint == "read" and pct == 0) else max(pct, threshold if pct >= threshold else 100)
        if hint == "read" and pct < 100:
            cand_pct = 100
    elif hint == "reading" or pct > 0:
        cand_status = "reading"
        cand_pct = pct
    else:
        return (
            existing.status if existing is not None else None,
            existing.progress_pct if existing is not None else 0,
            False,
            "unread_no_progress",
        )

    if existing is None:
        return cand_status, cand_pct, True, "new_item"

    # Не откатываем ручной статус read/dropped, если он новее или политика не device
    if existing.status in ("read", "dropped") and cand_status != existing.status:
        if policy == "max":
            return existing.status, existing.progress_pct, False, "protected_manual_status"
        if policy == "newest":
            if not device_updated_at or (existing.updated_at and device_updated_at <= existing.updated_at):
                return existing.status, existing.progress_pct, False, "protected_manual_status"

    if policy == "max":
        eff_pct = max(existing.progress_pct, cand_pct)
        eff_status = "read" if (existing.status == "read" or cand_status == "read" or eff_pct >= threshold) else cand_status
        if eff_status == existing.status and eff_pct == existing.progress_pct:
            return existing.status, existing.progress_pct, False, "no_change"
        return eff_status, eff_pct, True, "progress_advanced"

    if policy == "newest":
        if existing.updated_at and device_updated_at and device_updated_at < existing.updated_at:
            return existing.status, existing.progress_pct, False, "older_than_local"
        if existing.status == cand_status and existing.progress_pct == cand_pct:
            return existing.status, existing.progress_pct, False, "no_change"
        return cand_status, cand_pct, True, "updated_from_device"

    # policy == "device"
    if existing.status == cand_status and existing.progress_pct == cand_pct:
        return existing.status, existing.progress_pct, False, "no_change"
    return cand_status, cand_pct, True, "device_override"


class UserStateHighlightsMixin:
    """Миксин CRUD-операций для цитат, привязок устройств и курсоров синхронизации."""

    def upsert_highlights(self, highlights: Iterable[BookHighlight]) -> tuple[int, int]:
        """Идемпотентно вставляет/обновляет цитаты по ``(source_device, external_uid)``.

        Возвращает ``(inserted, updated)``. Удалённые пользователем (``deleted = 1``) записи не воскрешаются.
        """
        from core.user_state import utc_now_iso

        batch = list(highlights or ())
        if not batch:
            return 0, 0

        now_ts = utc_now_iso()
        inserted = 0
        updated = 0
        with self._lock:
            conn = self._ensure_open_and_loaded()
            with conn:
                for hl in batch:
                    bk = str(hl.book_key or "").strip()
                    src = str(hl.source_device or "").strip()
                    uid = str(hl.external_uid or "").strip()
                    if not bk or not src or not uid:
                        continue
                    kind = hl.kind if hl.kind in VALID_HIGHLIGHT_KINDS else "highlight"
                    pct = max(0, min(100, int(hl.progress_pct))) if hl.progress_pct is not None else None
                    upd = str(hl.updated_at or "").strip() or now_ts

                    row = conn.execute(
                        "SELECT id, book_key, kind, quote_text, note_text, chapter, location, "
                        "progress_pct, color, deleted FROM book_highlights "
                        "WHERE source_device = ? AND external_uid = ? LIMIT 1",
                        (src, uid),
                    ).fetchone()
                    if row is None:
                        conn.execute(
                            """
                            INSERT INTO book_highlights (
                                book_key, source_device, external_uid, kind,
                                quote_text, note_text, chapter, location,
                                progress_pct, color, created_at, updated_at, deleted
                            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                            """,
                            (
                                bk,
                                src,
                                uid,
                                kind,
                                str(hl.quote_text or ""),
                                str(hl.note_text or ""),
                                str(hl.chapter or ""),
                                str(hl.location or ""),
                                pct,
                                str(hl.color or ""),
                                hl.created_at,
                                upd,
                                1 if hl.deleted else 0,
                            ),
                        )
                        inserted += 1
                    else:
                        if int(row["deleted"] or 0):
                            continue
                        changed = (
                            str(row["book_key"]) != bk
                            or str(row["kind"]) != kind
                            or str(row["quote_text"] or "") != str(hl.quote_text or "")
                            or str(row["note_text"] or "") != str(hl.note_text or "")
                            or str(row["chapter"] or "") != str(hl.chapter or "")
                            or str(row["location"] or "") != str(hl.location or "")
                            or (int(row["progress_pct"]) if row["progress_pct"] is not None else None) != pct
                            or str(row["color"] or "") != str(hl.color or "")
                        )
                        if changed:
                            conn.execute(
                                """
                                UPDATE book_highlights SET
                                    book_key = ?, kind = ?, quote_text = ?, note_text = ?,
                                    chapter = ?, location = ?, progress_pct = ?, color = ?,
                                    updated_at = ?
                                WHERE id = ?
                                """,
                                (
                                    bk,
                                    kind,
                                    str(hl.quote_text or ""),
                                    str(hl.note_text or ""),
                                    str(hl.chapter or ""),
                                    str(hl.location or ""),
                                    pct,
                                    str(hl.color or ""),
                                    upd,
                                    int(row["id"]),
                                ),
                            )
                            updated += 1
        return inserted, updated

    def get_highlights(
        self,
        book_key_or_row: str | dict | None = None,
        *,
        include_deleted: bool = False,
    ) -> list[BookHighlight]:
        """Возвращает цитаты для конкретной книги (или все цитаты при ``book_key_or_row is None``)."""
        with self._lock:
            conn = self._ensure_open_and_loaded()
            del_sql = "" if include_deleted else "AND deleted = 0"
            if book_key_or_row is None:
                where = "" if include_deleted else "WHERE deleted = 0"
                rows = conn.execute(
                    f"SELECT * FROM book_highlights {where} "
                    f"ORDER BY book_key, COALESCE(progress_pct, 101), COALESCE(created_at, updated_at), id"
                ).fetchall()
                return [_row_to_highlight(r) for r in rows]

            key, fp = self._normalize_target(book_key_or_row)
            keys = [key]
            if fp and fp != key:
                keys.append(fp)
            ph = ",".join("?" for _ in keys)
            rows = conn.execute(
                f"SELECT * FROM book_highlights WHERE book_key IN ({ph}) {del_sql} "
                f"ORDER BY COALESCE(progress_pct, 101), COALESCE(created_at, updated_at), id",
                keys,
            ).fetchall()
            return [_row_to_highlight(r) for r in rows]

    def count_highlights(self, book_key_or_row: str | dict) -> int:
        """Возвращает количество активных (не удалённых) цитат/заметок книги."""
        key, fp = self._normalize_target(book_key_or_row)
        keys = [key] if (not fp or fp == key) else [key, fp]
        ph = ",".join("?" for _ in keys)
        with self._lock:
            conn = self._ensure_open_and_loaded()
            row = conn.execute(
                f"SELECT COUNT(*) AS cnt FROM book_highlights WHERE book_key IN ({ph}) AND deleted = 0",
                keys,
            ).fetchone()
            return int(row["cnt"] or 0) if row is not None else 0

    def delete_highlight(self, highlight_id: int, *, hard: bool = False) -> bool:
        """Мягко удаляет цитату (``deleted = 1``), чтобы повторная синхронизация не восстанавливала её."""
        from core.user_state import utc_now_iso

        hid = int(highlight_id)
        with self._lock:
            conn = self._ensure_open_and_loaded()
            with conn:
                if hard:
                    cur = conn.execute("DELETE FROM book_highlights WHERE id = ?", (hid,))
                else:
                    cur = conn.execute(
                        "UPDATE book_highlights SET deleted = 1, updated_at = ? WHERE id = ? AND deleted = 0",
                        (utc_now_iso(), hid),
                    )
            return cur.rowcount > 0

    def get_existing_highlight_uids(self, source_device: str) -> dict[str, tuple[str, str, bool]]:
        """Возвращает карту ``external_uid -> (quote_text, note_text, deleted)`` для быстрого планирования диффа."""
        src = str(source_device or "").strip()
        if not src:
            return {}
        with self._lock:
            conn = self._ensure_open_and_loaded()
            rows = conn.execute(
                "SELECT external_uid, quote_text, note_text, deleted FROM book_highlights WHERE source_device = ?",
                (src,),
            ).fetchall()
            return {
                str(r["external_uid"]): (
                    str(r["quote_text"] or ""),
                    str(r["note_text"] or ""),
                    bool(int(r["deleted"] or 0)),
                )
                for r in rows
            }

    # --- Привязки устройств (device_book_links) ---

    def link_device_book(
        self,
        device_family: str,
        external_id: str,
        book_key: str,
        *,
        confidence: str = "exact",
        now_iso: str | None = None,
    ) -> DeviceBookLink:
        """Сохраняет или обновляет привязку внешнего идентификатора книги на устройстве к ``book_key``."""
        from core.user_state import utc_now_iso

        fam = str(device_family or "").strip().lower()
        ext = str(external_id or "").strip()
        bk = str(book_key or "").strip()
        if not fam or not ext or not bk:
            raise ValueError("device_family, external_id and book_key must not be empty")
        conf = confidence if confidence in VALID_LINK_CONFIDENCES else "exact"
        ts = now_iso or utc_now_iso()
        with self._lock:
            conn = self._ensure_open_and_loaded()
            with conn:
                conn.execute(
                    """
                    INSERT INTO device_book_links (device_family, external_id, book_key, confidence, updated_at)
                    VALUES (?, ?, ?, ?, ?)
                    ON CONFLICT(device_family, external_id) DO UPDATE SET
                        book_key   = excluded.book_key,
                        confidence = excluded.confidence,
                        updated_at = excluded.updated_at
                    """,
                    (fam, ext, bk, conf, ts),
                )
        return DeviceBookLink(
            device_family=fam,
            external_id=ext,
            book_key=bk,
            confidence=conf,
            updated_at=ts,
        )

    def get_device_book_link(self, device_family: str, external_id: str) -> DeviceBookLink | None:
        fam = str(device_family or "").strip().lower()
        ext = str(external_id or "").strip()
        if not fam or not ext:
            return None
        with self._lock:
            conn = self._ensure_open_and_loaded()
            row = conn.execute(
                "SELECT * FROM device_book_links WHERE device_family = ? AND external_id = ? LIMIT 1",
                (fam, ext),
            ).fetchone()
            return _row_to_device_link(row) if row is not None else None

    def list_device_book_links(self, book_key: str | None = None) -> list[DeviceBookLink]:
        with self._lock:
            conn = self._ensure_open_and_loaded()
            if book_key:
                rows = conn.execute(
                    "SELECT * FROM device_book_links WHERE book_key = ? ORDER BY device_family, external_id",
                    (str(book_key).strip(),),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM device_book_links ORDER BY device_family, external_id"
                ).fetchall()
            return [_row_to_device_link(r) for r in rows]

    # --- Курсоры синхронизации (sync_cursors) ---

    def get_sync_cursor(self, device_id: str) -> SyncCursor | None:
        did = str(device_id or "").strip()
        if not did:
            return None
        with self._lock:
            conn = self._ensure_open_and_loaded()
            row = conn.execute(
                "SELECT * FROM sync_cursors WHERE device_id = ? LIMIT 1",
                (did,),
            ).fetchone()
            if row is None:
                return None
            return SyncCursor(
                device_id=str(row["device_id"]),
                last_synced_at=str(row["last_synced_at"] or ""),
                last_cursor=str(row["last_cursor"] or ""),
                stats_json=str(row["stats_json"] or "{}"),
            )

    def set_sync_cursor(
        self,
        device_id: str,
        *,
        last_synced_at: str | None = None,
        last_cursor: str = "",
        stats: dict | None = None,
    ) -> SyncCursor:
        from core.user_state import utc_now_iso

        did = str(device_id or "").strip()
        if not did:
            raise ValueError("device_id must not be empty")
        ts = last_synced_at or utc_now_iso()
        s_json = json.dumps(stats or {}, ensure_ascii=False)
        with self._lock:
            conn = self._ensure_open_and_loaded()
            with conn:
                conn.execute(
                    """
                    INSERT INTO sync_cursors (device_id, last_synced_at, last_cursor, stats_json)
                    VALUES (?, ?, ?, ?)
                    ON CONFLICT(device_id) DO UPDATE SET
                        last_synced_at = excluded.last_synced_at,
                        last_cursor    = excluded.last_cursor,
                        stats_json     = excluded.stats_json
                    """,
                    (did, ts, str(last_cursor or ""), s_json),
                )
        return SyncCursor(device_id=did, last_synced_at=ts, last_cursor=str(last_cursor or ""), stats_json=s_json)

    # --- Применение прогресса с ридера с политикой конфликтов ---

    def apply_device_progress(
        self,
        book_key_or_row: str | dict,
        *,
        progress_pct: int,
        status_hint: str | None = None,
        source_device: str | None = None,
        device_updated_at: str | None = None,
        finished_pct: int = 95,
        conflict_policy: str = "newest",
        fallback_fp: str | None = None,
        now_iso: str | None = None,
    ) -> tuple[ReadingItem | None, bool, str]:
        """Обновляет прогресс и статус книги данными с ридера с защитой ручных статусов.

        Возвращает ``(item, changed, reason)``.
        """
        from core.user_state import ReadingItem, utc_now_iso

        key, fp = self._normalize_target(book_key_or_row, fallback_fp=fallback_fp)
        ts = now_iso or device_updated_at or utc_now_iso()
        with self._lock:
            conn = self._ensure_open_and_loaded()
            existing = self._items_by_key.get(key)
            new_status, new_pct, should_update, reason = compute_target_status_and_progress(
                existing,
                progress_pct=progress_pct,
                status_hint=status_hint,
                device_updated_at=device_updated_at,
                finished_pct=finished_pct,
                conflict_policy=conflict_policy,
            )
            if not should_update or not new_status:
                return existing, False, reason

            started_at = existing.started_at if existing else None
            finished_at = existing.finished_at if existing else None
            if new_status in ("reading", "read") and not started_at:
                started_at = ts
            if new_status == "read" and not finished_at:
                finished_at = ts

            item = ReadingItem(
                book_key=key,
                fallback_fp=fp or (existing.fallback_fp if existing else ""),
                status=new_status,
                rating=existing.rating if existing else None,
                progress_pct=new_pct,
                started_at=started_at,
                finished_at=finished_at,
                user_note=existing.user_note if existing else "",
                source_device=source_device or (existing.source_device if existing else None),
                updated_at=ts,
            )
            try:
                with conn:
                    self._upsert_item_locked(conn, item)
            except Exception:
                self._reload_cache_locked()
                raise
            return item, True, reason

    # --- KOSync (KOReader Progress Sync) ---

    def upsert_kosync_progress(
        self,
        *,
        document: str,
        progress: str = "",
        percentage: float = 0.0,
        device: str = "KOReader",
        device_id: str = "",
        timestamp: int | None = None,
        conflict_policy: str = "newest",
    ) -> dict:
        """Сохраняет прогресс KOSync в ``sync_cursors`` и обновляет связанную книгу в ``reading_items``."""
        import time
        from datetime import UTC, datetime

        doc = str(document or "").strip()
        if not doc:
            raise ValueError("KOSync document must not be empty")
        pct_f = max(0.0, min(1.0, float(percentage or 0.0)))
        ts_int = int(timestamp if timestamp is not None else time.time())
        iso_ts = datetime.fromtimestamp(ts_int, tz=UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
        payload = {
            "document": doc,
            "progress": str(progress or ""),
            "percentage": pct_f,
            "device": str(device or "KOReader").strip() or "KOReader",
            "device_id": str(device_id or "").strip(),
            "timestamp": ts_int,
        }
        self.set_sync_cursor(
            f"kosync:{doc}",
            last_synced_at=iso_ts,
            last_cursor=payload["progress"],
            stats=payload,
        )

        # Если книга уже привязана в device_book_links (например, после синхронизации .sdr),
        # сразу обновляем прогресс в трекере чтения
        link = self.get_device_book_link("koreader", f"koreader:{doc}") or self.get_device_book_link("koreader", doc)
        if link is not None:
            pct_int = int(round(pct_f * 100.0))
            self.apply_device_progress(
                link.book_key,
                progress_pct=pct_int,
                status_hint="read" if pct_int >= 95 else ("reading" if pct_int > 0 else None),
                source_device=f"kosync:{payload['device']}",
                device_updated_at=iso_ts,
                conflict_policy=conflict_policy,
            )
        return payload

    def get_kosync_progress(self, document: str) -> dict | None:
        """Возвращает сохранённый прогресс KOSync для документа (или синтезирует из ``reading_items`` по привязке)."""
        from datetime import UTC, datetime

        doc = str(document or "").strip()
        if not doc:
            return None
        cur = self.get_sync_cursor(f"kosync:{doc}")
        if cur is not None:
            try:
                data = json.loads(cur.stats_json or "{}")
            except json.JSONDecodeError:
                data = {}
            if isinstance(data, dict) and data.get("document"):
                return {
                    "document": str(data.get("document") or doc),
                    "progress": str(data.get("progress") or cur.last_cursor or ""),
                    "percentage": float(data.get("percentage") or 0.0),
                    "device": str(data.get("device") or "KOReader"),
                    "device_id": str(data.get("device_id") or ""),
                    "timestamp": int(data.get("timestamp") or 0),
                }

        # Фолбэк: отдаём прогресс из трекера чтения, если документ привязан к книге
        link = self.get_device_book_link("koreader", f"koreader:{doc}") or self.get_device_book_link("koreader", doc)
        if link is None:
            return None
        item = self.get_item(link.book_key)
        if item is None or item.progress_pct <= 0:
            return None
        ts_int = 0
        if item.updated_at:
            try:
                iso = item.updated_at[:-1] + "+00:00" if item.updated_at.endswith("Z") else item.updated_at
                ts_int = int(datetime.fromisoformat(iso).astimezone(UTC).timestamp())
            except ValueError:
                ts_int = 0
        return {
            "document": doc,
            "progress": "",
            "percentage": round(max(0, min(100, int(item.progress_pct))) / 100.0, 4),
            "device": str(item.source_device or "FBC GUI"),
            "device_id": "fbc_gui",
            "timestamp": ts_int,
        }
