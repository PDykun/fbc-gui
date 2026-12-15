"""Чтение и CRUD-операции над деревом каталогов xochitl и USB Web для reMarkable."""

from __future__ import annotations

import json
import os
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from datetime import datetime

from core.logger import get_logger
from core.mtp import (
    MtpBookItem,
    MtpCancelledError,
    MtpDeviceInfo,
    MtpEntry,
    normalize_book_match_key,
)
from core.network_delivery import _quote_sftp_arg
from core.remarkable.ssh_client import (
    _SAFE_UUID_RE,
    _SFTP_LS_LINE_RE,
    REMARKABLE_DEFAULT_HOST,
    REMARKABLE_TRANSPORTS,
    REMARKABLE_XOCHITL_REL_DIR,
    _resolve_ssh_conn,
    _rm_attr,
    _run_remarkable_sftp_batch,
    _run_remarkable_ssh_cmd,
    _validate_host,
    _validate_xochitl_uuid,
    get_remarkable_storage_ssh,
)
from core.updater import safe_urlopen

logger = get_logger("remarkable")


def _parse_remarkable_modified_ts(raw_val) -> int | None:
    """Преобразует ModifiedClient (ISO-8601 или epoch сек/мс) в unix timestamp."""
    if raw_val is None or raw_val == "":
        return None
    if isinstance(raw_val, (int, float)):
        ts = int(raw_val)
        return ts // 1000 if ts > 10_000_000_000 else ts
    text = str(raw_val).strip()
    if not text:
        return None
    if text.isdigit():
        ts = int(text)
        return ts // 1000 if ts > 10_000_000_000 else ts
    try:
        iso = text[:-1] + "+00:00" if text.endswith("Z") else text
        return int(datetime.fromisoformat(iso).timestamp())
    except ValueError:
        return None


def _fetch_remarkable_usb_web_folder(
    host_part: str,
    folder_id: str = "",
    *,
    timeout: int = 15,
) -> list[dict]:
    """Читает JSON-список документов/папок из USB-веб-интерфейса reMarkable."""
    suffix = urllib.parse.quote(folder_id, safe="") if folder_id else ""
    url = f"http://{host_part}/documents/{suffix}"
    req = urllib.request.Request(
        url,
        method="GET",
        headers={"Accept": "application/json", "User-Agent": "FBC-GUI"},
    )
    try:
        with _rm_attr("safe_urlopen", safe_urlopen)(
            req,
            timeout=timeout,
            require_https=False,
            allow_private_ips=True,
        ) as resp:
            status = int(getattr(resp, "status", 200) or 200)
            if status >= 400:
                raise RuntimeError(f"reMarkable USB Web вернул HTTP {status}")
            raw = resp.read(16 * 1024 * 1024)
    except urllib.error.URLError as e:
        raise RuntimeError(
            f"Не удалось подключиться к USB-веб-интерфейсу reMarkable ({url}): {e}"
        ) from e

    if not raw or not raw.strip():
        return []
    try:
        data = json.loads(raw.decode("utf-8", errors="replace"))
    except json.JSONDecodeError as e:
        raise RuntimeError(f"Некорректный ответ USB-веб-интерфейса reMarkable: {e}") from e
    return data if isinstance(data, list) else []


