from unittest import TestCase
from unittest.mock import patch
import p2f_expert_pob as e
import p2f_support_sets as sets

XML = """<PathOfBuilding><Build mainSocketGroup="1"/><Skills><Skill>
<Gem nameSpec="Test" skillId="Test"/>
<Gem nameSpec="A" skillId="SupportA" level="2" quality="20"/>
<Gem nameSpec="B" skillId="SupportB"/>
<Gem nameSpec="Extra" skillId="SupportExtra" enabled="false"/>
</Skill></Skills></PathOfBuilding>"""


class SupportSets(TestCase):
    def setUp(self):
        index = {c.lower(): dict(name=c, skillId="Support" + c, gemId=c, variantId=c) for c in "ABCDEFGHIJ"}
        for p in [
            patch.object(e.pc, "get_pob2_gem_and_skill_index", return_value={"gems": index}),
            patch.object(sets, "families", return_value={}),
            patch.object(e.pc, "_load_skill_cn_to_en", return_value={}),
        ]:
            p.start()
            self.addCleanup(p.stop)
        self.root = e.ET.fromstring(XML)

    def plan(self, **kw):
        return sets.generate(self.root, 1, e.selected, kw)

    def test_joint_trial_and_keep(self):
        plan = self.plan(support_pool=["C", "D"])
        self.assertEqual(len(plan["cases"]), 6)
        self.assertTrue(any(set(ids) == {"SupportC", "SupportD"} for ids, t in plan["cases"].values()))
        locked = self.plan(support_pool=["C", "D"], keep=["A"])
        self.assertEqual(len(locked["cases"]), 3)
        for ids, t in locked["cases"].values():
            self.assertEqual(ids[0], "SupportA")
            self.assertEqual(e.selected(t, 1)[1].get("quality"), "20")
            self.assertEqual(e.selected(t, 1)[3].get("enabled"), "false")
        self.assertEqual(e.selected(self.root, 1)[2].get("nameSpec"), "B")

    def test_explicit_links(self):
        plan = self.plan(links=[["C", "D"], ["D", "C"], ["A", "B"]])
        self.assertEqual(len(plan["cases"]), 2)
        for wrong in [[["C"]], [["A", "A"]], [["C", "Unknown"]]]:
            with self.assertRaises(ValueError):
                self.plan(links=wrong)
        with self.assertRaises(ValueError):
            self.plan(links=[["B", "C"]], keep=["A"])

    def test_family_exclusion(self):
        with patch.object(sets, "families", return_value={"SupportB": {"same"}, "SupportC": {"same"}}):
            plan = self.plan(support_pool=["C"])
            self.assertEqual(plan["familyRejected"], 1)
            self.assertEqual(len(plan["cases"]), 2)

    def test_joint_dps_is_measured_and_all_effects_required(self):
        def run(xml, scenes, **kwargs):
            rows = {}
            for scene in scenes:
                ids = [x.get("skillId") for x in e.selected(e.ET.fromstring(scene["xml"]), 1)[1:3]]
                both = set(ids) == {"SupportC", "SupportD"}
                stats = {"CombinedDPS": 170 if both else 100, "TotalEHP": 50}
                rows[scene["id"]] = {
                    "main_skill": "Test",
                    "stats": stats,
                    "supports": ids if "SupportA" not in ids or "SupportB" in ids else ids[:1],
                }
            return {
                "ok": True,
                "batch": rows,
                "stats": rows["control"]["stats"],
                "main_skill": "Test",
                "main_skill_group": 1,
            }

        with patch.object(e.pc, "batch_what_if_pob_xml", side_effect=run):
            result = e.compare(XML, "skill", support_pool=["C", "D"])["combinations"]
            self.assertEqual(result["current"]["confirmed"], 4)
            self.assertEqual(result["current"]["top"][0]["delta"], 70)
            self.assertEqual(result["current"]["top"][0]["replaced"], 2)

    def test_depth_and_bounded_selection(self):
        plan = self.plan(support_pool=["C", "D"], max_changes=1)
        self.assertEqual(len(plan["cases"]), 5)
        self.assertFalse(plan["truncated"])
        with self.assertRaises(ValueError):
            self.plan(links=[["C", "D"]], max_changes=1)
        wide = self.plan(support_pool=list("CDEFGHIJ"))
        self.assertTrue(wide["truncated"])
        self.assertEqual(len(wide["cases"]), 32)
        self.assertTrue(any(set(ids).isdisjoint(wide["original"]) for ids, _ in wide["cases"].values()))

    def test_partial_search_counts_completed_sets_only(self):
        def run(xml, scenes, **kwargs):
            if scenes[0]["id"] != "control":
                return dict(ok=False, error="PoB 超时")
            stats = dict(CombinedDPS=100, TotalEHP=100)
            rows = {
                s["id"]: dict(main_skill="Test", stats=stats, supports=["SupportA", "SupportB"])
                for s in scenes
            }
            return dict(ok=True, batch=rows, main_skill="Test", main_skill_group=1, stats=stats)

        with patch.object(e.pc, "batch_what_if_pob_xml", side_effect=run):
            r = e.compare(XML, "skill", support_pool=list("CDEFGHIJ"))
        self.assertEqual(r["combinations"]["tested"], 11)
        self.assertEqual(r["search"]["completed"], 11)
        self.assertTrue(r["search"]["stopped"])

    def test_shared_budget(self):
        budget = e.SearchBudget(40, 2)
        with patch.object(
            e.pc, "batch_what_if_pob_xml", return_value=dict(ok=True, batch={"1": {}})
        ) as worker:
            budget.run(XML, [{"id": "1"}])
            budget.run(XML, [{"id": "1"}, {"id": "2"}])
            self.assertIsNone(budget.run(XML, [{"id": "3"}]))
            self.assertEqual(worker.call_count, 2)
            self.assertEqual(budget.done, 2)
            self.assertTrue(budget.stop)

    def test_timeout_before_baseline(self):
        with (
            patch("p2f_search_budget.monotonic", side_effect=[0, 21]),
            patch.object(e.pc, "batch_what_if_pob_xml") as worker,
        ):
            with self.assertRaisesRegex(ValueError, "时间预算"):
                e.SearchBudget(20, 10).run(XML, [{"id": "1"}])
            worker.assert_not_called()
