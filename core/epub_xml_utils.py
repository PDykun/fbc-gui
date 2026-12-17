"""Общие константы, исключения, безопасный ZIP/XML-разбор и утилиты текста/изображений для EPUB."""

from __future__ import annotations

import html
import html.entities
import io
import posixpath
import re
import sys
import urllib.parse
import xml.etree.ElementTree as ET
import zipfile
from xml.parsers import expat as _xml_expat

from core.fb2.common import FB2_NS, HAS_LXML, HAS_PIL, LXML_ET, Image, logger
from core.fs_utils import decode_bytes_with_fallback
from core.zip_security import (
    DEFAULT_MAX_ENTRY_BYTES,
    DEFAULT_MAX_TOTAL_BYTES,
    DEFAULT_MAX_ZIP_ENTRIES,
    ZipReadBudget,
    ZipSecurityError,
    read_zip_entry_streaming,
)

# Ограничения безопасности при распаковке EPUB (защита от zip-бомб)
_MAX_ZIP_ENTRIES = DEFAULT_MAX_ZIP_ENTRIES
_MAX_SINGLE_ENTRY_BYTES = DEFAULT_MAX_ENTRY_BYTES
_MAX_TOTAL_UNCOMPRESSED_BYTES = DEFAULT_MAX_TOTAL_BYTES

_FONT_EXTS = (".ttf", ".otf", ".woff", ".woff2", ".eot")
_ALLOWED_FONT_OBFUSCATION_ALGORITHMS = frozenset(
    u.lower()
    for u in (
        "http://www.idpf.org/2008/embedding",
        "http://ns.adobe.com/pdf/enc#RC",
    )
)
_IMAGE_MIMES = {
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".png": "image/png",
    ".gif": "image/gif",
    ".webp": "image/webp",
    ".svg": "image/svg+xml",
    ".bmp": "image/bmp",
}
_EXT_BY_MIME = {
    "image/jpeg": ".jpg",
    "image/jpg": ".jpg",
    "image/png": ".png",
    "image/gif": ".gif",
    "image/webp": ".webp",
}

_DC_NS = "http://purl.org/dc/elements/1.1/"
_OPF_NS = "http://www.idpf.org/2007/opf"

_XML_ENCODING_RE = re.compile(rb'encoding\s*=\s*["\']([^"\']+)["\']', re.IGNORECASE)
_XML_DECL_ENC_TEXT_RE = re.compile(r'(<\?xml\b[^>]*?encoding\s*=\s*)(["\'])[^"\']+\2', re.IGNORECASE)
_ENTITY_DECL_TEXT_RE = re.compile(r"<!\s*ENTITY\b", re.IGNORECASE)
_DOCTYPE_INTERNAL_TEXT_RE = re.compile(r"<!DOCTYPE\b[^>]*\[", re.IGNORECASE | re.DOTALL)
_DOCTYPE_SIMPLE_TEXT_RE = re.compile(r"<!DOCTYPE\b[^>]*>", re.IGNORECASE | re.DOTALL)
_HTML_ENTITY_RE = re.compile(r"&([A-Za-z][A-Za-z0-9]+);")
_XML_STD_ENTITIES = frozenset({"amp", "lt", "gt", "quot", "apos"})
_XML_INVALID_CHARS_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\ufffe\uffff]")
_WHITESPACE_RE = re.compile(r"\s+")
_SAFE_ID_RE = re.compile(r"[^A-Za-z0-9_.-]+")


class EpubError(RuntimeError):
    """Базовая ошибка разбора или сохранения EPUB."""


class EpubDrmError(EpubError):
    """Книга EPUB защищена DRM и не может быть импортирована."""


def _effective_zip_limits() -> tuple[int, int, int]:
    """Возвращает актуальные лимиты ZIP с учётом возможного monkeypatch на фасаде core.epub_importer."""
    facade = sys.modules.get("core.epub_importer")
    if facade is None:
        return _MAX_ZIP_ENTRIES, _MAX_SINGLE_ENTRY_BYTES, _MAX_TOTAL_UNCOMPRESSED_BYTES
    return (
        getattr(facade, "_MAX_ZIP_ENTRIES", _MAX_ZIP_ENTRIES),
        getattr(facade, "_MAX_SINGLE_ENTRY_BYTES", _MAX_SINGLE_ENTRY_BYTES),
        getattr(facade, "_MAX_TOTAL_UNCOMPRESSED_BYTES", _MAX_TOTAL_UNCOMPRESSED_BYTES),
    )


