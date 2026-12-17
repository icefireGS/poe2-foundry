"""Build one legal trade-stat vocabulary per base class before weighting a BD."""
from collections import defaultdict
from functools import lru_cache
import hashlib
import json
import math
from pathlib import Path
import re

import p2f_stat_priorities as priorities

ROOT = Path(__file__).resolve().parent / "output"
ALIASES = {"左戒": "戒指", "右戒": "戒指", "胸甲": "护甲", "翠绿": "翡翠"}
KEYS = {
    **priorities.TEMPLATES,
    "护甲与闪避提高#%": "armour", "#%的护甲同样作用于元素伤害": "armour_to_ele",
    "#%暴击伤害加成": "crit_multi", "所有元素抗性#%": "resists", "魔力再生率提高#%": "mana_regen",
    **{e+"抗性#%": "chaos_res" if e == "混沌" else "resists" for e in ("火焰", "冰霜", "闪电", "混沌")},
    **{"附加#-#"+e+"伤害": "flat_"+code for e, code in
       (("物理", "phys"), ("火焰", "fire"), ("冰霜", "cold"), ("闪电", "light"), ("混沌", "chaos"))},
    "#力量": "str_stack", "#敏捷": "dex_stack", "#智慧": "int_stack", "#命中值": "accuracy",
    "#魔力上限": "mana", "魔力再生速度提高#%": "mana_regen", "#护甲": "armour", "#闪避值": "evasion",
    "全局物理伤害提高#%": "inc_phys", "你造成的流血强度提高#%": "bleed_mag",
    "你造成的点燃强度提高#%": "ignite_mag", "格挡几率提高#%": "block",
    **{f"#%{e}抗性": "chaos_res" if e == "混沌" else "resists" for e in ("火焰", "冰霜", "闪电", "混沌")},
}
# Item socket effects are chosen separately by the augment solver.
SOCKET_EFFECTS = {"绑定词缀", "增幅器"}


@lru_cache(maxsize=1)
def bases():
    data = {}
    for line in (ROOT / "bases/poe2_bases.jsonl").read_text("utf8").splitlines():
        row = json.loads(line)
        cat = row["category"]
        if row["group"] == "护甲":
            suffix = "_".join(k for k in ("str", "dex", "int") if row.get("req_" + k))
            if suffix:
                cat += "(" + suffix + ")"
        if row["group"] == "珠宝":
            cat = row["name"]
        for name in (row["name"], row.get("name_en")):
            if name:
                data[name.lower()] = ALIASES.get(cat, cat)
    return data


@lru_cache(maxsize=1)
def local_mods():
    return [json.loads(line) for line in (ROOT / "poe2_mods.jsonl").read_text("utf8").splitlines() if line]


def category(entry):
    base = str(entry.get("base_type") or "").strip()
    slot = str(entry.get("slot") or "")
    return bases().get(base.lower(), ALIASES.get(base, base)) or ALIASES.get(slot, slot)


def stat_index():
    import p2f_purchase_preferences as prefs
    ids = defaultdict(set)
    for sid, row in prefs.catalogue().items():
        if sid.startswith("explicit."):
            ids[priorities.normalize(row["text"])].add(sid)
    import p2f_shopping_list as sl
    canonical = {priorities.normalize(t): k for t, k in sl._load_cn_stats_map().items()}
    return {t: next(iter(group)) if len(group) == 1 else canonical[t]
            for t, group in ids.items() if len(group) == 1 or canonical.get(t) in group}


def collect(entries, db=None):
    """Read all sources and tiers. Compress only duplicate rolls of the same affix."""
    try:
        mods = getattr(db, "mods", None) or local_mods()
        try:
            ids = stat_index()
        except (ValueError, OSError):
            ids = {}
        cats = defaultdict(set)
        for m in mods:
            if m.get("category"):
                cats[m.get("category_group")].add(m["category"])
        known = set().union(*cats.values())
        slots = {}
        for entry in entries:
            slot = str(entry.get("slot") or "")
            cat = category(entry)
            if cat not in known:
                fallback = "珠宝" if "珠宝" in slot else ALIASES.get(slot, slot)
                cat = fallback if fallback in known else slot
            if cat in known:
                slots[slot] = [cat]
            elif cat in cats or "珠宝" in slot:
                slots[slot] = sorted(cats.get(cat) or cats["珠宝"])
        selected = {c for group in slots.values() for c in group}
    except (ValueError, OSError, KeyError):
        return {}
    groups = defaultdict(dict)
    for m in mods:
        cat = m.get("category")
        if cat not in selected or not m.get("text") or m.get("source") in SOCKET_EFFECTS:
            continue
        text = m["text"]
        norm = priorities.normalize(text)
        family = (norm, m.get("source"), m.get("affix_type"))
        nums = [float(n) for n in re.findall(r"\d+(?:\.\d+)?", text)]
        roll = sum(nums) / len(nums) if nums else 0
        prev = groups[cat].get(family)
        if prev and prev["roll"] >= roll:
            continue
        key = KEYS.get(norm, "")
        local = m.get("category_group") in ("手套", "鞋子", "胸甲", "头盔", "副手", "单手武器", "双手武器")
        sid = ids.get(norm + "(区域)") if local else None
        groups[cat][family] = dict(text=text, key=key, id=sid or ids.get(norm, ""),
                                   roll=roll, source=m.get("source"), side=m.get("affix_type"))
    pools = {cat: list(rows.values()) for cat, rows in groups.items()}
    if not pools:
        return {}
    digest = hashlib.sha256(json.dumps([slots, pools], sort_keys=True).encode()).hexdigest()[:16]
    return dict(slots=slots, pools=pools, digest=digest)


