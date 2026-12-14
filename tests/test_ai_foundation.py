"""Модульные тесты фундамента интеллектуального слоя (core/ai/* и хранение секретов AI)."""

import io
import json
import os
import tempfile
import threading
import unittest
from unittest.mock import patch

from core.ai import (
    AiCache,
    AiCancelledError,
    AiHttpError,
    ai_http_bytes,
    ai_http_json,
    chat_completion,
    resolve_ai_secret,
    test_image_connection,
    test_llm_connection,
)
from core.config import get_default_app_settings, load_app_settings, save_app_settings


class _FakeHttpResponse:
    def __init__(self, body: bytes, status: int = 200, headers: dict | None = None):
        self._bio = io.BytesIO(body)
        self.status = status
        self.headers = headers or {"Content-Type": "application/json"}

    def read(self, n: int = -1) -> bytes:
        return self._bio.read(n)

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        return False


class TestAiHttpSecurity(unittest.TestCase):
    def test_blocks_plain_http_for_public_provider(self):
        with self.assertRaises(AiHttpError):
            ai_http_bytes("http://example.com/v1/models", allow_local=False)

    def test_blocks_loopback_when_allow_local_false(self):
        with self.assertRaises(AiHttpError):
            ai_http_bytes("https://localhost:11434/api/tags", allow_local=False)

    def test_always_blocks_link_local_even_when_allow_local_true(self):
        link_local_url = "http://" + ".".join(("169", "254", "1", "2")) + "/status"
        with self.assertRaises(AiHttpError):
            ai_http_bytes(link_local_url, allow_local=True)

    def test_enforces_response_size_limit(self):
        big = _FakeHttpResponse(b"x" * 5000)
        with (
            patch("core.ai.http.is_allowed_network_target", return_value=True),
            patch("core.ai.http.safe_urlopen", return_value=big),
        ):
            with self.assertRaises(AiHttpError):
                ai_http_bytes("http://localhost:11434/api/tags", allow_local=True, max_bytes=2048)

    def test_cancellation_aborts_before_request(self):
        ev = threading.Event()
        ev.set()
        with self.assertRaises(AiCancelledError):
            ai_http_json("http://localhost:11434/api/tags", allow_local=True, cancel_event=ev)

    def test_ndjson_stream_enforces_max_bytes_and_max_events(self):
        import urllib.parse

        from core.ai.http import ai_http_ndjson_stream

        url = urllib.parse.urlunsplit(("http", "localhost:11434", "/api/pull", "", ""))

        class _FakeStreamResp:
            def __init__(self, lines: list[bytes]):
                self._lines = list(lines)

            def __iter__(self):
                return iter(self._lines)

            def __enter__(self):
                return self

            def __exit__(self, exc_type, exc_val, exc_tb):
                return False

        big_lines = [b'{"status":"pulling","data":"' + b"a" * 80 + b'"}\n'] * 3
        with (
            patch("core.ai.http.is_allowed_network_target", return_value=True),
            patch("core.ai.http.safe_urlopen", return_value=_FakeStreamResp(big_lines)),
        ):
            with self.assertRaises(AiHttpError):
                list(ai_http_ndjson_stream(url, allow_local=True, max_bytes=120))

        many_lines = [b'{"status":"ok"}\n'] * 5
        with (
            patch("core.ai.http.is_allowed_network_target", return_value=True),
            patch("core.ai.http.safe_urlopen", return_value=_FakeStreamResp(many_lines)),
        ):
            with self.assertRaises(AiHttpError):
                list(ai_http_ndjson_stream(url, allow_local=True, max_events=3))


class TestAiCache(unittest.TestCase):
    def test_cache_crud_stats_and_clear(self):
        with tempfile.TemporaryDirectory() as tmp:
            db_path = os.path.join(tmp, "ai_cache.sqlite")
            with AiCache(db_path) as cache:
                k1 = AiCache.make_key("xray", "book1", "qwen2.5")
                k2 = AiCache.make_key("cover_bg", "book1", "flux")
                self.assertEqual(k1, AiCache.make_key("xray", "book1", "qwen2.5"))
                self.assertNotEqual(k1, k2)

                cache.set(k1, "xray", {"entities": [{"name": "Geralt"}]}, meta={"model": "qwen2.5"})
                cache.set(k2, "cover_bg", b"\x89PNG\r\n\x1a\nfake", content_type="image/png")

                self.assertEqual(cache.get_json(k1), {"entities": [{"name": "Geralt"}]})
                rec2 = cache.get(k2)
                self.assertIsNotNone(rec2)
                self.assertEqual(rec2["payload"], b"\x89PNG\r\n\x1a\nfake")
                self.assertEqual(rec2["content_type"], "image/png")

                st = cache.stats()
                self.assertEqual(st["count"], 2)
                self.assertGreater(st["total_bytes"], 10)
                self.assertEqual(st["by_kind"]["xray"]["count"], 1)

                removed_xray = cache.clear(kind="xray")
                self.assertEqual(removed_xray, 1)
                self.assertIsNone(cache.get(k1))
                self.assertIsNotNone(cache.get(k2))

                self.assertTrue(cache.delete(k2))
                self.assertEqual(cache.stats()["count"], 0)

    def test_cache_ttl_expiration(self):
        with tempfile.TemporaryDirectory() as tmp:
            db_path = os.path.join(tmp, "ai_cache.sqlite")
            with AiCache(db_path) as cache:
                k = AiCache.make_key("ttl_test")
                with patch("core.ai.cache.time.time", return_value=1000):
                    cache.set(k, "llm", {"ok": True}, ttl_sec=10)
                with patch("core.ai.cache.time.time", return_value=1005):
                    self.assertEqual(cache.get_json(k), {"ok": True})
                with patch("core.ai.cache.time.time", return_value=1015):
                    self.assertIsNone(cache.get(k))


