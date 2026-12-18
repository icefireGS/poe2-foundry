#!/usr/bin/env python3
"""
P2F 零侵入扩展插件：目标 Build 市集购物清单 + 预估造价 + 一键直达国服 1.0 市集采购链接（零第三方依赖）
- 读取国服官方 Trade2 词缀库 (stats.json) 与物品库 (items.json)
- 支持两种采购链接生成：
  1) 若已配置国服市集 Cookie：实时限速查询 poe.game.qq.com/api/trade2，产出真实短链接 + 实时国服市场价（E/D）+ 在线挂单数
  2) 若未配置 Cookie 或查询受限：自动生成国服市集官方 ?q=<JSON> 零登录直达采购链接（点击即自动填入全部词缀筛选开搜），并联动 P2V 数学模型估算单价与总造价
- 自动对比用户已绑定的国服角色（my_cn_character.json）：标注「✅ 已拥有/达标」与「🔴 急需采购」，分别给出全套造价与还需追加预算
"""
from __future__ import annotations
import p2f_purchase_evidence as evidence
import p2f_weapon_sets as ws
import p2f_purchase_goals as goals
import p2f_global_needs as needs
import p2f_swap_roles as roles

import json
import math
import re
import p2f_affixes as affixes
import p2f_character_snapshot as character_data
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

P2F_ROOT = Path(__file__).resolve().parent
from p2f_paths import P2V_ROOT
from p2f_paths import APPRAISER_ROOT, LOCAL, TRADE_CACHE, trade_data
MY_CHAR_PATH = P2F_ROOT / "my_cn_character.json"
LAST_SHOPPING_MD_PATH = P2F_ROOT / "last_shopping_list.md"

_SHOPPING_LOCK = threading.Lock()
_LAST_SHOPPING_CAPTURE: dict[str, Any] = {"ts": 0.0, "markdown": ""}
# PoE2 1.0 主线任务永久提供的额外咒符位（与腰带本体「具有 N 个咒符位」叠加计算）
PERMANENT_CHARM_SLOTS = 1
_WISDOM_OF_MAJI_NODE_ID = "42253"


def _is_bonded_mod_text(text: str) -> bool:
    """符文/魔偶的羁绊（Bonded）词缀仅在萨满「圣贤智慧」等显式效果下生效。"""
    return bool(re.search(r"羁绊|Bonded\s*:", str(text or ""), re.I))


def _character_has_wisdom_of_the_maji(raw: dict[str, Any]) -> bool:
    pt = raw.get("passive_tree") or {}
    ids = {str(x) for x in (pt.get("node_ids") or [])}
    if _WISDOM_OF_MAJI_NODE_ID in ids:
        return True
    for n in pt.get("ascendancy_nodes") or []:
        nm = str(n.get("name") or "")
        if "Wisdom of the Maji" in nm or "圣贤智慧" in nm:
            return True
    return False

SHOPPING_TOOL_NAME = "generate_build_shopping_list"

SHOPPING_TOOL_SCHEMA: dict[str, Any] = {
    "type": "function",
    "function": {
        "name": SHOPPING_TOOL_NAME,
        "description": (
            "为目标《流放之路2》构筑（Build）生成【国服 1.0 市集购物清单 + 预估造价 + 一键直达采购链接 + 满抗/等级/属性穿戴达标与符文天赋动态调平方案】。"
            "自动读取用户国服当前角色（等级、力量/敏捷/智慧、火冰电混四抗、16件在穿装备），"
            "逐件校验需求等级与三维门槛、核算换装后全身四抗总账，并自动输出最省钱的【符文插槽补抗 + PoE2 天赋 +5 属性过路小点动态切换 + 采购词缀自动微调】方案！"
            "当用户询问「这套BD要多少钱」「给个市集购物清单」「帮我配齐满抗能穿的装备」「怎么买齐这套装备」或输出完整 BD 搭建方案时必须调用！"
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "optimization_goal": goals.GOAL_PARAM,
                "expert_goal": goals.EXPERT_PARAM,
                "global_requirements": needs.PARAM,
                "swap_roles": roles.PARAM,
                "buy_slots": {"type":"array","items":{"type":"string"},"description":"仅购买部位。可选主手武器、副手、武器组2主手、武器组2副手、武器组3主手、武器组3副手、头盔、胸甲、手套、鞋子、项链、左戒、右戒、腰带、珠宝。"},
                "build_name": {
                    "type": "string",
                    "description": "目标 BD 名称（如 '万兵之主 欧罗剔骨点燃闪打'）",
                },
                "budget_tier": {
                    "type": "string",
                    "enum": ["starter", "mid", "endgame"],
                    "description": "预算档位：starter=开荒性价比 / mid=中配进阶(默认) / endgame=毕业顶配",
                },
                "use_latest_build": {
                    "type": "boolean",
                    "description": "若未手动传 items，是否自动从最近导入的 PoB/poe.ninja 构筑提取全身装备生成清单（默认 true）",
                },
                "compare_my_character": {
                    "type": "boolean",
                    "description": "是否对照用户已绑定的国服角色做满抗/等级/三维约束校验与动态调平（默认 true）",
                },
                "enforce_wearable_now": {
                    "type": "boolean",
                    "description": "是否强制在稀有装市集筛选链接中加入「需求等级 ≤ 当前角色等级」（开荒过渡立刻能穿时传 true）",
                },
                "extra_attr_reqs": {
                    "type": "object",
                    "description": "可选：目标核心技能宝石额外要求的最低三维，如 {'str': 110, 'dex': 85, 'int': 60}",
                    "properties": {
                        "str": {"type": "integer"},
                        "dex": {"type": "integer"},
                        "int": {"type": "integer"},
                    },
                },
                "live_search": {
                    "type": "boolean",
                    "description": "当配置了国服 Cookie 时是否联机查实时市场价与短链（默认 true，无 Cookie 自动降级为 ?q= 直达链接 + P2V 估价）",
                },
                "items": {
                    "type": "array",
                    "description": "可选：由专家按目标 BD 定制的采购条目列表（传入时优先使用此列表，适合任意全新构筑方案）",
                    "items": {
                        "type": "object",
                        "properties": {
                            "slot": {"type": "string", "description": "部位名：主手武器/副手/头盔/胸甲/手套/鞋子/项链/左戒/右戒/腰带/珠宝/技能宝石"},
                            "priority": {"type": "string", "description": "优先级：P0核心必买 / P1高优先 / P2进阶补强"},
                            "rarity": {"type": "string", "enum": ["unique", "rare", "gem", "currency"], "description": "物品类型"},
                            "name": {"type": "string", "description": "暗金名（中/英文均可）或装备目标简称"},
                            "base_type": {"type": "string", "description": "可选：推荐基底名（如 君威长剑 / 丝绸便鞋 / 太阳护身符）"},
                            "mods": {
                                "type": "array",
                                "items": {"type": "string"},
                                "description": "稀有装/珠宝核心需求词缀与目标数值（如 ['移动速度提高 30%', '+100 最大生命', '火焰抗性 +35%']）",
                            },
                            "note": {"type": "string", "description": "采购要点或替代思路"},
                        },
                        "required": ["slot", "name"],
                    },
                },
            },
        },
    },
}

# 部位名 -> 国服 Trade2 category 与 P2V 槽位组映射
SLOT_MAP: list[tuple[tuple[str, ...], str, str, str]] = [
    (("主手", "武器", "剑", "弓", "弩", "法杖", "权杖", "长杖", "锤", "斧", "矛", "weapon", "bow", "sword", "wand", "mace"), "weapon", "weapon_attack", "主手武器"),
    (("箭袋", "quiver"), "armour.quiver", "quiver", "副手"),
    (("盾", "副手", "法器", "offhand", "shield", "focus", "buckler"), "armour", "armour", "副手"),
    (("头", "盔", "helm", "helmet"), "armour.helmet", "armour", "头盔"),
    (("胸", "甲", "衣", "body", "chest"), "armour.chest", "armour", "胸甲"),
    (("手", "gloves", "glove"), "armour.gloves", "armour", "手套"),
    (("鞋", "靴", "boots", "boot"), "armour.boots", "boots", "鞋子"),
    (("项链", "护身符", "amulet"), "accessory.amulet", "amulet", "项链"),
    (("腰带", "belt"), "accessory.belt", "belt", "腰带"),
    (("右戒", "右戒指", "ring2"), "accessory.ring", "ring", "右戒"),
    (("左戒", "左戒指", "戒指", "ring"), "accessory.ring", "ring", "左戒"),
    (("珠宝", "jewel"), "jewel", "jewel", "珠宝"),
]

# 常用中文/英文构筑词缀 -> 规范搜索关键词（优先精准匹配 stats.json）
COMMON_STAT_HINTS: list[tuple[re.Pattern[str], list[str]]] = [
    (re.compile(r"移动速度|movement speed", re.I), ["移动速度提高 #%"]),
    (re.compile(r"最大生命|生命上限|maximum life", re.I), ["+# 最大生命"]),
    (re.compile(r"最大能量护盾|能量护盾上限|maximum energy shield", re.I), ["+# 最大能量护盾"]),
    (re.compile(r"能量护盾提高|increased.*energy shield", re.I), ["能量护盾提高 #%"]),
    (re.compile(r"护甲提高|increased armour", re.I), ["护甲提高 #%"]),
    (re.compile(r"闪避.*提高|increased evasion", re.I), ["闪避值提高 #%"]),
    (re.compile(r"精魂|spirit", re.I), ["+# 精魂"]),
    (re.compile(r"所有元素抗性|全元素抗性|all elemental resistances", re.I), ["+#% 所有元素抗性"]),
    (re.compile(r"火焰抗性|fire resistance", re.I), ["+#% 火焰抗性"]),
    (re.compile(r"冰霜抗性|cold resistance", re.I), ["+#% 冰霜抗性"]),
    (re.compile(r"闪电抗性|lightning resistance", re.I), ["+#% 闪电抗性"]),
    (re.compile(r"混沌抗性|chaos resistance", re.I), ["+#% 混沌抗性"]),
    (re.compile(r"所有近战技能等级|level of all melee skills", re.I), ["所有近战技能等级 #", "所有近战技能的等级 +#"]),
    (re.compile(r"所有法术技能等级|level of all spell skills", re.I), ["所有法术技能等级 #", "所有法术技能的等级 +#"]),
    (re.compile(r"所有投射物技能等级|level of all projectile skills", re.I), ["所有投射物技能等级 #", "所有投射物技能的等级 +#"]),
    (re.compile(r"所有技能等级|level of all skills", re.I), ["所有技能等级 #", "所有技能的等级 +#"]),
    (re.compile(r"附加.*火焰伤害|adds.*fire damage", re.I), ["攻击附加 ## 基础火焰伤害"]),
    (re.compile(r"附加.*冰霜伤害|adds.*cold damage", re.I), ["攻击附加 ## 基础冰霜伤害"]),
    (re.compile(r"附加.*闪电伤害|adds.*lightning damage", re.I), ["攻击附加 ## 基础闪电伤害"]),
    (re.compile(r"附加.*物理伤害|adds.*physical damage", re.I), ["攻击附加 ## 物理伤害"]),
    (re.compile(r"火焰伤害提高|increased fire damage", re.I), ["火焰伤害提高 #%"]),
    (re.compile(r"冰霜伤害提高|increased cold damage", re.I), ["冰霜伤害提高 #%"]),
    (re.compile(r"闪电伤害提高|increased lightning damage", re.I), ["闪电伤害提高 #%"]),
    (re.compile(r"混沌伤害提高|increased chaos damage", re.I), ["混沌伤害提高 #%"]),
    (re.compile(r"近战伤害提高|increased melee damage", re.I), ["近战伤害提高 #%"]),
    (re.compile(r"物理伤害提高|increased physical damage", re.I), ["物理伤害提高 #%"]),
    (re.compile(r"攻击速度提高|increased attack speed", re.I), ["攻击速度提高 #%"]),
    (re.compile(r"施法速度提高|increased cast speed", re.I), ["施法速度提高 #%"]),
    (re.compile(r"暴击率提高|critical.*chance", re.I), ["暴击率提高 #%"]),
    (re.compile(r"暴击伤害加成|critical.*bonus|critical.*multiplier", re.I), ["+#% 暴击伤害加成"]),
    (re.compile(r"法术伤害提高|increased spell damage", re.I), ["法术伤害提高 #%"]),
    (re.compile(r"攻击.*元素伤害|increased elemental damage with attack", re.I), ["攻击技能的元素伤害提高 #%"]),
    (re.compile(r"元素伤害提高|increased elemental damage", re.I), ["元素伤害提高 #%"]),
    (re.compile(r"攻击伤害提高|increased attack damage", re.I), ["攻击伤害提高 #%"]),
    (re.compile(r"剑.*伤害|damage with swords", re.I), ["剑类伤害提高 #%"]),
    (re.compile(r"击败.*回复.*生命|recover.*life on kill", re.I), ["当敌人在你的在场范围内被击败时，回复你生命上限的 #%"]),
    (re.compile(r"生命偷取量|amount of life leeched", re.I), ["生命偷取量提高 #%"]),
    (re.compile(r"易燃|点燃幅度|ignite.*magnitude|flammability", re.I), ["易燃强度提高 #%"]),
    (re.compile(r"护甲.*作用于.*元素|armour.*applies.*elemental", re.I), ["#% 的护甲同样作用于元素伤害"]),
    (re.compile(r"击败.*获得.*魔力|mana on kill", re.I), ["每击败一名敌人获得 # 点魔力"]),
    (re.compile(r"(?:咒符|护符)(?:栏|位)|charm slot", re.I), ["具有 # 个咒符栏", "咒符栏 #"]),
    (re.compile(r"命中值|accuracy rating", re.I), ["# 命中值", "命中值提高 #%"]),
    (re.compile(r"格挡几率|block chance", re.I), ["格挡几率提高 #%", "格挡几率 #"]),
    (re.compile(r"全属性|所有属性|all attributes", re.I), ["+# 全属性"]),
    (re.compile(r"力量|to strength", re.I), ["+# 力量"]),
    (re.compile(r"敏捷|to dexterity", re.I), ["+# 敏捷"]),
    (re.compile(r"智慧|to intelligence", re.I), ["+# 智慧"]),
    (re.compile(r"魔力上限|最大魔力|maximum mana", re.I), ["+# 最大魔力"]),
    (re.compile(r"物品稀有度|rarity of items", re.I), ["找到的物品稀有度提高 #%"]),
]

_CACHE_STATS: dict[str, str] | None = None
_CACHE_ITEMS: dict[str, dict[str, Any]] | None = None
_CACHE_REQS: dict[str, dict[str, Any]] | None = None
_P2V_SCORER: Any = None


