"""Встроенный KOSync-обработчик (протокол синхронизации прогресса KOReader) для LAN-сервера."""

from __future__ import annotations

import hashlib
import hmac
import json
import re
from http import HTTPStatus

from core.logger import get_logger

logger = get_logger("lan_server")

MAX_KOSYNC_BODY_BYTES = 64 * 1024
_SAFE_KOSYNC_DOC_RE = re.compile(r"^[A-Za-z0-9._:-]{1,128}$")


def _md5_hex(text: str) -> str:
    return hashlib.md5(text.encode("utf-8")).hexdigest().lower()


def _check_kosync_credentials(owner, headers) -> tuple[bool, str]:
    """Проверяет заголовки ``x-auth-user`` / ``x-auth-key`` (или Basic Auth) для KOSync."""
    auth_user = str(headers.get("x-auth-user") or headers.get("X-Auth-User") or "").strip()
    auth_key = str(headers.get("x-auth-key") or headers.get("X-Auth-Key") or "").strip()

    if owner.auth_mode == "basic":
        if auth_user and auth_key:
            user_ok = hmac.compare_digest(auth_user, owner.username)
            pwd_md5 = _md5_hex(owner.password)
            key_ok = hmac.compare_digest(auth_key.lower(), pwd_md5) or hmac.compare_digest(auth_key, owner.password)
            if user_ok and key_ok:
                return True, auth_user
            return False, auth_user
        auth_hdr = str(headers.get("Authorization") or "")
        if auth_hdr and owner._check_basic_auth(auth_hdr):
            return True, owner.username
        return False, auth_user

    # В режимах none и token (токен уже проверен в префиксе /s/<token>)
    return True, auth_user or "local"


