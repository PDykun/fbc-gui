"""Тонкий фасад нативного драйвера доставки книг на reMarkable (совместимость импортов и патчей)."""

from __future__ import annotations

import shutil as shutil

from core.remarkable import (
    _SAFE_HOST_RE as _SAFE_HOST_RE,
)
from core.remarkable import (
    _SAFE_USER_RE as _SAFE_USER_RE,
)
from core.remarkable import (
    _SAFE_UUID_RE as _SAFE_UUID_RE,
)
from core.remarkable import (
    _SFTP_LS_LINE_RE as _SFTP_LS_LINE_RE,
)
from core.remarkable import (
    REMARKABLE_BOOK_EXTENSIONS as REMARKABLE_BOOK_EXTENSIONS,
)
from core.remarkable import (
    REMARKABLE_DEFAULT_HOST as REMARKABLE_DEFAULT_HOST,
)
from core.remarkable import (
    REMARKABLE_TRANSPORTS as REMARKABLE_TRANSPORTS,
)
from core.remarkable import (
    REMARKABLE_XOCHITL_REL_DIR as REMARKABLE_XOCHITL_REL_DIR,
)
from core.remarkable import (
    _build_xochitl_bundle as _build_xochitl_bundle,
)
from core.remarkable import (
    _fetch_remarkable_usb_web_folder as _fetch_remarkable_usb_web_folder,
)
from core.remarkable import (
    _fetch_remarkable_user_token as _fetch_remarkable_user_token,
)
from core.remarkable import (
    _guess_book_mime as _guess_book_mime,
)
from core.remarkable import (
    _inspect_remarkable_ssh_catalog as _inspect_remarkable_ssh_catalog,
)
from core.remarkable import (
    _normalize_cloud_base_url as _normalize_cloud_base_url,
)
from core.remarkable import (
    _parse_df_k_output as _parse_df_k_output,
)
from core.remarkable import (
    _parse_remarkable_modified_ts as _parse_remarkable_modified_ts,
)
from core.remarkable import (
    _parse_ssh_port as _parse_ssh_port,
)
from core.remarkable import (
    _resolve_ssh_conn as _resolve_ssh_conn,
)
from core.remarkable import (
    _run_remarkable_sftp_batch as _run_remarkable_sftp_batch,
)
from core.remarkable import (
    _run_remarkable_ssh_cmd as _run_remarkable_ssh_cmd,
)
from core.remarkable import (
    _run_subprocess_cancellable as _run_subprocess_cancellable,
)
from core.remarkable import (
    _subprocess_creationflags as _subprocess_creationflags,
)
from core.remarkable import (
    _update_remarkable_metadata_ssh as _update_remarkable_metadata_ssh,
)
from core.remarkable import (
    _validate_host as _validate_host,
)
from core.remarkable import (
    _validate_ssh_user as _validate_ssh_user,
)
from core.remarkable import (
    _validate_xochitl_uuid as _validate_xochitl_uuid,
)
from core.remarkable import (
    create_remarkable_folder_ssh as create_remarkable_folder_ssh,
)
from core.remarkable import (
    delete_remarkable_items_ssh as delete_remarkable_items_ssh,
)
from core.remarkable import (
    download_remarkable_ssh_book as download_remarkable_ssh_book,
)
from core.remarkable import (
    download_remarkable_usb_web_book as download_remarkable_usb_web_book,
)
from core.remarkable import (
    get_remarkable_storage_ssh as get_remarkable_storage_ssh,
)
from core.remarkable import (
    inspect_remarkable_catalog as inspect_remarkable_catalog,
)
from core.remarkable import (
    inspect_remarkable_reader as inspect_remarkable_reader,
)
from core.remarkable import (
    logger as logger,
)
from core.remarkable import (
    move_remarkable_items_ssh as move_remarkable_items_ssh,
)
from core.remarkable import (
    register_remarkable_cloud_device as register_remarkable_cloud_device,
)
from core.remarkable import (
    rename_remarkable_item_ssh as rename_remarkable_item_ssh,
)
from core.remarkable import (
    restart_remarkable_xochitl_ssh as restart_remarkable_xochitl_ssh,
)
from core.remarkable import (
    restore_remarkable_items_ssh as restore_remarkable_items_ssh,
)
from core.remarkable import (
    sync_books_to_remarkable as sync_books_to_remarkable,
)
from core.remarkable import (
    sync_to_remarkable_cloud as sync_to_remarkable_cloud,
)
from core.remarkable import (
    sync_to_remarkable_ssh as sync_to_remarkable_ssh,
)
from core.remarkable import (
    sync_to_remarkable_usb_web as sync_to_remarkable_usb_web,
)
from core.remarkable import (
    test_remarkable_connection as test_remarkable_connection,
)
from core.updater import safe_urlopen as safe_urlopen
