import unittest
from unittest.mock import patch

import p2f_worn_pob as worn
import p2f_bd as bd
import p2f_compare as compare


class WornTests(unittest.TestCase):
    def test_independent_dps_and_ehp(self):
        def source(name, score):
            return dict(
                overview={"name": name},
                stats={"生命": "1200"},
                skill_groups=[dict(main="剔骨", group=2)],
                score=score,
            )

        def xml(d, preferred):
            return d["score"], [("剔骨", "Eviscerate", 2, 1)], 1, []

        def run(score, *args):
            return (
                dict(
                    main_skill="Eviscerate", stats=dict(CombinedDPS=score, TotalEHP=score * 10, Life=1100)
                ),
                [],
                False,
            )

        with (
            patch.object(worn, "build", side_effect=xml),
            patch.object(worn, "measure", side_effect=run),
            patch.object(worn.pc, "get_local_pob2_version", return_value="test"),
        ):
            a = bd.character_sheet(source("mine", 100), "mine")
            b = bd.character_sheet(source("other", 125), "share", "剔骨")
        result = compare.report(a, b)
        metrics = {r["name"]: r for r in result["metrics"]}
        self.assertEqual(metrics["综合 DPS"]["percent"], 25)
        self.assertEqual(metrics["EHP"]["delta"], 250)
        self.assertEqual(a["stats"]["生命"], "1200")
        b["simulation"]["skill"] = "other"
        self.assertIsNone(compare.report(a, b)["metrics"][0]["delta"])

    def test_capped_skill_weapon_quality_and_spectra(self):
        if not (worn.pc.POB2_DIR / "TreeData/1_0/tree.lua").exists():
            self.skipTest("requires local PoB data")
        source = dict(
            overview={"class": "万兵之主 (Master at Arms)", "level": 94},
            passive_tree=dict(node_ids=["364"]),
            skill_groups=[dict(main="剔骨", level="20(最高等级)", group=5)],
            equipped_items=[
                dict(slot="主手武器", name="遗忘 剖刀 (暮光长剑)", props=["品质: +20%"], mods=[])
            ],
            worn_jewels=[dict(name="聚光之石", mods=["每块聚光之石使生命上限提高 2%"])] * 3,
        )
        xml, groups, index, _ = worn.build(source, "剔骨")
        self.assertEqual(groups[index - 1][:2], ("剔骨", "Eviscerate"))
        self.assertIn('level="20"', xml)
        self.assertIn("Quality: 20", xml)
        self.assertEqual(xml.count("6% increased Maximum Life"), 3)

    def test_jewel_records(self):
        raw = dict(
            jewels={
                "jewel_data": [
                    dict(
                        socket_id="PassiveJewel_15",
                        jewel=dict(name="蓝玉", mod_descriptions=[dict(values=["[Armour|护甲]提高 13%"])]),
                    )
                ]
            },
            equipment=[
                dict(
                    inventoryId="Weapon",
                    name="欧罗的贡品",
                    socketedItems=[
                        dict(baseType="蓝玉", socket=0, explicitMods=["生命"]),
                        dict(baseType="地狱阔步", frameType=4),
                    ],
                )
            ],
        )
        rows = worn.jewels(dict(raw=raw))
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[0]["mods"], ["护甲提高 13%"])
        self.assertEqual(rows[1]["mods"], ["生命"])

    def test_purchase_mapping_uses_node_ids_and_real_weapon_socket(self):
        data = dict(jewels=[dict(node_id=2491, name="原珠宝", mods=[]), "未定位：词缀"],
                    raw={"equipment": [dict(inventoryId="Weapon", name="欧罗的贡品",
                          socketedItems=[dict(baseType="蓝玉", socket=0)])]})
        found, unknown = worn.purchase_jewels(data)
        self.assertEqual(found["珠宝(孔2491)"]["name"], "原珠宝")
        self.assertEqual(found["珠宝(武器宝石孔)"]["name"], "蓝玉")
        self.assertEqual(unknown, ["未定位：词缀"])

    def test_punch_fallback_not_displayed(self):
        sheet = dict(notes=[], stats={})
        with (
            patch.object(worn, "build", return_value=("xml", [("剔骨", "Eviscerate", 2, 1)], 1, [])),
            patch.object(
                worn,
                "measure",
                return_value=({"main_skill": "Punch", "stats": {"CombinedDPS": 12}}, [], False),
            ),
        ):
            worn.enrich(sheet, dict(stats={}))
        self.assertNotIn("CombinedDPS", sheet["stats"])
        self.assertTrue(sheet["notes"])
