"""Offscreen-тесты адаптеров локальной библиотеки: раннер, фоновый I/O, диалоги и дерево книг."""

from __future__ import annotations

import os
import sqlite3
import tempfile
import unittest
from dataclasses import dataclass
from typing import Any
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6.QtCore import QObject, QPoint, Qt, QTimer, pyqtSignal
from PyQt6.QtGui import QColor
from PyQt6.QtWidgets import (
    QApplication,
    QComboBox,
    QLabel,
    QLineEdit,
    QListWidget,
    QMenu,
    QPushButton,
    QTextBrowser,
    QTreeWidget,
    QWidget,
)

from core.library_models import BackupStats
from core.user_state import make_book_key
from ui.controllers.library_controller import LibraryController
from ui.controllers.library_task_runner import LibraryTaskRunner
from ui.controllers.library_tree_view import LibraryTreeViewMixin
from ui.dialogs.library_dialogs import BackupImportModeDialog, ManageShelvesDialog

_APP = QApplication.instance() or QApplication([])


class _SyncBgWorker(QObject):
    """Синхронный тестовый заменитель BackgroundTaskWorker для детерминированных offscreen-тестов."""

    finished_task = pyqtSignal(object, object)
    finished = pyqtSignal()

    def __init__(self, fn, parent=None):
        super().__init__(parent)
        self._fn = fn
        self._running = False

    def isRunning(self) -> bool:
        return self._running

    def start(self) -> None:
        self._running = True
        try:
            res = self._fn()
            err = None
        except Exception as exc:
            res = None
            err = exc
        finally:
            self._running = False
        self.finished_task.emit(res, err)
        self.finished.emit()


class _ManualBgWorker(QObject):
    """Управляемый тестовый воркер с ручным завершением для проверки latest-wins и _closing."""

    finished_task = pyqtSignal(object, object)
    finished = pyqtSignal()

    def __init__(self, fn, parent=None):
        super().__init__(parent)
        self._fn = fn
        self._running = False
        self.waited_ms: list[int] = []

    def isRunning(self) -> bool:
        return self._running

    def start(self) -> None:
        self._running = True

    def wait(self, timeout_ms: int) -> bool:
        self.waited_ms.append(timeout_ms)
        self._running = False
        return True

    def complete(self, result: Any = None, error: Exception | None = None) -> None:
        self._running = False
        self.finished_task.emit(result, error)
        self.finished.emit()


@dataclass
class _FakeShelf:
    id: int
    name: str
    color_hex: str = "#4A90E2"


class _FakeUserStatePort:
    """Минимальный in-memory фейк UserStatePort для тестирования диалогов без SQLite."""

    def __init__(self) -> None:
        self._next_id = 1
        self._shelves: dict[int, _FakeShelf] = {}

    def list_shelves(self) -> list[_FakeShelf]:
        return sorted(self._shelves.values(), key=lambda s: (s.name.lower(), s.id))

    def get_shelf(self, shelf_id: int) -> _FakeShelf | None:
        return self._shelves.get(int(shelf_id))

    def create_shelf(self, name: str) -> _FakeShelf:
        if any(s.name == name for s in self._shelves.values()):
            raise sqlite3.IntegrityError("UNIQUE constraint failed: shelves.name")
        sh = _FakeShelf(id=self._next_id, name=name)
        self._next_id += 1
        self._shelves[sh.id] = sh
        return sh

    def rename_shelf(self, shelf_id: int, new_name: str) -> None:
        if any(s.name == new_name and s.id != shelf_id for s in self._shelves.values()):
            raise sqlite3.IntegrityError("UNIQUE constraint failed: shelves.name")
        self._shelves[shelf_id].name = new_name

    def update_shelf_color(self, shelf_id: int, color_hex: str) -> None:
        self._shelves[shelf_id].color_hex = color_hex

    def delete_shelf(self, shelf_id: int) -> None:
        self._shelves.pop(shelf_id, None)


