#!/usr/bin/env python3
"""
P2F 第 5 位专职专家：🛒 采购与预算优化专家 + 帕累托实盘比价 + 多选背包（MCKP）预算最优求解器（零第三方依赖）
- 零额外市集请求成本：对国服市集一次拉回的前 10 件真实挂单逐件做：
  1) 暗金：直接基于国服官方 API 返回的 magnitudes 区间计算精准 Roll 百分位 + 武器 DPS + 自带技能等级；
  2) 稀有装：直接调用 P2V 定量打分引擎 (ItemScoringEngine) 算真实 P2V 品质分 + 买成品 vs 自做成本对比；
- 帕累托前沿剪枝（Pareto Frontier）：自动踢掉「更贵但更差」的溢价坑货与极低价钓鱼单，提炼 地板 / 甜点性价比 / 高Roll 档位；
- 精确多选背包动态规划（MCKP-DP）：严格在用户给定预算（如 200E / 3D）内求全局战力 + 满抗 + 三维穿戴收益最大化的采购组合；
- 自动为超预算高价暗金（如 19D 索伏之血）生成低价稀有过渡替代方案与市集链接；
- 零侵入挂载为 P2F 第 5 专家（`procurement`）并接入路由与防吞链保障。
"""
from __future__ import annotations

import json
import math
import re
import sys
import threading
import time
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

import p2f_shopping_list as sl

P2F_ROOT = Path(__file__).resolve().parent
P2V_ROOT = Path(r"C:\Users\11969\.gemini\antigravity\scratch\poe2-vault")

BUDGET_OPT_TOOL_NAME = "optimize_budget_purchase"

BUDGET_OPT_TOOL_SCHEMA: dict[str, Any] = {
    "type": "function",
    "function": {
        "name": BUDGET_OPT_TOOL_NAME,
        "description": (
            "【预算内最优采购算法（帕累托比价 + 多选背包 MCKP 精确求解）】"
            "在用户指定的总预算（如 '200E' / '3D' / '500E'）内，实盘拉取国服市集各部位前 10 件真实挂单，"
            "逐件计算暗金精准 Roll% 或稀有装 P2V 品质分，用帕累托前沿踢掉溢价坑货，"
            "再用多选背包动态规划求出严格 ≤ 总预算、综合战力与满抗/属性达标收益最大的最优购买组合，"
            "并附买成品 vs 自己做装对比、ROI 购买顺序、超预算暗金过渡方案及全部可点击国服市集直达按钮！"
            "凡用户询问「我有 X 预算怎么买最值」「帮我比价/挑性价比最高的装备」「按我预算配一套购物清单」时必须调用！"
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "budget": {
                    "type": "string",
                    "description": "用户可用总预算，如 '200E'、'3D'、'500E'、'1.5D'（留空默认 '300E'）",
                },
                "build_name": {
                    "type": "string",
                    "description": "目标 BD 名称（如 '万兵之主 欧罗剔骨'）",
                },
                "use_latest_build": {
                    "type": "boolean",
                    "description": "若未手动传 items，是否自动从最近导入的 PoB/poe.ninja 构筑提取待配部位（默认 true）",
                },
                "compare_my_character": {
                    "type": "boolean",
                    "description": "是否对照用户已绑定的国服角色计算净提升、满抗与属性达标（默认 true）",
                },
                "enforce_wearable_now": {
                    "type": "boolean",
                    "description": "是否强制稀有装筛选「需求等级 ≤ 当前角色等级」（默认 true）",
                },
                "extra_attr_reqs": {
                    "type": "object",
                    "description": "可选：目标核心技能宝石额外要求的最低三维，如 {'str': 86, 'dex': 86}",
                    "properties": {
                        "str": {"type": "integer"},
                        "dex": {"type": "integer"},
                        "int": {"type": "integer"},
                    },
                },
                "items": {
                    "type": "array",
                    "description": "可选：自定义待比价的装备清单（不传则自动从最近导入 BD 提取核心部位）",
                    "items": {
                        "type": "object",
                        "properties": {
                            "slot": {"type": "string"},
                            "priority": {"type": "string"},
                            "rarity": {"type": "string", "enum": ["unique", "rare", "gem", "currency"]},
                            "name": {"type": "string"},
                            "base_type": {"type": "string"},
                            "mods": {"type": "array", "items": {"type": "string"}},
                            "note": {"type": "string"},
                        },
                        "required": ["slot", "name"],
                    },
                },
            },
        },
    },
}

_P2V_SCORER: Any = None
_P2V_SCORER_TRIED = False
_ROUTE_TLS = threading.local()


def _get_p2v_scorer() -> Any:
    """懒加载本地 P2V 定量打分引擎（零网络开销），用于对国服市集实盘拉回的稀有装挂单打 P2V 品质分。"""
    global _P2V_SCORER, _P2V_SCORER_TRIED
    if _P2V_SCORER_TRIED:
        return _P2V_SCORER
    _P2V_SCORER_TRIED = True
    try:
        if str(P2V_ROOT) not in sys.path:
            sys.path.insert(0, str(P2V_ROOT))
        import scoring_engine as _se
        _P2V_SCORER = _se.ItemScoringEngine()
    except Exception:
        _P2V_SCORER = None
    return _P2V_SCORER


def _strip_cn_markup(text: str) -> str:
    s = re.sub(r"\[[^|\]]+\|([^\]]+)\]", r"\1", str(text or ""))
    s = re.sub(r"\[([^\]]+)\]", r"\1", s)
    s = re.sub(r"<[^>]+>\{([^}]+)\}", r"\1", s)
    return re.sub(r"\s+", " ", s).strip()


def parse_budget_to_ex(budget_str: str, div_rate: float, chaos_rate: float = 2.0) -> tuple[float, str]:
    """解析 '3D' / '250E' / '1.5神圣' / '300崇高' / '100C' 为崇高石 (E) 数值。"""
    s = str(budget_str or "").strip()
    if not s:
        return 300.0, "300 E"
    m_d = re.search(r"(\d+(?:\.\d+)?)\s*(?:d|div|divine|神圣|神圣石)", s, re.I)
    m_e = re.search(r"(\d+(?:\.\d+)?)\s*(?:e|ex|exalt|exalted|崇高|崇高石)", s, re.I)
    m_c = re.search(r"(\d+(?:\.\d+)?)\s*(?:c|chaos|混沌|混沌石)", s, re.I)
    total = 0.0
    if m_d:
        total += float(m_d.group(1)) * div_rate
    if m_e:
        total += float(m_e.group(1))
    if m_c:
        total += float(m_c.group(1)) * chaos_rate
    if total <= 0:
        m_num = re.search(r"(\d+(?:\.\d+)?)", s)
        if m_num:
            v = float(m_num.group(1))
            total = v * div_rate if v <= 20 else v
        else:
            total = 300.0
    total = max(20.0, round(total, 1))
    disp = f"{total / div_rate:.2f} D ({int(round(total))} E)" if total >= div_rate * 0.9 else f"{int(round(total))} E"
    return total, disp