class TestAiClientAndSecrets(unittest.TestCase):
    def test_env_secret_fallback(self):
        with patch.dict(os.environ, {"FBC_LLM_API_KEY": "demo-env-token"}, clear=False):
            self.assertEqual(resolve_ai_secret({}, "ai_llm_api_key", "FBC_LLM_API_KEY"), "demo-env-token")
            self.assertEqual(
                resolve_ai_secret({"ai_llm_api_key": "demo-cfg-token"}, "ai_llm_api_key", "FBC_LLM_API_KEY"),
                "demo-cfg-token",
            )

    def test_ollama_connection_and_chat_completion(self):
        cfg = {
            "ai_llm_provider": "ollama",
            "ai_llm_base_url": "http://localhost:11434",
            "ai_llm_model": "qwen2.5:7b",
            "ai_allow_local_endpoints": "true",
        }
        with patch(
            "core.ai.client.ai_http_json",
            return_value={"models": [{"name": "qwen2.5:7b"}, {"name": "llama3.1:8b"}]},
        ):
            ok, details = test_llm_connection(cfg)
        self.assertTrue(ok)
        self.assertIn("qwen2.5:7b", details)

        with patch(
            "core.ai.client.ai_http_json",
            return_value={"message": {"content": '{"entities": []}'}},
        ) as mock_http:
            out = chat_completion(cfg, [{"role": "user", "content": "Hello"}], json_mode=True)
        self.assertEqual(out, '{"entities": []}')
        self.assertEqual(mock_http.call_args.kwargs["payload"]["format"], "json")
        # Global default (auto) must not force num_ctx on general chat_completion calls
        self.assertNotIn("num_ctx", mock_http.call_args.kwargs["payload"]["options"])

        # Explicit global ai_llm_num_ctx and per-call num_ctx override
        cfg_ctx = dict(cfg, ai_llm_num_ctx="8192")
        with patch(
            "core.ai.client.ai_http_json",
            return_value={"message": {"content": '{"entities": []}'}},
        ) as mock_ctx:
            chat_completion(cfg_ctx, [{"role": "user", "content": "Hello"}], json_mode=True)
            self.assertEqual(mock_ctx.call_args.kwargs["payload"]["options"]["num_ctx"], 8192)
            chat_completion(cfg_ctx, [{"role": "user", "content": "Hello"}], json_mode=True, num_ctx=4096)
            self.assertEqual(mock_ctx.call_args.kwargs["payload"]["options"]["num_ctx"], 4096)

        # Verify automatic retry with num_ctx=2048 on Metal/GPU OutOfMemory (HTTP 500)
        oom_err = AiHttpError(
            "HTTP 500: mlx: [METAL] Insufficient Memory (kIOGPUCommandBufferCallbackErrorOutOfMemory)",
            status_code=500,
        )
        with patch(
            "core.ai.client.ai_http_json",
            side_effect=[oom_err, {"message": {"content": '{"hints": []}'}}],
        ) as mock_oom:
            out_oom = chat_completion(
                cfg, [{"role": "user", "content": "Hello"}], json_mode=True, max_tokens=1600, num_ctx=4096
            )
        self.assertEqual(out_oom, '{"hints": []}')
        self.assertEqual(mock_oom.call_count, 2)
        self.assertEqual(mock_oom.call_args_list[1].kwargs["payload"]["options"]["num_ctx"], 2048)
        self.assertEqual(mock_oom.call_args_list[1].kwargs["payload"]["options"]["num_predict"], 900)

    def test_comfyui_and_a1111_connection_checks(self):
        with patch("core.ai.client.ai_http_json", return_value={"system": {"comfyui_version": "0.3.10"}}):
            ok, details = test_image_connection({"ai_image_provider": "comfyui"})
        self.assertTrue(ok)
        self.assertIn("0.3.10", details)

        with patch("core.ai.client.ai_http_json", return_value=[{"title": "flux1.safetensors"}]):
            ok2, details2 = test_image_connection({"ai_image_provider": "a1111"})
        self.assertTrue(ok2)
        self.assertIn("1 checkpoint", details2)

    def test_ai_keys_are_never_written_plaintext_to_settings_json(self):
        with tempfile.TemporaryDirectory() as tmp:
            settings_path = os.path.join(tmp, "settings.json")
            stored: dict[str, str] = {}

            def _fake_save(account, secret):
                stored[account] = secret
                return True

            def _fake_load(account):
                return stored.get(account, "")

            s = get_default_app_settings()
            s["ai_llm_api_key"] = "demo-llm-token"
            s["ai_image_api_key"] = "demo-img-token"

            with (
                patch("core.config._save_secret_secure", side_effect=_fake_save),
                patch("core.config._load_secret_secure", side_effect=_fake_load),
            ):
                save_app_settings(settings_path, s)
                with open(settings_path, encoding="utf-8") as fh:
                    raw_disk = json.load(fh)
                self.assertEqual(raw_disk["ai_llm_api_key"], "")
                self.assertEqual(raw_disk["ai_image_api_key"], "")
                self.assertEqual(stored["ai_llm_api_key"], "demo-llm-token")
                self.assertEqual(stored["ai_image_api_key"], "demo-img-token")

                loaded = get_default_app_settings()
                load_app_settings(settings_path, loaded)
                self.assertEqual(loaded["ai_llm_api_key"], "demo-llm-token")
                self.assertEqual(loaded["ai_image_api_key"], "demo-img-token")


if __name__ == "__main__":
    unittest.main()
