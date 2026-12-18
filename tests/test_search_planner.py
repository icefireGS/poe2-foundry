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

    def test_current_character_accuracy_and_leech_are_searched_together(self):
        e = {"slot": "右戒", "rarity": "rare"}
        profile = {
            "stat_weights": {"flat_fire": 2.0, "accuracy": 0},
            "marginal": {"gains": {"accuracy": {"dps": 3.6}, "flat_fire": {"dps": 1}}},
        }
        planner.pools.assign(profile, planner.pools.collect([e]))
        stats = planner.pools.for_item(profile, e)["item_stats"]
        for leech in (
            "Leech 7.31% of Physical Attack Damage as Life",
            "物理攻击伤害的 7.31% 转化为生命偷取",
        ):
            worn = {"mods": ["+124 生命上限", leech], "own": {"int": 24}}
            routes = planner.continuity_routes(e, stats, worn, profile)
            self.assertEqual(len(routes), 3)
            first = routes[0]
            self.assertTrue(planner.rules.fits(first["ids"], stats, first["caps"]))
            mins = {stats[k]["key"]: v for k, v in first["minimums"].items()}
            self.assertEqual(mins["life"], 124)
            self.assertEqual(mins["int_stack"], 24)
            self.assertGreater(mins["accuracy"], 0)
            self.assertTrue(any(stats[k]["text"].endswith("生命偷取") for k in first["ids"]))
            self.assertFalse(any(stats[k]["text"].endswith("魔力偷取") for k in first["ids"]))
        self.assertFalse(
            planner.continuity_routes(e, stats, {"mods": ["每击中一名敌人获得 6 点生命"]}, profile)
        )

    def test_leech_ring_can_cover_chaos_with_implicit_and_suffix(self):
        entry = {"slot": "右戒", "rarity": "rare"}
        profile = {"stat_weights": {"accuracy": 2}}
        planner.pools.assign(profile, planner.pools.collect([entry]))
        stats = planner.pools.for_item(profile, entry)["item_stats"]
        old = {
            "mods": ["Leech 6% of Physical Attack Damage as Mana", "+124 to maximum Life"],
            "own": {"chaos": 25},
        }
        routes = planner.continuity_routes(entry, stats, old, profile)
        filters = planner.query(BASE, routes[0], stats, 100)["query"]["stats"][0]["filters"]
        self.assertIn({"id": "pseudo.pseudo_total_chaos_resistance", "value": {"min": 25}}, filters)
        self.assertTrue(any(stats[i]["text"].endswith("魔力偷取") for i in routes[0]["ids"]))
        self.assertTrue(
            any(
                not r.get("totals") and all(stats[i]["key"] != "chaos_res" for i in r["ids"])
                for r in routes[:3]
            )
        )

    def test_boot_armour_and_speed_require_same_item(self):
        e = {"slot": "鞋子"}
        profile = {"stat_weights": {"armour_to_ele": 1}}
        planner.pools.assign(profile, planner.pools.collect([e]))
        stats = planner.pools.for_item(profile, e)["item_stats"]
        worn = {
            "mods": [
                "[渎灵]30% increased Movement Speed",
                "+42% of Armour also applies to Elemental Damage",
            ]
        }
        routes = planner.continuity_routes(e, stats, worn, profile)
        self.assertEqual(routes[0]["sort"], "ar")
        self.assertEqual(set(routes[0]["minimums"].values()), {30, 42})
        self.assertFalse(planner.continuity_routes(dict(e, rarity="unique"), stats, worn, profile))

    def test_replacement_search_uses_real_deficit_and_preserves_speed(self):
        stats = {
            "speed": dict(stat("boots_ms", 1, "speed"), roll=35),
            "fire": dict(stat("resists", 1, "fire"), text="火焰抗性 +40%", roll=40),
            "cold": dict(stat("resists", 1, "cold"), text="冰霜抗性 +40%", roll=40),
        }
        worn = {
            "mods": ["[渎灵]30% increased Movement Speed", "[符文]5% increased Movement Speed"],
            "own": {"fire": 30, "cold": 30},
        }
        state = {"base": {"fire": 85, "cold": 140}, "worn": {"鞋子": worn}}
        plan = planner.prepare([{"slot": "鞋子"}], {"item_stats": stats}, "", 20, state)["鞋子"]
        route = plan["rows"][0]
        self.assertEqual(route["minimums"], {"speed": 30, "fire": 20})
        payload = planner.query(BASE, route, stats, 20)
        self.assertEqual(
            payload["query"]["filters"]["req_filters"], BASE["query"]["filters"]["req_filters"]
        )
        self.assertEqual(payload["query"]["stats"][0]["filters"][0]["value"]["min"], 30)
        self.assertNotIn("stats", BASE["query"])
        state["bundles"] = [{"slot": "腰带", "lock": "b", "options": {"b": {"delta": {"fire": 25}}}}]
        refreshed = planner.prepare([{"slot": "鞋子"}], {"item_stats": stats}, "", 20, state)["鞋子"]
        self.assertEqual(refreshed["rows"][0]["minimums"], {"speed": 30})

    def test_replacement_does_not_override_preferences_or_unique(self):
        stats = {
            "skill": dict(stat("plus_melee_lv", 2, "level"), roll=3),
            "spirit": dict(stat("spirit", 1, "resource"), roll=50, minimum=45, remaining=1),
            "other": dict(stat("flat_fire", 1, "level"), roll=40),
        }
        worn = {"mods": ["所有近战技能等级 +2", "+35 精魂"]}
        for rarity in ("rare", "unique"):
            route = planner.replacement_route(
                {"slot": "项链", "rarity": rarity}, stats, worn, {}, {}, "balanced"
            )
            if rarity == "unique":
                self.assertIsNone(route)
            else:
                self.assertEqual(route["minimums"], {"skill": 2, "spirit": 45})

    def test_replacement_search_falls_back_and_reserves_regular_probes(self):
        route = dict(PAIR, name="现穿与缺口", minimums={"a": 70, "b": 30})
        pages = [
            {"total": 1, "listings": [GOOD]},
            {"total": 0, "listings": []},
            {"total": 1, "listings": [dict(GOOD, listing_id="cheap", quality=80)]},
        ]
        fetch = Mock(side_effect=pages)
        result = planner.explore(BASE, dict(PLAN, rows=[route]), fetch, 20, "balanced", set(), 40)
        self.assertEqual(fetch.call_count, 3)
        self.assertEqual(
            fetch.call_args.args[0]["query"]["stats"][0]["filters"], [{"id": "a", "value": {"min": 70}}]
        )
        base, extra = planner.probe_order((o["listing_id"], o) for o in result["listings"])
        self.assertEqual((base[0][0], extra[0][0]), ("new", "cheap"))

    def test_depth_increases_shared_and_single_slot_search(self):
        for count, expected in [(1, (5, 12)), (8, (18, 42))]:
            entries = [{"slot": f"珠宝(孔{n})"} for n in range(count)]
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
