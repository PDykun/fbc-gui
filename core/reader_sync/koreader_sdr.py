"""Read-only парсер KOReader ``*.sdr/metadata.*.lua`` без сторонних зависимостей."""

from __future__ import annotations

import hashlib
import os
import re
from datetime import UTC, datetime

from core.logger import get_logger
from core.reader_sync.models import (
    DeviceHighlightRecord,
    DeviceReadingRecord,
    DeviceSyncSnapshot,
)

logger = get_logger("reader_sync.koreader")

_MAX_LUA_BYTES = 2 * 1024 * 1024  # 2 MiB safety cap
_MAX_LUA_DEPTH = 64
_MAX_SCAN_DEPTH = 6
_SKIP_DIRS = frozenset({".kobo", ".git", ".Spotlight-V100", ".Trashes", "system", "System Volume Information"})


class LuaParseError(ValueError):
    """Ошибка разбора Lua-таблицы KOReader."""


class _LuaParser:
    """Безопасный рекурсивный парсер подмножества Lua-таблиц (без eval/exec)."""

    def __init__(self, text: str) -> None:
        self.text = text
        self.n = len(text)
        self.pos = 0

    def _skip_ws_and_comments(self) -> None:
        while self.pos < self.n:
            ch = self.text[self.pos]
            if ch in " \t\r\n":
                self.pos += 1
                continue
            if ch == "-" and self.pos + 1 < self.n and self.text[self.pos + 1] == "-":
                self.pos += 2
                # Блочный комментарий --[[ ... ]] или --[=[ ... ]=]
                if self.pos < self.n and self.text[self.pos] == "[":
                    eq_end = self.pos + 1
                    while eq_end < self.n and self.text[eq_end] == "=":
                        eq_end += 1
                    if eq_end < self.n and self.text[eq_end] == "[":
                        eqs = eq_end - (self.pos + 1)
                        close_seq = "]" + ("=" * eqs) + "]"
                        end_idx = self.text.find(close_seq, eq_end + 1)
                        self.pos = (end_idx + len(close_seq)) if end_idx != -1 else self.n
                        continue
                nl = self.text.find("\n", self.pos)
                self.pos = (nl + 1) if nl != -1 else self.n
                continue
            break

    def _parse_long_string(self) -> str:
        # Текущий символ — '['
        eq_end = self.pos + 1
        while eq_end < self.n and self.text[eq_end] == "=":
            eq_end += 1
        if eq_end >= self.n or self.text[eq_end] != "[":
            raise LuaParseError(f"Expected '[' at {self.pos}")
        eqs = eq_end - (self.pos + 1)
        start = eq_end + 1
        if start < self.n and self.text[start] == "\n":
            start += 1
        close_seq = "]" + ("=" * eqs) + "]"
        end_idx = self.text.find(close_seq, start)
        if end_idx == -1:
            raise LuaParseError("Unterminated Lua long string")
        self.pos = end_idx + len(close_seq)
        return self.text[start:end_idx]

    def _parse_quoted_string(self) -> str:
        quote = self.text[self.pos]
        self.pos += 1
        out: list[str] = []
        while self.pos < self.n:
            ch = self.text[self.pos]
            self.pos += 1
            if ch == quote:
                return "".join(out)
            if ch == "\\":
                if self.pos >= self.n:
                    break
                esc = self.text[self.pos]
                self.pos += 1
                if esc == "n":
                    out.append("\n")
                elif esc == "r":
                    out.append("\r")
                elif esc == "t":
                    out.append("\t")
                elif esc == "\\":
                    out.append("\\")
                elif esc == '"':
                    out.append('"')
                elif esc == "'":
                    out.append("'")
                elif esc == "\n":
                    out.append("\n")
                elif esc.isdigit():
                    digits = esc
                    for _ in range(2):
                        if self.pos < self.n and self.text[self.pos].isdigit():
                            digits += self.text[self.pos]
                            self.pos += 1
                        else:
                            break
                    out.append(chr(int(digits) & 0xFF))
                else:
                    out.append(esc)
            else:
                out.append(ch)
        raise LuaParseError("Unterminated Lua string")

    def _parse_number(self) -> int | float:
        m = re.match(r"-?(?:0[xX][0-9a-fA-F]+|\d+(?:\.\d+)?(?:[eE][+-]?\d+)?)", self.text[self.pos :])
        if not m:
            raise LuaParseError(f"Invalid number at {self.pos}")
        raw = m.group(0)
        self.pos += len(raw)
        if raw.lower().startswith(("0x", "-0x")):
            return int(raw, 16)
        if "." in raw or "e" in raw.lower():
            return float(raw)
        return int(raw)

    def _parse_ident(self) -> str:
        m = re.match(r"[A-Za-z_][A-Za-z0-9_]*", self.text[self.pos :])
        if not m:
            raise LuaParseError(f"Expected identifier at {self.pos}")
        ident = m.group(0)
        self.pos += len(ident)
        return ident

    def parse_value(self, depth: int = 0):
        if depth > _MAX_LUA_DEPTH:
            raise LuaParseError("Lua table nesting too deep")
        self._skip_ws_and_comments()
        if self.pos >= self.n:
            return None
        ch = self.text[self.pos]
        if ch == "{":
            return self._parse_table(depth + 1)
        if ch in ('"', "'"):
            return self._parse_quoted_string()
        if ch == "[" and self.pos + 1 < self.n and self.text[self.pos + 1] in ("[", "="):
            return self._parse_long_string()
        if ch == "-" or ch.isdigit():
            return self._parse_number()
        ident = self._parse_ident()
        if ident == "true":
            return True
        if ident == "false":
            return False
        if ident == "nil":
            return None
        return ident

    def _parse_table(self, depth: int) -> dict:
        self.pos += 1  # skip '{'
        result: dict = {}
        array_idx = 1
        while self.pos < self.n:
            self._skip_ws_and_comments()
            if self.pos >= self.n:
                raise LuaParseError("Unterminated Lua table")
            if self.text[self.pos] == "}":
                self.pos += 1
                return result

            # Вариант 1: [key] = value
            if self.text[self.pos] == "[" and not (
                self.pos + 1 < self.n and self.text[self.pos + 1] in ("[", "=")
            ):
                self.pos += 1
                key = self.parse_value(depth + 1)
                self._skip_ws_and_comments()
                if self.pos >= self.n or self.text[self.pos] != "]":
                    raise LuaParseError(f"Expected ']' at {self.pos}")
                self.pos += 1
                self._skip_ws_and_comments()
                if self.pos >= self.n or self.text[self.pos] != "=":
                    raise LuaParseError(f"Expected '=' at {self.pos}")
                self.pos += 1
                val = self.parse_value(depth + 1)
                result[key] = val
            else:
                # Проверяем ident = value vs позиционный элемент
                saved = self.pos
                is_kv = False
                if self.text[self.pos].isalpha() or self.text[self.pos] == "_":
                    ident = self._parse_ident()
                    self._skip_ws_and_comments()
                    if self.pos < self.n and self.text[self.pos] == "=":
                        self.pos += 1
                        val = self.parse_value(depth + 1)
                        result[ident] = val
                        is_kv = True
                    else:
                        self.pos = saved
                if not is_kv:
                    val = self.parse_value(depth + 1)
                    while array_idx in result:
                        array_idx += 1
                    result[array_idx] = val
                    array_idx += 1

            self._skip_ws_and_comments()
            if self.pos < self.n and self.text[self.pos] in (",", ";"):
                self.pos += 1
        raise LuaParseError("Unterminated Lua table")

    def parse_root(self) -> dict:
        self._skip_ws_and_comments()
        if self.text.startswith("return", self.pos):
            after = self.pos + 6
            if after >= self.n or not (self.text[after].isalnum() or self.text[after] == "_"):
                self.pos = after
        val = self.parse_value(0)
        return val if isinstance(val, dict) else {}


