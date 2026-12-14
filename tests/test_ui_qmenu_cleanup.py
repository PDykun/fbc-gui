"""Регрессионные тесты жизненного цикла динамических QMenu и очистки IPC/диалогов (F-32, F-40, F-43)."""

from __future__ import annotations

import os
import unittest
from unittest.mock import MagicMock, patch

from PyQt6.QtCore import QPoint
from PyQt6.QtWidgets import QApplication, QMenu

from core.i18n import LOCALE, init_locale
from core.workers.ipc_manager import SingleInstanceManager
from ui.controllers.library_tree_view import LibraryMenuActionSpec, LibraryTreeViewMixin


class TestUiQMenuAndIpcCleanup(unittest.TestCase):
    """Проверяет освобождение QMenu через deleteLater(), очистку QLocalSocket/QLocalServer и сигналы."""

    @classmethod
    def setUpClass(cls) -> None:
        cls._app = QApplication.instance() or QApplication([])
        init_locale("locales", "locales")
        LOCALE.set_language("ru")

    def test_library_menu_calls_delete_later(self) -> None:
        class _DummyHost(LibraryTreeViewMixin):
            pass

        host = _DummyHost()
        with (
            patch.object(QMenu, "exec", return_value=None),
            patch.object(QMenu, "deleteLater") as mock_del,
        ):
            host._exec_library_menu([LibraryMenuActionSpec(label="Test")], QPoint(0, 0))

        mock_del.assert_called_once()

    def test_ipc_manager_closes_and_deletes_socket_and_server(self) -> None:
        fake_sock = MagicMock()
        fake_sock.waitForConnected.return_value = False
        mgr = SingleInstanceManager(server_name="fbc_test_ipc_cleanup")
        with (
            patch("core.workers.ipc_manager._has_qt_network", return_value=True),
            patch("core.workers.ipc_manager.QLocalSocket", return_value=fake_sock),
        ):
            self.assertFalse(mgr.try_send_to_running(["book.fb2"]))
        fake_sock.close.assert_called_once()
        fake_sock.deleteLater.assert_called_once()

        fake_srv = MagicMock()
        fake_srv.listen.return_value = False
        fake_srv.errorString.return_value = "busy"
        with (
            patch("core.workers.ipc_manager._has_qt_network", return_value=True),
            patch("core.workers.ipc_manager.QLocalServer", return_value=fake_srv) as srv_cls,
        ):
            srv_cls.removeServer = MagicMock()
            self.assertFalse(mgr.start_server())
        fake_srv.deleteLater.assert_called_once()

        fake_srv2 = MagicMock()
        mgr._server = fake_srv2
        with patch("core.workers.ipc_manager.QLocalServer") as srv_cls2:
            srv_cls2.removeServer = MagicMock()
            mgr.close()
        fake_srv2.close.assert_called_once()
        fake_srv2.deleteLater.assert_called_once()
        self.assertIsNone(mgr._server)

    def test_all_dynamic_qmenu_controllers_use_delete_later(self) -> None:
        repo_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        for rel in (
            "ui/controllers/library_tree_view.py",
            "ui/controllers/online_library_controller.py",
            "ui/controllers/online_library_view.py",
            "ui/controllers/reader_tree_controller.py",
            "ui/controllers/reader_transfer_controller.py",
            "ui/controllers/tray_controller.py",
        ):
            with open(os.path.join(repo_root, rel), encoding="utf-8") as fh:
                src = fh.read()
            self.assertIn("menu.deleteLater()", src, f"Expected menu.deleteLater() in {rel}")


if __name__ == "__main__":
    unittest.main()
