import unittest
import json
import p2f_wegame_importer as wg
from unittest.mock import patch

import p2f_worn_pob as worn
import p2f_bd as bd
import p2f_compare as compare


class WornTests(unittest.TestCase):
    def test_snapshot_item_metadata(self):
        import p2f_character_snapshot as cs
        raw = [{"corrupted": "false", "quality": 0}, {"corrupted": True, "enchantMods": ["配置 [Node|上古神盾]"],
                "properties": [{"name": "[Quality|品质]", "values": [["+20%", 1]]}]}]
        items = [{"raw_index": 2, "props": []}, {"raw_index": 1}, {"props": [], "quality": 85}]
        cs.upgrade_slots({"raw": {"equipment": raw}, "equipped_items": items})
        self.assertEqual([i["item_quality"] for i in items], [20, 0, None])
        self.assertTrue(items[0]["corrupted"])
        self.assertFalse(items[1]["corrupted"])
        self.assertFalse(items[2]["corruption_reported"])
        self.assertEqual(bd.oils.existing(items[0])["name"], "上古神盾")
        self.assertIsNone(bd.oils.existing({"mods": ["火之化身"]}))

    def test_pob_item_metadata(self):
        import p2f_build_importer as bi
        row = bd.oils.catalogue()[0]
        item = bi._parse_pob_item_text("Rarity: RARE\nName\nAmulet\nQuality: 14\nImplicits: 1\n"
                                       "{enchant}Allocates " + row["english_name"] + "\nCorrupted", None)
        self.assertEqual(item["item_quality"], 14)
        self.assertTrue(item["corrupted"])
        self.assertTrue(bd.oils.existing(item)["existing"])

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

    def test_retry_partial_and_parse_nested_jewels(self):
        tree = {"jewel_data": {"15": {"type": "JewelInt"}, "41": {"type": "JewelStr"}}}
        one = dict(socket_id="PassiveJewel_15", jewel=dict(display_name="种裔光泽",
                   mod_descriptions=[dict(values=["点燃强度提高 10%"])]))
        two = dict(socket_id="PassiveJewel_41", jewel=dict(name="红玉"))
        partial = dict(jewel_data=json.dumps([one]))
        full = dict(jewel_data=[one, two])
        with patch.object(wg, "_post_wegame", side_effect=[partial, full]) as post, patch.object(wg.time, "sleep"):
            result = wg._fetch_jewels({}, tree)
            self.assertEqual(post.call_count, 2)
        got = wg.passive_jewels(dict(passives=tree, jewels=result))
        self.assertEqual([j["name"] for j in got], ["种裔光泽", "红玉"])
        self.assertEqual(got[0]["mods"], ["点燃强度提高 10%"])
        with patch.object(wg, "_post_wegame", side_effect=[partial, TimeoutError()]), patch.object(wg.time, "sleep"):
            self.assertEqual(wg._fetch_jewels({}, tree), partial)

    def test_missing_details_still_show_three_occupied_sockets_and_weapon(self):
        tree = {"jewel_data": {i: {"type": "JewelStr"} for i in ("15", "41", "43")}}
        raw = dict(passives=tree, jewels={}, equipment=[
            dict(inventoryId="Weapon", name="欧罗的贡品", socketedItems=[dict(baseType="蓝玉", socket=0)])])
        frame = dict(overview={"name": "A"}, raw=raw)
        with patch.object(worn, "enrich"):
            sheet = bd.character_sheet(frame, "mine")
        self.assertEqual(len(sheet["gear"]), 4)
        self.assertIn("缺失", sheet["warning"])
        other = dict(overview={"name": "A"}, raw=dict(raw, jewels={"jewel_data": [
            {"socket_id": "PassiveJewel_" + i, "jewel": {"name": "珠宝" + i}} for i in tree["jewel_data"]
        ]}))
        with patch.object(wg, "load_saved_my_character", return_value={"ok": True, "character_snapshot": "x"}), \
                patch.object(bd.characters, "read", return_value=other):
            self.assertTrue(bd.complete_my_jewels(frame)["jewel_supplement"])
            self.assertEqual(raw["jewels"], {})
            other["overview"]["name"] = "B"
            self.assertIs(bd.complete_my_jewels(frame), frame)
            other["overview"]["name"] = "A"
            other["raw"]["passives"] = {"jewel_data": {}}
            self.assertIs(bd.complete_my_jewels(frame), frame)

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
