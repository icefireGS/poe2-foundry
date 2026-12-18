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
            (bi, "TARGET_TREE_FILE", Path(tmp.name) / "tree.json"),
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

    def import_target(self, **options):
        data = {
            "GetRoleInfo": {"role": {"name": "Target", "role_id": "private", "level": 90}},
            "GetRoleKeyData": {"data": {}},
            "GetSkills": {"skills": [{"baseType": "目标技能", "gemSockets": ["W"] * 3}]},
            "GetEquipments": {"equipments": []},
            "GetTalentTree": {"talent_tree": {"hashes": [123]}},
            "GetJewels": {},
        }
        link = "https://www.wegame.com.cn/helper/poe2/#/share/" + "y" * 30
        with patch.object(wg, "_post_wegame", side_effect=lambda endpoint, q: data[endpoint]):
            return bi.build_prompt_from_ext_payload(None, dict(url=link, **options))

    def test_chat_and_tool_import_wegame_as_reference(self):
        import p2f_shopping_list as sl
        import p2f_weight_architect as wa
        self.make()
        old = wg.MY_CHAR_FILE.read_bytes()
        link = "https://www.wegame.com.cn/helper/poe2/#/share/" + "y" * 30
        data = dict(GetRoleInfo={"role": {"name": "目标", "level": 90, "role_id": "private"}}, GetRoleKeyData={"data": {}},
                    GetSkills={"skills": [{"baseType": "目标技能"}]},
                    GetJewels={"jewel_data": [{"socket_id": "PassiveJewel_1", "jewel": {
                        "display_name": "聚光之石", "name": "红玉", "rarity": 3}}]},
                    GetTalentTree={"talent_tree": {"hashes": [123], "jewel_data": {"1": {"type": 1}}}},
                    GetEquipments={"equipments": [{"inventoryId": "Weapon2", "name": "目标武器",
                                                   "baseType": "庇护之剑", "rarity": "Unique"}]})
        with patch.object(wg, "_post_wegame", side_effect=lambda endpoint, q: data[endpoint]):
            msgs = bi.preprocess_user_messages(None, [dict(role="user", content=link+" 分析技能")])
            result = bi.run_import_build_code(None, link)
        self.assertTrue(result["ok"])
        self.assertNotIn("raw", result)
        self.assertIn("分析技能", msgs[0]["content"])
        self.assertNotIn(link, msgs[0]["content"])
        with patch("p2f_worn_pob.build", return_value=("<PathOfBuilding/>", [], 1, [])), cs.reference_context(msgs):
            self.assertEqual(wa._read_pob_snapshot()[0]["overview"]["name"], "目标")
            self.assertEqual(bi.run_import_build_code(None, "latest")["overview"]["name"], "目标")
            jewel = wg.passive_jewels(cs.WG_TARGET.get()["raw"])[0]
            self.assertEqual((jewel["name"], jewel["base_type"], jewel["rarity"]), ("聚光之石", "红玉", "unique"))
            weapon = sl._extract_items_from_latest_build()[1][0]
            self.assertEqual((weapon["slot"],weapon["name"],weapon["base_type"]), ("武器组2主手","目标武器","庇护之剑"))
        self.assertIsNone(cs.WG_TARGET.get())
        self.assertEqual(wg.MY_CHAR_FILE.read_bytes(), old)

    def test_chat_bad_share_blocks_stale_target(self):
        import p2f_procurement_expert as pe
        link = "https://www.wegame.com.cn/helper/poe2/#/share/" + "z" * 30
        with patch.object(wg, "fetch_and_parse_wegame_character", side_effect=ValueError("invalid")):
            msgs = bi.preprocess_user_messages(None, [dict(role="user", content=link)])
        with cs.reference_context(msgs):
            self.assertFalse(pe.run_optimize_budget_purchase(None)["ok"])
            self.assertFalse(bi.run_import_build_code(None, "latest")["ok"])

    def test_target_does_not_rebind_or_require_my_character(self):
        import p2f_bd as bd
        import p2f_expert_pob as ep
        item = self.import_target(budget="3D")
        self.assertFalse(wg.MY_CHAR_FILE.exists())
        self.assertTrue(item["purchase_pending"])
        self.assertEqual(item["tree_sync"]["kind"], "target")
        self.assertIn("【3D】", item["prompt"])
        self.assertNotIn("我的国服当前角色档案", item["prompt"])
        self.assertNotIn("y" * 30, item["prompt"])
        msgs = [{"role": "user", "content": item["prompt"]}]
        self.assertIsNone(cs.pin(None, msgs))
        frame = cs.wegame_reference(msgs)
        self.assertEqual(frame["raw"]["skills"][0]["baseType"], "目标技能")
        marker = bd.attach_import({}, msgs)["bd_refs"]
        with patch("p2f_worn_pob.enrich"):
            self.assertEqual(bd.view(None, dict(kind="target", marker=marker))["title"], "Target")
        with patch("p2f_worn_pob.build", return_value=("<PathOfBuilding/>", [], 1, [])):
            self.assertEqual(ep.snapshot(msgs), "<PathOfBuilding/>")
        (cs.STORE / (item["wegame_target"] + ".json")).unlink()
        with patch.object(ep, "latest", return_value="old xml"):
            self.assertIsNone(ep.snapshot(msgs))
            self.assertIsNone(bd.view(None, dict(kind="target", marker=marker)))

    def test_one_click_refreshes_even_when_cache_is_recent(self):
        import p2f_shopping_list as sl
        old = self.make()
        data = {
            "GetRoleInfo": {"role": {"name":"A","account_name":"secret","role_id":"private","level":75}},
            "GetRoleKeyData": {"data":{"spirit":100}},
            "GetSkills": {"skills":[{"baseType":"新技能"}]},
            "GetEquipments": {"equipments":[{"baseType":"头盔","inventoryId":"Helm"}]},
            "GetTalentTree": {"talent_tree":{"hashes":list(range(1,101))}},
            "GetJewels": {},
        }
        with patch.object(wg, "_post_wegame", side_effect=lambda endpoint, q: data[endpoint]):
            item = bi.import_with_settings(None, dict(url="", budget=""), direct=True)
        frame = cs.pin(None, [dict(role="user",content=item["prompt"])])
        self.assertNotEqual(frame["character_snapshot"], old["character_snapshot"])
        self.assertEqual(frame["overview"]["level"], 75)
        self.assertEqual(wg.load_saved_my_character()["character_snapshot"],frame["character_snapshot"])
        token = cs.ACTIVE.set(frame)
        try:
            ch = sl._load_my_character_full()
            self.assertEqual(ch["level"],75)
            self.assertEqual(ch["character_fetched_at"],frame["overview"]["fetched_at"])
            self.assertEqual(ch["character_snapshot"],frame["character_snapshot"])
        finally:
            cs.ACTIVE.reset(token)
        cached = wg.MY_CHAR_FILE.read_bytes()
        with patch.object(wg, "_post_wegame", side_effect=TimeoutError()):
            with self.assertRaisesRegex(ValueError,"未使用旧快照"):
                bi.import_with_settings(None, dict(url="",budget="9D"),direct=True)
        self.assertEqual(wg.MY_CHAR_FILE.read_bytes(),cached)

    def test_compare_target_and_mine_are_separate(self):
        self.make()
        old = wg.MY_CHAR_FILE.read_bytes()
        with patch.object(wg, "fresh_for_plan", return_value=wg.load_saved_my_character()) as sync:
            item = self.import_target(wegame_mode="target", compare_my_char=True, auto_send=False)
            sync.assert_called_once_with(None)
        self.assertFalse(item["auto_send"])
        msgs = [{"role": "user", "content": item["prompt"]}]
        self.assertEqual(cs.pin(None, msgs)["overview"]["name"], "A")
        self.assertEqual(cs.wegame_reference(msgs)["overview"]["name"], "Target")
        self.assertEqual(bi.preprocess_user_messages(None, msgs), msgs)

        @cs.bind
        def check(db, role, messages):
            self.assertEqual(cs.target_section("target_skills", 1)["data"]["socket_count"], 3)
            self.assertEqual(cs.ACTIVE.get()["skill_groups"][0]["socket_count"], 4)
            self.assertFalse(bi.run_calc_pob_dps()["ok"])

        check(None, "skill", msgs)
        self.assertIsNone(cs.WG_TARGET.get())
        self.assertEqual(wg.MY_CHAR_FILE.read_bytes(), old)

    def test_binding_requires_explicit_mode_and_errors_never_fall_back(self):
        with self.assertRaises(ValueError):
            bi.build_prompt_from_ext_payload(None, dict(url="invalid", wegame_mode="target"))
        with self.assertRaises(ValueError):
            self.import_target(compare_my_char=True)
        self.assertFalse(wg.MY_CHAR_FILE.exists())
        item = self.import_target(wegame_mode="mine")
        self.assertIn("已绑定", item["summary"])
        self.assertTrue(wg.MY_CHAR_FILE.exists())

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
