"""Провайдеры онлайн-подбора метаданных (FantLab, LitRes, Open Library, Google Books, OPDS)."""

import re
import sys
import urllib.parse
from concurrent.futures import ThreadPoolExecutor, as_completed

from core.fb2_processor import normalize_isbn
from core.logger import get_logger
from core.metadata_models import (
    DEFAULT_TIMEOUT_SEC,
    MAX_JSON_RESPONSE_BYTES,
    BookMetadataCandidate,
    _basic_auth_header,
    _https_url,
    _is_private_opds_url,
    _resolve_opds_url,
    _safe_parse_xml,
    _same_origin,
    _to_https_url,
    _xml_local_name,
    clean_annotation_text,
    map_external_genres_to_fb2,
    normalize_lang_code,
    split_author_name,
)
from core.updater import is_safe_http_url

logger = get_logger("metadata_lookup")


def _call_http_get_json(*args, **kwargs):
    """Вызывает _http_get_json через фасад core.metadata_lookup для совместимости с monkeypatch."""
    facade = sys.modules.get("core.metadata_lookup")
    if facade is None:
        import core.metadata_lookup as facade
    return facade._http_get_json(*args, **kwargs)


def _call_http_get_bytes(*args, **kwargs):
    """Вызывает _http_get_bytes через фасад core.metadata_lookup для совместимости с monkeypatch."""
    facade = sys.modules.get("core.metadata_lookup")
    if facade is None:
        import core.metadata_lookup as facade
    return facade._http_get_bytes(*args, **kwargs)


