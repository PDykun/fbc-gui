"""Встроенная доставка книг на ридеры (MTP, смонтированные USB-тома и облачные папки Kobo).

Модуль не использует сторонние утилиты и работает полностью средствами Python:
- MTP (Kindle Scribe / Paperwhite 12 / Colorsoft, Android/BOOX MTP): напрямую через ``core.mtp_browser``;
- Смонтированные USB-ридеры (классические Kindle USB, Kobo, PocketBook, ONYX BOOX) и облачные папки Kobo:
  прямое копирование файлов с пропуском уже актуальных книг и переносом служебных ``.apnx``.
"""

from __future__ import annotations

import os
import shutil
import sys
import threading
import unicodedata

from core.fs_utils import (
    WIN_SAFE_PATH_LIMIT,
    fit_windows_path,
    prepare_windows_io_path,
    split_ebook_ext,
)
from core.logger import get_logger

logger = get_logger("device_sync")

EBOOK_SYNC_EXTENSIONS = (".epub", ".azw3", ".kfx", ".azw8", ".pdf", ".mobi")
BOOK_SIDECAR_EXTENSIONS = (".apnx",)
KINDLE_FORMATS = ("kfx", "azw3", "pdf")
FOLDER_READER_FORMATS = ("epub2", "epub3", "kepub", "kepub3", "azw3", "kfx", "azw8", "pdf")

# Общий мьютекс для исключения одновременного захвата MTP-устройства
DEVICE_SYNC_EXEC_LOCK = threading.Lock()


class DevicePermissionError(PermissionError):
    """Ошибка доступа ОС (macOS TCC / ACL) при чтении или записи папки книг/ридера."""


def check_directory_access(dir_path):
    """Универсально проверяет, существует ли папка и доступна ли она на чтение (macOS TCC / ACL / права ОС)."""
    if not dir_path:
        return {"exists": False, "readable": False, "protected": False, "error": "empty_path"}
    ap = os.path.abspath(str(dir_path))
    if not os.path.isdir(ap):
        return {"exists": False, "readable": False, "protected": False, "error": "not_found"}
    try:
        with os.scandir(ap) as it:
            next(it, None)
        return {"exists": True, "readable": True, "protected": False, "error": ""}
    except PermissionError as e:
        return {"exists": True, "readable": False, "protected": True, "error": str(e)}
    except OSError as e:
        return {"exists": True, "readable": False, "protected": False, "error": str(e)}


def check_sync_format_compatibility(mode, output_format, device_profile="custom"):
    """Проверяет совместимость выбранного формата конвертации с режимом доставки на ридер."""
    norm_mode = str(mode or "mtp").strip().lower()
    if norm_mode not in ("mtp", "usb", "folder"):
        norm_mode = "mtp"
    norm_fmt = str(output_format or "").strip().lower()
    norm_prof = str(device_profile or "custom").strip().lower()

    if norm_mode in ("mtp", "usb"):
        if norm_prof.startswith("kindle") or norm_prof == "custom":
            supported = KINDLE_FORMATS
            recommended = "kfx" if norm_mode == "mtp" else "azw3"
        else:
            supported = FOLDER_READER_FORMATS
            recommended = "kepub" if norm_prof == "kobo" else ("pdf" if norm_prof == "remarkable" else "epub3")
    else:
        supported = FOLDER_READER_FORMATS
        if norm_prof == "kobo":
            recommended = "kepub"
        elif norm_prof == "remarkable":
            recommended = "pdf"
        else:
            recommended = "epub3"

    return {
        "compatible": norm_fmt in supported,
        "recommended": recommended,
        "supported": supported,
        "mode": norm_mode,
        "format": norm_fmt,
    }


def collect_sync_book_files(source_dir, explicit_files=None, extensions=EBOOK_SYNC_EXTENSIONS):
    """Собирает список файлов книг для отправки (без os.walk по TCC-папкам, если заданы explicit_files)."""
    exts = tuple(str(e).lower() for e in (extensions or EBOOK_SYNC_EXTENSIONS))
    candidates: list[str] = []
    seen: set[str] = set()

    def _add(fp: str) -> None:
        if not fp or not os.path.isfile(fp):
            return
        fname = os.path.basename(fp)
        if fname.startswith(".") or not fname.lower().endswith(exts):
            return
        ap = os.path.abspath(fp)
        key = os.path.normcase(ap)
        if key not in seen:
            seen.add(key)
            candidates.append(ap)

    for fp in (explicit_files or []):
        _add(fp)
    if candidates:
        return candidates

    if not source_dir or not os.path.isdir(source_dir):
        return []
    src_root = os.path.abspath(source_dir)
    access = check_directory_access(src_root)
    if access["protected"]:
        raise DevicePermissionError(access["error"] or src_root)

    perm_error = None

    def _on_walk_err(err):
        nonlocal perm_error
        if isinstance(err, PermissionError):
            perm_error = err

    for root, dirs, files in os.walk(src_root, onerror=_on_walk_err):
        dirs[:] = sorted(d for d in dirs if not d.startswith("."))
        for fname in sorted(files):
            _add(os.path.join(root, fname))

    if not candidates and perm_error is not None:
        raise DevicePermissionError(str(perm_error)) from perm_error
    return candidates


