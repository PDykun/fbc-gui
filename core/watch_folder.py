"""Фоновый мониторинг папок автоконвертации (Watch Folder) с изолированным применением пресетов и доставкой."""

import copy
import os
import threading
import time
from collections import deque

try:
    from PyQt6.QtCore import QFile, QFileSystemWatcher, QObject, QThread, QTimer, pyqtSignal
    HAS_PYQT = True
except ImportError:
    QFile = None
    QFileSystemWatcher = None
    QObject = object
    QThread = object
    QTimer = None
    HAS_PYQT = False

    def pyqtSignal(*_args, **_kwargs):
        return None

from core.app_identity import APP_NAME
from core.device_sync import DEVICE_SYNC_EXEC_LOCK as DEVICE_SYNC_EXEC_LOCK
from core.fb2_processor import convert_book_file as convert_book_file
from core.logger import get_logger
from core.metadata_lookup import (
    fetch_candidate_covers,
    search_book_metadata,
)
from core.watch_enrich import (
    _TITLE_NOISE_RE as _TITLE_NOISE_RE,
)
from core.watch_enrich import (
    WATCH_ENRICH_CONFIDENCE_PRESETS as WATCH_ENRICH_CONFIDENCE_PRESETS,
)
from core.watch_enrich import (
    WATCH_ENRICH_MODES as WATCH_ENRICH_MODES,
)
from core.watch_enrich import (
    _merge_empty_meta_fields as _merge_empty_meta_fields,
)
from core.watch_enrich import (
    _needs_enrichment as _needs_enrichment,
)
from core.watch_enrich import (
    _norm_match_text as _norm_match_text,
)
from core.watch_enrich import (
    match_best_enrich_candidate as match_best_enrich_candidate,
)
from core.watch_enrich import (
    prepare_watch_book_item as _prepare_watch_book_item,
)
from core.watch_rules import (  # noqa: F401
    MAX_WATCHED_SUBDIRS,
    PRESET_CURRENT_TOKEN,
    WATCH_CLEAN_MODES,
    WATCH_DELIVERY_MODES,
    WATCH_IGNORED_TEMP_EXTS,
    WATCH_INTERNAL_SUBDIRS,
    WATCH_POST_ACTIONS,
    WATCH_RETRY_BASE_SEC,
    WATCH_RETRY_MAX_SEC,
    WATCH_STATE_FILENAME,
    WATCH_SUPPORTED_EXTS,
    WatchStateStore,
    _extract_title_style_params,
    _is_strict_subpath,
    _unique_dest_path,
    apply_post_action,
    build_isolated_conversion_env,
    is_file_readable_and_ready,
    is_ignored_watch_path,
    is_supported_watch_book,
    normalize_watch_rule,
    normalize_watch_rules,
)
from core.watch_workers import WatchJobWorker, WatchScanWorker

logger = get_logger("watch_folder")


def prepare_watch_book_item(
    item_data,
    xml_bytes,
    rule,
    base_app_settings=None,
    *,
    fonts_dir=None,
    base_dir=None,
    enrich_cache=None,
    cancel_event=None,
):
    """Фасад предконвертационной подготовки книги с сохранением точек подмены в core.watch_folder."""
    return _prepare_watch_book_item(
        item_data,
        xml_bytes,
        rule,
        base_app_settings=base_app_settings,
        fonts_dir=fonts_dir,
        base_dir=base_dir,
        enrich_cache=enrich_cache,
        cancel_event=cancel_event,
        normalize_rule_fn=normalize_watch_rule,
        search_metadata_fn=search_book_metadata,
        fetch_covers_fn=fetch_candidate_covers,
    )