class TestLibraryTaskRunner(unittest.TestCase):
    def test_latest_wins_drops_stale_result_and_respects_closing(self):
        created: list[_ManualBgWorker] = []

        def _factory():
            def _ctor(fn, parent=None):
                w = _ManualBgWorker(fn, parent=parent)
                created.append(w)
                return w

            return _ctor

        class _Host:
            _closing = False

        host = _Host()
        runner = LibraryTaskRunner(host, bg_worker_factory=_factory)
        received: list[Any] = []

        self.assertTrue(runner.run_latest_query("adv", lambda: "first", lambda r, e: received.append(r)))
        self.assertTrue(runner.run_latest_query("adv", lambda: "second", lambda r, e: received.append(r)))
        self.assertEqual(len(created), 2)

        # Первый ответ устарел — игнорируется
        created[0].complete("first")
        self.assertEqual(received, [])

        # Второй ответ актуален — доставляется
        created[1].complete("second")
        self.assertEqual(received, ["second"])

        # При _closing новый запуск невозможен, а поздние сигналы игнорируются
        self.assertTrue(runner.run_latest_query("preview", lambda: "third", lambda r, e: received.append(r)))
        host._closing = True
        created[2].complete("third")
        self.assertEqual(received, ["second"])
        self.assertFalse(runner.run_latest_query("adv", lambda: "fourth", lambda r, e: received.append(r)))

    def test_drain_all_workers_waits_for_query_and_preview_workers_and_stops_timer(self):
        created: list[_ManualBgWorker] = []

        def _factory():
            def _ctor(fn, parent=None):
                w = _ManualBgWorker(fn, parent=parent)
                created.append(w)
                return w

            return _ctor

        class _Host:
            _closing = False

        host = _Host()
        timer = QTimer()
        timer.setSingleShot(True)
        timer.start(60_000)
        host._lib_preview_timer = timer

        runner = LibraryTaskRunner(host, bg_worker_factory=_factory)
        runner.run_latest_query("books", lambda: 1, lambda r, e: None)
        runner.run_latest_query("preview", lambda: 2, lambda r, e: None)
        self.assertEqual(len(created), 2)
        self.assertTrue(timer.isActive())

        runner.drain_all_workers(timeout_ms=1500)
        self.assertFalse(timer.isActive())
        self.assertEqual(created[0].waited_ms, [1500])
        self.assertEqual(created[1].waited_ms, [1500])

    def test_blocks_queries_during_indexing_unless_allowed(self):
        class _FakeIdx:
            def isRunning(self) -> bool:
                return True

        class _Host:
            _closing = False
            _inpx_index_worker = _FakeIdx()

        host = _Host()
        runner = LibraryTaskRunner(host, bg_worker_factory=lambda: _SyncBgWorker)
        seen: list[str] = []

        self.assertFalse(runner.run_latest_query("books", lambda: "no", lambda r, e: seen.append(r)))
        self.assertTrue(
            runner.run_latest_query(
                "backup",
                lambda: "yes",
                lambda r, e: seen.append(r),
                allow_during_indexing=True,
            )
        )
        self.assertEqual(seen, ["yes"])


class _DummyLibraryIOController(LibraryController):
    """Минимальный контроллер для проверки фонового I/O без поднятия всего MainWindow."""

    def __init__(self, base_dir: str) -> None:
        self.base_dir = base_dir
        self.app_settings: dict[str, Any] = {}
        self._closing = False
        self.saved_count = 0
        self.shelves_refreshed = 0
        self.state_mutated = 0
        self.notifications: list[tuple[str, str]] = []
        self.lbl_user_state_db_path = QLabel("")

    def save_app_settings(self) -> None:
        self.saved_count += 1

    def _refresh_library_shelves_filter(self) -> None:
        self.shelves_refreshed += 1

    def _after_library_state_mutated(self, *, recheck_filter: bool = True) -> None:
        self.state_mutated += 1

    def _notify_library_info(self, title: str, text: str) -> None:
        self.notifications.append((title, text))


