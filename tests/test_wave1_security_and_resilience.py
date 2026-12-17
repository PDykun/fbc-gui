"""Регрессионные unit-тесты для исправлений безопасности, надёжности и CI (Wave 1)."""

from __future__ import annotations

import errno
import io
import json
import os
import re
import sqlite3
import stat
import struct
import subprocess
import sys
import tempfile
import threading
import unittest
import urllib.parse
import urllib.request
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from PIL import Image

from core.ai.tts_engines import TtsError, _run_subprocess_cancellable, synthesize_text_chunk
from core.comic_rar import (
    CbrSecurityError,
    _parse_bsdtar_tvf_entries,
    _parse_lsar_json_entries,
    _parse_unrar_lt_entries,
    _prevalidate_rar_entries,
    _validate_parsed_rar_entries,
)
from core.cover_ai import generate_cover_background
from core.fs_utils import atomic_replace
from core.inpx_library import InpxLibraryIndex, _DbSwapCoordinator
from core.lan_server import LanDeliveryServer, _LanRequestHandler
from core.logger import (
    _debug_unraisablehook,
    _HomePathMaskFormatter,
    _redact_sensitive_text,
    _restrict_file_permissions,
    mask_crash_log_file,
    read_masked_crash_log,
)
from core.mobi_container import MobiError, _parse_palmdb
from core.network_delivery import (
    _sync_koreader_http_push,
    _url_allowed_hosts,
    sync_books_to_webdav,
    test_network_delivery_connection,
)
from core.updater import _SENSITIVE_REDIRECT_HEADERS, _SafeRedirectHandler
from core.user_state import UserStateStore

_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _make_url(scheme: str, netloc: str, path: str = "/") -> str:
    return urllib.parse.urlunparse((scheme, netloc, path, "", "", ""))


class TestUpdaterRedirectSecurity(unittest.TestCase):
    def test_cross_origin_redirect_to_private_ip_blocked_even_when_allow_private(self):
        handler = _SafeRedirectHandler(require_https=False, max_redirects=3, allow_private_ips=True)
        orig_url = _make_url("http", "192.168.1.10:8080", "/start")
        target_url = _make_url("http", "127.0.0.1:9000", "/secret")
        req = urllib.request.Request(orig_url)
        with self.assertRaises(ValueError):
            handler.redirect_request(req, None, 302, "Found", {}, target_url)

    def test_same_origin_redirect_to_private_ip_allowed_when_allow_private(self):
        handler = _SafeRedirectHandler(require_https=False, max_redirects=3, allow_private_ips=True)
        orig_url = _make_url("http", "192.168.1.10:8080", "/start")
        target_url = _make_url("http", "192.168.1.10:8080", "/next")
        req = urllib.request.Request(orig_url, headers={"Authorization": "Bearer secret"})
        new_req = handler.redirect_request(req, None, 302, "Found", {}, target_url)
        self.assertIsNotNone(new_req)
        self.assertEqual(new_req.full_url, target_url)
        self.assertEqual(new_req.get_header("Authorization"), "Bearer secret")

    def test_cross_origin_redirect_strips_all_sensitive_headers(self):
        for expected in (
            "authorization",
            "proxy-authorization",
            "cookie",
            "session-id",
            "x-api-key",
            "x-goog-api-key",
        ):
            self.assertIn(expected, _SENSITIVE_REDIRECT_HEADERS)

        handler = _SafeRedirectHandler(require_https=True, max_redirects=3, allow_private_ips=False)
        orig_url = _make_url("https", "public.example.test", "/a")
        target_url = _make_url("https", "cdn.other.test", "/b")
        req = urllib.request.Request(
            orig_url,
            headers={
                "Authorization": "Bearer tok",
                "Proxy-Authorization": "Basic abc",
                "Cookie": "sid=123",
                "Session-Id": "sess-9",
                "X-API-Key": "k1",
                "X-Goog-Api-Key": "k2",
                "Accept": "application/json",
            },
        )
        with patch("core.updater.is_allowed_network_target", return_value=True):
            new_req = handler.redirect_request(req, None, 302, "Found", {}, target_url)
        self.assertIsNotNone(new_req)
        all_hdrs = {k.lower(): v for k, v in list(new_req.headers.items()) + list(new_req.unredirected_hdrs.items())}
        for h in _SENSITIVE_REDIRECT_HEADERS:
            self.assertNotIn(h, all_hdrs)
        self.assertEqual(all_hdrs.get("accept"), "application/json")


