import os
import re
import struct
from pathlib import Path

from core.i18n import tr
from core.logger import get_logger

BASE_FONT_SIZE_OPTIONS = (
    "default",
    "8pt", "9pt", "10pt", "10.5pt", "11pt", "12pt",
    "13pt", "14pt", "16pt", "18pt", "20pt", "22pt", "24pt",
)

_BASE_FONT_SIZE_RE = re.compile(r"^(\d+(?:\.\d+)?)(pt|px|em|rem|%|mm|cm|in)$", re.IGNORECASE)

DEFAULT_CSS_UI_STATE = {
    "font_para": "PT-Astra-Serif_Regular.ttf",
    "font_drop": "PomorskyUnicode.otf",
    "font_title": "PT-Astra-Serif_Regular.ttf",
    "font_author": "PT-Astra-Serif_Regular.ttf",
    "base_font_size": "default",
    "pdf_frame": "0",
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


MAX_FONT_FILE_BYTES = 50 * 1024 * 1024  # 50 МБ лимит для файла шрифта


def install_user_fonts(filepaths, fonts_dir):
    """Валидирует и копирует выбранные пользовательские шрифты в fonts_dir."""
    import shutil

    os.makedirs(fonts_dir, exist_ok=True)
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
            if os.path.getsize(raw_path) > MAX_FONT_FILE_BYTES:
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
    try:
        if os.path.getsize(font_path) > MAX_FONT_FILE_BYTES:
            return names
        with open(font_path, 'rb') as f:
            data = f.read(MAX_FONT_FILE_BYTES + 1)
        if len(data) < 12 or len(data) > MAX_FONT_FILE_BYTES:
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
    m_pf = re.search(r'@page\s*\{[^}]*-fbc-page-frame\s*:\s*([^;\s}]+)', content)
    if m_pf:
        pf_val = m_pf.group(1).strip()
        st["pdf_frame"] = "0" if pf_val in ("0", "0pt", "0px", "none") else pf_val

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
    if not s or s.lower() in ("default", "auto", "initial", "inherit", "по умолчанию", "по умолчанию (ридер)", "default (reader)"):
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


def _sanitize_css_state(st):
    """Возвращает санитизированную копию css_ui_state с безопасными значениями по умолчанию."""
    clean = {}
    for key, default_val in DEFAULT_CSS_UI_STATE.items():
        raw = st.get(key, default_val) if isinstance(st, dict) else default_val
        if key.startswith("font_"):
            clean[key] = _sanitize_font_filename(raw, default_val)
        elif key == "base_font_size":
            clean[key] = _normalize_base_font_size(raw)
        else:
            clean[key] = _sanitize_css_value(raw, default_val)
    return clean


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
    note_sz, note_cl, note_bg, note_border, note_style = st["note_size"], st["note_color"], st["note_bg"], st["note_border"], st["note_style"]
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
                        f'@font-face {{ font-family: "paragraph"; src: url("fonts/{sib_file}"); font-style: {st_val}; font-weight: {wt}; }}'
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
    css_lines = [
        f'body {{ {para_decl}{base_fs_decl}font-weight: normal; font-style: normal; line-height: 100%; }}',
        f'@page {{ margin-left: 10px; margin-right: 10px; margin-top: 10px; margin-bottom: 5px; {f"-fbc-page-frame: {pdf_frame_val}; " if pdf_frame_val != "0" else ""} }}',
    ]
    if has_drop or has_para or has_title or has_author:
        css_lines.append('')
    if has_drop:
        css_lines.append('@font-face { font-family: "dropcaps"; src: url("fonts/' + drop_font + '"); }')
    if has_para:
        css_lines.append('@font-face { font-family: "paragraph"; src: url("fonts/' + para_font + '"); font-weight: normal; font-style: normal; }')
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
        f'p {{ {para_decl}font-weight: normal; font-style: normal; text-indent: {indent_val}; margin-bottom: 0pt; margin-top: 0pt; text-align: {p_al}; }}',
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
        f'.image-caption, p.image-caption {{ {para_decl}font-size: {img_cap_sz}; color: {img_cap_cl}; font-style: {img_cap_st}; text-align: {img_al}; text-indent: 0; margin-top: 0.3em; margin-bottom: 0.8em; }}'
    ])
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
        candidates[("bold", "italic")].extend([f"{prefix}_Bold-Italic{ext}", f"{prefix}_BoldItalic{ext}", f"{prefix}-BoldItalic{ext}"])
    elif stem.endswith("-Regular"):
        prefix = stem[:-8]
        candidates[("normal", "italic")].extend([f"{prefix}-Italic{ext}", f"{prefix}_Italic{ext}"])
        candidates[("bold", "normal")].extend([f"{prefix}-Bold{ext}", f"{prefix}_Bold{ext}"])
        candidates[("bold", "italic")].extend([f"{prefix}-BoldItalic{ext}", f"{prefix}-Bold-Italic{ext}", f"{prefix}_BoldItalic{ext}"])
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


