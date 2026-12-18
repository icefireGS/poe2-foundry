import unittest
import xml.etree.ElementTree as ET
from unittest.mock import patch

import p2f_build_importer as bi
import p2f_expert_pob as expert
import p2f_pob_calc as pc
import p2f_shopping_list as sl
import p2f_tree_optimizer as opt
import p2f_weapon_sets as ws

XML = """<PathOfBuilding><Build className="Warrior" mainSocketGroup="1"/>
<Items activeItemSet="2" weaponSet="1">
<Item id="7">Rarity: RARE
Blade
Sword</Item>
<ItemSet id="1"/><ItemSet id="2" weaponSet="2">
<Slot name="Weapon 1 Set 3" itemId="7"/><Slot name="Weapon 2 Swap" itemId="7"/>
<Slot name="Weapon 2 Set 3" itemId="0"/></ItemSet></Items>
<Skills activeSkillSet="2"><SkillSet id="1"/><SkillSet id="2">
<Skill set1="false" set2="false" set3="true" source="Item:7:Blade" slot="Weapon 1 Set 3"><Gem nameSpec="Pounce"/></Skill>
<Skill set1="true" set2="true" set3="false"><Gem nameSpec="Eviscerate"/></Skill>
</SkillSet></Skills>
<Tree activeSpec="2"><Spec nodes="99"><WeaponSet1 nodes="99"/></Spec>
<Spec nodes="1,2,3"><WeaponSet2 nodes="2"/><WeaponSet3 nodes="3"/></Spec></Tree></PathOfBuilding>"""