def _parse_req_str(req_text: str, lvl: Any = None, r_str: Any = None, r_dex: Any = None, r_int: Any = None) -> dict[str, int]:
    out = {
        "req_level": int(lvl) if lvl else 0,
        "req_str": int(r_str) if r_str else 0,
        "req_dex": int(r_dex) if r_dex else 0,
        "req_int": int(r_int) if r_int else 0,
    }
    t = str(req_text or "")
    if t:
        if not out["req_level"]:
            m = re.search(r"(?:等级|Level)\s*[:：]?\s*(\d+)", t, re.I)
            if m: out["req_level"] = int(m.group(1))
        if not out["req_str"]:
            m = re.search(r"(\d+)\s*(?:力量|Str)", t, re.I) or re.search(r"(?:力量|Str)\s*[:：]?\s*(\d+)", t, re.I)
            if m: out["req_str"] = int(m.group(1))
        if not out["req_dex"]:
            m = re.search(r"(\d+)\s*(?:敏捷|Dex)", t, re.I) or re.search(r"(?:敏捷|Dex)\s*[:：]?\s*(\d+)", t, re.I)
            if m: out["req_dex"] = int(m.group(1))
        if not out["req_int"]:
            m = re.search(r"(\d+)\s*(?:智慧|Int)", t, re.I) or re.search(r"(?:智慧|Int)\s*[:：]?\s*(\d+)", t, re.I)
            if m: out["req_int"] = int(m.group(1))
    return out


def _load_requirements_index() -> dict[str, dict[str, Any]]:
    """索引全部 1,827 底材与 456 暗金的等级、力量、敏捷、智慧需求以及暗金自带词缀。"""
    global _CACHE_REQS
    if _CACHE_REQS is not None:
        return _CACHE_REQS
    idx: dict[str, dict[str, Any]] = {}
    bp = P2F_ROOT / "output" / "bases" / "poe2_bases.jsonl"
    if bp.exists():
        try:
            for ln in bp.read_text(encoding="utf-8").splitlines():
                if not ln.strip(): continue
                b = json.loads(ln)
                req = _parse_req_str(b.get("requirements", ""), b.get("req_level"), b.get("req_str"), b.get("req_dex"), b.get("req_int"))
                b_impls = list(b.get("implicits") or b.get("implicit_mods") or [])
                rec = {**req, "mods": b_impls, "base_type": str(b.get("name") or "")}
                for k in (b.get("name"), b.get("name_en")):
                    if k: idx[str(k).strip().lower()] = rec
        except Exception:
            pass
    up = P2F_ROOT / "output" / "uniques" / "poe2_uniques.jsonl"
    if up.exists():
        try:
            for ln in up.read_text(encoding="utf-8").splitlines():
                if not ln.strip(): continue
                u = json.loads(ln)
                req = _parse_req_str(u.get("requirements", ""), u.get("req_level"))
                bt = str(u.get("base_type") or "")
                # 若暗金自身缺需求字段，回退查底材需求
                if bt and bt.lower() in idx:
                    breq = idx[bt.lower()]
                    for rk in ("req_level", "req_str", "req_dex", "req_int"):
                        if not req[rk]:
                            req[rk] = breq[rk]
                u_mods = list(u.get("implicit_mods") or []) + list(u.get("explicit_mods") or u.get("mods") or [])
                rec = {**req, "mods": u_mods, "base_type": bt}
                for k in (u.get("name"), u.get("english_name"), u.get("name_en")):
                    if k: idx[str(k).strip().lower()] = rec
        except Exception:
            pass
    _CACHE_REQS = idx
    return idx


def _parse_mods_res_and_attrs(mods: list[str], ids=None) -> dict[str, float]:
    """从一组中/英文装备词缀提取火/冰/电/混抗性与力/敏/智属性加成。"""
    acc = {"fire": 0.0, "cold": 0.0, "light": 0.0, "chaos": 0.0, "str": 0.0, "dex": 0.0, "int": 0.0}
    for record in affixes.records(mods, ids):
        for key, value in record.stats:
            acc[key] += value
    return acc


def _load_my_character_full(db: Any = None, max_age_sec: int = 120) -> dict[str, Any]:
    """加载已绑定的国服角色完整状态；若本地缓存超过 max_age_sec(默认2分钟)，自动先实时从 WeGame 刷新最新等级/抗性/装备！"""
    pinned = character_data.ACTIVE.get()
    if pinned is not None and not pinned.get("ok"):
        return {}
    if pinned is None and not MY_CHAR_PATH.exists():
        return {}
    try:
        if pinned is None and time.time() - MY_CHAR_PATH.stat().st_mtime >= max_age_sec:
            try:
                import p2f_wegame_importer as _wgi
                _wgi.load_saved_my_character(db=db, refresh=True)
            except Exception:
                pass
        raw = pinned if pinned is not None else character_data.current_or_file(MY_CHAR_PATH)
        ov = raw.get("overview") or {}
        st = raw.get("stats") or {}
        bonded_active = _character_has_wisdom_of_the_maji(raw)
        res_nums = [float(x) for x in re.findall(r"-?\d+(?:\.\d+)?", str(st.get("抗性(火/冰/电/混)") or ""))]
        attr_nums = [float(x) for x in re.findall(r"-?\d+(?:\.\d+)?", str(st.get("属性(力/敏/智)") or ""))]
        slots: dict[str, dict[str, Any]] = {}
        charms: list[dict[str, Any]] = []
        belt_charm_slots = 1
        for eq in raw.get("equipped_items") or []:
            sl = str(eq.get("slot") or "")
            nm = str(eq.get("name") or "")
            mods = list(eq.get("mods") or [])
            if not bonded_active:
                mods = [m for m in mods if not _is_bonded_mod_text(m)]
            if sl:
                eq_view = dict(eq)
                eq_view["mods"] = mods
                slots[ws.canonical(sl)] = eq_view
            if "腰带" in sl or "belt" in sl.lower():
                for m in mods:
                    mc = re.search(r"(?:具有|拥有|has)\s*(\d+)\s*(?:个)?(?:咒符|护符|charm)", str(m), re.I)
                    if mc:
                        belt_charm_slots = max(belt_charm_slots, int(mc.group(1)))
            if ("咒符" in nm or "护符" in nm or "charm" in nm.lower()) and "药剂" not in nm:
                charms.append({"slot": sl, "name": nm, "mods": mods})
        import p2f_worn_pob
        import p2f_snapshot_integrity as integrity
        located, unknown = p2f_worn_pob.purchase_jewels(raw)
        slots.update(located)
        return {
            "ok": True,
            "name": str(ov.get("name") or "当前角色"),
            "level": int(ov.get("level") or 0),
            "class_name": str(ov.get("class") or ""),
            "character_snapshot": raw.get("character_snapshot"),
            "character_fetched_at": ov.get("fetched_at"),
            "panelStats": st,
            "snapshot_integrity": integrity.status(raw),
            "skill_groups": raw.get("skill_groups") or [],
            "res": {
                "fire": res_nums[0] if len(res_nums) > 0 else 0.0,
                "cold": res_nums[1] if len(res_nums) > 1 else 0.0,
                "light": res_nums[2] if len(res_nums) > 2 else 0.0,
                "chaos": res_nums[3] if len(res_nums) > 3 else 0.0,
            },
            "attrs": {
                "str": attr_nums[0] if len(attr_nums) > 0 else 0.0,
                "dex": attr_nums[1] if len(attr_nums) > 1 else 0.0,
                "int": attr_nums[2] if len(attr_nums) > 2 else 0.0,
            },
            "slots": slots,
            "jewels": unknown,
            "passive_tree": raw.get("passive_tree") or {},
            "charms": charms,
            "belt_charm_slots": belt_charm_slots,
            "permanent_charm_slots": PERMANENT_CHARM_SLOTS,
            "total_charm_slots": belt_charm_slots + PERMANENT_CHARM_SLOTS,
            "bonded_mods_active": bonded_active,
            "passive_tree": raw.get("passive_tree") or {},
        }
    except Exception:
        return {}


def _norm_stat(text: str) -> str:
    t = (text or "").strip()
    t = re.sub(r"\s*[\(（][^\)）]+[\)）]\s*", "", t)
    t = re.sub(r"[\+\-]?\d+(?:\.\d+)?", "#", t)
    t = re.sub(r"#\s*(?:至|到|-|~|—)\s*#", "#-#", t)
    t = t.replace("+#", "#").replace("-#", "#")
    return re.sub(r"\s+", " ", t).strip()


def _load_vault_config() -> dict[str, Any]:
    for p in (LOCAL / "trade.json", P2V_ROOT / "config.json", APPRAISER_ROOT / "config.json"):
        if p.exists():
            try:
                return json.loads(p.read_text(encoding="utf-8-sig"))
            except Exception:
                pass
    return {}


def _load_intel_economy(auto_refresh: bool = True, max_age_sec: int = 1800) -> dict[str, Any]:
    """
    读取国服通货实时汇率：默认采购前自动检查 30 分钟保鲜期，
    超过 30 分钟则通过 P2V 的 currency_rates 模块 0.3s 同步 poecurrency.top 国服 1.0 真实盘口并落盘共享；
    远程不可达时自动回退至本地缓存。
    """
    if auto_refresh:
        try:
            if P2V_ROOT.is_dir() and str(P2V_ROOT) not in sys.path:
                sys.path.append(str(P2V_ROOT))
            import currency_rates as _cr
            res = _cr.sync_cn_currency_rates(max_age_sec=max_age_sec, force=False, save=True)
            eco = res.get("economy")
            if isinstance(eco, dict) and eco.get("divine_to_exalted"):
                return eco
        except Exception:
            pass

    p = P2V_ROOT / "market_intelligence.json"
    if p.exists():
        try:
            d = json.loads(p.read_text(encoding="utf-8"))
            return d.get("economy") or {"divine_to_exalted": 120.0}
        except Exception:
            pass
    return {"divine_to_exalted": 120.0, "chaos_to_exalted": 2.0, "annul_to_exalted": 15.0, "vaal_to_exalted": 1.5}


def _build_currency_rates(eco: dict[str, Any] | None) -> dict[str, float]:
    try:
        if P2V_ROOT.is_dir() and str(P2V_ROOT) not in sys.path:
            sys.path.append(str(P2V_ROOT))
        import currency_rates as _cr
        return _cr.build_trade_currency_map(eco)
    except Exception:
        e = eco or {}
        div_r = float(e.get("divine_to_exalted") or 120.0)
        return {
            "exalted": 1.0,
            "divine": div_r,
            "chaos": float(e.get("chaos_to_exalted") or 2.0),
            "vaal": float(e.get("vaal_to_exalted") or 1.5),
            "annul": float(e.get("annul_to_exalted") or 15.0),
            "regal": float(e.get("regal_to_exalted") or 0.35),
        }


def _format_rate_badge(eco: dict[str, Any] | None) -> str:
    try:
        if P2V_ROOT.is_dir() and str(P2V_ROOT) not in sys.path:
            sys.path.append(str(P2V_ROOT))
        import currency_rates as _cr
        return _cr.format_rate_badge(eco)
    except Exception:
        div_r = float((eco or {}).get("divine_to_exalted") or 120.0)
        return f"`1D = {div_r:g}E`"


def _get_p2v_scorer() -> Any:
    global _P2V_SCORER
    if _P2V_SCORER is not None:
        return _P2V_SCORER
    try:
        if P2V_ROOT.is_dir() and str(P2V_ROOT) not in sys.path:
            sys.path.append(str(P2V_ROOT))
        from scoring_engine import ItemScoringEngine
        _P2V_SCORER = ItemScoringEngine()
        return _P2V_SCORER
    except Exception:
        return None


def _load_cn_stats_map() -> dict[str, str]:
    global _CACHE_STATS
    if _CACHE_STATS is not None:
        return _CACHE_STATS
    smap: dict[str, str] = {}
    candidates = trade_data("stats.json")
    raw_data = None
    for p in candidates:
        if p.exists():
            try:
                raw_data = json.loads(p.read_text(encoding="utf-8"))
                break
            except Exception:
                pass
    if raw_data is None:
        try:
            op = urllib.request.build_opener(urllib.request.ProxyHandler({}))
            req = urllib.request.Request("https://poe.game.qq.com/api/trade2/data/stats", headers={"User-Agent": "Mozilla/5.0"})
            with op.open(req, timeout=12) as r:
                raw_bytes = r.read()
                raw_data = json.loads(raw_bytes.decode("utf-8"))
                TRADE_CACHE.mkdir(parents=True, exist_ok=True)
                (TRADE_CACHE / "stats.json").write_bytes(raw_bytes)
                affixes.catalog.cache_clear()
        except Exception:
            raw_data = {}
    for grp in (raw_data or {}).get("result") or []:
        gid = str(grp.get("id") or "")
        for ent in grp.get("entries") or []:
            sid = str(ent.get("id") or "")
            txt = str(ent.get("text") or "")
            norm = _norm_stat(txt)
            # Trade2 reports two identical Spirit labels. Live armour and amulet
            # listings use 3981240776. Do not let catalogue ordering replace it.
            if sid == "explicit.stat_2704225257" and smap.get(norm) == "explicit.stat_3981240776":
                continue
            if norm and (norm not in smap or gid in ("explicit", "pseudo")):
                smap[norm] = sid
    _CACHE_STATS = smap
    return smap


def _load_cn_items_index() -> dict[str, dict[str, Any]]:
    """加载国服官方 items.json，建立 暗金名/底材名 -> 官方条目 索引。"""
    global _CACHE_ITEMS
    if _CACHE_ITEMS is not None:
        return _CACHE_ITEMS
    idx: dict[str, dict[str, Any]] = {}
    p = next((v for v in trade_data("items.json") if v.is_file()), TRADE_CACHE / "items.json")
    raw_data = None
    if p.exists():
        try:
            raw_data = json.loads(p.read_text(encoding="utf-8"))
        except Exception:
            pass
    if raw_data is None:
        try:
            op = urllib.request.build_opener(urllib.request.ProxyHandler({}))
            req = urllib.request.Request("https://poe.game.qq.com/api/trade2/data/items", headers={"User-Agent": "Mozilla/5.0"})
            with op.open(req, timeout=12) as r:
                raw_bytes = r.read()
                raw_data = json.loads(raw_bytes.decode("utf-8"))
                TRADE_CACHE.mkdir(parents=True, exist_ok=True)
                (TRADE_CACHE / "items.json").write_bytes(raw_bytes)
        except Exception:
            raw_data = {}
    for grp in (raw_data or {}).get("result") or []:
        for ent in grp.get("entries") or []:
            nm = str(ent.get("name") or "").strip()
            tp = str(ent.get("type") or "").strip()
            if nm:
                idx[nm.lower()] = {"name": nm, "type": tp, "unique": bool((ent.get("flags") or {}).get("unique"))}
            if tp and tp.lower() not in idx:
                idx[tp.lower()] = {"name": "", "type": tp, "unique": False}
    _CACHE_ITEMS = idx
    return idx


