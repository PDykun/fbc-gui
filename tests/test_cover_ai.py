"""Unit tests for Stage 2: AI Cover Studio background generation and E Ink Contrast Guard."""

from __future__ import annotations

import base64
import io
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from PIL import Image

from core.cover_ai import (
    AI_STYLES,
    CoverAiError,
    _worst_zone_contrast,
    build_cover_prompt,
    compose_ai_background_canvas,
    contrast_ratio,
    derive_series_seed,
    generate_cover_background,
    load_cached_ai_background,
    relative_luminance,
)
from core.cover_studio import (
    PALETTES,
    TEMPLATES,
    CoverMetadata,
    CoverSpec,
    render_cover_bytes,
    render_cover_image,
    render_cover_preview_pair,
    render_template_thumbnail,
)


def _make_sample_png_bytes(size=(256, 384), color=(180, 120, 90)) -> bytes:
    img = Image.new("RGB", size, color=color)
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


class TestCoverAiPromptAndSeed(unittest.TestCase):
    def test_derive_series_seed_is_deterministic_per_series(self):
        s1 = derive_series_seed("Мир Полудня", "Книга 1")
        s2 = derive_series_seed("  мир   полудня ", "Книга 2")
        s3 = derive_series_seed("Ведьмак", "Последнее желание")
        self.assertEqual(s1, s2)
        self.assertNotEqual(s1, s3)
        self.assertGreater(s1, 0)

    def test_build_cover_prompt_deterministic_fallback(self):
        meta = CoverMetadata(
            title="Пикник на обочине",
            author="А. и Б. Стругацкие",
            series="Мир Полудня",
            genre="Научная фантастика",
            annotation="<p>Зона посещения, сталкеры и загадочные артефакты.</p>",
        )
        prompt = build_cover_prompt(meta, app_settings={"ai_enabled": "false"}, style="auto", use_llm=True)
        self.assertIn("no text", prompt.lower())
        self.assertIn("Мир Полудня", prompt)
        self.assertIn("сталкеры", prompt)
        self.assertNotIn("<p>", prompt)

    def test_build_cover_prompt_with_explicit_style(self):
        meta = CoverMetadata(title="Тест", genre="Фэнтези")
        prompt = build_cover_prompt(meta, app_settings=None, style="engraving", use_llm=False)
        self.assertIn("woodcut engraving", prompt.lower())

    @mock.patch("core.cover_ai.prompt.chat_completion", return_value="Misty twilight mountain citadel under silver moon")
    def test_build_cover_prompt_uses_llm_when_enabled(self, mock_chat):
        meta = CoverMetadata(
            title="Трон из стекла",
            genre="Фэнтези",
            annotation="История о замке на краю пропасти.",
        )
        settings = {
            "ai_enabled": "true",
            "ai_allow_local_endpoints": "true",
            "ai_llm_provider": "ollama",
            "ai_llm_model": "qwen2.5:7b",
        }
        prompt = build_cover_prompt(meta, app_settings=settings, style="oil_painting", use_llm=True)
        mock_chat.assert_called_once()
        self.assertIn("Misty twilight mountain citadel", prompt)
        self.assertIn("no text", prompt.lower())

    @mock.patch("core.cover_ai.prompt.chat_completion", side_effect=RuntimeError("LLM offline"))
    def test_build_cover_prompt_falls_back_on_llm_error(self, _mock_chat):
        meta = CoverMetadata(title="Дюна", genre="Фантастика")
        settings = {
            "ai_enabled": "true",
            "ai_allow_local_endpoints": "true",
            "ai_llm_provider": "ollama",
        }
        prompt = build_cover_prompt(meta, app_settings=settings, style="scifi_art", use_llm=True)
        self.assertIn("science fiction", prompt.lower())
        self.assertIn("no text", prompt.lower())