class FantLabProvider:
    """Публичный API Лаборатории Фантастики (api.fantlab.ru) — без ключа."""

    provider_id = "fantlab"
    API_HOST = "api.fantlab.ru"
    WEB_HOST = "fantlab.ru"

    def search(self, title="", author="", isbn="", limit=4, timeout=DEFAULT_TIMEOUT_SEC, cancel_event=None):
        norm_isbn = normalize_isbn(isbn)
        query = norm_isbn or " ".join(p for p in (title.strip(), author.strip()) if p).strip()
        if not query:
            return []

        url = _https_url(self.API_HOST, "/search-works.json", {"q": query, "page": 1})
        data = _call_http_get_json(url, timeout=timeout)
        matches = data.get("matches") if isinstance(data, dict) else (data if isinstance(data, list) else [])
        if not isinstance(matches, list):
            return []

        pending = []
        for item in matches[:limit]:
            if cancel_event is not None and cancel_event.is_set():
                break
            if not isinstance(item, dict):
                continue
            work_id = item.get("work_id") or item.get("id")
            if not work_id:
                continue
            cand = self._candidate_from_search_item(item, str(work_id))
            pending.append((str(work_id), cand))

        if not pending:
            return []

        def _fetch_details(work_id):
            if cancel_event is not None and cancel_event.is_set():
                return None
            details_url = _https_url(self.API_HOST, f"/work/{work_id}/extended")
            return _call_http_get_json(details_url, timeout=timeout)

        if len(pending) == 1:
            wid, cand = pending[0]
            try:
                details = _fetch_details(wid)
                if isinstance(details, dict):
                    self._enrich_from_work_details(cand, details)
            except Exception as e:
                logger.debug("FantLab work/%s details skipped: %s", wid, e)
            return [cand]

        with ThreadPoolExecutor(max_workers=min(4, len(pending))) as pool:
            fut_map = {pool.submit(_fetch_details, wid): (wid, cand) for wid, cand in pending}
            for fut in as_completed(fut_map):
                wid, cand = fut_map[fut]
                try:
                    details = fut.result()
                    if isinstance(details, dict):
                        self._enrich_from_work_details(cand, details)
                except Exception as e:
                    logger.debug("FantLab work/%s details skipped: %s", wid, e)
        return [cand for _, cand in pending]

    def _candidate_from_search_item(self, item, work_id):
        title = str(item.get("rusname") or item.get("name") or item.get("work_name") or "").strip()
        raw_author = str(item.get("autor_rusname") or item.get("autor") or item.get("author") or "").strip()
        if "," in raw_author and len(raw_author.split(",")) > 1:
            first_part = raw_author.split(",")[0].strip()
            if " " in first_part:
                raw_author = first_part
        first, mid, last = split_author_name(raw_author)
        year = str(item.get("year") or "").strip()
        return BookMetadataCandidate(
            provider=self.provider_id,
            provider_id=work_id,
            source_url=_https_url(self.WEB_HOST, f"/work{work_id}"),
            title=title,
            first=first,
            last=last,
            mid=mid,
            year=year if year != "0" else "",
        )

    def _enrich_from_work_details(self, cand, details):
        if details.get("work_name"):
            cand.title = str(details["work_name"]).strip()
        authors = details.get("authors")
        if isinstance(authors, list) and authors:
            a0 = authors[0]
            if isinstance(a0, dict) and a0.get("name"):
                cand.first, cand.mid, cand.last = split_author_name(a0["name"])

        if details.get("work_description"):
            cand.annotation = clean_annotation_text(details["work_description"])
        if details.get("work_year"):
            cand.year = str(details["work_year"]).strip()

        parents = details.get("parents")
        if isinstance(parents, dict):
            cycles = parents.get("cycles") or []
            if isinstance(cycles, list) and cycles:
                c0 = cycles[0]
                if isinstance(c0, list) and c0:
                    c0 = c0[0]
                if isinstance(c0, dict) and c0.get("work_name"):
                    cand.series = str(c0["work_name"]).strip()

        raw_genres = []
        for g_key in ("classificatory", "genres"):
            g_block = details.get(g_key)
            if isinstance(g_block, dict):
                for entry in (g_block.get("genre_group") or []):
                    if isinstance(entry, dict):
                        for g in (entry.get("genre") or []):
                            if isinstance(g, dict) and g.get("label"):
                                raw_genres.append(g["label"])
            elif isinstance(g_block, list):
                for g in g_block:
                    if isinstance(g, dict) and (g.get("label") or g.get("name")):
                        raw_genres.append(g.get("label") or g.get("name"))
                    elif isinstance(g, str):
                        raw_genres.append(g)
        if raw_genres:
            cand.genres = map_external_genres_to_fb2(raw_genres)

        img = _to_https_url(details.get("image") or details.get("image_preview"), self.WEB_HOST)
        if img and img not in cand.cover_urls:
            cand.cover_urls.append(img)

        editions_blocks = details.get("editions_blocks")
        if isinstance(editions_blocks, dict):
            for block in editions_blocks.values():
                if not isinstance(block, dict):
                    continue
                for ed in (block.get("list") or []):
                    if not isinstance(ed, dict):
                        continue
                    ed_id = ed.get("edition_id")
                    if ed_id:
                        big_url = _https_url(self.WEB_HOST, f"/images/editions/big/{ed_id}")
                        if big_url not in cand.cover_urls and len(cand.cover_urls) < 4:
                            cand.cover_urls.append(big_url)
                    if not cand.isbn and ed.get("isbn"):
                        cand.isbn = str(ed["isbn"]).strip()
                    if not cand.publisher and ed.get("creators"):
                        pub_val = ed["creators"]
                        if isinstance(pub_val, str):
                            cand.publisher = pub_val.strip()
                    if not cand.lang and ed.get("lang_code"):
                        cand.lang = normalize_lang_code(ed["lang_code"])

        translations = details.get("translations")
        if isinstance(translations, list) and translations:
            t0 = translations[0]
            if isinstance(t0, dict):
                tr_list = t0.get("translators") or []
                if isinstance(tr_list, list) and tr_list and isinstance(tr_list[0], dict):
                    tr_name = tr_list[0].get("name") or ""
                    cand.translator_first, cand.translator_middle, cand.translator_last = split_author_name(tr_name)

        if not cand.lang:
            cand.lang = "ru"


