"""ComfyUI workflow builder, WebSocket progress client, and render execution for Cover Studio AI."""

from __future__ import annotations

import base64
import json
import os
import socket
import struct
import threading
import time
import urllib.parse
import uuid
from collections.abc import Callable, Mapping
from typing import Any

from core.ai.client import _extract_comfyui_checkpoint_names
from core.ai.http import AiCancelledError, AiHttpError, ai_http_bytes, ai_http_json
from core.cover_ai.prompt import _NEGATIVE_PROMPT, CoverAiError
from core.logger import get_logger
from core.updater import _build_ssl_context, is_allowed_network_target, is_safe_http_url
from core.version import __version__

logger = get_logger("cover_ai")

COMFYUI_IDLE_TIMEOUT_SEC = 600.0  # Idle timeout when user sets ai_image_timeout_sec=0 (reset on progress)
_WS_MAX_FRAME_BYTES = 2 * 1024 * 1024  # 2 MiB safeguard for ComfyUI WebSocket frames


def _build_comfyui_workflow(
    prompt: str,
    *,
    model: str,
    seed: int,
    width: int,
    height: int,
    is_flux: bool = False,
) -> dict[str, Any]:
    default_ckpt = "flux1-schnell-fp8.safetensors" if is_flux else "v1-5-pruned-emaonly.safetensors"
    ckpt_name = (model or "").strip() or default_ckpt
    steps = 4 if (is_flux and "dev" not in ckpt_name.lower()) else 20
    cfg = 1.0 if is_flux else 6.5
    scheduler = "simple" if is_flux else "normal"
    return {
        "3": {
            "class_type": "KSampler",
            "inputs": {
                "seed": int(seed),
                "steps": steps,
                "cfg": cfg,
                "sampler_name": "euler",
                "scheduler": scheduler,
                "denoise": 1.0,
                "model": ["4", 0],
                "positive": ["6", 0],
                "negative": ["7", 0],
                "latent_image": ["5", 0],
            },
        },
        "4": {
            "class_type": "CheckpointLoaderSimple",
            "inputs": {"ckpt_name": ckpt_name},
        },
        "5": {
            "class_type": "EmptyLatentImage",
            "inputs": {"width": int(width), "height": int(height), "batch_size": 1},
        },
        "6": {
            "class_type": "CLIPTextEncode",
            "inputs": {"text": prompt, "clip": ["4", 1]},
        },
        "7": {
            "class_type": "CLIPTextEncode",
            "inputs": {"text": _NEGATIVE_PROMPT, "clip": ["4", 1]},
        },
        "8": {
            "class_type": "VAEDecode",
            "inputs": {"samples": ["3", 0], "vae": ["4", 2]},
        },
        "9": {
            "class_type": "SaveImage",
            "inputs": {"filename_prefix": "fbc_cover_bg", "images": ["8", 0]},
        },
    }


def _list_comfyui_checkpoints(
    root: str,
    *,
    allow_local: bool,
    cancel_event: threading.Event | None,
) -> list[str] | None:
    """Запрашивает список чекпоинтов ComfyUI; возвращает None, если эндпоинты недоступны."""
    got_response = False
    for path in ("/object_info/CheckpointLoaderSimple", "/models/checkpoints"):
        try:
            data = ai_http_json(
                f"{root}{path}",
                method="GET",
                timeout=15.0,
                allow_local=allow_local,
                cancel_event=cancel_event,
            )
            got_response = True
            names = _extract_comfyui_checkpoint_names(data)
            if names:
                return names
        except AiCancelledError:
            raise
        except AiHttpError:
            continue
    return [] if got_response else None


def _select_comfyui_checkpoint(
    available: list[str],
    *,
    is_flux: bool,
) -> str:
    default_ckpt = "flux1-schnell-fp8.safetensors" if is_flux else "v1-5-pruned-emaonly.safetensors"
    if default_ckpt in available:
        return default_ckpt
    if is_flux:
        for name in available:
            if "flux" in name.lower():
                return name
    return available[0]


