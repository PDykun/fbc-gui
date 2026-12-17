"""Read-only парсер Kindle ``My Clippings.txt`` (USB-том и MTP)."""

from __future__ import annotations

import hashlib
import os
import re
import tempfile
from datetime import UTC, datetime

from core.logger import get_logger
from core.reader_sync.models import (
    DeviceHighlightRecord,
    DeviceReadingRecord,
    DeviceSyncSnapshot,
)

logger = get_logger("reader_sync.kindle")

_ENTRY_SEPARATOR = "=========="
_MAX_CLIPPINGS_BYTES = 32 * 1024 * 1024  # 32 MiB safety cap

# Метастрока Kindle: "- Your Highlight on Location 123-125 | Added on Monday, June 10, 2026 6:30:00 PM"
# или RU: "- Ваш выделенный фрагмент в месте 123-125 | Добавлено: понедельник, 10 июня 2026 г. в 18:30:00"
_LOC_RE = re.compile(
    r"(?:location|loc\.?|position|emplacement|posici[oó]n|месте|место|позиц\w*)\s+([\d]+(?:\s*-\s*[\d]+)?)",
    re.IGNORECASE,
)
_PAGE_RE = re.compile(
    r"(?:page|p\.|seite|p[aá]gina|стр\.?|страниц\w*)\s+([\d]+(?:\s*-\s*[\d]+)?)",
    re.IGNORECASE,
)

_RU_MONTHS = {
    "января": 1, "февраля": 2, "марта": 3, "апреля": 4,
    "мая": 5, "июня": 6, "июля": 7, "августа": 8,
    "сентября": 9, "октября": 10, "ноября": 11, "декабря": 12,
}
_EN_MONTHS = {
    "january": 1, "february": 2, "march": 3, "april": 4,
    "may": 5, "june": 6, "july": 7, "august": 8,
    "september": 9, "october": 10, "november": 11, "december": 12,
    "jan": 1, "feb": 2, "mar": 3, "apr": 4,
    "jun": 6, "jul": 7, "aug": 8, "sep": 9, "sept": 9, "oct": 10, "nov": 11, "dec": 12,
}

_RU_DATE_RE = re.compile(
    r"(\d{1,2})\s+([а-яё]+)\s+(\d{4})(?:\s*г\.?)?(?:\s*(?:в\s*)?(\d{1,2}):(\d{2})(?::(\d{2}))?)?",
    re.IGNORECASE,
)
_EN_DATE_DMY_RE = re.compile(
    r"(\d{1,2})\s+([A-Za-z]+)\s+(\d{4})\s+(\d{1,2}):(\d{2})(?::(\d{2}))?(?:\s*(AM|PM))?",
    re.IGNORECASE,
)
_EN_DATE_MDY_RE = re.compile(
    r"([A-Za-z]+)\s+(\d{1,2}),?\s+(\d{4})\s+(\d{1,2}):(\d{2})(?::(\d{2}))?(?:\s*(AM|PM))?",
    re.IGNORECASE,
)


def find_kindle_clippings_path(target_dir: str) -> tuple[str, str]:
    """Ищет ``documents/My Clippings.txt`` или ``My Clippings.txt``, поднимаясь до 4 уровней.

    Возвращает ``(kindle_root, clippings_path)`` или ``("", "")``.
    """
    if not target_dir:
        return "", ""
    cur = os.path.abspath(str(target_dir))
    for _ in range(5):
        for rel in (os.path.join("documents", "My Clippings.txt"), "My Clippings.txt"):
            cand = os.path.join(cur, rel)
            if os.path.isfile(cand):
                return cur, cand
        parent = os.path.dirname(cur)
        if not parent or parent == cur:
            break
        cur = parent
    return "", ""


def _split_title_author(header_line: str) -> tuple[str, str]:
    """Разбирает строку вида ``Title (Author)`` с поддержкой вложенных скобок в названии."""
    line = str(header_line or "").lstrip("\ufeff").strip()
    if not line:
        return "", ""
    if line.endswith(")"):
        depth = 0
        open_idx = -1
        for idx in range(len(line) - 1, -1, -1):
            ch = line[idx]
            if ch == ")":
                depth += 1
            elif ch == "(":
                depth -= 1
                if depth == 0:
                    open_idx = idx
                    break
        if open_idx > 0:
            title = line[:open_idx].strip()
            author = line[open_idx + 1 : -1].strip()
            if title:
                return title, author
    return line, ""


def _detect_clipping_kind(meta_line: str) -> str:
    low = str(meta_line or "").lower()
    if any(k in low for k in ("note", "заметк", "notiz", "nota")):
        return "note"
    if any(k in low for k in ("bookmark", "закладк", "lesezeichen", "signet", "marcador")):
        return "bookmark"
    return "highlight"