def latest(db=None):
    """Give both the standalone and the chained expert the same scope as procurement."""
    import p2f_purchase_panel as panel
    import p2f_shopping_list as sl

    name, targets = sl._extract_items_from_latest_build()
    scope = panel.scope()
    entries = [dict(e, slot=panel.slot_of(e)) for e in panel.restrict(targets, {}, scope)]
    return name, targets, collect(entries, db)


def prompt(data):
    return {cat: [f"{i} {r['source']} {r['side']} {r['text']}" for i, r in enumerate(rows)]
            for cat, rows in data["pools"].items()}


def assign(profile, data, overrides=None):
    if not data:
        return
    base = profile.get("stat_weights") or {}
    custom = profile.get("user_customized")
    result = {}
    for cat, rows in data["pools"].items():
        chosen = overrides.get(cat) if isinstance(overrides, dict) and not custom else None
        weighted = {}
        for i, row in enumerate(rows):
            key = row["key"]
            w = base.get(key, 0)
            explicit = chosen.get(str(i)) if isinstance(chosen, dict) else None
            if type(explicit) in (float, int) and math.isfinite(explicit) and (not key or w > 0):
                w = min(2.5, max(0, explicit))
            elif not custom and w and key in priorities.PROBES:
                # Scale the measured marginal by the roll this class actually supplies.
                sample = re.search(r"\d+", priorities.PROBES[key])
                if sample and row["roll"] and ("%" in row["text"]) == ("%" in priorities.PROBES[key]):
                    w = min(2.5, w * max(0.65, min(1.4, math.sqrt(row["roll"]/float(sample[0])))))
            if not row["id"] or row["source"] == "被腐化":
                continue
            sid = row["id"]
            if sid not in weighted or weighted[sid]["weight"] < w:
                weighted[sid] = dict(row, weight=round(w, 2))
        result[cat] = dict(count=len(rows), stats=weighted)
    profile["affix_pools"] = dict(slots=data["slots"], digest=data["digest"], categories=result,
                                  source="手动权重" if custom else "专家与规则" if overrides else "按类别规则计算")


def for_item(profile, entry, slot=None, mods=None, ids=None):
    pools = profile.get("affix_pools") or {}
    if not pools:
        return profile
    categories = pools["categories"]
    cat = category(entry)
    matches = [cat] if cat in categories else pools["slots"].get(slot or entry.get("slot"), [])
    stats = {}
    for c in matches:
        for sid, r in categories.get(c, {}).get("stats", {}).items():
            if sid not in stats or r["weight"] > stats[sid]["weight"]:
                stats[sid] = r
    if not stats:
        return profile
    # Keep intrinsic item mechanics (e.g. shield armour converted to damage) outside trade filters.
    weights = dict(profile.get("stat_weights", {}))
    for r in stats.values():
        if r["key"]:
            weights[r["key"]] = 0
    for r in stats.values():
        if r["key"]:
            weights[r["key"]] = max(weights.get(r["key"], 0), r["weight"])
    if mods:
        # Shared legacy keys (e.g. all three elemental resists) should use the rolls actually present.
        matched = matching_ids(stats, mods, ids)
        totals = defaultdict(list)
        for sid in matched:
            row = stats[sid]
            if row["key"]:
                totals[row["key"]].append(row["weight"])
        weights.update({key: sum(ws)/len(ws) for key, ws in totals.items()})
    item_type = matches[0] if len(matches) == 1 and re.fullmatch(r"(失落的)?(红玉|蓝玉|翡翠|宝钻)", matches[0]) else None
    return dict(profile, stat_weights=weights, item_stats=stats, pool_jewel_type=item_type)


def matching_ids(stats, mods, ids):
    by_text = {priorities.normalize(v["text"]): k for k, v in stats.items()}
    hits = set()
    for i, line in enumerate(mods):
        sid = ids[i] if ids and i < len(ids) else None
        sid = sid or by_text.get(priorities.normalize(str(line)))
        if sid in stats:
            hits.add(sid)
    return hits


def bonus(profile, mods, ids):
    """Score expert-picked trade stats beyond the legacy global stat dictionary."""
    stats = profile.get("item_stats")
    if not stats:
        return 0
    return sum(6 * stats[k]["weight"] for k in matching_ids(stats, mods, ids) if not stats[k]["key"])
