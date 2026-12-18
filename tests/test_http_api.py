"""HTTP 层测试：路由、懒加载、路径穿越与端口回退。

用一个跑在 127.0.0.1:随机端口 的真实服务实例发请求，不 mock Handler，
这样路由分支、JSON 序列化和 Content-Length 的问题都能被抓到。
"""
from __future__ import annotations

import json
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tests import fixtures  # noqa: E402


class HttpApiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import agent_demo
        import web_ui

        cls.agent_demo = agent_demo
        cls.web_ui = web_ui
        cls._tmpdir = tempfile.TemporaryDirectory()
        cls._orig_settings_path = agent_demo.SETTINGS_PATH
        agent_demo.SETTINGS_PATH = Path(cls._tmpdir.name) / "runtime_settings.json"
        cls._orig_log_message = web_ui.Handler.log_message
        web_ui.Handler.log_message = lambda *a, **k: None  # 静音请求日志
        cls.server, _ = web_ui.create_http_server(0)  # 0 = 让系统分配空闲端口
        cls.port = cls.server.server_address[1]
        cls.base = f"http://127.0.0.1:{cls.port}"
        # 显式清空代理，避免系统代理把 127.0.0.1 也劫走
        cls.opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        cls.thread = threading.Thread(
            target=cls.server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True
        )
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        cls.thread.join(timeout=5)
        cls.web_ui.Handler.log_message = cls._orig_log_message
        cls.agent_demo.SETTINGS_PATH = cls._orig_settings_path
        cls._tmpdir.cleanup()

    # ------------------------------------------------------------------
    # 请求助手
    # ------------------------------------------------------------------
    def get(self, path, timeout=30):
        try:
            with self.opener.open(self.base + path, timeout=timeout) as resp:
                return resp.status, resp.headers, resp.read()
        except urllib.error.HTTPError as e:
            return e.code, e.headers, e.read()

    def post(self, path, payload, timeout=120):
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        req = urllib.request.Request(
            self.base + path, data=data,
            headers={"Content-Type": "application/json"}, method="POST",
        )
        try:
            with self.opener.open(req, timeout=timeout) as resp:
                return resp.status, resp.headers, resp.read()
        except urllib.error.HTTPError as e:
            return e.code, e.headers, e.read()

    def get_json(self, path):
        status, headers, body = self.get(path)
        return status, json.loads(body.decode("utf-8"))

    def post_json(self, path, payload):
        status, headers, body = self.post(path, payload)
        return status, json.loads(body.decode("utf-8"))

    # ------------------------------------------------------------------
    # 静态页面与配置
    # ------------------------------------------------------------------
    def test_index_page(self):
        status, headers, body = self.get("/")
        self.assertEqual(status, 200)
        self.assertIn("text/html", headers.get("Content-Type", ""))
        self.assertIn(b"<!DOCTYPE html>", body)
        self.assertGreater(len(body), 10000)

    def test_config_reports_real_counts(self):
        status, cfg = self.get_json("/api/config")
        self.assertEqual(status, 200)
        db = self.web_ui.DB
        self.assertEqual(cfg["stats"]["total_records"], len(db.mods))
        self.assertEqual(cfg["stats"]["unique_count"], len(db.uniques))
        self.assertEqual(cfg["stats"]["skill_count"], len(db.skills))
        self.assertTrue(cfg["unique_index"], "暗金索引为空，前端无法锚定装备名")
        self.assertTrue(cfg["skill_index"], "技能索引为空")
        self.assertTrue(cfg["passive_index"], "天赋节点索引为空，前端无法给天赋点加超链接")
        for sample in cfg["passive_index"][:10]:
            self.assertIn(sample["id"], db.passive_nodes)

    # ------------------------------------------------------------------
    # hover 数据懒加载（本次改动的核心回归点）
    # ------------------------------------------------------------------
    def test_hover_data_default_is_keywords_only(self):
        status, headers, body = self.get("/api/hover_data")
        self.assertEqual(status, 200)
        payload = json.loads(body.decode("utf-8"))
        self.assertIn("keywords", payload)
        self.assertNotIn("skills", payload, "默认响应不应再携带 4MB 技能悬浮数据")
        self.assertGreater(len(payload["keywords"]), 700)

    def test_hover_data_default_payload_is_small(self):
        _, _, default_body = self.get("/api/hover_data")
        _, _, all_body = self.get("/api/hover_data?scope=all")
        self.assertGreater(len(all_body), len(default_body), "scope=all 应当更大")
        # 首屏体积必须显著小于全量，否则懒加载没生效
        self.assertLess(
            len(default_body), len(all_body) * 0.25,
            f"默认 hover 载荷 {len(default_body)} 字节，相对全量 {len(all_body)} 仍然过大",
        )
        self.assertLess(len(default_body), 2 * 1024 * 1024)

    def test_hover_data_scope_skills(self):
        status, payload = self.get_json("/api/hover_data?scope=skills")
        self.assertEqual(status, 200)
        self.assertIn("skills", payload)
        self.assertNotIn("keywords", payload)
        self.assertEqual(len(payload["skills"]), len(self.web_ui.DB.skills))
        slug = fixtures.sample_skill_slug(self.web_ui.DB)
        self.assertIn(slug, payload["skills"])
        self.assertIn("icon_web_path", payload["skills"][slug])

    def test_hover_data_scope_all(self):
        status, payload = self.get_json("/api/hover_data?scope=all")
        self.assertEqual(status, 200)
        self.assertIn("skills", payload)
        self.assertIn("keywords", payload)

    def test_hover_single_skill_on_demand(self):
        db = self.web_ui.DB
        slug = fixtures.sample_skill_slug(db)
        status, payload = self.get_json(f"/api/hover_data?scope=skill&slug={slug}")
        self.assertEqual(status, 200)
        self.assertEqual(payload["skill"]["slug"], slug)
        self.assertEqual(payload["skill"]["name"], db.skills_by_slug[slug]["name"])

        status, payload = self.get_json("/api/hover_data?scope=skill&slug=nope")
        self.assertEqual(status, 404)
        self.assertIn("error", payload)

    def test_hover_data_unknown_scope_returns_empty_object(self):
        status, payload = self.get_json("/api/hover_data?scope=bogus")
        self.assertEqual(status, 200)
        self.assertEqual(payload, {})

    # ------------------------------------------------------------------
    # 图鉴数据接口
    # ------------------------------------------------------------------
    def test_settings_endpoint(self):
        status, payload = self.get_json("/api/settings")
        self.assertEqual(status, 200)
        self.assertEqual(payload["defaults"], self.web_ui.DEFAULT_RUNTIME_SETTINGS)
        for key in self.web_ui.DEFAULT_RUNTIME_SETTINGS:
            self.assertIn(key, payload["settings"])

    def test_settings_roundtrip_for_model_context_settings(self):
        """设置中心「模型与 API」新增的上下文窗口三项：能存能读，越界被钳制。"""
        import tempfile

        import agent_demo

        with tempfile.TemporaryDirectory() as tmp:
            settings_path = Path(tmp) / "runtime_settings.json"
            with mock.patch.object(agent_demo, "SETTINGS_PATH", settings_path):
                status, payload = self.post_json("/api/settings", {"settings": {
                    "context_window": 128000,
                    "max_output_tokens": 4096,
                    "request_timeout_sec": 300,
                    "single_max_steps": 12,
                }})
                self.assertEqual(status, 200)
                self.assertTrue(payload["ok"])
                self.assertEqual(payload["settings"]["context_window"], 128000)
                self.assertEqual(payload["settings"]["request_timeout_sec"], 300)

                status, payload = self.get_json("/api/settings")
                self.assertEqual(status, 200)
                self.assertEqual(payload["settings"]["context_window"], 128000)
                self.assertEqual(payload["settings"]["max_output_tokens"], 4096)
                self.assertEqual(payload["settings"]["single_max_steps"], 12)

                # 越界不是写进去，而是贴到区间边界
                status, payload = self.post_json("/api/settings", {"settings": {"context_window": 5}})
                self.assertEqual(payload["settings"]["context_window"], 2000)
                status, payload = self.post_json("/api/settings", {"settings": {"max_output_tokens": 0}})
                self.assertEqual(payload["settings"]["max_output_tokens"], 0)

    def test_passive_graph_edges_resolve(self):
        status, payload = self.get_json("/api/passive_graph")
        self.assertEqual(status, 200)
        nodes = payload["nodes"]
        self.assertGreater(len(nodes), 4000)
        for a, b in payload["edges"][:2000]:
            self.assertIn(a, nodes)
            self.assertIn(b, nodes)
        self.assertTrue(payload["class_starts"])

    def test_passive_graph_planner_metadata(self):
        """规划器依赖的元数据：点数、职业组、圆心、图集索引，少一样前端就瘫一半。"""
        status, payload = self.get_json("/api/passive_graph")
        self.assertEqual(status, 200)
        self.assertEqual(payload["points"], {"total": 123, "ascendancy": 8})
        self.assertTrue(payload["class_groups"], "缺少职业组，无法选职业起点")
        self.assertTrue(payload["group_centers"], "缺少分组圆心，连线画不出弧")
        self.assertTrue(payload["ascendancy_starts"], "缺少升华起点映射")
        self.assertTrue(payload["meta"].get("data_version"), "缺少数据版本，赛季更新后没法核对")

        nodes = payload["nodes"]
        sample = next(iter(nodes.values()))
        for key in ("id", "n", "t", "s", "x", "y", "i", "g", "o", "oi"):
            self.assertIn(key, sample, f"节点缺字段 {key}")
        self.assertTrue(any(n.get("asc") for n in nodes.values()), "升华节点没进图")

        # 涂油专属（DeliriumAnoint_*）节点在数据里是零邻居孤点，但它们是特殊机制节点，
        # 必须保留并带 sp/bl 标记，前端才能把它们画出来并标记涂油
        degree = {nid: 0 for nid in nodes}
        for a, b in payload["edges"]:
            degree[a] += 1
            degree[b] += 1
        specials = [nid for nid, n in nodes.items() if n.get("sp")]
        self.assertTrue(specials, "涂油专属节点被过滤掉了")
        for nid in specials:
            self.assertEqual(degree[nid], 0, f"{nid} 标了 sp 却还有连线")
            self.assertTrue(nodes[nid].get("bl"), f"{nid} 是孤点却不是涂油专属节点")

        status, atlas = self.get_json("/api/passive_atlas")
        self.assertEqual(status, 200)
        icon_count = len(atlas["icons"])
        self.assertGreater(icon_count, 100)
        bad = [nid for nid, n in nodes.items() if n["i"] >= icon_count]
        self.assertFalse(bad, f"节点引用了不存在的图集图标：{bad[:5]}")

    def test_passive_atlas_and_sprite_assets(self):
        status, atlas = self.get_json("/api/passive_atlas")
        self.assertEqual(status, 200)
        self.assertIn("PSSkillFrame", atlas["frames"])
        self.assertIn("NotableFrameAllocated", atlas["frames"])
        self.assertIn("icons", atlas["images"])

        status, headers, body = self.get("/passive-assets/skills.webp")
        self.assertEqual(status, 200)
        self.assertIn("image/webp", headers.get("Content-Type", ""))
        self.assertGreater(len(body), 10000)

        status, _, _ = self.get("/passive-assets/not-a-real-file.webp")
        self.assertEqual(status, 404)

    def test_anoints_endpoint(self):
        status, payload = self.get_json("/api/anoints")
        self.assertEqual(status, 200)
        self.assertEqual(len(payload["anoints"]), len(self.web_ui.DB.anoints))
        self.assertTrue(payload["emotions"])

    def test_ascendancies_endpoint(self):
        status, payload = self.get_json("/api/ascendancies")
        self.assertEqual(status, 200)
        self.assertEqual(payload["total"], len(self.web_ui.DB.ascendancies))

    def test_unique_detail_and_404(self):
        slug = fixtures.sample_unique_slug(self.web_ui.DB)
        status, payload = self.get_json(f"/api/unique/{urllib.parse.quote(slug)}")
        self.assertEqual(status, 200)
        self.assertEqual(payload["slug"], slug)

        status, payload = self.get_json("/api/unique/not_a_real_unique")
        self.assertEqual(status, 404)

    def test_skill_detail_endpoint(self):
        slug = fixtures.sample_skill_slug(self.web_ui.DB)
        status, payload = self.get_json(f"/api/skill/{urllib.parse.quote(slug)}")
        self.assertEqual(status, 200)
        self.assertEqual(payload["slug"], slug)

    # ------------------------------------------------------------------
    # POST 检索接口
    # ------------------------------------------------------------------
    def test_search_mods_endpoint(self):
        status, payload = self.post_json("/api/search", {"keywords": "生命"})
        self.assertEqual(status, 200)
        self.assertGreater(payload["matched_raw_rows"], 0)

    def test_search_uniques_endpoint(self):
        status, payload = self.post_json("/api/search_uniques", {"keywords": "生命"})
        self.assertEqual(status, 200)
        self.assertGreater(payload["matched_count"], 0)

    def test_search_skills_endpoint(self):
        status, payload = self.post_json("/api/search_skills", {"keywords": "火"})
        self.assertEqual(status, 200)
        self.assertGreater(payload["matched_count"], 0)

    def test_search_skills_endpoint_serves_whole_library_and_facets(self):
        status, payload = self.post_json("/api/search_skills", {"keywords": ""})
        self.assertEqual(status, 200)
        self.assertGreaterEqual(payload["matched_count"], 400, "技能页应一次返回全库，不再截前 80")
        self.assertEqual(len(payload["items"]), payload["matched_count"])
        self.assertFalse(payload["truncated"])
        self.assertTrue(payload["facets"], "筛选条词表要跟列表一起下发")
        self.assertIn("tag", payload["facets"][0])
        self.assertIn("count", payload["facets"][0])

    def test_search_skills_endpoint_applies_tags(self):
        status, payload = self.post_json("/api/search_skills", {"tags": ["火焰", "投射物"]})
        self.assertEqual(status, 200)
        self.assertGreater(payload["matched_count"], 0)
        self.assertLess(payload["matched_count"], 958)

    def test_passive_path_endpoint(self):
        db = self.web_ui.DB
        start = fixtures.class_start_name(db)
        start_id = fixtures.class_start_node_id(db)
        target_id = fixtures.neighbor_node_ids(db, start_id)[0]
        status, payload = self.post_json("/api/passive_path", {"start": start, "targets": [target_id]})
        self.assertEqual(status, 200)
        self.assertEqual(payload["total_points_required"], 1)

    def test_passive_path_requires_targets(self):
        status, payload = self.post_json("/api/passive_path", {"start": "游侠", "targets": []})
        self.assertEqual(status, 400)
        self.assertIn("error", payload)

    def test_unique_tags_endpoint_writes_through_db(self):
        with mock.patch.object(self.web_ui.DB, "set_unique_tags", return_value=["测试标签"]) as m:
            status, payload = self.post_json(
                "/api/unique_tags", {"slug": "The_Wicked_Quill", "tags": ["测试标签"]}
            )
        self.assertEqual(status, 200)
        self.assertEqual(payload["tags"], ["测试标签"])
        m.assert_called_once()

    def test_settings_post_is_forwarded(self):
        with mock.patch.object(self.web_ui, "save_runtime_settings", return_value={"limit_mods": 7}) as m:
            status, payload = self.post_json("/api/settings", {"settings": {"limit_mods": 7}})
        self.assertEqual(status, 200)
        self.assertTrue(payload["ok"])
        self.assertEqual(payload["settings"]["limit_mods"], 7)
        m.assert_called_once()

    def test_settings_reset_is_forwarded(self):
        with mock.patch.object(self.web_ui, "save_runtime_settings", return_value={}) as m:
            status, payload = self.post_json("/api/settings", {"reset": True})
        self.assertEqual(status, 200)
        m.assert_called_once_with(self.web_ui.DEFAULT_RUNTIME_SETTINGS)

    def test_invalid_json_body_returns_400(self):
        req = urllib.request.Request(
            self.base + "/api/search", data=b"{oops",
            headers={"Content-Type": "application/json"}, method="POST",
        )
        try:
            with self.opener.open(req, timeout=30) as resp:
                body = resp.read()
                status = resp.status
        except urllib.error.HTTPError as e:
            status, body = e.code, e.read()
        self.assertEqual(status, 400)
        self.assertIn("error", json.loads(body.decode("utf-8")))

    # ------------------------------------------------------------------
    # 安全与错误分支
    # ------------------------------------------------------------------
    def test_unknown_route_returns_404(self):
        status, _, _ = self.get("/api/definitely_not_here")
        self.assertEqual(status, 404)

    def test_static_routes_reject_path_traversal(self):
        attacks = [
            "/unique-images/..%2f..%2fagent_demo.py",
            "/skill-icons/..%2f..%2fweb_ui.py",
            "/assets/..%2f..%2fagent_demo.py",
            "/ascendancy-images/../../agent_demo.py",
            "/emotion-images/../../README.md",
        ]
        for path in attacks:
            status, _, body = self.get(path)
            self.assertEqual(status, 404, f"{path} 没有被挡住")
            self.assertNotIn(b"import ", body, f"{path} 泄露了源码")

    def test_static_route_does_not_serve_directories(self):
        status, _, _ = self.get("/unique-images/")
        self.assertEqual(status, 404)