def _effective_build_zip_index(zf: zipfile.ZipFile) -> dict[str, zipfile.ZipInfo]:
    """Вызывает _build_zip_index с учётом возможного monkeypatch на фасаде core.epub_importer."""
    facade = sys.modules.get("core.epub_importer")
    builder = getattr(facade, "_build_zip_index", None) if facade is not None else None
    if callable(builder):
        return builder(zf)
    return _build_zip_index(zf)


def _local_name(tag: str) -> str:
    if not isinstance(tag, str):
        return ""
    if "}" in tag:
        return tag.rsplit("}", 1)[1].lower()
    if ":" in tag:
        return tag.rsplit(":", 1)[1].lower()
    return tag.lower()


def _norm_zip_path(path: str) -> str:
    raw = urllib.parse.unquote(str(path or "")).replace("\\", "/")
    if "#" in raw:
        raw = raw.split("#", 1)[0]
    norm = posixpath.normpath(raw.lstrip("/"))
    if norm in ("", ".") or norm.startswith("../") or norm == "..":
        return ""
    return norm


def _resolve_zip_href(base_dir: str, href: str) -> tuple[str, str]:
    raw = str(href or "").strip()
    if not raw or raw.startswith(("http://", "https://", "mailto:", "data:")):
        return "", ""
    if "#" in raw:
        path_part, frag = raw.split("#", 1)
    else:
        path_part, frag = raw, ""
    path_part = urllib.parse.unquote(path_part).replace("\\", "/")
    if not path_part:
        return "", frag
    joined = posixpath.normpath(posixpath.join(base_dir, path_part)) if base_dir else posixpath.normpath(path_part)
    joined = joined.lstrip("/")
    if joined.startswith("../") or joined == "..":
        return "", frag
    return joined, frag


def _build_zip_index(zf: zipfile.ZipFile) -> dict[str, zipfile.ZipInfo]:
    max_entries, max_single, max_total = _effective_zip_limits()
    infos = zf.infolist()
    if len(infos) > max_entries:
        raise EpubError("EPUB archive contains too many entries")
    total_size = 0
    index: dict[str, zipfile.ZipInfo] = {}
    for info in infos:
        if info.is_dir():
            continue
        if info.file_size > max_single:
            raise EpubError(f"EPUB entry exceeds size limit: {info.filename}")
        total_size += max(0, info.file_size)
        if total_size > max_total:
            raise EpubError("EPUB archive exceeds uncompressed size limit")
        norm = _norm_zip_path(info.filename)
        if norm:
            index[norm] = info
            index.setdefault(norm.lower(), info)
    return index


def _read_zip_member(
    zf: zipfile.ZipFile,
    index: dict[str, zipfile.ZipInfo],
    path: str,
    *,
    budget: ZipReadBudget | None = None,
) -> bytes | None:
    norm = _norm_zip_path(path)
    if not norm:
        return None
    info = index.get(norm) or index.get(norm.lower())
    if info is None:
        return None
    _, max_single, _ = _effective_zip_limits()
    try:
        return read_zip_entry_streaming(zf, info, max_bytes=max_single, budget=budget)
    except ZipSecurityError as exc:
        raise EpubError(str(exc)) from exc


def _replace_html_entities(text: str) -> str:
    def _sub(match: re.Match[str]) -> str:
        name = match.group(1)
        if name in _XML_STD_ENTITIES:
            return match.group(0)
        cp = html.entities.name2codepoint.get(name)
        if cp is not None:
            return f"&#{cp};"
        decoded = html.unescape(match.group(0))
        if decoded != match.group(0):
            return "".join(f"&#{ord(ch)};" for ch in decoded)
        return " "

    return _HTML_ENTITY_RE.sub(_sub, text)


class _UnsafeXmlPrologError(ValueError):
    pass


class _XmlPrologDone(Exception):
    pass


