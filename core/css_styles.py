"""Состояние стилей CSS, валидация и парсинг шрифтов, санитизация и генерация ebook_styles.css.

Чистый Python-модуль без зависимостей от PyQt6.
"""

from __future__ import annotations

import os
import re
import struct
import sys

from core.logger import get_logger

BASE_FONT_SIZE_OPTIONS = (
    "default",
    "8pt", "9pt", "10pt", "10.5pt", "11pt", "12pt",
    "13pt", "14pt", "16pt", "18pt", "20pt", "22pt", "24pt",
)

_BASE_FONT_SIZE_RE = re.compile(r"^(\d+(?:\.\d+)?)(pt|px|em|rem|%|mm|cm|in)$", re.IGNORECASE)
_CSS_MARGIN_RE = re.compile(r"^(?:-?\d+(?:\.\d+)?(?:pt|px|em|rem|%|mm|cm|in)|0|auto)$", re.IGNORECASE)
CUSTOM_CSS_MARKER = "/* === CUSTOM CSS === */"

DEFAULT_CSS_UI_STATE = {
    "font_para": "PT-Astra-Serif_Regular.ttf",
    "font_drop": "PomorskyUnicode.otf",
    "font_title": "PT-Astra-Serif_Regular.ttf",
    "font_author": "PT-Astra-Serif_Regular.ttf",
    "base_font_size": "default",
    "pdf_frame": "0",
    "page_margin_left": "10px",
    "page_margin_right": "10px",
    "page_margin_top": "10px",
    "page_margin_bottom": "5px",
    "h1_sz": "150%",
    "h1_cl": "red",
    "h1_al": "center",
    "auth_sz": "110%",
    "auth_cl": "green",
    "auth_al": "center",
    "auth_style": "italic",
    "h2_sz": "130%",
    "h2_cl": "blue",
    "h2_al": "center",
    "h3_sz": "120%",
    "h3_cl": "dimgray",
    "h3_al": "center",
    "h4_sz": "120%",
    "h4_cl": "green",
    "h4_al": "center",
    "h5_sz": "120%",
    "h5_cl": "magenta",
    "h5_al": "center",
    "p_align": "justify",
    "text_indent": "1em",
    "p_margin_top": "0pt",
    "p_margin_bottom": "0pt",
    "p_margin_left": "0pt",
    "p_margin_right": "0pt",
    "sub_align": "center",
    "drop_color": "red",
    "drop_size": "4em",
    "anno_size": "70%",
    "anno_color": "blue",
    "anno_align": "justify",
    "anno_style": "normal",
    "epi_size": "100%",
    "epi_color": "dimgray",
    "epi_align": "right",
    "epi_style": "italic",
    "poem_size": "70%",
    "poem_color": "purple",
    "poem_align": "left",
    "poem_style": "italic",
    "note_size": "70%",
    "note_color": "black",
    "note_bg": "#e6e6fa",
    "note_border": "1px #505050 solid",
    "note_style": "italic",
    "img_align": "center",
    "img_width": "100%",
    "img_cap_sz": "85%",
    "img_cap_cl": "dimgray",
    "img_cap_st": "italic",
    "custom_css": "",
}

MONOCHROME_CSS_UI_STATE = {
    **DEFAULT_CSS_UI_STATE,
    "h1_cl": "black",
    "auth_cl": "dimgray",
    "h2_cl": "black",
    "h3_cl": "dimgray",
    "h4_cl": "black",
    "h5_cl": "dimgray",
    "drop_color": "black",
    "anno_color": "dimgray",
    "epi_color": "dimgray",
    "poem_color": "black",
    "note_color": "black",
    "note_bg": "#f4f4f4",
    "note_border": "1px #505050 solid",
    "img_cap_cl": "dimgray",
}


def get_default_css_ui_state():
    """Возвращает эталонное состояние стилей (как сразу после установки, цветной вариант)."""
    return dict(DEFAULT_CSS_UI_STATE)


def get_monochrome_css_ui_state():
    """Возвращает эталонное чёрно-белое состояние стилей для монохромных ридеров."""
    return dict(MONOCHROME_CSS_UI_STATE)


VALID_FONT_EXTENSIONS = (".ttf", ".otf", ".woff", ".woff2")
_FONT_MAGIC_HEADERS = (
    b"\x00\x01\x00\x00",  # TrueType
    b"OTTO",              # OpenType CFF
    b"true",              # Apple TrueType
    b"typ1",              # PostScript Type 1 sfnt
    b"ttcf",              # TrueType Collection
    b"wOFF",              # WOFF
    b"wOF2",              # WOFF2
)

MAX_FONT_FILE_BYTES = 50 * 1024 * 1024  # 50 МБ лимит для файла шрифта


def _get_max_font_file_bytes() -> int:
    """Возвращает лимит размера файла шрифта с учётом возможного патча в core.css_preview."""
    facade = sys.modules.get("core.css_preview")
    if facade is not None:
        return int(getattr(facade, "MAX_FONT_FILE_BYTES", MAX_FONT_FILE_BYTES))
    return MAX_FONT_FILE_BYTES


def is_valid_font_file(filepath):
    """Проверяет расширение и заголовок файла шрифта (.ttf/.otf/.woff/.woff2)."""
    if not filepath or not os.path.isfile(filepath):
        return False
    if not filepath.lower().endswith(VALID_FONT_EXTENSIONS):
        return False
    try:
        with open(filepath, "rb") as fh:
            hdr = fh.read(4)
        return hdr in _FONT_MAGIC_HEADERS
    except OSError:
        return False


