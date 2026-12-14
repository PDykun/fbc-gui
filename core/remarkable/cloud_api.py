"""USB Web (10.11.99.1), Cloud API (rmfakecloud) и диспетчер доставки на reMarkable."""

from __future__ import annotations

import base64
import hashlib
import json
import os
import shutil
import tempfile
import urllib.error
import urllib.parse
import urllib.request
import uuid

from core.device_sync import collect_sync_book_files
from core.fb2_processor import ConversionCancelledError
from core.fs_utils import atomic_replace
from core.mtp import MtpCancelledError
from core.network_delivery import _build_multipart_body
from core.remarkable.ssh_client import (
    REMARKABLE_BOOK_EXTENSIONS,
    REMARKABLE_DEFAULT_HOST,
    REMARKABLE_TRANSPORTS,
    _guess_book_mime,
    _parse_ssh_port,
    _resolve_ssh_conn,
    _rm_attr,
    _run_subprocess_cancellable,
    _validate_host,
    sync_to_remarkable_ssh,
)
from core.updater import _build_ssl_context, safe_urlopen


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
                with _rm_attr("safe_urlopen", safe_urlopen)(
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
    with _rm_attr("safe_urlopen", safe_urlopen)(req, timeout=timeout, context=ctx, require_https=True) as resp:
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
    with _rm_attr("safe_urlopen", safe_urlopen)(req, timeout=timeout, context=ctx, require_https=True) as resp:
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
            with _rm_attr("safe_urlopen", safe_urlopen)(req, timeout=timeout, context=ctx, require_https=True) as resp:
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
        auto_restart = str(cfg.get("remarkable_auto_restart_xochitl") or "false").strip().lower() == "true"
        res = _rm_attr("sync_to_remarkable_ssh", sync_to_remarkable_ssh)(
            files,
            host=str(cfg.get("remarkable_host") or REMARKABLE_DEFAULT_HOST),
            port=_parse_ssh_port(cfg),
            user=str(cfg.get("remarkable_ssh_user") or "root"),
            key_path=str(cfg.get("remarkable_ssh_key") or ""),
            parent_id=str(cfg.get("remarkable_target_folder_id") or "").strip(),
            auto_restart_xochitl=auto_restart,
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
            with _rm_attr("safe_urlopen", safe_urlopen)(req, timeout=timeout, require_https=False, allow_private_ips=True) as resp:
                return True, f"reMarkable USB Web ({host}) — HTTP {getattr(resp, 'status', 200)}"
        if transport == "ssh":
            host, user, port_num, key_path = _resolve_ssh_conn(cfg)
            sftp_bin = _rm_attr("shutil", shutil).which("sftp")
            if not sftp_bin:
                return False, "OpenSSH (sftp) не найден в системе."
            cmd = [
                sftp_bin,
                "-P", str(port_num),
                "-b", "-",
                "-o", f"ConnectTimeout={timeout}",
                "-o", "StrictHostKeyChecking=accept-new",
                "-o", "BatchMode=yes",
            ]
            if key_path and os.path.isfile(key_path):
                cmd.extend(["-i", os.path.abspath(key_path)])
            cmd.append(f"{user}@{host}")
            proc = _rm_attr("_run_subprocess_cancellable", _run_subprocess_cancellable)(
                cmd,
                input_text="pwd\n",
                timeout=timeout + 5,
            )
            if proc.returncode == 0:
                port_suffix = f":{port_num}" if port_num != 22 else ""
                return True, f"SSH {user}@{host}{port_suffix} — OK"
            return False, (proc.stderr or proc.stdout or f"sftp exit {proc.returncode}").strip()
        token = str(cfg.get("remarkable_cloud_token") or "").strip()
        auth_url = str(cfg.get("remarkable_cloud_url") or "").strip()
        if not token or not auth_url:
            return False, "Укажите URL облачного API и токен устройства."
        _fetch_remarkable_user_token(token, auth_url, timeout=timeout)
        return True, "reMarkable Cloud — OK"
    except Exception as e:
        return False, str(e)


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
                with _rm_attr("safe_urlopen", safe_urlopen)(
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
