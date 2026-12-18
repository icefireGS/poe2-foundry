"""Build one legal trade-stat vocabulary per base class before weighting a BD."""
from collections import defaultdict
from functools import lru_cache
import hashlib
import json
import math
from pathlib import Path
import re

import p2f_stat_priorities as priorities
import p2f_unique_pools as unique
import p2f_affix_rules as rules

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


HEART = "泉井之心"


def is_heart(entry):
    name = str(entry.get("live_item_name") or entry.get("name") or "").lower()
    return HEART in name or "heart of the well" in name


def heart_rows():
    """Use the same UniqueHeart subset as PoB's generated unique, not Diamond mods."""
    import p2f_pob_calc as pc
    import p2f_purchase_preferences as prefs

    try:
        path = pc.POB2_DIR / "Data" / "ModVeiled.lua"
        return _heart_rows(path, path.stat().st_mtime_ns, id(prefs.catalogue()))
    except (OSError, ValueError, AttributeError):
        return []


@lru_cache(maxsize=2)
def _heart_rows(path, stamp, catalogue_id):
    import p2f_purchase_preferences as prefs

    trade = prefs.catalogue()
    rows = []
    for line in path.read_text("utf8").splitlines():
        head = re.search(r'\["UniqueHeart(Prefix|Suffix)\w+"\]\s*=\s*\{.*?affix\s*=\s*"[^"]*",\s*"([^"]+)"', line)
        sid = re.search(r'tradeHashes\s*=\s*\{\s*\[(\d+)\]', line)
        if not head or not sid:
            continue
        stat = "explicit.stat_" + sid[1]
        template = trade.get(stat, {}).get("text", "")
        en = head[2]
        if "reduced Slowing Potency of Debuffs" in en:
            template = template.replace("提高", "降低")
        span = re.search(r"\(([\d.]+)-([\d.]+)\)", en)
        if span:
            limits = [float(span[1]), float(span[2])]
            number = span[0].replace("-", "—")
        else:
            fixed = re.search(r"\d+(?:\.\d+)?", en)
            if not fixed:
                continue
            limits = [float(fixed[0])] * 2
            number = fixed[0]
        label = template.replace("#", number, 1) if template else en
        key = KEYS.get(priorities.normalize(template), "")
        rows.append(dict(id=stat if template else "", text=label, template=template, english=en, limits=limits,
                         source="渎灵", side="前缀" if head[1] == "Prefix" else "后缀",
                         key=key, roll=sum(limits)/2))
    return rows


def _compact(line):
    return re.sub(r"[\s+]", "", re.sub(r"^\[[^]]+\]\s*", "", str(line))).lower()


def heart_match(line, rows, sid=None):
    """Use the roll position in the template, not fixed numbers like the 10s flask condition."""
    line = _compact(line).removesuffix("(珠宝)")
    for row in rows:
        if not row["id"] or (sid and str(sid).split(".")[-1] != row["id"].split(".")[-1]):
            continue
        en = row["english"]
        if line == _compact(en):
            return row, en
        for text in (row["template"], re.sub(r"\([\d.]+-[\d.]+\)", "#", en)):
            left, token, right = _compact(text.removesuffix(" (珠宝)")).partition("#")
            if not token or not line.startswith(left) or not line.endswith(right):
                continue
            number = line[len(left):len(line)-len(right)]
            if (re.fullmatch(r"\d+(?:\.\d+)?", number)
                    and row["limits"][0] <= float(number) <= row["limits"][1]):
                return row, re.sub(r"\([\d.]+-[\d.]+\)", number, en)
    return None


def heart_targets(entry, rows):
    return list(dict.fromkeys(hit[0]["id"] for line in entry.get("mods") or []
                              if (hit := heart_match(line, rows))))


