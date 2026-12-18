"""Регрессионные тесты для исправлений Блока 3 (парсеры, WebView, UI-темы, локали, CI/CD)."""

from __future__ import annotations

import json
import os
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

from core.css_preview import _sanitize_preview_inline_html, build_full_preview_html, get_default_css_ui_state
from core.css_styles import _sanitize_preset_css_chunk
from core.fb2.diagnostics import repair_and_optimize_fb2
from core.flibrary_7z import _parse_annotations_folder_xml
from core.network_delivery import _warn_if_insecure_basic_auth
from core.zip_security import normalize_safe_zip_path

REPO_ROOT = Path(__file__).resolve().parent.parent


class TestBlock3ParsersAndSecurity(unittest.TestCase):
    def test_dev03_css_sanitizer_strips_nested_and_reconstructed_calls(self):
        raw = (
            "body { background: url(javascript:alert(1)); "
            "color: expr/*bypass*/ession(alert(1)); "
            "image: url(url(https://evil.example/x.png)); }"
            "@import url('https://evil.example/a.css');"
        )
        cleaned = _sanitize_preset_css_chunk(raw)
        low = cleaned.lower()
        self.assertNotIn("url(", low)
        self.assertNotIn("expression(", low)
        self.assertNotIn("@import", low)
        self.assertNotIn("evil.example", low)

    def test_dev04_preview_inline_html_sanitizer_strips_xss(self):
        dirty = (
            '<p>Привет <img src=x onerror="alert(1)"><script>alert(2)</script>'
            '<a href="javascript:alert(3)" onclick="x()">ссылка</a> '
            '<em style="color:red" class="ok">курсив</em></p>'
        )
        cleaned = _sanitize_preview_inline_html(dirty)
        low = cleaned.lower()
        self.assertNotIn("<script", low)
        self.assertNotIn("<img", low)
        self.assertNotIn("onerror", low)
        self.assertNotIn("onclick", low)
        self.assertNotIn("javascript:", low)
        self.assertIn("<em>курсив</em>", cleaned)
        self.assertIn("Привет", cleaned)

    def test_dev04_build_full_preview_html_sanitizes_book_blocks(self):
        st = get_default_css_ui_state()
        book_preview = {
            "author": "Автор",
            "title": "Книга",
            "chapter_title": "Глава 1",
            "blocks": [("p", 'Текст <script>alert(1)</script><strong onclick="x()">жирный</strong>')],
        }
        html = build_full_preview_html(
            st,
            {},
            "SVG",
            str(REPO_ROOT / "fonts"),
            "FBC GUI",
            "2.20",
            "По ширине",
            "По центру",
            book_preview=book_preview,
        )
        self.assertNotIn("<script>alert(1)</script>", html)
        self.assertNotIn("onclick=", html)
        self.assertIn("<strong>жирный</strong>", html)

    def test_parse03_annotations_xml_rejects_xxe(self):
        xxe = (
            b'<?xml version="1.0" encoding="utf-8"?>'
            b'<!DOCTYPE annotations [<!ENTITY xxe SYSTEM "file:///etc/passwd">]>'
            b"<annotations><book><annotation>&xxe;</annotation></book></annotations>"
        )
        result = _parse_annotations_folder_xml(xxe)
        self.assertEqual(result, {})

    def test_parse05_repair_fb2_keeps_binary_on_decompression_bomb(self):
        from PIL import Image

        png_b64 = (
            "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk"
            "+A8AAQUBAScY42YAAAAASUVORK5CYII="
        )
        xml = (
            '<?xml version="1.0" encoding="utf-8"?>'
            '<FictionBook xmlns="http://www.gribuser.ru/xml/fictionbook/2.0">'
            "<body><section><p>Text</p></section></body>"
            f'<binary id="cover.png" content-type="image/png">{png_b64}</binary>'
            "</FictionBook>"
        ).encode()

        for err in (Image.DecompressionBombError("bomb"), ValueError("Image dimensions exceed safety limit")):
            with patch("core.fb2.diagnostics.open_raster_image_safely", side_effect=err):
                new_xml, stats = repair_and_optimize_fb2(xml, max_dim=1200, jpeg_quality=85)
            self.assertEqual(stats["removed_binaries"], 0)
            self.assertIn(b'id="cover.png"', new_xml)

    def test_parse07_normalize_safe_zip_path(self):
        self.assertEqual(normalize_safe_zip_path("OEBPS/content.opf"), "OEBPS/content.opf")
        self.assertEqual(normalize_safe_zip_path("dir\\sub/file.xml"), "dir/sub/file.xml")
        self.assertEqual(normalize_safe_zip_path("../evil.txt"), "")
        self.assertEqual(normalize_safe_zip_path("/abs/path.txt"), "")
        self.assertEqual(normalize_safe_zip_path("a/../../b.txt"), "")
        self.assertEqual(normalize_safe_zip_path("C:/windows/win.ini"), "")
        self.assertEqual(normalize_safe_zip_path(""), "")

    def test_net05_warn_if_insecure_basic_auth_redacts_credentials(self):
        with self.assertLogs("fbc_gui.network_delivery", level="WARNING") as cm:
            _warn_if_insecure_basic_auth("http://alice:supersecret@example.local/dav/", "WebDAV")
        joined = "\n".join(cm.output)
        self.assertIn("HTTP", joined)
        self.assertIn("[REDACTED]", joined)
        self.assertNotIn("supersecret", joined)

    def test_parse04_converter_passes_timeout_to_run_proc(self):
        from core.fb2.converter import convert_book_file

        captured = {}

        def _fake_run_proc(cmd, **kwargs):
            captured["cmd"] = cmd
            captured["kwargs"] = kwargs
            # Создаём фиктивный выходной файл
            out_dir = cmd[-1]
            os.makedirs(out_dir, exist_ok=True)
            out_file = os.path.join(out_dir, "out.epub")
            with zipfile.ZipFile(out_file, "w") as zf:
                zf.writestr("mimetype", "application/epub+zip")
            return 0, "", ""

        with tempfile.TemporaryDirectory() as tmp:
            fb2 = Path(tmp) / "book.fb2"
            fb2.write_text(
                '<?xml version="1.0" encoding="utf-8"?>'
                '<FictionBook xmlns="http://www.gribuser.ru/xml/fictionbook/2.0">'
                "<description><title-info><book-title>Test</book-title></title-info></description>"
                "<body><section><p>Hello</p></section></body></FictionBook>",
                encoding="utf-8",
            )
            cfg = Path(tmp) / "config.yaml"
            cfg.write_text("version: 1\n", encoding="utf-8")
            out_dir = Path(tmp) / "out"
            out_dir.mkdir()
            with (
                patch("core.fb2.converter._run_cancellable_process", side_effect=_fake_run_proc),
                patch("core.fb2_processor._run_cancellable_process", side_effect=_fake_run_proc),
            ):
                convert_book_file(
                    "/fake/fbc",
                    str(cfg),
                    tmp,
                    {"path": str(fb2), "meta": {"title": "Test"}},
                    str(out_dir),
                    "epub3",
                    None,
                )
        self.assertEqual(captured["kwargs"].get("timeout_sec"), 600)


