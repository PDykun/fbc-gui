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
import threading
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
    MtpStorageInfo,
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
_SAFE_UUID_RE = re.compile(r"^[A-Za-z0-9_-]{1,128}$")


def _validate_xochitl_uuid(item_id: str) -> str:
    clean = str(item_id or "").strip()
    if not clean or clean.startswith("-") or not _SAFE_UUID_RE.fullmatch(clean):
        raise ValueError(f"Некорректный идентификатор элемента reMarkable: {item_id!r}")
    return clean


def _validate_host(host: str) -> str:
    clean = str(host or REMARKABLE_DEFAULT_HOST).strip()
    if not clean or clean.startswith("-") or not _SAFE_HOST_RE.fullmatch(clean):
        raise ValueError(f"Некорректный адрес reMarkable: {host!r}")
    return clean


def _subprocess_creationflags() -> int:
    return getattr(subprocess, "CREATE_NO_WINDOW", 0) if sys.platform.startswith("win") else 0


def _run_subprocess_cancellable(
    cmd: list[str],
    *,
    input_text: str | None = None,
    cancel_event=None,
    timeout: int = 30,
    cancel_exc: type[Exception] = MtpCancelledError,
    cancel_message: str = "Операция reMarkable по SSH отменена.",
) -> subprocess.CompletedProcess:
    """Запускает подпроцесс SSH/SFTP с поддержкой cancel_event, таймаута и CREATE_NO_WINDOW."""
    if cancel_event is not None and cancel_event.is_set():
        raise cancel_exc(cancel_message)
    proc = subprocess.Popen(
        cmd,
        stdin=subprocess.PIPE if input_text is not None else subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        creationflags=_subprocess_creationflags(),
    )
    out_chunks: list[bytes] = []
    err_chunks: list[bytes] = []

    def _drain(stream, sink: list[bytes]) -> None:
        if stream is None:
            return
        try:
            while True:
                chunk = stream.read(65536)
                if not chunk:
                    break
                sink.append(chunk)
        except Exception:
            pass
        finally:
            try:
                stream.close()
            except Exception:
                pass

    def _feed(stream, payload: bytes) -> None:
        if stream is None:
            return
        try:
            stream.write(payload)
            stream.flush()
        except (BrokenPipeError, OSError):
            pass
        finally:
            try:
                stream.close()
            except Exception:
                pass

    t_out = threading.Thread(target=_drain, args=(proc.stdout, out_chunks), daemon=True)
    t_err = threading.Thread(target=_drain, args=(proc.stderr, err_chunks), daemon=True)
    t_in = None
    t_out.start()
    t_err.start()
    if input_text is not None and proc.stdin is not None:
        t_in = threading.Thread(target=_feed, args=(proc.stdin, input_text.encode("utf-8")), daemon=True)
        t_in.start()

    deadline = time.monotonic() + max(1, int(timeout))
    try:
        while True:
            rc = proc.poll()
            if rc is not None:
                break
            if cancel_event is not None and cancel_event.is_set():
                try:
                    proc.terminate()
                    proc.wait(timeout=2.0)
                except Exception:
                    try:
                        proc.kill()
                        proc.wait(timeout=2.0)
                    except Exception:
                        pass
                raise cancel_exc(cancel_message)
            if time.monotonic() >= deadline:
                try:
                    proc.terminate()
                    proc.wait(timeout=2.0)
                except Exception:
                    try:
                        proc.kill()
                        proc.wait(timeout=2.0)
                    except Exception:
                        pass
                raise subprocess.TimeoutExpired(cmd, timeout)
            time.sleep(0.05)
    finally:
        if proc.poll() is None:
            try:
                proc.kill()
                proc.wait(timeout=2.0)
            except Exception:
                pass
        if t_in is not None:
            t_in.join(timeout=2.0)
        t_out.join(timeout=2.0)
        t_err.join(timeout=2.0)

    stdout_text = b"".join(out_chunks).decode("utf-8", errors="replace")
    stderr_text = b"".join(err_chunks).decode("utf-8", errors="replace")
    return subprocess.CompletedProcess(cmd, proc.returncode, stdout_text, stderr_text)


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
    auto_restart_xochitl: bool = False,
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
        return {
            "copied": copied,
            "skipped": skipped,
            "dry_run": True,
            "transport": "ssh",
            "ui_restarted": False,
        }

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

    with tempfile.TemporaryDirectory(prefix="fbc_rm_ssh_") as tmp_dir:
        batch_lines = [f"cd {_quote_sftp_arg(REMARKABLE_XOCHITL_REL_DIR)}"]
        for fp in files:
            if cancel_event is not None and cancel_event.is_set():
                raise ConversionCancelledError("Отправка на reMarkable по SSH отменена.")
            _, bundle_paths = _build_xochitl_bundle(fp, tmp_dir, parent_id=parent_id)
            for bp in bundle_paths:
                batch_lines.append(f"put {_quote_sftp_arg(bp)} {_quote_sftp_arg(os.path.basename(bp))}")

        cmd = [sftp_bin, *common_opts, f"{clean_user}@{clean_host}"]
        proc = _run_subprocess_cancellable(
            cmd,
            input_text="\n".join(batch_lines) + "\n",
            cancel_event=cancel_event,
            timeout=timeout,
            cancel_exc=ConversionCancelledError,
            cancel_message="Отправка на reMarkable по SSH отменена.",
        )
        if proc.returncode != 0:
            err_txt = (proc.stderr or proc.stdout or "").strip() or f"sftp exit code {proc.returncode}"
            raise RuntimeError(f"Ошибка копирования на reMarkable по SSH: {err_txt}")

    for idx, fp in enumerate(files, start=1):
        fname = os.path.basename(fp)
        copied.append(fname)
        if progress_callback is not None:
            progress_callback(idx, total, fname)

    ui_restarted = False
    if auto_restart_xochitl and copied:
        restart_remarkable_xochitl_ssh(
            settings={
                "remarkable_host": clean_host,
                "remarkable_ssh_user": clean_user,
                "remarkable_ssh_key": key_path,
                "remarkable_ssh_port": str(port_num),
            },
            port=port_num,
            timeout=min(25, timeout),
        )
        ui_restarted = True

    return {
        "copied": copied,
        "skipped": skipped,
        "dry_run": False,
        "transport": "ssh",
        "ui_restarted": ui_restarted,
    }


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
        auto_restart = str(cfg.get("remarkable_auto_restart_xochitl") or "false").strip().lower() == "true"
        res = sync_to_remarkable_ssh(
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
            with safe_urlopen(req, timeout=timeout, require_https=False, allow_private_ips=True) as resp:
                return True, f"reMarkable USB Web ({host}) — HTTP {getattr(resp, 'status', 200)}"
        if transport == "ssh":
            host, user, port_num, key_path = _resolve_ssh_conn(cfg)
            sftp_bin = shutil.which("sftp")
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
            proc = _run_subprocess_cancellable(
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


def _parse_ssh_port(settings: dict | None = None, port: int | None = None) -> int:
    cfg = settings if isinstance(settings, dict) else {}
    raw = port if port is not None else (cfg.get("remarkable_ssh_port") or 22)
    try:
        port_num = int(str(raw).strip() or "22")
    except (TypeError, ValueError) as e:
        raise ValueError(f"Некорректный SSH-порт: {raw!r}") from e
    if not (1 <= port_num <= 65535):
        raise ValueError(f"Некорректный SSH-порт: {raw!r}")
    return port_num


def _resolve_ssh_conn(settings: dict | None = None, *, port: int | None = None) -> tuple[str, str, int, str]:
    cfg = settings if isinstance(settings, dict) else {}
    host = _validate_host(str(cfg.get("remarkable_host") or REMARKABLE_DEFAULT_HOST))
    user = _validate_ssh_user(str(cfg.get("remarkable_ssh_user") or "root"))
    port_num = _parse_ssh_port(cfg, port=port)
    key_path = str(cfg.get("remarkable_ssh_key") or "").strip()
    return host, user, port_num, key_path


def _run_remarkable_sftp_batch(
    batch_lines: list[str],
    *,
    host: str,
    user: str,
    port: int = 22,
    key_path: str = "",
    timeout: int = 30,
    cancel_event=None,
) -> subprocess.CompletedProcess:
    sftp_bin = shutil.which("sftp")
    if not sftp_bin:
        raise RuntimeError("Системный клиент OpenSSH (sftp) не найден в PATH.")
    cmd = [
        sftp_bin,
        "-P", str(port),
        "-b", "-",
        "-o", f"ConnectTimeout={min(20, max(5, int(timeout)))}",
        "-o", "StrictHostKeyChecking=accept-new",
        "-o", "BatchMode=yes",
    ]
    if key_path and os.path.isfile(key_path):
        cmd.extend(["-i", os.path.abspath(key_path)])
    cmd.append(f"{user}@{host}")
    proc = _run_subprocess_cancellable(
        cmd,
        input_text="\n".join(batch_lines) + "\n",
        cancel_event=cancel_event,
        timeout=timeout,
    )
    if proc.returncode != 0:
        err_txt = (proc.stderr or proc.stdout or "").strip() or f"sftp exit code {proc.returncode}"
        raise RuntimeError(f"Ошибка SFTP на reMarkable: {err_txt}")
    return proc


def _run_remarkable_ssh_cmd(
    remote_cmd: str,
    *,
    host: str,
    user: str,
    port: int = 22,
    key_path: str = "",
    timeout: int = 20,
    cancel_event=None,
) -> subprocess.CompletedProcess:
    ssh_bin = shutil.which("ssh")
    if not ssh_bin:
        raise RuntimeError("Системный клиент OpenSSH (ssh) не найден в PATH.")
    cmd = [
        ssh_bin,
        "-p", str(port),
        "-o", f"ConnectTimeout={min(15, max(5, int(timeout)))}",
        "-o", "StrictHostKeyChecking=accept-new",
        "-o", "BatchMode=yes",
    ]
    if key_path and os.path.isfile(key_path):
        cmd.extend(["-i", os.path.abspath(key_path)])
    cmd.extend([f"{user}@{host}", remote_cmd])
    proc = _run_subprocess_cancellable(
        cmd,
        cancel_event=cancel_event,
        timeout=timeout,
    )
    if proc.returncode != 0:
        err_txt = (proc.stderr or proc.stdout or "").strip() or f"ssh exit code {proc.returncode}"
        raise RuntimeError(f"Ошибка SSH на reMarkable: {err_txt}")
    return proc


_SFTP_LS_LINE_RE = re.compile(
    r"^(?P<perms>[drwxstSTl-]{10})\s+\d+\s+\S+\s+\S+\s+(?P<size>\d+)\s+\S+\s+\S+\s+\S+\s+(?P<name>.+?)\s*$"
)


def _parse_df_k_output(stdout: str) -> tuple[int, int]:
    """Разбирает вывод `df -k` и возвращает (total_bytes, free_bytes) или (0, 0)."""
    lines = [ln.strip() for ln in str(stdout or "").splitlines() if ln.strip()]
    if len(lines) < 2:
        return 0, 0
    # Берём последнюю строку (устойчиво к переносу длинного имени ФС на две строки)
    parts = lines[-1].split()
    if len(parts) < 4:
        return 0, 0
    # В POSIX `df -k`: [Filesystem] 1K-blocks Used Available Use% Mounted-on
    nums = [int(tok) for tok in parts if tok.isdigit()]
    if len(nums) < 3:
        return 0, 0
    total_kb, _used_kb, avail_kb = nums[0], nums[1], nums[2]
    if total_kb <= 0:
        return 0, 0
    return total_kb * 1024, max(0, avail_kb * 1024)


def get_remarkable_storage_ssh(
    settings: dict | None = None,
    *,
    port: int | None = None,
    timeout: int = 10,
) -> MtpStorageInfo | None:
    """Возвращает информацию о свободном и общем месте на reMarkable по SSH (`df -k`)."""
    try:
        host, user, port_num, key_path = _resolve_ssh_conn(settings, port=port)
        proc = _run_remarkable_ssh_cmd(
            f"df -k $HOME/{REMARKABLE_XOCHITL_REL_DIR}",
            host=host,
            user=user,
            port=port_num,
            key_path=key_path,
            timeout=timeout,
        )
        total_b, free_b = _parse_df_k_output(proc.stdout or "")
        if total_b <= 0:
            return None
        return MtpStorageInfo(
            storage_id="remarkable",
            description="reMarkable",
            max_capacity=total_b,
            free_space=free_b,
        )
    except Exception:
        return None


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
            batch_lines.append(f"get {_quote_sftp_arg(fname)} {_quote_sftp_arg(dst)}")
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


def download_remarkable_ssh_book(
    doc_id: str,
    dest_path: str,
    *,
    settings: dict | None = None,
    port: int | None = None,
    cancel_event=None,
    timeout: int = 60,
) -> str:
    """Скачивает исходный PDF/EPUB документа с reMarkable по SSH/SFTP."""
    clean_id = _validate_xochitl_uuid(doc_id)
    host, user, port_num, key_path = _resolve_ssh_conn(settings, port=port)
    if cancel_event is not None and cancel_event.is_set():
        raise MtpCancelledError("Операция скачивания отменена.")

    proc = _run_remarkable_sftp_batch(
        [f"cd {_quote_sftp_arg(REMARKABLE_XOCHITL_REL_DIR)}", f"ls -1 {_quote_sftp_arg(clean_id + '.*')}"],
        host=host,
        user=user,
        port=port_num,
        key_path=key_path,
        timeout=min(20, timeout),
        cancel_event=cancel_event,
    )
    remote_doc_name = ""
    for line in (proc.stdout or "").splitlines():
        cand = line.strip()
        if cand.lower() in (f"{clean_id}.pdf".lower(), f"{clean_id}.epub".lower()):
            remote_doc_name = cand
            break
    if not remote_doc_name:
        raise FileNotFoundError(f"На reMarkable не найден PDF/EPUB файл для документа {clean_id}.")

    abs_dest = os.path.abspath(dest_path)
    dest_dir = os.path.dirname(abs_dest) or "."
    os.makedirs(dest_dir, exist_ok=True)
    fd, tmp_path = tempfile.mkstemp(prefix=".fbc_rm_ssh_dl_", dir=dest_dir)
    os.close(fd)
    try:
        if cancel_event is not None and cancel_event.is_set():
            raise MtpCancelledError("Операция скачивания отменена.")
        _run_remarkable_sftp_batch(
            [
                f"cd {_quote_sftp_arg(REMARKABLE_XOCHITL_REL_DIR)}",
                f"get {_quote_sftp_arg(remote_doc_name)} {_quote_sftp_arg(tmp_path)}",
            ],
            host=host,
            user=user,
            port=port_num,
            key_path=key_path,
            timeout=timeout,
            cancel_event=cancel_event,
        )
        atomic_replace(tmp_path, abs_dest)
        return abs_dest
    except BaseException:
        try:
            if os.path.exists(tmp_path):
                os.remove(tmp_path)
        except OSError:
            pass
        raise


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
            get_lines.append(f"get {_quote_sftp_arg(fname)} {_quote_sftp_arg(os.path.join(tmp_dir, fname))}")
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
            with open(fp, encoding="utf-8", errors="replace") as fh:
                data = json.load(fh)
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

    _update_remarkable_metadata_ssh([item_id], _mutate, settings=settings, port=port, timeout=timeout)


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

    return _update_remarkable_metadata_ssh(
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

        return _update_remarkable_metadata_ssh(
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


def restart_remarkable_xochitl_ssh(
    settings: dict | None = None,
    *,
    port: int | None = None,
    timeout: int = 20,
) -> None:
    """Перезапускает интерфейс xochitl на reMarkable (systemctl restart xochitl) по SSH."""
    host, user, port_num, key_path = _resolve_ssh_conn(settings, port=port)
    _run_remarkable_ssh_cmd(
        "systemctl restart xochitl",
        host=host,
        user=user,
        port=port_num,
        key_path=key_path,
        timeout=timeout,
    )
