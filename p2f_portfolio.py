"""Bounded exploration of purchase baskets. Only solve() can authorize a basket."""
import itertools
import json
import math
import re
import time

import p2f_purchase_depth as depth
import p2f_purchase_evidence as evidence
from p2f_purchase_solver import solve, spent, units


def signature(p):
    # Same item IDs can have very different sockets, attribute choices and oil costs.
    return json.dumps([p.get(k) for k in ("ids", "placements", "runes", "transfers", "points",
                                           "finishes", "anoint", "total", "joint_setup")], sort_keys=True, default=str)


def feasible(s, p):
    if not p or any(p.get(k) for k in ("changes", "extra", "deferred", "res_gaps")):
        return False
    ids = p["ids"]
    used = [k for k in ids if k]
    return (len(ids) == len(s["bundles"]) and len(used) == len(set(used))
            and (s["budget"] is None or p["total"] <= s["budget"])
            and all(k in b["options"] and (b["lock"] is None or k == b["lock"])
                    and (k or not b["required"]) and (not k or (k not in s["excluded"]
                         and not b["options"][k].get("stale_reserved")
                         and (k not in s["paid"] or k == b["lock"])))
                    for b, k in zip(s["bundles"], ids)))


def choices(s):
    cash = math.inf if s["budget"] is None else s["budget"] - spent(s)
    for b in s["bundles"]:
        if b["lock"] is not None:
            yield [b["lock"]]
            continue
        yield [k for k, o in b["options"].items()
               if (not k and not b["required"]) or
               (k and k not in s["excluded"] and k not in s["paid"] and
                not o.get("stale_reserved") and units(o.get("price_ex")) <= cash)]


def singles(s, space):
    # Rank within a slot, then interleave slots so a rich market cannot starve its peers.
    queues = []
    for i, (b, keys) in enumerate(zip(s["bundles"], space)):
        if b["lock"] is not None:
            continue
        ranks = []
        for k in keys:
            if not k:
                continue
            o = b["options"][k]
            trial = (o.get("fit") or {}).get("trial") or {}
            d = trial.get("dps", o.get("offense_score", 0))
            e = trial.get("ehp", o.get("defense_score", 0))
            price = units(o.get("price_ex"))
            ranks.append((i, k, evidence.net(d, e, price, s), d, e, -price))
        if ranks:
            axes = [sorted(ranks, key=lambda r: (-r[a], -r[5], r[1])) for a in (2, 3, 4, 5)]
            queues.append(list(dict.fromkeys(r for group in zip(*axes) for r in group)))
    for group in itertools.zip_longest(*queues):
        yield from sorted((r for r in group if r), key=lambda r: -r[2])


def generate(s, plans, requests, limit, deadline):
    seen = {signature(p) for p in plans}
    tried = set()
    for forced, goal, bare in requests:
        key = (tuple(sorted(forced.items())), goal, bare)
        if key in tried:
            continue
        if len(tried) >= limit or time.monotonic() >= deadline:
            break
        tried.add(key)
        state = dict(s, _forced=forced, goal=goal, _optional_stage=True)
        if bare:
            state.pop("_finishes", None)
            state.pop("_augments", None)
        try:
            plan = solve(state)
        except ValueError as exc:
            if "求解超时" not in str(exc):
                raise
            break
        if feasible(s, plan) and signature(plan) not in seen:
            plans.append(plan)
            seen.add(signature(plan))