def category(entry):
    special = unique.special(entry.get("live_item_name"), entry.get("name"))
    if special:
        return special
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
            if cat in unique.NAMES:
                slots[slot] = [cat]
                continue
            if str(entry.get("rarity", "")).lower() in ("unique", "暗金"):
                # A named unique without an independent pool cannot roll arbitrary rare mods.
                continue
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
        families = m.get("mod_family") or []
        if isinstance(families, str):
            families = [families]
        family = (norm, m.get("source"), m.get("affix_type"), tuple(families))
        nums = [float(n) for n in re.findall(r"\d+(?:\.\d+)?", text)]
        roll = sum(nums) / len(nums) if nums else 0
        prev = groups[cat].get(family)
        if prev and prev["roll"] >= roll:
            continue
        key = KEYS.get(norm, "")
        local = m.get("category_group") in ("手套", "鞋子", "胸甲", "头盔", "副手", "单手武器", "双手武器")
        sid = ids.get(norm + "(区域)") if local else None
        groups[cat][family] = dict(text=text, key=key, id=sid or ids.get(norm, ""),
                                   roll=roll, source=m.get("source"), side=m.get("affix_type"), families=families)
    pools = {cat: list(rows.values()) for cat, rows in groups.items()}
    targets = {}
    for cat in sorted(selected.intersection(unique.NAMES)):
        try:
            pools[cat] = heart_rows() if cat == HEART else unique.variants(cat)
        except (OSError, ValueError, KeyError):
            pools[cat] = []
        for e in entries:
            if e.get("slot") and category(e) == cat:
                match = heart_targets if cat == HEART else unique.targets
                targets[e["slot"]] = match(e, pools[cat])
    if not pools:
        return {}
    digest = hashlib.sha256(json.dumps([3, slots, pools, targets], sort_keys=True).encode()).hexdigest()[:16]
    return dict(slots=slots, pools=pools, targets=targets, digest=digest)


def with_demand(data, settings, floors=None):
    """Pass only verified candidate classes to the weight expert, outside the static BD weights."""
    if not data:
        return data
    import p2f_purchase_preferences as prefs
    rows = []
    for row in settings.get("preferences", []):
        eligible = {cat for slot, cats in data["slots"].items() if prefs.applies(row, slot) for cat in cats
                    if prefs.reachable(row, data["pools"].get(cat, []))
                    and any(r["id"] == row["id"] and (cat in unique.NAMES or r["side"] in ("前缀", "后缀"))
                           for r in data["pools"].get(cat, []))}
        rows.append(dict(row, categories=sorted(eligible)))
    floors = settings.get("floors", {}) if floors is None else floors
    if not (floors or rows):
        return data
    demand = dict(preferences=rows, floors=floors)
    digest = hashlib.sha256((data["digest"] + json.dumps(demand, sort_keys=True)).encode()).hexdigest()[:16]
    return dict(data, demand=demand, digest=digest)


def latest(db=None):
    """Give both the standalone and the chained expert the same scope as procurement."""
    import p2f_purchase_panel as panel
    import p2f_shopping_list as sl

    name, targets = sl._extract_items_from_latest_build()
    scope = panel.scope()
    entries = [dict(e, slot=panel.slot_of(e)) for e in panel.restrict(targets, {}, scope)]
    return name, targets, with_demand(collect(entries, db), panel.read("scope"))


def prompt(data):
    targets = {sid for group in data.get("targets", {}).values() for sid in group}
    return {cat: [f"{i} {r['source']} {r['side']} {r['text']}"
                  + ("（目标已有）" if cat in unique.NAMES and r["id"] in targets else "")
                  for i, r in enumerate(rows)]
            for cat, rows in data["pools"].items()}


def inherited(text, profile):
    """Only inherit unconditional utility. Explicit model zeros and unknown conditions stay neutral."""
    weights = profile.get("stat_weights", {})
    life, mana = weights.get("life", 0), weights.get("mana_regen", 0)
    norm = priorities.normalize(text)
    if norm == "物品稀有度提高#%":
        return .12
    if norm == "生命每秒再生#":
        return .35 * life
    if norm == "攻击每击中一名敌人获得#点生命" and profile.get("is_attack"):
        return .45 * life
    if norm == "每击败一名敌人获得#点生命":
        return .15 * life
    if norm == "魔力消耗效能提高#%":
        return .4 * mana
    if norm == "#全属性":
        return sum(weights.get(k+"_stack", 0) for k in ("str","dex","int")) / 3
    if norm == "#点闪避值":
        return .4 * weights.get("evasion", 0)
    if norm == "技能的保留效能提高#%":
        return .45 * weights.get("spirit", 0)
    if re.fullmatch("物理攻击伤害的#%转化为(生命|魔力)偷取", norm):
        if profile.get("is_attack") and weights.get("inc_phys", 0) > 0:
            return .5 * (life if "生命" in norm else mana)
    return 0


