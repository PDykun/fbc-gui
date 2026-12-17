"""Работа с системным CLI 7z/7zz/7za и декодированием JPEG XL (.jxl) для коллекций FLibrary."""

from __future__ import annotations

import io
import os
import re
import shutil
import subprocess
import sys
import threading
import time

from core.fs_utils import prepare_windows_io_path
from core.logger import get_logger

logger = get_logger("flibrary_7z")

DEFAULT_7Z_TIMEOUT_SEC = 45.0
MAX_7Z_ENTRY_BYTES = 100 * 1024 * 1024  # 100 МБ на один .fb2
MAX_JXL_IMAGE_PIXELS = 80_000_000

_JXL_CODESTREAM_MAGIC = b"\xff\x0a"
_JXL_CONTAINER_MAGIC = b"\x00\x00\x00\x0cJXL \x0d\x0a\x87\x0a"
_WINDOWS_DRIVE_RE = re.compile(r"^[A-Za-z]:")


class SevenZipNotFoundError(RuntimeError):
    """В системе не найден исполняемый файл 7zz / 7z / 7za."""


class Flibrary7zError(RuntimeError):
    """Ошибка извлечения или сборки книги из сжатой коллекции FLibrary."""


def _subprocess_creationflags() -> int:
    return getattr(subprocess, "CREATE_NO_WINDOW", 0) if sys.platform.startswith("win") else 0


def _is_executable_file(path: str) -> bool:
    if not path or not os.path.isfile(path):
        return False
    if sys.platform.startswith("win"):
        return True
    return os.access(path, os.X_OK)


def find_7z_executable(custom_path: str = "") -> str | None:
    """Ищет системный CLI 7zz / 7z / 7za (сначала пользовательский путь, затем PATH и стандартные каталоги)."""
    raw_custom = str(custom_path or "").strip()
    if raw_custom:
        expanded = os.path.abspath(os.path.expanduser(raw_custom))
        if _is_executable_file(expanded):
            return expanded
        return None

    for name in ("7zz", "7z", "7za"):
        found = shutil.which(name)
        if found and _is_executable_file(found):
            return found

    candidates: list[str] = []
    if sys.platform.startswith("win"):
        for env_key in ("ProgramFiles", "ProgramFiles(x86)", "ProgramW6432"):
            base = os.environ.get(env_key, "")
            if base:
                candidates.append(os.path.join(base, "7-Zip", "7z.exe"))
        candidates.extend(
            [
                r"C:\Program Files\7-Zip\7z.exe",
                r"C:\Program Files (x86)\7-Zip\7z.exe",
            ]
        )
    elif sys.platform == "darwin":
        candidates.extend(
            [
                "/opt/homebrew/bin/7zz",
                "/usr/local/bin/7zz",
                "/opt/homebrew/bin/7z",
                "/usr/local/bin/7z",
                "/opt/local/bin/7z",
            ]
        )
    else:
        candidates.extend(["/usr/bin/7zz", "/usr/bin/7z", "/usr/local/bin/7zz", "/usr/local/bin/7z"])

    for cand in candidates:
        if _is_executable_file(cand):
            return cand
    return None


def is_jxl_decoder_available() -> bool:
    """Проверяет доступность декодера JPEG XL (pillow-jxl-plugin)."""
    try:
        import pillow_jxl  # noqa: F401

        return True
    except ImportError:
        return False


def detect_image_format(data: bytes) -> tuple[str, str]:
    """Определяет формат и MIME-тип изображения по magic bytes."""
    if not data:
        return ("", "")
    if data.startswith(_JXL_CODESTREAM_MAGIC) or data.startswith(_JXL_CONTAINER_MAGIC):
        return ("jxl", "image/jxl")
    if data.startswith(b"\xff\xd8\xff"):
        return ("jpg", "image/jpeg")
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return ("png", "image/png")
    if data.startswith((b"GIF87a", b"GIF89a")):
        return ("gif", "image/gif")
    if len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return ("webp", "image/webp")
    if data.startswith(b"BM"):
        return ("bmp", "image/bmp")
    return ("bin", "application/octet-stream")


