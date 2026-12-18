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