def seeds(s, plans, deadline):
    effort = depth.budget(s.get("profile"))
    space = list(choices(s))
    size = math.prod(map(len, space))
    goal = s["goal"]
    if size <= effort.final_plans:
        generate(s, plans, ((dict(enumerate(ids)), goal, False) for ids in itertools.product(*space)),
                 size, deadline)
        return
    keep = {i: b["lock"] or "" for i, b in enumerate(s["bundles"])
            if not b["required"] or b["lock"] is not None}
    def requests():
        yield keep, "cost", True
        for direction in ("offense", "defense", "cost", "balanced"):
            if direction != goal:
                yield {}, direction, False
        for i, k, *_ in singles(s, space):
            yield {**keep, i:k}, goal, False
    generate(s, plans, requests(), 4 + max(effort.probes, sum(b["lock"] is None for b in s["bundles"])), deadline)
    # A strong single item may be unwearable in isolation. Pin just that listing
    # and allow the LP to pay for complementary armour, attributes and sockets.
    def anchors():
        ranked = []
        for i,k,score,d,e,_ in singles(s,space):
            if s["bundles"][i]["lock"] is not None:
                continue
            fit = s["bundles"][i]["options"][k].get("fit") or {}
            if not fit.get("trial") or fit.get("swap_risk") or max(d,e)<=0:
                continue
            ranked.append((min(d,e)<0,-score,i,k))
        used = set()
        for _,_,i,k in sorted(ranked):
            if i not in used:
                yield {i:k},goal,False
                used.add(i)
    generate(s, plans, anchors(), effort.probes, deadline)
    import p2f_premium
    p2f_premium.expand(s,plans,space,deadline,effort.probes)


def measured(plan):
    pob = plan.get("pob") or {}
    before, after = pob.get("before") or {}, pob.get("after") or {}
    if before.get("unverified_skill") or after.get("unverified_skill"):
        return None
    return evidence.gain(before, after)


def sustain_neighbors(s, parents, space):
    """Only suggest swaps. Native PoB must confirm actual recovery, damage and requirements."""
    def recovery(item):
        regen = mana = 0
        for mod in item.get("mods") or ():
            line = str(mod)
            if match := re.search(r"魔力再生率提高\s*(\d+)%|(\d+)% increased Mana Regeneration Rate",line,re.I):
                regen += int(match[1] or match[2])
            if match := re.search(r"\+(\d+)\s*(?:魔力上限|to maximum Mana)",line,re.I):
                mana += int(match[1])
        return regen, mana
    near = []
    for parent in parents:
        if min(measured(parent))<0:
            continue
        before,after = (parent["pob"][k] for k in ("before","after"))
        a,b = (r.get("metrics") or r.get("stats") or {} for r in (before,after))
        issue = evidence.mana_issue(a,b)
        if not issue:
            if not evidence.tradeoffs(before,after) and max(measured(parent))>0:
                return
            continue
        if evidence.tradeoffs(before,after) != [issue]:
            continue
        old,new = evidence.mana_balance(a),evidence.mana_balance(b)
        if old and new:
            near.append((max(0,min(0,old["net"])-new["net"]),parent))
    if not near:
        return
    ids = min(near,key=lambda x:x[0])[1]["ids"]
    swaps = []
    for i,(bundle,keys) in enumerate(zip(s["bundles"],space)):
        if bundle["lock"] is not None:
            continue
        old_regen,old_pool = recovery(bundle["options"][ids[i]])
        for k in keys:
            if k==ids[i]:
                continue
            regen,pool = recovery(bundle["options"][k])
            if regen>old_regen or pool>old_pool:
                candidate = list(ids)
                candidate[i]=k
                swaps.append((regen-old_regen,pool-old_pool,tuple(candidate)))
    for row in itertools.zip_longest(sorted(swaps,reverse=True),sorted(swaps,key=lambda v:-v[1])):
        for entry in row:
            if entry:
                yield entry[2]