def install_user_fonts(filepaths, fonts_dir):
    """Валидирует и копирует выбранные пользовательские шрифты в fonts_dir."""
    import shutil

    os.makedirs(fonts_dir, exist_ok=True)
    max_bytes = _get_max_font_file_bytes()
    installed = []
    errors = []
    for raw_path in (filepaths or []):
        if not raw_path:
            continue
        bname = os.path.basename(raw_path)
        if not is_valid_font_file(raw_path):
            errors.append((bname or str(raw_path), "invalid_font"))
            continue
        try:
            if os.path.getsize(raw_path) > max_bytes:
                errors.append((bname, "font_too_large"))
                continue
        except OSError as e:
            errors.append((bname, str(e)))
            continue
        dst = os.path.join(fonts_dir, bname)
        try:
            if os.path.abspath(raw_path) != os.path.abspath(dst):
                shutil.copy2(raw_path, dst)
            installed.append(bname)
        except OSError as e:
            errors.append((bname, str(e)))
    return installed, errors


def parse_ttf_names(font_path):
    """Извлекает метаданные имён (family, full, postscript) из таблицы name TTF/OTF-шрифта."""
    names = {}
    max_bytes = _get_max_font_file_bytes()
    try:
        if os.path.getsize(font_path) > max_bytes:
            return names
        with open(font_path, 'rb') as f:
            data = f.read(max_bytes + 1)
        if len(data) < 12 or len(data) > max_bytes:
            return names
        num_tables = struct.unpack('>H', data[4:6])[0]
        name_table_offset = None
        for i in range(num_tables):
            ent_start = 12 + i * 16
            if ent_start + 16 > len(data):
                break
            entry = data[ent_start : ent_start + 16]
            if entry[0:4] == b'name':
                name_table_offset = struct.unpack('>I', entry[8:12])[0]
                break
        if name_table_offset is None or name_table_offset + 6 > len(data):
            return names
        _, count, string_offset = struct.unpack('>HHH', data[name_table_offset : name_table_offset + 6])
        record_offset = name_table_offset + 6
        storage_offset = name_table_offset + string_offset
        for i in range(count):
            rec_start = record_offset + i * 12
            if rec_start + 12 > len(data):
                break
            rec = data[rec_start : rec_start + 12]
            plat_id, _, _, name_id, length, str_off = struct.unpack('>HHHHHH', rec)
            if name_id in (1, 4, 6):
                s_start = storage_offset + str_off
                if s_start + length > len(data):
                    continue
                str_bytes = data[s_start : s_start + length]
                try:
                    if plat_id in (0, 3):
                        decoded = str_bytes.decode('utf-16-be')
                    elif plat_id == 1:
                        decoded = str_bytes.decode('mac_roman', errors='ignore')
                    else:
                        decoded = str_bytes.decode('latin1', errors='ignore')
                    decoded = decoded.strip('\x00').strip()
                    if decoded and (name_id not in names or plat_id == 3):
                        names[name_id] = decoded
                except Exception as dec_err:
                    get_logger("css_preview").debug("Ошибка декодирования имени TTF %s: %s", font_path, dec_err)
    except Exception as e:
        get_logger("css_preview").warning("Ошибка парсинга TTF %s: %s", font_path, e)
    return names


