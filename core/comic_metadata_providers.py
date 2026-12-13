"""Онлайн-провайдеры метаданных и обложек для комиксов и манги (MangaDex, AniList, ComicVine, Metron)."""

import sys

from core.logger import get_logger
from core.metadata_models import (
    DEFAULT_TIMEOUT_SEC,
    BookMetadataCandidate,
    _basic_auth_header,
    _https_url,
    _normalize_num_token,
    _to_https_url,
    clean_annotation_text,
    map_external_genres_to_fb2,
    normalize_lang_code,
    parse_comic_query,
    split_author_name,
)

logger = get_logger("metadata_lookup")


def _call_http_get_json(*args, **kwargs):
    """Вызывает _http_get_json через фасад core.metadata_lookup для совместимости с monkeypatch."""
    facade = sys.modules.get("core.metadata_lookup")
    if facade is None:
        import core.metadata_lookup as facade
    return facade._http_get_json(*args, **kwargs)


def _call_http_post_json(*args, **kwargs):
    """Вызывает _http_post_json через фасад core.metadata_lookup для совместимости с monkeypatch."""
    facade = sys.modules.get("core.metadata_lookup")
    if facade is None:
        import core.metadata_lookup as facade
    return facade._http_post_json(*args, **kwargs)


def _pick_localized_text(mapping, preferred=("ru", "en", "ja-ro", "ja")):
    if not isinstance(mapping, dict):
        return ""
    for lang_key in preferred:
        val = str(mapping.get(lang_key) or "").strip()
        if val:
            return val
    for val in mapping.values():
        cleaned = str(val or "").strip()
        if cleaned:
            return cleaned
    return ""


