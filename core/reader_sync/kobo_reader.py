"""Read-only адаптер извлечения прогресса чтения и цитат из KoboReader.sqlite."""

from __future__ import annotations

import hashlib
import os
import sqlite3
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import unquote

from core.kobo_db import find_kobo_sqlite_path
from core.logger import get_logger
from core.reader_sync.models import (
    DeviceHighlightRecord,
    DeviceReadingRecord,
    DeviceSyncSnapshot,
)

logger = get_logger("reader_sync.kobo")

_ONBOARD_PREFIX = "file:///mnt/onboard/"


def _normalize_iso_timestamp(raw: object) -> str | None:
    txt = str(raw or "").strip()
    if not txt:
        return None
    cleaned = txt.replace(" ", "T")
    if cleaned.endswith("Z"):
        cleaned = cleaned[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(cleaned)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=UTC)
        return dt.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    except ValueError:
        return txt[:19] + "Z" if len(txt) >= 19 and txt[4:5] == "-" else None


def _rel_path_from_content_id(content_id: str) -> str:
    cid = str(content_id or "").strip()
    if cid.startswith(_ONBOARD_PREFIX):
        rel = unquote(cid[len(_ONBOARD_PREFIX) :]).lstrip("/")
        return rel
    if cid.startswith("file://"):
        return unquote(cid[7:]).lstrip("/")
    return ""


def _title_from_filename(filename: str) -> str:
    base = str(filename or "").strip()
    for ext in (".kepub.epub", ".fb2.zip", ".epub", ".kepub", ".pdf", ".mobi", ".cbz", ".cbr"):
        if base.lower().endswith(ext):
            base = base[: -len(ext)]
            break
    return base.strip() or filename


def _table_columns(conn: sqlite3.Connection, table_name: str) -> set[str]:
    try:
        rows = conn.execute(f"PRAGMA table_info({table_name})").fetchall()
        return {str(r[1]) for r in rows if len(r) >= 2}
    except sqlite3.Error:
        return set()


def _open_kobo_readonly(sqlite_path: str) -> sqlite3.Connection:
    """Открывает KoboReader.sqlite строго в read-only режиме через SQLite URI."""
    abs_path = os.path.abspath(sqlite_path)
    uri_base = Path(abs_path).as_uri()
    try:
        conn = sqlite3.connect(f"{uri_base}?mode=ro", uri=True, timeout=5.0)
        conn.row_factory = sqlite3.Row
        conn.execute("SELECT 1 FROM sqlite_master LIMIT 1").fetchone()
        return conn
    except sqlite3.OperationalError:
        # На read-only томах без прав на создание WAL/SHM помогает immutable=1
        conn = sqlite3.connect(f"{uri_base}?mode=ro&immutable=1", uri=True, timeout=5.0)
        conn.row_factory = sqlite3.Row
        return conn


def _derive_device_id(kobo_root: str) -> str:
    vol_name = os.path.basename(os.path.normpath(kobo_root)) or "kobo"
    slug = "".join(ch.lower() if ch.isalnum() else "_" for ch in vol_name).strip("_")
    return f"kobo:{slug or 'default'}"


def _clamp_progress(val: object) -> int | None:
    if val is None or val == "":
        return None
    try:
        num = float(val)
    except (TypeError, ValueError):
        return None
    if num < 0:
        return 0
    if num > 100:
        return 100
    return int(round(num))


def _chapter_progress_pct(val: object) -> int | None:
    if val is None or val == "":
        return None
    try:
        num = float(val)
    except (TypeError, ValueError):
        return None
    if 0.0 <= num <= 1.0:
        return int(round(num * 100))
    if 1.0 < num <= 100.0:
        return int(round(num))
    return None


def _is_hidden_flag(val: object) -> bool:
    if val is None:
        return False
    if isinstance(val, bool):
        return val
    return str(val).strip().lower() in ("true", "1", "yes")


