"""Read P2V's published snapshots locally. Profiles are suggestions, never constraint inputs."""

import datetime as dt
from functools import lru_cache, wraps
import json
from pathlib import Path
import re
import time

ROOT = Path(__file__).resolve().parent
from p2f_paths import P2V_ROOT as VAULT
SEASON = "Conquerors of Wraeclast"
TOOL = "lookup_build_profiles"
RULE = "P2V 国际服画像只用于提出构筑方向，按用户意图、当前 PoB 与本地机制核实。不可据此锁天赋、设置采购硬门槛、改动已锁装备或断言价格。升华占比不代表技能使用率。"
TERMS = dict(
    accuracy="命中",
    attack_speed="攻击速度",
    attr_single="单属性",
    chaos_damage="混沌伤害",
    chaos_level="混沌技能等级",
    crit_chance="暴击率",
    crit_damage="暴击伤害",
    ele_flat_cold="冰霜点伤",
    ele_flat_fire="火焰点伤",
    ele_flat_light="闪电点伤",
    ele_res_single="单元素抗性",
    es_flat="固定能盾",
    es_pct="百分比能盾",
    evasion_flat="固定闪避",
    evasion_pct="百分比闪避",
    life="生命",
    minion_damage="召唤生物伤害",
    movement_speed="移速",
    phys_flat="物理点伤",
    phys_hybrid="物理与命中复合",
    phys_pct="物理伤害提高",
    skill_level_melee="近战技能等级",
    skill_level_minion="召唤技能等级",
    skill_level_proj="投射物技能等级",
    skill_level_spell="法术技能等级",
    spell_damage="法术伤害",
    spirit="精魂",
    trap_damage="陷阱伤害",
    trap_level="陷阱技能等级",
    trap_recovery="陷阱冷却回复",
    cast_speed="施法速度",
    mana_regen="魔力回复",
    leech="偷取",
    aoe="范围效果",
)
SCHEMA = {
    "type": "function",
    "function": {
        "name": TOOL,
        "description": "查国际服 BD 画像与部位词缀。cn_ladder=true 单独查 52BD 国服天梯统计，技能和升华用中文全名，不能查部位。可只给技能或升华，空参数浏览流派。没有匹配时不要套用其他 BD。",
        "parameters": {
            "type": "object",
            "properties": {
                k: {"type": "string", "description": v}
                for k, v in [
                    ("skill", "主技能中英文名"),
                    ("ascendancy", "升华中英文名"),
                    ("slot", "部位或底材类别，如头盔、双手剑、弓"),
                ]
            },
        },
    },
}


SCHEMA["function"]["parameters"]["properties"]["cn_ladder"] = {
    "type": "boolean", "description": "仅查国服 WeGame 普通天梯的升华与主技能分布"
}


RANK_TOOL = "find_wegame_builds"
RANK_SCHEMA = {
    "type": "function",
    "function": {
        "name": RANK_TOOL,
        "description": "按升华在瓦尔克拉斯征服者国服普通天梯查公开分享链接。默认65至75级，毕业参考可查90至100级。",
        "parameters": {"type": "object", "required": ["ascendancy"], "properties": {
            "ascendancy": {"type": "string", "description": "升华职业全名，如 Amazon 或 Chronomancer"},
            "min_level": {"type": "integer", "minimum": 1, "maximum": 100},
            "max_level": {"type": "integer", "minimum": 1, "maximum": 100},
            "skill_id": {"type": "string", "description": "可选，WeGame 榜单原始技能 ID，如 ice_shot"},
        }},
    },
}


def read(path):
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
        return data if isinstance(data, dict) else {}
    except (ValueError, OSError):
        return {}


@lru_cache(maxsize=1)
def classes():
    tree = read(ROOT / "output/passive_tree/poe2_passive_graph.json")
    result = {}
    for group in tree.get("class_groups", []):
        for a in group["ascendancies"]:
            en, _, cn = a["name"].partition("(")
            result[cn.rstrip(")")] = en
    return result


