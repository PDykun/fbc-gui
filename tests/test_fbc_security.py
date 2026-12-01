"""Регрессионные тесты безопасности проверки бинарника fbc (F-05) и fail-closed закрепления хостов (F-07)."""

import os
import tempfile
import unittest
import urllib.parse
import urllib.request
from unittest import mock

from core import fbc_manager, updater


def _u(scheme: str, host: str, path: str) -> str:
    return urllib.parse.urlunsplit((scheme, host, path, "", ""))


def _write_fake_script(path: str, line: str) -> str:
    content = f"#!/bin/sh\necho '{line}'\n" if os.name != "nt" else f"@echo off\r\necho {line}\r\n"
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(content)
    if os.name != "nt":
        os.chmod(path, 0o755)
    return path


class TestFbcAndHostPinningSecurity(unittest.TestCase):
    def test_inspect_fbc_binary_refuses_to_execute_unknown_hash(self):
        """Неподтверждённый бинарник с неизвестным SHA-256 НЕ запускается через subprocess.run."""
        with tempfile.TemporaryDirectory() as td:
            fake_bin = os.path.join(td, fbc_manager.get_fbc_binary_name())
            _write_fake_script(fake_bin, "fbc version 2.1.1 (go1.27.4) : deadbeef")
            with mock.patch.object(fbc_manager.subprocess, "run") as mock_run:
                info = fbc_manager.inspect_fbc_binary(fake_bin, user_data_dir=td)
            self.assertFalse(info["is_fb2cng"])
            self.assertFalse(info["hash_trusted"])
            self.assertEqual(info["error"], "unverified_binary_hash")
            mock_run.assert_not_called()

            with mock.patch.object(fbc_manager.subprocess, "run") as mock_run:
                resolved = fbc_manager.resolve_local_fbc(user_data_dir=td, include_system_path=False)
            self.assertIsNone(resolved)
            mock_run.assert_not_called()

    def test_offline_without_cached_hash_is_rejected_by_default(self):
        """В оффлайн-режиме без кэшированного хеша verify_binary_against_github и ensure_fbc_available отклоняют бинарник."""
        info = {
            "is_fb2cng": True,
            "compatible": True,
            "version": "2.9.9",
            "md5": "a" * 32,
            "sha256": "b" * 64,
        }
        res_local = fbc_manager.verify_binary_against_github(info, check_github=False)
        self.assertFalse(res_local["verified"])
        self.assertTrue(res_local["unverified"])
        self.assertEqual(res_local["source"], "local_version_only")

        with tempfile.TemporaryDirectory() as td:
            fake_bin = os.path.join(td, fbc_manager.get_fbc_binary_name())
            _write_fake_script(fake_bin, "fbc version 2.9.9 (go1.27.4) : deadbeef")
            with mock.patch.object(fbc_manager, "fetch_github_release", side_effect=OSError("offline")):
                ens = fbc_manager.ensure_fbc_available(
                    td,
                    allow_download=False,
                    check_github=True,
                    include_system_path=False,
                )
            self.assertFalse(ens["ok"])
            self.assertEqual(ens["reason"], "unverified_binary_hash")

    def test_fbc_http_and_download_fail_closed_for_untrusted_hosts(self):
        """URL вне DEFAULT_ALLOWED_UPDATE_HOSTS блокируются по умолчанию в _http_get_bytes и download_and_install_fbc."""
        bad_url = _u("https", "other.example", "/payload.bin")
        with self.assertRaises(ValueError) as ctx:
            fbc_manager._http_get_bytes(bad_url)
        self.assertIn("Untrusted", str(ctx.exception))

        release_untrusted_dl = {
            "tag_name": "v2.2.0",
            "assets": [
                {
                    "name": "fbc-darwin-arm64.zip",
                    "size": 10,
                    "digest": "sha256:" + ("a" * 64),
                    "browser_download_url": _u("https", "other.example", "/fbc-darwin-arm64.zip"),
                }
            ],
        }
        with tempfile.TemporaryDirectory() as td:
            with (
                mock.patch.object(fbc_manager, "normalize_platform_arch", return_value=("darwin", "arm64")),
                mock.patch.object(fbc_manager, "fetch_github_release", return_value=release_untrusted_dl),
            ):
                with self.assertRaises(ValueError) as ctx2:
                    fbc_manager.download_and_install_fbc(td, target_version="2.2.0")
            self.assertIn("Untrusted", str(ctx2.exception))

    def test_updater_fails_closed_on_untrusted_hosts_and_redirects(self):
        """fetch_update_info, download_and_verify_update и _SafeRedirectHandler блокируют хосты вне DEFAULT_ALLOWED_UPDATE_HOSTS."""
        info = updater.fetch_update_info(
            "2.16",
            183,
            manifest_url=_u("https", "other.example", "/version.json"),
        )
        self.assertIsNotNone(info["error"])
        self.assertIn("Untrusted", info["error"])

        with self.assertRaises(ValueError) as ctx:
            updater.download_and_verify_update(
                download_url=_u("https", "other.example", "/FBC_GUI.dmg"),
                expected_sha256="a" * 64,
            )
        self.assertIn("Untrusted", str(ctx.exception))

        handler = updater._SafeRedirectHandler(
            require_https=True,
            allowed_hosts=updater.DEFAULT_ALLOWED_UPDATE_HOSTS,
        )
        req = urllib.request.Request(_u("https", "github.com", "/PDykun/fbc-gui/releases/latest"))
        with self.assertRaises(ValueError):
            handler.redirect_request(
                req,
                None,
                302,
                "Found",
                {},
                _u("https", "other.example", "/FBC_GUI.dmg"),
            )


if __name__ == "__main__":
    unittest.main()