class WatchFolderManager(QObject):
    """Координатор нескольких папок автоконвертации с QFileSystemWatcher, fallback-опросом и debounce."""

    status_changed = pyqtSignal()
    activity_changed = pyqtSignal(bool, str)
    batch_completed = pyqtSignal(dict)
    folder_error = pyqtSignal(str, str)

    def __init__(
        self,
        *,
        base_dir,
        get_fbc_cmd,
        get_app_settings,
        fbc_config_path,
        css_path,
        fonts_dir,
        presets_dir,
        app_name=APP_NAME,
        app_version="",
        poll_interval_ms=5000,
        stability_interval_ms=1500,
        parent=None,
    ):
        super().__init__(parent)
        self.base_dir = base_dir
        self._get_fbc_cmd = get_fbc_cmd
        self._get_app_settings = get_app_settings
        self.fbc_config_path = fbc_config_path
        self.css_path = css_path
        self.fonts_dir = fonts_dir
        self.presets_dir = presets_dir
        self.app_name = app_name
        self.app_version = app_version

        self.state_store = WatchStateStore(os.path.join(base_dir, WATCH_STATE_FILENAME) if base_dir else "")
        self._rules = []
        self._paused = False
        self._running = False
        self._rule_statuses = {}
        self._pending_files = {}  # (rule_id, norm_path) -> {"path": str, "size": int, "mtime": float, "stable": int}
        self._in_flight_files = set()  # {(rule_id, norm_path)} файлов в очереди или обработке
        self._ignored_outputs_lock = threading.Lock()
        self._ignored_outputs = set()  # {(rule_id, norm_path)} создаваемых выходных файлов (output_dir == watch_root)
        self._retry_backoff = {}  # (rule_id, norm_path) -> {"attempts": int, "next_retry_at": float}
        self._job_queue = deque()
        self._active_worker = None
        self._scan_worker = None
        self._pending_scan_rules = []
        self._pending_scan_collect_watch_dirs = False
        self._active_label = ""
        self.recent_history = deque(maxlen=10)

        self._fs_watcher = QFileSystemWatcher(self)
        self._fs_watcher.directoryChanged.connect(self._on_directory_changed)

        self._poll_timer = QTimer(self)
        self._poll_timer.setInterval(int(poll_interval_ms))
        self._poll_timer.timeout.connect(self.scan_all_rules)

        self._stability_timer = QTimer(self)
        self._stability_timer.setInterval(int(stability_interval_ms))
        self._stability_timer.timeout.connect(self._check_pending_stability)

    @property
    def rules(self):
        return list(self._rules)

    @property
    def paused(self):
        return self._paused

    def active_rules_count(self):
        return sum(1 for r in self._rules if r.get("enabled"))

    def get_rule_status(self, rule_id):
        return self._rule_statuses.get(rule_id, "disabled")

    def set_rules(self, rules):
        self._rules = normalize_watch_rules(rules)
        valid_ids = {r["id"] for r in self._rules}
        self.state_store.prune_unknown_rules(valid_ids)
        for k in list(self._retry_backoff.keys()):
            if k[0] not in valid_ids:
                self._retry_backoff.pop(k, None)
        self._rewatch_directories()
        if self._running and not self._paused:
            self.scan_all_rules()
        self.status_changed.emit()

    def set_paused(self, paused):
        self._paused = bool(paused)
        if not self._paused and self._running:
            self.scan_all_rules()
            self._start_next_job()
        self.status_changed.emit()

    def start(self):
        self._running = True
        self._rewatch_directories()
        if not self._poll_timer.isActive():
            self._poll_timer.start()
        if not self._paused:
            self.scan_all_rules()
        self.status_changed.emit()

    def stop(self, timeout_ms=3000):
        from core.workers import stop_qthread_safely

        self._running = False
        self._poll_timer.stop()
        self._stability_timer.stop()
        dirs = self._fs_watcher.directories()
        if dirs:
            self._fs_watcher.removePaths(dirs)
        self._job_queue.clear()
        self._pending_files.clear()
        self._in_flight_files.clear()
        with self._ignored_outputs_lock:
            self._ignored_outputs.clear()
        self._retry_backoff.clear()
        self._pending_scan_rules = []
        self._pending_scan_collect_watch_dirs = False
        scan_worker = self._scan_worker
        self._scan_worker = None
        if scan_worker is not None:
            stop_qthread_safely(scan_worker, timeout_ms=timeout_ms, label="WatchScanWorker")
        active_worker = self._active_worker
        self._active_worker = None
        if active_worker is not None:
            stop_qthread_safely(active_worker, timeout_ms=timeout_ms, label="WatchJobWorker")
        self.status_changed.emit()

    def _rewatch_directories(self):
        current = self._fs_watcher.directories()
        if current:
            self._fs_watcher.removePaths(current)
        self._rule_statuses.clear()

        active_rules = []
        for rule in self._rules:
            rid = rule["id"]
            if not rule.get("enabled"):
                self._rule_statuses[rid] = "disabled"
                continue
            folder = rule.get("folder", "")
            if not folder or not os.path.isdir(folder):
                self._rule_statuses[rid] = "missing"
                continue
            self._rule_statuses[rid] = "paused" if self._paused else "active"
            active_rules.append(rule)

        if active_rules and self._running:
            self._start_background_scan(active_rules, collect_watch_dirs=True)

    def _on_directory_changed(self, changed_dir):
        if not self._running or self._paused:
            return
        norm_changed = os.path.normcase(os.path.abspath(changed_dir))
        matched_rules = []
        for rule in self._rules:
            if not rule.get("enabled"):
                continue
            rfolder = rule.get("folder", "")
            if not rfolder:
                continue
            norm_root = os.path.normcase(os.path.abspath(rfolder))
            if norm_changed == norm_root or (rule.get("recursive") and norm_changed.startswith(norm_root + os.sep)):
                matched_rules.append(rule)
        if matched_rules:
            self._start_background_scan(matched_rules)

    def scan_all_rules(self):
        if not self._running or self._paused:
            return
        enabled_rules = [rule for rule in self._rules if rule.get("enabled")]
        if enabled_rules:
            self._start_background_scan(enabled_rules)

    def _start_background_scan(self, rules, *, collect_watch_dirs=False):
        if not rules or not self._running:
            return
        if self._paused and not collect_watch_dirs:
            return
        if self._scan_worker is not None and self._scan_worker.isRunning():
            seen = {r["id"] for r in self._pending_scan_rules}
            for r in rules:
                if r["id"] not in seen:
                    self._pending_scan_rules.append(r)
                    seen.add(r["id"])
            if collect_watch_dirs:
                self._pending_scan_collect_watch_dirs = True
            return
        worker = WatchScanWorker(rules, collect_watch_dirs=collect_watch_dirs, parent=self)
        self._scan_worker = worker
        worker.scan_finished.connect(self._on_background_scan_finished)
        worker.start()

    def _rule_output_dir(self, rule_id):
        for rule in self._rules:
            if rule.get("id") == rule_id:
                if rule.get("delivery_mode") == "folder":
                    return rule.get("output_dir", "")
                return ""
        return ""

    def _on_background_scan_finished(self, results):
        worker = self._scan_worker
        self._scan_worker = None
        if worker is not None:
            try:
                worker.wait(500)
                worker.deleteLater()
            except RuntimeError:
                pass
        if not self._running:
            return
        watch_dirs = []
        for res in (results or []):
            rid = res.get("rule_id", "")
            folder = res.get("folder", "")
            status = res.get("status", "")
            if status == "missing":
                self._rule_statuses[rid] = "missing"
                continue
            if status == "permission_error":
                if self._rule_statuses.get(rid) != "permission_error":
                    self._rule_statuses[rid] = "permission_error"
                    self.folder_error.emit(rid, folder)
                continue
            if status != "ok":
                continue
            res_watch_dirs = res.get("watch_dirs") or []
            if res_watch_dirs:
                watch_dirs.extend(res_watch_dirs)
            if not self._paused:
                self._ingest_rule_candidates(rid, folder, res.get("files") or [], output_dir=self._rule_output_dir(rid))
        if watch_dirs:
            existing = set(self._fs_watcher.directories())
            to_add = [d for d in dict.fromkeys(watch_dirs) if d not in existing and os.path.isdir(d)]
            if to_add:
                self._fs_watcher.addPaths(to_add)
        if self._pending_scan_rules:
            queued = self._pending_scan_rules
            collect = self._pending_scan_collect_watch_dirs
            self._pending_scan_rules = []
            self._pending_scan_collect_watch_dirs = False
            self._start_background_scan(queued, collect_watch_dirs=collect)

    def _register_in_flight_output(self, rule_id, filepath):
        if not rule_id or not filepath:
            return
        key = (rule_id, os.path.normcase(os.path.abspath(filepath)))
        with self._ignored_outputs_lock:
            self._ignored_outputs.add(key)

    def _is_ignored_output(self, rule_id, filepath):
        key = (rule_id, os.path.normcase(os.path.abspath(filepath)))
        with self._ignored_outputs_lock:
            return key in self._ignored_outputs

    def _ingest_rule_candidates(self, rid, folder, candidates, output_dir=""):
        self._rule_statuses[rid] = "paused" if self._paused else "active"
        found_new = False
        for fp in candidates:
            if is_ignored_watch_path(fp, folder, output_dir=output_dir) or not is_supported_watch_book(fp):
                continue
            if self._is_ignored_output(rid, fp):
                continue
            try:
                st = os.stat(fp)
            except OSError:
                continue
            if self.state_store.is_processed(rid, fp, st.st_size, st.st_mtime):
                continue
            key = (rid, os.path.normcase(os.path.abspath(fp)))
            if key in self._in_flight_files:
                continue
            backoff = self._retry_backoff.get(key)
            if backoff and time.monotonic() < backoff.get("next_retry_at", 0.0):
                continue
            if key not in self._pending_files:
                self._pending_files[key] = {
                    "path": fp,
                    "size": st.st_size,
                    "mtime": st.st_mtime,
                    "stable": 0,
                }
                found_new = True

        if found_new and not self._stability_timer.isActive():
            self._stability_timer.start()

    def _check_pending_stability(self):
        if not self._pending_files:
            self._stability_timer.stop()
            return
        if self._paused or not self._running:
            return

        ready_by_rule = {}
        to_remove = []

        for key, info in list(self._pending_files.items()):
            rid, _ = key
            fp = info["path"]
            if not os.path.isfile(fp) or self._is_ignored_output(rid, fp):
                to_remove.append(key)
                continue
            try:
                st = os.stat(fp)
            except OSError:
                to_remove.append(key)
                continue
            if self.state_store.is_processed(rid, fp, st.st_size, st.st_mtime):
                to_remove.append(key)
                continue

            if st.st_size == info["size"] and abs(st.st_mtime - info["mtime"]) < 0.01:
                info["stable"] += 1
            else:
                info["size"] = st.st_size
                info["mtime"] = st.st_mtime
                info["stable"] = 0

            if info["stable"] >= 1:
                if is_file_readable_and_ready(fp):
                    ready_by_rule.setdefault(rid, []).append(fp)
                    to_remove.append(key)
                else:
                    info["unreadable_checks"] = int(info.get("unreadable_checks", 0)) + 1
                    if info["unreadable_checks"] >= 20:
                        logger.warning(
                            "Watch Folder: файл '%s' остаётся недоступен/повреждён после %d проверок; отложен",
                            os.path.basename(fp),
                            info["unreadable_checks"],
                        )
                        prev = self._retry_backoff.get(key) or {}
                        attempts = int(prev.get("attempts", 0)) + 1
                        delay = min(WATCH_RETRY_MAX_SEC, WATCH_RETRY_BASE_SEC * (2 ** (attempts - 1)))
                        self._retry_backoff[key] = {
                            "attempts": attempts,
                            "next_retry_at": time.monotonic() + delay,
                        }
                        to_remove.append(key)

        for key in to_remove:
            self._pending_files.pop(key, None)
        if not self._pending_files:
            self._stability_timer.stop()

        if ready_by_rule:
            rules_by_id = {r["id"]: r for r in self._rules if r.get("enabled")}
            for rid, paths in ready_by_rule.items():
                rule = rules_by_id.get(rid)
                if rule and paths:
                    sorted_paths = sorted(paths)
                    for fp in sorted_paths:
                        self._in_flight_files.add((rid, os.path.normcase(os.path.abspath(fp))))
                    self._job_queue.append((copy.deepcopy(rule), sorted_paths))
            self._start_next_job()

    def _start_next_job(self):
        if self._paused or not self._running:
            return
        if self._active_worker is not None and self._active_worker.isRunning():
            return

        next_job = None
        while self._job_queue:
            rule, filepaths = self._job_queue.popleft()
            rid = rule["id"]
            filtered = []
            for fp in filepaths:
                norm_key = (rid, os.path.normcase(os.path.abspath(fp)))
                if not os.path.isfile(fp) or self._is_ignored_output(rid, fp):
                    self._in_flight_files.discard(norm_key)
                    continue
                try:
                    st = os.stat(fp)
                except OSError:
                    self._in_flight_files.discard(norm_key)
                    continue
                if self.state_store.is_processed(rid, fp, st.st_size, st.st_mtime):
                    self._in_flight_files.discard(norm_key)
                    continue
                filtered.append(fp)
            if filtered:
                next_job = (rule, filtered)
                break

        if next_job is None:
            self._active_label = ""
            self.activity_changed.emit(False, "")
            self.status_changed.emit()
            return

        rule, filepaths = next_job
        self._active_label = rule.get("name") or os.path.basename(rule["folder"])
        worker = WatchJobWorker(
            rule,
            filepaths,
            fbc_cmd=self._get_fbc_cmd(),
            base_config_path=self.fbc_config_path,
            base_css_path=self.css_path,
            fonts_dir=self.fonts_dir,
            presets_dir=self.presets_dir,
            base_dir=self.base_dir,
            base_app_settings=self._get_app_settings(),
            app_name=self.app_name,
            app_version=self.app_version,
            on_output_path=self._register_in_flight_output,
            parent=self,
        )
        self._active_worker = worker
        worker.job_finished.connect(self._on_job_finished)
        self.activity_changed.emit(True, self._active_label)
        self.status_changed.emit()
        worker.start()

    def _on_job_finished(self, summary):
        worker = self._active_worker
        self._active_worker = None
        worker_paths = list(getattr(worker, "filepaths", None) or []) if worker is not None else []
        if worker is not None:
            try:
                worker.wait(500)
                worker.deleteLater()
            except RuntimeError:
                pass

        rule_id = summary.get("rule_id", "")
        for fp in worker_paths:
            self._in_flight_files.discard((rule_id, os.path.normcase(os.path.abspath(fp))))
        for rec in summary.get("processed_sources") or []:
            if rec.get("path"):
                self._in_flight_files.discard((rule_id, os.path.normcase(os.path.abspath(rec["path"]))))
        batch_state_entries = []
        now_mono = time.monotonic()
        now_ts = int(time.time())
        for rec in summary.get("processed_sources") or []:
            bkey = (rule_id, os.path.normcase(os.path.abspath(rec["path"])))
            err_stage = rec.get("error_stage")
            # Применяем retry_backoff только для ошибок доставки (delivery), но не для ошибок конвертации (convert)
            if not rec.get("ok") and summary.get("delivery_mode") == "device_sync" and err_stage != "convert":
                prev = self._retry_backoff.get(bkey) or {}
                attempts = int(prev.get("attempts", 0)) + 1
                delay = min(WATCH_RETRY_MAX_SEC, WATCH_RETRY_BASE_SEC * (2 ** (attempts - 1)))
                self._retry_backoff[bkey] = {
                    "attempts": attempts,
                    "next_retry_at": now_mono + delay,
                }
                continue
            self._retry_backoff.pop(bkey, None)
            batch_state_entries.append({
                "path": rec["path"],
                "size": rec["size"],
                "mtime": rec["mtime"],
                "status": "ok" if rec.get("ok") else "error",
                "error": rec.get("error", ""),
            })
            self.recent_history.appendleft({
                "rule_name": summary.get("rule_name", ""),
                "filename": os.path.basename(rec["path"]),
                "ok": bool(rec.get("ok")),
                "error": rec.get("error", ""),
                "timestamp": now_ts,
            })
        recorded_paths = {os.path.normcase(os.path.abspath(item["path"])) for item in batch_state_entries}
        for out_fp in summary.get("converted_files") or []:
            if not out_fp or not os.path.isfile(out_fp):
                continue
            norm_out = os.path.normcase(os.path.abspath(out_fp))
            if norm_out in recorded_paths:
                continue
            try:
                st_out = os.stat(out_fp)
            except OSError:
                continue
            recorded_paths.add(norm_out)
            batch_state_entries.append({
                "path": out_fp,
                "size": st_out.st_size,
                "mtime": st_out.st_mtime,
                "status": "generated",
                "error": "",
            })

        if batch_state_entries:
            self.state_store.mark_processed_batch(rule_id, batch_state_entries)
        for norm_p in recorded_paths:
            self._pending_files.pop((rule_id, norm_p), None)
        with self._ignored_outputs_lock:
            self._ignored_outputs = {k for k in self._ignored_outputs if k[0] != rule_id}

        if not summary.get("cancelled"):
            self.batch_completed.emit(summary)

        self._start_next_job()
