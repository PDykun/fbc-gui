import base64
import html
import io
import os
import re
import threading
import xml.etree.ElementTree as ET
import zipfile
from xml.parsers import expat as _xml_expat

from core.fb2.common import (
    COVER_TARGET_SIZE,
    HAS_LXML,
    HAS_PIL,
    LXML_ET,
    MAX_FB2_XML_BYTES,
    XLINK_NS,
    Image,
    ImageOps,
    get_facade_attr,
    logger,
    normalize_isbn,
)
from core.fs_utils import decode_bytes_with_fallback
from core.zip_security import (
    ZipReadBudget,
    ZipSecurityError,
    read_zip_entry_streaming,
    validate_zip_entries_count,
)

MAX_FB2_ARCHIVE_TOTAL_BYTES = 500 * 1024 * 1024

_XML_ILLEGAL_CHARS_RE = re.compile(r'[\x00-\x08\x0b\x0c\x0e-\x1f]')
_XML_ENCODING_RE = re.compile(rb'encoding\s*=\s*["\']([^"\']+)["\']', re.IGNORECASE)
_BARE_AMP_RE = re.compile(r'&(?!(?:[a-zA-Z][a-zA-Z0-9._-]*|#\d+|#x[0-9a-fA-F]+);)')
_FICTIONBOOK_TAG_RE = re.compile(r'<FictionBook\b[^>]*>', re.IGNORECASE)
_COVERPAGE_RE = re.compile(r'<coverpage\b[^>]*>(.*?)</coverpage>', re.IGNORECASE | re.DOTALL)
_COVER_HREF_RE = re.compile(r'href\s*=\s*["\']#([^"\']+)["\']', re.IGNORECASE)
_BINARY_TAG_RE = re.compile(r'<binary\b([^>]*)>(.*?)</binary>', re.IGNORECASE | re.DOTALL)
_ATTR_ID_RE = re.compile(r'\bid\s*=\s*["\']([^"\']+)["\']', re.IGNORECASE)
_ATTR_CTYPE_RE = re.compile(r'content-type\s*=\s*["\']([^"\']+)["\']', re.IGNORECASE)


def _read_zip_entry_limited(zf, member_name, max_bytes=MAX_FB2_XML_BYTES, budget=None):
    """Безопасно потоково читает запись из ZIP-архива с защитой от zip-бомб и поддельных заголовков."""
    return read_zip_entry_streaming(zf, member_name, max_bytes=max_bytes, budget=budget)


def _read_plain_file_limited(filepath, max_bytes=MAX_FB2_XML_BYTES):
    """Безопасно читает обычный .fb2-файл с ограничением максимального размера."""
    if os.path.getsize(filepath) > max_bytes:
        raise ValueError(f"FB2 file exceeds size limit ({max_bytes} bytes): {filepath}")
    with open(filepath, 'rb') as f:
        data = f.read(max_bytes + 1)
    if len(data) > max_bytes:
        raise ValueError(f"FB2 file exceeds size limit ({max_bytes} bytes): {filepath}")
    return data


def extract_fb2_xml(filepath):
    low = filepath.lower()
    if low.endswith('.fb3'):
        from core.fb3_importer import fb3_file_to_fb2_bytes
        return fb3_file_to_fb2_bytes(filepath)
    if low.endswith('.zip'):
        with zipfile.ZipFile(filepath, 'r') as z:
            for info in validate_zip_entries_count(z):
                if info.is_dir():
                    continue
                fname_low = info.filename.lower()
                if fname_low.endswith('.fb2'):
                    return _read_zip_entry_limited(z, info)
                if fname_low.endswith('.fb3'):
                    from core.fb3_importer import fb3_bytes_to_fb2_bytes
                    raw = _read_zip_entry_limited(z, info)
                    return fb3_bytes_to_fb2_bytes(raw, source_name=os.path.basename(info.filename))
    else:
        return _read_plain_file_limited(filepath)
    return None


