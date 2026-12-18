#!/usr/bin/env python3
"""Headless CLI для FBC GUI (Linux / macOS / Windows, без зависимости от PyQt6).

Поддерживает пакетную конвертацию книг, автономный запуск Watch Folder,
встроенный LAN/OPDS-сервер и проверку подключений AI-провайдеров.
"""

from __future__ import annotations

import argparse
import os
import shutil
import signal
import sys
import tempfile
import threading

from core.ai import TTS_BITRATES, TTS_ENGINES, test_image_connection, test_llm_connection, test_tts_connection
from core.comic_converter import convert_comic_file
from core.comic_importer import inspect_comic
from core.comic_rar import convert_cbr_to_cbz, resolve_cbz_output_path
from core.config import (
    DEFAULT_OUTPUT_FORMAT,
    DEVICE_PROFILES,
    get_default_app_settings,
    load_app_settings,
    migrate_fbc_config_211,
    sync_settings_from_fbc_config,
)
from core.fb2_processor import (
    FORMAT_EXT_MAP,
    ConversionCancelledError,
    collect_book_paths,
    convert_book_file,
    copy_meta_dict,
    extract_cover_from_fb2,
    iter_fb2_from_file,
    parse_metadata,
    should_skip_existing_conversion,
    simulate_fbc_target,
)
from core.fbc_manager import resolve_local_fbc
from core.fs_utils import atomic_write_bytes
from core.i18n import LOCALE, init_locale
from core.logger import get_logger, init_logging
from core.pdf_text_importer import is_comic_source_file
from core.version import __app_name__, __build__, __version__
from core.watch_folder import (
    PRESET_CURRENT_TOKEN,
    WATCH_INTERNAL_SUBDIRS,
    WATCH_STATE_FILENAME,
    WatchStateStore,
    apply_post_action,
    build_isolated_conversion_env,
    is_file_readable_and_ready,
    is_ignored_watch_path,
    is_supported_watch_book,
    normalize_watch_rules,
    prepare_watch_book_item,
)

logger = get_logger("cli")


def resolve_cli_data_dir(explicit_dir: str = "") -> str:
    """Определяет рабочий каталог конфигурации (settings.json, config.yaml, presets)."""
    from core.app_identity import USER_DATA_DIR_NAME

    if explicit_dir:
        return os.path.abspath(os.path.expanduser(explicit_dir))
    env_dir = os.environ.get("FBC_GUI_DATA_DIR", "").strip()
    if env_dir:
        return os.path.abspath(os.path.expanduser(env_dir))
    script_dir = os.path.dirname(os.path.abspath(__file__))
    if os.path.isfile(os.path.join(script_dir, "settings.json")) or os.path.isfile(
        os.path.join(script_dir, "config.yaml")
    ):
        return script_dir
    if sys.platform == "darwin":
        return os.path.expanduser(f"~/Library/Application Support/{USER_DATA_DIR_NAME}")
    if os.name == "nt":
        return os.path.join(os.environ.get("APPDATA", os.path.expanduser("~")), USER_DATA_DIR_NAME)
    xdg_cfg = os.environ.get("XDG_CONFIG_HOME", "").strip()
    if xdg_cfg:
        return os.path.join(os.path.expanduser(xdg_cfg), USER_DATA_DIR_NAME)
    return os.path.expanduser(f"~/.config/{USER_DATA_DIR_NAME}")


def load_cli_runtime(data_dir: str = "", fbc_override: str = "") -> dict:
    """Инициализирует окружение CLI без импорта PyQt6."""
    base_dir = resolve_cli_data_dir(data_dir)
    os.makedirs(base_dir, exist_ok=True)
    repo_dir = os.path.dirname(os.path.abspath(__file__))
    init_logging(base_dir, debug=False)
    init_locale(os.path.join(base_dir, "locales"), os.path.join(repo_dir, "locales"))

    settings_path = os.path.join(base_dir, "settings.json")
    cfg_path = os.path.join(base_dir, "config.yaml")
    css_path = os.path.join(base_dir, "ebook_styles.css")
    if not os.path.isfile(cfg_path):
        bundled_cfg = os.path.join(repo_dir, "config.yaml")
        if os.path.isfile(bundled_cfg):
            try:
                shutil.copy2(bundled_cfg, cfg_path)
            except OSError:
                cfg_path = bundled_cfg
    if not os.path.isfile(css_path):
        bundled_css = os.path.join(repo_dir, "ebook_styles.css")
        if os.path.isfile(bundled_css):
            try:
                shutil.copy2(bundled_css, css_path)
            except OSError:
                css_path = bundled_css

    migrate_fbc_config_211(cfg_path, css_path)
    try:
        from core.migrations import run_startup_migrations

        run_startup_migrations(
            base_dir,
            os.path.join(repo_dir, "presets_defaults"),
            os.path.join(base_dir, "presets"),
            settings_path=settings_path,
            fbc_config_path=cfg_path,
            css_path=css_path,
        )
    except Exception as e:
        logger.debug("CLI startup migrations skipped: %s", e)
    app_settings = get_default_app_settings()
    if os.path.isfile(settings_path):
        load_app_settings(settings_path, app_settings)
    LOCALE.set_language(app_settings.get("language", ""))
    sync_settings_from_fbc_config(cfg_path, app_settings)

    fbc_cmd = str(fbc_override or "").strip()
    if not fbc_cmd:
        found = resolve_local_fbc(user_data_dir=base_dir)
        fbc_cmd = found["path"] if found else ""

    fonts_dir = os.path.join(base_dir, "fonts")
    if not os.path.isdir(fonts_dir):
        fonts_dir = os.path.join(repo_dir, "fonts")
    presets_dir = os.path.join(base_dir, "presets")
    if not os.path.isdir(presets_dir):
        presets_dir = os.path.join(repo_dir, "presets_defaults")

    return {
        "base_dir": base_dir,
        "settings_path": settings_path,
        "fbc_config": cfg_path,
        "css_path": css_path,
        "fonts_dir": fonts_dir,
        "presets_dir": presets_dir,
        "fbc_cmd": fbc_cmd,
        "app_settings": app_settings,
    }


