"""Встроенный импортёр TXT и Markdown (.md) -> FB2 2.1 XML + фасад совместимости для DOCX."""

from __future__ import annotations

import io
import os
import re
import stat
import tempfile
import xml.etree.ElementTree as ET

from core.doc_common import (
    _MAX_TEXT_FILE_BYTES as _MAX_TEXT_FILE_BYTES,
)
from core.doc_common import (
    DocImportError as DocImportError,
)
from core.doc_common import (
    _append_notes_and_binaries as _append_notes_and_binaries,
)
from core.doc_common import (
    _append_text_to_fb2_el as _append_text_to_fb2_el,
)
from core.doc_common import (
    _build_fb2_shell as _build_fb2_shell,
)
from core.doc_common import (
    _decode_text_bytes as _decode_text_bytes,
)
from core.doc_common import (
    _infer_author_title_from_filename as _infer_author_title_from_filename,
)
from core.doc_common import (
    _read_text_file_limited as _read_text_file_limited,
)
from core.docx_importer import (
    _CP_NS as _CP_NS,
)
from core.docx_importer import (
    _DC_NS as _DC_NS,
)
from core.docx_importer import (
    _DCTERMS_NS as _DCTERMS_NS,
)
from core.docx_importer import (
    _R_NS as _R_NS,
)
from core.docx_importer import (
    _W_NS as _W_NS,
)
from core.docx_importer import (
    docx_to_fb2_bytes as docx_to_fb2_bytes,
)
from core.docx_importer import (
    save_docx_metadata_to_source as save_docx_metadata_to_source,
)
from core.epub_importer import (
    _IMAGE_MIMES,
    _SAFE_ID_RE,
    _clean_text,
    _convert_image_for_fb2,
    _fb2_tag,
    _join_person_name,
    _split_person_name,
)
from core.fb2.common import XLINK_NS, logger
from core.fb2.xml_io import serialize_fb2_root
from core.fb2_genres import normalize_genre_list
from core.fs_utils import atomic_replace

_MAX_MD_SINGLE_IMAGE_BYTES = 16 * 1024 * 1024
_MAX_MD_TOTAL_IMAGES_BYTES = 64 * 1024 * 1024

_TXT_HEADING_RE = re.compile(
    r"^(?:(?:глава|часть|книга|том|раздел|пролог|эпилог|введение|заключение|"
    r"chapter|part|book|prologue|epilogue|introduction)\b[^\n]{0,120}|"
    r"[IVXLCDM]{1,7}\.?(?:\s+[^\n]{1,100})?)$",
    re.IGNORECASE,
)
_MD_HEADING_RE = re.compile(r"^(#{1,6})\s+(.+?)\s*#*\s*$")
_MD_HR_RE = re.compile(r"^\s*(?:[-*_]\s*){3,}$")
_MD_UL_RE = re.compile(r"^\s*[-*+]\s+(.+)$")
_MD_OL_RE = re.compile(r"^\s*(\d+)[.)]\s+(.+)$")
_MD_FOOTNOTE_DEF_RE = re.compile(r"^\[\^([^\]]+)\]:\s*(.+)$")
_MD_IMG_ONLY_RE = re.compile(r"^\s*!\[([^\]]*)\]\(([^)\s]+)(?:\s+\"[^\"]*\")?\)\s*$")
_MD_INLINE_TOKEN_RE = re.compile(
    r"(\*\*[^*]+?\*\*|__[^_]+?__|~~[^~]+?~~|`[^`]+?`|\*[^*\n]+?\*|_[^_\n]+?_|"
    r"\[\^[^\]]+\]|\[[^\]]+\]\([^)]+\))"
)


def _create_frontmatter_yaml():
    from ruamel.yaml import YAML

    yaml = YAML(typ="rt")
    yaml.preserve_quotes = True
    yaml.allow_unicode = True
    yaml.default_flow_style = False
    yaml.width = 4096
    return yaml


def _split_yaml_frontmatter_raw(text: str) -> tuple[str | None, str]:
    """Отделяет сырой YAML frontmatter (между ---) от тела Markdown."""
    if not text.startswith("---\n"):
        return None, text
    end_idx = text.find("\n---\n", 4)
    if end_idx == -1:
        if text.endswith("\n---"):
            return text[4:len(text) - 4], ""
        return None, text
    return text[4:end_idx], text[end_idx + 5:]