class MangaDexProvider:
    """Публичный REST API MangaDex (api.mangadex.org) — без API-ключа, с обложками по томам."""

    provider_id = "mangadex"
    API_HOST = "api.mangadex.org"
    UPLOADS_HOST = "uploads.mangadex.org"
    WEB_HOST = "mangadex.org"

    def search(
        self,
        title="",
        author="",
        isbn="",
        series="",
        num="",
        limit=4,
        timeout=DEFAULT_TIMEOUT_SEC,
        cancel_event=None,
    ):
        series_name, vol_num, _year = parse_comic_query(title=title, series=series, num=num)
        query = series_name or str(title or "").strip()
        if not query:
            return []

        params = [
            ("title", query),
            ("limit", str(max(1, min(limit, 8)))),
            ("includes[]", "author"),
            ("includes[]", "artist"),
            ("includes[]", "cover_art"),
            ("order[relevance]", "desc"),
        ]
        url = _https_url(self.API_HOST, "/manga", params)
        data = _call_http_get_json(url, timeout=timeout)
        items = data.get("data") if isinstance(data, dict) else []
        if not isinstance(items, list):
            return []

        candidates = []
        for idx, item in enumerate(items[:limit]):
            if cancel_event is not None and cancel_event.is_set():
                break
            if not isinstance(item, dict):
                continue
            cand = self._parse_manga_item(item, requested_num=vol_num)
            if cand is None:
                continue
            if idx == 0 and cand.provider_id:
                self._enrich_volume_covers(cand, requested_num=vol_num, timeout=timeout, cancel_event=cancel_event)
            candidates.append(cand)
        return candidates

    def _parse_manga_item(self, item, requested_num=""):
        manga_id = str(item.get("id") or "").strip()
        attrs = item.get("attributes")
        if not manga_id or not isinstance(attrs, dict):
            return None

        title_map = attrs.get("title") if isinstance(attrs.get("title"), dict) else {}
        alt_titles = attrs.get("altTitles") if isinstance(attrs.get("altTitles"), list) else []
        merged_titles = dict(title_map)
        for alt in alt_titles:
            if isinstance(alt, dict):
                for k, v in alt.items():
                    if k not in merged_titles and str(v or "").strip():
                        merged_titles[k] = v

        display_title = _pick_localized_text(merged_titles, ("ru", "en", "ja-ro", "ja"))
        if not display_title:
            return None

        desc_map = attrs.get("description") if isinstance(attrs.get("description"), dict) else {}
        annotation = clean_annotation_text(_pick_localized_text(desc_map, ("ru", "en")))

        orig_lang = normalize_lang_code(attrs.get("originalLanguage") or "")
        manga_flag = "YesAndRightToLeft" if orig_lang == "ja" else ""

        raw_genres = []
        for tag in (attrs.get("tags") or []):
            if not isinstance(tag, dict):
                continue
            t_attrs = tag.get("attributes")
            if isinstance(t_attrs, dict):
                t_name = _pick_localized_text(t_attrs.get("name"), ("en", "ru"))
                if t_name:
                    raw_genres.append(t_name)

        author_name = ""
        cover_urls = []
        for rel in (item.get("relationships") or []):
            if not isinstance(rel, dict):
                continue
            rtype = str(rel.get("type") or "").lower()
            rattrs = rel.get("attributes") if isinstance(rel.get("attributes"), dict) else {}
            if rtype == "author" and not author_name:
                author_name = str(rattrs.get("name") or "").strip()
            elif rtype == "artist" and not author_name:
                author_name = str(rattrs.get("name") or "").strip()
            elif rtype == "cover_art":
                fname = str(rattrs.get("fileName") or "").strip()
                if fname:
                    cov_url = _https_url(self.UPLOADS_HOST, f"/covers/{manga_id}/{fname}.512.jpg")
                    if cov_url not in cover_urls:
                        cover_urls.append(cov_url)

        first, mid, last = split_author_name(author_name)
        year = str(attrs.get("year") or "").strip()
        full_title = f"{display_title} (Vol. {requested_num})" if requested_num else display_title

        return BookMetadataCandidate(
            provider=self.provider_id,
            provider_id=manga_id,
            source_url=_https_url(self.WEB_HOST, f"/title/{manga_id}"),
            title=full_title,
            first=first,
            last=last,
            mid=mid,
            series=display_title,
            num=requested_num,
            genres=map_external_genres_to_fb2(raw_genres),
            lang="ru" if str(desc_map.get("ru") or "").strip() else (orig_lang or "en"),
            annotation=annotation,
            year=year if year.isdigit() else "",
            manga=manga_flag,
            cover_urls=cover_urls,
        )

    def _enrich_volume_covers(self, cand, requested_num="", timeout=DEFAULT_TIMEOUT_SEC, cancel_event=None):
        if cancel_event is not None and cancel_event.is_set():
            return
        try:
            params = [
                ("manga[]", cand.provider_id),
                ("limit", "10"),
                ("order[volume]", "asc"),
            ]
            url = _https_url(self.API_HOST, "/cover", params)
            data = _call_http_get_json(url, timeout=timeout)
            items = data.get("data") if isinstance(data, dict) else []
            if not isinstance(items, list):
                return
            matched = []
            other = []
            norm_req = _normalize_num_token(requested_num)
            for cov in items:
                if not isinstance(cov, dict):
                    continue
                cattrs = cov.get("attributes") if isinstance(cov.get("attributes"), dict) else {}
                fname = str(cattrs.get("fileName") or "").strip()
                if not fname:
                    continue
                cov_url = _https_url(self.UPLOADS_HOST, f"/covers/{cand.provider_id}/{fname}.512.jpg")
                c_vol = _normalize_num_token(cattrs.get("volume") or "")
                if norm_req and c_vol == norm_req:
                    if cov_url not in matched:
                        matched.append(cov_url)
                elif cov_url not in other:
                    other.append(cov_url)
            combined = matched + other + list(cand.cover_urls)
            deduped = []
            for cu in combined:
                if cu and cu not in deduped:
                    deduped.append(cu)
                if len(deduped) >= 4:
                    break
            cand.cover_urls = deduped
        except Exception as e:
            logger.debug("MangaDex volume covers skipped (%s): %s", cand.provider_id, e)


