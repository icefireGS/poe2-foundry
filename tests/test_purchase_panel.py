import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import p2f_purchase_panel as panel
from p2f_purchase_solver import solve


def gear(key, price, strength=0, quality=50, need=0, **kwargs):
    return dict(
        listing_id=key,
        live_display_name=key,
        price_ex=price,
        quality=quality,
        mods=[f"+{strength} 力量"] if strength else [],
        live_reqs={"req_str": need},
        **kwargs,
    )


def bundle(slot, *items):
    return {
        "slot_key": slot,
        "entry": {"name": slot, "slot": slot},
        "options": [{}, *items],
        "query": {"query": {}},
    }


class DemandTests(unittest.TestCase):
    def test_generic_jewels_use_actual_slots_once(self):
        worn = {"珠宝(孔1)":dict(rarity="unique"), "珠宝(孔2)":dict(rarity="rare"),
                "珠宝(武器宝石孔)":dict(rarity="rare")}
        generic = dict(slot="珠宝", name="红玉")
        exact = dict(slot="珠宝(孔2)", name="蓝玉")
        rows = panel.restrict([generic,exact], {"slots":worn}, ["珠宝"])
        self.assertCountEqual([e["slot"] for e in rows],["珠宝(孔2)", "珠宝(武器宝石孔)"])
        self.assertIn(exact, rows)
        self.assertEqual(panel.restrict([generic], {"slots":{}}, ["珠宝"]), [])
        legacy = dict(slot="珠宝", entry=generic, lock=None, query={"query":{}})
        state = dict(bundles=[legacy]+[dict(slot=k,lock="",options={"":dict(v,worn_jewel=True)})
                                     for k,v in worn.items()])
        panel.repair_generic_jewels(state)
        self.assertEqual([b["lock"] for b in state["bundles"]],["",None,None])

    def test_ring_control_keeps_paid_and_tests_zero_gap(self):
        zero = dict(delta=dict.fromkeys(panel.RES,0), mods=[])
        flat = dict(zero, mods=["攻击附加 26 - 43 基础火焰伤害"],price_ex=175)
        state = dict(goal="offense", budget=30000, paid={"paid":100}, excluded=[],
                     base=dict.fromkeys(panel.RES,75),
                     bundles=[dict(slot=slot, lock=lock, required=False, options={"":zero,k:o})
                              for slot,lock,k,o in [("头盔",None,"helm",zero),
                                  ("手套","paid","paid",zero),("左戒",None,"ring",flat)]])
        plans = [dict(ids=["helm","paid","ring"])]
        def solve_fixed(s):
            return dict(ids=[b["lock"] for b in s["bundles"]],res_gaps={},deferred=[])
        with patch.object(panel,"solve",side_effect=solve_fixed):
            panel.rune_ring_trials(state, plans)
        self.assertEqual(plans[1]["ids"], ["","paid","ring"])

    def test_preference_pools_and_locked_deficits_recompute(self):
        entries = [dict(slot=k, rarity="rare") for k in ("项链", "胸甲", "手套", "珠宝1", "左戒")]
        rows = panel.prefs.validate([dict(id=panel.prefs.search(k)[0]["id"])
                                     for k in ("精魂", "近战 技能等级", "生命上限")], panel.SCOPE_SLOTS)
        spirit, melee, life = [r["id"] for r in rows]
        pools = panel.pe.affix_pools
        data = pools.with_demand(pools.collect(entries), dict(preferences=rows))
        self.assertIn("项链", data["demand"]["preferences"][0]["categories"])
        profile = dict(stat_weights={"spirit": 0, "life": 1, "plus_melee_lv": 1})
        pools.assign(profile, data)

        def update(prefs, locks):
            panel.analyze_demand(profile, entries, prefs, {"spirit": 130}, {"精魂": 100}, {}, {}, locks)
            return profile["purchase_bias"]

        bias = update(rows, {})
        self.assertEqual(set(bias["项链"]), {spirit, melee, life})
        self.assertEqual(set(bias["胸甲"]), {spirit, life})
        self.assertEqual(set(bias["手套"]), {melee, life})
        self.assertEqual(set(bias["左戒"]), {life})
        self.assertNotIn("珠宝1", bias)
        restricted = update([dict(rows[1], min=3)], {})
        self.assertNotIn(melee, restricted.get("手套", {}))
        self.assertIn(melee, restricted["项链"])
        self.assertEqual(bias, update(rows, {}))
        local = pools.for_item(profile, entries[0])
        self.assertGreater(local["item_stats"][spirit]["weight"], 3)
        self.assertEqual(update([], {})["项链"][spirit]["gap"], 30)
        locked = {"头盔": dict(mods=["+30 精魂"], mod_ids=[spirit])}
        self.assertNotIn(spirit, update(rows, locked)["项链"])
        self.assertFalse(update([], locked))
        self.assertEqual(pools.for_item(profile, entries[0])["item_stats"][spirit]["weight"], 0)


