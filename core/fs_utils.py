"""Filesystem helpers with cross-platform atomic replacement safeguards."""

from __future__ import annotations

import os
import time
from os import PathLike

_RETRYABLE_WINERRORS = frozenset({5, 32})


def _is_retryable_replace_error(exc: BaseException) -> bool:
    """Return True for transient Windows file-lock errors during os.replace()."""
    if isinstance(exc, PermissionError):
        return True
    if isinstance(exc, OSError) and getattr(exc, "winerror", None) in _RETRYABLE_WINERRORS:
        return True
    return False


def atomic_replace(
    src: str | PathLike[str],
    dst: str | PathLike[str],
    *,
    max_attempts: int = 6,
    base_delay: float = 0.05,
    max_delay: float = 0.5,
) -> None:
    """Atomically replace ``dst`` with ``src``, retrying transient Windows locks.

    On Windows, antivirus scanners, Windows Search indexing, or briefly lingering
    readers can raise ``PermissionError`` (WinError 5 / WinError 32) on
    ``os.replace()``. Retrying with a short exponential backoff resolves transient
    locks without masking real I/O errors.
    """
    attempts = max(1, int(max_attempts))
    for attempt in range(attempts):
        try:
            os.replace(src, dst)
            return
        except OSError as exc:
            if not _is_retryable_replace_error(exc) or attempt >= attempts - 1:
                raise
            delay = min(max_delay, base_delay * (2**attempt))
            if delay > 0:
                time.sleep(delay)
