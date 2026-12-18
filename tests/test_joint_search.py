import unittest
from unittest.mock import patch

import p2f_joint_search as search
import p2f_search_planner as planner


class Resources(unittest.TestCase):
    def test_boot_retry_preserves_resistance_repair_until_relaxed(self):
        b = dict(slot="鞋子", entry=dict(slot="鞋子", rarity="rare"), lock=None,
                 query={"query":{}}, options={"":dict(own=dict(fire=19), mods=["移动速度提高 35%"])})
        s = dict(bundles=[b],profile={},paid={},excluded=[],prior=0,retired=[],budget=500)
        before = dict(metrics=dict(EffectiveMovementSpeedMod=1.325),resTotal=[72,80,80])
        after = dict(metrics=dict(EffectiveMovementSpeedMod=1.277),resTotal=[75,80,80])
        plans = [dict(pob=dict(before=before,after=after))]
        stats = {"explicit.speed":dict(text="移动速度提高 #%",key="boots_ms",roll=35,side="前缀"),
                 "explicit.fire":dict(text="火焰抗性 +#%",key="resists",roll=40,side="后缀")}
        with patch.object(planner.pools,"for_item",return_value=dict(item_stats=stats)):
            def filters(relax):
                query = next(q["query"] for _,k,q in search.feedback_routes(s,plans,relax=relax) if k=="boots_ms")
                return {r["id"]:r["value"]["min"] for r in query["stats"][0]["filters"]}
            self.assertEqual(filters(False),{"explicit.speed":35,"explicit.fire":22})
            self.assertEqual(list(filters(True)),["explicit.speed"])
            b["entry"]["max_affixes"] = 1
            self.assertEqual(list(filters(False)),["explicit.speed"])


    def test_only_shared_points_and_affordable_sockets(self):
        pool = {
            "nodes": {"str": [1]},
            "moves": {"strdex": {"dps": 0, "ehp": 0}, "strint": {"dps": 0, "ehp": 0}},
            "skills": {"str": 10, "dex": 10, "int": 10},
            "spirit": -13,
        }
        ctx = {"attr_pool": pool, "rates": {"fire_rune": 1, "cold_rune": 2}}
        base = {"str": 15, "dex": 5, "int": 5, "fire": 61, "cold": 61}
        current = {"鞋子": {"holes": 1}, "头盔": {"sockets": 1, "rune_mods": ["used"]}}
        available, req, cost = search.resources(ctx, current, base, 10)
        self.assertEqual((available["fire"], available["cold"], cost), (75, 61, 1))
        self.assertEqual((available["str"], available["dex"] + available["int"]), (10, 15))
        self.assertEqual(req["spirit"], 13)
        self.assertEqual(search.resources(ctx, current, base, 0)[2], 0)
        self.assertEqual(base["str"], 15)

    def test_measured_feedback_and_remaining_cash(self):
        after = {
            "metrics": {"SpiritUnreserved": -8, "HitChance": 94, "ChaosResist": 42},
            "attributes": {"Int": 42, "ReqInt": 58},
            "resTotal": [75, 66, 88],
        }
        before = {"metrics": {"ChaosResist": 46}}
        self.assertEqual(
            search.deficits(before, after), {"spirit": 8, "accuracy": 6, "chaos": 4, "cold": 9, "int": 16}
        )
        b = {
            "entry": {"slot": "项链", "rarity": "rare"},
            "slot": "项链",
            "query": {"query": {}},
            "options": {"": {"own": {}}},
            "lock": None,
        }
        s = {
            "bundles": [b, dict(b, lock="")],
            "profile": {},
            "paid": {"x": 30},
            "retired": [],
            "prior": 10,
            "budget": 90,
            "excluded": [],
        }
        stats = {"explicit.int": {"text": "智慧", "key": "int_stack", "roll": 30}}
        with patch.object(planner.pools, "for_item", return_value={"item_stats": stats}):
            routes = search.feedback_routes(s, [{"pob": {"before": before, "after": after}}])
        self.assertEqual(len(routes), 1)
        i, key, q = routes[0]
        self.assertEqual((i, key), (0, "int"))
        self.assertEqual(q["query"]["stats"][0]["filters"][0]["value"]["min"], 16)
        self.assertEqual(q["query"]["filters"]["trade_filters"]["filters"]["price"]["max"], 5)

    def test_existing_price_ceiling_and_no_overlap(self):
        trade = {"price": {"max": 85}}
        raw = {"query": {"filters": {"trade_filters": {"filters": trade}}}}
        q = planner.query(raw, {"name": "需求", "sort": "", "ids": (), "reserve": 25}, {}, 100)
        self.assertEqual(q["query"]["filters"]["trade_filters"]["filters"]["price"]["max"], 75)
        self.assertEqual(trade["price"]["max"], 85)

    def test_paid_mechanism_replacement_even_to_keep(self):
        b = {
            "slot": "手套",
            "lock": "paid",
            "options": {
                "": {},
                "paid": {
                    "rarity": "unique",
                    "name": "item",
                    "mods": ["Grants Skill: Charge", "Leech 7% of Physical Attack Damage as Mana"],
                },
            },
        }
        self.assertEqual(len(search.mechanisms({"bundles": [b]}, {"ids": [""]})), 3)
        self.assertEqual(search.mechanisms({"bundles": [b]}, {"ids": ["paid"]}), [])

    def test_fork_loss_is_not_silent(self):
        b = {
            "slot": "头盔",
            "lock": None,
            "options": {"": {"mods": ["[符文]Projectiles have 15% chance to Fork"]}, "new": {}},
        }
        issues = search.mechanism_review({"bundles": [b]}, {"ids": ["new"]})
        self.assertEqual(issues[0]["tier"], "coverage")
        self.assertIn("分裂", issues[0]["message"])

    def test_reservation_pair_requires_combined_native_validation(self):
        xml = (
            '<PathOfBuilding><Build mainSocketGroup="1"/><Skills>'
            + "".join(
                f'<Skill enabled="true"><Gem nameSpec="{name}"/></Skill>' for name in ("main", "a", "b")
            )
            + "</Skills></PathOfBuilding>"
        )

        def batch(source, scenes, **kwargs):
            result = {}
            for scene in scenes:
                self.assertNotIn('<Skill enabled="false"><Gem nameSpec="main"', scene["xml"])
                count = scene["xml"].count('enabled="false"')
                result[scene["id"]] = {
                    "main_skill": "main",
                    "dps_after": 100,
                    "ehp_after": 100,
                    "stats": {"SpiritUnreserved": 30 * count - 55},
                }
            return {"ok": True, "batch": result}

        with patch.object(search.evidence, "batch", side_effect=batch) as trial:
            best = search.spirit_review(xml)[0]
        self.assertEqual(trial.call_count, 2)
        self.assertEqual(best["groups"], [2, 3])
        self.assertEqual(best["remaining"], 5)

    def test_post_purchase_failures_are_not_baseline_shortfalls(self):
        from procurement_pair_benchmark import failed_requirements

        panel = dict(gaps={"Str": 0, "ColdResist": 2}, spirit=-1)
        self.assertEqual(failed_requirements(panel), ["ColdResist", "spirit"])
        panel["gaps"]["ColdResist"] = 0
        self.assertEqual(failed_requirements(dict(panel, spirit=None)), ["unknown_spirit"])
        self.assertEqual(failed_requirements(dict(panel, spirit=0)), [])

    def test_entry_band_only_counts_verified_buyers(self):
        from procurement_stage_audit import buyer_band, summarize

        self.assertEqual([buyer_band(n) for n in (64, 65, 75, 76, 84, 85)], [
            "under_65", "entry_65_75", "entry_65_75", "transition_76_84",
            "transition_76_84", "advanced_85_plus",
        ])
        for bad in (None, True, 0, 101):
            with self.assertRaises(ValueError):
                buyer_band(bad)
        rows = {
            n: dict(band=buyer_band(n), supplemental=n == 72, upgrades=int(n != 65),
                    low_budget_upgrades=int(n != 65), low_budget_unresolved=2, low_budget_repair_cases=1)
            for n in (65, 72, 98)
        }
        entry = summarize(rows)["entry_65_75"]
        self.assertEqual(entry, dict(verified=1, wins=0, low_budget_wins=0,
                                     low_budget_cases=6, low_budget_unresolved=2, low_budget_repair_cases=1))

    def test_incomplete_grid_and_unexplained_results_are_rejected(self):
        from procurement_stage_audit import GRID, inspect

        row = {
            "cases": [
                {"budget": n, "goal": goal, "status": "unresolved", "reason": "shortfall"}
                for n, goal in GRID
            ]
        }
        with self.assertRaisesRegex(ValueError, "preview"):
            inspect(dict(row, quest_preview={}), 100)
        self.assertEqual(inspect(row, 100)["upgrades"], 0)
        self.assertEqual(inspect(row, 100)["low_budget_unresolved"], 6)
        for c in row["cases"]:
            c["repairs"] = 3
        self.assertEqual(inspect(row, 100)["low_budget_repair_cases"], 6)
        row["cases"][0].pop("reason")
        with self.assertRaisesRegex(ValueError, "unexplained"):
            inspect(row, 100)
        row["cases"].pop()
        with self.assertRaisesRegex(ValueError, "incomplete"):
            inspect(row, 100)

    def test_balanced_prefers_a_net_improvement_on_both_axes(self):
        from p2f_weapon_market import pob_choice

        before = {"main_skill": "Ice Shot", "dps_after": 100, "ehp_after": 100}

        def plan(d, e, c):
            after = dict(before, dps_after=d, ehp_after=e)
            return {"total": c, "pob": {"before": before, "after": after}}

        compromise = plan(97.8, 116.9, 10418)
        strict = plan(102, 108.4, 7078)
        self.assertIs(pob_choice([compromise, strict], "balanced", 16700), strict)
