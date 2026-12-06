import atexit
import os
import re
import shutil
import stat
import tempfile
import xml.etree.ElementTree as ET
import zipfile
from dataclasses import dataclass

from core.fb2.cleaner_rules import load_cleaner_rules
from core.fb2.common import MAX_FB2_XML_BYTES, logger
from core.fb2.diagnostics import _NOTES_BODY_NAMES, refresh_book_warnings
from core.fb2.xml_io import (
    MAX_FB2_ARCHIVE_TOTAL_BYTES,
    _find_title_info,
    _get_root_ns_uri,
    _local_tag,
    _parse_fb2_root,
    _qtag,
    _read_zip_entry_limited,
)
from core.fs_utils import atomic_replace
from core.zip_security import ZipReadBudget, validate_zip_entries_count

_SESSION_CLEAN_DIR = ""
_WS_RE = re.compile(r"\s+")
_CONTENT_TAGS = frozenset({"p", "poem", "cite", "image", "table", "section", "epigraph"})


@dataclass(frozen=True)
class CleanerMatch:
    """Найденный фрагмент спама или рекламного блока в структуре FB2."""

    match_id: str
    rule_id: str
    rule_name: str
    category: str
    scope: str          # "section" | "paragraph" | "annotation"
    position: str       # "head" | "tail" | "body"
    confidence: str     # "high" | "medium"
    preview_text: str
    context_before: str
    context_after: str
    char_count: int
    paragraph_count: int
    element_path: tuple[int, ...]


def _normalize_text(text):
    return _WS_RE.sub(" ", (text or "")).strip()


def _element_plain_text(el):
    return _normalize_text("".join(el.itertext()))


def _truncate(text, limit=320):
    t = _normalize_text(text)
    if len(t) <= limit:
        return t
    return t[: limit - 1].rstrip() + "…"


def _find_main_body_with_index(root):
    """Возвращает (child_index, body_el) для основного <body> книги, пропуская notes/comments."""
    first_body = None
    for idx, ch in enumerate(root):
        if _local_tag(ch) != "body":
            continue
        if first_body is None:
            first_body = (idx, ch)
        bname = (ch.attrib.get("name") or "").strip().lower()
        if bname not in _NOTES_BODY_NAMES:
            return idx, ch
    return first_body if first_body is not None else (None, None)


def _find_annotation_with_path(root):
    """Возвращает (path_tuple, annotation_el) внутри <description>/<title-info>."""
    for d_idx, d_el in enumerate(root):
        if _local_tag(d_el) != "description":
            continue
        for ti_idx, ti_el in enumerate(d_el):
            if _local_tag(ti_el) != "title-info":
                continue
            for a_idx, a_el in enumerate(ti_el):
                if _local_tag(a_el) == "annotation":
                    return (d_idx, ti_idx, a_idx), a_el
    return None, None


def _collect_leaf_or_candidate_sections(parent_el, parent_path):
    """Собирает секции в порядке чтения (глубина вложенности сохранена через path)."""
    out = []
    for idx, ch in enumerate(parent_el):
        if _local_tag(ch) != "section":
            continue
        sec_path = parent_path + (idx,)
        child_secs = [c for c in ch if _local_tag(c) == "section"]
        if not child_secs:
            out.append((sec_path, ch))
        else:
            out.extend(_collect_leaf_or_candidate_sections(ch, sec_path))
    return out


def _section_text_summary(sec_el):
    """Возвращает (full_text, preview_text, paragraph_count) для секции."""
    lines = []
    p_count = 0
    for ch in sec_el.iter():
        tag = _local_tag(ch)
        if tag in ("p", "v", "subtitle"):
            txt = _element_plain_text(ch)
            if txt:
                lines.append(txt)
            if tag == "p":
                p_count += 1
    full_text = "\n".join(lines)
    preview = "\n".join(lines[:10])
    if len(lines) > 10:
        preview += "\n…"
    return full_text, preview, max(p_count, 1 if full_text else 0)


def _position_matches(rule_pos, actual_pos):
    if rule_pos == "any":
        return True
    return rule_pos == actual_pos


def _classify_index_position(idx, total, head_window=2, tail_window=2):
    if total <= 0:
        return "body"
    is_head = idx < head_window
    is_tail = idx >= max(0, total - tail_window)
    if is_tail and not is_head:
        return "tail"
    if is_head and not is_tail:
        return "head"
    if is_head and is_tail:
        # В короткой книге (1–2 секции) считаем первую секцию head, последнюю tail
        return "tail" if idx == total - 1 and total > 1 else "head"
    return "body"


