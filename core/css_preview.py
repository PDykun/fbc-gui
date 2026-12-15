"""Генерация HTML-предпросмотра стилей и фасад обратной совместимости для core/css_styles.py.

Чистый Python-модуль без зависимостей от PyQt6.
"""

from __future__ import annotations

import base64
import os
import re
from pathlib import Path

from core.css_styles import (
    _BASE_FONT_SIZE_RE,
    _CSS_COMMENT_RE,
    _CSS_FORBIDDEN_TOKEN_RE,
    _CSS_HEX_ESCAPE_RE,
    _CSS_LINE_CONT_RE,
    _CSS_MARGIN_RE,
    _CSS_SIMPLE_ESCAPE_RE,
    _CSS_UNSAFE_RE,
    _FONT_MAGIC_HEADERS,
    BASE_FONT_SIZE_OPTIONS,
    CUSTOM_CSS_MARKER,
    DEFAULT_CSS_UI_STATE,
    MAX_FONT_FILE_BYTES,
    MONOCHROME_CSS_UI_STATE,
    VALID_FONT_EXTENSIONS,
    _base_font_size_to_px,
    _find_sibling_font_variants,
    _is_bold_font_file,
    _is_italic_font_file,
    _normalize_base_font_size,
    _normalize_css_margin,
    _sanitize_css_font_family_name,
    _sanitize_css_state,
    _sanitize_css_value,
    _sanitize_font_filename,
    ensure_kfx_dropcap_css,
    generate_css_content,
    get_default_css_ui_state,
    get_monochrome_css_ui_state,
    install_user_fonts,
    is_valid_font_file,
    normalize_css_obfuscation,
    parse_css_file_to_state,
    parse_ttf_names,
    sanitize_custom_css,
    sanitize_preset_css,
)
from core.i18n import tr
from core.logger import get_logger
from core.preview_templates import (
    _PREVIEW_RICH_CSS_TEMPLATE,
    _build_preview_stylesheet,
    _render_preview_fallback_html,
    _render_preview_rich_html,
)

__all__ = [
    "BASE_FONT_SIZE_OPTIONS",
    "_BASE_FONT_SIZE_RE",
    "_CSS_MARGIN_RE",
    "CUSTOM_CSS_MARKER",
    "DEFAULT_CSS_UI_STATE",
    "MONOCHROME_CSS_UI_STATE",
    "get_default_css_ui_state",
    "get_monochrome_css_ui_state",
    "VALID_FONT_EXTENSIONS",
    "_FONT_MAGIC_HEADERS",
    "MAX_FONT_FILE_BYTES",
    "is_valid_font_file",
    "install_user_fonts",
    "parse_ttf_names",
    "parse_css_file_to_state",
    "_CSS_UNSAFE_RE",
    "_CSS_COMMENT_RE",
    "_CSS_HEX_ESCAPE_RE",
    "_CSS_LINE_CONT_RE",
    "_CSS_SIMPLE_ESCAPE_RE",
    "_CSS_FORBIDDEN_TOKEN_RE",
    "normalize_css_obfuscation",
    "sanitize_preset_css",
    "sanitize_custom_css",
    "_sanitize_css_value",
    "_sanitize_css_font_family_name",
    "_sanitize_font_filename",
    "_normalize_base_font_size",
    "_normalize_css_margin",
    "_base_font_size_to_px",
    "_sanitize_css_state",
    "_is_italic_font_file",
    "_is_bold_font_file",
    "_find_sibling_font_variants",
    "generate_css_content",
    "ensure_kfx_dropcap_css",
    "_PREVIEW_RICH_CSS_TEMPLATE",
    "_build_preview_stylesheet",
    "_render_preview_fallback_html",
    "_render_preview_rich_html",
    "_build_preview_font_faces",
    "_render_preview_cover_placeholder",
    "_process_preview_data_uri",
    "_prepare_preview_style_context",
    "_build_book_mode_preview_parts",
    "_build_sample_mode_preview_parts",
    "build_full_preview_html",
]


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