SUPPORTED_BOOK_EXTENSIONS = ('.fb2', '.fb3', '.zip', '.epub', '.docx', '.txt', '.md', '.mobi', '.prc', '.azw', '.azw3', '.cbz', '.cbr', '.pdf')


def detect_source_format(filepath, archive_entry=None):
    """Определяет короткую метку формата исходного файла книги ('FB2', 'FB2.ZIP', 'FB3', 'EPUB', 'EPUB3', 'DOCX', 'MOBI', 'AZW3', 'TXT', 'MD', ...)."""
    low = str(filepath or "").lower()
    if low.endswith((".fb3", ".fb3.zip")) or (archive_entry and str(archive_entry).lower().endswith(".fb3")):
        return "FB3"
    if low.endswith(".epub"):
        from core.epub_importer import detect_epub_format_badge
        return detect_epub_format_badge(filepath)
    if low.endswith((".mobi", ".prc", ".azw", ".azw3")):
        from core.mobi_importer import detect_mobi_format_badge
        return detect_mobi_format_badge(filepath)
    if archive_entry or low.endswith(".zip"):
        return "FB2.ZIP"
    if low.endswith(".fb2"):
        return "FB2"
    for ext, label in (
        (".cbz", "CBZ"),
        (".cbr", "CBR"),
        (".docx", "DOCX"),
        (".pdf", "PDF"),
        (".kfx", "KFX"),
        (".azw8", "KFX"),
        (".txt", "TXT"),
        (".md", "MD"),
    ):
        if low.endswith(ext):
            return label
    return ""


def collect_book_paths(paths):
    """Рекурсивно собирает пути к .fb2, .zip и .epub файлам из списка файлов и папок."""
    collected = []
    seen = set()

    def _add(fp):
        norm = os.path.abspath(fp)
        if norm not in seen:
            seen.add(norm)
            collected.append(fp)

    for raw_path in paths:
        if not raw_path:
            continue
        if os.path.isdir(raw_path):
            for root_dir, dirs, files in os.walk(raw_path):
                dirs[:] = sorted(d for d in dirs if not d.startswith('.') and d != '__MACOSX')
                for fname in sorted(files):
                    if fname.startswith('._'):
                        continue
                    if fname.lower().endswith(SUPPORTED_BOOK_EXTENSIONS):
                        _add(os.path.join(root_dir, fname))
        elif os.path.isfile(raw_path):
            bname = os.path.basename(raw_path)
            if not bname.startswith('._') and raw_path.lower().endswith(SUPPORTED_BOOK_EXTENSIONS):
                _add(raw_path)

    return collected


def collect_startup_paths(argv):
    """Извлекает пути к файлам/папкам из аргументов командной строки, игнорируя флаги (в т.ч. macOS -psn_*)."""
    paths = []
    seen = set()
    for arg in (argv or [])[1:]:
        if not arg or arg.startswith("-"):
            continue
        candidate = arg
        if candidate.startswith("file://"):
            from urllib.parse import unquote, urlparse
            parsed = urlparse(candidate)
            candidate = unquote(parsed.path)
            if os.name == "nt" and len(candidate) >= 3 and candidate[0] == "/" and candidate[2] == ":":
                candidate = candidate[1:]
        if not os.path.exists(candidate):
            continue
        if os.path.isdir(candidate) or candidate.lower().endswith(SUPPORTED_BOOK_EXTENSIONS):
            norm = os.path.abspath(candidate)
            if norm not in seen:
                seen.add(norm)
                paths.append(candidate)
    return paths


