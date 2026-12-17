"""Автоопределение доступных источников обратной синхронизации на ридере."""

from __future__ import annotations

from core.kobo_db import find_kobo_sqlite_path
from core.reader_sync.kindle_clippings import (
    find_kindle_clippings_path,
    read_kindle_clippings,
)
from core.reader_sync.kobo_reader import read_kobo_reading_state
from core.reader_sync.koreader_sdr import (
    find_koreader_sdr_files,
    read_koreader_sdr_state,
)
from core.reader_sync.matcher import build_reverse_sync_plan
from core.reader_sync.models import DeviceSyncSnapshot, ReverseSyncPlan


def read_folder_reading_state(
    target_dir: str,
    *,
    device_name: str = "",
    cancel_event=None,
) -> list[DeviceSyncSnapshot]:
    """Автоматически находит и читает все поддерживаемые источники на USB-томе (Kobo, Kindle, KOReader).

    Поднимает ``FileNotFoundError``, если ни один источник на томе не найден.
    """
    snapshots: list[DeviceSyncSnapshot] = []

    _kobo_root, kobo_db = find_kobo_sqlite_path(target_dir)
    if kobo_db:
        snapshots.append(
            read_kobo_reading_state(target_dir, device_name=device_name or "Kobo")
        )

    _kindle_root, clippings_fp = find_kindle_clippings_path(target_dir)
    if clippings_fp:
        snapshots.append(
            read_kindle_clippings(target_dir, device_name=device_name or "Kindle")
        )

    if cancel_event is None or not cancel_event.is_set():
        sdr_files = find_koreader_sdr_files(target_dir)
        if sdr_files:
            snapshots.append(
                read_koreader_sdr_state(
                    target_dir,
                    device_name=device_name or "KOReader",
                    cancel_event=cancel_event,
                )
            )

    if not snapshots:
        raise FileNotFoundError(
            f"No supported reading state found in {target_dir!r} (KoboReader.sqlite, My Clippings.txt, or KOReader .sdr)"
        )
    return snapshots


def build_combined_reverse_sync_plan(
    snapshots: list[DeviceSyncSnapshot],
    user_state,
    *,
    inpx_index=None,
    online_catalog=None,
    conflict_policy: str = "newest",
) -> ReverseSyncPlan:
    """Строит объединённый ``ReverseSyncPlan`` по одному или нескольким снимкам устройства."""
    if not snapshots:
        raise ValueError("snapshots must not be empty")
    if len(snapshots) == 1:
        return build_reverse_sync_plan(
            snapshots[0],
            user_state,
            inpx_index=inpx_index,
            online_catalog=online_catalog,
            conflict_policy=conflict_policy,
        )

    plans = [
        build_reverse_sync_plan(
            snap,
            user_state,
            inpx_index=inpx_index,
            online_catalog=online_catalog,
            conflict_policy=conflict_policy,
        )
        for snap in snapshots
    ]
    all_updates = tuple(u for p in plans for u in p.updates)
    all_warnings = tuple(w for p in plans for w in p.warnings)
    primary = plans[0]
    return ReverseSyncPlan(
        device_family=primary.device_family,
        device_id=primary.device_id,
        device_name=primary.device_name,
        source_path=primary.source_path,
        conflict_policy=conflict_policy,
        updates=all_updates,
        total_device_books=sum(p.total_device_books for p in plans),
        total_device_highlights=sum(p.total_device_highlights for p in plans),
        warnings=all_warnings,
    )
