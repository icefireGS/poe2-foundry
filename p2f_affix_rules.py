"""Check mandatory trade filters against actual affix slots and mod families."""
from functools import lru_cache

PREFIX, SUFFIX = "前缀", "后缀"


def limits(entry):
    slot = str(entry.get("slot", "")).lower()
    base = str(entry.get("base_type") or "").strip().lower()
    jewel = ("珠宝" in slot or "jewel" in slot or base in
             {"红玉", "蓝玉", "翡翠", "翠绿", "宝钻", "ruby", "sapphire", "emerald", "diamond"})
    total = 2 if str(entry.get("rarity")).lower() in ("magic", "魔法") else 4 if jewel else 6
    total = int(entry.get("max_affixes") or total)
    each = min(3, (total+1)//2)
    return (int(entry.get("max_prefixes", each)), int(entry.get("max_suffixes", each)), total)


def fits(ids, stats, caps):
    """One stat can roll on either side. Try all legal origins, never count it twice."""
    choices = []
    for sid in dict.fromkeys(ids):
        if sid.startswith(("implicit.", "enchant.", "rune.", "pseudo.")):
            continue
        row = stats.get(sid, {})
        origins = row.get("origins") or [row]
        choices.append([(r.get("side"), frozenset(r.get("families") or []), r.get("category"))
                        for r in origins])
    if len(choices) > caps[2]:
        return False
    choices.sort(key=len)

    def visit(i, p, s, used, cat):
        if i == len(choices):
            return True
        for side, groups, origin in choices[i]:
            if groups & used or (cat and origin and origin != cat):
                continue
            if side in (PREFIX, SUFFIX):
                if (side == PREFIX and p == 0) or (side == SUFFIX and s == 0):
                    continue
            if visit(i+1, p-(side == PREFIX), s-(side == SUFFIX), used | groups, cat or origin):
                return True
        return False

    return visit(0, caps[0], caps[1], frozenset(), None)


def shortlist(ranked, stats, caps, maximum=5):
    keep = []
    for _, rule in sorted(ranked, key=lambda x: -x[0]):
        if fits([f["id"] for f in keep] + [rule["id"]], stats, caps):
            keep.append(rule)
        if len(keep) == maximum:
            break
    return keep


@lru_cache(maxsize=64)
def _fallback(slot, base):
    import p2f_affix_pools as pools
    profile = {}
    entry = dict(slot=slot, base_type=base)
    pools.assign(profile, pools.collect([entry]))
    return pools.for_item(profile, entry).get("item_stats", {})


def legal(payload, entry, profile=None):
    """Project generated hard requirements onto a feasible subset. OR alternatives stay available."""
    query = payload.get("query") or {}
    groups = query.get("stats") or []
    if (not groups or str(entry.get("rarity", "")).lower() in ("unique", "暗金")
            or query.get("name")):
        return payload
    if len(groups) == 1 and groups[0].get("type", "and") == "and" and len(groups[0].get("filters") or []) <= 1:
        return payload
    profile = profile or {}
    stats = profile.get("item_stats") or _fallback(str(entry.get("slot", "")), str(entry.get("base_type") or ""))
    caps = limits(entry)
    mandatory = []
    for i, g in enumerate(groups):
        if g.get("disabled") or g.get("type", "and") != "and":
            continue
        for j, f in enumerate(g.get("filters", [])):
            if not f.get("disabled") and f.get("id"):
                mandatory.append((stats.get(f["id"], {}).get("weight", 0), i, j, f["id"]))
    accepted, selected = set(), []
    for _, i, j, sid in sorted(mandatory, key=lambda r: -r[0]):
        if fits(selected + [sid], stats, caps):
            selected.append(sid)
            accepted.add((i, j))
    output = []
    for i, group in enumerate(groups):
        kind = group.get("type", "and")
        if group.get("disabled") or kind not in ("and", "count"):
            output.append(group)
            continue
        filters = group.get("filters") or []
        if kind == "and":
            kept = [f for j, f in enumerate(filters) if (i, j) in accepted or f.get("disabled")]
            if kept:
                output.append(dict(group, filters=kept))
            continue
        # count(min=2) with five possible prefixes is valid even on a jewel.
        value = group.get("value") or {}
        need = value.get("min") or 0
        matches = 0
        seen = set()
        for f in sorted(filters, key=lambda f: -stats.get(f.get("id"), {}).get("weight", 0)):
            sid = f.get("id")
            if matches >= need:
                break
            if not sid or f.get("disabled") or sid in seen:
                continue
            if fits(selected + [sid], stats, caps):
                matches += 1
                selected.append(sid)
                seen.add(sid)
        if matches >= need:
            output.append(group)
        elif matches:
            output.append(dict(group, value=dict(value, min=matches)))
    return payload if output == groups else dict(payload, query=dict(query, stats=output))
