"""Контроллер встроенного Wi-Fi / LAN-сервера («Отдать по QR-коду») для MainWindow."""

from __future__ import annotations

import os

from core.config import DEFAULT_OUTPUT_FORMAT, resolve_book_output_dir
from core.fb2.converter import find_existing_conversion_output
from core.fb2_processor import copy_meta_dict
from core.i18n import tr
from core.lan_server import DEFAULT_LAN_PORT, LanDeliveryServer, LanQueueBook, get_lan_ipv4_addresses
from core.logger import get_logger
from ui.dialogs import LanServerDialog, show_themed_message

logger = get_logger("lan_server")


class LanServerController:
    """Миксин MainWindow для запуска и остановки встроенного Wi-Fi / LAN-сервера."""

    def _build_lan_queue_snapshot(self) -> tuple[list[LanQueueBook], int]:
        """Создаёт потокобезопасный иммутабельный снимок текущей очереди конвертера (вызывается в UI-потоке)."""
        books: list[LanQueueBook] = []
        ready_books = 0
        selected_format = str(self.app_settings.get("output_format", DEFAULT_OUTPUT_FORMAT) or DEFAULT_OUTPUT_FORMAT)
        save_mode = str(self.app_settings.get("save_mode", "source") or "source")
        custom_dir = str(self.app_settings.get("custom_output_dir", "") or "")
        fn_translit = str(self.app_settings.get("file_name_transliterate", "false")).strip().lower() == "true"

        for item_id, data in list(getattr(self, "files_data", {}).items()):
            if not isinstance(data, dict):
                continue
            meta = copy_meta_dict(data.get("meta") or {})
            author_parts = [str(meta.get(k) or "").strip() for k in ("first", "mid", "last")]
            author_str = " ".join(p for p in author_parts if p)
            target_filename = (
                self.simulate_fbc_target(meta)
                if hasattr(self, "simulate_fbc_target")
                else f"{meta.get('title') or item_id}.{selected_format}"
            )

            ready_list: list[str] = []
            for fp in (data.get("converted_outputs") or ()):
                if fp and os.path.isfile(fp) and fp not in ready_list:
                    ready_list.append(fp)

            if not ready_list and data.get("path"):
                try:
                    dest_dir = resolve_book_output_dir(data, save_mode, custom_dir, self.app_settings)
                    existing = find_existing_conversion_output(dest_dir, target_filename, transliterate=fn_translit)
                    if existing and os.path.isfile(existing):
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
        }

    def _start_lan_server_instance(self, *, on_transfer=None) -> tuple[LanDeliveryServer, int, int]:
        self.stop_lan_server()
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
        username = str(self.app_settings.get("lan_server_username", "fbc") or "fbc").strip()
        password = str(self.app_settings.get("lan_server_password", "") or "")

        inpx_index = None
        inpx_path = str(self.app_settings.get("library_inpx_path", "") or "").strip()
        if inpx_path and os.path.isfile(inpx_path) and hasattr(self, "_get_library_db_path"):
            db_path = self._get_library_db_path()
            if os.path.isfile(db_path) and hasattr(self, "_get_library_index"):
                try:
                    inpx_index = self._get_library_index()
                except Exception as e:
                    logger.debug("Не удалось подключить INPX-индекс к OPDS: %s", e)

        user_state_store = None
        if inpx_index is not None and hasattr(self, "_get_user_state_store"):
            try:
                user_state_store = self._get_user_state_store()
            except Exception as e:
                logger.debug("Не удалось подключить user_state_store к OPDS: %s", e)

        srv = LanDeliveryServer(
            app_name=str(getattr(self, "app_name", "FBC GUI")),
            app_version=str(getattr(self, "app_version", "")),
            auth_mode=auth_mode,
            username=username,
            password=password,
            lan_only=lan_only,
            convert_context_provider=lambda ctx=conv_ctx: ctx,
            inpx_index=inpx_index,
            inpx_path=inpx_path,
            user_state_store=user_state_store,
            opds_enabled=True,
            on_transfer=on_transfer,
        )
        srv.update_queue_snapshot(books)
        srv.start(bind_host="0.0.0.0", port=port_pref, fallback_random_port=True)
        self._lan_server = srv
        return srv, len(books), ready_count

    @staticmethod
    def _format_opds_badge(srv: LanDeliveryServer, queue_count: int) -> str:
        if srv.has_inpx:
            col_name, total_books = srv.get_inpx_summary()
            return tr("lan_server.opds_badge_inpx", name=col_name, count=total_books)
        return tr("lan_server.opds_badge_queue_only", count=queue_count)

    def stop_lan_server(self) -> None:
        """Безопасно останавливает встроенный Wi-Fi / LAN-сервер и очищает его временный кэш."""
        srv = getattr(self, "_lan_server", None)
        self._lan_server = None
        if srv is not None:
            try:
                srv.stop()
            except Exception as e:
                logger.debug("Ошибка остановки LAN-сервера: %s", e)

    def open_lan_server_dialog(self, initial_mode: str = "web") -> None:
        """Запускает одноразовый Wi-Fi / LAN-сервер (Web + OPDS) и открывает диалог с QR-кодом."""
        ips = get_lan_ipv4_addresses()
        dlg_holder: list[LanServerDialog | None] = [None]

        def _forward_transfer(event: dict) -> None:
            dlg = dlg_holder[0]
            if dlg is not None:
                try:
                    dlg.transfer_received.emit(event)
                except RuntimeError:
                    pass

        try:
            srv, total_cnt, ready_cnt = self._start_lan_server_instance(on_transfer=_forward_transfer)
        except Exception as e:
            logger.error("Не удалось запустить Wi-Fi / LAN-сервер: %s", e)
            show_themed_message(self, tr("common.error"), tr("lan_server.err_start", e=e), "error")
            return

        dlg = LanServerDialog(
            self,
            ips=ips,
            port=srv.port,
            url_builder=srv.build_base_url,
            opds_url_builder=srv.build_opds_url,
            opds_badge_text=self._format_opds_badge(srv, total_cnt),
            initial_mode=initial_mode,
            books_count=total_cnt,
            ready_count=ready_cnt,
            auth_mode=srv.auth_mode,
            lan_only=srv.lan_only,
            username=srv.username,
            password=srv.password,
        )
        dlg_holder[0] = dlg

        def _on_apply_settings(cfg: dict) -> None:
            self.app_settings["lan_server_auth_mode"] = str(cfg.get("auth_mode") or "none")
            self.app_settings["lan_server_lan_only"] = "true" if cfg.get("lan_only", True) else "false"
            self.app_settings["lan_server_username"] = str(cfg.get("username") or "fbc")
            self.app_settings["lan_server_password"] = str(cfg.get("password") or "")
            if hasattr(self, "save_app_settings"):
                self.save_app_settings()
            try:
                new_srv, new_total, new_ready = self._start_lan_server_instance(on_transfer=_forward_transfer)
                dlg.update_server_endpoint(
                    port=new_srv.port,
                    url_builder=new_srv.build_base_url,
                    opds_url_builder=new_srv.build_opds_url,
                    opds_badge_text=self._format_opds_badge(new_srv, new_total),
                    books_count=new_total,
                    ready_count=new_ready,
                )
            except Exception as err:
                logger.error("Ошибка перезапуска LAN-сервера: %s", err)
                show_themed_message(dlg, tr("common.error"), tr("lan_server.err_start", e=err), "error")

        dlg.settings_apply_requested.connect(_on_apply_settings)
        try:
            dlg.exec()
        finally:
            dlg_holder[0] = None
            self.stop_lan_server()
            dlg.deleteLater()