# Only expose ordinary affixes to the build planner. Special crafts need separate evidence.
PATTERNS = dict(
    accuracy="命中值",
    attack_speed="攻击速度提高",
    attr_single="(?:力量|智慧|敏捷)$",
    chaos_damage="混沌伤害提高",
    chaos_level="混沌法术技能等级",
    crit_chance="暴击率提高",
    crit_damage="暴击伤害加成",
    ele_res_single="火焰抗性|冰霜抗性|闪电抗性",
    es_flat="能量护盾上限$",
    es_pct="能量护盾(?:上限)?提高",
    evasion_flat="闪避值$",
    evasion_pct="闪避值提高",
    life="生命上限",
    minion_damage="召唤生物的伤害提高",
    movement_speed="移动速度提高",
    phys_flat="附加.*物理伤害",
    phys_hybrid="物理伤害提高.*命中",
    phys_pct="物理伤害提高",
    skill_level_melee="近战技能等级",
    skill_level_minion="召唤生物技能等级",
    skill_level_proj="投射物技能等级",
    skill_level_spell="所有法术技能等级",
    spell_damage="法术伤害总增|法术伤害提高",
    spirit="精魂",
    trap_damage="陷阱伤害提高",
    trap_level="陷阱技能等级",
    trap_recovery="投掷陷阱冷却回复",
    cast_speed="施法速度提高",
    mana_regen="魔力再生率",
    leech="偷取",
    aoe="效果区域",
    ele_flat_cold="附加.*冰霜伤害",
    ele_flat_light="附加.*闪电伤害",
    ele_flat_fire="附加.*火焰伤害",
)


@lru_cache(maxsize=1)
def ordinary():
    pool = {}
    try:
        with (ROOT / "output/poe2_mods.jsonl").open(encoding="utf8") as f:
            for line in f:
                m = json.loads(line)
                if m.get("source_key") != "normal" or "在场的友军" in m["text"]:
                    continue
                pool.setdefault(m["category"].split("(")[0], set()).add(
                    re.sub(r"[()0-9—]+", "#", m["text"])
                )
    except (ValueError, KeyError, OSError, TypeError):
        return {}
    return {
        slot: {k for k, rx in PATTERNS.items() if any(re.search(rx, m) for m in texts)}
        for slot, texts in pool.items()
    }


def published_records():
    base = read(VAULT / "meta_builds.json")
    files = [VAULT / "cache" / f"build_meta{s}.json" for s in ("", ".previous")]
    snap = {}
    for file in files:
        d = read(file)
        if (
            d.get("schema") == 1
            and d.get("season") == SEASON
            and isinstance(d.get("time"), int)
            and 0 < d["time"] <= time.time() + 300
            and isinstance(d.get("builds"), list)
            and d["builds"]
            and isinstance(d.get("shares"), dict)
        ):
            snap = d
            break
    rows = []
    for auto, data in [(False, base), (True, snap)]:
        if not auto and data.get("version") != "1.0":
            continue
        if not isinstance(data.get("builds"), list):
            continue
        for row in data["builds"]:
            try:
                asc, skill = row["name"].split(" · ")
                en = classes()[asc]
                key = re.sub("[^a-z0-9]+", "-", en.lower()).strip("-")
                if auto and row["guide"] != key:
                    continue
                slots = {
                    s: [TERMS[k] for k in keys if k in ordinary().get(s, ())]
                    for s, keys in row["slots"].items()
                }
                slots = {s: v for s, v in slots.items() if v}
                if not slots or not isinstance(row["skill"], str):
                    continue
                link = (
                    "https://metabot.gg/en/path-of-exile-2/builds/" + key
                    if auto
                    else data["sources"][row["source"]]
                )
                stamp = dt.date.fromtimestamp(data["time"]).isoformat() if auto else data["as_of"]
                rows.append(
                    dict(
                        name=row["name"],
                        variant=row["variant"],
                        skill=skill,
                        english=row["skill"].replace("_", " "),
                        ascendancy=asc,
                        asc_en=en,
                        slots=slots,
                        source=link,
                        date=stamp,
                        origin="攻略推导" if auto else "基础模板",
                        asc_share_pct=snap.get("shares", {}).get(key)
                        if time.time() - snap.get("time", 0) < 172800
                        else None,
                    )
                )
            except (ValueError, TypeError, KeyError, AttributeError, OverflowError, OSError):
                continue
    return rows


