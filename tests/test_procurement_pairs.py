import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import procurement_pair_benchmark as pairs


def row(dps=100, **extra):
    stats = {
        "P2FWeaponSet": 1,
        "SpiritUnreserved": 0,
        "ManaCost": 30,
        "LifeCost": 13,
        "Str": 100,
        "Dex": 100,
        "Int": 100,
        "ReqStr": 90,
        "ReqDex": 90,
        "ReqInt": 90,
        "FireResist": 75,
        "ColdResist": 75,
        "LightningResist": 75,
    }
    return {
        "main_skill": "Shield Wall",
        "dps_after": dps,
        "ehp_after": 200,
        "stats": {**stats, **extra},
    }


class PairTests(unittest.TestCase):
    def test_same_account_rejected_even_across_snapshots_and_heroes(self):
        with tempfile.TemporaryDirectory() as folder:
            a, b = [Path(folder) / (name + ".xml") for name in ("low", "high")]
            a.with_suffix(".source").write_text(
                "poe.ninja/poe2/builds/test/character/Player-1234/Hero?timemachine=day-2"
            )
            b.with_suffix(".source").write_text(
                "https://poe.ninja/poe2/builds/test/character/%70layer-1234/Other"
            )
            with self.assertRaisesRegex(ValueError, "same account"):
                pairs.load_pair(a, b)

    def test_no_spending_on_unchanged_plan(self):
        with patch.object(pairs.full, "fitted") as convert:
            self.assertEqual(
                pairs.fitted("original", {"bundles": [{}]}, {"ids": [""]}), "original"
            )
            convert.assert_not_called()

    def test_keep_native_items_and_only_serialize_purchases(self):
        state = {"bundles": [{"slot": "头盔"}, {"slot": "手套"}]}
        with patch.object(pairs.full, "fitted", return_value="trial") as convert:
            pairs.fitted("original", state, {"ids": ["", "B"], "runes": []})
            _, slim, plan = convert.call_args.args
            self.assertEqual(slim["scope"], ["手套"])
            self.assertEqual(plan["ids"], ["B"])
            self.assertEqual(len(state["bundles"]), 2)

    def test_bd_gain_does_not_prove_feasibility(self):
        base = row(FireResist=60)
        trial = row(120, FireResist=60)
        self.assertIsNotNone(pairs.safe_gain(base, trial))
        self.assertFalse(pairs.eligible(trial))
        self.assertFalse(pairs.eligible(row(SpiritUnreserved=-1)))
        self.assertFalse(pairs.eligible(row(Dex=89)))
        self.assertTrue(pairs.eligible(row()))

    def test_compare_cost_and_weapon_set(self):
        base = row()
        burst = row(215, LifeCost=258, ManaCost=0)
        self.assertIsNotNone(pairs.safe_gain(base, burst, False))
        self.assertIsNone(pairs.safe_gain(base, burst))
        self.assertIsNone(pairs.safe_gain(base, row(215, P2FWeaponSet=2)))
        self.assertIsNone(pairs.safe_gain(base, row(215, SpiritUnreserved=-1)))

    def test_production_shortlist_includes_only_feasible_keep(self):
        trial = {"gain": [-10, -10], "cost": 20, "slots": ["鞋子"], "costs_ok": True}
        record = {"goal": "balanced", "budget": 5, "candidates": [trial]}
        self.assertEqual(pairs.production_choice(record, True, 334)["cost"], 0)
        self.assertEqual(pairs.production_choice(record, False, 334), trial)
        self.assertEqual(len(record["candidates"]), 1)
        self.assertIsNone(
            pairs.production_choice({"goal": "balanced", "budget": 5}, False, 334)
        )
