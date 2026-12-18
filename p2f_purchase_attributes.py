"""Allocate only existing, shared +5 travel choices. Never mint new attribute points."""
import math
import xml.etree.ElementTree as ET

import p2f_purchase_evidence as evidence

ATTR = ("str", "dex", "int")


def prepare(s):
    import p2f_tree_optimizer as tree
    import p2f_weapon_sets as ws

    context = s.get("tree_context") or {}
    seed = context.get("seed") or {}
    if not seed.get("attr_choices") or not s.get("xml") or s.get("attr_pool"):
        return
    ids = set(map(str, seed["node_ids"]))
    choices = {str(k): v for k, v in seed["attr_choices"].items() if str(k) in ids and v in ATTR}
    base = tree.locked_xml(dict(s, current={"ids": [""] * len(s["bundles"]), "runes": []}))
    xml = tree.variant(base, ids, set(), choices)
    root = ET.fromstring(xml)
    bound = {str(i) for groups in (context.get("weapon_sets", {}), ws.nodes(tree.spec_of(root)))
             for group in groups.values() for i in group}
    available = {a: sorted(i for i, v in choices.items() if v == a and i not in bound) for a in ATTR}
    scenarios = [dict(id="base", xml=xml)]
    # Remove equipment requirements from the skill-only estimate. Final native trials check both.
    for slot in ws.container(root.find("Items")).findall("Slot"):
        slot.set("itemId", "0")
    scenarios.append(dict(id="skills", xml=ET.tostring(root, encoding="unicode")))
    for a, nodes in available.items():
        if not nodes:
            continue
        for b in ATTR:
            if b != a:
                scenarios.append(dict(id=a+b, xml=tree.variant(base, ids, set(), {**choices, nodes[0]: b})))
    result = evidence.batch(xml, scenarios, timeout_sec=16)
    rows = result.get("batch", {}) if result.get("ok") else {}
    ref = rows.get("base", {})
    stats = ref.get("stats", {})
    skills = rows.get("skills", {}).get("stats", {})
    if not all(a.title() in stats and "Req"+a.title() in skills for a in ATTR):
        return
    moves = {}
    for a in ATTR:
        for b in ATTR:
            trial = rows.get(a+b, {})
            delta = evidence.gain(ref, trial)
            st = trial.get("stats", {})
            if delta is None or not all(k.title() in st for k in ATTR):
                continue
            diff = {k: st[k.title()] - stats[k.title()] for k in ATTR}
            # Only extrapolate linear +5 choices. Rounded multipliers can create fictitious gains in cycles.
            if diff == {**dict.fromkeys(ATTR, 0), a: -5, b: 5}:
                moves[a+b] = dict(dps=delta[0], ehp=delta[1], diff=diff)
    if not moves:
        return
    s["attr_pool"] = dict(nodes=available, moves=moves,
                          skills={k: skills["Req"+k.title()] for k in ATTR})
    s["flex"] = 0
    s["base"].update({k: stats[k.title()] for k in ATTR})


def joint(s, model, lp, stats, scores):
    pool = s.get("attr_pool") or {}
    moves = {}
    w = {"offense": .8, "defense": .2}.get(s.get("goal"), .5)
    for pair, trial in pool.get("moves", {}).items():
        n = lp.LpVariable("transfer_"+pair, 0, len(pool["nodes"][pair[:3]]), cat="Integer")
        moves[pair] = n
        for a in ATTR:
            stats[a] += n * trial["diff"][a]
        loss = w * max(0, -trial["dps"]) + (1-w) * max(0, -trial["ehp"])
        scores.append(-(0.1 + 10 * loss) * n)
    for a, nodes in pool.get("nodes", {}).items():
        model += lp.lpSum(n for k, n in moves.items() if k.startswith(a)) <= len(nodes)
        model += stats[a] >= pool["skills"][a]
    return moves


def selected(s, moves):
    if not moves:
        return {}
    nodes = {a: list(ids) for a, ids in s["attr_pool"]["nodes"].items()}
    return {nodes[pair[:3]].pop(): pair[3:] for pair, n in moves.items()
            for _ in range(round(n.value() or 0))}


def layout(seed, plan):
    return {**(seed.get("attr_choices") or {}), **(plan.get("transfers") or {})}


def check(s, plan):
    if not s.get("attr_pool"):
        return []
    stats = plan.get("pob", {}).get("after", {}).get("attributes", {})
    if not all(stats.get(k.title()) is not None and stats.get("Req"+k.title()) is not None for k in ATTR):
        return ["属性调整缺少 PoB 复核"] if plan.get("transfers") else []
    from p2f_tree_optimizer import deficits
    gaps = deficits(dict(s, current=plan), stats)
    return [f"{name}差{math.ceil(gap)}" for k, name in zip(ATTR, "力敏智")
            if (gap := max(gaps[k], stats["Req"+k.title()] - stats[k.title()])) > 0]
