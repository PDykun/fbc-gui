"""OPDS 1.2 (Atom XML) и OPDS 2.0 (JSON) провайдер сетевых библиотек."""

from __future__ import annotations

import json
import os
import re
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable, Sequence
from typing import Any

from core.logger import get_logger, redact_url_credentials
from core.metadata_lookup import (
    _basic_auth_header,
    _resolve_opds_url,
    _safe_parse_xml,
    _same_origin,
    _xml_local_name,
    clean_annotation_text,
    map_external_genres_to_fb2,
    normalize_lang_code,
)
from core.online_libraries.base import (
    AuthRequiredError,
    DrmRestrictedError,
    OnlineLibraryError,
    OnlineLibraryProvider,
    register_provider,
)
from core.online_libraries.credentials import OnlineLibraryCredentials
from core.online_libraries.models import (
    AUTH_BASIC,
    AUTH_BEARER,
    MEDIA_TYPE_AUDIO,
    MEDIA_TYPE_COMIC,
    MEDIA_TYPE_TEXT,
    PROVIDER_OPDS,
    LibrarySourceConfig,
    RemoteBook,
    SyncResult,
)
from core.online_libraries.storage import (
    extract_filename_from_content_disposition,
    extract_filename_from_url,
)
from core.updater import _build_ssl_context, is_safe_http_url, safe_urlopen
from core.version import __version__ as _APP_VERSION

logger = get_logger("online_libraries.opds")

OPDS_USER_AGENT = f"FBC-GUI/{_APP_VERSION} (OPDS Library Client)"
DEFAULT_OPDS_TIMEOUT_SEC = 15.0
DEFAULT_OPDS_DOWNLOAD_TIMEOUT_SEC = 60.0
MAX_OPDS_FEED_BYTES = 8 * 1024 * 1024
MAX_OPDS_DOWNLOAD_BYTES = 250 * 1024 * 1024
DEFAULT_MAX_OPDS_PAGES = 100
_DOWNLOAD_CHUNK_SIZE = 65536

_OPDS_ACCEPT_HEADER = (
    "application/opds+json, application/atom+xml;profile=opds-catalog, "
    "application/atom+xml, application/xml, application/json, text/xml, */*;q=0.5"
)

_MIME_TO_FORMAT = {
    "application/fb2+xml": "fb2",
    "text/fb2+xml": "fb2",
    "application/x-fictionbook+xml": "fb2",
    "application/fictionbook+xml": "fb2",
    "application/fb2+zip": "fb2.zip",
    "application/x-fb2+zip": "fb2.zip",
    "application/fb3+zip": "fb3",
    "application/x-fb3+zip": "fb3",
    "application/vnd.fictionbook3+zip": "fb3",
    "application/epub+zip": "epub",
    "application/pdf": "pdf",
    "application/x-mobipocket-ebook": "mobi",
    "application/vnd.amazon.ebook": "mobi",
    "application/x-mobi8-ebook": "azw3",
    "application/rtf": "rtf",
    "text/rtf": "rtf",
    "text/plain": "txt",
    "image/vnd.djvu": "djvu",
    "application/vnd.comicbook+zip": "cbz",
    "application/x-cbz": "cbz",
    "application/vnd.comicbook-rar": "cbr",
    "application/x-cbr": "cbr",
    "audio/mpeg": "mp3",
    "audio/mp4": "m4b",
    "audio/x-m4b": "m4b",
    "audio/ogg": "ogg",
    "application/audiobook+zip": "audiobook",
    "application/lpf+zip": "audiobook",
}

_AUDIO_FORMATS = frozenset({"mp3", "m4b", "m4a", "ogg", "opus", "flac", "aac", "audiobook"})
_COMIC_FORMATS = frozenset({"cbz", "cbr", "cb7", "cbt", "divina"})
_DRM_MIME_MARKERS = ("adobe.adept", "readium.lcp", "application/vnd.adobe", "drm")
_YEAR_RE = re.compile(r"\b((?:1[5-9]|20)\d{2})\b")
_URI_TEMPLATE_PARAM_RE = re.compile(r"\{\?([A-Za-z0-9_,]+)\}")
_OPENSEARCH_OPTIONAL_RE = re.compile(r"\{[A-Za-z0-9_:]+\?\}")
_OPENSEARCH_PARAM_RE = re.compile(r"\{[A-Za-z0-9_:]+\}")


