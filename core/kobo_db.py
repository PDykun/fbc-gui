"""Нативный драйвер базы данных Kobo (KoboReader.sqlite).

Обеспечивает:
- автоматическое создание коллекций/полок (``Shelf`` / ``ShelfContent``) на ридере по названию серии и/или жанра;
- запись метаданных серии (``Series``, ``SeriesNumber``, ``SeriesID``) с первого подключения без «двойного переподключения» кабеля
  (через создание минимальной предзаписи в ``content`` до индексации Kobo или обновление существующей записи);
- резервную копию ``KoboReader.sqlite.fbc.bak`` и проверку целостности перед транзакцией.
"""

from __future__ import annotations

import os
import sqlite3
import tempfile
import uuid
import xml.etree.ElementTree as ET
import zipfile
from datetime import UTC, datetime
from pathlib import Path

from core.epub_xml_utils import EpubError, _safe_parse_xml
from core.fb2_genres import get_genre_label, normalize_genre_list
from core.fs_utils import atomic_replace, ensure_within_dir, normalize_nfc
from core.i18n import tr
from core.logger import get_logger
from core.zip_security import read_zip_entry_streaming, validate_zip_entries_count

logger = get_logger("kobo_db")

KOBO_SHELF_MODES = ("off", "series", "genre", "series_and_genre")

_MAX_OPF_BYTES = 2 * 1024 * 1024  # 2 MB


def find_kobo_sqlite_path(target_dir: str) -> tuple[str, str]:
    """Ищет ``.kobo/KoboReader.sqlite``, поднимаясь от target_dir до корня тома (макс. 4 уровня).

    Возвращает кортеж ``(kobo_root, sqlite_path)`` или ``("", "")``, если том не является ридером Kobo.
    """
    if not target_dir:
        return "", ""
    cur = os.path.abspath(str(target_dir))
    for _ in range(5):
        cand = os.path.join(cur, ".kobo", "KoboReader.sqlite")
        if os.path.isfile(cand):
            return cur, cand
        parent = os.path.dirname(cur)
        if not parent or parent == cur:
            break
        cur = parent
    return "", ""


def compute_kobo_content_id(kobo_root: str, book_path: str) -> str:
    """Формирует канонический Kobo ``ContentID`` вида ``file:///mnt/onboard/<rel/path>``."""
    root_real = Path(os.path.abspath(kobo_root)).resolve()
    book_real = ensure_within_dir(
        root_real,
        os.path.abspath(book_path),
        error_cls=ValueError,
        error_message=f"Book path {book_path!r} is outside Kobo root {kobo_root!r}",
    )
    rel_posix = book_real.relative_to(root_real).as_posix().lstrip("/")
    return f"file:///mnt/onboard/{rel_posix}"


def _kobo_mime_type(book_path: str) -> str:
    low = str(book_path or "").lower()
    if low.endswith(".kepub.epub") or low.endswith(".kepub"):
        return "application/x-kobo-epub+zip"
    if low.endswith(".epub"):
        return "application/epub+zip"
    if low.endswith(".pdf"):
        return "application/pdf"
    if low.endswith(".mobi"):
        return "application/x-mobipocket-ebook"
    if low.endswith(".cbz"):
        return "application/x-cbz"
    if low.endswith(".cbr"):
        return "application/x-cbr"
    return "application/epub+zip"


def _kobo_utc_timestamp() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _safe_parse_xml_bytes(raw: bytes) -> ET.Element | None:
    if not raw:
        return None
    try:
        return _safe_parse_xml(raw)
    except (EpubError, ET.ParseError, ValueError):
        return None


