import unittest
from unittest.mock import Mock, patch

import p2f_entry_transition as entry
import p2f_joint_search as joint
import p2f_snapshot_integrity as si
import p2f_wegame_importer as wg
from tests.test_entry_transition import TABLES, XML


class SnapshotIntegrity(unittest.TestCase):
    def setUp(self):
        self.role = dict(role_id="same", level=69, class_name="Amazon")
        self.partial = dict(hashes=list(range(1, 32)))
        self.full = dict(hashes=list(range(1, 101)), specialisations={"set2": [98, 101], "set3": [102]})
        self.req = dict(role_id="same", share_code="x"*30)

    def test_end_to_end_recovery_before_mapping(self):
        responses = dict(GetRoleInfo=dict(role=self.role), GetEquipments={}, GetSkills={},
                         GetRoleKeyData={}, GetJewels={})
        trees = iter([self.partial, self.full, self.full])

        def post(endpoint, request):
            if endpoint == "GetTalentTree":
                return {"talent_tree": next(trees)}
            return responses[endpoint]

        with patch.object(wg, "_post_wegame", post):
            trial, control = [wg.fetch_and_parse_wegame_character("x"*30, save_as_mine=False) for _ in range(2)]
        self.assertEqual(trial["passive_tree"], control["passive_tree"])
        self.assertEqual(trial["raw"]["passives"], self.full)
        self.assertEqual(si.status(trial)["recovered_from"], 31)
        self.assertEqual(si.status(trial)["count"], 102)
        self.assertIn("31 → 102", trial["markdown"])
        trial["passive_tree"]["weapon_set_nodes"].pop("set3")
        self.assertTrue(si.status(trial)["blocked"])

    def test_identity_and_level_drift_never_merge(self):
        for role in (dict(self.role, role_id="different"), dict(self.role, level=86)):
            post = Mock(side_effect=[dict(talent_tree=self.full), dict(role=role)])
            tree, report = si.recover(post, self.req, self.role, self.partial)
            self.assertEqual(tree, self.partial)
            with self.assertRaises(ValueError):
                si.require(report)

    def test_changed_gear_or_tree(self):
        for ids in (list(range(1, 100)), list(range(31, 135))):
            post = Mock(side_effect=[dict(talent_tree=dict(hashes=ids)), dict(role=self.role),
                                     dict(equipments=[{"id":"changed"}])])
            tree, report = si.recover(post, self.req, self.role, self.partial,
                                      evidence=[("GetEquipments","equipments",[{"id":"original"}])])
            self.assertEqual(tree, self.partial)
            self.assertTrue(report["blocked"])

    def test_bounded_retries_and_legacy_snapshot(self):
        post = Mock(side_effect=OSError())
        tree, report = si.recover(post, self.req, self.role, self.partial)
        self.assertTrue(report["blocked"])
        self.assertEqual(post.call_count, 2)
        frame = dict(overview={"level":69}, passive_tree={"node_ids": tree["hashes"]})
        with self.assertRaisesRegex(ValueError, "31"):
            si.require(si.status(frame))
        for invalid in (None, {}, {"hashes":[1]*100}, dict(self.full, skill_overrides={"999":{}})):
            self.assertTrue(si.audit(69, invalid)["blocked"])

    def test_grant_exact_slot_and_level(self):
        raw = dict(equipment=[dict(grantedSkills=[dict(values=[["等级 19 灰烬之捷",25]])])],
                   skills=[dict(baseType="灰烬之捷"), dict(baseType="灰烬之捷",id="gem"),dict(baseType="灰烬之捷")])
        items = [dict(raw_index=1, slot="武器套II主手")]
        groups = [dict(main="灰烬之捷", level=v) for v in ("19","19","18")]
        si.grants(items, groups, raw, str)
        self.assertEqual(groups[0]["weapon_sets"], [2])
        self.assertFalse(any(g.get("granted_by") for g in groups[1:]))
        bundle = dict(slot="主手武器", lock=None, options={"":items[0],"swap":{}})
        self.assertIn("灰烬之捷", joint.mechanisms(dict(bundles=[bundle]), dict(ids=["swap"]))[0])

    def test_split_search_preserves_ring_leech_and_suffix_cap(self):
        stats = {
            "explicit."+key: dict(key="resists", side="后缀", text=label+"抗性", roll=43)
            for key, label in joint.LABELS.items()
        }
        stats["explicit.leech"] = dict(key="", side="后缀", text="物理攻击伤害的 6% 转化为魔力偷取", roll=6)
        stats["explicit.phys"] = dict(key="flat_phys", side="前缀", text="攻击附加物理伤害", roll=20)
        worn = dict(own={"cold":20}, mods=["物理攻击伤害的 5% 转化为魔力偷取", "攻击附加 6 - 12 物理伤害"])
        before = dict(resTotal=[33,14,43])
        route = joint.repair_route({"slot":"左戒"}, stats, worn, before, economy=True)
        amounts = route["minimums"]
        self.assertEqual(amounts["explicit.leech"], 1)
        self.assertEqual(amounts["explicit.phys"], 9)
        self.assertEqual(len(amounts), 4)
        self.assertLessEqual(amounts["explicit.cold"], 32)
        self.assertEqual(joint.deficits(before, before)["cold"], 61)

    def test_granted_skills_not_editable(self):
        xml = XML.replace('source="Item"', 'p2fGrantedBy="胸甲"')
        with patch.object(entry, "level_tables", return_value=TABLES):
            self.assertEqual(set(entry.editable(xml)), {2})
        with self.assertRaises(ValueError):
            joint.apply_reservation(xml, dict(group=3, skill="Equipment"))
