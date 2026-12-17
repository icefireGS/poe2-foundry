import unittest
from types import SimpleNamespace
from unittest.mock import patch

import p2f_procurement_expert as pe
import p2f_stat_priorities as st
import p2f_swap_roles as roles


class PriorityTests(unittest.TestCase):
    def test_same_skill_comparison_and_overrides(self):
        control = dict(main_skill="Attack", dps_after=100, ehp_after=100)
        rows = dict(control=control, attack_speed=dict(control, dps_after=110),
                    inc_phys=control, inc_cold=dict(control, main_skill="Other", dps_after=900),
                    life=dict(control, ehp_after=108), accuracy=control)
        with patch("p2f_pob_calc.batch_what_if_pob_xml", return_value=dict(ok=True, batch=rows)):
            evidence = st.measure("<Build/>")
        profile = dict(stat_weights=dict(attack_speed=0, inc_phys=2, inc_cold=0, life=1, accuracy=1, spirit=1))
        st.calibrate(profile, evidence)
        weights = profile["stat_weights"]
        self.assertGreater(weights["attack_speed"], 1)
        self.assertGreater(weights["life"], 1)
        self.assertEqual(weights["inc_phys"], 0)
        self.assertEqual(weights["accuracy"], 0.1)
        self.assertEqual(weights["spirit"], 1)
        self.assertNotIn("inc_cold", evidence["gains"])
        manual = dict(user_customized=True, stat_weights={"attack_speed": 0})
        st.calibrate(manual, evidence)
        self.assertEqual(manual["stat_weights"]["attack_speed"], 0)

    def test_new_affix_from_legal_slot_and_relax(self):
        mods = [dict(category_group="手套", text=text, source="基础")
                for text in ("攻击速度提高 (10—15)%", "所有近战技能等级 +2", "+(50—100) 生命上限",
                             "攻击附加 (3—5) - (6—9) 基础火焰伤害", "护甲提高 (50—80)%")]
        pool = st.providers(SimpleNamespace(mods=mods))
        profile = dict(goal_scoring_version=3, stat_weights=dict(attack_speed=2, life=1.5, armour=1,
                       plus_melee_lv=1.8, flat_fire=1.3, crit_chance=0))
        payload = {"query": {"stats": [{"type": "and", "filters": [{"id": "crit"}]}]}}
        result = st.direct(payload, "手套", profile, pool, pe._FILTER_STATS, {"crit": "暴击率提高 #%"})
        group = result["query"]["stats"][0]
        self.assertEqual(group["type"], "count")
        self.assertEqual(group["value"]["min"], 2)
        ids = [f["id"] for f in group["filters"]]
        self.assertEqual(ids[0], "explicit.stat_681332047")
        self.assertIn("explicit.stat_1062208444", ids)
        self.assertNotIn("crit", ids)
        self.assertEqual(pe._relax_rare_payload_once(result, profile)["query"]["stats"][0]["value"]["min"], 1)
        self.assertEqual(payload["query"]["stats"][0]["type"], "and")

    def test_capped_resistance_only_changes_utility(self):
        totals = dict(fire=60, cold=30, light=20, chaos=10)
        self.assertEqual(st.useful_res(totals, {"res_caps": {"fire": 0, "cold": 10}}),
                         dict(fire=0, cold=10, light=20, chaos=10))
        self.assertEqual(totals["fire"], 60)

    def test_locked_conversion_drops_only_incompatible_effects(self):
        role = dict(prefer=["物理魔力偷取", "击中回血", "攻速"], must=[])
        state = dict(bundles=[dict(slot="项链", lock="", options={"": dict(mods=["火之化身"])})])
        self.assertEqual(roles.effective(role, state)["prefer"], ["击中回血", "攻速"])
        with self.assertRaises(ValueError):
            roles.effective(dict(role, must=["物理生命偷取"]), state)
        state["bundles"][0]["lock"] = None
        self.assertEqual(roles.effective(role, state), role)
