import json
import unittest
from types import SimpleNamespace
from unittest.mock import patch, MagicMock

import p2f_affix_pools as pools
import p2f_stat_priorities as priorities
import p2f_weight_architect as architect


class PoolTests(unittest.TestCase):
    def setUp(self):
        self.entries = [dict(slot="珠宝(孔1)", base_type="Ruby"), dict(slot="珠宝(孔2)", base_type="Sapphire")]
        mods = [dict(category=c, category_group="珠宝", text=t, source=src, affix_type="前缀")
                for c, t, src in [("红玉", "火焰伤害提高 (8—12)%", "基础"),
                                  ("红玉", "火焰伤害提高 (1—4)%", "基础"),
                                  ("红玉", "近战击中时获得 1 怒火", "渎灵词缀"),
                                  ("蓝玉", "冰霜伤害提高 (8—12)%", "基础"),
                                  ("蓝玉", "未映射词条", "精华")]]
        with patch.object(pools, "stat_index", return_value={"火焰伤害提高#%": "fire", "冰霜伤害提高#%": "cold",
                                                            "近战击中时获得#怒火": "rage"}):
            self.data = pools.collect(self.entries, SimpleNamespace(mods=mods))

    def test_exact_category_drives_search_and_scoring(self):
        self.assertEqual(pools.category(dict(base_type="Grand Bracers")), "手套(dex)")
        self.assertEqual(pools.category(dict(base_type="Fierce Greathelm")), "头盔(str)")
        profile = dict(stat_weights=dict(inc_fire=1, inc_cold=2))
        pools.assign(profile, self.data, {"红玉": {"1": 2.4, "0": 1.8, "999": 100}})
        red, blue = [pools.for_item(profile, e) for e in self.entries]
        self.assertEqual(red["stat_weights"]["inc_fire"], 1.8)
        self.assertEqual(set(blue["item_stats"]), {"cold"})
        self.assertEqual(red["item_stats"]["fire"]["roll"], 10)
        self.assertAlmostEqual(pools.bonus(red, ["近战击中时获得 1 怒火"], [None]), 14.4)
        payload = {"query": {"stats": [{"type": "and", "filters": [{"id": "cold"}]}]}}
        q = priorities.direct(payload, "珠宝", red, {}, (), {})
        self.assertEqual(q["query"]["type"], "红玉")
        self.assertEqual([f["id"] for f in q["query"]["stats"][0]["filters"]], ["rage", "fire"])
        self.assertEqual(pools.bonus(blue, ["近战击中时获得 1 怒火"], [None]), 0)

    def test_full_compact_pool_provided_before_inference(self):
        op = MagicMock()
        response = {"choices": [{"message": {"content": json.dumps(
            dict(stat_weights={}, pool_weights={"红玉": {"1": 2.2}}))}}]}
        op.open.return_value.__enter__.return_value.read.return_value = json.dumps(response).encode()
        with (patch.object(architect, "_get_llm_credentials", return_value=("https://example.invalid", "fake", "test")),
              patch("urllib.request.build_opener", return_value=op)):
            result = architect._synthesize_via_llm("test", self.entries, {}, {}, pool_data=self.data)
        prompt = json.loads(op.open.call_args.args[0].data)["messages"][1]["content"]
        self.assertIn("未映射词条", prompt)
        self.assertIn("近战击中时获得 1 怒火", prompt)
        self.assertIn("火焰伤害提高 (8—12)%", prompt)
        self.assertEqual(result["_pool_weights"]["红玉"]["1"], 2.2)