def _clean_mime(mime: str) -> str:
    return str(mime or "").split(";", 1)[0].strip().lower()


def _infer_format_from_url(url: str) -> str:
    path = urllib.parse.unquote(urllib.parse.urlsplit(str(url or "")).path).lower()
    if path.endswith(".fb2.zip"):
        return "fb2.zip"
    if path.endswith(".fb3.zip"):
        return "fb3"
    for ext in ("fb2", "fb3", "epub", "pdf", "mobi", "azw3", "rtf", "txt", "djvu", "cbz", "cbr", "mp3", "m4b", "ogg"):
        if path.endswith(f".{ext}"):
            return ext
    return ""


def _detect_format(mime: str, href: str) -> str:
    clean = _clean_mime(mime)
    if clean in _MIME_TO_FORMAT:
        return _MIME_TO_FORMAT[clean]
    inferred = _infer_format_from_url(href)
    if inferred:
        return inferred
    if clean == "application/zip":
        return "zip"
    return ""


def _is_drm_mime(mime: str) -> bool:
    low = str(mime or "").lower()
    return any(marker in low for marker in _DRM_MIME_MARKERS)


def _infer_media_type(formats: Sequence[str], type_hint: str = "") -> str:
    hint = str(type_hint or "").lower()
    if "audiobook" in hint or "audio" in hint:
        return MEDIA_TYPE_AUDIO
    if "comic" in hint or "divina" in hint or "manga" in hint:
        return MEDIA_TYPE_COMIC
    norm_fmts = {str(f or "").strip().lower().lstrip(".") for f in (formats or ()) if f}
    if norm_fmts and norm_fmts.issubset(_AUDIO_FORMATS):
        return MEDIA_TYPE_AUDIO
    if norm_fmts and norm_fmts.issubset(_COMIC_FORMATS):
        return MEDIA_TYPE_COMIC
    return MEDIA_TYPE_TEXT


def _is_acquisition_rel(rel: str) -> bool:
    low = str(rel or "").strip().lower()
    if not low:
        return False
    if "opds-spec.org/acquisition/sample" in low or "opds-spec.org/acquisition/buy" in low:
        return False
    return (
        "opds-spec.org/acquisition" in low
        or low == "acquisition"
        or low.startswith("acquisition/")
    )


def _normalize_rels(raw_rel: Any) -> list[str]:
    if isinstance(raw_rel, str):
        return [r.strip().lower() for r in raw_rel.split() if r.strip()]
    if isinstance(raw_rel, list):
        return [str(r or "").strip().lower() for r in raw_rel if str(r or "").strip()]
    return []


def _extract_localized_str(val: Any) -> str:
    if isinstance(val, str):
        return val.strip()
    if isinstance(val, dict):
        for lang_key in ("ru", "en"):
            if val.get(lang_key):
                return str(val[lang_key]).strip()
        for v in val.values():
            if v:
                return str(v).strip()
    return ""


def _extract_opds2_people(raw_people: Any) -> list[str]:
    if not raw_people:
        return []
    items = raw_people if isinstance(raw_people, list) else [raw_people]
    names: list[str] = []
    for item in items:
        if isinstance(item, str):
            name = item.strip()
        elif isinstance(item, dict):
            name = _extract_localized_str(item.get("name"))
        else:
            name = ""
        if name and name not in names:
            names.append(name)
    return names


