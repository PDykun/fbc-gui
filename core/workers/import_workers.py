"""Фоновые воркеры импорта книг и индексации локальных INPX-библиотек."""

import copy
import os
import threading

from PyQt6.QtCore import QThread, pyqtSignal

from core.fb2_processor import (
    DEFAULT_LIBRARY_METADATA_POLICY,
    collect_book_paths,
    copy_meta_dict,
    detect_source_format,
    extract_cover_from_fb2,
    iter_fb2_from_file,
    load_book_xml,
    merge_library_metadata,
    normalize_library_metadata_policy,
    parse_metadata,
    quick_check_fb2,
)
from core.logger import get_logger

logger = get_logger("workers")


class FileImportWorker(QThread):
    """Фоновый поток сканирования папок/архивов и разбора метаданных FB2 без хранения сырого XML в памяти."""

    progress = pyqtSignal(int, int, str)
    finished_import = pyqtSignal(list, bool, list)

    def __init__(
        self,
        filepaths,
        existing_keys=None,
        parent=None,
        explicit_entries=None,
        library_metadata_policy=DEFAULT_LIBRARY_METADATA_POLICY,
        pdf_import_mode="auto",
    ):
        super().__init__(parent)
        self.filepaths = list(filepaths or [])
        self.explicit_entries = list(explicit_entries or [])
        self.existing_keys = set(existing_keys or ())
        self.library_metadata_policy = normalize_library_metadata_policy(library_metadata_policy)
        self.pdf_import_mode = str(pdf_import_mode or "auto").strip().lower() or "auto"
        self.skipped_files = []

    def _build_book_entry(
        self,
        path,
        archive_entry,
        source_key,
        display_name,
        xml_bytes,
        from_library=False,
        library_meta=None,
    ):
        from core.fb2.xml_io import _parse_fb2_root_with_validity

        root, xml_valid_strict = _parse_fb2_root_with_validity(xml_bytes)
        file_meta = parse_metadata(xml_bytes, root=root)
        lib_meta_copy = copy.deepcopy(library_meta) if isinstance(library_meta, dict) and library_meta else None
        if lib_meta_copy:
            meta = merge_library_metadata(
                file_meta,
                lib_meta_copy,
                policy=self.library_metadata_policy,
            )
            meta_source = "library" if meta != file_meta else "file"
        else:
            meta = copy_meta_dict(file_meta)
            meta_source = "file"
        cover_bytes, cover_mime = extract_cover_from_fb2(xml_bytes, root=root)
        warnings = quick_check_fb2(
            xml_bytes,
            meta=meta,
            cover_bytes=cover_bytes,
            xml_valid_strict=xml_valid_strict,
        )
        src_fmt = detect_source_format(path, archive_entry)
        entry = {
            "path": path,
            "archive_entry": archive_entry,
            "source_key": source_key,
            "display_name": display_name,
            "source_format": src_fmt,
            "from_library": bool(from_library),
            "meta": meta,
            "orig_meta": copy_meta_dict(file_meta),
            "baseline_meta": copy_meta_dict(meta),
            "library_meta": lib_meta_copy,
            "meta_source": meta_source,
            "orig_cover_bytes": cover_bytes,
            "orig_cover_mime": cover_mime,
            "cover_bytes": cover_bytes,
            "cover_mime": cover_mime,
            "cover_modified": False,
            "warnings": warnings,
        }
        if src_fmt == "PDF":
            entry["is_comic"] = False
        return entry

    def _build_comic_book_entry(
        self,
        path,
        source_key,
        display_name,
        from_library=False,
        library_meta=None,
    ):
        from core.comic_importer import inspect_comic

        info = inspect_comic(path)
        file_meta = info["meta"]
        lib_meta_copy = copy.deepcopy(library_meta) if isinstance(library_meta, dict) and library_meta else None
        if lib_meta_copy:
            meta = merge_library_metadata(
                file_meta,
                lib_meta_copy,
                policy=self.library_metadata_policy,
            )
            meta_source = "library" if meta != file_meta else "file"
        else:
            meta = copy_meta_dict(file_meta)
            meta_source = "file"
        cover_bytes = info.get("cover_bytes")
        cover_mime = info.get("cover_mime")
        src_fmt = detect_source_format(path) or str(info.get("source_format") or "CBZ")
        return {
            "path": path,
            "archive_entry": None,
            "source_key": source_key,
            "display_name": display_name,
            "source_format": src_fmt,
            "is_comic": True,
            "comic_manga": str(info.get("manga") or ""),
            "page_count": int(info.get("page_count", 0) or 0),
            "from_library": bool(from_library),
            "meta": meta,
            "orig_meta": copy_meta_dict(file_meta),
            "baseline_meta": copy_meta_dict(meta),
            "library_meta": lib_meta_copy,
            "meta_source": meta_source,
            "orig_cover_bytes": cover_bytes,
            "orig_cover_mime": cover_mime,
            "cover_bytes": cover_bytes,
            "cover_mime": cover_mime,
            "cover_modified": False,
            "warnings": list(info.get("warnings") or ()),
        }

    def run(self):
        imported = []
        skipped = []
        cancelled = False
        seen_keys = set(self.existing_keys)

        from core.pdf_text_importer import is_comic_source_file

        if self.explicit_entries:
            import zipfile

            from core.fb2.xml_io import _read_zip_entry_limited

            total = len(self.explicit_entries)
            open_zips = {}
            try:
                for idx, item in enumerate(self.explicit_entries, start=1):
                    if self.isInterruptionRequested():
                        cancelled = True
                        break
                    path = item.get("path") or ""
                    archive_entry = item.get("archive_entry")
                    display_name = item.get("display_name") or os.path.basename(path)
                    source_key = f"{path}::{archive_entry}" if archive_entry else os.path.abspath(path)
                    self.progress.emit(idx, total, display_name)
                    if source_key in seen_keys:
                        continue
                    if archive_entry is None and is_comic_source_file(path, pdf_mode=self.pdf_import_mode):
                        try:
                            entry = self._build_comic_book_entry(
                                path,
                                source_key,
                                display_name,
                                from_library=bool(item.get("from_library", False)),
                                library_meta=item.get("library_meta"),
                            )
                        except Exception as e:
                            logger.warning("Не удалось импортировать комикс %s: %s", display_name, e)
                            skipped.append({"name": display_name, "reason": "parse_error", "detail": str(e)})
                            continue
                        seen_keys.add(source_key)
                        imported.append(entry)
                        continue
                    xml_bytes = None
                    err_detail = ""
                    if archive_entry is not None and path and os.path.isfile(path):
                        try:
                            zf = open_zips.get(path)
                            if zf is None:
                                zf = zipfile.ZipFile(path, "r")
                                open_zips[path] = zf
                            xml_bytes = _read_zip_entry_limited(zf, archive_entry)
                            if xml_bytes and str(archive_entry).lower().endswith(".fb3"):
                                from core.fb3_importer import fb3_bytes_to_fb2_bytes
                                xml_bytes = fb3_bytes_to_fb2_bytes(xml_bytes, source_name=os.path.basename(archive_entry))
                        except Exception as e:
                            logger.warning("Не удалось прочитать исходный FB2 %s (%s): %s", path, archive_entry, e)
                            xml_bytes = None
                            err_detail = str(e)
                    else:
                        xml_bytes = load_book_xml(path, archive_entry)
                    if not xml_bytes:
                        skipped.append({"name": display_name, "reason": "parse_error", "detail": err_detail})
                        continue
                    seen_keys.add(source_key)
                    imported.append(
                        self._build_book_entry(
                            path,
                            archive_entry,
                            source_key,
                            display_name,
                            xml_bytes,
                            from_library=bool(item.get("from_library", False)),
                            library_meta=item.get("library_meta"),
                        )
                    )
            finally:
                for zf in open_zips.values():
                    try:
                        zf.close()
                    except Exception:
                        pass
            self.skipped_files = list(skipped)
            self.finished_import.emit(imported, cancelled, skipped)
            return

        from core.epub_importer import EpubDrmError
        from core.fb3_importer import Fb3DrmError
        from core.mobi_importer import MobiDrmError

        resolved_paths = collect_book_paths(self.filepaths)
        total = len(resolved_paths)
        for idx, path in enumerate(resolved_paths, start=1):
            if self.isInterruptionRequested():
                cancelled = True
                break
            base_name = os.path.basename(path)
            self.progress.emit(idx, total, base_name)
            if is_comic_source_file(path, pdf_mode=self.pdf_import_mode):
                source_key = os.path.abspath(path)
                if source_key in seen_keys:
                    continue
                try:
                    entry = self._build_comic_book_entry(path, source_key, base_name)
                except Exception as e:
                    logger.warning("Не удалось импортировать комикс %s: %s", base_name, e)
                    skipped.append({"name": base_name, "reason": "parse_error", "detail": str(e)})
                    continue
                seen_keys.add(source_key)
                imported.append(entry)
                continue
            yielded_any = False
            had_error = False

            def _on_item_error(name, code, detail, _base=base_name):
                nonlocal had_error
                had_error = True
                skipped.append({
                    "name": name or _base,
                    "reason": code or "parse_error",
                    "detail": str(detail or ""),
                })

            try:
                for source_key, archive_entry, display_name, xml_bytes in iter_fb2_from_file(
                    path, on_error=_on_item_error
                ):
                    if self.isInterruptionRequested():
                        cancelled = True
                        break
                    yielded_any = True
                    if source_key in seen_keys or not xml_bytes:
                        continue
                    seen_keys.add(source_key)
                    imported.append(self._build_book_entry(path, archive_entry, source_key, display_name, xml_bytes))
            except (EpubDrmError, MobiDrmError, Fb3DrmError) as e:
                had_error = True
                logger.warning("Пропущена DRM-защищённая книга %s: %s", base_name, e)
                skipped.append({"name": base_name, "reason": "drm", "detail": str(e)})
            except Exception as e:
                had_error = True
                logger.warning("Не удалось импортировать файл %s: %s", base_name, e)
                skipped.append({"name": base_name, "reason": "parse_error", "detail": str(e)})
            if cancelled:
                break
            if not yielded_any and not had_error:
                skipped.append({"name": base_name, "reason": "parse_error", "detail": ""})

        self.skipped_files = list(skipped)
        self.finished_import.emit(imported, cancelled, skipped)


