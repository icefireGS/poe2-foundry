import json
from unittest import TestCase
import agent_demo
import multi_agent
import p2f_gem_links as links
import scrape_poe2db_gem_details as details


class GemLinks(TestCase):
    @classmethod
    def setUpClass(cls):
        cls.db = agent_demo.ModDatabase(agent_demo.DATA_PATH)

    def test_all_searing_tiers(self):
        self.assertIn("check_support_compatibility", multi_agent.EXPERT_META["skill"]["tools"])
        data = json.loads(
            agent_demo.dispatch_tool(
                self.db, "check_support_compatibility", {"skill": "灰烬之捷", "support": "焚躯烈焰"}
            )
        )
        self.assertIn("Hit", data["active_types"])
        self.assertEqual(
            [x["name"] for x in data["results"]], ["焚躯烈焰 I", "焚躯烈焰 II", "焚躯烈焰 III"]
        )
        for item in data["results"]:
            self.assertEqual(item["status"], "可辅助")
            self.assertTrue(item["recommended"])
        result = links.check(self.db, "Herald_of_Ash", "Searing_Flame_II")
        self.assertEqual(len(result["results"]), 1)
        self.assertEqual(links.check(self.db, "灰烬之捷", "不存在的辅助")["status"], "未确认")

    def test_every_local_pair_is_bidirectional(self):
        rows = self.db.skills_by_slug
        a = {(k, j) for k, r in rows.items() for j in r.get("supported_by", []) if j in rows}
        b = {(j, k) for k, r in rows.items() for j in r.get("supported_gems", []) if j in rows}
        self.assertEqual(len(a ^ b), 0)

    def test_rebuild_removes_stale_local_reverse_only(self):
        rows = [
            dict(slug="A", supported_by=["X"]),
            dict(slug="B", supported_by=["Y"]),
            dict(slug="Y", supported_gems=["A", "unknown"]),
            dict(slug="X"),
        ]
        links.rebuild_reverse(rows)
        links.rebuild_reverse(rows)
        self.assertEqual(rows[2]["supported_gems"], ["B", "unknown"])
        self.assertEqual(rows[3]["supported_gems"], ["A"])

    def test_incomplete_source_rejected(self):
        raw = '<div class="name">Type</div><div class="value">Attack, Hit</div><div id="SupportedBy" class="tab-pane fade"><h5 class="card-header">Supported By /2 </h5><div class="flex-shrink-0"><a href="/cn/X">X</a></div></div>'
        self.assertFalse(details.verified_links(raw))
        self.assertTrue(details.verified_links(raw.replace("/2 ", "/1 ")))
        self.assertEqual(details.parse_detail_page(raw)["active_types"], "Attack, Hit")
