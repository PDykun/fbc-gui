"""HTML и CSS шаблоны двухстраничного и резервного предпросмотра книг.

Чистый Python-модуль без зависимостей от PyQt6.
"""

from __future__ import annotations

import re

from core.i18n import tr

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
    custom_css = (ctx.get("custom_css") or "").strip()
    custom_block = f"\n    /* === CUSTOM CSS === */\n{custom_css}" if custom_css else ""
    return (
        _PREVIEW_RICH_CSS_TEMPLATE
        .replace("__FONT_FACES__", ctx["font_faces"])
        .replace("__PARA_STACK__", ctx["para_stack"])
        .replace("__BASE_FONT_SIZE__", ctx["preview_base_font_size"])
        .replace("__PAGE_OUTLINE_CSS__", ctx["page_outline_css"])
        + ctx.get("eink_override_css", "")
        + custom_block
    )


def _render_preview_fallback_html(
    ctx,
    app_name,
    running_header_esc,
    cover_html,
    right_inner,
    body_parts,
    extra_table_html,
    footer_note,
):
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
    {ctx.get("custom_css", "")}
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


def _render_preview_rich_html(
    ctx,
    app_name,
    running_header_esc,
    cover_html,
    right_inner,
    body_parts,
    extra_table_html,
    footer_note,
):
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
