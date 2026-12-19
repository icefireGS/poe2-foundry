#!/usr/bin/env python3
"""
P2F 零侵入扩展插件：PoB 2 分享码 / pobb.in 链接 / poe.ninja 链接解析工具（零第三方依赖）
- 联动 P2F 本地 1.0 全量中文图鉴（自动翻译英文暗金名、技能/辅助宝石名、天赋大点/基石/升华节点）
- 通过运行时挂载注入 agent_demo 与 multi_agent，不修改官方文件，免疫 P2F 在线更新覆盖
"""
from __future__ import annotations
import p2f_weapon_sets as ws
import p2f_character_snapshot as character_data

import base64
import math
import json
import os
import copy
import re
import p2f_resistance as resistance
import threading
import time
import urllib.parse
import urllib.request
import uuid
import xml.etree.ElementTree as ET
import zlib
from pathlib import Path
from typing import Any

TOOL_NAME = "import_build_code"
CALC_TOOL_NAME = "calc_pob_dps"
UPD_TOOL_NAME = "check_pob2_update"
MY_CHAR_TOOL_NAME = "get_my_cn_character"
PLAN_TREE_TOOL_NAME = "plan_passive_tree_for_budget"

TOOL_SCHEMA: dict[str, Any] = {
    "type": "function",
    "function": {
        "name": TOOL_NAME,
        "description": (
            "解析《流放之路2》角色构筑代码或链接，支持：(1) poe.ninja 右上角 'Copy PoB code' 复制出来的 PoB 分享码(eNp...)；"
            "(2) pobb.in 分享链接（自动拉取 /raw 解码）；(3) WeGame 国服分享链接（只读参考 BD，不绑定为我的角色）；(4) poe.ninja 角色链接（自动解析网址中的职业/暗金/技能并映射中文图鉴）。"
            "返回完整的中文翻译后暗金、穿戴装备词缀、技能连线、升华/基石/核心大点天赋与面板数据，供深度拆解 BD 思路。"
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "source": {
                    "type": "string",
                    "description": "PoB 分享码文本（eNp...）、pobb.in、WeGame 国服分享或 poe.ninja 角色链接",
                },
            },
            "required": ["source"],
        },
    },
}

CALC_TOOL_SCHEMA: dict[str, Any] = {
    "type": "function",
    "function": {
        "name": CALC_TOOL_NAME,
        "description": (
            "调用本地 Path of Building (PoE2) 无头引擎进行真实数值计算（约 2.5 秒），自动补全 1.0 缺失武器与技能，输出精准的 "
            "TotalDPS / CombinedDPS / 点燃或流血 DPS / 攻速(Speed) / 暴击 / 蓝耗(ManaCost) / 抗性 / 有效血池(TotalEHP) / 各元素最大承伤，"
            "并一次性附带全部主力技能组的 all_skills_dps 对比表。"
            "支持传 skill_name（中/英文技能名如 '剔骨' 或 'Eviscerate'）直接定位指定技能，也支持传 custom_mods 做换装/加点试穿模拟(What-If)！"
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "source": {
                    "type": "string",
                    "description": "默认传 'latest' 直接计算最近一次导入的 PoB 角色，也可传 PoB 分享码或 pobb.in 链接",
                },
                "skill_name": {
                    "type": "string",
                    "description": "可选：按中/英文技能名精准指定要计算的主技能（如 '剔骨'、'Eviscerate'、'地狱步伐'、'Infernal Step'），优先级高于猜组号",
                },
                "custom_mods": {
                    "type": "string",
                    "description": "可选：用于试穿模拟的英文 PoE2 词缀（如 '+200 to maximum Life\\n20% increased Attack Speed\\nAdds 50 to 100 Fire Damage to Attacks'）",
                },
                "main_skill_group": {
                    "type": "integer",
                    "description": "可选：切换要计算 DPS 的技能组序号（从 1 开始，与档案中的「技能组N」严格一致）",
                },
            },
            "required": ["source"],
        },
    },
}

UPD_TOOL_SCHEMA: dict[str, Any] = {
    "type": "function",
    "function": {
        "name": UPD_TOOL_NAME,
        "description": "检查本地 Path of Building (PoE2) 计算引擎是否为 GitHub 最新版本；当 apply=true 时执行 SHA-1 增量更新（自动同步 1.0 新武器/新技能公式）。",
        "parameters": {
            "type": "object",
            "properties": {
                "apply": {
                    "type": "boolean",
                    "description": "是否立即执行增量更新（默认 false 仅检查）",
                },
            },
        },
    },
}

MY_CHAR_TOOL_SCHEMA: dict[str, Any] = {
    "type": "function",
    "function": {
        "name": MY_CHAR_TOOL_NAME,
        "description": (
            "获取用户绑定的《流放之路2》国服当前角色完整状态（来自 WeGame 官方实时分享，含当前等级、职业、抗性、血量、游戏内技能 DPS、"
            "16 件穿戴装备及符文词缀、全部技能与辅助连线、已点天赋树与升华）。"
            "当用户询问「我当前角色怎么提升」「对照我的号怎么往这套 BD 转型」「我有什么短板」「刷新我的国服角色」时必须调用此工具！"
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "section": {"type":"string", "enum":list(character_data.SECTIONS), "description":"读取本轮角色快照。audit 复核孔位、珠宝词缀、基石、精魂和 PoB 单点收益。raw_ 为国服脱敏源结构，原始 socket 从0开始。target_ 为独立的目标 PoB 文件数据，不能借用其孔数。"},
                "index": {"type":"integer","minimum":1,"description":"audit 可选传已点叶节点 ID 复算。忍者网 target_raw_* 和网页分区按页读取，其他列表按记录读取，从1开始。技能按组号查，避免超长被截断。"},
                "share_url": {
                    "type": "string",
                    "description": "可选：仅用户明确要求绑定本人角色时提供的 WeGame 分享链接，参考 BD 请用 import_build_code 解析（https://www.wegame.com.cn/helper/poe2/#/share/...）；不传则读取已绑定的国服角色",
                },
                "refresh": {
                    "type": "boolean",
                    "description": "未绑定本轮快照时是否实时刷新。本轮已绑定的专家共享一次读取结果。",
                },
            },
        },
    },
}

def _estimate_general_main_budget(level: int, node_ids: Any, matched_main_cnt: int) -> dict[str, Any]:
    """估算「常规主天赋树」可用点数，明确排除武器组被动。

    1.0 角色常规点 = (等级 - 1) + 战役任务点 24；万兵之主「多重大师」(50042) 会把 6 点常规点
    转成武器组被动（weaponPassivePointsGranted=6 / passivePointsGranted=-6）。当前树里被 WeGame
    标成 hashes 的节点不区分主树/武器组；若直接拿「非升华匹配节点数」当主树预算，会把仍留在
    主树图里的武器组被动也算进去（本角色为 3 个双手武器伤害点），导致 AI 多规划 3 点。
    """
    lvl = int(level or 0)
    ids = {str(x) for x in (node_ids or [])}
    converted = 6 if "50042" in ids else 0
    quest_points = 24
    cap = max(0, (lvl - 1) + quest_points - converted) if lvl > 0 else 0
    raw = int(matched_main_cnt or 0)
    budget = raw
    if cap > 0 and (budget <= 0 or budget > cap):
        budget = cap
    return {
        "budget": max(10, int(budget)),
        "level": lvl,
        "quest_points": quest_points,
        "converted": converted,
        "general_cap": cap,
        "matched_raw": raw,
        "excluded_weapon_points": max(0, raw - max(10, int(budget))),
    }


PLAN_TREE_TOOL_SCHEMA: dict[str, Any] = {
    "type": "function",
    "function": {
        "name": PLAN_TREE_TOOL_NAME,
        "description": (
            "按用户当前实际可用的**常规主天赋树**点数预算（不含武器组被动；如 Lv.62 常规约 79 点，严禁直接照搬满级 128 点树），在本地 5,157 节点真实天赋图上规划一条"
            "严格 ≤ budget_points、100% 连通、0 孤立点的【现阶段可执行加点方案】，同时精确计算与用户国服当前天赋树的洗点差异（保留/洗掉/新增点数），"
            "并自动将该现阶段加点方案同步绘制到右侧天赋树视图！"
            "凡涉及「按我当前等级/点数怎么加点」「现阶段转型天赋怎么点」「给我一套 XX 点天赋方案」时，天赋树专家必须调用此工具！"
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "budget_points": {
                    "type": "integer",
                    "description": "当前常规主天赋树可用点数上限（不含武器组被动；留空/传 0 则按等级、战役任务与多重大师 6 点转换自动计算，避免把武器组被动算进主树）",
                },
                "priority_targets": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "按优先级从高到低排列的必点/核心基石与大点名称列表（中/英文均可，如 ['巨人之血', '炽焰武臂', '剧烈爆发', '烈焰看守者', '宏伟巨剑', '胆识与荣耀']）",
                },
                "ascendancy_targets": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "可选：按优先级排列的升华大点名称（如 ['Vaal Artefacts', 'Manifold Master']）",
                },
                "asc_budget": {
                    "type": "integer",
                    "description": "可选：当前阶段真实升华点数上限（如 4 / 6 / 8，默认 8）",
                },
                "class_name": {
                    "type": "string",
                    "description": "可选：基础职业或升华名（默认自动继承当前角色/导入BD）",
                },
                "ascendancy": {
                    "type": "string",
                    "description": "可选：升华名（如 'Master at Arms' 或 '万兵之主'）",
                },
                "fill_from_target_pob": {
                    "type": "boolean",
                    "description": "当 priority_targets 点完后仍有剩余预算时，是否从目标满级 BD 的其余核心大点中按最省点顺路补满至 budget_points（默认 true）",
                },
                "plan_title": {
                    "type": "string",
                    "description": "可选：该现阶段方案简短标题（如 'Lv.62 转型期 81点过渡方案'）",
                },
            },
            "required": ["priority_targets"],
        },
    },
}

_INDEX_CACHE: dict[int, dict[str, Any]] = {}
_LAST_PARSED_BUILD: dict[str, Any] | None = None
_PASSIVE_GRAPH_CACHE: dict[str, Any] | None = None
_RAW_VARIANTS_CACHE: dict[str, Any] | None = None
_POB2_CLASS_SWITCHABLE_CACHE: dict[str, dict[str, dict[str, Any]]] | None = None

_EXT_LOCK = threading.Lock()
_EXT_BOOT_ID = uuid.uuid4().hex[:10]
_EXT_SEQ = 0
_EXT_LATEST: dict[str, Any] | None = None
_EXT_TREE_PLAN_SEQ = 0
_EXT_TREE_PLAN_LATEST: dict[str, Any] | None = None


def _hydrate_saved_tree_plan_for_inbox() -> None:
    """P2F 重启后把已落盘的 AI 天赋方案重新挂到扩展通道，避免网页恢复本地旧树（如 78 点）。"""
    global _EXT_TREE_PLAN_SEQ, _EXT_TREE_PLAN_LATEST
    if _EXT_TREE_PLAN_LATEST is not None:
        return
    try:
        ap = Path(__file__).resolve().parent / "last_ai_tree_plan.json"
        if not ap.exists():
            return
        d = json.loads(ap.read_text(encoding="utf-8"))
        if not isinstance(d, dict) or not d.get("node_ids"):
            return
        seq = max(int(_EXT_TREE_PLAN_SEQ or 0), int(time.time()))
        _EXT_TREE_PLAN_SEQ = seq
        _EXT_TREE_PLAN_LATEST = {"seq": seq, "ts": time.time(), **d}
    except Exception:
        return


# 严格匹配连续 Base64 字符（绝不包含空白字符，避免把后面的空格和 "BD" 等字吞进去导致解码失败！）
POB_CODE_RE = re.compile(r"(?<![A-Za-z0-9\-_+=/])(e[JNA][A-Za-z0-9\-_+=/]{80,})")
POB_URL_RE = re.compile(r"https?://[^\s]*(?:pobb\.in/[A-Za-z0-9_\-]+|poe\.ninja/(?:poe2/)?pob/[A-Za-z0-9_\-]+)", re.IGNORECASE)


