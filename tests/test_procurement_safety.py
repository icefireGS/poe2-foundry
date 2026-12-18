import unittest
from unittest.mock import patch

import p2f_purchase_evidence as evidence
import p2f_purchase_panel as panel
import p2f_search_planner as planner


class ProcurementSafetyTests(unittest.TestCase):
    def test_local_requirement_goes_on_the_item(self):
        item = {"mods": ["属性需求降低 15%"]}
        self.assertEqual(panel.translated(item), ["15% reduced Attribute Requirements"])
        self.assertFalse(panel.affixes.item_records(item)[0].lines)

    def test_invalid_group_cannot_supply_damage(self):
        xml = '<PathOfBuilding><Build mainSocketGroup="1"/><Skills><Skill><Gem nameSpec="Arc"/><Gem nameSpec="Support" gemId="Metadata/Items/Gems/SupportGemTest"/></Skill></Skills></PathOfBuilding>'
        with patch(
            "p2f_pob_calc.batch_what_if_pob_xml",
            return_value={
                "ok": True,
                "batch": {
                    "a": {"main_skill": "Thorns", "dps_after": 20, "ehp_after": 50}
                },
            },
        ) as call:
            row = evidence.batch(xml, [{"id": "a", "xml": xml}])["batch"]["a"]
        self.assertIn('p2fActiveGem="arc"', call.call_args.args[1][0]["xml"])
        self.assertEqual(call.call_args.kwargs["main_skill_group"], 1)
        self.assertEqual(row["unverified_skill"], "thorns")
        self.assertIsNone(row["dps_after"])
        self.assertIsNone(evidence.gain(row, row))

    def test_keep_without_overriding_a_required_purchase(self):
        state = {
            "goal": "balanced",
            "bundles": [{"lock": None, "required": False}],
            "notice": "",
        }

        def option(key, cost, dps, ehp):
            return {
                "ids": [key],
                "total": cost,
                "pob": {
                    "after": {"main_skill": "Arc", "dps_after": dps, "ehp_after": ehp}
                },
            }

        keep = option("", 0, 100, 100)
        buy = option("buy", 100, 90, 99)
        self.assertIs(panel.prefer_worn(state, buy, [buy, keep]), keep)
        state["bundles"][0]["required"] = True
        self.assertIs(panel.prefer_worn(state, buy, [buy, keep]), buy)

    def test_estimated_cap_cannot_hide_pob_shortfall(self):
        p = {"stats": {"fire": 75}, "pob": {"after": {"resTotal": [47, 75, 75]}}}
        self.assertTrue(panel.needs.verify({}, p))
        self.assertFalse(panel.needs.verify({"manualRes": {"fire": 86}}, p))
        self.assertFalse(panel.needs.verify({"jewels_only": True}, p))

    def test_coverage_probe_uses_only_available_suffixes(self):
        from procurement_full_benchmark import coverage_queries

        raw = {"query": {"filters": {"level": 90}}}
        stats = {
            "a": {"key": "resists", "text": "火焰抗性 +35%"},
            "b": {"key": "resists", "text": "闪电抗性 +35%"},
            "c": {"key": "dex_stack", "text": "+25 敏捷"},
        }
        dual, mixed = coverage_queries(raw, stats)
        self.assertEqual(dual["query"]["stats"][0]["value"]["min"], 2)
        self.assertEqual([v["value"]["min"] for v in mixed["query"]["stats"]], [1, 1])
        self.assertEqual(mixed["query"]["stats"][1]["filters"][0]["id"], "c")
        self.assertNotIn("stats", raw["query"])
        self.assertFalse(list(coverage_queries(raw, {"a": stats["a"]})))

    def test_high_runs_all_low_routes_before_additions(self):
        def route(key):
            return {"name": key, "ids": [key], "loose": False, "sort": ""}

        stats = {i: {"text": i, "roll": 10, "key": "life", "weight": 1} for i in "abcd"}
        low = {
            "rows": [route("a"), route("b")],
            "limit": 2,
            "warning": "",
            "stats": stats,
        }
        high = dict(
            low,
            rows=[route("c"), route("d")],
            limit=4,
            standard=low,
            stats={i: stats[i] for i in "cd"},
        )

        low["stats"] = {i: stats[i] for i in "ab"}

        def fetch(payload):
            groups = payload["query"].get("stats")
            sid = groups[0]["filters"][0]["id"] if groups else "base"
            return {
                "total": 1,
                "listings": [{"listing_id": sid, "price_ex": 1, "quality": 1}],
            }

        with patch.object(planner.time, "sleep"):
            result = planner.explore(
                {"query": {}}, high, fetch, 10, "balanced", set(), 0
            )
        self.assertEqual(
            [x["listing_id"] for x in result["listings"]], ["base", "a", "b", "c", "d"]
        )

    def test_repair_once_and_recheck_without_persisting(self):
        state = {
            "extra": {"dex": 157},
            "tree_context": {"seed": {"node_ids": [1]}},
            "bundles": [],
            "notice": "",
            "goal": "cost",
        }
        first = {
            "ids": [],
            "stats": {"dex": 165},
            "changes": [],
            "extra": 0,
            "deferred": [],
        }
        second = dict(first, stats={"dex": 180})

        def measured(dex):
            return {
                "before": {},
                "after": {
                    "attributes": {
                        "Str": 50,
                        "Dex": dex,
                        "Int": 30,
                        "ReqStr": 40,
                        "ReqDex": 163,
                        "ReqInt": 20,
                    }
                },
            }

        for value in (162, 164):
            with (
                patch.object(
                    panel, "simulate", side_effect=[measured(157), measured(value)]
                ) as sim,
                patch.object(panel, "solve", return_value=second) as solve,
                patch.object(panel, "add_bonus"),
            ):
                result = panel.verified_plan(state, first)
                self.assertIs(result, second if value == 164 else None)
                self.assertEqual(sim.call_count, 2)
                self.assertEqual(solve.call_count, 1)
                self.assertEqual(solve.call_args.args[0]["extra"]["dex"], 171)
                self.assertEqual(state["extra"]["dex"], 157)

    def test_coverage_does_not_touch_locked_items_or_change_filters(self):
        stats = {
            "a": {"key": "resists", "text": "火焰抗性 +35%"},
            "b": {"key": "resists", "text": "闪电抗性 +35%"},
            "c": {"key": "int_stack", "text": "+26 智慧"},
        }
        raw = {"query": {"filters": {"level": 90}, "stats": [{"type": "and"}]}}
        bundle = {
            "entry": {"rarity": "rare"},
            "slot": "左戒",
            "lock": None,
            "query": raw,
            "options": {},
        }
        s = {
            "profile": {"item_stats": stats},
            "bundles": [
                dict(bundle, lock="paid"),
                dict(bundle, lock=""),
                bundle,
                dict(bundle, entry={"rarity": "unique"}),
                dict(bundle, slot="主手武器"),
            ],
            "notice": "",
        }
        with (
            patch.object(panel, "refill") as refill,
            patch.object(panel, "solve", return_value={"ids": ["ok"]}),
        ):
            self.assertTrue(panel.expand_coverage(s))
            self.assertEqual(refill.call_count, 2)
            for call in refill.call_args_list:
                self.assertEqual(call.args[1], [2])
                self.assertEqual(call.args[2]["query"]["filters"], {"level": 90})
        self.assertEqual(raw["query"]["stats"], [{"type": "and"}])

    def test_alternate_pair_shortfall_cannot_use_main_weapon(self):
        def hand(slot, intelligence):
            return {
                "slot": slot,
                "options": {"k": {"own": {"str": 0, "dex": 0, "int": intelligence}}},
            }

        s = {
            "bundles": [
                hand("主手武器", 17),
                hand("武器组2副手", 11),
                hand("武器组3主手", 50),
            ]
        }
        plan = {"stats": {"str": 273, "dex": 181, "int": 80}, "ids": ["k"] * 3}
        observed = {
            "P2FWeaponSet": 2,
            "Str": 273,
            "Dex": 181,
            "Int": 63,
            "ReqStr": 249,
            "ReqDex": 177,
            "ReqInt": 80,
        }
        fix = panel.attributes.retry_state(s, plan, observed)
        self.assertEqual(
            fix["_measured_pair"], (2, {"str": 249, "dex": 177, "int": 91})
        )
        self.assertNotIn("_measured_pair", s)

    def test_coverage_stops_at_first_feasible_batch(self):
        state = {"profile": {"search_depth": "low"}, "notice": ""}
        with (
            patch.object(planner, "coverage_routes", return_value=[(0, {})] * 20),
            patch.object(panel, "refill") as refill,
            patch.object(panel, "solve", return_value={"ids": ["ok"]}),
        ):
            self.assertTrue(panel.expand_coverage(state))
            self.assertEqual(refill.call_count, panel.depth.LOW.per_slot)

    def test_gain_requires_same_effective_weapon_set(self):
        ref = {
            "main_skill": "Ice Shot",
            "dps_after": 100,
            "ehp_after": 200,
            "stats": {"P2FWeaponSet": 1},
        }
        self.assertIsNone(evidence.gain(ref, dict(ref, stats={"P2FWeaponSet": 2})))
        self.assertEqual(evidence.gain(ref, ref), (0, 0))