class TestNetworkDeliveryRedirectLockdown(unittest.TestCase):
    def test_url_allowed_hosts_extracts_hostname(self):
        url = _make_url("https", "dav.example.test:8443", "/remote.php/dav/files/u")
        self.assertEqual(_url_allowed_hosts(url), ("dav.example.test",))

    def test_webdav_and_koreader_disable_redirects_and_pin_host(self):
        captured: list[dict] = []

        class _FakeResp:
            status = 200
            headers = {}

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def read(self, *_args):
                return b"ok"

        def _fake_urlopen(_req, **kwargs):
            captured.append(kwargs)
            return _FakeResp()

        dav_url = _make_url("https", "dav.example.test", "/books")
        ko_url = _make_url("http", "192.168.1.50:8080", "/upload")

        with tempfile.TemporaryDirectory() as tmpdir:
            book_path = os.path.join(tmpdir, "sample.epub")
            with open(book_path, "wb") as fh:
                fh.write(b"epub-bytes")

            with (
                patch("core.network_delivery.is_allowed_network_target", return_value=True),
                patch("core.network_delivery.safe_urlopen", side_effect=_fake_urlopen),
            ):
                ok_chk, _ = test_network_delivery_connection(
                    "webdav", {"webdav_url": dav_url, "webdav_username": "u", "webdav_password": "p"}
                )
                self.assertTrue(ok_chk)
                res_up = sync_books_to_webdav(
                    tmpdir, dav_url, username="u", password="p", remote_dir="SciFi", explicit_files=[book_path]
                )
                self.assertEqual(res_up["copied"], ["sample.epub"])
                res_ko = _sync_koreader_http_push([book_path], ko_url, password="tok")
                self.assertEqual(res_ko["copied"], ["sample.epub"])
                ok_ko_chk, _ = test_network_delivery_connection("koreader", {"koreader_host": ko_url})
                self.assertTrue(ok_ko_chk)

        self.assertGreaterEqual(len(captured), 3)
        for kw in captured:
            self.assertEqual(kw.get("max_redirects"), 0)
            self.assertIsNotNone(kw.get("allowed_hosts"))
            self.assertGreaterEqual(len(kw["allowed_hosts"]), 1)


class TestCoverAiSecurityAndUnpacking(unittest.TestCase):
    def test_openai_images_forces_allow_local_false_and_unpacks_tuple(self):
        buf = io.BytesIO()
        Image.new("RGB", (64, 64), color=(12, 34, 56)).save(buf, format="PNG")
        fake_png = buf.getvalue()
        api_base = _make_url("https", "api.openai.com", "/v1")
        img_url = _make_url("https", "images.example.test", "/out.png")

        captured_json_kwargs: list[dict] = []
        captured_bytes_kwargs: list[dict] = []

        def _fake_http_json(_url, **kwargs):
            captured_json_kwargs.append(kwargs)
            return {"data": [{"url": img_url}]}

        def _fake_http_bytes(_url, **kwargs):
            captured_bytes_kwargs.append(kwargs)
            return 200, {"content-type": "image/png"}, fake_png

        app_settings = {
            "ai_enabled": True,
            "ai_allow_local_endpoints": True,
            "ai_image_provider": "openai_images",
            "ai_image_api_key": "sk-test-secret",
            "ai_image_base_url": api_base,
            "ai_image_model": "gpt-image-1",
        }
        with (
            patch("core.cover_ai.backends.ai_http_json", side_effect=_fake_http_json),
            patch("core.cover_ai.backends.ai_http_bytes", side_effect=_fake_http_bytes),
        ):
            png_bytes, cache_key = generate_cover_background(
                prompt="Minimalist cover",
                app_settings=app_settings,
                use_cache=False,
            )

        self.assertTrue(png_bytes.startswith(b"\x89PNG"))
        self.assertTrue(cache_key)
        self.assertEqual(len(captured_json_kwargs), 1)
        self.assertFalse(captured_json_kwargs[0].get("allow_local"))
        self.assertEqual(len(captured_bytes_kwargs), 1)
        self.assertFalse(captured_bytes_kwargs[0].get("allow_local"))