def book_matches_filter(data, query="", status_filter="all", target_name=""):
    """Проверяет, соответствует ли запись книги текстовому поиску и фильтру статуса."""
    if not isinstance(data, dict):
        return False

    sf = (status_filter or "all").strip().lower()
    st = (data.get("status") or "").strip().lower()
    if sf == "ok" and st != "ok":
        return False
    if sf == "error" and st != "error":
        return False
    if sf == "pending" and st in ("ok", "error"):
        return False
    if sf == "warnings" and not (data.get("warnings") or []):
        return False

    q = (query or "").strip().lower()
    if not q:
        return True

    meta = data.get("meta") or {}
    genres_str = " ".join(meta.get("genres") or [])
    haystack_parts = [
        data.get("display_name") or "",
        os.path.basename(data.get("path") or ""),
        meta.get("last") or "",
        meta.get("first") or "",
        meta.get("mid") or "",
        meta.get("series") or "",
        meta.get("num") or "",
        meta.get("title") or "",
        genres_str,
        meta.get("lang") or "",
        meta.get("publisher") or "",
        meta.get("isbn") or "",
        normalize_isbn(meta.get("isbn") or ""),
        target_name or "",
    ]
    haystack = " ".join(str(p) for p in haystack_parts if p).lower()
    return all(token in haystack for token in q.split())


def iter_fb2_from_file(filepath, *, on_error=None):
    """Генерирует кортежи (source_key, archive_entry, display_name, xml_bytes) для FB2, ZIP и EPUB."""
    abs_path = os.path.abspath(filepath)
    base_name = os.path.basename(filepath)
    low = filepath.lower()

    def _report_error(name, code, exc_or_msg):
        if on_error is not None:
            on_error(name, code, str(exc_or_msg or ""))

    if low.endswith('.fb3'):
        from core.fb3_importer import Fb3DrmError, fb3_file_to_fb2_bytes

        try:
            xml_bytes = fb3_file_to_fb2_bytes(filepath)
            if xml_bytes:
                yield (abs_path, None, base_name, xml_bytes)
        except Fb3DrmError:
            raise
        except Exception as e:
            logger.warning("Не удалось импортировать FB3 %s: %s", filepath, e)
            _report_error(base_name, "parse_error", e)
        return

    if low.endswith('.epub'):
        from core.epub_importer import EpubDrmError, epub_to_fb2_bytes

        try:
            xml_bytes = epub_to_fb2_bytes(filepath)
            if xml_bytes:
                yield (abs_path, None, base_name, xml_bytes)
        except EpubDrmError:
            raise
        except Exception as e:
            logger.warning("Не удалось импортировать EPUB %s: %s", filepath, e)
            _report_error(base_name, "parse_error", e)
        return

    if low.endswith(('.mobi', '.prc', '.azw', '.azw3')):
        from core.mobi_importer import MobiDrmError, mobi_to_fb2_bytes

        try:
            xml_bytes = mobi_to_fb2_bytes(filepath)
            if xml_bytes:
                yield (abs_path, None, base_name, xml_bytes)
        except MobiDrmError:
            raise
        except Exception as e:
            logger.warning("Не удалось импортировать MOBI/PRC/AZW %s: %s", filepath, e)
            _report_error(base_name, "parse_error", e)
        return

    if low.endswith(('.docx', '.txt', '.md')):
        from core.doc_importer import docx_to_fb2_bytes, md_to_fb2_bytes, txt_to_fb2_bytes

        try:
            if low.endswith('.docx'):
                xml_bytes = docx_to_fb2_bytes(filepath)
            elif low.endswith('.md'):
                xml_bytes = md_to_fb2_bytes(filepath)
            else:
                xml_bytes = txt_to_fb2_bytes(filepath)
            if xml_bytes:
                yield (abs_path, None, base_name, xml_bytes)
        except Exception as e:
            logger.warning("Не удалось импортировать документ %s: %s", filepath, e)
            _report_error(base_name, "parse_error", e)
        return

    if low.endswith('.pdf'):
        from core.pdf_text_importer import pdf_to_fb2_bytes

        try:
            xml_bytes = pdf_to_fb2_bytes(filepath)
            if xml_bytes:
                yield (abs_path, None, base_name, xml_bytes)
        except Exception as e:
            logger.warning("Не удалось импортировать текстовый PDF %s: %s", filepath, e)
            _report_error(base_name, "parse_error", e)
        return

    if low.endswith('.zip'):
        from core.fb3_importer import Fb3DrmError, fb3_bytes_to_fb2_bytes

        try:
            with zipfile.ZipFile(filepath, 'r') as z:
                fb2_infos = []
                for info in validate_zip_entries_count(z):
                    if info.is_dir():
                        continue
                    name = info.filename
                    parts = name.replace('\\', '/').split('/')
                    if '__MACOSX' in parts or (parts and parts[-1].startswith('._')):
                        continue
                    if name.lower().endswith(('.fb2', '.fb3')):
                        fb2_infos.append(info)

                fb2_infos.sort(key=lambda it: it.filename)
                multi = len(fb2_infos) > 1
                budget = ZipReadBudget(
                    max_total_bytes=MAX_FB2_ARCHIVE_TOTAL_BYTES,
                    max_entry_bytes=MAX_FB2_XML_BYTES,
                )
                for info in fb2_infos:
                    entry_name = info.filename
                    inner_base = os.path.basename(entry_name.replace('\\', '/'))
                    display_name = f"{base_name} / {inner_base}" if multi else base_name
                    try:
                        xml_bytes = _read_zip_entry_limited(z, info, budget=budget)
                        if entry_name.lower().endswith('.fb3') and xml_bytes:
                            xml_bytes = fb3_bytes_to_fb2_bytes(xml_bytes, source_name=inner_base)
                    except Fb3DrmError:
                        raise
                    except ZipSecurityError as sec_err:
                        logger.warning("ZIP-архив %s отклонён по лимиту безопасности: %s", filepath, sec_err)
                        _report_error(base_name, "parse_error", sec_err)
                        break
                    except Exception as e:
                        logger.warning("Не удалось прочитать запись %s из ZIP %s: %s", entry_name, filepath, e)
                        _report_error(display_name, "parse_error", e)
                        continue
                    if not xml_bytes:
                        continue
                    source_key = f"{abs_path}::{entry_name}"
                    yield (source_key, entry_name, display_name, xml_bytes)
        except Fb3DrmError:
            raise
        except Exception as e:
            logger.warning("Не удалось открыть ZIP-архив %s: %s", filepath, e)
            _report_error(base_name, "parse_error", e)
            return
    else:
        try:
            xml_bytes = _read_plain_file_limited(filepath)
            if xml_bytes:
                yield (abs_path, None, base_name, xml_bytes)
        except Exception as e:
            logger.warning("Не удалось прочитать файл %s: %s", filepath, e)
            _report_error(base_name, "parse_error", e)
            return


