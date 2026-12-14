"""Headless-модели каталога ридера, возможностей транспорта и дерева папок (без PyQt6)."""

from __future__ import annotations

import os
from collections.abc import Iterable
from dataclasses import dataclass

from core.mtp.models import MtpBookItem, MtpDeviceInfo, MtpEntry

READER_FOLDER_ALL = "__all__"
READER_FOLDER_ROOT = "__root__"
READER_FOLDER_TRASH = "__trash__"


@dataclass(frozen=True)
class ReaderCapabilities:
    """Возможности подключённого ридера и активного транспорта для UI вкладки «Ридер»."""

    can_delete_books: bool = False
    can_manage_folders: bool = False
    can_set_target_folder: bool = False
    can_download_books: bool = True
    can_upload_books: bool = False
    can_move_books: bool = False
    can_rename_books: bool = False
    has_trash: bool = False
    requires_ui_reload: bool = False


@dataclass(frozen=True)
class ReaderFolderNode:
    """Узел дерева папок на ридере (системный или реальная папка устройства)."""

    key: str
    name: str
    path: str
    kind: str  # "all" | "root" | "folder" | "trash"
    object_id: str = ""
    parent_id: str = ""
    direct_book_count: int = 0
    total_book_count: int = 0
    children: tuple[ReaderFolderNode, ...] = ()


@dataclass(frozen=True)
class ReaderCatalog:
    """Единый снимок каталога подключённого ридера: устройство, книги, папки и возможности."""

    dev_info: MtpDeviceInfo | None
    books: tuple[MtpBookItem, ...] = ()
    folders: tuple[MtpEntry, ...] = ()
    capabilities: ReaderCapabilities = ReaderCapabilities()


def resolve_reader_capabilities(
    kind: str,
    settings: dict | None = None,
) -> ReaderCapabilities:
    """Возвращает матрицу возможностей ридера с учётом типа устройства и транспорта."""
    norm_kind = str(kind or "").strip().lower()
    cfg = settings if isinstance(settings, dict) else {}

    if norm_kind == "folder":
        return ReaderCapabilities(
            can_delete_books=True,
            can_manage_folders=True,
            can_set_target_folder=True,
            can_download_books=True,
            can_upload_books=True,
            can_move_books=True,
            can_rename_books=True,
            has_trash=False,
            requires_ui_reload=False,
        )

    if norm_kind == "mtp":
        return ReaderCapabilities(
            can_delete_books=True,
            can_manage_folders=True,
            can_set_target_folder=True,
            can_download_books=True,
            can_upload_books=True,
            can_move_books=False,
            can_rename_books=False,
            has_trash=False,
            requires_ui_reload=False,
        )

    if norm_kind == "remarkable":
        transport = str(cfg.get("remarkable_transport") or "usb_web").strip().lower()
        if transport == "ssh":
            return ReaderCapabilities(
                can_delete_books=True,
                can_manage_folders=True,
                can_set_target_folder=True,
                can_download_books=True,
                can_upload_books=True,
                can_move_books=True,
                can_rename_books=True,
                has_trash=True,
                requires_ui_reload=True,
            )
        if transport == "cloud":
            return ReaderCapabilities(
                can_delete_books=False,
                can_manage_folders=False,
                can_set_target_folder=False,
                can_download_books=False,
                can_upload_books=False,
                can_move_books=False,
                can_rename_books=False,
                has_trash=False,
                requires_ui_reload=False,
            )
        return ReaderCapabilities(
            can_delete_books=False,
            can_manage_folders=False,
            can_set_target_folder=False,
            can_download_books=True,
            can_upload_books=True,
            can_move_books=False,
            can_rename_books=False,
            has_trash=False,
            requires_ui_reload=False,
        )

    return ReaderCapabilities()


def normalize_reader_rel_path(path: str | None) -> str:
    """Нормализует относительный путь папки ридера к виду ``A/B`` или ``""`` для корня."""
    raw = str(path or "").replace("\\", "/").strip()
    parts = [p.strip() for p in raw.split("/") if p.strip() and p.strip() != "."]
    return "/".join(parts)


def book_folder_path(book: MtpBookItem) -> str:
    """Возвращает нормализованный относительный путь папки, в которой лежит книга."""
    raw_path = str(getattr(book.entry, "path", "") or "").replace("\\", "/")
    parent = os.path.dirname(raw_path)
    return normalize_reader_rel_path(parent)


def _is_in_trash(entry: MtpEntry) -> bool:
    return str(getattr(entry, "parent_id", "") or "").strip().lower() == "trash"


