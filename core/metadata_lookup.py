"""Онлайн-подбор метаданных и обложек книг (FantLab, LitRes, Open Library, Google Books).

Работает без дополнительных сторонних зависимостей (stdlib urllib + certifi + Pillow).
"""

import hashlib
import io
import json
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed

from core.comic_metadata_providers import (
    AniListProvider,
    ComicVineProvider,
    MangaDexProvider,
    MetronProvider,
)
from core.fb2_processor import COVER_TARGET_SIZE, HAS_PIL, normalize_isbn
from core.image_optimizer import open_raster_image_safely
from core.logger import get_logger
from core.metadata_models import (
    _GENRE_KEYWORD_RULES,
    _LANG_MAP,
    COMIC_PROVIDER_IDS,
    DEFAULT_BOOK_PROVIDER_ORDER,
    DEFAULT_COMIC_ENABLED_PROVIDERS,
    DEFAULT_ENABLED_PROVIDERS,
    DEFAULT_ENABLED_PROVIDERS_EN,
    DEFAULT_PROVIDER_ORDER,
    DEFAULT_TIMEOUT_SEC,
    MAX_COVER_IMAGE_BYTES,
    MAX_JSON_RESPONSE_BYTES,
    PROVIDER_LABELS,
    BookMetadataCandidate,
    LookupResult,
    _basic_auth_header,
    _detect_image_mime_from_bytes,
    _https_url,
    _is_private_opds_url,
    _mask_secrets_in_text,
    _normalize_compare_text,
    _resolve_opds_url,
    _safe_parse_xml,
    _same_origin,
    _to_https_url,
    _xml_local_name,
    clean_annotation_text,
    get_default_enabled_providers,
    map_external_genres_to_fb2,
    normalize_lang_code,
    parse_comic_query,
    score_candidate,
    split_author_name,
)
from core.metadata_providers import (
    FantLabProvider,
    GoogleBooksProvider,
    LitResProvider,
    OpdsProvider,
    OpenLibraryProvider,
)
from core.updater import _build_ssl_context, is_allowed_network_target, is_safe_http_url, safe_urlopen
from core.version import __version__ as _APP_VERSION

if HAS_PIL:
    from PIL import Image, ImageOps

logger = get_logger("metadata_lookup")

LOOKUP_USER_AGENT = f"FBC-GUI/{_APP_VERSION} (Book Metadata Lookup)"


def _http_get_bytes(
    url,
    timeout=DEFAULT_TIMEOUT_SEC,
    headers=None,
    max_bytes=MAX_JSON_RESPONSE_BYTES,
    require_https=True,
    allow_private_ips=False,
):
    if not is_safe_http_url(url, allow_relative=False, require_https=require_https):
        raise ValueError(f"Unsupported URL scheme: {url}")
    req_headers = {
        "User-Agent": LOOKUP_USER_AGENT,
        "Accept": "application/json, application/atom+xml, application/xml, text/xml, */*;q=0.8",
    }
    if headers:
        req_headers.update(headers)
    req = urllib.request.Request(url, headers=req_headers)
    parsed = urllib.parse.urlsplit(url)
    ctx = _build_ssl_context() if parsed.scheme.lower() == "https" else None
    with safe_urlopen(
        req,
        timeout=timeout,
        context=ctx,
        require_https=require_https,
        allow_private_ips=bool(allow_private_ips),
    ) as resp:
        data = resp.read(max_bytes + 1)
    if len(data) > max_bytes:
        raise ValueError(f"Response exceeds size limit ({max_bytes} bytes)")
    return data


def _http_get_json(url, timeout=DEFAULT_TIMEOUT_SEC, headers=None, max_bytes=MAX_JSON_RESPONSE_BYTES):
    raw = _http_get_bytes(url, timeout=timeout, headers=headers, max_bytes=max_bytes, require_https=True)
    return json.loads(raw.decode("utf-8"))