def _extract_mod_texts_and_rolls(item_obj: dict[str, Any]) -> tuple[list[str], list[float]]:
    """从国服 Trade2 fetch 的 item JSON 提取全部清洗后中文词缀，并直接利用官方 magnitudes 算精确 Roll 百分位！"""
    mod_texts: list[str] = []
    roll_pcts: list[float] = []

    for field in ("implicitMods", "fracturedMods", "desecratedMods", "explicitMods", "craftedMods", "runeMods"):
        arr = item_obj.get(field) or []
        for m in arr:
            if isinstance(m, str):
                t = _strip_cn_markup(m)
                if t:
                    mod_texts.append(t)
                continue
            if not isinstance(m, dict):
                continue
            desc = _strip_cn_markup(m.get("description") or "")
            if not desc:
                continue
            mod_texts.append(desc)
            # 仅对显式/渎灵/工艺词缀计算数值 Roll 百分位
            if field in ("explicitMods", "desecratedMods", "implicitMods"):
                nums = [float(x) for x in re.findall(r"-?\d+(?:\.\d+)?", desc)]
                mags: list[tuple[float, float]] = []
                for md in m.get("mods") or []:
                    for mg in (md.get("magnitudes") or []):
                        try:
                            lo = float(mg.get("min"))
                            hi = float(mg.get("max"))
                            if hi > lo:
                                mags.append((lo, hi))
                        except Exception:
                            pass
                if mags and nums:
                    for val, (lo, hi) in zip(nums, mags):
                        pct = max(0.0, min(1.0, (val - lo) / max(1e-6, hi - lo)))
                        roll_pcts.append(pct)
    return mod_texts, roll_pcts


def _extract_weapon_dps_and_skill_lv(item_obj: dict[str, Any]) -> tuple[float, int]:
    """从 properties 与 grantedSkills 提取武器真实总 DPS 与自带技能等级（如 等级 20 地狱阔步）。"""
    aps = 0.0
    dmg_avg_sum = 0.0
    for p in item_obj.get("properties") or []:
        if not isinstance(p, dict):
            continue
        pn = _strip_cn_markup(p.get("name") or "")
        vals = p.get("values") or []
        v0 = _strip_cn_markup(str(vals[0][0])) if vals and isinstance(vals[0], list) and vals[0] else ""
        if "每秒攻击次数" in pn or "attacks per second" in pn.lower():
            m = re.search(r"\d+(?:\.\d+)?", v0)
            if m:
                aps = float(m.group(0))
        elif any(k in pn for k in ("伤害", "damage")):
            for lo, hi in re.findall(r"(\d+(?:\.\d+)?)\s*[-—~]\s*(\d+(?:\.\d+)?)", v0):
                dmg_avg_sum += (float(lo) + float(hi)) / 2.0
    dps = round(dmg_avg_sum * aps, 1) if (aps > 0 and dmg_avg_sum > 0) else 0.0

    sk_lv = 0
    for gs in item_obj.get("grantedSkills") or []:
        if isinstance(gs, dict):
            for v in gs.get("values") or []:
                s = str(v[0]) if isinstance(v, list) and v else str(v)
                m = re.search(r"(\d+)", s)
                if m:
                    sk_lv = max(sk_lv, int(m.group(1)))
    return dps, sk_lv


def _score_live_listing(
    row: dict[str, Any],
    entry: dict[str, Any],
    div_rate: float,
    rates: dict[str, float],
) -> dict[str, Any] | None:
    """对单条国服实时挂单做完整解析与定量品质打分（0~100）。"""
    listing = row.get("listing") or {}
    item = row.get("item") or {}
    p = listing.get("price") or {}
    amt = float(p.get("amount") or 0)
    cur = str(p.get("currency") or "")
    price_ex = amt * rates.get(cur, 0.0)
    if price_ex <= 0:
        return None

    acc = str((listing.get("account") or {}).get("name") or "")
    ilvl = int(item.get("ilvl") or 0)
    corrupted = bool(item.get("corrupted"))
    sockets_n = len(item.get("sockets") or [])
    rarity_want = str(entry.get("rarity") or "rare").lower()
    mod_texts, roll_pcts = _extract_mod_texts_and_rolls(item)
    dps, sk_lv = _extract_weapon_dps_and_skill_lv(item)
    parsed_st = sl._parse_mods_res_and_attrs(mod_texts)
    res_total = parsed_st["fire"] + parsed_st["cold"] + parsed_st["light"] + parsed_st["chaos"] * 1.5
    attr_total = parsed_st["str"] + parsed_st["dex"] + parsed_st["int"]

    life_val = 0.0
    ms_val = 0.0
    plus_lv = 0
    armour_to_ele = 0.0
    for mt in mod_texts:
        ml = re.search(r"\+?(\d+)\s*(?:最大)?生命|生命上限\s*\+?(\d+)", mt)
        if ml and "%" not in mt:
            life_val += float(ml.group(1) or ml.group(2))
        mm = re.search(r"移动速度提高\s*(\d+)%", mt)
        if mm:
            ms_val = max(ms_val, float(mm.group(1)))
        mp = re.search(r"技能等级\s*\+(\d+)|\+(\d+)\s*.*技能等级", mt)
        if mp:
            plus_lv += int(mp.group(1) or mp.group(2))
        ma = re.search(r"(\d+)%\s*的?护甲.*作用于.*(?:元素|火焰|冰霜|闪电)", mt)
        if ma:
            armour_to_ele = max(armour_to_ele, float(ma.group(1)))

    quality = 50.0
    highlights: list[str] = []

    if rarity_want == "unique":
        avg_roll = (sum(roll_pcts) / len(roll_pcts) * 100.0) if roll_pcts else 50.0
        quality = 35.0 + avg_roll * 0.48
        if sk_lv >= 18:
            quality += (sk_lv - 14) * 2.2
        elif sk_lv > 0:
            quality += max(0.0, (sk_lv - 12) * 1.2)
        if sockets_n >= 2:
            quality += 5.0
        elif sockets_n == 1:
            quality += 2.0
        if not corrupted:
            quality += 3.0  # 未腐化可继续打孔/瓦尔
        if dps > 0:
            highlights.append(f"DPS {int(round(dps))}")
        if roll_pcts:
            highlights.append(f"Roll {int(round(avg_roll))}%")
        if sk_lv > 0:
            highlights.append(f"Lv{sk_lv}技能")
        if sockets_n > 0:
            highlights.append(f"{sockets_n}孔")
        if corrupted:
            highlights.append("已腐化")
    else:
        # 稀有装：优先走 P2V ItemScoringEngine 真实定量打分！
        scorer = _get_p2v_scorer()
        p2v_score = 0.0
        if scorer is not None:
            try:
                fake_item = {
                    "name": _strip_cn_markup(item.get("name") or ""),
                    "base_type": _strip_cn_markup(item.get("baseType") or item.get("typeLine") or ""),
                    "item_class": str(entry.get("slot") or ""),
                    "rarity": "Rare",
                    "ilvl": ilvl or 75,
                    "corrupted": corrupted,
                    "mods": mod_texts,
                }
                sc = scorer.score_item(fake_item)
                p2v_score = float(sc.get("score") or 0.0)
            except Exception:
                p2v_score = 0.0
        # 融合 P2V 分 + 实战生命/抗性/移速/+技能/护甲转元素
        practical_score = (
            30.0
            + min(25.0, life_val * 0.16)
            + min(24.0, res_total * 0.24)
            + min(10.0, attr_total * 0.16)
            + min(12.0, ms_val * 0.35)
            + min(18.0, plus_lv * 7.5)
            + min(12.0, armour_to_ele * 0.28)
            + (3.0 if not corrupted else -2.0)
        )
        quality = round(0.55 * p2v_score + 0.45 * practical_score, 1) if p2v_score > 0 else round(practical_score, 1)
        if p2v_score > 0:
            highlights.append(f"P2V分 {int(round(p2v_score))}")
        if life_val >= 40:
            highlights.append(f"+{int(round(life_val))}命")
        if res_total >= 20:
            highlights.append(f"{int(round(res_total))}%总抗")
        if ms_val >= 15:
            highlights.append(f"{int(round(ms_val))}%移速")
        if plus_lv > 0:
            highlights.append(f"+{plus_lv}技能")
        if armour_to_ele >= 15:
            highlights.append(f"{int(round(armour_to_ele))}%护甲转元素")
        if attr_total >= 15:
            highlights.append(f"+{int(round(attr_total))}三维")

    quality = round(max(10.0, min(99.0, quality)), 1)
    return {
        "price_ex": round(price_ex, 1),
        "price_display": sl._fmt_price(price_ex, div_rate),
        "quality": quality,
        "res": {k: round(parsed_st[k], 1) for k in ("fire", "cold", "light", "chaos")},
        "attrs": {k: round(parsed_st[k], 1) for k in ("str", "dex", "int")},
        "mods": mod_texts,
        "ilvl": ilvl,
        "corrupted": corrupted,
        "sockets": sockets_n,
        "account": acc,
        "summary": " / ".join(highlights[:4]) if highlights else f"iLvl {ilvl}",
    }


