import os
import re
import shutil

from core.fb2.common import _WHITESPACE_RE
from core.fb2.templates import render_filename_from_tokens
from core.fs_utils import (
    WIN_SAFE_PATH_LIMIT,
    fit_windows_path,
    prepare_windows_io_path,
    split_ebook_ext,
)

_INVALID_PATH_CHARS_RE = re.compile(r'[<>:"/\\|?*\x00-\x1f]+')
_WIN_RESERVED_NAMES = frozenset(
    {"CON", "PRN", "AUX", "NUL"}
    | {f"COM{i}" for i in range(1, 10)}
    | {f"LPT{i}" for i in range(1, 10)}
)


def _sanitize_fs_component(text, fallback="_", max_len=100):
    cleaned = _INVALID_PATH_CHARS_RE.sub(" ", str(text or "")).strip(" .")
    cleaned = _WHITESPACE_RE.sub(" ", cleaned)
    if max_len and len(cleaned) > max_len:
        cleaned = cleaned[:max_len].rstrip(" .")
    if cleaned.upper() in _WIN_RESERVED_NAMES:
        cleaned = f"{cleaned}_"
    return cleaned or fallback


def plan_organize_fb2_files(items, dest_root, pattern_mode="author_series", filename_mode="default", filename_tokens=None):
    """Строит план переименования и раскладки исходных .fb2/.zip по папкам (dry-run таблица Было -> Стало)."""
    plan = []
    claimed = set()
    seen_sources = set()
    abs_dest_root = os.path.abspath(dest_root)

    for data in (items or []):
        src_path = data.get("path")
        if not src_path or not os.path.isfile(src_path):
            continue
        norm_src = os.path.normcase(os.path.abspath(src_path))
        if norm_src in seen_sources:
            continue
        seen_sources.add(norm_src)

        meta = data.get("meta") or {}
        author_parts = [p for p in (meta.get("last"), meta.get("first")) if (p or "").strip()]
        author_dir = _sanitize_fs_component(" ".join(author_parts), fallback="Unknown Author")
        series_dir = _sanitize_fs_component(meta.get("series"), fallback="") if (meta.get("series") or "").strip() else ""

        _, ext = split_ebook_ext(os.path.basename(src_path))
        ext = ext or ".fb2"

        if filename_mode == "custom" and filename_tokens:
            stem = render_filename_from_tokens(filename_tokens, meta, "fb2")
        else:
            title = (meta.get("title") or os.path.splitext(os.path.basename(src_path))[0]).strip()
            num = (meta.get("num") or "").strip()
            prefix = f"{int(num):02d} - " if (series_dir and num.isdigit()) else ""
            stem = f"{prefix}{title}"
        stem = _sanitize_fs_component(stem, fallback="book")

        sub_parts = []
        if pattern_mode == "author_series":
            sub_parts.append(author_dir)
            if series_dir:
                sub_parts.append(series_dir)
        elif pattern_mode == "author":
            sub_parts.append(author_dir)

        sub_parts, stem, _ = fit_windows_path(abs_dest_root, sub_parts, stem, ext, max_path=WIN_SAFE_PATH_LIMIT)

        target_dir = os.path.join(dest_root, *sub_parts) if sub_parts else dest_root
        abs_target_dir = os.path.abspath(target_dir)
        dst_path = os.path.join(target_dir, f"{stem}{ext}")
        norm_dst = os.path.normcase(os.path.abspath(dst_path))
        suffix_n = 2
        while norm_dst in claimed:
            suffix = f" ({suffix_n})"
            _, cand_stem, _ = fit_windows_path(
                abs_target_dir, (), stem, f"{suffix}{ext}", max_path=WIN_SAFE_PATH_LIMIT
            )
            dst_path = os.path.join(target_dir, f"{cand_stem}{suffix}{ext}")
            norm_dst = os.path.normcase(os.path.abspath(dst_path))
            suffix_n += 1
        claimed.add(norm_dst)

        plan.append({
            "item_id": data.get("item_id", ""),
            "src_path": os.path.abspath(src_path),
            "dst_path": os.path.abspath(dst_path),
            "dest_root": abs_dest_root,
            "display_name": data.get("display_name") or os.path.basename(src_path),
        })
    return plan


def execute_organize_fb2_plan(plan, copy_mode=True, dest_root=None, progress_callback=None, cancel_event=None):
    """Выполняет план копирования или перемещения исходных FB2/ZIP, возвращая (count, errors, path_map)."""
    succeeded = 0
    errors = []
    path_map = {}
    entries = list(plan or [])
    total = len(entries)
    for idx, entry in enumerate(entries, start=1):
        if cancel_event is not None and cancel_event.is_set():
            break
        src = entry["src_path"]
        dst = entry["dst_path"]
        label = entry.get("display_name") or os.path.basename(src)
        if progress_callback is not None:
            progress_callback(idx, total, label)
        try:
            root_guard = dest_root or entry.get("dest_root")
            if root_guard:
                abs_root = os.path.abspath(root_guard)
                abs_dst = os.path.abspath(dst)
                if os.path.commonpath([abs_root, abs_dst]) != abs_root:
                    raise ValueError(f"Destination path escapes target root: {dst}")
            if os.path.normcase(os.path.abspath(src)) == os.path.normcase(os.path.abspath(dst)):
                succeeded += 1
                path_map[src] = dst
                continue
            io_src = prepare_windows_io_path(src)
            io_dir = prepare_windows_io_path(os.path.dirname(dst))
            io_dst = prepare_windows_io_path(dst)
            os.makedirs(io_dir, exist_ok=True)
            final_dst = dst
            if os.path.exists(io_dst):
                dir_dst = os.path.dirname(final_dst)
                stem_dst, ext = split_ebook_ext(os.path.basename(final_dst))
                n = 2
                while True:
                    suffix = f" ({n})"
                    _, cand_stem, _ = fit_windows_path(
                        dir_dst, (), stem_dst, f"{suffix}{ext}", max_path=WIN_SAFE_PATH_LIMIT
                    )
                    cand_dst = os.path.join(dir_dst, f"{cand_stem}{suffix}{ext}")
                    io_cand = prepare_windows_io_path(cand_dst)
                    if not os.path.exists(io_cand):
                        final_dst = cand_dst
                        io_dst = io_cand
                        break
                    n += 1
            if copy_mode:
                shutil.copy2(io_src, io_dst)
            else:
                shutil.move(io_src, io_dst)
            succeeded += 1
            path_map[src] = final_dst
        except Exception as e:
            errors.append((label, str(e)))
    return succeeded, errors, path_map
