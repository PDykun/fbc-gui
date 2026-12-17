"""Регрессионные тесты безопасности генерации AI-обложек (F-15, F-21)."""

from __future__ import annotations

import io
import unittest
from unittest import mock

from PIL import Image

from core.cover_ai import (
    DEFAULT_COVER_AI_TTL_SEC,
    MAX_AI_IMAGE_PIXELS,
    CoverAiError,
    _validate_and_normalize_png,
)


def _make_png_bytes(width: int, height: int) -> bytes:
    buf = io.BytesIO()
    img = Image.new("RGB", (width, height), color=(12, 34, 56))
    img.save(buf, format="PNG")
    return buf.getvalue()


class TestCoverAiSecurity(unittest.TestCase):
    def test_rejects_oversized_image_without_mutating_global_max_image_pixels(self):
        raw_png = _make_png_bytes(100, 100)  # 10 000 px
        sentinel = 123_456_789
        prev = Image.MAX_IMAGE_PIXELS
        Image.MAX_IMAGE_PIXELS = sentinel
        try:
            with mock.patch("core.cover_ai.backends.MAX_AI_IMAGE_PIXELS", 5000):
                with self.assertRaises(CoverAiError):
                    _validate_and_normalize_png(raw_png)
            self.assertEqual(Image.MAX_IMAGE_PIXELS, sentinel)

            # Нормальное изображение проходит и тоже не меняет глобальный лимит
            normalized = _validate_and_normalize_png(raw_png)
            self.assertTrue(normalized.startswith(b"\x89PNG\r\n\x1a\n"))
            self.assertEqual(Image.MAX_IMAGE_PIXELS, sentinel)
        finally:
            Image.MAX_IMAGE_PIXELS = prev

    def test_cover_ai_has_finite_default_ttl(self):
        self.assertGreater(DEFAULT_COVER_AI_TTL_SEC, 0)
        self.assertEqual(DEFAULT_COVER_AI_TTL_SEC, 30 * 24 * 3600)
        self.assertGreater(MAX_AI_IMAGE_PIXELS, 0)


if __name__ == "__main__":
    unittest.main()
