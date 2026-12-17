"""Headless-экспорт цитат и заметок в Markdown / Obsidian (без зависимостей от PyQt6)."""

from __future__ import annotations

import hashlib
import os
import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from core.fs_utils import (
    WIN_RESERVED_NAMES,
    atomic_write_bytes,
    ensure_within_dir,
    normalize_nfc,
)

MARKER_START = "<!-- FBC-HIGHLIGHTS-START -->"
MARKER_END = "<!-- FBC-HIGHLIGHTS-END -->"

_FORBIDDEN_FILENAME_RE = re.compile(r'[\\/:*?"<>|\x00-\x1f]+')
_MULTISPACE_RE = re.compile(r"\s+")
_SYNCED_AT_LINE_RE = re.compile(r"^synced_at:\s*.*$", re.MULTILINE)
_FRONTMATTER_RE = re.compile(r"\A---\n(.*?)\n---\n", re.DOTALL)


@dataclass(frozen=True)
class MarkdownExportOptions:
    """Параметры рендеринга и сохранения Markdown / Obsidian."""

    style: str = "obsidian"  # "obsidian" | "plain"
    include_frontmatter: bool = True
    group_by_chapter: bool = True
    include_bookmarks: bool = True
    preserve_user_notes: bool = True
    tags: tuple[str, ...] = ("book-notes", "highlights")


@dataclass(frozen=True)
class MarkdownExportResult:
    """Итоги пакетного экспорта цитат и заметок в папку / Obsidian Vault."""

    books_exported: int = 0
    highlights_exported: int = 0
    files_written: tuple[str, ...] = ()
    files_updated: int = 0
    files_skipped: int = 0


def _yaml_quote(value: str) -> str:
    """Безопасно экранирует строковое значение для YAML frontmatter в двойных кавычках."""
    clean = str(value or "").replace("\\", "\\\\").replace('"', '\\"').replace("\r", " ").replace("\n", " ")
    return f'"{clean}"'


def _strip_synced_at_for_compare(text: str) -> str:
    """Убирает строку synced_at при проверке, изменилось ли содержимое заметки."""
    return _SYNCED_AT_LINE_RE.sub("", text).strip()


def build_safe_markdown_filename(
    title: str,
    author: str = "",
    *,
    book_key: str = "",
    max_stem_len: int = 120,
) -> str:
    """Формирует безопасное кросс-платформенное имя ``.md`` файла."""
    clean_title = normalize_nfc(str(title or "")).strip()
    clean_author = normalize_nfc(str(author or "")).strip()

    if clean_author and clean_title:
        raw = f"{clean_author} — {clean_title}"
    elif clean_title:
        raw = clean_title
    elif book_key:
        raw = f"book_{hashlib.sha1(book_key.encode('utf-8')).hexdigest()[:12]}"
    else:
        raw = "untitled_book"

    sanitized = _FORBIDDEN_FILENAME_RE.sub(" ", raw)
    sanitized = _MULTISPACE_RE.sub(" ", sanitized).strip(" .")
    if not sanitized:
        sanitized = "untitled_book"

    cap = max(16, int(max_stem_len))
    if len(sanitized) > cap:
        sanitized = sanitized[:cap].rstrip(" .") or "untitled_book"

    if sanitized.upper() in WIN_RESERVED_NAMES:
        sanitized = f"{sanitized}_"

    return f"{sanitized}.md"


def _render_frontmatter(
    *,
    title: str,
    author: str,
    series: str,
    status: str,
    rating: int | None,
    progress_pct: int | None,
    book_key: str,
    highlights_count: int,
    tags: Sequence[str],
    synced_at: str,
) -> str:
    lines = ["---"]
    lines.append(f"title: {_yaml_quote(title or 'Untitled')}")
    if author:
        lines.append(f"author: {_yaml_quote(author)}")
    if series:
        lines.append(f"series: {_yaml_quote(series)}")
    if status:
        lines.append(f"status: {_yaml_quote(status)}")
    if rating is not None:
        lines.append(f"rating: {int(rating)}")
    if progress_pct is not None:
        lines.append(f"progress: {max(0, min(100, int(progress_pct)))}")
    if book_key:
        lines.append(f"fbc_book_key: {_yaml_quote(book_key)}")
    lines.append(f"highlights_count: {int(highlights_count)}")
    if synced_at:
        lines.append(f"synced_at: {_yaml_quote(synced_at)}")
    clean_tags = [str(t).strip().lstrip("#") for t in tags if str(t).strip()]
    if clean_tags:
        lines.append("tags:")
        for tag in clean_tags:
            lines.append(f"  - {_yaml_quote(tag)}")
    lines.append("---")
    return "\n".join(lines)