class PortFallbackTests(unittest.TestCase):
    """端口回退逻辑：用假 server 保证确定性，不依赖系统端口占用情况。"""

    def test_falls_back_until_a_free_port(self):
        import web_ui

        attempted = []

        class FakeServer:
            def __init__(self, address, handler):
                attempted.append(address[1])
                if address[1] < 8801:
                    raise OSError(10013, "blocked")
                self.server_address = address

            def server_close(self):
                pass

        with mock.patch.object(web_ui, "_is_port_in_use", return_value=False), \
                mock.patch.object(web_ui, "ThreadingHTTPServer", FakeServer):
            server, port = web_ui.create_http_server(8799, max_attempts=5)

        self.assertEqual(attempted, [8799, 8800, 8801])
        self.assertEqual(port, 8801)

    def test_raises_after_all_attempts_exhausted(self):
        import web_ui

        class AlwaysFail:
            def __init__(self, address, handler):
                raise OSError(10013, "blocked")

        with mock.patch.object(web_ui, "_is_port_in_use", return_value=False), \
                mock.patch.object(web_ui, "ThreadingHTTPServer", AlwaysFail):
            with self.assertRaises(RuntimeError) as ctx:
                web_ui.create_http_server(8800, max_attempts=3)

        message = str(ctx.exception)
        self.assertIn("8800", message)
        self.assertIn("8802", message)

    def test_skips_port_that_is_already_listening(self):
        """真有人占着端口时必须顺延，不能靠 SO_REUSEADDR 静默抢占（Windows 上会抢成功）。"""
        import socket

        import web_ui

        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as occupant:
            occupant.bind(("127.0.0.1", 0))
            occupant.listen(1)
            busy_port = occupant.getsockname()[1]
            self.assertTrue(web_ui._is_port_in_use(busy_port))

            server, port = web_ui.create_http_server(busy_port, max_attempts=5)
            try:
                self.assertNotEqual(port, busy_port, "回退逻辑抢占了已有服务端口")
            finally:
                server.server_close()

    def test_is_port_in_use_detects_free_port(self):
        import socket

        import web_ui

        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
            probe.bind(("127.0.0.1", 0))
            free_port = probe.getsockname()[1]
        self.assertFalse(web_ui._is_port_in_use(free_port))

    def test_reports_actual_bound_port(self):
        """端口传 0 时返回值必须是系统真实分配的端口，否则打开浏览器会打错地址。"""
        import web_ui

        server, port = web_ui.create_http_server(0)
        try:
            self.assertGreater(port, 0)
            self.assertEqual(port, server.server_address[1])
        finally:
            server.server_close()


if __name__ == "__main__":
    unittest.main()
