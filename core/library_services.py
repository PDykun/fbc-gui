"""Чистая headless бизнес-логика локальной библиотеки INPX (без зависимостей от PyQt6)."""

from __future__ import annotations

import html
import os
import shutil
import tempfile
from collections import OrderedDict
from collections.abc import Callable, Mapping, Sequence
from typing import Any

from core.fb2_genres import get_genre_label
from core.fs_utils import atomic_replace
from core.library_models import (
    AuthorNode,
    BackupStats,
    BookNode,
    BookTreeViewModel,
    SeriesNode,
    SeriesProgress,
    ShelfMembership,
    TrackerFilter,
)
from core.library_ports import LibraryIndexPort, UserStatePort
from core.user_state import make_book_key

TrFn = Callable[..., str]


def format_book_size(size_bytes: Any) -> str:
    """Форматирует размер книги в человекочитаемый вид (B / KB / MB / GB)."""
    try:
        b = int(size_bytes or 0)
    except (TypeError, ValueError):
        b = 0
    if b <= 0:
        return "—"
    if b < 1024:
        return f"{b} B"
    if b < 1024 * 1024:
        return f"{b / 1024:.0f} KB"
    if b < 1024 * 1024 * 1024:
        return f"{b / (1024 * 1024):.1f} MB"
    return f"{b / (1024 * 1024 * 1024):.2f} GB"


def format_rating_stars(rate: Any) -> str:
    """Форматирует числовой рейтинг 0..5 в строку из звёзд."""
    try:
        r = max(0, min(5, int(rate or 0)))
    except (TypeError, ValueError):
        r = 0
    if r <= 0:
        return "☆☆☆☆☆"
    return "★" * r + "☆" * (5 - r)


def format_genres_display(raw_genres: Any, tr_fn: TrFn) -> str:
    """Преобразует CSV-строку кодов жанров в локализованный список."""
    if not raw_genres:
        return ""
    parts = [p.strip() for p in str(raw_genres).split(",") if p.strip()]
    return ", ".join(get_genre_label(c, tr_fn) for c in parts)


def filter_and_sort_genres(
    rows: Sequence[Mapping[str, Any]],
    filter_text: str,
    tr_fn: TrFn,
) -> list[tuple[str, str, int]]:
    """Локализует, фильтрует и сортирует список жанров по алфавиту."""
    flt_low = (filter_text or "").strip().lower()
    items: list[tuple[str, str, int]] = []
    for row in rows:
        code = str(row["code"])
        label = get_genre_label(code, tr_fn)
        if flt_low and flt_low not in label.lower() and flt_low not in code.lower():
            continue
        items.append((label, code, int(row["count"])))
    items.sort(key=lambda x: x[0].lower())
    return items


def build_book_tree_model(
    books: Sequence[Mapping[str, Any]],
    *,
    user_state: UserStatePort | None,
    tracker_filter: TrackerFilter,
    tr_fn: TrFn,
    total: int | None = None,
    truncated: bool = False,
) -> BookTreeViewModel:
    """Группирует книги (Автор -> Серия -> Книги), применяет фильтр трекера и кэширует статусы на проход."""
    by_author: OrderedDict[str, OrderedDict[str, list[dict[str, Any]]]] = OrderedDict()
    unknown_author = tr_fn("converter.omnibus_unknown_author")
    for raw in books:
        book = dict(raw)
        a_name = str(book.get("author") or "").strip() or unknown_author
        s_name = str(book.get("series") or "").strip()
        by_author.setdefault(a_name, OrderedDict()).setdefault(s_name, []).append(book)

    state_cache: dict[str, Any] = {}

    def _get_cached_item(bk: Mapping[str, Any]) -> Any | None:
        if user_state is None:
            return None
        key = make_book_key(bk)
        if key not in state_cache:
            state_cache[key] = user_state.get_item(book_row=bk)
        return state_cache[key]

    author_nodes: list[AuthorNode] = []
    shown_count = 0

    for a_name, series_map in by_author.items():
        series_nodes: list[SeriesNode] = []
        for s_name, all_s_books in series_map.items():
            if tracker_filter.is_active and user_state is not None:
                vis_books = [
                    bk
                    for bk in all_s_books
                    if user_state.matches_filter(
                        bk,
                        status_filter=tracker_filter.status,
                        shelf_id=tracker_filter.shelf_id,
                    )
                ]
            else:
                vis_books = all_s_books
            if not vis_books:
                continue

            if user_state is not None and s_name:
                r_cnt, m_cnt, t_cnt = user_state.compute_series_progress(all_s_books)
            else:
                r_cnt, m_cnt, t_cnt = 0, 0, len(all_s_books)

            book_nodes: list[BookNode] = []
            for bk in vis_books:
                st_item = _get_cached_item(bk)
                book_nodes.append(
                    BookNode(
                        book=bk,
                        raw_title=str(bk.get("title") or bk.get("file") or ""),
                        serno=str(bk.get("serno") or ""),
                        size_label=format_book_size(bk.get("size")),
                        rating_stars=format_rating_stars(bk.get("librate")),
                        date_str=str(bk.get("date") or ""),
                        genres_label=format_genres_display(bk.get("genres"), tr_fn),
                        status=str(st_item.status) if st_item is not None else "",
                        progress_pct=int(st_item.progress_pct or 0) if st_item is not None else 0,
                    )
                )
                shown_count += 1

            series_nodes.append(
                SeriesNode(
                    name=s_name,
                    books=tuple(book_nodes),
                    all_series_books=tuple(all_s_books),
                    progress=SeriesProgress(r_cnt, m_cnt, t_cnt),
                )
            )
        if series_nodes:
            author_nodes.append(AuthorNode(name=a_name, series=tuple(series_nodes)))

    eff_total = shown_count if (tracker_filter.is_active or total is None) else int(total)
    return BookTreeViewModel(
        authors=tuple(author_nodes),
        shown_count=shown_count,
        total_count=eff_total,
        truncated=bool(truncated and not tracker_filter.is_active),
    )