def _extract_epub_opf_metadata(book_path: str) -> dict:
    """Безопасно извлекает title, author, series, series_index, genres из OPF внутри EPUB/KEPUB."""
    meta = {"title": "", "author": "", "series": "", "series_index": "", "genres": []}
    if not book_path or not os.path.isfile(book_path):
        return meta
    low = book_path.lower()
    if not low.endswith((".epub", ".kepub")):
        return meta
    try:
        with zipfile.ZipFile(book_path, "r") as zf:
            infos = validate_zip_entries_count(zf)
            by_name = {info.filename: info for info in infos}
            opf_path = ""
            if "META-INF/container.xml" in by_name:
                c_bytes = read_zip_entry_streaming(zf, by_name["META-INF/container.xml"], max_bytes=256 * 1024)
                c_root = _safe_parse_xml_bytes(c_bytes)
                if c_root is not None:
                    for elem in c_root.iter():
                        if elem.tag.endswith("rootfile") and elem.attrib.get("full-path"):
                            opf_path = elem.attrib["full-path"].lstrip("/")
                            break
            if not opf_path:
                for info in infos:
                    if info.filename.lower().endswith(".opf"):
                        opf_path = info.filename
                        break
            if not opf_path or opf_path not in by_name:
                return meta
            opf_bytes = read_zip_entry_streaming(zf, by_name[opf_path], max_bytes=_MAX_OPF_BYTES)
    except Exception as e:
        logger.debug("Не удалось прочитать OPF из '%s': %s", os.path.basename(book_path), e)
        return meta

    root = _safe_parse_xml_bytes(opf_bytes)
    if root is None:
        return meta

    authors: list[str] = []
    subjects: list[str] = []
    collection_id = ""
    meta_by_refines: dict[str, dict[str, str]] = {}

    for elem in root.iter():
        tag = elem.tag.rsplit("}", 1)[-1].lower()
        text = (elem.text or "").strip()
        if tag == "title" and not meta["title"] and text:
            meta["title"] = text
        elif tag == "creator" and text:
            authors.append(text)
        elif tag == "subject" and text:
            subjects.append(text)
        elif tag == "meta":
            name = (elem.attrib.get("name") or "").strip().lower()
            content = (elem.attrib.get("content") or "").strip()
            prop = (elem.attrib.get("property") or "").strip().lower()
            refines = (elem.attrib.get("refines") or "").strip().lstrip("#")
            elem_id = (elem.attrib.get("id") or "").strip()
            if name == "calibre:series" and content and not meta["series"]:
                meta["series"] = content
            elif name == "calibre:series_index" and content and not meta["series_index"]:
                meta["series_index"] = content
            elif prop == "belongs-to-collection" and text and not meta["series"]:
                meta["series"] = text
                collection_id = elem_id
            elif prop == "group-position" and text:
                if refines:
                    meta_by_refines.setdefault(refines, {})["group-position"] = text
                elif not meta["series_index"]:
                    meta["series_index"] = text

    if collection_id and not meta["series_index"]:
        pos = (meta_by_refines.get(collection_id) or {}).get("group-position", "")
        if pos:
            meta["series_index"] = pos

    if authors:
        meta["author"] = ", ".join(dict.fromkeys(authors))
    if subjects:
        meta["genres"] = list(dict.fromkeys(subjects))
    return meta