class TestTtsSubprocessAndWindowsSecurity(unittest.TestCase):
    def test_run_subprocess_cancellable_large_output_no_deadlock(self):
        code = (
            "import sys; "
            "sys.stdout.write('A' * 300000); sys.stdout.flush(); "
            "sys.stderr.write('B' * 300000); sys.stderr.flush()"
        )
        res = _run_subprocess_cancellable([sys.executable, "-c", code], timeout=15.0)
        self.assertEqual(res.returncode, 0)
        self.assertEqual(len(res.stdout), 300000)
        self.assertEqual(len(res.stderr), 300000)

    def test_run_subprocess_cancellable_forwards_env_and_timeout_reaps(self):
        res = _run_subprocess_cancellable(
            [sys.executable, "-c", "import os; print(os.environ.get('FBC_TEST_VAR', ''))"],
            timeout=10.0,
            env={**os.environ, "FBC_TEST_VAR": "hello-wave1"},
        )
        self.assertEqual(res.returncode, 0)
        self.assertEqual(res.stdout.decode("utf-8").strip(), "hello-wave1")

        with self.assertRaises(TtsError):
            _run_subprocess_cancellable(
                [sys.executable, "-c", "import time; time.sleep(10)"],
                timeout=0.25,
            )

    def test_windows_sapi_uses_static_script_and_env_vars(self):
        captured: dict = {}

        def _fake_run(cmd, *, stdin_bytes=None, cancel_event=None, timeout=300.0, env=None):
            captured["cmd"] = list(cmd)
            captured["env"] = dict(env or {})
            out_path = captured["env"]["FBC_TTS_OUT"]
            with open(out_path, "wb") as fh:
                fh.write(b"RIFF" + b"\x00" * 64)
            return subprocess.CompletedProcess(cmd, 0, b"", b"")

        malicious_voice = "Voice'; Start-Process calc.exe; '"
        with tempfile.TemporaryDirectory() as tmpdir:
            out_dir = Path(tmpdir)
            with (
                patch("core.ai.tts_engines.sys.platform", "win32"),
                patch("core.ai.tts_engines.os.name", "nt"),
                patch("core.ai.tts_engines._find_binary", return_value="powershell.exe"),
                patch("core.ai.tts_engines._tts_hook", side_effect=lambda name, default: _fake_run if name == "_run_subprocess_cancellable" else default),
            ):
                out_wav = synthesize_text_chunk(
                    "Привет мир",
                    out_dir,
                    "chunk'inject",
                    engine="system",
                    voice=malicious_voice,
                    speed=1.25,
                )

        cmd_joined = " ".join(captured["cmd"])
        self.assertNotIn("Start-Process", cmd_joined)
        self.assertNotIn("chunk'inject", cmd_joined)
        self.assertIn("$env:FBC_TTS_VOICE", cmd_joined)
        self.assertIn("$env:FBC_TTS_OUT", cmd_joined)
        self.assertIn("$env:FBC_TTS_TXT", cmd_joined)
        self.assertEqual(captured["env"]["FBC_TTS_VOICE"], malicious_voice)
        self.assertEqual(captured["env"]["FBC_TTS_OUT"], str(out_wav))


class TestMobiPalmDbBounds(unittest.TestCase):
    @staticmethod
    def _build_palmdb(offsets: list[int], payload_size: int = 64) -> bytes:
        header = bytearray(78)
        header[0:4] = b"TEST"
        header[60:68] = b"BOOKMOBI"
        struct.pack_into(">H", header, 76, len(offsets))
        rec_table = bytearray()
        for idx, off in enumerate(offsets):
            rec_table.extend(struct.pack(">IB3s", off, 0, idx.to_bytes(3, "big")))
        return bytes(header) + bytes(rec_table) + (b"X" * payload_size)

    def test_backwards_or_overlapping_offsets_rejected(self):
        base = 78 + 2 * 8
        bad_raw = self._build_palmdb([base + 20, base + 10], payload_size=64)
        with self.assertRaises(MobiError):
            _parse_palmdb(bad_raw)

    def test_out_of_bounds_offset_rejected(self):
        base = 78 + 2 * 8
        bad_raw = self._build_palmdb([base, 99999], payload_size=32)
        with self.assertRaises(MobiError):
            _parse_palmdb(bad_raw)

    def test_valid_monotonic_offsets_accepted(self):
        base = 78 + 2 * 8
        good_raw = self._build_palmdb([base, base + 16], payload_size=64)
        name, db_type, db_creator, records = _parse_palmdb(good_raw)
        self.assertEqual(name, "TEST")
        self.assertEqual(db_type, b"BOOK")
        self.assertEqual(db_creator, b"MOBI")
        self.assertEqual(len(records), 2)
        self.assertEqual(len(records[0]), 16)