def _http_post_json(url, payload, timeout=DEFAULT_TIMEOUT_SEC, headers=None, max_bytes=MAX_JSON_RESPONSE_BYTES):
    if not is_safe_http_url(url, allow_relative=False, require_https=True):
        raise ValueError(f"Unsupported URL scheme: {url}")
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req_headers = {
        "User-Agent": LOOKUP_USER_AGENT,
        "Content-Type": "application/json",
        "Accept": "application/json",
    }
    if headers:
        req_headers.update(headers)
    req = urllib.request.Request(url, data=body, headers=req_headers, method="POST")
    ctx = _build_ssl_context()
    with safe_urlopen(
        req,
        timeout=timeout,
        context=ctx,
        require_https=True,
        allow_private_ips=False,
    ) as resp:
        data = resp.read(max_bytes + 1)
    if len(data) > max_bytes:
        raise ValueError(f"Response exceeds size limit ({max_bytes} bytes)")
    return json.loads(data.decode("utf-8"))


def fit_cover_bytes_to_target(raw_bytes, mime="image/jpeg", target_size=COVER_TARGET_SIZE, preserve_aspect=False):
    """Подгоняет байты скачанной обложки под размер FB2 или сохраняет пропорции для комиксов."""
    if not raw_bytes:
        raise ValueError("Empty image data")
    if HAS_PIL:
        im = open_raster_image_safely(raw_bytes, load=True)
        if im is not None:
            try:
                rgb = im.convert("RGB")
                if preserve_aspect:
                    max_box = (1200, 1800)
                    fitted = ImageOps.contain(rgb, max_box, method=Image.Resampling.LANCZOS)
                else:
                    fitted = ImageOps.fit(rgb, target_size, method=Image.Resampling.LANCZOS)
                out = io.BytesIO()
                fitted.save(out, format="JPEG", quality=92)
                return out.getvalue(), "image/jpeg"
            finally:
                im.close()
    return raw_bytes, (mime or "image/jpeg")


def download_cover_image(
    url,
    timeout=10.0,
    max_bytes=MAX_COVER_IMAGE_BYTES,
    allow_http=False,
    headers=None,
    allow_private_ips=False,
):
    """Безопасно скачивает и валидирует изображение обложки; возвращает (bytes, mime, width, height)."""
    if allow_http:
        target_url = str(url or "").strip()
        if not is_safe_http_url(target_url, allow_relative=False, require_https=False):
            raise ValueError(f"Invalid cover URL: {url}")
    else:
        target_url = _to_https_url(url)
        if not target_url:
            raise ValueError(f"Invalid cover URL: {url}")
    req_headers = {"Accept": "image/jpeg,image/png,image/webp,image/*;q=0.8"}
    if headers:
        req_headers.update(headers)
    raw = _http_get_bytes(
        target_url,
        timeout=timeout,
        headers=req_headers,
        max_bytes=max_bytes,
        require_https=not allow_http,
        allow_private_ips=bool(allow_private_ips),
    )
    if len(raw) < 128:
        raise ValueError("Downloaded cover is too small or placeholder")

    mime = _detect_image_mime_from_bytes(raw)
    width = height = 0
    if HAS_PIL:
        im = open_raster_image_safely(raw, load=True)
        if im is not None:
            try:
                width, height = im.size
                fmt = (im.format or "").upper()
                fmt_mime = {
                    "JPEG": "image/jpeg",
                    "PNG": "image/png",
                    "WEBP": "image/webp",
                    "GIF": "image/gif",
                }.get(fmt)
                if fmt_mime:
                    mime = fmt_mime
            finally:
                im.close()
        if width < 60 or height < 80:
            raise ValueError(f"Cover dimensions too small ({width}x{height})")
    elif not mime:
        raise ValueError("Downloaded data is not a supported image")

    return raw, (mime or "image/jpeg"), width, height


