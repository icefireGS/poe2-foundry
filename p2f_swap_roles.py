"""Evidence-backed utility weapons. Never attribute their effects to the active set."""
import json
import re
import xml.etree.ElementTree as ET
from functools import lru_cache
from pathlib import Path

import p2f_weapon_market as market
import p2f_weapon_sets as ws

STATS = {
    "击中回血": ("821021828", "2797971005"),
    "物理生命偷取": ("55876295", "2557965901"),
    "物理魔力偷取": ("669069897", "707457662"),
    "攻速": ("681332047",),
    "命中": ("691932474", "803737631"),
}
PATTERNS = {
    "击中回血": r"每击中一名敌人获得\s*\d+\s*点生命|Life per Enemy Hit",
    "物理生命偷取": r"物理(?:攻击)?伤害的\s*[\d.]+%\s*转化为生命偷取|Physical (?:Attack )?Damage as Life",
    "物理魔力偷取": r"物理(?:攻击)?伤害的\s*[\d.]+%\s*转化为魔力偷取|Physical (?:Attack )?Damage as Mana",
    "攻速": r"攻击速度提高|increased Attack Speed",
    "命中": r"\+\d+\s*命中值|\+\d+ to Accuracy Rating",
}
EFFECTS = {"type": "array", "items": {"type": "string", "enum": list(STATS)}}
PARAM = {
    "type": "array",
    "description": "专家确认的副套功能位。按目标技能来源和实际伤害类型填写。招架须由底材提供。击回、物理吸血、物理吸魔不可混用。must 是物品必备效果，prefer 是优先级从高到低的偏好。只有用户要求必须购买才同时传 required_slots。",
    "items": {"type": "object", "properties": {
        "slot": {"type": "string", "enum": list(ws.SWAPS)},
        "base": {"type": "string", "description": "目标武器底材中英文名"},
        "skill": {"type": "string", "description": "底材自带技能中文名，无则留空"},
        "must": EFFECTS, "prefer": EFFECTS,
    }, "required": ["slot", "base"]},
}


@lru_cache(maxsize=1)
def bases():
    rows = {}
    for line in (Path(__file__).parent / "output/bases/poe2_bases.jsonl").read_text(encoding="utf8").splitlines():
        row = json.loads(line)
        if row.get("category") in market.CATEGORIES:
            for key in ("name", "name_en"):
                if row.get(key):
                    rows[row[key]] = row
    return rows


def validate(rows):
    if not isinstance(rows, list):
        raise ValueError("功能武器配置必须为列表")
    result = {}
    for row in rows:
        if not isinstance(row, dict) or row.keys() - PARAM["items"]["properties"].keys():
            raise ValueError("功能武器配置无效")
        slot = row.get("slot")
        base = bases().get(str(row.get("base")))
        if slot not in ws.SWAPS or slot in result or not base:
            raise ValueError("请核对功能武器部位、底材及重复配置")
        skill = row.get("skill", "")
        if not isinstance(skill, str) or (skill and skill not in base.get("granted_skills", [])):
            raise ValueError("功能武器底材未提供指定技能")
        must, prefer = row.get("must", []), row.get("prefer", [])
        if not all(isinstance(group, list) and all(isinstance(v, str) and v in STATS for v in group)
                   for group in (must, prefer)) or not (must or skill):
            raise ValueError("功能武器须明确底材技能或必备效果")
        result[slot] = dict(base=base["name"], category=base["category"], skill=skill,
                            must=list(dict.fromkeys(must)), prefer=[v for v in dict.fromkeys(prefer) if v not in must])
    return result