def _load_yaml_frontmatter_mapping(raw_fm: str | None):
    """Загружает YAML frontmatter в CommentedMap с сохранением кастомных ключей, типов и комментариев."""
    from ruamel.yaml.comments import CommentedMap

    if not raw_fm:
        return CommentedMap()
    try:
        yaml = _create_frontmatter_yaml()
        loaded = yaml.load(io.StringIO(raw_fm))
        if isinstance(loaded, CommentedMap):
            return loaded
        if isinstance(loaded, dict):
            cmap = CommentedMap()
            for k, v in loaded.items():
                cmap[k] = v
            return cmap
    except Exception as e:
        logger.debug("Не удалось разобрать YAML frontmatter через ruamel.yaml, используется fallback: %s", e)
    fallback = CommentedMap()
    for line in raw_fm.splitlines():
        if ":" not in line or line.lstrip().startswith("#"):
            continue
        k, v = line.split(":", 1)
        key = k.strip()
        val = v.strip().strip('"').strip("'").strip()
        if key and val:
            fallback[key] = val
    return fallback


def _parse_yaml_frontmatter(text: str) -> tuple[dict[str, str], str]:
    """Разбирает YAML frontmatter в начале Markdown-файла в плоский словарь строк."""
    raw_fm, body = _split_yaml_frontmatter_raw(text)
    if raw_fm is None:
        return {}, text
    fm_map = _load_yaml_frontmatter_mapping(raw_fm)
    meta: dict[str, str] = {}
    for raw_k, raw_v in fm_map.items():
        key = str(raw_k).strip().lower()
        if not key or raw_v is None:
            continue
        if isinstance(raw_v, (list, tuple)):
            val = ", ".join(str(x).strip() for x in raw_v if str(x).strip())
        else:
            val = str(raw_v).strip()
        if val:
            meta[key] = val
    return meta, body


def _append_md_inline(
    target: ET.Element,
    text: str,
    note_map: dict[str, str],
) -> None:
    pos = 0
    for m in _MD_INLINE_TOKEN_RE.finditer(text):
        if m.start() > pos:
            _append_text_to_fb2_el(target, text[pos:m.start()])
        tok = m.group(0)
        if (tok.startswith("**") and tok.endswith("**")) or (tok.startswith("__") and tok.endswith("__")):
            ET.SubElement(target, _fb2_tag("strong")).text = tok[2:-2]
        elif tok.startswith("~~") and tok.endswith("~~"):
            ET.SubElement(target, _fb2_tag("strikethrough")).text = tok[2:-2]
        elif tok.startswith("`") and tok.endswith("`"):
            ET.SubElement(target, _fb2_tag("code")).text = tok[1:-1]
        elif (tok.startswith("*") and tok.endswith("*")) or (tok.startswith("_") and tok.endswith("_")):
            ET.SubElement(target, _fb2_tag("emphasis")).text = tok[1:-1]
        elif tok.startswith("[^") and tok.endswith("]"):
            nid = tok[2:-1].strip()
            if nid in note_map:
                a_el = ET.SubElement(
                    target,
                    _fb2_tag("a"),
                    {f"{{{XLINK_NS}}}href": f"#{note_map[nid]}", "type": "note"},
                )
                a_el.text = f"[{nid}]"
            else:
                _append_text_to_fb2_el(target, tok)
        elif tok.startswith("[") and "](" in tok and tok.endswith(")"):
            label = tok[1:tok.index("](")]
            _append_text_to_fb2_el(target, label)
        pos = m.end()
    if pos < len(text):
        _append_text_to_fb2_el(target, text[pos:])