def scan_fb2_for_spam(xml_bytes, rules=None, *, root=None, lang="ru"):
    """Выполняет dry-run сканирование FB2 на спам-секции, рекламные абзацы и спам в аннотации."""
    if root is None:
        if not xml_bytes:
            return []
        root = _parse_fb2_root(xml_bytes)
    if root is None:
        return []

    active_rules = [r for r in (rules if rules is not None else load_cleaner_rules()) if r.enabled]
    if not active_rules:
        return []

    sec_rules = [r for r in active_rules if r.scope == "section"]
    para_rules = [r for r in active_rules if r.scope == "paragraph"]
    anno_rules = [r for r in active_rules if r.scope == "annotation"]

    matches = []
    matched_section_paths = set()
    seq_counter = 0

    def _next_id():
        nonlocal seq_counter
        seq_counter += 1
        return f"m{seq_counter}"

    # 1. Аннотация
    if anno_rules:
        anno_path, anno_el = _find_annotation_with_path(root)
        if anno_el is not None and anno_path is not None:
            anno_ps = [(idx, ch) for idx, ch in enumerate(anno_el) if _local_tag(ch) == "p"]
            total_ap = len(anno_ps)
            for pos_i, (child_idx, p_el) in enumerate(anno_ps):
                txt = _element_plain_text(p_el)
                if not txt:
                    continue
                actual_pos = _classify_index_position(pos_i, total_ap, head_window=2, tail_window=2)
                for rule in anno_rules:
                    if len(txt) > rule.max_chars:
                        continue
                    if not _position_matches(rule.position, actual_pos):
                        continue
                    if rule.compiled.search(txt):
                        ctx_before = _truncate(_element_plain_text(anno_ps[pos_i - 1][1]), 180) if pos_i > 0 else ""
                        ctx_after = (
                            _truncate(_element_plain_text(anno_ps[pos_i + 1][1]), 180)
                            if pos_i + 1 < total_ap
                            else ""
                        )
                        matches.append(
                            CleanerMatch(
                                match_id=_next_id(),
                                rule_id=rule.id,
                                rule_name=rule.localized_name(lang),
                                category=rule.category,
                                scope="annotation",
                                position=actual_pos,
                                confidence=rule.confidence,
                                preview_text=_truncate(txt, 600),
                                context_before=ctx_before,
                                context_after=ctx_after,
                                char_count=len(txt),
                                paragraph_count=1,
                                element_path=anno_path + (child_idx,),
                            )
                        )
                        break

    # 2. Основное тело (секции и абзацы)
    body_idx, main_body = _find_main_body_with_index(root)
    if main_body is None or body_idx is None:
        return matches

    sections = _collect_leaf_or_candidate_sections(main_body, (body_idx,))
    total_secs = len(sections)

    if sec_rules and sections:
        sec_summaries = [_section_text_summary(sec_el) for _, sec_el in sections]
        for s_idx, (sec_path, _sec_el) in enumerate(sections):
            full_txt, preview_txt, p_cnt = sec_summaries[s_idx]
            if not full_txt:
                continue
            char_cnt = len(full_txt)
            # Допускаем совпадение как с head, так и с tail для книги из 1 секции — но только если она короткая
            pos_candidates = set()
            if s_idx < 2:
                pos_candidates.add("head")
            if s_idx >= max(0, total_secs - 2):
                pos_candidates.add("tail")
            actual_pos = _classify_index_position(s_idx, total_secs, head_window=2, tail_window=2)
            for rule in sec_rules:
                if char_cnt > rule.max_chars or p_cnt > rule.max_paragraphs:
                    continue
                if rule.position != "any" and rule.position not in pos_candidates:
                    continue
                if rule.compiled.search(full_txt):
                    ctx_before = _truncate(sec_summaries[s_idx - 1][0], 220) if s_idx > 0 else ""
                    ctx_after = _truncate(sec_summaries[s_idx + 1][0], 220) if s_idx + 1 < total_secs else ""
                    matches.append(
                        CleanerMatch(
                            match_id=_next_id(),
                            rule_id=rule.id,
                            rule_name=rule.localized_name(lang),
                            category=rule.category,
                            scope="section",
                            position=actual_pos,
                            confidence=rule.confidence,
                            preview_text=_truncate(preview_txt, 900),
                            context_before=ctx_before,
                            context_after=ctx_after,
                            char_count=char_cnt,
                            paragraph_count=p_cnt,
                            element_path=sec_path,
                        )
                    )
                    matched_section_paths.add(sec_path)
                    break

    if para_rules and sections:
        # Собираем абзацы всех несматченных секций для определения глобального head/tail и контекста
        para_records = []
        for sec_path, sec_el in sections:
            if sec_path in matched_section_paths:
                continue
            direct_ps = [(c_idx, ch) for c_idx, ch in enumerate(sec_el) if _local_tag(ch) == "p"]
            sec_p_total = len(direct_ps)
            for local_i, (c_idx, p_el) in enumerate(direct_ps):
                txt = _element_plain_text(p_el)
                if not txt:
                    continue
                para_records.append((sec_path + (c_idx,), txt, local_i, sec_p_total))

        total_ps = len(para_records)
        for g_idx, (p_path, txt, local_i, sec_p_total) in enumerate(para_records):
            char_cnt = len(txt)
            pos_candidates = set()
            if g_idx < 6 or local_i < 2:
                pos_candidates.add("head")
            if g_idx >= max(0, total_ps - 6) or local_i >= max(0, sec_p_total - 2):
                pos_candidates.add("tail")
            actual_pos = _classify_index_position(g_idx, total_ps, head_window=6, tail_window=6)
            for rule in para_rules:
                if char_cnt > rule.max_chars:
                    continue
                if rule.position != "any" and rule.position not in pos_candidates:
                    continue
                if rule.compiled.search(txt):
                    ctx_before = _truncate(para_records[g_idx - 1][1], 180) if g_idx > 0 else ""
                    ctx_after = _truncate(para_records[g_idx + 1][1], 180) if g_idx + 1 < total_ps else ""
                    matches.append(
                        CleanerMatch(
                            match_id=_next_id(),
                            rule_id=rule.id,
                            rule_name=rule.localized_name(lang),
                            category=rule.category,
                            scope="paragraph",
                            position=actual_pos,
                            confidence=rule.confidence,
                            preview_text=_truncate(txt, 600),
                            context_before=ctx_before,
                            context_after=ctx_after,
                            char_count=char_cnt,
                            paragraph_count=1,
                            element_path=p_path,
                        )
                    )
                    break

    return matches


