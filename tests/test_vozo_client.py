import io
import json
import socket
import unittest
from unittest.mock import Mock, patch

from video_localizer import vozo_client as vc


class Response:
    def __init__(self, value=None, *, raw=None, status=200, headers=None):
        self.status = status
        self.stream = io.BytesIO(json.dumps(value).encode() if raw is None else raw)
        self.headers = headers or {}

    def read1(self, amount):
        return self.stream.read(amount)

    def getheader(self, name):
        return self.headers.get(name)


class VozoClientTests(unittest.TestCase):
    def setUp(self):
        self.secret = "synthetic-vozo-key-not-real"
        self.url = "https://media.example.com/clip.mp4?signature=synthetic-ticket"
        self.client = vc.VozoClient(self.secret)
        self.conn = Mock(sock=None)
        self.dns = patch.object(vc, "_public_addresses", return_value=["8.8.8.8"]).start()
        self.factory = patch.object(vc, "_PinnedHTTPSConnection", return_value=self.conn).start()
        self.addCleanup(patch.stopall)

    def response(self, value=None, **kwargs):
        self.conn.getresponse.return_value = Response(value, **kwargs)

    def create(self, **kwargs):
        return self.client.create_visual_translate(self.url, "zh-CN", "ko", **kwargs)

    def assert_error(self, call, code, uncertain=False):
        with self.assertRaises(vc.SeedanceError) as caught:
            call()
        error = caught.exception
        self.assertEqual(error.code, code)
        self.assertEqual(error.submission_uncertain, uncertain)
        self.assertFalse(error.retryable)
        for text in (str(error), repr(error), json.dumps(vars(error))):
            self.assertNotIn(self.secret, text)
            self.assertNotIn("synthetic-ticket", text)
        return error

    def test_create_uses_documented_fields_and_official_pinned_host(self):
        self.response({"task_id": "task-001", "extra": self.secret})
        result = self.create(user_prompt="保留原字号", glossary_ids=["glossary-1"], project_mode="editable")
        self.assertEqual(result, {"task_id": "task-001"})
        args, kwargs = self.conn.request.call_args
        self.assertEqual(args, ("POST", "/v1/media/frame_translate"))
        self.assertEqual(json.loads(kwargs["body"]), {"video_url": self.url, "source_language": "zh-CN",
            "target_language": "ko", "project_mode": "editable", "user_prompt": "保留原字号", "glossary_ids": ["glossary-1"]})
        self.assertEqual(kwargs["headers"]["Authorization"], "Bearer " + self.secret)
        self.assertEqual(int(kwargs["headers"]["Content-Length"]), len(kwargs["body"]))
        self.dns.assert_called_once_with("api.vozo.ai")
        self.factory.assert_called_once_with("api.vozo.ai", "8.8.8.8", timeout=unittest.mock.ANY)
        self.conn.close.assert_called_once()

    def test_defaults_do_not_claim_v2_or_inject_unsupported_fields(self):
        self.response({"task_id": "task-001"})
        self.create()
        self.assertEqual(json.loads(self.conn.request.call_args.kwargs["body"]), {
            "video_url": self.url, "source_language": "zh-CN", "target_language": "ko", "project_mode": "none"})

    def test_invalid_configuration_never_connects(self):
        for base in (None, "http://api.vozo.ai/v1", "https://evil.example/v1", vc.DEFAULT_BASE_URL + "?key=1"):
            self.assert_error(lambda: vc.VozoClient(self.secret, base_url=base), "configuration")
        for key in (None, "", "key\r\nInjected: x", "密钥"):
            self.assert_error(lambda: vc.VozoClient(key), "configuration")
        for timeout in (True, 0, 1201, float("nan"), float("inf"), 10**400):
            self.assert_error(lambda: vc.VozoClient(self.secret, timeout=timeout), "invalid_input")
        self.factory.assert_not_called()

    def test_invalid_payload_and_unsafe_urls_never_connect(self):
        for url in ("http://example.com/x", "https://127.0.0.1/x", "https://localhost/x",
                    "https://u:p@example.com/x", self.url + "#fragment", self.url + self.secret):
            self.assert_error(lambda: self.client.create_visual_translate(url, "zh-CN", "ko"), "invalid_input")
        for language in (None, "auto", "zh_CN", "", self.secret):
            self.assert_error(lambda: self.client.create_visual_translate(self.url, language, "ko"), "invalid_input")
        for kwargs in ({"user_prompt": self.secret}, {"user_prompt": "\ud800"}, {"user_prompt": "x" * 128001},
                       {"glossary_ids": ["g"] * 4}, {"glossary_ids": ["../bad"]}, {"project_mode": "v2"}):
            self.assert_error(lambda: self.create(**kwargs), "invalid_input")
        self.factory.assert_not_called()

    def test_query_normalizes_all_documented_states_and_filters_server_fields(self):
        for native, normalized in (("queuing", "running"), ("processing", "running"), ("done", "completed"), ("failed", "failed")):
            self.response({"status": native, "err_code": "40050", "err_message": self.secret,
                           "result": {"video_url": self.url, "project_url": "https://app.vozo.ai/project/one"},
                           "secret_echo": self.secret})
            result = self.client.get_task("task-001")
            expected = {"task_id": "task-001", "status": normalized}
            if native == "done":
                expected.update(video_url=self.url, project_url="https://app.vozo.ai/project/one")
            elif native == "failed":
                expected["error_code"] = "40050"
            self.assertEqual(result, expected)
        self.assertEqual(self.conn.request.call_args.args, ("GET", "/v1/media/frame_translate/task-001"))
        self.assertIsNone(self.conn.request.call_args.kwargs["body"])

    def test_invalid_task_ids_do_not_reach_network(self):
        for task_id in ("", "../escape", "task?query", self.secret, "a" * 201):
            self.assert_error(lambda: self.client.get_task(task_id), "invalid_input")
        self.factory.assert_not_called()

    def test_invalid_status_or_completed_result_is_not_completion(self):
        for value in ({"status": "unknown"}, {"status": []}, {"status": "done"},
                      {"status": "processing", "task_id": "another-task"},
                      {"status": "done", "result": {"video_url": "https://127.0.0.1/x"}},
                      {"status": "done", "result": {"video_url": self.url + self.secret}}):
            self.response(value)
            error = self.assert_error(lambda: self.client.get_task("task-001"), "invalid_response")
            self.assertEqual(error.failure_stage, "response_validation")

    def test_http_failures_are_sanitized_and_redirects_never_followed(self):
        for status, code, uncertain in ((401, "authentication", False), (403, "permission_denied", False),
                                       (400, "http_error", False), (408, "http_error", True),
                                       (503, "http_error", True), (302, "redirect_blocked", True)):
            self.conn.request.reset_mock()
            self.response({"code": 104, "message": self.secret + self.url}, status=status,
                          headers={"X-Request-Id": "safe-id", "Location": "https://evil.example"})
            error = self.assert_error(self.create, code, uncertain)
            self.assertEqual(error.provider_code, "104")
            self.assertEqual(error.request_id, "safe-id")
            self.conn.request.assert_called_once()

    def test_connect_failure_is_definite_and_post_timeout_is_uncertain(self):
        self.conn.connect.side_effect = socket.timeout(self.secret + self.url)
        self.assert_error(self.create, "network")
        self.conn.request.assert_not_called()
        self.conn.connect.side_effect = None
        self.conn.getresponse.side_effect = socket.timeout(self.secret + self.url)
        error = self.assert_error(self.create, "network", True)
        self.assertEqual(error.failure_stage, "response_headers")
        self.assertGreater(error.completed_body_bytes, 0)
        self.conn.request.assert_called_once()
        self.assert_error(lambda: self.client.get_task("task-001"), "network")

    def test_malformed_create_is_uncertain_and_not_retried(self):
        for value in ({}, {"task_id": "../bad"}, {"task_id": self.secret}, {"code": 1000}):
            self.conn.request.reset_mock()
            self.response(value)
            self.assert_error(self.create, "invalid_response", True)
            self.conn.request.assert_called_once()
        for raw in (b"not json", b"[]", b"x" * (vc.MAX_RESPONSE_BYTES + 1)):
            self.conn.request.reset_mock()
            self.response(raw=raw)
            self.assert_error(self.create, "invalid_response", True)
            self.conn.request.assert_called_once()

    def test_server_metadata_does_not_leak_credentials(self):
        self.response({"code": self.secret, "message": self.secret}, status=400,
                      headers={"X-Request-Id": self.secret})
        error = self.assert_error(self.create, "http_error")
        self.assertIsNone(error.provider_code)
        self.assertIsNone(error.request_id)
        self.response({"status": "failed", "err_code": self.secret, "err_message": self.url})
        self.assertEqual(self.client.get_task("task-001"), {"task_id": "task-001", "status": "failed", "error_code": None})

    def test_cancellation_before_send_does_not_submit(self):
        self.client.cancelled = lambda: True
        self.assert_error(self.create, "cancelled")
        self.conn.request.assert_not_called()
        self.factory.assert_not_called()


if __name__ == "__main__":
    unittest.main()