class LitResProvider:
    """Публичный витринный JSON-поиск LitRes (опциональный, изолирован от сбоев)."""

    provider_id = "litres"
    API_HOST = "api.litres.ru"
    WEB_HOST = "www.litres.ru"

    def search(self, title="", author="", isbn="", limit=5, timeout=DEFAULT_TIMEOUT_SEC, cancel_event=None):
        norm_isbn = normalize_isbn(isbn)
        query = norm_isbn or " ".join(p for p in (title.strip(), author.strip()) if p).strip()
        if not query:
            return []

        url = _https_url(
            self.API_HOST,
            "/foundation/api/search",
            {"q": query, "limit": max(1, min(limit, 10)), "types": "text_book"},
        )
        data = _call_http_get_json(url, timeout=timeout)
        payload = data.get("payload") if isinstance(data, dict) else {}
        items = payload.get("data") if isinstance(payload, dict) else []
        if not isinstance(items, list):
            return []

        candidates = []
        for entry in items[:limit]:
            if cancel_event is not None and cancel_event.is_set():
                break
            if not isinstance(entry, dict):
                continue
            inst = entry.get("instance") if isinstance(entry.get("instance"), dict) else entry
            cand = self._parse_instance(inst)
            if cand and cand.title:
                candidates.append(cand)
        return candidates

    def _parse_instance(self, inst):
        title = str(inst.get("title") or "").strip()
        if not title:
            return None

        first = mid = last = ""
        tr_first = tr_mid = tr_last = ""
        for person in (inst.get("persons") or []):
            if not isinstance(person, dict):
                continue
            role = str(person.get("role") or "").lower()
            full_name = str(person.get("full_name") or "").strip()
            if not full_name:
                continue
            if role in ("author", "writer", "") and not last:
                first, mid, last = split_author_name(full_name)
            elif role == "translator" and not tr_last:
                tr_first, tr_mid, tr_last = split_author_name(full_name)

        series = ""
        num = ""
        series_list = inst.get("series") or []
        if isinstance(series_list, list) and series_list:
            s0 = series_list[0]
            if isinstance(s0, dict):
                series = str(s0.get("name") or "").strip()
                if s0.get("art_order") is not None:
                    num = str(s0["art_order"]).strip()

        raw_genres = []
        for g in (inst.get("genres") or []):
            if isinstance(g, dict) and g.get("name"):
                raw_genres.append(g["name"])
            elif isinstance(g, str):
                raw_genres.append(g)

        cover_urls = []
        for ckey in ("cover_url", "cover"):
            cu = _to_https_url(inst.get(ckey), self.WEB_HOST)
            if cu and cu not in cover_urls:
                cover_urls.append(cu)

        art_id = str(inst.get("id") or "")
        rel_url = str(inst.get("url") or "").strip()
        source_url = _to_https_url(rel_url, self.WEB_HOST) if rel_url else ""
        publisher = ""
        pub_raw = inst.get("publisher")
        if isinstance(pub_raw, dict):
            publisher = str(pub_raw.get("name") or "").strip()
        elif isinstance(pub_raw, str):
            publisher = pub_raw.strip()

        isbn_val = str(inst.get("isbn") or "").strip()
        if not isbn_val and isinstance(inst.get("isbns"), list) and inst["isbns"]:
            isbn_val = str(inst["isbns"][0]).strip()

        anno = clean_annotation_text(inst.get("annotation") or inst.get("html_annotation") or "")
        lang = normalize_lang_code(inst.get("language_code") or inst.get("lang") or "ru")

        return BookMetadataCandidate(
            provider=self.provider_id,
            provider_id=art_id,
            source_url=source_url,
            title=title,
            first=first,
            last=last,
            mid=mid,
            series=series,
            num=num,
            genres=map_external_genres_to_fb2(raw_genres),
            lang=lang,
            annotation=anno,
            translator_first=tr_first,
            translator_last=tr_last,
            translator_middle=tr_mid,
            publisher=publisher,
            isbn=isbn_val,
            year=str(inst.get("year") or "").strip(),
            cover_urls=cover_urls,
        )