def build_reader_folder_tree(
    books: Iterable[MtpBookItem],
    folders: Iterable[MtpEntry] = (),
    *,
    include_trash: bool = False,
) -> tuple[ReaderFolderNode, ...]:
    """Строит иерархию папок ридера из списка книг и папок (включая пустые папки)."""
    book_list = list(books or ())
    folder_list = list(folders or ())

    # Карта: rel_path -> (object_id, parent_id)
    folder_meta: dict[str, tuple[str, str]] = {}
    all_folder_paths: set[str] = set()

    def _register_ancestors(rel_path: str) -> None:
        if not rel_path:
            return
        parts = rel_path.split("/")
        cur = ""
        for part in parts:
            cur = f"{cur}/{part}" if cur else part
            all_folder_paths.add(cur)

    for folder in folder_list:
        if not getattr(folder, "is_dir", True) or _is_in_trash(folder):
            continue
        rel_p = normalize_reader_rel_path(getattr(folder, "path", "") or getattr(folder, "name", ""))
        if not rel_p:
            continue
        _register_ancestors(rel_p)
        folder_meta[rel_p] = (
            str(getattr(folder, "object_id", "") or ""),
            str(getattr(folder, "parent_id", "") or ""),
        )

    direct_counts: dict[str, int] = {}
    active_books: list[MtpBookItem] = []
    trash_count = 0
    for book in book_list:
        if _is_in_trash(book.entry):
            trash_count += 1
            continue
        active_books.append(book)
        b_dir = book_folder_path(book)
        direct_counts[b_dir] = direct_counts.get(b_dir, 0) + 1
        if b_dir:
            _register_ancestors(b_dir)

    children_by_parent: dict[str, list[str]] = {}
    for rel_p in all_folder_paths:
        parent_p = rel_p.rsplit("/", 1)[0] if "/" in rel_p else ""
        children_by_parent.setdefault(parent_p, []).append(rel_p)

    for child_list in children_by_parent.values():
        child_list.sort(key=lambda p: p.rsplit("/", 1)[-1].casefold())

    def _build_node(rel_p: str) -> ReaderFolderNode:
        name = rel_p.rsplit("/", 1)[-1]
        child_nodes = tuple(_build_node(cp) for cp in children_by_parent.get(rel_p, ()))
        direct_cnt = direct_counts.get(rel_p, 0)
        total_cnt = direct_cnt + sum(c.total_book_count for c in child_nodes)
        obj_id, par_id = folder_meta.get(rel_p, ("", ""))
        return ReaderFolderNode(
            key=rel_p,
            name=name,
            path=rel_p,
            kind="folder",
            object_id=obj_id,
            parent_id=par_id,
            direct_book_count=direct_cnt,
            total_book_count=total_cnt,
            children=child_nodes,
        )

    root_children = tuple(_build_node(cp) for cp in children_by_parent.get("", ()))
    total_books = len(active_books)
    root_direct = direct_counts.get("", 0)

    nodes: list[ReaderFolderNode] = [
        ReaderFolderNode(
            key=READER_FOLDER_ALL,
            name="",
            path="",
            kind="all",
            direct_book_count=total_books,
            total_book_count=total_books,
        ),
        ReaderFolderNode(
            key=READER_FOLDER_ROOT,
            name="/",
            path="",
            kind="root",
            direct_book_count=root_direct,
            total_book_count=total_books,
            children=root_children,
        ),
    ]
    if include_trash:
        nodes.append(
            ReaderFolderNode(
                key=READER_FOLDER_TRASH,
                name="",
                path="",
                kind="trash",
                object_id="trash",
                direct_book_count=trash_count,
                total_book_count=trash_count,
            )
        )
    return tuple(nodes)


def find_folder_node(
    nodes: Iterable[ReaderFolderNode],
    folder_key: str,
) -> ReaderFolderNode | None:
    """Ищет узел дерева папок по ключу ``folder_key``."""
    target = str(folder_key or "")
    for node in nodes:
        if node.key == target:
            return node
        if node.children:
            found = find_folder_node(node.children, target)
            if found is not None:
                return found
    return None


def book_matches_folder(
    book: MtpBookItem,
    folder_key: str,
    *,
    include_subfolders: bool = True,
) -> bool:
    """Проверяет, попадает ли книга в выбранный узел дерева папок."""
    key = str(folder_key or READER_FOLDER_ALL)
    in_trash = _is_in_trash(book.entry)
    if key == READER_FOLDER_TRASH:
        return in_trash
    if in_trash:
        return False
    if not key or key == READER_FOLDER_ALL:
        return True
    b_dir = book_folder_path(book)
    if key == READER_FOLDER_ROOT:
        return b_dir == ""
    norm_key = normalize_reader_rel_path(key)
    if not norm_key:
        return b_dir == ""
    if b_dir == norm_key:
        return True
    if include_subfolders and b_dir.startswith(norm_key + "/"):
        return True
    return False


def filter_reader_books(
    books: Iterable[MtpBookItem],
    folder_key: str = READER_FOLDER_ALL,
    *,
    include_subfolders: bool = True,
    search_query: str = "",
) -> list[MtpBookItem]:
    """Фильтрует список книг по выбранной папке (с учётом подпапок) и текстовому поиску."""
    tokens = [t for t in str(search_query or "").strip().lower().split() if t]
    result: list[MtpBookItem] = []
    for book in books:
        if not book_matches_folder(book, folder_key, include_subfolders=include_subfolders):
            continue
        if tokens:
            folder_rel = book_folder_path(book) or "/"
            hay = f"{book.entry.name} {folder_rel}".lower()
            if not all(tok in hay for tok in tokens):
                continue
        result.append(book)
    return result