def _resolve_slot_info(slot_text: str) -> tuple[str, str, str]:
    slot_text = ws.canonical(slot_text or "")
    slot_text = re.sub(r"^武器组[23](?=主手|副手)", "", slot_text)
    s = slot_text.lower()
    if "珠宝" in s or "jewel" in s:
        return "jewel", "jewel", "珠宝"
    for kws, trade_cat, sg, wegame_slot in SLOT_MAP:
        if any(k in s for k in kws):
            return trade_cat, sg, wegame_slot
    return "", "armour", slot_text or "装备"


def _match_stat_id_and_val(mod_text: str, smap: dict[str, str], val_mult: float) -> tuple[str, float | None]:
    clean = re.sub(r"^\[[^\]]+\]\s*", "", str(mod_text or "")).strip()
    clean_low = clean.lower()
    nums = [float(x) for x in re.findall(r"\d+(?:\.\d+)?", clean)]
    is_skill_lvl = any(k in clean_low for k in ("level of all", "技能等级"))
    val: float | None = None
    if is_skill_lvl and nums:
        # 技能等级 (+1/+2/+3) 是核心词缀，不按过渡期比例误缩成 +1
        val = float(max(1, int(round(nums[0]))))
    elif len(nums) >= 2 and re.search(r"\d+\s*(?:[-—~至]|to)\s*\d+", clean_low):
        val = float(max(1, int(round(((nums[0] + nums[1]) / 2.0) * val_mult))))
    elif nums:
        v = nums[0] * val_mult
        val = float(max(1, int(round(v)))) if v <= 6 else float(int(round(v)))

    # 1. 直接标准化模板命中
    direct = smap.get(_norm_stat(clean))
    if direct:
        return direct, val

    # 2. 语义同义词提示命中
    for pat, templates in COMMON_STAT_HINTS:
        if pat.search(clean):
            for tpl in templates:
                sid = smap.get(_norm_stat(tpl))
                if sid:
                    return sid, val

    # 3. 轻量模糊子串匹配（仅限中文 4 字以上核心词）
    zh_words = re.findall(r"[\u4e00-\u9fff]{2,}", clean)
    if zh_words:
        for k, sid in smap.items():
            if all(w in k for w in zh_words[:2]) and len(k) <= len(clean) + 8:
                return sid, val
    return "", val


def _resolve_unique_cn(name: str, db: Any, items_idx: dict[str, dict[str, Any]]) -> tuple[str, str, bool]:
    """将任意中/英文暗金名对齐到国服官方 Trade2 名称，返回 (display_name, official_cn_name_or_term, exact_in_items_json)。"""
    raw = str(name or "").strip()
    # 去掉括号内英文/中文分别试查
    parts = [raw]
    m = re.match(r"^(.+?)\s*[\(（]([^\)）]+)[\)）]\s*$", raw)
    if m:
        parts.extend([m.group(1).strip(), m.group(2).strip()])

    # 先查 P2F db.uniques 拿到中文名（若 db 未传入则兜底查本地 poe2_uniques.jsonl）
    cn_from_db = ""
    uniq_rows = getattr(db, "uniques", None) if db is not None else None
    if not uniq_rows:
        up = P2F_ROOT / "output" / "uniques" / "poe2_uniques.jsonl"
        if up.exists():
            try:
                uniq_rows = [json.loads(ln) for ln in up.read_text(encoding="utf-8").splitlines() if ln.strip()]
            except Exception:
                uniq_rows = []
    for u in uniq_rows or []:
        u_cn = str(u.get("name") or "").strip()
        u_en = str(u.get("english_name") or u.get("name_en") or "").strip()
        for p in parts:
            if p.lower() in (u_cn.lower(), u_en.lower()) and u_cn:
                cn_from_db = u_cn
                break
        if cn_from_db:
            break

    import p2f_unique_pools as uniques
    cn_from_db = cn_from_db or uniques.special(raw)
    check_order = [cn_from_db] + parts if cn_from_db else parts
    for cand in check_order:
        if not cand:
            continue
        hit = items_idx.get(cand.lower())
        if hit and hit.get("name"):
            return (cn_from_db or hit["name"]), hit["name"], True

    best_cn = cn_from_db or parts[0]
    return best_cn, best_cn, False


def _build_trade2_query(
    entry: dict[str, Any],
    budget_tier: str,
    db: Any,
    smap: dict[str, str],
    items_idx: dict[str, dict[str, Any]],
    max_req_level: int = 0,
) -> tuple[dict[str, Any], str, list[str]]:
    """构造国服 1.0 Trade2 合法查询 JSON，返回 (payload, resolved_name, matched_stat_labels)。"""
    rarity = str(entry.get("rarity") or "rare").lower()
    slot = str(entry.get("slot") or "")
    name = str(entry.get("name") or "").strip()
    base_type = str(entry.get("base_type") or "").strip()
    mods = [str(m) for m in (entry.get("mods") or []) if str(m).strip()]

    val_mult = {"starter": 0.72, "mid": 0.86, "endgame": 0.96}.get(budget_tier, 0.86)
    if max_req_level and 0 < int(max_req_level) <= 65 and budget_tier != "endgame":
        # 过渡期（角色 ≤65 级）抄满级 PoB 稀有装时，将 T1 生命/点伤/护甲转元素阈值平滑降到合理档位，避免 0 挂单或天价
        val_mult = min(val_mult, 0.55)
    trade_cat, _, _ = _resolve_slot_info(slot + " " + base_type)

    query: dict[str, Any] = {
        "status": {"option": "any"},
        "filters": {
            "trade_filters": {
                "disabled": False,
                "filters": {"collapse": {"option": "true"}},
            }
        },
    }
    matched_labels: list[str] = []

    if rarity == "unique":
        disp, official_nm, exact_ok = _resolve_unique_cn(name, db, items_idx)
        if exact_ok:
            query["name"] = official_nm
        else:
            query["term"] = official_nm
        labels = [f"暗金直搜: {official_nm}"]
        if evidence.random_unique(name, official_nm):
            ids = evidence.target_stats(entry, smap, _norm_stat)
            if ids:
                query["stats"] = [{"type": "and", "filters": [{"id": ids[0]}]}]
                labels.append("随机词缀优先 " + ids[0])
        return {"query": query, "sort": {"price": "asc"}}, disp, labels

    if rarity in ("gem", "currency"):
        hit = items_idx.get(name.lower())
        if hit and hit.get("type"):
            query["type"] = hit["type"]
        else:
            query["term"] = name
        return {"query": query, "sort": {"price": "asc"}}, name, [f"直搜: {name}"]

    # 稀有装备 / 珠宝：按部位 + 基底（若高配且在官方库中）+ 核心词缀（最多 4 条，避免搜不到货）
    type_filters: dict[str, Any] = {"rarity": {"option": "nonunique"}}
    if trade_cat:
        type_filters["category"] = {"option": trade_cat}
    query["filters"]["type_filters"] = {"disabled": False, "filters": type_filters}

    if base_type and budget_tier == "endgame":
        hit_bt = items_idx.get(base_type.lower())
        if hit_bt and hit_bt.get("type"):
            query["type"] = hit_bt["type"]

    # 稀有装筛选词缀上限：开荒/中配限 3 条（珠宝限 2 条），避免照搬满级 4T1 毕业词缀导致搜价飙到几 D 或 0 挂单！
    max_filters = 2 if trade_cat == "jewel" else (3 if budget_tier in ("starter", "mid") else 4)
    stat_filters: list[dict[str, Any]] = []
    seen_sids: set[str] = set()
    for m in mods:
        sid, val = _match_stat_id_and_val(m, smap, val_mult)
        if sid and sid not in seen_sids:
            seen_sids.add(sid)
            sf: dict[str, Any] = {"id": sid}
            if val is not None and val > 0:
                sf["value"] = {"min": val}
            stat_filters.append(sf)
            matched_labels.append(f"{m} (≥{val:g})" if val else m)
    if stat_filters:
        query["stats"] = [{"type": "and", "filters": stat_filters}]
    elif base_type:
        query["term"] = base_type

    if max_req_level and max_req_level > 0:
        query["filters"]["req_filters"] = {"disabled": False, "filters": {"lvl": {"max": int(max_req_level)}}}
        matched_labels.append(f"需求等级 ≤{int(max_req_level)}")

    import p2f_affix_rules as rules
    payload = rules.legal({"query": query, "sort": {"price": "asc"}}, entry)
    if stat_filters:
        for group in payload["query"]["stats"]:
            group["filters"] = group["filters"][:max_filters]
        kept = {f["id"] for g in payload["query"]["stats"] for f in g["filters"]}
        matched_labels = [label for i, label in enumerate(matched_labels)
                          if i >= len(stat_filters) or stat_filters[i]["id"] in kept]
    return payload, (name or base_type or slot), matched_labels


def _make_direct_trade_url(base_url: str, league: str, payload: dict[str, Any]) -> str:
    """生成零登录即可在浏览器打开并自动执行筛选的国服 Trade2 ?q= 直达采购链接。"""
    league_esc = urllib.parse.quote(league)
    compact = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    q_esc = urllib.parse.quote(compact)
    return f"{base_url.rstrip('/')}/trade2/search/poe2/{league_esc}?q={q_esc}"


def _live_cn_price_and_short_url(
    payload: dict[str, Any],
    base_url: str,
    league: str,
    cookie: str,
    div_rate: float,
    rates: dict[str, float] | None = None,
) -> dict[str, Any] | None:
    if not cookie or "在这里填入" in cookie:
        return None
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
                return None
            sdata = json.loads(raw)
        qid = str(sdata.get("id") or "")
        total = int(sdata.get("total") or 0)
        ids = list(sdata.get("result") or [])[:10]
        if not qid:
            return None
        short_url = f"{base_url}/trade2/search/poe2/{league_esc}/{qid}"
        if not ids:
            return {"url": short_url, "total": total, "est_ex": None, "price_source": "实时市集(暂无挂单)"}

        time.sleep(0.95)
        f_req = urllib.request.Request(
            f"{base_url}/api/trade2/fetch/{','.join(ids)}?query={qid}&realm=poe2",
            headers=headers,
            method="GET",
        )
        with op.open(f_req, timeout=14) as fr:
            fdata = json.loads(fr.read().decode("utf-8", errors="replace"))
        rates = rates or {"exalted": 1.0, "divine": div_rate, "chaos": 2.0, "vaal": 1.5, "annul": 15.0}
        prices: list[float] = []
        for row in fdata.get("result") or []:
            p = ((row.get("listing") or {}).get("price") or {})
            amt = float(p.get("amount") or 0)
            cur = str(p.get("currency") or "")
            ex = amt * rates.get(cur, 0.0)
            if ex > 0:
                prices.append(ex)
        prices.sort()
        if not prices:
            return {"url": short_url, "total": total, "est_ex": None, "price_source": "实时市集"}
        idx = min(len(prices) - 1, max(0, int(math.floor(len(prices) * 0.25))))
        return {
            "url": short_url,
            "total": total,
            "est_ex": round(prices[idx], 1),
            "price_source": f"实时市集({total}条)",
        }
    except Exception:
        return None


def _offline_estimate_ex(entry: dict[str, Any], budget_tier: str, div_rate: float) -> float:
    rarity = str(entry.get("rarity") or "rare").lower()
    tier_mult = {"starter": 0.45, "mid": 1.0, "endgame": 2.6}.get(budget_tier, 1.0)

    if rarity == "gem":
        return round(8.0 * tier_mult, 1)
    if rarity == "unique":
        nm = str(entry.get("name") or "")
        # 顶配追梦暗金粗估，其余常规暗金按档位估算
        if any(k in nm for k in ("猎首", "Headhunter", "梦语", "Astramentis", "星芒", "魔镜")):
            return round(div_rate * 25.0, 1)
        if any(k in nm for k in ("欧罗", "Oro", "深渊", "无尽", "女王")):
            return round(div_rate * 3.0 * (0.7 if budget_tier == "starter" else 1.0), 1)
        return round(max(10.0, 45.0 * tier_mult), 1)

    # 稀有装直接调 P2V 数学打分曲线估价！
    scorer = _get_p2v_scorer()
    if scorer is not None:
        try:
            from craft_engine import score_to_estimated_ex
            sc = scorer.score_item({
                "name": entry.get("name") or entry.get("slot") or "",
                "base_type": entry.get("base_type") or entry.get("slot") or "",
                "slot": entry.get("slot") or "",
                "rarity": "Rare",
                "ilvl": 82 if budget_tier == "endgame" else (78 if budget_tier == "mid" else 70),
                "mods": entry.get("mods") or [],
            })
            est = score_to_estimated_ex(float(sc.get("score") or 40.0), scorer.intel)
            return round(max(5.0, est * (0.55 if budget_tier == "starter" else (1.0 if budget_tier == "mid" else 1.4))), 1)
        except Exception:
            pass
    return round(35.0 * tier_mult, 1)


def _load_my_character_slots() -> dict[str, dict[str, Any]]:
    if not MY_CHAR_PATH.exists():
        return {}
    try:
        raw = character_data.current_or_file(MY_CHAR_PATH)
        out: dict[str, dict[str, Any]] = {}
        for eq in raw.get("equipped_items") or []:
            sl = str(eq.get("slot") or "")
            if sl:
                out[sl] = eq
        return out
    except Exception:
        return {}