def _format_comfyui_prompt_error(
    err: AiHttpError,
    ckpt_name: str,
    available: list[str] | None = None,
) -> str:
    """Преобразует HTTP 400 JSON с node_errors ComfyUI в понятное сообщение."""
    if err.status_code != 400 or not err.body:
        return str(err)
    try:
        payload = json.loads(err.body)
    except Exception:
        return str(err)
    if not isinstance(payload, dict):
        return str(err)

    node_errors = payload.get("node_errors")
    if isinstance(node_errors, dict) and node_errors:
        parts: list[str] = []
        for node_id, node_info in node_errors.items():
            if not isinstance(node_info, dict):
                continue
            errs = node_info.get("errors")
            if not isinstance(errs, list):
                continue
            for item in errs:
                if not isinstance(item, dict):
                    continue
                etype = str(item.get("type") or "").strip()
                msg = str(item.get("message") or "").strip()
                details = str(item.get("details") or "").strip()
                extra = item.get("extra_info") if isinstance(item.get("extra_info"), dict) else {}
                input_name = str(extra.get("input_name") or "").strip()
                if etype == "value_not_in_list" and (str(node_id) == "4" or input_name == "ckpt_name"):
                    avail_hint = ""
                    if available:
                        preview = ", ".join(available[:5])
                        if len(available) > 5:
                            preview += f" (+{len(available) - 5})"
                        avail_hint = f" Available: {preview}."
                    elif available == []:
                        avail_hint = " ComfyUI models/checkpoints folder is empty."
                    return (
                        f"ComfyUI checkpoint '{ckpt_name}' not found.{avail_hint}"
                        " Select an installed checkpoint in Settings → AI → Image Generation."
                    )
                summary = f"{msg}: {details}" if (msg and details) else (details or msg or etype)
                if summary:
                    parts.append(f"node {node_id}: {summary}")
        if parts:
            return "ComfyUI validation error — " + "; ".join(parts)

    top_err = payload.get("error")
    if isinstance(top_err, dict):
        top_msg = str(top_err.get("message") or "").strip()
        top_det = str(top_err.get("details") or "").strip()
        if top_msg and top_det:
            return f"ComfyUI error: {top_msg} ({top_det})"
        if top_msg:
            return f"ComfyUI error: {top_msg}"
    return str(err)


def _extract_comfyui_history_error(entry: Mapping[str, Any]) -> str:
    """Возвращает текст ошибки выполнения из /history/{prompt_id}, если статус равен error."""
    status = entry.get("status")
    if not isinstance(status, Mapping):
        return ""
    if str(status.get("status_str") or "").strip().lower() != "error":
        return ""
    messages = status.get("messages")
    if isinstance(messages, list):
        for msg in messages:
            if isinstance(msg, list) and len(msg) >= 2 and msg[0] == "execution_error" and isinstance(msg[1], Mapping):
                info = msg[1]
                exc_msg = str(info.get("exception_message") or "").strip()
                node_type = str(info.get("node_type") or "").strip()
                if node_type and exc_msg:
                    return f"{node_type}: {exc_msg}"
                if exc_msg:
                    return exc_msg
    return "Execution failed in ComfyUI"


def _extract_comfyui_history_image(entry: Mapping[str, Any]) -> dict[str, Any] | None:
    outputs = entry.get("outputs")
    if not isinstance(outputs, Mapping):
        return None
    for node_out in outputs.values():
        imgs = node_out.get("images") if isinstance(node_out, Mapping) else None
        if isinstance(imgs, list) and imgs and isinstance(imgs[0], dict):
            return imgs[0]
    return None


