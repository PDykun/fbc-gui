"""FB2 glossary section injection and Kindle X-Ray SQLite sidecar exporter.

Pure-Python headless module (zero PyQt6 imports) extracted from ``core/ai/xray.py``.
"""

from __future__ import annotations

import os
import re
import sqlite3
import tempfile
import xml.etree.ElementTree as ET
from pathlib import Path

from core.ai.xray_common import (
    WORDWISE_SECTION_ID,
    XRAY_SECTION_ID,
    WordWiseResult,
    XRayError,
    XRayGlossary,
    _find_main_body,
)
from core.fb2.xml_io import (
    _get_root_ns_uri,
    _local_tag,
    _parse_fb2_root,
    _qtag,
    serialize_fb2_root,
)
from core.fs_utils import atomic_replace


def inject_xray_and_wordwise_into_fb2(
    xml_bytes: bytes,
    *,
    glossary: XRayGlossary | None = None,
    wordwise: WordWiseResult | None = None,
    lang: str = "ru",
) -> bytes:
    """Idempotently inject spoiler-free X-Ray and/or Word Wise appendix sections into FB2 XML.

    Works seamlessly with all ``fb2cng`` output formats (EPUB, KEPUB, AZW3, KFX, PDF).
    """
    root = _parse_fb2_root(xml_bytes)
    if root is None:
        raise XRayError("Failed to parse FB2 XML for glossary injection")

    body = _find_main_body(root)
    if body is None:
        raise XRayError("FB2 has no main <body> element")

    ns_uri = _get_root_ns_uri(root)
    is_ru = (lang or "ru").strip().lower().startswith("ru")

    # Remove previously injected sections for idempotency
    for child in list(body):
        if _local_tag(child) == "section" and child.attrib.get("id") in (XRAY_SECTION_ID, WORDWISE_SECTION_ID):
            body.remove(child)

    def _add_title(parent: ET.Element, text: str) -> None:
        t = ET.SubElement(parent, _qtag(ns_uri, "title"))
        p = ET.SubElement(t, _qtag(ns_uri, "p"))
        p.text = text

    if glossary is not None and glossary.entities:
        sec = ET.SubElement(body, _qtag(ns_uri, "section"), {"id": XRAY_SECTION_ID})
        _add_title(
            sec,
            "Справочник персонажей и терминов (X-Ray)" if is_ru else "Characters & Terms Glossary (X-Ray)",
        )
        intro = ET.SubElement(sec, _qtag(ns_uri, "subtitle"))
        intro.text = (
            "Без спойлеров — описания основаны на первом появлении в книге"
            if is_ru
            else "Spoiler-free — summaries reflect each entry's first appearance"
        )

        cat_order = (
            ("character", "Персонажи" if is_ru else "Characters"),
            ("location", "Локации" if is_ru else "Locations"),
            ("term", "Термины и понятия" if is_ru else "Terms & Concepts"),
        )
        ch_prefix = "Гл." if is_ru else "Ch."
        for cat_id, cat_title in cat_order:
            items = [e for e in glossary.entities if e.category == cat_id]
            if not items:
                continue
            sub = ET.SubElement(sec, _qtag(ns_uri, "section"))
            _add_title(sub, cat_title)
            for ent in items:
                p = ET.SubElement(sub, _qtag(ns_uri, "p"))
                strong = ET.SubElement(p, _qtag(ns_uri, "strong"))
                strong.text = ent.name
                meta_part = f" ({ch_prefix} {ent.first_chapter})"
                if ent.aliases:
                    meta_part += f" [{', '.join(ent.aliases[:3])}]"
                strong.tail = f"{meta_part} — {ent.summary}" if ent.summary else meta_part

    if wordwise is not None and wordwise.hints:
        sec_ww = ET.SubElement(body, _qtag(ns_uri, "section"), {"id": WORDWISE_SECTION_ID})
        _add_title(
            sec_ww,
            "Словарь редких слов (Word Wise)" if is_ru else "Rare Words Glossary (Word Wise)",
        )
        for item in wordwise.hints:
            p = ET.SubElement(sec_ww, _qtag(ns_uri, "p"))
            strong = ET.SubElement(p, _qtag(ns_uri, "strong"))
            strong.text = item.word
            lemma_note = f" ({item.lemma})" if (item.lemma and item.lemma.lower() != item.word.lower()) else ""
            strong.tail = f"{lemma_note} — {item.hint}"

    return serialize_fb2_root(root)


