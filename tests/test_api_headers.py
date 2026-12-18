"""API 请求头构造与错误透出回归测试（零外网依赖）。"""
from __future__ import annotations

import io
import json
import os
import sys
import threading
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import agent_demo  # noqa: E402
import multi_agent  # noqa: E402
from tests import fixtures  # noqa: E402


class _FakeResponse:
    def __init__(self, payload: dict):
        self._raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")

    def read(self) -> bytes:
        return self._raw

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return False


def _header_get_ci(req: urllib.request.Request, name: str) -> str | None:
    target = name.lower()
    for k, v in req.header_items():
        if k.lower() == target:
            return v
    return None


class BuildApiHeadersTests(unittest.TestCase):
    def test_default_user_agent_and_auth(self):
        with mock.patch("os.environ", dict(os.environ)):
            os.environ.pop("EXTRA_HEADERS", None)
            headers = agent_demo.build_api_headers("sk-test", {"Content-Type": "application/json"})
        self.assertEqual(headers["User-Agent"], agent_demo.DEFAULT_API_USER_AGENT)
        self.assertEqual(headers["Authorization"], "Bearer sk-test")
        self.assertEqual(headers["Content-Type"], "application/json")

    def test_extra_headers_merges_and_overrides_case_insensitively(self):
        extra = json.dumps({"user-agent": "custom-ua/2.0", "x-opencode-session": "poe2-foundry"})
        with mock.patch("os.environ", {**os.environ, "EXTRA_HEADERS": extra}):
            headers = agent_demo.build_api_headers("sk-test", {"Content-Type": "application/json"})
        ua_keys = [k for k in headers if k.lower() == "user-agent"]
        self.assertEqual(ua_keys, ["user-agent"])
        self.assertEqual(headers["user-agent"], "custom-ua/2.0")
        self.assertEqual(headers["x-opencode-session"], "poe2-foundry")

    def test_invalid_extra_headers_ignored(self):
        for bad in ["{not-json", '["a", "b"]', ""]:
            with mock.patch("os.environ", {**os.environ, "EXTRA_HEADERS": bad}):
                headers = agent_demo.build_api_headers("sk-test")
            self.assertEqual(headers["User-Agent"], agent_demo.DEFAULT_API_USER_AGENT)


class LlmHttpCallsTests(unittest.TestCase):
    def test_call_chat_api_without_tools_and_with_extra_headers(self):
        captured = {}

        def fake_urlopen(req, timeout=None):
            captured["req"] = req
            return _FakeResponse({"choices": [{"message": {"content": "ok"}}]})

        with mock.patch("os.environ", {**os.environ, "EXTRA_HEADERS": '{"x-session":"abc"}'}), \
                mock.patch.object(urllib.request, "urlopen", side_effect=fake_urlopen):
            res = agent_demo.call_chat_api(
                "https://example.com/v1/",
                "sk-1",
                "m1",
                [{"role": "user", "content": "hi"}],
                tools=None,
            )

        self.assertEqual(res["choices"][0]["message"]["content"], "ok")
        req = captured["req"]
        self.assertEqual(req.full_url, "https://example.com/v1/chat/completions")
        self.assertEqual(_header_get_ci(req, "User-Agent"), agent_demo.DEFAULT_API_USER_AGENT)
        self.assertEqual(_header_get_ci(req, "x-session"), "abc")
        body = json.loads(req.data.decode("utf-8"))
        self.assertNotIn("tools", body)
        self.assertNotIn("tool_choice", body)

    def test_synthesize_reports_uses_unified_headers_and_surfaces_http_body(self):
        captured = {}

        def fake_urlopen(req, timeout=None):
            captured["req"] = req
            return _FakeResponse({"choices": [{"message": {"content": "最终方案"}}]})

        with mock.patch("os.environ", {**os.environ, "EXTRA_HEADERS": '{"x-opencode-session":"p2f"}'}), \
                mock.patch.object(urllib.request, "urlopen", side_effect=fake_urlopen):
            out = multi_agent.synthesize_reports(
                [{"role": "user", "content": "test"}],
                [{"label": "机制专家", "tool_trace": [1], "reply": "结论"}],
                "https://example.com/v1",
                "sk-2",
                "m2",
            )

        self.assertEqual(out, "最终方案")
        req = captured["req"]
        self.assertEqual(_header_get_ci(req, "User-Agent"), agent_demo.DEFAULT_API_USER_AGENT)
        self.assertEqual(_header_get_ci(req, "x-opencode-session"), "p2f")

        err = urllib.error.HTTPError(
            "https://example.com/v1/chat/completions",
            403,
            "Forbidden",
            {},
            io.BytesIO(b"error code: 1010"),
        )
        with mock.patch.object(urllib.request, "urlopen", side_effect=err):
            with self.assertRaises(RuntimeError) as ctx:
                multi_agent.synthesize_reports(
                    [{"role": "user", "content": "test"}],
                    [{"label": "机制专家", "tool_trace": [], "reply": "结论"}],
                    "https://example.com/v1",
                    "sk-2",
                    "m2",
                )
        self.assertIn("HTTP 403", str(ctx.exception))
        self.assertIn("error code: 1010", str(ctx.exception))


class ModelsEndpointHeadersTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import web_ui

        cls.web_ui = web_ui
        cls._orig_log = web_ui.Handler.log_message
        web_ui.Handler.log_message = lambda *a, **k: None
        cls.server, _ = web_ui.create_http_server(0)
        cls.base = f"http://127.0.0.1:{cls.server.server_address[1]}"
        cls.opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        cls.thread = threading.Thread(
            target=cls.server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True
        )
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        cls.thread.join(timeout=5)
        cls.web_ui.Handler.log_message = cls._orig_log

    def _post_models(self, payload: dict):
        req = urllib.request.Request(
            self.base + "/api/models",
            data=json.dumps(payload).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        try:
            with self.opener.open(req, timeout=15) as resp:
                return resp.status, json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read().decode("utf-8"))

    def test_models_endpoint_sends_user_agent_and_extra_headers(self):
        captured = {}
        real_urlopen = urllib.request.urlopen

        def selective_urlopen(req, timeout=None):
            if isinstance(req, urllib.request.Request) and req.full_url.startswith("https://api.example.test"):
                captured["req"] = req
                return _FakeResponse({"data": [{"id": "m-b"}, {"id": "m-a"}]})
            return real_urlopen(req, timeout=timeout)

        with mock.patch("os.environ", {**os.environ, "EXTRA_HEADERS": '{"x-test":"yes"}'}), \
                mock.patch.object(urllib.request, "urlopen", side_effect=selective_urlopen):
            status, body = self._post_models({"base_url": "https://api.example.test/v1", "api_key": "sk-3"})

        self.assertEqual(status, 200)
        self.assertEqual(body["models"], ["m-a", "m-b"])
        req = captured["req"]
        self.assertEqual(_header_get_ci(req, "User-Agent"), agent_demo.DEFAULT_API_USER_AGENT)
        self.assertEqual(_header_get_ci(req, "x-test"), "yes")

    def test_models_endpoint_surfaces_http_error_body(self):
        err = urllib.error.HTTPError(
            "https://api.example.test/v1/models",
            403,
            "Forbidden",
            {},
            io.BytesIO(b"error code: 1010"),
        )
        real_urlopen = urllib.request.urlopen

        def selective_urlopen(req, timeout=None):
            if isinstance(req, urllib.request.Request) and req.full_url.startswith("https://api.example.test"):
                raise err
            return real_urlopen(req, timeout=timeout)

        with mock.patch.object(urllib.request, "urlopen", side_effect=selective_urlopen):
            status, body = self._post_models({"base_url": "https://api.example.test/v1", "api_key": "sk-3"})

        self.assertEqual(status, 500)
        self.assertIn("HTTP 403", body["error"])
        self.assertIn("error code: 1010", body["error"])


if __name__ == "__main__":
    unittest.main()