def records():
    from p2f_ninja_samples import observations

    return [*observations(), *published_records()]


def exact(value, *aliases):
    return str(value).replace("_", " ").casefold().strip() in {a.casefold() for a in aliases}


def lookup(skill="", ascendancy="", slot=""):
    result = []
    for row in records():
        if skill and not exact(skill, row["skill"], row["english"]):
            continue
        if ascendancy and not exact(ascendancy, row["ascendancy"], row["asc_en"]):
            continue
        if slot:
            row["slots"] = {k: v for k, v in row["slots"].items() if slot in k}
            if not row["slots"]:
                continue
        if not (skill or ascendancy or slot):
            row = {k: row[k] for k in ("name", "variant", "asc_share_pct")}
        result.append(row)
    return {"rule": RULE, "profiles": result}


def mentions(text, alias):
    if alias.isascii():
        return bool(re.search(r"(?<![A-Za-z])" + re.escape(alias) + r"(?![A-Za-z])", text, re.I))
    return alias in text


def from_build(parsed):
    overview = parsed.get("overview") or {}
    idx = overview.get("main_socket_group")
    asc = str(overview.get("ascendancy") or "")
    groups = parsed.get("skill_groups") or []
    verified = [
        g for g in groups if g.get("enabled", True) and g.get("role_tag") == "【PoB2实算主输出技能】"
    ]
    if not asc or len(verified) > 1:
        return []
    if not verified and (not idx or any("技能" in x for x in (parsed.get("export_warnings") or []))):
        return []
    for group in verified or groups:
        if not verified and (str(group.get("pob_group_idx")) != str(idx) or not group.get("enabled", True)):
            continue
        gems = [
            str(g.get("name") or g.get("raw_name") or "")
            for g in (group.get("gems") or [])
            if g.get("enabled", True)
        ]
        if not gems:
            return []
        out = []
        for row in records():
            if not any(mentions(asc, x) for x in (row["ascendancy"], row["asc_en"])):
                continue
            names = re.split(r"[()（）]", gems[0])
            if not any(exact(x, row["skill"], row["english"]) for x in names):
                continue
            if row.get("experts"):
                out.append(row)
                continue
            if row["english"] == "Eviscerate":
                equipment = parsed.get("equipped_items") or {}
                slot = {"1": "Weapon 1", "2": "Weapon 1 Swap", "3": "Weapon 1 Set 3"}.get(
                    str(overview.get("weapon_set", "1"))
                )
                weapon = equipment.get(slot) or {}
                description = (
                    str(weapon.get("name", "")) + " " + " ".join(map(str, weapon.get("mods") or []))
                )
                if re.search(
                    r"Oro['’]s Sacrifice|欧罗的贡品|欧罗的献祭|No Physical Damage|没有物理伤害",
                    description,
                    re.I,
                ):
                    row["variant"] = "当前武器无物理伤害，排除高物伤双手剑模板"
                    row["slots"] = {}
                    row["check"] = "以本档案为准，用 PoB 核对主手各伤害类型、转化和辅助收益。"
                    out.append(row)
                    continue
            if ("物理" in row["variant"] or "物伤" in row["variant"]) and re.search(
                "元素军械|元素穿透|Elemental Armament|Elemental Penetration", " ".join(gems), re.I
            ):
                row["check"] = "主连有元素辅助，先核实伤害转换、点伤和穿透收益，不能照搬物理模板。"
            out.append(row)
        return out
    return []