class TestComicRarPrevalidation(unittest.TestCase):
    def test_bsdtar_parser_detects_symlink_and_size(self):
        out = (
            "-rw-r--r--  0 user staff   1024 Jan  1 12:00 page01.jpg\n"
            "lrwxr-xr-x  0 user staff      0 Jan  1 12:00 evil -> /etc/passwd\n"
        )
        parsed = _parse_bsdtar_tvf_entries(out)
        self.assertEqual(len(parsed), 2)
        self.assertEqual(parsed[0], ("page01.jpg", 1024, False))
        self.assertEqual(parsed[1][0], "evil")
        self.assertTrue(parsed[1][2])
        with self.assertRaises(CbrSecurityError):
            _validate_parsed_rar_entries(parsed, max_entries=100, max_entry_bytes=10**6, max_total_bytes=10**7)

    def test_unrar_lt_parser_detects_oversized_and_symlink(self):
        out = (
            "Name: page01.jpg\n"
            "Type: File\n"
            "Size: 5000000\n\n"
            "Name: link01\n"
            "Type: Symlink\n"
            "Size: 0\n"
            "Target: /etc/hosts\n"
        )
        parsed = _parse_unrar_lt_entries(out)
        self.assertEqual(len(parsed), 2)
        self.assertEqual(parsed[0], ("page01.jpg", 5000000, False))
        self.assertTrue(parsed[1][2])
        with self.assertRaises(CbrSecurityError):
            _validate_parsed_rar_entries(parsed[:1], max_entries=100, max_entry_bytes=1000, max_total_bytes=10**7)

    def test_lsar_json_parser_detects_symlink(self):
        payload = json.dumps({
            "lsarContents": [
                {"XADFileName": "001.jpg", "XADFileSize": 512, "XADIsDirectory": False},
                {"XADFileName": "bad_link", "XADFileSize": 0, "XADIsSymbolicLink": True},
            ]
        })
        parsed = _parse_lsar_json_entries(payload)
        self.assertEqual(len(parsed), 2)
        self.assertTrue(parsed[1][2])

    def test_prevalidate_normalizes_cbr_path_to_abspath(self):
        captured_cmds: list[list[str]] = []

        def _fake_run(cmd, **_kwargs):
            captured_cmds.append(list(cmd))
            return subprocess.CompletedProcess(
                cmd,
                0,
                stdout="-rw-r--r--  0 u g 100 Jan  1 12:00 001.jpg\n",
                stderr="",
            )

        with patch("core.comic_rar._run_subprocess_cancellable", side_effect=_fake_run):
            _prevalidate_rar_entries(
                "-evil.cbr",
                "bsdtar",
                "/usr/bin/bsdtar",
                max_entries=100,
                max_entry_bytes=10**6,
                max_total_bytes=10**7,
                timeout=30,
            )
        self.assertEqual(len(captured_cmds), 1)
        self.assertTrue(os.path.isabs(captured_cmds[0][-1]))