def fetch_candidate_covers(
    candidates,
    max_covers=8,
    timeout=10.0,
    opds_url="",
    opds_username="",
    opds_password="",
    cancel_event=None,
):
    """Фаза 2: загружает и дедуплицирует обложки из списка кандидатов (по SHA-256)."""
    url_queue = []
    seen_urls = set()
    for cand in (candidates or []):
        is_opds = (cand.provider == "opds")
        for cu in (cand.cover_urls or []):
            norm_u = str(cu or "").strip() if is_opds else _to_https_url(cu)
            if is_opds and not is_safe_http_url(norm_u, allow_relative=False, require_https=False):
                norm_u = ""
            if norm_u and norm_u not in seen_urls:
                seen_urls.add(norm_u)
                url_queue.append((cand.provider, norm_u))
            if len(url_queue) >= max_covers * 2:
                break

    opds_auth = _basic_auth_header(opds_username, opds_password)
    opds_is_private = None
    results = []
    seen_hashes = set()
    for provider, url in url_queue:
        if cancel_event is not None and cancel_event.is_set():
            break
        if len(results) >= max_covers:
            break
        try:
            allow_http = (provider == "opds")
            same_opds_origin = allow_http and _same_origin(url, opds_url)
            extra_headers = opds_auth if (same_opds_origin and opds_auth) else None
            allow_private = False
            if same_opds_origin:
                if opds_is_private is None:
                    opds_is_private = _is_private_opds_url(opds_url)
                allow_private = opds_is_private
            raw, mime, w, h = download_cover_image(
                url,
                timeout=timeout,
                allow_http=allow_http,
                headers=extra_headers,
                allow_private_ips=allow_private,
            )
            digest = hashlib.sha256(raw).hexdigest()
            if digest in seen_hashes:
                continue
            seen_hashes.add(digest)
            results.append({
                "provider": provider,
                "url": url,
                "bytes": raw,
                "mime": mime,
                "width": w,
                "height": h,
                "sha256": digest,
            })
        except Exception as e:
            logger.debug("Не удалось загрузить обложку %s (%s): %s", url, provider, e)
    return results


def build_providers(
    enabled_providers=None,
    google_books_api_key="",
    opds_url="",
    opds_username="",
    opds_password="",
    comicvine_api_key="",
    metron_username="",
    metron_password="",
):
    """Создаёт список активных провайдеров в заданном порядке."""
    order = tuple(enabled_providers) if enabled_providers else DEFAULT_BOOK_PROVIDER_ORDER
    providers = []
    for pid in order:
        key = str(pid or "").strip().lower()
        if key == "fantlab":
            providers.append(FantLabProvider())
        elif key == "litres":
            providers.append(LitResProvider())
        elif key == "openlibrary":
            providers.append(OpenLibraryProvider())
        elif key == "googlebooks" and str(google_books_api_key or "").strip():
            providers.append(GoogleBooksProvider(api_key=google_books_api_key))
        elif key == "opds" and is_safe_http_url(str(opds_url or "").strip(), allow_relative=False, require_https=False):
            providers.append(OpdsProvider(opds_url=opds_url, username=opds_username, password=opds_password))
        elif key == "mangadex":
            providers.append(MangaDexProvider())
        elif key == "anilist":
            providers.append(AniListProvider())
        elif key == "comicvine" and str(comicvine_api_key or "").strip():
            providers.append(ComicVineProvider(api_key=comicvine_api_key))
        elif key == "metron" and str(metron_username or "").strip() and str(metron_password or ""):
            providers.append(MetronProvider(username=metron_username, password=metron_password))
    return providers


