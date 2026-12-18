"""Работа с config.yaml (fb2cng), атомарная запись текста и очистка временных каталогов."""

import io
import os
import shutil
import stat
import tempfile
import textwrap
import time

from ruamel.yaml import YAML
from ruamel.yaml.comments import CommentedMap
from ruamel.yaml.scalarstring import DoubleQuotedScalarString, LiteralScalarString

from core.config_defaults import DEFAULT_OUTPUT_NAME_TEMPLATE, DEFAULT_TITLE_META_TEMPLATE
from core.fb2_processor import build_fbc_output_name_template
from core.fs_utils import atomic_replace, prepare_windows_io_path
from core.logger import get_logger
from core.vignettes import (
    VIGNETTE_PACK_NONE,
    VIGNETTE_SLOTS,
    detect_pack_from_slots,
    get_pack_slot_mapping,
    normalize_vignettes_map,
)

logger = get_logger("config")


def _create_yaml():
    yaml = YAML()
    yaml.preserve_quotes = True
    yaml.indent(mapping=2, sequence=4, offset=2)
    yaml.width = 4096
    return yaml


def _insert_key_after(mapping, key, val, after_key=None, only_if_missing=False):
    """Устанавливает или вставляет ключ в CommentedMap после after_key, сохраняя порядок и комментарии."""
    if key in mapping:
        if not only_if_missing:
            mapping[key] = val
        return
    if after_key and after_key in mapping:
        idx = list(mapping.keys()).index(after_key) + 1
        mapping.insert(idx, key, val)
    else:
        mapping[key] = val


def _ensure_subblock(parent_map, block_name, entries, before_keys=("footnotes",)):
    """Гарантирует наличие подсекции block_name внутри parent_map (CommentedMap)."""
    existing = parent_map.get(block_name)
    if isinstance(existing, CommentedMap):
        for k, v in entries:
            if k not in existing:
                existing[k] = v
        return existing

    sub = CommentedMap()
    for k, v in entries:
        sub[k] = v

    insert_idx = None
    keys_list = list(parent_map.keys())
    for bk in before_keys:
        if bk in keys_list:
            insert_idx = keys_list.index(bk)
            break
    if insert_idx is not None:
        parent_map.insert(insert_idx, block_name, sub)
    else:
        parent_map[block_name] = sub
    return sub


def _yaml_val_to_str(val):
    if isinstance(val, bool):
        return "true" if val else "false"
    return str(val)


def _to_bool(val, default=False):
    if isinstance(val, bool):
        return val
    if val is None:
        return default
    return str(val).strip().lower() in ("true", "1", "yes")


def _to_int(val, default=95):
    try:
        return int(val)
    except (TypeError, ValueError):
        return default


def atomic_write_text(filepath, text, encoding="utf-8"):
    """Атомарно записывает текст в файл через временный файл в той же директории и os.replace()."""
    abs_path = os.path.abspath(filepath)
    parent_dir = os.path.dirname(abs_path) or "."
    io_path = prepare_windows_io_path(abs_path)
    io_parent = prepare_windows_io_path(parent_dir)
    os.makedirs(io_parent, exist_ok=True)
    target_mode = None
    if os.name != "nt":
        if os.path.basename(abs_path) == "settings.json":
            target_mode = 0o600
        else:
            try:
                target_mode = stat.S_IMODE(os.stat(io_path).st_mode)
            except OSError:
                target_mode = 0o644
    fd, tmp_path = tempfile.mkstemp(prefix=".fbc_tmp_", suffix=".tmp", dir=io_parent)
    try:
        with os.fdopen(fd, "w", encoding=encoding) as fh:
            fh.write(text)
            fh.flush()
            try:
                os.fsync(fh.fileno())
            except OSError:
                pass
        if target_mode is not None:
            try:
                os.chmod(tmp_path, target_mode)
            except OSError:
                pass
        atomic_replace(tmp_path, io_path)
    except Exception:
        try:
            if os.path.exists(tmp_path):
                os.remove(tmp_path)
        except OSError:
            pass
        raise