def extract_all_fb2_from_file(filepath):
    """Возвращает список (source_key, display_name, xml_bytes) для всех FB2/EPUB внутри файла или ZIP-архива."""
    return [(sk, dn, xb) for sk, _ae, dn, xb in iter_fb2_from_file(filepath)]


def load_book_xml(filepath, archive_entry=None):
    """Лениво загружает сырые байты FB2 с диска, из ZIP-архива или преобразует FB3/EPUB/документы в FB2."""
    if not filepath or not os.path.isfile(filepath):
        return None
    try:
        if archive_entry is not None:
            with zipfile.ZipFile(filepath, 'r') as z:
                raw = _read_zip_entry_limited(z, archive_entry)
            if raw and str(archive_entry).lower().endswith('.fb3'):
                from core.fb3_importer import fb3_bytes_to_fb2_bytes
                return fb3_bytes_to_fb2_bytes(raw, source_name=os.path.basename(archive_entry))
            return raw
        low = filepath.lower()
        if low.endswith('.fb3'):
            from core.fb3_importer import fb3_file_to_fb2_bytes
            return fb3_file_to_fb2_bytes(filepath)
        if low.endswith('.epub'):
            from core.epub_importer import epub_to_fb2_bytes
            return epub_to_fb2_bytes(filepath)
        if low.endswith(('.mobi', '.prc', '.azw', '.azw3')):
            from core.mobi_importer import mobi_to_fb2_bytes
            return mobi_to_fb2_bytes(filepath)
        if low.endswith('.docx'):
            from core.doc_importer import docx_to_fb2_bytes
            return docx_to_fb2_bytes(filepath)
        if low.endswith('.md'):
            from core.doc_importer import md_to_fb2_bytes
            return md_to_fb2_bytes(filepath)
        if low.endswith('.txt'):
            from core.doc_importer import txt_to_fb2_bytes
            return txt_to_fb2_bytes(filepath)
        if low.endswith('.pdf'):
            from core.pdf_text_importer import pdf_to_fb2_bytes
            return pdf_to_fb2_bytes(filepath)
        if low.endswith('.zip'):
            return extract_fb2_xml(filepath)
        return _read_plain_file_limited(filepath)
    except Exception as e:
        logger.warning("Не удалось прочитать исходную книгу %s (%s): %s", filepath, archive_entry or "", e)
        return None