def _companion_sidecar_paths(book_path: str) -> list[str]:
    stem, _ = os.path.splitext(book_path)
    out = []
    for ext in BOOK_SIDECAR_EXTENSIONS:
        cand = stem + ext
        if os.path.isfile(cand):
            out.append(cand)
    return out


def sync_folder_to_mounted_device(
    source_dir,
    target_dir,
    dry_run=False,
    explicit_files=None,
    progress_callback=None,
    cancel_event=None,
):
    """Копирует сконвертированные книги (и соседние .apnx) в смонтированную папку ридера."""
    if not target_dir or not os.path.isdir(target_dir):
        raise FileNotFoundError(f"Папка ридера не найдена: {target_dir}")
    tgt_access = check_directory_access(target_dir)
    if tgt_access["protected"]:
        raise DevicePermissionError(os.path.abspath(target_dir))

    candidate_files = collect_sync_book_files(source_dir, explicit_files=explicit_files)
    if not candidate_files and not explicit_files and (not source_dir or not os.path.isdir(source_dir)):
        raise FileNotFoundError(f"Папка с книгами не найдена: {source_dir}")

    copied: list[str] = []
    skipped: list[str] = []
    used_dst_names: set[str] = set()
    abs_target_dir = os.path.abspath(target_dir)
    total = len(candidate_files)
    for idx, src_fp in enumerate(candidate_files, start=1):
        if cancel_event is not None and cancel_event.is_set():
            from core.fb2_processor import ConversionCancelledError
            raise ConversionCancelledError("Отправка на ридер отменена.")
        orig_fname = os.path.basename(src_fp)
        stem, ext = split_ebook_ext(orig_fname)
        _, fitted_stem, _ = fit_windows_path(abs_target_dir, (), stem, ext, max_path=WIN_SAFE_PATH_LIMIT)
        dst_stem = fitted_stem
        fname = f"{dst_stem}{ext}"
        if os.path.normcase(fname) in used_dst_names:
            suffix_n = 2
            while True:
                suffix = f" ({suffix_n})"
                _, cand_stem, _ = fit_windows_path(
                    abs_target_dir, (), fitted_stem, f"{suffix}{ext}", max_path=WIN_SAFE_PATH_LIMIT
                )
                cand_name = f"{cand_stem}{suffix}{ext}"
                if os.path.normcase(cand_name) not in used_dst_names:
                    dst_stem = f"{cand_stem}{suffix}"
                    fname = cand_name
                    break
                suffix_n += 1
        used_dst_names.add(os.path.normcase(fname))
        dst_fp = os.path.join(target_dir, fname)
        io_src = prepare_windows_io_path(src_fp)
        io_dst = prepare_windows_io_path(dst_fp)
        if os.path.isfile(io_dst):
            try:
                if (
                    os.path.getsize(io_dst) == os.path.getsize(io_src)
                    and os.path.getmtime(io_dst) >= os.path.getmtime(io_src)
                ):
                    skipped.append(fname)
                    if progress_callback is not None:
                        progress_callback(idx, total, fname)
                    continue
            except OSError:
                pass
        if not dry_run:
            try:
                shutil.copy2(io_src, io_dst)
                for sc_src in _companion_sidecar_paths(src_fp):
                    sc_ext = os.path.splitext(sc_src)[1]
                    sc_dst = os.path.join(target_dir, f"{dst_stem}{sc_ext}")
                    shutil.copy2(
                        prepare_windows_io_path(sc_src),
                        prepare_windows_io_path(sc_dst),
                    )
            except PermissionError as e:
                raise DevicePermissionError(os.path.abspath(src_fp)) from e
        copied.append(fname)
        if progress_callback is not None:
            progress_callback(idx, total, fname)
    return {"copied": copied, "skipped": skipped, "dry_run": bool(dry_run)}