class TestCoverAiProvidersAndCache(unittest.TestCase):
    def test_validation_errors(self):
        with self.assertRaises(CoverAiError):
            generate_cover_background("", {"ai_enabled": "true"})

        with self.assertRaises(CoverAiError):
            generate_cover_background("misty forest", {"ai_enabled": "false"})

        with self.assertRaises(CoverAiError):
            generate_cover_background(
                "misty forest",
                {
                    "ai_enabled": "true",
                    "ai_allow_local_endpoints": "false",
                    "ai_image_provider": "comfyui",
                },
            )

        with self.assertRaises(CoverAiError):
            generate_cover_background(
                "misty forest",
                {
                    "ai_enabled": "true",
                    "ai_image_provider": "openai_images",
                    "ai_image_api_key": "",
                },
            )

    @mock.patch("core.cover_ai.backends.ai_http_json")
    def test_a1111_generation_and_cache_hit(self, mock_json):
        sample_png = _make_sample_png_bytes((256, 384), (40, 80, 120))
        mock_json.return_value = {"images": [base64.b64encode(sample_png).decode("ascii")]}

        settings = {
            "ai_enabled": "true",
            "ai_allow_local_endpoints": "true",
            "ai_image_provider": "a1111",
            "ai_image_base_url": "http://localhost:7860",
        }
        with tempfile.TemporaryDirectory() as tmp:
            cache_path = Path(tmp) / "ai_cache.sqlite"
            png1, key1 = generate_cover_background(
                "misty mountain valley",
                settings,
                seed=12345,
                cache_path=cache_path,
            )
            self.assertEqual(mock_json.call_count, 1)
            self.assertTrue(png1.startswith(b"\x89PNG"))
            self.assertTrue(key1)

            # Second call with same args must hit SQLite cache without HTTP call
            png2, key2 = generate_cover_background(
                "misty mountain valley",
                settings,
                seed=12345,
                cache_path=cache_path,
            )
            self.assertEqual(mock_json.call_count, 1)
            self.assertEqual(key1, key2)
            self.assertEqual(png1, png2)

            loaded = load_cached_ai_background(key1, cache_path)
            self.assertIsNotNone(loaded)
            self.assertEqual(loaded.size, (256, 384))
            self.assertEqual(loaded.mode, "RGB")

    @mock.patch("core.cover_ai.comfyui.ai_http_bytes")
    @mock.patch("core.cover_ai.comfyui.ai_http_json")
    def test_comfyui_workflow_poll_and_view(self, mock_json, mock_bytes):
        sample_png = _make_sample_png_bytes((256, 384), (90, 50, 110))
        mock_json.side_effect = [
            {"prompt_id": "abc-123"},
            {
                "abc-123": {
                    "outputs": {
                        "9": {
                            "images": [
                                {"filename": "fbc_cover_bg_0001.png", "subfolder": "", "type": "output"}
                            ]
                        }
                    }
                }
            },
        ]
        mock_bytes.return_value = (200, {"content-type": "image/png"}, sample_png)

        settings = {
            "ai_enabled": "true",
            "ai_allow_local_endpoints": "true",
            "ai_image_provider": "comfyui",
            "ai_image_base_url": "http://localhost:8188",
            "ai_image_model": "flux1-schnell.safetensors",
        }
        png_bytes, key = generate_cover_background("starlit ocean", settings, seed=77, cache_path=None)
        self.assertTrue(png_bytes.startswith(b"\x89PNG"))
        self.assertTrue(key)
        self.assertEqual(mock_json.call_count, 2)
        mock_bytes.assert_called_once()
        self.assertIn("fbc_cover_bg_0001.png", mock_bytes.call_args.args[0])

    @mock.patch("core.cover_ai.backends.ai_http_json")
    def test_openai_images_b64_json(self, mock_json):
        sample_png = _make_sample_png_bytes((256, 384), (30, 60, 45))
        mock_json.return_value = {
            "data": [{"b64_json": base64.b64encode(sample_png).decode("ascii")}]
        }
        settings = {
            "ai_enabled": "true",
            "ai_image_provider": "openai_images",
            "ai_image_base_url": "https://api.openai.com/v1",
            "ai_image_model": "gpt-image-1",
            "ai_image_api_key": "demo-img-token",
        }
        png_bytes, _key = generate_cover_background("ancient library", settings, seed=99)
        self.assertTrue(png_bytes.startswith(b"\x89PNG"))
        mock_json.assert_called_once()
        headers = mock_json.call_args.kwargs.get("headers") or {}
        self.assertEqual(headers.get("Authorization"), "Bearer demo-img-token")

    @mock.patch("core.cover_ai.comfyui.ai_http_bytes")
    @mock.patch("core.cover_ai.comfyui.ai_http_json")
    @mock.patch("core.cover_ai.backends.ai_http_json")
    def test_comfyui_flux_and_forge_providers(self, mock_backend_json, mock_comfy_json, mock_bytes):
        sample_png = _make_sample_png_bytes((256, 384), (60, 90, 120))
        mock_comfy_json.side_effect = [
            {
                "CheckpointLoaderSimple": {
                    "input": {"required": {"ckpt_name": [["sd_xl_base.safetensors", "flux1-schnell-fp8.safetensors"]]}}
                }
            },
            {"prompt_id": "flux-1"},
            {"flux-1": {"outputs": {"9": {"images": [{"filename": "flux.png", "subfolder": "", "type": "output"}]}}}},
        ]
        mock_backend_json.return_value = {"images": [base64.b64encode(sample_png).decode("ascii")]}
        mock_bytes.return_value = (200, {"content-type": "image/png"}, sample_png)

        flux_settings = {
            "ai_enabled": "true",
            "ai_allow_local_endpoints": "true",
            "ai_image_provider": "comfyui_flux",
            "ai_image_base_url": "http://localhost:8188",
        }
        png_flux, _ = generate_cover_background("epic castle", flux_settings, seed=11)
        self.assertTrue(png_flux.startswith(b"\x89PNG"))
        submitted_wf = mock_comfy_json.call_args_list[1].kwargs["payload"]["prompt"]
        self.assertEqual(submitted_wf["4"]["inputs"]["ckpt_name"], "flux1-schnell-fp8.safetensors")
        self.assertEqual(submitted_wf["3"]["inputs"]["cfg"], 1.0)
        self.assertEqual(submitted_wf["3"]["inputs"]["scheduler"], "simple")

        forge_settings = {
            "ai_enabled": "true",
            "ai_allow_local_endpoints": "true",
            "ai_image_provider": "forge",
            "ai_image_base_url": "http://localhost:7860",
            "ai_image_model": "flux1-schnell-bnb-nf4.safetensors",
        }
        png_forge, _ = generate_cover_background("epic castle", forge_settings, seed=12)
        self.assertTrue(png_forge.startswith(b"\x89PNG"))
        forge_payload = mock_backend_json.call_args.kwargs["payload"]
        self.assertEqual(forge_payload["cfg_scale"], 1.0)
        self.assertEqual(forge_payload["distilled_cfg_scale"], 3.5)
        self.assertEqual(forge_payload["steps"], 4)

    @mock.patch("core.cover_ai.comfyui.ai_http_bytes")
    @mock.patch("core.cover_ai.comfyui.ai_http_json")
    def test_comfyui_auto_selects_checkpoint_and_handles_empty(self, mock_json, mock_bytes):
        sample_png = _make_sample_png_bytes((256, 384), (70, 80, 90))
        mock_json.side_effect = [
            {
                "CheckpointLoaderSimple": {
                    "input": {"required": {"ckpt_name": [["juggernautXL.safetensors"]]}}
                }
            },
            {"prompt_id": "auto-1"},
            {"auto-1": {"outputs": {"9": {"images": [{"filename": "auto.png", "subfolder": "", "type": "output"}]}}}},
        ]
        mock_bytes.return_value = (200, {"content-type": "image/png"}, sample_png)

        settings = {
            "ai_enabled": "true",
            "ai_allow_local_endpoints": "true",
            "ai_image_provider": "comfyui",
            "ai_image_base_url": "http://localhost:8188",
            "ai_image_model": "",
        }
        png_bytes, _ = generate_cover_background("serene library", settings, seed=5)
        self.assertTrue(png_bytes.startswith(b"\x89PNG"))
        submitted_wf = mock_json.call_args_list[1].kwargs["payload"]["prompt"]
        self.assertEqual(submitted_wf["4"]["inputs"]["ckpt_name"], "juggernautXL.safetensors")

        # Empty checkpoints list must fail cleanly before POST /prompt
        mock_json.reset_mock()
        mock_json.side_effect = [
            {"CheckpointLoaderSimple": {"input": {"required": {"ckpt_name": [[]]}}}},
            [],
        ]
        with self.assertRaises(CoverAiError) as ctx:
            generate_cover_background("serene library", settings, seed=6)
        self.assertIn("no checkpoints installed", str(ctx.exception).lower())

    @mock.patch("core.cover_ai.comfyui.ai_http_json")
    def test_comfyui_http_400_node_errors_parsed_cleanly(self, mock_json):
        from core.ai.http import AiHttpError

        body = (
            '{"error": {"type": "prompt_outputs_failed_validation", '
            '"message": "Prompt outputs failed validation", "details": "", "extra_info": {}}, '
            '"node_errors": {"4": {"errors": [{"type": "value_not_in_list", '
            '"message": "Value not in list", "details": "ckpt_name: \'missing.safetensors\' not in []", '
            '"extra_info": {"input_name": "ckpt_name"}}]}}}'
        )
        mock_json.side_effect = [
            AiHttpError(f"HTTP 400: {body[:240]}", status_code=400, body=body),
            {
                "CheckpointLoaderSimple": {
                    "input": {"required": {"ckpt_name": [["sd_xl_base_1.0.safetensors", "dreamshaper.safetensors"]]}}
                }
            },
        ]
        settings = {
            "ai_enabled": "true",
            "ai_allow_local_endpoints": "true",
            "ai_image_provider": "comfyui",
            "ai_image_base_url": "http://localhost:8188",
            "ai_image_model": "missing.safetensors",
        }
        with self.assertRaises(CoverAiError) as ctx:
            generate_cover_background("stormy sea", settings, seed=7)
        msg = str(ctx.exception)
        self.assertIn("missing.safetensors", msg)
        self.assertIn("sd_xl_base_1.0.safetensors", msg)
        self.assertNotIn("prompt_outputs_failed_validation", msg)

    @mock.patch("core.cover_ai.comfyui.ai_http_json")
    def test_comfyui_history_execution_error_fails_fast(self, mock_json):
        mock_json.side_effect = [
            {"prompt_id": "err-1"},
            {
                "err-1": {
                    "status": {
                        "status_str": "error",
                        "messages": [
                            [
                                "execution_error",
                                {"node_type": "VAEDecode", "exception_message": "Out of memory"},
                            ]
                        ],
                    },
                    "outputs": {},
                }
            },
        ]
        settings = {
            "ai_enabled": "true",
            "ai_allow_local_endpoints": "true",
            "ai_image_provider": "comfyui",
            "ai_image_base_url": "http://localhost:8188",
            "ai_image_model": "sd_xl_base.safetensors",
        }
        with self.assertRaises(CoverAiError) as ctx:
            generate_cover_background("dark tower", settings, seed=8)
        self.assertIn("VAEDecode: Out of memory", str(ctx.exception))
        self.assertEqual(mock_json.call_count, 2)

    @mock.patch("core.cover_ai.backends.ai_http_json")
    def test_image_timeout_resolution_and_provider_propagation(self, mock_json):
        from core.cover_ai import (
            DEFAULT_IMAGE_TIMEOUT_SEC,
            UNLIMITED_HTTP_IMAGE_TIMEOUT_SEC,
            resolve_image_timeout_sec,
        )

        self.assertEqual(resolve_image_timeout_sec(None), (DEFAULT_IMAGE_TIMEOUT_SEC, False))
        self.assertEqual(resolve_image_timeout_sec({}), (600.0, False))
        self.assertEqual(resolve_image_timeout_sec({"ai_image_timeout_sec": "900"}), (900.0, False))
        self.assertEqual(resolve_image_timeout_sec({"ai_image_timeout_sec": "5"}), (15.0, False))
        self.assertEqual(resolve_image_timeout_sec({"ai_image_timeout_sec": "0"}), (0.0, True))
        self.assertEqual(resolve_image_timeout_sec({"ai_image_timeout_sec": "-10"}), (0.0, True))
        self.assertEqual(resolve_image_timeout_sec({"ai_image_timeout_sec": "invalid"}), (600.0, False))

        sample_png = _make_sample_png_bytes((256, 384), (40, 50, 60))
        mock_json.return_value = {"images": [base64.b64encode(sample_png).decode("ascii")]}
        base_settings = {
            "ai_enabled": "true",
            "ai_allow_local_endpoints": "true",
            "ai_image_provider": "a1111",
            "ai_image_base_url": "http://localhost:7860",
            "ai_llm_timeout_sec": "60",
        }
        # Default 600s, independent of LLM timeout
        generate_cover_background("autumn park", base_settings, seed=9)
        self.assertEqual(mock_json.call_args.kwargs["timeout"], 600.0)

        # Custom user timeout
        generate_cover_background("autumn park", {**base_settings, "ai_image_timeout_sec": "180"}, seed=10)
        self.assertEqual(mock_json.call_args.kwargs["timeout"], 180.0)

        # Unlimited (0) uses extended socket timeout for HTTP-only providers
        generate_cover_background("autumn park", {**base_settings, "ai_image_timeout_sec": "0"}, seed=11)
        self.assertEqual(mock_json.call_args.kwargs["timeout"], UNLIMITED_HTTP_IMAGE_TIMEOUT_SEC)

    @mock.patch("core.cover_ai.comfyui._ComfyUiWsClient.connect")
    @mock.patch("core.cover_ai.comfyui.ai_http_bytes")
    @mock.patch("core.cover_ai.comfyui.ai_http_json")
    def test_comfyui_ws_progress_events_and_idle_timeout_extension(
        self, mock_json, mock_bytes, mock_ws_connect
    ):
        sample_png = _make_sample_png_bytes((256, 384), (80, 100, 140))

        class _FakeWs:
            def __init__(self, events):
                self._events = list(events)
                self.closed = False

            def recv_event(self, timeout=0.5):
                if self._events:
                    return self._events.pop(0)
                return None

            def close(self):
                self.closed = True

        events = [
            {"type": "executing", "data": {"node": "4", "prompt_id": "ws-1"}},
            {"type": "executing", "data": {"node": "3", "prompt_id": "ws-1"}},
            {"type": "progress", "data": {"value": 1, "max": 4, "prompt_id": "ws-1"}},
            {"type": "progress", "data": {"value": 4, "max": 4, "prompt_id": "ws-1"}},
            {"type": "executing", "data": {"node": "8", "prompt_id": "ws-1"}},
            {"type": "executing", "data": {"node": "9", "prompt_id": "ws-1"}},
            {"type": "executing", "data": {"node": None, "prompt_id": "ws-1"}},
        ]
        fake_ws = _FakeWs(events)
        mock_ws_connect.return_value = fake_ws

        mock_json.side_effect = [
            {"prompt_id": "ws-1"},
            {},  # initial history poll before finish
            {
                "ws-1": {
                    "outputs": {
                        "9": {"images": [{"filename": "ws_out.png", "subfolder": "", "type": "output"}]}
                    }
                }
            },
        ]
        mock_bytes.return_value = (200, {"content-type": "image/png"}, sample_png)

        progress_log: list[tuple[str, int, int]] = []
        settings = {
            "ai_enabled": "true",
            "ai_allow_local_endpoints": "true",
            "ai_image_provider": "comfyui",
            "ai_image_base_url": "http://localhost:8188",
            "ai_image_model": "sd_xl_base.safetensors",
            "ai_image_timeout_sec": "0",
        }
        png_bytes, _ = generate_cover_background(
            "moonlit harbor",
            settings,
            seed=21,
            on_progress=lambda st, cur, tot: progress_log.append((st, cur, tot)),
        )
        self.assertTrue(png_bytes.startswith(b"\x89PNG"))
        self.assertTrue(fake_ws.closed)
        self.assertIn(("queued", 0, 0), progress_log)
        self.assertIn(("loading_model", 0, 0), progress_log)
        self.assertIn(("sampling", 1, 4), progress_log)
        self.assertIn(("sampling", 4, 4), progress_log)
        self.assertIn(("decoding", 0, 0), progress_log)
        self.assertIn(("saving", 0, 0), progress_log)

    @mock.patch("core.cover_ai.comfyui._ComfyUiWsClient.connect")
    @mock.patch("core.cover_ai.comfyui.ai_http_bytes")
    @mock.patch("core.cover_ai.comfyui.ai_http_json")
    def test_comfyui_unlimited_idle_timeout_extends_on_progress_and_stalls_without(
        self, mock_json, mock_bytes, mock_ws_connect
    ):
        from core.cover_ai import _generate_comfyui

        sample_png = _make_sample_png_bytes((256, 384), (30, 90, 60))

        # Case 1: total elapsed time (30s) > idle_timeout (15s), but progress keeps resetting idle timer -> succeeds
        class _ProgressWs:
            def __init__(self):
                self.closed = False
                self._step = 0

            def recv_event(self, timeout=0.5):
                self._step += 1
                if self._step == 1:
                    return {"type": "progress", "data": {"value": 1, "max": 2, "prompt_id": "idle-ok"}}
                if self._step == 2:
                    return {"type": "progress", "data": {"value": 2, "max": 2, "prompt_id": "idle-ok"}}
                return {"type": "executing", "data": {"node": None, "prompt_id": "idle-ok"}}

            def close(self):
                self.closed = True

        mock_ws_connect.return_value = _ProgressWs()
        mock_json.side_effect = [
            {"prompt_id": "idle-ok"},
            {},
            {},
            {"idle-ok": {"outputs": {"9": {"images": [{"filename": "ok.png", "subfolder": "", "type": "output"}]}}}},
        ]
        mock_bytes.return_value = (200, {"content-type": "image/png"}, sample_png)

        # Fake monotonic clock advancing by 10s per step (total 30s > idle 15s, but max gap < 15s)
        clock = iter([0.0, 10.0, 10.0, 10.0, 20.0, 20.0, 20.0, 30.0, 30.0, 30.0])
        with mock.patch("core.cover_ai.comfyui.time.monotonic", side_effect=lambda: next(clock, 30.0)):
            raw = _generate_comfyui(
                "http://localhost:8188",
                "forest",
                model="sd.safetensors",
                seed=1,
                width=512,
                height=768,
                timeout=0.0,
                unlimited=True,
                idle_timeout=15.0,
                allow_local=True,
                cancel_event=None,
            )
        self.assertEqual(raw, sample_png)

        # Case 2: no progress events for >= idle_timeout -> raises stalled error
        class _SilentWs:
            closed = False

            def recv_event(self, timeout=0.5):
                return None

            def close(self):
                self.closed = True

        mock_ws_connect.return_value = _SilentWs()
        mock_json.reset_mock()
        mock_json.side_effect = [{"prompt_id": "idle-fail"}, {}]
        stall_clock = iter([0.0, 20.0, 20.0, 20.0])
        with (
            mock.patch("core.cover_ai.comfyui.time.monotonic", side_effect=lambda: next(stall_clock, 20.0)),
            self.assertRaises(CoverAiError) as ctx,
        ):
            _generate_comfyui(
                "http://localhost:8188",
                "forest",
                model="sd.safetensors",
                seed=1,
                width=512,
                height=768,
                timeout=0.0,
                unlimited=True,
                idle_timeout=15.0,
                allow_local=True,
                cancel_event=None,
            )
        self.assertIn("stalled with no progress", str(ctx.exception).lower())

    @mock.patch("core.cover_ai.comfyui._interrupt_comfyui")
    @mock.patch("core.cover_ai.comfyui._ComfyUiWsClient.connect", return_value=None)
    @mock.patch("core.cover_ai.comfyui.ai_http_json")
    def test_comfyui_cancel_sends_interrupt(self, mock_json, _mock_ws, mock_interrupt):
        import threading

        from core.ai.http import AiCancelledError

        cancel_ev = threading.Event()

        def _submit_then_cancel(*args, **kwargs):
            cancel_ev.set()
            return {"prompt_id": "cancel-1"}

        mock_json.side_effect = _submit_then_cancel
        settings = {
            "ai_enabled": "true",
            "ai_allow_local_endpoints": "true",
            "ai_image_provider": "comfyui",
            "ai_image_base_url": "http://localhost:8188",
            "ai_image_model": "sd.safetensors",
        }
        with self.assertRaises(AiCancelledError):
            generate_cover_background("castle", settings, seed=3, cancel_event=cancel_ev)
        mock_interrupt.assert_called_once_with(
            "http://localhost:8188", prompt_id="cancel-1", allow_local=True
        )

    @mock.patch("core.cover_ai.comfyui._interrupt_comfyui")
    @mock.patch("core.cover_ai.comfyui._ComfyUiWsClient.connect")
    @mock.patch("core.cover_ai.comfyui.ai_http_json")
    def test_comfyui_cancel_during_history_poll_still_interrupts(
        self, mock_json, mock_ws_connect, mock_interrupt
    ):
        import threading

        from core.ai.http import AiCancelledError

        class _SilentWs:
            closed = False

            def recv_event(self, timeout=0.25):
                return None

            def close(self):
                self.closed = True

        mock_ws_connect.return_value = _SilentWs()
        cancel_ev = threading.Event()

        def _fake_http_json(url, *args, **kwargs):
            if url.endswith("/prompt"):
                return {"prompt_id": "cancel-hist-2"}
            cancel_ev.set()
            raise AiCancelledError("AI request cancelled")

        mock_json.side_effect = _fake_http_json
        settings = {
            "ai_enabled": "true",
            "ai_allow_local_endpoints": "true",
            "ai_image_provider": "comfyui",
            "ai_image_base_url": "http://localhost:8188",
            "ai_image_model": "sd.safetensors",
        }
        with self.assertRaises(AiCancelledError):
            generate_cover_background("tower", settings, seed=4, cancel_event=cancel_ev)
        mock_interrupt.assert_called_once_with(
            "http://localhost:8188", prompt_id="cancel-hist-2", allow_local=True
        )

    @mock.patch("core.cover_ai.comfyui.ai_http_bytes")
    @mock.patch("core.cover_ai.comfyui.ai_http_json")
    def test_interrupt_comfyui_deletes_queue_and_interrupts_with_fallback(
        self, mock_json, mock_bytes
    ):
        from core.ai.http import AiHttpError
        from core.cover_ai import _interrupt_comfyui

        # Happy path: POST /queue {"delete": [pid]} + POST /interrupt {"prompt_id": pid}
        mock_json.return_value = {}
        _interrupt_comfyui("http://localhost:8188", prompt_id="job-42", allow_local=True)
        self.assertEqual(mock_json.call_count, 2)
        self.assertEqual(mock_json.call_args_list[0].args[0], "http://localhost:8188/queue")
        self.assertEqual(mock_json.call_args_list[0].kwargs["payload"], {"delete": ["job-42"]})
        self.assertEqual(mock_json.call_args_list[1].args[0], "http://localhost:8188/interrupt")
        self.assertEqual(mock_json.call_args_list[1].kwargs["payload"], {"prompt_id": "job-42"})
        mock_bytes.assert_not_called()

        # Fallback path: HTTP 400 on JSON /interrupt -> falls back to empty POST /interrupt
        mock_json.reset_mock()
        mock_bytes.reset_mock()
        mock_json.side_effect = [
            {},
            AiHttpError("HTTP 400", status_code=400, body="bad request"),
        ]
        mock_bytes.return_value = (200, {}, b"")
        _interrupt_comfyui("http://localhost:8188", prompt_id="job-43", allow_local=True)
        mock_bytes.assert_called_once_with(
            "http://localhost:8188/interrupt",
            method="POST",
            data=b"",
            timeout=5.0,
            allow_local=True,
        )

    @mock.patch("core.ai.client.ai_http_json")
    def test_fetch_image_models_comfyui_and_a1111(self, mock_json):
        from core.ai import fetch_image_models

        mock_json.return_value = {
            "CheckpointLoaderSimple": {
                "input": {"required": {"ckpt_name": [["a.safetensors", "b.safetensors"]]}}
            }
        }
        models, note = fetch_image_models(
            {"ai_image_provider": "comfyui", "ai_image_base_url": "http://localhost:8188"}
        )
        self.assertEqual(models, ["a.safetensors", "b.safetensors"])
        self.assertIn("2 checkpoint(s)", note)

        mock_json.return_value = [{"title": "juggernaut.safetensors [1234]", "model_name": "juggernaut"}]
        models_a1111, _ = fetch_image_models(
            {"ai_image_provider": "a1111", "ai_image_base_url": "http://localhost:7860"}
        )
        self.assertEqual(models_a1111, ["juggernaut.safetensors [1234]"])