def _build_preview_font_faces(fonts_dir, para_file, title_file, author_file, drop_file):
    """
    Генерирует изолированные @font-face для превью (fbc-para, fbc-title, fbc-author, fbc-drop),
    чтобы файлы одного семейства (например Newton15.ttf / Newton15Bo.ttf / Newton15It.ttf)
    не перезаписывали друг друга в WebKit/браузере.
    """
    none_vals = ("__none__", "Нет", "None", "")

    has_para = para_file not in none_vals
    has_title = title_file not in none_vals
    has_author = author_file not in none_vals
    has_drop = drop_file not in none_vals

    ff_lines = []

    def _font_uri(fname):
        return Path(os.path.join(fonts_dir, fname)).resolve().as_uri()

    def _add_face(fam, fname, weight="normal", style="normal"):
        ff_lines.append(
            f'@font-face {{ font-family: "{fam}"; src: url("{_font_uri(fname)}"); '
            f'font-weight: {weight}; font-style: {style}; }}'
        )

    if has_para:
        _add_face("fbc-para", para_file, "normal", "normal")
        for (wt, st_val), sib_file in _find_sibling_font_variants(fonts_dir, para_file).items():
            _add_face("fbc-para", sib_file, wt, st_val)

    if has_title:
        _add_face("fbc-title", title_file, "normal", "normal")
        if _is_bold_font_file(title_file):
            _add_face("fbc-title", title_file, "bold", "normal")
        else:
            sibs = _find_sibling_font_variants(fonts_dir, title_file)
            if ("bold", "normal") in sibs:
                _add_face("fbc-title", sibs[("bold", "normal")], "bold", "normal")

    if has_author:
        if _is_italic_font_file(author_file):
            _add_face("fbc-author", author_file, "normal", "italic")
            _add_face("fbc-author", author_file, "normal", "normal")
            _add_face("fbc-author", author_file, "bold", "italic")
            _add_face("fbc-author", author_file, "bold", "normal")
        else:
            _add_face("fbc-author", author_file, "normal", "normal")
            if _is_bold_font_file(author_file):
                _add_face("fbc-author", author_file, "bold", "normal")
            else:
                sibs = _find_sibling_font_variants(fonts_dir, author_file)
                for (wt, st_val), sib_file in sibs.items():
                    _add_face("fbc-author", sib_file, wt, st_val)

    if has_drop:
        ff_lines.append(
            f'@font-face {{ font-family: "fbc-drop"; src: url("{_font_uri(drop_file)}"); }}'
        )

    para_stack = "'fbc-para', Georgia, serif" if has_para else "Georgia, serif"
    title_stack = (
        f"'fbc-title', {para_stack}" if has_title else para_stack
    )
    author_stack = (
        f"'fbc-author', {para_stack}" if has_author else para_stack
    )
    drop_stack = (
        f"'fbc-drop', {para_stack}" if has_drop else para_stack
    )

    return "\n        ".join(ff_lines), {
        "para": para_stack,
        "title": title_stack,
        "author": author_stack,
        "drop": drop_stack,
    }


def _render_preview_cover_placeholder(author_text, title_text, ctx, series_text=""):
    """Рендерит типографскую заглушку обложки для предпросмотра."""
    import html as _html

    a_esc = _html.escape(author_text or "")
    t_esc = _html.escape(title_text or "")
    s_esc = _html.escape(series_text or "")
    s_html = f'<div class="cover-ph-series">{s_esc}</div>' if s_esc else ""
    return (
        f'<div class="cover-placeholder" style="{ctx["gray_css"]}">'
        f'  <div class="cover-ph-inner">'
        f'    <div class="cover-ph-author" style="font-family: {ctx["author_stack"]}; font-style: {ctx["auth_style"]};">{a_esc}</div>'
        f'    <div class="cover-ph-ornament">&#10086;</div>'
        f'    <div class="cover-ph-title" style="font-family: {ctx["title_stack"]};">{t_esc}</div>'
        f'    {s_html}'
        f'  </div>'
        f'</div>'
    )


def _process_preview_data_uri(data_uri, image_color_profile="none", simulate_eink=False, custom_profile=None):
    """Обрабатывает data:image/... URI обложки через единый пайплайн Pillow (оптимизация + имитация E Ink)."""
    import base64 as _b64

    from core.image_optimizer import optimize_and_preview_image_bytes

    if not data_uri or not str(data_uri).startswith("data:image/"):
        return data_uri, False
    m = re.match(r"^data:(image/[a-zA-Z0-9.+-]+);base64,([A-Za-z0-9+/=\s]+)$", str(data_uri))
    if not m:
        return data_uri, False
    mime, b64_body = m.group(1), m.group(2)
    if "svg" in mime.lower():
        return data_uri, False
    try:
        raw_bytes = _b64.b64decode(b64_body)
        out_bytes, out_mime = optimize_and_preview_image_bytes(
            raw_bytes,
            mime=mime,
            profile_id=image_color_profile,
            simulate_eink=simulate_eink,
            custom_profile=custom_profile,
        )
        if out_bytes:
            encoded = _b64.b64encode(out_bytes).decode("ascii")
            return f"data:{out_mime};base64,{encoded}", True
    except Exception as e:
        get_logger("css_preview").debug("Ошибка оптимизации обложки превью: %s", e)
    return data_uri, False


