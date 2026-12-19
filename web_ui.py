#!/usr/bin/env python3
"""
流放之路2（PoE2）装备词缀 Agent Web UI

零第三方依赖，直接复用 agent_demo.py 的数据库和工具：
  python3 web_ui.py
  默认访问：http://127.0.0.1:8765
"""
from __future__ import annotations
import gzip
import json
import mimetypes
import os
import socket
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import p2f_model_context as model_context
from agent_demo import (
    CUSTOM_LOGIC_EN_PATH,
    CUSTOM_LOGIC_PATH,
    DATA_PATH,
    DEFAULT_RUNTIME_SETTINGS,
    ENV_PATH,
    TOOLS,
    UNIQUES_PATH,
    ModDatabase,
    build_api_headers,
    build_system_prompt,
    call_chat_api,
    clip_tool_result,
    context_budget,
    dispatch_tool,
    get_data_paths,
    get_tools,
    load_dotenv,
    load_runtime_settings,
    normalize_lang,
    prepare_messages,
    save_runtime_settings,
    shrink_messages_to_budget,
)
from multi_agent import run_multi_agent
from shortcut import create_desktop_shortcut
from updater import UPDATE_DISABLED, check_for_update, get_local_version

ROOT = Path(__file__).resolve().parent
import p2f_bd
HTML_PATH = ROOT / "web_ui.html"
UNIQUE_IMG_DIR = ROOT / "output" / "uniques" / "images"
SKILL_ICON_DIR = ROOT / "output" / "skills" / "icons"
ASC_IMG_DIR = ROOT / "output" / "ascendancies" / "images"
EMO_IMG_DIR = ROOT / "output" / "liquid_emotions" / "images"
PASSIVE_ATLAS_PATH = ROOT / "output" / "passive_tree" / "poe2_passive_atlas.json"
PASSIVE_ASSET_DIR = ROOT / "output" / "passive_tree" / "assets"
BASE_IMG_DIR = ROOT / "output" / "bases" / "images"
CRAFTING_IMG_DIR = ROOT / "output" / "crafting" / "images"

load_dotenv(ENV_PATH)
DB_LOCK = threading.Lock()
DB_POOL: dict[str, ModDatabase] = {}


def available_langs() -> list[str]:
    langs = ["zh"]
    if get_data_paths("en")["mods"].exists():
        langs.append("en")
    return langs


def get_db(lang: str | None = None) -> ModDatabase:
    lg = normalize_lang(lang if lang is not None else load_runtime_settings().get("lang", "zh"))
    if lg == "en" and not get_data_paths("en")["mods"].exists():
        lg = "zh"
    if lg in DB_POOL:
        return DB_POOL[lg]
    with DB_LOCK:
        if lg not in DB_POOL:
            DB_POOL[lg] = ModDatabase(lang=lg)
        return DB_POOL[lg]


DB = get_db("zh")
CANCELLED_REQUESTS: set[str] = set()
PROGRESS_LOCK = threading.Lock()
REQUEST_PROGRESS: dict[str, list[str]] = {}

# 天赋规划器：节点图按语言懒加载缓存（5,000+ 节点，逐请求重建太浪费）
PASSIVE_SKIP_TYPES = {"专精", "Mastery"}
PASSIVE_PAYLOAD_BY_LANG: dict[str, dict] = {}
PASSIVE_PAYLOAD_LOCK = threading.Lock()


def _load_passive_atlas() -> dict:
    try:
        return json.loads(PASSIVE_ATLAS_PATH.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"version": "", "images": {}, "icons": [], "index": {}, "frames": {}}


PASSIVE_ATLAS = _load_passive_atlas()


def get_passive_payload(lang: str | None = None) -> dict:
    """把离线天赋图压成前端直接可用的一份载荷（节点/边/职业组/点数/圆心/图集索引）。"""
    db = get_db(lang)
    lg = db.lang
    if lg in PASSIVE_PAYLOAD_BY_LANG:
        return PASSIVE_PAYLOAD_BY_LANG[lg]
    with PASSIVE_PAYLOAD_LOCK:
        if lg in PASSIVE_PAYLOAD_BY_LANG:
            return PASSIVE_PAYLOAD_BY_LANG[lg]

        nodes_out: dict[str, dict] = {}
        for nid, n in db.passive_nodes.items():
            if n.get("is_dnt") or n.get("node_type") in PASSIVE_SKIP_TYPES:
                continue
            if n.get("x") == 0.0 and n.get("y") == 0.0 and not n.get("neighbors"):
                continue
            item = {
                "id": nid,
                "n": n.get("name", ""),
                "t": n.get("node_type", "Small" if lg == "en" else "小天赋"),
                "s": n.get("stats") or [],
                "x": n.get("x", 0.0),
                "y": n.get("y", 0.0),
                "i": n.get("icon_index", -1),
                "g": n.get("group", ""),
                "o": n.get("orbit", 0),
                "oi": n.get("orbit_index", 0),
            }
            asc = n.get("ascendancy") or ""
            if asc:
                item["asc"] = asc
            if n.get("is_notable"):
                item["nb"] = 1
            if n.get("is_keystone"):
                item["kb"] = 1
            if n.get("is_jewel_socket"):
                item["jb"] = 1
            if n.get("is_blighted"):
                item["bl"] = 1
            flavour = n.get("flavour_text") or []
            if flavour:
                item["f"] = flavour
            node_name = n.get("name", "")
            anoint = db.anoints_by_name.get(node_name)
            if not anoint and "(" in node_name and node_name.endswith(")"):
                cn_part = node_name.rsplit("(", 1)[1][:-1].strip()
                anoint = db.anoints_by_name.get(cn_part)
            if anoint:
                item["a"] = anoint["recipe_str"]
            nodes_out[nid] = item

        edges_out = []
        seen_edges = set()
        for nid in nodes_out:
            for nb in (db.passive_nodes[nid].get("neighbors") or []):
                if nb in nodes_out:
                    pair = (nid, nb) if nid < nb else (nb, nid)
                    if pair not in seen_edges:
                        seen_edges.add(pair)
                        edges_out.append([pair[0], pair[1]])

        # 零邻居节点分两种：
        #   1) 涂油专属（isBlighted，DeliriumAnoint_*）：保留并标 sp，前端单独渲染、可标记涂油
        #   2) 只剩 [DNT] 邻居的废弃升华桩（名字是 AscendancyTemplar1Small2 这种）：直接隐藏
        degree = {nid: 0 for nid in nodes_out}
        for a, b in edges_out:
            degree[a] += 1
            degree[b] += 1
        for nid, deg in list(degree.items()):
            if deg != 0:
                continue
            if nodes_out[nid].get("bl"):
                nodes_out[nid]["sp"] = 1
            else:
                nodes_out.pop(nid, None)

        payload = {
            "nodes": nodes_out,
            "edges": edges_out,
            "meta": db.passive_meta,
            "class_starts": db.passive_class_starts,
            "class_groups": db.passive_class_groups,
            "ascendancy_starts": db.passive_ascendancy_starts,
            "points": db.passive_points,
            "constants": db.passive_constants,
            "group_centers": db.passive_group_centers,
            "atlas": {
                "version": PASSIVE_ATLAS.get("version", ""),
                "images": PASSIVE_ATLAS.get("images", {}),
                "icon_count": len(PASSIVE_ATLAS.get("icons") or []),
            },
        }
        PASSIVE_PAYLOAD_BY_LANG[lg] = payload
        return payload