@register_provider
class OpdsLibraryProvider(OnlineLibraryProvider):
    """Провайдер сетевой библиотеки на базе OPDS 1.2 (Atom XML) и OPDS 2.0 (JSON)."""

    provider_type = PROVIDER_OPDS

    def __init__(
        self,
        source: LibrarySourceConfig,
        credentials: OnlineLibraryCredentials | None = None,
        *,
        timeout: float = DEFAULT_OPDS_TIMEOUT_SEC,
        download_timeout: float = DEFAULT_OPDS_DOWNLOAD_TIMEOUT_SEC,
        max_pages: int = DEFAULT_MAX_OPDS_PAGES,
        max_download_bytes: int = MAX_OPDS_DOWNLOAD_BYTES,
    ) -> None:
        super().__init__(source=source, credentials=credentials)
        self.timeout = max(2.0, float(timeout))
        self.download_timeout = max(5.0, float(download_timeout))
        self.max_pages = max(1, int(max_pages))
        self.max_download_bytes = max(1024, int(max_download_bytes))
        self._search_template: str | None = None
        self._warned_insecure_http_auth = False

    def _allow_private_for(self, url: str) -> bool:
        """Разрешает приватные/LAN IP только если включено в источнике и URL того же origin."""
        if not self.source.allow_private_ips:
            return False
        return _same_origin(url, self.source.url)

    def _auth_headers_for(self, url: str) -> dict[str, str]:
        """Возвращает заголовки авторизации строго для same-origin URL источника."""
        if not _same_origin(url, self.source.url):
            return {}
        auth_type = self.source.auth_type
        hdrs: dict[str, str] = {}
        if auth_type == AUTH_BASIC:
            secret = self.credentials.load_secret(self.source.source_id, kind="secret")
            hdrs = _basic_auth_header(self.source.username, secret)
        elif auth_type == AUTH_BEARER:
            token = (
                self.credentials.load_secret(self.source.source_id, kind="token")
                or self.credentials.load_secret(self.source.source_id, kind="secret")
            )
            if token:
                hdrs = {"Authorization": f"Bearer {token.strip()}"}
        if hdrs and str(url or "").lower().startswith("http://") and not self._warned_insecure_http_auth:
            self._warned_insecure_http_auth = True
            logger.warning(
                "OPDS-авторизация передаётся по HTTP (%s); по возможности используйте HTTPS",
                urllib.parse.urlsplit(str(url)).hostname or redact_url_credentials(str(url)),
            )
        return hdrs

    def _build_headers(self, url: str, accept: str = _OPDS_ACCEPT_HEADER) -> dict[str, str]:
        hdrs = {
            "User-Agent": OPDS_USER_AGENT,
            "Accept": accept,
        }
        hdrs.update(self._auth_headers_for(url))
        return hdrs

    def _validate_root_url(self) -> str:
        url = str(self.source.url or "").strip()
        if not is_safe_http_url(url, allow_relative=False, require_https=False):
            raise OnlineLibraryError(f"Некорректный URL OPDS-каталога: {redact_url_credentials(url)!r}")
        return url

    def _fetch_bytes(
        self,
        url: str,
        *,
        accept: str = _OPDS_ACCEPT_HEADER,
        max_bytes: int = MAX_OPDS_FEED_BYTES,
        timeout: float | None = None,
    ) -> tuple[bytes, str]:
        if not is_safe_http_url(url, allow_relative=False, require_https=False):
            raise OnlineLibraryError(f"Небезопасный URL OPDS: {redact_url_credentials(url)!r}")
        req = urllib.request.Request(url, headers=self._build_headers(url, accept=accept))
        parsed = urllib.parse.urlsplit(url)
        ctx = _build_ssl_context() if parsed.scheme.lower() == "https" else None
        try:
            with safe_urlopen(
                req,
                timeout=timeout or self.timeout,
                context=ctx,
                require_https=False,
                allow_private_ips=self._allow_private_for(url),
            ) as resp:
                ctype = str(resp.headers.get("Content-Type") or "").lower()
                raw = resp.read(max_bytes + 1)
        except urllib.error.HTTPError as exc:
            if exc.code in (401, 403):
                raise AuthRequiredError(f"OPDS требует авторизацию (HTTP {exc.code})") from exc
            raise OnlineLibraryError(f"Ошибка HTTP {exc.code} при обращении к OPDS") from exc
        except (ValueError, urllib.error.URLError, OSError) as exc:
            raise OnlineLibraryError(f"Ошибка подключения к OPDS: {redact_url_credentials(str(exc))}") from exc

        if len(raw) > max_bytes:
            raise OnlineLibraryError(f"Ответ OPDS превышает лимит размера ({max_bytes} байт)")
        return raw, ctype

    def _is_json_feed(self, raw: bytes, content_type: str) -> bool:
        if "json" in (content_type or "").lower():
            return True
        stripped = raw.lstrip()
        return stripped.startswith(b"{")

    def _parse_feed_payload(
        self,
        raw: bytes,
        content_type: str,
        base_url: str,
    ) -> dict[str, Any]:
        if self._is_json_feed(raw, content_type):
            return self._parse_opds2_json(raw, base_url)
        return self._parse_opds1_xml(raw, base_url)

    def _parse_opds1_xml(self, raw: bytes, base_url: str) -> dict[str, Any]:
        try:
            root = _safe_parse_xml(raw, max_bytes=MAX_OPDS_FEED_BYTES)
        except Exception as exc:
            raise OnlineLibraryError(f"Некорректный XML OPDS-фида: {exc}") from exc

        title = ""
        next_url = ""
        search_links: list[tuple[str, str]] = []
        books: list[RemoteBook] = []

        for child in root:
            lname = _xml_local_name(child.tag)
            if lname == "title" and not title:
                title = "".join(child.itertext()).strip()
            elif lname == "link":
                rels = _normalize_rels(child.attrib.get("rel"))
                href = _resolve_opds_url(child.attrib.get("href"), base_url)
                ltype = str(child.attrib.get("type") or "").strip().lower()
                if not href:
                    continue
                if "next" in rels and not next_url:
                    next_url = href
                elif "search" in rels:
                    search_links.append((ltype, href))
            elif lname == "entry":
                book = self._parse_opds1_entry(child, base_url)
                if book is not None:
                    books.append(book)

        return {
            "format": "opds1",
            "title": title,
            "books": books,
            "next_url": next_url,
            "search_links": search_links,
        }

    def _parse_opds1_entry(self, entry, base_url: str) -> RemoteBook | None:
        title = ""
        entry_id = ""
        authors: list[str] = []
        series = ""
        series_index = ""
        raw_genres: list[str] = []
        lang = ""
        annotation = ""
        year = ""
        full_cover = ""
        thumb_cover = ""
        download_urls: dict[str, str] = {}
        available_formats: list[str] = []
        size_bytes = 0
        has_drm_link = False
        book_url = ""
        book_url_is_html = False

        for child in entry:
            lname = _xml_local_name(child.tag)
            txt = "".join(child.itertext()).strip()
            if lname == "title" and not title:
                title = txt
            elif lname == "id" and not entry_id:
                entry_id = txt
            elif lname == "author":
                for sub in child:
                    if _xml_local_name(sub.tag) == "name":
                        name = "".join(sub.itertext()).strip()
                        if name and name not in authors:
                            authors.append(name)
            elif lname == "category":
                label = str(child.attrib.get("label") or child.attrib.get("term") or "").strip()
                if label:
                    raw_genres.append(label)
            elif lname == "language" and not lang:
                lang = normalize_lang_code(txt)
            elif lname in ("issued", "date", "published") and not year:
                m_yr = _YEAR_RE.search(txt)
                if m_yr:
                    year = m_yr.group(1)
            elif lname in ("content", "summary"):
                cleaned = clean_annotation_text(txt)
                if cleaned and (not annotation or lname == "content"):
                    annotation = cleaned
            elif lname == "meta":
                m_name = str(child.attrib.get("name") or child.attrib.get("property") or "").strip().lower()
                m_val = str(child.attrib.get("content") or txt or "").strip()
                if m_name in ("calibre:series", "belongs-to-collection", "series") and m_val and not series:
                    series = m_val
                elif m_name in ("calibre:series_index", "group-position", "series_index") and m_val and not series_index:
                    series_index = m_val
            elif lname == "series" and txt and not series:
                series = txt
            elif lname in ("series_index", "seriesindex") and txt and not series_index:
                series_index = txt
            elif lname == "link":
                rel = str(child.attrib.get("rel") or "").strip().lower()
                href = _resolve_opds_url(child.attrib.get("href"), base_url)
                ltype = str(child.attrib.get("type") or "").strip().lower()
                if not href:
                    continue
                if rel.endswith("/image") or rel == "x-stanza-cover-image":
                    if not full_cover:
                        full_cover = href
                elif rel.endswith("/image/thumbnail") or rel == "x-stanza-cover-image-thumbnail":
                    if not thumb_cover:
                        thumb_cover = href
                elif _is_acquisition_rel(rel):
                    indirect_types = [
                        str(sub.attrib.get("type") or "").strip().lower()
                        for sub in child
                        if _xml_local_name(sub.tag) == "indirectacquisition"
                    ]
                    if _is_drm_mime(ltype) or any(_is_drm_mime(t) for t in indirect_types):
                        has_drm_link = True
                        continue
                    fmt = _detect_format(ltype, href)
                    if not fmt and indirect_types:
                        for itype in indirect_types:
                            fmt = _detect_format(itype, href)
                            if fmt:
                                break
                    if fmt and fmt not in download_urls:
                        download_urls[fmt] = href
                        available_formats.append(fmt)
                        if not size_bytes:
                            raw_len = child.attrib.get("length")
                            if raw_len and str(raw_len).isdigit():
                                size_bytes = int(raw_len)
                elif any(tok in ("alternate", "via") for tok in rel.split()):
                    is_html = "html" in ltype
                    if not book_url or (is_html and not book_url_is_html):
                        book_url = href
                        book_url_is_html = is_html

        if not title:
            return None
        # Пропускаем чисто навигационные узлы (без ссылок скачивания и без DRM-ссылок)
        if not download_urls and not has_drm_link:
            return None

        remote_id = entry_id or f"opds:{title}:{authors[0] if authors else ''}"
        media_type = _infer_media_type(available_formats)
        is_drm_only = bool(has_drm_link and not download_urls)
        extra_json = json.dumps({"book_url": book_url}, ensure_ascii=False) if book_url else "{}"
        return RemoteBook(
            source_id=self.source.source_id,
            remote_id=remote_id,
            title=title,
            authors=tuple(authors),
            series=series,
            series_index=series_index,
            genres=tuple(map_external_genres_to_fb2(raw_genres)),
            lang=lang,
            annotation=annotation,
            cover_url=full_cover or thumb_cover,
            media_type=media_type,
            available_formats=tuple(available_formats),
            download_urls=download_urls,
            is_drm_only=is_drm_only,
            size_bytes=size_bytes,
            year=year,
            extra_json=extra_json,
        )

    def _parse_opds2_json(self, raw: bytes, base_url: str) -> dict[str, Any]:
        try:
            data = json.loads(raw.decode("utf-8"))
        except Exception as exc:
            raise OnlineLibraryError(f"Некорректный JSON OPDS 2.0: {exc}") from exc
        if not isinstance(data, dict):
            raise OnlineLibraryError("OPDS 2.0 ответ должен быть JSON-объектом")

        meta = data.get("metadata") if isinstance(data.get("metadata"), dict) else {}
        title = _extract_localized_str(meta.get("title"))

        next_url = ""
        search_links: list[tuple[str, str]] = []
        for link in (data.get("links") or []):
            if not isinstance(link, dict):
                continue
            rels = _normalize_rels(link.get("rel"))
            href_raw = str(link.get("href") or "").strip()
            if not href_raw:
                continue
            href = _resolve_opds_url(href_raw, base_url)
            ltype = str(link.get("type") or "").strip().lower()
            if not href:
                continue
            if "next" in rels and not next_url:
                next_url = href
            elif "search" in rels:
                search_links.append((ltype, href))

        books: list[RemoteBook] = []
        pubs = data.get("publications") if isinstance(data.get("publications"), list) else []
        for pub in pubs:
            if not isinstance(pub, dict):
                continue
            book = self._parse_opds2_publication(pub, base_url)
            if book is not None:
                books.append(book)

        return {
            "format": "opds2",
            "title": title,
            "books": books,
            "next_url": next_url,
            "search_links": search_links,
        }

    def _parse_opds2_publication(self, pub: dict, base_url: str) -> RemoteBook | None:
        meta = pub.get("metadata") if isinstance(pub.get("metadata"), dict) else {}
        title = _extract_localized_str(meta.get("title"))
        if not title:
            return None

        remote_id = str(meta.get("identifier") or "").strip()
        authors = _extract_opds2_people(meta.get("author"))

        series = ""
        series_index = ""
        belongs = meta.get("belongsTo")
        if isinstance(belongs, dict):
            raw_series = belongs.get("series") or belongs.get("collection")
            if isinstance(raw_series, list) and raw_series:
                raw_series = raw_series[0]
            if isinstance(raw_series, dict):
                series = _extract_localized_str(raw_series.get("name"))
                if raw_series.get("position") is not None:
                    series_index = str(raw_series["position"]).strip()
            elif isinstance(raw_series, str):
                series = raw_series.strip()

        raw_genres: list[str] = []
        subjects = meta.get("subject")
        if isinstance(subjects, list):
            for subj in subjects:
                if isinstance(subj, str):
                    raw_genres.append(subj)
                elif isinstance(subj, dict):
                    label = _extract_localized_str(subj.get("name") or subj.get("code"))
                    if label:
                        raw_genres.append(label)

        raw_lang = meta.get("language")
        if isinstance(raw_lang, list) and raw_lang:
            raw_lang = raw_lang[0]
        lang = normalize_lang_code(str(raw_lang or ""))

        annotation = clean_annotation_text(meta.get("description") or "")
        year = ""
        pub_date = str(meta.get("published") or "").strip()
        m_yr = _YEAR_RE.search(pub_date)
        if m_yr:
            year = m_yr.group(1)

        cover_url = ""
        for img in (pub.get("images") or []):
            if isinstance(img, dict) and img.get("href"):
                resolved = _resolve_opds_url(img.get("href"), base_url)
                if resolved:
                    cover_url = resolved
                    break

        download_urls: dict[str, str] = {}
        available_formats: list[str] = []
        size_bytes = 0
        has_drm_link = False
        book_url = ""
        book_url_is_html = False

        for link in (pub.get("links") or []):
            if not isinstance(link, dict):
                continue
            rels = _normalize_rels(link.get("rel"))
            if not any(_is_acquisition_rel(r) for r in rels):
                if any(r in ("alternate", "via") for r in rels):
                    alt_href = _resolve_opds_url(link.get("href"), base_url)
                    if alt_href:
                        is_html = "html" in str(link.get("type") or "").lower()
                        if not book_url or (is_html and not book_url_is_html):
                            book_url = alt_href
                            book_url_is_html = is_html
                continue
            href = _resolve_opds_url(link.get("href"), base_url)
            if not href:
                continue
            ltype = str(link.get("type") or "").strip().lower()
            props = link.get("properties") if isinstance(link.get("properties"), dict) else {}
            indirect = props.get("indirectAcquisition") if isinstance(props.get("indirectAcquisition"), list) else []
            indirect_types = [
                str(ind.get("type") or "").strip().lower()
                for ind in indirect
                if isinstance(ind, dict)
            ]
            if _is_drm_mime(ltype) or any(_is_drm_mime(t) for t in indirect_types):
                has_drm_link = True
                continue
            fmt = _detect_format(ltype, href)
            if not fmt and indirect_types:
                for itype in indirect_types:
                    fmt = _detect_format(itype, href)
                    if fmt:
                        break
            if fmt and fmt not in download_urls:
                download_urls[fmt] = href
                available_formats.append(fmt)
                if not size_bytes and isinstance(link.get("size"), int) and link["size"] > 0:
                    size_bytes = int(link["size"])

        if not download_urls and not has_drm_link:
            return None

        rid = remote_id or f"opds2:{title}:{authors[0] if authors else ''}"
        media_type = _infer_media_type(available_formats, type_hint=str(meta.get("@type") or ""))
        extra_json = json.dumps({"book_url": book_url}, ensure_ascii=False) if book_url else "{}"
        return RemoteBook(
            source_id=self.source.source_id,
            remote_id=rid,
            title=title,
            authors=tuple(authors),
            series=series,
            series_index=series_index,
            genres=tuple(map_external_genres_to_fb2(raw_genres)),
            lang=lang,
            annotation=annotation,
            cover_url=cover_url,
            media_type=media_type,
            available_formats=tuple(available_formats),
            download_urls=download_urls,
            is_drm_only=bool(has_drm_link and not download_urls),
            size_bytes=size_bytes,
            year=year,
            extra_json=extra_json,
        )

    def check_session(self) -> tuple[bool, str]:
        """Проверяет доступность OPDS-каталога и валидность авторизации."""
        try:
            url = self._validate_root_url()
            raw, ctype = self._fetch_bytes(url)
            parsed = self._parse_feed_payload(raw, ctype, url)
            feed_title = parsed.get("title") or self.source.name
            feed_fmt = "OPDS 2.0" if parsed.get("format") == "opds2" else "OPDS 1.2"
            return True, f"{feed_title} ({feed_fmt})"
        except AuthRequiredError as exc:
            return False, str(exc)
        except OnlineLibraryError as exc:
            return False, str(exc)

    def sync_catalog(
        self,
        progress_callback: Callable[[int, int, str], None] | None = None,
        cancel_event=None,
    ) -> tuple[list[RemoteBook], SyncResult]:
        """Загружает каталог OPDS с поддержкой пагинации rel='next' и защитой от циклов."""
        start_url = self._validate_root_url()
        visited: set[str] = set()
        seen_ids: set[str] = set()
        books: list[RemoteBook] = []
        included_types = set(self.source.include_media_types or (MEDIA_TYPE_TEXT,))
        skipped_media = 0
        drm_only = 0

        current_url = start_url
        page_num = 0
        while current_url and page_num < self.max_pages:
            if cancel_event is not None and cancel_event.is_set():
                break
            if current_url in visited:
                logger.debug("OPDS pagination cycle detected at %s; stopping", redact_url_credentials(current_url))
                break
            visited.add(current_url)
            page_num += 1

            raw, ctype = self._fetch_bytes(current_url)
            parsed = self._parse_feed_payload(raw, ctype, current_url)
            for book in parsed["books"]:
                if book.remote_id in seen_ids:
                    continue
                seen_ids.add(book.remote_id)
                if book.media_type not in included_types:
                    skipped_media += 1
                if book.is_drm_only:
                    drm_only += 1
                books.append(book)

            if progress_callback is not None:
                progress_callback(len(books), 0, f"OPDS page {page_num}")

            next_url = str(parsed.get("next_url") or "").strip()
            if not next_url or next_url in visited:
                break
            current_url = next_url

        result = SyncResult(
            source_id=self.source.source_id,
            total_remote=len(books),
            skipped_media=skipped_media,
            drm_only=drm_only,
        )
        return books, result

    def _discover_search_template(self) -> str:
        if self._search_template is not None:
            return self._search_template
        start_url = self._validate_root_url()
        if "{searchTerms}" in start_url or "{?query}" in start_url:
            self._search_template = start_url
            return start_url

        raw, ctype = self._fetch_bytes(start_url)
        parsed = self._parse_feed_payload(raw, ctype, start_url)
        search_links: list[tuple[str, str]] = parsed.get("search_links") or []

        for _ltype, href in search_links:
            if "{searchTerms}" in href or _URI_TEMPLATE_PARAM_RE.search(href):
                self._search_template = href
                return href

        for ltype, href in search_links:
            if "opensearchdescription" in ltype or href.lower().endswith(".xml"):
                try:
                    os_raw, _ = self._fetch_bytes(href)
                    os_root = _safe_parse_xml(os_raw)
                    for el in os_root.iter():
                        if _xml_local_name(el.tag) != "url":
                            continue
                        tpl = str(el.attrib.get("template") or "").strip()
                        resolved = _resolve_opds_url(tpl, href)
                        if resolved:
                            self._search_template = resolved
                            return resolved
                except Exception as exc:
                    logger.debug(
                        "OPDS OpenSearch description skipped (%s): %s",
                        redact_url_credentials(href),
                        redact_url_credentials(str(exc)),
                    )

        if search_links:
            href = search_links[0][1]
            sep = "&" if "?" in href else "?"
            self._search_template = f"{href}{sep}query={{searchTerms}}"
            return self._search_template

        self._search_template = ""
        return ""

    def _expand_search_url(self, template: str, query: str) -> str:
        encoded = urllib.parse.quote_plus(query)
        url = template
        if "{searchTerms}" in url:
            url = url.replace("{searchTerms}", encoded)
        else:
            m = _URI_TEMPLATE_PARAM_RE.search(url)
            if m:
                first_param = m.group(1).split(",", 1)[0].strip() or "query"
                sep = "&" if "?" in url[: m.start()] else "?"
                url = url[: m.start()] + f"{sep}{first_param}={encoded}" + url[m.end() :]
        url = _OPENSEARCH_OPTIONAL_RE.sub("", url)
        url = _OPENSEARCH_PARAM_RE.sub("", url)
        if not is_safe_http_url(url, allow_relative=False, require_https=False):
            raise OnlineLibraryError(f"Небезопасный URL поиска OPDS: {redact_url_credentials(url)!r}")
        return url

    def search_remote(self, query: str, *, limit: int = 100) -> list[RemoteBook]:
        """Выполняет удалённый поиск по OPDS-каталогу (OpenSearch / OPDS 2.0 search template)."""
        clean_q = str(query or "").strip()
        if not clean_q:
            return []
        tpl = self._discover_search_template()
        if not tpl:
            return []
        search_url = self._expand_search_url(tpl, clean_q)
        raw, ctype = self._fetch_bytes(search_url)
        parsed = self._parse_feed_payload(raw, ctype, search_url)
        return list(parsed["books"][: max(1, int(limit or 100))])

    def download_book(
        self,
        book: RemoteBook,
        dest_path: str,
        *,
        preferred_formats: Sequence[str] | None = None,
        progress_callback: Callable[[int, int], None] | None = None,
        cancel_event=None,
    ) -> tuple[str, str]:
        """Потоково скачивает выбранный формат книги в dest_path с контролем размера и отмены."""
        if book.is_drm_only:
            raise DrmRestrictedError(f"Книга «{book.title}» защищена DRM и не может быть скачана")
        fmt = self.select_best_format(book, preferred_formats=preferred_formats)
        if not fmt:
            raise OnlineLibraryError(f"У книги «{book.title}» нет доступных форматов для скачивания")
        download_url = book.download_urls.get(fmt)
        if not download_url:
            raise OnlineLibraryError(f"Не найдена ссылка скачивания формата {fmt} для «{book.title}»")
        if not is_safe_http_url(download_url, allow_relative=False, require_https=False):
            raise OnlineLibraryError(f"Небезопасная ссылка скачивания: {redact_url_credentials(download_url)!r}")

        req = urllib.request.Request(
            download_url,
            headers=self._build_headers(download_url, accept="*/*"),
        )
        parsed = urllib.parse.urlsplit(download_url)
        ctx = _build_ssl_context() if parsed.scheme.lower() == "https" else None

        os.makedirs(os.path.dirname(os.path.abspath(dest_path)) or ".", exist_ok=True)
        downloaded = 0
        try:
            with safe_urlopen(
                req,
                timeout=self.download_timeout,
                context=ctx,
                require_https=False,
                allow_private_ips=self._allow_private_for(download_url),
            ) as resp, open(dest_path, "wb") as out_fh:
                cdisp = str(resp.headers.get("Content-Disposition") or "")
                orig_name = extract_filename_from_content_disposition(cdisp) or extract_filename_from_url(
                    download_url
                )
                if orig_name:
                    self._record_download_filename(dest_path, orig_name)
                try:
                    total = max(0, int(resp.headers.get("Content-Length") or 0))
                except (TypeError, ValueError):
                    total = 0
                if total > self.max_download_bytes:
                    raise OnlineLibraryError(
                        f"Файл книги превышает допустимый размер ({self.max_download_bytes} байт)"
                    )
                while True:
                    if cancel_event is not None and cancel_event.is_set():
                        raise OnlineLibraryError("Скачивание отменено")
                    chunk = resp.read(_DOWNLOAD_CHUNK_SIZE)
                    if not chunk:
                        break
                    downloaded += len(chunk)
                    if downloaded > self.max_download_bytes:
                        raise OnlineLibraryError(
                            f"Файл книги превышает допустимый размер ({self.max_download_bytes} байт)"
                        )
                    out_fh.write(chunk)
                    if progress_callback is not None:
                        progress_callback(downloaded, total)
        except urllib.error.HTTPError as exc:
            if exc.code in (401, 403):
                raise AuthRequiredError(f"OPDS требует авторизацию (HTTP {exc.code})") from exc
            raise OnlineLibraryError(f"Ошибка HTTP {exc.code} при скачивании «{book.title}»") from exc
        except OnlineLibraryError:
            raise
        except (ValueError, urllib.error.URLError, OSError) as exc:
            raise OnlineLibraryError(
                f"Ошибка скачивания «{book.title}»: {redact_url_credentials(str(exc))}"
            ) from exc

        if downloaded == 0:
            raise OnlineLibraryError(f"Сервер вернул пустой файл для «{book.title}»")
        return dest_path, fmt
