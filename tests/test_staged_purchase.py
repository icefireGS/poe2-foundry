import unittest
from unittest.mock import Mock, patch

import p2f_joint_search as search
import p2f_model_context as ctx
import p2f_staged_purchase as staged
import p2f_purchase_preferences as prefs
import p2f_purchase_attributes as attrs


class WindowTests(unittest.TestCase):
    def setUp(self):
        patcher = patch.dict(ctx._limits, clear=True)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.settings = dict(context_window=200000)
        self.url = "https://example.com/v1"

    def test_window_source_and_scope(self):
        self.assertEqual(ctx.window(self.settings, self.url, "x", "a"), 200000)
        ctx.remember(self.url, "a", [{"id": "x", "context_length": 512000}])
        self.assertEqual(ctx.window(self.settings, self.url, "x", "a"), 512000)
        self.assertEqual(ctx.window(self.settings, self.url, "x", "b"), 200000)
        self.settings["expert_context_window"] = 800000
        self.assertEqual(ctx.window(self.settings, self.url, "x", "a"), 512000)
        self.assertEqual(ctx.window(self.settings, self.url, "other", "a"), 800000)
        self.assertGreater(ctx.budget(512000, 32000, [{"name": "x"}]), 300000)

    def test_every_expert_survives_budget(self):
        result = ctx.pack_reports(["第一位" + "长" * 5000, "第二位", "第三位" + "长" * 6000], 1000)
        self.assertIn("第一位", result)
        self.assertIn("第二位", result)
        self.assertIn("第三位", result)
        self.assertLessEqual(ctx.estimate_tokens(result), 1010)

    def test_context_error_retries_once_preserving_pair(self):
        api = Mock(side_effect=[RuntimeError("maximum context length is 8,000 tokens"), {"ok": True}])
        messages = [dict(role="system", content="a"), dict(role="user", content="latest"),
                    dict(role="assistant", tool_calls=[dict(id="x")]),
                    dict(role="tool", tool_call_id="x", content="字"*9000)]
        ctx.request(api, self.url, "a", "x", messages, [], "auto", 200000, 0)
        self.assertEqual(api.call_count, 2)
        self.assertEqual(messages[1]["content"], "latest")
        self.assertEqual(messages[2]["tool_calls"][0]["id"], messages[3]["tool_call_id"])
        self.assertEqual(ctx.window(self.settings, self.url, "x", "a"), 8000)

    def test_unrelated_error_not_retried(self):
        api = Mock(side_effect=RuntimeError("HTTP 401"))
        with self.assertRaises(RuntimeError):
            ctx.request(api, self.url, "a", "x", [], [], "auto", 200000, 0)
        api.assert_called_once()


class StageTests(unittest.TestCase):
    def test_progress_requires_wearability_and_no_regression(self):
        stats = dict(SpiritUnreserved=0, Str=30, Dex=40, Int=50, ReqStr=30, ReqDex=30, ReqInt=50)
        row = dict(main_skill="Ice Shot", dps_after=100, ehp_after=100, stats=stats, resTotal=[25, 55, 78])
        self.assertEqual(staged.progress(row, dict(row, resTotal=[55, 60, 77]))["reduced"], 35)
        for trial in (dict(resTotal=[75, 50, 78]), dict(dps_after=90),
                      dict(stats=dict(stats, SpiritUnreserved=-1)), dict(stats=dict(stats, ReqInt=51))):
            self.assertIsNone(staged.progress(row, {**row, "resTotal": [55,60,77], **trial}))

    def test_spirit_id_and_amount(self):
        self.assertEqual(prefs.search("精魂")[0]["id"], "explicit.stat_3981240776")
        self.assertEqual(staged.spirit(dict(mods=["+40 精魂","技能的精魂保留效能提高 11%"])), 40)

    def test_protected_groups(self):
        xml = ('<PathOfBuilding><Build mainSocketGroup="1"/><Skills>'
               '<Skill><Gem nameSpec="main"/></Skill><Skill><Gem nameSpec="A"/></Skill>'
               '<Skill><Gem nameSpec="meta"/><Gem nameSpec="trigger"/></Skill></Skills></PathOfBuilding>')
        with patch.object(search.evidence, "batch", return_value={"ok": False}) as test:
            search.spirit_review(xml)
            self.assertEqual([r["id"] for r in test.call_args.args[1]], ["base","2"])
        for choice in (dict(group=1, skill="main"), dict(group=2, skill="stale")):
            with self.assertRaises(ValueError):
                search.apply_reservation(xml, choice)
        result = search.apply_reservation(xml, dict(group=2, skill="A"))
        self.assertEqual(result.count('enabled="false"'), 1)

    def test_native_seed_only_allocated(self):
        xml = ('<PathOfBuilding><Tree><Spec nodes="1,2"><Overrides>'
               '<AttributeOverride strNodes="1,3" dexNodes="2"/></Overrides></Spec></Tree></PathOfBuilding>')
        self.assertEqual(attrs.native_seed(xml)["attr_choices"], {"1":"str","2":"dex"})

    def test_relax_only_after_full_roll(self):
        route = (0,"spirit",{})
        with patch.object(search, "feedback_routes", return_value=[route]):
            self.assertEqual(search.next_feedback({}, [], set()), (*route, False))
            self.assertEqual(search.next_feedback({}, [], {(0, "spirit", False)}), (*route, True))

    def test_switch_confirmation_reprices_without_resetting_locks(self):
        import p2f_purchase_panel as panel

        xml = ('<PathOfBuilding><Build mainSocketGroup="1"/><Skills>'
               '<Skill><Gem nameSpec="main"/></Skill><Skill><Gem nameSpec="A"/></Skill>'
               '</Skills></PathOfBuilding>')
        choice = dict(group=2, skill="A", remaining=0)
        state = dict(xml=xml, rev="sample", reservation_candidate=choice,
                     paid={"owned": 150}, attr_pool={"spirit": -10})
        with (patch.object(panel, "read", return_value=state),
              patch.object(panel, "save"), patch.object(panel, "apply_conditions"),
              patch.object(panel, "replan") as replan, patch.object(panel, "view")):
            panel.action(dict(action="confirm_reservation", rev="sample"))
            self.assertEqual(state["confirmed_reservation"], choice)
            self.assertNotIn("attr_pool", state)
            self.assertEqual(state["xml"], xml)
            replan.assert_called_once_with(state, retry=True, refresh=True)
            panel.action(dict(action="reset_reservation", rev="sample"))
            self.assertNotIn("confirmed_reservation", state)
            self.assertEqual(state["paid"], {"owned": 150})
            self.assertEqual(replan.call_count, 2)
