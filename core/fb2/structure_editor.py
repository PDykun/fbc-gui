"""Интерактивный редактор структуры глав (оглавления) FB2 для Инспектора книги."""

from __future__ import annotations

import copy
import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass

from core.fb2.cleaner import (
    _collect_image_href_ids,
    _find_main_body_with_index,
)
from core.fb2.xml_io import (
    _get_root_ns_uri,
    _local_tag,
    _parse_fb2_root,
    _qtag,
    serialize_fb2_root,
)

_WS_RE = re.compile(r"\s+")
_HEADER_TAGS = frozenset({"title", "epigraph", "image", "annotation"})
_PROSE_TAGS = frozenset({"p", "subtitle", "poem", "cite", "table", "empty-line", "image"})
_MAX_UNDO_STEPS = 30


@dataclass(frozen=True)
class TocBlockInfo:
    """Отдельный контентный блок внутри главы (для предпросмотра и выбора точки разбиения)."""

    child_index: int
    tag: str
    preview: str
    is_splittable: bool


@dataclass(frozen=True)
class TocSectionInfo:
    """Узел дерева глав основного <body> FB2."""

    section_id: str
    title: str
    level: int
    paragraph_count: int
    char_count: int
    has_children: bool
    blocks: tuple[TocBlockInfo, ...]
    children: tuple[TocSectionInfo, ...]


def _norm_ws(text: str) -> str:
    return _WS_RE.sub(" ", (text or "")).strip()


def _truncate(text: str, limit: int = 160) -> str:
    clean = _norm_ws(text)
    if len(clean) <= limit:
        return clean
    return clean[: limit - 1].rstrip() + "…"


def _extract_title_text(sec_el: ET.Element) -> str:
    for ch in sec_el:
        if _local_tag(ch) == "title":
            parts = [_norm_ws("".join(p.itertext())) for p in ch if _local_tag(p) == "p"]
            title = " — ".join(p for p in parts if p)
            if title:
                return title
    return ""


def _set_section_title(sec_el: ET.Element, new_title: str, ns_uri: str) -> None:
    clean = _norm_ws(new_title)
    existing = next((ch for ch in sec_el if _local_tag(ch) == "title"), None)
    if not clean:
        if existing is not None:
            sec_el.remove(existing)
        return
    if existing is None:
        title_el = ET.Element(_qtag(ns_uri, "title"))
        p_el = ET.SubElement(title_el, _qtag(ns_uri, "p"))
        p_el.text = clean
        sec_el.insert(0, title_el)
        return
    existing.clear()
    p_el = ET.SubElement(existing, _qtag(ns_uri, "p"))
    p_el.text = clean


def _extract_section_blocks(sec_el: ET.Element) -> tuple[list[TocBlockInfo], int, int]:
    """Возвращает (blocks, paragraph_count, char_count) для прямых контентных блоков секции."""
    blocks: list[TocBlockInfo] = []
    p_count = 0
    char_count = 0
    seen_non_empty = 0

    for idx, ch in enumerate(sec_el):
        tag = _local_tag(ch)
        if tag in ("title", "epigraph", "annotation", "section"):
            continue
        if tag == "empty-line":
            continue
        if tag == "image":
            href = ""
            for ak, av in ch.attrib.items():
                if ak.endswith("href"):
                    href = str(av or "").lstrip("#")
                    break
            preview = f"[Иллюстрация: {href}]" if href else "[Иллюстрация]"
            blocks.append(TocBlockInfo(child_index=idx, tag=tag, preview=preview, is_splittable=seen_non_empty > 0))
            seen_non_empty += 1
            continue
        txt = _norm_ws("".join(ch.itertext()))
        if not txt:
            continue
        if tag == "p":
            p_count += 1
        char_count += len(txt)
        prefix = "§ " if tag == "subtitle" else ""
        blocks.append(
            TocBlockInfo(
                child_index=idx,
                tag=tag,
                preview=f"{prefix}{_truncate(txt, 140)}",
                is_splittable=seen_non_empty > 0,
            )
        )
        seen_non_empty += 1
    return blocks, p_count, char_count


def _has_child_sections(sec_el: ET.Element) -> bool:
    return any(_local_tag(ch) == "section" for ch in sec_el)


