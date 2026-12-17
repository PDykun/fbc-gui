"""Загрузка, Readability-очистка веб-статей, генерация обложки-превью и сборка FB2."""

from __future__ import annotations

import configparser
import html
import io
import json
import os
import plistlib
import re
import ssl
import time
import urllib.error
import urllib.parse
import urllib.request
import warnings
import xml.etree.ElementTree as ET
import zlib
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field
from datetime import UTC, datetime
from html.parser import HTMLParser
from pathlib import Path
from typing import Any

from PIL import Image, ImageDraw, ImageFont

from core.cover_studio import resolve_font_path
from core.doc_common import (
    _append_notes_and_binaries,
    _append_text_to_fb2_el,
    _build_fb2_shell,
)
from core.epub_importer import _XML_INVALID_CHARS_RE, _fb2_tag, _normalize_lang
from core.fs_utils import WIN_RESERVED_NAMES, decode_bytes_with_fallback
from core.logger import get_logger
from core.metadata_models import (
    _detect_image_mime_from_bytes,
    normalize_lang_code,
    split_author_name,
)
from core.online_libraries.models import (
    FILENAME_MODE_ORIGINAL,
    MEDIA_TYPE_TEXT,
    PROVIDER_LOCAL_FOLDER,
    LibrarySourceConfig,
)
from core.updater import is_allowed_network_target, is_safe_http_url

logger = get_logger("web_article")

WEB_ARTICLES_SOURCE_ID = "web_articles"
WEB_ARTICLES_SUBDIR = "web_articles"
WEB_ARTICLES_INDEX_FILE = "articles_index.json"

MAX_HTML_BYTES = 5 * 1024 * 1024  # 5 MB
MAX_IMAGE_BYTES = 3 * 1024 * 1024  # 3 MB per image
MAX_TOTAL_IMAGE_BYTES = 20 * 1024 * 1024  # 20 MB total per article
MAX_ARTICLE_IMAGES = 40
MAX_REDIRECTS = 5
DEFAULT_HTTP_TIMEOUT_SEC = 15.0
IMAGE_HTTP_TIMEOUT_SEC = 6.0
MAX_IMAGE_WORKERS = 6
MAX_TOTAL_IMAGES_TIME_SEC = 22.0
MAX_EMBEDDED_IMAGE_SIDE = 1600
LOW_CONTENT_WARNING_CHARS = 250

_DEFAULT_USER_AGENT = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)
_AD_NOISE_LINE_RE = re.compile(
    r"^(?:реклама\.?\s*(?:erid\s*=|ооо\b|ао\b|ип\b)?|erid\s*=|инн\s*:|рекламодатель\s*:|copy\s+id$)",
    re.IGNORECASE,
)

_VOID_TAGS = frozenset({
    "area", "base", "br", "col", "embed", "hr", "img", "input",
    "link", "meta", "param", "source", "track", "wbr",
})
_DROP_SUBTREE_TAGS = frozenset({
    "script", "style", "noscript", "iframe", "svg", "canvas", "form",
    "nav", "footer", "aside", "button", "select", "textarea", "input",
    "template", "dialog", "audio", "video", "object", "embed",
})
_BLOCK_TAGS = frozenset({
    "p", "div", "section", "article", "main", "blockquote", "pre",
    "ul", "ol", "li", "h1", "h2", "h3", "h4", "h5", "h6", "figure",
    "figcaption", "table", "tr", "hr", "dd", "dt", "header",
})

_NEGATIVE_HINT_RE = re.compile(
    r"(?:comment|combx|disqus|foot|header|menu|meta|nav|pager|pagination|"
    r"popup|promo|related|remark|rss|share|shoutbox|sidebar|social|sponsor|"
    r"subscribe|newsletter|cookie|gdpr|consent|breadcrumb|author-bio|widget|"
    r"advert|ad-|ads-|banner|modal|overlay|login|signup|paywall|toc)",
    re.IGNORECASE,
)
_POSITIVE_HINT_RE = re.compile(
    r"(?:article|body|content|entry|hentry|h-entry|main|page|post|story|"
    r"text|blog|markdown|prose|post-content|article-body|entry-content)",
    re.IGNORECASE,
)
_CHARSET_RE = re.compile(r"charset\s*=\s*['\"]?([a-zA-Z0-9._-]+)", re.IGNORECASE)
_WHITESPACE_RE = re.compile(r"\s+")
_WORD_RE = re.compile(r"[\wА-Яа-яЁё]+", re.UNICODE)


class WebArticleError(RuntimeError):
    """Ошибка загрузки или разбора веб-статьи."""


@dataclass
class WebArticleImage:
    """Изображение, найденное в статье (или обложка og:image)."""

    url: str
    alt: str = ""
    caption: str = ""
    raw_bytes: bytes = b""
    mime_type: str = ""
    bin_id: str = ""


@dataclass
class WebArticleBlock:
    """Структурный блок очищенной статьи (подготовлен для сборки одиночного FB2 и будущего омнибуса)."""

    kind: str  # heading | paragraph | quote | code | list | image | hr | table
    text: str = ""
    level: int = 2  # для heading (1..6)
    items: list[str] = field(default_factory=list)  # для list / table rows
    ordered: bool = False  # для list
    image_url: str = ""
    image_alt: str = ""
    image_caption: str = ""
    runs: list[tuple[str, str, str]] = field(default_factory=list)  # (kind: text|em|strong|code|link, text, href)


@dataclass
class WebArticle:
    """Нормализованная модель очищенной веб-статьи."""

    url: str
    canonical_url: str = ""
    domain: str = ""
    site_name: str = ""
    title: str = ""
    author: str = ""
    published_at: str = ""
    fetched_at: str = ""
    lang: str = "ru"
    description: str = ""
    lead_image_url: str = ""
    lead_image_bytes: bytes = b""
    lead_image_mime: str = ""
    blocks: list[WebArticleBlock] = field(default_factory=list)
    images: dict[str, WebArticleImage] = field(default_factory=dict)
    word_count: int = 0
    reading_minutes: int = 1
    low_content_warning: bool = False
    series: str = ""

    def excerpt_paragraphs(self, max_paras: int = 4, max_chars: int = 900) -> list[str]:
        """Возвращает первые несколько содержательных абзацев для превью и обложки."""
        out: list[str] = []
        total = 0
        for blk in self.blocks:
            if blk.kind not in ("paragraph", "quote"):
                continue
            txt = _WHITESPACE_RE.sub(" ", blk.text).strip()
            if len(txt) < 20:
                continue
            if total + len(txt) > max_chars and out:
                break
            out.append(txt)
            total += len(txt)
            if len(out) >= max_paras:
                break
        return out


@dataclass
class WebDigest:
    """Модель омнибуса / дайджеста из нескольких очищенных веб-статей."""

    title: str
    author: str = ""
    series: str = ""
    lang: str = "ru"
    articles: list[WebArticle] = field(default_factory=list)
    created_at: str = ""

    def __post_init__(self) -> None:
        if not self.created_at:
            self.created_at = datetime.now(UTC).strftime("%Y-%m-%d %H:%M UTC")

    @property
    def total_words(self) -> int:
        return sum(max(0, int(a.word_count or 0)) for a in self.articles)

    @property
    def total_reading_minutes(self) -> int:
        words = self.total_words
        return max(1, round(words / 200)) if words else max(1, len(self.articles))

    @property
    def total_images(self) -> int:
        return sum(len(a.images) for a in self.articles)

    @property
    def domains(self) -> list[str]:
        seen: list[str] = []
        for a in self.articles:
            d = (a.domain or a.site_name or "").strip()
            if d and d not in seen:
                seen.append(d)
        return seen


# ---------------------------------------------------------------------------
# Безопасный HTTP-загрузчик с защитой от SSRF
# ---------------------------------------------------------------------------


def _build_ssl_context() -> ssl.SSLContext:
    try:
        import certifi

        return ssl.create_default_context(cafile=certifi.where())
    except Exception:
        return ssl.create_default_context()


