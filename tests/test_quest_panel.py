import unittest
import xml.etree.ElementTree as ET
from unittest.mock import patch
import p2f_quest_panel as q


class QuestPanel(unittest.TestCase):
    def test_verified_only(self):
        char = dict(
            panelStats={"精魂": 100, "生命": 1589, "魔力": 460},
            attrs=dict(str=152, dex=130, int=47),
            res=dict(fire=75, cold=75, light=75, chaos=43),
        )
        base = dict(
            P2FWeaponSet=1,
            Spirit=1,
            Life=1499,
            Mana=438,
            Str=152,
            Dex=130,
            Int=47,
            FireResist=75,
            ColdResist=61,
            LightningResist=61,
            ChaosResist=43,
        )
        pure = dict(base, Spirit=100)
        full = dict(pure, Life=1589, Mana=460, ColdResist=75, LightningResist=75, FireResistTotal=158)
        rows = {"base": base, "100": pure, "full100": full}
        flags = {k: f for k, f, x in q.candidates("<PathOfBuilding/>", 70)}
        self.assertEqual(q.select(rows, flags, {}, char)[1], full)
        self.assertEqual(q.select(rows, flags, {"manualRes": {"fire": 170}}, char)[1], pure)
        full["Life"] = 1000
        self.assertEqual(q.select(rows, flags, {}, char)[1], pure)
        char["panelStats"]["精魂"] = 130
        self.assertEqual(q.select(rows, flags, {}, char), ({}, base))

    def test_active_config_only(self):
        xml = '<PathOfBuilding><Config activeConfigSet="2"><ConfigSet id="1"/><ConfigSet id="2"/></Config></PathOfBuilding>'
        root = ET.fromstring(xml)
        for _ in range(2):
            q.apply(root, {k: True for k in q.SPIRIT})
        self.assertEqual([len(c) for c in root.findall(".//ConfigSet")], [0, 3])

    def test_live_link_does_not_inherit_quality(self):
        xml = '<PathOfBuilding><Skills><Skill><Gem nameSpec="War Banner" quality="20"/><Gem skillId="ProlongedDurationSupportPlayer"/></Skill></Skills></PathOfBuilding>'
        groups = [dict(main="战旗", level="13", cost="保留:30 精魂", supports=[])]
        with (
            patch("p2f_pob_calc._load_skill_cn_to_en", return_value={"战旗": "War Banner"}),
            patch("p2f_pob_calc.get_pob2_gem_and_skill_index", return_value={"gems": {}}),
        ):
            for quality in [None, 12]:
                groups[0]["quality"] = quality
                gems = ET.fromstring(q.with_live_links(xml, groups)).findall(".//Gem")
                self.assertEqual(len(gems), 1)
                self.assertEqual(gems[0].get("quality"), str(quality or 0))
            groups[0]["supports"] = ["未知辅助"]
            self.assertIsNone(q.with_live_links(xml, groups))
