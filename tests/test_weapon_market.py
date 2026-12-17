import unittest
from unittest.mock import patch
import p2f_weapon_market as w
import p2f_purchase_panel as panel
from tests.test_purchase_panel import gear

SPEC = dict(level=50, category="匕首", metric="pdps", minimum=280.89, budget_d=8, base="")


def offer(key, price, phys, aps, base="幻影短剑", level=50):
    o = gear(key, price, live_base_type=base, ilvl=80, price_amount=price / 100, price_currency="divine")
    o["live_reqs"].update(req_level=level, base_type=base, from_live_listing=True)
    o["weapon"] = w.panel(["物理伤害: " + phys, f"每秒攻击次数: {aps}"])
    return o


class WeaponTests(unittest.TestCase):
    def test_real_values(self):
        self.assertEqual(w.panel(["物理伤害: 91-230", "每秒攻击次数: 1.75"])["pdps"], 280.88)
        props = [
            dict(type=10, values=[["41-65", 4], ["33-50", 5], ["2-80", 6]]),
            dict(type=13, values=[["1.75", 0]]),
            dict(type=9, values=[["17-52", 1]]),
            dict(type=12, values=[["21.45%", 0]]),
        ]
        result = w.panel(props)
        self.assertEqual(result["dps"], 297.5)
        self.assertEqual(result["crit"], 21.45)
        self.assertEqual(result["edps"], 237.13)
        self.assertEqual(panel.pe._extract_weapon_dps_and_skill_lv({"properties": props})[0], 297.5)
        self.assertFalse(w.panel([]))

    def test_exact_panel_level_currency_and_frontier(self):
        rows = [
            offer("hi", 500, "113-309", 1.75),
            offer("best", 200, "86-182", 2.11, "拆信小刀", 48),
            offer("highlevel", 1, "200-400", 2, level=51),
            offer("projected", 1, "95-152", 1.96),
            offer("dominated", 600, "86-182", 2.11),
            offer("over", 900, "250-500", 3),
        ]
        rows[3]["extended"] = {"pdps": 291.06}
        for row in rows:
            row["live_display_name"] = row["listing_id"]
        with (
            patch.object(panel.sl, "_load_vault_config", return_value={"poe_cn": {"cookie": "test"}}),
            patch.object(panel.sl, "_load_intel_economy", return_value={"divine_to_exalted": 100}),
            patch.object(
                panel.pe, "_fetch_and_pareto_prune", return_value={"total": len(rows), "listings": rows}
            ) as fetch,
        ):
            result = w.compare(SPEC)
            self.assertEqual(result["name"], "best")
            self.assertEqual(result["perDiv"], 141.37)
            self.assertEqual(result["frontier"], 2)
            self.assertEqual(w.compare(dict(SPEC, base="幻影短剑"))["name"], "hi")
            self.assertEqual(
                fetch.call_args.args[0]["query"]["filters"]["req_filters"]["filters"]["lvl"], {"max": 50}
            )

    def test_budget_segments_keep_floor_and_find_midrange(self):
        queries = []

        def market(payload, *args, **kwargs):
            q = payload["query"]["filters"]
            self.assertEqual(q["equipment_filters"]["filters"]["pdps"]["min"], 280.89)
            price = q.get("trade_filters", {}).get("filters", {}).get("price")
            queries.append(price)
            rows = []
            if price and price.get("min") == 10:
                rows = [offer("mid", 30, "113-309", 1.75), offer("too_low", 1, "91-230", 1.75)]
            if price and price.get("option") == "exalted":
                rows = [offer("mid", 30, "113-309", 1.75), offer("over", 105, "200-350", 2)]
            return dict(total=12, listings=rows)

        with (
            patch.object(panel.sl, "_load_vault_config", return_value={"poe_cn": {"cookie": "test"}}),
            patch.object(panel.pe, "_fetch_and_pareto_prune", side_effect=market),
        ):
            rows, meta = w.scan(
                dict(SPEC, budget_d=0, budget_e=100), market=("league", {"divine": 100}, 100)
            )
        self.assertEqual(
            queries,
            [
                None,
                dict(min=0, max=10),
                dict(min=10, max=40),
                dict(min=40, max=100),
                dict(option="exalted", max=100),
            ],
        )
        self.assertEqual([o["listing_id"] for o in rows], ["mid"])
        self.assertEqual([row["added"] for row in meta["samples"]], [0, 0, 1, 0, 0])

    def test_remaining_budget_and_early_stop(self):
        with (
            patch.object(panel.sl, "_load_vault_config", return_value={"poe_cn": {"cookie": "test"}}),
            patch.object(
                panel.pe, "_fetch_and_pareto_prune", return_value={"total": 0, "listings": []}
            ) as search,
        ):
            for remaining, expected in [(100, 100), (1200, 800), (0, 0), (None, 800)]:
                _, meta = w.scan(
                    SPEC,
                    entry={"slot": "主手武器"},
                    market=("league", {"divine": 100}, 100),
                    remaining_ex=remaining,
                )
                self.assertEqual(meta["budgetEx"], expected)
            self.assertEqual(search.call_count, 4)
        with self.assertRaises(ValueError):
            w.validate(dict(SPEC, budget_e=100))
        self.assertEqual(w.budget_bands(0), [])

    def test_guard(self):
        with self.assertRaises(ValueError):
            w.validate(dict(SPEC, level=0))
        with self.assertRaises(ValueError):
            w.validate(dict(SPEC, base="暮光长剑"))
        with self.assertRaises(ValueError):
            w.validate(dict(SPEC, minimum=float("nan")))
        self.assertEqual(w.payload(dict(SPEC, metric="edps"), "edps", 100)["sort"], {"edps": "desc"})

    def test_pob_uses_same_skill_and_guards(self):
        def plan(skill, d, e):
            return dict(
                total=100,
                pob=dict(
                    before=dict(main_skill="Main", dps_after=100, ehp_after=100),
                    after=dict(main_skill=skill, dps_after=d, ehp_after=e),
                ),
            )

        rows = [
            plan("Main", 110, 100),
            plan("Main", 120, 101),
            plan("Main", 130, 99),
            plan("Other", 500, 500),
        ]
        self.assertIs(w.pob_choice(rows, "offense"), rows[1])
