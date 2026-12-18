import time
import unittest
from unittest.mock import patch

import p2f_joint_search as joint
import p2f_portfolio as baskets
import p2f_purchase_panel as panel
import procurement_oracle as oracle


class PortfolioTests(unittest.TestCase):
    def test_forcing_is_not_ownership(self):
        s = oracle.fixture(5, "low")
        s["budget"] = 999
        for forced in ({1:""}, {2:"shared"}, {2:"2-2"}):
            self.assertIsNone(baskets.solve(dict(s, _forced=forced)))
        s["bundles"][0]["options"]["0-2"]["stale_reserved"] = True
        self.assertNotIn("0-2", next(baskets.choices(s)))
        self.assertIsNone(baskets.solve(dict(s, _forced={0:"0-2"})))

    def test_impossible_orders(self):
        for mode in ("cash", "duplicate", "excluded"):
            s = oracle.fixture(1, "high")
            if mode == "cash":
                s["budget"] = 0
            elif mode == "duplicate":
                for b in s["bundles"][1:]:
                    b.update(required=True, options={k:v for k,v in b["options"].items() if k in ("","shared")})
            else:
                s["excluded"].extend(["0-1","0-2"])
            self.assertFalse(list(oracle.enumerate_all(s)))
            plans = []
            baskets.seeds(s, plans, time.monotonic()+5)
            self.assertEqual(plans, [])
            self.assertIsNone(baskets.solve(s))

    def test_physical_slots(self):
        char = dict(character_snapshot=True, slots={"珠宝(孔1)":{}}, passive_tree={"node_ids":[2,3]})
        names = ["手套2", "第4武器组", "戒指3", "珠宝(孔1)", "珠宝(孔1)", "珠宝(孔2)", "珠宝(孔3)", "珠宝(孔4)", "左戒", "左戒"]
        with patch("p2f_build_importer._load_local_passive_graph", return_value={
                "nodes":{"2":{"is_jewel_socket":True},"3":{}}}):
            actual = panel.restrict([dict(slot=k) for k in names],char,[])
        self.assertEqual([e["slot"] for e in actual], ["珠宝(孔1)", "珠宝(孔2)", "左戒"])

    def test_multiple_repairs(self):
        stats = {f"explicit.{k}":dict(text=joint.LABELS[k]+"抗性",roll=43, key="resists")
                 for k in ("fire","cold","light")}
        stats["explicit.mana"] = dict(key="mana_regen",roll=45)
        with patch("p2f_affix_rules.fits",return_value=True):
            q = joint.spread_route(stats,dict(slot="右戒"),dict(cold=72,fire=47))
            self.assertEqual(q["minimums"],{"explicit.fire":25,"explicit.cold":35,"explicit.mana":30})
            self.assertIsNone(joint.spread_route(stats,dict(slot="右戒"),dict(cold=72)))

    def test_spirit_net_gain(self):
        stats = {"explicit.s":dict(key="spirit",roll=55),
                 "explicit.c":dict(text=joint.LABELS["cold"]+"抗性",roll=40)}
        worn = dict(global_stats=dict(spirit=25))
        gaps = dict(spirit=20, cold=33)
        self.assertEqual(joint.spirit_route(stats,worn,gaps)["minimums"],{"explicit.s":45,"explicit.c":33})
        self.assertEqual(joint.spirit_route(stats,worn,gaps,True)["minimums"],{"explicit.s":27})
        self.assertIsNone(joint.spirit_route({},worn,gaps))

    def test_frontier_separates_cost_sustain_and_missing(self):
        def row(d, price, regen=10):
            st = dict(ManaCost=2,ManaPerSecondCost=4,ManaUnreserved=30,ManaRegenRecovery=regen)
            before = dict(main_skill="x", dps_after=100,ehp_after=100,stats=st)
            return dict(total=price,pob=dict(before=before,after=dict(before,dps_after=d)))
        best, weak, cheap, sustain = row(120,3), row(119,4), row(110,1), row(119,4,20)
        self.assertEqual(baskets.frontier([best,weak,cheap,sustain,{}]),[best,cheap,sustain,{}])

    def test_measured_cross(self):
        s = oracle.fixture(2, "low")
        s["budget"] = 999
        plans = []
        for b in s["bundles"]:
            for o in b["options"].values():
                o["delta"] = dict.fromkeys(o["delta"],0)
        for ids in (["0-2","",""],["","","2-2"]):
            p = baskets.solve(dict(s,_forced=dict(enumerate(ids))))
            oracle.measure(s,p)
            plans.append(p)
        new = baskets.refine(s,plans,plans[:],time.monotonic()+8)
        self.assertIn(["0-2","","2-2"],[p["ids"] for p in new])
        self.assertTrue(all("pob" not in p for p in new))

    def test_mana_repair(self):
        b = dict(slot="左戒",entry=dict(slot="左戒",rarity="rare"),query={"query":{}},
                 lock=None,options={"":{"own":{}}})
        s = dict(bundles=[b,dict(b,lock="")],profile={},paid={},retired=[],prior=0,budget=100,excluded=[])
        before = dict(main_skill="x",dps_after=10,ehp_after=10,metrics=dict(ManaCost=10))
        after = dict(before,dps_after=12,metrics=dict(ManaCost=20))
        stats = {"explicit.m":dict(key="mana_regen",roll=60),
                 "explicit.f":dict(key="flat_fire",roll=20,weight=1)}
        with patch("p2f_affix_pools.for_item",return_value={"item_stats":stats}), patch(
                "p2f_affix_rules.fits",return_value=True):
            routes = joint.feedback_routes(s,[dict(pob=dict(before=before,after=after))])
        self.assertEqual(len(routes),1)
        i,key,query = routes[0]
        self.assertEqual((i,key),(0,"mana_regen"))
        self.assertEqual(len(query["query"]["stats"][0]["filters"]),2)

    def test_unknown_passives_are_frozen_not_bridges(self):
        import p2f_expert_pob as expert
        root = expert.ET.fromstring('<PathOfBuilding><Build className="X"/><Tree>'
                                    '<Spec nodes="1,2,999"/></Tree></PathOfBuilding>')
        graph = {"nodes":{str(i):dict(n="ordinary",asc="",t="小天赋") for i in range(1,4)},
                 "class_groups":[dict(start="1",names=["X"])],
                 "_adj":{"1":["2","3"],"2":["1"],"3":["1"]}}
        frozen = []
        with patch.object(expert.tree.bi,"_load_local_passive_graph",return_value=graph), patch.object(
                expert.tree,"neighbors",return_value=[{"1","3"}]):
            trial = list(expert.tree_trials(root,None,frozen=frozen))[0][1]
            self.assertEqual(frozen,["999"])
            self.assertEqual(set(expert.tree.spec_of(trial).get("nodes").split(",")),{"1","3","999"})
            with self.assertRaises(ValueError):
                list(expert.tree_trials(root,[dict(remove="999",add="3")]))
            graph["_adj"]["1"] = ["3"]
            with self.assertRaises(ValueError):
                list(expert.tree_trials(root,None))

    def test_sustain_neighbor_is_only_a_proposal(self):
        stats = dict(ManaCost=5,ManaPerSecondCost=10,ManaUnreserved=100,ManaRegenRecovery=9)
        before = dict(main_skill="x",dps_after=10,ehp_after=10,stats=stats)
        after = dict(before,dps_after=11,stats=dict(stats,ManaRegenRecovery=8))
        bundle = dict(slot="左戒",lock=None,options={"":{}, "a":dict(mods=["魔力再生率提高 45%"])})
        parent = dict(ids=[""],pob=dict(before=before,after=after))
        result = set(baskets.sustain_neighbors(dict(bundles=[bundle]),[parent],[["","a"]]))
        self.assertEqual(result,{("a",)})
        self.assertEqual(parent["ids"],[""])

    def test_keep_leech_on_a_resistance_repair(self):
        stats = {"explicit.l":dict(text="物理攻击伤害的 #% 转化为魔力偷取",roll=6),
                 "explicit.c":dict(text="冰霜抗性",roll=40),
                 "explicit.f":dict(text="火焰抗性",roll=40)}
        with patch("p2f_affix_rules.fits", return_value=True):
            routes = list(joint.resource_routes(stats,dict(slot="左戒"),
                          dict(mods=["5% of Physical Attack Damage Leeched as Mana"]),
                          dict(spirit=80,cold=61,fire=42)))
        self.assertEqual(routes[0][1],"continuity_repair")
        self.assertIn("explicit.l",routes[0][2]["ids"])
        self.assertEqual(routes[1][1],"spread_repair")

    def test_mana_compensation_is_only_a_control(self):
        s = oracle.fixture(2,"low")
        s.update(budget=999,_economy=True,_sustain_control=True)
        for b in s["bundles"]:
            for o in b["options"].values():
                o["delta"] = dict.fromkeys(o["delta"],0)
        s["bundles"][0]["options"]["0-1"]["fit"]["mana_delta"] = -2
        s["bundles"][2]["options"]["2-2"]["fit"]["mana_delta"] = 3
        s["_forced"] = {0:"0-1",1:"",2:""}
        self.assertIsNone(baskets.solve(s))
        self.assertTrue(baskets.solve(dict(s,_sustain_control=False)))
        s["_forced"][2] = "2-2"
        self.assertTrue(baskets.solve(s))
