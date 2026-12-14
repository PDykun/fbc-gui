"""Нативный драйвер доставки книг на reMarkable (USB Web 10.11.99.1, SSH/SFTP xochitl и Cloud API)."""

from __future__ import annotations

import base64
import hashlib
import json
import mimetypes
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from datetime import datetime

from core.device_sync import collect_sync_book_files
from core.fb2_processor import ConversionCancelledError
from core.fs_utils import atomic_replace
from core.logger import get_logger
from core.mtp import (
    MtpBookItem,
    MtpCancelledError,
    MtpDeviceInfo,
    MtpEntry,
    normalize_book_match_key,
)
from core.network_delivery import _build_multipart_body, _quote_sftp_arg
from core.updater import _build_ssl_context, safe_urlopen

logger = get_logger("remarkable_driver")

REMARKABLE_TRANSPORTS = ("usb_web", "ssh", "cloud")
REMARKABLE_BOOK_EXTENSIONS = (".pdf", ".epub")
REMARKABLE_DEFAULT_HOST = "10.11.99.1"
REMARKABLE_XOCHITL_REL_DIR = ".local/share/remarkable/xochitl"

_SAFE_HOST_RE = re.compile(r"^[A-Za-z0-9._:\[\]-]{1,253}$")
_SAFE_USER_RE = re.compile(r"^[A-Za-z0-9._-]{1,64}$")


def _validate_host(host: str) -> str:
    clean = str(host or REMARKABLE_DEFAULT_HOST).strip()
    if not clean or clean.startswith("-") or not _SAFE_HOST_RE.fullmatch(clean):
        raise ValueError(f"Некорректный адрес reMarkable: {host!r}")
    return clean


def _validate_ssh_user(user: str) -> str:
    clean = str(user or "root").strip() or "root"
    if clean.startswith("-") or not _SAFE_USER_RE.fullmatch(clean):
        raise ValueError(f"Некорректное имя пользователя SSH: {user!r}")
    return clean


def _guess_book_mime(filepath: str) -> str:
    low = str(filepath or "").lower()
    if low.endswith(".pdf"):
        return "application/pdf"
    if low.endswith(".epub"):
        return "application/epub+zip"
    return mimetypes.guess_type(filepath)[0] or "application/octet-stream"


def sync_to_remarkable_usb_web(
    files: list[str],
    *,
    host: str = REMARKABLE_DEFAULT_HOST,
    port: int = 80,
    dry_run: bool = False,
    progress_callback=None,
    cancel_event=None,
    timeout: int = 30,
) -> dict:
    """Отправляет PDF/EPUB на reMarkable через встроенный USB-веб-интерфейс (10.11.99.1)."""
    clean_host = _validate_host(host)
    port_num = int(port or 80)
    if not (1 <= port_num <= 65535):
        raise ValueError(f"Некорректный порт: {port}")
    host_part = f"{clean_host}:{port_num}" if port_num != 80 else clean_host
    upload_url = f"http://{host_part}/upload"

    copied: list[str] = []
    skipped: list[str] = []
    total = len(files)

    for idx, fp in enumerate(files, start=1):
        if cancel_event is not None and cancel_event.is_set():
            raise ConversionCancelledError("Отправка на reMarkable отменена.")
        fname = os.path.basename(fp)
        if not dry_run:
            with open(fp, "rb") as fh:
                payload = fh.read()
            body, ctype = _build_multipart_body("file", fname, payload, _guess_book_mime(fp))
            req = urllib.request.Request(
                upload_url,
                data=body,
                method="POST",
                headers={
                    "Content-Type": ctype,
                    "Content-Length": str(len(body)),
                    "Origin": f"http://{host_part}",
                    "Referer": f"http://{host_part}/",
                    "User-Agent": "FBC-GUI",
                },
            )
            try:
                with safe_urlopen(
                    req,
                    timeout=timeout,
                    require_https=False,
                    allow_private_ips=True,
                ) as resp:
                    status = int(getattr(resp, "status", 200) or 200)
                    if status >= 400:
                        raise RuntimeError(f"reMarkable USB Web вернул HTTP {status}")
            except urllib.error.URLError as e:
                raise RuntimeError(
                    f"Не удалось подключиться к USB-веб-интерфейсу reMarkable ({upload_url}): {e}"
                ) from e
        copied.append(fname)
        if progress_callback is not None:
            progress_callback(idx, total, fname)

    return {"copied": copied, "skipped": skipped, "dry_run": bool(dry_run), "transport": "usb_web"}