def _install_signal_handlers(cancel_event: threading.Event) -> None:
    def _handle(_signum, _frame):
        cancel_event.set()

    for sig_name in ("SIGINT", "SIGTERM"):
        sig = getattr(signal, sig_name, None)
        if sig is not None:
            try:
                signal.signal(sig, _handle)
            except (OSError, ValueError):
                pass


def cmd_convert(args: argparse.Namespace) -> int:
    rt = load_cli_runtime(data_dir=args.data_dir, fbc_override=args.fbc)
    fbc_cmd = rt["fbc_cmd"]

    settings = dict(rt["app_settings"])
    if args.profile and args.profile in DEVICE_PROFILES:
        for k, v in DEVICE_PROFILES[args.profile].items():
            settings[k] = str(v)
        settings["device_profile"] = args.profile

    if args.to:
        settings["output_format"] = args.to.lower()

    resolved_paths = collect_book_paths(args.inputs)
    if not resolved_paths:
        _safe_print("No supported book files found.", file=sys.stderr)
        return 1

    pdf_mode = getattr(args, "pdf_mode", "") or str(settings.get("pdf_import_mode", "auto") or "auto")
    force_cbz = (args.to or "").strip().lower() == "cbz"
    all_comics = all(
        (force_cbz and p.lower().endswith(".pdf")) or is_comic_source_file(p, pdf_mode=pdf_mode)
        for p in resolved_paths
    )
    if (not all_comics) and (not fbc_cmd or not os.path.isfile(fbc_cmd)):
        _safe_print("Error: fb2cng (fbc) binary not found. Pass --fbc <path> or install fb2cng.", file=sys.stderr)
        return 2

    cancel_event = threading.Event()
    _install_signal_handlers(cancel_event)

    preset_name = args.preset or PRESET_CURRENT_TOKEN
    ok_count = 0
    err_count = 0
    skipped_count = 0

    with tempfile.TemporaryDirectory(prefix="fbc_cli_env_") as env_dir:
        merged, tmp_cfg, _tmp_css, title_style = build_isolated_conversion_env(
            env_dir,
            rt["fbc_config"],
            rt["css_path"],
            rt["fonts_dir"],
            settings,
            rt["presets_dir"],
            preset_name,
        )
        selected_format = (args.to or merged.get("output_format") or DEFAULT_OUTPUT_FORMAT).strip().lower()
        compression = None
        if selected_format == "azw3":
            compression = merged.get("azw3_compression", "standard")
        elif selected_format in ("kfx", "azw8"):
            compression = merged.get("kfx_compression", "none")
        no_cover = bool(args.no_cover or str(merged.get("no_cover", "false")).lower() == "true")
        fn_translit = str(merged.get("file_name_transliterate", "false")).lower() == "true"
        try:
            jpeg_q = int(merged.get("jpeg_quality_level", "95"))
        except (TypeError, ValueError):
            jpeg_q = 95

        claimed_outputs: set[str] = set()
        for src_path in resolved_paths:
            if cancel_event.is_set():
                _safe_print("Cancelled.", file=sys.stderr)
                return 130
            try:
                is_comic_item = (
                    (selected_format == "cbz" and src_path.lower().endswith(".pdf"))
                    or is_comic_source_file(src_path, pdf_mode=pdf_mode)
                )
                if is_comic_item:
                    dest_dir = os.path.abspath(args.out) if args.out else os.path.dirname(os.path.abspath(src_path))
                    os.makedirs(dest_dir, exist_ok=True)
                    if selected_format == "cbz":
                        if src_path.lower().endswith(".cbr"):
                            target_cbz = resolve_cbz_output_path(src_path, output_dir=dest_dir, overwrite=True)
                            if (
                                args.skip_existing
                                and os.path.isfile(target_cbz)
                                and os.path.getmtime(target_cbz) >= os.path.getmtime(src_path)
                            ):
                                skipped_count += 1
                                _safe_print(f"[SKIP] {os.path.basename(src_path)}")
                                continue
                            out_cbz = convert_cbr_to_cbz(
                                src_path,
                                output_dir=dest_dir,
                                overwrite=True,
                            )
                            ok_count += 1
                            _safe_print(f"[OK] {out_cbz}")
                        elif src_path.lower().endswith(".pdf"):
                            from core.comic_pdf import convert_pdf_to_cbz, resolve_pdf_cbz_output_path

                            target_cbz = resolve_pdf_cbz_output_path(src_path, output_dir=dest_dir, overwrite=True)
                            if (
                                args.skip_existing
                                and os.path.isfile(target_cbz)
                                and os.path.getmtime(target_cbz) >= os.path.getmtime(src_path)
                            ):
                                skipped_count += 1
                                _safe_print(f"[SKIP] {os.path.basename(src_path)}")
                                continue
                            out_cbz = convert_pdf_to_cbz(
                                src_path,
                                output_dir=dest_dir,
                                overwrite=True,
                                cancel_event=cancel_event,
                            )
                            ok_count += 1
                            _safe_print(f"[OK] {out_cbz}")
                        else:
                            skipped_count += 1
                            _safe_print(f"[SKIP] {os.path.basename(src_path)}")
                        continue

                    info = inspect_comic(src_path)
                    meta = dict(info.get("meta") or {})
                    display_name = os.path.basename(src_path)
                    item_data = {
                        "path": src_path,
                        "archive_entry": None,
                        "source_key": os.path.abspath(src_path),
                        "display_name": display_name,
                        "meta": meta,
                        "orig_meta": copy_meta_dict(meta),
                        "cover_bytes": info.get("cover_bytes"),
                        "cover_mime": info.get("cover_mime"),
                        "cover_modified": False,
                        "source_format": info.get("source_format", "CBZ"),
                        "comic_manga": info.get("manga", ""),
                    }
                    target_name = simulate_fbc_target(
                        meta,
                        selected_format,
                        merged.get("filename_mode", "default"),
                        merged.get("filename_tokens"),
                        source_name=display_name,
                        archive_entry=item_data.get("archive_entry"),
                    )
                    if args.skip_existing and should_skip_existing_conversion(
                        item_data, dest_dir, target_name, transliterate=fn_translit
                    ):
                        skipped_count += 1
                        _safe_print(f"[SKIP] {display_name}")
                        continue
                    created = convert_comic_file(
                        item_data,
                        dest_dir,
                        selected_format,
                        app_settings=merged,
                        cancel_event=cancel_event,
                        no_cover=no_cover,
                        claimed_outputs=claimed_outputs,
                        image_color_profile=merged.get("image_color_profile", "none"),
                        jpeg_quality=jpeg_q,
                        image_color_profile_custom=merged.get("image_color_profile_custom"),
                    )
                    ok_count += len(created)
                    for fp in created:
                        _safe_print(f"[OK] {fp}")
                    continue

                for source_key, archive_entry, display_name, xml_bytes in iter_fb2_from_file(src_path):
                    if cancel_event.is_set():
                        raise ConversionCancelledError("Cancelled")
                    if not xml_bytes:
                        continue
                    meta = parse_metadata(xml_bytes)
                    cover_bytes, cover_mime = extract_cover_from_fb2(xml_bytes)
                    item_data = {
                        "path": src_path,
                        "archive_entry": archive_entry,
                        "source_key": source_key,
                        "display_name": display_name,
                        "meta": meta,
                        "orig_meta": copy_meta_dict(meta),
                        "cover_bytes": cover_bytes,
                        "cover_mime": cover_mime,
                        "cover_modified": False,
                    }
                    dest_dir = os.path.abspath(args.out) if args.out else os.path.dirname(os.path.abspath(src_path))
                    os.makedirs(dest_dir, exist_ok=True)
                    target_name = simulate_fbc_target(
                        meta,
                        selected_format,
                        merged.get("filename_mode", "default"),
                        merged.get("filename_tokens"),
                        source_name=display_name,
                        archive_entry=item_data.get("archive_entry"),
                    )
                    if args.skip_existing and should_skip_existing_conversion(
                        item_data, dest_dir, target_name, transliterate=fn_translit
                    ):
                        skipped_count += 1
                        _safe_print(f"[SKIP] {display_name}")
                        continue
                    created = convert_book_file(
                        fbc_cmd,
                        tmp_cfg,
                        rt["base_dir"],
                        item_data,
                        dest_dir,
                        selected_format,
                        title_style,
                        compression=compression,
                        cancel_event=cancel_event,
                        debug=bool(args.debug),
                        no_cover=no_cover,
                        claimed_outputs=claimed_outputs,
                        image_color_profile=merged.get("image_color_profile", "none"),
                        jpeg_quality=jpeg_q,
                        image_color_profile_custom=merged.get("image_color_profile_custom"),
                    )
                    ok_count += len(created)
                    for fp in created:
                        _safe_print(f"[OK] {fp}")
            except ConversionCancelledError:
                _safe_print("Cancelled.", file=sys.stderr)
                return 130
            except Exception as e:
                err_count += 1
                _safe_print(f"[ERR] {src_path}: {e}", file=sys.stderr)

    _safe_print(f"Done: converted={ok_count}, skipped={skipped_count}, errors={err_count}")
    return 0 if err_count == 0 else 1


