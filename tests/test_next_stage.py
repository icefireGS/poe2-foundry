import unittest

import p2f_joint_search as joint
import p2f_purchase_evidence as ev
import p2f_staged_purchase as staged
from p2f_weapon_market import pob_choice


class StageTests(unittest.TestCase):
    def test_unique_missing_band_and_remaining_budget(self):
        b = {
            "slot": "腰带",
            "lock": None,
            "entry": {"rarity": "unique", "base_type": "重革腰带"},
            "query": {"query": {"name": "猎首"}},
            "options": {"": {}, "x": {"price_ex": 50}},
        }
        state = {
            "div": 10,
            "budget": 20000,
            "paid": {"a": 5000},
            "prior": 0,
            "retired": [],
            "bundles": [b],
            "excluded": [],
        }
        rows = list(joint.upper_band(state))
        self.assertEqual(len(rows), 2)
        q = rows[0][1]["query"]
        self.assertEqual(q["type"], "重革腰带")
        self.assertEqual(q["filters"]["trade_filters"]["filters"]["price"]["max"], 150)
        self.assertNotIn("type", b["query"])
        self.assertFalse(list(joint.upper_band(dict(state, budget=14999))))
        b["lock"] = "x"
        self.assertFalse(list(joint.upper_band(state)))

    def test_floors_do_not_persist(self):
        s = {
            "extra": {"int": 21},
            "bundles": [{"slot": "胸甲", "options": {"": {}, "x": {"measured_spirit": 30}}}],
        }
        plan = {
            "stats": {"fire": 80, "int": 50},
            "ids": ["x"],
            "pob": {
                "after": {
                    "attributes": {"Int": 44, "ReqInt": 49},
                    "metrics": {"SpiritUnreserved": -4},
                    "resTotal": [72, 75, 89],
                }
            },
        }
        new = staged.correction(s, plan, 0)
        self.assertEqual(new["_verified_res"], {"fire": 83})
        self.assertEqual(new["extra"]["int"], 55)
        self.assertEqual(new["_spirit_balance"], -34)
        self.assertEqual(s["extra"], {"int": 21})
        self.assertNotIn("_verified_res", s)

    def test_compatible_repair_search(self):
        stats = {
            f"explicit.{key}": {"key": "resists", "side": "后缀", "text": text + "抗性", "roll": 40}
            for key, text in joint.LABELS.items()
        }
        stats["explicit.ms"] = {"key": "boots_ms", "side": "前缀", "text": "移速", "roll": 35}
        before = {"resTotal": [72, 75, 75], "metrics": {}}
        route = joint.repair_route(
            {"slot": "鞋子"},
            stats,
            {"own": {"fire": 14, "cold": 26, "light": 30, "chaos": 10}, "ms_val": 30},
            before,
        )
        m = route["minimums"]
        self.assertEqual(m["explicit.fire"], 17)
        self.assertEqual(m["explicit.ms"], 30)
        self.assertEqual(len(m), 4)

    def test_economy_preserves_worn_contributions(self):
        stats = {
            f"explicit.{key}": {"key": "resists", "side": "后缀", "text": text + "抗性", "roll": 40}
            for key, text in joint.LABELS.items()
        }
        stats["explicit.hp"] = {"key": "life", "side": "前缀", "text": "生命", "roll": 100}
        args = ({"slot": "腰带"}, stats, {"own": {"cold": 28, "light": 32}}, {"resTotal": [65, 75, 75]})
        full = joint.repair_route(*args)["minimums"]
        self.assertEqual(full.pop("explicit.hp"), 90)
        self.assertEqual(joint.repair_route(*args, economy=True)["minimums"], full)

    def test_prioritize_usable_singles(self):
        from unittest.mock import patch

        import p2f_purchase_panel as panel

        def offer(d, gaps):
            return {"price_ex": 1, "fit": {"trial": {"dps": d, "ehp": 0}, "swap_gaps": gaps}}

        opts = {"": {}, "bad": offer(50, {"cold": 10}), "good": offer(8, {})}
        state = {
            "bundles": [{"slot": "腰带", "lock": None, "options": opts}],
            "goal": "balanced",
            "budget": 100,
            "excluded": [],
            "paid": {},
            "prior": 0,
            "retired": [],
        }
        with patch.object(panel, "solve", return_value=None) as solve:
            panel.single_upgrades(state, [])
        self.assertEqual(solve.call_args_list[0].args[0]["bundles"][0]["lock"], "good")

    def test_marginal_gain_and_risk(self):
        base = {"main_skill": "skill", "dps_after": 100, "ehp_after": 100, "metrics": {"LifeCost": 25}}

        def plan(cost, dps, life):
            return {
                "total": cost,
                "pob": {"before": base, "after": dict(base, dps_after=dps, metrics={"LifeCost": life})},
            }

        cheap = plan(100, 115, 25)
        costly = plan(990, 115.1, 25)
        risky = plan(50, 135, 45)
        self.assertIs(pob_choice([costly, risky, cheap], "balanced", 1000), cheap)
        self.assertGreater(ev.net(15, 0, 100, {"budget": 1000}), ev.net(15.1, 0, 990, {"budget": 1000}))