def _extract_items_from_latest_build() -> tuple[str, list[dict[str, Any]]]:
    _EN_SLOT_CN = {
        "helmet": "头盔",
        "body armour": "胸甲",
        "gloves": "手套",
        "boots": "鞋子",
        "amulet": "项链",
        "ring 1": "左戒",
        "ring 2": "右戒",
        "belt": "腰带",
    }
    try:
        import p2f_build_importer
        target = character_data.WG_TARGET.get()
        b = target if target is not None else getattr(p2f_build_importer, "_LAST_PARSED_BUILD", None)
        if not isinstance(b, dict):
            xml_p = P2F_ROOT / "last_pob_debug.xml"
            if xml_p.exists():
                b = p2f_build_importer._parse_pob_xml(xml_p.read_text(encoding="utf-8", errors="replace"), None)
        if not isinstance(b, dict):
            return "", []
        ov = b.get("overview") or {}
        bname = str(b.get("title") or f"{ov.get('ascendancy') or ov.get('class') or '当前导入构筑'} Lv.{ov.get('level') or ''}").strip()
        out: list[dict[str, Any]] = []

        # 兼容两种结构：equipped_items (dict: slot->item) 与 items (list)
        raw_pairs: list[tuple[str, dict[str, Any]]] = []
        eq_map = b.get("equipped_items")
        if target is not None:
            import p2f_worn_pob
            for it in eq_map or []:
                name, sep, base = str(it.get("name") or "").partition(" (")
                rarity = {"3": "unique", "暗金": "unique", "传奇": "unique", "2": "rare", "稀有": "rare",
                          "1": "magic", "魔法": "magic"}.get(str(it.get("rarity")), it.get("rarity"))
                raw_pairs.append((it["slot"], dict(it, name=name, rarity=rarity,
                    base_type=it.get("base_type") or (base.rstrip(")") if sep else name))))
            import p2f_unique_pools
            for slot, jewel in p2f_worn_pob.purchase_jewels(target)[0].items():
                if jewel.get("incomplete"):
                    continue
                name = jewel.get("name") or ""
                special = p2f_unique_pools.special(name)
                base = re.search(r"红玉|蓝玉|翡翠|宝钻", name)
                raw_pairs.append((slot, dict(jewel, name=special or name,
                    base_type=jewel.get("base_type") or (base[0] if base else ""),
                    rarity="unique" if special else jewel.get("rarity", "rare"))))
        elif isinstance(eq_map, dict) and eq_map:
            for sk, iv in eq_map.items():
                if isinstance(iv, dict):
                    raw_pairs.append((str(sk), iv))
        else:
            for iv in (b.get("items") or []):
                if isinstance(iv, dict):
                    raw_pairs.append((str(iv.get("slot") or ""), iv))

        # 珠宝孔范围：只统计当前角色 / 当前 AI 天赋方案已点的天赋珠宝孔，以及目标武器上的 Bejewelled 珠宝孔。
        # 目标满级树里尚未点的额外珠宝孔（例如 2491）不能要求用户现在就买珠宝。
        available_jewel_nodes: set[str] = set()
        for _jp in (P2F_ROOT / "last_ai_tree_plan.json", P2F_ROOT / "my_cn_character.json"):
            try:
                _jd = character_data.current_or_file(_jp) if _jp == MY_CHAR_PATH else json.loads(_jp.read_text(encoding="utf-8"))
                if isinstance(_jd.get("passive_tree"), dict):
                    _jids = _jd["passive_tree"].get("node_ids") or []
                else:
                    _jids = _jd.get("node_ids") or []
                available_jewel_nodes |= {str(x) for x in _jids if str(x).strip()}
            except Exception:
                pass
        raw_by_slot = {str(k): v for k, v in raw_pairs}
        target_bejewelled_weapon_groups: set[str] = set()
        for _k, _it in raw_by_slot.items():
            _kl = str(_k or "").lower().strip()
            if re.match(r"weapon\s*[12]$", _kl) and isinstance(_it, dict):
                _txt = " ".join(str(x) for x in (_it.get("props") or [])) + " " + " ".join(str(x) for x in (_it.get("mods") or []))
                if "镶嵌宝石" in _txt or "bejewelled" in _txt.lower():
                    _mw = re.search(r"weapon\s*(\d+)", _kl)
                    if _mw:
                        target_bejewelled_weapon_groups.add("weapon " + _mw.group(1))

        for slot_raw, it in raw_pairs:
            sl_low = slot_raw.lower()
            if any(k in sl_low for k in ("flask", "charm", "药剂", "咒符")):
                continue
            is_swap_slot = ws.canonical(slot_raw) in ws.SWAPS
            is_wpn_jewel = ("jewel socket" in sl_low)
            slot_cn = _EN_SLOT_CN.get(sl_low, ws.canonical(slot_raw) or "装备")
            if is_wpn_jewel:
                _mw = re.search(r"weapon\s*(\d+)", sl_low)
                # 目标武器没有 Bejewelled（无珠宝孔）时，不凭空多出一个珠宝目标。
                if target_bejewelled_weapon_groups and (not _mw or ("weapon " + _mw.group(1)) not in target_bejewelled_weapon_groups):
                    continue
                import p2f_worn_pob
                socket = re.search(r"jewel socket\s*(\d+)", sl_low)
                slot_cn = p2f_worn_pob.weapon_slot(_mw[1] if _mw else "1", socket[1] if socket else "1")
            elif sl_low.startswith("jewel"):
                m_jid = re.search(r"(\d+)", slot_raw)
                if available_jewel_nodes and m_jid and m_jid.group(1) not in available_jewel_nodes:
                    continue
                slot_cn = f"珠宝(孔{m_jid.group(1)})" if m_jid else "珠宝"
            rar = str(it.get("rarity") or "Rare").lower()
            bt_str = str(it.get("base_type") or "")
            # 过滤掉符文行，并把核心输出/功能词缀（+技能等级/移速/护甲转元素/点伤/精魂/生命）排到前面，防止中低预算截断时漏掉关键词缀！
            raw_mods = [m for m in (it.get("mods") or []) if not str(m).startswith(("Rune:", "[符文]"))]

            def _mod_prio(m_txt: str) -> int:
                ml = str(m_txt or "").lower()
                is_desecrated = "[渎灵]" in ml or "[desecrated]" in ml
                if any(k in ml for k in ("level of all", "技能等级", "movement speed", "移动速度")):
                    return 0
                if any(k in ml for k in ("armour also applies", "护甲同样作用于", "spirit", "精魂")):
                    return 1
                if any(k in ml for k in ("adds ", "附加", "increased fire", "increased elemental", "increased attack", "attack speed", "火焰伤害", "元素伤害", "攻击速度")):
                    return 5 if is_desecrated else 2
                if any(k in ml for k in ("maximum life", "最大生命", "energy shield", "能量护盾")):
                    return 3
                return 4

            # 同部位最多保留 1 条点伤词缀在生命之前，避免双点伤挤掉 +最大生命 导致搜价过严
            sorted_raw = sorted(raw_mods, key=_mod_prio)
            mods_clean_ordered: list[str] = []
            deferred_flat: list[str] = []
            seen_flat = False
            for _m in sorted_raw:
                _ml = str(_m or "").lower()
                if ("adds " in _ml or "附加" in _ml) and ("damage" in _ml or "伤害" in _ml):
                    if seen_flat:
                        deferred_flat.append(_m)
                        continue
                    seen_flat = True
                mods_clean_ordered.append(_m)
            mods_clean = (mods_clean_ordered + deferred_flat)[:6]
            if rar == "unique":
                nm = str(it.get("name") or bt_str or slot_cn)
            else:
                # 稀有装用直观中文名替代 PoB 随机英文名（如 Mind Cowl (Fierce Greathelm) -> 稀有头盔 / 稀有蓝玉珠宝）
                if sl_low.startswith("jewel"):
                    j_cn = {"ruby": "红玉", "sapphire": "蓝玉", "emerald": "翠绿", "diamond": "宝钻"}.get(bt_str.lower(), "")
                    nm = f"稀有{j_cn}珠宝"
                else:
                    tags = []
                    joined_m = " ".join(mods_clean).lower()
                    if "level of all melee" in joined_m or "近战技能" in joined_m:
                        tags.append("+2近战")
                    elif "level of all spell" in joined_m or "法术技能" in joined_m:
                        tags.append("+法术等级")
                    if "movement speed" in joined_m or "移动速度" in joined_m:
                        tags.append("移速")
                    if "armour also applies" in joined_m or "护甲同样作用于" in joined_m:
                        tags.append("护甲转元素")
                    if "fire damage to attacks" in joined_m or "火焰伤害" in joined_m:
                        tags.append("火伤")
                    if "maximum life" in joined_m or "生命" in joined_m:
                        tags.append("高生命")
                    tag_s = f"（{'/'.join(tags[:2])}）" if tags else ""
                    nm = f"稀有{slot_cn}{tag_s}"
            is_jewel_slot = sl_low.startswith("jewel") or is_wpn_jewel or "珠宝" in slot_cn
            is_rand_uniq = evidence.random_unique(nm)
            if is_swap_slot:
                prio_lbl = "P2副武器组"
            elif is_jewel_slot and (rar == "unique" or is_rand_uniq or is_wpn_jewel):
                prio_lbl = "P2后期精修"
            else:
                prio_lbl = "P0核心必买" if rar == "unique" else "P1高优先"
            out.append({
                "slot": slot_cn,
                "priority": prio_lbl,
                "rarity": "unique" if rar == "unique" else "rare",
                "name": nm,
                "base_type": bt_str,
                "mods": mods_clean,
                "is_weapon_swap": is_swap_slot,
                "note": "源自目标构筑武器组2/3" if is_swap_slot else "源自目标构筑原配",
            })
        return bname, out
    except Exception:
        return "", []


def _fmt_price(ex: float, div_rate: float) -> str:
    if ex >= div_rate * 0.9:
        return f"{ex / div_rate:.1f} D ({int(round(ex))}E)"
    return f"{int(round(ex))} E"


def _lookup_item_reqs(entry: dict[str, Any], resolved_name: str, req_idx: dict[str, dict[str, Any]]) -> dict[str, Any]:
    live_rq = entry.get("live_reqs")
    if isinstance(live_rq, dict) and any(int(live_rq.get(k) or 0) > 0 for k in ("req_level", "req_str", "req_dex", "req_int")):
        return {
            "req_level": int(live_rq.get("req_level") or 0),
            "req_str": int(live_rq.get("req_str") or 0),
            "req_dex": int(live_rq.get("req_dex") or 0),
            "req_int": int(live_rq.get("req_int") or 0),
            "mods": list(live_rq.get("mods") or []),
            "base_type": str(live_rq.get("base_type") or entry.get("base_type") or ""),
            "effective_factor": float(live_rq.get("effective_factor") or 1.0),
            "from_live_listing": True,
            "already_modified": bool(live_rq.get("already_modified", False)),
        }
    for cand in (resolved_name, entry.get("name"), entry.get("base_type")):
        c = str(cand or "").strip().lower()
        if c and c in req_idx:
            return dict(req_idx[c])
    return {"req_level": 0, "req_str": 0, "req_dex": 0, "req_int": 0, "mods": [], "base_type": str(entry.get("base_type") or "")}


def _is_martial_weapon(slot: str, base_type: str, item_name: str) -> bool:
    """判断装备是否属于 PoE2 军用武器（Martial Weapon：剑/斧/锤/弓/弩/矛/细杖/长棍/爪/匕/链锤，不含法杖/权杖/长杖/盾牌/防具）。"""
    blob = f"{slot} {base_type} {item_name}".lower()
    non_martial = (
        "法杖", "权杖", "长杖", "盾", "塔盾", "圆盾", "法器", "箭袋", "头盔", "胸甲", "手套", "鞋子", "项链", "戒指", "腰带", "珠宝",
        "wand", "sceptre", "staff", "shield", "buckler", "focus", "quiver", "helmet", "chest", "gloves", "boots", "amulet", "ring", "belt", "jewel",
    )
    if any(k in blob for k in non_martial) and not any(k in blob for k in ("细杖", "长棍", "quarterstaff")):
        return False
    martial = (
        "剑", "长剑", "大剑", "双手剑", "单手剑", "细剑", "刀", "斧", "锤", "弓", "弩", "战弩", "矛", "长矛", "枪", "细杖", "长棍", "爪", "匕", "链锤",
        "主手", "武器", "weapon", "sword", "longsword", "greatsword", "blade", "axe", "mace", "bow", "crossbow", "spear", "quarterstaff", "flail", "claw", "dagger",
        "oro", "欧罗",
    )
    return any(k in blob for k in martial)


def _extract_attr_req_modifiers(my_char: dict[str, Any], include_target_pob: bool = True) -> dict[str, Any]:
    """
    自动解析角色（含已绑定的国服 WeGame 角色 + 目标 PoB/AI 方案）的升华/基石/大点对装备属性需求的修正：
      - 瓦尔神器 (Vaal Artefacts): 军用武器属性需求 -30%
      - 多重大师 (Manifold Master): 军用武器属性需求 -20%
      - 巨人之血 (Giant's Blood): 军用武器属性需求 ×3
      - 其他升华/天赋的通用属性需求降低 % 与古灵军团 (Adaptive Capability) 最高属性通用判定
    """
    martial_red_pct = 0.0
    global_red_pct = 0.0
    has_giants_blood = False
    gb_source = ""
    adaptive_cap = False
    sources: list[str] = []
    seen_src: set[str] = set()

    def _scan_stat_entries(entries_list: list[dict[str, Any]], tag_prefix: str) -> None:
        nonlocal martial_red_pct, global_red_pct, has_giants_blood, gb_source, adaptive_cap
        for nd in entries_list or []:
            nm = str(nd.get("name") or "")
            sts = [str(x) for x in (nd.get("stats") or [])]
            blob = nm + " " + " ".join(sts)
            low = blob.lower()
            # 1. 巨人之血 (×3 军用武器属性需求)
            if "giant's blood" in low or "巨人之血" in blob or "军用武器所需的能力值变为三倍" in blob or "triple attribute requirements of martial weapons" in low:
                if not has_giants_blood:
                    has_giants_blood = True
                    gb_source = tag_prefix
                    sources.append(f"{tag_prefix}巨人之血 (军用武器属性需求 ×3)")
            # 2. 古灵军团 Adaptive Capability（最高属性可满足任意装备需求）
            if "adaptive capability" in low or "适应能力" in blob or "最高能力值" in blob:
                if not adaptive_cap:
                    adaptive_cap = True
                    sources.append(f"{tag_prefix}最高属性通用需求 (Adaptive Capability)")
            # 3. 逐条词缀正则匹配 军用武器 / 全局 减需求 %
            for st in sts:
                st_low = st.lower()
                m_mw = (
                    re.search(r"减少\s*(\d+(?:\.\d+)?)%\s*(?:军用)?武器的?(?:能力值|属性)需求", st)
                    or re.search(r"(?:军用)?武器(?:能力值|属性)需求降低\s*(\d+(?:\.\d+)?)%", st)
                    or re.search(r"martial weapons have\s*(\d+(?:\.\d+)?)%\s*reduced attribute requirements", st_low)
                )
                if m_mw:
                    v = float(m_mw.group(1))
                    key = f"mw:{nm.split('(')[0].strip()}:{v}"
                    if key not in seen_src:
                        seen_src.add(key)
                        martial_red_pct += v
                        sources.append(f"{tag_prefix}{nm.split('→')[0].strip()} (军用武器需求 -{v:g}%)")
                    continue
                m_gl = (
                    re.search(r"(?:装备|物品)?(?:能力值|属性)需求降低\s*(\d+(?:\.\d+)?)%", st)
                    or re.search(r"减少\s*(\d+(?:\.\d+)?)%\s*(?:装备|物品)?(?:能力值|属性)需求", st)
                    or re.search(r"(\d+(?:\.\d+)?)%\s*reduced attribute requirements", st_low)
                )
                if m_gl:
                    v = float(m_gl.group(1))
                    key = f"gl:{nm.split('(')[0].strip()}:{v}"
                    if key not in seen_src:
                        seen_src.add(key)
                        global_red_pct += v
                        sources.append(f"{tag_prefix}{nm.split('→')[0].strip()} (全局属性需求 -{v:g}%)")

    # A. 扫描用户当前国服角色的真实已点升华/基石/大点
    my_pt = (my_char.get("passive_tree") or {}) if isinstance(my_char, dict) else {}
    _scan_stat_entries(
        list(my_pt.get("ascendancy_nodes") or [])
        + list(my_pt.get("keystones") or [])
        + list(my_pt.get("notables") or []),
        tag_prefix="[已点] ",
    )

    # B. 若用户尚未点出巨人之血或减需求升华，但目标导入 BD 带有巨人之血/减需求升华，也一并读取并标注来源
    if include_target_pob:
        dbg_xml = P2F_ROOT / "last_pob_debug.xml"
        gp = P2F_ROOT / "output" / "passive_tree" / "poe2_passive_graph.json"
        if (character_data.WG_TARGET.get() is not None or dbg_xml.exists()) and gp.exists():
            try:
                import xml.etree.ElementTree as ET
                raw_x = character_data.reference_xml(dbg_xml)
                root = ET.fromstring(raw_x)
                spec = root.find(".//Tree/Spec")
                t_ids = {x.strip() for x in (spec.attrib.get("nodes") or "").split(",") if x.strip()} if spec is not None else set()
                if t_ids:
                    gnodes = (json.loads(gp.read_text(encoding="utf-8")).get("nodes") or {})
                    target_entries = [
                        {"name": gnodes[i].get("name", ""), "stats": gnodes[i].get("stats") or []}
                        for i in t_ids
                        if i in gnodes and (gnodes[i].get("is_keystone") or gnodes[i].get("ascendancy"))
                    ]
                    _scan_stat_entries(target_entries, tag_prefix="[目标BD] ")
            except Exception:
                pass

    martial_red_pct = min(90.0, martial_red_pct)
    global_red_pct = min(90.0, global_red_pct)
    martial_mult = 3.0 if has_giants_blood else 1.0
    net_martial_factor = round(max(0.05, 1.0 - (global_red_pct + martial_red_pct) / 100.0) * martial_mult, 4)
    net_other_factor = round(max(0.05, 1.0 - global_red_pct / 100.0), 4)

    return {
        "martial_red_pct": martial_red_pct,
        "global_red_pct": global_red_pct,
        "has_giants_blood": has_giants_blood,
        "gb_source": gb_source,
        "martial_mult": martial_mult,
        "net_martial_factor": net_martial_factor,
        "net_other_factor": net_other_factor,
        "adaptive_capability": adaptive_cap,
        "sources": sources,
    }


