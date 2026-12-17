"""Миксин синхронизации и сверки локальных копий для OnlineLibraryCatalogIndex."""

from __future__ import annotations

import json
import os
import time
from collections.abc import Sequence

from core.online_libraries.models import (
    DEFAULT_FORMAT_PRIORITY,
    DEFAULT_PATH_TEMPLATE,
    FILENAME_MODE_ORIGINAL,
    FILENAME_MODE_SETTINGS,
    LibrarySourceConfig,
    expand_equivalent_formats,
    sanitize_source_id,
)
from core.online_libraries.path_templates import (
    _parse_extra_dict,
    build_book_target_path,
    get_book_original_filename,
)


def _pick_primary_local_copy(
    local_files: dict[str, dict],
    preferred_formats: Sequence[str] | None = None,
) -> tuple[str, dict] | None:
    if not local_files:
        return None
    if preferred_formats:
        for raw_fmt in preferred_formats:
            for eq in expand_equivalent_formats(raw_fmt):
                if eq in local_files:
                    return eq, local_files[eq]
    for fmt in DEFAULT_FORMAT_PRIORITY:
        if fmt in local_files:
            return fmt, local_files[fmt]
    first_fmt = next(iter(local_files))
    return first_fmt, local_files[first_fmt]


class CatalogLocalSyncMixin:
    """Операции учёта, проверки и реконсиляции скачанных локальных файлов каталога."""

    def mark_downloaded(
        self,
        source_id: str,
        remote_id: str,
        local_path: str,
        local_format: str,
        *,
        local_size: int | None = None,
        local_mtime_ns: int | None = None,
        available_formats: Sequence[str] | None = None,
    ) -> bool:
        sid = sanitize_source_id(source_id)
        rid = str(remote_id or "").strip()
        abs_path = os.path.abspath(local_path)
        norm_fmt = str(local_format or "").strip().lower().lstrip(".")
        size_val = local_size
        mtime_val = local_mtime_ns
        if (size_val is None or mtime_val is None) and os.path.isfile(abs_path):
            try:
                st = os.stat(abs_path)
                if size_val is None:
                    size_val = st.st_size
                if mtime_val is None:
                    mtime_val = st.st_mtime_ns
            except OSError:
                pass
        clean_size = max(0, int(size_val or 0))
        clean_mtime = max(0, int(mtime_val or 0))
        now_ts = time.time()
        with self._connect() as conn:
            row = conn.execute(
                "SELECT local_path, local_format, local_size, local_mtime_ns, downloaded_at, "
                "extra_json, available_formats_json "
                "FROM remote_books WHERE source_id = ? AND remote_id = ?",
                (sid, rid),
            ).fetchone()
            if row is None:
                return False
            extra = _parse_extra_dict(row["extra_json"])
            local_files = extra.get("local_files")
            if not isinstance(local_files, dict):
                local_files = {}
            else:
                local_files = dict(local_files)
            prev_lp = str(row["local_path"] or "").strip()
            prev_lf = str(row["local_format"] or "").strip().lower().lstrip(".")
            if prev_lp and prev_lf and prev_lf not in local_files:
                local_files[prev_lf] = {
                    "path": prev_lp,
                    "size": max(0, int(row["local_size"] or 0)),
                    "mtime_ns": max(0, int(row["local_mtime_ns"] or 0)),
                    "downloaded_at": max(0.0, float(row["downloaded_at"] or 0.0)),
                }
            if norm_fmt:
                local_files[norm_fmt] = {
                    "path": abs_path,
                    "size": clean_size,
                    "mtime_ns": clean_mtime,
                    "downloaded_at": now_ts,
                }
            extra["local_files"] = local_files
            new_extra_json = json.dumps(extra, ensure_ascii=False)

            avail_json = row["available_formats_json"] or "[]"
            if available_formats:
                try:
                    existing_avail = json.loads(avail_json)
                    if not isinstance(existing_avail, list):
                        existing_avail = []
                except (ValueError, TypeError):
                    existing_avail = []
                merged_avail = list(
                    dict.fromkeys(
                        str(f or "").strip().lower().lstrip(".")
                        for f in (*existing_avail, *available_formats)
                        if str(f or "").strip()
                    )
                )
                avail_json = json.dumps(merged_avail, ensure_ascii=False)

            cur = conn.execute(
                """
                UPDATE remote_books
                SET local_path = ?, local_format = ?, local_size = ?, local_mtime_ns = ?,
                    downloaded_at = ?, extra_json = ?, available_formats_json = ?
                WHERE source_id = ? AND remote_id = ?
                """,
                (
                    abs_path,
                    norm_fmt,
                    clean_size,
                    clean_mtime,
                    now_ts,
                    new_extra_json,
                    avail_json,
                    sid,
                    rid,
                ),
            )
            conn.commit()
            return cur.rowcount > 0

    def clear_local_copy(self, source_id: str, remote_id: str) -> bool:
        sid = sanitize_source_id(source_id)
        rid = str(remote_id or "").strip()
        with self._connect() as conn:
            row = conn.execute(
                "SELECT extra_json FROM remote_books WHERE source_id = ? AND remote_id = ?",
                (sid, rid),
            ).fetchone()
            if row is None:
                return False
            extra = _parse_extra_dict(row["extra_json"])
            extra.pop("local_files", None)
            new_extra_json = json.dumps(extra, ensure_ascii=False)
            cur = conn.execute(
                """
                UPDATE remote_books
                SET local_path = '', local_format = '', local_size = 0, local_mtime_ns = 0,
                    downloaded_at = 0.0, extra_json = ?
                WHERE source_id = ? AND remote_id = ?
                """,
                (new_extra_json, sid, rid),
            )
            conn.commit()
            return cur.rowcount > 0

    def verify_local_files(self, source_id: str) -> dict[str, int]:
        """Проверяет фактическое наличие скачанных файлов на диске и сбрасывает устаревшие пути."""
        sid = sanitize_source_id(source_id)
        present = 0
        cleared = 0
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT id, local_path, local_format, local_size, local_mtime_ns, downloaded_at, extra_json "
                'FROM remote_books WHERE source_id = ? AND (local_path != \'\' OR extra_json LIKE \'%"local_files"%\')',
                (sid,),
            ).fetchall()
            updates: list[tuple[str, str, int, int, float, str, int]] = []
            for r in rows:
                extra = _parse_extra_dict(r["extra_json"])
                raw_lf = extra.get("local_files")
                had_lf = isinstance(raw_lf, dict) and bool(raw_lf)
                alive_lf: dict[str, dict] = {}
                changed = False
                if isinstance(raw_lf, dict):
                    for k, v in raw_lf.items():
                        fmt_k = str(k or "").strip().lower().lstrip(".")
                        p = str(v.get("path") if isinstance(v, dict) else (v if isinstance(v, str) else "")).strip()
                        if fmt_k and p and os.path.isfile(p):
                            alive_lf[fmt_k] = (
                                dict(v)
                                if isinstance(v, dict)
                                else {"path": p, "size": 0, "mtime_ns": 0, "downloaded_at": 0.0}
                            )
                        else:
                            changed = True
                lp = str(r["local_path"] or "").strip()
                lf = str(r["local_format"] or "").strip().lower().lstrip(".")
                lp_alive = bool(lp and os.path.isfile(lp))
                if lp_alive:
                    if lf and lf not in alive_lf:
                        alive_lf[lf] = {
                            "path": lp,
                            "size": max(0, int(r["local_size"] or 0)),
                            "mtime_ns": max(0, int(r["local_mtime_ns"] or 0)),
                            "downloaded_at": max(0.0, float(r["downloaded_at"] or 0.0)),
                        }
                    present += 1
                    if changed:
                        extra["local_files"] = alive_lf
                        updates.append(
                            (
                                lp,
                                lf,
                                int(r["local_size"] or 0),
                                int(r["local_mtime_ns"] or 0),
                                float(r["downloaded_at"] or 0.0),
                                json.dumps(extra, ensure_ascii=False),
                                int(r["id"]),
                            )
                        )
                elif alive_lf:
                    picked = _pick_primary_local_copy(alive_lf)
                    assert picked is not None
                    new_fmt, new_info = picked
                    extra["local_files"] = alive_lf
                    present += 1
                    updates.append(
                        (
                            str(new_info.get("path") or ""),
                            new_fmt,
                            max(0, int(new_info.get("size") or 0)),
                            max(0, int(new_info.get("mtime_ns") or 0)),
                            max(0.0, float(new_info.get("downloaded_at") or 0.0)),
                            json.dumps(extra, ensure_ascii=False),
                            int(r["id"]),
                        )
                    )
                else:
                    if lp or had_lf:
                        extra.pop("local_files", None)
                        cleared += 1
                        updates.append(
                            ("", "", 0, 0, 0.0, json.dumps(extra, ensure_ascii=False), int(r["id"]))
                        )
            if updates:
                conn.executemany(
                    "UPDATE remote_books SET local_path = ?, local_format = ?, local_size = ?, "
                    "local_mtime_ns = ?, downloaded_at = ?, extra_json = ? WHERE id = ?",
                    updates,
                )
                conn.commit()
        return {"present": present, "cleared": cleared}

    def find_owner_remote_id_by_path(self, source_id: str, abs_path: str) -> str:
        """Возвращает remote_id книги, которой уже принадлежит указанный локальный файл, или ''."""
        raw_path = str(abs_path or "").strip()
        if not raw_path:
            return ""
        target_norm = os.path.normcase(os.path.abspath(raw_path))
        sid = sanitize_source_id(source_id)
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT remote_id, local_path, extra_json FROM remote_books "
                'WHERE source_id = ? AND (local_path != \'\' OR extra_json LIKE \'%"local_files"%\')',
                (sid,),
            ).fetchall()
            for r in rows:
                lp = str(r["local_path"] or "").strip()
                if lp and os.path.normcase(os.path.abspath(lp)) == target_norm:
                    return str(r["remote_id"] or "")
                extra = _parse_extra_dict(r["extra_json"])
                raw_lf = extra.get("local_files")
                if isinstance(raw_lf, dict):
                    for entry in raw_lf.values():
                        p = str(
                            entry.get("path") if isinstance(entry, dict) else (entry if isinstance(entry, str) else "")
                        ).strip()
                        if p and os.path.normcase(os.path.abspath(p)) == target_norm:
                            return str(r["remote_id"] or "")
        return ""

    def reconcile_existing_files(
        self,
        source: LibrarySourceConfig,
        storage_root: str,
        *,
        filename_tokens: Sequence[dict] | None = None,
        app_filename_mode: str = "",
    ) -> int:
        """Привязывает к каталогу уже существующие в целевой папке непустые файлы книг (все форматы)."""
        root = os.path.abspath(str(storage_root or "").strip())
        if not root or not os.path.isdir(root):
            return 0
        sid = sanitize_source_id(source.source_id)
        path_template = source.path_template or DEFAULT_PATH_TEMPLATE
        filename_mode = source.filename_mode
        app_fn_mode = str(app_filename_mode or "").strip().lower()
        uses_original = filename_mode == FILENAME_MODE_ORIGINAL or (
            filename_mode == FILENAME_MODE_SETTINGS and app_fn_mode == "keep"
        )
        pref_formats = tuple(source.format_priority or DEFAULT_FORMAT_PRIORITY)
        now_ts = time.time()
        updates: list[tuple[str, str, int, int, float, str, int]] = []

        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT * FROM remote_books
                WHERE source_id = ? AND is_drm_only = 0
                """,
                (sid,),
            ).fetchall()
            for r in rows:
                book = self._row_to_remote_book(r)
                extra = _parse_extra_dict(r["extra_json"])
                raw_lf = extra.get("local_files")
                local_files: dict[str, dict] = dict(raw_lf) if isinstance(raw_lf, dict) else {}
                if book.local_path and book.local_format and book.local_format not in local_files:
                    if os.path.isfile(book.local_path):
                        local_files[book.local_format] = {
                            "path": book.local_path,
                            "size": book.local_size,
                            "mtime_ns": book.local_mtime_ns,
                            "downloaded_at": book.downloaded_at,
                        }

                candidates: list[str] = []
                seen: set[str] = set()
                for raw_fmt in (*pref_formats, *(book.available_formats or ()), "fb2.zip", "fb2", "fb3", "epub"):
                    nf = str(raw_fmt or "").strip().lower().lstrip(".")
                    if not nf:
                        continue
                    for item in expand_equivalent_formats(nf):
                        if item not in seen:
                            seen.add(item)
                            candidates.append(item)

                found_new = False
                for cand_fmt in candidates:
                    if cand_fmt in local_files and os.path.isfile(str(local_files[cand_fmt].get("path") or "")):
                        continue
                    orig_fname = get_book_original_filename(book, cand_fmt) if uses_original else ""
                    if uses_original and not orig_fname:
                        continue
                    cand_path = build_book_target_path(
                        book,
                        root,
                        ext_or_format=cand_fmt,
                        path_template=path_template,
                        filename_mode=filename_mode,
                        filename_tokens=filename_tokens,
                        original_filename=orig_fname,
                        app_filename_mode=app_fn_mode,
                    )
                    try:
                        if os.path.isfile(cand_path):
                            st = os.stat(cand_path)
                            if st.st_size > 0:
                                local_files[cand_fmt] = {
                                    "path": os.path.abspath(cand_path),
                                    "size": int(st.st_size),
                                    "mtime_ns": int(getattr(st, "st_mtime_ns", int(st.st_mtime * 1_000_000_000))),
                                    "downloaded_at": now_ts,
                                }
                                found_new = True
                    except OSError:
                        continue

                if found_new and local_files:
                    picked = _pick_primary_local_copy(local_files, preferred_formats=pref_formats)
                    assert picked is not None
                    prim_fmt, prim_info = picked
                    extra["local_files"] = local_files
                    updates.append(
                        (
                            str(prim_info.get("path") or ""),
                            prim_fmt,
                            max(0, int(prim_info.get("size") or 0)),
                            max(0, int(prim_info.get("mtime_ns") or 0)),
                            max(0.0, float(prim_info.get("downloaded_at") or now_ts)),
                            json.dumps(extra, ensure_ascii=False),
                            int(r["id"]),
                        )
                    )

            if updates:
                conn.executemany(
                    """
                    UPDATE remote_books
                    SET local_path = ?, local_format = ?, local_size = ?,
                        local_mtime_ns = ?, downloaded_at = ?, extra_json = ?
                    WHERE id = ?
                    """,
                    updates,
                )
                conn.commit()
        return len(updates)
