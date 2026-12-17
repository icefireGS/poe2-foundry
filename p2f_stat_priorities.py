"""Measure marginal gains on one target skill, then search legal affixes by slot."""
import p2f_purchase_evidence as evidence
import math
import re
from functools import lru_cache

# Comparable single-affix examples, not synthetic equipment or hard minimum requirements.
PROBES = {
    "inc_fire": "10% increased Fire Damage",
    "inc_cold": "10% increased Cold Damage",
    "inc_light": "10% increased Lightning Damage",
    "inc_phys": "10% increased Physical Damage",
    "inc_chaos": "10% increased Chaos Damage",
    "inc_attack": "10% increased Attack Damage",
    "inc_ele_atk": "10% increased Elemental Damage with Attacks",
    "inc_melee": "10% increased Melee Damage",
    "inc_spell": "10% increased Spell Damage",
    "attack_speed": "10% increased Attack Speed",
    "cast_speed": "10% increased Cast Speed",
    "plus_melee_lv": "+1 to Level of all Melee Skills",
    "plus_spell_lv": "+1 to Level of all Spell Skills",
    "plus_proj_lv": "+1 to Level of all Projectile Skills",
    "accuracy": "+100 to Accuracy Rating",
    "crit_chance": "10% increased Critical Hit Chance",
    "crit_multi": "10% increased Critical Damage Bonus",
    "life": "+100 to maximum Life",
    "es": "+60 to maximum Energy Shield",
    "armour": "20% increased Armour",
    "evasion": "20% increased Evasion Rating",
    **{"flat_" + k: f"Adds 10 to 15 {v} Damage to Attacks" for k, v in
       (("fire", "Fire"), ("cold", "Cold"), ("light", "Lightning"), ("phys", "Physical"), ("chaos", "Chaos"))},
}


@lru_cache(maxsize=2)
def _run_batch(xml):

    scenarios = [dict(id="control")] + [dict(id=k, custom_mods=line) for k, line in PROBES.items()]
    result = evidence.batch(xml, scenarios, timeout_sec=20)
    if not result.get("ok"):
        raise RuntimeError("PoB 未完成词条试算")
    return result


def measure(xml):
    if not xml or "<Build" not in xml:
        return {}
    try:
        result = _run_batch(xml)
    except (RuntimeError, ValueError, OSError, TimeoutError):
        return {}
    batch = result.get("batch") or {}
    base = batch.get("control") or {}
    fields = ("dps_after", "ehp_after")

    def valid(row):
        return (row.get("main_skill") and row["main_skill"] == base.get("main_skill")
                and all(isinstance(row.get(k), (float, int)) and math.isfinite(row[k]) and row[k] > 0 for k in fields))

    if not result.get("ok") or not valid(base):
        return {}
    gains = {}
    for key in PROBES:
        row = batch.get(key) or {}
        if valid(row):
            d, e = [round(100 * (row[k] / base[k] - 1), 3) for k in fields]
            gains[key] = dict(dps=d, ehp=e, sample=PROBES[key])
    if not any(v["dps"] > 0 or v["ehp"] > 0 for v in gains.values()):
        return {}
    return dict(skill=base["main_skill"], gains=gains)


def calibrate(profile, evidence):
    if not evidence or profile.get("user_customized"):
        return
    weights = profile["stat_weights"]
    profile["marginal"] = evidence
    if any(evidence["gains"].get(k, {}).get("dps", 0) > 0 for k in ("crit_chance", "crit_multi")):
        profile["anti_mods"] = [m for m in profile.get("anti_mods", []) if m.get("mod") != "暴击率 / 暴击伤害加成"]
    for key, gain in evidence["gains"].items():
        if key not in weights:
            continue
        old = weights[key]
        best = max(gain["dps"], gain["ehp"])
        if best > 0 and min(gain["dps"], gain["ehp"]) >= 0:
            # Promote overlooked positive alternatives without letting tiny gains dominate.
            strength = min(2.3, 0.35 + 0.65 * math.sqrt(best))
            weights[key] = round(max(strength * 0.7, old * 0.45 + strength * 0.55), 2)
        elif best <= 0 and key.startswith(("inc_", "flat_")) and not (
                key.startswith("flat_") and str(profile.get("offense_archetype", "")).endswith(("_spell", "_minion"))):
            weights[key] = 0
        elif best <= 0 and key == "accuracy":
            weights[key] = min(old, 0.1)


