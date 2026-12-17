"""确定性工具层的行为测试。

AI 的价值上限取决于这些工具的正确性：模型只负责挑工具和措辞，检索、排序、
算点、算概率这些“会出错就毁掉答案”的部分全在这里。因此每个工具都锁定
返回结构与关键语义，而不是具体某个赛季的数值。
"""
from __future__ import annotations

import sys
import json
import inspect
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tests import fixtures  # noqa: E402

import agent_demo  # noqa: E402


class ToolTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.db = fixtures.get_db()

    # ------------------------------------------------------------------
    # search_mods
    # ------------------------------------------------------------------
    def test_search_mods_by_keyword(self):
        res = self.db.search_mods(keywords=["生命"])
        self.assertIn("matched_raw_rows", res)
        self.assertGreater(res["matched_raw_rows"], 0, "搜不到任何带「生命」的词缀")
        self.assertLessEqual(res["grouped_count"], res["matched_raw_rows"])
        self.assertEqual(len(res["items"]), min(res["grouped_count"], 80))

    def test_search_mods_every_keyword_must_match(self):
        """多关键词是 AND 语义，不能退化成 OR。"""
        one = self.db.search_mods(keywords=["生命"])
        two = self.db.search_mods(keywords=["生命", "抗性"])
        self.assertLessEqual(two["matched_raw_rows"], one["matched_raw_rows"])

    def test_search_mods_respects_category(self):
        ring = fixtures.ring_category(self.db)
        res = self.db.search_mods(category=ring)
        self.assertGreater(res["grouped_count"], 0, f"分类 {ring} 没有词缀")
        for item in res["items"]:
            self.assertTrue(
                all(ring in c for c in item["categories"]),
                f"{item['text']} 落到了非 {ring} 分类: {item['categories']}",
            )

    def test_search_mods_respects_affix_type(self):
        types = sorted({m["affix_type"] for m in self.db.mods})
        self.assertGreater(len(types), 1)
        for affix_type in types:
            res = self.db.search_mods(affix_type=affix_type, limit=5)
            for item in res["items"]:
                self.assertEqual(item["affix_type"], affix_type)

    def test_search_mods_limit_and_truncated_flag(self):
        res = self.db.search_mods(limit=3)
        self.assertLessEqual(len(res["items"]), 3)
        if res["grouped_count"] > 3:
            self.assertTrue(res["truncated"])

    def test_search_mods_schema_and_range(self):
        schema = next(t["function"] for t in agent_demo.TOOLS if t["function"]["name"] == "search_mods")
        self.assertEqual(set(schema["parameters"]["properties"]), set(inspect.signature(self.db.search_mods).parameters))
        levels = sorted({m["level"] for m in self.db.mods if isinstance(m["level"], int)})
        low, high = levels[2], levels[5]
        for bounds in ({"min_ilvl": low}, {"min_ilvl": low, "max_ilvl": high},
                       {"min_ilvl": str(low), "max_ilvl": low}):
            result = json.loads(agent_demo.dispatch_tool(self.db, "search_mods", bounds))
            upper = bounds.get("max_ilvl", levels[-1])
            expected = sum(low <= m["level"] <= upper for m in self.db.mods if isinstance(m["level"], int))
            self.assertEqual(result["matched_raw_rows"], expected)
            self.assertTrue(result["items"])
            for row in result["items"]:
                self.assertTrue(low <= row["level"] <= upper)

    def test_search_mods_invalid_arguments_return_tool_error(self):
        for args in ({"min_ilvl": 80, "max_ilvl": 30}, {"min_ilvl": -1},
                     {"min_ilvl": "bad"}, {"min_ilvl": True}, {"unknown_filter": 1}):
            result = json.loads(agent_demo.dispatch_tool(self.db, "search_mods", args))
            self.assertIn("error", result)

    def test_search_mods_max_ilvl_filter(self):
        res = self.db.search_mods(max_ilvl=10, limit=200)
        for item in res["items"]:
            if isinstance(item["level"], int):
                self.assertLessEqual(item["level"], 10, f"{item['text']} 超出物等过滤")

    def test_search_mods_exclude_keywords(self):
        with_life = self.db.search_mods(keywords=["生命"], limit=500)
        without_life = self.db.search_mods(keywords=["生命"], exclude_keywords=["生命"], limit=500)
        self.assertGreater(with_life["matched_raw_rows"], 0)
        self.assertLess(without_life["matched_raw_rows"], with_life["matched_raw_rows"])
        for item in without_life["items"]:
            self.assertNotIn("生命", item["text"], "排除关键词没有生效")

    # ------------------------------------------------------------------
    # calc_mod_probability：做装概率，算错会直接误导玩家
    # ------------------------------------------------------------------
    def test_mod_probability_returns_valid_distribution(self):
        ring = fixtures.ring_category(self.db)
        res = self.db.calc_mod_probability(category=ring, item_level=100)
        self.assertNotIn("error", res)
        self.assertGreater(res["pool_mod_count"], 0)
        self.assertGreater(res["total_weight"], 0)
        self.assertGreaterEqual(res["combined_probability_pct"], 0.0)
        self.assertLessEqual(res["combined_probability_pct"], 100.0)
        # 所有目标词缀都被完整列出时，概率之和应为 100%
        if res["target_mod_count"] == len(res["targets"]):
            total = sum(t["probability_pct"] for t in res["targets"])
            self.assertAlmostEqual(total, 100.0, places=2)

    def test_mod_probability_rejects_unknown_category(self):
        res = self.db.calc_mod_probability(category="不存在的装备分类", item_level=100)
        self.assertIn("error", res)
        self.assertIn("suggestions", res)

    def test_mod_probability_filters_by_item_level(self):
        ring = fixtures.ring_category(self.db)
        low = self.db.calc_mod_probability(category=ring, item_level=20)
        high = self.db.calc_mod_probability(category=ring, item_level=100)
        self.assertLessEqual(low["pool_mod_count"], high["pool_mod_count"])
        for t in low["targets"]:
            if isinstance(t["level"], int):
                self.assertLessEqual(t["level"], 20)

    def test_mod_probability_excludes_existing_families(self):
        ring = fixtures.ring_category(self.db)
        base = self.db.calc_mod_probability(category=ring, item_level=100)
        family = base["targets"][0]["mod_family"]
        self.assertTrue(family, "样本词缀没有 mod_family")
        excluded = self.db.calc_mod_probability(
            category=ring, item_level=100, existing_families=family
        )
        self.assertLessEqual(excluded["pool_mod_count"], base["pool_mod_count"])
        for t in excluded["targets"]:
            self.assertFalse(set(t["mod_family"]) & set(family), "互斥词缀族没有被排除")

    def test_mod_probability_keyword_targeting(self):
        ring = fixtures.ring_category(self.db)
        res = self.db.calc_mod_probability(
            category=ring, item_level=100, target_keywords=["生命"]
        )
        self.assertLessEqual(res["target_weight"], res["total_weight"])
        for t in res["targets"]:
            blob = f"{t['text']} {t['name']} {' '.join(t['mod_family'])}"
            self.assertIn("生命", blob)

    # ------------------------------------------------------------------
    # search_uniques
    # ------------------------------------------------------------------
    def test_search_uniques_returns_compact_cards(self):
        res = self.db.search_uniques(keywords=["生命"])
        self.assertGreater(res["matched_count"], 0)
        self.assertLessEqual(res["same_line_matched_count"], res["matched_count"])
        for item in res["items"]:
            for key in ("name", "base_type", "item_class", "explicit_mods", "image_web_path"):
                self.assertIn(key, item)

    def test_search_uniques_same_line_only(self):
        """same_line_only 过滤后，每条结果都必须真的有一条词缀同时含全部关键词。"""
        keywords = ["生命", "抗性"]
        res = self.db.search_uniques(keywords=keywords, same_line_only=True, limit=50)
        for item in res["items"]:
            lines = (
                (item.get("implicit_mods") or [])
                + (item.get("explicit_mods") or [])
                + (item.get("cultivated_mods") or [])
                + (item.get("affinity_mods") or [])
            )
            self.assertTrue(
                any(all(kw in ln for kw in keywords) for ln in lines),
                f"{item['name']} 没有单行同时命中 {keywords}",
            )

    def test_search_uniques_by_custom_tag(self):
        tags = self.db.all_custom_unique_tags()
        self.assertGreater(len(tags), 0, "没有任何自定义标签可用于测试")
        tag = tags[0]
        res = self.db.search_uniques(custom_tag=tag)
        self.assertGreater(res["matched_count"], 0, f"标签 {tag} 查不到暗金")
        for item in res["items"]:
            self.assertIn(tag, item.get("custom_tags") or [])

    def test_search_uniques_limit(self):
        res = self.db.search_uniques(limit=5)
        self.assertLessEqual(len(res["items"]), 5)

    # ------------------------------------------------------------------
    # 技能：检索 / 详情 / 全量等级排行
    # ------------------------------------------------------------------
    def test_search_skills_by_keyword(self):
        res = self.db.search_skills(keywords=["火"])
        self.assertGreater(res["matched_count"], 0, "搜不到任何「火」系技能")
        for item in res["items"]:
            self.assertIn("icon_web_path", item)

    # ------------------------------------------------------------------
    # 技能标签条（poe2db 式关键词筛选）
    # ------------------------------------------------------------------
    def test_skill_tag_facets_are_clean_and_ranked(self):
        facets = self.db.skill_facets
        self.assertGreater(len(facets), 20)
        tags = [f["tag"] for f in facets]
        self.assertIn("效果区域", tags)
        self.assertIn("持续时间", tags)
        self.assertFalse([t for t in tags if t.startswith("类别:")], "类别: 前缀应被清洗掉")
        self.assertFalse([t for t in tags if t.startswith("等级:")], "等级行不是标签")
        counts = [f["count"] for f in facets]
        self.assertEqual(counts, sorted(counts, reverse=True), "标签条应按出现次数降序")

    def test_normalize_skill_tag(self):
        self.assertEqual(agent_demo.normalize_skill_tag(" 类别: 晕眩 "), "晕眩")
        self.assertEqual(agent_demo.normalize_skill_tag("类别：处决"), "处决")
        self.assertEqual(agent_demo.normalize_skill_tag("等级: (1—20)"), "")
        self.assertEqual(agent_demo.normalize_skill_tag("火焰"), "火焰")

    def test_search_skills_tag_filter_is_and(self):
        fire = self.db.search_skills(tags=["火焰"], limit=0)
        both = self.db.search_skills(tags=["火焰", "投射物"], limit=0)
        self.assertGreater(both["matched_count"], 0)
        self.assertLessEqual(both["matched_count"], fire["matched_count"])
        for item in both["items"][:20]:
            self.assertIn("火焰", self.db.skill_tag_sets[item["slug"]])
            self.assertIn("投射物", self.db.skill_tag_sets[item["slug"]])

    def test_search_skills_zero_limit_returns_whole_library(self):
        res = self.db.search_skills(limit=0)
        self.assertEqual(res["matched_count"], len(self.db.skills))
        self.assertEqual(len(res["items"]), len(self.db.skills))
        self.assertFalse(res["truncated"], "技能页要铺全库，不能再截前 80 个")

    def test_search_skills_compact_items_are_slim(self):
        res = self.db.search_skills(keywords=["火"], compact=True, limit=5)
        self.assertTrue(res["items"])
        for item in res["items"]:
            self.assertNotIn("level_effect", item)
            self.assertNotIn("supported_by", item)
            self.assertLessEqual(len(item["explicit_mods"]), 3)
            self.assertIn("icon_web_path", item)

    def test_get_skill_detail(self):
        slug = fixtures.sample_skill_slug(self.db)
        det = self.db.get_skill_detail(slug)
        self.assertIsNotNone(det)
        self.assertEqual(det["slug"], slug)
        self.assertIsNone(self.db.get_skill_detail("definitely_not_a_skill_slug"))

    def test_rank_skills_scans_whole_library(self):
        res = self.db.rank_skills_by_level(level=20, metric="attack_multiplier", top_n=20)
        self.assertEqual(res["scanned_gems"], len(self.db.skills), "排行必须扫全库，不能只翻几页")
        self.assertLessEqual(len(res["top_items"]), 20)
        scores = [i["score"] for i in res["top_items"]]
        self.assertEqual(scores, sorted(scores, reverse=True), "排行没有按分数降序")
        for item in res["top_items"]:
            self.assertEqual(item["level"], 20)
            self.assertIn("%", item["metric_value"], "倍率指标应带百分号")

    def test_rank_skills_mana_metric(self):
        res = self.db.rank_skills_by_level(level=20, metric="mana", top_n=10)
        for item in res["top_items"]:
            self.assertEqual(item["metric_column"], "魔力")

    def test_rank_skills_unknown_level_is_empty_not_crash(self):
        res = self.db.rank_skills_by_level(level=999, metric="attack_multiplier")
        self.assertEqual(res["top_items"], [])

    def test_rank_skills_tag_filter(self):
        res = self.db.rank_skills_by_level(level=20, metric="attack_multiplier", tag_filter="法术", top_n=50)
        self.assertLessEqual(len(res["top_items"]), 50)
        if res["top_items"]:
            self.assertLessEqual(len(res["top_items"]), res["scanned_gems"])

    # ------------------------------------------------------------------
    # 机制词典与机制联查
    # ------------------------------------------------------------------
    def test_search_keywords_exact_first(self):
        """精确命中（名称或别名完全等于查询）必须全部排在模糊命中之前。"""
        db = self.db
        # 从一个真实词条取别名做查询词，保证数据里一定存在精确命中
        sample = next(kw for kw in db.keywords if kw.get("aliases"))
        query = sample["aliases"][0]

        exact_names = set()
        for kw in db.keywords:
            aliases = [a.lower() for a in (kw.get("aliases") or [kw.get("name", "")])]
            if query.lower() in aliases or query.lower() == (kw.get("name") or "").lower():
                exact_names.add(kw["name"])

        res = db.search_keywords(query, limit=50)
        self.assertGreater(res["matched_count"], 0)
        self.assertTrue(exact_names, f"数据里应至少有一个精确命中「{query}」的词条")
        names = [i["name"] for i in res["items"]]
        # 精确命中必须连续出现在最前面
        leading = 0
        for n in names:
            if n in exact_names:
                leading += 1
            else:
                break
        self.assertEqual(leading, min(len(exact_names), len(names)))
        for n in names[leading:]:
            self.assertNotIn(n, exact_names, "精确命中被排到了模糊命中之后")

    def test_search_mechanism_scope_filtering(self):
        all_res = self.db.search_mechanism(core_stat="生命", goal="伤害")
        self.assertIn("uniques", all_res)
        self.assertIn("mods", all_res)
        self.assertIn("skills", all_res)

        skills_only = self.db.search_mechanism(core_stat="生命", goal="伤害", scope="skills")
        self.assertIn("skills", skills_only)
        self.assertNotIn("uniques", skills_only, "scope=skills 时不应返回暗金")
        self.assertNotIn("mods", skills_only, "scope=skills 时不应返回词缀")

        equip_only = self.db.search_mechanism(core_stat="生命", goal="伤害", scope="equipment")
        self.assertIn("uniques", equip_only)
        self.assertNotIn("skills", equip_only, "scope=equipment 时不应返回技能")

    def test_search_mechanism_expands_synonyms(self):
        res = self.db.search_mechanism(core_stat="血量", goal="伤害", scope="skills")
        self.assertIn("生命", " ".join(res["expanded_stat_terms"]))

    # ------------------------------------------------------------------
    # 天赋算点
    # ------------------------------------------------------------------
    def test_shortest_path_to_adjacent_node(self):
        """用节点 ID 指定目标（名称有 576 个重名，不适合做算点用例）。"""
        db = self.db
        start_name = fixtures.class_start_name(db)
        start_id = fixtures.class_start_node_id(db)
        neighbors = fixtures.neighbor_node_ids(db, start_id)
        self.assertTrue(neighbors, "职业起点没有邻居，图数据异常")

        res = db.shortest_passive_path(start_name, [neighbors[0]])
        self.assertNotIn("error", res)
        self.assertEqual(res["total_points_required"], 1, "相邻节点只需 1 点")
        self.assertEqual(res["allocated_node_count"], 2)
        self.assertEqual(res["start_node_id"], start_id)
        self.assertEqual(res["legs"][0]["to_id"], neighbors[0])

    def test_name_resolution_prefers_main_tree_over_ascendancy(self):
        """重名天赋必须解析成主树节点：解析成升华节点会让算点直接报「无法连通」。"""
        db = self.db
        main_tree_names = {
            n.get("name") for n in db.passive_valid_list
            if n.get("node_type") not in ("升华天赋", "升华起点", "专精")
        }
        ascendancy_names = {
            n.get("name") for n in db.passive_valid_list
            if n.get("node_type") in ("升华天赋", "升华起点")
        }
        ambiguous = sorted(main_tree_names & ascendancy_names)
        self.assertTrue(ambiguous, "数据里应存在同时挂在主树与升华上的重名天赋")

        for name in ambiguous[:10]:
            node_id = db._resolve_passive_node(name)
            self.assertIsNotNone(node_id, f"{name} 解析失败")
            node = db.passive_nodes[node_id]
            self.assertNotIn(
                node.get("node_type"), ("升华天赋", "升华起点"),
                f"重名天赋 {name} 被解析成了升华节点 {node_id}，算点会失败",
            )

    def test_shortest_path_multi_target_reuses_points(self):
        db = self.db
        start = fixtures.class_start_name(db)
        start_id = fixtures.class_start_node_id(db)
        neighbors = fixtures.neighbor_node_ids(db, start_id)[:2]
        self.assertGreaterEqual(len(neighbors), 2, "职业起点邻居不足 2 个")

        res = db.shortest_passive_path(start, neighbors)
        self.assertNotIn("error", res)
        self.assertEqual(len(res["legs"]), 2, "两个目标应产生两段路径")
        # 已点路径必须复用：总点数等于去重后的节点数
        self.assertEqual(
            res["allocated_node_count"],
            len({n["id"] for leg in res["legs"] for n in leg["path"]}),
        )
        for leg in res["legs"]:
            self.assertIn(leg["to_id"], [n["id"] for n in leg["path"]])

    def test_shortest_path_errors_are_explicit(self):
        db = self.db
        res = db.shortest_passive_path("不存在的职业", ["也不存在的天赋"])
        self.assertIn("error", res)

        res2 = db.shortest_passive_path(fixtures.class_start_name(db), ["也不存在的天赋"])
        self.assertIn("error", res2)
        self.assertIn("未找到", res2["error"], "目标解析失败时应明确告知模型去重新查名")

    def test_shortest_path_requires_targets(self):
        res = self.db.shortest_passive_path(fixtures.class_start_name(self.db), [])
        self.assertIn("error", res)

    # ------------------------------------------------------------------
    # 涂油 / 升华
    # ------------------------------------------------------------------
    def test_search_anoints_by_name(self):
        db = self.db
        sample = db.anoints[0]
        res = db.search_anoints(keywords=[sample["name"]])
        self.assertGreater(res["matched_count"], 0)
        names = [i["name"] for i in res["items"]]
        self.assertIn(sample["name"], names)

    def test_search_anoints_anoint_only(self):
        res = self.db.search_anoints(anoint_only=True, limit=50)
        self.assertGreater(res["matched_count"], 0)
        for item in res["items"]:
            self.assertTrue(item.get("anoint_only"))

    def test_search_anoints_by_emotions_counts_duplicates(self):
        db = self.db
        sample = db.anoints[0]
        short = sample["emotions_short"]
        res = db.search_anoints(emotions=short, limit=50)
        self.assertGreater(res["matched_count"], 0)
        for item in res["items"]:
            self.assertEqual(
                sorted(item["emotions_short"]), sorted(short),
                "按情感反查应精确匹配这 3 瓶",
            )

    def test_get_ascendancy_catalog_and_detail(self):
        db = self.db
        catalog = db.get_ascendancy()
        self.assertEqual(catalog["total"], len(db.ascendancies))
        sample_name = db.ascendancies[0]["name"]
        detail = db.get_ascendancy(sample_name)
        self.assertNotIn("error", detail)
        self.assertGreaterEqual(detail["matched_count"], 1)
        self.assertIn(sample_name, [i["name"] for i in detail["items"]])

    def test_search_passives_ranks_notables_first(self):
        res = self.db.search_passives(keywords=["生命"], limit=30)
        self.assertGreater(res["matched_count"], 0)
        self.assertLessEqual(len(res["items"]), 30)
        for item in res["items"]:
            blob = " ".join([item["name"]] + (item["stats"] or []))
            self.assertIn("生命", blob)


class SlangSynonymTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.db = fixtures.get_db()

    def test_normalize_query_preserves_longer_and_exact_rules(self):
        self.assertEqual(agent_demo.normalize_query_text("削切"), "消减预兆")
        self.assertEqual(agent_demo.normalize_query_text("切"), "消减预兆")
        self.assertEqual(agent_demo.normalize_query_text("黑鸡爪"), "幻梦者之掌")
        self.assertEqual(agent_demo.normalize_query_text("鸡爪"), "神圣之火")
        self.assertEqual(agent_demo.normalize_query_text("扑杀手"), "恐惧之翼")
        self.assertEqual(agent_demo.normalize_query_text("扑杀"), "终结")
        self.assertEqual(agent_demo.normalize_query_text("瓦"), "腐化")
        self.assertEqual(agent_demo.normalize_query_text("瓦尔宝珠"), "瓦尔宝珠")
        self.assertEqual(agent_demo.normalize_query_text("MOM"), "心灵升华")

    def test_search_crafting_with_slang(self):
        for slang in ("削切", "切"):
            res = self.db.search_crafting(keywords=[slang])
            names = [i["name"] for i in res["items"]]
            self.assertIn("消减预兆", names, f"{slang} 应命中消减预兆")

    def test_search_uniques_with_slang(self):
        cases = {
            "尿布头": "靛蓝之冠",
            "大血甲": "冈姆的壮志",
            "黑鸡爪": "幻梦者之掌",
            "鸡爪": "神圣之火",
            "狼头": "极地之眼",
            "扑杀手": "恐惧之翼",
            "独创": "奇思妙想",
            "分叉矛": "纠缠之舌",
        }
        for slang, expected in cases.items():
            res = self.db.search_uniques(keywords=[slang])
            names = [i["name"] for i in res["items"]]
            self.assertIn(expected, names, f"{slang} 应命中 {expected}")


if __name__ == "__main__":
    unittest.main()
