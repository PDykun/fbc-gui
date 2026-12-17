"""Headless-конвертер и E Ink-оптимизатор комиксов CBZ/CBR/PDF в Fixed-Layout EPUB/KEPUB и PDF."""

from __future__ import annotations

import datetime
import html
import io
import os
import tempfile
import uuid
import zipfile
from collections.abc import Mapping
from typing import Any

from core.comic_importer import (
    MAX_COMIC_ARCHIVE_TOTAL_BYTES,
    MAX_COMIC_COVER_BYTES,
    MAX_COMIC_XML_BYTES,
    _list_comic_image_entries,
    _select_comic_info_entry,
    parse_comic_info_xml,
)
from core.comic_layout import (
    ComicTransformConfig,
    build_comic_transform_config,
    fit_image_to_screen,
    normalize_comic_image_mode,
    remap_bookmarks,
    transform_comic_page,
    transform_comic_pages_sequence,
    trim_page_margins,
)
from core.fb2.common import (
    _DEST_MOVE_LOCK,
    FORMAT_EXT_MAP,
    HAS_PIL,
    ConversionCancelledError,
    Image,
)
from core.fb2.converter import _split_output_name
from core.fb2.organizer import _sanitize_fs_component
from core.fb2.templates import simulate_fbc_target
from core.fs_utils import atomic_replace
from core.image_optimizer import open_raster_image_safely
from core.logger import get_logger
from core.zip_security import ZipReadBudget, read_zip_entry_streaming, validate_zip_entries_count

logger = get_logger("comic_converter")

COMIC_CONVERTIBLE_FORMATS: tuple[str, ...] = ("epub2", "epub3", "kepub", "kepub3", "pdf")
_COMIC_EPUB_FORMATS = frozenset({"epub2", "epub3", "kepub", "kepub3"})
_MANGA_RTL_VALUES = frozenset({"yes", "yesandrighttoleft", "rtl", "true", "1"})

__all__ = [
    "COMIC_CONVERTIBLE_FORMATS",
    "convert_comic_file",
    "fit_image_to_screen",
    "is_comic_convertible_format",
    "resolve_comic_rtl",
    "trim_page_margins",
]


def is_comic_convertible_format(fmt: str | None) -> bool:
    """Возвращает True, если формат поддерживается встроенным конвертером комиксов CBZ."""
    return str(fmt or "").strip().lower() in COMIC_CONVERTIBLE_FORMATS


def resolve_comic_rtl(manga_tag: str | None, setting_mode: str | None = "auto") -> bool:
    """Определяет направление чтения справа налево (RTL) по настройке и тегу <Manga> из ComicInfo.xml."""
    mode = str(setting_mode or "auto").strip().lower()
    if mode == "rtl":
        return True
    if mode == "ltr":
        return False
    return str(manga_tag or "").strip().lower() in _MANGA_RTL_VALUES


def _normalize_image_mode(img):
    """Совместимая обёртка для приведения изображения к безопасному режиму RGB/L."""
    return normalize_comic_image_mode(img)


def _encode_jpeg_bytes(img, quality: int = 92) -> bytes:
    buf = io.BytesIO()
    q = max(40, min(100, int(quality)))
    img.save(buf, format="JPEG", quality=q, optimize=True)
    return buf.getvalue()


def _process_comic_page(
    raw_bytes: bytes,
    *,
    crop_margins: bool,
    fit_screen: bool,
    screen_width: int,
    screen_height: int,
    image_color_profile: str,
    jpeg_quality: int,
    custom_profile: Mapping[str, Any] | None,
    reduce_rainbow: str = "off",
) -> tuple[bytes, str, int, int]:
    """Обрабатывает одну страницу комикса без изменения числа страниц (совместимая обёртка)."""
    cfg = ComicTransformConfig(
        crop_margins=crop_margins,
        fit_screen=fit_screen,
        screen_width=screen_width,
        screen_height=screen_height,
        image_color_profile=image_color_profile,
        jpeg_quality=jpeg_quality,
        custom_profile=custom_profile,
        reduce_rainbow=reduce_rainbow,
    )
    return transform_comic_page(raw_bytes, cfg, is_cover=True)[0]


