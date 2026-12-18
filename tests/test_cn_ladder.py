import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import p2f_cn_ladder as cn
import p2f_build_profiles as profiles


def page(**kw):
    data = dict(mode="softcore", realm="cn", source="wegame", dataLevel="rank_sample",
                available=True, leagueName="测试", capturedOn="2026-12-18",
                characterTotal=88, skillsMapped=38, ascendancies=[
                    dict(name="武器大师", characterCount=88,
                         skills=[dict(name="剔骨", characterCount=38, builds=["ignore"])])])
    data.update(kw)
    return json.dumps({"routes/$game.ladder": dict(game="poe2", ladder=data)})


class LadderTests(unittest.TestCase):
    def test_filter_and_counts(self):
        with patch.object(cn, "snapshot", return_value=(cn.parse(page()), False)):
            query = profiles.dispatch_wrapper(None)
            result = json.loads(query(None, profiles.TOOL, dict(cn_ladder=True, skill="剔骨")))
            self.assertEqual(result["matches"], [dict(ascendancy="武器大师", total=88,
                                                    mapped=38, skills={"剔骨": 38})])
            self.assertNotIn("profiles", result)
            self.assertFalse(cn.lookup("剔")["matches"])
            self.assertFalse(cn.lookup("剔骨", "泰坦")["matches"])

    def test_no_cross_realm_or_incomplete_capture(self):
        for kw in [dict(realm="intl"), dict(source="ninja"), dict(mode="hc"), dict(skillsMapped=0),
                   dict(characterTotal=11), dict(available=False)]:
            with self.assertRaises(ValueError):
                cn.parse(page(**kw))

    def test_offline(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(cn, "CACHE", Path(tmp) / "sample"), \
                patch.object(cn.urllib.request, "urlopen", side_effect=OSError) as get:
            self.assertIn("error", cn.lookup())
            cn.CACHE.write_text(json.dumps(cn.parse(page())), encoding="utf8")
            self.assertFalse(cn.lookup()["refresh_failed"])
            get.assert_called_once()
            with patch.object(cn.time, "time", return_value=cn.CACHE.stat().st_mtime + 50000):
                self.assertTrue(cn.lookup()["refresh_failed"])