def infer(entry, xml):
    """Infer only a verified granted Parry on the exact target slot, never from global weights."""
    slot = entry.get("slot")
    if not xml or slot not in ws.SWAPS or entry.get("weapon") or str(entry.get("rarity")).lower() != "rare":
        return
    base = bases().get(entry.get("base_type"))
    if not base or "招架" not in base.get("granted_skills", []):
        return
    try:
        target = ws.describe(ET.fromstring(xml))
    except (ET.ParseError, ValueError, AttributeError):
        return
    if base["name_en"] not in target["weapons"].get(slot, "").split(" / "):
        return
    if not any(g["enabled"] and g.get("slot") == slot and g.get("source")
               and g["flags"].get(ws.hand_set(slot)) and g["skill"] in ("Parry", "招架")
               for g in target["groups"]):
        return
    effects = [k for k, pattern in PATTERNS.items() if re.search(pattern, " ".join(entry.get("mods", [])), re.I)]
    return validate([dict(slot=slot, base=base["name"], skill="招架", prefer=effects)])[slot]


def effects(o):
    ids = {str(sid).split("stat_")[-1] for sid in o.get("mod_ids") or [] if sid}
    text = " ".join(o.get("mods") or [])
    physical = (o.get("weapon") or market.panel(o.get("props"))).get("pdps", 0) > 0
    return {k for k, pattern in PATTERNS.items()
            if (not k.startswith("物理") or physical) and (ids.intersection(STATS[k]) or re.search(pattern, text, re.I))}


def eligible(role, o):
    name = o.get("live_base_type") or o.get("base_type") or re.split(r"[（(]", o.get("name", ""))[-1].strip(" ）)")
    base = bases().get(name)
    if not base or base["category"] != role["category"]:
        return False
    if role["skill"]:
        if role["skill"] not in base.get("granted_skills", []):
            return False
    elif base["name"] != role["base"]:
        return False
    return set(role["must"]).issubset(effects(o))


def score(role, o, state):
    if not eligible(role, o):
        return 0
    hits = effects(o)
    bonus = sum(8 / (i+1) for i, k in enumerate(role["prefer"]) if k in hits)
    # A simple utility weapon should not consume a large share of the budget.
    # Subtract price pressure even when the empty slot has zero score.
    unit = state["div"]
    if state.get("budget") is not None:
        unit = min(unit, state["budget"] / 10)
    fraction = float(o.get("price_ex") or 0) / max(unit, 1)
    return (30 + bonus) / (1 + 10 * fraction) - 40 * fraction


def queries(role, level):
    def condition(key):
        return dict(type="count", value={"min": 1}, filters=[
            dict(id="explicit.stat_" + sid, value={"min": 0.01}) for sid in STATS[key]])
    filters = dict(type_filters=dict(filters=dict(category={"option": "weapon." + market.CATEGORIES[role["category"]]},
                                                   rarity={"option": "nonunique"})))
    if level:
        filters["req_filters"] = dict(filters=dict(lvl={"max": level}))
    required = [condition(k) for k in role["must"]]
    query = dict(status={"option": "any"}, filters=filters, stats=required)
    if not role["skill"]:
        query["type"] = role["base"]
    # Query the cheapest functional floor and a recovery-focused pool separately.
    yield dict(query=query, sort={"price": "asc"})
    if role["prefer"]:
        yield dict(query=dict(query, stats=required + [condition(k) for k in role["prefer"][:2]]),
                   sort={"price": "asc"})


def effective(role, state):
    # A physical weapon panel is insufficient if a locked shared item forbids physical hits.
    forbidden = any(
        str(m).strip() in ("火之化身", "Avatar of Fire", "Deal no Non-Fire Damage", "无法造成非火焰伤害")
        for b in state["bundles"] if b["slot"] not in ws.SWAPS and b["lock"] is not None
        for m in b["options"][b["lock"]].get("mods", [])
    )
    if not forbidden:
        return role
    leech = {"物理生命偷取", "物理魔力偷取"}
    if leech.intersection(role["must"]):
        raise ValueError("锁定装备禁止物理伤害，无法满足物理偷取要求。请核对功能位需求。")
    return dict(role, prefer=[k for k in role["prefer"] if k not in leech])


def label(role, o):
    if not role:
        return ""
    hits = effects(o)
    parts = [role["skill"] or role["base"]] + [k for k in role["must"] + role["prefer"] if k in hits]
    return "功能位 · " + " / ".join(parts) + ("（偷取需实际造成物理伤害）" if any("偷取" in k for k in parts) else "")