def decode_jxl_if_needed(data: bytes, *, jpeg_quality: int = 92) -> tuple[bytes, str]:
    """Если данные в формате JXL — декодирует в JPEG/PNG через pillow-jxl-plugin; иначе возвращает как есть."""
    if not data:
        return (b"", "")
    fmt, mime = detect_image_format(data)
    if fmt != "jxl":
        return (data, mime)

    try:
        import pillow_jxl  # noqa: F401
        from PIL import Image
    except ImportError:
        logger.warning("pillow-jxl-plugin не установлен: невозможно декодировать JXL-изображение.")
        return (b"", "")

    try:
        with Image.open(io.BytesIO(data)) as img:
            w, h = img.size
            if w <= 0 or h <= 0 or (w * h) > MAX_JXL_IMAGE_PIXELS:
                logger.warning("JXL-изображение превышает допустимый размер в пикселях: %dx%d", w, h)
                return (b"", "")
            has_alpha = img.mode in ("RGBA", "LA", "PA") or (
                img.mode == "P" and "transparency" in img.info
            )
            out = io.BytesIO()
            if has_alpha:
                img.convert("RGBA").save(out, format="PNG")
                return (out.getvalue(), "image/png")
            conv = img if img.mode in ("RGB", "L") else img.convert("RGB")
            conv.save(out, format="JPEG", quality=max(70, min(98, int(jpeg_quality))))
            return (out.getvalue(), "image/jpeg")
    except Exception as exc:
        logger.debug("Не удалось декодировать JXL-изображение: %s", exc)
        return (b"", "")


def _validate_7z_entry_name(entry_name: str) -> str:
    clean = str(entry_name or "").strip().replace("\\", "/")
    if not clean or "\x00" in clean:
        raise ValueError(f"Некорректное имя записи в 7z-архиве: {entry_name!r}")
    if clean.startswith("/") or _WINDOWS_DRIVE_RE.match(clean):
        raise ValueError(f"Запрещённый абсолютный путь записи 7z: {entry_name!r}")
    parts = [p for p in clean.split("/") if p]
    if any(p in (".", "..") for p in parts):
        raise ValueError(f"Обнаружен Path Slip в имени записи 7z: {entry_name!r}")
    return "/".join(parts)


