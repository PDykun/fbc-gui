"""Миксин контроллера настроек ИИ, Ollama, TTS и кэша AI."""

from __future__ import annotations

import os
from collections.abc import Callable
from typing import Any

from PyQt6.QtCore import QObject
from PyQt6.QtWidgets import QDialog, QWidget

from core.i18n import tr
from core.logger import get_logger
from core.settings_services import apply_ai_setting_change
from core.workers import BackgroundTaskWorker
from ui.dialogs import ask_themed_item, show_themed_message

logger = get_logger("app")


class AiSettingsControllerMixin:
    """Управление настройками LLM/Image/TTS, Ollama-моделями, голосами, проверками соединений и AiCache."""

    def _get_ai_cache_path(self) -> str:
        from core.ai import DEFAULT_AI_CACHE_FILENAME

        return os.path.join(getattr(self, "base_dir", "."), DEFAULT_AI_CACHE_FILENAME)

    def refresh_ai_cache_stats_label(self) -> None:
        lbl = getattr(self, "lbl_ai_cache_stats", None)
        if lbl is None:
            return
        cache_path = self._get_ai_cache_path()
        count = 0
        total_bytes = 0
        if os.path.isfile(cache_path):
            from core.ai import AiCache

            try:
                with AiCache(cache_path) as cache:
                    st = cache.stats()
                count = int(st.get("count", 0))
                total_bytes = int(st.get("total_bytes", 0))
            except Exception as e:
                logger.debug("Не удалось прочитать статистику AI-кэша: %s", e)
        from core.fs_utils import format_bytes_human

        try:
            lbl.setText(tr("settings.ai_cache_stats", count=count, size=format_bytes_human(total_bytes)))
        except RuntimeError:
            pass

    def refresh_ai_status_badges(self) -> None:
        from core.ai import get_all_ai_statuses
        from core.i18n import LOCALE

        statuses = get_all_ai_statuses(self.app_settings, lang=LOCALE.lang_code or "ru")
        mapping = (
            ("lbl_ai_llm_status", "llm"),
            ("lbl_ai_image_status", "image"),
            ("lbl_ai_tts_status", "tts"),
        )
        for attr, svc in mapping:
            lbl = getattr(self, attr, None)
            if lbl is None:
                continue
            st = statuses[svc]
            if st.ready:
                text = tr("settings.ai_badge_ready")
            elif not st.enabled:
                text = tr("settings.ai_badge_off")
            else:
                text = tr("settings.ai_badge_not_configured")
            try:
                lbl.setText(text)
                lbl.setToolTip(st.message)
            except RuntimeError:
                pass

    def on_ai_setting_changed(self, key: str, val: Any) -> None:
        res = apply_ai_setting_change(self.app_settings, key, val)
        if not res.changed:
            return

        if res.updated_url_field:
            ed = getattr(self, res.updated_url_field, None)
            if ed is not None:
                ed.blockSignals(True)
                ed.setText(res.updated_url or "")
                if res.updated_url_placeholder is not None:
                    ed.setPlaceholderText(res.updated_url_placeholder)
                ed.blockSignals(False)

        if res.updated_model_placeholder is not None and hasattr(self, "ai_tts_model_edit"):
            self.ai_tts_model_edit.setPlaceholderText(
                res.updated_model_placeholder or tr("settings.ph_ai_tts_model")
            )

        if res.save_immediately:
            self.save_app_settings()
        else:
            self._schedule_settings_save(update_fbc_config=False)

        if res.refresh_visibility:
            self.refresh_settings_visibility()
        if res.refresh_ollama:
            self.refresh_ai_ollama_controls()
        self.refresh_ai_status_badges()

    def open_ai_tts_setup_clicked(self) -> None:
        from core.ai.tts_installer import get_piper_voices_dir
        from ui.dialogs import TtsSetupDialog

        piper_dir = get_piper_voices_dir(getattr(self, "base_dir", "."))
        cur_eng = str(self.app_settings.get("ai_tts_engine") or "kokoro").strip().lower()
        initial_tab = 0 if cur_eng == "piper" else 1
        parent = self if isinstance(self, QWidget) else None
        dlg = TtsSetupDialog(parent, piper_dir, initial_tab=initial_tab)
        try:
            if dlg.exec() == QDialog.DialogCode.Accepted:
                patch = dlg.applied_settings()
                if not patch:
                    return
                for key, val in patch.items():
                    self.app_settings[key] = str(val or "").strip()
                eng = self.app_settings.get("ai_tts_engine", "kokoro")
                if hasattr(self, "ai_tts_engine_combo"):
                    idx = self.ai_tts_engine_combo.findData(eng)
                    if idx >= 0:
                        self.ai_tts_engine_combo.blockSignals(True)
                        self.ai_tts_engine_combo.setCurrentIndex(idx)
                        self.ai_tts_engine_combo.blockSignals(False)
                for attr, key in (
                    ("ai_tts_url_edit", "ai_tts_base_url"),
                    ("ai_tts_model_edit", "ai_tts_model"),
                    ("ai_tts_voice_edit", "ai_tts_voice"),
                ):
                    if key in patch and hasattr(self, attr):
                        ed = getattr(self, attr)
                        ed.blockSignals(True)
                        ed.setText(str(self.app_settings.get(key) or ""))
                        ed.blockSignals(False)
                self.save_app_settings()
                self.refresh_settings_visibility()
                self.refresh_ai_status_badges()
        finally:
            dlg.deleteLater()

    def manage_ai_tts_voice_profiles_clicked(self) -> None:
        from core.ai.tts_voices import get_voice_profiles_dir
        from ui.dialogs import VoiceProfilesDialog

        voices_dir = get_voice_profiles_dir(getattr(self, "base_dir", "."))
        cur_slug = str(self.app_settings.get("ai_tts_voice_profile") or "").strip()
        parent = self if isinstance(self, QWidget) else None
        dlg = VoiceProfilesDialog(
            parent,
            voices_dir,
            app_settings=self.app_settings,
            selected_slug=cur_slug,
        )
        try:
            if dlg.exec() == QDialog.DialogCode.Accepted:
                slug = dlg.selected_profile_slug()
                self.app_settings["ai_tts_voice_profile"] = slug
                if hasattr(self, "lbl_ai_tts_voice_profile"):
                    self.lbl_ai_tts_voice_profile.setText(
                        tr("settings.ai_tts_profile_active", slug=slug)
                        if slug
                        else tr("settings.ai_tts_profile_none")
                    )
                self.save_app_settings()
        finally:
            dlg.deleteLater()

    def _run_ai_bg_button_task(
        self,
        *,
        worker_attr: str,
        btn_attr: str,
        busy_text: str,
        idle_text: str,
        task_fn: Callable[[], Any],
        on_result: Callable[[Any, Any], None],
    ) -> Any:
        """Единый запуск фоновой задачи ИИ с защитой от повторного клика, _closing и RuntimeError на кнопке."""
        existing = getattr(self, worker_attr, None)
        if existing is not None and existing.isRunning():
            return None

        btn = getattr(self, btn_attr, None)
        if btn is not None:
            btn.setEnabled(False)
            btn.setText(busy_text)

        parent = self if isinstance(self, QObject) else None
        worker = BackgroundTaskWorker(task_fn, parent=parent)
        setattr(self, worker_attr, worker)

        def _on_done(res: Any, err: Any, w: Any = worker, b: Any = btn) -> None:
            if getattr(self, worker_attr, None) is w:
                setattr(self, worker_attr, None)
            if getattr(self, "_closing", False):
                return
            if b is not None:
                try:
                    b.setEnabled(True)
                    b.setText(idle_text)
                except RuntimeError:
                    pass
            on_result(res, err)

        worker.finished_task.connect(_on_done)
        worker.finished.connect(worker.deleteLater)
        worker.start()
        return worker

    def fetch_ai_tts_voices_clicked(self) -> None:
        from core.ai import fetch_tts_voices

        cfg_snapshot = dict(self.app_settings)

        def _on_result(res: Any, err: Any) -> None:
            parent = self if isinstance(self, QWidget) else None
            if err is not None:
                show_themed_message(
                    parent,
                    tr("settings.dlg_ai_tts_voices_title"),
                    tr("settings.msg_ai_tts_voices_empty", note=str(err)),
                    "warning",
                )
                return
            voices, note = res
            if not voices:
                show_themed_message(
                    parent,
                    tr("settings.dlg_ai_tts_voices_title"),
                    tr("settings.msg_ai_tts_voices_empty", note=note),
                    "info",
                )
                return
            cur_voice = str(self.app_settings.get("ai_tts_voice") or "").strip()
            cur_idx = voices.index(cur_voice) if cur_voice in voices else 0
            chosen, ok = ask_themed_item(
                parent,
                tr("settings.dlg_ai_tts_voices_title"),
                tr("settings.dlg_ai_tts_voices_prompt", note=note),
                voices,
                current=cur_idx,
                editable=False,
            )
            if ok and chosen:
                self.app_settings["ai_tts_voice"] = chosen
                if hasattr(self, "ai_tts_voice_edit"):
                    self.ai_tts_voice_edit.blockSignals(True)
                    self.ai_tts_voice_edit.setText(chosen)
                    self.ai_tts_voice_edit.blockSignals(False)
                self.save_app_settings()

        self._run_ai_bg_button_task(
            worker_attr="_ai_voices_worker",
            btn_attr="btn_ai_tts_fetch_voices",
            busy_text=tr("settings.btn_ai_tts_fetching"),
            idle_text=tr("settings.btn_ai_tts_fetch_voices"),
            task_fn=lambda: fetch_tts_voices(cfg_snapshot),
            on_result=_on_result,
        )

    def _run_ai_connection_test(self, fn: Callable[[dict[str, Any]], tuple[bool, str]], btn_attr: str) -> None:
        cfg_snapshot = dict(self.app_settings)

        def _on_result(res: Any, err: Any) -> None:
            parent = self if isinstance(self, QWidget) else None
            if err is not None:
                show_themed_message(parent, tr("settings.ai_test_title"), tr("settings.msg_ai_test_err", e=err), "error")
                return
            ok, details = res
            if ok:
                show_themed_message(
                    parent, tr("settings.ai_test_title"), tr("settings.msg_ai_test_ok", details=details), "info"
                )
            else:
                show_themed_message(
                    parent, tr("settings.ai_test_title"), tr("settings.msg_ai_test_err", e=details), "error"
                )

        self._run_ai_bg_button_task(
            worker_attr="_ai_test_worker",
            btn_attr=btn_attr,
            busy_text=tr("settings.btn_ai_testing"),
            idle_text=tr("settings.btn_ai_test"),
            task_fn=lambda: fn(cfg_snapshot),
            on_result=_on_result,
        )

    def test_ai_llm_connection_clicked(self) -> None:
        from core.ai import test_llm_connection

        self._run_ai_connection_test(test_llm_connection, "btn_ai_test_llm")

    def test_ai_image_connection_clicked(self) -> None:
        from core.ai import test_image_connection

        self._run_ai_connection_test(test_image_connection, "btn_ai_test_image")

    def test_ai_tts_connection_clicked(self) -> None:
        from core.ai import test_tts_connection

        self._run_ai_connection_test(test_tts_connection, "btn_ai_test_tts")

    def refresh_ai_ollama_controls(self) -> None:
        from core.ai import LOCAL_IMAGE_PROVIDERS

        llm_is_ollama = (
            str(self.app_settings.get("ai_llm_provider", "ollama") or "ollama").strip().lower() == "ollama"
        )
        img_is_local = (
            str(self.app_settings.get("ai_image_provider", "comfyui") or "comfyui").strip().lower()
            in LOCAL_IMAGE_PROVIDERS
        )
        tts_is_ollama = (
            str(self.app_settings.get("ai_tts_engine", "kokoro") or "kokoro").strip().lower() == "ollama_tts"
        )
        for attr, visible in (
            ("btn_ai_llm_fetch_models", llm_is_ollama),
            ("btn_ai_llm_pull_model", llm_is_ollama),
            ("btn_ai_image_fetch_models", img_is_local),
            ("btn_ai_tts_fetch_models", tts_is_ollama),
            ("btn_ai_tts_pull_model", tts_is_ollama),
        ):
            w = getattr(self, attr, None)
            if w is not None:
                try:
                    w.setVisible(visible)
                except RuntimeError:
                    pass

    def _fetch_ollama_models_into(self, *, mode: str) -> None:
        from core.ai import DEFAULT_LLM_URLS, DEFAULT_TTS_URLS, fetch_ollama_models

        is_tts = mode == "tts"
        cfg_snapshot = dict(self.app_settings)
        base_url = (
            str(cfg_snapshot.get("ai_tts_base_url") or DEFAULT_TTS_URLS["ollama_tts"]).strip()
            if is_tts
            else str(cfg_snapshot.get("ai_llm_base_url") or DEFAULT_LLM_URLS["ollama"]).strip()
        )
        btn_attr = "btn_ai_tts_fetch_models" if is_tts else "btn_ai_llm_fetch_models"
        edit_attr = "ai_tts_model_edit" if is_tts else "ai_llm_model_edit"
        setting_key = "ai_tts_model" if is_tts else "ai_llm_model"

        def _on_result(res: Any, err: Any) -> None:
            parent = self if isinstance(self, QWidget) else None
            if err is not None:
                show_themed_message(
                    parent,
                    tr("settings.dlg_ollama_models_title"),
                    tr("settings.msg_ollama_models_err", e=str(err)),
                    "warning",
                )
                return
            models, note = res
            if not models:
                msg_key = "settings.msg_ollama_models_empty_tts" if is_tts else "settings.msg_ollama_models_empty_llm"
                show_themed_message(
                    parent,
                    tr("settings.dlg_ollama_models_title"),
                    tr(msg_key, note=note),
                    "info",
                )
                return
            cur_model = str(self.app_settings.get(setting_key) or "").strip()
            cur_idx = models.index(cur_model) if cur_model in models else 0
            chosen, ok = ask_themed_item(
                parent,
                tr("settings.dlg_ollama_models_title"),
                tr("settings.dlg_ollama_models_prompt", note=note),
                models,
                current=cur_idx,
                editable=False,
            )
            if ok and chosen:
                self.app_settings[setting_key] = chosen
                ed = getattr(self, edit_attr, None)
                if ed is not None:
                    ed.blockSignals(True)
                    ed.setText(chosen)
                    ed.blockSignals(False)
                self.save_app_settings()
                self.refresh_ai_status_badges()

        self._run_ai_bg_button_task(
            worker_attr="_ai_ollama_models_worker",
            btn_attr=btn_attr,
            busy_text=tr("settings.btn_ai_tts_fetching"),
            idle_text=tr("settings.btn_ollama_models"),
            task_fn=lambda: fetch_ollama_models(cfg_snapshot, base_url=base_url, speech_only=is_tts),
            on_result=_on_result,
        )

    def _pull_ollama_model_into(self, *, mode: str) -> None:
        from core.ai import DEFAULT_LLM_URLS, DEFAULT_TTS_URLS
        from ui.dialogs import OllamaPullDialog

        is_tts = mode == "tts"
        base_url = (
            str(self.app_settings.get("ai_tts_base_url") or DEFAULT_TTS_URLS["ollama_tts"]).strip()
            if is_tts
            else str(self.app_settings.get("ai_llm_base_url") or DEFAULT_LLM_URLS["ollama"]).strip()
        )
        setting_key = "ai_tts_model" if is_tts else "ai_llm_model"
        edit_attr = "ai_tts_model_edit" if is_tts else "ai_llm_model_edit"
        initial_model = str(self.app_settings.get(setting_key) or "").strip()
        parent = self if isinstance(self, QWidget) else None
        dlg = OllamaPullDialog(
            parent,
            self.app_settings,
            mode=mode,
            base_url=base_url,
            initial_model=initial_model,
        )
        try:
            if dlg.exec() == QDialog.DialogCode.Accepted:
                pulled = dlg.pulled_model()
                if pulled:
                    self.app_settings[setting_key] = pulled
                    ed = getattr(self, edit_attr, None)
                    if ed is not None:
                        ed.blockSignals(True)
                        ed.setText(pulled)
                        ed.blockSignals(False)
                    self.save_app_settings()
                    self.refresh_ai_status_badges()
        finally:
            dlg.deleteLater()

    def fetch_ai_image_models_clicked(self) -> None:
        from core.ai import fetch_image_models

        cfg_snapshot = dict(self.app_settings)

        def _on_result(res: Any, err: Any) -> None:
            parent = self if isinstance(self, QWidget) else None
            if err is not None:
                show_themed_message(
                    parent,
                    tr("settings.dlg_ai_image_models_title"),
                    tr("settings.msg_ai_image_models_err", e=str(err)),
                    "warning",
                )
                return
            models, note = res
            if not models:
                show_themed_message(
                    parent,
                    tr("settings.dlg_ai_image_models_title"),
                    tr("settings.msg_ai_image_models_empty", note=note),
                    "info",
                )
                return
            cur_model = str(self.app_settings.get("ai_image_model") or "").strip()
            cur_idx = models.index(cur_model) if cur_model in models else 0
            chosen, ok = ask_themed_item(
                parent,
                tr("settings.dlg_ai_image_models_title"),
                tr("settings.dlg_ai_image_models_prompt", note=note),
                models,
                current=cur_idx,
                editable=False,
            )
            if ok and chosen:
                self.app_settings["ai_image_model"] = chosen
                ed = getattr(self, "ai_image_model_edit", None)
                if ed is not None:
                    ed.blockSignals(True)
                    ed.setText(chosen)
                    ed.blockSignals(False)
                self.save_app_settings()
                self.refresh_ai_status_badges()

        self._run_ai_bg_button_task(
            worker_attr="_ai_image_models_worker",
            btn_attr="btn_ai_image_fetch_models",
            busy_text=tr("settings.btn_ai_tts_fetching"),
            idle_text=tr("settings.btn_ai_image_models"),
            task_fn=lambda: fetch_image_models(cfg_snapshot),
            on_result=_on_result,
        )

    def fetch_ai_llm_ollama_models_clicked(self) -> None:
        self._fetch_ollama_models_into(mode="llm")

    def pull_ai_llm_ollama_model_clicked(self) -> None:
        self._pull_ollama_model_into(mode="llm")

    def fetch_ai_tts_ollama_models_clicked(self) -> None:
        self._fetch_ollama_models_into(mode="tts")

    def pull_ai_tts_ollama_model_clicked(self) -> None:
        self._pull_ollama_models_into(mode="tts")

    def clear_ai_cache_clicked(self) -> None:
        cache_path = self._get_ai_cache_path()
        removed = 0
        if os.path.isfile(cache_path):
            from core.ai import AiCache

            try:
                with AiCache(cache_path) as cache:
                    removed = cache.clear()
            except Exception as e:
                logger.warning("Ошибка очистки AI-кэша: %s", e)
        self.refresh_ai_cache_stats_label()
        parent = self if isinstance(self, QWidget) else None
        show_themed_message(parent, tr("common.info"), tr("settings.msg_ai_cache_cleared", count=removed), "info")