def build_shelf_membership_list(
    user_state: UserStatePort,
    books: Sequence[Mapping[str, Any]],
) -> list[ShelfMembership]:
    """Вычисляет принадлежность книг к полкам за один проход по книгам (без вложенного N+1)."""
    shelves = user_state.list_shelves()
    if not shelves or not books:
        return [ShelfMembership(sh.id, sh.name, sh.color_hex, False) for sh in shelves]
    per_book_shelves = [user_state.get_book_shelf_ids(book_row=bk) for bk in books]
    return [
        ShelfMembership(
            shelf_id=sh.id,
            name=sh.name,
            color_hex=sh.color_hex,
            checked=all(sh.id in ids for ids in per_book_shelves),
        )
        for sh in shelves
    ]


def build_book_details_html(
    book: Mapping[str, Any],
    details: Mapping[str, Any] | None,
    *,
    link_color: str,
    tr_fn: TrFn,
) -> str:
    """Строит безопасный (HTML-экранированный) HTML карточки описания книги."""
    safe_link = html.escape(link_color, quote=True)
    title = html.escape(str(book.get("title") or book.get("file") or ""))
    authors_raw = [a.strip() for a in str(book.get("author") or "").split(",") if a.strip()]
    authors_html = (
        "; ".join(
            f'<a href="author:{html.escape(a, quote=True)}" style="color:{safe_link};text-decoration:none;">'
            f"{html.escape(a)}</a>"
            for a in authors_raw
        )
        or "—"
    )

    genres_raw = [g.strip() for g in str(book.get("genres") or "").split(",") if g.strip()]
    genres_html = (
        "; ".join(
            f'<a href="genre:{html.escape(g, quote=True)}" style="color:{safe_link};text-decoration:none;">'
            f"{html.escape(get_genre_label(g, tr_fn))}</a>"
            for g in genres_raw
        )
        or "—"
    )

    ser = str(book.get("series") or "").strip()
    serno = str(book.get("serno") or "").strip()
    if ser:
        ser_label = f"{ser} #{serno}" if serno else ser
        series_html = (
            f'<a href="series:{html.escape(ser, quote=True)}" style="color:{safe_link};text-decoration:none;">'
            f"{html.escape(ser_label)}</a>"
        )
    else:
        series_html = "—"

    extra_meta_lines = ""
    rev = details.get("review_summary") if details else None
    if isinstance(rev, Mapping) and int(rev.get("count") or 0) > 0:
        avg_val = float(rev.get("average") or 0.0)
        cnt_val = int(rev.get("count") or 0)
        extra_meta_lines += (
            f"<br><b>{html.escape(tr_fn('library.detail_reviews'))}</b> "
            f"★ {avg_val:.2f} ({html.escape(tr_fn('library.detail_reviews_count', count=cnt_val))})"
        )

    comp_info = details.get("compilation_info") if details else None
    comp_block_html = ""
    if isinstance(comp_info, Mapping):
        if comp_info.get("is_compilation"):
            parts = comp_info.get("parts") or ()
            if parts:
                comp_title = str(comp_info.get("title") or "")
                parts_count = int(comp_info.get("parts_count") or len(parts))
                hdr_link = (
                    f'<a href="compilation:{html.escape(comp_title, quote=True)}" '
                    f'style="color:{safe_link};text-decoration:none;">'
                    f"{html.escape(tr_fn('library.detail_compilation_contents', count=parts_count))}</a>"
                )
                li_items = "".join(
                    f"<li>{html.escape(str(p.get('title') or ''))}"
                    + (
                        f" <span style='opacity:0.75;'>— {html.escape(str(p.get('author') or ''))}</span>"
                        if p.get("author")
                        else ""
                    )
                    + "</li>"
                    for p in parts
                )
                comp_block_html = (
                    f"<div style='margin-top:8px;'><b>{hdr_link}</b>"
                    f"<ol style='margin:4px 0 6px 18px;padding:0;'>{li_items}</ol></div>"
                )
        else:
            members = comp_info.get("member_of") or ()
            if members:
                links = "; ".join(
                    f'<a href="compilation:{html.escape(str(m.get("title") or ""), quote=True)}" '
                    f'style="color:{safe_link};text-decoration:none;">'
                    f"{html.escape(str(m.get('title') or ''))}</a>"
                    for m in members
                    if m.get("title")
                )
                if links:
                    extra_meta_lines += (
                        f"<br><b>{html.escape(tr_fn('library.detail_in_compilations'))}</b> {links}"
                    )

    if details is None:
        anno_html = f'<p style="opacity:0.65;">{html.escape(tr_fn("library.details_loading"))}</p>'
    elif details.get("annotation"):
        paras = [html.escape(p.strip()) for p in str(details["annotation"]).splitlines() if p.strip()]
        anno_html = "".join(f"<p style='margin:6px 0;line-height:1.45;'>{p}</p>" for p in paras)
    else:
        anno_html = f'<p style="opacity:0.6;">{html.escape(tr_fn("library.details_no_annotation"))}</p>'

    archive_size_str = ""
    if details and details.get("found"):
        file_path_str = str(details.get("path") or "")
        if details.get("archive_size"):
            archive_size_str = format_book_size(details["archive_size"])
    else:
        file_path_str = str(
            book.get("folder") or (f"{book.get('inp_name')}.zip" if book.get("inp_name") else "")
        )

    fname = f"{book.get('file') or ''}.{book.get('ext') or 'fb2'}"
    date_str = str(book.get("date") or "—")
    size_str = format_book_size(book.get("size"))

    footer_lines = [
        f"<b>{html.escape(tr_fn('library.detail_path'))}</b> {html.escape(file_path_str or '—')}",
        f"<b>{html.escape(tr_fn('library.detail_filename'))}</b> {html.escape(fname)} ({html.escape(size_str)})",
    ]
    if archive_size_str:
        footer_lines.append(
            f"<b>{html.escape(tr_fn('library.detail_archive_size'))}</b> {html.escape(archive_size_str)}"
        )
    footer_lines.append(f"<b>{html.escape(tr_fn('library.detail_date'))}</b> {html.escape(date_str)}")

    reviews_block_html = ""
    raw_reviews = details.get("reviews") if details else None
    if isinstance(raw_reviews, Sequence) and not isinstance(raw_reviews, (str, bytes)) and raw_reviews:
        review_cards: list[str] = []
        anon_label = tr_fn("library.detail_review_anonymous")
        for r in raw_reviews:
            if not isinstance(r, Mapping):
                continue
            r_text = str(r.get("text") or "").strip()
            if not r_text:
                continue
            r_name = str(r.get("name") or "").strip() or anon_label
            r_time = str(r.get("time") or "").strip()
            time_html = f" <span style='opacity:0.65;font-size:11px;'>({html.escape(r_time)})</span>" if r_time else ""
            body_html = html.escape(r_text).replace("\n", "<br>")
            review_cards.append(
                f"<div style='margin:4px 0;padding:6px 8px;border-radius:5px;"
                f"background:rgba(127,127,127,0.08);font-size:12px;line-height:1.4;'>"
                f"<b>{html.escape(r_name)}</b>{time_html}"
                f"<div style='margin-top:2px;'>{body_html}</div>"
                f"</div>"
            )
        if review_cards:
            reviews_block_html = (
                f"<div style='margin-top:8px;'>"
                f"<b>{html.escape(tr_fn('library.detail_reader_reviews', count=len(review_cards)))}</b>"
                f"{''.join(review_cards)}"
                f"</div>"
            )

    return (
        f"<h2 style='margin:0 0 8px 0;font-size:18px;'>{title}</h2>"
        f"<div style='margin-bottom:8px;line-height:1.45;'>"
        f"<b>{html.escape(tr_fn('library.detail_author'))}</b> {authors_html}<br>"
        f"<b>{html.escape(tr_fn('library.detail_genre'))}</b> {genres_html}<br>"
        f"<b>{html.escape(tr_fn('library.detail_series'))}</b> {series_html}"
        f"{extra_meta_lines}"
        f"</div>"
        f"{anno_html}"
        f"{comp_block_html}"
        f"{reviews_block_html}"
        f"<div style='margin-top:10px;padding:8px 10px;border-radius:6px;"
        f"background:rgba(127,127,127,0.14);font-size:12px;line-height:1.45;'>"
        f"{'<br>'.join(footer_lines)}"
        f"</div>"
    )


