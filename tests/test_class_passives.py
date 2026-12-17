import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import p2f_build_importer as bi
import p2f_passive_policy as policy
from p2f_pob_calc import POB2_DIR


class ClassPassives(unittest.TestCase):
    def setUp(self):
        self.nodes = {
            "44605": dict(id="44605", name="Remorseless(残酷无情)", n="残酷无情", asc="", is_notable=True),
            "7721": dict(id="7721", name="Relentless(冷酷无情)"),
        }
        overrides = {
            "Duelist": {
                "44605": dict(name="胆识与荣耀", name_en="Guts and Glory", stats=["Attack Damage"])
            },
            "Mercenary": {
                "44605": dict(name="Remorseless", name_en="Remorseless", stats=["Projectile Damage"])
            },
        }
        mock = patch.object(bi, "_load_pob2_class_switchable_nodes", return_value=overrides)
        mock.start()
        self.addCleanup(mock.stop)

    def test_tool_views_do_not_leak_between_classes(self):
        db = SimpleNamespace(
            passive_class_starts={}, passive_nodes=self.nodes, passive_valid_list=list(self.nodes.values())
        )
        for cls, stat in [
            ("万兵之主", "Attack Damage"),
            ("佣兵", "Projectile Damage"),
            ("Duelist", "Attack Damage"),
        ]:
            view = bi._passive_tool_view(db, {"keywords": ["44605"], "class_name": cls})
            (node,) = view.passive_valid_list
            self.assertEqual(node["stats"], [stat])
            self.assertEqual(node["s"], node["stats"])
            self.assertEqual(node["name"], node["n"])
            self.assertEqual(view.passive_nodes["7721"]["name"], "Relentless(冷酷无情)")
        self.assertEqual(db.passive_nodes["44605"]["n"], "残酷无情")
        self.assertEqual(len(db.passive_valid_list), 2)

    def test_expert_catalog_uses_build_class(self):
        with (
            tempfile.TemporaryDirectory() as folder,
            patch.object(policy, "ROOT", Path(folder)),
            patch.object(bi, "_load_local_passive_graph", return_value={"nodes": self.nodes}),
        ):
            Path(folder, "last_pob_debug.xml").write_text(
                '<PathOfBuilding><Build className="Duelist"/><Tree><Spec nodes="44605"/></Tree></PathOfBuilding>'
            )
            _, request = policy.expert_request()
            self.assertIn("44605 胆识与荣耀 Attack Damage", request)
            self.assertNotIn("残酷无情", request)


@unittest.skipUnless((POB2_DIR / "TreeData/1_0/tree.lua").exists(), "local PoB2 required")
class LocalClassData(unittest.TestCase):
    def test_shared_start_variants(self):
        duelist = bi.get_class_switchable_overrides("决斗者")
        merc = bi.get_class_switchable_overrides("Mercenary")
        self.assertEqual(duelist["44605"]["name_en"], "Guts and Glory")
        self.assertIn("15% increased Attack Damage", duelist["44605"]["stats"])
        self.assertEqual(duelist["41210"]["name_en"], "Armed to the Teeth")
        self.assertEqual(merc["44605"]["name_en"], "Remorseless")
        self.assertIn("15% increased Projectile Damage", merc["44605"]["stats"])