# Each pattern must match an entire ordinary tier. Avoid matching conditionals and unrelated local stats.
TEMPLATES = {
    "#生命上限": "life", "#精魂": "spirit", "#能量护盾上限": "es", "能量护盾上限提高#%": "es",
    "护甲提高#%": "armour", "闪避值提高#%": "evasion", "移动速度提高#%": "boots_ms",
    "攻击速度提高#%": "attack_speed", "施法速度提高#%": "cast_speed",
    "攻击技能的元素伤害提高#%": "inc_ele_atk", "攻击伤害提高#%": "inc_attack",
    "近战伤害提高#%": "inc_melee", "法术伤害提高#%": "inc_spell",
    "暴击率提高#%": "crit_chance", "暴击伤害加成提高#%": "crit_multi",
    "点燃强度提高#%": "ignite_mag", "召唤生物的伤害提高#%": "inc_minion",
    **{"所有" + name + "技能等级#": "plus_" + key + "_lv" for name, key in
       (("近战", "melee"), ("法术", "spell"), ("投射物", "proj"), ("召唤生物", "minion"))},
}
for name, code in (("火焰", "fire"), ("冰霜", "cold"), ("闪电", "light"), ("物理", "phys"), ("混沌", "chaos")):
    TEMPLATES[name + "伤害提高#%"] = "inc_" + code
    TEMPLATES["攻击附加#-#基础" + name + "伤害"] = "flat_" + code
    TEMPLATES["攻击附加#-#" + name + "伤害"] = "flat_" + code


def normalize(text):
    text = re.sub(r"\(\d+(?:\.\d+)?[—-]\d+(?:\.\d+)?\)", "#", text)
    return re.sub(r"\s+|\+", "", re.sub(r"\d+(?:\.\d+)?", "#", text))


@lru_cache(maxsize=1)
def trade_templates():
    import p2f_purchase_preferences as prefs
    return {normalize(v["text"]): v["id"] for v in prefs.catalogue().values()
            if v["id"].startswith("explicit.") and normalize(v["text"]).removesuffix("(区域)") in TEMPLATES}


def providers(db):
    result = {}
    if not getattr(db, "mods", None):
        return result
    try:
        ids = trade_templates()
    except ValueError:
        return result
    for m in db.mods:
        if m.get("source") != "基础":
            continue
        slot = m.get("category_group")
        if slot == "饰品":
            slot = m.get("category")
        text = m.get("text", "")
        template = normalize(text)
        if template not in ids:
            continue
        numbers = [float(n) for n in re.findall(r"\d+(?:\.\d+)?", text)]
        if numbers:
            options = result.setdefault(slot, {})
            local = slot in ("手套", "头盔", "胸甲", "鞋子", "副手") and TEMPLATES[template] in ("armour", "evasion", "es")
            sid = ids.get(template + "(区域)", ids[template]) if local else ids[template]
            options[sid] = (TEMPLATES[template], max(options.get(sid, ("", 0))[1], sum(numbers)/len(numbers)))
    return result


def useful_res(values, profile):
    # Keep full uncapped totals for the solver. Only restrict the per-item score.
    caps = profile.get("res_caps", {})
    return {k: min(values[k], caps.get(k, math.inf)) for k in ("fire", "cold", "light", "chaos")}


