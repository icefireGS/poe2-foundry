import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import p2f_codex_market as market
import p2f_codex_setup as setup
import p2f_workbench as wb


class WorkbenchTests(unittest.TestCase):
    def test_stdio_offline(self):
        messages = [
            ("initialize", {"protocolVersion": "2025-06-18"}),
            ("tools/list", {}),
            ("tools/call", {"name": "p2f_status"}),
            ("tools/call", {"name": "get_my_cn_character", "arguments": {"share_url": "invalid"}}),
            ("tools/call", {"name": "p2f_pob", "arguments": {"subject": "target"}}),
            ("tools/call", {"name": "list_metadata"}),
        ]
        requests = "".join(json.dumps(dict(jsonrpc="2.0", id=i, method=m, params=p)) + "\n"
                           for i, (m, p) in enumerate(messages))
        with tempfile.TemporaryDirectory() as temp:
            run = subprocess.run([sys.executable, str(setup.SCRIPT)], cwd=temp, input=requests,
                                 encoding="utf8", capture_output=True, check=True, timeout=45)
        rows = [json.loads(line) for line in run.stdout.splitlines()]
        self.assertEqual(len(rows), len(messages))
        tools = {t["name"]: t for t in rows[1]["result"]["tools"]}
        self.assertTrue({"search_mods", "compare_pob_changes", "p2f_market_search",
                         "optimize_budget_purchase", "p2f_pob"} <= tools.keys())
        self.assertNotIn("check_pob2_update", tools)
        self.assertNotIn("share_url", tools["get_my_cn_character"]["inputSchema"]["properties"])
        self.assertFalse(tools["optimize_budget_purchase"]["annotations"]["readOnlyHint"])
        self.assertFalse(rows[2]["result"]["isError"])
        self.assertEqual(rows[3]["error"]["code"], -32602)
        self.assertTrue(rows[4]["result"]["isError"])
        self.assertFalse(rows[5]["result"]["isError"])

    def test_market_exact_jewel_filter(self):
        filters = [{"id": "explicit.stat_1604736568", "min": 2}]
        q = market.payload("jewel", filters, "蓝玉")["query"]
        self.assertEqual(q["stats"][0]["filters"][0], dict(id=filters[0]["id"], value={"min": 2}))
        with self.assertRaises(ValueError):
            market.payload("jewel", [{"id": "url"}])

    def test_market_excludes_account(self):
        response = {"id": "abc", "result": ["x"], "total": 1}
        listing = dict(item=dict(name="珠宝", explicitMods=[{"description": "[Cold|冰霜]"}]),
                       listing=dict(account="secret", price=dict(currency="chaos", amount=2)))
        with patch.object(market, "trade", side_effect=[("CN", response), ("CN", {"result": [listing]})]), \
                patch.object(market.time, "sleep"):
            data = market.search(category="jewel", filters=[], base="蓝玉")
        self.assertNotIn("secret", str(data))
        self.assertEqual(data["listings"][0]["mods"]["explicitMods"], ["冰霜"])

    def test_failed_refresh_drops_stale_data(self):
        tool = object.__new__(wb.Workbench)
        tool.mine = {"old": True}
        with patch.object(tool, "get_db"), patch.object(wb.wg, "fresh_for_plan", side_effect=ValueError):
            with self.assertRaises(ValueError):
                tool.character(True)
        self.assertIsNone(tool.mine)

    def test_redaction(self):
        data = dict(raw=[{"share_code": "private", "cookie": "private"}],
                    text="https://www.wegame.com.cn/helper/poe2/#/share/private")
        self.assertNotIn("private", str(wb.public(data)))

    def test_context_cleanup(self):
        before = wb.snapshots.ACTIVE.get()
        with self.assertRaises(ValueError), wb.bind(wb.snapshots.ACTIVE, {"name": "临时"}):
            raise ValueError
        self.assertIs(wb.snapshots.ACTIVE.get(), before)

    def test_workspace_preserves_notes(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp)
            (path / "README.md").write_text("existing")
            setup.provision(path)
            self.assertEqual((path / "README.md").read_text(), "existing")
            self.assertTrue((path / "AGENTS.md").exists())