def _extract_location(meta_line: str) -> str:
    parts: list[str] = []
    m_page = _PAGE_RE.search(meta_line)
    if m_page:
        parts.append(f"p. {m_page.group(1).replace(' ', '')}")
    m_loc = _LOC_RE.search(meta_line)
    if m_loc:
        parts.append(f"loc. {m_loc.group(1).replace(' ', '')}")
    return ", ".join(parts)


def _parse_clipping_timestamp(meta_line: str) -> str | None:
    if "|" not in meta_line:
        return None
    date_part = meta_line.rsplit("|", 1)[-1].strip()
    if not date_part:
        return None

    def _to_iso(year: int, month: int, day: int, hour: int, minute: int, sec: int, ampm: str | None = None) -> str | None:
        if ampm:
            ap = ampm.upper()
            if ap == "PM" and hour < 12:
                hour += 12
            elif ap == "AM" and hour == 12:
                hour = 0
        try:
            dt = datetime(year, month, day, hour, minute, sec, tzinfo=UTC)
            return dt.strftime("%Y-%m-%dT%H:%M:%SZ")
        except ValueError:
            return None

    m_ru = _RU_DATE_RE.search(date_part)
    if m_ru:
        day = int(m_ru.group(1))
        month = _RU_MONTHS.get(m_ru.group(2).lower())
        year = int(m_ru.group(3))
        if month:
            return _to_iso(year, month, day, int(m_ru.group(4) or 0), int(m_ru.group(5) or 0), int(m_ru.group(6) or 0))

    m_mdy = _EN_DATE_MDY_RE.search(date_part)
    if m_mdy:
        month = _EN_MONTHS.get(m_mdy.group(1).lower())
        if month:
            return _to_iso(
                int(m_mdy.group(3)),
                month,
                int(m_mdy.group(2)),
                int(m_mdy.group(4)),
                int(m_mdy.group(5)),
                int(m_mdy.group(6) or 0),
                m_mdy.group(7),
            )

    m_dmy = _EN_DATE_DMY_RE.search(date_part)
    if m_dmy:
        month = _EN_MONTHS.get(m_dmy.group(2).lower())
        if month:
            return _to_iso(
                int(m_dmy.group(3)),
                month,
                int(m_dmy.group(1)),
                int(m_dmy.group(4)),
                int(m_dmy.group(5)),
                int(m_dmy.group(6) or 0),
                m_dmy.group(7),
            )

    return None


def _derive_kindle_device_id(kindle_root: str) -> str:
    vol_name = os.path.basename(os.path.normpath(kindle_root)) or "kindle"
    slug = "".join(ch.lower() if ch.isalnum() else "_" for ch in vol_name).strip("_")
    return f"kindle:{slug or 'default'}"


def _make_book_external_id(title: str, author: str) -> str:
    payload = f"{title.strip().lower()}|{author.strip().lower()}".encode()
    return f"kindle:{hashlib.sha1(payload).hexdigest()[:16]}"