def direct(payload, slot, profile, pool, patterns, templates):
    """Use the target as evidence, not as a mandatory intersection of its first rolls."""
    weights = profile.get("stat_weights") or {}
    q = payload["query"]
    stats = profile.get("item_stats")
    if (not weights and not stats) or q.get("name") or (q.get("term") and not stats):
        return payload
    slot = "珠宝" if "珠宝" in slot or "jewel" in slot.lower() else "戒指" if slot in ("左戒", "右戒") else slot
    options = pool.get(slot, {})
    ranked = {}
    defensive = {"life", "armour", "es", "evasion", "chaos_res", "resists", "block", "deflect"}

    def priority(key):
        weight = weights.get(key, 0)
        goal = profile.get("goal")
        if goal in ("offense", "defense") and key not in ("boots_ms", "spirit"):
            weight *= 1.25 if (key in defensive) == (goal == "defense") else 0.85
        return weight

    if stats:
        # These are base-class IDs, not the union of all jewels or armour variants.
        for sid, row in stats.items():
            key = row["key"]
            weight = row["weight"]
            if key and weights.get(key):
                weight *= priority(key) / weights[key]
            if weight < 0.5 or (key == "boots_ms" and slot != "鞋子"):
                continue
            if not row.get("reason") and key in ("resists", "chaos_res") and any(
                label in row["text"] and profile.get("res_caps", {}).get(code) == 0
                for label, code in (("火焰", "fire"), ("冰霜", "cold"), ("闪电", "light"), ("混沌", "chaos"))
            ):
                continue
            f = dict(id=sid)
            if row.get("remaining"):
                if row.get("minimum") is not None:
                    f["value"] = {"min": row["minimum"]}
            elif key and row["roll"] >= 1:
                f["value"] = {"min": max(1, int(row["roll"] * 0.45))}
            ranked[sid] = (weight, f)
        import p2f_affix_rules as rules
        filters = rules.shortlist(ranked.values(), stats, profile.get("affix_limits") or rules.limits({"slot": slot}))
        groups = [dict(type="count", value={"min": 2 if len(filters) >= 4 else 1}, filters=filters)]
        query = dict(q, stats=groups if filters else [])
        if profile.get("pool_jewel_type") and not query.get("type"):
            query.pop("term", None)
            query["type"] = profile["pool_jewel_type"]
        return dict(payload, query=query)

    for group in q.get("stats", []):
        for f in group.get("filters", []):
            sid = f["id"]
            text = templates.get(sid, "")
            key = options[sid][0] if sid in options else next((k for pattern, k in patterns if re.search(pattern, text)), "")
            element = next((k for label, k in (("火焰", "fire"), ("冰霜", "cold"), ("闪电", "light"), ("混沌", "chaos"))
                            if label in text and "抗性" in text), None)
            if element and profile.get("res_caps", {}).get(element) == 0:
                continue
            if key and weights.get(key, 0) > 0:
                ranked[sid] = (priority(key), f)
    for sid, (key, roll) in options.items():
        weight = priority(key)
        if key == "boots_ms" and slot != "鞋子":
            continue
        if weight < 0.5:
            continue
        minimum = max(1, int(roll * 0.45))
        ranked[sid] = (weight, dict(id=sid, value={"min": minimum}))
    if not options:
        # Unknown provider data must not turn a known zero-weight target into a requirement.
        kept = []
        for group in q.get("stats", []):
            if group.get("type") != "and":
                return payload
            for f in group.get("filters", []):
                text = templates.get(f["id"], "")
                key = next((k for pattern, k in patterns if re.search(pattern, text)), "")
                if not key or weights.get(key, 1) > 0:
                    kept.append(f)
        if not q.get("stats"):
            return payload
        return dict(payload, query=dict(q, stats=[dict(type="and", filters=kept)] if kept else []))
    choices = sorted(ranked.values(), key=lambda x: -x[0])[:5]
    filters = [f for _, f in choices]
    stats = [dict(type="count", value={"min": 2 if len(filters) >= 4 else 1}, filters=filters)] if filters else []
    return dict(payload, query=dict(q, stats=stats))
