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
import p2f_purchase_evidence as evidence
import p2f_character_snapshot as cs
import p2f_affix_pools as affix_pools
import p2f_weapon_sets as ws
import p2f_purchase_goals as goals
import p2f_weapon_market as weapons
import p2f_swap_roles as roles
import p2f_global_needs as needs

import concurrent.futures
from contextvars import ContextVar
import json
import math
import re
import p2f_affixes as affixes
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

import p2f_shopping_list as sl
import p2f_weight_architect as wa
import p2f_stat_priorities as priorities
import p2f_search_planner as planner

P2F_ROOT = Path(__file__).resolve().parent
from p2f_paths import P2V_ROOT

BUDGET_OPT_TOOL_NAME = "optimize_budget_purchase"
PURCHASE_STATE_FILE = P2F_ROOT / "last_purchase_state.json"
FULL_PLAN_MD_PATH = P2F_ROOT / "last_full_plan.md"

_LIFE_ON_HIT_MOD_RE = re.compile(
    r"(?:每)?(?:击中|命中)(?:一名|一个)?敌人(?:时)?(?:获得|回复)\s*(\d+)\s*点生命"
    r"|(?:击中|命中)(?:时)?(?:获得|回复)\s*(\d+)\s*点生命"
    r"|gain\s*(\d+)\s*life\s*(?:per|on)\s*(?:enemy\s*)?hit",
    re.I,
)
_LIFE_ON_KILL_MOD_RE = re.compile(
    r"(?:每)?(?:击败|击杀)(?:一名|一个)?敌人(?:时)?(?:获得|回复)\s*(\d+)\s*点生命"
    r"|(?:击败|击杀)(?:时)?(?:获得|回复)\s*(\d+)\s*点生命"
    r"|gain\s*(\d+)\s*life\s*on\s*kill",
    re.I,
)


def _first_capture(match: re.Match[str] | None) -> str:
    if not match:
        return ""
    for group in match.groups():
        if group not in (None, ""):
            return str(group)
    return ""


def _is_bonded_mod_text(text: str) -> bool:
    """符文/魔偶的羁绊（Bonded）词缀；未点萨满「圣贤智慧」时必须从实盘/评分中剔除。"""
    return bool(re.search(r"羁绊|Bonded\s*:", str(text or ""), re.I))