def md_to_fb2_bytes(filepath: str) -> bytes:
    """Конвертирует Markdown (.md) в FB2 2.1 XML (YAML frontmatter, заголовки, списки, таблицы, сноски, картинки)."""
    raw_text = _read_text_file_limited(filepath)
    fm, body_text = _parse_yaml_frontmatter(raw_text)

    fallback_authors, fallback_title = _infer_author_title_from_filename(filepath)
    title = fm.get("title") or fallback_title
    authors = [_split_person_name(fm["author"])] if fm.get("author") else fallback_authors
    genres = normalize_genre_list([g.strip() for g in re.split(r"[;,]", fm.get("genres") or fm.get("tags") or "") if g.strip()])
    lang = fm.get("lang") or fm.get("language") or "ru"
    annotation = fm.get("description") or fm.get("annotation") or ""
    series = fm.get("series") or ""
    series_num = fm.get("series_index") or fm.get("num") or ""

    # Предварительно собираем определения сносок [^id]: ...
    lines = body_text.splitlines()
    raw_footnotes: dict[str, list[str]] = {}
    clean_lines: list[str] = []
    for ln in lines:
        m_fn = _MD_FOOTNOTE_DEF_RE.match(ln)
        if m_fn:
            raw_footnotes.setdefault(m_fn.group(1).strip(), []).append(m_fn.group(2).strip())
        else:
            clean_lines.append(ln)

    note_map: dict[str, str] = {}
    footnotes: dict[str, tuple[str, list[str]]] = {}
    for idx, (orig_id, paras) in enumerate(raw_footnotes.items(), start=1):
        fb2_id = f"md_note_{idx}"
        note_map[orig_id] = fb2_id
        footnotes[fb2_id] = (orig_id, paras)

    fb2, body = _build_fb2_shell(
        title=title,
        authors=authors,
        genres=genres,
        lang=lang,
        annotation=annotation,
        series=series,
        series_num=series_num,
        program_used="FBC GUI Markdown Importer",
    )

    base_dir = os.path.dirname(os.path.abspath(filepath))
    binaries: dict[str, tuple[str, bytes]] = {}
    total_img_bytes = 0

    def _register_local_img(href: str) -> str:
        nonlocal total_img_bytes
        clean_href = href.strip()
        if not clean_href or clean_href.startswith(("http://", "https://", "data:")):
            return ""
        cand = os.path.realpath(os.path.join(base_dir, clean_href))
        real_base = os.path.realpath(base_dir)
        try:
            if os.path.commonpath([cand, real_base]) != real_base:
                return ""
        except ValueError:
            return ""
        if not os.path.isfile(cand):
            return ""
        file_size = os.path.getsize(cand)
        if file_size > _MAX_MD_SINGLE_IMAGE_BYTES:
            return ""
        if total_img_bytes + file_size > _MAX_MD_TOTAL_IMAGES_BYTES:
            logger.warning(
                "Пропущено изображение '%s': превышен совокупный лимит встроенных изображений (%d байт)",
                clean_href,
                _MAX_MD_TOTAL_IMAGES_BYTES,
            )
            return ""
        ext = os.path.splitext(cand)[1].lower()
        mime = _IMAGE_MIMES.get(ext, "")
        if not mime or mime == "image/svg+xml":
            return ""
        with open(cand, "rb") as fh:
            raw_img = fh.read(_MAX_MD_SINGLE_IMAGE_BYTES + 1)
        if len(raw_img) > _MAX_MD_SINGLE_IMAGE_BYTES:
            return ""
        conv_bytes, conv_mime = _convert_image_for_fb2(raw_img, mime)
        if total_img_bytes + len(conv_bytes) > _MAX_MD_TOTAL_IMAGES_BYTES:
            logger.warning(
                "Пропущено изображение '%s': превышен совокупный лимит встроенных изображений (%d байт)",
                clean_href,
                _MAX_MD_TOTAL_IMAGES_BYTES,
            )
            return ""
        total_img_bytes += len(conv_bytes)
        bid = _SAFE_ID_RE.sub("_", os.path.basename(cand))
        if not bid or not bid[0].isalpha():
            bid = f"img_{len(binaries) + 1}_{bid}"
        while bid in binaries:
            bid = f"img_{len(binaries) + 1}_{bid}"
        binaries[bid] = (conv_mime, conv_bytes)
        return bid

    cur_sec = ET.SubElement(body, _fb2_tag("section"))
    i = 0
    n = len(clean_lines)
    in_code = False
    para_buf: list[str] = []

    def _flush_para() -> None:
        if not para_buf:
            return
        joined = " ".join(s.strip() for s in para_buf if s.strip())
        para_buf.clear()
        if joined:
            p_el = ET.SubElement(cur_sec, _fb2_tag("p"))
            _append_md_inline(p_el, joined, note_map)

    while i < n:
        ln = clean_lines[i]
        stripped = ln.strip()

        if stripped.startswith("```"):
            _flush_para()
            in_code = not in_code
            i += 1
            continue
        if in_code:
            if ln.rstrip():
                p_el = ET.SubElement(cur_sec, _fb2_tag("p"))
                ET.SubElement(p_el, _fb2_tag("code")).text = ln.rstrip()
            i += 1
            continue

        if not stripped:
            _flush_para()
            i += 1
            continue

        m_h = _MD_HEADING_RE.match(stripped)
        if m_h:
            _flush_para()
            lvl = len(m_h.group(1))
            htxt = _clean_text(m_h.group(2))
            if lvl <= 2:
                if len(cur_sec) > 0:
                    cur_sec = ET.SubElement(body, _fb2_tag("section"))
                t_el = ET.SubElement(cur_sec, _fb2_tag("title"))
                ET.SubElement(t_el, _fb2_tag("p")).text = htxt
            else:
                ET.SubElement(cur_sec, _fb2_tag("subtitle")).text = htxt
            i += 1
            continue

        if _MD_HR_RE.match(stripped):
            _flush_para()
            ET.SubElement(cur_sec, _fb2_tag("empty-line"))
            i += 1
            continue

        m_img = _MD_IMG_ONLY_RE.match(stripped)
        if m_img:
            _flush_para()
            bid = _register_local_img(m_img.group(2))
            if bid:
                ET.SubElement(cur_sec, _fb2_tag("image"), {f"{{{XLINK_NS}}}href": f"#{bid}"})
            i += 1
            continue

        if stripped.startswith(">"):
            _flush_para()
            cite_el = ET.SubElement(cur_sec, _fb2_tag("cite"))
            while i < n and clean_lines[i].strip().startswith(">"):
                qtxt = clean_lines[i].strip().lstrip(">").strip()
                if qtxt:
                    p_el = ET.SubElement(cite_el, _fb2_tag("p"))
                    _append_md_inline(p_el, qtxt, note_map)
                i += 1
            if len(cite_el) == 0:
                cur_sec.remove(cite_el)
            continue

        if stripped.startswith("|") and stripped.endswith("|") and i + 1 < n and "---" in clean_lines[i + 1]:
            _flush_para()
            tbl = ET.SubElement(cur_sec, _fb2_tag("table"))
            row_idx = 0
            while i < n and clean_lines[i].strip().startswith("|"):
                cells = [c.strip() for c in clean_lines[i].strip().strip("|").split("|")]
                if row_idx == 1 and all(set(c) <= set("-: ") for c in cells if c):
                    row_idx += 1
                    i += 1
                    continue
                tr = ET.SubElement(tbl, _fb2_tag("tr"))
                tag = "th" if row_idx == 0 else "td"
                for c in cells:
                    cell_el = ET.SubElement(tr, _fb2_tag(tag))
                    _append_md_inline(cell_el, c, note_map)
                row_idx += 1
                i += 1
            continue

        m_ul = _MD_UL_RE.match(ln)
        if m_ul:
            _flush_para()
            p_el = ET.SubElement(cur_sec, _fb2_tag("p"))
            p_el.text = "• "
            _append_md_inline(p_el, m_ul.group(1).strip(), note_map)
            i += 1
            continue

        m_ol = _MD_OL_RE.match(ln)
        if m_ol:
            _flush_para()
            p_el = ET.SubElement(cur_sec, _fb2_tag("p"))
            p_el.text = f"{m_ol.group(1)}. "
            _append_md_inline(p_el, m_ol.group(2).strip(), note_map)
            i += 1
            continue

        para_buf.append(stripped)
        i += 1

    _flush_para()
    if len(cur_sec) == 0 and len(body) > 1:
        body.remove(cur_sec)
    if len(body) == 0 or (len(body) == 1 and len(body[0]) == 0):
        if len(body) == 0:
            ET.SubElement(body, _fb2_tag("section"))
        ET.SubElement(body[0], _fb2_tag("p")).text = title

    _append_notes_and_binaries(fb2, footnotes, binaries)
    return serialize_fb2_root(fb2)