def _normalize_stylesheet_path(cfg_path, css_path):
    """Возвращает относительное имя CSS, если он лежит рядом с config.yaml, для переносимости конфига."""
    if not css_path:
        return "ebook_styles.css"
    try:
        if cfg_path and os.path.dirname(os.path.abspath(cfg_path)) == os.path.dirname(os.path.abspath(css_path)):
            return os.path.basename(css_path)
    except OSError:
        pass
    return str(css_path).replace("\\", "/")


def migrate_fbc_config_211(cfg_path, css_path) -> bool:
    """Обновляет существующий config.yaml для совместимости с fb2cng 2.1.1."""
    if not os.path.exists(cfg_path):
        return False
    try:
        yaml = _create_yaml()
        with open(cfg_path, encoding="utf-8") as f:
            orig_text = f.read()
        data = yaml.load(io.StringIO(orig_text))
        if not isinstance(data, CommentedMap):
            return False

        doc = data.get("document")
        if not isinstance(doc, CommentedMap):
            doc = CommentedMap()
            data["document"] = doc

        md_val = "placeholder"
        images = doc.get("images")
        if isinstance(images, CommentedMap):
            # 1. Миграция 1.9.2 полей (если старый конфиг)
            _insert_key_after(images, "rasterize_svg", False, "remove_transparency", only_if_missing=True)
            _insert_key_after(images, "raster_format", "auto", "rasterize_svg", only_if_missing=True)

            # 2. Перенос document.images.markdown -> document.markdown.images (breaking change в 2.1.1)
            if "markdown" in images:
                raw_md = images.pop("markdown")
                if raw_md is not None:
                    md_val = str(raw_md)
                images.ca.items.pop("markdown", None)

            # 3. Новые опции обработки изображений 2.1.1
            _insert_key_after(images, "fit_to_screen", False, "scale_factor", only_if_missing=True)
            _insert_key_after(images, "baseline_jpeg", False, "fit_to_screen", only_if_missing=True)
            _insert_key_after(images, "grayscale", "none", "baseline_jpeg", only_if_missing=True)

        # 4. Секции форматов markdown, kfx и azw3
        _ensure_subblock(doc, "markdown", [("images", md_val)], before_keys=("kfx", "azw3", "footnotes"))
        _ensure_subblock(doc, "kfx", [("compression", "none")], before_keys=("azw3", "footnotes"))
        _ensure_subblock(doc, "azw3", [("compression", "standard"), ("apnx", "none")], before_keys=("footnotes",))

        # 5. Исправление некорректного экранирования обратного слеша в output_name_template
        if "output_name_template" in doc and isinstance(doc["output_name_template"], str):
            raw_tpl = doc["output_name_template"]
            fixed_tpl = raw_tpl.replace('replace "\\" ', 'replace "\\\\" ')
            if fixed_tpl != raw_tpl:
                doc["output_name_template"] = LiteralScalarString(fixed_tpl)

        css_norm = _normalize_stylesheet_path(cfg_path, css_path)
        if "stylesheet_path" in doc and str(doc["stylesheet_path"]) != css_norm:
            doc["stylesheet_path"] = DoubleQuotedScalarString(css_norm)

        buf = io.StringIO()
        yaml.dump(data, buf)
        new_text = buf.getvalue()
        if new_text != orig_text:
            atomic_write_text(cfg_path, new_text)
        return True
    except Exception as e:
        logger.exception("Ошибка миграции config.yaml: %s", e)
        return False


migrate_fbc_config_192 = migrate_fbc_config_211