def _fetch_and_pareto_prune(
    payload: dict[str, Any],
    entry: dict[str, Any],
    base_url: str,
    league: str,
    cookie: str,
    div_rate: float,
    rates: dict[str, float] | None = None,
) -> dict[str, Any]:
    """拉取国服前 10 条真实挂单，执行防钓鱼过滤 + 帕累托前沿剪枝，提炼 地板 / 甜点性价比 / 高Roll 档位。"""
    direct_url = sl._make_direct_trade_url(base_url, league, payload)
    if not cookie or "在这里填入" in cookie:
        return {"url": direct_url, "total": None, "listings": [], "pareto": [], "price_source": "P2V离线预估"}

    op = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    league_esc = urllib.parse.quote(league)
    headers = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
        "Accept": "application/json",
        "Content-Type": "application/json; charset=utf-8",
        "Referer": f"{base_url}/trade2/search/poe2",
        "Cookie": cookie,
    }
    try:
        req = urllib.request.Request(
            f"{base_url}/api/trade2/search/poe2/{league_esc}",
            data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
            headers=headers,
            method="POST",
        )
        with op.open(req, timeout=14) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
            if raw.lstrip().startswith("<"):
                return {"url": direct_url, "total": None, "listings": [], "pareto": [], "price_source": "P2V预估"}
            sdata = json.loads(raw)
        qid = str(sdata.get("id") or "")
        total = int(sdata.get("total") or 0)
        ids = list(sdata.get("result") or [])[:10]
        if not qid:
            return {"url": direct_url, "total": total, "listings": [], "pareto": [], "price_source": "P2V预估"}
        short_url = f"{base_url}/trade2/search/poe2/{league_esc}/{qid}"
        if not ids:
            return {"url": short_url, "total": total, "listings": [], "pareto": [], "price_source": "实时市集(暂无挂单)"}

        time.sleep(0.95)
        f_req = urllib.request.Request(
            f"{base_url}/api/trade2/fetch/{','.join(ids)}?query={qid}&realm=poe2",
            headers=headers,
            method="GET",
        )
        with op.open(f_req, timeout=14) as fr:
            fdata = json.loads(fr.read().decode("utf-8", errors="replace"))

        rates = rates or {"exalted": 1.0, "divine": div_rate, "chaos": 2.0, "vaal": 1.5, "annul": 15.0}
        scored: list[dict[str, Any]] = []
        for row in fdata.get("result") or []:
            one = _score_live_listing(row, entry, div_rate, rates)
            if one:
                scored.append(one)
        if not scored:
            return {"url": short_url, "total": total, "listings": [], "pareto": [], "price_source": f"实时市集({total}条)"}

        # 1. 过滤极低价钓鱼单（当挂单总数 >= 15 且明显低于 P25 的 45% 时剔除）
        scored.sort(key=lambda x: (x["price_ex"], -x["quality"]))
        p25_price = scored[min(len(scored) - 1, int(len(scored) * 0.25))]["price_ex"]
        valid = [x for x in scored if not (total >= 15 and x["price_ex"] < p25_price * 0.45)]
        if not valid:
            valid = scored

        # 2. 帕累托前沿剪枝：按价格升序，仅保留「更贵时品质分严格更高」的非支配解！
        frontier: list[dict[str, Any]] = []
        best_q = -1.0
        for item in valid:
            if item["quality"] > best_q + 0.5:
                frontier.append(item)
                best_q = item["quality"]

        # 3. 从帕累托前沿提炼最多 3 档代表候选（地板 / 甜点性价比 / 高Roll精选）
        picks: list[dict[str, Any]] = []
        if frontier:
            floor_it = dict(frontier[0], tier_tag="💰 地板价", trade_url=short_url)
            picks.append(floor_it)

            # 甜点性价比：综合 (品质分 + 20) / sqrt(价格 + 15) 最大（兼顾加少量预算换大幅品质跃迁）
            sweet_it = max(frontier, key=lambda x: (x["quality"] + 15.0) / math.sqrt(x["price_ex"] + 18.0))
            if sweet_it is not frontier[0]:
                picks.append(dict(sweet_it, tier_tag="🏆 甜点性价比", trade_url=short_url))
            else:
                picks[0]["tier_tag"] = "🏆 地板即高性价比"

            top_it = frontier[-1]
            if top_it is not frontier[0] and top_it is not sweet_it and top_it["quality"] >= sweet_it["quality"] + 5.0:
                picks.append(dict(top_it, tier_tag="💎 高Roll精选", trade_url=short_url))

        return {
            "url": short_url,
            "total": total,
            "listings": valid,
            "pareto": picks,
            "p25_ex": p25_price,
            "price_source": f"实时市集({total}条)",
        }
    except Exception:
        return {"url": direct_url, "total": None, "listings": [], "pareto": [], "price_source": "P2V预估"}


def _score_worn_item(worn: dict[str, Any] | None, slot_label: str) -> dict[str, Any]:
    """评估用户当前身上已穿装备的品质分与抗性/三维，用于算「换装后的真实净提升 ΔQ」。"""
    if not worn:
        return {
            "tier_tag": "🛡️ 保留空位",
            "name": "无/保留现穿",
            "price_ex": 0.0,
            "price_display": "0 E",
            "quality": 5.0,
            "res": {"fire": 0.0, "cold": 0.0, "light": 0.0, "chaos": 0.0},
            "attrs": {"str": 0.0, "dex": 0.0, "int": 0.0},
            "summary": "当前无装备",
            "is_keep": True,
        }
    mods = list(worn.get("mods") or [])
    st = sl._parse_mods_res_and_attrs(mods)
    res_sum = st["fire"] + st["cold"] + st["light"] + st["chaos"] * 1.5
    life_val = 0.0
    for m in mods:
        ml = re.search(r"\+?(\d+)\s*(?:最大)?生命|生命上限\s*\+?(\d+)", str(m))
        if ml and "%" not in str(m):
            life_val += float(ml.group(1) or ml.group(2))
    q = min(65.0, 22.0 + min(18.0, life_val * 0.14) + min(18.0, res_sum * 0.2) + (8.0 if str(worn.get("rarity", "")).lower() == "unique" else 0.0))
    return {
        "tier_tag": "🛡️ 保留现穿",
        "name": str(worn.get("name") or "现穿装备"),
        "price_ex": 0.0,
        "price_display": "0 E",
        "quality": round(q, 1),
        "res": {k: round(st[k], 1) for k in ("fire", "cold", "light", "chaos")},
        "attrs": {k: round(st[k], 1) for k in ("str", "dex", "int")},
        "summary": f"保留 [{str(worn.get('name') or '')[:14]}]",
        "is_keep": True,
    }


