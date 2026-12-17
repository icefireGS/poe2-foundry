"""Trade stat suggestions and soft, per-item procurement preferences."""
import json
import math
import re
from functools import lru_cache

import p2f_affixes as affixes
import p2f_weapon_sets as ws

RESISTS = {"pseudo.pseudo_total_" + name + "_resistance": key
           for name, key in (("fire", "fire"), ("cold", "cold"), ("lightning", "light"), ("chaos", "chaos"))}
SOURCES = dict(pseudo="综合", explicit="附加", implicit="基底", fractured="分裂", crafted="工艺",
               enchant="附魔", rune="符文", desecrated="渎灵")


@lru_cache(maxsize=1)
def catalogue():
    import p2f_shopping_list as sl

    sl._load_cn_stats_map()
    for path in sl.trade_data("stats.json"):
        try:
            groups = json.loads(path.read_text(encoding="utf-8-sig"))["result"]
        except (OSError, ValueError, KeyError):
            continue
        return {row["id"]: dict(id=row["id"], text=row["text"], source=SOURCES[group["id"]])
                for group in groups if group.get("id") in SOURCES
                for row in group["entries"] if row.get("id") and row.get("text") and not row.get("option")
                and (group["id"] != "pseudo" or row["id"] in RESISTS)}
    raise ValueError("无法加载国服市集词条库")


def search(query):
    words = str(query or "")[:80].lower().split()
    if not words:
        return []
    def rank(row):
        return (row["source"] != "附加", len(row["text"]))
    rows = (r for r in catalogue().values()
            if all(w in (r["source"] + re.sub(r"[\s#%+]", "", r["text"])).lower()
                   or w in r["text"].lower() for w in words))
    # Some labels (notably Spirit) occur under several trade IDs. Prefer the pool's canonical ID.
    from p2f_affix_pools import stat_index, priorities
    index = stat_index()
    distinct = {}
    for row in sorted(rows, key=rank):
        key = (row["source"], row["text"])
        if key not in distinct or row["id"] == index.get(priorities.normalize(row["text"])):
            distinct[key] = row
    return list(distinct.values())[:30]


def validate(rows, slots):
    if not isinstance(rows, list) or len(rows) > 12:
        raise ValueError("最多填写 12 条词条偏好")
    result = []
    for row in rows:
        if not isinstance(row, dict) or not isinstance(row.get("id"), str):
            raise ValueError("词条格式无效")
        stat = catalogue().get(row["id"])
        slot, count, minimum = row.get("slot", ""), row.get("count", 1), row.get("min")
        if not stat or (slot != "" and slot not in slots) or type(count) is not int or not 1 <= count <= 20:
            raise ValueError("请从市集词条中选择，并填写 1 至 20 件")
        if minimum is not None and (type(minimum) not in (int, float) or not math.isfinite(minimum)
                                    or abs(minimum) > 1000000 or "#" not in stat["text"]):
            raise ValueError("词条最低值无效")
        if any(r["id"] == stat["id"] and r["slot"] == slot for r in result):
            raise ValueError("同部位同词条请直接调整件数")
        result.append(dict(stat, slot=slot, count=count, min=minimum))
    return result


def applies(row, slot):
    if not row["slot"]:
        return slot not in ws.SWAPS
    return row["slot"] == slot or (row["slot"] == "珠宝" and ("珠宝" in slot or "jewel" in slot.lower()))


def matches(row, option):
    if row["id"] in RESISTS:
        amount = (option.get("own") or {}).get(RESISTS[row["id"]], 0)
        return amount > 0 and (row["min"] is None or amount >= row["min"])
    ids = option.get("mod_ids") or []
    for i, line in enumerate(option.get("mods") or []):
        text = str(line).strip()
        sid = ids[i] if i < len(ids) else None
        if sid:
            if sid != row["id"]:
                continue
        else:
            source = next((k for k, v in SOURCES.items() if text.startswith("[" + v + "]")), "explicit")
            if not row["id"].startswith(source + "."):
                continue
            text = re.sub(r"^\[[^\]]+\]\s*", "", text)
            if affixes.template(text) != affixes.template(row["text"]):
                continue
        if row["min"] is None:
            return True
        values = [float(n) for n in re.findall(r"[+-]?\d+(?:\.\d+)?", re.sub(r"(?<=\d)-(?=\d)", " ", text))]
        if values:
            value = sum(values[:2])/2 if len(values) >= 2 and re.search(r"#\s*[-—~至到]\s*#", row["text"]) else values[0]
            if value >= row["min"]:
                return True
    return False