def hint(rows):
    if not rows:
        return ""
    lines = ["【P2V 构筑参考】" + RULE]
    for r in rows[:3]:
        parts = "；".join(
            slot + ("曾使用" if r.get("experts") else "可考察") + "、".join(v[:4])
            for slot, v in r["slots"].items()
        )
        lines.append(f"{r['name']}（{r['variant']}，{r['date']}） {parts} {r.get('check', '')}")
    return "\n".join(lines)


def prompt_hint(history):
    q = next((m.get("content") for m in reversed(history) if m.get("role") == "user"), "")
    if not isinstance(q, str) or "【P2V 构筑参考】" in q or "【主技能】" in q:
        return ""
    q = q.split("\n只回答你负责的领域")[0][:600]
    if re.search("不要参考|不用参考|忽略画像|不参考|不要套用", q):
        return ""
    if not re.search("BD|构筑|流派|配装|开荒|装备|玩法|怎么配|怎么玩|天赋|搭配", q, re.I):
        return ""
    rows = records()
    asc = {cn for cn, en in classes().items() if mentions(q, cn) or mentions(q, en)}
    hits = [r for r in rows if mentions(q, r["skill"]) or mentions(q, r["english"])]
    if hits:
        return hint([r for r in hits if not asc or r["ascendancy"] in asc])
    if asc and re.search("推荐|选什么|玩什么|有哪些|流派选择", q):
        return hint([r for r in rows if r["ascendancy"] in asc])
    return ""


def dispatch_wrapper(original):
    @wraps(original)
    def dispatch(db, name, args):
        if name == RANK_TOOL:
            import p2f_wegame_ladder as ladder
            try:
                return json.dumps(ladder.search(args or {}), ensure_ascii=False)
            except (OSError, ValueError, KeyError, TypeError, AttributeError):
                return json.dumps({"error": "国服天梯查询失败，请核实升华、等级和赛季，或提供公开分享链接。"}, ensure_ascii=False)
        if name == TOOL:
            params = args or {}
            if params.get("cn_ladder") is True:
                from p2f_cn_ladder import lookup as cn_lookup
                info = ({"error": "国服天梯不提供装备词缀，请移除 slot"}
                        if params.get("slot") else cn_lookup(
                            str(params.get("skill") or "").strip(), str(params.get("ascendancy") or "").strip()))
                return json.dumps(info, ensure_ascii=False)
            return json.dumps(
                lookup(**{k: str(params.get(k) or "").strip() for k in ("skill", "ascendancy", "slot")}),
                ensure_ascii=False,
            )
        return original(db, name, args)

    return dispatch


def prepare_wrapper(original):
    @wraps(original)
    def prepare(system_text, history, *args, **kwargs):
        ref = prompt_hint(history)
        note = "\n国服公开角色用 find_wegame_builds，仅可作参考目标。国服流派热度用 lookup_build_profiles(cn_ladder=true)，仅供参考。" + RULE
        return original(system_text + note + ("\n" + ref if ref else ""), history, *args, **kwargs)

    return prepare


def install():
    import agent_demo, multi_agent, web_ui

    if TOOL in multi_agent.TOOLS_BY_NAME:
        return
    for name, schema in ((TOOL, SCHEMA), (RANK_TOOL, RANK_SCHEMA)):
        agent_demo.TOOLS.append(schema)
        if web_ui.TOOLS is not agent_demo.TOOLS:
            web_ui.TOOLS.append(schema)
        multi_agent.TOOLS_BY_NAME[name] = schema
        for expert in multi_agent.EXPERT_META.values():
            if name not in expert["tools"]:
                expert["tools"].append(name)
    for module in (agent_demo, multi_agent, web_ui):
        module.dispatch_tool = dispatch_wrapper(module.dispatch_tool)
    for module in (multi_agent, web_ui):
        module.prepare_messages = prepare_wrapper(module.prepare_messages)