def sync_books_to_mtp_device(
    source_dir,
    target_dir="documents/books",
    dry_run=False,
    explicit_files=None,
    device_id=None,
    progress_callback=None,
    cancel_event=None,
    session_factory=None,
):
    """Отправляет книги (и соседние .apnx) напрямую на MTP-ридер через встроенный MtpSession."""
    from core.mtp_browser import MtpCancelledError, MtpSession, normalize_mtp_path

    candidate_files = collect_sync_book_files(source_dir, explicit_files=explicit_files)
    if not candidate_files:
        return {"copied": [], "skipped": [], "dry_run": bool(dry_run), "no_books": True}

    norm_target = normalize_mtp_path(target_dir) or "documents/books"
    factory = session_factory or (lambda: MtpSession(device_id=device_id))

    copied: list[str] = []
    skipped: list[str] = []
    total = len(candidate_files)

    with factory() as mtp:
        if cancel_event is not None and cancel_event.is_set():
            raise MtpCancelledError("Отправка на MTP-ридер отменена.")

        existing_by_key: dict[str, object] = {}
        target_entry = mtp.find_entry_by_path(norm_target, cancel_event=cancel_event)
        if target_entry is not None and target_entry.is_dir:
            for entry in mtp.list_entries(
                norm_target,
                recursive=False,
                extensions=None,
                include_dirs=False,
                cancel_event=cancel_event,
            ):
                key = unicodedata.normalize("NFC", entry.name).lower()
                existing_by_key[key] = entry
        elif not dry_run:
            mtp.ensure_folder_path(norm_target, cancel_event=cancel_event)

        for idx, src_fp in enumerate(candidate_files, start=1):
            if cancel_event is not None and cancel_event.is_set():
                raise MtpCancelledError("Отправка на MTP-ридер отменена.")
            fname = os.path.basename(src_fp)
            nfc_key = unicodedata.normalize("NFC", fname).lower()
            try:
                src_size = os.path.getsize(src_fp)
            except OSError:
                src_size = -1

            existing = existing_by_key.get(nfc_key)
            if existing is not None and src_size >= 0 and int(getattr(existing, "size", -1)) == src_size:
                skipped.append(fname)
                if progress_callback is not None:
                    progress_callback(idx, total, fname)
                continue

            if not dry_run:
                mtp.upload_file(
                    src_fp,
                    target_folder_path=norm_target,
                    filename=fname,
                    overwrite=True,
                    cancel_event=cancel_event,
                )
                for sc_src in _companion_sidecar_paths(src_fp):
                    sc_name = os.path.basename(sc_src)
                    mtp.upload_file(
                        sc_src,
                        target_folder_path=norm_target,
                        filename=sc_name,
                        overwrite=True,
                        cancel_event=cancel_event,
                    )
            copied.append(fname)
            if progress_callback is not None:
                progress_callback(idx, total, fname)

    return {"copied": copied, "skipped": skipped, "dry_run": bool(dry_run), "no_books": False}


def resolve_usb_reader_target(target_dir="", platform_name=None, volumes_roots=None, home_dir=None):
    """Находит папку назначения на смонтированном USB-ридере (для режима USB / старых Kindle)."""
    raw = str(target_dir or "").strip()
    if raw and os.path.isdir(raw):
        return os.path.abspath(raw)

    mounted = detect_mounted_readers(
        platform_name=platform_name,
        volumes_roots=volumes_roots,
        home_dir=home_dir,
    )
    usb_readers = [d for d in mounted if d.get("kind") != "kobo_cloud"]
    if not usb_readers:
        raise FileNotFoundError("Подключённый USB-ридер (том) не найден.")

    # Предпочитаем Kindle, если подключено несколько томов
    chosen = next((d for d in usb_readers if d.get("kind") == "kindle"), usb_readers[0])
    base_path = os.path.abspath(chosen["path"])
    if raw:
        rel = raw.replace("\\", "/").strip("/")
        # Если путь начинается с имени базовой папки (например documents/books при base_path=.../documents)
        base_name = os.path.basename(base_path).lower()
        parts = [p for p in rel.split("/") if p and p not in (".", "..")]
        if parts and parts[0].lower() == base_name:
            parts = parts[1:]
        if parts:
            sub = os.path.join(base_path, *parts)
            os.makedirs(sub, exist_ok=True)
            return sub
    return base_path