def parse_css_file_to_state(css_path):
    """Разбирает ebook_styles.css в словарь параметров интерфейса."""
    st = {}
    if not os.path.exists(css_path):
        return st

    with open(css_path, encoding='utf-8') as f:
        content = f.read()

    custom_css = ""
    if CUSTOM_CSS_MARKER in content:
        content, raw_custom = content.split(CUSTOM_CSS_MARKER, 1)
        custom_css = sanitize_custom_css(raw_custom)
    st["custom_css"] = custom_css

    def parse_prop(block_text, prop_name):
        m = re.search(rf'(?:^|[\s;{{]){re.escape(prop_name)}\s*:\s*([^;!}}]+)', block_text)
        return m.group(1).strip() if m else None

    def parse_block(selector_regex, sz_key=None, cl_key=None, al_key=None, st_key=None):
        m = re.search(selector_regex + r'\s*\{([^}]+)\}', content)
        if not m:
            return
        blk = m.group(1)
        if sz_key:
            v = parse_prop(blk, 'font-size')
            if v:
                st[sz_key] = v
        if cl_key:
            v = parse_prop(blk, 'color')
            if v:
                st[cl_key] = v
        if al_key:
            v = parse_prop(blk, 'text-align')
            if v:
                st[al_key] = v
        if st_key:
            v = parse_prop(blk, 'font-style')
            if v:
                st[st_key] = v

    st["base_font_size"] = "default"
    body_m = re.search(r'(?:^|\n)\s*body\s*\{([^}]+)\}', content)
    if body_m:
        bfs = parse_prop(body_m.group(1), 'font-size')
        if bfs:
            st["base_font_size"] = _normalize_base_font_size(bfs)

    st["pdf_frame"] = "0"
    st["page_margin_left"] = DEFAULT_CSS_UI_STATE["page_margin_left"]
    st["page_margin_right"] = DEFAULT_CSS_UI_STATE["page_margin_right"]
    st["page_margin_top"] = DEFAULT_CSS_UI_STATE["page_margin_top"]
    st["page_margin_bottom"] = DEFAULT_CSS_UI_STATE["page_margin_bottom"]
    page_m = re.search(r'@page\s*\{([^}]+)\}', content)
    if page_m:
        page_blk = page_m.group(1)
        pf_val = parse_prop(page_blk, '-fbc-page-frame')
        if pf_val:
            pf_val = pf_val.strip()
            st["pdf_frame"] = "0" if pf_val in ("0", "0pt", "0px", "none") else pf_val
        st.update(
            _parse_margin_sides(
                page_blk,
                (
                    ("page_margin_top", DEFAULT_CSS_UI_STATE["page_margin_top"]),
                    ("page_margin_right", DEFAULT_CSS_UI_STATE["page_margin_right"]),
                    ("page_margin_bottom", DEFAULT_CSS_UI_STATE["page_margin_bottom"]),
                    ("page_margin_left", DEFAULT_CSS_UI_STATE["page_margin_left"]),
                ),
            )
        )

    for name, key in [
        ("dropcaps", "font_drop"),
        ("paragraph", "font_para"),
        ("title-font", "font_title"),
        ("author-font", "font_author")
    ]:
        m = re.search(rf'font-family:\s*"{name}"\s*;\s*src:\s*url\("fonts/([^"]+)"\)', content)
        st[key] = m.group(1) if m else "__none__"

    parse_block(r'\.book-title[^{]*', "h1_sz", "h1_cl", "h1_al")
    parse_block(r'\.book-author[^{]*', "auth_sz", "auth_cl", "auth_al", "auth_style")
    parse_block(r'\.chapter-title-header[^{]*', "h2_sz", "h2_cl", "h2_al")
    parse_block(r'\.section-title-h2\s+\.section-title-header[^{]*', "h3_sz", "h3_cl", "h3_al")
    parse_block(r'\.section-title-h3\s+\.section-title-header[^{]*', "h4_sz", "h4_cl", "h4_al")
    parse_block(r'\.section-title-h4\s+\.section-title-header[^{]*', "h5_sz", "h5_cl", "h5_al")

    parse_block(r'\.section-subtitle[^{]*', al_key="sub_align")
    p_m = re.search(r'(?:^|\n)p\s*\{([^}]+)\}', content)
    if p_m:
        p_blk = p_m.group(1)
        ind = parse_prop(p_blk, 'text-indent')
        if ind:
            st["text_indent"] = ind
        pal = parse_prop(p_blk, 'text-align')
        if pal:
            st["p_align"] = pal
        st.update(
            _parse_margin_sides(
                p_blk,
                (
                    ("p_margin_top", DEFAULT_CSS_UI_STATE["p_margin_top"]),
                    ("p_margin_right", DEFAULT_CSS_UI_STATE["p_margin_right"]),
                    ("p_margin_bottom", DEFAULT_CSS_UI_STATE["p_margin_bottom"]),
                    ("p_margin_left", DEFAULT_CSS_UI_STATE["p_margin_left"]),
                ),
            )
        )

    parse_block(r'\.dropcap[^{]*', sz_key="drop_size", cl_key="drop_color")

    parse_block(r'\.annotation\b[^{]*', "anno_size", "anno_color", "anno_align", "anno_style")
    parse_block(r'\.epigraph\b[^{]*', "epi_size", "epi_color", "epi_align", "epi_style")
    parse_block(r'\.poem\b[^{]*', "poem_size", "poem_color", "poem_align", "poem_style")
    parse_block(r'\.footnote[^{]*', "note_size", "note_color", st_key="note_style")

    fn_m = re.search(r'\.footnote[^{]*\{([^}]+)\}', content)
    if fn_m:
        fn_blk = fn_m.group(1)
        bg = parse_prop(fn_blk, 'background')
        if bg:
            st["note_bg"] = bg
        brd = parse_prop(fn_blk, 'border')
        if brd:
            st["note_border"] = brd

    parse_block(r'\.image\b[^{]*', al_key="img_align")
    im_m = re.search(r'\.image\s+img[^{]*\{([^}]+)\}', content)
    if im_m:
        mw = parse_prop(im_m.group(1), 'max-width')
        if mw:
            st["img_width"] = mw
    parse_block(r'\.image-caption[^{]*', sz_key="img_cap_sz", cl_key="img_cap_cl", st_key="img_cap_st")

    return st


_CSS_UNSAFE_RE = re.compile(r'[<>{};"\'\\\r\n\x00-\x1f]')
_CSS_COMMENT_RE = re.compile(r'/\*.*?\*/|/\*.*$', re.DOTALL)
_CSS_HEX_ESCAPE_RE = re.compile(r'\\([0-9a-fA-F]{1,6})[ \t\r\n\f]?')
_CSS_LINE_CONT_RE = re.compile(r'\\(?:\r\n|[\r\n\f])')
_CSS_SIMPLE_ESCAPE_RE = re.compile(r'\\([^\r\n\f0-9a-fA-F])')
_CSS_FORBIDDEN_TOKEN_RE = re.compile(
    r'(?:url\s*\(|(?:-webkit-)?image-set\s*\(|expression\s*\(|@import\b|javascript\s*:|vbscript\s*:)',
    re.IGNORECASE,
)
_DANGEROUS_CSS_IMPORT_RE = re.compile(r"@import\b[^;{}]*(?:;|$)", re.IGNORECASE)
_DANGEROUS_CSS_EXPR_START_RE = re.compile(r"(?<![a-zA-Z0-9_-])expression\s*\(", re.IGNORECASE)
_DANGEROUS_CSS_BEHAVIOR_RE = re.compile(r"(?:behavior|-moz-binding)\s*:[^;{}]*(?:;|$)", re.IGNORECASE)
_CSS_URL_CALL_RE = re.compile(r"(?<![a-zA-Z0-9_-])url\s*\(([^)]*)\)", re.IGNORECASE)
_SAFE_PRESET_FONT_URL_RE = re.compile(r"^fonts/([A-Za-z0-9._ -]+)$")
_DANGEROUS_CSS_IMAGE_SET_START_RE = re.compile(
    r"(?<![a-zA-Z0-9_-])(?:-webkit-)?image-set\s*\(",
    re.IGNORECASE,
)


