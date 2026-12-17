"""Шаблонизатор раскладки, извлечение имён файлов и построение безопасных путей книг."""

from __future__ import annotations

import json
import os
import re
import urllib.parse
from collections.abc import Sequence

from core.fb2.organizer import _sanitize_fs_component
from core.fb2.templates import render_filename_from_tokens
from core.fs_utils import (
    WIN_SAFE_PATH_LIMIT,
    ensure_within_dir,
    fit_windows_path,
    split_ebook_ext,
)
from core.online_libraries.models import (
    DEFAULT_PATH_TEMPLATE,
    DEFAULT_STORAGE_SUBDIR,
    FILENAME_MODE_ORIGINAL,
    FILENAME_MODE_SETTINGS,
    STORAGE_MODE_CUSTOM,
    LibrarySourceConfig,
    RemoteBook,
    expand_equivalent_formats,
    sanitize_source_id,
)

ALLOWED_PATH_PLACEHOLDERS = frozenset(
    {
        "author",
        "author_last",
        "author_first",
        "author_middle",
        "series",
        "serno",
        "serno_raw",
        "title",
        "format",
        "remote_id",
        "year",
    }
)

_PLACEHOLDER_RE = re.compile(r"\{([A-Za-z0-9_]+)\}")
_DANGLING_SEP_RE = re.compile(r"(?:^[\s\-–—._,;:]+|[\s\-–—._,;:]+$)")
_DOUBLE_DASH_RE = re.compile(r"\s*[-–—]\s*[-–—]+\s*")
_MULTI_SPACE_RE = re.compile(r"\s{2,}")

_CD_FILENAME_STAR_RE = re.compile(r"filename\*\s*=\s*(?:UTF-8''|utf-8''|[^']*')([^;\r\n]+)", re.IGNORECASE)
_CD_FILENAME_RE = re.compile(r'filename\s*=\s*"?([^";\r\n]+)"?', re.IGNORECASE)
_URL_EXT_RE = re.compile(r"\.[A-Za-z0-9]{2,6}$")


def _parse_extra_dict(raw: str | None) -> dict:
    if not raw:
        return {}
    try:
        parsed = json.loads(raw)
        return parsed if isinstance(parsed, dict) else {}
    except (ValueError, TypeError):
        return {}


def validate_path_template(template: str) -> tuple[bool, str]:
    """Проверяет шаблон раскладки файлов на безопасность и корректность плейсхолдеров."""
    raw = str(template or "").strip()
    if not raw:
        return False, "Path template must not be empty"
    norm = raw.replace("\\", "/")
    if norm.startswith("/") or re.match(r"^[A-Za-z]:", norm):
        return False, "Path template must be relative"
    segments = [seg.strip() for seg in norm.split("/") if seg.strip()]
    if not segments:
        return False, "Path template must contain at least one segment"
    for seg in segments:
        if seg in (".", "..") or ".." in seg:
            return False, "Path template must not contain parent directory traversal"
    placeholders = _PLACEHOLDER_RE.findall(norm)
    unknown = sorted({p.lower() for p in placeholders if p.lower() not in ALLOWED_PATH_PLACEHOLDERS})
    if unknown:
        return False, f"Unknown placeholder(s): {', '.join(unknown)}"
    if "{" in _PLACEHOLDER_RE.sub("", norm) or "}" in _PLACEHOLDER_RE.sub("", norm):
        return False, "Unbalanced braces in path template"
    return True, ""


def _build_template_values(book: RemoteBook, ext_format: str = "") -> dict[str, str]:
    meta = book.to_organizer_meta()
    serno_raw = (book.series_index or "").strip()
    if serno_raw.isdigit() and int(serno_raw) > 0:
        serno_padded = f"{int(serno_raw):02d}"
    elif serno_raw and serno_raw != "0":
        serno_padded = serno_raw
    else:
        serno_padded = ""

    author_primary = book.authors[0] if book.authors else ""
    author_display = book.author_display or author_primary
    return {
        "author": author_display,
        "author_last": meta.get("last") or author_primary,
        "author_first": meta.get("first") or "",
        "author_middle": meta.get("mid") or "",
        "series": book.series,
        "serno": serno_padded,
        "serno_raw": serno_raw if (serno_raw and serno_raw != "0") else "",
        "title": book.title,
        "format": str(ext_format or "").strip().lower().lstrip("."),
        "remote_id": book.remote_id,
        "year": book.year,
    }


