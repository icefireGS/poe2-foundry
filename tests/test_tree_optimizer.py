import unittest
import xml.etree.ElementTree as ET
from unittest.mock import patch

import p2f_purchase_panel as panel
import p2f_tree_optimizer as opt


class TreeTests(unittest.TestCase):
    def test_scope_expands_only_the_requested_jewels(self):
        slots = panel.validate_scope(["珠宝", "右戒", "珠宝"])
        self.assertEqual(slots, ["珠宝", "右戒"])
        items = [{"slot": k} for k in ["主手武器", "珠宝(孔121)", "珠宝(武器宝石孔)", "左戒"]]
        self.assertEqual(
            [v["slot"] for v in panel.restrict(items, {}, slots)],
            ["右戒", "珠宝(孔121)", "珠宝(武器宝石孔)"],
        )
        with self.assertRaises(ValueError):
            panel.validate_scope(["未知部位"])

    def test_same_budget_connected_and_locked(self):
        nodes = {i: {"asc": "", "t": "小天赋", "sp": False, "s": []} for i in "012345"}
        nodes["2"]["t"] = "珠宝插槽"
        nodes["3"]["t"] = "基石天赋"
        g = {
            "nodes": nodes,
            "_adj": {"0": ["1"], "1": list("02345"), "2": ["1"], "3": ["1"], "4": ["1"], "5": ["1"]},
        }
        self.assertEqual(opt.neighbors(g, "0", set("1234")), [set("1235")])

    def test_only_unlocked_minor_and_benefit_nodes_can_change(self):
        nodes = {i: {"t": "小天赋", "s": []} for i in "0123456789"}
        nodes["1"]["t"] = "核心天赋"
        nodes["2"]["is_notable"] = True
        nodes["5"]["t"] = "核心天赋"
        nodes["6"]["is_keystone"] = True
        nodes["7"]["t"] = "基石天赋"
        nodes["8"]["is_jewel_socket"] = True
        graph = {"nodes": nodes, "_adj": {"0": list("123456789")}}
        trials = opt.neighbors(graph, "0", set("1234"), locked={"1", "3"})
        self.assertIn(set("1345"), trials)
        self.assertTrue(all(set("13") <= x and not x.intersection("678") for x in trials))

    def test_core_path_cannot_be_broken(self):
        nodes = {i: {"t": "小天赋", "s": []} for i in "0123"}
        nodes["2"]["t"] = "核心天赋"
        graph = {"nodes": nodes, "_adj": {"0": ["1", "3"], "1": ["2"]}}
        self.assertEqual(opt.neighbors(graph, "0", set("12"), locked={"2"}), [])

    def test_per_item_requirement_excludes_own_attributes(self):
        s = {
            "extra": {},
            "adaptive": False,
            "level": 50,
            "current": {"ids": ["x"]},
            "bundles": [{"slot": "戒指", "options": {"x": {"req": {"req_str": 100}, "own": {"str": 20}}}}],
        }
        stats = {"Str": 105, "Dex": 120, "Int": 25}
        self.assertEqual(opt.deficits(s, stats)["str"], 15)
        layouts = opt.attribute_layouts(s, stats, {str(i): "dex" for i in range(5)})
        self.assertTrue(layouts)
        for layout in layouts:
            self.assertGreaterEqual(list(layout.values()).count("str"), 3)
        s["adaptive"] = True
        self.assertEqual(opt.deficits(s, stats)["str"], 0)

    def test_xml_changes_tree_only(self):
        xml = '<PathOfBuilding><Tree activeSpec="1"><Spec nodes="1,2,3"><WeaponSet1 nodes="2,3"/><Overrides><AttributeOverride strNodes="1"/></Overrides></Spec></Tree><Items><Item id="7">fixed</Item></Items></PathOfBuilding>'
        root = ET.fromstring(opt.variant(xml, {"1", "4"}, {"3"}, {"4": "dex", "1": "int"}))
        self.assertEqual(root.find("Items/Item").text, "fixed")
        self.assertEqual(root.find("Tree/Spec").get("nodes"), "1,3,4")
        self.assertEqual(root.find("Tree/Spec/WeaponSet1").get("nodes"), "3")
        self.assertEqual(root.find(".//AttributeOverride").get("dexNodes"), "4")

    def test_unpaid_or_pending_cannot_start(self):
        with self.assertRaises(ValueError):
            panel.start_tree({"current": {"ids": ["x"]}, "paid": {}, "bundles": [{"lock": None}]})
        with self.assertRaises(ValueError):
            panel.start_tree({"proposal": {"extra": 50}})

    def test_reject_higher_damage_that_breaks_requirements(self):
        g = {"nodes": {i: {"t": "小天赋", "s": []} for i in "12"}, "_adj": {"0": ["1", "2"]}}
        state = {
            "tree_context": {"seed": {"attr_choices": {}}, "current": ["1"]},
            "level": 50,
            "adaptive": False,
            "extra": {"str": 80},
            "current": {"ids": []},
            "bundles": [],
        }

        def calc(xml, sc, **kwargs):
            return {
                "ok": True,
                "main_skill_group": 1,
                "main_skill": "fixed",
                "batch": {
                    x["id"]: {
                        "dps_after": 200 if x["xml"] == "2" else 100,
                        "ehp_after": 100,
                        "stats": {"Str": 60 if x["xml"] == "2" else 90, "Dex": 30, "Int": 30},
                    }
                    for x in sc
                },
            }

        with (
            patch.object(opt, "graph_parts", return_value=(g, "0", {"1"}, set())),
            patch.object(opt, "locked_xml", return_value="<PathOfBuilding/>"),
            patch.object(opt, "conditional_results", return_value=[]),
            patch.object(opt, "variant", side_effect=lambda _, ids, *a: next(iter(ids))),
            patch.object(opt, "neighbors", return_value=[{"2"}]),
            patch.object(opt.pc, "batch_what_if_pob_xml", side_effect=calc),
        ):
            out = opt.optimize(state)

            def stop_after_base(xml, sc, **kwargs):
                if xml == "1":
                    return calc(xml, sc)
                return {"ok": False, "error": "PoB 超时"}

            with patch.object(opt.pc, "batch_what_if_pob_xml", side_effect=stop_after_base):
                partial = opt.optimize(state)
                self.assertEqual(partial["tested"], 1)
                self.assertTrue(partial["search"]["stopped"])
                state["extra"]["str"] = 100
                with self.assertRaisesRegex(ValueError, "无法判定无解"):
                    opt.optimize(state)
        self.assertEqual(out["plan"]["node_ids"], ["1"])
        self.assertEqual(out["feasible"], 1)