def normalize_css_obfuscation(text):
    """Удаляет CSS-комментарии /*...*/ и декодирует CSS escape-последовательности до проверки безопасности."""
    s = str(text if text is not None else "")
    if not s:
        return ""
    s = _CSS_COMMENT_RE.sub("", s)
    s = _CSS_LINE_CONT_RE.sub("", s)

    def _decode_hex(match):
        try:
            cp = int(match.group(1), 16)
            if 0 < cp <= 0x10FFFF:
                return chr(cp)
        except ValueError:
            pass
        return ""

    s = _CSS_HEX_ESCAPE_RE.sub(_decode_hex, s)
    s = _CSS_SIMPLE_ESCAPE_RE.sub(r"\1", s)
    # Повторно снимаем комментарии, если escape-последовательность собрала '/*' или '*/'
    s = _CSS_COMMENT_RE.sub("", s)
    return s


def _sanitize_css_value(val, fallback=""):
    """Очищает значение CSS-свойства от инъекций (<, >, {, }, ;, кавычек, комментариев, escape-обходов)."""
    raw = str(val if val is not None else "")
    normalized = normalize_css_obfuscation(raw)
    if _CSS_FORBIDDEN_TOKEN_RE.search(normalized):
        return fallback
    no_comments = _CSS_COMMENT_RE.sub("", raw)
    s = _CSS_UNSAFE_RE.sub("", no_comments).strip()
    if not s or _CSS_FORBIDDEN_TOKEN_RE.search(s):
        return fallback
    return s


def _sanitize_css_font_family_name(name, fallback="Georgia"):
    """Очищает имя семейства шрифта (например, из parse_ttf_names) перед подстановкой в CSS font-family."""
    clean = _sanitize_css_value(name, "")
    clean = clean.replace(",", " ").replace("`", "").strip()
    if not clean:
        return fallback
    return clean


def _sanitize_font_filename(val, fallback="__none__"):
    """Очищает имя файла шрифта, запрещая path traversal и CSS-инъекции."""
    if val in ("__none__", "Нет", "None", "", None):
        return "__none__"
    base = os.path.basename(str(val).replace("\\", "/"))
    clean = _CSS_UNSAFE_RE.sub("", base).strip()
    if not clean or clean in (".", "..") or ".." in clean or "(" in clean or ")" in clean:
        return fallback
    return clean


def _normalize_base_font_size(val):
    """Нормализует и проверяет значение базового размера шрифта (default или безопасная CSS-величина)."""
    if val is None:
        return "default"
    s = _sanitize_css_value(val, "").strip()
    if not s or s.lower() in (
        "default",
        "auto",
        "initial",
        "inherit",
        "по умолчанию",
        "по умолчанию (ридер)",
        "default (reader)",
    ):
        return "default"
    m = _BASE_FONT_SIZE_RE.fullmatch(s)
    if not m:
        return "default"
    num_str, unit = m.group(1), m.group(2).lower()
    try:
        if float(num_str) <= 0:
            return "default"
    except ValueError:
        return "default"
    return f"{num_str}{unit}"


def _base_font_size_to_px(val, default_px=15.0):
    """Переводит базовый размер шрифта в CSS-пиксели для расчёта перестроения страниц в превью."""
    norm = _normalize_base_font_size(val)
    if norm == "default":
        return float(default_px)
    m = _BASE_FONT_SIZE_RE.fullmatch(norm)
    if not m:
        return float(default_px)
    num = float(m.group(1))
    unit = m.group(2).lower()
    if unit == "pt":
        px = num * (96.0 / 72.0)
    elif unit == "px":
        px = num
    elif unit == "%":
        px = default_px * (num / 100.0)
    elif unit in ("em", "rem"):
        px = default_px * num
    elif unit == "mm":
        px = num * (96.0 / 25.4)
    elif unit == "cm":
        px = num * (96.0 / 2.54)
    elif unit == "in":
        px = num * 96.0
    else:
        px = float(default_px)
    return max(6.0, min(72.0, px))


def _normalize_css_margin(val, fallback="0pt"):
    """Нормализует и проверяет значение отступа CSS (поддерживает отрицательные значения)."""
    if val is None:
        return fallback
    s = _sanitize_css_value(val, "").strip()
    if not s:
        return fallback
    m = _CSS_MARGIN_RE.fullmatch(s)
    if not m:
        return fallback
    return s.lower() if s.lower() == "auto" else s