def _norm_en(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", (text or "").lower()).strip()


def _get_db_en_indexes(db: Any) -> dict[str, Any]:
    key = id(db)
    if key in _INDEX_CACHE:
        return _INDEX_CACHE[key]

    uniq_by_en: dict[str, dict[str, Any]] = {}
    for u in getattr(db, "uniques", []) or []:
        en = _norm_en(u.get("english_name") or "")
        if en and en not in uniq_by_en:
            uniq_by_en[en] = u

    skill_by_en: dict[str, dict[str, Any]] = {}
    for s in getattr(db, "skills", []) or []:
        en = _norm_en(s.get("english_name") or "")
        if en and en not in skill_by_en:
            skill_by_en[en] = s
        # 去掉末尾 Support 后缀也建一个别名，兼容 PoB 宝石命名差异
        if en.endswith(" support"):
            short_en = en[:-8].strip()
            if short_en and short_en not in skill_by_en:
                skill_by_en[short_en] = s

    idx = {"uniques": uniq_by_en, "skills": skill_by_en}
    _INDEX_CACHE[key] = idx
    return idx


def _translate_unique(db: Any, name: str) -> str:
    if not name:
        return ""
    idx = _get_db_en_indexes(db)["uniques"]
    hit = idx.get(_norm_en(name))
    if hit:
        cn = hit.get("name") or ""
        return f"{cn} ({name})" if cn else name
    return name


_EXTRA_SKILL_CN_MAP: dict[str, str] = {
    "infernal step": "地狱步伐",
    "blood of the arena": "斗场之血",
    "blades of the blackguard": "乌旗守卫之刃",
    "sand of the dunes": "大漠之沙",
    "forge of the molten one": "熔炉之铸",
    "infernal empowerment": "炼狱强化",
}


def _translate_skill(db: Any, name: str) -> str:
    if not name:
        return ""
    idx = _get_db_en_indexes(db)["skills"]
    n = _norm_en(name)
    hit = idx.get(n) or idx.get(re.sub(r"\s+support$", "", n).strip())
    if hit:
        cn = hit.get("name") or ""
        return f"{cn} ({name})" if cn else name
    extra_cn = _EXTRA_SKILL_CN_MAP.get(n)
    if extra_cn:
        return f"{extra_cn} ({name})"
    return name


def _decode_pob_code(code: str) -> str:
    cleaned = re.sub(r"\s+", "", code.strip())
    # 兼容 URL-safe base64 与缺失 padding
    cleaned = cleaned.replace("-", "+").replace("_", "/")
    pad = (-len(cleaned)) % 4
    if pad:
        cleaned += "=" * pad
    raw = base64.b64decode(cleaned)
    xml_bytes = zlib.decompress(raw)
    return xml_bytes.decode("utf-8", errors="replace")


def _fetch_remote_pob_raw(url: str) -> str:
    u = url.strip().rstrip("/")
    candidates: list[str] = []
    if "pobb.in/" in u.lower():
        m = re.search(r"pobb\.in/([A-Za-z0-9_\-]+)", u, re.IGNORECASE)
        if not m:
            raise ValueError("无法识别 pobb.in 分享 ID")
        candidates.append(f"https://pobb.in/{m.group(1)}/raw")
    elif "poe.ninja/" in u.lower() and "/pob/" in u.lower():
        candidates.append(u + "/raw")
        candidates.append(u)
    else:
        candidates.append(u)

    last_err: Exception | None = None
    for target in candidates:
        try:
            req = urllib.request.Request(
                target,
                headers={"User-Agent": "Path of Building/2.0 (PoE2-Foundry-Importer)"},
            )
            with urllib.request.urlopen(req, timeout=15) as resp:
                txt = resp.read().decode("utf-8", errors="replace").strip()
                m_code = POB_CODE_RE.search(txt)
                if m_code:
                    return m_code.group(1)
                if txt.startswith(("eJ", "eN", "eA")):
                    return txt
        except Exception as e:
            last_err = e
    raise ValueError(f"远程拉取 PoB 代码失败 ({last_err})")


_WISDOM_OF_MAJI_NODE_ID = "42253"


def _is_bonded_mod_text(text: str) -> bool:
    """识别符文/魔偶的羁绊（Bonded）词缀；它们仅在萨满「圣贤智慧」等显式生效时才算激活。"""
    return bool(re.search(r"羁绊|Bonded\s*:", str(text or ""), re.I))


def _has_wisdom_of_the_maji(node_ids: list[str] | set[str] | None) -> bool:
    """判断角色/构筑是否点了萨满升华「圣贤智慧」（Wisdom of the Maji），从而激活符文羁绊。"""
    return _WISDOM_OF_MAJI_NODE_ID in {str(x) for x in (node_ids or [])}


def _parse_pob_item_text(raw_text: str, db: Any) -> dict[str, Any]:
    lines = [ln.strip() for ln in (raw_text or "").splitlines() if ln.strip()]
    rarity = "Rare"
    name = ""
    base_type = ""
    ilvl = ""
    corrupted = mirrored = sanctified = False
    selected_variants: set[str] = set()
    props: list[str] = []
    mods: list[str] = []

    skip_prefixes = (
        "Rarity:", "Unique ID:", "Item Level:", "Quality:", "Sockets:", "LevelReq:",
        "Implicits:", "Variant:", "Selected Variant:", "Selected Alt Variant", "Has Alt Variant",
        "League:", "Crafted:", "Prefix:", "Suffix:", "Radius:", "Limited to:",
        "ArmourBasePercentile:", "EvasionBasePercentile:", "EnergyShieldBasePercentile:",
        "WardBasePercentile:", "Mirrored", "Split", "Item Class:", "Charm Slots:",
        "Rune Sockets:", "Requirements:", "Requires Level", "Weapon Range:", "Reload Time:",
        "Catalyst:", "CatalystQuality:", "Unidentified", "Foil Unique",
    )
    keep_prop_prefixes = (
        "Armour:", "Evasion:", "Energy Shield:", "Physical Damage:", "Elemental Damage:",
        "Chaos Damage:", "Critical Strike Chance:", "Attacks per Second:", "Spirit:",
        "Block Chance:", "Grants Skill:",
    )

    body_lines: list[str] = []
    in_mods = False
    for ln in lines:
        if ln.startswith("Rarity:"):
            rarity = ln.split(":", 1)[1].strip()
        elif ln.startswith("Item Level:"):
            ilvl = ln.split(":", 1)[1].strip()
        elif ln.startswith("Selected Variant:") or ln.startswith("Selected Alt Variant"):
            v = ln.split(":", 1)[1].strip()
            if v:
                selected_variants.add(v)
        elif ln.startswith("Implicits:"):
            in_mods = True
        elif ln.startswith(("Quality:", "CatalystQuality:", "Catalyst:")):
            props.append(ln)
        elif ln == "Mirrored":
            mirrored = True
        elif ln == "Sanctified":
            sanctified = True
        elif ln == "Corrupted":
            corrupted = True
        elif any(ln.startswith(p) for p in keep_prop_prefixes):
            props.append(ln)
        elif any(ln.startswith(p) for p in skip_prefixes):
            continue
        elif in_mods or (ln.startswith("{") and "}" in ln):
            in_mods = True
            # 若装备有 Selected Variant，过滤掉非当前变体的历史/旧版本词缀，防止同件暗金出现自相矛盾词条
            vm = re.search(r"\{variant:([^}]+)\}", ln, re.IGNORECASE)
            if vm and selected_variants:
                mod_vars = {x.strip() for x in vm.group(1).split(",") if x.strip()}
                if mod_vars and not (mod_vars & selected_variants):
                    continue
            # 保留符文/基底/分裂/腐化等重要来源标记，清除 {range:...}/{tags:...} 噪音
            tag_prefix = ""
            if "{rune}" in ln.lower() or "{augment}" in ln.lower():
                tag_prefix = "[符文]"
            elif "{enchant}" in ln.lower():
                tag_prefix = "[附魔]"
            elif "{fractured}" in ln.lower():
                tag_prefix = "[分裂]"
            elif "{desecrated}" in ln.lower():
                tag_prefix = "[渎灵]"
            elif "{crafted}" in ln.lower():
                tag_prefix = "[工艺]"
            clean_mod = re.sub(r"\{[^}]*\}", "", ln).strip()
            if clean_mod:
                mods.append(f"{tag_prefix}{clean_mod}")
        else:
            body_lines.append(ln)

    rar_u = rarity.upper()
    if rar_u in ("UNIQUE", "RARE") and len(body_lines) >= 2:
        name = body_lines[0]
        base_type = body_lines[1]
        mods = body_lines[2:] + mods
    elif len(body_lines) >= 1:
        name = body_lines[0]
        base_type = body_lines[0]
        mods = body_lines[1:] + mods

    from p2f_wegame_importer import item_quality
    display = _translate_unique(db, name) if rar_u == "UNIQUE" else (f"{name} ({base_type})" if base_type and base_type != name else name)
    return {
        "rarity": rarity,
        "name": display,
        "base_type": base_type,
        "ilvl": ilvl,
        "corrupted": corrupted,
        "mirrored": mirrored,
        "sanctified": sanctified,
        "item_quality": item_quality(props),
        "props": props,
        "mods": mods,
    }


def spirit_export(root, stats):
    from p2f_quest_panel import SPIRIT

    cfg = root.find("Config")
    if cfg is None:
        active = None
    else:
        active = next((s for s in cfg.findall("ConfigSet")
                       if s.get("id") == cfg.get("activeConfigSet", "1")), cfg)
    flags = {i.get("name"): i.get("boolean") for i in active.findall("Input")
             if i.get("name") in SPIRIT} if active is not None else {}
    return {"export": {k: stats[k] for k in ("Spirit", "SpiritUnreserved") if k in stats},
            "quest_flags": flags}


def ninja_spirit_calc(xml, audit):
    """Run the unchanged build and a reward-only control in one PoB process."""
    import p2f_pob_calc as pc
    import p2f_quest_panel as quests

    calc = {}
    raw = audit.get("export", {})
    try:
        negative = float(raw.get("SpiritUnreserved", 0)) < 0
    except (ValueError, TypeError):
        negative = False
    if negative:
        control = ET.fromstring(xml)
        quests.apply(control, dict.fromkeys(quests.SPIRIT, True))
        calc = pc.batch_what_if_pob_xml(xml, [
            {"id": "rewards", "xml": ET.tostring(control, encoding="unicode")}
        ], timeout_sec=18)
        if calc.get("ok"):
            trial = (calc.pop("batch", {}) or {}).get("rewards", {})
            st = trial.get("stats", {})
            base = calc.get("stats", {})
            if (base.get("P2FWeaponSet") and calc.get("main_skill") and
                    st.get("P2FWeaponSet") == base.get("P2FWeaponSet") and
                    trial.get("main_skill") == calc.get("main_skill") and
                    all(st.get(k) is not None for k in ("Spirit", "SpiritUnreserved"))):
                audit["reward_control"] = {k: st[k] for k in ("Spirit", "SpiritUnreserved")}
        if "reward_control" not in audit:
            audit["control_failed"] = True
    if not calc.get("ok"):
        calc = pc.calculate_pob_xml_isolated(xml, timeout_sec=18)
    if calc.get("ok"):
        stats = calc.get("stats", {})
        audit["local"] = {k: stats[k] for k in ("Spirit", "SpiritUnreserved") if k in stats}
        audit["weapon_set"] = stats.get("P2FWeaponSet")
        audit["reservations"] = calc.get("spirit_reservations", [])
    return calc


def spirit_note(audit):
    if not audit:
        return ""
    from p2f_quest_panel import SPIRIT

    def values(source):
        return tuple(source.get(k) for k in ("Spirit", "SpiritUnreserved"))

    raw = values(audit["export"])
    local = values(audit.get("local", {}))
    if raw == local == (None, None):
        return ""
    notes = []
    for label, pair in (("原始导出", raw), ("本地 PoB", local)):
        if pair != (None, None):
            notes.append(f"{label}总精魂 {pair[0] if pair[0] is not None else '未知'}，剩余 {pair[1] if pair[1] is not None else '未知'}")
    flags = audit["quest_flags"]
    if all(flags.get(k) == "false" for k in SPIRIT):
        notes.append("导出中三项剧情精魂奖励全部关闭，实际完成情况未知")
    elif not all(flags.get(k) in ("true", "false") for k in SPIRIT):
        notes.append("未写全任务开关，不能据此判定未领取")
    if audit.get("reservations"):
        rows = audit["reservations"]
        detail = "、".join(f"{r['skill']} {r['amount']:g}" for r in rows)
        notes.append(f"武器组 {audit.get('weapon_set') or '?'} 的 PoB 技能保留明细为 {detail}")
        if None not in local and sum(r["amount"] for r in rows) != local[0] - local[1]:
            notes.append("技能明细与面板保留未对齐，不能按明细合计采购")
    if ctrl := audit.get("reward_control"):
        notes.append(f"仅假设三项任务已完成，PoB 剩余精魂 {ctrl['SpiritUnreserved']:g}")
        if ctrl["SpiritUnreserved"] < 0:
            notes.append("任务奖励仍不足，先核实哪些技能同时启用及其辅助保留")
        elif local[1] is not None and local[1] < 0:
            notes.append("任务状态足以改变可行性，须核实后再决策")
    elif audit.get("control_failed"):
        notes.append("任务对照未完成")
    try:
        if any(float(a) != float(b) for a, b in zip(raw, local) if a is not None and b is not None):
            notes.append("两次结果不一致，核对武器组、启用技能和保留倍率")
    except (TypeError, ValueError):
        notes.append("精魂数值无法核实")
    notes.append("以实穿面板核实，禁止直接推断采购缺口或自动补满任务奖励")
    return "。".join(notes)


def target_reference(root):
    """Keep exported values tied to the original selection even if the skill sweep changes it."""
    build = root.find("Build")
    if build is None:
        return {}
    values = {ps.get("stat"): ps.get("value") for ps in build.findall("PlayerStat")}
    try:
        group = int(build.get("mainSocketGroup", ""))
        stats = {k: float(values[k]) for k in ("CombinedDPS", "TotalEHP", "Spirit", "SpiritUnreserved") if k in values}
        if not all(map(math.isfinite, stats.values())) or stats["CombinedDPS"] <= 0 or stats["TotalEHP"] <= 0:
            return {}
    except (ValueError, KeyError, TypeError):
        return {}
    context = ws.describe(root)
    n = context["active"]
    row = next((g for g in context["groups"] if g["group"] == group), None)
    if not row or not row["enabled"] or not row["skill"] or (row["flags"] and not row["flags"].get(n)):
        return {}
    config = root.find("Config")
    flags = {}
    if config is not None:
        active = config.get("activeConfigSet", "1")
        cs = next((c for c in config.findall("ConfigSet") if c.get("id") == active), config)
        for v in cs.findall("Input"):
            name = v.get("name", "")
            if name.startswith("quest"):
                continue
            if v.get("boolean") == "true":
                flags[name] = True
            elif v.get("number") or v.get("string"):
                flags[name] = v.get("number") or v.get("string")
    return dict(level=build.get("level"), weapon_set=n, group=group, skill=row["skill"],
                conditions=flags, **stats)


TARGET_RULE = ("目标仅作参考，按同武器组、同技能和相同战斗条件比较 CombinedDPS 与 TotalEHP，"
               "标明等级差异，禁止累加各组输出。精魂为负先核查导出任务奖励、总精魂、辅助倍率及武器组，禁止据此判定玩家缺精魂。")


def _parse_pob_xml(xml_text: str, db: Any) -> dict[str, Any]:
    root = ET.fromstring(xml_text)

    # 1. 角色与核心面板统计
    build_el = root.find("Build")
    overview: dict[str, Any] = {}
    stats_keep = {
        "Level", "Life", "EnergyShield", "Mana", "Spirit", "SpiritUnreserved", "TotalDPS", "CombinedDPS",
        "FullDPS", "TotalDotDPS", "IgniteDPS", "BleedDPS", "PoisonDPS", "AverageDamage",
        "Speed", "CritChance", "CritMultiplier", "HitChance", "Armour", "Evasion",
        *resistance.FIELDS, "TotalEHP", "EffectiveBlockChance",
    }
    stats: dict[str, str] = {}
    if build_el is not None:
        overview = {
            "level": build_el.attrib.get("level", ""),
            "class": build_el.attrib.get("className", ""),
            "ascendancy": build_el.attrib.get("ascendClassName", ""),
            "main_socket_group": build_el.attrib.get("mainSocketGroup", ""),
            "weapon_set": str(ws.active(root.find("Items"))),
        }
        for ps in build_el.findall("PlayerStat"):
            sname = ps.attrib.get("stat", "")
            if sname in stats_keep:
                stats[sname] = ps.attrib.get("value", "")

    # 2. 穿戴装备
    items_by_id: dict[str, dict[str, Any]] = {}
    equipped: dict[str, dict[str, Any]] = {}
    empty_weapon_slots: list[str] = []
    items_el = root.find("Items")
    if items_el is not None:
        for it_el in items_el.findall("Item"):
            iid = it_el.attrib.get("id", "")
            if iid:
                items_by_id[iid] = _parse_pob_item_text(it_el.text or "", db)

        # 读取激活的 ItemSet 或直接读取 Slot
        active_set_id = items_el.attrib.get("activeItemSet", "1")
        slot_container = items_el
        for iset in items_el.findall("ItemSet"):
            if iset.attrib.get("id") == active_set_id:
                slot_container = iset
                break
        for sl in slot_container.findall("Slot"):
            slot_name = sl.attrib.get("name", "")
            ref_id = sl.attrib.get("itemId", "")
            if slot_name and ref_id and ref_id in items_by_id:
                equipped[slot_name] = items_by_id[ref_id]
            elif slot_name in ("Weapon 1", "Weapon 2") and (not ref_id or ref_id == "0"):
                empty_weapon_slots.append(slot_name)

    # 3. 技能与辅助连线（完整保留全部 SkillSet 下的技能组，含切武器套/未勾选DPS/装备自带技能，绝不漏技能！）
    skill_groups: list[dict[str, Any]] = []
    skills_el = root.find("Skills")
    if skills_el is not None:
        active_skill_set = skills_el.attrib.get("activeSkillSet", "1")
        s_containers = []
        skill_sets = skills_el.findall("SkillSet")
        if skill_sets:
            # 优先激活的 SkillSet，若为空则扫描全部 SkillSet
            matched_sets = [ss for ss in skill_sets if ss.attrib.get("id") == active_skill_set]
            s_containers = matched_sets or skill_sets
        else:
            s_containers = [skills_el]

        for s_container in s_containers:
            for raw_sk_idx, sk in enumerate(s_container.findall("Skill"), 1):
                sk_enabled = sk.attrib.get("enabled", "true").lower() != "false"
                source_attr = sk.attrib.get("source", "")
                gems = []
                for g in sk.findall("Gem"):
                    g_enabled = g.attrib.get("enabled", "true").lower() != "false"
                    gname = (
                        g.attrib.get("nameSpec")
                        or g.attrib.get("skillId")
                        or g.attrib.get("gemId")
                        or ""
                    ).strip()
                    if not gname:
                        continue
                    # 清洗部分内部 ID 前缀（如 Metadata/Items/Gems/SkillGem...）
                    if "/" in gname:
                        gname = gname.rsplit("/", 1)[-1]
                    gems.append({
                        "name": _translate_skill(db, gname),
                        "raw_name": gname,
                        "level": g.attrib.get("level", ""),
                        "quality": g.attrib.get("quality", "0"),
                        "enabled": g_enabled,
                    })
                if gems or source_attr or sk.attrib.get("label"):
                    skill_groups.append({
                        "pob_group_idx": raw_sk_idx,
                        "weapon_sets": [n for n,on in ws.bindings(sk).items() if on] if ws.bindings(sk) else None,
                        "weapon_flags": {str(n):on for n,on in ws.bindings(sk).items()},
                        "slot": sk.attrib.get("slot", ""),
                        "label": sk.attrib.get("label", ""),
                        "source": source_attr,
                        "enabled": sk_enabled,
                        "gems": gems,
                    })

    # 4. 天赋树节点映射（直接关联 P2F 中文离线天赋图！）
    asc_nodes: list[dict[str, Any]] = []
    keystones: list[dict[str, Any]] = []
    notables: list[dict[str, Any]] = []
    node_ids: list[str] = []
    total_nodes = 0
    unmatched_node_count = 0

    tree_el = root.find("Tree")
    if tree_el is not None:
        active_spec_idx = int(tree_el.attrib.get("activeSpec", "1") or "1")
        specs = tree_el.findall("Spec")
        spec_el = specs[active_spec_idx - 1] if 1 <= active_spec_idx <= len(specs) else (specs[0] if specs else None)
        if spec_el is not None:
            nodes_str = spec_el.attrib.get("nodes", "")
            if nodes_str:
                node_ids.extend([n.strip() for n in nodes_str.split(",") if n.strip()])
            # 兼容 PoB2 部分导出器的子元素 <node nodeId="..."/> / <passive nodeId="..."/>
            if not node_ids:
                for child in spec_el.iter():
                    nid_attr = child.attrib.get("nodeId") or child.attrib.get("id")
                    if nid_attr and child.tag.lower() in ("node", "passive") and nid_attr.isdigit():
                        node_ids.append(nid_attr)
            total_nodes = len(node_ids)
            # 补充读取天赋树插槽里的珠宝 (<Tree><Spec><Sockets><Socket nodeId="..." itemId="..."/>)
            used_item_ids = {
                sl.attrib.get("itemId", "")
                for sl in (slot_container.findall("Slot") if items_el is not None else [])
                if sl.attrib.get("itemId")
            }
            sockets_el = spec_el.find("Sockets")
            if sockets_el is not None:
                for sock in sockets_el.findall("Socket"):
                    s_iid = sock.attrib.get("itemId", "")
                    s_nid = sock.attrib.get("nodeId", "")
                    if s_iid and s_iid != "0" and s_iid in items_by_id and s_iid not in used_item_ids:
                        equipped[f"Jewel (天赋孔{s_nid})"] = items_by_id[s_iid]
                        used_item_ids.add(s_iid)
            passive_map = getattr(db, "passive_nodes", {}) or {}
            cls_sw_map = get_class_switchable_overrides(overview.get("class") or overview.get("ascendancy") or "")
            for nid in node_ids:
                pnode = passive_map.get(nid)
                if not pnode:
                    unmatched_node_count += 1
                    continue
                sw_hit = cls_sw_map.get(nid)
                disp_nm = sw_hit["name"] if sw_hit else pnode.get("name", "")
                disp_st = list(sw_hit["stats"])[:4] if (sw_hit and sw_hit.get("stats")) else (pnode.get("stats") or [])[:4]
                entry = {"id": nid, "name": disp_nm, "stats": disp_st}
                ntype = pnode.get("node_type", "")
                if pnode.get("ascendancy") or "升华" in ntype:
                    asc_nodes.append(entry)
                elif pnode.get("is_keystone") or ntype == "基石天赋":
                    keystones.append(entry)
                elif pnode.get("is_notable") or ntype == "核心天赋":
                    notables.append(entry)

    # 符文羁绊（Bonded）仅在萨满「圣贤智慧」等显式效果下生效；普通构筑导入时剔除未激活的羁绊词缀，
    # 避免把游戏里不显示的 +20 生命/魔力当成真实面板属性。
    bonded_mods_active = _has_wisdom_of_the_maji(node_ids)
    ignored_bonded_mods: list[str] = []
    if not bonded_mods_active:
        for _it in items_by_id.values():
            _kept: list[str] = []
            for _m in _it.get("mods") or []:
                if _is_bonded_mod_text(_m):
                    ignored_bonded_mods.append(str(_m))
                else:
                    _kept.append(_m)
            _it["mods"] = _kept

    # 提取核心暗金清单便于 AI 快速聚焦
    uniques_used = [
        {"slot": sl, "name": it["name"], "mods": it["mods"][:6]}
        for sl, it in equipped.items()
        if it.get("rarity", "").upper() == "UNIQUE"
    ]

    # 检测 poe.ninja / PoB2 导出残缺（例如新赛季 1.0 武器/技能尚未被 PoB2 收录而被导出器丢弃）
    export_warnings: list[str] = []
    if "Weapon 1" in empty_weapon_slots:
        export_warnings.append(
            "原始 PoB XML 中【主手武器 Weapon 1 为空 (itemId=0)】，很可能是 1.0 新暗金/新武器底材尚未被 poe.ninja 的 PoB2 导出器收录而丢失！"
        )
    dps_vals = [float(stats.get(k) or 0) for k in ("CombinedDPS", "TotalDPS", "FullDPS") if str(stats.get(k) or "").replace(".", "", 1).isdigit()]
    if len(skill_groups) <= 5 and (not dps_vals or max(dps_vals) == 0):
        export_warnings.append(
            f"原始 PoB XML 中仅有 {len(skill_groups)} 组技能且面板 DPS=0，大概率主输出技能（如 1.0 新职业/新武器技能）在 poe.ninja 导出 PoB 码时被丢弃！切勿将战旗/光环/战吼/反伤误判为 BD 核心输出技能！"
        )

    from p2f_expert_pob import remember
    return {
        "ok": True,
        "pob_snapshot": remember(xml_text),
        "target_reference": target_reference(root),
        "spirit_audit": spirit_export(root, stats),
        "source_type": "pob_code",
        "overview": overview,
        "stats": stats,
        "bonded_mods_active": bonded_mods_active,
        "ignored_bonded_mods": ignored_bonded_mods,
        "export_warnings": export_warnings,
        "uniques_used": uniques_used,
        "equipped_items": equipped,
        "skill_groups": skill_groups,
        "passive_tree": {
            "total_allocated_nodes": total_nodes,
            "weapon_set_nodes": ws.nodes(ws.spec(root)),
            "node_ids": node_ids,
            "ascendancy_nodes": asc_nodes,
            "keystones": keystones,
            "notables": notables,
            "unmatched_nodes": unmatched_node_count,
        },
    }


def _parse_poe_ninja_url(url: str, db: Any) -> dict[str, Any]:
    parsed = urllib.parse.urlparse(url)
    path_parts = [urllib.parse.unquote(p) for p in parsed.path.strip("/").split("/") if p]

    league = ""
    account = ""
    character = ""
    if "builds" in path_parts:
        b_idx = path_parts.index("builds")
        if b_idx + 1 < len(path_parts):
            league = path_parts[b_idx + 1]
    if "character" in path_parts:
        c_idx = path_parts.index("character")
        if c_idx + 1 < len(path_parts):
            account = path_parts[c_idx + 1]
        if c_idx + 2 < len(path_parts):
            character = path_parts[c_idx + 2]

    # 解析 URL fragment 里的筛选条件 (#i=10&search=class%3DMaster%2Bat%2BArms%26items%3DOro%2527s%2BSacrifice...)
    frag_qs = urllib.parse.parse_qs(parsed.fragment)
    search_raw = frag_qs.get("search", [""])[0]
    search_params = urllib.parse.parse_qs(urllib.parse.unquote(search_raw)) if search_raw else {}

    asc_classes = search_params.get("class", [])
    items_en = []
    for raw_i in search_params.get("items", []):
        items_en.extend([x.strip() for x in raw_i.split(",") if x.strip()])
    skills_en = []
    for raw_s in search_params.get("skills", []):
        skills_en.extend([x.strip() for x in raw_s.split(",") if x.strip()])

    matched_uniques = []
    idx_u = _get_db_en_indexes(db)["uniques"]
    for item_name in items_en:
        hit = idx_u.get(_norm_en(item_name))
        if hit:
            matched_uniques.append({
                "english_name": item_name,
                "cn_name": hit.get("name", ""),
                "base_type": hit.get("base_type", ""),
                "explicit_mods": (hit.get("explicit_mods") or [])[:10],
                "granted_skills": hit.get("granted_skills") or [],
            })
        else:
            matched_uniques.append({"english_name": item_name, "cn_name": "(未精确匹配，可用 search_uniques 模糊查询)"})

    matched_skills = []
    idx_s = _get_db_en_indexes(db)["skills"]
    for sk_name in skills_en:
        hit = idx_s.get(_norm_en(sk_name))
        if hit:
            matched_skills.append({
                "english_name": sk_name,
                "cn_name": hit.get("name", ""),
                "category": hit.get("category", ""),
                "tags": hit.get("tags", []),
                "description": hit.get("description", ""),
            })
        else:
            matched_skills.append({"english_name": sk_name, "cn_name": "(未精确匹配，可用 search_skills 模糊查询)"})

    return {
        "ok": True,
        "source_type": "poe_ninja_url_partial",
        "league": league,
        "account": account,
        "character": character,
        "ascendancy_filter": asc_classes,
        "matched_uniques_from_url": matched_uniques,
        "matched_skills_from_url": matched_skills,
        "notice": (
            "poe.ninja 官方关闭了角色详情爬虫接口(返回403)，当前已从链接参数中提取并匹配了上述核心职业/暗金/技能的中文图鉴数据。"
            "如需拆解该角色的完整 10 件装备词缀、全部宝石连线与天赋树，请提醒用户：在浏览器打开该 poe.ninja 页面，"
            "点击右上角【Copy PoB code】按钮，把复制出来的代码直接粘贴发过来，本工具即可 100% 完整解析！"
        ),
    }


def format_build_as_markdown(parsed: dict[str, Any]) -> str:
    """将完整解码后的 PoB 角色数据压缩为高信息密度的中文 Markdown 档案（约 2000~3500 字，绝不截断且极省 Token）。"""
    ov = parsed.get("overview") or {}
    st = parsed.get("stats") or {}
    lines: list[str] = []
    lines.append("### 【已由 P2F 后端完整解码的 PoB2 角色构筑档案（100% 未截断）】")
    if parsed.get("pob_snapshot"):
        lines.append(f"<!--P2F-PoB:{parsed['pob_snapshot']}-->")
    lines.append(
        "> **数据权威说明**：下方穿戴装备的完整词缀直接解码自官方/poe.ninja 角色导出的 PoB2 数据（为 1.0 游戏内真实数值）。"
        "若个别 1.0 新暗金（如 `Molten Tenet`）尚未录入本地图鉴，请直接依据本档案给出的真实词缀分析，不要将其判为“不可核对/不可参考”；"
        "技能机制请严格依据下方附带的官方机制原文与查库结果，严禁凭字面脑补。"
    )
    lines.append(
        f"- **职业/升华**：{ov.get('class', '?')} / {ov.get('ascendancy', '?')}（等级 {ov.get('level', '?')}）"
    )
    if st:
        totals = resistance.totals(st)
        if any(t is not None for t in totals):
            lines.append("- 目标 PoB 抗性（生效 / 未封顶总值） " + "、".join(
                f"{label} {st.get(e+'Resist','?')}% / {float(t):g}%"
                for label,e,t in zip("火冰电混",resistance.ELEMENTS,totals) if t is not None))
        stat_str = " | ".join(f"{k}:{v}" for k, v in st.items() if str(v).strip() not in ("", "0", "0.0"))
        if stat_str:
            lines.append(f"- **核心面板**：{stat_str}")

    if ref := parsed.get("target_reference"):
        lines.append("- 目标原始导出面板 " + json.dumps(ref, ensure_ascii=False) + "。" + TARGET_RULE)

    if note := spirit_note(parsed.get("spirit_audit")):
        lines.append("- **精魂核查** " + note)

    warns = parsed.get("export_warnings") or []
    if warns:
        lines.append("\n> ⚠️ **【PoB 原始导出数据残缺警告（必读）】**")
        for w in warns:
            lines.append(f"> - {w}")
        lines.append("> - **分析要求**：请优先依据用户在同一消息中补充的主武器/主技能文字（若有）进行核心机制拆解；若用户未补充，请明确指出缺失的主武器与主输出技能，绝不要强行把战旗/捷光环/战吼脑补成核心输出技能！")

    # 装备
    equipped = parsed.get("equipped_items") or {}
    if equipped:
        lines.append("\n#### 1. 穿戴装备与完整词缀（含面板与符文）")
        lines.append(f"当前武器组{ov.get('weapon_set','?')}。各组武器和专属天赋分开生效，禁止跨组叠加。")
        for slot, it in equipped.items():
            slot = ws.canonical(slot)
            rar = it.get("rarity", "")
            nm = it.get("name", "")
            props = it.get("props") or []
            mods = it.get("mods") or []
            prop_str = (" [" + ", ".join(props) + "]") if props else ""
            mod_summary = " ; ".join(mods)
            tag = "[暗金]" if rar.upper() == "UNIQUE" else f"[{rar}]"
            lines.append(f"- **{slot}** {tag} **{nm}**{prop_str}" + (f"：{mod_summary}" if mod_summary else ""))
        ignored_bonded = parsed.get("ignored_bonded_mods") or []
        if ignored_bonded:
            lines.append(
                "- **已忽略未生效符文羁绊**（需萨满升华「圣贤智慧」Wisdom of the Maji）："
                + " ; ".join(ignored_bonded)
            )

    # 技能连线
    sgs = parsed.get("skill_groups") or []
    if sgs:
        main_sg = str(ov.get("main_socket_group") or "").strip()
        has_skill_warn = any("技能" in w for w in (parsed.get("export_warnings") or []))
        lines.append("\n#### 2. 全部技能组与辅助宝石连线")
        for idx, sg in enumerate(sgs, 1):
            g_no = sg.get("pob_group_idx") or idx
            slot = sg.get("slot") or sg.get("label") or sg.get("source") or f"技能组{g_no}"
            is_fe = sg.get("source") == "frontend"
            role_tag = str(sg.get("role_tag") or "").strip()
            if role_tag:
                main_tag = role_tag
            else:
                main_tag = (
                    ("（PoB默认选中，但DPS=0，非主输出）" if (has_skill_warn and not is_fe) else "【主技能】")
                    if (main_sg and str(g_no) == main_sg)
                    else ""
                )
            status_tag = "" if sg.get("enabled", True) else "[未激活/切换态]"
            bound = ws.binding_ids(sg["weapon_sets"]) if sg.get("weapon_sets") is not None else None
            if sg.get("pob_group_idx"):
                status_tag += f"[组号{g_no}]"
            if (sg.get("source") or "").startswith("Item:"):
                status_tag += "[装备授予 " + sg["source"].split(":",2)[-1] + "]"
            status_tag += "[武器组" + ("/".join(map(str,bound)) if bound else ("未确认" if bound is None else "未勾选")) + "]"
            gem_parts = []
            for g in sg.get("gems") or []:
                lv = g.get("level")
                q = g.get("quality")
                off = "(关)" if not g.get("enabled", True) else ""
                suffix = f"(Lv{lv}" + (f"/Q{q}" if q and str(q) != "0" else "") + ")" if lv else ""
                gem_parts.append(f"{g.get('name', '')}{suffix}{off}")
            if gem_parts:
                lines.append(f"- **{slot}**{main_tag}{status_tag}：" + " + ".join(gem_parts))
            else:
                lines.append(f"- **{slot}**{main_tag}{status_tag}（来源自带技能）")

    # 天赋树（升华与基石附带中文词条，彻底防止 AI 幻觉冲突！）
    pt = parsed.get("passive_tree") or {}
    if pt:
        lines.append(f"\n#### 3. 天赋树与升华节点（共点选 {pt.get('total_allocated_nodes', 0)} 个节点，未匹配 {pt.get('unmatched_nodes', 0)} 个）")
        if pt.get("weapon_set_nodes"):
            graph = _load_local_passive_graph().get("nodes", {})
            for group_key, ids in pt["weapon_set_nodes"].items():
                labels = [f"{graph.get(nid,{}).get('n') or '未匹配'}({nid})" for nid in ids]
                lines.append(f"- 武器组{group_key[-1]}专属天赋 " + ("、".join(labels) or "无"))
        asc = pt.get("ascendancy_nodes") or []
        if asc:
            lines.append("- **升华节点**：")
            for n in asc:
                st_str = "；".join(n.get("stats") or [])
                lines.append(f"  - {n['name']}" + (f"：{st_str}" if st_str else ""))
        ks = pt.get("keystones") or []
        if ks:
            lines.append("- **基石天赋(Keystone)**：")
            for n in ks:
                st_str = "；".join(n.get("stats") or [])
                lines.append(f"  - {n['name']}" + (f"：{st_str}" if st_str else ""))
        nots = pt.get("notables") or []
        if nots:
            lines.append("- **核心大点(Notable)**：" + "、".join(n["name"] for n in nots))

    from p2f_build_profiles import from_build, hint
    reference = hint(from_build(parsed))
    if reference:
        lines.extend(["", reference])
    return "\n".join(lines)


def preprocess_user_messages(
    db: Any,
    user_messages: list[dict[str, Any]],
    on_progress: Any = None,
) -> list[dict[str, Any]]:
    """
    在消息发给 LLM 之前由 Python 后端原地完整解码 PoB 分享码 / pobb.in / poe.ninja pob 短链：
    1) 避免 LLM 在 tool_call 参数里复述数万字 Base64 码导致截断报错
    2) 把数万字乱码直接转成 ~2,500 字中文结构化构筑档案，立省 80%+ 输入 Token
    3) 将解码状态实时写入服务端日志和前端进度条，绝不静默吞错
    """
    global _LAST_PARSED_BUILD
    if not isinstance(user_messages, list):
        return user_messages

    out_msgs: list[dict[str, Any]] = []
    for m in user_messages:
        if not isinstance(m, dict) or m.get("role") != "user" or not isinstance(m.get("content"), str):
            out_msgs.append(m)
            continue

        content = m["content"]
        if "<!--P2F-Self:" in content:
            out_msgs.append(m)
            continue
        if "<!--P2F-WeGame:" in content:
            # Restore the local reference for follow-ups without fetching the link again.
            if "【WeGame 国服目标 BD" not in content and character_data.WEGAME.search(content):
                import p2f_wegame_importer as wg
                frame = character_data.wegame_reference([m])
                if frame and frame.get("ok"):
                    m = dict(m, content=content + "\n" + wg.format_wegame_character_markdown(frame, target=True))
            out_msgs.append(m)
            continue
        new_content = content

        # 情况 A: 用户消息包含原始 PoB 分享码（严格连续 Base64，不吞空白）
        pob_match = POB_CODE_RE.search(content)
        if pob_match:
            raw_code = pob_match.group(1)
            try:
                xml_text = _decode_pob_code(raw_code)
                if "<PathOfBuilding" in xml_text:
                    parsed = _parse_pob_xml(xml_text, db)
                    _LAST_PARSED_BUILD = parsed
                    md_profile = format_build_as_markdown(parsed)
                    # 保存最近一次解码的原始 XML 与中文档案到目录，方便随时核对是否有字段漏解
                    try:
                        from pathlib import Path
                        _dbg_dir = Path(__file__).resolve().parent
                        (_dbg_dir / "last_pob_debug.xml").write_text(xml_text, encoding="utf-8")
                        (_dbg_dir / "last_pob_profile.md").write_text(md_profile, encoding="utf-8")
                    except Exception:
                        pass
                    new_content = (
                        content[: pob_match.start()].rstrip()
                        + "\n\n"
                        + md_profile
                        + "\n\n"
                        + content[pob_match.end() :].lstrip()
                    ).strip()
                    ov = parsed.get("overview") or {}
                    status_msg = (
                        f"[PoB导入] 已完整解码: {ov.get('class','?')}/{ov.get('ascendancy','?')} Lv{ov.get('level','?')} | "
                        f"{len(parsed.get('equipped_items') or {})}件装备 | "
                        f"{len(parsed.get('skill_groups') or [])}组技能 | "
                        f"{(parsed.get('passive_tree') or {}).get('total_allocated_nodes',0)}天赋点"
                    )
                    try:
                        print(status_msg, flush=True)
                    except Exception:
                        pass
                    if callable(on_progress):
                        on_progress(status_msg)
            except Exception as e:
                err_msg = f"[PoB导入] 检测到疑似 PoB 码(长{len(raw_code)})但解码失败: {e}"
                try:
                    print(err_msg, flush=True)
                except Exception:
                    pass
                if callable(on_progress):
                    on_progress(err_msg)
        # Chat links are reference builds. Binding is an explicit personal-character action.
        else:
            import p2f_wegame_importer as wg
            code, link = wg.extract_wegame_share_code(content)
            wegame_handled = bool(code and link) or "wegame.com.cn/helper/poe2/" in content.lower()
            if wegame_handled:
                question = content.replace(link, "").strip() if link and link in content else ""
                try:
                    if wg.WEGAME_SHARE_RE.search(question):
                        raise ValueError("请一次只发送一份目标 BD。")
                    item = wegame_target(db, {"url": link}, chat=True)
                    new_content = (question + "\n" + item["prompt"]).strip()
                    status = "[WeGame] 已解析参考 BD " + item["summary"]
                except Exception as exc:
                    status = "[WeGame] 目标解析失败，请检查分享链接并重新发送。"
                    new_content = status + " 禁止沿用旧构筑或发起采购。\n<!--P2F-WeGame:invalid-->"
                    if isinstance(exc, ValueError) and "一次只" in str(exc):
                        new_content += "请一次只发送一份目标 BD。"
                if callable(on_progress):
                    on_progress(status)

            url_m = None if wegame_handled else POB_URL_RE.search(content)
            if url_m:
                try:
                    pob_code = _fetch_remote_pob_raw(url_m.group(0))
                    xml_text = _decode_pob_code(pob_code)
                    if "<PathOfBuilding" in xml_text:
                        parsed = _parse_pob_xml(xml_text, db)
                        from p2f_ninja_samples import register
                        register(xml_text,url_m.group(0))
                        _LAST_PARSED_BUILD = parsed
                        md_profile = format_build_as_markdown(parsed)
                        try:
                            from pathlib import Path
                            _dbg_dir = Path(__file__).resolve().parent
                            (_dbg_dir / "last_pob_debug.xml").write_text(xml_text, encoding="utf-8")
                            (_dbg_dir / "last_pob_profile.md").write_text(md_profile, encoding="utf-8")
                        except Exception:
                            pass
                        new_content = content + "\n\n" + md_profile
                        ov = parsed.get("overview") or {}
                        status_msg = (
                            f"[PoB导入] 已从分享链接完整解码: {ov.get('class','?')}/{ov.get('ascendancy','?')} Lv{ov.get('level','?')} | "
                            f"{len(parsed.get('equipped_items') or {})}件装备 | "
                            f"{len(parsed.get('skill_groups') or [])}组技能"
                        )
                        try:
                            print(status_msg, flush=True)
                        except Exception:
                            pass
                        if callable(on_progress):
                            on_progress(status_msg)
                except Exception as e:
                    err_msg = f"[PoB导入] 远程拉取 PoB 链接失败: {e}"
                    try:
                        print(err_msg, flush=True)
                    except Exception:
                        pass
                    if callable(on_progress):
                        on_progress(err_msg)

        if new_content != content:
            copied = dict(m)
            copied["content"] = new_content
            out_msgs.append(copied)
        else:
            out_msgs.append(m)

    return out_msgs


def run_import_build_code(db: Any, source: str) -> dict[str, Any]:
    global _LAST_PARSED_BUILD
    src = (source or "").strip()
    if not src:
        return {"ok": False, "error": "请提供 PoB 分享码、pobb.in、WeGame 国服分享或 poe.ninja 链接。"}

    import p2f_wegame_importer as wg
    if wg.WEGAME_SHARE_RE.search(src):
        try:
            item = wegame_target(db, {"url": src}, chat=True)
            frame = character_data.read(item["wegame_target"])
            return {k: v for k, v in frame.items() if k != "raw"} | {"wegame_target": item["wegame_target"]}
        except Exception:
            return {"ok": False, "error": "WeGame 目标解析失败，请检查分享链接。"}
    if src.lower() == "latest" and character_data.WG_TARGET.get() is not None:
        return {k: v for k, v in character_data.WG_TARGET.get().items() if k != "raw"}
    if src.lower() == "latest" and _LAST_PARSED_BUILD is not None:
        return _LAST_PARSED_BUILD

    try:
        # 1. pobb.in 或 poe.ninja/.../pob/... 公开分享链接
        if POB_URL_RE.search(src):
            url_found = POB_URL_RE.search(src).group(0)
            pob_code = _fetch_remote_pob_raw(url_found)
            xml_text = _decode_pob_code(pob_code)
            res = _parse_pob_xml(xml_text, db)
            from p2f_ninja_samples import register
            register(xml_text,url_found)
            res["source_url"] = url_found
            _LAST_PARSED_BUILD = res
            return res

        # 2. poe.ninja 角色展示链接
        if "poe.ninja/" in src.lower():
            return _parse_poe_ninja_url(src, db)

        # 3. 原始 PoB 分享码 (eN... / eJ... / eA...)
        token_match = POB_CODE_RE.search(src)
        pob_str = token_match.group(1) if token_match else src
        xml_text = _decode_pob_code(pob_str)
        res = _parse_pob_xml(xml_text, db)
        _LAST_PARSED_BUILD = res
        return res
    except Exception as e:
        return {
            "ok": False,
            "error": f"构筑解析失败: {e}",
            "tip": "请确认粘贴的是完整的 PoB 分享码（poe.ninja 右上角点 Copy Path of Building code to clipboard）或有效的 pobb.in 链接。",
        }


def _scan_text_for_db_entities(db: Any, candidates: list[str], raw_text: str) -> tuple[list[str], list[str]]:
    """从浏览器前端提取的英文词条/图标名/正文里，自动匹配 P2F 1.0 本地中文暗金与技能图鉴。"""
    idxs = _get_db_en_indexes(db)
    uniq_idx = idxs["uniques"]
    skill_idx = idxs["skills"]

    matched_uniques: list[str] = []
    seen_u: set[str] = set()
    matched_skills: list[str] = []
    seen_s: set[str] = set()

    # 1. 先精确匹配前端提取出的独立候选名（装备名、宝石名、图片 alt/title）
    for raw in candidates:
        n = _norm_en(raw)
        if not n or len(n) < 3:
            continue
        u = uniq_idx.get(n)
        if u:
            cn = u.get("name") or ""
            en = u.get("english_name") or raw
            if cn and cn not in seen_u:
                seen_u.add(cn)
                matched_uniques.append(f"{cn} ({en})")
        s = skill_idx.get(n) or skill_idx.get(re.sub(r"\s+support$", "", n).strip())
        if s:
            cn = s.get("name") or ""
            en = s.get("english_name") or raw
            if cn and cn not in seen_s:
                seen_s.add(cn)
                matched_skills.append(f"{cn} ({en})")

    # 2. 对正文逐行补充精确匹配（捕捉纯文本行里的暗金/技能名）
    for ln in (raw_text or "").splitlines():
        s_ln = ln.strip()
        if not s_ln or len(s_ln) > 70:
            continue
        n = _norm_en(s_ln)
        if not n or len(n) < 4:
            continue
        if n in uniq_idx:
            u = uniq_idx[n]
            cn = u.get("name") or ""
            en = u.get("english_name") or s_ln
            if cn and cn not in seen_u:
                seen_u.add(cn)
                matched_uniques.append(f"{cn} ({en})")
        if n in skill_idx:
            s = skill_idx[n]
            cn = s.get("name") or ""
            en = s.get("english_name") or s_ln
            if cn and cn not in seen_s:
                seen_s.add(cn)
                matched_skills.append(f"{cn} ({en})")

    return matched_uniques, matched_skills


def _clean_frontend_page_text(raw_text: str, max_chars: int = 5500) -> str:
    """清洗浏览器前端提取的页面正文，去掉导航栏/广告/页脚噪音，保留核心角色数据。"""
    noise_exact = {
        "poe.ninja", "economy", "builds", "streamers", "sign in", "log in", "login",
        "dark mode", "light mode", "privacy policy", "terms of service", "contact",
        "patreon", "discord", "twitter", "reddit", "github", "support us", "go ad-free",
        "view profile", "build planner", "copy path of building code to clipboard",
        "import code for path of building", "path of exile 2", "path of exile",
    }
    cleaned: list[str] = []
    prev = ""
    for ln in (raw_text or "").splitlines():
        s = re.sub(r"\s+", " ", ln).strip()
        if not s:
            continue
        low = s.lower()
        if low in noise_exact:
            continue
        if low.startswith("© ") or low.startswith("this site is fan-made"):
            continue
        if s == prev:
            continue
        prev = s
        cleaned.append(s)
    text = "\n".join(cleaned)
    if len(text) > max_chars:
        text = text[:max_chars] + "\n...(前端其余辅助信息已精简)"
    return text


def _merge_frontend_skills(original, frontend):
    """Keep XML group indices and explicit bindings. Append only additional occurrences."""
    def main_name(group):
        gem = (group.get("gems") or [{}])[0]
        return str(gem.get("raw_name") or gem.get("name") or "").casefold()

    remaining = list(original)
    merged = list(original)
    for group in frontend:
        match = next((g for g in remaining if main_name(g) and main_name(g) == main_name(group)), None)
        if match:
            remaining.remove(match)
        else:
            merged.append(group)
    return merged


def _parse_poeninja_skills_text(skills_text: str, page_text: str, db: Any) -> list[dict[str, Any]]:
    """精准解析 poe.ninja 前端 Skills 区域文本（无重复、完整保留等级/品质/(trigger)与全部辅助宝石）。"""
    src = (skills_text or "").strip()
    if not src and page_text:
        # 从 page_text 中定位独立的 Skills 行之后的内容
        lines_all = [ln.strip() for ln in page_text.splitlines() if ln.strip()]
        for i, ln in enumerate(lines_all):
            if ln.lower() == "skills":
                src = "\n".join(lines_all[i + 1 :])
                break
    if not src:
        return []

    raw_lines = [ln.strip() for ln in src.splitlines() if ln.strip()]
    if raw_lines and raw_lines[0].lower() == "skills":
        raw_lines = raw_lines[1:]

    lv_re = re.compile(r"^(\d{1,2})(?:\s*/\s*(\d{1,2}))?$")
    groups: list[dict[str, Any]] = []
    i = 0
    n = len(raw_lines)
    while i < n:
        ln = raw_lines[i]
        # 如果下一行是等级/品质（如 "17 / 20" 或 "18"），则当前行是新技能组的主技能！
        if i + 1 < n and lv_re.match(raw_lines[i + 1]):
            m_lv = lv_re.match(raw_lines[i + 1])
            lv = m_lv.group(1) if m_lv else ""
            q = m_lv.group(2) or "0" if m_lv else "0"
            is_trigger = "(trigger)" in ln.lower()
            clean_main = re.sub(r"\s*\(trigger\)\s*", "", ln, flags=re.IGNORECASE).strip()
            gems = [{
                "name": _translate_skill(db, clean_main) + (" [触发]" if is_trigger else ""),
                "raw_name": clean_main,
                "level": lv,
                "quality": q,
                "enabled": True,
            }]
            i += 2
            # 收集后续辅助宝石，直到遇到下一个技能组（其后紧跟等级行）
            while i < n:
                if i + 1 < n and lv_re.match(raw_lines[i + 1]):
                    break
                sup = raw_lines[i]
                if not lv_re.match(sup) and len(sup) <= 60:
                    gems.append({
                        "name": _translate_skill(db, sup),
                        "raw_name": sup,
                        "level": "",
                        "quality": "0",
                        "enabled": True,
                    })
                i += 1
            groups.append({
                "slot": f"技能组{len(groups) + 1}",
                "label": "",
                "source": "frontend",
                "enabled": True,
                "gems": gems,
            })
        else:
            i += 1
    return groups


def _extract_frontend_asc_notes(page_text: str) -> list[str]:
    """提取 poe.ninja 前端 ASCENDANCY & KEYSTONES 区块的完整说明（补全如 Redblade 等 1.0 新升华）。"""
    if not page_text:
        return []
    lines = [ln.strip() for ln in page_text.splitlines() if ln.strip()]
    start = -1
    for i, ln in enumerate(lines):
        if "ascendancy & keystones" in ln.lower() or ln.lower() == "ascendancy":
            start = i + 1
            break
    if start < 0:
        return []
    out: list[str] = []
    buf: list[str] = []
    for ln in lines[start:]:
        if ln.lower() in ("skills", "equipment", "stats", "passive tree"):
            break
        if ln.lower() in ("ascendancy", "keystone"):
            if buf:
                out.append(f"{buf[0]}：{'；'.join(buf[1:])}" if len(buf) > 1 else buf[0])
                buf = []
        else:
            buf.append(ln)
    if buf:
        out.append(f"{buf[0]}：{'；'.join(buf[1:])}" if len(buf) > 1 else buf[0])
    return out


def _match_unique_by_hints(db: Any, payload: dict[str, Any]) -> list[dict[str, Any]]:
    """从 Trade 链接、物品名、图片文件名（如 OrosSacrifice.png）及 URL 参数精准匹配 1.0 中文暗金。"""
    uniques = getattr(db, "uniques", []) or []
    by_norm: dict[str, dict[str, Any]] = {}
    by_compact: dict[str, dict[str, Any]] = {}
    for u in uniques:
        en = u.get("english_name") or ""
        if en:
            by_norm[_norm_en(en)] = u
            comp = re.sub(r"[^a-z0-9]", "", en.lower())
            if len(comp) >= 5:
                by_compact[comp] = u
        slug = u.get("slug") or ""
        if slug:
            comp_s = re.sub(r"[^a-z0-9]", "", slug.lower())
            if len(comp_s) >= 5 and comp_s not in by_compact:
                by_compact[comp_s] = u

    found: list[dict[str, Any]] = []
    seen_slug: set[str] = set()

    def try_add(u: dict[str, Any] | None) -> None:
        if not u:
            return
        k = u.get("slug") or u.get("name") or ""
        if k and k not in seen_slug:
            seen_slug.add(k)
            found.append(u)

    # 1. Trade links & explicit items
    for ti in payload.get("trade_items") or []:
        if isinstance(ti, dict):
            nm = str(ti.get("name") or "").strip()
            if nm:
                try_add(by_norm.get(_norm_en(nm)))
    for it in payload.get("items") or []:
        if isinstance(it, str) and it.strip():
            try_add(by_norm.get(_norm_en(it)))

    # 2. Image filename hints & GGG CDN /gen/image/<base64>/ art path decoding!
    all_art_stems: list[str] = []
    for fn in payload.get("img_src_hints") or []:
        all_art_stems.append(str(fn))
    for img_url in payload.get("equip_img_urls") or []:
        s_url = str(img_url)
        # 2a. 解码 web.poecdn.com/gen/image/<base64>/... 里的 JSON {"f": "2DItems/.../OrosSacrifice"}
        m_gen = re.search(r"/gen/image/([A-Za-z0-9\-_=]+)/", s_url)
        if m_gen:
            try:
                b64 = m_gen.group(1).replace("-", "+").replace("_", "/")
                b64 += "=" * ((-len(b64)) % 4)
                decoded = base64.b64decode(b64).decode("utf-8", errors="ignore")
                m_f = re.search(r'"f"\s*:\s*"([^"]+)"', decoded)
                if m_f:
                    art_path = m_f.group(1)
                    all_art_stems.append(art_path.rsplit("/", 1)[-1])
            except Exception:
                pass
        # 2b. 直接路径末段文件名
        tail = s_url.split("?")[0].rsplit("/", 1)[-1]
        if tail:
            all_art_stems.append(tail)

    for fn in all_art_stems:
        stem = re.sub(r"\.[a-z0-9]+$", "", str(fn), flags=re.IGNORECASE)
        # 去掉常见 GGG 图标后缀（如 Unique / TwoHand / 2D 等前后缀尝试）
        comp = re.sub(r"[^a-z0-9]", "", stem.lower())
        if len(comp) >= 5:
            if comp in by_compact:
                try_add(by_compact[comp])
            else:
                # 兼容 GGG 美术路径带 Unique 后缀或无 's 的轻微变体（如 OrosSacrificeUnique）
                for ck, u_obj in by_compact.items():
                    if len(ck) >= 7 and (ck in comp or comp in ck):
                        try_add(u_obj)
                        break

    # 3. URL search=items=... 兜底
    url = str(payload.get("url") or "")
    if "poe.ninja/" in url.lower():
        try:
            parsed_u = urllib.parse.urlparse(url)
            frag_qs = urllib.parse.parse_qs(parsed_u.fragment)
            search_raw = frag_qs.get("search", [""])[0]
            if search_raw:
                sp = urllib.parse.parse_qs(urllib.parse.unquote(search_raw))
                for raw_i in sp.get("items", []):
                    for one in raw_i.split(","):
                        if one.strip():
                            try_add(by_norm.get(_norm_en(one.strip())))
        except Exception:
            pass

    return found


TARGET_TREE_FILE = Path(__file__).resolve().parent / "last_tree_sync.json"


def import_with_settings(db, payload, *, direct=False):
    """One validation and persistence path for the extension and local BD panel."""
    slots = payload.get("buy_slots") if payload.get("budget") else None
    search_depth = payload.get("search_depth") if payload.get("budget") else None
    goal = payload.get("optimization_goal") if payload.get("budget") else None
    preferences = payload.get("preferences") if payload.get("budget") else None
    if slots is not None or goal is not None or preferences is not None or search_depth is not None:
        import p2f_purchase_panel as panel
        if preferences is not None:
            preferences = panel.prefs.validate(preferences, panel.SCOPE_SLOTS)
        if slots is not None:
            slots = panel.validate_scope(slots)
        if goal is not None:
            panel.goals.validate_goal(goal)
        if search_depth is not None:
            panel.depth.validate(search_depth)
    if direct and "url" in payload and not str(payload["url"] or "").strip():
        res = self_plan(db, payload)
    else:
        res = wegame_target(db, payload) if direct else build_prompt_from_ext_payload(db, payload)
    if payload.get("budget"):
        res["purchase_pending"] = True
    if slots is not None or goal is not None or preferences is not None or search_depth is not None:
        with panel.LOCK:
            settings = panel.read("scope")
            if preferences is not None:
                settings["preferences"] = preferences
            if search_depth is not None:
                settings["search_depth"] = search_depth
            panel.save({**settings, "slots": slots if slots is not None else panel.scope(),
                        "goal": goal or panel.preference()}, "scope")
    return res


def self_plan(db, payload):
    """Bind the optimizer and all experts to the same current-character snapshot."""
    import p2f_wegame_importer as wg
    import p2f_snapshot_integrity as integrity

    if str(payload.get("pob_code") or "").strip():
        raise ValueError("自身优化使用已绑定的角色，请清空目标 PoB 码。")
    mine = wg.fresh_for_plan(db)
    key = mine.get("character_snapshot")
    if not mine.get("ok") or not key:
        raise ValueError("请先在设置中心绑定并同步我的国服角色，或填写参考 BD。")
    frame = character_data.read(key)
    if not frame:
        raise ValueError("当前角色快照缺失，请在设置中心重新同步。")
    integrity.require(integrity.status(frame))
    budget = str(payload.get("budget") or "").strip()
    question = str(payload.get("question") or "").strip()
    prompt = (
        "请多专家仅按我的国服当前角色优化自身 BD，不沿用历史目标或其他玩家构筑。"
        "按当前等级保留核心机制，结合现穿、技能连线和天赋做 PoB 实算，给出完整 BD 方案并在方案页展示。"
        "标注数据缺失、未确认的技能开关及推断。"
    )
    if budget:
        prompt += (f" 按总预算【{budget}】执行权重分析和国服实时比价，允许保留现穿或空位，"
                   "遵守采购范围、方向、搜索档位及词条偏好，仅在交互面板展示采购清单。")
    else:
        prompt += " 仅分析当前角色，不查价、不开单。"
    if question:
        prompt += "\n" + question
    mode = "" if budget else "<!--P2F-AnalysisOnly-->"
    prompt += f"\n<!--P2F-Self:{key}-->{mode}\n" + wg.format_wegame_character_markdown(frame)
    return dict(prompt=prompt, summary="我的角色 · 自身优化", self_plan=True,
                purchase_pending=bool(budget), new_chat=bool(payload.get("new_chat", True)),
                auto_send=bool(payload.get("auto_send", True)))


def panel_character(db, payload):
    """Only the explicit settings action can bind a WeGame character."""
    import p2f_wegame_importer as wg
    action = payload.get("action")
    if action not in ("status", "save", "refresh"):
        raise ValueError("未知的角色操作")
    saved = wg.load_saved_my_character(db=db, refresh=False)
    if action != "status":
        ov = saved.get("overview") or {}
        link = (ov.get("share_url") or ov.get("share_code")) if action=="refresh" else payload.get("url")
        link = str(link or "").strip()
        if len(link)>2048 or not wg.extract_wegame_share_code(link)[0]:
            raise ValueError("请填写有效的 WeGame 国服角色分享链接或分享码。")
        data = wg.fetch_and_parse_wegame_character(link, db=db, save_as_mine=True)
        saved = wg.load_saved_my_character(db=db, refresh=False)
        if not saved.get("ok") or not data.get("character_snapshot") or saved.get("character_snapshot") != data["character_snapshot"]:
            raise ValueError("角色档案保存失败，请检查目录写入权限。")
    ov = saved.get("overview") or {}
    return {"ok":True, "bound":bool(saved.get("ok")),
            "character":{k:ov.get(k) for k in ("name","level","class","league","fetched_at")},
            "can_refresh":bool(ov.get("share_url") or ov.get("share_code"))}


def wegame_target(db, payload, *, chat=False):
    """Import a reference build without changing the user's bound character."""
    import p2f_wegame_importer as wg

    link = str(payload.get("url") or "").strip()
    if len(link) > 2048 or not wg.extract_wegame_share_code(link)[0]:
        raise ValueError("请填写有效的 WeGame 国服分享链接或分享码。")
    supplement = None
    if not chat and payload.get("pob_code"):
        try:
            xml = _decode_pob_code(str(payload["pob_code"]))
            if "<PathOfBuilding" not in xml:
                raise ValueError()
            supplement = _parse_pob_xml(xml, db)
        except Exception as exc:
            raise ValueError("附加 PoB 码无效，请检查或清空后重试。") from exc
    data = wg.fetch_and_parse_wegame_character(link, db=db, save_as_mine=False)
    ov = data["overview"]
    key = character_data.save(data, data["raw"])
    label = f"国服目标 {ov.get('name','?')} Lv.{ov.get('level','?')}"
    question = str(payload.get("question") or "").strip()
    budget = str(payload.get("budget") or "").strip()
    if budget and "【" + budget + "】" not in question:
        question += f" 按总预算【{budget}】执行权重拆解和国服比价，仅在交互面板展示采购结果。"
    prompt = (
        "请多专家分析这套 WeGame 目标 BD 的核心机制、装备、技能连线与天赋，"
        "给出可执行的完整 BD 方案、成型顺序和替代选择，在 BD 方案页展示。"
        "这是参考角色，不能将目标装备当作我的现穿。PoB 重建结果需标注缺失和推断。"
        + ("\n" + question if question else "")
        + f"\n<!--P2F-WeGame:{key}-->\n" + wg.format_wegame_character_markdown(data, target=True)
    )
    if chat:
        prompt = (f"<!--P2F-WeGame:{key}-->\n以下是参考 BD，不能当作我的现穿。\n"
                  + wg.format_wegame_character_markdown(data, target=True))
    if supplement:
        prompt += "\n补充 PoB 资料，冲突时以 WeGame 目标角色为准。\n" + format_build_as_markdown(supplement)
    if payload.get("compare_my_char"):
        mine = wg.fresh_for_plan(db)
        prompt += "\n请对比以下我的角色，按当前等级给出转型和换装方案。\n" + wg.format_wegame_character_markdown(mine)
    elif budget and not chat:
        mine = wg.fresh_for_plan(db, optional=True)
        if mine:
            prompt += f"\n<!--P2F-Character:{mine['character_snapshot']}-->"
    ids = (data.get("passive_tree") or {}).get("node_ids") or []
    tree = {"kind": "target", "node_ids": ids, "label": label, "wegame_target": key,
            **{k: data["passive_tree"].get(k) for k in ("attr_choices", "asc_choices", "weapon_set_nodes")},
            "class_name": ov.get("class", ""), "ascendancy": ov.get("class", "")} if ids else None
    if tree:
        TARGET_TREE_FILE.write_text(
            json.dumps(tree, ensure_ascii=False), encoding="utf-8")
    return {
        "prompt": prompt, "summary": label, "wegame_target": key, "has_pob": bool(supplement),
        "matched_uniques": sum(str(it.get("rarity", "")).lower() == "unique" for it in data.get("equipped_items") or []),
        "matched_skills": len(data.get("skill_groups") or []), "tree_sync": tree,
        "auto_send": bool(payload.get("auto_send", True)), "new_chat": bool(payload.get("new_chat", True)),
        "purchase_pending": bool(budget),
    }


def build_prompt_from_ext_payload(db: Any, payload: dict[str, Any]) -> dict[str, Any]:
    """将浏览器扩展传来的前端页面数据与 PoB 码深度融合为一份无重复、高密度的中文构筑档案。"""
    global _LAST_PARSED_BUILD
    url = str(payload.get("url") or "").strip()
    title = str(payload.get("title") or "").strip()
    pob_raw = str(payload.get("pob_code") or "").strip()
    page_text = str(payload.get("page_text") or "").strip()
    skills_text = str(payload.get("skills_text") or "").strip()
    user_q = str(payload.get("question") or "").strip() or (
        "请深度拆解这套 BD 的核心机制、主输出技能与辅助连线逻辑、关键暗金/装备协同、升华与天赋路线，并给出成型优先级与避坑建议。"
    )
    compare_my_char = bool(payload.get("compare_my_char", False))

    # Only explicit binding may replace the saved character.
    import p2f_wegame_importer as _wgi
    wg_code, wg_url = _wgi.extract_wegame_share_code(url)
    if payload.get("wegame_mode") == "target" or (
        (wg_code or "wegame.com.cn/helper/poe2/" in url.lower()) and payload.get("wegame_mode") != "mine"
    ):
        return wegame_target(db, payload)
    if wg_code and wg_url:
        wg_res = _wgi.fetch_and_parse_wegame_character(wg_url, db=db, save_as_mine=True)
        wg_md = wg_res.get("markdown") or _wgi.format_wegame_character_markdown(wg_res)
        q_wg = str(payload.get("question") or "").strip() or (
            "这是我当前的国服角色（已同步为最新状态），请帮我全面体检当前抗性、生存、技能连线、装备与天赋短板，并按性价比给出下一步优化与提升建议。"
        )
        final_wg_prompt = f"{q_wg}\n\n{wg_md}"
        ov = wg_res.get("overview") or {}
        try:
            _dbg_dir = Path(__file__).resolve().parent
            (_dbg_dir / "last_ext_profile.md").write_text(final_wg_prompt, encoding="utf-8")
        except Exception:
            pass
        wg_tree_sync = {
            "kind": "mine",
            "class_name": str(ov.get("class") or ""),
            "ascendancy": str(ov.get("class") or ""),
            "node_ids": list((wg_res.get("passive_tree") or {}).get("node_ids") or []),
            "label": f"我的国服角色 {ov.get('name','?')} Lv.{ov.get('level','?')}",
        }
        return {
            "prompt": final_wg_prompt,
            "summary": f"国服角色 {ov.get('name','?')} Lv.{ov.get('level','?')}（已绑定）",
            "has_pob": False,
            "matched_uniques": sum(1 for it in (wg_res.get("equipped_items") or []) if str(it.get("rarity","")).lower() == "unique"),
            "matched_skills": len(wg_res.get("skill_groups") or []),
            "auto_send": bool(payload.get("auto_send", True)),
            "new_chat": bool(payload.get("new_chat", True)),
            "tree_sync": wg_tree_sync if wg_tree_sync["node_ids"] else None,
        }
    if payload.get("wegame_mode") == "mine":
        raise ValueError("未识别到我的 WeGame 分享链接。")

    # 1. 解析前端完整技能组（无重复、含全部 1.0 新技能与辅助宝石）
    fe_skill_groups = _parse_poeninja_skills_text(skills_text, page_text, db)
    fe_uniques = _match_unique_by_hints(db, payload)
    fe_asc_notes = _extract_frontend_asc_notes(page_text)

    # 2. 如果附带了 PoB 码，解码并做「前端 + PoB」单一融合（绝不输出两套冲突的技能列表！）
    parsed_pob: dict[str, Any] | None = None
    pob_source = pob_raw
    if not pob_source:
        m = POB_CODE_RE.search(page_text)
        if m:
            pob_source = m.group(1)
    if pob_source:
        try:
            code_to_decode = pob_source
            if POB_URL_RE.search(pob_source):
                code_to_decode = _fetch_remote_pob_raw(POB_URL_RE.search(pob_source).group(0))
            else:
                cm = POB_CODE_RE.search(pob_source)
                if cm:
                    code_to_decode = cm.group(1)
            xml_text = _decode_pob_code(code_to_decode)
            if "<PathOfBuilding" in xml_text:
                parsed_pob = _parse_pob_xml(xml_text, db)
                try:
                    _dbg_dir = Path(__file__).resolve().parent
                    (_dbg_dir / "last_pob_debug.xml").write_text(xml_text, encoding="utf-8")
                except Exception:
                    pass
        except Exception as e:
            try:
                print(f"[扩展导入] 附带 PoB 解码跳过: {e}", flush=True)
            except Exception:
                pass

    # 3. 融合 PoB 与前端实时数据
    pob_calc_md = ""
    patch_notes = []
    snapshot_xml = None
    if parsed_pob is not None:
        snapshot_xml = xml_text
        # 保留 XML 组号和武器绑定，补入前端额外技能。
        pob_sgs = parsed_pob.get("skill_groups") or []
        if len(fe_skill_groups) > len(pob_sgs):
            parsed_pob["skill_groups"] = _merge_frontend_skills(pob_sgs, fe_skill_groups)
            if not pob_sgs:
                parsed_pob["overview"]["main_socket_group"] = ""
            # 清除“技能残缺”告警，保留武器是否补全状态
            parsed_pob["export_warnings"] = [
                w for w in (parsed_pob.get("export_warnings") or [])
                if "技能" not in w
            ]

        # 3b. 把前端识别到、但 PoB 里缺失的 1.0 暗金（如欧罗的贡品）自动补进穿戴装备顶部并附完整中文词缀！
        equipped = parsed_pob.get("equipped_items") or {}
        existing_names = " ".join(str(v.get("name", "")) for v in equipped.values()).lower()
        patched_items: dict[str, dict[str, Any]] = {}
        weapon_patched = False
        granted_skill_owner: dict[str, str] = {}
        # 收集前端各技能实际等级，避免图鉴模板的最低等级（如 Lv13 地狱步伐）与角色实际等级（Lv20）打架
        fe_skill_lv_by_cn_or_en: dict[str, str] = {}
        for fsg in (parsed_pob.get("skill_groups") or []):
            g0 = (fsg.get("gems") or [{}])[0]
            lv0 = str(g0.get("level") or "").strip()
            if lv0:
                nm0 = str(g0.get("name") or "").lower()
                raw0 = str(g0.get("raw_name") or "").lower()
                if raw0:
                    fe_skill_lv_by_cn_or_en[raw0] = lv0
                for tok in re.split(r"[\s()（）]+", nm0):
                    if len(tok) >= 2:
                        fe_skill_lv_by_cn_or_en[tok] = lv0

        for u in fe_uniques:
            cn = u.get("name") or ""
            en = u.get("english_name") or ""
            raw_mods = list(u.get("explicit_mods") or [])
            clean_mods: list[str] = []
            for gm in raw_mods:
                gm_s = str(gm)
                m_gs = re.search(r"获得技能[:：]\s*等级\s*(\d+)\s*(.+)", gm_s)
                if m_gs:
                    g_lv_db = m_gs.group(1).strip()
                    g_cn = m_gs.group(2).strip()
                    granted_skill_owner[g_cn.lower()] = f"{cn or en}武器自带"
                    actual_lv = fe_skill_lv_by_cn_or_en.get(g_cn.lower(), "")
                    if actual_lv and actual_lv != g_lv_db:
                        gm_s = f"获得技能: 等级 {actual_lv} {g_cn}（高物等版本，图鉴基础下限为 Lv{g_lv_db}）"
                clean_mods.append(gm_s)
            if (cn and cn.lower() in existing_names) or (en and en.lower() in existing_names):
                continue
            item_cls = u.get("item_class") or ""
            is_weapon = any(k in item_cls for k in ("剑", "斧", "锤", "弓", "弩", "矛", "杖", "爪", "匕", "武器", "权杖", "细剑"))
            slot_key = "Weapon 1 (前端补全)" if (is_weapon and "Weapon 1" not in equipped and not weapon_patched) else f"前端补全装备 ({item_cls or '暗金'})"
            if is_weapon:
                weapon_patched = True
            has_no_phys = any("没有物理伤害" in m for m in clean_mods)
            props_clean = [
                p for p in (u.get("detailed_properties") or [])[:4]
                if p and not (has_no_phys and "物理伤害" in str(p))
            ]
            patched_items[slot_key] = {
                "rarity": "UNIQUE",
                "name": f"{cn} ({en})" if cn and en else (cn or en),
                "base_type": u.get("base_type") or "",
                "ilvl": "",
                "corrupted": False,
                "props": props_clean,
                "mods": clean_mods,
            }
        if patched_items:
            # 放到 equipped 最前面，醒目展示主武器！
            merged_eq = dict(patched_items)
            merged_eq.update(equipped)
            parsed_pob["equipped_items"] = merged_eq
            if weapon_patched:
                parsed_pob["export_warnings"] = [
                    w for w in (parsed_pob.get("export_warnings") or [])
                    if "Weapon 1" not in w
                ]

        # 3c. 自动用前端主武器 + 前端完整技能组修补 PoB2 XML 并写回 last_pob_debug.xml，同时跑一次全技能组 PoB2 实算！
        try:
            import p2f_pob_calc as _pc
            _dbg_xml_p = Path(__file__).resolve().parent / "last_pob_debug.xml"
            if _dbg_xml_p.exists():
                raw_xml = xml_text
                patched_xml, patch_notes = _pc.patch_pob_xml_with_frontend(
                    raw_xml,
                    fe_skill_groups=parsed_pob.get("skill_groups") or [],
                    fe_uniques=fe_uniques,
                )
                _dbg_xml_p.write_text(patched_xml, encoding="utf-8")
                from p2f_expert_pob import remember
                parsed_pob["pob_snapshot"] = remember(patched_xml)
                snapshot_xml = patched_xml

                # 标注武器自带技能（如地狱步伐）并在单次 2.5s 内实算全部主力技能组 DPS，彻底杜绝幻觉误判主输出！
                sgs_now = parsed_pob.get("skill_groups") or []
                url_skills_low: set[str] = set()
                try:
                    pu = urllib.parse.urlparse(url)
                    fqs = urllib.parse.parse_qs(pu.fragment)
                    sr = fqs.get("search", [""])[0]
                    if sr:
                        sp = urllib.parse.parse_qs(urllib.parse.unquote(sr))
                        for raw_sk in sp.get("skills", []):
                            for one in raw_sk.split(","):
                                if one.strip():
                                    url_skills_low.add(one.strip().lower())
                except Exception:
                    pass

                calc_res = ninja_spirit_calc(patched_xml, parsed_pob["spirit_audit"])
                all_dps = (calc_res.get("all_skills_dps") or []) if calc_res.get("ok") else []
                dps_by_grp = {int(r["group"]): r for r in all_dps if isinstance(r, dict) and r.get("group")}

                # 标记武器自带技能 & 选出实算最高 DPS 的主输出技能
                best_main_idx = 0
                best_main_score = -1.0
                multi_6l = [i for i, sg in enumerate(sgs_now, 1) if len(sg.get("gems") or []) >= 5]
                for idx_i, sg in enumerate(sgs_now, 1):
                    g0 = (sg.get("gems") or [{}])[0]
                    g0_nm = str(g0.get("name") or "")
                    g0_raw = str(g0.get("raw_name") or "").strip().lower()
                    owner = ""
                    for gk, ov_txt in granted_skill_owner.items():
                        if gk and (gk in g0_nm.lower() or gk == g0_raw):
                            owner = ov_txt
                            break
                    if owner:
                        sg["is_weapon_granted"] = owner
                    active_set = int(parsed_pob["overview"].get("weapon_set", 1))
                    dr = dps_by_grp.get(sg.get("pob_group_idx") or idx_i)
                    if not sg.get("enabled", True) or (sg.get("weapon_flags") and active_set not in ws.binding_ids(sg.get("weapon_sets"))):
                        dr = None
                    sc = max(float((dr or {}).get("CombinedDPS") or 0), float((dr or {}).get("TotalDPS") or 0))
                    # 若在 URL 搜索参数中显式指定了技能，或非武器自带且 DPS 更高，优先为主输出
                    eff_sc = sc * (1.15 if (g0_raw and g0_raw in url_skills_low) else 1.0) * (0.85 if owner else 1.0)
                    if sc > 100 and eff_sc > best_main_score:
                        best_main_score = eff_sc
                        best_main_idx = idx_i

                if best_main_idx > 0:
                    parsed_pob["overview"]["main_socket_group"] = str(best_main_idx)
                    for idx_i, sg in enumerate(sgs_now, 1):
                        owner = sg.get("is_weapon_granted") or ""
                        if idx_i == best_main_idx:
                            sg["role_tag"] = "【PoB2实算主输出技能】"
                        elif owner and idx_i in multi_6l:
                            sg["role_tag"] = f"【{owner}·6连联动/叠层副输出】"
                        elif owner:
                            sg["role_tag"] = f"【{owner}】"
                        elif idx_i in multi_6l:
                            sg["role_tag"] = "【第二主力6连技能】"
                else:
                    for idx_i, sg in enumerate(sgs_now, 1):
                        owner = sg.get("is_weapon_granted") or ""
                        if owner:
                            sg["role_tag"] = f"【{owner}】"

                # 用修补后的 PoB2 实算主面板同步覆盖顶部旧 <PlayerStat>，彻底消除“两套护甲/EHP/攻速打架”！
                if calc_res.get("ok") and isinstance(calc_res.get("stats"), dict):
                    st_sync = calc_res["stats"]
                    synced_top: dict[str, Any] = {}
                    for k_s in (
                        "TotalDPS", "CombinedDPS", "Speed", "CritChance", "CritMultiplier", "HitChance",
                        "ManaCost", "ManaRegenRecovery", "Life", "EnergyShield", "Mana",
                        "Armour", "Evasion", "EffectiveBlockChance",
                        *resistance.FIELDS, "TotalEHP",
                    ):
                        v_s = st_sync.get(k_s)
                        if v_s is not None and (v_s != 0 or k_s in resistance.FIELDS):
                            synced_top[k_s] = round(v_s, 2) if isinstance(v_s, float) else v_s
                    if synced_top:
                        parsed_pob["stats"] = synced_top

                # 生成 PoB2 实算面板 + 本套 BD 关键技能/辅助官方机制速览（防 LLM 凭字面脑补如“回响打击专职产球”）
                calc_lines: list[str] = []
                if calc_res.get("ok") and all_dps:
                    calc_lines.append(f"\n#### 2.5 本地 PoB2 v{calc_res.get('pob_version','?')} 实算各主力技能组 DPS（已自动补全 1.0 主武器与技能）")
                    if patch_notes:
                        calc_lines.append("- **自动修补记录**：" + "；".join(patch_notes))
                    sorted_dps = sorted(all_dps, key=lambda r: max(float(r.get("CombinedDPS") or 0), float(r.get("TotalDPS") or 0)), reverse=True)
                    for r in sorted_dps[:8]:
                        g_no = r.get("group")
                        raw_rn = str(r.get("name") or "").strip()
                        if raw_rn.lower() in ("punch", "default attack", ""):
                            continue
                        if isinstance(g_no, int) and g_no > len(sgs_now):
                            continue
                        gn = _translate_skill(db, raw_rn)
                        td = float(r.get("TotalDPS") or 0)
                        cd = float(r.get("CombinedDPS") or 0)
                        ig = float(r.get("IgniteDPS") or 0)
                        sp = float(r.get("Speed") or 0)
                        mc = float(r.get("ManaCost") or 0)
                        av = float(r.get("AverageDamage") or 0)
                        if max(td, cd, ig) < 1 and int(r.get("gems_count") or 0) < 5:
                            continue
                        tag_own = ""
                        if isinstance(g_no, int) and 1 <= g_no <= len(sgs_now) and sgs_now[g_no - 1].get("is_weapon_granted"):
                            tag_own = f" [{sgs_now[g_no - 1]['is_weapon_granted']}，未计入叠层Buff前基础值]"
                        calc_lines.append(
                            f"- **技能组{g_no} {gn}**{tag_own}：TotalDPS `{td:,.0f}` | CombinedDPS `{cd:,.0f}`"
                            + (f" | 点燃DPS `{ig:,.0f}`" if ig > 1 else "")
                            + f" | 单击均伤 `{av:,.0f}` | 攻速 `{sp:.2f}/s` | 蓝耗 `{mc:g}`"
                        )
                    st_b = calc_res.get("stats") or {}
                    if st_b:
                        calc_lines.append(
                            f"- **PoB2 生存与回蓝实算**：护甲 `{float(st_b.get('Armour') or 0):,.0f}` | 有效血池 EHP `{float(st_b.get('TotalEHP') or 0):,.0f}` | "
                            f"物理/火/冰/电/混最大承伤 `{float(st_b.get('PhysicalMaximumHitTaken') or 0):,.0f}` / "
                            f"`{float(st_b.get('FireMaximumHitTaken') or 0):,.0f}` / `{float(st_b.get('ColdMaximumHitTaken') or 0):,.0f}` / "
                            f"`{float(st_b.get('LightningMaximumHitTaken') or 0):,.0f}` / `{float(st_b.get('ChaosMaximumHitTaken') or 0):,.0f}` | "
                            f"魔力回复 `{float(st_b.get('ManaRegenRecovery') or 0):.1f}/s`"
                        )
                # 补全本套 BD 关键主动技能 + 关键能量球/触发类辅助的官方机制原文（合并本地中文库 + PoB2 Lua 原文，杜绝望文生义）
                pob_sk_idx = _pc.get_pob2_gem_and_skill_index().get("skills") or {}
                db_sk_idx = _get_db_en_indexes(db)["skills"]
                mech_notes: list[str] = []
                seen_mech: set[str] = set()
                key_sup_kws = ("charge", "profusion", "immolate", "exposure", "culling")
                for sg in sgs_now:
                    gems_sg = sg.get("gems") or []
                    for g_pos, g_obj in enumerate(gems_sg):
                        raw_en = str(g_obj.get("raw_name") or "").strip()
                        if not raw_en:
                            continue
                        low_en = raw_en.lower()
                        if low_en in seen_mech or low_en in ("raise shield", "war banner"):
                            continue
                        # 主技能（g_pos == 0）或关键球/点燃/曝露辅助全部附上官方一句话原文
                        if g_pos > 0 and not any(k in low_en for k in key_sup_kws):
                            continue
                        db_rec = db_sk_idx.get(_norm_en(raw_en)) or db_sk_idx.get(re.sub(r"\s+support$", "", _norm_en(raw_en)).strip())
                        desc_txt = str((db_rec or {}).get("description") or "").strip()
                        if not desc_txt:
                            p_rec = pob_sk_idx.get(low_en)
                            desc_txt = str((p_rec or {}).get("description") or "").strip()
                        if desc_txt:
                            seen_mech.add(low_en)
                            mech_notes.append(f"- **{_translate_skill(db, raw_en)}**：{desc_txt[:220]}")
                if mech_notes:
                    calc_lines.append("\n- **本套构筑关键技能与能量球辅助官方机制原文（严格依此分析，禁止望文生义）**：")
                    calc_lines.extend(mech_notes[:12])
                if calc_lines:
                    pob_calc_md = "\n".join(calc_lines)
        except Exception as _pe:
            try:
                print(f"[扩展导入] PoB2 自动补全/预计算跳过: {_pe}", flush=True)
            except Exception:
                pass

        _LAST_PARSED_BUILD = parsed_pob
        from p2f_ninja_samples import register
        if snapshot_xml:
            register(snapshot_xml,url)
        unified_md = format_build_as_markdown(parsed_pob)
        # 注入已解码的 1.0 升华多选分支与武器组 1/2/3 专精分配明细（让专家精准知道每组武器套分配与子分支真实词条）
        _pt_ids_for_md = list((parsed_pob.get("passive_tree") or {}).get("node_ids") or [])
        _asc_ch_md = _extract_asc_choices(_pt_ids_for_md, xml_text=snapshot_xml or xml_text, page_text=page_text) if _pt_ids_for_md else []
        if _asc_ch_md:
            unified_md += "\n\n#### 3.5 升华多选分支与武器组 1/2/3 专精分配（官方 PoB/前端精确解码）\n" + "\n".join(
                f"- **{c['parent_name']}** → 已选 **{c['choice']}**：{' ; '.join(c.get('stats') or [])}"
                for c in _asc_ch_md
            )
        if pob_calc_md:
            unified_md += "\n" + pob_calc_md
        # 补充前端特有的升华详情（如 Redblade: Grants skill: Forge of the Molten One）
        if fe_asc_notes:
            unified_md += "\n\n#### 4. 网页前端升华补充说明\n" + "\n".join(f"- {x}" for x in fe_asc_notes)

        header_lines = [user_q, ""]
        if url:
            header_lines.append(f"- **来源页面**：{url}")
        final_prompt = "\n".join(header_lines) + "\n\n" + unified_md
        ov = parsed_pob.get("overview") or {}
        short_summary = f"{ov.get('class','?')}/{ov.get('ascendancy','?')} Lv{ov.get('level','?')} ({len(parsed_pob.get('skill_groups') or [])}组技能)"
        matched_u_cnt = sum(1 for v in (parsed_pob.get("equipped_items") or {}).values() if v.get("rarity", "").upper() == "UNIQUE")
        matched_s_cnt = sum(len(sg.get("gems") or []) for sg in (parsed_pob.get("skill_groups") or []))
    else:
        # 纯前端模式（无 PoB 码时）：清晰输出前端技能组 + 识别的暗金 + 清洗后的文本
        dom_candidates = [str(x).strip() for x in (payload.get("candidates") or []) if str(x).strip()]
        matched_uniques, matched_skills = _scan_text_for_db_entities(db, dom_candidates, page_text)
        cleaned_text = _clean_frontend_page_text(page_text, max_chars=4500)
        parts: list[str] = [user_q, "\n### 【已由 P2F 浏览器扩展从网页前端提取的构筑数据】"]
        if title:
            parts.append(f"- **页面标题**：{title}")
        if url:
            parts.append(f"- **来源页面**：{url}")
        if fe_uniques:
            parts.append("\n#### 1. 核心暗金（已关联 1.0 中文图鉴）")
            for u in fe_uniques:
                parts.append(f"- **{u.get('name')} ({u.get('english_name')})** [{u.get('item_class','')}]：{' ; '.join((u.get('explicit_mods') or [])[:8])}")
        if fe_skill_groups:
            parts.append("\n#### 2. 全部技能组与辅助宝石连线")
            for idx, sg in enumerate(fe_skill_groups, 1):
                g_strs = []
                for g in sg["gems"]:
                    lv = g.get("level")
                    q = g.get("quality")
                    suf = f"(Lv{lv}" + (f"/Q{q}" if q and str(q) != "0" else "") + ")" if lv else ""
                    g_strs.append(f"{g['name']}{suf}")
                parts.append(f"- **技能组{idx}**：" + " + ".join(g_strs))
        if fe_asc_notes:
            parts.append("\n#### 3. 升华与基石")
            parts.extend(f"- {x}" for x in fe_asc_notes)
        if cleaned_text:
            parts.append("\n#### 4. 网页原始面板摘要")
            parts.append(cleaned_text)
        final_prompt = "\n".join(parts)
        short_summary = title or url or "网页构筑"
        matched_u_cnt = max(len(fe_uniques), len(matched_uniques))
        matched_s_cnt = max(sum(len(sg["gems"]) for sg in fe_skill_groups), len(matched_skills))

    # 若用户在扩展中勾选了「同时对比我的国服角色」，自动附带实时刷新后的国服角色档案！
    my_char_tree_sync: dict[str, Any] | None = None
    if not compare_my_char and payload.get("budget"):
        mine = _wgi.fresh_for_plan(db, optional=True)
        if mine:
            final_prompt += f"\n<!--P2F-Character:{mine['character_snapshot']}-->"
    if compare_my_char:
        my_c = _wgi.fresh_for_plan(db)
        try:
            if my_c.get("ok"):
                my_md = my_c.get("markdown") or _wgi.format_wegame_character_markdown(my_c)
                my_ov = my_c.get("overview") or {}
                my_pt = my_c.get("passive_tree") or {}
                my_ids = [str(x) for x in (my_pt.get("node_ids") or []) if str(x).strip()]
                my_lvl = my_ov.get("level", "?")
                my_tot = my_pt.get("total_allocated_nodes") or len(my_ids)
                # 统计主树已匹配点数，供天赋树专家严格限预算规划
                g_tmp = _load_local_passive_graph()
                g_nodes = (g_tmp or {}).get("nodes") or {}
                my_main_cnt = sum(1 for i in my_ids if i in g_nodes and not g_nodes[i].get("asc") and g_nodes[i].get("t") != "职业起点")
                _gb = _estimate_general_main_budget(int(my_lvl or 0), my_ids, my_main_cnt)
                eff_budget = _gb["budget"] if my_main_cnt >= 20 else (my_tot if isinstance(my_tot, int) and my_tot > 0 else _gb["budget"])
                _wpn_note = (
                    f"其中约 **{_gb['excluded_weapon_points']}** 个是武器组被动（已从主树预算扣除，武器组被动另计 26 点，不能算进主树）；"
                    if _gb["excluded_weapon_points"] > 0 else "武器组被动另计，不计入主树预算；"
                )
                if my_ids:
                    my_char_tree_sync = {
                        "kind": "mine",
                        "class_name": str(my_ov.get("class") or ""),
                        "ascendancy": str(my_ov.get("class") or ""),
                        "node_ids": my_ids,
                        "label": f"我的国服号 {my_ov.get('name','?')} Lv.{my_lvl}（等待AI规划现阶段方案）",
                    }
                _ap_file = Path(__file__).resolve().parent / "last_ai_tree_plan.json"
                _existing_plan: dict[str, Any] | None = None
                _existing_notables: list[str] = []
                try:
                    if _ap_file.exists():
                        _ap = json.loads(_ap_file.read_text(encoding="utf-8"))
                        if isinstance(_ap, dict) and _ap.get("node_ids"):
                            _existing_plan = _ap
                            _existing_notables = [
                                str((g_nodes.get(str(nid)) or {}).get("name") or nid)
                                for nid in (_ap.get("node_ids") or [])
                                if ((g_nodes.get(str(nid)) or {}).get("is_notable") or (g_nodes.get(str(nid)) or {}).get("is_keystone"))
                            ][:12]
                except Exception:
                    _existing_plan = None
                _tree_rebuild_kw = ("重算天赋", "重建天赋", "更新天赋树", "重做天赋", "洗点", "换树", "重新规划天赋", "重新点天赋", "天赋树方案", "加点方案")
                _wants_tree_rebuild = any(k in str(user_q or "") for k in _tree_rebuild_kw)
                if _existing_plan and not _wants_tree_rebuild:
                    _tree_rule = (
                        f"**【天赋树沿用规则（禁止无谓重算）】** 本地已有 AI 天赋方案（`{_existing_plan.get('label','现有方案')}`；"
                        f"主树 `{_existing_plan.get('spent_main','?')}/{_existing_plan.get('budget_points','?')}` 点）；"
                        "用户本次没有明确要求重算天赋树，**不要再次调用 `plan_passive_tree_for_budget`**，直接沿用现有方案、"
                        "继续用它做购物单/换装/属性核算即可。只有用户明确说「重算/更新天赋树 / 洗点 / 换树」或等级/点数预算变化时才重建。\n"
                    )
                else:
                    _prior_note = (
                        f"重算时请**沿用现有方案的核心大点/路线**（现有：{'、'.join(_existing_notables)}），"
                        "除非用户明确要求换掉某个大点；不要每轮换一组 priority_targets 导致同一角色每次树都不一样。"
                        if _existing_notables else ""
                    )
                    _tree_rule = (
                        f"**【现阶段天赋规划铁律（必做）】** 用户当前仅为 **Lv.{my_lvl}**（总已点约 **{my_tot}** 节点，**常规主天赋树可用预算约 {eff_budget} 点**；"
                        f"按 Lv.{my_lvl} 等级点 + 战役任务点 24 - 万兵之主「多重大师」6 点转换计算；{_wpn_note}），"
                        "**严禁直接照搬满级目标的 128 点树**！请天赋树专家务必调用 `plan_passive_tree_for_budget("
                        f"budget_points={eff_budget}, priority_targets=[按当前转型优先级排序的核心基石/大点], ascendancy_targets=[优先升华大点])`，"
                        "生成一套严格 ≤ 当前点数的现阶段可执行加点与洗点差异清单——调用后系统会自动将该现阶段方案同步绘制到右侧天赋树视图！"
                        + _prior_note
                        + "**汇报时必须直接引用工具返回的 `budget_points / spent_main_points / remaining_main_points`，不得再用当前树或武器组点数自行二次加减，也不得把剩余未用点算成已用点；若 remaining_main_points>0，要明确写「余 N 点未用」。**\n"
                    )
                final_prompt += (
                    "\n\n---\n**【对比优化指令】** 请把上方目标构筑与下方【我的国服当前角色】逐项对比（装备部位、抗性、技能连线、升华与天赋），"
                    "明确指出当前最大短板，并按预算/性价比列出下一步转型与换装优先级！\n"
                    + _tree_rule
                    + "\n"
                    + my_md
                )
        except Exception:
            final_prompt += "\n" + my_c["markdown"]

    # 构造自动同步天赋树数据：
    # - 若仅分析目标 BD（未勾选对比我的角色），直接同步目标 BD 满级树；
    # - 若勾选了对比我的角色，先显示我的当前国服树（绝不盲目照搬 128 点满级树），等天赋树专家调用 plan_passive_tree_for_budget 后再自动切到 AI 现阶段方案！
    tree_sync_obj: dict[str, Any] | None = None
    if parsed_pob is not None:
        _ov_t = parsed_pob.get("overview") or {}
        _pt_ids = list((parsed_pob.get("passive_tree") or {}).get("node_ids") or [])
        if _pt_ids:
            tree_sync_obj = {
                "kind": "target",
                "class_name": str(_ov_t.get("class") or ""),
                "ascendancy": str(_ov_t.get("ascendancy") or ""),
                "node_ids": _pt_ids,
                "weapon_set_nodes": parsed_pob["passive_tree"].get("weapon_set_nodes", {}),
                "asc_choices": _extract_asc_choices(_pt_ids, xml_text=snapshot_xml or xml_text, page_text=page_text),
                "label": f"导入BD: {_ov_t.get('ascendancy') or _ov_t.get('class') or '?'} Lv.{_ov_t.get('level','?')}",
            }

    ninja_key = None
    try:
        ninja_key = character_data.ninja.save(
            payload, xml_text if parsed_pob is not None else "", snapshot_xml, patch_notes
        )
        if ninja_key:
            final_prompt += f"\n<!--P2F-Ninja:{ninja_key}-->"
    except (OSError, ValueError) as exc:
        print(f"[扩展导入] 忍者网原始文档保存失败 {exc}", flush=True)
        final_prompt += "\n忍者网原始文档保存失败，无法核对补全前数据。"

    # 落盘方便调试检查
    try:
        _dbg_dir = Path(__file__).resolve().parent
        (_dbg_dir / "last_ext_import.json").write_text(
            json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        (_dbg_dir / "last_ext_profile.md").write_text(final_prompt, encoding="utf-8")
        if tree_sync_obj:
            (_dbg_dir / "last_tree_sync.json").write_text(
                json.dumps(tree_sync_obj, ensure_ascii=False, indent=2), encoding="utf-8"
            )
    except Exception:
        pass

    initial_tree_sync = my_char_tree_sync if (compare_my_char and my_char_tree_sync) else tree_sync_obj
    return {
        "prompt": final_prompt,
        "summary": short_summary,
        "ninja_snapshot": ninja_key,
        "has_pob": parsed_pob is not None,
        "matched_uniques": matched_u_cnt,
        "matched_skills": matched_s_cnt,
        "auto_send": bool(payload.get("auto_send", True)),
        "new_chat": bool(payload.get("new_chat", True)),
        "tree_sync": initial_tree_sync,
    }


_POB2_CLASS_ALIASES: list[tuple[tuple[str, ...], str]] = [
    (("duelist", "决斗者", "master at arms", "万兵之主", "knight", "断罪骁骑", "骑士"), "Duelist"),
    (("mercenary", "佣兵", "witchhunter", "猎巫人", "gemling", "古灵军团", "tactician", "智勇军师"), "Mercenary"),
    (("warrior", "战士", "marauder", "野蛮人", "titan", "泰坦", "warbringer", "战争使者", "smith of kitava", "奇塔弗工匠"), "Warrior"),
    (("huntress", "女猎手", "amazon", "亚马逊", "ritualist", "仪式行者"), "Huntress"),
    (("witch", "女巫", "infernalist", "狱火师", "blood mage", "血法师", "lich", "巫妖"), "Witch"),
    (("monk", "武僧", "invoker", "祈求者", "acolyte of chayula", "夏乌拉侍僧"), "Monk"),
    (("shadow", "暗影", "assassin", "刺客", "infiltrator", "潜伏者"), "Shadow"),
    (("druid", "德鲁伊", "oracle", "神谕者", "shaman", "萨满"), "Druid"),
]

_DUELIST_NOTABLE_CN: dict[str, str] = {
    "Armed to the Teeth": "全副武装 (Armed to the Teeth)",
    "Guts and Glory": "胆识与荣耀 (Guts and Glory)",
    "Effortless Grace": "从容优雅 (Effortless Grace)",
    "Combatant": "战斗专家 (Combatant)",
    "Exposed Wounds": "暴露伤口 (Exposed Wounds)",
    "Hard to Kill": "顽强不屈 (Hard to Kill)",
    "Untouchable": "难以触及 (Untouchable)",
    "Melee Damage": "近战伤害 (Melee Damage)",
    "Attack Damage": "攻击伤害 (Attack Damage)",
    "Armour and Evasion": "护甲与闪避 (Armour and Evasion)",
}


def _load_pob2_class_switchable_nodes() -> dict[str, dict[str, dict[str, Any]]]:
    """从本地 PoB2 v0.26.0 TreeData/1_0/tree.lua 提取全部 8 职业共享起点区的 isSwitchable 专属替换节点（如决斗者 vs 佣兵的 30 个专属节点）。"""
    global _POB2_CLASS_SWITCHABLE_CACHE
    if _POB2_CLASS_SWITCHABLE_CACHE is not None:
        return _POB2_CLASS_SWITCHABLE_CACHE
    by_class: dict[str, dict[str, dict[str, Any]]] = {}
    from p2f_pob_calc import POB2_DIR
    pob_tree_lua = POB2_DIR / "TreeData" / "1_0" / "tree.lua"
    if not pob_tree_lua.exists():
        _POB2_CLASS_SWITCHABLE_CACHE = by_class
        return by_class
    try:
        txt = pob_tree_lua.read_text(encoding="utf-8", errors="ignore")
        nodes_pos = txt.find("\tnodes={")
        sub = txt[nodes_pos:] if nodes_pos >= 0 else txt
        for m in re.finditer(r"\n\t\t\[(\d+)\]=\{\r?\n", sub):
            nid = m.group(1)
            end = sub.find("\n\t\t},", m.start())
            if end < 0:
                continue
            chunk = sub[m.start() : end]
            if "isSwitchable=true" not in chunk or "\t\t\tskill=" not in chunk:
                continue
            opt_start = chunk.find("\t\t\toptions={")
            if opt_start < 0:
                continue
            opt_chunk = chunk[opt_start:]
            for cm in re.finditer(r"\t\t\t\t([A-Za-z]+)=\{(.*?)\n\t\t\t\t\}", opt_chunk, re.S):
                cname, body = cm.group(1), cm.group(2)
                onm = re.search(r'name="([^"]*)"', body)
                sts_pos = body.find("stats={")
                osts = re.findall(r'\[\d+\]="([^"]+)"', body[sts_pos:]) if sts_pos >= 0 else []
                if onm:
                    en_nm = onm.group(1).strip()
                    disp = _DUELIST_NOTABLE_CN.get(en_nm, en_nm) if cname == "Duelist" else en_nm
                    by_class.setdefault(cname, {})[nid] = {"name": disp, "name_en": en_nm, "stats": osts}
    except Exception:
        pass
    _POB2_CLASS_SWITCHABLE_CACHE = by_class
    return by_class


def get_class_switchable_overrides(class_or_asc: str) -> dict[str, dict[str, Any]]:
    s = str(class_or_asc or "").strip().lower()
    if not s:
        return {}
    all_sw = _load_pob2_class_switchable_nodes()
    for kws, canon in _POB2_CLASS_ALIASES:
        if any(k in s for k in kws):
            return all_sw.get(canon, {})
    return {}


def passive_nodes_for_class(nodes, hint):
    """Keep the shared graph immutable. Both planner and tool fields use the same variant."""
    overrides = get_class_switchable_overrides(hint)
    if not overrides:
        return nodes
    view = nodes.copy()
    for nid, variant in overrides.items():
        if nid not in nodes:
            continue
        row = nodes[nid]
        name = variant["name"]
        original = row.get("name", "")
        if original.split("(")[0].strip() == variant["name_en"]:
            name = original
        stats = list(variant["stats"])
        view[nid] = dict(row, name=name, n=name, stats=stats, s=stats)
    return view


def _passive_tool_view(db, args):
    hint = args.pop("class_name", "") or args.get("ascendancy")
    start = args.get("start")
    if not hint and start in db.passive_class_starts:
        hint = start
    base = Path(__file__).resolve().parent
    if not hint:
        try:
            build = ET.parse(base / "last_pob_debug.xml").find("Build")
            hint = build.get("className") or build.get("ascendClassName")
        except (OSError, ET.ParseError, AttributeError):
            pass
    if not hint:
        try:
            char = character_data.current_or_file(base / "my_cn_character.json")
            hint = char["overview"]["class"]
        except (OSError, ValueError, KeyError, TypeError):
            pass
    view = copy.copy(db)
    view.passive_nodes = passive_nodes_for_class(db.passive_nodes, hint)
    view.passive_valid_list = [view.passive_nodes[str(n["id"])] for n in db.passive_valid_list]
    kws = args.get("keywords")
    if isinstance(kws, list) and len(kws) == 1 and str(kws[0]).isdecimal():
        view.passive_valid_list = [n for n in view.passive_valid_list if str(n["id"]) == str(kws[0])]
        args["keywords"] = []
    return view


def _clean_ggg_markup(s: str) -> str:
    t = re.sub(r"\[(?:[^|\]]+\|)?([^\]]+)\]", r"\1", str(s or ""))
    t = re.sub(r"<[^>]+>\{([^}]+)\}", r"\1", t)
    return t.replace("\n", " ").strip()


def _load_raw_variant_choices_index() -> dict[str, Any]:
    """解析 raw_tree_ggg.json 中的 324 个 1.0 多选升华子分支（如 Pit Fighter / Abundance），建立 parent_id <-> choice 映射。"""
    global _RAW_VARIANTS_CACHE
    if _RAW_VARIANTS_CACHE is not None:
        return _RAW_VARIANTS_CACHE
    out: dict[str, Any] = {"by_choice_name": {}, "by_parent_id": {}}
    rp = Path(__file__).resolve().parent / "output" / "passive_tree" / "raw_tree_ggg.json"
    if not rp.exists():
        _RAW_VARIANTS_CACHE = out
        return out
    try:
        raw = json.loads(rp.read_text(encoding="utf-8"))
        overrides = raw.get("skillOverrides") or {}
        nodes_r = raw.get("nodes") or {}
        for pid, nd in nodes_r.items():
            if not isinstance(nd, dict):
                continue
            ve_list = nd.get("variantEffects") or []
            if not ve_list:
                continue
            p_name = str(nd.get("name") or "").strip()
            choices_arr: list[dict[str, Any]] = []
            for ve in ve_list:
                eff_id = str(ve.get("effect") or "")
                ov = overrides.get(eff_id) or {}
                c_name = str(ov.get("name") or "").strip()
                if not c_name:
                    continue
                g_sk = ov.get("grantedSkill") or ve.get("grantedSkill") or {}
                g_sk_name = str(g_sk.get("baseType") or g_sk.get("typeLine") or "").strip()
                st_raw = ov.get("stats") or ve.get("stats") or []
                st_clean = [_clean_ggg_markup(x) for x in st_raw if str(x).strip()]
                if g_sk_name and not any(g_sk_name.lower() in x.lower() for x in st_clean):
                    st_clean.insert(0, f"赋予技能: {_EXTRA_SKILL_CN_MAP.get(g_sk_name.lower(), g_sk_name)} ({g_sk_name})")
                rec = {
                    "parent_id": str(pid),
                    "parent_name_en": p_name,
                    "effect_id": eff_id,
                    "choice_name": c_name,
                    "granted_skill": g_sk_name,
                    "stats": st_clean,
                }
                choices_arr.append(rec)
                out["by_choice_name"][c_name.lower()] = rec
            if choices_arr:
                out["by_parent_id"][str(pid)] = choices_arr
    except Exception:
        pass
    _RAW_VARIANTS_CACHE = out
    return out


_ASC_CHOICE_CN_HINTS: dict[str, str] = {
    "pit fighter": "角斗士 (赋予: 斗场之血)",
    "blackguard training": "乌旗守卫训练 (赋予: 乌旗守卫之刃)",
    "slumborn cunning": "陋巷机谋 (赋予: 大漠之沙)",
    "abundance": "丰盈 (生命偷取可溢出最大生命)",
    "life leech can overflow maximum life": "生命偷取可以溢出最大生命",
    "80% less amount of life leeched while on full life": "满血时生命偷取量总降 80%",
}


def _extract_asc_choices(
    allocated_ids: set[str] | list[str],
    xml_text: str = "",
    page_text: str = "",
) -> list[dict[str, Any]]:
    """提取已点升华节点中的多选分支选择（如 成长岁月→Pit Fighter、防御架势→Abundance、战斗传统→瓦尔神器、多重大师→3套武器专精）。"""
    alloc_set = {str(x) for x in (allocated_ids or [])}
    g = _load_local_passive_graph()
    nodes = g.get("nodes") or {}
    vidx = _load_raw_variant_choices_index()
    base_dir = Path(__file__).resolve().parent

    if not xml_text and (base_dir / "last_pob_debug.xml").exists():
        try:
            xml_text = (base_dir / "last_pob_debug.xml").read_text(encoding="utf-8")
        except Exception:
            pass
    if not page_text and (base_dir / "last_ext_import.json").exists():
        try:
            ext_j = json.loads((base_dir / "last_ext_import.json").read_text(encoding="utf-8"))
            page_text = str(ext_j.get("page_text") or "")
        except Exception:
            pass

    results: list[dict[str, Any]] = []
    seen_pid: set[str] = set()

    # 1. 匹配 raw_tree_ggg.json 中的 isMultipleChoiceVariant 节点（如 30726 成长岁月、57008 防御架势）
    asc_block_low = ""
    if page_text:
        i_a = page_text.lower().find("ascendancy")
        asc_block_low = page_text[max(0, i_a) : i_a + 1800].lower() if i_a >= 0 else page_text[:2000].lower()

    import xml.etree.ElementTree as ET
    effects = {}
    if xml_text:
        try:
            tree = ET.fromstring(xml_text).find("Tree")
            if tree is not None:
                spec = tree.findall("Spec")[int(tree.get("activeSpec", "1")) - 1]
                effects = {x.get("nodeId"): x.get("effectId") for x in spec.findall("Overrides/VariantOverride")}
        except (ET.ParseError, ValueError, IndexError):
            pass
    for pid, choices_arr in (vidx.get("by_parent_id") or {}).items():
        if pid not in alloc_set or pid in seen_pid:
            continue
        matched_rec = None
        for rec in choices_arr:
            cnm = rec["choice_name"].lower()
            if pid in effects:
                if str(rec["effect_id"]) == effects[pid]:
                    matched_rec = rec
                    break
                continue
            if asc_block_low and re.search(rf"\b{re.escape(cnm)}\b", asc_block_low):
                matched_rec = rec
                break
        if matched_rec:
            seen_pid.add(pid)
            p_nd = nodes.get(pid) or {}
            p_label = str(p_nd.get("n") or matched_rec["parent_name_en"])
            cn_hint = _ASC_CHOICE_CN_HINTS.get(matched_rec["choice_name"].lower(), "")
            choice_disp = f"{matched_rec['choice_name']}" + (f" · {cn_hint}" if cn_hint else "")
            disp_stats: list[str] = []
            for st in matched_rec.get("stats") or []:
                st_cn = _ASC_CHOICE_CN_HINTS.get(st.lower())
                disp_stats.append(f"{st_cn} ({st})" if st_cn else st)
            results.append({
                "parent_id": pid,
                "parent_name": p_label,
                "choice": choice_disp,
                "stats": disp_stats or [f"已选分支：{choice_disp}"],
            })

    # 2. 识别已点子选项节点（如 34566 战斗传统 -> 1718 瓦尔神器）
    for pid, sub_kw in (("34566", "artefacts("),):
        if pid in alloc_set and pid not in seen_pid:
            p_nd = nodes.get(pid) or {}
            chosen_subs = [
                nodes[nb] for nb in (g.get("_adj") or {}).get(pid, ())
                if nb in alloc_set and sub_kw in str((nodes.get(nb) or {}).get("n") or "").lower()
            ]
            if chosen_subs:
                seen_pid.add(pid)
                sub0 = chosen_subs[0]
                results.append({
                    "parent_id": pid,
                    "parent_name": str(p_nd.get("n") or "战斗传统"),
                    "choice": str(sub0.get("n") or ""),
                    "stats": [f"已选文明：{sub0.get('n')}"] + list(sub0.get("s") or [])[:3],
                })

    # 3. 识别 50042 多重大师 (Manifold Master) 的武器套 1/2/3 武器专精选择
    if "50042" in alloc_set and "50042" not in seen_pid:
        ws_lines: list[str] = []
        if xml_text and "<PathOfBuilding" in xml_text:
            try:
                root = ET.fromstring(xml_text)
                spec = ws.spec(root)
                if spec is not None:
                    for ws_no in (1, 2, 3):
                        ws_el = spec.find(f"WeaponSet{ws_no}")
                        if ws_el is not None:
                            for nid in (ws_el.attrib.get("nodes") or "").split(","):
                                nid = nid.strip()
                                if nid in nodes and "weapon mastery:" in str(nodes[nid].get("n") or "").lower():
                                    ws_lines.append(f"武器套{ws_no}: {nodes[nid].get('n')}")
            except Exception:
                pass
        if not ws_lines:
            for nb in (g.get("_adj") or {}).get("50042", ()):
                if nb in alloc_set and "weapon mastery:" in str((nodes.get(nb) or {}).get("n") or "").lower():
                    ws_lines.append(str(nodes[nb].get("n") or ""))
        if ws_lines:
            seen_pid.add("50042")
            results.append({
                "parent_id": "50042",
                "parent_name": str((nodes.get("50042") or {}).get("n") or "Manifold Master(多重大师)"),
                "choice": " / ".join(x.split("(")[-1].rstrip(")") if "(" in x else x for x in ws_lines),
                "stats": ws_lines,
            })

    return results


def _load_local_passive_graph() -> dict[str, Any]:
    global _PASSIVE_GRAPH_CACHE
    if _PASSIVE_GRAPH_CACHE is not None:
        return _PASSIVE_GRAPH_CACHE
    gp = Path(__file__).resolve().parent / "output" / "passive_tree" / "poe2_passive_graph.json"
    if not gp.exists():
        return {}
    try:
        data = json.loads(gp.read_text(encoding="utf-8"))
        raw_nodes = data.get("nodes") or {}
        norm_nodes: dict[str, dict[str, Any]] = {}
        adj: dict[str, list[str]] = {}
        for nid, nd in raw_nodes.items():
            sid = str(nid)
            if not isinstance(nd, dict):
                continue
            item = dict(nd)
            item.setdefault("n", item.get("name") or "")
            item.setdefault("t", item.get("node_type") or "")
            item.setdefault("asc", item.get("ascendancy") or "")
            item.setdefault("s", item.get("stats") or [])
            item.setdefault("sp", bool(item.get("is_blighted") or item.get("is_dnt")))
            norm_nodes[sid] = item
            for nb in (item.get("neighbors") or []):
                sb = str(nb).strip()
                if sb:
                    adj.setdefault(sid, []).append(sb)
        for e in data.get("edges") or []:
            if isinstance(e, dict):
                sa = str(e.get("source") or "").strip()
                sb = str(e.get("target") or "").strip()
            elif isinstance(e, (list, tuple)) and len(e) >= 2:
                sa, sb = str(e[0]).strip(), str(e[1]).strip()
            else:
                continue
            if sa and sb:
                if sb not in adj.get(sa, ()):
                    adj.setdefault(sa, []).append(sb)
                if sa not in adj.get(sb, ()):
                    adj.setdefault(sb, []).append(sa)
        data["nodes"] = norm_nodes
        data["_adj"] = adj
        _PASSIVE_GRAPH_CACHE = data
        return data
    except Exception:
        return {}


def run_plan_passive_tree_for_budget(
    priority_targets: list[str],
    budget_points: int = 0,
    ascendancy_targets: list[str] | None = None,
    asc_budget: int = 8,
    class_name: str = "",
    ascendancy: str = "",
    fill_from_target_pob: bool = True,
    plan_title: str = "",
    publish: bool = True,
) -> dict[str, Any]:
    """
    基于本地 5,157 节点真实天赋图，严格按 budget_points 规划现阶段可执行天赋树：
    - 100% 连通、0 孤立点、绝不超预算
    - 同等点数路径优先沿用目标满级 PoB 走线（避免绕远路）
    - 自动对比我的国服当前角色计算洗点成本（保留/洗掉/新增点数）
    - 自动落盘并推送到前端天赋树画布（✨ AI 现阶段方案）
    """
    global _EXT_TREE_PLAN_SEQ, _EXT_TREE_PLAN_LATEST
    import heapq

    g = _load_local_passive_graph()
    nodes: dict[str, dict[str, Any]] = g.get("nodes") or {}
    adj: dict[str, list[str]] = g.get("_adj") or {}
    if not nodes:
        return {"ok": False, "error": "本地天赋图文件 output/passive_tree/poe2_passive_graph.json 缺失"}

    base_dir = Path(__file__).resolve().parent

    # 1. 读取我的国服角色与目标满级 PoB 节点集合（用于自动预算、路径偏好、洗点对比）
    my_ids: set[str] = set()
    my_lvl = 0
    my_cls_hint = ""
    my_file = base_dir / "my_cn_character.json"
    if my_file.exists():
        try:
            mc = character_data.current_or_file(my_file)
            my_ov = mc.get("overview") or {}
            my_lvl = int(my_ov.get("level") or 0)
            my_cls_hint = str(my_ov.get("class") or "")
            my_ids = {str(x) for x in ((mc.get("passive_tree") or {}).get("node_ids") or []) if str(x) in nodes}
        except Exception:
            pass
    my_main_ids = {i for i in my_ids if not nodes[i].get("asc") and nodes[i].get("t") != "职业起点"}

    target_pob_ids: set[str] = set()
    target_cls_hint = ""
    target_asc_hint = ""
    target_has_avatar_gear = False
    dbg_xml = base_dir / "last_pob_debug.xml"
    share = character_data.WG_TARGET.get()
    if share is not None:
        target_pob_ids = {str(x) for x in (share.get("passive_tree") or {}).get("node_ids", []) if str(x) in nodes}
        target_asc_hint = (share.get("overview") or {}).get("class", "")
    elif dbg_xml.exists():
        try:
            raw_x = dbg_xml.read_text(encoding="utf-8")
            target_has_avatar_gear = ("avatar of fire" in raw_x.lower() or "xoph's blood" in raw_x.lower())
            root = ET.fromstring(raw_x)
            b_el = root.find("Build")
            if b_el is not None:
                target_cls_hint = str(b_el.attrib.get("className") or "")
                target_asc_hint = str(b_el.attrib.get("ascendClassName") or "")
            spec = root.find(".//Tree/Spec")
            if spec is not None:
                target_pob_ids = {x.strip() for x in (spec.attrib.get("nodes") or "").split(",") if x.strip() in nodes}
        except Exception:
            pass

    if not budget_points or budget_points <= 0:
        _gb2 = _estimate_general_main_budget(my_lvl, my_ids, len(my_main_ids))
        budget_points = _gb2["budget"] if len(my_main_ids) >= 20 else (max(40, my_lvl + 18) if my_lvl else 85)
    budget_points = max(10, min(123, int(budget_points)))
    asc_budget = max(0, min(8, int(asc_budget if asc_budget is not None else 6)))

    # 2. 解析起点职业与升华起点
    want_asc = (ascendancy or target_asc_hint or my_cls_hint or "").strip()
    want_cls = (class_name or target_cls_hint or my_cls_hint or "").strip()

    def _m(hay: str, ndl: str) -> bool:
        h, n = (hay or "").lower(), (ndl or "").strip().lower()
        return bool(h and n and (h == n or n in h or h in n))

    start_main = ""
    chosen_cls = ""
    chosen_asc = ""
    start_asc = ""
    for cg in g.get("class_groups") or []:
        for a in cg.get("ascendancies") or []:
            if want_asc and _m(a.get("name", ""), want_asc):
                parent = re.sub(r"[0-9]+$", "", str(a.get("id") or ""))
                parent_name = next((nm for nm in cg["names"] if nm.split("(")[0] == parent), cg["names"][0])
                if class_name and not ascendancy and not _m(parent_name, class_name):
                    continue
                start_main = str(cg.get("start") or "")
                chosen_cls = parent_name
                chosen_asc = str(a.get("name") or "")
                start_asc = str(a.get("start") or "")
                break
        if start_main:
            break
    if not start_main:
        for cg in g.get("class_groups") or []:
            if any(_m(nm, want_cls) for nm in (cg.get("names") or [])):
                start_main = str(cg.get("start") or "")
                chosen_cls = next(nm for nm in cg["names"] if _m(nm, want_cls))
                break
    if not start_main:
        cg0 = (g.get("class_groups") or [{}])[0]
        start_main = str(cg0.get("start") or "")
        chosen_cls = str((cg0.get("names") or ["?"])[0])

    nodes = passive_nodes_for_class(nodes, chosen_cls)

    # 3. 节点名称解析器（中/英文精准匹配，优先大点/基石）
    def _resolve_node(q: str, want_asc_pool: bool) -> str | None:
        s = str(q or "").strip().lower()
        if not s:
            return None
        if s in nodes:
            nd = nodes[s]
            if bool(nd.get("asc")) == want_asc_pool:
                return s
        best_id: str | None = None
        best_score = -1
        for nid, nd in nodes.items():
            is_a = bool(nd.get("asc"))
            if is_a != want_asc_pool:
                continue
            if want_asc_pool and chosen_asc and nd.get("asc") != chosen_asc:
                continue
            nm = str(nd.get("n") or "").lower()
            if not nm:
                continue
            sc = -1
            if nm == s:
                sc = 100
            elif f"({s})" in nm or nm.startswith(s + "("):
                sc = 95
            elif s in nm:
                sc = 75
            if sc < 0:
                continue
            t = str(nd.get("t") or "")
            if t in ("基石天赋", "核心天赋", "升华天赋"):
                sc += 15
            if nid in target_pob_ids:
                sc += 8
            if sc > best_score or (sc == best_score and (best_id is None or nid < best_id)):
                best_score = sc
                best_id = nid
        return best_id

    # 4. 加权最短路（同点数优先走目标满级 PoB 已验证路径，绝不跨过职业起点）
    def _shortest_path(alloc_set: set[str], target_id: str, pool: str) -> list[str] | None:
        if target_id in alloc_set:
            return []
        t_nd = nodes.get(target_id)
        if not t_nd or t_nd.get("sp"):
            return None
        # 专精节点（如 Armour Mastery）不在前端天赋图 payload 中绘制/计数，不能作为主树点分配，
        # 否则方案 79 点、网页只显示 78 点（旧页面/缓存时甚至 77）。
        if t_nd.get("t") == "专精":
            return None
        if pool == "main" and t_nd.get("asc"):
            return None
        if pool == "asc" and t_nd.get("asc") != chosen_asc:
            return None

        dist: dict[str, float] = {}
        prev: dict[str, str | None] = {}
        pq: list[tuple[float, str]] = []
        for s_id in sorted(alloc_set):
            dist[s_id] = 0.0
            prev[s_id] = None
            heapq.heappush(pq, (0.0, s_id))

        while pq:
            d, cur = heapq.heappop(pq)
            if d > dist.get(cur, 1e18):
                continue
            if cur == target_id:
                path: list[str] = []
                x: str | None = cur
                while x is not None and x not in alloc_set:
                    path.append(x)
                    x = prev.get(x)
                path.reverse()
                return path
            for nb in adj.get(cur, ()):
                nd = nodes.get(nb)
                if not nd or nd.get("sp"):
                    continue
                if nd.get("t") in ("职业起点", "升华起点"):
                    continue
                if nd.get("t") == "专精":
                    continue
                if pool == "main" and nd.get("asc"):
                    continue
                if pool == "asc" and nd.get("asc") != chosen_asc:
                    continue
                # 点数永远为 1；优先走目标 PoB 节点（+0.000）和已点节点（+0.0003），其余 +0.001
                step_w = 1.0 + (0.0 if nb in target_pob_ids else (0.0003 if nb in my_main_ids else 0.001))
                ndist = d + step_w
                if ndist < dist.get(nb, 1e18):
                    dist[nb] = ndist
                    prev[nb] = cur
                    heapq.heappush(pq, (ndist, nb))
        return None

    # 5. 按优先级增量构筑主树（严格 ≤ budget_points）
    alloc_main: set[str] = {start_main}
    included: list[dict[str, Any]] = []
    deferred: list[dict[str, Any]] = []
    unresolved: list[str] = []

    priority_node_ids = set()
    for raw_t in (priority_targets or []):
        tid = _resolve_node(raw_t, want_asc_pool=False)
        if not tid:
            unresolved.append(str(raw_t))
            continue
        nd = nodes[tid]
        # 若装备已自带火之化身且专家误把火之化身放进来，跳过避免浪费 13 点
        if target_has_avatar_gear and "avatar of fire" in str(nd.get("n") or "").lower():
            deferred.append({"name": nd.get("n"), "needed_points": 0, "reason": "目标项链索伏之血已自带火之化身，自动跳过省 13 点"})
            continue
        path = _shortest_path(alloc_main, tid, "main")
        if path is None:
            unresolved.append(str(raw_t))
            continue
        spent = len(alloc_main) - 1
        cost = len(path)
        if spent + cost <= budget_points:
            alloc_main.update(path)
            priority_node_ids.add(tid)
            included.append({"name": nd.get("n"), "added_points": cost, "cum_points": len(alloc_main) - 1, "source": "专家核心指定"})
        else:
            deferred.append({
                "name": nd.get("n"),
                "needed_points": cost,
                "remaining_budget": budget_points - spent,
                "reason": f"需额外 {cost} 点，超出当前剩余 {budget_points - spent} 点，留待后续升级再点",
            })

    # 6. 若仍有剩余预算且开启 fill_from_target_pob，按最省点顺路吸收目标满级树中的高价值大点/珠宝槽
    if fill_from_target_pob and target_pob_ids:
        cand_targets = [
            nid for nid in target_pob_ids
            if nid not in alloc_main
            and not nodes[nid].get("asc")
            and not nodes[nid].get("sp")
            and nodes[nid].get("t") in ("核心天赋", "基石天赋", "珠宝插槽")
            and not (target_has_avatar_gear and "avatar of fire" in str(nodes[nid].get("n") or "").lower())
        ]
        while (len(alloc_main) - 1) < budget_points and cand_targets:
            rem = budget_points - (len(alloc_main) - 1)
            best_pick: tuple[int, str, list[str]] | None = None
            for cid in cand_targets:
                if cid in alloc_main:
                    continue
                p = _shortest_path(alloc_main, cid, "main")
                if p and 0 < len(p) <= rem:
                    # 优先选离我当前已点树更近/点数更少的顺路大点
                    if best_pick is None or (len(p), cid) < (best_pick[0], best_pick[1]):
                        best_pick = (len(p), cid, p)
            if best_pick is None:
                break
            cost, cid, path = best_pick
            alloc_main.update(path)
            cand_targets = [x for x in cand_targets if x not in alloc_main]
            included.append({"name": nodes[cid].get("n"), "added_points": cost, "cum_points": len(alloc_main) - 1, "source": "顺路补强(目标树)"})

        # 6b. 若目标大点/珠宝槽已经补不进去、仍有剩余预算，用目标树普通小点顺路补满，
        #     避免出现「预算 79、方案只用了 74/76、AI 自己再算错」的缺口感。
        while (len(alloc_main) - 1) < budget_points:
            rem = budget_points - (len(alloc_main) - 1)
            cand_small = [
                nid for nid in target_pob_ids
                if nid not in alloc_main
                and not nodes[nid].get("asc")
                and nodes[nid].get("t") == "小天赋"
                and str(nodes[nid].get("n") or "") not in ("Attribute(能力)",)
            ]
            best_small: tuple[int, str, list[str]] | None = None
            for cid in cand_small:
                p = _shortest_path(alloc_main, cid, "main")
                if p and 0 < len(p) <= rem:
                    if best_small is None or (len(p), cid) < (best_small[0], best_small[1]):
                        best_small = (len(p), cid, p)
            if best_small is None:
                break
            cost, cid, path = best_small
            alloc_main.update(path)
            included.append({"name": nodes[cid].get("n"), "added_points": cost, "cum_points": len(alloc_main) - 1, "source": "补满剩余预算(目标小点)"})

        # 6c. 目标树里的小点也不够/不可达时，继续从本地天赋图就近补普通小点，确保「预算给全」。
        while (len(alloc_main) - 1) < budget_points:
            rem = budget_points - (len(alloc_main) - 1)
            best_any: tuple[int, str, list[str]] | None = None
            for nid, nn in nodes.items():
                if nid in alloc_main or nn.get("asc") or nn.get("t") != "小天赋":
                    continue
                p = _shortest_path(alloc_main, nid, "main")
                if p and 0 < len(p) <= rem:
                    if best_any is None or (len(p), nid) < (best_any[0], best_any[1]):
                        best_any = (len(p), nid, p)
            if best_any is None:
                break
            cost, cid, path = best_any
            alloc_main.update(path)
            included.append({"name": nodes[cid].get("n"), "added_points": cost, "cum_points": len(alloc_main) - 1, "source": "补满剩余预算(全图小点)"})

    # 7. 规划升华树（严格 ≤ asc_budget；精准识别 1.0 万兵之主等「0 点免费子选项节点」如 Artefacts / Weapon Mastery，避免把免费子选项误算进升华点！）
    def _is_free_asc_subchoice(nid: str) -> bool:
        nm = str((nodes.get(nid) or {}).get("n") or "").lower()
        return any(
            k in nm
            for k in (
                "artefacts(",
                "weapon mastery:",
                "warband:",
            )
        )

    def _real_asc_cost(node_ids_iter: Any) -> int:
        return sum(
            1
            for x in node_ids_iter
            if x != start_asc and not _is_free_asc_subchoice(x)
        )

    alloc_asc: set[str] = {start_asc} if start_asc else set()
    asc_included: list[dict[str, Any]] = []
    asc_deferred: list[dict[str, Any]] = []
    if start_asc and asc_budget > 0:
        asc_list = list(ascendancy_targets or [])
        if not asc_list and target_pob_ids:
            # 默认优先补上目标升华大点
            asc_list = [
                str(nodes[nid].get("n") or "")
                for nid in sorted(target_pob_ids)
                if nodes[nid].get("asc") == chosen_asc and nodes[nid].get("t") == "升华天赋" and nodes[nid].get("s")
            ][:6]
        for raw_a in asc_list:
            aid = _resolve_node(raw_a, want_asc_pool=True)
            if not aid:
                continue
            p_a = _shortest_path(alloc_asc, aid, "asc")
            if p_a is None:
                continue
            spent_a = _real_asc_cost(alloc_asc)
            cost_a = _real_asc_cost(p_a)
            if spent_a + cost_a <= asc_budget:
                alloc_asc.update(p_a)
                asc_included.append({
                    "name": nodes[aid].get("n"),
                    "added_asc_points": cost_a,
                    "added_graph_nodes": len(p_a),
                    "cum_asc_points": _real_asc_cost(alloc_asc),
                })
            else:
                asc_deferred.append({"name": nodes[aid].get("n"), "needed_asc_points": cost_a, "reason": "留待后续升华试炼"})
        # 若 AI 只传了部分升华目标（例如 6/8 点）仍有剩余升华点，自动按目标满级树的升华节点补满至 asc_budget（如 8/8 点）！
        if target_pob_ids and _real_asc_cost(alloc_asc) < asc_budget:
            rem_asc_cands = [
                nid for nid in target_pob_ids
                if nid not in alloc_asc
                and nodes[nid].get("asc") == chosen_asc
                and not _is_free_asc_subchoice(nid)
            ]
            # 优先补大点（含词条最多的升华核心），再补其余升华节点
            rem_asc_cands.sort(key=lambda nid: (0 if nodes[nid].get("t") == "升华天赋" and len(nodes[nid].get("s") or []) >= 2 else 1, nid))
            for nid in rem_asc_cands:
                if _real_asc_cost(alloc_asc) >= asc_budget:
                    break
                if nid in alloc_asc:
                    continue
                p_fill = _shortest_path(alloc_asc, nid, "asc")
                if p_fill is None:
                    continue
                cost_f = _real_asc_cost(p_fill)
                if cost_f > 0 and _real_asc_cost(alloc_asc) + cost_f <= asc_budget:
                    alloc_asc.update(p_fill)
                    asc_included.append({
                        "name": nodes[nid].get("n"),
                        "added_asc_points": cost_f,
                        "added_graph_nodes": len(p_fill),
                        "cum_asc_points": _real_asc_cost(alloc_asc),
                        "source": "自动补满升华点(目标树)",
                    })
        # 若已点出 Manifold Master 且目标满级树里有对应的免费 Weapon Mastery 子选项，顺带免费补上
        if target_pob_ids:
            for nid in target_pob_ids:
                if nid not in alloc_asc and nodes[nid].get("asc") == chosen_asc and _is_free_asc_subchoice(nid):
                    p_free = _shortest_path(alloc_asc, nid, "asc")
                    if p_free and _real_asc_cost(p_free) == 0:
                        alloc_asc.update(p_free)

    # 8. 计算与用户国服当前角色的洗点差异
    planned_main_no_start = alloc_main - {start_main}
    kept = planned_main_no_start & my_main_ids
    to_refund = my_main_ids - planned_main_no_start
    to_add = planned_main_no_start - my_main_ids

    refund_notables = [nodes[i].get("n") for i in to_refund if nodes[i].get("t") in ("核心天赋", "基石天赋")]
    add_notables = [nodes[i].get("n") for i in to_add if nodes[i].get("t") in ("核心天赋", "基石天赋")]
    kept_notables = [nodes[i].get("n") for i in kept if nodes[i].get("t") in ("核心天赋", "基石天赋")]

    # 9. 落盘并推送到前端天赋树视图（✨ AI 现阶段方案）— 同步补齐全部 +5 能力小点的力量/敏捷/智慧分配，杜绝出现「任何能力值」
    all_plan_ids = sorted(planned_main_no_start) + sorted(alloc_asc - ({start_asc} if start_asc else set()))
    _pob_am: dict[str, str] = {}
    _dbg_xml_p = base_dir / "last_pob_debug.xml"
    if share is not None:
        _pob_am = (share.get("passive_tree") or {}).get("attr_choices") or {}
    elif _dbg_xml_p.exists():
        try:
            _pob_am = _extract_pob_attr_choices_from_xml(_dbg_xml_p.read_text(encoding="utf-8", errors="replace"))
        except Exception:
            pass
    _mine_am: dict[str, str] = {}
    _mc_p = base_dir / "my_cn_character.json"
    if _mc_p.exists():
        try:
            _mc_j = character_data.current_or_file(_mc_p)
            _mine_am = dict(((_mc_j.get("passive_tree") or {}).get("attr_choices")) or {})
        except Exception:
            pass
    plan_attr_choices = _fill_attr_choices_for_plan(all_plan_ids, nodes, _pob_am, _mine_am)

    spent_main_final = len(planned_main_no_start)
    spent_asc_final = _real_asc_cost(alloc_asc)
    label = (plan_title or "").strip() or f"AI现阶段方案 ({chosen_asc or chosen_cls} · {spent_main_final}/{budget_points}点)"
    plan_payload = {
        "kind": "ai_plan",
        "class_name": chosen_cls,
        "ascendancy": chosen_asc,
        "node_ids": all_plan_ids,
        "priority_node_ids": sorted(priority_node_ids),
        "asc_choices": _extract_asc_choices(all_plan_ids),
        "attr_choices": plan_attr_choices,
        "budget_points": budget_points,
        "general_budget_note": "常规主树预算（不含武器组被动；万兵之主多重大师已扣除 6 点转换）",
        "spent_main": spent_main_final,
        "spent_asc": spent_asc_final,
        "refund_count": len(to_refund),
        "add_count": len(to_add),
        "label": label,
    }
    if not publish:
        return plan_payload
    try:
        (base_dir / "last_ai_tree_plan.json").write_text(json.dumps(plan_payload, ensure_ascii=False, indent=2), encoding="utf-8")
    except Exception:
        pass
    with _EXT_LOCK:
        _EXT_TREE_PLAN_SEQ += 1
        _EXT_TREE_PLAN_LATEST = {"seq": _EXT_TREE_PLAN_SEQ, "ts": time.time(), **plan_payload}

    return {
        "ok": True,
        "synced_to_tree_ui": True,
        "plan_title": label,
        "class": chosen_cls,
        "ascendancy": chosen_asc,
        "budget_points": budget_points,
        "spent_main_points": spent_main_final,
        "remaining_main_points": budget_points - spent_main_final,
        "spent_asc_points": spent_asc_final,
        "asc_budget": asc_budget,
        "included_targets": included,
        "deferred_targets": deferred,
        "asc_included": asc_included,
        "asc_deferred": asc_deferred,
        "unresolved_names": unresolved,
        "respec_diff_vs_my_character": {
            "my_current_main_nodes": len(my_main_ids),
            "kept_nodes_count": len(kept),
            "refund_nodes_count": len(to_refund),
            "add_nodes_count": len(to_add),
            "kept_notables": kept_notables[:15],
            "refund_notables": refund_notables[:15],
            "add_notables": add_notables[:15],
        } if my_main_ids else None,
        "notice": f"已按严格预算 {spent_main_final}/{budget_points} 点生成连通方案（升华 {spent_asc_final}/{asc_budget} 点），并已自动同步绘制到右侧天赋树画布！",
    }


def _fill_attr_choices_for_plan(
    node_ids: list[str],
    nodes_map: dict[str, Any],
    pob_attr_map: dict[str, str],
    mine_attr_map: dict[str, str],
) -> dict[str, str]:
    """为天赋方案中所有 +5 任意能力小点补齐具体属性(str/dex/int)：优先继承目标 PoB > 国服角色 > 按目标 BD 比例补齐，确保 0 残留「任何能力值」。"""
    out: dict[str, str] = {}
    cnt = {"str": 0, "dex": 0, "int": 0}
    for v in (pob_attr_map or mine_attr_map or {}).values():
        if v in cnt:
            cnt[v] += 1
    tot = sum(cnt.values())
    # 目标比例（若无参考则默认 50% str / 35% dex / 15% int）
    ratios = (
        {k: cnt[k] / tot for k in cnt}
        if tot > 0
        else {"str": 0.50, "dex": 0.35, "int": 0.15}
    )
    assigned_cnt = {"str": 0, "dex": 0, "int": 0}
    unassigned: list[str] = []

    for raw_id in node_ids:
        nid = str(raw_id)
        if nid in pob_attr_map:
            ak = pob_attr_map[nid]
            out[nid] = ak
            if ak in assigned_cnt:
                assigned_cnt[ak] += 1
            continue
        if nid in mine_attr_map:
            ak = mine_attr_map[nid]
            out[nid] = ak
            if ak in assigned_cnt:
                assigned_cnt[ak] += 1
            continue
        nd = nodes_map.get(nid) if isinstance(nodes_map, dict) else None
        if isinstance(nd, dict):
            s_list = nd.get("s") or nd.get("stats") or []
            if any("任何能力值" in str(x) or "任意能力" in str(x) or ("any" in str(x).lower() and "attribute" in str(x).lower()) for x in s_list):
                unassigned.append(nid)

    for nid in unassigned:
        cur_tot = sum(assigned_cnt.values()) + 1
        best_ak = max(("str", "dex", "int"), key=lambda k: ratios[k] * cur_tot - assigned_cnt[k])
        out[nid] = best_ak
        assigned_cnt[best_ak] += 1
    return out


def _extract_pob_attr_choices_from_xml(xml_text: str) -> dict[str, str]:
    """从 PoB2 XML <Tree><Spec><Overrides><AttributeOverride strNodes=... dexNodes=... intNodes=.../> 提取每个 +5 过路属性小点的真实选择。"""
    out: dict[str, str] = {}
    try:
        root = ET.fromstring(xml_text)
        ao = root.find(".//Tree/Spec/Overrides/AttributeOverride")
        if ao is not None:
            for ak, attr_name in (("str", "strNodes"), ("dex", "dexNodes"), ("int", "intNodes")):
                raw = str(ao.attrib.get(attr_name) or "")
                for nid in raw.split(","):
                    nid_s = nid.strip()
                    if nid_s:
                        out[nid_s] = ak
    except Exception:
        pass
    return out


def get_saved_tree_sync_payload() -> dict[str, Any]:
    """返回本地 AI 现阶段方案（ai_plan）、目标满级树（target）与我的国服角色树（mine），供前端一键同步/切换。"""
    base_dir = Path(__file__).resolve().parent
    ai_plan: dict[str, Any] | None = None
    target: dict[str, Any] | None = None
    mine: dict[str, Any] | None = None

    ap_file = base_dir / "last_ai_tree_plan.json"
    if ap_file.exists():
        try:
            d = json.loads(ap_file.read_text(encoding="utf-8"))
            if isinstance(d, dict) and d.get("node_ids"):
                ai_plan = d
        except Exception:
            pass

    ts_file = base_dir / "last_tree_sync.json"
    if ts_file.exists():
        try:
            d = json.loads(ts_file.read_text(encoding="utf-8"))
            if isinstance(d, dict) and d.get("node_ids"):
                target = d
        except Exception:
            pass
    if target is None:
        dbg_xml = base_dir / "last_pob_debug.xml"
        if dbg_xml.exists():
            try:
                root = ET.fromstring(dbg_xml.read_text(encoding="utf-8"))
                b_el = root.find("Build")
                spec = ws.spec(root)
                ids = [x.strip() for x in (spec.attrib.get("nodes") or "").split(",") if x.strip()] if spec is not None else []
                if ids:
                    cls_n = (b_el.attrib.get("className") or "") if b_el is not None else ""
                    asc_n = (b_el.attrib.get("ascendClassName") or "") if b_el is not None else ""
                    lvl_n = (b_el.attrib.get("level") or "") if b_el is not None else ""
                    target = {
                        "kind": "target",
                        "class_name": cls_n,
                        "ascendancy": asc_n,
                        "node_ids": ids,
                        "label": f"导入BD: {asc_n or cls_n or '?'} Lv.{lvl_n}",
                    }
            except Exception:
                pass

    my_file = base_dir / "my_cn_character.json"
    if my_file.exists():
        try:
            mc = character_data.current_or_file(my_file)
            ov = mc.get("overview") or {}
            pt = mc.get("passive_tree") or {}
            m_ids = [str(x) for x in (pt.get("node_ids") or []) if str(x).strip()]
            if m_ids:
                mine = {
                    "kind": "mine",
                    "class_name": str(ov.get("class") or ""),
                    "ascendancy": str(ov.get("class") or ""),
                    "node_ids": m_ids,
                    "asc_choices": list(pt.get("asc_choices") or []),
                    "attr_choices": dict(pt.get("attr_choices") or {}),
                    "label": f"我的国服号: {ov.get('name','?')} Lv.{ov.get('level','?')}",
                }
        except Exception:
            pass

    if target is not None and not target.get("wegame_target") and not target.get("asc_choices") and target.get("node_ids"):
        target["asc_choices"] = _extract_asc_choices(target["node_ids"])
    if ai_plan is not None and not ai_plan.get("asc_choices") and ai_plan.get("node_ids"):
        ai_plan["asc_choices"] = _extract_asc_choices(ai_plan["node_ids"])

    # 为 target / ai_plan / mine 自动补齐每个 +5 能力小点所选属性（力量/敏捷/智慧），任何视图都不再残留「任何能力值」
    pob_attr_map: dict[str, str] = {}
    dbg_xml_p = base_dir / "last_pob_debug.xml"
    if dbg_xml_p.exists():
        try:
            pob_attr_map = _extract_pob_attr_choices_from_xml(dbg_xml_p.read_text(encoding="utf-8", errors="replace"))
        except Exception:
            pass
    mine_attr_map = dict((mine or {}).get("attr_choices") or {})
    g_nodes = (_load_local_passive_graph() or {}).get("nodes") or {}
    if target is not None and target.get("node_ids"):
        t_ids = [str(x) for x in (target.get("node_ids") or [])]
        t_filled = {} if target.get("wegame_target") else _fill_attr_choices_for_plan(t_ids, g_nodes, pob_attr_map, mine_attr_map)
        t_filled.update({k: v for k, v in (target.get("attr_choices") or {}).items() if v in ("str", "dex", "int")})
        if t_filled:
            target["attr_choices"] = t_filled
    if ai_plan is not None and ai_plan.get("node_ids"):
        a_ids = [str(x) for x in (ai_plan.get("node_ids") or [])]
        filled = _fill_attr_choices_for_plan(a_ids, g_nodes, pob_attr_map, mine_attr_map)
        merged_a = dict(filled)
        merged_a.update({k: v for k, v in (ai_plan.get("attr_choices") or {}).items() if v in ("str", "dex", "int")})
        if merged_a:
            ai_plan["attr_choices"] = merged_a
    if mine is not None and mine.get("node_ids"):
        m_ids = [str(x) for x in (mine.get("node_ids") or [])]
        m_filled = _fill_attr_choices_for_plan(m_ids, g_nodes, mine_attr_map, pob_attr_map)
        m_filled.update({k: v for k, v in (mine.get("attr_choices") or {}).items() if v in ("str", "dex", "int")})
        if m_filled:
            mine["attr_choices"] = m_filled

    for obj in (ai_plan, target, mine):
        if isinstance(obj, dict):
            cls_hint = obj.get("class_name") or obj.get("ascendancy") or ""
            ov = get_class_switchable_overrides(cls_hint)
            if ov:
                obj["class_overrides"] = ov
    return {"ok": True, "ai_plan": ai_plan, "target": target, "mine": mine}


_P2F_EXT_BRIDGE_SCRIPT = r"""
<script id="p2f-ext-bridge">
(function(){
  if (window.__P2F_EXT_BRIDGE_INSTALLED) return;
  window.__P2F_EXT_BRIDGE_INSTALLED = true;
  let lastBoot = "";
  let lastId = 0;
  let lastPlanSeq = 0;

  function loadConsumed(bootId) {
    try {
      const savedBoot = localStorage.getItem("p2f_ext_boot_id") || "";
      if (savedBoot === bootId) {
        return parseInt(localStorage.getItem("p2f_ext_consumed_id") || "0", 10) || 0;
      }
      localStorage.setItem("p2f_ext_boot_id", bootId);
      localStorage.setItem("p2f_ext_consumed_id", "0");
      return 0;
    } catch (e) { return 0; }
  }

  function saveConsumed(bootId, id) {
    try {
      localStorage.setItem("p2f_ext_boot_id", bootId);
      localStorage.setItem("p2f_ext_consumed_id", String(id));
    } catch (e) {}
  }

  function showExtToast(msg) {
    let el = document.getElementById("p2f-ext-toast");
    if (!el) {
      el = document.createElement("div");
      el.id = "p2f-ext-toast";
      el.style.cssText = "pointer-events:none;position:fixed;top:16px;left:50%;transform:translateX(-50%);z-index:99999;"
        + "background:#1b2822;color:#7ee787;border:1px solid #2ea043;padding:10px 18px;border-radius:8px;"
        + "font-size:13px;font-weight:600;box-shadow:0 8px 24px rgba(0,0,0,0.45);transition:opacity .25s;";
      document.body.appendChild(el);
    }
    el.textContent = msg;
    el.style.opacity = "1";
    clearTimeout(el._t);
    el._t = setTimeout(() => { el.style.opacity = "0"; }, 4500);
  }

  function _matchName(hay, needle) {
    const h = String(hay || "").toLowerCase();
    const n = String(needle || "").trim().toLowerCase();
    if (!h || !n) return false;
    return h === n || h.includes(n) || n.includes(h);
  }

  function captureTreeNodeOrig(id) {
    window.__P2F_ORIG_NODE_PROPS = window.__P2F_ORIG_NODE_PROPS || {};
    const key = String(id);
    const nd = TREE.nodes[key];
    if (!nd) return null;
    if (!window.__P2F_ORIG_NODE_PROPS[key]) {
      window.__P2F_ORIG_NODE_PROPS[key] = { n: nd.n, s: Array.isArray(nd.s) ? [...nd.s] : [] };
    }
    return nd;
  }

  function applyAscChoicesOverlay(ascChoices) {
    for (const ch of (Array.isArray(ascChoices) ? ascChoices : [])) {
      const pid = String(ch.parent_id || "");
      const pnd = captureTreeNodeOrig(pid);
      if (!pnd) continue;
      const origN = window.__P2F_ORIG_NODE_PROPS[pid].n;
      pnd.n = `${origN} → [已选: ${ch.choice}]`;
      pnd.s = Array.isArray(ch.stats) && ch.stats.length ? [...ch.stats] : [`已选分支：${ch.choice}`];
    }
  }

  function applyAttrChoicesOverlay(attrChoices) {
    const attrCnMap = { str: "力量", dex: "敏捷", int: "智慧" };
    for (const [rawId, rawKey] of Object.entries(attrChoices || {})) {
      const aid = String(rawId);
      const acn = attrCnMap[String(rawKey || "").toLowerCase()];
      const and = TREE.nodes[aid];
      if (!and || !acn) continue;
      captureTreeNodeOrig(aid);
      and.n = `+5 ${acn}（能力小点）`;
      and.s = [`+5 ${acn}`];
    }
  }

  function shoppingSlotKey(slot) {
    const text = String(slot || "").replace(/[*`\s]+/g, "");
    const aliases = [
      ["主手", ["主手"]],
      ["副手", ["副手", "盾"]],
      ["项链", ["项链"]],
      ["胸甲", ["胸甲", "胸"]],
      ["头盔", ["头盔"]],
      ["鞋子", ["鞋子", "鞋", "靴"]],
      ["珠宝", ["珠宝"]],
      ["手套", ["手套"]],
      ["腰带", ["腰带", "腰"]],
      ["右戒", ["右戒"]],
      ["左戒", ["左戒"]],
    ];
    for (const [key, words] of aliases) {
      if (words.some(w => text.includes(w))) return key;
    }
    return "";
  }

  function shoppingItemCore(text) {
    let t = String(text || "");
    const m = t.match(/\*\*(.+?)\*\*/);
    if (m) t = m[1];
    t = t.split("·")[0];
    t = t.replace(/（[^）]*）|\([^)]*\)/g, "");
    return t.replace(/[\s*`]+/g, "").toLowerCase();
  }
  function shoppingPriceKey(text) {
    return String(text || "").replace(/[\s*`]+/g, "").toLowerCase();
  }

  function repairShoppingMarkdownRows(md, rows) {
    const byOrder = {}, bySlot = {};
    for (const row of (rows || [])) {
      if (row.order !== null && row.order !== undefined) byOrder[String(row.order)] = row;
      const sk = row.slot_key || shoppingSlotKey(row.slot || "");
      if (sk) (bySlot[sk] = bySlot[sk] || []).push(row);
    }
    // 同一部位现在有多行（主选 + 2~3 备选），绝不能按 slot 取最后一行覆盖所有行；
    // 主选按 #n，备选按「部位 + 装备名 + 价格」精确匹配，匹配不上就不改。
    const matchRow = (cells) => {
      if (cells && cells[0]) {
        const om = String(cells[0]).match(/#\s*(\d+)/);
        if (om && byOrder[om[1]]) return byOrder[om[1]];
      }
      if (!cells || cells.length < 2) return null;
      const sk = shoppingSlotKey(cells[1]);
      const cands = bySlot[sk] || [];
      if (!cands.length) return null;
      if (cands.length === 1) return cands[0];
      const ic = shoppingItemCore(cells[2] || "");
      const pk = shoppingPriceKey(cells[5] || "");
      const named = cands.filter(r => ic && (r.item_core || shoppingItemCore(r.item || "")) === ic);
      if (named.length) {
        if (pk) {
          const priced = named.filter(r => (r.price_key || shoppingPriceKey(r.price || "")) === pk);
          if (priced.length) return priced[0];
        }
        return named[0];
      }
      if (pk) {
        const priced = cands.filter(r => (r.price_key || shoppingPriceKey(r.price || "")) === pk);
        if (priced.length === 1) return priced[0];
      }
      return null;
    };
    let changed = false;
    const out = String(md || "").split("\n").map(line => {
      if (!/^\s*\|/.test(line)) return line;
      const cells = line.trim().replace(/^\|/, "").replace(/\|$/, "").split("|").map(c => c.trim());
      if (cells.length < 2) return line;
      const row = matchRow(cells);
      if (!row) return line;
      return line.replace(/\[([^\]]+)\]\((https?:\/\/[^)]+)\)/g, (m, label, url) => {
        let target = "";
        if (label.includes("精准直达")) target = row.exact || "";
        else if (label.includes("同类")) target = row.same || "";
        else if (label.includes("前往采购")) target = row.buy || "";
        if (target && target !== url) { changed = true; return `[${label}](${target})`; }
        return m;
      });
    }).join("\n");
    return { text: out, changed };
  }

  let __p2fShopRepairBusy = false;
  async function repairStoredShoppingLinks() {
    if (__p2fShopRepairBusy) return;
    __p2fShopRepairBusy = true;
    try {
      if (window.__P2F_SHOPPING_LINK_REPAIR_DONE) return;
      if (typeof conversations === "undefined" || !Array.isArray(conversations) || !conversations.length) return;
      const resp = await fetch("/api/ext_shopping_links", { cache: "no-store" }).then(x => x.json());
      const rows = resp && resp.ok && Array.isArray(resp.rows) ? resp.rows : [];
      if (!rows.length) return;
      let targetConv = null, targetMsg = null;
      // 只修复「最新一条含精准直达链接的助手消息」，避免把当前清单的链接套到旧对话上。
      for (const conv of conversations) {
        const msgs = Array.isArray(conv.messages) ? conv.messages : [];
        for (let i = msgs.length - 1; i >= 0; i--) {
          const msg = msgs[i];
          if (msg && msg.role === "assistant" && typeof msg.content === "string" && msg.content.includes("精准直达")) {
            targetConv = conv;
            targetMsg = msg;
            break;
          }
        }
        if (targetMsg) break;
      }
      if (!targetMsg) return;
      const fixed = repairShoppingMarkdownRows(targetMsg.content, rows);
      if (!fixed.changed) {
        window.__P2F_SHOPPING_LINK_REPAIR_DONE = true;
        return;
      }
      targetMsg.content = fixed.text;
      if (typeof saveConversations === "function") saveConversations();
      if (targetConv && typeof activeConvId !== "undefined" && targetConv.id === activeConvId && typeof renderActiveConvMessages === "function") {
        renderActiveConvMessages();
      }
      window.__P2F_SHOPPING_LINK_REPAIR_DONE = true;
    } catch (e) {} finally {
      __p2fShopRepairBusy = false;
    }
  }

  async function syncImportedPassiveTree(ts, openTreeTab) {
    try {
      if (!ts || !Array.isArray(ts.node_ids) || !ts.node_ids.length) return false;
      if (typeof ensureTreeLoaded !== "function" || typeof TREE === "undefined") return false;
      if (openTreeTab && typeof switchLeftTab === "function") switchLeftTab("tree");
      await ensureTreeLoaded();
      if (!TREE.loaded) { showExtToast("天赋树加载失败，请重试"); return false; }

      // 保存本次同步的多选分支 / +5 能力小点覆盖，供职业切换覆盖重置后重新叠加。
      const ascChoices = Array.isArray(ts.asc_choices) ? ts.asc_choices : [];
      const attrChoices = (ts.attr_choices && typeof ts.attr_choices === "object") ? ts.attr_choices : {};
      window.__P2F_LAST_ASC_CHOICES = ascChoices;
      window.__P2F_ATTR_CHOICES = attrChoices;

      // 1. 清除残留的旧 AI 局部路线与预览线，彻底杜绝新旧路线叠成乱线三角！
      if (typeof clearTreeAiPath === "function") {
        clearTreeAiPath();
      } else {
        TREE.aiNodes = new Set();
        TREE.aiEdges = new Set();
        TREE.aiLegs = [];
        TREE.aiCost = 0;
        TREE.previewNodes = new Set();
        TREE.previewEdges = new Set();
      }

      // 2. 自动定位基础职业与升华职业（支持英文/中文名模糊匹配 + 从升华节点反推）
      const idSet = new Set(ts.node_ids.map(x => String(x)));
      let inferredAsc = "";
      for (const id of idSet) {
        const nd = TREE.nodes[id];
        if (nd && nd.asc) { inferredAsc = nd.asc; break; }
      }
      const wantAsc = inferredAsc || ts.ascendancy || "";
      const wantCls = ts.class_name || "";

      let matchedGroup = null;
      let matchedAscName = "";
      for (const g of (TREE.classGroups || [])) {
        const ascHit = (g.ascendancies || []).find(a =>
          (wantAsc && _matchName(a.name, wantAsc))
        );
        if (ascHit) {
          matchedGroup = g;
          matchedAscName = ascHit.name;
          break;
        }
      }
      if (!matchedGroup && wantCls) {
        matchedGroup = (TREE.classGroups || []).find(g =>
          (g.names || []).some(nm => _matchName(nm, wantCls))
        ) || null;
      }

      if (matchedGroup && typeof setTreeClass === "function") {
        setTreeClass(matchedGroup.start, false);
      } else if (TREE.startId) {
        TREE.alloc = new Set([TREE.startId]);
        TREE.ascAlloc = new Set(TREE.ascStartId ? [TREE.ascStartId] : []);
      }

      if (matchedAscName && typeof setTreeAsc === "function") {
        setTreeAsc(matchedAscName, true);
      }

      // 3. 批量写入主天赋树与升华天赋节点，并自动应用 PoB2 1.0 职业专属切换节点（如决斗者 vs 佣兵的 30 个共享起点节点）+ 升华多选分支
      window.__P2F_ORIG_NODE_PROPS = window.__P2F_ORIG_NODE_PROPS || {};
      for (const [oid, orig] of Object.entries(window.__P2F_ORIG_NODE_PROPS)) {
        if (TREE.nodes[oid]) {
          TREE.nodes[oid].n = orig.n;
          TREE.nodes[oid].s = orig.s;
        }
      }
      // 3a. 职业专属切换节点（修复 poe2db 把决斗者起点区显示成佣兵「弹射/残酷无情/不痛不痒/投射物伤害」的问题！）
      let clsOverrides = (ts.class_overrides && typeof ts.class_overrides === "object") ? ts.class_overrides : null;
      if (!clsOverrides && (wantCls || wantAsc)) {
        try {
          const rOv = await fetch("/api/ext_class_overrides?class=" + encodeURIComponent(wantCls || wantAsc), { cache: "no-store" }).then(x => x.json());
          if (rOv && rOv.ok && rOv.overrides) clsOverrides = rOv.overrides;
        } catch (e) {}
      }
      if (clsOverrides) {
        for (const [cid, cv] of Object.entries(clsOverrides)) {
          const cnd = TREE.nodes[cid];
          if (!cnd || !cv || !cv.name) continue;
          if (!window.__P2F_ORIG_NODE_PROPS[cid]) {
            window.__P2F_ORIG_NODE_PROPS[cid] = { n: cnd.n, s: Array.isArray(cnd.s) ? [...cnd.s] : [] };
          }
          cnd.n = cv.name;
          if (Array.isArray(cv.stats) && cv.stats.length) cnd.s = [...cv.stats];
        }
      }
      // 3b. 升华多选分支覆盖（如 成长岁月→角斗士、防御架势→丰饶）
      applyAscChoicesOverlay(ascChoices);
      // 3c. +5 过路能力小点具体选择覆盖（力量 / 敏捷 / 智慧，同时更新鼠标悬停提示与右侧已激活加成汇总！）
      applyAttrChoicesOverlay(attrChoices);

      let mainAdded = 0, ascAdded = 0;
      const anointCandidates = [];
      for (const id of idSet) {
        const n = TREE.nodes[id];
        if (!n) continue;
        if (n.asc) {
          if (!TREE.ascKey || n.asc === TREE.ascKey) {
            if (!TREE.ascAlloc.has(id)) {
              TREE.ascAlloc.add(id);
              ascAdded++;
            }
          }
        } else if (n.sp) {
          if (n.a) anointCandidates.push(id);
        } else {
          if (!TREE.alloc.has(id)) {
            TREE.alloc.add(id);
            mainAdded++;
          }
        }
      }
      if (ts.anoint && TREE.nodes[ts.anoint]) TREE.anointId = String(ts.anoint);
      else if (anointCandidates.length === 1) {
        TREE.anointId = anointCandidates[0];
      }

      // 4. 刷新连通性、状态栏、本地缓存并自动聚焦缩放到已点天赋区域！
      if (typeof treeOnBuildChanged === "function") treeOnBuildChanged();
      renderAscChoicesCard(ascChoices);
      if (typeof treeFocusNodes === "function" && TREE.alloc.size > 1) {
        setTimeout(() => {
          try { treeFocusNodes([...TREE.alloc]); } catch (e) {}
        }, 80);
      }
      const spentMain = typeof treeSpent === "function" ? treeSpent("main") : mainAdded;
      const spentAsc = typeof treeSpent === "function" ? treeSpent("asc") : ascAdded;
      const msg = `🌳 已自动同步完整天赋树：${ts.label || matchedAscName || "导入构筑"}（主树 ${spentMain} 点 + 升华 ${spentAsc} 节点）`;
      if (typeof treeToast === "function") treeToast(msg);
      showExtToast(msg);
      return true;
    } catch (err) {
      console.warn("[P2F] syncImportedPassiveTree failed:", err);
      return false;
    }
  }

  window.p2fShowPurchaseTree = plan => syncImportedPassiveTree(plan, true);
  function renderAscChoicesCard(ascChoices) {
    try {
      window.__P2F_LAST_ASC_CHOICES = Array.isArray(ascChoices) ? ascChoices : [];
      if (typeof renderTreeSide === "function" && !renderTreeSide._p2fAscWrapped) {
        const origRender = renderTreeSide;
        window.renderTreeSide = function() {
          const r = origRender.apply(this, arguments);
          setTimeout(() => renderAscChoicesCard(window.__P2F_LAST_ASC_CHOICES || []), 0);
          return r;
        };
        window.renderTreeSide._p2fAscWrapped = true;
      }
      const body = document.querySelector("#tree-side .tree-side-body") || document.querySelector(".tree-side-body");
      if (!body) return;
      let box = document.getElementById("p2f-asc-choices-card");
      if (!ascChoices || !ascChoices.length) {
        if (box) box.remove();
        return;
      }
      if (!box) {
        box = document.createElement("div");
        box.id = "p2f-asc-choices-card";
        box.style.cssText = "background:#171c26;border:1px solid #d4a64a55;border-radius:8px;padding:8px 10px;margin-bottom:2px;";
      }
      // 放到构筑规划顶部（若 renderTreeSide 重绘过则重新置顶）
      if (box.parentElement !== body || body.firstElementChild !== box) {
        body.insertBefore(box, body.firstChild);
      }
      const esc = (s) => String(s || "").replace(/[&<>"]/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));
      box.innerHTML = `<div class="tree-sec-title" style="color:#f0bd63;margin-bottom:6px;"><span>👑 升华多选分支与技能选择</span><em>点击定位节点</em></div>`
        + ascChoices.map(ch => `
          <div data-pid="${esc(ch.parent_id)}" style="padding:5px 7px;margin-bottom:5px;border-radius:6px;background:#11151d;border:1px solid #262e3e;cursor:pointer;">
            <div style="font-size:11.5px;color:#9aa4b8;">${esc(ch.parent_name)}</div>
            <div style="font-size:12.5px;font-weight:700;color:#7ee787;margin-top:2px;">↳ ${esc(ch.choice)}</div>
            <div style="font-size:11px;color:#8cb4f5;margin-top:2px;line-height:1.45;">${(ch.stats || []).map(esc).join("<br/>")}</div>
          </div>
        `).join("");
      box.querySelectorAll("[data-pid]").forEach(el => {
        el.onclick = () => {
          const pid = el.getAttribute("data-pid");
          if (pid && typeof treeFocusNode === "function") treeFocusNode(pid);
        };
      });
    } catch (e) {}
  }

  function injectTreeSyncButtons() {
    const tb = document.querySelector(".tree-toolbar");
    if (!tb || document.getElementById("p2f-btn-sync-aiplan")) return;
    const mkBtn = (id, text, title, kind, accent) => {
      const b = document.createElement("button");
      b.id = id;
      b.className = "btn";
      b.textContent = text;
      b.title = title;
      b.style.cssText = accent || "border-color:#d4a64a66;color:#f0bd63;";
      b.onclick = async () => {
        try {
          const r = await fetch("/api/ext_tree_sync", { cache: "no-store" }).then(x => x.json());
          const ts = r && r[kind];
          if (!ts || !ts.node_ids || !ts.node_ids.length) {
            const emptyMsg = kind === "ai_plan"
              ? "AI 尚未生成现阶段限预算天赋方案（让 P2F 对比分析我的角色后会自动生成）"
              : (kind === "target" ? "暂无已导入的目标 BD 天赋树" : "暂无已同步的国服角色天赋节点");
            if (typeof treeToast === "function") treeToast(emptyMsg, true);
            return;
          }
          await syncImportedPassiveTree(ts, true);
        } catch (e) {}
      };
      return b;
    };
    tb.appendChild(mkBtn("p2f-btn-sync-aiplan", "✨ AI现阶段方案", "一键绘制专家按你当前等级/点数预算规划的现阶段可执行天赋树", "ai_plan", "border-color:#2ea04388;color:#7ee787;"));
    tb.appendChild(mkBtn("p2f-btn-sync-mine", "👤 我的国服树", "一键查看我的国服角色当前已点天赋树", "mine", "border-color:#38bdf866;color:#7dd3fc;"));
    tb.appendChild(mkBtn("p2f-btn-sync-target", "🎯 目标满级树", "一键参考导入的目标满级 BD 完整天赋树", "target", "border-color:#d4a64a66;color:#f0bd63;"));
  }

  function applyExtItem(item) {
    window.dispatchEvent(new Event("p2f-import"));
    const inp = document.getElementById("chat-input");
    if (!inp) return;
    try {
      if (item.new_chat && typeof createNewConversation === "function") {
        const hasMsgs = (typeof getActiveConv === "function" && getActiveConv() && (getActiveConv().messages || []).length > 0);
        if (hasMsgs) createNewConversation();
      }
    } catch (e) {}
    inp.value = item.prompt || "";
    if (item.self_plan || item.wegame_target || item.has_pob || item.tree_sync) window.bdPanel?.imported(inp.value);
    inp.dispatchEvent(new Event("input", { bubbles: true }));
    inp.focus();
    const extra = (item.has_pob ? "（前端数据+PoB天赋已融合）" : "（前端实时数据）");
    showExtToast(item.self_plan || item.wegame_target ? "已导入 " + item.summary : "已从浏览器扩展导入：" + (item.summary || "构筑") + " " + extra);
    if (!item.purchase_pending && item.tree_sync && item.tree_sync.node_ids && item.tree_sync.node_ids.length) {
      syncImportedPassiveTree(item.tree_sync, false);
    }
    if (item.auto_send && typeof sendChat === "function") {
      setTimeout(() => {
        try {
          const btn = document.getElementById("send-btn");
          if (btn && !btn.disabled) sendChat();
        } catch (e) {}
      }, 300);
    }
  }

  window.p2fApplyWeGameTarget = applyExtItem;

  async function pollInbox() {
    try {
      const resp = await fetch("/api/ext_inbox?after=" + lastId + "&after_plan=" + lastPlanSeq, { cache: "no-store" });
      if (!resp.ok) return;
      const data = await resp.json();
      if (!data || !data.ok) return;
      if (data.boot_id && data.boot_id !== lastBoot) {
        lastBoot = data.boot_id;
        lastId = loadConsumed(lastBoot);
        lastPlanSeq = parseInt(data.latest_plan_seq || "0", 10) || 0;
      }
      if (data.item && data.item.id > lastId) {
        lastId = data.item.id;
        saveConsumed(lastBoot, lastId);
        applyExtItem(data.item);
      }
      if (data.tree_plan && data.tree_plan.seq > lastPlanSeq) {
        lastPlanSeq = data.tree_plan.seq;
        const _planMain = Number(data.tree_plan.spent_main || 0);
        const _curMain = (typeof treeSpent === "function" && typeof TREE !== "undefined" && TREE.points && TREE.loaded) ? treeSpent("main") : 0;
        // 服务重启/页面刷新后，若本地恢复的旧树点数少于 AI 方案，自动同步当前 79 点方案；
        // 若本地树已有多点（例如手动调整），不强行覆盖。
        if (!_planMain || _curMain < _planMain) syncImportedPassiveTree(data.tree_plan, false);
      }
    } catch (e) {}
  }

  async function applyClassSwitchableOverridesForCurrentTree() {
    try {
      if (typeof TREE === "undefined" || !TREE.nodes || !TREE.classKey) return;
      const clsKey = String(TREE.classKey || TREE.ascKey || "");
      if (!clsKey) return;
      const rOv = await fetch("/api/ext_class_overrides?class=" + encodeURIComponent(clsKey), { cache: "no-store" }).then(x => x.json());
      if (!rOv || !rOv.ok || !rOv.overrides) return;
      window.__P2F_ORIG_NODE_PROPS = window.__P2F_ORIG_NODE_PROPS || {};
      for (const [oid, orig] of Object.entries(window.__P2F_ORIG_NODE_PROPS)) {
        if (TREE.nodes[oid] && !(rOv.overrides[oid])) {
          TREE.nodes[oid].n = orig.n;
          TREE.nodes[oid].s = orig.s;
        }
      }
      for (const [cid, cv] of Object.entries(rOv.overrides)) {
        const cnd = TREE.nodes[cid];
        if (!cnd || !cv || !cv.name) continue;
        if (!window.__P2F_ORIG_NODE_PROPS[cid]) {
          window.__P2F_ORIG_NODE_PROPS[cid] = { n: cnd.n, s: Array.isArray(cnd.s) ? [...cnd.s] : [] };
        }
        cnd.n = cv.name;
        if (Array.isArray(cv.stats) && cv.stats.length) cnd.s = [...cv.stats];
      }
      // 职业切换覆盖重置会把所有非职业覆盖节点还原为原始「Attribute(能力)」，
      // 必须在 40ms 回调结束后重新叠加多选分支与 +5 力量/敏捷/智慧，否则悬停提示和右侧汇总会退回「任何能力值」。
      applyAscChoicesOverlay(window.__P2F_LAST_ASC_CHOICES || []);
      applyAttrChoicesOverlay(window.__P2F_ATTR_CHOICES || {});
      if (typeof renderTreeSide === "function") renderTreeSide();
      if (typeof requestTreeRender === "function") requestTreeRender();
    } catch (e) {}
  }

  function hookClassSwitchableAutoApply() {
    if (typeof setTreeClass === "function" && !setTreeClass._p2fSwWrapped) {
      const origSet = setTreeClass;
      window.setTreeClass = function() {
        const r = origSet.apply(this, arguments);
        setTimeout(applyClassSwitchableOverridesForCurrentTree, 40);
        return r;
      };
      window.setTreeClass._p2fSwWrapped = true;
    }
    if (typeof ensureTreeLoaded === "function" && !ensureTreeLoaded._p2fSwWrapped) {
      const origEnsure = ensureTreeLoaded;
      window.ensureTreeLoaded = async function() {
        const r = await origEnsure.apply(this, arguments);
        setTimeout(applyClassSwitchableOverridesForCurrentTree, 40);
        return r;
      };
      window.ensureTreeLoaded._p2fSwWrapped = true;
    }
  }

  function _upgradeLinksHtml(html) {
    if (typeof html !== "string") return html;
    html = html.replace(/&lt;br\s*\/?&gt;/gi, "<br/>");
    return html.replace(/\[([^\]]+)\]\((https?:\/\/[^\s)<>"]+)\)/g, (_, label, rawUrl) => {
      const safeUrl = rawUrl.replace(/&amp;/g, "&");
      const isTrade = /poe\.game\.qq\.com\/trade/i.test(safeUrl);
      const style = isTrade
        ? "display:inline-flex;align-items:center;gap:3px;padding:3px 9px;border-radius:6px;background:rgba(212,166,74,0.16);border:1px solid rgba(212,166,74,0.55);color:#f0bd63;font-weight:700;text-decoration:none;white-space:nowrap;"
        : "color:#70c8ff;text-decoration:underline;";
      return `<a href="${safeUrl}" target="_blank" rel="noopener noreferrer" style="${style}">${label} ↗</a>`;
    });
  }

  function hookMarkdownLinks() {
    if (typeof renderMarkdown === "function" && !renderMarkdown._p2fLinkWrapped) {
      const origMd = renderMarkdown;
      window.renderMarkdown = function() {
        return _upgradeLinksHtml(origMd.apply(this, arguments));
      };
      window.renderMarkdown._p2fLinkWrapped = true;
    }
    // 顺手把页面刷新时已渲染的旧消息气泡里的 [文本](https://...) 也升级成可点击按钮
    document.querySelectorAll(".msg.assistant .bubble, .msg.assistant").forEach(el => {
      if (el.innerHTML && /\]\(https?:\/\//.test(el.innerHTML)) {
        el.innerHTML = _upgradeLinksHtml(el.innerHTML);
      }
    });
  }

  hookMarkdownLinks();
  setTimeout(() => { hookMarkdownLinks(); injectTreeSyncButtons(); hookClassSwitchableAutoApply(); applyClassSwitchableOverridesForCurrentTree(); pollInbox(); }, 350);
  // 修复 localStorage 里已存在的历史购物清单消息：长 ?q= 链接曾被模型多写一个 } 导致 JSON 失效。
  let __p2fShopRepairTries = 0;
  const __p2fShopRepairTimer = setInterval(() => {
    repairStoredShoppingLinks();
    if (window.__P2F_SHOPPING_LINK_REPAIR_DONE || ++__p2fShopRepairTries >= 8) clearInterval(__p2fShopRepairTimer);
  }, 800);
  setInterval(pollInbox, 1200);
})();
</script>
"""


def run_calc_pob_dps(
    source: str = "latest",
    custom_mods: str = "",
    main_skill_group: int | None = None,
    skill_name: str = "",
    db: Any = None,
) -> dict[str, Any]:
    """调用本地 PoB2 无头计算引擎计算真实 DPS / EHP / 蓝耗 / 攻速与 What-If 换装对比（自动修补 1.0 缺失武器与技能）。"""
    try:
        import p2f_pob_calc
    except Exception as e:
        return {"ok": False, "error": f"加载本地 PoB2 计算模块失败: {e}"}

    src = (source or "latest").strip()
    xml_text = ""
    patch_notes: list[str] = []
    try:
        if src.lower() in ("latest", "") and character_data.WG_TARGET.get() is not None:
            xml_text = character_data.TARGET.get()
            if not xml_text:
                return {"ok": False, "error": "当前 WeGame 目标无法重建 PoB，不能套用上次导入。"}
        elif src.lower() in ("latest", ""):
            dbg_dir = Path(__file__).resolve().parent
            dbg_xml = dbg_dir / "last_pob_debug.xml"
            if not dbg_xml.exists():
                return {"ok": False, "error": "本地尚无已导入的 PoB 角色记录，请先通过扩展或粘贴 PoB 码导入角色。"}
            xml_text = dbg_xml.read_text(encoding="utf-8")
            # 兜底：若 last_ext_import.json 里有尚未修补进 last_pob_debug.xml 的前端 1.0 武器/技能，自动原地修补！
            ext_json_p = dbg_dir / "last_ext_import.json"
            if ext_json_p.exists() and db is not None:
                try:
                    ext_pl = json.loads(ext_json_p.read_text(encoding="utf-8"))
                    fe_sgs = _parse_poeninja_skills_text(str(ext_pl.get("skills_text") or ""), str(ext_pl.get("page_text") or ""), db)
                    original = _parse_pob_xml(xml_text, db).get("skill_groups", [])
                    if len(fe_sgs) > len(original):
                        fe_sgs = _merge_frontend_skills(original, fe_sgs)
                    fe_uni = _match_unique_by_hints(db, ext_pl)
                    new_xml, patch_notes = p2f_pob_calc.patch_pob_xml_with_frontend(xml_text, fe_skill_groups=fe_sgs, fe_uniques=fe_uni)
                    if patch_notes:
                        xml_text = new_xml
                        dbg_xml.write_text(xml_text, encoding="utf-8")
                except Exception:
                    pass
        elif POB_URL_RE.search(src):
            pob_code = _fetch_remote_pob_raw(POB_URL_RE.search(src).group(0))
            xml_text = _decode_pob_code(pob_code)
        else:
            m = POB_CODE_RE.search(src)
            xml_text = _decode_pob_code(m.group(1) if m else src)
    except Exception as e:
        return {"ok": False, "error": f"解析待计算 PoB 数据失败: {e}"}

    if "<PathOfBuilding" not in xml_text:
        return {"ok": False, "error": "未检测到有效的 PoB XML 内容"}

    sg_idx = None
    if main_skill_group is not None:
        try:
            sg_idx = int(main_skill_group)
        except Exception:
            sg_idx = None
    res = p2f_pob_calc.calculate_pob_xml_isolated(
        xml_text,
        custom_mods=str(custom_mods or ""),
        main_skill_group=sg_idx,
        skill_name=str(skill_name or ""),
    )
    if patch_notes and isinstance(res, dict):
        res["auto_patched"] = patch_notes
    return res


def run_check_pob2_update(apply: bool = False) -> dict[str, Any]:
    try:
        import p2f_pob_calc
        return p2f_pob_calc.check_pob2_update(apply=bool(apply))
    except Exception as e:
        return {"ok": False, "error": f"PoB2 更新检查失败: {e}"}


def run_get_my_cn_character(db: Any, share_url: str = "", refresh: bool = True, section=None, index=None) -> dict[str, Any]:
    try:
        import p2f_wegame_importer as _wgi
        su = (share_url or "").strip()
        if section in character_data.SECTIONS and section.startswith("target_"):
            return character_data.target_section(section,index)
        pinned = character_data.ACTIVE.get()
        if pinned is not None and not su:
            res = pinned
        elif su and character_data.WG_TARGET.get() is not None:
            return {"ok": False, "error": "分析目标 BD 时不能重新绑定我的角色。"}
        elif su:
            res = _wgi.fetch_and_parse_wegame_character(su, db=db, save_as_mine=True)
        else:
            res = _wgi.load_saved_my_character(db=db, refresh=bool(refresh))
        if section:
            frame = res if pinned is res else (character_data.read(res.get("character_snapshot")) or res)
            return character_data.section(frame,section,index)
        if res.get("ok"):
            return {
                "ok": True,
                "overview": character_data.clean(res.get("overview")),
                "character_snapshot": res.get("character_snapshot"),
                "skill_groups": res.get("skill_groups"),
                "stats": res.get("stats"),
                "ingame_dps": res.get("ingame_dps"),
                "markdown": res.get("markdown") or _wgi.format_wegame_character_markdown(res),
                "refresh_warning": res.get("refresh_warning", ""),
            }
        return res
    except Exception as e:
        return {"ok": False, "error": f"读取国服角色失败: {e}"}


_POB2_AUTO_UPDATE_STARTED = False


def _start_pob2_auto_update_bg() -> None:
    """P2F 启动时后台静默检查 PoB2 官方 GitHub 新版，若发现新版自动执行 SHA-1 增量升级。"""
    global _POB2_AUTO_UPDATE_STARTED
    if _POB2_AUTO_UPDATE_STARTED:
        return
    _POB2_AUTO_UPDATE_STARTED = True

    def _job() -> None:
        time.sleep(3.0)
        try:
            import p2f_pob_calc
            chk = p2f_pob_calc.check_pob2_update(apply=False)
            if not chk.get("ok"):
                print(f"[PoB2引擎] 启动检查跳过: {chk.get('error')}", flush=True)
                return
            if chk.get("has_update"):
                print(
                    f"[PoB2引擎] 检测到新版本 v{chk.get('latest_version')}（当前 v{chk.get('local_version')}），正在后台自动增量更新…",
                    flush=True,
                )
                upd = p2f_pob_calc.check_pob2_update(apply=True)
                print(f"[PoB2引擎] {upd.get('message') or upd.get('error')}", flush=True)
            else:
                print(f"[PoB2引擎] 本地 v{chk.get('local_version')} 已是最新版（无头 DPS 引擎就绪）", flush=True)
        except Exception as e:
            try:
                print(f"[PoB2引擎] 后台更新检查异常: {e}", flush=True)
            except Exception:
                pass

    threading.Thread(target=_job, daemon=True).start()


def record_chat_audit(mode: str, user_messages: Any, result: Any) -> None:
    """将每轮 P2F 问答（含工具调用与多专家轨迹）安全落盘到本地 last_chat_audit.json / chat_audit_log.jsonl（已列入 .gitignore），便于随时复盘核查。"""
    if not isinstance(result, dict):
        return
    try:
        base_dir = Path(__file__).resolve().parent
        last_q = ""
        if isinstance(user_messages, list):
            for m in reversed(user_messages):
                if isinstance(m, dict) and m.get("role") == "user":
                    last_q = str(m.get("content") or "")
                    break
        rec = {
            "ts": time.strftime("%Y-%m-%d %H:%M:%S"),
            "mode": mode,
            "user_question": last_q[:4000],
            "reply": str(result.get("reply") or ""),
            "route_info": result.get("route_info"),
            "tool_trace": result.get("tool_trace") or [],
            "expert_trace": result.get("expert_trace") or [],
        }
        (base_dir / "last_chat_audit.json").write_text(json.dumps(rec, ensure_ascii=False, indent=2), encoding="utf-8")
        with (base_dir / "chat_audit_log.jsonl").open("a", encoding="utf-8") as f:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")
    except Exception:
        pass


def install_into_p2f() -> None:
    """将 import_build_code / calc_pob_dps / check_pob2_update 零侵入挂载到 P2F 的单 Agent 与 4 位多专家中。"""
    import agent_demo
    import multi_agent
    import web_ui

    # 1. 注入 agent_demo.TOOLS
    for t_name, t_schema in (
        (TOOL_NAME, TOOL_SCHEMA),
        (CALC_TOOL_NAME, CALC_TOOL_SCHEMA),
        (UPD_TOOL_NAME, UPD_TOOL_SCHEMA),
        (MY_CHAR_TOOL_NAME, MY_CHAR_TOOL_SCHEMA),
        (PLAN_TREE_TOOL_NAME, PLAN_TREE_TOOL_SCHEMA),
    ):
        if not any(t.get("function", {}).get("name") == t_name for t in agent_demo.TOOLS):
            agent_demo.TOOLS.append(t_schema)

    for tool in agent_demo.TOOLS:
        fn = tool.get("function", {})
        if fn.get("name") in ("search_passives", "shortest_passive_path"):
            fn["parameters"]["properties"]["class_name"] = {
                "type": "string", "description": "当前职业或升华，用于区分共享位置的不同天赋。默认使用目标 PoB 职业。"
            }

    # 2. 注入 multi_agent.TOOLS_BY_NAME 和所有专家工具集
    for t_name, t_schema in (
        (TOOL_NAME, TOOL_SCHEMA),
        (CALC_TOOL_NAME, CALC_TOOL_SCHEMA),
        (UPD_TOOL_NAME, UPD_TOOL_SCHEMA),
        (MY_CHAR_TOOL_NAME, MY_CHAR_TOOL_SCHEMA),
        (PLAN_TREE_TOOL_NAME, PLAN_TREE_TOOL_SCHEMA),
    ):
        multi_agent.TOOLS_BY_NAME[t_name] = t_schema
        for ek, meta in multi_agent.EXPERT_META.items():
            if t_name == PLAN_TREE_TOOL_NAME and ek != "passive":
                continue
            if t_name not in meta["tools"]:
                meta["tools"].append(t_name)

    # 3. 包装 dispatch_tool（兼容 agent_demo / multi_agent / web_ui 三处引用）
    if not getattr(agent_demo.dispatch_tool, "_p2f_pob_wrapped", False):
        orig_dispatch = agent_demo.dispatch_tool

        def wrapped_dispatch(db: Any, name: str, args: dict) -> str:
            a = args or {}
            if name in ("search_passives", "shortest_passive_path"):
                params = dict(a)
                return orig_dispatch(_passive_tool_view(db, params), name, params)
            if name == TOOL_NAME:
                res = run_import_build_code(db, str(a.get("source", "")))
                from p2f_build_profiles import from_build, hint
                reference = hint(from_build(res))
                if reference:
                    res = dict(res, build_reference=reference)
                return json.dumps(res, ensure_ascii=False)
            if name == CALC_TOOL_NAME:
                res = run_calc_pob_dps(
                    source=str(a.get("source", "latest")),
                    custom_mods=str(a.get("custom_mods", "")),
                    main_skill_group=a.get("main_skill_group"),
                    skill_name=str(a.get("skill_name", "")),
                    db=db,
                )
                return json.dumps(res, ensure_ascii=False)
            if name == UPD_TOOL_NAME:
                res = run_check_pob2_update(apply=bool(a.get("apply", False)))
                return json.dumps(res, ensure_ascii=False)
            if name == MY_CHAR_TOOL_NAME:
                res = run_get_my_cn_character(
                    db,
                    share_url=str(a.get("share_url", "")),
                    refresh=bool(a.get("refresh", True)),
                    section=a.get("section"), index=a.get("index"),
                )
                return json.dumps(res, ensure_ascii=False)
            if name == PLAN_TREE_TOOL_NAME:
                res = run_plan_passive_tree_for_budget(
                    priority_targets=list(a.get("priority_targets") or []),
                    budget_points=int(a.get("budget_points") or 0),
                    ascendancy_targets=a.get("ascendancy_targets"),
                    asc_budget=int(a.get("asc_budget") if a.get("asc_budget") is not None else 8),
                    class_name=str(a.get("class_name") or ""),
                    ascendancy=str(a.get("ascendancy") or ""),
                    fill_from_target_pob=bool(a.get("fill_from_target_pob", True)),
                    plan_title=str(a.get("plan_title") or ""),
                )
                return json.dumps(res, ensure_ascii=False)
            return orig_dispatch(db, name, args)

        wrapped_dispatch._p2f_pob_wrapped = True  # type: ignore[attr-defined]
        agent_demo.dispatch_tool = wrapped_dispatch
        multi_agent.dispatch_tool = wrapped_dispatch
        if hasattr(web_ui, "dispatch_tool"):
            web_ui.dispatch_tool = wrapped_dispatch

    # 4. 拦截单 Agent 与多专家的入口消息，在发给大模型前原地完整解码 PoB 分享码，彻底避免截断！
    if not getattr(web_ui.run_chat, "_p2f_pob_wrapped", False):
        orig_run_chat = web_ui.run_chat

        def wrapped_run_chat(user_messages: Any, *args: Any, **kwargs: Any):
            processed = preprocess_user_messages(web_ui.DB, user_messages)
            from p2f_bd import attach_import
            with character_data.reference_context(processed):
                return attach_import(orig_run_chat(processed, *args, **kwargs), processed)

        wrapped_run_chat._p2f_pob_wrapped = True  # type: ignore[attr-defined]
        web_ui.run_chat = wrapped_run_chat

    if not getattr(multi_agent.run_multi_agent, "_p2f_pob_wrapped", False):
        orig_run_multi = multi_agent.run_multi_agent

        def wrapped_run_multi(db: Any, user_messages: Any, *args: Any, **kwargs: Any):
            cb = kwargs.get("on_progress")
            processed = preprocess_user_messages(db, user_messages, on_progress=cb)
            from p2f_bd import attach_import
            return attach_import(orig_run_multi(db, processed, *args, **kwargs), processed)

        wrapped_run_multi._p2f_pob_wrapped = True  # type: ignore[attr-defined]
        multi_agent.run_multi_agent = wrapped_run_multi
        web_ui.run_multi_agent = wrapped_run_multi

    # 5. 在系统提示词末尾自动追加 PoB/忍者网导入使用指引
    if not getattr(agent_demo.build_system_prompt, "_p2f_pob_wrapped", False):
        orig_build_prompt = agent_demo.build_system_prompt

        def wrapped_build_prompt(*args: Any, **kwargs: Any) -> str:
            base = orig_build_prompt(*args, **kwargs)
            addon = (
                "\n\n【构筑导入、国服当前角色档案与本地 PoB2 无头算 DPS 工具】\n"
                "- **国服当前角色读取 (`get_my_cn_character`)**：系统已绑定用户的 WeGame 国服实时角色档案。当用户说「看看我当前角色」「我的号怎么提升」「对照我的号怎么往这套 BD 转型」「刷新我的国服角色」时，直接调用 `get_my_cn_character(refresh=true)` 拉取最新装备、技能连线、抗性与已点天赋，给出贴合当前进度与预算的精准优化建议！\n"
                "- 如果用户消息中已经包含「已由 P2F 后端完整解码的 PoB2 角色构筑档案」或「我的国服当前角色档案」，说明完整装备、技能连线和中文天赋已 100% 解码完毕，直接基于档案与本地中文图鉴深度拆解即可。\n"
                "- **本地 PoB2 数值与换装试算 (`calc_pob_dps`)**：当用户询问真实 DPS / 攻速 / 蓝耗 / 抗性 / 有效血池(EHP) / 最大承伤，或询问「换这件装备/加这几条词缀能提升多少」时，调用 `calc_pob_dps(source='latest', custom_mods='...')` 由本地 Path of Building (PoE2) 引擎实算精确前后对比数值！\n"
                "- **PoB2 版本检查与更新 (`check_pob2_update`)**：当用户询问 PoB2 版本或要求更新 PoB2 数据时调用。\n"
                "- 如果用户只发来了 poe.ninja 网址，先调用 import_build_code 解析网址中的核心组件，并提示使用浏览器扩展「P2F 构筑一键助手」一键提取全量前端+PoB数据。\n"
            )
            return base + addon

        wrapped_build_prompt._p2f_pob_wrapped = True  # type: ignore[attr-defined]
        agent_demo.build_system_prompt = wrapped_build_prompt
        if hasattr(web_ui, "build_system_prompt"):
            web_ui.build_system_prompt = wrapped_build_prompt

    # 6. 为 P2F Web 服务零侵入挂载浏览器扩展本地接收接口（/api/ext_ping, /api/ext_import, /api/ext_inbox）及前端自动填入桥接
    Handler = web_ui.Handler
    if not getattr(Handler, "_p2f_ext_wrapped", False):
        orig_do_get = Handler.do_GET
        orig_do_post = Handler.do_POST
        orig_do_options = getattr(Handler, "do_OPTIONS", None)

        def _send_cors_json(handler_self: Any, obj: dict, status: int = 200) -> None:
            body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
            handler_self.send_response(status)
            handler_self.send_header("Content-Type", "application/json; charset=utf-8")
            handler_self.send_header("Cache-Control", "no-store")
            handler_self.send_header("Access-Control-Allow-Origin", "*")
            handler_self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
            handler_self.send_header("Access-Control-Allow-Headers", "Content-Type")
            handler_self.send_header("Access-Control-Allow-Private-Network", "true")
            handler_self.send_header("Content-Length", str(len(body)))
            handler_self.end_headers()
            handler_self.wfile.write(body)

        def wrapped_do_options(handler_self: Any) -> None:
            if handler_self.path.startswith("/api/ext_"):
                handler_self.send_response(204)
                handler_self.send_header("Access-Control-Allow-Origin", "*")
                handler_self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
                handler_self.send_header("Access-Control-Allow-Headers", "Content-Type")
                handler_self.send_header("Access-Control-Allow-Private-Network", "true")
                handler_self.send_header("Content-Length", "0")
                handler_self.end_headers()
                return
            if callable(orig_do_options):
                orig_do_options(handler_self)
            else:
                handler_self.send_error(405)

        def wrapped_do_get(handler_self: Any) -> None:
            global _EXT_LATEST, _EXT_SEQ
            path_only = handler_self.path.split("?", 1)[0]
            if path_only == "/api/ext_ping":
                _send_cors_json(handler_self, {"ok": True, "service": "poe2-foundry", "boot_id": _EXT_BOOT_ID})
                return
            if path_only == "/api/ext_tree_sync":
                _send_cors_json(handler_self, get_saved_tree_sync_payload())
                return
            if path_only == "/api/ext_shopping_links":
                try:
                    import p2f_shopping_list as _sl_links
                    _send_cors_json(handler_self, _sl_links.get_last_shopping_links_payload())
                except Exception as e:
                    _send_cors_json(handler_self, {"ok": False, "error": str(e)}, 500)
                return
            if path_only == "/api/ext_class_overrides":
                qs = urllib.parse.parse_qs(urllib.parse.urlparse(handler_self.path).query)
                cls_q = (qs.get("class", [""])[0] or "").strip()
                _send_cors_json(handler_self, {"ok": True, "class": cls_q, "overrides": get_class_switchable_overrides(cls_q)})
                return
            if path_only == "/api/ext_last_chat":
                audit_p = Path(__file__).resolve().parent / "last_chat_audit.json"
                if audit_p.exists():
                    try:
                        _send_cors_json(handler_self, {"ok": True, "audit": json.loads(audit_p.read_text(encoding="utf-8"))})
                        return
                    except Exception as e:
                        _send_cors_json(handler_self, {"ok": False, "error": str(e)}, 500)
                        return
                _send_cors_json(handler_self, {"ok": True, "audit": None, "message": "尚无已记录的会话"})
                return
            if path_only == "/api/ext_inbox":
                qs = urllib.parse.parse_qs(urllib.parse.urlparse(handler_self.path).query)
                try:
                    after_id = int((qs.get("after", ["0"])[0] or "0").strip())
                except ValueError:
                    after_id = 0
                try:
                    after_plan = int((qs.get("after_plan", ["0"])[0] or "0").strip())
                except ValueError:
                    after_plan = 0
                _hydrate_saved_tree_plan_for_inbox()
                with _EXT_LOCK:
                    item = _EXT_LATEST if (_EXT_LATEST and _EXT_LATEST.get("id", 0) > after_id) else None
                    latest_id = _EXT_SEQ
                    tree_plan = _EXT_TREE_PLAN_LATEST if (_EXT_TREE_PLAN_LATEST and _EXT_TREE_PLAN_LATEST.get("seq", 0) > after_plan) else None
                    latest_plan_seq = _EXT_TREE_PLAN_SEQ
                _send_cors_json(handler_self, {
                    "ok": True,
                    "boot_id": _EXT_BOOT_ID,
                    "latest_id": latest_id,
                    "item": item,
                    "latest_plan_seq": latest_plan_seq,
                    "tree_plan": tree_plan,
                })
                return
            if path_only in ("/", "/index.html"):
                try:
                    html_txt = web_ui.HTML_PATH.read_text(encoding="utf-8")
                    if "</body>" in html_txt:
                        html_txt = html_txt.replace("</body>", _P2F_EXT_BRIDGE_SCRIPT + "\n</body>", 1)
                    else:
                        html_txt = html_txt + _P2F_EXT_BRIDGE_SCRIPT
                    handler_self._send_body(html_txt.encode("utf-8"), "text/html; charset=utf-8")
                    return
                except Exception:
                    pass
            return orig_do_get(handler_self)

        def wrapped_do_post(handler_self: Any) -> None:
            global _EXT_LATEST, _EXT_SEQ
            path_only = handler_self.path.split("?", 1)[0]
            if path_only == "/api/trade_settings":
                headers = handler_self.headers
                host = headers.get("Host", "")
                if (headers.get("X-P2F-Panel") != "1" or headers.get("Origin") not in ("http://" + host, "https://" + host)
                        or not re.fullmatch(r"(?:localhost|127\.0\.0\.1|\[::1\])(?::[0-9]+)?", host, re.I)):
                    handler_self._send_json({"ok": False, "error": "请从本机设置中心操作。"}, 403)
                    return
                try:
                    import p2f_trade_settings
                    handler_self._send_json(p2f_trade_settings.configure(handler_self._read_json()))
                except Exception:
                    handler_self._send_json({"ok": False, "error": "请检查赛季、含 POESESSID 的单行 Cookie 和本地配置文件。"}, 400)
                return
            if path_only in ("/api/wegame_target","/api/wegame_mine") and handler_self.headers.get("X-P2F-Panel") == "1":
                try:
                    payload = handler_self._read_json()
                    if path_only == "/api/wegame_mine":
                        handler_self._send_json(panel_character(web_ui.DB, payload))
                        return
                    item = import_with_settings(web_ui.DB, payload, direct=True)
                    handler_self._send_json({"ok": True, "item": item})
                except Exception as exc:
                    handler_self._send_json({"ok": False, "error": str(exc)}, 400)
                return
            if path_only in ("/api/ext_import", "/api/ext_wegame_target"):
                try:
                    payload = handler_self._read_json()
                    if path_only == "/api/ext_wegame_target":
                        payload["wegame_mode"] = "target"
                    res = import_with_settings(web_ui.DB, payload)
                    with _EXT_LOCK:
                        _EXT_SEQ += 1
                        item = {"id": _EXT_SEQ, "ts": time.time(), **res}
                        _EXT_LATEST = item
                    try:
                        print(
                            f"[扩展导入] #{item['id']} {item['summary']} | 暗金:{item['matched_uniques']} 技能:{item['matched_skills']} PoB:{item['has_pob']}",
                            flush=True,
                        )
                    except Exception:
                        pass
                    _send_cors_json(handler_self, {
                        "ok": True,
                        "id": item["id"],
                        "summary": item["summary"],
                        "has_pob": item["has_pob"],
                        "ninja_snapshot": item.get("ninja_snapshot"),
                        "matched_uniques": item["matched_uniques"],
                        "matched_skills": item["matched_skills"],
                    })
                except Exception as e:
                    _send_cors_json(handler_self, {"ok": False, "error": str(e)}, 500)
                return
            return orig_do_post(handler_self)

        orig_log_msg = Handler.log_message

        def wrapped_log_message(handler_self: Any, fmt: str, *args: Any) -> None:
            try:
                msg = fmt % args
                if "/api/ext_inbox" in msg:
                    return
            except Exception:
                pass
            return orig_log_msg(handler_self, fmt, *args)

        Handler.log_message = wrapped_log_message
        Handler.do_OPTIONS = wrapped_do_options
        Handler.do_GET = wrapped_do_get
        Handler.do_POST = wrapped_do_post
        Handler._p2f_ext_wrapped = True

    # 7. 后台静默检查并自动增量更新本地 PoB2 引擎
    if os.environ.get("P2F_CODEX") != "1":
        _start_pob2_auto_update_bg()