class OpenLibraryProvider:
    """Публичный Open Library Search + Covers API (без ключа)."""

    provider_id = "openlibrary"
    WEB_HOST = "openlibrary.org"
    COVERS_HOST = "covers.openlibrary.org"

    def search(self, title="", author="", isbn="", limit=5, timeout=DEFAULT_TIMEOUT_SEC, cancel_event=None):
        norm_isbn = normalize_isbn(isbn)
        params = {
            "limit": max(1, min(limit, 10)),
            "fields": "key,title,author_name,isbn,publisher,first_publish_year,language,cover_i,subject",
        }
        if norm_isbn:
            params["isbn"] = norm_isbn
        else:
            if title.strip():
                params["title"] = title.strip()
            if author.strip():
                params["author"] = author.strip()
            if "title" not in params and "author" not in params:
                return []

        url = _https_url(self.WEB_HOST, "/search.json", params)
        data = _call_http_get_json(url, timeout=timeout)
        docs = data.get("docs") if isinstance(data, dict) else []
        if not isinstance(docs, list):
            return []

        candidates = []
        for doc in docs[:limit]:
            if cancel_event is not None and cancel_event.is_set():
                break
            if not isinstance(doc, dict):
                continue
            doc_title = str(doc.get("title") or "").strip()
            if not doc_title:
                continue
            authors = doc.get("author_name") or []
            first, mid, last = split_author_name(authors[0] if isinstance(authors, list) and authors else "")
            isbns = doc.get("isbn") or []
            chosen_isbn = norm_isbn if (norm_isbn and norm_isbn in [normalize_isbn(x) for x in isbns]) else (
                str(isbns[0]).strip() if isinstance(isbns, list) and isbns else ""
            )
            pubs = doc.get("publisher") or []
            publisher = str(pubs[0]).strip() if isinstance(pubs, list) and pubs else ""
            langs = doc.get("language") or []
            lang = normalize_lang_code(langs[0] if isinstance(langs, list) and langs else "")

            cover_urls = []
            cover_i = doc.get("cover_i")
            if cover_i:
                cover_urls.append(_https_url(self.COVERS_HOST, f"/b/id/{cover_i}-L.jpg", {"default": "false"}))
            norm_chosen = normalize_isbn(chosen_isbn)
            if norm_chosen:
                isbn_cov = _https_url(self.COVERS_HOST, f"/b/isbn/{norm_chosen}-L.jpg", {"default": "false"})
                if isbn_cov not in cover_urls:
                    cover_urls.append(isbn_cov)

            key = str(doc.get("key") or "").strip()
            source_url = _to_https_url(key, self.WEB_HOST) if key else ""
            subjects = doc.get("subject") if isinstance(doc.get("subject"), list) else []

            candidates.append(BookMetadataCandidate(
                provider=self.provider_id,
                provider_id=key,
                source_url=source_url,
                title=doc_title,
                first=first,
                last=last,
                mid=mid,
                genres=map_external_genres_to_fb2(subjects[:12]),
                lang=lang,
                publisher=publisher,
                isbn=chosen_isbn,
                year=str(doc.get("first_publish_year") or "").strip(),
                cover_urls=cover_urls,
            ))
        return candidates