def _parse_margin_sides(block_text, keys_defaults):
    """Извлекает margin-top/right/bottom/left из CSS-блока с поддержкой shorthand `margin:` и каскада."""
    side_idx = {
        "margin-top": 0,
        "margin-right": 1,
        "margin-bottom": 2,
        "margin-left": 3,
    }
    parsed = {}
    for decl in block_text.split(";"):
        if ":" not in decl:
            continue
        prop, raw_val = decl.split(":", 1)
        prop = prop.strip().lower()
        val = raw_val.split("!", 1)[0].strip()
        if not val:
            continue
        if prop == "margin":
            tokens = val.split()
            if 1 <= len(tokens) <= 4:
                norm_tokens = [_normalize_css_margin(t, "") for t in tokens]
                if all(norm_tokens):
                    if len(norm_tokens) == 1:
                        sides = (norm_tokens[0],) * 4
                    elif len(norm_tokens) == 2:
                        sides = (norm_tokens[0], norm_tokens[1], norm_tokens[0], norm_tokens[1])
                    elif len(norm_tokens) == 3:
                        sides = (norm_tokens[0], norm_tokens[1], norm_tokens[2], norm_tokens[1])
                    else:
                        sides = tuple(norm_tokens)
                    for idx, norm_v in enumerate(sides):
                        parsed[keys_defaults[idx][0]] = norm_v
        elif prop in side_idx:
            idx = side_idx[prop]
            key, default_val = keys_defaults[idx]
            parsed[key] = _normalize_css_margin(val, default_val)
    return parsed


def _sanitize_css_url_match(match):
    """Разрешает только локальные шрифты вида url(\"fonts/<safe_basename>\") без .., / и \\."""
    inner = (match.group(1) or "").strip()
    if len(inner) >= 2 and inner[0] == inner[-1] and inner[0] in ("'", '"'):
        inner = inner[1:-1].strip()
    if not inner or "\\" in inner or ".." in inner or inner.startswith("/"):
        return "none"
    m = _SAFE_PRESET_FONT_URL_RE.fullmatch(inner)
    if not m:
        return "none"
    basename = m.group(1)
    if basename.startswith(".") or ".." in basename:
        return "none"
    return f'url("fonts/{basename}")'


def _strip_css_function_calls(css_text, start_re, replacement="none"):
    """Заменяет вызовы CSS-функций (например, image-set(...)) с учётом вложенных скобок и кавычек."""
    out = []
    pos = 0
    n = len(css_text)
    while pos < n:
        m = start_re.search(css_text, pos)
        if not m:
            out.append(css_text[pos:])
            break
        out.append(css_text[pos : m.start()])
        out.append(replacement)
        idx = m.end()
        depth = 1
        quote = None
        while idx < n and depth > 0:
            ch = css_text[idx]
            if quote is not None:
                if ch == quote:
                    quote = None
            elif ch in ("'", '"'):
                quote = ch
            elif ch == "(":
                depth += 1
            elif ch == ")":
                depth -= 1
            idx += 1
        pos = idx
    return "".join(out)


def _sanitize_preset_css_chunk(css_text):
    """Удаляет потенциально опасные директивы (@import, expression, image-set, небезопасные url) из фрагмента CSS."""
    raw = str(css_text or "")
    if not raw:
        return ""
    cleaned = raw
    for _ in range(5):
        prev = cleaned
        cleaned = normalize_css_obfuscation(cleaned)
        cleaned = _DANGEROUS_CSS_IMPORT_RE.sub("", cleaned)
        cleaned = _strip_css_function_calls(cleaned, _DANGEROUS_CSS_EXPR_START_RE, "")
        cleaned = _DANGEROUS_CSS_BEHAVIOR_RE.sub("", cleaned)
        cleaned = _strip_css_function_calls(cleaned, _DANGEROUS_CSS_IMAGE_SET_START_RE, "none")
        cleaned = _CSS_URL_CALL_RE.sub(_sanitize_css_url_match, cleaned)
        cleaned = cleaned.replace("<", "")
        if cleaned == prev:
            break
    return cleaned


def sanitize_preset_css(css_text):
    """Удаляет потенциально опасные директивы (@import, expression, image-set, небезопасные url) из CSS пресета."""
    raw = str(css_text or "")
    if not raw:
        return ""
    if CUSTOM_CSS_MARKER in raw:
        base_part, custom_part = raw.split(CUSTOM_CSS_MARKER, 1)
        clean_base = _sanitize_preset_css_chunk(base_part).rstrip()
        clean_custom = sanitize_custom_css(custom_part)
        if clean_custom:
            return f"{clean_base}\n\n{CUSTOM_CSS_MARKER}\n{clean_custom}\n"
        return f"{clean_base}\n" if clean_base else ""
    return _sanitize_preset_css_chunk(raw)


def sanitize_custom_css(css_text):
    """Очищает блок дополнительного CSS пользователя от опасных конструкций и маркеров."""
    if not isinstance(css_text, str) or not css_text.strip():
        return ""
    cleaned = _sanitize_preset_css_chunk(css_text.replace(CUSTOM_CSS_MARKER, ""))
    return cleaned.replace(CUSTOM_CSS_MARKER, "").replace("<", "").replace(">", "").strip()