_BUILTIN_VIGNETTE_SVG = (
    '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 220 22" width="160" height="16" '
    'style="display:inline-block; vertical-align:middle;">'
    '<line x1="10" y1="11" x2="86" y2="11" stroke="#333333" stroke-width="1.2"/>'
    '<path d="M96 11 L110 4 L124 11 L110 18 Z" fill="none" stroke="#333333" stroke-width="1.3"/>'
    '<circle cx="110" cy="11" r="2.4" fill="#333333"/>'
    '<line x1="134" y1="11" x2="210" y2="11" stroke="#333333" stroke-width="1.2"/>'
    '</svg>'
)

_VIGNETTE_MIME_MAP = {
    ".svg": "image/svg+xml",
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
}


def _render_vignette_slot_html(slot_value, base_dir, gray_css=""):
    """Возвращает HTML-блок виньетки для предпросмотра (или '' если слот пуст/недоступен)."""
    from core.vignettes import (
        MAX_VIGNETTE_FILE_BYTES,
        VIGNETTE_VALUE_BUILTIN,
        normalize_vignette_slot_value,
        resolve_vignette_file_path,
    )

    norm = normalize_vignette_slot_value(slot_value)
    if not norm:
        return ""
    if norm == VIGNETTE_VALUE_BUILTIN:
        return (
            f'<div class="book-vignette" style="text-align: center; margin: 6px 0 8px 0; {gray_css}">'
            f'{_BUILTIN_VIGNETTE_SVG}</div>'
        )
    if not base_dir:
        return ""
    resolved = resolve_vignette_file_path(norm, base_dir)
    if not resolved:
        return ""
    ext = os.path.splitext(resolved)[1].lower()
    mime = _VIGNETTE_MIME_MAP.get(ext)
    if not mime:
        return ""
    try:
        if os.path.getsize(resolved) > MAX_VIGNETTE_FILE_BYTES:
            return ""
        with open(resolved, "rb") as fh:
            raw = fh.read(MAX_VIGNETTE_FILE_BYTES + 1)
        if not raw or len(raw) > MAX_VIGNETTE_FILE_BYTES:
            return ""
        b64 = base64.b64encode(raw).decode("ascii")
    except OSError:
        return ""
    return (
        '<div class="book-vignette" style="text-align: center; margin: 6px 0 8px 0;">'
        f'<img src="data:{mime};base64,{b64}" alt="" '
        f'style="max-width: 64%; max-height: 28px; height: auto; display: inline-block; {gray_css}">'
        '</div>'
    )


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


_PREVIEW_ALLOWED_INLINE_TAGS = frozenset({"i", "b", "sup", "sub", "s", "em", "strong", "br"})
_PREVIEW_FOOTNOTE_SUP_STYLE = "color: #2563eb; font-weight: bold; font-size: 75%;"