class WeaponSets(unittest.TestCase):
    def test_import_and_purchase(self):
        data = bi._parse_pob_xml(XML, None)
        self.assertEqual(data["overview"]["weapon_set"], "2")
        self.assertEqual([g["weapon_sets"] for g in data["skill_groups"]], [[3], [1, 2]])
        self.assertEqual(data["passive_tree"]["weapon_set_nodes"], {"set2": ["2"], "set3": ["3"]})
        text = bi.format_build_as_markdown(data)
        self.assertIn("武器组3专属天赋", text)
        self.assertIn("[武器组1/2]", text)
        with patch.object(bi, "_LAST_PARSED_BUILD", data, create=True):
            _, items = sl._extract_items_from_latest_build()
        self.assertEqual({e["slot"] for e in items if e["is_weapon_swap"]}, {"武器组2副手", "武器组3主手"})
        self.assertEqual(sl._resolve_slot_info("武器组3副手 Tower Shield")[2], "副手")
        self.assertEqual(ws.canonical("Weapon 2 Swap 2"), "武器组3副手")
        self.assertEqual(ws.canonical("武器套III主手"), "武器组3主手")

    def test_context_and_selection(self):
        root = ET.fromstring(XML)
        info = ws.describe(root)
        self.assertEqual(info["groups"][0]["slot"], "武器组3主手")
        self.assertEqual(info["passives"]["set3"], ["3"])
        self.assertEqual(ws.select(root, expert.selected(root, 1)), 3)
        self.assertEqual(root.find("Items").get("weaponSet"), "3")
        self.assertEqual(ws.active(root.find("Items")), 3)
        with self.assertRaises(ValueError):
            ws.select(root, expert.selected(root, 2), 3)
        self.assertEqual(ws.bindings(ET.fromstring("<Skill/>")), {})

    def test_keep_xml_when_frontend_has_extra_skill(self):
        groups = bi._parse_pob_xml(XML, None)["skill_groups"]
        merged = bi._merge_frontend_skills(
            groups, [{"gems": [{"raw_name": name}]} for name in ("Eviscerate", "Pounce", "Pounce")]
        )
        self.assertEqual(len(merged), 3)
        self.assertEqual(merged[0]["weapon_sets"], [3])
        patched, _ = pc.patch_pob_xml_with_frontend(XML, fe_skill_groups=merged)
        root = ET.fromstring(patched)
        self.assertEqual(expert.selected(root, 1).get("source"), "Item:7:Blade")
        self.assertEqual(expert.selected(root, 1).get("set3"), "true")
        self.assertEqual(len(root.findall("Skills/SkillSet")[0]), 0)

    def test_frontend_group_does_not_promote_support_or_lose_binding(self):
        from unittest.mock import patch

        original = bi._parse_pob_xml(XML, None)["skill_groups"]
        gem = dict(name="Clarity", gemId="c", skillId="c", variantId="c")
        missing = dict(gems=[dict(raw_name="Unknown"), dict(raw_name="Clarity")])
        bound = dict(gems=[dict(raw_name="Example")], weapon_sets=[2])
        idx = {"gems": {"clarity": gem, "example": dict(gem, name="Example")}}
        with patch.object(pc, "get_pob2_gem_and_skill_index", return_value=idx):
            result, _ = pc.patch_pob_xml_with_frontend(XML, fe_skill_groups=original + [missing, bound])
        root = ET.fromstring(result)
        self.assertIsNone(root.findall(".//Skill")[-2].find("Gem"))
        self.assertEqual(root.findall(".//Skill")[-2].get("enabled"), "false")
        self.assertEqual(ws.bindings(expert.selected(root, 4)), {1: False, 2: True, 3: False})

    def test_preserve_regular_specialized_nodes(self):
        root = ET.fromstring(opt.variant(XML, {"1", "2", "3"}, set(), {}))
        self.assertEqual(ws.nodes(ws.spec(root)), {"set2": ["2"], "set3": ["3"]})

    def test_group_roles_and_missing_weapon(self):
        gear = {"主手武器": "Sword", "武器组2主手": "Blade", "武器组3主手": "Claw"}
        root = ET.fromstring(XML)
        profiles = {"pounce": {"tags": "旅行"}}
        plans, warnings = ws.objectives(root, gear, profiles)
        self.assertFalse(warnings)
        self.assertEqual([(p["group"], p["role"]) for p in plans], [(2, "输出"), (2, "输出"), (1, "位移")])
        del gear["武器组3主手"]
        plans, warnings = ws.objectives(root, gear, profiles)
        self.assertEqual(len(plans), 2)
        self.assertIn("第 3 组", warnings[0])

    def test_utility_damage_does_not_distort_score(self):
        plans = [
            {"number": 1, "role": "输出"},
            {"number": 2, "role": "增益"},
            {"number": 3, "role": "位移"},
        ]
        rows = {n: {"stats": {"EffectiveMovementSpeedMod": 1}, "dps": 100, "ehp": 200} for n in (1, 2, 3)}
        score = opt.joint_score(plans, rows)
        rows[2]["dps"] = rows[3]["dps"] = 100000
        self.assertEqual(opt.joint_score(plans, rows), score)
        rows[3]["stats"]["EffectiveMovementSpeedMod"] = 1.2
        self.assertGreater(opt.joint_score(plans, rows), score)

    def test_locked_weapons_are_distinct(self):
        s = {
            "xml": XML,
            "level": 90,
            "tree_context": {"jewels": []},
            "current": {
                "ids": ["", "", ""],
                "runes": [{"slot_type": "weapon", "pob_line": "40% increased Elemental Damage"}],
            },
            "bundles": [
                {"slot": slot, "options": {"": {"name": base, "live_base_type": base, "mods": []}}}
                for slot, base in [
                    ("主手武器", "Twilight Longsword"),
                    ("武器组2主手", "Treasured Blade"),
                    ("武器组3主手", "Familial Talisman"),
                ]
            ],
        }
        root = ET.fromstring(opt.locked_xml(s))
        items = root.find("Items")
        for n, base in enumerate(["Twilight Longsword", "Treasured Blade", "Familial Talisman"], 1):
            slot = ws.container(items).find(f"Slot[@name='Weapon 1{ws.SUFFIX[n]}']")
            item = items.find("Item[@id='{}']".format(slot.get("itemId")))
            self.assertIn(base, item.text)
            self.assertEqual("40% increased" in item.text, n == 1)
        self.assertEqual(ws.container(items).find("Slot[@name='Weapon 2 Swap']").get("itemId"), "0")

    def test_joint_rank_guards_secondary_resists_and_requirements(self):
        xml = XML.replace('nodes="2"', 'nodes=""').replace('nodes="3"', 'nodes=""')
        graph = {"nodes": {i: {"t": "小天赋", "s": []} for i in "12"}, "_adj": {"0": ["1", "2"]}}
        state = {
            "tree_context": {"seed": {"attr_choices": {}}, "current": ["1"]},
            "level": 60,
            "adaptive": False,
            "extra": {},
            "current": {"ids": ["", ""]},
            "bundles": [
                {"slot": slot, "options": {"": {"name": "Blade", "req": {}, "own": {}}}}
                for slot in ("主手武器", "武器组2主手")
            ],
        }
        penalty = {}

        def calc(xml, scenes, **kwargs):
            batch = {}
            for sc in scenes:
                root = ET.fromstring(sc["xml"])
                n = ws.active(root.find("Items"))
                trial = ws.spec(root).get("nodes") == "2"
                stats = {"Str": 100, "Int": 50, "Dex": 60, "FireResist": 75, "P2FWeaponSet": n}
                if trial and n == 2:
                    stats.update(penalty)
                batch[sc["id"]] = {
                    "main_skill": "Eviscerate",
                    "stats": stats,
                    "dps_after": 200 if trial else 100,
                    "ehp_after": 100,
                }
            return {"ok": True, "main_skill": "Eviscerate", "main_skill_group": 2, "batch": batch}

        with (
            patch.object(opt, "graph_parts", return_value=(graph, "0", {"1"}, set())),
            patch.object(opt, "locked_xml", return_value=xml),
            patch.object(opt, "conditional_results", return_value=[]),
            patch.object(opt, "neighbors", return_value=[{"2"}]),
            patch.object(opt.pc, "batch_what_if_pob_xml", side_effect=calc),
        ):
            for penalty in [{}, {"FireResist": 65}, {"ReqDex": 90}, {"SpiritUnreserved": -1}]:
                out = opt.optimize(state)
                self.assertEqual(out["plan"]["node_ids"], ["1"] if penalty else ["2"])
                self.assertEqual(len(out["weaponGroups"]), 2)
