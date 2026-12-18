"""Shared equipment floors and bounded cross-slot market searches."""

import re
import math
from copy import deepcopy
from collections import defaultdict

PANELS = {
    "spirit": ("精魂", "Spirit"),
    "life": ("生命", "Life"),
    "armour": ("护甲", "Armour"),
    "es": ("能量护盾", "EnergyShield"),
}
SKILLS = {
    "melee": ("近战", "Melee"),
    "spell": ("法术", "Spell"),
    "projectile": ("投射物", "Projectile"),
    "all": ("", ""),
}
RES = {"fire": "火焰", "cold": "冰霜", "light": "闪电", "chaos": "混沌"}
LABELS = {
    **{k: v[0] for k, v in PANELS.items()},
    **{k: (v[0] or "全部") + "技能等级加成" for k, v in SKILLS.items()},
    **{k: v + "总抗%" for k, v in RES.items()},
}
PARAM = dict(
    type="object",
    additionalProperties=False,
    description="第一武器组整套换装后最低面板总值，非增量。技能填装备累计加成，通用等级计入对应类别。按用户需求或已确认的构筑门槛填写，勿指定由哪个部位提供，勿猜数值。",
    properties={
        k: dict(type="integer", minimum=0, maximum=100000, description=v) for k, v in LABELS.items()
    },
)


def validate(values):
    if not isinstance(values, dict) or any(
        k not in LABELS or type(v) is not int or not 0 <= v <= 100000 for k, v in values.items()
    ):
        raise ValueError("整套需求请填写 0–100000 的整数。")
    return {k: v for k, v in values.items() if v}


def contributions(lines):
    result = defaultdict(int)
    fields = {"Spirit": "spirit", "maximum Life": "life", "Armour": "armour", "maximum Energy Shield": "es"}
    for line in lines:
        match = re.fullmatch(r"([+-]?\d+) to (.+)", line.strip())
        if not match:
            continue
        val, kind = int(match[1]), match[2]
        if kind in fields:
            result[fields[kind]] += val
        for k, (_, name) in SKILLS.items():
            if kind in ("Level of all Skills", f"Level of all {name} Skills"):
                result[k] += val
    return dict(result)


def configure(s, char, translated, slots):
    floors = s["floors"]
    if not floors:
        return
    totals = defaultdict(int)
    for b in s["bundles"]:
        if b["slot"] not in slots:
            continue
        for o in b["options"].values():
            o["global_stats"] = contributions(translated(o))
        for k, v in b["options"][""]["global_stats"].items():
            totals[k] += v
    for k, (cn, _) in PANELS.items():
        raw = str((char.get("panelStats") or {}).get(cn, "")).replace(",", "")
        if raw.isdigit():
            totals[k] = int(raw)
        elif k in floors:
            s["notice"] += cn + "缺少现穿面板，仅按装备合计预筛。"
    s["global_base"] = dict(totals)


def add_constraints(s, model, lp, choices, stats, aug_vars):
    expressions = {}
    for k, target in s.get("floors", {}).items():
        if k in RES:
            expr = stats[k]
        else:
            expr = lp.LpAffineExpression(constant=s["global_base"].get(k, 0))
            for b, available in zip(s["bundles"], choices.values()):
                opts = b["options"]
                base = opts[""].get("global_stats", {}).get(k, 0)
                for key, x in available.items():
                    expr += (opts[key].get("global_stats", {}).get(k, 0) - base) * x
            for _, quantities, _ in aug_vars:
                for count, gem in quantities:
                    expr += contributions(gem["pob_line"].splitlines()).get(k, 0) * count
        model += expr >= target
        expressions[k] = expr
    return expressions


def matrix(db):
    """Use the local ordinary affix tiers as search hints only. Listings decide feasibility."""
    result = {}
    for m in getattr(db, "mods", []):
        if m.get("source") != "基础":
            continue
        slot = m["category_group"]
        if slot == "饰品":
            slot = m["category"]
        if slot in ("单手武器", "双手武器"):
            slot = "主手武器"
        text = m["text"]
        for k, pattern in (
            ("spirit", r"\+[\d()—-]+ 精魂"),
            ("life", r"\+[\d()—-]+ 生命上限"),
            *((k, "所有" + v[0] + r"技能等级 \+\d+") for k, v in SKILLS.items()),
        ):
            if re.fullmatch(pattern, text):
                row = result.setdefault(slot, {})
                row[k] = max(row.get(k, 0), *map(int, re.findall(r"\d+", text)))
                break
    return result