class AniListProvider:
    """Публичный GraphQL API AniList (graphql.anilist.co) — манга и манхва без ключа."""

    provider_id = "anilist"
    API_URL = "https://graphql.anilist.co"

    _QUERY = """
    query ($search: String, $perPage: Int) {
      Page(page: 1, perPage: $perPage) {
        media(search: $search, type: MANGA, sort: SEARCH_MATCH) {
          id
          siteUrl
          title { romaji english native }
          description(asHtml: false)
          startDate { year }
          genres
          countryOfOrigin
          coverImage { extraLarge large }
          staff(perPage: 4, sort: RELEVANCE) {
            edges {
              role
              node { name { full } }
            }
          }
        }
      }
    }
    """

    def search(
        self,
        title="",
        author="",
        isbn="",
        series="",
        num="",
        limit=4,
        timeout=DEFAULT_TIMEOUT_SEC,
        cancel_event=None,
    ):
        series_name, vol_num, _year = parse_comic_query(title=title, series=series, num=num)
        query = series_name or str(title or "").strip()
        if not query:
            return []

        payload = {
            "query": self._QUERY,
            "variables": {"search": query, "perPage": max(1, min(limit, 8))},
        }
        data = _call_http_post_json(self.API_URL, payload, timeout=timeout)
        page = (data.get("data") or {}).get("Page") if isinstance(data, dict) else {}
        items = page.get("media") if isinstance(page, dict) else []
        if not isinstance(items, list):
            return []

        candidates = []
        for item in items[:limit]:
            if cancel_event is not None and cancel_event.is_set():
                break
            if not isinstance(item, dict):
                continue
            cand = self._parse_media(item, requested_num=vol_num)
            if cand is not None:
                candidates.append(cand)
        return candidates

    def _parse_media(self, item, requested_num=""):
        titles = item.get("title") if isinstance(item.get("title"), dict) else {}
        display_title = str(
            titles.get("english") or titles.get("romaji") or titles.get("native") or ""
        ).strip()
        if not display_title:
            return None

        author_name = ""
        fallback_staff = ""
        staff = item.get("staff") if isinstance(item.get("staff"), dict) else {}
        for edge in (staff.get("edges") or []):
            if not isinstance(edge, dict):
                continue
            role = str(edge.get("role") or "").lower()
            node = edge.get("node") if isinstance(edge.get("node"), dict) else {}
            name_obj = node.get("name") if isinstance(node.get("name"), dict) else {}
            full_name = str(name_obj.get("full") or "").strip()
            if not full_name:
                continue
            if not fallback_staff:
                fallback_staff = full_name
            if any(kw in role for kw in ("story", "original creator", "author", "writer")):
                author_name = full_name
                break
        first, mid, last = split_author_name(author_name or fallback_staff)

        country = str(item.get("countryOfOrigin") or "").strip().upper()
        lang = {"JP": "ja", "KR": "ko", "CN": "zh", "TW": "zh"}.get(country, "en")
        manga_flag = "YesAndRightToLeft" if country == "JP" else ""

        start_date = item.get("startDate") if isinstance(item.get("startDate"), dict) else {}
        year_val = start_date.get("year")
        year = str(year_val).strip() if year_val else ""

        cover_urls = []
        cov_img = item.get("coverImage") if isinstance(item.get("coverImage"), dict) else {}
        for k in ("extraLarge", "large"):
            cu = _to_https_url(cov_img.get(k))
            if cu and cu not in cover_urls:
                cover_urls.append(cu)

        raw_genres = item.get("genres") if isinstance(item.get("genres"), list) else []
        full_title = f"{display_title} (Vol. {requested_num})" if requested_num else display_title

        return BookMetadataCandidate(
            provider=self.provider_id,
            provider_id=str(item.get("id") or ""),
            source_url=_to_https_url(item.get("siteUrl")),
            title=full_title,
            first=first,
            last=last,
            mid=mid,
            series=display_title,
            num=requested_num,
            genres=map_external_genres_to_fb2(raw_genres),
            lang=lang,
            annotation=clean_annotation_text(item.get("description") or ""),
            year=year,
            manga=manga_flag,
            cover_urls=cover_urls,
        )


def _extract_comicvine_covers(image_obj):
    urls = []
    if not isinstance(image_obj, dict):
        return urls
    for key in ("super_url", "medium_url", "original_url"):
        cu = _to_https_url(image_obj.get(key))
        if cu and cu not in urls:
            urls.append(cu)
    return urls


