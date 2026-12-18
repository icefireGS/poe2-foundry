import unittest
from unittest.mock import patch

import p2f_build_importer as bi
import p2f_purchase_panel as panel
import p2f_wegame_importer as wg


class OneClick(unittest.TestCase):
    def test_character_status_refresh_and_save(self):
        link = "https://www.wegame.com.cn/helper/poe2/#/share/" + "x"*40
        saved = dict(ok=True, character_snapshot="key", overview=dict(name="me", share_url=link))
        with patch.object(wg, "load_saved_my_character", return_value=saved), \
                patch.object(wg, "fetch_and_parse_wegame_character", return_value=saved) as fetch:
            status = bi.panel_character(None, dict(action="status"))
            self.assertTrue(status["can_refresh"])
            self.assertNotIn(link, str(status))
            fetch.assert_not_called()
            bi.panel_character(None, dict(action="refresh", url="ignored"))
            fetch.assert_called_once_with(link, db=None, save_as_mine=True)
            bi.panel_character(None, dict(action="save", url=link.replace("x", "y")))
            fetch.assert_called_with(link.replace("x", "y"), db=None, save_as_mine=True)
            with self.assertRaises(ValueError):
                bi.panel_character(None, dict(action="save", url=""))

    def test_target_options(self):
        payload = dict(budget="100D", buy_slots=["珠宝"], preferences=[],
                       search_depth="high", optimization_goal="offense")
        with patch.object(panel, "read", return_value={"allowOwned": True}), \
                patch.object(panel, "save") as save, patch.object(bi, "wegame_target", return_value={}) as target:
            result = bi.import_with_settings(None, payload, direct=True)
            self.assertTrue(result["purchase_pending"])
            save.assert_called_once_with(dict(allowOwned=True, slots=["珠宝"], preferences=[],
                                              search_depth="high", goal="offense"), "scope")
            save.reset_mock()
            target.reset_mock()
            with self.assertRaises(ValueError):
                bi.import_with_settings(None, dict(payload, buy_slots=["未知"]), direct=True)
            target.assert_not_called()
            bi.import_with_settings(None, dict(payload, budget=""), direct=True)
            save.assert_not_called()

    def test_failed_target_does_not_apply_options(self):
        with patch.object(panel, "save") as save, patch.object(wg, "load_saved_my_character", return_value={"ok": False}):
            with self.assertRaises(ValueError):
                bi.import_with_settings(None, dict(url="", budget="5D", buy_slots=[]), direct=True)
            save.assert_not_called()

    def test_self_plan_pins_mine_over_previous_target(self):
        import p2f_character_snapshot as cs
        import p2f_expert_pob as ep
        import p2f_worn_pob as worn
        import p2f_ninja_snapshot as ninja

        key = "a" * 24
        mine = dict(ok=True, overview={"level": 70}, character_snapshot=key)
        with patch.object(wg, "fresh_for_plan", return_value=mine) as sync, \
                patch.object(cs, "read", return_value=mine), patch.object(panel, "save") as save, \
                patch.object(panel, "read", return_value={}), patch.object(worn, "calibrated", return_value=("mine",{},[])):
            result = bi.import_with_settings(None, dict(url="", budget="5D", buy_slots=["左戒"],
                search_depth="high", optimization_goal="defense", preferences=[]), direct=True)
            sync.assert_called_once_with(None)
            self.assertTrue(result["self_plan"])
            self.assertNotIn("P2F-AnalysisOnly", result["prompt"])
            self.assertIn("【5D】", result["prompt"])
            self.assertNotIn("wegame_target", result)
            save.assert_called_once_with(dict(goal="defense", search_depth="high", slots=["左戒"], preferences=[]), "scope")
            messages = [dict(role="user",content="<!--P2F-WeGame:"+"b"*24+"-->"),
                        dict(role="user",content=result["prompt"])]
            self.assertEqual(cs.pin(None, messages), mine)
            self.assertEqual(cs.wegame_reference(messages), mine)
            self.assertEqual(ep.snapshot(messages), "mine")
            self.assertIsNone(ninja.bound(messages))
            save.reset_mock()
            draft = bi.import_with_settings(None, dict(url="", auto_send=False, budget="", buy_slots=["左戒"]), direct=True)
            self.assertFalse(draft["purchase_pending"])
            self.assertFalse(draft["auto_send"])
            self.assertIn("P2F-AnalysisOnly", draft["prompt"])
            save.assert_not_called()
            mine["snapshot_integrity"] = dict(blocked=True, issues=["缺失天赋"])
            with self.assertRaisesRegex(ValueError, "缺失天赋"):
                bi.import_with_settings(None, dict(url="", budget="5D"), direct=True)

    def test_trade_settings_local_only(self):
        import tempfile
        from pathlib import Path
        import json
        import p2f_trade_settings as trade

        with tempfile.TemporaryDirectory() as folder, patch.object(trade.shopping, "LOCAL", Path(folder)):
            file = Path(folder) / "trade.json"
            file.write_text('{"extra":1,"poe_cn":{"other":2}}', encoding="utf8")
            for invalid in ("", "missing", "POESESSID=abc\nX-Header: abc"):
                with self.assertRaises(ValueError):
                    trade.configure(dict(action="save", league="测试", cookie=invalid))
            response = trade.configure(dict(action="save", league="测试", cookie="Cookie: a=1; POESESSID=private"))
            self.assertTrue(response["configured"])
            self.assertNotIn("private", str(response))
            self.assertNotIn("private", str(trade.configure(dict(action="status"))))
            self.assertEqual(trade.shopping._load_vault_config()["poe_cn"]["cookie"], "a=1; POESESSID=private")
            self.assertFalse(trade.configure(dict(action="clear"))["configured"])
            data = json.loads(file.read_text("utf8"))
            self.assertEqual(data["extra"], 1)
            self.assertEqual(data["poe_cn"]["other"], 2)
            self.assertNotIn("cookie", data["poe_cn"])
