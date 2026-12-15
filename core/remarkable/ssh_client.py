"""SSH/SFTP клиент, валидация и файловый обмен для reMarkable (xochitl)."""

from __future__ import annotations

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
import uuid

from core.fb2_processor import ConversionCancelledError
from core.fs_utils import atomic_replace
from core.logger import get_logger
from core.mtp import MtpCancelledError, MtpStorageInfo
from core.network_delivery import _quote_sftp_arg

logger = get_logger("remarkable_driver")

REMARKABLE_TRANSPORTS = ("usb_web", "ssh", "cloud")
REMARKABLE_BOOK_EXTENSIONS = (".pdf", ".epub")
REMARKABLE_DEFAULT_HOST = "10.11.99.1"
REMARKABLE_XOCHITL_REL_DIR = ".local/share/remarkable/xochitl"

_SAFE_HOST_RE = re.compile(r"^[A-Za-z0-9._:\[\]-]{1,253}$")
_SAFE_USER_RE = re.compile(r"^[A-Za-z0-9._-]{1,64}$")
_SAFE_UUID_RE = re.compile(r"^[A-Za-z0-9_-]{1,128}$")
_SFTP_LS_LINE_RE = re.compile(
    r"^(?P<perms>[drwxstSTl-]{10})\s+\d+\s+\S+\s+\S+\s+(?P<size>\d+)\s+\S+\s+\S+\s+\S+\s+(?P<name>.+?)\s*$"
)


def _rm_attr(name: str, default):
    """Разрешает символы через фасад core.remarkable_driver для совместимости с патчами."""
    mod = sys.modules.get("core.remarkable_driver")
    return getattr(mod, name, default) if mod is not None else default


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


def _build_xochitl_bundle(
    book_path: str,
    bundle_dir: str,
    *,
    parent_id: str = "",
    visible_name: str | None = None,
) -> tuple[str, list[str]]:
    """Создаёт нативный пакет документа reMarkable xochitl (<uuid>.pdf/.epub, .metadata, .content)."""
    doc_uuid = str(uuid.uuid4())
    fname = os.path.basename(book_path)
    stem, ext = os.path.splitext(fname)
    display_name = str(visible_name if visible_name is not None else stem).strip() or stem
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
        "visibleName": display_name,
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
    sftp_bin = _rm_attr("shutil", shutil).which("sftp")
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
    proc = _rm_attr("_run_subprocess_cancellable", _run_subprocess_cancellable)(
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
    ssh_bin = _rm_attr("shutil", shutil).which("ssh")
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
    proc = _rm_attr("_run_subprocess_cancellable", _run_subprocess_cancellable)(
        cmd,
        cancel_event=cancel_event,
        timeout=timeout,
    )
    if proc.returncode != 0:
        err_txt = (proc.stderr or proc.stdout or "").strip() or f"ssh exit code {proc.returncode}"
        raise RuntimeError(f"Ошибка SSH на reMarkable: {err_txt}")
    return proc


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

    sftp_bin = _rm_attr("shutil", shutil).which("sftp")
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
        used_names: dict[str, int] = {}
        for fp in files:
            if cancel_event is not None and cancel_event.is_set():
                raise ConversionCancelledError("Отправка на reMarkable по SSH отменена.")
            stem = os.path.splitext(os.path.basename(fp))[0] or "document"
            key = stem.casefold()
            cnt = used_names.get(key, 0) + 1
            used_names[key] = cnt
            vis_name = stem if cnt == 1 else f"{stem} ({cnt})"
            _, bundle_paths = _build_xochitl_bundle(fp, tmp_dir, parent_id=parent_id, visible_name=vis_name)
            for bp in bundle_paths:
                batch_lines.append(f"put {_quote_sftp_arg(bp)} {_quote_sftp_arg(os.path.basename(bp))}")

        cmd = [sftp_bin, *common_opts, f"{clean_user}@{clean_host}"]
        proc = _rm_attr("_run_subprocess_cancellable", _run_subprocess_cancellable)(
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
        _rm_attr("restart_remarkable_xochitl_ssh", restart_remarkable_xochitl_ssh)(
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