def save_md_metadata_to_source(md_path: str, meta: dict) -> str:
    """Атомарно сохраняет метаданные в YAML frontmatter в начале .md файла, сохраняя неизвестные ключи."""
    if not md_path or not os.path.isfile(md_path):
        raise FileNotFoundError(f"Markdown file not found: {md_path}")
    raw_text = _read_text_file_limited(md_path)
    raw_fm, body = _split_yaml_frontmatter_raw(raw_text)
    fm_map = _load_yaml_frontmatter_mapping(raw_fm)

    def _find_key(*candidates: str) -> str:
        low_to_orig = {str(k).strip().lower(): k for k in fm_map}
        for cand in candidates:
            if cand in low_to_orig:
                return low_to_orig[cand]
        return candidates[0]

    def _set_or_pop(candidates: tuple[str, ...], value: str) -> None:
        target_key = _find_key(*candidates)
        clean_val = str(value or "").replace("\r\n", "\n").replace("\r", "\n").strip()
        if clean_val:
            fm_map[target_key] = clean_val
        else:
            for cand in candidates:
                for existing in list(fm_map.keys()):
                    if str(existing).strip().lower() == cand:
                        fm_map.pop(existing, None)

    _set_or_pop(("title",), meta.get("title") or "")
    author_str = _join_person_name(meta.get("first", ""), meta.get("mid", ""), meta.get("last", ""))
    _set_or_pop(("author",), author_str)
    _set_or_pop(("series",), meta.get("series") or "")
    _set_or_pop(("series_index", "num"), meta.get("num") or "")
    _set_or_pop(("lang", "language"), meta.get("lang") or "")
    genres = normalize_genre_list(meta.get("genres"))
    _set_or_pop(("genres",), ", ".join(genres) if genres else "")
    _set_or_pop(("description", "annotation"), meta.get("annotation") or "")

    yaml = _create_frontmatter_yaml()
    buf = io.StringIO()
    if len(fm_map) > 0:
        yaml.dump(fm_map, buf)
        dumped = buf.getvalue().rstrip("\n")
        new_content = f"---\n{dumped}\n---\n\n{body.lstrip(chr(10))}"
    else:
        new_content = body.lstrip("\n")

    orig_mode = None
    if os.name != "nt":
        try:
            orig_mode = stat.S_IMODE(os.stat(md_path).st_mode)
        except OSError:
            orig_mode = 0o644

    parent_dir = os.path.dirname(os.path.abspath(md_path)) or "."
    fd, tmp_md = tempfile.mkstemp(prefix=".fbc_save_", suffix=".md", dir=parent_dir)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(new_content)
            fh.flush()
            os.fsync(fh.fileno())
        if orig_mode is not None:
            try:
                os.chmod(tmp_md, orig_mode)
            except OSError:
                pass
        atomic_replace(tmp_md, md_path)
        logger.info("Метаданные сохранены в YAML frontmatter Markdown: %s", md_path)
        return md_path
    except Exception:
        if os.path.exists(tmp_md):
            os.remove(tmp_md)
        raise


