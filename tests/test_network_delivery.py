"""Unit tests for WebDAV, SFTP, KOReader Wireless Push, and ecosystem integration."""

from __future__ import annotations

import hashlib
import io
import json
import os
import queue
import tempfile
import threading
import unittest
import urllib.error
from unittest import mock

from core.config import (
    KEYRING_KOREADER_ACCOUNT,
    KEYRING_REMARKABLE_CLOUD_ACCOUNT,
    KEYRING_WEBDAV_ACCOUNT,
    get_default_app_settings,
    load_app_settings,
    save_app_settings,
)
from core.network_delivery import (
    _OP_GET_DEVICE_INFORMATION,
    _OP_GET_INITIALIZATION_INFO,
    _OP_NOOP,
    _OP_OK,
    _OP_SEND_BOOK,
    _build_sftp_batch_script,
    _recv_calibre_packet,
    _send_calibre_packet,
    sync_books_to_koreader,
    sync_books_to_sftp,
    sync_books_to_webdav,
)
from core.watch_folder import normalize_watch_rule
from core.workers import DeviceSyncWorker


class _DummyHTTPResponse:
    def __init__(self, body: bytes = b"ok", status: int = 200, headers: dict[str, str] | None = None):
        self._body = body
        self.status = status
        self.headers = headers or {}

    def read(self, n: int = -1) -> bytes:
        return self._body if n < 0 else self._body[:n]

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return False


class _InMemorySocket:
    """In-memory bidirectional byte-stream socket for sandbox-safe protocol tests."""

    def __init__(self, rx_queue: queue.Queue, tx_queue: queue.Queue):
        self._rx = rx_queue
        self._tx = tx_queue
        self._buf = bytearray()
        self._closed = False

    def settimeout(self, _timeout: float) -> None:
        pass

    def sendall(self, data: bytes) -> None:
        if data:
            self._tx.put(bytes(data))

    def recv(self, n: int) -> bytes:
        while not self._buf:
            if self._closed and self._rx.empty():
                return b""
            try:
                chunk = self._rx.get(timeout=0.5)
            except queue.Empty:
                raise TimeoutError("recv timeout") from None
            if chunk is None:
                self._closed = True
                return b""
            self._buf.extend(chunk)
        out = bytes(self._buf[:n])
        del self._buf[:n]
        return out

    def close(self) -> None:
        if not self._closed:
            self._closed = True
            self._tx.put(None)


def _make_inmemory_socket_pair() -> tuple[_InMemorySocket, _InMemorySocket]:
    q_a_to_b: queue.Queue = queue.Queue()
    q_b_to_a: queue.Queue = queue.Queue()
    return _InMemorySocket(q_b_to_a, q_a_to_b), _InMemorySocket(q_a_to_b, q_b_to_a)


