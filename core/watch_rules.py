"""Правила Watch Folder, проверки файлов, хранилище состояния и изолированное окружение конвертации."""

from __future__ import annotations

import copy
import json
import os
import shutil
import threading
import time
import uuid
import zipfile

try:
    from PyQt6.QtCore import QFile
except ImportError:
    QFile = None

from core.config import (
    atomic_write_text,
    update_fbc_config_file,
)
from core.cover_studio import TEMPLATES as COVER_TEMPLATES
from core.css_preview import generate_css_content as build_css_content
from core.css_preview import get_default_css_ui_state
from core.logger import get_logger
from core.metadata_lookup import (
    DEFAULT_ENABLED_PROVIDERS,
    DEFAULT_PROVIDER_ORDER,
)
from core.presets import apply_preset_to_settings, list_presets, load_preset_file
from core.watch_enrich import WATCH_ENRICH_MODES

logger = get_logger("watch_folder")

PRESET_CURRENT_TOKEN = "__current__"
WATCH_DELIVERY_MODES = ("folder", "email", "device_sync")
WATCH_POST_ACTIONS = ("move_processed", "keep", "trash")
WATCH_CLEAN_MODES = ("off", "high", "all")
WATCH_SUPPORTED_EXTS = (".fb2", ".fb3", ".zip", ".epub", ".docx", ".txt", ".md", ".mobi", ".prc", ".azw", ".azw3", ".cbz", ".cbr")
WATCH_IGNORED_TEMP_EXTS = (
    ".crdownload",
    ".part",
    ".download",
    ".tmp",
    ".temp",
    ".opdownload",
    ".filepart",
    ".!qb",
)
WATCH_INTERNAL_SUBDIRS = ("Processed", "Failed", "Converted")

WATCH_STATE_FILENAME = "watch_state.json"
WATCH_RETRY_BASE_SEC = 30.0
WATCH_RETRY_MAX_SEC = 600.0
MAX_WATCHED_SUBDIRS = 256


def normalize_watch_rule(raw):
    """Приводит описание правила Watch Folder к канонической схеме с безопасными дефолтами."""
    src = raw if isinstance(raw, dict) else {}
    rule_id = str(src.get("id") or "").strip() or uuid.uuid4().hex[:12]
    folder = str(src.get("folder") or "").strip()
    name = str(src.get("name") or "").strip()
    if not name and folder:
        name = os.path.basename(os.path.normpath(folder)) or folder

    preset_name = str(src.get("preset_name") or "").strip() or PRESET_CURRENT_TOKEN
    delivery_mode = str(src.get("delivery_mode") or "folder").strip().lower()
    if delivery_mode not in WATCH_DELIVERY_MODES:
        delivery_mode = "folder"

    post_action = str(src.get("post_action") or "move_processed").strip().lower()
    if post_action not in WATCH_POST_ACTIONS:
        post_action = "move_processed"

    dev_mode = str(src.get("device_sync_mode") or "").strip().lower()
    if dev_mode not in ("", "mtp", "usb", "folder", "remarkable", "webdav", "sftp", "koreader"):
        dev_mode = ""

    enrich_mode = str(src.get("auto_enrich_mode") or "off").strip().lower()
    if enrich_mode not in WATCH_ENRICH_MODES:
        enrich_mode = "off"

    try:
        min_conf = float(src.get("enrich_min_confidence", 0.88))
    except (TypeError, ValueError):
        min_conf = 0.88
    min_conf = round(max(0.50, min(0.99, min_conf)), 2)

    raw_provs = src.get("enrich_providers")
    if isinstance(raw_provs, (list, tuple)):
        valid_provs = [
            str(p).strip().lower()
            for p in raw_provs
            if str(p).strip().lower() in DEFAULT_PROVIDER_ORDER
        ]
        enrich_providers = list(dict.fromkeys(valid_provs)) or list(DEFAULT_ENABLED_PROVIDERS)
    else:
        enrich_providers = list(DEFAULT_ENABLED_PROVIDERS)

    try:
        enrich_timeout = float(src.get("enrich_timeout_sec", 10.0))
    except (TypeError, ValueError):
        enrich_timeout = 10.0
    enrich_timeout = round(max(3.0, min(30.0, enrich_timeout)), 1)

    fb_tpl = str(src.get("fallback_cover_template") or "eink_minimal").strip()
    if fb_tpl not in COVER_TEMPLATES:
        fb_tpl = "eink_minimal"

    clean_mode = str(src.get("auto_clean_mode") or "off").strip().lower()
    if clean_mode not in WATCH_CLEAN_MODES:
        clean_mode = "off"

    return {
        "id": rule_id,
        "enabled": bool(src.get("enabled", True)),
        "name": name,
        "folder": folder,
        "recursive": bool(src.get("recursive", False)),
        "preset_name": preset_name,
        "delivery_mode": delivery_mode,
        "output_dir": str(src.get("output_dir") or "").strip(),
        "email_to": str(src.get("email_to") or "").strip(),
        "device_sync_mode": dev_mode,
        "device_sync_target": str(src.get("device_sync_target") or "").strip(),
        "post_action": post_action,
        "auto_repair": bool(src.get("auto_repair", False)),
        "auto_clean_mode": clean_mode,
        "auto_typography_enabled": bool(src.get("auto_typography_enabled", False)),
        "auto_typography_ocr": bool(src.get("auto_typography_ocr", True)),
        "auto_typography_dialogues": bool(src.get("auto_typography_dialogues", True)),
        "auto_typography_punct": bool(src.get("auto_typography_punct", True)),
        "auto_typography_yoficate": bool(src.get("auto_typography_yoficate", False)),
        "auto_enrich_mode": enrich_mode,
        "enrich_min_confidence": min_conf,
        "enrich_providers": enrich_providers,
        "enrich_timeout_sec": enrich_timeout,
        "fallback_cover_enabled": bool(src.get("fallback_cover_enabled", False)),
        "fallback_cover_template": fb_tpl,
        "fallback_cover_series_color": bool(src.get("fallback_cover_series_color", True)),
        "write_back_source": bool(src.get("write_back_source", False)),
    }


