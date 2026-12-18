import unittest
from unittest.mock import patch

import p2f_anoint as oils
import p2f_bd as bd
import p2f_purchase_panel as panel
import p2f_tree_optimizer as tree


class AnointTests(unittest.TestCase):
    def setUp(self):
        self.row = next(r for r in oils.catalogue() if r["english_name"] == "Flamekeeper")
        self.market = {"quotes": {"稀释的液化内疚": 6, "稀释的液化愤怒": 0.35}}
        self.amulet = {"name": "项链", "mods": []}
        self.state = {
            "bundles": [{"slot": "项链", "options": {"": self.amulet}, "lock": ""}],
            "tree_context": {"seed": {"node_ids": ["1"]}},
            "xml": "<PathOfBuilding2/>",
            "budget": 200,
            "paid": {},
            "retired": [],
            "prior": 0,
            "profile": {},
            "oil_market": self.market,
        }
        self.plan = {"ids": [""], "total": 190}

    def test_full_quote_only(self):
        self.assertEqual(oils.quote(self.row, self.market)["cost"], 67)
        self.assertIsNone(oils.quote(self.row, {"quotes": {"稀释的液化内疚": 6}}))
        self.assertFalse(oils.eligible({"name": "项链", "corrupted": True}))
        self.assertFalse(oils.eligible({"name": "项链", "mirrored": True}))
        self.assertFalse(oils.eligible({"name": "项链", "enchant_mods": ["unknown"]}))

    def test_existing_anoint_and_duplicate(self):
        item = {"name": "项链", "mods": ["[附魔]配置 火焰守护者"]}
        self.assertEqual(oils.existing(item)["cost"], 0)
        self.assertFalse(oils.eligible(item))
        with patch.object(oils, "catalogue", return_value=[self.row]):
            self.assertEqual(oils.shortlist(self.state, {"node_ids": [self.row["node_id"]]}, 200), [])
        self.assertFalse(oils.eligible({"name": "项链", "mods": ["Allocates Flamekeeper"]}))

    def test_target_allocations_excluded_before_quote(self):
        node = self.row["node_id"]
        for allocation in (f'<Spec nodes="2, {node}"/>', f'<Spec><Passive nodeId="{node}"/></Spec>',
                           *(f'<Spec><WeaponSet{i} nodes="{node}"/></Spec>' for i in range(1, 4))):
            self.state["xml"] = f'<Build><Tree activeSpec="2"><Spec nodes="1"/>{allocation}</Tree></Build>'
            with patch.object(oils, "catalogue", return_value=[self.row]), patch.object(oils, "quote") as quote:
                self.assertEqual(oils.shortlist(self.state, {"node_ids": ["1"]}, 200), [])
                quote.assert_not_called()
            self.assertTrue(oils.conflicts(self.state, {"anoint": self.row}))
            self.assertFalse(oils.conflicts(self.state, {"anoint": dict(self.row, existing=True)}))
        self.state["xml"] = f'<Build><Tree activeSpec="2"><Spec nodes="{node}"/><Spec nodes="1"/></Tree></Build>'
        self.assertFalse(oils.conflicts(self.state, {"anoint": self.row}))

    def test_expert_draft_excludes_planned_anoint(self):
        draft = dict(title="test", skills=[{"main": "attack"}], gear=[
            {"slot": "项链", "name": "项链", "anoint": self.row["name"]}
        ], passives=[self.row["english_name"]])
        body = dict(kind="expert", draft=draft)
        self.assertIsNone(bd.view(None, body)["gear"][0]["anoint"])
        draft["passives"] = []
        self.assertTrue(bd.view(None, body)["gear"][0]["anoint"]["suggested"])
        xml = '<Build><Tree><Spec nodes="' + self.row["node_id"] + '"/></Tree></Build>'
        with patch("p2f_expert_pob.snapshot", return_value=xml):
            self.assertIsNone(bd.view(None, dict(body, marker="target"))["gear"][0]["anoint"])

    def run_compare(self, boosted, cost=120):
        chosen = dict(self.plan, total=cost, removed_rune_lines=[], res_gaps={}, deferred=[])
        rows = {
            key: dict(dps_after=dps, ehp_after=200)
            for key, dps in (("base", 100), ("control0", 80), ("oil0", boosted))
        }
        with (
            patch.object(oils, "shortlist", return_value=[oils.quote(self.row, self.market)]),
            patch.object(oils, "solve", return_value=chosen) as solve,
            patch.object(tree, "locked_xml", return_value="xml"),
            # The original kit and cheaper control have distinct PoB inputs.
            patch.object(tree, "variant", side_effect=["<base/>", "<control/>"]),
            patch("p2f_pob_calc.batch_what_if_pob_xml", return_value={"ok": True, "batch": rows}),
        ):
            plan = oils.compete(self.state, self.plan, lambda *_: None)
            self.assertEqual(solve.call_args.args[0]["budget"], 133)
            self.assertEqual(self.state["budget"], 200)
            return plan

    def test_entire_kit_not_just_oil_gain(self):
        self.assertNotIn("anoint", self.run_compare(95))
        self.assertNotIn("anoint", self.run_compare(150, 140))
        winner = self.run_compare(110)
        self.assertEqual(winner["total"], 187)
        self.assertEqual(winner["anoint"]["dps"], 10)
        self.assertEqual(winner["anoint"]["direct_dps"], 37.5)
        sheet = bd.purchase(None, dict(self.state, current=winner, xml=""))
        self.assertEqual(sheet["gear"][0]["anoint"]["name"], "火焰守护者")

    def test_jewels_only_can_anoint_locked_worn_amulet(self):
        self.state["jewels_only"] = True
        self.assertEqual(self.run_compare(110)["anoint"]["name"], "火焰守护者")

    def test_opt_out_and_paid_locks(self):
        with patch.object(oils, "solve") as solve:
            self.assertIs(oils.compete(dict(self.state, allow_anoint=False), self.plan, None), self.plan)
            self.amulet["corrupted"] = True
            self.assertIs(oils.compete(self.state, self.plan, None), self.plan)
            solve.assert_not_called()