def _prepare_preview_style_context(
    st,
    font_families,
    fonts_dir,
    rich_html,
    grayscale,
    image_color_profile="none",
    simulate_eink=False,
    image_color_profile_custom=None,
):
    """Готовит санитизированный контекст стилей и @font-face для предпросмотра."""
    from core.image_optimizer import get_eink_paper_preview_style, resolve_image_display_profile

    st = _sanitize_css_state(st)
    para_file = st.get("font_para") or "PT-Astra-Serif_Regular.ttf"
    title_file = st.get("font_title") or "PT-Astra-Serif_Regular.ttf"
    author_file = st.get("font_author") or "PT-Astra-Serif_Regular.ttf"
    drop_file = st.get("font_drop") or "PomorskyUnicode.otf"

    if rich_html:
        font_faces, stacks = _build_preview_font_faces(
            fonts_dir, para_file, title_file, author_file, drop_file
        )
        para_stack = stacks["para"]
        title_stack = stacks["title"]
        author_stack = stacks["author"]
        drop_stack = stacks["drop"]
    else:
        font_faces = ""
        ff_map = font_families if isinstance(font_families, dict) else {}
        para_fam = _sanitize_css_font_family_name(ff_map.get("para", "Georgia"), "Georgia")
        title_fam = _sanitize_css_font_family_name(ff_map.get("title", "Georgia"), "Georgia")
        author_fam = _sanitize_css_font_family_name(ff_map.get("author", "Georgia"), "Georgia")
        drop_fam = _sanitize_css_font_family_name(ff_map.get("drop", "Georgia"), "Georgia")
        para_stack = f"'{para_fam}', Georgia, serif"
        title_stack = f"'{title_fam}', Georgia, serif"
        author_stack = f"'{author_fam}', Georgia, serif"
        drop_stack = f"'{drop_fam}', Georgia, serif"

    def _disp_font(fname):
        return tr("styles.font_none") if fname in ("__none__", "Нет", "None", "") else fname

    prof = resolve_image_display_profile(image_color_profile, custom_profile=image_color_profile_custom)
    effective_gray = bool(grayscale or prof.get("mode") == "grayscale")
    eink_style = get_eink_paper_preview_style(
        image_color_profile,
        simulate_eink=bool(simulate_eink),
        custom_profile=image_color_profile_custom,
    )
    eink_override_css = ""
    if eink_style:
        bg = _sanitize_css_value(eink_style.get("paper_bg"), "#ECEAE2")
        fg = _sanitize_css_value(eink_style.get("paper_text"), "#242422")
        pfilt = _sanitize_css_value(eink_style.get("page_filter"), "grayscale(100%)")
        eink_override_css = (
            f"\n    .book-spread, .book-meta-card {{ background-color: {bg}; color: {fg}; }}"
            f"\n    .cover-page, .title-page {{ background: {bg}; }}"
            f"\n    .title-page-body, .book-columns, .cover-placeholder {{ filter: {pfilt}; }}"
        )

    base_fs_val = st.get("base_font_size", "default")
    preview_base_fs = "15px" if base_fs_val == "default" else base_fs_val
    base_fs_px = _base_font_size_to_px(base_fs_val, default_px=15.0)
    base_fs_disp = tr("styles.base_font_default") if base_fs_val == "default" else base_fs_val
    pf_val = st.get("pdf_frame", "0")
    note_bg = st["note_bg"]
    return {
        **st,
        "font_faces": font_faces,
        "para_stack": para_stack,
        "title_stack": title_stack,
        "author_stack": author_stack,
        "drop_stack": drop_stack,
        "para_disp": _disp_font(para_file),
        "title_disp": _disp_font(title_file),
        "author_disp": _disp_font(author_file),
        "drop_disp": _disp_font(drop_file),
        "preview_base_font_size": preview_base_fs,
        "base_font_size_px": base_fs_px,
        "base_font_size_disp": base_fs_disp,
        "note_bg_css": note_bg if note_bg != "transparent" else "#FDFBF7",
        "page_outline_css": f"outline: {pf_val} solid #EBE8E0;" if pf_val != "0" else "",
        "gray_css": "filter: grayscale(100%);" if effective_gray else "",
        "image_color_profile": str(image_color_profile or "none"),
        "simulate_eink": bool(simulate_eink),
        "image_color_profile_custom": image_color_profile_custom,
        "eink_override_css": eink_override_css,
    }


