from unittest import TestCase
from unittest.mock import patch
from pathlib import Path
import json
import p2f_wegame_ladder as ladder
import p2f_worn_pob as worn
import p2f_build_profiles as profiles
import p2f_affixes as affixes


class LadderTests(TestCase):
    def test_only_public_rank_and_matching_scope(self):
        row = dict(role_class_name="Amazon", league_id="14", level=71, account_name="private",
                   role_id="hidden", skills=[dict(name="ice_shot")])
        with patch.object(ladder.wg, "_post_wegame", return_value=dict(entries=[
            dict(row, share_code=""), dict(row, share_code="a" * 64)])) as fetch:
            rows = ladder.rank_page("14", "Huntress", "Amazon")
            self.assertIsNone(rows[0]["url"])
            self.assertNotIn("private", str(rows))
            self.assertNotIn("hidden", str(rows))
            self.assertEqual(rows[1]["url"], ladder.SHARE + "a" * 64)
            self.assertEqual(fetch.call_args.args[0], "GetRank")
            with self.assertRaises(ValueError):
                ladder.rank_page("15")
            with self.assertRaises(ValueError):
                ladder.rank_page("14", "Monk", "Invoker")

    @patch.object(ladder.time, "sleep")
    def test_bounded_search(self, sleep):
        def page(league, base, asc, offset):
            level = 100 - offset // 9
            return [dict(level=level, skills=["ice_shot"], url=str(offset))] * 2
        with patch.object(ladder, "rank_page", side_effect=page) as read:
            rows = ladder.find("14", "Huntress", "Amazon", 65, 75, "ice_shot", 3)
            self.assertEqual([r["level"] for r in rows], [75, 74, 73])
            self.assertLessEqual(read.call_count, 12)
            self.assertFalse(ladder.find("14", "Huntress", "Amazon", 65, 75, "other"))
            with self.assertRaises(ValueError):
                ladder.find("14", "", "", 90, 60)

    def test_rank_tool_does_not_bind_mine(self):
        dispatch = profiles.dispatch_wrapper(None)
        with patch.object(worn, "classes", return_value={"Shaman": ("10", "Druid", "2")}), \
                patch.object(ladder, "find", return_value=[]) as find, \
                patch.object(ladder.wg, "fetch_and_parse_wegame_character") as fetch:
            self.assertEqual(json.loads(dispatch(None, profiles.RANK_TOOL, {"ascendancy": "萨满"}))["entries"], [])
            find.assert_called_once_with(ladder.LEAGUE, "Druid", "Shaman", 65, 75, "")
            fetch.assert_not_called()

    def test_sparse_internal_ids(self):
        worn.class_internal_ids.cache_clear()
        self.addCleanup(worn.class_internal_ids.cache_clear)
        with patch.object(Path, "read_text", return_value='[10]={integerId=11, name="Druid"}'):
            self.assertEqual(worn.class_internal_ids(), {"Druid": "11"})

    def test_active_gem_in_trigger(self):
        child = {"socket": 1, "baseType": "彗星落", "support": False, "properties": [
            {"name": "等级", "values": [["14", 0]]}, {"name": "品质", "values": [["+10%", 0]]}]}
        data = {"raw": {"skills": [{"baseType": "暴击时施放", "socketedItems": [child]}]}}
        group = dict(group=1, main="暴击时施放", support_slots=[None, "彗星落"])
        result = worn.linked_gems(data, group)
        self.assertEqual(result[(1, "彗星落")], (False, "14", 10))
        self.assertFalse(worn.linked_gems(data, dict(group, main="其他")))

    def test_local_spirit_and_charm_limit(self):
        self.assertEqual(affixes.parse("该装备精魂降低 50%").item, "50% reduced Spirit")
        self.assertEqual(affixes.parse("[符文]该装备精魂提高 15%").item, "15% increased Spirit")
        self.assertEqual(affixes.parse("[基底]具有 2 个咒符位").item, "Has 2 Charm Slots")

    def test_pair_requires_distinct_accounts_and_correct_total(self):
        from procurement_cn_benchmark import check_pair

        record = dict(levels=[70, 96], low=dict(skill="Maul", dps=10, ehp=20, spirit_total=150),
                      high=dict(skill="Maul", dps=20, ehp=30, spirit_total=180))
        record["class"] = "Shaman"
        pair = [dict(id=key * 64, stats={"精魂": spirit}, overview={
            "level": level, "league": ladder.LEAGUE_NAME, "class": "萨满 (Shaman)"})
                for key, level, spirit in (("a", 70, 150), ("b", 96, 180))]
        seen = set()
        check_pair(record, pair, seen)
        with self.assertRaises(ValueError):
            check_pair(record, pair, seen)
        pair[0]["stats"]["精魂"] = 140
        with self.assertRaises(ValueError):
            check_pair(record, pair, set())
        pair[0]["stats"]["精魂"] = 150
        pair[0]["id"] = pair[1]["id"]
        with self.assertRaises(ValueError):
            check_pair(record, pair, set())