def get_book_xml(data):
    """Возвращает XML книги из сессионного оверлея, кэша (если есть) или загружает с диска по требованию."""
    if not isinstance(data, dict):
        return None
    cleaned_path = data.get("cleaned_xml_path")
    if cleaned_path and os.path.isfile(cleaned_path):
        try:
            return _read_plain_file_limited(cleaned_path)
        except Exception as e:
            logger.warning("Не удалось прочитать очищенный оверлей FB2 %s: %s", cleaned_path, e)
    cached = data.get('xml')
    if cached:
        return cached
    return load_book_xml(data.get('path'), data.get('archive_entry'))


def _decode_fb2_text(xml_bytes):
    """Декодирует байты FB2 с учётом BOM (включая UTF-16/UTF-32), объявленной кодировки и фоллбэков."""
    if isinstance(xml_bytes, str):
        text = xml_bytes
    else:
        raw = bytes(xml_bytes)
        text = None

        # 1. Сначала определяем UTF-32/UTF-16 BOM и BOM-less UTF-16 ДО поиска ASCII b'<',
        # иначе raw.find(b'<') срежет BOM или нарушит 2-байтовое выравнивание UTF-16BE.
        if raw.startswith((b'\xff\xfe\x00\x00', b'\x00\x00\xfe\xff')):
            text = raw.decode('utf-32', errors='replace')
        elif raw.startswith((b'\xff\xfe', b'\xfe\xff')):
            text = raw.decode('utf-16', errors='replace')
        else:
            head = raw[:256]
            utf16_bom_idx = -1
            for bom in (b'\xff\xfe', b'\xfe\xff'):
                pos = head.find(bom)
                if pos != -1 and (utf16_bom_idx == -1 or pos < utf16_bom_idx):
                    utf16_bom_idx = pos
            if utf16_bom_idx != -1:
                ascii_xml_pos = head.find(b'<?xml')
                if ascii_xml_pos == -1 or utf16_bom_idx < ascii_xml_pos:
                    try:
                        cand = raw[utf16_bom_idx:].decode('utf-16')
                        if '<' in cand:
                            text = cand
                    except UnicodeDecodeError:
                        pass
            if text is None:
                for marker, enc in (
                    (b'<\x00?\x00x\x00m\x00l\x00', 'utf-16-le'),
                    (b'<\x00F\x00i\x00c\x00t\x00i\x00o\x00n\x00B\x00o\x00o\x00k\x00', 'utf-16-le'),
                    (b'\x00<\x00?\x00x\x00m\x00l', 'utf-16-be'),
                    (b'\x00<\x00F\x00i\x00c\x00t\x00i\x00o\x00n\x00B\x00o\x00o\x00k', 'utf-16-be'),
                ):
                    pos = head.find(marker)
                    if pos != -1:
                        try:
                            text = raw[pos:].decode(enc)
                            break
                        except UnicodeDecodeError:
                            pass

        if text is not None:
            first_lt_str = text.find('<')
            if first_lt_str > 0:
                text = text[first_lt_str:]
        else:
            raw = raw.lstrip(b'\xef\xbb\xbf\r\n\t ')
            first_lt = raw.find(b'<')
            if first_lt > 0:
                raw = raw[first_lt:]
            declared = None
            m_enc = _XML_ENCODING_RE.search(raw[:256])
            if m_enc:
                try:
                    cand = m_enc.group(1).decode('ascii', errors='ignore').strip()
                    if cand:
                        declared = cand
                except Exception as e:
                    logger.debug("Не удалось извлечь объявленную кодировку XML: %s", e)
            text = decode_bytes_with_fallback(raw, declared_encoding=declared, detect_bomless_utf16=False)
    return _XML_ILLEGAL_CHARS_RE.sub('', text)


