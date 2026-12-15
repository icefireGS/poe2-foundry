"""P2F 本地 MCP Server 协议与工具调用回归测试（零第三方依赖）。"""
from __future__ import annotations

import io
import json
import unittest

import agent_demo
import mcp_server
from tests import fixtures


class McpServerTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.db = fixtures.get_db()
        cls.srv = mcp_server.P2FMcpServer(db=cls.db)

    def test_initialize_negotiates_protocol_and_capabilities(self):
        resp = self.srv.handle_request({
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {"protocolVersion": "2025-03-26", "clientInfo": {"name": "test"}},
        })
        self.assertEqual(resp["id"], 1)
        res = resp["result"]
        self.assertEqual(res["protocolVersion"], "2025-03-26")
        self.assertEqual(res["serverInfo"]["name"], "poe2-foundry")
        self.assertIn("tools", res["capabilities"])
        self.assertIn("resources", res["capabilities"])
        self.assertIn("PoE2", res["instructions"])

    def test_notification_returns_none(self):
        resp = self.srv.handle_request({
            "jsonrpc": "2.0",
            "method": "notifications/initialized",
        })
        self.assertIsNone(resp)

    def test_ping(self):
        resp = self.srv.handle_request({"jsonrpc": "2.0", "id": 2, "method": "ping"})
        self.assertEqual(resp["result"], {})

    def test_tools_list_matches_agent_demo_tools(self):
        resp = self.srv.handle_request({"jsonrpc": "2.0", "id": 3, "method": "tools/list"})
        tools = resp["result"]["tools"]
        expected = {t["function"]["name"] for t in agent_demo.TOOLS}
        actual = {t["name"] for t in tools}
        self.assertEqual(actual, expected)
        for t in tools:
            self.assertIn("inputSchema", t)
            self.assertTrue(t["annotations"]["readOnlyHint"])

    def test_tools_call_list_metadata_and_search_uniques(self):
        r1 = self.srv.handle_request({
            "jsonrpc": "2.0",
            "id": 4,
            "method": "tools/call",
            "params": {"name": "list_metadata", "arguments": {}},
        })
        self.assertFalse(r1["result"]["isError"])
        meta = json.loads(r1["result"]["content"][0]["text"])
        self.assertIn("categories_by_group", meta)
        self.assertGreater(len(meta["categories_by_group"]), 8)

        r2 = self.srv.handle_request({
            "jsonrpc": "2.0",
            "id": 5,
            "method": "tools/call",
            "params": {"name": "search_uniques", "arguments": {"keywords": ["苍白王谕"]}},
        })
        self.assertFalse(r2["result"]["isError"])
        data = json.loads(r2["result"]["content"][0]["text"])
        self.assertGreaterEqual(data["matched_count"], 1)
        self.assertEqual(len(data["items"][0]["affinity_mods"]), 97)

    def test_tools_call_unknown_tool_returns_is_error(self):
        resp = self.srv.handle_request({
            "jsonrpc": "2.0",
            "id": 6,
            "method": "tools/call",
            "params": {"name": "not_a_real_tool", "arguments": {}},
        })
        self.assertTrue(resp["result"]["isError"])

    def test_resources_list_and_read(self):
        lst = self.srv.handle_request({"jsonrpc": "2.0", "id": 7, "method": "resources/list"})
        uris = {r["uri"] for r in lst["result"]["resources"]}
        self.assertIn("p2f://custom-logic", uris)
        self.assertIn("p2f://stats", uris)

        st = self.srv.handle_request({
            "jsonrpc": "2.0",
            "id": 8,
            "method": "resources/read",
            "params": {"uri": "p2f://stats"},
        })
        stats = json.loads(st["result"]["contents"][0]["text"])
        self.assertEqual(stats["mods"], len(self.db.mods))
        self.assertEqual(stats["uniques"], len(self.db.uniques))

    def test_ndjson_framing_roundtrip(self):
        buf_in = io.StringIO(json.dumps({"jsonrpc": "2.0", "id": 9, "method": "ping"}) + "\n")
        msg, framed = mcp_server._read_message(buf_in)
        self.assertFalse(framed)
        resp = self.srv.handle_request(msg)
        buf_out = io.StringIO()
        mcp_server._write_message(buf_out, resp, framed)
        parsed = json.loads(buf_out.getvalue().strip())
        self.assertEqual(parsed, {"jsonrpc": "2.0", "id": 9, "result": {}})


if __name__ == "__main__":
    unittest.main()
