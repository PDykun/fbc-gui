"""Unit-тесты для общих хелперов core.sqlite_utils и core.ai.http.allow_local_endpoints."""

from __future__ import annotations

import sqlite3
import unittest

from core.ai.capabilities import _allow_local as cap_allow_local
from core.ai.client import LOCAL_LLM_PROVIDERS, _allow_local_for_provider
from core.ai.http import allow_local_endpoints
from core.ai.tts import _allow_local as tts_allow_local
from core.sqlite_utils import (
    build_fts_match_expr,
    escape_like_pattern,
    has_fts5_support,
    has_like_wildcards,
)


class TestSqliteUtils(unittest.TestCase):
    def test_escape_like_pattern(self):
        self.assertEqual(escape_like_pattern(None), "")
        self.assertEqual(escape_like_pattern("plain"), "plain")
        self.assertEqual(escape_like_pattern(r"100%_a\b"), r"100\%\_a\\b")

    def test_has_like_wildcards(self):
        self.assertFalse(has_like_wildcards(""))
        self.assertFalse(has_like_wildcards("Толстой"))
        self.assertTrue(has_like_wildcards("100%"))
        self.assertTrue(has_like_wildcards("book_1"))
        self.assertTrue(has_like_wildcards(r"a\b"))

    def test_build_fts_match_expr(self):
        self.assertEqual(build_fts_match_expr(""), "")
        self.assertEqual(build_fts_match_expr("   ---   "), "")
        self.assertEqual(build_fts_match_expr("Война и мир"), '"Война"* AND "и"* AND "мир"*')
        self.assertEqual(
            build_fts_match_expr("Толстой Лев", field="author"),
            'author:"Толстой"* AND author:"Лев"*',
        )
        # Неизвестное поле безопасно игнорируется (без префикса)
        self.assertEqual(build_fts_match_expr("test", field="unknown_col"), '"test"*')

    def test_has_fts5_support_probe_sanitization(self):
        conn = sqlite3.connect(":memory:")
        try:
            res_default = has_fts5_support(conn)
            res_custom = has_fts5_support(conn, probe_table="_custom_fts5_probe")
            res_unsafe = has_fts5_support(conn, probe_table="bad; DROP TABLE x")
            self.assertIsInstance(res_default, bool)
            self.assertEqual(res_default, res_custom)
            self.assertEqual(res_default, res_unsafe)
        finally:
            conn.close()


class TestAllowLocalEndpoints(unittest.TestCase):
    def test_allow_local_endpoints_truthy_and_falsy(self):
        self.assertTrue(allow_local_endpoints(None))
        self.assertTrue(allow_local_endpoints({}))
        self.assertTrue(allow_local_endpoints({"ai_allow_local_endpoints": None}))
        self.assertTrue(allow_local_endpoints({"ai_allow_local_endpoints": True}))
        self.assertTrue(allow_local_endpoints({"ai_allow_local_endpoints": "true"}))
        self.assertTrue(allow_local_endpoints({"ai_allow_local_endpoints": "TRUE"}))
        self.assertTrue(allow_local_endpoints({"ai_allow_local_endpoints": "1"}))
        self.assertTrue(allow_local_endpoints({"ai_allow_local_endpoints": "yes"}))

        self.assertFalse(allow_local_endpoints({"ai_allow_local_endpoints": False}))
        self.assertFalse(allow_local_endpoints({"ai_allow_local_endpoints": "false"}))
        self.assertFalse(allow_local_endpoints({"ai_allow_local_endpoints": "False"}))
        self.assertFalse(allow_local_endpoints({"ai_allow_local_endpoints": "0"}))
        self.assertFalse(allow_local_endpoints({"ai_allow_local_endpoints": "no"}))
        self.assertFalse(allow_local_endpoints({"ai_allow_local_endpoints": "off"}))

    def test_consistency_across_ai_modules(self):
        # Регрессионная проверка: раньше tts._allow_local отвергал "1", "yes", True
        for val, expected in (
            (True, True),
            (False, False),
            ("true", True),
            ("1", True),
            ("yes", True),
            ("false", False),
            ("0", False),
        ):
            cfg = {"ai_allow_local_endpoints": val}
            self.assertEqual(cap_allow_local(cfg), expected, f"capabilities mismatch for {val!r}")
            self.assertEqual(tts_allow_local(cfg), expected, f"tts mismatch for {val!r}")
            self.assertEqual(
                _allow_local_for_provider("ollama", LOCAL_LLM_PROVIDERS, cfg),
                expected,
                f"client mismatch for {val!r}",
            )


if __name__ == "__main__":
    unittest.main()
