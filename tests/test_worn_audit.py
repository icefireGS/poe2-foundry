import unittest

import p2f_worn_audit as audit
from p2f_purchase_solver import RUNE, rune_choices, solve
from p2f_search_planner import ring_damage_route
from tests.test_augments import item, order


class WornTests(unittest.TestCase):
    def test_source_preserved(self):
        group = dict(main="大漠之沙", group=2, unreported_slots=[3], user_confirmed_slots=[3])
        frame = dict(skill_groups=[group], raw={"skills":[{}]})
        self.assertEqual(audit.links(frame)[0]["missing"], [])
        self.assertEqual(group["unreported_slots"], [3])

    def test_effect_requires_same_skill_and_rage(self):
        row = dict(main_skill="A", stats=dict(P2FWeaponSet=1, CombinedDPS=110))
        rows = dict(base=row, rage_base=row, rage_1=row)
        rows["1"] = dict(row, stats=dict(P2FWeaponSet=1, CombinedDPS=100))
        result = audit.summarize(rows, {"1":"N"})["point_tests"]
        self.assertEqual(len(result), 1)
        self.assertEqual(result[0]["CombinedDPS"]["gain_pct"], 10)
        rows["1"]["main_skill"] = "B"
        self.assertFalse(audit.summarize(rows, {"1":"N"})["point_tests"])

    def test_multi_rune_chest(self):
        raw = dict(socketed_items=["冰川符文", "高级风暴符文"], sockets=2,
                   mods=["[符文]冰霜抗性 +14%", "[符文]闪电抗性 +18%"])
        choices = rune_choices("胸甲", raw, {})
        self.assertEqual([x["amount"] for x in choices], [14,18])
        self.assertFalse(rune_choices("胸甲", dict(raw, mirrored=True), {}))
        self.assertFalse(rune_choices("胸甲", dict(raw, mods=raw["mods"][:1]), {}))
        o = item(holes=0, replaceable=choices[0], rune_choices=choices)
        gems = [dict(name=name, cost=10, score=0, stats={stat:22}, effect=name,
                     pob_line=name, limit="", kind="Rune")
                for name,stat in [("完美冰川符文","cold"), ("完美风暴符文","light")]]
        s = order("胸甲", {"":o}, gems, budget=20)
        s["base"].update(cold=67, light=71)
        s["rates"] = {code:1 for _,code,*_ in RUNE}
        for mode in ("enhanced", "basic"):
            if mode == "basic":
                s.pop("_augments")
            plan = solve(s)
            self.assertEqual(len(plan["removed_rune_lines"]), 2)
            self.assertEqual(plan["total"], 20)
            self.assertFalse(plan["res_gaps"])

    def test_search_reserves_upgrade(self):
        stats = {"explicit.f":dict(key="flat_fire", weight=1, roll=40)}
        worn = {"左戒":{"own":{"light":12}}, "鞋子":dict(sockets=1,
                socketed_items=["次级风暴符文"], mods=["[符文]闪电抗性 +10%"])}
        args = ({"slot":"左戒"}, stats, worn, {"light":75}, {}, {"perf_light_rune":10})
        self.assertIsNone(ring_damage_route(*args, 9))
        route = ring_damage_route(*args, 30)
        self.assertEqual(route["reserve"], 10)
        self.assertEqual(route["minimums"], {"explicit.f":32})