def sync_settings_from_fbc_config(fbc_config_path, app_settings):
    """Считывает актуальные параметры из config.yaml (fb2cng 2.1.1)."""
    if not os.path.exists(fbc_config_path):
        return
    try:
        yaml = _create_yaml()
        with open(fbc_config_path, encoding="utf-8") as f:
            data = yaml.load(f)
        if not isinstance(data, dict):
            return

        doc = data.get("document") or {}
        if not isinstance(doc, dict):
            return
        images = doc.get("images") or {}
        if not isinstance(images, dict):
            images = {}

        simple_map = [
            ("raster_format", "raster_format"),
            ("rasterize_svg", "rasterize_svg"),
            ("remove_transparency", "remove_transparency"),
            ("scale_factor", "image_scale_factor"),
            ("optimize", "optimize_images"),
            ("jpeg_quality_level", "jpeg_quality_level"),
            ("fit_to_screen", "fit_to_screen"),
            ("baseline_jpeg", "baseline_jpeg"),
            ("grayscale", "grayscale"),
        ]
        for yaml_key, app_key in simple_map:
            if yaml_key in images and images[yaml_key] is not None:
                app_settings[app_key] = _yaml_val_to_str(images[yaml_key])

        cover = images.get("cover")
        if isinstance(cover, dict):
            if cover.get("resize") is not None:
                app_settings["cover_resize"] = _yaml_val_to_str(cover["resize"])
            if cover.get("generate") is not None:
                app_settings["cover_generate"] = _yaml_val_to_str(cover["generate"])

        screen = images.get("screen")
        if isinstance(screen, dict):
            for sk, ak in (("width", "screen_width"), ("height", "screen_height"), ("dpi", "screen_dpi")):
                if screen.get(sk) is not None:
                    app_settings[ak] = _yaml_val_to_str(screen[sk])

        for doc_key, app_key in (
            ("insert_soft_hyphen", "insert_soft_hyphen"),
            ("file_name_transliterate", "file_name_transliterate"),
            ("open_from_cover", "open_from_cover"),
            ("fix_zip", "fix_zip"),
            ("toc_type", "toc_type"),
        ):
            if doc_key in doc and doc[doc_key] is not None:
                app_settings[app_key] = _yaml_val_to_str(doc[doc_key])

        for block_name, key, app_key in [
            ("azw3", "compression", "azw3_compression"),
            ("azw3", "apnx", "azw3_apnx"),
            ("kfx", "compression", "kfx_compression"),
            ("markdown", "images", "markdown_images"),
            ("footnotes", "mode", "footnotes_mode"),
            ("dropcaps", "enable", "dropcaps_enable"),
            ("metainformation", "transliterate", "meta_transliterate"),
            ("annotation", "enable", "annotation_enable"),
            ("annotation", "in_toc", "annotation_in_toc"),
            ("toc_page", "placement", "toc_page_placement"),
            ("toc_page", "include_chapters_without_title", "toc_include_untitled"),
            ("page_map", "enable", "page_map_enable"),
            ("page_map", "size", "page_map_size"),
            ("page_map", "adobe_de", "page_map_adobe_de"),
        ]:
            blk = doc.get(block_name)
            if isinstance(blk, dict) and blk.get(key) is not None:
                app_settings[app_key] = _yaml_val_to_str(blk[key])

        tt = doc.get("text_transformations")
        if isinstance(tt, dict):
            for sub_key, app_key in (
                ("speech", "text_transform_speech"),
                ("dashes", "text_transform_dashes"),
                ("dialogue", "text_transform_dialogue"),
            ):
                sub_blk = tt.get(sub_key)
                if isinstance(sub_blk, dict) and sub_blk.get("enable") is not None:
                    app_settings[app_key] = _yaml_val_to_str(sub_blk["enable"])

        vig_blk = doc.get("vignettes")
        if isinstance(vig_blk, dict):
            flat_slots = {}
            for slot in VIGNETTE_SLOTS:
                group_name, key_name = slot.split(".", 1)
                grp = vig_blk.get(group_name)
                if isinstance(grp, dict) and grp.get(key_name) is not None:
                    flat_slots[slot] = grp.get(key_name)
            norm_slots = normalize_vignettes_map(flat_slots)
            has_any = any(bool(v) for v in norm_slots.values())
            app_settings["vignettes_enabled"] = "true" if has_any else "false"
            app_settings["vignettes_slots"] = norm_slots
            app_settings["vignettes_pack"] = detect_pack_from_slots(norm_slots) if has_any else VIGNETTE_PACK_NONE
    except Exception as e:
        logger.exception("Ошибка чтения FBC_CONFIG: %s", e)


