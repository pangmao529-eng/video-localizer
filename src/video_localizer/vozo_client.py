"""Bounded Vozo Visual Translate public API transport; no automatic POST retry.

This API has no documented V2 selector. This client MUST NOT be advertised as
verified Visual Translate V2 support. Callers must persist task IDs and must not
retry an uncertain submission automatically. Result URLs may contain temporary
credentials and must not be logged or included in public reports.

Protocol checked 2026-11-30:
https://www.vozo.ai/docs/api_reference/endpoints/visual_translate/create
https://www.vozo.ai/docs/api_reference/endpoints/visual_translate/get
https://www.vozo.ai/docs/api_reference/endpoints/visual_translate/overview
"""

import http.client
import json
import math
import re
import time

from .seedance_client import (SeedanceError, _PinnedHTTPSConnection,
                              _exception_name, _public_addresses, _url)


DEFAULT_BASE_URL = "https://api.vozo.ai/v1"
MAX_REQUEST_BYTES = 256 * 1024
MAX_RESPONSE_BYTES = 1024 * 1024
_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,199}\Z")
_LANGUAGE = re.compile(r"[a-z]{2,3}(?:-[A-Za-z0-9]+)*\Z")
_STATES = {"queuing": "running", "processing": "running",
           "done": "completed", "failed": "failed"}


