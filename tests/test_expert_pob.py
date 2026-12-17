import unittest
from unittest.mock import patch
import p2f_expert_pob as e


XML = """<PathOfBuilding><Build mainSocketGroup="1"/><Skills activeSkillSet="2">
<SkillSet id="1"/><SkillSet id="2"><Skill><Gem nameSpec="Test"/><Gem nameSpec="Amplify" skillId="SupportAmplify"/></Skill></SkillSet>
</Skills><Config><ConfigSet id="1"><Input name="conditionEnemyIgnited" boolean="true"/></ConfigSet></Config></PathOfBuilding>"""


class Experiments(unittest.TestCase):
    def test_snapshot(self):
        key = e.remember(XML)
        with patch.object(e, "latest", return_value="different"):
            self.assertIsNone(e.snapshot([{"role": "user", "content": "天赋"}]))
            self.assertEqual(e.snapshot([{"role": "user", "content": f"<!--P2F-PoB:{key}-->"}]), XML)
            self.assertIsNone(
                e.snapshot([{"role": "user", "content": "<!--P2F-PoB:01234567890123456789-->"}])
            )

    def test_active_group_and_no_write(self):
        root = e.ET.fromstring(XML)
        _, trial, _, _ = next(e.skill_trials(root, 1, None))
        self.assertIsNone(e.selected(root, 1)[1].get("enabled"))
        self.assertEqual(e.selected(trial, 1)[1].get("enabled"), "false")
        with self.assertRaises(ValueError):
            list(e.skill_trials(root, 1, [{"remove": "Test"}]))

    def test_results(self):
        def result(dps, support=True):
            return {
                "main_skill": "Test",
                "supports": ["SupportAmplify"] if support else [],
                "stats": {"CombinedDPS": dps, "TotalEHP": 12, "SpiritUnreserved": -1},
            }

        rows = {
            "control": result(100),
            "0": result(80, False),
            "toggle": result(60),
            "toggle0": result(70, False),
        }
        mock = {
            "ok": True,
            "batch": rows,
            "main_skill": "Test",
            "main_skill_group": 1,
            "stats": rows["control"]["stats"],
        }
        with patch.object(e.pc, "batch_what_if_pob_xml", return_value=mock):
            output = e.compare(XML, "skill")
            self.assertEqual(output["trials"][0]["toggledDPS"], 70)
            self.assertTrue(output["base"]["issues"])
            rows["0"] = result(80)
            self.assertIn("error", e.compare(XML, "skill")["trials"][0])
            mock["main_skill"] = "Other"
            with self.assertRaises(ValueError):
                e.compare(XML, "skill")

    def test_tree_protection(self):
        root = e.ET.fromstring(
            '<PathOfBuilding><Build className="X"/><Tree><Spec nodes="1,2,3"><WeaponSet1 nodes="3"/></Spec></Tree></PathOfBuilding>'
        )
        graph = {
            "nodes": {
                str(i): {"n": "foo", "asc": "", "t": "核心天赋" if i == 2 else "小天赋"}
                for i in range(1, 5)
            },
            "class_groups": [{"start": "1", "names": ["X"]}],
            "_adj": {"1": ["2", "3", "4"]},
        }
        with patch.object(e.tree.bi, "_load_local_passive_graph", return_value=graph):
            for node in ["2", "3"]:
                with self.assertRaises(ValueError):
                    list(e.tree_trials(root, [{"remove": node, "add": "4"}]))
