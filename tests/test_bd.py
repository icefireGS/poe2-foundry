import json
import unittest
from types import SimpleNamespace
from unittest.mock import patch

import p2f_bd as bd
import p2f_expert_pob as ep


class BuildSheetTests(unittest.TestCase):
    def test_draft_separate_from_chat_and_stats(self):
        draft = {
            "title": "点燃",
            "gear": [{"slot": "腰带", "name": "腰带"}],
            "skills": [{"main": "剔骨", "supports": ["近战 II"]}],
            "stats": {"Life": 1234},
        }
        res = {"reply": "先补抗性。\n```p2f-bd\n" + json.dumps(draft) + "\n```"}
        bd.extract(res)
        self.assertEqual(res["reply"], "先补抗性。")
        sheet = bd.view(None, {"kind": "expert", "draft": res["bd_plan"]})
        self.assertFalse(sheet["stats"])
        self.assertEqual(sheet["groups"][0]["gems"][1]["name"], "近战 II")
        broken = {"reply": "```p2f-bd\n{}\n```"}
        bd.extract(broken)
        self.assertNotIn("bd_plan", broken)

    def test_target_is_pinned(self):
        xml = '<PathOfBuilding2><Build level="55"/><Items><Item id="2">Rarity: NORMAL\nHelm\nSockets: S\nRune: Ice</Item><Slot name="Helmet" itemId="2"/></Items></PathOfBuilding2>'
        db = SimpleNamespace(skills=[], uniques=[])
        with (
            patch.object(ep, "XML_CACHE", {}),
            patch.object(ep, "latest", return_value=xml.replace("55", "60")),
        ):
            ref = "<!--P2F-PoB:" + ep.remember(xml) + "-->"
            body = {"kind": "target", "marker": ref}
            result = bd.view(db, body)
            self.assertEqual(result["level"], "55")
            self.assertEqual(result["gear"][0]["runes"], ["Ice"])
            ep.XML_CACHE.clear()
            self.assertIsNone(bd.view(db, body))

    def test_procurement_only_selected(self):
        state = {
            "current": {"ids": ["a"], "placements": [{"slot": "头盔", "name": "冰川符文"}]},
            "paid": {"a": 100},
            "bundles": [{"slot": "头盔", "options": {"a": {"name": "选中"}, "b": {"name": "备选"}}}],
        }
        out = bd.purchase(None, state)
        self.assertEqual(out["gear"][0]["status"], "已购")
        self.assertEqual(out["gear"][0]["runes"], ["冰川符文"])
        self.assertNotIn("备选", str(out))
        self.assertIsNone(bd.purchase(None, dict(state, blocked=True)))

    def test_character_keeps_positions(self):
        g = bd.group(
            {
                "main": "大漠之沙",
                "support_slots": ["定身", None, "摧垮架势", "破坏定身"],
                "user_confirmed_slots": [3],
            }
        )
        self.assertEqual(len(g["gems"]), 5)
        self.assertTrue(g["gems"][3]["confirmed"])
        self.assertIsNone(g["gems"][2]["name"])