def export_kindle_xray_sqlite(
    glossary: XRayGlossary,
    output_path: str | Path,
    *,
    asin: str = "FBCXRAY001",
) -> Path:
    """Export a Kindle-compatible ``XRAY.entities.<ASIN>.asc`` SQLite sidecar file."""
    dest = Path(output_path)
    dest.parent.mkdir(parents=True, exist_ok=True)
    clean_asin = re.sub(r"[^A-Za-z0-9_-]", "", (asin or "FBCXRAY001").strip()) or "FBCXRAY001"

    fd, tmp_name = tempfile.mkstemp(prefix=".fbc_xray_", suffix=".tmp", dir=str(dest.parent))
    os.close(fd)
    tmp_path = Path(tmp_name)
    try:
        conn = sqlite3.connect(str(tmp_path))
        try:
            cur = conn.cursor()
            cur.executescript(
                """
                CREATE TABLE book_metadata (
                    srl INTEGER,
                    erl INTEGER,
                    has_images TINYINT,
                    has_excerpts TINYINT,
                    show_spoilers_default TINYINT,
                    num_people INTEGER,
                    num_terms INTEGER,
                    num_images INTEGER,
                    preview_images TEXT
                );
                CREATE TABLE entity (
                    id INTEGER PRIMARY KEY,
                    label TEXT,
                    loc_label INTEGER,
                    type INTEGER,
                    count INTEGER,
                    has_info_card TINYINT
                );
                CREATE TABLE entity_description (
                    text TEXT,
                    source_wildcard TEXT,
                    source INTEGER,
                    entity INTEGER
                );
                CREATE TABLE occurrence (
                    entity INTEGER,
                    start INTEGER,
                    length INTEGER
                );
                CREATE TABLE type (
                    id INTEGER PRIMARY KEY,
                    label INTEGER,
                    singular_label INTEGER,
                    icon INTEGER,
                    top_mentioned_entities TEXT
                );
                CREATE TABLE string (
                    id INTEGER,
                    language TEXT,
                    text TEXT
                );
                """
            )
            num_people = sum(1 for e in glossary.entities if e.category == "character")
            num_terms = len(glossary.entities) - num_people
            cur.execute(
                "INSERT INTO book_metadata VALUES (0, 0, 0, 0, 0, ?, ?, 0, '')",
                (num_people, num_terms),
            )
            cur.execute("INSERT INTO type VALUES (1, 1, 1, 1, '')")
            cur.execute("INSERT INTO type VALUES (2, 2, 2, 2, '')")
            lang_code = glossary.language or "ru"
            cur.execute("INSERT INTO string VALUES (1, ?, ?)", (lang_code, "People"))
            cur.execute("INSERT INTO string VALUES (2, ?, ?)", (lang_code, "Terms"))

            for idx, ent in enumerate(glossary.entities, start=1):
                ent_type = 1 if ent.category == "character" else 2
                cur.execute(
                    "INSERT INTO entity VALUES (?, ?, NULL, ?, ?, 1)",
                    (idx, ent.name, ent_type, ent.occurrences),
                )
                desc = f"[Ch. {ent.first_chapter}] {ent.summary}".strip()
                cur.execute(
                    "INSERT INTO entity_description VALUES (?, ?, 1, ?)",
                    (desc, clean_asin, idx),
                )
            conn.commit()
        finally:
            conn.close()
        atomic_replace(tmp_path, dest)
        return dest
    except Exception:
        try:
            if tmp_path.exists():
                tmp_path.unlink()
        except OSError:
            pass
        raise