def _build_xochitl_bundle(
    book_path: str,
    bundle_dir: str,
    *,
    parent_id: str = "",
) -> tuple[str, list[str]]:
    """Создаёт нативный пакет документа reMarkable xochitl (<uuid>.pdf/.epub, .metadata, .content)."""
    doc_uuid = str(uuid.uuid4())
    fname = os.path.basename(book_path)
    stem, ext = os.path.splitext(fname)
    ext_low = ext.lower() if ext.lower() in (".pdf", ".epub") else ".pdf"
    file_type = "pdf" if ext_low == ".pdf" else "epub"

    dst_doc = os.path.join(bundle_dir, f"{doc_uuid}{ext_low}")
    shutil.copy2(book_path, dst_doc)

    now_ms = str(int(time.time() * 1000))
    metadata = {
        "deleted": False,
        "lastModified": now_ms,
        "lastOpened": "0",
        "lastOpenedPage": 0,
        "metadatamodified": False,
        "modified": False,
        "parent": str(parent_id or "").strip(),
        "pinned": False,
        "synced": False,
        "type": "DocumentType",
        "version": 1,
        "visibleName": stem,
    }
    content = {
        "extraMetadata": {},
        "fileType": file_type,
        "fontName": "",
        "lastOpenedPage": 0,
        "lineHeight": -1,
        "margins": 125,
        "orientation": "portrait",
        "pageCount": 0,
        "textScale": 1,
    }

    meta_path = os.path.join(bundle_dir, f"{doc_uuid}.metadata")
    cont_path = os.path.join(bundle_dir, f"{doc_uuid}.content")
    with open(meta_path, "w", encoding="utf-8") as fh:
        json.dump(metadata, fh, ensure_ascii=False, indent=2)
    with open(cont_path, "w", encoding="utf-8") as fh:
        json.dump(content, fh, ensure_ascii=False, indent=2)

    return doc_uuid, [dst_doc, meta_path, cont_path]


def sync_to_remarkable_ssh(
    files: list[str],
    *,
    host: str = REMARKABLE_DEFAULT_HOST,
    port: int = 22,
    user: str = "root",
    key_path: str = "",
    parent_id: str = "",
    dry_run: bool = False,
    progress_callback=None,
    cancel_event=None,
    timeout: int = 45,
) -> dict:
    """Доставляет PDF/EPUB на reMarkable по SSH/SFTP (ключ/ssh-agent) в каталог xochitl."""
    clean_host = _validate_host(host)
    clean_user = _validate_ssh_user(user)
    port_num = int(port or 22)
    if not (1 <= port_num <= 65535):
        raise ValueError(f"Некорректный SSH-порт: {port}")

    copied: list[str] = []
    skipped: list[str] = []
    total = len(files)

    if dry_run:
        for idx, fp in enumerate(files, start=1):
            fname = os.path.basename(fp)
            copied.append(fname)
            if progress_callback is not None:
                progress_callback(idx, total, fname)
        return {"copied": copied, "skipped": skipped, "dry_run": True, "transport": "ssh"}

    sftp_bin = shutil.which("sftp")
    if not sftp_bin:
        raise RuntimeError("Системный клиент OpenSSH (sftp) не найден в PATH.")

    common_opts = [
        "-P", str(port_num),
        "-b", "-",
        "-o", f"ConnectTimeout={min(20, max(5, int(timeout)))}",
        "-o", "StrictHostKeyChecking=accept-new",
        "-o", "BatchMode=yes",
    ]
    if key_path and os.path.isfile(key_path):
        common_opts.extend(["-i", os.path.abspath(key_path)])

    creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if sys.platform.startswith("win") else 0
    with tempfile.TemporaryDirectory(prefix="fbc_rm_ssh_") as tmp_dir:
        batch_lines = [f"cd {_quote_sftp_arg(REMARKABLE_XOCHITL_REL_DIR)}"]
        for fp in files:
            if cancel_event is not None and cancel_event.is_set():
                raise ConversionCancelledError("Отправка на reMarkable по SSH отменена.")
            _, bundle_paths = _build_xochitl_bundle(fp, tmp_dir, parent_id=parent_id)
            for bp in bundle_paths:
                batch_lines.append(f"put {_quote_sftp_arg(bp)} {_quote_sftp_arg(os.path.basename(bp))}")

        cmd = [sftp_bin, *common_opts, f"{clean_user}@{clean_host}"]
        proc = subprocess.run(
            cmd,
            input="\n".join(batch_lines) + "\n",
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            creationflags=creationflags,
        )
        if proc.returncode != 0:
            err_txt = (proc.stderr or proc.stdout or "").strip() or f"sftp exit code {proc.returncode}"
            raise RuntimeError(f"Ошибка копирования на reMarkable по SSH: {err_txt}")

    for idx, fp in enumerate(files, start=1):
        fname = os.path.basename(fp)
        copied.append(fname)
        if progress_callback is not None:
            progress_callback(idx, total, fname)

    return {"copied": copied, "skipped": skipped, "dry_run": False, "transport": "ssh"}


