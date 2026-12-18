import copy
import time
import unittest
from unittest.mock import patch
import xml.etree.ElementTree as ET

import p2f_joint_transition as bridge
import p2f_joint_search as joint
import p2f_portfolio as portfolio
from procurement_oracle import fixture


XML = """<PathOfBuilding><Build className="X" mainSocketGroup="1"/>
<Skills><Skill><Gem nameSpec="Ice Nova"/></Skill><Skill><Gem nameSpec="Aura"/></Skill></Skills>
<Tree><Spec nodes="10,11,999"><URL>stale</URL><WeaponSet1 nodes="10"/></Spec></Tree></PathOfBuilding>"""
CHOICE = dict(group=2,skill="Aura",remaining=18,released=30)
SWAP = dict(remove="11",add="12",label="11 → 12")


class TestJointTransition(unittest.TestCase):
    def test_setup_replay_and_confirmation(self):
        setup=dict(reservation=CHOICE,swap=SWAP)
        state=dict(xml=XML,tree_context=dict(seed=dict(node_ids=["10","11","999"])))
        proposal=dict(joint_setup=setup)
        root=ET.fromstring(bridge.apply(XML,setup))
        self.assertEqual(root.findall("./Skills/Skill")[1].get("enabled"),"false")
        spec=root.find("./Tree/Spec")
        self.assertEqual(set(spec.get("nodes").split(",")),{"10","12","999"})
        self.assertIsNone(spec.find("URL"))
        self.assertEqual(spec.find("WeaponSet1").get("nodes"),"10")
        self.assertNotIn("confirmed_reservation",state)
        bridge.confirm(state,proposal)
        self.assertEqual(state["confirmed_reservation"],CHOICE)
        self.assertEqual(state["tree_context"]["seed"]["node_ids"],["10","12","999"])
        with self.assertRaises(ValueError):
            bridge.confirm(state,proposal)
        bridge.reset(state)
        self.assertNotIn("confirmed_reservation",state)
        self.assertEqual(state["tree_context"]["seed"]["node_ids"],["10","11","999"])
        self.assertEqual(state["xml"],XML)

    def test_stale_and_main_skill(self):
        for choice in (dict(CHOICE,skill="New"),dict(CHOICE,group=1,skill="Ice Nova")):
            with self.assertRaises(ValueError):
                bridge.apply(XML,dict(reservation=choice))
        with self.assertRaises(ValueError):
            bridge.apply(XML,dict(swap=dict(SWAP,remove="14")))

    def test_protected_skills_and_nodes(self):
        candidate = ET.fromstring(XML.replace("10,11,999","10,12,999"))
        with patch.object(joint,"spirit_review",return_value=[CHOICE]), patch.object(
                bridge.expert,"tree_trials",return_value=[("swap",candidate,None,None)]), patch.object(
                bridge.ev,"batch",return_value={"batch":{}}) as batch:
            state=dict(profile=dict(core_skills=["aura"],core_nodes=[11]))
            options=bridge.configurations(XML,state,dict(metrics=dict(SpiritUnreserved=-12)))
            self.assertEqual(options,[{}])
            batch.assert_not_called()

    def test_safety(self):
        metrics=dict(SpiritUnreserved=1,LifeCost=0,ManaCost=10,ManaPerSecondCost=20,
                     ManaUnreserved=100,ManaRegenRecovery=21,ChaosResist=30)
        before=dict(main_skill="Ice Nova",dps_after=100,ehp_after=100,metrics=metrics)
        attrs=dict(Str=40,Int=80,Dex=20,ReqStr=40,ReqInt=80,ReqDex=20)
        after=dict(before,dps_after=120,ehp_after=110,attributes=attrs,res=[75]*3)
        s=dict(goal="balanced",budget=100,paid={},prior=0,retired=[],bundles=[],excluded=[])
        p=dict(total=30,ids=[],pob=dict(before=before,after=after))
        self.assertTrue(bridge.safe(s,p))
        for changes in (dict(res=[74]*3),dict(dps_after=99),dict(main_skill="Other"),
                        dict(attributes=dict(attrs,ReqDex=21)),dict(metrics=dict(metrics,SpiritUnreserved=-1)),
                        dict(metrics=dict(metrics,ManaCost=120))):
            self.assertFalse(bridge.safe(s,dict(p,pob=dict(before=before,after=dict(after,**changes)))))

    def test_joint_budget_and_locks(self):
        s=fixture(5,"low")
        s["budget"]=500
        for b in s["bundles"]:
            for o in b["options"].values():
                o["delta"]=dict.fromkeys(o["delta"],0)
                o["rarity"]="rare"
        s["bundles"][0]["required"]=True
        s["bundles"][0]["options"]["0-1"]["measured_spirit"]=15
        original=copy.deepcopy(s)
        plans=list(bridge.controls(s,[{},dict(reservation=CHOICE)],-12,None,time.monotonic()+6))
        self.assertTrue(plans)
        for p in plans:
            self.assertTrue(portfolio.feasible(s,p))
            self.assertEqual(p["ids"][1],"shared")
            self.assertLessEqual(p["total"],s["budget"])
        self.assertEqual(s,original)
        self.assertNotEqual(portfolio.signature(plans[0]),portfolio.signature(dict(plans[0],joint_setup={"swap":SWAP})))

    def test_leech_without_spirit_gap(self):
        stats={"explicit.a":dict(text="物理攻击伤害的 #% 转化为生命偷取",roll=6),
               "explicit.b":dict(text="闪电抗性",roll=40)}
        with patch("p2f_affix_rules.fits",return_value=True):
            route=joint.continuity_route(stats,dict(slot="手套"),
                    dict(mods=["3% of Physical Attack Damage Leeched as Life"]),dict(light=60))
        self.assertEqual(set(route["ids"]),set(stats))

    def test_reserved_sockets_are_real(self):
        from tests.test_augments import candidate,item,order
        gem=dict(candidate("helmet","身躯符文",1,1),regen_control=True)
        state=order("头盔",{"":item(holes=1)},[gem])
        self.assertIsNone(bridge.solve(dict(state,_regen_sockets=2)))
        self.assertEqual(len(bridge.solve(dict(state,_regen_sockets=1))["placements"]),1)

    def test_repair_measured_attribute_gap(self):
        before=dict(main_skill="Ice Nova",dps_after=100,ehp_after=100,metrics=dict(SpiritUnreserved=-12))
        after=dict(before,dps_after=110,metrics=dict(SpiritUnreserved=18),attributes=dict(Str=31,ReqStr=35))
        state=dict(goal="balanced",budget=100,paid={},prior=0,retired=[],bundles=[],excluded=[],extra={})
        plan=dict(total=30,ids=[],pob=dict(before=before,after=after),stats=dict(str=40),
                  joint_setup=dict(reservation=CHOICE))
        with patch.object(bridge,"solve",return_value=dict(total=31,ids=[])) as solve, patch.object(
                bridge.staged,"economical",return_value=None):
            fixed=list(bridge.corrections(state,[plan],None,time.monotonic()+5))
        self.assertEqual(solve.call_args.args[0]["extra"],dict(str=44))
        self.assertEqual(fixed[0]["joint_setup"],plan["joint_setup"])
        self.assertEqual(state["extra"],{})

    def test_complement_reuses_only_gear(self):
        stats=dict(main_skill="Ice Nova",dps_after=100,ehp_after=100,metrics={})
        plan=dict(ids=[],total=40,pob=dict(before=stats,after=dict(stats,ehp_after=105)),token="old")
        state=dict(budget=50,bundles=[],retired=[],paid={},prior=0)
        original=copy.deepcopy(plan)
        with patch.object(bridge.ev,"tradeoffs",return_value=[]):
            trials=list(bridge.complement(state,[plan],[{},dict(swap=SWAP),dict(reservation=CHOICE)]))
        self.assertEqual(trials,[dict(ids=[],total=40,joint_setup=dict(swap=SWAP))])
        self.assertEqual(original,plan)
