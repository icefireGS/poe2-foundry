import unittest
from unittest.mock import patch

import p2f_affix_rules as rules
import p2f_affix_pools as pools
import p2f_procurement_expert as expert
import p2f_stat_priorities as priorities
import p2f_purchase_panel as panel


def group(*ids, need=None):
    filters = [dict(id=k) for k in ids]
    if need is None:
        return dict(type="and", filters=filters)
    return dict(type="count", filters=filters, value=dict(min=need))


def payload(*groups):
    return {"query": {"stats": list(groups)}}


class AffixRules(unittest.TestCase):
    def setUp(self):
        self.entry = dict(slot="珠宝(孔1)", rarity="rare", base_type="Ruby")
        self.stats = {f"{letter}{i}": dict(side=side, families=[letter+str(i)], weight=i/2,
                                           key="", text="", roll=1)
                      for letter, side in (("p", "前缀"), ("s", "后缀")) for i in range(1, 5)}
        self.profile = dict(item_stats=self.stats, stat_weights={"life": 1})

    def project(self, *groups, entry=None):
        return rules.legal(payload(*groups), entry or self.entry, self.profile)["query"]["stats"]

    def test_weighted_jewel_and_gear_caps(self):
        g = group("p1", "p2", "p3", "p4", "s1", "s2", "s3")
        self.assertEqual(self.project(g), [group("p3", "p4", "s2", "s3")])
        self.assertEqual(self.project(g, entry=dict(slot="手套")), [group("p2","p3","p4","s1","s2","s3")])
        self.assertEqual(self.project(g, entry=dict(slot="戒指", max_affixes=4)), [group("p3","p4","s2","s3")])
        self.assertEqual(self.project(g, entry=dict(slot="手套", rarity="magic")), [group("p4","s3")])
        self.assertEqual(self.project(g, entry=dict(base_type="Ruby")), [group("p3","p4","s2","s3")])
        self.assertEqual(self.project(group("p1", need=3)), [group("p1", need=1)])
        self.assertEqual(len(g["filters"]), 7)

    def test_family_and_either_side(self):
        self.stats["p2"]["families"] = ["p1"]
        self.assertEqual(self.project(group("p1", "p2")), [group("p2")])
        self.stats["p1"]["origins"] = [dict(side="前缀", families=["p1"]), dict(side="后缀")]
        self.assertTrue(rules.fits(["p1", "p2", "p3", "s1"], self.stats, (2,2,4)))
        self.stats["p1"]["origins"] = [dict(side="前缀", category="红玉")]
        self.stats["s1"]["origins"] = [dict(side="后缀", category="蓝玉")]
        self.assertFalse(rules.fits(["p1", "s1"], self.stats, (2,2,4)))

    def test_mixed_count_and_required_preserve_alternatives(self):
        choices = group("p1", "p2", "p3", "p4", need=2)
        self.assertEqual(self.project(choices), [choices])
        self.assertEqual(self.project(group("p4"), group("p1","p2","p3",need=3)),
                         [group("p4"), group("p1","p2","p3",need=1)])
        self.assertEqual(self.project(group("p1","p2","implicit.stat_123","s1","s2")),
                         [group("p1","p2","implicit.stat_123","s1","s2")])

    def test_direct_and_final_market_guard(self):
        q = priorities.direct(payload(), self.entry["slot"], self.profile, {}, (), {})
        self.assertEqual({f["id"] for f in q["query"]["stats"][0]["filters"]}, {"p3","p4","s3","s4"})
        with patch.object(expert, "_fetch_market_page", return_value=dict(total=0,listings=[],price_source="市集")) as fetch:
            expert._fetch_and_pareto_prune(payload(group("p1","p2","p3","p4")), self.entry,
                                           "", "", "", 300, offense_profile=self.profile,
                                           retry_budget={"remaining": 0})
        self.assertEqual(fetch.call_args.args[0]["query"]["stats"], [group("p3","p4")])

    def test_expert_weights_by_side_and_class(self):
        rows = [dict(id=k,source="基础",**r) for k,r in self.stats.items()]
        data = dict(slots={"珠宝(孔1)":["红玉"]}, pools={"红玉": rows}, digest="x")
        profile = dict(stat_weights=dict(life=1))
        pools.assign(profile, data, {"红玉":{"前缀":{"1":1.8},"后缀":{"5":2.2}}})
        local = pools.for_item(profile,self.entry)
        self.assertEqual(local["item_stats"]["p2"]["weight"],1.8)
        self.assertEqual(local["item_stats"]["s2"]["weight"],2.2)

    def test_named_unique_and_ordinary_diamond_never_mix(self):
        entry = dict(slot="珠宝(孔1)",name="Pale Sovereign's Demand",base_type="Diamond",rarity="unique",
                     mods=["Grants Lesser Wasting Affinity","Grants Moderate Infernal Affinity",
                           "Grants Greater Molten Affinity"])
        d = pools.collect([entry,dict(slot="珠宝(孔2)", base_type="Diamond")])
        self.assertEqual(d["slots"][entry["slot"]],["苍白王谕"])
        self.assertEqual(d["slots"]["珠宝(孔2)"],["宝钻"])
        self.assertEqual(len(d["targets"][entry["slot"]]),3)
        profile = dict(stat_weights={})
        pools.assign(profile,d,{"苍白王谕":{"前缀":{"0":2.1}}})
        local = pools.for_item(profile,entry)
        self.assertEqual({r["side"] for r in local["item_stats"].values()}, {"低阶亲和","中阶亲和","高阶亲和"})
        self.assertEqual(pools.unique_priority(profile,entry),d["pools"]["苍白王谕"][0]["id"])

    def test_penetration_to_pob_not_resistance(self):
        item = dict(mods=["伤害穿透 7% 火焰抗性"], jewel=True)
        self.assertEqual(panel.translated(item), ["Damage Penetrates 7% Fire Resistance"])
        self.assertEqual(panel.sl._parse_mods_res_and_attrs(item["mods"])["fire"],0)