class TestLibraryBackgroundIO(unittest.TestCase):
    def test_switch_user_state_db_copies_atomically_in_background_worker(self):
        with tempfile.TemporaryDirectory() as td:
            ctrl = _DummyLibraryIOController(td)
            store = ctrl._get_user_state_store()
            store.create_shelf("Избранное")
            old_path = ctrl._get_user_state_db_path()
            new_path = os.path.join(td, "synced", "user_state.db")
            self.assertTrue(os.path.isfile(old_path))

            with patch("ui.controllers.library_controller.BackgroundTaskWorker", _SyncBgWorker):
                ctrl._switch_user_state_db_path(new_path, save_empty=False)

            self.assertTrue(os.path.isfile(new_path))
            self.assertEqual(ctrl.app_settings["user_state_db_path"], os.path.abspath(new_path))
            self.assertEqual(ctrl.saved_count, 1)
            self.assertEqual(ctrl.shelves_refreshed, 1)
            self.assertEqual(ctrl.state_mutated, 1)
            self.assertEqual(ctrl.lbl_user_state_db_path.text(), os.path.abspath(new_path))
            self.assertEqual(len(ctrl.notifications), 1)
            self.assertEqual([s.name for s in ctrl._get_user_state_store().list_shelves()], ["Избранное"])
            ctrl._close_user_state_store()

    def test_export_import_json_and_export_csv_run_via_background_worker(self):
        with tempfile.TemporaryDirectory() as td:
            ctrl = _DummyLibraryIOController(td)
            json_path = os.path.join(td, "backup.json")
            csv_path = os.path.join(td, "reading.csv")

            class _FakeBackupService:
                def __init__(self) -> None:
                    self.calls: list[tuple[str, Any]] = []

                def export_json(self, path: str) -> BackupStats:
                    self.calls.append(("export_json", path))
                    return BackupStats(items=5, shelves=2)

                def import_json(self, path: str, *, mode: str) -> BackupStats:
                    self.calls.append(("import_json", (path, mode)))
                    return BackupStats(items=3, shelves=1)

                def export_csv(self, path: str) -> int:
                    self.calls.append(("export_csv", path))
                    return 5

            fake_svc = _FakeBackupService()
            ctrl._lib_backup_service = fake_svc

            with (
                patch("ui.controllers.library_controller.BackgroundTaskWorker", _SyncBgWorker),
                patch(
                    "ui.controllers.library_controller.QFileDialog.getSaveFileName",
                    side_effect=[(json_path, ""), (csv_path, "")],
                ),
                patch(
                    "ui.controllers.library_controller.QFileDialog.getOpenFileName",
                    return_value=(json_path, ""),
                ),
                patch.object(BackupImportModeDialog, "ask", return_value="merge"),
            ):
                ctrl.export_user_state_json_clicked()
                ctrl.import_user_state_json_clicked()
                ctrl.export_user_state_csv_clicked()

            self.assertEqual(
                fake_svc.calls,
                [
                    ("export_json", json_path),
                    ("import_json", (json_path, "merge")),
                    ("export_csv", csv_path),
                ],
            )
            self.assertEqual(len(ctrl.notifications), 3)
            self.assertEqual(ctrl.shelves_refreshed, 1)
            self.assertEqual(ctrl.state_mutated, 1)
            ctrl._close_user_state_store()
            ctrl._close_library_index()


