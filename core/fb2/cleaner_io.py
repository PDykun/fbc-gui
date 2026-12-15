"""Файловые операции Чистильщика FB2: сессионный оверлей, экспорт и запись в исходник."""

import atexit
import os
import re
import shutil
import stat
import tempfile
import zipfile

from core.fb2.common import MAX_FB2_XML_BYTES, logger
from core.fb2.diagnostics import refresh_book_warnings
from core.fb2.xml_io import MAX_FB2_ARCHIVE_TOTAL_BYTES, _read_zip_entry_limited
from core.fs_utils import atomic_replace
from core.zip_security import ZipReadBudget, normalize_safe_zip_path, validate_zip_entries_count

_SESSION_CLEAN_DIR = ""


def get_session_clean_dir():
    """Возвращает (и при необходимости создаёт) сессионный временный каталог для очищенных FB2."""
    global _SESSION_CLEAN_DIR
    if _SESSION_CLEAN_DIR and os.path.isdir(_SESSION_CLEAN_DIR):
        return _SESSION_CLEAN_DIR
    path = tempfile.mkdtemp(prefix=f"fbc_clean_{os.getpid()}_")
    if os.name != "nt":
        try:
            os.chmod(path, 0o700)
        except OSError:
            pass
    _SESSION_CLEAN_DIR = path
    return _SESSION_CLEAN_DIR


def cleanup_session_cleaned_dir():
    """Удаляет сессионный каталог очищенных FB2 при завершении работы приложения."""
    global _SESSION_CLEAN_DIR
    path = _SESSION_CLEAN_DIR
    _SESSION_CLEAN_DIR = ""
    if path and os.path.isdir(path):
        shutil.rmtree(path, ignore_errors=True)


atexit.register(cleanup_session_cleaned_dir)


def write_session_cleaned_fb2(xml_bytes, item_id="book", revision=1):
    """Атомарно сохраняет очищенный FB2 в сессионный временный каталог и возвращает путь к нему."""
    if not xml_bytes:
        raise ValueError("Empty cleaned FB2 XML")
    if len(xml_bytes) > MAX_FB2_XML_BYTES:
        raise ValueError(f"Cleaned FB2 exceeds size limit ({MAX_FB2_XML_BYTES} bytes)")
    clean_dir = get_session_clean_dir()
    safe_id = re.sub(r"[^A-Za-z0-9_-]+", "_", str(item_id or "book"))[:40] or "book"
    target_path = os.path.join(clean_dir, f"{safe_id}_r{int(revision)}.fb2")
    fd, tmp_path = tempfile.mkstemp(prefix=".fbc_ovl_", suffix=".fb2", dir=clean_dir)
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(xml_bytes)
            fh.flush()
        atomic_replace(tmp_path, target_path)
    except Exception:
        if os.path.exists(tmp_path):
            try:
                os.remove(tmp_path)
            except OSError:
                pass
        raise
    return target_path


def export_cleaned_fb2(xml_bytes, dest_path):
    """Атомарно экспортирует очищенный FB2 в указанный файл на диске."""
    if not xml_bytes:
        raise ValueError("Empty FB2 XML")
    if not dest_path:
        raise ValueError("Destination path is empty")
    abs_dst = os.path.abspath(dest_path)
    parent_dir = os.path.dirname(abs_dst) or "."
    os.makedirs(parent_dir, exist_ok=True)
    fd, tmp_path = tempfile.mkstemp(prefix=".fbc_export_", suffix=".fb2", dir=parent_dir)
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(xml_bytes)
            fh.flush()
            try:
                os.fsync(fh.fileno())
            except OSError:
                pass
        atomic_replace(tmp_path, abs_dst)
    except Exception:
        if os.path.exists(tmp_path):
            try:
                os.remove(tmp_path)
            except OSError:
                pass
        raise
    return abs_dst