def _sanitize_fb2_xml_text(text):
    """Исправляет частые дефекты битых FB2: неэкранированные &, кодировку в заголовке и отсутствующий xmlns:l."""
    clean = _BARE_AMP_RE.sub('&amp;', text)
    clean = re.sub(
        r'(<\?xml\b[^>]*?encoding\s*=\s*)(["\'])[^"\']+\2',
        r'\1\2utf-8\2',
        clean,
        count=1,
        flags=re.IGNORECASE,
    )
    m_root = _FICTIONBOOK_TAG_RE.search(clean)
    if m_root:
        root_tag = m_root.group(0)
        updated_tag = root_tag
        if 'l:href' in clean and 'xmlns:l=' not in updated_tag:
            updated_tag = updated_tag[:-1] + f' xmlns:l="{XLINK_NS}">'
        if 'xlink:href' in clean and 'xmlns:xlink=' not in updated_tag:
            updated_tag = updated_tag[:-1] + f' xmlns:xlink="{XLINK_NS}">'
        if updated_tag != root_tag:
            clean = clean[:m_root.start()] + updated_tag + clean[m_root.end():]
    return clean


MAX_COVER_IMAGE_PIXELS = 40_000_000


class _DisallowedXmlDeclarationError(ValueError):
    pass


class _XmlPrologEnded(Exception):
    pass


def _has_disallowed_xml_declarations(raw_bytes):
    """Проверяет наличие запрещённых DOCTYPE/ENTITY в прологе (включая UTF-16/UTF-32 и смещения >64 КБ)."""
    if not raw_bytes:
        return False
    raw = raw_bytes if isinstance(raw_bytes, (bytes, bytearray)) else str(raw_bytes).encode('utf-8', errors='ignore')
    head = raw[:65536].lower()
    if b'<!doctype' in head or b'<!entity' in head:
        return True

    def _reject(*_args):
        raise _DisallowedXmlDeclarationError("DOCTYPE/ENTITY")

    def _stop_after_prolog(*_args):
        raise _XmlPrologEnded()

    parser = _xml_expat.ParserCreate()
    parser.StartDoctypeDeclHandler = _reject
    parser.EntityDeclHandler = _reject
    parser.StartElementHandler = _stop_after_prolog
    chunk_size = 65536
    total_len = len(raw)
    try:
        for offset in range(0, total_len, chunk_size):
            end = offset + chunk_size
            parser.Parse(raw[offset:end], end >= total_len)
    except _XmlPrologEnded:
        return False
    except _DisallowedXmlDeclarationError:
        return True
    except _xml_expat.ExpatError:
        try:
            decoded_low = _decode_fb2_text(raw).lower()
            if '<!doctype' in decoded_low or '<!entity' in decoded_low:
                return True
        except Exception:
            pass
    return False


