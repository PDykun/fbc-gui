import hashlib
import io
import json
import os
import plistlib
import socket
import tempfile
import threading
import unittest
from unittest import mock

from core.updater import (
    DEFAULT_GITHUB_REPO,
    DEFAULT_MANIFEST_URL,
    UpdateCancelledError,
    UpdateHashMismatchError,
    apply_downloaded_update,
    compute_file_sha256,
    create_windows_portable_update_script,
    download_and_verify_update,
    fetch_update_info,
    is_newer_version,
    is_safe_http_url,
    normalize_update_platform_arch,
    parse_version_tuple,
    select_download_url,
    select_update_asset,
    verify_file_sha256,
)

_FAKE_PUBLIC_DNS = [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (".".join(("93", "184", "216", "34")), 0))]


class _MockResponse:
    def __init__(self, data, headers=None):
        self._buf = io.BytesIO(data)
        self.headers = headers or {"Content-Length": str(len(data))}

    def read(self, size=-1):
        return self._buf.read(size)

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return False


class TestUpdater(unittest.TestCase):
    def test_default_manifest_url_uses_github_releases_latest_download(self):
        self.assertEqual(
            DEFAULT_MANIFEST_URL,
            f"https://github.com/{DEFAULT_GITHUB_REPO}/releases/latest/download/version.json",
        )

    def test_parse_version_tuple(self):
        self.assertEqual(parse_version_tuple("2.5"), (2, 5))
        self.assertEqual(parse_version_tuple("v2.5.1"), (2, 5, 1))
        self.assertEqual(parse_version_tuple("2.5b3"), (2, 53))
        self.assertEqual(parse_version_tuple(""), (0,))

    def test_is_newer_version_semver_packaging(self):
        self.assertTrue(is_newer_version("0.10", 1, "0.9", 1))
        self.assertTrue(is_newer_version("2.10", 68, "2.9", 68))
        self.assertTrue(is_newer_version("v2.9", 68, "2.8.3", 67))
        self.assertTrue(is_newer_version("2.5.1", 49, "2.5", 49))
        self.assertTrue(is_newer_version("2.5", 50, "2.5", 49))
        self.assertTrue(is_newer_version("2.9", 68, "2.9b1", 68))
        self.assertFalse(is_newer_version("2.9b1", 99, "2.9", 68))
        self.assertFalse(is_newer_version("2.5", 49, "2.5", 49))
        self.assertFalse(is_newer_version("2.4", 99, "2.5", 49))

    def test_normalize_update_platform_arch(self):
        self.assertEqual(normalize_update_platform_arch("darwin", "arm64"), ("macos", "arm64"))
        self.assertEqual(normalize_update_platform_arch("darwin", "x86_64"), ("macos", "x64"))
        self.assertEqual(normalize_update_platform_arch("win32", "AMD64"), ("windows", "x64"))
        self.assertEqual(normalize_update_platform_arch("win32", "ARM64"), ("windows", "arm64"))

    def test_select_update_asset_by_os_and_arch(self):
        sha_mac_arm = "a" * 64
        sha_mac_x64 = "b" * 64
        sha_win_x64 = "c" * 64
        sha_win_arm = "d" * 64
        manifest = {
            "version": "2.9",
            "build": 69,
            "release_base_url": "https://example.invalid/releases/download/v2.9",
            "assets": {
                "macos-arm64": {
                    "filename": "FBC_GUI_v2.9_macos_arm64.dmg",
                    "sha256": sha_mac_arm,
                    "kind": "dmg",
                },
                "macos-x64": {
                    "filename": "FBC_GUI_v2.9_macos_x64.dmg",
                    "sha256": sha_mac_x64,
                    "kind": "dmg",
                },
                "windows-x64": {
                    "filename": "FBC_GUI_Setup_v2.9_win_x64.exe",
                    "sha256": sha_win_x64,
                    "kind": "installer",
                },
                "windows-arm64": {
                    "filename": "FBC_GUI_Setup_v2.9_win_arm64.exe",
                    "sha256": sha_win_arm,
                    "kind": "installer",
                },
            },
        }
        arm_asset = select_update_asset(manifest, sys_platform="darwin", machine="arm64")
        self.assertEqual(arm_asset["filename"], "FBC_GUI_v2.9_macos_arm64.dmg")
        self.assertEqual(arm_asset["sha256"], sha_mac_arm)
        self.assertEqual(arm_asset["kind"], "dmg")
        self.assertTrue(arm_asset["url"].endswith("/FBC_GUI_v2.9_macos_arm64.dmg"))

        x64_asset = select_update_asset(manifest, sys_platform="darwin", machine="x86_64")
        self.assertEqual(x64_asset["filename"], "FBC_GUI_v2.9_macos_x64.dmg")
        self.assertEqual(x64_asset["sha256"], sha_mac_x64)

        win_x64 = select_update_asset(manifest, sys_platform="win32", machine="AMD64")
        self.assertEqual(win_x64["filename"], "FBC_GUI_Setup_v2.9_win_x64.exe")
        self.assertEqual(win_x64["sha256"], sha_win_x64)
        self.assertEqual(win_x64["kind"], "installer")

        win_arm = select_update_asset(manifest, sys_platform="win32", machine="ARM64")
        self.assertEqual(win_arm["filename"], "FBC_GUI_Setup_v2.9_win_arm64.exe")
        self.assertEqual(win_arm["sha256"], sha_win_arm)
        self.assertEqual(win_arm["kind"], "installer")

        arm_only = {"assets": {"macos-arm64": manifest["assets"]["macos-arm64"]}}
        self.assertEqual(
            select_update_asset(arm_only, sys_platform="darwin", machine="x86_64", fallback_url="fb")["url"],
            "fb",
        )

    def test_select_download_url(self):
        manifest = {
            "downloads": {
                "darwin": "pkg/mac",
                "win32": "pkg/win",
            },
            "download_url": "pkg/all",
        }
        self.assertEqual(select_download_url(manifest, platform="darwin"), "pkg/mac")
        self.assertEqual(select_download_url(manifest, platform="win32"), "pkg/win")
        self.assertEqual(select_download_url(manifest, platform="linux"), "pkg/all")
        self.assertEqual(select_download_url({}, platform="linux", fallback_url="pkg/fb"), "pkg/fb")

    def test_select_download_url_rejects_unsafe_schemes(self):
        self.assertTrue(is_safe_http_url("https://localhost/app"))
        self.assertTrue(is_safe_http_url("https://localhost/app", require_https=True))
        self.assertFalse(is_safe_http_url("http://localhost/app", require_https=True))
        self.assertFalse(is_safe_http_url("ftp://localhost/app", allow_relative=True))
        self.assertFalse(is_safe_http_url("mailto:user@localhost", allow_relative=True))
        self.assertFalse(is_safe_http_url("//localhost/app", allow_relative=True))

        unsafe_manifest = {
            "downloads": {"darwin": "http://localhost/mac"},
            "download_url": "mailto:user@localhost",
        }
        self.assertEqual(
            select_download_url(unsafe_manifest, platform="darwin", fallback_url="pkg/fb"),
            "pkg/fb",
        )
        info_http = fetch_update_info("2.8", 60, manifest_url="http://example.invalid/version.json")
        self.assertIsNotNone(info_http["error"])
        with self.assertRaises(ValueError):
            download_and_verify_update("http://example.invalid/app.exe", "a" * 64)

    def test_sha256_verification_and_download_flow(self):
        payload = b"FBC GUI installer test payload 2.9"
        good_sha = hashlib.sha256(payload).hexdigest()
        bad_sha = "0" * 64
        dl_url = "https://example.invalid/releases/download/v2.9/FBC_GUI_v2.9_mac.dmg"
        manifest = {
            "version": "2.9",
            "build": 68,
            "assets": {
                "macos-arm64": {
                    "filename": "FBC_GUI_v2.9_mac.dmg",
                    "url": dl_url,
                    "sha256": good_sha,
                    "kind": "dmg",
                }
            },
            "changelog": {"ru": "Новый автоапдейтер", "en": "New auto-updater"},
        }
        manifest_bytes = json.dumps(manifest).encode("utf-8")

        def _fake_urlopen(req, timeout=8, context=None):
            url = req.full_url if hasattr(req, "full_url") else str(req)
            if url.endswith("version.json"):
                return _MockResponse(manifest_bytes)
            return _MockResponse(payload)

        with mock.patch("core.updater.socket.getaddrinfo", return_value=_FAKE_PUBLIC_DNS), \
             mock.patch("core.updater.urllib.request.urlopen", side_effect=_fake_urlopen):
            info = fetch_update_info(
                "2.8.3",
                67,
                manifest_url="https://example.invalid/releases/latest/download/version.json",
                lang="ru",
                sys_platform="darwin",
                machine="arm64",
                allowed_hosts=("example.invalid",),
            )
            self.assertIsNone(info["error"])
            self.assertTrue(info["has_update"])
            self.assertEqual(info["version"], "2.9")
            self.assertEqual(info["sha256"], good_sha)
            self.assertEqual(info["changelog"], "Новый автоапдейтер")

            with tempfile.TemporaryDirectory() as tmpdir:
                statuses = []
                downloaded_path = download_and_verify_update(
                    download_url=info["download_url"],
                    expected_sha256=info["sha256"],
                    filename=info["filename"],
                    dest_dir=tmpdir,
                    status_callback=statuses.append,
                    allowed_hosts=("example.invalid",),
                )
                self.assertTrue(os.path.isfile(downloaded_path))
                self.assertEqual(compute_file_sha256(downloaded_path), good_sha)
                self.assertTrue(verify_file_sha256(downloaded_path, good_sha))
                self.assertFalse(verify_file_sha256(downloaded_path, bad_sha))
                self.assertEqual(statuses, ["downloading", "verifying"])

                bad_dir = os.path.join(tmpdir, "bad")
                with self.assertRaises(UpdateHashMismatchError):
                    download_and_verify_update(
                        download_url=info["download_url"],
                        expected_sha256=bad_sha,
                        filename="bad.dmg",
                        dest_dir=bad_dir,
                        allowed_hosts=("example.invalid",),
                    )
                self.assertFalse(os.path.exists(os.path.join(bad_dir, "bad.dmg")))

                cancel_ev = threading.Event()
                cancel_ev.set()
                with self.assertRaises(UpdateCancelledError):
                    download_and_verify_update(
                        download_url=info["download_url"],
                        expected_sha256=good_sha,
                        filename="cancelled.dmg",
                        dest_dir=tmpdir,
                        cancel_event=cancel_ev,
                        allowed_hosts=("example.invalid",),
                    )

    def test_apply_downloaded_update_windows_installer_and_portable(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            setup_exe = os.path.join(tmpdir, "FBC_GUI_Setup_v2.9.exe")
            portable_exe = os.path.join(tmpdir, "FBC_GUI.exe")
            open(setup_exe, "wb").close()
            open(portable_exe, "wb").close()

            with mock.patch("core.updater.subprocess.Popen") as popen_mock:
                res_inst = apply_downloaded_update(setup_exe, kind="installer", sys_platform="win32")
                self.assertEqual(res_inst["action"], "installer_launched")
                self.assertTrue(res_inst["should_quit"])
                args = popen_mock.call_args[0][0]
                self.assertEqual(args[0], setup_exe)
                self.assertIn("/SILENT", args)
                self.assertIn("/CLOSEAPPLICATIONS", args)
                self.assertNotIn("/RESTARTAPPLICATIONS", args)
                self.assertIn("/AUTORESTART=1", args)

            with mock.patch("core.updater.subprocess.Popen") as popen_mock:
                res_port = apply_downloaded_update(
                    portable_exe,
                    kind="portable",
                    sys_platform="win32",
                    current_exe=os.path.join(tmpdir, "Current_FBC_GUI.exe"),
                    current_pid=4321,
                )
                self.assertEqual(res_port["action"], "portable_script_launched")
                self.assertTrue(res_port["should_quit"])
                bat_path = res_port["path"]
                self.assertTrue(os.path.isfile(bat_path))
                with open(bat_path, encoding="utf-8") as fh:
                    content = fh.read()
                self.assertIn("TARGET_PID=4321", content)
                self.assertIn("move /Y", content)
                popen_mock.assert_called_once()

    def test_apply_downloaded_update_macos_dmg_mounts_and_opens(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            dmg_path = os.path.join(tmpdir, "FBC_GUI_v2.9_mac.dmg")
            open(dmg_path, "wb").close()
            fake_mount = os.path.join(tmpdir, "VolMount")
            os.makedirs(fake_mount, exist_ok=True)

            fake_plist = plistlib.dumps({"system-entities": [{"mount-point": fake_mount}]})
            fake_proc = mock.Mock(returncode=0, stdout=fake_plist, stderr=b"")

            with mock.patch("core.updater.subprocess.run", return_value=fake_proc) as run_mock, \
                 mock.patch("core.updater.subprocess.Popen") as popen_mock:
                res = apply_downloaded_update(dmg_path, kind="dmg", sys_platform="darwin")
                self.assertEqual(res["action"], "dmg_mounted")
                self.assertFalse(res["should_quit"])
                self.assertEqual(res["mount_point"], fake_mount)
                import subprocess
                run_mock.assert_called_once()
                popen_mock.assert_called_once_with(
                    ["open", fake_mount],
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    start_new_session=True,
                )

    def test_create_windows_portable_update_script(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            bat = create_windows_portable_update_script(
                current_exe=os.path.join(tmpdir, "100%_Папка", "old.exe"),
                new_exe=os.path.join(tmpdir, "new.exe"),
                pid=9999,
                script_dir=tmpdir,
            )
            self.assertTrue(os.path.isfile(bat))
            with open(bat, encoding="utf-8") as fh:
                text = fh.read()
            self.assertIn("chcp 65001 >NUL", text)
            self.assertIn("WAIT_TRIES", text)
            self.assertIn('findstr /C:",\\"%TARGET_PID%\\","', text)
            self.assertIn("100%%_Папка", text)
            self.assertIn("9999", text)
            self.assertIn("old.exe", text)
            self.assertIn("new.exe", text)

    def test_download_and_verify_update_cleans_created_temp_dir_on_error(self):
        created_dirs = []
        real_mkdtemp = tempfile.mkdtemp

        def _tracking_mkdtemp(*args, **kwargs):
            path = real_mkdtemp(*args, **kwargs)
            created_dirs.append(path)
            return path

        with mock.patch("core.updater.socket.getaddrinfo", return_value=_FAKE_PUBLIC_DNS), \
             mock.patch("core.updater.tempfile.mkdtemp", side_effect=_tracking_mkdtemp), \
             mock.patch("core.updater.urllib.request.urlopen", return_value=_MockResponse(b"corrupted")):
            with self.assertRaises(UpdateHashMismatchError):
                download_and_verify_update(
                    download_url="https://example.invalid/releases/download/v2.9.1/app.dmg",
                    expected_sha256="0" * 64,
                    filename="app.dmg",
                    dest_dir=None,
                    allowed_hosts=("example.invalid",),
                )

        self.assertEqual(len(created_dirs), 1)
        self.assertFalse(os.path.exists(created_dirs[0]))

    def test_download_and_verify_update_handles_malformed_content_length(self):
        payload = b"valid update bytes"
        good_sha = hashlib.sha256(payload).hexdigest()
        resp = _MockResponse(payload, headers={"Content-Length": "not-a-number"})
        with tempfile.TemporaryDirectory() as td:
            with mock.patch("core.updater.socket.getaddrinfo", return_value=_FAKE_PUBLIC_DNS), \
                 mock.patch("core.updater.urllib.request.urlopen", return_value=resp):
                path = download_and_verify_update(
                    download_url="https://example.invalid/releases/download/v2.9.1/app.dmg",
                    expected_sha256=good_sha,
                    filename="app.dmg",
                    dest_dir=td,
                    allowed_hosts=("example.invalid",),
                )
            self.assertTrue(os.path.isfile(path))
            self.assertEqual(compute_file_sha256(path), good_sha)


    def test_safe_redirect_handler_blocks_downgrade_and_strips_headers_cross_origin(self):
        import urllib.error
        import urllib.parse
        import urllib.request

        from core.updater import _SafeRedirectHandler

        dns_patcher = mock.patch("core.updater.socket.getaddrinfo", return_value=_FAKE_PUBLIC_DNS)
        dns_patcher.start()
        self.addCleanup(dns_patcher.stop)

        def _u(scheme, host, path):
            return urllib.parse.urlunsplit((scheme, host, path, "", ""))

        handler = _SafeRedirectHandler(require_https=True, max_redirects=2)
        req = urllib.request.Request(
            _u("https", "api.example.org", "/v1/books"),
            headers={
                "Authorization": "Bearer placeholder",
                "X-Goog-Api-Key": "DEMO_KEY",
                "Accept": "application/json",
            },
        )
        with self.assertRaises(ValueError):
            handler.redirect_request(req, None, 302, "Found", {}, _u("http", "api.example.org", "/v1/books"))
        with self.assertRaises(ValueError):
            handler.redirect_request(req, None, 302, "Found", {}, _u("ftp", "files.example.org", "/book.zip"))

        new_req = handler.redirect_request(req, None, 302, "Found", {}, _u("https", "cdn.other.org", "/item"))
        self.assertIsNotNone(new_req)
        hdrs_low = {k.lower(): v for k, v in new_req.header_items()}
        self.assertNotIn("authorization", hdrs_low)
        self.assertNotIn("x-goog-api-key", hdrs_low)
        self.assertEqual(hdrs_low.get("accept"), "application/json")

        same_req = handler.redirect_request(req, None, 302, "Found", {}, _u("https", "api.example.org", "/v2/books"))
        same_hdrs_low = {k.lower(): v for k, v in same_req.header_items()}
        self.assertIn("authorization", same_hdrs_low)
        self.assertIn("x-goog-api-key", same_hdrs_low)

        req2 = handler.redirect_request(same_req, None, 302, "Found", {}, _u("https", "api.example.org", "/v3/books"))
        with self.assertRaises(urllib.error.HTTPError) as cm:
            handler.redirect_request(req2, None, 302, "Found", {}, _u("https", "api.example.org", "/v4/books"))
        cm.exception.close()

    def test_build_only_update_detection(self):
        from core.updater import parse_build_number

        self.assertEqual(parse_build_number(115), 115)
        self.assertEqual(parse_build_number("115"), 115)
        self.assertEqual(parse_build_number("2.11.115"), 115)
        self.assertEqual(parse_build_number("build 115"), 115)
        self.assertEqual(parse_build_number(None), 0)
        self.assertEqual(parse_build_number(""), 0)

        self.assertTrue(is_newer_version("2.11", 115, "2.11", 114))
        self.assertTrue(is_newer_version("2.11", "2.11.115", "2.11", 114))
        self.assertFalse(is_newer_version("2.11", 115, "2.11", 115))
        self.assertFalse(is_newer_version("2.11", 114, "2.11", 115))

        seen_headers = {}
        manifest = {
            "version": "2.11",
            "build": 115,
            "assets": {
                "macos-arm64": {
                    "filename": "FBC_GUI_v2.11_macos_arm64.dmg",
                    "url": "https://example.invalid/releases/download/v2.11/FBC_GUI_v2.11_macos_arm64.dmg",
                    "sha256": "b" * 64,
                    "kind": "dmg",
                }
            },
        }
        manifest_bytes = json.dumps(manifest).encode("utf-8")

        def _fake_urlopen(req, timeout=8, context=None):
            seen_headers.update({k.lower(): v for k, v in req.header_items()})
            return _MockResponse(manifest_bytes)

        with mock.patch("core.updater.socket.getaddrinfo", return_value=_FAKE_PUBLIC_DNS), \
             mock.patch("core.updater.urllib.request.urlopen", side_effect=_fake_urlopen):
            info = fetch_update_info(
                "2.11",
                114,
                manifest_url="https://example.invalid/releases/latest/download/version.json",
                sys_platform="darwin",
                machine="arm64",
                allowed_hosts=("example.invalid",),
            )
        self.assertIsNone(info["error"])
        self.assertTrue(info["has_update"])
        self.assertEqual(info["version"], "2.11")
        self.assertEqual(info["build"], 115)
        self.assertEqual(seen_headers.get("cache-control"), "no-cache")

    def test_safe_redirect_handler_blocks_untrusted_host(self):
        import urllib.request

        from core.updater import _SafeRedirectHandler

        handler = _SafeRedirectHandler(require_https=True, allowed_hosts=("allowed.example",))
        req = urllib.request.Request("https://allowed.example/release/pkg")

        with mock.patch("core.updater.socket.getaddrinfo", return_value=_FAKE_PUBLIC_DNS):
            ok_req = handler.redirect_request(
                req, None, 302, "Found", {},
                "https://cdn.allowed.example/asset/pkg",
            )
        self.assertIsNotNone(ok_req)

        with self.assertRaises(ValueError):
            handler.redirect_request(
                req, None, 302, "Found", {},
                "https://other.example/asset/pkg",
            )

    def test_silent_installer_and_package_manager_workflows(self):
        repo_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        with open(os.path.join(repo_root, ".github", "workflows", "release.yml"), encoding="utf-8") as fh:
            release_src = fh.read()
        self.assertIn("Check: ShouldAutoLaunchSilent", release_src)
        self.assertIn("AUTORESTART", release_src)
        self.assertIn("MyAppBuild", release_src)
        self.assertIn("MyAppFullVersion", release_src)
        self.assertNotIn("PyQt6~=", release_src)
        self.assertNotIn("Pillow~=", release_src)
        self.assertIn("PyQt6>=6.8,<7", release_src)

        with open(os.path.join(repo_root, ".github", "workflows", "winget.yml"), encoding="utf-8") as fh:
            winget_src = fh.read()
        self.assertIn("PDykun.FBCGUI", winget_src)
        self.assertIn("version.json", winget_src)
        self.assertIn("$LASTEXITCODE -ne 0", winget_src)
        self.assertIn("Missing or invalid numeric 'build' field", winget_src)
        self.assertIn("winget-releaser", winget_src)
        self.assertNotIn("vedantmgoyal9/winget-releaser@main", winget_src)
        self.assertRegex(winget_src, r"vedantmgoyal9/winget-releaser@[0-9a-f]{40}\b")
        self.assertIn("workflow_dispatch", winget_src)
        self.assertIn("!github.event.release.prerelease", winget_src)

        with open(os.path.join(repo_root, ".github", "workflows", "homebrew-tap.yml"), encoding="utf-8") as fh:
            brew_src = fh.read()
        self.assertIn("!github.event.release.prerelease", brew_src)
        self.assertIn('arch arm: "arm64", intel: "x64"', brew_src)
        self.assertIn('depends_on formula: "libmtp"', brew_src)
        self.assertIn("git diff --cached --quiet", brew_src)
        self.assertIn("TAG: ${{ github.event.inputs.tag || github.event.release.tag_name }}", brew_src)
        self.assertNotIn('TAG="${{ github.event.inputs.tag', brew_src)
        self.assertIn(r"^v[0-9]+\.[0-9]+", brew_src)
        self.assertGreaterEqual(brew_src.count("persist-credentials: false"), 2)
        self.assertIn("version.json", brew_src)
        self.assertIn("cask_version", brew_src)
        self.assertIn("Failed to download version.json", brew_src)
        self.assertIn("strategy :json do |json|", brew_src)
        self.assertNotIn("strategy :github_latest", brew_src)

    def test_network_target_blocks_link_local_multicast_and_private_redirects_while_allowing_lan_opds(self):
        import socket
        import urllib.parse
        import urllib.request

        from core.metadata_lookup import OpdsProvider, download_cover_image
        from core.updater import _SafeRedirectHandler, is_allowed_network_target, safe_urlopen

        def _url(scheme, host, path="/feed"):
            return urllib.parse.urlunsplit((scheme, host, path, "", ""))

        link_local_v4 = ".".join(("169", "254", "10", "20"))
        link_local_v6 = "[fe80::1]"
        mapped_v6 = f"[::ffff:{link_local_v4}]"
        multicast_v4 = ".".join(("224", "0", "0", "1"))
        multicast_v6 = "[ff02::1]"
        unspec_v4 = ".".join(("0", "0", "0", "0"))
        lan_host = ".".join(("192", "168", "1", "50"))
        private_10 = ".".join(("10", "0", "0", "5"))
        loopback_v4 = ".".join(("127", "0", "0", "1"))

        # Link-local, multicast, unspecified блокируются всегда (даже с allow_private=True)
        for host in (link_local_v4, link_local_v6, mapped_v6, multicast_v4, multicast_v6, unspec_v4):
            u = _url("http", host)
            self.assertFalse(is_allowed_network_target(u, allow_private=False, resolve_dns=False), u)
            self.assertFalse(is_allowed_network_target(u, allow_private=True, resolve_dns=False), u)

        # Loopback / RFC1918 приватные IP блокируются для публичных запросов, но разрешены для LAN OPDS
        for host in (f"{lan_host}:8080", f"{private_10}:8080", f"{loopback_v4}:8080", "[::1]:8080"):
            u = _url("http", host, "/opds")
            self.assertFalse(is_allowed_network_target(u, allow_private=False, resolve_dns=False), u)
            self.assertTrue(is_allowed_network_target(u, allow_private=True, resolve_dns=False), u)

        # Публичный редирект-хендлер блокирует link-local, multicast, loopback и private IP
        pub_handler = _SafeRedirectHandler(require_https=True, allow_private_ips=False)
        pub_req = urllib.request.Request(_url("https", "api.example.org", "/book"))
        for host in (link_local_v4, link_local_v6, multicast_v4, loopback_v4, lan_host, "localhost"):
            target = _url("https", host, "/item")
            with self.assertRaises(ValueError, msg=target):
                pub_handler.redirect_request(pub_req, None, 302, "Found", {}, target)

        # DNS-резолвинг в link-local IP также блокируется для публичных запросов
        fake_dns = [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (link_local_v4, 0))]
        with mock.patch("core.updater.socket.getaddrinfo", return_value=fake_dns):
            with self.assertRaises(ValueError):
                pub_handler.redirect_request(pub_req, None, 302, "Found", {}, _url("https", "alias.example.org", "/x"))
            with self.assertRaises(ValueError):
                safe_urlopen(_url("https", "alias.example.org", "/x"), require_https=True)

        # OPDS редирект-хендлер допускает LAN IP, но всё равно блокирует link-local и multicast
        opds_handler = _SafeRedirectHandler(require_https=False, allow_private_ips=True)
        opds_req = urllib.request.Request(_url("http", f"{lan_host}:8080", "/opds"))
        ok_lan = opds_handler.redirect_request(
            opds_req, None, 302, "Found", {}, _url("http", f"{lan_host}:8080", "/opds/v2")
        )
        self.assertIsNotNone(ok_lan)
        with self.assertRaises(ValueError):
            opds_handler.redirect_request(opds_req, None, 302, "Found", {}, _url("http", link_local_v4, "/x"))
        with self.assertRaises(ValueError):
            opds_handler.redirect_request(opds_req, None, 302, "Found", {}, _url("http", multicast_v4, "/x"))

        # Интеграция с metadata_lookup: LAN OPDS разрешён, link-local OPDS и private cover заблокированы
        lan_opds_url = _url("http", f"{lan_host}:8080", "/opds")
        prov = OpdsProvider(opds_url=lan_opds_url)
        with mock.patch("core.updater.urllib.request.urlopen", return_value=_MockResponse(b"<feed/>")):
            root = prov._fetch_xml(lan_opds_url)
            self.assertEqual(root.tag, "feed")
        with self.assertRaises(ValueError):
            prov._fetch_xml(_url("http", link_local_v4, "/opds"))
        with self.assertRaises(ValueError):
            download_cover_image(_url("https", lan_host, "/cover.jpg"), allow_http=False)

    def test_network_target_fails_closed_on_dns_oserror(self):
        import urllib.parse
        import urllib.request

        from core.updater import _SafeRedirectHandler, is_allowed_network_target, safe_urlopen

        target_url = urllib.parse.urlunsplit(("https", "dns-fail.invalid", "/feed", "", ""))
        start_url = urllib.parse.urlunsplit(("https", "start.invalid", "/start", "", ""))
        with mock.patch("core.updater.socket.getaddrinfo", side_effect=socket.gaierror("DNS failure")):
            self.assertFalse(is_allowed_network_target(target_url, allow_private=False))
            self.assertFalse(is_allowed_network_target(target_url, allow_private=True))
            with self.assertRaises(ValueError):
                safe_urlopen(target_url, require_https=True)
            handler = _SafeRedirectHandler(require_https=True, allow_private_ips=False)
            req = urllib.request.Request(start_url)
            with self.assertRaises(ValueError):
                handler.redirect_request(req, None, 302, "Found", {}, target_url)

    def test_cgnat_and_non_global_ips_blocked_when_allow_private_false(self):
        import urllib.parse

        from core.updater import is_allowed_network_target

        def _url(host):
            return urllib.parse.urlunsplit(("https", host, "/check", "", ""))

        for ip_str in (
            ".".join(("100", "64", "0", "1")),
            ".".join(("192", "0", "0", "1")),
            ".".join(("198", "18", "0", "1")),
        ):
            self.assertFalse(
                is_allowed_network_target(_url(ip_str), allow_private=False, resolve_dns=False),
                ip_str,
            )
            self.assertTrue(
                is_allowed_network_target(_url(ip_str), allow_private=True, resolve_dns=False),
                ip_str,
            )

    def test_safe_urlopen_always_attaches_https_handler_with_ssl_context(self):
        import ssl
        import urllib.parse
        import urllib.request

        from core.updater import safe_urlopen

        target_url = urllib.parse.urlunsplit(("http", "example.invalid", "/redirect", "", ""))
        fake_ctx = ssl.create_default_context()
        captured_handlers = []

        class _FakeOpener:
            def open(self, req, timeout=15):
                return _MockResponse(b"ok")

        def _fake_build_opener(*handlers):
            captured_handlers.extend(handlers)
            return _FakeOpener()

        with (
            mock.patch("core.updater.socket.getaddrinfo", return_value=_FAKE_PUBLIC_DNS),
            mock.patch("core.updater._build_ssl_context", return_value=fake_ctx) as ctx_mock,
            mock.patch("core.updater.urllib.request.build_opener", side_effect=_fake_build_opener),
        ):
            with safe_urlopen(target_url, require_https=False, context=None) as resp:
                self.assertEqual(resp.read(), b"ok")

        ctx_mock.assert_called_once()
        https_handlers = [h for h in captured_handlers if isinstance(h, urllib.request.HTTPSHandler)]
        self.assertEqual(len(https_handlers), 1)
        self.assertIs(https_handlers[0]._context, fake_ctx)

    def test_pinned_ip_connections_prevent_dns_rebinding_and_preserve_tls_sni(self):
        import ssl

        from core.updater import _PinnedIPHTTPConnection, _PinnedIPHTTPSConnection

        public_ip = ".".join(("93", "184", "216", "34"))
        private_ip = ".".join(("127", "0", "0", "1"))
        fake_sock = mock.Mock()
        wrapped_sock = mock.Mock()
        fake_ctx = mock.Mock(spec=ssl.SSLContext)
        fake_ctx.wrap_socket.return_value = wrapped_sock

        # HTTPS: connects to pinned public IP while keeping original hostname for TLS SNI
        conn = _PinnedIPHTTPSConnection("api.example.org", 443, context=fake_ctx, allow_private=False)
        with (
            mock.patch(
                "core.updater.socket.getaddrinfo",
                return_value=[(socket.AF_INET, socket.SOCK_STREAM, 6, "", (public_ip, 443))],
            ),
            mock.patch.object(conn, "_create_connection", return_value=fake_sock) as create_mock,
        ):
            conn.connect()

        create_mock.assert_called_once_with((public_ip, 443), conn.timeout, conn.source_address)
        fake_ctx.wrap_socket.assert_called_once_with(fake_sock, server_hostname="api.example.org")
        self.assertIs(conn.sock, wrapped_sock)

        # DNS rebinding at connect() time to 127.0.0.1 is blocked before socket creation
        rebind_conn = _PinnedIPHTTPConnection("rebind.example.org", 80, allow_private=False)
        with (
            mock.patch(
                "core.updater.socket.getaddrinfo",
                return_value=[(socket.AF_INET, socket.SOCK_STREAM, 6, "", (private_ip, 80))],
            ),
            mock.patch.object(rebind_conn, "_create_connection") as blocked_create,
        ):
            with self.assertRaises(ValueError):
                rebind_conn.connect()
        blocked_create.assert_not_called()


if __name__ == "__main__":
    unittest.main()