def _apply_item_req_modifiers(
    entry: dict[str, Any],
    resolved_name: str,
    req_info: dict[str, Any],
    req_mods: dict[str, Any],
) -> dict[str, Any]:
    """结合升华/天赋全局修正 + 装备本地「属性需求降低 X%」，计算单件装备在游戏内的真实穿戴三维门槛。"""
    if req_info.get("already_modified"):
        return dict(req_info)
    is_mw = _is_martial_weapon(
        str(entry.get("slot") or ""),
        str(entry.get("base_type") or req_info.get("base_type") or ""),
        resolved_name or str(entry.get("name") or ""),
    )
    local_red = 0.0
    if not req_info.get("from_live_listing"):
        for m in list(entry.get("mods") or []) + list(req_info.get("mods") or []):
            ms = str(m or "")
            lm = (
                re.search(r"(?:属性|能力值)需求降低\s*(\d+(?:\.\d+)?)%", ms)
                or re.search(r"(\d+(?:\.\d+)?)%\s*reduced attribute requirements", ms.lower())
            )
            if lm:
                local_red += float(lm.group(1))
    local_red = min(80.0, local_red)

    base_factor = float(req_mods.get("net_martial_factor" if is_mw else "net_other_factor", 1.0))
    eff_factor = round(base_factor * max(0.1, 1.0 - local_red / 100.0), 4)

    out = dict(req_info)
    for rk, raw_k in (("req_str", "raw_str"), ("req_dex", "raw_dex"), ("req_int", "raw_int")):
        raw_v = int(req_info.get(rk) or 0)
        out[raw_k] = raw_v
        out[rk] = int(math.ceil(raw_v * eff_factor)) if raw_v > 0 else 0
    out["is_martial"] = is_mw
    out["effective_factor"] = eff_factor
    out["local_red_pct"] = local_red
    return out


def _compute_ai_tree_attr_adjustment() -> dict[str, Any]:
    """
    读取本地 AI 建议天赋树 (last_ai_tree_plan.json) 与当前角色已点天赋 (my_cn_character.json) 做节点差集，
    结合 output/passive_tree/raw_tree_cn.json 计算：
      1) 按 AI 建议天赋树洗点后的固定三维净变化 (str/dex/int)
      2) 建议天赋树内包含的「+5 任意能力值」过路小点数量及可自由分配池 (plan_flex_nodes * 5)
    """
    plan_p = P2F_ROOT / "last_ai_tree_plan.json"
    tree_p = P2F_ROOT / "output" / "passive_tree" / "raw_tree_cn.json"
    if character_data.WG_TARGET.get() is not None or not plan_p.exists() or not tree_p.exists() or not MY_CHAR_PATH.exists():
        return {"has_plan": False}
    try:
        plan = json.loads(plan_p.read_text(encoding="utf-8"))
        plan_ids = {str(x) for x in (plan.get("node_ids") or [])}
        if len(plan_ids) < 10:
            return {"has_plan": False}
        mc = character_data.current_or_file(MY_CHAR_PATH)
        cur_ids = {str(x) for x in ((mc.get("passive_tree") or {}).get("node_ids") or [])}
        nodes = (json.loads(tree_p.read_text(encoding="utf-8")).get("nodes") or {})

        def _sum_nodes(id_set: set[str]) -> tuple[dict[str, int], int]:
            fixed = {"str": 0, "dex": 0, "int": 0}
            flex_cnt = 0
            for nid in id_set:
                nd = nodes.get(nid)
                if not isinstance(nd, dict):
                    continue
                for st in (nd.get("stats") or []):
                    s = str(st or "")
                    sl = s.lower()
                    if ("any" in sl and "attribute" in sl) or "任意能力" in s:
                        flex_cnt += 1
                        continue
                    m_all = re.search(r"\+(\d+)\s*(?:to all attributes|所有能力值|全能力|全属性)", s, re.I)
                    if m_all:
                        v = int(m_all.group(1))
                        fixed["str"] += v
                        fixed["dex"] += v
                        fixed["int"] += v
                        continue
                    for ak, pat in (
                        ("str", r"\+(\d+)\s*(?:to\s*\[?strength|点?力量)"),
                        ("dex", r"\+(\d+)\s*(?:to\s*\[?dexterity|点?敏捷)"),
                        ("int", r"\+(\d+)\s*(?:to\s*\[?intelligence|点?智慧)"),
                    ):
                        mm = re.search(pat, s, re.I)
                        if mm:
                            fixed[ak] += int(mm.group(1))
            return fixed, flex_cnt

        cur_fix, cur_flex = _sum_nodes(cur_ids)
        plan_fix, plan_flex = _sum_nodes(plan_ids)
        return {
            "has_plan": True,
            "plan_nodes_count": len(plan_ids),
            "fixed_delta": {k: plan_fix[k] - cur_fix[k] for k in ("str", "dex", "int")},
            "cur_flex_nodes": cur_flex,
            "plan_flex_nodes": plan_flex,
            "delta_flex_pts": (plan_flex - cur_flex) * 5,
            "realloc_flex_pts": plan_flex * 5,
        }
    except Exception:
        return {"has_plan": False}


def _load_live_rune_and_socket_prices() -> dict[str, float]:
    """从 P2V 实时行情库读取 PoE2 1.0 五类镶嵌物（普通/完美/远古/结界符文 + 灵核）与工匠石的国服实时价格（E）。"""
    out = {
        "artificer": 0.6,
        "fire_rune": 3.0,
        "cold_rune": 10.0,
        "light_rune": 3.0,
        "perf_fire_rune": 175.0,
        "perf_cold_rune": 175.0,
        "perf_light_rune": 175.0,
        "chaos_core": 34.5,
        "iron_rune": 5.0,
        "perf_iron_rune": 131.0,
        "body_rune": 10.0,
        "citaqualotl_core": 31.0,
        "jiquani_core": 21.5,
        "hayoxi_core": 50.0,
        "zalatl_core": 42.5,
        "topotante_core": 89.0,
    }
    try:
        intel_p = P2V_ROOT / "market_intelligence.json"
        if intel_p.exists():
            mats = (json.loads(intel_p.read_text(encoding="utf-8")).get("crafting_materials_ex") or {})
            for k, mk in (
                ("artificer", "工匠石"),
                ("fire_rune", "沙漠符文"),
                ("cold_rune", "冰川符文"),
                ("light_rune", "风暴符文"),
                ("perf_fire_rune", "完美沙漠符文"),
                ("perf_cold_rune", "完美冰川符文"),
                ("perf_light_rune", "完美风暴符文"),
                ("chaos_core", "塔卡提的灵核"),
                ("iron_rune", "钢铁符文"),
                ("perf_iron_rune", "完美钢铁符文"),
                ("body_rune", "身躯符文"),
                ("citaqualotl_core", "奇塔夸雷特的灵核"),
                ("jiquani_core", "佳华尼的灵核"),
                ("hayoxi_core", "海幽夏的耐热灵核"),
                ("zalatl_core", "扎拉迪的绝缘灵核"),
                ("topotante_core", "托钵塔特的抑制灵核"),
            ):
                if float(mats.get(mk) or 0) > 0:
                    out[k] = float(mats[mk])
    except Exception:
        pass
    return out


