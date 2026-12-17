import unittest
import xml.etree.ElementTree as ET

import p2f_passive_policy as policy
import p2f_tree_optimizer as opt


def state(mechanism, passive, gear="锁定甲"):
    return {
        "tree_context": {"reviews": {"mechanism": mechanism, "passive": passive}},
        "current": {"ids": ["a"]},
        "bundles": [{"options": {"a": {"name": gear}}}],
    }


class PassivePolicyTests(unittest.TestCase):
    def test_expert_records_stay_with_the_build(self):
        clean, review = policy.extract(
            '分析结果\n<P2F_CORE>[{"id":"12","kind":"required","reason":"移除后不能触发"}]</P2F_CORE>'
        )
        self.assertEqual(clean, "分析结果")
        token = policy.REPORTS.set({"mechanism": review, "fingerprint": policy.fingerprint("test")})
        try:
            self.assertEqual(policy.current("test")["mechanism"], review)
            self.assertFalse(policy.current("other"))
        finally:
            policy.REPORTS.reset(token)
        self.assertFalse(policy.current("test"))
        self.assertEqual(policy.extract("报告<P2F_CORE>[截断"), ("报告", None))

    def test_required_and_conditional_are_checked_against_final_gear(self):
        yes = {"kind": "required", "reason": "失去触发"}
        gate = {"kind": "conditional", "item": "锁定甲", "when": "equipped", "reason": "该装备需要触发"}
        s = state({"1": yes, "2": gate, "3": yes}, {"1": yes, "2": yes, "3": {"kind": "benefit"}})
        self.assertEqual(policy.agreed(s), {"1", "2"})
        s["bundles"][0]["options"]["a"]["name"] = "替代甲"
        self.assertEqual(policy.agreed(s), {"1"})
        gate["when"] = "absent"
        self.assertEqual(policy.agreed(s), {"1", "2"})

    def test_priorities_do_not_define_core(self):
        s = state(None, None)
        s["tree_context"]["seed"] = {"priority_node_ids": ["1", "2"]}
        n = {"1": {"t": "核心天赋"}, "2": {"is_notable": True}, "3": {"t": "基石天赋"}}
        locks, optional, reviewed = policy.classify(s, set(n), n)
        self.assertEqual(list(locks), ["3"])
        self.assertEqual(optional, ["1", "2"])
        self.assertFalse(reviewed)

    def test_route_exchange_preserves_core_and_pays_full_cost(self):
        nodes = {i: {"t": "小天赋", "s": []} for i in "0123456789AB"}
        for i in "16B":
            nodes[i]["t"] = "核心天赋"
        adj = {i: [] for i in nodes}
        for path in ["0123456", "1789AB"]:
            for a, b in zip(path, path[1:]):
                adj[a].append(b)
                adj[b].append(a)
        g = {"nodes": nodes, "_adj": adj}
        self.assertEqual(opt.branch_trials(g, "0", set("123456"), {"1"}, {"B"}), [set("1789AB")])
        self.assertFalse(opt.branch_trials(g, "0", set("123456"), {"1", "6"}, {"B"}))

    def test_conditional_effects_are_mutually_isolated(self):
        base = '<PathOfBuilding><Config activeConfigSet="1"><ConfigSet id="1"><Input name="conditionEnemyLowLife" boolean="true"/><Input name="conditionEnemyHeavyStunned" boolean="true"/><Input name="conditionIgnited" boolean="true"/></ConfigSet></Config></PathOfBuilding>'
        for label, conditions in opt.CONDITIONS.items():
            out = ET.fromstring(opt.scenario_xml(base, label))
            self.assertEqual(
                {el.get("name") for el in out.findall(".//Input")}, set(conditions) | {"conditionIgnited"}
            )
