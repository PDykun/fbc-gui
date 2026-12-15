"""Тесты дерева папок вкладки «Ридер», моделей каталога и инспекции папок устройств."""

from __future__ import annotations

import json
import os
import shlex
import tempfile
import unittest
from unittest import mock

from core.mtp.models import MtpBookItem, MtpDeviceInfo, MtpEntry, MtpStorageInfo
from core.mtp.session import MtpSession
from core.reader_catalog import (
    READER_FOLDER_ALL,
    READER_FOLDER_ROOT,
    READER_FOLDER_TRASH,
    book_folder_path,
    book_matches_folder,
    build_reader_folder_tree,
    filter_reader_books,
    find_folder_node,
    normalize_reader_rel_path,
    resolve_reader_capabilities,
)
from core.reader_monitor import (
    ReaderConnectionInfo,
    create_mounted_folder,
    delete_mounted_folder,
    inspect_mounted_folder_catalog,
    inspect_mounted_folder_reader,
    move_mounted_folder,
    move_mounted_folder_book,
    rename_mounted_folder,
    rename_mounted_folder_book,
    upload_mounted_folder_books,
)
from core.remarkable_driver import (
    REMARKABLE_DEFAULT_HOST,
    _build_xochitl_bundle,
    _parse_df_k_output,
    _parse_ssh_port,
    _resolve_ssh_conn,
    create_remarkable_folder_ssh,
    delete_remarkable_items_ssh,
    download_remarkable_ssh_book,
    get_remarkable_storage_ssh,
    inspect_remarkable_catalog,
    inspect_remarkable_reader,
    move_remarkable_items_ssh,
    rename_remarkable_item_ssh,
    restart_remarkable_xochitl_ssh,
    restore_remarkable_items_ssh,
    sync_books_to_remarkable,
    sync_to_remarkable_ssh,
    test_remarkable_connection,
)


def _make_book(
    rel_path: str,
    *,
    object_id: str | None = None,
    parent_id: str = "",
    size: int = 1024,
    storage_id: str = "disk",
) -> MtpBookItem:
    name = os.path.basename(rel_path)
    ext = os.path.splitext(name)[1].lower()
    entry = MtpEntry(
        object_id=object_id or f"id:{rel_path}",
        parent_id=parent_id,
        storage_id=storage_id,
        name=name,
        path=rel_path,
        is_dir=False,
        size=size,
        extension=ext,
    )
    return MtpBookItem(entry=entry, match_key=os.path.splitext(name)[0].lower())


def _make_folder(
    rel_path: str,
    *,
    object_id: str = "",
    parent_id: str = "",
    storage_id: str = "disk",
    extension: str = "",
) -> MtpEntry:
    name = rel_path.rsplit("/", 1)[-1]
    return MtpEntry(
        object_id=object_id or f"dir:{rel_path}",
        parent_id=parent_id,
        storage_id=storage_id,
        name=name,
        path=rel_path,
        is_dir=True,
        extension=extension,
    )


class TestReaderCatalogHeadless(unittest.TestCase):
    def test_resolve_reader_capabilities_matrix(self):
        mtp_cap = resolve_reader_capabilities("mtp")
        self.assertTrue(mtp_cap.can_delete_books)
        self.assertTrue(mtp_cap.can_set_target_folder)
        self.assertTrue(mtp_cap.can_manage_folders)
        self.assertFalse(mtp_cap.has_trash)

        folder_cap = resolve_reader_capabilities("folder")
        self.assertTrue(folder_cap.can_delete_books)
        self.assertTrue(folder_cap.can_manage_folders)
        self.assertTrue(folder_cap.can_download_books)

        rm_web = resolve_reader_capabilities("remarkable", {"remarkable_transport": "usb_web"})
        self.assertFalse(rm_web.can_delete_books)
        self.assertFalse(rm_web.can_manage_folders)
        self.assertTrue(rm_web.can_download_books)

        rm_ssh = resolve_reader_capabilities("remarkable", {"remarkable_transport": "ssh"})
        self.assertTrue(rm_ssh.can_delete_books)
        self.assertTrue(rm_ssh.can_manage_folders)
        self.assertTrue(rm_ssh.can_set_target_folder)
        self.assertTrue(rm_ssh.has_trash)
        self.assertTrue(rm_ssh.requires_ui_reload)

        rm_cloud = resolve_reader_capabilities("remarkable", {"remarkable_transport": "cloud"})
        self.assertFalse(rm_cloud.can_delete_books)
        self.assertFalse(rm_cloud.can_download_books)

    def test_build_folder_tree_preserves_empty_folders_and_counts(self):
        books = [
            _make_book("RootBook.epub"),
            _make_book("Fiction/Dune.epub"),
            _make_book("Fiction/Sci-Fi/Foundation.epub"),
            _make_book("Fiction/Sci-Fi/Hyperion.epub"),
        ]
        folders = [
            _make_folder("Fiction", object_id="uuid-fic", parent_id=""),
            _make_folder("Fiction/Sci-Fi", object_id="uuid-sf", parent_id="uuid-fic"),
            _make_folder("Archive/EmptySub", object_id="uuid-empty-sub", parent_id="uuid-arch"),
        ]

        nodes = build_reader_folder_tree(books, folders, include_trash=True)
        self.assertEqual([n.key for n in nodes], [READER_FOLDER_ALL, READER_FOLDER_ROOT, READER_FOLDER_TRASH])

        all_node, root_node, trash_node = nodes
        self.assertEqual(all_node.total_book_count, 4)
        self.assertEqual(root_node.direct_book_count, 1)
        self.assertEqual(root_node.total_book_count, 4)
        self.assertEqual(trash_node.kind, "trash")

        # Дети корня отсортированы по имени без учёта регистра
        self.assertEqual([c.name for c in root_node.children], ["Archive", "Fiction"])

        arch_node = find_folder_node(nodes, "Archive")
        self.assertIsNotNone(arch_node)
        assert arch_node is not None
        self.assertEqual(arch_node.total_book_count, 0)
        self.assertEqual([c.key for c in arch_node.children], ["Archive/EmptySub"])
        self.assertEqual(arch_node.children[0].object_id, "uuid-empty-sub")

        fic_node = find_folder_node(nodes, "Fiction")
        self.assertIsNotNone(fic_node)
        assert fic_node is not None
        self.assertEqual(fic_node.object_id, "uuid-fic")
        self.assertEqual(fic_node.direct_book_count, 1)
        self.assertEqual(fic_node.total_book_count, 3)

        sf_node = find_folder_node(nodes, "Fiction/Sci-Fi")
        self.assertIsNotNone(sf_node)
        assert sf_node is not None
        self.assertEqual(sf_node.direct_book_count, 2)
        self.assertEqual(sf_node.total_book_count, 2)

    def test_folder_matching_and_filtering(self):
        self.assertEqual(normalize_reader_rel_path("/Fiction\\Sci-Fi/./"), "Fiction/Sci-Fi")

        b_root = _make_book("RootBook.epub")
        b_fic = _make_book("Fiction/Dune.epub")
        b_sf = _make_book("Fiction/Sci-Fi/Foundation.epub")
        b_trash = _make_book("Old.pdf", parent_id="trash")
        books = [b_root, b_fic, b_sf, b_trash]

        self.assertEqual(book_folder_path(b_root), "")
        self.assertEqual(book_folder_path(b_sf), "Fiction/Sci-Fi")

        self.assertTrue(book_matches_folder(b_sf, READER_FOLDER_ALL))
        self.assertTrue(book_matches_folder(b_root, READER_FOLDER_ROOT))
        self.assertFalse(book_matches_folder(b_fic, READER_FOLDER_ROOT))
        self.assertTrue(book_matches_folder(b_trash, READER_FOLDER_TRASH))
        self.assertFalse(book_matches_folder(b_root, READER_FOLDER_TRASH))

        self.assertTrue(book_matches_folder(b_sf, "Fiction", include_subfolders=True))
        self.assertFalse(book_matches_folder(b_sf, "Fiction", include_subfolders=False))
        self.assertTrue(book_matches_folder(b_fic, "Fiction", include_subfolders=False))

        filtered_rec = filter_reader_books(books, "Fiction", include_subfolders=True)
        self.assertEqual([b.entry.name for b in filtered_rec], ["Dune.epub", "Foundation.epub"])

        filtered_direct = filter_reader_books(books, "Fiction", include_subfolders=False)
        self.assertEqual([b.entry.name for b in filtered_direct], ["Dune.epub"])

        filtered_search = filter_reader_books(books, "Fiction", include_subfolders=True, search_query="found")
        self.assertEqual([b.entry.name for b in filtered_search], ["Foundation.epub"])


