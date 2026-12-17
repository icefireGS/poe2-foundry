import unittest
import xml.etree.ElementTree as ET
from unittest.mock import patch

import p2f_procurement_expert as expert
import p2f_purchase_evidence as evidence
import p2f_purchase_panel as panel
import p2f_shopping_list as sl
import p2f_weapon_market as weapons


class PurchaseEvidenceTests(unittest.TestCase):
    def setUp(self):
        self.entry = dict(name="泉井之心", slot="珠宝(孔24912)", rarity="unique",
                          mods=["[渎灵]Recover 2% of maximum Life on Kill",
                                "[渎灵]Gain 13% of Damage as Extra Fire Damage"])
        self.stats = {"获得等同于#%伤害的额外火焰伤害": "explicit.fire",
                      "攻击获得等同于#%伤害的额外火焰伤害": "explicit.attack"}
        self.query = sl._build_trade2_query(self.entry, "mid", None, self.stats, {})[0]

    def test_query_and_old_order_refill(self):
        target = [{"type": "and", "filters": [{"id": "explicit.fire"}]}]
        self.assertEqual(self.query["query"]["stats"], target)
        old = {"query": {"name": "泉井之心"}}
        with patch.object(sl, "_load_cn_stats_map", return_value=self.stats):
            self.assertEqual(panel.refill_query({}, dict(query=old, entry=self.entry))["query"]["stats"], target)
        self.assertNotIn("stats", old["query"])

    def test_bounded_retry_preserves_name_and_custom_filters(self):
        empty = dict(listings=[], total=0, price_source="市集")
        with (patch.object(expert, "_fetch_market_page", side_effect=lambda *a: dict(empty)) as fetch,
              patch.object(sl, "_load_cn_stats_map", return_value=self.stats),
              patch.object(expert.time, "sleep")):
            expert._fetch_and_pareto_prune(self.query, self.entry, "", "", "", 334)
            self.assertEqual(fetch.call_count, 2)
            self.assertNotIn("stats", fetch.call_args.args[0]["query"])
            self.assertIn("泉井之心", fetch.call_args.args[0]["query"].values())
            self.query["query"]["stats"][0]["filters"][0]["value"] = {"min": 12}
            expert._fetch_and_pareto_prune(self.query, self.entry, "", "", "", 334)
            self.assertEqual(fetch.call_count, 3)

    def test_normalize_every_scenario_without_editing_source(self):
        xml = ('<Config><Input name="multiplierRage" number="30"/>'
               '<Input name="useFrenzyCharges" boolean="true"/>'
               '<Input name="conditionKilledRecently" boolean="true"/>'
               '<Input name="conditionBeenHitRecently" boolean="true"/>'
               '<Input name="conditionEnemyIgnited" boolean="true"/>'
               '<Input name="questAct" boolean="true"/></Config>')
        cases = [dict(xml=xml, id="new"), dict(id="base")]
        with patch("p2f_pob_calc.batch_what_if_pob_xml") as calc:
            evidence.batch(xml, cases)
            base, rows = calc.call_args.args
        self.assertEqual(base, rows[0]["xml"])
        self.assertEqual(cases[0]["xml"], xml)
        self.assertEqual([n.get("number") or n.get("boolean") for n in ET.fromstring(base)],
                         ["0", "false", "false", "false", "true", "true"])

    def test_legacy_roll_is_replaced_and_locks_ignored(self):
        old = dict(name="遗忘火焰", quality=20)
        bad = dict(name="泉井之心", price_ex=503.5, quality=70.8, mods=["被敌人击中时获得 1 点怒火"])
        good = dict(name="泉井之心", price_ex=334, quality=45, mods=["技能速度提高 8%"])
        b = dict(entry=self.entry, lock=None, options={"": old, "bad": bad, "good": good})
        state = dict(bundles=[b], paid={}, excluded=[], xml="x", tree_context=dict(seed=True),
                     goal="balanced", budget=16700)
        def row(d, e):
            return dict(main_skill="Eviscerate", dps_after=d, ehp_after=e)
        batch = dict(after=row(34010, 14121), alt0=row(36439, 14471), alt1=row(34234, 14053))
        with patch.object(panel, "translated", return_value=["mod"]), patch.object(panel, "simulate", return_value=batch):
            panel.rate_random_uniques(state)
        self.assertFalse(bad["random_verified"])
        self.assertLess(bad["quality"], old["quality"])
        self.assertTrue(good["random_verified"])
        self.assertGreater(good["quality"], old["quality"])
        b["lock"] = "good"
        with patch.object(panel, "simulate") as calc:
            panel.rate_random_uniques(state)
            calc.assert_not_called()

    def test_missing_pob_cannot_reuse_cached_roll(self):
        offer = dict(name="泉井之心", price_ex=503.5, quality=70.8, pre_pob_quality=90,
                     pob_net_dps_pct=42, mods=["被敌人击中时获得 1 点怒火"])
        b = dict(entry=self.entry, lock=None, options={"": dict(quality=20), "item": offer})
        panel.rate_random_uniques(dict(bundles=[b], paid={}, excluded=[]))
        self.assertEqual(offer["quality"], 0)
        self.assertEqual(offer["pob_net_dps_pct"], 0)
        self.assertNotIn("pre_pob_quality", offer)
        self.assertFalse(offer["random_verified"])

    def test_marginal_cost_and_skill_consistency(self):
        def plan(dps, price):
            row = dict(main_skill="Eviscerate", dps_after=34010, ehp_after=14121)
            return dict(total=price, pob=dict(before=row, after=dict(row, dps_after=dps)))
        keep, buy = plan(34010, 182), plan(34234, 5217)
        self.assertIs(weapons.pob_choice([buy, keep], "balanced", 16700), keep)
        self.assertIsNone(evidence.gain(buy["pob"]["before"], dict(buy["pob"]["after"], main_skill="Other")))