class TestLibraryDialogs(unittest.TestCase):
    def test_backup_import_mode_dialog_choices(self):
        dlg_merge = BackupImportModeDialog()
        dlg_merge.btn_merge.click()
        self.assertEqual(dlg_merge.selected_mode, "merge")
        dlg_merge.deleteLater()

        dlg_over = BackupImportModeDialog()
        dlg_over.btn_overwrite.click()
        self.assertEqual(dlg_over.selected_mode, "overwrite")
        dlg_over.deleteLater()

        dlg_cancel = BackupImportModeDialog()
        dlg_cancel.btn_cancel.click()
        self.assertIsNone(dlg_cancel.selected_mode)
        dlg_cancel.deleteLater()

    def test_manage_shelves_dialog_crud_with_fake_port(self):
        fake_store = _FakeUserStatePort()
        shelves_events: list[str] = []
        mutated_events: list[str] = []

        dlg = ManageShelvesDialog(
            fake_store,
            on_shelves_changed=lambda: shelves_events.append("shelves"),
            on_state_mutated=lambda: mutated_events.append("mutated"),
        )
        try:
            self.assertEqual(dlg.shelves_list.count(), 0)
            self.assertFalse(dlg.lbl_empty.isHidden())
            self.assertFalse(dlg.btn_rename.isEnabled())
            self.assertFalse(dlg.btn_color.isEnabled())
            self.assertFalse(dlg.btn_delete.isEnabled())

            # 1. Создание полки
            with patch("ui.dialogs.library_dialogs.ask_themed_text", return_value=("Фантастика", True)):
                dlg._on_add()
            self.assertEqual(dlg.shelves_list.count(), 1)
            self.assertTrue(dlg.lbl_empty.isHidden())
            self.assertTrue(dlg.btn_rename.isEnabled())
            self.assertEqual(len(shelves_events), 1)

            # 2. Дубликат имени вызывает предупреждение
            with (
                patch("ui.dialogs.library_dialogs.ask_themed_text", return_value=("Фантастика", True)),
                patch("ui.dialogs.library_dialogs.show_themed_message") as mock_warn,
            ):
                dlg._on_add()
                mock_warn.assert_called_once()
            self.assertEqual(dlg.shelves_list.count(), 1)

            # 3. Переименование
            with patch("ui.dialogs.library_dialogs.ask_themed_text", return_value=("Научная фантастика", True)):
                dlg._on_rename()
            self.assertEqual(fake_store.list_shelves()[0].name, "Научная фантастика")
            self.assertEqual(len(shelves_events), 2)

            # 4. Смена цвета
            with patch("ui.dialogs.library_dialogs.QColorDialog.getColor", return_value=QColor("#22AA55")):
                dlg._on_color()
            self.assertEqual(fake_store.list_shelves()[0].color_hex.lower(), "#22aa55")
            self.assertEqual(len(shelves_events), 3)

            # 5. Удаление
            with patch("ui.dialogs.library_dialogs.show_themed_confirm", return_value=True):
                dlg._on_delete()
            self.assertEqual(dlg.shelves_list.count(), 0)
            self.assertFalse(dlg.lbl_empty.isHidden())
            self.assertEqual(len(shelves_events), 4)
            self.assertEqual(len(mutated_events), 1)
        finally:
            dlg.deleteLater()
            _APP.processEvents()


@dataclass
class _FakeReadingItem:
    book_key: str
    status: str
    rating: int | None = None
    progress_pct: int = 0
    user_note: str = ""


class _RichFakeUserStatePort(_FakeUserStatePort):
    """Фейк UserStatePort с поддержкой статусов, полок и подсчёта обращений (контроль N+1)."""

    def __init__(self) -> None:
        super().__init__()
        self._items: dict[str, _FakeReadingItem] = {}
        self._book_shelves: dict[str, set[int]] = {}
        self.get_book_shelf_ids_calls = 0
        self.bulk_status_calls: list[tuple[int, str | None]] = []
        self.set_shelf_calls: list[tuple[str, int, bool]] = []

    def set_status_direct(
        self,
        book: dict[str, Any],
        status: str,
        *,
        rating: int | None = None,
        progress_pct: int = 0,
        note: str = "",
    ) -> None:
        key = make_book_key(book)
        self._items[key] = _FakeReadingItem(
            book_key=key, status=status, rating=rating, progress_pct=progress_pct, user_note=note
        )

    def get_item(self, *, book_row: dict[str, Any]) -> _FakeReadingItem | None:
        return self._items.get(make_book_key(book_row))

    def get_book_shelf_ids(self, book_key: Any = None, *, book_row: dict[str, Any] | None = None) -> set[int]:
        self.get_book_shelf_ids_calls += 1
        key = book_key or (make_book_key(book_row) if book_row is not None else "")
        return set(self._book_shelves.get(key, set()))

    def set_book_shelf(self, book_or_key: Any, shelf_id: int, present: bool) -> None:
        key = make_book_key(book_or_key) if isinstance(book_or_key, dict) else str(book_or_key)
        self.set_shelf_calls.append((key, shelf_id, present))
        s = self._book_shelves.setdefault(key, set())
        if present:
            s.add(shelf_id)
        else:
            s.discard(shelf_id)

    def set_status_bulk(self, book_rows, status: str | None) -> None:
        self.bulk_status_calls.append((len(book_rows), status))

    def matches_filter(
        self,
        book_row: dict[str, Any],
        *,
        status_filter: str = "all",
        shelf_id: int | None = None,
    ) -> bool:
        item = self.get_item(book_row=book_row)
        if status_filter != "all":
            if status_filter == "unread":
                if item is not None and item.status in ("read", "dropped"):
                    return False
            elif item is None or item.status != status_filter:
                return False
        if shelf_id is not None and shelf_id not in self.get_book_shelf_ids(book_row=book_row):
            return False
        return True

    def compute_series_progress(self, book_rows) -> tuple[int, int, int]:
        total = len(book_rows)
        marked = 0
        read = 0
        for bk in book_rows:
            it = self.get_item(book_row=bk)
            if it is not None:
                marked += 1
                if it.status == "read":
                    read += 1
        return read, marked, total


