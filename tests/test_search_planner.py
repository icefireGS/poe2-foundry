import unittest
from unittest.mock import Mock, patch

import p2f_procurement_expert as expert
import p2f_search_planner as planner
import p2f_weapon_market as weapons


def stat(key, weight, family):
    return {"key": key, "weight": weight, "families": [family], "side": "前缀", "text": key, "roll": 100}


STATS = {
    "a": stat("life", 2, "hp"),
    "b": stat("flat_fire", 1, "fire"),
    "c": stat("flat_phys", 1.5, "fire"),
    "d": stat("armour", 0, "ar"),
}
BASE = {"query": {"filters": {"req_filters": {"filters": {"lvl": {"max": 50}}}}}, "sort": {"price": "asc"}}
PAIR = {"name": "混合", "ids": ("a", "b"), "sort": "", "loose": False}
PLAN = {"rows": [PAIR], "stats": STATS, "limit": 3, "warning": ""}
GOOD = {"listing_id": "new", "price_ex": 12, "quality": 60}


class PlannerTests(unittest.TestCase):
    def setUp(self):
        pause = patch.object(planner.time, "sleep")
        pause.start()
        self.addCleanup(pause.stop)

    def run_pages(self, *pages):
        self.fetch = Mock(side_effect=pages)
        return planner.explore(BASE, PLAN, self.fetch, 20, "balanced", {"excluded"}, 40)

    def test_depth_increases_shared_and_single_slot_search(self):
        for count, expected in [(1, (5, 12)), (8, (18, 42))]:
            entries = [dict(slot=f"珠宝(孔{n})") for n in range(count)]
            for depth, limit in zip(("low", "high"), expected):
                plans = planner.prepare(entries, {"item_stats": STATS, "search_depth": depth}, "", 20)
                shared = next(iter(plans.values()))["shared"]
                self.assertEqual(sum(p["limit"] for p in plans.values()) + shared["remaining"], limit)

    def test_legal_pools_and_budget(self):
        entries = [{"slot": f"珠宝(孔{n})"} for n in range(5)]
        plans = planner.prepare(entries, {"item_stats": STATS}, "", 20)
        self.assertEqual(len(plans), 5)
        self.assertLessEqual(sum(p["limit"] for p in plans.values()), 18)
        for p in plans.values():
            for r in p["rows"]:
                self.assertNotIn("d", r["ids"])
                self.assertFalse({"b", "c"}.issubset(r["ids"]))
                self.assertLessEqual(len(r["ids"]), 2)

    def test_hit_does_not_stop_search_and_empty_pair_drops_weaker(self):
        old = dict(GOOD, listing_id="old", quality=41)
        result = self.run_pages(
            {"total": 1, "listings": [old]},
            {"total": 0, "listings": []},
            {"total": 3, "listings": [old, GOOD, dict(GOOD, listing_id="excluded")]},
        )
        self.assertEqual(result["listings"], [old, GOOD])
        self.assertEqual(result["exploration"]["improvements"], 2)
        q = self.fetch.call_args.args[0]["query"]
        self.assertEqual([f["id"] for f in q["stats"][0]["filters"]], ["a"])
        self.assertEqual(q["filters"]["req_filters"], BASE["query"]["filters"]["req_filters"])
        self.assertNotIn("trade_filters", BASE["query"]["filters"])
        self.assertEqual(q["filters"]["trade_filters"]["filters"]["price"], {"max": 20})

    def test_crowded_and_partial_failure(self):
        result = self.run_pages(
            {"total": 0, "listings": []},
            {"total": 120, "listings": [GOOD]},
            {"total": None, "listings": []},
        )
        self.assertEqual(result["listings"], [GOOD])
        self.assertTrue(result["exploration"]["partial"])
        self.assertEqual(
            self.fetch.call_args.args[0]["query"]["stats"][0]["filters"][0]["value"]["min"], 82
        )

    def test_pob_probes_keep_implicit_and_replace_explicit(self):
        xml = """<PathOfBuilding><Build/><Items><ItemSet id="1"><Slot name="Gloves" itemId="1"/></ItemSet>
<Item id="1">Rarity: RARE
Test
Grand Bracers
Implicits: 1
implicit
old roll</Item></Items></PathOfBuilding>"""

        def measure(xml, scenarios, **kwargs):
            self.assertTrue(all("old roll" not in s["xml"] and "implicit" in s["xml"] for s in scenarios))
            return {
                "ok": True,
                "batch": {
                    s["id"]: {
                        "main_skill": "Test",
                        "dps_after": 100 + 10 * s["xml"].count("Line"),
                        "ehp_after": 100,
                    }
                    for s in scenarios
                },
            }

        with (
            patch.object(planner, "mod", return_value="Line"),
            patch.object(planner.evidence, "batch", side_effect=measure),
        ):
            plan = planner.prepare([{"slot": "手套"}], {"item_stats": STATS}, xml, 20)["手套"]
        self.assertTrue(any(r.get("gain") == [20, 0] for r in plan["rows"]))
        self.assertIn("old roll", xml)

    def test_order_weapon_alternate_axes_keep_level_and_metric(self):
        spec = {
            "category": "匕首",
            "level": 50,
            "base": "",
            "metric": "pdps",
            "minimum": 280,
            "budget_e": 100,
        }
        with (
            patch.object(expert.sl, "_load_vault_config", return_value={"poe_cn": {"cookie": "test"}}),
            patch.object(
                expert, "_fetch_and_pareto_prune", return_value={"total": 22, "listings": []}
            ) as scan,
        ):
            weapons.scan(
                spec,
                entry={"slot": "主手武器"},
                profile={"stat_weights": {"attack_speed": 1, "crit_chance": 2}},
                market=("test", {"divine": 100}, 100),
            )
        requests = [c.args[0] for c in scan.call_args_list]
        self.assertIn({"aps": "desc"}, [r["sort"] for r in requests])
        self.assertIn({"crit": "desc"}, [r["sort"] for r in requests])
        for r in requests:
            f = r["query"]["filters"]
            self.assertEqual(f["req_filters"]["filters"]["lvl"]["max"], 50)
            self.assertEqual(f["equipment_filters"]["filters"]["pdps"]["min"], 280)
