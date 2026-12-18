import unittest
from unittest.mock import patch

import procurement_benchmark as bench


class ProcurementAuditTests(unittest.TestCase):
    def test_no_fallback_dps_credit(self):
        xml = """<PathOfBuilding><Build mainSocketGroup="1"/><Skills><Skill>
        <Gem nameSpec="Summon Spectre"/><Gem nameSpec="Support" skillId="SupportBoost"/>
        </Skill></Skills></PathOfBuilding>"""
        self.assertFalse(bench.skill_check(xml, "Raise Shield"))
        self.assertFalse(bench.skill_check(xml, "Support"))
        self.assertTrue(bench.skill_check(xml, "Summon Spectre"))
        self.assertFalse(
            bench.skill_check(xml.replace("<Skill>", '<Skill enabled="false">'), "Summon Spectre")
        )

    def test_exhaustive_oracle_forbids_self_equipping_and_double_spending(self):
        def offer(price, strength, need):
            return {
                "price_ex": price,
                "own": {**dict.fromkeys(bench.ATTR + bench.RES, 0), "str": strength},
                "req": {"req_str": need},
            }

        state = {
            "bundles": [
                {"lock": None, "options": {"g": offer(1, 20, 60)}},
                {
                    "lock": None,
                    "options": {"g": offer(1, 20, 0), "r": offer(2, 10, 0), "bad": offer(1, 0, 0)},
                },
            ],
            "base": {**dict.fromkeys(bench.RES, 75), **dict.fromkeys(bench.ATTR, 50)},
            "budget": 30,
            "excluded": [],
            "level": 70,
        }
        self.assertEqual(bench.oracle(state), {("g", "r"): 30})
        state["budget"] = 29
        self.assertFalse(bench.oracle(state))
        state["budget"] = 30
        state["excluded"] = ["r"]
        self.assertFalse(bench.oracle(state))

    def test_solver_and_reference_including_missing_purchase(self):
        pool = {
            k: {
                "listing_id": k,
                "live_display_name": k,
                "price_ex": i + 1,
                "quality": 20,
                "mods": [],
                "live_reqs": {},
            }
            for i, k in enumerate("abc")
        }
        record = {"depth": "low", "slots": {"手套": {"ids": ["a"]}, "左戒": {"ids": ["b", "c"]}}}
        with patch.object(bench.panel.sl, "_load_requirements_index", return_value={}):
            cases = bench.cases(record, pool, 90, 334)
        self.assertTrue(all(r["ok"] for r in cases))
        self.assertEqual(next(r["actual"] for r in cases if r["name"] == "locked_missing"), 40)
