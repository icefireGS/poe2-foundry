import copy
import time
import unittest

import p2f_joint_search as joint
import p2f_premium as premium
from p2f_weapon_market import pob_choice
from procurement_oracle import fixture
import p2f_portfolio as portfolio


def state():
    return dict(div=10,budget=20000,prior=0,paid={},retired=[],excluded=[],goal="balanced")


def plan(price,damage,life):
    before=dict(main_skill="Ice Shot",dps_after=100,ehp_after=100)
    return dict(total=price,pob=dict(before=before,after=dict(before,dps_after=damage,ehp_after=life)))


class PremiumTests(unittest.TestCase):
    def test_band_filters_and_sparse(self):
        query={"query":{"type":"宝石戒指","stats":[{"type":"count"}]},"sort":{"price":"asc"}}
        saved=copy.deepcopy(query)
        b=dict(slot="左戒",lock=None,entry={"rarity":"rare"},query=query,
               options={"":{},"one":{"price_ex":1200}})
        s=dict(state(),bundles=[b])
        requests=list(joint.upper_band(s))
        self.assertEqual(len(requests),5)
        bands=[r["query"]["filters"]["trade_filters"]["filters"]["price"] for i,r in requests]
        self.assertIn(dict(option="divine",min=100.01,max=150),bands)
        self.assertEqual(query,saved)
        self.assertTrue(all(r["query"]["stats"]==query["query"]["stats"] for _,r in requests))
        b["options"].update(two=dict(price_ex=1300),three=dict(price_ex=1400))
        self.assertEqual(len(list(joint.upper_band(s))),4)
        s["paid"]["other"]=11000
        self.assertFalse(list(joint.upper_band(s)))

    def test_allocations(self):
        def bundle(k,price,d,e):
            return dict(lock=None,required=False,options={"":{},k:dict(price_ex=price,
                         fit=dict(trial=dict(dps=d,ehp=e)))})
        s=dict(state(),bundles=[bundle("x",800,20,0),bundle("y",700,0,20),
                                bundle("x",800,0,30),bundle("w",1600,40,10)])
        pins=list(premium.allocations(s,list(portfolio.choices(s))))
        self.assertIn({0:"x",1:"y"},pins)
        self.assertTrue(all(len(set(p.values()))==len(p) for p in pins))
        self.assertFalse(any(3 in p and len(p)>1 for p in pins))
        s["excluded"]=["y"]
        self.assertFalse(any(1 in p for p in premium.allocations(s,list(portfolio.choices(s)))))

    def test_marginal_on_incremental_price(self):
        cheap=plan(5000,300,300)
        costly=plan(15000,306,306)
        self.assertIs(pob_choice([cheap,costly],"balanced",20000),costly)
        comparison={}
        self.assertIs(pob_choice([cheap,costly],"balanced",20000,premium_cash=20000,comparison=comparison),cheap)
        self.assertEqual(comparison,dict(extra_ex=1000,dps=2,ehp=2))
        strong=plan(15000,340,320)
        self.assertIs(pob_choice([cheap,strong],"balanced",20000,premium_cash=20000),strong)
        costly["preference_hits"]=1
        self.assertIs(pob_choice([cheap,costly],"balanced",20000,premium_cash=20000),costly)

    def test_budget_and_paid(self):
        s=fixture(5,"low")
        s.update(div=1,budget=2000,goal="balanced")
        plans=[]
        portfolio.seeds(s,plans,time.monotonic()+5)
        self.assertTrue(plans)
        for p in plans:
            self.assertTrue(portfolio.feasible(s,p))
            self.assertEqual(p["ids"][1],"shared")

    def test_dense_routes(self):
        stats={"explicit."+key:dict(text=key+"抗性",roll=40,side="suffix") for key in "火冰电"}
        for row,label in zip(stats.values(),joint.LABELS.values()):
            row["text"]=label+"抗性"
        stats["explicit.int"]=dict(text="智慧",roll=30,key="int_stack",side="suffix")
        gap=dict(fire=60,cold=70,light=50,int=40)
        routes=list(joint.dense_routes(stats,dict(slot="左戒"),gap))
        self.assertEqual(len(routes),2)
        self.assertTrue(all(len(r["ids"])==3 for r in routes))
        self.assertIn("explicit.int",routes[0]["ids"])
        self.assertFalse(list(joint.dense_routes(stats,dict(slot="左戒"),dict(fire=10))))

    def test_continuity_needs_both_damage_and_leech(self):
        stats={"explicit.phys":dict(key="flat_phys",roll=20,side="prefix"),
               "explicit.fire":dict(key="flat_fire",roll=30,side="prefix")}
        worn=dict(mods=["Adds 12 to 20 Physical Damage to Attacks","Adds 13 to 28 Fire Damage to Attacks",
                        "8% of Physical Attack Damage Leeched as Mana"])
        self.assertIsNone(joint.premium_continuity(dict(slot="手套"),stats,worn))
        stats["explicit.mana"]=dict(text="物理攻击伤害转化为魔力偷取",roll=5,side="suffix")
        route=joint.premium_continuity(dict(slot="手套"),stats,worn)
        self.assertEqual(set(route["ids"]),set(stats))
        self.assertEqual(route["minimums"]["explicit.mana"],1)

    def test_sunk_cost_and_probe_exclusions(self):
        s=dict(state(),paid={"p":10000},excluded=["gone"])
        self.assertEqual(premium.available(s),10000)
        offers=[(k,dict(quality=score,price_ex=300)) for k,score in
                [("p",100),("gone",110),("ok",10)]]
        self.assertEqual(premium.probe_keys(s,offers),["ok"])
        self.assertEqual(premium.available(dict(s,budget=19999)),0)
        keep=plan(10000,100,100)
        tiny=plan(10100,100.5,100)
        self.assertIs(pob_choice([keep,tiny],"balanced",20000,premium_cash=10000),tiny)

    def test_ordinary_repair_preserves_paid_and_required(self):
        from p2f_joint_transition import ordinary_pool
        s=state()
        s["bundles"]=[dict(lock="bought",required=True,options={
            "":{}, "bought":{"premium":True}, "fresh":{"premium":True}, "cheap":{}})]
        original=copy.deepcopy(s)
        base=ordinary_pool(s)
        self.assertEqual(s,original)
        self.assertEqual(set(base["bundles"][0]["options"]),{"","bought","cheap"})
        self.assertTrue(base["bundles"][0]["required"])
        self.assertIsNone(ordinary_pool(base))
