import unittest

from p2f_purchase_evidence import mana_balance, mana_issue


class ManaBalance(unittest.TestCase):
    def test_pool_and_recovery(self):
        a = dict(ManaCost=30, ManaPerSecondCost=60, ManaUnreserved=100, ManaRegenRecovery=90)
        self.assertIsNone(mana_issue(a, dict(a, ManaCost=40, ManaPerSecondCost=80)))
        self.assertIn("可用魔力", mana_issue(a, dict(a, ManaUnreserved=27)))
        self.assertIn("每秒", mana_issue(a, dict(a, NetManaRegen=55)))
        self.assertIsNone(mana_balance(dict(a, TotalBuildDegen=3)))
        self.assertIsNone(mana_balance(dict(a, ManaPercentCost=1)))
        self.assertIn("单次", mana_issue(a, dict(ManaCost=35)))

    def test_cost_and_speed_warning(self):
        from p2f_purchase_evidence import swap_risk
        current = dict(stats=dict(LifeCost=100, EffectiveMovementSpeedMod=1.3))
        self.assertTrue(swap_risk(current, dict(stats=dict(LifeCost=109))))
        self.assertTrue(swap_risk(current, dict(stats=dict(EffectiveMovementSpeedMod=1.2))))
        self.assertFalse(swap_risk(current, current))

    def test_identical_trials_share_calculation_only(self):
        from p2f_purchase_evidence import batch
        from unittest.mock import patch
        rows = [dict(id=k,xml="<xml/>") for k in ("a","b","c")]
        rows[-1]["custom_mods"] = "+1 to Strength"
        result = dict(ok=True,batch=dict(a=dict(id="a",stats=dict(Life=5)),c=dict(stats=dict(Life=6))))
        with patch("p2f_pob_calc.batch_what_if_pob_xml",return_value=result) as calc:
            out = batch("<xml/>",rows)["batch"]
        self.assertEqual(len(calc.call_args.args[1]),2)
        self.assertEqual(out["b"]["id"],"b")
        out["b"]["stats"]["Life"] = 8
        self.assertEqual(out["a"]["stats"]["Life"],5)