def _render_segment(segment_tpl: str, values: dict[str, str]) -> str:
    """Рендерит один сегмент пути, аккуратно убирая висячие разделители вокруг пустых плейсхолдеров."""
    has_placeholder = bool(_PLACEHOLDER_RE.search(segment_tpl))
    any_non_empty = False

    def _replace(match: re.Match[str]) -> str:
        nonlocal any_non_empty
        key = match.group(1).lower()
        val = str(values.get(key, "") or "").strip()
        if val:
            any_non_empty = True
        return val

    rendered = _PLACEHOLDER_RE.sub(_replace, segment_tpl)
    if has_placeholder and not any_non_empty:
        return ""
    rendered = _DOUBLE_DASH_RE.sub(" - ", rendered)
    rendered = _MULTI_SPACE_RE.sub(" ", rendered).strip()
    rendered = _DANGLING_SEP_RE.sub("", rendered).strip()
    return rendered


def resolve_source_storage_dir(source: LibrarySourceConfig, app_data_dir: str) -> str:
    """Возвращает корневую локальную папку хранения файлов для указанного источника."""
    if source.storage_mode == STORAGE_MODE_CUSTOM and source.custom_dir:
        return os.path.abspath(os.path.expanduser(source.custom_dir))
    base_dir = os.path.abspath(os.path.expanduser(app_data_dir))
    return os.path.join(base_dir, DEFAULT_STORAGE_SUBDIR, sanitize_source_id(source.source_id))


def extract_filename_from_content_disposition(content_disposition: str) -> str:
    """Безопасно извлекает исходное имя файла из заголовка Content-Disposition."""
    text = str(content_disposition or "").strip()
    if not text:
        return ""
    raw_name = ""
    m_star = _CD_FILENAME_STAR_RE.search(text)
    if m_star:
        raw_name = urllib.parse.unquote(m_star.group(1).strip().strip('"\'')).strip()
    else:
        m_plain = _CD_FILENAME_RE.search(text)
        if m_plain:
            raw_name = m_plain.group(1).strip().strip('"\'').strip()
    if not raw_name:
        return ""
    clean = raw_name.replace("\\", "/").split("/")[-1].strip()
    if clean in ("", ".", ".."):
        return ""
    return clean


def extract_filename_from_url(url: str) -> str:
    """Извлекает имя файла с расширением из пути URL (игнорируя конечные сегменты API вроде /download)."""
    raw_url = str(url or "").strip()
    if not raw_url:
        return ""
    path = urllib.parse.urlsplit(raw_url).path or ""
    last_seg = urllib.parse.unquote(path.rstrip("/").split("/")[-1]).strip()
    if not last_seg or last_seg in (".", ".."):
        return ""
    last_seg = last_seg.replace("\\", "/").split("/")[-1].strip()
    if not last_seg or last_seg in (".", ".."):
        return ""
    stem, ext = split_ebook_ext(last_seg)
    if ext and stem:
        return last_seg
    if _URL_EXT_RE.search(last_seg) and not last_seg.startswith("."):
        return last_seg
    return ""


def get_book_original_filename(book: RemoteBook, fmt: str = "") -> str:
    """Возвращает известное исходное имя файла книги (из метаданных провайдера, локального пути или URL)."""
    norm_fmt = str(fmt or "").strip().lower().lstrip(".")
    extra = _parse_extra_dict(book.extra_json)
    orig_map = extra.get("original_filenames")
    if isinstance(orig_map, dict) and orig_map:
        if norm_fmt:
            for cand_fmt in expand_equivalent_formats(norm_fmt):
                val = str(orig_map.get(cand_fmt) or "").strip()
                if val:
                    return val
        else:
            for val in orig_map.values():
                sval = str(val or "").strip()
                if sval:
                    return sval
    if book.local_path:
        base = os.path.basename(str(book.local_path).strip())
        if base:
            return base
    if book.download_urls:
        if norm_fmt:
            for cand_fmt in expand_equivalent_formats(norm_fmt):
                url = book.download_urls.get(cand_fmt)
                if url:
                    from_url = extract_filename_from_url(url)
                    if from_url:
                        return from_url
        else:
            for url in book.download_urls.values():
                from_url = extract_filename_from_url(url)
                if from_url:
                    return from_url
    return ""


def _extract_original_stem(original_filename: str | None) -> str:
    raw = str(original_filename or "").strip()
    if not raw:
        return ""
    base = raw.replace("\\", "/").split("/")[-1].strip()
    if not base or base in (".", ".."):
        return ""
    stem, _ext = split_ebook_ext(base)
    return stem.strip()


def normalize_ebook_ext(ext_or_format: str) -> str:
    """Нормализует расширение книги к виду '.fb2', '.fb2.zip', '.epub'."""
    clean = str(ext_or_format or "").strip().lower().lstrip(".")
    if not clean:
        return ".fb2"
    return f".{clean}"