def _normalize_cloud_base_url(raw_url: str) -> str:
    clean = str(raw_url or "").strip().rstrip("/")
    if not clean:
        raise ValueError("Не указан HTTPS-адрес сервера reMarkable Cloud / rmfakecloud.")
    if not clean.lower().startswith("https://"):
        raise ValueError("Для reMarkable Cloud требуется защищённый протокол HTTPS.")
    return clean


def register_remarkable_cloud_device(
    one_time_code: str,
    *,
    auth_url: str,
    device_desc: str = "desktop-macos",
    timeout: int = 20,
) -> str:
    """Обменивает 8-символьный одноразовый код на долгосрочный токен устройства."""
    base = _normalize_cloud_base_url(auth_url)
    code = str(one_time_code or "").strip()
    if len(code) < 6 or not code.isalnum():
        raise ValueError("Одноразовый код должен содержать 8 латинских символов или цифр.")

    payload = json.dumps({
        "code": code,
        "deviceDesc": device_desc,
        "deviceID": str(uuid.uuid4()),
    }).encode("utf-8")
    url = f"{base}/token/json/2/device/new"
    req = urllib.request.Request(
        url,
        data=payload,
        method="POST",
        headers={"Content-Type": "application/json", "User-Agent": "FBC-GUI"},
    )
    ctx = _build_ssl_context()
    with safe_urlopen(req, timeout=timeout, context=ctx, require_https=True) as resp:
        token = resp.read(16384).decode("utf-8", errors="replace").strip()
    if not token:
        raise RuntimeError("Облачный сервер вернул пустой токен устройства.")
    return token


def _fetch_remarkable_user_token(device_token: str, auth_url: str, timeout: int = 20) -> str:
    base = _normalize_cloud_base_url(auth_url)
    url = f"{base}/token/json/2/user/new"
    req = urllib.request.Request(
        url,
        data=b"",
        method="POST",
        headers={"Authorization": "Bearer " + str(device_token or "").strip(), "User-Agent": "FBC-GUI"},
    )
    ctx = _build_ssl_context()
    with safe_urlopen(req, timeout=timeout, context=ctx, require_https=True) as resp:
        user_token = resp.read(16384).decode("utf-8", errors="replace").strip()
    if not user_token:
        raise RuntimeError("Не удалось получить сессионный токен облачного API.")
    return user_token