class VozoClient:
    def __init__(self, api_key, base_url=DEFAULT_BASE_URL, *, timeout=60,
                 create_timeout=180, cancelled=None):
        if not isinstance(base_url, str) or base_url.rstrip("/") != DEFAULT_BASE_URL:
            raise SeedanceError("configuration", "Vozo 须使用受支持的官方 HTTPS API 地址。")
        if (not isinstance(api_key, str) or not 1 <= len(api_key) <= 2560
                or any(ord(char) < 33 or ord(char) > 126 for char in api_key)):
            raise SeedanceError("configuration", "Vozo API 密钥无效。")
        for value in (timeout, create_timeout):
            if type(value) not in (int, float) or not 1 <= value <= 1200 or not math.isfinite(value):
                raise SeedanceError("invalid_input", "Vozo 请求超时须为 1–1200 秒。")
        if cancelled is not None and not callable(cancelled):
            raise SeedanceError("invalid_input", "取消检查器须可调用。")
        self.base_url = DEFAULT_BASE_URL
        self.timeout = timeout
        self.create_timeout = create_timeout
        self.cancelled = cancelled
        self._key = api_key

    def _check(self, deadline):
        if self.cancelled and self.cancelled():
            raise SeedanceError("cancelled", "本地等待已取消；已提交的 Vozo 任务可能继续运行。")
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise SeedanceError("timeout", "Vozo 请求已超时。")
        return remaining

    def _tick(self, connection, deadline):
        connection.timeout = self._check(deadline)
        if connection.sock is not None:
            connection.sock.settimeout(connection.timeout)

    def _safe_id(self, value):
        return (value if isinstance(value, str) and _ID.fullmatch(value)
                and self._key not in value else None)

    def _identifier(self, value, *, code="invalid_input"):
        if not self._safe_id(value):
            raise SeedanceError(code, "Vozo 资源 ID 无效。")
        return value

    def _provider_code(self, value):
        # Official error codes are numeric; never expose arbitrary server text.
        if type(value) is int and 0 <= value <= 999999:
            value = str(value)
        return (value if isinstance(value, str) and re.fullmatch(r"[0-9]{1,6}", value)
                and self._key not in value else None)

    def _media_url(self, value, *, code="invalid_input"):
        _url(value, code=code)
        if self._key in value:
            raise SeedanceError(code, "Vozo 媒体地址不能包含 API 凭据。")
        return value

    def _request(self, method, suffix, payload=None):
        modifying = method == "POST"
        deadline = time.monotonic() + (self.create_timeout if modifying else self.timeout)
        body = None
        if payload is not None:
            try:
                body = json.dumps(payload, ensure_ascii=False, separators=(",", ":"),
                                  allow_nan=False).encode("utf-8")
            except (ValueError, UnicodeError, TypeError):
                raise SeedanceError("invalid_input", "Vozo 请求内容无法编码。") from None
            if len(body) > MAX_REQUEST_BYTES:
                raise SeedanceError("invalid_input", "Vozo 请求内容过大。")
        connection = None
        started, completed, request_id, stage = False, 0, None, "connect"
        try:
            self._check(deadline)
            addresses = _public_addresses("api.vozo.ai")
            connection = _PinnedHTTPSConnection("api.vozo.ai", addresses[0],
                                                timeout=min(self._check(deadline), 30))
            connection.connect()
            self._tick(connection, deadline)
            headers = {"Authorization": "Bearer " + self._key,
                       "Accept": "application/json", "Accept-Encoding": "identity"}
            if body is not None:
                headers.update({"Content-Type": "application/json", "Content-Length": str(len(body))})
            stage, started = "send", True
            connection.request(method, "/v1" + suffix, body=body, headers=headers)
            completed = len(body) if body else 0
            stage = "response_headers"
            self._tick(connection, deadline)
            response = connection.getresponse()
            request_id = self._safe_id(response.getheader("X-Request-Id"))
            stage = "response_body"
            data = bytearray()
            while True:
                self._tick(connection, deadline)
                block = response.read1(min(65536, MAX_RESPONSE_BYTES + 1 - len(data)))
                if not block:
                    break
                data.extend(block)
                if len(data) > MAX_RESPONSE_BYTES:
                    raise SeedanceError("invalid_response", "Vozo 响应内容过大。")
            stage = "response_decode"
            try:
                value = json.loads(data)
                if not isinstance(value, dict):
                    value = None
            except (ValueError, UnicodeError, RecursionError):
                value = None
            if not 200 <= response.status < 300:
                code = ("authentication" if response.status == 401 else "permission_denied" if response.status == 403
                        else "redirect_blocked" if 300 <= response.status < 400 else "http_error")
                raise SeedanceError(code, f"Vozo 接口返回 HTTP {response.status}。",
                    http_status=response.status,
                    provider_code=self._provider_code(value.get("code")) if value else None,
                    submission_uncertain=modifying and (not 400 <= response.status < 500 or response.status == 408))
            if value is None:
                raise SeedanceError("invalid_response", "Vozo 响应格式无效。")
            return value, request_id
        except SeedanceError as error:
            if modifying and started and error.http_status is None:
                error.submission_uncertain = True
            error.failure_stage = stage
            error.completed_body_bytes = completed
            error.request_id = request_id
            error.exception_type = error.exception_type or "SeedanceError"
            raise
        except (OSError, http.client.HTTPException, ValueError) as cause:
            raise SeedanceError("network", "Vozo 网络连接失败或超时。",
                submission_uncertain=modifying and started, failure_stage=stage,
                completed_body_bytes=completed, request_id=request_id,
                exception_type=_exception_name(cause)) from None
        finally:
            if connection is not None:
                connection.close()

    def create_visual_translate(self, video_url, source_language, target_language, *,
                                user_prompt="", glossary_ids=None, project_mode="none"):
        """Create one public Visual Translate task; does not select/verify V2.

        Input videos must already have a public HTTPS URL and be <=20 minutes.
        Caller checks media duration; this transport does not fetch the source.
        """
        payload = {"video_url": self._media_url(video_url)}
        for name, value in (("source_language", source_language), ("target_language", target_language)):
            if (not isinstance(value, str) or len(value) > 64 or not _LANGUAGE.fullmatch(value)
                    or self._key in value):
                raise SeedanceError("invalid_input", "Vozo 需要明确的源语言和目标语言代码。")
            payload[name] = value
        if (not isinstance(user_prompt, str) or len(user_prompt) > 128000 or self._key in user_prompt):
            raise SeedanceError("invalid_input", "Vozo 翻译提示词无效或过长。")
        if project_mode not in ("none", "editable"):
            raise SeedanceError("invalid_input", "Vozo 项目模式须为 none 或 editable。")
        payload["project_mode"] = project_mode
        if user_prompt:
            payload["user_prompt"] = user_prompt
        if glossary_ids is not None:
            if not isinstance(glossary_ids, (list, tuple)) or len(glossary_ids) > 3:
                raise SeedanceError("invalid_input", "Vozo 最多允许 3 个术语表 ID。")
            payload["glossary_ids"] = [self._identifier(item) for item in glossary_ids]
        value, request_id = self._request("POST", "/media/frame_translate", payload)
        try:
            task_id = self._identifier(value.get("task_id"), code="invalid_response")
        except SeedanceError as error:
            error.submission_uncertain = True
            error.failure_stage = "response_validation"
            error.request_id = request_id
            raise
        result = {"task_id": task_id}
        if request_id:
            result["request_id"] = request_id
        return result

    def get_task(self, task_id):
        task_id = self._identifier(task_id)
        value, request_id = self._request("GET", "/media/frame_translate/" + task_id)
        try:
            if "task_id" in value and value["task_id"] != task_id:
                raise SeedanceError("invalid_response", "Vozo 查询结果的任务 ID 不匹配。")
            state = value.get("status")
            if not isinstance(state, str) or state not in _STATES:
                raise SeedanceError("invalid_response", "Vozo 任务状态无效。")
            result = {"task_id": task_id, "status": _STATES[state]}
            if state == "done":
                content = value.get("result")
                if not isinstance(content, dict):
                    raise SeedanceError("invalid_response", "Vozo 完成任务缺少视频结果。")
                result["video_url"] = self._media_url(content.get("video_url"), code="invalid_response")
                if content.get("project_url"):
                    result["project_url"] = self._media_url(content["project_url"], code="invalid_response")
            elif state == "failed":
                result["error_code"] = self._provider_code(value.get("err_code"))
            if request_id:
                result["request_id"] = request_id
            return result
        except SeedanceError as error:
            error.failure_stage = "response_validation"
            error.request_id = request_id
            raise