class _ComfyUiWsClient:
    """Минимальный RFC 6455 WebSocket-клиент для получения событий прогресса ComfyUI без внешних зависимостей."""

    def __init__(self, sock: socket.socket, initial_buf: bytes = b"") -> None:
        self._sock: socket.socket | None = sock
        self._buf = bytearray(initial_buf)
        self._closed = False

    @property
    def closed(self) -> bool:
        return self._closed or self._sock is None

    @classmethod
    def connect(cls, root: str, client_id: str, *, allow_local: bool, timeout: float = 5.0) -> _ComfyUiWsClient | None:
        clean_root = str(root or "").strip().rstrip("/")
        require_https = not bool(allow_local)
        if not is_safe_http_url(clean_root, allow_relative=False, require_https=require_https):
            return None
        if not is_allowed_network_target(clean_root, allow_private=bool(allow_local)):
            return None
        parsed = urllib.parse.urlparse(clean_root)
        host = parsed.hostname
        if not host:
            return None
        is_tls = parsed.scheme.lower() == "https"
        port = parsed.port or (443 if is_tls else 80)
        base_path = parsed.path.rstrip("/")
        ws_path = f"{base_path}/ws?clientId={urllib.parse.quote(client_id, safe='')}"
        host_header = f"[{host}]" if ":" in host else host
        if (is_tls and port != 443) or (not is_tls and port != 80):
            host_header = f"{host_header}:{port}"

        raw_sock: socket.socket | None = None
        sock: socket.socket | None = None
        try:
            raw_sock = socket.create_connection((host, port), timeout=timeout)
            if is_tls:
                sock = _build_ssl_context().wrap_socket(raw_sock, server_hostname=host)
            else:
                sock = raw_sock
            sock.settimeout(timeout)
            ws_key = base64.b64encode(os.urandom(16)).decode("ascii")
            req = (
                f"GET {ws_path} HTTP/1.1\r\n"
                f"Host: {host_header}\r\n"
                f"Upgrade: websocket\r\n"
                f"Connection: Upgrade\r\n"
                f"Sec-WebSocket-Key: {ws_key}\r\n"
                f"Sec-WebSocket-Version: 13\r\n"
                f"User-Agent: FBC-GUI/{__version__}\r\n"
                f"\r\n"
            ).encode("ascii")
            sock.sendall(req)
            resp = bytearray()
            while b"\r\n\r\n" not in resp:
                chunk = sock.recv(4096)
                if not chunk:
                    raise OSError("EOF during WebSocket handshake")
                resp.extend(chunk)
                if len(resp) > 16384:
                    raise OSError("WebSocket handshake header too large")
            head_end = resp.index(b"\r\n\r\n")
            status_line = bytes(resp[:head_end]).split(b"\r\n", 1)[0].decode("ascii", errors="replace")
            if " 101 " not in status_line:
                raise OSError(f"Unexpected WebSocket handshake status: {status_line}")
            leftover = bytes(resp[head_end + 4 :])
            return cls(sock, leftover)
        except Exception as e:
            logger.debug("ComfyUI WebSocket недоступен, используется HTTP-опрос: %s", e)
            for s in (sock, raw_sock):
                if s is not None:
                    try:
                        s.close()
                    except OSError:
                        pass
            return None

    def close(self) -> None:
        self._closed = True
        sock = self._sock
        self._sock = None
        if sock is not None:
            try:
                sock.close()
            except OSError:
                pass

    def _read_exact(self, n: int, timeout: float) -> bytes:
        if self.closed or self._sock is None:
            raise OSError("WebSocket closed")
        self._sock.settimeout(max(0.05, float(timeout)))
        while len(self._buf) < n:
            chunk = self._sock.recv(max(4096, n - len(self._buf)))
            if not chunk:
                self.close()
                raise OSError("WebSocket EOF")
            self._buf.extend(chunk)
        out = bytes(self._buf[:n])
        del self._buf[:n]
        return out

    def _send_pong(self, payload: bytes) -> None:
        if self.closed or self._sock is None:
            return
        data = payload[:125]
        mask = os.urandom(4)
        masked = bytes(b ^ mask[i % 4] for i, b in enumerate(data))
        frame = bytes([0x8A, 0x80 | len(data)]) + mask + masked
        try:
            self._sock.sendall(frame)
        except OSError:
            self.close()

    def recv_event(self, timeout: float = 0.5) -> dict[str, Any] | None:
        """Читает следующее JSON-событие ComfyUI; возвращает None при таймауте чтения или нетекстовом фрейме."""
        if self.closed:
            return None
        fragments: list[bytes] = []
        frag_opcode: int | None = None
        deadline = time.monotonic() + max(0.05, float(timeout))
        while not self.closed:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return None
            try:
                hdr = self._read_exact(2, remaining)
            except TimeoutError:
                return None
            except OSError:
                self.close()
                return None

            fin = bool(hdr[0] & 0x80)
            opcode = hdr[0] & 0x0F
            masked = bool(hdr[1] & 0x80)
            length = hdr[1] & 0x7F
            try:
                if length == 126:
                    length = struct.unpack("!H", self._read_exact(2, max(0.2, remaining)))[0]
                elif length == 127:
                    length = struct.unpack("!Q", self._read_exact(8, max(0.2, remaining)))[0]
                if length > _WS_MAX_FRAME_BYTES:
                    self.close()
                    return None
                mask_key = self._read_exact(4, max(0.2, remaining)) if masked else b""
                payload = self._read_exact(length, max(0.5, remaining)) if length else b""
            except (TimeoutError, OSError):
                self.close()
                return None

            if masked and mask_key:
                payload = bytes(b ^ mask_key[i % 4] for i, b in enumerate(payload))

            if opcode == 0x8:  # Close
                self.close()
                return None
            if opcode == 0x9:  # Ping
                self._send_pong(payload)
                continue
            if opcode == 0xA:  # Pong
                continue
            if opcode == 0x2:  # Binary preview frame
                continue
            if opcode == 0x1:
                if fin:
                    raw_text = payload
                else:
                    frag_opcode = 0x1
                    fragments = [payload]
                    continue
            elif opcode == 0x0 and frag_opcode == 0x1:
                fragments.append(payload)
                if sum(len(x) for x in fragments) > _WS_MAX_FRAME_BYTES:
                    self.close()
                    return None
                if not fin:
                    continue
                raw_text = b"".join(fragments)
                fragments.clear()
                frag_opcode = None
            else:
                continue

            try:
                evt = json.loads(raw_text.decode("utf-8", errors="replace"))
                if isinstance(evt, dict):
                    return evt
            except Exception:
                continue
        return None


