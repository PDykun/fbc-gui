"""Тесты адаптера QueueController, QueueTaskRunner и вынесения I/O в фон (QT_QPA_PLATFORM=offscreen)."""

from __future__ import annotations

import os
import tempfile
import threading
import unittest
from types import SimpleNamespace
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6.QtCore import Qt
from PyQt6.QtGui import QUndoStack
from PyQt6.QtWidgets import QApplication, QDialog, QTableWidget, QTableWidgetItem

from ui.controllers.queue_controller import QueueController
from ui.controllers.queue_task_runner import QueueTaskRunner


class _FakeTaskRunner:
    """Синхронный/отложенный фейк QueueTaskRunnerPort для детерминированного тестирования контроллера."""

    def __init__(self, *, auto_run: bool = False) -> None:
        self.auto_run = auto_run
        self.bg_calls: list[tuple[object, object]] = []
        self.progress_calls: list[dict[str, object]] = []

    def run_bg(self, work, on_done) -> bool:
        self.bg_calls.append((work, on_done))
        if self.auto_run:
            self.flush_last_bg()
        return True

    def run_progress(self, work, on_done, *, title: str, initial_status: str, icon: str = "gear"):
        rec = {
            "work": work,
            "on_done": on_done,
            "title": title,
            "initial_status": initial_status,
            "icon": icon,
        }
        self.progress_calls.append(rec)
        if self.auto_run:
            self.flush_last_progress()
        return rec

    def flush_last_bg(self) -> None:
        work, on_done = self.bg_calls[-1]
        try:
            res = work()
            err = None
        except Exception as exc:
            res = None
            err = exc
        on_done(res, err)

    def flush_last_progress(self, *, cancelled: bool = False) -> None:
        rec = self.progress_calls[-1]
        cancel_ev = threading.Event()
        if cancelled:
            cancel_ev.set()
        try:
            res = rec["work"](lambda *_a: None, cancel_ev)
            err = None
        except Exception as exc:
            res = None
            err = exc
        rec["on_done"](res, cancelled, err)


class _AdapterQueueHost(QueueController):
    """Минимальный хост QueueController с таблицей, QUndoStack и внедрённым QueueTaskRunnerPort."""

    def __init__(self, files_data: dict[str, dict], runner: _FakeTaskRunner) -> None:
        self.files_data = files_data
        self._queue_task_runner = runner
        self.app_settings = {"output_format": "kfx", "filename_mode": "default"}
        self.base_dir = ""
        self.fonts_dir = ""
        self._closing = False
        self.undo_stack = QUndoStack()
        self.notifications: list[tuple[str, str]] = []
        self.table = QTableWidget(len(files_data), 9)
        for row, (iid, data) in enumerate(files_data.items()):
            it0 = QTableWidgetItem(data.get("display_name") or os.path.basename(data.get("path", "")))
            it0.setData(Qt.ItemDataRole.UserRole, iid)
            self.table.setItem(row, 0, it0)

    def _notify_success(self, title, text, *, kind="success", action_text=None, action_callback=None):
        self.notifications.append((title, text))

    def _refresh_duplicates_state(self):
        return set()

    def apply_table_filter(self):
        pass

    def on_table_selection_changed(self):
        pass

    def _refresh_filename_builder_preview(self):
        pass

    def _sync_lan_server_if_running(self):
        pass