def read_kobo_reading_state(
    target_dir: str,
    *,
    device_id: str = "",
    device_name: str = "Kobo",
) -> DeviceSyncSnapshot:
    """Считывает прогресс чтения и цитаты из ``.kobo/KoboReader.sqlite`` в режиме read-only.

    Поднимает ``FileNotFoundError``, если в ``target_dir`` (или родителях тома) не найдена база Kobo.
    """
    kobo_root, sqlite_path = find_kobo_sqlite_path(target_dir)
    if not sqlite_path or not os.path.isfile(sqlite_path):
        raise FileNotFoundError(f"KoboReader.sqlite not found for {target_dir!r}")

    eff_device_id = str(device_id or "").strip() or _derive_device_id(kobo_root)
    eff_device_name = str(device_name or "").strip() or os.path.basename(os.path.normpath(kobo_root)) or "Kobo"
    warnings: list[str] = []

    conn = _open_kobo_readonly(sqlite_path)
    try:
        content_cols = _table_columns(conn, "content")
        if "ContentID" not in content_cols:
            raise RuntimeError("KoboReader.sqlite does not contain valid 'content' table")

        bookmark_cols = _table_columns(conn, "Bookmark")

        # 1. Сначала читаем закладки/цитаты, чтобы знать, у каких книг есть выделения
        highlights: list[DeviceHighlightRecord] = []
        books_with_highlights: set[str] = set()
        if bookmark_cols and "VolumeID" in bookmark_cols:
            bm_select = [
                col
                for col in (
                    "BookmarkID",
                    "VolumeID",
                    "ContentID",
                    "StartContainerPath",
                    "Text",
                    "Annotation",
                    "ChapterProgress",
                    "DateCreated",
                    "DateModified",
                    "Hidden",
                    "Type",
                    "Color",
                )
                if col in bookmark_cols
            ]
            bm_rows = conn.execute(f"SELECT {', '.join(bm_select)} FROM Bookmark").fetchall()
            for r in bm_rows:
                keys = r.keys()
                if "Hidden" in keys and _is_hidden_flag(r["Hidden"]):
                    continue
                vol_id = str(r["VolumeID"] or "").strip()
                if not vol_id:
                    continue
                quote_text = str(r["Text"] or "").strip() if "Text" in keys else ""
                note_text = str(r["Annotation"] or "").strip() if "Annotation" in keys else ""
                raw_type = str(r["Type"] or "").strip().lower() if "Type" in keys else ""

                if quote_text:
                    kind = "highlight"
                elif note_text:
                    kind = "note"
                elif raw_type in ("highlight", "note", "bookmark"):
                    kind = raw_type
                else:
                    kind = "bookmark"

                # Пропускаем пустые технические закладки без текста, заметки и позиции
                loc = ""
                if "StartContainerPath" in keys and r["StartContainerPath"]:
                    loc = str(r["StartContainerPath"]).strip()
                chapter = ""
                if "ContentID" in keys and r["ContentID"]:
                    cid_str = str(r["ContentID"]).strip()
                    if "#" in cid_str:
                        chapter = cid_str.rsplit("#", 1)[-1]
                    elif "/" in cid_str:
                        chapter = cid_str.rsplit("/", 1)[-1]
                    if not loc:
                        loc = cid_str

                if not quote_text and not note_text and not loc:
                    continue

                raw_uid = str(r["BookmarkID"] or "").strip() if "BookmarkID" in keys else ""
                if not raw_uid:
                    payload = f"{vol_id}|{loc}|{quote_text[:80]}|{note_text[:80]}".encode()
                    raw_uid = hashlib.sha1(payload).hexdigest()[:20]

                pct = _chapter_progress_pct(r["ChapterProgress"]) if "ChapterProgress" in keys else None
                color = str(r["Color"] or "").strip() if "Color" in keys and r["Color"] is not None else ""
                created_at = _normalize_iso_timestamp(r["DateCreated"]) if "DateCreated" in keys else None
                updated_at = (
                    _normalize_iso_timestamp(r["DateModified"]) if "DateModified" in keys else None
                ) or created_at

                highlights.append(
                    DeviceHighlightRecord(
                        external_uid=raw_uid,
                        external_book_id=vol_id,
                        kind=kind,
                        quote_text=quote_text,
                        note_text=note_text,
                        chapter=chapter,
                        location=loc,
                        progress_pct=pct,
                        color=color,
                        created_at=created_at,
                        updated_at=updated_at,
                    )
                )
                books_with_highlights.add(vol_id)
        elif not bookmark_cols:
            warnings.append("KoboReader.sqlite has no Bookmark table; reading progress only.")

        # 2. Читаем книги из content (ContentType = '6')
        c_select = [
            col
            for col in (
                "ContentID",
                "ContentType",
                "Title",
                "BookTitle",
                "Attribution",
                "ReadStatus",
                "___PercentRead",
                "DateLastRead",
                "Hidden",
            )
            if col in content_cols
        ]
        where_sql = "WHERE ContentType = '6'" if "ContentType" in content_cols else ""
        c_rows = conn.execute(f"SELECT {', '.join(c_select)} FROM content {where_sql}").fetchall()

        records: list[DeviceReadingRecord] = []
        seen_cids: set[str] = set()
        for r in c_rows:
            keys = r.keys()
            if "Hidden" in keys and _is_hidden_flag(r["Hidden"]):
                continue
            cid = str(r["ContentID"] or "").strip()
            if not cid or cid in seen_cids:
                continue

            raw_status = int(r["ReadStatus"] or 0) if "ReadStatus" in keys and r["ReadStatus"] is not None else 0
            pct = _clamp_progress(r["___PercentRead"]) if "___PercentRead" in keys else None
            last_read = _normalize_iso_timestamp(r["DateLastRead"]) if "DateLastRead" in keys else None

            status: str | None = None
            is_finished = False
            if raw_status == 2:
                status = "read"
                pct = 100
                is_finished = True
            elif raw_status == 1:
                status = "reading"
                if pct is None:
                    pct = 0
            elif pct is not None and pct > 0:
                status = "read" if pct >= 100 else "reading"
                is_finished = status == "read"

            has_bm = cid in books_with_highlights
            if status is None and not has_bm:
                continue

            rel_path = _rel_path_from_content_id(cid)
            filename = os.path.basename(rel_path) if rel_path else ""
            title = ""
            if "Title" in keys and r["Title"]:
                title = str(r["Title"]).strip()
            if not title and "BookTitle" in keys and r["BookTitle"]:
                title = str(r["BookTitle"]).strip()
            if not title and filename:
                title = _title_from_filename(filename)
            if not title:
                title = cid

            author = str(r["Attribution"] or "").strip() if "Attribution" in keys else ""

            records.append(
                DeviceReadingRecord(
                    device_family="kobo",
                    external_id=cid,
                    title=title,
                    author=author,
                    filename=filename,
                    rel_path=rel_path,
                    status=status,
                    progress_pct=pct,
                    last_read_at=last_read,
                    is_finished=is_finished,
                )
            )
            seen_cids.add(cid)

        # Если есть закладки для книг, не попавших в content (например, нестандартный ContentType), добавим stub-запись
        for vol_id in sorted(books_with_highlights - seen_cids):
            rel_path = _rel_path_from_content_id(vol_id)
            filename = os.path.basename(rel_path) if rel_path else ""
            records.append(
                DeviceReadingRecord(
                    device_family="kobo",
                    external_id=vol_id,
                    title=_title_from_filename(filename) if filename else vol_id,
                    author="",
                    filename=filename,
                    rel_path=rel_path,
                    status=None,
                    progress_pct=None,
                    last_read_at=None,
                    is_finished=False,
                )
            )
    finally:
        try:
            conn.close()
        except Exception:
            pass

    logger.info(
        "Считан KoboReader.sqlite (%s): книг с прогрессом/цитатами=%d, цитат=%d",
        sqlite_path,
        len(records),
        len(highlights),
    )
    return DeviceSyncSnapshot(
        device_family="kobo",
        device_id=eff_device_id,
        device_name=eff_device_name,
        source_path=sqlite_path,
        records=tuple(records),
        highlights=tuple(highlights),
        warnings=tuple(warnings),
    )