def inspect_remarkable_catalog(
    reader_name: str,
    device_id: str,
    settings: dict | None = None,
    *,
    port: int = 80,
    cancel_event=None,
    timeout: int = 15,
) -> tuple[MtpDeviceInfo, list[MtpBookItem], list[MtpEntry]]:
    """Читает список книг и папок (включая пустые) на reMarkable через USB Web или SSH."""
    cfg = settings if isinstance(settings, dict) else {}
    transport = str(cfg.get("remarkable_transport") or "usb_web").strip().lower()
    if transport not in REMARKABLE_TRANSPORTS:
        transport = "usb_web"
    if transport == "ssh":
        return _inspect_remarkable_ssh_catalog(
            reader_name,
            device_id,
            cfg,
            cancel_event=cancel_event,
            timeout=max(20, int(timeout or 15)),
        )
    if transport != "usb_web":
        raise RuntimeError(
            "Просмотр списка книг во вкладке «Ридер» для reMarkable поддерживается в режимах USB Web (10.11.99.1) и SSH / SFTP."
        )

    clean_host = _validate_host(str(cfg.get("remarkable_host") or REMARKABLE_DEFAULT_HOST))
    port_num = int(port or 80)
    if not (1 <= port_num <= 65535):
        raise ValueError(f"Некорректный порт: {port}")
    host_part = f"{clean_host}:{port_num}" if port_num != 80 else clean_host

    dev_info = MtpDeviceInfo(
        device_id=device_id,
        friendly_name=reader_name or "reMarkable",
        storages=(),
    )

    books: list[MtpBookItem] = []
    folders: list[MtpEntry] = []
    visited_folders: set[str] = set()

    def _walk(folder_id: str, rel_prefix: str) -> None:
        if cancel_event is not None and cancel_event.is_set():
            raise MtpCancelledError("Операция сканирования отменена.")
        if folder_id in visited_folders:
            return
        visited_folders.add(folder_id)

        items = _fetch_remarkable_usb_web_folder(host_part, folder_id, timeout=timeout)
        for item in items:
            if cancel_event is not None and cancel_event.is_set():
                raise MtpCancelledError("Операция сканирования отменена.")
            if not isinstance(item, dict):
                continue
            item_id = str(item.get("ID") or item.get("id") or "").strip()
            if not item_id:
                continue
            visible_name = str(
                item.get("VissibleName")
                or item.get("VisibleName")
                or item.get("visibleName")
                or item_id
            ).strip()
            item_type = str(item.get("Type") or item.get("type") or "").strip()
            mtime = _parse_remarkable_modified_ts(
                item.get("ModifiedClient") or item.get("lastModified")
            )
            if item_type == "CollectionType":
                sub_prefix = f"{rel_prefix}/{visible_name}" if rel_prefix else visible_name
                folders.append(
                    MtpEntry(
                        object_id=item_id,
                        parent_id=folder_id,
                        storage_id="remarkable",
                        name=visible_name,
                        path=sub_prefix,
                        is_dir=True,
                        size=0,
                        modified_ts=mtime,
                        extension="",
                    )
                )
                _walk(item_id, sub_prefix)
                continue

            file_type = str(item.get("fileType") or "").strip().lower()
            if file_type == "notebook":
                continue

            ext = ""
            if file_type in ("pdf", "epub"):
                ext = f".{file_type}"
            else:
                low_name = visible_name.lower()
                if low_name.endswith(".pdf"):
                    ext = ".pdf"
                elif low_name.endswith(".epub"):
                    ext = ".epub"

            rel_path = f"{rel_prefix}/{visible_name}" if rel_prefix else visible_name
            raw_size = item.get("sizeInBytes") or item.get("Size") or 0
            try:
                size_bytes = max(0, int(raw_size))
            except (TypeError, ValueError):
                size_bytes = 0

            entry = MtpEntry(
                object_id=item_id,
                parent_id=folder_id,
                storage_id="remarkable",
                name=visible_name,
                path=rel_path,
                is_dir=False,
                size=size_bytes,
                modified_ts=mtime,
                extension=ext,
            )
            books.append(
                MtpBookItem(
                    entry=entry,
                    sidecars=(),
                    match_key=normalize_book_match_key(visible_name),
                )
            )

    _walk("", "")
    books.sort(key=lambda b: b.entry.path.lower())
    folders.sort(key=lambda f: f.path.lower())
    return dev_info, books, folders


def inspect_remarkable_reader(
    reader_name: str,
    device_id: str,
    settings: dict | None = None,
    *,
    port: int = 80,
    cancel_event=None,
    timeout: int = 15,
) -> tuple[MtpDeviceInfo, list[MtpBookItem]]:
    """Читает список книг на подключённом reMarkable через USB-веб-интерфейс в формате MtpBookItem."""
    dev_info, books, _ = inspect_remarkable_catalog(
        reader_name,
        device_id,
        settings=settings,
        port=port,
        cancel_event=cancel_event,
        timeout=timeout,
    )
    return dev_info, books


