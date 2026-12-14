"""Регрессионные тесты лимита размера, LRU-вытеснения и incremental_vacuum в AiCache (F-21)."""

from __future__ import annotations

import os
import sqlite3
import tempfile
import unittest
from unittest import mock

from core.ai.cache import AiCache


class TestAiCacheLimits(unittest.TestCase):
    def test_lru_eviction_by_max_bytes_keeps_recently_accessed(self):
        with tempfile.TemporaryDirectory() as tmp:
            db_path = os.path.join(tmp, "ai_cache.sqlite")
            with AiCache(db_path, max_bytes=250) as cache:
                with mock.patch("core.ai.cache.time.time", return_value=100):
                    cache.set("k1", "cover_bg", b"a" * 100)
                with mock.patch("core.ai.cache.time.time", return_value=200):
                    cache.set("k2", "cover_bg", b"b" * 100)
                # Читаем k1, чтобы обновить last_accessed — теперь k2 станет самым старым
                with mock.patch("core.ai.cache.time.time", return_value=300):
                    self.assertIsNotNone(cache.get("k1"))
                # Добавляем k3 (100 байт): суммарно 300 > 250 -> должен вытесниться k2, а не k1
                with mock.patch("core.ai.cache.time.time", return_value=400):
                    cache.set("k3", "cover_bg", b"c" * 100)

                self.assertIsNotNone(cache.get("k1"))
                self.assertIsNone(cache.get("k2"))
                self.assertIsNotNone(cache.get("k3"))
                self.assertLessEqual(cache.stats()["total_bytes"], 250)

    def test_incremental_vacuum_reclaims_freelist_pages(self):
        with tempfile.TemporaryDirectory() as tmp:
            db_path = os.path.join(tmp, "ai_cache_vac.sqlite")
            with AiCache(db_path, max_bytes=10 * 1024 * 1024) as cache:
                for i in range(10):
                    cache.set(f"big_{i}", "cover_bg", os.urandom(64 * 1024))
                removed = cache.clear(kind="cover_bg")
                self.assertEqual(removed, 10)

            conn = sqlite3.connect(db_path)
            try:
                auto_vac = conn.execute("PRAGMA auto_vacuum").fetchone()[0]
                freelist = conn.execute("PRAGMA freelist_count").fetchone()[0]
            finally:
                conn.close()
            self.assertEqual(auto_vac, 2)  # 2 == INCREMENTAL
            self.assertLessEqual(freelist, 4)


if __name__ == "__main__":
    unittest.main()