def update_fbc_config_file(fbc_config_path, css_path, app_settings) -> bool:
    """Записывает настройки секций images, azw3, kfx, markdown, footnotes, dropcaps и текста в config.yaml."""
    if not os.path.exists(fbc_config_path):
        return False
    try:
        yaml = _create_yaml()
        with open(fbc_config_path, encoding="utf-8") as f:
            data = yaml.load(f)
        if not isinstance(data, CommentedMap):
            return False

        doc = data.get("document")
        if not isinstance(doc, CommentedMap):
            doc = CommentedMap()
            data["document"] = doc

        images = _ensure_subblock(doc, "images", [], before_keys=("markdown", "kfx", "azw3", "footnotes"))
        _insert_key_after(images, "remove_transparency", _to_bool(app_settings.get("remove_transparency", "false")), "use_broken")
        _insert_key_after(images, "rasterize_svg", _to_bool(app_settings.get("rasterize_svg", "false")), "remove_transparency")
        _insert_key_after(images, "raster_format", str(app_settings.get("raster_format", "auto")), "rasterize_svg")
        try:
            sf_val = max(0.25, min(4.0, float(app_settings.get("image_scale_factor", "1.0"))))
        except (TypeError, ValueError):
            sf_val = 1.0
        _insert_key_after(images, "scale_factor", sf_val, "raster_format")
        _insert_key_after(images, "fit_to_screen", _to_bool(app_settings.get("fit_to_screen", "false")), "scale_factor")
        _insert_key_after(images, "baseline_jpeg", _to_bool(app_settings.get("baseline_jpeg", "false")), "fit_to_screen")
        _insert_key_after(images, "grayscale", str(app_settings.get("grayscale", "none")), "baseline_jpeg")
        _insert_key_after(images, "optimize", _to_bool(app_settings.get("optimize_images", "true"), True), "grayscale")
        _insert_key_after(images, "jpeg_quality_level", _to_int(app_settings.get("jpeg_quality_level", "95"), 95), "optimize")

        screen = _ensure_subblock(images, "screen", [("width", 1264), ("height", 1680), ("dpi", 300)], before_keys=("cover",))
        screen["width"] = max(200, _to_int(app_settings.get("screen_width", "1264"), 1264))
        screen["height"] = max(200, _to_int(app_settings.get("screen_height", "1680"), 1680))
        screen["dpi"] = max(72, _to_int(app_settings.get("screen_dpi", "300"), 300))

        cover = _ensure_subblock(images, "cover", [("generate", False)], before_keys=())
        cover["generate"] = _to_bool(app_settings.get("cover_generate", "false"), False)
        _insert_key_after(cover, "resize", str(app_settings.get("cover_resize", "keepAR")), "generate")

        kfx = _ensure_subblock(doc, "kfx", [("compression", "none")], before_keys=("azw3", "footnotes"))
        kfx["compression"] = str(app_settings.get("kfx_compression", "none"))

        azw3 = _ensure_subblock(doc, "azw3", [("compression", "standard"), ("apnx", "none")], before_keys=("footnotes",))
        azw3["compression"] = str(app_settings.get("azw3_compression", "standard"))
        _insert_key_after(azw3, "apnx", str(app_settings.get("azw3_apnx", "none")), "compression")

        markdown = _ensure_subblock(doc, "markdown", [("images", "placeholder")], before_keys=("kfx", "azw3", "footnotes"))
        markdown["images"] = str(app_settings.get("markdown_images", "placeholder"))

        footnotes = _ensure_subblock(doc, "footnotes", [("mode", "float")], before_keys=("annotation", "toc_page", "dropcaps"))
        fn_mode = str(app_settings.get("footnotes_mode", "float"))
        if fn_mode in ("default", "float", "floatRenumbered"):
            footnotes["mode"] = fn_mode

        annotation = _ensure_subblock(doc, "annotation", [("enable", True)], before_keys=("toc_page", "dropcaps"))
        annotation["enable"] = _to_bool(app_settings.get("annotation_enable", "true"), True)
        annotation["in_toc"] = _to_bool(app_settings.get("annotation_in_toc", "false"), False)

        toc_page = _ensure_subblock(doc, "toc_page", [("placement", "after")], before_keys=("dropcaps",))
        toc_place = str(app_settings.get("toc_page_placement", "after"))
        if toc_place in ("none", "before", "after"):
            toc_page["placement"] = toc_place
        toc_page["include_chapters_without_title"] = _to_bool(app_settings.get("toc_include_untitled", "false"), False)

        page_map = _ensure_subblock(doc, "page_map", [("enable", True), ("size", 2300), ("adobe_de", False)], before_keys=("images",))
        page_map["enable"] = _to_bool(app_settings.get("page_map_enable", "true"), True)
        page_map["size"] = max(500, min(20000, _to_int(app_settings.get("page_map_size", "2300"), 2300)))
        page_map["adobe_de"] = _to_bool(app_settings.get("page_map_adobe_de", "false"), False)

        dropcaps = _ensure_subblock(doc, "dropcaps", [("enable", True)], before_keys=("text_transformations",))
        dropcaps["enable"] = _to_bool(app_settings.get("dropcaps_enable", "true"), True)

        vig_enabled = _to_bool(app_settings.get("vignettes_enabled", "false"), False)
        vig_slots = normalize_vignettes_map(app_settings.get("vignettes_slots")) if vig_enabled else {}
        if vig_enabled and not any(vig_slots.values()):
            pack_id = str(app_settings.get("vignettes_pack", VIGNETTE_PACK_NONE) or VIGNETTE_PACK_NONE).strip().lower()
            if pack_id and pack_id != VIGNETTE_PACK_NONE:
                vig_slots = get_pack_slot_mapping(pack_id)
        grouped_vig: dict[str, CommentedMap] = {}
        for slot in VIGNETTE_SLOTS:
            val = vig_slots.get(slot, "")
            if not val:
                continue
            group_name, key_name = slot.split(".", 1)
            if group_name not in grouped_vig:
                grouped_vig[group_name] = CommentedMap()
            grouped_vig[group_name][key_name] = DoubleQuotedScalarString(val)
        if grouped_vig:
            vig_map = CommentedMap()
            for group_name in ("book", "chapter", "section"):
                if group_name in grouped_vig:
                    vig_map[group_name] = grouped_vig[group_name]
            if "vignettes" in doc:
                doc["vignettes"] = vig_map
            else:
                _insert_key_after(doc, "vignettes", vig_map, "dropcaps")
        elif "vignettes" in doc:
            doc.pop("vignettes", None)
            doc.ca.items.pop("vignettes", None)

        tt = _ensure_subblock(doc, "text_transformations", [], before_keys=())
        for sub_key, app_key in (
            ("speech", "text_transform_speech"),
            ("dashes", "text_transform_dashes"),
            ("dialogue", "text_transform_dialogue"),
        ):
            sub_blk = _ensure_subblock(tt, sub_key, [("enable", False)], before_keys=())
            sub_blk["enable"] = _to_bool(app_settings.get(app_key, "false"), False)

        metainfo = _ensure_subblock(doc, "metainformation", [("transliterate", False)], before_keys=("page_map", "images"))
        if app_settings.get("title_template_mode") == "custom" and app_settings.get("title_template_tokens"):
            title_tpl_body = build_fbc_output_name_template(
                app_settings.get("title_template_tokens"),
                for_metadata_title=True,
            )
        elif app_settings.get("filename_mode") == "custom" and app_settings.get("filename_tokens"):
            title_tpl_body = build_fbc_output_name_template(
                app_settings.get("filename_tokens"),
                for_metadata_title=True,
            )
        else:
            title_tpl_body = textwrap.dedent(DEFAULT_TITLE_META_TEMPLATE)
        metainfo["title_template"] = LiteralScalarString(title_tpl_body.rstrip("\n") + "\n")
        metainfo["transliterate"] = _to_bool(app_settings.get("meta_transliterate", "false"), False)

        doc["fix_zip"] = _to_bool(app_settings.get("fix_zip", "false"), False)
        _insert_key_after(doc, "open_from_cover", _to_bool(app_settings.get("open_from_cover", "true"), True), "fix_zip")
        toc_t = str(app_settings.get("toc_type", "normal"))
        if toc_t in ("normal", "old_kindle", "flat"):
            _insert_key_after(doc, "toc_type", toc_t, "open_from_cover")
        _insert_key_after(doc, "file_name_transliterate", _to_bool(app_settings.get("file_name_transliterate", "false"), False), "output_name_template")
        _insert_key_after(doc, "insert_soft_hyphen", _to_bool(app_settings.get("insert_soft_hyphen", "false"), False), "file_name_transliterate")

        if app_settings.get("filename_mode") == "keep":
            _insert_key_after(doc, "output_name_template", DoubleQuotedScalarString(""), "stylesheet_path")
        else:
            if app_settings.get("filename_mode") == "custom" and app_settings.get("filename_tokens"):
                tpl_body = build_fbc_output_name_template(app_settings.get("filename_tokens"))
            else:
                tpl_body = textwrap.dedent(DEFAULT_OUTPUT_NAME_TEMPLATE)
            tpl_str = LiteralScalarString(tpl_body.rstrip("\n") + "\n")
            _insert_key_after(doc, "output_name_template", tpl_str, "stylesheet_path")

        css_norm = _normalize_stylesheet_path(fbc_config_path, css_path)
        _insert_key_after(doc, "stylesheet_path", DoubleQuotedScalarString(css_norm), "toc_type")

        buf = io.StringIO()
        yaml.dump(data, buf)
        atomic_write_text(fbc_config_path, buf.getvalue())
        return True
    except Exception as e:
        logger.exception("Ошибка сохранения FBC_CONFIG: %s", e)
        return False


def cleanup_stale_temp_dirs(
    prefixes=("versto_update_", "fbc_preview_", "fbc_gui_update_", "fbc_lan_cache_", "fbc_clean_"),
    max_age_sec=86400,
    temp_root=None,
):
    """Удаляет устаревшие временные каталоги превью и обновлений старше max_age_sec в TEMP."""
    root_dir = temp_root or tempfile.gettempdir()
    if not root_dir or not os.path.isdir(root_dir):
        return 0
    cutoff = time.time() - max(0, float(max_age_sec))
    removed = 0
    try:
        entries = list(os.scandir(root_dir))
    except OSError as e:
        logger.debug("Не удалось просканировать временный каталог %s: %s", root_dir, e)
        return 0
    for entry in entries:
        try:
            if not entry.is_dir(follow_symlinks=False):
                continue
            if not any(entry.name.startswith(pref) for pref in prefixes):
                continue
            st = entry.stat(follow_symlinks=False)
            if st.st_mtime <= cutoff:
                shutil.rmtree(entry.path, ignore_errors=True)
                if not os.path.exists(entry.path):
                    removed += 1
        except OSError as e:
            logger.debug("Не удалось очистить временный каталог %s: %s", entry.path, e)
    return removed