def _collect_watch_candidates(rule: dict) -> list[str]:
    folder = rule.get("folder", "")
    if not folder or not os.path.isdir(folder):
        return []
    out_dir = rule.get("output_dir", "") if rule.get("delivery_mode") == "folder" else ""
    found: list[str] = []
    if rule.get("recursive"):
        for cur_dir, subdirs, fnames in os.walk(folder):
            subdirs[:] = [d for d in subdirs if not d.startswith(".") and d not in WATCH_INTERNAL_SUBDIRS]
            for fname in sorted(fnames):
                fp = os.path.join(cur_dir, fname)
                if not is_ignored_watch_path(fp, folder, output_dir=out_dir) and is_supported_watch_book(fp):
                    found.append(fp)
    else:
        for fname in sorted(os.listdir(folder)):
            fp = os.path.join(folder, fname)
            if not is_ignored_watch_path(fp, folder, output_dir=out_dir) and is_supported_watch_book(fp):
                found.append(fp)
    return found


def run_watch_pass_headless(
    rt: dict,
    state_store: WatchStateStore,
    *,
    cancel_event: threading.Event | None = None,
) -> dict:
    """Выполняет один проход по всем включённым правилам Watch Folder без PyQt6."""
    rules = [r for r in normalize_watch_rules(rt["app_settings"].get("watch_folders")) if r.get("enabled")]
    summary = {"rules_checked": len(rules), "converted": 0, "errors": 0}
    fbc_cmd = rt["fbc_cmd"]
    if not rules:
        return summary

    for rule in rules:
        if cancel_event is not None and cancel_event.is_set():
            break
        rid = rule["id"]
        candidates = _collect_watch_candidates(rule)
        pending: list[tuple[str, int, float]] = []
        for fp in candidates:
            try:
                st = os.stat(fp)
            except OSError:
                continue
            if state_store.is_processed(rid, fp, st.st_size, st.st_mtime):
                continue
            if not is_file_readable_and_ready(fp):
                continue
            pending.append((fp, st.st_size, st.st_mtime))
        if not pending:
            continue

        with tempfile.TemporaryDirectory(prefix="fbc_cli_watch_") as env_dir:
            merged, tmp_cfg, _tmp_css, title_style = build_isolated_conversion_env(
                env_dir,
                rt["fbc_config"],
                rt["css_path"],
                rt["fonts_dir"],
                rt["app_settings"],
                rt["presets_dir"],
                rule.get("preset_name", PRESET_CURRENT_TOKEN),
            )
            selected_format = merged.get("output_format", DEFAULT_OUTPUT_FORMAT)
            compression = (
                merged.get("azw3_compression", "standard")
                if selected_format == "azw3"
                else (merged.get("kfx_compression", "none") if selected_format in ("kfx", "azw8") else None)
            )
            no_cover = str(merged.get("no_cover", "false")).lower() == "true"
            dest_dir = rule.get("output_dir") or os.path.join(rule["folder"], "Converted")
            os.makedirs(dest_dir, exist_ok=True)
            claimed: set[str] = set()
            enrich_cache: dict = {}
            state_entries: list[dict] = []

            pdf_mode = str(merged.get("pdf_import_mode", "auto") or "auto")
            for src_path, src_size, src_mtime in pending:
                if cancel_event is not None and cancel_event.is_set():
                    break
                created_all: list[str] = []
                err_msg = ""
                try:
                    if is_comic_source_file(src_path, pdf_mode=pdf_mode):
                        info = inspect_comic(src_path)
                        meta = dict(info.get("meta") or {})
                        item_data = {
                            "path": src_path,
                            "archive_entry": None,
                            "source_key": os.path.abspath(src_path),
                            "display_name": os.path.basename(src_path),
                            "meta": meta,
                            "orig_meta": copy_meta_dict(meta),
                            "cover_bytes": info.get("cover_bytes"),
                            "cover_mime": info.get("cover_mime"),
                            "cover_modified": False,
                            "source_format": info.get("source_format", "CBZ"),
                            "comic_manga": info.get("manga", ""),
                        }
                        created = convert_comic_file(
                            item_data,
                            dest_dir,
                            selected_format,
                            app_settings=merged,
                            cancel_event=cancel_event,
                            no_cover=no_cover,
                            claimed_outputs=claimed,
                            image_color_profile=merged.get("image_color_profile", "none"),
                            jpeg_quality=int(merged.get("jpeg_quality_level", "95") or 95),
                            image_color_profile_custom=merged.get("image_color_profile_custom"),
                        )
                        created_all.extend(created)
                    else:
                        if not fbc_cmd or not os.path.isfile(fbc_cmd):
                            raise RuntimeError("fb2cng (fbc) binary not found.")
                        for source_key, archive_entry, display_name, xml_bytes in iter_fb2_from_file(src_path):
                            if not xml_bytes:
                                continue
                            meta = parse_metadata(xml_bytes)
                            cover_bytes, cover_mime = extract_cover_from_fb2(xml_bytes)
                            item_data = {
                                "path": src_path,
                                "archive_entry": archive_entry,
                                "source_key": source_key,
                                "display_name": display_name,
                                "meta": meta,
                                "orig_meta": copy_meta_dict(meta),
                                "cover_bytes": cover_bytes,
                                "cover_mime": cover_mime,
                                "cover_modified": False,
                            }
                            prepare_watch_book_item(
                                item_data,
                                xml_bytes,
                                rule,
                                rt["app_settings"],
                                fonts_dir=rt["fonts_dir"],
                                base_dir=rt["base_dir"],
                                enrich_cache=enrich_cache,
                                cancel_event=cancel_event,
                            )
                            created = convert_book_file(
                                fbc_cmd,
                                tmp_cfg,
                                rt["base_dir"],
                                item_data,
                                dest_dir,
                                selected_format,
                                title_style,
                                compression=compression,
                                cancel_event=cancel_event,
                                debug=False,
                                no_cover=no_cover,
                                claimed_outputs=claimed,
                                image_color_profile=merged.get("image_color_profile", "none"),
                                jpeg_quality=int(merged.get("jpeg_quality_level", "95") or 95),
                                image_color_profile_custom=merged.get("image_color_profile_custom"),
                            )
                            created_all.extend(created)
                except Exception as e:
                    err_msg = str(e)
                    logger.error("Headless watch error (%s): %s", src_path, e)

                ok = (not err_msg) and bool(created_all)
                if ok:
                    summary["converted"] += len(created_all)
                else:
                    summary["errors"] += 1
                try:
                    apply_post_action(src_path, rule["folder"], rule.get("post_action", "move_processed"), success=ok)
                except Exception as post_err:
                    logger.warning("Watch post-action failed for %s: %s", src_path, post_err)
                state_entries.append({
                    "path": src_path,
                    "size": src_size,
                    "mtime": src_mtime,
                    "status": "ok" if ok else "error",
                    "error": err_msg,
                })
            if state_entries:
                state_store.mark_processed_batch(rid, state_entries)
    return summary


