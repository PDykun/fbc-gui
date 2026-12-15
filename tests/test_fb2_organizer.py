import errno
import ntpath
import os
import tempfile
import unittest
from unittest.mock import patch

from core.fb2.organizer import execute_organize_fb2_plan, plan_organize_fb2_files
from core.fs_utils import (
    WIN_SAFE_PATH_LIMIT,
    fit_windows_path,
    prepare_windows_io_path,
    to_win_extended_path,
)


class TestFb2OrganizerWindowsMaxPath(unittest.TestCase):
    def test_plan_organize_truncates_nested_paths_within_windows_max_path_preserving_compound_ext(self):
        with tempfile.TemporaryDirectory() as td:
            src1 = os.path.join(td, "book1.fb2.zip")
            src2 = os.path.join(td, "book2.fb2.zip")
            for p in (src1, src2):
                with open(p, "wb") as fh:
                    fh.write(b"PK")

            deep_root = os.path.join(td, "library_root_" + "a" * 55, "sub_" + "b" * 55)
            os.makedirs(deep_root, exist_ok=True)
            items = [
                {
                    "item_id": "1",
                    "path": src1,
                    "display_name": "book1.fb2.zip",
                    "meta": {
                        "last": "ОченьДлиннаяФамилияАвтора" * 3,
                        "first": "Имя",
                        "series": "ОченьДлинноеНазваниеСерииКниг" * 3,
                        "num": "1",
                        "title": "ОченьДлинноеНазваниеКнигиСМножествомСлов" * 3,
                    },
                },
                {
                    "item_id": "2",
                    "path": src2,
                    "display_name": "book2.fb2.zip",
                    "meta": {
                        "last": "ОченьДлиннаяФамилияАвтора" * 3,
                        "first": "Имя",
                        "series": "ОченьДлинноеНазваниеСерииКниг" * 3,
                        "num": "1",
                        "title": "ОченьДлинноеНазваниеКнигиСМножествомСлов" * 3,
                    },
                },
            ]

            with patch("core.fs_utils.sys.platform", "win32"):
                plan = plan_organize_fb2_files(items, deep_root, pattern_mode="author_series")

            self.assertEqual(len(plan), 2)
            for entry in plan:
                self.assertLessEqual(len(entry["dst_path"]), WIN_SAFE_PATH_LIMIT)
                self.assertTrue(entry["dst_path"].endswith(".fb2.zip"), entry["dst_path"])
            self.assertNotEqual(plan[0]["dst_path"], plan[1]["dst_path"])
            self.assertTrue(plan[1]["dst_path"].endswith(" (2).fb2.zip"))

    def test_extended_length_prefix_and_error_when_cannot_fit_windows_max_path(self):
        long_local = "C:\\Users\\Reader\\" + ("VeryLongFolderName\\" * 15) + "book.fb2.zip"
        self.assertGreater(len(long_local), WIN_SAFE_PATH_LIMIT)
        self.assertEqual(
            to_win_extended_path(long_local, platform_name="win32"),
            "\\\\?\\" + long_local,
        )
        self.assertEqual(
            prepare_windows_io_path(long_local, platform_name="win32"),
            "\\\\?\\" + long_local,
        )

        long_unc = "\\\\fileserver\\books\\" + ("NestedDir\\" * 26) + "book.fb2"
        self.assertEqual(
            prepare_windows_io_path(long_unc, platform_name="win32"),
            "\\\\?\\UNC\\fileserver\\books\\" + ("NestedDir\\" * 26) + "book.fb2",
        )

        # Путь в пространстве устройств (\\.\), к которому невозможно применить \\?\, должен падать до записи
        long_non_local = "\\\\.\\device\\" + ("nested\\" * 40) + "book.fb2"
        with self.assertRaises(OSError) as ctx:
            prepare_windows_io_path(long_non_local, platform_name="win32")
        self.assertEqual(ctx.exception.errno, errno.ENAMETOOLONG)

        # Усечение не должно превращать имя файла в зарезервированное имя Windows (CON, AUX...)
        _, stem, _ = fit_windows_path(
            "C:\\" + "x" * 235,
            (),
            "CON" + "a" * 30,
            ".fb2",
            max_path=245,
            min_stem_len=3,
            platform_name="win32",
        )
        self.assertNotEqual(stem.upper(), "CON")

    def test_execute_organize_applies_extended_prefix_on_ultra_long_windows_root_or_reports_error(self):
        ultra_root = "C:\\" + ("a" * 60 + "\\") * 4  # > 240 chars
        src_win = "C:\\books\\source.fb2"
        dst_win = ultra_root + "Author\\book.fb2"
        plan_win = [
            {
                "src_path": src_win,
                "dst_path": dst_win,
                "dest_root": ultra_root,
                "display_name": "source.fb2",
            }
        ]
        copied = []
        created_dirs = []
        with (
            patch("core.fs_utils.sys.platform", "win32"),
            patch("core.fb2.organizer.os.path.abspath", side_effect=lambda p: p),
            patch("core.fb2.organizer.os.path.dirname", side_effect=ntpath.dirname),
            patch("core.fb2.organizer.os.path.commonpath", return_value=ultra_root),
            patch("core.fb2.organizer.os.path.exists", return_value=False),
            patch("core.fb2.organizer.os.makedirs", side_effect=lambda d, exist_ok=True: created_dirs.append(d)),
            patch("core.fb2.organizer.shutil.copy2", side_effect=lambda s, d: copied.append((s, d))),
        ):
            count, errors, _ = execute_organize_fb2_plan(plan_win, copy_mode=True)

        self.assertEqual(count, 1)
        self.assertEqual(errors, [])
        self.assertEqual(len(created_dirs), 1)
        self.assertTrue(created_dirs[0].startswith("\\\\?\\C:\\"))
        self.assertEqual(len(copied), 1)
        self.assertTrue(copied[0][1].startswith("\\\\?\\C:\\"))

        # Если применить \\?\ невозможно (device-путь \\.\), ошибка возвращается до shutil.copy2
        non_win_root = r"\\.\device"
        src_posix = r"\\.\device\src.fb2"
        huge_posix_dir = non_win_root + "\\" + "\\".join(["d" * 45] * 6)
        dst_posix = huge_posix_dir + "\\book.fb2"
        plan_err = [
            {
                "src_path": src_posix,
                "dst_path": dst_posix,
                "dest_root": non_win_root,
                "display_name": "src.fb2",
            }
        ]
        with (
            patch("core.fs_utils.sys.platform", "win32"),
            patch("core.fb2.organizer.os.path.abspath", side_effect=lambda p: p),
            patch("core.fb2.organizer.os.path.dirname", side_effect=ntpath.dirname),
            patch("core.fb2.organizer.os.path.commonpath", return_value=non_win_root),
            patch("core.fb2.organizer.shutil.copy2") as mock_copy,
        ):
            count_err, errors_err, _ = execute_organize_fb2_plan(plan_err, copy_mode=True)
        self.assertEqual(count_err, 0)
        self.assertEqual(len(errors_err), 1)
        self.assertIn("MAX_PATH", errors_err[0][1])
        mock_copy.assert_not_called()


if __name__ == "__main__":
    unittest.main()