BUDGET_OPT_TOOL_SCHEMA: dict[str, Any] = {
    "type": "function",
    "function": {
        "name": BUDGET_OPT_TOOL_NAME,
        "description": (
            "根据当前角色与预算求解一套装备。指定范围外的现穿保留。结果由交互面板展示，聊天只简述策略。"
            "凡用户询问「我有 X 预算怎么买最值」「帮我比价/挑性价比最高的装备」「按我预算配一套购物清单」"
            "或「我买了一些装备，按现状重新算」时必须调用！"
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "optimization_goal": goals.GOAL_PARAM,
                "expert_goal": goals.EXPERT_PARAM,
                "global_requirements": needs.PARAM,
                "swap_roles": roles.PARAM,
                "focus_slots": {"type":"array","items":{"type":"string"},"description":"专家根据技能机制和预算推荐参与比价的部位子集，名称同 buy_slots。其余优先保留或留空，不得扩大用户范围。"},
                "required_slots": {"type":"array","items":{"type":"string"},"description":"仅用户明确要求必买才填。暗金部位填入即限定该暗金。目标BD、关键机制和专家推荐均不能自动设为必买。"},
                "buy_slots": {"type":"array","items":{"type":"string"},"description":"仅在用户明确只购买指定部位时填写。可选主手武器、副手、武器组2主手、武器组2副手、武器组3主手、武器组3副手、头盔、胸甲、手套、鞋子、项链、左戒、右戒、腰带、珠宝。"},
                "budget": {
                    "type": "string",
                    "description": "用户原总预算，如 '200E'、'3D'、'500E'、'1.5D'（留空默认 '300E'）。按现状重算时仍传原总预算，工具会自动扣除已购件；如果用户明确给的是“只剩/可用余额”，改用 budget_mode='remaining'",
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
                "budget_mode": {
                    "type": "string",
                    "enum": ["total", "remaining"],
                    "description": "total（默认）= budget 是总预算，自动扣除已购清单价后求剩余可用；remaining = budget 已经是本次可用余额，不再重复扣减已购（已购件仍锁定不重复购买）",
                },
                "order_action": {
                    "type": "string", "enum": ["new", "rebuild", "archive"],
                    "description": "默认 new。用户明确要改条件重建、换方案重新出单时传 rebuild，新单成功才归档旧单，独立预算。只要求归档时传 archive。普通刷新、重算剩余或咨询不得归档。",
                },
                "reset_purchases": {
                    "type": "boolean",
                    "description": "是否清空历史已购抵扣记录并从本轮重新开始（默认 false；仅用户明确说“重新开始/别扣已购”时传 true）",
                },
                "refresh_mode": {
                    "type": "string",
                    "enum": ["full"],
                    "description": "每次按现有需求重新查价。仅面板中未买到且条件未变时可复用候选。",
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
                            "weapon": weapons.PARAM,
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
        if P2V_ROOT.is_dir() and str(P2V_ROOT) not in sys.path:
            sys.path.append(str(P2V_ROOT))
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


def budget_roll_scale(budget_ex, div_rate):
    """Interpolate the roll threshold at 50 D, reaching the high tier at 100 D."""
    amount = budget_ex / div_rate if div_rate > 0 else 0
    if amount < 1:
        return .85
    if amount < 50:
        return 1.0
    return 1.09 if amount < 100 else 1.18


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


def _tier_roll_multiplier(tier_num: int | None, roll_pct: float | None = None) -> float:
    """
    词缀 T 阶与区间内 Roll 百分位联合倍率：
      - T1=1.38x / T2=1.18x / T3=1.00x / T4=0.74x / T5=0.48x / T6=0.28x / T7+=0.14x
      - 区间内 Roll 百分位 (0.0~1.0) 提供 0.90x ~ 1.10x 精调（高 Roll 比底 Roll 高 22%）
      - 无官方 T 阶元数据（如现穿装/离线估算）时保持 1.0x，保证对比公平。
    """
    if tier_num is None or tier_num <= 0:
        t_mult = 1.0
    elif tier_num == 1:
        t_mult = 1.38
    elif tier_num == 2:
        t_mult = 1.18
    elif tier_num == 3:
        t_mult = 1.00
    elif tier_num == 4:
        t_mult = 0.74
    elif tier_num == 5:
        t_mult = 0.48
    elif tier_num == 6:
        t_mult = 0.28
    else:
        t_mult = 0.14
    r_mult = (0.90 + 0.20 * max(0.0, min(1.0, float(roll_pct)))) if roll_pct is not None else 1.0
    return t_mult * r_mult


def _extract_mod_texts_and_rolls(
    item_obj: dict[str, Any],
    bonded_active: bool = False,
) -> tuple[list[str], list[float], list[dict[str, Any]]]:
    """从国服 Trade2 fetch 的 item JSON 提取全部清洗后中文词缀、全局 Roll 百分位，以及每条词缀对应的真实 T 阶(P1/S1->1)与单条 Roll 百分位！"""
    mod_texts: list[str] = []
    roll_pcts: list[float] = []
    mod_metas: list[dict[str, Any]] = []

    for field in ("enchantMods", "implicitMods", "fracturedMods", "desecratedMods", "explicitMods", "craftedMods", "runeMods"):
        arr = item_obj.get(field) or []
        for m in arr:
            if isinstance(m, str):
                t = _strip_cn_markup(m)
                if t and (not bonded_active) and _is_bonded_mod_text(t):
                    continue
                if t:
                    mod_texts.append(t)
                    mod_metas.append({"tier_num": None, "tier_raw": "", "roll_pct": None, "field": field})
                continue
            if not isinstance(m, dict):
                continue
            desc = _strip_cn_markup(m.get("description") or "")
            if not desc:
                continue
            if (not bonded_active) and _is_bonded_mod_text(desc):
                continue
            mod_texts.append(desc)

            tier_num: int | None = None
            tier_raw = ""
            m_roll_pct: float | None = None
            # 提取真实 T 阶（国服 Trade2 explicitMods[].mods[].tier 如 "P1"/"P4"/"S7"，数字越小 T 阶越高）与 Roll 百分位
            if field in ("explicitMods", "fracturedMods", "desecratedMods", "implicitMods"):
                nums = [float(x) for x in re.findall(r"-?\d+(?:\.\d+)?", desc)]
                mags: list[tuple[float, float]] = []
                for md in m.get("mods") or []:
                    if not isinstance(md, dict):
                        continue
                    tr = str(md.get("tier") or "").strip()
                    if tr and tier_num is None:
                        mt_n = re.search(r"(\d+)", tr)
                        if mt_n:
                            tier_num = int(mt_n.group(1))
                            tier_raw = tr
                    for mg in (md.get("magnitudes") or []):
                        try:
                            lo = float(mg.get("min"))
                            hi = float(mg.get("max"))
                            if hi > lo:
                                mags.append((lo, hi))
                        except Exception:
                            pass
                if mags and nums:
                    cur_pcts: list[float] = []
                    for val, (lo, hi) in zip(nums, mags):
                        pct = max(0.0, min(1.0, (val - lo) / max(1e-6, hi - lo)))
                        roll_pcts.append(pct)
                        cur_pcts.append(pct)
                    if cur_pcts:
                        m_roll_pct = sum(cur_pcts) / len(cur_pcts)
            ids = {mg.get("hash") for md in m.get("mods") or [] if isinstance(md, dict)
                   for mg in md.get("magnitudes") or [] if isinstance(mg, dict) and mg.get("hash")}
            mod_metas.append({
                "stat_id": m.get("id") or (next(iter(ids)) if len(ids) == 1 else None)
                           or (m["hash"][5:] if re.fullmatch(r"stat\.\w+\.stat_\d+", str(m.get("hash"))) else None),
                "tier_num": tier_num,
                "tier_raw": tier_raw,
                "roll_pct": m_roll_pct,
                "field": field,
            })
    # Extended hashes point at mod groups, not necessarily at display-line indices.
    # Resolve by both field and exact template, preserving ambiguity instead of guessing.
    extended = item_obj.get("extended")
    hashes = extended.get("hashes") if isinstance(extended, dict) else None
    if isinstance(hashes, dict):
        for text, meta in zip(mod_texts, mod_metas):
            if meta.get("stat_id"):
                continue
            choices = affixes.catalog().get(affixes.template(text), {})
            field = meta["field"].removesuffix("Mods")
            ids = {x[0] for x in hashes.get(field) or [] if isinstance(x, (list, tuple)) and x and isinstance(x[0], str) and x[0] in choices}
            if len(ids) == 1:
                meta["stat_id"] = ids.pop()
    return mod_texts, roll_pcts, mod_metas


def _extract_weapon_dps_and_skill_lv(item_obj: dict[str, Any]) -> tuple[float, int]:
    """从 properties 与 grantedSkills 提取武器真实总 DPS 与自带技能等级（如 等级 20 地狱阔步）。"""
    dps = weapons.panel(item_obj.get("properties")).get("dps", 0.0)
    sk_lv = 0
    for gs in item_obj.get("grantedSkills") or []:
        if isinstance(gs, dict):
            for v in gs.get("values") or []:
                s = str(v[0]) if isinstance(v, list) and v else str(v)
                m = re.search(r"(\d+)", s)
                if m:
                    sk_lv = max(sk_lv, int(m.group(1)))
    return dps, sk_lv


def _infer_build_offense_profile(
    build_name: str,
    target_items: list[dict[str, Any]],
) -> dict[str, Any]:
    """
    自动读取最近导入的 PoB（last_pob_debug.xml）+ BD 名称 + 目标装备列表，
    识别当前构筑的伤害体系画像（元素/物理/混沌、攻击/法术/近战、暴击/非暴击、异常状态），
    用于精准指导市集查价打分与三层预算分配（屏蔽无效词缀溢价，如非暴击欧罗屏蔽暴击/物理偷取）！
    """
    blob_parts = [str(build_name or "")]
    for it in target_items or []:
        blob_parts.append(str(it.get("name") or ""))
        blob_parts.append(str(it.get("note") or ""))
        blob_parts.extend(str(m) for m in (it.get("mods") or []))

    pob_crit: float | None = None
    try:
        xml_p = P2F_ROOT / "last_pob_debug.xml"
        if cs.WG_TARGET.get() is not None or xml_p.exists():
            import p2f_build_importer as _bi
            b = cs.WG_TARGET.get() or getattr(_bi, "_LAST_PARSED_BUILD", None)
            if not isinstance(b, dict):
                b = _bi._parse_pob_xml(xml_p.read_text(encoding="utf-8", errors="replace"), None)
            if isinstance(b, dict):
                st = b.get("stats") or {}
                cc_raw = st.get("CritChance") or st.get("EffectiveCritChance")
                if cc_raw is not None:
                    try:
                        pob_crit = float(cc_raw)
                    except Exception:
                        pass
                for u in (b.get("uniques_used") or []):
                    u_slot = str(u.get("slot") or "").lower()
                    if any(k in u_slot for k in ("flask", "charm", "药剂", "咒符")):
                        continue
                    blob_parts.append(str(u.get("name") or ""))
                    blob_parts.extend(str(m) for m in (u.get("mods") or [])[:8])
                pt = b.get("passive_tree") or {}
                blob_parts.extend(str(x) for x in (pt.get("keystones") or []))
                blob_parts.extend(str(x) for x in (pt.get("notables") or [])[:12])
                for sg in (b.get("skill_groups") or []):
                    for gm in (sg.get("gems") or [])[:4]:
                        blob_parts.append(str(gm.get("name") or ""))
    except Exception:
        pass

    blob = " ".join(blob_parts)
    low = blob.lower()

    # 1. 主元素 / 伤害属性
    elem_scores = {
        "fire": sum(1 for k in ("火焰", "火伤", "点燃", "欧罗", "索伏", "火之化身", "oro", "xoph", "ignite", "fire", "infernal", "immolate", "molten") if k in low),
        "cold": sum(1 for k in ("冰霜", "冰伤", "冻结", "冰缓", "cold", "freeze", "chill", "frost") if k in low),
        "lightning": sum(1 for k in ("闪电", "电伤", "感电", "lightning", "shock", "spark", "arc") if k in low),
        "chaos": sum(1 for k in ("混沌", "中毒", "毒伤", "chaos", "poison", "wither", "contagion") if k in low),
        "phys": sum(1 for k in ("纯物理", "流血", "穿刺", "bleed", "impale", "brutality") if k in low),
    }
    no_phys = any(k in low for k in ("欧罗", "oro's sacrifice", "火之化身", "avatar of fire", "no physical damage", "没有物理伤害"))
    if no_phys:
        elem_scores["fire"] += 4
        elem_scores["phys"] = 0
    best_elem, best_es = max(elem_scores.items(), key=lambda x: x[1])
    primary_elem = best_elem if best_es > 0 else "any"

    # 2. 攻击 / 近战 / 投射物 / 法术 / 召唤
    is_minion = any(k in low for k in ("召唤", "仆从", "骷髅", "minion", "skeleton", "zombie"))
    is_spell = (not is_minion) and any(k in low for k in ("法术", "施法", "法杖", "咒术", "spell", "spark", "comet", "arc", "fireball")) and not any(k in low for k in ("近战", "剔骨", "剑", "斧", "锤", "弓", "弩", "eviscerate", "attack", "melee"))
    is_melee = (not is_spell and not is_minion) and any(k in low for k in ("近战", "剔骨", "双手剑", "单手剑", "斧", "锤", "矛", "盾击", "eviscerate", "melee", "sword", "mace", "axe", "oro"))
    is_projectile = (not is_melee and not is_minion) and any(k in low for k in ("投射物", "弓", "弩", "箭袋", "projectile", "bow", "crossbow", "quiver"))
    is_attack = not is_spell and not is_minion

    # 3. 是否吃暴击（优先以 PoB 实算暴击率为准：<16% 判定非暴击流，权重置 0！）
    if pob_crit is not None and pob_crit > 0:
        uses_crit = pob_crit >= 20.0
    else:
        uses_crit = any(k in low for k in ("暴击流", "满暴", "暴伤", "crit build", "critical")) and not any(k in low for k in ("不堆暴击", "非暴击", "坚毅之心", "resolute technique"))
    if any(k in low for k in ("坚毅之心", "resolute technique", "不堆暴击", "非暴击")):
        uses_crit = False

    # 4. 异常状态（忽略解毒/解冻结咒符的被动触发词，优先以主元素和核心伤害机制为准）
    ailment = ""
    if any(k in low for k in ("点燃", "献祭", "欧罗", "ignite", "immolate", "flammability", "易燃", "oro's sacrifice")):
        ailment = "ignite"
    elif any(k in low for k in ("流血", "bleed")) and not no_phys:
        ailment = "bleed"
    elif primary_elem == "chaos" and any(k in low for k in ("中毒", "poison")):
        ailment = "poison"

    # 5. 是否存在盾牌护甲/闪避联动伤害（如岩浆屏障：每 15 护甲/闪避附加火伤，或盾击流）
    uses_shield_dmg = any(k in low for k in ("岩浆屏障", "magma barrier", "盾击", "shield charge", "resonating shield", "共鸣之盾"))

    elem_cn = {"fire": "火焰", "cold": "冰霜", "lightning": "闪电", "chaos": "混沌", "phys": "物理", "any": "综合"}[primary_elem]
    style_cn = "召唤" if is_minion else ("法术" if is_spell else ("近战" if is_melee else ("投射物攻击" if is_projectile else "攻击")))
    crit_cn = "暴击流" if uses_crit else "非暴击流"
    ail_cn = {"ignite": " · 点燃", "bleed": " · 流血", "poison": " · 中毒", "": ""}[ailment]
    sh_cn = " · 盾甲转火伤" if uses_shield_dmg else ""
    skip_tags = []
    if not uses_crit:
        skip_tags.append("暴击")
    if no_phys:
        skip_tags.append("物理点伤/物偷")
    skip_s = f"（已屏蔽{'/'.join(skip_tags)}无效溢价）" if skip_tags else ""

    return {
        "primary_elem": primary_elem,
        "is_attack": is_attack,
        "is_melee": is_melee,
        "is_spell": is_spell,
        "is_projectile": is_projectile,
        "is_minion": is_minion,
        "uses_crit": uses_crit,
        "no_phys": no_phys,
        "ailment": ailment,
        "uses_shield_dmg": uses_shield_dmg,
        "pob_crit": pob_crit,
        "summary": f"{elem_cn}{style_cn}{ail_cn}{sh_cn} · {crit_cn}{skip_s}",
    }


def _is_offense_slot(slot: str, entry: dict[str, Any] | None = None) -> bool:
    """区分进攻主力槽（武器/法器/手套/戒指/项链/箭袋）与生存承载槽（头盔/胸甲/鞋子/腰带/盾牌）。"""
    _, sg, _ = sl._resolve_slot_info(slot)
    extra = f" {entry.get('name', '')} {entry.get('base_type', '')}" if isinstance(entry, dict) else ""
    s_low = f"{slot or ''}{extra}".lower()
    if sg in ("weapon_attack", "weapon_caster", "quiver", "ring", "amulet"):
        return True
    if any(k in s_low for k in ("法器", "focus", "手套", "glove", "武器", "主手", "weapon", "戒", "ring", "项链", "amulet", "箭袋", "quiver")):
        return True
    return False


def _extract_defensive_properties(item_obj: dict[str, Any]) -> dict[str, float]:
    """从国服 Trade2 item['properties'] 提取面板护甲、闪避、能量护盾与格挡几率。"""
    out = {"armour": 0.0, "evasion": 0.0, "es": 0.0, "block": 0.0}
    for p in item_obj.get("properties") or []:
        if not isinstance(p, dict):
            continue
        pn = _strip_cn_markup(p.get("name") or "").lower()
        vals = p.get("values") or []
        v0 = _strip_cn_markup(str(vals[0][0])) if vals and isinstance(vals[0], list) and vals[0] else ""
        m = re.search(r"(\d+(?:\.\d+)?)", v0)
        if not m:
            continue
        fv = float(m.group(1))
        if "护甲" in pn or "armour" in pn:
            out["armour"] = fv
        elif "闪避" in pn or "evasion" in pn:
            out["evasion"] = fv
        elif "能量护盾" in pn or "energy shield" in pn:
            out["es"] = fv
        elif "格挡" in pn or "block" in pn:
            out["block"] = fv
    return out


def _live_item_label(cand: dict[str, Any], fallback: str, suffix: str = "") -> str:
    """实盘候选显示名：优先使用交易行实际挂单的底材/稀有名，避免把目标配装名当成已选在售件。"""
    base = str(cand.get("live_display_name") or "").strip() or str(fallback or "").strip()
    return f"{base}·{suffix}" if (base and suffix) else base


def _parse_charm_slots(mod_texts: list[str], item_obj: dict[str, Any] | None = None) -> int:
    """解析腰带本体（物品自身）的咒符/护符栏位数（同时读 properties 与 implicit/explicit 词缀；1~4 槽，默认 1）。"""
    found: list[int] = []
    if isinstance(item_obj, dict):
        for p in item_obj.get("properties") or []:
            if not isinstance(p, dict):
                continue
            pn = _strip_cn_markup(p.get("name") or "").lower()
            if any(k in pn for k in ("咒符", "护符", "charm")):
                vals = p.get("values") or []
                v0 = _strip_cn_markup(str(vals[0][0])) if vals and isinstance(vals[0], list) and vals[0] else ""
                m = re.search(r"(\d+)", v0)
                if m and 1 <= int(m.group(1)) <= 4:
                    found.append(int(m.group(1)))
    for mt in mod_texts or []:
        s = str(mt or "")
        m = (
            re.search(r"(?:具有|拥有|has)\s*(\d+)\s*(?:个)?(?:咒符|护符|charm)", s, re.I)
            or re.search(r"(?:咒符|护符)栏[位]?\s*[:：+]?\s*(\d+)", s)
            or re.search(r"\+(\d+)\s*(?:个)?(?:咒符|护符|charm)", s, re.I)
        )
        if m:
            v = int(m.group(1))
            if 1 <= v <= 4:
                found.append(v)
    return max(found) if found else 1


def _total_charm_slots(belt_slots: int) -> int:
    """角色实际可用咒符位 = 腰带本体咒符位 + 主线任务永久 +1（PoE2 1.0）。"""
    try:
        base = int(belt_slots or 0)
    except Exception:
        base = 0
    return max(0, base) + int(sl.PERMANENT_CHARM_SLOTS)


def _boots_ms_utility(ms_val: float) -> float:
    """鞋子移动速度功能端专属阶梯高权重（30/35% 移速高加分，0% 无移速强惩罚）。"""
    if ms_val >= 35:
        return 28.0
    if ms_val >= 30:
        return 24.0
    if ms_val >= 25:
        return 19.0
    if ms_val >= 20:
        return 13.0
    if ms_val >= 10:
        return 6.0
    return -16.0


def _evaluate_charm_survival(
    my_char: dict[str, Any],
    bought_belt_opt: dict[str, Any] | None,
    proj_res: dict[str, float],
) -> dict[str, Any]:
    """将「腰带本体咒符位 + 主线永久 +1」与角色已装备护符/咒符纳入生存端综合评估（总栏位防降级告警、缺口建议）。"""
    permanent_slots = int(sl.PERMANENT_CHARM_SLOTS)
    cur_belt_slots = int(my_char.get("belt_charm_slots") or 1)
    post_belt_slots = (
        int(bought_belt_opt.get("charm_slots") or cur_belt_slots)
        if (bought_belt_opt and not bought_belt_opt.get("is_keep"))
        else cur_belt_slots
    )
    cur_slots = _total_charm_slots(cur_belt_slots)
    post_slots = _total_charm_slots(post_belt_slots)
    charms = list(my_char.get("charms") or [])

    covered: set[str] = set()
    charm_tags: list[str] = []
    for ch in charms:
        nm = str(ch.get("name") or "")
        blob = nm + " " + " ".join(str(m) for m in (ch.get("mods") or []))
        roles: list[str] = []
        if any(k in blob for k in ("冻结", "融冰", "解冻", "新生希望", "freeze", "thawing")):
            covered.add("freeze")
            roles.append("解冻结")
        if any(k in blob for k in ("中毒", "解毒", "阿拉卡力", "poison", "antidote")):
            covered.add("poison")
            roles.append("解中毒")
        if any(k in blob for k in ("流血", "止血", "bleed", "staunching")):
            covered.add("bleed")
            roles.append("解流血")
        if any(k in blob for k in ("眩晕", "晕眩", "stun")):
            covered.add("stun")
            roles.append("防眩晕")
        if any(k in blob for k in ("感电", "闪电", "瓦拉克", "shock", "topaz")):
            covered.add("shock")
            roles.append("电击防护/产球" if "狂怒球" in blob else "防电/感电")
        if any(k in blob for k in ("火焰", "点燃", "努葛玛呼", "ignite", "ruby")):
            covered.add("fire")
            roles.append("火击防护/满怒" if "怒火" in blob else "防火/点燃")
        short_nm = nm.split("(")[0].strip()[:12]
        charm_tags.append(f"`{short_nm}`({'/'.join(roles) if roles else '功能'})")

    warnings: list[str] = []
    recs: list[str] = []
    if post_slots < cur_slots:
        tail_txt = (
            f"低于当前 {cur_slots}，会少戴 {len(charms) - post_slots} 个保命护符！"
            if len(charms) > post_slots
            else f"低于当前 {cur_slots}，但当前已配 {len(charms)} 个护符仍放得下"
        )
        warnings.append(
            f"⚠️ 新腰带总咒符位仅 **{post_slots}**（腰带本体 {post_belt_slots} + 主线永久 {permanent_slots}；"
            f"{tail_txt}）"
        )
    if len(charms) > post_slots:
        need_belt = max(2, len(charms) - permanent_slots)
        warnings.append(
            f"⚠️ 你已配 {len(charms)} 个护符，但换装后总咒符位仅 {post_slots}"
            f"（腰带本体 {post_belt_slots} + 主线永久 {permanent_slots}），会少戴 {len(charms) - post_slots} 个"
            f"（建议优先找 **腰带本体 {need_belt} 咒符位**，含主线永久 +{permanent_slots} 共 {need_belt + permanent_slots} 位）"
        )
    if "freeze" not in covered:
        recs.append("缺**解冻结**护符 → 必补 `融冰咒符` / `新生希望`（防异界冰冻秒杀）")
    if "poison" not in covered and float(proj_res.get("chaos") or 0) < 40.0:
        recs.append(f"混抗仅 {float(proj_res.get('chaos') or 0):g}% 且缺**解中毒**护符 → 强烈建议配 `解毒咒符` / `阿拉卡力的礼物`")
    if post_slots >= 3 and "bleed" not in covered and "stun" not in covered:
        recs.append("第 3 栏位建议补 **解流血 / 防眩晕** 咒符进一步兜底")
    elif len(charms) > post_slots:
        need_belt = max(2, len(charms) - permanent_slots)
        recs.append(
            f"腰带建议优先升级到 **腰带本体 {need_belt} 咒符位**（含主线永久 +{permanent_slots} 共 {need_belt + permanent_slots} 位），"
            "避免换装后少戴护符，同时兼顾「解冻结 + 解中毒 + 功能产球」"
        )
    elif post_slots < 3:
        recs.append(
            f"腰带建议优先找 **腰带本体 2 咒符位**（含主线永久 +{permanent_slots} 共 3 位），给功能护符留冗余"
        )

    return {
        "permanent_slots": permanent_slots,
        "cur_belt_slots": cur_belt_slots,
        "post_belt_slots": post_belt_slots,
        "cur_slots": cur_slots,
        "post_slots": post_slots,
        "charm_tags": charm_tags,
        "covered": sorted(covered),
        "warnings": warnings,
        "recommendations": recs,
    }


def _extract_live_item_requirements(
    item_obj: dict[str, Any],
    entry: dict[str, Any],
    req_mods: dict[str, Any] | None,
) -> dict[str, Any]:
    """直接从国服 Trade2 fetch 的 item['requirements'] 提取该件挂单真实的独立穿戴门槛（等级/力/敏/智），并仅对军用武器叠加升华/巨人之血修正！"""
    raw = {
        "req_level": 0,
        "req_str": 0,
        "req_dex": 0,
        "req_int": 0,
        "base_type": _strip_cn_markup(item_obj.get("baseType") or item_obj.get("typeLine") or entry.get("base_type") or ""),
        "mods": [],
        "from_live_listing": True,
    }
    for rq in item_obj.get("requirements") or []:
        if not isinstance(rq, dict):
            continue
        rn = _strip_cn_markup(rq.get("name") or "").lower()
        vals = rq.get("values") or []
        v0 = _strip_cn_markup(str(vals[0][0])) if vals and isinstance(vals[0], list) and vals[0] else ""
        m = re.search(r"(\d+)", v0)
        if not m:
            continue
        iv = int(m.group(1))
        if "等级" in rn or "level" in rn:
            raw["req_level"] = iv
        elif "力量" in rn or rn == "str" or "strength" in rn:
            raw["req_str"] = iv
        elif "敏捷" in rn or rn == "dex" or "dexterity" in rn:
            raw["req_dex"] = iv
        elif "智慧" in rn or rn == "int" or "intelligence" in rn:
            raw["req_int"] = iv
    if req_mods:
        out_rq = sl._apply_item_req_modifiers(entry, str(entry.get("name") or ""), raw, req_mods)
        out_rq["already_modified"] = True
        return out_rq
    raw["effective_factor"] = 1.0
    raw["is_martial"] = False
    return raw


def _format_req_tag(reqs: dict[str, Any] | None, char_lvl: int = 0) -> str:
    """将单件装备的独立穿戴门槛格式化为紧凑标注，如 'Lv60 · 108力' 或 'Lv54 · 93力/66敏(×1.5)'。"""
    if not reqs:
        return "无硬门槛"
    parts: list[str] = []
    rl = int(reqs.get("req_level") or 0)
    if rl > 0:
        if char_lvl > 0 and rl > char_lvl:
            parts.append(f"⚠️Lv{rl}(超{rl - char_lvl}级)")
        else:
            parts.append(f"Lv{rl}")
    attrs = []
    for k, cn in (("req_str", "力"), ("req_dex", "敏"), ("req_int", "智")):
        v = int(reqs.get(k) or 0)
        if v > 0:
            attrs.append(f"{v}{cn}")
    if attrs:
        eff = float(reqs.get("effective_factor") or 1.0)
        tag = "/".join(attrs)
        if abs(eff - 1.0) >= 0.02:
            tag += f"(×{eff:g})"
        parts.append(tag)
    return " · ".join(parts) if parts else "无硬门槛"


def _slot_ratio_key(slot: str, entry: dict[str, Any] | None = None) -> str:
    """将任意中文/英文部位名映射到权重蓝图 slot_offense_ratio 的标准键名。"""
    _, sg, _ = sl._resolve_slot_info(slot)
    extra = f" {entry.get('name', '')} {entry.get('base_type', '')}" if isinstance(entry, dict) else ""
    s_low = f"{slot or ''}{extra}".lower()
    if any(k in s_low for k in ("法器", "focus")):
        return "focus"
    if sg == "quiver" or "箭袋" in s_low or "quiver" in s_low:
        return "quiver"
    if sg in ("weapon_attack", "weapon_caster") or any(k in s_low for k in ("武器", "主手", "weapon")):
        return "weapon"
    if "手套" in s_low or "glove" in s_low:
        return "gloves"
    if sg == "ring" or "戒" in s_low or "ring" in s_low:
        return "ring"
    if sg == "amulet" or "项链" in s_low or "amulet" in s_low:
        return "amulet"
    if any(k in s_low for k in ("盾", "副手", "shield", "offhand", "buckler")):
        return "shield"
    if "头" in s_low or "helm" in s_low:
        return "helmet"
    if "胸" in s_low or "chest" in s_low or "body" in s_low:
        return "chest"
    if sg == "boots" or "鞋" in s_low or "boot" in s_low:
        return "boots"
    if sg == "belt" or "腰" in s_low or "belt" in s_low:
        return "belt"
    return "chest"


def _get_blueprint_weights(profile: dict[str, Any] | None) -> tuple[dict[str, float], dict[str, float]]:
    """从权重蓝图（或旧式 offense_profile）安全提取 多维 stat_weights 与 slot_offense_ratio。"""
    if isinstance(profile, dict) and isinstance(profile.get("stat_weights"), dict):
        sw = dict(wa.DEFAULT_STAT_WEIGHTS)
        sw.update(profile["stat_weights"])
        sr = dict(wa.DEFAULT_SLOT_OFFENSE_RATIO)
        if isinstance(profile.get("slot_offense_ratio"), dict):
            sr.update(profile["slot_offense_ratio"])
        return sw, sr
    # 兼容旧调用：自动走规则引擎生成完整蓝图
    rp = wa.build_rule_weight_profile()
    return dict(rp["stat_weights"]), dict(rp["slot_offense_ratio"])


def _parse_offense_mods(
    mod_texts: list[str],
    profile: dict[str, Any],
    mod_metas: list[dict[str, Any]] | None = None,
    return_tier_info: bool = False,
) -> Any:
    """
    100% 严格按「⚖️ BD 权重拆解专家」生成的 多维 stat_weights 蓝图 + 真实 T 阶 & Roll 百分位非线性曲线定量计算伤害分 (0~100)：
    支持全流派（元素/物理/混沌、攻击/法术/近战/投射物/召唤、暴击/非暴击、点燃/流血/中毒、MOM 魔力增伤、精魂、命中、击杀回蓝）！
    """
    sw, _ = _get_blueprint_weights(profile)

    flat_pts = 0.0
    inc_pts = 0.0
    spd_pts = 0.0
    lv_pts = 0.0
    crit_pts = 0.0
    ail_pts = 0.0
    spirit_val = 0.0
    mana_kill = 0.0
    acc_val = 0.0
    mana_off = 0.0

    flat_entries: list[tuple[float, str]] = []
    strong_off_mods = 0
    best_core_tier: int | None = None
    best_lv = 0
    best_spd = 0.0
    best_spd_kind = "攻速"
    total_inc_disp = 0.0
    total_crit_disp = 0.0
    total_ail_disp = 0.0

    def _rec_tier(t_n: int | None) -> None:
        nonlocal best_core_tier
        if t_n is not None and t_n > 0:
            if best_core_tier is None or t_n < best_core_tier:
                best_core_tier = t_n

    for idx_m, mt in enumerate(mod_texts):
        s = str(mt or "")
        mm_meta = (mod_metas[idx_m] if (mod_metas and idx_m < len(mod_metas)) else {}) or {}
        parsed = affixes.parse(s, mm_meta.get("stat_id") or "")
        if parsed.status in ("conflict", "conditional", "item"):
            continue
        sl_low = s.lower()
        t_num = mm_meta.get("tier_num")
        r_pct = mm_meta.get("roll_pct")
        tr_mult = _tier_roll_multiplier(t_num, r_pct)

        # 1. 点伤：附加 X 到 Y / X - Y 火焰/冰霜/闪电/物理/混沌伤害（叠加真实 T 阶 + 区间 Roll 百分位！）
        mf = affixes.DAMAGE.fullmatch(parsed.lines[0]) if parsed.lines else None
        if mf:
            avg_d = (float(mf.group(1)) + float(mf.group(2))) / 2.0
            elem = mf[3].lower()
            el_key = {"lightning": "light", "physical": "phys"}.get(elem, elem)
            w = float(sw.get(f"flat_{el_key}", 0.0))
            scope = (mf[4] or "").lower()
            if sw.get("inc_spell", 0.0) >= 0.8 and sw.get("attack_speed", 0.0) <= 0.1 and scope == "attacks":
                w = 0.0
            if sw.get("attack_speed", 0.0) >= 0.8 and sw.get("inc_spell", 0.0) <= 0.1 and scope == "spells":
                w = 0.0
            if w > 0:
                cur_pts = avg_d * 0.90 * w * tr_mult
                flat_pts += cur_pts
                _rec_tier(t_num)
                if cur_pts >= 9.0:
                    strong_off_mods += 1
                el_short = {"fire": "火", "cold": "冰", "light": "电", "phys": "物", "chaos": "混"}.get(el_key, "")
                t_badge = f"(T{t_num})" if (t_num and t_num <= 5) else (f"(T{t_num}·低T)" if t_num else "")
                flat_entries.append((cur_pts, f"附{el_short}{int(float(mf.group(1)))}-{int(float(mf.group(2)))}{t_badge}"))
            continue

        # 2. +技能等级（按蓝图 plus_melee_lv / plus_spell_lv / plus_proj_lv / plus_minion_lv 赋权）
        mp = re.search(r"(所有(?:近战|法术|投射物|召唤生物|召唤物)?技能(?:的)?等级)\s*\+?(\d+)|\+(\d+)\s*.*(?:近战|法术|投射物|召唤生物|召唤物|全部|所有).*技能等级", s)
        if mp:
            lv_n = int(mp.group(2) or mp.group(3) or 0)
            if "近战" in s:
                w = float(sw.get("plus_melee_lv", 0.0))
            elif "法术" in s:
                w = float(sw.get("plus_spell_lv", 0.0))
            elif "投射物" in s:
                w = float(sw.get("plus_proj_lv", 0.0))
            elif "召唤" in s:
                w = float(sw.get("plus_minion_lv", 0.0))
            else:
                w = max(float(sw.get("plus_melee_lv", 0.0)), float(sw.get("plus_spell_lv", 0.0)), float(sw.get("plus_proj_lv", 0.0)), float(sw.get("plus_minion_lv", 0.0)), 0.8)
            if w > 0 and lv_n > 0:
                lv_pts += lv_n * 14.0 * w
                best_lv += lv_n
                _rec_tier(t_num or (1 if lv_n >= 2 else 3))
            continue

        # 3. 攻速 / 施法速
        mas = re.search(r"攻击速度提高\s*(\d+(?:\.\d+)?)%|(\d+(?:\.\d+)?)%\s*increased attack speed", sl_low)
        if mas:
            v = float(mas.group(1) or mas.group(2))
            w = float(sw.get("attack_speed", 0.0))
            if w > 0:
                spd_pts += v * 1.25 * w * tr_mult
                best_spd += v
                best_spd_kind = "攻速"
                _rec_tier(t_num)
            continue
        mcs = re.search(r"施法速度提高\s*(\d+(?:\.\d+)?)%|(\d+(?:\.\d+)?)%\s*increased cast speed", sl_low)
        if mcs:
            v = float(mcs.group(1) or mcs.group(2))
            w = float(sw.get("cast_speed", 0.0))
            if w > 0:
                spd_pts += v * 1.25 * w * tr_mult
                best_spd += v
                best_spd_kind = "施速"
                _rec_tier(t_num)
            continue

        # 4. 百分比增伤（WED / 主元素 / 近战 / 法术 / 召唤物 / 物理 / 混沌）
        mmin = re.search(r"召唤物(?:造成的)?伤害提高\s*(\d+(?:\.\d+)?)%|minions deal\s*(\d+(?:\.\d+)?)%\s*increased damage", sl_low)
        if mmin:
            v = float(mmin.group(1) or mmin.group(2))
            w = float(sw.get("inc_minion", 0.0))
            if w > 0:
                inc_pts += v * 0.55 * w * tr_mult
                total_inc_disp += v
                _rec_tier(t_num)
            continue
        mwed = re.search(r"攻击(?:技能)?的元素伤害提高\s*(\d+(?:\.\d+)?)%|(\d+(?:\.\d+)?)%\s*increased elemental damage with attack", sl_low)
        if mwed:
            v = float(mwed.group(1) or mwed.group(2))
            w = float(sw.get("inc_ele_atk", 0.0))
            if w > 0:
                inc_pts += v * 0.58 * w * tr_mult
                total_inc_disp += v
                _rec_tier(t_num)
            continue
        mel = re.search(r"(火焰|冰霜|闪电|元素|混沌|近战|攻击|法术|物理)伤害提高\s*(\d+(?:\.\d+)?)%", s)
        if mel:
            kind, val = mel.group(1), float(mel.group(2))
            wmap = {
                "火焰": float(sw.get("inc_fire", 0.0)),
                "冰霜": float(sw.get("inc_cold", 0.0)),
                "闪电": float(sw.get("inc_light", 0.0)),
                "混沌": float(sw.get("inc_chaos", 0.0)),
                "物理": float(sw.get("inc_phys", 0.0)),
                "近战": float(sw.get("inc_melee", 0.0)),
                "法术": float(sw.get("inc_spell", 0.0)),
                "攻击": float(sw.get("inc_attack", 0.0)),
                "元素": max(float(sw.get("inc_fire", 0.0)), float(sw.get("inc_cold", 0.0)), float(sw.get("inc_light", 0.0)), float(sw.get("inc_ele_atk", 0.0))),
            }
            w = wmap.get(kind, 0.0)
            if w > 0:
                inc_pts += val * 0.52 * w * tr_mult
                total_inc_disp += val
                _rec_tier(t_num)
            continue

        # 5. 异常幅度（点燃 / 易燃 / 流血 / 中毒）
        mig = re.search(r"(?:易燃|点燃)(?:强度|幅度)提高\s*(\d+(?:\.\d+)?)%|(\d+(?:\.\d+)?)%\s*increased (?:ignite|flammability)", sl_low)
        if mig:
            v = float(mig.group(1) or mig.group(2))
            w = float(sw.get("ignite_mag", 0.0))
            if w > 0:
                ail_pts += v * 0.40 * w * tr_mult
                total_ail_disp += v
                _rec_tier(t_num)
            continue
        mbl = re.search(r"流血(?:强度|幅度)提高\s*(\d+(?:\.\d+)?)%", s)
        if mbl and float(sw.get("bleed_mag", 0.0)) > 0:
            v = float(mbl.group(1))
            ail_pts += v * 0.40 * float(sw["bleed_mag"]) * tr_mult
            total_ail_disp += v
            _rec_tier(t_num)
            continue
        mpo = re.search(r"中毒(?:强度|幅度)提高\s*(\d+(?:\.\d+)?)%", s)
        if mpo and float(sw.get("poison_mag", 0.0)) > 0:
            v = float(mpo.group(1))
            ail_pts += v * 0.40 * float(sw["poison_mag"]) * tr_mult
            total_ail_disp += v
            _rec_tier(t_num)
            continue

        # 6. 暴击 / 暴伤（蓝图置 0 时完全不计分！）
        mcc = re.search(r"暴击率提高\s*(\d+(?:\.\d+)?)%|(\d+(?:\.\d+)?)%\s*increased critical", sl_low)
        if mcc:
            v = float(mcc.group(1) or mcc.group(2))
            w = float(sw.get("crit_chance", 0.0))
            if w > 0:
                crit_pts += v * 0.45 * w * tr_mult
                total_crit_disp += v
                _rec_tier(t_num)
            continue
        mcm = re.search(r"暴击伤害加成\s*\+?(\d+(?:\.\d+)?)%|\+(\d+(?:\.\d+)?)%\s*to critical damage", sl_low)
        if mcm:
            v = float(mcm.group(1) or mcm.group(2))
            w = float(sw.get("crit_multi", 0.0))
            if w > 0:
                crit_pts += v * 0.55 * w * tr_mult
                total_crit_disp += v
                _rec_tier(t_num)
            continue

        # 7. 精魂 / 击杀回蓝 / 命中 / 大法师高魔力输出联动
        msp = re.search(r"\+?(\d+)\s*精魂|精魂\s*\+?(\d+)", s)
        if msp and "%" not in s:
            spirit_val += float(msp.group(1) or msp.group(2)) * tr_mult
            continue
        mmk = re.search(r"每击败一名敌人获得\s*(\d+)\s*点魔力|gain\s*(\d+)\s*mana per enemy killed", sl_low)
        if mmk:
            mana_kill += float(mmk.group(1) or mmk.group(2))
            continue
        macc = re.search(r"\+?(\d+)\s*命中值|\+(\d+)\s*to accuracy rating", sl_low)
        if macc and "%" not in s and float(sw.get("accuracy", 0.0)) > 0:
            acc_val += float(macc.group(1) or macc.group(2)) * tr_mult
            continue
        if float(sw.get("mana", 0.0)) >= 1.4:
            mana_off += affixes.parse(s).value("Mana") * tr_mult

    # 多进攻词缀组合协同加分（双/三点伤、点伤+增伤/攻速/技能等级等叠加总 DPS 跃迁！）
    if best_lv > 0:
        strong_off_mods += 1
    if best_spd >= 6:
        strong_off_mods += 1
    if total_inc_disp >= 14:
        strong_off_mods += 1
    if total_ail_disp >= 12:
        strong_off_mods += 1
    if total_crit_disp >= 18:
        strong_off_mods += 1
    combo_bonus = 12.0 if strong_off_mods >= 3 else (6.0 if strong_off_mods == 2 else 0.0)

    off_score = (
        min(40.0, lv_pts)
        + min(74.0, flat_pts)
        + min(30.0, inc_pts)
        + min(24.0, spd_pts)
        + min(16.0, ail_pts)
        + min(26.0, crit_pts)
        + combo_bonus
        + min(22.0, spirit_val * 0.42 * float(sw.get("spirit", 0.7)))
        + min(14.0, mana_kill * 0.45 * float(sw.get("mana_on_kill", 0.4)))
        + min(12.0, acc_val * 0.025 * float(sw.get("accuracy", 0.3)))
        + min(24.0, mana_off * 0.14 * max(0.0, float(sw.get("mana", 0.0)) - 1.0))
    )
    off_score = round(min(100.0, off_score), 1)

    tags: list[str] = []
    if best_lv > 0:
        tags.append(f"+{best_lv}技能")
    if flat_entries:
        flat_entries.sort(key=lambda x: -x[0])
        if len(flat_entries) >= 2 and flat_entries[1][0] >= 8.0:
            tags.append(f"{flat_entries[0][1]}+{flat_entries[1][1]}")
        else:
            tags.append(flat_entries[0][1])
    if best_spd >= 5:
        tags.append(f"+{int(round(best_spd))}%{best_spd_kind}")
    if total_inc_disp >= 12:
        tags.append(f"+{int(round(total_inc_disp))}%增伤")
    if total_ail_disp >= 10:
        tags.append(f"+{int(round(total_ail_disp))}%异常")
    if total_crit_disp >= 15:
        tags.append(f"+{int(round(total_crit_disp))}%暴击")
    if spirit_val >= 15 and float(sw.get("spirit", 0.0)) >= 0.4:
        tags.append(f"+{int(round(spirit_val))}精魂")
    if mana_kill >= 10 and float(sw.get("mana_on_kill", 0.0)) >= 0.4:
        tags.append(f"击杀回{int(round(mana_kill))}蓝")
    if acc_val >= 150 and float(sw.get("accuracy", 0.0)) >= 0.3:
        tags.append(f"+{int(round(acc_val))}命中")

    if return_tier_info:
        return off_score, tags, best_core_tier
    return off_score, tags


def _score_live_listing(
    row: dict[str, Any],
    entry: dict[str, Any],
    div_rate: float,
    rates: dict[str, float],
    offense_profile: dict[str, Any] | None = None,
    req_mods: dict[str, Any] | None = None,
    char_lvl: int = 0,
    *, owned: bool = False,
) -> dict[str, Any] | None:
    """对单条国服实时挂单做完整解析：真实独立穿戴门槛 + BD自适应伤害分(offense) + 生存分(defense) + 综合实战评分。"""
    # Trade2 may return null if an offer vanishes between search and fetch.
    if not isinstance(row, dict):
        return None
    listing = row.get("listing") or {}
    item = row.get("item") or {}
    p = listing.get("price") or {}
    amt = float(p.get("amount") or 0)
    cur = str(p.get("currency") or "")
    price_ex = 0 if owned else amt * rates.get(cur, 0.0)
    if not owned and price_ex <= 0:
        return None

    acc = str((listing.get("account") or {}).get("name") or "")
    live_item_name = _strip_cn_markup(item.get("name") or "")
    live_base = _strip_cn_markup(item.get("baseType") or "")
    live_type_line = _strip_cn_markup(item.get("typeLine") or "")
    live_base = live_base or live_type_line
    live_rarity = str(item.get("rarity") or "").lower()
    if live_rarity == "rare":
        live_display = (
            f"{live_base}「{live_item_name}」"
            if (live_base and live_item_name and live_base != live_item_name)
            else (live_base or live_item_name or live_type_line)
        )
    else:
        live_display = live_item_name or live_base or live_type_line
    listing_id = str(row.get("id") or item.get("id") or "").strip()
    ilvl = int(item.get("ilvl") or 0)
    corrupted = bool(item.get("corrupted"))
    sockets_n = len(item.get("sockets") or [])
    socketed_names: list[str] = []
    for _si in (item.get("socketedItems") or []):
        if isinstance(_si, dict):
            _sn = _strip_cn_markup(_si.get("name") or _si.get("baseType") or _si.get("typeLine") or "")
            if _sn:
                socketed_names.append(_sn)
    rarity_want = str(entry.get("rarity") or "rare").lower()
    slot_str = str(entry.get("slot") or "")
    _, sg_slot, _ = sl._resolve_slot_info(slot_str)
    offense_slot = _is_offense_slot(slot_str, entry)
    is_boots = (sg_slot == "boots") or ("鞋" in slot_str) or ("boot" in slot_str.lower())
    is_belt = (sg_slot == "belt") or ("腰" in slot_str) or ("belt" in slot_str.lower())
    is_shield = (not offense_slot) and any(k in f"{slot_str} {entry.get('name','')} {entry.get('base_type','')}".lower() for k in ("盾", "副手", "shield", "offhand", "buckler"))
    prof = offense_profile or {"primary_elem": "any", "is_attack": True, "uses_crit": False}

    bonded_active = bool((req_mods or {}).get("_bonded_mods_active"))
    mod_texts, roll_pcts, mod_metas = _extract_mod_texts_and_rolls(item, bonded_active=bonded_active)
    prof = affix_pools.for_item(prof, dict(entry, base_type=item.get("baseType") or entry.get("base_type")),
                                mods=mod_texts, ids=[m.get("stat_id") for m in mod_metas])
    dps, sk_lv = _extract_weapon_dps_and_skill_lv(item)
    def_props = _extract_defensive_properties(item)
    charm_slots = _parse_charm_slots(mod_texts, item) if is_belt else 0
    total_charm_slots = _total_charm_slots(charm_slots) if is_belt else 0
    live_reqs = _extract_live_item_requirements(item, entry, req_mods)
    req_tag = _format_req_tag(live_reqs, char_lvl=char_lvl)
    parsed_st = sl._parse_mods_res_and_attrs(mod_texts, [m.get("stat_id") for m in mod_metas])
    attr_total = parsed_st["str"] + parsed_st["dex"] + parsed_st["int"]

    life_val = 0.0
    life_eff = 0.0
    life_on_hit_val = 0.0
    life_on_kill_val = 0.0
    es_mod_val = 0.0
    mana_val = 0.0
    mana_reg_val = 0.0
    ms_val = 0.0
    armour_scope = ""
    armour_to_ele_eff = 0.0
    deflect_val = 0.0
    for idx_m, mt in enumerate(mod_texts):
        mm_meta = (mod_metas[idx_m] if idx_m < len(mod_metas) else {}) or {}
        parsed = affixes.parse(mt, mm_meta.get("stat_id") or "")
        if parsed.status in ("conflict", "conditional", "item"):
            continue
        d_mult = _tier_roll_multiplier(mm_meta.get("tier_num"), mm_meta.get("roll_pct"))
        # 防御词缀 T 阶权重温和收敛在 [0.60, 1.25]，既奖高 T 又保留基础凑抗/凑血价值
        d_mult_soft = max(0.60, min(1.25, 0.45 + 0.55 * d_mult))
        life_val += parsed.value("Life")
        life_eff += parsed.value("Life") * d_mult_soft
        mloh = _LIFE_ON_HIT_MOD_RE.search(mt)
        if mloh:
            life_on_hit_val += float(_first_capture(mloh) or 0)
        mlok = _LIFE_ON_KILL_MOD_RE.search(mt)
        if mlok:
            life_on_kill_val += float(_first_capture(mlok) or 0)
        es_mod_val += parsed.value("Energy Shield") * d_mult_soft
        mana_val += parsed.value("Mana") * d_mult_soft
        mmr = re.search(r"魔力(?:回复|再生)率提高\s*(\d+)%", mt)
        if mmr:
            mana_reg_val += float(mmr.group(1))
        mm = re.search(r"移动速度提高\s*(\d+)%", mt)
        if mm:
            ms_val = max(ms_val, float(mm.group(1)))
        ma = re.search(r"(\d+)%\s*的?护甲.*作用于(元素|火焰|冰霜|闪电)伤害", mt)
        if ma:
            v_a = float(ma.group(1))
            # Equal exposure prior for shortlisting only. PoB retains the exact damage type.
            weighted = v_a * d_mult_soft / (1 if ma[2] == "元素" else 3)
            if weighted > armour_to_ele_eff:
                armour_to_ele_eff = weighted
                armour_scope = f"{v_a:g}%护甲作用于{ma[2]}伤害"
        mdf = re.search(r"偏转(?:几率|等级).*?(\d+)%", mt)
        if mdf:
            deflect_val += float(mdf.group(1))

    sw, sr = _get_blueprint_weights(prof)
    offense_score, off_tags, best_core_tier = _parse_offense_mods(mod_texts, prof, mod_metas=mod_metas, return_tier_info=True)

    # 盾牌高护甲/闪避联动伤害（按蓝图 shield_armour_to_dmg 权重动态触发）
    shield_def_val = max(def_props["armour"], def_props["evasion"])
    w_sh_dmg = float(sw.get("shield_armour_to_dmg", 0.0))
    if is_shield and w_sh_dmg >= 0.4 and shield_def_val >= 150:
        sh_off_add = min(38.0, (shield_def_val / 18.0) * w_sh_dmg)
        offense_score = round(min(100.0, offense_score + sh_off_add), 1)
        off_tags.insert(0, f"盾甲{int(round(shield_def_val))}(屏障火伤)")

    # 100% 蓝图驱动生存分（支持血甲 / CI 1血纯盾 / MOM 魔力 / 闪避偏转 / 百属堆叠 / 鞋子移速 / 腰带咒符位 + 真实 T 阶微调）
    useful = priorities.useful_res(parsed_st, prof)
    ele_res_sum = useful["fire"] + useful["cold"] + useful["light"]
    chaos_res_v = useful["chaos"]
    es_total_val = max(def_props["es"], es_mod_val * 2.2)
    boots_ms_pts = _boots_ms_utility(ms_val) * float(sw.get("boots_ms", 1.2)) if is_boots else min(14.0, ms_val * 0.40)
    belt_charm_pts = ((22.0 if charm_slots >= 3 else (11.0 if charm_slots == 2 else 0.0)) * float(sw.get("belt_charm_slots", 1.1))) if is_belt else 0.0
    block_pts = min(20.0, max(0.0, def_props["block"] - 20.0) * 1.1 * float(sw.get("block", 0.4))) if is_shield else 0.0
    attr_pts = (
        parsed_st["str"] * 0.25 * float(sw.get("str_stack", 0.25))
        + parsed_st["dex"] * 0.25 * float(sw.get("dex_stack", 0.25))
        + parsed_st["int"] * 0.25 * float(sw.get("int_stack", 0.25))
    )

    defense_score = round(max(0.0, min(100.0, (
        min(36.0, life_eff * 0.20 * float(sw.get("life", 1.0)))
        + min(42.0, es_total_val * 0.08 * float(sw.get("es", 0.2)))
        + min(30.0, mana_val * 0.16 * float(sw.get("mana", 0.15)))
        + min(16.0, mana_reg_val * 0.22 * float(sw.get("mana_regen", 0.25)))
        + min(16.0, def_props["armour"] * 0.015 * float(sw.get("armour", 0.5)))
        + min(24.0, def_props["evasion"] * 0.022 * float(sw.get("evasion", 0.3)))
        + min(18.0, deflect_val * 0.45 * float(sw.get("deflect", 0.3)))
        + min(30.0, ele_res_sum * 0.32 * float(sw.get("resists", 1.0)))
        + min(16.0, chaos_res_v * 0.52 * float(sw.get("chaos_res", 1.0)))
        + min(22.0, armour_to_ele_eff * 0.36 * float(sw.get("armour_to_ele", 0.6)))
        + min(26.0, attr_pts)
        + boots_ms_pts
        + belt_charm_pts
        + block_pts
    ))), 1)

    quality = 50.0
    p2v_market_score = 0.0
    highlights: list[str] = []

    random_roll = rarity_want == "unique" and evidence.random_unique(entry.get("name"), item.get("name"))
    if random_roll:
        highlights.append("随机暗金·按实际词缀评估")
    if rarity_want == "unique" and not random_roll:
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
        if offense_slot:
            offense_score = max(offense_score, round(min(95.0, 45.0 + avg_roll * 0.45), 1))
        if dps > 0:
            highlights.append(f"DPS {int(round(dps))}")
        if roll_pcts:
            highlights.append(f"Roll {int(round(avg_roll))}%")
        if sk_lv > 0:
            highlights.append(f"Lv{sk_lv}技能")
        if sockets_n > 0:
            highlights.append(f"{sockets_n}孔")
        if is_belt and charm_slots >= 1:
            highlights.append(f"腰带{charm_slots}咒符位(总{total_charm_slots})")
        if life_on_hit_val > 0:
            highlights.append(f"击中回{int(round(life_on_hit_val))}命")
        if life_on_kill_val > 0:
            highlights.append(f"击杀回{int(round(life_on_kill_val))}命")
        if corrupted and socketed_names:
            highlights.append(f"已腐化·已插:{'/'.join(socketed_names[:2])}")
        elif corrupted:
            highlights.append("已腐化(空孔可插)" if sockets_n > 0 else "已腐化")
        elif socketed_names:
            highlights.append(f"未腐化·已插:{'/'.join(socketed_names[:2])}")
        elif sockets_n > 0:
            highlights.append(f"未腐化·{sockets_n}空孔")
    else:
        # 彻底解耦：
        # 1) P2F 买货排序 100% 由「权重拆解蓝图」计算的 BD 实战分决定（不再混入市场热门分，避免花冤枉钱买非本BD热门词缀！）
        # 2) P2V 市场分仅独立用于标注「🏷️市价捡漏」与「买成品 vs 自做」参考！
        scorer = None if random_roll else _get_p2v_scorer()
        if scorer is not None:
            try:
                fake_item = {
                    "name": _strip_cn_markup(item.get("name") or ""),
                    "base_type": _strip_cn_markup(item.get("baseType") or item.get("typeLine") or ""),
                    "item_class": slot_str,
                    "rarity": "Rare",
                    "ilvl": ilvl or 75,
                    "corrupted": corrupted,
                    "mods": mod_texts,
                }
                sc = scorer.score_item(fake_item)
                p2v_market_score = round(float(sc.get("score") or 0.0), 1)
            except Exception:
                p2v_market_score = 0.0

        r_key = _slot_ratio_key(slot_str, entry)
        r_off = float(sr.get(r_key, 0.64 if offense_slot else 0.24))
        practical_score = 18.0 + r_off * offense_score + (1.0 - r_off) * defense_score
        quality = round(practical_score, 1)

        # 亮点摘要：进攻槽优先亮伤害，防御槽优先亮本BD核心生存（生命/ES/魔力/移速/咒符位）
        def_tags: list[str] = []
        if is_boots:
            def_tags.append(f"{int(round(ms_val))}%移速" if ms_val >= 10 else "⚠️无移速")
        elif ms_val >= 15:
            def_tags.append(f"{int(round(ms_val))}%移速")
        if is_belt and charm_slots >= 1:
            def_tags.append(f"腰带{charm_slots}咒符位(总{total_charm_slots})")
        if is_shield and def_props["block"] >= 20:
            def_tags.append(f"格挡{int(round(def_props['block']))}%")
        if es_total_val >= 120 and float(sw.get("es", 0.0)) >= 0.8:
            def_tags.append(f"{int(round(es_total_val))}护盾")
        if mana_val >= 60 and float(sw.get("mana", 0.0)) >= 0.8:
            def_tags.append(f"+{int(round(mana_val))}魔力")
        if life_val >= 40 and float(sw.get("life", 1.0)) >= 0.3:
            def_tags.append(f"+{int(round(life_val))}命")
        res_parts: list[str] = []
        for _rk, _rcn in (("fire", "火抗"), ("cold", "冰抗"), ("light", "电抗"), ("chaos", "混抗")):
            _rv = float(parsed_st.get(_rk) or 0.0)
            if _rv >= 1.0:
                res_parts.append(f"{_rcn}+{int(round(_rv))}%")
        if res_parts:
            def_tags.append("/".join(res_parts[:4]))
        if life_on_hit_val > 0:
            def_tags.append(f"击中回{int(round(life_on_hit_val))}命")
        if life_on_kill_val > 0:
            def_tags.append(f"击杀回{int(round(life_on_kill_val))}命")
        if armour_to_ele_eff >= 15 and float(sw.get("armour_to_ele", 0.6)) >= 0.3:
            def_tags.append(armour_scope)
        if attr_total >= 15:
            def_tags.append(f"+{int(round(attr_total))}三维")
        if p2v_market_score >= 58 and price_ex <= 25:
            def_tags.append("🏷️市价捡漏")

        highlights.append(f"攻{int(round(offense_score))}/防{int(round(defense_score))}")
        if r_off >= 0.5:
            highlights.extend(off_tags[:3])
            highlights.extend(def_tags[:2])
        else:
            highlights.extend(def_tags[:3])
            highlights.extend(off_tags[:2])
        if corrupted and socketed_names:
            highlights.append(f"已腐化·已插:{'/'.join(socketed_names[:2])}")
        elif corrupted:
            highlights.append("已腐化(空孔)" if sockets_n > 0 else "已腐化")
        elif socketed_names:
            highlights.append(f"已插:{'/'.join(socketed_names[:2])}")

    if rarity_want != "unique" or random_roll:
        quality += affix_pools.bonus(prof, mod_texts, [m.get("stat_id") for m in mod_metas])
    quality = round(max(0.0, quality), 1)
    wearable_lvl_ok = (char_lvl <= 0) or (int(live_reqs.get("req_level") or 0) <= char_lvl)
    # 常规打孔免费。瓦出的额外孔只认挂单实物，其溢价已含在挂单价内。
    sl_sk = f"{slot_str} {entry.get('base_type', '')}".lower()
    if any(k in sl_sk for k in ("戒", "项链", "腰", "珠宝", "ring", "amulet", "belt", "jewel", "quiver", "箭袋")):
        max_sockets = 0
    else:
        normal = 2 if any(k in slot_str.lower() for k in ("胸", "武器", "主手", "chest", "body", "weapon")) else 1
        max_sockets = max(normal, sockets_n)
    from p2f_augments import jewel_only
    from p2f_wegame_importer import _format_item_props
    jewel = jewel_only(item) or jewel_only(dict(name=live_display, mods=mod_texts))
    if jewel:
        max_sockets = 0
    missing_sockets = max(0, max_sockets - sockets_n)
    socket_craft_ex = 0.0
    corrupted_missing_sockets = missing_sockets if (missing_sockets > 0 and corrupted) else 0
    from p2f_item_value import capacity
    from p2f_wegame_importer import equipment_metadata
    props = _format_item_props(item.get("properties")) if isinstance(item.get("properties"), list) else []
    metadata = equipment_metadata(item, props)
    return {
        "item_quality": metadata["item_quality"],
        "capacity": capacity(item, entry),
        "mod_meta": mod_metas,
        "price_ex": round(price_ex, 1),
        "price_amount": amt,
        "price_currency": cur,
        "socket_craft_ex": socket_craft_ex,
        "effective_price_ex": round(price_ex + socket_craft_ex, 1),
        "max_sockets": max_sockets,
        "missing_sockets": missing_sockets,
        "corrupted_missing_sockets": corrupted_missing_sockets,
        "price_display": sl._fmt_price(price_ex, div_rate),
        "quality": quality,
        "best_core_tier": best_core_tier,
        "p2v_market_score": p2v_market_score,
        "offense_score": offense_score,
        "defense_score": defense_score,
        "ms_val": ms_val,
        "charm_slots": charm_slots,
        "total_charm_slots": total_charm_slots,
        "res": {k: round(parsed_st[k], 1) for k in ("fire", "cold", "light", "chaos")},
        "attrs": {k: round(parsed_st[k], 1) for k in ("str", "dex", "int")},
        "mods": mod_texts,
        "mod_ids": [m.get("stat_id") for m in mod_metas],
        "live_reqs": live_reqs,
        "req_tag": req_tag,
        "wearable_lvl_ok": wearable_lvl_ok,
        "ilvl": ilvl,
        "corrupted": corrupted,
        "sockets": sockets_n,
        "socket_kind": "jewel" if jewel else "augment",
        "props": props if props or isinstance(item.get("properties"), list) else None,
        "rarity": live_rarity,
        "sanctified": bool(item.get("sanctified")),
        "socketed_items": socketed_names,
        "mirrored": bool(item.get("duplicated") or item.get("mirrored")),
        "enchant_mods": list(item.get("enchantMods") or []),
        "rune_mods": [_strip_cn_markup(m) for m in item.get("runeMods") or [] if isinstance(m, str)],
        "def_props": def_props,
        "weapon": weapons.panel(item.get("properties")),
        "account": acc,
        "listing_id": listing_id,
        "live_item_name": live_item_name,
        "live_base_type": live_base,
        "live_display_name": live_display,
        "summary": " / ".join(highlights[:6]) if highlights else f"iLvl {ilvl}",
    }


def _proactive_rate_limit_sleep(headers: Any) -> None:
    """读取国服 Trade2 响应头 X-Rate-Limit-Ip / Account 状态，临近限速阈值时主动平滑退避，避免触发 429 惩罚窗。"""
    if not headers:
        return
    try:
        for rule_hdr, state_hdr in (
            ("X-Rate-Limit-Ip", "X-Rate-Limit-Ip-State"),
            ("X-Rate-Limit-Account", "X-Rate-Limit-Account-State"),
        ):
            r_str = headers.get(rule_hdr) or ""
            s_str = headers.get(state_hdr) or ""
            if not r_str or not s_str:
                continue
            for r_part, s_part in zip(r_str.split(","), s_str.split(",")):
                rp = [int(x) for x in r_part.strip().split(":") if x.strip().isdigit()]
                sp = [int(x) for x in s_part.strip().split(":") if x.strip().isdigit()]
                if len(rp) >= 2 and len(sp) >= 2:
                    max_hits, period_s = rp[0], rp[1]
                    cur_hits = sp[0]
                    if max_hits > 0 and cur_hits >= max_hits - 1:
                        time.sleep(min(8.0, max(1.2, period_s * 0.35)))
                        return
    except Exception:
        pass


# Long background benchmarks may wait through a full exchange quota window.
_trade_wait_limit = ContextVar("trade_wait_limit", default=45.0)
_trade_cooldown = {}  # host -> monotonic deadline, no account or cookie material


def market_cooldown(url):
    """Whole seconds before another authenticated query can be sent to this host."""
    import math
    host=urllib.parse.urlsplit(url).hostname
    return max(0,math.ceil(_trade_cooldown.get(host,0)-time.monotonic()))


def _trade2_http_json(
    op: Any,
    url: str,
    headers: dict[str, str],
    body: dict[str, Any] | None = None,
    max_retries: int = 3,
) -> dict[str, Any] | None:
    """带主动限速感知 + 真实 Retry-After 退避重试的国服 Trade2 请求器，杜绝多部位连查触 429 退回预估档。"""
    data = json.dumps(body, ensure_ascii=False).encode("utf-8") if body is not None else None
    method = "POST" if data is not None else "GET"
    host=urllib.parse.urlsplit(url).hostname
    # A new slot or a relaxed query must not bypass a long Retry-After.
    if host and _trade_cooldown.get(host,0)>time.monotonic():
        return None
    for attempt in range(max_retries + 1):
        try:
            req = urllib.request.Request(url, data=data, headers=headers, method=method)
            with op.open(req, timeout=16) as resp:
                _proactive_rate_limit_sleep(resp.headers)
                raw = resp.read().decode("utf-8", errors="replace")
                if raw.lstrip().startswith("<"):
                    return None
                return json.loads(raw)
        except urllib.error.HTTPError as he:
            if he.code == 429:
                ra = he.headers.get("Retry-After") if he.headers else None
                try:
                    wait_s = max(2.5, float(ra) + 0.8) if ra else (4.0 * (attempt + 1))
                except (TypeError, ValueError):
                    return None
                if wait_s > _trade_wait_limit.get() or attempt==max_retries:
                    if host and headers.get("Cookie"):
                        _trade_cooldown[host]=max(_trade_cooldown.get(host,0),time.monotonic()+wait_s)
                    return None
                time.sleep(wait_s)
                continue
            return None
        except Exception:
            if attempt < max_retries:
                time.sleep(1.5)
                continue
            return None
    return None


# Match local trade templates to the same BD weights used for listing scores.
_FILTER_STATS = (
    ("近战.*技能等级", "plus_melee_lv"), ("法术.*技能等级", "plus_spell_lv"),
    ("投射物.*技能等级", "plus_proj_lv"), ("召唤.*技能等级", "plus_minion_lv"),
    ("攻击.*元素伤害", "inc_ele_atk"), ("攻击伤害提高", "inc_attack"), ("近战伤害", "inc_melee"), ("法术伤害", "inc_spell"),
    ("附加.*火焰伤害", "flat_fire"), ("附加.*冰霜伤害", "flat_cold"),
    ("附加.*闪电伤害", "flat_light"), ("附加.*物理伤害", "flat_phys"),
    ("火焰伤害", "inc_fire"), ("冰霜伤害", "inc_cold"), ("闪电伤害", "inc_light"),
    ("物理伤害", "inc_phys"), ("攻击速度", "attack_speed"), ("施法速度", "cast_speed"),
    ("暴击伤害", "crit_multi"), ("暴击", "crit_chance"), ("点燃|易燃", "ignite_mag"),
    ("混沌抗性", "chaos_res"), ("抗性", "resists"), ("生命上限", "life"),
    ("护甲.*元素", "armour_to_ele"), ("护甲", "armour"), ("格挡", "block"),
    ("精魂", "spirit"), ("能量护盾", "es"), ("移动速度", "boots_ms"),
    ("命中", "accuracy"), ("力量", "str_stack"), ("敏捷", "dex_stack"), ("智慧", "int_stack"),
)


def _relax_rare_payload_once(payload, profile=None, *, step=1, templates=None):
    """Only loosen positive numeric preferences, preserving named items and hard filters."""
    copy = json.loads(json.dumps(payload))
    groups = copy.get("query", {}).get("stats") or []
    if len(groups) == 1 and groups[0].get("type") == "count" and (profile or {}).get("goal_scoring_version") == 3:
        group = groups[0]
        if group.get("value", {}).get("min", 1) > 1:
            group["value"]["min"] = 1
        else:
            for f in group["filters"]:
                if (f.get("value") or {}).get("min", 0) > 1:
                    f["value"]["min"] = max(1, int(f["value"]["min"] * 0.65))
        return copy
    if not groups or groups[0].get("type", "and") != "and":
        return None
    filters = groups[0].get("filters") or []
    if not filters:
        return None
    if templates is None:
        templates = {v: k for k, v in sl._load_cn_stats_map().items()}
    weights = (profile or {}).get("stat_weights") or {}
    ranked = []
    for i, f in enumerate(filters):
        value = f.get("value") or {}
        minimum = value.get("min")
        if f.get("disabled") or set(value) != {"min"} or type(minimum) not in (int, float) or minimum <= 0:
            continue
        text = templates.get(f.get("id"), "")
        if "技能等级" in text:
            continue
        key = next((k for pattern, k in _FILTER_STATS if re.search(pattern, text)), "")
        ranked.append((float(weights.get(key, 1.0)), -i, value))
    if not ranked:
        return None
    ranked.sort()
    # Drop the least important preference, never the last positive stat.
    changed = len(ranked) > 1
    if changed:
        filters.pop(-ranked[0][1])
        ranked.pop(0)
        if step == 1:
            return copy
    for _, _, value in ranked:
        if value["min"] > 1:
            value["min"] = max(1, round(value["min"] * 0.8, 1))
            changed = True
    return copy if changed else None


def _fetch_and_pareto_prune(
    payload: dict[str, Any],
    entry: dict[str, Any],
    base_url: str,
    league: str,
    cookie: str,
    div_rate: float,
    rates: dict[str, float] | None = None,
    offense_profile: dict[str, Any] | None = None,
    req_mods: dict[str, Any] | None = None,
    char_lvl: int = 0,
    enforce_wearable_now: bool = True,
    weapon_scan: bool = False,
    budget_ex=None,
    retry_budget=None,
    unavailable=(),
    worn_score=None,
    search_plan=None,
) -> dict[str, Any]:
    """One exact query and up to two bounded retries, retaining every valid market candidate."""
    offense_profile = affix_pools.for_item(offense_profile or {}, entry)
    current = payload
    anchor = affix_pools.unique_priority(offense_profile, entry)
    if anchor:
        q = payload["query"]
        original = evidence.target_stats(entry, sl._load_cn_stats_map(), sl._norm_stat)
        generated = [{"type": "and", "filters": [{"id": original[0]}]}] if original else []
        if (q.get("name") or q.get("term")) and (q.get("stats") or []) == generated:
            current = dict(payload, query=dict(q, stats=[{"type": "and", "filters": [{"id": anchor}]}]))
        else:
            anchor = None
    from p2f_affix_rules import legal
    current = legal(current, entry, offense_profile)
    if search_plan and not weapon_scan:
        def fetch(request):
            return _fetch_market_page(request, entry, base_url, league, cookie, div_rate, rates,
                                      offense_profile, req_mods, char_lvl, enforce_wearable_now, False)
        return planner.explore(current, search_plan, fetch, budget_ex, offense_profile.get("goal"),
                               unavailable, worn_score)
    pooled = {}
    for step in range(3):
        result = _fetch_market_page(current, entry, base_url, league, cookie, div_rate, rates,
                                    offense_profile, req_mods, char_lvl, enforce_wearable_now, weapon_scan)
        for row in result["listings"]:
            if row.get("listing_id"):
                pooled[row["listing_id"]] = row
        result["rounds"] = step + 1
        if step:
            result["price_source"] += f"·按权重放宽{step}次"
        random_roll = evidence.random_unique(entry.get("name"), current.get("query", {}).get("name"))
        if (step == 2 or weapon_scan or (str(entry.get("rarity") or "rare").lower() != "rare" and not random_roll)
                or result.get("total") is None or "预估" in result["price_source"]):
            break
        if any(o.get("listing_id") not in unavailable and (not enforce_wearable_now or o.get("wearable_lvl_ok", True))
               and (budget_ex is None or o["price_ex"] <= budget_ex)
               and (worn_score is None or goals.utility(o, (offense_profile or {}).get("goal")) > worn_score)
               for o in result["listings"]):
            break
        if retry_budget is not None and retry_budget["remaining"] <= 0:
            break
        if random_roll:
            group = current["query"].get("stats") or []
            if step or len(group) != 1 or group[0].get("type") != "and" or len(group[0]["filters"]) != 1:
                break
            # Broaden only the generated target filter, never a user constraint.
            expected = [anchor] if anchor else evidence.target_stats(entry, sl._load_cn_stats_map(), sl._norm_stat)[:1]
            if group[0]["filters"] != [{"id": k} for k in expected]:
                break
            relaxed = dict(current, query={k: v for k, v in current["query"].items() if k != "stats"})
        else:
            relaxed = _relax_rare_payload_once(current, offense_profile, step=step + 1)
        if not relaxed or relaxed == current:
            break
        if retry_budget is not None:
            retry_budget["remaining"] -= 1
        current = relaxed
        time.sleep(1.1)
    if step and pooled:
        result["listings"] = list(pooled.values())
    return result


def _fetch_market_page(
    payload: dict[str, Any],
    entry: dict[str, Any],
    base_url: str,
    league: str,
    cookie: str,
    div_rate: float,
    rates: dict[str, float] | None = None,
    offense_profile: dict[str, Any] | None = None,
    req_mods: dict[str, Any] | None = None,
    char_lvl: int = 0,
    enforce_wearable_now: bool = True,
    weapon_scan: bool = False,
) -> dict[str, Any]:
    """拉取国服前 10 条真实挂单，执行 429 自动退避 + 防钓鱼过滤 + 等级可穿筛选 + 帕累托前沿剪枝。"""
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
        search_url = f"{base_url}/api/trade2/search/poe2/{league_esc}"
        cur_payload = payload
        sdata = _trade2_http_json(op, search_url, headers, body=payload, max_retries=3)
        if not isinstance(sdata, dict):
            return {"url": direct_url, "total": None, "listings": [], "pareto": [], "price_source": "P2V预估"}
        qid = str(sdata.get("id") or "")
        total = int(sdata.get("total") or 0)
        ids = list(sdata.get("result") or [])[:10]

        if not qid:
            return {"url": direct_url, "total": total, "listings": [], "pareto": [], "price_source": "P2V预估"}
        short_url = f"{base_url}/trade2/search/poe2/{league_esc}/{qid}"
        if not ids:
            return {"url": short_url, "total": total, "listings": [], "pareto": [], "price_source": "实时市集(暂无挂单)"}

        time.sleep(1.05)
        fdata = _trade2_http_json(op, f"{base_url}/api/trade2/fetch/{','.join(ids)}?query={qid}&realm=poe2", headers, body=None, max_retries=3)
        if not isinstance(fdata, dict):
            return {"url": short_url, "total": total, "listings": [], "pareto": [], "price_source": "P2V预估"}

        rates = rates or {"exalted": 1.0, "divine": div_rate, "chaos": 2.0, "vaal": 1.5, "annul": 15.0}
        scored: list[dict[str, Any]] = []
        for row in fdata.get("result") or []:
            one = _score_live_listing(
                row, entry, div_rate, rates,
                offense_profile=offense_profile, req_mods=req_mods, char_lvl=char_lvl,
            )
            if one:
                scored.append(one)
        if not fdata.get("result"):
            return {"url": short_url,"total":None,"listings":[],"pareto":[],"price_source":"取回挂单失败"}
        if not scored:
            return {"url": short_url, "total": total, "listings": [], "pareto": [], "price_source": f"实时市集({total}条)"}

        # 0. 若强制现阶段可穿（enforce_wearable_now），优先剔除真实 req_level > char_lvl 的超级挂单！
        if enforce_wearable_now and char_lvl > 0:
            wearable = [x for x in scored if x.get("wearable_lvl_ok", True)]
            if wearable:
                scored = wearable

        # 1. 过滤极低价钓鱼单（当挂单总数 >= 15 且明显低于 P25 的 45% 时剔除）
        direction = (offense_profile or {}).get("goal","balanced")
        def priority(item):
            return goals.utility(item,direction)
        scored.sort(key=lambda x: (x["price_ex"], -priority(x)))
        p25_price = scored[min(len(scored) - 1, int(len(scored) * 0.25))]["price_ex"]
        valid = [x for x in scored if not (total >= 15 and x["price_ex"] < p25_price * 0.45)]
        if weapon_scan or not valid:
            valid = scored

        # 2. 帕累托前沿剪枝：按价格升序，仅保留「更贵时品质分严格更高」的非支配解！
        frontier: list[dict[str, Any]] = []
        best_q = -1.0
        for item in valid:
            if priority(item) > best_q + 0.5:
                frontier.append(item)
                best_q = priority(item)

        # 3. 从帕累托前沿提炼最多 3 档代表候选（地板 / 甜点性价比 / 高Roll精选），并为每件生成「卖家+精确标价」精准直达链接！
        def _make_exact_url(it_obj: dict[str, Any]) -> str:
            acc_n = str(it_obj.get("account") or "").strip()
            if not acc_n:
                return ""
            try:
                ep = json.loads(json.dumps(cur_payload, ensure_ascii=False))
                tf = ep.setdefault("query", {}).setdefault("filters", {}).setdefault("trade_filters", {"disabled": False, "filters": {}})
                tff = tf.setdefault("filters", {})
                tff["account"] = {"input": acc_n}
                p_amt = it_obj.get("price_amount")
                p_cur = str(it_obj.get("price_currency") or "").strip()
                if p_amt and p_cur:
                    tff["price"] = {"min": p_amt, "max": p_amt, "option": p_cur}
                return sl._make_direct_trade_url(base_url, league, ep)
            except Exception:
                return ""

        for candidate in valid:
            candidate.update(exact_trade_url=_make_exact_url(candidate), trade_url=short_url)
        picks: list[dict[str, Any]] = []
        if frontier:
            floor_it = dict(frontier[0], tier_tag="💰 地板价", trade_url=short_url, exact_trade_url=_make_exact_url(frontier[0]))
            picks.append(floor_it)

            # 甜点性价比：综合 (品质分 + 15) / sqrt(价格 + 18) 最大（兼顾加少量预算换大幅品质/伤害跃迁）
            sweet_it = max(frontier, key=lambda x: (priority(x) + 15.0) / math.sqrt(x["price_ex"] + 18.0))
            if sweet_it is not frontier[0]:
                picks.append(dict(sweet_it, tier_tag="🏆 甜点性价比", trade_url=short_url, exact_trade_url=_make_exact_url(sweet_it)))
            else:
                picks[0]["tier_tag"] = "🏆 地板即高性价比"

            top_it = frontier[-1]
            if top_it is not frontier[0] and top_it is not sweet_it and priority(top_it) >= priority(sweet_it) + 5.0:
                picks.append(dict(top_it, tier_tag="💎 高配/高Roll精选", trade_url=short_url, exact_trade_url=_make_exact_url(top_it)))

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


def _score_worn_item(
    worn: dict[str, Any] | None,
    slot_label: str,
    offense_profile: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """评估用户当前身上已穿装备的伤害分 + 生存分 + 综合品质分，用于算「换装后的真实净提升 ΔQ」。"""
    if not worn:
        return {
            "tier_tag": "🛡️ 保留空位",
            "name": "无/保留现穿",
            "price_ex": 0.0,
            "price_display": "0 E",
            "quality": 5.0,
            "offense_score": 0.0,
            "defense_score": 5.0,
            "res": {"fire": 0.0, "cold": 0.0, "light": 0.0, "chaos": 0.0},
            "attrs": {"str": 0.0, "dex": 0.0, "int": 0.0},
            "req_tag": "现穿",
            "summary": "当前无装备",
            "is_keep": True,
        }
    mods = list(worn.get("mods") or [])
    st = sl._parse_mods_res_and_attrs(mods)
    useful = priorities.useful_res(st, offense_profile or {})
    res_sum = useful["fire"] + useful["cold"] + useful["light"] + useful["chaos"] * 1.5
    life_val = 0.0
    ms_val = 0.0
    for m in mods:
        ms = str(m)
        life_val += affixes.parse(ms).value("Life")
        mm = re.search(r"移动速度提高\s*(\d+)%", ms)
        if mm:
            ms_val = max(ms_val, float(mm.group(1)))
    _, sg_w, _ = sl._resolve_slot_info(slot_label)
    is_boots = (sg_w == "boots") or ("鞋" in slot_label) or ("boot" in slot_label.lower())
    is_belt = (sg_w == "belt") or ("腰" in slot_label) or ("belt" in slot_label.lower())
    charm_slots = _parse_charm_slots(mods) if is_belt else 0
    total_charm_slots = _total_charm_slots(charm_slots) if is_belt else 0
    prof = offense_profile or {"primary_elem": "any", "is_attack": True, "uses_crit": False}
    prof = affix_pools.for_item(prof, dict(slot=slot_label, base_type=worn.get("base_type")),
                                mods=mods, ids=worn.get("mod_ids"))
    off_s, _ = _parse_offense_mods(mods, prof)
    ms_pts = _boots_ms_utility(ms_val) if is_boots else 0.0
    belt_pts = (24.0 if charm_slots >= 3 else (12.0 if charm_slots == 2 else 0.0)) if is_belt else 0.0
    def_s = round(max(0.0, min(90.0, min(32.0, life_val * 0.20) + min(30.0, res_sum * 0.30) + ms_pts + belt_pts)), 1)
    if _is_offense_slot(slot_label, worn):
        q = min(75.0, 18.0 + 0.58 * off_s + 0.32 * def_s + (6.0 if str(worn.get("rarity", "")).lower() == "unique" else 0.0))
    else:
        q = min(75.0, 20.0 + 0.25 * off_s + 0.65 * def_s + (6.0 if str(worn.get("rarity", "")).lower() == "unique" else 0.0))
    extra_tag = f" / 腰带{charm_slots}咒符位(总{total_charm_slots})" if (is_belt and charm_slots >= 1) else (f" / {int(round(ms_val))}%移速" if (is_boots and ms_val > 0) else "")
    return {
        "tier_tag": "🛡️ 保留现穿",
        "granted_skills": worn.get("granted_skills") or [],
        "name": str(worn.get("name") or "现穿装备"),
        "price_ex": 0.0,
        "price_display": "0 E",
        "quality": round(q + affix_pools.bonus(prof, mods, worn.get("mod_ids")), 1),
        "offense_score": off_s,
        "defense_score": def_s,
        "ms_val": ms_val,
        "charm_slots": charm_slots,
        "total_charm_slots": total_charm_slots,
        "res": {k: round(st[k], 1) for k in ("fire", "cold", "light", "chaos")},
        "attrs": {k: round(st[k], 1) for k in ("str", "dex", "int")},
        # 保留现穿件必须带上实际词缀，PoB2 批量 Δ 评估才能把“现穿基准”也纳入对比；
        # 之前缺 mods 会导致 keep 场景缺失、候选被当成“凭空多一件装备”，同款暗金升级会被虚高成 +100% DPS。
        "mods": list(mods),
        "rarity": str(worn.get("rarity") or ""),
        "req_tag": "现穿",
        "summary": f"保留 [{str(worn.get('name') or '')[:14]}] (攻{int(round(off_s))}/防{int(round(def_s))}{extra_tag})",
        "is_keep": True,
    }


def transition_tiers(entry, res_gaps, offense_profile):
    slot = str(entry.get("slot") or "")
    _, sg, _ = sl._resolve_slot_info(slot)
    if sg not in ("amulet", "ring", "belt", "armour", "boots"):
        return None
    prof = offense_profile or {"primary_elem": "any", "is_attack": True, "is_melee": False, "is_spell": False}
    pe = str(prof.get("primary_elem") or "any")
    elem_cn = {"fire": "火焰", "cold": "冰霜", "lightning": "闪电", "chaos": "混沌", "phys": "物理"}.get(pe, "元素")
    is_off = _is_offense_slot(slot, entry)

    top_res = sorted((("火焰抗性", res_gaps["fire"]), ("冰霜抗性", res_gaps["cold"]), ("闪电抗性", res_gaps["light"])), key=lambda x: x[1], reverse=True)
    mods_tier1: list[str] = []
    mods_tier2: list[str] = []
    if is_off:
        if sg == "amulet":
            if prof.get("is_melee"):
                mods_tier1.append("所有近战技能等级 +1")
            elif prof.get("is_spell"):
                mods_tier1.append("所有法术技能等级 +1")
            elif prof.get("is_projectile"):
                mods_tier1.append("所有投射物技能等级 +1")
            else:
                mods_tier1.append(f"{elem_cn}伤害提高 25%")
            # 第 2 档平价降级（去掉昂贵 +技能等级，改用主元素增伤 + 生命 + 补抗）
            mods_tier2 = [f"{elem_cn}伤害提高 20%", "+60 生命上限"]
        elif sg == "ring":
            if prof.get("is_attack") and pe in ("fire", "cold", "lightning"):
                mods_tier1.append(f"攻击附加 10-20 基础{elem_cn}伤害")
                mods_tier2 = [f"{elem_cn}伤害提高 18%", "+60 生命上限"]
            else:
                mods_tier1.append(f"{elem_cn}伤害提高 20%")
                mods_tier2 = ["+60 生命上限"]
        else:
            mods_tier1.append("攻击速度提高 8%" if prof.get("is_attack") else "施法速度提高 8%")
            mods_tier2 = ["+60 生命上限"]
        mods_tier1.append("+70 生命上限")
        if top_res[0][1] > 10:
            mods_tier1.append(f"{top_res[0][0]} +25%")
            mods_tier2.append(f"{top_res[0][0]} +25%")
    else:
        if sg == "boots":
            mods_tier1.append("移动速度提高 25%")
            mods_tier2 = ["移动速度提高 20%", "+60 生命上限"]
        else:
            mods_tier2 = ["+65 生命上限"]
        mods_tier1.append("+75 生命上限")
        if top_res[0][1] > 10:
            mods_tier1.append(f"{top_res[0][0]} +30%")
            mods_tier2.append(f"{top_res[0][0]} +25%")
        if top_res[1][1] > 15:
            mods_tier1.append(f"{top_res[1][0]} +25%")

    return prof, is_off, mods_tier1, mods_tier2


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
    offense_profile: dict[str, Any] | None = None,
    cookie: str = "",
    rates: dict[str, float] | None = None,
    req_mods: dict[str, Any] | None = None,
    char_lvl: int = 0,
    budget_ex: float = 300.0,
) -> dict[str, Any] | None:
    """
    当某件高价暗金（如 16D 索伏之血）超出预算时，自动分级降级生成可买到的过渡稀有替代件：
    - 第 1 档（进阶过渡）：进攻槽带 +技能等级/点伤 + 血抗；
    - 第 2 档（超预算自动二次降级！）：若第 1 档实盘仍 > 总预算 35%（如 4D 的 +1近战项链），自动去掉昂贵 +技能等级，降级为「元素增伤/点伤 + 血抗」平价实盘件！
    """
    slot = str(entry.get("slot") or "")
    tiers = transition_tiers(entry, res_gaps, offense_profile)
    if not tiers:
        return None
    prof, is_off, mods_tier1, mods_tier2 = tiers
    slot_budget_cap = max(40.0, budget_ex * 0.35)

    def _try_live_trans(mod_list: list[str], tier_label: str) -> tuple[dict[str, Any] | None, dict[str, Any], list[str], str]:
        te = {
            "slot": slot,
            "priority": entry.get("priority", "P1高优先"),
            "rarity": "rare",
            "name": f"过渡{'输出' if is_off else '血抗'}{slot}",
            "base_type": "",
            "mods": mod_list,
        }
        pl, _, lbls = sl._build_trade2_query(te, "starter", db, smap, items_idx, max_req_level=use_lvl_cap)
        u = sl._make_direct_trade_url(base_url, league, pl)
        if cookie and "在这里填入" not in cookie:
            time.sleep(1.1)
            tl = _fetch_and_pareto_prune(
                pl, te, base_url, league, cookie, div_rate,
                rates=rates, offense_profile=prof, req_mods=req_mods, char_lvl=char_lvl, enforce_wearable_now=(use_lvl_cap > 0),
            )
            pareto = tl.get("pareto") or []
            if pareto:
                # 优先在 ≤ slot_budget_cap 内选品质最高的，绝不盲选超预算的 4D 甜点单！
                within = [x for x in pareto if float(x["price_ex"]) <= slot_budget_cap]
                chosen = dict(within[-1] if within else pareto[0])
                chosen["tier_tag"] = tier_label
                chosen["name"] = _live_item_label(chosen, f"过渡稀有{slot}", "过渡替代")
                chosen["price_source"] = tl.get("price_source") or "实时市集"
                chosen["is_keep"] = False
                chosen["is_transitional"] = True
                return chosen, pl, lbls, u
        return None, pl, lbls, u

    opt1, _, labels, url = _try_live_trans(mods_tier1, "🔄 实盘过渡替代")
    if opt1 is not None:
        if float(opt1["price_ex"]) <= slot_budget_cap:
            return opt1
        # 第 1 档过渡装实盘依然超单件预算上限（如 4D 的 +1近战项链）→ 自动二次降级到平价第 2 档！
        if mods_tier2 and mods_tier2 != mods_tier1:
            opt2, _, _, _ = _try_live_trans(mods_tier2, "🔄 平价降级过渡")
            if opt2 is not None and float(opt2["price_ex"]) < float(opt1["price_ex"]):
                return opt2
        return opt1
    elif mods_tier2 and mods_tier2 != mods_tier1:
        opt2, _, labels2, url2 = _try_live_trans(mods_tier2, "🔄 平价降级过渡")
        if opt2 is not None:
            return opt2
        labels, url = labels2, url2
        mods_tier1 = mods_tier2

    mods = mods_tier1
    st = sl._parse_mods_res_and_attrs(mods)
    prof = affix_pools.for_item(prof, entry)
    off_s, _ = _parse_offense_mods(mods, prof)
    def_s = round(min(70.0, 20.0 + (st["fire"] + st["cold"] + st["light"]) * 0.35), 1)
    est_p = 25.0 if sg != "boots" else 35.0
    req_tag = f"Lv≤{use_lvl_cap}" if use_lvl_cap > 0 else "按需筛选"
    return {
        "tier_tag": "🔄 预算过渡替代",
        "name": f"过渡稀有{slot}（替代高价 {entry.get('name')}）",
        "price_ex": est_p,
        "price_display": sl._fmt_price(est_p, div_rate),
        "quality": round(max(52.0, 26.0 + 0.50 * off_s + 0.40 * def_s), 1),
        "offense_score": off_s,
        "defense_score": def_s,
        "res": {k: round(st[k], 1) for k in ("fire", "cold", "light", "chaos")},
        "attrs": {k: round(st[k], 1) for k in ("str", "dex", "int")},
        "mods": mods,
        "live_reqs": {"req_level": min(use_lvl_cap, 58) if use_lvl_cap > 0 else 0, "req_str": 0, "req_dex": 0, "req_int": 0, "effective_factor": 1.0},
        "req_tag": req_tag,
        "wearable_lvl_ok": True,
        "summary": f"攻{int(round(off_s))}/防{int(round(def_s))} · " + ("；".join(labels[:3]) if labels else "过渡替代"),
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
    char_lvl: int = 0,
    enforce_wearable_now: bool = True,
    endgame_ele_pen: float = 0.0,
) -> tuple[list[int], float, float]:
    """
    三层目标精确多选背包动态规划（Multi-Choice Knapsack DP）：
    - 第 1 层（基础生存 + 逐件穿戴底线）：优先补平三抗缺口（超过 75% 的溢出抗性收益归零，绝不为 263% 冰抗浪费预算！），惩罚穿不上的超等级/超三维单件；
    - 第 2 层（达标后全力拉高伤害）：对进攻主力槽（武器/手套/戒指/项链/箭袋）给予高额 Δoffense_score 伤害权重，优先买高点伤/高攻速/+技能等级/高增伤；
    - 第 3 层（结余拉高上限）：剩余预算自动升级至帕累托甜点/高配档位（高 Roll 暗金、高血池、护甲转元素）。
    """
    n_slots = len(slot_bundles)
    if n_slots == 0:
        return [], 0.0, 0.0

    # 预算离散化为最多 400 个桶，保证 DP < 5ms 精确求解
    B = min(400, max(60, int(round(budget_ex))))
    step = budget_ex / float(B)

    def _to_bucket(price: float) -> int:
        if price <= 0:
            return 0
        return int(math.ceil(price / step))

    # 直接使用角色真实面板反推的终局剩余抗性扣减（不按等级猜章节！）
    target_ele_res = 75.0 + max(0.0, float(endgame_ele_pen or 0.0))
    res_gaps = {
        "fire": max(0.0, target_ele_res - float(cur_res.get("fire") or 0.0)),
        "cold": max(0.0, target_ele_res - float(cur_res.get("cold") or 0.0)),
        "light": max(0.0, target_ele_res - float(cur_res.get("light") or 0.0)),
        "chaos": max(0.0, target_chaos - float(cur_res.get("chaos") or 0.0)),
    }

    def _cand_utility(bundle: dict[str, Any], cand: dict[str, Any]) -> float:
        keep_opt = bundle["options"][0]
        if cand.get("is_keep"):
            return 0.0
        prio_s = str(bundle.get("priority") or "")
        pw = 2.1 if "P0" in prio_s else (1.35 if "P1" in prio_s else 0.90)
        is_uniq = (str(bundle.get("rarity") or "").lower() == "unique") and not cand.get("is_transitional")
        is_jewel_b = ("珠宝" in str(bundle.get("slot") or "")) or ("jewel" in str(bundle.get("slot") or "").lower())
        is_rand_uniq = evidence.random_unique(bundle.get("resolved_name"), cand.get("name"))
        is_off = _is_offense_slot(str(bundle.get("slot") or ""))
        # 只有真正绑定构筑机制、且身上尚未拥有的非珠宝 P0 核心暗金（如欧罗/索伏）才给启动加分；已拥有同款暗金升级只看真实 PoB 净提升！
        core_bonus = (18.0 if "P0" in prio_s else 6.0) if (is_uniq and not is_jewel_b and not is_rand_uniq and not bundle.get("already_owned")) else 0.0

        dq = max(2.0, float(cand["quality"]) - float(keep_opt["quality"]))
        d_off = max(0.0, float(cand.get("offense_score") or 0.0) - float(keep_opt.get("offense_score") or 0.0))
        d_def = max(0.0, float(cand.get("defense_score") or 0.0) - float(keep_opt.get("defense_score") or 0.0))

        # 第 1 层：有效抗性收益（单件封顶在全局缺口 48%+10% 以内，防止 5 个部位重复抢同一维抗性导致单抗严重溢出！）
        r_prices_dp = sl._load_live_rune_and_socket_prices()
        d_res_score = 0.0
        for rk, p_key, per_r in (("fire", "fire_rune", 14.0), ("cold", "cold_rune", 14.0), ("light", "light_rune", 14.0), ("chaos", "chaos_core", 13.0)):
            delta_r = float(cand["res"][rk]) - float(keep_opt["res"][rk])
            gap_r = res_gaps[rk]
            r_mult = min(1.5, max(0.45, float(r_prices_dp.get(p_key) or 3.0) / 14.0))
            if delta_r > 0:
                per_slot_cap = gap_r if rk == "chaos" else min(gap_r, gap_r * 0.48 + 10.0)
                eff_gain = min(delta_r, per_slot_cap)
                w_r = (0.55 if rk == "chaos" else 0.45) * (0.75 + 0.45 * r_mult)
                d_res_score += eff_gain * w_r
            elif delta_r < 0:
                cur_r = float(cur_res.get(rk) or 0.0)
                tgt_r = target_chaos if rk == "chaos" else target_ele_res
                if cur_r + delta_r < tgt_r:
                    d_res_score += max(-20.0, delta_r) * 0.40

        # 已腐化且未满孔装备无法再打孔插符文，给予合理惩罚
        corr_sk_pen = float(cand.get("corrupted_missing_sockets") or 0) * 4.5

        # 第 2 层：伤害端加权（进攻主力槽强拉高伤害，防御槽兼顾基础生存）+ 鞋子移速 & 腰带咒符栏位特殊功能高权重
        is_off = _is_offense_slot(str(bundle.get("slot") or ""), bundle.get("entry"))
        off_bonus = d_off * (1.35 if is_off else 0.35)
        def_bonus = d_def * (0.25 if is_off else 0.55)

        func_bonus = 0.0
        slot_s = str(bundle.get("slot") or "")
        if "鞋" in slot_s or "boot" in slot_s.lower():
            d_ms = float(cand.get("ms_val") or 0.0) - float(keep_opt.get("ms_val") or 0.0)
            func_bonus += d_ms * (0.85 if d_ms > 0 else 1.15)
            if float(cand.get("ms_val") or 0.0) <= 0:
                func_bonus -= 20.0  # 严防贪便宜买 0 移速鞋
        if "腰" in slot_s or "belt" in slot_s.lower():
            c_cs = int(cand.get("charm_slots") or 0)
            k_cs = int(keep_opt.get("charm_slots") or 0)
            if c_cs > 0 and k_cs > 0:
                if c_cs > k_cs:
                    func_bonus += (c_cs - k_cs) * 12.0
                elif c_cs < k_cs and not is_uniq:
                    func_bonus -= (k_cs - c_cs) * 18.0  # 防止把 2 咒符位腰带降级成 1 咒符位

        # 逐件独立穿戴门槛惩罚（超等级或单件三维远超当前面板时重扣分）
        wear_pen = 0.0
        lrq = cand.get("live_reqs") or {}
        rl = int(lrq.get("req_level") or 0)
        if enforce_wearable_now and char_lvl > 0 and rl > char_lvl:
            wear_pen += 75.0
        if cur_attr:
            for ak, rkey in (("str", "req_str"), ("dex", "req_dex"), ("int", "req_int")):
                need = int(lrq.get(rkey) or 0)
                have = float(cur_attr.get(ak) or 0.0)
                if need > 0 and have > 0 and need > have + 25.0:
                    wear_pen += min(30.0, (need - have - 25.0) * 0.6)

        # 若该候选已完成 PoB2 真引擎实算，直接以「对数乘性全局最优目标 Σ [1.15·ln(1+ΔDPS) + 0.85·ln(1+ΔEHP)]」
        # 作为主目标（数学上等价于在预算 B 内精确最大化 ∏(1+ΔDPS)^1.15 · ∏(1+ΔEHP)^0.85），不再依赖拍脑袋启发式分！
        has_pob = (cand.get("pob_net_dps_pct") is not None) or (cand.get("pob_net_ehp_pct") is not None)
        if has_pob:
            dps_r = max(-0.40, float(cand.get("pob_net_dps_pct") or 0.0) / 100.0)
            ehp_r = max(-0.40, float(cand.get("pob_net_ehp_pct") or 0.0) / 100.0)
            pob_obj = (
                math.log(max(0.25, 1.0 + dps_r)) * 100.0 * 1.15
                + math.log(max(0.25, 1.0 + ehp_r)) * 100.0 * 0.85
            )
            # 仅保留 PoB2 面板未直接体现的硬约束项（核心机制暗金启动奖励、满抗缺口补齐、移速/咒符位功能、穿戴门槛、腐化缺孔惩罚）
            return round(pob_obj + core_bonus + d_res_score * 0.65 + func_bonus * 0.70 - wear_pen - corr_sk_pen, 3)

        # 常规技能宝石（<20级）默认玩家可自备/掉落，大幅降低购买权重；仅 Lv20+（如 20/21 级）才按正常权重竞标！
        is_gem_b = (str(bundle.get("rarity") or "").lower() == "gem") or ("技能宝石" in str(bundle.get("slot") or ""))
        if is_gem_b:
            _g_blob = f"{bundle.get('resolved_name', '')} {cand.get('name', '')} {bundle.get('entry', {}).get('note', '')}"
            _m_glv = re.search(r"(?:lv|level|等级)\s*\.?\s*(\d+)|(\d+)\s*级", _g_blob, re.I)
            _gem_lv = int(_m_glv.group(1) or _m_glv.group(2) or 0) if _m_glv else int((bundle.get("entry") or {}).get("level") or 0)
            if _gem_lv < 20:
                return round(max(0.0, 2.0 - wear_pen), 3)

        # 未进 PoB2 实算的候选（如随机词缀暗金珠宝泉井之心、或无 PoB XML 兜底）：严格对齐到 PoB2 对数分同等量纲，绝不允许虚高反超实算装备！
        if is_rand_uniq:
            # 随机词缀暗金珠宝（如泉井之心）在未核对具体词条前，仅给保守后期精修分，防止吞掉前期核心装预算
            return round(max(0.0, 9.0 - wear_pen - corr_sk_pen), 3)
        trans_factor = 0.80 if cand.get("is_transitional") else 1.0
        fallback_obj = min(28.0, dq * 0.28 + off_bonus * 0.12 + def_bonus * 0.12)
        return round((fallback_obj + core_bonus + d_res_score * 0.65 + func_bonus * 0.70 - wear_pen - corr_sk_pen) * trans_factor, 3)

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
                p = float(cand.get("effective_price_ex") or cand["price_ex"])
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
        cur_b -= _to_bucket(float(slot_bundles[i - 1]["options"][j].get("effective_price_ex") or slot_bundles[i - 1]["options"][j]["price_ex"]))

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

    # 后处理三抗均衡局部置换：若某维元素抗严重溢出（> target+15%）而另一维缺口大（< target-8%），
    # 在不超预算且几乎不损 PoB 收益的前提下，优先把同部位候选换成更均衡的抗性件，减少单抗溢出与符文消耗！
    def _calc_ele_shortfall_and_overflow(idxs: list[int]) -> tuple[float, float]:
        tot = {rk: float(cur_res.get(rk) or 0.0) for rk in ("fire", "cold", "light")}
        for k, j in enumerate(idxs):
            pk = slot_bundles[k]["options"][j]
            kp = slot_bundles[k]["options"][0]
            for rk in ("fire", "cold", "light"):
                tot[rk] += float(pk["res"][rk]) - float(kp["res"][rk])
        sf = sum(max(0.0, target_ele_res - tot[rk]) for rk in ("fire", "cold", "light"))
        ov = sum(max(0.0, tot[rk] - (target_ele_res + 12.0)) for rk in ("fire", "cold", "light"))
        return sf, ov

    for _ in range(3):
        cur_sf, cur_ov = _calc_ele_shortfall_and_overflow(chosen_idxs)
        if cur_sf < 10.0 or cur_ov < 15.0:
            break
        cur_tot_p = _total_spent(chosen_idxs)
        best_swap = None
        best_gain = 0.0
        for k in range(n_slots):
            cur_j = chosen_idxs[k]
            cur_opt = slot_bundles[k]["options"][cur_j]
            cur_u = _cand_utility(slot_bundles[k], cur_opt)
            cur_p = float(cur_opt.get("effective_price_ex") or cur_opt["price_ex"])
            for alt_j, alt_opt in enumerate(slot_bundles[k]["options"]):
                if alt_j == cur_j or alt_opt.get("is_keep"):
                    continue
                alt_p = float(alt_opt.get("effective_price_ex") or alt_opt["price_ex"])
                if cur_tot_p - cur_p + alt_p > budget_ex + 1e-6:
                    continue
                alt_u = _cand_utility(slot_bundles[k], alt_opt)
                if alt_u < cur_u - 2.5:
                    continue
                trial = list(chosen_idxs)
                trial[k] = alt_j
                new_sf, new_ov = _calc_ele_shortfall_and_overflow(trial)
                impr = (cur_sf - new_sf) + (cur_ov - new_ov) * 0.45
                if impr > best_gain + 6.0:
                    best_gain = impr
                    best_swap = (k, alt_j)
        if best_swap is None:
            break
        chosen_idxs[best_swap[0]] = best_swap[1]

    # 跨槽位去重：左/右戒可能共享同一条 broad combo 查询，DP 会把同一挂单选两次；同一挂单不能买两次。
    # 保留先出现的槽位，后续冲突槽位改选同预算内、未被其他槽位占用的最高收益候选；没有合适替代则保留现穿。
    def _cand_listing_id(cand: dict[str, Any]) -> str:
        if not isinstance(cand, dict) or cand.get("is_keep"):
            return ""
        return str(cand.get("listing_id") or "").strip()

    for _dedup_round in range(n_slots):
        used: dict[str, int] = {}
        dup_id = ""
        for k, j in enumerate(chosen_idxs):
            lid = _cand_listing_id(slot_bundles[k]["options"][j])
            if not lid:
                continue
            if lid in used:
                dup_id = lid
                break
            used[lid] = k
        if not dup_id:
            break
        keep_slot = used[dup_id]
        cur_total = _total_spent(chosen_idxs)
        changed = False
        for k in range(keep_slot + 1, n_slots):
            cur_j = chosen_idxs[k]
            cur_cand = slot_bundles[k]["options"][cur_j]
            if _cand_listing_id(cur_cand) != dup_id:
                continue
            occupied = {
                _cand_listing_id(slot_bundles[kk]["options"][chosen_idxs[kk]])
                for kk in range(n_slots) if kk != k
            }
            occupied.discard("")
            old_p = float(cur_cand["price_ex"])
            best_j = 0
            best_u = 0.0
            for alt_j, alt in enumerate(slot_bundles[k]["options"]):
                if alt_j == cur_j:
                    continue
                alt_lid = _cand_listing_id(alt)
                if alt_lid and alt_lid in occupied:
                    continue
                alt_p = float(alt["price_ex"])
                if cur_total - old_p + alt_p > budget_ex + 1e-6:
                    continue
                alt_u = _cand_utility(slot_bundles[k], alt)
                if alt_u > best_u + 1e-9:
                    best_u = alt_u
                    best_j = alt_j
            chosen_idxs[k] = best_j
            cur_total = _total_spent(chosen_idxs)
            changed = True
        if not changed:
            break

    final_spent = round(_total_spent(chosen_idxs), 1)
    final_u = sum(
        _cand_utility(slot_bundles[k], slot_bundles[k]["options"][j])
        for k, j in enumerate(chosen_idxs)
    )
    return chosen_idxs, final_spent, round(max(0.0, final_u), 1)


def _cn_mods_to_pob_lines(mod_texts: list[str]) -> list[str]:
    return [line for raw in mod_texts or [] for line in affixes.parse(raw).lines]


def _apply_pob2_batch_eval_to_bundles(slot_bundles: list[dict[str, Any]]) -> dict[str, Any]:
    """
    在 MCKP 全局求解前，用本地 PoB2 无头引擎（单次 Lua VM 启动）批量计算每个部位所有候选件 vs 现穿装的
    真实 ΔDPS% 与 ΔEHP%，直接回写到每个候选的 quality，让 MCKP 做真正的全局 PoB 实算最优分配！
    """
    xml_p = P2F_ROOT / "last_pob_debug.xml"
    if not slot_bundles:
        return {"ok": False}
    try:
        xml_text = cs.reference_xml(xml_p)
        if not xml_text:
            return {"ok": False}
        scenarios: list[dict[str, str]] = []
        # 限制单批最多 50 个场景（单次 Lua VM 内仅需 ~5~7 秒），确保全部 10 部位+珠宝的所有帕累托档位都进 PoB2 实算
        for i, b in enumerate(slot_bundles):
            if b.get("entry", {}).get("is_weapon_swap"):
                continue  # Do not add alternate weapon mods to the primary group's PoB.
            opts = b.get("options") or []
            for j, opt in enumerate(opts):
                if j > 0 and len(scenarios) >= 50:
                    continue
                if affix_pools.is_heart(opt):
                    import p2f_affixes
                    pob_lines = [line for record in p2f_affixes.item_records(opt) for line in record.lines]
                else:
                    pob_lines = _cn_mods_to_pob_lines(list(opt.get("mods") or []))
                if pob_lines:
                    scenarios.append({"id": f"b{i}_o{j}", "custom_mods": "\n".join(pob_lines)})
        if not scenarios:
            return {"ok": False}
        res = evidence.batch(xml_text, scenarios, timeout_sec=45)
        if not res.get("ok"):
            return {"ok": False, "error": res.get("error")}
        batch = res.get("batch") or {}
        for i, b in enumerate(slot_bundles):
            opts = b.get("options") or []
            if not opts:
                continue
            k_res = batch.get(f"b{i}_o0") or {}
            k_dps = float(k_res.get("dps_pct") or 0.0)
            k_ehp = float(k_res.get("ehp_pct") or 0.0)
            k_life = float(k_res.get("life_delta") or 0.0)
            keep_q = float(opts[0].get("quality") or 20.0)
            for j in range(1, len(opts)):
                o_res = batch.get(f"b{i}_o{j}")
                if not o_res:
                    continue
                net_dps = round(float(o_res.get("dps_pct") or 0.0) - k_dps, 2)
                net_ehp = round(float(o_res.get("ehp_pct") or 0.0) - k_ehp, 2)
                net_life = round(float(o_res.get("life_delta") or 0.0) - k_life, 0)
                opts[j]["pob_net_dps_pct"] = net_dps
                opts[j]["pob_net_ehp_pct"] = net_ehp
                opts[j]["pob_net_life"] = net_life
                # 将 PoB2 实算 ΔDPS% + ΔEHP% 融合进 quality，使 MCKP 真正按全局实算收益选件！
                pob_delta_q = max(-18.0, min(58.0, net_dps * 1.90 + net_ehp * 1.40))
                blended_q = float(opts[j]["quality"]) * 0.45 + (keep_q + pob_delta_q) * 0.55
                opts[j]["pre_pob_quality"] = opts[j]["quality"]
                opts[j]["quality"] = round(max(10.0, min(99.0, blended_q)), 1)
        return {
            "ok": True,
            "main_skill": str(res.get("main_skill") or ""),
            "elapsed_sec": float(res.get("elapsed_sec") or 0.0),
            "base_stats": res.get("stats") or {},
            "evaluated": len(batch),
        }
    except Exception as e:
        return {"ok": False, "error": str(e)}


def _plan_bonus_socketables(
    slot_bundles: list[dict[str, Any]],
    chosen_idxs: list[int],
    constraints: dict[str, Any],
    weight_profile: dict[str, Any],
    rem_budget_ex: float,
    budget_tier: str,
) -> tuple[list[dict[str, Any]], list[str], float]:
    """
    PoE2 1.0 五类镶嵌物（普通/完美/远古/结界符文 + 灵核）空孔智能填充：
    补完抗性缺口后，按本 BD 权重蓝图与剩余预算，自动规划「武器输出孔 + 剩余防具生存孔」的最优符文/灵核，
    全部使用 PoB2 ModRunes.lua 官方精确词缀注入 PoB2 重算真实 DPS & EHP！
    """
    r_prices = sl._load_live_rune_and_socket_prices()
    sw, _ = _get_blueprint_weights(weight_profile)
    bonus_entries: list[dict[str, Any]] = []
    bonus_notes: list[str] = []
    budget_left = max(0.0, float(rem_budget_ex))
    added_cost = 0.0

    # 1. 武器输出孔（检查是否买了/穿着可插孔武器，默认规划 1~2 孔）
    wpn_sockets = 0
    for i, b in enumerate(slot_bundles):
        sl_l = str(b.get("slot") or "").lower()
        if any(k in sl_l for k in ("武器", "主手", "weapon")):
            pk = b["options"][chosen_idxs[i]]
            from p2f_augments import jewel_only
            if jewel_only(pk):
                break
            wpn_sockets = max(1, int(pk.get("max_sockets") or 2) - int(pk.get("corrupted_missing_sockets") or 0))
            break
    wpn_sockets = constraints.get("weapon_capacity", wpn_sockets)
    if wpn_sockets > 0:
        is_spell = float(sw.get("plus_spell_lv", 0.0)) >= 1.0 or float(sw.get("inc_spell", 0.0)) >= 1.0
        is_ele_atk = (not is_spell) and (float(sw.get("inc_ele_atk", 0.0)) >= 0.9 or float(sw.get("flat_fire", 0.0)) >= 1.1)
        if is_ele_atk:
            # 元素攻击武器：奇塔夸雷特的灵核 (+40% 攻击元素伤) vs 沙漠符文 (+7-11火伤)
            c_ex = float(r_prices.get("citaqualotl_core") or 31.0)
            if budget_left >= c_ex:
                cnt = min(wpn_sockets, int(budget_left // c_ex))
                if cnt >= 1:
                    cost = round(cnt * c_ex, 1)
                    bonus_entries.append({
                        "rk": "weapon_wed", "category": "SoulCore", "slot_type": "weapon",
                        "name": "奇塔夸雷特的灵核(+40%攻击元素伤)", "cnt": cnt, "unit_ex": c_ex, "cost_ex": cost,
                        "pob_line": f"{40 * cnt}% increased Elemental Damage with Attack Skills",
                    })
                    bonus_notes.append(f"武器输出孔 → 插 **{cnt} 颗 奇塔夸雷特的灵核**（+{40 * cnt}% 攻击元素伤，市价约 `{cost:g}E`）")
                    budget_left -= cost
                    added_cost += cost
            elif budget_left >= float(r_prices.get("fire_rune") or 3.0):
                u_ex = float(r_prices.get("fire_rune") or 3.0)
                cnt = min(wpn_sockets, int(budget_left // u_ex))
                if cnt >= 1:
                    cost = round(cnt * u_ex, 1)
                    bonus_entries.append({
                        "rk": "weapon_fire", "category": "Rune", "slot_type": "weapon",
                        "name": "沙漠符文(武器+7-11火伤)", "cnt": cnt, "unit_ex": u_ex, "cost_ex": cost,
                        "pob_line": f"Adds {7 * cnt} to {11 * cnt} Fire Damage to Attacks",
                    })
                    bonus_notes.append(f"武器输出孔 → 插 **{cnt} 颗 沙漠符文**（附加 {7 * cnt}-{11 * cnt} 火伤，市价约 `{cost:g}E`）")
                    budget_left -= cost
                    added_cost += cost
        elif is_spell:
            u_ex = float(r_prices.get("iron_rune") or 5.0)
            if budget_left >= u_ex:
                cnt = min(wpn_sockets, int(budget_left // u_ex))
                cost = round(cnt * u_ex, 1)
                bonus_entries.append({
                    "rk": "weapon_spell", "category": "Rune", "slot_type": "weapon",
                    "name": "钢铁符文(法杖+40%法伤)", "cnt": cnt, "unit_ex": u_ex, "cost_ex": cost,
                    "pob_line": f"{40 * cnt}% increased Spell Damage",
                })
                bonus_notes.append(f"法术武器孔 → 插 **{cnt} 颗 钢铁符文**（+{40 * cnt}% 法术伤害，市价约 `{cost:g}E`）")
                budget_left -= cost
                added_cost += cost
        else:
            u_ex = float(r_prices.get("iron_rune") or 5.0)
            if budget_left >= u_ex:
                cnt = min(wpn_sockets, int(budget_left // u_ex))
                cost = round(cnt * u_ex, 1)
                bonus_entries.append({
                    "rk": "weapon_phys", "category": "Rune", "slot_type": "weapon",
                    "name": "钢铁符文(+16%物理伤)", "cnt": cnt, "unit_ex": u_ex, "cost_ex": cost,
                    "pob_line": f"{16 * cnt}% increased Physical Damage",
                })
                bonus_notes.append(f"物理武器孔 → 插 **{cnt} 颗 钢铁符文**（+{16 * cnt}% 物理伤害，市价约 `{cost:g}E`）")
                budget_left -= cost
                added_cost += cost

    # 2. 剩余防具空孔（全身防具常规共 6 孔，扣除补抗已用孔数）
    res_sockets_used = int(constraints.get("rune_sockets_needed") or 0)
    spare_armour_sockets = max(0, constraints.get("armour_capacity", 6) - res_sockets_used)
    if spare_armour_sockets > 0 and budget_left >= 5.0:
        wants_life = float(sw.get("life", 1.0)) >= 0.8
        wants_a2e = float(sw.get("armour_to_ele", 0.0)) >= 1.0
        # 2a) 高预算血甲护甲转元素流：头/鞋优先插海幽夏/扎拉迪灵核 (+40% 护甲作用于冰/电伤)
        if wants_a2e and budget_tier == "endgame":
            for nm_c, pk_c, el_en, sl_cn in (
                ("海幽夏的耐热灵核(头盔+40%护甲转冰)", "hayoxi_core", "Cold", "头盔"),
                ("扎拉迪的绝缘灵核(鞋子+40%护甲转电)", "zalatl_core", "Lightning", "鞋子"),
            ):
                u_ex = float(r_prices.get(pk_c) or 50.0)
                if spare_armour_sockets > 0 and budget_left >= u_ex:
                    bonus_entries.append({
                        "rk": f"a2e_{el_en.lower()}", "category": "SoulCore", "slot_type": "armour",
                        "name": nm_c, "cnt": 1, "unit_ex": u_ex, "cost_ex": u_ex,
                        "pob_line": f"+40% of Armour also applies to {el_en} Damage",
                    })
                    bonus_notes.append(f"{sl_cn}空孔 → 插 **1 颗 {nm_c}**（市价约 `{u_ex:g}E`）")
                    spare_armour_sockets -= 1
                    budget_left -= u_ex
                    added_cost += u_ex

        # 2b) 胸甲空孔优先插 佳华尼的灵核 (+5% 最大生命)，其余防具空孔插 身躯符文 (+60 最大生命) 或 钢铁符文 (+16% 护甲/护盾)
        if wants_life:
            jq_ex = float(r_prices.get("jiquani_core") or 21.5)
            if spare_armour_sockets > 0 and budget_left >= jq_ex:
                bonus_entries.append({
                    "rk": "chest_life_pct", "category": "SoulCore", "slot_type": "armour",
                    "name": "佳华尼的灵核(胸甲+5%最大生命)", "cnt": 1, "unit_ex": jq_ex, "cost_ex": jq_ex,
                    "pob_line": "5% increased maximum Life",
                })
                bonus_notes.append(f"胸甲空孔 → 插 **1 颗 佳华尼的灵核**（+5% 最大生命，市价约 `{jq_ex:g}E`）")
                spare_armour_sockets -= 1
                budget_left -= jq_ex
                added_cost += jq_ex
            bd_ex = float(r_prices.get("body_rune") or 10.0)
            if spare_armour_sockets > 0 and budget_left >= bd_ex:
                cnt = min(spare_armour_sockets, int(budget_left // bd_ex))
                if cnt >= 1:
                    cost = round(cnt * bd_ex, 1)
                    bonus_entries.append({
                        "rk": "armour_life_flat", "category": "Rune", "slot_type": "armour",
                        "name": "身躯符文(+60最大生命)", "cnt": cnt, "unit_ex": bd_ex, "cost_ex": cost,
                        "pob_line": f"+{60 * cnt} to maximum Life",
                    })
                    bonus_notes.append(f"剩余防具空孔 → 插 **{cnt} 颗 身躯符文**（共 +{60 * cnt} 最大生命，市价约 `{cost:g}E`）")
                    budget_left -= cost
                    added_cost += cost
        else:
            ir_ex = float(r_prices.get("iron_rune") or 5.0)
            if spare_armour_sockets > 0 and budget_left >= ir_ex:
                cnt = min(spare_armour_sockets, int(budget_left // ir_ex))
                if cnt >= 1:
                    cost = round(cnt * ir_ex, 1)
                    bonus_entries.append({
                        "rk": "armour_def_pct", "category": "Rune", "slot_type": "armour",
                        "name": "钢铁符文(+16%护甲/闪避/护盾)", "cnt": cnt, "unit_ex": ir_ex, "cost_ex": cost,
                        "pob_line": f"{16 * cnt}% increased Armour, Evasion and Energy Shield",
                    })
                    bonus_notes.append(f"剩余防具空孔 → 插 **{cnt} 颗 钢铁符文**（+{16 * cnt}% 全局防御，市价约 `{cost:g}E`）")
                    budget_left -= cost
                    added_cost += cost

    return bonus_entries, bonus_notes, round(added_cost, 1)


def _evaluate_full_plan_with_pob2(
    slot_bundles: list[dict[str, Any]],
    chosen_idxs: list[int],
    rune_entries: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """MCKP 选定整套采购方案后，将所有入选新装备 + 规划插入的符文/灵核 vs 对应现穿装备合并跑一次 PoB2 全局总面板实算！"""
    xml_p = P2F_ROOT / "last_pob_debug.xml"
    if not slot_bundles:
        return {"ok": False}
    try:
        xml_text = cs.reference_xml(xml_p)
        if not xml_text:
            return {"ok": False}
        worn_lines: list[str] = []
        bought_lines: list[str] = []
        bought_cnt = 0
        for i, b in enumerate(slot_bundles):
            j = chosen_idxs[i]
            if j == 0:
                continue
            bought_cnt += 1
            worn_lines.extend(_cn_mods_to_pob_lines(list((b["options"][0].get("mods") or []))))
            bought_lines.extend(_cn_mods_to_pob_lines(list((b["options"][j].get("mods") or []))))
        # 注入换装后插槽里的全部抗性符文 / 灵核，让 PoB2 重算真实的满抗 EHP 与最大承伤！
        rune_cnt_total = 0
        for re_it in (rune_entries or []):
            pl = str(re_it.get("pob_line") or "").strip()
            if pl:
                bought_lines.append(pl)
                rune_cnt_total += int(re_it.get("cnt") or 0)
        if bought_cnt == 0 or not bought_lines:
            return {"ok": False}
        scenarios = [{"id": "bought_all", "custom_mods": "\n".join(bought_lines)}]
        if worn_lines:
            scenarios.append({"id": "worn_all", "custom_mods": "\n".join(worn_lines)})
        res = evidence.batch(xml_text, scenarios, timeout_sec=35)
        if not res.get("ok"):
            return {"ok": False}
        batch = res.get("batch") or {}
        ba = batch.get("bought_all") or {}
        wa_s = batch.get("worn_all") or {}
        b_dps = float(wa_s.get("dps_after") or ba.get("dps_before") or 0.0)
        a_dps = float(ba.get("dps_after") or 0.0)
        b_ehp = float(wa_s.get("ehp_after") or ba.get("ehp_before") or 0.0)
        a_ehp = float(ba.get("ehp_after") or 0.0)
        b_life = float((wa_s.get("stats") or res.get("stats") or {}).get("Life") or 0.0)
        a_life = float((ba.get("stats") or {}).get("Life") or 0.0)
        dps_pct = round(((a_dps - b_dps) / b_dps) * 100.0, 2) if b_dps > 1.0 else 0.0
        ehp_pct = round(((a_ehp - b_ehp) / b_ehp) * 100.0, 2) if b_ehp > 1.0 else 0.0
        return {
            "ok": True,
            "main_skill": str(res.get("main_skill") or ""),
            "bought_cnt": bought_cnt,
            "rune_cnt_total": rune_cnt_total,
            "dps_before": round(b_dps, 1),
            "dps_after": round(a_dps, 1),
            "dps_pct": dps_pct,
            "ehp_before": round(b_ehp, 1),
            "ehp_after": round(a_ehp, 1),
            "ehp_pct": ehp_pct,
            "life_before": round(b_life, 0),
            "life_after": round(a_life, 0),
            "life_delta": round(a_life - b_life, 0),
            "elapsed_sec": float(res.get("elapsed_sec") or 0.0),
        }
    except Exception:
        return {"ok": False}


def _build_gem_investment_markdown(rem_ex: float, div_rate: float) -> list[str]:
    """
    根据导入 PoB 的技能组（辅助数 = 需要的孔数），按国服实盘工匠石/棱镜单价估算「开孔 + 打品质」投入，
    作为独立模块显示（不占市集请求）。注意：消耗件数为估算假设（每提升一档孔数消耗 1 颗对应档工匠石），以游戏内为准。
    """
    xml_p = P2F_ROOT / "last_pob_debug.xml"
    intel_p = P2V_ROOT / "market_intelligence.json"
    if (cs.WG_TARGET.get() is None and not xml_p.exists()) or not intel_p.exists():
        return []
    import p2f_build_importer as _bi
    b = cs.WG_TARGET.get() or getattr(_bi, "_LAST_PARSED_BUILD", None)
    if not isinstance(b, dict):
        b = _bi._parse_pob_xml(xml_p.read_text(encoding="utf-8", errors="replace"), None)
    groups = [g for g in (b.get("skill_groups") or []) if isinstance(g, dict)]
    mats = (json.loads(intel_p.read_text(encoding="utf-8")).get("crafting_materials_ex") or {})
    p_lesser = float(mats.get("低等工匠石") or 0.0)
    p_norm = float(mats.get("工匠石") or 0.0)
    p_greater = float(mats.get("高等工匠石") or 0.0)
    p_perfect = float(mats.get("完美工匠石") or 0.0)
    p_prism = float(mats.get("宝石匠的棱镜") or 0.0)
    if not (p_lesser or p_greater or p_perfect):
        return []

    rows = []
    for g in groups:
        gems = [x for x in (g.get("gems") or []) if isinstance(x, dict) and x.get("enabled", True)]
        if len(gems) < 3:
            continue
        supports = len(gems) - 1
        rows.append((supports, str(gems[0].get("name") or ""), gems))
    rows.sort(key=lambda x: -x[0])
    rows = rows[:3]
    if not rows:
        return []

    def _socket_cost(supports: int) -> tuple[float, str]:
        cost = 0.0
        steps = []
        if supports >= 4:
            cost += p_lesser
            steps.append(f"低等×1 {p_lesser:g}E")
        if supports >= 5:
            cost += p_greater
            steps.append(f"高等×1 {p_greater:g}E")
        if supports >= 6:
            cost += p_perfect
            steps.append(f"完美×1 {p_perfect:g}E")
        return cost, " + ".join(steps) or "无需额外开孔"

    lines = ["### 💎 技能宝石开孔 / 品质投入估算（国服实盘工匠石盘口价，估算值）"]
    lines.append(f"- 盘口：`低等工匠石 {p_lesser:g}E` / `高等工匠石 {p_greater:g}E` / `完美工匠石 {p_perfect:g}E` / `宝石匠的棱镜 {p_prism:g}E`（1 颗，打品质所需件数以游戏内为准）")
    total = 0.0
    for sup, main, gems in rows:
        c, detail = _socket_cost(sup)
        total += c
        lines.append(f"- **{main}** 组（{sup} 个辅助）：开孔约 `{sl._fmt_price(c, div_rate)}`（{detail}）")
    lines.append(f"- **三组合计约** `{sl._fmt_price(total, div_rate)}`；当前预算结余 `{sl._fmt_price(rem_ex, div_rate)}` → " + ("结余足够覆盖，建议预留" if rem_ex >= total else "**结余不足**，建议优先给主输出组开孔，其余后补"))
    return lines


def _norm_gear_text(text: str) -> str:
    t = str(text or "")
    t = re.sub(r"\s+", "", t)
    t = t.replace("（", "(").replace("）", ")")
    t = t.replace("「", "[").replace("」", "]")
    return t.lower()


def _split_gear_display(display: str) -> dict[str, str]:
    """拆出角色档案/清单显示名中的底材与装备名（兼容 WeGame 与实盘两种格式）。"""
    raw = str(display or "").strip()
    s = re.sub(r"\s*·\s*.*$", "", raw).strip()
    m = re.search(r"^(.*?)「(.+?)」", s)
    if m:
        return {"display": raw, "base": m.group(1).strip(), "name": m.group(2).strip(), "rarity": "rare"}
    m = re.match(r"^(.*?)\s*[（(]([^）)]+)[）)]\s*$", s)
    if m:
        return {"display": raw, "name": m.group(1).strip(), "base": m.group(2).strip(), "rarity": "unknown"}
    return {"display": raw, "name": s, "base": "", "rarity": "unknown"}


def _plan_item_identity(item: dict[str, Any]) -> dict[str, str]:
    display = str(item.get("live_display_name") or item.get("display_name") or item.get("name") or "").strip()
    info = _split_gear_display(display)
    name = str(item.get("live_item_name") or "").strip() or info.get("name") or ""
    base = str(item.get("live_base_type") or item.get("base") or "").strip() or info.get("base") or ""
    rarity = str(item.get("rarity") or "").strip().lower()
    if rarity not in ("rare", "unique"):
        rarity = "rare" if (info.get("rarity") == "rare" or (base and name and "「" in display)) else "unique"
    return {"display": display, "name": name, "base": base, "rarity": rarity}


def _parse_price_ex_text(text: str, div_rate: float, chaos_rate: float = 2.0) -> float:
    s = str(text or "")
    m = re.search(r"\(\s*(\d+(?:\.\d+)?)\s*E\s*\)", s, re.I)
    if m:
        return float(m.group(1))
    m = re.search(r"(\d+(?:\.\d+)?)\s*D\b", s, re.I)
    if m:
        return round(float(m.group(1)) * div_rate, 1)
    m = re.search(r"(\d+(?:\.\d+)?)\s*C\b", s, re.I)
    if m:
        return round(float(m.group(1)) * chaos_rate, 1)
    m = re.search(r"(\d+(?:\.\d+)?)\s*E\b", s, re.I)
    if m:
        return float(m.group(1))
    return 0.0


def _load_last_report_plan_items(div_rate: float, chaos_rate: float = 2.0) -> list[dict[str, Any]]:
    """首次启用已购抵扣时，从上一份购物清单表格恢复待购项，兼容旧版本没有状态文件的情况。"""
    try:
        text = sl.LAST_SHOPPING_MD_PATH.read_text(encoding="utf-8")
    except Exception:
        return []
    out: list[dict[str, Any]] = []
    for line in text.splitlines():
        if not line.lstrip().startswith("| #"):
            continue
        cells = [c.strip() for c in line.strip().strip("|").split("|")]
        if len(cells) < 8:
            continue
        slot = cells[1]
        item_cell = cells[2]
        price_cell = cells[6]
        m = re.match(r"\*\*(.+?)\*\*", item_cell)
        display = m.group(1).strip() if m else item_cell.split("·")[0].strip()
        info = _split_gear_display(display)
        price_ex = _parse_price_ex_text(price_cell, div_rate, chaos_rate)
        price_display = re.sub(r"\*\*", "", price_cell).split("(")[0].strip() or price_cell
        out.append({
            "slot": slot,
            "display_name": info.get("display") or display,
            "name": info.get("name") or display,
            "base": info.get("base") or "",
            "rarity": "rare" if "「" in display else "unique",
            "price_ex": price_ex,
            "price_display": price_display,
            "source": "last_report",
        })
    return out


def _load_purchase_state(div_rate: float, chaos_rate: float = 2.0) -> dict[str, Any]:
    empty = {"tracked_items": [], "purchased_items": []}
    try:
        if PURCHASE_STATE_FILE.exists():
            data = json.loads(PURCHASE_STATE_FILE.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                data.setdefault("tracked_items", [])
                data.setdefault("purchased_items", [])
                return data
    except Exception:
        pass
    return {**empty, "tracked_items": _load_last_report_plan_items(div_rate, chaos_rate), "bootstrapped_from": "last_shopping_list"}


def _save_purchase_state(state: dict[str, Any]) -> None:
    try:
        tmp = PURCHASE_STATE_FILE.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(PURCHASE_STATE_FILE)
    except Exception:
        pass


def _slot_match_key(slot_text: str) -> str:
    s = re.sub(r"\s+", "", ws.canonical(str(slot_text or "")).lower())
    if "武器组2" in s or "武器套ii" in s:
        return "swap2_off" if ("副" in s or "off" in s) else "swap2_main"
    if "武器组3" in s or "武器套iii" in s:
        return "swap3_off" if ("副" in s or "off" in s) else "swap3_main"
    if "珠宝" in s or "jewel" in s or "宝石孔" in s:
        return "jewel"
    if "左戒" in s or "leftring" in s:
        return "left_ring"
    if "右戒" in s or "rightring" in s:
        return "right_ring"
    if "戒指" in s or "ring" in s:
        return "ring"
    if "项链" in s or "amulet" in s:
        return "amulet"
    if "腰带" in s or "belt" in s:
        return "belt"
    if "头盔" in s or "helm" in s or "helmet" in s:
        return "helmet"
    if "胸甲" in s or "胸" in s or "chest" in s or "body" in s:
        return "chest"
    if "手套" in s or "glove" in s:
        return "gloves"
    if "鞋" in s or "靴" in s or "boot" in s:
        return "boots"
    if "副手" in s or "offhand" in s or "shield" in s:
        return "offhand"
    if "主手" in s or "weapon" in s:
        return "main_hand"
    if "药剂" in s or "咒符" in s or "flask" in s:
        return "flask"
    return s


def _mod_signature(mods: list[Any] | None) -> set[str]:
    """把词缀归一为可比签名（保留数值），用于识别同款暗金是否真的是同一 roll/同一挂单。"""
    out: set[str] = set()
    for raw in mods or []:
        t = re.sub(r"^\[[^\]]+\]\s*", "", str(raw or "")).strip()
        if not t:
            continue
        if t.startswith(("符文", "rune:")):
            continue
        if "羁绊" in t or t.lower().startswith("bonded"):
            continue
        if "镶嵌宝石" in t:
            continue
        t = t.lower()
        t = t.replace("（", "(").replace("）", ")").replace("；", ";").replace("，", ",")
        t = re.sub(r"\s+", " ", t).strip()
        out.add(t)
    return out


def _iter_current_gear(my_char: dict[str, Any]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for slot, it in (my_char.get("slots") or {}).items():
        if not isinstance(it, dict):
            continue
        nm = str(it.get("name") or "")
        if not nm:
            continue
        info = _split_gear_display(nm)
        out.append({
            "slot": str(slot or ""),
            "name": nm,
            "name_key": _norm_gear_text(info.get("name") or ""),
            "base_key": _norm_gear_text(info.get("base") or ""),
            "rarity": str(it.get("rarity") or ""),
            "slot_key": _slot_match_key(str(slot or "")),
            "mods": list(it.get("mods") or []),
        })
    return out


def _match_plan_item_to_gear(plan_item: dict[str, Any], gear_items: list[dict[str, Any]]) -> dict[str, Any] | None:
    p = _plan_item_identity(plan_item)
    pname = _norm_gear_text(p.get("name") or "")
    pbase = _norm_gear_text(p.get("base") or "")
    pdisp = _norm_gear_text(p.get("display") or "")
    pslot = _slot_match_key(str(plan_item.get("slot") or ""))
    pmods = _mod_signature(plan_item.get("mods") or [])
    for g in gear_items:
        gslot = g.get("slot_key") or _slot_match_key(str(g.get("slot") or ""))
        if pslot and gslot and pslot != gslot:
            # 通用「戒指」可匹配左/右戒；其余部位（含珠宝/左右戒/主副手/武器组）必须一致。
            if not ({pslot, gslot} <= {"ring", "left_ring", "right_ring"}):
                continue
        gdisp = _norm_gear_text(g.get("name") or "")
        gname = g.get("name_key") or ""
        gbase = g.get("base_key") or ""
        gmods = _mod_signature(g.get("mods") or [])
        mods_ok = True
        if pmods and gmods:
            overlap = len(pmods & gmods) / max(1, len(pmods))
            mods_ok = overlap >= 0.90
        if not mods_ok:
            continue
        if p.get("rarity") == "unique":
            if pname and pname in gdisp:
                return g
            if pdisp and len(pdisp) >= 4 and pdisp in gdisp:
                return g
            continue
        if pname and pbase:
            if pname in gdisp and pbase in gdisp:
                return g
            if pname and gname and pname in gname and pbase and gbase and pbase in gbase:
                return g
        elif pdisp and len(pdisp) >= 4 and pdisp in gdisp:
            return g
    return None


def _tracked_item_key(item: dict[str, Any]) -> tuple[str, str, str]:
    lid = str(item.get("listing_id") or "").strip()
    if lid:
        return (str(item.get("slot") or ""), "lid:" + lid, "")
    p = _plan_item_identity(item)
    return (
        str(item.get("slot") or ""),
        _norm_gear_text(p.get("base") or ""),
        _norm_gear_text(p.get("name") or ""),
    )


def _prepare_purchase_deduction(
    my_char: dict[str, Any],
    requested_budget_ex: float,
    build_name: str,
    budget_mode: str = "total",
    reset_purchases: bool = False,
    div_rate: float = 1.0,
    chaos_rate: float = 2.0,
) -> dict[str, Any]:
    """对照当前穿戴与上次清单：识别已购件、累计抵扣预算、锁定已购部位。"""
    state = {"tracked_items": [], "purchased_items": []} if reset_purchases else _load_purchase_state(div_rate, chaos_rate)
    gear = _iter_current_gear(my_char)
    prior_purchased = list(state.get("purchased_items") or [])
    tracked = list(state.get("tracked_items") or [])
    newly: list[dict[str, Any]] = []
    remaining_tracked: list[dict[str, Any]] = []
    for item in tracked:
        g = _match_plan_item_to_gear(item, gear)
        if g:
            rec = dict(item)
            rec["current_slot"] = g.get("slot") or ""
            rec["current_name"] = g.get("name") or ""
            rec["worn"] = True
            rec["detected_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
            newly.append(rec)
        else:
            remaining_tracked.append(item)

    purchased: list[dict[str, Any]] = []
    seen_purchased: set[tuple[str, str, str]] = set()
    for item in prior_purchased:
        rec = dict(item)
        g = _match_plan_item_to_gear(rec, gear)
        rec["worn"] = bool(g)
        if g:
            rec["current_slot"] = g.get("slot") or ""
            rec["current_name"] = g.get("name") or ""
        key = _tracked_item_key(rec)
        if key not in seen_purchased:
            seen_purchased.add(key)
            purchased.append(rec)
    for item in newly:
        key = _tracked_item_key(item)
        if key in seen_purchased:
            continue
        seen_purchased.add(key)
        purchased.append(item)

    spent_ex = round(sum(float(x.get("price_ex") or 0.0) for x in purchased), 1)
    if str(budget_mode or "total").lower() == "remaining":
        available_ex = round(max(0.0, float(requested_budget_ex)), 1)
        deducted_ex = 0.0
    else:
        available_ex = round(max(0.0, float(requested_budget_ex) - spent_ex), 1)
        deducted_ex = spent_ex

    # 只有当前仍穿在身上的已购件才锁定对应部位；历史已购但仍未穿戴的只抵扣预算，不锁槽位。
    locked_slots: set[str] = set()
    for item in purchased:
        if item.get("worn"):
            if item.get("current_slot"):
                locked_slots.add(str(item["current_slot"]))
            if item.get("slot"):
                locked_slots.add(str(item["slot"]))

    return {
        "mode": "remaining" if str(budget_mode or "total").lower() == "remaining" else "total",
        "requested_budget_ex": round(float(requested_budget_ex), 1),
        "available_budget_ex": available_ex,
        "deducted_ex": deducted_ex,
        "spent_total_ex": spent_ex,
        "purchased_items": purchased,
        "newly_purchased": newly,
        "remaining_tracked": remaining_tracked,
        "locked_slots": locked_slots,
        "bootstrapped_from": state.get("bootstrapped_from") or "",
        "reset_purchases": bool(reset_purchases),
        "build_name": build_name,
    }


def _norm_build_name(text: str) -> str:
    return re.sub(r"[\s（）()·\-—_:：/\\]+", "", str(text or "")).lower()


def _parse_md_links(cell: str) -> tuple[str, str]:
    s = str(cell or "")
    m_exact = re.search(r"\[🎯 精准直达\]\((https?://[^)]+)\)", s)
    m_trade = re.search(r"\[(?:同类|🛒 前往采购|🛒 查看市集)\]\((https?://[^)]+)\)", s)
    return (m_exact.group(1) if m_exact else "", m_trade.group(1) if m_trade else "")


def _load_full_plan_snapshot(div_rate: float, chaos_rate: float = 2.0) -> dict[str, Any]:
    """解析 last_full_plan.md，得到上一份“完整市场比价方案”的可复用行（快速重算缓存）。"""
    try:
        text = FULL_PLAN_MD_PATH.read_text(encoding="utf-8")
    except Exception:
        return {}
    lines = text.splitlines()
    build_name = ""
    total_budget_ex = 0.0
    equipment_spend_ex = 0.0
    socket_cost_ex = 0.0
    rune_cost_ex = 0.0
    buy_items: list[dict[str, Any]] = []
    keep_items: list[dict[str, Any]] = []
    for line in lines:
        if line.startswith("### 🏆"):
            m = re.match(r"^### 🏆\s*(.*?)\s*·\s*预算内", line)
            if m:
                build_name = m.group(1).strip()
            continue
        if ("总预算" in line) and ("已购" in line or "设定总预算" in line):
            m = re.search(r"总预算\*\*：\*\*([^*]+)\*\*", line)
            if m and not total_budget_ex:
                total_budget_ex = _parse_price_ex_text(m.group(1), div_rate, chaos_rate)
        if "落地实花" in line:
            m_eq = re.search(r"装备\s*`([^`]+)`", line)
            m_sk = re.search(r"装备打孔\s*`([^`]+)`", line)
            m_rn = re.search(r"符文/灵核\s*`([^`]+)`", line)
            if m_eq:
                equipment_spend_ex = _parse_price_ex_text(m_eq.group(1), div_rate, chaos_rate)
            if m_sk:
                socket_cost_ex = _parse_price_ex_text(m_sk.group(1), div_rate, chaos_rate)
            if m_rn:
                rune_cost_ex = _parse_price_ex_text(m_rn.group(1), div_rate, chaos_rate)
            continue
        if not line.startswith("|"):
            continue
        cells = [c.strip() for c in line.strip().strip("|").split("|")]
        if len(cells) < 8:
            continue
        if cells[0].startswith("#"):
            m_pri = re.search(r"\(([^)]+)\)", cells[0])
            priority = m_pri.group(1).strip() if m_pri else "P1"
            item_cell = cells[2]
            m_item = re.match(r"^\*\*(.+?)\*\*\s*·\s*(.*)$", item_cell)
            if m_item:
                name, summary = m_item.group(1).strip(), m_item.group(2).strip()
            else:
                m_item = re.match(r"^\*\*(.+?)\*\*$", item_cell)
                name = m_item.group(1).strip() if m_item else item_cell.strip()
                summary = ""
            exact, trade = _parse_md_links(cells[7])
            price_cell = cells[6]
            price_display = re.sub(r"\*\*", "", price_cell).split("(")[0].strip() or price_cell
            price_ex = _parse_price_ex_text(price_cell, div_rate, chaos_rate)
            buy_items.append({
                "slot": cells[1],
                "priority": priority,
                "name": name,
                "display_name": name,
                "summary": summary,
                "req_tag": cells[3],
                "tier_tag": cells[4],
                "gain": cells[5],
                "price_ex": price_ex,
                "price_display": price_display,
                "price_cell": price_cell,
                "price_source": "",
                "exact_trade_url": exact,
                "trade_url": trade,
                "link_cell": cells[7],
                "rarity": "rare" if "「" in name else "unique",
                "order": len(buy_items) + 1,
            })
        elif cells[0] == "保留":
            exact, trade = _parse_md_links(cells[7])
            keep_items.append({
                "slot": cells[1],
                "summary": cells[2],
                "status": cells[4],
                "exact_trade_url": exact,
                "trade_url": trade,
                "link_cell": cells[7],
            })
    if not buy_items:
        return {}
    return {
        "build_name": build_name,
        "total_budget_ex": total_budget_ex,
        "equipment_spend_ex": equipment_spend_ex,
        "socket_cost_ex": socket_cost_ex,
        "rune_cost_ex": rune_cost_ex,
        "buy_items": buy_items,
        "keep_items": keep_items,
        "generated_at": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(FULL_PLAN_MD_PATH.stat().st_mtime)),
        "mtime": FULL_PLAN_MD_PATH.stat().st_mtime,
    }


def _can_fast_replan(
    snapshot: dict[str, Any],
    refresh_mode: str,
    purchase_deduction: dict[str, Any],
    requested_budget_ex: float,
    build_name: str,
    budget_mode: str,
    reset_purchases: bool,
) -> bool:
    mode = str(refresh_mode or "auto").lower()
    if not snapshot or not snapshot.get("buy_items") or mode == "full":
        return False
    if reset_purchases:
        return False
    is_remaining_mode = str(budget_mode or "total").lower() == "remaining"
    if mode == "fast":
        if build_name and snapshot.get("build_name"):
            a, b = _norm_build_name(build_name), _norm_build_name(snapshot.get("build_name") or "")
            if a and b and a not in b and b not in a:
                return False
        return True
    # auto：只有存在已购件、预算未改、方案较新且同一 BD 时，复用上轮完整方案（不重新查市集）。
    if not (purchase_deduction.get("purchased_items") or []):
        return False
    if not is_remaining_mode:
        if abs(float(snapshot.get("total_budget_ex") or 0.0) - float(requested_budget_ex)) > max(2.0, float(requested_budget_ex) * 0.01):
            return False
    if time.time() - float(snapshot.get("mtime") or 0.0) > 7200:
        return False
    if build_name and snapshot.get("build_name"):
        a, b = _norm_build_name(build_name), _norm_build_name(snapshot.get("build_name") or "")
        if a and b and a not in b and b not in a:
            return False
    return True


def _verify_fast_plan_listings(
    items: list[dict[str, Any]],
    base_url: str,
    league: str,
    cookie: str,
    div_rate: float,
    chaos_rate: float = 2.0,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]], dict[str, int]]:
    """快速重算专用：只逐条校验上轮已选挂单是否还在售，不做全量搜索。

    返回 (仍然保留的条目, 已售/下架条目, 未校验条目, 统计)。
    校验使用上一轮精准直达链接里的 q（卖家账号 + 精确价格 + 词缀/类型），
    搜索到挂单后再 fetch 核对装备名/底材；没有精准链接的预估档只标记未校验、不误删。
    """
    kept: list[dict[str, Any]] = []
    sold: list[dict[str, Any]] = []
    unverified: list[dict[str, Any]] = []
    summary = {"total": len(items or []), "checked": 0, "available": 0, "sold": 0, "unverified": 0}
    can_check = bool(cookie) and "在这里填入" not in cookie and bool(base_url) and bool(league)
    op = urllib.request.build_opener(urllib.request.ProxyHandler({})) if can_check else None
    headers = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
        "Accept": "application/json",
        "Content-Type": "application/json; charset=utf-8",
        "Referer": f"{base_url}/trade2/search/poe2",
        "Cookie": cookie,
    } if can_check else {}
    search_url = f"{base_url}/api/trade2/search/poe2/{urllib.parse.quote(league)}" if can_check else ""

    for idx, item in enumerate(items or []):
        exact = str(item.get("exact_trade_url") or "").strip()
        if not exact:
            rec = dict(item)
            rec["verify_status"] = "unverified"
            rec["verify_note"] = "无精准挂单链接（预估档/仅同类搜索），未校验具体挂单"
            unverified.append(rec)
            kept.append(rec)
            summary["unverified"] += 1
            continue
        if not can_check or op is None:
            rec = dict(item)
            rec["verify_status"] = "unverified"
            rec["verify_note"] = "未配置市集 Cookie/配置，无法校验挂单"
            unverified.append(rec)
            kept.append(rec)
            summary["unverified"] += 1
            continue
        try:
            q_raw = urllib.parse.parse_qs(urllib.parse.urlparse(exact).query).get("q", [""])[0]
            q = json.loads(q_raw)
        except Exception:
            rec = dict(item)
            rec["verify_status"] = "unverified"
            rec["verify_note"] = "精准链接无法解析，未校验挂单"
            unverified.append(rec)
            kept.append(rec)
            summary["unverified"] += 1
            continue

        summary["checked"] += 1
        try:
            sdata = _trade2_http_json(op, search_url, headers, body=q, max_retries=2)
            if not isinstance(sdata, dict):
                raise RuntimeError("search failed")
            if int(sdata.get("total") or 0) <= 0:
                rec = dict(item)
                rec["verify_status"] = "sold"
                rec["verify_note"] = "精准挂单已不在市集（已售/下架/改价）"
                sold.append(rec)
                summary["sold"] += 1
                continue
            ids = list(sdata.get("result") or [])[:3]
            if not ids:
                rec = dict(item)
                rec["verify_status"] = "sold"
                rec["verify_note"] = "精准挂单已不在市集（已售/下架/改价）"
                sold.append(rec)
                summary["sold"] += 1
                continue
            if idx > 0:
                time.sleep(0.25)
            fetch_url = f"{base_url}/api/trade2/fetch/{','.join(ids)}?query={urllib.parse.quote(str(sdata.get('id') or ''))}&realm=poe2"
            fdata = _trade2_http_json(op, fetch_url, headers, body=None, max_retries=2)
            if not isinstance(fdata, dict):
                raise RuntimeError("fetch failed")
            matched = False
            for row in fdata.get("result") or []:
                io = row.get("item") or {}
                nm = _strip_cn_markup(io.get("name") or "")
                base = _strip_cn_markup(io.get("baseType") or io.get("typeLine") or "")
                type_line = _strip_cn_markup(io.get("typeLine") or base)
                rarity = str(io.get("rarity") or "").lower()
                if _plan_item_identity(item).get("rarity") == "rare":
                    disp = f"{type_line or base}「{nm}」" if nm else (type_line or base)
                else:
                    disp = nm or type_line or base
                if _match_plan_item_to_gear(item, [{"slot": "", "name": disp, "rarity": rarity}]):
                    matched = True
                    break
            if matched:
                rec = dict(item)
                rec["verify_status"] = "available"
                rec["verify_note"] = "精准挂单仍在售"
                kept.append(rec)
                summary["available"] += 1
            else:
                rec = dict(item)
                rec["verify_status"] = "sold"
                rec["verify_note"] = "同卖家/同价位挂单已不是原装备（疑似售出/改价）"
                sold.append(rec)
                summary["sold"] += 1
        except Exception:
            rec = dict(item)
            rec["verify_status"] = "unverified"
            rec["verify_note"] = "校验请求失败（限速/网络），未确认挂单状态"
            unverified.append(rec)
            kept.append(rec)
            summary["unverified"] += 1

    return kept, sold, unverified, summary


def _run_fast_replan(
    snapshot: dict[str, Any],
    purchase_deduction: dict[str, Any],
    requested_budget_ex: float,
    build_name: str,
    div_rate: float,
    base_url: str = "",
    league: str = "",
    cookie: str = "",
) -> dict[str, Any]:
    """快速重算：不再全量查市集，沿用上一份完整方案的挂单，只处理已购抵扣/锁定/预算裁剪。"""
    available_ex = round(float(purchase_deduction.get("available_budget_ex") or 0.0), 1)
    purchased_items = list(purchase_deduction.get("purchased_items") or [])
    deducted_ex = float(purchase_deduction.get("deducted_ex") or 0.0)
    is_remaining_mode = str(purchase_deduction.get("mode") or "") == "remaining"
    purchased_slots: set[str] = set()
    purchased_keys: set[tuple[str, str, str]] = set()
    for p in purchased_items:
        for k in ("slot", "current_slot"):
            if p.get(k):
                purchased_slots.add(str(p[k]))
        purchased_keys.add(_tracked_item_key(p))

    remaining: list[dict[str, Any]] = []
    for it in snapshot.get("buy_items") or []:
        if str(it.get("slot") or "") in purchased_slots:
            continue
        if _tracked_item_key(it) in purchased_keys:
            continue
        remaining.append(dict(it))

    remaining, sold_items, unverified_items, listing_check = _verify_fast_plan_listings(
        remaining, base_url, league, cookie, div_rate,
    )

    reserve_prev = max(0.0, float(snapshot.get("socket_cost_ex") or 0.0) + float(snapshot.get("rune_cost_ex") or 0.0))
    pruned: list[dict[str, Any]] = []
    while remaining and (sum(float(x.get("price_ex") or 0.0) for x in remaining) + reserve_prev > available_ex + 0.5):
        pruned.append(remaining.pop())
    equipment_total = round(sum(float(x.get("price_ex") or 0.0) for x in remaining), 1)
    reserve_used = round(min(reserve_prev, max(0.0, available_ex - equipment_total)), 1) if remaining else 0.0
    estimated_total = round(equipment_total + reserve_used, 1)
    left_ex = round(max(0.0, available_ex - estimated_total), 1)
    available_disp = sl._fmt_price(available_ex, div_rate)
    original_disp = sl._fmt_price(requested_budget_ex, div_rate)

    md_lines: list[str] = [
        f"### ⚡ {build_name or snapshot.get('build_name') or '目标构筑'} · 快速重算剩余采购表单（沿用上轮方案，未全量查市集）",
    ]
    if is_remaining_mode:
        md_lines.append(f"- **本次可用预算**：**{available_disp}**（剩余预算模式；已购件锁定，不再重复扣减）")
    elif deducted_ex > 0:
        md_lines.append(
            f"- **总预算**：**{original_disp}** ｜ **已购抵扣**：**{sl._fmt_price(deducted_ex, div_rate)}** ｜ "
            f"**本次可用预算**：**{available_disp}**"
        )
    else:
        md_lines.append(f"- **设定总预算**：**{available_disp}**")
    md_lines.append(
        f"- **⚡ 快速模式**：沿用 `last_full_plan.md` 的上轮挂单与链接，**未重新全量查询市集**；"
        f"预计落地 **{sl._fmt_price(estimated_total, div_rate)}**（剩余装备 `{sl._fmt_price(equipment_total, div_rate)}` + "
        f"沿用上轮符文/打孔估算 `{sl._fmt_price(reserve_used, div_rate)}`）｜ **预计结余**：`{sl._fmt_price(left_ex, div_rate)}`"
    )
    md_lines.append(
        f"- **挂单校验**：只逐条核对上轮已选精准挂单 `{listing_check.get('checked', 0)}` 条："
        f"仍在售 `{listing_check.get('available', 0)}`、已售/下架 `{listing_check.get('sold', 0)}`、"
        f"未校验 `{listing_check.get('unverified', 0)}`（无精准链接/限速/网络）；**未全量查询市集**。"
    )
    md_lines.append("> ⚠️ 快速模式未重跑 PoB / 抗性 / 穿戴核算；已售件已从上表剔除，补位或更新挂单请回复「全量刷新市集」。")

    if purchased_items:
        md_lines.append("")
        md_lines.append("### 🧾 已购装备自动抵扣（按上次清单标价识别）")
        for _pi in purchased_items:
            _label = str(_pi.get("live_display_name") or _pi.get("display_name") or _pi.get("name") or "已购装备")
            _price = float(_pi.get("price_ex") or 0.0)
            _price_str = sl._fmt_price(_price, div_rate) if _price > 0 else "价格未记录"
            _slot = str(_pi.get("current_slot") or _pi.get("slot") or "")
            _worn = "当前穿戴" if _pi.get("worn") else "历史已购"
            md_lines.append(f"- **{_slot}**：**{_label}** — {_price_str}（{_worn}）→ 已抵扣，不再重复购买")
        if is_remaining_mode:
            md_lines.append(f"- **剩余预算模式**：本次可用 `{available_disp}`；已购件已锁定、不再重复扣减。")
        elif deducted_ex > 0:
            md_lines.append(
                f"- **预算计算**：原总预算 `{original_disp}` − 已购 `{sl._fmt_price(deducted_ex, div_rate)}` = **本次可用 `{available_disp}`**"
            )
        md_lines.append("> 已购件按当前穿戴自动识别并锁定，不会再次出现在购买表；如实际成交价与上次清单不同，或购买了清单外装备，请告诉我可手动修正。")

    md_lines.extend([
        "",
        "| 购买顺序 | 部位 | 最优入选方案与攻/防亮点 | 单件门槛 | 入选档位 | 净提升 / ROI | 实盘价格 | 国服市集直达 |",
        "|---|---|---|---|---|---|---|---|",
    ])
    for idx, it in enumerate(remaining, 1):
        link = ""
        if it.get("exact_trade_url") and it.get("trade_url"):
            link = f"[🎯 精准直达]({it['exact_trade_url']}) · [同类]({it['trade_url']})"
        elif it.get("exact_trade_url"):
            link = f"[🎯 精准直达]({it['exact_trade_url']})"
        elif it.get("trade_url"):
            link = f"[🛒 前往采购]({it['trade_url']})"
        else:
            link = "—"
        item_cell = f"**{it.get('name')}**" + (f" · {it.get('summary')}" if it.get("summary") else "")
        md_lines.append(
            f"| #{idx} ({it.get('priority','P1')[:2]}) | {it.get('slot','')} | {item_cell} | {it.get('req_tag','')} | "
            f"{it.get('tier_tag','')} | {it.get('gain','')} | {it.get('price_cell','')} | {link} |"
        )

    keep_rows = list(snapshot.get("keep_items") or [])
    keep_slots = {str(k.get("slot") or "") for k in keep_rows}
    for p in purchased_items:
        pslot = str(p.get("current_slot") or p.get("slot") or "")
        if pslot and pslot not in keep_slots:
            label = str(p.get("live_display_name") or p.get("display_name") or p.get("name") or "")
            keep_rows.append({
                "slot": pslot,
                "summary": f"保留 [{label}] (已购买并穿戴)",
                "status": "✅ 已购买并穿戴",
                "trade_url": "",
                "exact_trade_url": "",
            })
            keep_slots.add(pslot)
    for k in keep_rows:
        md_lines.append(
            f"| 保留 | {k.get('slot','')} | {k.get('summary','')} | 现穿 | {k.get('status','🛡️ 暂留现穿(省预算)')} | 0 | 0 E | "
            + (f"[🛒 查看市集]({k.get('trade_url')})" if k.get("trade_url") else "—")
            + " |"
        )

    if keep_rows:
        md_lines.append("")
        md_lines.append(f"### 🛡️ 本次保留现穿 / 已购 / 暂缓购买部位（共 {len(keep_rows)} 项，0 E）")
        for k in keep_rows:
            md_lines.append(f"- **{k.get('slot','')}**：{k.get('summary','')}（{k.get('status','')}）")

    if sold_items:
        md_lines.append("")
        md_lines.append(f"### ❌ 已售 / 下架（已从上表剔除，{len(sold_items)} 件）")
        for it in sold_items:
            md_lines.append(
                f"- **{it.get('slot','')}**：**{it.get('name','')}** — {it.get('price_display','')}"
                f"（{it.get('verify_note') or '精准挂单已失效'}）"
            )
        md_lines.append("> 这些件已释放预算；需要补位请回复「全量刷新市集」重新比价。")

    if unverified_items:
        md_lines.append("")
        md_lines.append(f"### ⚠️ 未校验挂单（仍列出，点击前请确认，{len(unverified_items)} 件）")
        for it in unverified_items:
            md_lines.append(
                f"- **{it.get('slot','')}**：**{it.get('name','')}** — {it.get('price_display','')}"
                f"（{it.get('verify_note') or '未校验'}）"
            )

    if pruned:
        md_lines.append("")
        md_lines.append(f"### ⏸️ 本次预算不足暂缓（{len(pruned)} 件）")
        for it in pruned:
            md_lines.append(f"- **{it.get('slot','')}**：**{it.get('name','')}** — {it.get('price_display','')}（按低 ROI 暂缓，可等预算充足再买）")

    md_lines.append("")
    md_lines.append("> 完整版（含 PoB2 总览 / 抗性 / 穿戴达标核算）保存在 `last_full_plan.md`；本轮为快速重算，不再重复全量查市集。")
    md_table = "\n".join(md_lines)
    with sl._SHOPPING_LOCK:
        sl._LAST_SHOPPING_CAPTURE["ts"] = time.time()
        sl._LAST_SHOPPING_CAPTURE["markdown"] = md_table
    try:
        sl.LAST_SHOPPING_MD_PATH.write_text(md_table, encoding="utf-8")
    except Exception:
        pass

    new_tracked: list[dict[str, Any]] = []
    for it in remaining:
        info = _split_gear_display(str(it.get("name") or ""))
        new_tracked.append({
            "slot": it.get("slot") or "",
            "name": it.get("name") or "",
            "display_name": it.get("name") or "",
            "live_item_name": info.get("name") or "",
            "live_base_type": info.get("base") or "",
            "rarity": it.get("rarity") or ("rare" if "「" in str(it.get("name") or "") else "unique"),
            "price_ex": float(it.get("price_ex") or 0.0),
            "price_display": it.get("price_display") or "",
            "listing_id": "",
            "account": "",
            "source": "fast_plan",
        })
    _save_purchase_state({
        "version": 1,
        "updated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "build_name": build_name,
        "last_requested_budget_ex": round(float(requested_budget_ex), 1),
        "last_available_budget_ex": round(float(available_ex), 1),
        "budget_mode": "remaining" if is_remaining_mode else "total",
        "tracked_items": new_tracked,
        "purchased_items": purchased_items,
        "bootstrapped_from": purchase_deduction.get("bootstrapped_from") or "",
    })
    return {
        "ok": True,
        "build_name": build_name or snapshot.get("build_name") or "目标构筑",
        "budget_ex": available_ex,
        "requested_budget_ex": requested_budget_ex,
        "available_budget_ex": available_ex,
        "deducted_ex": deducted_ex,
        "deducted_items": purchased_items,
        "newly_purchased": list(purchase_deduction.get("newly_purchased") or []),
        "purchased_slots": sorted(purchased_slots),
        "budget_mode": "remaining" if is_remaining_mode else "total",
        "spent_ex": equipment_total,
        "remaining_ex": left_ex,
        "estimated_total_ex": estimated_total,
        "estimated_rune_socket_ex": reserve_used,
        "sold_items": list(sold_items),
        "unverified_items": list(unverified_items),
        "listing_check": listing_check,
        "buy_count": len(remaining),
        "keep_count": len(keep_rows),
        "pruned_items": [f"{x.get('slot')}·{x.get('name')}" for x in pruned],
        "fast_replan": True,
        "full_market_query": False,
        "markdown_table": md_table,
    }


def _build_slot_recommendations(
    slot_bundles: list[dict[str, Any]],
    chosen_idxs: list[int],
    div_rate: float,
    max_per_slot: int = 3,
) -> list[dict[str, Any]]:
    """每个部位输出 1 件主选 + 至多 2 件备选（合计 2~3 件），按综合评分从高到低排序。"""
    def _lid(c: dict[str, Any]) -> str:
        if not isinstance(c, dict) or c.get("is_keep"):
            return ""
        return str(c.get("listing_id") or "").strip()

    selected_ids: dict[str, int] = {}
    for i, b in enumerate(slot_bundles):
        if i >= len(chosen_idxs):
            continue
        pk = b["options"][chosen_idxs[i]]
        lid = _lid(pk)
        if lid and lid not in selected_ids:
            selected_ids[lid] = i

    def _key(c: dict[str, Any]) -> tuple[str, ...]:
        lid = _lid(c)
        if lid:
            return ("id", lid)
        return ("name", _norm_gear_text(str(c.get("name") or "")), str(c.get("price_display") or ""))

    out: list[dict[str, Any]] = []
    for i, b in enumerate(slot_bundles):
        if i >= len(chosen_idxs):
            continue
        picked = b["options"][chosen_idxs[i]]
        all_opts = list(b.get("all_options") or b.get("options") or [])
        if not any(_key(o) == _key(picked) for o in all_opts):
            all_opts.insert(0, picked)

        buy_cands: list[dict[str, Any]] = []
        seen: set[tuple[str, ...]] = set()
        for c in all_opts:
            if c.get("is_keep"):
                continue
            k = _key(c)
            if k in seen:
                continue
            lid = _lid(c)
            if lid and selected_ids.get(lid) not in (None, i):
                continue
            seen.add(k)
            buy_cands.append(c)
        buy_cands.sort(
            key=lambda c: (
                float(c.get("quality") or 0.0),
                float(c.get("pob_net_dps_pct") or 0.0) + float(c.get("pob_net_ehp_pct") or 0.0),
                -float(c.get("price_ex") or 0.0),
            ),
            reverse=True,
        )

        recs: list[dict[str, Any]] = [picked]
        picked_key = _key(picked)
        for c in buy_cands:
            if len(recs) >= max_per_slot:
                break
            if _key(c) == picked_key:
                continue
            recs.append(c)
        # 若实盘可选件不足 3 件，把“保留现穿”也作为兜底选项补入，保证每部位至少 2 件可比较。
        if len(recs) < max_per_slot and not picked.get("is_keep") and b.get("options"):
            keep_opt = b["options"][0]
            if all(_key(r) != _key(keep_opt) for r in recs):
                recs.append(keep_opt)
        # 纯按综合评分排序；主选仍保留在列表内并打上标记。
        picked_marker = _key(picked)
        recs.sort(
            key=lambda c: (
                float(c.get("quality") or 0.0),
                0 if _key(c) == picked_marker else 1,
                -float(c.get("price_ex") or 0.0),
            ),
            reverse=True,
        )
        for c in recs:
            is_sel = _key(c) == picked_marker
            if is_sel and c.get("is_keep"):
                status = "✅ 已购买并穿戴" if b.get("purchased") else "🛡️ 保留现穿"
            elif is_sel:
                status = "✅ 本预算入选"
            elif c.get("is_keep"):
                status = "🛡️ 保留现穿"
            else:
                status = "备选"
            exact = str(c.get("exact_trade_url") or "").strip()
            trade = str(c.get("trade_url") or "").strip()
            out.append({
                "slot": str(b.get("slot") or ""),
                "status": status,
                "name": str(c.get("name") or ""),
                "summary": str(c.get("summary") or ""),
                "quality": round(float(c.get("quality") or 0.0), 1),
                "dq": round(max(0.0, float(c.get("quality") or 0.0) - float((b["options"][0].get("quality") or 0.0))), 1),
                "pob_net_dps_pct": c.get("pob_net_dps_pct"),
                "pob_net_ehp_pct": c.get("pob_net_ehp_pct"),
                "is_keep": bool(c.get("is_keep")),
                "priority": str(b.get("priority") or ""),
                "price_ex": float(c.get("price_ex") or 0.0),
                "price_display": str(c.get("price_display") or "0 E"),
                "exact_trade_url": exact,
                "trade_url": trade,
                "listing_id": str(c.get("listing_id") or ""),
                "account": str(c.get("account") or ""),
                "mods": list(c.get("mods") or []),
                "live_item_name": str(c.get("live_item_name") or ""),
                "live_base_type": str(c.get("live_base_type") or ""),
                "rarity": str(b.get("rarity") or ""),
                "is_selected": is_sel,
            })
    return out


def run_optimize_budget_purchase(
    db: Any,
    budget: str = "300E",
    build_name: str = "",
    items: list[dict[str, Any]] | None = None,
    use_latest_build: bool = True,
    compare_my_character: bool = True,
    enforce_wearable_now: bool = True,
    extra_attr_reqs: dict[str, Any] | None = None,
    budget_mode: str = "total",
    reset_purchases: bool = False,
    refresh_mode: str = "full",
    buy_slots=None,
    no_cap=False,
    optimization_goal=None,
    expert_goal=None,
    global_requirements=None,
    focus_slots=None,
    required_slots=None,
    swap_roles=None,
    order_action="new",
) -> dict[str, Any]:
    """执行帕累托实盘比价 + MCKP 多选背包预算优化 + 满抗/升华修正属性联合校验，产出可直接采购清单。"""
    import sys
    if order_action != "archive" and cs.WG_TARGET.get() is not None and not cs.WG_TARGET.get().get("ok"):
        return {"ok": False, "error": "国服目标快照不可用，未发起采购。"}
    panel = sys.modules.get("p2f_purchase_panel")
    interactive = bool(panel and panel.ENABLED)
    if order_action not in ("new", "archive", "rebuild") or (order_action != "new" and not interactive):
        return {"ok": False, "error": "采购操作无效或未开启交互采购面板。"}
    rebuild = order_action == "rebuild"
    if order_action == "archive":
        active = panel.read()
        if not active:
            return {"ok": False, "error": "没有可归档的采购单。"}
        try:
            panel.action({"action": "archive", "rev": active["rev"]})
        except ValueError as exc:
            return {"ok": False, "purchase_panel": False, "error": str(exc)}
        return {"ok": True, "previous_archived": True, "status": "采购单及已购记录已归档。"}
    floors=needs.validate(global_requirements if global_requirements is not None else {})
    if not interactive and (swap_roles or floors or optimization_goal in ("cost","value")):
        return {"ok":False,"error":"整套需求与成本优化请通过 P2F 交互采购面板执行。"}
    if optimization_goal is not None:
        goals.validate_goal(optimization_goal)
    if expert_goal is not None:
        goals.validate_goal(expert_goal)
    if interactive:
        active = panel.read()
        if error := panel.new_order_error(active, rebuild):
            return {"ok": False, "purchase_panel": False, "error": error,
                    "instruction": "说明原单尚未结束，不能声称本次已比价、无解或预算不足。"}
        floors.update(panel.read("scope").get("floors", {}))
        start_rev = active.get("rev")
        if rebuild and not budget:
            if active.get("budget") is None:
                return {"ok": False, "error": "请指定新采购单的预算。"}
            budget = f"{active['budget'] / 10:g}E"
        selected = panel.scope() or buy_slots or []
        if not isinstance(selected, list) or any(not isinstance(x,str) or x not in panel.SCOPE_SLOTS for x in selected):
            return {"ok":False, "error":"请在采购范围选择要买的部位。"}
        selected = list(dict.fromkeys(selected))
        try:
            focus = panel.validate_scope(focus_slots) if focus_slots is not None else None
            required = panel.validate_scope(required_slots or [])
            functions = roles.validate(swap_roles if swap_roles is not None else [])
        except ValueError as exc:
            return {"ok": False, "error": str(exc)}
        if selected and any(slot not in selected for slot in functions):
            return {"ok": False, "error": "功能武器超出用户允许的采购范围。"}
        if selected and any(slot not in selected for slot in required):
            return {"ok": False, "error":"必买部位超出用户允许范围，请重新核对。"}
    vcfg = sl._load_vault_config()
    poe_cn = vcfg.get("poe_cn") or {}
    base_url = str(poe_cn.get("base_url") or "https://poe.game.qq.com").rstrip("/")
    league = str(poe_cn.get("league") or "瓦尔克拉斯征服者")
    cookie = str(poe_cn.get("cookie") or "").strip()
    eco = sl._load_intel_economy(auto_refresh=True, max_age_sec=1800)
    div_rate = float(eco.get("divine_to_exalted") or 120.0)
    currency_rates = sl._build_currency_rates(eco)
    rate_badge = sl._format_rate_badge(eco)
    chaos_rate = float(currency_rates.get("chaos") or 2.0)
    budget_ex, budget_disp = parse_budget_to_ex(budget, div_rate, chaos_rate=chaos_rate)
    requested_budget_ex, requested_budget_disp = budget_ex, budget_disp

    target_items: list[dict[str, Any]] = []
    if items and isinstance(items, list):
        target_items = [x for x in items if isinstance(x, dict) and x.get("name")]
    elif use_latest_build:
        auto_name, auto_items = sl._extract_items_from_latest_build()
        if not build_name and auto_name:
            build_name = auto_name
        target_items = auto_items

    if interactive and not target_items and functions:
        target_items = [dict(slot=k, name=v["base"], base_type=v["base"], rarity="rare", mods=[])
                        for k, v in functions.items()]
    if not target_items and interactive and selected and "珠宝" not in selected:
        target_items = [{"slot": k, "name": k} for k in selected]
    if not target_items and not (interactive and "珠宝" in selected):
        return {"ok": False, "error": "未找到目标装备清单，请传入 items 列表或先通过扩展导入一套构筑。"}

    smap = sl._load_cn_stats_map()
    items_idx = sl._load_cn_items_index()
    req_idx = sl._load_requirements_index()
    my_char = sl._load_my_character_full(db=db, max_age_sec=120) if compare_my_character or interactive else {}
    import p2f_snapshot_integrity as integrity
    import p2f_character_snapshot as snapshots
    try:
        integrity.require(my_char.get("snapshot_integrity") or {})
        if interactive and snapshots.WG_TARGET.get():
            integrity.require(integrity.status(snapshots.WG_TARGET.get()))
    except ValueError as exc:
        return {"ok": False, "error": str(exc)}
    if interactive and not my_char.get("ok"):
        return {"ok":False,"error":"需要导入当前角色才能锁定现穿和校验穿戴需求。"}
    my_slots = my_char.get("slots") or {}
    char_lvl = int(my_char.get("level") or 0)
    cur_res = dict(my_char.get("res") or {"fire": 0.0, "cold": 0.0, "light": 0.0, "chaos": 0.0})
    cur_attr = dict(my_char.get("attrs") or {"str": 0.0, "dex": 0.0, "int": 0.0})
    purchase_deduction: dict[str, Any] = {
        "mode": "remaining" if str(budget_mode or "total").lower() == "remaining" else "total",
        "requested_budget_ex": round(float(requested_budget_ex), 1),
        "available_budget_ex": round(float(budget_ex), 1),
        "deducted_ex": 0.0,
        "spent_total_ex": 0.0,
        "purchased_items": [],
        "newly_purchased": [],
        "remaining_tracked": [],
        "locked_slots": set(),
        "bootstrapped_from": "",
        "reset_purchases": bool(reset_purchases),
        "build_name": build_name,
    }
    if compare_my_character and not interactive:
        purchase_deduction = _prepare_purchase_deduction(
            my_char,
            requested_budget_ex=requested_budget_ex,
            build_name=build_name,
            budget_mode=budget_mode,
            reset_purchases=reset_purchases,
            div_rate=div_rate,
            chaos_rate=chaos_rate,
        )
        budget_ex = float(purchase_deduction.get("available_budget_ex") or budget_ex)
        budget_disp = sl._fmt_price(budget_ex, div_rate)
    purchased_slots: set[str] = set(purchase_deduction.get("locked_slots") or set())
    deducted_ex = float(purchase_deduction.get("deducted_ex") or 0.0)
    use_lvl_cap = char_lvl if (char_lvl > 0 and enforce_wearable_now) else 0
    budget_tier = "starter" if budget_ex < div_rate * 1.5 else ("mid" if budget_ex < div_rate * 12 else "endgame")
    # 始终读取目标 PoB 的巨人之血/升华需求修正（防止手传 items 时漏算巨人之血 ×3！）
    req_mods = sl._extract_attr_req_modifiers(my_char, include_target_pob=True)
    req_mods = dict(req_mods or {})
    req_mods["_bonded_mods_active"] = bool(my_char.get("bonded_mods_active"))
    # 调用「⚖️ BD 权重拆解专家」获取或生成当前 BD 专属 多维打分权重蓝图（按 PoB 指纹自动缓存，换 BD 自动重算！）
    settings = panel.read("scope") if interactive else {}
    pool_items = panel.restrict(target_items, my_char, selected) if interactive else target_items
    if interactive:
        pool_items = [dict(e, slot=panel.slot_of(e)) for e in pool_items
                      if settings.get("preferences") or focus is None or panel.slot_of(e) in focus or panel.slot_of(e) in required
                      or (panel.jewel_slot(panel.slot_of(e)) and "珠宝" in focus)]
    weight_profile = wa.get_or_build_weight_profile(
        build_name=build_name,
        pool_data=affix_pools.with_demand(affix_pools.collect(pool_items, db), settings, floors),
        target_items=target_items,
        allow_llm=True,
    )
    # 兼容过渡稀有件推断字段
    _legacy_prof = _infer_build_offense_profile(build_name, target_items)
    offense_profile = dict(_legacy_prof)
    offense_profile.update(weight_profile)
    offense_profile["search_depth"] = settings.get("search_depth", "low")
    request = optimization_goal if optimization_goal is not None else (panel.preference() if interactive else "auto")
    recommendation = expert_goal or weight_profile.get("expert_goal")
    direction, _ = goals.resolve_goal(request, recommendation)
    offense_profile.update(goal_request=request, expert_goal=recommendation, goal=direction)
    offense_profile["summary"] = str(weight_profile.get("archetype_summary") or _legacy_prof.get("summary") or "")

    hf = weight_profile.get("hard_floors") or {}
    if "target_chaos_res" in hf and int(hf["target_chaos_res"]) == 0:
        target_chaos = 0.0  # CI 异灵之体免疫混沌
    else:
        target_chaos = float(hf.get("target_chaos_res") or {"starter": 15.0, "mid": 35.0, "endgame": 60.0}.get(budget_tier, 35.0))

    # 优先保证主套 10 个核心部位全部入选 + 最多 4 个副武器组槽位（武器组2/3）+ 最多 5 个珠宝槽（含武器宝石孔）
    target_items = [dict(x, slot=ws.canonical(x["slot"]), is_weapon_swap=True)
                    if ws.canonical(x.get("slot") or "") in ws.SWAPS else x for x in target_items]
    core_gear = [x for x in target_items if not x.get("is_weapon_swap") and "珠宝" not in str(x.get("slot") or "") and "jewel" not in str(x.get("slot") or "").lower()]
    swap_gear = [x for x in target_items if x.get("is_weapon_swap")]
    jewel_gear = [x for x in target_items if x not in core_gear and x not in swap_gear]
    MAX_JEWEL_SLOTS = 5
    work_items = core_gear[:10] + swap_gear[:4] + jewel_gear[:MAX_JEWEL_SLOTS]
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

    if interactive:
        providers = priorities.providers(db)
        templates = {v: k for k, v in smap.items()}
        original_targets = {panel.slot_of(t) for t in work_items if t.get("name") != panel.slot_of(t)}
        for slot, role in functions.items():
            if not any(panel.slot_of(item) == slot for item in work_items):
                work_items.append(dict(slot=slot, name=role["base"], base_type=role["base"],
                                       rarity="rare", is_weapon_swap=True, mods=[]))
        original_targets.update(functions)
        work_items = panel.restrict(work_items, my_char, selected)
        entries = [dict(e, slot=panel.slot_of(e)) for e in work_items]
        worn = {ws.canonical(slot): dict(item, own=sl._parse_mods_res_and_attrs(item.get("mods", [])))
                for slot, item in my_slots.items()}
        allowed = {e["slot"] for e in entries}
        panel.analyze_demand(offense_profile, entries, settings.get("preferences", []), floors,
                             my_char.get("panelStats"), {**cur_res, **settings.get("uncapped", {})},
                             worn, {k: v for k, v in worn.items() if k not in allowed})
        target_xml = panel.ROOT / "last_pob_debug.xml"
        xml = cs.reference_xml(target_xml)
        if any(k != "珠宝" and not any(panel.slot_of(t) == k for t in work_items) for k in required):
            return {"ok":False,"error":"必买部位缺少采购目标，请指定目标装备。"}
        has_target_jewels = any(panel.jewel_slot(str(x.get("slot"))) for x in work_items)
        if not has_target_jewels and ("珠宝" in required or
                (selected == ["珠宝"] and not any(panel.jewel_slot(k) for k in my_slots))):
            return {"ok": False, "error": "构筑中未找到可购买的珠宝孔，请检查目标 PoB 和当前天赋方案。"}
    plans = {}
    if interactive and cookie:
        active = [e for e in entries if focus is None or panel.slot_of(e) in focus
                  or e["slot"] in required or ("珠宝" in focus and panel.jewel_slot(e["slot"]))
                  or any(r.get("remaining") for r in offense_profile["purchase_bias"].get(e["slot"],{}).values())]
        cap = None if no_cap else budget_ex
        context = dict(settings, profile=offense_profile, worn=worn, floors=floors,
                       base={**cur_attr, **cur_res, **settings.get("uncapped", {})},
                       extra=extra_attr_reqs or {}, rates=sl._load_live_rune_and_socket_prices())
        panel.preview_resources(context, my_char, xml, cap)
        plans = planner.prepare(active, offense_profile, xml, cap, context)
    retry_budget = {"remaining": 6}

    def collect_market(*args, **kwargs):
        result = _fetch_and_pareto_prune(*args, **kwargs, budget_ex=None if no_cap else budget_ex,
                                         retry_budget=retry_budget,
                                         worn_score=goals.utility(keep_opt, direction) if worn and (is_jewel_entry or kwargs.get("search_plan")) else None)
        if interactive:
            pool.extend(result.get("listings") or [])
        return result

    for entry in work_items:
        pool = []
        local_profile = affix_pools.for_item(offense_profile, entry, panel.slot_of(entry) if interactive else None)
        # Internal role data is derived from a validated expert request or the bound PoB source.
        if "swap_role" in entry or "requested_role" in entry:
            entry = dict(entry)
            entry.pop("swap_role", None)
            entry.pop("requested_role", None)
        slot = str(entry.get("slot") or "")
        _, _, wg_slot = sl._resolve_slot_info(slot)
        is_jewel_entry = ("珠宝" in slot) or ("jewel" in slot.lower())
        # 区分左戒/右戒；每颗珠宝各占独立槽位（不互斥合并）；其余同部位重复条目合并（防止 MCKP 同时买两条腰带！）
        if is_jewel_entry:
            slot_key = f"珠宝::{slot}::{entry.get('name')}"
        elif entry.get("is_weapon_swap") or "武器组2" in slot or "武器组3" in slot:
            slot_key = f"副套::{slot}"
        else:
            slot_key = "左戒" if "左" in slot and "戒" in slot else ("右戒" if "右" in slot and "戒" in slot else (wg_slot or slot))
        worn = my_slots.get(slot if is_jewel_entry or entry.get("is_weapon_swap") else wg_slot)
        keep_opt = _score_worn_item(worn, slot, offense_profile=offense_profile)
        if interactive:
            part = "珠宝" if is_jewel_entry else panel.slot_of(entry)
            no_target = (part in ws.SWAPS or (part == "副手" and "主手武器" in selected and part not in required)) and part not in original_targets and not worn
            if no_target and part in required:
                return {"ok":False,"error":part+" 是必买部位，请指定目标装备。"}
            preferred = any(r.get("remaining") for r in offense_profile["purchase_bias"].get(panel.slot_of(entry), {}).values())
            if no_target or (focus is not None and part not in focus and part not in required and not preferred):
                # No market call for a skipped slot. Keep a query for worn-gear rescue only.
                rescue_query = sl._build_trade2_query(entry, budget_tier, db, smap, items_idx, max_req_level=use_lvl_cap)[0] if worn else None
                slot_bundles.append({"entry":entry,"slot":slot,"slot_key":slot_key,"options":[keep_opt],
                                     "fixed":True,"query":rescue_query})
                continue

        if interactive and part in ws.SWAPS:
            role = functions.get(part) or roles.infer(entry, xml)
            if role:
                if entry.get("weapon") or str(entry.get("rarity", "")).lower() == "unique":
                    return {"ok": False, "error": "功能位和指定暗金或 DPS 专项筛选不能同时覆盖同一部位。"}
                if slot_key in slot_key_to_bundle:
                    return {"ok": False, "error": "同一功能武器部位请只指定一次。"}
                entry = dict(entry, swap_role=role, rarity="rare", base_type=role["base"])
                bundle_obj = dict(entry=entry, slot=slot, slot_key=slot_key, options=[keep_opt], pool=[],
                                  priority="功能位", query=next(roles.queries(role, char_lvl)))
                slot_bundles.append(bundle_obj)
                slot_key_to_bundle[slot_key] = bundle_obj
                continue
        if interactive and entry.get("weapon") is not None:
            if part not in ("主手武器", "武器组2主手", "武器组3主手") or str(entry.get("rarity","rare")).lower()!="rare":
                return {"ok":False,"error":"武器专项筛选仅用于稀有主手。"}
            if slot_key in slot_key_to_bundle:
                return {"ok":False,"error":"同一主手仅可指定一次武器筛选。"}
            spec=weapons.validate(entry["weapon"])
            if char_lvl:
                spec["level"]=min(spec["level"],char_lvl)
            entry=dict(entry,weapon=spec)
            pool,meta=weapons.scan(spec,entry=entry,profile=offense_profile,modifiers=req_mods,
                                   market=(league,currency_rates,div_rate),remaining_ex=None if no_cap else budget_ex)
            if not meta["complete"] and not pool:
                return {"ok":False,"error":"武器市集查询失败，请检查登录或限速。"}
            bundle_obj=dict(entry=entry,slot=slot,slot_key=slot_key,options=[keep_opt],pool=pool,
                            priority=entry.get("priority") or "P1",query=weapons.payload(spec,"price",spec["minimum"]))
            slot_bundles.append(bundle_obj)
            slot_key_to_bundle[slot_key]=bundle_obj
            continue

        payload, resolved_name, matched_labels = sl._build_trade2_query(
            entry, budget_tier, db, smap, items_idx, max_req_level=use_lvl_cap
        )
        if (str(entry.get("rarity") or "rare").lower() == "rare"
                and (part not in ws.SWAPS if interactive else local_profile.get("item_stats"))):
            payload = priorities.direct(payload, part if interactive else slot, local_profile,
                                        providers if interactive else {}, _FILTER_STATS, templates if interactive else {})
        # 检查是否身上已经穿了同名暗金
        already_owned = bool(
            worn and str(entry.get("rarity") or "").lower() == "unique"
            and not evidence.random_unique(resolved_name, entry.get("name"))
            and resolved_name and resolved_name in str(worn.get("name") or "")
        )

        new_opts: list[dict[str, Any]] = []
        live_info: dict[str, Any] = {"url": sl._make_direct_trade_url(base_url, league, payload), "pareto": [], "total": None, "price_source": "已拥有" if already_owned else "P2V预估"}

        if already_owned and cookie and budget_ex >= div_rate * 1.0:
            # 已拥有同款暗金不再直接跳过：主动拉取高 Roll / 多孔 / 瓦尔腐化升级档，与现穿暗金一起进 PoB2 算真实净提升并参与全局 DP 竞标！
            upg_payload = json.loads(json.dumps(payload, ensure_ascii=False))
            u_min_d = max(0.5, round((budget_ex * 0.15) / max(1.0, div_rate), 1))
            u_max_d = max(u_min_d + 0.5, round((budget_ex * 0.90) / max(1.0, div_rate), 1))
            tf_u = upg_payload["query"].setdefault("filters", {}).setdefault("trade_filters", {"disabled": False, "filters": {}})
            tf_u.setdefault("filters", {})["price"] = {"min": u_min_d, "max": u_max_d, "option": "divine"}
            live_info = collect_market(
                upg_payload, entry, base_url, league, cookie, div_rate,
                rates=currency_rates,
                offense_profile=offense_profile,
                req_mods=req_mods,
                char_lvl=char_lvl,
                enforce_wearable_now=enforce_wearable_now,
            )
            if live_info.get("pareto"):
                live_queried += 1
                for po in live_info["pareto"][:2]:
                    if float(po["price_ex"]) <= budget_ex * 0.90:
                        po["name"] = _live_item_label(po, resolved_name, "高Roll升级")
                        po["tier_tag"] = "👑 同款暗金升级"
                        po["price_source"] = f"升级实盘({live_info.get('total', 0)}条)"
                        new_opts.append(po)
            time.sleep(0.65)
        elif not already_owned:
            live_info = collect_market(
                payload, entry, base_url, league, cookie, div_rate,
                search_plan=plans.get(panel.slot_of(entry)) if interactive else None,
                rates=currency_rates,
                offense_profile=offense_profile,
                req_mods=req_mods,
                char_lvl=char_lvl,
                enforce_wearable_now=enforce_wearable_now,
            )
            if live_info.get("pareto"):
                live_queried += 1
                for po in live_info["pareto"]:
                    po["name"] = _live_item_label(po, resolved_name)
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
                trans = None if interactive else _make_transitional_rare_option(
                    entry, rem_res_gaps, db, smap, items_idx, base_url, league, use_lvl_cap, div_rate,
                    offense_profile=offense_profile, cookie=cookie, rates=currency_rates, req_mods=req_mods, char_lvl=char_lvl, budget_ex=budget_ex,
                )
                if trans:
                    trans["price_source"] = trans.get("price_source") or "过渡替代(原暗金无挂单)"
                    new_opts.append(trans)
            elif not (interactive and is_jewel_entry):
                # 交互采购缺货珠宝保留空候选，不能以离线估价填孔。
                off_ex = sl._offline_estimate_ex(entry, budget_tier, div_rate)
                st_off = sl._parse_mods_res_and_attrs(list(entry.get("mods") or []))
                off_s, _ = _parse_offense_mods(list(entry.get("mods") or []), offense_profile)
                rq_off_raw = sl._lookup_item_reqs(entry, resolved_name, req_idx)
                rq_off = sl._apply_item_req_modifiers(entry, resolved_name, rq_off_raw, req_mods)
                new_opts.append({
                    "tier_tag": "📊 预估档",
                    "name": resolved_name,
                    "price_ex": off_ex,
                    "price_display": sl._fmt_price(off_ex, div_rate),
                    "quality": 70.0 if str(entry.get("rarity") or "").lower() == "unique" else 62.0,
                    "offense_score": off_s,
                    "defense_score": 45.0,
                    "res": {k: round(st_off[k], 1) for k in ("fire", "cold", "light", "chaos")},
                    "attrs": {k: round(st_off[k], 1) for k in ("str", "dex", "int")},
                    "mods": list(entry.get("mods") or []),
                    "live_reqs": rq_off,
                    "req_tag": _format_req_tag(rq_off, char_lvl=char_lvl),
                    "wearable_lvl_ok": (char_lvl <= 0) or (int(rq_off.get("req_level") or 0) <= char_lvl),
                    "summary": "；".join(matched_labels[:3]) or "离线估价",
                    "trade_url": live_info["url"],
                    "price_source": live_info.get("price_source") or "P2V预估",
                    "is_keep": False,
                })

            # 若最便宜的非现穿候选仍超过预算 65%（如 19D 索伏之血 或 3D 三词缀毕业手套 vs 2D 预算），自动加入低价过渡替代选项！
            min_buy_p = min((float(o["price_ex"]) for o in new_opts), default=0.0)
            if min_buy_p > budget_ex * 0.65 and not any(o.get("is_transitional") for o in new_opts):
                if str(entry.get("rarity") or "").lower() == "unique":
                    trans = None if interactive else _make_transitional_rare_option(
                        entry, rem_res_gaps, db, smap, items_idx, base_url, league, use_lvl_cap, div_rate,
                        offense_profile=offense_profile, cookie=cookie, rates=currency_rates, req_mods=req_mods, char_lvl=char_lvl, budget_ex=budget_ex,
                    )
                    if trans:
                        trans["price_source"] = trans.get("price_source") or "过渡替代"
                        new_opts.append(trans)
                        for rk in ("fire", "cold", "light", "chaos"):
                            rem_res_gaps[rk] = max(0.0, rem_res_gaps[rk] - float((trans.get("res") or {}).get(rk) or 0) * 0.7)
                elif not is_jewel_entry and not live_info.get("exploration"):
                    # 稀有装（如 +2近战+火伤+生命 三词缀手套要 3D）：逐级减少词缀数（3->2->1，保留第 1 核心词缀）实盘搜出预算内过渡件！
                    orig_stats = (((payload.get("query") or {}).get("stats") or [{}])[0].get("filters") or [])
                    if len(orig_stats) >= 2:
                        for keep_n in (len(orig_stats) - 1, 1):
                            if keep_n <= 0:
                                continue
                            rel_payload = json.loads(json.dumps(payload, ensure_ascii=False))
                            rel_payload["query"]["stats"] = [{"type": "and", "filters": orig_stats[:keep_n]}]
                            if cookie:
                                time.sleep(0.9)
                            rel_info = collect_market(
                                rel_payload, entry, base_url, league, cookie, div_rate,
                                rates=currency_rates,
                                offense_profile=offense_profile,
                                req_mods=req_mods,
                                char_lvl=char_lvl,
                                enforce_wearable_now=enforce_wearable_now,
                            )
                            rel_pareto = rel_info.get("pareto") or []
                            if rel_pareto and float(rel_pareto[0]["price_ex"]) <= budget_ex * 0.65:
                                for po in rel_pareto[:2]:
                                    po["name"] = _live_item_label(po, resolved_name, "降级过渡")
                                    po["tier_tag"] = "🔄 降级过渡"
                                    po["is_transitional"] = True
                                    po["price_source"] = f"降级实盘({rel_info.get('total', 0)}条)"
                                    new_opts.append(po)
                                break

            # 高 T 甜点层补采：仅当该部位不会走下方 T2-T3 多词缀组合查价时才单独执行，避免同一部位重复查市集拖慢速度！
            _will_run_combo = (
                cookie
                and str(entry.get("rarity") or "").lower() == "rare"
                and not is_jewel_entry
                and budget_ex >= 40.0
            )
            if (
                cookie and not live_info.get("exploration")
                and str(entry.get("rarity") or "").lower() == "rare"
                and not is_jewel_entry
                and _is_offense_slot(slot, entry)
                and budget_ex >= 30.0
                and new_opts
                and not _will_run_combo
            ):
                best_t = min((int(o["best_core_tier"]) for o in new_opts if o.get("best_core_tier")), default=99)
                orig_stats = (((payload.get("query") or {}).get("stats") or [{}])[0].get("filters") or [])
                sw_hi, _ = _get_blueprint_weights(local_profile)
                # 找到本 BD 最核心的进攻词缀（如火焰点伤/冰霜点伤/闪电点伤/物理点伤）用于高 T 补采
                _FLAT_CN_TPL = [
                    ("flat_fire", "攻击附加 # 到 # 基础火焰伤害", 20.0),
                    ("flat_cold", "攻击附加 # 到 # 基础冰霜伤害", 20.0),
                    ("flat_light", "攻击附加 # 到 # 基础闪电伤害", 20.0),
                    ("flat_phys", "攻击附加 # 到 # 基础物理伤害", 16.0),
                ]
                top_flat_sid, top_flat_min = "", 0.0
                best_fw = 0.0
                for fk, ftpl, fmin in _FLAT_CN_TPL:
                    fw = float(sw_hi.get(fk, 0.0))
                    if fw >= 1.1 and fw > best_fw:
                        cand_sid = smap.get(sl._norm_stat(ftpl)) or ""
                        if not cand_sid:
                            cand_sid, _ = sl._match_stat_id_and_val(ftpl.replace("#", "20"), smap, 1.0)
                        if cand_sid:
                            best_fw = fw
                            top_flat_sid = cand_sid
                            top_flat_min = fmin

                is_ring_slot = ("戒" in slot) or ("ring" in slot.lower())
                if best_t >= 4:
                    hi_flts: list[dict[str, Any]] = []
                    if is_ring_slot and top_flat_sid:
                        # 戒指即使 PoB 原配带的是低 T 或废物理点伤，也直接按本 BD 主元素 T2~T3 门槛（均伤 ≥20）补采高 T 戒指！
                        hi_flts.append({"id": top_flat_sid, "value": {"min": top_flat_min}})
                        # 若原配还有生命/抗性第 2 词缀且非物理点伤，保留第 2 词缀保证实用性
                        for _sf in orig_stats:
                            if _sf.get("id") and _sf.get("id") != top_flat_sid:
                                hi_flts.append(json.loads(json.dumps(_sf, ensure_ascii=False)))
                                break
                    elif orig_stats:
                        f0 = orig_stats[0]
                        v0 = (f0.get("value") or {}).get("min")
                        if isinstance(v0, (int, float)) and float(v0) >= 6.0:
                            hi_flts = [json.loads(json.dumps(f0, ensure_ascii=False))]
                            bump_min = max(round(float(v0) * 1.55, 1), 20.0 if f0.get("id") == top_flat_sid else 0.0)
                            hi_flts[0]["value"] = {"min": bump_min}
                            if len(orig_stats) >= 2:
                                hi_flts.append(json.loads(json.dumps(orig_stats[1], ensure_ascii=False)))

                    if hi_flts:
                        hi_payload = json.loads(json.dumps(payload, ensure_ascii=False))
                        hi_payload["query"]["stats"] = [{"type": "and", "filters": hi_flts}]
                        time.sleep(0.95)
                        hi_info = collect_market(
                            hi_payload, entry, base_url, league, cookie, div_rate,
                            rates=currency_rates,
                            offense_profile=offense_profile,
                            req_mods=req_mods,
                            char_lvl=char_lvl,
                            enforce_wearable_now=enforce_wearable_now,
                        )
                        hi_pareto = hi_info.get("pareto") or []
                        for po in hi_pareto[:2]:
                            if float(po["price_ex"]) <= budget_ex * 0.90:
                                _hi_tag = "👑 顶配极品" if float(po["price_ex"]) >= budget_ex * 0.45 else "🔥 高T精选"
                                po["name"] = _live_item_label(po, resolved_name, _hi_tag.split(" ")[1])
                                po["tier_tag"] = _hi_tag
                                po["price_source"] = f"高T实盘({hi_info.get('total', 0)}条)"
                                new_opts.append(po)

            # 全部位「多词缀组合 (count >= 2/3)」补采：不再只限戒指！按部位+权重蓝图自动组合进攻/防御词缀池搜高性价比多词缀成品！
            if (
                cookie and not live_info.get("exploration")
                and str(entry.get("rarity") or "").lower() == "rare"
                and not is_jewel_entry
                and budget_ex >= 40.0
            ):
                sw_cb, _ = _get_blueprint_weights(local_profile)
                sl_l = slot.lower()
                item_blob_l = f"{slot} {entry.get('name', '')} {entry.get('base_type', '')}".lower()
                is_ring_cb = ("戒" in slot) or ("ring" in sl_l)
                is_amulet_cb = ("项链" in slot) or ("amulet" in sl_l)
                is_gloves_cb = ("手套" in slot) or ("glove" in sl_l)
                is_boots_cb = ("鞋" in slot) or ("boot" in sl_l)
                is_belt_cb = ("腰" in slot) or ("belt" in sl_l)
                is_quiver_cb = ("箭袋" in item_blob_l) or ("quiver" in item_blob_l)
                is_focus_cb = ("法器" in item_blob_l) or ("focus" in item_blob_l)
                is_shield_cb = (not is_focus_cb and not is_quiver_cb) and any(k in item_blob_l for k in ("盾", "shield", "buckler"))
                is_weapon_cb = (not is_shield_cb and not is_focus_cb and not is_quiver_cb) and any(
                    k in item_blob_l for k in ("武器", "主手", "weapon", "剑", "斧", "锤", "弓", "弩", "矛", "细杖", "长棍", "爪", "匕", "法杖", "长杖", "权杖", "wand", "staff", "sceptre", "sword", "axe", "mace", "bow", "crossbow", "spear")
                )
                is_caster_wpn_cb = is_focus_cb or (is_weapon_cb and (
                    any(k in item_blob_l for k in ("法杖", "长杖", "权杖", "wand", "staff", "sceptre"))
                    or float(sw_cb.get("plus_spell_lv", 0.0)) >= 1.0
                    or float(sw_cb.get("plus_minion_lv", 0.0)) >= 1.0
                ))
                is_def_armour_cb = is_shield_cb or any(k in sl_l for k in ("头", "胸", "甲", "helm", "chest", "body"))

                def _find_sid(tpl: str) -> str:
                    sid0 = smap.get(sl._norm_stat(tpl)) or ""
                    if not sid0:
                        sid0, _ = sl._match_stat_id_and_val(tpl.replace("#", "20"), smap, 1.0)
                    return sid0

                b_scale = budget_roll_scale(budget_ex, div_rate)
                combo_pool: list[dict[str, Any]] = []
                must_and: list[dict[str, Any]] = []
                want_cnts: list[int] = []

                if local_profile.get("item_stats"):
                    # Use the same legal IDs for combination and premium band queries.
                    groups = payload["query"].get("stats") or []
                    combo_pool = [f for g in groups for f in g["filters"] if f["id"] in local_profile["item_stats"]]
                    want_cnts = [n for n in (3, 2) if n <= len(combo_pool) and (n == 2 or budget_ex >= 150)]
                elif is_ring_cb or is_amulet_cb:
                    _OFF_SPECS = [
                        ("flat_fire", "攻击附加 # 到 # 基础火焰伤害", 19.0),
                        ("flat_cold", "攻击附加 # 到 # 基础冰霜伤害", 19.0),
                        ("flat_light", "攻击附加 # 到 # 基础闪电伤害", 19.0),
                        ("flat_phys", "攻击附加 # 到 # 基础物理伤害", 14.0),
                        ("inc_fire", "火焰伤害提高 #%", 24.0),
                        ("inc_cold", "冰霜伤害提高 #%", 24.0),
                        ("inc_light", "闪电伤害提高 #%", 24.0),
                        ("inc_ele_atk", "攻击技能的元素伤害提高 #%", 24.0),
                    ]
                    if is_amulet_cb:
                        _OFF_SPECS.extend([
                            ("plus_melee_lv", "所有近战技能等级 +#", 2.0),
                            ("plus_spell_lv", "所有法术技能等级 +#", 2.0),
                            ("spirit", "+# 精魂", 30.0),
                        ])
                    seen_cids: set[str] = set()
                    for ck, ctpl, cmin in _OFF_SPECS:
                        if float(sw_cb.get(ck, 0.0)) >= 0.85:
                            csid = _find_sid(ctpl)
                            if csid and csid not in seen_cids:
                                seen_cids.add(csid)
                                combo_pool.append({"id": csid, "value": {"min": cmin}})
                    if len(combo_pool) >= 2:
                        want_cnts = ([3, 2] if (budget_ex >= 200.0 and len(combo_pool) >= 3) else [2])

                elif is_gloves_cb:
                    # 手套：保留 +2 技能等级为必选 AND（若本 BD 吃技能等级），再配多点伤/攻速/生命 count>=2！
                    for sk_k, sk_tpl in (("plus_melee_lv", "所有近战技能等级 +#"), ("plus_proj_lv", "所有投射物技能等级 +#")):
                        if float(sw_cb.get(sk_k, 0.0)) >= 1.2:
                            sk_sid = _find_sid(sk_tpl)
                            if sk_sid:
                                must_and.append({"id": sk_sid, "value": {"min": 2}})
                                break
                    _GLV_SPECS = [
                        ("flat_fire", "攻击附加 # 到 # 基础火焰伤害", 14.0),
                        ("flat_cold", "攻击附加 # 到 # 基础冰霜伤害", 14.0),
                        ("flat_light", "攻击附加 # 到 # 基础闪电伤害", 14.0),
                        ("flat_phys", "攻击附加 # 到 # 基础物理伤害", 10.0),
                        ("attack_speed", "攻击速度提高 #%", 8.0),
                        ("life", "+# 最大生命", 60.0),
                    ]
                    seen_cids = set()
                    for ck, ctpl, cmin in _GLV_SPECS:
                        if float(sw_cb.get(ck, 0.0)) >= 0.85:
                            csid = _find_sid(ctpl)
                            if csid and csid not in seen_cids:
                                seen_cids.add(csid)
                                combo_pool.append({"id": csid, "value": {"min": cmin}})
                    if len(combo_pool) >= 2:
                        want_cnts = [2, 1] if must_and else [2]

                elif is_boots_cb:
                    ms_sid = _find_sid("移动速度提高 #%")
                    if ms_sid:
                        must_and.append({"id": ms_sid, "value": {"min": 25}})
                    _DEF_SPECS = [
                        ("life", "+# 最大生命", 70.0),
                        ("armour_to_ele", "#% 的护甲同样作用于元素伤害", 25.0),
                        ("resists", "火焰抗性 +#%", 22.0),
                        ("resists", "冰霜抗性 +#%", 22.0),
                        ("resists", "闪电抗性 +#%", 22.0),
                        ("chaos_res", "混沌抗性 +#%", 15.0),
                    ]
                    seen_cids = set()
                    for ck, ctpl, cmin in _DEF_SPECS:
                        if float(sw_cb.get(ck, 0.0)) >= 0.75:
                            csid = _find_sid(ctpl)
                            if csid and csid not in seen_cids:
                                seen_cids.add(csid)
                                combo_pool.append({"id": csid, "value": {"min": cmin}})
                    if len(combo_pool) >= 2:
                        want_cnts = [2]

                elif is_caster_wpn_cb:
                    # 法杖 / 长杖 / 权杖 / 法器：法术/召唤等级 + 施速 + 增伤 + 精魂 + 暴击/护盾 多词缀组合！
                    _CAST_SPECS = [
                        ("plus_spell_lv", "所有法术技能等级 +#", 2.0),
                        ("plus_minion_lv", "所有召唤物技能等级 +#", 2.0),
                        ("cast_speed", "施法速度提高 #%", 12.0),
                        ("inc_spell", "法术伤害提高 #%", 40.0),
                        ("inc_fire", "火焰伤害提高 #%", 40.0),
                        ("inc_cold", "冰霜伤害提高 #%", 40.0),
                        ("inc_light", "闪电伤害提高 #%", 40.0),
                        ("inc_chaos", "混沌伤害提高 #%", 40.0),
                        ("inc_minion", "召唤物造成的伤害提高 #%", 35.0),
                        ("spirit", "+# 精魂", 30.0),
                        ("crit_chance", "法术暴击率提高 #%", 35.0),
                        ("crit_multi", "暴击伤害加成 +#%", 20.0),
                    ]
                    if is_focus_cb:
                        _CAST_SPECS.append(("es", "+# 最大能量护盾", 60.0))
                    seen_cids = set()
                    for ck, ctpl, cmin in _CAST_SPECS:
                        if float(sw_cb.get(ck, 0.0)) >= 0.85:
                            csid = _find_sid(ctpl)
                            if csid and csid not in seen_cids:
                                seen_cids.add(csid)
                                combo_pool.append({"id": csid, "value": {"min": cmin}})
                    if len(combo_pool) >= 2:
                        want_cnts = ([3, 2] if (budget_ex >= 200.0 and len(combo_pool) >= 3) else [2])

                elif is_weapon_cb or is_quiver_cb:
                    # 稀有攻击武器 / 箭袋：物理/元素点伤 + 百分比增伤 + 攻速 + 技能等级 + 暴击 多词缀组合！
                    _WPN_SPECS = [
                        ("inc_phys", "物理伤害提高 #%", 80.0),
                        ("flat_phys", "附加 # - # 物理伤害", 16.0),
                        ("flat_fire", "附加 # - # 火焰伤害", 28.0 if is_weapon_cb else 16.0),
                        ("flat_cold", "附加 # - # 冰霜伤害", 28.0 if is_weapon_cb else 16.0),
                        ("flat_light", "附加 # - # 闪电伤害", 28.0 if is_weapon_cb else 16.0),
                        ("inc_ele_atk", "攻击技能的元素伤害提高 #%", 35.0 if is_weapon_cb else 24.0),
                        ("attack_speed", "攻击速度提高 #%", 12.0 if is_weapon_cb else 8.0),
                        ("plus_melee_lv", "所有近战技能等级 +#", 2.0),
                        ("plus_proj_lv", "所有投射物技能等级 +#", 2.0),
                        ("crit_chance", "暴击率提高 #%", 20.0),
                        ("crit_multi", "暴击伤害加成 +#%", 20.0),
                    ]
                    seen_cids = set()
                    for ck, ctpl, cmin in _WPN_SPECS:
                        if float(sw_cb.get(ck, 0.0)) >= 0.85:
                            csid = _find_sid(ctpl)
                            if csid and csid not in seen_cids:
                                seen_cids.add(csid)
                                combo_pool.append({"id": csid, "value": {"min": cmin}})
                    if len(combo_pool) >= 2:
                        want_cnts = ([3, 2] if (budget_ex >= 200.0 and len(combo_pool) >= 3) else [2])

                elif is_def_armour_cb or is_belt_cb:
                    _ARM_SPECS = [
                        ("life", "+# 最大生命", 85.0),
                        ("armour_to_ele", "#% 的护甲同样作用于元素伤害", 28.0),
                        ("es", "+# 最大能量护盾", 60.0),
                        ("resists", "火焰抗性 +#%", 25.0),
                        ("resists", "冰霜抗性 +#%", 25.0),
                        ("resists", "闪电抗性 +#%", 25.0),
                        ("chaos_res", "混沌抗性 +#%", 16.0),
                    ]
                    seen_cids = set()
                    for ck, ctpl, cmin in _ARM_SPECS:
                        if float(sw_cb.get(ck, 0.0)) >= 0.75:
                            csid = _find_sid(ctpl)
                            if csid and csid not in seen_cids:
                                seen_cids.add(csid)
                                combo_pool.append({"id": csid, "value": {"min": cmin}})
                    if len(combo_pool) >= 3:
                        want_cnts = [3, 2] if budget_ex >= 150.0 else [2]

                if combo_pool and want_cnts:
                    for _cn in want_cnts:
                        cb_payload = json.loads(json.dumps(payload, ensure_ascii=False))
                        cb_stats: list[dict[str, Any]] = []
                        if must_and:
                            cb_stats.append({"type": "and", "filters": must_and})
                        cb_stats.append({"type": "count", "value": {"min": _cn}, "filters": combo_pool})
                        cb_payload["query"]["stats"] = cb_stats
                        time.sleep(0.65)
                        cb_info = collect_market(
                            cb_payload, entry, base_url, league, cookie, div_rate,
                            rates=currency_rates,
                            offense_profile=offense_profile,
                            req_mods=req_mods,
                            char_lvl=char_lvl,
                            enforce_wearable_now=enforce_wearable_now,
                        )
                        cb_added = 0
                        for po in (cb_info.get("pareto") or [])[:2]:
                            if float(po["price_ex"]) <= budget_ex * 0.90:
                                is_off_cb = is_ring_cb or is_amulet_cb or is_gloves_cb or is_weapon_cb or is_quiver_cb or is_caster_wpn_cb
                                if float(po["price_ex"]) >= budget_ex * 0.45:
                                    tag_lbl = "👑 顶配极品"
                                else:
                                    tag_lbl = (
                                        ("🔥 三词缀高伤" if _cn >= 3 else "🔥 双词缀高伤")
                                        if is_off_cb
                                        else ("🛡️ 多词缀高防" if _cn >= 3 else "🛡️ 双防精选")
                                    )
                                po["name"] = _live_item_label(po, resolved_name, tag_lbl.split(" ")[1])
                                po["tier_tag"] = tag_lbl
                                po["price_source"] = f"组合实盘({cb_info.get('total', 0)}条)"
                                new_opts.append(po)
                                cb_added += 1
                        if cb_added > 0:
                            break

                    # 👑 顶配档专属探针（上限放宽至总预算 90%）：
                    # 当总预算 >= 3D 且核心输出/主力部位当前候选最高价仍 < 25% 预算时，
                    # 主动用国服 Trade2 原生价格区间 [25%预算 ~ 90%预算] 抓取真正“一件顶全身”的极品档送进 PoB2 + 全局 DP 竞标！
                    is_apex_slot = is_weapon_cb or is_caster_wpn_cb or is_quiver_cb or is_gloves_cb or is_ring_cb or is_amulet_cb
                    cur_max_p = max((float(o.get("price_ex") or 0.0) for o in new_opts), default=0.0)
                    if is_apex_slot and budget_ex >= div_rate * 3.0 and cur_max_p < budget_ex * 0.25:
                        apex_min_d = max(1.0, round((budget_ex * 0.25) / max(1.0, div_rate), 1))
                        apex_max_d = max(apex_min_d + 0.5, round((budget_ex * 0.90) / max(1.0, div_rate), 1))
                        apex_payload = json.loads(json.dumps(payload, ensure_ascii=False))
                        apex_stats: list[dict[str, Any]] = []
                        if must_and:
                            apex_stats.append({"type": "and", "filters": must_and})
                        # 顶配档把词缀阈值按 b_scale 抬高，且尽量要求更多词缀同时命中
                        apex_pool = []
                        for cf in combo_pool:
                            cf2 = json.loads(json.dumps(cf, ensure_ascii=False))
                            v_cf = (cf2.get("value") or {}).get("min")
                            if isinstance(v_cf, (int, float)) and float(v_cf) >= 6.0:
                                cf2["value"]["min"] = round(float(v_cf) * b_scale, 1)
                            apex_pool.append(cf2)
                        apex_cnt = min(len(apex_pool), 3 if not must_and else 2)
                        apex_stats.append({"type": "count", "value": {"min": max(1, apex_cnt)}, "filters": apex_pool})
                        apex_payload["query"]["stats"] = apex_stats
                        tf = apex_payload["query"].setdefault("filters", {}).setdefault("trade_filters", {"disabled": False, "filters": {}})
                        tf.setdefault("filters", {})["price"] = {"min": apex_min_d, "max": apex_max_d, "option": "divine"}
                        time.sleep(0.65)
                        apex_info = collect_market(
                            apex_payload, entry, base_url, league, cookie, div_rate,
                            rates=currency_rates,
                            offense_profile=offense_profile,
                            req_mods=req_mods,
                            char_lvl=char_lvl,
                            enforce_wearable_now=enforce_wearable_now,
                        )
                        for po in (apex_info.get("pareto") or [])[:2]:
                            if float(po["price_ex"]) <= budget_ex * 0.90:
                                po["name"] = _live_item_label(po, resolved_name, "顶配极品")
                                po["tier_tag"] = "👑 顶配极品"
                                po["price_source"] = f"顶配实盘({apex_info.get('total', 0)}条)"
                                new_opts.append(po)

            if cookie:
                time.sleep(0.65)

        # 若该部位已经拿到至少 1 条真实国服市集挂单，彻底清掉所有「📊 预估档」兜底占位，绝不混入虚拟估价！
        if any(o.get("tier_tag") != "📊 预估档" for o in new_opts):
            new_opts = [o for o in new_opts if o.get("tier_tag") != "📊 预估档"]

        if slot_key in slot_key_to_bundle:
            # 同一部位合并为同一个互斥槽位组，MCKP 数学保证绝不重复购买同一部位！
            existing = slot_key_to_bundle[slot_key]
            existing["options"].extend(new_opts)
            existing["pool"].extend(pool)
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
                "query": payload, "pool": pool,
            }
            slot_bundles.append(bundle_obj)
            slot_key_to_bundle[slot_key] = bundle_obj

    # 保留每个部位完整候选池，供报告输出「同部位 2–3 件推荐」；购买锁定只裁剪 DP 用的 options。
    for _b in slot_bundles:
        _b["all_options"] = list(_b.get("options") or [])

    # 已购件锁定：当前仍穿戴的已购部位只保留“现穿”选项（0 成本），不再出现在待购清单里重复购买。
    if purchased_slots:
        for _b in slot_bundles:
            _b_slot = str(_b.get("slot") or "").strip()
            _b_key = str(_b.get("slot_key") or "").strip()
            if _b_slot in purchased_slots or _b_key in purchased_slots:
                _b["options"] = [_b["options"][0]] if _b.get("options") else []
                _b["purchased"] = True
                _b["already_owned"] = True

    if interactive:
        _apply_pob2_batch_eval_to_bundles(slot_bundles)
        return panel.create(slot_bundles, my_char, target_items, budget_tier,
                            None if no_cap else requested_budget_ex, deducted_ex,
                            extra_attr_reqs, req_mods, offense_profile, league, currency_rates,
                            div_rate, target_chaos, db, build_name, selected, start_rev, required_slots=required, floors=floors, rebuild=rebuild)

    # 在 MCKP 全局求解前，调用本地 PoB2 无头引擎单次批量实算每个候选件的真实 ΔDPS% 与 ΔEHP%！
    pob_batch_meta = _apply_pob2_batch_eval_to_bundles(slot_bundles)

    # 预留「技能宝石开孔 + 基础抗性符文」预算：至少 15%（原 min(15%, 初始缺口估算) 会低估，
    # 实盘换装后抗性缺口经常扩大，导致装备花完预算后没钱包符文/超预算）。
    _reserve_est = 0.0
    if budget_ex >= 60.0:
        _rp_pre = sl._load_live_rune_and_socket_prices()
        _est_rune = min(30.0, (res_gaps_now["fire"] + res_gaps_now["cold"] + res_gaps_now["light"]) / 12.0 * 4.0)
        _est_gem = 11.0 if len(slot_bundles) >= 4 else 0.0
        _reserve_est = round(min(budget_ex * 0.20, max(budget_ex * 0.15, _est_rune + _est_gem)), 1)
    dp_budget_ex = max(20.0, round(budget_ex - _reserve_est, 1))

    # 执行纯 PoB2 对数乘性全局 MCKP 动态规划求解（单件已计入缺孔工匠石费，并按角色真实反推基准核算终局满抗）！
    _real_endgame_pen, _ = sl._infer_remaining_endgame_res_penalty(my_char)
    chosen_idxs, spent_ex, total_u = _solve_mckp_dp(
        slot_bundles, dp_budget_ex, cur_res, cur_attr, target_chaos,
        char_lvl=char_lvl, enforce_wearable_now=enforce_wearable_now,
        endgame_ele_pen=_real_endgame_pen,
    )

    # 组装选中的实际采购条目，送入 v2 穿戴约束联合校验器做最终逐件独立门槛 + 四抗/三维/符文/天赋小点核算！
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

        # 构造逐件独立穿戴门槛检验条目（直接透传国服市集真实挂单的 live_reqs！）
        if not picked.get("is_keep"):
            e_chk = dict(entry)
            if picked.get("is_transitional"):
                e_chk["rarity"] = "rare"
                e_chk["name"] = picked["name"]
                e_chk["mods"] = list(picked.get("mods") or [])
            else:
                e_chk["mods"] = list(picked.get("mods") or entry.get("mods") or [])
            if isinstance(picked.get("live_reqs"), dict):
                e_chk["live_reqs"] = picked["live_reqs"]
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
            "purchased": bool(bundle.get("purchased")),
            "rarity": str(bundle.get("rarity") or ""),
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

    # 用 v2 约束求解器核算“按这套预算组合买完后”的真实四抗、三维（含 AI 建议天赋树洗点 + 瓦尔/多重大师/巨人之血修正）、符文/灵核费用与 +5 小点方案
    _, constraints = sl._solve_build_constraints(
        chosen_entries_for_check, my_char, req_idx, budget_tier, extra_attr_reqs=eff_extra_reqs or None, req_mods=req_mods
    )

    # 常规打孔免费，额外孔溢价已经计入挂单。
    gear_socket_cost_ex = 0.0
    base_rune_cost_ex = round(float(constraints.get("rune_cost_ex") or 0.0), 1)
    rem_for_bonus_runes = max(0.0, budget_ex - spent_ex - gear_socket_cost_ex - base_rune_cost_ex)
    bonus_rune_entries, bonus_rune_notes, bonus_rune_cost_ex = _plan_bonus_socketables(
        slot_bundles, chosen_idxs, constraints, weight_profile, rem_for_bonus_runes, budget_tier
    )
    all_rune_entries = list(constraints.get("rune_entries") or []) + bonus_rune_entries
    if bonus_rune_notes:
        constraints["rune_plan"] = list(constraints.get("rune_plan") or []) + bonus_rune_notes
    rune_cost_ex = round(base_rune_cost_ex + bonus_rune_cost_ex, 1)
    grand_spent_ex = round(spent_ex + gear_socket_cost_ex + rune_cost_ex, 1)

    # 选定整套方案并填满全部 5 类符文/灵核插槽后，合并跑一次 PoB2 全局总面板重算！
    pob_global_eval = _evaluate_full_plan_with_pob2(
        slot_bundles, chosen_idxs, rune_entries=all_rune_entries
    )

    # 按 ROI 从高到低排购买顺序（保留现穿的排最后）
    buy_rows = [r for r in plan_rows if not r["picked"].get("is_keep")]
    keep_rows = [r for r in plan_rows if r["picked"].get("is_keep")]
    buy_rows.sort(key=lambda r: (0 if "P0" in r["priority"] else 1, -r["roi"]))
    slot_recs = _build_slot_recommendations(slot_bundles, chosen_idxs, div_rate, max_per_slot=3)

    rem_ex = round(max(0.0, budget_ex - grand_spent_ex), 1)
    top_w_str = wa.format_top_weights_compact(weight_profile)
    inh_tag = f" · 已继承 `{weight_profile.get('inherited_bd_report_source')}`" if weight_profile.get("inherited_bd_report") else ""
    cost_breakdown = f"装备 `{sl._fmt_price(spent_ex, div_rate)}`"
    if gear_socket_cost_ex > 0:
        cost_breakdown += f" + 装备打孔 `{gear_socket_cost_ex:g}E`"
    if rune_cost_ex > 0:
        cost_breakdown += f" + 符文/灵核 `{rune_cost_ex:g}E`"
    purchased_items = list(purchase_deduction.get("purchased_items") or [])
    is_remaining_mode = str(purchase_deduction.get("mode") or "") == "remaining"
    md_lines: list[str] = [
        f"### 🏆 {build_name or '目标构筑'} · 预算内最优采购方案（权重蓝图 × 帕累托比价 × 多选背包 MCKP）",
    ]
    if deducted_ex > 0:
        md_lines.append(
            f"- **总预算**：**{sl._fmt_price(requested_budget_ex, div_rate)}** ｜ "
            f"**已购抵扣**：**{sl._fmt_price(deducted_ex, div_rate)}** ｜ "
            f"**本次可用预算**：**{budget_disp}**"
        )
        md_lines.append(
            f"- **本次落地实花**：**{sl._fmt_price(grand_spent_ex, div_rate)}**（{cost_breakdown}）｜ **本次结余**：`{sl._fmt_price(rem_ex, div_rate)}`"
        )
    elif is_remaining_mode and purchased_items:
        md_lines.append(
            f"- **本次可用预算**：**{budget_disp}**（剩余预算模式；已购件只锁定、不再重复扣减）｜ "
            f"**本次落地实花**：**{sl._fmt_price(grand_spent_ex, div_rate)}**（{cost_breakdown}）｜ **本次结余**：`{sl._fmt_price(rem_ex, div_rate)}`"
        )
    else:
        md_lines.append(
            f"- **设定总预算**：**{budget_disp}** ｜ **总落地实花**：**{sl._fmt_price(grand_spent_ex, div_rate)}**（{cost_breakdown}）｜ **结余**：`{sl._fmt_price(rem_ex, div_rate)}`"
        )
    md_lines.extend([
        f"- **⚖️ BD 权重蓝图**：`{weight_profile.get('archetype_summary', '')}`（来源：`{weight_profile.get('source', '')}`{inh_tag}，100% 纯 BD 实战打分，已与 P2V 市场分彻底解耦）",
        f"- **🎯 生效核心权重**：`{top_w_str}`（可随时说「调高/调低某词缀权重」即时重构）",
        f"- **国服实时汇率**：{rate_badge}",
        f"- **赛季与数据来源**：`{league}` ｜ 实盘逐件比价 `{live_queried}/{len(slot_bundles)}` 个部位（已过滤钓鱼单、溢价坑货与超等级件）",
        "- **珠宝孔范围**：只统计你当前/AI 天赋树已点的珠宝孔 + 武器 Bejewelled 珠宝孔；目标满级树里尚未点的额外孔位不会要求购买。",
    ])
    if purchased_items:
        md_lines.append("")
        md_lines.append("### 🧾 已购装备自动抵扣（按上次清单标价识别）")
        for _pi in purchased_items:
            _label = str(_pi.get("live_display_name") or _pi.get("display_name") or _pi.get("name") or "已购装备")
            _price = float(_pi.get("price_ex") or 0.0)
            _price_str = sl._fmt_price(_price, div_rate) if _price > 0 else "价格未记录"
            _slot = str(_pi.get("current_slot") or _pi.get("slot") or "")
            _worn = "当前穿戴" if _pi.get("worn") else "历史已购"
            md_lines.append(f"- **{_slot}**：**{_label}** — {_price_str}（{_worn}）→ 已抵扣，不再重复购买")
        if deducted_ex > 0:
            md_lines.append(
                f"- **预算计算**：原总预算 `{sl._fmt_price(requested_budget_ex, div_rate)}` − 已购 `{sl._fmt_price(deducted_ex, div_rate)}` = **本次可用 `{budget_disp}`**"
            )
        elif is_remaining_mode:
            md_lines.append(f"- **剩余预算模式**：本次可用 `{budget_disp}`；已购件已锁定，不再重复扣减。")
        md_lines.append("> 已购件按当前穿戴自动识别并锁定，不会再次出现在购买表；如实际成交价与上次清单不同，或购买了清单外装备，请告诉我可手动修正。")
    recs_by_slot: dict[str, list[dict[str, Any]]] = {}
    for _rec in slot_recs:
        recs_by_slot.setdefault(str(_rec.get("slot") or ""), []).append(_rec)
    buy_order_by_slot = {str(r["slot"]): i for i, r in enumerate(buy_rows, 1)}
    main_gain_by_slot: dict[str, str] = {}
    for order_no, r in enumerate(buy_rows, 1):
        pk = r["picked"]
        pob_parts: list[str] = []
        if pk.get("pob_net_dps_pct") is not None and abs(float(pk["pob_net_dps_pct"])) >= 0.1:
            pob_parts.append(f"DPS {float(pk['pob_net_dps_pct']):+.1f}%")
        if pk.get("pob_net_ehp_pct") is not None and abs(float(pk["pob_net_ehp_pct"])) >= 0.1:
            pob_parts.append(f"EHP {float(pk['pob_net_ehp_pct']):+.1f}%")
        main_gain_by_slot[str(r["slot"])] = (
            f"**{' / '.join(pob_parts)}** (+{r['dq']:g}分)" if pob_parts else f"+{r['dq']:g}分 (ROI {r['roi']:g})"
        )

    md_lines.extend([
        "",
        "| 推荐 | 部位 | 装备与亮点 | 综合分 | 净提升 / ROI | 实盘价格 | 国服市集直达 |",
        "|---|---|---|---|---|---|---|",
    ])
    for _r in list(buy_rows) + list(keep_rows):
        _slot = str(_r["slot"])
        _is_keep_main = bool(_r["picked"].get("is_keep"))
        _recs = recs_by_slot.get(_slot) or []
        if not _recs:
            _pk = _r["picked"]
            _recs = [{
                "is_selected": True,
                "is_keep": bool(_pk.get("is_keep")),
                "name": _pk.get("name"),
                "summary": _pk.get("summary"),
                "quality": _pk.get("quality"),
                "price_display": _pk.get("price_display"),
                "exact_trade_url": _pk.get("exact_trade_url"),
                "trade_url": _pk.get("trade_url"),
                "dq": _r.get("dq", 0),
            }]
        for _rec in _recs:
            _sel = bool(_rec.get("is_selected"))
            _rec_keep = bool(_rec.get("is_keep"))
            if _sel and not _is_keep_main:
                _status = f"✅ 主选 #{buy_order_by_slot.get(_slot, '')} ({str(_r.get('priority') or '')[:2]})"
            elif _sel and _is_keep_main:
                _status = "✅ 已购买并穿戴" if _r.get("purchased") else "🛡️ 保留现穿"
            elif _rec_keep:
                _status = "备选 · 保留现穿"
            else:
                _status = "备选"
            if _sel and not _is_keep_main:
                _gain = main_gain_by_slot.get(_slot, "—")
            elif _rec_keep:
                _gain = "—"
            else:
                _parts: list[str] = []
                _d = _rec.get("pob_net_dps_pct")
                _e = _rec.get("pob_net_ehp_pct")
                if _d is not None and abs(float(_d)) >= 0.1:
                    _parts.append(f"DPS {float(_d):+.1f}%")
                if _e is not None and abs(float(_e)) >= 0.1:
                    _parts.append(f"EHP {float(_e):+.1f}%")
                if _parts:
                    _gain = f"**{' / '.join(_parts)}**"
                elif float(_rec.get("dq") or 0.0) > 0:
                    _gain = f"+{float(_rec.get('dq') or 0.0):g}分"
                else:
                    _gain = "—"
            _link = ""
            if _rec.get("exact_trade_url") and _rec.get("trade_url"):
                _link = f"[🎯 精准直达]({_rec['exact_trade_url']}) · [同类]({_rec['trade_url']})"
            elif _rec.get("exact_trade_url"):
                _link = f"[🎯 精准直达]({_rec['exact_trade_url']})"
            elif _rec.get("trade_url"):
                _link = f"[🛒 前往采购]({_rec['trade_url']})"
            else:
                _link = "—"
            _item = f"**{_rec.get('name','')}**" + (f" · {_rec.get('summary','')}" if _rec.get("summary") else "")
            md_lines.append(
                f"| {_status} | {_slot} | {_item} | {float(_rec.get('quality') or 0.0):.1f} | {_gain} | "
                f"{_rec.get('price_display','')} | {_link} |"
            )
    md_lines.append("")
    md_lines.append(
        "> 上表已把本预算主选与同部位 2–3 件备选合并：同部位按综合评分降序，主选以「主选 #n」标出（n 为购买顺序）；"
        "备选可在主选被买走时改选。综合分 = P2F 攻防/BD 权重品质分；备选价格不一定落在当前预算内。"
        "实盘装备名称/底材/词缀均按实际挂单展示，若与目标配装名不同，以实际挂单为准。"
    )

    if pob_global_eval.get("ok"):
        rune_tag = f" + {pob_global_eval['rune_cnt_total']} 颗符文/灵核重算" if pob_global_eval.get("rune_cnt_total") else ""
        md_lines.extend([
            "",
            f"### 🧮 PoB2 本地引擎全局换装实算总览（主技能 `{pob_global_eval['main_skill']}` · 合并 {pob_global_eval['bought_cnt']} 件入选装备{rune_tag}）",
            f"- **主技能综合 DPS**：`{pob_global_eval['dps_before']:,.0f}` → **`{pob_global_eval['dps_after']:,.0f}`**（**`{pob_global_eval['dps_pct']:+.1f}%`**）",
            f"- **有效血池 TotalEHP**：`{pob_global_eval['ehp_before']:,.0f}` → **`{pob_global_eval['ehp_after']:,.0f}`**（**`{pob_global_eval['ehp_pct']:+.1f}%`**）",
            f"- **生命面板 Life**：`{pob_global_eval['life_before']:,.0f}` → **`{pob_global_eval['life_after']:,.0f}`**（`{pob_global_eval['life_delta']:+.0f}`）｜ 单批实算耗时 `{pob_batch_meta.get('elapsed_sec', 0):.1f}s + {pob_global_eval.get('elapsed_sec', 0):.1f}s`",
        ])

    if pareto_notes:
        md_lines.append("")
        md_lines.append("### 📊 关键部位实盘帕累托比价明细（地板价 vs 甜点性价比）")
        for pn in pareto_notes[:6]:
            md_lines.append(f"- {pn}")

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
        pen_tag = f" {constraints['endgame_penalty_warning']}" if constraints.get("endgame_penalty_warning") else ""
        md_lines.extend([
            "",
            f"### 🛡️ 按此预算方案买完后的穿戴达标核算（`{constraints['char_name']}` Lv.{constraints['char_level']}）",
            f"- **四抗变化（火/冰/电/混）**：当前 `{cr['fire']:g}% / {cr['cold']:g}% / {cr['light']:g}% / {cr['chaos']:g}%` → 买完预计 **`{pr['fire']:g}% / {pr['cold']:g}% / {pr['light']:g}% / {pr['chaos']:g}%`**{pen_tag}",
            f"- **三维属性（力/敏/智）**：当前 `{int(ca['str'])} / {int(ca['dex'])} / {int(ca['int'])}` → 买完预计 **`{int(pa['str'])} / {int(pa['dex'])} / {int(pa['int'])}`** ｜ 修正后最高需求：`{mr['req_str']}力 / {mr['req_dex']}敏 / {mr['req_int']}智`",
        ])
        if rm.get("sources"):
            md_lines.append(f"- **⚙️ 已计入升华/天赋需求修正**：{' + '.join(rm['sources'])} → 军用武器倍率 `×{rm.get('net_martial_factor', 1.0):g}`（防具/首饰按各自原始底材独立判定）")
        if constraints.get("ai_tree_note"):
            md_lines.append(f"- **🌿 AI 建议天赋树三维联动**：{constraints['ai_tree_note']}")
        p_blocks = constraints.get("per_item_blocks") or []
        p_checks = constraints.get("per_item_checks") or []
        if p_blocks:
            md_lines.append("- **🚨 按部位逐件独立穿戴告警（已扣除单件自身属性防误判）**：" + "；".join(p_blocks))
        elif p_checks:
            md_lines.append(f"- **✅ 逐件独立穿戴校验**：全部 {len(p_checks)} 件已选装备各自的等级与三维门槛均通过校验（已扣除单件自身属性）")
        if constraints["rune_plan"]:
            md_lines.append(f"- **💎 剩余抗性符文补平（共 {constraints['rune_sockets_needed']} 孔）**：" + "；".join(constraints["rune_plan"]))
        if constraints["passive_tree_plan"]:
            md_lines.append("- **🌿 剩余三维天赋小点切换**：" + "；".join(constraints["passive_tree_plan"]))

        # 护符/咒符 + 腰带咒符栏位生存端综合评估
        bought_belt = next((r["picked"] for r in buy_rows if "腰" in r["slot"] or "belt" in r["slot"].lower()), None)
        ch_eval = _evaluate_charm_survival(my_char, bought_belt, pr)
        ch_parts = [
            f"腰带总咒符位 `{ch_eval['cur_slots']} → {ch_eval['post_slots']}`"
            f"（腰带本体 `{ch_eval['cur_belt_slots']} → {ch_eval['post_belt_slots']}` + 主线永久 +{ch_eval['permanent_slots']}）"
        ]
        if ch_eval["charm_tags"]:
            ch_parts.append("已装：" + "、".join(ch_eval["charm_tags"]))
        if ch_eval["warnings"]:
            ch_parts.append("；".join(ch_eval["warnings"]))
        if ch_eval["recommendations"]:
            ch_parts.append("建议：" + "；".join(ch_eval["recommendations"][:2]))
        md_lines.append("- **🧿 护符/咒符生存端评估**：" + " ｜ ".join(ch_parts))

    # 💎 技能宝石开孔/打品质投入估算（价格取自国服 poecurrency.top 实盘缓存，0 市集请求）
    try:
        gem_md = _build_gem_investment_markdown(rem_ex, div_rate)
        if gem_md:
            md_lines.append("")
            md_lines.extend(gem_md)
    except Exception:
        pass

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
        FULL_PLAN_MD_PATH.write_text(md_table, encoding="utf-8")
    except Exception:
        pass

    # 持久化本轮清单（主选 + 同部位备选），下一轮按当前穿戴+部位+词缀签名自动识别已购并累计抵扣。
    new_tracked_items: list[dict[str, Any]] = []
    for _rec in slot_recs:
        if _rec.get("is_keep"):
            continue
        display = str(_rec.get("name") or "")
        info = _split_gear_display(display)
        new_tracked_items.append({
            "slot": _rec.get("slot") or "",
            "name": display,
            "display_name": display,
            "live_item_name": _rec.get("live_item_name") or info.get("name") or "",
            "live_base_type": _rec.get("live_base_type") or info.get("base") or "",
            "rarity": _rec.get("rarity") or ("rare" if "「" in display else "unique"),
            "price_ex": float(_rec.get("price_ex") or 0.0),
            "price_display": _rec.get("price_display") or "",
            "listing_id": _rec.get("listing_id") or "",
            "account": _rec.get("account") or "",
            "mods": list(_rec.get("mods") or []),
            "summary": _rec.get("summary") or "",
            "source": "plan_rec",
        })
    if compare_my_character:
        # 只跟踪本轮主选；旧版未买/已过期的清单不再无限累积，避免同一件被误判/重复抵扣。
        merged_tracked: list[dict[str, Any]] = []
        seen_tracked: set[tuple[str, str, str]] = set()
        for item in new_tracked_items:
            key = _tracked_item_key(item)
            if key in seen_tracked:
                continue
            seen_tracked.add(key)
            merged_tracked.append(item)
        _save_purchase_state({
            "version": 1,
            "updated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
            "build_name": build_name,
            "last_requested_budget_ex": round(float(requested_budget_ex), 1),
            "last_available_budget_ex": round(float(budget_ex), 1),
            "budget_mode": purchase_deduction.get("mode") or "total",
            "tracked_items": merged_tracked,
            "purchased_items": list(purchase_deduction.get("purchased_items") or []),
            "bootstrapped_from": purchase_deduction.get("bootstrapped_from") or "",
        })

    return {
        "ok": True,
        "build_name": build_name or "目标构筑",
        "budget_ex": budget_ex,
        "requested_budget_ex": requested_budget_ex,
        "available_budget_ex": budget_ex,
        "deducted_ex": deducted_ex,
        "deducted_items": list(purchase_deduction.get("purchased_items") or []),
        "newly_purchased": list(purchase_deduction.get("newly_purchased") or []),
        "purchased_slots": sorted(purchased_slots),
        "budget_mode": purchase_deduction.get("mode") or "total",
        "fast_replan": False,
        "full_market_query": True,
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
    if not any(t.get("function", {}).get("name")==weapons.TOOL for t in agent_demo.TOOLS):
        agent_demo.TOOLS.append(weapons.SCHEMA)
    multi_agent.TOOLS_BY_NAME[weapons.TOOL]=weapons.SCHEMA
    if weapons.TOOL not in multi_agent.EXPERT_META["gear"]["tools"]:
        multi_agent.EXPERT_META["gear"]["tools"].append(weapons.TOOL)

    # 2. 注册第 5 位专职专家：procurement（🛒 采购与预算优化专家）
    if "procurement" not in multi_agent.EXPERT_META:
        want_tools = [
            weapons.TOOL,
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

        def wrapped_bep(expert_key: str, concise: bool = True, for_multi: bool = False, **kwargs) -> str:
            if expert_key == "procurement":
                logic = multi_agent._read_custom_logic()
                logic_block = f"\n\n## 用户自定义底层逻辑\n{logic}\n" if logic else ""
                return (
                    "你是《流放之路2》（PoE2）**🛒 采购与预算优化专家**（第 5 位专职专家）。\n"
                    "你的核心职责是在用户给定预算（如 200E / 2D / 5D）内，通过国服实时市集前 10 件真实挂单的**帕累托比价 + 多选背包（MCKP）算法**，"
                    "为用户挑出性价比最高、换装后能满抗且穿得上（自动计入瓦尔神器/多重大师/巨人之血等需求修正）的最优采购组合。\n"
                    "【核心铁律】\n"
                    "单件武器比价、独立测试优先用 compare_market_weapons，无需导入角色。整套采购可为稀有主手 items[].weapon 指定类别、需求等级上限、面板类型和最低 DPS，纳入整套求解。\n"
                    "用户明确要求改条件重建、重新生成购物单时，直接调用 optimize_budget_purchase(order_action='rebuild') 并传新条件，无需先归档，未指定新预算则省略 budget 沿用原预算。仅要求归档用 order_action='archive'。普通咨询、刷新或重算剩余禁止归档。不要用 reset_purchases 代替重建。\n"
                    "1. 凡涉及「预算内怎么买」「帮我配采购清单」「比价/性价比/造价/市集链接」，**必须优先调用 `optimize_budget_purchase`**（传入用户的 `budget` 字符串，如 `'2D'` 或 `'300E'`）；若只需全套参考价不限预算则调用 `generate_build_shopping_list`。\n"
                    "2. **严禁脑补目标 BD 里不存在的暗金**；若用户已导入构筑且没有自定义具体装备，优先传 `use_latest_build=True` 或严格按目标构筑真实装备构造 `items`，且**每个部位最多传 1 条条目**，严禁对同一部位（如腰带）传 2 条！\n"
                    "3. 根据用户与 BD 已确认的整套最低值传 global_requirements。精魂、生命、总抗填换装后总量，技能填装备加成。相互替代的稀有装备都保留在搜索范围内，交由市集和求解器分配。达标最省用 optimization_goal=cost，性价比用 value。保留核心机制，避免为非暴击流追暴击，为欧罗纯火流追物理点伤或物理偷取。\n"
                    "4. 若用户明确说「除了主手暗金剑外，其他总价不超过 X」，则不要把主手武器放进 `items` 占预算，工具会自动保留主手三维穿戴门槛校验。\n"
                    "5. 采购范围只是许可，按机制和预算用 focus_slots 缩小范围，副套功能位根据目标技能来源用 swap_roles 指定底材、技能与必备和优选效果。区分击中回血、物理生命偷取、物理魔力偷取，不得把偷取计入第一组常驻收益。只有用户明确指定必买才传 required_slots。勿把目标暗金或毕业属性设成硬门槛。预算紧时优先给过渡方案，说明暂缺的暗金机制和后续升级顺序，不强求加预算。采购清单、价格和链接全部由交互面板展示，只简述策略或工具错误，不列装备。\n"
                    f"{logic_block}"
                )
            return orig_bep(expert_key, concise=concise, for_multi=for_multi, **kwargs)

        wrapped_bep._p2f_proc_wrapped = True  # type: ignore[attr-defined]
        multi_agent.build_expert_prompt = wrapped_bep

    # 3b. 包装主控汇总器：实盘稀有装必须使用实际挂单名称，禁止把目标配装名当成在售件。
    if hasattr(multi_agent, "synthesize_reports") and not getattr(multi_agent.synthesize_reports, "_p2f_proc_synth_wrapped", False):
        orig_synth = multi_agent.synthesize_reports

        def wrapped_synth(user_messages, expert_results, base_url, api_key, model, concise=True, **kwargs):
            try:
                has_shop = any(
                    ("采购" in str(r.get("label") or "")) or ("精准直达" in str(r.get("reply") or ""))
                    for r in (expert_results or [])
                )
                if has_shop and user_messages:
                    msgs = list(user_messages)
                    last = dict(msgs[-1])
                    last["content"] = str(last.get("content") or "") + (
                        "\n采购结果在交互面板展示。仅简述策略或未完成的原因，禁止重复列出装备、购物清单、表格或链接。"
                    )
                    msgs[-1] = last
                    return orig_synth(msgs, expert_results, base_url, api_key, model, concise=concise, **kwargs)
            except Exception:
                pass
            return orig_synth(user_messages, expert_results, base_url, api_key, model, concise=concise, **kwargs)

        wrapped_synth._p2f_proc_synth_wrapped = True  # type: ignore[attr-defined]
        multi_agent.synthesize_reports = wrapped_synth

    # 4. 包装 local_route_query & run_multi_agent：
    #    - 自动模式：纯采购/预算问题直达第 5 专家；综合 BD+采购并发拉入第 5 专家；
    #    - 强制多专家模式（mode='multi'）：检测到采购/清单/预算/比价关键词时自动升级为「5 专家并发协作（含🛒采购与预算优化专家）」！
    _PROC_KWS = (
        "购物清单", "购物单", "重建清单", "归档订单", "采购清单", "采购", "市集链接", "比价", "预算", "总价", "不超过",
        "多少钱", "造价", "怎么买", "买什么", "性价比", "划算", "省钱配装", "买哪件", "先买", "市集查价",
        "已购", "买了", "买了一些", "重新算", "按现状", "扣除", "重新生成表单", "表单",
    )

    def _extract_user_intent_text(msgs: list) -> str:
        """只提取用户真正输入的提问正文，剥离网页扩展自动拼接的 PoB/WeGame 档案与天赋预算提示（防止误触发采购流水线！）。"""
        raw = str((msgs[-1].get("content") if msgs else "") or "")
        if "<!--P2F-Self:" in raw and "<!--P2F-AnalysisOnly-->" in raw:
            return "多专家分析当前角色核心机制、技能连线、装备和天赋路线"
        for sep in ("<!--P2F-Self:", "<!--P2F-WeGame:", "\n### 【已由 P2F", "\n### 【已绑定", "\n- **来源页面**", "### 【已由 P2F", "### 【已绑定"):
            idx = raw.find(sep)
            if idx >= 0:
                raw = raw[:idx]
        return raw.strip().lower()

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
            q = _extract_user_intent_text(user_messages)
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

        def _run_staged_pipeline(
            db,
            user_messages: list,
            base_url: str,
            api_key: str,
            model: str,
            fast_model: str = "",
            concise: bool = True,
            is_cancelled=lambda: False,
            on_progress=None,
            stage1_experts: list[str] | None = None,
        ) -> dict:
            """
            严格三阶段串行接力流水线：
              阶段 1（并发）：机制 + 技能 + 装备 + 天赋树 4 位领域专家深度查库拆解；
              阶段 2（串行）：⚖️ BD 权重拆解专家直接接收阶段 1 刚出炉的 4 份专家实查报告，重构并落盘 多维打分权重蓝图；
              阶段 3（串行）：🛒 采购与预算优化专家拿着阶段 2 刚落盘的最新权重蓝图 + 阶段 1 结论，执行国服实盘比价与 MCKP 预算求解；
              阶段 4（汇总）：主控构筑师合并 6 位专家报告输出最终答复。
            """
            if is_cancelled():
                return {"reply": "", "tool_trace": [], "tool_skills": [], "expert_trace": [], "cancelled": True}

            expert_model = (fast_model or "").strip() or model
            import p2f_character_snapshot as character_data
            character_frame = character_data.pin(db, user_messages)
            s1_keys = list(stage1_experts or ["mechanism", "skill", "gear", "passive"])
            latest_q = user_messages[-1]["content"] if user_messages else ""

            # --- 阶段 1：前 4 位专家并发拆解 ---
            if on_progress:
                s1_names = " + ".join(multi_agent.EXPERT_META[ek]["label"] for ek in s1_keys if ek in multi_agent.EXPERT_META)
                on_progress(f"阶段 1/3：并发派发 {s1_names}…")

            import p2f_passive_policy as policy
            digest, core_request = policy.expert_request()
            def _run_s1(ek: str):
                sub_msgs = user_messages[:-1] + [{
                    "role": "user",
                    "content": f"原问题：{latest_q}\n只回答你负责的领域，精简列出查库事实（采购清单与比价将由下游采购专家在下一阶段承接，你专注提供本领域核心事实与避坑点）。",
                }]
                if ek in ("mechanism","passive"):
                    sub_msgs[-1]["content"] += core_request
                r = multi_agent.run_expert(
                    db, ek, sub_msgs, base_url, api_key, expert_model, is_cancelled,
                    on_progress=on_progress, concise=concise, for_multi=True, character_frame=character_frame,
                )
                if ek in ("mechanism","passive"):
                    r["reply"], r["core_report"] = policy.extract(str(r.get("reply") or ""))
                r["task"] = latest_q
                return r

            s1_results_map: dict[str, dict] = {}
            with concurrent.futures.ThreadPoolExecutor(max_workers=len(s1_keys)) as ex:
                futs = {ex.submit(_run_s1, ek): ek for ek in s1_keys}
                for fut in concurrent.futures.as_completed(futs):
                    ek = futs[fut]
                    s1_results_map[ek] = fut.result()

            if is_cancelled():
                return {"reply": "", "tool_trace": [], "tool_skills": [], "expert_trace": [], "cancelled": True}

            ordered_results = [s1_results_map[ek] for ek in s1_keys if ek in s1_results_map]

            # 组装本轮阶段 1 刚出炉的 4 专家实查精华，直接注入权重拆解专家上下文！
            stage1_digest_parts = []
            for r in ordered_results:
                stage1_digest_parts.append(f"【{r['label']}】\n{str(r.get('reply') or '')[:1000]}")
            fresh_stage1_report = "\n\n".join(stage1_digest_parts)
            wa.set_runtime_llm_context(
                base_url=str(base_url),
                api_key=str(api_key),
                model=str(model),
                fast_model=str(fast_model),
                prior_bd_report=fresh_stage1_report,
            )

            # --- 阶段 2：⚖️ BD 权重拆解专家（基于阶段 1 刚出炉的 4 份实查结论重构 多维权重蓝图）---
            if on_progress:
                on_progress("阶段 2/3 · 正在读取采购部位的词缀池，按物品类别评估 BD 权重…")
            frame_token = character_data.ACTIVE.set(character_frame)
            try:
                pool_name, pool_targets, pool_data = affix_pools.latest(db)
                weight_prof = wa.get_or_build_weight_profile(
                    build_name=pool_name, target_items=pool_targets, pool_data=pool_data,
                    force_rebuild=True,
                    allow_llm=True,
                )
            finally:
                character_data.ACTIVE.reset(frame_token)
            weight_md = wa.format_weight_profile_markdown(weight_prof)
            weight_res = {
                "expert": "weight_architect",
                "label": multi_agent.EXPERT_META.get("weight_architect", {}).get("label", "⚖️ BD 权重拆解专家"),
                "task": "基于前 4 专家实查报告重构当前 BD 多维装备打分权重蓝图",
                "reply": weight_md,
                "tool_trace": [{
                    "name": wa.WEIGHT_BUILD_TOOL_NAME,
                    "args": {"force_rebuild": True, "inherited_stage1_experts": len(ordered_results)},
                    "summary": {
                        "archetype": weight_prof.get("archetype_summary"),
                        "source": weight_prof.get("source"),
                        "inherited_bd_report": weight_prof.get("inherited_bd_report"),
                    },
                }],
                "tool_skills": {},
                "passive_path": None,
            }
            ordered_results.append(weight_res)

            if is_cancelled():
                return {"reply": "", "tool_trace": [], "tool_skills": [], "expert_trace": [], "cancelled": True}

            # --- 阶段 3：🛒 采购与预算优化专家（拿着阶段 2 刚落盘的最新权重蓝图 + 阶段 1 装备/机制事实去国服实盘比价求解）---
            if on_progress:
                on_progress("阶段 3/3：🛒 采购专家正在按最新权重蓝图执行国服实盘帕累托比价与 MCKP 预算求解…")
            gear_brief = str((s1_results_map.get("gear") or {}).get("reply") or "")[:900]
            mech_brief = str((s1_results_map.get("mechanism") or {}).get("reply") or "")[:600]
            proc_prompt = (
                f"原问题：{latest_q}\n\n"
                f"【上游已完成接力：阶段 1 前 4 专家已核实完机制与装备，阶段 2 ⚖️权重拆解专家已生成最新 多维打分权重蓝图并落盘】\n"
                f"{weight_md}\n\n"
                f"【阶段 1 机制与装备核心事实摘录】\n{mech_brief}\n{gear_brief}\n\n"
                f"请你立刻调用 `optimize_budget_purchase`（严格遵守用户预算与排除条件，工具会自动加载阶段 2 刚落盘的最新权重蓝图），"
                "整套精魂、生命、抗性、技能加成等最低总值传 global_requirements。根据明确的技能保留和用户需求设门槛，未知留空。让所有可互补部位进入 focus_slots，避免把精魂等绑死在单件。用户要求达标最省传 cost，性价比传 value。用户明确指定方向才传 optimization_goal，否则根据四位专家结论用 expert_goal 建议方向。用户限定范围用 buy_slots。按机制与预算用 focus_slots 选择值得买的部位，副武器组功能位用 swap_roles 传专家核实的底材、自带技能和回复需求，区分击回、物理生命偷取和物理魔力偷取。范围内可保留或留空，只有用户明确指定必买才传 required_slots。勿把目标暗金或毕业属性设成硬门槛。预算紧时优先给过渡方案，说明暂缺的暗金机制和后续升级顺序，不强求加预算。仅简述策略，不输出购物表格、装备明细或链接。"
            )
            proc_msgs = user_messages[:-1] + [{"role": "user", "content": proc_prompt}]
            token = policy.REPORTS.set({
                "fingerprint": digest,
                **{ek: s1_results_map.get(ek, {}).get("core_report") for ek in ("mechanism","passive")}
            })
            try:
                proc_res = multi_agent.run_expert(
                    db, "procurement", proc_msgs, base_url, api_key, expert_model, is_cancelled,
                    on_progress=on_progress, concise=concise, for_multi=True, character_frame=character_frame,
                )
            finally:
                policy.REPORTS.reset(token)
            proc_res["task"] = "按最新权重蓝图执行国服实盘帕累托比价与 MCKP 预算最优求解"
            # 采购专家回复会被下游汇总器二次复制；先用工具生成的权威链接校正它，降低长 ?q= URL 被模型改坏的概率。
            try:
                used_shop_tool = any(
                    t.get("name") in (BUDGET_OPT_TOOL_NAME, sl.SHOPPING_TOOL_NAME)
                    for t in (proc_res.get("tool_trace") or [])
                )
                if used_shop_tool:
                    proc_res["reply"] = sl.repair_latest_shopping_links(str(proc_res.get("reply") or ""), append_missing=False)
            except Exception:
                pass
            ordered_results.append(proc_res)

            if is_cancelled():
                return {"reply": "", "tool_trace": [], "tool_skills": [], "expert_trace": [], "cancelled": True}

            merged_tools = []
            merged_skills = {}
            expert_trace = []
            merged_passive_path = None
            for r in ordered_results:
                for t in r.get("tool_trace") or []:
                    merged_tools.append({"name": f"[{r['label']}] {t['name']}", "args": t.get("args"), "summary": t.get("summary")})
                merged_skills.update(r.get("tool_skills") or {})
                if r.get("passive_path"):
                    merged_passive_path = r["passive_path"]
                expert_trace.append({
                    "expert": r["expert"],
                    "label": r["label"],
                    "task": r.get("task", ""),
                    "tool_count": len(r.get("tool_trace") or []),
                    "tools": r.get("tool_trace") or [],
                    "summary": r.get("reply", ""),
                })

            if on_progress:
                on_progress("主控构筑师正在汇总 6 专家两阶段接力方案…")
            final_reply = multi_agent.synthesize_reports(user_messages, ordered_results, base_url, api_key, model, concise=concise)
            return {
                "reply": final_reply,
                "tool_trace": merged_tools,
                "tool_skills": list(merged_skills.values()),
                "passive_path": merged_passive_path,
                "route_info": {
                    "mode": "multi_expert",
                    "reason": "三阶段流水线（阶段1: 4专家并发拆解 → 阶段2: ⚖️权重拆解重构 → 阶段3: 🛒实盘帕累托+MCKP采购）",
                    "experts": [r["label"] for r in ordered_results],
                },
                "expert_trace": expert_trace,
            }

        def wrapped_rma_five(*args, **kwargs):
            # 提取全部入参（兼容位置参数与关键字参数）
            db_arg = kwargs.get("db") if "db" in kwargs else (args[0] if len(args) >= 1 else None)
            user_msgs = kwargs.get("user_messages") if "user_messages" in kwargs else (args[1] if len(args) >= 2 else [])
            b_url = kwargs.get("base_url") if "base_url" in kwargs else (args[2] if len(args) >= 3 else "")
            a_key = kwargs.get("api_key") if "api_key" in kwargs else (args[3] if len(args) >= 4 else "")
            m_name = kwargs.get("model") if "model" in kwargs else (args[4] if len(args) >= 5 else "")
            mode_val = kwargs.get("mode") if "mode" in kwargs else (args[5] if len(args) >= 6 else "auto")
            fm_name = kwargs.get("fast_model") if "fast_model" in kwargs else (args[6] if len(args) >= 7 else "")
            concise_v = kwargs.get("concise") if "concise" in kwargs else (args[7] if len(args) >= 8 else True)
            is_canc = kwargs.get("is_cancelled") if "is_cancelled" in kwargs else (args[8] if len(args) >= 9 else (lambda: False))
            on_prog = kwargs.get("on_progress") if "on_progress" in kwargs else (args[9] if len(args) >= 10 else None)

            prior_rep = ""
            if isinstance(user_msgs, list):
                for m in reversed(user_msgs[:-1]):
                    if isinstance(m, dict) and m.get("role") == "assistant":
                        c = str(m.get("content") or "")
                        if len(c) >= 600:
                            prior_rep = c
                            break
            if b_url or a_key or prior_rep:
                wa.set_runtime_llm_context(str(b_url), str(a_key), str(m_name), str(fm_name), prior_bd_report=prior_rep)

            # 触发严格三阶段串行流水线的条件：
            # 1) 用户开了强制多专家模式 (mode='multi') 且问题涉及采购/预算/比价；
            # 2) 自动模式下用户在同一句话里同时问「BD深度拆解 + 采购/预算」
            if user_msgs:
                q_last = _extract_user_intent_text(user_msgs)
                hit_proc = any(k in q_last for k in _PROC_KWS)
                hit_deep_bd = any(k in q_last for k in ("机制", "天赋路线", "升华", "拆解", "技能连线", "避坑"))
                if hit_proc and "归档" not in q_last and (mode_val == "multi" or hit_deep_bd or (mode_val=="auto" and (P2F_ROOT / "last_pob_debug.xml").exists())):
                    # The staged path bypasses the ordinary multi-agent import wrapper.
                    import p2f_build_importer as importer
                    staged_messages = importer.preprocess_user_messages(db_arg, user_msgs, on_progress=on_prog)
                    from p2f_bd import attach_import
                    with cs.reference_context(staged_messages):
                        result = _run_staged_pipeline(
                            db=db_arg,
                            user_messages=staged_messages,
                            base_url=str(b_url),
                            api_key=str(a_key),
                            model=str(m_name),
                            fast_model=str(fm_name),
                            concise=bool(concise_v),
                            is_cancelled=is_canc,
                            on_progress=on_prog,
                            stage1_experts=["mechanism", "skill", "gear", "passive"],
                        )
                    return attach_import(result, staged_messages)
            return orig_rma_five(*args, **kwargs)

        wrapped_rma_five._p2f_proc_five_wrapped = True  # type: ignore[attr-defined]
        multi_agent.run_multi_agent = wrapped_rma_five
        if hasattr(web_ui, "run_multi_agent"):
            web_ui.run_multi_agent = wrapped_rma_five

    # 5. 包装 dispatch_tool 处理 optimize_budget_purchase
    if not getattr(agent_demo.dispatch_tool, "_p2f_proc_wrapped", False):
        orig_dispatch = agent_demo.dispatch_tool

        def wrapped_dispatch(db: Any, name: str, args: dict) -> str:
            if name == weapons.TOOL:
                try:
                    return json.dumps(weapons.compare(args or {}),ensure_ascii=False)
                except (ValueError,TypeError,OSError) as exc:
                    return json.dumps({"ok":False,"error":str(exc)},ensure_ascii=False)
            if name == BUDGET_OPT_TOOL_NAME:
                a = args or {}
                res = run_optimize_budget_purchase(
                    db=db,
                    order_action=a.get("order_action", "new"),
                    budget=str(a.get("budget") or ("" if a.get("order_action") == "rebuild" else "300E")),
                    build_name=str(a.get("build_name") or ""),
                    items=a.get("items"),
                    use_latest_build=bool(a.get("use_latest_build", True)),
                    compare_my_character=bool(a.get("compare_my_character", True)),
                    enforce_wearable_now=bool(a.get("enforce_wearable_now", True)),
                    extra_attr_reqs=a.get("extra_attr_reqs"),
                    budget_mode=str(a.get("budget_mode") or "total"),
                    reset_purchases=bool(a.get("reset_purchases", False)),
                    refresh_mode=str(a.get("refresh_mode") or "full"),
                    buy_slots=a.get("buy_slots"), swap_roles=a.get("swap_roles"), focus_slots=a.get("focus_slots"), required_slots=a.get("required_slots"), optimization_goal=a.get("optimization_goal"), expert_goal=a.get("expert_goal"), global_requirements=a.get("global_requirements"),
                )
                return json.dumps(res, ensure_ascii=False)
            return orig_dispatch(db, name, args)

        wrapped_dispatch._p2f_proc_wrapped = True  # type: ignore[attr-defined]
        agent_demo.dispatch_tool = wrapped_dispatch
        multi_agent.dispatch_tool = wrapped_dispatch
        if hasattr(web_ui, "dispatch_tool"):
            web_ui.dispatch_tool = wrapped_dispatch

    # 6. 自动挂载第 6 位专职专家「⚖️ BD 权重拆解专家」与权重工具
    try:
        wa.install_into_p2f()
    except Exception:
        pass