class InpxIndexWorker(QThread):
    """Фоновый поток индексации локального INPX-файла в SQLite FTS5."""

    progress = pyqtSignal(int, int, str)
    finished_index = pyqtSignal(bool, object, bool)

    def __init__(self, db_path, inpx_path, parent=None, *, compilations_path="", seven_zip_path=""):
        super().__init__(parent)
        self.db_path = db_path
        self.inpx_path = inpx_path
        self.compilations_path = str(compilations_path or "").strip()
        self.seven_zip_path = str(seven_zip_path or "").strip()
        self._cancel_event = threading.Event()

    def cancel(self):
        self._cancel_event.set()
        self.requestInterruption()

    def run(self):
        from core.inpx_library import InpxLibraryIndex

        index = None
        try:
            index = InpxLibraryIndex(self.db_path)
            info = index.build_index(
                self.inpx_path,
                progress_callback=lambda cur, tot, name: self.progress.emit(cur, tot, name),
                cancel_event=self._cancel_event,
                compilations_path=self.compilations_path,
                seven_zip_path=self.seven_zip_path,
            )
            self.finished_index.emit(True, info, False)
        except InterruptedError:
            self.finished_index.emit(False, "", True)
        except Exception as e:
            logger.error("Ошибка индексации INPX (%s): %s", self.inpx_path, e)
            self.finished_index.emit(False, str(e), False)
        finally:
            if index is not None:
                index.close()
