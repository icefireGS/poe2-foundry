import unittest
from unittest.mock import patch
import p2f_bd as bd
import p2f_compare as compare
import p2f_wegame_importer as wg


def character(name):
    return dict(
        ok=True,
        overview=dict(name=name, level=70),
        stats={"生命": "1000", "抗性(火/冰/电/混)": "75%/?/75%/0%"},
        jewels=["蓝玉：生命 ; 力量"],
        skill_groups=[dict(main="架盾"), dict(main="架盾")],
    )


class CompareTests(unittest.TestCase):
    def test_missing_is_not_zero(self):
        a = bd.character_sheet(character("a"), "mine")
        b = bd.sheet(
            dict(stats={"ColdResist": "75", "ChaosResist": "30", "CombinedDPS": "7500", "Life": "850"}),
            "target",
        )
        report = compare.report(a, b)
        stats = {m["name"]: m for m in report["metrics"]}
        self.assertIsNone(stats["冰抗"]["delta"])
        self.assertIsNone(stats["综合 DPS"]["delta"])
        self.assertEqual(stats["混沌抗"]["delta"], 30)
        self.assertEqual(stats["生命"]["delta"], -150)
        self.assertEqual(len(report["skills"]), 2)
        self.assertIsNone(report["tree"])

    @patch.object(wg, "load_saved_my_character", return_value=character("mine"))
    @patch.object(wg, "fetch_and_parse_wegame_character", return_value=character("other"))
    def test_reference_is_read_only(self, fetch, load):
        body = dict(reference="share", share="A" * 28)
        r = compare.compare(None, body)
        fetch.assert_called_once_with(body["share"], db=None, save_as_mine=False)
        self.assertEqual((r["left"]["title"], r["right"]["title"]), ("mine", "other"))
        self.assertNotIn(body["share"], str(r))
        self.assertEqual(r["gear"][0][1]["mods"], ["生命", "力量"])
        with self.assertRaises(ValueError):
            compare.compare(None, dict(reference="share", share="bad"))
        self.assertEqual(fetch.call_count, 1)

    def test_tree_and_repeated_skill(self):
        a, b = [bd.character_sheet(character(s), s) for s in ["a", "b"]]
        a["tree"]["node_ids"] = [1, 2]
        b["tree"].update(node_ids=["2", "3"], keystones=[dict(id="3", name="霸体")])
        a["ingame_dps"] = [dict(skill="same", dps=10)]
        b["ingame_dps"] = [dict(skill="same", dps=20)]
        r = compare.report(a, b)
        self.assertEqual(r["tree"]["common"], 1)
        self.assertIn("霸体", str(r["notes"]))
        self.assertEqual(len(r["skills"]), 2)
        self.assertEqual(r["metrics"][-1]["delta"], 10)
