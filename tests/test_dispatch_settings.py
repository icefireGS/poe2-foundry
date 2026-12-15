"""运行时设置与工具分发层测试。

dispatch_tool 是「模型 → 确定性工具」的唯一入口：这里的默认值、裁剪与
JSON 序列化出错，模型拿到的就是错数据或超长噪音。
"""
from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import agent_demo  # noqa: E402
from tests import fixtures  # noqa: E402


class RuntimeSettingsTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.settings_path = Path(self._tmp.name) / "runtime_settings.json"
        patcher = mock.patch.object(agent_demo, "SETTINGS_PATH", self.settings_path)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.addCleanup(self._tmp.cleanup)

    def test_defaults_exposed_when_no_file(self):
        cfg = agent_demo.load_runtime_settings()
        for key, value in agent_demo.DEFAULT_RUNTIME_SETTINGS.items():
            self.assertIn(key, cfg)
            self.assertEqual(cfg[key], value)

    def test_save_then_load_roundtrip(self):
        saved = agent_demo.save_runtime_settings({"limit_mods": 42, "temperature": 0.7})
        self.assertTrue(self.settings_path.exists())
        self.assertEqual(saved["limit_mods"], 42)
        reloaded = agent_demo.load_runtime_settings()
        self.assertEqual(reloaded["limit_mods"], 42)
        self.assertAlmostEqual(reloaded["temperature"], 0.7, places=2)

    def test_int_settings_are_clamped(self):
        saved = agent_demo.save_runtime_settings({"limit_mods": 0, "limit_uniques": 99999})
        self.assertEqual(saved["limit_mods"], 1)
        self.assertEqual(saved["limit_uniques"], 300)

    def test_float_settings_are_clamped(self):
        saved = agent_demo.save_runtime_settings({"temperature": 99})
        self.assertEqual(saved["temperature"], 2.0)
        saved = agent_demo.save_runtime_settings({"temperature": -5})
        self.assertEqual(saved["temperature"], 0.0)

    def test_bool_settings_accept_string_values(self):
        """设置中心/脚本可能传字符串 "false"，不能被 bool() 当成 True。"""
        saved = agent_demo.save_runtime_settings({"require_tool_first": "false"})
        self.assertFalse(saved["require_tool_first"])
        saved = agent_demo.save_runtime_settings({"require_tool_first": "true"})
        self.assertTrue(saved["require_tool_first"])
        saved = agent_demo.save_runtime_settings({"require_tool_first": False})
        self.assertFalse(saved["require_tool_first"])

    def test_unknown_keys_are_ignored(self):
        saved = agent_demo.save_runtime_settings({"rm_rf": "/"})
        self.assertNotIn("rm_rf", saved)

    def test_invalid_int_falls_back_to_previous_value(self):
        agent_demo.save_runtime_settings({"limit_mods": 55})
        saved = agent_demo.save_runtime_settings({"limit_mods": "not-a-number"})
        self.assertEqual(saved["limit_mods"], 55)

    def test_corrupted_file_falls_back_to_defaults(self):
        self.settings_path.parent.mkdir(parents=True, exist_ok=True)
        self.settings_path.write_text("{ not json", encoding="utf-8")
        cfg = agent_demo.load_runtime_settings()
        self.assertEqual(cfg, dict(agent_demo.DEFAULT_RUNTIME_SETTINGS))


class DispatchToolTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.db = fixtures.get_db()

    def test_unknown_tool_returns_error_json(self):
        payload = json.loads(agent_demo.dispatch_tool(self.db, "definitely_not_a_tool", {}))
        self.assertIn("error", payload)

    def test_output_is_utf8_readable_json(self):
        raw = agent_demo.dispatch_tool(self.db, "search_mods", {"keywords": ["生命"], "limit": 2})
        self.assertNotIn("\\u", raw, "工具输出应对中文原样序列化（ensure_ascii=False）")
        self.assertIsInstance(json.loads(raw), dict)

    def test_default_limits_come_from_runtime_settings(self):
        cfg = agent_demo.load_runtime_settings()
        payload = json.loads(agent_demo.dispatch_tool(self.db, "search_mods", {"keywords": ["生命"]}))
        self.assertLessEqual(len(payload["items"]), cfg["limit_mods"])

    def test_search_uniques_is_compacted_for_llm(self):
        payload = json.loads(agent_demo.dispatch_tool(self.db, "search_uniques", {"keywords": ["生命"]}))
        self.assertIn("items", payload)
        self.assertTrue(payload["items"])
        allowed = {
            "name", "base_type", "item_class", "requirements",
            "implicit_mods", "explicit_mods", "image_web_path",
            "cultivated_mods", "affinity_mods", "custom_tags",
        }
        for row in payload["items"]:
            self.assertLessEqual(set(row), allowed, f"返回给模型的字段超出白名单: {set(row) - allowed}")

    def test_search_skills_is_compacted_for_llm(self):
        payload = json.loads(agent_demo.dispatch_tool(self.db, "search_skills", {"keywords": ["火"]}))
        for row in payload["items"]:
            self.assertNotIn("level_effect", row, "列表接口不应带 1-40 级表，会撑爆 token")
            self.assertIn("supported_by_count", row)

    def test_get_skill_detail_keeps_level_table(self):
        slug = fixtures.sample_skill_slug(self.db)
        payload = json.loads(agent_demo.dispatch_tool(self.db, "get_skill_detail", {"slug": slug}))
        self.assertEqual(payload["slug"], slug)
        self.assertIn("level_effect", payload)

    def test_rank_tool_uses_default_top_n(self):
        cfg = agent_demo.load_runtime_settings()
        payload = json.loads(agent_demo.dispatch_tool(
            self.db, "rank_skills_by_level", {"level": 20, "metric": "attack_multiplier"}
        ))
        self.assertLessEqual(len(payload["top_items"]), cfg["limit_rank_top_n"])

    def test_metadata_tool(self):
        payload = json.loads(agent_demo.dispatch_tool(self.db, "list_metadata", {}))
        self.assertEqual(payload["total_records"], len(self.db.mods))


if __name__ == "__main__":
    unittest.main()