class TestNetworkDeliveryDrivers(unittest.TestCase):
    def test_webdav_mkcol_head_skip_and_put(self):
        with tempfile.TemporaryDirectory() as tmp:
            b1 = os.path.join(tmp, "a.epub")
            b2 = os.path.join(tmp, "b.epub")
            with open(b1, "wb") as f:
                f.write(b"12345")
            with open(b2, "wb") as f:
                f.write(b"abcdef")

            seen = []

            def fake_urlopen(req, **kwargs):
                method = req.get_method()
                seen.append((method, req.full_url))
                if method == "HEAD" and req.full_url.endswith("/a.epub"):
                    return _DummyHTTPResponse(b"", status=200, headers={"Content-Length": "5"})
                if method == "HEAD" and req.full_url.endswith("/b.epub"):
                    raise urllib.error.HTTPError(req.full_url, 404, "Not Found", {}, None)
                return _DummyHTTPResponse(b"", status=201)

            with (
                mock.patch("core.network_delivery.is_allowed_network_target", return_value=True),
                mock.patch("core.network_delivery.safe_urlopen", side_effect=fake_urlopen),
            ):
                res = sync_books_to_webdav(
                    tmp,
                    "https://nas.local/remote.php/dav/files/user/Books",
                    username="user",
                    password="dav_test_value",
                    remote_dir="Fiction",
                )
            self.assertEqual(res["skipped"], ["a.epub"])
            self.assertEqual(res["copied"], ["b.epub"])
            methods = [m for m, _ in seen]
            self.assertIn("MKCOL", methods)
            self.assertIn("PUT", methods)

    def test_webdav_rejects_non_http_scheme(self):
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(ValueError):
                sync_books_to_webdav(tmp, "ftp://nas.local/books")

    def test_sftp_batch_script_and_sync(self):
        script = _build_sftp_batch_script(["/tmp/a.epub"], "/books/incoming")
        self.assertIn('-mkdir "/books/incoming"', script)
        self.assertIn('cd "/books/incoming"', script)
        self.assertIn("put ", script)

        with tempfile.TemporaryDirectory() as tmp:
            book = os.path.join(tmp, "sample.epub")
            with open(book, "wb") as f:
                f.write(b"epubdata")

            class _FakeProc:
                def __init__(self):
                    self.returncode = 0
                    self.stdin = io.StringIO()
                    self.stdout = io.StringIO("")
                    self.stderr = io.StringIO("")
                    self.captured_stdin = ""
                    orig_close = self.stdin.close

                    def _capture_and_close():
                        self.captured_stdin = self.stdin.getvalue()
                        orig_close()

                    self.stdin.close = _capture_and_close

                def poll(self):
                    return self.returncode

            fake_proc = _FakeProc()
            with (
                mock.patch("core.network_delivery.shutil.which", return_value="/usr/bin/sftp"),
                mock.patch("core.network_delivery.subprocess.Popen", return_value=fake_proc),
            ):
                res = sync_books_to_sftp(
                    tmp,
                    "nas.local",
                    port=2222,
                    username="reader",
                    remote_dir="/ebooks",
                )
            self.assertEqual(res["copied"], ["sample.epub"])
            self.assertIn("/ebooks", fake_proc.captured_stdin)

    def test_koreader_calibre_wireless_protocol_handshake_and_send(self):
        with tempfile.TemporaryDirectory() as tmp:
            book = os.path.join(tmp, "test_book.epub")
            payload = b"EPUB_BINARY_CONTENT_1234567890"
            with open(book, "wb") as f:
                f.write(payload)

            srv_peer, client_peer = _make_inmemory_socket_pair()
            received = {"meta": None, "bytes": b"", "challenge_ok": False}
            test_pass = "readerpass"

            class _FakeListenSocket:
                def setsockopt(self, *args):
                    pass

                def bind(self, addr):
                    self._addr = addr

                def getsockname(self):
                    return ("127.0.0.1", 9090)

                def listen(self, backlog):
                    pass

                def settimeout(self, t):
                    pass

                def accept(self):
                    return srv_peer, ("127.0.0.1", 55555)

                def close(self):
                    pass

            def fake_koreader_client():
                try:
                    op, data = _recv_calibre_packet(client_peer)
                    self.assertEqual(op, _OP_GET_INITIALIZATION_INFO)
                    challenge = data.get("passwordChallenge", "")
                    expected_resp = hashlib.sha1((test_pass + challenge).encode("utf-8")).hexdigest()
                    _send_calibre_packet(
                        client_peer,
                        _OP_OK,
                        {
                            "appName": "KOReader",
                            "deviceName": "Boox Page",
                            "deviceKind": "android",
                            "passwordHash": expected_resp,
                        },
                    )
                    received["challenge_ok"] = True

                    op2, _ = _recv_calibre_packet(client_peer)
                    self.assertEqual(op2, _OP_GET_DEVICE_INFORMATION)
                    _send_calibre_packet(client_peer, _OP_OK, {"device_info": {"device_name": "Boox Page"}})

                    op3, meta_pkt = _recv_calibre_packet(client_peer)
                    self.assertEqual(op3, _OP_SEND_BOOK)
                    received["meta"] = meta_pkt

                    length = int(meta_pkt["length"])
                    buf = io.BytesIO()
                    while buf.tell() < length:
                        chunk = client_peer.recv(length - buf.tell())
                        if not chunk:
                            break
                        buf.write(chunk)
                    received["bytes"] = buf.getvalue()
                    _send_calibre_packet(client_peer, _OP_OK, {})

                    op4, _ = _recv_calibre_packet(client_peer)
                    self.assertEqual(op4, _OP_NOOP)
                finally:
                    client_peer.close()

            t = threading.Thread(target=fake_koreader_client, daemon=True)
            t.start()
            with mock.patch("core.network_delivery.socket.socket", return_value=_FakeListenSocket()):
                res = sync_books_to_koreader(
                    tmp,
                    host="",
                    port=9090,
                    password=test_pass,
                    timeout=8,
                    bind_host="127.0.0.1",
                    book_metadata_map={book: {"title": "Test Title", "author": "Test Author"}},
                )
            t.join(timeout=5)
            self.assertEqual(res["copied"], ["test_book.epub"])
            self.assertTrue(received["challenge_ok"])
            self.assertEqual(received["bytes"], payload)
            self.assertEqual(received["meta"]["metadata"]["title"], "Test Title")

    def test_recv_calibre_packet_times_out_on_silent_peer_with_deadline(self):
        import time

        class _SilentSocket:
            def __init__(self):
                self.timeouts = []

            def settimeout(self, t):
                self.timeouts.append(t)

            def recv(self, _n):
                time.sleep(0.03)
                raise TimeoutError("recv timeout")

        sock = _SilentSocket()
        deadline = time.monotonic() + 0.05
        with self.assertRaises(TimeoutError):
            _recv_calibre_packet(sock, deadline=deadline)

    def test_webdav_rejects_oversized_book_before_reading(self):
        import urllib.parse

        with tempfile.TemporaryDirectory() as tmp:
            big_book = os.path.join(tmp, "huge.epub")
            with open(big_book, "wb") as fh:
                fh.write(b"1234567890")
            dav_url = urllib.parse.urlunsplit(("https", "nas.local", "/dav/books", "", ""))
            with (
                mock.patch("core.network_delivery.MAX_NETWORK_UPLOAD_BYTES", 5),
                mock.patch("core.network_delivery.is_allowed_network_target", return_value=True),
                mock.patch("core.network_delivery.safe_urlopen", return_value=_DummyHTTPResponse(b"", status=201)),
            ):
                with self.assertRaises(ValueError):
                    sync_books_to_webdav(tmp, dav_url)


