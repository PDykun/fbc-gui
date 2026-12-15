"""Unit tests for native reMarkable driver (core/remarkable_driver.py)."""

from __future__ import annotations

import json
import os
import subprocess
import tempfile
import unittest
from unittest import mock

from core.device_sync import DEVICE_SYNC_MODES, check_sync_format_compatibility
from core.remarkable_driver import (
    REMARKABLE_DEFAULT_HOST,
    _build_xochitl_bundle,
    register_remarkable_cloud_device,
    sync_books_to_remarkable,
    sync_to_remarkable_cloud,
    sync_to_remarkable_ssh,
    sync_to_remarkable_usb_web,
)


class _DummyHTTPResponse:
    def __init__(self, body: bytes = b"ok", status: int = 200, headers: dict[str, str] | None = None):
        self._body = body
        self.status = status
        self.headers = headers or {}

    def read(self, n: int = -1) -> bytes:
        return self._body if n < 0 else self._body[:n]

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return False


class TestRemarkableDriver(unittest.TestCase):
    def test_remarkable_format_compatibility(self):
        self.assertIn("remarkable", DEVICE_SYNC_MODES)
        compat_pdf = check_sync_format_compatibility("remarkable", "pdf")
        self.assertTrue(compat_pdf["compatible"])
        compat_azw3 = check_sync_format_compatibility("remarkable", "azw3")
        self.assertFalse(compat_azw3["compatible"])

    def test_usb_web_upload_multipart_post(self):
        with tempfile.TemporaryDirectory() as tmp:
            pdf_path = os.path.join(tmp, "notes.pdf")
            with open(pdf_path, "wb") as f:
                f.write(b"%PDF-1.4 sample")

            captured_reqs = []

            def fake_urlopen(req, **kwargs):
                captured_reqs.append((req.full_url, req.get_method(), req.data, kwargs))
                return _DummyHTTPResponse(b"ok", status=200)

            with mock.patch("core.remarkable_driver.safe_urlopen", side_effect=fake_urlopen):
                res = sync_to_remarkable_usb_web([pdf_path], host=REMARKABLE_DEFAULT_HOST)

            self.assertEqual(res["copied"], ["notes.pdf"])
            self.assertEqual(len(captured_reqs), 1)
            url, method, body, kwargs = captured_reqs[0]
            self.assertEqual(url, f"http://{REMARKABLE_DEFAULT_HOST}/upload")
            self.assertEqual(method, "POST")
            self.assertIn(b'filename="notes.pdf"', body)
            self.assertTrue(kwargs.get("allow_private_ips"))

    def test_ssh_xochitl_bundle_and_sftp_invocation(self):
        with tempfile.TemporaryDirectory() as tmp:
            epub_path = os.path.join(tmp, "book.epub")
            with open(epub_path, "wb") as f:
                f.write(b"PK\x03\x04fakeepub")

            bundle_dir = os.path.join(tmp, "bundle")
            os.makedirs(bundle_dir, exist_ok=True)
            doc_uuid, files = _build_xochitl_bundle(epub_path, bundle_dir)
            self.assertEqual(len(files), 3)
            with open(os.path.join(bundle_dir, f"{doc_uuid}.metadata"), encoding="utf-8") as mf:
                meta = json.load(mf)
            self.assertEqual(meta["visibleName"], "book")
            with open(os.path.join(bundle_dir, f"{doc_uuid}.content"), encoding="utf-8") as cf:
                content = json.load(cf)
            self.assertEqual(content["fileType"], "epub")

            captured_input = {}

            def fake_run(cmd, **kwargs):
                captured_input["cmd"] = cmd
                captured_input["stdin"] = kwargs.get("input_text", "")
                return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

            with (
                mock.patch("core.remarkable_driver.shutil.which", return_value="/usr/bin/sftp"),
                mock.patch("core.remarkable_driver._run_subprocess_cancellable", side_effect=fake_run),
            ):
                res = sync_to_remarkable_ssh([epub_path], host=REMARKABLE_DEFAULT_HOST, user="reader")

            self.assertEqual(res["copied"], ["book.epub"])
            self.assertIn("put ", captured_input["stdin"])

    def test_cloud_pairing_and_https_upload(self):
        with tempfile.TemporaryDirectory() as tmp:
            pdf_path = os.path.join(tmp, "paper.pdf")
            with open(pdf_path, "wb") as f:
                f.write(b"%PDF-1.7 paper")

            calls = []

            def fake_urlopen(req, **kwargs):
                calls.append((req.full_url, req.get_method(), kwargs.get("require_https")))
                if req.full_url.endswith("/device/new"):
                    return _DummyHTTPResponse(b"dev_val_1")
                if req.full_url.endswith("/user/new"):
                    return _DummyHTTPResponse(b"usr_val_1")
                return _DummyHTTPResponse(b'{"id":"doc1"}')

            with mock.patch("core.remarkable_driver.safe_urlopen", side_effect=fake_urlopen):
                token = register_remarkable_cloud_device(
                    "abcd1234",
                    auth_url="https://cloud.example.test",
                )
                self.assertEqual(token, "dev_val_1")
                res = sync_to_remarkable_cloud(
                    [pdf_path],
                    device_token=token,
                    auth_url="https://cloud.example.test",
                    sync_url="https://sync.example.test",
                )
            self.assertEqual(res["copied"], ["paper.pdf"])
            self.assertTrue(all(req_https is True for _, _, req_https in calls))

    def test_unified_dispatcher_dry_run(self):
        with tempfile.TemporaryDirectory() as tmp:
            pdf_path = os.path.join(tmp, "doc.pdf")
            with open(pdf_path, "wb") as f:
                f.write(b"%PDF-1.4")
            res = sync_books_to_remarkable(
                tmp,
                settings={"remarkable_transport": "usb_web", "remarkable_host": REMARKABLE_DEFAULT_HOST},
                dry_run=True,
            )
            self.assertEqual(res["copied"], ["doc.pdf"])
            self.assertTrue(res["dry_run"])

    def test_usb_web_inspect_recursive_and_download(self):
        from core.remarkable_driver import (
            download_remarkable_usb_web_book,
            inspect_remarkable_reader,
        )

        root_items = [
            {
                "ID": "doc-1",
                "Type": "DocumentType",
                "VissibleName": "Война и мир",
                "fileType": "epub",
                "ModifiedClient": "2026-12-10T12:00:00Z",
            },
            {
                "ID": "note-1",
                "Type": "DocumentType",
                "VissibleName": "Quick sheets",
                "fileType": "notebook",
            },
            {
                "ID": "dir-1",
                "Type": "CollectionType",
                "VissibleName": "Фантастика",
            },
        ]
        sub_items = [
            {
                "ID": "doc-2",
                "Type": "DocumentType",
                "VissibleName": "Дюна.pdf",
                "fileType": "pdf",
                "ModifiedClient": "1734000000000",
            },
        ]

        class _ChunkResp:
            def __init__(self, payload: bytes, status: int = 200):
                self._payload = payload
                self._pos = 0
                self.status = status

            def read(self, n: int = -1) -> bytes:
                if n < 0:
                    data = self._payload[self._pos:]
                    self._pos = len(self._payload)
                    return data
                data = self._payload[self._pos:self._pos + n]
                self._pos += len(data)
                return data

            def __enter__(self):
                return self

            def __exit__(self, exc_type, exc, tb):
                return False

        def fake_urlopen(req, **kwargs):
            url = req.full_url
            if url.endswith("/documents/"):
                return _ChunkResp(json.dumps(root_items).encode("utf-8"))
            if url.endswith("/documents/dir-1"):
                return _ChunkResp(json.dumps(sub_items).encode("utf-8"))
            if url.endswith("/download/doc-2/placeholder"):
                return _ChunkResp(b"%PDF-1.7 dune content")
            raise AssertionError(f"Unexpected URL: {url}")

        with mock.patch("core.remarkable_driver.safe_urlopen", side_effect=fake_urlopen):
            dev_info, books = inspect_remarkable_reader(
                "Paper Pro",
                "usb:04b3:4001:RM",
                settings={"remarkable_transport": "usb_web", "remarkable_host": REMARKABLE_DEFAULT_HOST},
            )
            self.assertEqual(dev_info.friendly_name, "Paper Pro")
            self.assertEqual(len(books), 2)
            by_id = {b.entry.object_id: b for b in books}
            self.assertNotIn("note-1", by_id)
            self.assertEqual(by_id["doc-1"].entry.path, "Война и мир")
            self.assertEqual(by_id["doc-1"].entry.extension, ".epub")
            self.assertEqual(by_id["doc-2"].entry.path, "Фантастика/Дюна.pdf")
            self.assertEqual(by_id["doc-2"].entry.extension, ".pdf")
            self.assertEqual(by_id["doc-2"].entry.modified_ts, 1734000000)

            with tempfile.TemporaryDirectory() as tmp:
                out_fp = os.path.join(tmp, "dune.pdf")
                saved = download_remarkable_usb_web_book("doc-2", out_fp, host=REMARKABLE_DEFAULT_HOST)
                self.assertEqual(saved, os.path.abspath(out_fp))
                with open(out_fp, "rb") as fh:
                    self.assertEqual(fh.read(), b"%PDF-1.7 dune content")

        with self.assertRaises(RuntimeError):
            inspect_remarkable_reader(
                "Paper Pro",
                "usb:04b3:4001:RM",
                settings={"remarkable_transport": "cloud", "remarkable_host": REMARKABLE_DEFAULT_HOST},
            )


if __name__ == "__main__":
    unittest.main()
