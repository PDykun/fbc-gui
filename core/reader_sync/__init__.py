"""Headless-подсистема обратной синхронизации с ридеров (Two-Way Sync)."""

from core.reader_sync.kobo_reader import read_kobo_reading_state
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

__all__ = [
    "DeviceHighlightRecord",
    "DeviceReadingRecord",
    "DeviceSyncSnapshot",
    "PlannedBookUpdate",
    "ReverseSyncPlan",
    "ReverseSyncResult",
    "apply_reverse_sync_plan",
    "build_reverse_sync_plan",
    "match_device_record",
    "read_kobo_reading_state",
]