class PanelTests(unittest.TestCase):
    def test_search_depth_scope_and_reprice(self):
        self.assertEqual(panel.view({})["nextDepth"], "low")
        panel.action(dict(action="scope", slots=[], searchDepth="high"))
        state = self.start(bundle("左戒"))
        self.assertEqual(panel.view(state)["searchDepth"], "high")
        old = state["budget"]
        self.assertFalse(panel.apply_conditions(state, {}))
        self.assertTrue(panel.apply_conditions(state, {"searchDepth": "low"}))
        self.assertFalse(panel.apply_conditions(state, {"searchDepth": "low"}))
        self.assertEqual(state["budget"], old)
        self.assertEqual(panel.view(state)["nextDepth"], "high")
        with self.assertRaises(ValueError):
            panel.apply_conditions(state, {"searchDepth": "invalid"})

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        for obj, key, val in [
            (panel, "DATA", Path(tmp.name)),
            (panel, "simulate", lambda *_: {}),
            (panel.sl, "_compute_ai_tree_attr_adjustment", lambda: {}),
            (panel.sl, "_load_requirements_index", lambda: {}),
            (panel.sl, "_load_cn_stats_map", lambda: {}),
            (panel.sl, "_load_cn_items_index", lambda: {}),
            (panel.sl, "_load_vault_config", lambda: {"poe_cn": {"cookie": "test"}}),
        ]:
            p = patch.object(obj, key, val)
            p.start()
            self.addCleanup(p.stop)
        self.search = patch.object(panel.pe, "_fetch_and_pareto_prune", return_value={"total": 0})
        self.fetch = self.search.start()
        self.addCleanup(self.search.stop)
        self.char = {
            "ok": True,
            "level": 90,
            "slots": {},
            "res": {"fire": 75, "cold": 75, "light": 75, "chaos": 75},
            "attrs": {"str": 50, "dex": 50, "int": 50},
        }

    def start(self, *parts, budget=100, extra=None, required=()):
        panel.create(
            list(parts),
            self.char,
            [],
            "mid",
            budget,
            0,
            extra,
            {},
            {},
            "league",
            {},
            100,
            35,
            None,
            "test",
            [b["slot_key"] for b in parts],
            None,
            required_slots=required,
        )
        return panel.read()

    def do(self, op, i=0, amount=0):
        return panel.action({"rev": panel.read()["rev"], "action": op, "i": i, "amount": amount})

    def test_reprice_current_scope(self):
        s = self.start(bundle("左戒", gear("paid", 5)), bundle("手套", gear("old", 3)),
                       bundle("头盔", gear("helm", 2)))
        s["paid"]["paid"] = 50
        s["bundles"][0]["lock"] = "paid"
        s["bundles"][2]["lock"] = ""
        s["scope"] = ["左戒", "手套"]
        s["rawWornRes"] = {"fire": 90}
        panel.save(s)
        request = dict(action="replan", rev=s["rev"], slots=["头盔"], goal="offense",
                       searchDepth="high", allowOwned=False, allowFinishing=False,
                       allowAnoint=False, uncapped={"fire": 110})
        self.fetch.reset_mock()
        view = panel.action(request)
        self.assertTrue(self.fetch.called)
        self.assertEqual(view["planScope"], ["头盔"])
        self.assertEqual(view["spent"], 50)
        self.assertEqual(view["goalRequest"], "offense")
        self.assertEqual(view["searchDepth"], "high")
        self.assertFalse(any(view["orderOptions"].values()))
        self.assertEqual(panel.scope(), [])
        state = panel.read()
        self.assertEqual(state["resCorrection"], ["+20% to Fire Resistance"])
        self.assertEqual([b["lock"] for b in state["bundles"]], ["paid", "", None])
        self.assertNotIn("old", state["bundles"][1]["options"])
        with self.assertRaises(ValueError):
            panel.action(request)
        undone = self.do("undo", 0)
        self.assertEqual(panel.read()["bundles"][0]["lock"], "")
        self.assertEqual(undone["spent"], 0)
        panel.action(dict(request, slots=[], rev=undone["rev"], uncapped={}))
        state = panel.read()
        self.assertEqual(state["base"]["fire"], 75)
        self.assertEqual(state["resCorrection"], [])
        self.assertEqual([b["lock"] for b in state["bundles"]], [None, None, None])

    def test_unique_budget_transition_and_refresh(self):
        amulet = bundle("项链", gear("expensive", 300))
        amulet["entry"].update(name="目标项链", rarity="unique")
        def market(query, entry, *args, **kwargs):
            if entry["rarity"] == "unique":
                return dict(total=1, listings=[gear("expensive", 300)])
            self.assertEqual(query["query"]["filters"]["type_filters"]["filters"]["category"]["option"],
                             "accessory.amulet")
            self.assertNotIn("name", query["query"])
            return dict(total=1, listings=[gear("cheap", 8, strength=20)])
        self.fetch.side_effect = market
        s = self.start(amulet, budget=10, extra={"str": 65})
        self.assertEqual(s["current"]["ids"], ["cheap"])
        self.assertEqual(s["current"]["extra"], 0)
        self.assertIn("暂缓「目标项链」", panel.view(s)["notice"])
        self.assertIn("过渡方案", panel.summary(s)["status"])
        self.fetch.side_effect = None
        panel.replan(s, refresh=True)
        self.assertNotIn("cheap", s["bundles"][0]["options"])

    def test_unique_combined_cost_competes_with_rare(self):
        parts = []
        for slot in ("项链", "腰带"):
            part = bundle(slot, gear(slot, 60, strength=20, quality=90))
            part["entry"].update(rarity="unique")
            parts.append(part)
        self.fetch.side_effect = lambda q, e, *a, **kw: dict(
            total=1, listings=[gear(e["slot"]+"过渡", 10, strength=10)])
        s = self.start(*parts, budget=100, extra={"str": 80})
        self.assertEqual(self.fetch.call_count, 2)
        self.assertEqual(s["current"]["total"], 700)
        self.assertEqual(panel.view(s)["notice"].count("暂缓"), 1)

    def test_unique_no_offers_keep_worn_and_no_estimates(self):
        self.char["slots"]["腰带"] = {"name": "原腰带", "mods": []}
        belt = bundle("腰带", dict(is_transitional=True, price_ex=1, quality=100))
        belt["entry"].update(rarity="unique")
        s = self.start(belt, budget=1)
        self.assertEqual(s["current"]["ids"], [""])
        self.assertIn("保留现穿", panel.view(s)["notice"])
        self.assertFalse(s["blocked"])

    def test_missed_transition_keeps_paid_item(self):
        belt = bundle("腰带", gear("target", 500), gear("first", 5, strength=15, is_transitional=True))
        belt["entry"].update(rarity="unique")
        s = self.start(bundle("头盔", gear("locked", 10, strength=10)), belt, budget=20, extra={"str": 75})
        self.assertEqual(s["current"]["ids"], ["locked", "first"])
        self.do("buy", 0, 10)
        self.fetch.side_effect = lambda q, e, *a, **kw: dict(total=2, listings=[
            gear("first", 5, strength=15), gear("second", 7, strength=15)
        ] if e["rarity"] == "rare" else [])
        self.do("miss", 1)
        s = panel.read()
        self.assertEqual(s["current"]["ids"], ["locked", "second"])
        self.assertEqual(s["bundles"][0]["lock"], "locked")
        self.assertEqual(s["current"]["total"], 170)
        self.assertFalse(s["proposal"])

    def test_required_unique_cannot_use_transition(self):
        belt = bundle("腰带", gear("cheap", 1, is_transitional=True), gear("target", 101))
        belt["entry"].update(rarity="unique")
        s = self.start(belt, required=["腰带"])
        self.assertNotIn("cheap", s["bundles"][0]["options"])
        self.assertTrue(s["blocked"])
        self.assertTrue(all(c.args[1]["rarity"] == "unique" for c in self.fetch.call_args_list))

    def test_global_cost_allocates_spirit_and_skill_across_slots(self):
        self.char["panelStats"] = {"精魂": "100", "生命": "1000"}
        self.char["res"]["fire"] = 0
        panel.action(
            dict(
                action="scope", slots=[], goal="cost", floors=dict(spirit=150, life=1250, melee=3, fire=100)
            )
        )

        def offer(key, price, life, fire, spirit=0, skill=False):
            row = gear(key, price, quality=price)
            row["mods"] = [f"+{life} 生命上限", f"火焰抗性 +{fire}%"]
            if spirit:
                row["mods"].append(f"+{spirit} 精魂")
            if skill:
                row["mods"].append("所有近战技能等级 +3")
            return row

        with patch.object(
            panel,
            "simulate",
            return_value={
                "before": {},
                "after": {"metrics": {"Life": 1250, "Spirit": 150}, "resTotal": [100, 75, 75, 75]},
            },
        ):
            s = self.start(
                bundle("项链", offer("A", 80, 80, 20, 50, True), offer("B", 20, 100, 60, 0, True)),
                bundle("胸甲", offer("C", 10, 170, 80), offer("D", 20, 150, 40, 50)),
            )
            self.assertEqual(s["current"]["ids"], ["B", "D"])
            self.assertEqual(s["current"]["total"], 400)
            self.assertEqual(len(panel.view(s)["checks"]), 4)
            self.assertFalse(panel.read("scope").get("floors"))
            self.do("buy", 0, 20)
            self.do("miss", 1)
            s = panel.read()
            self.assertEqual(s["bundles"][0]["lock"], "B")
            self.assertEqual(s["proposal"]["ids"], ["A", "C"])

    def test_global_deltas_exclude_swap_and_count_worn_once(self):
        self.char["slots"] = {"项链": {"name": "现穿", "mods": ["+30 精魂", "所有技能等级 +1"]}}
        self.char["panelStats"] = {"精魂": "130"}
        panel.action(dict(action="scope", slots=[], goal="cost", floors={"spirit": 150, "melee": 1}))

        def item(key, price, *mods):
            return dict(gear(key, price), mods=list(mods))

        s = self.start(
            bundle("项链", item("low", 1, "+20 精魂", "所有技能等级 +1")),
            bundle("胸甲", item("ok", 10, "+20 精魂")),
            bundle("武器组2主手", item("swap", 1, "+100 精魂")),
        )
        self.assertEqual(s["proposal"]["ids"], ["", "ok", ""])
        self.assertEqual(s["proposal"]["achieved"]["spirit"], 150)
        self.assertTrue(s["blocked"])

    def test_value_mode_and_validation(self):
        for bad in ({"life": True}, {"es": -3}, {"wrong": 3}):
            with self.assertRaises(ValueError):
                panel.action(dict(action="scope", slots=[], floors=bad))
        panel.action(dict(action="scope", slots=[], goal="value"))
        s = self.start(bundle("项链", gear("cheap", 5, quality=50), gear("expensive", 90, quality=90)))
        self.assertEqual(s["current"]["ids"], ["cheap"])

    def test_weapon_floor_budget_and_replanning(self):
        from tests.test_weapon_market import offer, SPEC

        panel.action(dict(action="scope", slots=[], goal="value"))
        part = bundle(
            "主手武器",
            offer("weak", 1, "91-230", 1.75),
            offer("best", 200, "86-182", 2.11, "拆信小刀", 48),
            offer("high", 500, "113-309", 1.75),
        )
        part["entry"]["weapon"] = SPEC
        s = self.start(part, budget=800)
        self.assertEqual(s["current"]["ids"], ["best"])
        self.assertEqual(panel.view(s)["rows"][0]["weapon"]["pdps"], 282.74)
        self.do("miss")
        self.assertEqual(panel.read()["current"]["ids"], ["high"])

    def test_market_second_pass_uses_exact_missing_spirit(self):
        panel.action(dict(action="scope", slots=[], goal="cost", floors={"spirit": 160}))
        self.char["panelStats"] = {"精魂": "100"}
        neck = bundle("项链", dict(gear("35", 40), mods=["+35 精魂"]))
        chest = bundle("胸甲", dict(gear("43", 20), mods=["+43 精魂"]))

        def market(query, entry, *args, **kwargs):
            minimum = query["query"]["stats"][0]["filters"][0]["value"]["min"]
            offers = []
            if entry["slot"] == "项链" and minimum == 17:
                offers = [dict(gear("17", 3), mods=["+17 精魂"])]
            return dict(total=len(offers), listings=offers)

        self.fetch.side_effect = market
        with (
            patch.object(
                panel.needs, "matrix", return_value={"项链": {"spirit": 50}, "胸甲": {"spirit": 61}}
            ),
            patch.object(
                panel.sl, "_match_stat_id_and_val", side_effect=lambda m, *_: ("spirit", int(m.split()[0]))
            ),
        ):
            s = self.start(neck, chest)
        self.assertEqual(s["proposal"]["ids"], ["17", "43"])
        self.assertEqual(s["proposal"]["total"], 230)

    def test_market_expansion_removes_slot_specific_spirit_and_preserves_filters(self):
        panel.action(dict(action="scope", slots=[], goal="cost", floors={"spirit": 150, "melee": 3}))
        self.char["panelStats"] = {"精魂": "100"}
        neck = bundle("项链", dict(gear("both", 90), mods=["+50 精魂", "所有近战技能等级 +3"]))
        chest = bundle("胸甲")
        for part in [neck, chest]:
            part["query"]["query"].update(
                filters={"cap": 90}, stats=[{"type": "and", "filters": [{"id": "old"}]}]
            )

        def market(query, entry, *args, **kwargs):
            q = query["query"]
            self.assertEqual(q["filters"], {"cap": 90})
            mods = [f["id"] for f in q["stats"][0]["filters"]]
            offers = []
            if entry["slot"] == "项链" and mods == ["skill"]:
                offers = [dict(gear("bare", 20), mods=["所有近战技能等级 +3"])]
            if entry["slot"] == "胸甲" and mods == ["spirit"]:
                offers = [dict(gear("spirit", 20), mods=["+50 精魂"])]
            return dict(total=len(offers), listings=offers)

        self.fetch.side_effect = market
        with (
            patch.object(
                panel.needs,
                "matrix",
                return_value={"项链": {"spirit": 50, "melee": 3}, "胸甲": {"spirit": 61}},
            ),
            patch.object(
                panel.sl,
                "_match_stat_id_and_val",
                side_effect=lambda m, *_: ("skill", 3) if "近战" in m else ("spirit", 50),
            ),
        ):
            s = self.start(neck, chest)
        self.assertEqual(s["proposal"]["ids"], ["bare", "spirit"])
        self.assertLessEqual(self.fetch.call_count, 10)

    def test_optional_unique_competes_with_worn_rare_but_explicit_lock_wins(self):
        self.char["slots"]["右戒"] = {"name": "原戒", "rarity": "rare", "mods": ["+124 生命上限",
                                            "物理攻击伤害的 7.31% 转化为生命偷取", "+24 智慧"]}
        ring = bundle("右戒", gear("reference", 50))
        ring["entry"].update(rarity="unique")
        def search(query, entry, *args, **kwargs):
            self.assertEqual(entry["rarity"], "rare")
            self.assertNotIn("name", query["query"])
            return dict(total=1, listings=[gear("upgrade", 15, quality=99, rarity="rare")])
        self.fetch.side_effect = search
        s = self.start(ring)
        self.assertEqual(s["proposal"]["ids"], ["upgrade"])
        self.assertIn("失去生命偷取", s["notice"])
        self.assertTrue(s["bundles"][0]["options"]["upgrade"]["is_transitional"])
        self.assertTrue(s["bundles"][0]["options"]["upgrade"]["continuity_probe"])
        self.fetch.reset_mock()
        s["bundles"][0]["required"] = True
        panel.continuity_search(s)
        self.fetch.assert_not_called()
        s["bundles"][0].update(required=False, lock="upgrade")
        panel.continuity_search(s)
        self.fetch.assert_not_called()

    def test_conservative_control_keeps_paid_and_ordinary_options(self):
        s = self.start(bundle("头盔", gear("risk", 10), gear("safe", 30)), bundle("腰带", gear("paid", 20)))
        s.update(paid={"paid": 200}, goal="balanced")
        s["bundles"][1]["lock"] = "paid"
        for key, d in (("risk", 25), ("safe", 10)):
            s["bundles"][0]["options"][key]["fit"] = dict(
                trial=dict(dps=d, ehp=2), baseline=0, swap_risk=key=="risk")
        plan, = panel.staged.conservative(s, 0)
        self.assertEqual(plan["ids"], ["safe","paid"])
        self.assertIn("risk", s["bundles"][0]["options"])
        for changes in (dict(budget=499),dict(excluded=["safe"])):
            self.assertFalse(list(panel.staged.conservative(dict(s,**changes), 0)))

    def test_joint_compensating_swaps_respect_locks(self):
        s = self.start(
            bundle("头盔", gear("a", 30)), bundle("手套", gear("b", 40)), bundle("腰带", gear("paid", 20))
        )
        s.update(paid={"paid": 200}, goal="balanced")
        s["bundles"][2]["lock"] = "paid"
        for b, k, d, e in zip(s["bundles"], ["a", "b"], [14, -5], [-3, 12]):
            b["options"][k]["fit"] = dict(baseline=0, trial=dict(dps=d, ehp=e))
        plans = [dict(ids=["", "", "paid"])]
        panel.joint.complementary(s, plans)
        self.assertEqual(plans[-1]["ids"], ["a", "b", "paid"])
        self.assertEqual(plans[-1]["total"], 900)
        for changes in (dict(budget=899), dict(excluded=["b"])):
            short = plans[:1]
            panel.joint.complementary(dict(s, **changes), short)
            self.assertEqual(len(short), 1)

    def test_verified_feedback_refills_only_missing_stat_and_rechecks(self):
        s = self.start(bundle("项链", gear("starter", 30)))
        s.update(xml="<root/>", tree_context={"seed": {"test": True}}, goal="balanced")
        s["bundles"][0]["entry"]["rarity"] = "rare"
        s["profile"]["affix_pools"] = {"version": 2}
        base = dict(
            main_skill="test", dps_after=100, ehp_after=100, attributes=dict(Int=40, ReqInt=52), metrics={}
        )
        candidate = dict(base, dps_after=130, attributes=dict(Int=60, ReqInt=52))

        def simulate(state, plan, others=()):
            return {
                "before": base,
                "after": candidate if "fix" in plan["ids"] else base,
                **{f"alt{i}": base for i in range(len(others))},
            }

        def refill(state, indices, payload):
            self.assertEqual(indices, [0])
            panel.add_option(state, state["bundles"][0], gear("fix", 20), {})

        with (
            patch.object(panel, "simulate", side_effect=simulate),
            patch.object(panel, "refill", side_effect=refill) as market,
            patch.object(
                panel.pe.affix_pools,
                "for_item",
                return_value={"item_stats": {"explicit.int": dict(text="智慧", key="int_stack", roll=31)}},
            ),
        ):
            plan = panel.verified_plan(s, s["current"])
        self.assertEqual(plan["ids"], ["fix"])
        self.assertEqual(plan["pob"]["after"]["dps_after"], 130)
        market.assert_called_once()

    def test_joint_reprice_after_purchase(self):
        s = self.start(
            bundle("手套", gear("a", 30, strength=15), gear("b", 60, strength=15)),
            bundle("腰带", gear("paid", 20, strength=15)),
        )
        s["extra"] = {"str": 65}
        panel.joint.reprice(s)
        opts = s["bundles"][0]["options"]
        self.assertGreater(opts["a"]["scarcity"], opts["b"]["scarcity"])
        s["bundles"][1]["lock"] = "paid"
        s["paid"] = {"paid": 200}
        panel.joint.reprice(s)
        self.assertNotIn("scarcity", opts["a"])

    def test_regular_market_control_preserves_locks_and_budget(self):
        s = self.start(bundle("腰带", gear("paid", 20)),
                       bundle("手套", gear("targeted", 60, quality=90, replacement_probe=True),
                              gear("ordinary", 50, quality=70), gear("too_much", 95, quality=100)),
                       required=["腰带", "手套"])
        s["paid"] = {"paid": 200}
        s["bundles"][0]["lock"] = "paid"
        plans = [solve(s)]
        self.assertEqual(plans[0]["ids"], ["paid", "targeted"])
        panel.regular_control(s, plans)
        self.assertEqual(plans[1]["ids"], ["paid", "ordinary"])
        self.assertEqual(plans[1]["total"], 700)
        self.assertEqual(s["excluded"], [])
        panel.regular_control(s, plans)
        self.assertEqual(len(plans), 2)

    def test_single_probe_competes_and_protects_movement(self):
        s = self.start(bundle("鞋子", gear("first", 40), gear("single", 10)),
                       bundle("手套", gear("gloves", 20)))
        s["tree_context"] = {"seed": {"node_ids": []}}
        s["xml"] = "<PathOfBuilding/>"
        s["bundles"][0]["options"]["single"]["fit"] = dict(baseline=0, trial=dict(dps=0, ehp=5))
        first = solve(dict(s, bundles=[dict(b, lock=k) for b,k in zip(s["bundles"], ["first", "gloves"])]))
        base = dict(main_skill="Shield Wall", dps_after=100, ehp_after=100,
                    metrics={"EffectiveMovementSpeedMod": 1.56})
        def simulate(state, plan, alternatives):
            rows = {"before": base, "after": dict(base, ehp_after=80)}
            for i, alt in enumerate(alternatives):
                row = dict(base, ehp_after=90) if any(alt["ids"]) else base
                if alt["ids"] == ["single", ""]:
                    row = dict(base, ehp_after=105, metrics={"EffectiveMovementSpeedMod": speed})
                rows[f"alt{i}"] = row
            return rows
        with patch.object(panel, "simulate", side_effect=simulate):
            speed = 1.56
            best = panel.verified_plan(s, first)
            self.assertEqual(best["ids"], ["single", ""])
            self.assertEqual(best["total"], 100)
            speed = 1.28
            self.assertEqual(panel.verified_plan(s, first)["ids"], ["", ""])
            self.assertIn("移速", s["notice"])

    def test_measured_tradeoffs(self):
        before = dict(stats=dict(ManaCost=30, LifeCost=0))
        after = dict(stats=dict(ManaCost=0, LifeCost=20, SpiritUnreserved=-10))
        self.assertEqual(panel.evidence.tradeoffs(before, after), ["单次生命消耗 0 → 20", "剩余精魂 -10"])
        self.assertFalse(panel.evidence.tradeoffs(before, {}))
        self.assertEqual(panel.evidence.tradeoffs({"stats": {"ChaosResist": 57}},
                                                {"stats": {"ChaosResist": 45}}), ["混沌抗性 57% → 45%"])
        base = dict(main_skill="Ice Shot", dps_after=100, ehp_after=100)
        repair = dict(base, dps_after=74, ehp_after=116)
        self.assertFalse(panel.evidence.tradeoffs(base, repair))
        self.assertIn("DPS -26.0%", panel.evidence.tradeoffs(base, repair, confirm=True)[0])

    def test_pob_rejects_cheapest_combination_and_tests_next(self):
        self.char["panelStats"] = {"生命": "1000"}
        panel.action(dict(action="scope", slots=[], goal="cost", floors={"life": 1100}))
        s = self.start(
            bundle(
                "项链",
                dict(gear("a", 10), mods=["+100 生命上限"]),
                dict(gear("b", 20), mods=["+110 生命上限"]),
            )
        )
        s.update(tree_context={"seed": {"node_ids": [1]}}, xml="test")
        batch = {"before": {}, "after": {"metrics": {"Life": 1099}}, "alt0": {"metrics": {"Life": 1110}}}
        with patch.object(panel, "simulate", return_value=batch) as calc:
            best = panel.verified_plan(s, panel.solve(s))
            self.assertEqual(best["ids"], ["b"])
            calc.assert_called_once()
        batch["alt0"]["metrics"]["Life"] = 1050
        with patch.object(panel, "simulate", return_value=batch):
            self.assertIsNone(panel.verified_plan(s, panel.solve(s)))

    def test_reserved_spirit_and_below_cap_resistances(self):
        panel.action(dict(action="scope", slots=[], goal="cost"))
        self.char["panelStats"] = {"精魂": "100"}
        s = self.start(bundle("胸甲", dict(gear("a", 10), mods=["+35 精魂"])))
        s["panelCheck"] = dict(observed=100, total=100, remaining=-30)
        s["tree_context"] = {}
        after = dict(metrics=dict(Spirit=135, SpiritUnreserved=5), resTotal=[74, 75, 75, 40])
        with patch.object(panel, "simulate", return_value={"before": {}, "after": after}):
            panel.replan(s)
            self.assertEqual(s["floors"]["spirit"], 130)
            self.assertTrue(s["blocked"])
            after["resTotal"][0] = 75
            panel.replan(s)
            self.assertFalse(s["blocked"])
            self.assertEqual(s["current"]["ids"], ["a"])

    def test_global_no_solution_does_not_silently_relax(self):
        panel.action(dict(action="scope", slots=[], goal="cost", floors={"melee": 3}))
        s = self.start(bundle("项链", dict(gear("only", 1), mods=["所有法术技能等级 +3"])))
        self.assertTrue(s["blocked"])
        self.assertIsNone(s["proposal"])
        self.assertIn("近战", s["notice"])

    def test_scope_allows_empty_and_no_purchase(self):
        s = self.start(
            bundle("武器组2主手", gear("剑", 10)), bundle("武器组2副手", gear("盾", 20)), budget=10
        )
        self.assertEqual(s["current"]["ids"], ["", ""])
        self.assertEqual(panel.view(s)["empty"], ["武器组2主手", "武器组2副手"])
        self.assertEqual(s["current"]["total"], 0)

    def test_change_conditions_reprices_and_only_miss_reuses_market(self):
        self.start(bundle("左戒", gear("a", 5, quality=90), gear("b", 7)))
        self.do("miss")
        self.assertEqual(panel.read()["current"]["ids"], ["b"])
        self.fetch.assert_not_called()
        self.fetch.return_value = dict(total=1, listings=[gear("fresh", 12)])
        self.do("increase", amount=15)
        self.assertEqual(panel.read()["current"]["ids"], ["fresh"])
        self.fetch.assert_called_once()
        self.fetch.reset_mock()
        self.fetch.return_value = dict(total=0, listings=[])
        panel.action(dict(action="goal", rev=panel.read()["rev"], goal="balanced", floors={"fire":75},
                          preferences=[dict(id=panel.prefs.search("精魂")[0]["id"])]))
        self.fetch.assert_called_once()
        self.assertNotIn("fresh", panel.read()["bundles"][0]["options"])

    def test_miss_with_edited_preference_requires_fresh_market(self):
        self.start(bundle("左戒", gear("a", 5, quality=90), gear("b", 7)))
        self.fetch.return_value = dict(total=1, listings=[gear("fresh", 12)])
        panel.action(dict(action="miss", i=0, rev=panel.read()["rev"],
                          preferences=[dict(id=panel.prefs.search("力量")[0]["id"])]))
        self.assertTrue(self.fetch.called)
        self.assertNotIn("b", panel.read()["bundles"][0]["options"])
        self.assertEqual(panel.read()["current"]["ids"], ["fresh"])

    def test_preferences_cap_and_replan(self):
        stat = panel.prefs.search("火焰伤害提高")[0]
        row = dict(id=stat["id"], slot="珠宝", min=3, count=1)
        panel.action(dict(action="scope", slots=["珠宝"], preferences=[row]))
        def jewel(slot):
            return bundle(slot, gear(slot+"a", 1, quality=60),
                          dict(gear(slot+"b", 2), mods=["火焰伤害提高 3%"], mod_ids=[row["id"]]),
                          dict(gear(slot+"c", 1, quality=55), mods=["火焰伤害提高 2%"]))
        s = self.start(jewel("珠宝1"), jewel("珠宝2"))
        self.assertEqual(panel.view(s)["preferences"][0]["matched"], 1)
        self.assertEqual(panel.view(s)["nextPreferences"], [])
        self.assertEqual(self.fetch.call_args.args[0]["query"]["stats"][0]["filters"],
                         [{"id": stat["id"], "value": {"min": 3}}])
        self.relist()
        v = panel.action(dict(action="goal", goal="balanced", rev=s["rev"], preferences=[dict(row,count=4)]))
        self.assertEqual(v["preferences"][0]["matched"], 2)
        self.assertFalse(v["blocked"])
        self.assertEqual(panel.read()["current"]["total"], 40)
        with self.assertRaises(ValueError):
            panel.action(dict(action="goal", goal="auto", rev=v["rev"], preferences=[dict(row,count=0)]))

    def test_swap_only_when_specifically_requested_and_preserve_paid(self):
        row = dict(id=panel.prefs.search("力量")[0]["id"], min=10, count=1)
        panel.action(dict(action="scope", slots=[], preferences=[row]))
        s = self.start(bundle("武器组2主手", gear("剑", 20, strength=20, quality=95)),
                       bundle("武器组2副手", gear("副剑", 1, strength=15)))
        self.assertEqual(s["current"]["ids"], ["", ""])
        self.relist()
        v = panel.action(dict(action="goal", goal="balanced", rev=s["rev"],
                              preferences=[dict(row, slot="武器组2副手")]))
        self.assertEqual(v["preferences"][0]["matched"], 1)
        self.do("buy", 1, 1)
        panel.action(dict(action="goal", goal="balanced", rev=panel.read()["rev"], preferences=[]))
        self.assertEqual(panel.read()["current"]["ids"], ["", "副剑"])

    def test_no_listing_required_at_all(self):
        s = self.start(bundle("武器组2副手"), bundle("武器组3副手"))
        self.assertFalse(s["blocked"])
        self.assertEqual(s["current"]["ids"], ["", ""])
        self.assertEqual(s["current"]["total"], 0)
        self.fetch.assert_not_called()

    def test_paid_item_survives_optional_miss(self):
        self.start(bundle("武器组2主手", gear("剑", 10)), bundle("左戒", gear("戒指", 12)),
                   required=["武器组2主手"])
        self.do("buy", 0, 10)
        v = self.do("miss", 1)
        self.assertEqual(v["empty"], ["左戒"])
        self.assertEqual(panel.read()["current"]["ids"], ["剑", ""])
        self.assertEqual(panel.read()["bundles"][0]["lock"], "剑")
        self.assertFalse(v["pending"])

    def test_bonus_requires_matching_slot_and_available_socket(self):
        plan = {
            "ids": ["a"],
            "placements": [{"slot": "鞋子", "name": "冰川符文"}],
            "runes": [],
            "total": 10,
        }
        s = {"budget": 100, "bundles": [{"slot": "鞋子", "options": {"a": {"holes": 2, "free": 1}}}]}
        bonus = [
            dict(name=k, rk=k, cnt=1, cost_ex=2)
            for k in ("chest_life_pct", "a2e_lightning", "armour_life_flat")
        ]
        panel.place_bonus(s, plan, bonus, 0)
        self.assertEqual(
            plan["placements"][-1], {"slot": "鞋子", "name": "a2e_lightning", "action": "打孔"}
        )
        self.assertEqual(plan["total"], 30)
        self.assertEqual(len(plan["runes"]), 1)

    def test_keep_worn_when_no_gain(self):
        self.char["slots"]["头盔"] = {"name": "原头盔", "mods": []}
        s = self.start(bundle("头盔", gear("弱", 10, quality=0)))
        self.assertEqual(panel.view(s)["fixed"], ["头盔 · 原头盔"])
        self.assertEqual(s["current"]["total"], 0)

    def test_new_budget_after_paid_order_replaces_only_after_market_solve(self):
        old = self.start(bundle("头盔", gear("paid", 10)), budget=2500)
        self.do("buy", 0, 10)
        old = panel.read()
        old.update(blocked=True, floors={"life": 1589}, notice="原单重算失败")
        panel.save(old)
        slots = ["珠宝", "武器组2主手", "武器组2副手"]
        panel.action(dict(action="scope", rev=old["rev"], slots=slots))
        self.assertTrue(panel.view(panel.read())["fullyPaid"])
        self.char["panelStats"] = {"生命": "1589", "精魂": "100"}
        item = gear("剑", 10, price_display="10E", summary="实盘")
        self.fetch.return_value = dict(total=1, listings=[item], pareto=[item], price_source="实时市集")
        with (
            patch.object(panel, "ENABLED", True),
            patch.object(panel.sl, "_load_my_character_full", return_value=self.char),
            patch.object(panel.sl, "_load_intel_economy", return_value={"divine_to_exalted": 100}),
            patch.object(panel.pe.wa, "get_or_build_weight_profile", return_value={}),
            patch.object(panel.pe, "_apply_pob2_batch_eval_to_bundles"),
        ):
            args = dict(budget="5D", items=[{"slot": slots[1], "name": "剑"}],
                        global_requirements={"spirit": 100}, focus_slots=slots, expert_goal="defense")
            with patch.object(panel, "replan", side_effect=ValueError("market error")):
                with self.assertRaisesRegex(ValueError, "market error"):
                    panel.pe.run_optimize_budget_purchase(None, **args)
            self.assertEqual(panel.read(), old)
            self.assertFalse(list(panel.DATA.glob("history-*.json")))
            result = panel.pe.run_optimize_budget_purchase(None, **args)
        self.assertTrue(result["ok"])
        self.assertTrue(self.fetch.called)
        self.assertEqual(result["budget_e"], 500)
        new = panel.read()
        self.assertEqual(new["scope"], slots)
        self.assertEqual(new["floors"], {"spirit": 100})
        self.assertEqual(new["global_base"]["spirit"], 100)
        self.assertEqual(new["paid"], {})
        self.assertEqual(panel.read(new["previous_order"])["paid"], old["paid"])

    def test_incomplete_order_never_replans_with_new_budget_or_goals(self):
        self.start(bundle("头盔", gear("paid", 10)), bundle("鞋子", gear("other", 10)))
        self.do("buy", 0, 10)
        before = panel.read()
        with patch.object(panel, "ENABLED", True):
            for args in ({"global_requirements": {"life": 1589}}, {"optimization_goal": "cost"}, {}):
                result = panel.pe.run_optimize_budget_purchase(None, budget="5D", **args)
                self.assertFalse(result["ok"])
                self.assertIn("未执行", result["error"])
                self.assertEqual(panel.read(), before)

    def test_expert_archive_incomplete_order(self):
        self.start(bundle("头盔", gear("paid", 10)), bundle("鞋子", gear("other", 10)))
        self.do("buy", 0, 10)
        old = panel.read()
        with patch.object(panel, "ENABLED", True):
            res = panel.pe.run_optimize_budget_purchase(None, order_action="archive")
        self.assertTrue(res["previous_archived"])
        self.assertFalse(panel.read())
        self.assertEqual(panel.read("history-" + old["rev"])["paid"], old["paid"])

    def test_rebuild_only_archives_on_success(self):
        self.start(bundle("头盔", gear("paid", 10)), bundle("鞋子", gear("other", 10)))
        self.do("buy", 0, 10)
        old = panel.read()
        self.assertFalse(panel.new_order_error(old, rebuild=True))
        with self.assertRaisesRegex(ValueError,"未求出"):
            panel.publish_order(dict(blocked=True), old["rev"], rebuild=True)
        with self.assertRaisesRegex(ValueError,"进度已变化"):
            panel.publish_order(dict(current={"ids":[None]}), "stale", rebuild=True)
        self.assertEqual(panel.read(), old)
        self.assertFalse(list(panel.DATA.glob("history-*")))
        with patch.dict(panel.JOBS, {old["rev"]:True}):
            self.assertIn("优化天赋",panel.new_order_error(old, rebuild=True))
        item = gear("new", 10, price_display="10E", summary="实盘")
        self.fetch.return_value = dict(total=1, listings=[item], pareto=[item], price_source="实时市集")
        with (
            patch.object(panel, "ENABLED", True),
            patch.object(panel.sl, "_load_my_character_full", return_value=self.char),
            patch.object(panel.sl, "_load_intel_economy", return_value={"divine_to_exalted": 100}),
            patch.object(panel.pe.wa, "get_or_build_weight_profile", return_value={}),
            patch.object(panel.pe, "_apply_pob2_batch_eval_to_bundles"),
        ):
            result = panel.pe.run_optimize_budget_purchase(None, order_action="rebuild", budget="",
                items=[{"slot": "鞋子", "name": "鞋子"}], buy_slots=["鞋子"], optimization_goal="cost")
        self.assertTrue(result["ok"], result)
        self.assertTrue(result["previous_archived"])
        self.assertEqual(result["budget_e"], 100)
        self.assertTrue(self.fetch.called)
        new = panel.read()
        self.assertEqual(new["paid"], {})
        self.assertEqual(panel.read(new["previous_order"])["paid"], old["paid"])

    def test_expert_focus_narrows_scope(self):
        slots = ["武器组2主手", "武器组2副手", "武器组3主手", "武器组3副手"]
        panel.action({"action": "scope", "slots": slots})
        item = gear("剑", 10, price_display="10E", summary="实盘")
        self.fetch.return_value = {
            "total": 1,
            "listings": [item],
            "pareto": [item],
            "price_source": "实时市集",
        }
        with (
            patch.object(panel, "ENABLED", True),
            patch.object(panel.sl, "_load_my_character_full", return_value=self.char),
            patch.object(panel.sl, "_load_intel_economy", return_value={}),
            patch.object(panel.pe.wa, "get_or_build_weight_profile", return_value={}),
            patch.object(panel.pe, "_apply_pob2_batch_eval_to_bundles"),
        ):
            result = panel.pe.run_optimize_budget_purchase(
                None,
                "30E",
                items=[{"slot": x, "name": "指定", "is_weapon_swap": True} for x in slots[:3]],
                focus_slots=slots[:1],
            )
        self.assertTrue(result["ok"])
        self.assertEqual({call.args[1]["slot"] for call in self.fetch.call_args_list}, {slots[0]})
        v = panel.view(panel.read())
        # Searching a focused slot is not a mandate to buy an unverified swap.
        self.assertEqual(v["empty"], slots)
        self.assertEqual(v["rows"], [])

    def test_expert_function_search_and_strict_leech(self):
        slot = "武器组2主手"
        panel.action({"action": "scope", "slots": [slot]})
        def sword(key, price, mod, base="珍奇之刃", phys=55, quality=90):
            return dict(gear(key, price, quality=quality), live_base_type=base, weapon={"pdps": phys}, mods=[mod])
        life = "物理伤害的 6% 转化为生命偷取"
        pool = [sword("击回", 1, "每击中一名敌人获得 5 点生命"),
                sword("吸魔", 1, "物理伤害的 6% 转化为魔力偷取"),
                sword("错误底材", 1, life, "金色之刃"), sword("无物理", 1, life, phys=0),
                sword("贵", 25, life), sword("便宜", 2, life, "军用长刀", quality=2)]
        self.fetch.return_value = {"total": len(pool), "listings": pool, "price_source": "实时市集"}
        with (
            patch.object(panel, "ENABLED", True),
            patch.object(panel.sl, "_load_my_character_full", return_value=self.char),
            patch.object(panel.sl, "_load_intel_economy", return_value={}),
            patch.object(panel.pe.wa, "get_or_build_weight_profile", return_value={}),
            patch.object(panel.pe, "_apply_pob2_batch_eval_to_bundles"),
        ):
            result = panel.pe.run_optimize_budget_purchase(
                None, "30E", items=[dict(slot=slot, name="剑")],
                swap_roles=[dict(slot=slot, base="Treasured Blade", skill="招架",
                                 must=["物理生命偷取"], prefer=["攻速"])])
        self.assertTrue(result["ok"])
        self.assertEqual(len(self.fetch.call_args_list), 2)
        for call in self.fetch.call_args_list:
            q = call.args[0]["query"]
            self.assertEqual(q["filters"]["type_filters"]["filters"]["category"]["option"], "weapon.onesword")
            self.assertIn("explicit.stat_55876295", str(q["stats"]))
        v = panel.view(panel.read())
        self.assertEqual(v["rows"][0]["name"], "便宜")
        self.assertIn("物理生命偷取", v["rows"][0]["function"])
        self.assertEqual(self.do("miss")["rows"], [])

    def test_parry_inference_needs_the_target_skill_source(self):
        entry = dict(slot="武器组2主手", rarity="rare", base_type="Treasured Blade",
                     mods=["Grants 5 Life per Enemy Hit", "Leeches 5.39% of Physical Damage as Mana"])
        xml = """<Build><Items><Item id="1">Rarity: RARE
Name
Treasured Blade</Item><Slot name="Weapon 1 Swap" itemId="1"/></Items>
<Skills><Skill slot="Weapon 1 Swap" source="Default Attack" set2="true">
<Gem nameSpec="Parry"/></Skill></Skills></Build>"""
        role = panel.roles.infer(entry, xml)
        self.assertEqual(role["prefer"], ["击中回血", "物理魔力偷取"])
        self.assertIsNone(panel.roles.infer(entry, xml.replace("true", "false")))
        self.assertIsNone(panel.roles.infer(entry, xml.replace("Parry", "Other")))
        self.assertIsNone(panel.roles.infer(entry, xml.replace("Treasured Blade", "Other")))
        with self.assertRaises(ValueError):
            panel.roles.validate([dict(slot=entry["slot"], base="金色之刃", skill="招架")])

    def test_locked_local_repair_and_undo(self):
        s = self.start(
            bundle("左戒", gear("a", 15, 20, 70), gear("b", 12)),
            bundle("右戒", gear("c", 19, quality=80), gear("d", 21, need=65)),
        )
        self.assertEqual(self.do("buy", 0, 14)["spent"], 140)
        with self.assertRaises(ValueError):
            panel.action({"rev": s["rev"], "action": "buy", "i": 0, "amount": 14})
        v = self.do("miss", 1)
        self.assertEqual(panel.read()["current"]["ids"], ["a", "d"])
        self.assertEqual(v["total"], 350)
        self.assertEqual(v["stats"]["str"], 70)
        self.fetch.assert_not_called()
        self.assertEqual(self.do("undo")["spent"], 0)

    def test_refresh_reprices_same_id_and_removes_missing_listing(self):
        self.start(bundle("左戒", gear("paid", 10)), bundle("右戒", gear("same", 20), gear("gone", 40)))
        self.do("buy", 0, 10)
        self.fetch.reset_mock()
        self.fetch.return_value = dict(total=1, listings=[gear("same", 13)])
        v = self.do("replan")
        self.assertEqual([c.args[1]["slot"] for c in self.fetch.call_args_list], ["右戒"])
        state = panel.read()
        self.assertEqual(state["paid"], {"paid": 100})
        self.assertEqual(set(state["bundles"][1]["options"]), {"", "same"})
        self.assertEqual(state["bundles"][1]["options"]["same"]["price_ex"], 13)
        self.assertEqual(v["lastRefresh"]["count"], 1)
        self.assertEqual(v["total"], 230)

    def test_refresh_zero_is_not_a_failed_request(self):
        self.start(bundle("左戒", gear("gone", 10)), bundle("右戒", gear("cache", 20)))
        self.fetch.side_effect = [dict(total=0, listings=[]), dict(total=None, listings=[])]
        v = self.do("replan")
        self.assertEqual(v["lastRefresh"]["cached"], [])
        self.assertEqual(v["lastRefresh"]["failed"], ["右戒"])
        self.assertEqual(v["lastRefresh"]["empty"], ["左戒"])
        left, right = panel.read()["bundles"]
        self.assertEqual(set(left["options"]), {""})
        self.assertNotIn("cache", right["options"])
        self.assertNotIn("gone", panel.read()["current"]["ids"])

    def test_min_loss_and_no_sale_credit(self):
        self.start(
            bundle("左戒", gear("a", 35, quality=90), gear("b", 12, 20)),
            bundle("右戒", gear("c", 10, quality=80), gear("d", 12, 20)),
            bundle("项链", gear("e", 10, quality=90), gear("f", 20, need=65)),
            required=["项链"],
        )
        self.do("buy", 0, 35)
        self.do("buy", 1, 10)
        v = self.do("miss", 2)
        self.assertTrue(v["pending"])
        self.assertEqual(v["changes"][0]["name"], "c")
        self.assertEqual(v["total"], 770)
        self.assertEqual(v["spent"], 450)
        self.do("cancel")
        self.assertEqual(panel.read()["paid"], {"a": 350, "c": 100})
        # A market refresh must see the replacement again before proposing a resale.
        self.relist()
        self.do("replan")
        v = self.do("accept")
        self.assertEqual(v["spent"], 450)
        self.assertEqual(v["retired"][0]["name"], "c")
        self.assertEqual(panel.read()["paid"], {"a": 350})

    def test_old_gear_only_considered_after_failure(self):
        self.char["slots"]["腰带"] = {"name": "原腰带", "mods": ["+5 力量"]}
        self.fetch.side_effect = lambda q, e, *a, **kw: {
            "total": 1,
            "listings": [gear("新腰带", 17, 25)] if e["slot"] == "腰带" else [],
        }
        self.start(
            bundle("左戒", gear("旧挂单", 20, quality=90), gear("新挂单", 21, need=70)), required=["左戒"]
        )
        self.fetch.assert_not_called()
        v = self.do("miss")
        self.assertEqual(v["changes"][0]["name"], "原腰带")
        self.assertIsNone(v["changes"][0]["paid"])
        self.assertEqual(panel.read()["bundles"][1]["lock"], "")
        self.assertEqual(v["stats"]["str"], 70)
        self.assertEqual(self.do("accept")["spent"], 0)

    def test_additional_cash_requires_confirmation(self):
        self.start(bundle("项链", gear("a", 10, quality=99), gear("b", 31)), budget=20, required=["项链"])
        v = self.do("miss")
        self.assertEqual(v["extra"], 110)
        self.assertEqual(v["budget"], 200)
        self.assertEqual(self.do("accept")["budget"], 310)

    def test_no_double_use_or_self_equipping(self):
        s = self.start(
            bundle("左戒", gear("a", 10, 20, need=70)),
            bundle("右戒", gear("a", 10)),
            required=["左戒", "右戒"],
        )
        self.assertTrue(s["blocked"])
        s["bundles"].pop()
        self.assertIsNone(solve(s))

    def test_rune_capacity_and_cost(self):
        self.char["res"]["fire"] = 62
        s = self.start(
            bundle(
                "头盔",
                gear("a", 10, quality=90, max_sockets=0),
                gear("b", 11, max_sockets=1, socket_craft_ex=1),
            )
        )
        self.assertEqual(s["current"]["ids"], ["b"])
        self.assertEqual(s["current"]["stats"]["fire"], 76)
        self.assertEqual(s["current"]["total"], 110 + round(10 * s["rates"]["fire_rune"]))

    def test_jewels_fill_worn_free_then_drill(self):
        self.char["res"].update(fire=62, light=62)
        self.char["slots"]["胸甲"] = dict(name="甲", sockets=1, mods=[], corrupted=False)
        s = self.start(bundle("珠宝1", gear("a", 10)), bundle("珠宝2"))
        plan = s["current"]
        self.assertEqual(plan["deferred"], [1])
        self.assertEqual([x["action"] for x in plan["placements"]], ["空孔", "打孔"])
        self.assertEqual(plan["sockets"], 0)
        self.assertFalse(plan["res_gaps"])
        self.fetch.assert_not_called()

    def test_wegame_omits_zero_sockets(self):
        import p2f_wegame_importer as importer

        data = {
            "GetRoleInfo": {"role": {"role_id": 1}},
            "GetEquipments": {
                "equipments": [
                    {"inventoryId": "Helm", "baseType": "头盔"},
                    {
                        "inventoryId": "BodyArmour",
                        "baseType": "胸甲",
                        "corrupted": True,
                        "sockets": [{"type": "rune"}],
                        "socketedItems": [{"baseType": "冰川符文"}],
                    },
                ]
            },
        }
        with (
            patch.object(importer, "extract_wegame_share_code", return_value=("code", "")),
            patch.object(importer, "_post_wegame", side_effect=lambda api, req: data.get(api, {})),
        ):
            char = importer.fetch_and_parse_wegame_character("code", save_as_mine=False)
        self.char["slots"] = {item["slot"]: item for item in char["equipped_items"]}
        self.char["res"].update(fire=62, light=62)
        plan = self.start(bundle("珠宝1", gear("a", 10)))["current"]
        self.assertEqual([(x["slot"], x["action"]) for x in plan["placements"]], [("头盔", "打孔")])

    def test_socket_price_from_listing(self):
        for count, corrupted, price in [(0, False, 10), (2, True, 25)]:
            row = {
                "item": {"sockets": [{}] * count, "corrupted": corrupted},
                "listing": {"price": {"amount": price, "currency": "ex"}},
            }
            offer = panel.pe._score_live_listing(row, {"slot": "头盔"}, 100, {"ex": 1})
            self.assertEqual(offer["max_sockets"], max(count, 1))
            self.assertEqual(offer["socket_craft_ex"], 0)
            self.assertEqual(offer["effective_price_ex"], price)

    def test_worn_before_new_and_new_before_drill(self):
        self.char["res"]["fire"] = 62
        for actual, slot in [(1, "头盔"), (0, "手套")]:
            self.char["slots"]["头盔"] = dict(name="盔", sockets=actual, mods=[])
            s = self.start(bundle("手套", gear("a", 10, sockets=1)))
            self.assertEqual(s["current"]["placements"][0]["slot"], slot)
            self.do("archive")

    def test_corrupt_extra_socket_only_when_present(self):
        self.char["res"].update(fire=62, light=62)
        for actual in [0, 1, 2]:
            s = self.start(bundle("头盔", gear("a", 20, sockets=actual, corrupted=True)))
            plan = s["current"]
            self.assertEqual(len(plan["placements"]), actual)
            self.assertEqual(len(plan["res_gaps"]), 2 - actual)
            self.assertEqual(plan["total"], 200 + sum(round(g["cost_ex"] * 10) for g in plan["runes"]))
            self.assertTrue(all(x["action"] == "空孔" for x in plan["placements"]))
            self.do("archive")

    def test_jewels_respect_budget_and_unknown_sockets(self):
        self.char["res"]["fire"] = 39
        self.char["slots"]["头盔"] = dict(name="盔", mods=[])
        s = self.start(bundle("珠宝1", gear("a", 10)), budget=10)
        self.assertEqual(s["current"]["res_gaps"], {"fire": 36})
        self.assertIn("重新同步", panel.view(s)["notice"])
        self.assertFalse(s["blocked"])
        self.fetch.assert_not_called()

    def test_replace_rune_only_with_confirmation_and_net_stats(self):
        self.char["res"].update(fire=62, cold=90)
        self.char["slots"]["头盔"] = dict(
            name="盔", mods=["[符文]冰霜抗性 +14%"], sockets=1, socketed_items=["冰川符文"]
        )
        s = self.start(bundle("珠宝1", gear("a", 10)))
        plan = s["proposal"]
        self.assertEqual(plan["stats"]["cold"], 76)
        self.assertEqual(plan["stats"]["fire"], 76)
        self.assertEqual(plan["removed_rune_lines"], ["-14% to Cold Resistance"])
        self.assertEqual(plan["placements"][0]["old"], "冰川符文")
        self.assertFalse(self.do("accept")["blocked"])
        self.do("archive")
        self.char["res"]["cold"] = 74
        s = self.start(bundle("珠宝1", gear("a", 10)))
        self.assertFalse(s["proposal"])
        self.assertFalse(s["current"]["placements"])
        self.assertEqual(s["current"]["stats"]["cold"], 74)

    def test_separate_swap_slots_and_no_main_bonus(self):
        selected = ["武器组2副手", "武器组3主手"]
        panel.action({"action": "scope", "slots": selected})
        targets = panel.restrict(
            [{"slot": "Weapon 2 Swap", "name": "盾"}, {"slot": "Weapon 1 Set 3", "name": "剑"}],
            self.char,
            panel.scope(),
        )
        self.assertEqual([e["name"] for e in targets], ["盾", "剑"])
        self.assertTrue(all(e["is_weapon_swap"] for e in targets))
        self.char["slots"]["主手武器"] = {"name": "武器", "mods": ["+20 力量"]}
        s = self.start(
            bundle(selected[0], gear("shield", 5, 10)),
            bundle(selected[1], gear("ok", 10, 20, 50, 30), gear("bad", 10, 20, 90, 40)),
            required=selected,
        )
        self.assertEqual(s["current"]["ids"][:2], ["shield", "ok"])
        self.assertEqual(s["current"]["stats"]["str"], 50)

    def relist(self):
        # Simulate fresh market responses containing the same offers for scoring tests.
        listings = {b["slot"]: [dict(o, listing_id=k) for k, o in b["options"].items() if k]
                    for b in panel.read()["bundles"]}
        self.fetch.side_effect = lambda q, e, *args, **kwargs: dict(
            total=len(listings[e["slot"]]), listings=listings[e["slot"]])

    def change_goal(self, goal):
        self.relist()
        return panel.action({"action": "goal", "goal": goal, "rev": panel.read()["rev"]})

    def test_change_goal_keeps_purchases_and_budget(self):
        s = self.start(
            bundle("左戒", gear("fixed", 10)),
            bundle(
                "右戒",
                gear("tank", 20, quality=80, offense_score=10, defense_score=90),
                gear("hit", 25, quality=65, offense_score=92, defense_score=15),
                gear("costly", 50, quality=95, offense_score=100, defense_score=65),
            ),
            budget=35,
        )
        self.assertEqual(s["current"]["ids"], ["fixed", "tank"])
        self.do("buy", 0, 10)
        view = self.change_goal("offense")
        self.assertEqual(view["goalSource"], "用户指定")
        self.assertEqual(view["spent"], 100)
        self.assertEqual(panel.read()["current"]["ids"], ["fixed", "hit"])
        self.assertIn("装备评分", view["notice"])
        self.change_goal("defense")
        self.assertEqual(panel.read()["current"]["ids"], ["fixed", "tank"])
        self.assertEqual([call.args[1]["slot"] for call in self.fetch.call_args_list], ["右戒", "右戒"])

    def test_swap_minion_weapon_does_not_override_melee(self):
        data = {
            "overview": {"main_socket_group": "7", "weapon_set": "1"},
            "skill_groups": [
                {"pob_group_idx": 7, "weapon_sets": [1, 2], "gems": [{"name": "Eviscerate"}]},
                {"pob_group_idx": 9, "weapon_sets": [3], "gems": [{"name": "Summon Minions"}]},
            ],
        }
        items = [
            {"slot": "Weapon 1", "name": "Oro's Sacrifice"},
            {"slot": "Weapon 1 Set 3", "mods": ["Minions deal 47% increased Damage"]},
        ]
        profile = panel.pe.wa.build_rule_weight_profile(target_items=items, pob_data=data)
        for key in ("plus_melee_lv", "flat_fire", "attack_speed"):
            self.assertGreater(profile["stat_weights"][key], 0)
        self.assertGreater(
            panel.pe._parse_offense_mods(["攻击附加 29 - 41 基础火焰伤害", "所有近战技能等级 +2"], profile)[
                0
            ],
            0,
        )
        data["overview"]["main_socket_group"] = "9"
        pet = panel.pe.wa.build_rule_weight_profile(target_items=items, pob_data=data)
        self.assertGreater(pet["stat_weights"]["inc_minion"], 0)
        self.assertEqual(pet["stat_weights"]["attack_speed"], 0)

    def test_goal_source_and_preference(self):
        self.assertEqual(panel.goals.resolve_goal("auto", "offense"), ("offense", "专家建议"))
        self.assertEqual(panel.goals.resolve_goal("defense", "offense"), ("defense", "用户指定"))
        self.assertEqual(panel.goals.resolve_goal("auto", None), ("balanced", "默认"))
        panel.action({"action": "scope", "slots": [], "goal": "offense"})
        s = self.start(bundle("左戒", gear("a", 10)))
        self.assertEqual(s["goal"], "offense")
        with self.assertRaises(ValueError):
            self.change_goal("invalid")
        self.assertEqual(panel.read()["rev"], s["rev"])

    def test_attack_preserves_worn_survival(self):
        self.char["slots"]["左戒"] = {"name": "旧戒", "mods": ["+100 最大生命", "火焰抗性 +30%"]}
        self.char["res"]["fire"] = 105
        self.start(
            bundle(
                "左戒",
                gear("glass", 10, quality=99, offense_score=100, defense_score=0),
                gear("safe", 10, quality=60, offense_score=50, defense_score=70),
            )
        )
        self.change_goal("offense")
        self.assertEqual(panel.read()["current"]["ids"], ["safe"])

    def test_offense_does_not_buy_chaos_before_damage(self):
        self.char["res"]["chaos"] = 0
        resist = gear("chaos", 20, quality=50, offense_score=10, defense_score=40)
        resist["mods"] = ["混沌抗性 +35%"]
        s = self.start(
            bundle("左戒", resist, gear("hit", 20, quality=60, offense_score=90, defense_score=20))
        )
        self.assertEqual(s["current"]["ids"], ["chaos"])
        self.change_goal("offense")
        self.assertEqual(panel.read()["current"]["ids"], ["hit"])

    def test_goal_pob_guard_retries_then_requires_consent(self):
        self.start(
            bundle(
                "左戒",
                gear("guard", 10, quality=95, offense_score=5, defense_score=90),
                gear("hit", 10, quality=60, offense_score=90, defense_score=5),
            )
        )

        def simulated(s, p):
            return {
                "before": {"ehp_after": 100},
                "after": {"ehp_after": 80 if p["ids"][0] == "hit" else 105},
            }

        with patch.object(panel, "simulate", side_effect=simulated):
            view = self.change_goal("offense")
            self.assertFalse(view["pending"])
            self.assertEqual(panel.read()["current"]["ids"], ["guard"])
            self.assertIn("均衡方案", view["notice"])
            view = self.do("miss", 0)
            self.assertTrue(view["pending"])
            self.assertIn("EHP", view["notice"])
            self.assertFalse(self.do("accept")["pending"])

    def test_uncapped_order_preserves_overflow_without_extra_runes(self):
        panel.action({"action": "scope", "slots": [], "uncapped": {"fire": "173%"}})
        self.char["slots"]["项链"] = {
            "name": "索伏之血",
            "mods": ["火焰抗性 +95%", "在场范围内的敌人的火焰抗性 -25%"],
        }
        s = self.start(bundle("项链", gear("new", 10)))
        self.assertEqual(s["base"]["fire"], 173)
        self.assertEqual(s["current"]["stats"]["fire"], 78)
        self.assertNotIn("fire", panel.view(s)["limitedRes"])
        self.assertNotIn("uncapped", panel.read("scope"))
        self.assertFalse(s["current"]["runes"])

    def test_effective_and_total_are_separate(self):
        from p2f_resistance import totals

        self.assertEqual(
            totals(
                {
                    "FireResist": 75,
                    "FireResistOverCap": 98,
                    "ColdResist": 75,
                    "LightningResistTotal": 0,
                    "ChaosResistTotal": -10,
                }
            ),
            [173, None, 0, -10],
        )
        s = self.start(bundle("头盔", gear("a", 10)))
        self.assertIn("fire", panel.view(s)["limitedRes"])
        mods = [
            "火焰抗性 +95%",
            "在场范围内的敌人的火焰抗性 -25%",
            "伤害穿透6%火焰抗性",
            "最大火焰抗性 +2%",
            "Minions have +15% to Fire Resistance",
        ]
        self.assertEqual(panel.sl._parse_mods_res_and_attrs(mods)["fire"], 95)
        self.assertEqual(panel.pe._cn_mods_to_pob_lines(mods), ["+95% to Fire Resistance"])

    def test_calibrate_once_with_worn_not_target(self):
        import p2f_tree_optimizer as opt

        sample = '<PathOfBuilding><Build mainSocketGroup="1"/><Tree><Spec nodes="2"><WeaponSet1 nodes="2"/></Spec></Tree></PathOfBuilding>'
        s = {
            "xml": sample,
            "tree_context": {},
            "manualRes": {"fire": 173},
            "bundles": [{}],
            "current": {"ids": ["target"]},
        }
        stats = {"FireResist": 75, "FireResistTotal": 143, "P2FWeaponSet": 1}
        with (
            patch.object(opt, "locked_xml", return_value=sample) as locked,
            patch.object(
                opt.pc, "calculate_pob_xml_isolated", return_value={"ok": True, "stats": stats}
            ) as calc,
        ):
            opt.calibrate_worn(s, {"passive_tree": {"node_ids": ["4"]}})
        self.assertEqual(locked.call_args.args[0]["current"]["ids"], [""])
        self.assertIn('nodes="4"', calc.call_args.args[0])
        self.assertEqual(s["current"]["ids"], ["target"])
        self.assertEqual(s["resCorrection"], ["+30% to Fire Resistance"])
        self.assertEqual(s["rawWornRes"]["fire"], 143)

    def test_scope_and_archive(self):
        panel.action({"action": "scope", "slots": ["右戒"]})
        self.assertEqual(panel.scope(), ["右戒"])
        self.assertEqual(panel.restrict([{"slot": "左戒"}], self.char, panel.scope())[0]["slot"], "右戒")
        self.start(bundle("右戒", gear("x", 10)))
        self.do("archive")
        self.assertFalse(panel.read())
        self.assertEqual(len(list(panel.DATA.glob("history-*"))), 1)

    def test_chat_does_not_repeat_old_shopping_details(self):
        self.assertEqual(
            panel.clean_reply("优先保证敏捷。\n### 购物清单\n|左戒|25E|\n[精准直达](https://x/trade2/)"),
            "优先保证敏捷。",
        )

    def test_partial_scope_dispatch_only_queries_selected(self):
        item = gear("实盘", 10, price_display="10E", summary="实盘")
        self.fetch.return_value = {
            "total": 1,
            "listings": [item],
            "pareto": [item],
            "price_source": "实时市集",
        }
        self.char["slots"]["右戒"] = {"name": "原装备", "mods": ["+15 力量"]}
        panel.action({"action": "scope", "slots": ["左戒"]})
        with (
            patch.object(panel, "ENABLED", True),
            patch.object(panel.sl, "_load_my_character_full", return_value=self.char),
            patch.object(panel.sl, "_load_intel_economy", return_value={}),
            patch.object(panel.pe.wa, "get_or_build_weight_profile", return_value={}),
            patch.object(panel.pe, "_apply_pob2_batch_eval_to_bundles"),
        ):
            res = panel.pe.run_optimize_budget_purchase(
                None, "30E", items=[{"slot": "左戒", "name": "左戒"}, {"slot": "右戒", "name": "右戒"}]
            )
        self.assertNotIn("markdown_table", res)
        self.assertTrue(res["purchase_panel"])
        self.assertEqual({call.args[1]["slot"] for call in self.fetch.call_args_list}, {"左戒"})
        self.assertEqual(panel.view(panel.read())["fixed"], ["右戒 · 原装备"])

    def test_resale_is_an_estimate_only(self):
        items = [gear(str(i), i + 3, quality=75, live_base_type="戒指") for i in range(4)]
        self.start(
            bundle(
                "左戒",
                gear("a", 10, quality=80, live_base_type="戒指"),
                *items,
                gear("b", 11, 20, quality=60),
            ),
            bundle("右戒", gear("c", 15, quality=99), gear("d", 15, need=70)),
            required=["右戒"],
        )
        self.do("buy", 0, 10)
        v = self.do("miss", 1)
        self.assertEqual(v["changes"][0]["resale"], 30)
        self.assertEqual(v["changes"][0]["loss"], 70)
        self.assertEqual(v["total"], 360)

    def test_jewel_does_not_overwrite_weapon(self):
        items = [{"slot": "主手武器", "name": "剑"}, {"slot": "珠宝(武器宝石孔)", "name": "珠宝"}]
        self.assertEqual(panel.restrict(items, self.char, ["主手武器"])[0]["name"], "剑")

    def test_three_of_four_jewels_and_refill(self):
        s = self.start(*(bundle(f"珠宝(孔{i})", gear(str(i), 20)) for i in range(3)), bundle("珠宝(孔3)"))
        self.assertFalse(s["blocked"])
        self.assertEqual(s["current"]["ids"], ["0", "1", "2", ""])
        self.assertEqual(s["current"]["total"], 600)
        self.assertEqual(panel.view(s)["deferred"], ["珠宝(孔3)"])
        self.fetch.assert_not_called()
        for i in range(3):
            v = self.do("buy", i, 20)
        self.assertEqual(v["spent"], 600)
        with self.assertRaisesRegex(ValueError, "待补"):
            self.do("finish")
        self.fetch.return_value = {"total": 1, "listings": [gear("d", 25)]}
        v = self.do("replan")
        self.fetch.assert_called_once()
        self.assertEqual(self.fetch.call_args.args[1]["slot"], "珠宝(孔3)")
        self.assertEqual(v["deferred"], [])
        self.assertEqual(v["total"], 850)
        self.assertEqual(sum(r["paid"] for r in v["rows"]), 3)

    def test_jewel_miss_keeps_paid_and_excludes_duplicate(self):
        self.start(bundle("珠宝(孔1)", gear("a", 15)), bundle("珠宝(孔2)", gear("b", 15), gear("a", 15)))
        self.do("buy", 0, 15)
        v = self.do("miss", 1)
        self.assertFalse(v["blocked"])
        self.assertFalse(v["pending"])
        self.assertEqual(v["deferred"], ["珠宝(孔2)"])
        self.assertEqual(v["total"], 150)
        self.assertTrue(v["rows"][0]["paid"])
        self.fetch.assert_called_once()

    def test_jewel_count_precedes_score(self):
        s = self.start(
            bundle("珠宝1", gear("big", 90, quality=100), gear("small", 30, quality=1)),
            bundle("珠宝2", gear("other", 30, quality=1)),
            bundle("珠宝3", gear("third", 30, quality=1)),
            bundle("珠宝4", gear("fourth", 30, quality=1)),
        )
        self.assertEqual(len(s["current"]["deferred"]), 1)
        self.assertNotIn("big", s["current"]["ids"])
        self.assertFalse(s["proposal"])

    def test_jewel_fallback_never_skips_required_gear(self):
        self.assertTrue(
            self.start(bundle("头盔"), bundle("珠宝1", gear("a", 10)), bundle("珠宝2"), required=["头盔"])[
                "blocked"
            ]
        )

    def test_worn_jewel_competes_for_free_and_other_socket_stays_locked(self):
        self.char["slots"] = {
            "珠宝(孔2491)": dict(name="种裔光泽", mods=["点燃强度提高 10%"], worn_jewel=True),
            "珠宝(武器宝石孔)": dict(name="蓝玉", mods=["护甲提高 13%"], worn_jewel=True),
        }
        s = self.start(bundle("珠宝(孔2491)", gear("弱", 5, quality=0)))
        self.assertFalse(s["blocked"])
        self.assertEqual(s["current"]["ids"], ["", ""])
        self.assertEqual(s["current"]["total"], 0)
        self.assertEqual(s["current"]["deferred"], [])
        self.assertEqual(s["bundles"][1]["lock"], "")
        self.assertEqual(len(panel.view(s)["lockedJewels"]), 2)
        self.assertIn("13% increased Armour", panel.translated(s["bundles"][1]["options"][""]))

    def test_jewel_miss_falls_back_to_original_at_same_socket(self):
        self.char["slots"]["珠宝(孔19598)"] = dict(name="原珠宝", mods=[], worn_jewel=True)
        s = self.start(bundle("珠宝(孔19598)", gear("升", 5, quality=95)))
        self.assertEqual(s["current"]["ids"], ["升"])
        v = self.do("miss")
        self.assertFalse(v["blocked"])
        self.assertEqual(v["fixed"], ["珠宝(孔19598) · 原珠宝"])
        self.assertEqual(v["deferred"], [])
        self.assertFalse(v["rows"])

    def test_weighted_market_retries_preserve_hard_filters(self):
        self.search.stop()
        pe = panel.pe
        template = {"暴击率提高 #%": "crit", "火焰伤害提高 #%": "fire", "近战技能等级": "skill"}
        q = {"query": {"filters": {"level": 70}, "stats": [{"type": "and", "filters": [
            {"id": k, "value": {"min": v}} for k, v in (("crit", 15), ("fire", 20), ("skill", 2))
        ]}]}}
        profile = {"stat_weights": {"crit_chance": 0, "inc_fire": 1.4}}
        def page(rows):
            return dict(price_source="实时市集", total=len(rows), listings=rows)
        with patch.object(panel.sl, "_load_cn_stats_map", return_value=template), patch.object(pe.time, "sleep"), \
                patch.object(pe, "_fetch_market_page", side_effect=[
                    page([]), page([gear("expensive", 90)]), page([gear("affordable", 10)])
                ]) as fetch:
            result = pe._fetch_and_pareto_prune(q, {}, "", "", "", 100, offense_profile=profile, budget_ex=50)
        self.assertEqual(result["rounds"], 3)
        self.assertEqual(len(q["query"]["stats"][0]["filters"]), 3)
        second = fetch.call_args_list[1].args[0]["query"]
        self.assertEqual([x["id"] for x in second["stats"][0]["filters"]], ["fire", "skill"])
        third = fetch.call_args_list[2].args[0]["query"]
        self.assertEqual(third["filters"], {"level": 70})
        self.assertEqual(third["stats"][0]["filters"][-1], {"id": "skill", "value": {"min": 2}})
        self.assertEqual(result["listings"][-1]["listing_id"], "affordable")

    def test_no_relaxation_on_failed_query_or_unique(self):
        self.search.stop()
        pe = panel.pe
        q = {"query": {"stats": [{"filters": [{"id": "x", "value": {"min": 10}}]}]}}
        for rarity, total in (("unique", 0), ("rare", None)):
            with patch.object(pe, "_fetch_market_page", return_value={
                "price_source": "市集", "total": total, "listings": []}) as fetch:
                pe._fetch_and_pareto_prune(q, {"rarity": rarity}, "", "", "", 100)
                fetch.assert_called_once()

    def test_all_jewels_missing(self):
        s = self.start(bundle("珠宝1"), bundle("珠宝2"))
        self.assertFalse(s["blocked"])
        self.assertEqual(s["current"]["ids"], ["", ""])
        self.assertEqual(s["current"]["deferred"], [0, 1])
        self.assertIn("珠宝挂单", s["notice"])

    def test_jewel_scope_end_to_end_with_one_empty_market(self):
        items = [{"slot": f"珠宝(孔{i})", "name": "红玉", "rarity": "Rare"} for i in range(4)]

        def market(query, entry, *args, **kwargs):
            slot = entry["slot"]
            if slot == "珠宝(孔3)":
                return {"total": 0, "listings": [], "pareto": [], "price_source": "实时市集"}
            item = gear(slot, 10, price_display="10E", summary="实盘")
            return {"total": 1, "listings": [item], "pareto": [item], "price_source": "实时市集"}

        self.fetch.side_effect = market
        panel.action({"action": "scope", "slots": ["珠宝"]})
        with (
            patch.object(panel, "ENABLED", True),
            patch.object(panel.pe.time, "sleep"),
            patch.object(panel.sl, "_load_my_character_full", return_value=self.char),
            patch.object(panel.sl, "_load_intel_economy", return_value={}),
            patch.object(panel.pe.wa, "get_or_build_weight_profile", return_value={}),
            patch.object(panel.pe, "_apply_pob2_batch_eval_to_bundles"),
        ):
            out = panel.pe.run_optimize_budget_purchase(None, "1D", items=items)
        view = panel.view(panel.read())
        self.assertTrue(out["purchase_panel"])
        self.assertIn("待补", out["status"])
        self.assertFalse(view["blocked"])
        self.assertEqual(view["deferred"], ["珠宝(孔3)"])
        self.assertEqual(len(view["rows"]), 3)
        self.assertEqual(self.fetch.call_count, 4)