def _mime_to_ext(mime: str) -> str:
    low = str(mime or "").strip().lower()
    if "png" in low:
        return ".png"
    if "webp" in low:
        return ".webp"
    if "gif" in low:
        return ".gif"
    return ".jpg"


def _author_full_name(meta: Mapping[str, Any]) -> str:
    parts = [
        str(meta.get("first") or "").strip(),
        str(meta.get("mid") or "").strip(),
        str(meta.get("last") or "").strip(),
    ]
    return " ".join(p for p in parts if p)


def _build_fixed_layout_epub(
    pages: list[tuple[bytes | str, str, int, int]],
    meta: Mapping[str, Any],
    out_path: str,
    *,
    selected_format: str,
    rtl: bool = False,
    no_cover: bool = False,
    chapter_bookmarks: list[tuple[int, str]] | None = None,
) -> None:
    """Собирает валидный OCF Fixed-Layout EPUB 2/3 или KEPUB из обработанных страниц комикса."""
    is_epub2 = selected_format == "epub2"
    book_uuid = f"urn:uuid:{uuid.uuid4()}"
    title = str(meta.get("title") or "").strip() or "Comic"
    author = _author_full_name(meta)
    lang = str(meta.get("lang") or "ru").strip() or "ru"
    publisher = str(meta.get("publisher") or "").strip()
    annotation = str(meta.get("annotation") or "").strip()
    year = str(meta.get("year") or "").strip()
    series = str(meta.get("series") or "").strip()
    num = str(meta.get("num") or "").strip()
    genres = [str(g).strip() for g in (meta.get("genres") or []) if str(g).strip()]
    modified_iso = datetime.datetime.now(datetime.UTC).strftime("%Y-%m-%dT%H:%M:%SZ")

    first_w, first_h = pages[0][2], pages[0][3]
    progression = "rtl" if rtl else "ltr"

    container_xml = (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<container version="1.0" xmlns="urn:oasis:names:tc:opendocument:xmlns:container">\n'
        "  <rootfiles>\n"
        '    <rootfile full-path="OEBPS/content.opf" media-type="application/oebps-package+xml"/>\n'
        "  </rootfiles>\n"
        "</container>\n"
    )

    page_css = (
        "@page { margin: 0; padding: 0; }\n"
        "html, body { margin: 0; padding: 0; width: 100%; height: 100%; background: #ffffff; }\n"
        "svg { display: block; width: 100%; height: 100%; }\n"
    )

    manifest_items = [
        '    <item id="ncx" href="toc.ncx" media-type="application/x-dtbncx+xml"/>',
        '    <item id="css" href="styles/page.css" media-type="text/css"/>',
    ]
    if not is_epub2:
        manifest_items.append(
            '    <item id="nav" href="nav.xhtml" media-type="application/xhtml+xml" properties="nav"/>'
        )
    spine_items = []
    nav_links = []
    ncx_points = []
    xhtml_entries: list[tuple[str, str]] = []
    image_entries: list[tuple[str, bytes | str]] = []

    bookmark_map: dict[int, str] = {}
    for raw_idx, raw_lbl in (chapter_bookmarks or ()):
        try:
            pidx = int(raw_idx)
        except (TypeError, ValueError):
            continue
        lbl = str(raw_lbl or "").strip()
        if 0 <= pidx < len(pages) and lbl and pidx not in bookmark_map:
            bookmark_map[pidx] = lbl
    if not bookmark_map:
        bookmark_map[0] = title

    play_order = 0
    for idx, (img_bytes, img_mime, w, h) in enumerate(pages, start=1):
        ext = _mime_to_ext(img_mime)
        img_id = f"img_{idx:04d}"
        page_id = f"page_{idx:04d}"
        img_rel = f"images/{page_id}{ext}"
        xhtml_rel = f"xhtml/{page_id}.xhtml"

        cover_prop = ' properties="cover-image"' if (idx == 1 and not is_epub2 and not no_cover) else ""
        manifest_items.append(f'    <item id="{img_id}" href="{img_rel}" media-type="{img_mime}"{cover_prop}/>')
        svg_prop = ' properties="svg"' if not is_epub2 else ""
        manifest_items.append(
            f'    <item id="{page_id}" href="{xhtml_rel}" media-type="application/xhtml+xml"{svg_prop}/>'
        )
        spine_items.append(f'    <itemref idref="{page_id}"/>')

        chapter_label = bookmark_map.get(idx - 1)
        if chapter_label:
            play_order += 1
            nav_links.append(f'      <li><a href="{xhtml_rel}">{html.escape(chapter_label)}</a></li>')
            ncx_points.append(
                f'    <navPoint id="navPoint-{play_order}" playOrder="{play_order}">\n'
                f"      <navLabel><text>{html.escape(chapter_label)}</text></navLabel>\n"
                f'      <content src="{xhtml_rel}"/>\n'
                f"    </navPoint>"
            )

        xhtml_doc = (
            '<?xml version="1.0" encoding="UTF-8"?>\n'
            '<!DOCTYPE html>\n'
            '<html xmlns="http://www.w3.org/1999/xhtml" '
            'xmlns:epub="http://www.idpf.org/2007/ops" '
            'xmlns:xlink="http://www.w3.org/1999/xlink">\n'
            "<head>\n"
            f"  <title>{html.escape(title)} — {idx}</title>\n"
            f'  <meta name="viewport" content="width={w}, height={h}"/>\n'
            '  <link rel="stylesheet" type="text/css" href="../styles/page.css"/>\n'
            "</head>\n"
            "<body>\n"
            f'  <svg xmlns="http://www.w3.org/2000/svg" version="1.1" '
            f'width="100%" height="100%" viewBox="0 0 {w} {h}" preserveAspectRatio="xMidYMid meet">\n'
            f'    <image width="{w}" height="{h}" xlink:href="../{img_rel}"/>\n'
            "  </svg>\n"
            "</body>\n"
            "</html>\n"
        )
        xhtml_entries.append((f"OEBPS/{xhtml_rel}", xhtml_doc))
        image_entries.append((f"OEBPS/{img_rel}", img_bytes))

    meta_lines = [
        f'    <dc:identifier id="bookid">{html.escape(book_uuid)}</dc:identifier>',
        f"    <dc:title>{html.escape(title)}</dc:title>",
        f"    <dc:language>{html.escape(lang)}</dc:language>",
    ]
    if author:
        meta_lines.append(f"    <dc:creator>{html.escape(author)}</dc:creator>")
    if publisher:
        meta_lines.append(f"    <dc:publisher>{html.escape(publisher)}</dc:publisher>")
    if annotation:
        meta_lines.append(f"    <dc:description>{html.escape(annotation)}</dc:description>")
    if year:
        meta_lines.append(f"    <dc:date>{html.escape(year)}</dc:date>")
    for g in genres:
        meta_lines.append(f"    <dc:subject>{html.escape(g)}</dc:subject>")
    if not no_cover:
        meta_lines.append('    <meta name="cover" content="img_0001"/>')
    meta_lines.append('    <meta name="fixed-layout" content="true"/>')
    meta_lines.append(f'    <meta name="original-resolution" content="{first_w}x{first_h}"/>')
    if not is_epub2:
        meta_lines.append(f'    <meta property="dcterms:modified">{modified_iso}</meta>')
        meta_lines.append('    <meta property="rendition:layout">pre-paginated</meta>')
        meta_lines.append('    <meta property="rendition:orientation">auto</meta>')
        meta_lines.append('    <meta property="rendition:spread">auto</meta>')
        if series:
            meta_lines.append(f'    <meta property="belongs-to-collection" id="c01">{html.escape(series)}</meta>')
            meta_lines.append('    <meta refines="#c01" property="collection-type">series</meta>')
            if num:
                meta_lines.append(f'    <meta refines="#c01" property="group-position">{html.escape(num)}</meta>')

    pkg_version = "2.0" if is_epub2 else "3.0"
    pkg_prefix = "" if is_epub2 else ' prefix="rendition: http://www.idpf.org/vocab/rendition/#"'
    content_opf = (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        f'<package xmlns="http://www.idpf.org/2007/opf" version="{pkg_version}" '
        f'unique-identifier="bookid"{pkg_prefix}>\n'
        '  <metadata xmlns:dc="http://purl.org/dc/elements/1.1/" '
        'xmlns:opf="http://www.idpf.org/2007/opf">\n'
        + "\n".join(meta_lines)
        + "\n  </metadata>\n"
        "  <manifest>\n"
        + "\n".join(manifest_items)
        + "\n  </manifest>\n"
        f'  <spine toc="ncx" page-progression-direction="{progression}">\n'
        + "\n".join(spine_items)
        + "\n  </spine>\n"
        "</package>\n"
    )

    nav_xhtml = (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        "<!DOCTYPE html>\n"
        '<html xmlns="http://www.w3.org/1999/xhtml" xmlns:epub="http://www.idpf.org/2007/ops">\n'
        "<head>\n"
        f"  <title>{html.escape(title)}</title>\n"
        "</head>\n"
        "<body>\n"
        '  <nav epub:type="toc" id="toc">\n'
        f"    <h1>{html.escape(title)}</h1>\n"
        "    <ol>\n"
        + "\n".join(nav_links)
        + "\n    </ol>\n"
        "  </nav>\n"
        "</body>\n"
        "</html>\n"
    )

    toc_ncx = (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<ncx xmlns="http://www.daisy.org/z3986/2005/ncx/" version="2005-1">\n'
        "  <head>\n"
        f'    <meta name="dtb:uid" content="{html.escape(book_uuid)}"/>\n'
        '    <meta name="dtb:depth" content="1"/>\n'
        '    <meta name="dtb:totalPageCount" content="0"/>\n'
        '    <meta name="dtb:maxPageNumber" content="0"/>\n'
        "  </head>\n"
        f"  <docTitle><text>{html.escape(title)}</text></docTitle>\n"
        "  <navMap>\n"
        + "\n".join(ncx_points)
        + "\n  </navMap>\n"
        "</ncx>\n"
    )

    with zipfile.ZipFile(out_path, "w") as zf:
        zf.writestr("mimetype", b"application/epub+zip", compress_type=zipfile.ZIP_STORED)
        zf.writestr("META-INF/container.xml", container_xml.encode("utf-8"), compress_type=zipfile.ZIP_DEFLATED)
        zf.writestr("OEBPS/content.opf", content_opf.encode("utf-8"), compress_type=zipfile.ZIP_DEFLATED)
        zf.writestr("OEBPS/toc.ncx", toc_ncx.encode("utf-8"), compress_type=zipfile.ZIP_DEFLATED)
        if not is_epub2:
            zf.writestr("OEBPS/nav.xhtml", nav_xhtml.encode("utf-8"), compress_type=zipfile.ZIP_DEFLATED)
        zf.writestr("OEBPS/styles/page.css", page_css.encode("utf-8"), compress_type=zipfile.ZIP_DEFLATED)
        for path_in_zip, xhtml_text in xhtml_entries:
            zf.writestr(path_in_zip, xhtml_text.encode("utf-8"), compress_type=zipfile.ZIP_DEFLATED)
        for path_in_zip, img_data in image_entries:
            if isinstance(img_data, str):
                zf.write(img_data, path_in_zip, compress_type=zipfile.ZIP_STORED)
            else:
                zf.writestr(path_in_zip, img_data, compress_type=zipfile.ZIP_STORED)

    with zipfile.ZipFile(out_path, "r") as zcheck:
        bad = zcheck.testzip()
        if bad is not None:
            raise RuntimeError(f"Повреждённый элемент в собранном EPUB: {bad}")


