"""Регрессионные тесты устойчивости LAN-сервера, кэша, CSP, буквицы и OPDS XML (Волна 2.2)."""

from __future__ import annotations

import io
import os
import threading
import unittest
from http import HTTPStatus
from types import SimpleNamespace
from unittest import mock

from core.css_preview import _build_book_mode_preview_parts, _prepare_preview_style_context
from core.fb2_processor import ConversionCancelledError
from core.lan_http_utils import _LanConversionCache
from core.lan_server import (
    AUTH_RATE_LIMIT_MAX_FAILS,
    LanDeliveryServer,
    _LanRequestHandler,
    _QuietThreadingHTTPServer,
)
from core.online_libraries.models import PROVIDER_OPDS, LibrarySourceConfig
from core.online_libraries.opds_provider import OpdsLibraryProvider


class _FakeHandler(_LanRequestHandler):
    """Облегчённый хендлер без реального сокета для проверки заголовков и авторизации."""

    def __init__(self, owner: LanDeliveryServer, path: str, headers: dict[str, str] | None = None, client_ip: str = "192.168.1.50"):
        self.server = SimpleNamespace(owner=owner)
        self.path = path
        self.headers = headers or {}
        self.client_address = (client_ip, 54321)
        self.wfile = io.BytesIO()
        self.status_code: int | None = None
        self.sent_headers: list[tuple[str, str]] = []

    def send_response(self, code, message=None):
        self.status_code = int(code)

    def send_header(self, keyword, value):
        self.sent_headers.append((keyword, value))

    def end_headers(self):
        pass