def _parse_fb2_root_with_validity(xml_bytes):
    """Парсит FB2 и возвращает (root, strict_valid) за один проход (избегая двойного разбора)."""
    if _has_disallowed_xml_declarations(xml_bytes):
        logger.warning("Отклонён FB2 с объявлением DOCTYPE/ENTITY")
        return None, False
    try:
        return ET.fromstring(xml_bytes), True
    except Exception as e:
        logger.debug("Прямой XML-парсинг FB2 не удался, пробуем санитизацию: %s", e)

    clean_bytes = None
    try:
        clean_text = _sanitize_fb2_xml_text(_decode_fb2_text(xml_bytes))
        clean_bytes = clean_text.encode('utf-8')
        return ET.fromstring(clean_bytes), False
    except Exception as e:
        logger.debug("XML-парсинг FB2 после санитизации не удался: %s", e)

    has_lxml = get_facade_attr("HAS_LXML", HAS_LXML)
    lxml_et = get_facade_attr("LXML_ET", LXML_ET)
    if has_lxml and lxml_et is not None:
        try:
            parser = lxml_et.XMLParser(
                recover=True,
                resolve_entities=False,
                no_network=True,
                load_dtd=False,
                huge_tree=False,
            )
            l_root = lxml_et.fromstring(clean_bytes or xml_bytes, parser=parser)
            if l_root is not None:
                return ET.fromstring(lxml_et.tostring(l_root, encoding='utf-8')), False
        except Exception as e:
            logger.debug("Восстанавливающий парсинг FB2 через lxml не удался: %s", e)

    return None, False


def _parse_fb2_root(xml_bytes):
    """Пытается распарсить FB2: сначала напрямую, затем после санитизации и через lxml (если доступен)."""
    root, _ = _parse_fb2_root_with_validity(xml_bytes)
    return root


def _get_root_ns_uri(root):
    if root is not None and root.tag.startswith('{'):
        return root.tag[1:].split('}', 1)[0]
    return ""


_XML_SERIALIZE_LOCK = threading.Lock()


def serialize_xml_with_namespaces(root, default_ns="", extra_ns=None):
    """Потокобезопасно сериализует ElementTree в UTF-8 XML с нужными пространствами имён.

    Не допускает взаимного затирания глобального ET._namespace_map между FB2, OPDS и EPUB/DOCX.
    """
    desired = {}
    if default_ns:
        desired[""] = default_ns
    if extra_ns:
        for prefix, uri in extra_ns.items():
            if uri:
                desired[prefix] = uri
    with _XML_SERIALIZE_LOCK:
        if not desired:
            return ET.tostring(root, encoding="utf-8", xml_declaration=True)
        saved_map = dict(ET._namespace_map)
        try:
            for prefix, uri in desired.items():
                ET.register_namespace(prefix, uri)
            return ET.tostring(root, encoding="utf-8", xml_declaration=True)
        finally:
            ET._namespace_map.clear()
            ET._namespace_map.update(saved_map)


def serialize_fb2_root(root):
    """Сериализует дерево FB2 в UTF-8 XML без префикса ns0: у <FictionBook> (совместимо с fb2cng)."""
    root_ns = _get_root_ns_uri(root)
    return serialize_xml_with_namespaces(
        root,
        default_ns=root_ns,
        extra_ns={"l": XLINK_NS},
    )


def _qtag(ns_uri, local_name):
    return f'{{{ns_uri}}}{local_name}' if ns_uri else local_name


def _local_tag(el):
    tag = el.tag if isinstance(el.tag, str) else ""
    return tag.rsplit("}", 1)[-1].lower()


def _find_title_info(root):
    ns_uri = _get_root_ns_uri(root)
    if ns_uri:
        ti = root.find(f'.//{{{ns_uri}}}description/{{{ns_uri}}}title-info')
        if ti is not None:
            return ti, ns_uri
    ti = root.find('.//description/title-info')
    if ti is not None:
        return ti, ""
    for el in root.iter():
        if el.tag.endswith('title-info'):
            el_ns = el.tag[1:].split('}', 1)[0] if el.tag.startswith('{') else ""
            return el, el_ns
    return None, ns_uri