def parse_kindle_clippings_text(
    raw_text: str,
    *,
    device_id: str = "kindle:default",
    device_name: str = "Kindle",
    source_path: str = "",
) -> DeviceSyncSnapshot:
    """Разбирает содержимое ``My Clippings.txt`` в ``DeviceSyncSnapshot``."""
    text = str(raw_text or "").replace("\r\n", "\n").replace("\r", "\n")
    blocks = text.split(_ENTRY_SEPARATOR)

    books_meta: dict[str, tuple[str, str]] = {}
    book_last_ts: dict[str, str | None] = {}
    highlights: list[DeviceHighlightRecord] = []
    seen_uids: set[str] = set()

    for block in blocks:
        lines = [ln.rstrip() for ln in block.strip().split("\n")]
        if len(lines) < 2:
            continue
        header = lines[0].strip()
        meta_line = lines[1].strip()
        if not header or not meta_line.startswith("-"):
            continue

        title, author = _split_title_author(header)
        if not title:
            continue

        kind = _detect_clipping_kind(meta_line)
        location = _extract_location(meta_line)
        created_at = _parse_clipping_timestamp(meta_line)

        # Тело записи идёт после пустой строки (или с 3-й строки)
        body_lines = lines[2:]
        while body_lines and not body_lines[0].strip():
            body_lines.pop(0)
        body = "\n".join(body_lines).strip()

        # Пропускаем пустые выделения/заметки (оставляем закладки с позицией)
        if kind != "bookmark" and not body:
            continue
        if kind == "bookmark" and not body and not location:
            continue

        ext_book_id = _make_book_external_id(title, author)
        books_meta.setdefault(ext_book_id, (title, author))
        if created_at:
            prev_ts = book_last_ts.get(ext_book_id)
            if not prev_ts or created_at > prev_ts:
                book_last_ts[ext_book_id] = created_at

        quote_text = body if kind == "highlight" else ""
        note_text = body if kind == "note" else ""
        uid_payload = f"{ext_book_id}|{kind}|{location}|{body[:160]}".encode()
        ext_uid = hashlib.sha1(uid_payload).hexdigest()[:20]
        if ext_uid in seen_uids:
            continue
        seen_uids.add(ext_uid)

        highlights.append(
            DeviceHighlightRecord(
                external_uid=ext_uid,
                external_book_id=ext_book_id,
                kind=kind,
                quote_text=quote_text,
                note_text=note_text,
                chapter="",
                location=location,
                progress_pct=None,
                color="",
                created_at=created_at,
                updated_at=created_at,
            )
        )

    records: list[DeviceReadingRecord] = []
    for ext_book_id, (title, author) in books_meta.items():
        records.append(
            DeviceReadingRecord(
                device_family="kindle",
                external_id=ext_book_id,
                title=title,
                author=author,
                filename="",
                rel_path="",
                status=None,
                progress_pct=None,
                last_read_at=book_last_ts.get(ext_book_id),
                is_finished=False,
            )
        )

    logger.info(
        "Разобран Kindle My Clippings.txt (%s): книг=%d, записей=%d",
        source_path or "memory",
        len(records),
        len(highlights),
    )
    return DeviceSyncSnapshot(
        device_family="kindle",
        device_id=str(device_id or "kindle:default"),
        device_name=str(device_name or "Kindle"),
        source_path=source_path,
        records=tuple(records),
        highlights=tuple(highlights),
        warnings=(),
    )


def read_kindle_clippings(
    target_dir: str,
    *,
    device_id: str = "",
    device_name: str = "Kindle",
) -> DeviceSyncSnapshot:
    """Считывает ``My Clippings.txt`` со смонтированного USB-тома Kindle."""
    kindle_root, clippings_path = find_kindle_clippings_path(target_dir)
    if not clippings_path or not os.path.isfile(clippings_path):
        raise FileNotFoundError(f"My Clippings.txt not found for {target_dir!r}")

    size = os.path.getsize(clippings_path)
    if size > _MAX_CLIPPINGS_BYTES:
        raise ValueError(f"My Clippings.txt exceeds safety limit ({size} bytes)")

    with open(clippings_path, encoding="utf-8-sig", errors="replace") as f:
        raw = f.read()

    eff_id = str(device_id or "").strip() or _derive_kindle_device_id(kindle_root)
    eff_name = str(device_name or "").strip() or os.path.basename(os.path.normpath(kindle_root)) or "Kindle"
    return parse_kindle_clippings_text(raw, device_id=eff_id, device_name=eff_name, source_path=clippings_path)


def read_kindle_clippings_from_mtp(
    mtp_session,
    *,
    device_id: str = "",
    device_name: str = "Kindle",
    cancel_event=None,
) -> DeviceSyncSnapshot:
    """Скачивает ``documents/My Clippings.txt`` с MTP-ридера во временный файл и парсит цитаты."""
    entry = None
    for cand_path in ("documents/My Clippings.txt", "My Clippings.txt"):
        entry = mtp_session.find_entry_by_path(cand_path, cancel_event=cancel_event)
        if entry is not None and not getattr(entry, "is_dir", False):
            break
        entry = None
    if entry is None:
        raise FileNotFoundError("documents/My Clippings.txt not found on MTP device")

    with tempfile.TemporaryDirectory(prefix="fbc_kindle_clip_") as tmpdir:
        tmp_fp = os.path.join(tmpdir, "My Clippings.txt")
        mtp_session.download_file(
            entry.object_id,
            tmp_fp,
            progress_cb=(lambda _s, _t: not cancel_event.is_set()) if cancel_event is not None else None,
        )
        with open(tmp_fp, encoding="utf-8-sig", errors="replace") as f:
            raw = f.read()

    slug = "".join(ch.lower() if ch.isalnum() else "_" for ch in str(device_id or device_name or "mtp")).strip("_")
    eff_id = f"kindle:{slug or 'mtp'}"
    return parse_kindle_clippings_text(
        raw,
        device_id=eff_id,
        device_name=str(device_name or "Kindle"),
        source_path=f"mtp://{getattr(entry, 'path', 'documents/My Clippings.txt')}",
    )