def cmd_watch(args: argparse.Namespace) -> int:
    rt = load_cli_runtime(data_dir=args.data_dir, fbc_override=args.fbc)
    if not rt["fbc_cmd"] or not os.path.isfile(rt["fbc_cmd"]):
        _safe_print(
            "Warning: fb2cng (fbc) binary not found; only CBZ/CBR comics can be converted.",
            file=sys.stderr,
        )

    state_store = WatchStateStore(os.path.join(rt["base_dir"], WATCH_STATE_FILENAME))
    cancel_event = threading.Event()
    _install_signal_handlers(cancel_event)

    interval = max(1.0, float(args.interval))
    while not cancel_event.is_set():
        res = run_watch_pass_headless(rt, state_store, cancel_event=cancel_event)
        if res["converted"] or res["errors"] or args.once:
            _safe_print(
                f"Watch pass: rules={res['rules_checked']}, converted={res['converted']}, errors={res['errors']}"
            )
        if args.once:
            return 0 if res["errors"] == 0 else 1
        cancel_event.wait(interval)
    return 0


def cmd_serve(args: argparse.Namespace) -> int:
    from core.inpx_library import InpxLibraryIndex
    from core.lan_server import DEFAULT_LAN_PORT, LanDeliveryServer, get_lan_ipv4_addresses
    from core.user_state import UserStateStore

    rt = load_cli_runtime(data_dir=args.data_dir, fbc_override=args.fbc)
    settings = rt["app_settings"]
    port = int(args.port or settings.get("lan_server_port") or DEFAULT_LAN_PORT)
    auth_mode = args.auth or str(settings.get("lan_server_auth_mode") or "none")
    username = args.user or str(settings.get("lan_server_username") or "fbc")
    password = args.password if args.password is not None else str(settings.get("lan_server_password") or "")
    lan_only = not bool(args.allow_external)

    inpx_path = str(args.inpx or settings.get("library_inpx_path") or "").strip()
    inpx_source_id = ""
    if not inpx_path:
        from core.online_libraries.services import is_inpx_source, load_online_library_sources

        sources = load_online_library_sources(settings)
        active_sid = str(settings.get("online_libraries_active_source") or "").strip()
        chosen = next((s for s in sources if s.source_id == active_sid and is_inpx_source(s) and s.enabled), None)
        if chosen is None:
            chosen = next((s for s in sources if is_inpx_source(s) and s.enabled), None)
        if chosen is not None:
            inpx_path = os.path.expanduser(str(chosen.custom_dir or "").strip())
            inpx_source_id = chosen.source_id

    inpx_index = None
    user_state = None
    ustate_path = str(settings.get("user_state_db_path") or "").strip() or os.path.join(
        rt["base_dir"], "user_state.db"
    )
    if os.path.isfile(ustate_path):
        user_state = UserStateStore(ustate_path)
    if inpx_path and os.path.isfile(inpx_path):
        db_name = (
            "library_cache.sqlite"
            if (not inpx_source_id or inpx_source_id in ("inpx_default", "local"))
            else f"library_cache_{inpx_source_id}.sqlite"
        )
        db_path = os.path.join(rt["base_dir"], db_name)
        db_existed = os.path.isfile(db_path)
        inpx_index = InpxLibraryIndex(db_path)
        if not db_existed or inpx_index.needs_reindex(inpx_path):
            try:
                _safe_print(f"Indexing INPX library: {inpx_path}")
                inpx_index.build_index(inpx_path)
            except Exception as e:
                _safe_print(f"Warning: failed to index INPX '{inpx_path}': {e}", file=sys.stderr)

    def _ctx_provider():
        return {
            "fbc_cmd": rt["fbc_cmd"],
            "fbc_config": rt["fbc_config"],
            "base_dir": rt["base_dir"],
            "selected_format": settings.get("output_format", DEFAULT_OUTPUT_FORMAT),
            "no_cover": str(settings.get("no_cover", "false")).lower() == "true",
            "image_color_profile": settings.get("image_color_profile", "none"),
            "jpeg_quality": int(settings.get("jpeg_quality_level", "95") or 95),
        }

    srv = LanDeliveryServer(
        app_name=__app_name__,
        app_version=__version__,
        auth_mode=auth_mode,
        token=args.token or "",
        username=username,
        password=password,
        lan_only=lan_only,
        convert_context_provider=_ctx_provider,
        inpx_index=inpx_index,
        inpx_path=inpx_path,
        user_state_store=user_state,
        opds_enabled=not bool(args.no_opds),
    )

    cancel_event = threading.Event()
    _install_signal_handlers(cancel_event)

    try:
        actual_port = srv.start(bind_host=args.bind, port=port, fallback_random_port=False)
        ips = get_lan_ipv4_addresses()
        host_ip = ips[0] if ips else "127.0.0.1"
        _safe_print(f"FBC Headless Server listening on {args.bind}:{actual_port}")
        _safe_print(f"Web Shelf: {srv.build_base_url(host_ip)}")
        if srv.opds_enabled:
            _safe_print(f"OPDS 1.2 : {srv.build_opds_url(host_ip)}")
        while not cancel_event.is_set():
            cancel_event.wait(0.5)
    finally:
        srv.stop()
        if inpx_index is not None:
            inpx_index.close()
        if user_state is not None:
            user_state.close()
    return 0


