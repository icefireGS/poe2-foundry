import unittest
from unittest.mock import patch
from xml.etree import ElementTree as ET

import p2f_entry_transition as entry
import p2f_joint_search as search
import p2f_purchase_panel as panel

XML = """<PathOfBuilding2><Build mainSocketGroup="1" level="69"/>
<Skills activeSkillSet="1"><SkillSet id="1">
<Skill enabled="true"><Gem gemId="main" nameSpec="Main" level="16" skillId="A"/></Skill>
<Skill enabled="true"><Gem gemId="optional" nameSpec="Utility" level="19" skillId="B"/></Skill>
<Skill enabled="true" source="Item"><Gem gemId="optional" nameSpec="Equipment" level="19" skillId="B"/></Skill>
<Skill enabled="true" includeInFullDPS="true"><Gem gemId="optional" nameSpec="Core" level="19" skillId="B"/></Skill>
</SkillSet></Skills></PathOfBuilding2>"""
TABLES = (
    {"optional": (4, {"Int": 100}), "main": (4, {"Dex": 100})},
    {"A": {16: 66}, "B": {12: 46, 15: 64, 16: 66, 19: 84}},
)


def row(need=147, dps=100, remaining=0):
    return {
        "main_skill": "Main",
        "dps_after": dps,
        "ehp_after": 100,
        "supports": [],
        "stats": {"Int": 90, "Dex": 120, "Str": 30, "ReqInt": need, "SpiritUnreserved": remaining},
    }


@patch.object(entry, "level_tables", return_value=TABLES)
class EntryTrials(unittest.TestCase):
    def test_highest_safe_level_and_replay(self, _):
        def batch(xml, scenes, **kwargs):
            rows = {}
            for s in scenes:
                level = int(ET.fromstring(s["xml"]).findall(".//Skill")[1].find("Gem").get("level"))
                rows[s["id"]] = row(80 if level == 12 else 116)
            return {"ok": True, "batch": rows}

        with patch.object(entry.ev, "batch", side_effect=batch):
            choice = entry.suggest(XML, 69, base=row())
        self.assertEqual(choice["levels"], [{"group": 2, "skill": "Utility", "from": 19, "to": 12}])
        self.assertEqual(choice["gaps"], {})
        result = search.apply_reservation(XML, {"transition": choice, "level": 69})
        self.assertEqual(
            [g.get("level") for g in ET.fromstring(result).findall(".//Gem")], ["16", "12", "19", "19"]
        )
        for stale in (XML.replace("Utility", "Other"), result):
            with self.assertRaises(ValueError):
                entry.apply(stale, choice, 69)
        with self.assertRaises(ValueError):
            entry.apply(XML, choice, 69, ["Utility"])

    def test_protected_and_invalid_targets(self, _):
        self.assertEqual(set(entry.editable(XML)), {2})
        for group, level in ((1, 12), (2, 1), (2, 19), (3, 12), (4, 12)):
            with self.assertRaises(ValueError):
                entry.apply(
                    XML, {"levels": [{"group": group, "skill": "Utility", "from": 19, "to": level}]}, 69
                )
        self.assertIsNone(entry.suggest(XML, 90, base=row()))
        self.assertIsNone(entry.suggest(XML, 69, protected=["Utility"], base=row()))

    def test_fail_closed_on_dps_loss_or_unknown(self, _):
        for changed in (
            row(80, 90),
            row(80, 100, -4),
            dict(row(80), unverified_skill=True),
            {},
            dict(row(80), main_skill="Other"),
        ):
            with patch.object(
                entry.ev, "batch", return_value={"ok": True, "batch": {"0": changed, "1": changed}}
            ):
                self.assertIsNone(entry.suggest(XML, 69, base=row()))

    def test_reservation_is_only_a_preview(self, _):
        r = {"group": 2, "skill": "Utility", "remaining": 20}
        with (
            patch.object(search, "spirit_review", return_value=[r]),
            patch.object(
                entry.ev,
                "batch",
                return_value={
                    "ok": True,
                    "batch": {"0": row(147, 100, -10), "1": row(147, 100, -10), "2": row(80, 100, 20)},
                },
            ),
        ):
            choice = entry.suggest(XML, 69, base=row(147, 100, -10))
        self.assertEqual(choice["reservation"], r)
        self.assertNotIn('enabled="false"', XML)
        self.assertIn('enabled="false"', entry.apply(XML, choice, 69))
        r["group"] = 1
        with self.assertRaises(ValueError):
            entry.apply(XML, choice, 69)


class EntrySafety(unittest.TestCase):
    def test_panel_mismatch_does_not_grant_points(self):
        stats = {"Dex": 53, "ReqDex": 147, "Str": 70, "ReqStr": 147}
        self.assertEqual(entry.mismatch({"属性(力/敏/智)": "70/138/37"}, stats), ["敏捷 国服 138 / PoB 53"])
        self.assertEqual(stats["Dex"], 53)
        self.assertEqual(entry.mismatch({}, stats), [])

    def test_only_unlocked_optional_unique(self):
        b = {"slot": "腰带", "lock": None, "options": {"": {"rarity": "Unique"}}}
        s = {"level": 70}
        self.assertTrue(panel.optional_unique(s, b))
        for delta in (
            {"required": True},
            {"lock": ""},
            {"lock": "paid"},
            {"core": True},
            {"slot": "主手武器"},
        ):
            self.assertFalse(panel.optional_unique(s, dict(b, **delta)))
        b["options"][""]["mods"] = ["获得技能：专属"]
        self.assertFalse(panel.optional_unique(s, b))

    def test_previous_selection_needs_surviving_listing_and_fresh_solve(self):
        before = {"头盔": "old"}
        b = {"slot": "头盔", "lock": None, "required": False, "options": {"": {}, "old": {"price_ex": 9}}}
        s = {"bundles": [b], "excluded": [], "paid": {}, "budget": 100}
        alt = {
            "ids": ["old"],
            "deferred": [],
            "removed_rune_lines": [],
            "res_gaps": {},
            "changes": [],
            "extra": 0,
            "total": 90,
        }
        with patch.object(panel, "solve", return_value=alt) as solve:
            plans = []
            panel.previous_control(s, plans, before)
            self.assertEqual(plans, [alt])
            self.assertEqual(solve.call_args.args[0]["bundles"][0]["lock"], "old")
            self.assertIsNone(b["lock"])
            panel.previous_control(s, plans, before)
            solve.assert_called_once()
            for changes in (
                {"excluded": ["old"]},
                {"budget": 89},
                {"bundles": [dict(b, lock="")]},
                {"bundles": [dict(b, options={"": {}})]},
            ):
                trial = []
                panel.previous_control(dict(s, **changes), trial, before)
                self.assertEqual(trial, [])