def save_cleaned_xml_to_source(data, xml_bytes, *, mutate=True):
    """Атомарно записывает очищенный FB2 обратно в исходный .fb2 или .zip файл."""
    src_path = data.get("path")
    if not src_path or not os.path.isfile(src_path):
        raise FileNotFoundError(f"Исходный файл не найден: {src_path}")
    low_src = src_path.lower()
    entry_low = str(data.get("archive_entry") or "").lower()
    fmt_up = str(data.get("source_format") or "").strip().upper()
    if (
        not low_src.endswith((".fb2", ".zip"))
        or low_src.endswith(".fb3.zip")
        or entry_low.endswith(".fb3")
        or fmt_up == "FB3"
    ):
        raise RuntimeError("Прямое сохранение поддерживается только для исходных файлов .fb2 и .zip.")
    if not xml_bytes:
        raise ValueError("Пустой FB2 XML")

    orig_mode = None
    if os.name != "nt":
        try:
            orig_mode = stat.S_IMODE(os.stat(src_path).st_mode)
        except OSError:
            orig_mode = 0o644

    parent_dir = os.path.dirname(os.path.abspath(src_path)) or "."
    if src_path.lower().endswith(".zip"):
        target_entry = data.get("archive_entry")
        fd, tmp_zip = tempfile.mkstemp(prefix=".fbc_clean_save_", suffix=".zip", dir=parent_dir)
        os.close(fd)
        try:
            with zipfile.ZipFile(src_path, "r") as zin:
                infos = validate_zip_entries_count(zin)
                names = [info.filename for info in infos]
                if not target_entry:
                    target_entry = next((n for n in names if n.lower().endswith(".fb2")), None)
                if not target_entry or target_entry not in names:
                    raise RuntimeError(f"В архиве {os.path.basename(src_path)} не найден исходный FB2")
                budget = ZipReadBudget(
                    max_total_bytes=MAX_FB2_ARCHIVE_TOTAL_BYTES,
                    max_entry_bytes=MAX_FB2_XML_BYTES,
                )
                with zipfile.ZipFile(tmp_zip, "w") as zout:
                    for info in infos:
                        if not normalize_safe_zip_path(info.filename):
                            continue
                        if info.filename == target_entry:
                            zout.writestr(info, xml_bytes, compress_type=zipfile.ZIP_DEFLATED)
                        else:
                            zout.writestr(info, _read_zip_entry_limited(zin, info, budget=budget))
            with zipfile.ZipFile(tmp_zip, "r") as zchk:
                bad_member = zchk.testzip()
                if bad_member is not None:
                    raise RuntimeError(f"Ошибка проверки целостности ZIP ({bad_member})")
            if orig_mode is not None:
                try:
                    os.chmod(tmp_zip, orig_mode)
                except OSError:
                    pass
            atomic_replace(tmp_zip, src_path)
        except Exception:
            if os.path.exists(tmp_zip):
                try:
                    os.remove(tmp_zip)
                except OSError:
                    pass
            raise
    else:
        fd, tmp_fb2 = tempfile.mkstemp(prefix=".fbc_clean_save_", suffix=".fb2", dir=parent_dir)
        try:
            with os.fdopen(fd, "wb") as fh:
                fh.write(xml_bytes)
                fh.flush()
                try:
                    os.fsync(fh.fileno())
                except OSError:
                    pass
            if orig_mode is not None:
                try:
                    os.chmod(tmp_fb2, orig_mode)
                except OSError:
                    pass
            atomic_replace(tmp_fb2, src_path)
        except Exception:
            if os.path.exists(tmp_fb2):
                try:
                    os.remove(tmp_fb2)
                except OSError:
                    pass
            raise

    probe = {
        "meta": dict(data.get("meta") or {}),
        "cover_bytes": data.get("cover_bytes"),
        "warnings": list(data.get("warnings") or []),
    }
    updates = {
        "warnings": refresh_book_warnings(probe, xml_bytes=xml_bytes),
        "cleaned_xml_path": "",
        "content_modified": False,
        "clean_summary": None,
    }
    if "xml" in data:
        updates["xml"] = xml_bytes
    if mutate:
        data.update(updates)
    logger.info("Очищенный FB2 сохранён в исходник: %s", data.get("display_name") or src_path)
    return updates