def extract_entry_from_7z(
    archive_path: str,
    entry_name: str,
    *,
    seven_zip_path: str = "",
    max_bytes: int = MAX_7Z_ENTRY_BYTES,
    timeout_sec: float = DEFAULT_7Z_TIMEOUT_SEC,
    cancel_event=None,
) -> bytes:
    """Извлекает одну запись из .7z прямо в память через ``7z e -so`` с лимитом размера и таймаутом."""
    if cancel_event is not None and cancel_event.is_set():
        raise Flibrary7zError("Извлечение из .7z отменено.")
    if not archive_path or not os.path.isfile(prepare_windows_io_path(archive_path)):
        raise FileNotFoundError(f"Архив .7z не найден: {archive_path}")

    safe_entry = _validate_7z_entry_name(entry_name)
    exe = find_7z_executable(seven_zip_path)
    if not exe:
        raise SevenZipNotFoundError(
            "Системный архиватор 7z / 7zz не найден. Установите 7-Zip (Windows) или sevenzip (macOS) "
            "либо укажите путь к нему в настройках библиотеки."
        )

    cmd = [exe, "e", "-so", "-bd", "-y", "--", os.path.abspath(archive_path), safe_entry]
    proc = subprocess.Popen(
        cmd,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        creationflags=_subprocess_creationflags(),
    )

    out_chunks: list[bytes] = []
    err_chunks: list[bytes] = []
    out_state = {"total": 0, "overflow": False}

    def _drain_stdout() -> None:
        stream = proc.stdout
        if stream is None:
            return
        try:
            while True:
                chunk = stream.read(65536)
                if not chunk:
                    break
                out_state["total"] += len(chunk)
                if out_state["total"] > max_bytes:
                    out_state["overflow"] = True
                    try:
                        proc.kill()
                    except Exception:
                        pass
                    break
                out_chunks.append(chunk)
        except Exception:
            pass
        finally:
            try:
                stream.close()
            except Exception:
                pass

    def _drain_stderr() -> None:
        stream = proc.stderr
        if stream is None:
            return
        try:
            total_err = 0
            while True:
                chunk = stream.read(16384)
                if not chunk:
                    break
                if total_err < 65536:
                    err_chunks.append(chunk)
                    total_err += len(chunk)
        except Exception:
            pass
        finally:
            try:
                stream.close()
            except Exception:
                pass

    t_out = threading.Thread(target=_drain_stdout, daemon=True)
    t_err = threading.Thread(target=_drain_stderr, daemon=True)
    t_out.start()
    t_err.start()

    deadline = time.monotonic() + max(1.0, float(timeout_sec))
    try:
        while proc.poll() is None:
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
                raise Flibrary7zError("Извлечение из .7z отменено.")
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
                raise TimeoutError(f"Превышен таймаут извлечения из .7z ({timeout_sec:.0f} с).")
            time.sleep(0.02)
    finally:
        if proc.poll() is None:
            try:
                proc.kill()
                proc.wait(timeout=2.0)
            except Exception:
                pass
        t_out.join(timeout=2.0)
        t_err.join(timeout=2.0)

    if out_state["overflow"]:
        raise Flibrary7zError(f"Файл {safe_entry} превышает допустимый лимит размера ({max_bytes} байт).")

    if proc.returncode != 0:
        err_text = b"".join(err_chunks).decode("utf-8", errors="replace").strip()
        raise Flibrary7zError(
            f"Ошибка 7z (код {proc.returncode}) при чтении {safe_entry}: {err_text or 'нет подробностей'}"
        )

    return b"".join(out_chunks)


def list_7z_entries(
    archive_path: str,
    *,
    seven_zip_path: str = "",
    timeout_sec: float = DEFAULT_7Z_TIMEOUT_SEC,
) -> list[str]:
    """Возвращает список безопасных относительных путей файлов внутри .7z архива через ``7z l -slt``."""
    if not archive_path or not os.path.isfile(prepare_windows_io_path(archive_path)):
        return []
    exe = find_7z_executable(seven_zip_path)
    if not exe:
        return []
    cmd = [exe, "l", "-slt", "-ba", "--", os.path.abspath(archive_path)]
    try:
        proc = subprocess.run(
            cmd,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            timeout=max(1.0, float(timeout_sec)),
            creationflags=_subprocess_creationflags(),
        )
    except Exception as exc:
        logger.debug("Не удалось получить список файлов .7z (%s): %s", archive_path, exc)
        return []
    if proc.returncode != 0:
        return []
    text = proc.stdout.decode("utf-8", errors="replace")
    entries: list[str] = []
    cur_path = ""
    cur_is_dir = False
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped:
            if cur_path and not cur_is_dir:
                try:
                    entries.append(_validate_7z_entry_name(cur_path))
                except ValueError:
                    pass
            cur_path = ""
            cur_is_dir = False
            continue
        if stripped.startswith("Path = "):
            cur_path = stripped[7:].strip()
        elif stripped.startswith("Attributes = "):
            attrs = stripped[13:].strip()
            cur_is_dir = "D" in attrs.split()[0] if attrs else False
        elif stripped.startswith("Folder = +"):
            cur_is_dir = True
    if cur_path and not cur_is_dir:
        try:
            entries.append(_validate_7z_entry_name(cur_path))
        except ValueError:
            pass
    return entries