def cmd_ai_check(args: argparse.Namespace) -> int:
    rt = load_cli_runtime(data_dir=args.data_dir)
    settings = rt["app_settings"]
    target = args.target
    all_ok = True

    if target in ("llm", "all"):
        ok, details = test_llm_connection(settings)
        _safe_print(f"[{'OK' if ok else 'FAIL'}] LLM: {details}")
        all_ok = all_ok and ok

    if target in ("image", "all"):
        ok, details = test_image_connection(settings)
        _safe_print(f"[{'OK' if ok else 'FAIL'}] Image AI: {details}")
        all_ok = all_ok and ok

    if target == "tts":
        ok, details = test_tts_connection(settings)
        _safe_print(f"[{'OK' if ok else 'FAIL'}] TTS: {details}")
        all_ok = all_ok and ok
    elif target == "all":
        tts_enabled = str(settings.get("ai_tts_enabled", "false")).strip().lower() == "true"
        if not tts_enabled:
            _safe_print("[SKIP] TTS: disabled in settings")
        else:
            ok, details = test_tts_connection(settings)
            _safe_print(f"[{'OK' if ok else 'WARN'}] TTS: {details}")

    return 0 if all_ok else 1


def _safe_print(*args, file=None, **kwargs) -> None:
    """Печатает в stdout/stderr без падения с UnicodeEncodeError на не-UTF-8 консолях Windows."""
    stream = sys.stdout if file is None else file
    try:
        print(*args, file=stream, **kwargs)
    except UnicodeEncodeError:
        enc = getattr(stream, "encoding", None) or "utf-8"
        sep = kwargs.get("sep", " ")
        end = kwargs.get("end", "\n")
        text = sep.join(str(a) for a in args) + end
        safe_text = text.encode(enc, errors="replace").decode(enc, errors="replace")
        stream.write(safe_text)
        if kwargs.get("flush"):
            stream.flush()