def _sanitize_css_state(st):
    """Возвращает санитизированную копию css_ui_state с безопасными значениями по умолчанию."""
    clean = {}
    for key, default_val in DEFAULT_CSS_UI_STATE.items():
        raw = st.get(key, default_val) if isinstance(st, dict) else default_val
        if key.startswith("font_"):
            clean[key] = _sanitize_font_filename(raw, default_val)
        elif key == "base_font_size":
            clean[key] = _normalize_base_font_size(raw)
        elif key.startswith("page_margin_") or key.startswith("p_margin_"):
            clean[key] = _normalize_css_margin(raw, default_val)
        elif key == "custom_css":
            clean[key] = sanitize_custom_css(raw)
        else:
            clean[key] = _sanitize_css_value(raw, default_val)
    return clean


def _is_italic_font_file(fname):
    stem = os.path.splitext(os.path.basename(fname or ""))[0].lower()
    return bool(re.search(r'(?:italic|oblique|boit|(?:^|[-_\d])it)$', stem))


def _is_bold_font_file(fname):
    stem = os.path.splitext(os.path.basename(fname or ""))[0].lower()
    return bool(re.search(r'(?:bold|black|semibold|demibold|(?:^|[-_\d])bo(?:it)?)$', stem))


def _find_sibling_font_variants(fonts_dir, base_file):
    """Ищет родственные начертания (Italic / Bold / BoldItalic) рядом с выбранным обычным шрифтом."""
    variants = {}
    if not base_file or not fonts_dir or not os.path.isdir(fonts_dir):
        return variants
    if _is_italic_font_file(base_file) or _is_bold_font_file(base_file):
        return variants

    stem, ext = os.path.splitext(base_file)
    candidates = {
        ("normal", "italic"): [],
        ("bold", "normal"): [],
        ("bold", "italic"): [],
    }
    if stem.endswith("_Regular"):
        prefix = stem[:-8]
        candidates[("normal", "italic")].extend([f"{prefix}_Italic{ext}", f"{prefix}-Italic{ext}"])
        candidates[("bold", "normal")].extend([f"{prefix}_Bold{ext}", f"{prefix}-Bold{ext}"])
        candidates[("bold", "italic")].extend(
            [f"{prefix}_Bold-Italic{ext}", f"{prefix}_BoldItalic{ext}", f"{prefix}-BoldItalic{ext}"]
        )
    elif stem.endswith("-Regular"):
        prefix = stem[:-8]
        candidates[("normal", "italic")].extend([f"{prefix}-Italic{ext}", f"{prefix}_Italic{ext}"])
        candidates[("bold", "normal")].extend([f"{prefix}-Bold{ext}", f"{prefix}_Bold{ext}"])
        candidates[("bold", "italic")].extend(
            [f"{prefix}-BoldItalic{ext}", f"{prefix}-Bold-Italic{ext}", f"{prefix}_BoldItalic{ext}"]
        )
    else:
        candidates[("normal", "italic")].extend([f"{stem}It{ext}", f"{stem}-Italic{ext}", f"{stem}_Italic{ext}"])
        candidates[("bold", "normal")].extend([f"{stem}Bo{ext}", f"{stem}-Bold{ext}", f"{stem}_Bold{ext}"])
        candidates[("bold", "italic")].extend([f"{stem}BoIt{ext}", f"{stem}-BoldItalic{ext}", f"{stem}_BoldItalic{ext}"])

    for key, names in candidates.items():
        for cand in names:
            if os.path.isfile(os.path.join(fonts_dir, cand)):
                variants[key] = cand
                break
    return variants