class GoogleBooksProvider:
    """Google Books API v1 — активируется только при наличии пользовательского API-ключа."""

    provider_id = "googlebooks"
    API_HOST = "www.googleapis.com"

    def __init__(self, api_key=""):
        self.api_key = str(api_key or "").strip()

    def search(self, title="", author="", isbn="", limit=5, timeout=DEFAULT_TIMEOUT_SEC, cancel_event=None):
        if not self.api_key:
            return []
        norm_isbn = normalize_isbn(isbn)
        q = f"isbn:{norm_isbn}" if norm_isbn else " ".join(p for p in (title.strip(), author.strip()) if p).strip()
        if not q:
            return []

        url = _https_url(
            self.API_HOST,
            "/books/v1/volumes",
            {"q": q, "maxResults": max(1, min(limit, 10))},
        )
        data = _call_http_get_json(url, timeout=timeout, headers={"X-Goog-Api-Key": self.api_key})
        items = data.get("items") if isinstance(data, dict) else []
        if not isinstance(items, list):
            return []

        candidates = []
        for item in items[:limit]:
            if cancel_event is not None and cancel_event.is_set():
                break
            if not isinstance(item, dict):
                continue
            vi = item.get("volumeInfo")
            if not isinstance(vi, dict):
                continue
            v_title = str(vi.get("title") or "").strip()
            if not v_title:
                continue
            authors = vi.get("authors") or []
            first, mid, last = split_author_name(authors[0] if isinstance(authors, list) and authors else "")

            isbn_val = ""
            for ident in (vi.get("industryIdentifiers") or []):
                if not isinstance(ident, dict):
                    continue
                itype = str(ident.get("type") or "").upper()
                ival = str(ident.get("identifier") or "").strip()
                if itype == "ISBN_13" and ival:
                    isbn_val = ival
                    break
                if itype == "ISBN_10" and ival and not isbn_val:
                    isbn_val = ival

            cover_urls = []
            img_links = vi.get("imageLinks")
            if isinstance(img_links, dict):
                for size_key in ("extraLarge", "large", "medium", "thumbnail", "smallThumbnail"):
                    cu = _to_https_url(img_links.get(size_key))
                    if cu and cu not in cover_urls:
                        cover_urls.append(cu)

            pub_date = str(vi.get("publishedDate") or "").strip()
            year = pub_date[:4] if len(pub_date) >= 4 and pub_date[:4].isdigit() else ""
            categories = vi.get("categories") if isinstance(vi.get("categories"), list) else []

            candidates.append(BookMetadataCandidate(
                provider=self.provider_id,
                provider_id=str(item.get("id") or ""),
                source_url=_to_https_url(vi.get("infoLink") or vi.get("canonicalVolumeLink")),
                title=v_title,
                first=first,
                last=last,
                mid=mid,
                genres=map_external_genres_to_fb2(categories),
                lang=normalize_lang_code(vi.get("language") or ""),
                annotation=clean_annotation_text(vi.get("description") or ""),
                publisher=str(vi.get("publisher") or "").strip(),
                isbn=isbn_val,
                year=year,
                cover_urls=cover_urls,
            ))
        return candidates