class TestEcosystemIntegration(unittest.TestCase):
    def test_keyring_scrubs_new_ecosystem_secrets(self):
        with tempfile.TemporaryDirectory() as tmp:
            settings_path = os.path.join(tmp, "settings.json")
            store: dict[str, str] = {}

            def fake_set(account: str, value: str) -> bool:
                store[account] = value
                return True

            def fake_get(account: str) -> str:
                return store.get(account, "")

            s = get_default_app_settings()
            s["remarkable_cloud_token"] = "sample-device-tok"
            s["webdav_password"] = "sample-dav-val"
            s["koreader_password"] = "sample-ko-val"

            with (
                mock.patch("core.config._save_secret_secure", side_effect=fake_set),
                mock.patch("core.config._load_secret_secure", side_effect=fake_get),
            ):
                save_app_settings(settings_path, s)
                with open(settings_path, encoding="utf-8") as f:
                    raw = json.load(f)
                self.assertEqual(raw["remarkable_cloud_token"], "")
                self.assertEqual(raw["webdav_password"], "")
                self.assertEqual(raw["koreader_password"], "")
                self.assertEqual(store[KEYRING_REMARKABLE_CLOUD_ACCOUNT], "sample-device-tok")
                self.assertEqual(store[KEYRING_WEBDAV_ACCOUNT], "sample-dav-val")
                self.assertEqual(store[KEYRING_KOREADER_ACCOUNT], "sample-ko-val")

                loaded = get_default_app_settings()
                load_app_settings(settings_path, loaded)
                self.assertEqual(loaded["remarkable_cloud_token"], "sample-device-tok")
                self.assertEqual(loaded["webdav_password"], "sample-dav-val")
                self.assertEqual(loaded["koreader_password"], "sample-ko-val")

    def test_watch_rule_accepts_all_new_delivery_modes(self):
        for mode in ("remarkable", "webdav", "sftp", "koreader"):
            rule = normalize_watch_rule({"device_sync_mode": mode})
            self.assertEqual(rule["device_sync_mode"], mode)

    def test_device_sync_worker_dispatches_webdav_mode(self):
        with tempfile.TemporaryDirectory() as tmp:
            worker = DeviceSyncWorker(
                "webdav",
                tmp,
                "",
                app_settings={"webdav_url": "https://nas.local/dav", "webdav_username": "u", "webdav_password": "p"},
            )
            finished_payloads = []
            worker.finished_sync.connect(lambda ok, msg, dry: finished_payloads.append((ok, msg, dry)))

            with mock.patch(
                "core.network_delivery.sync_books_to_webdav",
                return_value={"copied": ["a.epub", "b.epub"], "skipped": ["c.epub"], "dry_run": False, "no_books": False},
            ):
                worker.run()

            self.assertEqual(len(finished_payloads), 1)
            ok, msg, dry = finished_payloads[0]
            self.assertTrue(ok)
            self.assertFalse(dry)
            self.assertEqual(worker.sent_count, 2)
            self.assertEqual(worker.skipped_count, 1)


if __name__ == "__main__":
    unittest.main()
