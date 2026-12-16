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

    @mock.patch("core.cover_ai.chat_completion", return_value="Misty twilight mountain citadel under silver moon")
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

    @mock.patch("core.cover_ai.chat_completion", side_effect=RuntimeError("LLM offline"))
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

    @mock.patch("core.cover_ai.ai_http_json")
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

    @mock.patch("core.cover_ai.ai_http_bytes")
    @mock.patch("core.cover_ai.ai_http_json")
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

    @mock.patch("core.cover_ai.ai_http_json")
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

    @mock.patch("core.cover_ai.ai_http_bytes")
    @mock.patch("core.cover_ai.ai_http_json")
    def test_comfyui_flux_and_forge_providers(self, mock_json, mock_bytes):
        sample_png = _make_sample_png_bytes((256, 384), (60, 90, 120))
        mock_json.side_effect = [
            {
                "CheckpointLoaderSimple": {
                    "input": {"required": {"ckpt_name": [["sd_xl_base.safetensors", "flux1-schnell-fp8.safetensors"]]}}
                }
            },
            {"prompt_id": "flux-1"},
            {"flux-1": {"outputs": {"9": {"images": [{"filename": "flux.png", "subfolder": "", "type": "output"}]}}}},
            {"images": [base64.b64encode(sample_png).decode("ascii")]},
        ]
        mock_bytes.return_value = (200, {"content-type": "image/png"}, sample_png)

        flux_settings = {
            "ai_enabled": "true",
            "ai_allow_local_endpoints": "true",
            "ai_image_provider": "comfyui_flux",
            "ai_image_base_url": "http://localhost:8188",
        }
        png_flux, _ = generate_cover_background("epic castle", flux_settings, seed=11)
        self.assertTrue(png_flux.startswith(b"\x89PNG"))
        submitted_wf = mock_json.call_args_list[1].kwargs["payload"]["prompt"]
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
        forge_payload = mock_json.call_args_list[3].kwargs["payload"]
        self.assertEqual(forge_payload["cfg_scale"], 1.0)
        self.assertEqual(forge_payload["distilled_cfg_scale"], 3.5)
        self.assertEqual(forge_payload["steps"], 4)

    @mock.patch("core.cover_ai.ai_http_bytes")
    @mock.patch("core.cover_ai.ai_http_json")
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

    @mock.patch("core.cover_ai.ai_http_json")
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

    @mock.patch("core.cover_ai.ai_http_json")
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

    @mock.patch("core.cover_ai.ai_http_json")
    def test_local_image_provider_uses_extended_timeout_floor(self, mock_json):
        from core.cover_ai import LOCAL_IMAGE_MIN_TIMEOUT_SEC

        sample_png = _make_sample_png_bytes((256, 384), (40, 50, 60))
        mock_json.return_value = {"images": [base64.b64encode(sample_png).decode("ascii")]}
        settings = {
            "ai_enabled": "true",
            "ai_allow_local_endpoints": "true",
            "ai_image_provider": "a1111",
            "ai_image_base_url": "http://localhost:7860",
            "ai_llm_timeout_sec": "60",
        }
        generate_cover_background("autumn park", settings, seed=9)
        self.assertGreaterEqual(mock_json.call_args.kwargs["timeout"], LOCAL_IMAGE_MIN_TIMEOUT_SEC)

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


if __name__ == "__main__":
    unittest.main()