def _pick_credit_person(credits_list, *, name_key="name", role_key="role"):
    if not isinstance(credits_list, list):
        return ""
    writer = ""
    artist = ""
    fallback = ""
    for entry in credits_list:
        if not isinstance(entry, dict):
            continue
        name = str(entry.get(name_key) or "").strip()
        if not name:
            continue
        if not fallback:
            fallback = name
        raw_role = entry.get(role_key)
        if isinstance(raw_role, list):
            role_txt = " ".join(
                str(r.get("name") if isinstance(r, dict) else r or "").lower() for r in raw_role
            )
        else:
            role_txt = str(raw_role or "").lower()
        if not writer and any(kw in role_txt for kw in ("writer", "script", "story", "author")):
            writer = name
        elif not artist and any(kw in role_txt for kw in ("penciller", "penciler", "artist", "illustrator")):
            artist = name
    return writer or artist or fallback


class ComicVineProvider:
    """REST API ComicVine (comicvine.gamespot.com) — западные комиксы по бесплатному API-ключу."""

    provider_id = "comicvine"
    API_HOST = "comicvine.gamespot.com"

    def __init__(self, api_key=""):
        self.api_key = str(api_key or "").strip()

    def search(
        self,
        title="",
        author="",
        isbn="",
        series="",
        num="",
        limit=4,
        timeout=DEFAULT_TIMEOUT_SEC,
        cancel_event=None,
    ):
        if not self.api_key:
            return []
        series_name, vol_num, _year = parse_comic_query(title=title, series=series, num=num)
        query = series_name or str(title or "").strip()
        if not query:
            return []

        params = [
            ("api_key", self.api_key),
            ("format", "json"),
            ("resources", "volume"),
            ("query", query),
            ("limit", str(max(1, min(limit, 8)))),
            ("field_list", "id,name,start_year,publisher,deck,description,image,site_detail_url,count_of_issues"),
        ]
        url = _https_url(self.API_HOST, "/api/search/", params)
        data = _call_http_get_json(url, timeout=timeout)
        if not isinstance(data, dict):
            return []
        if data.get("status_code") not in (None, 1):
            raise RuntimeError(f"ComicVine API error: {data.get('error') or data.get('status_code')}")
        items = data.get("results")
        if not isinstance(items, list):
            return []

        candidates = []
        for idx, vol in enumerate(items[:limit]):
            if cancel_event is not None and cancel_event.is_set():
                break
            if not isinstance(vol, dict):
                continue
            cand = self._parse_volume(vol, requested_num=vol_num)
            if cand is None:
                continue
            if idx == 0 and vol_num and cand.provider_id:
                self._enrich_issue(cand, vol_num, timeout=timeout, cancel_event=cancel_event)
            candidates.append(cand)
        return candidates

    def _parse_volume(self, vol, requested_num=""):
        vol_name = str(vol.get("name") or "").strip()
        if not vol_name:
            return None
        vol_id = str(vol.get("id") or "").strip()
        pub = vol.get("publisher") if isinstance(vol.get("publisher"), dict) else {}
        publisher = str(pub.get("name") or "").strip()
        year_raw = str(vol.get("start_year") or "").strip()
        year = year_raw[:4] if len(year_raw) >= 4 and year_raw[:4].isdigit() else ""
        raw_desc = vol.get("deck") or vol.get("description") or ""
        cover_urls = _extract_comicvine_covers(vol.get("image"))
        full_title = f"{vol_name} #{requested_num}" if requested_num else vol_name

        return BookMetadataCandidate(
            provider=self.provider_id,
            provider_id=vol_id,
            source_url=_to_https_url(vol.get("site_detail_url")),
            title=full_title,
            series=vol_name,
            num=requested_num,
            lang="en",
            annotation=clean_annotation_text(raw_desc),
            publisher=publisher,
            year=year,
            cover_urls=cover_urls,
        )

    def _enrich_issue(self, cand, vol_num, timeout=DEFAULT_TIMEOUT_SEC, cancel_event=None):
        if cancel_event is not None and cancel_event.is_set():
            return
        try:
            params = [
                ("api_key", self.api_key),
                ("format", "json"),
                ("filter", f"volume:{cand.provider_id},issue_number:{vol_num}"),
                ("limit", "3"),
                ("field_list", "id,name,issue_number,cover_date,deck,description,image,site_detail_url,person_credits"),
            ]
            url = _https_url(self.API_HOST, "/api/issues/", params)
            data = _call_http_get_json(url, timeout=timeout)
            if not isinstance(data, dict) or data.get("status_code") not in (None, 1):
                return
            issues = data.get("results")
            if not isinstance(issues, list) or not issues:
                return
            issue = issues[0] if isinstance(issues[0], dict) else None
            if not issue:
                return

            issue_name = str(issue.get("name") or "").strip()
            if issue_name:
                cand.title = f"{cand.series} #{vol_num}: {issue_name}"
            issue_url = _to_https_url(issue.get("site_detail_url"))
            if issue_url:
                cand.source_url = issue_url
            cover_date = str(issue.get("cover_date") or "").strip()
            if len(cover_date) >= 4 and cover_date[:4].isdigit():
                cand.year = cover_date[:4]
            issue_desc = clean_annotation_text(issue.get("deck") or issue.get("description") or "")
            if issue_desc:
                cand.annotation = issue_desc
            creator = _pick_credit_person(issue.get("person_credits"))
            if creator:
                first, mid, last = split_author_name(creator)
                cand.first, cand.mid, cand.last = first, mid, last
            issue_covers = _extract_comicvine_covers(issue.get("image"))
            if issue_covers:
                merged = []
                for cu in issue_covers + list(cand.cover_urls):
                    if cu and cu not in merged:
                        merged.append(cu)
                cand.cover_urls = merged[:4]
        except Exception as e:
            logger.debug("ComicVine issue lookup skipped (%s #%s): %s", cand.provider_id, vol_num, e)


