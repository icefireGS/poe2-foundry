import unittest
from unittest.mock import patch
import p2f_pob_calc as pc

import p2f_augments as aug
from p2f_purchase_solver import ATTR, RES, solve


def item(name="旧装", holes=1, price=0, score=0, **kw):
    return dict(
        name=name,
        holes=holes,
        free=holes,
        price_ex=price,
        quality=score,
        req={},
        own=dict.fromkeys(ATTR + RES, 0),
        delta={},
        **kw,
    )


def order(slot, options, gems, budget=100):
    return {
        "bundles": [{"slot": slot, "lock": None, "required": False, "options": options}],
        "base": dict.fromkeys(ATTR + RES, 75),
        "goal": "balanced",
        "excluded": [],
        "paid": {},
        "prior": 0,
        "retired": [],
        "budget": budget,
        "chaos": 35,
        "flex": 0,
        "adaptive": False,
        "extra": {},
        "level": 80,
        "_augments": {"types": {slot: aug.kind(slot, options[""])}, "rows": {slot: gems}},
    }


def candidate(cat, name, price, score):
    if not (pc.POB2_DIR / "Data/ModRunes.lua").is_file():
        effects = {"活力符文":"+80 to maximum Life", "身躯符文":"+25 to maximum Life",
                   "健壮符文":"+9 to Strength", "沙漠符文":"+14% to Fire Resistance"}
        row = dict(name=name, kind="Rune", level=15, limit=name if name=="活力符文" else "",
                   unique=True, bound=False, corrupted=True, local=False, pob_line=effects[name])
        with patch.object(aug,"catalogue",return_value={name:{cat:row}}):
            gem=next(aug.candidate_rows(cat,80,{name:price}))
    else:
        gem = next(aug.candidate_rows(cat, 80, {name: price}))
    return dict(gem, score=score)


class AugmentTests(unittest.TestCase):
    @unittest.skipUnless((pc.POB2_DIR / "Data/ModRunes.lua").is_file(), "Requires PoB rune database")
    def test_names_and_effects(self):
        self.assertGreaterEqual(len(aug.catalogue()), 300)
        name = "奇塔夸雷特的灵核"
        self.assertIn("Elemental Damage", candidate("two hand sword", name, 1, 1)["pob_line"])
        self.assertEqual(candidate("helmet", name, 1, 1)["stats"], dict(fire=6, cold=6, light=6))
        self.assertFalse(list(aug.candidate_rows("helmet", 1, {"完美沙漠符文": 1})))
        self.assertFalse(list(aug.candidate_rows("gloves", 80, {"海幽夏的耐热灵核": 1})))
        self.assertFalse(list(aug.candidate_rows("helmet", 80, {"奥杜尔的遗产": 1})))

    def test_gear_and_augment_share_budget(self):
        options = {"": item(score=10), "new": item(price=9, score=20)}
        s = order("头盔", options, [candidate("helmet", "身躯符文", 7, 15)])
        plan = solve(s)
        self.assertEqual((plan["ids"], plan["total"]), ([""], 70))
        self.assertEqual(plan["placements"][0]["name"], "身躯符文")
        s["budget"] = 160
        self.assertEqual(solve(s)["total"], 160)
        s["base"]["fire"] = 65
        s["_augments"]["rows"]["头盔"].append(candidate("helmet", "沙漠符文", 2, 0))
        self.assertEqual([x["name"] for x in solve(s)["placements"]], ["沙漠符文"])

    def test_aggregate_limit_and_corruption(self):
        gem = candidate("two hand sword", "活力符文", 1, 20)
        weapon = item("武器 (暮光长剑)", holes=0, sockets=1, socketed_items=["风暴符文"])
        s = order("主手武器", {"": weapon}, [gem])
        self.assertEqual(solve(s)["placements"][0]["action"], "打孔")
        weapon["corrupted"] = True
        self.assertFalse(solve(s)["placements"])
        weapon.update(corrupted=False, socketed_items=[])
        self.assertEqual(len(solve(s)["placements"]), 1)
        weapon["socketed_items"] = ["活力符文"]
        self.assertFalse(solve(s)["placements"])

    def test_own_attribute_cannot_enable_item(self):
        gem = candidate("helmet", "健壮符文", 1, 0)
        s = order("头盔", {"": item(), "b": item(price=1, score=100)}, [gem])
        s["bundles"][0]["options"]["b"]["req"] = {"req_str": 80}
        s["extra"] = {"str": 80}
        result = solve(s)
        self.assertEqual(result["ids"], [""])
        self.assertEqual(result["stats"]["str"], 84)

    def test_existing_socket_occupancy(self):
        weapon = item("武器 (暮光长剑)", sockets=1, socketed_items=["蓝玉"], mirrored=True)
        self.assertEqual(aug.capacity("主手武器", weapon), (0, 0))
        self.assertFalse(aug.compatible({"rarity": "Unique"}, {"unique": False}))