def _classify_mounted_volume(vol_path, vol_name):
    """Определяет тип смонтированного USB-ридера по имени тома и служебным папкам."""
    low = str(vol_name or "").lower()
    if os.path.isdir(os.path.join(vol_path, ".kobo")) or "kobo" in low:
        books_dir = os.path.join(vol_path, "Books")
        return {
            "name": f"Kobo ({vol_name})",
            "kind": "kobo",
            "path": books_dir if os.path.isdir(books_dir) else vol_path,
            "recommended_format": "kepub3",
        }
    if "kindle" in low or (
        os.path.isdir(os.path.join(vol_path, "documents"))
        and os.path.isdir(os.path.join(vol_path, "system"))
    ):
        docs_dir = os.path.join(vol_path, "documents")
        return {
            "name": f"Kindle ({vol_name})",
            "kind": "kindle",
            "path": docs_dir if os.path.isdir(docs_dir) else vol_path,
            "recommended_format": "azw3",
        }
    if "pocketbook" in low or (
        os.path.isdir(os.path.join(vol_path, "system", "config"))
        and os.path.isdir(os.path.join(vol_path, "books"))
    ):
        pb_books = os.path.join(vol_path, "books")
        return {
            "name": f"PocketBook ({vol_name})",
            "kind": "pocketbook",
            "path": pb_books if os.path.isdir(pb_books) else vol_path,
            "recommended_format": "epub3",
        }
    if "boox" in low or "onyx" in low:
        boox_books = os.path.join(vol_path, "Books")
        return {
            "name": f"ONYX BOOX ({vol_name})",
            "kind": "onyx_boox",
            "path": boox_books if os.path.isdir(boox_books) else vol_path,
            "recommended_format": "epub3",
        }
    return None


def detect_mounted_readers(platform_name=None, volumes_roots=None, home_dir=None):
    """Ищет подключённые по USB ридеры (Kobo, Kindle, PocketBook, BOOX) и облачные папки Kobo (Dropbox/Google Drive)."""
    plat = (platform_name or sys.platform).lower()
    home = os.path.abspath(home_dir or os.path.expanduser("~"))
    found = []
    seen_paths = set()

    def _add(entry):
        if not entry:
            return
        norm = os.path.normcase(os.path.abspath(entry["path"]))
        if norm not in seen_paths:
            seen_paths.add(norm)
            found.append(entry)

    if volumes_roots is not None:
        roots = list(volumes_roots)
    elif plat == "darwin":
        roots = ["/Volumes"]
    elif plat.startswith("win"):
        roots = [f"{chr(c)}:\\" for c in range(ord("D"), ord("Z") + 1) if os.path.isdir(f"{chr(c)}:\\")]
    else:
        user = os.path.basename(home)
        roots = [p for p in (f"/media/{user}", f"/run/media/{user}", "/media", "/mnt") if os.path.isdir(p)]

    for root in roots:
        if not root or not os.path.isdir(root):
            continue
        if plat.startswith("win") and len(root) <= 3 and root.endswith("\\"):
            _add(_classify_mounted_volume(root, root.rstrip("\\")))
            continue
        try:
            entries = sorted(os.listdir(root))
        except OSError:
            continue
        for name in entries:
            if name.startswith(".") or name in ("Macintosh HD", "Recovery", "Preboot", "VM"):
                continue
            vol_path = os.path.join(root, name)
            if not os.path.isdir(vol_path):
                continue
            _add(_classify_mounted_volume(vol_path, name))

    cloud_candidates = [
        ("Kobo Cloud (Dropbox)", os.path.join(home, "Dropbox", "Apps", "Rakuten Kobo")),
        ("Kobo Cloud (Dropbox)", os.path.join(home, "Library", "CloudStorage", "Dropbox", "Apps", "Rakuten Kobo")),
        ("Kobo Cloud (Google Drive)", os.path.join(home, "Google Drive", "Rakuten Kobo")),
        ("Kobo Cloud (Google Drive)", os.path.join(home, "Google Drive", "My Drive", "Rakuten Kobo")),
    ]
    cloud_storage_dir = os.path.join(home, "Library", "CloudStorage")
    if os.path.isdir(cloud_storage_dir):
        try:
            for item in sorted(os.listdir(cloud_storage_dir)):
                if item.startswith("GoogleDrive-"):
                    cloud_candidates.append(
                        ("Kobo Cloud (Google Drive)", os.path.join(cloud_storage_dir, item, "My Drive", "Rakuten Kobo"))
                    )
        except OSError:
            pass

    for label, cpath in cloud_candidates:
        if os.path.isdir(cpath):
            _add({
                "name": label,
                "kind": "kobo_cloud",
                "path": cpath,
                "recommended_format": "kepub3",
            })

    return found
