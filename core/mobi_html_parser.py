"""Потоковый парсер HTML (Mobipocket / KF8) в структуру FB2 2.1 XML."""

from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from html.parser import HTMLParser

from core.doc_common import _append_text_to_fb2_el
from core.epub_importer import _clean_text, _fb2_tag
from core.fb2.common import HAS_LXML, XLINK_NS

_KINDLE_EMBED_RE = re.compile(r"kindle:embed:([0-9a-vA-V]+)", re.IGNORECASE)
_XML_DECL_PREFIX_RE = re.compile(r"^\s*<\?xml\b[^>]*\?>\s*", re.IGNORECASE)
_BODY_TAG_RE = re.compile(r"<body\b", re.IGNORECASE)


class _MobiHtmlToFb2Parser(HTMLParser):
    """Устойчивый потоковый парсер HTML 3.2/4.0/KF8 в структуру FB2 2.1 без риска XXE."""

    _SKIP_TAGS = frozenset({"head", "style", "script", "noscript", "svg"})
    _HEADING_TAGS = frozenset({"h1", "h2", "h3", "h4", "h5", "h6"})
    _INLINE_MAP = {
        "b": "strong",
        "strong": "strong",
        "i": "emphasis",
        "em": "emphasis",
        "cite": "emphasis",
        "s": "strikethrough",
        "strike": "strikethrough",
        "del": "strikethrough",
        "sup": "sup",
        "sub": "sub",
        "code": "code",
        "tt": "code",
    }

    def __init__(self, body_el: ET.Element, register_image_cb):
        super().__init__(convert_charrefs=True)
        self.body_el = body_el
        self.register_image_cb = register_image_cb
        self.html_title = ""
        self._in_html_title = False
        self._skip_depth = 0

        self.cur_sec = ET.SubElement(self.body_el, _fb2_tag("section"))
        self._cur_block: ET.Element | None = None
        self._inline_stack: list[ET.Element] = []
        self._heading_tag: str | None = None
        self._heading_buf: list[str] = []
        self._cite_el: ET.Element | None = None
        self._list_stack: list[tuple[str, int]] = []
        self._table_el: ET.Element | None = None
        self._tr_el: ET.Element | None = None
        self._cell_el: ET.Element | None = None

    def _active_container(self) -> ET.Element:
        return self._cite_el if self._cite_el is not None else self.cur_sec

    def _close_block(self) -> None:
        if self._cur_block is not None:
            has_img = any(ch.tag.endswith("image") for ch in self._cur_block.iter())
            txt = _clean_text("".join(self._cur_block.itertext()))
            if not txt and not has_img:
                parent = self._active_container()
                if self._cur_block in list(parent):
                    parent.remove(self._cur_block)
            self._cur_block = None
            self._inline_stack.clear()

    def _ensure_block(self) -> ET.Element:
        if self._cell_el is not None:
            return self._cell_el
        if self._cur_block is None:
            self._cur_block = ET.SubElement(self._active_container(), _fb2_tag("p"))
            self._inline_stack.clear()
        return self._cur_block

    def _new_section(self) -> None:
        self._close_block()
        self._cite_el = None
        if len(self.cur_sec) > 0:
            self.cur_sec = ET.SubElement(self.body_el, _fb2_tag("section"))

    def _resolve_img_index(self, attrs_dict: dict[str, str]) -> int | None:
        recidx = attrs_dict.get("recindex") or attrs_dict.get("mediarecindex")
        if recidx and recidx.strip().isdigit():
            val = int(recidx.strip())
            if val >= 1:
                return val - 1
        src = attrs_dict.get("src") or ""
        m_emb = _KINDLE_EMBED_RE.search(src)
        if m_emb:
            try:
                val = int(m_emb.group(1), 32)
                if val >= 1:
                    return val - 1
            except ValueError:
                pass
        return None

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        t = tag.lower()
        if t == "title":
            self._in_html_title = True
            return
        if t in self._SKIP_TAGS:
            self._skip_depth += 1
            return
        if self._skip_depth > 0:
            return

        attrs_dict = {k.lower(): (v or "") for k, v in attrs}

        if t == "mbp:pagebreak":
            self._new_section()
            return

        if t in self._HEADING_TAGS:
            self._close_block()
            self._heading_tag = t
            self._heading_buf = []
            return

        if t in ("p", "div"):
            self._close_block()
            return

        if t == "br":
            if self._heading_tag is not None:
                self._heading_buf.append(" ")
            elif self._cell_el is not None:
                _append_text_to_fb2_el(self._cell_el, " ")
            else:
                self._close_block()
            return

        if t == "hr":
            self._close_block()
            ET.SubElement(self._active_container(), _fb2_tag("empty-line"))
            return

        if t == "blockquote":
            self._close_block()
            if self._cite_el is None:
                self._cite_el = ET.SubElement(self.cur_sec, _fb2_tag("cite"))
            return

        if t in ("ul", "ol"):
            self._close_block()
            self._list_stack.append((t, 0))
            return

        if t == "li":
            self._close_block()
            p_el = self._ensure_block()
            if self._list_stack:
                ltype, cnt = self._list_stack[-1]
                cnt += 1
                self._list_stack[-1] = (ltype, cnt)
                p_el.text = f"{cnt}. " if ltype == "ol" else "• "
            else:
                p_el.text = "• "
            return

        if t == "table":
            self._close_block()
            self._table_el = ET.SubElement(self._active_container(), _fb2_tag("table"))
            self._tr_el = None
            self._cell_el = None
            return

        if t == "tr" and self._table_el is not None:
            self._tr_el = ET.SubElement(self._table_el, _fb2_tag("tr"))
            self._cell_el = None
            return

        if t in ("td", "th") and self._table_el is not None:
            if self._tr_el is None:
                self._tr_el = ET.SubElement(self._table_el, _fb2_tag("tr"))
            self._cell_el = ET.SubElement(self._tr_el, _fb2_tag("th" if t == "th" else "td"))
            return

        if t == "img":
            img_idx = self._resolve_img_index(attrs_dict)
            if img_idx is not None:
                bid = self.register_image_cb(img_idx)
                if bid:
                    if self._cur_block is None and self._cell_el is None:
                        ET.SubElement(
                            self._active_container(),
                            _fb2_tag("image"),
                            {f"{{{XLINK_NS}}}href": f"#{bid}"},
                        )
                    else:
                        target = self._inline_stack[-1] if self._inline_stack else self._ensure_block()
                        ET.SubElement(target, _fb2_tag("image"), {f"{{{XLINK_NS}}}href": f"#{bid}"})
            return

        if t in self._INLINE_MAP and self._heading_tag is None:
            fb2_inline = self._INLINE_MAP[t]
            parent = self._inline_stack[-1] if self._inline_stack else self._ensure_block()
            el = ET.SubElement(parent, _fb2_tag(fb2_inline))
            self._inline_stack.append(el)

    def handle_endtag(self, tag: str) -> None:
        t = tag.lower()
        if t == "title":
            self._in_html_title = False
            return
        if t in self._SKIP_TAGS:
            if self._skip_depth > 0:
                self._skip_depth -= 1
            return
        if self._skip_depth > 0:
            return

        if self._heading_tag == t:
            htxt = _clean_text("".join(self._heading_buf))
            self._heading_tag = None
            self._heading_buf = []
            if htxt:
                lvl = int(t[1])
                if lvl <= 3:
                    if len(self.cur_sec) > 0:
                        self.cur_sec = ET.SubElement(self.body_el, _fb2_tag("section"))
                    title_el = ET.SubElement(self.cur_sec, _fb2_tag("title"))
                    ET.SubElement(title_el, _fb2_tag("p")).text = htxt
                else:
                    ET.SubElement(self.cur_sec, _fb2_tag("subtitle")).text = htxt
            return

        if t in ("p", "div", "li"):
            self._close_block()
            return

        if t == "blockquote":
            self._close_block()
            if self._cite_el is not None:
                if len(self._cite_el) == 0 and self._cite_el in list(self.cur_sec):
                    self.cur_sec.remove(self._cite_el)
                self._cite_el = None
            return

        if t in ("ul", "ol"):
            self._close_block()
            if self._list_stack:
                self._list_stack.pop()
            return

        if t in ("td", "th"):
            self._cell_el = None
            return

        if t == "tr":
            if self._tr_el is not None and len(self._tr_el) == 0 and self._table_el is not None:
                self._table_el.remove(self._tr_el)
            self._tr_el = None
            self._cell_el = None
            return

        if t == "table":
            if self._table_el is not None and len(self._table_el) == 0:
                parent = self._active_container()
                if self._table_el in list(parent):
                    parent.remove(self._table_el)
            self._table_el = None
            self._tr_el = None
            self._cell_el = None
            return

        if t in self._INLINE_MAP and self._inline_stack:
            self._inline_stack.pop()

    def handle_data(self, data: str) -> None:
        if not data:
            return
        if self._in_html_title:
            self.html_title += data
            return
        if self._skip_depth > 0:
            return
        if self._heading_tag is not None:
            self._heading_buf.append(data)
            return

        cleaned = re.sub(r"[ \t\r\n]+", " ", data)
        if not cleaned or (cleaned == " " and self._cur_block is None and self._cell_el is None):
            return
        target = self._inline_stack[-1] if self._inline_stack else self._ensure_block()
        _append_text_to_fb2_el(target, cleaned)

    def finalize(self) -> None:
        self._close_block()
        if len(self.cur_sec) == 0 and len(self.body_el) > 1:
            self.body_el.remove(self.cur_sec)