def txt_to_fb2_bytes(filepath: str) -> bytes:
    """Конвертирует обычный текстовый файл (.txt) в FB2 2.1 XML с авторазбивкой на главы."""
    raw_text = _read_text_file_limited(filepath)
    authors, title = _infer_author_title_from_filename(filepath)

    fb2, body = _build_fb2_shell(
        title=title,
        authors=authors,
        program_used="FBC GUI TXT Importer",
    )

    # Разбиваем на абзацы: если есть двойные переводы строк — по ним, иначе каждая непустая строка = абзац
    blocks = [b.strip() for b in re.split(r"\n\s*\n+", raw_text) if b.strip()]
    if len(blocks) == 1 and "\n" in blocks[0]:
        blocks = [ln.strip() for ln in blocks[0].splitlines() if ln.strip()]

    cur_sec = ET.SubElement(body, _fb2_tag("section"))
    for blk in blocks:
        single_line = " ".join(ln.strip() for ln in blk.splitlines() if ln.strip())
        if not single_line:
            continue
        if "\n" not in blk and len(single_line) <= 100 and _TXT_HEADING_RE.match(single_line):
            if len(cur_sec) > 0:
                cur_sec = ET.SubElement(body, _fb2_tag("section"))
            t_el = ET.SubElement(cur_sec, _fb2_tag("title"))
            ET.SubElement(t_el, _fb2_tag("p")).text = single_line
        else:
            ET.SubElement(cur_sec, _fb2_tag("p")).text = single_line

    if len(body) == 0 or (len(body) == 1 and len(body[0]) == 0):
        if len(body) == 0:
            ET.SubElement(body, _fb2_tag("section"))
        ET.SubElement(body[0], _fb2_tag("p")).text = title

    return serialize_fb2_root(fb2)
