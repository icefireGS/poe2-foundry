"""Closed list of deterministic finishing operations. No EV or default prices."""

import p2f_purchase_attributes as attributes
import p2f_purchase_evidence as evidence
import json
import math
import re
from pathlib import Path

from p2f_augments import ARMOUR, ARMS, SHIELD, CASTER, kind, jewel_only

MATERIALS = ("护甲片", "磨刀石", "血肉催化剂")


def market():
    import p2f_shopping_list as sl

    data = json.loads((Path(sl.P2V_ROOT) / "market_intelligence.json").read_bytes())
    quotes = data["crafting_materials_ex"]
    return dict(
        time=data["economy"].get("board_datetime"),
        prices={
            name: quotes[name]
            for name in MATERIALS
            if type(quotes.get(name)) in (int, float) and math.isfinite(quotes[name]) and quotes[name] > 0
        },
    )


def recipe(slot, o, board):
    # "quality" on options is the procurement score, never physical item quality.
    if not board.get("time") or any(
        o.get(k) for k in ("corrupted", "mirrored", "sanctified", "duplicated")
    ):
        return
    if o.get("corrupted") is not False or str(o.get("rarity")).lower() not in ("rare", "unique"):
        return
    props = o.get("props")
    if not isinstance(props, list) or not all(isinstance(p, str) for p in props) or jewel_only(o):
        return
    # Displayed defences already incorporate existing quality. Do not apply it twice.
    mods = o.get("mods") or []
    if re.search("品质|质量|Quality|催化剂|Catalyst", " ".join(map(str, props + mods)), re.I):
        return
    effect = {}
    cat = kind(slot, o)
    if slot in ARMOUR or (slot in ARMS and cat in SHIELD):
        if not any(re.match(r"^(护甲|闪避值?|能量护盾)[:：]\s*[1-9]", p) for p in props):
            return
        material = "护甲片"
        effect["quality"] = 20
    elif slot in ARMS and cat and cat not in CASTER:
        if not any(re.match(r"^物理伤害[:：]\s*[1-9]", p) for p in props):
            return
        material = "磨刀石"
        effect["quality"] = 20
    elif slot in ("左戒", "右戒", "项链") and str(o.get("rarity")).lower() == "rare":
        life = [m for m in mods if "生命" in m]
        if len(life) != 1 or not (m := re.fullmatch(r"\+(\d+) 生命上限", life[0])):
            return
        gain = int(m[1]) // 5
        if not gain:
            return
        material = "血肉催化剂"
        effect["line"] = f"+{gain} to maximum Life"
        effect["gain"] = gain
    else:
        return
    price = board["prices"].get(material)
    if type(price) not in (int, float) or not math.isfinite(price) or price <= 0:
        return
    return dict(
        slot=slot,
        item=o["name"],
        material=material,
        count=20,
        unit=price,
        cost=math.ceil(price * 200 - 1e-8),
        board=board["time"],
        **effect,
    )


def prepare(s, control):
    """Compare each finish against the same unmodified item, bounded round-robin."""
    import p2f_tree_optimizer as tree

    seed = s["tree_context"]["seed"]
    if not seed.get("node_ids") or not s.get("xml"):
        return []
    board = market()
    pools = []
    for i, b in enumerate(s["bundles"]):
        if s.get("scope") and b["slot"] not in s["scope"]:
            continue
        pool = []
        for k, o in b["options"].items():
            if o.get("stale_reserved") or k in s["excluded"] or (b["lock"] is not None and k != b["lock"]):
                continue
            op = recipe(b["slot"], o, board)
            if op and (s.get("budget") is None or op["cost"] <= s["budget"]):
                pool.append(dict(op, index=i, key=k))
        pool.sort(key=lambda op: (op["key"] != control["ids"][i], bool(op["key"])))
        if pool:
            pools.append(pool)
    trials, pairs = [], []
    for n in range(3):
        for pool in pools:
            if n >= len(pool) or len(pairs) >= 12:
                continue
            op = pool[n]
            ids = control["ids"].copy()
            ids[op["index"]] = op["key"]
            try:
                pair = [
                    tree.variant(
                        tree.locked_xml(dict(s, current=dict(ids=ids, runes=[], finishes=ops))),
                        set(map(str, seed["node_ids"])),
                        set(),
                        attributes.layout(seed, control),
                    )
                    for ops in ([], [op])
                ]
            except (ValueError, KeyError):
                continue
            if pair[0] == pair[1]:
                continue
            pairs.append(op)
            for xml in pair:
                trials.append(dict(id=str(len(trials)), xml=xml))
    if not pairs:
        return []
    batch = evidence.batch(trials[0]["xml"], trials, timeout_sec=24).get("batch") or {}
    weight = {"offense": 0.8, "defense": 0.2}.get(s.get("goal"), 0.5)
    out = []
    for i, op in enumerate(pairs):
        a, b = [batch.get(str(2 * i + j)) or {} for j in range(2)]
        keys = ("dps_after", "ehp_after")
        if (
            not a.get("main_skill")
            or a.get("main_skill") != b.get("main_skill")
            or not all(v.get(k) and v[k] > 0 and math.isfinite(v[k]) for v in (a, b) for k in keys)
        ):
            continue
        d, e = [100 * (b[k] / a[k] - 1) for k in keys]
        score = round(30 * (weight * d + (1 - weight) * e))
        if score > 0 and min(d, e) >= 0:
            out.append(dict(op, score=score, dps=round(d, 2), ehp=round(e, 2)))
    return out
