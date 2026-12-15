"""Сетевые драйверы доставки книг: WebDAV, SFTP и KOReader Wireless Push.

Работают полностью средствами стандартной библиотеки Python и системного OpenSSH (для SFTP),
без сторонних пакетов:
- WebDAV (Nextcloud, Synology NAS, PocketBook/Boox WebDAV): ``MKCOL`` + ``HEAD`` + ``PUT`` через ``safe_urlopen``;
- SFTP (домашние NAS и серверы): пакетный режим OpenSSH ``sftp -b -`` с поддержкой ключа или ``SSH_ASKPASS``;
- KOReader Wireless Push:
  1) нативный протокол Calibre Wireless Device (TCP + UDP-обнаружение на порту 9090 — работает со всеми KOReader);
  2) прямой HTTP multipart push (если указан URL вида ``http://ip:port/...``, например BooxDrop / HTTP-приёмник).
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import mimetypes
import os
import re
import select
import shutil
import socket
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid

from core.device_sync import EBOOK_SYNC_EXTENSIONS, collect_sync_book_files
from core.fb2_processor import ConversionCancelledError
from core.logger import get_logger, redact_url_credentials
from core.updater import _build_ssl_context, is_allowed_network_target, is_safe_http_url, safe_urlopen

logger = get_logger("network_delivery")

_SAFE_HOST_RE = re.compile(r"^[A-Za-z0-9._:\[\]-]{1,253}$")
_SAFE_USER_RE = re.compile(r"^[A-Za-z0-9._@+-]{1,128}$")

# Максимальный размер одного файла при сетевой отправке в память (WebDAV PUT / KOReader HTTP)
MAX_NETWORK_UPLOAD_BYTES = 512 * 1024 * 1024

# Стандартные порты UDP-рассылки KOReader / Calibre Wireless Device
KOREADER_DISCOVERY_PORTS = (54982, 48123, 39001, 44044, 59678)

# Коды операций протокола Calibre SmartDevice / KOReader Wireless
_OP_OK = 0
_OP_GET_INITIALIZATION_INFO = 0
_OP_GET_DEVICE_INFORMATION = 3
_OP_SEND_BOOK = 8
_OP_NOOP = 12


def _clean_remote_segments(remote_dir: str) -> list[str]:
    raw = str(remote_dir or "").replace("\\", "/").strip("/")
    if not raw:
        return []
    parts = [p.strip() for p in raw.split("/") if p.strip() and p.strip() not in (".", "..")]
    return parts


def _basic_auth_header(username: str, password: str) -> str:
    token = base64.b64encode(f"{username}:{password}".encode()).decode("ascii")
    return f"Basic {token}"


def _warn_if_insecure_basic_auth(url: str, service_label: str) -> None:
    """Логирует предупреждение (без учётных данных) при отправке Basic Auth по незашифрованному HTTP."""
    scheme = (urllib.parse.urlparse(str(url or "")).scheme or "").strip().lower()
    if scheme == "http":
        logger.warning(
            "Отправка Basic Auth по незашифрованному HTTP (%s): %s",
            service_label,
            redact_url_credentials(url),
        )


def _guess_mime(filepath: str) -> str:
    low = str(filepath or "").lower()
    if low.endswith(".epub"):
        return "application/epub+zip"
    if low.endswith(".pdf"):
        return "application/pdf"
    if low.endswith(".azw3") or low.endswith(".mobi"):
        return "application/x-mobipocket-ebook"
    if low.endswith(".cbz"):
        return "application/vnd.comicbook+zip"
    if low.endswith(".cbr"):
        return "application/vnd.comicbook-rar"
    return mimetypes.guess_type(filepath)[0] or "application/octet-stream"


def _build_multipart_body(field_name: str, filename: str, file_bytes: bytes, content_type: str) -> tuple[bytes, str]:
    boundary = f"----FBCGuiUpload{uuid.uuid4().hex}"
    safe_fname = filename.replace('"', "'").replace("\r", "").replace("\n", "")
    head = (
        f"--{boundary}\r\n"
        f'Content-Disposition: form-data; name="{field_name}"; filename="{safe_fname}"\r\n'
        f"Content-Type: {content_type}\r\n\r\n"
    ).encode()
    tail = f"\r\n--{boundary}--\r\n".encode()
    return head + file_bytes + tail, f"multipart/form-data; boundary={boundary}"


# =============================================================================
# 1. WebDAV (Nextcloud / Synology / NAS / PocketBook / Boox)
# =============================================================================

def _validate_webdav_url(url: str) -> str:
    clean = str(url or "").strip()
    if not clean:
        raise ValueError("Не указан адрес WebDAV-сервера.")
    safe_clean = redact_url_credentials(clean)
    if not is_safe_http_url(clean, allow_relative=False, require_https=False):
        raise ValueError(f"Некорректный WebDAV URL (ожидается http:// или https://): {safe_clean}")
    if not is_allowed_network_target(clean, allow_private=True):
        raise ValueError(f"Запрещённый сетевой адрес WebDAV (link-local/multicast): {safe_clean}")
    return clean.rstrip("/")


def _url_allowed_hosts(url: str) -> tuple[str, ...] | None:
    host = (urllib.parse.urlparse(str(url or "")).hostname or "").strip().lower()
    return (host,) if host else None


def _join_url_path(base_url: str, segments: list[str]) -> str:
    if not segments:
        return base_url
    encoded = "/".join(urllib.parse.quote(seg, safe="") for seg in segments)
    return f"{base_url}/{encoded}"


def _webdav_ensure_dirs(
    base_url: str,
    segments: list[str],
    headers: dict[str, str],
    *,
    ctx,
    timeout: int,
) -> None:
    allowed = _url_allowed_hosts(base_url)
    cur_segments: list[str] = []
    for seg in segments:
        cur_segments.append(seg)
        dir_url = _join_url_path(base_url, cur_segments) + "/"
        req = urllib.request.Request(dir_url, method="MKCOL", headers=dict(headers))
        try:
            with safe_urlopen(
                req,
                timeout=timeout,
                context=ctx,
                require_https=False,
                max_redirects=0,
                allowed_hosts=allowed,
                allow_private_ips=True,
            ):
                pass
        except urllib.error.HTTPError as e:
            # 405 Method Not Allowed / 301 / 409 обычно означают, что каталог уже существует
            if e.code not in (301, 302, 405, 409):
                raise RuntimeError(f"WebDAV MKCOL '{seg}' вернул HTTP {e.code}: {e.reason}") from e


def sync_books_to_webdav(
    source_dir: str,
    url: str,
    *,
    username: str = "",
    password: str = "",
    remote_dir: str = "",
    dry_run: bool = False,
    explicit_files: list[str] | None = None,
    progress_callback=None,
    cancel_event=None,
    timeout: int = 30,
) -> dict:
    """Отправляет книги на WebDAV-сервер (Nextcloud, Synology NAS и др.) с пропуском совпадений по размеру."""
    base_url = _validate_webdav_url(url)
    files = collect_sync_book_files(source_dir, explicit_files=explicit_files, extensions=EBOOK_SYNC_EXTENSIONS)
    if not files:
        return {"copied": [], "skipped": [], "dry_run": bool(dry_run), "no_books": True}

    dir_segments = _clean_remote_segments(remote_dir)
    headers = {"User-Agent": "FBC-GUI"}
    if username or password:
        _warn_if_insecure_basic_auth(base_url, "WebDAV")
        headers["Authorization"] = _basic_auth_header(username, password)
    ctx = _build_ssl_context()

    if not dry_run and dir_segments:
        _webdav_ensure_dirs(base_url, dir_segments, headers, ctx=ctx, timeout=timeout)

    copied: list[str] = []
    skipped: list[str] = []
    total = len(files)

    for idx, fp in enumerate(files, start=1):
        if cancel_event is not None and cancel_event.is_set():
            raise ConversionCancelledError("Отправка по WebDAV отменена.")
        fname = os.path.basename(fp)
        file_url = _join_url_path(base_url, [*dir_segments, fname])
        try:
            local_size = os.path.getsize(fp)
        except OSError:
            local_size = -1

        allowed = _url_allowed_hosts(base_url)
        # Проверяем существование файла на сервере по HEAD + Content-Length
        same_on_server = False
        if local_size >= 0:
            head_req = urllib.request.Request(file_url, method="HEAD", headers=dict(headers))
            try:
                with safe_urlopen(
                    head_req,
                    timeout=min(15, timeout),
                    context=ctx,
                    require_https=False,
                    max_redirects=0,
                    allowed_hosts=allowed,
                    allow_private_ips=True,
                ) as hresp:
                    cl = hresp.headers.get("Content-Length")
                    if cl is not None and str(cl).strip().isdigit() and int(cl) == local_size:
                        same_on_server = True
            except urllib.error.HTTPError:
                pass
            except urllib.error.URLError:
                if dry_run:
                    raise

        if same_on_server:
            skipped.append(fname)
            if progress_callback is not None:
                progress_callback(idx, total, fname)
            continue

        if not dry_run:
            if local_size > MAX_NETWORK_UPLOAD_BYTES:
                raise ValueError(
                    f"Файл '{fname}' превышает лимит сетевой отправки ({MAX_NETWORK_UPLOAD_BYTES} байт)."
                )
            with open(fp, "rb") as fh:
                payload = fh.read(MAX_NETWORK_UPLOAD_BYTES + 1)
            if len(payload) > MAX_NETWORK_UPLOAD_BYTES:
                raise ValueError(
                    f"Файл '{fname}' превышает лимит сетевой отправки ({MAX_NETWORK_UPLOAD_BYTES} байт)."
                )
            put_headers = dict(headers)
            put_headers["Content-Type"] = _guess_mime(fp)
            put_headers["Content-Length"] = str(len(payload))
            put_req = urllib.request.Request(file_url, data=payload, method="PUT", headers=put_headers)
            try:
                with safe_urlopen(
                    put_req,
                    timeout=timeout,
                    context=ctx,
                    require_https=False,
                    max_redirects=0,
                    allowed_hosts=allowed,
                    allow_private_ips=True,
                ) as presp:
                    status = int(getattr(presp, "status", 200) or 200)
                    if status >= 400:
                        raise RuntimeError(f"WebDAV PUT вернул HTTP {status}")
            except urllib.error.HTTPError as e:
                raise RuntimeError(f"WebDAV отклонил загрузку '{fname}' (HTTP {e.code}): {e.reason}") from e
            except urllib.error.URLError as e:
                raise RuntimeError(
                    f"Ошибка соединения с WebDAV ({redact_url_credentials(base_url)}): {redact_url_credentials(str(e))}"
                ) from e

        copied.append(fname)
        if progress_callback is not None:
            progress_callback(idx, total, fname)

    return {"copied": copied, "skipped": skipped, "dry_run": bool(dry_run), "no_books": False}


# =============================================================================
# 2. SFTP (системный OpenSSH sftp -b -)
# =============================================================================

def _validate_sftp_host(host: str) -> str:
    clean = str(host or "").strip()
    if not clean or clean.startswith("-") or not _SAFE_HOST_RE.fullmatch(clean):
        raise ValueError(f"Некорректный SFTP-хост: {host!r}")
    return clean


def _validate_sftp_user(username: str) -> str:
    clean = str(username or "").strip()
    if not clean:
        return ""
    if clean.startswith("-") or not _SAFE_USER_RE.fullmatch(clean):
        raise ValueError(f"Некорректное имя пользователя SFTP: {username!r}")
    return clean


def _quote_sftp_arg(val: str) -> str:
    escaped = str(val).replace("\\", "\\\\").replace('"', '\\"')
    return f'"{escaped}"'


def _build_sftp_batch_script(local_files: list[str], remote_dir: str) -> str:
    lines: list[str] = []
    raw_dir = str(remote_dir or "").replace("\\", "/").strip()
    if raw_dir:
        is_abs = raw_dir.startswith("/")
        segs = _clean_remote_segments(raw_dir)
        cur = ""
        for seg in segs:
            cur = f"{cur}/{seg}" if (cur or is_abs) else seg
            lines.append(f"-mkdir {_quote_sftp_arg(cur)}")
        if cur:
            lines.append(f"cd {_quote_sftp_arg(cur)}")
    for fp in local_files:
        fname = os.path.basename(fp)
        lines.append(f"put {_quote_sftp_arg(os.path.abspath(fp))} {_quote_sftp_arg(fname)}")
    return "\n".join(lines) + "\n"


def sync_books_to_sftp(
    source_dir: str,
    host: str,
    *,
    port: int = 22,
    username: str = "",
    password: str = "",
    key_path: str = "",
    remote_dir: str = "",
    dry_run: bool = False,
    explicit_files: list[str] | None = None,
    progress_callback=None,
    cancel_event=None,
    timeout: int = 60,
) -> dict:
    """Отправляет книги на SFTP-сервер через встроенный в ОС OpenSSH ``sftp -b -``."""
    clean_host = _validate_sftp_host(host)
    clean_user = _validate_sftp_user(username)
    port_num = int(port or 22)
    if not (1 <= port_num <= 65535):
        raise ValueError(f"Некорректный порт SFTP: {port}")

    files = collect_sync_book_files(source_dir, explicit_files=explicit_files, extensions=EBOOK_SYNC_EXTENSIONS)
    if not files:
        return {"copied": [], "skipped": [], "dry_run": bool(dry_run), "no_books": True}

    copied: list[str] = []
    skipped: list[str] = []
    total = len(files)

    if dry_run:
        for idx, fp in enumerate(files, start=1):
            fname = os.path.basename(fp)
            copied.append(fname)
            if progress_callback is not None:
                progress_callback(idx, total, fname)
        return {"copied": copied, "skipped": skipped, "dry_run": True, "no_books": False}

    sftp_bin = shutil.which("sftp")
    if not sftp_bin:
        raise RuntimeError("Системный клиент OpenSSH (sftp) не найден в PATH.")

    if cancel_event is not None and cancel_event.is_set():
        raise ConversionCancelledError("Отправка по SFTP отменена.")

    target_spec = f"{clean_user}@{clean_host}" if clean_user else clean_host
    cmd = [
        sftp_bin,
        "-P", str(port_num),
        "-b", "-",
        "-o", f"ConnectTimeout={min(20, max(5, int(timeout)))}",
        "-o", "StrictHostKeyChecking=accept-new",
        "-o", "BatchMode=yes",
    ]
    if key_path and os.path.isfile(key_path):
        cmd.extend(["-i", os.path.abspath(key_path)])
    cmd.append(target_spec)

    batch_script = _build_sftp_batch_script(files, remote_dir)
    creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if sys.platform.startswith("win") else 0
    proc = subprocess.Popen(
        cmd,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        errors="replace",
        creationflags=creationflags,
    )
    assert proc.stdin is not None
    proc.stdin.write(batch_script)
    proc.stdin.close()

    deadline = time.monotonic() + max(10, int(timeout))
    while proc.poll() is None:
        if cancel_event is not None and cancel_event.is_set():
            proc.terminate()
            try:
                proc.wait(timeout=3)
            except subprocess.TimeoutExpired:
                proc.kill()
            raise ConversionCancelledError("Отправка по SFTP отменена.")
        if time.monotonic() > deadline:
            proc.terminate()
            raise TimeoutError(f"Превышен таймаут SFTP-подключения ({timeout} с).")
        time.sleep(0.1)

    stdout_txt = proc.stdout.read() if proc.stdout else ""
    stderr_txt = proc.stderr.read() if proc.stderr else ""
    if proc.returncode != 0:
        err_msg = (stderr_txt or stdout_txt).strip() or f"sftp exit code {proc.returncode}"
        raise RuntimeError(f"Ошибка SFTP ({target_spec}): {err_msg}")

    for idx, fp in enumerate(files, start=1):
        fname = os.path.basename(fp)
        copied.append(fname)
        if progress_callback is not None:
            progress_callback(idx, total, fname)

    return {"copied": copied, "skipped": skipped, "dry_run": False, "no_books": False}


# =============================================================================
# 3. KOReader Wireless Push (Calibre Wireless Device protocol + HTTP Push)
# =============================================================================

def _send_calibre_packet(sock: socket.socket, opcode: int, payload: dict) -> None:
    raw = json.dumps([int(opcode), payload], ensure_ascii=False).encode("utf-8")
    frame = f"{len(raw)}".encode("ascii") + raw
    sock.sendall(frame)


def _recv_exact(
    sock: socket.socket,
    n: int,
    cancel_event=None,
    *,
    deadline: float | None = None,
) -> bytes:
    buf = bytearray()
    eff_deadline = deadline if deadline is not None else (time.monotonic() + 30.0)
    while len(buf) < n:
        if cancel_event is not None and cancel_event.is_set():
            raise ConversionCancelledError("Передача KOReader отменена.")
        if time.monotonic() > eff_deadline:
            raise TimeoutError("Превышен таймаут ожидания данных от KOReader.")
        try:
            chunk = sock.recv(n - len(buf))
        except TimeoutError:
            if time.monotonic() > eff_deadline:
                raise TimeoutError("Превышен таймаут ожидания данных от KOReader.") from None
            continue
        if not chunk:
            raise ConnectionError("KOReader разорвал соединение.")
        buf.extend(chunk)
    return bytes(buf)


def _recv_calibre_packet(
    sock: socket.socket,
    cancel_event=None,
    max_bytes: int = 2 * 1024 * 1024,
    *,
    deadline: float | None = None,
) -> tuple[int, dict]:
    digits = bytearray()
    eff_deadline = deadline if deadline is not None else (time.monotonic() + 30.0)
    while True:
        if cancel_event is not None and cancel_event.is_set():
            raise ConversionCancelledError("Передача KOReader отменена.")
        if time.monotonic() > eff_deadline:
            raise TimeoutError("Превышен таймаут ожидания ответа от KOReader.")
        try:
            b = sock.recv(1)
        except TimeoutError:
            if time.monotonic() > eff_deadline:
                raise TimeoutError("Превышен таймаут ожидания ответа от KOReader.") from None
            continue
        if not b:
            raise ConnectionError("KOReader разорвал соединение.")
        if b.isdigit():
            digits.extend(b)
            if len(digits) > 10:
                raise ValueError("Некорректный заголовок длины пакета KOReader.")
            continue
        # Первый нецифровой байт — это '[' начала JSON-массива
        first_json_byte = b
        break

    if not digits:
        raise ValueError("Пустой заголовок длины пакета KOReader.")
    length = int(digits.decode("ascii"))
    if length <= 0 or length > max_bytes:
        raise ValueError(f"Недопустимый размер пакета KOReader: {length}")
    rest = _recv_exact(sock, length - 1, cancel_event=cancel_event, deadline=eff_deadline)
    data = json.loads((first_json_byte + rest).decode("utf-8", errors="replace"))
    if not isinstance(data, list) or len(data) < 2:
        raise ValueError("Некорректный формат ответа KOReader.")
    return int(data[0]), data[1] if isinstance(data[1], dict) else {}


def _start_koreader_udp_beacon(tcp_port: int, stop_event: threading.Event) -> list[socket.socket]:
    """Запускает фоновый UDP-ответчик на широковещательные запросы обнаружения KOReader."""
    sockets: list[socket.socket] = []
    hostname = socket.gethostname() or "FBC-GUI"
    reply_msg = f"calibre wireless device client (on {hostname});{tcp_port},{tcp_port}".encode()

    for uport in KOREADER_DISCOVERY_PORTS:
        try:
            usock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            usock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            usock.bind(("", uport))
            usock.setblocking(False)
            sockets.append(usock)
        except OSError:
            continue

    if not sockets:
        return []

    def _serve():
        while not stop_event.is_set():
            try:
                readable, _, _ = select.select(sockets, [], [], 0.25)
            except (OSError, ValueError):
                break
            for s in readable:
                try:
                    data, addr = s.recvfrom(1024)
                    if b"hello" in data.lower():
                        s.sendto(reply_msg, addr)
                except OSError:
                    continue

    th = threading.Thread(target=_serve, name="KOReaderUdpDiscovery", daemon=True)
    th.start()
    return sockets


def _sync_koreader_http_push(
    files: list[str],
    url: str,
    *,
    password: str = "",
    dry_run: bool = False,
    progress_callback=None,
    cancel_event=None,
    timeout: int = 30,
) -> dict:
    """Прямая HTTP multipart-отправка книг на HTTP-приёмник (KOReader HTTP / BooxDrop)."""
    clean_url = _validate_webdav_url(url)
    copied: list[str] = []
    total = len(files)
    ctx = _build_ssl_context()

    for idx, fp in enumerate(files, start=1):
        if cancel_event is not None and cancel_event.is_set():
            raise ConversionCancelledError("Отправка KOReader отменена.")
        fname = os.path.basename(fp)
        if not dry_run:
            if os.path.getsize(fp) > MAX_NETWORK_UPLOAD_BYTES:
                raise ValueError(
                    f"Файл '{fname}' превышает лимит сетевой отправки ({MAX_NETWORK_UPLOAD_BYTES} байт)."
                )
            with open(fp, "rb") as fh:
                payload = fh.read(MAX_NETWORK_UPLOAD_BYTES + 1)
            if len(payload) > MAX_NETWORK_UPLOAD_BYTES:
                raise ValueError(
                    f"Файл '{fname}' превышает лимит сетевой отправки ({MAX_NETWORK_UPLOAD_BYTES} байт)."
                )
            body, ctype = _build_multipart_body("file", fname, payload, _guess_mime(fp))
            headers = {
                "Content-Type": ctype,
                "Content-Length": str(len(body)),
                "User-Agent": "FBC-GUI",
            }
            if password:
                _warn_if_insecure_basic_auth(clean_url, "KOReader HTTP")
                headers["Authorization"] = _basic_auth_header("koreader", password)
            req = urllib.request.Request(clean_url, data=body, method="POST", headers=headers)
            with safe_urlopen(
                req,
                timeout=timeout,
                context=ctx,
                require_https=False,
                max_redirects=0,
                allowed_hosts=_url_allowed_hosts(clean_url),
                allow_private_ips=True,
            ) as resp:
                status = int(getattr(resp, "status", 200) or 200)
                if status >= 400:
                    raise RuntimeError(f"HTTP-приёмник вернул код {status}")
        copied.append(fname)
        if progress_callback is not None:
            progress_callback(idx, total, fname)

    return {"copied": copied, "skipped": [], "dry_run": bool(dry_run), "no_books": False, "transport": "http"}


def sync_books_to_koreader(
    source_dir: str,
    *,
    host: str = "",
    port: int = 9090,
    password: str = "",
    remote_dir: str = "",
    book_metadata_map: dict[str, dict] | None = None,
    dry_run: bool = False,
    explicit_files: list[str] | None = None,
    progress_callback=None,
    cancel_event=None,
    timeout: int = 60,
    bind_host: str = "0.0.0.0",
) -> dict:
    """Отправляет книги по Wi-Fi на KOReader (протокол Calibre Wireless Device или HTTP Push)."""
    files = collect_sync_book_files(source_dir, explicit_files=explicit_files, extensions=EBOOK_SYNC_EXTENSIONS)
    if not files:
        return {"copied": [], "skipped": [], "dry_run": bool(dry_run), "no_books": True}

    clean_host = str(host or "").strip()
    if clean_host.lower().startswith(("http://", "https://")):
        return _sync_koreader_http_push(
            files,
            clean_host,
            password=password,
            dry_run=dry_run,
            progress_callback=progress_callback,
            cancel_event=cancel_event,
            timeout=timeout,
        )

    port_num = int(port or 9090)
    if not (1 <= port_num <= 65535):
        raise ValueError(f"Некорректный порт KOReader: {port}")

    total = len(files)
    if dry_run:
        copied = [os.path.basename(fp) for fp in files]
        for idx, name in enumerate(copied, start=1):
            if progress_callback is not None:
                progress_callback(idx, total, name)
        return {"copied": copied, "skipped": [], "dry_run": True, "no_books": False, "transport": "wireless"}

    meta_map = book_metadata_map or {}
    dir_prefix = "/".join(_clean_remote_segments(remote_dir))
    stop_udp = threading.Event()
    udp_sockets: list[socket.socket] = []
    srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    client_sock = None
    copied: list[str] = []

    try:
        srv.bind((bind_host, port_num))
        actual_port = srv.getsockname()[1]
        srv.listen(1)
        srv.settimeout(0.25)

        if bind_host == "0.0.0.0":
            udp_sockets = _start_koreader_udp_beacon(actual_port, stop_udp)

        if progress_callback is not None:
            progress_callback(0, total, f"KOReader :{actual_port}")

        deadline = time.monotonic() + max(5, int(timeout))
        while client_sock is None:
            if cancel_event is not None and cancel_event.is_set():
                raise ConversionCancelledError("Ожидание KOReader отменено.")
            if time.monotonic() > deadline:
                raise TimeoutError(
                    f"KOReader не подключился за {timeout} с (порт {actual_port}). "
                    "Откройте на ридере: Инструменты → Calibre → Подключиться."
                )
            try:
                client_sock, _addr = srv.accept()
            except TimeoutError:
                continue

        client_sock.settimeout(1.0)
        challenge = uuid.uuid4().hex
        _send_calibre_packet(
            client_sock,
            _OP_GET_INITIALIZATION_INFO,
            {
                "serverProtocolVersion": 1,
                "calibre_version": [7, 0, 0],
                "passwordChallenge": challenge if password else "",
                "canAcceptLibraryInfo": True,
                "canSendMetadata": True,
                "validExtensions": ["epub", "pdf", "azw3", "mobi", "fb2", "cbz", "cbr"],
            },
        )
        packet_timeout = max(15.0, float(timeout))
        op, init_resp = _recv_calibre_packet(
            client_sock, cancel_event=cancel_event, deadline=time.monotonic() + packet_timeout
        )
        if op != _OP_OK:
            raise RuntimeError(f"KOReader отклонил инициализацию (opcode={op}).")

        if password:
            expected_hash = hashlib.sha1((password + challenge).encode("utf-8")).hexdigest()
            got_hash = str(init_resp.get("passwordHash") or "").strip().lower()
            if not hmac.compare_digest(got_hash, expected_hash.lower()):
                raise RuntimeError("Неверный пароль KOReader Wireless Connection.")

        _send_calibre_packet(client_sock, _OP_GET_DEVICE_INFORMATION, {})
        _recv_calibre_packet(
            client_sock, cancel_event=cancel_event, deadline=time.monotonic() + packet_timeout
        )

        for idx, fp in enumerate(files, start=1):
            if cancel_event is not None and cancel_event.is_set():
                raise ConversionCancelledError("Передача KOReader отменена.")
            fname = os.path.basename(fp)
            lpath = f"{dir_prefix}/{fname}" if dir_prefix else fname
            fsize = os.path.getsize(fp)
            abs_p = os.path.abspath(fp)
            src_meta = (
                meta_map.get(abs_p)
                or meta_map.get(os.path.normcase(abs_p))
                or meta_map.get(fname)
                or {}
            )
            title = str(src_meta.get("title") or os.path.splitext(fname)[0]).strip()
            author_parts = [str(src_meta.get(k) or "").strip() for k in ("first", "mid", "last")]
            author_str = str(src_meta.get("author") or " ".join(p for p in author_parts if p)).strip()
            series = str(src_meta.get("series") or "").strip()
            try:
                series_idx = float(str(src_meta.get("num") or "0").replace(",", "."))
            except ValueError:
                series_idx = 0.0

            _send_calibre_packet(
                client_sock,
                _OP_SEND_BOOK,
                {
                    "lpath": lpath,
                    "length": fsize,
                    "thisBook": idx - 1,
                    "totalBooks": total,
                    "willStreamBooks": True,
                    "willStreamBinary": True,
                    "wantsSendOkToSendbook": False,
                    "metadata": {
                        "title": title,
                        "authors": [author_str] if author_str else ["Unknown"],
                        "series": series or None,
                        "series_index": series_idx if series else None,
                        "uuid": str(uuid.uuid4()),
                    },
                },
            )
            with open(fp, "rb") as fh:
                while True:
                    if cancel_event is not None and cancel_event.is_set():
                        raise ConversionCancelledError("Передача KOReader отменена.")
                    chunk = fh.read(65536)
                    if not chunk:
                        break
                    client_sock.sendall(chunk)

            ack_op, _ = _recv_calibre_packet(
                client_sock, cancel_event=cancel_event, deadline=time.monotonic() + packet_timeout
            )
            if ack_op != _OP_OK:
                raise RuntimeError(f"KOReader не подтвердил получение '{fname}' (opcode={ack_op}).")
            copied.append(fname)
            if progress_callback is not None:
                progress_callback(idx, total, fname)

        try:
            _send_calibre_packet(client_sock, _OP_NOOP, {"ejecting": True})
        except OSError:
            pass
    finally:
        stop_udp.set()
        for us in udp_sockets:
            try:
                us.close()
            except OSError:
                pass
        if client_sock is not None:
            try:
                client_sock.close()
            except OSError:
                pass
        try:
            srv.close()
        except OSError:
            pass

    return {"copied": copied, "skipped": [], "dry_run": False, "no_books": False, "transport": "wireless"}


# =============================================================================
# Проверка соединения для WebDAV / SFTP / KOReader
# =============================================================================

def test_network_delivery_connection(mode: str, settings: dict | None = None, timeout: int = 10) -> tuple[bool, str]:
    """Проверяет соединение для WebDAV, SFTP, reMarkable или KOReader HTTP."""
    cfg = settings if isinstance(settings, dict) else {}
    norm_mode = str(mode or "").strip().lower()
    if norm_mode == "remarkable":
        from core.remarkable_driver import test_remarkable_connection

        return test_remarkable_connection(cfg, timeout=timeout)

    try:
        if norm_mode == "webdav":
            base_url = _validate_webdav_url(str(cfg.get("webdav_url") or ""))
            headers = {"User-Agent": "FBC-GUI", "Depth": "0"}
            user = str(cfg.get("webdav_username") or "")
            pwd = str(cfg.get("webdav_password") or "")
            if user or pwd:
                _warn_if_insecure_basic_auth(base_url, "WebDAV")
                headers["Authorization"] = _basic_auth_header(user, pwd)
            ctx = _build_ssl_context()
            req = urllib.request.Request(base_url + "/", method="OPTIONS", headers=headers)
            with safe_urlopen(
                req,
                timeout=timeout,
                context=ctx,
                require_https=False,
                max_redirects=0,
                allowed_hosts=_url_allowed_hosts(base_url),
                allow_private_ips=True,
            ) as resp:
                return True, f"WebDAV ({redact_url_credentials(base_url)}) — HTTP {getattr(resp, 'status', 200)}"

        if norm_mode == "sftp":
            host = _validate_sftp_host(str(cfg.get("sftp_host") or ""))
            user = _validate_sftp_user(str(cfg.get("sftp_username") or ""))
            port = int(cfg.get("sftp_port") or 22)
            key_path = str(cfg.get("sftp_key_path") or "")
            sftp_bin = shutil.which("sftp")
            if not sftp_bin:
                return False, "OpenSSH (sftp) не найден в системе."
            target_spec = f"{user}@{host}" if user else host
            cmd = [
                sftp_bin,
                "-P", str(port),
                "-b", "-",
                "-o", f"ConnectTimeout={timeout}",
                "-o", "StrictHostKeyChecking=accept-new",
                "-o", "BatchMode=yes",
            ]
            if key_path and os.path.isfile(key_path):
                cmd.extend(["-i", os.path.abspath(key_path)])
            cmd.append(target_spec)
            proc = subprocess.run(
                cmd,
                input="pwd\n",
                capture_output=True,
                text=True,
                timeout=timeout + 5,
            )
            if proc.returncode == 0:
                return True, f"SFTP {target_spec}:{port} — OK"
            return False, (proc.stderr or proc.stdout or f"sftp exit {proc.returncode}").strip()

        if norm_mode == "koreader":
            host = str(cfg.get("koreader_host") or "").strip()
            if host.lower().startswith(("http://", "https://")):
                clean = _validate_webdav_url(host)
                req = urllib.request.Request(clean, method="GET", headers={"User-Agent": "FBC-GUI"})
                with safe_urlopen(
                    req,
                    timeout=timeout,
                    context=_build_ssl_context(),
                    require_https=False,
                    max_redirects=0,
                    allowed_hosts=_url_allowed_hosts(clean),
                    allow_private_ips=True,
                ) as resp:
                    return True, f"KOReader HTTP ({redact_url_credentials(clean)}) — HTTP {getattr(resp, 'status', 200)}"
            port = int(cfg.get("koreader_port") or 9090)
            s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            try:
                s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
                s.bind(("0.0.0.0", port))
            finally:
                s.close()
            return True, f"KOReader Wireless Server — порт {port} свободен и готов к приёму"
    except Exception as e:
        return False, redact_url_credentials(str(e))

    return False, f"Неизвестный режим доставки: {mode}"
