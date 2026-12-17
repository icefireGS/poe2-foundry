import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import p2f_ninja_snapshot as ninja
import p2f_character_snapshot as cs
import p2f_expert_pob as pob
from p2f_build_importer import run_get_my_cn_character


class NinjaSnapshotTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.enterContext(patch.object(ninja, "STORE", Path(temp.name)))
        self.enterContext(patch.object(pob, "XML_CACHE", {}))
        self.enterContext(patch.object(pob, "latest", return_value=None))
        self.payload = {
            "url": "https://poe.ninja/poe2/builds/example",
            "page_text": "甲" * 7000,
            "cookie": "secret",
        }
        self.xml = '<PathOfBuilding><Import token="secret"/><Skills><SkillSet id="1"><Skill set3="true"><Gem level="17"/></Skill></SkillSet></Skills></PathOfBuilding>'
        self.calc = self.xml.replace("17", "19")
        self.key = ninja.save(self.payload, self.xml, self.calc, ["test"])
        self.content = f"<!--P2F-PoB:{pob.stamp(self.calc)}--><!--P2F-Ninja:{self.key}-->"

    def test_reopen(self):
        @cs.bind
        def worker(db, expert_key, task_messages):
            def get(section, index=None):
                return run_get_my_cn_character(None, section=section, index=index)

            raw = get("target_raw_skills")["data"]
            self.assertNotIn("secret", json.dumps(raw))
            group = raw[0]["children"][0]["children"][0]
            self.assertEqual(group["attributes"]["set3"], "true")
            self.assertEqual(group["children"][0]["attributes"]["level"], "17")
            self.assertEqual(get("target_skills", 1)["data"]["gems"][0]["level"], "19")
            self.assertEqual(get("target_source")["data"]["patch_notes"], ["test"])
            self.assertEqual(get("target_page", 3)["data"], "甲" * 600)
            self.assertFalse(get("target_page", 4)["ok"])
            self.assertFalse(get("target_raw_items")["ok"])

        worker(
            None,
            "skills",
            [{"role": "user", "content": self.content}, {"role": "user", "content": "继续"}],
            character_frame=None,
        )
        self.assertIsNone(ninja.ACTIVE.get())

    def test_isolation(self):
        self.assertIsNone(ninja.save({"url": "https://poe.ninja.other/"}))
        msgs = [{"role": "user", "content": self.content}]
        self.assertIsNone(
            ninja.bound(msgs + [{"role": "user", "content": f"<!--P2F-PoB:{pob.stamp(self.xml)}-->"}])
        )
        self.assertIsNone(ninja.load(self.content, pob.stamp(self.xml)))
        (ninja.STORE / (self.key + ".json")).write_bytes(b"{}")
        self.assertIsNone(ninja.bound(msgs))
        self.assertIsNone(pob.snapshot(msgs))

    def test_page_only(self):
        key = ninja.save(self.payload)
        doc = ninja.load(f"<!--P2F-Ninja:{key}-->")
        self.assertNotIn("cookie", doc["frontend"])
        self.assertIsNone(doc["original"])