class TestLanOpdsLocalPathConfinement(unittest.TestCase):
    def test_is_local_path_within_source_and_handler_returns_403(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            allowed_dir = os.path.join(tmpdir, "books")
            outside_dir = os.path.join(tmpdir, "secrets")
            os.makedirs(allowed_dir)
            os.makedirs(outside_dir)
            inside_file = os.path.join(allowed_dir, "ok.fb2")
            outside_file = os.path.join(outside_dir, "secret.txt")
            with open(inside_file, "wb") as fh:
                fh.write(b"ok")
            with open(outside_file, "wb") as fh:
                fh.write(b"top-secret")

            src = SimpleNamespace(source_id="local_1", custom_dir=allowed_dir, name="MyBooks")
            outside_book = SimpleNamespace(
                source_id="local_1",
                local_path=outside_file,
                local_format="fb2",
                title="Secret",
            )
            fake_catalog = SimpleNamespace(
                db_path=inside_file,  # existing file so has_local_folders is True
                get_book_by_rowid=lambda _rid: outside_book,
            )
            srv = LanDeliveryServer(
                online_catalog_index=fake_catalog,
                local_folder_sources=[src],
                opds_enabled=True,
            )

            self.assertTrue(srv._is_local_path_within_source("local_1", inside_file))
            self.assertFalse(srv._is_local_path_within_source("local_1", outside_file))
            self.assertEqual(srv._get_local_book_cover(1, outside_book), (None, None))

            # In-memory HTTP handler test without binding any socket
            responses: list[int] = []
            handler = object.__new__(_LanRequestHandler)
            handler.server = SimpleNamespace(owner=srv)
            handler.client_address = ("127.0.0.1", 12345)
            handler.headers = {}
            handler.wfile = io.BytesIO()
            handler.send_response = lambda code, _msg=None: responses.append(int(code))
            handler.send_header = lambda _k, _v: None
            handler.end_headers = lambda: None

            handler._handle_opds_request(["local", "book", "1", "source"], "", head_only=False)
            self.assertEqual(responses[-1], 403)

            handler._handle_opds_request(["local", "cover", "1"], "", head_only=False)
            self.assertEqual(responses[-1], 403)


class TestInpxSwapCoordinatorAndReadonlyLeak(unittest.TestCase):
    def test_acquire_reader_raises_timeout_when_writer_holds_swap(self):
        coord = _DbSwapCoordinator()
        with coord.exclusive_swap():
            with self.assertRaises(TimeoutError):
                coord.acquire_reader(timeout=0.05)

    def test_open_readonly_closes_uncached_connection_on_exit(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = os.path.join(tmpdir, "inpx.sqlite")
            conn = sqlite3.connect(db_path)
            conn.execute("CREATE TABLE t (x INT)")
            conn.commit()
            conn.close()

            idx = InpxLibraryIndex(db_path)
            tid = threading.get_ident()
            with idx._open_readonly() as ro_conn:
                # Имитируем инвалидацию кэша во время активного чтения
                idx._ro_conns.pop(tid, None)
            # После выхода из контекста некэшированное соединение должно быть закрыто
            with self.assertRaises(sqlite3.ProgrammingError):
                ro_conn.execute("SELECT 1")
            idx.close()


class TestUserStateAtomicityAndRollback(unittest.TestCase):
    def test_import_from_dict_invalid_payload_preserves_existing_data(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = os.path.join(tmpdir, "user_state.db")
            store = UserStateStore(db_path)
            try:
                store.set_status("inpx:1", "reading")
                store.set_rating("inpx:1", 5)

                with self.assertRaises(ValueError):
                    store.import_from_dict(
                        {
                            "shelves": [{"id": "not-an-int", "name": "Bad"}],
                            "reading_items": [],
                        },
                        mode="replace",
                    )

                st = store.get_item("inpx:1")
                self.assertIsNotNone(st)
                self.assertEqual(st.status, "reading")
                self.assertEqual(st.rating, 5)
            finally:
                store.close()

    def test_cache_reloads_from_db_when_transaction_fails(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = os.path.join(tmpdir, "user_state.db")
            store = UserStateStore(db_path)
            try:
                store.set_status("inpx:1", "want")

                class _FailingConn:
                    def __init__(self, real):
                        self._real = real

                    def __enter__(self):
                        return self

                    def __exit__(self, exc_type, exc, tb):
                        return False

                    def execute(self, *_args, **_kwargs):
                        raise sqlite3.OperationalError("simulated disk error")

                real_conn = store._conn
                store._conn = _FailingConn(real_conn)
                with self.assertRaises(sqlite3.OperationalError):
                    store.set_status("inpx:1", "read")
                store._conn = real_conn
                store._reload_cache_locked()
                st = store.get_item("inpx:1")
                self.assertIsNotNone(st)
                self.assertEqual(st.status, "want")
            finally:
                store.close()


class TestFsUtilsCrossDeviceReplace(unittest.TestCase):
    def test_atomic_replace_exdev_fallback_succeeds(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            src = os.path.join(tmpdir, "src.bin")
            dst = os.path.join(tmpdir, "dst.bin")
            with open(src, "wb") as fh:
                fh.write(b"payload-12345")

            real_replace = os.replace
            calls = {"n": 0}

            def _exdev_first(a, b):
                calls["n"] += 1
                if calls["n"] == 1:
                    raise OSError(errno.EXDEV, "Invalid cross-device link")
                return real_replace(a, b)

            with patch("core.fs_utils.os.replace", side_effect=_exdev_first):
                atomic_replace(src, dst, allow_cross_device=True)

            self.assertFalse(os.path.exists(src))
            with open(dst, "rb") as fh:
                self.assertEqual(fh.read(), b"payload-12345")


class TestLoggerPrivacyAndPermissions(unittest.TestCase):
    def test_redact_sensitive_text_masks_secrets_and_emails(self):
        sample = (
            "Authorization: Bearer super_secret_token_999\n"
            "Cookie: session=abc123\n"
            "api_key=my_api_key_value_12345\n"
            "key=sk-proj-abcdefghijklmno123456\n"
            "user=alice.smith@example.com\n"
        )
        redacted = _redact_sensitive_text(sample)
        self.assertNotIn("super_secret_token_999", redacted)
        self.assertNotIn("session=abc123", redacted)
        self.assertNotIn("my_api_key_value_12345", redacted)
        self.assertNotIn("sk-proj-abcdefghijklmno123456", redacted)
        self.assertNotIn("alice.smith@example.com", redacted)
        self.assertIn("[REDACTED]", redacted)
        self.assertIn("[REDACTED_EMAIL]", redacted)

        fmt = _HomePathMaskFormatter("%(message)s")
        import logging

        rec = logging.LogRecord("t", logging.INFO, "", 0, "token=secret_val_42", (), None)
        self.assertNotIn("secret_val_42", fmt.format(rec))

    def test_unraisable_hook_logs_type_not_repr(self):
        class _SecretObj:
            def __repr__(self):
                return "SecretObj(password=TOP_SECRET_VALUE)"

        logged: list[str] = []

        class _FakeLog:
            def error(self, msg, *args):
                logged.append(msg % args)

        unraisable = SimpleNamespace(
            exc_type=RuntimeError,
            exc_value=RuntimeError("boom"),
            exc_traceback=None,
            err_msg="in __del__",
            object=_SecretObj(),
        )
        with (
            patch("core.logger.get_logger", return_value=_FakeLog()),
            patch("core.logger._ORIG_UNRAISABLEHOOK", None),
        ):
            _debug_unraisablehook(unraisable)

        self.assertEqual(len(logged), 1)
        self.assertIn("obj_type=_SecretObj", logged[0])
        self.assertNotIn("TOP_SECRET_VALUE", logged[0])

    def test_crash_log_masking_and_posix_permissions(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            crash_path = os.path.join(tmpdir, "fbc_gui_crash.log")
            with open(crash_path, "w", encoding="utf-8") as fh:
                fh.write("Crash with Authorization: Bearer secret_abc and bob@example.org\n")
            _restrict_file_permissions(crash_path)
            if os.name == "posix":
                mode = stat.S_IMODE(os.stat(crash_path).st_mode)
                self.assertEqual(mode, 0o600)

            masked_preview = read_masked_crash_log(crash_path)
            self.assertNotIn("secret_abc", masked_preview)
            self.assertNotIn("bob@example.org", masked_preview)

            changed = mask_crash_log_file(crash_path)
            self.assertTrue(changed)
            with open(crash_path, encoding="utf-8") as fh:
                on_disk = fh.read()
            self.assertNotIn("secret_abc", on_disk)
            self.assertNotIn("bob@example.org", on_disk)


class TestCiWorkflowHardening(unittest.TestCase):
    def test_workflows_pin_40_char_shas_and_disable_persist_credentials(self):
        sha_re = re.compile(r"uses:\s+actions/[a-zA-Z0-9_-]+@([0-9a-f]{40})\b")
        any_action_re = re.compile(r"uses:\s+actions/[a-zA-Z0-9_-]+@([^\s#]+)")

        for fname in ("tests.yml", "release.yml", "homebrew-tap.yml"):
            path = os.path.join(_REPO_ROOT, ".github", "workflows", fname)
            with open(path, encoding="utf-8") as fh:
                content = fh.read()
            all_refs = any_action_re.findall(content)
            pinned_refs = sha_re.findall(content)
            self.assertGreater(len(all_refs), 0, f"No actions found in {fname}")
            self.assertEqual(len(all_refs), len(pinned_refs), f"Unpinned actions in {fname}: {all_refs}")

            checkout_count = content.count("uses: actions/checkout@")
            persist_false_count = content.count("persist-credentials: false")
            self.assertEqual(
                checkout_count,
                persist_false_count,
                f"Expected persist-credentials: false on every checkout in {fname}",
            )

    def test_tests_yml_lints_fbc_cli_and_release_yml_verifies_version(self):
        with open(os.path.join(_REPO_ROOT, ".github", "workflows", "tests.yml"), encoding="utf-8") as fh:
            tests_yml = fh.read()
        self.assertIn("fbc_cli.py", tests_yml)

        with open(os.path.join(_REPO_ROOT, ".github", "workflows", "release.yml"), encoding="utf-8") as fh:
            release_yml = fh.read()
        self.assertIn("verify-version:", release_yml)
        self.assertIn("needs: [verify-version", release_yml)


if __name__ == "__main__":
    unittest.main()