def _infer_remaining_endgame_res_penalty(my_char: dict[str, Any]) -> tuple[float, str]:
    """
    不按等级猜章节！直接用「WeGame 面板未满抗数值 − 主套装备抗性 − 天赋树抗性」反推出当前角色面板的真实抗性基准值，
    再与 PoE2 1.0 终局异界基准（-60% 终局惩罚 + 15% 剧情永久抗性 = -45%）求差，精确算出距终局满抗还需额外补多少抗性！
    """
    if not my_char or not my_char.get("ok"):
        return 0.0, ""
    cur_res = my_char.get("res") or {}
    gear_tot = {"fire": 0.0, "cold": 0.0, "light": 0.0}
    for sl_name, eq in (my_char.get("slots") or {}).items():
        if ws.canonical(sl_name) in ws.SWAPS or any(k in str(sl_name) for k in ("武器套II", "副套", "药剂", "咒符")) or "swap" in str(sl_name).lower():
            continue
        p = _parse_mods_res_and_attrs(list(eq.get("mods") or []))
        for rk in gear_tot:
            gear_tot[rk] += p[rk]

    tree_tot = {"fire": 0.0, "cold": 0.0, "light": 0.0}
    try:
        tree_p = P2F_ROOT / "output" / "passive_tree" / "raw_tree_cn.json"
        if tree_p.exists() and MY_CHAR_PATH.exists():
            mc_raw = character_data.current_or_file(MY_CHAR_PATH)
            nids = (mc_raw.get("passive_tree") or {}).get("node_ids") or []
            nodes = (json.loads(tree_p.read_text(encoding="utf-8")).get("nodes") or {})
            t_mods: list[str] = []
            for nid in nids:
                nd = nodes.get(str(nid))
                if isinstance(nd, dict):
                    t_mods.extend(nd.get("stats") or [])
            tp = _parse_mods_res_and_attrs(t_mods)
            for rk in tree_tot:
                tree_tot[rk] = tp[rk]
    except Exception:
        pass

    bases: list[float] = []
    for rk in ("fire", "cold", "light"):
        pv = float(cur_res.get(rk) or 0.0)
        # 仅用未触及 75% 上限的抗性反推基准（满抗被截断会失真）
        if pv < 74.5:
            bases.append(round(pv - gear_tot[rk] - tree_tot[rk], 1))
    if not bases:
        return 0.0, ""
    bases.sort()
    implied_base = bases[len(bases) // 2]
    # PoE2 1.0 终局异界基准：-60% 章节终局惩罚 + 15% A1~A4 永久抗性奖励 = -45%
    endgame_base = -45.0
    rem_pen = round(max(0.0, min(60.0, implied_base - endgame_base)), 1)
    if rem_pen <= 1.0:
        return 0.0, ""
    note = (
        f"（按装备+天赋反推当前面板基准 `{implied_base:+g}%`，距 1.0 终局异界基准 `-45%` "
        f"还需扣除 `-{int(round(rem_pen))}%` 全元素抗性；以下已按终局实际抗性核算）"
    )
    return rem_pen, note


def _solve_build_constraints(
    entries: list[dict[str, Any]],
    my_char: dict[str, Any],
    req_idx: dict[str, dict[str, Any]],
    budget_tier: str,
    extra_attr_reqs: dict[str, Any] | None = None,
    req_mods: dict[str, Any] | None = None,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """
    P2F v2 穿戴达标联合求解器：
      1) 预核算换装后的火/冰/电/混四抗，若某元素抗缺口 > 24%，自动把缺口抗性注入还有空位/可替换的稀有装采购词缀中！
      2) 逐件校验需求等级 (req_level) 与真实三维需求（自动叠加 瓦尔神器-30% / 多重大师-20% / 巨人之血×3 / 装备本地减需求%）。
      3) 生成最省钱的【符文插槽补抗 + PoE2 天赋 +5 属性过路小点动态切换 + 装备/涂油兜底】调平方案。
    """
    char_lvl = int(my_char.get("level") or 0)
    my_slots = my_char.get("slots") or {}
    cur_res = dict(my_char.get("res") or {"fire": 0.0, "cold": 0.0, "light": 0.0, "chaos": 0.0})
    cur_attr = dict(my_char.get("attrs") or {"str": 0.0, "dex": 0.0, "int": 0.0})
    active_req_mods = req_mods or _extract_attr_req_modifiers(my_char)

    # 拷贝条目，避免修改调用方原对象
    work = [json.loads(json.dumps(e)) for e in entries]
    auto_patches: list[str] = []

    def _project_stats(item_list: list[dict[str, Any]]) -> tuple[dict[str, float], dict[str, float], dict[str, int]]:
        proj_res = dict(cur_res)
        proj_attr = dict(cur_attr)
        max_reqs = {
            "req_level": 0,
            "req_str": int((extra_attr_reqs or {}).get("str") or 0),
            "req_dex": int((extra_attr_reqs or {}).get("dex") or 0),
            "req_int": int((extra_attr_reqs or {}).get("int") or 0),
        }
        replaced_slots: set[str] = set()
        for e in item_list:
            # 副武器组 (武器组2/3) 不计入主武器组常驻抗性与三维总账，防止虚增常驻满抗！
            if e.get("is_weapon_swap") or "武器组2" in str(e.get("slot") or "") or "武器组3" in str(e.get("slot") or ""):
                continue
            _, _, wg_slot = _resolve_slot_info(str(e.get("slot") or ""))
            req_info_raw = _lookup_item_reqs(e, str(e.get("name") or ""), req_idx)
            req_info = _apply_item_req_modifiers(e, str(e.get("name") or ""), req_info_raw, active_req_mods)
            for rk in ("req_level", "req_str", "req_dex", "req_int"):
                max_reqs[rk] = max(max_reqs[rk], int(req_info.get(rk) or 0))
            new_mods = list(e.get("mods") or []) + list(req_info.get("mods") or [])
            new_st = _parse_mods_res_and_attrs(new_mods)

            worn = my_slots.get(wg_slot)
            if worn and wg_slot not in replaced_slots:
                replaced_slots.add(wg_slot)
                old_st = _parse_mods_res_and_attrs(list(worn.get("mods") or []))
            else:
                old_st = {"fire": 0.0, "cold": 0.0, "light": 0.0, "chaos": 0.0, "str": 0.0, "dex": 0.0, "int": 0.0}

            for rk in ("fire", "cold", "light", "chaos"):
                proj_res[rk] = round(proj_res[rk] - old_st[rk] + new_st[rk], 1)
            for ak in ("str", "dex", "int"):
                proj_attr[ak] = round(proj_attr[ak] - old_st[ak] + new_st[ak], 1)
        return proj_res, proj_attr, max_reqs

    # 第 1 轮预核算：
    # 1) 自动给有空筛选槽的稀有防具/饰品补入大缺口元素抗（>24%）；
    # 2) 若某项三维属性缺口 > 20（超过 4 个天赋过路小点），也自动给有空槽的稀有戒指/项链/手套/头盔补入对应属性筛选！
    target_chaos = {"starter": 15.0, "mid": 35.0, "endgame": 60.0}.get(budget_tier, 35.0)
    if my_char.get("ok"):
        p_res, p_attr, p_mreqs = _project_stats(work)
        res_cn = {"fire": "火焰抗性", "cold": "冰霜抗性", "light": "闪电抗性"}
        for rk in ("cold", "fire", "light"):
            gap = round(75.0 - p_res[rk], 1)
            if gap > 24.0:
                # 找一件词缀数 < 4 的稀有防具/首饰自动注入补抗筛选
                for e in work:
                    if str(e.get("rarity") or "rare").lower() != "rare":
                        continue
                    _, sg, _ = _resolve_slot_info(str(e.get("slot") or ""))
                    if sg not in ("boots", "armour", "ring", "belt", "amulet"):
                        continue
                    cur_mods = list(e.get("mods") or [])
                    if len(cur_mods) < 4 and not any(res_cn[rk] in m for m in cur_mods):
                        need_v = min(40, max(25, int(round(gap))))
                        cur_mods.append(f"{res_cn[rk]} +{need_v}%")
                        e["mods"] = cur_mods
                        auto_patches.append(f"已自动在【{e.get('slot')}】市集筛选中追加 `{res_cn[rk]} +{need_v}%` 以补平抗性缺口")
                        p_res, p_attr, p_mreqs = _project_stats(work)
                        break

        if not active_req_mods.get("adaptive_capability"):
            a_cn_map = {"str": ("力量", "req_str"), "dex": ("敏捷", "req_dex"), "int": ("智慧", "req_int")}
            for ak, (acn, rkey) in a_cn_map.items():
                agap = int(p_mreqs[rkey]) - int(round(p_attr[ak]))
                if agap > 20:
                    for e in work:
                        if str(e.get("rarity") or "rare").lower() != "rare":
                            continue
                        _, sg, _ = _resolve_slot_info(str(e.get("slot") or ""))
                        if sg not in ("ring", "amulet", "armour", "belt"):
                            continue
                        cur_mods = list(e.get("mods") or [])
                        if len(cur_mods) < 4 and not any(acn in m for m in cur_mods):
                            need_a = min(45, max(20, int(agap)))
                            cur_mods.append(f"+{need_a} {acn}")
                            e["mods"] = cur_mods
                            auto_patches.append(f"已自动在【{e.get('slot')}】市集筛选中追加 `+{need_a} {acn}` 以补平三维缺口")
                            p_res, p_attr, p_mreqs = _project_stats(work)
                            break

    # 第 2 轮最终核算（叠加 AI 建议天赋树洗点后的三维净变化！）
    proj_res, proj_attr, max_reqs = _project_stats(work)
    ai_tree_adj = _compute_ai_tree_attr_adjustment() if my_char.get("ok") else {"has_plan": False}
    if ai_tree_adj.get("has_plan"):
        for ak in ("str", "dex", "int"):
            proj_attr[ak] = max(0.0, proj_attr[ak] + float((ai_tree_adj.get("fixed_delta") or {}).get(ak) or 0))
    # 不按等级猜章节！直接从当前角色面板 − 装备抗性 − 天赋抗性反推真实基准，精确扣除距 1.0 终局异界(-45%)的剩余抗性差额！
    endgame_ele_pen, endgame_pen_warn = _infer_remaining_endgame_res_penalty(my_char)
    if endgame_ele_pen > 0:
        for _ek in ("fire", "cold", "light"):
            proj_res[_ek] = round(proj_res[_ek] - endgame_ele_pen, 1)

    # A. 四抗缺口 + 符文/灵核插槽动态补抗建议（附国服实时盘口价与 PoB2 注入行）
    res_gaps = {
        "fire": round(max(0.0, 75.0 - proj_res["fire"]), 1),
        "cold": round(max(0.0, 75.0 - proj_res["cold"]), 1),
        "light": round(max(0.0, 75.0 - proj_res["light"]), 1),
        "chaos": round(max(0.0, target_chaos - proj_res["chaos"]), 1),
    }
    res_surplus = {
        "fire": round(max(0.0, proj_res["fire"] - 75.0), 1),
        "cold": round(max(0.0, proj_res["cold"] - 75.0), 1),
        "light": round(max(0.0, proj_res["light"] - 75.0), 1),
    }
    r_prices = _load_live_rune_and_socket_prices()
    rune_plan: list[str] = []
    rune_entries: list[dict[str, Any]] = []
    sockets_used = 0
    total_rune_cost_ex = 0.0
    # 按 PoB2 1.0 ModRunes.lua 真实数值：普通三抗符文 +14%、完美三抗符文 +22%、塔卡提灵核 +13% 混抗
    for rk, r_name, per_rune, p_key, perf_name, perf_per, perf_key, pob_res_name in (
        ("fire", "沙漠符文(+14%火抗)", 14.0, "fire_rune", "完美沙漠符文(+22%火抗)", 22.0, "perf_fire_rune", "Fire"),
        ("cold", "冰川符文(+14%冰抗)", 14.0, "cold_rune", "完美冰川符文(+22%冰抗)", 22.0, "perf_cold_rune", "Cold"),
        ("light", "风暴符文(+14%电抗)", 14.0, "light_rune", "完美风暴符文(+22%电抗)", 22.0, "perf_light_rune", "Lightning"),
        ("chaos", "塔卡提的灵核(+13%混抗)", 13.0, "chaos_core", "", 0.0, "", "Chaos"),
    ):
        g = res_gaps[rk]
        if g > 0:
            use_perf = bool(perf_name and budget_tier == "endgame" and g >= 18.0)
            chosen_nm = perf_name if use_perf else r_name
            chosen_per = perf_per if use_perf else per_rune
            chosen_pk = perf_key if use_perf else p_key
            cnt = int(math.ceil(g / chosen_per))
            unit_ex = float(r_prices.get(chosen_pk) or 3.0)
            cost_ex = round(cnt * unit_ex, 1)
            sockets_used += cnt
            total_rune_cost_ex = round(total_rune_cost_ex + cost_ex, 1)
            gain_v = int(cnt * chosen_per)
            rune_entries.append({
                "rk": rk,
                "category": "SoulCore" if "灵核" in chosen_nm else "Rune",
                "slot_type": "armour",
                "name": chosen_nm,
                "cnt": cnt,
                "gain_pct": gain_v,
                "unit_ex": unit_ex,
                "cost_ex": cost_ex,
                "pob_line": f"+{gain_v}% to {pob_res_name} Resistance",
            })
            rune_plan.append(
                f"补 {rk.upper()} 缺口 {g:g}% → 护甲/鞋/头插 **{cnt} 颗 {chosen_nm}**（共 +{gain_v}%，市价约 `{cost_ex:g}E`）"
            )

    # B. 按部位逐件独立校验等级 + 三维门槛（扣除单件自身加的属性，防止“靠自己满足自己”误判！）
    attr_cn = {"str": "力量", "dex": "敏捷", "int": "智慧"}
    per_item_checks: list[dict[str, Any]] = []
    per_item_blocks: list[str] = []
    level_blocks: list[str] = []
    worst_deficit = {"str": 0, "dex": 0, "int": 0}

    for e in work:
        rq_raw = _lookup_item_reqs(e, str(e.get("name") or ""), req_idx)
        # 若 live_reqs 来自国服市集真实挂单且已含本地减需求，仍需叠加角色升华/巨人之血对军用武器的修正
        rq = _apply_item_req_modifiers(e, str(e.get("name") or ""), rq_raw, active_req_mods)
        rl = int(rq.get("req_level") or 0)
        own_st = _parse_mods_res_and_attrs(list(e.get("mods") or []) + list(rq_raw.get("mods") or []))
        item_issues: list[str] = []
        if char_lvl > 0 and rl > char_lvl:
            msg = f"【{e.get('slot')} · {e.get('name')}】需 Lv.{rl}（当前 Lv.{char_lvl}，差 {rl - char_lvl} 级）"
            level_blocks.append(msg)
            item_issues.append(f"差{rl - char_lvl}级")
        for ak, rkey in (("str", "req_str"), ("dex", "req_dex"), ("int", "req_int")):
            need = int(rq.get(rkey) or 0)
            if need <= 0:
                continue
            # 装备穿戴时不能靠这件装备自己提供的属性词缀去满足自己
            avail_ak = int(round(proj_attr[ak] - own_st[ak]))
            if active_req_mods.get("adaptive_capability"):
                avail_ak = max(
                    int(round(proj_attr["str"] - own_st["str"])),
                    int(round(proj_attr["dex"] - own_st["dex"])),
                    int(round(proj_attr["int"] - own_st["int"])),
                )
            if need > avail_ak:
                diff = need - avail_ak
                worst_deficit[ak] = max(worst_deficit[ak], diff)
                item_issues.append(f"需{need}{attr_cn[ak]}(扣除自身后仅{avail_ak}，差{diff})")
        if item_issues:
            per_item_blocks.append(f"【{e.get('slot')} · {e.get('name')}】" + "、".join(item_issues))
        per_item_checks.append({
            "slot": str(e.get("slot") or ""),
            "name": str(e.get("name") or ""),
            "req_level": rl,
            "req_str": int(rq.get("req_str") or 0),
            "req_dex": int(rq.get("req_dex") or 0),
            "req_int": int(rq.get("req_int") or 0),
            "effective_factor": float(rq.get("effective_factor") or 1.0),
            "ok": len(item_issues) == 0,
            "issues": item_issues,
        })

    # 同时校验 extra_attr_reqs（如排除在购物预算外但仍需穿戴的主手武器/宝石门槛）
    attr_gaps: dict[str, int] = {}
    attr_surplus: dict[str, int] = {}
    max_proj_attr = max(int(round(proj_attr["str"])), int(round(proj_attr["dex"])), int(round(proj_attr["int"])))
    for ak, rk in (("str", "req_str"), ("dex", "req_dex"), ("int", "req_int")):
        need = int(max_reqs[rk])
        have = max_proj_attr if active_req_mods.get("adaptive_capability") else int(round(proj_attr[ak]))
        global_def = max(0, need - have)
        eff_def = max(global_def, worst_deficit[ak])
        if eff_def > 0:
            attr_gaps[ak] = eff_def
            attr_surplus[ak] = 0
        else:
            attr_gaps[ak] = 0
            attr_surplus[ak] = max(0, int(round(proj_attr[ak])) - need)

    passive_plan: list[str] = []
    ai_tree_note = ""
    if ai_tree_adj.get("has_plan"):
        fd = ai_tree_adj["fixed_delta"]
        pflex = int(ai_tree_adj.get("plan_flex_nodes") or 0)
        dflex = int(ai_tree_adj.get("delta_flex_pts") or 0)
        ai_tree_note = (
            f"已按 **AI 建议天赋树（{ai_tree_adj['plan_nodes_count']}点）**核算洗点后三维：固定变化 "
            f"`{fd['str']:+d}力 / {fd['dex']:+d}敏 / {fd['int']:+d}智`，含 **{pflex} 个 `[+5 任意能力]` 过路小点（共 {pflex * 5} 点自由三维，较当前 {dflex:+d}）**"
        )
        # 若建议天赋树新增了自由属性点或存在可自由重分配小点，优先用建议天赋树过路小点补平缺口！
        free_pool = max(0, dflex)
        if any(v > 0 for v in attr_gaps.values()) and free_pool > 0:
            used_free = []
            for ak in ("str", "dex", "int"):
                if attr_gaps[ak] > 0 and free_pool > 0:
                    take = min(attr_gaps[ak], free_pool)
                    # 按 5 点一档分配
                    take_n = int(math.ceil(take / 5.0)) * 5
                    if take_n <= free_pool:
                        attr_gaps[ak] = max(0, attr_gaps[ak] - take_n)
                        proj_attr[ak] += take_n
                        free_pool -= take_n
                        used_free.append(f"+{take_n}{attr_cn[ak]}")
            if used_free:
                ai_tree_note += f" → 已从新增过路小点直接分配 `{' / '.join(used_free)}`"

    if any(v > 0 for v in attr_gaps.values()):
        donor = max(attr_surplus.items(), key=lambda x: x[1])
        max_realloc = int(ai_tree_adj.get("realloc_flex_pts") or 40) if ai_tree_adj.get("has_plan") else 40
        for ak, deficit in attr_gaps.items():
            if deficit <= 0:
                continue
            nodes = int(math.ceil(deficit / 5.0))
            if donor[1] >= nodes * 5 and nodes * 5 <= max_realloc:
                passive_plan.append(
                    f"缺 **{deficit} 点{attr_cn[ak]}** → 按建议天赋树把 **{nodes} 个** 溢出的 `[+5 {attr_cn[donor[0]]}]` 过路小点切换为 `[+5 {attr_cn[ak]}]`（零通货成本，立刻达标！）"
                )
            else:
                passive_plan.append(
                    f"缺 **{deficit} 点{attr_cn[ak]}**（需 {nodes} 个小点）→ 建议「天赋切 {min(4, nodes)} 个过路小点 + 项链/戒指补 `+{max(15, deficit-15)} 全属性/{attr_cn[ak]}` 或插属性符文」联合补平"
                )

    report = {
        "has_character": bool(my_char.get("ok")),
        "char_name": my_char.get("name", ""),
        "char_level": char_lvl,
        "current_res": cur_res,
        "projected_res": proj_res,
        "res_gaps": res_gaps,
        "res_surplus": res_surplus,
        "endgame_ele_pen": endgame_ele_pen,
        "endgame_penalty_warning": endgame_pen_warn,
        "current_attrs": cur_attr,
        "projected_attrs": proj_attr,
        "max_reqs": max_reqs,
        "attr_req_modifiers": active_req_mods,
        "ai_tree_adjustment": ai_tree_adj,
        "ai_tree_note": ai_tree_note,
        "attr_gaps": attr_gaps,
        "auto_trade_patches": auto_patches,
        "rune_plan": rune_plan,
        "rune_entries": rune_entries,
        "rune_cost_ex": total_rune_cost_ex,
        "rune_sockets_needed": sockets_used,
        "passive_tree_plan": passive_plan,
        "level_blocks": level_blocks,
        "per_item_checks": per_item_checks,
        "per_item_blocks": per_item_blocks,
    }
    return work, report


def run_generate_build_shopping_list(
    db: Any,
    build_name: str = "",
    budget_tier: str = "mid",
    items: list[dict[str, Any]] | None = None,
    use_latest_build: bool = True,
    compare_my_character: bool = True,
    enforce_wearable_now: bool | None = None,
    extra_attr_reqs: dict[str, Any] | None = None,
    live_search: bool = True,
) -> dict[str, Any]:
    cfg = _load_vault_config()
    poe_cn = cfg.get("poe_cn") or {}
    base_url = str(poe_cn.get("base_url") or "https://poe.game.qq.com").rstrip("/")
    league = str(poe_cn.get("league") or "瓦尔克拉斯征服者")
    cookie = str(poe_cn.get("cookie") or "").strip()
    if "在这里填入" in cookie:
        cookie = ""
    eco = _load_intel_economy(auto_refresh=True, max_age_sec=1800)
    div_rate = float(eco.get("divine_to_exalted") or 120.0)
    currency_rates = _build_currency_rates(eco)
    rate_badge = _format_rate_badge(eco)

    target_items = list(items or [])
    if not target_items and use_latest_build:
        auto_name, target_items = _extract_items_from_latest_build()
        if not build_name:
            build_name = auto_name

    if not target_items:
        return {
            "ok": False,
            "error": "未提供目标装备清单，且当前没有最近导入的 PoB/poe.ninja 构筑。请传入 items 列表（各部位目标装备与核心词缀）。",
        }

    smap = _load_cn_stats_map()
    items_idx = _load_cn_items_index()
    req_idx = _load_requirements_index()
    my_char = _load_my_character_full(db=db, max_age_sec=120) if compare_my_character else {}
    import p2f_snapshot_integrity as integrity
    try:
        integrity.require(my_char.get("snapshot_integrity") or {})
    except ValueError as exc:
        return {"ok": False, "error": str(exc)}
    my_slots = my_char.get("slots") or {}
    char_lvl = int(my_char.get("level") or 0)

    # 先执行 v2 联合约束求解（含升华/巨人之血/本地减需求修正 + 自动补抗微调采购词缀 + 满抗/等级/三维核算）
    req_mods = _extract_attr_req_modifiers(my_char, include_target_pob=bool(use_latest_build))
    solved_items, constraints = _solve_build_constraints(
        target_items[:16], my_char, req_idx, budget_tier, extra_attr_reqs=extra_attr_reqs, req_mods=req_mods
    )
    use_lvl_cap = char_lvl if (char_lvl > 0 and (enforce_wearable_now is True or (enforce_wearable_now is None and budget_tier == "starter"))) else 0

    rows: list[dict[str, Any]] = []
    total_all_ex = 0.0
    total_needed_ex = 0.0
    live_count = 0

    for idx, entry in enumerate(solved_items, 1):
        payload, resolved_name, matched_labels = _build_trade2_query(
            entry, budget_tier, db, smap, items_idx, max_req_level=use_lvl_cap
        )
        direct_url = _make_direct_trade_url(base_url, league, payload)

        est_ex: float | None = None
        final_url = direct_url
        price_src = "P2V预估"
        market_total = None

        if live_search and cookie:
            live = _live_cn_price_and_short_url(payload, base_url, league, cookie, div_rate, rates=currency_rates)
            if live:
                final_url = live["url"]
                market_total = live.get("total")
                if live.get("est_ex") is not None:
                    est_ex = float(live["est_ex"])
                    price_src = str(live["price_source"])
                    live_count += 1
            time.sleep(0.35)

        if est_ex is None:
            est_ex = _offline_estimate_ex(entry, budget_tier, div_rate)

        # 对照用户当前国服角色是否已经拥有 + 穿戴等级/属性门槛标注
        _, _, wg_slot = _resolve_slot_info(str(entry.get("slot") or ""))
        worn = my_slots.get(wg_slot)
        owned_status = "🔴 待采购"
        already_owned = False
        if worn:
            w_name = str(worn.get("name") or "")
            if str(entry.get("rarity") or "").lower() == "unique" and resolved_name and resolved_name in w_name:
                owned_status = f"✅ 身上已有 ({w_name})"
                already_owned = True
            else:
                owned_status = f"🔄 替换现穿 [{w_name[:14]}]"

        rq_raw = _lookup_item_reqs(entry, resolved_name, req_idx)
        rq = _apply_item_req_modifiers(entry, resolved_name, rq_raw, req_mods)
        req_lvl = int(rq.get("req_level") or 0)
        wear_tags: list[str] = []
        if char_lvl > 0 and req_lvl > 0:
            wear_tags.append(f"✅ Lv.{req_lvl}" if req_lvl <= char_lvl else f"⏳ 需Lv.{req_lvl}")
        elif use_lvl_cap > 0:
            wear_tags.append(f"✅ ≤Lv.{use_lvl_cap}")
        max_have_attr = max(
            int(round((constraints.get("projected_attrs") or {}).get(k) or 0))
            for k in ("str", "dex", "int")
        )
        for ak, rk, cn_a in (("str", "req_str", "力"), ("dex", "req_dex", "敏"), ("int", "req_int", "智")):
            rv = int(rq.get(rk) or 0)
            if rv > 0:
                have_v = max_have_attr if req_mods.get("adaptive_capability") else int(round((constraints.get("projected_attrs") or {}).get(ak) or 0))
                if my_char.get("ok") and rv > have_v:
                    wear_tags.append(f"⚠️ 需{rv}{cn_a}(差{rv-have_v})")
                else:
                    wear_tags.append(f"{rv}{cn_a}")
        eff_f = float(rq.get("effective_factor") or 1.0)
        if abs(eff_f - 1.0) >= 0.02 and any(int(rq.get(k) or 0) > 0 for k in ("req_str", "req_dex", "req_int")):
            wear_tags.append(f"(×{eff_f:g}修正)")
        wear_status = " / ".join(wear_tags) if wear_tags else "✅ 无硬门槛"

        total_all_ex += est_ex
        if not already_owned:
            total_needed_ex += est_ex

        rows.append({
            "index": idx,
            "slot": str(entry.get("slot") or ""),
            "priority": str(entry.get("priority") or "P1高优先"),
            "rarity": str(entry.get("rarity") or "rare"),
            "name": resolved_name,
            "base_type": str(entry.get("base_type") or ""),
            "matched_filters": matched_labels,
            "est_ex": round(est_ex, 1),
            "est_div": round(est_ex / max(1.0, div_rate), 2),
            "price_display": _fmt_price(est_ex, div_rate),
            "price_source": price_src,
            "market_total": market_total,
            "owned_status": owned_status,
            "wear_status": wear_status,
            "requirements": {k: rq[k] for k in ("req_level", "req_str", "req_dex", "req_int")},
            "already_owned": already_owned,
            "trade_url": final_url,
            "note": str(entry.get("note") or ""),
        })

    tier_cn = {"starter": "开荒性价比", "mid": "中配进阶", "endgame": "毕业顶配"}.get(budget_tier, budget_tier)
    md_lines = [
        f"### 🛒 {build_name or '目标构筑'} · 国服 1.0 市集购物清单（{tier_cn}档）",
        f"- **赛季**：`{league}` | **国服实时汇率**：{rate_badge} | **价格来源**："
        + (f"国服实时市集 ({live_count}/{len(rows)} 件) + P2V 模型补齐" if live_count > 0 else "P2V 行情模型离线预估（在 P2V 填入国服 Cookie 后可自动切实时市集价）"),
        f"- **全套预估造价**：**{_fmt_price(total_all_ex, div_rate)}** ｜ **扣除身上已有后还需追加**：**{_fmt_price(total_needed_ex, div_rate)}**",
        "",
        "| 优先级 | 部位 | 目标装备与核心词缀 | 穿戴门槛 | 角色现状 | 预估单价 | 国服市集直达 |",
        "|---|---|---|---|---|---|---|",
    ]
    for r in rows:
        flt_txt = "；".join(r["matched_filters"][:4]) if r["matched_filters"] else (r["note"] or "按部位底材筛选")
        md_lines.append(
            f"| {r['priority']} | {r['slot']} | **{r['name']}** · {flt_txt} | {r['wear_status']} | {r['owned_status']} | {r['price_display']} ({r['price_source']}) | [🛒 前往采购]({r['trade_url']}) |"
        )

    # 附加 v2 穿戴达标与动态调平方案（满抗 × 等级 × 属性 × 符文/天赋）
    if constraints.get("has_character"):
        cr = constraints["current_res"]
        pr = constraints["projected_res"]
        ca = constraints["current_attrs"]
        pa = constraints["projected_attrs"]
        mr = constraints["max_reqs"]
        md_lines.extend([
            "",
            f"### 🛡️ 穿戴达标核算与动态调平方案（基于国服角色 `{constraints['char_name']}` Lv.{constraints['char_level']}）",
            f"- **四抗变化（火/冰/电/混）**：当前 `{cr['fire']:g}% / {cr['cold']:g}% / {cr['light']:g}% / {cr['chaos']:g}%` → 换装后预计 **`{pr['fire']:g}% / {pr['cold']:g}% / {pr['light']:g}% / {pr['chaos']:g}%`** {constraints.get('endgame_penalty_warning','')}",
            f"- **三维属性（力/敏/智）**：当前 `{int(ca['str'])} / {int(ca['dex'])} / {int(ca['int'])}` → 换装后预计 **`{int(pa['str'])} / {int(pa['dex'])} / {int(pa['int'])}`** ｜ 清单修正后最高需求：`{mr['req_str']}力 / {mr['req_dex']}敏 / {mr['req_int']}智`",
        ])
        rm = constraints.get("attr_req_modifiers") or {}
        if rm.get("sources"):
            md_lines.append(
                f"- **⚙️ 升华/天赋属性需求修正（已自动纳入计算）**：{' + '.join(rm['sources'])}"
                + f" → **军用武器综合需求倍率 `×{rm.get('net_martial_factor', 1.0):g}`**"
                + (f"（其余部位 `×{rm.get('net_other_factor', 1.0):g}`）" if abs(float(rm.get("net_other_factor", 1.0)) - 1.0) >= 0.02 else "")
            )
        if constraints["auto_trade_patches"]:
            md_lines.append("- **🔧 采购链接已自动微调**：" + "；".join(constraints["auto_trade_patches"]))
        if constraints["level_blocks"]:
            md_lines.append("- **⏳ 等级未达标预警**：" + "；".join(constraints["level_blocks"]))
        else:
            md_lines.append("- **✅ 装备等级检查**：清单所有已知等级门槛的装备当前等级均满足穿戴条件。")
        if constraints["rune_plan"]:
            md_lines.append(f"- **💎 符文插槽动态补抗方案（共占 {constraints['rune_sockets_needed']} 孔，省掉高价多抗装）**：")
            for rp in constraints["rune_plan"]:
                md_lines.append(f"  - {rp}")
        else:
            md_lines.append("- **✅ 四抗已达标**：换装后四抗均满足目标，符文孔可全部用来插增伤/护盾/生命/灵核！")
        if constraints["passive_tree_plan"]:
            md_lines.append("- **🌿 PoE2 天赋属性过路小点动态切换方案（金币低成本调平）**：")
            for pp in constraints["passive_tree_plan"]:
                md_lines.append(f"  - {pp}")
        else:
            md_lines.append("- **✅ 三维属性已达标**：力量/敏捷/智慧均满足清单所有装备与技能穿戴需求，无需重洗属性点。")

    md_lines.append("")
    md_lines.append("> 💡 **采购小贴士**：点击右侧 `[🛒 前往采购]` 直接打开国服官网市集并自动填好筛选条件；建议先按上方「符文+天赋小点调平方案」补平缺口，比硬买高价三抗/属性装省 50% 以上预算！")

    md_table = "\n".join(md_lines)
    with _SHOPPING_LOCK:
        _LAST_SHOPPING_CAPTURE["ts"] = time.time()
        _LAST_SHOPPING_CAPTURE["markdown"] = md_table
    try:
        LAST_SHOPPING_MD_PATH.write_text(md_table, encoding="utf-8")
    except Exception:
        pass

    return {
        "ok": True,
        "build_name": build_name or "目标构筑",
        "league": league,
        "budget_tier": tier_cn,
        "div_rate": div_rate,
        "total_all_ex": round(total_all_ex, 1),
        "total_all_div": round(total_all_ex / max(1.0, div_rate), 2),
        "total_needed_ex": round(total_needed_ex, 1),
        "total_needed_div": round(total_needed_ex / max(1.0, div_rate), 2),
        "items": rows,
        "constraints": constraints,
        "markdown_table": md_table,
    }


_SHOPPING_SLOT_ALIASES = (
    ("主手", ("主手",)),
    ("副手", ("副手", "盾")),
    ("项链", ("项链",)),
    ("胸甲", ("胸甲", "胸")),
    ("头盔", ("头盔",)),
    ("鞋子", ("鞋子", "鞋", "靴")),
    ("珠宝", ("珠宝",)),
    ("手套", ("手套",)),
    ("腰带", ("腰带", "腰")),
    ("右戒", ("右戒",)),
    ("左戒", ("左戒",)),
)

_SHOPPING_LINK_RE = re.compile(r"\[([^\]]+)\]\((https?://[^)]+)\)")


def _shopping_slot_key(slot: str) -> str:
    """归一化「主手武器 / 主手 / 副手 / 右戒」等部位名，用于把回答里的表格行对回权威清单行。"""
    text = re.sub(r"[*`\s]+", "", str(slot or ""))
    for key, aliases in _SHOPPING_SLOT_ALIASES:
        if any(alias in text for alias in aliases):
            return key
    return ""


def _shopping_item_core(text: str) -> str:
    """归一化装备名核心，用于把回答里的备选行精确对回权威清单行（不能只按部位，会串到同部位最后一行）。"""
    t = str(text or "")
    m = re.search(r"\*\*(.+?)\*\*", t)
    if m:
        t = m.group(1)
    t = t.split("·")[0]
    t = re.sub(r"（[^）]*）|\([^)]*\)", "", t)
    t = re.sub(r"[\s*`]+", "", t)
    return t.lower()


def _shopping_price_key(text: str) -> str:
    return re.sub(r"[\s*`]+", "", str(text or "")).lower()


def _parse_shopping_links(markdown_table: str) -> list[dict[str, Any]]:
    """从购物清单 Markdown 表格提取每行的权威链接：精准直达 / 同类 / 前往采购。"""
    rows: list[dict[str, Any]] = []
    for line in str(markdown_table or "").splitlines():
        if not line.lstrip().startswith("|"):
            continue
        cells = [c.strip() for c in line.strip().strip("|").split("|")]
        if len(cells) < 2:
            continue
        links: dict[str, str] = {}
        for label, url in _SHOPPING_LINK_RE.findall(line):
            if "精准直达" in label:
                links["exact"] = url
            elif "同类" in label:
                links["same"] = url
            elif "前往采购" in label:
                links["buy"] = url
        if not links:
            continue
        order_match = re.search(r"#\s*(\d+)", cells[0])
        slot = cells[1]
        rows.append({
            "order": int(order_match.group(1)) if order_match else None,
            "slot": slot,
            "slot_key": _shopping_slot_key(slot),
            "item": cells[2] if len(cells) > 2 else "",
            "item_core": _shopping_item_core(cells[2] if len(cells) > 2 else ""),
            "price": cells[5] if len(cells) > 5 else "",
            "price_key": _shopping_price_key(cells[5] if len(cells) > 5 else ""),
            "exact": links.get("exact", ""),
            "same": links.get("same", ""),
            "buy": links.get("buy", ""),
        })
    return rows


def _repair_shopping_links_text(reply: str, markdown_table: str) -> str:
    """用工具生成的权威链接替换模型回答中可能被改坏/截断的市集链接。"""
    rows = _parse_shopping_links(markdown_table)
    if not rows or not reply:
        return reply
    by_order = {r["order"]: r for r in rows if r.get("order") is not None}
    by_slot: dict[str, list[dict[str, Any]]] = {}
    for r in rows:
        by_slot.setdefault(str(r.get("slot_key") or ""), []).append(r)

    def _match_row(cells: list[str]) -> dict[str, Any] | None:
        # 1) 主选行有 #n，直接按购买顺序对；绝不能再按部位覆盖成同部位最后一行（备选）。
        if cells:
            om = re.search(r"#\s*(\d+)", cells[0])
            if om and int(om.group(1)) in by_order:
                return by_order[int(om.group(1))]
        if len(cells) < 2:
            return None
        slot_key = _shopping_slot_key(cells[1])
        cands = by_slot.get(slot_key, [])
        if not cands:
            return None
        if len(cands) == 1:
            return cands[0]
        item_core = _shopping_item_core(cells[2] if len(cells) > 2 else "")
        price_key = _shopping_price_key(cells[5] if len(cells) > 5 else "")
        named = [r for r in cands if item_core and r.get("item_core") == item_core]
        if named:
            if price_key:
                priced = [r for r in named if r.get("price_key") == price_key]
                if priced:
                    return priced[0]
            return named[0]
        # 名称对不上但同部位只有一条同价格时，用价格兜底；否则宁可不改，不能张冠李戴。
        if price_key:
            priced = [r for r in cands if r.get("price_key") == price_key]
            if len(priced) == 1:
                return priced[0]
        return None

    out_lines: list[str] = []
    for line in str(reply).splitlines():
        if not line.lstrip().startswith("|"):
            out_lines.append(line)
            continue
        cells = [c.strip() for c in line.strip().strip("|").split("|")]
        row = _match_row(cells)
        if row is None:
            out_lines.append(line)
            continue

        def _repl(match: re.Match[str]) -> str:
            label = match.group(1)
            target = ""
            if "精准直达" in label:
                target = str(row.get("exact") or "")
            elif "同类" in label:
                target = str(row.get("same") or "")
            elif "前往采购" in label:
                target = str(row.get("buy") or "")
            return f"[{label}]({target})" if target else match.group(0)

        out_lines.append(_SHOPPING_LINK_RE.sub(_repl, line))
    return "\n".join(out_lines)


def _missing_shopping_link_lines(reply: str, markdown_table: str) -> list[str]:
    """找出清单里存在但回答中缺失/无法校正的主链接，生成补链清单。"""
    missing: list[str] = []
    for row in _parse_shopping_links(markdown_table):
        primary = str(row.get("exact") or row.get("buy") or "")
        if not primary or primary in reply:
            continue
        label = f"#{row['order']} {row['slot']}" if row.get("order") is not None else str(row.get("slot") or "")
        parts = [f"**{label}**"]
        if row.get("exact"):
            parts.append(f"[🎯 精准直达]({row['exact']})")
        if row.get("same"):
            parts.append(f"[同类]({row['same']})")
        if row.get("buy") and not row.get("exact"):
            parts.append(f"[🛒 前往采购]({row['buy']})")
        missing.append("- " + " · ".join(parts))
    return missing


def _get_last_shopping_markdown() -> tuple[float, str]:
    with _SHOPPING_LOCK:
        ts = float(_LAST_SHOPPING_CAPTURE.get("ts") or 0.0)
        md = str(_LAST_SHOPPING_CAPTURE.get("markdown") or "")
    if not md and LAST_SHOPPING_MD_PATH.exists():
        try:
            md = LAST_SHOPPING_MD_PATH.read_text(encoding="utf-8")
        except Exception:
            md = ""
    return ts, md


def get_last_shopping_links_payload() -> dict[str, Any]:
    """供前端修复历史对话中的失效市集链接：返回当前权威清单每行的部位与正确 URL。"""
    ts, md = _get_last_shopping_markdown()
    return {"ok": True, "ts": ts, "rows": _parse_shopping_links(md)}


def repair_latest_shopping_links(reply: str, append_missing: bool = False) -> str:
    """用最近一次购物清单的权威链接修复回答；必要时在末尾补齐被模型漏掉的链接。"""
    _, md = _get_last_shopping_markdown()
    fixed = _repair_shopping_links_text(reply, md)
    if append_missing:
        missing = _missing_shopping_link_lines(fixed, md)
        if missing:
            fixed = fixed.rstrip() + "\n\n### 🔗 市集直达链接（按清单原始结果校正）\n" + "\n".join(missing)
    return fixed


def _attach_shopping_table_if_stripped(result: Any, turn_start_ts: float) -> Any:
    """兜底修复/挂载：模型复制长链接时极易多写一个 } 导致 ?q= JSON 失效；用工具原始清单的权威链接原地校正，缺失时再补挂。"""
    if not isinstance(result, dict):
        return result
    with _SHOPPING_LOCK:
        cap_ts = float(_LAST_SHOPPING_CAPTURE.get("ts") or 0.0)
        cap_md = str(_LAST_SHOPPING_CAPTURE.get("markdown") or "")
    if cap_ts < turn_start_ts or not cap_md:
        return result
    reply = str(result.get("reply") or "")
    fixed = _repair_shopping_links_text(reply, cap_md)
    if "poe.game.qq.com/trade2" not in fixed:
        fixed = (fixed.rstrip() + "\n\n---\n\n" + cap_md).strip()
    else:
        missing = _missing_shopping_link_lines(fixed, cap_md)
        if missing:
            fixed = fixed.rstrip() + "\n\n### 🔗 市集直达链接（按清单原始结果校正）\n" + "\n".join(missing)
    if fixed != reply:
        result = dict(result)
        result["reply"] = fixed
    return result


def install_into_p2f() -> None:
    """零侵入挂载 generate_build_shopping_list (v2) 工具到 P2F 单 Agent 与多专家系统中。"""
    import agent_demo
    import multi_agent
    import web_ui

    if not any(t.get("function", {}).get("name") == SHOPPING_TOOL_NAME for t in agent_demo.TOOLS):
        agent_demo.TOOLS.append(SHOPPING_TOOL_SCHEMA)

    multi_agent.TOOLS_BY_NAME[SHOPPING_TOOL_NAME] = SHOPPING_TOOL_SCHEMA
    for meta in multi_agent.EXPERT_META.values():
        if SHOPPING_TOOL_NAME not in meta["tools"]:
            meta["tools"].append(SHOPPING_TOOL_NAME)

    if not getattr(agent_demo.dispatch_tool, "_p2f_shopping_wrapped", False):
        orig_dispatch = agent_demo.dispatch_tool

        def wrapped_dispatch(db: Any, name: str, args: dict) -> str:
            if name == SHOPPING_TOOL_NAME:
                a = args or {}
                import sys
                panel = sys.modules.get("p2f_purchase_panel")
                if panel and panel.ENABLED:
                    if not a.get("live_search",True):
                        return json.dumps({"error":"离线模式没有可确认的真实挂单。"},ensure_ascii=False)
                    res = panel.pe.run_optimize_budget_purchase(
                        db=db, build_name=str(a.get("build_name") or ""), items=a.get("items"),
                        use_latest_build=a.get("use_latest_build",True), extra_attr_reqs=a.get("extra_attr_reqs"),
                        buy_slots=a.get("buy_slots"), swap_roles=a.get("swap_roles"), optimization_goal=a.get("optimization_goal"), expert_goal=a.get("expert_goal"), global_requirements=a.get("global_requirements"), no_cap=True)
                    return json.dumps(res,ensure_ascii=False)
                res = run_generate_build_shopping_list(
                    db=db,
                    build_name=str(a.get("build_name") or ""),
                    budget_tier=str(a.get("budget_tier") or "mid"),
                    items=a.get("items"),
                    use_latest_build=bool(a.get("use_latest_build", True)),
                    compare_my_character=bool(a.get("compare_my_character", True)),
                    enforce_wearable_now=a.get("enforce_wearable_now"),
                    extra_attr_reqs=a.get("extra_attr_reqs"),
                    live_search=bool(a.get("live_search", True)),
                )
                return json.dumps(res, ensure_ascii=False)
            return orig_dispatch(db, name, args)

        wrapped_dispatch._p2f_shopping_wrapped = True  # type: ignore[attr-defined]
        agent_demo.dispatch_tool = wrapped_dispatch
        multi_agent.dispatch_tool = wrapped_dispatch
        if hasattr(web_ui, "dispatch_tool"):
            web_ui.dispatch_tool = wrapped_dispatch

    if not getattr(agent_demo.build_system_prompt, "_p2f_shopping_wrapped", False):
        orig_prompt = agent_demo.build_system_prompt

        def wrapped_prompt(*args: Any, **kwargs: Any) -> str:
            base = orig_prompt(*args, **kwargs)
            addon = (
                "\n\n【国服市集购物清单、帕累托比价与预算内多选背包最优求解 (`optimize_budget_purchase` / `generate_build_shopping_list`)】\n"
                "- 当用户给了明确预算（如「我有 200E / 3D 预算怎么买最划算」「帮我比价/挑性价比最高的装备」）时，**必须调用 `optimize_budget_purchase`**（实盘抓前 10 件挂单做帕累托前沿比价 + 多选背包精确求解 + 买成品 vs 自做对比）。\n"
                "- 当用户只问全套参考造价与市集采购清单（不限预算）时，调用 `generate_build_shopping_list`。\n"
                "- 若核心技能宝石有额外三维要求，传 extra_attr_reqs。只买指定部位时传 buy_slots。副套功能位用 swap_roles 传底材、技能和命中回复或偷取条件。采购面板单独展示结果，聊天只简述策略或报错，不重复清单或链接。\n"
            )
            return base + addon

        wrapped_prompt._p2f_shopping_wrapped = True  # type: ignore[attr-defined]
        agent_demo.build_system_prompt = wrapped_prompt
        if hasattr(web_ui, "build_system_prompt"):
            web_ui.build_system_prompt = wrapped_prompt

    # 4. 自动挂载第 5 位专职专家「🛒 采购与预算优化专家」及 MCKP 预算背包求解器
    try:
        import p2f_procurement_expert
        p2f_procurement_expert.install_into_p2f()
    except Exception as _pe:
        try:
            print(f"[采购专家] 挂载跳过: {_pe}", flush=True)
        except Exception:
            pass

    # 3. 拦截单 Agent 与多专家出口：凡是本轮调过购物清单但大模型/汇总器把国服市集 URL 裁掉的，100% 自动原样附在回答末尾，并落盘会话审计日志！
    if hasattr(multi_agent, "run_multi_agent") and not getattr(multi_agent.run_multi_agent, "_p2f_shopping_wrapped", False):
        orig_rma = multi_agent.run_multi_agent

        def wrapped_rma(*args: Any, **kwargs: Any):
            t0 = time.time()
            res = orig_rma(*args, **kwargs)
            res = _attach_shopping_table_if_stripped(res, t0)
            try:
                import p2f_build_importer as _bi_aud
                u_msgs = args[1] if len(args) > 1 else kwargs.get("user_messages")
                _bi_aud.record_chat_audit("multi_agent", u_msgs, res)
            except Exception:
                pass
            return res

        wrapped_rma._p2f_shopping_wrapped = True  # type: ignore[attr-defined]
        multi_agent.run_multi_agent = wrapped_rma
        if hasattr(web_ui, "run_multi_agent"):
            web_ui.run_multi_agent = wrapped_rma

    if hasattr(web_ui, "run_chat") and not getattr(web_ui.run_chat, "_p2f_shopping_wrapped", False):
        orig_rc = web_ui.run_chat

        def wrapped_rc(*args: Any, **kwargs: Any):
            t0 = time.time()
            res = orig_rc(*args, **kwargs)
            res = _attach_shopping_table_if_stripped(res, t0)
            try:
                import p2f_build_importer as _bi_aud
                u_msgs = args[0] if len(args) > 0 else kwargs.get("user_messages")
                _bi_aud.record_chat_audit("single_agent", u_msgs, res)
            except Exception:
                pass
            return res

        wrapped_rc._p2f_shopping_wrapped = True  # type: ignore[attr-defined]
        web_ui.run_chat = wrapped_rc
