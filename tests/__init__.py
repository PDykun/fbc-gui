import os
import socket
import subprocess
import warnings

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("FBC_GUI_DISABLE_FILE_LOG", "1")

# Всегда подсвечивать незакрытые файлы и SQLite-соединения (на Windows это ведёт к WinError 32)
warnings.simplefilter("default", ResourceWarning)

_BLOCKED_LIVE_BINARIES = frozenset({"ssh", "ssh.exe", "sftp", "sftp.exe"})
_ALLOWED_LOOPBACK_HOSTS = frozenset({"", "127.0.0.1", "::1", "localhost", "0.0.0.0", "::"})
_GUARDS_INSTALLED = False


def _install_offline_test_guards() -> None:
    """Блокирует незамоканные вызовы ssh/sftp и внешние сокеты в unit-тестах.

    Бросает AssertionError (а не RuntimeError/OSError), чтобы тесты с assertRaises(RuntimeError)
    не могли случайно пройти за счёт сетевой ошибки.
    """
    global _GUARDS_INSTALLED
    if _GUARDS_INSTALLED:
        return
    _GUARDS_INSTALLED = True

    if os.environ.get("FBC_TEST_ALLOW_REAL_SSH") != "1":
        _orig_popen_init = subprocess.Popen.__init__

        def _guarded_popen_init(self, args, *pargs, **kwargs):
            first = ""
            if isinstance(args, (list, tuple)) and args:
                first = os.path.basename(str(args[0])).strip().lower()
            elif isinstance(args, str) and args.strip():
                first = os.path.basename(args.strip().split()[0].strip("\"'")).lower()
            if first in _BLOCKED_LIVE_BINARIES:
                raise AssertionError(
                    f"Blocked live {first!r} subprocess in unit tests (args={args!r}). "
                    "Mock subprocess or ssh_client instead."
                )
            return _orig_popen_init(self, args, *pargs, **kwargs)

        subprocess.Popen.__init__ = _guarded_popen_init

    if os.environ.get("FBC_TEST_ALLOW_NETWORK") != "1":
        _orig_connect = socket.socket.connect
        _orig_connect_ex = socket.socket.connect_ex

        def _check_addr(sock, address) -> None:
            if sock.family not in (socket.AF_INET, socket.AF_INET6) or sock.type == socket.SOCK_DGRAM:
                return
            if isinstance(address, tuple) and address:
                host = str(address[0]).strip().lower()
                if host not in _ALLOWED_LOOPBACK_HOSTS:
                    try:
                        sock.close()
                    except OSError:
                        pass
                    raise AssertionError(
                        f"Blocked outbound network connection to {address!r} in unit tests. "
                        "Mock safe_urlopen/socket instead."
                    )

        def _guarded_connect(self, address):
            _check_addr(self, address)
            return _orig_connect(self, address)

        def _guarded_connect_ex(self, address):
            _check_addr(self, address)
            return _orig_connect_ex(self, address)

        socket.socket.connect = _guarded_connect
        socket.socket.connect_ex = _guarded_connect_ex


_install_offline_test_guards()