def _resolve_parent_and_child(root, path):
    if not path:
        return None, None
    parent = root
    for idx in path[:-1]:
        if idx < 0 or idx >= len(parent):
            return None, None
        parent = parent[idx]
    last_idx = path[-1]
    if last_idx < 0 or last_idx >= len(parent):
        return None, None
    return parent, parent[last_idx]


def _collect_image_href_ids(el):
    refs = set()
    if el is None:
        return refs
    for node in el.iter():
        if _local_tag(node) != "image":
            continue
        for ak, av in node.attrib.items():
            if ak.endswith("href") and isinstance(av, str) and av.startswith("#"):
                ref_id = av[1:].strip()
                if ref_id:
                    refs.add(ref_id)
    return refs


def _is_prefix_path(prefix, full):
    return len(prefix) < len(full) and full[: len(prefix)] == prefix


def _prune_empty_sections(body_el):
    """Удаляет секции, ставшие полностью пустыми после удаления их абзацев, сохраняя хотя бы 1 секцию."""
    removed = 0

    def _has_meaningful_content(sec_el):
        for ch in sec_el:
            tag = _local_tag(ch)
            if tag in _CONTENT_TAGS:
                if tag == "section":
                    if _has_meaningful_content(ch):
                        return True
                else:
                    return True
        return False

    def _walk(parent_el, is_body=False):
        nonlocal removed
        for ch in list(parent_el):
            if _local_tag(ch) != "section":
                continue
            _walk(ch, is_body=False)
            if not _has_meaningful_content(ch):
                if is_body:
                    remaining_secs = sum(1 for s in parent_el if _local_tag(s) == "section")
                    if remaining_secs <= 1:
                        continue
                parent_el.remove(ch)
                removed += 1

    _walk(body_el, is_body=True)
    return removed