class MetronProvider:
    """REST API Metron (metron.cloud) — структурированные метаданные комиксов (HTTP Basic Auth)."""

    provider_id = "metron"
    API_HOST = "metron.cloud"

    def __init__(self, username="", password=""):
        self.username = str(username or "").strip()
        self.password = str(password or "")

    def search(
        self,
        title="",
        author="",
        isbn="",
        series="",
        num="",
        limit=4,
        timeout=DEFAULT_TIMEOUT_SEC,
        cancel_event=None,
    ):
        if not self.username or not self.password:
            return []
        series_name, vol_num, _year = parse_comic_query(title=title, series=series, num=num)
        query = series_name or str(title or "").strip()
        if not query:
            return []

        headers = _basic_auth_header(self.username, self.password)
        candidates = []
        if vol_num:
            candidates = self._search_issues(query, vol_num, limit, timeout, headers, cancel_event)
        if not candidates and not (cancel_event is not None and cancel_event.is_set()):
            candidates = self._search_series(query, vol_num, limit, timeout, headers, cancel_event)
        return candidates

    def _search_issues(self, query, vol_num, limit, timeout, headers, cancel_event):
        url = _https_url(self.API_HOST, "/api/issue/", [("series_name", query), ("number", vol_num)])
        data = _call_http_get_json(url, timeout=timeout, headers=headers)
        items = data.get("results") if isinstance(data, dict) else []
        if not isinstance(items, list):
            return []

        candidates = []
        for idx, item in enumerate(items[:limit]):
            if cancel_event is not None and cancel_event.is_set():
                break
            if not isinstance(item, dict):
                continue
            cand = self._parse_issue_item(item, fallback_num=vol_num)
            if cand is None:
                continue
            if idx == 0 and cand.provider_id:
                self._enrich_issue_detail(cand, timeout=timeout, headers=headers, cancel_event=cancel_event)
            candidates.append(cand)
        return candidates

    def _parse_issue_item(self, item, fallback_num=""):
        issue_id = str(item.get("id") or "").strip()
        series_obj = item.get("series") if isinstance(item.get("series"), dict) else {}
        series_name = str(series_obj.get("name") or item.get("series_name") or "").strip()
        num_val = _normalize_num_token(item.get("number") or fallback_num)
        issue_name = str(item.get("issue") or "").strip()
        if not issue_name and series_name:
            issue_name = f"{series_name} #{num_val}" if num_val else series_name
        if not issue_name:
            return None

        cover_date = str(item.get("cover_date") or "").strip()
        year = cover_date[:4] if len(cover_date) >= 4 and cover_date[:4].isdigit() else ""
        cover_urls = []
        cov = _to_https_url(item.get("image"))
        if cov:
            cover_urls.append(cov)
        src_url = _to_https_url(item.get("resource_url")) or (
            _https_url(self.API_HOST, f"/issue/{issue_id}/") if issue_id else ""
        )

        return BookMetadataCandidate(
            provider=self.provider_id,
            provider_id=issue_id,
            source_url=src_url,
            title=issue_name,
            series=series_name,
            num=num_val,
            lang="en",
            year=year,
            cover_urls=cover_urls,
        )

    def _enrich_issue_detail(self, cand, timeout=DEFAULT_TIMEOUT_SEC, headers=None, cancel_event=None):
        if cancel_event is not None and cancel_event.is_set():
            return
        try:
            url = _https_url(self.API_HOST, f"/api/issue/{cand.provider_id}/")
            detail = _call_http_get_json(url, timeout=timeout, headers=headers)
            if not isinstance(detail, dict):
                return
            desc = clean_annotation_text(detail.get("desc") or "")
            if desc:
                cand.annotation = desc
            pub = detail.get("publisher") if isinstance(detail.get("publisher"), dict) else {}
            pub_name = str(pub.get("name") or "").strip()
            if pub_name:
                cand.publisher = pub_name
            isbn = str(detail.get("isbn") or "").strip()
            if isbn:
                cand.isbn = isbn
            src_url = _to_https_url(detail.get("resource_url"))
            if src_url:
                cand.source_url = src_url
            cov = _to_https_url(detail.get("image"))
            if cov and cov not in cand.cover_urls:
                cand.cover_urls.insert(0, cov)
            creator = _pick_credit_person(detail.get("credits"), name_key="creator", role_key="role")
            if creator:
                first, mid, last = split_author_name(creator)
                cand.first, cand.mid, cand.last = first, mid, last
            raw_genres = []
            for g in (detail.get("genres") or []):
                if isinstance(g, dict) and g.get("name"):
                    raw_genres.append(str(g["name"]).strip())
                elif isinstance(g, str) and g.strip():
                    raw_genres.append(g.strip())
            if raw_genres:
                cand.genres = map_external_genres_to_fb2(raw_genres)
        except Exception as e:
            logger.debug("Metron issue detail skipped (%s): %s", cand.provider_id, e)

    def _search_series(self, query, vol_num, limit, timeout, headers, cancel_event):
        url = _https_url(self.API_HOST, "/api/series/", [("name", query)])
        data = _call_http_get_json(url, timeout=timeout, headers=headers)
        items = data.get("results") if isinstance(data, dict) else []
        if not isinstance(items, list):
            return []

        candidates = []
        for item in items[:limit]:
            if cancel_event is not None and cancel_event.is_set():
                break
            if not isinstance(item, dict):
                continue
            sid = str(item.get("id") or "").strip()
            name = str(item.get("series") or item.get("name") or "").strip()
            if not name:
                continue
            pub = item.get("publisher") if isinstance(item.get("publisher"), dict) else {}
            publisher = str(pub.get("name") or "").strip()
            year_raw = str(item.get("year_began") or "").strip()
            year = year_raw[:4] if len(year_raw) >= 4 and year_raw[:4].isdigit() else ""
            src_url = _to_https_url(item.get("resource_url")) or (
                _https_url(self.API_HOST, f"/series/{sid}/") if sid else ""
            )
            full_title = f"{name} #{vol_num}" if vol_num else name
            candidates.append(
                BookMetadataCandidate(
                    provider=self.provider_id,
                    provider_id=sid,
                    source_url=src_url,
                    title=full_title,
                    series=name,
                    num=vol_num,
                    lang="en",
                    publisher=publisher,
                    year=year,
                )
            )
        return candidates
