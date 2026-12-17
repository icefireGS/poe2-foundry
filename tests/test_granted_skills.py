from unittest import TestCase
from unittest.mock import patch
import json
import agent_demo as agent
import p2f_build_importer as bi
import p2f_expert_pob as expert
import p2f_granted_skills as grants


class GrantedSkills(TestCase):
    @classmethod
    def setUpClass(cls):
        cls.db = agent.ModDatabase(agent.DATA_PATH)

    def test_lookup_and_reverse_links(self):
        for slug, (name, source, effect) in grants.CHOICES.items():
            row = self.db.get_skill_detail(name)
            self.assertEqual(row["slug"], slug)
            self.assertIn(source, row["from_sources"])
            self.assertEqual(len(row["level_effect"]["rows"]), 40)
            self.assertTrue(row["support_guidance"])
            for s in row["supported_by"]:
                self.assertEqual(self.db.skills_by_slug[s]["supported_gems"].count(slug), 1)
            self.assertEqual(expert.pc._load_skill_cn_to_en()[name], row["english_name"])
            self.assertIn(name, bi._translate_skill(self.db, row["english_name"]))
        self.assertEqual(len(self.db.get_skill_detail("斗场之血")["supported_by"]), 33)

    def test_expert_tool(self):
        for name in ("竞技场之血", "斗场之血", "Blood of the Arena"):
            result = self.db.search_skills(keywords=[name])
            self.assertIn("Blood_of_the_Arena", [r["slug"] for r in result["items"]])
        detail = json.loads(agent.dispatch_tool(self.db, "get_skill_detail", dict(slug="斗场之血")))
        self.assertIn("物理专精", detail["supported_by_names"])
        self.assertNotIn("快速攻击 II", detail["supported_by_names"])
        self.assertTrue(
            any("20 精魂" in str(r["costs"]) and r["name"] == "活力 I" for r in detail["support_guidance"])
        )

    def test_refresh_preserves_catalogue(self):
        rows = grants.merge(self.db.skills[:])
        self.assertEqual(len(rows), len(self.db.skills))
        self.assertEqual(grants.merge(rows), rows)

    def test_active_override_wins(self):
        xml = """<PathOfBuilding><Tree activeSpec="2"><Spec/><Spec><Overrides>
        <VariantOverride nodeId="30726" effectId="49529"/></Overrides></Spec></Tree></PathOfBuilding>"""
        self.assertIn("斗场之血", bi._extract_asc_choices(["30726"], xml, "Slumborn Cunning")[0]["choice"])

    def test_arena_preserves_main_and_requires_effect(self):
        if not (expert.pc.POB2_DIR / "Data/Gems.lua").is_file():
            self.skipTest("Requires PoB skill IDs and support families")
        xml = """<PathOfBuilding><Build mainSocketGroup="1"/><Tree><Spec><Overrides><VariantOverride nodeId="30726" effectId="49529"/></Overrides></Spec></Tree>
        <Skills><Skill><Gem nameSpec="Main"/></Skill><Skill source="Tree:30726"><Gem skillId="WeaponmasterBloodLossReservationPlayer"/></Skill></Skills></PathOfBuilding>"""

        def run(base, scenes, **kw):
            self.assertEqual(kw["main_skill_group"], 1)
            return dict(
                ok=True,
                main_skill="Main",
                batch={
                    s["id"]: dict(
                        stats=dict(SpiritUnreserved=20),
                        main_skill="Main",
                        arena=[["SupportVitalityPlayer"]] if s["id"] == "0" else [[]],
                    )
                    for s in scenes
                },
            )

        with patch.object(expert.pc, "batch_what_if_pob_xml", side_effect=run):
            r = expert.compare(xml, "skill", arena_links=[["活力 I"], ["精准 I"]])
            self.assertNotIn("error", r["arena"][0])
            self.assertIn("error", r["arena"][1])
            with self.assertRaises(ValueError):
                expert.compare(xml.replace("49529", "52303"), "skill", arena_links=[[]])
            for pair in [["快速攻击 II"], ["活力 I", "活力 II"]]:
                with self.assertRaises(ValueError):
                    expert.compare(xml, "skill", arena_links=[pair])