def _estimate_p2v_craft_cost_ex(entry: dict[str, Any], div_rate: float) -> float | None:
    """估算稀有装用 P2V 自己做装的期望通货成本 (E)，用于「买成品 vs 自己做装」比价。"""
    if str(entry.get("rarity") or "rare").lower() != "rare":
        return None
    mods = list(entry.get("mods") or [])
    joined = " ".join(mods)
    if "+2" in joined and "技能" in joined:
        return round(min(div_rate * 1.2, 110.0), 1)
    if "护甲" in joined and "元素" in joined:
        return round(min(div_rate * 0.9, 85.0), 1)
    if len(mods) >= 3:
        return 45.0
    return 25.0


def _make_transitional_rare_option(
    entry: dict[str, Any],
    res_gaps: dict[str, float],
    db: Any,
    smap: dict[str, str],
    items_idx: dict[str, dict[str, Any]],
    base_url: str,
    league: str,
    use_lvl_cap: int,
    div_rate: float,
) -> dict[str, Any] | None:
    """当某件 P0/P1 高价暗金（如 19D 索伏之血）超出预算时，自动生成一条高性价比稀有过渡替代件与直达市集链接！"""
    slot = str(entry.get("slot") or "")
    _, sg, _ = sl._resolve_slot_info(slot)
    if sg not in ("amulet", "ring", "belt", "armour", "boots"):
        return None
    top_res = sorted((("火焰抗性", res_gaps["fire"]), ("冰霜抗性", res_gaps["cold"]), ("闪电抗性", res_gaps["light"])), key=lambda x: x[1], reverse=True)
    mods = ["+70 生命上限"]
    if top_res[0][1] > 5:
        mods.append(f"{top_res[0][0]} +30%")
    if top_res[1][1] > 5:
        mods.append(f"{top_res[1][0]} +25%")
    if sg == "boots":
        mods.insert(0, "移动速度提高 25%")
    trans_entry = {
        "slot": slot,
        "priority": entry.get("priority", "P1高优先"),
        "rarity": "rare",
        "name": f"过渡高血双抗{slot}",
        "base_type": "",
        "mods": mods,
    }
    payload, _, labels = sl._build_trade2_query(trans_entry, "starter", db, smap, items_idx, max_req_level=use_lvl_cap)
    url = sl._make_direct_trade_url(base_url, league, payload)
    st = sl._parse_mods_res_and_attrs(mods)
    est_p = 25.0 if sg != "boots" else 35.0
    return {
        "tier_tag": "🔄 预算过渡替代",
        "name": f"过渡稀有{slot}（替代高价 {entry.get('name')}）",
        "price_ex": est_p,
        "price_display": sl._fmt_price(est_p, div_rate),
        "quality": 54.0,
        "res": {k: round(st[k], 1) for k in ("fire", "cold", "light", "chaos")},
        "attrs": {k: round(st[k], 1) for k in ("str", "dex", "int")},
        "mods": mods,
        "summary": "；".join(labels[:3]),
        "trade_url": url,
        "is_keep": False,
        "is_transitional": True,
    }


def _solve_mckp_dp(
    slot_bundles: list[dict[str, Any]],
    budget_ex: float,
    cur_res: dict[str, float],
    cur_attr: dict[str, float],
    target_chaos: float,
) -> tuple[list[int], float, float]:
    """
    精确多选背包动态规划（Multi-Choice Knapsack DP）：
    - 每个装备槽 i 恰好选择 1 个候选方案 j（保留现穿 0E / 过渡替代 / 地板价 / 甜点性价比 / 高Roll精选）
    - 严格满足 sum(price) <= budget_ex，最大化全局「战力净提升 + 满抗补缺口收益」
    - 返回 (每个槽选中索引 chosen_idx, 实际总花销 spent_ex, 总收益 total_utility)
    """
    n_slots = len(slot_bundles)
    if n_slots == 0:
        return [], 0.0, 0.0

    # 预算离散化为最多 250 个桶，保证 DP < 3ms 精确求解
    B = min(250, max(40, int(round(budget_ex))))
    step = budget_ex / float(B)

    def _to_bucket(price: float) -> int:
        if price <= 0:
            return 0
        return int(math.ceil(price / step))

    # 预计算当前抗性缺口权重，引导背包优先买能补冰/火/混抗短板的挂单！
    res_gap_w = {
        "fire": 0.45 if cur_res.get("fire", 0) < 75 else 0.04,
        "cold": 0.45 if cur_res.get("cold", 0) < 75 else 0.04,
        "light": 0.45 if cur_res.get("light", 0) < 75 else 0.04,
        "chaos": 0.50 if cur_res.get("chaos", 0) < target_chaos else 0.08,
    }

    def _cand_utility(bundle: dict[str, Any], cand: dict[str, Any]) -> float:
        keep_opt = bundle["options"][0]
        if cand.get("is_keep"):
            return 0.0
        prio_s = str(bundle.get("priority") or "")
        pw = 2.2 if "P0" in prio_s else (1.35 if "P1" in prio_s else 0.85)
        is_uniq = (str(bundle.get("rarity") or "").lower() == "unique") and not cand.get("is_transitional")
        # 核心 P0 暗金（如欧罗）拥有体系质变加成
        core_bonus = (28.0 if "P0" in prio_s else 12.0) if is_uniq else 0.0
        dq = max(2.0, float(cand["quality"]) - float(keep_opt["quality"]))
        d_res_score = sum(
            max(-15.0, float(cand["res"][rk]) - float(keep_opt["res"][rk])) * res_gap_w[rk]
            for rk in ("fire", "cold", "light", "chaos")
        )
        # 保留现穿但已达标时不惩罚，过渡替代给适度折扣避免盖过买得起的核心暗金
        trans_factor = 0.72 if cand.get("is_transitional") else 1.0
        return round((pw * dq + core_bonus + d_res_score) * trans_factor, 3)

    NEG = -1e15
    dp = [[NEG] * (B + 1) for _ in range(n_slots + 1)]
    choice = [[0] * (B + 1) for _ in range(n_slots + 1)]
    dp[0][0] = 0.0

    for i in range(n_slots):
        bundle = slot_bundles[i]
        opts = bundle["options"]
        for b in range(B + 1):
            if dp[i][b] <= NEG / 2:
                continue
            for j, cand in enumerate(opts):
                p = float(cand["price_ex"])
                wb = _to_bucket(p)
                nb = b + wb
                if nb > B:
                    continue
                val = dp[i][b] + _cand_utility(bundle, cand)
                if val > dp[i + 1][nb] + 1e-9:
                    dp[i + 1][nb] = val
                    choice[i + 1][nb] = j

    # 选最高收益状态（收益相近时优先花钱更少）
    best_b = 0
    best_u = NEG
    for b in range(B + 1):
        if dp[n_slots][b] > best_u + 1e-6:
            best_u = dp[n_slots][b]
            best_b = b

    # 回溯选出每个槽位的最优候选，并做严格真实浮点数 budget_ex 二次核验
    chosen_idxs = [0] * n_slots
    cur_b = best_b
    for i in range(n_slots, 0, -1):
        j = choice[i][cur_b]
        chosen_idxs[i - 1] = j
        cur_b -= _to_bucket(float(slot_bundles[i - 1]["options"][j]["price_ex"]))

    # 若因离散化向上取整导致极少数边界浮点超预算，自动把边际 ROI 最低的一件退回上一档
    def _total_spent(idxs: list[int]) -> float:
        return sum(float(slot_bundles[k]["options"][idxs[k]]["price_ex"]) for k in range(n_slots))

    while _total_spent(chosen_idxs) > budget_ex + 1e-6:
        worst_k = -1
        worst_roi = 1e18
        for k in range(n_slots):
            j = chosen_idxs[k]
            if j == 0:
                continue
            c = slot_bundles[k]["options"][j]
            roi = _cand_utility(slot_bundles[k], c) / max(1.0, float(c["price_ex"]))
            if roi < worst_roi:
                worst_roi = roi
                worst_k = k
        if worst_k < 0:
            break
        chosen_idxs[worst_k] = 0

    return chosen_idxs, round(_total_spent(chosen_idxs), 1), round(max(0.0, best_u), 1)


