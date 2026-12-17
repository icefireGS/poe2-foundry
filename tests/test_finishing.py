import unittest
from unittest.mock import patch

import p2f_augments as aug
import p2f_finishing as f
from tests.test_augments import order, item, candidate, solve

BOARD = dict(time="snapshot", prices={"护甲片": 2.62, "磨刀石": 0.49, "血肉催化剂": 3.55})


class FinishingTests(unittest.TestCase):
    def setUp(self):
        self.helm = item("头盔", rarity="Rare", corrupted=False, props=["护甲: 198"], mods=[], score=20)

    def test_reject_unknown_and_irreversible(self):
        for overrides in [
            dict(corrupted=True),
            dict(sanctified=True),
            dict(mirrored=True),
            dict(props=None),
            dict(props=["品质: +15%", "护甲: 198"]),
        ]:
            self.assertIsNone(f.recipe("头盔", dict(self.helm, **overrides), BOARD))
        for prices in ({}, {"护甲片": 0}, {"护甲片": float("nan")}, {"崇高石": 1}):
            self.assertIsNone(f.recipe("头盔", self.helm, dict(BOARD, prices=prices)))

    def test_score_not_physical_quality(self):
        op = f.recipe("头盔", self.helm, BOARD)
        self.assertEqual(op["cost"], 524)
        self.assertEqual(op["quality"], 20)
        weapon = dict(self.helm, name="武器 (暮光长剑)", props=["物理伤害: 100-250"])
        self.assertEqual(f.recipe("主手武器", weapon, BOARD)["cost"], 98)

    @patch("p2f_finishing.market", return_value=BOARD)
    @patch("p2f_tree_optimizer.variant", side_effect=lambda xml, *args: xml)
    @patch("p2f_tree_optimizer.locked_xml", side_effect=lambda state: str(state["current"]["finishes"]))
    @patch("p2f_pob_calc.batch_what_if_pob_xml")
    def test_scope_and_missing_measurements(self, batch, locked, variant, market):
        s = order("头盔", {"": self.helm}, [], budget=524)
        s.update(xml="xml", tree_context=dict(seed=dict(node_ids=[1])), scope=["左戒"])
        self.assertFalse(f.prepare(s, dict(ids=[""])))
        batch.assert_not_called()
        s["scope"] = ["头盔"]
        batch.return_value = {"ok": False}
        self.assertFalse(f.prepare(s, dict(ids=[""])))
        row = dict(main_skill="test", dps_after=100, ehp_after=100)
        batch.return_value = {"batch": {"0": row, "1": dict(row, ehp_after=105)}}
        self.assertEqual(f.prepare(s, dict(ids=[""]))[0]["cost"], 524)

    def test_catalyst(self):
        ring = dict(self.helm, name="戒指", props=[], mods=["+22 生命上限"])
        self.assertEqual(f.recipe("左戒", ring, BOARD)["gain"], 4)
        ring["mods"].append("生命上限提高 15%")
        self.assertIsNone(f.recipe("左戒", ring, BOARD))

    def test_gear_and_finishes_share_budget(self):
        s = order("头盔", {"": self.helm, "new": item("新头盔", price=1, score=21)}, [], budget=524)
        s["_finishes"] = [dict(f.recipe("头盔", self.helm, BOARD), index=0, key="", score=100)]
        result = solve(s)
        self.assertEqual(result["ids"], [""])
        self.assertEqual(result["total"], 524)
        s["budget"] = 523
        self.assertFalse(solve(s)["finishes"])
        s["budget"] = 1000
        s["bundles"][0]["required"] = True
        self.assertFalse(solve(s)["finishes"])

    def test_bejewelled_weapon_has_no_augment_capacity(self):
        gem = candidate("two hand sword", "活力符文", 1, 50)
        for name, mods in [
            ("欧罗的贡品 (暮光长剑)", []),
            ("剑 (暮光长剑)", ["[基底]镶嵌宝石"]),
            ("剑 (暮光长剑)", ["Bejewelled"]),
        ]:
            for occupied in ([], ["蓝玉"]):
                weapon = item(name, holes=0, sockets=1, mods=mods, socketed_items=occupied)
                self.assertEqual(aug.capacity("主手武器", weapon), (0, 0))
                s = order("主手武器", {"": weapon}, [gem])
                self.assertFalse(solve(s)["placements"])
                self.assertTrue(
                    aug.invalid_placements(s, dict(ids=[""], placements=[dict(slot="主手武器")]))
                )
