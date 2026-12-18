import copy
import unittest
from unittest.mock import Mock, patch
from urllib.error import HTTPError

import p2f_joint_search as joint
import p2f_pob_calc as pc
import p2f_premium as premium
import p2f_procurement_expert as pe
import p2f_purchase_solver as solver
from procurement_oracle import fixture


class WideTests(unittest.TestCase):
    def test_caster_and_mandatory(self):
        stats={"explicit."+k:dict(roll=50,weight=w,key=k,side="前缀")
               for k,w in (("life",2),("flat_light",3),("inc_cold",1))}
        base=dict(query=dict(stats=[dict(type="and",filters=[dict(id="explicit.life")]),
                                    dict(type="not",filters=[dict(id="bad")]),
                                    dict(type="count",filters=[])]))
        saved=copy.deepcopy(base)
        q=premium.upgrade_query(base,dict(slot="左戒",max_prefixes=2),dict(item_stats=stats),True)
        self.assertEqual(base,saved)
        self.assertEqual(q["sort"],{"stat.explicit.inc_cold":"desc"})
        self.assertEqual(q["query"]["stats"][:2],base["query"]["stats"][:2])
        self.assertFalse(premium.caster_setup([dict(slot="主手武器",base_type="Quarterstaff")]))
        self.assertTrue(premium.caster_setup([dict(slot="主手武器",base_type="Mage Wand")]))

    def test_first_band_distributed(self):
        s=fixture(6,"low")
        s.update(div=10,budget=20000)
        for b in s["bundles"]:
            b["query"]={"query":{"type":"rare"}}
        rows=list(joint.upper_band(s))
        self.assertEqual(len(set(i for i,_ in rows[:3])),3)
        s["bundles"][2]["lock"]=""
        self.assertFalse(any(i==2 for i,_ in joint.upper_band(s)))

    def test_split_and_reassemble(self):
        class Fake:
            def request(self,path,manifest,pin,timeout):
                return {"ok":True,"batch":dict(manifest)}
            def close(self):
                pass
        with patch.object(pc,"_Worker",Fake),patch.object(pc,"_can_split",return_value=True),patch.object(pc,"_wide_batch",return_value=True):
            s=pc._Search()
            cases=[(str(i),i) for i in range(83)]
            self.assertEqual(list(s.request(None,cases,False,1)["batch"].items()),cases)
            self.assertEqual(len(s.extra),2)
            s.extra[1].request=lambda *a:dict(ok=False,error="timeout")
            self.assertFalse(s.request(None,cases,False,1)["ok"])
            s.close()

    def test_exact_replay(self):
        s=pc._Search()
        def calculate(path,manifest,pin,timeout):
            return dict(ok=True,batch={k:dict(stats={"damage":v}) for k,v in manifest})
        s.request=Mock(side_effect=calculate)
        first=s.measured("",[("a",1),("b",2)],False,1,["x","y"],"base")
        first["batch"]["a"]["stats"]["damage"]=99
        second=s.measured("",[("c",1),("d",4)],False,1,["x","z"],"base")
        self.assertEqual(s.request.call_args.args[1],[("d",4)])
        self.assertEqual(second["batch"]["c"]["stats"]["damage"],1)
        s.measured("",[("c",1),("d",4)],False,1,["x","z"],"other")
        self.assertEqual(len(s.request.call_args.args[1]),2)

    def test_model_identity(self):
        lp=solver.lp
        @pc.warm_search
        def run():
            for bound in (3,3,5):
                model=lp.LpProblem("test",lp.LpMinimize)
                x=lp.LpVariable("x",0,10,cat="Integer")
                model+=x>=bound
                model+=x
                self.assertEqual(solver._solve_model(model,2),lp.LpStatusOptimal)
                self.assertEqual(x.value(),bound)
            self.assertEqual(len(pc._session.get().solved_models),2)
        run()
        self.assertIsNone(pc._session.get())

    def test_long_market_cooldown(self):
        op=Mock()
        url="https://example.invalid/search"
        op.open.side_effect=HTTPError(url,429,"",{"Retry-After":"1800"},None)
        with patch.object(pe,"_trade_cooldown",{}):
            for slot in ("ring","gloves"):
                self.assertIsNone(pe._trade2_http_json(op,url+"/"+slot,{"Cookie":"test"}))
            self.assertEqual(op.open.call_count,1)

    def test_short_first_pass_keeps_both_price_regions(self):
        s=fixture(6,"low")
        s.update(div=10,budget=20000)
        s["profile"]["affix_pools"]={"fixture":True}
        for b in s["bundles"]:
            b["query"]={"query":{"type":"rare"}}
        life={"explicit.life":dict(key="life",roll=120,weight=1,side="前缀")}
        with patch("p2f_affix_pools.for_item",return_value=dict(item_stats=life)):
            rows=list(joint.upper_band(s))
        caps={r["query"]["filters"]["trade_filters"]["filters"]["price"]["max"] for _,r in rows[:3]}
        self.assertEqual(caps,{100,200})

    def test_double_deficit_suffixes(self):
        stats={"explicit."+k:dict(text=label+"抗性",key="resists",roll=40,side="后缀")
               for k,label in joint.LABELS.items()}
        stats["explicit.life"]=dict(text="生命上限",key="life",side="前缀",roll=105)
        route=next(joint.dense_routes(stats,dict(slot="腰带"),dict(spirit=40,cold=46,light=61)))
        self.assertEqual(set(route["ids"]),{"explicit.cold","explicit.light","explicit.life"})
