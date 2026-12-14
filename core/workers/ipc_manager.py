"""Менеджер единого экземпляра приложения на базе QLocalServer/QLocalSocket."""

import getpass
import json
import os
import sys
import time

from PyQt6.QtCore import QObject, QTimer, pyqtSignal

try:
    from PyQt6.QtNetwork import QLocalServer, QLocalSocket

    _DEFAULT_HAS_QT_NETWORK = True
except ImportError:
    QLocalServer = None
    QLocalSocket = None
    _DEFAULT_HAS_QT_NETWORK = False

from core.logger import get_logger

logger = get_logger("workers")


def _has_qt_network():
    facade = sys.modules.get("core.workers")
    if facade is not None and hasattr(facade, "HAS_QT_NETWORK"):
        return bool(facade.HAS_QT_NETWORK)
    return _DEFAULT_HAS_QT_NETWORK


class SingleInstanceManager(QObject):
    """Обеспечивает единый экземпляр приложения на Windows/macOS через QLocalServer/QLocalSocket."""

    MAX_IPC_PAYLOAD_BYTES = 1024 * 1024
    _ALLOWED_IPC_EXTENSIONS = (
        ".fb2",
        ".fb3",
        ".zip",
        ".epub",
        ".docx",
        ".txt",
        ".md",
        ".mobi",
        ".prc",
        ".azw",
        ".azw3",
        ".cbz",
        ".cbr",
        ".ttf",
        ".otf",
        ".woff",
        ".woff2",
    )
    activation_requested = pyqtSignal(list)

    @classmethod
    def _is_allowed_ipc_path(cls, path):
        if not isinstance(path, str) or not path or "\x00" in path:
            return False
        if os.path.isdir(path):
            return True
        return os.path.isfile(path) and path.lower().endswith(cls._ALLOWED_IPC_EXTENSIONS)

    def __init__(self, server_name=None, parent=None):
        super().__init__(parent)
        if not server_name:
            try:
                user_slug = "".join(ch for ch in getpass.getuser() if ch.isalnum() or ch in ("_", "-")) or "user"
            except Exception:
                user_slug = "user"
            server_name = f"fbc_gui_single_instance_{user_slug}"
        self.server_name = server_name
        self._server = None

    def try_send_to_running(self, paths=None):
        """Пытается передать пути уже запущенному экземпляру; возвращает True, если он ответил."""
        if not _has_qt_network() or QLocalSocket is None:
            return False
        sock = QLocalSocket()
        try:
            sock.connectToServer(self.server_name)
            if not sock.waitForConnected(250):
                return False
            payload = json.dumps({"paths": list(paths or [])}, ensure_ascii=False).encode("utf-8")
            sock.write(payload)
            sock.flush()
            sock.waitForBytesWritten(500)
            sock.disconnectFromServer()
            return True
        finally:
            try:
                sock.close()
            except Exception:
                pass
            try:
                sock.deleteLater()
            except Exception:
                pass

    def start_server(self):
        """Запускает локальный сервер для приёма файлов от повторных запусков."""
        if not _has_qt_network() or QLocalServer is None:
            return False
        QLocalServer.removeServer(self.server_name)
        self._server = QLocalServer(self)
        if hasattr(self._server, "setSocketOptions") and hasattr(QLocalServer, "SocketOption"):
            self._server.setSocketOptions(QLocalServer.SocketOption.UserAccessOption)
        self._server.newConnection.connect(self._on_new_connection)
        if not self._server.listen(self.server_name):
            logger.warning(
                "Не удалось запустить QLocalServer (%s): %s",
                self.server_name,
                self._server.errorString(),
            )
            try:
                self._server.deleteLater()
            except Exception:
                pass
            self._server = None
            return False
        return True

    def _finalize_ipc_payload(self, conn, raw):
        try:
            conn.disconnectFromServer()
        except Exception:
            pass
        try:
            conn.deleteLater()
        except Exception:
            pass
        paths = []
        if len(raw) > self.MAX_IPC_PAYLOAD_BYTES:
            logger.warning(
                "IPC-сообщение отклонено: превышен лимит размера (%d байт)",
                self.MAX_IPC_PAYLOAD_BYTES,
            )
        elif raw:
            try:
                data = json.loads(raw.decode("utf-8", errors="replace"))
                if isinstance(data, dict) and isinstance(data.get("paths"), list):
                    paths = [p for p in data["paths"] if self._is_allowed_ipc_path(p)]
            except Exception as e:
                logger.warning("Некорректный JSON в IPC-сообщении: %s", e)
        self.activation_requested.emit(paths)

    def _on_new_connection(self):
        if self._server is None:
            return
        while self._server.hasPendingConnections():
            conn = self._server.nextPendingConnection()
            if conn is None:
                continue
            limit = self.MAX_IPC_PAYLOAD_BYTES + 1
            if hasattr(conn, "readyRead") and hasattr(conn, "disconnected"):
                state = {"chunks": [], "total": 0, "done": False}
                deadline_timer = QTimer(self)
                deadline_timer.setSingleShot(True)

                def _finish(c=conn, st=state, tm=deadline_timer):
                    if st["done"]:
                        return
                    st["done"] = True
                    tm.stop()
                    tm.deleteLater()
                    self._finalize_ipc_payload(c, b"".join(st["chunks"]))

                def _drain(c=conn, st=state, lim=limit, fin=_finish):
                    if st["done"]:
                        return
                    while st["total"] < lim and c.bytesAvailable() > 0:
                        part = bytes(c.read(lim - st["total"]))
                        if not part:
                            break
                        st["chunks"].append(part)
                        st["total"] += len(part)
                    if st["total"] >= lim:
                        fin()

                conn.readyRead.connect(_drain)
                conn.disconnected.connect(_finish)
                deadline_timer.timeout.connect(_finish)
                deadline_timer.start(500)
                if conn.bytesAvailable() > 0:
                    _drain()
                continue

            # Резервный путь для синхронных mock-соединений без Qt-сигналов (ограничен общим дедлайном 0.5 с)
            chunks = []
            total_len = 0
            deadline = time.monotonic() + 0.5
            if conn.bytesAvailable() > 0 or conn.waitForReadyRead(300):
                while total_len < limit and time.monotonic() < deadline:
                    part = bytes(conn.read(limit - total_len))
                    if part:
                        chunks.append(part)
                        total_len += len(part)
                    if total_len >= limit:
                        break
                    if conn.bytesAvailable() > 0:
                        continue
                    if not conn.waitForReadyRead(50):
                        break
            self._finalize_ipc_payload(conn, b"".join(chunks))

    def close(self):
        if self._server is not None:
            srv = self._server
            self._server = None
            try:
                srv.close()
            except Exception:
                pass
            try:
                srv.deleteLater()
            except Exception:
                pass
            QLocalServer.removeServer(self.server_name)
