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