def _inspect_remarkable_ssh_catalog(
    reader_name: str,
    device_id: str,
    settings: dict | None = None,
    *,
    port: int | None = None,
    cancel_event=None,
    timeout: int = 30,
) -> tuple[MtpDeviceInfo, list[MtpBookItem], list[MtpEntry]]:
    """Читает каталог xochitl (книги, папки и Корзину) с reMarkable по SSH/SFTP."""
    host, user, port_num, key_path = _resolve_ssh_conn(settings, port=port)
    storage_info = get_remarkable_storage_ssh(settings, port=port_num, timeout=min(10, timeout))
    dev_info = MtpDeviceInfo(
        device_id=device_id,
        friendly_name=reader_name or "reMarkable",
        storages=(storage_info,) if storage_info is not None else (),
    )
    if cancel_event is not None and cancel_event.is_set():
        raise MtpCancelledError("Операция сканирования отменена.")

    proc = _run_remarkable_sftp_batch(
        [f"cd {_quote_sftp_arg(REMARKABLE_XOCHITL_REL_DIR)}", "ls -l"],
        host=host,
        user=user,
        port=port_num,
        key_path=key_path,
        timeout=timeout,
        cancel_event=cancel_event,
    )

    meta_files: list[str] = []
    content_files: list[str] = []
    doc_payload_info: dict[str, tuple[str, int]] = {}  # uuid -> (ext, size_bytes)

    for raw_line in (proc.stdout or "").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("sftp>") or line.startswith("total "):
            continue
        m = _SFTP_LS_LINE_RE.match(line)
        if not m:
            continue
        if m.group("perms").startswith("d"):
            continue
        fname = m.group("name").strip()
        try:
            fsize = max(0, int(m.group("size")))
        except ValueError:
            fsize = 0
        if fname.endswith(".metadata"):
            stem = fname[:-9]
            if _SAFE_UUID_RE.fullmatch(stem):
                meta_files.append(fname)
        elif fname.endswith(".content"):
            stem = fname[:-8]
            if _SAFE_UUID_RE.fullmatch(stem):
                content_files.append(fname)
        elif fname.lower().endswith((".pdf", ".epub")):
            stem, ext = os.path.splitext(fname)
            if _SAFE_UUID_RE.fullmatch(stem):
                doc_payload_info[stem] = (ext.lower(), fsize)

    if not meta_files:
        return dev_info, [], []

    if cancel_event is not None and cancel_event.is_set():
        raise MtpCancelledError("Операция сканирования отменена.")

    parsed_meta: dict[str, dict] = {}
    parsed_content: dict[str, dict] = {}

    with tempfile.TemporaryDirectory(prefix="fbc_rm_cat_") as tmp_dir:
        batch_lines = [f"cd {_quote_sftp_arg(REMARKABLE_XOCHITL_REL_DIR)}"]
        for fname in meta_files + content_files:
            dst = os.path.join(tmp_dir, fname)
            batch_lines.append(f"-get {_quote_sftp_arg(fname)} {_quote_sftp_arg(dst)}")
        _run_remarkable_sftp_batch(
            batch_lines,
            host=host,
            user=user,
            port=port_num,
            key_path=key_path,
            timeout=max(timeout, 45),
            cancel_event=cancel_event,
        )

        for fname in meta_files:
            fp = os.path.join(tmp_dir, fname)
            if not os.path.isfile(fp):
                continue
            try:
                with open(fp, encoding="utf-8", errors="replace") as fh:
                    data = json.load(fh)
                if isinstance(data, dict):
                    parsed_meta[fname[:-9]] = data
            except (OSError, json.JSONDecodeError):
                continue

        for fname in content_files:
            fp = os.path.join(tmp_dir, fname)
            if not os.path.isfile(fp):
                continue
            try:
                with open(fp, encoding="utf-8", errors="replace") as fh:
                    data = json.load(fh)
                if isinstance(data, dict):
                    parsed_content[fname[:-8]] = data
            except (OSError, json.JSONDecodeError):
                continue

    folder_records: dict[str, dict] = {}
    for uid, meta in parsed_meta.items():
        if meta.get("deleted") is True:
            continue
        if str(meta.get("type") or "").strip() == "CollectionType":
            folder_records[uid] = meta

    def _resolve_folder_chain(uid: str) -> tuple[str, bool]:
        """Возвращает (rel_path, in_trash) для папки или цепочки родителей."""
        parts: list[str] = []
        cur = str(uid or "").strip()
        seen: set[str] = set()
        while cur and cur not in seen:
            if cur.lower() == "trash":
                return "/".join(reversed(parts)), True
            seen.add(cur)
            rec = folder_records.get(cur)
            if rec is None:
                break
            vname = str(rec.get("visibleName") or rec.get("VissibleName") or cur).strip() or cur
            parts.append(vname)
            cur = str(rec.get("parent") or "").strip()
        return "/".join(reversed(parts)), False

    folders: list[MtpEntry] = []
    for uid, meta in folder_records.items():
        rel_path, in_trash = _resolve_folder_chain(uid)
        if not rel_path:
            continue
        vname = str(meta.get("visibleName") or meta.get("VissibleName") or uid).strip() or uid
        raw_parent = str(meta.get("parent") or "").strip()
        eff_parent = "trash" if in_trash else raw_parent
        mtime = _parse_remarkable_modified_ts(meta.get("lastModified"))
        folders.append(
            MtpEntry(
                object_id=uid,
                parent_id=eff_parent,
                storage_id="remarkable",
                name=vname,
                path=rel_path,
                is_dir=True,
                size=0,
                modified_ts=mtime,
                extension="",
            )
        )

    books: list[MtpBookItem] = []
    for uid, meta in parsed_meta.items():
        if cancel_event is not None and cancel_event.is_set():
            raise MtpCancelledError("Операция сканирования отменена.")
        if meta.get("deleted") is True:
            continue
        if str(meta.get("type") or "").strip() == "CollectionType":
            continue
        cont = parsed_content.get(uid) or {}
        file_type = str(cont.get("fileType") or "").strip().lower()
        payload_ext, payload_size = doc_payload_info.get(uid, ("", 0))
        if file_type == "notebook":
            continue
        if not payload_ext and file_type not in ("pdf", "epub"):
            continue
        ext = payload_ext or (f".{file_type}" if file_type in ("pdf", "epub") else "")

        vname = str(meta.get("visibleName") or meta.get("VissibleName") or uid).strip() or uid
        raw_parent = str(meta.get("parent") or "").strip()
        if raw_parent.lower() == "trash":
            parent_rel, in_trash = "", True
        else:
            parent_rel, in_trash = _resolve_folder_chain(raw_parent)
        rel_path = f"{parent_rel}/{vname}" if parent_rel else vname
        eff_parent = "trash" if in_trash else raw_parent
        mtime = _parse_remarkable_modified_ts(meta.get("lastModified"))

        entry = MtpEntry(
            object_id=uid,
            parent_id=eff_parent,
            storage_id="remarkable",
            name=vname,
            path=rel_path,
            is_dir=False,
            size=payload_size,
            modified_ts=mtime,
            extension=ext,
        )
        books.append(
            MtpBookItem(
                entry=entry,
                sidecars=(),
                match_key=normalize_book_match_key(vname),
            )
        )

    books.sort(key=lambda b: b.entry.path.lower())
    folders.sort(key=lambda f: f.path.lower())
    return dev_info, books, folders