def directions(s, smap, match, feedback=False, incumbent=None):
    """One query per direction. Keep category, level cap and listing filters."""
    floors = s["floors"]
    providers = defaultdict(list)
    rows = {}
    for i, b in enumerate(s["bundles"]):
        if (
            b["lock"] is not None
            or b["entry"].get("weapon")
            or not b.get("query")
            or str(b["entry"].get("rarity") or "rare").lower() != "rare"
        ):
            continue
        slot = b["slot"]
        caps = s.get("matrix", {}).get("戒指" if slot in ("左戒", "右戒") else slot, {})
        if not caps:
            continue
        rows[i] = caps
        for k in floors:
            if k in caps:
                providers[k].append(i)

    def complement(i):
        # Keep the best complete basket fixed except for this slot. Ask for exactly its
        # missing contribution, so a 43 + 17 split can compete with 60 + 0 or 30 + 30.
        if not incumbent:
            return []
        b=s["bundles"][i]
        old=b["options"][incumbent["ids"][i]]
        mods=[]
        for k, target in floors.items():
            current=incumbent["achieved"][k]
            amount=old.get("global_stats",{}).get(k,0)
            if k in RES:
                amount=old["own"].get(k,0)
            missing=math.ceil(target-current+amount)
            if missing<=0:
                continue
            if k in RES:
                mods.append(f"+{missing}% {RES[k]}抗性")
            elif k not in rows[i]:
                continue
            elif k in SKILLS:
                mods.append(f"所有{SKILLS[k][0]}技能等级 +{missing}")
            elif k in ("spirit","life"):
                mods.append(f"+{missing} "+("精魂" if k=="spirit" else "生命上限"))
        return mods[:4]

    def cheapest(i, k):
        return min(
            (
                o.get("price_ex", 0) / o["global_stats"][k]
                for key, o in s["bundles"][i]["options"].items()
                if key not in s["excluded"] and o.get("global_stats", {}).get(k, 0) > 0
            ),
            default=float("inf"),
        )

    def amount(i, k):
        removed = sum(
            s["bundles"][j]["options"][""].get("global_stats", {}).get(k, 0) for j in providers[k]
        )
        need = max(1, floors[k] - s["global_base"].get(k, 0) + removed)
        return min(rows[i][k], need)

    variants = []
    for i, caps in rows.items():
        b = s["bundles"][i]
        skills = [
            f"所有{SKILLS[k][0]}技能等级 +{amount(i, k)}" for k in floors if k in SKILLS and k in caps
        ]
        spirit = [f"+{amount(i, 'spirit')} 精魂"] if "spirit" in floors and "spirit" in caps else []
        life = (
            [f"+{max(1, amount(i, 'life') // 2)} 生命上限"] if "life" in floors and "life" in caps else []
        )
        resist = max(
            RES,
            key=lambda k: (
                floors.get(k, 75 if k != "chaos" else 0) - s["base"][k] + b["options"][""]["own"][k]
            ),
        )
        gap = (
            floors.get(resist, 75 if resist != "chaos" else 0)
            - s["base"][resist]
            + b["options"][""]["own"][resist]
        )
        res = [f"+{min(35, max(1, round(gap)))}% {RES[resist]}抗性"] if gap > 0 else []
        if not feedback:
            sets = [skills or spirit or life or res, spirit + skills, life + skills + res, spirit]
        else:
            # Concentrate a contested stat on the lowest observed price per point.
            cheap = spirit and i == min(providers["spirit"], key=lambda j: cheapest(j, "spirit"))
            split = [f"+{max(1, amount(i, 'spirit') // 2)} 精魂"] if spirit else []
            sets = [complement(i), (spirit if cheap else skills) + life + res, split + life, res or life]
        for rank, mods in enumerate(sets):
            filters = []
            for mod in mods:
                sid, val = match(mod, smap, 1)
                if sid and val:
                    filters.append(dict(id=sid, value={"min": val}))
            if not filters:
                continue
            query = deepcopy(b["query"])
            q = query["query"]
            if b["slot"] not in ("主手武器", "副手"):
                q.pop("term", None)
            q["stats"] = [dict(type="and", filters=filters)]
            variants.append((rank, 0 if skills or spirit else 1, i, query))
    for _, _, i, q in sorted(variants, key=lambda x: x[:3]):
        yield i, q


def verify(s, p):
    after = p.get("pob", {}).get("after") or {}
    actual = after.get("metrics") or {}
    totals = after.get("resTotal") or []
    failures = []
    info = []
    for k, v in s.get("floors", {}).items():
        value = None
        if k in PANELS:
            value = actual.get(PANELS[k][1])
        if k in RES and len(totals) > list(RES).index(k):
            value = totals[list(RES).index(k)]
        source = "PoB" if value is not None else ("装备" if k in SKILLS else "估算")
        if value is None:
            value = p["achieved"][k]
        info.append(dict(key=k, label=LABELS[k], value=value, target=v, source=source))
        if value < v:
            failures.append(f"{LABELS[k]} {value:g} < {v}")
    if not s.get("jewels_only"):
        for k, v in zip(("fire", "cold", "light"), totals):
            predicted = (p.get("stats") or {}).get(k, 0)
            if not s.get("floors") and (predicted < 75 or k in (s.get("manualRes") or {})):
                continue
            if v is not None and v < 75 and s.get("floors", {}).get(k, 0) < 75:
                failures.append(f"{LABELS[k]} {v:g} < 75")
    if "spirit" in s.get("floors", {}) and (actual.get("SpiritUnreserved") or 0) < 0:
        failures.append("目标技能精魂不足")
    p["checks"] = info
    return failures