class TestEInkContrastGuardAndStudioIntegration(unittest.TestCase):
    def test_wcag_luminance_and_contrast_basics(self):
        self.assertAlmostEqual(relative_luminance((0, 0, 0)), 0.0, places=4)
        self.assertAlmostEqual(relative_luminance((255, 255, 255)), 1.0, places=4)
        self.assertAlmostEqual(contrast_ratio((0, 0, 0), (255, 255, 255)), 21.0, places=2)

    def test_contrast_guard_protects_text_over_bright_white_bg_with_dark_palette(self):
        # Worst case: pure white image under dark emerald palette (light fg text)
        white_art = Image.new("RGB", (600, 900), color=(255, 255, 255))
        pal = PALETTES["emerald"]
        canvas, guarded_pal = compose_ai_background_canvas(
            white_art,
            pal,
            canvas_size=(600, 900),
            scrim_strength=0.20,  # deliberately too weak initially
            series_tint=0.0,
            auto_contrast=True,
            scrim_mode="full",
            min_contrast=7.0,
        )
        fg_rgb = tuple(int(guarded_pal.fg.lstrip("#")[i : i + 2], 16) for i in (0, 2, 4))
        ratio = _worst_zone_contrast(canvas, fg_rgb, is_dark_scrim=True, mode="full")
        self.assertGreaterEqual(ratio, 7.0)

    def test_contrast_guard_protects_text_over_black_bg_with_paper_palette(self):
        # Worst case: pure black image under light eink_paper palette (dark fg text)
        black_art = Image.new("RGB", (600, 900), color=(0, 0, 0))
        pal = PALETTES["eink_paper"]
        canvas, guarded_pal = compose_ai_background_canvas(
            black_art,
            pal,
            canvas_size=(600, 900),
            scrim_strength=0.20,
            series_tint=0.0,
            auto_contrast=True,
            scrim_mode="poster",
            min_contrast=7.0,
        )
        fg_rgb = tuple(int(guarded_pal.fg.lstrip("#")[i : i + 2], 16) for i in (0, 2, 4))
        ratio = _worst_zone_contrast(canvas, fg_rgb, is_dark_scrim=False, mode="poster")
        self.assertGreaterEqual(ratio, 7.0)

    def test_cover_spec_backward_compatibility_and_ai_fields(self):
        legacy_dict = {
            "template_id": "classic_serif",
            "palette_id": "emerald",
            "title_font": "PT Astra Serif",
        }
        spec_legacy = CoverSpec.from_dict(legacy_dict)
        self.assertEqual(spec_legacy.ai_bg_cache_key, "")
        self.assertEqual(spec_legacy.ai_style, "auto")
        self.assertAlmostEqual(spec_legacy.ai_scrim_strength, 0.55)
        self.assertAlmostEqual(spec_legacy.ai_series_tint, 0.15)

        spec_ai = CoverSpec(
            template_id="illustrated_poster",
            ai_bg_cache_key="abc123",
            ai_prompt="misty forest",
            ai_style="engraving",
            ai_scrim_strength=0.75,
            ai_series_tint=0.15,
        )
        restored = CoverSpec.from_dict(spec_ai.to_dict())
        self.assertEqual(restored, spec_ai)

    def test_cover_metadata_extracts_annotation(self):
        book = {
            "meta": {
                "title": "Солярис",
                "first": "Станислав",
                "last": "Лем",
                "annotation": "Океан-мыслитель на далёкой планете.",
            }
        }
        meta = CoverMetadata.from_book_data(book, lang="ru")
        self.assertEqual(meta.annotation, "Океан-мыслитель на далёкой планете.")

    def test_render_all_templates_with_ai_background_and_eink_preview(self):
        self.assertIn("illustrated_poster", TEMPLATES)
        self.assertGreaterEqual(len(AI_STYLES), 5)

        bg = Image.new("RGB", (512, 768), color=(190, 140, 80))
        meta = CoverMetadata(
            title="Пикник на обочине",
            author="А. и Б. Стругацкие",
            series="Мир Полудня",
            series_number="1",
            genre="Фантастика",
            annotation="Загадочная Зона посещения.",
        )
        for tpl_id in TEMPLATES:
            spec = CoverSpec(
                template_id=tpl_id,
                palette_id="emerald",
                output_size=(300, 450),
                ai_scrim_strength=0.55,
            )
            img = render_cover_image(meta, spec, ai_bg_image=bg)
            self.assertEqual(img.size, (300, 450))
            self.assertEqual(img.mode, "RGB")

        # Preview pair with E Ink Carta simulation over AI background
        spec_poster = CoverSpec(template_id="illustrated_poster", output_size=(300, 450))
        raw_bytes, sim_bytes = render_cover_preview_pair(
            meta, spec_poster, preview_eink_mode="eink_bw", ai_bg_image=bg
        )
        self.assertGreater(len(raw_bytes), 500)
        self.assertGreater(len(sim_bytes), 500)
        self.assertNotEqual(raw_bytes, sim_bytes)

        # Thumbnail for illustrated_poster renders cleanly without AI bg
        thumb = render_template_thumbnail("illustrated_poster", size=(108, 162))
        self.assertEqual(thumb.size, (108, 162))

    def test_render_cover_bytes_loads_ai_bg_from_cache_path(self):
        sample_png = _make_sample_png_bytes((256, 384), (200, 40, 40))
        meta = CoverMetadata(title="Красная звезда", author="А. Богданов")
        with tempfile.TemporaryDirectory() as tmp:
            cache_path = Path(tmp) / "ai_cache.sqlite"
            from core.ai.cache import AiCache

            with AiCache(cache_path) as cache:
                cache.set("k_test_bg", "cover_bg", sample_png, content_type="image/png")

            spec_plain = CoverSpec(template_id="illustrated_poster", output_size=(300, 450))
            spec_ai = CoverSpec(
                template_id="illustrated_poster",
                output_size=(300, 450),
                ai_bg_cache_key="k_test_bg",
            )
            plain_bytes = render_cover_bytes(meta, spec_plain)
            ai_bytes = render_cover_bytes(meta, spec_ai, ai_cache_path=cache_path)
            self.assertNotEqual(plain_bytes, ai_bytes)