def create_remarkable_folder_ssh(
    name: str,
    *,
    parent_id: str = "",
    settings: dict | None = None,
    port: int | None = None,
    timeout: int = 20,
) -> str:
    """Создаёт папку (CollectionType) в xochitl на reMarkable по SSH/SFTP и возвращает её UUID."""
    clean_name = str(name or "").strip()
    if not clean_name or "/" in clean_name or "\\" in clean_name:
        raise ValueError(f"Некорректное имя папки: {name!r}")
    clean_parent = _validate_xochitl_uuid(parent_id) if str(parent_id or "").strip() else ""
    host, user, port_num, key_path = _resolve_ssh_conn(settings, port=port)

    folder_uuid = str(uuid.uuid4())
    now_ms = str(int(time.time() * 1000))
    metadata = {
        "deleted": False,
        "lastModified": now_ms,
        "metadatamodified": False,
        "modified": False,
        "parent": clean_parent,
        "pinned": False,
        "synced": False,
        "type": "CollectionType",
        "version": 1,
        "visibleName": clean_name,
    }
    with tempfile.TemporaryDirectory(prefix="fbc_rm_mkdir_") as tmp_dir:
        meta_fp = os.path.join(tmp_dir, f"{folder_uuid}.metadata")
        cont_fp = os.path.join(tmp_dir, f"{folder_uuid}.content")
        with open(meta_fp, "w", encoding="utf-8") as fh:
            json.dump(metadata, fh, ensure_ascii=False, indent=2)
        with open(cont_fp, "w", encoding="utf-8") as fh:
            fh.write("{}\n")
        _run_remarkable_sftp_batch(
            [
                f"cd {_quote_sftp_arg(REMARKABLE_XOCHITL_REL_DIR)}",
                f"put {_quote_sftp_arg(meta_fp)} {_quote_sftp_arg(os.path.basename(meta_fp))}",
                f"put {_quote_sftp_arg(cont_fp)} {_quote_sftp_arg(os.path.basename(cont_fp))}",
            ],
            host=host,
            user=user,
            port=port_num,
            key_path=key_path,
            timeout=timeout,
        )
    return folder_uuid