def _build_book_mode_preview_parts(book_preview, ctx, dropcaps_enable):
    """Формирует HTML-блоки реальной книги для разворотов предпросмотра."""
    import html as _html

    running_title = book_preview.get("title") or ""
    if book_preview.get("series"):
        running_title = f'{book_preview["series"]} — {running_title}' if running_title else book_preview["series"]

    if book_preview.get("cover_data_uri"):
        raw_uri = book_preview["cover_data_uri"]
        img_style = ctx["gray_css"]
        if ctx.get("image_color_profile", "none") != "none" or ctx.get("simulate_eink") or ctx.get("image_color_profile_custom"):
            processed_uri, was_processed = _process_preview_data_uri(
                raw_uri,
                image_color_profile=ctx.get("image_color_profile", "none"),
                simulate_eink=bool(ctx.get("simulate_eink", False)),
                custom_profile=ctx.get("image_color_profile_custom"),
            )
            raw_uri = processed_uri
            if was_processed:
                img_style = ""
        safe_cover_uri = _html.escape(raw_uri, quote=True)
        cover_html = (
            f'<img class="book-cover-img" src="{safe_cover_uri}" '
            f'style="{img_style}">'
        )
    else:
        cover_html = _render_preview_cover_placeholder(
            book_preview.get("author", ""),
            book_preview.get("title", ""),
            ctx,
            book_preview.get("series", ""),
        )

    right_parts = []
    if book_preview.get("author"):
        right_parts.append(
            f'<div class="book-author" style="font-family: {ctx["author_stack"]}; font-size: {ctx["auth_sz"]}; color: {ctx["auth_cl"]}; '
            f'text-align: {ctx["auth_al"]}; font-style: {ctx["auth_style"]}; font-weight: bold; margin: 4px 0 6px 0;">'
            f'{_html.escape(book_preview["author"])}</div>'
        )
    if book_preview.get("title"):
        right_parts.append(
            f'<div class="book-title" style="font-family: {ctx["title_stack"]}; font-size: {ctx["h1_sz"]}; color: {ctx["h1_cl"]}; '
            f'text-align: {ctx["h1_al"]}; font-weight: bold; font-style: normal; margin: 4px 0 8px 0;">'
            f'{_html.escape(book_preview["title"])}</div>'
        )
    if book_preview.get("series"):
        right_parts.append(
            f'<div style="font-family: {ctx["para_stack"]}; text-align: {ctx["sub_align"]}; font-style: italic; font-weight: bold; '
            f'color: #555555; margin-bottom: 14px;">{_html.escape(book_preview["series"])}</div>'
        )
    if book_preview.get("annotation"):
        anno_html = "<br>".join(book_preview["annotation"])
        right_parts.append(
            f'<div style="font-family: {ctx["para_stack"]}; font-size: {ctx["anno_size"]}; color: {ctx["anno_color"]}; text-align: {ctx["anno_align"]}; '
            f'font-style: {ctx["anno_style"]}; font-weight: normal; margin: 14px 12px;">{anno_html}</div>'
        )
    if book_preview.get("epigraph_lines"):
        epi_html = "<br>".join(book_preview["epigraph_lines"])
        right_parts.append(
            f'<div style="font-family: {ctx["para_stack"]}; font-size: {ctx["epi_size"]}; color: {ctx["epi_color"]}; text-align: {ctx["epi_align"]}; '
            f'font-style: {ctx["epi_style"]}; margin-left: 22%; margin-top: 14px; margin-bottom: 4px;">{epi_html}</div>'
        )
        if book_preview.get("epigraph_author"):
            right_parts.append(
                f'<div style="font-family: {ctx["para_stack"]}; font-size: {ctx["epi_size"]}; color: {ctx["epi_color"]}; text-align: {ctx["epi_align"]}; '
                f'font-weight: bold; font-style: normal; margin-left: 22%; margin-bottom: 10px;">'
                f'{book_preview["epigraph_author"]}</div>'
            )

    body_parts = []
    if book_preview.get("chapter_title"):
        body_parts.append(
            f'<div class="chapter-heading" style="font-family: {ctx["para_stack"]}; font-size: {ctx["h2_sz"]}; color: {ctx["h2_cl"]}; '
            f'text-align: {ctx["h2_al"]}; font-weight: bold; font-style: normal; margin: 0 0 12px 0;">'
            f'{book_preview["chapter_title"]}</div>'
        )

    dropcap_used = False
    for btype, bcontent in book_preview.get("blocks", []):
        if btype == "p":
            if dropcaps_enable and not dropcap_used:
                m_lead = re.match(r'^([^A-Za-zА-Яа-яЁё<]*)([A-Za-zА-Яа-яЁё])([\s\S]*)$', bcontent)
                if m_lead:
                    lead_punct, first_ch, rest = m_lead.group(1), m_lead.group(2), m_lead.group(3)
                    dropcap_used = True
                    body_parts.append(
                        f'<p class="has-dropcap" style="font-family: {ctx["para_stack"]}; font-weight: normal; font-style: normal; '
                        f'text-indent: 0; text-align: {ctx["p_align"]}; margin: 0;">'
                        f'{lead_punct}<span class="dropcap" style="font-family: {ctx["drop_stack"]}; font-size: {ctx["drop_size"]}; '
                        f'color: {ctx["drop_color"]}; font-weight: bold; font-style: normal; float: left; line-height: 0.82; '
                        f'margin: 2px 6px 0 0;">{first_ch}</span>{rest}</p>'
                    )
                    continue
            body_parts.append(
                f'<p style="font-family: {ctx["para_stack"]}; font-weight: normal; font-style: normal; '
                f'text-indent: {ctx["text_indent"]}; text-align: {ctx["p_align"]}; margin: 0;">{bcontent}</p>'
            )
        elif btype == "subtitle":
            body_parts.append(
                f'<div style="font-family: {ctx["para_stack"]}; text-align: {ctx["sub_align"]}; font-style: italic; font-weight: bold; '
                f'color: #555555; margin: 10px 0; break-after: avoid;">{bcontent}</div>'
            )
        elif btype == "empty":
            body_parts.append('<div style="height: 0.8em;"></div>')
        elif btype == "poem":
            body_parts.append(
                f'<div style="font-family: {ctx["para_stack"]}; font-size: {ctx["poem_size"]}; color: {ctx["poem_color"]}; text-align: {ctx["poem_align"]}; '
                f'font-style: {ctx["poem_style"]}; margin: 10px 1.8em; break-inside: avoid;">{bcontent}</div>'
            )
        elif btype == "cite":
            body_parts.append(
                f'<div style="font-family: {ctx["para_stack"]}; font-size: {ctx["epi_size"]}; color: {ctx["epi_color"]}; font-style: italic; '
                f'margin: 10px 1.2em; padding-left: 10px; border-left: 2px solid #cbd5e1; break-inside: avoid;">{bcontent}</div>'
            )

    if book_preview.get("footnote_paras"):
        fn_hdr = f'<div style="font-weight: bold; margin-bottom: 4px;">[{book_preview["footnote_title"]}]</div>' if book_preview.get("footnote_title") else ""
        fn_body = "<br>".join(book_preview["footnote_paras"])
        body_parts.append(
            f'<div style="font-family: {ctx["para_stack"]}; font-size: {ctx["note_size"]}; color: {ctx["note_color"]}; '
            f'background-color: {ctx["note_bg_css"]}; border: {ctx["note_border"]}; font-style: {ctx["note_style"]}; '
            f'padding: 8px 12px; border-radius: 4px; margin: 12px 0; break-inside: avoid;">'
            f'{fn_hdr}{fn_body}</div>'
        )

    # Заполняем правую страницу первого разворота (стр. 2) началом главы
    def _plain_len(html_chunk):
        return len(re.sub(r'<[^>]+>', '', html_chunk or '').strip())

    front_chars = sum(_plain_len(p) for p in right_parts)
    font_scale = max(0.5, float(ctx.get("base_font_size_px", 15.0)) / 15.0)
    target_right_chars = max(350, int(round(1650.0 / (font_scale * font_scale))))
    if body_parts:
        right_parts.append('<hr class="divider">')
        taken = 0
        acc_chars = front_chars
        if font_scale > 1.3:
            min_take = 2
        else:
            min_take = 4 if front_chars < 900 else 3
        while taken < len(body_parts):
            chunk = body_parts[taken]
            chunk_len = _plain_len(chunk)
            if taken == 0 and 'class="chapter-heading"' in chunk:
                right_parts.append(chunk)
                acc_chars += chunk_len + 120
                taken += 1
                continue
            if taken >= min_take and acc_chars + chunk_len > target_right_chars:
                break
            right_parts.append(chunk)
            acc_chars += max(chunk_len, 80)
            taken += 1
            if acc_chars >= target_right_chars and taken >= min_take:
                break
        body_parts = body_parts[taken:]

    return running_title, cover_html, right_parts, body_parts, ""


