#!/usr/bin/env python3
"""
P2F 第 6 位专职专家：⚖️ BD 权重拆解专家（Weight Architect）
- 职责：深度拆解当前导入的 PoB / 目标 BD 机制，动态重构「全维度装备打分权重蓝图 (Weight Blueprint JSON)」；
- 解决硬编码规则无法覆盖全职业 / 奇葩 1.0 暗金联动流派（如 CI 纯盾、MOM 大法师魔力流、闪避偏转游侠、召唤狱火师、百属古灵、荆棘反伤、欧罗火之化身等）的问题；
- 按 PoB 指纹自动缓存到 last_build_weight_profile.json（同一 BD 只调 1 次模型，后续采购 0ms 复用；换 BD 自动重算，用户也可一句话微调任意词缀权重）；
- 内置完整的 6 大防御/输出流派兜底引擎（血甲 / CI纯盾 / MOM魔力 / 闪避偏转 / 召唤 / 百属），即使离线或模型超时也能稳健输出准确权重。
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import threading
import time
import urllib.request
import urllib.parse
from pathlib import Path
from typing import Any

P2F_ROOT = Path(__file__).resolve().parent
from p2f_paths import P2V_ROOT
WEIGHT_PROFILE_PATH = P2F_ROOT / "last_build_weight_profile.json"

WEIGHT_BUILD_TOOL_NAME = "analyze_build_scoring_weights"
WEIGHT_UPDATE_TOOL_NAME = "update_build_weight_profile"

_LLM_CTX = threading.local()
_PROFILE_LOCK = threading.Lock()

# 全部标准权重字段（范围 0.0 ~ 2.5，1.0 = 常规标准权重，0.0 = 完全忽略/屏蔽）
DEFAULT_STAT_WEIGHTS: dict[str, float] = {
    # 生存端
    "life": 1.0,
    "es": 0.2,
    "mana": 0.15,
    "mana_regen": 0.25,
    "armour": 0.5,
    "evasion": 0.3,
    "armour_to_ele": 0.6,
    "block": 0.4,
    "deflect": 0.3,
    "resists": 1.0,
    "chaos_res": 1.0,
    # 伤害点伤
    "flat_fire": 0.4,
    "flat_cold": 0.4,
    "flat_light": 0.4,
    "flat_phys": 0.4,
    "flat_chaos": 0.2,
    # 百分比增伤
    "inc_fire": 0.4,
    "inc_cold": 0.4,
    "inc_light": 0.4,
    "inc_phys": 0.4,
    "inc_chaos": 0.2,
    "inc_ele_atk": 0.5,
    "inc_melee": 0.4,
    "inc_attack": 0.0,
    "inc_spell": 0.3,
    "inc_minion": 0.0,
    # 速度与技能等级
    "attack_speed": 0.6,
    "cast_speed": 0.2,
    "plus_melee_lv": 0.5,
    "plus_spell_lv": 0.3,
    "plus_proj_lv": 0.3,
    "plus_minion_lv": 0.0,
    # 暴击与异常
    "crit_chance": 0.4,
    "crit_multi": 0.4,
    "ignite_mag": 0.2,
    "bleed_mag": 0.2,
    "poison_mag": 0.2,
    # 功能、续航、堆叠与特殊联动
    "accuracy": 0.3,
    "spirit": 0.7,
    "mana_on_kill": 0.4,
    "str_stack": 0.25,
    "dex_stack": 0.25,
    "int_stack": 0.25,
    "boots_ms": 1.2,
    "belt_charm_slots": 1.1,
    "shield_armour_to_dmg": 0.0,
}

DEFAULT_SLOT_OFFENSE_RATIO: dict[str, float] = {
    "weapon": 0.85,
    "quiver": 0.78,
    "focus": 0.74,
    "gloves": 0.65,
    "ring": 0.64,
    "amulet": 0.64,
    "shield": 0.22,
    "helmet": 0.24,
    "chest": 0.22,
    "boots": 0.18,
    "belt": 0.24,
}

WEIGHT_BUILD_TOOL_SCHEMA: dict[str, Any] = {
    "type": "function",
    "function": {
        "name": WEIGHT_BUILD_TOOL_NAME,
        "description": (
            "【BD 权重拆解与打分蓝图重构】深度分析当前导入的 PoB / 目标 BD 机制（含血甲/CI纯盾/MOM大法师魔力/闪避偏转/召唤/百属等全流派），"
            "输出并落盘一份透明的《动态装备打分权重蓝图》（各词缀 0~2.5 权重、各部位攻防占比、屏蔽无效词缀清单、护符/移速/精魂底线），"
            "供采购专家执行 100% 纯 BD 实战打分与帕累托背包优化！当用户询问「这套BD装备词缀权重怎么定」「帮我拆解打分权重」「换了新流派重构采购权重」时调用。"
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "build_name": {"type": "string", "description": "目标 BD 名称"},
                "force_rebuild": {"type": "boolean", "description": "是否强制重新用 AI 拆解重构权重（默认 false，若同 BD 已有蓝图则直接读取）"},
                "user_preference": {"type": "string", "description": "可选：用户额外偏好说明，如 '更重生存' / '走CI纯盾' / '多堆魔力和击杀回蓝'"},
            },
        },
    },
}

WEIGHT_UPDATE_TOOL_SCHEMA: dict[str, Any] = {
    "type": "function",
    "function": {
        "name": WEIGHT_UPDATE_TOOL_NAME,
        "description": (
            "【手动微调当前 BD 打分权重蓝图】当用户明确要求调整某些词缀或部位权重"
            "（例如「把击杀回蓝和精魂权重调高到 1.5」「关闭暴击权重」「改成 CI 纯盾把生命置 0 护盾拉到 2.0」「腰带本体强制 3 咒符位」）时调用，"
            "立即修改并持久化 last_build_weight_profile.json，后续采购立即按新权重执行。"
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "stat_overrides": {
                    "type": "object",
                    "description": "要修改的词缀权重字典，如 {'mana_on_kill': 1.5, 'es': 2.0, 'life': 0.0, 'crit_chance': 0.0}",
                },
                "slot_offense_overrides": {
                    "type": "object",
                    "description": "可选：修改某些部位的伤害占比 (0.0~0.95)，如 {'shield': 0.45, 'gloves': 0.78}",
                },
                "hard_floor_overrides": {
                    "type": "object",
                    "description": "可选：修改硬底线，如 {'min_boots_ms': 30, 'min_belt_charm_slots': 3, 'target_chaos_res': 40}",
                },
                "note": {"type": "string", "description": "本次调整原因"},
            },
        },
    },
}


def set_runtime_llm_context(
    base_url: str = "",
    api_key: str = "",
    model: str = "",
    fast_model: str = "",
    prior_bd_report: str = "",
) -> None:
    """记录当前 P2F 会话的 LLM 配置与前 4 专家 BD 拆解报告到线程上下文，供权重拆解专家直接继承复用。"""
    if base_url:
        _LLM_CTX.base_url = str(base_url).strip()
    if api_key:
        _LLM_CTX.api_key = str(api_key).strip()
    if fast_model or model:
        _LLM_CTX.model = str(fast_model or model).strip()
    if prior_bd_report:
        _LLM_CTX.prior_bd_report = str(prior_bd_report).strip()


def _strip_shopping_tail(text: str) -> str:
    """去掉报告末尾附带的市集采购表格，只保留前 4 位专家的核心机制/技能/装备/天赋/避坑分析精华。"""
    s = str(text or "")
    for marker in ("### 🏆", "### 🛒"):
        idx = s.find(marker)
        if idx > 400:
            s = s[:idx]
    return s.strip()


def _load_prior_bd_analysis_report(max_chars: int = 3200) -> tuple[str, str]:
    """
    自动读取前 4 位专家（机制 / 技能 / 装备 / 天赋树）已完成的深度 BD 拆解报告，
    优先级：1) 当前对话历史中的最新长篇分析；2) 本地 chat_audit_log.jsonl 中最近一条 4 专家拆解报告。
    返回 (报告精华文本, 来源标注)。
    """
    # 1. 当前活跃会话里的前 4 专家回复
    ctx_rep = _strip_shopping_tail(str(getattr(_LLM_CTX, "prior_bd_report", "") or ""))
    if len(ctx_rep) >= 500:
        return ctx_rep[:max_chars], "当前会话 4 专家 BD 拆解报告"

    # 2. 本地审计日志（chat_audit_log.jsonl -> last_chat_audit.json）
    log_p = P2F_ROOT / "chat_audit_log.jsonl"
    candidates: list[dict[str, Any]] = []
    if log_p.exists():
        try:
            for ln in log_p.read_text(encoding="utf-8", errors="replace").splitlines()[-15:]:
                if ln.strip():
                    candidates.append(json.loads(ln))
        except Exception:
            pass
    last_p = P2F_ROOT / "last_chat_audit.json"
    if not candidates and last_p.exists():
        try:
            candidates.append(json.loads(last_p.read_text(encoding="utf-8", errors="replace")))
        except Exception:
            pass

    # 倒序优先找「含机制/装备专家的深度 BD 拆解报告」
    best_text = ""
    best_label = ""
    for d in reversed(candidates):
        ri = d.get("route_info") or {}
        exps = list(ri.get("experts") or [])
        q = str(d.get("user_question") or "")
        rep = _strip_shopping_tail(str(d.get("reply") or ""))
        if len(rep) < 600:
            continue
        is_4exp_bd = ("机制专家" in exps and ("装备 & 做装专家" in exps or "天赋树专家" in exps))
        is_pure_bd_q = any(k in q for k in ("拆解", "核心机制", "协同", "转型", "分析"))
        ts_s = str(d.get("ts") or "")[-8:]
        if is_4exp_bd and is_pure_bd_q:
            return rep[:max_chars], f"4 专家 BD 拆解报告 ({ts_s})"
        if is_4exp_bd and not best_text:
            best_text = rep[:max_chars]
            best_label = f"4 专家综合报告 ({ts_s})"
    return best_text, best_label


def _get_llm_credentials() -> tuple[str, str, str]:
    b = str(getattr(_LLM_CTX, "base_url", "") or "").strip()
    k = str(getattr(_LLM_CTX, "api_key", "") or "").strip()
    m = str(getattr(_LLM_CTX, "model", "") or "").strip()
    if b and k and m:
        return b, k, m
    # 兜底：尝试读 P2V 的 config.json（若启用了 DeepSeek/OpenAI 兼容接口）
    try:
        cfg_p = P2V_ROOT / "config.json"
        if cfg_p.exists():
            c = json.loads(cfg_p.read_text(encoding="utf-8-sig"))
            llm = c.get("llm") or {}
            if llm.get("enabled") and llm.get("api_url") and llm.get("api_key"):
                return str(llm["api_url"]).strip(), str(llm["api_key"]).strip(), str(llm.get("model") or "deepseek-chat").strip()
    except Exception:
        pass
    return "", "", ""


def _read_pob_snapshot() -> tuple[dict[str, Any], str]:
    """读取最近导入的 PoB 结构化摘要与内容指纹（用于缓存失效判定）。"""
    import p2f_character_snapshot as cs
    target = cs.WG_TARGET.get()
    if target is not None:
        xml = cs.TARGET.get() or ""
        return target, hashlib.sha1(xml.encode()).hexdigest()[:16] if xml else target.get("character_snapshot", "")
    xml_p = P2F_ROOT / "last_pob_debug.xml"
    if not xml_p.exists():
        return {}, ""
    try:
        raw_xml = xml_p.read_text(encoding="utf-8", errors="replace")
        fp = hashlib.sha1(raw_xml.encode("utf-8", errors="ignore")).hexdigest()[:16]
        import p2f_build_importer as _bi
        b = getattr(_bi, "_LAST_PARSED_BUILD", None)
        if not isinstance(b, dict):
            b = _bi._parse_pob_xml(raw_xml, None)
        if isinstance(b, dict):
            return b, fp
    except Exception:
        pass
    return {}, ""


def _compute_fingerprint(build_name: str, target_items: list[dict[str, Any]], pob_fp: str, user_pref: str = "") -> str:
    raw = json.dumps({
        "pob": pob_fp,
        "goal_scoring_version": 3,
        "bn": (build_name or "").strip().lower(),
        "items": [str(x.get("name") or "") for x in (target_items or [])[:8]],
        "pref": (user_pref or "").strip().lower(),
    }, ensure_ascii=False, sort_keys=True)
    return hashlib.sha1(raw.encode("utf-8")).hexdigest()[:16]


def _sanitize_profile(raw: dict[str, Any], fallback: dict[str, Any]) -> dict[str, Any]:
    """确保任何模型输出或手动编辑的权重蓝图字段完整、数值合法在 [0.0, 2.5]。"""
    out = dict(fallback)
    if raw.get("expert_goal") in ("balanced", "offense", "defense", "cost", "value"):
        out["expert_goal"] = raw["expert_goal"]
    for k in ("build_name", "archetype_summary", "defense_archetype", "offense_archetype", "rationale", "source", "fingerprint"):
        if raw.get(k):
            out[k] = str(raw[k])

    sw = dict(fallback.get("stat_weights") or DEFAULT_STAT_WEIGHTS)
    in_sw = raw.get("stat_weights")
    if isinstance(in_sw, dict):
        for k, v in in_sw.items():
            if k in DEFAULT_STAT_WEIGHTS:
                try:
                    sw[k] = round(max(0.0, min(2.5, float(v))), 2)
                except Exception:
                    pass
    out["stat_weights"] = sw

    sr = dict(fallback.get("slot_offense_ratio") or DEFAULT_SLOT_OFFENSE_RATIO)
    in_sr = raw.get("slot_offense_ratio")
    if isinstance(in_sr, dict):
        for k, v in in_sr.items():
            if k in DEFAULT_SLOT_OFFENSE_RATIO:
                try:
                    sr[k] = round(max(0.05, min(0.95, float(v))), 2)
                except Exception:
                    pass
    out["slot_offense_ratio"] = sr

    if isinstance(raw.get("anti_mods"), list) and raw["anti_mods"]:
        clean_anti = []
        for a in raw["anti_mods"][:8]:
            if isinstance(a, dict) and a.get("mod"):
                clean_anti.append({"mod": str(a["mod"]), "reason": str(a.get("reason") or "")})
            elif isinstance(a, str) and a.strip():
                clean_anti.append({"mod": a.strip(), "reason": ""})
        if clean_anti:
            out["anti_mods"] = clean_anti

    hf = dict(fallback.get("hard_floors") or {"min_boots_ms": 25, "min_belt_charm_slots": 2, "target_chaos_res": 25})
    if isinstance(raw.get("hard_floors"), dict):
        for k in ("min_boots_ms", "min_belt_charm_slots", "target_chaos_res"):
            if k in raw["hard_floors"]:
                try:
                    hf[k] = int(round(float(raw["hard_floors"][k])))
                except Exception:
                    pass
    out["hard_floors"] = hf
    out["updated_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
    return out


def build_rule_weight_profile(
    build_name: str = "",
    target_items: list[dict[str, Any]] | None = None,
    pob_data: dict[str, Any] | None = None,
    user_preference: str = "",
    prior_bd_report: str = "",
) -> dict[str, Any]:
    """
    全流派规则兜底权重生成器（完整覆盖 6 大防御体系 × 6 大输出体系，并直接融合前 4 专家 BD 拆解结论）：
    - 防御：血甲格挡 / CI 1血纯盾 / 混合血盾 / MOM 心灵升华魔力流 / 闪避偏转 / 闪避+ES
    - 输出：火焰/冰霜/闪电/物理/混沌、近战/投射物/法术/召唤、暴击/非暴击、异常(点燃/流血/中毒)、百属堆叠、岩浆屏障盾甲转伤
    """
    b = pob_data if isinstance(pob_data, dict) else _read_pob_snapshot()[0]
    import p2f_weapon_sets as ws
    overview = (b or {}).get("overview") or {}
    main_group = str(overview.get("main_socket_group") or "")
    groups = (b or {}).get("skill_groups") or []
    primary = next((g for i,g in enumerate(groups,1)
                    if str(g.get("pob_group_idx") or i)==main_group and g.get("enabled",True)),{})
    active = int(overview.get("weapon_set") or 1)
    bound = ws.binding_ids(primary.get("weapon_sets"))
    if bound and active not in bound:
        active = bound[0]

    def applicable(item):
        slot = ws.canonical(str(item.get("slot") or ""))
        return ws.hand_set(slot) in (None,active)

    target_items = [it for it in (target_items or []) if applicable(it)]
    parts = [str(build_name or ""), str(user_preference or ""), str(prior_bd_report or "")[:2400]]
    for it in (target_items or []):
        parts.append(str(it.get("name") or ""))
        parts.append(str(it.get("note") or ""))
        parts.extend(str(m) for m in (it.get("mods") or []))

    pob_crit: float | None = None
    pob_life = 0.0
    pob_es = 0.0
    pob_mana = 0.0
    pob_armour = 0.0
    pob_evasion = 0.0
    if isinstance(b, dict) and b:
        st = b.get("stats") or {}
        for k, target_var in (("CritChance", "crit"), ("EffectiveCritChance", "crit")):
            if st.get(k) is not None and pob_crit is None:
                try:
                    pob_crit = float(st[k])
                except Exception:
                    pass
        for k, nm in (("Life", "life"), ("EnergyShield", "es"), ("Mana", "mana"), ("Armour", "armour"), ("Evasion", "evasion")):
            if st.get(k) is not None:
                try:
                    v = float(st[k])
                    if nm == "life": pob_life = v
                    elif nm == "es": pob_es = v
                    elif nm == "mana": pob_mana = v
                    elif nm == "armour": pob_armour = v
                    elif nm == "evasion": pob_evasion = v
                except Exception:
                    pass
        ov = b.get("overview") or {}
        parts.extend([str(ov.get("class") or ""), str(ov.get("ascendancy") or "")])
        for u in (b.get("uniques_used") or []):
            if not applicable(u):
                continue
            u_slot = str(u.get("slot") or "").lower()
            if any(k in u_slot for k in ("flask", "charm", "药剂", "咒符")):
                continue
            parts.append(str(u.get("name") or ""))
            parts.extend(str(m) for m in (u.get("mods") or [])[:8])
        pt = b.get("passive_tree") or {}
        parts.extend(str(x) for x in (pt.get("keystones") or []))
        parts.extend(str(x) for x in (pt.get("notables") or [])[:16])
        for sg in groups:
            if not sg.get("enabled", True) or (sg.get("weapon_sets") and active not in ws.binding_ids(sg["weapon_sets"])):
                continue
            for gm in (sg.get("gems") or [])[:4]:
                parts.append(str(gm.get("name") or ""))

    blob = " ".join(parts)
    low = blob.lower()

    sw = dict(DEFAULT_STAT_WEIGHTS)
    sr = dict(DEFAULT_SLOT_OFFENSE_RATIO)
    anti_mods: list[dict[str, str]] = []

    # --- 1. 防御体系判定 ---
    is_ci = any(k in low for k in ("chaos inoculation", "异灵之体", "ci纯盾", "1血纯盾")) or (pob_life == 1.0 and pob_es >= 1500)
    is_mom = any(k in low for k in ("mind over matter", "心灵升华", "archmage", "大法师", "eldritch battery", "异能魔力", "魔力堆叠")) or (pob_mana >= 3000 and pob_mana > pob_life * 1.4)
    is_es_heavy = is_ci or (pob_es >= 2000 and pob_es >= pob_life * 1.1) or any(k in low for k in ("纯盾", "护盾流", "能量护盾流"))
    is_evasion = (pob_evasion >= 4000 and pob_evasion > pob_armour * 1.3) or any(k in low for k in ("闪避流", "偏转", "acrobatics", "杂技", "幽灵舞步", "游侠", "锐眼", "追猎", "武僧"))
    is_armour = (pob_armour >= 3500 and pob_armour >= pob_evasion) or any(k in low for k in ("护甲", "塔盾", "巨人之血", "万兵之主", "泰坦", "战争使者", "铁匠"))
    has_block = any(k in low for k in ("塔盾", "圆盾", "格挡", "shield", "block", "五芒屏障", "chernobog"))

    if is_ci:
        def_arch = "ci_es"
        sw.update({"life": 0.0, "es": 2.1, "chaos_res": 0.0, "armour": 0.1, "armour_to_ele": 0.0, "evasion": 0.3})
        anti_mods.append({"mod": "最大生命 / 混沌抗性", "reason": "CI 异灵之体免疫混沌且生命锁 1，生命与混抗词缀零收益"})
    elif is_mom:
        def_arch = "mom_mana"
        sw.update({"mana": 2.0, "mana_regen": 1.7, "es": 1.3, "life": 0.4, "int_stack": 1.2, "armour": 0.1, "armour_to_ele": 0.0})
    elif is_es_heavy and is_evasion:
        def_arch = "evasion_es"
        sw.update({"es": 1.6, "evasion": 1.4, "deflect": 1.2, "life": 0.5, "armour": 0.1, "armour_to_ele": 0.0})
    elif is_es_heavy:
        def_arch = "hybrid_life_es"
        sw.update({"es": 1.7, "life": 0.7, "armour": 0.2, "armour_to_ele": 0.1})
    elif is_evasion and not is_armour:
        def_arch = "evasion"
        sw.update({"life": 1.2, "evasion": 1.5, "deflect": 1.3, "armour": 0.1, "armour_to_ele": 0.1, "es": 0.3})
    else:
        def_arch = "life_armour"
        sw.update({"life": 1.3, "armour": 0.9, "armour_to_ele": 1.4, "block": 1.1 if has_block else 0.3, "es": 0.05, "evasion": 0.1, "deflect": 0.1})

    # --- 2. 伤害体系判定 ---
    has_avatar_of_fire = any(k in low for k in ("火之化身", "avatar of fire", "索伏之血", "xoph's blood", "xoph"))
    no_phys = has_avatar_of_fire or any(k in low for k in ("欧罗", "oro's sacrifice", "no physical damage", "没有物理伤害"))
    # 召唤判定只看构筑名/目标装备/技能组，不能因为前序专家报告里出现「召唤物伤已置 0×」或「召唤流不吃…」
    # 这类反向说明就误判成召唤流（曾把欧罗火近战错判为火焰召唤点燃）。
    _minion_scope_parts = [str(build_name or ""), str(user_preference or "")]
    for _it in (target_items or []):
        _minion_scope_parts.extend([
            str(_it.get("name") or ""),
            str(_it.get("note") or ""),
            *[str(_m) for _m in (_it.get("mods") or [])],
        ])
    if isinstance(b, dict):
        for _sg in ([primary] if primary else groups):
            for _gm in (_sg.get("gems") or []):
                _minion_scope_parts.append(str(_gm.get("name") or ""))
    _minion_scope = " ".join(_minion_scope_parts).lower()
    is_minion = any(k in _minion_scope for k in (
        "召唤", "仆从", "骷髅", "僵尸", "幽魂", "minion", "skeleton", "zombie", "spectre", "summon",
    ))
    # Alternate weapons, companion skills and utility supports do not define the main skill.
    main_gem = (primary.get("gems") or [{}])[0]
    main_name = str(main_gem.get("raw_name") or main_gem.get("name") or "")
    main_tags = ""
    if main_name:
        try:
            import p2f_support_sets as supports
            main_tags = str(supports.skills().get(main_name.casefold(), {}).get("tags", ""))
        except (OSError, ValueError):
            pass
    if "召唤生物" in main_tags or "召唤物" in main_tags:
        is_minion = True
    elif any(k in main_tags for k in ("近战", "攻击", "法术", "投射物")):
        is_minion = False
    is_spell = (not is_minion) and any(k in low for k in ("法术", "施法", "法杖", "咒术", "spell", "spark", "comet", "arc", "fireball", "stormweaver", "风暴编织者", "巫妖", "血法师")) and not any(k in low for k in ("近战", "剔骨", "剑", "斧", "锤", "弓", "弩", "eviscerate", "melee", "attack"))
    is_melee = (not is_spell and not is_minion) and any(k in low for k in ("近战", "剔骨", "双手剑", "单手剑", "斧", "锤", "矛", "盾击", "eviscerate", "melee", "sword", "mace", "axe", "oro"))
    is_proj = (not is_melee and not is_minion) and any(k in low for k in ("投射物", "弓", "弩", "箭袋", "projectile", "bow", "crossbow", "quiver", "锐眼", "deadeye"))
    if not is_minion and main_tags:
        if "近战" in main_tags:
            is_melee, is_spell, is_proj = True, False, False
        elif "法术" in main_tags:
            is_melee, is_spell, is_proj = False, True, "投射物" in main_tags
        elif "投射物" in main_tags:
            is_melee, is_spell, is_proj = False, False, True
    is_attr_stack = any(k in low for k in ("百属", "属性堆叠", "力智", "敏智", "attr stack", "stat stack", "astramentis", "星芒", "手脚", "howa", "pillar of the caged god"))
    uses_shield_dmg = any(k in low for k in ("岩浆屏障", "magma barrier", "盾击", "shield charge", "resonating shield", "共鸣之盾"))

    elem_scores = {
        "fire": sum(1 for k in ("火焰", "火伤", "点燃", "欧罗", "索伏", "火之化身", "oro", "xoph", "ignite", "fire", "infernal", "immolate", "molten") if k in low),
        "cold": sum(1 for k in ("冰霜", "冰伤", "冻结", "冰缓", "cold", "freeze", "chill", "frost", "comet") if k in low),
        "lightning": sum(1 for k in ("闪电", "电伤", "感电", "lightning", "shock", "spark", "arc", "archmage") if k in low),
        "chaos": sum(1 for k in ("混沌", "中毒", "毒伤", "chaos", "poison", "wither", "contagion", "hexblast") if k in low),
        "phys": sum(1 for k in ("纯物理", "流血", "穿刺", "bleed", "impale", "brutality") if k in low),
    }
    if no_phys:
        elem_scores["fire"] += 5
        elem_scores["phys"] = 0
    best_elem, best_es = max(elem_scores.items(), key=lambda x: x[1])
    primary_elem = best_elem if best_es > 0 else "any"

    # 暴击判定
    if pob_crit is not None and pob_crit > 0:
        uses_crit = pob_crit >= 20.0
    else:
        uses_crit = any(k in low for k in ("暴击流", "满暴", "暴伤", "crit", "blood mage", "血法师", "祈求者")) and not any(k in low for k in ("不堆暴击", "非暴击", "坚毅之心", "resolute technique"))
    if any(k in low for k in ("坚毅之心", "resolute technique", "不堆暴击", "非暴击")):
        uses_crit = False

    # 重置伤害端权重并按画像精准赋权
    for k in ("flat_fire", "flat_cold", "flat_light", "flat_phys", "flat_chaos",
              "inc_fire", "inc_cold", "inc_light", "inc_phys", "inc_chaos",
              "inc_ele_atk", "inc_melee", "inc_spell", "inc_minion",
              "attack_speed", "cast_speed", "plus_melee_lv", "plus_spell_lv", "plus_proj_lv", "plus_minion_lv",
              "crit_chance", "crit_multi", "ignite_mag", "bleed_mag", "poison_mag"):
        sw[k] = 0.0

    _EL_KEY = {"fire": "fire", "cold": "cold", "lightning": "light", "chaos": "chaos", "phys": "phys"}
    if is_minion:
        sw.update({"plus_minion_lv": 2.0, "inc_minion": 1.6, "spirit": 1.9, "accuracy": 0.0})
        sr.update({"helmet": 0.55, "amulet": 0.72, "weapon": 0.85, "shield": 0.40})
        anti_mods.append({"mod": "角色自身点伤 / 攻速 / 命中", "reason": "召唤流不吃角色自身攻击点伤与攻速，全力堆 +召唤等级/精魂/召唤伤"})
    elif is_spell:
        sw.update({"plus_spell_lv": 1.8, "inc_spell": 1.2, "cast_speed": 1.3, "accuracy": 0.0})
        if primary_elem in _EL_KEY:
            sw[f"inc_{_EL_KEY[primary_elem]}"] = 1.3
        sr.update({"focus": 0.78, "weapon": 0.88, "amulet": 0.72})
        anti_mods.append({"mod": "攻击附加点伤 / 攻击速度 / 命中值", "reason": "法术流派不吃攻击点伤、攻速与命中"})
    else:
        # 攻击流（近战 / 投射物）
        sw.update({"attack_speed": 1.25, "accuracy": 0.55})
        if is_melee:
            sw["plus_melee_lv"] = 1.65
            sw["inc_melee"] = 1.1
        elif is_proj:
            sw["plus_proj_lv"] = 1.70
        else:
            sw["plus_melee_lv"] = 1.0
            sw["plus_proj_lv"] = 1.0
        if primary_elem in ("fire", "cold", "lightning"):
            ek = _EL_KEY[primary_elem]
            sw[f"flat_{ek}"] = 1.45
            sw[f"inc_{ek}"] = 1.25
            sw["inc_ele_atk"] = 1.35
            for other in ("fire", "cold", "light"):
                if other != ek:
                    sw[f"flat_{other}"] = 0.40
        elif primary_elem == "phys":
            sw["flat_phys"] = 1.5
            sw["inc_phys"] = 1.3
        elif primary_elem == "chaos":
            sw["flat_chaos"] = 1.4
            sw["inc_chaos"] = 1.3
        else:
            sw.update({"flat_fire": 0.8, "flat_cold": 0.8, "flat_light": 0.8, "flat_phys": 0.8, "inc_ele_atk": 1.0})

    if not is_spell and not is_minion:
        sw["inc_attack"] = max(sw["inc_melee"], sw["inc_ele_atk"], 0.5)
    if has_avatar_of_fire and not is_minion and not is_spell:
        # PoE2 火之化身(Avatar of Fire)：75% 伤害转火、不造成非火伤！
        # -> 火焰点伤 100%(1.45x)，冰/电/物理点伤 75% 转火(1.08x)，但转化前百分比增伤(inc_phys/cold/light)与物理偷取无效(0x)！
        sw["flat_fire"] = 1.45
        sw["flat_cold"] = 1.08
        sw["flat_light"] = 1.08
        sw["flat_phys"] = 1.08
        sw["flat_chaos"] = 0.0
        sw["inc_phys"] = 0.0
        sw["inc_cold"] = 0.0
        sw["inc_light"] = 0.0
        anti_mods.append({
            "mod": "物理/冰/电百分比增伤 / 物理偷取",
            "reason": "火之化身下，物理/冰/电【点伤】75%转火有效(1.08×)，但转化前百分比增伤与物理偷取失效",
        })
    elif no_phys:
        sw["flat_phys"] = 0.0
        sw["inc_phys"] = 0.0
        anti_mods.append({"mod": "物理伤害提高 / 物理偷取", "reason": "欧罗无物理基础伤，物理百分比增伤与物理偷取失效"})

    if uses_crit:
        sw["crit_chance"] = 1.35
        sw["crit_multi"] = 1.35
    else:
        sw["crit_chance"] = 0.0
        sw["crit_multi"] = 0.0
        anti_mods.append({"mod": "暴击率 / 暴击伤害加成", "reason": "非暴击流派（面板暴击低），暴击词缀溢价零收益"})

    # 异常状态
    ailment = ""
    if any(k in low for k in ("点燃", "献祭", "欧罗", "ignite", "immolate", "flammability", "易燃", "oro's sacrifice")):
        ailment = "ignite"
        sw["ignite_mag"] = 1.15
    elif any(k in low for k in ("流血", "bleed")) and not no_phys:
        ailment = "bleed"
        sw["bleed_mag"] = 1.25
    elif primary_elem == "chaos" and any(k in low for k in ("中毒", "poison")):
        ailment = "poison"
        sw["poison_mag"] = 1.25

    if uses_shield_dmg:
        sw["shield_armour_to_dmg"] = 1.3
        sr["shield"] = 0.42

    if is_attr_stack:
        sw.update({"str_stack": 1.6, "dex_stack": 1.6, "int_stack": 1.6})

    if any(k in low for k in ("剔骨", "eviscerate", "高蓝耗", "击杀回蓝", "蓝耗")):
        sw["mana_on_kill"] = 1.05
        sw["mana_regen"] = max(sw["mana_regen"], 0.6)

    def_cn = {
        "ci_es": "CI 1血纯盾",
        "mom_mana": "MOM 心灵升华魔力流",
        "evasion_es": "闪避+ES 双防",
        "hybrid_life_es": "血盾混合",
        "evasion": "高闪避偏转",
        "life_armour": "血甲格挡" if has_block else "血量护甲",
    }[def_arch]
    elem_cn = {"fire": "火焰", "cold": "冰霜", "lightning": "闪电", "chaos": "混沌", "phys": "物理", "any": "综合"}[primary_elem]
    style_cn = "召唤" if is_minion else ("法术" if is_spell else ("近战" if is_melee else ("投射物" if is_proj else "攻击")))
    off_arch = f"{primary_elem}_{'minion' if is_minion else ('spell' if is_spell else ('melee' if is_melee else 'attack'))}"
    ail_cn = {"ignite": "点燃", "bleed": "流血", "poison": "中毒", "": ""}[ailment]
    crit_cn = "暴击流" if uses_crit else "非暴击流"
    sh_cn = " · 盾甲转火伤" if uses_shield_dmg else ""

    return {
        "fingerprint": "",
        "source": "rule_engine",
        "goal_scoring_version": 3,
        "build_name": build_name or "当前构筑",
        "archetype_summary": f"{def_cn} · {elem_cn}{style_cn}{ail_cn}{sh_cn} · {crit_cn}",
        "defense_archetype": def_arch,
        "avatar_of_fire": has_avatar_of_fire,
        "offense_archetype": off_arch,
        "stat_weights": sw,
        "slot_offense_ratio": sr,
        "anti_mods": anti_mods,
        "hard_floors": {
            "min_boots_ms": 25,
            "min_belt_charm_slots": 2,
            "target_chaos_res": 0 if is_ci else 25,
        },
        "rationale": f"按 {def_cn} + {elem_cn}{style_cn}{ail_cn}（{crit_cn}）自动构建的 多维打分权重蓝图",
        "updated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
    }


def _synthesize_via_llm(
    build_name: str,
    target_items: list[dict[str, Any]],
    pob_data: dict[str, Any],
    fallback: dict[str, Any],
    user_preference: str = "",
    prior_bd_report: str = "",
    prior_bd_source: str = "",
    pool_data=None,
) -> dict[str, Any] | None:
    """调用 P2F 已配置的 LLM 担任「⚖️ BD 权重拆解专家」，直接继承前 4 专家 BD 拆解报告 + PoB 档案输出定制 JSON 权重蓝图。"""
    base_url, api_key, model = _get_llm_credentials()
    if not (base_url and api_key and model):
        return None

    # Keep the character summary separate from the complete category tables.
    ov = (pob_data or {}).get("overview") or {}
    st = (pob_data or {}).get("stats") or {}
    pt = (pob_data or {}).get("passive_tree") or {}
    uniques = [
        {"slot": u.get("slot"), "name": u.get("name"), "mods": u.get("mods") or []}
        for u in (pob_data or {}).get("uniques_used") or []
        if not any(k in str(u.get("slot") or "").lower() for k in ("flask", "charm"))
    ]
    import p2f_character_snapshot as character_data
    skills = (pob_data or {}).get("skill_groups") or []
    current = character_data.ACTIVE.get()
    brief = {
        "build_name": build_name or f"{ov.get('ascendancy') or ov.get('class') or ''} Lv.{ov.get('level') or ''}",
        "overview": ov,
        "target_reference": (pob_data or {}).get("target_reference"),
        "pob_stats": {k: st.get(k) for k in ("TotalEHP", "SpiritUnreserved", "TotalDPS", "CombinedDPS", "CritChance", "Life", "EnergyShield", "Mana", "Armour", "Evasion") if st.get(k) is not None},
        "keystones": pt.get("keystones") or [],
        "ascendancies": pt.get("ascendancy_nodes") or [],
        "core_uniques": uniques,
        "skill_groups": skills,
        "pob_marginal": fallback.get("marginal", {}),
        "user_preference": user_preference,
    }

    if (pob_data or {}).get("spirit_audit"):
        # Neither an exported reservation deficit nor a hypothetical quest reward
        # is a shopping requirement for the buyer.
        brief["pob_stats"].pop("SpiritUnreserved", None)
        if isinstance(brief.get("target_reference"), dict):
            brief["target_reference"] = {
                k: v for k, v in brief["target_reference"].items()
                if k not in ("Spirit", "SpiritUnreserved")
            }
        brief["target_spirit"] = "目标精魂仅用于机制分析，采购缺口只依据买家实穿、已核实启用的技能和用户要求。"
    if current and current.get("ok"):
        brief["current_wegame"] = {k: current.get(k) for k in (
            "character_snapshot", "stats", "skill_groups", "equipped_items", "jewels", "passive_tree", "refresh_warning"
        )}

    from p2f_build_profiles import from_build, hint
    reference = hint(from_build(pob_data or {}))
    if reference:
        brief["optional_build_reference"] = reference
    sys_prompt = (
        "你是《流放之路2》（PoE2 1.0）**⚖️ BD 权重拆解专家**。\n"
        "你的唯一任务：阅读下面这份 PoB 构筑档案，分析它的防御体系、伤害乘区、机制陷阱（失效词缀）与功能刚需，"
        "严格输出一个合法 JSON 对象（不要任何 Markdown 代码块以外的多余说明）来重构装备采购打分权重！\n"
        "按主技能组和对应武器判定输出体系，不能因切换武器带召唤词缀就判为召唤流。\n"
        "从技能伤害类型、转换、装备限制、生存短板及功能需求推导权重。目标装备仅为参考，主动评估目标未带的有效属性，舍弃无效或溢出的收益。"
        "pob_marginal 是同一目标技能逐条添加样例词缀的 DPS、EHP 百分比变化。区分命中饱和与换装需求，保留关键机制、穿戴条件及用户指定底线。"
        "JSON 字段要求：\n"
        "- expert_goal: 根据专家分析和角色短板建议采购方向，输出 offense、生存 defense、均衡 balanced、达标最低成本 cost、单位花费收益 value。只有明确达标条件时才建议 cost，证据不足选 balanced。\n"
        "- archetype_summary: 简短中文流派标签（如 '血甲格挡 · 火焰近战点燃 · 盾甲转火伤 · 非暴击流'）\n"
        "- defense_archetype: 枚举 'life_armour' | 'ci_es' | 'hybrid_life_es' | 'mom_mana' | 'evasion' | 'evasion_es'\n"
        "- stat_weights: 仅输出需要调整或关键的词缀权重（范围 0.0~2.5；0.0=完全屏蔽，1.0=常规，1.5~2.2=核心刚需），合法键名："
        + ", ".join(DEFAULT_STAT_WEIGHTS.keys())
        + "\n- slot_offense_ratio: 各部位伤害权重占比 (0.1~0.9)，键名：weapon, quiver, focus, gloves, ring, amulet, shield, helmet, chest, boots, belt\n"
        "- anti_mods: 数组 [{'mod': '词缀名', 'reason': '为什么对这套BD无效/陷阱'}]\n"
        "- hard_floors: {'min_boots_ms': 25, 'min_belt_charm_slots': 2, 'target_chaos_res': 30}\n"
        "- rationale: 1~2 句精炼中文说明核心权重拆解依据\n"
        "注意：CI 纯盾必须设 life=0, chaos_res=0, es>=2.0；区分低暴击与无法暴击，区分转换前点伤和百分比增伤，不要仅凭武器名禁用点伤；"
        "带岩浆屏障必须设 shield_armour_to_dmg>=1.2；高蓝耗近战技能（如剔骨）应拉高 mana_on_kill。"
    )

    url = base_url.rstrip("/")
    if not url.endswith("/chat/completions"):
        url = url + "/chat/completions"

    user_prompt_parts = [
        "请基于以下【前 4 位专家已核实的 BD 拆解报告】与【PoB 构筑档案】，为这套 PoE2 1.0 构筑拆解装备采购打分权重 JSON（严禁违背前 4 专家已核实的避坑结论与机制乘区）：\n",
        "### PoB 构筑摘要\n" + json.dumps(brief, ensure_ascii=False),
    ]
    if pool_data:
        import p2f_affix_pools as pools
        sys_prompt += (
            "\n先逐类阅读下列完整物品词缀池，再分配权重。相同名称在不同装备上可有不同价值，"
            "考虑前后缀竞争、可达数值、实际技能和替代部位。未出现在目标装备上的有效词条也要考虑。"
            "额外输出 pool_weights，格式为 {物品类别:{前缀:{编号:权重},后缀:{编号:权重}}}，"
            "独立评估前缀与后缀，分别比较同一侧可取代的词条。权重范围 0 到 2.5。"
            "稀有珠宝最多两个前缀和两个后缀，常规稀有装备各三个。专属变体按标注的类别分组。"
            "苍白王谕使用低阶亲和、中阶亲和、高阶亲和三个分组，各至多一条，不得套用普通宝钻词条。"
            "每个类别按输入中实际存在的侧别分组，优先从各组分别给出有价值的编号。"
            "每类最多输出 12 个关键编号，未调整的条目省略，不要复述词条。不要将条件收益按满覆盖计算。"
            "泉井之心只能使用自身渎灵池，两个前缀和两个后缀。必须给标注目标已有的编号打分，"
            "额外火焰伤害与火焰伤害提高分开评估。")
        if pool_data.get("demand"):
            user_prompt_parts.append("\n### 本单偏好与整套需求\n" + json.dumps(pool_data["demand"], ensure_ascii=False)
                + "\n仅考虑各词条合法类别，评估跨部位互补和同侧竞争。返回 BD 基础权重，"
                  "求解器按本单未满足的件数与差额动态追加权重，避免重复加分。")
        user_prompt_parts.append("\n### 查价部位和基底分类\n" + json.dumps(pool_data["slots"], ensure_ascii=False))
        user_prompt_parts.append("\n### 各类完整词缀池（同类同源同词缀合并档位，展示最高档，孔位增幅器另算）\n"
                                 + json.dumps(pools.prompt(pool_data), ensure_ascii=False))
    if prior_bd_report:
        user_prompt_parts.append(f"\n\n### 前 4 专家 BD 深度拆解报告（来源：{prior_bd_source}）\n{prior_bd_report}")

    payload = {
        "model": model,
        "temperature": 0.1,
        "max_tokens": 8192 if pool_data else 1200,
        "messages": [
            {"role": "system", "content": sys_prompt},
            {"role": "user", "content": "\n".join(user_prompt_parts)},
        ],
    }

    if pool_data and urllib.parse.urlsplit(url).hostname == "api.deepseek.com" and "flash" in model.lower():
        payload["thinking"] = {"type": "disabled"}
    def request_choice():
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        req = urllib.request.Request(
            url,
            data=data,
            headers={
                "Content-Type": "application/json",
                "Authorization": f"Bearer {api_key}",
                "User-Agent": "P2F-WeightArchitect/1.0",
            },
            method="POST",
        )
        # 优先系统默认网络（允许走代理访问海外 API），失败时试直连
        raw_text = ""
        for op in (urllib.request.build_opener(), urllib.request.build_opener(urllib.request.ProxyHandler({}))):
            try:
                with op.open(req, timeout=50 if pool_data else 22) as resp:
                    raw_text = resp.read().decode("utf-8", errors="replace")
                if raw_text:
                    break
            except Exception:
                continue
        if not raw_text:
            return None
        resp_j = json.loads(raw_text)
        return (resp_j.get("choices") or [{}])[0]

    try:
        choice = request_choice() or {}
        if pool_data and choice.get("finish_reason") == "length":
            # Keep all input rows for the retry, shorten only the response.
            payload["messages"].append(dict(role="user", content=(
                "上次回复被截断。只返回紧凑 JSON，保留 stat_weights 和 pool_weights，"
                "每类最多 5 个关键编号，保留目标已有的泉井之心词条，省略解释。")))
            choice = request_choice() or {}
        if choice.get("finish_reason") == "length":
            return None
        content = ((choice.get("message") or {}).get("content") or "").strip()
        if not content:
            return None
        # 提取 JSON 主体（兼容 ```json ... ``` 包裹）
        m = re.search(r"\{[\s\S]*\}", content)
        if not m:
            return None
        parsed = json.loads(m.group(0))
        if not isinstance(parsed, dict) or not isinstance(parsed.get("stat_weights"), dict):
            return None
        parsed["source"] = f"llm_weight_architect ({model})"
        result = _sanitize_profile(parsed, fallback)
        result["_pool_weights"] = parsed.get("pool_weights")
        return result
    except Exception:
        return None


def get_or_build_weight_profile(
    build_name: str = "",
    target_items: list[dict[str, Any]] | None = None,
    force_rebuild: bool = False,
    allow_llm: bool = True,
    user_preference: str = "",
    pool_data=None,
) -> dict[str, Any]:
    """
    获取当前 BD 的动态权重蓝图：
    1) 自动继承前 4 位专家已完成的 BD 拆解报告（当前会话历史或 chat_audit_log.jsonl）；
    2) 若本地缓存 last_build_weight_profile.json 指纹匹配（或已被用户手动微调过）且非 force_rebuild，0ms 复用；
    3) 否则优先由「⚖️ BD 权重拆解专家 (LLM)」基于 4 专家报告 + PoB 重构权重蓝图，离线/失败时用全流派规则引擎兜底并落盘。
    """
    pob_data, pob_fp = _read_pob_snapshot()
    prior_report, prior_src = _load_prior_bd_analysis_report(max_chars=3200)
    rep_fp = hashlib.sha1(prior_report[:600].encode("utf-8", errors="ignore")).hexdigest()[:8] if prior_report else ""
    import p2f_affix_pools as pools
    if pool_data is None:
        pool_data = pools.collect(target_items or [])
    digest = pool_data.get("digest", "")
    fp = _compute_fingerprint(build_name, target_items or [], f"{pob_fp}:{rep_fp}:{digest}", user_pref=user_preference)

    with _PROFILE_LOCK:
        if not force_rebuild and WEIGHT_PROFILE_PATH.exists():
            try:
                cached = json.loads(WEIGHT_PROFILE_PATH.read_text(encoding="utf-8"))
                if isinstance(cached, dict) and isinstance(cached.get("stat_weights"), dict):
                    if cached.get("fingerprint") == fp or (cached.get("pob_fingerprint") == pob_fp and pob_fp and cached.get("user_customized") and not user_preference):
                        if cached.get("user_customized"):
                            cached.pop("affix_pools", None)
                            pools.assign(cached, pool_data)
                        return cached
            except Exception:
                pass

        fallback = build_rule_weight_profile(
            build_name=build_name,
            target_items=target_items,
            pob_data=pob_data,
            user_preference=user_preference,
            prior_bd_report=prior_report,
        )
        fallback["fingerprint"] = fp
        fallback["pob_fingerprint"] = pob_fp

        import p2f_stat_priorities as priorities
        evidence = {}
        if pob_fp:
            try:
                import p2f_character_snapshot as cs
                xml = cs.reference_xml(P2F_ROOT / "last_pob_debug.xml")
                if hashlib.sha1(xml.encode()).hexdigest()[:16] == pob_fp:
                    evidence = priorities.measure(xml)
            except (OSError, ValueError):
                pass
        if evidence:
            fallback["marginal"] = evidence
        prof = None
        if allow_llm and os.environ.get("P2F_CODEX") != "1":
            prof = _synthesize_via_llm(
                build_name, target_items or [], pob_data, fallback,
                user_preference=user_preference,
                prior_bd_report=prior_report,
                prior_bd_source=prior_src, pool_data=pool_data,
            )
        if not prof:
            prof = fallback
        priorities.calibrate(prof, evidence)
        pools.assign(prof, pool_data, prof.pop("_pool_weights", None))
        prof["fingerprint"] = fp
        prof["pob_fingerprint"] = pob_fp
        prof["inherited_bd_report"] = bool(prior_report)
        prof["inherited_bd_report_source"] = prior_src if prior_report else ""
        prof["user_customized"] = False

        try:
            WEIGHT_PROFILE_PATH.write_text(json.dumps(prof, ensure_ascii=False, indent=2), encoding="utf-8")
        except Exception:
            pass
        return prof


def update_weight_profile(
    stat_overrides: dict[str, Any] | None = None,
    slot_offense_overrides: dict[str, Any] | None = None,
    hard_floor_overrides: dict[str, Any] | None = None,
    note: str = "",
) -> dict[str, Any]:
    """根据用户明确指令微调并持久化当前 BD 权重蓝图。"""
    import p2f_affix_pools as pools
    pool_name, items, data = pools.latest()
    cur = get_or_build_weight_profile(build_name=pool_name, target_items=items, pool_data=data, allow_llm=False)
    sw = dict(cur.get("stat_weights") or DEFAULT_STAT_WEIGHTS)
    changed: list[str] = []
    for k, v in (stat_overrides or {}).items():
        if k in DEFAULT_STAT_WEIGHTS:
            try:
                nv = round(max(0.0, min(2.5, float(v))), 2)
                sw[k] = nv
                changed.append(f"`{k}={nv:g}`")
            except Exception:
                pass
    sr = dict(cur.get("slot_offense_ratio") or DEFAULT_SLOT_OFFENSE_RATIO)
    for k, v in (slot_offense_overrides or {}).items():
        if k in DEFAULT_SLOT_OFFENSE_RATIO:
            try:
                nv = round(max(0.05, min(0.95, float(v))), 2)
                sr[k] = nv
                changed.append(f"`部位.{k}伤害占比={int(nv*100)}%`")
            except Exception:
                pass
    hf = dict(cur.get("hard_floors") or {"min_boots_ms": 25, "min_belt_charm_slots": 2, "target_chaos_res": 25})
    for k, v in (hard_floor_overrides or {}).items():
        if k in ("min_boots_ms", "min_belt_charm_slots", "target_chaos_res"):
            try:
                hf[k] = int(round(float(v)))
                changed.append(f"`底线.{k}={hf[k]}`")
            except Exception:
                pass

    cur["stat_weights"] = sw
    cur["slot_offense_ratio"] = sr
    cur["hard_floors"] = hf
    cur["user_customized"] = True
    for pool in (cur.get("affix_pools") or {}).get("categories", {}).values():
        for row in [*pool["stats"].values(), *pool.get("variants", [])]:
            if row["key"] in (stat_overrides or {}) and row["key"] in sw:
                row["weight"] = sw[row["key"]]
    cur["source"] = f"{cur.get('source', 'rule_engine')} + 用户微调"
    if note:
        cur["rationale"] = f"{cur.get('rationale', '')}｜用户微调：{note}".strip("｜")
    cur["updated_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
    with _PROFILE_LOCK:
        WEIGHT_PROFILE_PATH.write_text(json.dumps(cur, ensure_ascii=False, indent=2), encoding="utf-8")
    return {"ok": True, "changed": changed, "profile": cur, "markdown": format_weight_profile_markdown(cur)}


_STAT_CN: dict[str, str] = {
    "life": "最大生命", "es": "能量护盾", "mana": "最大魔力", "mana_regen": "魔力回复",
    "armour": "护甲", "evasion": "闪避", "armour_to_ele": "护甲转元素", "block": "格挡",
    "deflect": "偏转", "resists": "元素抗性", "chaos_res": "混沌抗性",
    "flat_fire": "火焰点伤", "flat_cold": "冰霜点伤", "flat_light": "闪电点伤",
    "flat_phys": "物理点伤", "flat_chaos": "混沌点伤",
    "inc_fire": "火焰增伤", "inc_cold": "冰霜增伤", "inc_light": "闪电增伤",
    "inc_phys": "物理增伤", "inc_chaos": "混沌增伤", "inc_ele_atk": "攻击元素伤(WED)",
    "inc_attack": "攻击增伤", "inc_melee": "近战增伤", "inc_spell": "法术增伤", "inc_minion": "召唤物伤",
    "attack_speed": "攻击速度", "cast_speed": "施法速度",
    "plus_melee_lv": "+近战技能等级", "plus_spell_lv": "+法术技能等级",
    "plus_proj_lv": "+投射物技能等级", "plus_minion_lv": "+召唤技能等级",
    "crit_chance": "暴击率", "crit_multi": "暴击伤害",
    "ignite_mag": "点燃/易燃幅度", "bleed_mag": "流血幅度", "poison_mag": "中毒幅度",
    "accuracy": "命中值", "spirit": "精魂", "mana_on_kill": "击杀回蓝",
    "str_stack": "力量堆叠", "dex_stack": "敏捷堆叠", "int_stack": "智慧堆叠",
    "boots_ms": "鞋子移速", "belt_charm_slots": "腰带本体咒符栏位", "shield_armour_to_dmg": "盾甲转伤害",
}


def format_weight_profile_markdown(prof: dict[str, Any]) -> str:
    """将权重蓝图渲染成清晰可读的 Markdown 透明报告（方便用户审核与微调）。"""
    sw = prof.get("stat_weights") or {}
    top_stats = sorted(((k, float(v)) for k, v in sw.items() if float(v) >= 0.8), key=lambda x: -x[1])
    zero_stats = [(_STAT_CN.get(k, k)) for k, v in sw.items() if float(v) <= 0.01 and k in (
        "life", "es", "crit_chance", "crit_multi", "flat_phys", "inc_phys", "inc_spell", "inc_minion", "chaos_res"
    )]
    hf = prof.get("hard_floors") or {}
    inh_s = f" ｜ **已继承**：`{prof.get('inherited_bd_report_source')}`" if prof.get("inherited_bd_report") else ""
    lines = [
        f"### ⚖️ 当前 BD 动态打分权重蓝图（`{prof.get('archetype_summary', '')}`）",
        f"- **权重来源**：`{prof.get('source', '')}`{inh_s} ｜ **更新于**：`{prof.get('updated_at', '')}`",
        f"- **拆解依据**：{prof.get('rationale', '')}",
        f"- **核心高权重词缀（≥0.8×）**：" + "、".join(f"**{_STAT_CN.get(k, k)}** `{v:g}×`" for k, v in top_stats[:12]),
    ]
    if prof.get("marginal"):
        measured = prof["marginal"]
        rows = sorted(measured["gains"].items(), key=lambda x: -max(x[1]["dps"], x[1]["ehp"]))
        lines.append(f"- **目标 PoB 单词条实算 · {measured['skill']}**（样例增益不可直接相加）")
        for key, row in rows[:8]:
            lines.append(f"  - {_STAT_CN.get(key,key)} · {row['sample']} · DPS {row['dps']:+g}% / EHP {row['ehp']:+g}%")
    for cat, pool in (prof.get("affix_pools") or {}).get("categories", {}).items():
        rows = pool.get("variants") or pool["stats"].values()
        lines.append(f"- **{cat}**（读取 {pool['count']} 类）")
        by_side = {}
        for row in sorted(rows, key=lambda r: -r["weight"]):
            if row["weight"] > 0:
                by_side.setdefault(row.get("side") or "其他", {}).setdefault(row["text"], row["weight"])
        for side, weights in by_side.items():
            lines.append(f"  - {side} " + "、".join(
                f"{text} {weight}×" for text, weight in list(weights.items())[:3]))
    if zero_stats:
        lines.append(f"- **已屏蔽/置零词缀（0× 防花冤枉钱）**：" + "、".join(f"`{x}`" for x in zero_stats[:10]))
    if prof.get("anti_mods"):
        lines.append("- **🚫 机制陷阱避坑**：" + "；".join(f"**{a['mod']}**（{a['reason']}）" for a in prof["anti_mods"][:4]))
    lines.append(
        f"- **功能与生存底线**：鞋子移速 ≥ `{hf.get('min_boots_ms', 25)}%` ｜ 腰带本体咒符位 ≥ `{hf.get('min_belt_charm_slots', 2)}` 槽（主线永久 +1 另计，共 {int(hf.get('min_belt_charm_slots', 2)) + 1} 位） ｜ 混抗目标 `{hf.get('target_chaos_res', 25)}%`"
    )
    return "\n".join(lines)


def format_top_weights_compact(prof: dict[str, Any]) -> str:
    """单行摘要，用于采购报告抬头透明展示当前采用的核心权重。"""
    sw = prof.get("stat_weights") or {}
    top = sorted(((k, float(v)) for k, v in sw.items() if float(v) >= 1.0), key=lambda x: -x[1])[:7]
    zeros = [_STAT_CN.get(k, k) for k in ("life", "es", "crit_chance", "flat_phys", "chaos_res") if float(sw.get(k, 1.0)) <= 0.01]
    t_str = " / ".join(f"{_STAT_CN.get(k, k)} {v:g}×" for k, v in top)
    z_str = f" ｜ 0×屏蔽: {'/'.join(zeros)}" if zeros else ""
    return f"{t_str}{z_str}"


def install_into_p2f() -> None:
    """零侵入挂载第 6 位专职专家「⚖️ BD 权重拆解专家」与权重工具到 P2F。"""
    import agent_demo
    import multi_agent

    for schema in (WEIGHT_BUILD_TOOL_SCHEMA, WEIGHT_UPDATE_TOOL_SCHEMA):
        tname = schema["function"]["name"]
        if not any(t.get("function", {}).get("name") == tname for t in agent_demo.TOOLS):
            agent_demo.TOOLS.append(schema)
        multi_agent.TOOLS_BY_NAME[tname] = schema

    if "weight_architect" not in multi_agent.EXPERT_META:
        want = [WEIGHT_BUILD_TOOL_NAME, WEIGHT_UPDATE_TOOL_NAME, "get_my_cn_character", "calc_pob_dps", "search_keywords"]
        multi_agent.EXPERT_META["weight_architect"] = {
            "label": "⚖️ BD 权重拆解专家",
            "tools": [t for t in want if t in multi_agent.TOOLS_BY_NAME],
        }
    # 同时允许采购专家调用权重工具，方便采购前按用户要求临时调权
    if "procurement" in multi_agent.EXPERT_META:
        for tname in (WEIGHT_BUILD_TOOL_NAME, WEIGHT_UPDATE_TOOL_NAME):
            if tname not in multi_agent.EXPERT_META["procurement"]["tools"]:
                multi_agent.EXPERT_META["procurement"]["tools"].append(tname)

    if not getattr(multi_agent.build_expert_prompt, "_p2f_wa_wrapped", False):
        orig_bep = multi_agent.build_expert_prompt

        def wrapped_bep_wa(expert_key: str, concise: bool = True, for_multi: bool = False, **kwargs) -> str:
            if expert_key == "weight_architect":
                return (
                    "你是《流放之路2》（PoE2 1.0）**⚖️ BD 权重拆解专家**（第 6 位专职专家）。\n"
                    "你的职责是深度拆解当前 BD 的防御体系（血甲/CI纯盾/MOM大法师/闪避偏转/血盾）与伤害乘区（主元素/物理/召唤/暴击/非暴击/异常/百属/盾甲转伤），"
                    "重构一份透明可审核的动态装备打分权重蓝图供采购专家执行。\n"
                    "1. 拆解或查看权重时必须调用 `analyze_build_scoring_weights`；用户要求修改某些词缀权重时必须调用 `update_build_weight_profile`。\n"
                    "2. 目标装备是机制线索。评估未出现在目标装备上的可用词条，核对 PoB 实测收益，区分无效词条、属性溢出与必须补足的门槛。"
                    "完整输出权重蓝图中的核心高权重词缀、已屏蔽的 0× 无效词缀及原因、功能底线，告知用户随时可一句话微调。\n"
                    "3. 严禁提及 PoE1，严禁编造数据。"
                )
            return orig_bep(expert_key, concise=concise, for_multi=for_multi, **kwargs)

        wrapped_bep_wa._p2f_wa_wrapped = True  # type: ignore[attr-defined]
        multi_agent.build_expert_prompt = wrapped_bep_wa

    if not getattr(multi_agent.local_route_query, "_p2f_wa_wrapped", False):
        orig_route = multi_agent.local_route_query

        def wrapped_route_wa(user_messages: list) -> dict:
            raw_q = str((user_messages[-1].get("content") if user_messages else "") or "")
            for sep in ("\n### 【已由 P2F", "\n### 【已绑定", "\n- **来源页面**", "### 【已由 P2F", "### 【已绑定"):
                idx = raw_q.find(sep)
                if idx >= 0:
                    raw_q = raw_q[:idx]
            q = raw_q.strip().lower()
            wa_kws = ("权重", "打分权重", "重构权重", "调高权重", "调低权重", "权重蓝图", "屏蔽暴击", "词缀权重")
            if any(k in q for k in wa_kws) and not any(k in q for k in ("采购清单", "购物清单", "买哪件", "多少钱")):
                return {
                    "route": "single",
                    "expert": "weight_architect",
                    "reason": "本地规则路由 → ⚖️ BD 权重拆解专家（重构/微调当前 BD 装备打分权重蓝图）",
                }
            return orig_route(user_messages)

        wrapped_route_wa._p2f_wa_wrapped = True  # type: ignore[attr-defined]
        multi_agent.local_route_query = wrapped_route_wa

    if not getattr(agent_demo.dispatch_tool, "_p2f_wa_wrapped", False):
        orig_dispatch = agent_demo.dispatch_tool

        def wrapped_dispatch_wa(db: Any, name: str, args: dict) -> str:
            a = args or {}
            if name == WEIGHT_BUILD_TOOL_NAME:
                import p2f_affix_pools as pools
                pool_name, targets, data = pools.latest(db)
                prof = get_or_build_weight_profile(
                    target_items=targets, pool_data=data,
                    build_name=str(a.get("build_name") or pool_name),
                    force_rebuild=bool(a.get("force_rebuild", False)),
                    allow_llm=True,
                    user_preference=str(a.get("user_preference") or ""),
                )
                return json.dumps({
                    "ok": True,
                    "profile": {k: v for k, v in prof.items() if k != "affix_pools"},
                    "markdown": format_weight_profile_markdown(prof),
                }, ensure_ascii=False)
            if name == WEIGHT_UPDATE_TOOL_NAME:
                res = update_weight_profile(
                    stat_overrides=a.get("stat_overrides"),
                    slot_offense_overrides=a.get("slot_offense_overrides"),
                    hard_floor_overrides=a.get("hard_floor_overrides"),
                    note=str(a.get("note") or ""),
                )
                return json.dumps(res, ensure_ascii=False)
            return orig_dispatch(db, name, args)

        wrapped_dispatch_wa._p2f_wa_wrapped = True  # type: ignore[attr-defined]
        agent_demo.dispatch_tool = wrapped_dispatch_wa
        multi_agent.dispatch_tool = wrapped_dispatch_wa
