"""Разбор JSON-ответов API Литрес: книги, файлы, страницы каталога, ошибки и диагностика."""

from __future__ import annotations

import json
import urllib.parse
from typing import Any

from core.metadata_lookup import (
    clean_annotation_text,
    map_external_genres_to_fb2,
    normalize_lang_code,
)
from core.online_libraries.litres_utils import (
    _DIAG_SAFE_FILE_KEYS,
    _FILE_CONTAINER_KEYS,
    _FILE_LEAF_HINT_KEYS,
    _YEAR_RE,
    _detect_litres_media_type,
    _extract_scalar_str,
    _is_file_drm,
    _normalize_litres_format,
)
from core.online_libraries.models import RemoteBook


class _LitresParserMixin:
    """Миксин разбора JSON-ответов API Литрес для LitresLibraryProvider."""

    @staticmethod
    def _extract_litres_error_detail(raw_body: str) -> str:
        """Извлекает читаемое сообщение об ошибке из JSON-ответа API Литрес."""
        if not raw_body:
            return ""
        try:
            parsed = json.loads(raw_body)
        except Exception:
            return ""
        if not isinstance(parsed, dict):
            return ""
        err = parsed.get("error")
        if isinstance(err, dict):
            for key in ("error_message", "title", "message", "detail"):
                val = str(err.get(key) or "").strip()
                if val:
                    return val[:200]
        elif isinstance(err, str) and err.strip():
            return err.strip()[:200]
        for key in ("message", "detail", "title"):
            val = str(parsed.get(key) or "").strip()
            if val:
                return val[:200]
        return ""

    def _parse_art_files(
        self,
        art_id: str,
        raw_files: Any,
        art: dict[str, Any],
    ) -> tuple[list[str], dict[str, str], int, bool, dict[str, str]]:
        """Разбирает список файлов книги Литрес; DRM-файлы помечает и не включает в скачивание."""
        available_formats: list[str] = []
        download_urls: dict[str, str] = {}
        file_ids: dict[str, str] = {}
        size_bytes = 0
        has_drm_file = False

        art_drm_flag = bool(
            art.get("is_drm") is True
            or art.get("only_online") is True
            or art.get("is_available_for_download") is False
            or art.get("can_download") is False
        )

        has_explicit_empty_files = isinstance(raw_files, list) and not raw_files
        files_list = raw_files if isinstance(raw_files, list) else []
        for fobj in files_list:
            if not isinstance(fobj, dict):
                continue
            if _is_file_drm(fobj):
                has_drm_file = True
                continue
            mime = _extract_scalar_str(fobj.get("mime_type") or fobj.get("mime"))
            fname = _extract_scalar_str(fobj.get("filename") or fobj.get("file_name") or fobj.get("name"))
            fmt = ""
            for fmt_key in (
                "encoding_type",
                "file_type",
                "extension",
                "ext",
                "type",
                "format",
                "title",
                "label",
                "_format_hint",
            ):
                cand = _extract_scalar_str(fobj.get(fmt_key))
                if not cand:
                    continue
                fmt = _normalize_litres_format(cand)
                if fmt:
                    break
            if not fmt:
                fmt = _normalize_litres_format("", mime=mime, filename=fname)
            if not fmt:
                continue

            fid = _extract_scalar_str(fobj.get("id") or fobj.get("file_id"))
            direct_url = ""
            for url_key in ("download_url", "download_link", "url", "link", "href", "file_url"):
                cand_u = _extract_scalar_str(fobj.get(url_key))
                if cand_u:
                    direct_url = cand_u
                    break
            dl_url = ""
            if direct_url:
                if direct_url.startswith(("/foundation/", "/api/")):
                    base_for_rel = self.api_base_url
                else:
                    base_for_rel = self.web_base_url
                dl_url = self._resolve_trusted_url(direct_url, base_for_rel)
            elif fid and art_id:
                dl_url = f"{self.api_base_url}/foundation/api/arts/{art_id}/files/{fid}/download"

            if not dl_url:
                continue
            if fmt not in download_urls:
                download_urls[fmt] = dl_url
                available_formats.append(fmt)
                if fid:
                    file_ids[fmt] = fid
                raw_size = fobj.get("size") or fobj.get("file_size") or 0
                try:
                    sz = int(raw_size or 0)
                except (TypeError, ValueError):
                    sz = 0
                if sz > 0 and not size_bytes:
                    size_bytes = sz

        is_drm_only = bool(
            (art_drm_flag or has_drm_file or has_explicit_empty_files) and not download_urls
        )
        return available_formats, download_urls, size_bytes, is_drm_only, file_ids

    def _parse_art_item(self, art: dict[str, Any]) -> RemoteBook | None:
        if not isinstance(art, dict):
            return None
        art_id = str(art.get("id") or art.get("art_id") or "").strip()
        title = str(art.get("title") or art.get("name") or "").strip()
        if not art_id or not title:
            return None

        authors: list[str] = []
        persons = art.get("persons")
        if isinstance(persons, list):
            for p in persons:
                if not isinstance(p, dict):
                    continue
                role = str(p.get("role") or "author").strip().lower()
                if role not in ("author", "authors", "writer", ""):
                    continue
                name = str(p.get("full_name") or p.get("name") or "").strip()
                if name and name not in authors:
                    authors.append(name)
            if not authors:
                for p in persons:
                    if isinstance(p, dict):
                        name = str(p.get("full_name") or p.get("name") or "").strip()
                        if name and name not in authors:
                            authors.append(name)
        elif isinstance(art.get("authors"), list):
            for a in art["authors"]:
                name = str(a.get("full_name") or a.get("name") if isinstance(a, dict) else a or "").strip()
                if name and name not in authors:
                    authors.append(name)

        series = ""
        series_index = ""
        raw_series = art.get("series")
        if isinstance(raw_series, list) and raw_series:
            first_ser = raw_series[0]
            if isinstance(first_ser, dict):
                series = str(first_ser.get("name") or first_ser.get("title") or "").strip()
                pos = first_ser.get("art_order")
                if pos is None:
                    pos = first_ser.get("number")
                if pos is None:
                    pos = first_ser.get("position")
                if pos is not None and str(pos).strip():
                    series_index = str(pos).strip()
            elif isinstance(first_ser, str):
                series = first_ser.strip()
        elif isinstance(raw_series, dict):
            series = str(raw_series.get("name") or raw_series.get("title") or "").strip()
            pos = raw_series.get("art_order") or raw_series.get("number") or raw_series.get("position")
            if pos is not None:
                series_index = str(pos).strip()

        raw_genres: list[str] = []
        for g in (art.get("genres") or ()):
            if isinstance(g, dict):
                label = str(g.get("name") or g.get("title") or g.get("slug") or "").strip()
                if label:
                    raw_genres.append(label)
            elif isinstance(g, str) and g.strip():
                raw_genres.append(g.strip())

        lang = normalize_lang_code(str(art.get("language_code") or art.get("lang") or ""))
        annotation = clean_annotation_text(str(art.get("annotation") or art.get("description") or ""))

        raw_cover = str(art.get("cover_url") or art.get("cover") or "").strip()
        cover_url = self._resolve_trusted_url(raw_cover, self.web_base_url) if raw_cover else ""

        year = ""
        for date_key in ("year", "date_written", "release_date", "published_at"):
            m_yr = _YEAR_RE.search(str(art.get(date_key) or ""))
            if m_yr:
                year = m_yr.group(1)
                break
        purchased_at = str(art.get("purchased_at") or art.get("date_purchased") or "").strip()

        available_formats, download_urls, size_bytes, is_drm_only, file_ids = self._parse_art_files(
            art_id,
            art.get("files") if art.get("files") is not None else art.get("available_files"),
            art,
        )
        media_type = _detect_litres_media_type(art, available_formats)

        extra = {
            "art_id": art_id,
            "art_type": art.get("art_type"),
            "file_ids": file_ids,
        }
        return RemoteBook(
            source_id=self.source.source_id,
            remote_id=art_id,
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
            is_drm_only=is_drm_only,
            size_bytes=size_bytes,
            purchased_at=purchased_at,
            year=year,
            extra_json=json.dumps(extra, ensure_ascii=False),
        )

    def _extract_arts_page(self, data: dict[str, Any]) -> tuple[list[dict[str, Any]], str, int | None, int]:
        """Извлекает список книг, next_url, next_offset и total из ответа /users/me/arts."""
        payload = data.get("payload") if isinstance(data.get("payload"), dict) else data
        raw_items = payload.get("data")
        if not isinstance(raw_items, list):
            raw_items = payload.get("arts") or payload.get("items") or []
        items = [x for x in raw_items if isinstance(x, dict)]

        pagination = payload.get("pagination")
        if not isinstance(pagination, dict):
            extra = payload.get("extra") if isinstance(payload.get("extra"), dict) else {}
            pagination = extra.get("pagination") if isinstance(extra.get("pagination"), dict) else {}

        next_page = str(pagination.get("next_page") or payload.get("next_page") or "").strip()
        next_offset_raw = pagination.get("next_offset")
        next_offset: int | None = None
        if isinstance(next_offset_raw, int) and next_offset_raw >= 0:
            next_offset = next_offset_raw
        elif isinstance(next_offset_raw, str) and next_offset_raw.isdigit():
            next_offset = int(next_offset_raw)

        total_raw = pagination.get("total_count") or pagination.get("total") or payload.get("total") or 0
        try:
            total = max(0, int(total_raw or 0))
        except (TypeError, ValueError):
            total = 0

        return items, next_page, next_offset, total

    @classmethod
    def _flatten_file_objects(
        cls,
        node: Any,
        *,
        depth: int = 0,
        format_hint: str = "",
    ) -> list[dict[str, Any]]:
        if depth > 4:
            return []
        if isinstance(node, list):
            out: list[dict[str, Any]] = []
            for item in node:
                out.extend(cls._flatten_file_objects(item, depth=depth + 1, format_hint=format_hint))
            return out
        if not isinstance(node, dict):
            return []

        nested_hits: list[dict[str, Any]] = []
        has_container_list = False
        for ckey in _FILE_CONTAINER_KEYS:
            val = node.get(ckey)
            if isinstance(val, list):
                has_container_list = True
                nested_hits.extend(cls._flatten_file_objects(val, depth=depth + 1, format_hint=format_hint))
            elif isinstance(val, dict):
                nested_hits.extend(cls._flatten_file_objects(val, depth=depth + 1, format_hint=format_hint))
        if has_container_list or nested_hits:
            return nested_hits

        if any(k in node for k in _FILE_LEAF_HINT_KEYS):
            if format_hint and "_format_hint" not in node:
                enriched = dict(node)
                enriched["_format_hint"] = format_hint
                return [enriched]
            return [node]

        out = []
        for k, v in node.items():
            if isinstance(v, (list, dict)):
                key_hint = _normalize_litres_format(str(k))
                out.extend(
                    cls._flatten_file_objects(
                        v,
                        depth=depth + 1,
                        format_hint=key_hint or format_hint,
                    )
                )
        return out

    @classmethod
    def _extract_file_objects_from_payload(
        cls,
        payload: Any,
    ) -> tuple[list[dict[str, Any]] | None, dict[str, Any]]:
        """Извлекает плоский список файлов из ответа /files, /files/grouped или карточки /arts/<id>."""
        if not isinstance(payload, dict):
            return None, {}
        inner = payload.get("data")
        art_meta: dict[str, Any] = inner if isinstance(inner, dict) else payload

        if isinstance(inner, list):
            if not inner:
                return [], {}
            flattened = cls._flatten_file_objects(inner)
            if flattened:
                return flattened, {}
            return [x for x in inner if isinstance(x, dict)] or None, {}

        if isinstance(inner, dict):
            for ckey in ("files", "available_files", "items", "file_list", "formats", "groups"):
                if isinstance(inner.get(ckey), list):
                    return cls._flatten_file_objects(inner[ckey]), art_meta
            collected = cls._flatten_file_objects(inner)
            if collected:
                return collected, art_meta

        if isinstance(payload.get("files"), list):
            return cls._flatten_file_objects(payload["files"]), art_meta
        return None, art_meta

    @staticmethod
    def _summarize_files_payload_for_log(url: str, payload: Any, raw_files: Any) -> str:
        path = urllib.parse.urlsplit(url).path or url
        top_keys = sorted(str(k) for k in payload.keys())[:10] if isinstance(payload, dict) else []
        inner = payload.get("data") if isinstance(payload, dict) else None
        if isinstance(inner, list):
            data_desc = f"list(len={len(inner)})"
        elif isinstance(inner, dict):
            data_desc = f"dict(keys={sorted(str(k) for k in inner.keys())[:10]})"
        else:
            data_desc = type(inner).__name__
        sample_items: list[dict[str, Any]] = []
        if isinstance(raw_files, list):
            for item in raw_files[:2]:
                if not isinstance(item, dict):
                    continue
                preview: dict[str, Any] = {"_keys": sorted(str(k) for k in item.keys())[:12]}
                for sk in _DIAG_SAFE_FILE_KEYS:
                    if sk in item and item[sk] is not None:
                        preview[sk] = str(item[sk])[:40]
                preview["_has_id"] = bool(item.get("id") or item.get("file_id"))
                preview["_has_url"] = bool(
                    any(item.get(uk) for uk in ("download_url", "download_link", "url", "link", "href", "file_url"))
                )
                sample_items.append(preview)
        count_desc = len(raw_files) if isinstance(raw_files, list) else None
        return f"{path}: payload_keys={top_keys}, data={data_desc}, extracted={count_desc}, sample={sample_items}"