def apply_spam_cleanup(
    xml_bytes,
    selected_match_ids,
    rules=None,
    *,
    matches=None,
    remove_orphan_binaries=True,
    lang="ru",
):
    """Удаляет выбранные совпадения спама из FB2 XML и возвращает (new_xml_bytes, stats)."""
    if not xml_bytes:
        raise ValueError("Empty FB2 XML")
    root = _parse_fb2_root(xml_bytes)
    if root is None:
        raise RuntimeError("Failed to parse FB2 XML for cleaning")

    selected_set = set(selected_match_ids or ())
    if not selected_set:
        return xml_bytes, {
            "removed_sections": 0,
            "removed_paragraphs": 0,
            "removed_annotation_paragraphs": 0,
            "removed_orphan_binaries": 0,
            "pruned_empty_sections": 0,
            "total_removed": 0,
            "old_size": len(xml_bytes),
            "new_size": len(xml_bytes),
        }

    if matches is None:
        matches = scan_fb2_for_spam(xml_bytes, rules=rules, root=root, lang=lang)

    chosen = [m for m in matches if m.match_id in selected_set]
    if not chosen:
        return xml_bytes, {
            "removed_sections": 0,
            "removed_paragraphs": 0,
            "removed_annotation_paragraphs": 0,
            "removed_orphan_binaries": 0,
            "pruned_empty_sections": 0,
            "total_removed": 0,
            "old_size": len(xml_bytes),
            "new_size": len(xml_bytes),
        }

    # Исключаем дочерние совпадения, если их родительский элемент уже выбран к удалению
    all_paths = [m.element_path for m in chosen]
    effective = [
        m for m in chosen
        if not any(_is_prefix_path(other_p, m.element_path) for other_p in all_paths)
    ]

    # Сортируем в обратном порядке путей, чтобы индексы в родителях не смещались при удалении
    effective.sort(key=lambda m: m.element_path, reverse=True)

    removed_image_refs = set()
    removed_sections = 0
    removed_paragraphs = 0
    removed_anno_paragraphs = 0

    for m in effective:
        parent, child = _resolve_parent_and_child(root, m.element_path)
        if parent is None or child is None:
            continue
        removed_image_refs.update(_collect_image_href_ids(child))
        parent.remove(child)
        if m.scope == "section":
            removed_sections += 1
        elif m.scope == "annotation":
            removed_anno_paragraphs += 1
        else:
            removed_paragraphs += 1

    # Подчищаем опустевшие секции и пустую аннотацию
    pruned_empty_sections = 0
    _b_idx, main_body = _find_main_body_with_index(root)
    if main_body is not None:
        pruned_empty_sections = _prune_empty_sections(main_body)

    ti, ns_uri = _find_title_info(root)
    if ti is not None:
        anno_el = ti.find(_qtag(ns_uri, "annotation"))
        if anno_el is not None and len(anno_el) == 0 and not (anno_el.text or "").strip():
            ti.remove(anno_el)

    # Удаляем бинарники, на которые ссылались только удалённые элементы
    removed_orphan_binaries = 0
    if remove_orphan_binaries and removed_image_refs:
        remaining_refs = set()
        for ch in root:
            if _local_tag(ch) != "binary":
                remaining_refs.update(_collect_image_href_ids(ch))
        orphan_ids = removed_image_refs - remaining_refs
        if orphan_ids:
            root_ns = _get_root_ns_uri(root)
            for bin_el in list(root.findall(_qtag(root_ns, "binary"))):
                bid = (bin_el.attrib.get("id") or "").strip()
                if bid and bid in orphan_ids:
                    root.remove(bin_el)
                    removed_orphan_binaries += 1

    cleaned_bytes = ET.tostring(root, encoding="utf-8", xml_declaration=True)
    total_removed = removed_sections + removed_paragraphs + removed_anno_paragraphs
    stats = {
        "removed_sections": removed_sections,
        "removed_paragraphs": removed_paragraphs,
        "removed_annotation_paragraphs": removed_anno_paragraphs,
        "removed_orphan_binaries": removed_orphan_binaries,
        "pruned_empty_sections": pruned_empty_sections,
        "total_removed": total_removed,
        "old_size": len(xml_bytes),
        "new_size": len(cleaned_bytes),
    }
    return cleaned_bytes, stats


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
    if not src_path.lower().endswith((".fb2", ".zip")):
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