def normalize_watch_rules(raw_list):
    """Нормализует список правил Watch Folder и отфильтровывает некорректные записи."""
    if not isinstance(raw_list, list):
        return []
    result = []
    seen_ids = set()
    for item in raw_list:
        if not isinstance(item, dict):
            continue
        rule = normalize_watch_rule(item)
        if not rule["folder"]:
            continue
        if rule["id"] in seen_ids:
            rule["id"] = uuid.uuid4().hex[:12]
        seen_ids.add(rule["id"])
        result.append(rule)
    return result


def _is_strict_subpath(child_path, parent_dir):
    """Возвращает True, если child_path находится строго внутри parent_dir."""
    if not child_path or not parent_dir:
        return False
    try:
        abs_child = os.path.normcase(os.path.abspath(child_path))
        abs_parent = os.path.normcase(os.path.abspath(parent_dir))
        if abs_child == abs_parent:
            return False
        return os.path.commonpath([abs_child, abs_parent]) == abs_parent
    except ValueError:
        return False


def is_ignored_watch_path(filepath, watch_root, output_dir=""):
    """Возвращает True для служебных, скрытых, временных файлов, внутренних подпапок и вложенной output_dir."""
    if not filepath:
        return True
    name = os.path.basename(filepath)
    if not name or name.startswith(".") or name.startswith("~$") or name.startswith("._"):
        return True
    low = name.lower()
    if any(low.endswith(ext) for ext in WATCH_IGNORED_TEMP_EXTS):
        return True
    if watch_root:
        try:
            rel = os.path.relpath(os.path.abspath(filepath), os.path.abspath(watch_root))
            parts = rel.split(os.sep)
            if parts and parts[0] in WATCH_INTERNAL_SUBDIRS:
                return True
            if any(p.startswith(".") for p in parts):
                return True
        except ValueError:
            pass
        if output_dir and _is_strict_subpath(output_dir, watch_root) and _is_strict_subpath(filepath, output_dir):
            return True
    return False


def is_supported_watch_book(filepath):
    """Проверяет, является ли путь поддерживаемым файлом книги (.fb2, .zip или .epub)."""
    if not filepath or not os.path.isfile(filepath):
        return False
    return filepath.lower().endswith(WATCH_SUPPORTED_EXTS)