class OpdsProvider:
    """Универсальный OPDS-провайдер (Atom XML + OpenSearch, HTTP/HTTPS, опциональная Basic Auth)."""

    provider_id = "opds"

    def __init__(self, opds_url="", username="", password=""):
        self.opds_url = str(opds_url or "").strip()
        self.username = str(username or "").strip()
        self.password = str(password or "")
        self._search_template = None
        self._warned_insecure_http_auth = False
        self._opds_is_private = None

    def _allow_private_for(self, url):
        if not _same_origin(url, self.opds_url):
            return False
        if self._opds_is_private is None:
            self._opds_is_private = _is_private_opds_url(self.opds_url)
        return self._opds_is_private

    def _headers_for(self, url):
        hdrs = {"Accept": "application/atom+xml, application/opensearchdescription+xml, application/xml, text/xml, */*;q=0.5"}
        auth = _basic_auth_header(self.username, self.password)
        if auth and _same_origin(url, self.opds_url):
            if str(url or "").lower().startswith("http://") and not self._warned_insecure_http_auth:
                self._warned_insecure_http_auth = True
                logger.warning(
                    "OPDS Basic Auth передаётся по незашифрованному HTTP (%s); рекомендуется HTTPS",
                    urllib.parse.urlsplit(str(url)).netloc,
                )
            hdrs.update(auth)
        return hdrs

    def _fetch_xml(self, url, timeout=DEFAULT_TIMEOUT_SEC):
        raw = _call_http_get_bytes(
            url,
            timeout=timeout,
            headers=self._headers_for(url),
            max_bytes=MAX_JSON_RESPONSE_BYTES,
            require_https=False,
            allow_private_ips=self._allow_private_for(url),
        )
        return _safe_parse_xml(raw)

    def _discover_search_template(self, timeout=DEFAULT_TIMEOUT_SEC):
        if self._search_template:
            return self._search_template
        if "{searchTerms}" in self.opds_url:
            self._search_template = self.opds_url
            return self._search_template

        root = self._fetch_xml(self.opds_url, timeout=timeout)
        search_links = []
        for child in root:
            if _xml_local_name(child.tag) != "link":
                continue
            rel = str(child.attrib.get("rel") or "").strip().lower()
            if rel != "search":
                continue
            href = _resolve_opds_url(child.attrib.get("href"), self.opds_url)
            ltype = str(child.attrib.get("type") or "").strip().lower()
            if href:
                search_links.append((ltype, href))

        # 1. Прямой шаблон {searchTerms} в Atom-ссылке (Calibre-Web, Kavita и др.)
        for ltype, href in search_links:
            if "{searchTerms}" in href and ("atom+xml" in ltype or not ltype):
                self._search_template = href
                return self._search_template

        # 2. OpenSearch Description XML (Flibusta и стандартные OPDS 1.2 каталоги)
        for ltype, href in search_links:
            if "opensearchdescription" in ltype or href.lower().endswith(".xml"):
                try:
                    os_root = self._fetch_xml(href, timeout=timeout)
                    tpl = self._extract_opensearch_template(os_root, href)
                    if tpl:
                        self._search_template = tpl
                        return self._search_template
                except Exception as e:
                    logger.debug("OPDS OpenSearch fetch failed (%s): %s", href, e)

        # 3. Если rel="search" вернул обычный URL без шаблона
        if search_links:
            href = search_links[0][1]
            sep = "&" if "?" in href else "?"
            self._search_template = f"{href}{sep}searchTerm={{searchTerms}}"
            return self._search_template

        # 4. Fallback для каталогов без <link rel="search">
        base = self.opds_url.rstrip("/")
        self._search_template = f"{base}/search?searchTerm={{searchTerms}}&searchType=books"
        return self._search_template

    def _extract_opensearch_template(self, os_root, base_url):
        fallback_tpl = ""
        for el in os_root.iter():
            if _xml_local_name(el.tag) != "url":
                continue
            tpl = str(el.attrib.get("template") or "").strip()
            if not tpl:
                continue
            resolved = _resolve_opds_url(tpl, base_url)
            if not resolved:
                continue
            ltype = str(el.attrib.get("type") or "").strip().lower()
            if "atom+xml" in ltype:
                return resolved
            if not fallback_tpl:
                fallback_tpl = resolved
        return fallback_tpl

    def _build_search_url(self, template, query):
        encoded = urllib.parse.quote_plus(query)
        url = template.replace("{searchTerms}", encoded)
        url = re.sub(r"\{[a-zA-Z0-9_:]+\?\}", "", url)
        url = re.sub(r"\{[a-zA-Z0-9_:]+\}", "", url)
        if not is_safe_http_url(url, allow_relative=False, require_https=False):
            raise ValueError(f"Unsafe OPDS search URL: {url}")
        return url

    def search(self, title="", author="", isbn="", limit=5, timeout=DEFAULT_TIMEOUT_SEC, cancel_event=None):
        if not is_safe_http_url(self.opds_url, allow_relative=False, require_https=False):
            return []
        norm_isbn = normalize_isbn(isbn)
        query = norm_isbn or " ".join(p for p in (title.strip(), author.strip()) if p).strip()
        if not query:
            return []

        template = self._discover_search_template(timeout=timeout)
        if cancel_event is not None and cancel_event.is_set():
            return []

        search_url = self._build_search_url(template, query)
        feed_root = self._fetch_xml(search_url, timeout=timeout)

        candidates = []
        for el in feed_root:
            if cancel_event is not None and cancel_event.is_set():
                break
            if _xml_local_name(el.tag) != "entry":
                continue
            cand = self._parse_entry(el, search_url)
            if cand is not None:
                candidates.append(cand)
            if len(candidates) >= limit:
                break
        return candidates

    def _parse_entry(self, entry, base_url):
        title = ""
        entry_id = ""
        author_name = ""
        lang = ""
        publisher = ""
        year = ""
        isbn = ""
        annotation = ""
        raw_genres = []
        full_covers = []
        thumb_covers = []
        source_url = ""
        has_acquisition = False

        for child in entry:
            lname = _xml_local_name(child.tag)
            txt = "".join(child.itertext()).strip()
            if lname == "title" and not title:
                title = txt
            elif lname == "id" and not entry_id:
                entry_id = txt
            elif lname == "author" and not author_name:
                for sub in child:
                    if _xml_local_name(sub.tag) == "name":
                        author_name = "".join(sub.itertext()).strip()
                        if author_name:
                            break
            elif lname == "category":
                label = str(child.attrib.get("label") or child.attrib.get("term") or "").strip()
                if label:
                    raw_genres.append(label)
            elif lname == "language" and not lang:
                lang = normalize_lang_code(txt)
            elif lname == "publisher" and not publisher:
                publisher = txt
            elif lname in ("issued", "date", "published") and not year:
                m_yr = re.search(r"\b((?:1[5-9]|20)\d{2})\b", txt)
                if m_yr:
                    year = m_yr.group(1)
            elif lname == "identifier" and not isbn:
                cleaned_id = re.sub(r"^urn:isbn:", "", txt, flags=re.IGNORECASE).strip()
                if normalize_isbn(cleaned_id):
                    isbn = cleaned_id
            elif lname in ("content", "summary"):
                cleaned = clean_annotation_text(txt)
                if cleaned and (not annotation or lname == "content"):
                    annotation = cleaned
            elif lname == "link":
                rel = str(child.attrib.get("rel") or "").strip().lower()
                href = _resolve_opds_url(child.attrib.get("href"), base_url)
                ltype = str(child.attrib.get("type") or "").strip().lower()
                if not href:
                    continue
                if "opds-spec.org/acquisition" in rel:
                    has_acquisition = True
                if rel.endswith("/image") or rel == "x-stanza-cover-image":
                    if href not in full_covers:
                        full_covers.append(href)
                elif rel.endswith("/image/thumbnail") or rel == "x-stanza-cover-image-thumbnail":
                    if href not in thumb_covers:
                        thumb_covers.append(href)
                elif rel == "alternate" and not source_url:
                    if "html" in ltype or not ltype:
                        source_url = href

        if not title:
            return None
        # Пропускаем чисто навигационные узлы каталога
        if not (author_name or full_covers or thumb_covers or has_acquisition or annotation or isbn):
            return None

        first, mid, last = split_author_name(author_name)
        cover_urls = full_covers + [u for u in thumb_covers if u not in full_covers]

        return BookMetadataCandidate(
            provider=self.provider_id,
            provider_id=entry_id,
            source_url=source_url,
            title=title,
            first=first,
            last=last,
            mid=mid,
            genres=map_external_genres_to_fb2(raw_genres),
            lang=lang,
            annotation=annotation,
            publisher=publisher,
            isbn=isbn,
            year=year,
            cover_urls=cover_urls[:4],
        )