class _NoRedirectHandler(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def normalize_article_url(raw_url: str) -> str:
    """Нормализует введённый пользователем URL и проверяет базовую безопасность."""
    url = str(raw_url or "").strip()
    if not url:
        return ""
    if not re.match(r"^[a-zA-Z][a-zA-Z0-9+.-]*://", url):
        if "." in url.split("/", 1)[0] and " " not in url:
            url = "https://" + url
    return url


_MD_LINK_URL_RE = re.compile(r"\[[^\]]*\]\((https?://[^\s)]+)\)", re.IGNORECASE)
_BARE_HTTP_URL_RE = re.compile(r"https?://[^\s<>\"'`\])]+", re.IGNORECASE)


def parse_article_urls(raw_text: str) -> list[str]:
    """Извлекает и дедуплицирует список http(s) URL из многострочного текста (по строкам, списком или Markdown)."""
    urls: list[str] = []
    seen: set[str] = set()

    def _add(cand: str) -> None:
        cleaned = cand.strip().rstrip(",;.")
        norm = normalize_article_url(cleaned)
        if not norm or norm in seen:
            return
        if not is_safe_http_url(norm, allow_relative=False, require_https=False):
            return
        seen.add(norm)
        urls.append(norm)

    for raw_line in str(raw_text or "").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        # Снимаем маркеры списка (-, *, •, 1.)
        line = re.sub(r"^(?:[-*•]|\d+[.)])\s+", "", line).strip()
        if not line:
            continue
        md_matches = _MD_LINK_URL_RE.findall(line)
        if md_matches:
            for m in md_matches:
                _add(m)
            continue
        http_matches = _BARE_HTTP_URL_RE.findall(line)
        if http_matches:
            for m in http_matches:
                _add(m)
            continue
        # Домен без схемы (например, example.com/post)
        for token in re.split(r"[\s,;]+", line):
            tok = token.strip()
            if tok and "." in tok.split("/", 1)[0]:
                _add(tok)
    return urls


def _validate_public_http_url(url: str) -> None:
    if not is_safe_http_url(url, allow_relative=False, require_https=False):
        raise WebArticleError("Поддерживаются только ссылки http:// и https://")
    if not is_allowed_network_target(url, allow_private=False, resolve_dns=True):
        raise WebArticleError("Доступ к локальным и приватным сетевым адресам запрещён")


def _decompress_bounded(raw: bytes, encoding: str, max_bytes: int) -> bytes:
    """Распаковывает gzip/deflate с жёстким контролем лимита байт (защита от gzip-бомбы)."""
    enc = (encoding or "").strip().lower()
    if not enc or enc == "identity":
        return raw
    if enc in ("gzip", "x-gzip"):
        dec = zlib.decompressobj(16 + zlib.MAX_WBITS)
    elif enc == "deflate":
        dec = zlib.decompressobj(zlib.MAX_WBITS)
    else:
        return raw

    out_chunks: list[bytes] = []
    total = 0
    try:
        mv = memoryview(raw)
        step = 65536
        for pos in range(0, len(mv), step):
            part = dec.decompress(mv[pos : pos + step], max_bytes - total + 1)
            total += len(part)
            if total > max_bytes or dec.unconsumed_tail:
                raise WebArticleError(f"Размер ответа превышает лимит ({max_bytes // (1024 * 1024)} МБ)")
            out_chunks.append(part)
        tail = dec.flush(max_bytes - total + 1)
        total += len(tail)
        if total > max_bytes:
            raise WebArticleError(f"Размер ответа превышает лимит ({max_bytes // (1024 * 1024)} МБ)")
        out_chunks.append(tail)
        return b"".join(out_chunks)
    except zlib.error:
        if enc == "deflate":
            dec2 = zlib.decompressobj(-zlib.MAX_WBITS)
            data2 = dec2.decompress(raw, max_bytes + 1)
            if len(data2) > max_bytes or dec2.unconsumed_tail:
                raise WebArticleError(f"Размер ответа превышает лимит ({max_bytes // (1024 * 1024)} МБ)") from None
            return data2
        return raw


def fetch_url_bytes(
    url: str,
    *,
    max_bytes: int = MAX_HTML_BYTES,
    timeout_sec: float = DEFAULT_HTTP_TIMEOUT_SEC,
    accept: str = "text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,*/*;q=0.8",
    referer: str = "",
    is_document: bool = True,
    cancel_event=None,
) -> tuple[bytes, str, str]:
    """Безопасно скачивает URL с проверкой SSRF на каждом редиректе, поддержкой gzip и лимитом байт.

    Возвращает ``(raw_bytes, final_url, content_type)``.
    """
    current_url = normalize_article_url(url)
    _validate_public_http_url(current_url)

    ssl_ctx = _build_ssl_context()
    opener = urllib.request.build_opener(
        urllib.request.HTTPSHandler(context=ssl_ctx),
        _NoRedirectHandler(),
    )

    for _hop in range(MAX_REDIRECTS + 1):
        if cancel_event is not None and cancel_event.is_set():
            raise WebArticleError("Загрузка отменена")
        headers = {
            "User-Agent": _DEFAULT_USER_AGENT,
            "Accept": accept,
            "Accept-Language": "ru-RU,ru;q=0.9,en-US;q=0.8,en;q=0.7",
            "Accept-Encoding": "gzip, deflate",
        }
        if is_document:
            headers.update({
                "Sec-Fetch-Dest": "document",
                "Sec-Fetch-Mode": "navigate",
                "Sec-Fetch-Site": "none",
                "Upgrade-Insecure-Requests": "1",
            })
        elif referer:
            headers["Referer"] = referer
            headers["Sec-Fetch-Dest"] = "image"
            headers["Sec-Fetch-Mode"] = "no-cors"

        req = urllib.request.Request(current_url, headers=headers)
        try:
            resp = opener.open(req, timeout=timeout_sec)
        except urllib.error.HTTPError as e:
            if e.code in (301, 302, 303, 307, 308):
                loc = e.headers.get("Location") if e.headers else ""
                e.close()
                if not loc:
                    raise WebArticleError(f"HTTP {e.code}: пустой заголовок Location") from e
                next_url = urllib.parse.urljoin(current_url, loc.strip())
                _validate_public_http_url(next_url)
                current_url = next_url
                continue
            code = getattr(e, "code", 0)
            reason = getattr(e, "reason", "") or str(e)
            e.close()
            raise WebArticleError(f"HTTP {code}: {reason}") from e
        except urllib.error.URLError as e:
            raise WebArticleError(f"Ошибка сети: {e.reason}") from e
        except OSError as e:
            raise WebArticleError(f"Ошибка соединения: {e}") from e

        with resp:
            ctype = str(resp.headers.get("Content-Type") or "").strip()
            cenc = str(resp.headers.get("Content-Encoding") or "").strip().lower()
            cl_raw = resp.headers.get("Content-Length")
            if cl_raw and cl_raw.isdigit() and int(cl_raw) > max_bytes:
                raise WebArticleError(f"Размер ответа превышает лимит ({max_bytes // (1024 * 1024)} МБ)")
            chunks: list[bytes] = []
            total = 0
            while True:
                if cancel_event is not None and cancel_event.is_set():
                    raise WebArticleError("Загрузка отменена")
                chunk = resp.read(65536)
                if not chunk:
                    break
                total += len(chunk)
                if total > max_bytes:
                    raise WebArticleError(f"Размер ответа превышает лимит ({max_bytes // (1024 * 1024)} МБ)")
                chunks.append(chunk)
            raw_data = b"".join(chunks)
            if cenc and cenc != "identity":
                raw_data = _decompress_bounded(raw_data, cenc, max_bytes)
            return raw_data, current_url, ctype

    raise WebArticleError("Слишком много перенаправлений")


def decode_html_bytes(raw: bytes, content_type: str = "") -> str:
    """Декодирует HTML-байты с учётом Content-Type и <meta charset>."""
    if not raw:
        return ""
    m = _CHARSET_RE.search(content_type or "")
    if m:
        enc = m.group(1).strip()
        try:
            return raw.decode(enc, errors="replace")
        except LookupError:
            pass
    head = raw[:4096].decode("ascii", errors="ignore")
    m2 = _CHARSET_RE.search(head)
    if m2:
        enc = m2.group(1).strip()
        try:
            return raw.decode(enc, errors="replace")
        except LookupError:
            pass
    return decode_bytes_with_fallback(raw)


# ---------------------------------------------------------------------------
# Лёгкий DOM-парсер на базе stdlib html.parser + Readability-эвристика
# ---------------------------------------------------------------------------


class _DomNode:
    __slots__ = ("tag", "attrs", "children", "parent")

    def __init__(self, tag: str, attrs: dict[str, str] | None = None, parent: _DomNode | None = None):
        self.tag = tag
        self.attrs = attrs or {}
        self.children: list[_DomNode | str] = []
        self.parent = parent

    def attr(self, name: str, default: str = "") -> str:
        return self.attrs.get(name, default)

    def iter_elements(self):
        yield self
        for ch in self.children:
            if isinstance(ch, _DomNode):
                yield from ch.iter_elements()

    def text_content(self) -> str:
        parts: list[str] = []

        def _walk(node: _DomNode) -> None:
            for ch in node.children:
                if isinstance(ch, str):
                    parts.append(ch)
                elif isinstance(ch, _DomNode) and ch.tag not in _DROP_SUBTREE_TAGS:
                    if ch.tag == "br":
                        parts.append("\n")
                    else:
                        _walk(ch)

        _walk(self)
        return _WHITESPACE_RE.sub(" ", "".join(parts)).strip()

    def link_text_length(self) -> int:
        total = 0
        for el in self.iter_elements():
            if el.tag == "a":
                total += len(el.text_content())
        return total


class _DomBuilder(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.root = _DomNode("document")
        self._stack: list[_DomNode] = [self.root]

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        t = tag.lower()
        attr_map = {str(k).lower(): ("" if v is None else str(v)) for k, v in attrs}
        node = _DomNode(t, attr_map, parent=self._stack[-1])
        self._stack[-1].children.append(node)
        if t not in _VOID_TAGS:
            self._stack.append(node)

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        t = tag.lower()
        attr_map = {str(k).lower(): ("" if v is None else str(v)) for k, v in attrs}
        node = _DomNode(t, attr_map, parent=self._stack[-1])
        self._stack[-1].children.append(node)

    def handle_endtag(self, tag: str) -> None:
        t = tag.lower()
        if t in _VOID_TAGS:
            return
        for idx in range(len(self._stack) - 1, 0, -1):
            if self._stack[idx].tag == t:
                del self._stack[idx:]
                break

    def handle_data(self, data: str) -> None:
        if data:
            self._stack[-1].children.append(data)


def _parse_html_dom(html_text: str) -> _DomNode:
    builder = _DomBuilder()
    builder.feed(html_text or "")
    builder.close()
    return builder.root


def _extract_json_ld_article(root: _DomNode) -> dict[str, Any]:
    """Ищет JSON-LD объект типа Article / NewsArticle / BlogPosting."""
    article_types = {"article", "newsarticle", "blogposting", "techarticle", "report", "scholarlyarticle"}
    for el in root.iter_elements():
        if el.tag != "script" or "ld+json" not in el.attr("type").lower():
            continue
        raw = "".join(ch for ch in el.children if isinstance(ch, str)).strip()
        if not raw:
            continue
        try:
            payload = json.loads(raw)
        except Exception:
            continue
        candidates: list[dict] = []
        if isinstance(payload, dict):
            if isinstance(payload.get("@graph"), list):
                candidates.extend(x for x in payload["@graph"] if isinstance(x, dict))
            candidates.append(payload)
        elif isinstance(payload, list):
            candidates.extend(x for x in payload if isinstance(x, dict))

        for item in candidates:
            t_raw = item.get("@type")
            types = [t_raw] if isinstance(t_raw, str) else (t_raw if isinstance(t_raw, list) else [])
            if any(str(t).strip().lower() in article_types for t in types):
                return item
    return {}


def _extract_json_ld_author(ld: dict[str, Any]) -> str:
    au = ld.get("author")
    if isinstance(au, str):
        return au.strip()
    if isinstance(au, dict):
        return str(au.get("name") or "").strip()
    if isinstance(au, list):
        names = []
        for entry in au:
            if isinstance(entry, str) and entry.strip():
                names.append(entry.strip())
            elif isinstance(entry, dict) and str(entry.get("name") or "").strip():
                names.append(str(entry["name"]).strip())
        return ", ".join(names)
    return ""


def _extract_json_ld_image(ld: dict[str, Any]) -> str:
    img = ld.get("image")
    if isinstance(img, str):
        return img.strip()
    if isinstance(img, dict):
        return str(img.get("url") or "").strip()
    if isinstance(img, list) and img:
        first = img[0]
        if isinstance(first, str):
            return first.strip()
        if isinstance(first, dict):
            return str(first.get("url") or "").strip()
    return ""


def _clean_title_suffix(title: str, site_name: str, domain: str) -> str:
    t = _WHITESPACE_RE.sub(" ", html.unescape(title or "")).strip()
    if not t:
        return ""
    for sep in (" — ", " – ", " | ", " - ", " :: "):
        if sep in t:
            left, right = t.rsplit(sep, 1)
            r_low = right.strip().lower()
            s_low = (site_name or "").strip().lower()
            d_low = (domain or "").strip().lower()
            if left.strip() and (
                (s_low and (r_low == s_low or s_low in r_low))
                or (d_low and (r_low == d_low or d_low.split(".")[0] == r_low))
            ):
                return left.strip()
    return t


def _pick_best_src_from_srcset(srcset: str) -> str:
    best_url = ""
    best_w = -1
    for part in (srcset or "").split(","):
        tokens = part.strip().split()
        if not tokens:
            continue
        u = tokens[0].strip()
        w = 0
        if len(tokens) > 1:
            m = re.match(r"(\d+)(?:w|x)", tokens[1].lower())
            if m:
                w = int(m.group(1))
        if u and w >= best_w:
            best_w = w
            best_url = u
    return best_url


def _resolve_img_url(el: _DomNode, base_url: str) -> str:
    for attr_name in ("data-src", "data-original", "data-lazy-src", "src"):
        val = el.attr(attr_name).strip()
        if val and not val.lower().startswith("data:"):
            return urllib.parse.urljoin(base_url, val)
    srcset = el.attr("data-srcset") or el.attr("srcset")
    if srcset:
        picked = _pick_best_src_from_srcset(srcset)
        if picked and not picked.lower().startswith("data:"):
            return urllib.parse.urljoin(base_url, picked)
    return ""


def _is_noise_node(node: _DomNode) -> bool:
    if node.tag in _DROP_SUBTREE_TAGS:
        return True
    if node.attr("hidden") != "" or "display:none" in node.attr("style").replace(" ", "").lower():
        return True
    if node.attr("aria-hidden").lower() == "true":
        return True
    hint = f"{node.attr('id')} {node.attr('class')} {node.attr('role')}".strip()
    if hint and _NEGATIVE_HINT_RE.search(hint) and not _POSITIVE_HINT_RE.search(hint):
        if node.tag not in ("body", "html", "article", "main"):
            return True
    return False


def _score_candidate(node: _DomNode) -> float:
    text = node.text_content()
    text_len = len(text)
    if text_len < 120:
        return 0.0

    score = 0.0
    if node.tag == "article":
        score += 35.0
    elif node.tag == "main":
        score += 28.0
    elif node.tag == "section":
        score += 8.0
    elif node.tag == "div":
        score += 5.0

    hint = f"{node.attr('id')} {node.attr('class')} {node.attr('role')} {node.attr('itemprop')}"
    if _POSITIVE_HINT_RE.search(hint):
        score += 25.0
    if _NEGATIVE_HINT_RE.search(hint):
        score -= 30.0

    p_count = 0
    p_text_len = 0
    for ch in node.iter_elements():
        if ch.tag == "p":
            pt = ch.text_content()
            if len(pt) >= 35:
                p_count += 1
                p_text_len += len(pt)
                score += 3.0 + min(len(pt) / 100.0, 5.0) + pt.count(",") * 0.6

    if p_count == 0:
        # Фолбэк для статей на <div>/<br> без <p>
        score += min(text_len / 120.0, 20.0)
    else:
        score += min(p_text_len / 200.0, 40.0)

    link_density = node.link_text_length() / max(1, text_len)
    if link_density > 0.45:
        score *= 0.25
    elif link_density > 0.25:
        score *= (1.0 - link_density)
    return score


def _select_main_content_node(root: _DomNode) -> _DomNode:
    best_node = root
    best_score = -1.0
    body_node = None

    for el in root.iter_elements():
        if el.tag == "body":
            body_node = el
        if _is_noise_node(el):
            continue
        if el.tag not in ("article", "main", "section", "div", "body"):
            continue
        sc = _score_candidate(el)
        if sc > best_score:
            best_score = sc
            best_node = el

    if best_score <= 0.0 and body_node is not None:
        return body_node
    return best_node


def _collect_inline_runs(node: _DomNode, base_url: str) -> list[tuple[str, str, str]]:
    """Извлекает линейную последовательность inline-фрагментов (text, em, strong, code, link)."""
    runs: list[tuple[str, str, str]] = []

    def _walk(cur: _DomNode, style: str = "text", href: str = "") -> None:
        for ch in cur.children:
            if isinstance(ch, str):
                txt = html.unescape(ch)
                if txt:
                    runs.append((style, txt, href))
            elif isinstance(ch, _DomNode):
                if _is_noise_node(ch) or ch.tag == "img":
                    continue
                if ch.tag == "br":
                    runs.append(("text", "\n", ""))
                elif ch.tag in ("em", "i"):
                    _walk(ch, "em", href)
                elif ch.tag in ("strong", "b"):
                    _walk(ch, "strong", href)
                elif ch.tag in ("code", "kbd", "samp"):
                    _walk(ch, "code", href)
                elif ch.tag == "a":
                    raw_href = ch.attr("href").strip()
                    resolved = ""
                    if raw_href and not raw_href.startswith(("#", "javascript:", "mailto:")):
                        resolved = urllib.parse.urljoin(base_url, raw_href)
                        if not is_safe_http_url(resolved, allow_relative=False, require_https=False):
                            resolved = ""
                    _walk(ch, "link" if resolved else style, resolved)
                else:
                    _walk(ch, style, href)

    _walk(node)
    # Нормализуем пробелы, сохраняя границы между соседними ранами
    merged: list[tuple[str, str, str]] = []
    for kind, txt, href in runs:
        norm = re.sub(r"[ \t\r\f\v]+", " ", txt)
        if not norm:
            continue
        if merged and merged[-1][0] == kind and merged[-1][2] == href:
            merged[-1] = (kind, merged[-1][1] + norm, href)
        else:
            merged.append((kind, norm, href))
    if merged:
        k0, t0, h0 = merged[0]
        merged[0] = (k0, t0.lstrip(), h0)
        kl, tl, hl = merged[-1]
        merged[-1] = (kl, tl.rstrip(), hl)
    return [(k, t, h) for k, t, h in merged if t]


def _extract_blocks_from_node(content_node: _DomNode, base_url: str, title_to_skip: str = "") -> list[WebArticleBlock]:
    blocks: list[WebArticleBlock] = []
    seen_img_urls: set[str] = set()
    norm_skip_title = _WHITESPACE_RE.sub(" ", title_to_skip or "").strip().lower()

    def _add_img(img_el: _DomNode, caption: str = "") -> None:
        img_url = _resolve_img_url(img_el, base_url)
        if not img_url or img_url in seen_img_urls:
            return
        if not is_safe_http_url(img_url, allow_relative=False, require_https=False):
            return
        # Пропускаем крошечные иконки/трекеры по явным атрибутам width/height
        for dim_attr in ("width", "height"):
            raw_d = img_el.attr(dim_attr).strip().lower().rstrip("px")
            if raw_d.isdigit() and 0 < int(raw_d) < 40:
                return
        seen_img_urls.add(img_url)
        blocks.append(
            WebArticleBlock(
                kind="image",
                image_url=img_url,
                image_alt=img_el.attr("alt").strip(),
                image_caption=caption.strip(),
            )
        )

    def _walk(node: _DomNode) -> None:
        for ch in node.children:
            if isinstance(ch, str):
                continue
            if not isinstance(ch, _DomNode) or _is_noise_node(ch):
                continue

            tag = ch.tag
            if tag in ("h1", "h2", "h3", "h4", "h5", "h6"):
                txt = ch.text_content()
                if not txt:
                    continue
                if tag == "h1" and norm_skip_title and txt.lower() == norm_skip_title:
                    continue
                blocks.append(WebArticleBlock(kind="heading", text=txt, level=int(tag[1])))
            elif tag == "p":
                for sub in ch.iter_elements():
                    if sub.tag == "img":
                        _add_img(sub)
                runs = _collect_inline_runs(ch, base_url)
                plain = _WHITESPACE_RE.sub(" ", "".join(r[1] for r in runs)).strip()
                if plain:
                    blocks.append(WebArticleBlock(kind="paragraph", text=plain, runs=runs))
            elif tag == "blockquote":
                txt = ch.text_content()
                if txt:
                    blocks.append(WebArticleBlock(kind="quote", text=txt, runs=_collect_inline_runs(ch, base_url)))
            elif tag == "pre":
                raw_code = "".join(
                    c if isinstance(c, str) else c.text_content()
                    for c in ch.children
                )
                code_lines = [ln.rstrip() for ln in html.unescape(raw_code).replace("\r\n", "\n").splitlines()]
                code_text = "\n".join(code_lines).strip("\n")
                if code_text:
                    blocks.append(WebArticleBlock(kind="code", text=code_text))
            elif tag in ("ul", "ol"):
                items = []
                for li in ch.children:
                    if isinstance(li, _DomNode) and li.tag == "li":
                        li_txt = li.text_content()
                        if li_txt:
                            items.append(li_txt)
                if items:
                    blocks.append(WebArticleBlock(kind="list", items=items, ordered=(tag == "ol")))
            elif tag == "figure":
                cap = ""
                imgs = []
                for sub in ch.iter_elements():
                    if sub.tag == "figcaption" and not cap:
                        cap = sub.text_content()
                    elif sub.tag == "img":
                        imgs.append(sub)
                for i_idx, img_el in enumerate(imgs):
                    _add_img(img_el, caption=cap if i_idx == len(imgs) - 1 else "")
            elif tag == "img":
                _add_img(ch)
            elif tag == "hr":
                blocks.append(WebArticleBlock(kind="hr"))
            elif tag == "table":
                rows_txt = []
                for tr_el in ch.iter_elements():
                    if tr_el.tag == "tr":
                        cells = [
                            td.text_content()
                            for td in tr_el.children
                            if isinstance(td, _DomNode) and td.tag in ("td", "th")
                        ]
                        cells = [c for c in cells if c]
                        if cells:
                            rows_txt.append(" | ".join(cells))
                if rows_txt:
                    blocks.append(WebArticleBlock(kind="table", items=rows_txt))
            else:
                has_block_children = any(
                    isinstance(sub, _DomNode) and sub.tag in _BLOCK_TAGS for sub in ch.children
                )
                if has_block_children:
                    _walk(ch)
                else:
                    for sub in ch.iter_elements():
                        if sub.tag == "img":
                            _add_img(sub)
                    runs = _collect_inline_runs(ch, base_url)
                    plain = _WHITESPACE_RE.sub(" ", "".join(r[1] for r in runs)).strip()
                    if len(plain) >= 25:
                        blocks.append(WebArticleBlock(kind="paragraph", text=plain, runs=runs))

    _walk(content_node)
    return blocks


def _parse_trafilatura_inline_runs(el: ET.Element, base_url: str) -> list[tuple[str, str, str]]:
    """Извлекает inline-фрагменты (text, em, strong, code, link) из XML-элемента trafilatura."""
    runs: list[tuple[str, str, str]] = []

    def _emit(style: str, text: str | None, href: str = "") -> None:
        if not text:
            return
        norm = re.sub(r"[ \t\r\f\v]+", " ", text)
        if not norm:
            return
        if runs and runs[-1][0] == style and runs[-1][2] == href:
            runs[-1] = (style, runs[-1][1] + norm, href)
        else:
            runs.append((style, norm, href))

    def _walk(node: ET.Element, style: str = "text", href: str = "") -> None:
        _emit(style, node.text, href)
        for ch in node:
            ctag = (ch.tag or "").lower()
            if ctag == "graphic":
                _emit(style, ch.tail, href)
                continue
            if ctag == "lb":
                _emit("text", "\n", "")
            elif ctag == "hi":
                rend = (ch.attrib.get("rend") or "").lower()
                if "#b" in rend:
                    _walk(ch, "strong", href)
                elif "#i" in rend:
                    _walk(ch, "em", href)
                elif "#t" in rend:
                    _walk(ch, "code", href)
                else:
                    _walk(ch, style, href)
            elif ctag == "code":
                _walk(ch, "code", href)
            elif ctag == "ref":
                raw_href = (ch.attrib.get("target") or "").strip()
                resolved = ""
                if raw_href and not raw_href.startswith(("#", "javascript:", "mailto:")):
                    resolved = urllib.parse.urljoin(base_url, raw_href)
                    if not is_safe_http_url(resolved, allow_relative=False, require_https=False):
                        resolved = ""
                _walk(ch, "link" if resolved else style, resolved)
            else:
                _walk(ch, style, href)
            _emit(style, ch.tail, href)

    _walk(el)
    if runs:
        k0, t0, h0 = runs[0]
        runs[0] = (k0, t0.lstrip(), h0)
        kl, tl, hl = runs[-1]
        runs[-1] = (kl, tl.rstrip(), hl)
    return [(k, t, h) for k, t, h in runs if t]


def _extract_with_trafilatura(
    html_text: str,
    base_url: str,
    title_to_skip: str = "",
) -> tuple[list[WebArticleBlock], dict[str, str]]:
    """Извлекает очищенные блоки и метаданные статьи через trafilatura (ленивый импорт)."""
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            import trafilatura
    except Exception:
        return [], {}

    meta_out: dict[str, str] = {}
    try:
        meta = trafilatura.extract_metadata(html_text, default_url=base_url)
        if meta is not None:
            for attr_name in ("title", "author", "sitename", "date", "description", "image", "language"):
                val = getattr(meta, attr_name, None)
                if isinstance(val, str) and val.strip():
                    meta_out[attr_name] = val.strip()
    except Exception as e:
        logger.debug("trafilatura.extract_metadata failed: %s", e)

    try:
        xml_str = trafilatura.extract(
            html_text,
            url=base_url,
            output_format="xml",
            include_formatting=True,
            include_images=True,
            include_links=True,
            include_tables=True,
            include_comments=False,
            deduplicate=True,
        )
    except Exception as e:
        logger.debug("trafilatura.extract failed: %s", e)
        return [], meta_out

    if not xml_str:
        return [], meta_out

    try:
        doc_root = ET.fromstring(xml_str)
    except ET.ParseError:
        return [], meta_out

    main_el = doc_root.find("main")
    if main_el is None:
        main_el = doc_root

    blocks: list[WebArticleBlock] = []
    seen_img_urls: set[str] = set()
    norm_skip_title = _WHITESPACE_RE.sub(" ", title_to_skip or meta_out.get("title") or "").strip().lower()

    def _add_graphic(g_el: ET.Element) -> None:
        raw_src = (g_el.attrib.get("src") or g_el.attrib.get("url") or "").strip()
        if not raw_src or raw_src.lower().startswith("data:"):
            return
        img_url = urllib.parse.urljoin(base_url, raw_src)
        if img_url in seen_img_urls:
            return
        if not is_safe_http_url(img_url, allow_relative=False, require_https=False):
            return
        seen_img_urls.add(img_url)
        alt = (g_el.attrib.get("alt") or "").strip()
        cap = (g_el.attrib.get("title") or "").strip()
        blocks.append(WebArticleBlock(kind="image", image_url=img_url, image_alt=alt, image_caption=cap))

    for ch in main_el:
        tag = (ch.tag or "").lower()
        if tag == "head":
            txt = _WHITESPACE_RE.sub(" ", "".join(ch.itertext())).strip()
            if not txt:
                continue
            rend = (ch.attrib.get("rend") or "h2").lower()
            lvl = int(rend[1]) if len(rend) == 2 and rend[0] == "h" and rend[1].isdigit() else 2
            if lvl == 1 and norm_skip_title and txt.lower() == norm_skip_title:
                continue
            blocks.append(WebArticleBlock(kind="heading", text=txt, level=lvl))
        elif tag == "p":
            for g in ch.findall(".//graphic"):
                _add_graphic(g)
            runs = _parse_trafilatura_inline_runs(ch, base_url)
            plain = _WHITESPACE_RE.sub(" ", "".join(r[1] for r in runs)).strip()
            if plain:
                blocks.append(WebArticleBlock(kind="paragraph", text=plain, runs=runs))
        elif tag == "quote":
            runs = _parse_trafilatura_inline_runs(ch, base_url)
            plain = _WHITESPACE_RE.sub(" ", "".join(r[1] for r in runs)).strip()
            if plain:
                blocks.append(WebArticleBlock(kind="quote", text=plain, runs=runs))
        elif tag == "code":
            code_text = "".join(ch.itertext()).replace("\r\n", "\n").strip("\n")
            if code_text:
                blocks.append(WebArticleBlock(kind="code", text=code_text))
        elif tag == "list":
            items = []
            for item_el in ch.findall("item"):
                item_txt = _WHITESPACE_RE.sub(" ", "".join(item_el.itertext())).strip()
                if item_txt:
                    items.append(item_txt)
            if items:
                rend = (ch.attrib.get("rend") or "").lower()
                blocks.append(WebArticleBlock(kind="list", items=items, ordered=(rend == "ol")))
        elif tag == "graphic":
            _add_graphic(ch)
        elif tag == "table":
            rows_txt = []
            for row_el in ch.findall("row"):
                cells = [
                    _WHITESPACE_RE.sub(" ", "".join(c.itertext())).strip()
                    for c in row_el.findall("cell")
                ]
                cells = [c for c in cells if c]
                if cells:
                    rows_txt.append(" | ".join(cells))
            if rows_txt:
                blocks.append(WebArticleBlock(kind="table", items=rows_txt))

    return blocks, meta_out


def _postprocess_blocks(blocks: list[WebArticleBlock], title: str = "") -> list[WebArticleBlock]:
    """Удаляет дубликат заголовка, рекламные маркировки (Erid/ИНН) и повторы подряд."""
    norm_title = _WHITESPACE_RE.sub(" ", title or "").strip().lower()
    cleaned: list[WebArticleBlock] = []
    prev_text_norm = ""

    for blk in blocks:
        if blk.kind in ("paragraph", "heading", "quote"):
            txt = _WHITESPACE_RE.sub(" ", blk.text or "").strip()
            if not txt:
                continue
            if _AD_NOISE_LINE_RE.match(txt):
                continue
            low = txt.lower()
            if not cleaned and norm_title and low == norm_title:
                continue
            if low == prev_text_norm:
                continue
            prev_text_norm = low
            cleaned.append(blk)
        else:
            prev_text_norm = ""
            cleaned.append(blk)
    return cleaned


def _blocks_text_length(blocks: list[WebArticleBlock]) -> int:
    total = 0
    for blk in blocks:
        if blk.text:
            total += len(blk.text)
        elif blk.items:
            total += sum(len(x) for x in blk.items)
    return total


def extract_web_article(html_text: str, url: str) -> WebArticle:
    """Извлекает метаданные и очищенную структуру статьи из HTML-строки (trafilatura + DOM-фолбэк)."""
    root = _parse_html_dom(html_text)
    parsed_url = urllib.parse.urlsplit(url)
    domain = (parsed_url.hostname or "").lower()
    if domain.startswith("www."):
        domain = domain[4:]

    # Собираем <meta>, <link rel="canonical">, <title>, <html lang>
    meta_by_name: dict[str, str] = {}
    meta_by_prop: dict[str, str] = {}
    canonical_url = url
    doc_title = ""
    html_lang = ""
    first_h1 = ""

    for el in root.iter_elements():
        if el.tag == "html" and not html_lang:
            html_lang = el.attr("lang").strip()
        elif el.tag == "title" and not doc_title:
            doc_title = el.text_content()
        elif el.tag == "h1" and not first_h1 and not _is_noise_node(el):
            first_h1 = el.text_content()
        elif el.tag == "link" and el.attr("rel").lower() == "canonical":
            href = el.attr("href").strip()
            if href:
                cand = urllib.parse.urljoin(url, href)
                if is_safe_http_url(cand, allow_relative=False, require_https=False):
                    canonical_url = cand
        elif el.tag == "meta":
            content = html.unescape(el.attr("content").strip())
            if not content:
                continue
            n = el.attr("name").strip().lower()
            p = el.attr("property").strip().lower()
            if n and n not in meta_by_name:
                meta_by_name[n] = content
            if p and p not in meta_by_prop:
                meta_by_prop[p] = content

    ld = _extract_json_ld_article(root)
    base_url = canonical_url or url

    # Основной экстрактор: trafilatura (XML + метаданные) с фолбэком на встроенный DOM-парсер
    traf_blocks, traf_meta = _extract_with_trafilatura(html_text, base_url)

    site_name = (
        meta_by_prop.get("og:site_name")
        or (ld.get("publisher", {}).get("name") if isinstance(ld.get("publisher"), dict) else "")
        or traf_meta.get("sitename")
        or domain
    ).strip()

    raw_title = (
        str(ld.get("headline") or "").strip()
        or meta_by_prop.get("og:title")
        or meta_by_name.get("twitter:title")
        or traf_meta.get("title")
        or first_h1
        or doc_title
        or domain
        or "Untitled"
    )
    title = _clean_title_suffix(raw_title, site_name, domain) or raw_title

    author = (
        _extract_json_ld_author(ld)
        or meta_by_name.get("author")
        or meta_by_prop.get("article:author")
        or meta_by_name.get("byl")
        or traf_meta.get("author")
        or ""
    ).strip()
    if author.lower().startswith(("http://", "https://")):
        author = ""
    if not author:
        author = site_name or domain

    published_at = (
        str(ld.get("datePublished") or "").strip()
        or meta_by_prop.get("article:published_time")
        or meta_by_name.get("pubdate")
        or meta_by_name.get("date")
        or traf_meta.get("date")
        or ""
    )[:10]

    description = (
        str(ld.get("description") or "").strip()
        or meta_by_prop.get("og:description")
        or meta_by_name.get("description")
        or meta_by_name.get("twitter:description")
        or traf_meta.get("description")
        or ""
    ).strip()

    lead_img_raw = (
        _extract_json_ld_image(ld)
        or meta_by_prop.get("og:image")
        or meta_by_name.get("twitter:image")
        or traf_meta.get("image")
        or ""
    )
    lead_image_url = ""
    if lead_img_raw:
        resolved_lead = urllib.parse.urljoin(base_url, lead_img_raw)
        if is_safe_http_url(resolved_lead, allow_relative=False, require_https=False):
            lead_image_url = resolved_lead

    lang_raw = (
        html_lang
        or meta_by_prop.get("og:locale")
        or str(ld.get("inLanguage") or "")
        or traf_meta.get("language")
        or ""
    )
    lang = normalize_lang_code(lang_raw)

    # Выбираем trafilatura, если она дала полноценный текст; иначе сравниваем с DOM-фолбэком
    if _blocks_text_length(traf_blocks) >= 120:
        blocks = traf_blocks
    else:
        content_node = _select_main_content_node(root)
        dom_blocks = _extract_blocks_from_node(content_node, base_url, title_to_skip=title)
        blocks = dom_blocks if _blocks_text_length(dom_blocks) > _blocks_text_length(traf_blocks) else traf_blocks

    blocks = _postprocess_blocks(blocks, title=title)

    # Считаем объём текста и время чтения (200 слов/мин)
    all_text_parts = []
    for blk in blocks:
        if blk.text:
            all_text_parts.append(blk.text)
        elif blk.items:
            all_text_parts.extend(blk.items)
    joined_text = " ".join(all_text_parts)
    words = _WORD_RE.findall(joined_text)
    word_count = len(words)
    reading_minutes = max(1, round(word_count / 200)) if word_count else 1

    if not lang:
        cyr = sum(1 for ch in joined_text[:2000] if "а" <= ch.lower() <= "я" or ch.lower() == "ё")
        lat = sum(1 for ch in joined_text[:2000] if "a" <= ch.lower() <= "z")
        lang = "ru" if cyr >= lat else "en"

    fetched_at = datetime.now(UTC).strftime("%Y-%m-%d %H:%M UTC")
    return WebArticle(
        url=url,
        canonical_url=canonical_url,
        domain=domain,
        site_name=site_name,
        title=title,
        author=author,
        published_at=published_at,
        fetched_at=fetched_at,
        lang=lang or "ru",
        description=description,
        lead_image_url=lead_image_url,
        blocks=blocks,
        word_count=word_count,
        reading_minutes=reading_minutes,
        low_content_warning=len(joined_text.strip()) < LOW_CONTENT_WARNING_CHARS,
        series=site_name or domain,
    )


def _normalize_image_for_fb2(raw_bytes: bytes) -> tuple[bytes, str]:
    """Конвертирует WebP/AVIF/большие изображения в JPEG/PNG через Pillow для совместимости с ридерами."""
    mime = _detect_image_mime_from_bytes(raw_bytes)
    try:
        with Image.open(io.BytesIO(raw_bytes)) as img:
            w, h = img.size
            needs_resize = max(w, h) > MAX_EMBEDDED_IMAGE_SIDE
            needs_convert = mime not in ("image/jpeg", "image/png")
            if not needs_resize and not needs_convert:
                return raw_bytes, mime
            if needs_resize:
                img.thumbnail((MAX_EMBEDDED_IMAGE_SIDE, MAX_EMBEDDED_IMAGE_SIDE), Image.Resampling.LANCZOS)
            buf = io.BytesIO()
            if img.mode in ("RGBA", "LA", "P") and mime == "image/png":
                img.convert("RGBA").save(buf, format="PNG", optimize=True)
                return buf.getvalue(), "image/png"
            if img.mode != "RGB":
                bg = Image.new("RGB", img.size, (255, 255, 255))
                if img.mode in ("RGBA", "LA"):
                    bg.paste(img, mask=img.split()[-1])
                else:
                    bg.paste(img.convert("RGB"))
                img = bg
            img.save(buf, format="JPEG", quality=86, optimize=True)
            return buf.getvalue(), "image/jpeg"
    except Exception:
        if mime in ("image/jpeg", "image/png"):
            return raw_bytes, mime
        return b"", ""


def download_article_images(
    article: WebArticle,
    *,
    include_body_images: bool = True,
    cancel_event=None,
    progress_cb: Callable[[str, int, int], None] | None = None,
    max_total_time_sec: float = MAX_TOTAL_IMAGES_TIME_SEC,
) -> None:
    """Параллельно скачивает обложку и изображения статьи с соблюдением лимитов времени, байт и SSRF."""
    referer = article.canonical_url or article.url
    deadline = time.monotonic() + max_total_time_sec

    # Собираем уникальный упорядоченный список URL изображений для скачивания
    body_blocks: list[WebArticleBlock] = []
    seen_urls: set[str] = set()
    if include_body_images:
        for blk in article.blocks:
            if blk.kind != "image" or not blk.image_url:
                continue
            if blk.image_url in article.images or blk.image_url in seen_urls:
                continue
            seen_urls.add(blk.image_url)
            body_blocks.append(blk)
            if len(body_blocks) >= MAX_ARTICLE_IMAGES:
                break

    urls_to_fetch: list[str] = []
    if article.lead_image_url and not article.lead_image_bytes:
        urls_to_fetch.append(article.lead_image_url)
    for blk in body_blocks:
        if blk.image_url not in urls_to_fetch:
            urls_to_fetch.append(blk.image_url)

    total_imgs = len(urls_to_fetch)
    if total_imgs == 0:
        return

    if progress_cb is not None:
        progress_cb("images", 0, total_imgs)

    def _fetch_one(img_url: str) -> tuple[str, bytes, str]:
        if cancel_event is not None and cancel_event.is_set():
            return img_url, b"", ""
        remaining = deadline - time.monotonic()
        if remaining <= 0.5:
            return img_url, b"", ""
        try:
            raw, _final, _ct = fetch_url_bytes(
                img_url,
                max_bytes=MAX_IMAGE_BYTES,
                timeout_sec=min(IMAGE_HTTP_TIMEOUT_SEC, remaining),
                accept="image/avif,image/webp,image/png,image/jpeg,*/*;q=0.5",
                referer=referer,
                is_document=False,
                cancel_event=cancel_event,
            )
            norm, mime = _normalize_image_for_fb2(raw)
            return img_url, norm, mime
        except Exception as e:
            logger.debug("Пропущено изображение %s: %s", img_url, e)
            return img_url, b"", ""

    fetched_map: dict[str, tuple[bytes, str]] = {}
    done_count = 0
    workers = min(MAX_IMAGE_WORKERS, total_imgs)
    with ThreadPoolExecutor(max_workers=workers) as pool:
        future_to_url = {pool.submit(_fetch_one, u): u for u in urls_to_fetch}
        for fut in as_completed(future_to_url):
            if cancel_event is not None and cancel_event.is_set():
                for pending in future_to_url:
                    pending.cancel()
                break
            done_count += 1
            try:
                u, norm, mime = fut.result()
                if norm and mime:
                    fetched_map[u] = (norm, mime)
            except Exception:
                pass
            if progress_cb is not None:
                progress_cb("images", done_count, total_imgs)
            if time.monotonic() >= deadline:
                for pending in future_to_url:
                    pending.cancel()
                break

    total_bytes = 0
    if article.lead_image_url and not article.lead_image_bytes:
        lead_res = fetched_map.get(article.lead_image_url)
        if lead_res:
            article.lead_image_bytes, article.lead_image_mime = lead_res
            total_bytes += len(lead_res[0])

    img_counter = 0
    for blk in body_blocks:
        res = fetched_map.get(blk.image_url)
        if not res:
            continue
        norm, mime = res
        if total_bytes + len(norm) > MAX_TOTAL_IMAGE_BYTES:
            break
        img_counter += 1
        ext = "png" if mime == "image/png" else "jpg"
        bin_id = f"img_{img_counter:03d}.{ext}"
        article.images[blk.image_url] = WebArticleImage(
            url=blk.image_url,
            alt=blk.image_alt,
            caption=blk.image_caption,
            raw_bytes=norm,
            mime_type=mime,
            bin_id=bin_id,
        )
        total_bytes += len(norm)
        if not article.lead_image_bytes:
            article.lead_image_bytes = norm
            article.lead_image_mime = mime


def fetch_and_extract_web_article(
    url: str,
    *,
    include_images: bool = True,
    cancel_event=None,
    progress_cb: Callable[[str, int, int], None] | None = None,
) -> WebArticle:
    """Полный цикл: загрузка HTML → очистка trafilatura → параллельное скачивание изображений."""
    if progress_cb is not None:
        progress_cb("page", 0, 0)
    raw_html, final_url, content_type = fetch_url_bytes(url, cancel_event=cancel_event)
    if progress_cb is not None:
        progress_cb("extract", 0, 0)
    html_text = decode_html_bytes(raw_html, content_type)
    article = extract_web_article(html_text, final_url)
    download_article_images(
        article,
        include_body_images=include_images,
        cancel_event=cancel_event,
        progress_cb=progress_cb,
    )
    return article


def fetch_and_extract_web_digest(
    urls: list[str],
    *,
    include_images: bool = True,
    cancel_event=None,
    progress_cb: Callable[[int, int, str, str, int, int], None] | None = None,
    article_fetcher: Callable[..., WebArticle] | None = None,
) -> tuple[list[WebArticle], list[tuple[str, str]]]:
    """Загружает и очищает список статей для дайджеста, не прерываясь на одиночных ошибках.

    Возвращает ``(articles, errors)``, где ``errors`` — список ``(url, error_message)``.
    ``progress_cb(art_idx, art_total, url, stage, done, total)`` вызывается по ходу загрузки.
    """
    clean_urls: list[str] = []
    seen: set[str] = set()
    for raw_u in urls:
        u = normalize_article_url(raw_u)
        if u and u not in seen:
            seen.add(u)
            clean_urls.append(u)

    articles: list[WebArticle] = []
    errors: list[tuple[str, str]] = []
    total_urls = len(clean_urls)

    for idx, u in enumerate(clean_urls, start=1):
        if cancel_event is not None and cancel_event.is_set():
            break

        def _sub_progress(stage: str, done: int, total: int, _idx=idx, _u=u) -> None:
            if progress_cb is not None:
                progress_cb(_idx, total_urls, _u, stage, done, total)

        try:
            if callable(article_fetcher):
                _sub_progress("page", 0, 0)
                art = article_fetcher(u, include_images, cancel_event)
            else:
                art = fetch_and_extract_web_article(
                    u,
                    include_images=include_images,
                    cancel_event=cancel_event,
                    progress_cb=_sub_progress,
                )
            if cancel_event is not None and cancel_event.is_set():
                break
            if art is not None:
                articles.append(art)
        except Exception as e:
            if cancel_event is not None and cancel_event.is_set():
                break
            logger.warning("Дайджест: ошибка загрузки %s: %s", u, e)
            errors.append((u, str(e)))

    return articles, errors


# ---------------------------------------------------------------------------
# Генератор обложки в виде превью страницы (Pillow, 1200x1800)
# ---------------------------------------------------------------------------


def _load_pil_font(fonts_dir: Path | str | None, size: int, *, bold: bool = False):
    for name in ("PT Astra Serif", "DejaVu Serif", "Liberation Serif"):
        fp = resolve_font_path(name, bold=bold, fonts_dir=fonts_dir)
        if fp is not None:
            try:
                return ImageFont.truetype(str(fp), size=size)
            except Exception:
                continue
    return ImageFont.load_default()


def _wrap_text_lines(draw: ImageDraw.ImageDraw, text: str, font, max_width: int, max_lines: int) -> list[str]:
    words = _WHITESPACE_RE.sub(" ", text or "").strip().split()
    if not words:
        return []
    lines: list[str] = []
    cur = words[0]
    for w in words[1:]:
        cand = f"{cur} {w}"
        if draw.textlength(cand, font=font) <= max_width:
            cur = cand
        else:
            lines.append(cur)
            cur = w
            if len(lines) >= max_lines - 1:
                break
    remaining_idx = sum(len(ln.split()) for ln in lines)
    tail_words = words[remaining_idx:]
    if tail_words and len(lines) < max_lines:
        last = ""
        truncated = False
        for _idx, w in enumerate(tail_words):
            cand = f"{last} {w}".strip()
            if draw.textlength(cand, font=font) <= max_width:
                last = cand
            else:
                truncated = True
                break
        if truncated or len(tail_words) > len(last.split()):
            while last and draw.textlength(last + "…", font=font) > max_width:
                last = last[:-1].rstrip()
            last = (last or tail_words[0][:12]) + "…"
        if last:
            lines.append(last)
    return lines[:max_lines]


def render_web_article_preview_cover(
    article: WebArticle,
    *,
    fonts_dir: Path | str | None = None,
    size: tuple[int, int] = (1200, 1800),
) -> tuple[bytes, str]:
    """Генерирует обложку в виде аккуратного превью веб-страницы (JPEG)."""
    w, h = size
    bg_color = (247, 245, 240)
    card_bg = (255, 255, 255)
    bar_bg = (238, 235, 228)
    border_col = (214, 210, 200)
    ink_dark = (26, 28, 33)
    ink_body = (52, 56, 64)
    ink_muted = (112, 118, 128)
    accent = (58, 102, 178)

    img = Image.new("RGB", (w, h), bg_color)
    draw = ImageDraw.Draw(img)

    # Внешняя карточка-лист браузера
    pad_x = 54
    pad_y = 54
    card_rect = (pad_x, pad_y, w - pad_x, h - pad_y)
    draw.rounded_rectangle(card_rect, radius=26, fill=card_bg, outline=border_col, width=3)

    # Верхняя адресная полоса в стиле браузера
    bar_h = 84
    draw.rounded_rectangle((pad_x, pad_y, w - pad_x, pad_y + bar_h), radius=26, fill=bar_bg)
    draw.rectangle((pad_x, pad_y + bar_h - 26, w - pad_x, pad_y + bar_h), fill=bar_bg)
    draw.line((pad_x, pad_y + bar_h, w - pad_x, pad_y + bar_h), fill=border_col, width=2)

    # Три нейтральные точки окна
    dot_y = pad_y + bar_h // 2
    for i, col in enumerate(((196, 192, 184), (180, 176, 168), (164, 160, 152))):
        cx = pad_x + 38 + i * 26
        draw.ellipse((cx - 7, dot_y - 7, cx + 7, dot_y + 7), fill=col)

    # Адресная строка с доменом
    font_url = _load_pil_font(fonts_dir, 26, bold=False)
    font_meta = _load_pil_font(fonts_dir, 28, bold=False)
    font_title = _load_pil_font(fonts_dir, 56, bold=True)
    font_body = _load_pil_font(fonts_dir, 30, bold=False)

    url_pill = (pad_x + 128, pad_y + 18, w - pad_x - 32, pad_y + bar_h - 18)
    draw.rounded_rectangle(url_pill, radius=14, fill=card_bg, outline=border_col, width=2)
    domain_txt = article.domain or article.site_name or "web"
    draw.text((url_pill[0] + 20, url_pill[1] + 10), domain_txt[:48], fill=ink_muted, font=font_url)

    # Контентная область страницы
    cx0 = pad_x + 56
    cx1 = w - pad_x - 56
    content_w = cx1 - cx0
    y = pad_y + bar_h + 46

    # Мета-строка (сайт · дата · время чтения)
    meta_parts = [p for p in (article.site_name or article.domain, article.published_at, f"~{article.reading_minutes} min") if p]
    meta_line = "  ·  ".join(meta_parts)
    draw.text((cx0, y), meta_line[:64], fill=accent, font=font_meta)
    y += 48

    # Заголовок статьи
    title_lines = _wrap_text_lines(draw, article.title or domain_txt, font_title, content_w, max_lines=4)
    for ln in title_lines:
        draw.text((cx0, y), ln, fill=ink_dark, font=font_title)
        y += 68
    y += 10

    # Автор
    if article.author and article.author.lower() != (article.site_name or "").lower():
        draw.text((cx0, y), article.author[:60], fill=ink_muted, font=font_meta)
        y += 44

    # Тонкий разделитель
    draw.line((cx0, y + 6, cx1, y + 6), fill=border_col, width=2)
    y += 30

    # Lead-изображение (если скачалось) в аккуратной 16:9 рамке
    if article.lead_image_bytes:
        try:
            with Image.open(io.BytesIO(article.lead_image_bytes)) as hero_src:
                hero_rgb = hero_src.convert("RGB")
                target_w = content_w
                target_h = min(460, int(round(target_w * 9 / 16)))
                src_ratio = hero_rgb.width / max(1, hero_rgb.height)
                dst_ratio = target_w / max(1, target_h)
                if src_ratio > dst_ratio:
                    new_w = int(round(hero_rgb.height * dst_ratio))
                    left = max(0, (hero_rgb.width - new_w) // 2)
                    hero_rgb = hero_rgb.crop((left, 0, left + new_w, hero_rgb.height))
                else:
                    new_h = int(round(hero_rgb.width / dst_ratio))
                    top = max(0, (hero_rgb.height - new_h) // 2)
                    hero_rgb = hero_rgb.crop((0, top, hero_rgb.width, top + new_h))
                hero_resized = hero_rgb.resize((target_w, target_h), Image.Resampling.LANCZOS)
                img.paste(hero_resized, (cx0, y))
                draw.rectangle((cx0, y, cx0 + target_w, y + target_h), outline=border_col, width=2)
                y += target_h + 32
        except Exception:
            pass

    # Начальные абзацы статьи (превью текста страницы)
    bottom_limit = h - pad_y - 54
    paras = article.excerpt_paragraphs(max_paras=6, max_chars=1400)
    if not paras and article.description:
        paras = [article.description]

    for para in paras:
        if y + 42 > bottom_limit:
            break
        remaining_lines = max(1, (bottom_limit - y) // 42)
        p_lines = _wrap_text_lines(draw, para, font_body, content_w, max_lines=min(6, remaining_lines))
        for ln in p_lines:
            if y + 40 > bottom_limit:
                break
            draw.text((cx0, y), ln, fill=ink_body, font=font_body)
            y += 42
        y += 18

    # Мягкое затухание внизу страницы, чтобы превью выглядело завершённым
    fade_h = 110
    fade_top = h - pad_y - fade_h - 10
    if fade_top > pad_y + bar_h:
        overlay = Image.new("RGBA", (w, h), (0, 0, 0, 0))
        ov_draw = ImageDraw.Draw(overlay)
        for dy in range(fade_h):
            alpha = int(round(235 * (dy / max(1, fade_h - 1)) ** 1.4))
            ov_draw.line((pad_x + 3, fade_top + dy, w - pad_x - 3, fade_top + dy), fill=(255, 255, 255, alpha))
        img = Image.alpha_composite(img.convert("RGBA"), overlay).convert("RGB")

    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=88, optimize=True)
    return buf.getvalue(), "image/jpeg"


def render_web_digest_preview_cover(
    digest: WebDigest,
    *,
    fonts_dir: Path | str | None = None,
    size: tuple[int, int] = (1200, 1800),
) -> tuple[bytes, str]:
    """Генерирует обложку-превью для веб-дайджеста (коллекции статей) в формате JPEG 1200x1800."""
    w, h = size
    bg_color = (244, 241, 234)
    card_bg = (255, 255, 255)
    bar_bg = (234, 230, 221)
    border_col = (208, 203, 192)
    ink_dark = (24, 26, 31)
    ink_body = (48, 52, 60)
    ink_muted = (108, 114, 124)
    accent = (58, 102, 178)

    img = Image.new("RGB", (w, h), bg_color)
    draw = ImageDraw.Draw(img)

    # Лёгкий эффект стопки страниц позади основной карточки дайджеста
    pad_x = 54
    pad_y = 54
    draw.rounded_rectangle(
        (pad_x + 14, pad_y - 14, w - pad_x + 14, h - pad_y - 14),
        radius=26,
        fill=(238, 235, 228),
        outline=border_col,
        width=2,
    )
    card_rect = (pad_x, pad_y, w - pad_x, h - pad_y)
    draw.rounded_rectangle(card_rect, radius=26, fill=card_bg, outline=border_col, width=3)

    # Верхняя полоса дайджеста
    bar_h = 84
    draw.rounded_rectangle((pad_x, pad_y, w - pad_x, pad_y + bar_h), radius=26, fill=bar_bg)
    draw.rectangle((pad_x, pad_y + bar_h - 26, w - pad_x, pad_y + bar_h), fill=bar_bg)
    draw.line((pad_x, pad_y + bar_h, w - pad_x, pad_y + bar_h), fill=border_col, width=2)

    dot_y = pad_y + bar_h // 2
    for i, col in enumerate(((196, 192, 184), (180, 176, 168), (164, 160, 152))):
        cx = pad_x + 38 + i * 26
        draw.ellipse((cx - 7, dot_y - 7, cx + 7, dot_y + 7), fill=col)

    font_url = _load_pil_font(fonts_dir, 26, bold=False)
    font_meta = _load_pil_font(fonts_dir, 28, bold=False)
    font_title = _load_pil_font(fonts_dir, 58, bold=True)
    font_item_title = _load_pil_font(fonts_dir, 32, bold=True)
    font_item_meta = _load_pil_font(fonts_dir, 24, bold=False)

    url_pill = (pad_x + 128, pad_y + 18, w - pad_x - 32, pad_y + bar_h - 18)
    draw.rounded_rectangle(url_pill, radius=14, fill=card_bg, outline=border_col, width=2)
    domains = digest.domains
    pill_txt = ", ".join(domains[:3]) + (f" +{len(domains) - 3}" if len(domains) > 3 else "")
    draw.text((url_pill[0] + 20, url_pill[1] + 10), (pill_txt or "web digest")[:50], fill=ink_muted, font=font_url)

    cx0 = pad_x + 56
    cx1 = w - pad_x - 56
    content_w = cx1 - cx0
    y = pad_y + bar_h + 44

    # Мета-строка дайджеста
    n_art = len(digest.articles)
    date_str = (digest.created_at or "")[:10]
    meta_parts = [p for p in (f"{n_art} art.", f"~{digest.total_reading_minutes} min", date_str) if p]
    draw.text((cx0, y), "  ·  ".join(meta_parts), fill=accent, font=font_meta)
    y += 48

    # Заголовок дайджеста
    title_lines = _wrap_text_lines(draw, digest.title or "Web Digest", font_title, content_w, max_lines=3)
    for ln in title_lines:
        draw.text((cx0, y), ln, fill=ink_dark, font=font_title)
        y += 70
    y += 6

    if digest.author:
        draw.text((cx0, y), digest.author[:64], fill=ink_muted, font=font_meta)
        y += 44

    draw.line((cx0, y + 6, cx1, y + 6), fill=border_col, width=2)
    y += 28

    # Коллаж превью-изображений (до 3 обложек статей в ряд)
    hero_blobs = [a.lead_image_bytes for a in digest.articles if a.lead_image_bytes][:3]
    if hero_blobs:
        gap = 14
        cols = len(hero_blobs)
        tile_w = (content_w - gap * (cols - 1)) // cols
        tile_h = 300 if cols == 1 else (240 if cols == 2 else 200)
        drawn_any = False
        for idx_b, blob in enumerate(hero_blobs):
            try:
                with Image.open(io.BytesIO(blob)) as src:
                    rgb = src.convert("RGB")
                    src_r = rgb.width / max(1, rgb.height)
                    dst_r = tile_w / max(1, tile_h)
                    if src_r > dst_r:
                        nw = int(round(rgb.height * dst_r))
                        left = max(0, (rgb.width - nw) // 2)
                        rgb = rgb.crop((left, 0, left + nw, rgb.height))
                    else:
                        nh = int(round(rgb.width / dst_r))
                        top = max(0, (rgb.height - nh) // 2)
                        rgb = rgb.crop((0, top, rgb.width, top + nh))
                    tile = rgb.resize((tile_w, tile_h), Image.Resampling.LANCZOS)
                    tx = cx0 + idx_b * (tile_w + gap)
                    img.paste(tile, (tx, y))
                    draw.rectangle((tx, y, tx + tile_w, y + tile_h), outline=border_col, width=2)
                    drawn_any = True
            except Exception:
                continue
        if drawn_any:
            y += tile_h + 32

    # Содержание дайджеста (нумерованный список статей)
    bottom_limit = h - pad_y - 68
    shown = 0
    for idx_a, art in enumerate(digest.articles, start=1):
        if y + 76 > bottom_limit:
            break
        num_label = f"{idx_a:02d}"
        draw.text((cx0, y + 2), num_label, fill=accent, font=font_item_title)
        item_x = cx0 + 56
        item_w = content_w - 56
        lines = _wrap_text_lines(draw, art.title or art.domain or art.url, font_item_title, item_w, max_lines=2)
        for ln in lines:
            if y + 38 > bottom_limit:
                break
            draw.text((item_x, y), ln, fill=ink_body, font=font_item_title)
            y += 40
        sub_meta = "  ·  ".join(p for p in (art.site_name or art.domain, f"~{art.reading_minutes} min") if p)
        if y + 30 <= bottom_limit:
            draw.text((item_x, y), sub_meta[:58], fill=ink_muted, font=font_item_meta)
            y += 38
        shown += 1
        if idx_a < len(digest.articles) and y + 18 <= bottom_limit:
            draw.line((item_x, y - 6, cx1, y - 6), fill=(236, 232, 224), width=1)
            y += 10

    remaining = len(digest.articles) - shown
    if remaining > 0 and y + 34 <= h - pad_y - 24:
        draw.text((cx0 + 56, y), f"+ {remaining} more…", fill=ink_muted, font=font_meta)

    # Мягкое затухание внизу карточки
    fade_h = 80
    fade_top = h - pad_y - fade_h - 10
    if fade_top > pad_y + bar_h:
        overlay = Image.new("RGBA", (w, h), (0, 0, 0, 0))
        ov_draw = ImageDraw.Draw(overlay)
        for dy in range(fade_h):
            alpha = int(round(220 * (dy / max(1, fade_h - 1)) ** 1.4))
            ov_draw.line((pad_x + 3, fade_top + dy, w - pad_x - 3, fade_top + dy), fill=(255, 255, 255, alpha))
        img = Image.alpha_composite(img.convert("RGBA"), overlay).convert("RGB")

    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=88, optimize=True)
    return buf.getvalue(), "image/jpeg"


# ---------------------------------------------------------------------------
# Сборка валидного FB2 2.1
# ---------------------------------------------------------------------------


def _populate_runs_into_fb2_p(
    p_el: ET.Element,
    runs: list[tuple[str, str, str]],
    *,
    footnotes_for_links: bool,
    footnotes: dict[str, tuple[str, list[str]]],
    note_counter: list[int],
) -> None:
    xlink_href = "{http://www.w3.org/1999/xlink}href"
    for kind, txt, href in runs:
        clean = _XML_INVALID_CHARS_RE.sub("", txt)
        if not clean:
            continue
        if kind == "em":
            el = ET.SubElement(p_el, _fb2_tag("emphasis"))
            el.text = clean
        elif kind == "strong":
            el = ET.SubElement(p_el, _fb2_tag("strong"))
            el.text = clean
        elif kind == "code":
            el = ET.SubElement(p_el, _fb2_tag("code"))
            el.text = clean
        elif kind == "link":
            _append_text_to_fb2_el(p_el, clean)
            if footnotes_for_links and href:
                note_counter[0] += 1
                nid = f"link_{note_counter[0]}"
                footnotes[nid] = (f"[{note_counter[0]}]", [href])
                a_el = ET.SubElement(p_el, _fb2_tag("a"), {xlink_href: f"#{nid}", "type": "note"})
                a_el.text = f"[{note_counter[0]}]"
        else:
            _append_text_to_fb2_el(p_el, clean)


def build_web_article_fb2(
    article: WebArticle,
    *,
    include_images: bool = True,
    footnotes_for_links: bool = False,
    cover_bytes: bytes = b"",
    cover_mime: str = "image/jpeg",
) -> bytes:
    """Собирает валидный FictionBook 2.1 (.fb2) из очищенной WebArticle."""
    first, mid, last = split_author_name(article.author or article.site_name or article.domain)
    if not any((first, mid, last)):
        last = article.domain or "Web"

    ann_lines = []
    if article.description:
        ann_lines.append(article.description)
    src_meta = [f"Источник: {article.canonical_url or article.url}"]
    if article.published_at:
        src_meta.append(f"Дата публикации: {article.published_at}")
    if article.fetched_at:
        src_meta.append(f"Сохранено: {article.fetched_at}")
    ann_lines.append(" • ".join(src_meta))

    fb2, body = _build_fb2_shell(
        title=article.title or article.domain or "Article",
        authors=[(first, mid, last)],
        genres=["nonf_publicism"],
        lang=_normalize_lang(article.lang or "ru"),
        annotation="\n".join(ann_lines),
        series=article.series,
        publisher=article.site_name or article.domain,
        program_used="FBC GUI Web Article Importer",
    )

    xlink_ns = "http://www.w3.org/1999/xlink"
    ET.register_namespace("", "http://www.gribuser.ru/xml/fictionbook/2.0")
    ET.register_namespace("l", xlink_ns)
    xlink_href = f"{{{xlink_ns}}}href"

    # Записываем <src-url> в <document-info> и <coverpage> в <title-info>
    desc = fb2.find(_fb2_tag("description"))
    ti = desc.find(_fb2_tag("title-info")) if desc is not None else None
    doc_info = desc.find(_fb2_tag("document-info")) if desc is not None else None
    if doc_info is not None and (article.canonical_url or article.url):
        ET.SubElement(doc_info, _fb2_tag("src-url")).text = _XML_INVALID_CHARS_RE.sub(
            "", article.canonical_url or article.url
        )

    binaries: dict[str, tuple[str, bytes]] = {}
    if cover_bytes:
        cov_ext = "png" if cover_mime == "image/png" else "jpg"
        cov_id = f"cover.{cov_ext}"
        binaries[cov_id] = (cover_mime or "image/jpeg", cover_bytes)
        if ti is not None:
            cp = ET.SubElement(ti, _fb2_tag("coverpage"))
            ET.SubElement(cp, _fb2_tag("image"), {xlink_href: f"#{cov_id}"})

    # Титул тела книги
    body_title = ET.SubElement(body, _fb2_tag("title"))
    ET.SubElement(body_title, _fb2_tag("p")).text = _XML_INVALID_CHARS_RE.sub("", article.title or "")

    footnotes: dict[str, tuple[str, list[str]]] = {}
    note_counter = [0]

    # Вся одиночная статья — одна <section> без принудительных разрывов страниц на подзаголовках.
    # Внутренние подзаголовки статьи оформляются как <subtitle> (а не новые главы <section>).
    current_sec = ET.SubElement(body, _fb2_tag("section"))
    _append_article_blocks_to_section(
        current_sec,
        article,
        include_images=include_images,
        footnotes_for_links=footnotes_for_links,
        footnotes=footnotes,
        note_counter=note_counter,
        binaries=binaries,
        xlink_href=xlink_href,
    )

    _append_notes_and_binaries(fb2, footnotes, binaries)

    xml_body = ET.tostring(fb2, encoding="utf-8", xml_declaration=True)
    return xml_body


def _append_article_blocks_to_section(
    section_el: ET.Element,
    article: WebArticle,
    *,
    include_images: bool,
    footnotes_for_links: bool,
    footnotes: dict[str, tuple[str, list[str]]],
    note_counter: list[int],
    binaries: dict[str, tuple[str, bytes]],
    xlink_href: str,
    bin_prefix: str = "",
) -> None:
    """Заполняет FB2 <section> блоками статьи (подзаголовки → <subtitle>, картинки с уникальным bin_prefix)."""
    sec_has_content = False
    for blk in article.blocks:
        if blk.kind == "heading":
            clean_h = _XML_INVALID_CHARS_RE.sub("", blk.text).strip()
            if not clean_h:
                continue
            if sec_has_content:
                ET.SubElement(section_el, _fb2_tag("empty-line"))
            sub = ET.SubElement(section_el, _fb2_tag("subtitle"))
            sub.text = clean_h
            sec_has_content = True
        elif blk.kind == "paragraph":
            p_el = ET.SubElement(section_el, _fb2_tag("p"))
            if blk.runs:
                _populate_runs_into_fb2_p(
                    p_el,
                    blk.runs,
                    footnotes_for_links=footnotes_for_links,
                    footnotes=footnotes,
                    note_counter=note_counter,
                )
            else:
                p_el.text = _XML_INVALID_CHARS_RE.sub("", blk.text)
            sec_has_content = True
        elif blk.kind == "quote":
            cite_el = ET.SubElement(section_el, _fb2_tag("cite"))
            p_el = ET.SubElement(cite_el, _fb2_tag("p"))
            if blk.runs:
                _populate_runs_into_fb2_p(
                    p_el,
                    blk.runs,
                    footnotes_for_links=footnotes_for_links,
                    footnotes=footnotes,
                    note_counter=note_counter,
                )
            else:
                p_el.text = _XML_INVALID_CHARS_RE.sub("", blk.text)
            sec_has_content = True
        elif blk.kind == "code":
            for ln in blk.text.splitlines():
                p_el = ET.SubElement(section_el, _fb2_tag("p"))
                code_el = ET.SubElement(p_el, _fb2_tag("code"))
                code_el.text = _XML_INVALID_CHARS_RE.sub("", ln or " ")
            sec_has_content = True
        elif blk.kind == "list":
            for idx, item_txt in enumerate(blk.items, start=1):
                prefix = f"{idx}. " if blk.ordered else "• "
                p_el = ET.SubElement(section_el, _fb2_tag("p"))
                p_el.text = _XML_INVALID_CHARS_RE.sub("", prefix + item_txt)
            sec_has_content = True
        elif blk.kind == "table":
            for row_txt in blk.items:
                p_el = ET.SubElement(section_el, _fb2_tag("p"))
                p_el.text = _XML_INVALID_CHARS_RE.sub("", row_txt)
            sec_has_content = True
        elif blk.kind == "hr":
            ET.SubElement(section_el, _fb2_tag("empty-line"))
            sec_has_content = True
        elif blk.kind == "image" and include_images:
            img_obj = article.images.get(blk.image_url)
            if img_obj is not None and img_obj.raw_bytes and img_obj.bin_id:
                unique_id = f"{bin_prefix}{img_obj.bin_id}"
                binaries[unique_id] = (img_obj.mime_type, img_obj.raw_bytes)
                ET.SubElement(section_el, _fb2_tag("image"), {xlink_href: f"#{unique_id}"})
                if blk.image_caption:
                    cap_p = ET.SubElement(section_el, _fb2_tag("p"))
                    em = ET.SubElement(cap_p, _fb2_tag("emphasis"))
                    em.text = _XML_INVALID_CHARS_RE.sub("", blk.image_caption)
                sec_has_content = True

    if not sec_has_content:
        ET.SubElement(section_el, _fb2_tag("p")).text = _XML_INVALID_CHARS_RE.sub(
            "", article.description or article.title or article.url
        )


def build_web_digest_fb2(
    digest: WebDigest,
    *,
    include_images: bool = True,
    footnotes_for_links: bool = False,
    cover_bytes: bytes = b"",
    cover_mime: str = "image/jpeg",
) -> bytes:
    """Собирает валидный FictionBook 2.1 (.fb2) дайджест/омнибус из нескольких статей.

    Каждая статья оформляется отдельной главой <section> с собственным <title>,
    а внутренние подзаголовки внутри статей остаются <subtitle> без ложных разрывов страниц.
    """
    if not digest.articles:
        raise WebArticleError("Список статей дайджеста пуст")

    first, mid, last = split_author_name(digest.author or "FBC Digest")
    if not any((first, mid, last)):
        last = "Digest"

    # Определяем преобладающий язык дайджеста
    lang_counts: dict[str, int] = {}
    for a in digest.articles:
        lc = _normalize_lang(a.lang or "ru")
        lang_counts[lc] = lang_counts.get(lc, 0) + 1
    digest_lang = _normalize_lang(digest.lang) if digest.lang else max(lang_counts, key=lang_counts.get)

    # Аннотация содержит оглавление выпуска
    ann_lines = [
        f"{i}. {a.title or a.domain} ({a.site_name or a.domain}, ~{a.reading_minutes} min)"
        for i, a in enumerate(digest.articles, start=1)
    ]
    if digest.created_at:
        ann_lines.append(f"Собрано: {digest.created_at}")

    publisher = ", ".join(digest.domains[:3]) or "Web Digest"
    fb2, body = _build_fb2_shell(
        title=digest.title or "Web Digest",
        authors=[(first, mid, last)],
        genres=["nonf_publicism"],
        lang=digest_lang,
        annotation="\n".join(ann_lines),
        series=digest.series,
        publisher=publisher,
        program_used="FBC GUI Web Digest Builder",
    )

    xlink_ns = "http://www.w3.org/1999/xlink"
    ET.register_namespace("", "http://www.gribuser.ru/xml/fictionbook/2.0")
    ET.register_namespace("l", xlink_ns)
    xlink_href = f"{{{xlink_ns}}}href"

    desc = fb2.find(_fb2_tag("description"))
    ti = desc.find(_fb2_tag("title-info")) if desc is not None else None
    doc_info = desc.find(_fb2_tag("document-info")) if desc is not None else None
    if doc_info is not None:
        for art in digest.articles:
            src = art.canonical_url or art.url
            if src:
                ET.SubElement(doc_info, _fb2_tag("src-url")).text = _XML_INVALID_CHARS_RE.sub("", src)

    binaries: dict[str, tuple[str, bytes]] = {}
    if cover_bytes:
        cov_ext = "png" if cover_mime == "image/png" else "jpg"
        cov_id = f"cover.{cov_ext}"
        binaries[cov_id] = (cover_mime or "image/jpeg", cover_bytes)
        if ti is not None:
            cp = ET.SubElement(ti, _fb2_tag("coverpage"))
            ET.SubElement(cp, _fb2_tag("image"), {xlink_href: f"#{cov_id}"})

    body_title = ET.SubElement(body, _fb2_tag("title"))
    ET.SubElement(body_title, _fb2_tag("p")).text = _XML_INVALID_CHARS_RE.sub("", digest.title or "Web Digest")

    footnotes: dict[str, tuple[str, list[str]]] = {}
    note_counter = [0]

    for art_idx, art in enumerate(digest.articles, start=1):
        sec = ET.SubElement(body, _fb2_tag("section"))
        sec_title = ET.SubElement(sec, _fb2_tag("title"))
        ET.SubElement(sec_title, _fb2_tag("p")).text = _XML_INVALID_CHARS_RE.sub(
            "", art.title or art.domain or f"Article {art_idx}"
        )

        # Компактная строка метаданных статьи в начале главы
        meta_bits = [art.site_name or art.domain]
        if art.author and art.author.lower() != (art.site_name or "").lower():
            meta_bits.append(art.author)
        if art.published_at:
            meta_bits.append(art.published_at)
        meta_bits.append(f"~{art.reading_minutes} min")
        meta_str = " · ".join(b for b in meta_bits if b)
        if meta_str:
            mp = ET.SubElement(sec, _fb2_tag("p"))
            em = ET.SubElement(mp, _fb2_tag("emphasis"))
            em.text = _XML_INVALID_CHARS_RE.sub("", meta_str)
            ET.SubElement(sec, _fb2_tag("empty-line"))

        _append_article_blocks_to_section(
            sec,
            art,
            include_images=include_images,
            footnotes_for_links=footnotes_for_links,
            footnotes=footnotes,
            note_counter=note_counter,
            binaries=binaries,
            xlink_href=xlink_href,
            bin_prefix=f"a{art_idx:02d}_",
        )

    _append_notes_and_binaries(fb2, footnotes, binaries)
    return ET.tostring(fb2, encoding="utf-8", xml_declaration=True)


# ---------------------------------------------------------------------------
# Библиотека URL: автосоздание источника + сохранение статей и индекса
# ---------------------------------------------------------------------------


def get_web_articles_dir(base_dir: str) -> str:
    """Возвращает путь к папке хранения статей Библиотеки URL."""
    return os.path.join(os.path.abspath(base_dir), WEB_ARTICLES_SUBDIR)


def ensure_web_articles_library_source(
    app_settings: dict,
    base_dir: str,
    *,
    library_name: str = "Статьи из веба",
) -> tuple[str, bool]:
    """Создаёт (если ещё нет) отдельную локальную Библиотеку URL в app_settings['online_libraries'].

    Возвращает ``(articles_dir, created_new_source)``.
    """
    articles_dir = get_web_articles_dir(base_dir)
    os.makedirs(articles_dir, exist_ok=True)

    raw_sources = app_settings.get("online_libraries")
    if not isinstance(raw_sources, list):
        raw_sources = []
        app_settings["online_libraries"] = raw_sources

    for entry in raw_sources:
        if isinstance(entry, dict) and str(entry.get("source_id") or "").strip().lower() == WEB_ARTICLES_SOURCE_ID:
            if not str(entry.get("custom_dir") or "").strip():
                entry["custom_dir"] = articles_dir
            return str(entry["custom_dir"]), False

    cfg = LibrarySourceConfig(
        source_id=WEB_ARTICLES_SOURCE_ID,
        provider_type=PROVIDER_LOCAL_FOLDER,
        name=library_name,
        enabled=True,
        custom_dir=articles_dir,
        filename_mode=FILENAME_MODE_ORIGINAL,
        include_media_types=(MEDIA_TYPE_TEXT,),
    )
    raw_sources.append(cfg.to_dict())
    return articles_dir, True


def save_web_article_to_library(
    article: WebArticle,
    fb2_bytes: bytes,
    library_dir: str,
) -> str:
    """Сохраняет .fb2 в папку Библиотеки URL и обновляет articles_index.json метаданными источника."""
    os.makedirs(library_dir, exist_ok=True)
    raw_name = re.sub(r'[\\/:*?"<>|\x00-\x1f]+', " ", str(article.title or article.domain or "article"))
    raw_name = re.sub(r"\s+", " ", raw_name).strip(" ._-\t\n\r")[:90].rstrip(" ._-\t")
    if not raw_name or raw_name.upper() in WIN_RESERVED_NAMES:
        raw_name = "article"
    base_stem = raw_name
    candidate = os.path.join(library_dir, f"{base_stem}.fb2")
    idx = 2
    while os.path.exists(candidate):
        candidate = os.path.join(library_dir, f"{base_stem} ({idx}).fb2")
        idx += 1

    tmp_fb2 = candidate + ".tmp"
    with open(tmp_fb2, "wb") as fh:
        fh.write(fb2_bytes)
    os.replace(tmp_fb2, candidate)

    # Обновляем индекс источников articles_index.json
    index_path = os.path.join(library_dir, WEB_ARTICLES_INDEX_FILE)
    index_data: list[dict[str, Any]] = []
    if os.path.isfile(index_path):
        try:
            with open(index_path, encoding="utf-8") as fh:
                parsed = json.load(fh)
            if isinstance(parsed, list):
                index_data = parsed
        except Exception:
            index_data = []

    index_data.append({
        "filename": os.path.basename(candidate),
        "url": article.url,
        "canonical_url": article.canonical_url or article.url,
        "domain": article.domain,
        "site_name": article.site_name,
        "title": article.title,
        "author": article.author,
        "series": article.series,
        "published_at": article.published_at,
        "fetched_at": article.fetched_at,
        "saved_ts": round(time.time(), 3),
        "word_count": article.word_count,
        "reading_minutes": article.reading_minutes,
        "images_count": len(article.images),
    })

    tmp_idx = index_path + ".tmp"
    with open(tmp_idx, "w", encoding="utf-8") as fh:
        json.dump(index_data, fh, ensure_ascii=False, indent=2)
    os.replace(tmp_idx, index_path)
    return candidate


def save_web_digest_to_library(
    digest: WebDigest,
    fb2_bytes: bytes,
    library_dir: str,
) -> str:
    """Сохраняет дайджест .fb2 в Библиотеку URL и записывает его состав в articles_index.json."""
    os.makedirs(library_dir, exist_ok=True)
    raw_name = re.sub(r'[\\/:*?"<>|\x00-\x1f]+', " ", str(digest.title or "web_digest"))
    raw_name = re.sub(r"\s+", " ", raw_name).strip(" ._-\t\n\r")[:90].rstrip(" ._-\t")
    if not raw_name or raw_name.upper() in WIN_RESERVED_NAMES:
        raw_name = "web_digest"
    base_stem = raw_name
    candidate = os.path.join(library_dir, f"{base_stem}.fb2")
    idx = 2
    while os.path.exists(candidate):
        candidate = os.path.join(library_dir, f"{base_stem} ({idx}).fb2")
        idx += 1

    tmp_fb2 = candidate + ".tmp"
    with open(tmp_fb2, "wb") as fh:
        fh.write(fb2_bytes)
    os.replace(tmp_fb2, candidate)

    index_path = os.path.join(library_dir, WEB_ARTICLES_INDEX_FILE)
    index_data: list[dict[str, Any]] = []
    if os.path.isfile(index_path):
        try:
            with open(index_path, encoding="utf-8") as fh:
                parsed = json.load(fh)
            if isinstance(parsed, list):
                index_data = parsed
        except Exception:
            index_data = []

    index_data.append({
        "kind": "digest",
        "filename": os.path.basename(candidate),
        "title": digest.title,
        "author": digest.author,
        "series": digest.series,
        "created_at": digest.created_at,
        "saved_ts": round(time.time(), 3),
        "articles_count": len(digest.articles),
        "word_count": digest.total_words,
        "reading_minutes": digest.total_reading_minutes,
        "images_count": digest.total_images,
        "articles": [
            {
                "url": a.url,
                "canonical_url": a.canonical_url or a.url,
                "domain": a.domain,
                "title": a.title,
                "author": a.author,
                "word_count": a.word_count,
            }
            for a in digest.articles
        ],
    })

    tmp_idx = index_path + ".tmp"
    with open(tmp_idx, "w", encoding="utf-8") as fh:
        json.dump(index_data, fh, ensure_ascii=False, indent=2)
    os.replace(tmp_idx, index_path)
    return candidate


# ---------------------------------------------------------------------------
# Извлечение URL из .webloc (macOS) и .url (Windows) при перетаскивании
# ---------------------------------------------------------------------------


def extract_url_from_drop_file(filepath: str) -> str:
    """Извлекает http(s) URL из ярлыка .webloc (macOS) или .url (Windows)."""
    if not filepath or not os.path.isfile(filepath):
        return ""
    low = filepath.lower()
    try:
        if low.endswith(".webloc"):
            with open(filepath, "rb") as fh:
                data = plistlib.load(fh)
            if isinstance(data, dict):
                cand = str(data.get("URL") or "").strip()
                if is_safe_http_url(cand, allow_relative=False, require_https=False):
                    return cand
        elif low.endswith(".url"):
            cp = configparser.ConfigParser(interpolation=None)
            with open(filepath, encoding="utf-8", errors="replace") as fh:
                cp.read_file(fh)
            for sec in cp.sections():
                if sec.lower() == "internetshortcut":
                    cand = cp.get(sec, "url", fallback="").strip()
                    if is_safe_http_url(cand, allow_relative=False, require_https=False):
                        return cand
    except Exception:
        return ""
    return ""