def assign(profile, data, overrides=None):
    if not data:
        return
    base = profile.get("stat_weights") or {}
    custom = profile.get("user_customized")
    result = {}
    for cat, rows in data["pools"].items():
        chosen = overrides.get(cat) if isinstance(overrides, dict) and not custom else None
        # Indexes are unique within a class. Keep the database side even if the model
        # put a numbered stat under the wrong label (e.g. an affinity under "前缀").
        by_index = defaultdict(list)
        if isinstance(chosen, dict):
            for table in chosen.values():
                if isinstance(table, dict):
                    for k, value in table.items():
                        by_index[k].append(value)
        weighted = {}
        variants = []
        origins = defaultdict(list)
        for i, row in enumerate(rows):
            key = row["key"]
            w = base.get(key, 0)
            if not key and cat not in unique.NAMES:
                w = min(1, inherited(row["text"], profile))
            side_weights = chosen.get(row["side"], chosen) if isinstance(chosen, dict) else {}
            explicit = side_weights.get(str(i)) if isinstance(side_weights, dict) else None
            if explicit is None and len(by_index[str(i)]) == 1:
                explicit = by_index[str(i)][0]
            if type(explicit) in (float, int) and math.isfinite(explicit) and (not key or w > 0):
                w = min(2.5, max(0, explicit))
            elif not custom and w and key in priorities.PROBES:
                # Scale the measured marginal by the roll this class actually supplies.
                sample = re.search(r"\d+", priorities.PROBES[key])
                if sample and row["roll"] and ("%" in row["text"]) == ("%" in priorities.PROBES[key]):
                    w = min(2.5, w * max(0.65, min(1.4, math.sqrt(row["roll"]/float(sample[0])))))
            if not row["id"] or (cat not in unique.NAMES and row["side"] not in ("前缀", "后缀")):
                continue
            sid = row["id"]
            origins[sid].append(dict(side=row["side"], families=row.get("families", []), category=cat,
                                     weight=round(w, 2), roll=row["roll"]))
            variants.append(dict(row, weight=round(w, 2)))
            if sid not in weighted or weighted[sid]["weight"] < w:
                weighted[sid] = dict(row, weight=round(w, 2))
        for sid, row in weighted.items():
            row["origins"] = origins[sid]
        result[cat] = dict(count=len(rows), stats=weighted, variants=variants,
                           missing=not variants, expert=bool(chosen), special=cat in unique.NAMES)
    profile["affix_pools"] = dict(version=2, slots=data["slots"], digest=data["digest"], categories=result, targets=data.get("targets", {}),
                                  source="手动权重" if custom else "专家与规则" if overrides else "按类别规则计算")


def unique_priority(profile, entry):
    """Select one legal search anchor. Full rolls are still compared in PoB."""
    cat = unique.special(entry.get("name"))
    if not cat:
        return None
    data = profile.get("affix_pools") or {}
    pool = data.get("categories", {}).get(cat, {})
    stats = pool.get("stats", {})
    if not stats:
        return None
    targets = (heart_targets if cat == HEART else unique.targets)(entry, pool.get("variants", []))
    boosted = profile.get("purchase_bias", {}).get(entry.get("slot"), {})
    preferred = [sid for sid in boosted if sid in stats and boosted[sid].get("remaining")]
    if preferred:
        return max(preferred, key=lambda sid: boosted[sid]["weight"])
    if not pool.get("expert") and cat != HEART:
        return targets[0] if targets else None
    if not pool.get("expert"):
        # Rule-only orders lack per-ID weights for extra damage. Keep that target as a search lead.
        extra = next((sid for sid in targets if "of Damage as Extra" in stats[sid]["english"]), None)
        if extra:
            return extra
    positive = [sid for sid, row in stats.items() if row["weight"] > 0]
    if not positive and not pool.get("expert"):
        return targets[0] if targets else None
    return max(positive, key=lambda sid: (stats[sid]["weight"], sid in targets), default=None)


def heart_priority(profile, entry):
    return unique_priority(profile, entry) if is_heart(entry) else None


def for_item(profile, entry, slot=None, mods=None, ids=None):
    pools = profile.get("affix_pools") or {}
    if not pools:
        return profile
    categories = pools["categories"]
    cat = category(entry)
    if str(entry.get("rarity", "")).lower() in ("unique", "暗金") and cat not in unique.NAMES:
        return profile
    matches = [cat] if cat in categories or cat in unique.NAMES else pools["slots"].get(slot or entry.get("slot"), [])
    stats = {}
    for c in matches:
        for sid, r in categories.get(c, {}).get("stats", {}).items():
            if sid not in stats:
                stats[sid] = r
            else:
                existing = stats[sid]
                stats[sid] = dict(max((existing, r), key=lambda x: x["weight"]),
                                  origins=existing.get("origins", []) + r.get("origins", []))
    if not stats:
        if cat in unique.NAMES and profile.get("item_stats"):
            return dict(profile, item_stats={}, item_category=cat, pool_jewel_type=None)
        return profile
    bias = profile.get("purchase_bias", {}).get(slot or entry.get("slot"), {})
    for sid in stats.keys() & bias.keys():
        stats[sid] = dict(stats[sid], **bias[sid])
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
    return dict(profile, stat_weights=weights, item_stats=stats, pool_jewel_type=item_type, item_category=cat,
                affix_limits=rules.limits(entry))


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