class _DummyTreeHost(QWidget, LibraryTreeViewMixin):
    """Минимальный хост-виджет для offscreen-тестирования LibraryTreeViewMixin."""

    def __init__(self, store: _RichFakeUserStatePort) -> None:
        super().__init__()
        self._store = store
        self._closing = False
        self.lib_entity_list = QListWidget(self)
        self.lib_book_tree = QTreeWidget(self)
        self.lib_book_tree.setColumnCount(6)
        self.lib_book_tree.itemChanged.connect(self.on_library_tree_item_changed)
        self.lbl_lib_results_info = QLabel(self)
        self.btn_lib_clear_checks = QPushButton(self)
        self.btn_lib_add_to_converter = QPushButton(self)
        self.btn_lib_send_to_reader = QPushButton(self)
        self.lib_tracker_bar = QWidget(self)
        self.lib_tracker_status_combo = QComboBox(self)
        for val in ("", "want", "reading", "read", "dropped"):
            self.lib_tracker_status_combo.addItem(val or "none", val)
        self.btn_lib_tracker_shelves = QPushButton(self)
        self.lib_tracker_note_edit = QLineEdit(self)
        self.lib_book_details = QTextBrowser(self)
        self.lib_book_cover = QLabel(self)

        self.sent_to_converter: list[list[dict[str, Any]]] = []
        self.sent_to_reader: list[list[dict[str, Any]]] = []
        self.series_calls: list[tuple[str, Any]] = []
        self.state_mutated_count = 0
        self.reader_book_ids: set[int] = set()

    def _get_user_state_store(self) -> _RichFakeUserStatePort:
        return self._store

    def is_library_book_on_reader(self, book: dict[str, Any]) -> bool:
        return book.get("id") in self.reader_book_ids

    def _get_reader_highlight_color(self) -> QColor:
        return QColor("#10B981")

    def _send_library_books_to_converter(self, books) -> None:
        self.sent_to_converter.append(list(books))

    def _send_library_books_to_reader(self, books) -> None:
        self.sent_to_reader.append(list(books))

    def add_library_series_to_converter(self, ref_book) -> None:
        self.series_calls.append(("add_series", ref_book))

    def add_unread_library_series_to_converter(self, ref_book) -> None:
        self.series_calls.append(("add_unread", ref_book))

    def mark_library_series_status(self, ref_book, status) -> None:
        self.series_calls.append(("mark_status", status))

    def _after_library_state_mutated(self, *, recheck_filter: bool = True) -> None:
        self.state_mutated_count += 1

    def _prompt_create_new_shelf(self):
        return self._store.create_shelf("Новая полка")