def run_optimize_budget_purchase(
    db: Any,
    budget: str = "300E",
    build_name: str = "",
    items: list[dict[str, Any]] | None = None,
    use_latest_build: bool = True,
    compare_my_character: bool = True,
    enforce_wearable_now: bool = True,
    extra_attr_reqs: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """执行帕累托实盘比价 + MCKP 多选背包预算优化 + 满抗/升华修正属性联合校验，产出可直接采购清单。"""
    vcfg = sl._load_vault_config()
    poe_cn = vcfg.get("poe_cn") or {}
    base_url = str(poe_cn.get("base_url") or "https://poe.game.qq.com").rstrip("/")
    league = str(poe_cn.get("league") or "瓦尔克拉斯征服者")
    cookie = str(poe_cn.get("cookie") or "").strip()
    eco = sl._load_intel_economy(auto_refresh=True, max_age_sec=1800)
    div_rate = float(eco.get("divine_to_exalted") or 120.0)
    currency_rates = sl._build_currency_rates(eco)
    rate_badge = sl._format_rate_badge(eco)
    budget_ex, budget_disp = parse_budget_to_ex(budget, div_rate, chaos_rate=float(currency_rates.get("chaos") or 2.0))

    target_items: list[dict[str, Any]] = []
    if items and isinstance(items, list):
        target_items = [x for x in items if isinstance(x, dict) and x.get("name")]
    elif use_latest_build:
        auto_name, auto_items = sl._extract_items_from_latest_build()
        if not build_name and auto_name:
            build_name = auto_name
        target_items = auto_items

    if not target_items:
        return {"ok": False, "error": "未找到目标装备清单，请传入 items 列表或先通过扩展导入一套构筑。"}

    smap = sl._load_cn_stats_map()
    items_idx = sl._load_cn_items_index()
    req_idx = sl._load_requirements_index()
    my_char = sl._load_my_character_full(db=db, max_age_sec=120) if compare_my_character else {}
    my_slots = my_char.get("slots") or {}
    char_lvl = int(my_char.get("level") or 0)
    cur_res = dict(my_char.get("res") or {"fire": 0.0, "cold": 0.0, "light": 0.0, "chaos": 0.0})
    cur_attr = dict(my_char.get("attrs") or {"str": 0.0, "dex": 0.0, "int": 0.0})
    use_lvl_cap = char_lvl if (char_lvl > 0 and enforce_wearable_now) else 0
    budget_tier = "starter" if budget_ex < div_rate * 1.5 else ("mid" if budget_ex < div_rate * 12 else "endgame")
    target_chaos = {"starter": 15.0, "mid": 35.0, "endgame": 60.0}.get(budget_tier, 35.0)
    req_mods = sl._extract_attr_req_modifiers(my_char, include_target_pob=bool(use_latest_build))

    # 限最多查 10 个核心部位，避免过多请求触发国服市集限速
    work_items = target_items[:10]
    res_gaps_now = {
        "fire": max(0.0, 75.0 - cur_res["fire"]),
        "cold": max(0.0, 75.0 - cur_res["cold"]),
        "light": max(0.0, 75.0 - cur_res["light"]),
        "chaos": max(0.0, target_chaos - cur_res["chaos"]),
    }

    slot_bundles: list[dict[str, Any]] = []
    slot_key_to_bundle: dict[str, dict[str, Any]] = {}
    live_queried = 0
    pareto_notes: list[str] = []
    craft_vs_buy_notes: list[str] = []
    unlisted_notes: list[str] = []
    rem_res_gaps = dict(res_gaps_now)

    for entry in work_items:
        slot = str(entry.get("slot") or "")
        _, _, wg_slot = sl._resolve_slot_info(slot)
        # 区分左戒/右戒，但合并同部位重复条目（防止 MCKP 同时买两条腰带！）
        slot_key = "左戒" if "左" in slot and "戒" in slot else ("右戒" if "右" in slot and "戒" in slot else (wg_slot or slot))
        worn = my_slots.get(wg_slot)
        keep_opt = _score_worn_item(worn, slot)

        payload, resolved_name, matched_labels = sl._build_trade2_query(
            entry, budget_tier, db, smap, items_idx, max_req_level=use_lvl_cap
        )
        # 检查是否身上已经穿了同名暗金
        already_owned = bool(
            worn and str(entry.get("rarity") or "").lower() == "unique"
            and resolved_name and resolved_name in str(worn.get("name") or "")
        )

        new_opts: list[dict[str, Any]] = []
        live_info: dict[str, Any] = {"url": sl._make_direct_trade_url(base_url, league, payload), "pareto": [], "total": None, "price_source": "已拥有" if already_owned else "P2V预估"}

        if not already_owned:
            live_info = _fetch_and_pareto_prune(payload, entry, base_url, league, cookie, div_rate, rates=currency_rates)
            if live_info.get("pareto"):
                live_queried += 1
                for po in live_info["pareto"]:
                    po["name"] = resolved_name
                    po["price_source"] = live_info.get("price_source") or "实时市集"
                    new_opts.append(po)
                if len(live_info["pareto"]) >= 2:
                    p0, p1 = live_info["pareto"][0], live_info["pareto"][1]
                    pareto_notes.append(
                        f"**{resolved_name}**（在线 {live_info['total']} 条）：地板 `{p0['price_display']}` ({p0['summary']}) vs 甜点 `{p1['price_display']}` ({p1['summary']})"
                    )
            elif str(entry.get("rarity") or "").lower() == "unique" and live_info.get("total") == 0:
                # 国服市集实时查询明确 0 挂单（如 1.0 未收录译名 Molten Tenet）：绝不编造 45E 假价，改为提示 + 生成过渡稀有替代！
                unlisted_notes.append(
                    f"⚠️ **【{slot} · {resolved_name}】国服市集按此名称暂无挂单**（可能是 1.0 新增暗金尚未对齐中文译名），已跳过虚拟估价，建议在国服市集核对中文名后再查。"
                )
                trans = _make_transitional_rare_option(entry, rem_res_gaps, db, smap, items_idx, base_url, league, use_lvl_cap, div_rate)
                if trans:
                    trans["price_source"] = "过渡替代(原暗金无挂单)"
                    new_opts.append(trans)
            else:
                # 离线兜底候选
                off_ex = sl._offline_estimate_ex(entry, budget_tier, div_rate)
                st_off = sl._parse_mods_res_and_attrs(list(entry.get("mods") or []))
                new_opts.append({
                    "tier_tag": "📊 预估档",
                    "name": resolved_name,
                    "price_ex": off_ex,
                    "price_display": sl._fmt_price(off_ex, div_rate),
                    "quality": 70.0 if str(entry.get("rarity") or "").lower() == "unique" else 62.0,
                    "res": {k: round(st_off[k], 1) for k in ("fire", "cold", "light", "chaos")},
                    "attrs": {k: round(st_off[k], 1) for k in ("str", "dex", "int")},
                    "mods": list(entry.get("mods") or []),
                    "summary": "；".join(matched_labels[:3]) or "离线估价",
                    "trade_url": live_info["url"],
                    "price_source": live_info.get("price_source") or "P2V预估",
                    "is_keep": False,
                })

            # 若最便宜的非现穿候选仍超过预算 65%（典型如 19D 索伏之血 vs 285E 预算），自动加入低价稀有过渡替代选项！
            min_buy_p = min((float(o["price_ex"]) for o in new_opts), default=0.0)
            if str(entry.get("rarity") or "").lower() == "unique" and min_buy_p > budget_ex * 0.65 and not any(o.get("is_transitional") for o in new_opts):
                trans = _make_transitional_rare_option(entry, rem_res_gaps, db, smap, items_idx, base_url, league, use_lvl_cap, div_rate)
                if trans:
                    trans["price_source"] = "过渡替代"
                    new_opts.append(trans)
                    # 动态扣减已规划的过渡补抗，避免把每件过渡装都塞满同一条抗性
                    for rk in ("fire", "cold", "light", "chaos"):
                        rem_res_gaps[rk] = max(0.0, rem_res_gaps[rk] - float((trans.get("res") or {}).get(rk) or 0) * 0.7)

            # 买成品 vs P2V 自己做装对比（针对稀有装）
            craft_ex = _estimate_p2v_craft_cost_ex(entry, div_rate)
            if craft_ex and min_buy_p > craft_ex * 1.45:
                craft_vs_buy_notes.append(
                    f"⚒️ **【{slot} · {resolved_name}】自做更省**：市集最低 `{sl._fmt_price(min_buy_p, div_rate)}` vs P2V 估算做装约 `{sl._fmt_price(craft_ex, div_rate)}`（建议买高物等底材按 F7 用 P2V 做装台自做！）"
                )

            if cookie:
                time.sleep(0.3)

        if slot_key in slot_key_to_bundle:
            # 同一部位合并为同一个互斥槽位组，MCKP 数学保证绝不重复购买同一部位！
            existing = slot_key_to_bundle[slot_key]
            existing["options"].extend(new_opts)
            if "P0" in str(entry.get("priority") or "") and "P0" not in existing["priority"]:
                existing["priority"] = str(entry.get("priority") or existing["priority"])
        else:
            bundle_obj = {
                "entry": entry,
                "slot": slot,
                "slot_key": slot_key,
                "priority": str(entry.get("priority") or "P1高优先"),
                "rarity": str(entry.get("rarity") or "rare"),
                "resolved_name": resolved_name,
                "matched_labels": matched_labels,
                "already_owned": already_owned,
                "live_info": live_info,
                "options": [keep_opt] + new_opts,
            }
            slot_bundles.append(bundle_obj)
            slot_key_to_bundle[slot_key] = bundle_obj

    # 执行精确 MCKP 动态规划求解！
    chosen_idxs, spent_ex, total_u = _solve_mckp_dp(slot_bundles, budget_ex, cur_res, cur_attr, target_chaos)

    # 组装选中的实际采购条目，送入 v2 穿戴约束联合校验器做最终四抗/三维/符文/天赋小点核算！
    chosen_entries_for_check: list[dict[str, Any]] = []
    plan_rows: list[dict[str, Any]] = []
    next_upgrades: list[tuple[float, str]] = []

    for idx_i, bundle in enumerate(slot_bundles):
        j = chosen_idxs[idx_i]
        picked = bundle["options"][j]
        keep_opt = bundle["options"][0]
        entry = bundle["entry"]
        dq = round(max(0.0, float(picked["quality"]) - float(keep_opt["quality"])), 1)
        roi = round(dq / max(5.0, float(picked["price_ex"])) * 100.0, 1) if not picked.get("is_keep") else 0.0

        # 构造穿戴门槛检验条目（只校验实际要买的新件）
        if not picked.get("is_keep"):
            e_chk = dict(entry)
            if picked.get("is_transitional"):
                e_chk["rarity"] = "rare"
                e_chk["name"] = picked["name"]
                e_chk["mods"] = list(picked.get("mods") or [])
            else:
                e_chk["mods"] = list(picked.get("mods") or entry.get("mods") or [])
            chosen_entries_for_check.append(e_chk)

        # 查找“下一步攒钱最值得升级”的更高档候选
        for cand in bundle["options"][1:]:
            extra_p = float(cand["price_ex"]) - float(picked["price_ex"])
            extra_q = float(cand["quality"]) - float(picked["quality"])
            if extra_p > 5.0 and (extra_q >= 8.0 or (str(bundle["rarity"]).lower() == "unique" and picked.get("is_keep") or picked.get("is_transitional"))):
                m_roi = (extra_q + (20.0 if "P0" in bundle["priority"] else 5.0)) / math.sqrt(extra_p)
                next_upgrades.append((
                    m_roi,
                    f"**{bundle['slot']} · {cand['name']}**（需约 `{cand['price_display']}`，较当前方案多花 `{sl._fmt_price(extra_p, div_rate)}` · {cand['summary']}）",
                ))

        plan_rows.append({
            "slot": bundle["slot"],
            "priority": bundle["priority"],
            "picked": picked,
            "dq": dq,
            "roi": roi,
            "price_source": picked.get("price_source") or bundle["live_info"].get("price_source", ""),
            "trade_url": picked.get("trade_url") or bundle["live_info"].get("url") or "",
            "already_owned": bundle["already_owned"],
        })

    # 若用户排除了主手武器（如“除了主手暗金剑外预算2D”），自动把目标构筑主手武器的修正后三维需求并入校验，防止买完防具后三维掉到拿不起主手！
    eff_extra_reqs = dict(extra_attr_reqs or {})
    has_weapon_in_check = any("武器" in str(e.get("slot") or "") or "主手" in str(e.get("slot") or "") for e in chosen_entries_for_check)
    if not has_weapon_in_check and use_latest_build:
        try:
            _, latest_items = sl._extract_items_from_latest_build()
            for li in latest_items:
                sl_low = str(li.get("slot") or "").lower()
                if any(k in sl_low for k in ("weapon 1", "weapon1", "武器", "主手")) and "swap" not in sl_low:
                    rq_w_raw = sl._lookup_item_reqs(li, str(li.get("name") or ""), req_idx)
                    rq_w = sl._apply_item_req_modifiers(li, str(li.get("name") or ""), rq_w_raw, req_mods)
                    for ak, rk in (("str", "req_str"), ("dex", "req_dex"), ("int", "req_int")):
                        rv = int(rq_w.get(rk) or 0)
                        if rv > int(eff_extra_reqs.get(ak) or 0):
                            eff_extra_reqs[ak] = rv
                    break
        except Exception:
            pass

    # 用 v2 约束求解器核算“按这套预算组合买完后”的真实四抗、三维（含瓦尔/多重大师/巨人之血修正）、符文与 +5 小点方案
    _, constraints = sl._solve_build_constraints(
        chosen_entries_for_check, my_char, req_idx, budget_tier, extra_attr_reqs=eff_extra_reqs or None, req_mods=req_mods
    )

    # 按 ROI 从高到低排购买顺序（保留现穿的排最后）
    buy_rows = [r for r in plan_rows if not r["picked"].get("is_keep")]
    keep_rows = [r for r in plan_rows if r["picked"].get("is_keep")]
    buy_rows.sort(key=lambda r: (0 if "P0" in r["priority"] else 1, -r["roi"]))

    rem_ex = round(max(0.0, budget_ex - spent_ex), 1)
    md_lines = [
        f"### 🏆 {build_name or '目标构筑'} · 预算内最优采购方案（帕累托比价 + 多选背包 MCKP）",
        f"- **设定总预算**：**{budget_disp}** ｜ **最优组合实花**：**{sl._fmt_price(spent_ex, div_rate)}** ｜ **结余**：`{sl._fmt_price(rem_ex, div_rate)}`",
        f"- **国服实时汇率**：{rate_badge}",
        f"- **赛季与数据来源**：`{league}` ｜ 实盘逐件比价 `{live_queried}/{len(slot_bundles)}` 个部位（已过滤低价钓鱼单与溢价坑货）",
        "",
        "| 购买顺序 | 部位 | 最优入选方案与实盘词缀/Roll | 入选档位 | 净提升 / ROI | 实盘价格 | 国服市集直达 |",
        "|---|---|---|---|---|---|---|",
    ]
    for order_no, r in enumerate(buy_rows, 1):
        pk = r["picked"]
        md_lines.append(
            f"| #{order_no} ({r['priority'][:2]}) | {r['slot']} | **{pk['name']}** · {pk['summary']} | {pk['tier_tag']} | +{r['dq']:g}分 (ROI {r['roi']:g}) | **{pk['price_display']}** ({r['price_source']}) | [🛒 前往采购]({r['trade_url']}) |"
        )
    for r in keep_rows:
        pk = r["picked"]
        status = "✅ 已拥有" if r["already_owned"] else "🛡️ 暂留现穿(省预算)"
        md_lines.append(
            f"| 暂缓 | {r['slot']} | {pk['summary']} | {status} | 0 | 0 E | [🛒 查看市集]({r['trade_url']}) |"
        )

    if pareto_notes:
        md_lines.append("")
        md_lines.append("### 📊 关键部位实盘帕累托比价明细（地板价 vs 甜点性价比）")
        for pn in pareto_notes[:6]:
            md_lines.append(f"- {pn}")

    if craft_vs_buy_notes:
        md_lines.append("")
        md_lines.append("### ⚒️ 买成品 vs P2V 自己做装比价提醒")
        for cn in craft_vs_buy_notes:
            md_lines.append(f"- {cn}")

    if unlisted_notes:
        md_lines.append("")
        md_lines.append("### ⚠️ 国服市集暂未收录/无挂单条目提醒")
        for un in unlisted_notes:
            md_lines.append(f"- {un}")

    # 附加换装后满抗与属性调平总账
    if constraints.get("has_character"):
        cr = constraints["current_res"]
        pr = constraints["projected_res"]
        ca = constraints["current_attrs"]
        pa = constraints["projected_attrs"]
        mr = constraints["max_reqs"]
        rm = constraints.get("attr_req_modifiers") or {}
        md_lines.extend([
            "",
            f"### 🛡️ 按此预算方案买完后的穿戴达标核算（`{constraints['char_name']}` Lv.{constraints['char_level']}）",
            f"- **四抗变化（火/冰/电/混）**：当前 `{cr['fire']:g}% / {cr['cold']:g}% / {cr['light']:g}% / {cr['chaos']:g}%` → 买完预计 **`{pr['fire']:g}% / {pr['cold']:g}% / {pr['light']:g}% / {pr['chaos']:g}%`**",
            f"- **三维属性（力/敏/智）**：当前 `{int(ca['str'])} / {int(ca['dex'])} / {int(ca['int'])}` → 买完预计 **`{int(pa['str'])} / {int(pa['dex'])} / {int(pa['int'])}`** ｜ 修正后最高需求：`{mr['req_str']}力 / {mr['req_dex']}敏 / {mr['req_int']}智`",
        ])
        if rm.get("sources"):
            md_lines.append(f"- **⚙️ 已计入升华/天赋需求修正**：{' + '.join(rm['sources'])} → 军用武器倍率 `×{rm.get('net_martial_factor', 1.0):g}`")
        if constraints["rune_plan"]:
            md_lines.append(f"- **💎 剩余抗性符文补平（共 {constraints['rune_sockets_needed']} 孔）**：" + "；".join(constraints["rune_plan"]))
        if constraints["passive_tree_plan"]:
            md_lines.append("- **🌿 剩余三维天赋小点切换**：" + "；".join(constraints["passive_tree_plan"]))

    if next_upgrades:
        next_upgrades.sort(key=lambda x: x[0], reverse=True)
        md_lines.append("")
        md_lines.append("### 💎 下一步攒钱最值升级推荐（边际性价比最高）")
        for _, txt in next_upgrades[:3]:
            md_lines.append(f"- {txt}")

    md_table = "\n".join(md_lines)
    # 同步写入购物清单防吞链缓存与本地落盘
    with sl._SHOPPING_LOCK:
        sl._LAST_SHOPPING_CAPTURE["ts"] = time.time()
        sl._LAST_SHOPPING_CAPTURE["markdown"] = md_table
    try:
        sl.LAST_SHOPPING_MD_PATH.write_text(md_table, encoding="utf-8")
    except Exception:
        pass

    return {
        "ok": True,
        "build_name": build_name or "目标构筑",
        "budget_ex": budget_ex,
        "spent_ex": spent_ex,
        "remaining_ex": rem_ex,
        "live_queried_slots": live_queried,
        "buy_count": len(buy_rows),
        "keep_count": len(keep_rows),
        "pareto_notes": pareto_notes,
        "craft_vs_buy": craft_vs_buy_notes,
        "constraints": constraints,
        "markdown_table": md_table,
    }


def install_into_p2f() -> None:
    """零侵入挂载第 5 位专职专家「🛒 采购与预算优化专家」及 optimize_budget_purchase 工具到 P2F。"""
    import agent_demo
    import multi_agent
    import web_ui

    # 1. 注册工具到单 Agent & 多专家工具表
    if not any(t.get("function", {}).get("name") == BUDGET_OPT_TOOL_NAME for t in agent_demo.TOOLS):
        agent_demo.TOOLS.append(BUDGET_OPT_TOOL_SCHEMA)
    multi_agent.TOOLS_BY_NAME[BUDGET_OPT_TOOL_NAME] = BUDGET_OPT_TOOL_SCHEMA

    # 2. 注册第 5 位专职专家：procurement（🛒 采购与预算优化专家）
    if "procurement" not in multi_agent.EXPERT_META:
        want_tools = [
            BUDGET_OPT_TOOL_NAME,
            sl.SHOPPING_TOOL_NAME,
            "get_my_cn_character",
            "calc_pob_dps",
            "search_uniques",
            "search_mods",
        ]
        multi_agent.EXPERT_META["procurement"] = {
            "label": "🛒 采购与预算优化专家",
            "tools": [t for t in want_tools if t in multi_agent.TOOLS_BY_NAME],
        }
    # 预算优化工具由第 5 位专职「🛒 采购与预算优化专家」独占，避免 gear 专家并发时抢调并脑补额外暗金！
    if BUDGET_OPT_TOOL_NAME in multi_agent.EXPERT_META["gear"]["tools"]:
        multi_agent.EXPERT_META["gear"]["tools"].remove(BUDGET_OPT_TOOL_NAME)

    # 3. 包装 build_expert_prompt：为第 5 专家提供完整专职 Prompt（不受 200 字硬截断限制，强制保留市集按钮！）
    if not getattr(multi_agent.build_expert_prompt, "_p2f_proc_wrapped", False):
        orig_bep = multi_agent.build_expert_prompt

        def wrapped_bep(expert_key: str, concise: bool = True, for_multi: bool = False) -> str:
            if expert_key == "procurement":
                logic = multi_agent._read_custom_logic()
                logic_block = f"\n\n## 用户自定义底层逻辑\n{logic}\n" if logic else ""
                return (
                    "你是《流放之路2》（PoE2）**🛒 采购与预算优化专家**（第 5 位专职专家）。\n"
                    "你的核心职责是在用户给定预算（如 200E / 2D / 5D）内，通过国服实时市集前 10 件真实挂单的**帕累托比价 + 多选背包（MCKP）算法**，"
                    "为用户挑出性价比最高、换装后能满抗且穿得上（自动计入瓦尔神器/多重大师/巨人之血等需求修正）的最优采购组合。\n"
                    "【核心铁律】\n"
                    "1. 凡涉及「预算内怎么买」「帮我配采购清单」「比价/性价比/造价/市集链接」，**必须优先调用 `optimize_budget_purchase`**（传入用户的 `budget` 字符串，如 `'2D'` 或 `'300E'`）；若只需全套参考价不限预算则调用 `generate_build_shopping_list`。\n"
                    "2. **严禁脑补目标 BD 里不存在的暗金**；若用户已导入构筑且没有自定义具体装备，优先传 `use_latest_build=True` 或严格按目标构筑真实装备构造 `items`，且**每个部位最多传 1 条条目**，严禁对同一部位（如腰带）传 2 条！\n"
                    "3. 若用户明确说「除了主手暗金剑外，其他总价不超过 X」，则不要把主手武器放进 `items` 占预算，工具会自动保留主手三维穿戴门槛校验。\n"
                    "4. 必须**原样完整保留工具返回的 `markdown_table` 表格与全部 `[🛒 前往采购](https://...)` 链接**，严禁删改或截断 URL！\n"
                    "5. 结合帕累托比价结果，用简明中文点出：① 哪件装备多花一点钱 Roll 或品质分跃迁最大；② 哪件稀有装市集溢价太高建议用 P2V 自己做；③ 下一步攒钱最先升哪一件。\n"
                    "6. 严禁编造价格或链接，严禁提及 PoE1，禁止输出 Markdown 图片语法。\n"
                    f"{logic_block}"
                )
            return orig_bep(expert_key, concise=concise, for_multi=for_multi)

        wrapped_bep._p2f_proc_wrapped = True  # type: ignore[attr-defined]
        multi_agent.build_expert_prompt = wrapped_bep

    # 4. 包装 local_route_query & run_multi_agent：
    #    - 自动模式：纯采购/预算问题直达第 5 专家；综合 BD+采购并发拉入第 5 专家；
    #    - 强制多专家模式（mode='multi'）：检测到采购/清单/预算/比价关键词时自动升级为「5 专家并发协作（含🛒采购与预算优化专家）」！
    _PROC_KWS = (
        "购物清单", "采购清单", "采购", "市集链接", "比价", "预算", "总价", "不超过",
        "多少钱", "造价", "怎么买", "买什么", "性价比", "划算", "省钱配装", "买哪件", "先买", "市集查价",
    )

    if not getattr(multi_agent.local_route_query, "_p2f_proc_wrapped", False):
        orig_route = multi_agent.local_route_query

        def wrapped_route(user_messages: list) -> dict:
            if getattr(_ROUTE_TLS, "force_five", False):
                return {
                    "route": "multi",
                    "experts": ["mechanism", "skill", "gear", "passive", "procurement"],
                    "reason": "多专家深度构筑模式（5 专家并发协作 · 含🛒采购与预算优化专家）",
                    "tasks": {},
                }
            q = (user_messages[-1]["content"] if user_messages else "").strip().lower()
            hit_proc = any(k in q for k in _PROC_KWS)
            if hit_proc:
                deep_bd_kws = ("机制", "天赋路线", "升华", "拆解", "技能连线", "避坑")
                if not any(k in q for k in deep_bd_kws):
                    return {
                        "route": "single",
                        "expert": "procurement",
                        "reason": "本地规则路由 → 🛒 采购与预算优化专家（帕累托实盘比价 + 多选背包预算最优解）",
                    }
                base_plan = orig_route(user_messages)
                if base_plan.get("route") == "multi":
                    exps = list(base_plan.get("experts") or [])
                    if "procurement" not in exps:
                        exps.append("procurement")
                    base_plan = dict(base_plan, experts=exps)
                    return base_plan
            return orig_route(user_messages)

        wrapped_route._p2f_proc_wrapped = True  # type: ignore[attr-defined]
        multi_agent.local_route_query = wrapped_route

    if not getattr(multi_agent.run_multi_agent, "_p2f_proc_five_wrapped", False):
        orig_rma_five = multi_agent.run_multi_agent

        def wrapped_rma_five(*args, **kwargs):
            mode_val = kwargs.get("mode", "auto")
            user_msgs = kwargs.get("user_messages")
            if user_msgs is None and len(args) >= 2:
                user_msgs = args[1]
            if mode_val == "multi" and user_msgs:
                q_last = str(user_msgs[-1].get("content") or "").lower()
                if any(k in q_last for k in _PROC_KWS):
                    _ROUTE_TLS.force_five = True
                    try:
                        if "mode" in kwargs:
                            kwargs["mode"] = "auto"
                        elif len(args) >= 6:
                            args = args[:5] + ("auto",) + args[6:]
                        else:
                            kwargs["mode"] = "auto"
                        return orig_rma_five(*args, **kwargs)
                    finally:
                        _ROUTE_TLS.force_five = False
            return orig_rma_five(*args, **kwargs)

        wrapped_rma_five._p2f_proc_five_wrapped = True  # type: ignore[attr-defined]
        multi_agent.run_multi_agent = wrapped_rma_five
        if hasattr(web_ui, "run_multi_agent"):
            web_ui.run_multi_agent = wrapped_rma_five

    # 5. 包装 dispatch_tool 处理 optimize_budget_purchase
    if not getattr(agent_demo.dispatch_tool, "_p2f_proc_wrapped", False):
        orig_dispatch = agent_demo.dispatch_tool

        def wrapped_dispatch(db: Any, name: str, args: dict) -> str:
            if name == BUDGET_OPT_TOOL_NAME:
                a = args or {}
                res = run_optimize_budget_purchase(
                    db=db,
                    budget=str(a.get("budget") or "300E"),
                    build_name=str(a.get("build_name") or ""),
                    items=a.get("items"),
                    use_latest_build=bool(a.get("use_latest_build", True)),
                    compare_my_character=bool(a.get("compare_my_character", True)),
                    enforce_wearable_now=bool(a.get("enforce_wearable_now", True)),
                    extra_attr_reqs=a.get("extra_attr_reqs"),
                )
                return json.dumps(res, ensure_ascii=False)
            return orig_dispatch(db, name, args)

        wrapped_dispatch._p2f_proc_wrapped = True  # type: ignore[attr-defined]
        agent_demo.dispatch_tool = wrapped_dispatch
        multi_agent.dispatch_tool = wrapped_dispatch
        if hasattr(web_ui, "dispatch_tool"):
            web_ui.dispatch_tool = wrapped_dispatch