def search_book_metadata(
    title="",
    author="",
    isbn="",
    enabled_providers=None,
    google_books_api_key="",
    opds_url="",
    opds_username="",
    opds_password="",
    comicvine_api_key="",
    metron_username="",
    metron_password="",
    series="",
    num="",
    limit_per_provider=4,
    min_score=0.25,
    timeout=DEFAULT_TIMEOUT_SEC,
    cancel_event=None,
):
    """Фаза 1: параллельно опрашивает активные провайдеры, ранжирует и фильтрует кандидатов."""
    providers = build_providers(
        enabled_providers=enabled_providers,
        google_books_api_key=google_books_api_key,
        opds_url=opds_url,
        opds_username=opds_username,
        opds_password=opds_password,
        comicvine_api_key=comicvine_api_key,
        metron_username=metron_username,
        metron_password=metron_password,
    )
    if not providers:
        return LookupResult()

    all_candidates = []
    errors = {}

    def _run_one(prov):
        if cancel_event is not None and cancel_event.is_set():
            return []
        kwargs = {
            "title": title,
            "author": author,
            "isbn": isbn,
            "limit": limit_per_provider,
            "timeout": timeout,
            "cancel_event": cancel_event,
        }
        if prov.provider_id in COMIC_PROVIDER_IDS:
            kwargs["series"] = series
            kwargs["num"] = num
        return prov.search(**kwargs)

    max_workers = min(6, len(providers))
    pool = ThreadPoolExecutor(max_workers=max_workers)
    cancelled = False
    try:
        future_map = {pool.submit(_run_one, p): p.provider_id for p in providers}
        for fut in as_completed(future_map):
            if cancel_event is not None and cancel_event.is_set():
                cancelled = True
                break
            pid = future_map[fut]
            try:
                items = fut.result() or []
                all_candidates.extend(items)
            except Exception as e:
                safe_err = _mask_secrets_in_text(e)
                logger.warning("Провайдер метаданных %s завершился с ошибкой: %s", pid, safe_err)
                errors[pid] = safe_err
    finally:
        pool.shutdown(wait=not cancelled, cancel_futures=cancelled)

    scored = []
    for cand in all_candidates:
        cand.score = score_candidate(
            cand,
            query_title=title,
            query_author=author,
            query_isbn=isbn,
            query_series=series,
            query_num=num,
        )
        if cand.score >= min_score:
            scored.append(cand)

    scored.sort(key=lambda c: c.score, reverse=True)
    return LookupResult(candidates=scored, errors=errors)


__all__ = [
    "AniListProvider",
    "BookMetadataCandidate",
    "COMIC_PROVIDER_IDS",
    "ComicVineProvider",
    "DEFAULT_BOOK_PROVIDER_ORDER",
    "DEFAULT_COMIC_ENABLED_PROVIDERS",
    "DEFAULT_ENABLED_PROVIDERS",
    "DEFAULT_ENABLED_PROVIDERS_EN",
    "DEFAULT_PROVIDER_ORDER",
    "DEFAULT_TIMEOUT_SEC",
    "FantLabProvider",
    "GoogleBooksProvider",
    "LOOKUP_USER_AGENT",
    "LitResProvider",
    "LookupResult",
    "MAX_COVER_IMAGE_BYTES",
    "MAX_JSON_RESPONSE_BYTES",
    "MangaDexProvider",
    "MetronProvider",
    "OpdsProvider",
    "OpenLibraryProvider",
    "PROVIDER_LABELS",
    "_GENRE_KEYWORD_RULES",
    "_LANG_MAP",
    "_basic_auth_header",
    "_detect_image_mime_from_bytes",
    "_http_get_bytes",
    "_http_get_json",
    "_http_post_json",
    "_https_url",
    "_is_private_opds_url",
    "_mask_secrets_in_text",
    "_normalize_compare_text",
    "_resolve_opds_url",
    "_safe_parse_xml",
    "_same_origin",
    "_to_https_url",
    "_xml_local_name",
    "build_providers",
    "clean_annotation_text",
    "download_cover_image",
    "fetch_candidate_covers",
    "fit_cover_bytes_to_target",
    "get_default_enabled_providers",
    "is_allowed_network_target",
    "is_safe_http_url",
    "map_external_genres_to_fb2",
    "normalize_isbn",
    "normalize_lang_code",
    "parse_comic_query",
    "safe_urlopen",
    "score_candidate",
    "search_book_metadata",
    "split_author_name",
]
