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
        with patch.object(panel, "save") as save:
            with self.assertRaises(ValueError):
                bi.import_with_settings(None, dict(url="", budget="5D", buy_slots=[]), direct=True)
            save.assert_not_called()