def _sanitize_preview_inline_html(fragment):
    """Санитизирует HTML-фрагмент превью книги, оставляя только безопасные строчные теги."""
    import html as _html
    from html.parser import HTMLParser

    raw = str(fragment or "")
    if not raw:
        return ""
    if "<" not in raw and ">" not in raw:
        return raw

    class _SafeInlineHTMLSanitizer(HTMLParser):
        def __init__(self):
            super().__init__(convert_charrefs=False)
            self.parts = []
            self.open_stack = []

        def handle_starttag(self, tag, attrs):
            t = tag.lower()
            if t not in _PREVIEW_ALLOWED_INLINE_TAGS:
                return
            if t == "br":
                self.parts.append("<br>")
                return
            if t == "sup":
                attr_map = {str(k).lower(): str(v or "").strip() for k, v in (attrs or [])}
                if attr_map.get("style") == _PREVIEW_FOOTNOTE_SUP_STYLE:
                    self.parts.append(f'<sup style="{_PREVIEW_FOOTNOTE_SUP_STYLE}">')
                else:
                    self.parts.append("<sup>")
            else:
                self.parts.append(f"<{t}>")
            self.open_stack.append(t)

        def handle_startendtag(self, tag, attrs):
            if tag.lower() == "br":
                self.parts.append("<br>")

        def handle_endtag(self, tag):
            t = tag.lower()
            if t not in _PREVIEW_ALLOWED_INLINE_TAGS or t == "br":
                return
            if t in self.open_stack:
                while self.open_stack:
                    top = self.open_stack.pop()
                    self.parts.append(f"</{top}>")
                    if top == t:
                        break

        def handle_data(self, data):
            self.parts.append(_html.escape(data, quote=False))

        def handle_entityref(self, name):
            self.parts.append(f"&{name};")

        def handle_charref(self, name):
            self.parts.append(f"&#{name};")

        def finish(self):
            while self.open_stack:
                self.parts.append(f"</{self.open_stack.pop()}>")
            return "".join(self.parts)

    parser = _SafeInlineHTMLSanitizer()
    try:
        parser.feed(raw)
        parser.close()
        return parser.finish()
    except Exception:
        return _html.escape(raw, quote=False)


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

    vig_html = ctx.get("vignette_html") or {}
    right_parts = []
    if book_preview.get("author"):
        right_parts.append(
            f'<div class="book-author" style="font-family: {ctx["author_stack"]}; font-size: {ctx["auth_sz"]}; color: {ctx["auth_cl"]}; '
            f'text-align: {ctx["auth_al"]}; font-style: {ctx["auth_style"]}; font-weight: bold; margin: 4px 0 6px 0;">'
            f'{_html.escape(book_preview["author"])}</div>'
        )
    if book_preview.get("title"):
        if vig_html.get("book.title_top"):
            right_parts.append(vig_html["book.title_top"])
        right_parts.append(
            f'<div class="book-title" style="font-family: {ctx["title_stack"]}; font-size: {ctx["h1_sz"]}; color: {ctx["h1_cl"]}; '
            f'text-align: {ctx["h1_al"]}; font-weight: bold; font-style: normal; margin: 4px 0 8px 0;">'
            f'{_html.escape(book_preview["title"])}</div>'
        )
        if vig_html.get("book.title_bottom"):
            right_parts.append(vig_html["book.title_bottom"])
    if book_preview.get("series"):
        right_parts.append(
            f'<div style="font-family: {ctx["para_stack"]}; text-align: {ctx["sub_align"]}; font-style: italic; font-weight: bold; '
            f'color: #555555; margin-bottom: 14px;">{_html.escape(book_preview["series"])}</div>'
        )
    if book_preview.get("annotation"):
        anno_html = "<br>".join(_sanitize_preview_inline_html(p) for p in book_preview["annotation"])
        right_parts.append(
            f'<div style="font-family: {ctx["para_stack"]}; font-size: {ctx["anno_size"]}; color: {ctx["anno_color"]}; text-align: {ctx["anno_align"]}; '
            f'font-style: {ctx["anno_style"]}; font-weight: normal; margin: 14px 12px;">{anno_html}</div>'
        )
    if book_preview.get("epigraph_lines"):
        epi_html = "<br>".join(_sanitize_preview_inline_html(ln) for ln in book_preview["epigraph_lines"])
        right_parts.append(
            f'<div style="font-family: {ctx["para_stack"]}; font-size: {ctx["epi_size"]}; color: {ctx["epi_color"]}; text-align: {ctx["epi_align"]}; '
            f'font-style: {ctx["epi_style"]}; margin-left: 22%; margin-top: 14px; margin-bottom: 4px;">{epi_html}</div>'
        )
        if book_preview.get("epigraph_author"):
            epi_auth = _sanitize_preview_inline_html(book_preview["epigraph_author"])
            right_parts.append(
                f'<div style="font-family: {ctx["para_stack"]}; font-size: {ctx["epi_size"]}; color: {ctx["epi_color"]}; text-align: {ctx["epi_align"]}; '
                f'font-weight: bold; font-style: normal; margin-left: 22%; margin-bottom: 10px;">'
                f'{epi_auth}</div>'
            )

    body_parts = []
    if book_preview.get("chapter_title"):
        if vig_html.get("chapter.title_top"):
            body_parts.append(vig_html["chapter.title_top"])
        safe_chap_title = _sanitize_preview_inline_html(book_preview["chapter_title"])
        body_parts.append(
            f'<div class="chapter-heading" style="font-family: {ctx["para_stack"]}; font-size: {ctx["h2_sz"]}; color: {ctx["h2_cl"]}; '
            f'text-align: {ctx["h2_al"]}; font-weight: bold; font-style: normal; margin: 0 0 12px 0;">'
            f'{safe_chap_title}</div>'
        )
        if vig_html.get("chapter.title_bottom"):
            body_parts.append(vig_html["chapter.title_bottom"])

    dropcap_used = False
    for btype, bcontent in book_preview.get("blocks", []):
        safe_bcontent = _sanitize_preview_inline_html(bcontent) if btype != "empty" else ""
        if btype == "p":
            if dropcaps_enable and not dropcap_used:
                m_lead = re.match(
                    r'^((?:&(?:#\d+|#x[0-9A-Fa-f]+|[A-Za-z]+);|[^A-Za-zА-Яа-яЁё<&])*)([A-Za-zА-Яа-яЁё])([\s\S]*)$',
                    safe_bcontent,
                )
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
                f'text-indent: {ctx["text_indent"]}; text-align: {ctx["p_align"]}; '
                f'margin: {ctx["p_margin_top"]} {ctx["p_margin_right"]} {ctx["p_margin_bottom"]} {ctx["p_margin_left"]};">{safe_bcontent}</p>'
            )
        elif btype == "subtitle":
            body_parts.append(
                f'<div style="font-family: {ctx["para_stack"]}; text-align: {ctx["sub_align"]}; font-style: italic; font-weight: bold; '
                f'color: #555555; margin: 10px 0; break-after: avoid;">{safe_bcontent}</div>'
            )
        elif btype == "empty":
            body_parts.append('<div style="height: 0.8em;"></div>')
        elif btype == "poem":
            body_parts.append(
                f'<div style="font-family: {ctx["para_stack"]}; font-size: {ctx["poem_size"]}; color: {ctx["poem_color"]}; text-align: {ctx["poem_align"]}; '
                f'font-style: {ctx["poem_style"]}; margin: 10px 1.8em; break-inside: avoid;">{safe_bcontent}</div>'
            )
        elif btype == "cite":
            body_parts.append(
                f'<div style="font-family: {ctx["para_stack"]}; font-size: {ctx["epi_size"]}; color: {ctx["epi_color"]}; font-style: italic; '
                f'margin: 10px 1.2em; padding-left: 10px; border-left: 2px solid #cbd5e1; break-inside: avoid;">{safe_bcontent}</div>'
            )

    if book_preview.get("footnote_paras"):
        fn_title = _sanitize_preview_inline_html(book_preview.get("footnote_title", ""))
        fn_hdr = (
            f'<div style="font-weight: bold; margin-bottom: 4px;">[{fn_title}]</div>'
            if fn_title
            else ""
        )
        fn_body = "<br>".join(_sanitize_preview_inline_html(p) for p in book_preview["footnote_paras"])
        body_parts.append(
            f'<div style="font-family: {ctx["para_stack"]}; font-size: {ctx["note_size"]}; color: {ctx["note_color"]}; '
            f'background-color: {ctx["note_bg_css"]}; border: {ctx["note_border"]}; font-style: {ctx["note_style"]}; '
            f'padding: 8px 12px; border-radius: 4px; margin: 12px 0; break-inside: avoid;">'
            f'{fn_hdr}{fn_body}</div>'
        )
    if vig_html.get("chapter.end"):
        body_parts.append(vig_html["chapter.end"])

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
    vig_html = ctx.get("vignette_html") or {}
    right_parts = [
        f'<div class="book-author" style="font-family: {ctx["author_stack"]}; font-size: {ctx["auth_sz"]}; color: {ctx["auth_cl"]}; '
        f'text-align: {ctx["auth_al"]}; font-style: {ctx["auth_style"]}; font-weight: bold; margin: 4px 0 6px 0;">'
        f'{tr("preview.sample_author")}</div>',
        vig_html.get("book.title_top", ""),
        f'<div class="book-title" style="font-family: {ctx["title_stack"]}; font-size: {ctx["h1_sz"]}; color: {ctx["h1_cl"]}; '
        f'text-align: {ctx["h1_al"]}; font-weight: bold; font-style: normal; margin: 4px 0 10px 0;">'
        f'{tr("preview.sample_title")}</div>',
        vig_html.get("book.title_bottom", ""),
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
        vig_html.get("chapter.title_top", ""),
        f'<div class="chapter-heading" style="font-family: {ctx["para_stack"]}; font-size: {ctx["h2_sz"]}; color: {ctx["h2_cl"]}; '
        f'text-align: {ctx["h2_al"]}; font-weight: bold; font-style: normal; margin: 0 0 10px 0;">'
        f'{tr("preview.sample_h2")}</div>',
        vig_html.get("chapter.title_bottom", ""),
        f'<p class="has-dropcap" style="font-family: {ctx["para_stack"]}; font-weight: normal; font-style: normal; '
        f'text-indent: 0; text-align: {ctx["p_align"]}; margin: 0;">'
        f'<span class="dropcap" style="font-family: {ctx["drop_stack"]}; font-size: {ctx["drop_size"]}; color: {ctx["drop_color"]}; '
        f'font-weight: bold; font-style: normal; float: left; line-height: 0.82; margin: 2px 6px 0 0;">'
        f'{tr("preview.sample_drop_letter")}</span>{tr("preview.sample_p1")}</p>',
        f'<p style="font-family: {ctx["para_stack"]}; font-weight: normal; font-style: normal; '
        f'text-indent: {ctx["text_indent"]}; text-align: {ctx["p_align"]}; '
        f'margin: {ctx["p_margin_top"]} {ctx["p_margin_right"]} {ctx["p_margin_bottom"]} {ctx["p_margin_left"]};">'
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
        vig_html.get("section.title_top", ""),
        f'<div style="font-family: {ctx["para_stack"]}; font-size: {ctx["h3_sz"]}; color: {ctx["h3_cl"]}; text-align: {ctx["h3_al"]}; '
        f'font-weight: bold; font-style: normal; margin: 12px 0 6px 0; break-after: avoid;">{tr("preview.sample_h3")}</div>',
        vig_html.get("section.title_bottom", ""),
        f'<p style="font-family: {ctx["para_stack"]}; font-weight: normal; font-style: normal; '
        f'text-indent: {ctx["text_indent"]}; text-align: {ctx["p_align"]}; '
        f'margin: {ctx["p_margin_top"]} {ctx["p_margin_right"]} {ctx["p_margin_bottom"]} {ctx["p_margin_left"]};">{tr("preview.sample_p3")}</p>',
        vig_html.get("section.end", ""),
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
        vig_html.get("chapter.end", ""),
    ]
    right_parts = [p for p in right_parts if p]
    body_parts = [p for p in body_parts if p]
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
    vignettes_enabled=False,
    vignettes_slots=None,
    vignettes_base_dir=None,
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
    vig_html = {}
    if vignettes_enabled and isinstance(vignettes_slots, dict):
        vig_base = vignettes_base_dir or (os.path.dirname(os.path.abspath(fonts_dir)) if fonts_dir else "")
        for slot_key, slot_val in vignettes_slots.items():
            rendered = _render_vignette_slot_html(slot_val, vig_base, gray_css=ctx.get("gray_css", ""))
            if rendered:
                vig_html[slot_key] = rendered
    ctx["vignette_html"] = vig_html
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