def _ensure_section_wraps_prose_before_children(sec_el: ET.Element, ns_uri: str) -> None:
    """Гарантирует валидность FB2-схемы: если в секции есть и прямые абзацы, и дочерние <section>,
    оборачивает прямые контентные блоки в первую дочернюю <section>."""
    prose_children = []
    first_prose_pos = None
    for idx, ch in enumerate(list(sec_el)):
        tag = _local_tag(ch)
        if tag in ("title", "epigraph", "annotation"):
            continue
        if tag == "section":
            continue
        # <image> непосредственно после title/epigraph допустим в заголовке секции до child <section>
        if tag == "image" and not prose_children and first_prose_pos is None:
            continue
        if first_prose_pos is None:
            first_prose_pos = idx
        prose_children.append(ch)

    if not prose_children:
        return

    wrapper = ET.Element(_qtag(ns_uri, "section"))
    for ch in prose_children:
        sec_el.remove(ch)
        wrapper.append(ch)
    # Вставляем перед первой дочерней <section>
    insert_pos = next((i for i, c in enumerate(sec_el) if _local_tag(c) == "section"), len(sec_el))
    sec_el.insert(insert_pos, wrapper)


def _prune_orphan_binaries(root: ET.Element, removed_refs: set[str]) -> int:
    if not removed_refs:
        return 0
    remaining_refs: set[str] = set()
    for ch in root:
        if _local_tag(ch) != "binary":
            remaining_refs.update(_collect_image_href_ids(ch))
    orphans = removed_refs - remaining_refs
    if not orphans:
        return 0
    root_ns = _get_root_ns_uri(root)
    removed = 0
    for bin_el in list(root.findall(_qtag(root_ns, "binary"))):
        bid = (bin_el.attrib.get("id") or "").strip()
        if bid and bid in orphans:
            root.remove(bin_el)
            removed += 1
    return removed


