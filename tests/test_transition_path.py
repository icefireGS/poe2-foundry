import copy
import json
import time
import unittest

from procurement_oracle import fixture
from procurement_pair_benchmark import production_choice
from p2f_transition_path import paths, entry_budget
from p2f_incumbent import record, restore
from p2f_purchase_solver import solve


class StageTests(unittest.TestCase):
    def state(self):
        s=fixture(6,"low")
        s.update(budget=500,div=100,xml="buyer")
        for b in s["bundles"]:
            for o in b["options"].values():
                o.update(holes=0,free=0,rarity="rare")
                o["delta"]=dict.fromkeys(o["delta"],0)
        return s

    def test_preserve_chaos_before_pinning_best_repair(self):
        s=self.state()
        s["base"]["cold"]=30
        first=s["bundles"][0]
        first["options"]["0-1"]["delta"].update(cold=45,chaos=-5)
        first["options"]["0-2"]["delta"].update(cold=25)
        p=solve(dict(s,_economy=True,_progressive=True,_stage_limit=1),allow_shortfall=True)
        self.assertEqual(p["ids"],["0-2","",""])
        self.assertEqual(p["res_gaps"],{"cold":20})
        s["bundles"][1]["lock"]=""
        ps=list(paths(s,[{}],0,None,time.monotonic()+8))
        self.assertTrue(ps)
        self.assertTrue(all(x["ids"][1]=="" and x["ids"][0]!="0-1" for x in ps))

    def test_limits(self):
        s=self.state()
        self.assertTrue(entry_budget(s))
        for changes in (dict(budget=1001),dict(div=None),dict(jewels_only=True),dict(prior=500)):
            self.assertFalse(entry_budget(dict(s,**changes)))

    def test_expansion_and_stale_inputs(self):
        s=self.state()
        p=solve(dict(s,_forced={0:"0-1",1:"",2:""}))
        p.update(pob={"after":"old"},joint_setup={"swap":{"remove":"1","add":"2"}},
                 transfers={"123":"int"})
        saved=json.loads(json.dumps([record(s,p)]))
        opts=s["bundles"][0]["options"]
        opts["new"]=dict(opts["0-1"],price_ex=1,quality=999)
        replay,=restore(s,saved)
        self.assertNotIn("pob",replay)
        self.assertEqual(replay["transfers"],p["transfers"])
        self.assertEqual(replay["joint_setup"],p["joint_setup"])
        replay["ids"].clear()
        self.assertEqual(next(restore(s,saved))["ids"],p["ids"])
        for edit in (dict(excluded=["0-1"]),dict(budget=1),dict(xml="other"),dict(floors={"life":1})):
            self.assertFalse(list(restore(dict(s,**edit),saved)))
        for edit in (dict(price_ex=100),dict(mods=["changed"]),dict(stale_reserved=True)):
            other=copy.deepcopy(s)
            other["bundles"][0]["options"]["0-1"].update(edit)
            self.assertFalse(list(restore(other,saved)))
        s["bundles"][0]["lock"]=""
        self.assertFalse(list(restore(s,saved)))

    def test_no_downgrade(self):
        good=dict(gain=[5,4],cost=40,costs_ok=True)
        risky=dict(gain=[-1,50],cost=1,costs_ok=True)
        data=dict(goal="defense",budget=.5,candidates=[good,risky],joint_verified=True)
        self.assertEqual(production_choice(data,False,369),good)

    def test_stage_report_separate_from_upgrade(self):
        from procurement_portfolio_report import summarize
        from unittest.mock import patch
        from pathlib import Path
        step=dict(gain=(4,10),spent=140,slots=["左戒","腰带"],before=[71,78,101],after=[59,28,74],reduced=89)
        case=dict(budget=.5,goal="balanced",progress=step,solved=10,frontier=1,valid=0)
        data=dict(cases=[case],bd=dict(skill="Ice Shot",dps=100,ehp=200),levels=[75,96])
        def read(file):
            return data if file.name=="portfolio.json" else dict(rates={"divine":369})
        with patch("procurement_portfolio_report.load",side_effect=read):
            row,=summarize(Path("."))
            self.assertEqual(row["status"],"transition")
            self.assertEqual(row["remaining_res"],"59/28/74")
            step["after"][0]=72
            with self.assertRaises(ValueError):
                list(summarize(Path(".")))

    def test_missing_attributes_require_cross_slot_repair(self):
        import p2f_transition_path as path
        from unittest.mock import patch
        stats={"explicit."+str(i):dict(key=k,text=t,roll=120)
               for i,(k,t) in enumerate([("life","生命"),("resists","火焰抗性"),("resists","混沌抗性")])}
        args=(dict(slot="腰带"),stats,dict(own=dict(chaos=7)))
        other=[dict(fire=28)]
        before=dict(stats=dict(Int=82,ReqInt=137,FireResist=4))
        with patch("p2f_affix_rules.fits",return_value=True):
            route=path.complement(*args,before,other)
            self.assertEqual(sorted(route["minimums"].values()),[7,28,95])
            self.assertIsNone(path.complement(*args,before,[]))
            self.assertIsNone(path.complement(*args,dict(stats=dict(FireResist=4)),other))
