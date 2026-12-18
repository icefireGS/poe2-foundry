import unittest
from unittest.mock import patch

import procurement_tier_benchmark as tiers


class TierTest(unittest.TestCase):
    def test_rate_limit_honours_long_retry_after(self):
        from unittest.mock import Mock
        from urllib.error import HTTPError
        pe = tiers.full.pe
        op = Mock()
        op.open.side_effect = HTTPError("https://example.invalid", 429, "", {"Retry-After":"1596"}, None)
        with patch.object(pe.time, "sleep") as delay:
            self.assertIsNone(pe._trade2_http_json(op, "https://example.invalid", {}, max_retries=1))
            delay.assert_not_called()
            self.assertEqual(op.open.call_count, 1)
            token = pe._trade_wait_limit.set(3600)
            try:
                self.assertIsNone(pe._trade2_http_json(op, "https://example.invalid", {}, max_retries=1))
                delay.assert_called_once_with(1596.8)
            finally:
                pe._trade_wait_limit.reset(token)

    def test_repeat_only_on_lost_verified_upgrade(self):
        from pathlib import Path
        old = dict(budget=1,goal="balanced",status="upgrade")
        with patch.object(tiers,"read",return_value={"cases":[old]}):
            self.assertFalse(tiers.missed_control(dict(cases=[old]), Path("x")))
            miss = dict(old,status="unresolved")
            self.assertTrue(tiers.missed_control(dict(cases=[miss]), Path("x")))
            self.assertFalse(tiers.missed_control(dict(cases=[dict(miss,budget=5)]), Path("x")))

    def test_band_boundaries(self):
        for i, cap in enumerate(tiers.CAPS):
            self.assertEqual(tiers.band(cap*334,334), cap)
            if i:
                self.assertEqual(tiers.band(tiers.CAPS[i-1]*334+.01,334),cap)
        for invalid in (0,-1,8350.01,float("nan")):
            with self.assertRaises(ValueError):
                tiers.band(invalid,334)

    def test_query_uses_level_price_and_skill(self):
        local = dict(item_stats={"explicit.spell":dict(key="plus_spell_lv"),
                                 "explicit.projectile":dict(key="plus_proj_lv")})
        with patch.object(tiers.full, "category", return_value="accessory.amulet"):
            query = tiers.request({}, local, "Ice Nova", 70, 5, 10, 334)["query"]
            filters = query["filters"]
            self.assertEqual(filters["trade_filters"]["filters"]["price"],dict(option="divine",min=5.01,max=10))
            self.assertEqual(filters["req_filters"]["filters"]["lvl"]["max"],70)
            self.assertEqual(query["stats"][0]["filters"][0]["id"],"explicit.spell")
        with patch.object(tiers.full, "category", return_value="weapon.bow"):
            req = tiers.request({},local,"Ice Shot",69,.5,1,334)
            self.assertEqual(req["sort"],{"dps":"desc"})
            self.assertEqual(req["query"]["filters"]["trade_filters"]["filters"]["price"],
                             dict(min=167.01,max=334))

    def test_missing_duplicate_and_outside_prices(self):
        items = {"weapon.bow":{"id":dict(price_ex=350,price_band=5)}}
        queries = []
        for slot in ("主手武器","项链"):
            with patch.object(tiers.full, "category", return_value="weapon.bow"):
                for lo,hi in zip((0,*tiers.CAPS),tiers.CAPS):
                    req = tiers.request({},{},"Ice Shot",70,lo,hi,334)
                    queries.append(dict(slot=slot,cap=hi,request=req))
        log = dict(archive=tiers.full.fingerprint(items),queries=queries)
        tiers.audit_pool(items,log,334)
        for invalid in (queries[:-1],queries[:-1]+[queries[0]]):
            with self.assertRaises(ValueError):
                tiers.audit_pool(items,dict(log,queries=invalid),334)
        items["weapon.bow"]["id"]["price_ex"]=100
        with self.assertRaises(ValueError):
            tiers.audit_pool(items,dict(log,archive=tiers.full.fingerprint(items)),334)

    def test_no_substitution_of_cheap_win_for_in_band_win(self):
        rows = [dict(组="buyer",预算D=cap,方向=goal,通过=True,本档有合格整套=False,
                     本档有合格输出提升=False,本档主手实测=9,本档项链实测=8,成本档D=.5,
                     选中报价E=20,预算使用率=1,DPS增幅=0,EHP增幅=20,DPS每E=0,EHP每E=100)
                for cap in tiers.CAPS for goal in ("balanced","offense","defense")]
        row = tiers.aggregate(rows)[-1]
        self.assertEqual(row["有合格升级"],1)
        self.assertEqual(row["有输出提升"],0)
        self.assertEqual(row["实际选中本档"],0)
        self.assertIsNone(row["档内DPS每E中位"])
        self.assertIsNone(row["档内EHP每E中位"])
        with self.assertRaises(ValueError):
            tiers.aggregate(rows+[rows[0]])