def _format_meta_parts(hl: Any, *, include_chapter: bool) -> list[str]:
    parts: list[str] = []
    chapter = str(getattr(hl, "chapter", "") or "").strip()
    location = str(getattr(hl, "location", "") or "").strip()
    progress_pct = getattr(hl, "progress_pct", None)
    created_at = str(getattr(hl, "created_at", "") or "").strip()
    if include_chapter and chapter:
        parts.append(chapter)
    if progress_pct is not None:
        parts.append(f"{int(progress_pct)}%")
    elif location:
        parts.append(location)
    if created_at:
        parts.append(created_at[:10])
    return parts


def _render_single_highlight_obsidian(hl: Any, *, include_chapter: bool) -> list[str]:
    kind = str(getattr(hl, "kind", "highlight") or "highlight").strip().lower()
    quote_text = str(getattr(hl, "quote_text", "") or "").strip()
    note_text = str(getattr(hl, "note_text", "") or "").strip()
    meta_parts = _format_meta_parts(hl, include_chapter=include_chapter)
    meta_suffix = f" {' · '.join(meta_parts)}" if meta_parts else ""

    lines: list[str] = []
    if kind == "bookmark" and not quote_text:
        lines.append(f"> [!bookmark]{meta_suffix}")
        if note_text:
            for nline in note_text.splitlines():
                lines.append(f"> {nline}" if nline.strip() else ">")
        lines.append("")
        return lines

    if quote_text:
        lines.append(f"> [!quote]{meta_suffix}")
        for qline in quote_text.splitlines():
            lines.append(f"> {qline}" if qline.strip() else ">")
        if note_text:
            lines.append(">")
            lines.append("> **Note:**")
            for nline in note_text.splitlines():
                lines.append(f"> {nline}" if nline.strip() else ">")
        lines.append("")
        return lines

    if note_text:
        lines.append(f"> [!note]{meta_suffix}")
        for nline in note_text.splitlines():
            lines.append(f"> {nline}" if nline.strip() else ">")
        lines.append("")
    return lines


def _render_single_highlight_plain(hl: Any, *, include_chapter: bool) -> list[str]:
    quote_text = str(getattr(hl, "quote_text", "") or "").strip()
    note_text = str(getattr(hl, "note_text", "") or "").strip()
    meta_parts = _format_meta_parts(hl, include_chapter=include_chapter)

    lines: list[str] = []
    if meta_parts:
        lines.append(f"### {' · '.join(meta_parts)}")
    if quote_text:
        for qline in quote_text.splitlines():
            lines.append(f"> {qline}")
    if note_text:
        if quote_text:
            lines.append("")
        lines.append(note_text)
    if lines:
        lines.append("")
    return lines


def render_book_highlights_markdown(
    highlights: Sequence[Any],
    *,
    title: str = "",
    author: str = "",
    series: str = "",
    status: str = "",
    rating: int | None = None,
    progress_pct: int | None = None,
    user_note: str = "",
    book_key: str = "",
    options: MarkdownExportOptions | None = None,
    synced_at: str | None = None,
) -> str:
    """Рендерит цитаты и заметки одной книги в Markdown или заметку Obsidian."""
    opts = options or MarkdownExportOptions()
    style = str(opts.style or "obsidian").strip().lower()
    if style not in ("obsidian", "plain"):
        style = "obsidian"

    filtered: list[Any] = []
    for hl in highlights:
        if getattr(hl, "deleted", False):
            continue
        kind = str(getattr(hl, "kind", "highlight") or "highlight").strip().lower()
        if not opts.include_bookmarks and kind == "bookmark":
            continue
        if not (
            str(getattr(hl, "quote_text", "") or "").strip()
            or str(getattr(hl, "note_text", "") or "").strip()
            or kind == "bookmark"
        ):
            continue
        filtered.append(hl)

    ts = synced_at if synced_at is not None else datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    clean_title = str(title or "").strip()
    clean_author = str(author or "").strip()
    clean_series = str(series or "").strip()
    clean_note = str(user_note or "").strip()

    doc_parts: list[str] = []
    if opts.include_frontmatter:
        doc_parts.append(
            _render_frontmatter(
                title=clean_title or book_key or "Untitled",
                author=clean_author,
                series=clean_series,
                status=str(status or "").strip(),
                rating=rating,
                progress_pct=progress_pct,
                book_key=str(book_key or "").strip(),
                highlights_count=len(filtered),
                tags=opts.tags,
                synced_at=ts,
            )
        )

    heading = (
        f"{clean_title} — {clean_author}"
        if (clean_title and clean_author)
        else (clean_title or book_key or "Untitled")
    )
    body_lines: list[str] = [f"# {heading}", ""]

    if clean_note:
        if style == "obsidian":
            body_lines.append("> [!note] Book Note")
            for nline in clean_note.splitlines():
                body_lines.append(f"> {nline}" if nline.strip() else ">")
            body_lines.append("")
        else:
            body_lines.append(clean_note)
            body_lines.append("")

    if opts.preserve_user_notes:
        body_lines.append(MARKER_START)
        body_lines.append("")

    last_chapter: str | None = None
    for hl in filtered:
        chapter = str(getattr(hl, "chapter", "") or "").strip()
        include_chapter_inline = True
        if opts.group_by_chapter and chapter:
            include_chapter_inline = False
            if chapter != last_chapter:
                body_lines.append(f"## {chapter}")
                body_lines.append("")
                last_chapter = chapter
        if style == "obsidian":
            body_lines.extend(_render_single_highlight_obsidian(hl, include_chapter=include_chapter_inline))
        else:
            body_lines.extend(_render_single_highlight_plain(hl, include_chapter=include_chapter_inline))

    if opts.preserve_user_notes:
        while body_lines and body_lines[-1] == "":
            body_lines.pop()
        body_lines.append("")
        body_lines.append(MARKER_END)

    doc_parts.append("\n".join(body_lines).strip())
    return "\n\n".join(p for p in doc_parts if p).rstrip() + "\n"