def refine(s, plans, verified, deadline):
    """Cross measured parents and refit slots using observed conditional differences."""
    parents = [p for p in verified if feasible(s, p) and measured(p)]
    if not parents or time.monotonic() >= deadline:
        return []
    effort = depth.budget(s.get("profile"))
    seen = {tuple(p["ids"]) for p in plans}
    space = list(choices(s))
    if math.prod(map(len, space)) <= len(seen) and not any(p.get("anoint") for p in parents):
        return []
    def score(p):
        pair = p["pob"]
        return (not evidence.tradeoffs(pair["before"], pair["after"]),
                evidence.net(*measured(p), p["total"] - spent(s), s))
    ranked = sorted(parents, key=score, reverse=True)
    best = ranked[0]
    learned = {}
    for good, other in itertools.combinations(ranked, 2):
        diff = [i for i, (a,b) in enumerate(zip(good["ids"], other["ids"])) if a != b]
        if len(diff) == 1:
            # This is a conditional ranking hint; all resulting baskets must be remeasured.
            i = diff[0]
            key = (i, good["ids"][i])
            learned[key] = max(learned.get(key, 0), score(good)[1] - score(other)[1])
    def proposals():
        yield from itertools.islice(sustain_neighbors(s,ranked,space),effort.probes*2)
        for i, key in sorted(learned, key=learned.get, reverse=True):
            ids = list(best["ids"])
            ids[i] = key
            yield tuple(ids)
        leaders = [max(parents, key=lambda p: measured(p)[a]) for a in (0,1)]
        for a, b in itertools.combinations([best, *leaders, *ranked[:effort.probes]], 2):
            yield tuple(x or y for x, y in zip(a["ids"], b["ids"]))
            yield tuple(y or x for x, y in zip(a["ids"], b["ids"]))
        for i, key, *_ in singles(s, space):
            ids = list(best["ids"])
            ids[i] = key
            yield tuple(ids)
    def requests():
        for ids in proposals():
            if ids not in seen and len(set(ids) - {""}) == sum(bool(k) for k in ids):
                seen.add(ids)
                yield dict(enumerate(ids)), s["goal"], False
    n = len(plans)
    generate(s, plans, requests(), effort.probes * 2, deadline)
    # Compare the same measured oil on other eligible amulets and with no oil.
    oils = [p["anoint"] for p in ranked if p.get("anoint")]
    if oils and time.monotonic() < deadline:
        import p2f_anoint
        i = next((i for i,b in enumerate(s["bundles"]) if b["slot"] == "项链"), None)
        if i is not None:
            known = {signature(p) for p in plans}
            for p in [*plans[n:], *ranked[:effort.probes]]:
                if p.get("anoint") or not p2f_anoint.eligible(s["bundles"][i]["options"][p["ids"][i]]):
                    continue
                variant = dict(p, anoint=oils[0], total=p["total"]+oils[0]["cost"])
                if feasible(s, variant) and signature(variant) not in known:
                    plans.append(variant)
                    known.add(signature(variant))
                    break
    return plans[n:]


def frontier(plans):
    """Only comparable, validated outcomes can dominate. Missing evidence stays separate."""
    groups = {}
    keep = []
    for p in plans:
        gain = measured(p)
        if not gain:
            keep.append(p)
            continue
        before, after = (p["pob"][k] for k in ("before", "after"))
        stats = after.get("metrics") or after.get("stats") or {}
        mana = evidence.mana_balance(stats)
        risks = tuple(evidence.tradeoffs(before, after))
        group = (before["main_skill"], before["dps_after"], before["ehp_after"],
                 json.dumps(p.get("joint_setup") or {},sort_keys=True),
                 bool(mana), risks, bool(p.get("unverified")), bool(p.get("progress")),
                 tuple(p.get("deferred", ())), bool(p.get("res_gaps")))
        axes = (*gain, -p["total"], mana["net"] if mana else 0, mana["pool"] if mana else 0,
                p.get("preference_hits", 0), p.get("utility_score", 0),
                -len(p.get("removed_rune_lines", ())))
        groups.setdefault(group, []).append((axes,p))
    for rows in groups.values():
        for axes,p in rows:
            if not any(other != axes and all(x >= y for x,y in zip(other,axes)) for other,_ in rows):
                keep.append(p)
    kept = {id(p) for p in keep}
    return [p for p in plans if id(p) in kept]
