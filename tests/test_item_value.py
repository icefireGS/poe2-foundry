import unittest
from unittest.mock import patch

import p2f_affix_pools as pools
import p2f_item_value as value
import p2f_purchase_attributes as attrs
import p2f_purchase_panel as panel
from tests import test_purchase_panel as fixtures


class ComparisonTests(unittest.TestCase):
    def test_coverage_does_not_displace_defensive_shortlist(self):
        self.assertTrue(value.prioritize_coverage("offense"))
        self.assertTrue(value.prioritize_coverage("balanced"))
        self.assertFalse(value.prioritize_coverage("defense"))
        self.assertFalse(value.prioritize_coverage("cost"))

    def test_coverage_probes_preserve_leech_and_exclude_unaffordable_listings(self):
        keep = {"mods": ["Leech 6% of Physical Attack Damage as Mana"]}
        options = {"": keep}
        for key, price, chaos, quality in [
            ("expensive", 51, 0, 99),
            ("paid", 10, 0, 99),
            ("gap", 20, -20, 100),
            ("missing", 10, 0, 100),
            ("good", 45, 0, 90),
            ("cheap", 20, -1, 84),
        ]:
            options[key] = {
                "mods": [] if key == "missing" else keep["mods"],
                "price_ex": price,
                "quality": quality,
                "delta": {"chaos": chaos},
            }
        b = {"slot": "右戒", "lock": None, "options": options}
        s = {
            "base": {"chaos": 57},
            "bundles": [b],
            "paid": {"paid": 500},
            "budget": 1000,
            "prior": 0,
            "excluded": [],
            "retired": [],
        }
        self.assertEqual(value.coverage_probes(s, b, list(options.items())), ["good", "cheap"])

    def test_reservation_notice_uses_the_final_gear_and_runes(self):
        import p2f_tree_optimizer as tree
        from unittest.mock import patch

        state = {
            "tree_context": {"seed": {"node_ids": [42], "attr_choices": {}}},
            "notice": "",
            "bundles": [],
        }
        plan = {"ids": ["replacement"], "runes": [{"name": "cold"}]}
        with (
            patch.object(tree, "locked_xml", return_value="xml") as native,
            patch.object(tree, "variant", return_value="variant"),
            patch.object(
                panel.joint,
                "spirit_review",
                return_value=[{"skill": "test", "remaining": 5, "released": 60}],
            ),
        ):
            panel.reservation_notice(state, plan)
        self.assertIs(native.call_args.args[0]["current"], plan)
        self.assertIn("剩余 5", state["notice"])
        self.assertIn("未自动停用",state["notice"])
        self.assertNotIn("current",state)

    def test_standard_weapon_preserves_flat_and_local_multiplier(self):
        o = dict(weapon=dict(aps=2, pdps=396, edps=30), props=["品质: +20%"],
                 mods=["物理伤害提高 100%", "物理伤害提高 20%", "附加 10 - 20 火焰伤害"],
                 rune_mods=["物理伤害提高 20%", "附加 10 - 20 火焰伤害"])
        ref = value.standard("主手武器", o)
        self.assertEqual((ref["pdps"], ref["dps"]), (300, 300))
        self.assertEqual(o["weapon"]["pdps"], 396)

    def test_defence_and_ring_keep_actual_rolls(self):
        gloves = dict(props=["护甲: 660", "品质: +20%"], mods=["护甲提高 100%", "[符文]护甲提高 20%"])
        self.assertEqual(value.standard("手套", gloves)["armour"], 500)
        ring = dict(props=["品质（生命词缀）: +20%"], mods=["+120 生命上限", "+31 力量"])
        ring["fit"] = dict(reference=value.standard("左戒", ring))
        copy = value.comparison_copy("左戒", ring)
        self.assertEqual(copy["mods"], ["+100 生命上限", "+31 力量"])
        self.assertEqual(ring["mods"][0], "+120 生命上限")
        self.assertTrue(value.standard("左戒", dict(ring, props=["品质: +20%"]))["uncertain"])

    def test_hybrid_counts_once_and_no_potential_for_corrupted(self):
        p = dict(name="复合", tier="P3", level=40)
        s = dict(name="后缀", tier="S4", level=30)
        item = dict(rarity="Rare", explicitMods=[dict(mods=[p]),dict(mods=[p]),dict(mods=[s])])
        self.assertEqual(value.capacity(item, dict(slot="手套")), dict(prefix=2,suffix=2))
        self.assertEqual(value.capacity(item, dict(slot="珠宝1")), dict(prefix=1,suffix=1))
        self.assertIsNone(value.capacity(dict(item, corrupted=True), {}))
        self.assertIsNone(value.capacity(dict(item, explicitMods=["无来源"]), {}))

    def test_inherited_and_explicit_zero(self):
        profile = dict(stat_weights=dict(life=1))
        row = dict(id="regen", text="生命每秒再生 (10—15)", key="", side="前缀", roll=12.5)
        data = dict(slots={"左戒":["戒指"]}, pools={"戒指":[row]}, digest="test")
        pools.assign(profile, data)
        self.assertGreater(profile["affix_pools"]["categories"]["戒指"]["stats"]["regen"]["weight"], 0)
        pools.assign(profile, data, {"戒指":{"前缀":{"0":0}}})
        self.assertEqual(profile["affix_pools"]["categories"]["戒指"]["stats"]["regen"]["weight"], 0)

    def test_goal_specific_glove_tradeoff(self):
        glove = dict(fit=dict(baseline=50, trial=dict(dps=10,ehp=-5)))
        self.assertGreater(value.score(glove,50,"offense"),50)
        self.assertLess(value.score(glove,50,"defense"),50)

    def test_budget_solver_conserves_points_and_prices_losses(self):
        case = fixtures.PanelTests()
        case.setUp()
        self.addCleanup(case.doCleanups)
        state = case.start(fixtures.bundle("左戒"))
        state["attr_pool"] = dict(skills=dict(str=45, dex=45, int=55),
            nodes=dict(str=["1"], dex=["2"], int=[]), moves={
                "strint":dict(diff=dict(str=-5,dex=0,int=5),dps=0,ehp=-.3),
                "dexint":dict(diff=dict(str=0,dex=-5,int=5),dps=-2,ehp=0)})
        plan = panel.solve(state)
        self.assertEqual(plan["transfers"], {"1":"int"})
        self.assertEqual(sum(plan["stats"][k] for k in attrs.ATTR), 150)
        self.assertEqual(attrs.layout(dict(attr_choices={"1":"str","2":"dex"}),plan), {"1":"int","2":"dex"})
        state["attr_pool"]["skills"]["int"] = 65
        self.assertIsNone(panel.solve(state))
        self.assertTrue(attrs.check(state,dict(plan,pob={})))

    def test_weapon_set_points_excluded_from_shared_budget(self):
        seed = dict(node_ids=["1","2"],attr_choices={"1":"dex","2":"str"})
        state = dict(xml="x", tree_context=dict(seed=seed,weapon_sets={"set2":["1"]}), bundles=[],base={})
        base = dict(main_skill="Hit", dps_after=100, ehp_after=100,
                    stats=dict(Str=20,Int=10,Dex=20,ReqStr=10,ReqDex=10,ReqInt=10))
        changed = dict(base, stats=dict(Str=15,Int=15,Dex=20))
        xml = '<PathOfBuilding><Items/><Tree><Spec nodes="1,2"/></Tree></PathOfBuilding>'
        with patch("p2f_tree_optimizer.locked_xml",return_value=xml), patch.object(
            attrs.evidence,"batch",return_value=dict(ok=True,batch=dict(base=base,skills=base,strint=changed,
                strdex=dict(base,stats=dict(Str=15,Int=10,Dex=26))))):
            attrs.prepare(state)
        self.assertNotIn("strdex", state["attr_pool"]["moves"])
        self.assertEqual(state["attr_pool"]["nodes"]["dex"], [])
        self.assertEqual(state["attr_pool"]["nodes"]["str"], ["2"])