def _build_sample_mode_preview_parts(ctx, svg_mode, p_al_lbl, img_al_lbl):
    """Формирует HTML-блоки встроенного образца для предпросмотра стилей."""
    running_title = tr("preview.sample_title")
    cover_html = _render_preview_cover_placeholder(
        tr("preview.sample_author"),
        tr("preview.sample_title"),
        ctx,
    )
    right_parts = [
        f'<div class="book-author" style="font-family: {ctx["author_stack"]}; font-size: {ctx["auth_sz"]}; color: {ctx["auth_cl"]}; '
        f'text-align: {ctx["auth_al"]}; font-style: {ctx["auth_style"]}; font-weight: bold; margin: 4px 0 6px 0;">'
        f'{tr("preview.sample_author")}</div>',
        f'<div class="book-title" style="font-family: {ctx["title_stack"]}; font-size: {ctx["h1_sz"]}; color: {ctx["h1_cl"]}; '
        f'text-align: {ctx["h1_al"]}; font-weight: bold; font-style: normal; margin: 4px 0 10px 0;">'
        f'{tr("preview.sample_title")}</div>',
        f'<div style="font-family: {ctx["para_stack"]}; text-align: {ctx["sub_align"]}; font-style: italic; font-weight: bold; '
        f'color: #555555; margin-bottom: 14px;">{tr("preview.sample_subtitle")}</div>',
        f'<div style="font-family: {ctx["para_stack"]}; font-size: {ctx["anno_size"]}; color: {ctx["anno_color"]}; text-align: {ctx["anno_align"]}; '
        f'font-style: {ctx["anno_style"]}; font-weight: normal; margin: 14px 12px;">'
        f'<b>{tr("preview.sample_anno_lbl")}</b> {tr("preview.sample_anno_txt")}</div>',
        f'<div style="font-family: {ctx["para_stack"]}; font-size: {ctx["epi_size"]}; color: {ctx["epi_color"]}; text-align: {ctx["epi_align"]}; '
        f'font-style: {ctx["epi_style"]}; margin-left: 22%; margin-top: 14px; margin-bottom: 4px;">'
        f'{tr("preview.sample_epi_txt")}</div>',
        f'<div style="font-family: {ctx["para_stack"]}; font-size: {ctx["epi_size"]}; color: {ctx["epi_color"]}; text-align: {ctx["epi_align"]}; '
        f'font-weight: bold; font-style: normal; margin-left: 22%; margin-bottom: 10px;">'
        f'{tr("preview.sample_epi_auth")}</div>',
        '<hr class="divider">',
        f'<div class="chapter-heading" style="font-family: {ctx["para_stack"]}; font-size: {ctx["h2_sz"]}; color: {ctx["h2_cl"]}; '
        f'text-align: {ctx["h2_al"]}; font-weight: bold; font-style: normal; margin: 0 0 10px 0;">'
        f'{tr("preview.sample_h2")}</div>',
        f'<p class="has-dropcap" style="font-family: {ctx["para_stack"]}; font-weight: normal; font-style: normal; '
        f'text-indent: 0; text-align: {ctx["p_align"]}; margin: 0;">'
        f'<span class="dropcap" style="font-family: {ctx["drop_stack"]}; font-size: {ctx["drop_size"]}; color: {ctx["drop_color"]}; '
        f'font-weight: bold; font-style: normal; float: left; line-height: 0.82; margin: 2px 6px 0 0;">'
        f'{tr("preview.sample_drop_letter")}</span>{tr("preview.sample_p1")}</p>',
        f'<p style="font-family: {ctx["para_stack"]}; font-weight: normal; font-style: normal; '
        f'text-indent: {ctx["text_indent"]}; text-align: {ctx["p_align"]}; margin: 0;">'
        f'{tr("preview.sample_p2", indent=ctx["text_indent"])}</p>',
    ]
    body_parts = [
        f'<div style="text-align: {ctx["img_align"]}; margin: 12px 0; break-inside: avoid;">'
        f'  <div style="display: inline-block; width: {ctx["img_width"]}; max-width: 100%; box-sizing: border-box; border: 1px solid #d5cfc2; '
        f'border-radius: 6px; padding: 8px 10px; background-color: #FAF7F0;">'
        f'    <svg width="160" height="32" viewBox="0 0 180 36" xmlns="http://www.w3.org/2000/svg" style="{ctx["gray_css"]}">'
        f'      <line x1="10" y1="18" x2="68" y2="18" stroke="{ctx["h2_cl"]}" stroke-width="1.5"/>'
        f'      <polygon points="90,6 98,18 90,30 82,18" fill="{ctx["h1_cl"]}"/>'
        f'      <line x1="112" y1="18" x2="170" y2="18" stroke="{ctx["h2_cl"]}" stroke-width="1.5"/>'
        f'    </svg>'
        f'    <div style="font-family: {ctx["para_stack"]}; font-size: {ctx["img_cap_sz"]}; color: {ctx["img_cap_cl"]}; '
        f'font-style: {ctx["img_cap_st"]}; margin-top: 4px;">'
        f'{tr("preview.sample_img_cap", w=ctx["img_width"], svg_mode=svg_mode)}</div>'
        f'  </div>'
        f'</div>',
        f'<div style="font-family: {ctx["para_stack"]}; text-align: {ctx["sub_align"]}; font-style: italic; font-weight: bold; '
        f'color: #555555; margin: 10px 0; break-after: avoid;">{tr("preview.sample_scene_sub")}</div>',
        f'<div style="font-family: {ctx["para_stack"]}; font-size: {ctx["h3_sz"]}; color: {ctx["h3_cl"]}; text-align: {ctx["h3_al"]}; '
        f'font-weight: bold; font-style: normal; margin: 12px 0 6px 0; break-after: avoid;">{tr("preview.sample_h3")}</div>',
        f'<p style="font-family: {ctx["para_stack"]}; font-weight: normal; font-style: normal; '
        f'text-indent: {ctx["text_indent"]}; text-align: {ctx["p_align"]}; margin: 0;">{tr("preview.sample_p3")}</p>',
        f'<div style="font-family: {ctx["para_stack"]}; font-size: {ctx["poem_size"]}; color: {ctx["poem_color"]}; text-align: {ctx["poem_align"]}; '
        f'font-style: {ctx["poem_style"]}; margin: 10px 1.8em; break-inside: avoid;">{tr("preview.sample_poem")}</div>',
        f'<div style="font-family: {ctx["para_stack"]}; font-size: {ctx["h4_sz"]}; color: {ctx["h4_cl"]}; text-align: {ctx["h4_al"]}; '
        f'font-weight: bold; font-style: normal; margin: 12px 0 6px 0; break-after: avoid;">{tr("preview.sample_h4")}</div>',
        f'<div style="font-family: {ctx["para_stack"]}; font-size: {ctx["note_size"]}; color: {ctx["note_color"]}; '
        f'background-color: {ctx["note_bg_css"]}; border: {ctx["note_border"]}; font-style: {ctx["note_style"]}; '
        f'padding: 8px 12px; border-radius: 4px; margin: 10px 0; break-inside: avoid;">'
        f'<div style="font-weight: bold; margin-bottom: 4px;">{tr("preview.sample_note_hdr")}</div>'
        f'{tr("preview.sample_note_txt", sz=ctx["note_size"], cl=ctx["note_color"], bg=ctx["note_bg"], brd=ctx["note_border"])}</div>',
        f'<div style="font-family: {ctx["para_stack"]}; font-size: {ctx["h5_sz"]}; color: {ctx["h5_cl"]}; text-align: {ctx["h5_al"]}; '
        f'font-weight: bold; font-style: normal; margin: 12px 0 6px 0; break-after: avoid;">{tr("preview.sample_h5")}</div>',
    ]
    extra_table_html = f"""
    <div class="book-meta-card">
        <table style="width: 100%; border-collapse: collapse; font-family: {ctx["para_stack"]}; font-size: 90%; color: #222222;" border="1" bordercolor="#ccc5b8" cellpadding="6" cellspacing="0">
            <tr style="background-color: #EAE6DC; font-weight: bold;">
                <th align="left">{tr("preview.tbl_col_elem")}</th>
                <th align="left">{tr("preview.tbl_col_font")}</th>
                <th align="left">{tr("preview.tbl_col_style")}</th>
            </tr>
            <tr>
                <td>{tr("preview.tbl_row_author")}</td>
                <td>{ctx["author_disp"]}</td>
                <td>{ctx["auth_cl"]}, {ctx["auth_sz"]}, {ctx["auth_style"]}</td>
            </tr>
            <tr>
                <td>{tr("preview.tbl_row_title")}</td>
                <td>{ctx["title_disp"]}</td>
                <td>{ctx["h1_cl"]}, {ctx["h1_sz"]}</td>
            </tr>
            <tr>
                <td>{tr("preview.tbl_row_body")}</td>
                <td>{ctx["para_disp"]}</td>
                <td>{tr("preview.tbl_row_body_val", size=ctx["base_font_size_disp"], indent=ctx["text_indent"], align=p_al_lbl)}</td>
            </tr>
            <tr>
                <td>{tr("preview.tbl_row_drop")}</td>
                <td>{ctx["drop_disp"]}</td>
                <td>{ctx["drop_color"]}, {ctx["drop_size"]}</td>
            </tr>
            <tr>
                <td>{tr("preview.tbl_row_img")}</td>
                <td>{svg_mode}</td>
                <td>{tr("preview.tbl_row_img_val", w=ctx["img_width"], align=img_al_lbl)}</td>
            </tr>
        </table>
    </div>"""
    return running_title, cover_html, right_parts, body_parts, extra_table_html