class TestLanServerWave22(unittest.TestCase):
    def test_basic_auth_with_empty_password_auto_switches_to_token(self):
        srv = LanDeliveryServer(auth_mode="basic", username="fbc", password="")
        self.assertEqual(srv.auth_mode, "token")
        self.assertTrue(srv.token)
        self.assertFalse(srv._check_basic_auth("Basic ZmJjOg=="))

    def test_auth_rate_limit_returns_429_after_threshold(self):
        srv = LanDeliveryServer(auth_mode="token", token="goodtok", lan_only=True)
        for _ in range(AUTH_RATE_LIMIT_MAX_FAILS - 1):
            h = _FakeHandler(srv, "/s/wrongtok/")
            res = h._authorize_and_strip_prefix("/s/wrongtok/")
            self.assertIsNone(res)
            self.assertEqual(h.status_code, HTTPStatus.FORBIDDEN)

        # На N-й ошибке IP блокируется и возвращает 429 Too Many Requests
        h_block = _FakeHandler(srv, "/s/wrongtok/")
        self.assertIsNone(h_block._authorize_and_strip_prefix("/s/wrongtok/"))
        self.assertEqual(h_block.status_code, HTTPStatus.TOO_MANY_REQUESTS)
        hdrs = dict(h_block.sent_headers)
        self.assertIn("Retry-After", hdrs)

        # Даже с правильным токеном заблокированный IP получает 429
        h_still = _FakeHandler(srv, "/s/goodtok/")
        self.assertIsNone(h_still._authorize_and_strip_prefix("/s/goodtok/"))
        self.assertEqual(h_still.status_code, HTTPStatus.TOO_MANY_REQUESTS)

    def test_csp_includes_frame_ancestors_none(self):
        srv = LanDeliveryServer(auth_mode="none", lan_only=True)
        h = _FakeHandler(srv, "/")
        h._handle_request(head_only=False)
        self.assertEqual(h.status_code, HTTPStatus.OK)
        hdrs = {k.lower(): v for k, v in h.sent_headers}
        csp = hdrs.get("content-security-policy", "")
        self.assertIn("frame-ancestors 'none'", csp)

    def test_connection_limit_rejects_when_semaphore_exhausted(self):
        srv_inst = _QuietThreadingHTTPServer.__new__(_QuietThreadingHTTPServer)
        srv_inst._conn_sem = threading.BoundedSemaphore(1)
        srv_inst.shutdown_request = mock.Mock()
        # Захватываем единственный слот
        self.assertTrue(srv_inst._conn_sem.acquire(blocking=False))
        try:
            fake_req = object()
            srv_inst.process_request(fake_req, ("127.0.0.1", 12345))
            srv_inst.shutdown_request.assert_called_once_with(fake_req)
        finally:
            srv_inst._conn_sem.release()

    def test_conversion_cache_cleanup_race_leaves_no_temp_dir_and_evicts_key_locks(self):
        cache = _LanConversionCache(max_files=2)
        cache_dir = cache.cache_dir
        try:
            # Создаём 3 элемента при max_files=2 -> первый должен вытесниться вместе с _key_locks
            for i in range(3):
                def _mk(dest_dir, _ev, idx=i):
                    p = os.path.join(dest_dir, f"book_{idx}.epub")
                    with open(p, "wb") as fh:
                        fh.write(b"epub")
                    return p

                cache.get_or_convert(f"key_{i}", _mk)

            self.assertNotIn("key_0", cache._key_locks)
            self.assertEqual(len(cache._entries), 2)

            # Гонка: converter_fn работает, пока в другом потоке вызывается cleanup()
            entered = threading.Event()
            release = threading.Event()
            err_box: list[BaseException] = []

            def _slow_convert(dest_dir, _ev):
                entered.set()
                release.wait(timeout=2.0)
                os.makedirs(dest_dir, exist_ok=True)
                p = os.path.join(dest_dir, "late.epub")
                with open(p, "wb") as fh:
                    fh.write(b"late")
                return p

            def _worker():
                try:
                    cache.get_or_convert("late_key", _slow_convert)
                except BaseException as exc:
                    err_box.append(exc)

            t = threading.Thread(target=_worker, daemon=True)
            t.start()
            self.assertTrue(entered.wait(timeout=2.0))
            cache.cleanup()
            release.set()
            t.join(timeout=2.0)

            self.assertTrue(err_box and isinstance(err_box[0], ConversionCancelledError))
            self.assertFalse(os.path.exists(cache_dir))
        finally:
            cache.cleanup()

    def test_dropcap_handles_leading_html_entities_in_css_preview(self):
        ctx = _prepare_preview_style_context({}, {}, "", rich_html=False, grayscale=False)
        for sample, expected_lead, expected_char in (
            ("&quot;Привет, мир!", "&quot;", "П"),
            ("&laquo;— Здравствуй", "&laquo;— ", "З"),
        ):
            _, _, right_parts, body_parts, _ = _build_book_mode_preview_parts(
                {"title": "T", "blocks": [("p", sample)]},
                ctx,
                dropcaps_enable=True,
            )
            html_out = "\n".join(right_parts + body_parts)
            self.assertIn(f"{expected_lead}<span class=\"dropcap\"", html_out)
            self.assertIn(f">{expected_char}</span>", html_out)

    def test_opds_provider_parses_xml_larger_than_2mb_within_8mb_limit(self):
        src = LibrarySourceConfig(source_id="opds1", provider_type=PROVIDER_OPDS, name="OPDS", url="")
        prov = OpdsLibraryProvider(src)
        # 2.3 МБ валидный Atom XML с одним entry — больше старого 2 МБ лимита, но меньше 8 МБ MAX_OPDS_FEED_BYTES
        padding = " " * (2_300_000)
        xml_bytes = (
            b'<?xml version="1.0" encoding="utf-8"?>'
            b'<feed xmlns="http://www.w3.org/2005/Atom">'
            b"<title>Big Feed</title>"
            + padding.encode("ascii")
            + b"</feed>"
        )
        parsed = prov._parse_opds1_xml(xml_bytes, "")
        self.assertEqual(parsed["title"], "Big Feed")


if __name__ == "__main__":
    unittest.main()