def extract_book_metadata_for_kobo(book_path: str, explicit_meta: dict | None = None) -> dict:
    """Объединяет явные метаданные очереди/FB2 и метаданные из EPUB/KEPUB OPF или CBZ ComicInfo.xml для записи в Kobo DB."""
    if str(book_path or "").lower().endswith((".cbz", ".cbr")):
        from core.comic_importer import extract_cbz_metadata_for_kobo

        opf_meta = extract_cbz_metadata_for_kobo(book_path)
    else:
        opf_meta = _extract_epub_opf_metadata(book_path)
    src = explicit_meta if isinstance(explicit_meta, dict) else {}

    title = str(src.get("title") or opf_meta.get("title") or "").strip()
    if not title:
        base = os.path.basename(book_path)
        for ext in (".kepub.epub", ".epub", ".pdf", ".mobi", ".cbz", ".cbr"):
            if base.lower().endswith(ext):
                base = base[: -len(ext)]
                break
        title = base.strip() or os.path.basename(book_path)

    author = str(src.get("author") or "").strip()
    if not author:
        parts = [str(src.get(k) or "").strip() for k in ("first", "mid", "last")]
        parts = [p for p in parts if p]
        author = " ".join(parts) if parts else str(opf_meta.get("author") or "").strip()

    series = str(src.get("series") or opf_meta.get("series") or "").strip()
    raw_num = src.get("num") if src.get("num") not in (None, "") else (
        src.get("series_index") if src.get("series_index") not in (None, "") else opf_meta.get("series_index", "")
    )
    series_num = str(raw_num or "").strip()

    raw_genres = src.get("genres")
    if not raw_genres and src.get("genre"):
        raw_genres = [src.get("genre")]
    if not raw_genres:
        raw_genres = opf_meta.get("genres") or []

    genre_labels: list[str] = []
    seen_g: set[str] = set()
    for code in normalize_genre_list(raw_genres):
        lbl = get_genre_label(code, tr) or code
        lbl_clean = str(lbl).strip()
        if lbl_clean and lbl_clean.lower() not in seen_g:
            seen_g.add(lbl_clean.lower())
            genre_labels.append(lbl_clean)

    return {
        "title": title,
        "author": author,
        "series": series,
        "series_index": series_num,
        "genres": genre_labels,
    }


def _normalize_series_number(raw: str) -> str:
    txt = str(raw or "").strip()
    if not txt:
        return ""
    try:
        val = float(txt.replace(",", "."))
        if val.is_integer():
            return str(int(val))
        return f"{val:g}"
    except ValueError:
        return txt


def _table_columns(conn: sqlite3.Connection, table_name: str) -> set[str]:
    cur = conn.execute(f"PRAGMA table_info({table_name})")
    return {str(row[1]) for row in cur.fetchall() if len(row) >= 2}


def _ensure_shelf(conn: sqlite3.Connection, shelf_cols: set[str], shelf_name: str, now_ts: str) -> tuple[str, bool]:
    """Гарантирует существование полки (Shelf) в KoboReader.sqlite. Возвращает (internal_name, created)."""
    name = str(shelf_name or "").strip()
    if not name:
        return "", False

    cur = conn.execute(
        "SELECT InternalName, Id, _IsDeleted FROM Shelf WHERE Name = ? OR InternalName = ? LIMIT 1",
        (name, name),
    )
    row = cur.fetchone()
    if row is not None:
        raw_internal = str(row[0] or "").strip()
        raw_id = str(row[1] or "").strip()
        internal = raw_internal or raw_id or name
        is_deleted = str(row[2] or "").lower() == "true"
        if is_deleted:
            set_parts = ["_IsDeleted = 'false'"]
            params: list[object] = []
            if not raw_internal and "InternalName" in shelf_cols:
                set_parts.append("InternalName = ?")
                params.append(internal)
            if "LastModified" in shelf_cols:
                set_parts.append("LastModified = ?")
                params.append(now_ts)
            if "_IsVisible" in shelf_cols:
                set_parts.append("_IsVisible = 'true'")
            if "_IsSynced" in shelf_cols:
                set_parts.append("_IsSynced = 'false'")
            if raw_internal:
                where_clause = "InternalName = ?"
                params.append(raw_internal)
            elif raw_id:
                where_clause = "Id = ?"
                params.append(raw_id)
            else:
                where_clause = "Name = ?"
                params.append(name)
            conn.execute(f"UPDATE Shelf SET {', '.join(set_parts)} WHERE {where_clause}", params)
            return internal, True
        return internal, False

    shelf_id = str(uuid.uuid4())
    candidate_vals = {
        "CreationDate": now_ts,
        "Id": shelf_id,
        "InternalName": name,
        "LastModified": now_ts,
        "Name": name,
        "Type": "UserTag",
        "_IsDeleted": "false",
        "_IsVisible": "true",
        "_IsSynced": "false",
        "_SyncTime": now_ts,
    }
    cols = [c for c in candidate_vals if c in shelf_cols]
    if not cols:
        return "", False
    placeholders = ", ".join("?" for _ in cols)
    conn.execute(
        f"INSERT INTO Shelf ({', '.join(cols)}) VALUES ({placeholders})",
        [candidate_vals[c] for c in cols],
    )
    return name, True


