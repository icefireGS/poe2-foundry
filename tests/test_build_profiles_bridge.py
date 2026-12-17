import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch
import p2f_build_profiles as ref


class BridgeTests(TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.base = {
            "name": "万兵之主 · 剔骨",
            "skill": "Eviscerate",
            "variant": "物理剑",
            "slots": {"戒指": ["phys_flat", "attack_speed"]},
            "source": "test",
        }
        (self.root / "meta_builds.json").write_text(
            json.dumps(
                {
                    "version": "1.0",
                    "builds": [self.base],
                    "sources": {"test": "https://example.org"},
                    "as_of": "2026-12-16",
                }
            )
        )
        p = patch.object(ref, "VAULT", self.root)
        p.start()
        self.addCleanup(p.stop)
        self.pob = {
            "overview": {"ascendancy": "Master at Arms", "main_socket_group": "9"},
            "skill_groups": [
                {"pob_group_idx": 9, "gems": [{"name": "剔骨 (Eviscerate)"}, {"name": "元素穿透"}]}
            ],
        }

    def test_affix_source_and_class(self):
        self.assertEqual(
            ref.lookup("Eviscerate", "万兵之主", "戒指")["profiles"][0]["slots"]["戒指"], ["物理点伤"]
        )
        self.assertEqual(ref.lookup("剔骨", "锐眼")["profiles"], [])

    def test_variant_and_missing_main(self):
        self.assertIn("伤害转换", ref.from_build(self.pob)[0]["check"])
        self.pob["skill_groups"][0]["enabled"] = False
        self.assertFalse(ref.from_build(self.pob))
        self.pob["skill_groups"][0]["enabled"] = True
        self.pob["export_warnings"] = ["缺失主技能"]
        self.assertFalse(ref.from_build(self.pob))
        self.pob["skill_groups"][0]["role_tag"] = "【PoB2实算主输出技能】"
        self.assertTrue(ref.from_build(self.pob))

    def test_season_and_live_reload(self):
        cache = self.root / "cache"
        cache.mkdir()
        path = cache / "build_meta.json"
        row = dict(self.base, name="万兵之主 · 旋风斩", skill="Cyclone", guide="master-at-arms")
        snap = {
            "schema": 1,
            "season": ref.SEASON,
            "time": 1700000000,
            "shares": {"master-at-arms": 99},
            "builds": [row],
        }
        path.write_text(json.dumps(snap))
        self.assertIsNone(ref.lookup("旋风斩")["profiles"][0]["asc_share_pct"])
        path.write_text(json.dumps(dict(snap, season="other")))
        self.assertFalse(ref.lookup("旋风斩")["profiles"])
        path.write_text("{")
        self.assertTrue(ref.lookup("剔骨")["profiles"])

    def test_explicit_question_and_unrelated_history(self):
        question = [{"role": "user", "content": "万兵之主剔骨怎么配装"}]
        self.assertIn("物理剑", ref.prompt_hint(question))
        self.assertFalse(ref.prompt_hint(question + [{"role": "user", "content": "如何查价"}]))
        self.assertFalse(ref.prompt_hint([{"role": "user", "content": "锐眼剔骨怎么配装"}]))
        self.assertFalse(ref.prompt_hint([{"role": "user", "content": "不要参考剔骨BD"}]))

    def test_vault_can_be_missing(self):
        with patch.object(ref, "VAULT", self.root / "missing"):
            self.assertEqual(ref.records(), [])
            self.assertEqual(ref.from_build(self.pob), [])