def atomic_copy_sqlite_file(src_path: str, dst_path: str) -> bool:
    """Атомарно копирует файл SQLite в dst_path (если dst_path ещё не существует)."""
    if not src_path or not os.path.isfile(src_path) or os.path.exists(dst_path):
        return False
    parent = os.path.dirname(os.path.abspath(dst_path))
    if parent:
        os.makedirs(parent, exist_ok=True)
    fd, tmp_path = tempfile.mkstemp(prefix=".fbc_state_", suffix=".tmp", dir=parent or None)
    os.close(fd)
    try:
        shutil.copy2(src_path, tmp_path)
        atomic_replace(tmp_path, dst_path)
        return True
    except Exception:
        if os.path.exists(tmp_path):
            try:
                os.unlink(tmp_path)
            except OSError:
                pass
        raise


class LibraryBackupService:
    """Сервис экспорта/импорта пользовательского состояния чтения (JSON/CSV)."""

    def __init__(
        self,
        get_user_state: Callable[[], UserStatePort],
        get_library_index: Callable[[], LibraryIndexPort],
        get_online_catalog_index: Callable[[], Any] | None = None,
    ) -> None:
        self._get_user_state = get_user_state
        self._get_library_index = get_library_index
        self._get_online_catalog_index = get_online_catalog_index

    def export_json(self, path: str) -> BackupStats:
        stats = self._get_user_state().export_json(path)
        return BackupStats(items=int(stats["items"]), shelves=int(stats["shelves"]))

    def import_json(self, path: str, *, mode: str) -> BackupStats:
        stats = self._get_user_state().import_json(path, mode=mode)
        return BackupStats(items=int(stats["items"]), shelves=int(stats["shelves"]))

    def _resolve_book_metadata(self, book_keys: Sequence[str]) -> dict[str, Any]:
        result: dict[str, Any] = {}
        libids = [k[5:] for k in book_keys if k.startswith("inpx:")]
        if libids:
            try:
                lib_idx = self._get_library_index()
                if lib_idx is not None:
                    by_lid = lib_idx.get_books_by_libids(libids)
                    for lid, row in by_lid.items():
                        result[f"inpx:{lid}"] = row
            except Exception:
                pass
        lib_keys = [k for k in book_keys if k.startswith("lib:")]
        if lib_keys and self._get_online_catalog_index is not None:
            try:
                online_idx = self._get_online_catalog_index()
                for _rowid, book in online_idx.get_books_by_tracker_keys(lib_keys):
                    result[f"lib:{book.source_id}:{book.remote_id}"] = {
                        "title": book.title,
                        "author": book.author_display,
                        "series": book.series,
                        "serno": book.series_index,
                    }
            except Exception:
                pass
        return result

    def export_csv(self, path: str) -> int:
        return self._get_user_state().export_csv(path, metadata_resolver=self._resolve_book_metadata)

    def export_highlights_markdown(self, target_dir: str, *, options: Any = None) -> Any:
        """Пакетно экспортирует цитаты и заметки всех книг в папку Markdown / Obsidian Vault."""
        from core.reader_sync.markdown_export import export_all_highlights_to_folder

        return export_all_highlights_to_folder(
            self._get_user_state(),
            target_dir,
            metadata_resolver=self._resolve_book_metadata,
            options=options,
        )
