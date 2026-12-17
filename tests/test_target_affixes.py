import unittest
import xml.etree.ElementTree as ET

import p2f_affixes as affixes
import p2f_build_importer as bi
import p2f_purchase_panel as panel
import p2f_tree_optimizer as opt


class PurchaseAffixes(unittest.TestCase):
    def test_pairs_ranges_and_signs(self):
        for line in (
            "+14% 闪电与混沌抗性",
            "闪电与混沌抗性 +14%",
            "+14% to Lightning and Chaos Resistances",
        ):
            self.assertEqual(affixes.flat(line), {"light": 14, "chaos": 14})
            self.assertEqual(
                panel.pe._cn_mods_to_pob_lines([line]),
                ["+14% to Lightning Resistance", "+14% to Chaos Resistance"],
            )
        self.assertEqual(affixes.flat("[符文]+(10—20) 全属性"), dict(str=15, dex=15, int=15))
        self.assertEqual(affixes.flat("火焰抗性 -20%"), dict(fire=-20))
        self.assertEqual(affixes.flat("+8 to Strength and Intelligence"), dict(str=8, int=8))

    def test_scope(self):
        mods = ["火焰抗性 +95%", "在场范围内的敌人的火焰抗性 -25%", "最大火焰抗性 +2%"]
        self.assertEqual(panel.sl._parse_mods_res_and_attrs(mods)["fire"], 95)
        lines = panel.translated(dict(mods=mods))
        self.assertIn("Enemies in your Presence have -25% to Fire Resistance", lines)
        self.assertIn("+2% to Maximum Fire Resistance", lines)
        self.assertNotIn("-25% to Fire Resistance", lines)
        self.assertFalse(affixes.flat("力量提高 12%"))
        self.assertEqual(panel.translated(dict(mods=["力量提高 12%"])), ["12% increased Strength"])
        for line in [
            "每 10 力量，攻击速度提高 3%",
            "召唤生物的攻击速度提高 20%",
            "满血时火焰抗性 +30%",
        ]:
            self.assertFalse(affixes.flat(line))
            self.assertFalse(panel.translated(dict(mods=[line])))

    def test_item_effects(self):
        lines = panel.translated(
            dict(
                mods=[
                    "+39% 的护甲同样作用于火焰伤害",
                    "生命上限提高 12%",
                    "+17 命中值",
                    "所有召唤生物技能等级 +2",
                    "物理攻击伤害的 2.5% 转化为生命偷取",
                    "[基底]+150 护甲",
                ],
                def_props={"armour": 600},
            )
        )
        self.assertEqual(
            lines,
            [
                "+39% of Armour also applies to Fire Damage",
                "12% increased maximum Life",
                "+17 to Accuracy Rating",
                "+2 to Level of all Minion Skills",
                "2.5% of Physical Attack Damage Leeched as Life",
                "+600 to Armour",
            ],
        )

    def test_saved_plan_refresh(self):
        keep = dict(mods=["火焰抗性 +95%"], defense_score=1)
        item = dict(mods=["+14% 闪电与混沌抗性"])
        b = dict(slot="手套", entry={}, key="手套", options={"": keep, "paid": item}, lock="paid")
        panel.refresh_legacy_ratings(dict(profile={}, bundles=[b]))
        self.assertEqual(item["delta"]["fire"], -95)
        self.assertEqual(item["delta"]["light"], 14)
        self.assertEqual(b["lock"], "paid")


class TargetReference(unittest.TestCase):
    def test_original_group_conditions_and_reservation(self):
        root = ET.fromstring("""<PathOfBuilding><Build level="95" mainSocketGroup="1">
        <PlayerStat stat="CombinedDPS" value="110793"/><PlayerStat stat="TotalEHP" value="25954"/>
        <PlayerStat stat="SpiritUnreserved" value="-95"/></Build>
        <Config activeConfigSet="2"><ConfigSet id="1"><Input name="bannerPlanted" boolean="true"/></ConfigSet>
        <ConfigSet id="2"><Input name="multiplierRage" number="30"/></ConfigSet></Config>
        <Skills><Skill set1="true"><Gem nameSpec="Eviscerate"/></Skill></Skills></PathOfBuilding>""")
        ref = bi.target_reference(root)
        self.assertEqual(ref["conditions"], {"multiplierRage": "30"})
        self.assertEqual(ref["SpiritUnreserved"], -95)
        self.assertEqual(ref["skill"], "Eviscerate")
        root.find("Skills/Skill").set("set1", "false")
        self.assertFalse(bi.target_reference(root))

    def test_no_cross_set_or_skill_comparison(self):
        plan = dict(number=2, name="Eviscerate")
        row = dict(main_skill="Eviscerate", stats=dict(P2FWeaponSet=1, CombinedDPS=123, TotalEHP=345))
        self.assertIsNone(opt.target_metrics(row, plan, 95))
        row["stats"]["P2FWeaponSet"] = 2
        self.assertEqual(opt.target_metrics(row, plan, 95)["dps"], 123)
        row["main_skill"] = "Pounce"
        self.assertIsNone(opt.target_metrics(row, plan, 95))