class TestQueueTaskRunner(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls._app = QApplication.instance() or QApplication([])

    def test_run_bg_enforces_reentrancy_and_closing_guards(self) -> None:
        host = SimpleNamespace(_closing=False, _bg_task_worker=None)
        runner = QueueTaskRunner(host)

        started = threading.Event()
        release = threading.Event()
        done_results: list[tuple[object, object]] = []

        def _slow_work():
            started.set()
            release.wait(timeout=3.0)
            return "ok"

        with patch("ui.controllers.queue_task_runner.show_themed_message") as mock_warn:
            self.assertTrue(runner.run_bg(_slow_work, lambda res, err: done_results.append((res, err))))
            self.assertTrue(started.wait(timeout=3.0))
            # Повторный вход во время активного воркера отклоняется с предупреждением
            self.assertFalse(runner.run_bg(lambda: "second", lambda *_a: None))
            mock_warn.assert_called_once()

        worker = host._bg_task_worker
        self.assertIsNotNone(worker)
        release.set()
        self.assertTrue(worker.wait(3000))
        self._app.processEvents()
        self.assertIsNone(host._bg_task_worker)
        self.assertEqual(done_results, [("ok", None)])

        # При _closing=True новые задачи не стартуют, а колбэк незавершённой задачи подавляется
        started2 = threading.Event()
        release2 = threading.Event()
        late_hits: list[object] = []

        def _closing_work():
            started2.set()
            release2.wait(timeout=3.0)
            return "late"

        self.assertTrue(runner.run_bg(_closing_work, lambda res, _err: late_hits.append(res)))
        self.assertTrue(started2.wait(timeout=3.0))
        w2 = host._bg_task_worker
        host._closing = True
        self.assertFalse(runner.run_bg(lambda: "blocked", lambda *_a: None))
        self.assertIsNone(runner.run_progress(lambda *_a: None, lambda *_a: None, title="T", initial_status="S"))
        release2.set()
        self.assertTrue(w2.wait(3000))
        self._app.processEvents()
        self.assertEqual(late_hits, [])

    def test_run_latest_bg_discards_stale_results_and_cancel_import_is_safe(self) -> None:
        host = SimpleNamespace(_closing=False, _import_worker=None)
        runner = QueueTaskRunner(host)

        first_started = threading.Event()
        release_first = threading.Event()
        delivered: list[object] = []

        def _first():
            first_started.set()
            release_first.wait(timeout=3.0)
            return "first"

        w1 = runner.run_latest_bg("inspect", _first, lambda res, _err: delivered.append(res))
        self.assertTrue(first_started.wait(timeout=3.0))
        w2 = runner.run_latest_bg("inspect", lambda: "second", lambda res, _err: delivered.append(res))
        self.assertTrue(w2.wait(3000))
        self._app.processEvents()
        release_first.set()
        self.assertTrue(w1.wait(3000))
        self._app.processEvents()

        self.assertEqual(delivered, ["second"])

        class _DeletedWorker:
            def requestInterruption(self):
                raise RuntimeError("deleted")

            def isRunning(self):
                raise RuntimeError("deleted")

        host._import_worker = _DeletedWorker()
        self.assertFalse(runner.is_import_running())
        runner.cancel_import()


class TestQueueControllerAdapter(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls._app = QApplication.instance() or QApplication([])

    def test_replace_selected_cover_runs_image_io_in_background_and_checks_item_exists(self) -> None:
        runner = _FakeTaskRunner(auto_run=False)
        book = {
            "path": "/tmp/book.fb2",
            "display_name": "book.fb2",
            "meta": {"last": "Иванов", "first": "", "mid": "", "series": "", "num": "", "title": "Тест"},
            "cover_bytes": b"OLD",
            "cover_mime": "image/jpeg",
            "cover_modified": False,
        }
        host = _AdapterQueueHost({"1": book}, runner)
        host.table.selectRow(0)

        with (
            patch("ui.controllers.queue_controller.QFileDialog.getOpenFileName", return_value=("/tmp/new.png", "")),
            patch("ui.controllers.queue_controller.fit_image_to_cover_size", return_value=(b"NEWCOV", "image/png")) as mock_fit,
        ):
            host.replace_selected_cover()
            # В UI-потоке fit_image_to_cover_size ещё не вызывался
            mock_fit.assert_not_called()
            self.assertEqual(len(runner.bg_calls), 1)

            runner.flush_last_bg()
            mock_fit.assert_called_once_with("/tmp/new.png")

        self.assertEqual(host.files_data["1"]["cover_bytes"], b"NEWCOV")
        self.assertEqual(host.files_data["1"]["cover_mime"], "image/png")
        self.assertTrue(host.files_data["1"]["cover_modified"])
        self.assertTrue(host.undo_stack.canUndo())

        # Если книга удалена до завершения фоновой задачи, _done не падает
        with (
            patch("ui.controllers.queue_controller.QFileDialog.getOpenFileName", return_value=("/tmp/new2.png", "")),
            patch("ui.controllers.queue_controller.fit_image_to_cover_size", return_value=(b"NEW2", "image/png")),
        ):
            host.replace_selected_cover()
            host.files_data.pop("1")
            runner.flush_last_bg()

    def test_open_xray_dialog_row_offloads_read_and_inject_to_background(self) -> None:
        runner = _FakeTaskRunner(auto_run=False)
        sample_xml = b"<FictionBook><body><section><p>Text</p></section></body></FictionBook>"
        book = {
            "path": "/tmp/xray.fb2",
            "display_name": "xray.fb2",
            "meta": {"last": "А", "first": "", "mid": "", "series": "", "num": "", "title": "Книга"},
            "xml": sample_xml,
        }
        host = _AdapterQueueHost({"1": book}, runner)
        seen_snap: list[dict] = []

        def _fake_get_xml(arg):
            seen_snap.append(arg)
            return sample_xml

        fake_glossary = SimpleNamespace(entities=[SimpleNamespace(name="Hero")])
        fake_wordwise = SimpleNamespace(hints=[SimpleNamespace(word="arcane")])

        class _FakeXRayDialog:
            def __init__(self, *_a, **_kw):
                pass

            def exec(self):
                return QDialog.DialogCode.Accepted

            def get_results(self):
                return fake_glossary, fake_wordwise

            def deleteLater(self):
                pass

        with (
            patch("ui.controllers.queue_ai_mixin.get_book_xml", side_effect=_fake_get_xml),
            patch("ui.controllers.queue_ai_mixin.XRayDialog", _FakeXRayDialog),
            patch("core.ai.xray.inject_xray_and_wordwise_into_fb2", return_value=b"<FictionBook>XRAY</FictionBook>") as mock_inject,
            patch("ui.controllers.queue_ai_mixin.write_session_cleaned_fb2", return_value="/tmp/ovl_1.fb2") as mock_write,
        ):
            host.open_xray_dialog_row(0, "1")
            # Шаг 1: чтение XML запланировано в фоне, живой словарь не передаётся
            self.assertEqual(len(runner.bg_calls), 1)
            self.assertEqual(seen_snap, [])
            runner.flush_last_bg()
            self.assertEqual(len(seen_snap), 1)
            self.assertIsNot(seen_snap[0], host.files_data["1"])

            # Шаг 2: инъекция и запись оверлея запланированы второй фоновой задачей
            self.assertEqual(len(runner.bg_calls), 2)
            mock_inject.assert_not_called()
            runner.flush_last_bg()
            mock_inject.assert_called_once()
            mock_write.assert_called_once()

        self.assertEqual(host.files_data["1"]["cleaned_xml_path"], "/tmp/ovl_1.fb2")
        self.assertTrue(host.files_data["1"]["content_modified"])
        self.assertEqual(host.files_data["1"]["_clean_rev"], 1)
        self.assertTrue(host.undo_stack.canUndo())
        self.assertEqual(len(host.notifications), 1)

    def test_open_audiobook_dialog_row_offloads_xml_read_to_background(self) -> None:
        runner = _FakeTaskRunner(auto_run=False)
        sample_xml = b"<FictionBook/>"
        book = {
            "path": "/tmp/audio.fb2",
            "display_name": "audio.fb2",
            "meta": {"last": "А", "first": "", "mid": "", "series": "", "num": "", "title": "Аудиокнига"},
            "cover_bytes": b"COV",
        }
        host = _AdapterQueueHost({"1": book}, runner)
        opened_args: list[tuple[object, ...]] = []

        class _FakeAudioDialog:
            def __init__(self, _parent, book_label, xml_bytes, **kwargs):
                opened_args.append((book_label, xml_bytes, kwargs.get("default_output_path")))

            def exec(self):
                return QDialog.DialogCode.Accepted

            def deleteLater(self):
                pass

        with (
            patch("ui.controllers.queue_ai_mixin.get_book_xml", return_value=sample_xml) as mock_xml,
            patch("ui.controllers.queue_ai_mixin.AudiobookDialog", _FakeAudioDialog),
        ):
            host.open_audiobook_dialog_row(0, "1")
            mock_xml.assert_not_called()
            self.assertEqual(len(runner.bg_calls), 1)
            runner.flush_last_bg()
            mock_xml.assert_called_once()
            self.assertIsNot(mock_xml.call_args[0][0], host.files_data["1"])

        self.assertEqual(len(opened_args), 1)
        self.assertEqual(opened_args[0][0], "Аудиокнига")
        self.assertEqual(opened_args[0][1], sample_xml)
        self.assertTrue(str(opened_args[0][2]).endswith("Аудиокнига.m4b"))

    def test_organize_fb2_rows_passes_snapshots_not_live_files_data_to_dialog(self) -> None:
        runner = _FakeTaskRunner(auto_run=False)
        with tempfile.TemporaryDirectory() as td:
            src = os.path.join(td, "book.fb2")
            dst = os.path.join(td, "out", "book.fb2")
            with open(src, "wb") as fh:
                fh.write(b"<FictionBook/>")
            book = {
                "path": src,
                "display_name": "book.fb2",
                "meta": {"last": "Иванов", "first": "", "mid": "", "series": "", "num": "", "title": "Книга"},
            }
            host = _AdapterQueueHost({"1": book}, runner)
            received_items: list[dict] = []

            class _FakeOrganizeDialog:
                def __init__(self, _parent, items, **_kw):
                    received_items.extend(items)
                    # Мутация внутри диалога не должна затрагивать живой self.files_data
                    items[0]["meta"]["title"] = "MUTATED_BY_DIALOG"

                def exec(self):
                    return QDialog.DialogCode.Accepted

                def get_plan(self):
                    return [{"item_id": "1", "src_path": src, "dst_path": dst, "dest_root": td, "display_name": "book.fb2"}]

                def is_copy_mode(self):
                    return True

                def deleteLater(self):
                    pass

            with (
                patch("ui.controllers.queue_controller.OrganizeBooksDialog", _FakeOrganizeDialog),
                patch("ui.controllers.queue_controller.execute_organize_fb2_plan", return_value=(1, [], {src: dst})) as mock_exec,
            ):
                host.organize_fb2_rows([0])
                self.assertEqual(len(received_items), 1)
                self.assertIsNot(received_items[0], host.files_data["1"])
                self.assertEqual(received_items[0]["item_id"], "1")
                self.assertEqual(host.files_data["1"]["meta"]["title"], "Книга")
                self.assertEqual(len(runner.progress_calls), 1)
                runner.flush_last_progress()
                mock_exec.assert_called_once()

            self.assertEqual(len(host.notifications), 1)


class _TableViewHost(QueueController):
    """Минимальный хост с полной таблицей для тестов QueueTableViewMixin."""

    def __init__(self, files_data: dict[str, dict]) -> None:
        self.files_data = files_data
        self._queue_task_runner = _FakeTaskRunner(auto_run=False)
        self.app_settings = {"output_format": "kfx", "filename_mode": "default"}
        self.base_dir = ""
        self.fonts_dir = ""
        self._closing = False
        self._updating_table_items = False
        self._table_status_filter = "all"
        self.undo_stack = QUndoStack()
        self.table = QTableWidget(0, 9)
        self.search_edit = SimpleNamespace(text=lambda: self._search_query)
        self._search_query = ""
        self.btn_replace_cover = SimpleNamespace(setEnabled=lambda _v: None)
        self.btn_reset_cover = SimpleNamespace(setEnabled=lambda _v: None)
        self.cover_preview_lbl = SimpleNamespace(setText=lambda _t: None, setPixmap=lambda _p: None)
        self.cover_info_label = SimpleNamespace(setText=lambda _t: None)
        self._repopulate_table_from_files_data()

    def update_header_status(self):
        pass

    def _sync_lan_server_if_running(self):
        pass

    def convert_selected(self, debug=False):
        pass


class TestQueueTableViewMixin(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls._app = QApplication.instance() or QApplication([])

    @staticmethod
    def _make_book(
        title: str,
        *,
        author: str = "Иванов",
        status: str = "",
        meta_source: str = "file",
        orig_meta=None,
        lib_meta=None,
    ):
        entry = {
            "path": f"/tmp/{title}.fb2",
            "display_name": f"{title}.fb2",
            "meta": {"last": author, "first": "", "mid": "", "series": "", "num": "", "title": title},
            "status": status,
            "meta_source": meta_source,
        }
        if orig_meta is not None:
            entry["orig_meta"] = orig_meta
        if lib_meta is not None:
            entry["library_meta"] = lib_meta
        return entry

    def test_build_table_context_menu_spec_single_vs_multi_and_conditional_meta_ops(self) -> None:
        from core.i18n import tr

        host = _TableViewHost(
            {
                "1": self._make_book("Альфа", meta_source="library", orig_meta={"title": "Альфа Orig"}),
                "2": self._make_book("Бета", meta_source="file", lib_meta={"title": "Бета Lib"}),
            }
        )
        single_specs = host._build_table_context_menu_spec([0], 0, "1")
        single_labels = [s.label for s in single_specs if not s.separator]
        self.assertIn(tr("converter.ctx_inspect"), single_labels)
        self.assertIn(tr("converter.ctx_lookup_metadata"), single_labels)
        self.assertIn(tr("converter.ctx_xray_wordwise"), single_labels)
        self.assertIn(tr("converter.ctx_export_audiobook"), single_labels)
        self.assertIn(tr("converter.ctx_reload_meta_from_file"), single_labels)
        self.assertNotIn(tr("converter.ctx_apply_library_meta"), single_labels)
        self.assertNotIn(tr("converter.ctx_merge_omnibus", count=1), single_labels)

        multi_specs = host._build_table_context_menu_spec([0, 1], 0, None)
        multi_labels = [s.label for s in multi_specs if not s.separator]
        self.assertIn(tr("converter.ctx_batch_edit", count=2), multi_labels)
        self.assertIn(tr("converter.ctx_merge_omnibus", count=2), multi_labels)
        self.assertIn(tr("converter.ctx_reload_meta_from_file_multi", count=2), multi_labels)
        self.assertIn(tr("converter.ctx_apply_library_meta_multi", count=2), multi_labels)
        self.assertNotIn(tr("converter.ctx_inspect"), multi_labels)
        self.assertNotIn(tr("converter.ctx_lookup_metadata"), multi_labels)
        self.assertNotIn(tr("converter.ctx_xray_wordwise"), multi_labels)
        self.assertNotIn(tr("converter.ctx_export_audiobook"), multi_labels)

    def test_exec_declarative_menu_invokes_selected_handler_and_configures_ai(self) -> None:
        from PyQt6.QtCore import QPoint
        from PyQt6.QtWidgets import QMenu

        from ui.controllers.queue_table_view import ContextMenuActionSpec

        host = _TableViewHost({"1": self._make_book("Альфа")})
        called: list[str] = []
        ai_configured: list[bool] = []
        host._configure_ai_menu_actions = lambda _m, _x, _a: ai_configured.append(True)

        specs = [
            ContextMenuActionSpec("X-Ray", lambda: called.append("xray"), ai_role="xray"),
            ContextMenuActionSpec("Audio", lambda: called.append("audio"), ai_role="audiobook"),
            ContextMenuActionSpec(separator=True),
            ContextMenuActionSpec(
                "Clean",
                submenu=(ContextMenuActionSpec("Review", lambda: called.append("review")),),
            ),
        ]

        class _TestMenu(QMenu):
            def exec(self, _pos=None):
                return self.actions()[0]

        with patch("ui.controllers.queue_table_view.QMenu", _TestMenu):
            host._exec_declarative_menu(specs, QPoint(0, 0))

        self.assertEqual(ai_configured, [True])
        self.assertEqual(called, ["xray"])

    def test_checkboxes_and_table_filter(self) -> None:
        host = _TableViewHost(
            {
                "1": self._make_book("Дюна", author="Герберт", status="ok"),
                "2": self._make_book("Гиперион", author="Симмонс", status="error"),
            }
        )
        host.toggle_check_state_for_rows([0])
        self.assertEqual(host._get_checked_visible_rows(), [0])
        host.on_select_all_books_toggled(True)
        self.assertEqual(host._get_checked_visible_rows(), [0, 1])
        host.on_select_all_books_toggled(False)
        self.assertEqual(host._get_checked_visible_rows(), [])

        host._search_query = "Дюна"
        host.apply_table_filter()
        self.assertFalse(host.table.isRowHidden(0))
        self.assertTrue(host.table.isRowHidden(1))

        host._search_query = ""
        host.on_status_filter_changed("error")
        self.assertTrue(host.table.isRowHidden(0))
        self.assertFalse(host.table.isRowHidden(1))

    def test_undo_redo_table_sync_helpers(self) -> None:
        from core.undo_commands import snapshot_book_state

        host = _TableViewHost(
            {
                "1": self._make_book("Книга 1"),
                "2": self._make_book("Книга 2"),
            }
        )
        snap_before = snapshot_book_state(host.files_data["1"])
        snap_after = {**snap_before, "meta": {**snap_before["meta"], "title": "Новое название"}}
        host._apply_book_snapshots([("1", snap_after)])
        self.assertEqual(host.files_data["1"]["meta"]["title"], "Новое название")
        self.assertEqual(host.table.item(0, 6).text(), "Новое название")

        host._apply_table_order(["2", "1"], selected_ids=["2"])
        self.assertEqual(list(host.files_data.keys()), ["2", "1"])
        self.assertEqual(host.table.item(0, 0).data(Qt.ItemDataRole.UserRole), "2")

        saved_entry = (0, "2", host.files_data["2"])
        host._remove_items_by_ids(["2"])
        self.assertNotIn("2", host.files_data)
        self.assertEqual(host.table.rowCount(), 1)

        host._restore_removed_items([saved_entry])
        self.assertIn("2", host.files_data)
        self.assertEqual(host.table.rowCount(), 2)
        self.assertEqual(host.table.item(0, 0).data(Qt.ItemDataRole.UserRole), "2")


if __name__ == "__main__":
    unittest.main()