def is_file_readable_and_ready(filepath):
    """Проверяет, что файл не пуст, доступен для чтения и валиден как ZIP/PalmDB для контейнерных форматов."""
    try:
        st = os.stat(filepath)
        if st.st_size <= 0:
            return False
        with open(filepath, "rb") as fh:
            head = fh.read(80)
            if not head:
                return False
        low = filepath.lower()
        if low.endswith((".zip", ".epub", ".docx", ".cbz", ".fb3")):
            if not zipfile.is_zipfile(filepath):
                return False
            with zipfile.ZipFile(filepath, "r") as zf:
                zf.infolist()
        elif low.endswith(".cbr"):
            from core.comic_rar import is_valid_cbr_file

            if not is_valid_cbr_file(filepath):
                return False
        elif low.endswith((".mobi", ".prc", ".azw", ".azw3")):
            if st.st_size < 78 or len(head) < 68 or head[60:68] not in (b"BOOKMOBI", b"TEXtREAd"):
                return False
        return True
    except (OSError, zipfile.BadZipFile):
        return False


def _unique_dest_path(dest_dir, filename):
    """Возвращает путь внутри dest_dir без перезаписи существующего файла."""
    os.makedirs(dest_dir, exist_ok=True)
    candidate = os.path.join(dest_dir, filename)
    if not os.path.exists(candidate):
        return candidate
    stem, ext = os.path.splitext(filename)
    idx = 2
    while True:
        candidate = os.path.join(dest_dir, f"{stem} ({idx}){ext}")
        if not os.path.exists(candidate):
            return candidate
        idx += 1


def apply_post_action(src_path, watch_root, post_action, *, success=True):
    """Выполняет действие с исходным файлом после обработки: move_processed / keep / trash."""
    if not src_path or not os.path.isfile(src_path):
        return None
    action = str(post_action or "move_processed").lower()
    if action == "keep":
        return src_path

    if not success:
        failed_dir = os.path.join(watch_root, "Failed")
        dst = _unique_dest_path(failed_dir, os.path.basename(src_path))
        shutil.move(src_path, dst)
        return dst

    if action == "trash" and QFile is not None:
        try:
            ok, trash_path = QFile.moveToTrash(src_path)
            if ok:
                return trash_path or ""
        except Exception as e:
            logger.warning("Не удалось переместить в Корзину %s (%s); перенос в Processed/", src_path, e)

    processed_dir = os.path.join(watch_root, "Processed")
    dst = _unique_dest_path(processed_dir, os.path.basename(src_path))
    shutil.move(src_path, dst)
    return dst


class WatchStateStore:
    """Хранилище состояния уже обработанных файлов (watch_state.json) для исключения повторной конвертации."""

    MAX_ENTRIES_PER_RULE = 5000

    def __init__(self, state_path):
        self.state_path = state_path
        self._lock = threading.Lock()
        self._data = {"version": 1, "rules": {}}
        self.load()

    @staticmethod
    def _norm_key(filepath):
        return os.path.normcase(os.path.abspath(filepath))

    def load(self):
        with self._lock:
            if not self.state_path or not os.path.isfile(self.state_path):
                return
            try:
                with open(self.state_path, encoding="utf-8") as fh:
                    raw = json.load(fh)
                if isinstance(raw, dict) and isinstance(raw.get("rules"), dict):
                    self._data = raw
            except Exception as e:
                logger.warning("Не удалось прочитать %s: %s", self.state_path, e)

    def save(self):
        if not self.state_path:
            return
        with self._lock:
            payload = json.dumps(self._data, ensure_ascii=False, indent=2)
        try:
            atomic_write_text(self.state_path, payload)
        except Exception as e:
            logger.warning("Не удалось сохранить %s: %s", self.state_path, e)

    def is_processed(self, rule_id, filepath, size, mtime):
        key = self._norm_key(filepath)
        with self._lock:
            rec = (self._data.get("rules") or {}).get(rule_id, {}).get(key)
            if not isinstance(rec, dict):
                return False
            return (
                int(rec.get("size", -1)) == int(size)
                and abs(float(rec.get("mtime", -1.0)) - float(mtime)) < 0.01
            )

    def mark_processed(self, rule_id, filepath, size, mtime, status="ok", error=""):
        self.mark_processed_batch(
            rule_id,
            [{"path": filepath, "size": size, "mtime": mtime, "status": status, "error": error}],
        )

    def mark_processed_batch(self, rule_id, entries):
        """Помечает пакет файлов обработанными с одной атомарной записью watch_state.json."""
        if not entries:
            return
        now_ts = int(time.time())
        with self._lock:
            rules_map = self._data.setdefault("rules", {})
            rule_bucket = rules_map.setdefault(rule_id, {})
            for item in entries:
                key = self._norm_key(item["path"])
                rule_bucket[key] = {
                    "size": int(item["size"]),
                    "mtime": float(item["mtime"]),
                    "status": str(item.get("status", "ok")),
                    "error": str(item.get("error", "") or "")[:300],
                    "processed_at": now_ts,
                }
            if len(rule_bucket) > self.MAX_ENTRIES_PER_RULE:
                sorted_keys = sorted(
                    rule_bucket.keys(),
                    key=lambda k: rule_bucket[k].get("processed_at", 0),
                )
                for old_k in sorted_keys[: len(rule_bucket) - self.MAX_ENTRIES_PER_RULE]:
                    rule_bucket.pop(old_k, None)
        self.save()

    def prune_unknown_rules(self, valid_rule_ids):
        valid = set(valid_rule_ids or ())
        changed = False
        with self._lock:
            rules_map = self._data.get("rules") or {}
            for rid in list(rules_map.keys()):
                if rid not in valid:
                    rules_map.pop(rid, None)
                    changed = True
        if changed:
            self.save()