class StructureEditorSession:
    """Сессия интерактивного редактирования структуры глав FB2 с поддержкой Undo."""

    def __init__(self, xml_bytes: bytes):
        if not xml_bytes:
            raise ValueError("Empty FB2 XML")
        root = _parse_fb2_root(xml_bytes)
        if root is None:
            raise ValueError("Failed to parse FB2 XML")
        self._initial_bytes = bytes(xml_bytes)
        self._root: ET.Element = root
        self._ns_uri: str = _get_root_ns_uri(root)
        self._undo_stack: list[bytes] = []
        self._modified = False
        self._id_to_el: dict[str, ET.Element] = {}
        self._parent_map: dict[ET.Element, ET.Element] = {}
        self._el_to_id: dict[ET.Element, str] = {}
        self._reindex()

    @property
    def is_modified(self) -> bool:
        return self._modified

    @property
    def can_undo(self) -> bool:
        return bool(self._undo_stack)

    def _main_body(self) -> ET.Element | None:
        _, body = _find_main_body_with_index(self._root)
        return body

    def _reindex(self) -> None:
        self._id_to_el.clear()
        self._parent_map.clear()
        self._el_to_id.clear()
        body = self._main_body()
        if body is None:
            return
        counter = 0

        def _walk(parent_el: ET.Element) -> None:
            nonlocal counter
            for ch in parent_el:
                if _local_tag(ch) == "section":
                    counter += 1
                    sid = f"s{counter}"
                    self._id_to_el[sid] = ch
                    self._el_to_id[ch] = sid
                    self._parent_map[ch] = parent_el
                    _walk(ch)

        _walk(body)

    def _push_undo(self) -> None:
        snap = serialize_fb2_root(self._root)
        self._undo_stack.append(snap)
        if len(self._undo_stack) > _MAX_UNDO_STEPS:
            self._undo_stack.pop(0)

    def undo(self) -> bool:
        if not self._undo_stack:
            return False
        prev_bytes = self._undo_stack.pop()
        root = _parse_fb2_root(prev_bytes)
        if root is None:
            return False
        self._root = root
        self._ns_uri = _get_root_ns_uri(root)
        self._modified = bool(self._undo_stack)
        self._reindex()
        return True

    def get_tree(self) -> list[TocSectionInfo]:
        body = self._main_body()
        if body is None:
            return []

        def _build(parent_el: ET.Element, level: int) -> list[TocSectionInfo]:
            out: list[TocSectionInfo] = []
            for ch in parent_el:
                if _local_tag(ch) != "section":
                    continue
                sid = self._el_to_id.get(ch, "")
                blocks, p_cnt, c_cnt = _extract_section_blocks(ch)
                child_nodes = tuple(_build(ch, level + 1))
                out.append(
                    TocSectionInfo(
                        section_id=sid,
                        title=_extract_title_text(ch),
                        level=level,
                        paragraph_count=p_cnt,
                        char_count=c_cnt,
                        has_children=bool(child_nodes),
                        blocks=tuple(blocks),
                        children=child_nodes,
                    )
                )
            return out

        return _build(body, 1)

    def get_section_count(self) -> int:
        return len(self._id_to_el)

    def _sibling_sections(self, parent_el: ET.Element) -> list[ET.Element]:
        return [ch for ch in parent_el if _local_tag(ch) == "section"]

    def get_capabilities(self, section_id: str) -> dict[str, bool]:
        """Возвращает доступные операции для выбранной секции."""
        el = self._id_to_el.get(section_id)
        body = self._main_body()
        if el is None or body is None:
            return {
                "rename": False,
                "delete": False,
                "merge_prev": False,
                "merge_next": False,
                "split": False,
                "promote": False,
                "demote": False,
                "move_up": False,
                "move_down": False,
            }
        parent = self._parent_map.get(el)
        siblings = self._sibling_sections(parent) if parent is not None else []
        s_idx = siblings.index(el) if el in siblings else -1
        is_top_level = parent is body
        can_delete = (not is_top_level) or (len(siblings) > 1)
        blocks, _, _ = _extract_section_blocks(el)
        has_splittable = (not _has_child_sections(el)) and any(b.is_splittable for b in blocks)
        return {
            "rename": True,
            "delete": can_delete,
            "merge_prev": s_idx > 0,
            "merge_next": 0 <= s_idx < len(siblings) - 1,
            "split": has_splittable,
            "promote": not is_top_level,
            "demote": s_idx > 0,
            "move_up": s_idx > 0,
            "move_down": 0 <= s_idx < len(siblings) - 1,
        }

    def rename_section(self, section_id: str, new_title: str) -> str | None:
        el = self._id_to_el.get(section_id)
        if el is None:
            return None
        if _extract_title_text(el) == _norm_ws(new_title):
            return section_id
        self._push_undo()
        _set_section_title(el, new_title, self._ns_uri)
        self._modified = True
        self._reindex()
        return self._el_to_id.get(el)

    def delete_section(self, section_id: str, *, remove_orphan_binaries: bool = True) -> bool:
        el = self._id_to_el.get(section_id)
        body = self._main_body()
        if el is None or body is None:
            return False
        parent = self._parent_map.get(el)
        if parent is None:
            return False
        siblings = self._sibling_sections(parent)
        if parent is body and len(siblings) <= 1:
            return False

        self._push_undo()
        removed_refs = _collect_image_href_ids(el) if remove_orphan_binaries else set()
        parent.remove(el)
        if remove_orphan_binaries and removed_refs:
            _prune_orphan_binaries(self._root, removed_refs)
        self._modified = True
        self._reindex()
        return True

    def merge_with_previous(self, section_id: str) -> str | None:
        """Склеивает выбранную секцию с предыдущим соседом на том же уровне и возвращает ID объединённой секции."""
        el = self._id_to_el.get(section_id)
        if el is None:
            return None
        parent = self._parent_map.get(el)
        if parent is None:
            return None
        siblings = self._sibling_sections(parent)
        s_idx = siblings.index(el) if el in siblings else -1
        if s_idx <= 0:
            return None
        prev_el = siblings[s_idx - 1]

        self._push_undo()
        self._merge_second_into_first(prev_el, el)
        parent.remove(el)
        self._modified = True
        self._reindex()
        return self._el_to_id.get(prev_el)

    def merge_with_next(self, section_id: str) -> str | None:
        """Склеивает следующую соседнюю секцию в выбранную и возвращает её ID."""
        el = self._id_to_el.get(section_id)
        if el is None:
            return None
        parent = self._parent_map.get(el)
        if parent is None:
            return None
        siblings = self._sibling_sections(parent)
        s_idx = siblings.index(el) if el in siblings else -1
        if s_idx < 0 or s_idx >= len(siblings) - 1:
            return None
        next_el = siblings[s_idx + 1]

        self._push_undo()
        self._merge_second_into_first(el, next_el)
        parent.remove(next_el)
        self._modified = True
        self._reindex()
        return self._el_to_id.get(el)

    def _merge_second_into_first(self, first_el: ET.Element, second_el: ET.Element) -> None:
        first_has_kids = _has_child_sections(first_el)
        second_has_kids = _has_child_sections(second_el)

        if first_has_kids or second_has_kids:
            # Если одна из секций — контейнер с подглавами, сохраняем валидную иерархию FB2
            if not first_has_kids:
                _ensure_section_wraps_prose_before_children(first_el, self._ns_uri)
            if second_has_kids:
                for ch in list(second_el):
                    if _local_tag(ch) == "section":
                        second_el.remove(ch)
                        first_el.append(ch)
            else:
                # Переносим second_el как подглаву внутрь first_el
                first_el.append(copy.deepcopy(second_el))
            return

        # Обе секции листовые: объединяем содержимое с <empty-line/> и подзаголовком (если у второй был <title>)
        second_title = _extract_title_text(second_el)
        ET.SubElement(first_el, _qtag(self._ns_uri, "empty-line"))
        if second_title:
            sub_el = ET.SubElement(first_el, _qtag(self._ns_uri, "subtitle"))
            sub_el.text = second_title
        for ch in list(second_el):
            tag = _local_tag(ch)
            if tag == "title":
                continue
            second_el.remove(ch)
            first_el.append(ch)

    def split_section(self, section_id: str, split_child_index: int, new_title: str = "") -> str | None:
        """Разбивает листовую секцию перед элементом с индексом split_child_index на две соседние секции."""
        el = self._id_to_el.get(section_id)
        if el is None or _has_child_sections(el):
            return None
        parent = self._parent_map.get(el)
        if parent is None:
            return None
        children = list(el)
        if split_child_index <= 0 or split_child_index >= len(children):
            return None

        # Проверяем, что до точки разбиения остаётся хотя бы один контентный элемент
        before_content = [
            ch for ch in children[:split_child_index]
            if _local_tag(ch) not in ("title", "epigraph", "annotation", "empty-line")
        ]
        after_slice = children[split_child_index:]
        after_content = [
            ch for ch in after_slice
            if _local_tag(ch) not in ("title", "epigraph", "annotation", "empty-line")
        ]
        if not before_content or not after_content:
            return None

        self._push_undo()
        new_sec = ET.Element(_qtag(self._ns_uri, "section"))
        chosen_title = _norm_ws(new_title)
        skip_first_after = False
        if not chosen_title:
            first_after = after_slice[0]
            first_tag = _local_tag(first_after)
            first_txt = _norm_ws("".join(first_after.itertext()))
            if first_tag == "subtitle" and first_txt:
                chosen_title = first_txt
                skip_first_after = True
        if chosen_title:
            _set_section_title(new_sec, chosen_title, self._ns_uri)

        for idx_rel, ch in enumerate(after_slice):
            el.remove(ch)
            if idx_rel == 0 and skip_first_after:
                continue
            new_sec.append(ch)

        parent_children = list(parent)
        pos = parent_children.index(el)
        parent.insert(pos + 1, new_sec)
        self._modified = True
        self._reindex()
        return self._el_to_id.get(new_sec)

    def demote_section(self, section_id: str) -> str | None:
        """Понижает уровень вложенности (вкладывает секцию внутрь предыдущего соседа)."""
        el = self._id_to_el.get(section_id)
        if el is None:
            return None
        parent = self._parent_map.get(el)
        if parent is None:
            return None
        siblings = self._sibling_sections(parent)
        s_idx = siblings.index(el) if el in siblings else -1
        if s_idx <= 0:
            return None
        prev_el = siblings[s_idx - 1]

        self._push_undo()
        _ensure_section_wraps_prose_before_children(prev_el, self._ns_uri)
        parent.remove(el)
        prev_el.append(el)
        self._modified = True
        self._reindex()
        return self._el_to_id.get(el)

    def promote_section(self, section_id: str) -> str | None:
        """Повышает уровень вложенности (выносит подглаву на уровень родителя, сразу после него)."""
        el = self._id_to_el.get(section_id)
        body = self._main_body()
        if el is None or body is None:
            return None
        parent = self._parent_map.get(el)
        if parent is None or parent is body:
            return None
        grandparent = self._parent_map.get(parent)
        if grandparent is None:
            return None

        self._push_undo()
        parent.remove(el)
        gp_children = list(grandparent)
        p_idx = gp_children.index(parent)
        grandparent.insert(p_idx + 1, el)
        self._modified = True
        self._reindex()
        return self._el_to_id.get(el)

    def move_section(self, section_id: str, delta: int) -> str | None:
        """Перемещает секцию вверх (delta=-1) или вниз (delta=+1) среди соседей своего уровня."""
        if delta not in (-1, 1):
            return None
        el = self._id_to_el.get(section_id)
        if el is None:
            return None
        parent = self._parent_map.get(el)
        if parent is None:
            return None
        siblings = self._sibling_sections(parent)
        s_idx = siblings.index(el) if el in siblings else -1
        target_s_idx = s_idx + delta
        if s_idx < 0 or target_s_idx < 0 or target_s_idx >= len(siblings):
            return None
        other_el = siblings[target_s_idx]

        self._push_undo()
        children = list(parent)
        pos_b = children.index(other_el)
        parent.remove(el)
        parent.insert(pos_b, el)
        self._modified = True
        self._reindex()
        return self._el_to_id.get(el)

    def to_xml_bytes(self) -> bytes:
        return serialize_fb2_root(self._root)