def _update_remarkable_metadata_ssh(
    item_ids: list[str],
    mutator,
    *,
    settings: dict | None = None,
    port: int | None = None,
    cancel_event=None,
    timeout: int = 30,
) -> list[str]:
    clean_ids = [_validate_xochitl_uuid(i) for i in item_ids]
    if not clean_ids:
        return []
    host, user, port_num, key_path = _resolve_ssh_conn(settings, port=port)

    with tempfile.TemporaryDirectory(prefix="fbc_rm_meta_") as tmp_dir:
        get_lines = [f"cd {_quote_sftp_arg(REMARKABLE_XOCHITL_REL_DIR)}"]
        for uid in clean_ids:
            fname = f"{uid}.metadata"
            get_lines.append(f"-get {_quote_sftp_arg(fname)} {_quote_sftp_arg(os.path.join(tmp_dir, fname))}")
        _run_remarkable_sftp_batch(
            get_lines,
            host=host,
            user=user,
            port=port_num,
            key_path=key_path,
            timeout=timeout,
            cancel_event=cancel_event,
        )

        now_ms = str(int(time.time() * 1000))
        put_lines = [f"cd {_quote_sftp_arg(REMARKABLE_XOCHITL_REL_DIR)}"]
        updated_ids: list[str] = []
        for uid in clean_ids:
            if cancel_event is not None and cancel_event.is_set():
                raise MtpCancelledError("Операция отменена.")
            fp = os.path.join(tmp_dir, f"{uid}.metadata")
            if not os.path.isfile(fp):
                continue
            try:
                with open(fp, encoding="utf-8", errors="replace") as fh:
                    data = json.load(fh)
            except (OSError, json.JSONDecodeError) as exc:
                logger.warning("Пропуск повреждённого метафайла reMarkable %s: %s", uid, exc)
                continue
            if not isinstance(data, dict):
                continue
            mutator(data, now_ms)
            with open(fp, "w", encoding="utf-8") as fh:
                json.dump(data, fh, ensure_ascii=False, indent=2)
            put_lines.append(f"put {_quote_sftp_arg(fp)} {_quote_sftp_arg(f'{uid}.metadata')}")
            updated_ids.append(uid)

        if len(put_lines) > 1:
            _run_remarkable_sftp_batch(
                put_lines,
                host=host,
                user=user,
                port=port_num,
                key_path=key_path,
                timeout=timeout,
                cancel_event=cancel_event,
            )
    return updated_ids


