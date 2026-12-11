"""Headless unit-тесты для core/queue_services.py (без PyQt6 и QApplication)."""

from __future__ import annotations

import os
import tempfile
import unittest
from unittest.mock import patch

from core.queue_models import (
    CleanerRulesPaths,
    CleanSummary,
    CleanTargetAction,
    InspectorCleanRequest,
)
from core.queue_services import (
    apply_batch_clean_payload,
    build_autonumber_changes,
    build_batch_edit_changes,
    build_inspector_queue_clean_change,
    build_library_meta_changes,
    build_omnibus_default_path,
    build_reload_meta_changes_from_parsed,
    build_reset_clean_change,
    can_apply_library_meta,
    can_reload_meta_from_file,
    collect_common_batch_meta,
    read_missing_file_metadata_batch,
    run_inspector_clean_pipeline,
    split_reload_meta_targets,
)


def _book(
    *,
    path: str = "/books/demo.fb2",
    title: str = "Book",
    last: str = "Author",
    series: str = "Series",
    num: str = "1",
    genres: list[str] | None = None,
    orig_meta: dict | None = None,
    library_meta: dict | None = None,
    meta_source: str = "file",
    clean_summary: dict | None = None,
    content_modified: bool = False,
    cleaned_xml_path: str = "",
) -> dict:
    meta = {
        "last": last,
        "first": "A",
        "mid": "",
        "series": series,
        "num": num,
        "title": title,
        "lang": "ru",
        "genres": list(genres) if genres is not None else ["sf"],
    }
    data: dict = {
        "path": path,
        "archive_entry": None,
        "source_key": path,
        "display_name": os.path.basename(path),
        "source_format": "fb2",
        "meta": meta,
        "meta_source": meta_source,
        "cover_bytes": None,
        "cover_mime": None,
        "cover_modified": False,
        "warnings": [],
        "cleaned_xml_path": cleaned_xml_path,
        "content_modified": content_modified,
        "clean_summary": clean_summary,
    }
    if orig_meta is not None:
        data["orig_meta"] = dict(orig_meta)
    if library_meta is not None:
        data["library_meta"] = dict(library_meta)
    return data


class TestQueueBatchAndMetaServices(unittest.TestCase):
    def test_collect_common_batch_meta(self):
        files_data = {
            "1": _book(last="Tolkien", series="LOTR", title="Book 1"),
            "2": _book(last="Tolkien", series="Hobbit", title="Book 2"),
        }
        common = collect_common_batch_meta(files_data, ["1", "2"])
        self.assertEqual(common["last"], "Tolkien")
        self.assertEqual(common["series"], "")
        self.assertEqual(common["lang"], "ru")

    def test_build_batch_edit_changes_updates_fields_and_genres(self):
        files_data = {
            "1": _book(last="Old", genres=["sf", "adventure"]),
            "2": _book(last="New", genres=["sf"]),
        }
        changes = build_batch_edit_changes(
            files_data,
            ["1", "2"],
            {"last": "New"},
            genre_op=("add", ["fantasy"]),
        )
        self.assertEqual(len(changes), 2)
        self.assertEqual(changes[0].after.meta["last"], "New")
        self.assertEqual(changes[0].after.meta["genres"], ["sf", "adventure", "fantasy"])
        self.assertEqual(changes[1].after.meta["genres"], ["sf", "fantasy"])

        # Remove genre
        rem = build_batch_edit_changes(files_data, ["1"], {}, genre_op=("remove", ["adventure"]))
        self.assertEqual(len(rem), 1)
        self.assertEqual(rem[0].after.meta["genres"], ["sf"])

        # Replace genre + skip unchanged
        rep = build_batch_edit_changes(files_data, ["2"], {}, genre_op=("replace", ["sf"]))
        self.assertEqual(rep, [])

    def test_build_autonumber_changes_skips_already_numbered(self):
        files_data = {
            "1": _book(num="1"),
            "2": _book(num="5"),
            "3": _book(num=""),
        }
        changes = build_autonumber_changes(files_data, ["1", "2", "3"])
        self.assertEqual([c.item_id for c in changes], ["2", "3"])
        self.assertEqual([c.after.meta["num"] for c in changes], ["2", "3"])

    def test_library_meta_checks_and_changes(self):
        orig = {"last": "FileAuth", "first": "A", "mid": "", "series": "", "num": "", "title": "FileTitle"}
        lib = {"last": "LibAuth", "first": "A", "mid": "", "series": "LibSer", "num": "2", "title": "LibTitle"}
        files_data = {
            "1": _book(last="FileAuth", title="FileTitle", orig_meta=orig, library_meta=lib),
            "2": _book(last="Solo", title="NoLib"),
        }
        self.assertTrue(can_apply_library_meta(files_data, ["1", "2"]))
        self.assertFalse(can_apply_library_meta(files_data, ["2"]))

        changes = build_library_meta_changes(files_data, ["1", "2"])
        self.assertEqual(len(changes), 1)
        self.assertEqual(changes[0].item_id, "1")
        self.assertEqual(changes[0].after.meta["title"], "LibTitle")
        self.assertEqual(changes[0].after.meta_source, "library")

    def test_split_reload_meta_and_background_read(self):
        orig = {"last": "OrigAuth", "first": "A", "mid": "", "series": "", "num": "", "title": "OrigTitle"}
        files_data = {
            "1": _book(last="Edited", title="Edited", orig_meta=orig, meta_source="library"),
            "2": _book(last="NoOrig", title="NoOrig"),
        }
        self.assertTrue(can_reload_meta_from_file(files_data, ["1"]))
        self.assertFalse(can_reload_meta_from_file(files_data, ["2"]))

        immediate, bg_targets = split_reload_meta_targets(files_data, ["1", "2"])
        self.assertEqual(len(immediate), 1)
        self.assertEqual(immediate[0].item_id, "1")
        self.assertEqual(immediate[0].after.meta["title"], "OrigTitle")
        self.assertEqual(immediate[0].after.meta_source, "file")
        self.assertEqual([iid for iid, _ in bg_targets], ["2"])

        with (
            patch("core.queue_services.get_book_xml", return_value=b"<FictionBook/>"),
            patch("core.queue_services.parse_metadata", return_value={"title": "ParsedTitle", "last": "ParsedAuth"}),
        ):
            parsed = read_missing_file_metadata_batch(bg_targets)
        self.assertEqual(len(parsed), 1)
        bg_changes = build_reload_meta_changes_from_parsed(files_data, parsed)
        self.assertEqual(len(bg_changes), 1)
        self.assertEqual(bg_changes[0].item_id, "2")
        self.assertEqual(bg_changes[0].after.meta["title"], "ParsedTitle")

    def test_build_omnibus_default_path_sanitizes_invalid_chars(self):
        items = [_book(path="/books/ch1.fb2", series='Bad:Name/With*Chars?')]
        out = build_omnibus_default_path(items, "Омнибус")
        self.assertEqual(out, os.path.join(os.path.abspath("/books"), "BadNameWithChars (Омнибус).fb2"))


