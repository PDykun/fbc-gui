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
    can_pull_reading_state: bool = False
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
            can_pull_reading_state=True,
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
            can_pull_reading_state=True,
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
                can_pull_reading_state=True,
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

    # Карта: node_key -> (rel_path, object_id, parent_id)
    node_meta: dict[str, tuple[str, str, str]] = {}
    keys_by_path: dict[str, list[str]] = {}
    key_by_object_id: dict[str, str] = {}

    def _register_ancestors(rel_path: str) -> None:
        if not rel_path:
            return
        parts = rel_path.split("/")
        cur = ""
        for part in parts:
            cur = f"{cur}/{part}" if cur else part
            if cur not in keys_by_path:
                keys_by_path[cur] = [cur]
                node_meta[cur] = (cur, "", "")

    for folder in folder_list:
        if not getattr(folder, "is_dir", True) or _is_in_trash(folder):
            continue
        rel_p = normalize_reader_rel_path(getattr(folder, "path", "") or getattr(folder, "name", ""))
        if not rel_p:
            continue
        parent_p = rel_p.rsplit("/", 1)[0] if "/" in rel_p else ""
        _register_ancestors(parent_p)
        obj_id = str(getattr(folder, "object_id", "") or "")
        par_id = str(getattr(folder, "parent_id", "") or "")
        existing_keys = keys_by_path.get(rel_p)
        if not existing_keys:
            node_key = rel_p
            keys_by_path[rel_p] = [node_key]
            node_meta[node_key] = (rel_p, obj_id, par_id)
            if obj_id:
                key_by_object_id[obj_id] = node_key
        else:
            first_key = existing_keys[0]
            first_rel, first_oid, _first_pid = node_meta[first_key]
            if not first_oid:
                node_meta[first_key] = (first_rel, obj_id, par_id)
                if obj_id:
                    key_by_object_id[obj_id] = first_key
            elif obj_id and any(node_meta[k][1] == obj_id for k in existing_keys):
                continue
            else:
                suffix = obj_id or str(len(existing_keys) + 1)
                node_key = f"{rel_p}::{suffix}"
                existing_keys.append(node_key)
                node_meta[node_key] = (rel_p, obj_id, par_id)
                if obj_id:
                    key_by_object_id[obj_id] = node_key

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
    for node_key, (rel_p, _obj_id, par_id) in node_meta.items():
        if par_id and par_id in key_by_object_id:
            parent_key = key_by_object_id[par_id]
        else:
            parent_key = rel_p.rsplit("/", 1)[0] if "/" in rel_p else ""
        children_by_parent.setdefault(parent_key, []).append(node_key)

    for child_list in children_by_parent.values():
        child_list.sort(key=lambda k: node_meta[k][0].rsplit("/", 1)[-1].casefold())

    def _build_node(node_key: str) -> ReaderFolderNode:
        rel_p, obj_id, par_id = node_meta[node_key]
        name = rel_p.rsplit("/", 1)[-1]
        child_nodes = tuple(_build_node(ck) for ck in children_by_parent.get(node_key, ()))
        siblings = keys_by_path.get(rel_p, [node_key])
        direct_cnt = direct_counts.get(rel_p, 0) if (len(siblings) == 1 or node_key == siblings[0]) else 0
        total_cnt = direct_cnt + sum(c.total_book_count for c in child_nodes)
        return ReaderFolderNode(
            key=node_key,
            name=name,
            path=rel_p,
            kind="folder",
            object_id=obj_id,
            parent_id=par_id,
            direct_book_count=direct_cnt,
            total_book_count=total_cnt,
            children=child_nodes,
        )

    root_children = tuple(_build_node(ck) for ck in children_by_parent.get("", ()))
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
    norm_key = normalize_reader_rel_path(key.split("::", 1)[0] if "::" in key else key)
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