PASSIVE_INDEX_BY_LANG: dict[str, list[dict]] = {}


def get_passive_index(lang: str | None = None) -> list[dict]:
    """构建供前端 AI 回复超链接使用的核心/基石/升华天赋索引（按优先级去重）。"""
    db = get_db(lang)
    lg = db.lang
    if lg in PASSIVE_INDEX_BY_LANG:
        return PASSIVE_INDEX_BY_LANG[lg]

    candidates = []
    for n in db.passive_valid_list:
        nid = str(n.get("id") or "")
        name = (n.get("name") or "").strip()
        if not nid or not name or n.get("is_dnt"):
            continue
        ntype = n.get("node_type") or ""
        is_keystone = bool(n.get("is_keystone")) or ntype in ("基石天赋", "Keystone")
        is_notable = bool(n.get("is_notable")) or ntype in ("核心天赋", "Notable", "Ascendancy Notable")
        is_asc = ntype in ("升华天赋", "Ascendancy", "Ascendancy Notable", "Ascendancy Small")
        if not (is_keystone or is_notable or (is_asc and is_notable)):
            if not (is_asc and len(n.get("stats") or []) >= 2):
                continue
        en_part, cn_part = "", ""
        if "(" in name and name.endswith(")"):
            en_part = name.rsplit("(", 1)[0].strip()
            cn_part = name.rsplit("(", 1)[1][:-1].strip()
        elif lg == "en":
            en_part = name
        else:
            cn_part = name
        prio = 0 if (is_keystone and not is_asc) else (1 if (is_notable and not is_asc) else (2 if is_notable else 3))
        candidates.append((prio, {
            "id": nid,
            "name": name,
            "cn": cn_part,
            "en": en_part,
            "type": ntype,
            "asc": n.get("ascendancy") or "",
        }))

    candidates.sort(key=lambda x: (x[0], -len(x[1]["name"])))
    seen_name: set[str] = set()
    out: list[dict] = []
    for _, item in candidates:
        key = item["name"].lower()
        if key in seen_name:
            continue
        seen_name.add(key)
        out.append(item)
    PASSIVE_INDEX_BY_LANG[lg] = out
    return out


def push_progress(request_id: str, text: str):
    if not request_id:
        return
    with PROGRESS_LOCK:
        lst = REQUEST_PROGRESS.setdefault(request_id, [])
        lst.append(text)
        if len(lst) > 30:
            del lst[:-30]