def _decode_xml_bytes(raw_bytes: bytes) -> str:
    """Декодирует XML-байты с учётом BOM (UTF-8/16/32), объявления encoding="..." и эвристики KOI8-R/CP1251/UTF-8."""
    declared = None
    m_enc = _XML_ENCODING_RE.search(raw_bytes[:256])
    if m_enc:
        cand = m_enc.group(1).decode("ascii", errors="ignore").strip()
        if cand:
            declared = cand
    return decode_bytes_with_fallback(raw_bytes, declared_encoding=declared, detect_bomless_utf16=False)


def _has_unsafe_xml_prolog(raw_bytes: bytes, decoded_text: str) -> bool:
    """Проверяет пролог XML через Expat и декодированный текст на наличие ENTITY или внутреннего подмножества DOCTYPE."""
    if _ENTITY_DECL_TEXT_RE.search(decoded_text) or _DOCTYPE_INTERNAL_TEXT_RE.search(decoded_text):
        return True

    def _reject_entity(*_args):
        raise _UnsafeXmlPrologError("ENTITY")

    def _check_doctype(_name, _sysid, _pubid, has_internal_subset):
        if has_internal_subset:
            raise _UnsafeXmlPrologError("DOCTYPE internal subset")

    def _stop_after_prolog(*_args):
        raise _XmlPrologDone()

    parser = _xml_expat.ParserCreate()
    parser.EntityDeclHandler = _reject_entity
    parser.StartDoctypeDeclHandler = _check_doctype
    parser.StartElementHandler = _stop_after_prolog
    chunk_size = 65536
    total_len = len(raw_bytes)
    try:
        for offset in range(0, total_len, chunk_size):
            end = offset + chunk_size
            parser.Parse(raw_bytes[offset:end], end >= total_len)
    except _XmlPrologDone:
        return False
    except _UnsafeXmlPrologError:
        return True
    except _xml_expat.ExpatError:
        return False
    return False


_XML_DECL_STRIP_RE = re.compile(r"^\s*<\?xml\b[^>]*\?>\s*", re.IGNORECASE)
_BARE_AMP_RE = re.compile(r"&(?!#(?:\d+|x[0-9a-fA-F]+);|[A-Za-z][A-Za-z0-9._-]*;)")


def _recover_xml_with_lxml(cleaned_bytes: bytes, *, html_entities: bool) -> ET.Element | None:
    """Восстанавливает битый XML/XHTML внутри EPUB через защищённый парсер lxml."""
    if not (HAS_LXML and LXML_ET is not None):
        return None
    if html_entities:
        try:
            from lxml import html as lxml_html

            html_text = _XML_DECL_STRIP_RE.sub("", cleaned_bytes.decode("utf-8", errors="replace"), count=1)
            html_parser = lxml_html.HTMLParser(
                recover=True,
                no_network=True,
                huge_tree=False,
                encoding="utf-8",
            )
            html_root = lxml_html.fromstring(html_text.encode("utf-8"), parser=html_parser)
            if html_root is not None:
                return ET.fromstring(LXML_ET.tostring(html_root, encoding="utf-8"))
        except Exception:
            pass
    try:
        sanitized = _BARE_AMP_RE.sub("&amp;", cleaned_bytes.decode("utf-8", errors="replace")).encode("utf-8")
        xml_parser = LXML_ET.XMLParser(
            recover=True,
            resolve_entities=False,
            no_network=True,
            load_dtd=False,
            huge_tree=False,
        )
        xml_root = LXML_ET.fromstring(sanitized, parser=xml_parser)
        if xml_root is not None:
            return ET.fromstring(LXML_ET.tostring(xml_root, encoding="utf-8"))
    except Exception:
        return None
    return None


