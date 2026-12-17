import json
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

import multi_agent
import p2f_build_importer as bi
import p2f_character_snapshot as cs
import p2f_wegame_importer as wg


class SnapshotTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        for obj, key, val in (
            (cs, "STORE", Path(tmp.name) / "data"),
            (wg, "MY_CHAR_FILE", Path(tmp.name) / "mine.json"),
            (wg, "MY_CHAR_MD_FILE", Path(tmp.name) / "mine.md"),
        ):
            mock = patch.object(obj, key, val)
            mock.start()
            self.addCleanup(mock.stop)

    def make(self, name="大漠之沙"):
        skill = {
            "baseType": name,
            "gemSockets": ["W"] * 4,
            "sockets": [{"group": i} for i in range(4)],
            "socketedItems": [
                {"baseType": "定身", "socket": 0},
                {"baseType": "破坏定身", "socket": 3},
                {"baseType": "护甲破坏者 II", "socket": 1},
            ],
        }
        data = {
            "GetRoleInfo": {
                "role": {"name": "A", "role_id": "private", "account_name": "secret", "level": 70}
            },
            "GetRoleKeyData": {"data": {"spirit": 100}},
            "GetSkills": {"skills": [skill, {"baseType": name}]},
            "GetEquipments": {"equipments": []},
            "GetTalentTree": {"talent_tree": {"hashes": []}},
            "GetJewels": {},
        }
        with patch.object(wg, "_post_wegame", side_effect=lambda endpoint, q: data[endpoint]):
            return wg.fetch_and_parse_wegame_character("x" * 30)

    def test_sparse_socket_positions_and_raw(self):
        parsed = self.make()
        frame = cs.pin(None, [{"role": "user", "content": parsed["markdown"]}])
        group = frame["skill_groups"][0]
        self.assertEqual(group["unreported_slots"], [3])
        self.assertIsNone(group["occupied_count"])
        self.assertEqual(group["reported_count"], 3)
        self.assertIn("第 3 孔未识别", parsed["markdown"])
        self.assertNotIn("空孔 3", parsed["markdown"])
        self.assertEqual(group["support_slots"], ["定身", "护甲破坏者 II", None, "破坏定身"])
        self.assertIsNone(frame["skill_groups"][1]["socket_count"])
        self.assertEqual(cs.section(frame, "raw_skills", 1)["data"]["socketedItems"][1]["socket"], 3)
        self.assertFalse(cs.section(frame, "skills", 0)["ok"])
        self.assertNotIn("secret", json.dumps(frame))
        self.assertNotIn("x" * 30, json.dumps(frame))

    def test_target_xml_and_current_are_distinct(self):
        from p2f_expert_pob import remember

        xml = '<PathOfBuilding><Skills activeSkillSet="2"><SkillSet id="1"><Skill/></SkillSet><SkillSet id="2"><Skill set1="false" set2="true"><Gem nameSpec="Test" level="19"/></Skill></SkillSet></Skills></PathOfBuilding>'
        key = remember(xml)

        @cs.bind
        def run(db, expert_key, task_messages):
            return bi.run_get_my_cn_character(None, section="target_skills", index=1)

        response = run(
            None, "gear", [{"role": "user", "content": f"<!--P2F-PoB:{key}-->"}], character_frame=None
        )
        self.assertEqual(response["snapshot"], key)
        self.assertEqual(response["data"]["skill"]["set2"], "true")
        self.assertEqual(response["data"]["gems"][0]["level"], "19")
        self.assertFalse(bi.run_get_my_cn_character(None, section="target_skills")["ok"])

    def test_legacy_gap_and_complete_group(self):
        frame = cs.upgrade_slots({"skill_groups": [{"empty_slots": [3], "occupied_count": 3}], "markdown": "空孔 3"})
        self.assertNotIn("markdown", frame)
        self.assertIsNone(frame["skill_groups"][0]["occupied_count"])
        self.assertEqual(frame["skill_groups"][0]["unreported_slots"], [3])
        full = cs.sockets({"gemSockets": ["W"] * 4, "socketedItems": [
            {"socket": i, "baseType": str(i)} for i in [0, 1, 3, 2]
        ]})
        self.assertEqual(full["occupied_count"], 4)
        self.assertEqual(full["support_slots"], ["0", "1", "2", "3"])
        self.assertEqual(full["unreported_slots"], [])

    def test_confirmed_support(self):
        old = self.make()
        group = old["skill_groups"][0]
        cs.confirm_support(group, 3, "摧垮架势")
        new = self.make()
        cs.carry_confirmations(old, new)
        updated = new["skill_groups"][0]
        self.assertEqual(updated["occupied_count"], 4)
        self.assertEqual(updated["reported_count"], 3)
        self.assertEqual(updated["supports"][2], "摧垮架势")
        self.assertNotIn("未识别", wg.format_wegame_character_markdown(new))
        for change in ("other", "reported", "changed"):
            other = self.make()
            g = other["skill_groups"][0]
            if change == "other":
                other["overview"]["share_code"] = "different"
            elif change == "reported":
                g["support_slots"][2] = "接口新记录"
            else:
                g["support_slots"][0] = "已更换"
            cs.carry_confirmations(old, other)
            self.assertNotIn("user_confirmed_slots", g)

    def test_conflicts(self):
        for obj in (
            {"gemSockets": ["W"], "sockets": [{}, {}]},
            {"gemSockets": ["W"], "socketedItems": [{"socket": 2, "baseType": "test"}]},
            {"gemSockets": ["W"], "socketedItems": [{"baseType": "test"}]},
        ):
            self.assertIsNone(cs.sockets(obj)["unreported_slots"])
        self.assertFalse(
            cs.pin(None, [{"role": "user", "content": "<!--P2F-Character:" + "0" * 24 + "-->"}])["ok"]
        )

    def test_pinned_experts_and_tool_agree(self):
        first = self.make()
        self.make("另一套")
        frame = cs.pin(
            None, [{"role": "user", "content": first["markdown"]}, {"role": "user", "content": "怎么连"}]
        )

        def fake_api(url, key, model, messages, tools, **kwargs):
            self.assertIn("大漠之沙", messages[0]["content"])
            self.assertNotIn("另一套", messages[0]["content"])
            got = bi.run_get_my_cn_character(None, refresh=True, section="raw_skills", index=1)
            self.assertEqual(got["snapshot"], first["character_snapshot"])
            return {"choices": [{"message": {"content": got["data"]["baseType"]}}]}

        def run(role):
            result = multi_agent.run_expert(
                None,
                role,
                [{"role": "user", "content": "查看"}],
                "",
                "",
                "",
                lambda: False,
                character_frame=frame,
            )
            self.assertIsNone(cs.ACTIVE.get())
            return result["reply"]

        with (
            patch.object(multi_agent, "call_chat_api", side_effect=fake_api),
            patch.object(wg, "_post_wegame", side_effect=AssertionError("must not refresh")),
            ThreadPoolExecutor(4) as pool,
        ):
            self.assertEqual(list(pool.map(run, ["skill", "passive", "mechanism", "gear"])), ["大漠之沙"] * 4)

    def test_tampered_snapshot_not_replaced_by_latest(self):
        first = self.make()
        self.make("其他")
        (cs.STORE / (first["character_snapshot"] + ".json")).write_text("{}")
        self.assertFalse(cs.pin(None, [{"role": "user", "content": first["markdown"]}])["ok"])