def _extract_marked_section(text: str) -> str | None:
    start_idx = text.find(MARKER_START)
    end_idx = text.find(MARKER_END)
    if start_idx == -1 or end_idx == -1 or end_idx < start_idx:
        return None
    return text[start_idx : end_idx + len(MARKER_END)]


def _update_existing_frontmatter(existing_text: str, rendered_text: str) -> str:
    """Обновляет динамические поля frontmatter в существующей заметке, не затирая поля пользователя."""
    ex_m = _FRONTMATTER_RE.match(existing_text)
    rn_m = _FRONTMATTER_RE.match(rendered_text)
    if not ex_m or not rn_m:
        return existing_text

    managed_keys = ("status", "rating", "progress", "highlights_count", "synced_at")
    new_vals: dict[str, str] = {}
    for line in rn_m.group(1).splitlines():
        if ":" in line and not line.startswith((" ", "\t", "-")):
            k, _, v = line.partition(":")
            k_clean = k.strip()
            if k_clean in managed_keys:
                new_vals[k_clean] = f"{k_clean}:{v}"

    if not new_vals:
        return existing_text

    updated_lines: list[str] = []
    seen: set[str] = set()
    for line in ex_m.group(1).splitlines():
        if ":" in line and not line.startswith((" ", "\t", "-")):
            k_clean = line.partition(":")[0].strip()
            if k_clean in new_vals:
                updated_lines.append(new_vals[k_clean])
                seen.add(k_clean)
                continue
        updated_lines.append(line)

    for k in managed_keys:
        if k in new_vals and k not in seen:
            updated_lines.append(new_vals[k])

    new_fm = "---\n" + "\n".join(updated_lines) + "\n---\n"
    return new_fm + existing_text[ex_m.end() :]


def merge_markdown_with_existing(existing_text: str, rendered_text: str) -> str:
    """Неразрушающе объединяет новый экспорт с существующим ``.md`` файлом.

    Если в файле есть маркеры ``<!-- FBC-HIGHLIGHTS-START -->`` и ``<!-- FBC-HIGHLIGHTS-END -->``,
    обновляется только блок между маркерами (и динамические поля frontmatter), а все заметки
    пользователя вне маркеров сохраняются без изменений.
    """
    new_block = _extract_marked_section(rendered_text)
    if not new_block:
        return rendered_text

    updated_existing = _update_existing_frontmatter(existing_text, rendered_text)
    ex_start = updated_existing.find(MARKER_START)
    ex_end = updated_existing.find(MARKER_END)
    if ex_start != -1 and ex_end != -1 and ex_end >= ex_start:
        merged = (
            updated_existing[:ex_start]
            + new_block
            + updated_existing[ex_end + len(MARKER_END) :]
        )
        return merged.rstrip() + "\n"

    base = updated_existing.rstrip()
    if not base:
        return rendered_text
    return f"{base}\n\n{new_block}\n"