def _extract_cover_fallback(xml_bytes):
    """Резервное извлечение обложки из битого FB2 регулярными выражениями."""
    text = _decode_fb2_text(xml_bytes)
    cover_id = None
    m_cp = _COVERPAGE_RE.search(text)
    if m_cp:
        m_href = _COVER_HREF_RE.search(m_cp.group(1))
        if m_href:
            cover_id = html.unescape(m_href.group(1).strip())

    first_img = None
    for m_bin in _BINARY_TAG_RE.finditer(text):
        attrs, b64_body = m_bin.group(1), m_bin.group(2)
        m_id = _ATTR_ID_RE.search(attrs)
        m_ct = _ATTR_CTYPE_RE.search(attrs)
        bin_id = html.unescape(m_id.group(1).strip()) if m_id else ""
        ctype = m_ct.group(1).strip() if m_ct else "image/jpeg"
        if cover_id and bin_id == cover_id:
            try:
                return base64.b64decode("".join(b64_body.split())), ctype
            except Exception as e:
                logger.debug("Не удалось декодировать обложку (fallback, id=%s): %s", bin_id, e)
        if first_img is None and ctype.lower().startswith('image/'):
            try:
                first_img = (base64.b64decode("".join(b64_body.split())), ctype)
            except Exception as e:
                logger.debug("Не удалось декодировать запасное изображение (id=%s): %s", bin_id, e)
    return first_img if first_img else (None, None)


def extract_cover_from_fb2(xml_bytes, root=None):
    try:
        if root is None:
            root = _parse_fb2_root(xml_bytes)
        if root is None:
            return _extract_cover_fallback(xml_bytes)
        ti, ns_uri = _find_title_info(root)
        cover_id = None
        if ti is not None:
            cp = ti.find(_qtag(ns_uri, 'coverpage'))
            cover_img = cp.find(_qtag(ns_uri, 'image')) if cp is not None else None
            if cover_img is not None:
                for k, v in cover_img.attrib.items():
                    if k.endswith('href') and v.startswith('#'):
                        cover_id = v[1:]
                        break
        root_ns = _get_root_ns_uri(root)
        binaries = root.findall(_qtag(root_ns, 'binary'))
        if not binaries:
            binaries = [el for el in root.iter() if el.tag.endswith('binary')]
        if cover_id:
            for bin_el in binaries:
                if bin_el.attrib.get('id') == cover_id and bin_el.text:
                    return base64.b64decode("".join(bin_el.text.split())), bin_el.attrib.get('content-type', 'image/jpeg')
        for bin_el in binaries:
            if bin_el.attrib.get('content-type', '').startswith('image/') and bin_el.text:
                return base64.b64decode("".join(bin_el.text.split())), bin_el.attrib.get('content-type')
    except Exception:
        try:
            return _extract_cover_fallback(xml_bytes)
        except Exception as e:
            logger.debug("Fallback-извлечение обложки FB2 не удалось: %s", e)
    return None, None


MAX_COVER_FILE_BYTES = 32 * 1024 * 1024  # 32 МБ лимит для файла обложки перед декодированием


def fit_image_to_cover_size(image_path, target_size=COVER_TARGET_SIZE, max_file_bytes=MAX_COVER_FILE_BYTES):
    target_w, target_h = target_size
    if max_file_bytes and os.path.getsize(image_path) > max_file_bytes:
        raise ValueError(f"Cover image exceeds size limit ({max_file_bytes} bytes): {image_path}")
    with open(image_path, "rb") as f:
        raw_bytes = f.read(max_file_bytes + 1) if max_file_bytes else f.read()
    if max_file_bytes and len(raw_bytes) > max_file_bytes:
        raise ValueError(f"Cover image exceeds size limit ({max_file_bytes} bytes): {image_path}")
    if get_facade_attr("HAS_PIL", HAS_PIL) and Image is not None and ImageOps is not None:
        from core.image_optimizer import open_raster_image_safely

        im = open_raster_image_safely(raw_bytes, max_pixels=MAX_COVER_IMAGE_PIXELS, load=True)
        if im is not None:
            try:
                rgb = im.convert("RGB")
                fitted = ImageOps.fit(rgb, (target_w, target_h), method=Image.Resampling.LANCZOS)
                out = io.BytesIO()
                fitted.save(out, format="JPEG", quality=92)
                return out.getvalue(), "image/jpeg"
            finally:
                im.close()
    ext = os.path.splitext(image_path)[1].lower()
    mime = {
        ".png": "image/png",
        ".webp": "image/webp",
        ".gif": "image/gif",
    }.get(ext, "image/jpeg")
    return raw_bytes, mime

