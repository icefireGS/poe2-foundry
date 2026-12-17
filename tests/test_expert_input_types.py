import json
import unittest
from unittest.mock import Mock

import agent_demo as agent
import p2f_weapon_sets as ws
import p2f_weight_architect as wa


class ExpertInputTypes(unittest.TestCase):
    def test_weapon_set_inputs(self):
        for value in ("1/2", [1, "2"], {"set1": True, "set2": True, "set3": "false"}, "[1, 2]"):
            self.assertEqual(ws.binding_ids(value), [1, 2])
        self.assertEqual(ws.binding_ids(2), [2])
        self.assertEqual(ws.binding_ids("12"), [])
        self.assertEqual(ws.binding_ids(None), [])

    def test_legacy_group_does_not_change_weight_selection(self):
        def profile(bound):
            data = dict(overview=dict(weapon_set=1, main_socket_group=1),
                        skill_groups=[dict(weapon_sets=bound, gems=[dict(name="剔骨")]),
                                      dict(weapon_sets="3", gems=[dict(name="召唤生物")])])
            return wa.build_rule_weight_profile(pob_data=data)["stat_weights"]
        self.assertEqual(profile([1, 2]), profile("1/2"))
        self.assertEqual(profile(2), profile(["2"]))

    def test_text_ids_and_number_limits(self):
        args = dict(keywords=["生命", 5], exclude_keywords=[1], min_ilvl=22, limit=12)
        checked = agent._lookup_args("search_mods", args)
        self.assertEqual(checked["keywords"], ["生命", "5"])
        self.assertEqual(checked["exclude_keywords"], ["1"])
        self.assertEqual(checked["min_ilvl"], 22)
        self.assertEqual(checked["limit"], 12)
        self.assertEqual(args["exclude_keywords"], [1])
        self.assertEqual(agent._lookup_args("shortest_passive_path", {"targets": [2491]})["targets"], ["2491"])

    def test_invalid_filter_returns_tool_error(self):
        db = Mock()
        for name, args in [("search_passives", {"ascendancy": 1}), ("search_uniques", {"item_class": 2}),
                           ("search_mods", {"exclude_keywords": [{"value": 1}]})]:
            error = json.loads(agent.dispatch_tool(db, name, args))["error"]
            self.assertIn(name, error)
        self.assertFalse(db.method_calls)