def sync_to_remarkable_cloud(
    files: list[str],
    *,
    device_token: str,
    auth_url: str = "",
    sync_url: str = "",
    dry_run: bool = False,
    progress_callback=None,
    cancel_event=None,
    timeout: int = 45,
) -> dict:
    """Отправляет PDF/EPUB в облачный API reMarkable (или совместимый rmfakecloud) по HTTPS."""
    token = str(device_token or "").strip()
    if not token:
        raise RuntimeError("Не настроен токен облачного API reMarkable. Привяжите устройство в Настройках.")

    copied: list[str] = []
    skipped: list[str] = []
    total = len(files)

    if dry_run:
        for idx, fp in enumerate(files, start=1):
            fname = os.path.basename(fp)
            copied.append(fname)
            if progress_callback is not None:
                progress_callback(idx, total, fname)
        return {"copied": copied, "skipped": skipped, "dry_run": True, "transport": "cloud"}

    eff_sync_base = _normalize_cloud_base_url(sync_url or auth_url)
    eff_auth_base = _normalize_cloud_base_url(auth_url or sync_url)
    user_token = _fetch_remarkable_user_token(token, eff_auth_base, timeout=min(20, timeout))
    ctx = _build_ssl_context()
    upload_url = f"{eff_sync_base}/doc/v2/files"

    for idx, fp in enumerate(files, start=1):
        if cancel_event is not None and cancel_event.is_set():
            raise ConversionCancelledError("Отправка в облако reMarkable отменена.")
        fname = os.path.basename(fp)
        stem = os.path.splitext(fname)[0]
        with open(fp, "rb") as fh:
            data = fh.read()

        meta_header = json.dumps({"file_name": stem}, ensure_ascii=True)
        rm_meta_b64 = base64.b64encode(meta_header.encode("utf-8")).decode("ascii")
        crc_hex = hashlib.sha256(data).hexdigest()

        req = urllib.request.Request(
            upload_url,
            data=data,
            method="POST",
            headers={
                "Authorization": "Bearer " + user_token,
                "Content-Type": _guess_book_mime(fp),
                "Content-Length": str(len(data)),
                "rm-meta": rm_meta_b64,
                "x-fbc-sha256": crc_hex,
                "User-Agent": "FBC-GUI",
            },
        )
        try:
            with safe_urlopen(req, timeout=timeout, context=ctx, require_https=True) as resp:
                status = int(getattr(resp, "status", 200) or 200)
                if status >= 400:
                    raise RuntimeError(f"Облачный API вернул HTTP {status}")
        except urllib.error.HTTPError as e:
            raise RuntimeError(f"Облачный API отклонил загрузку '{fname}' (HTTP {e.code}): {e.reason}") from e
        except urllib.error.URLError as e:
            raise RuntimeError(f"Ошибка сети при отправке в облако reMarkable: {e}") from e

        copied.append(fname)
        if progress_callback is not None:
            progress_callback(idx, total, fname)

    return {"copied": copied, "skipped": skipped, "dry_run": False, "transport": "cloud"}


def sync_books_to_remarkable(
    source_dir: str,
    settings: dict | None = None,
    *,
    dry_run: bool = False,
    explicit_files: list[str] | None = None,
    progress_callback=None,
    cancel_event=None,
) -> dict:
    """Универсальный диспетчер доставки книг на reMarkable (usb_web / ssh / cloud)."""
    cfg = settings if isinstance(settings, dict) else {}
    files = collect_sync_book_files(
        source_dir,
        explicit_files=explicit_files,
        extensions=REMARKABLE_BOOK_EXTENSIONS,
    )
    if not files:
        return {"copied": [], "skipped": [], "dry_run": bool(dry_run), "no_books": True}

    transport = str(cfg.get("remarkable_transport") or "usb_web").strip().lower()
    if transport not in REMARKABLE_TRANSPORTS:
        transport = "usb_web"

    if transport == "usb_web":
        res = sync_to_remarkable_usb_web(
            files,
            host=str(cfg.get("remarkable_host") or REMARKABLE_DEFAULT_HOST),
            dry_run=dry_run,
            progress_callback=progress_callback,
            cancel_event=cancel_event,
        )
    elif transport == "ssh":
        res = sync_to_remarkable_ssh(
            files,
            host=str(cfg.get("remarkable_host") or REMARKABLE_DEFAULT_HOST),
            user=str(cfg.get("remarkable_ssh_user") or "root"),
            key_path=str(cfg.get("remarkable_ssh_key") or ""),
            parent_id=str(cfg.get("remarkable_target_folder_id") or "").strip(),
            dry_run=dry_run,
            progress_callback=progress_callback,
            cancel_event=cancel_event,
        )
    else:
        res = sync_to_remarkable_cloud(
            files,
            device_token=str(cfg.get("remarkable_cloud_token") or ""),
            auth_url=str(cfg.get("remarkable_cloud_url") or ""),
            sync_url=str(cfg.get("remarkable_cloud_sync_url") or ""),
            dry_run=dry_run,
            progress_callback=progress_callback,
            cancel_event=cancel_event,
        )

    res["no_books"] = False
    return res