def export_book_highlights_to_file(
    highlights: Sequence[Any],
    target_path: str,
    *,
    title: str = "",
    author: str = "",
    series: str = "",
    status: str = "",
    rating: int | None = None,
    progress_pct: int | None = None,
    user_note: str = "",
    book_key: str = "",
    options: MarkdownExportOptions | None = None,
    synced_at: str | None = None,
) -> bool:
    """Атомарно экспортирует цитаты одной книги в ``target_path``.

    Возвращает ``True``, если файл был создан или обновлён, и ``False``, если содержимое не изменилось.
    """
    opts = options or MarkdownExportOptions()
    rendered = render_book_highlights_markdown(
        highlights,
        title=title,
        author=author,
        series=series,
        status=status,
        rating=rating,
        progress_pct=progress_pct,
        user_note=user_note,
        book_key=book_key,
        options=opts,
        synced_at=synced_at,
    )

    abs_target = os.path.abspath(target_path)
    if os.path.isfile(abs_target) and opts.preserve_user_notes:
        with open(abs_target, encoding="utf-8") as fh:
            existing = fh.read()
        final_text = merge_markdown_with_existing(existing, rendered)
        if _strip_synced_at_for_compare(existing) == _strip_synced_at_for_compare(final_text):
            return False
    else:
        final_text = rendered
        if os.path.isfile(abs_target):
            with open(abs_target, encoding="utf-8") as fh:
                existing = fh.read()
            if _strip_synced_at_for_compare(existing) == _strip_synced_at_for_compare(final_text):
                return False

    atomic_write_bytes(abs_target, final_text.encode("utf-8"), prefix=".fbc_md_")
    return True


def export_all_highlights_to_folder(
    user_state: Any,
    target_dir: str,
    *,
    metadata_resolver: Callable[[Sequence[str]], Mapping[str, Mapping[str, Any]]] | None = None,
    options: MarkdownExportOptions | None = None,
    synced_at: str | None = None,
) -> MarkdownExportResult:
    """Пакетно экспортирует цитаты всех книг из ``user_state`` в папку / Obsidian Vault.

    Для каждой книги с активными цитатами создаётся отдельный ``.md`` файл; при повторном запуске
    сохраняются пользовательские заметки вне маркеров, а неизменённые файлы пропускаются.
    """
    opts = options or MarkdownExportOptions()
    root_dir = os.path.abspath(target_dir)
    os.makedirs(root_dir, exist_ok=True)

    all_highlights = list(user_state.get_highlights(None) or ())
    if not all_highlights:
        return MarkdownExportResult()

    by_book: dict[str, list[Any]] = {}
    for hl in all_highlights:
        if getattr(hl, "deleted", False):
            continue
        kind = str(getattr(hl, "kind", "highlight") or "highlight").strip().lower()
        if not opts.include_bookmarks and kind == "bookmark":
            continue
        bk = str(getattr(hl, "book_key", "") or "").strip()
        if not bk:
            continue
        by_book.setdefault(bk, []).append(hl)

    if not by_book:
        return MarkdownExportResult()

    book_keys = sorted(by_book.keys())
    resolved_meta: Mapping[str, Mapping[str, Any]] = {}
    if metadata_resolver is not None:
        resolved_meta = metadata_resolver(book_keys) or {}

    files_written: list[str] = []
    files_updated = 0
    files_skipped = 0
    highlights_exported = 0
    used_names: dict[str, int] = {}

    for bk in book_keys:
        hls = by_book[bk]
        meta = resolved_meta.get(bk) or {}
        title = str(meta.get("title") or "").strip()
        author = str(meta.get("author") or "").strip()
        series = str(meta.get("series") or "").strip()

        item = user_state.get_item(book_key=bk) if hasattr(user_state, "get_item") else None
        status = str(item.status or "") if item is not None else ""
        rating = item.rating if item is not None else None
        progress_pct = item.progress_pct if item is not None else None
        user_note = str(item.user_note or "") if item is not None else ""

        base_name = build_safe_markdown_filename(title, author, book_key=bk)
        low_name = base_name.lower()
        if low_name in used_names:
            used_names[low_name] += 1
            stem, ext = os.path.splitext(base_name)
            filename = f"{stem} ({used_names[low_name]}){ext}"
        else:
            used_names[low_name] = 1
            filename = base_name

        target_path = os.path.join(root_dir, filename)
        ensure_within_dir(root_dir, target_path)
        existed_before = os.path.isfile(target_path)

        changed = export_book_highlights_to_file(
            hls,
            target_path,
            title=title,
            author=author,
            series=series,
            status=status,
            rating=rating,
            progress_pct=progress_pct,
            user_note=user_note,
            book_key=bk,
            options=opts,
            synced_at=synced_at,
        )
        highlights_exported += len(hls)
        if changed:
            files_written.append(target_path)
            if existed_before:
                files_updated += 1
        else:
            files_skipped += 1

    return MarkdownExportResult(
        books_exported=len(book_keys),
        highlights_exported=highlights_exported,
        files_written=tuple(files_written),
        files_updated=files_updated,
        files_skipped=files_skipped,
    )