def _interrupt_comfyui(root: str, *, prompt_id: str = "", allow_local: bool) -> None:
    """Отправляет best-effort отмену задачи в ComfyUI: удаляет из /queue и прерывает /interrupt."""
    pid = str(prompt_id or "").strip()
    if pid:
        try:
            ai_http_json(
                f"{root}/queue",
                method="POST",
                payload={"delete": [pid]},
                timeout=5.0,
                allow_local=allow_local,
            )
        except Exception as e:
            logger.warning("Не удалось удалить задачу %s из очереди ComfyUI: %s", pid, e)
    try:
        if pid:
            ai_http_json(
                f"{root}/interrupt",
                method="POST",
                payload={"prompt_id": pid},
                timeout=5.0,
                allow_local=allow_local,
            )
        else:
            ai_http_bytes(
                f"{root}/interrupt",
                method="POST",
                data=b"",
                timeout=5.0,
                allow_local=allow_local,
            )
    except AiHttpError as e:
        if pid and e.status_code == 400:
            try:
                ai_http_bytes(
                    f"{root}/interrupt",
                    method="POST",
                    data=b"",
                    timeout=5.0,
                    allow_local=allow_local,
                )
                return
            except Exception as fb_err:
                logger.warning("Не удалось прервать задачу в ComfyUI (fallback /interrupt): %s", fb_err)
                return
        logger.warning("Не удалось прервать задачу %s в ComfyUI: %s", pid or "<current>", e)
    except Exception as e:
        logger.warning("Не удалось прервать задачу %s в ComfyUI: %s", pid or "<current>", e)


