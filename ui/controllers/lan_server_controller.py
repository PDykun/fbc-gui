"""Контроллер встроенного Wi-Fi / LAN-сервера («Отдать по QR-коду» + мини-OPDS 1.2) для MainWindow."""

from __future__ import annotations

import collections
import os
import threading

from PyQt6.QtGui import QGuiApplication

from core.app_identity import APP_NAME
from core.config import DEFAULT_OUTPUT_FORMAT, resolve_book_output_dir
from core.fb2.converter import find_existing_conversion_output
from core.fb2_processor import copy_meta_dict
from core.i18n import tr
from core.lan_server import DEFAULT_LAN_PORT, LanDeliveryServer, LanQueueBook, get_lan_ipv4_addresses
from core.logger import get_logger
from core.online_libraries.models import PROVIDER_LOCAL_FOLDER
from ui.dialogs import LanServerDialog, show_themed_message

logger = get_logger("lan_server")

_MAX_TRANSFER_HISTORY = 50


class LanServerController:
    """Миксин MainWindow для одноразового и фонового Wi-Fi / LAN + OPDS-сервера."""

    def _ensure_lan_state(self) -> None:
        if not hasattr(self, "_lan_transfers_lock"):
            self._lan_transfers_lock = threading.Lock()
        if not hasattr(self, "_lan_transfers"):
            self._lan_transfers = collections.deque(maxlen=_MAX_TRANSFER_HISTORY)
        if not hasattr(self, "_lan_server_dialog"):
            self._lan_server_dialog = None

    def is_lan_server_running(self) -> bool:
        srv = getattr(self, "_lan_server", None)
        return bool(srv is not None and srv.is_running)

    def get_lan_server_urls(self) -> tuple[str, str]:
        """Возвращает пару (web_url, opds_url) для активного сервера или ('', ''), если сервер остановлен."""
        srv = getattr(self, "_lan_server", None)
        if srv is None or not srv.is_running:
            return "", ""
        ips = get_lan_ipv4_addresses()
        host_ip = ips[0] if ips else "127.0.0.1"
        web_url = srv.build_base_url(host_ip)
        opds_url = srv.build_opds_url(host_ip) if srv.opds_enabled else ""
        return web_url, opds_url

    def _on_lan_transfer_event(self, event: dict) -> None:
        self._ensure_lan_state()
        with self._lan_transfers_lock:
            self._lan_transfers.append(dict(event))
        dlg = getattr(self, "_lan_server_dialog", None)
        if dlg is not None:
            try:
                dlg.transfer_received.emit(event)
            except RuntimeError:
                pass

    def _get_lan_transfer_history(self) -> list[dict]:
        self._ensure_lan_state()
        with self._lan_transfers_lock:
            return list(self._lan_transfers)

    def _build_lan_queue_snapshot(self) -> tuple[list[LanQueueBook], int]:
        """Создаёт потокобезопасный иммутабельный снимок текущей очереди конвертера (вызывается в UI-потоке)."""
        books: list[LanQueueBook] = []
        ready_books = 0
        selected_format = str(self.app_settings.get("output_format", DEFAULT_OUTPUT_FORMAT) or DEFAULT_OUTPUT_FORMAT)
        save_mode = str(self.app_settings.get("save_mode", "source") or "source")
        custom_dir = str(self.app_settings.get("custom_output_dir", "") or "")
        fn_translit = str(self.app_settings.get("file_name_transliterate", "false")).strip().lower() == "true"

        dest_dir_cache: dict = {}

        for item_id, data in list(getattr(self, "files_data", {}).items()):
            if not isinstance(data, dict):
                continue
            meta = copy_meta_dict(data.get("meta") or {})
            author_parts = [str(meta.get(k) or "").strip() for k in ("first", "mid", "last")]
            author_str = " ".join(p for p in author_parts if p)
            if hasattr(self, "simulate_fbc_target"):
                try:
                    target_filename = self.simulate_fbc_target(meta, data)
                except TypeError:
                    target_filename = self.simulate_fbc_target(meta)
            else:
                target_filename = f"{meta.get('title') or item_id}.{selected_format}"

            cleaned_xml_path = str(data.get("cleaned_xml_path") or "")
            content_modified = bool(data.get("content_modified", False))
            has_cleaned_overlay = bool(cleaned_xml_path and os.path.isfile(cleaned_xml_path))

            ready_list: list[str] = []
            for fp in (data.get("converted_outputs") or ()):
                if fp and os.path.isfile(fp) and fp not in ready_list:
                    ready_list.append(fp)

            if not ready_list and data.get("path") and not content_modified and not has_cleaned_overlay:
                try:
                    dest_dir = resolve_book_output_dir(data, save_mode, custom_dir, self.app_settings)
                    existing = find_existing_conversion_output(
                        dest_dir,
                        target_filename,
                        transliterate=fn_translit,
                        dir_entries_cache=dest_dir_cache,
                    )
                    if existing:
                        ready_list.append(existing)
                except Exception as e:
                    logger.debug("Не удалось проверить готовый файл для %s: %s", item_id, e)

            if ready_list:
                ready_books += 1

            snap_dict = {
                "path": str(data.get("path") or ""),
                "archive_entry": data.get("archive_entry"),
                "display_name": str(data.get("display_name") or ""),
                "source_format": str(data.get("source_format") or ""),
                "meta": meta,
                "orig_meta": copy_meta_dict(data.get("orig_meta") or {}),
                "cover_bytes": data.get("cover_bytes"),
                "cover_mime": data.get("cover_mime"),
                "cover_modified": bool(data.get("cover_modified", False)),
                "cleaned_xml_path": cleaned_xml_path,
                "content_modified": content_modified,
            }

            books.append(
                LanQueueBook(
                    item_id=str(item_id),
                    title=str(meta.get("title") or data.get("display_name") or os.path.basename(snap_dict["path"])),
                    author=author_str,
                    series=str(meta.get("series") or ""),
                    num=str(meta.get("num") or ""),
                    source_format=snap_dict["source_format"],
                    target_format=selected_format,
                    target_filename=target_filename,
                    ready_paths=tuple(ready_list),
                    source_path=snap_dict["path"],
                    archive_entry=snap_dict["archive_entry"],
                    cover_bytes=data.get("cover_bytes"),
                    cover_mime=data.get("cover_mime"),
                    book_snapshot=snap_dict,
                )
            )
        return books, ready_books

    def sync_lan_server_queue_snapshot(self) -> tuple[int, int]:
        """Обновляет снимок очереди у работающего в фоне LAN-сервера (вызывается в UI-потоке)."""
        srv = getattr(self, "_lan_server", None)
        if srv is None or not srv.is_running:
            return 0, 0
        books, ready_count = self._build_lan_queue_snapshot()
        srv.update_queue_snapshot(books)
        return len(books), ready_count

    def _build_lan_convert_context(self) -> dict:
        """Снимает копию параметров конвертации для on-the-fly отдачи (вызывается в UI-потоке)."""
        selected_format = str(self.app_settings.get("output_format", DEFAULT_OUTPUT_FORMAT) or DEFAULT_OUTPUT_FORMAT)
        compression = None
        if selected_format == "azw3":
            compression = self.app_settings.get("azw3_compression", "standard")
        elif selected_format in ("kfx", "azw8"):
            compression = self.app_settings.get("kfx_compression", "none")
        try:
            jpeg_q = int(self.app_settings.get("jpeg_quality_level", "95"))
        except (TypeError, ValueError):
            jpeg_q = 95
        return {
            "fbc_cmd": str(getattr(self, "fbc_cmd", "") or ""),
            "fbc_config": str(getattr(self, "fbc_config_path", "") or ""),
            "base_dir": str(getattr(self, "base_dir", "") or ""),
            "title_style_params": self._get_title_style_params() if hasattr(self, "_get_title_style_params") else {},
            "selected_format": selected_format,
            "compression": compression,
            "no_cover": str(self.app_settings.get("no_cover", "false")).strip().lower() == "true",
            "image_color_profile": str(self.app_settings.get("image_color_profile", "none") or "none"),
            "jpeg_quality": jpeg_q,
            "image_color_profile_custom": self.app_settings.get("image_color_profile_custom"),
            "library_metadata_policy": str(self.app_settings.get("library_metadata_policy", "library_priority") or "library_priority"),
        }

    def _start_lan_server_instance(self) -> tuple[LanDeliveryServer, int, int]:
        self._ensure_lan_state()
        self.stop_lan_server(refresh_ui=False)
        if hasattr(self, "save_visual_css") and hasattr(self, "update_fbc_config_file"):
            try:
                self.save_visual_css(show_alert=False)
                self.update_fbc_config_file()
            except Exception as e:
                logger.debug("Не удалось обновить CSS/config перед запуском LAN-сервера: %s", e)

        books, ready_count = self._build_lan_queue_snapshot()
        conv_ctx = self._build_lan_convert_context()

        try:
            port_pref = int(self.app_settings.get("lan_server_port", DEFAULT_LAN_PORT) or DEFAULT_LAN_PORT)
        except (TypeError, ValueError):
            port_pref = DEFAULT_LAN_PORT
        auth_mode = str(self.app_settings.get("lan_server_auth_mode", "none") or "none").strip().lower()
        lan_only = str(self.app_settings.get("lan_server_lan_only", "true")).strip().lower() != "false"
        opds_enabled = str(self.app_settings.get("lan_server_opds_enabled", "true")).strip().lower() != "false"
        username = str(self.app_settings.get("lan_server_username", "fbc") or "fbc").strip()
        password = str(self.app_settings.get("lan_server_password", "") or "")

        inpx_index = None
        inpx_path = ""
        inpx_books_dir = ""
        if opds_enabled:
            active_inpx = self._get_active_inpx_source() if hasattr(self, "_get_active_inpx_source") else None
            target_inpx_src = active_inpx
            if target_inpx_src is None and hasattr(self, "_get_online_library_sources"):
                from core.online_libraries.services import is_inpx_source

                for cand in (self._get_online_library_sources() or []):
                    if is_inpx_source(cand) and getattr(cand, "enabled", True):
                        target_inpx_src = cand
                        break
            if target_inpx_src is not None:
                inpx_path = os.path.expanduser(str(target_inpx_src.custom_dir or "").strip())
                raw_bdir = str(getattr(target_inpx_src, "books_dir", "") or "").strip()
                inpx_books_dir = os.path.expanduser(raw_bdir) if raw_bdir else ""
                db_path = (
                    self._get_library_db_path(target_inpx_src.source_id)
                    if hasattr(self, "_get_library_db_path")
                    else ""
                )
            else:
                inpx_path = str(self.app_settings.get("library_inpx_path", "") or "").strip()
                db_path = self._get_library_db_path() if hasattr(self, "_get_library_db_path") else ""

            if inpx_path and os.path.isfile(inpx_path) and db_path and os.path.isfile(db_path):
                try:
                    from core.inpx_library import InpxLibraryIndex

                    if (
                        active_inpx is not None
                        and target_inpx_src is active_inpx
                        and hasattr(self, "_get_library_index")
                    ):
                        inpx_index = self._get_library_index()
                    else:
                        inpx_index = InpxLibraryIndex(db_path)
                except Exception as e:
                    logger.debug("Не удалось подключить INPX-индекс к OPDS: %s", e)

        local_folder_sources: list = []
        online_catalog_index = None
        if opds_enabled and hasattr(self, "_get_online_library_sources") and hasattr(self, "_get_online_catalog_index"):
            try:
                local_folder_sources = [
                    src
                    for src in (self._get_online_library_sources() or [])
                    if getattr(src, "provider_type", "") == PROVIDER_LOCAL_FOLDER and getattr(src, "enabled", True)
                ]
                if local_folder_sources:
                    online_catalog_index = self._get_online_catalog_index()
            except Exception as e:
                logger.debug("Не удалось подключить локальные папки к OPDS: %s", e)

        user_state_store = None
        if hasattr(self, "_get_user_state_store"):
            try:
                user_state_store = self._get_user_state_store()
            except Exception as e:
                logger.debug("Не удалось подключить user_state_store к LAN-серверу: %s", e)

        srv = LanDeliveryServer(
            app_name=str(getattr(self, "app_name", APP_NAME)),
            app_version=str(getattr(self, "app_version", "")),
            auth_mode=auth_mode,
            username=username,
            password=password,
            lan_only=lan_only,
            convert_context_provider=lambda ctx=conv_ctx: ctx,
            inpx_index=inpx_index,
            inpx_path=inpx_path,
            inpx_books_dir=inpx_books_dir,
            user_state_store=user_state_store,
            online_catalog_index=online_catalog_index,
            local_folder_sources=local_folder_sources,
            opds_enabled=opds_enabled,
            on_transfer=self._on_lan_transfer_event,
        )
        srv.update_queue_snapshot(books)
        srv.start(bind_host="0.0.0.0", port=port_pref, fallback_random_port=True)
        self._lan_server = srv
        self.refresh_lan_server_ui_state()
        return srv, len(books), ready_count

    @staticmethod
    def _format_opds_badge(srv: LanDeliveryServer, queue_count: int) -> str:
        parts: list[str] = []
        if srv.has_inpx:
            col_name, total_books = srv.get_inpx_summary()
            parts.append(tr("lan_server.opds_badge_inpx", name=col_name, count=total_books))
        if srv.has_local_folders:
            f_cnt, b_cnt = srv.get_local_folders_summary()
            parts.append(tr("lan_server.opds_badge_local_folders", folders=f_cnt, count=b_cnt))
        if parts:
            return " • ".join(parts)
        return tr("lan_server.opds_badge_queue_only", count=queue_count)

    def refresh_lan_server_ui_state(self) -> None:
        """Синхронизирует статус LAN/OPDS-сервера в Настройках, на панелях и в системном трее."""
        running = self.is_lan_server_running()
        web_url, opds_url = self.get_lan_server_urls()

        btn_conv = getattr(self, "btn_lan_server", None)
        if btn_conv is not None:
            try:
                btn_conv.setText(
                    tr("converter.btn_lan_server_active") if running else tr("converter.btn_lan_server")
                )
            except RuntimeError:
                pass

        lbl_st = getattr(self, "lbl_lan_settings_status", None)
        if lbl_st is not None:
            try:
                if running:
                    lbl_st.setText(
                        tr("settings.lan_status_running_opds", url=opds_url)
                        if opds_url
                        else tr("settings.lan_status_running", url=web_url)
                    )
                else:
                    lbl_st.setText(tr("settings.lan_status_stopped"))
            except RuntimeError:
                pass

        btn_tgl = getattr(self, "btn_lan_settings_toggle", None)
        if btn_tgl is not None:
            try:
                btn_tgl.setText(tr("settings.btn_lan_stop") if running else tr("settings.btn_lan_start"))
            except RuntimeError:
                pass

        if hasattr(self, "refresh_tray_menu"):
            try:
                self.refresh_tray_menu()
            except Exception as e:
                logger.debug("Ошибка обновления меню трея после смены состояния LAN-сервера: %s", e)

    def start_lan_server_background(self, *, quiet: bool = False) -> bool:
        """Запускает Wi-Fi / LAN + OPDS-сервер в фоне без открытия диалога."""
        if self.is_lan_server_running():
            self.sync_lan_server_queue_snapshot()
            self.refresh_lan_server_ui_state()
            return True
        try:
            self._start_lan_server_instance()
            return True
        except Exception as e:
            logger.error("Не удалось запустить Wi-Fi / LAN-сервер в фоне: %s", e)
            if not quiet:
                show_themed_message(self, tr("common.error"), tr("lan_server.err_start", e=e), "error")
            self.refresh_lan_server_ui_state()
            return False

    def stop_lan_server(self, *, refresh_ui: bool = True) -> None:
        """Безопасно останавливает встроенный Wi-Fi / LAN-сервер и очищает его временный кэш."""
        self._ensure_lan_state()
        srv = getattr(self, "_lan_server", None)
        self._lan_server = None
        with self._lan_transfers_lock:
            self._lan_transfers.clear()
        if srv is not None:
            try:
                srv.stop()
            except Exception as e:
                logger.debug("Ошибка остановки LAN-сервера: %s", e)
        if refresh_ui:
            self.refresh_lan_server_ui_state()

    def toggle_lan_server_background(self) -> None:
        """Переключает состояние фонового Wi-Fi / LAN-сервера (из Настроек или трея)."""
        if self.is_lan_server_running():
            self.stop_lan_server()
        else:
            self.start_lan_server_background(quiet=False)

    def copy_lan_opds_url_to_clipboard(self) -> None:
        """Копирует актуальный URL OPDS-каталога (или Web-полки) в буфер обмена."""
        web_url, opds_url = self.get_lan_server_urls()
        target = opds_url or web_url
        if not target:
            return
        cb = QGuiApplication.clipboard()
        if cb is not None:
            cb.setText(target)

    def init_lan_server_autostart(self) -> None:
        """Автоматически запускает Wi-Fi / LAN-сервер в фоне при старте, если опция включена."""
        want = str(self.app_settings.get("lan_server_autostart", "false")).strip().lower() == "true"
        if want:
            self.start_lan_server_background(quiet=True)
        else:
            self.refresh_lan_server_ui_state()

    def on_lan_server_setting_changed(self, key: str, value) -> None:
        """Обработчик изменения настроек Wi-Fi / LAN-сервера во вкладке «Настройки»."""
        self.app_settings[key] = str(value)
        if hasattr(self, "save_app_settings"):
            self.save_app_settings()
        if hasattr(self, "refresh_settings_visibility"):
            self.refresh_settings_visibility()

    def open_lan_server_dialog(self, initial_mode: str = "web") -> None:
        """Открывает диалог Wi-Fi / LAN-сервера (подключаясь к фоновому серверу или запуская новый)."""
        self._ensure_lan_state()
        ips = get_lan_ipv4_addresses()

        if self.is_lan_server_running():
            srv = self._lan_server
            total_cnt, ready_cnt = self.sync_lan_server_queue_snapshot()
        else:
            try:
                srv, total_cnt, ready_cnt = self._start_lan_server_instance()
            except Exception as e:
                logger.error("Не удалось запустить Wi-Fi / LAN-сервер: %s", e)
                show_themed_message(self, tr("common.error"), tr("lan_server.err_start", e=e), "error")
                return

        bg_mode = str(self.app_settings.get("lan_server_background_mode", "false")).strip().lower() == "true"
        opds_builder = srv.build_opds_url if srv.opds_enabled else None
        kosync_builder = srv.build_kosync_url if (srv.kosync_enabled and srv.user_state_store is not None) else None

        dlg = LanServerDialog(
            self,
            ips=ips,
            port=srv.port,
            url_builder=srv.build_base_url,
            opds_url_builder=opds_builder,
            kosync_url_builder=kosync_builder,
            opds_badge_text=self._format_opds_badge(srv, total_cnt) if srv.opds_enabled else "",
            initial_mode=initial_mode,
            books_count=total_cnt,
            ready_count=ready_cnt,
            auth_mode=srv.auth_mode,
            lan_only=srv.lan_only,
            username=srv.username,
            password=srv.password,
            background_mode=bg_mode,
            initial_transfers=self._get_lan_transfer_history(),
        )
        self._lan_server_dialog = dlg

        def _on_apply_settings(cfg: dict) -> None:
            self.app_settings["lan_server_auth_mode"] = str(cfg.get("auth_mode") or "none")
            self.app_settings["lan_server_lan_only"] = "true" if cfg.get("lan_only", True) else "false"
            self.app_settings["lan_server_username"] = str(cfg.get("username") or "fbc")
            self.app_settings["lan_server_password"] = str(cfg.get("password") or "")
            if hasattr(self, "save_app_settings"):
                self.save_app_settings()
            if hasattr(self, "refresh_settings_visibility"):
                self.refresh_settings_visibility()
            try:
                new_srv, new_total, new_ready = self._start_lan_server_instance()
                if new_srv.auth_mode != self.app_settings.get("lan_server_auth_mode"):
                    self.app_settings["lan_server_auth_mode"] = new_srv.auth_mode
                    if hasattr(self, "save_app_settings"):
                        self.save_app_settings()
                dlg.update_server_endpoint(
                    port=new_srv.port,
                    url_builder=new_srv.build_base_url,
                    opds_url_builder=new_srv.build_opds_url if new_srv.opds_enabled else None,
                    kosync_url_builder=new_srv.build_kosync_url if (new_srv.kosync_enabled and new_srv.user_state_store is not None) else None,
                    opds_badge_text=self._format_opds_badge(new_srv, new_total) if new_srv.opds_enabled else "",
                    books_count=new_total,
                    ready_count=new_ready,
                )
            except Exception as err:
                logger.error("Ошибка перезапуска LAN-сервера: %s", err)
                show_themed_message(dlg, tr("common.error"), tr("lan_server.err_start", e=err), "error")

        def _on_bg_changed(keep_bg: bool) -> None:
            val = "true" if keep_bg else "false"
            self.app_settings["lan_server_background_mode"] = val
            if hasattr(self, "lan_bg_mode_selector"):
                try:
                    self.lan_bg_mode_selector.set(val)
                except RuntimeError:
                    pass
            if hasattr(self, "save_app_settings"):
                self.save_app_settings()

        dlg.settings_apply_requested.connect(_on_apply_settings)
        dlg.background_mode_changed.connect(_on_bg_changed)
        try:
            dlg.exec()
        finally:
            keep_running = bool(getattr(dlg, "keep_running_on_close", False))
            if getattr(self, "_lan_server_dialog", None) is dlg:
                self._lan_server_dialog = None
            try:
                dlg.deleteLater()
            except RuntimeError:
                pass
            if not keep_running:
                self.stop_lan_server()
            else:
                self.refresh_lan_server_ui_state()