def cmd_tts(args: argparse.Namespace) -> int:
    from core.ai.cache import DEFAULT_AI_CACHE_FILENAME
    from core.ai.tts import export_book_to_m4b, parse_chapter_selection
    from core.ai.xray import extract_fb2_chapters

    rt = load_cli_runtime(data_dir=args.data_dir)
    xml_bytes = b""
    try:
        for _key, _entry, _disp, chunk_xml in iter_fb2_from_file(args.book):
            if chunk_xml:
                xml_bytes = chunk_xml
                break
    except Exception as e:
        _safe_print(f"Error: failed to load book '{args.book}': {e}", file=sys.stderr)
        return 1
    if not xml_bytes:
        _safe_print(f"Error: failed to load book: {args.book}", file=sys.stderr)
        return 1

    chapter_indices = None
    if args.chapters:
        _t, _l, all_ch = extract_fb2_chapters(xml_bytes)
        chapter_indices = parse_chapter_selection(args.chapters, len(all_ch))

    out_path = args.out or (os.path.splitext(os.path.abspath(args.book))[0] + ".m4b")
    cancel_event = threading.Event()
    _install_signal_handlers(cancel_event)

    try:
        res = export_book_to_m4b(
            xml_bytes,
            out_path,
            rt["app_settings"],
            engine=args.engine,
            voice=args.voice,
            model=args.model,
            speed=args.speed,
            bitrate=args.bitrate,
            chapter_indices=chapter_indices,
            use_cover_studio_if_missing=not bool(args.no_cover_studio),
            fonts_dir=rt["fonts_dir"],
            mode="professional" if getattr(args, "pro", False) else "",
            cache_path=os.path.join(rt["base_dir"], DEFAULT_AI_CACHE_FILENAME),
            progress_callback=lambda cur, tot, title: _safe_print(f"[{cur}/{tot}] {title}"),
            cancel_event=cancel_event,
        )
    except Exception as e:
        _safe_print(f"Error: TTS export failed: {e}", file=sys.stderr)
        return 1

    _safe_print(
        f"Audiobook saved: {res.output_path} "
        f"(chapters={len(res.chapters)}, duration_ms={res.total_duration_ms}, cover={res.has_cover})"
    )
    return 0


