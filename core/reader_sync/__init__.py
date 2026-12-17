"""Headless-подсистема обратной синхронизации с ридеров (Two-Way Sync)."""

from core.reader_sync.dispatcher import (
    build_combined_reverse_sync_plan,
    read_folder_reading_state,
)
from core.reader_sync.kindle_clippings import (
    find_kindle_clippings_path,
    parse_kindle_clippings_text,
    read_kindle_clippings,
    read_kindle_clippings_from_mtp,
)
from core.reader_sync.kobo_reader import read_kobo_reading_state
from core.reader_sync.koreader_sdr import (
    find_koreader_sdr_files,
    parse_koreader_metadata_lua,
    parse_lua_table,
    read_koreader_sdr_state,
)
from core.reader_sync.markdown_export import (
    MARKER_END,
    MARKER_START,
    MarkdownExportOptions,
    MarkdownExportResult,
    build_safe_markdown_filename,
    export_all_highlights_to_folder,
    export_book_highlights_to_file,
    merge_markdown_with_existing,
    render_book_highlights_markdown,
)
from core.reader_sync.matcher import (
    apply_reverse_sync_plan,
    build_reverse_sync_plan,
    match_device_record,
)
from core.reader_sync.models import (
    DeviceHighlightRecord,
    DeviceReadingRecord,
    DeviceSyncSnapshot,
    PlannedBookUpdate,
    ReverseSyncPlan,
    ReverseSyncResult,
)
from core.reader_sync.remarkable_reader import (
    parse_remarkable_xochitl_dir,
    read_remarkable_ssh_reading_state,
)

__all__ = [
    "MARKER_END",
    "MARKER_START",
    "DeviceHighlightRecord",
    "DeviceReadingRecord",
    "DeviceSyncSnapshot",
    "MarkdownExportOptions",
    "MarkdownExportResult",
    "PlannedBookUpdate",
    "ReverseSyncPlan",
    "ReverseSyncResult",
    "apply_reverse_sync_plan",
    "build_combined_reverse_sync_plan",
    "build_reverse_sync_plan",
    "build_safe_markdown_filename",
    "export_all_highlights_to_folder",
    "export_book_highlights_to_file",
    "find_kindle_clippings_path",
    "find_koreader_sdr_files",
    "match_device_record",
    "merge_markdown_with_existing",
    "parse_kindle_clippings_text",
    "parse_koreader_metadata_lua",
    "parse_lua_table",
    "parse_remarkable_xochitl_dir",
    "read_folder_reading_state",
    "read_kindle_clippings",
    "read_kindle_clippings_from_mtp",
    "read_kobo_reading_state",
    "read_koreader_sdr_state",
    "read_remarkable_ssh_reading_state",
    "render_book_highlights_markdown",
]
