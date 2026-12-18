import unittest

import procurement_high_budget as high
from procurement_tier_benchmark import band
from procurement_stage_audit import inspect


class HighBudgetTests(unittest.TestCase):
    def test_delisted_row_cannot_abort_a_page(self):
        self.assertIsNone(high.full.pe._score_live_listing(None,{},334,{}))

    def test_mana_only_is_diagnostic(self):
        v=dict(cost=30000,mechanisms=[],gain=[100,20],risks=["单次魔力消耗 40 → 66"])
        c=dict(candidates=[v],budget=100,goal="offense")
        self.assertEqual(high.mana_review(c,334)["仅耗蓝未过数量"],1)
        v["risks"].append("移速 1.20 → 1.15")
        self.assertEqual(high.mana_review(c,334),{})

    def test_role_and_separate_grid(self):
        scale=high.full.pe.budget_roll_scale
        for d,expected in [(0.5,.85),(8,1),(25,1),(50,1.09),(99,1.09),(100,1.18),(200,1.18)]:
            self.assertEqual(scale(d*334,334),expected)
        self.assertEqual(band(33400,334,high.ALL_CAPS),100)
        self.assertEqual(band(33401,334,high.ALL_CAPS),150)
        self.assertEqual(band(66800,334,high.ALL_CAPS),200)
        record={"cases":[dict(budget=d,goal=g,status="unresolved",reason="gap")
                         for d in high.HIGH for g in ("balanced","offense","defense")]}
        self.assertEqual(inspect(record,334,budgets=high.HIGH)["upgrades"],0)
        with self.assertRaises(ValueError):
            inspect(record,334)

    def test_exact_gear_identity_comes_from_export(self):
        from unittest.mock import patch
        from pathlib import Path
        data={"equipped_items":[dict(slot="腰带",name="猎首 (重革腰带)",rarity="Unique"),
                                dict(slot="头盔",name="Rare",rarity="Rare")]}
        with patch.object(high,"read",return_value=data):
            self.assertEqual([i["name"] for i in high.uniques(Path("verified"),"a")],["猎首"])

    def test_unknown_requirements_not_wearable(self):
        req=dict(req_level=55,req_str=10,req_int=12,req_dex=25,from_live_listing=True)
        stats=dict(Str=10,Int=12,Dex=25)
        self.assertTrue(high.compatible(dict(live_reqs=req),stats,55))
        self.assertFalse(high.compatible(dict(live_reqs=req),stats,54))
        self.assertFalse(high.compatible(dict(live_reqs=req),dict(stats,Dex=24),55))
        self.assertFalse(high.compatible(dict(live_reqs=dict(req,req_level=0)),stats,55))

    def test_dont_force_spending_or_mix_goals(self):
        good=dict(budget=25,goal="offense",status="upgrade",spent=400,gain=[40,20],
                  ranked={"token":"cheap"})
        expensive=dict(good,budget=200,spent=66000,gain=[41,20],ranked={"token":"high"})
        self.assertTrue(high.compare_controls(expensive,[good],334)["from_control"])
        self.assertIs(high.compare_controls(expensive,[dict(good,goal="balanced")],334),expensive)
        best=dict(expensive,gain=[80,30])
        self.assertIs(high.compare_controls(best,[good],334),best)
