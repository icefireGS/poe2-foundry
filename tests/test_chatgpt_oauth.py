"""OpenAI Sign in with ChatGPT (SIWC) 单元测试。"""
from __future__ import annotations

import base64
import json
import sys
import tempfile
import time
import unittest
import urllib.parse
import urllib.request
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import chatgpt_oauth  # noqa: E402


def _fake_jwt(claims: dict) -> str:
    hdr = base64.urlsafe_b64encode(b'{"alg":"RS256"}').rstrip(b"=").decode("ascii")
    pay = base64.urlsafe_b64encode(json.dumps(claims).encode("utf-8")).rstrip(b"=").decode("ascii")
    return f"{hdr}.{pay}.sig"


class ChatGptOAuthTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.state_path = Path(self._tmp.name) / "chatgpt_oauth.json"
        self._patch = mock.patch.object(chatgpt_oauth, "OAUTH_STATE_PATH", self.state_path)
        self._patch.start()
        self.addCleanup(self._patch.stop)
        self.addCleanup(chatgpt_oauth._stop_pending_server)

    def test_start_oauth_flow_dynamic_registration_and_callback(self):
        res = chatgpt_oauth.start_oauth_flow()
        parsed = urllib.parse.urlparse(res["auth_url"])
        qs = urllib.parse.parse_qs(parsed.query)
        self.assertEqual(qs["client_id"][0], "dynamic_agent_client")
        self.assertTrue(qs["ext_agent_host_id"][0].startswith("urn:uuid:"))
        self.assertEqual(qs["agent_name_hint"][0], "PoE2 Foundry")
        self.assertEqual(qs["code_challenge_method"][0], "S256")
        self.assertEqual(qs["resource"][0], "https://api.openai.com/v1")
        self.assertIn("chatgpt.tokens.use.direct", qs["scope"][0])

        state = qs["state"][0]
        redirect_uri = qs["redirect_uri"][0]
        fake_id_token = _fake_jwt({"email": "exile@poe2.test", "name": "Exile"})

        with mock.patch.object(
            chatgpt_oauth,
            "_post_form",
            return_value={
                "access_token": "at_123",
                "refresh_token": "rt_456",
                "id_token": fake_id_token,
                "expires_in": 3600,
            },
        ) as post_mock:
            cb_url = f"{redirect_uri}?code=auth_code_abc&state={urllib.parse.quote(state)}&client_id=oaiapp_issued_999"
            opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
            with opener.open(cb_url, timeout=5) as resp:
                self.assertEqual(resp.status, 200)
                body = resp.read().decode("utf-8")
                self.assertIn("exile@poe2.test", body)

        post_mock.assert_called_once()
        form_sent = post_mock.call_args[0][1]
        self.assertEqual(form_sent["client_id"], "oaiapp_issued_999")
        self.assertEqual(form_sent["code"], "auth_code_abc")

        status = chatgpt_oauth.get_oauth_status()
        self.assertTrue(status["logged_in"])
        self.assertEqual(status["client_id"], "oaiapp_issued_999")
        self.assertEqual(status["account"]["email"], "exile@poe2.test")

        # 第二次授权应复用已签发的 client_id，不再发 dynamic_agent_client
        res2 = chatgpt_oauth.start_oauth_flow()
        qs2 = urllib.parse.parse_qs(urllib.parse.urlparse(res2["auth_url"]).query)
        self.assertEqual(qs2["client_id"][0], "oaiapp_issued_999")
        self.assertNotIn("ext_agent_host_id", qs2)

    def test_token_refresh_when_expired(self):
        chatgpt_oauth._save_store({
            "ext_agent_host_id": "urn:uuid:1111",
            "client_id": "oaiapp_abc",
            "access_token": "old_at",
            "refresh_token": "rt_old",
            "expires_at": time.time() - 10,
        })
        with mock.patch.object(
            chatgpt_oauth,
            "_post_form",
            return_value={
                "access_token": "new_at",
                "refresh_token": "rt_new",
                "expires_in": 3600,
            },
        ) as post_mock:
            tok = chatgpt_oauth.get_valid_access_token()
        self.assertEqual(tok, "new_at")
        self.assertEqual(post_mock.call_args[0][1]["grant_type"], "refresh_token")
        self.assertEqual(post_mock.call_args[0][1]["client_id"], "oaiapp_abc")

    def test_convert_messages_and_tools_for_responses_api(self):
        messages = [
            {"role": "system", "content": "sys rules"},
            {"role": "user", "content": "查一下献祭之心"},
            {
                "role": "assistant",
                "content": "",
                "tool_calls": [
                    {"id": "call_1", "type": "function", "function": {"name": "search_uniques", "arguments": '{"query":"献祭之心"}'}}
                ],
            },
            {"role": "tool", "tool_call_id": "call_1", "content": '{"items":[]}'},
        ]
        instructions, inp = chatgpt_oauth.convert_chat_messages_to_responses_input(messages)
        self.assertEqual(instructions, "sys rules")
        self.assertEqual(inp[0], {"role": "user", "content": "查一下献祭之心"})
        self.assertEqual(inp[1]["type"], "function_call")
        self.assertEqual(inp[1]["call_id"], "call_1")
        self.assertEqual(inp[2], {"type": "function_call_output", "call_id": "call_1", "output": '{"items":[]}'})

        tools = chatgpt_oauth.convert_chat_tools_to_responses_tools([
            {"type": "function", "function": {"name": "search_uniques", "description": "desc", "parameters": {"type": "object"}}}
        ])
        self.assertEqual(tools[0]["name"], "search_uniques")
        self.assertNotIn("function", tools[0])

    def test_parse_responses_sse_text_and_function_call(self):
        sse_lines = [
            b"event: response.output_text.delta\n",
            b'data: {"type":"response.output_text.delta","delta":"hello "}\n',
            b"\n",
            b"event: response.completed\n",
            b'data: {"type":"response.completed","response":{"output":[{"type":"message","content":[{"type":"output_text","text":"hello world"}]},{"type":"function_call","call_id":"call_42","name":"search_mods","arguments":"{\\"q\\":\\"life\\"}"}]}}\n',
            b"\n",
        ]
        out = chatgpt_oauth.parse_responses_sse_lines(sse_lines)
        msg = out["choices"][0]["message"]
        self.assertEqual(msg["content"], "hello world")
        self.assertEqual(len(msg["tool_calls"]), 1)
        self.assertEqual(msg["tool_calls"][0]["id"], "call_42")
        self.assertEqual(msg["tool_calls"][0]["function"]["name"], "search_mods")


if __name__ == "__main__":
    unittest.main()