def run_chat(
    user_messages: list,
    base_url: str,
    api_key: str,
    model: str,
    request_id: str = "",
    concise: bool = True,
    max_steps: int | None = None,
    lang: str | None = None,
) -> dict:
    # 每次对话动态读取最新 custom_logic 与 runtime_settings，修改后立即生效
    rs = load_runtime_settings()
    db = get_db(lang if lang is not None else rs.get("lang", "zh"))
    lg = db.lang
    if max_steps is None:
        max_steps = rs["single_max_steps"]
    context_window = model_context.window(rs, base_url, model, api_key)
    messages, _dropped = prepare_messages(
        build_system_prompt(concise=concise, lang=lg) + p2f_bd.PROMPT,
        user_messages,
        context_window=context_window,
        reserve_tokens=rs["max_output_tokens"],
    )
    tool_trace = []
    tool_skills = {}
    last_passive_path = None
    active_tools = get_tools(lg)
    turn_budget = model_context.budget(context_window, rs["max_output_tokens"], active_tools)
    for step in range(max_steps):
        if request_id and request_id in CANCELLED_REQUESTS:
            CANCELLED_REQUESTS.discard(request_id)
            return {"reply": "", "tool_trace": tool_trace, "cancelled": True}
        tc_mode = "required" if (step == 0 and rs["require_tool_first"]) else "auto"
        messages = shrink_messages_to_budget(messages, turn_budget)
        data = model_context.request(call_chat_api, base_url, api_key, model, messages, active_tools,
                                     tc_mode, context_window, rs["max_output_tokens"])
        if request_id and request_id in CANCELLED_REQUESTS:
            CANCELLED_REQUESTS.discard(request_id)
            return {"reply": "", "tool_trace": tool_trace, "cancelled": True}
        msg = data["choices"][0]["message"]
        messages.append(msg)
        tool_calls = msg.get("tool_calls")
        if not tool_calls:
            return {
                "reply": msg.get("content", ""),
                "tool_trace": tool_trace,
                "tool_skills": list(tool_skills.values()),
                "passive_path": last_passive_path,
            }
        for tc in tool_calls:
            if request_id and request_id in CANCELLED_REQUESTS:
                CANCELLED_REQUESTS.discard(request_id)
                return {"reply": "", "tool_trace": tool_trace, "cancelled": True}
            fn_name = tc["function"]["name"]
            fn_args = json.loads(tc["function"].get("arguments") or "{}")
            push_progress(request_id, f"[Single Agent] Calling {fn_name}..." if lg == "en" else f"[单 Agent] 调用 {fn_name}…")
            result_str = dispatch_tool(db, fn_name, fn_args)
            result_obj = json.loads(result_str)
            if fn_name == "shortest_passive_path" and not result_obj.get("error"):
                last_passive_path = result_obj
            # 精简摘要给前端展示
            summary = {}
            if fn_name == "search_mods":
                summary = {
                    "matched_raw_rows": result_obj.get("matched_raw_rows", 0),
                    "grouped_count": result_obj.get("grouped_count", 0),
                }
            elif fn_name == "calc_mod_probability":
                summary = {
                    "pool_mod_count": result_obj.get("pool_mod_count", 0),
                    "total_weight": result_obj.get("total_weight", 0),
                    "combined_probability_pct": result_obj.get("combined_probability_pct"),
                }
            elif fn_name in ("search_uniques", "search_keywords"):
                summary = {
                    "matched_count": result_obj.get("matched_count", 0),
                }
            elif fn_name == "get_skill_detail":
                if result_obj.get("slug") and result_obj.get("name"):
                    tool_skills[result_obj["slug"]] = {
                        "slug": result_obj["slug"],
                        "name": result_obj["name"],
                        "category": result_obj.get("category", ""),
                    }
                summary = {
                    "name": result_obj.get("name"),
                    "level_rows": len((result_obj.get("level_effect") or {}).get("rows") or []),
                    "supported_by": len(result_obj.get("supported_by_names") or []),
                }
            elif fn_name == "rank_skills_by_level":
                top = result_obj.get("top_items") or []
                for it in top:
                    if it.get("slug") and it.get("name"):
                        tool_skills[it["slug"]] = {
                            "slug": it["slug"],
                            "name": it["name"],
                            "category": it.get("category", ""),
                        }
                summary = {
                    "scanned_gems": result_obj.get("scanned_gems", 0),
                    "matched_count": result_obj.get("matched_count", 0),
                    "top1": f"{top[0]['name']} ({top[0]['metric_value']})" if top else "-",
                }
            elif fn_name == "search_skills":
                for it in (result_obj.get("items") or []):
                    if it.get("slug") and it.get("name"):
                        tool_skills[it["slug"]] = {
                            "slug": it["slug"],
                            "name": it["name"],
                            "category": it.get("category", ""),
                        }
                summary = {"matched_count": result_obj.get("matched_count", 0)}
            elif fn_name == "search_mechanism":
                for it in (result_obj.get("skills") or []):
                    if it.get("slug") and it.get("name"):
                        tool_skills[it["slug"]] = {
                            "slug": it["slug"],
                            "name": it["name"],
                            "category": it.get("category", ""),
                        }
                summary = {
                    "unique_matched_count": result_obj.get("unique_matched_count", 0),
                    "mod_matched_count": result_obj.get("mod_matched_count", 0),
                    "skill_matched_count": result_obj.get("skill_matched_count", 0),
                }
            tool_trace.append({"name": fn_name, "args": fn_args, "summary": summary})
            messages.append({
                "role": "tool",
                "tool_call_id": tc["id"],
                "content": clip_tool_result(result_str, context_window, f"工具 {fn_name} 的结果"),
            })
    return {
        "reply": (
            f"（已达单 Agent 最大轮次 {max_steps}（single_max_steps）：模型连续 {max_steps} 步都在调工具，"
            "这是本地轮次上限，不是 API 报错。可在 设置中心 → 检索与返回上限 调大"
            "「单 Agent 最大轮次」，或把问题拆成更小的范围再问。）"
        ),
        "tool_trace": tool_trace,
        "limit_hit": "single_max_steps",
        "limit_value": max_steps,
    }


COMPRESS_MIN_BYTES = 1024  # 小于这个体量的响应压了也省不了几个字节，反而多耗 CPU


def _accepts_gzip(accept_encoding: str) -> bool:
    """解析 Accept-Encoding，正确处理 q=0（明确拒绝）与通配符 *。"""
    for part in (accept_encoding or "").split(","):
        token, _, params = part.strip().partition(";")
        if token.strip().lower() not in ("gzip", "*"):
            continue
        quality = 1.0
        for param in params.split(";"):
            key, _, value = param.partition("=")
            if key.strip().lower() != "q":
                continue
            try:
                quality = float(value)
            except ValueError:
                quality = 0.0
        if quality > 0:
            return True
    return False