def _extract_title_style_params(app_settings):
    css_state = app_settings.get("css_ui_state")
    if not isinstance(css_state, dict):
        css_state = get_default_css_ui_state()
    else:
        css_state = {**get_default_css_ui_state(), **css_state}
    return {
        "h1_sz": css_state.get("h1_sz", "150%"),
        "h1_cl": css_state.get("h1_cl", "black"),
        "h1_al": css_state.get("h1_al", "center"),
        "auth_sz": css_state.get("auth_sz", "110%"),
        "auth_cl": css_state.get("auth_cl", "dimgray"),
        "auth_al": css_state.get("auth_al", "center"),
        "auth_style": css_state.get("auth_style", "italic"),
    }


def build_isolated_conversion_env(
    work_dir,
    base_config_path,
    base_css_path,
    fonts_dir,
    base_app_settings,
    presets_dir,
    preset_name,
):
    """
    Создаёт изолированную копию config.yaml и ebook_styles.css в work_dir под указанный пресет,
    не затрагивая активные настройки и файлы главного окна.
    """
    os.makedirs(work_dir, exist_ok=True)
    merged = copy.deepcopy(base_app_settings or {})
    tmp_cfg = os.path.join(work_dir, "config.yaml")
    tmp_css = os.path.join(work_dir, "ebook_styles.css")

    if base_config_path and os.path.isfile(base_config_path):
        shutil.copy2(base_config_path, tmp_cfg)
    else:
        atomic_write_text(tmp_cfg, "version: 1\n")

    preset_payload = None
    if preset_name and preset_name != PRESET_CURRENT_TOKEN and presets_dir:
        for item in list_presets(presets_dir):
            if item.get("name") == preset_name and item.get("path"):
                try:
                    preset_payload = load_preset_file(item["path"])
                except Exception as e:
                    logger.warning("Не удалось загрузить пресет '%s': %s", preset_name, e)
                break

    if preset_payload is not None:
        apply_preset_to_settings(merged, preset_payload)
        css_content = preset_payload.get("css_content") or ""
        preset_settings = preset_payload.get("settings") or {}
        if css_content:
            atomic_write_text(tmp_css, css_content)
        elif isinstance(preset_settings.get("css_ui_state"), dict) and preset_settings["css_ui_state"]:
            merged_css_state = {**get_default_css_ui_state(), **preset_settings["css_ui_state"]}
            atomic_write_text(tmp_css, build_css_content(merged_css_state, fonts_dir or ""))
        elif base_css_path and os.path.isfile(base_css_path):
            shutil.copy2(base_css_path, tmp_css)
        else:
            atomic_write_text(tmp_css, build_css_content(get_default_css_ui_state(), fonts_dir or ""))
    else:
        if base_css_path and os.path.isfile(base_css_path):
            shutil.copy2(base_css_path, tmp_css)
        else:
            atomic_write_text(tmp_css, build_css_content(get_default_css_ui_state(), fonts_dir or ""))

    update_fbc_config_file(tmp_cfg, tmp_css, merged)
    return merged, tmp_cfg, tmp_css, _extract_title_style_params(merged)