class TestLibraryTreeViewMixin(unittest.TestCase):
    def test_tree_rendering_cascading_checks_highlights_and_left_genres(self):
        store = _RichFakeUserStatePort()
        books = [
            {
                "id": 1,
                "libid": "101",
                "author": "Иванов Иван",
                "series": "Цикл",
                "serno": "1",
                "title": "Книга 1",
                "size": 2048,
                "librate": 5,
                "date": "2023-01-01",
                "genres": "sf",
                "file": "101",
                "ext": "fb2",
            },
            {
                "id": 2,
                "libid": "102",
                "author": "Иванов Иван",
                "series": "Цикл",
                "serno": "2",
                "title": "Книга 2",
                "size": 4096,
                "librate": 3,
                "date": "2023-02-01",
                "genres": "sf",
                "file": "102",
                "ext": "fb2",
            },
        ]
        store.set_status_direct(books[0], "read", rating=5, note="Отлично")
        host = _DummyTreeHost(store)
        host.reader_book_ids.add(2)
        try:
            host._populate_library_book_tree(books)
            self.assertEqual(host.lib_book_tree.topLevelItemCount(), 1)
            author_item = host.lib_book_tree.topLevelItem(0)
            series_item = author_item.child(0)
            self.assertIn("[1 / 2]", series_item.text(0))
            self.assertIn("✔", series_item.child(0).text(0))
            self.assertIn("✓", series_item.child(1).text(0))

            # Каскадные чекбоксы: отметка серии отмечает обе книги
            series_item.setCheckState(0, Qt.CheckState.Checked)
            self.assertEqual(len(host._collect_checked_books()), 2)
            self.assertEqual(author_item.checkState(0), Qt.CheckState.Checked)
            self.assertFalse(host.btn_lib_clear_checks.isHidden())

            # Сброс чекбоксов очищает все отметки
            host.clear_library_checked_books()
            self.assertEqual(host._collect_checked_books(), [])
            self.assertTrue(host.btn_lib_clear_checks.isHidden())

            # Синхронизация карточки трекера и безопасный HTML
            host._sync_library_card_tracker(books[0])
            self.assertEqual(host.lib_tracker_status_combo.currentData(), "read")
            self.assertEqual(host.lib_tracker_note_edit.text(), "Отлично")
            host._render_book_details_html({**books[0], "title": "<script>x</script>"}, details=None)
            self.assertNotIn("<script>", host.lib_book_details.toHtml())

            # Левый список жанров фильтруется и сортируется
            host._apply_library_left_rows(
                "genres",
                [{"code": "sf", "count": 10}, {"code": "detective", "count": 5}],
                "sf",
            )
            self.assertEqual(host.lib_entity_list.count(), 1)
        finally:
            host.deleteLater()
            _APP.processEvents()

    def test_declarative_context_menu_single_vs_multi_and_exec_dispatch(self):
        store = _RichFakeUserStatePort()
        sh1 = store.create_shelf("Избранное")
        sh2 = store.create_shelf("Классика")
        b1 = {"id": 1, "libid": "1", "author": "Автор", "series": "Сага", "title": "Том 1"}
        b2 = {"id": 2, "libid": "2", "author": "Автор", "series": "", "title": "Одиночная"}
        store.set_status_direct(b1, "reading")
        store.set_book_shelf(b1, sh1.id, True)
        store.set_book_shelf(b2, sh1.id, True)
        store.set_book_shelf(b1, sh2.id, True)

        host = _DummyTreeHost(store)
        try:
            # 1 книга с серией: статус checkable, пункты серии присутствуют
            single_specs = host._build_tree_context_menu_spec([b1], ref_book=b1)
            status_spec = next(
                s for s in single_specs if s.submenu and any(sub.checkable and sub.checked for sub in s.submenu)
            )
            self.assertTrue(all(sub.checkable for sub in status_spec.submenu))
            self.assertTrue(any(s.handler is not None and "Сага" in s.label for s in single_specs))

            # N книг без серии: проверка отсутствия N+1 по полкам (1 вызов на книгу, а не shelves * books)
            store.get_book_shelf_ids_calls = 0
            multi_specs = host._build_tree_context_menu_spec([b1, b2], ref_book=b2)
            self.assertEqual(store.get_book_shelf_ids_calls, 2)
            shelves_spec = next(
                s for s in multi_specs if s.submenu and any(sub.label == "Избранное" for sub in s.submenu)
            )
            by_name = {sub.label: sub for sub in shelves_spec.submenu if sub.label}
            self.assertTrue(by_name["Избранное"].checked)
            self.assertFalse(by_name["Классика"].checked)
            self.assertFalse(any("Сага" in s.label for s in multi_specs))

            # Диспетчеризация выбранного действия через _exec_library_menu (подкласс QMenu без autospec)
            class _PickingMenu(QMenu):
                def exec(self, *_args, **_kwargs):
                    return self.actions()[0]

            with patch("ui.controllers.library_tree_view.QMenu", _PickingMenu):
                host._exec_library_menu(multi_specs, QPoint(0, 0))
            self.assertEqual(len(host.sent_to_converter), 1)
            self.assertEqual(len(host.sent_to_converter[0]), 2)
        finally:
            host.deleteLater()
            _APP.processEvents()


if __name__ == "__main__":
    unittest.main()