def rename_remarkable_item_ssh(
    item_id: str,
    new_name: str,
    *,
    settings: dict | None = None,
    port: int | None = None,
    timeout: int = 25,
) -> None:
    """Переименовывает папку или книгу (visibleName) в xochitl на reMarkable по SSH/SFTP."""
    clean_name = str(new_name or "").strip()
    if not clean_name or "/" in clean_name or "\\" in clean_name:
        raise ValueError(f"Некорректное имя: {new_name!r}")

    def _mutate(data: dict, now_ms: str) -> None:
        data["visibleName"] = clean_name
        data["lastModified"] = now_ms

    _rm_attr("_update_remarkable_metadata_ssh", _update_remarkable_metadata_ssh)([item_id], _mutate, settings=settings, port=port, timeout=timeout)


def move_remarkable_items_ssh(
    item_ids: list[str],
    *,
    parent_id: str = "",
    settings: dict | None = None,
    port: int | None = None,
    cancel_event=None,
    timeout: int = 30,
) -> list[str]:
    """Перемещает элементы xochitl на reMarkable в корень или указанную папку (обновляет parent)."""
    clean_parent = _validate_xochitl_uuid(parent_id) if str(parent_id or "").strip() else ""

    def _move(data: dict, now_ms: str) -> None:
        data["parent"] = clean_parent
        data["lastModified"] = now_ms

    return _rm_attr("_update_remarkable_metadata_ssh", _update_remarkable_metadata_ssh)(
        item_ids,
        _move,
        settings=settings,
        port=port,
        cancel_event=cancel_event,
        timeout=timeout,
    )


def delete_remarkable_items_ssh(
    item_ids: list[str],
    *,
    permanent: bool = False,
    settings: dict | None = None,
    port: int | None = None,
    cancel_event=None,
    timeout: int = 30,
) -> list[str]:
    """Перемещает элементы xochitl в Корзину (parent='trash') или удаляет их навсегда по SSH."""
    clean_ids = [_validate_xochitl_uuid(i) for i in item_ids]
    if not clean_ids:
        return []
    if not permanent:
        def _to_trash(data: dict, now_ms: str) -> None:
            data["parent"] = "trash"
            data["lastModified"] = now_ms

        return _rm_attr("_update_remarkable_metadata_ssh", _update_remarkable_metadata_ssh)(
            clean_ids,
            _to_trash,
            settings=settings,
            port=port,
            cancel_event=cancel_event,
            timeout=timeout,
        )

    host, user, port_num, key_path = _resolve_ssh_conn(settings, port=port)
    targets = " ".join(f"{uid} {uid}.*" for uid in clean_ids)
    remote_cmd = f"cd $HOME/{REMARKABLE_XOCHITL_REL_DIR} && rm -rf -- {targets}"
    _run_remarkable_ssh_cmd(
        remote_cmd,
        host=host,
        user=user,
        port=port_num,
        key_path=key_path,
        timeout=timeout,
        cancel_event=cancel_event,
    )
    return clean_ids


def restore_remarkable_items_ssh(
    item_ids: list[str],
    *,
    parent_id: str = "",
    settings: dict | None = None,
    port: int | None = None,
    cancel_event=None,
    timeout: int = 30,
) -> list[str]:
    """Восстанавливает элементы xochitl из Корзины reMarkable в корень или указанную папку."""
    return move_remarkable_items_ssh(
        item_ids,
        parent_id=parent_id,
        settings=settings,
        port=port,
        cancel_event=cancel_event,
        timeout=timeout,
    )