def _safe_parse_xml(raw_bytes: bytes, *, html_entities: bool = False) -> ET.Element:
    if not raw_bytes:
        raise EpubError("Empty XML document inside EPUB")
    text = _decode_xml_bytes(raw_bytes)
    if _has_unsafe_xml_prolog(raw_bytes, text):
        raise EpubError("Unsafe XML DOCTYPE/ENTITY declaration inside EPUB")
    cleaned = _DOCTYPE_SIMPLE_TEXT_RE.sub("", text)
    cleaned = _XML_DECL_ENC_TEXT_RE.sub(r"\1\2utf-8\2", cleaned, count=1)
    if html_entities:
        cleaned = _XML_INVALID_CHARS_RE.sub("", cleaned)
        cleaned = _replace_html_entities(cleaned)
    cleaned_bytes = cleaned.encode("utf-8")
    try:
        return ET.fromstring(cleaned_bytes)
    except ET.ParseError:
        recovered = _recover_xml_with_lxml(cleaned_bytes, html_entities=html_entities)
        if recovered is not None:
            logger.debug("Recovered malformed EPUB %s via lxml", "XHTML" if html_entities else "XML")
            return recovered
        raise


def _clean_text(text: str) -> str:
    if not text:
        return ""
    cleaned = _XML_INVALID_CHARS_RE.sub("", text)
    return _WHITESPACE_RE.sub(" ", cleaned).strip()


def _split_person_name(raw_name: str) -> tuple[str, str, str]:
    name = _clean_text(raw_name)
    if not name:
        return "", "", ""
    if "," in name:
        last_part, rest_part = [p.strip() for p in name.split(",", 1)]
        rest_tokens = rest_part.split()
        first = rest_tokens[0] if rest_tokens else ""
        mid = " ".join(rest_tokens[1:]) if len(rest_tokens) > 1 else ""
        return first, mid, last_part
    parts = name.split()
    if len(parts) == 1:
        return "", "", parts[0]
    if len(parts) == 2:
        return parts[0], "", parts[1]
    return parts[0], " ".join(parts[1:-1]), parts[-1]


def _join_person_name(first: str, mid: str, last: str) -> str:
    return " ".join(p.strip() for p in (first, mid, last) if p and p.strip())


def _normalize_lang(raw_lang: str) -> str:
    val = _clean_text(raw_lang).lower().replace("_", "-")
    if not val:
        return "ru"
    primary = val.split("-", 1)[0]
    return primary[:8] if primary else "ru"


def _strip_html_tags(raw: str) -> str:
    if not raw:
        return ""
    text = re.sub(r"<\s*br\s*/?\s*>", "\n", raw, flags=re.IGNORECASE)
    text = re.sub(r"</\s*(p|div|li|h[1-6])\s*>", "\n", text, flags=re.IGNORECASE)
    text = re.sub(r"<[^>]+>", "", text)
    text = html.unescape(text)
    lines = [_clean_text(line) for line in text.splitlines()]
    return "\n".join(line for line in lines if line)


def _fb2_tag(name: str) -> str:
    return f"{{{FB2_NS}}}{name}"


def _convert_image_for_fb2(raw_bytes: bytes, mime: str) -> tuple[bytes, str]:
    """Приводит WebP/BMP/GIF к PNG/JPEG с проверкой лимита пикселей (защита от decompression bomb)."""
    low_mime = (mime or "").lower()
    if low_mime in ("image/jpeg", "image/jpg"):
        return raw_bytes, "image/jpeg"
    if low_mime == "image/png":
        return raw_bytes, "image/png"
    if HAS_PIL and Image is not None and low_mime in ("image/webp", "image/bmp", "image/gif", ""):
        from core.fb2.xml_io import MAX_COVER_IMAGE_PIXELS
        from core.image_optimizer import open_raster_image_safely

        img = None
        try:
            img = open_raster_image_safely(raw_bytes, max_pixels=MAX_COVER_IMAGE_PIXELS, load=True)
            if img is not None:
                out = io.BytesIO()
                if img.mode in ("RGBA", "LA", "P"):
                    img.convert("RGBA").save(out, format="PNG")
                    return out.getvalue(), "image/png"
                img.convert("RGB").save(out, format="JPEG", quality=92)
                return out.getvalue(), "image/jpeg"
        except ValueError:
            raise
        except Exception as exc:
            decompression_bomb_err = getattr(Image, "DecompressionBombError", ())
            if decompression_bomb_err and isinstance(exc, decompression_bomb_err):
                raise ValueError(str(exc)) from exc
            logger.debug("Не удалось сконвертировать изображение (%s): %s", low_mime or "unknown", exc)
        finally:
            if img is not None:
                img.close()
    return raw_bytes, low_mime or "image/jpeg"