class TestBlock3UiLocalesAndCicd(unittest.TestCase):
    def test_arch07_base_qss_has_no_duplicate_segmented_tabbar_override(self):
        qss = (REPO_ROOT / "themes" / "base.qss").read_text(encoding="utf-8")
        # В конце файла (блок масштабирования шрифтов) не должно быть повторного QTabBar#SegmentedTabBar::tab
        self.assertEqual(qss.count("QTabBar#SegmentedTabBar::tab {"), 1)
        self.assertEqual(qss.count("QTabBar#SegmentedTabBar::tab:selected {"), 1)

    def test_arch09_no_direct_qinputdialog_get_calls_in_ui(self):
        ui_dir = REPO_ROOT / "ui"
        offenders = []
        for path in ui_dir.rglob("*.py"):
            text = path.read_text(encoding="utf-8")
            if "QInputDialog.getText" in text or "QInputDialog.getItem" in text:
                offenders.append(str(path.relative_to(REPO_ROOT)))
        self.assertEqual(offenders, [])

    def test_arch10_locales_clean_of_internal_tokens(self):
        forbidden = ("ref_text", "cfg_weight", "user_rules.json", "ai_cache.sqlite")
        for loc_name in ("ru.json", "en.json"):
            data = json.loads((REPO_ROOT / "locales" / loc_name).read_text(encoding="utf-8"))
            for sec, items in data.items():
                if not isinstance(items, dict):
                    continue
                for key, val in items.items():
                    if not isinstance(val, str):
                        continue
                    for tok in forbidden:
                        self.assertNotIn(
                            tok,
                            val,
                            msg=f"Internal token {tok!r} leaked in locales/{loc_name} [{sec}.{key}]",
                        )

    def test_cicd_release_workflow_yaml_valid_and_hardened(self):
        from ruamel.yaml import YAML

        wf_path = REPO_ROOT / ".github" / "workflows" / "release.yml"
        yaml = YAML(typ="safe")
        doc = yaml.load(wf_path.read_text(encoding="utf-8"))
        self.assertIsInstance(doc, dict)
        jobs = doc["jobs"]
        # CICD-07: ruff in verify-version, and do not fail on git-ignored version.json
        verify_steps = jobs["verify-version"]["steps"]
        self.assertTrue(any("ruff check" in str(s.get("run", "")) for s in verify_steps))
        validate_run = "\n".join(str(s.get("run", "")) for s in verify_steps)
        self.assertNotIn("version.json is missing", validate_run)
        self.assertIn("build {__build__}", validate_run)
        # CICD-05: cache-dependency-path in macOS & Windows
        for job_name in ("build-macos", "build-windows"):
            py_steps = [s for s in jobs[job_name]["steps"] if "setup-python" in str(s.get("uses", ""))]
            self.assertEqual(len(py_steps), 1)
            self.assertEqual(py_steps[0]["with"].get("cache-dependency-path"), "requirements-build.txt")
        # CICD-02 & CICD-03 & CICD-07 in build-windows
        win_steps = jobs["build-windows"]["steps"]
        install_run = next(s["run"] for s in win_steps if s.get("name") == "Install dependencies")
        self.assertIn("pillow-jxl-plugin>=1.3.0", install_run)
        self.assertIn("Failed to install qtwebview2==0.5.0 on Windows x64", install_run)
        self.assertTrue(
            any("fbc.exe" in str(s.get("run", "")) and "ofl-1.1.txt" in str(s.get("run", "")) for s in win_steps)
        )
        for s in win_steps:
            if s.get("shell") == "pwsh":
                self.assertNotIn("<<", str(s.get("run", "")), f"Bash heredoc used in pwsh step: {s.get('name')}")

    def test_cicd_requirements_pinned_and_synced(self):
        for fname in ("requirements.txt", "requirements-headless.txt", "requirements-build.txt"):
            lines = (REPO_ROOT / fname).read_text(encoding="utf-8").splitlines()
            active = [
                ln.strip()
                for ln in lines
                if ln.strip() and not ln.strip().startswith("#") and not ln.strip().startswith("-r ")
            ]
            for req in active:
                pkg_part = req.split(";", 1)[0].strip()
                self.assertIn("==", pkg_part, msg=f"Unpinned dependency in {fname}: {req}")
                self.assertNotIn(">=", pkg_part, msg=f"Range dependency in {fname}: {req}")

        req_main = (REPO_ROOT / "requirements.txt").read_text(encoding="utf-8")
        req_headless = (REPO_ROOT / "requirements-headless.txt").read_text(encoding="utf-8")
        self.assertIn("pillow-jxl-plugin==", req_main)
        self.assertIn("pillow-jxl-plugin==", req_headless)
        self.assertIn("qtwebview2==0.5.0;", req_main)

    def test_all_workflows_pwsh_steps_have_valid_heredoc_and_no_bash_syntax(self):
        from ruamel.yaml import YAML

        wf_dir = REPO_ROOT / ".github" / "workflows"
        yaml = YAML(typ="safe")
        for wf_path in sorted(wf_dir.glob("*.yml")):
            doc = yaml.load(wf_path.read_text(encoding="utf-8"))
            self.assertIsInstance(doc, dict, f"Invalid YAML in {wf_path.name}")
            for job_name, job in (doc.get("jobs") or {}).items():
                for step in job.get("steps") or []:
                    if step.get("shell") != "pwsh":
                        continue
                    script = str(step.get("run") or "")
                    self.assertNotIn(
                        "<<",
                        script,
                        f"Bash heredoc in pwsh step {wf_path.name}:{job_name}:{step.get('name')}",
                    )
                    lines = script.splitlines()
                    open_sq = sum(1 for ln in lines if ln.rstrip().endswith("@'"))
                    close_sq = sum(1 for ln in lines if ln.lstrip().startswith("'@"))
                    self.assertEqual(
                        open_sq,
                        close_sq,
                        f"Unbalanced @' ... '@ here-string in {wf_path.name}:{job_name}:{step.get('name')}",
                    )
                    open_dq = sum(1 for ln in lines if ln.rstrip().endswith('@"'))
                    close_dq = sum(1 for ln in lines if ln.lstrip().startswith('"@'))
                    self.assertEqual(
                        open_dq,
                        close_dq,
                        f'Unbalanced @" ... "@ here-string in {wf_path.name}:{job_name}:{step.get("name")}',
                    )

    def test_versto_rebrand_cicd_workflows_consistency(self):
        rel = (REPO_ROOT / ".github" / "workflows" / "release.yml").read_text(encoding="utf-8")
        hb = (REPO_ROOT / ".github" / "workflows" / "homebrew-tap.yml").read_text(encoding="utf-8")
        wg = (REPO_ROOT / ".github" / "workflows" / "winget.yml").read_text(encoding="utf-8")

        # release.yml: Versto artifacts, bundle ID, new Inno AppId GUID, Schema v2 manifest
        self.assertIn('--name "Versto"', rel)
        self.assertIn('--osx-bundle-identifier "eu.pashka.versto"', rel)
        self.assertIn("Versto_v${APP_VER}_macos_${TARGET_ARCH}.dmg", rel)
        self.assertIn("dist/Versto.exe", rel)
        self.assertIn("Versto_Setup_v{#MyAppVersion}_win_{#MyAppArch}", rel)
        self.assertIn("4D1DCA42-FFF3-4F09-87CD-4F8C645C8313", rel)
        self.assertNotIn("8D4F6A12-3C9B-4E7A-9F1E-2B5D8C7A0E3F", rel)
        self.assertIn('"schema_version": 2', rel)
        self.assertIn('"show_notice_below": "3.0.0"', rel)
        self.assertIn('--title "Versto ${TAG}"', rel)

        # homebrew-tap.yml: Casks/versto.rb
        self.assertIn('cask "versto" do', hb)
        self.assertIn("Versto_v{ver}_macos_arm64.dmg", hb)
        self.assertIn('app "Versto.app"', hb)
        self.assertIn("Casks/versto.rb", hb)
        self.assertIn('homepage "https://versto.pashka.eu"', hb)

        # winget.yml: PDykun.Versto
        self.assertIn("identifier: PDykun.Versto", wg)
        self.assertNotIn("PDykun.FBCGUI", wg)

    def test_unit_test_guards_block_live_ssh_and_external_sockets(self):
        import socket
        import subprocess

        with self.assertRaises(AssertionError):
            subprocess.Popen(["sftp", "root@10.11.99.1"])
        with self.assertRaises(AssertionError):
            subprocess.Popen(["/usr/bin/ssh", "root@10.11.99.1", "ls"])
        with self.assertRaises(AssertionError):
            s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            try:
                s.connect(("10.11.99.1", 22))
            finally:
                s.close()


if __name__ == "__main__":
    unittest.main()