def _walk_lxml_html_node(node, parser: _MobiHtmlToFb2Parser) -> None:
    tag = node.tag
    if not isinstance(tag, str):
        return
    attrs = [(str(k), str(v) if v is not None else "") for k, v in node.attrib.items()]
    parser.handle_starttag(tag, attrs)
    if node.text:
        parser.handle_data(node.text)
    for child in node:
        _walk_lxml_html_node(child, parser)
        if child.tail:
            parser.handle_data(child.tail)
    parser.handle_endtag(tag)


def parse_mobi_html_to_fb2(html_text: str, body_el: ET.Element, register_image_cb) -> str:
    """Преобразует HTML Mobipocket/KF8 в секции FB2 через lxml.html с фоллбэком на stdlib HTMLParser."""
    if HAS_LXML:
        try:
            from lxml import html as lxml_html

            cleaned = _XML_DECL_PREFIX_RE.sub("", html_text, count=1)
            html_parser = lxml_html.HTMLParser(
                recover=True,
                no_network=True,
                huge_tree=False,
                encoding="utf-8",
            )
            doc = lxml_html.fromstring(cleaned.encode("utf-8", errors="replace"), parser=html_parser)
            if doc is not None:
                # Защита от редкого случая незакрытого <style>/<script> в <head>, поглотившего <body>
                has_body_node = doc.find(".//body") is not None
                if has_body_node or not _BODY_TAG_RE.search(cleaned):
                    emitter = _MobiHtmlToFb2Parser(body_el, register_image_cb)
                    _walk_lxml_html_node(doc, emitter)
                    emitter.finalize()
                    return emitter.html_title
        except Exception:
            pass

    parser = _MobiHtmlToFb2Parser(body_el, register_image_cb)
    parser.feed(html_text)
    parser.close()
    parser.finalize()
    return parser.html_title