class TestCoverAiUiWidgets(unittest.TestCase):
    def test_cover_studio_progress_bar_and_timeout_field_width(self):
        import os

        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PyQt6.QtWidgets import QApplication, QLabel, QLineEdit, QProgressBar

        from ui.dialogs.cover_studio_ai import CoverStudioAiMixin

        app = QApplication.instance() or QApplication([])
        self.assertIsNotNone(app)

        # Verify QLineEdit width 96 fits the maximum allowed timeout "86400" + horizontal padding (24px)
        edit = QLineEdit("86400")
        edit.setFixedWidth(96)
        text_w = edit.fontMetrics().horizontalAdvance("86400")
        self.assertGreaterEqual(edit.width(), text_w + 24)
        edit.deleteLater()

        class _DummyStudio(CoverStudioAiMixin):
            def __init__(self):
                self._closing = False
                self._ai_gen_worker = object()
                self._ai_bg_image = None
                self._lang = "en"
                self._app_settings = {
                    "ai_enabled": "true",
                    "ai_allow_local_endpoints": "true",
                    "ai_image_provider": "comfyui",
                    "ai_image_base_url": "http://localhost:8188",
                }
                self.ai_progress_bar = QProgressBar()
                self.ai_progress_bar.setRange(0, 0)
                self.ai_progress_bar.hide()
                self.lbl_ai_status = QLabel()

            def _tr(self, key: str, default: str = "", **kwargs) -> str:
                text = default or key
                return text.format(**kwargs) if kwargs else text

        dummy = _DummyStudio()
        dummy._on_ai_progress("loading_model", 0, 0)
        self.assertFalse(dummy.ai_progress_bar.isHidden())
        self.assertEqual(dummy.ai_progress_bar.maximum(), 0)

        dummy._on_ai_progress("sampling", 5, 20)
        self.assertEqual(dummy.ai_progress_bar.maximum(), 20)
        self.assertEqual(dummy.ai_progress_bar.value(), 5)
        self.assertIn("5/20", dummy.lbl_ai_status.text())
        self.assertIn("25%", dummy.lbl_ai_status.text())

        dummy._on_ai_progress("decoding", 0, 0)
        self.assertEqual(dummy.ai_progress_bar.maximum(), 0)
        dummy.ai_progress_bar.deleteLater()
        dummy.lbl_ai_status.deleteLater()


if __name__ == "__main__":
    unittest.main()