def test_remarkable_connection(settings: dict | None = None, timeout: int = 10) -> tuple[bool, str]:
    """Проверяет доступность reMarkable для выбранного транспорта (usb_web / ssh / cloud)."""
    cfg = settings if isinstance(settings, dict) else {}
    transport = str(cfg.get("remarkable_transport") or "usb_web").strip().lower()
    try:
        if transport == "usb_web":
            host = _validate_host(str(cfg.get("remarkable_host") or REMARKABLE_DEFAULT_HOST))
            url = f"http://{host}/documents/"
            req = urllib.request.Request(url, method="GET", headers={"User-Agent": "FBC-GUI"})
            with safe_urlopen(req, timeout=timeout, require_https=False, allow_private_ips=True) as resp:
                return True, f"reMarkable USB Web ({host}) — HTTP {getattr(resp, 'status', 200)}"
        if transport == "ssh":
            host = _validate_host(str(cfg.get("remarkable_host") or REMARKABLE_DEFAULT_HOST))
            user = _validate_ssh_user(str(cfg.get("remarkable_ssh_user") or "root"))
            sftp_bin = shutil.which("sftp")
            if not sftp_bin:
                return False, "OpenSSH (sftp) не найден в системе."
            key_path = str(cfg.get("remarkable_ssh_key") or "")
            cmd = [
                sftp_bin,
                "-b", "-",
                "-o", f"ConnectTimeout={timeout}",
                "-o", "StrictHostKeyChecking=accept-new",
                "-o", "BatchMode=yes",
            ]
            if key_path and os.path.isfile(key_path):
                cmd.extend(["-i", os.path.abspath(key_path)])
            cmd.append(f"{user}@{host}")
            proc = subprocess.run(
                cmd,
                input="pwd\n",
                capture_output=True,
                text=True,
                timeout=timeout + 5,
            )
            if proc.returncode == 0:
                return True, f"SSH {user}@{host} — OK"
            return False, (proc.stderr or proc.stdout or f"sftp exit {proc.returncode}").strip()
        token = str(cfg.get("remarkable_cloud_token") or "").strip()
        auth_url = str(cfg.get("remarkable_cloud_url") or "").strip()
        if not token or not auth_url:
            return False, "Укажите URL облачного API и токен устройства."
        _fetch_remarkable_user_token(token, auth_url, timeout=timeout)
        return True, "reMarkable Cloud — OK"
    except Exception as e:
        return False, str(e)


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
        with safe_urlopen(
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
    """Читает список книг и папок (включая пустые) на reMarkable через USB-веб-интерфейс."""
    cfg = settings if isinstance(settings, dict) else {}
    transport = str(cfg.get("remarkable_transport") or "usb_web").strip().lower()
    if transport not in REMARKABLE_TRANSPORTS:
        transport = "usb_web"
    if transport != "usb_web":
        raise RuntimeError(
            "Просмотр списка книг во вкладке «Ридер» для reMarkable поддерживается в режиме транспорта USB Web (10.11.99.1)."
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


def download_remarkable_usb_web_book(
    doc_id: str,
    dest_path: str,
    *,
    host: str = REMARKABLE_DEFAULT_HOST,
    port: int = 80,
    cancel_event=None,
    timeout: int = 60,
) -> str:
    """Скачивает документ с reMarkable через USB-веб-интерфейс (/download/<id>/placeholder)."""
    clean_id = str(doc_id or "").strip()
    if not clean_id:
        raise ValueError("Не указан идентификатор документа reMarkable.")
    clean_host = _validate_host(host)
    port_num = int(port or 80)
    if not (1 <= port_num <= 65535):
        raise ValueError(f"Некорректный порт: {port}")
    host_part = f"{clean_host}:{port_num}" if port_num != 80 else clean_host
    safe_id = urllib.parse.quote(clean_id, safe="")
    url = f"http://{host_part}/download/{safe_id}/placeholder"

    req = urllib.request.Request(url, method="GET", headers={"User-Agent": "FBC-GUI"})
    abs_dest = os.path.abspath(dest_path)
    dest_dir = os.path.dirname(abs_dest) or "."
    os.makedirs(dest_dir, exist_ok=True)

    fd, tmp_path = tempfile.mkstemp(prefix=".fbc_rm_dl_", dir=dest_dir)
    try:
        try:
            with os.fdopen(fd, "wb") as out_fh:
                with safe_urlopen(
                    req,
                    timeout=timeout,
                    require_https=False,
                    allow_private_ips=True,
                ) as resp:
                    status = int(getattr(resp, "status", 200) or 200)
                    if status >= 400:
                        raise RuntimeError(f"reMarkable USB Web вернул HTTP {status}")
                    while True:
                        if cancel_event is not None and cancel_event.is_set():
                            raise MtpCancelledError("Операция скачивания отменена.")
                        chunk = resp.read(65536)
                        if not chunk:
                            break
                        out_fh.write(chunk)
        except urllib.error.URLError as e:
            raise RuntimeError(
                f"Не удалось скачать документ с reMarkable ({url}): {e}"
            ) from e
        atomic_replace(tmp_path, abs_dest)
        return abs_dest
    except BaseException:
        try:
            if os.path.exists(tmp_path):
                os.remove(tmp_path)
        except OSError:
            pass
        raise
