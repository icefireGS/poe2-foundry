import json
import re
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


class WellTests(unittest.TestCase):
    entry = {"slot": "珠宝(孔24912)", "name": "Heart of the Well", "base_type": "Diamond",
             "mods": ["[渎灵]Recover 2% of maximum Life on Kill",
                      "[渎灵]Gain 13% of Damage as Extra Fire Damage",
                      "[渎灵]2% of Skill Mana Costs Converted to Life Costs",
                      "[渎灵]+2.3% to Thorns Critical Hit Chance"]}

    def test_missing_engine_never_inherits_diamond(self):
        other = dict(slot="珠宝(孔2)", base_type="Diamond")
        with patch.object(pools, "heart_rows", return_value=[]):
            data = pools.collect([self.entry, other])
        self.assertEqual(data["slots"][self.entry["slot"]], ["泉井之心"])
        self.assertEqual(data["pools"]["泉井之心"], [])
        self.assertEqual(data["slots"][other["slot"]], ["宝钻"])

    def test_special_pool_matches_installed_pob_and_all_trade_rolls(self):
        from p2f_paths import POB2_DIR
        import p2f_affixes
        path = POB2_DIR / "Data" / "QueryMods.lua"
        if not path.exists():
            self.skipTest("requires installed PoB2")
        query = path.read_text("utf8").split('["HeartOfTheWell"] = {')[1].split('\n\t},')[0]
        expected = set(re.findall(r'"(explicit.stat_\d+)"', query))
        data = pools.collect([self.entry])
        rows = data["pools"]["泉井之心"]
        self.assertEqual({r["id"] for r in rows}, expected)
        self.assertEqual(len(data["targets"][self.entry["slot"]]), 4)
        self.assertEqual(len(pools.prompt(data)["泉井之心"]), len(rows))
        for r in rows:
            for n in r["limits"]:
                text = r["template"].replace("#", f"{n:g}")
                record = p2f_affixes.item_records(dict(name="泉井之心", mods=[text]))[0]
                self.assertEqual((record.status, record.stat_id), ("exact", r["id"]), text)
                self.assertEqual(record.lines[0], re.sub(r"\([\d.]+-[\d.]+\)", f"{n:g}", r["english"]))
        profile = dict(stat_weights={})
        pools.assign(profile, data)
        self.assertEqual(pools.heart_priority(profile, self.entry), "explicit.stat_3015669065")
        self.assertEqual(pools.for_item(profile, self.entry)["item_stats"]["explicit.stat_2480498143"]["limits"], [2, 3])

    def test_legacy_order_migrates_only_heart(self):
        import p2f_purchase_panel as panel
        other = dict(slot="珠宝(孔2)", base_type="Diamond")
        entries = [self.entry, other]
        profile = dict(stat_weights={"inc_fire": 1})
        pools.assign(profile, pools.collect([dict(self.entry, name="旧宝钻"), other]))
        previous = profile["affix_pools"]["categories"]["宝钻"]
        state = dict(profile=profile, bundles=[dict(entry=e, slot=e["slot"], lock=None) for e in entries])
        panel.refresh_pool_queries(state)
        data = profile["affix_pools"]
        self.assertEqual(data["slots"][self.entry["slot"]], ["泉井之心"])
        self.assertIs(data["categories"]["宝钻"], previous)

    def test_deepseek_truncated_json_is_retried_safely_or_rejected(self):
        op = MagicMock()
        choice = dict(finish_reason="length", message=dict(content='{"stat_weights":{}}'))
        op.open.return_value.__enter__.return_value.read.return_value = json.dumps(dict(choices=[choice])).encode()
        with (patch.object(architect, "_get_llm_credentials", return_value=("https://api.deepseek.com", "fake", "deepseek-flash")),
              patch("urllib.request.build_opener", return_value=op)):
            r = architect._synthesize_via_llm("test", [], {}, {}, pool_data=dict(slots={}, pools={}))
        payload = json.loads(op.open.call_args.args[0].data)
        self.assertEqual(payload["thinking"], {"type": "disabled"})
        self.assertEqual(payload["max_tokens"], 8192)
        self.assertEqual(op.open.call_count, 2)
        self.assertIsNone(r)