def parse_lua_table(text: str) -> dict:
    """Безопасно парсит содержимое ``metadata.*.lua`` KOReader в Python ``dict``."""
    return _LuaParser(str(text or "").lstrip("\ufeff")).parse_root()


def _normalize_koreader_ts(raw: object, fallback_mtime: float | None = None) -> str | None:
    txt = str(raw or "").strip()
    if txt:
        cleaned = txt.replace(" ", "T")
        if cleaned.endswith("Z"):
            cleaned = cleaned[:-1] + "+00:00"
        try:
            dt = datetime.fromisoformat(cleaned)
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=UTC)
            return dt.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
        except ValueError:
            pass
    if fallback_mtime is not None:
        try:
            return datetime.fromtimestamp(fallback_mtime, tz=UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
        except (OSError, ValueError, OverflowError):
            pass
    return None


def _book_filename_from_sdr(sdr_dir: str, lua_name: str) -> str:
    """Восстанавливает имя файла книги из ``<stem>.sdr/metadata.<ext>.lua``."""
    sdr_base = os.path.basename(sdr_dir)
    stem = sdr_base[:-4] if sdr_base.lower().endswith(".sdr") else sdr_base
    # metadata.epub.lua -> epub
    m = re.match(r"^metadata\.(.+)\.lua$", lua_name, re.IGNORECASE)
    ext = m.group(1) if m else ""
    if ext and not stem.lower().endswith(f".{ext.lower()}"):
        return f"{stem}.{ext}"
    return stem


def find_koreader_sdr_files(target_dir: str) -> list[str]:
    """Ищет файлы ``*.sdr/metadata.*.lua`` в папке ридера (без обхода системных директорий)."""
    if not target_dir or not os.path.isdir(target_dir):
        return []
    root_abs = os.path.abspath(target_dir)
    base_depth = root_abs.rstrip(os.sep).count(os.sep)
    found: list[str] = []

    for cur_root, dirs, files in os.walk(root_abs):
        depth = cur_root.rstrip(os.sep).count(os.sep) - base_depth
        if cur_root.lower().endswith(".sdr"):
            for fn in sorted(files):
                low = fn.lower()
                if low.startswith("metadata.") and low.endswith(".lua") and not low.endswith(".old"):
                    found.append(os.path.join(cur_root, fn))
            dirs[:] = []
            continue
        if depth >= _MAX_SCAN_DEPTH:
            dirs[:] = []
            continue
        dirs[:] = sorted(
            d for d in dirs if d not in _SKIP_DIRS and (not d.startswith(".") or d.lower().endswith(".sdr"))
        )
    return found


def parse_koreader_metadata_lua(
    lua_path: str,
    *,
    root_dir: str = "",
) -> tuple[DeviceReadingRecord | None, list[DeviceHighlightRecord]]:
    """Разбирает один ``metadata.*.lua`` KOReader в запись прогресса и список цитат/заметок."""
    size = os.path.getsize(lua_path)
    if size > _MAX_LUA_BYTES:
        raise ValueError(f"KOReader metadata file too large: {lua_path}")
    with open(lua_path, encoding="utf-8-sig", errors="replace") as f:
        data = parse_lua_table(f.read())

    sdr_dir = os.path.dirname(lua_path)
    lua_name = os.path.basename(lua_path)
    filename = _book_filename_from_sdr(sdr_dir, lua_name)
    rel_path = os.path.relpath(os.path.join(os.path.dirname(sdr_dir), filename), root_dir).replace("\\", "/") if root_dir else filename

    doc_props = data.get("doc_props") if isinstance(data.get("doc_props"), dict) else {}
    title = str(doc_props.get("title") or "").strip()
    if not title:
        title = os.path.splitext(filename)[0]
    author = str(doc_props.get("authors") or doc_props.get("author") or "").strip()

    md5_val = str(data.get("partial_md5_checksum") or "").strip()
    ext_book_id = f"koreader:{md5_val}" if md5_val else f"koreader:{rel_path}"

    raw_pct = data.get("percent_finished")
    pct: int | None = None
    if isinstance(raw_pct, (int, float)):
        pct = max(0, min(100, int(round(raw_pct * 100 if raw_pct <= 1.0 else raw_pct))))

    summary = data.get("summary") if isinstance(data.get("summary"), dict) else {}
    raw_status = str(summary.get("status") or "").strip().lower()
    status: str | None = None
    is_finished = False
    if raw_status == "complete":
        status = "read"
        pct = 100
        is_finished = True
    elif raw_status == "reading" or (pct is not None and pct > 0):
        status = "read" if (pct is not None and pct >= 98) else "reading"
        is_finished = status == "read"

    try:
        mtime = os.path.getmtime(lua_path)
    except OSError:
        mtime = None
    last_read_at = _normalize_koreader_ts(summary.get("modified"), fallback_mtime=mtime)

    highlights: list[DeviceHighlightRecord] = []
    seen_uids: set[str] = set()

    def _add_hl(
        quote: str,
        note: str,
        chapter: str,
        location: str,
        dt_raw: object,
        color: str = "",
        hl_pct: int | None = None,
    ) -> None:
        q = str(quote or "").strip()
        n = str(note or "").strip()
        loc = str(location or "").strip()
        if not q and not n and not loc:
            return
        kind = "highlight" if q else ("note" if n else "bookmark")
        uid_payload = f"{ext_book_id}|{kind}|{loc}|{q[:160]}|{n[:120]}".encode()
        uid = hashlib.sha1(uid_payload).hexdigest()[:20]
        if uid in seen_uids:
            return
        seen_uids.add(uid)
        ts = _normalize_koreader_ts(dt_raw)
        highlights.append(
            DeviceHighlightRecord(
                external_uid=uid,
                external_book_id=ext_book_id,
                kind=kind,
                quote_text=q,
                note_text=n,
                chapter=str(chapter or "").strip(),
                location=loc,
                progress_pct=hl_pct,
                color=str(color or "").strip(),
                created_at=ts,
                updated_at=ts,
            )
        )

    # Современный формат KOReader (2023+): таблица `annotations`
    annotations = data.get("annotations")
    if isinstance(annotations, dict):
        for _k, entry in annotations.items():
            if not isinstance(entry, dict):
                continue
            _add_hl(
                quote=entry.get("text", ""),
                note=entry.get("note", ""),
                chapter=entry.get("chapter", ""),
                location=str(entry.get("pos0") or entry.get("page") or entry.get("pageno") or ""),
                dt_raw=entry.get("datetime") or entry.get("datetime_updated"),
                color=str(entry.get("color") or ""),
            )

    # Легаси-формат KOReader: `highlight` (dict[page, dict[idx, entry]]) и `bookmarks`
    if not highlights:
        legacy_hl = data.get("highlight")
        if isinstance(legacy_hl, dict):
            for page_key, page_map in legacy_hl.items():
                if not isinstance(page_map, dict):
                    continue
                for _idx, entry in page_map.items():
                    if not isinstance(entry, dict):
                        continue
                    _add_hl(
                        quote=entry.get("text", ""),
                        note=entry.get("notes", "") or entry.get("note", ""),
                        chapter=entry.get("chapter", ""),
                        location=str(entry.get("pos0") or f"p. {page_key}"),
                        dt_raw=entry.get("datetime"),
                        color=str(entry.get("color") or ""),
                    )

        legacy_bm = data.get("bookmarks")
        if isinstance(legacy_bm, dict):
            for _idx, entry in legacy_bm.items():
                if not isinstance(entry, dict):
                    continue
                # Пропускаем авто-дубликаты выделений, если текст уже есть
                _add_hl(
                    quote=entry.get("text", ""),
                    note=entry.get("notes", ""),
                    chapter=entry.get("chapter", ""),
                    location=str(entry.get("page") or ""),
                    dt_raw=entry.get("datetime"),
                )

    if status is None and not highlights:
        return None, []

    rec = DeviceReadingRecord(
        device_family="koreader",
        external_id=ext_book_id,
        title=title,
        author=author,
        filename=filename,
        rel_path=rel_path,
        status=status,
        progress_pct=pct,
        last_read_at=last_read_at,
        is_finished=is_finished,
    )
    return rec, highlights


def read_koreader_sdr_state(
    target_dir: str,
    *,
    device_id: str = "",
    device_name: str = "KOReader",
    cancel_event=None,
) -> DeviceSyncSnapshot:
    """Сканирует ``*.sdr/metadata.*.lua`` в ``target_dir`` и возвращает ``DeviceSyncSnapshot``."""
    lua_files = find_koreader_sdr_files(target_dir)
    if not lua_files:
        raise FileNotFoundError(f"No KOReader .sdr metadata files found in {target_dir!r}")

    root_abs = os.path.abspath(target_dir)
    vol_name = os.path.basename(os.path.normpath(root_abs)) or "koreader"
    slug = "".join(ch.lower() if ch.isalnum() else "_" for ch in vol_name).strip("_")
    eff_id = str(device_id or "").strip() or f"koreader:{slug or 'default'}"
    eff_name = str(device_name or "").strip() or "KOReader"

    records: list[DeviceReadingRecord] = []
    highlights: list[DeviceHighlightRecord] = []
    warnings: list[str] = []

    for lua_fp in lua_files:
        if cancel_event is not None and cancel_event.is_set():
            break
        try:
            rec, hls = parse_koreader_metadata_lua(lua_fp, root_dir=root_abs)
            if rec is not None:
                records.append(rec)
            if hls:
                highlights.extend(hls)
        except Exception as e:
            warnings.append(f"{os.path.basename(os.path.dirname(lua_fp))}: {e}")
            logger.debug("Ошибка разбора KOReader Lua '%s': %s", lua_fp, e)

    logger.info(
        "Считаны KOReader .sdr (%s): файлов=%d, книг=%d, цитат=%d",
        root_abs,
        len(lua_files),
        len(records),
        len(highlights),
    )
    return DeviceSyncSnapshot(
        device_family="koreader",
        device_id=eff_id,
        device_name=eff_name,
        source_path=root_abs,
        records=tuple(records),
        highlights=tuple(highlights),
        warnings=tuple(warnings),
    )
