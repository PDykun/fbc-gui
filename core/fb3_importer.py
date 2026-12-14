"""Фасад встроенного импортёра FictionBook 3 (.fb3, OPC ZIP) -> FB2 2.1 XML."""

from __future__ import annotations

from core.epub_xml_utils import (
    _MAX_SINGLE_ENTRY_BYTES as _MAX_SINGLE_ENTRY_BYTES,
)
from core.epub_xml_utils import (
    _MAX_TOTAL_UNCOMPRESSED_BYTES as _MAX_TOTAL_UNCOMPRESSED_BYTES,
)
from core.epub_xml_utils import (
    _MAX_ZIP_ENTRIES as _MAX_ZIP_ENTRIES,
)
from core.fb3_builder import (
    _TABLE_ALLOWED_ATTRS as _TABLE_ALLOWED_ATTRS,
)
from core.fb3_builder import (
    _convert_fb3_zip as _convert_fb3_zip,
)
from core.fb3_builder import (
    _Fb3ToFb2Builder as _Fb3ToFb2Builder,
)
from core.fb3_builder import (
    fb3_bytes_to_fb2_bytes as fb3_bytes_to_fb2_bytes,
)
from core.fb3_builder import (
    fb3_file_to_fb2_bytes as fb3_file_to_fb2_bytes,
)
from core.fb3_opc import (
    _DRM_FILE_PATHS as _DRM_FILE_PATHS,
)
from core.fb3_opc import (
    Fb3DrmError as Fb3DrmError,
)
from core.fb3_opc import (
    Fb3Error as Fb3Error,
)
from core.fb3_opc import (
    _check_fb3_drm as _check_fb3_drm,
)
from core.fb3_opc import (
    _collect_sequence_el as _collect_sequence_el,
)
from core.fb3_opc import (
    _extract_fb3_meta_cover_from_zip as _extract_fb3_meta_cover_from_zip,
)
from core.fb3_opc import (
    _extract_person_tuple as _extract_person_tuple,
)
from core.fb3_opc import (
    _fb3_meta_to_standard_dict as _fb3_meta_to_standard_dict,
)
from core.fb3_opc import (
    _find_body_and_cover_paths as _find_body_and_cover_paths,
)
from core.fb3_opc import (
    _find_description_path as _find_description_path,
)
from core.fb3_opc import (
    _map_fb3_genres as _map_fb3_genres,
)
from core.fb3_opc import (
    _parse_fb3_description as _parse_fb3_description,
)
from core.fb3_opc import (
    _parse_opc_rels as _parse_opc_rels,
)
from core.fb3_opc import (
    _rels_path_for_part as _rels_path_for_part,
)
from core.fb3_opc import (
    _resolve_opc_target as _resolve_opc_target,
)
from core.fb3_opc import (
    _sanitize_fb2_id as _sanitize_fb2_id,
)
from core.fb3_opc import (
    extract_fb3_metadata_and_cover as extract_fb3_metadata_and_cover,
)

__all__ = [
    "Fb3DrmError",
    "Fb3Error",
    "extract_fb3_metadata_and_cover",
    "fb3_bytes_to_fb2_bytes",
    "fb3_file_to_fb2_bytes",
]