class TestQueueCleanerServices(unittest.TestCase):
    def test_build_reset_clean_and_inspector_queue_clean_change(self):
        live = _book(
            cleaned_xml_path="/tmp/ovl.fb2",
            content_modified=True,
            clean_summary={"total_removed": 3, "removed_orphan_binaries": 1},
        )
        reset_ch = build_reset_clean_change("1", live)
        self.assertIsNotNone(reset_ch)
        self.assertFalse(reset_ch.after.content_modified)
        self.assertEqual(reset_ch.after.cleaned_xml_path, "")
        self.assertIsNone(reset_ch.after.clean_summary)

        queued_ch = build_inspector_queue_clean_change(
            "1",
            live,
            overlay_path="/tmp/ovl2.fb2",
            stats={"total_removed": 4, "removed_orphan_binaries": 2},
        )
        self.assertEqual(queued_ch.after.cleaned_xml_path, "/tmp/ovl2.fb2")
        self.assertEqual(queued_ch.after.clean_summary, CleanSummary(total_removed=7, removed_orphan_binaries=3))

    def test_run_inspector_clean_pipeline_queue_and_export(self):
        snap = _book()
        sample_xml = b'<?xml version="1.0" encoding="utf-8"?><FictionBook><body/></FictionBook>'

        req_queue = InspectorCleanRequest(
            item_id="1",
            action=CleanTargetAction.APPLY_QUEUE,
            selected_match_ids=(),
            revision=2,
        )
        with (
            patch("core.queue_services.get_book_xml", return_value=sample_xml),
            patch("core.queue_services.write_session_cleaned_fb2", return_value="/tmp/s1_r2.fb2") as mock_write,
        ):
            res = run_inspector_clean_pipeline(
                snap,
                req_queue,
                rules_paths=CleanerRulesPaths(bundled_path=None, user_path=None),
                lang="ru",
            )
        mock_write.assert_called_once_with(sample_xml, item_id="1", revision=2)
        self.assertEqual(res["action"], "apply_queue")
        self.assertEqual(res["overlay_path"], "/tmp/s1_r2.fb2")
        self.assertEqual(res["rev"], 2)

        with tempfile.TemporaryDirectory() as tmpdir:
            export_fp = os.path.join(tmpdir, "out_cleaned.fb2")
            req_export = InspectorCleanRequest(
                item_id="1",
                action=CleanTargetAction.EXPORT_FB2,
                export_dest=export_fp,
            )
            with patch("core.queue_services.get_book_xml", return_value=sample_xml):
                res_exp = run_inspector_clean_pipeline(
                    snap,
                    req_export,
                    rules_paths=CleanerRulesPaths(bundled_path=None, user_path=None),
                )
            self.assertEqual(res_exp["action"], "export_fb2")
            self.assertTrue(os.path.isfile(res_exp["export_path"]))

    def test_apply_batch_clean_payload_handles_queue_and_source_modes(self):
        files_data = {
            "1": _book(clean_summary={"total_removed": 1, "removed_orphan_binaries": 0}),
            "2": _book(),
        }
        files_data["2"]["converted_outputs"] = ["/out/old.epub"]
        payload = {
            "cleaned_items": [
                {
                    "item_id": "1",
                    "action": "apply_queue",
                    "rev": 3,
                    "overlay_path": "/tmp/ovl_1_3.fb2",
                    "stats": {"total_removed": 5, "removed_orphan_binaries": 2},
                },
                {
                    "item_id": "2",
                    "action": "save_source",
                    "updates": {"warnings": [], "content_modified": False},
                    "stats": {"total_removed": 2, "removed_orphan_binaries": 0},
                },
            ],
            "skipped_clean": 1,
            "errors": [("bad.fb2", "corrupt")],
            "total_removed": 7,
            "total_orphans": 2,
            "save_to_source": False,
        }
        summary = apply_batch_clean_payload(files_data, payload)
        self.assertEqual(summary.cleaned_count, 2)
        self.assertEqual(len(summary.queue_changes), 1)
        self.assertEqual(summary.queue_changes[0].after.clean_summary, CleanSummary(7 - 1, 2))
        self.assertEqual(files_data["1"]["_clean_rev"], 3)
        self.assertEqual(summary.source_updated_ids, ("2",))
        self.assertEqual(files_data["2"]["converted_outputs"], [])
        self.assertEqual(summary.errors, (("bad.fb2", "corrupt"),))


if __name__ == "__main__":
    unittest.main()