def _comfyui_node_stage(node_id: str) -> str:
    if node_id in ("4", "5", "6", "7"):
        return "loading_model"
    if node_id == "3":
        return "sampling"
    if node_id == "8":
        return "decoding"
    if node_id == "9":
        return "saving"
    return "sampling"


def _emit_progress(
    on_progress: Callable[[str, int, int], None] | None,
    stage: str,
    current: int = 0,
    total: int = 0,
) -> None:
    if on_progress is None:
        return
    try:
        on_progress(stage, int(current), int(total))
    except Exception as e:
        logger.debug("Ошибка в callback прогресса AI-генерации: %s", e)


def _generate_comfyui(
    base_url: str,
    prompt: str,
    *,
    model: str,
    is_flux: bool = False,
    seed: int,
    width: int,
    height: int,
    timeout: float,
    unlimited: bool = False,
    idle_timeout: float = COMFYUI_IDLE_TIMEOUT_SEC,
    allow_local: bool,
    cancel_event: threading.Event | None,
    on_progress: Callable[[str, int, int], None] | None = None,
) -> bytes:
    root = base_url.rstrip("/")
    eff_model = (model or "").strip()
    available_checkpoints: list[str] | None = None
    if not eff_model:
        available_checkpoints = _list_comfyui_checkpoints(
            root, allow_local=allow_local, cancel_event=cancel_event
        )
        if available_checkpoints == []:
            raise CoverAiError(
                "ComfyUI has no checkpoints installed in models/checkpoints. "
                "Add a .safetensors checkpoint and restart ComfyUI."
            )
        if available_checkpoints:
            eff_model = _select_comfyui_checkpoint(available_checkpoints, is_flux=is_flux)

    workflow = _build_comfyui_workflow(
        prompt, model=eff_model, seed=seed, width=width, height=height, is_flux=is_flux
    )
    used_ckpt = str(workflow["4"]["inputs"]["ckpt_name"])
    client_id = uuid.uuid4().hex
    ws = _ComfyUiWsClient.connect(root, client_id, allow_local=allow_local)
    prompt_id = ""
    try:
        submit_timeout = 30.0 if unlimited else min(30.0, max(15.0, float(timeout)))
        try:
            submit = ai_http_json(
                f"{root}/prompt",
                method="POST",
                payload={"prompt": workflow, "client_id": client_id},
                timeout=submit_timeout,
                allow_local=allow_local,
                cancel_event=cancel_event,
            )
        except AiHttpError as e:
            if e.status_code == 400:
                if available_checkpoints is None and "value_not_in_list" in (e.body or ""):
                    available_checkpoints = _list_comfyui_checkpoints(
                        root, allow_local=allow_local, cancel_event=cancel_event
                    )
                raise CoverAiError(
                    _format_comfyui_prompt_error(e, used_ckpt, available_checkpoints)
                ) from e
            raise

        prompt_id = str(submit.get("prompt_id") or "").strip() if isinstance(submit, dict) else ""
        if not prompt_id:
            raise CoverAiError("ComfyUI did not return prompt_id")

        _emit_progress(on_progress, "queued", 0, 0)

        wait_sec = max(15.0, float(timeout)) if not unlimited else 0.0
        eff_idle = max(15.0, float(idle_timeout))
        start = time.monotonic()
        last_activity = start
        last_history_poll = 0.0
        last_step: tuple[int, int] = (-1, -1)
        last_node: str | None = None
        last_queue_rem: int | None = None
        image_meta: dict[str, Any] | None = None
        history_url = f"{root}/history/{urllib.parse.quote(prompt_id, safe='')}"

        while True:
            if cancel_event is not None and cancel_event.is_set():
                raise AiCancelledError("Generation cancelled")

            ws_finished = False
            if ws is not None and not ws.closed:
                evt = ws.recv_event(timeout=0.25)
                if cancel_event is not None and cancel_event.is_set():
                    raise AiCancelledError("Generation cancelled")
                if isinstance(evt, dict):
                    etype = str(evt.get("type") or "").strip()
                    edata = evt.get("data") if isinstance(evt.get("data"), dict) else {}
                    evt_pid = str(edata.get("prompt_id") or "").strip()
                    pid_matches = (not evt_pid) or (evt_pid == prompt_id)
                    if etype == "progress" and pid_matches:
                        try:
                            cur_step = int(edata.get("value") or 0)
                            max_step = int(edata.get("max") or 0)
                        except (TypeError, ValueError):
                            cur_step, max_step = 0, 0
                        if max_step > 0 and (cur_step, max_step) != last_step:
                            last_step = (cur_step, max_step)
                            last_activity = time.monotonic()
                            _emit_progress(on_progress, "sampling", cur_step, max_step)
                    elif etype == "executing" and pid_matches:
                        node = edata.get("node")
                        last_activity = time.monotonic()
                        if node is None and evt_pid == prompt_id:
                            ws_finished = True
                        elif node is not None:
                            node_str = str(node)
                            if node_str != last_node:
                                last_node = node_str
                                _emit_progress(on_progress, _comfyui_node_stage(node_str), 0, 0)
                    elif etype == "execution_cached" and pid_matches:
                        last_activity = time.monotonic()
                    elif etype == "execution_error" and pid_matches:
                        exc_msg = str(edata.get("exception_message") or "").strip()
                        node_type = str(edata.get("node_type") or "").strip()
                        detail = f"{node_type}: {exc_msg}" if (node_type and exc_msg) else (exc_msg or "Execution failed")
                        raise CoverAiError(f"ComfyUI execution error: {detail}")
                    elif etype == "status":
                        exec_info = edata.get("status", {}).get("exec_info", {}) if isinstance(edata.get("status"), dict) else {}
                        q_rem = exec_info.get("queue_remaining")
                        if isinstance(q_rem, int) and q_rem != last_queue_rem:
                            last_queue_rem = q_rem
                            last_activity = time.monotonic()

            now = time.monotonic()
            should_poll_history = ws_finished or ws is None or ws.closed or (now - last_history_poll >= 1.5)
            if should_poll_history:
                last_history_poll = now
                history = ai_http_json(
                    history_url,
                    method="GET",
                    timeout=5.0,
                    allow_local=allow_local,
                    cancel_event=cancel_event,
                )
                entry = history.get(prompt_id) if isinstance(history, dict) else None
                if isinstance(entry, dict):
                    exec_err = _extract_comfyui_history_error(entry)
                    if exec_err:
                        raise CoverAiError(f"ComfyUI execution error: {exec_err}")
                    image_meta = _extract_comfyui_history_image(entry)
                    if image_meta is not None:
                        break

            now = time.monotonic()
            if not unlimited and (now - start >= wait_sec):
                break
            if unlimited and (now - last_activity >= eff_idle):
                break

            if ws is None or ws.closed:
                if cancel_event is not None:
                    if cancel_event.wait(0.25):
                        raise AiCancelledError("Generation cancelled")
                else:
                    time.sleep(0.25)

        if image_meta is None:
            _interrupt_comfyui(root, prompt_id=prompt_id, allow_local=allow_local)
            if unlimited:
                raise CoverAiError(
                    f"ComfyUI stalled with no progress for {int(round(eff_idle))}s"
                )
            raise CoverAiError(f"ComfyUI timed out waiting for rendered image after {int(round(wait_sec))}s")

        qs = urllib.parse.urlencode(
            {
                "filename": str(image_meta.get("filename") or ""),
                "subfolder": str(image_meta.get("subfolder") or ""),
                "type": str(image_meta.get("type") or "output"),
            }
        )
        _status, _headers, raw = ai_http_bytes(
            f"{root}/view?{qs}",
            method="GET",
            timeout=30.0,
            allow_local=allow_local,
            cancel_event=cancel_event,
        )
        return raw
    except AiCancelledError:
        if prompt_id:
            _interrupt_comfyui(root, prompt_id=prompt_id, allow_local=allow_local)
        raise
    finally:
        if ws is not None:
            ws.close()