def _link_book_to_shelf(
    conn: sqlite3.Connection,
    sc_cols: set[str],
    shelf_internal_name: str,
    content_id: str,
    now_ts: str,
) -> bool:
    """Связывает книгу (ContentId) с полкой (ShelfName) в таблице ShelfContent."""
    if not shelf_internal_name or not content_id:
        return False
    cur = conn.execute(
        "SELECT _IsDeleted FROM ShelfContent WHERE ShelfName = ? AND ContentId = ? LIMIT 1",
        (shelf_internal_name, content_id),
    )
    row = cur.fetchone()
    if row is not None:
        if str(row[0] or "").lower() == "true":
            set_parts = ["_IsDeleted = 'false'"]
            params: list[object] = []
            if "DateModified" in sc_cols:
                set_parts.append("DateModified = ?")
                params.append(now_ts)
            if "_IsSynced" in sc_cols:
                set_parts.append("_IsSynced = 'false'")
            params.extend([shelf_internal_name, content_id])
            conn.execute(
                f"UPDATE ShelfContent SET {', '.join(set_parts)} WHERE ShelfName = ? AND ContentId = ?",
                params,
            )
            return True
        return False

    candidate_vals = {
        "ShelfName": shelf_internal_name,
        "ContentId": content_id,
        "DateModified": now_ts,
        "_IsDeleted": "false",
        "_IsSynced": "false",
    }
    cols = [c for c in candidate_vals if c in sc_cols]
    if not cols:
        return False
    placeholders = ", ".join("?" for _ in cols)
    conn.execute(
        f"INSERT INTO ShelfContent ({', '.join(cols)}) VALUES ({placeholders})",
        [candidate_vals[c] for c in cols],
    )
    return True


def _upsert_kobo_content_series(
    conn: sqlite3.Connection,
    content_cols: set[str],
    content_id: str,
    book_path: str,
    meta: dict,
    now_ts: str,
    *,
    write_series_first_plug: bool,
) -> tuple[bool, bool]:
    """Обновляет серию существующей записи в ``content`` или вставляет предзапись с первого подключения.

    Возвращает ``(updated_existing, inserted_stub)``.
    """
    series = meta.get("series", "")
    series_num = _normalize_series_number(meta.get("series_index", ""))

    cur = conn.execute("SELECT ContentID FROM content WHERE ContentID = ? LIMIT 1", (content_id,))
    exists = cur.fetchone() is not None

    if exists:
        if not series:
            return False, False
        set_parts: list[str] = []
        params: list[object] = []
        if "Series" in content_cols:
            set_parts.append("Series = ?")
            params.append(series)
        if "SeriesNumber" in content_cols and series_num:
            set_parts.append("SeriesNumber = ?")
            params.append(series_num)
        if "SeriesID" in content_cols:
            set_parts.append("SeriesID = COALESCE(NULLIF(SeriesID, ''), ?)")
            params.append(series)
        if not set_parts:
            return False, False
        params.append(content_id)
        conn.execute(f"UPDATE content SET {', '.join(set_parts)} WHERE ContentID = ?", params)
        return True, False

    if not write_series_first_plug:
        return False, False

    # Вставляем минимальную предзапись в content, чтобы Kobo сохранил серию и привязку к полкам
    # с первого же подключения (без повторного переподключения кабеля).
    try:
        fsize = int(os.path.getsize(book_path))
    except OSError:
        fsize = 0
    candidate_vals = {
        "ContentID": content_id,
        "ContentType": "6",
        "MimeType": _kobo_mime_type(book_path),
        "BookID": None,
        "BookTitle": meta.get("title") or os.path.basename(book_path),
        "Title": meta.get("title") or os.path.basename(book_path),
        "Attribution": meta.get("author") or "",
        "Series": series or None,
        "SeriesNumber": series_num or None,
        "SeriesID": series or None,
        "DateCreated": now_ts,
        "DateLastRead": None,
        "___SyncTime": now_ts,
        "___UserID": "local",
        "___FileSize": fsize,
        "IsDownloaded": "true",
        "ReadStatus": 0,
        "Hidden": "false",
    }
    cols = [c for c in candidate_vals if c in content_cols]
    if "ContentID" not in cols or "ContentType" not in cols:
        return False, False
    placeholders = ", ".join("?" for _ in cols)
    conn.execute(
        f"INSERT INTO content ({', '.join(cols)}) VALUES ({placeholders})",
        [candidate_vals[c] for c in cols],
    )
    return False, True


