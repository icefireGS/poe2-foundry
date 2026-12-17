import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from copy import deepcopy

import p2f_purchase_panel as panel
import p2f_owned
try:
    import trade_engine as trade
except ModuleNotFoundError as exc:
    if exc.name != "trade_engine":
        raise
    raise unittest.SkipTest("P2V integration needs trade_engine") from exc
from tests.test_augments import item, order, solve


class OwnedTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.cfg = {"poe_cn": {"account_name": "owner", "league": "league", "self_stash_name": "留用"}}
        (self.root / "config.json").write_text(json.dumps(self.cfg))
        self.manager = trade.VaultMarketManager(self.cfg)
        self.raw = dict(
            id="abc",
            item=dict(
                name="测试",
                baseType="锻铁戒指",
                frameType=2,
                ilvl=80,
                properties=[],
                explicitMods=["+88 生命上限", "火焰抗性 +30%"],
            ),
            listing=dict(
                stash=dict(name="留用", x=3, y=5),
                account=dict(name="owner"),
                price=dict(amount=9999, currency="divine"),
            ),
        )
        for context in (
            patch.object(panel.sl, "P2V_ROOT", self.root),
            patch.object(trade, "REPORTS_DIR", self.root / "reports"),
        ):
            context.start()
            self.addCleanup(context.stop)
        self.s = order("左戒", {"": item(holes=0)}, [], budget=0)
        self.s.update(league="league", profile={}, modifiers={}, div=100, scope=["左戒", "右戒"])
        self.s["bundles"][0].update(key="左戒", entry=dict(slot="左戒", rarity="rare", mods=[]))
        right = deepcopy(self.s["bundles"][0])
        right.update(slot="右戒", key="右戒")
        right["entry"]["slot"] = "右戒"
        self.s["bundles"].append(right)

    def scan(self, rows):
        with (
            patch.object(self.manager.trade, "search_and_fetch", return_value={"listings": rows}),
            patch.object(self.manager.crafter, "evaluate", side_effect=AssertionError),
            patch.object(trade, "Path", return_value=self.root / "none" / "unused"),
        ):
            return self.manager.scan_my_merchant_tabs()

    def test_snapshot_to_solver(self):
        r = self.scan([self.raw])
        self.assertEqual(r["results"][0]["verdict"], "keep")
        self.assertEqual(r["summary"]["total_ex"], 0)
        self.assertEqual(p2f_owned.snapshot("other")[0], [])
        p2f_owned.include(self.s, {})
        for b in self.s["bundles"]:
            opt = b["options"]["owned:abc"]
            self.assertEqual(opt["price_ex"], 0)
            self.assertIn("第 6 行第 4 列", opt["owned_location"])
        p = solve(self.s)
        self.assertEqual(p["ids"].count("owned:abc"), 1)
        self.assertEqual(p["total"], 0)
        self.scan([])
        self.assertFalse(p2f_owned.snapshot("league")[0])
        p2f_owned.include(self.s, {})
        self.assertEqual(solve(self.s)["ids"], ["", ""])

    def test_owner_tab_scope_and_stale(self):
        foreign = deepcopy(self.raw)
        foreign["listing"]["account"]["name"] = "other"
        other = deepcopy(self.raw)
        other["listing"]["stash"]["name"] = "留用2"
        self.scan([other, foreign])
        self.assertFalse(p2f_owned.snapshot("league")[0])
        self.scan([self.raw])
        with patch.object(p2f_owned.time, "time", return_value=9999999999):
            self.assertFalse(p2f_owned.snapshot("league")[0])
        self.s["scope"] = ["左戒"]
        p2f_owned.include(self.s, {})
        self.assertNotIn("owned:abc", self.s["bundles"][1]["options"])

    def test_owned_confirmation_is_free_and_locked(self):
        self.scan([self.raw])
        p2f_owned.include(self.s, {})
        s = self.s
        s.update(rev="demo", current=solve(s), proposal=None, blocked=False)
        i = s["current"]["ids"].index("owned:abc")
        with (
            patch.object(panel, "read", return_value=s),
            patch.object(panel, "save"),
            patch.object(panel, "view", side_effect=lambda s: s),
        ):
            panel.action(dict(rev="demo", action="buy", i=i, amount=9999))
            self.assertEqual(s["paid"]["owned:abc"], 0)
            self.scan([])
            p2f_owned.include(s, {})
            self.assertEqual(solve(s)["ids"][i], "owned:abc")

    def test_jewel_and_unique_matching(self):
        b = dict(slot="珠宝(孔1)", entry=dict(base_type="Ruby", rarity="rare"))
        raw = dict(baseType="红玉", rarity="Rare")
        self.assertTrue(p2f_owned.compatible(b, raw))
        b["entry"]["mods"] = ["生命偷取"]
        self.assertFalse(p2f_owned.compatible(b, raw))
        b = dict(slot="头盔", entry=dict(name="unique", rarity="unique"), query={"query": {"name": "测试"}})
        self.assertTrue(p2f_owned.compatible(b, dict(name="测试", baseType="奢华王冠", rarity="Unique")))

    def test_three_tab_sentinel_and_order(self):
        from config_loader import default_config

        cfg = default_config()["poe_cn"]
        self.cfg["poe_cn"].update(
            {
                k: cfg[k]
                for k in (
                    "stash_name",
                    "self_stash_name",
                    "sentinel_price_amount",
                    "sentinel_price_currency",
                    "use_sentinel_price_filter",
                )
            }
        )
        (self.root / "config.json").write_text(json.dumps(self.cfg))
        rows = []
        for name in ("自用", "鉴宝2", "鉴宝3", "鉴宝1"):
            row = deepcopy(self.raw)
            row["id"] = name
            row["listing"]["stash"]["name"] = name
            rows.append(row)
        with (
            patch.object(self.manager.trade, "search_and_fetch", return_value={"listings": rows}) as fetch,
            patch.object(self.manager, "price_item_live", return_value={"estimated_ex": 50}),
            patch.object(self.manager, "check_stale_categories", return_value=[]),
            patch.object(trade, "Path", return_value=self.root / "none" / "unused"),
        ):
            result = self.manager.scan_my_merchant_tabs()
            filters = fetch.call_args.args[0]["query"]["filters"]["trade_filters"]["filters"]
            self.assertEqual(filters["price"], dict(option="divine", min=9999, max=9999))
            self.assertEqual(result["stash_tabs"], ["鉴宝1", "鉴宝2", "自用"])
            self.assertEqual(result["summary"]["total_ex"], 100)
            self.assertEqual([x["id"] for x in p2f_owned.snapshot("league")[0]], ["自用"])
            fetch.return_value = {"listings": []}
            self.assertEqual(self.manager.scan_my_merchant_tabs()["stash_tabs"], result["stash_tabs"])

    def test_resale_only(self):
        it = self.manager._listing_to_item(self.raw)
        self.assertNotIn("self_upgrade", self.manager.crafter.evaluate(it))
        with self.assertRaises(ValueError):
            self.manager.crafter.evaluate(it, mode="self")
        with self.assertRaises(ValueError):
            self.manager.crafter.evaluate(dict(it, reserved=True))
        hint = dict(is_self_upgrade=True)
        with patch("self_appraisal.detect_self_upgrade", return_value=hint):
            self.assertEqual(self.manager.appraise_single_item(it, False, False)["self_upgrade"], hint)