class Handler(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):
        sys.stderr.write(f"[WebUI] {self.address_string()} - {fmt % args}\n")

    def _send_body(
        self,
        body: bytes,
        content_type: str,
        status: int = 200,
    ):
        """统一出口：按客户端能力选择 gzip，并保证 Content-Length 与实际字节数一致。"""
        if len(body) >= COMPRESS_MIN_BYTES and _accepts_gzip(self.headers.get("Accept-Encoding", "")):
            body = gzip.compress(body, compresslevel=6)
            compressed = True
        else:
            compressed = False
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        # 本地图鉴数据更新频繁，禁止浏览器启发式缓存，避免刷新后仍读到旧数据
        self.send_header("Cache-Control", "no-store, must-revalidate")
        if compressed:
            self.send_header("Content-Encoding", "gzip")
        # 同一 URL 可能返回压缩或未压缩两种表示，必须声明，避免被缓存串味
        self.send_header("Vary", "Accept-Encoding")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _send_json(self, obj: dict, status: int = 200):
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self._send_body(body, "application/json; charset=utf-8", status)

    def _read_json(self) -> dict:
        length = int(self.headers.get("Content-Length", "0"))
        raw = self.rfile.read(length) if length > 0 else b"{}"
        return json.loads(raw.decode("utf-8"))

    def do_GET(self):
        path_only, _, query_str = self.path.partition("?")
        query = urllib.parse.parse_qs(query_str)
        req_lang = (query.get("lang", [""])[0] or "").strip() or None
        db = get_db(req_lang)
        lang = db.lang

        if path_only in ("/", "/index.html"):
            self._send_body(HTML_PATH.read_bytes(), "text/html; charset=utf-8")
        elif path_only == "/passive-route":
            from p2f_route import LATEST
            if LATEST.is_file():
                self._send_body(LATEST.read_bytes(), "text/html; charset=utf-8")
            else:
                self._send_body("尚无加点路线。请先在 Codex 中让 P2F 生成天赋加点路线。".encode(), "text/plain; charset=utf-8", 404)
        elif path_only in ("/p2f_bd.js", "/p2f_bd.css"):
            mime = "text/javascript" if path_only.endswith(".js") else "text/css"
            self._send_body((ROOT / path_only[1:]).read_bytes(), mime + "; charset=utf-8")
        elif path_only == "/api/config":
            env_key = os.environ.get("API_KEY") or os.environ.get("OPENAI_API_KEY", "")
            self._send_json({
                "version": get_local_version(),
                "lang": lang,
                "available_langs": available_langs(),
                "default_base_url": os.environ.get("BASE_URL") or os.environ.get("OPENAI_BASE_URL", "https://api.deepseek.com/v1"),
                "default_model": os.environ.get("MODEL", "deepseek-chat"),
                "has_env_key": bool(env_key),
                "stats": {
                    "total_records": len(db.mods),
                    "category_count": len(db.categories),
                    "categories": db.categories,
                    "sources": db.sources,
                    "unique_count": len(db.uniques),
                    "unique_tabs": db.unique_tabs,
                    "unique_classes": db.unique_classes,
                    "unique_custom_tags": db.all_custom_unique_tags(),
                    "skill_count": len(db.skills),
                    "keyword_count": len(db.keywords),
                    "passive_count": len(db.passive_valid_list),
                    "anoint_count": len(db.anoints),
                    "base_count": len(db.bases),
                    "base_groups": db.base_groups,
                    "base_categories": db.base_categories,
                    "vaal_enchant_count": len(db.vaal_enchants),
                    "crafting_count": len(db.crafting),
                },
                "unique_index": [
                    {"name": u.get("name", ""), "slug": u.get("slug", ""), "item_class": u.get("item_class", "")}
                    for u in db.uniques
                    if u.get("name") and u.get("slug")
                ],
                "skill_index": [
                    {"name": s.get("name", ""), "slug": s.get("slug", ""), "category": s.get("category", "")}
                    for s in db.skills
                    if s.get("name") and s.get("slug")
                ],
                "base_index": [
                    {"name": b.get("name", ""), "slug": b.get("slug", ""), "category": b.get("category", "")}
                    for b in db.bases
                    if b.get("name") and len(b.get("name", "")) >= 3
                ],
                "passive_index": get_passive_index(lang),
            })
        elif path_only == "/api/hover_data":
            # 首屏只需要关键词（~0.5MB）；全量技能悬浮数据（~4MB）对当前 UI 无用，
            # 改为按需拉取：?scope=keywords|skills|all，或 ?scope=skill&slug=xxx 取单个。
            scope = (query.get("scope", ["keywords"])[0] or "keywords").strip().lower()
            payload: dict = {}

            if scope in ("keywords", "all"):
                payload["keywords"] = {
                    alias: {"name": kw["name"], "description": kw["description"]}
                    for alias, kw in db.keywords_by_alias.items()
                }
            if scope in ("skills", "all"):
                skills_map = {}
                for s in db.skills:
                    icon_f = s.get("icon_file") or ""
                    item = dict(s)
                    item["icon_web_path"] = f"/skill-icons/{Path(icon_f).name}" if icon_f else ""
                    skills_map[s["slug"]] = item
                payload["skills"] = skills_map
            if scope == "skill":
                slug = (query.get("slug", [""])[0] or "").strip()
                skill = db.skills_by_slug.get(slug)
                if not skill:
                    self._send_json({"error": f"未找到技能: {slug}"}, 404)
                    return
                icon_f = skill.get("icon_file") or ""
                item = dict(skill)
                item["icon_web_path"] = f"/skill-icons/{Path(icon_f).name}" if icon_f else ""
                payload["skill"] = item

            self._send_json(payload)
        elif self.path == "/api/settings":
            self._send_json({
                "settings": load_runtime_settings(),
                "defaults": DEFAULT_RUNTIME_SETTINGS,
            })
        elif self.path == "/api/update_check":
            self._send_json(check_for_update())
        elif self.path == "/api/update_status":
            self._send_json({"running": False, "done": False, "can_apply": False,
                             "error": UPDATE_DISABLED, "status": "", "result": None})
        elif self.path.startswith("/api/chat_progress/"):
            req_id = urllib.parse.unquote(self.path[len("/api/chat_progress/"):]).strip("/")
            with PROGRESS_LOCK:
                steps = list(REQUEST_PROGRESS.get(req_id, []))
            self._send_json({"steps": steps})
        elif path_only == "/api/crafting":
            items = []
            for c in db.crafting:
                obj = dict(c)
                img_f = c.get("image_file") or ""
                if img_f and (CRAFTING_IMG_DIR / Path(img_f).name).exists():
                    obj["icon_web_path"] = f"/crafting-images/{Path(img_f).name}"
                else:
                    obj["icon_web_path"] = c.get("image_url") or ""
                items.append(obj)
            self._send_json({"total": len(items), "categories": db.crafting_categories, "items": items})
        elif self.path.startswith("/crafting-images/"):
            fname = Path(urllib.parse.unquote(self.path[len("/crafting-images/"):])).name
            img_path = CRAFTING_IMG_DIR / fname
            if not img_path.exists() or not img_path.is_file():
                self.send_error(404)
                return
            data = img_path.read_bytes()
            ctype, _ = mimetypes.guess_type(str(img_path))
            self.send_response(200)
            self.send_header("Content-Type", ctype or "image/webp")
            self.send_header("Cache-Control", "public, max-age=86400")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
        elif path_only == "/api/anoints":
            emos = []
            for e in db.emotions:
                obj = dict(e)
                obj["icon_web_path"] = f"/emotion-images/{Path(e['icon_file']).name}" if e.get("icon_file") else ""
                emos.append(obj)
            self._send_json({"emotions": emos, "anoints": db.anoints})
        elif self.path.startswith("/emotion-images/"):
            fname = Path(urllib.parse.unquote(self.path[len("/emotion-images/"):])).name
            img_path = EMO_IMG_DIR / fname
            if not img_path.exists() or not img_path.is_file():
                self.send_error(404)
                return
            data = img_path.read_bytes()
            ctype, _ = mimetypes.guess_type(str(img_path))
            self.send_response(200)
            self.send_header("Content-Type", ctype or "image/webp")
            self.send_header("Cache-Control", "public, max-age=86400")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
        elif path_only == "/api/ascendancies":
            items = []
            for a in db.ascendancies:
                obj = dict(a)
                obj["icon_web_path"] = f"/ascendancy-images/{Path(a['icon_file']).name}" if a.get("icon_file") else ""
                obj["base_icon_web_path"] = f"/ascendancy-images/{Path(a['base_icon_file']).name}" if a.get("base_icon_file") else ""
                obj["art_web_path"] = f"/ascendancy-images/{Path(a['art_file']).name}" if a.get("art_file") else ""
                items.append(obj)
            self._send_json({"total": len(items), "items": items})
        elif self.path.startswith("/ascendancy-images/"):
            fname = Path(urllib.parse.unquote(self.path[len("/ascendancy-images/"):])).name
            img_path = ASC_IMG_DIR / fname
            if not img_path.exists() or not img_path.is_file():
                self.send_error(404)
                return
            data = img_path.read_bytes()
            ctype, _ = mimetypes.guess_type(str(img_path))
            self.send_response(200)
            self.send_header("Content-Type", ctype or "image/webp")
            self.send_header("Cache-Control", "public, max-age=86400")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
        elif path_only == "/api/passive_graph":
            self._send_json(get_passive_payload(lang))
        elif self.path == "/api/passive_atlas":
            # 图标/边框图集索引（Art 路径 → webp 裁切矩形），节流后与图一起进浏览器缓存
            self._send_json(PASSIVE_ATLAS)
        elif self.path.startswith("/passive-assets/"):
            fname = Path(urllib.parse.unquote(self.path[len("/passive-assets/"):])).name
            asset_path = PASSIVE_ASSET_DIR / fname
            if not asset_path.exists() or not asset_path.is_file():
                self.send_error(404)
                return
            data = asset_path.read_bytes()
            ctype, _ = mimetypes.guess_type(str(asset_path))
            self.send_response(200)
            self.send_header("Content-Type", ctype or "image/webp")
            self.send_header("Cache-Control", "public, max-age=604800")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
        elif path_only.startswith("/api/unique/"):
            slug = urllib.parse.unquote(path_only[len("/api/unique/"):]).strip("/")
            item = db.get_unique_by_slug(slug)
            if not item:
                self._send_json({"error": f"未找到暗金: {slug}"}, 404)
            else:
                self._send_json(item)
        elif path_only.startswith("/api/skill/"):
            slug = urllib.parse.unquote(path_only[len("/api/skill/"):]).strip("/")
            item = db.get_skill_detail(slug)
            if not item:
                self._send_json({"error": f"未找到技能: {slug}"}, 404)
            else:
                self._send_json(item)
        elif self.path.startswith("/unique-images/"):
            fname = Path(urllib.parse.unquote(self.path[len("/unique-images/"):])).name
            img_path = UNIQUE_IMG_DIR / fname
            if not img_path.exists() or not img_path.is_file():
                self.send_error(404)
                return
            data = img_path.read_bytes()
            ctype, _ = mimetypes.guess_type(str(img_path))
            self.send_response(200)
            self.send_header("Content-Type", ctype or "image/webp")
            self.send_header("Cache-Control", "public, max-age=86400")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
        elif self.path.startswith("/assets/"):
            fname = Path(urllib.parse.unquote(self.path[len("/assets/"):])).name
            img_path = ROOT / "assets" / fname
            if not img_path.exists() or not img_path.is_file():
                self.send_error(404)
                return
            data = img_path.read_bytes()
            ctype, _ = mimetypes.guess_type(str(img_path))
            self.send_response(200)
            self.send_header("Content-Type", ctype or "application/octet-stream")
            self.send_header("Cache-Control", "public, max-age=86400")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
        elif self.path.startswith("/base-images/"):
            fname = Path(urllib.parse.unquote(self.path[len("/base-images/"):])).name
            img_path = BASE_IMG_DIR / fname
            if not img_path.exists() or not img_path.is_file():
                self.send_error(404)
                return
            data = img_path.read_bytes()
            ctype, _ = mimetypes.guess_type(str(img_path))
            self.send_response(200)
            self.send_header("Content-Type", ctype or "image/webp")
            self.send_header("Cache-Control", "public, max-age=86400")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
        elif self.path.startswith("/skill-icons/"):
            fname = Path(urllib.parse.unquote(self.path[len("/skill-icons/"):])).name
            img_path = SKILL_ICON_DIR / fname
            if not img_path.exists() or not img_path.is_file():
                self.send_error(404)
                return
            data = img_path.read_bytes()
            ctype, _ = mimetypes.guess_type(str(img_path))
            self.send_response(200)
            self.send_header("Content-Type", ctype or "image/webp")
            self.send_header("Cache-Control", "public, max-age=86400")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
        elif self.path == "/api/settings":
            try:
                if body.get("reset"):
                    saved = save_runtime_settings(DEFAULT_RUNTIME_SETTINGS)
                else:
                    saved = save_runtime_settings(body.get("settings") or body)
                self._send_json({"ok": True, "settings": saved})
            except Exception as e:
                self._send_json({"error": str(e)}, 500)

        elif path_only == "/api/custom_logic":
            logic_path = CUSTOM_LOGIC_EN_PATH if lang == "en" else CUSTOM_LOGIC_PATH
            content = logic_path.read_text(encoding="utf-8") if logic_path.exists() else ""
            self._send_json({
                "content": content,
                "path": str(logic_path),
                "lang": lang,
            })
        elif self.path == "/api/oauth/chatgpt/status":
            from chatgpt_oauth import get_oauth_status
            self._send_json(get_oauth_status())
        else:
            self.send_error(404)

    def do_POST(self):
        try:
            body = self._read_json()
        except Exception as e:
            self._send_json({"error": f"请求体解析失败: {e}"}, 400)
            return

        path_only, _, query_str = self.path.partition("?")
        query = urllib.parse.parse_qs(query_str)
        req_lang = (body.get("lang") or (query.get("lang", [""])[0] or "")).strip() or None
        db = get_db(req_lang)
        lang = db.lang

        if path_only == "/api/bd":
            if self.headers.get("X-P2F-Panel") != "1":
                return self._send_json({"error":"请从 BD 方案页打开"},403)
            try:
                if body.get("kind") == "compare":
                    from p2f_compare import compare
                    try:
                        report = compare(DB,body)
                    except ValueError as exc:
                        return self._send_json({"error":str(exc)},400)
                    return self._send_json({"report":report})
                return self._send_json({"sheet": p2f_bd.view(DB, body)})
            except Exception:
                import traceback
                traceback.print_exc()
                return self._send_json({"error":"方案读取失败，请检查导入数据。"},500)
        if path_only == "/api/chat":
            from chatgpt_oauth import SIWC_SENTINEL, is_logged_in

            auth_mode = (body.get("auth_mode") or "").strip()
            api_key = (body.get("api_key") or "").strip() or os.environ.get("API_KEY") or os.environ.get("OPENAI_API_KEY", "")
            base_url = (body.get("base_url") or "").strip() or os.environ.get("BASE_URL", "https://api.deepseek.com/v1")
            model = (body.get("model") or "").strip() or os.environ.get("MODEL", "deepseek-chat")
            request_id = (body.get("request_id") or "").strip()
            mode = (body.get("mode") or "auto").strip()
            fast_model = (body.get("fast_model") or "").strip()
            concise = body.get("concise", True) is not False
            user_messages = body.get("messages") or []
            if auth_mode == "chatgpt_oauth" or api_key == SIWC_SENTINEL:
                if not is_logged_in():
                    err_msg = (
                        "Not signed in to ChatGPT. Open Settings -> Models & API and click Sign in with ChatGPT."
                        if lang == "en"
                        else "尚未登录 ChatGPT，请先在左下角「设置中心 → 模型与 API」点击 Sign in with ChatGPT 登录"
                    )
                    self._send_json({"error": err_msg}, 400)
                    return
                api_key = SIWC_SENTINEL
            elif not api_key:
                err_msg = (
                    "Please enter an API Key in Settings -> Models & API (or configure API_KEY in .env)."
                    if lang == "en"
                    else "请先在左下角「设置中心 → 模型与 API」填入 API Key（或在 .env 中配置 API_KEY）"
                )
                self._send_json({"error": err_msg}, 400)
                return
            t0 = time.time()
            if request_id:
                with PROGRESS_LOCK:
                    REQUEST_PROGRESS[request_id] = [
                        "Connected to model, processing request..."
                        if lang == "en"
                        else "已连接模型，开始处理请求…"
                    ]
            try:
                if mode in ("auto", "multi"):
                    res = run_multi_agent(
                        db,
                        user_messages,
                        base_url,
                        api_key,
                        model,
                        mode=mode,
                        fast_model=fast_model,
                        concise=concise,
                        is_cancelled=lambda: bool(request_id and request_id in CANCELLED_REQUESTS),
                        on_progress=lambda msg: push_progress(request_id, msg),
                    )
                    if res.get("cancelled") and request_id:
                        CANCELLED_REQUESTS.discard(request_id)
                else:
                    push_progress(request_id, "[Single Agent] Querying database..." if lang == "en" else "[单 Agent] 正在查库…")
                    res = run_chat(user_messages, base_url, api_key, model, request_id=request_id, concise=concise, lang=lang)
                p2f_bd.extract(res)
                res["elapsed_sec"] = round(time.time() - t0, 1)
                self._send_json(res)
            except Exception as e:
                import traceback
                traceback.print_exc()
                self._send_json({"error": str(e)}, 500)
            finally:
                if request_id:
                    with PROGRESS_LOCK:
                        REQUEST_PROGRESS.pop(request_id, None)

        elif self.path == "/api/oauth/chatgpt/start":
            from chatgpt_oauth import start_oauth_flow
            try:
                self._send_json(start_oauth_flow())
            except Exception as e:
                self._send_json({"error": f"启动 Sign in with ChatGPT 失败: {e}"}, 500)

        elif self.path == "/api/oauth/chatgpt/logout":
            from chatgpt_oauth import logout
            try:
                logout()
                self._send_json({"ok": True})
            except Exception as e:
                self._send_json({"error": str(e)}, 500)

        elif self.path == "/api/chat_cancel":
            req_id = (body.get("request_id") or "").strip()
            if req_id:
                CANCELLED_REQUESTS.add(req_id)
            self._send_json({"ok": True})

        elif self.path == "/api/models":
            from chatgpt_oauth import SIWC_SENTINEL, list_siwc_models

            auth_mode = (body.get("auth_mode") or "").strip()
            api_key = (body.get("api_key") or "").strip() or os.environ.get("API_KEY") or os.environ.get("OPENAI_API_KEY", "")
            base_url = (body.get("base_url") or "").strip() or os.environ.get("BASE_URL", "https://api.deepseek.com/v1")
            if auth_mode == "chatgpt_oauth" or api_key == SIWC_SENTINEL:
                try:
                    self._send_json({"models": list_siwc_models()})
                except Exception as e:
                    self._send_json({"error": f"拉取模型列表失败: {e}"}, 500)
                return
            if not api_key:
                err_msg = (
                    "Please enter an API Key before fetching models."
                    if lang == "en"
                    else "请先填入 API Key 再拉取模型列表"
                )
                self._send_json({"error": err_msg}, 400)
                return
            try:
                req = urllib.request.Request(
                    base_url.rstrip("/") + "/models",
                    headers=build_api_headers(api_key, {"Accept": "application/json"}),
                    method="GET",
                )
                with urllib.request.urlopen(req, timeout=20) as resp:
                    raw = json.loads(resp.read().decode("utf-8"))
                ids = sorted({m["id"] for m in (raw.get("data") or []) if isinstance(m, dict) and m.get("id")})
                model_context.remember(base_url, api_key, raw.get("data") or [])
                self._send_json({"models": ids})
            except urllib.error.HTTPError as e:
                err_body = e.read().decode("utf-8", errors="replace")
                self._send_json({"error": f"拉取模型列表失败: HTTP {e.code}: {err_body}"}, 500)
            except Exception as e:
                self._send_json({"error": f"拉取模型列表失败: {e}"}, 500)

        elif self.path == "/api/search":
            try:
                kw_str = (body.get("keywords") or "").strip()
                keywords = [k for k in kw_str.split() if k] if kw_str else None
                min_num = body.get("min_number")
                min_num = float(min_num) if min_num not in (None, "") else None
                res = db.search_mods(
                    keywords=keywords,
                    category=(body.get("category") or "").strip() or None,
                    source=(body.get("source") or "").strip() or None,
                    affix_type=(body.get("affix_type") or "").strip() or None,
                    min_ilvl=body.get("min_ilvl"),
                    max_ilvl=body.get("max_ilvl"),
                    min_number=min_num,
                    limit=100,
                )
                self._send_json(res)
            except ValueError as e:
                self._send_json({"error": str(e)}, 400)
            except Exception as e:
                self._send_json({"error": str(e)}, 500)

        elif self.path == "/api/search_uniques":
            try:
                kw_str = (body.get("keywords") or "").strip()
                keywords = [k for k in kw_str.split() if k] if kw_str else None
                res = db.search_uniques(
                    keywords=keywords,
                    item_class=(body.get("item_class") or "").strip() or None,
                    tab=(body.get("tab") or "").strip() or None,
                    custom_tag=(body.get("custom_tag") or "").strip() or None,
                    only_cultivated=bool(body.get("only_cultivated")),
                    limit=60,
                )
                self._send_json(res)
            except Exception as e:
                self._send_json({"error": str(e)}, 500)

        elif self.path == "/api/passive_path":
            try:
                start = (body.get("start") or "").strip()
                targets = body.get("targets") or []
                if not start or not isinstance(targets, list) or not targets:
                    self._send_json({"error": "需要提供起点 start 和至少一个目标 targets"}, 400)
                    return
                self._send_json(db.shortest_passive_path(start, targets))
            except Exception as e:
                self._send_json({"error": str(e)}, 500)

        elif self.path == "/api/search_skills":
            try:
                kw_str = (body.get("keywords") or "").strip()
                keywords = [k for k in kw_str.split() if k] if kw_str else None
                res = db.search_skills(
                    keywords=keywords,
                    category=(body.get("category") or "").strip() or None,
                    gem_color=(body.get("gem_color") or "").strip() or None,
                    tags=body.get("tags") or None,
                    compact=True,
                    limit=0,  # 技能页一次铺完整个库，不再只给前 80 个
                )
                # 标签词表与出现次数保持全库口径，选中标签后筛选条不会跟着塌掉
                res["facets"] = db.skill_facets
                self._send_json(res)
            except Exception as e:
                self._send_json({"error": str(e)}, 500)

        elif self.path == "/api/search_bases":
            try:
                kw_str = (body.get("keywords") or "").strip()
                keywords = [k for k in kw_str.split() if k] if kw_str else None
                res = db.search_bases(
                    keywords=keywords,
                    group=(body.get("group") or "").strip() or None,
                    category=(body.get("category") or "").strip() or None,
                    has_implicit=bool(body.get("has_implicit")),
                    sort_by=(body.get("sort_by") or "req_level").strip(),
                    limit=120,
                )
                for it in res.get("items", []):
                    img_f = it.get("image_file") or ""
                    if img_f and (BASE_IMG_DIR / Path(img_f).name).exists():
                        it["image_web_path"] = f"/base-images/{Path(img_f).name}"
                    else:
                        it["image_web_path"] = it.get("image_url") or ""
                self._send_json(res)
            except Exception as e:
                self._send_json({"error": str(e)}, 500)

        elif self.path == "/api/search_vaal_enchants":
            try:
                kw_str = (body.get("keywords") or "").strip()
                keywords = [k for k in kw_str.split() if k] if kw_str else None
                res = db.search_vaal_enchants(
                    category=(body.get("category") or "").strip() or None,
                    group=(body.get("group") or "").strip() or None,
                    keywords=keywords,
                    limit=120,
                )
                self._send_json(res)
            except Exception as e:
                self._send_json({"error": str(e)}, 500)

        elif self.path == "/api/create_shortcut":
            try:
                res = create_desktop_shortcut()
                self._send_json(res)
            except Exception as e:
                self._send_json({"ok": False, "error": str(e)}, 500)

        elif self.path == "/api/update_apply":
            self._send_json({"ok": False, "error": UPDATE_DISABLED}, 403)

        elif self.path == "/api/unique_tags":
            try:
                slug = (body.get("slug") or "").strip()
                tags = body.get("tags")
                if not slug or not isinstance(tags, list):
                    self._send_json({"error": "需要提供 slug 和 tags 列表"}, 400)
                    return
                saved = db.set_unique_tags(slug, tags)
                self._send_json({
                    "slug": slug,
                    "tags": saved,
                    "all_tags": db.all_custom_unique_tags(),
                })
            except Exception as e:
                self._send_json({"error": str(e)}, 500)

        elif self.path == "/api/settings":
            try:
                if body.get("reset"):
                    saved = save_runtime_settings(DEFAULT_RUNTIME_SETTINGS)
                else:
                    saved = save_runtime_settings(body.get("settings") or body)
                self._send_json({"ok": True, "settings": saved})
            except Exception as e:
                self._send_json({"error": str(e)}, 500)

        elif path_only == "/api/custom_logic":
            try:
                content = body.get("content")
                if not isinstance(content, str):
                    self._send_json({"error": "content must be a string" if lang == "en" else "content 必须是字符串"}, 400)
                    return
                logic_path = CUSTOM_LOGIC_EN_PATH if lang == "en" else CUSTOM_LOGIC_PATH
                logic_path.parent.mkdir(parents=True, exist_ok=True)
                logic_path.write_text(content, encoding="utf-8")
                self._send_json({"ok": True, "length": len(content), "lang": lang})
            except Exception as e:
                self._send_json({"error": str(e)}, 500)
        else:
            self.send_error(404)