def cmd_xray(args: argparse.Namespace) -> int:
    from core.ai.cache import DEFAULT_AI_CACHE_FILENAME
    from core.ai.xray import (
        export_kindle_xray_sqlite,
        generate_wordwise_hints,
        generate_xray_glossary,
        inject_xray_and_wordwise_into_fb2,
    )
    rt = load_cli_runtime(data_dir=args.data_dir)
    xml_bytes = b""
    try:
        for _key, _entry, _disp, chunk_xml in iter_fb2_from_file(args.book):
            if chunk_xml:
                xml_bytes = chunk_xml
                break
    except Exception as e:
        _safe_print(f"Error: failed to load book '{args.book}': {e}", file=sys.stderr)
        return 1
    if not xml_bytes:
        _safe_print(f"Error: failed to load book: {args.book}", file=sys.stderr)
        return 1

    cache_path = os.path.join(rt["base_dir"], DEFAULT_AI_CACHE_FILENAME)
    use_llm = not bool(args.no_llm)
    try:
        glossary = generate_xray_glossary(
            xml_bytes,
            rt["app_settings"],
            lang=args.lang,
            use_llm=use_llm,
            cache_path=cache_path,
        )
        _safe_print(
            f"X-Ray: {len(glossary.entities)} entries "
            f"({glossary.chapters_analyzed} chapter(s), mode={'LLM' if glossary.used_llm else 'offline'})"
        )

        wordwise = None
        if args.wordwise:
            wordwise = generate_wordwise_hints(
                xml_bytes,
                rt["app_settings"],
                target_lang=args.lang,
                use_llm=use_llm,
                difficulty=args.difficulty,
                cache_path=cache_path,
            )
            _safe_print(f"Word Wise: {len(wordwise.hints)} rare word(s) (src={wordwise.source_lang})")

        if args.kindle_asc:
            saved = export_kindle_xray_sqlite(glossary, args.kindle_asc, asin=args.asin)
            _safe_print(f"Kindle X-Ray SQLite saved: {saved}")

        if args.out_fb2:
            out_xml = inject_xray_and_wordwise_into_fb2(
                xml_bytes, glossary=glossary, wordwise=wordwise, lang=args.lang
            )
            out_path = os.path.abspath(args.out_fb2)
            atomic_write_bytes(out_path, out_xml)
            _safe_print(f"FB2 with glossary saved: {out_path}")
    except Exception as e:
        _safe_print(f"Error: X-Ray failed: {e}", file=sys.stderr)
        return 1

    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="fbc-cli",
        description=f"{__app_name__} Headless CLI v{__version__} (build {__build__})",
    )
    parser.add_argument("-V", "--version", action="version", version=f"{__app_name__} {__version__} (build {__build__})")
    parser.add_argument("--data-dir", default="", help="Override FBC_GUI data/config directory")
    parser.add_argument("--fbc", default="", help="Explicit path to fb2cng (fbc) binary")

    sub = parser.add_subparsers(dest="command", required=True)

    p_conv = sub.add_parser("convert", help="Convert one or more book files or folders")
    p_conv.add_argument("inputs", nargs="+", help="Input book files or directories")
    p_conv.add_argument(
        "--to",
        choices=sorted(set(FORMAT_EXT_MAP.keys()) | {"cbz"}),
        default="",
        help="Target format (use 'cbz' to repackage .cbr into .cbz)",
    )
    p_conv.add_argument("--out", default="", help="Output directory (defaults to source folder)")
    p_conv.add_argument("--profile", choices=sorted(DEVICE_PROFILES.keys()), default="", help="Device profile")
    p_conv.add_argument("--preset", default="", help="User preset name")
    p_conv.add_argument("--no-cover", action="store_true", help="Exclude cover page")
    p_conv.add_argument("--skip-existing", action="store_true", help="Skip already converted up-to-date files")
    p_conv.add_argument(
        "--pdf-mode",
        choices=("auto", "comic", "text"),
        default="",
        help="PDF import mode: auto-detect, force comic, or force text book (default: from settings.json or auto)",
    )
    p_conv.add_argument("--debug", action="store_true", help="Save fbc debug report")
    p_conv.set_defaults(func=cmd_convert)

    p_watch = sub.add_parser("watch", help="Run Watch Folder rules in headless mode")
    p_watch.add_argument("--once", action="store_true", help="Run a single scan pass and exit")
    p_watch.add_argument("--interval", type=float, default=5.0, help="Polling interval in seconds")
    p_watch.set_defaults(func=cmd_watch)

    p_serve = sub.add_parser("serve", help="Run built-in LAN / OPDS 1.2 server without GUI")
    p_serve.add_argument("--bind", default="0.0.0.0", help="Bind address (default: 0.0.0.0)")
    p_serve.add_argument("--port", type=int, default=0, help="TCP port (default: from settings or 8787)")
    p_serve.add_argument("--inpx", default="", help="Path to INPX file for OPDS catalog")
    p_serve.add_argument("--auth", choices=("none", "token", "basic"), default="", help="Access mode")
    p_serve.add_argument("--user", default="", help="Basic Auth username")
    p_serve.add_argument("--password", default=None, help="Basic Auth password")
    p_serve.add_argument("--token", default="", help="Explicit session token for token auth mode")
    p_serve.add_argument("--allow-external", action="store_true", help="Allow non-LAN client IP addresses")
    p_serve.add_argument("--no-opds", action="store_true", help="Disable OPDS 1.2 endpoints")
    p_serve.set_defaults(func=cmd_serve)

    p_ai = sub.add_parser("ai-check", help="Test configured LLM, Image AI, and TTS endpoints")
    p_ai.add_argument("--target", choices=("llm", "image", "tts", "all"), default="all", help="Which AI provider to test")
    p_ai.set_defaults(func=cmd_ai_check)

    p_xray = sub.add_parser("xray", help="Generate spoiler-free X-Ray glossary and optional Word Wise hints")
    p_xray.add_argument("book", help="Input book file (.fb2, .fb3, .zip, .epub, .mobi, .docx, .md, .txt, .pdf)")
    p_xray.add_argument("--lang", default="ru", help="Output language for glossary & hints (default: ru)")
    p_xray.add_argument("--wordwise", action="store_true", help="Also generate Word Wise rare-word glossary")
    p_xray.add_argument("--difficulty", choices=("medium", "advanced"), default="medium", help="Word Wise difficulty")
    p_xray.add_argument("--out-fb2", default="", help="Write FB2 with injected glossary appendix to this path")
    p_xray.add_argument("--kindle-asc", default="", help="Export Kindle X-Ray SQLite sidecar (.asc)")
    p_xray.add_argument("--asin", default="FBCXRAY001", help="ASIN identifier for Kindle X-Ray sidecar")
    p_xray.add_argument("--no-llm", action="store_true", help="Use deterministic offline extractor without LLM")
    p_xray.set_defaults(func=cmd_xray)

    p_tts = sub.add_parser("tts", help="Narrate a book into a chaptered .m4b audiobook with cover art")
    p_tts.add_argument("book", help="Input book file (.fb2, .fb3, .zip, .epub, .mobi, .docx, .md, .txt, .pdf)")
    p_tts.add_argument("--out", default="", help="Output .m4b file path")
    p_tts.add_argument("--engine", choices=TTS_ENGINES, default="", help="TTS backend override")
    p_tts.add_argument("--voice", default="", help="Voice / speaker identifier")
    p_tts.add_argument("--model", default="", help="Piper .onnx model path or Kokoro model name")
    p_tts.add_argument("--speed", type=float, default=None, help="Speech speed multiplier (0.5..2.0)")
    p_tts.add_argument("--bitrate", choices=TTS_BITRATES, default="", help="AAC audio bitrate")
    p_tts.add_argument("--chapters", default="", help="1-based chapter selection, e.g. 1,3-5")
    p_tts.add_argument("--pro", action="store_true", help="Enable Professional multi-stage LLM text preparation & prosody mode")
    p_tts.add_argument("--no-cover-studio", action="store_true", help="Disable Cover Studio fallback when cover is missing")
    p_tts.set_defaults(func=cmd_tts)

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
