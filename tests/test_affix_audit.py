import unittest
import xml.etree.ElementTree as ET
from unittest.mock import patch

import p2f_affixes as a
import p2f_purchase_panel as panel
import p2f_quest_panel as q


class AuditTests(unittest.TestCase):
    def tearDown(self):
        a.parse.cache_clear()

    def test_trade_id_and_conflict(self):
        item = {
            "explicitMods": [
                {
                    "description": "火焰抗性 +13%",
                    "mods": [{"magnitudes": [{"hash": "explicit.stat_123", "min": 10, "max": 20}]}],
                }
            ]
        }
        mods, roll, meta = panel.pe._extract_mod_texts_and_rolls(item)
        self.assertEqual(meta[0]["stat_id"], "explicit.stat_123")
        self.assertAlmostEqual(roll[0], 0.3)
        a.parse.cache_clear()
        with patch.object(
            a, "catalog", return_value={"火焰抗性#%": {"explicit.stat_123": "#% to Fire Resistance"}}
        ):
            self.assertEqual(panel.sl._parse_mods_res_and_attrs(mods, ["explicit.stat_123"])["fire"], 13)
            bad = {"mods": mods, "mod_ids": ["explicit.stat_456"]}
            self.assertFalse(panel.translated(bad))
            self.assertEqual(a.audit(bad)[0]["reason"], "市集 ID 与词缀不符")
            self.assertEqual(panel.sl._parse_mods_res_and_attrs(mods, bad["mod_ids"])["fire"], 0)

    def test_extended_hashes_are_not_positionally_assigned(self):
        item = {
            "explicitMods": ["火焰抗性 +23%", "冰霜抗性 +15%"],
            "extended": {"hashes": {"explicit": [["explicit.stat_4", [0]], ["explicit.stat_3", [1]]]}},
        }
        table = {
            "火焰抗性#%": {"explicit.stat_3": "#% to Fire Resistance"},
            "冰霜抗性#%": {"explicit.stat_4": "#% to Cold Resistance"},
        }
        with patch.object(a, "catalog", return_value=table):
            _, _, meta = panel.pe._extract_mod_texts_and_rolls(item)
            self.assertEqual([m["stat_id"] for m in meta], ["explicit.stat_3", "explicit.stat_4"])

    def test_local_hybrid_is_not_added_twice(self):
        item = {"mods": ["护甲、闪避和能量护盾提高 14%", "闪避值提高 88%"], "def_props": {"evasion": 337}}
        self.assertEqual(panel.translated(item), ["+337 to Evasion Rating"])
        self.assertFalse(a.audit(item))
        self.assertTrue(a.audit({"mods": item["mods"]}))

    def test_pool_and_scope(self):
        self.assertEqual(a.parse("生命上限 +156").value("Life"), 156)
        for text in (
            "召唤生物的生命上限 +23",
            "每 10 力量，生命上限 +5",
            "击中时获得 10 点生命",
            "生命上限提高 12%",
        ):
            self.assertEqual(a.parse(text).value("Life"), 0)
        self.assertEqual(
            panel.translated({"mods": ["法术附加 2 - 8 火焰伤害"]}), ["Adds 2 to 8 Fire Damage to Spells"]
        )
        self.assertEqual(
            panel.translated({"mods": ["攻击附加 2 - 8 基础火焰伤害"]}),
            ["Adds 2 to 8 Fire Damage to Attacks"],
        )
        self.assertEqual(a.audit({"mods": ["无法识别的新效果"]})[0]["reason"], "未识别")

    def test_nonfire_shift_and_target_copy(self):
        text = "14% of Non-Fire Damage is taken as Fire damage"
        xml = f"<PathOfBuilding><Items><Item>Implicits: 1\n+14 to Strength\n{text}\n</Item></Items><Notes>{text}</Notes></PathOfBuilding>"
        updated = a.comparison_xml(xml)
        lines = ET.fromstring(updated).find("Items/Item").text.splitlines()
        self.assertEqual(lines[:2], ["Implicits: 1", "+14 to Strength"])
        self.assertEqual(lines[2:], panel.translated({"mods": ["受到的非火焰伤害的 14% 视为火焰伤害"]}))
        self.assertEqual(len(lines[2:]), 4)
        self.assertIn("14% of Chaos Damage taken as Fire Damage", lines)
        self.assertEqual(ET.fromstring(updated).find("Notes").text, text)
        self.assertEqual(updated, a.comparison_xml(updated))

    def test_audit_partial_engine(self):
        with patch.object(a, "engine_status", return_value=["partial"]):
            self.assertIn("部分", a.audit({"mods": ["+123 生命上限"]})[0]["reason"])
        self.assertEqual(
            panel.translated({"mods": ["+110 晕眩和异常状态阈值"]}),
            ["+110 to Stun Threshold", "+110 to Ailment Threshold"],
        )

    def test_defence_hypotheses_preserve_resists(self):
        xml = '<PathOfBuilding><Config activeConfigSet="1"><ConfigSet id="1"/></Config></PathOfBuilding>'
        trials = list(q.defence_trials(xml, q.ENDGAME))
        self.assertEqual(len(trials), 3)
        best = trials[-1][1]
        self.assertEqual(best[q.TRIBAL], "30" + q.GLOBAL)
        self.assertEqual(best[q.PILLARS], "15" + q.GLOBAL)
        self.assertTrue(all(best[k] == v for k, v in q.TRIALS.items()))
        original = {"Armour": 6224, "EnergyShield": 88, "FireResistTotal": 158, "Spirit": 100}
        observed = {"护甲": 7172, "能量护盾": 128}
        row = dict(original, Armour=7216, EnergyShield=128)
        self.assertEqual(
            q.match_defence(observed, original, q.ENDGAME, trials, {"def45": row}), (best, row)
        )
        for override in ({"FireResistTotal": 163}, {"Spirit": 1}, {"Armour": 7700}, {"EnergyShield": 88}):
            self.assertEqual(
                q.match_defence(observed, original, q.ENDGAME, trials, {"def45": dict(row, **override)})[1],
                original,
            )
        root = ET.fromstring(xml)
        q.apply(root, {q.PILLARS: "3% increased Movement Speed"})
        self.assertFalse(
            any(
                k == "def45"
                for k, _, _ in q.defence_trials(ET.tostring(root, encoding="unicode"), q.ENDGAME)
            )
        )