def render_book_relative_path(
    book: RemoteBook,
    ext_or_format: str = "fb2",
    *,
    path_template: str = DEFAULT_PATH_TEMPLATE,
    filename_mode: str = "template",
    filename_tokens: Sequence[dict] | None = None,
    original_filename: str | None = None,
    app_filename_mode: str = "",
) -> tuple[list[str], str, str]:
    """Вычисляет (подпапки, имя_файла_без_расширения, расширение) для книги."""
    ext = normalize_ebook_ext(ext_or_format)
    fmt_clean = ext.lstrip(".")

    if filename_mode == FILENAME_MODE_ORIGINAL:
        stem_raw = _extract_original_stem(original_filename) or book.title or book.remote_id or "book"
        stem = _sanitize_fs_component(stem_raw, fallback="book", max_len=120)
        return [], stem, ext

    ok, _ = validate_path_template(path_template)
    tpl = path_template if ok else DEFAULT_PATH_TEMPLATE
    values = _build_template_values(book, ext_format=fmt_clean)

    raw_segments = [seg.strip() for seg in tpl.replace("\\", "/").split("/") if seg.strip()]
    dir_tpls = raw_segments[:-1]
    file_tpl = raw_segments[-1] if raw_segments else "{title}"

    sub_parts: list[str] = []
    for seg_tpl in dir_tpls:
        rendered = _render_segment(seg_tpl, values)
        if not rendered:
            # Если плейсхолдер {author} пуст — подставляем понятную папку, а пустую серию пропускаем
            if "{author" in seg_tpl.lower():
                rendered = "Unknown Author"
            else:
                continue
        sub_parts.append(_sanitize_fs_component(rendered, fallback="Unknown", max_len=96))

    if filename_mode == FILENAME_MODE_SETTINGS and str(app_filename_mode or "").strip().lower() == "keep":
        stem_raw = _extract_original_stem(original_filename) or book.title or book.remote_id or "book"
    elif filename_mode == FILENAME_MODE_SETTINGS and filename_tokens:
        stem_raw = render_filename_from_tokens(filename_tokens, book.to_organizer_meta(), fmt_clean)
    else:
        stem_raw = _render_segment(file_tpl, values)
        if not stem_raw:
            stem_raw = book.title or book.remote_id or "book"
    stem = _sanitize_fs_component(stem_raw, fallback="book", max_len=120)
    return sub_parts, stem, ext


def build_book_target_path(
    book: RemoteBook,
    root_dir: str,
    ext_or_format: str = "fb2",
    *,
    path_template: str = DEFAULT_PATH_TEMPLATE,
    filename_mode: str = "template",
    filename_tokens: Sequence[dict] | None = None,
    original_filename: str | None = None,
    app_filename_mode: str = "",
    platform_name: str | None = None,
    max_path: int = WIN_SAFE_PATH_LIMIT,
) -> str:
    """Строит полный безопасный путь назначения внутри root_dir с учётом Windows MAX_PATH."""
    abs_root = os.path.abspath(root_dir)
    sub_parts, stem, ext = render_book_relative_path(
        book,
        ext_or_format=ext_or_format,
        path_template=path_template,
        filename_mode=filename_mode,
        filename_tokens=filename_tokens,
        original_filename=original_filename,
        app_filename_mode=app_filename_mode,
    )
    fitted_parts, fitted_stem, _ = fit_windows_path(
        abs_root,
        sub_parts,
        stem,
        ext,
        max_path=max_path,
        platform_name=platform_name,
    )
    target_dir = os.path.join(abs_root, *fitted_parts) if fitted_parts else abs_root
    candidate = os.path.join(target_dir, f"{fitted_stem}{ext}")
    ensure_within_dir(abs_root, candidate, error_message=f"Target book path escapes root directory: {candidate}")
    return os.path.abspath(candidate)


def resolve_non_colliding_path(
    candidate_path: str,
    root_dir: str,
    *,
    platform_name: str | None = None,
    max_path: int = WIN_SAFE_PATH_LIMIT,
) -> str:
    """Если candidate_path уже занят, подбирает свободное имя с суффиксом ' (2)', соблюдая MAX_PATH."""
    abs_root = os.path.abspath(root_dir)
    abs_cand = os.path.abspath(candidate_path)
    ensure_within_dir(abs_root, abs_cand)
    if not os.path.exists(abs_cand):
        return abs_cand

    parent = os.path.dirname(abs_cand)
    stem, ext = split_ebook_ext(os.path.basename(abs_cand))
    idx = 2
    while True:
        suffix = f" ({idx})"
        _, fitted_stem, _ = fit_windows_path(
            parent,
            (),
            stem,
            f"{suffix}{ext}",
            max_path=max_path,
            platform_name=platform_name,
        )
        next_path = os.path.join(parent, f"{fitted_stem}{suffix}{ext}")
        ensure_within_dir(abs_root, next_path)
        if not os.path.exists(next_path):
            return os.path.abspath(next_path)
        idx += 1