def _pdf_utf16be_hex(text: str) -> bytes:
    """Кодирует Unicode-строку в PDF 1.4 UTF-16BE hex-литерал с BOM."""
    return b"<FEFF" + str(text).encode("utf-16-be").hex().upper().encode("ascii") + b">"


def _load_page_as_pdf_jpeg(img_src: bytes | str, mime: str) -> tuple[bytes, int, int, str]:
    """Загружает одну страницу комикса, сразу освобождая PIL.Image, и возвращает (jpeg_bytes, w, h, colorspace)."""
    if isinstance(img_src, str):
        im = Image.open(img_src)
        im.load()
    else:
        im = open_raster_image_safely(img_src, load=True)

    norm = None
    try:
        w, h = im.size
        orig_mode = im.mode
        orig_fmt = str(getattr(im, "format", "") or "").upper()
        is_progressive = bool(getattr(im, "info", {}).get("progressive"))
        mime_low = str(mime or "").strip().lower()

        if orig_fmt == "JPEG" and orig_mode in ("RGB", "L") and not is_progressive and (
            "jpeg" in mime_low or "jpg" in mime_low or not mime_low
        ):
            colorspace = "/DeviceGray" if orig_mode == "L" else "/DeviceRGB"
            if isinstance(img_src, str):
                with open(img_src, "rb") as raw_fh:
                    jpeg_bytes = raw_fh.read()
            else:
                jpeg_bytes = bytes(img_src)
            return jpeg_bytes, int(w), int(h), colorspace

        norm = _normalize_image_mode(im)
        colorspace = "/DeviceGray" if norm.mode == "L" else "/DeviceRGB"
        jpeg_bytes = _encode_jpeg_bytes(norm, quality=92)
        return jpeg_bytes, int(norm.size[0]), int(norm.size[1]), colorspace
    finally:
        if norm is not None and norm is not im:
            try:
                norm.close()
            except Exception:
                pass
        try:
            im.close()
        except Exception:
            pass


