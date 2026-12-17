"""Headless-парсер прогресса чтения и текстовых выделений reMarkable (xochitl по SSH/SFTP)."""

from __future__ import annotations

import hashlib
import json
import os
import tempfile
from datetime import UTC, datetime

from core.logger import get_logger
from core.mtp import MtpCancelledError
from core.network_delivery import _quote_sftp_arg
from core.reader_sync.models import (
    DeviceHighlightRecord,
    DeviceReadingRecord,
    DeviceSyncSnapshot,
)
from core.remarkable.ssh_client import (
    _SAFE_UUID_RE,
    _SFTP_LS_LINE_RE,
    REMARKABLE_XOCHITL_REL_DIR,
    _resolve_ssh_conn,
    _rm_attr,
    _run_remarkable_sftp_batch,
)

logger = get_logger("reader_sync")

_MAX_JSON_BYTES = 2 * 1024 * 1024  # 2 МБ на один JSON-файл xochitl
_MAX_HIGHLIGHT_FILES = 500
_REMARKABLE_COLOR_MAP = {
    3: "yellow",
    4: "green",
    5: "pink",
    8: "gray",
}


def _epoch_ms_to_iso(raw_val) -> str | None:
    """Преобразует timestamp xochitl (мс/сек с эпохи или ISO) в UTC ISO-8601."""
    if raw_val is None or raw_val == "" or str(raw_val).strip() == "0":
        return None
    if isinstance(raw_val, (int, float)):
        ts = float(raw_val)
        if ts <= 0:
            return None
        if ts > 10_000_000_000:
            ts /= 1000.0
        try:
            return datetime.fromtimestamp(ts, tz=UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
        except (OSError, OverflowError, ValueError):
            return None
    text = str(raw_val).strip()
    if text.isdigit():
        ts_int = int(text)
        if ts_int <= 0:
            return None
        ts_f = ts_int / 1000.0 if ts_int > 10_000_000_000 else float(ts_int)
        try:
            return datetime.fromtimestamp(ts_f, tz=UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
        except (OSError, OverflowError, ValueError):
            return None
    try:
        iso = text[:-1] + "+00:00" if text.endswith("Z") else text
        return datetime.fromisoformat(iso).astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    except ValueError:
        return None


def _split_visible_name(visible_name: str, doc_meta: dict) -> tuple[str, str]:
    """Возвращает ``(title, author)`` из documentMetadata или visibleName."""
    meta_title = str(doc_meta.get("title") or "").strip()
    raw_authors = doc_meta.get("authors")
    meta_author = ""
    if isinstance(raw_authors, list):
        meta_author = ", ".join(str(a).strip() for a in raw_authors if str(a).strip())
    elif isinstance(raw_authors, str):
        meta_author = raw_authors.strip()

    if meta_title:
        return meta_title, meta_author

    clean = str(visible_name or "").strip()
    if " - " in clean:
        left, right = clean.split(" - ", 1)
        if left.strip() and right.strip():
            return right.strip(), meta_author or left.strip()
    return clean, meta_author


def _compute_remarkable_progress(meta: dict, content: dict) -> tuple[int, str | None, bool]:
    """Вычисляет ``(progress_pct, status_hint, is_finished)`` из ``.metadata`` и ``.content`` (xochitl 2.x и 3.x)."""
    page_count = 0
    try:
        page_count = max(0, int(content.get("pageCount") or 0))
    except (TypeError, ValueError):
        page_count = 0

    last_page = -1
    raw_last = meta.get("lastOpenedPage")
    if raw_last is None:
        raw_last = content.get("lastOpenedPage")
    if raw_last is not None:
        try:
            last_page = int(raw_last)
        except (TypeError, ValueError):
            last_page = -1

    # Поддержка firmware 3.x (cPages)
    cpages = content.get("cPages")
    if isinstance(cpages, dict):
        pages_list = cpages.get("pages")
        if isinstance(pages_list, list) and pages_list:
            active_pages = [
                p for p in pages_list
                if isinstance(p, dict) and not (isinstance(p.get("deleted"), dict) and p["deleted"].get("value"))
            ]
            if active_pages:
                if page_count <= 0:
                    page_count = len(active_pages)
                lo = cpages.get("lastOpened")
                lo_id = str(lo.get("value") or "").strip() if isinstance(lo, dict) else ""
                if lo_id:
                    for idx, p in enumerate(active_pages):
                        if str(p.get("id") or "").strip() == lo_id:
                            last_page = idx
                            break

    was_opened = _epoch_ms_to_iso(meta.get("lastOpened")) is not None
    if page_count <= 0:
        if last_page > 0:
            return 1, "reading", False
        return 0, None, False

    if last_page < 0:
        return 0, None, False

    if last_page == 0 and not was_opened:
        return 0, None, False

    pct = int(round(((last_page + 1) / page_count) * 100.0))
    pct = max(0, min(100, pct))
    if pct >= 95:
        return pct, "read", True
    if pct > 0:
        return pct, "reading", False
    return 0, None, False


def _parse_highlights_json_file(
    fp: str,
    *,
    external_book_id: str,
    doc_uid: str,
    page_hint: str = "",
) -> list[DeviceHighlightRecord]:
    """Извлекает текстовые выделения из одного JSON-файла ``<uid>.highlights/*.json``."""
    try:
        if os.path.getsize(fp) > _MAX_JSON_BYTES:
            return []
        with open(fp, encoding="utf-8", errors="replace") as fh:
            data = json.load(fh)
    except (OSError, json.JSONDecodeError):
        return []
    if not isinstance(data, dict):
        return []

    raw_hl = data.get("highlights")
    if not isinstance(raw_hl, list):
        return []

    entries: list[dict] = []
    for item in raw_hl:
        if isinstance(item, dict):
            entries.append(item)
        elif isinstance(item, list):
            for sub in item:
                if isinstance(sub, dict):
                    entries.append(sub)

    out: list[DeviceHighlightRecord] = []
    for idx, entry in enumerate(entries):
        text = str(entry.get("text") or "").strip()
        if not text:
            continue
        start_pos = entry.get("start")
        loc = f"page:{page_hint}" if page_hint else ""
        if start_pos is not None:
            loc = f"{loc}@{start_pos}" if loc else f"pos:{start_pos}"
        raw_color = entry.get("color")
        color = _REMARKABLE_COLOR_MAP.get(raw_color, str(raw_color or "")) if raw_color is not None else ""
        sig = f"rm|{doc_uid}|{page_hint}|{start_pos}|{idx}|{text}"
        ext_uid = hashlib.sha1(sig.encode("utf-8")).hexdigest()[:24]
        out.append(
            DeviceHighlightRecord(
                external_uid=ext_uid,
                external_book_id=external_book_id,
                kind="highlight",
                quote_text=text,
                note_text="",
                chapter="",
                location=loc,
                progress_pct=None,
                color=color,
                created_at=None,
                updated_at=None,
            )
        )
    return out


def parse_remarkable_xochitl_dir(
    xochitl_dir: str,
    *,
    device_id: str = "remarkable",
    device_name: str = "reMarkable",
    source_path: str = "",
) -> DeviceSyncSnapshot:
    """Читает локальную копию каталога xochitl (``.metadata``, ``.content``, ``.highlights``) в ``DeviceSyncSnapshot``."""
    root = os.path.abspath(str(xochitl_dir or ""))
    if not os.path.isdir(root):
        raise FileNotFoundError(f"Каталог xochitl не найден: {root}")

    meta_by_uid: dict[str, dict] = {}
    content_by_uid: dict[str, dict] = {}

    for fname in sorted(os.listdir(root)):
        fp = os.path.join(root, fname)
        if not os.path.isfile(fp):
            continue
        if fname.endswith(".metadata"):
            uid = fname[:-9]
            if not _SAFE_UUID_RE.fullmatch(uid):
                continue
            try:
                if os.path.getsize(fp) > _MAX_JSON_BYTES:
                    continue
                with open(fp, encoding="utf-8", errors="replace") as fh:
                    data = json.load(fh)
                if isinstance(data, dict):
                    meta_by_uid[uid] = data
            except (OSError, json.JSONDecodeError):
                continue
        elif fname.endswith(".content"):
            uid = fname[:-8]
            if not _SAFE_UUID_RE.fullmatch(uid):
                continue
            try:
                if os.path.getsize(fp) > _MAX_JSON_BYTES:
                    continue
                with open(fp, encoding="utf-8", errors="replace") as fh:
                    data = json.load(fh)
                if isinstance(data, dict):
                    content_by_uid[uid] = data
            except (OSError, json.JSONDecodeError):
                continue

    records: list[DeviceReadingRecord] = []
    all_highlights: list[DeviceHighlightRecord] = []

    for uid, meta in meta_by_uid.items():
        if meta.get("deleted") is True:
            continue
        if str(meta.get("type") or "").strip() == "CollectionType":
            continue
        if str(meta.get("parent") or "").strip().lower() in ("trash", "deleted"):
            continue

        content = content_by_uid.get(uid) or {}
        file_type = str(content.get("fileType") or "").strip().lower()
        if file_type == "notebook":
            continue
        if file_type and file_type not in ("pdf", "epub"):
            continue

        ext_book_id = f"remarkable:{uid}"
        visible_name = str(meta.get("visibleName") or meta.get("VissibleName") or uid).strip() or uid
        doc_meta = content.get("documentMetadata") if isinstance(content.get("documentMetadata"), dict) else {}
        title, author = _split_visible_name(visible_name, doc_meta)
        progress_pct, status_hint, is_finished = _compute_remarkable_progress(meta, content)
        last_read = _epoch_ms_to_iso(meta.get("lastOpened")) or _epoch_ms_to_iso(meta.get("lastModified"))

        book_highlights: list[DeviceHighlightRecord] = []
        hl_dir = os.path.join(root, f"{uid}.highlights")
        if os.path.isdir(hl_dir):
            for hname in sorted(os.listdir(hl_dir)):
                if not hname.lower().endswith(".json"):
                    continue
                page_hint = os.path.splitext(hname)[0]
                book_highlights.extend(
                    _parse_highlights_json_file(
                        os.path.join(hl_dir, hname),
                        external_book_id=ext_book_id,
                        doc_uid=uid,
                        page_hint=page_hint,
                    )
                )

        if progress_pct <= 0 and not status_hint and not book_highlights:
            continue

        ext = f".{file_type}" if file_type in ("pdf", "epub") else ""
        fname = f"{visible_name}{ext}" if ext and not visible_name.lower().endswith(ext) else visible_name
        records.append(
            DeviceReadingRecord(
                device_family="remarkable",
                external_id=ext_book_id,
                title=title,
                author=author,
                filename=fname,
                rel_path=fname,
                status=status_hint,
                progress_pct=progress_pct if progress_pct > 0 else None,
                last_read_at=last_read,
                is_finished=is_finished,
            )
        )
        all_highlights.extend(book_highlights)

    records.sort(key=lambda r: (r.title.lower(), r.external_id))
    return DeviceSyncSnapshot(
        device_family="remarkable",
        device_id=str(device_id or "remarkable"),
        device_name=str(device_name or "reMarkable"),
        source_path=source_path or root,
        records=tuple(records),
        highlights=tuple(all_highlights),
    )


def read_remarkable_ssh_reading_state(
    settings: dict | None = None,
    *,
    device_id: str = "remarkable",
    device_name: str = "reMarkable",
    port: int | None = None,
    cancel_event=None,
    timeout: int = 45,
) -> DeviceSyncSnapshot:
    """Безопасно (только чтение) скачивает метаданные и выделения xochitl с reMarkable по SSH/SFTP."""
    host, user, port_num, key_path = _resolve_ssh_conn(settings, port=port)
    if cancel_event is not None and cancel_event.is_set():
        raise MtpCancelledError("Операция обратной синхронизации reMarkable отменена.")

    sftp_runner = _rm_attr("_run_remarkable_sftp_batch", _run_remarkable_sftp_batch)
    proc = sftp_runner(
        [f"cd {_quote_sftp_arg(REMARKABLE_XOCHITL_REL_DIR)}", "ls -l"],
        host=host,
        user=user,
        port=port_num,
        key_path=key_path,
        timeout=min(30, int(timeout)),
        cancel_event=cancel_event,
    )

    meta_files: list[str] = []
    content_files: list[str] = []
    hl_dirs: list[str] = []

    for raw_line in (proc.stdout or "").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("sftp>") or line.startswith("total "):
            continue
        m = _SFTP_LS_LINE_RE.match(line)
        if not m:
            continue
        is_dir = m.group("perms").startswith("d")
        fname = m.group("name").strip()
        if is_dir:
            if fname.endswith(".highlights"):
                stem = fname[:-11]
                if _SAFE_UUID_RE.fullmatch(stem):
                    hl_dirs.append(fname)
            continue
        if fname.endswith(".metadata"):
            stem = fname[:-9]
            if _SAFE_UUID_RE.fullmatch(stem):
                meta_files.append(fname)
        elif fname.endswith(".content"):
            stem = fname[:-8]
            if _SAFE_UUID_RE.fullmatch(stem):
                content_files.append(fname)

    src_label = f"ssh://{user}@{host}:{port_num}/{REMARKABLE_XOCHITL_REL_DIR}"
    if not meta_files:
        return DeviceSyncSnapshot(
            device_family="remarkable",
            device_id=str(device_id or "remarkable"),
            device_name=str(device_name or "reMarkable"),
            source_path=src_label,
            records=(),
            highlights=(),
        )

    with tempfile.TemporaryDirectory(prefix="fbc_rm_sync_") as tmp_dir:
        batch_lines = [f"cd {_quote_sftp_arg(REMARKABLE_XOCHITL_REL_DIR)}"]
        for fname in meta_files + content_files:
            dst = os.path.join(tmp_dir, fname)
            batch_lines.append(f"-get {_quote_sftp_arg(fname)} {_quote_sftp_arg(dst)}")
        sftp_runner(
            batch_lines,
            host=host,
            user=user,
            port=port_num,
            key_path=key_path,
            timeout=max(30, int(timeout)),
            cancel_event=cancel_event,
        )

        # Опционально забираем текстовые выделения <uid>.highlights/*.json (с жёстким лимитом)
        if hl_dirs:
            if cancel_event is not None and cancel_event.is_set():
                raise MtpCancelledError("Операция обратной синхронизации reMarkable отменена.")
            ls_hl_lines = [f"cd {_quote_sftp_arg(REMARKABLE_XOCHITL_REL_DIR)}"]
            for hdir in hl_dirs[:200]:
                ls_hl_lines.append(f"-ls -1 {_quote_sftp_arg(hdir)}")
            try:
                hl_proc = sftp_runner(
                    ls_hl_lines,
                    host=host,
                    user=user,
                    port=port_num,
                    key_path=key_path,
                    timeout=min(25, int(timeout)),
                    cancel_event=cancel_event,
                )
            except Exception as e:
                logger.debug("Не удалось прочитать список выделений reMarkable: %s", e)
                hl_proc = None

            if hl_proc is not None:
                hl_get_lines = [f"cd {_quote_sftp_arg(REMARKABLE_XOCHITL_REL_DIR)}"]
                fetched = 0
                for raw_line in (hl_proc.stdout or "").splitlines():
                    cand = raw_line.strip()
                    if not cand or cand.startswith("sftp>") or not cand.lower().endswith(".json"):
                        continue
                    if "/" not in cand:
                        continue
                    dir_part, base_part = cand.split("/", 1)
                    if dir_part not in hl_dirs or "/" in base_part or ".." in base_part:
                        continue
                    local_hdir = os.path.join(tmp_dir, dir_part)
                    os.makedirs(local_hdir, exist_ok=True)
                    hl_get_lines.append(
                        f"-get {_quote_sftp_arg(cand)} {_quote_sftp_arg(os.path.join(local_hdir, base_part))}"
                    )
                    fetched += 1
                    if fetched >= _MAX_HIGHLIGHT_FILES:
                        break
                if len(hl_get_lines) > 1:
                    try:
                        sftp_runner(
                            hl_get_lines,
                            host=host,
                            user=user,
                            port=port_num,
                            key_path=key_path,
                            timeout=max(30, int(timeout)),
                            cancel_event=cancel_event,
                        )
                    except Exception as e:
                        logger.debug("Не удалось скачать выделения reMarkable: %s", e)

        return parse_remarkable_xochitl_dir(
            tmp_dir,
            device_id=device_id,
            device_name=device_name,
            source_path=src_label,
        )