def generate_css_content(st, fonts_dir):
    """Генерирует содержимое ebook_styles.css на основе словаря стилей."""
    st = _sanitize_css_state(st)
    h1_sz, h1_cl, h1_al = st["h1_sz"], st["h1_cl"], st["h1_al"]
    auth_sz, auth_cl, auth_al, auth_style = st["auth_sz"], st["auth_cl"], st["auth_al"], st["auth_style"]
    h2_sz, h2_cl, h2_al = st["h2_sz"], st["h2_cl"], st["h2_al"]
    h3_sz, h3_cl, h3_al = st["h3_sz"], st["h3_cl"], st["h3_al"]
    h4_sz, h4_cl, h4_al = st["h4_sz"], st["h4_cl"], st["h4_al"]
    h5_sz, h5_cl, h5_al = st["h5_sz"], st["h5_cl"], st["h5_al"]
    p_al, sub_al, indent_val = st["p_align"], st["sub_align"], st["text_indent"]
    drop_cl, drop_sz = st["drop_color"], st["drop_size"]
    anno_sz, anno_cl, anno_al, anno_style = st["anno_size"], st["anno_color"], st["anno_align"], st["anno_style"]
    epi_sz, epi_cl, epi_al, epi_style = st["epi_size"], st["epi_color"], st["epi_align"], st["epi_style"]
    poem_sz, poem_cl, poem_al, poem_style = st["poem_size"], st["poem_color"], st["poem_align"], st["poem_style"]
    note_sz, note_cl, note_bg, note_border, note_style = (
        st["note_size"],
        st["note_color"],
        st["note_bg"],
        st["note_border"],
        st["note_style"],
    )
    img_al, img_w = st["img_align"], st["img_width"]
    img_cap_sz, img_cap_cl, img_cap_st = st["img_cap_sz"], st["img_cap_cl"], st["img_cap_st"]

    def _norm_font(val, default):
        return _sanitize_font_filename(val, default)

    para_font = _norm_font(st.get("font_para"), "PT-Astra-Serif_Regular.ttf")
    title_font = _norm_font(st.get("font_title"), "PT-Astra-Serif_Regular.ttf")
    author_font = _norm_font(st.get("font_author"), "PT-Astra-Serif_Regular.ttf")
    drop_font = _norm_font(st.get("font_drop"), "PomorskyUnicode.otf")

    has_para = para_font != "__none__"
    has_title = title_font != "__none__"
    has_author = author_font != "__none__"
    has_drop = drop_font != "__none__"

    extra_para_faces = ""
    if has_para:
        if para_font.startswith("PT-Astra-Serif") and os.path.exists(os.path.join(fonts_dir, "PT-Astra-Serif_Regular.ttf")):
            para_font = "PT-Astra-Serif_Regular.ttf"
        sibs = _find_sibling_font_variants(fonts_dir, para_font)
        if sibs:
            extra_lines = []
            for (wt, st_val) in (("normal", "italic"), ("bold", "normal"), ("bold", "italic")):
                sib_file = sibs.get((wt, st_val))
                if sib_file:
                    extra_lines.append(
                        f'@font-face {{ font-family: "paragraph"; src: url("fonts/{sib_file}"); '
                        f'font-style: {st_val}; font-weight: {wt}; }}'
                    )
            extra_para_faces = "\n".join(extra_lines)

    para_decl = 'font-family: "paragraph"; ' if has_para else ''
    drop_decl = 'font-family: "dropcaps"; ' if has_drop else ''

    if has_title and has_para:
        title_decl_imp = 'font-family: "title-font", "paragraph" !important; '
        title_decl = 'font-family: "title-font", "paragraph"; '
    elif has_title:
        title_decl_imp = 'font-family: "title-font" !important; '
        title_decl = 'font-family: "title-font"; '
    elif has_para:
        title_decl_imp = 'font-family: "paragraph" !important; '
        title_decl = 'font-family: "paragraph"; '
    else:
        title_decl_imp = ''
        title_decl = ''

    if has_author and has_para:
        author_decl_imp = 'font-family: "author-font", "paragraph" !important; '
    elif has_author:
        author_decl_imp = 'font-family: "author-font" !important; '
    elif has_para:
        author_decl_imp = 'font-family: "paragraph" !important; '
    else:
        author_decl_imp = ''

    base_fs_val = st.get("base_font_size", "default")
    base_fs_decl = f'font-size: {base_fs_val}; ' if base_fs_val != "default" else ''
    pdf_frame_val = st.get("pdf_frame", "0")
    pg_ml = st["page_margin_left"]
    pg_mr = st["page_margin_right"]
    pg_mt = st["page_margin_top"]
    pg_mb = st["page_margin_bottom"]
    css_lines = [
        f'body {{ {para_decl}{base_fs_decl}font-weight: normal; font-style: normal; line-height: 100%; }}',
        f'@page {{ margin-left: {pg_ml}; margin-right: {pg_mr}; margin-top: {pg_mt}; margin-bottom: {pg_mb}; '
        f'{f"-fbc-page-frame: {pdf_frame_val}; " if pdf_frame_val != "0" else ""} }}',
    ]
    if has_drop or has_para or has_title or has_author:
        css_lines.append('')
    if has_drop:
        css_lines.append('@font-face { font-family: "dropcaps"; src: url("fonts/' + drop_font + '"); }')
    if has_para:
        css_lines.append(
            '@font-face { font-family: "paragraph"; src: url("fonts/' + para_font + '"); font-weight: normal; font-style: normal; }'
        )
        if extra_para_faces:
            css_lines.append(extra_para_faces)
    if has_title:
        css_lines.extend([
            '@font-face { font-family: "title-font"; src: url("fonts/' + title_font + '"); font-weight: bold; font-style: normal; }',
            '@font-face { font-family: "title-font"; src: url("fonts/' + title_font + '"); font-weight: normal; font-style: normal; }',
        ])
    if has_author:
        css_lines.extend([
            '@font-face { font-family: "author-font"; src: url("fonts/' + author_font + '"); font-style: italic; font-weight: normal; }',
            '@font-face { font-family: "author-font"; src: url("fonts/' + author_font + '"); font-style: normal; font-weight: normal; }',
            '@font-face { font-family: "author-font"; src: url("fonts/' + author_font + '"); font-style: italic; font-weight: bold; }',
            '@font-face { font-family: "author-font"; src: url("fonts/' + author_font + '"); font-style: normal; font-weight: bold; }',
        ])

    css_lines.extend([
        '',
        '.body-title { page-break-before: always; margin-top: 2em; margin-bottom: 1.5em; text-indent: 0; text-align: center; }',
        '',
        '.book-author, span.book-author, .body-title .book-author, .body-title-header.book-author, .body-title-header .book-author, .text-author, .author {',
        f'    {author_decl_imp}font-size: {auth_sz} !important; font-weight: bold !important;',
        f'    font-style: {auth_style} !important; color: {auth_cl} !important; text-align: {auth_al} !important;',
        '    margin-top: 0.4em !important; margin-bottom: 0.4em !important; page-break-before: avoid;',
        '}',
        '',
        '.book-title, span.book-title, .body-title .book-title, .body-title-header.book-title, .body-title-header .book-title {',
        f'    {title_decl_imp}font-size: {h1_sz} !important; font-weight: bold !important;',
        '    font-style: normal !important; color: ' + h1_cl + ' !important; text-align: ' + h1_al + ' !important;',
        '    margin-top: 0.8em !important; margin-bottom: 0.5em !important;',
        '}',
        '',
        f'.body-title-header, .body-title h1, h1.body-title-header {{ {title_decl}font-size: {h1_sz}; font-weight: bold; color: {h1_cl}; text-align: {h1_al}; }}',
        '',
        '.chapter-title { page-break-before: always; margin-top: 2em; margin-bottom: 1em; text-indent: 0; }',
        f'.chapter-title-header, .chapter-title h1, .chapter-title h2, h1.chapter-title-header {{ {para_decl}font-size: {h2_sz}; font-weight: bold; color: {h2_cl}; text-align: {h2_al}; margin-top: 1em; margin-bottom: 0.8em; }}',
        '',
        '.section-title-h2 { page-break-before: always; margin-top: 1.5em; margin-bottom: 0.8em; text-indent: 0; }',
        f'.section-title-h2 .section-title-header, .section-title-h2 h2, .section-title-h2 h3 {{ {para_decl}font-size: {h3_sz}; font-weight: bold; color: {h3_cl}; text-align: {h3_al}; }}',
        '',
        f'.section-title-h3 .section-title-header, .section-title-h3 h3, .section-title-h3 h4 {{ {para_decl}font-size: {h4_sz}; font-weight: bold; color: {h4_cl}; text-align: {h4_al}; }}',
        '',
        f'.section-title-h4 .section-title-header, .section-title-h4 h4, .section-title-h4 h5 {{ {para_decl}font-size: {h5_sz}; font-weight: bold; color: {h5_cl}; text-align: {h5_al}; }}',
        '',
        f'.section-subtitle, .subtitle, p.subtitle {{ {para_decl}page-break-after: avoid; text-align: {sub_al}; font-weight: bold; font-style: italic; margin-bottom: 0.8em; margin-top: 0.5em; text-indent: 0em; }}',
        '',
        f'p {{ {para_decl}font-weight: normal; font-style: normal; text-indent: {indent_val}; '
        f'margin-top: {st["p_margin_top"]}; margin-bottom: {st["p_margin_bottom"]}; '
        f'margin-left: {st["p_margin_left"]}; margin-right: {st["p_margin_right"]}; text-align: {p_al}; }}',
        '.emptyline { margin-top: 1em; }',
        '',
        'p.has-dropcap .dropcap, .dropcap, span.dropcaps, span.dropcap {',
        f'    {drop_decl}float: left; font-weight: bold; color: ' + drop_cl + '; font-size: ' + drop_sz + ';',
        '    line-height: 0.85; margin-top: 0em; margin-bottom: -0.2em; margin-right: 0.08em; padding-right: .1em;',
        '}',
        f'p.has-dropcap, .has-dropcap {{ margin: 0; text-indent: 0; text-align: {p_al}; }}',
        '',
        f'.annotation {{ {para_decl}margin: 1.5em; font-size: {anno_sz}; text-align: {anno_al}; font-style: {anno_style}; color: {anno_cl}; }}',
        '',
        f'.epigraph {{ {para_decl}margin-left: 35%; text-align: {epi_al}; margin-top: 0.5em; margin-bottom: 0.3em; font-style: {epi_style}; font-size: {epi_sz}; color: {epi_cl}; }}',
        '',
        f'.poem {{ {para_decl}text-indent: 0em; margin: 0.8em 0 0.8em 2.5em; font-style: {poem_style}; font-size: {poem_sz}; color: {poem_cl}; text-align: {poem_al}; }}',
        '',
        f'.footnote, .blocknote {{ {para_decl}font-style: {note_style}; font-size: {note_sz}; border-radius: 4px; background: {note_bg}; padding: 6px 10px; border: {note_border}; color: {note_cl}; margin-top: 1em; margin-bottom: 1em; }}',
        '',
        f'.image, .image-block, div.image {{ text-align: {img_al}; text-indent: 0; margin: 0.8em 0; page-break-inside: avoid; }}',
        f'.image img, .image svg, img.image-inline, svg {{ max-width: {img_w}; height: auto; }}',
        f'.image-caption, p.image-caption {{ {para_decl}font-size: {img_cap_sz}; color: {img_cap_cl}; font-style: {img_cap_st}; text-align: {img_al}; text-indent: 0; margin-top: 0.3em; margin-bottom: 0.8em; }}',
    ])
    custom_css = st.get("custom_css", "")
    if custom_css:
        css_lines.extend(["", CUSTOM_CSS_MARKER, custom_css])
    return '\n'.join(css_lines) + '\n'


def ensure_kfx_dropcap_css(css_text):
    """Обеспечивает наличие селектора `p.has-dropcap .dropcap` и чистого `p.has-dropcap` для KFX/AZW8 в fb2cng."""
    if not css_text:
        return css_text
    updated = css_text
    if "p.has-dropcap .dropcap" not in updated:
        updated = re.sub(
            r'(?m)^(\s*)(\.dropcap\s*,\s*span\.dropcaps\s*,\s*span\.dropcap\s*\{)',
            r'\1p.has-dropcap .dropcap, \2',
            updated,
        )
    updated = re.sub(
        r'(?m)^(\s*)\.has-dropcap\s*,\s*p\.has-dropcap\s*\{\s*text-indent\s*:\s*0\s*!important\s*;',
        r'\1p.has-dropcap, .has-dropcap { margin: 0; text-indent: 0;',
        updated,
    )
    return updated