def _build_comic_pdf(
    pages: list[tuple[bytes | str, str, int, int]],
    meta: Mapping[str, Any],
    out_path: str,
    *,
    screen_dpi: int = 300,
) -> None:
    """Потоково собирает многостраничный PDF 1.4, держа в памяти не более одной страницы за раз."""
    if not HAS_PIL or Image is None:
        raise RuntimeError("Pillow недоступен для сборки PDF")
    if not pages:
        raise RuntimeError("Нет страниц для сборки PDF")

    dpi_val = max(72, min(600, int(screen_dpi or 300)))
    title = str(meta.get("title") or "").strip()
    author = _author_full_name(meta)

    page_count = len(pages)
    catalog_obj_id = 1
    pages_obj_id = 2
    info_obj_id = 3 + page_count * 3
    offsets: dict[int, int] = {}
    page_obj_ids: list[int] = []

    with open(out_path, "wb") as fh:
        fh.write(b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n")

        for idx, (img_src, mime, _w, _h) in enumerate(pages):
            jpeg_bytes, w, h, colorspace = _load_page_as_pdf_jpeg(img_src, mime)
            img_obj_id = 3 + idx * 3
            content_obj_id = 4 + idx * 3
            page_obj_id = 5 + idx * 3
            page_obj_ids.append(page_obj_id)

            w_pt = max(1.0, float(w) * 72.0 / float(dpi_val))
            h_pt = max(1.0, float(h) * 72.0 / float(dpi_val))

            offsets[img_obj_id] = fh.tell()
            fh.write(
                (
                    f"{img_obj_id} 0 obj\n"
                    f"<< /Type /XObject /Subtype /Image /Width {w} /Height {h} "
                    f"/ColorSpace {colorspace} /BitsPerComponent 8 /Filter /DCTDecode "
                    f"/Length {len(jpeg_bytes)} >>\n"
                    "stream\n"
                ).encode("ascii")
            )
            fh.write(jpeg_bytes)
            fh.write(b"\nendstream\nendobj\n")

            content_stream = f"q {w_pt:.2f} 0 0 {h_pt:.2f} 0 0 cm /Im0 Do Q\n".encode("ascii")
            offsets[content_obj_id] = fh.tell()
            fh.write(
                (
                    f"{content_obj_id} 0 obj\n"
                    f"<< /Length {len(content_stream)} >>\n"
                    "stream\n"
                ).encode("ascii")
            )
            fh.write(content_stream)
            fh.write(b"endstream\nendobj\n")

            offsets[page_obj_id] = fh.tell()
            fh.write(
                (
                    f"{page_obj_id} 0 obj\n"
                    f"<< /Type /Page /Parent {pages_obj_id} 0 R "
                    f"/MediaBox [0 0 {w_pt:.2f} {h_pt:.2f}] "
                    f"/Resources << /XObject << /Im0 {img_obj_id} 0 R >> >> "
                    f"/Contents {content_obj_id} 0 R >>\n"
                    "endobj\n"
                ).encode("ascii")
            )

        kids_str = " ".join(f"{pid} 0 R" for pid in page_obj_ids)
        offsets[pages_obj_id] = fh.tell()
        fh.write(
            (
                f"{pages_obj_id} 0 obj\n"
                f"<< /Type /Pages /Kids [{kids_str}] /Count {page_count} >>\n"
                "endobj\n"
            ).encode("ascii")
        )

        offsets[catalog_obj_id] = fh.tell()
        fh.write(
            (
                f"{catalog_obj_id} 0 obj\n"
                f"<< /Type /Catalog /Pages {pages_obj_id} 0 R >>\n"
                "endobj\n"
            ).encode("ascii")
        )

        info_parts = [b"/Producer (FBC GUI)"]
        if title:
            info_parts.append(b"/Title " + _pdf_utf16be_hex(title))
        if author:
            info_parts.append(b"/Author " + _pdf_utf16be_hex(author))
        offsets[info_obj_id] = fh.tell()
        fh.write(f"{info_obj_id} 0 obj\n<< ".encode("ascii"))
        fh.write(b" ".join(info_parts))
        fh.write(b" >>\nendobj\n")

        xref_offset = fh.tell()
        total_objs = info_obj_id + 1
        fh.write(f"xref\n0 {total_objs}\n".encode("ascii"))
        fh.write(b"0000000000 65535 f \n")
        for obj_id in range(1, total_objs):
            fh.write(f"{offsets[obj_id]:010d} 00000 n \n".encode("ascii"))

        fh.write(
            (
                "trailer\n"
                f"<< /Size {total_objs} /Root {catalog_obj_id} 0 R /Info {info_obj_id} 0 R >>\n"
                "startxref\n"
                f"{xref_offset}\n"
                "%%EOF\n"
            ).encode("ascii")
        )


def _resolve_comic_target_filename(
    data: Mapping[str, Any],
    selected_format: str,
    app_settings: Mapping[str, Any],
) -> str:
    meta = data.get("meta") if isinstance(data.get("meta"), Mapping) else {}
    fn_mode = app_settings.get("filename_mode", "default")
    fn_tokens = app_settings.get("filename_tokens")
    target_name = simulate_fbc_target(
        meta,
        selected_format,
        fn_mode,
        fn_tokens,
        source_name=data.get("display_name") or data.get("path"),
    )
    ext = FORMAT_EXT_MAP.get(selected_format, ".epub")
    stem, _ = _split_output_name(target_name)
    if not stem or stem == "book":
        src_path = str(data.get("path") or "")
        src_stem = os.path.splitext(os.path.basename(src_path))[0] if src_path else "comic"
        stem = src_stem or "comic"

    if str(app_settings.get("file_name_transliterate", "false")).strip().lower() == "true":
        from core.mtp.models import transliterate_cyrillic_variants

        variants = transliterate_cyrillic_variants(stem)
        if variants:
            stem = variants[0]

    safe_stem = _sanitize_fs_component(stem, fallback="comic", max_len=160)
    return f"{safe_stem}{ext}"


def convert_comic_file(
    data: Mapping[str, Any],
    dest_dir: str,
    selected_format: str,
    *,
    app_settings: Mapping[str, Any] | None = None,
    cancel_event=None,
    no_cover: bool = False,
    claimed_outputs: set[str] | None = None,
    image_color_profile: str = "none",
    jpeg_quality: int = 95,
    image_color_profile_custom: Mapping[str, Any] | None = None,
) -> list[str]:
    """Конвертирует CBZ-комикс в Fixed-Layout EPUB/KEPUB или PDF с E Ink-оптимизацией страниц."""
    if cancel_event is not None and cancel_event.is_set():
        raise ConversionCancelledError("Conversion cancelled")

    fmt = str(selected_format or "").strip().lower()
    if not is_comic_convertible_format(fmt):
        raise ValueError(f"Формат {selected_format} не поддерживается для конвертации комиксов CBZ")

    if not HAS_PIL or Image is None:
        raise RuntimeError("Pillow не установлен — конвертация комиксов CBZ недоступна")

    src_path = str(data.get("path") or "").strip()
    if not src_path or not os.path.isfile(src_path):
        raise FileNotFoundError(f"Файл комикса не найден: {src_path}")

    settings = app_settings or {}
    manga_mode = str(settings.get("comic_manga_rtl", "auto")).strip().lower()
    try:
        screen_dpi = int(settings.get("screen_dpi", "300"))
    except (TypeError, ValueError):
        screen_dpi = 300

    meta = dict(data.get("meta") or {})
    manga_tag = str(data.get("comic_manga") or "")
    cover_modified = bool(data.get("cover_modified", False))
    cover_bytes = data.get("cover_bytes") if cover_modified else None
    front_cover_idx = 0
    chapter_bookmarks: list[tuple[int, str]] = list(data.get("comic_bookmarks") or [])
    rtl = False
    source_to_output_index: dict[int, int] = {}

    tmp_cbz_from_cbr: str | None = None
    zip_source_path = src_path
    processed_pages: list[tuple[bytes | str, str, int, int]] = []
    os.makedirs(dest_dir, exist_ok=True)
    fd_tmp, tmp_dst = tempfile.mkstemp(prefix=".fbc_comic_", suffix=".tmp", dir=dest_dir)
    os.close(fd_tmp)
    try:
        with tempfile.TemporaryDirectory(prefix="fbc_comic_pages_") as pages_dir:
            try:
                if src_path.lower().endswith(".pdf"):
                    from core.comic_pdf import DEFAULT_PDF_RENDER_DPI, PdfComicReader

                    with PdfComicReader(src_path) as pdf_reader:
                        if not chapter_bookmarks and pdf_reader.bookmarks:
                            chapter_bookmarks = list(pdf_reader.bookmarks)
                        rtl = resolve_comic_rtl(manga_tag, manga_mode)
                        transform_cfg = build_comic_transform_config(
                            settings,
                            rtl=rtl,
                            image_color_profile=image_color_profile,
                            jpeg_quality=jpeg_quality,
                            custom_profile=image_color_profile_custom,
                        )
                        render_dpi = max(150, min(300, int(screen_dpi or DEFAULT_PDF_RENDER_DPI)))

                        def _iter_pdf_pages():
                            for idx in range(pdf_reader.page_count):
                                if cancel_event is not None and cancel_event.is_set():
                                    raise ConversionCancelledError("Conversion cancelled")
                                if idx == front_cover_idx and cover_bytes and not no_cover:
                                    yield idx, cover_bytes
                                else:
                                    yield idx, pdf_reader.render_page_bytes(
                                        idx,
                                        fmt="JPEG",
                                        quality=max(85, min(98, int(jpeg_quality or 92))),
                                        target_dpi=render_dpi,
                                    )

                        for src_indices, out_batch in transform_comic_pages_sequence(
                            _iter_pdf_pages(),
                            transform_cfg,
                            front_cover_idx=front_cover_idx,
                            cancel_event=cancel_event,
                        ):
                            first_out_idx = len(processed_pages)
                            for s_idx in src_indices:
                                source_to_output_index.setdefault(s_idx, first_out_idx)
                            for page_bytes, out_mime, w, h in out_batch:
                                out_num = len(processed_pages) + 1
                                page_fp = os.path.join(pages_dir, f"page_{out_num:05d}{_mime_to_ext(out_mime)}")
                                with open(page_fp, "wb") as pfh:
                                    pfh.write(page_bytes)
                                processed_pages.append((page_fp, out_mime, w, h))
                else:
                    if src_path.lower().endswith(".cbr"):
                        from core.comic_rar import convert_cbr_to_cbz, is_zip_renamed_as_cbr

                        if not is_zip_renamed_as_cbr(src_path):
                            fd_cbr, tmp_cbz_from_cbr = tempfile.mkstemp(prefix="fbc_cbr_src_", suffix=".cbz")
                            os.close(fd_cbr)
                            convert_cbr_to_cbz(src_path, tmp_cbz_from_cbr, overwrite=True, cancel_event=cancel_event)
                            zip_source_path = tmp_cbz_from_cbr

                    with zipfile.ZipFile(zip_source_path, "r") as zf:
                        infos = validate_zip_entries_count(zf)
                        max_entry = MAX_COMIC_COVER_BYTES * 4
                        budget = ZipReadBudget(
                            max_total_bytes=MAX_COMIC_ARCHIVE_TOTAL_BYTES,
                            max_entry_bytes=max_entry,
                        )
                        entries = _list_comic_image_entries(infos)
                        if not entries:
                            raise RuntimeError(
                                f"В архиве комикса не найдены изображения страниц: {os.path.basename(src_path)}"
                            )

                        ci_info = _select_comic_info_entry(infos)
                        if ci_info is not None:
                            try:
                                raw_xml = read_zip_entry_streaming(zf, ci_info, max_bytes=MAX_COMIC_XML_BYTES, budget=budget)
                                parsed = parse_comic_info_xml(raw_xml)
                                if not manga_tag:
                                    manga_tag = str(parsed.get("manga") or "")
                                fc_idx = parsed.get("front_cover_index")
                                if isinstance(fc_idx, int) and 0 <= fc_idx < len(entries):
                                    front_cover_idx = fc_idx
                                if not chapter_bookmarks and parsed.get("bookmarks"):
                                    chapter_bookmarks = list(parsed["bookmarks"])
                            except Exception as exc:
                                logger.debug("Пропущено чтение ComicInfo.xml при конвертации %s: %s", src_path, exc)

                        rtl = resolve_comic_rtl(manga_tag, manga_mode)
                        transform_cfg = build_comic_transform_config(
                            settings,
                            rtl=rtl,
                            image_color_profile=image_color_profile,
                            jpeg_quality=jpeg_quality,
                            custom_profile=image_color_profile_custom,
                        )

                        def _iter_raw_pages():
                            for idx, info in enumerate(entries):
                                if cancel_event is not None and cancel_event.is_set():
                                    raise ConversionCancelledError("Conversion cancelled")
                                if idx == front_cover_idx and cover_bytes and not no_cover:
                                    yield idx, cover_bytes
                                else:
                                    yield idx, read_zip_entry_streaming(zf, info, max_bytes=max_entry, budget=budget)

                        for src_indices, out_batch in transform_comic_pages_sequence(
                            _iter_raw_pages(),
                            transform_cfg,
                            front_cover_idx=front_cover_idx,
                            cancel_event=cancel_event,
                        ):
                            first_out_idx = len(processed_pages)
                            for s_idx in src_indices:
                                source_to_output_index.setdefault(s_idx, first_out_idx)
                            for page_bytes, out_mime, w, h in out_batch:
                                out_num = len(processed_pages) + 1
                                page_fp = os.path.join(pages_dir, f"page_{out_num:05d}{_mime_to_ext(out_mime)}")
                                with open(page_fp, "wb") as pfh:
                                    pfh.write(page_bytes)
                                processed_pages.append((page_fp, out_mime, w, h))
            finally:
                if tmp_cbz_from_cbr and os.path.exists(tmp_cbz_from_cbr):
                    try:
                        os.remove(tmp_cbz_from_cbr)
                    except OSError:
                        pass

            if cancel_event is not None and cancel_event.is_set():
                raise ConversionCancelledError("Conversion cancelled")

            remapped_bookmarks = remap_bookmarks(
                chapter_bookmarks,
                source_to_output_index,
                len(processed_pages),
            )
            target_filename = _resolve_comic_target_filename(data, fmt, settings)

            if fmt in _COMIC_EPUB_FORMATS:
                _build_fixed_layout_epub(
                    processed_pages,
                    meta,
                    tmp_dst,
                    selected_format=fmt,
                    rtl=rtl,
                    no_cover=no_cover,
                    chapter_bookmarks=remapped_bookmarks,
                )
            else:
                _build_comic_pdf(
                    processed_pages,
                    meta,
                    tmp_dst,
                    screen_dpi=screen_dpi,
                )

        if cancel_event is not None and cancel_event.is_set():
            raise ConversionCancelledError("Conversion cancelled")

        with _DEST_MOVE_LOCK:
            os.makedirs(dest_dir, exist_ok=True)
            dst_fp = os.path.join(dest_dir, target_filename)
            norm_src = os.path.normcase(os.path.abspath(src_path))
            stem, ext = _split_output_name(target_filename)
            norm_dst = os.path.normcase(os.path.abspath(dst_fp))
            suffix_n = 2
            while norm_dst == norm_src or (claimed_outputs is not None and norm_dst in claimed_outputs):
                dst_fp = os.path.join(dest_dir, f"{stem} ({suffix_n}){ext}")
                norm_dst = os.path.normcase(os.path.abspath(dst_fp))
                suffix_n += 1
            if claimed_outputs is not None:
                claimed_outputs.add(norm_dst)
            atomic_replace(tmp_dst, dst_fp)
        return [dst_fp]
    except Exception:
        if os.path.exists(tmp_dst):
            try:
                os.remove(tmp_dst)
            except OSError:
                pass
        raise