def _is_port_in_use(port: int, host: str = "127.0.0.1", timeout: float = 0.2) -> bool:
    """端口上是否已有进程在监听。

    Windows 上 http.server 默认带 SO_REUSEADDR，两个实例可以"绑同一端口"而不报错，
    结果是后启动的静默抢占、先启动的收不到请求。所以绑定前先做一次 TCP 探测，
    让回退行为确定：真有人占着就跳过，不靠 bind 抛不抛异常。
    """
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.settimeout(timeout)
        return probe.connect_ex((host, port)) == 0


def create_http_server(
    preferred_port: int,
    host: str = "127.0.0.1",
    max_attempts: int = 20,
) -> tuple[ThreadingHTTPServer, int]:
    """
    在 preferred_port 上创建 HTTP 服务；端口被占用或处于系统保留区间时自动顺延。

    Windows 上端口被别的进程占用往往报 WinError 10013（PermissionError）而不是
    10048，看起来像权限问题，实际只是端口不可用。这里统一按 OSError 处理并顺延，
    避免用户双击启动脚本后拿到一段 traceback。
    """
    last_error: OSError | None = None
    tried = 0
    for port in range(preferred_port, min(preferred_port + max_attempts, 65536)):
        tried += 1
        # preferred_port=0 交给系统分配，不需要探测
        if port != 0 and _is_port_in_use(port, host):
            print(f"[端口] {port} 已被其他进程监听，尝试下一个…")
            continue
        try:
            server = ThreadingHTTPServer((host, port), Handler)
            # preferred_port=0 时由系统分配端口，必须回传真实端口，否则浏览器会打开错地址
            return server, server.server_address[1]
        except OSError as e:
            last_error = e
            reason = getattr(e, "strerror", "") or str(e)
            print(f"[端口] {port} 不可用（{reason}），尝试下一个…")
    raise RuntimeError(
        f"连续 {tried} 个端口（{preferred_port}–{preferred_port + tried - 1}）都无法绑定：{last_error}"
    )


def main() -> int:
    import sys
    import webbrowser

    preferred_port = int(os.environ.get("PORT", "8765"))
    try:
        server, port = create_http_server(preferred_port)
    except RuntimeError as e:
        print(f"[错误] {e}")
        print("提示：可换一个端口启动，例如 PORT=9000 python web_ui.py")
        return 1

    url = f"http://127.0.0.1:{port}"
    if port != preferred_port:
        print(f"[提示] 端口 {preferred_port} 已被占用，本次改用 {port}（可用 PORT 环境变量指定端口）。")
    print(f"P2F · PoE2 Foundry 已启动：{url}")
    print(f"已加载 {len(DB.mods)} 条词缀、{len(DB.uniques)} 件暗金、{len(DB.skills)} 颗技能宝石。按 Ctrl+C 退出。")

    no_browser = ("--no-browser" in sys.argv) or (os.environ.get("NO_BROWSER", "").strip() in ("1", "true", "True"))
    if not no_browser:
        def _open():
            time.sleep(0.6)
            try:
                webbrowser.open(url)
            except Exception:
                pass
        threading.Thread(target=_open, daemon=True).start()

    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\n已停止服务。")
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