class TestReaderCatalogInspectors(unittest.TestCase):
    def test_inspect_mounted_folder_catalog_preserves_empty_and_skips_sidecar_and_hidden(self):
        with tempfile.TemporaryDirectory() as tmp:
            os.makedirs(os.path.join(tmp, "Fiction", "Sci-Fi"), exist_ok=True)
            os.makedirs(os.path.join(tmp, "EmptyFolder", "NestedEmpty"), exist_ok=True)
            os.makedirs(os.path.join(tmp, ".hidden_dir"), exist_ok=True)
            os.makedirs(os.path.join(tmp, "Dune.sdr"), exist_ok=True)

            with open(os.path.join(tmp, "Dune.epub"), "wb") as f:
                f.write(b"epub-root")
            with open(os.path.join(tmp, "Fiction", "Sci-Fi", "Foundation.epub"), "wb") as f:
                f.write(b"epub-sub")

            reader = ReaderConnectionInfo(
                kind="folder",
                name="PocketBook",
                path=tmp,
                device_id=tmp,
            )
            dev_info, books, folders = inspect_mounted_folder_catalog(reader)
            self.assertEqual(dev_info.friendly_name, "PocketBook")
            self.assertEqual(sorted(b.entry.path for b in books), ["Dune.epub", "Fiction/Sci-Fi/Foundation.epub"])

            folder_paths = sorted(f.path for f in folders)
            self.assertIn("EmptyFolder", folder_paths)
            self.assertIn("EmptyFolder/NestedEmpty", folder_paths)
            self.assertIn("Fiction", folder_paths)
            self.assertIn("Fiction/Sci-Fi", folder_paths)
            self.assertNotIn(".hidden_dir", folder_paths)
            self.assertNotIn("Dune.sdr", folder_paths)

            # Обратная совместимость inspect_mounted_folder_reader
            dev2, books2 = inspect_mounted_folder_reader(reader)
            self.assertEqual(dev2.friendly_name, "PocketBook")
            self.assertEqual(len(books2), 2)

    def test_inspect_remarkable_catalog_includes_empty_collections(self):
        root_items = [
            {
                "ID": "doc-1",
                "Type": "DocumentType",
                "VissibleName": "RootDoc",
                "fileType": "pdf",
            },
            {
                "ID": "dir-empty",
                "Type": "CollectionType",
                "VissibleName": "Empty Shelf",
            },
            {
                "ID": "dir-fic",
                "Type": "CollectionType",
                "VissibleName": "Fiction",
            },
        ]
        fic_items = [
            {
                "ID": "doc-2",
                "Type": "DocumentType",
                "VissibleName": "Dune",
                "fileType": "epub",
            },
            {
                "ID": "dir-sub",
                "Type": "CollectionType",
                "VissibleName": "Classic",
            },
        ]

        class _Resp:
            def __init__(self, payload: bytes):
                self._payload = payload

            def read(self, n: int = -1) -> bytes:
                return self._payload if n < 0 else self._payload[:n]

            def __enter__(self):
                return self

            def __exit__(self, exc_type, exc, tb):
                return False

        def fake_urlopen(req, **kwargs):
            url = req.full_url
            if url.endswith("/documents/"):
                return _Resp(json.dumps(root_items).encode("utf-8"))
            if url.endswith("/documents/dir-empty"):
                return _Resp(b"[]")
            if url.endswith("/documents/dir-fic"):
                return _Resp(json.dumps(fic_items).encode("utf-8"))
            if url.endswith("/documents/dir-sub"):
                return _Resp(b"[]")
            raise AssertionError(f"Unexpected URL: {url}")

        with mock.patch("core.remarkable_driver.safe_urlopen", side_effect=fake_urlopen):
            dev_info, books, folders = inspect_remarkable_catalog(
                "Paper Pro",
                "usb:rm",
                settings={"remarkable_transport": "usb_web", "remarkable_host": REMARKABLE_DEFAULT_HOST},
            )
            self.assertEqual(dev_info.friendly_name, "Paper Pro")
            self.assertEqual(len(books), 2)
            by_path = {f.path: f for f in folders}
            self.assertEqual(sorted(by_path.keys()), ["Empty Shelf", "Fiction", "Fiction/Classic"])
            self.assertEqual(by_path["Empty Shelf"].object_id, "dir-empty")
            self.assertEqual(by_path["Fiction/Classic"].object_id, "dir-sub")
            self.assertEqual(by_path["Fiction/Classic"].parent_id, "dir-fic")

            # Обратная совместимость inspect_remarkable_reader
            _d2, b2 = inspect_remarkable_reader(
                "Paper Pro",
                "usb:rm",
                settings={"remarkable_transport": "usb_web", "remarkable_host": REMARKABLE_DEFAULT_HOST},
            )
            self.assertEqual(len(b2), 2)

    def test_mtp_session_list_books_and_folders(self):
        entries = [
            _make_folder("Fiction", object_id="o-fic", storage_id="s1"),
            _make_folder("EmptyDir", object_id="o-emp", storage_id="s1"),
            _make_folder("Book.sdr", object_id="o-sdr", storage_id="s1", extension=".sdr"),
            MtpEntry(
                object_id="o-b1",
                parent_id="o-fic",
                storage_id="s1",
                name="Book.epub",
                path="Fiction/Book.epub",
                is_dir=False,
                size=2048,
                extension=".epub",
            ),
        ]

        class _FakeBackend:
            def open(self, device_id=None):
                pass

            def close(self):
                pass

            def get_device_info(self):
                return MtpDeviceInfo(
                    device_id="mtp:1",
                    friendly_name="Kindle",
                    storages=(MtpStorageInfo(storage_id="s1", description="Internal"),),
                )

            def resolve_path(self, storage_id, rel_path):
                return "root-id"

            def list_children(self, storage_id, parent_id):
                return []

        session = MtpSession(backend=_FakeBackend())
        with mock.patch.object(session, "list_entries", return_value=entries):
            books, folders = session.list_books_and_folders("documents/books", recursive=True)
        self.assertEqual([b.entry.path for b in books], ["Fiction/Book.epub"])
        self.assertEqual(sorted(f.path for f in folders), ["EmptyDir", "Fiction"])

    def test_remarkable_xochitl_bundle_and_ssh_dispatch_use_parent_id(self):
        with tempfile.TemporaryDirectory() as tmp:
            src_pdf = os.path.join(tmp, "Dune.pdf")
            with open(src_pdf, "wb") as fh:
                fh.write(b"%PDF-1.4\n")

            bundle_dir = os.path.join(tmp, "bundle")
            os.makedirs(bundle_dir, exist_ok=True)
            doc_uuid, paths = _build_xochitl_bundle(src_pdf, bundle_dir, parent_id="uuid-fic")
            meta_path = os.path.join(bundle_dir, f"{doc_uuid}.metadata")
            self.assertIn(meta_path, paths)
            with open(meta_path, encoding="utf-8") as fh:
                meta = json.load(fh)
            self.assertEqual(meta["parent"], "uuid-fic")

            with mock.patch(
                "core.remarkable_driver.sync_to_remarkable_ssh",
                return_value={"copied": ["Dune.pdf"], "skipped": [], "dry_run": True, "transport": "ssh"},
            ) as ssh_mock:
                res = sync_books_to_remarkable(
                    tmp,
                    settings={
                        "remarkable_transport": "ssh",
                        "remarkable_host": REMARKABLE_DEFAULT_HOST,
                        "remarkable_target_folder_id": "uuid-fic",
                    },
                    dry_run=True,
                )
            self.assertFalse(res["no_books"])
            ssh_mock.assert_called_once()
            self.assertEqual(ssh_mock.call_args.kwargs.get("parent_id"), "uuid-fic")


