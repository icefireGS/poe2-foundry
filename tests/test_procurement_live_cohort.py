import unittest
from unittest.mock import patch
import p2f_pob_calc as pob
import p2f_purchase_solver as solver
import p2f_purchase_evidence as evidence
import p2f_weapon_market as weapons
import procurement_live_cohort as live


class LiveProcurement(unittest.TestCase):
    def test_feedback_grid_cannot_pass_as_full_run(self):
        import procurement_stage_audit as audit
        cases = [dict(budget=d, goal=g, status="unresolved", reason="gap")
                 for d,g in audit.GRID if d <= 1]
        report = dict(cases=cases)
        self.assertEqual(audit.inspect(report, 334, low_only=True)["upgrades"], 0)
        with self.assertRaises(ValueError):
            audit.inspect(report, 334)
        cases[-1] = cases[0]
        with self.assertRaises(ValueError):
            audit.inspect(report, 334, low_only=True)

    def test_spend_not_cap(self):
        a = dict(main_skill="A", dps_after=200, ehp_after=400)
        b = dict(a, dps_after=220, ehp_after=460)
        r = evidence.efficiency(a, b, 10)
        self.assertEqual((r["dps_per_e"], r["ehp_per_e"]), (2, 6))
        self.assertAlmostEqual(r["dps_pct_per_e"], 1)
        for cost in (0, -1, None, float("nan")):
            self.assertIsNone(evidence.efficiency(a, b, cost))
        for mismatch in (dict(main_skill="B"), dict(unverified_skill=True)):
            self.assertIsNone(evidence.efficiency(a, dict(b, **mismatch), 10))
        self.assertIsNone(live.ratio({}, {"status":"unresolved","spent":1}))

    def test_no_offense_regression(self):
        a = dict(main_skill="A", dps_after=100, ehp_after=100)
        def option(d, e):
            return dict(total=10, pob=dict(before=a, after=dict(a, dps_after=d, ehp_after=e)))
        preserved = option(100, 146)
        self.assertIs(weapons.pob_choice([option(98.5,159), preserved], "offense", 1670), preserved)

    def test_budget_uses_measured_legal_pool(self):
        stats = {"explicit."+k:dict(key=k, roll=20) for k in ("attack_speed","cast_speed","life")}
        gains = dict(cast_speed=dict(dps=1),attack_speed=dict(dps=0))
        raw = {"query":{}}
        def route():
            return live.planner.budget_route(raw, "手套", stats, {}, 0, 25, gains)
        q = route()["query"]
        self.assertEqual(q["filters"]["trade_filters"]["filters"]["price"]["max"], 25)
        self.assertEqual([f["id"] for f in q["stats"][0]["filters"]], ["explicit.cast_speed","explicit.life"])
        self.assertEqual(raw, {"query":{}})
        raw["query"]["filters"] = dict(trade_filters=dict(filters=dict(price=dict(min=30))))
        self.assertIsNone(route())
        gains.clear()
        self.assertIsNone(route())

    def test_bounds_keep_locks_and_rune_capacity(self):
        b = dict(lock=None, options={"":dict(holes=0,delta={}), "a":dict(holes=1,delta={})})
        s = dict(base=dict(str=20,dex=20,int=20,fire=61,cold=75,light=75), bundles=[b], extra={}, flex=0)
        self.assertFalse(solver.impossible(s, False))
        b["lock"] = ""
        self.assertTrue(solver.impossible(s, False))
        self.assertFalse(solver.impossible(s, True))
        self.assertFalse(solver.impossible(dict(s, _augments=True), False))

    def test_optional_timeout_preserves_other_controls(self):
        import p2f_staged_purchase as stages
        s = {}
        valid = dict(deferred=[], removed_rune_lines=[], changes=[], extra=[])
        with patch.object(stages, "solve", side_effect=[ValueError("求解超时"), valid]):
            self.assertEqual(list(stages.candidates(s, 0)), [valid])
            self.assertIn("未判定无解", s["notice"])

    def test_parallel_order_and_failure(self):
        class Fake:
            def request(self, path, manifest, pin, timeout):
                return dict(ok=True, batch=dict(manifest))
        with patch.object(pob, "_Worker", Fake), patch.object(pob, "_can_split", return_value=True):
            s = pob._Search()
            items = [(str(i), i) for i in range(31)]
            self.assertEqual(list(s.request(None, items, None, 1)["batch"].items()), items)
            s.second.request = lambda *args: dict(ok=True,batch={})
            self.assertFalse(s.request(None, items, None, 1)["ok"])
