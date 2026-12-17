import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from p2f_beam import beam
import p2f_expert_pob as e
import p2f_ninja_samples as ninja


class Rounds(TestCase):
    def test_frontier_requires_same_feasibility(self):
        rows = [
            dict(dps=d, ehp=h, valid=v)
            for d, h, v in [
                (100, 26, True),
                (110, 22, True),
                (120, 18, True),
                (105, 20, True),
                (999, 999, False),
            ]
        ]
        chosen = beam(rows, lambda r: (r["valid"], r["dps"] * r["ehp"]))
        self.assertEqual({x["dps"] for x in chosen}, {100, 110, 120})

    def test_cache_uses_payload_not_scene_id(self):
        b = e.SearchBudget(20, 8)

        def run(xml, scenes, **kw):
            return dict(ok=True, batch={s["id"]: dict(stats={"CombinedDPS": 7}) for s in scenes})

        with patch.object(e.pc, "batch_what_if_pob_xml", side_effect=run):
            b.run("base", [dict(id="1", xml="a"), dict(id="2", xml="a")])
            rows = b.run("base", [dict(id="3", xml="a")])
            self.assertIn("3", rows["batch"])
            b.run("base", [dict(id="3", xml="b")])
            b.run("base", [dict(id="3", xml="b")], main_skill_group=2)
            b.run("new", [dict(id="3", xml="b")])
        self.assertEqual((b.sent, b.hits), (4, 2))
        b.rate = 10
        self.assertEqual(b.capacity(10, 1), 0)

    def test_sample_gates_and_merge(self):
        xml = "<test/>"
        with (
            TemporaryDirectory() as root,
            patch.object(ninja.profiles, "VAULT", Path(root)),
            patch.dict(ninja._sources, {}, clear=True),
        ):
            self.assertFalse(ninja.register(xml, "https://poe.ninja.example/poe2/builds/abc"))
            ninja.save(xml, {"gear"})
            path = ninja.location(ninja.digest(xml))
            self.assertFalse(path.exists())
            self.assertTrue(ninja.register(xml, "https://poe.ninja/poe2/builds/abc"))
            ninja.reviewed(xml, "gear", dict(cancelled=True, reply="x"))
            ninja.reviewed(xml, "gear", dict(reply=""))
            self.assertNotIn(ninja.digest(xml), ninja._pending)
            path.parent.mkdir(parents=True)
            path.write_text(
                json.dumps(
                    dict(
                        ninja=dict(experts=["gear"]),
                        main_skill="Test",
                        pob_version=e.pc.get_local_pob2_version(),
                        sensitivity={"x": 1},
                    )
                )
            )
            ninja.save(xml, {"skill"})
            ninja.save(xml, {"skill"})
            record = json.loads(path.read_text(encoding="utf8"))
            self.assertEqual(record["ninja"]["experts"], ["gear", "skill"])
            self.assertEqual(record["sensitivity"], {"x": 1})
            self.assertEqual(len(list(path.parent.glob("*.json"))), 1)
            self.assertEqual(
                ninja.evidence(xml, "skill", dict(snapshot="wrong", domain="skill", ok=True)), {}
            )

    def test_expert_uses_bound_xml(self):
        xml = "<test/>"
        messages = [dict(role="user", content="<!--P2F-PoB:" + e.remember(xml) + "-->")]
        out = dict(reply="ok")
        with patch.object(ninja, "reviewed") as hook:
            e.expert_wrapper(lambda *a: out)(None, "gear", messages)
            hook.assert_called_once_with(xml, "gear", out)


    def test_pre_worker_calculator(self):
        # Simulate a long-running server importing the updated tree planner lazily.
        import subprocess
        import sys
        subprocess.run([sys.executable, "-c",
            "import p2f_pob_calc as pc; del pc.warm_search; "
            "import p2f_tree_optimizer as tree, p2f_expert_pob as expert; "
            "assert callable(tree.optimize) and callable(expert.compare)"],
            cwd=Path(__file__).resolve().parents[1], check=True, timeout=15)