class TestReaderFolderTreeUI(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PyQt6.QtWidgets import QApplication

        cls._app = QApplication.instance() or QApplication([])

    def _make_host(self):
        from PyQt6.QtWidgets import QWidget

        from ui.controllers.reader_controller import ReaderController
        from ui.pages.reader_page import build_reader_page

        class _Host(ReaderController, QWidget):
            def __init__(self):
                super().__init__()
                self.app_settings = {
                    "device_profile": "custom",
                    "active_user_preset": "",
                    "reader_highlight_existing": "true",
                    "device_sync_target": "documents/books",
                }
                self._current_theme_tokens = {"text_secondary": "#8892A0", "status_ok": "#4CC38A"}
                self._current_eff_mode = "dark"
                self._connected_readers = [
                    ReaderConnectionInfo(
                        kind="folder",
                        name="PocketBook",
                        path="/tmp/pb",
                        device_id="/tmp/pb",
                    )
                ]
                self._reader_books = []
                self._reader_folders = []
                self._reader_folder_tree_nodes = ()
                self._reader_selected_folder_key = READER_FOLDER_ALL
                self._reader_capabilities = resolve_reader_capabilities("folder")
                self._reader_book_match_keys = set()
                self._reader_loaded_signature = None
                self._reader_scan_worker = None
                self._reader_scan_cancel = None
                self._reader_op_worker = None
                self._reader_op_cancel = None
                self._closing = False

            def apply_preset_by_name(self, _name, show_alert=True):
                return False

            def save_app_settings(self):
                pass

        host = _Host()
        page = build_reader_page(host, host)
        host._page = page
        return host

    def _cleanup(self, host):
        if hasattr(host, "_page") and host._page is not None:
            host._page.close()
            host._page.deleteLater()
        host.close()
        host.deleteLater()
        self._app.processEvents()

    def _visible_book_names(self, host) -> list[str]:
        names = []
        for r in range(host.reader_table.rowCount()):
            if not host.reader_table.isRowHidden(r):
                it = host.reader_table.item(r, 0)
                if it is not None:
                    names.append(it.text())
        return names

    def test_tree_navigation_subfolders_toggle_search_and_theme_icons(self):
        host = self._make_host()
        try:
            books = [
                _make_book("RootBook.epub", size=100),
                _make_book("Fiction/Dune.epub", size=200),
                _make_book("Fiction/Sci-Fi/Foundation.epub", size=300),
            ]
            folders = [
                _make_folder("Fiction"),
                _make_folder("Fiction/Sci-Fi"),
                _make_folder("EmptyFolder"),
            ]
            host._reader_books = list(books)
            host._reader_folders = list(folders)
            host._populate_reader_folder_tree(books, folders)
            host._populate_reader_table(books)

            # По умолчанию выбраны «Все книги»
            self.assertEqual(host._reader_selected_folder_key, READER_FOLDER_ALL)
            self.assertEqual(len(self._visible_book_names(host)), 3)

            # Узел Root (/) раскрыт по умолчанию
            root_item = host.reader_folder_tree.topLevelItem(1)
            self.assertIsNotNone(root_item)
            assert root_item is not None
            self.assertTrue(root_item.isExpanded())
            self.assertEqual(root_item.text(1), "1")

            # Выбор корня показывает только RootBook.epub
            self.assertTrue(host._select_reader_folder_by_key(READER_FOLDER_ROOT))
            self.assertEqual(self._visible_book_names(host), ["RootBook.epub"])

            # Выбор папки Fiction с подпапками показывает 2 книги
            self.assertTrue(host._select_reader_folder_by_key("Fiction"))
            self.assertEqual(self._visible_book_names(host), ["Dune.epub", "Foundation.epub"])

            # Отключение «Включать подпапки» оставляет только Dune.epub и обновляет счётчик в дереве
            host.chk_reader_subfolders.setChecked(False)
            self.assertEqual(self._visible_book_names(host), ["Dune.epub"])
            fic_item = host.reader_folder_tree.currentItem()
            self.assertIsNotNone(fic_item)
            assert fic_item is not None
            self.assertEqual(fic_item.text(1), "1")

            # Включение обратно + поиск внутри выбранной папки
            host.chk_reader_subfolders.setChecked(True)
            self.assertEqual(fic_item.text(1), "2")
            host.reader_search_edit.setText("found")
            self.assertEqual(self._visible_book_names(host), ["Foundation.epub"])

            # Выбор пустой папки показывает 0 книг
            host.reader_search_edit.setText("")
            self.assertTrue(host._select_reader_folder_by_key("EmptyFolder"))
            self.assertEqual(self._visible_book_names(host), [])

            # Обновление дерева после удаления книги сохраняет выбранную папку, если она существует
            self.assertTrue(host._select_reader_folder_by_key("Fiction"))
            remaining = [books[0], books[2]]
            host._reader_books = list(remaining)
            host._populate_reader_folder_tree(remaining, folders)
            host._populate_reader_table(remaining)
            self.assertEqual(host._reader_selected_folder_key, "Fiction")
            self.assertEqual(self._visible_book_names(host), ["Foundation.epub"])

            # Обновление иконок при смене темы
            host._current_eff_mode = "light"
            host._current_theme_tokens = {"text_secondary": "#525C6E"}
            host._refresh_reader_folder_tree_icons()

            # Индикаторы раскрытия подпапок (+ / -) в дереве и безопасная отрисовка
            self.assertGreaterEqual(host.reader_folder_tree.indentation(), 18)
            fresh_root = host.reader_folder_tree.topLevelItem(1)
            self.assertIsNotNone(fresh_root)
            assert fresh_root is not None
            root_idx = host.reader_folder_tree.indexFromItem(fresh_root)
            self.assertTrue(host.reader_folder_tree.model().hasChildren(root_idx))
            pix = host.reader_folder_tree.grab()
            self.assertFalse(pix.isNull())

            # Отключение ридера сбрасывает дерево и выбранную папку
            host._on_connected_readers_changed([])
            self.assertEqual(host._reader_selected_folder_key, READER_FOLDER_ALL)
            self.assertEqual(host.reader_table.rowCount(), 0)
        finally:
            self._cleanup(host)

    def test_set_target_folder_across_reader_types(self):
        from PyQt6.QtWidgets import QLineEdit

        host = self._make_host()
        saved_calls: list[bool] = []
        toasts: list[tuple[str, str]] = []
        host.device_sync_target_edit = QLineEdit()
        host.save_app_settings = lambda: saved_calls.append(True)
        host.show_toast = lambda msg, kind="info": toasts.append((msg, kind))
        try:
            # 1. USB-том (folder)
            with tempfile.TemporaryDirectory() as tmp:
                fic_abs = os.path.join(tmp, "Fiction")
                os.makedirs(fic_abs, exist_ok=True)
                host._connected_readers = [
                    ReaderConnectionInfo(kind="folder", name="PocketBook", path=tmp, device_id=tmp)
                ]
                folders = [_make_folder("Fiction", object_id=fic_abs)]
                host._populate_reader_folder_tree([], folders)
                fic_node = find_folder_node(host._reader_folder_tree_nodes, "Fiction")
                self.assertIsNotNone(fic_node)
                self.assertTrue(host.set_reader_target_folder(fic_node))
                self.assertEqual(host.app_settings["device_sync_target"], os.path.abspath(fic_abs))
                self.assertEqual(host.device_sync_target_edit.text(), os.path.abspath(fic_abs))
                self.assertEqual(toasts[-1][1], "success")

                # Выделение жирным и тултип в дереве
                self.assertTrue(host._select_reader_folder_by_key("Fiction"))
                cur_item = host.reader_folder_tree.currentItem()
                self.assertIsNotNone(cur_item)
                assert cur_item is not None
                self.assertTrue(cur_item.font(0).bold())
                self.assertIn("Fiction", cur_item.toolTip(0))

            # 2. MTP (Kindle)
            host._connected_readers = [
                ReaderConnectionInfo(kind="mtp", name="Kindle", path="", device_id="mtp:1")
            ]
            mtp_folders = [_make_folder("documents/books/Sci-Fi", object_id="mtp-sf")]
            host._populate_reader_folder_tree([], mtp_folders)
            sf_node = find_folder_node(host._reader_folder_tree_nodes, "documents/books/Sci-Fi")
            self.assertIsNotNone(sf_node)
            self.assertTrue(host.set_reader_target_folder(sf_node))
            self.assertEqual(host.app_settings["device_sync_target"], "documents/books/Sci-Fi")
            self.assertEqual(host.device_sync_target_edit.text(), "documents/books/Sci-Fi")

            # 3. reMarkable (usb_web -> info toast, ssh -> success toast, root -> очистка ID)
            host._connected_readers = [
                ReaderConnectionInfo(kind="remarkable", name="Paper Pro", path="", device_id="usb:rm")
            ]
            host.app_settings["remarkable_transport"] = "usb_web"
            rm_folders = [_make_folder("Reading/Tech", object_id="uuid-tech", storage_id="remarkable")]
            host._populate_reader_folder_tree([], rm_folders)
            tech_node = find_folder_node(host._reader_folder_tree_nodes, "Reading/Tech")
            self.assertIsNotNone(tech_node)
            self.assertTrue(host.set_reader_target_folder(tech_node))
            self.assertEqual(host.app_settings["remarkable_target_folder_id"], "uuid-tech")
            self.assertEqual(host.app_settings["remarkable_target_folder_path"], "Reading/Tech")
            self.assertEqual(toasts[-1][1], "info")

            host.app_settings["remarkable_transport"] = "ssh"
            root_node = find_folder_node(host._reader_folder_tree_nodes, READER_FOLDER_ROOT)
            self.assertIsNotNone(root_node)
            self.assertTrue(host.set_reader_target_folder(root_node))
            self.assertEqual(host.app_settings["remarkable_target_folder_id"], "")
            self.assertEqual(host.app_settings["remarkable_target_folder_path"], "")
            self.assertEqual(toasts[-1][1], "success")
            self.assertGreaterEqual(len(saved_calls), 4)
        finally:
            host.device_sync_target_edit.close()
            host.device_sync_target_edit.deleteLater()
            self._cleanup(host)

    def test_stage2_capabilities_ui_and_trash_visibility(self):
        host = self._make_host()
        try:
            # USB-том: можно создавать папки и удалять книги, нет reload UI и нет корзины
            host._connected_readers = [
                ReaderConnectionInfo(kind="folder", name="PocketBook", path="/tmp/pb", device_id="/tmp/pb")
            ]
            host._sync_reader_device_selector()
            self.assertTrue(host.btn_reader_new_folder.isHidden() is False)
            self.assertTrue(host.btn_reader_delete.isHidden() is False)
            self.assertTrue(host.btn_reader_reload_ui.isHidden())
            self.assertTrue(host.btn_reader_restore.isHidden())

            # reMarkable USB Web: только скачивание
            host._connected_readers = [
                ReaderConnectionInfo(kind="remarkable", name="Paper Pro", path="", device_id="usb:rm")
            ]
            host.app_settings["remarkable_transport"] = "usb_web"
            host._sync_reader_device_selector()
            self.assertTrue(host.btn_reader_new_folder.isHidden())
            self.assertTrue(host.btn_reader_delete.isHidden())
            self.assertTrue(host.btn_reader_reload_ui.isHidden())
            self.assertTrue(host.btn_reader_download.isHidden() is False)

            # reMarkable SSH: доступны папки, удаление, перезапуск UI и Корзина
            host.app_settings["remarkable_transport"] = "ssh"
            host._sync_reader_device_selector()
            self.assertTrue(host.btn_reader_new_folder.isHidden() is False)
            self.assertTrue(host.btn_reader_delete.isHidden() is False)
            self.assertTrue(host.btn_reader_reload_ui.isHidden() is False)
            self.assertTrue(host.chk_reader_delete_sidecars.isHidden())

            books = [
                _make_book("Active.pdf", object_id="u-act", storage_id="remarkable"),
                _make_book("Trashed.pdf", object_id="u-tr", parent_id="trash", storage_id="remarkable"),
            ]
            host._reader_books = list(books)
            host._populate_reader_folder_tree(books, [])
            host._populate_reader_table(books)

            # В режиме «Все книги» книга из Корзины скрыта, кнопка «Восстановить» скрыта
            self.assertEqual(self._visible_book_names(host), ["Active.pdf"])
            self.assertTrue(host.btn_reader_restore.isHidden())

            # Переход в Корзину показывает Trashed.pdf и кнопку «Восстановить»
            self.assertTrue(host._select_reader_folder_by_key(READER_FOLDER_TRASH))
            self.assertEqual(self._visible_book_names(host), ["Trashed.pdf"])
            self.assertTrue(host.btn_reader_restore.isHidden() is False)
            self.assertFalse(host.btn_reader_restore.isEnabled())

            # Выделение книги в Корзине включает кнопку «Восстановить»
            for r in range(host.reader_table.rowCount()):
                if not host.reader_table.isRowHidden(r):
                    host.reader_table.selectRow(r)
                    break
            self._app.processEvents()
            self.assertTrue(host.btn_reader_restore.isEnabled())
            self.assertTrue(host.btn_reader_delete.isEnabled())
        finally:
            self._cleanup(host)


class TestStage2FolderAndRemarkableSSH(unittest.TestCase):
    def test_mounted_folder_crud_and_traversal_guard(self):
        with tempfile.TemporaryDirectory() as tmp:
            reader = ReaderConnectionInfo(kind="folder", name="USB", path=tmp, device_id=tmp)
            abs_dir = create_mounted_folder(reader, "", "Sci-Fi")
            self.assertTrue(os.path.isdir(abs_dir))
            self.assertEqual(os.path.relpath(abs_dir, tmp), "Sci-Fi")

            sub_abs = create_mounted_folder(reader, "Sci-Fi", "Classic")
            self.assertTrue(os.path.isdir(sub_abs))
            self.assertEqual(os.path.relpath(sub_abs, tmp).replace("\\", "/"), "Sci-Fi/Classic")

            ren_abs = rename_mounted_folder(reader, "Sci-Fi/Classic", "Golden Age")
            self.assertTrue(os.path.isdir(ren_abs))
            self.assertEqual(os.path.relpath(ren_abs, tmp).replace("\\", "/"), "Sci-Fi/Golden Age")
            self.assertFalse(os.path.exists(sub_abs))

            with self.assertRaises(ValueError):
                create_mounted_folder(reader, "", "../escape")
            with self.assertRaises(ValueError):
                rename_mounted_folder(reader, "../escape", "ok")
            with self.assertRaises(ValueError):
                delete_mounted_folder(reader, "../escape", recursive=True)

            # Непустую папку без recursive=True удалить нельзя
            with self.assertRaises(OSError):
                delete_mounted_folder(reader, "Sci-Fi", recursive=False)
            delete_mounted_folder(reader, "Sci-Fi", recursive=True)
            self.assertFalse(os.path.exists(abs_dir))

    def test_trash_excluded_from_all_and_root_in_tree(self):
        books = [
            _make_book("Keep.pdf"),
            _make_book("InTrash.pdf", parent_id="trash"),
        ]
        folders = [
            _make_folder("GoodDir"),
            _make_folder("DeletedDir", parent_id="trash"),
        ]
        nodes = build_reader_folder_tree(books, folders, include_trash=True)
        all_n, root_n, trash_n = nodes
        self.assertEqual(all_n.total_book_count, 1)
        self.assertEqual([c.name for c in root_n.children], ["GoodDir"])
        self.assertEqual(trash_n.total_book_count, 1)
        self.assertFalse(book_matches_folder(books[1], READER_FOLDER_ALL))
        self.assertFalse(book_matches_folder(books[1], READER_FOLDER_ROOT))
        self.assertTrue(book_matches_folder(books[1], READER_FOLDER_TRASH))

    def test_remarkable_ssh_catalog_and_mutations(self):
        cfg = {
            "remarkable_transport": "ssh",
            "remarkable_host": REMARKABLE_DEFAULT_HOST,
            "remarkable_ssh_user": "root",
        }
        ls_stdout = "\n".join([
            "sftp> cd '.local/share/remarkable/xochitl'",
            "sftp> ls -l",
            "-rw-r--r-- 1 root root 120 Jan 1 12:00 dir-1.metadata",
            "-rw-r--r-- 1 root root 2 Jan 1 12:00 dir-1.content",
            "-rw-r--r-- 1 root root 140 Jan 1 12:00 doc-1.metadata",
            "-rw-r--r-- 1 root root 90 Jan 1 12:00 doc-1.content",
            "-rw-r--r-- 1 root root 4096 Jan 1 12:00 doc-1.pdf",
            "-rw-r--r-- 1 root root 130 Jan 1 12:00 doc-tr.metadata",
            "-rw-r--r-- 1 root root 90 Jan 1 12:00 doc-tr.content",
            "-rw-r--r-- 1 root root 2048 Jan 1 12:00 doc-tr.epub",
        ])

        meta_payloads = {
            "dir-1.metadata": {"type": "CollectionType", "visibleName": "Books", "parent": ""},
            "doc-1.metadata": {"type": "DocumentType", "visibleName": "Dune", "parent": "dir-1"},
            "doc-tr.metadata": {"type": "DocumentType", "visibleName": "Old", "parent": "trash"},
        }
        content_payloads = {
            "doc-1.content": {"fileType": "pdf"},
            "doc-tr.content": {"fileType": "epub"},
        }

        def fake_run(cmd, input_text=None, **kwargs):
            proc = mock.MagicMock()
            proc.returncode = 0
            proc.stderr = ""
            if os.path.basename(cmd[0]) == "sftp":
                if input_text and "ls -l" in input_text:
                    proc.stdout = ls_stdout
                    return proc
                if input_text and "get " in input_text:
                    for line in input_text.splitlines():
                        if line.startswith(("get ", "-get ")):
                            parts = shlex.split(line)
                            if len(parts) == 3:
                                src_name = parts[1]
                                dst_path = parts[2]
                                if src_name in meta_payloads:
                                    with open(dst_path, "w", encoding="utf-8") as fh:
                                        json.dump(meta_payloads[src_name], fh)
                                elif src_name in content_payloads:
                                    with open(dst_path, "w", encoding="utf-8") as fh:
                                        json.dump(content_payloads[src_name], fh)
                                elif src_name == "doc-1.pdf":
                                    with open(dst_path, "wb") as fh:
                                        fh.write(b"%PDF-1.4")
                    proc.stdout = ""
                    return proc
                if input_text and "ls -1" in input_text:
                    proc.stdout = "doc-1.pdf\n"
                    return proc
            proc.stdout = ""
            return proc

        with mock.patch("core.remarkable_driver.shutil.which", side_effect=lambda b: f"/usr/bin/{b}"), mock.patch(
            "core.remarkable_driver._run_subprocess_cancellable", side_effect=fake_run
        ) as run_mock:
            dev_info, books, folders = inspect_remarkable_catalog("Paper Pro", "usb:rm", settings=cfg)
            self.assertEqual(dev_info.friendly_name, "Paper Pro")
            self.assertEqual([f.path for f in folders], ["Books"])
            by_id = {b.entry.object_id: b for b in books}
            self.assertEqual(by_id["doc-1"].entry.path, "Books/Dune")
            self.assertEqual(by_id["doc-1"].entry.size, 4096)
            self.assertEqual(by_id["doc-tr"].entry.parent_id, "trash")

            with tempfile.TemporaryDirectory() as tmp:
                dl = download_remarkable_ssh_book("doc-1", os.path.join(tmp, "Dune.pdf"), settings=cfg)
                self.assertTrue(os.path.isfile(dl))

            new_fid = create_remarkable_folder_ssh("NewShelf", parent_id="dir-1", settings=cfg)
            self.assertTrue(len(new_fid) > 8)

            rename_remarkable_item_ssh("dir-1", "Library", settings=cfg)
            self.assertEqual(delete_remarkable_items_ssh(["doc-1"], permanent=False, settings=cfg), ["doc-1"])
            self.assertEqual(restore_remarkable_items_ssh(["doc-tr"], parent_id="", settings=cfg), ["doc-tr"])
            self.assertEqual(delete_remarkable_items_ssh(["doc-tr"], permanent=True, settings=cfg), ["doc-tr"])
            restart_remarkable_xochitl_ssh(settings=cfg)

            ssh_calls = [c.args[0][-1] for c in run_mock.call_args_list if os.path.basename(c.args[0][0]) == "ssh"]
            self.assertTrue(any("rm -rf -- doc-tr doc-tr.*" in cmd for cmd in ssh_calls))
            self.assertTrue(any("systemctl restart xochitl" in cmd for cmd in ssh_calls))


class TestStage3BookOpsAndRemarkableSettings(unittest.TestCase):
    def test_stage3_capabilities_move_and_rename(self):
        self.assertTrue(resolve_reader_capabilities("folder").can_move_books)
        self.assertTrue(resolve_reader_capabilities("folder").can_rename_books)
        self.assertFalse(resolve_reader_capabilities("mtp").can_move_books)
        self.assertFalse(resolve_reader_capabilities("mtp").can_rename_books)

        rm_ssh = resolve_reader_capabilities("remarkable", {"remarkable_transport": "ssh"})
        self.assertTrue(rm_ssh.can_move_books)
        self.assertTrue(rm_ssh.can_rename_books)

        rm_web = resolve_reader_capabilities("remarkable", {"remarkable_transport": "usb_web"})
        self.assertFalse(rm_web.can_move_books)
        self.assertFalse(rm_web.can_rename_books)

        rm_cloud = resolve_reader_capabilities("remarkable", {"remarkable_transport": "cloud"})
        self.assertFalse(rm_cloud.can_move_books)
        self.assertFalse(rm_cloud.can_rename_books)

    def test_mounted_folder_move_and_rename_book_with_sidecars(self):
        with tempfile.TemporaryDirectory() as tmp:
            os.makedirs(os.path.join(tmp, "Fiction"), exist_ok=True)
            book_fp = os.path.join(tmp, "Dune.epub")
            sidecar_fp = os.path.join(tmp, "Dune.sdr")
            with open(book_fp, "wb") as fh:
                fh.write(b"epub")
            os.makedirs(sidecar_fp, exist_ok=True)
            with open(os.path.join(sidecar_fp, "meta.lua"), "w", encoding="utf-8") as fh:
                fh.write("return {}")

            reader = ReaderConnectionInfo(kind="folder", name="USB", path=tmp, device_id=tmp)
            _dev, books, _folders = inspect_mounted_folder_catalog(reader)
            self.assertEqual(len(books), 1)
            bk = books[0]
            self.assertEqual(len(bk.sidecars), 1)

            # Перемещение книги и сайдкара в подпапку Fiction
            moved_fp = move_mounted_folder_book(reader, bk, "Fiction")
            self.assertEqual(moved_fp, os.path.join(tmp, "Fiction", "Dune.epub"))
            self.assertTrue(os.path.isfile(moved_fp))
            self.assertTrue(os.path.isdir(os.path.join(tmp, "Fiction", "Dune.sdr")))
            self.assertFalse(os.path.exists(book_fp))

            # Переименование без указания расширения сохраняет .epub и переименовывает сайдкар
            _dev, books2, _folders2 = inspect_mounted_folder_catalog(reader)
            renamed_fp = rename_mounted_folder_book(reader, books2[0], "Dune Messiah")
            self.assertEqual(renamed_fp, os.path.join(tmp, "Fiction", "Dune Messiah.epub"))
            self.assertTrue(os.path.isfile(renamed_fp))
            self.assertTrue(os.path.isdir(os.path.join(tmp, "Fiction", "Dune Messiah.sdr")))

            # Защита от path traversal и коллизий
            _dev, books3, _folders3 = inspect_mounted_folder_catalog(reader)
            with self.assertRaises(ValueError):
                move_mounted_folder_book(reader, books3[0], "../outside")
            with self.assertRaises(ValueError):
                rename_mounted_folder_book(reader, books3[0], "../evil")
            with open(os.path.join(tmp, "Fiction", "Other.epub"), "wb") as fh:
                fh.write(b"other")
            with self.assertRaises(FileExistsError):
                rename_mounted_folder_book(reader, books3[0], "Other")

    def test_remarkable_ssh_port_move_and_auto_restart(self):
        self.assertEqual(_parse_ssh_port({"remarkable_ssh_port": "2222"}), 2222)
        self.assertEqual(_parse_ssh_port({"remarkable_ssh_port": ""}), 22)
        with self.assertRaises(ValueError):
            _parse_ssh_port({"remarkable_ssh_port": "bad"})
        with self.assertRaises(ValueError):
            _parse_ssh_port({"remarkable_ssh_port": "99999"})

        host, user, port, _key = _resolve_ssh_conn(
            {"remarkable_host": "10.11.99.1", "remarkable_ssh_user": "root", "remarkable_ssh_port": "2222"}
        )
        self.assertEqual((host, user, port), ("10.11.99.1", "root", 2222))

        with mock.patch("core.remarkable_driver.shutil.which", return_value="/usr/bin/sftp"), mock.patch(
            "core.remarkable_driver._run_subprocess_cancellable"
        ) as run_mock:
            run_mock.return_value = mock.MagicMock(returncode=0, stdout="", stderr="")
            ok, _msg = test_remarkable_connection(
                {
                    "remarkable_transport": "ssh",
                    "remarkable_host": "10.11.99.1",
                    "remarkable_ssh_port": "2222",
                }
            )
            self.assertTrue(ok)
            cmd = run_mock.call_args.args[0]
            self.assertIn("-P", cmd)
            self.assertIn("2222", cmd)

        # move_remarkable_items_ssh делегирует обновление parent
        with mock.patch(
            "core.remarkable_driver._update_remarkable_metadata_ssh",
            return_value=["doc-1", "doc-2"],
        ) as upd_mock:
            moved = move_remarkable_items_ssh(
                ["doc-1", "doc-2"],
                parent_id="dir-42",
                settings={"remarkable_ssh_port": "2222"},
            )
            self.assertEqual(moved, ["doc-1", "doc-2"])
            upd_mock.assert_called_once()
            self.assertEqual(upd_mock.call_args.args[0], ["doc-1", "doc-2"])
            sample_meta = {"parent": ""}
            upd_mock.call_args.args[1](sample_meta, "1700000000000")
            self.assertEqual(sample_meta["parent"], "dir-42")

        # auto_restart_xochitl вызывается только при реальной загрузке с copied > 0
        with tempfile.TemporaryDirectory() as tmp:
            src_pdf = os.path.join(tmp, "Dune.pdf")
            with open(src_pdf, "wb") as fh:
                fh.write(b"%PDF-1.4\n")

            with mock.patch("core.remarkable_driver.shutil.which", return_value="/usr/bin/sftp"), mock.patch(
                "core.remarkable_driver._run_subprocess_cancellable",
                return_value=mock.MagicMock(returncode=0, stdout="", stderr=""),
            ), mock.patch("core.remarkable_driver.restart_remarkable_xochitl_ssh") as restart_mock:
                res_dry = sync_to_remarkable_ssh(
                    [src_pdf],
                    host="10.11.99.1",
                    port=2222,
                    dry_run=True,
                    auto_restart_xochitl=True,
                )
                self.assertFalse(res_dry["ui_restarted"])
                restart_mock.assert_not_called()

                res_real = sync_to_remarkable_ssh(
                    [src_pdf],
                    host="10.11.99.1",
                    port=2222,
                    dry_run=False,
                    auto_restart_xochitl=True,
                )
                self.assertTrue(res_real["ui_restarted"])
                restart_mock.assert_called_once()
                self.assertEqual(restart_mock.call_args.kwargs.get("port"), 2222)

            with mock.patch(
                "core.remarkable_driver.sync_to_remarkable_ssh",
                return_value={
                    "copied": ["Dune.pdf"],
                    "skipped": [],
                    "dry_run": False,
                    "transport": "ssh",
                    "ui_restarted": True,
                },
            ) as ssh_mock:
                sync_books_to_remarkable(
                    tmp,
                    settings={
                        "remarkable_transport": "ssh",
                        "remarkable_host": "10.11.99.1",
                        "remarkable_ssh_port": "2222",
                        "remarkable_auto_restart_xochitl": "true",
                    },
                    dry_run=False,
                )
                self.assertEqual(ssh_mock.call_args.kwargs.get("port"), 2222)
                self.assertTrue(ssh_mock.call_args.kwargs.get("auto_restart_xochitl"))

    def test_stage3_ui_move_rename_empty_trash_and_settings_sync(self):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PyQt6.QtWidgets import QApplication, QLineEdit, QPushButton, QVBoxLayout, QWidget

        from ui.controllers.delivery_settings_controller import DeliverySettingsControllerMixin
        from ui.controllers.reader_controller import ReaderController
        from ui.pages.reader_page import build_reader_page
        from ui.pages.settings.delivery import _build_device_sync_section

        app = QApplication.instance() or QApplication([])

        class _SyncWorker:
            def __init__(self, fn, parent=None):
                self._fn = fn
                self._callbacks = []
                self.finished_task = self
                self.finished = mock.MagicMock()

            def connect(self, cb):
                self._callbacks.append(cb)

            def isRunning(self):
                return False

            def start(self):
                try:
                    res = self._fn()
                    err = None
                except Exception as exc:  # noqa: BLE001
                    res = None
                    err = exc
                for cb in list(self._callbacks):
                    cb(res, err)

            def deleteLater(self):
                pass

        class _Host(ReaderController, DeliverySettingsControllerMixin, QWidget):
            def __init__(self):
                super().__init__()
                self.app_settings = {
                    "device_sync_mode": "remarkable",
                    "remarkable_transport": "ssh",
                    "remarkable_host": "10.11.99.1",
                    "remarkable_ssh_port": "2222",
                    "remarkable_ssh_user": "root",
                    "remarkable_ssh_key": "",
                    "remarkable_target_folder_id": "dir-1",
                    "remarkable_target_folder_path": "Books/Sci-Fi",
                    "remarkable_auto_restart_xochitl": "false",
                    "device_profile": "remarkable",
                    "active_user_preset": "",
                    "reader_highlight_existing": "true",
                }
                self._current_theme_tokens = {"text_secondary": "#8892A0", "status_ok": "#4CC38A"}
                self._current_eff_mode = "dark"
                self._connected_readers = [
                    ReaderConnectionInfo(kind="remarkable", name="Paper Pro", path="", device_id="usb:rm")
                ]
                self._reader_books = []
                self._reader_folders = []
                self._reader_folder_tree_nodes = ()
                self._reader_selected_folder_key = READER_FOLDER_ALL
                self._reader_capabilities = resolve_reader_capabilities("remarkable", self.app_settings)
                self._reader_book_match_keys = set()
                self._reader_loaded_signature = ("usb:rm", "remarkable:ssh:10.11.99.1")
                self._reader_scan_worker = None
                self._reader_scan_cancel = None
                self._reader_op_worker = None
                self._reader_op_cancel = None
                self._closing = False
                self._settings_rows = []
                self._settings_cards = []
                self._settings_sub_conditions = []
                self.saved_count = 0
                self.refreshed_count = 0
                self.toasts = []

            def save_app_settings(self):
                self.saved_count += 1

            def _schedule_settings_save(self, update_fbc_config=False):
                self.saved_count += 1

            def refresh_settings_visibility(self):
                pass

            def show_toast(self, msg, kind="info"):
                self.toasts.append((msg, kind))

            def refresh_reader_books(self, force=True):
                self.refreshed_count += 1

            def apply_preset_by_name(self, _name, show_alert=True):
                return False

        host = _Host()
        settings_container = QWidget()
        settings_layout = QVBoxLayout(settings_container)
        _build_device_sync_section(host, settings_layout)
        reader_page = build_reader_page(host, host)
        try:
            # Настройки reMarkable: порт, целевая папка, кнопка сброса, автоперезапуск
            self.assertIsInstance(host.remarkable_ssh_port_edit, QLineEdit)
            self.assertEqual(host.remarkable_ssh_port_edit.text(), "2222")
            self.assertEqual(host.remarkable_target_folder_edit.text(), "Books/Sci-Fi")
            self.assertIsInstance(host.btn_rm_reset_target, QPushButton)
            self.assertTrue(host.btn_rm_reset_target.isEnabled())

            # Сброс целевой папки в корень
            host.reset_remarkable_target_folder_clicked()
            self.assertEqual(host.app_settings["remarkable_target_folder_id"], "")
            self.assertEqual(host.app_settings["remarkable_target_folder_path"], "")
            self.assertEqual(host.remarkable_target_folder_edit.text(), "/")
            self.assertFalse(host.btn_rm_reset_target.isEnabled())

            # Переключение автоперезапуска xochitl
            host.on_remarkable_field_changed("remarkable_auto_restart_xochitl", "true")
            self.assertEqual(host.app_settings["remarkable_auto_restart_xochitl"], "true")

            # Переключение транспорта reMarkable обновляет capabilities вкладки Ридер и сбрасывает signature
            host.on_remarkable_field_changed("remarkable_transport", "usb_web")
            self.assertIsNone(host._reader_loaded_signature)
            self.assertFalse(host._reader_capabilities.can_move_books)

            host.on_remarkable_field_changed("remarkable_transport", "ssh")
            self.assertTrue(host._reader_capabilities.can_move_books)

            # Перемещение книги, переименование книги и очистка Корзины через контроллер
            books = [
                _make_book("Dune", object_id="doc-1", storage_id="remarkable"),
                _make_book("Old", object_id="doc-tr", parent_id="trash", storage_id="remarkable"),
            ]
            folders = [
                _make_folder("Sci-Fi", object_id="dir-sf", storage_id="remarkable"),
                _make_folder("OldDir", object_id="dir-tr", parent_id="trash", storage_id="remarkable"),
            ]
            host._reader_books = list(books)
            host._reader_folders = list(folders)
            host._populate_reader_folder_tree(books, folders)
            host._populate_reader_table(books)

            # Выделяем первую видимую книгу (Dune)
            for r in range(host.reader_table.rowCount()):
                if not host.reader_table.isRowHidden(r):
                    host.reader_table.selectRow(r)
                    break
            app.processEvents()

            with mock.patch("ui.controllers.reader_controller.BackgroundTaskWorker", _SyncWorker), mock.patch(
                "ui.controllers.reader_controller.QInputDialog.getItem", return_value=("Sci-Fi", True)
            ), mock.patch(
                "ui.controllers.reader_controller.move_remarkable_items_ssh", return_value=["doc-1"]
            ) as move_mock:
                self.assertTrue(host.move_selected_reader_books())
                move_mock.assert_called_once()
                self.assertEqual(move_mock.call_args.args[0], ["doc-1"])
                self.assertEqual(move_mock.call_args.kwargs.get("parent_id"), "dir-sf")

            with mock.patch("ui.controllers.reader_controller.BackgroundTaskWorker", _SyncWorker), mock.patch(
                "ui.controllers.reader_controller.QInputDialog.getText", return_value=("Dune (Edited)", True)
            ), mock.patch("ui.controllers.reader_controller.rename_remarkable_item_ssh") as ren_mock:
                self.assertTrue(host.rename_selected_reader_book())
                ren_mock.assert_called_once()
                self.assertEqual(ren_mock.call_args.args[:2], ("doc-1", "Dune (Edited)"))

            with mock.patch("ui.controllers.reader_controller.BackgroundTaskWorker", _SyncWorker), mock.patch(
                "ui.controllers.reader_controller.show_themed_confirm", return_value=True
            ), mock.patch(
                "ui.controllers.reader_controller.delete_remarkable_items_ssh", return_value=["doc-tr", "dir-tr"]
            ) as del_mock:
                self.assertTrue(host.empty_reader_trash())
                del_mock.assert_called_once()
                self.assertEqual(sorted(del_mock.call_args.args[0]), ["dir-tr", "doc-tr"])
                self.assertTrue(del_mock.call_args.kwargs.get("permanent"))
        finally:
            if reader_page is not None:
                reader_page.close()
                reader_page.deleteLater()
            settings_container.close()
            settings_container.deleteLater()
            host.close()
            host.deleteLater()
            app.processEvents()


class TestStage4StorageMoveFolderUploadAndDnD(unittest.TestCase):
    def test_stage4_capabilities_upload_and_df_k_storage_parsing(self):
        self.assertTrue(resolve_reader_capabilities("folder").can_upload_books)
        self.assertTrue(resolve_reader_capabilities("mtp").can_upload_books)
        self.assertTrue(resolve_reader_capabilities("remarkable", {"remarkable_transport": "ssh"}).can_upload_books)
        self.assertTrue(resolve_reader_capabilities("remarkable", {"remarkable_transport": "usb_web"}).can_upload_books)
        self.assertFalse(resolve_reader_capabilities("remarkable", {"remarkable_transport": "cloud"}).can_upload_books)

        # Стандартный вывод `df -k`
        df_std = (
            "Filesystem           1K-blocks      Used Available Use% Mounted on\n"
            "/dev/mmcblk2p4        6553600   1553600   5000000  24% /home\n"
        )
        self.assertEqual(_parse_df_k_output(df_std), (6553600 * 1024, 5000000 * 1024))

        # Перенесённое длинное имя ФС на отдельную строку
        df_wrap = (
            "Filesystem           1K-blocks      Used Available Use% Mounted on\n"
            "/dev/mapper/very-long-volume-name\n"
            "                      1048576    248576    800000  24% /home\n"
        )
        self.assertEqual(_parse_df_k_output(df_wrap), (1048576 * 1024, 800000 * 1024))
        self.assertEqual(_parse_df_k_output(""), (0, 0))

        with mock.patch("core.remarkable_driver.shutil.which", return_value="/usr/bin/ssh"), mock.patch(
            "core.remarkable_driver._run_subprocess_cancellable",
            return_value=mock.MagicMock(returncode=0, stdout=df_std, stderr=""),
        ):
            st = get_remarkable_storage_ssh({"remarkable_host": "10.11.99.1", "remarkable_ssh_port": "22"})
            self.assertIsNotNone(st)
            assert st is not None
            self.assertEqual(st.max_capacity, 6553600 * 1024)
            self.assertEqual(st.free_space, 5000000 * 1024)

    def test_mounted_folder_move_and_upload_books(self):
        with tempfile.TemporaryDirectory() as tmp:
            os.makedirs(os.path.join(tmp, "Fiction", "Sci-Fi"), exist_ok=True)
            os.makedirs(os.path.join(tmp, "Archive"), exist_ok=True)
            reader = ReaderConnectionInfo(kind="folder", name="USB", path=tmp, device_id=tmp)

            # Перемещение подпапки Fiction/Sci-Fi в Archive
            moved_abs = move_mounted_folder(reader, "Fiction/Sci-Fi", "Archive")
            self.assertEqual(moved_abs, os.path.join(tmp, "Archive", "Sci-Fi"))
            self.assertTrue(os.path.isdir(moved_abs))
            self.assertFalse(os.path.exists(os.path.join(tmp, "Fiction", "Sci-Fi")))

            # Перемещение обратно в корень
            moved_root = move_mounted_folder(reader, "Archive/Sci-Fi", "")
            self.assertEqual(moved_root, os.path.join(tmp, "Sci-Fi"))
            self.assertTrue(os.path.isdir(moved_root))

            # Защита от перемещения в себя / подпапку / path traversal / коллизии
            os.makedirs(os.path.join(tmp, "Sci-Fi", "Sub"), exist_ok=True)
            with self.assertRaises(ValueError):
                move_mounted_folder(reader, "Sci-Fi", "Sci-Fi")
            with self.assertRaises(ValueError):
                move_mounted_folder(reader, "Sci-Fi", "Sci-Fi/Sub")
            with self.assertRaises(ValueError):
                move_mounted_folder(reader, "../escape", "Archive")
            os.makedirs(os.path.join(tmp, "Archive", "Sci-Fi"), exist_ok=True)
            with self.assertRaises(FileExistsError):
                move_mounted_folder(reader, "Sci-Fi", "Archive")

            # Прямая загрузка книг в подпапку USB-тома
            with tempfile.TemporaryDirectory() as src_dir:
                b1 = os.path.join(src_dir, "Hyperion.epub")
                with open(b1, "wb") as fh:
                    fh.write(b"epub-data")
                copied = upload_mounted_folder_books(reader, [b1], "Fiction")
                self.assertEqual(copied, [os.path.join(tmp, "Fiction", "Hyperion.epub")])
                self.assertTrue(os.path.isfile(copied[0]))

    def test_stage4_ui_move_folder_upload_dnd_and_epub_download_name(self):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PyQt6.QtWidgets import QApplication, QWidget

        from ui.controllers.reader_controller import ReaderController
        from ui.pages.reader_page import READER_BOOKS_MIME_TYPE, build_reader_page

        app = QApplication.instance() or QApplication([])

        class _SyncWorker:
            def __init__(self, fn, parent=None):
                self._fn = fn
                self._callbacks = []
                self.finished_task = self
                self.finished = mock.MagicMock()

            def connect(self, cb):
                self._callbacks.append(cb)

            def isRunning(self):
                return False

            def start(self):
                try:
                    res = self._fn()
                    err = None
                except Exception as exc:  # noqa: BLE001
                    res = None
                    err = exc
                for cb in list(self._callbacks):
                    cb(res, err)

            def deleteLater(self):
                pass

        class _Host(ReaderController, QWidget):
            def __init__(self):
                super().__init__()
                self.app_settings = {
                    "remarkable_transport": "ssh",
                    "remarkable_host": "10.11.99.1",
                    "remarkable_ssh_port": "2222",
                    "remarkable_ssh_user": "root",
                    "remarkable_ssh_key": "",
                    "remarkable_target_folder_id": "dir-sf",
                    "remarkable_target_folder_path": "Fiction/Sci-Fi",
                    "remarkable_auto_restart_xochitl": "true",
                    "device_profile": "remarkable",
                    "active_user_preset": "",
                    "reader_highlight_existing": "true",
                }
                self._current_theme_tokens = {"text_secondary": "#8892A0", "status_ok": "#4CC38A"}
                self._current_eff_mode = "dark"
                self._connected_readers = [
                    ReaderConnectionInfo(kind="remarkable", name="Paper Pro", path="", device_id="usb:rm")
                ]
                self._reader_books = []
                self._reader_folders = []
                self._reader_folder_tree_nodes = ()
                self._reader_selected_folder_key = READER_FOLDER_ALL
                self._reader_capabilities = resolve_reader_capabilities("remarkable", self.app_settings)
                self._reader_book_match_keys = set()
                self._reader_loaded_signature = None
                self._reader_scan_worker = None
                self._reader_scan_cancel = None
                self._reader_op_worker = None
                self._reader_op_cancel = None
                self._closing = False
                self.toasts = []
                self.refreshed_count = 0

            def save_app_settings(self):
                pass

            def show_toast(self, msg, kind="info"):
                self.toasts.append((msg, kind))

            def refresh_reader_books(self, force=True):
                self.refreshed_count += 1

            def apply_preset_by_name(self, _name, show_alert=True):
                return False

        host = _Host()
        page = build_reader_page(host, host)
        try:
            host._sync_reader_device_selector()
            self.assertFalse(host.btn_reader_upload.isHidden())
            self.assertTrue(host.reader_table.dragEnabled())

            books = [
                _make_book("Dune", object_id="doc-1", storage_id="remarkable"),
                _make_book("Old", object_id="doc-tr", parent_id="trash", storage_id="remarkable"),
            ]
            folders = [
                _make_folder("Fiction", object_id="dir-fic", storage_id="remarkable"),
                _make_folder("Fiction/Sci-Fi", object_id="dir-sf", parent_id="dir-fic", storage_id="remarkable"),
                _make_folder("Archive", object_id="dir-arch", storage_id="remarkable"),
            ]
            host._reader_books = list(books)
            host._reader_folders = list(folders)
            host._populate_reader_folder_tree(books, folders)
            host._populate_reader_table(books)

            # _collect_reader_move_targets с exclude_prefix исключает саму папку и её подпапки
            targets = host._collect_reader_move_targets(exclude_prefix="Fiction")
            target_paths = [t[1] for t in targets]
            self.assertIn("Archive", target_paths)
            self.assertNotIn("Fiction", target_paths)
            self.assertNotIn("Fiction/Sci-Fi", target_paths)

            # Перемещение целевой папки обновляет remarkable_target_folder_path
            sf_node = find_folder_node(host._reader_folder_tree_nodes, "Fiction/Sci-Fi")
            self.assertIsNotNone(sf_node)
            with mock.patch("ui.controllers.reader_controller.BackgroundTaskWorker", _SyncWorker), mock.patch(
                "ui.controllers.reader_controller.QInputDialog.getItem", return_value=("Archive", True)
            ), mock.patch(
                "ui.controllers.reader_controller.move_remarkable_items_ssh", return_value=["dir-sf"]
            ) as move_dir_mock:
                self.assertTrue(host.move_reader_folder(sf_node))
                move_dir_mock.assert_called_once()
                self.assertEqual(move_dir_mock.call_args.args[0], ["dir-sf"])
                self.assertEqual(move_dir_mock.call_args.kwargs.get("parent_id"), "dir-arch")
                self.assertEqual(host.app_settings["remarkable_target_folder_path"], "Archive/Sci-Fi")

            # Прямая загрузка книги в папку Archive по SSH (с parent_id, port и auto_restart_xochitl)
            arch_node = find_folder_node(host._reader_folder_tree_nodes, "Archive")
            self.assertIsNotNone(arch_node)
            with tempfile.TemporaryDirectory() as tmp:
                pdf_fp = os.path.join(tmp, "NewBook.pdf")
                with open(pdf_fp, "wb") as fh:
                    fh.write(b"%PDF-1.4\n")
                with mock.patch("ui.controllers.reader_controller.BackgroundTaskWorker", _SyncWorker), mock.patch(
                    "ui.controllers.reader_controller.sync_to_remarkable_ssh",
                    return_value={"copied": ["NewBook.pdf"], "skipped": [], "dry_run": False, "transport": "ssh", "ui_restarted": True},
                ) as up_mock:
                    self.assertTrue(host.upload_books_to_reader_folder(target_node=arch_node, files=[pdf_fp]))
                    up_mock.assert_called_once()
                    self.assertEqual(up_mock.call_args.kwargs.get("parent_id"), "dir-arch")
                    self.assertEqual(up_mock.call_args.kwargs.get("port"), 2222)
                    self.assertTrue(up_mock.call_args.kwargs.get("auto_restart_xochitl"))

            # Drag-and-Drop: mimeData таблицы и перенос книги на папку Archive
            mime = host.reader_table.mimeData([host.reader_table.item(0, 0)])
            self.assertTrue(mime.hasFormat(READER_BOOKS_MIME_TYPE))
            decoded_ids = json.loads(bytes(mime.data(READER_BOOKS_MIME_TYPE)).decode("utf-8"))
            self.assertEqual(decoded_ids, ["doc-1"])

            with mock.patch("ui.controllers.reader_controller.BackgroundTaskWorker", _SyncWorker), mock.patch(
                "ui.controllers.reader_controller.move_remarkable_items_ssh", return_value=["doc-1"]
            ) as dnd_mock:
                self.assertTrue(host.on_reader_books_dropped_on_folder(decoded_ids, "Archive"))
                dnd_mock.assert_called_once()
                self.assertEqual(dnd_mock.call_args.args[0], ["doc-1"])
                self.assertEqual(dnd_mock.call_args.kwargs.get("parent_id"), "dir-arch")

            # В Корзине drag отключён
            self.assertTrue(host._select_reader_folder_by_key(READER_FOLDER_TRASH))
            self.assertFalse(host.reader_table.dragEnabled())
        finally:
            if page is not None:
                page.close()
                page.deleteLater()
            host.close()
            host.deleteLater()
            app.processEvents()


if __name__ == "__main__":
    unittest.main()