def reachable(row, variants):
    """Reject a known impossible single-value tier, but never guess a multi-value ceiling."""
    if row.get("min") is None or row["min"] <= 0 or row["text"].count("#") != 1:
        return True
    for variant in variants:
        if variant["id"] != row["id"]:
            continue
        values = re.findall(r"\d+(?:\.\d+)?", variant["text"])
        if not values or max(map(float, values)) >= row["min"]:
            return True
    return False


def allocate(profile, entries, preferences, deficits, locked=()):
    """Rebuild the per-slot overlay from immutable expert weights, never from the last boost."""
    import p2f_affix_pools as pools
    import p2f_global_needs as needs

    profile.pop("purchase_bias", None)
    allocation = {}
    remaining = {
        (row["slot"], row["id"]): max(0, row["count"] - sum(
            applies(row, slot) and matches(row, option) for slot, option in locked))
        for row in preferences
    }
    for entry in entries:
        slot = entry["slot"]
        if str(entry.get("rarity", "")).lower() in ("unique", "暗金") and not pools.unique.special(entry.get("name")):
            continue
        stats = pools.for_item(profile, entry, slot).get("item_stats") or {}
        bias = {}
        for sid, stat in stats.items():
            key = stat.get("key", "")
            kind = {"plus_" + k + "_lv": k for k in needs.SKILLS}.get(key, key)
            if key in ("resists", "chaos_res"):
                kind = next((k for k, label in needs.RES.items() if label in stat["text"]), "")
            gap = deficits.get(kind, 0) if slot not in ws.SWAPS else 0
            if gap > 0:
                bias[sid] = dict(weight=round(stat["weight"] + 1 + min(1, gap/max(1, stat["roll"])), 2),
                                 reason=needs.LABELS.get(kind, kind), gap=gap)
        for row in preferences:
            sid = row["id"]
            left = remaining[row["slot"], sid]
            if not left or not applies(row, slot):
                continue
            stat = stats.get(sid)
            if sid in RESISTS:
                label = needs.RES[RESISTS[sid]]
                if not any(label in r["text"] and "抗性" in r["text"] for r in stats.values()):
                    continue
            elif not stat:
                continue
            elif row.get("min") is not None:
                groups = profile["affix_pools"]["categories"]
                variants = (r for cat in {o["category"] for o in stat.get("origins", [])}
                            for r in groups[cat].get("variants", []))
                if not reachable(row, variants):
                    continue
            previous = bias.get(sid, {}).get("weight", (stat or {}).get("weight", 0))
            if bias.get(sid, {}).get("remaining"):
                if not row["slot"]:
                    continue
                previous = (stat or {}).get("weight", 0)
            bias[sid] = dict(weight=round(previous + 3 + min(left, 5)*0.2, 2),
                             reason="偏好", minimum=row["min"], remaining=left)
        if bias:
            allocation[slot] = bias
    profile["purchase_bias"] = allocation


def progress(s, plan):
    allocation = s.get("profile", {}).get("purchase_bias", {})
    return [dict(row, assigned={slot: stats[row["id"]]["weight"] for slot, stats in allocation.items()
                                if applies(row, slot) and stats.get(row["id"], {}).get("remaining")},
                 matched=sum(applies(row, b["slot"]) and matches(row, b["options"][key])
                                  for b, key in zip(s["bundles"], (plan or {}).get("ids", []))))
            for row in s.get("preferences", [])]


def queries(s):
    """Supplement the ordinary pool, retaining all original options if no match is listed."""
    batches = {}
    for i, b in enumerate(s["bundles"]):
        q = b.get("query")
        if b["lock"] is not None or not q or b["entry"].get("weapon"):
            continue
        filters = [dict(id=r["id"], value={} if r["min"] is None else {"min": r["min"]})
                   for r in s["preferences"] if applies(r, b["slot"]) and
                   s["profile"].get("purchase_bias", {}).get(b["slot"], {}).get(r["id"], {}).get("remaining")]
        if not filters:
            continue
        required = q["query"].get("stats", []) if b["entry"].get("swap_role") else []
        stats = required + [{"type": "count", "value": {"min": 1}, "filters": filters}]
        payload = dict(q, query=dict(q["query"], stats=stats))
        token = json.dumps(payload, sort_keys=True)
        batches.setdefault(token, ([], payload))[0].append(i)
    def priority(batch):
        slot = s["bundles"][batch[0][0]]["slot"]
        return not any(row["slot"] and applies(row, slot) for row in s["preferences"])
    yield from sorted(batches.values(), key=priority)