class _LanKosyncHandlerMixin:
    """Обработчик эндпоинтов KOReader KOSync (/kosync/...) для _LanRequestHandler."""

    def _send_kosync_json(
        self,
        status: int,
        payload: dict,
        *,
        head_only: bool = False,
        extra_headers: dict[str, str] | None = None,
    ) -> None:
        raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        hdrs = {"Cache-Control": "no-store"}
        if extra_headers:
            hdrs.update(extra_headers)
        self._send_bytes(
            status,
            raw,
            "application/json; charset=utf-8",
            extra_headers=hdrs,
            head_only=head_only,
        )

    def _read_kosync_json_body(self) -> tuple[dict | None, int | None, str]:
        """Безопасно читает JSON-тело запроса с жёстким лимитом ``MAX_KOSYNC_BODY_BYTES``."""
        raw_len = self.headers.get("Content-Length")
        if raw_len is None:
            return None, HTTPStatus.LENGTH_REQUIRED, "Content-Length required"
        try:
            length = int(str(raw_len).strip())
        except ValueError:
            return None, HTTPStatus.BAD_REQUEST, "Invalid Content-Length"
        if length < 0 or length > MAX_KOSYNC_BODY_BYTES:
            return None, HTTPStatus.REQUEST_ENTITY_TOO_LARGE, "Payload too large"
        if length == 0:
            return {}, None, ""
        raw = self.rfile.read(length)
        try:
            data = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            return None, HTTPStatus.BAD_REQUEST, "Invalid JSON payload"
        if not isinstance(data, dict):
            return None, HTTPStatus.BAD_REQUEST, "JSON object expected"
        return data, None, ""

    def _verify_kosync_auth(self, *, head_only: bool = False) -> bool:
        owner = self._owner()
        client_ip = self.client_address[0] if self.client_address else ""
        ok, _user = _check_kosync_credentials(owner, self.headers)
        if ok:
            owner._clear_auth_failures(client_ip)
            return True
        if owner.auth_mode == "basic":
            retry_after = owner._record_auth_failure(client_ip)
            if retry_after > 0:
                self._send_kosync_json(
                    HTTPStatus.TOO_MANY_REQUESTS,
                    {"message": "Too Many Requests"},
                    head_only=head_only,
                    extra_headers={"Retry-After": str(retry_after)},
                )
                return False
        self._send_kosync_json(
            HTTPStatus.UNAUTHORIZED,
            {"message": "Unauthorized"},
            head_only=head_only,
        )
        return False

    def _handle_kosync_request(
        self,
        segments: list[str],
        *,
        method: str = "GET",
        head_only: bool = False,
    ) -> None:
        owner = self._owner()
        if not getattr(owner, "kosync_enabled", True):
            self._send_kosync_json(HTTPStatus.NOT_FOUND, {"message": "KOSync disabled"}, head_only=head_only)
            return

        # GET /kosync/healthcheck
        if segments == ["healthcheck"]:
            if method not in ("GET", "HEAD"):
                self._send_kosync_json(HTTPStatus.METHOD_NOT_ALLOWED, {"message": "Method Not Allowed"}, head_only=head_only)
                return
            self._send_kosync_json(HTTPStatus.OK, {"state": "OK"}, head_only=head_only)
            return

        # POST /kosync/users/create
        if segments == ["users", "create"]:
            if method != "POST":
                self._send_kosync_json(HTTPStatus.METHOD_NOT_ALLOWED, {"message": "Method Not Allowed"}, head_only=head_only)
                return
            data, err_status, err_msg = self._read_kosync_json_body()
            if err_status is not None or data is None:
                self._send_kosync_json(err_status or HTTPStatus.BAD_REQUEST, {"message": err_msg})
                return
            req_user = str(data.get("username") or "").strip()
            req_pass = str(data.get("password") or "").strip()
            if not req_user:
                self._send_kosync_json(HTTPStatus.BAD_REQUEST, {"message": "Missing username"})
                return
            if owner.auth_mode == "basic":
                user_ok = hmac.compare_digest(req_user, owner.username)
                pwd_ok = hmac.compare_digest(req_pass.lower(), _md5_hex(owner.password)) or hmac.compare_digest(
                    req_pass, owner.password
                )
                if not (user_ok and pwd_ok):
                    self._send_kosync_json(HTTPStatus.UNAUTHORIZED, {"message": "Invalid credentials"})
                    return
            self._send_kosync_json(HTTPStatus.CREATED, {"username": req_user})
            return

        # GET /kosync/users/auth
        if segments == ["users", "auth"]:
            if method not in ("GET", "HEAD"):
                self._send_kosync_json(HTTPStatus.METHOD_NOT_ALLOWED, {"message": "Method Not Allowed"}, head_only=head_only)
                return
            if not self._verify_kosync_auth(head_only=head_only):
                return
            self._send_kosync_json(HTTPStatus.OK, {"authorized": "OK"}, head_only=head_only)
            return

        # PUT /kosync/syncs/progress
        if segments == ["syncs", "progress"]:
            if method != "PUT":
                self._send_kosync_json(HTTPStatus.METHOD_NOT_ALLOWED, {"message": "Method Not Allowed"}, head_only=head_only)
                return
            if not self._verify_kosync_auth(head_only=False):
                return
            store = owner.user_state_store
            if store is None:
                self._send_kosync_json(HTTPStatus.SERVICE_UNAVAILABLE, {"message": "State store unavailable"})
                return
            data, err_status, err_msg = self._read_kosync_json_body()
            if err_status is not None or data is None:
                self._send_kosync_json(err_status or HTTPStatus.BAD_REQUEST, {"message": err_msg})
                return
            doc = str(data.get("document") or "").strip()
            if not doc or not _SAFE_KOSYNC_DOC_RE.fullmatch(doc):
                self._send_kosync_json(HTTPStatus.BAD_REQUEST, {"message": "Invalid document id"})
                return
            progress = str(data.get("progress") or "")[:2048]
            raw_pct = data.get("percentage", 0.0)
            try:
                pct_f = float(raw_pct)
            except (TypeError, ValueError):
                pct_f = 0.0
            if pct_f > 1.0:
                pct_f = min(1.0, pct_f / 100.0)
            pct_f = max(0.0, min(1.0, pct_f))
            device = str(data.get("device") or "KOReader").strip()[:128] or "KOReader"
            device_id = str(data.get("device_id") or "").strip()[:128]

            rec = store.upsert_kosync_progress(
                document=doc,
                progress=progress,
                percentage=pct_f,
                device=device,
                device_id=device_id,
            )
            pct_int = int(round(pct_f * 100))
            owner._emit_transfer(
                client_ip=self.client_address[0] if self.client_address else "",
                user_agent=self.headers.get("User-Agent", "") or f"KOReader ({device})",
                filename=f"KOSync {pct_int}% ({doc[:12]})",
                mode="kosync",
                size_bytes=len(progress.encode("utf-8")),
            )
            self._send_kosync_json(
                HTTPStatus.OK,
                {"document": doc, "timestamp": int(rec["timestamp"])},
            )
            return

        # GET /kosync/syncs/progress/<document>
        if len(segments) == 3 and segments[0] == "syncs" and segments[1] == "progress":
            if method not in ("GET", "HEAD"):
                self._send_kosync_json(HTTPStatus.METHOD_NOT_ALLOWED, {"message": "Method Not Allowed"}, head_only=head_only)
                return
            if not self._verify_kosync_auth(head_only=head_only):
                return
            store = owner.user_state_store
            if store is None:
                self._send_kosync_json(HTTPStatus.SERVICE_UNAVAILABLE, {"message": "State store unavailable"}, head_only=head_only)
                return
            doc = str(segments[2] or "").strip()
            if not doc or not _SAFE_KOSYNC_DOC_RE.fullmatch(doc):
                self._send_kosync_json(HTTPStatus.BAD_REQUEST, {"message": "Invalid document id"}, head_only=head_only)
                return
            rec = store.get_kosync_progress(doc)
            self._send_kosync_json(HTTPStatus.OK, rec or {}, head_only=head_only)
            return

        self._send_kosync_json(HTTPStatus.NOT_FOUND, {"message": "Not found"}, head_only=head_only)