def _render_preview_fallback_html(ctx, app_name, running_header_esc, cover_html, right_inner, body_parts, extra_table_html, footer_note):
    """Собирает упрощённый табличный HTML-документ для резервного QTextEdit."""
    fallback_spread2 = ""
    if body_parts:
        weights = [max(len(re.sub(r'<[^>]+>', '', p)), 60) for p in body_parts]
        half = sum(weights) / 2.0
        acc = 0
        split_idx = max(1, len(body_parts) // 2)
        for idx_p, w_p in enumerate(weights):
            acc += w_p
            if acc >= half:
                split_idx = idx_p + 1
                break
        left_col_html = "\n".join(body_parts[:split_idx])
        right_col_html = "\n".join(body_parts[split_idx:])
        fallback_spread2 = f"""
<hr class="divider">
<div style="text-align: center; font-size: 85%; color: #8A857C; margin-bottom: 10px;">{running_header_esc}</div>
<table width="100%" cellpadding="14" cellspacing="0">
    <tr>
        <td width="50%" valign="top" style="border-right: 1px solid #E5DFD3; padding-right: 22px;">{left_col_html}</td>
        <td width="50%" valign="top" style="padding-left: 22px;">{right_col_html}</td>
    </tr>
    <tr>
        <td align="center" style="font-size: 85%; color: #8A857C; padding-top: 8px;">3</td>
        <td align="center" style="font-size: 85%; color: #8A857C; padding-top: 8px;">4</td>
    </tr>
</table>"""

    return f"""<!DOCTYPE html>
<html>
<head>
<meta charset="utf-8">
<title>{tr("preview.html_title", app=app_name)}</title>
<style>
    body {{
        background-color: #FDFBF7;
        color: #222222;
        font-family: {ctx["para_stack"]};
        font-size: {ctx["preview_base_font_size"]};
        font-style: normal;
        font-weight: normal;
        margin: 0;
        padding: 12px;
        line-height: 1.48;
    }}
    p {{
        margin: 0;
        font-style: normal;
        font-weight: normal;
    }}
    .divider {{ border: none; border-top: 1px dashed #d5cfc2; margin: 14px 0; }}
</style>
</head>
<body>
<table width="100%" cellpadding="14" cellspacing="0">
    <tr>
        <td width="46%" align="center" valign="middle" style="border-right: 1px solid #E5DFD3; padding: 0;">{cover_html}</td>
        <td width="54%" valign="top" style="padding-left: 22px;">
            <div style="text-align: center; font-size: 85%; color: #8A857C; margin-bottom: 10px;">{running_header_esc}</div>
            {right_inner}
        </td>
    </tr>
    <tr>
        <td align="center" style="font-size: 85%; color: #8A857C;"></td>
        <td align="center" style="font-size: 85%; color: #8A857C;">2</td>
    </tr>
</table>
{fallback_spread2}
{extra_table_html}
<div style="text-align: center; font-size: 85%; font-style: italic; color: #888888; margin-top: 18px;">{footer_note}</div>
</body>
</html>"""


_PREVIEW_RICH_CSS_TEMPLATE = """    __FONT_FACES__
    * {
        box-sizing: border-box;
    }
    body {
        background-color: #E5E1D8;
        color: #1E1E1E;
        font-family: __PARA_STACK__;
        font-weight: normal;
        font-style: normal;
        font-size: 15px;
        margin: 0;
        padding: 24px 20px 32px 20px;
        line-height: 1.48;
    }
    .book-container {
        max-width: 1120px;
        margin: 0 auto;
        display: flex;
        flex-direction: column;
        gap: 28px;
    }
    .book-spread {
        position: relative;
        background-color: #FDFBF7;
        border-radius: 6px;
        box-shadow: 0 8px 28px rgba(0, 0, 0, 0.14), 0 1px 4px rgba(0, 0, 0, 0.08);
        __PAGE_OUTLINE_CSS__
        overflow: hidden;
    }
    .title-spread {
        display: grid;
        grid-template-columns: 1fr 1fr;
        min-height: 600px;
    }
    .book-page {
        position: relative;
        display: flex;
        flex-direction: column;
        min-width: 0;
    }
    .cover-page {
        align-items: stretch;
        justify-content: stretch;
        padding: 0;
        background: #FDFBF7;
        border-right: 1px solid #E5DFD3;
        overflow: hidden;
    }
    .cover-page::after {
        content: "";
        position: absolute;
        top: 0;
        right: 0;
        bottom: 0;
        width: 22px;
        background: linear-gradient(to right, rgba(0, 0, 0, 0) 0%, rgba(0, 0, 0, 0.14) 100%);
        pointer-events: none;
    }
    .book-cover-img {
        display: block;
        width: 100%;
        height: 100%;
        min-height: 600px;
        object-fit: cover;
        object-position: center;
        border-radius: 0;
        box-shadow: none;
    }
    .cover-placeholder {
        width: 100%;
        height: 100%;
        min-height: 600px;
        background: linear-gradient(155deg, #FBF8F1 0%, #EFE8D8 100%);
        border: none;
        border-radius: 0;
        padding: 28px;
        box-shadow: none;
        display: flex;
        align-items: stretch;
        justify-content: center;
    }
    .cover-ph-inner {
        flex: 1;
        border: 2px double #B8AA92;
        padding: 28px 20px;
        display: flex;
        flex-direction: column;
        align-items: center;
        justify-content: center;
        text-align: center;
        gap: 14px;
    }
    .cover-ph-author {
        font-size: 16px;
        color: #4A4338;
        letter-spacing: 0.03em;
    }
    .cover-ph-ornament {
        font-size: 20px;
        color: #9C8B70;
    }
    .cover-ph-title {
        font-size: 24px;
        font-weight: bold;
        color: #2B241B;
        line-height: 1.25;
    }
    .cover-ph-series {
        font-size: 13px;
        color: #6B6254;
        font-style: italic;
        margin-top: 6px;
    }
    .title-page {
        justify-content: space-between;
        padding: 22px 44px 18px 46px;
        background: linear-gradient(to left, #FDFBF7 94%, #F6F2EA 100%);
        box-shadow: inset 18px 0 24px -18px rgba(0, 0, 0, 0.14);
    }
    .running-header, .spread-header {
        text-align: center;
        font-size: 12px;
        font-style: normal;
        font-weight: normal;
        color: #8A857C;
        letter-spacing: 0.01em;
        min-height: 18px;
    }
    .title-page-body {
        margin: auto 0;
        padding: 14px 0;
        font-size: __BASE_FONT_SIZE__;
    }
    .page-num {
        display: block;
        text-align: center;
        font-size: 12px;
        font-style: normal;
        font-weight: normal;
        color: #8A857C;
    }
    .text-spread {
        padding: 22px 44px 18px 44px;
    }
    .text-spread::before {
        content: "";
        position: absolute;
        top: 0;
        bottom: 0;
        left: 50%;
        width: 36px;
        transform: translateX(-50%);
        background: linear-gradient(
            to right,
            rgba(0, 0, 0, 0) 0%,
            rgba(0, 0, 0, 0.055) 48%,
            rgba(0, 0, 0, 0.09) 50%,
            rgba(0, 0, 0, 0.045) 52%,
            rgba(0, 0, 0, 0) 100%
        );
        pointer-events: none;
    }
    .spread-header {
        margin-bottom: 16px;
    }
    .book-columns {
        column-count: 2;
        column-gap: 72px;
        column-fill: balance;
        min-height: 520px;
        font-size: __BASE_FONT_SIZE__;
        hyphens: auto;
        -webkit-hyphens: auto;
    }
    .book-columns p {
        font-style: normal;
        font-weight: normal;
        line-height: 1.45;
        margin: 0;
        orphans: 2;
        widows: 2;
    }
    .chapter-heading {
        break-after: avoid;
        -webkit-column-break-after: avoid;
    }
    .spread-footer {
        display: grid;
        grid-template-columns: 1fr 1fr;
        gap: 72px;
        margin-top: 18px;
    }
    .divider {
        border: none;
        border-top: 1px dashed #d5cfc2;
        margin: 14px 0;
    }
    .book-meta-card {
        background-color: #FDFBF7;
        border-radius: 6px;
        padding: 18px 24px;
        box-shadow: 0 4px 16px rgba(0, 0, 0, 0.10);
    }
    .preview-footer {
        text-align: center;
        font-size: 12px;
        font-style: italic;
        color: #777268;
        margin-top: 2px;
    }
    @media (max-width: 760px) {
        .title-spread {
            grid-template-columns: 1fr;
        }
        .cover-page {
            border-right: none;
            border-bottom: 1px solid #E5DFD3;
            box-shadow: none;
        }
        .cover-page::after {
            display: none;
        }
        .book-cover-img {
            min-height: 0;
            max-height: 75vh;
        }
        .title-page {
            box-shadow: none;
        }
        .text-spread::before {
            display: none;
        }
        .book-columns {
            column-count: 1;
        }
        .spread-footer {
            grid-template-columns: 1fr;
        }
    }"""


def _build_preview_stylesheet(ctx):
    """Формирует CSS-стили двухстраничного предпросмотра из шаблона и контекста."""
    return (
        _PREVIEW_RICH_CSS_TEMPLATE
        .replace("__FONT_FACES__", ctx["font_faces"])
        .replace("__PARA_STACK__", ctx["para_stack"])
        .replace("__BASE_FONT_SIZE__", ctx["preview_base_font_size"])
        .replace("__PAGE_OUTLINE_CSS__", ctx["page_outline_css"])
        + ctx.get("eink_override_css", "")
    )


def _render_preview_rich_html(ctx, app_name, running_header_esc, cover_html, right_inner, body_parts, extra_table_html, footer_note):
    """Собирает полноценный HTML-документ с двухстраничными разворотами для WebView/браузера."""
    body_inner = "\n            ".join(body_parts)
    text_spread_html = ""
    if body_parts:
        text_spread_html = f"""
    <section class="book-spread text-spread">
        <div class="spread-header">{running_header_esc}</div>
        <div class="book-columns">
            {body_inner}
        </div>
        <div class="spread-footer">
            <span class="page-num">3</span>
            <span class="page-num">4</span>
        </div>
    </section>"""

    stylesheet = _build_preview_stylesheet(ctx)
    return f"""<!DOCTYPE html>
<html>
<head>
<meta charset="utf-8">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; img-src data:; style-src 'unsafe-inline'; font-src file: data:;">
<title>{tr("preview.html_title", app=app_name)}</title>
<style>
{stylesheet}
</style>
</head>
<body>
<div class="book-container">
    <section class="book-spread title-spread">
        <div class="book-page cover-page">
            {cover_html}
        </div>
        <div class="book-page title-page">
            <div class="running-header">{running_header_esc}</div>
            <div class="title-page-body">
                {right_inner}
            </div>
            <div class="page-num">2</div>
        </div>
    </section>
    {text_spread_html}
    {extra_table_html}
    <div class="preview-footer">{footer_note}</div>
</div>
</body>
</html>"""


def build_full_preview_html(
    st,
    font_families,
    svg_mode,
    fonts_dir,
    app_name,
    app_version,
    p_al_lbl,
    img_al_lbl,
    for_browser=False,
    grayscale=False,
    book_preview=None,
    dropcaps_enable=True,
    use_web_engine=False,
    image_color_profile="none",
    simulate_eink=False,
    image_color_profile_custom=None,
):
    """Собирает HTML-страницу для встроенного превью (WKWebView / WebView2 / QWebEngineView / QTextEdit) или браузера."""
    import html as _html

    rich_html = bool(for_browser or use_web_engine)
    ctx = _prepare_preview_style_context(
        st,
        font_families,
        fonts_dir,
        rich_html,
        grayscale,
        image_color_profile=image_color_profile,
        simulate_eink=simulate_eink,
        image_color_profile_custom=image_color_profile_custom,
    )
    is_book_mode = bool(book_preview and (book_preview.get("title") or book_preview.get("blocks")))

    if is_book_mode:
        running_title, cover_html, right_parts, body_parts, extra_table_html = _build_book_mode_preview_parts(
            book_preview, ctx, dropcaps_enable
        )
    else:
        running_title, cover_html, right_parts, body_parts, extra_table_html = _build_sample_mode_preview_parts(
            ctx, svg_mode, p_al_lbl, img_al_lbl
        )

    right_inner = "\n            ".join(right_parts)
    running_header_esc = _html.escape(running_title)
    footer_note = tr("preview.sample_footer", app=app_name, ver=app_version)

    if not rich_html:
        return _render_preview_fallback_html(
            ctx, app_name, running_header_esc, cover_html, right_inner, body_parts, extra_table_html, footer_note
        )
    return _render_preview_rich_html(
        ctx, app_name, running_header_esc, cover_html, right_inner, body_parts, extra_table_html, footer_note
    )