def _resolve_target_shelves(meta: dict, shelf_mode: str) -> list[str]:
    mode = str(shelf_mode or "series").strip().lower()
    if mode not in KOBO_SHELF_MODES or mode == "off":
        return []
    shelves: list[str] = []
    seen: set[str] = set()

    def _add(name: str) -> None:
        clean = str(name or "").strip()
        if clean and clean.lower() not in seen:
            seen.add(clean.lower())
            shelves.append(clean)

    if mode in ("series", "series_and_genre") and meta.get("series"):
        _add(meta["series"])
    if mode in ("genre", "series_and_genre"):
        for g in meta.get("genres") or []:
            _add(g)
    return shelves


def sync_kobo_database(
    target_dir: str,
    synced_book_paths: list[str],
    *,
    book_metadata_map: dict[str, dict] | None = None,
    shelf_mode: str = "series",
    write_series_first_plug: bool = True,
    dry_run: bool = False,
    require_backup: bool = True,
) -> dict:
    """Обновляет ``KoboReader.sqlite`` на смонтированном ридере Kobo: серии + автополки.

    Если ``target_dir`` не относится к тому Kobo (нет ``.kobo/KoboReader.sqlite``), возвращает
    ``{"applied": False, ...}`` без ошибки.
    """
    result = {
        "applied": False,
        "db_path": "",
        "updated_books": 0,
        "inserted_stubs": 0,
        "shelves_created": [],
        "shelf_links": 0,
        "synced_content_ids": [],
        "dry_run": bool(dry_run),
    }
    kobo_root, sqlite_path = find_kobo_sqlite_path(target_dir)
    if not sqlite_path:
        return result

    result["db_path"] = sqlite_path
    norm_shelf_mode = str(shelf_mode or "series").strip().lower()
    if norm_shelf_mode not in KOBO_SHELF_MODES:
        norm_shelf_mode = "series"

    if not synced_book_paths or (norm_shelf_mode == "off" and not write_series_first_plug):
        return result

    meta_map = book_metadata_map or {}

    def _lookup_explicit_meta(book_fp: str) -> dict | None:
        abs_p = os.path.abspath(book_fp)
        bname = os.path.basename(abs_p)
        abs_p_nfc = normalize_nfc(abs_p)
        bname_nfc = normalize_nfc(bname)
        for key in (
            abs_p,
            os.path.normcase(abs_p),
            abs_p_nfc,
            os.path.normcase(abs_p_nfc),
            bname,
            bname.lower(),
            bname_nfc,
            bname_nfc.lower(),
        ):
            if key in meta_map and isinstance(meta_map[key], dict):
                return meta_map[key]
        return None

    prepared_items = []
    for bp in synced_book_paths:
        if not bp:
            continue
        abs_bp = os.path.abspath(bp)
        meta = extract_book_metadata_for_kobo(abs_bp, explicit_meta=_lookup_explicit_meta(abs_bp))
        content_id = compute_kobo_content_id(kobo_root, abs_bp)
        shelves = _resolve_target_shelves(meta, norm_shelf_mode)
        prepared_items.append((abs_bp, content_id, meta, shelves))

    if not prepared_items:
        return result

    if dry_run:
        result["applied"] = True
        planned_shelves: list[str] = []
        seen_s: set[str] = set()
        for _bp, _cid, meta, shelves in prepared_items:
            if meta.get("series"):
                result["updated_books"] += 1
            for s in shelves:
                if s.lower() not in seen_s:
                    seen_s.add(s.lower())
                    planned_shelves.append(s)
                result["shelf_links"] += 1
        result["shelves_created"] = planned_shelves
        return result

    backup_path = sqlite_path + ".fbc.bak"
    conn = None
    try:
        conn = sqlite3.connect(sqlite_path, timeout=15.0)
        chk = conn.execute("PRAGMA quick_check").fetchone()
        if not chk or str(chk[0]).lower() != "ok":
            raise RuntimeError(f"KoboReader.sqlite failed integrity check: {chk}")

        # Консистентная онлайн-резервная копия через sqlite3.Connection.backup() (включая WAL-данные)
        bak_dir = os.path.dirname(os.path.abspath(backup_path)) or "."
        tmp_bak = ""
        try:
            fd, tmp_bak = tempfile.mkstemp(prefix=".kobo_bak_", suffix=".sqlite", dir=bak_dir)
            os.close(fd)
            bconn = sqlite3.connect(tmp_bak, timeout=15.0)
            try:
                conn.backup(bconn)
            finally:
                bconn.close()
            atomic_replace(tmp_bak, backup_path)
            tmp_bak = ""
        except (OSError, sqlite3.Error) as e:
            if require_backup:
                raise RuntimeError(
                    f"Не удалось создать резервную копию KoboReader.sqlite ({backup_path}): {e}"
                ) from e
            logger.warning("Не удалось создать резервную копию KoboReader.sqlite (%s): %s", backup_path, e)
        finally:
            if tmp_bak and os.path.exists(tmp_bak):
                try:
                    os.remove(tmp_bak)
                except OSError:
                    pass

        content_cols = _table_columns(conn, "content")
        shelf_cols = _table_columns(conn, "Shelf")
        sc_cols = _table_columns(conn, "ShelfContent")

        if not content_cols:
            raise RuntimeError("KoboReader.sqlite does not contain 'content' table")

        now_ts = _kobo_utc_timestamp()
        conn.execute("BEGIN IMMEDIATE")
        try:
            for abs_bp, content_id, meta, shelves in prepared_items:
                has_series = bool(meta.get("series"))
                if has_series or shelves:
                    upd, ins = _upsert_kobo_content_series(
                        conn,
                        content_cols,
                        content_id,
                        abs_bp,
                        meta,
                        now_ts,
                        write_series_first_plug=write_series_first_plug,
                    )
                    if upd:
                        result["updated_books"] += 1
                    if ins:
                        result["inserted_stubs"] += 1

                if shelves and shelf_cols and sc_cols:
                    for shelf_name in shelves:
                        internal, created = _ensure_shelf(conn, shelf_cols, shelf_name, now_ts)
                        if created and shelf_name not in result["shelves_created"]:
                            result["shelves_created"].append(shelf_name)
                        if internal and _link_book_to_shelf(conn, sc_cols, internal, content_id, now_ts):
                            result["shelf_links"] += 1
            conn.commit()
        except Exception:
            conn.rollback()
            raise

        result["applied"] = True
        result["synced_content_ids"] = [(abs_bp, cid) for abs_bp, cid, _meta, _shelves in prepared_items]
        logger.info(
            "KoboReader.sqlite обновлён: updated=%d, stubs=%d, shelves=%d, links=%d",
            result["updated_books"],
            result["inserted_stubs"],
            len(result["shelves_created"]),
            result["shelf_links"],
        )
        return result
    finally:
        if conn is not None:
            try:
                conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            except sqlite3.Error as e:
                logger.debug("Не удалось выполнить wal_checkpoint(TRUNCATE) для KoboReader.sqlite: %s", e)
            try:
                conn.close()
            except Exception:
                pass
